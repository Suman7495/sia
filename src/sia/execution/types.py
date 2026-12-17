"""What an agent-initiated action is, and what came of it.

Every action that reaches outside the model (a tool of a connected app, opening something on the
Mac, remembering a fact, starting a task) is described by an :class:`ActionRequest` and answered by
an
:class:`ActionResult`. The result is the authority on what happened: the interface and the guards
read it, not the model's own account of it.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Kind(StrEnum):
    """What an action does to the world, which decides how it is authorised."""

    READ = "read"  #: only looks (and may be repeated without harm)
    CHANGE = "change"  #: creates, edits, moves, deletes or sends in a connected app
    SYSTEM = "system"  #: opens an app, a page or a file, or presses a key, on this Mac
    MEMORY = "memory"  #: writes to or erases what Sia remembers
    SEND = "send"  #: sends the user's data to a third party
    TASK = "task"  #: starts a background task
    BROWSER = "browser"  #: drives a web page on the user's behalf


class Origin(StrEnum):
    """Who set the action going."""

    CHAT = "chat"  #: the model, in a conversation
    TASK = "task"  #: a background task, in code
    ROUTED = "routed"  #: code that made the call before the model was asked
    USER = "user"  #: the user's own command (a button, an endpoint): needs no approval of its own


class Status(StrEnum):
    """How an action ended. Only ``SUCCEEDED`` means that it was done."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"  #: known not to have happened
    BLOCKED = "blocked"  #: not run: not allowed, not approved yet, or the app needs a sign-in
    CANCELLED = "cancelled"  #: stopped before it ran
    PARTIAL = "partial"  #: some of its parts were done and some were not
    UNKNOWN = "unknown"  #: sent, and the answer was lost: it may or may not have been done


@dataclass(frozen=True)
class ActionRequest:
    """One thing the agent wants done.

    Attributes:
        origin: Who set it going.
        kind: What it does to the world.
        target: Where: ``app/tool`` for a connected app, the tool's name for the others.
        arguments: What it is given.
        scope: Whose authorisation counts for it: the conversation's id, or ``task:<id>``. An
            approval given in one scope does not carry into another.
        untrusted: Whether this turn has read text that is not the user's own words (a web page, the
            screen, a tool's result). Such text can hold instructions.
        summary: A line for the user: what would be done.
    """

    origin: Origin
    kind: Kind
    target: str
    arguments: dict[str, Any] = field(default_factory=dict)
    scope: str = ""
    untrusted: bool = False
    summary: str = ""

    @property
    def digest(self) -> str:
        """A fingerprint of what is asked (target and arguments). An approval is bound to it."""
        text = json.dumps([self.target, self.arguments], sort_keys=True, default=str)
        return hashlib.sha256(text.encode()).hexdigest()


@dataclass
class ActionResult:
    """What came of a request.

    Attributes:
        request: What was asked.
        status: How it ended.
        evidence: What the app answered (its text, an id, a link), only for ``SUCCEEDED``.
        detail: Why it did not happen (or the doubt about it), for the user and the model.
        approval: The id of the question put to the user, when it waits for an answer.
        signed_out: The app wants the user to sign in again (nothing that needs it can go on).
        waiting: It is blocked only until the user approves it (a question is, or can be, open).
        seconds: How long it took.
        raw: The protocol's own result, for a caller that needs more than text.
    """

    request: ActionRequest
    status: Status
    evidence: str = ""
    detail: str = ""
    approval: int | None = None
    signed_out: bool = False
    waiting: bool = False
    seconds: float = 0.0
    raw: Any = field(default=None, repr=False, compare=False)
    at: float = field(default_factory=time.time)

    @property
    def done(self) -> bool:
        """Whether the action is known to have happened."""
        return self.status is Status.SUCCEEDED

    @property
    def changes(self) -> bool:
        """Whether this action, if it happened, changed something (it is not a read)."""
        return self.request.kind is not Kind.READ

    @property
    def doubtful(self) -> bool:
        """Whether the world may have been changed without our knowing."""
        return self.status in (Status.UNKNOWN, Status.PARTIAL)

    def line(self) -> str:
        """One line for the user: the target and how it ended."""
        text = f"{self.request.target}: {self.status.value}"
        return f"{text} ({self.detail})" if self.detail else text

    @staticmethod
    def combine(results: list[ActionResult]) -> Status:
        """How a group of actions ended as a whole: done, not done, or part-way."""
        states = {result.status for result in results}
        if not states or states == {Status.SUCCEEDED}:
            return Status.SUCCEEDED
        if Status.SUCCEEDED in states or Status.PARTIAL in states:
            return Status.PARTIAL
        if Status.UNKNOWN in states:
            return Status.UNKNOWN
        return next(iter(states)) if len(states) == 1 else Status.FAILED
