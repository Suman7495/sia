"""Fakes for testing background tasks: a scripted model, search, pages, apps, and a rig."""

from __future__ import annotations

import json
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from xml.etree import ElementTree

from sia.config import ExecutionSettings, JobSettings
from sia.execution.executor import Executor
from sia.execution.grants import Grants
from sia.execution.policy import Policy, ToolInfo
from sia.jobs import (
    Approvals,
    JobKinds,
    JobRecord,
    JobRunner,
    JobServices,
    OutputFolder,
)
from sia.mcp.hub import ServerStatus
from sia.prompts import JobPrompts, Prompts
from sia.tools.web import PageContent, SearchHit, WebError

PROMPTS = JobPrompts()
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
FAST = JobSettings(model_seconds=5, model_tries=2, model_backoff_seconds=0.01)


def sheet_rows(path: Path) -> list[list[str]]:
    """Read an Excel file written by XlsxWriter back as rows of text (empty cells are left out)."""
    with zipfile.ZipFile(path) as archive:
        root = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    rows: list[list[str]] = []
    for row in root.iter(f"{{{NS['m']}}}row"):
        cells = []
        for cell in row:
            text = "".join(t.text or "" for t in cell.iter(f"{{{NS['m']}}}t"))
            value = cell.find("m:v", NS)
            cells.append(text or ((value.text or "") if value is not None else ""))
        rows.append(cells)
    return rows


def sheet_table(path: Path) -> list[dict[str, str]]:
    """The rows of a sheet as dicts by column name (empty cells are ''), header excluded."""
    with zipfile.ZipFile(path) as archive:
        root = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    table: list[list[str]] = []
    for row in root.iter(f"{{{NS['m']}}}row"):
        cells: dict[int, str] = {}
        for cell in row:
            letters = "".join(c for c in cell.get("r", "") if c.isalpha())
            index = 0
            for letter in letters:
                index = index * 26 + ord(letter) - 64
            text = "".join(t.text or "" for t in cell.iter(f"{{{NS['m']}}}t"))
            value = cell.find("m:v", NS)
            cells[index - 1] = text or ((value.text or "") if value is not None else "")
        width = max(cells, default=-1) + 1
        table.append([cells.get(i, "") for i in range(width)])
    header = table[0]
    return [
        {header[i]: (row[i] if i < len(row) else "") for i in range(len(header))}
        for row in table[1:]
    ]


class ScriptedModel:
    """A chat model that answers by the first rule whose key is in the system prompt.

    A rule's answer is text, a function of the user's text, or an exception (raised).
    """

    def __init__(self, *rules: tuple[str, Any]) -> None:
        self.rules = list(rules)
        self.calls: list[tuple[str, str]] = []

    def invoke(self, messages: list[Any]) -> Any:
        system, text = messages[0].content, messages[1].content
        self.calls.append((system, text))
        for key, reply in self.rules:
            if key in system:
                if isinstance(reply, BaseException):
                    raise reply
                return SimpleNamespace(text=reply(text) if callable(reply) else reply)
        return SimpleNamespace(text="")

    def asked(self, key: str) -> list[str]:
        return [text for system, text in self.calls if key in system]


class FakeBackend:
    """Search results by a word in the query; a result may also be an exception to raise."""

    def __init__(self, results: dict[str, Any] | None = None) -> None:
        self.results = results or {}
        self.queries: list[str] = []

    def hits(self, query: str) -> list[SearchHit]:
        self.queries.append(query)
        for key, hits in self.results.items():
            if key in query:
                if isinstance(hits, BaseException):
                    raise hits
                return hits
        raise WebError("nothing")


class FakeReader:
    """Pages by address; an address that is not there fails like a missing page."""

    def __init__(self, pages: dict[str, Any]) -> None:
        self.pages = pages
        self.fetched: list[str] = []

    def fetch(self, url: str) -> PageContent:
        self.fetched.append(url)
        page = self.pages.get(url)
        if page is None:
            raise WebError("no page")
        if isinstance(page, BaseException):
            raise page
        return PageContent("title", page)


class FakeHub:
    """Connected apps, each with the tools it offers (and their argument schemas).

    ``answers`` gives what a tool returns (JSON), ``failures`` what it raises or answers as an
    error: an exception, or a string for an error result. Every call is recorded.
    """

    def __init__(
        self,
        servers: dict[str, list[str]],
        answers: dict[str, Any],
        schemas: dict[str, dict[str, Any]] | None = None,
        failures: dict[str, Any] | None = None,
        needs_sign_in: tuple[str, ...] = (),
    ) -> None:
        self.servers = servers
        self.answers = answers
        self.schemas = schemas or {}
        self.failures = failures or {}
        self.needs_sign_in = needs_sign_in
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def status(self) -> list[ServerStatus]:
        out = []
        for name in self.servers:
            status = ServerStatus(name, connected=True)
            status.needs_sign_in = name in self.needs_sign_in
            out.append(status)
        return out

    def tool_schema(self, server: str, tool: str) -> dict[str, Any]:
        """What the real hub gives: the tool's own input schema."""
        for remote in self.tools(server):
            if remote.name == tool:
                return dict(remote.input_schema)
        return {}

    def tools(self, server: str) -> list[Any]:
        return [
            SimpleNamespace(
                name=name,
                input_schema=self.schemas.get(name)
                if "type" in (self.schemas.get(name) or {})
                else {"properties": self.schemas.get(name, {})},
            )
            for name in self.servers[server]
        ]

    def call(self, server: str, tool: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((server, tool, arguments))
        failure = self.failures.get(tool)
        if isinstance(failure, BaseException):
            raise failure
        if isinstance(failure, str):
            part = SimpleNamespace(type="text", text=failure)
            return SimpleNamespace(content=[part], is_error=True)
        answer = self.answers.get(tool, {})
        if callable(answer):
            answer = answer(arguments)
        part = SimpleNamespace(
            type="text", text=answer if isinstance(answer, str) else json.dumps(answer)
        )
        return SimpleNamespace(content=[part], is_error=False)

    def made(self, tool: str) -> list[dict[str, Any]]:
        return [args for _, name, args in self.calls if name == tool]


class FakeCatalog:
    """The policy's view of a ``FakeHub``: every tool offered; those that only look are reads."""

    READS = ("list", "get", "search", "find", "notion-search", "notion-fetch")

    def __init__(self, hub: FakeHub | None) -> None:
        self.hub = hub

    def lookup(self, server: str, tool: str) -> ToolInfo | None:
        if self.hub is None or tool not in self.hub.servers.get(server, []):
            return None
        return ToolInfo(False, True, tool.startswith(self.READS))


class FakeMailDomains:
    """Which domains take mail (``None``: unknown); a domain not listed takes mail."""

    def __init__(self, answers: dict[str, bool | None] | None = None) -> None:
        self.answers = answers or {}

    def accepts_mail(self, domain: str) -> bool | None:
        return self.answers.get(domain, True)


class Rig:
    """Everything a task needs, made of fakes, and a way to run one to its end."""

    def __init__(
        self,
        tmp_path: Path,
        model: ScriptedModel,
        backend: FakeBackend | None = None,
        reader: FakeReader | None = None,
        hub: FakeHub | None = None,
        settings: JobSettings | None = None,
        researcher: Any = None,
        history: Path | None = None,
        personal: Any = None,
        leads: Any = None,
        mail_domains: Any = None,
        linkedin: Any = None,
        linkedin_log: Any = None,
        mailbox: Any = None,
        patterns: Any = None,
    ) -> None:
        self.model = model
        self.settings = settings or FAST
        self.approvals = Approvals(5)
        self.outputs = OutputFolder(tmp_path / "out")
        self.services = JobServices(
            model=lambda: model,  # type: ignore[arg-type, return-value]
            backend=backend,
            reader=reader,
            researcher=researcher,
            hub=hub,  # type: ignore[arg-type]
            personal=personal,
            settings=self.settings,
            prompts=PROMPTS,
            outputs=self.outputs,
            approvals=self.approvals,
            executor=Executor(
                Policy(Grants(), FakeCatalog(hub)),
                ExecutionSettings(),
                Prompts(),
                self.approvals,
                hub=lambda: hub,  # type: ignore[arg-type, return-value]
            ),
            execution=ExecutionSettings(),
            leads=leads,
            mail_domains=mail_domains,
            linkedin=linkedin,
            linkedin_log=linkedin_log,
            mailbox=mailbox,
            patterns=patterns,
        )
        self.runner = JobRunner(JobKinds.factories(), self.services, history)

    def run(
        self,
        kind: str,
        request: str,
        answers: tuple[bool | int | str, ...] = (),
        seconds: float = 20,
    ) -> JobRecord:
        """Run a task; answer its questions in order with ``answers`` (yes if none left)."""
        record = self.runner.start(kind, request)
        self.wait(record, answers, seconds)
        return record

    def wait(
        self, record: JobRecord, answers: tuple[bool | int | str, ...] = (), seconds: float = 20
    ) -> None:
        """Answer the task's questions in turn.

        ``True``/``False`` is yes/no (a question with options takes the first one on yes), a number
        is the option picked, text is an answer typed instead.
        """
        deadline = time.monotonic() + seconds
        replies = list(answers)
        while record.open and time.monotonic() < deadline:
            for item in self.approvals.pending():
                reply = replies.pop(0) if replies else True
                if isinstance(reply, str):
                    self.approvals.answer(item.id, True, text=reply)
                elif isinstance(reply, bool):
                    self.approvals.answer(item.id, reply, choice=0 if item.options else None)
                else:
                    self.approvals.answer(item.id, True, choice=reply)
            time.sleep(0.02)
        assert not record.open, "the task did not finish"


def wait_until(check: Any, seconds: float = 5) -> bool:
    """Wait until ``check()`` is true; return whether it became so in time."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.01)
    return bool(check())


def in_thread(work: Any) -> threading.Thread:
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread
