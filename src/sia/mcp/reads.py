"""Which tools of a connected app only read.

One rule for everything that must know: the execution policy (a read needs no approval) and the
hub (only a read is sent again after a failure). It never looks at a tool's *name*: "get-and-delete"
and "list-then-send" exist, and a server may call anything anything.
"""

from __future__ import annotations

from mcp.types import Tool

from sia.mcp.config import McpServerConfig
from sia.mcp.presets import McpPresets


class ReadRule:
    """Whether a tool only reads, on grounds the user can see."""

    READ_ONLY_FLAG = "--read-only"

    @classmethod
    def reads(cls, server: McpServerConfig, remote: Tool) -> bool:
        """Whether ``remote`` only reads.

        True when the user listed it (``reads`` in ``mcp.json``), or the app is started in a mode
        that cannot change anything (``--read-only`` in its arguments), or the app is one of the
        catalogue's ready-made ones, or the user switched on ``trust_hints`` for it, and its
        annotation says read-only. A bare annotation from an app of unknown origin is advisory and
        does not count.
        """
        entry = McpPresets.catalog_entry(server)
        listed = {*server.reads, *(entry.server.reads if entry else ())}
        if remote.name in listed or cls.READ_ONLY_FLAG in server.args:
            return True
        hints = remote.annotations
        trusted = entry is not None or server.trust_hints
        return bool(hints is not None and hints.read_only_hint) and trusted
