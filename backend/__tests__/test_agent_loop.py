import pytest
import asyncio
from backend.agent.providers import StubChatLLM
from backend.agent.tools import ToolRegistry
from backend.agent.context import ContextBuilder
from backend.agent.trace import TraceWriter
from backend.agent.memory import WorkspaceMemory
from backend.agent.loop import AgentLoop, _token_estimate

@pytest.mark.asyncio
async def test_loop_completes_within_iterations():
    chat = StubChatLLM(responses=["Final answer: done"])
    loop = AgentLoop(
        chat=chat,
        registry=ToolRegistry(),
        context=ContextBuilder(persona="Test"),
        trace=TraceWriter(run_id="test-1"),
        workspace=WorkspaceMemory(),
        max_iterations=3,
        max_run_usd=0.10,
    )
    res = await loop.run(prompt="Hello")
    assert res.iterations <= 3
    assert "done" in res.final_text

def test_token_estimate_handles_empty():
    assert _token_estimate([]) == 0
    assert _token_estimate([{"role": "user", "content": "abcd" * 250}]) >= 200
