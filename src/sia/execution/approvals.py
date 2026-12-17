"""Questions a task asks the user before it does anything that changes something."""

from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass
class Approval:
    """One question waiting for a yes or a no.

    Attributes:
        id: What the answer refers to.
        job: The task that asks.
        title: The question, in a line.
        detail: What exactly would be done (recipients, files, the text), for the user to read.
        options: Places to choose from, for a question that is not only yes or no.
        allow_text: Whether the user may also type an answer of their own.
        state: ``pending``, ``approved``, ``declined`` or ``expired``.
        choice: The option the user picked (its position), once answered.
        text: What the user typed instead, once answered.
        asked: When it was asked (seconds since the epoch).
    """

    id: int
    job: int
    title: str
    detail: str
    options: list[str] = field(default_factory=list)
    allow_text: bool = False
    state: str = "pending"
    choice: int | None = None
    text: str = ""
    asked: float = field(default_factory=time.time)
    on_approve: Callable[[Approval], None] | None = field(default=None, repr=False, compare=False)
    event: threading.Event = field(default_factory=threading.Event, repr=False, compare=False)

    def public(self) -> dict[str, object]:
        """The question as the server sends it."""
        return {
            "id": self.id,
            "job": self.job,
            "title": self.title,
            "detail": self.detail,
            "options": self.options,
            "allow_text": self.allow_text,
            "state": self.state,
        }


class Approvals:
    """Holds the questions of every task. A task waits for the answer, on its own thread.

    Nothing that sends, creates, moves or changes happens unless a person said yes: no answer
    within the time limit counts as no.
    """

    POLL_SECONDS = 0.5

    def __init__(self, timeout_seconds: float) -> None:
        """Create it.

        Args:
            timeout_seconds: How long a question waits for an answer.
        """
        self._timeout = timeout_seconds
        self._items: dict[int, Approval] = {}
        self._ids = itertools.count(1)
        self._lock = threading.Lock()

    def ask(self, job: int, title: str, detail: str, cancelled: Callable[[], bool]) -> bool:
        """Ask, wait for the answer, and return whether it was yes.

        Args:
            job: The task asking.
            title: The question.
            detail: What would be done.
            cancelled: Returns True once the task was stopped; the question then counts as no.
        """
        item = self._wait(Approval(0, job, title, detail), cancelled)
        return item.state == "approved"

    def choose(
        self,
        job: int,
        title: str,
        detail: str,
        options: list[str],
        cancelled: Callable[[], bool],
        allow_text: bool = False,
    ) -> tuple[int | None, str] | None:
        """Ask where, or which, and wait: the position of the option picked and/or the text typed.

        Returns:
            ``None`` for no (declined, stopped or no answer in time); otherwise the option's
            position (``None`` if the user typed instead) and what they typed.
        """
        item = self._wait(Approval(0, job, title, detail, options, allow_text), cancelled)
        if item.state != "approved":
            return None
        return item.choice, item.text

    def request(
        self,
        title: str,
        detail: str,
        options: list[str],
        on_approve: Callable[[Approval], None],
    ) -> Approval:
        """Put a question that nobody waits for (from chat).

        ``on_approve`` runs if the user says yes. The model's turn goes on (the action is reported
        as not done); what the answer allows is decided by ``on_approve``, which runs only from
        :meth:`answer`, that is, from the user.
        """
        item = Approval(0, 0, title, detail, options, on_approve=on_approve)
        with self._lock:
            item.id = next(self._ids)
            self._items[item.id] = item
        return item

    def is_pending(self, approval: int) -> bool:
        """Whether the question ``approval`` still waits for an answer."""
        with self._lock:
            item = self._items.get(approval)
        return item is not None and item.state == "pending"

    def _wait(self, item: Approval, cancelled: Callable[[], bool]) -> Approval:
        with self._lock:
            item.id = next(self._ids)
            self._items[item.id] = item
        deadline = time.monotonic() + self._timeout
        while not item.event.wait(self.POLL_SECONDS):
            if cancelled() or time.monotonic() > deadline:
                self._settle(item, "expired")
                break
        return item

    def answer(self, approval: int, allow: bool, choice: int | None = None, text: str = "") -> bool:
        """Record the user's answer. Returns False if there is no such open question.

        A choice outside the options, or a typed answer where none is allowed, is no answer.
        """
        with self._lock:
            item = self._items.get(approval)
        if item is None or item.state != "pending":
            return False
        if allow and item.options:
            valid = choice is not None and 0 <= choice < len(item.options)
            typed = item.allow_text and bool(text.strip())
            if not (valid or typed):
                return False
            item.choice, item.text = (choice if valid else None), text.strip()[:300]
        self._settle(item, "approved" if allow else "declined")
        if allow and item.on_approve is not None:
            item.on_approve(item)
        return True

    def pending(self) -> list[Approval]:
        """The questions that wait for an answer, oldest first."""
        with self._lock:
            return [item for item in self._items.values() if item.state == "pending"]

    def decline_all(self, job: int) -> None:
        """Answer no to every open question of a stopped task."""
        for item in self.pending():
            if item.job == job:
                self._settle(item, "declined")

    def _settle(self, item: Approval, state: str) -> None:
        with self._lock:
            if item.state == "pending":
                item.state = state
        item.event.set()
