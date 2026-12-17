"""What the user has set up about each tool of the connected apps, for the execution policy."""

from __future__ import annotations

from collections.abc import Callable

from mcp.types import Tool

from sia.execution.policy import ToolInfo
from sia.mcp.config import McpServerConfig
from sia.mcp.hub import McpHub
from sia.mcp.presets import McpPresets


class McpCatalog:
    """Answers the policy's questions about the apps the hub has connected.

    Whether a tool only reads is **not** taken from the tool's own annotation alone: any server can
    claim to be read-only. A tool reads when the user has listed it, or the app is started in a mode
    that cannot change anything (``--read-only`` in its arguments, which the user can see), or the
    app is one of the catalogue's ready-made ones and its annotation says so.
    """

    READ_ONLY_FLAG = "--read-only"

    def __init__(self, hub: Callable[[], McpHub | None]) -> None:
        """Create it for the hub as it is at each lookup (the connected apps change)."""
        self._hub = hub

    def lookup(self, server: str, tool: str) -> ToolInfo | None:
        """The tool's setup, or ``None`` if no such app or tool is connected."""
        hub = self._hub()
        if hub is None:
            return None
        config = next((s for s in hub.servers if s.name == server), None)
        remote = next((t for t in hub.tools(server) if t.name == tool), None)
        if config is None or remote is None:
            return None
        return ToolInfo(config.tasks_only, self.offered(config, remote), self.reads(config, remote))

    @staticmethod
    def offered(server: McpServerConfig, remote: Tool) -> bool:
        """Whether chat may use the tool: ticked in Settings, or (no ticks) read-only or allowed."""
        if server.tools is not None:
            return remote.name in server.tools
        if server.allow_actions:
            return True
        hints = remote.annotations
        return bool(hints is not None and hints.read_only_hint)

    @classmethod
    def reads(cls, server: McpServerConfig, remote: Tool) -> bool:
        """Whether the tool only reads, on grounds the user can see."""
        entry = McpPresets.catalog_entry(server)
        listed = {*server.reads, *(entry.server.reads if entry else ())}
        if remote.name in listed or cls.READ_ONLY_FLAG in server.args:
            return True
        hints = remote.annotations
        return bool(hints is not None and hints.read_only_hint) and entry is not None
