"""Who may do what: one place, deny by default, checked when the action runs.

Hiding a tool from the model is not a permission: a model can be talked into naming a tool it was
not shown, and code can call anything. So the check is made here, on the request itself, whatever
way it arrived. What a tool says about itself (an MCP annotation such as "read only") is advice and
decides nothing by itself; see :class:`ToolInfo`.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from sia.execution.grants import Grants
from sia.execution.types import ActionRequest, Kind, Origin


class Verdict(StrEnum):
    """What the policy says about a request."""

    ALLOW = "allow"
    ASK = "ask"  #: only with the user's approval
    DENY = "deny"  #: not at all, in this form


@dataclass(frozen=True)
class Decision:
    """The verdict and the reason, in words for the user."""

    verdict: Verdict
    reason: str = ""


@dataclass(frozen=True)
class ToolInfo:
    """What the user has set up about one tool of a connected app.

    Attributes:
        tasks_only: The app is for background tasks; the chat may not use it.
        offered: The tool is among those the user lets chat use (ticked, or read-only by default).
        reads: The tool only reads, on grounds the user has accepted: the app runs in a read-only
        mode they can see in its arguments, or it is a ready-made app of the catalogue whose
            annotation says so, or the user listed it. A bare annotation from an unknown app is not
            enough.
    """

    tasks_only: bool
    offered: bool
    reads: bool


class ToolCatalog(Protocol):
    """Looks up the tools of the connected apps."""

    def lookup(self, server: str, tool: str) -> ToolInfo | None:
        """The tool's setup, or ``None`` if there is no such connected, enabled app or tool."""


class Policy:
    """Decides, and spends the permission a decision rests on."""

    SEPARATOR = "/"

    def __init__(self, grants: Grants, catalog: ToolCatalog | None = None) -> None:
        """Create it.

        Args:
            grants: What the user has allowed.
            catalog: The connected apps' tools (none if no app is connected).
        """
        self.grants = grants
        self._catalog = catalog

    def set_catalog(self, catalog: ToolCatalog | None) -> None:
        """Use another set of apps (the connected apps changed)."""
        self._catalog = catalog

    def kind_of(self, server: str, tool: str) -> Kind:
        """READ for a tool that only reads on grounds the user accepted; CHANGE for all others."""
        info = self._catalog.lookup(server, tool) if self._catalog else None
        return Kind.READ if info is not None and info.reads else Kind.CHANGE

    def decide(self, request: ActionRequest) -> Decision:
        """The verdict for ``request``. A permission it uses up is spent."""
        found = self._app_rules(request)
        if found is not None:
            return found
        if request.origin is Origin.USER:
            return Decision(Verdict.ALLOW)  # the user's own command is their authorisation
        kind = request.kind
        if kind is Kind.READ:
            return Decision(Verdict.ALLOW)
        if kind is Kind.MEMORY:
            if request.untrusted:
                return Decision(
                    Verdict.DENY,
                    "this answer used web pages or text from the user's screen, and only what the "
                    "user says themselves may be remembered or forgotten: ask the user to say it",
                )
            return Decision(Verdict.ALLOW)
        if kind in (Kind.SYSTEM, Kind.TASK):
            if request.untrusted:
                return self._granted(
                    request, "it follows text that was read from a page or the screen"
                )
            return Decision(Verdict.ALLOW)
        return self._granted(request, "it changes or sends something")

    def _granted(self, request: ActionRequest, why: str) -> Decision:
        if self.grants.spend(request):
            return Decision(Verdict.ALLOW)
        return Decision(Verdict.ASK, why)

    def _app_rules(self, request: ActionRequest) -> Decision | None:
        """What applies to a tool of a connected app, however it is asked for; else ``None``."""
        if self.SEPARATOR not in request.target or request.kind not in (Kind.READ, Kind.CHANGE):
            return None
        server, _, tool = request.target.partition(self.SEPARATOR)
        info = self._catalog.lookup(server, tool) if self._catalog else None
        if info is None:
            return Decision(Verdict.DENY, f"{request.target} is not a connected tool")
        if request.origin in (Origin.CHAT, Origin.ROUTED):
            if info.tasks_only:
                return Decision(Verdict.DENY, f"{server} is only for background tasks")
            if not info.offered:
                return Decision(Verdict.DENY, f"{tool} is not switched on for chat in Settings")
        return None
