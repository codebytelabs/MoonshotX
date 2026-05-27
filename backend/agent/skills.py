"""
SkillLoader — reads src/skills/**/SKILL.md, parses YAML frontmatter.
Hot-reloads on mtime change.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
try:
    from loguru import logger
except ImportError:
    import logging
    logger = logging.getLogger(__name__)

_REQUIRED_KEYS = {"name", "category", "triggers", "inputs", "outputs", "required_tools"}


@dataclass
class Skill:
    name: str
    category: str
    triggers: list[str]
    inputs: list[str]
    outputs: list[str]
    required_tools: list[str]
    body: str
    path: Path
    meta: dict[str, Any] = field(default_factory=dict)

    def system_prompt_fragment(self) -> str:
        return f"### Skill: {self.name}\n{self.body}"


class SkillLoader:
    def __init__(self, skills_dir: str | None = None) -> None:
        if skills_dir is None:
            env_path = os.environ.get("SKILL_DIR", "backend/skills")
            if Path(env_path).is_absolute():
                skills_dir = env_path
            else:
                skills_dir = str(Path(__file__).parent.parent / "skills")
        self._dir = Path(skills_dir)
        self._skills: dict[str, Skill] = {}
        self._mtimes: dict[Path, float] = {}
        self._load_all()

    def _load_all(self) -> None:
        for skill_file in self._dir.rglob("SKILL.md"):
            self._load_file(skill_file)

    def _load_file(self, path: Path) -> None:
        try:
            text = path.read_text()
            mtime = path.stat().st_mtime
            if not text.startswith("---"):
                return
            end = text.index("---", 3)
            frontmatter = yaml.safe_load(text[3:end])
            body = text[end + 3:].strip()
            missing = _REQUIRED_KEYS - set(frontmatter.keys())
            if missing:
                logger.warning(f"[skills] {path} missing keys: {missing}")
                return
            skill = Skill(
                name=frontmatter["name"],
                category=frontmatter["category"],
                triggers=frontmatter.get("triggers", []),
                inputs=frontmatter.get("inputs", []),
                outputs=frontmatter.get("outputs", []),
                required_tools=frontmatter.get("required_tools", []),
                body=body,
                path=path,
                meta={k: v for k, v in frontmatter.items() if k not in _REQUIRED_KEYS},
            )
            self._skills[skill.name] = skill
            self._mtimes[path] = mtime
        except Exception as exc:
            logger.warning(f"[skills] Failed to load {path}: {exc}")

    def _check_reload(self) -> None:
        for skill_file in self._dir.rglob("SKILL.md"):
            try:
                mtime = skill_file.stat().st_mtime
                if mtime != self._mtimes.get(skill_file, 0):
                    self._load_file(skill_file)
            except Exception:
                pass

    def list(self, reload: bool = True) -> list[Skill]:
        if reload:
            self._check_reload()
        return list(self._skills.values())

    def get(self, name: str) -> Skill | None:
        self._check_reload()
        return self._skills.get(name)

    def system_prompt_for(self, names: list[str]) -> str:
        fragments = []
        for name in names:
            skill = self.get(name)
            if skill:
                fragments.append(skill.system_prompt_fragment())
        return "\n\n".join(fragments)

    def matching_skills(self, text: str) -> list[Skill]:
        """Return skills whose triggers appear in the given text."""
        text_lower = text.lower()
        return [s for s in self.list() if any(t.lower() in text_lower for t in s.triggers)]
