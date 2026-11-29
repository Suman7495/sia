"""What the user's company is: written once by the user, known to Sia in every task."""

from __future__ import annotations

import json

from sia.config import MemorySettings
from sia.memory.database import MemoryDatabase
from sia.prompts import Prompts


class CompanyProfile:
    """The company's details (website, product docs, registration number, customers...).

    The details are typed by the user in the dashboard, so unlike a remembered fact they are
    never picked up from a web page or an email. They are kept in the ``profile`` table of the
    memory file, and told to the model as information.
    """

    KEY = "company"

    def __init__(self, database: MemoryDatabase, settings: MemorySettings) -> None:
        """Create the profile.

        Args:
            database: Where it is kept.
            settings: Which details there are and how long they may be.
        """
        self._db = database
        self._settings = settings

    def fields(self) -> list[dict[str, str]]:
        """Every detail, in order, with its label and what is written now."""
        values = self.values()
        return [
            {"key": key, "label": label, "value": values.get(key, "")}
            for key, label in self._settings.company_fields
        ]

    def values(self) -> dict[str, str]:
        """The details that have text, by key."""
        rows = self._db.execute("SELECT value FROM profile WHERE key = ?", (self.KEY,))
        if not rows:
            return {}
        try:
            data = json.loads(rows[0]["value"])
        except ValueError:
            return {}
        known = dict(self._settings.company_fields)
        return {
            key: value for key, value in data.items() if key in known and isinstance(value, str)
        }

    def save(self, values: dict[str, str]) -> None:
        """Replace the details with ``values`` (unknown keys ignored; text trimmed and cut)."""
        known = dict(self._settings.company_fields)
        clean = {
            key: text.strip()[: self._settings.company_field_chars]
            for key, text in values.items()
            if key in known and isinstance(text, str) and text.strip()
        }
        self._db.changed(
            "INSERT INTO profile(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (self.KEY, json.dumps(clean)),
        )

    def block(self, prompts: Prompts) -> str:
        """The text for the system prompt, or empty if nothing is written.

        It is the same from message to message until the user edits it, so the model's
        cache of the start of the prompt stays valid.
        """
        values = self.values()
        lines: list[str] = []
        used = 0
        for key, label in self._settings.company_fields:
            text = " ".join(values.get(key, "").split())
            if not text:
                continue
            line = f"- {label}: {text}"
            if used + len(line) > self._settings.company_inject_chars:
                break
            lines.append(line)
            used += len(line)
        return prompts.company_block.format(lines="\n".join(lines)) if lines else ""

    def clear(self) -> None:
        """Forget the details."""
        self._db.changed("DELETE FROM profile WHERE key = ?", (self.KEY,))
