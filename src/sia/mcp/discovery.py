"""Reaching tools that are not in the model's list: ``find_tools`` and ``use_tool``.

Two fixed tools, so the start of the prompt (and Ollama's cache of it) never changes when a tool is
found. ``find_tools`` answers with the best matches from the index; ``use_tool`` runs one by its
exact name through the same executor, policy and schema check as a listed tool. Nothing here widens
what is allowed: the index holds only tools the user allowed, and the executor decides again.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, ClassVar

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from sia.config import DiscoverySettings
from sia.mcp.index import Hit, ToolEntry, ToolIndex
from sia.prompts import Prompts


class FindToolsInput(BaseModel):
    """Arguments of ``find_tools``."""

    query: str = Field(description="What you want to do, in a few words.")


class UseToolInput(BaseModel):
    """Arguments of ``use_tool``."""

    name: str = Field(description="The exact name find_tools returned, as app/tool.")
    arguments: dict[str, Any] = Field(default_factory=dict, description="The tool's arguments.")


class ToolCard:
    """How a found tool is described to the model: its name, purpose and arguments, compactly."""

    DESCRIPTION_CHARS: ClassVar[int] = 160
    MAX_CHOICES: ClassVar[int] = 6

    @classmethod
    def of(cls, entry: ToolEntry) -> str:
        """One tool in a few lines: enough to call it, no more."""
        arguments = []
        properties = entry.schema.get("properties")
        for name in entry.arguments:
            spec = properties.get(name, {}) if isinstance(properties, dict) else {}
            kind = spec.get("type", "any") if isinstance(spec, dict) else "any"
            if isinstance(spec, dict) and isinstance(spec.get("enum"), list):
                kind = "|".join(json.dumps(choice) for choice in spec["enum"][: cls.MAX_CHOICES])
            mark = "" if name in entry.required else "?"
            arguments.append(f"{name}{mark}: {kind}")
        purpose = " ".join(entry.description.split())[: cls.DESCRIPTION_CHARS]
        return f"{entry.key} — {purpose}\n  arguments: {', '.join(arguments) or 'none'}"


class FindTools(BaseTool):
    """Searches the tools of the connected apps that the user allowed."""

    name: str = "find_tools"
    description: str = "Find a tool of a connected app."
    args_schema: type[BaseModel] = FindToolsInput

    def __init__(
        self,
        index: Callable[[], ToolIndex],
        settings: DiscoverySettings,
        prompts: Prompts,
    ) -> None:
        """Create the tool over the index as it is at each search."""
        super().__init__(name="find_tools", description=prompts.find_tools_tool)
        self._index = index
        self._settings = settings
        self._prompts = prompts

    def _run(self, query: str) -> str:  # pylint: disable=arguments-differ
        """The best matches for ``query``, as cards, or plainly that there are none."""
        found = self._index().search(query, self._settings.top + 1)
        if not found:
            return self._prompts.find_tools_none
        return self.cards(found, self._settings, self._prompts)

    @staticmethod
    def cards(found: list[Hit], settings: DiscoverySettings, prompts: Prompts) -> str:
        """The hits as cards, within ``result_chars``."""
        text, shown = "", 0
        for hit in found[: settings.top]:
            card = ToolCard.of(hit.entry)
            if text and len(text) + len(card) > settings.result_chars:
                break
            text += card + "\n"
            shown += 1
        more = len(found) - shown
        return text + (prompts.find_tools_more.format(count=more) if more > 0 else "")


class UseTool(BaseTool):
    """Runs a tool that ``find_tools`` returned, through the executor."""

    name: str = "use_tool"
    description: str = "Run a tool of a connected app."
    args_schema: type[BaseModel] = UseToolInput

    def __init__(
        self,
        index: Callable[[], ToolIndex],
        run: Callable[[ToolEntry, dict[str, Any]], str],
        prompts: Prompts,
    ) -> None:
        """Create the tool.

        Args:
            index: The allowed tools.
            run: Runs one of them with arguments (the executor's path: policy, schema, receipts).
            prompts: The wording of the answers that are not a tool's own.
        """
        super().__init__(name="use_tool", description=prompts.use_tool_tool)
        self._index = index
        self._run_entry = run
        self._prompts = prompts

    def _run(  # pylint: disable=arguments-differ
        self, name: str, arguments: dict[str, Any] | None = None
    ) -> str:
        """Run the tool called ``name``; never guess which one a loose name means."""
        index = self._index()
        entry = index.get(name.strip())
        if entry is None:
            same = index.named(name.strip())
            if len(same) > 1:
                names = ", ".join(sorted(item.key for item in same))
                return self._prompts.use_tool_unclear.format(name=name, names=names)
            entry = same[0] if same else None
        if entry is None:
            return self._prompts.use_tool_unknown.format(name=name)
        return self._run_entry(entry, arguments or {})
