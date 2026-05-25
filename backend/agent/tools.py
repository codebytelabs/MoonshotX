from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

@dataclass
class Tool:
    name: str
    description: str
    parameters: dict   # JSON schema
    run: Callable[..., Awaitable[Any]]

class ToolRegistry:
    def __init__(self): self._tools: dict[str, Tool] = {}
    def register(self, tool: Tool): self._tools[tool.name] = tool
    def get(self, name: str) -> Tool | None: return self._tools.get(name)
    def list(self) -> list[str]: return sorted(self._tools.keys())
    def schemas(self, names: list[str] | None = None) -> list[dict]:
        names = names or self.list()
        out = []
        for n in names:
            t = self._tools.get(n)
            if t:
                out.append({"type": "function", "function": {
                    "name": t.name, "description": t.description, "parameters": t.parameters}})
        return out
