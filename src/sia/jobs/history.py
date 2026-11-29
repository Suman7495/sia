"""What earlier lead lists already gave the user, so that the next one is new."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from pathlib import Path

logger = logging.getLogger(__name__)


class LeadHistory:
    """The companies and people already delivered in a lead list, kept in a file of their own.

    A new list leaves them out, so running the same task again gives new leads, not the same
    sheet. The file is a record of the user's own results (``0600``, in the data folder).
    """

    ALNUM = re.compile(r"[^a-z0-9]+")

    def __init__(self, path: Path | None) -> None:
        """Create it.

        Args:
            path: The file; ``None`` keeps nothing (tests, or memory switched off).
        """
        self._path = path
        self._lock = threading.Lock()
        self._companies: set[str] = set()
        self._people: set[str] = set()
        self._load()

    def knows_company(self, *keys: str) -> bool:
        """Whether a company (by its site or its normalised name) was delivered before."""
        wanted = {self._norm(k) for k in keys if k}
        with self._lock:
            return bool(wanted & self._companies)

    def knows_person(self, profile: str) -> bool:
        """Whether a LinkedIn profile was delivered before."""
        with self._lock:
            return self._norm(profile) in self._people

    def add(self, companies: list[tuple[str, ...]], people: list[str]) -> None:
        """Record what was delivered: each company by its keys (site, name), people by profile."""
        with self._lock:
            for keys in companies:
                self._companies.update(self._norm(k) for k in keys if k)
            self._people.update(self._norm(p) for p in people if p)
            self._save()

    def count(self) -> int:
        """How many companies are remembered."""
        with self._lock:
            return len(self._companies)

    def _norm(self, text: str) -> str:
        return self.ALNUM.sub("", text.lower().removeprefix("https://").removeprefix("www."))

    def _load(self) -> None:
        if self._path is None or not self._path.exists():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            self._companies = {str(c) for c in data.get("companies", [])}
            self._people = {str(p) for p in data.get("people", [])}
        except (OSError, ValueError, AttributeError):
            logger.warning("the lead history could not be read; starting it again", exc_info=True)

    def _save(self) -> None:
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._path.with_suffix(".tmp")
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(
                    {"companies": sorted(self._companies), "people": sorted(self._people)}, handle
                )
            temporary.replace(self._path)
        except OSError:
            logger.warning("the lead history could not be saved", exc_info=True)


class PatternBook:
    """How each company builds its addresses, once a test showed it (``first.last``, ``f.last``...).

    Learned when a mailbox built by a pattern was found to exist; the next person at that company
    starts with it. A file of its own (``0600``) in the data folder.
    """

    def __init__(self, path: Path | None) -> None:
        """Create it.

        Args:
            path: The file; ``None`` keeps it in memory only.
        """
        self._path = path
        self._lock = threading.Lock()
        self._patterns: dict[str, str] = {}
        if path is not None and path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                self._patterns = {str(k): str(v) for k, v in loaded.items()}
            except (OSError, ValueError, AttributeError):
                logger.warning("the e-mail pattern book could not be read", exc_info=True)

    def pattern_of(self, domain: str) -> str:
        """The pattern learned for ``domain``, or ``""``."""
        with self._lock:
            return self._patterns.get(domain.lower(), "")

    def learn(self, domain: str, pattern: str) -> None:
        """Remember that ``domain`` builds its addresses as ``pattern``."""
        with self._lock:
            self._patterns[domain.lower()] = pattern
            if self._path is None:
                return
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self._path.with_suffix(".tmp")
                descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                    json.dump(self._patterns, handle)
                temporary.replace(self._path)
            except OSError:
                logger.warning("the e-mail pattern book could not be saved", exc_info=True)
