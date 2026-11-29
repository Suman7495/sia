"""A small MCP server over stdio that can die on request, for the reconnection tests."""

import os

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

server = MCPServer("flaky")


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
def ping() -> str:
    """Answer pong, with this process's id."""
    return f"pong {os.getpid()}"


@server.tool()
def list_items() -> str:
    """Name says it only reads, no hint given."""
    return f"items {os.getpid()}"


@server.tool()
def save_item(name: str) -> str:
    """Changes something."""
    return f"saved {name} {os.getpid()}"


@server.tool()
def die() -> str:
    """Kill this process without answering."""
    os._exit(1)


if __name__ == "__main__":
    server.run("stdio")
