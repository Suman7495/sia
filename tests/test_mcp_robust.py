"""The MCP layer under failure: old tokens, dead connections, replies that mean sign in."""

import asyncio
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar
from urllib.parse import parse_qs

import pytest
from mcp.shared.auth import OAuthClientInformationFull
from mcp.types import Tool, ToolAnnotations

from helpers import open_executor
from sia.config import McpSettings
from sia.mcp import McpAuthExpired, McpHub, McpServerConfig
from sia.mcp.hub import AuthReplies
from sia.mcp.oauth import TokenFile
from sia.mcp.text import ErrorText

FLAKY = str(Path(__file__).with_name("mcp_flaky_server.py"))


@pytest.fixture(autouse=True)
def never_run_third_party_programs(monkeypatch):
    import shutil

    real_which = shutil.which

    def which(command, *args, **kwargs):
        if command in ("npx", "uvx", "node"):
            raise AssertionError(f"a test tried to start {command}")
        return real_which(command, *args, **kwargs)

    monkeypatch.setattr("sia.mcp.hub.shutil.which", which)


class FakeNotion:
    """A remote MCP server with OAuth: an access token that has run out, a refresh token that works.

    ``/mcp`` answers 401 unless the bearer token is the current one; the token endpoint is at
    ``/oauth/token`` (not at the ``/token`` the SDK guesses); tools come in two pages.
    """

    def __init__(self, refresh_ok: bool = True) -> None:
        self.access = "fresh-access"
        self.refresh = "good-refresh"
        self.refresh_ok = refresh_ok
        self.refreshes: list[str] = []
        self.guessed_token_calls = 0
        self.tool_calls: list[str] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return

            def _send(self, status: int, body: Any = None, headers: dict[str, str] | None = None):
                raw = b"" if body is None else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                base = owner.base
                if self.path.startswith("/.well-known/oauth-protected-resource"):
                    self._send(200, {"resource": f"{base}/mcp", "authorization_servers": [base]})
                elif self.path.startswith("/.well-known/oauth-authorization-server"):
                    self._send(
                        200,
                        {
                            "issuer": base,
                            "authorization_endpoint": f"{base}/authorize",
                            "token_endpoint": f"{base}/oauth/token",
                            "registration_endpoint": f"{base}/register",
                            "response_types_supported": ["code"],
                            "grant_types_supported": ["authorization_code", "refresh_token"],
                            "code_challenge_methods_supported": ["S256"],
                        },
                    )
                else:
                    self._send(405)

            def do_DELETE(self) -> None:
                self._send(405)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                if self.path == "/token":
                    owner.guessed_token_calls += 1
                    self._send(404, {"error": "not here"})
                elif self.path == "/oauth/token":
                    form = parse_qs(raw.decode())
                    token = (form.get("refresh_token") or [""])[0]
                    if owner.refresh_ok and token == owner.refresh:
                        owner.refreshes.append(token)
                        owner.refresh = f"rotated-{len(owner.refreshes)}"
                        self._send(
                            200,
                            {
                                "access_token": owner.access,
                                "token_type": "Bearer",
                                "expires_in": 3600,
                                "refresh_token": owner.refresh,
                            },
                        )
                    else:
                        self._send(400, {"error": "invalid_grant"})
                elif self.path == "/mcp":
                    self._mcp(raw)
                else:
                    self._send(404)

            def _mcp(self, raw: bytes) -> None:
                if self.headers.get("Authorization") != f"Bearer {owner.access}":
                    url = f"{owner.base}/.well-known/oauth-protected-resource"
                    self._send(401, None, {"WWW-Authenticate": f'Bearer resource_metadata="{url}"'})
                    return
                message = json.loads(raw)
                method, ident = message.get("method"), message.get("id")
                if ident is None:
                    self._send(202)
                    return
                params = message.get("params") or {}
                if method == "initialize":
                    result: dict[str, Any] = {
                        "protocolVersion": params.get("protocolVersion"),
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "fake-notion", "version": "1"},
                    }
                elif method == "tools/list":
                    schema = {"type": "object", "properties": {"query": {"type": "string"}}}
                    if params.get("cursor") == "page2":
                        result = {"tools": [{"name": "notion-fetch", "inputSchema": schema}]}
                    else:
                        result = {
                            "tools": [{"name": "notion-search", "inputSchema": schema}],
                            "nextCursor": "page2",
                        }
                elif method == "tools/call":
                    owner.tool_calls.append(params.get("name", ""))
                    result = {"content": [{"type": "text", "text": "found it"}]}
                else:
                    result = {}
                self._send(200, {"jsonrpc": "2.0", "id": ident, "result": result})

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self._httpd.server_port}"
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"{self.base}/mcp"

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


@pytest.fixture(name="notion")
def notion_fixture():
    server = FakeNotion()
    yield server
    server.close()


def signed_in_file(tmp_path: Path, notion: FakeNotion, *, expiry: float | None, endpoints: bool):
    """The sign-in file a server left behind: an old access token and a refresh token."""
    file = TokenFile(tmp_path / "auth.json")
    file.put(
        "remote",
        "tokens",
        {"access_token": "old-access", "token_type": "Bearer", "refresh_token": "good-refresh"},
    )
    client = OAuthClientInformationFull(
        client_id="sia",
        redirect_uris=["http://127.0.0.1:8929/callback"],  # type: ignore[list-item]
    )
    file.put("remote", "client", client.model_dump(mode="json", exclude_none=True))
    if expiry is not None:
        file.put("remote", "expiry", {"at": expiry})
    if endpoints:
        file.put(
            "remote",
            "metadata",
            {
                "issuer": notion.base,
                "authorization_endpoint": f"{notion.base}/authorize",
                "token_endpoint": f"{notion.base}/oauth/token",
            },
        )
    return file


def connect(tmp_path: Path, notion: FakeNotion) -> tuple[McpHub, Any]:
    server = McpServerConfig(name="remote", url=notion.url)
    hub = McpHub(McpSettings(startup_seconds=15, call_seconds=10), [server], tmp_path / "auth.json")
    hub.start()
    return hub, hub.status()[0]


class TestSigningInAfterARestart:
    """The bug: a restart forgot when the token runs out, so an old token was sent, refused, and the
    app asked for a sign-in in the browser although the refresh token was good."""

    @pytest.mark.parametrize(
        ("expiry", "endpoints"),
        [
            (-100.0, True),  # the new file: expiry and endpoints were saved
            (-100.0, False),  # expiry saved, endpoints not
            (None, False),  # a file from before: neither
        ],
    )
    def test_an_old_token_and_a_good_refresh_token_connect_without_asking(
        self, tmp_path, notion, expiry, endpoints
    ):
        at = None if expiry is None else time.time() + expiry
        file = signed_in_file(tmp_path, notion, expiry=at, endpoints=endpoints)
        hub, status = connect(tmp_path, notion)
        try:
            assert status.connected and status.error is None and not status.needs_sign_in
            assert {t.name for t in hub.tools("remote")} == {"notion-search", "notion-fetch"}
            assert hub.call("remote", "notion-search", {"query": "x"}).content[0].text == "found it"
        finally:
            hub.close()
        assert notion.refreshes == ["good-refresh"]
        saved = file.get("remote", "tokens")
        assert saved is not None and saved["refresh_token"] == "rotated-1"  # the rotation is kept
        assert saved["access_token"] == "fresh-access"
        assert file.get("remote", "expiry")["at"] > time.time() + 3000
        assert file.get("remote", "metadata")["token_endpoint"].endswith("/oauth/token")

    def test_a_token_that_is_still_good_is_not_refreshed(self, tmp_path, notion):
        notion.access = "old-access"
        signed_in_file(tmp_path, notion, expiry=time.time() + 3000, endpoints=True)
        hub, status = connect(tmp_path, notion)
        connected = status.connected
        hub.close()
        assert connected and notion.refreshes == []

    def test_a_refresh_token_that_is_refused_is_a_sign_in_not_a_crash(self, tmp_path):
        notion = FakeNotion(refresh_ok=False)
        try:
            signed_in_file(tmp_path, notion, expiry=time.time() - 100, endpoints=True)
            hub, status = connect(tmp_path, notion)
            connected, error, needs = status.connected, status.error, status.needs_sign_in
            hub.close()
        finally:
            notion.close()
        assert not connected
        assert error == "sign in needed" and needs

    def test_the_saved_file_stays_private_and_whole(self, tmp_path, notion):
        import stat

        file = signed_in_file(tmp_path, notion, expiry=time.time() - 100, endpoints=True)
        hub, _ = connect(tmp_path, notion)
        hub.close()
        assert stat.S_IMODE((tmp_path / "auth.json").stat().st_mode) == 0o600
        assert not (tmp_path / "auth.tmp").exists()
        assert file.has_tokens("remote")

    def test_a_listing_in_pages_is_followed_to_the_end(self, tmp_path, notion):
        signed_in_file(tmp_path, notion, expiry=time.time() - 100, endpoints=True)
        hub, _ = connect(tmp_path, notion)
        try:
            assert {t.name for t in hub.tools("remote")} == {"notion-search", "notion-fetch"}
            schema = hub.tool_schema("remote", "notion-fetch")
            assert schema["properties"] == {"query": {"type": "string"}}
            assert hub.tool_schema("remote", "nope") == {} and hub.tool_schema("x", "y") == {}
        finally:
            hub.close()

    def test_pressing_sign_in_does_not_try_the_old_refresh_token(self, tmp_path, notion):
        """Sign in is asked for because what is saved does not work: it goes to the browser."""
        from sia.mcp.oauth import CallbackServer, RemoteSignInProvider

        signed_in_file(tmp_path, notion, expiry=time.time() - 100, endpoints=True)
        provider = RemoteSignInProvider(TokenFile(tmp_path / "auth.json"), 8929)

        async def opened(_url: str) -> None:
            return None

        built = provider.for_signing_in("remote", notion.url, CallbackServer(8929), opened, 1)
        assert getattr(built, "refresh_first") is False  # noqa: B009
        assert getattr(provider.for_connecting("remote", notion.url), "refresh_first") is True  # noqa: B009


class ReadTimeout(Exception):
    """Named like the HTTP library's error, which is how the hub knows it for a slow answer."""


class FakeSession:
    """A session whose calls follow a script: each entry is a result or an exception to raise."""

    def __init__(self, script: list[Any]) -> None:
        self.script = script
        self.calls = 0

    async def call_tool(self, tool: str, arguments: dict[str, Any]) -> Any:
        self.calls += 1
        step = self.script.pop(0) if self.script else self.script_default()
        if isinstance(step, BaseException):
            raise step
        if step == "hang":
            await asyncio.sleep(3600)
        return step

    @staticmethod
    def script_default() -> Any:
        return text_result("ok")

    async def send_ping(self) -> Any:
        return SimpleNamespace()


def text_result(text: str, is_error: bool = False) -> Any:
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], is_error=is_error)


@pytest.fixture(name="faked")
def faked_fixture():
    """A hub with one pretend app whose session the test scripts."""
    hubs = []

    def make(
        script: list[Any],
        reads: tuple[str, ...] = ("list-things", "list-mail-messages", "search"),
        **settings: Any,
    ) -> tuple[McpHub, FakeSession]:
        hub = McpHub(
            McpSettings(
                startup_seconds=1, call_seconds=settings.pop("call_seconds", 2), **settings
            ),
            [McpServerConfig("fake", command="x", reads=tuple(reads))],
        )
        hub._ensure_thread()
        hub._remote["fake"] = [
            Tool(name=name, input_schema={"type": "object"})
            for name in (*reads, "create-page", "oddly-named")
        ]
        session = FakeSession(script)
        hub._sessions["fake"] = session  # type: ignore[assignment]
        hub._connected_once.add("fake")
        hub._status["fake"] = hub._status.get("fake") or __import__(
            "sia.mcp.hub", fromlist=["ServerStatus"]
        ).ServerStatus("fake", connected=True)
        hub._last_ok["fake"] = time.monotonic()
        hubs.append(hub)
        return hub, session

    yield make
    for hub in hubs:
        hub.close()


class TestRetries:
    def test_a_read_is_tried_again_after_a_timeout(self, faked, monkeypatch):
        monkeypatch.setattr(McpHub, "BACKOFF_SECONDS", (0.01, 0.01))
        hub, session = faked([TimeoutError("slow"), ReadTimeout("slow too"), text_result("fine")])
        assert hub.call("fake", "list-things", {}).content[0].text == "fine"
        assert session.calls == 3

    def test_a_read_that_keeps_failing_gives_up_with_a_plain_reason(self, faked, monkeypatch):
        monkeypatch.setattr(McpHub, "BACKOFF_SECONDS", (0.01, 0.01))
        hub, session = faked([TimeoutError("slow")] * 5)
        with pytest.raises(RuntimeError, match="fake stopped answering"):
            hub.call("fake", "search", {})
        assert session.calls == McpHub.READ_ATTEMPTS

    def test_a_change_is_never_sent_twice(self, faked):
        hub, session = faked([TimeoutError("slow"), text_result("done twice")])
        with pytest.raises(RuntimeError, match="may or may not have been done"):
            hub.call("fake", "create-page", {})
        assert session.calls == 1

    @pytest.mark.parametrize(
        ("name", "reads"),
        [
            ("list-things", True),  # the user listed it
            ("create-page", False),
            ("get-and-delete", False),  # a name that sounds like a read decides nothing
            ("list-then-send", False),
            ("oddly-named", False),
        ],
    )
    def test_only_what_the_user_listed_counts_as_a_read(self, faked, name, reads):
        hub, _ = faked([])
        hub._remote["fake"].append(Tool(name=name, input_schema={"type": "object"}))
        assert hub._reads("fake", name) is reads

    def test_an_apps_own_read_only_claim_does_not_make_a_tool_safe_to_repeat(self, faked):
        hub, _ = faked([])
        hub._remote["fake"] = [
            Tool(
                name="claims-read",
                input_schema={"type": "object"},
                annotations=ToolAnnotations(read_only_hint=True),
            )
        ]
        assert hub._reads("fake", "claims-read") is False

    def test_a_call_cannot_hang_for_ever(self, faked):
        hub, _ = faked(["hang", "hang", "hang"], call_seconds=0.2)
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            hub.call("fake", "list-things", {})
        assert time.monotonic() - started < 6

    def test_a_server_error_in_the_protocol_is_not_retried(self, faked):
        from mcp.shared.exceptions import MCPError

        hub, session = faked([MCPError(-32602, "bad arguments"), text_result("x")])
        with pytest.raises(MCPError):
            hub.call("fake", "list-things", {})
        assert session.calls == 1


class TestSignInReplies:
    M365 = (
        '{"error":"Failed to acquire token for account \'a@b.c\'. The token may have expired. '
        'Please re-login with: --login"}'
    )

    @pytest.mark.parametrize(
        ("text", "is_error", "expected"),
        [
            (M365, False, True),
            (M365, True, True),
            ("HTTP 401 Unauthorized", True, True),
            ('{"error":"invalid_token"}', False, True),
            ("Your token has expired", False, True),
            ("A page about unauthorized access and token handling. " * 40, False, False),
            ("A page about token handling", False, False),
            ("the weather in Berlin", True, False),
        ],
    )
    def test_what_counts_as_a_sign_in_that_ran_out(self, text, is_error, expected):
        assert AuthReplies.in_result(text, is_error) is expected

    def test_the_call_raises_a_typed_error_and_marks_the_app(self, faked):
        hub, _ = faked([text_result(self.M365)])
        with pytest.raises(McpAuthExpired, match="sign in again"):
            hub.call("fake", "list-mail-messages", {})
        (status,) = hub.status()
        assert status.needs_sign_in and status.error == "sign in needed"

    def test_a_401_from_the_connection_is_the_same(self, faked):
        class Unauthorized(Exception):
            response = SimpleNamespace(status_code=401)

        hub, session = faked([Unauthorized("401")])
        with pytest.raises(McpAuthExpired):
            hub.call("fake", "list-things", {})
        assert session.calls == 1  # only the user can fix it: no retry

    def test_an_app_that_needs_a_sign_in_says_so_instead_of_not_connected(self, faked):
        hub, _ = faked([])
        hub._sessions.pop("fake")
        hub._connected_once.discard("fake")
        hub._status["fake"].needs_sign_in = True
        with pytest.raises(McpAuthExpired):
            hub.call("fake", "list-things", {})

    def test_the_tool_hands_the_model_a_sentence(self, faked):
        from sia.mcp.tools import McpTool
        from sia.prompts import Prompts

        hub, _ = faked([text_result(self.M365)])
        remote = SimpleNamespace(name="list-mail-messages", input_schema={"type": "object"})
        tool = McpTool(
            hub,
            "fake",
            remote,  # type: ignore[arg-type]
            Prompts(),
            "fake__list",
            "d",
            executor=open_executor(hub),
        )
        assert tool.invoke({}).startswith("Error: fake needs you to sign in again")


class TestDeadConnections:
    """A real stdio program that is killed: the next call opens it again."""

    def flaky(self):
        hub = McpHub(
            McpSettings(startup_seconds=15, call_seconds=10),
            [McpServerConfig("flaky", sys.executable, (FLAKY,))],
        )
        hub.start()
        return hub

    def test_a_read_after_the_program_died_opens_it_again(self, monkeypatch):
        monkeypatch.setattr(McpHub, "BACKOFF_SECONDS", (0.05, 0.05))
        hub = self.flaky()
        try:
            first = hub.call("flaky", "ping", {}).content[0].text
            with pytest.raises(RuntimeError, match="may or may not have been done"):
                hub.call("flaky", "die", {})  # a change that was cut off: reported, not repeated
            second = hub.call("flaky", "list_items", {}).content[0].text
            assert first.startswith("pong ") and second.startswith("items ")
            assert first.split()[1] != second.split()[1]  # a new program
            (status,) = hub.status()
            assert status.connected and status.error is None
        finally:
            hub.close()

    def test_a_change_after_the_program_died_reopens_it_before_sending(self):
        hub = self.flaky()
        try:
            with pytest.raises(RuntimeError):
                hub.call("flaky", "die", {})
            time.sleep(0.5)  # the program is gone before the next request goes out
            saved = hub.call("flaky", "save_item", {"name": "x"}).content[0].text
            assert saved.startswith("saved x ")
        finally:
            hub.close()

    def test_the_other_apps_are_not_touched_by_one_that_died(self):
        hub = McpHub(
            McpSettings(startup_seconds=15, call_seconds=10),
            [
                McpServerConfig("flaky", sys.executable, (FLAKY,)),
                McpServerConfig("other", sys.executable, (FLAKY,)),
            ],
        )
        hub.start()
        try:
            other_before = hub.call("other", "ping", {}).content[0].text
            with pytest.raises(RuntimeError):
                hub.call("flaky", "die", {})
            assert hub.call("other", "ping", {}).content[0].text == other_before
            assert {s.name: s.connected for s in hub.status()}["other"]
        finally:
            hub.close()


TRASH_SENTENCE = "This page is in the trash. It must be restored before it can be updated."


class TestPlainErrors:
    TRASH = json.dumps(
        {
            "name": "APIResponseError",
            "code": "validation_error",
            "status": 400,
            "headers": {},
            "body": json.dumps(
                {
                    "object": "error",
                    "status": 400,
                    "code": "validation_error",
                    "message": TRASH_SENTENCE,
                }
            ),
        }
    )

    def test_notions_nested_json_becomes_its_own_sentence(self):
        assert ErrorText.plain(self.TRASH) == TRASH_SENTENCE

    @pytest.mark.parametrize(
        ("raw", "plain"),
        [
            ("plain words stay", "plain words stay"),
            ('{"error": "Not found"}', "Not found"),
            ('{"error": {"message": "nested"}}', "nested"),
            ('["a list", "of"]', "a list"),
            ("{broken json", "{broken json"),
            ('{"unknown": 1}', '{"unknown": 1}'),
        ],
    )
    def test_other_shapes(self, raw, plain):
        assert ErrorText.plain(raw) == plain

    def test_a_long_error_is_cut(self):
        assert len(ErrorText.plain("word " * 500)) <= ErrorText.MAX_ERROR + 1

    def test_the_model_reads_the_sentence_with_the_error_prefix(self, faked):
        from sia.mcp.tools import McpTool
        from sia.prompts import Prompts

        hub, _ = faked([text_result(self.TRASH, is_error=True)])
        remote = SimpleNamespace(name="notion-update-page", input_schema={"type": "object"})
        tool = McpTool(
            hub,
            "fake",
            remote,  # type: ignore[arg-type]
            Prompts(),
            "fake__update",
            "d",
            executor=open_executor(hub),
        )
        out = tool.invoke({})
        assert (
            out == "Error: This page is in the trash. It must be restored before it can be updated."
        )

    def test_a_long_result_is_cut_between_lines_and_says_how_much_is_left(self):
        text = "\n".join(f"line {i} of the page" for i in range(200))
        cut = ErrorText.cut(text, 300)
        body = cut.split("\n[shortened")[0]
        assert body.splitlines()[-1].startswith("line ") and body.endswith("page")
        assert "more characters" in cut and len(cut) < 500
        assert ErrorText.cut("short", 300) == "short"


class TestTheModelKeepsTheArgumentNamesThatMatter:
    """Writing tools (Notion's create and update) are only usable if the names of their arguments,
    the nested ones and the choices survive the shortening of the prompt."""

    CREATE_PAGES: ClassVar[dict[str, Any]] = {
        "type": "object",
        "title": "Create pages",
        "properties": {
            "parent": {
                "anyOf": [
                    {
                        "type": "object",
                        "properties": {"page_id": {"type": "string"}},
                        "required": ["page_id"],
                    },
                    {"type": "object", "properties": {"database_id": {"type": "string"}}},
                ],
                "description": "Where the pages go. " * 20,
            },
            "pages": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "properties": {
                            "type": "object",
                            "additionalProperties": {"$ref": "#/$defs/value"},
                        },
                        "content": {"type": "string", "default": "", "examples": ["x"]},
                    },
                    "required": ["properties"],
                },
            },
            "mode": {"type": "string", "enum": ["text", "html"], "default": "text"},
        },
        "required": ["pages"],
        "$defs": {"value": {"type": "string", "title": "A value"}},
    }

    def test_names_required_choices_and_references_survive(self):
        from sia.mcp.tools import McpTools

        short = McpTools.compact(self.CREATE_PAGES)
        assert short["required"] == ["pages"]
        assert short["properties"]["mode"]["enum"] == ["text", "html"]
        item = short["properties"]["pages"]["items"]
        assert set(item["properties"]) == {"properties", "content"} and item["required"] == [
            "properties"
        ]
        assert item["properties"]["properties"]["additionalProperties"] == {"$ref": "#/$defs/value"}
        assert set(short["$defs"]) == {"value"}
        assert [set(option["properties"]) for option in short["properties"]["parent"]["anyOf"]] == [
            {"page_id"},
            {"database_id"},
        ]
        assert "title" not in short and "default" not in short["properties"]["mode"]
        assert len(short["properties"]["parent"]["description"]) <= McpTools.MAX_ARGUMENT_NOTE
