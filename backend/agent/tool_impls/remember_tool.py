"""
RememberTool — save/recall/forget entries in PersistentMemory.
"""
from __future__ import annotations

from agent.tools import Tool
from agent.persistent_memory import PersistentMemory


class RememberTool(Tool):
    def __init__(self, memory: PersistentMemory) -> None:
        self._mem = memory
        super().__init__(
            name="remember",
            description="Save, recall, or forget persistent memory entries. Actions: save, recall, forget.",
            parameters={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["save", "recall", "forget"]},
                    "text": {"type": "string", "description": "Text to save or search query"},
                    "tags": {"type": "array", "items": {"type": "string"}, "description": "Tags for filtering"},
                    "entry_id": {"type": "string", "description": "ID for forget action"},
                    "limit": {"type": "integer", "default": 5},
                },
                "required": ["action"],
            },
            run=self._execute,
        )

    async def _execute(self, action: str, text: str = "", tags: list[str] | None = None, entry_id: str = "", limit: int = 5):
        if action == "save":
            eid = self._mem.save(text, tags=tags)
            return {"saved": True, "id": eid}
        elif action == "recall":
            results = self._mem.recall(query=text, tags=tags, limit=limit)
            return {"results": results, "count": len(results)}
        elif action == "forget":
            removed = self._mem.forget(entry_id)
            return {"removed": removed, "id": entry_id}
        return {"error": f"Unknown action: {action}"}
