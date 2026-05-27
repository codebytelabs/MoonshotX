"""
Preset loader — reads YAML swarm preset files.
Schema:
  name, title, description
  agents: [{id, role, system_prompt, tools, skills, max_iterations, timeout_seconds}]
  tasks: [{id, agent_id, prompt_template, depends_on, input_from}]
  outputs: {advice_schema_version}
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from loguru import logger


@dataclass
class AgentSpec:
    id: str
    role: str
    system_prompt: str
    tools: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    max_iterations: int = 30
    timeout_seconds: int = 120


@dataclass
class TaskSpec:
    id: str
    agent_id: str
    prompt_template: str
    depends_on: list[str] = field(default_factory=list)
    input_from: dict[str, str] = field(default_factory=dict)
    timeout_ms: int = 8000


@dataclass
class SwarmPreset:
    name: str
    title: str
    description: str
    agents: list[AgentSpec]
    tasks: list[TaskSpec]
    advice_schema_version: Any = 1

    def agent(self, agent_id: str) -> AgentSpec | None:
        return next((a for a in self.agents if a.id == agent_id), None)

    def task(self, task_id: str) -> TaskSpec | None:
        return next((t for t in self.tasks if t.id == task_id), None)

    def topological_layers(self) -> list[list[TaskSpec]]:
        """Return tasks grouped into dependency layers for parallel execution."""
        remaining = {t.id: t for t in self.tasks}
        completed: set[str] = set()
        layers = []
        while remaining:
            ready = [t for t in remaining.values() if all(d in completed for d in t.depends_on)]
            if not ready:
                raise ValueError(f"Cyclic dependency in preset '{self.name}'")
            layers.append(ready)
            for t in ready:
                completed.add(t.id)
                del remaining[t.id]
        return layers


class PresetLoader:
    def __init__(self, preset_dir: str | None = None) -> None:
        if preset_dir:
            self._dir = Path(preset_dir)
        else:
            import os
            env_path = os.environ.get("SWARM_PRESET_PATH")
            if env_path and Path(env_path).is_absolute():
                self._dir = Path(env_path)
            else:
                self._dir = Path(__file__).parent / "presets"
        self._presets: dict[str, SwarmPreset] = {}
        self._load_all()

    def _load_all(self) -> None:
        if not self._dir.exists():
            return
        for f in self._dir.glob("*.yaml"):
            self._load_file(f)

    def _load_file(self, path: Path) -> None:
        try:
            data = yaml.safe_load(path.read_text())
            agents = [AgentSpec(**{k: v for k, v in a.items() if k in AgentSpec.__dataclass_fields__})
                      for a in data.get("agents", [])]
            tasks = [TaskSpec(**{k: v for k, v in t.items() if k in TaskSpec.__dataclass_fields__})
                     for t in data.get("tasks", [])]
            preset = SwarmPreset(
                name=data["name"],
                title=data.get("title", data["name"]),
                description=data.get("description", ""),
                agents=agents,
                tasks=tasks,
                advice_schema_version=data.get("advice_schema_version", data.get("outputs", {}).get("advice_schema_version", 1)),
            )
            self._presets[preset.name] = preset
            logger.debug(f"[presets] Loaded '{preset.name}' ({len(tasks)} tasks)")
        except Exception as exc:
            logger.warning(f"[presets] Failed to load {path}: {exc}")

    def get(self, name: str) -> SwarmPreset | None:
        return self._presets.get(name)

    def list(self) -> list[str]:
        return list(self._presets.keys())

    def reload(self) -> None:
        self._presets.clear()
        self._load_all()
