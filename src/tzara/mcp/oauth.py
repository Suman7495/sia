"""Signing in to a remote app (OAuth in the browser) and keeping the tokens."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from collections.abc import Awaitable, Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from mcp.client.auth import OAuthClientProvider
from mcp.shared.auth import (
    AuthorizationCodeResult,
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthMetadata,
    OAuthToken,
)

logger = logging.getLogger(__name__)


class NeedsSignIn(Exception):
    """The remote app wants the user to sign in first."""


class TokenFile:
    """The tokens and the registered client of each remote app, in one file only the user reads."""

    MODE = 0o600

    def __init__(self, path: Path) -> None:
        """Create the store.

        Args:
            path: The file.
        """
        self._path = path
        self._lock = threading.Lock()

    def for_app(self, name: str) -> AppTokens:
        """The storage the OAuth code uses for one app."""
        return AppTokens(self, name)

    def has_tokens(self, name: str) -> bool:
        """Whether the user has signed in to ``name``."""
        return bool(self._read().get(name, {}).get("tokens"))

    def forget(self, name: str) -> None:
        """Delete what is kept for ``name`` (it is removed from Tzara)."""
        with self._lock:
            data = self._read()
            if data.pop(name, None) is not None:
                self._write(data)

    def get(self, name: str, part: str) -> dict[str, Any] | None:
        """One saved part (``tokens`` or ``client``) of an app."""
        value = self._read().get(name, {}).get(part)
        return value if isinstance(value, dict) else None

    def put(self, name: str, part: str, value: dict[str, Any]) -> None:
        """Save one part of an app."""
        with self._lock:
            data = self._read()
            data.setdefault(name, {})[part] = value
            self._write(data)

    def _read(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            logger.warning("the sign-in file could not be read: signing in again may be needed")
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, data: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, self.MODE)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, self.MODE)  # a leftover file from a crash may have had another mode
        temporary.replace(self._path)  # atomic: a reader sees the old file or the new one


class AppTokens:
    """What the SDK's OAuth code asks of a store, kept per app in a :class:`TokenFile`."""

    def __init__(self, file: TokenFile, name: str) -> None:
        """Create the storage of one app."""
        self._file = file
        self._name = name

    async def get_tokens(self) -> OAuthToken | None:
        """The saved tokens, if the user has signed in."""
        saved = self._file.get(self._name, "tokens")
        return OAuthToken.model_validate(saved) if saved else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        """Save tokens (also called when they are refreshed), and the moment they run out.

        The SDK works the expiry out from when the token *arrived*, and forgets it on a restart:
        a day-old access token then looks valid, is refused, and the app asks to sign in again
        although the refresh token is good. The moment is saved so a restart can refresh first.
        """
        self._file.put(self._name, "tokens", tokens.model_dump(mode="json", exclude_none=True))
        if tokens.expires_in:
            self._file.put(self._name, "expiry", {"at": time.time() + tokens.expires_in})
        else:
            self._file.put(self._name, "expiry", {})

    def expires_at(self) -> float | None:
        """When the saved access token runs out, if that was known when it was saved."""
        at = (self._file.get(self._name, "expiry") or {}).get("at")
        return float(at) if isinstance(at, int | float) else None

    def metadata(self) -> OAuthMetadata | None:
        """The app's sign-in endpoints as found last time, so a refresh knows where to go."""
        saved = self._file.get(self._name, "metadata")
        try:
            return OAuthMetadata.model_validate(saved) if saved else None
        except ValueError:
            return None

    def set_metadata(self, metadata: OAuthMetadata) -> None:
        """Save the app's sign-in endpoints."""
        self._file.put(self._name, "metadata", metadata.model_dump(mode="json", exclude_none=True))

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        """The registration of Tzara with this app, if it has been made."""
        saved = self._file.get(self._name, "client")
        return OAuthClientInformationFull.model_validate(saved) if saved else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        """Save the registration."""
        self._file.put(self._name, "client", client_info.model_dump(mode="json", exclude_none=True))


class StoredTokenProvider(OAuthClientProvider):
    """The SDK's OAuth handler, made to use what was saved by an earlier run.

    Three things the SDK alone gets wrong after a restart, which made Notion ask to sign in
    again: it forgets when the access token runs out, it forgets where the token endpoint is
    (so a refresh goes to a guessed address), and a refused token goes straight to a browser
    sign-in without trying the refresh token first. Here the saved expiry and endpoints are
    put back, and a refresh is tried before any sign-in is asked for.
    """

    EARLY = 60.0  # refresh this many seconds before the token runs out

    _refreshing = False
    #: Whether a refused token is first tried with the refresh token. Not when the user pressed
    #: Sign in: that is asked for because what is saved does not work.
    refresh_first = True

    async def _initialize(self) -> None:
        await super()._initialize()
        storage = self.context.storage
        if not isinstance(storage, AppTokens):
            return
        metadata = storage.metadata()
        if metadata is not None and self.context.oauth_metadata is None:
            self.context.oauth_metadata = metadata
        tokens = self.context.current_tokens
        if tokens is None:
            return
        expires = storage.expires_at()
        expiry = expires - self.EARLY if expires is not None else None
        if tokens.refresh_token and (expiry is None or expiry <= time.time()):
            # Run out, or not known to be good. With the token endpoint known, refresh now. With
            # it not known (a file from before the endpoints were kept) a refresh would go to a
            # guessed address and, refused there, throw the refresh token away: send the old
            # token instead, and let the refusal lead to discovery and then to the refresh.
            expiry = time.time() - 1 if metadata is not None else None
        self.context.token_expiry_time = expiry

    async def _perform_authorization(self) -> Any:
        """Before a sign-in in the browser: try the refresh token, once."""
        if self.refresh_first and self.context.can_refresh_token():
            logger.info("the app refused the token: trying the refresh token before a sign-in")
            self._refreshing = True
            return await self._refresh_token()
        return await super()._perform_authorization()

    async def _handle_token_response(self, response: Any) -> None:
        refreshing, self._refreshing = self._refreshing, False
        if refreshing and response.status_code not in {200, 201}:
            self.context.clear_tokens()
            raise NeedsSignIn("sign in needed")  # the refresh token is no good: sign in again
        await super()._handle_token_response(response)
        self._remember_endpoints()

    async def _handle_refresh_response(self, response: Any) -> bool:
        done = await super()._handle_refresh_response(response)
        if done:
            self._remember_endpoints()
        else:
            logger.info("the refresh token was refused")
        return done

    def _remember_endpoints(self) -> None:
        storage = self.context.storage
        if isinstance(storage, AppTokens) and self.context.oauth_metadata is not None:
            storage.set_metadata(self.context.oauth_metadata)


class CallbackServer:
    """Catches the browser's return from the sign-in page, on this computer only."""

    PAGE = (
        b"<html><body style='font-family:system-ui;margin:4em'><h2>Signed in</h2>"
        b"<p>You can close this tab and go back to Tzara.</p></body></html>"
    )

    def __init__(self, port: int) -> None:
        """Create the server (it is not listening yet).

        Args:
            port: The port on 127.0.0.1. It is fixed, because the app remembers it as part of
                Tzara's registration.
        """
        self.port = port
        self._result: AuthorizationCodeResult | None = None
        self._arrived = threading.Event()
        self._server: ThreadingHTTPServer | None = None

    def start(self) -> None:
        """Start listening.

        Raises:
            OSError: If the port is in use.
        """
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                query = parse_qs(urlparse(self.path).query)
                code = (query.get("code") or [""])[0]
                if urlparse(self.path).path != "/callback" or not code:
                    self.send_response(404)
                    self.end_headers()
                    return
                owner._result = AuthorizationCodeResult(
                    code=code,
                    state=query["state"][0] if query.get("state") else None,
                    iss=query["iss"][0] if query.get("iss") else None,
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(owner.PAGE)
                owner._arrived.set()

            def log_message(self, *_args: Any) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True, name="tzara-oauth").start()

    async def wait(self, seconds: float) -> AuthorizationCodeResult:
        """Wait for the browser to come back.

        Raises:
            TimeoutError: If the user did not finish in time.
        """
        arrived = await asyncio.to_thread(self._arrived.wait, seconds)
        if not arrived or self._result is None:
            raise TimeoutError("the sign-in was not finished in time")
        return self._result

    def stop(self) -> None:
        """Stop listening."""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


class RemoteSignInProvider:
    """Builds the OAuth handler for one remote app, for connecting or for signing in."""

    def __init__(self, file: TokenFile, port: int) -> None:
        """Create the builder.

        Args:
            file: Where tokens are kept.
            port: The fixed port of the return address.
        """
        self._file = file
        self._port = port

    def for_connecting(self, name: str, url: str) -> OAuthClientProvider:
        """The handler used when the app starts: it never opens a browser by itself.

        Without tokens it raises :class:`NeedsSignIn`, which the status shows as "sign in".
        """

        async def refuse(_url: str) -> None:
            raise NeedsSignIn("sign in needed")

        return self._provider(name, url, refuse, self._nothing, refresh_first=True)

    def for_signing_in(
        self,
        name: str,
        url: str,
        server: CallbackServer,
        opened: Callable[[str], Awaitable[None]],
        seconds: float,
    ) -> OAuthClientProvider:
        """The handler used when the user pressed Sign in: ``opened`` gets the page to show."""

        async def callback() -> AuthorizationCodeResult:
            return await server.wait(seconds)

        return self._provider(name, url, opened, callback, refresh_first=False)

    @staticmethod
    async def _nothing() -> AuthorizationCodeResult:
        raise NeedsSignIn("sign in needed")

    def _provider(
        self,
        name: str,
        url: str,
        redirect: Callable[[str], Awaitable[None]],
        callback: Callable[[], Awaitable[AuthorizationCodeResult]],
        refresh_first: bool,
    ) -> OAuthClientProvider:
        metadata = OAuthClientMetadata(
            client_name="Tzara",
            redirect_uris=[f"http://127.0.0.1:{self._port}/callback"],  # type: ignore[list-item]
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method="none",
        )
        provider = StoredTokenProvider(
            server_url=url,
            client_metadata=metadata,
            storage=self._file.for_app(name),
            redirect_handler=redirect,
            callback_handler=callback,
        )
        provider.refresh_first = refresh_first
        return provider


def explain(error: BaseException) -> str:
    """What went wrong, in a sentence, seeing through the groups the SDK's task groups raise."""
    pending: list[BaseException] = [error]
    while pending:
        current = pending.pop()
        if isinstance(current, NeedsSignIn):
            return "sign in needed"
        pending.extend(getattr(current, "exceptions", ()))
    return str(error) or error.__class__.__name__
