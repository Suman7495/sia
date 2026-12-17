"""Finding a tool among many: a lexical index over the tools the user allowed.

The model sees a short list of tools; the rest are reached by describing what is wanted. The
index is plain BM25 over the tool's name, description and argument names, built in memory from
what the apps list (no model request, no download, about a millisecond a query at a thousand
tools). It treats text generically, not as English: words are split on anything that is not a
letter or digit, camel case and snake case are split, accents are folded, and Chinese, Japanese
and Korean text is indexed in pairs of characters because it has no spaces.

It cannot bridge languages: "Besprechungen" does not find "meetings". That limit is measured in
``bench/tools_scale.py``; an embedding model is added only if the measurement justifies it.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, ClassVar

from sia.config import DiscoverySettings


@dataclass(frozen=True)
class ToolEntry:
    """One tool of one app, with its complete schema (validation uses it, the model does not)."""

    app: str
    name: str
    description: str
    schema: dict[str, Any]
    reads: bool = False

    @property
    def key(self) -> str:
        """The tool's identity across apps: ``app/name``."""
        return f"{self.app}/{self.name}"

    @property
    def required(self) -> list[str]:
        """The arguments the tool cannot run without."""
        found = self.schema.get("required")
        return [str(item) for item in found] if isinstance(found, list) else []

    @property
    def arguments(self) -> list[str]:
        """Every argument name the tool takes."""
        found = self.schema.get("properties")
        return [str(name) for name in found] if isinstance(found, dict) else []


@dataclass(frozen=True)
class Hit:
    """A tool that matched a search, and how well."""

    entry: ToolEntry
    score: float


@dataclass
class _Document:
    entry: ToolEntry
    terms: Counter[str]
    length: int = 0
    postings: set[str] = field(default_factory=set)


class Tokens:
    """Turns text into index words, without assuming a language."""

    CAMEL: ClassVar[re.Pattern[str]] = re.compile(
        r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])"
    )
    WORD: ClassVar[re.Pattern[str]] = re.compile(r"[^\W_]+", re.UNICODE)
    #: Scripts written without spaces between words.
    UNSPACED: ClassVar[re.Pattern[str]] = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯]+")

    def __init__(self, stem: int) -> None:
        """Create it; ``stem`` is the prefix length that long words are also indexed by."""
        self._stem = stem

    def of(self, text: str) -> list[str]:
        """The words of ``text``, folded, with the extra forms the index matches on."""
        words: list[str] = []
        for chunk in self.WORD.findall(self.CAMEL.sub(" ", text)):
            folded = self._fold(chunk)
            if self.UNSPACED.fullmatch(folded):
                words.extend(self._pairs(folded))
                continue
            if len(folded) < 2:
                continue
            words.append(folded)
            if self._stem and len(folded) > self._stem + 1:
                words.append(folded[: self._stem] + "~")
        return words

    @staticmethod
    def _fold(word: str) -> str:
        text = unicodedata.normalize("NFKD", word.lower())
        return "".join(ch for ch in text if not unicodedata.combining(ch))

    @staticmethod
    def _pairs(word: str) -> list[str]:
        if len(word) == 1:
            return [word]
        return [word[i : i + 2] for i in range(len(word) - 1)]


class ToolIndex:
    """BM25 over a set of tools. Build it once per set of connected apps; search it often."""

    def __init__(self, entries: list[ToolEntry], settings: DiscoverySettings) -> None:
        """Index ``entries``.

        Args:
            entries: The tools the user allowed the model to use (the index adds no authority:
                a tool that is not here cannot be found, and the executor checks again to run it).
            settings: The weights.
        """
        self._settings = settings
        self._tokens = Tokens(settings.stem)
        self._entries = {entry.key: entry for entry in entries}
        self._docs: list[_Document] = []
        frequency: Counter[str] = Counter()
        for entry in entries:
            terms = self._terms(entry)
            doc = _Document(entry, terms, sum(terms.values()), set(terms))
            self._docs.append(doc)
            frequency.update(doc.postings)
        self._count = len(self._docs)
        self._average = sum(doc.length for doc in self._docs) / self._count if self._count else 0.0
        self._idf = {
            word: math.log(1 + (self._count - n + 0.5) / (n + 0.5)) for word, n in frequency.items()
        }

    def __len__(self) -> int:
        """How many tools are indexed."""
        return self._count

    @property
    def entries(self) -> list[ToolEntry]:
        """Every indexed tool."""
        return [doc.entry for doc in self._docs]

    def get(self, key: str) -> ToolEntry | None:
        """The tool called ``app/name`` exactly, or ``None``."""
        return self._entries.get(key)

    def named(self, name: str) -> list[ToolEntry]:
        """Every tool called ``name`` in any app (a bare name can mean more than one)."""
        return [entry for entry in self._entries.values() if entry.name == name]

    def search(self, query: str, limit: int | None = None) -> list[Hit]:
        """The tools that fit ``query`` best, best first; none when no word of it is known."""
        wanted = Counter(self._tokens.of(query))
        if not wanted or not self._count:
            return []
        k1, b = self._settings.k1, self._settings.b
        hits: list[Hit] = []
        for doc in self._docs:
            score = 0.0
            for word, times in wanted.items():
                frequency = doc.terms.get(word)
                if not frequency:
                    continue
                norm = frequency * (k1 + 1)
                norm /= frequency + k1 * (1 - b + b * doc.length / (self._average or 1))
                score += self._idf.get(word, 0.0) * norm * (1 + math.log(times))
            if score > 0:
                hits.append(Hit(doc.entry, score))
        hits.sort(key=lambda hit: (-hit.score, hit.entry.key))
        return hits[: limit or self._settings.top]

    def _terms(self, entry: ToolEntry) -> Counter[str]:
        settings = self._settings
        terms: Counter[str] = Counter()
        for word in self._tokens.of(entry.name):
            terms[word] += settings.name_weight
        for word in self._tokens.of(entry.description):
            terms[word] += 1
        for argument in entry.arguments:
            for word in self._tokens.of(argument):
                terms[word] += settings.arguments_weight
        return terms
