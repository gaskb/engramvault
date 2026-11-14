"""MCP 2.0 package for EngramVault."""

from engramvault.mcp.builders import build_agent_conversation_response, build_agent_search_response
from engramvault.mcp.handlers import handle_mcp_tool_call
from engramvault.mcp.schemas import MCP_INSTRUCTIONS, MCP_SERVER_INFO, MCP_TOOLS_SCHEMA

__all__ = [
    "MCP_SERVER_INFO",
    "MCP_INSTRUCTIONS",
    "MCP_TOOLS_SCHEMA",
    "build_agent_search_response",
    "build_agent_conversation_response",
    "handle_mcp_tool_call",
]
