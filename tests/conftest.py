"""Shared test setup: tests never reach the network."""

import socket

import httpx
import pytest

from sia.tools.web import DuckDuckGoBackend


@pytest.fixture(autouse=True)
def no_real_web_search(monkeypatch, request):
    """A question in a test is routed to research; the real search engine must not be asked.

    Tests marked ``live`` (``make verify``) are the one place the real web is used.
    """
    if request.node.get_closest_marker("live"):
        return

    def refuse(*_args, **_kwargs):
        raise RuntimeError("tests do not search the web")

    monkeypatch.setattr(
        DuckDuckGoBackend, "_real_ddgs_search", DuckDuckGoBackend._ddgs_search, raising=False
    )
    monkeypatch.setattr(DuckDuckGoBackend, "_ddgs_search", refuse)


@pytest.fixture(autouse=True)
def no_real_http(monkeypatch, request):
    """Nothing but this computer may be reached over HTTP: not Wikipedia, not a web page.

    A question in a test is researched, and its Wikipedia search and page reads used to go out
    for real, which made the tests slow and, with several pages parsed at once, crash. Tests
    marked ``live`` (``make verify``) are the one place the real web is used.
    """
    if request.node.get_closest_marker("live"):
        return
    original = httpx.HTTPTransport.handle_request

    def guarded(self, http_request):
        if http_request.url.host not in ("127.0.0.1", "localhost"):
            raise httpx.ConnectError("tests do not use the network")
        return original(self, http_request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", guarded)


@pytest.fixture(autouse=True)
def no_hostname_lookup(monkeypatch):
    """``socket.getfqdn`` asks DNS about this computer's name, which took 45 to 60 s on a macOS
    CI runner each time it was called (by ``smtplib``, ``http.server`` and others). A test never
    needs the real answer.
    """
    monkeypatch.setattr(socket, "getfqdn", lambda name="": name or "localhost")
