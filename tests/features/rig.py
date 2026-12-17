"""What the feature tests stand on: the real server, with a fake model and a fake internet.

A feature test goes in where a client goes in (``POST /v1/chat``, ``/v1/write``, ``/v1/tasks``)
and checks what comes out (the reply, the file, the draft, the page the model was shown). Nothing
between is replaced except the two things that cannot run offline: the chat model and the network.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from pydantic import Field

from helpers import RecordingFakeModel
from jobs_helpers import ScriptedModel
from sia.agent.models import ModelFactory
from sia.config import JobSettings, ServerSettings, SiaConfig
from sia.mcp import McpConfigFile, McpServerConfig
from sia.mcp.presets import McpPresets
from sia.server.app import SiaServer
from sia.server.service import ServiceState
from sia.tools.system import SystemTools
from sia.tools.web import DuckDuckGoBackend, SearchHit, UrlGuard

PORT = 8927
TOKEN = "feature-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PUBLIC_ADDRESS = "93.184.216.34"

FORECAST = {
    "current": {
        "time": "2026-12-06T10:00",
        "temperature_2m": 4.2,
        "apparent_temperature": 1.0,
        "relative_humidity_2m": 80,
        "precipitation": 0.0,
        "weather_code": 3,
        "wind_speed_10m": 12.0,
    },
    "daily": {
        "time": ["2026-12-06", "2026-12-07", "2026-12-08"],
        "weather_code": [3, 61, 0],
        "temperature_2m_max": [6.0, 7.0, 9.0],
        "temperature_2m_min": [2.0, 3.0, 1.0],
        "precipitation_probability_max": [40, 80, 0],
    },
}
CITIES = {
    "Darmstadt": ("Darmstadt", "Hesse", "Germany", 49.87, 8.65),
    "Berlin": ("Berlin", "Berlin", "Germany", 52.52, 13.40),
}


class FixedReplyModel(RecordingFakeModel):
    """A chat model that always gives the same reply, however often it is asked.

    It records every message list it was given, so a test can read what the agent showed it.
    """

    reply: str = "Fine."
    #: Rounds of tool calls: round 0 is asked first, round 1 after its results, and so on.
    rounds: list[list[dict[str, Any]]] = Field(default_factory=list)
    #: Tool calls are made only while a test is asking: warm-ups and rebuilds must not call tools.
    armed: bool = False
    #: When set, a reply waits for this event before it is given (a reply that takes a while).
    hold: Any = None

    def _answer(self, messages: list[BaseMessage]) -> AIMessage:
        done = 0
        for message in reversed(messages):
            if message.type == "human":
                break
            done += message.type == "ai" and bool(getattr(message, "tool_calls", None))
        if self.armed and done < len(self.rounds):
            return AIMessage(content="", tool_calls=self.rounds[done])
        return AIMessage(content=self.reply)

    def _generate(self, messages: list[BaseMessage], *_args: Any, **_kwargs: Any) -> ChatResult:
        self.seen_messages.append(messages)
        return ChatResult(generations=[ChatGeneration(message=self._answer(messages))])

    def _stream(
        self, messages: list[BaseMessage], *_args: Any, **_kwargs: Any
    ) -> Iterator[ChatGenerationChunk]:
        self.seen_messages.append(messages)
        if self.hold is not None:
            self.hold.wait(10)
        message = self._answer(messages)
        chunk = AIMessageChunk(
            content=message.content,
            tool_call_chunks=[
                {"name": c["name"], "args": json.dumps(c["args"]), "id": c["id"], "index": i}
                for i, c in enumerate(message.tool_calls)
            ],
        )
        yield ChatGenerationChunk(message=chunk)

    def last_user_text(self) -> str:
        """The newest human message of the newest request, as text."""
        for messages in reversed(self.seen_messages):
            texts = [m.text for m in messages if m.type == "human"]
            if texts:
                return texts[-1]
        return ""

    def system_text(self) -> str:
        """The system prompt of the newest request."""
        for messages in reversed(self.seen_messages):
            texts = [m.text for m in messages if m.type == "system"]
            if texts:
                return texts[0]
        return ""


@dataclass
class Internet:
    """The web as the tests see it: a search result list, pages by address, weather by city."""

    search: Callable[[str], list[SearchHit]] | list[SearchHit] = field(default_factory=list)
    pages: dict[str, str] = field(default_factory=dict)
    requested: list[str] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)

    def hits(self, query: str) -> list[SearchHit]:
        """What the search engine answers to ``query``."""
        self.queries.append(query)
        return self.search(query) if callable(self.search) else list(self.search)

    def respond(self, request: httpx.Request) -> httpx.Response:
        """The answer to one HTTP request."""
        url = str(request.url)
        host = request.url.host
        self.requested.append(url)
        if host == "geocoding-api.open-meteo.com":
            # Like the real service: "Berlin, Germany" finds Berlin.
            wanted = request.url.params.get("name", "").split(",")[0].strip()
            found = CITIES.get(wanted)
            if not found:
                return httpx.Response(200, json={})
            name, region, country, lat, lon = found
            result = {
                "name": name,
                "admin1": region,
                "country": country,
                "latitude": lat,
                "longitude": lon,
            }
            return httpx.Response(200, json={"results": [result]})
        if host == "api.open-meteo.com":
            return httpx.Response(200, json=FORECAST)
        if host.endswith("wikipedia.org"):
            return httpx.Response(200, json={"query": {"search": []}})
        page = self.pages.get(url.split("#")[0])
        if page is None:
            return httpx.Response(404, text="not found")
        return httpx.Response(200, text=page, headers={"content-type": "text/html; charset=utf-8"})


def article(title: str, *paragraphs: str) -> str:
    """A web page with a headline and paragraphs, long enough for the extractor to keep."""
    body = "".join(f"<p>{text}</p>" for text in paragraphs)
    return (
        f"<html><head><title>{title}</title></head><body><article><h1>{title}</h1>"
        f"{body}</article></body></html>"
    )


@pytest.fixture(name="internet")
def internet_fixture(monkeypatch: pytest.MonkeyPatch) -> Internet:
    """The fake web, switched on: search, public addresses and page and weather requests."""
    net = Internet()
    monkeypatch.setattr(DuckDuckGoBackend, "_ddgs_search", lambda _self, q, _limit: net.hits(q))
    monkeypatch.setattr(UrlGuard, "_resolve", staticmethod(lambda _host: [PUBLIC_ADDRESS]))

    def handle(_transport: Any, request: httpx.Request) -> httpx.Response:
        if request.url.host in ("127.0.0.1", "localhost", "testserver"):
            return _LOCAL(_transport, request)
        return net.respond(request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    return net


_LOCAL = httpx.HTTPTransport.handle_request


class RecordingRunner:
    """Stands in for the Mac: nothing is opened or played, every command is written down.

    A question whether a player is running is answered yes, so media commands go through.
    """

    def __init__(self) -> None:
        self.commands: list[list[str]] = []

    def run(self, arguments: list[str]) -> str:
        """Record ``arguments`` and answer like a Mac with Music running."""
        self.commands.append(list(arguments))
        return "true" if "is running" in " ".join(arguments) else ""


class Reply:
    """What one chat message gave back: the words, the tools that ran, the status lines."""

    def __init__(self, events: list[tuple[str, dict[str, Any]]]) -> None:
        self.events = events
        self.text = "".join(d.get("text", "") for name, d in events if name == "token")
        self.tools = [
            d["name"] for name, d in events if name == "tool" and d.get("state") == "started"
        ]
        self.status = [d.get("text", "") for name, d in events if name == "status"]
        self.errors = [d for name, d in events if name == "error"]


class Product:
    """A Sia server of its own, assembled by the same code ``sia serve`` uses.

    Only the chat model and the network are replaced. The data folder is a temporary one, so
    the token, memory, saved apps and task history are the real ones, in it. Use it as a context
    manager. ``model`` is the chat model's stand-in; ``task_model`` the one background tasks use.
    """

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        reply: str = "Fine.",
        tool_calls: list[dict[str, Any]] | None = None,
        rounds: list[list[dict[str, Any]]] | None = None,
        task_model: ScriptedModel | None = None,
        apps: list[McpServerConfig] | None = None,
        jobs: JobSettings | None = None,
        live: bool = False,
        **config: Any,
    ) -> None:
        self.directory = tmp_path / "data"
        self.directory.mkdir(exist_ok=True)
        self.mac = RecordingRunner()
        real_tools = SystemTools.create
        monkeypatch.setattr(
            SystemTools,
            "create",
            staticmethod(
                lambda cfg, runner=None, platform=None: real_tools(
                    cfg, runner=self.mac, platform="darwin"
                )
            ),
        )
        self.model = FixedReplyModel(messages=iter(()), reply=reply)
        self._armed_rounds = rounds or ([tool_calls] if tool_calls else [])
        self.task_model = task_model or ScriptedModel()
        if not live:
            monkeypatch.setattr(
                ModelFactory, "create", lambda _self, _spec, temperature=None: self.model
            )
        self.outputs = tmp_path / "Sia"
        # Fakes answer at once, so a model that takes 5 s is a failure; a real one needs its time.
        settings = jobs or (
            JobSettings()
            if live
            else JobSettings(
                model_seconds=5, model_tries=1, model_backoff_seconds=0.01, approval_seconds=5
            )
        )
        settings = _with(settings, output_dir=str(self.outputs), smtp_probe=False)
        self.config = SiaConfig(
            jobs=settings, server=ServerSettings(port=PORT, data_dir=self.directory), **config
        )
        if apps:
            McpConfigFile.save(self.directory / self.config.mcp.file_name, apps)
        self.server, self.service = SiaServer.assemble(self.config)
        if not live:
            monkeypatch.setattr(self.service, "_task_model", lambda: self.task_model)
        self.token = (self.directory / "token").read_text().strip()
        self.auth = {"Authorization": f"Bearer {self.token}"}
        self.client = TestClient(self.server.app, base_url=f"http://127.0.0.1:{PORT}")

    def __enter__(self) -> Product:
        self.client.__enter__()  # starts the model load, as the real server does
        deadline = time.monotonic() + 30
        while self.service.state in (ServiceState.NEW, ServiceState.LOADING):
            assert time.monotonic() < deadline, "the model did not load"
            time.sleep(0.01)
        assert self.service.state is ServiceState.READY, self.service.error
        self.model.rounds = self._armed_rounds
        return self

    def __exit__(self, *_exc: object) -> None:
        self.client.__exit__(None, None, None)
        self.service.close()

    def ask(self, message: str, *, screen: dict[str, str] | None = None, place: str = "") -> Reply:
        """Send a chat message like the app does, and read the whole streamed reply."""
        body: dict[str, Any] = {"message": message, "place": place}
        if screen is not None:
            body["context"] = screen
        self.model.armed = True
        try:
            response = self.client.post("/v1/chat", json=body, headers=self.auth)
        finally:
            self.model.armed = False
        assert response.status_code == 200, response.text
        return Reply(_events(response.text))

    def write(self, **body: str) -> dict[str, Any]:
        """Ask for text to be written into a field, like the write key does."""
        response = self.client.post("/v1/write", json=body, headers=self.auth)
        assert response.status_code == 200, response.text
        return response.json()

    def task(
        self,
        kind: str,
        request: str,
        answers: tuple[bool | int | str, ...] = (),
        seconds: float = 30,
    ) -> dict[str, Any]:
        """Start a task through the server, answer its questions in turn, return its record."""
        started = self.client.post(
            "/v1/tasks", json={"kind": kind, "request": request}, headers=self.auth
        )
        assert started.status_code in (200, 201, 202), started.text
        number = started.json()["id"]
        spare = list(answers)
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            listing = self.client.get("/v1/tasks", headers=self.auth).json()
            record = next(t for t in listing["tasks"] if t["id"] == number)
            for question in listing["approvals"]:
                if question.get("job") == number:
                    self._answer(question, spare.pop(0) if spare else True)
            if record["status"] in ("done", "failed", "stopped", "interrupted"):
                return record
            time.sleep(0.02)
        raise AssertionError(f"task {kind} did not finish in {seconds} s: {record}")

    def _answer(self, question: dict[str, Any], answer: bool | int | str) -> None:
        body: dict[str, Any] = {"allow": bool(answer)}
        if isinstance(answer, str):
            body = {"allow": True, "text": answer}
        elif not isinstance(answer, bool):
            body = {"allow": True, "choice": answer}
        self.client.post(f"/v1/approvals/{question['id']}", json=body, headers=self.auth)

    def files(self) -> list[Path]:
        """Every file tasks have written for the user."""
        return sorted(p for p in self.outputs.rglob("*") if p.is_file())


def _events(text: str) -> list[tuple[str, dict[str, Any]]]:
    events = []
    for block in text.strip().split("\n\n"):
        name, data = "", {}
        for line in block.splitlines():
            if line.startswith("event: "):
                name = line.removeprefix("event: ")
            elif line.startswith("data: "):
                data = json.loads(line.removeprefix("data: "))
        if name:
            events.append((name, data))
    return events


def _with(settings: Any, **changes: Any) -> Any:
    from dataclasses import replace

    return replace(settings, **changes)


class Mailbox:
    """The mail demo app as an app entry for ``apps=``. ``calls`` reads what was done to it."""

    SERVER = Path(__file__).with_name("mail_server.py")

    def __init__(self, tmp_path: Path, name: str = "outlook") -> None:
        self.store = tmp_path / "mail-calls.json"
        self.config = McpServerConfig(
            name=name,
            command=sys.executable,
            args=(str(self.SERVER),),
            env={"MAIL_STORE": str(self.store)},
            allow_actions=True,
            reads=McpPresets.MAIL_READS,
        )

    def calls(self, tool: str) -> list[dict[str, Any]]:
        """The arguments of every call of ``tool`` the mailbox received."""
        if not self.store.exists():
            return []
        return [c["arguments"] for c in json.loads(self.store.read_text()) if c["tool"] == tool]


class SwiftSuites:
    """The Mac app's own tests (``make app-test``), which guard what a Python test cannot reach.

    The hotkey, the readers of Slack, Teams and Outlook and the recorder run inside the app. A
    feature test cannot run them on every platform, but it can fail when their tests are gone.
    """

    FOLDER = Path(__file__).resolve().parents[2] / "app" / "Tests" / "SiaCoreTests"

    @classmethod
    def tests_in(cls, suite: str) -> int:
        """How many ``@Test`` functions the suite's file has (0 when the file is missing)."""
        path = cls.FOLDER / f"{suite}.swift"
        return path.read_text(encoding="utf-8").count("@Test") if path.exists() else 0
