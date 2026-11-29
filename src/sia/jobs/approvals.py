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
        state: ``pending``, ``approved``, ``declined`` or ``expired``.
        asked: When it was asked (seconds since the epoch).
    """

    id: int
    job: int
    title: str
    detail: str
    state: str = "pending"
    asked: float = field(default_factory=time.time)
    event: threading.Event = field(default_factory=threading.Event, repr=False, compare=False)

    def public(self) -> dict[str, object]:
        """The question as the server sends it."""
        return {
            "id": self.id,
            "job": self.job,
            "title": self.title,
            "detail": self.detail,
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
        with self._lock:
            item = Approval(next(self._ids), job, title, detail)
            self._items[item.id] = item
        deadline = time.monotonic() + self._timeout
        while not item.event.wait(self.POLL_SECONDS):
            if cancelled() or time.monotonic() > deadline:
                self._settle(item, "expired")
                break
        return item.state == "approved"

    def answer(self, approval: int, allow: bool) -> bool:
        """Record the user's answer. Returns False if there is no such open question."""
        with self._lock:
            item = self._items.get(approval)
        if item is None or item.state != "pending":
            return False
        self._settle(item, "approved" if allow else "declined")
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
