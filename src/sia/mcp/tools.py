"""An app's tool, as a tool the agent can call."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, ClassVar

from langchain_core.tools import BaseTool
from mcp.types import Tool

from sia.config import DiscoverySettings, ExecutionSettings, McpSettings
from sia.execution.types import Origin, Status
from sia.mcp.catalog import McpCatalog
from sia.mcp.config import McpServerConfig
from sia.mcp.discovery import FindTools, UseTool
from sia.mcp.hub import McpHub, ServerStatus
from sia.mcp.index import ToolEntry, ToolIndex
from sia.mcp.reads import ReadRule
from sia.prompts import Prompts

if TYPE_CHECKING:
    from sia.execution.executor import Executor

logger = logging.getLogger(__name__)


class McpTool(BaseTool):
    """One tool of one connected app.

    Its name is ``app__tool``, so the model (and the user's activity line) can tell where it
    comes from. Failures are returned as text for the model to read, as with every tool.
    """

    SEPARATOR: ClassVar[str] = "__"

    name: str = "app__tool"
    description: str = "A tool of a connected app."
    remote_name: str = ""
    server: str = ""

    def __init__(
        self,
        hub: McpHub,
        server: str,
        remote: Tool,
        prompts: Prompts,
        name: str,
        description: str,
        schema: dict[str, Any] | None = None,
        executor: Executor | None = None,
        turn: Callable[[], tuple[str, bool]] | None = None,
    ) -> None:
        """Create the tool.

        Args:
            hub: Makes the call.
            server: The app.
            remote: The tool as the app describes it (its schema says what arguments it takes).
            prompts: Where the wording around a result comes from.
            name: The name given to the model.
            description: What the model is told, already shortened.
            schema: The argument list the model is told, already compacted.
            executor: Runs the call under the policy (shared with the rest of the agent). Without
                one the tool makes its own, which allows reads only.
            turn: Says whose turn this is and whether it has read untrusted text: ``(scope,
                untrusted)``.
        """
        arguments = schema or remote.input_schema or {"type": "object", "properties": {}}
        super().__init__(name=name, description=description, args_schema=arguments)
        self._arguments = arguments
        self._hub = hub
        self.server = server
        self.remote_name = remote.name
        self._prompts = prompts
        self._executor = executor
        self._turn = turn or (lambda: ("", False))

    @property
    def arguments(self) -> dict[str, Any]:
        """The argument list the model is told (a JSON schema)."""
        return self._arguments

    @property
    def size(self) -> int:
        """How many characters of prompt this tool takes: its name, description and arguments."""
        return len(self.name) + len(self.description) + len(json.dumps(self._arguments))

    def _run(self, **arguments: Any) -> str:
        """Call the app's tool through the executor; return what it gave, or why it did not."""
        # Imported here: the executor imports this package for the hub's error types.
        from sia.execution.executor import Executor  # pylint: disable=import-outside-toplevel

        executor = self._executor or Executor.standalone(
            self._hub, ExecutionSettings(), self._prompts, self._hub.settings.max_result_chars
        )
        scope, untrusted = self._turn()
        request = executor.request(
            Origin.CHAT, self.server, self.remote_name, arguments, scope, untrusted
        )
        result = executor.call(request)
        if result.status is Status.SUCCEEDED:
            return f"{self._prompts.mcp_notice.format(server=self.server)}\n{result.evidence}"
        return executor.tell(result)


class McpTools:
    """Chooses which of the connected apps' tools the model is given, and builds them."""

    UNSAFE: ClassVar[re.Pattern[str]] = re.compile(r"[^A-Za-z0-9_-]")
    MAX_NAME: ClassVar[int] = 64

    KEEP_IN_SCHEMA: ClassVar[frozenset[str]] = frozenset(
        {
            "type", "properties", "required", "items", "enum", "anyOf", "oneOf", "allOf", "const",
            "$ref", "additionalProperties", "prefixItems",
        }
    )  # fmt: skip
    #: Keys whose value maps a name to a schema: the names must survive compaction.
    NAMED_SCHEMAS: ClassVar[frozenset[str]] = frozenset({"$defs", "definitions"})
    MAX_ARGUMENT_NOTE: ClassVar[int] = 60

    @classmethod
    def compact(cls, schema: Any) -> Any:
        """A tool's argument list without what only costs prompt text.

        Keeps names, types, choices and which arguments are required; drops titles, defaults,
        examples and the long notes on arguments (the first ones are cut short instead).
        """
        if isinstance(schema, list):
            return [cls.compact(item) for item in schema]
        if not isinstance(schema, dict):
            return schema
        result: dict[str, Any] = {}
        for key, value in schema.items():
            if key == "properties" and isinstance(value, dict):
                result[key] = {name: cls._argument(spec) for name, spec in value.items()}
            elif key in cls.NAMED_SCHEMAS and isinstance(value, dict):
                result[key] = {name: cls.compact(spec) for name, spec in value.items()}
            elif key in cls.KEEP_IN_SCHEMA:
                result[key] = cls.compact(value)
        return result

    @classmethod
    def _argument(cls, spec: Any) -> Any:
        compacted = cls.compact(spec)
        note = spec.get("description") if isinstance(spec, dict) else None
        if isinstance(compacted, dict) and isinstance(note, str) and note.strip():
            compacted["description"] = note.strip()[: cls.MAX_ARGUMENT_NOTE]
        return compacted

    @classmethod
    def create(
        cls,
        hub: McpHub,
        servers: list[McpServerConfig],
        settings: McpSettings,
        prompts: Prompts,
        executor: Executor | None = None,
        turn: Callable[[], tuple[str, bool]] | None = None,
        discovery: DiscoverySettings | None = None,
    ) -> list[BaseTool]:
        """The tools to give the model; the status records why each of the others is not given.

        Every tool the user allowed (ticked in ``mcp.json``; an app with no ticks gets its
        read-only tools, or all of them with ``allow_actions``) is *reachable*. The ones in the
        model's list are the user's own ticks first, in the order the user gave, then the rest
        smallest first, until ``max_prompt_chars`` is used: a local model reads the prompt at about
        250 tokens a second. What does not fit stays reachable through ``find_tools`` and
        ``use_tool`` (two fixed tools, so the start of the prompt never changes), ranked against
        what the user asked for instead of by where the app happened to list it.
        """
        discovery = discovery or DiscoverySettings()
        statuses = {status.name: status for status in hub.status()}
        allowed: list[tuple[McpServerConfig, Tool, McpTool]] = []
        for server in servers:
            status = statuses.get(server.name)
            if status is None or not status.connected:
                continue
            status.offered, status.hidden = [], []  # built again for each agent: start afresh
            status.for_tasks = server.tasks_only
            if server.tasks_only:
                continue  # only tasks use it: no tool of it is prompt text for the chat
            for remote in hub.tools(server.name):
                reason = cls._why_not(server, remote)
                if reason is not None:
                    status.hidden.append((remote.name, reason))
                    continue
                tool = cls._tool(hub, server.name, remote, settings, prompts, executor, turn)
                allowed.append((server, remote, tool))
        chosen: list[BaseTool] = []
        spent = 0
        for server, remote, tool in cls._by_priority(allowed):
            status = statuses[server.name]
            if spent + tool.size > settings.max_prompt_chars:
                left = max(settings.max_prompt_chars - spent, 0)
                status.hidden.append(
                    (
                        remote.name,
                        f"needs {tool.size} characters of prompt and only {left} are left; "
                        "the model reaches it with find_tools",
                    )
                )
                continue
            spent += tool.size
            chosen.append(tool)
            status.offered.append(remote.name)
        if len(chosen) < len(allowed):
            index = ToolIndex(
                [cls._entry(server, remote, settings) for server, remote, _ in allowed], discovery
            )
            chosen += cls._discovery_tools(index, hub, settings, discovery, prompts, executor, turn)
        return chosen

    @classmethod
    def _by_priority(
        cls, allowed: list[tuple[McpServerConfig, Tool, McpTool]]
    ) -> list[tuple[McpServerConfig, Tool, McpTool]]:
        """The user's ticks first, in their order; then the others, smallest first."""

        def rank(item: tuple[McpServerConfig, Tool, McpTool]) -> tuple[int, int, int]:
            server, remote, tool = item
            if server.tools is not None and remote.name in server.tools:
                return (0, server.tools.index(remote.name), 0)
            return (1, tool.size, 0)

        return sorted(allowed, key=rank)

    @staticmethod
    def _entry(server: McpServerConfig, remote: Tool, settings: McpSettings) -> ToolEntry:
        """A tool for the index, with its complete schema."""
        hint = settings.tool_hints.get(remote.name)
        return ToolEntry(
            server.name,
            remote.name,
            (hint or remote.description or remote.name).strip(),
            remote.input_schema if isinstance(remote.input_schema, dict) else {},
            ReadRule.reads(server, remote),
        )

    @classmethod
    def _discovery_tools(
        cls,
        index: ToolIndex,
        hub: McpHub,
        settings: McpSettings,
        discovery: DiscoverySettings,
        prompts: Prompts,
        executor: Executor | None,
        turn: Callable[[], tuple[str, bool]] | None,
    ) -> list[BaseTool]:
        def run(entry: ToolEntry, arguments: dict[str, Any]) -> str:
            remote = next((t for t in hub.tools(entry.app) if t.name == entry.name), None)
            if remote is None:
                return prompts.use_tool_unknown.format(name=entry.key)
            tool = cls._tool(hub, entry.app, remote, settings, prompts, executor, turn)
            return str(tool._run(**arguments))  # pylint: disable=protected-access

        return [
            FindTools(lambda: index, discovery, prompts),
            UseTool(lambda: index, run, prompts),
        ]

    @classmethod
    def listing(
        cls, hub: McpHub, server: McpServerConfig, settings: McpSettings, prompts: Prompts
    ) -> list[dict[str, Any]]:
        """Every tool of an app, for the Settings screen: what it does and whether it is on."""
        rows = []
        for remote in hub.tools(server.name):
            tool = cls._tool(hub, server.name, remote, settings, prompts)
            rows.append(
                {
                    "name": remote.name,
                    "description": tool.description,
                    "enabled": cls._why_not(server, remote) is None,
                    "changes_things": not (
                        remote.annotations is not None and remote.annotations.read_only_hint
                    ),
                    "chars": tool.size,
                }
            )
        return rows

    @classmethod
    def _tool(
        cls,
        hub: McpHub,
        server: str,
        remote: Tool,
        settings: McpSettings,
        prompts: Prompts,
        executor: Executor | None = None,
        turn: Callable[[], tuple[str, bool]] | None = None,
    ) -> McpTool:
        name = cls._name(server, remote.name)
        hint = settings.tool_hints.get(remote.name)
        description = (hint or remote.description or remote.name).strip()
        if not hint and len(description) > settings.max_description_chars:
            description = description[: settings.max_description_chars].rstrip() + "…"
        schema = cls.compact(remote.input_schema or {"type": "object", "properties": {}})
        return McpTool(hub, server, remote, prompts, name, description, schema, executor, turn)

    @staticmethod
    def _why_not(server: McpServerConfig, remote: Tool) -> str | None:
        """Why a tool is not offered, or ``None`` if it is."""
        if McpCatalog.offered(server, remote):
            return None
        if server.tools is not None:
            return "not ticked in Settings"
        return "may change things: tick it in Settings to allow it"

    @classmethod
    def model_name(cls, server: str, tool: str) -> str:
        """The name the model knows an app's tool by."""
        return cls._name(server, tool)

    @classmethod
    def _name(cls, server: str, tool: str) -> str:
        """The name the model sees: ``app__tool``, without what a tool name cannot hold."""
        return cls.UNSAFE.sub("_", f"{server}{McpTool.SEPARATOR}{tool}")[: cls.MAX_NAME]


__all__ = ["McpTool", "McpTools", "ServerStatus"]
