"""One test group per README feature.

The README's feature table is the list of promises. Each row has tests marked
``@pytest.mark.feature("<row name>")``, written against the feature's public entry point (the
server, the agent, a task), not its internals. ``test_readme_sync.py`` fails when a row has no
test or a test names a row that is not in the table, so a new feature cannot ship unguarded.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from features.rig import Internet, Product
from features.rig import internet_fixture as internet  # noqa: F401  (a fixture, found by name)


@pytest.fixture(name="product")
def product_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    internet: Internet,  # noqa: F811  (the fixture, asked for by name)
) -> Iterator[Callable[..., Product]]:
    """A factory for running Sia servers; every one is shut down after the test."""
    made: list[Product] = []

    def build(**options: Any) -> Product:
        server = Product(tmp_path, monkeypatch, **options)
        server.__enter__()
        made.append(server)
        return server

    yield build
    for server in made:
        server.__exit__(None, None, None)


@pytest.fixture(autouse=True)
def nothing_touches_the_real_mac(monkeypatch: pytest.MonkeyPatch) -> None:
    """A feature test can never open an app, drive a browser or ask a real mail server.

    Programs that act on the user's machine fail the test on the spot, and the mail domain check
    (plain DNS) is answered from here.
    """
    import subprocess

    from sia.jobs.mailcheck import MailDomains

    real = subprocess.Popen.__init__
    forbidden = {"osascript", "open", "cliclick", "pbcopy", "pbpaste", "npx", "uvx", "node"}

    def guarded(self: Any, args: Any, *rest: Any, **options: Any) -> None:
        program = args[0] if isinstance(args, (list, tuple)) and args else str(args)
        if str(program).split("/")[-1] in forbidden:
            raise AssertionError(f"a feature test tried to run {program}")
        real(self, args, *rest, **options)

    monkeypatch.setattr(subprocess.Popen, "__init__", guarded)
    monkeypatch.setattr(MailDomains, "accepts_mail", lambda _self, _domain: True)


@pytest.fixture(name="live_product")
def live_product_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[..., Product]]:
    """Like ``product`` but with the real local model and the real web (``make verify``).

    Skipped when Ollama is not running or the configured model is not installed. The Mac itself
    is still never touched: apps are not opened and the browser is not driven.
    """
    import httpx

    from sia.config import SiaConfig

    wanted = SiaConfig().model.split(":", 1)[1]
    try:
        installed = httpx.get("http://127.0.0.1:11434/api/tags", timeout=3).json()["models"]
    except Exception:
        pytest.skip("Ollama is not running")
    if wanted not in {m["name"] for m in installed}:
        pytest.skip(f"the model {wanted} is not installed")
    made: list[Product] = []

    def build(**options: Any) -> Product:
        server = Product(tmp_path, monkeypatch, live=True, **options)
        server.__enter__()
        made.append(server)
        return server

    yield build
    for server in made:
        server.__exit__(None, None, None)
