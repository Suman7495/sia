"""Connecting Sia to other apps through the Model Context Protocol (MCP).

An MCP server is a small program that exposes what an app can do (read a calendar, search a
folder, create a ticket) as tools. Sia starts the servers listed in ``mcp.json``, asks each for
its tools, and gives them to the model beside its own.
"""

from sia.mcp.config import McpConfigFile, McpServerConfig
from sia.mcp.hub import McpAuthExpired, McpHub, ServerStatus
from sia.mcp.presets import McpPreset, McpPresets
from sia.mcp.tools import McpTool, McpTools

__all__ = [
    "McpAuthExpired",
    "McpConfigFile",
    "McpHub",
    "McpPreset",
    "McpPresets",
    "McpServerConfig",
    "McpTool",
    "McpTools",
    "ServerStatus",
]
