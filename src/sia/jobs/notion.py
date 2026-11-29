"""The notes app (Notion, through its connected app): finding pages and making one."""

from __future__ import annotations

import contextlib
import json
import re
from dataclasses import dataclass
from typing import Any, ClassVar

from sia.jobs.core import JobContext, JobFailed
from sia.jobs.schema import Schema


@dataclass
class NotionPage:
    """A page the notes app found.

    Attributes:
        title: Its title.
        url: Its address.
    """

    title: str
    url: str


class Notion:
    """Searches the notes app and creates pages in it, shaped as its tools' schemas say."""

    URL: ClassVar[re.Pattern[str]] = re.compile(
        r"https://(?:www\.)?notion\.(?:so|com|site)/[^\s\"')>\]]+"
    )
    LINK: ClassVar[re.Pattern[str]] = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
    TITLE_KEYS: ClassVar[tuple[str, ...]] = ("title", "name")

    def __init__(self, ctx: JobContext, app: str) -> None:
        """Create it.

        Args:
            ctx: The task's context.
            app: The connected notes app.
        """
        self._ctx = ctx
        self._app = app

    def search(self, query: str) -> list[NotionPage]:
        """The pages that match ``query``.

        Raises:
            JobFailed: If the app refused (its own message), or JobBlocked if it is signed out.
        """
        tool = self._ctx.settings.notion_search_tool
        known = self._ctx.arguments(self._app, tool)
        name = next((n for n in known if n == "query"), None) or next(
            (n for n in known if "query" in n.lower()), "query"
        )
        return self.parse(self._ctx.call(self._app, tool, {name: query}))

    ID: ClassVar[re.Pattern[str]] = re.compile(
        r"([0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12})(?![0-9a-f])", re.I
    )

    @classmethod
    def page_id(cls, address: str) -> str:
        """The id at the end of a page's address (empty if there is none)."""
        found = cls.ID.findall(address.split("?")[0])
        return found[-1] if found else ""

    def create_page(self, title: str, content: str, parent: NotionPage | None = None) -> str:
        """Make a page with ``title`` and Markdown ``content``; return what the app answered.

        Args:
            title: The page's title.
            content: Its text, in Markdown.
            parent: The page to make it inside; ``None`` makes it at the top of the workspace.

        Raises:
            JobFailed: If the app refused.
        """
        tool = self._ctx.settings.notes_page_tool
        schema = self._ctx.schema(self._app, tool)
        properties = Schema.properties(schema)
        page: dict[str, Any] = {"properties": {"title": title}, "content": content}
        arguments: dict[str, Any]
        if properties and "pages" not in properties:
            flat = {"title": title, "content": content}
            arguments = {k: v for k, v in flat.items() if k in properties}
            if not arguments:
                raise JobFailed(self._ctx.prompts.notes_shape.format(app=self._app))
        else:
            arguments = {"pages": [page]}
        identifier = self.page_id(parent.url) if parent else ""
        if identifier and (not properties or "parent" in properties):
            place: dict[str, Any] = {"page_id": identifier}
            # Some versions of the app want the kind of parent named too: the schema says.
            if "type" in Schema.properties(properties["parent"]):
                place["type"] = Schema.choose(
                    Schema.properties(properties["parent"])["type"], "page_id", "page_id"
                )
            arguments["parent"] = place
        return self._ctx.call(self._app, tool, arguments)

    @classmethod
    def parse(cls, text: str) -> list[NotionPage]:
        """The pages in a search answer: JSON with titles and addresses, else links."""
        found: list[NotionPage] = []
        with contextlib.suppress(ValueError):
            cls._walk(json.loads(text), found)
        if not found:
            for title, url in cls.LINK.findall(text):
                found.append(NotionPage(title.strip(), url))
            seen = {p.url for p in found}
            for line in text.splitlines():
                match = cls.URL.search(line)
                if match and match.group(0) not in seen:
                    seen.add(match.group(0))
                    title = cls.URL.sub("", line).strip(" -*:|<>\"'")
                    found.append(NotionPage(title or match.group(0), match.group(0)))
        unique: dict[str, NotionPage] = {}
        for page in found:
            unique.setdefault(page.url, page)
        return list(unique.values())

    @classmethod
    def _walk(cls, node: Any, found: list[NotionPage]) -> None:
        if isinstance(node, list):
            for item in node:
                cls._walk(item, found)
        elif isinstance(node, dict):
            title = next((str(node[k]) for k in cls.TITLE_KEYS if isinstance(node.get(k), str)), "")
            url = node.get("url") if isinstance(node.get("url"), str) else ""
            if not url and isinstance(node.get("id"), str) and title:
                url = "https://www.notion.so/" + node["id"].replace("-", "")
            if title and url:
                found.append(NotionPage(title, url))
                return
            for value in node.values():
                cls._walk(value, found)
