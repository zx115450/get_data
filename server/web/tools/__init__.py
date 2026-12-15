"""Web Ask Tool Registry + Runtime + controlled read Loop."""
from .errors import ToolError
from .handlers import ToolContext
from .loop import AskToolLoop, MAX_LOOP_STEPS, MAX_READ_STEPS, planned_read_tools, run_read_loop
from .registry import API_MAPPING, TOOLS, ToolSpec, get_tool, tool_contracts
from .runtime import ToolResult, execute, read_tools_for_ask, validate_args
from .suggestions import PURPOSE_TO_TOOL, suggestion_from_purpose

__all__ = [
    "API_MAPPING",
    "AskToolLoop",
    "MAX_LOOP_STEPS",
    "MAX_READ_STEPS",
    "PURPOSE_TO_TOOL",
    "TOOLS",
    "ToolContext",
    "ToolError",
    "ToolResult",
    "ToolSpec",
    "execute",
    "get_tool",
    "planned_read_tools",
    "read_tools_for_ask",
    "run_read_loop",
    "suggestion_from_purpose",
    "tool_contracts",
    "validate_args",
]
