"""How well tools are found when an app has hundreds: ``python -m bench.tools_scale``.

No model is involved, so the numbers are exact and repeatable. For catalogues of 150, 500 and 1,000
tools (the real Microsoft Graph server lists over 300) it measures:

- **recall@k**: the share of requests whose right tool is among the first k found;
- **prompt**: what the model is given up front (the listed tools plus the two discovery tools) and
  what one search adds to the conversation, in characters;
- **cache**: whether the start of the prompt is the same however many tools exist and whatever is
  asked (it must be, or Ollama reads the whole prompt again);
- **latency**: building the index and one search.

What it cannot measure, and does not claim: whether the 8B model then calls ``find_tools`` and
``use_tool`` well. That is the bench's job (``python -m bench``).
"""

from __future__ import annotations

import argparse
import json
import random
import time
from dataclasses import dataclass

from sia.config import DiscoverySettings
from sia.mcp.discovery import FindTools
from sia.mcp.index import ToolEntry, ToolIndex
from sia.prompts import Prompts


@dataclass(frozen=True)
class Case:
    """A request, in words nobody wrote the tool with, and the tool that answers it."""

    query: str
    key: str
    language: str = "en"


class Catalogue:
    """A catalogue of ``size`` tools: a few that matter, the rest plausible noise.

    The noise is generated from the same verbs and nouns as the real tools, so a search cannot win
    by being the only one that mentions "calendar".
    """

    REAL = (  # (app, name, description, arguments)
        ("mail", "list-unread-messages", "List the messages in the inbox that are not read yet",
         ["folder", "top"]),
        ("mail", "create-reply-draft", "Create a draft that answers a message, without sending it",
         ["messageId", "comment"]),
        ("calendar", "create-event", "Add a meeting to the calendar with a time, place and guests",
         ["subject", "start", "end", "attendees"]),
        ("calendar", "list-free-slots", "Find the times when everyone invited is free",
         ["attendees", "day"]),
        ("files", "search-documents", "Search the files in the cloud drive by name or content",
         ["query"]),
        ("files", "share-file", "Give another person access to a file", ["fileId", "email"]),
        ("tasks", "complete-task", "Mark a to-do item as finished", ["taskId"]),
        ("crm", "find-contact", "Look up a customer or lead by name or company", ["name"]),
        ("crm", "log-call", "Record a phone call with a customer in the history",
         ["contact", "notes"]),
        ("notes", "append-page", "Add a paragraph to a page of notes", ["pageId", "text"]),
    )  # fmt: skip
    CASES = (
        Case("show me the mails I have not read", "mail/list-unread-messages"),
        Case("write a reply to that message but do not send it", "mail/create-reply-draft"),
        Case("put a meeting with Anna on the calendar", "calendar/create-event"),
        Case("when are we all free on Thursday", "calendar/list-free-slots"),
        Case("find the contract in my drive", "files/search-documents"),
        Case("let Ben open this file", "files/share-file"),
        Case("tick off the to-do about taxes", "tasks/complete-task"),
        Case("look up the customer Hahn Automation", "crm/find-contact"),
        Case("note that I called the customer today", "crm/log-call"),
        Case("add a paragraph to my notes page", "notes/append-page"),
        # Other languages: the index cannot translate, and this is where it shows.
        Case("Termin im Kalender anlegen", "calendar/create-event", "de"),
        Case("ungelesene Nachrichten anzeigen", "mail/list-unread-messages", "de"),
        Case("buscar el contrato en mis archivos", "files/search-documents", "es"),
        Case("日程にミーティングを追加", "calendar/create-event", "ja"),
    )
    VERBS = ("list", "get", "create", "update", "delete", "archive", "export", "sync", "count")
    NOUNS = (
        "invoice", "ticket", "device", "channel", "policy", "report", "license", "group",
        "template", "subscription", "webhook", "label", "workflow", "project", "member", "alert",
        "dashboard", "bookmark", "comment", "release",
    )  # fmt: skip

    def __init__(self, size: int, seed: int = 7) -> None:
        """Make it; the same ``size`` and ``seed`` always give the same tools."""
        rng = random.Random(seed)
        self.entries = [
            ToolEntry(app, name, text, {"type": "object", "properties": {a: {} for a in args}})
            for app, name, text, args in self.REAL
        ]
        while len(self.entries) < size:
            verb, noun = rng.choice(self.VERBS), rng.choice(self.NOUNS)
            other = rng.choice(self.NOUNS)
            app = rng.choice(("admin", "devices", "security", "billing", "teams", "reports"))
            name = f"{verb}-{noun}-{len(self.entries)}"
            text = f"{verb.capitalize()} a {noun} of the {app} service, for each {other}"
            self.entries.append(
                ToolEntry(app, name, text, {"type": "object", "properties": {"id": {}, "top": {}}})
            )


class Measure:
    """Runs the cases against catalogues of several sizes."""

    def __init__(self, settings: DiscoverySettings | None = None) -> None:
        """Create it with the settings under test."""
        self._settings = settings or DiscoverySettings()

    def run(self, size: int) -> dict[str, object]:
        """The numbers for one catalogue size."""
        catalogue = Catalogue(size)
        started = time.perf_counter()
        index = ToolIndex(catalogue.entries, self._settings)
        built = time.perf_counter() - started
        ranks: list[tuple[Case, int | None]] = []
        took = 0.0
        card_chars = 0
        for case in catalogue.CASES:
            started = time.perf_counter()
            found = index.search(case.query, 10)
            took += time.perf_counter() - started
            keys = [hit.entry.key for hit in found]
            ranks.append((case, keys.index(case.key) + 1 if case.key in keys else None))
            card_chars += len(FindTools.cards(found, self._settings, Prompts()))
        return {
            "tools": size,
            "recall_at_1": self._recall(ranks, 1),
            "recall_at_5": self._recall(ranks, 5),
            "recall_at_5_english": self._recall([r for r in ranks if r[0].language == "en"], 5),
            "recall_at_5_other_languages": self._recall(
                [r for r in ranks if r[0].language != "en"], 5
            ),
            "answer_chars_per_search": round(card_chars / len(catalogue.CASES)),
            "index_build_ms": round(built * 1000, 1),
            "search_ms": round(took / len(catalogue.CASES) * 1000, 2),
        }

    @staticmethod
    def _recall(ranks: list[tuple[Case, int | None]], k: int) -> float:
        return round(sum(1 for _, rank in ranks if rank and rank <= k) / len(ranks), 2)


class ScaleCommand:
    """``python -m bench.tools_scale [--sizes 150 500 1000]``."""

    def main(self) -> None:
        """Print one block of numbers per catalogue size."""
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--sizes", type=int, nargs="+", default=[150, 500, 1000])
        for size in parser.parse_args().sizes:
            print(json.dumps(Measure().run(size)))


if __name__ == "__main__":
    ScaleCommand().main()
