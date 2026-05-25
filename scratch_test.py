import asyncio
from backend.agent.providers import ChatResponse, ToolCall
from backend.agent.tools import ToolRegistry, Tool
from backend.agent.context import ContextBuilder
from backend.agent.trace import TraceWriter
from backend.agent.memory import WorkspaceMemory
from backend.agent.loop import AgentLoop

class CyclingStub:
    def __init__(self, limit=30):
        self.count = 0
        self.limit = limit
        
    async def chat(self, messages, tools=None, temperature=0.2, max_tokens=4096):
        self.count += 1
        if self.count >= self.limit:
            return ChatResponse(text="Final answer: done", model="stub")
        # return a large response with a tool call to bloat context
        return ChatResponse(
            text="Blah " * 100, 
            tool_calls=[ToolCall(id=f"call_{self.count}", name="dummy", arguments={"a": 1})],
            model="stub", 
            cost_usd=0.001
        )

async def dummy_run(**kwargs):
    return "Result " * 50

async def main():
    chat = CyclingStub(limit=30)
    registry = ToolRegistry()
    registry.register(Tool(name="dummy", description="d", parameters={}, run=dummy_run))
    
    # We set budget low to trigger compression quickly
    loop = AgentLoop(
        chat=chat,
        registry=registry,
        context=ContextBuilder(persona="Test"),
        trace=TraceWriter(run_id="test-compress"),
        workspace=WorkspaceMemory(),
        token_budget=1000, 
        max_iterations=40,
        max_run_usd=5.00,
    )
    res = await loop.run(prompt="My Goal is to Test Compression", tool_names=["dummy"])
    print("Iterations:", res.iterations)
    print("Compactions:", res.compactions)
    print("Final text:", res.final_text)

if __name__ == "__main__":
    asyncio.run(main())
