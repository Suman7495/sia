"""What the user has allowed, and exactly how far it reaches.

A grant exists only because a person said yes (the approval endpoint, or their own command), never
because a model asked or a page said so. It is bound to what was approved, where, and until when:

* **exact**: one action, named by the fingerprint of its target and arguments, usable once. A
  changed argument, a second try or another conversation does not match it.
* **scoped**: one target, any arguments, for a limited time and number of uses ("let Sia add pages
  for ten minutes"), which spares the user a question for every step of a long job.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from sia.execution.types import ActionRequest


@dataclass
class Grant:
    """One permission.

    Attributes:
        scope: The conversation or task it was given in; it counts nowhere else.
        target: What it allows.
        digest: The fingerprint of the one action it allows, or empty for any arguments.
        expires: When it ends (``time.monotonic`` seconds).
        uses: How many times it may still be used.
    """

    scope: str
    target: str
    digest: str
    expires: float
    uses: int


class Grants:
    """Keeps the permissions and spends them."""

    def __init__(self) -> None:
        """Start with none."""
        self._items: list[Grant] = []
        self._lock = threading.Lock()

    def allow_exactly(self, requests: list[ActionRequest], seconds: float) -> None:
        """Allow each of ``requests`` once (a batch the user approved as a whole)."""
        expires = time.monotonic() + seconds
        with self._lock:
            for request in requests:
                self._items.append(Grant(request.scope, request.target, request.digest, expires, 1))

    def allow_target(self, scope: str, target: str, seconds: float, uses: int) -> None:
        """Allow ``target`` with any arguments, ``uses`` times, for ``seconds``."""
        with self._lock:
            self._items.append(Grant(scope, target, "", time.monotonic() + seconds, uses))

    def spend(self, request: ActionRequest) -> bool:
        """Use up a permission for ``request`` if there is one. An exact one is tried first."""
        now = time.monotonic()
        with self._lock:
            self._items = [g for g in self._items if g.expires > now and g.uses > 0]
            for exact in (True, False):
                for grant in self._items:
                    same = grant.scope == request.scope and self._matches(
                        grant.target, request.target
                    )
                    if (
                        same
                        and bool(grant.digest) == exact
                        and (not exact or grant.digest == request.digest)
                    ):
                        grant.uses -= 1
                        return True
        return False

    def holds(self, request: ActionRequest) -> bool:
        """Whether a permission for ``request`` exists, without spending it."""
        now = time.monotonic()
        with self._lock:
            return any(
                g.expires > now
                and g.uses > 0
                and g.scope == request.scope
                and self._matches(g.target, request.target)
                and (not g.digest or g.digest == request.digest)
                for g in self._items
            )

    @staticmethod
    def _matches(granted: str, target: str) -> bool:
        """Whether a grant covers ``target`` (``*/tool`` is that tool of any app)."""
        return granted == target or (granted.startswith("*/") and target.endswith(granted[1:]))

    def clear(self, scope: str) -> None:
        """Forget everything given in ``scope`` (a task that ended)."""
        with self._lock:
            self._items = [g for g in self._items if g.scope != scope]
