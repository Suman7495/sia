"""Runs the connections to MCP servers, and calls their tools for the (synchronous) agent."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import threading
import time
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp.types import CONNECTION_CLOSED, PaginatedRequestParams, Tool

from sia.config import McpSettings
from sia.mcp.config import McpServerConfig
from sia.mcp.oauth import NeedsSignIn, RemoteSignInProvider, TokenFile, explain

logger = logging.getLogger(__name__)


class _NotStartable(Exception):
    """The app cannot even be started here; the message says why, for the user."""


class McpAuthExpired(RuntimeError):
    """The app wants the user to sign in again (a token ran out or was refused).

    The message is for the user: it says where to sign in. Nothing is retried, because only the
    user can fix it.
    """


class McpOutcomeUnknown(RuntimeError):
    """A change was sent and the answer was lost: it may or may not have been done.

    It must not be tried again, and nothing may be reported as done or made up to replace it.
    """


class AuthReplies:
    """Recognises an app saying that its sign-in has run out, whatever way it says it.

    Some servers answer that as a normal result (Microsoft 365's: ``{"error": "Failed to acquire
    token ... The token may have expired. Please re-login with: --login"}``) and some as an HTTP
    401. Long results are never taken for it: a page that talks about tokens is not a refusal.
    """

    STRONG: ClassVar[re.Pattern[str]] = re.compile(
        r"failed to acquire token|token may have expired|re-?login|--login|invalid_token|"
        r"invalid_grant|token (?:has )?expired|expired token|interaction_required|AADSTS\d+|"
        r"needs? (?:you )?to sign in|sign in needed|not authenticated",
        re.IGNORECASE,
    )
    WEAK: ClassVar[re.Pattern[str]] = re.compile(
        r"\b401\b|unauthori[sz]ed|authentication (?:failed|required)|token", re.IGNORECASE
    )
    MAX_SHORT: ClassVar[int] = 800

    @classmethod
    def in_result(cls, text: str, is_error: bool) -> bool:
        """Whether a tool's result says the sign-in has run out."""
        if cls.STRONG.search(text[: cls.MAX_SHORT]) and len(text) <= cls.MAX_SHORT:
            return True
        return is_error and len(text) <= cls.MAX_SHORT and bool(cls.WEAK.search(text))

    @classmethod
    def in_error(cls, error: BaseException) -> bool:
        """Whether a failure to reach the app is a refusal of the sign-in."""
        response = getattr(error, "response", None)
        status = getattr(response, "status_code", None)
        if status in (401, 403):
            return True
        text = str(error)
        return bool(cls.STRONG.search(text) or re.search(r"\b401\b|unauthori[sz]ed", text, re.I))


@dataclass
class ServerStatus:
    """What became of one app.

    Attributes:
        name: The app.
        connected: Whether it started and listed its tools.
        error: Why it did not, if it did not.
        offered: The tools given to the model.
        hidden: Tools not given, each with the reason (usually: not marked read-only).
        for_tasks: The app is only for background tasks: chat is given none of its tools.
        needs_sign_in: Whether the app is waiting for the user to sign in (never signed in, or the
            sign-in ran out): Settings shows it as needing attention, with a Sign in button.
    """

    name: str
    connected: bool = False
    error: str | None = None
    offered: list[str] = field(default_factory=list)
    hidden: list[tuple[str, str]] = field(default_factory=list)
    needs_sign_in: bool = False
    for_tasks: bool = False


class McpHub:
    """Starts the apps in ``mcp.json``, keeps them running, and calls their tools.

    The agent is synchronous and the protocol is not, so the connections live on a thread of
    their own with its own event loop; :meth:`call` crosses over to it. A server that fails to
    start, or stops answering, costs only its own tools: it is reported and the rest carry on.

    A connection that dies later (the program exited, the stream dropped) is opened again by the
    next call, once, and reads are retried; see :meth:`call` for what is never repeated.
    """

    #: Tries for a call that only reads, and for one that may change something.
    READ_ATTEMPTS: ClassVar[int] = 3
    WRITE_ATTEMPTS: ClassVar[int] = 1
    #: Pauses before the second and third try of a read.
    BACKOFF_SECONDS: ClassVar[tuple[float, ...]] = (0.5, 1.5)
    #: A connection idle for this long is pinged before a call, and opened again if it is dead.
    PROBE_AFTER_IDLE: ClassVar[float] = 45.0
    PROBE_SECONDS: ClassVar[float] = 6.0
    #: How often an idle connection is pinged to learn that it is gone, and how long to wait.
    KEEPALIVE_SECONDS: ClassVar[float] = 120.0
    #: Most pages of tools followed when an app lists its tools (Notion has dozens).
    MAX_TOOL_PAGES: ClassVar[int] = 20
    READS: ClassVar[re.Pattern[str]] = re.compile(
        r"(?:^|[-_])(?:list|get|read|search|fetch|find|query|download|view|show)(?:[-_]|$)",
        re.IGNORECASE,
    )
    CHANGES: ClassVar[re.Pattern[str]] = re.compile(
        r"(?:create|update|delete|send|move|post|write|insert|reply|forward|patch|remove|add|"
        r"archive|trash|restore|duplicate|upload|complete|cancel|accept|decline)",
        re.IGNORECASE,
    )

    def __init__(
        self,
        settings: McpSettings,
        servers: list[McpServerConfig],
        auth_file: Path | None = None,
    ) -> None:
        """Create the hub. Nothing is started until :meth:`start`.

        Args:
            settings: Limits and timeouts.
            servers: The apps to connect to.
            auth_file: Where the sign-in tokens of remote apps are kept. ``None``: remote apps
                cannot sign in.
        """
        self._tokens = TokenFile(auth_file) if auth_file else None
        self._auth = (
            RemoteSignInProvider(self._tokens, settings.callback_port) if self._tokens else None
        )
        self._settings = settings
        self._servers = [server for server in servers if server.enabled]
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._closing: asyncio.Event | None = None
        self._sessions: dict[str, ClientSession] = {}
        self._status: dict[str, ServerStatus] = {}
        self._remote: dict[str, list[Tool]] = {}
        self._stops: dict[str, asyncio.Event] = {}
        self._ready: dict[str, threading.Event] = {}
        self._owners: dict[str, object] = {}  # which run of an app owns its state
        self._locks: dict[str, asyncio.Lock] = {}
        self._last_ok: dict[str, float] = {}
        self._connected_once: set[str] = set()
        self._tasks: set[asyncio.Future[None]] = set()

    @property
    def servers(self) -> list[McpServerConfig]:
        """The apps this hub was asked to connect to (the enabled ones)."""
        return list(self._servers)

    @property
    def settings(self) -> McpSettings:
        """The limits and timeouts."""
        return self._settings

    def status(self) -> list[ServerStatus]:
        """What became of each app."""
        return [
            self._status[server.name] for server in self._servers if server.name in self._status
        ]

    def start(self) -> None:
        """Start every app and wait, at most ``startup_seconds``, for them to list their tools.

        Never raises: a failure is a status.
        """
        if self._thread is None:
            self._ensure_thread()
            for server in self._servers:
                self._begin(server)
            self._wait_for(self._servers)

    def add(self, server: McpServerConfig) -> None:
        """Connect one more app (or reconnect one) without touching the others.

        Waits, at most ``startup_seconds``, for it to list its tools. Never raises.
        """
        self._ensure_thread()
        self.drop(server.name)
        self._servers.append(server)
        self._begin(server)
        self._wait_for([server])

    def reconfigure(self, server: McpServerConfig) -> None:
        """Change an app's settings that do not need a new connection (which tools may be used)."""
        self._servers = [server if known.name == server.name else known for known in self._servers]

    def drop(self, name: str) -> None:
        """Disconnect one app and forget it, leaving the others as they are."""
        stop = self._stops.get(name)
        if stop is not None and self._loop is not None:
            self._loop.call_soon_threadsafe(stop.set)
            for _ in range(50):  # let its program shut down: at most five seconds
                if name not in self._stops:
                    break
                time.sleep(0.1)
        self._servers = [server for server in self._servers if server.name != name]
        self._status.pop(name, None)
        self._remote.pop(name, None)
        for known in (self._owners, self._locks, self._last_ok):
            known.pop(name, None)
        self._connected_once.discard(name)

    def _ensure_thread(self) -> None:
        if self._thread is not None:
            return
        started = threading.Event()
        self._thread = threading.Thread(
            target=self._run, args=(started,), name="sia-mcp", daemon=True
        )
        self._thread.start()
        started.wait(timeout=5)

    def _begin(self, server: McpServerConfig) -> None:
        """Start connecting to one app on the connections' thread, without waiting."""
        assert self._loop is not None
        self._status[server.name] = ServerStatus(server.name)
        ready = self._ready[server.name] = threading.Event()
        asyncio.run_coroutine_threadsafe(self._run_server(server, ready), self._loop)

    async def _run_server(self, server: McpServerConfig, ready: threading.Event) -> None:
        """One run of one app's connection, from start to its end."""
        stop = self._stops[server.name] = asyncio.Event()
        try:
            await self._serve(server, stop, ready)
        finally:
            if self._stops.get(server.name) is stop:  # a newer run has its own
                self._stops.pop(server.name, None)

    def _wait_for(self, servers: list[McpServerConfig]) -> None:
        """Wait until each app is up or has failed, or the time for starting is out."""
        deadline = time.monotonic() + self._settings.startup_seconds
        for server in servers:
            ready = self._ready.get(server.name)
            if ready is not None and not ready.wait(max(0.0, deadline - time.monotonic())):
                self._status[server.name].error = "did not start in time"

    def tools(self, server: str) -> list[Tool]:
        """The tools ``server`` lists, all of them."""
        return list(self._remote.get(server, []))

    def tool_schema(self, server: str, tool: str) -> dict[str, Any]:
        """What one tool of ``server`` takes: its input schema (properties, required, enums).

        For callers that build a tool's arguments at run time and must use the names and the
        choices the app itself gives (``mailFolderId`` or ``mailFolder-id``, ``"text"`` or
        ``"Text"``). Empty when the app or the tool is not known.
        """
        for remote in self._remote.get(server, []):
            if remote.name == tool:
                schema = remote.input_schema
                return dict(schema) if isinstance(schema, dict) else {}
        return {}

    def call(self, server: str, tool: str, arguments: dict[str, Any]) -> Any:
        """Call a tool and return the protocol's result.

        A call has a hard limit (``call_seconds`` a try, and the time to reopen a connection), so a
        task's thread can never wait for it for ever. If the connection has died since the last
        call (the program exited, the stream dropped) it is opened again, once.

        What is tried again: a tool that only reads (marked read-only, or named like ``list``,
        ``get``, ``search``, ``fetch``) is tried up to three times after a dead connection, a
        timeout, a 429 or a 5xx, with a short pause. A tool that may change something is never
        sent twice: if its connection is already dead before the request goes out, it is reopened
        first; once it has been sent, a failure is reported as "may or may not have been done".

        Raises:
            RuntimeError: If the app is not connected.
            McpOutcomeUnknown: If a change was cut off after it was sent.
            McpAuthExpired: If the app wants the user to sign in again.
            TimeoutError: If it does not answer in time.
        """
        if self._loop is None or (
            server not in self._sessions and server not in self._connected_once
        ):
            status = self._status.get(server)
            if status is not None and status.needs_sign_in:
                raise McpAuthExpired(self._sign_in_message(server))
            raise RuntimeError(f"{server} is not connected")
        budget = self._settings.call_seconds * self.READ_ATTEMPTS + self._settings.startup_seconds
        future = asyncio.run_coroutine_threadsafe(
            asyncio.wait_for(self._guarded_call(server, tool, arguments), budget), self._loop
        )
        try:
            return future.result(timeout=budget + 5)
        except TimeoutError as error:
            future.cancel()
            raise TimeoutError(f"{server} did not answer in time") from error

    def close(self) -> None:
        """Stop every app and the thread. Safe to call more than once."""
        loop, closing = self._loop, self._closing
        if loop is not None and closing is not None and loop.is_running():
            loop.call_soon_threadsafe(closing.set)
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._thread = None

    # -- on the connections' own thread -------------------------------------------------------

    def _run(self, started: threading.Event) -> None:
        """The thread: an event loop that lives until :meth:`close`."""
        loop = asyncio.new_event_loop()
        self._loop = loop
        self._closing = asyncio.Event()
        started.set()
        try:
            loop.run_until_complete(self._closing.wait())
            for stop in list(self._stops.values()):
                stop.set()
            loop.run_until_complete(asyncio.sleep(0.2))  # let the servers shut down
        finally:
            loop.close()

    async def _serve(
        self, server: McpServerConfig, stop: asyncio.Event, ready: threading.Event
    ) -> None:
        """Keep one app connected until the hub closes, whatever kind of app it is."""
        status = self._status[server.name]
        owner = self._owners[server.name] = object()
        mine: ClientSession | None = None
        try:
            async with self._open(server) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                self._remote[server.name] = await self._list_tools(server.name, session)
                mine = self._sessions[server.name] = session
                self._connected_once.add(server.name)
                self._last_ok[server.name] = time.monotonic()
                status.connected, status.error, status.needs_sign_in = True, None, False
                ready.set()
                await self._until_stopped(server.name, session, stop, status)
        except asyncio.CancelledError:
            raise
        except BaseException as error:  # the SDK's task groups raise groups
            if self._owners.get(server.name) is owner:
                status.error = self._why(server, error)
                status.needs_sign_in = status.error == "sign in needed"
            logger.warning("could not connect to %s: %s (%s)", server.name, status.error, error)
        finally:
            if self._owners.get(server.name) is owner:  # a newer run may already be connected
                if mine is not None and self._sessions.get(server.name) is mine:
                    self._sessions.pop(server.name, None)
                status.connected = False
            ready.set()

    async def _list_tools(self, name: str, session: ClientSession) -> list[Tool]:
        """Every tool the app lists, following its pages; a failed listing is tried once more."""
        for attempt in (1, 2):
            try:
                tools: list[Tool] = []
                cursor: str | None = None
                for _ in range(self.MAX_TOOL_PAGES):
                    page = await session.list_tools(
                        params=PaginatedRequestParams(cursor=cursor) if cursor else None
                    )
                    tools += page.tools
                    cursor = page.next_cursor
                    if not cursor:
                        break
                return tools
            except Exception:
                if attempt == 2:
                    raise
                logger.info("%s: listing the tools failed, trying once more", name)
                await asyncio.sleep(self.BACKOFF_SECONDS[0])
        return []

    async def _until_stopped(
        self, name: str, session: ClientSession, stop: asyncio.Event, status: ServerStatus
    ) -> None:
        """Wait for the stop signal; meanwhile ping now and then, to learn that the app is gone."""
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), self.KEEPALIVE_SECONDS)
            except TimeoutError:
                if not await self._alive(session):
                    logger.info("%s stopped answering; the connection is closed", name)
                    status.error = "the connection was lost"
                    return

    async def _alive(self, session: ClientSession) -> bool:
        """Whether the app answers a ping."""
        try:
            await asyncio.wait_for(session.send_ping(), self.PROBE_SECONDS)
        except Exception:
            return False
        return True

    def _open(self, server: McpServerConfig) -> AbstractAsyncContextManager[Any]:
        """The connection to an app: a program started here, or a remote address.

        Raises:
            _NotStartable: If the program is not installed, or remote apps cannot be used.
        """
        if server.url:
            if self._auth is None:
                raise _NotStartable("remote apps need the server's data folder")
            return self._remote_connection(server, self._auth)
        path = self.search_path()
        program = shutil.which(server.command, path=path)
        if program is None:
            raise _NotStartable(
                f"{server.command!r} was not found. Install it (npx comes with Node.js) "
                "or give the full path in the command."
            )
        parameters = StdioServerParameters(
            command=program, args=list(server.args), env={"PATH": path, **server.env}
        )
        return stdio_client(parameters)

    @asynccontextmanager
    async def _remote_connection(
        self, server: McpServerConfig, auth: RemoteSignInProvider
    ) -> AsyncIterator[Any]:
        client = create_mcp_http_client(auth=auth.for_connecting(server.name, server.url))
        async with client, streamable_http_client(server.url, http_client=client) as streams:
            yield streams

    def _why(self, server: McpServerConfig, error: BaseException) -> str:
        """What to tell the user. A remote app never signed in to says so, whatever the SDK says."""
        if isinstance(error, _NotStartable):
            return str(error)
        if server.url and not (self._tokens and self._tokens.has_tokens(server.name)):
            return "sign in needed"
        return explain(error) if server.url else (str(error) or error.__class__.__name__)

    def search_path(self) -> str:
        """The folders programs are looked for in: the usual ones, then the extra ones for apps.

        Sia's server runs under launchd, whose path holds only the system folders, so a
        program installed by Homebrew (``npx``, ``node``, ``uvx``) would not be found.
        """
        extra = [os.path.expanduser(folder) for folder in self._settings.extra_paths]
        usual = [folder for folder in os.environ.get("PATH", "").split(os.pathsep) if folder]
        ordered = [folder for folder in [*usual, *extra] if os.path.isdir(folder)]
        return os.pathsep.join(dict.fromkeys(ordered))

    async def _guarded_call(self, server: str, tool: str, arguments: dict[str, Any]) -> Any:
        """One call, with the reopening and retries :meth:`call` describes."""
        reads = self._reads(server, tool)
        attempts = self.READ_ATTEMPTS if reads else self.WRITE_ATTEMPTS
        for attempt in range(1, attempts + 1):
            session = await self._session_for(server, probe=not reads)
            try:
                result = await asyncio.wait_for(
                    session.call_tool(tool, arguments), self._settings.call_seconds
                )
            except asyncio.CancelledError:
                raise
            except BaseException as error:
                kind = self._kind(error)
                logger.info(
                    "%s: %s failed (%s), try %d of %d", server, tool, kind, attempt, attempts
                )
                if kind == "auth":
                    raise self._expired(server) from error
                if kind == "dead":
                    await self._close_dead(server, session)
                if attempt < attempts and kind in ("dead", "transient"):
                    await asyncio.sleep(self.BACKOFF_SECONDS[min(attempt - 1, 1)])
                    continue
                if kind == "other":
                    raise
                if reads:
                    raise self._failure(server, kind, error) from error
                raise McpOutcomeUnknown(
                    f"{server} was cut off during {tool}: it may or may not have been done. "
                    "Check before trying again."
                ) from error
            if AuthReplies.in_result(
                self._text_of(result), bool(getattr(result, "is_error", False))
            ):
                raise self._expired(server)
            self._last_ok[server] = time.monotonic()
            return result
        raise RuntimeError(f"{server} did not answer")  # unreachable: the last try raises

    async def _session_for(self, server: str, probe: bool = False) -> ClientSession:
        """A live session of ``server``: the current one if it answers, else a new one.

        A connection that has been idle a while is pinged first, and so is every one before a
        call that may change something (``probe``): reopening it before the request is sent is
        the only time such a call is safe to send again.
        """
        session = self._sessions.get(server)
        idle = time.monotonic() - self._last_ok.get(server, 0.0)
        if (
            session is not None
            and (probe or idle > self.PROBE_AFTER_IDLE)
            and not await self._alive(session)
        ):
            logger.info("%s does not answer a ping: opening the connection again", server)
            await self._close_dead(server, session)
            session = None
        if session is None:
            await self._restart(server)
            session = self._sessions.get(server)
        if session is None:
            status = self._status.get(server)
            if status is not None and status.needs_sign_in:
                raise self._expired(server)
            why = f": {status.error}" if status is not None and status.error else ""
            raise RuntimeError(f"{server} is not connected{why}")
        return session

    async def _close_dead(self, server: str, session: ClientSession) -> None:
        """Forget a connection that has died, and let its run end."""
        if self._sessions.get(server) is session:
            self._sessions.pop(server, None)
        status = self._status.get(server)
        if status is not None:
            status.connected = False
        stop = self._stops.get(server)
        if stop is not None:
            stop.set()

    async def _restart(self, server: str) -> None:
        """Open one app's connection again (it died), waiting for it to be up or to fail."""
        lock = self._locks.setdefault(server, asyncio.Lock())
        async with lock:
            if server in self._sessions:
                return  # another call has already done it
            config = next((known for known in self._servers if known.name == server), None)
            if config is None:
                return
            stop = self._stops.get(server)
            if stop is not None:
                stop.set()
                for _ in range(50):  # the old run lets its program go: at most five seconds
                    if self._stops.get(server) is not stop:
                        break
                    await asyncio.sleep(0.1)
            status = self._status.setdefault(server, ServerStatus(server))
            status.error, status.needs_sign_in = None, False
            ready = self._ready[server] = threading.Event()
            logger.info("opening the connection to %s again", server)
            task = asyncio.ensure_future(self._run_server(config, ready))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            await asyncio.to_thread(ready.wait, self._settings.startup_seconds)

    def _expired(self, server: str) -> McpAuthExpired:
        """Note that ``server`` needs a new sign-in, and the error that says so."""
        status = self._status.get(server)
        if status is not None:
            status.needs_sign_in = True
            status.error = "sign in needed"
        logger.info("%s needs the user to sign in again", server)
        return McpAuthExpired(self._sign_in_message(server))

    @staticmethod
    def _sign_in_message(server: str) -> str:
        return f"{server} needs you to sign in again: open Apps and press Sign in."

    def _reads(self, server: str, tool: str) -> bool:
        """Whether a tool only reads: so a repeat can do no harm."""
        for remote in self._remote.get(server, []):
            if remote.name == tool:
                hints = remote.annotations
                if hints is not None and hints.read_only_hint:
                    return True
                break
        return bool(self.READS.search(tool)) and not self.CHANGES.search(tool)

    @classmethod
    def _kind(cls, error: BaseException) -> str:
        """What a failed call was: ``auth``, ``dead`` (gone), ``transient`` or ``other``."""
        while isinstance(error, BaseExceptionGroup) and error.exceptions:
            error = error.exceptions[0]
        if isinstance(error, NeedsSignIn) or explain(error) == "sign in needed":
            return "auth"
        if AuthReplies.in_error(error):
            return "auth"
        name = type(error).__name__
        status = getattr(getattr(error, "response", None), "status_code", None)
        if isinstance(error, MCPError):
            if error.code == CONNECTION_CLOSED:
                return "dead"
            return (
                "transient"
                if re.search(r"timed? ?out|\b429\b|\b5\d\d\b", error.message)
                else "other"
            )
        if isinstance(status, int) and (status == 429 or status >= 500):
            return "transient"
        if name in cls.DEAD_ERRORS or isinstance(
            error, BrokenPipeError | ConnectionResetError | EOFError
        ):
            return "dead"
        if (
            isinstance(error, TimeoutError)
            or name in cls.TRANSIENT_ERRORS
            or isinstance(error, ConnectionError)
        ):
            return "transient"
        return "other"

    DEAD_ERRORS: ClassVar[frozenset[str]] = frozenset(
        {
            "ClosedResourceError",
            "BrokenResourceError",
            "EndOfStream",
            "RemoteProtocolError",
            "ReadError",
            "WriteError",
        }
    )
    TRANSIENT_ERRORS: ClassVar[frozenset[str]] = frozenset(
        {
            "ReadTimeout",
            "ConnectTimeout",
            "WriteTimeout",
            "PoolTimeout",
            "TimeoutException",
            "ConnectError",
        }
    )

    @staticmethod
    def _failure(server: str, kind: str, error: BaseException) -> RuntimeError:
        """The error for a read that kept failing, in words for the user."""
        reason = "stopped answering" if kind == "transient" else "was lost"
        return RuntimeError(f"{server} {reason}: {error}".strip(": "))

    @staticmethod
    def _text_of(result: Any) -> str:
        parts = [
            part.text
            for part in getattr(result, "content", [])
            if getattr(part, "type", "") == "text"
        ]
        return "\n".join(parts)
