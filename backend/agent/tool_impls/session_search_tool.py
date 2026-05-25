"""
SessionSearchTool — FTS5 search over sessions.db conversation history.
"""
from __future__ import annotations

from agent.tools import Tool
from session.search import SessionSearch


class SessionSearchTool(Tool):
    def __init__(self) -> None:
        super().__init__(
            name="session_search",
            description="Full-text search over past conversation sessions. Returns top-k matching message excerpts.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer", "default": 5},
                },
                "required": ["query"],
            },
            run=self._execute,
        )

    async def _execute(self, query: str, limit: int = 5):
        searcher = SessionSearch()
        results = searcher.search(query=query, limit=limit)
        return {"results": results, "count": len(results)}
