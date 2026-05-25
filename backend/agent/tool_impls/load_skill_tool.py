from __future__ import annotations

from typing import Any
from agent.tools import Tool
from agent.skills import SkillLoader

class LoadSkillTool(Tool):
    def __init__(self, loader: SkillLoader) -> None:
        self._loader = loader
        super().__init__(
            name="load_skill",
            description="Load a specific analytical skill into the agent's context. Always load skills before attempting deep analysis.",
            parameters={
                "type": "object",
                "properties": {
                    "skill_name": {
                        "type": "string",
                        "description": "Name of the skill to load (e.g., 'anti-hallucination', 'multi-factor-us')"
                    }
                },
                "required": ["skill_name"],
            },
            run=self._execute,
        )

    async def _execute(self, skill_name: str) -> dict[str, Any]:
        skill = self._loader.get(skill_name)
        if not skill:
            return {"error": f"Skill '{skill_name}' not found. Available skills: {[s.name for s in self._loader.list()]}"}
        
        # In a real context injection loop, returning the text here allows the loop to inject it.
        # Alternatively, the loop intercepts this tool and modifies system prompt directly.
        # We'll return the system prompt fragment.
        return {
            "status": "success",
            "skill_loaded": skill.name,
            "instructions": skill.system_prompt_fragment()
        }
