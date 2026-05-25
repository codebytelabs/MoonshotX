from __future__ import annotations

from agent.tools import ToolRegistry
from agent.skills import SkillLoader
from agent.persistent_memory import PersistentMemory
from agent.tool_impls.load_skill_tool import LoadSkillTool
from agent.tool_impls.moonshot_data_tool import MoonshotDataTool
from agent.tool_impls.remember_tool import RememberTool
from agent.tool_impls.session_search_tool import SessionSearchTool

def create_default_registry(skill_loader: SkillLoader, memory: PersistentMemory) -> ToolRegistry:
    """Creates a ToolRegistry populated with the default set of tools."""
    registry = ToolRegistry()
    registry.register(LoadSkillTool(skill_loader))
    registry.register(MoonshotDataTool())
    registry.register(RememberTool(memory))
    registry.register(SessionSearchTool())
    return registry
