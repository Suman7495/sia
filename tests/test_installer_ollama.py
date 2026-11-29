"""Ollama setup and removal, and the record of what Sia installed (no network, no real programs)."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx

from helpers import FakeClock
from sia.config import InstallerSettings
from sia.installer.commands import CommandResult
from sia.installer.errors import SetupError
from sia.installer.ollama import OllamaSetup
from sia.installer.record import InstallRecord
from sia.installer.reporter import Reporter


class Runner:
    def __init__(self, succeed: bool = True, refuse: tuple[str, ...] = (), on_run=None) -> None:
        self.commands: list[list[str]] = []
        self.started: list[list[str]] = []
        self.succeed = succeed
        self.refuse = refuse
        self.on_run: Callable[[list[str]], object] | None = on_run
        self.on_start: Callable[[], object] | None = None

    def run(self, args):
        self.commands.append(list(args))
        if self.on_run:
            self.on_run(list(args))
        return CommandResult(0 if self.succeed and args[0] not in self.refuse else 1)

    def start(self, args):
        self.started.append(list(args))
        if self.on_start:
            self.on_start()
        return True


def setup(tmp_path, handler=None, runner=None):
    settings = InstallerSettings(
        ollama_app=tmp_path / "Ollama.app",
        ollama_cli=tmp_path / "bin" / "ollama",
        ollama_data=tmp_path / "ollama-data",
        wait_seconds=1,
        ollama_app_seconds=1,
    )
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request) if handler else httpx.Response(200, json={"models": []})

    clock = FakeClock()
    client = httpx.Client(transport=httpx.MockTransport(answer))
    runner = runner or Runner()
    ollama = OllamaSetup(
        settings, runner, client, Reporter(None, interactive=False),
        platform="darwin", sleep=clock.sleep, clock=clock,
    )  # fmt: skip
    return ollama, runner, seen, settings


def not_running(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("closed")


class TestModels:
    def test_a_model_is_deleted_through_ollamas_own_api(self, tmp_path):
        ollama, _, seen, _ = setup(tmp_path)
        assert ollama.delete_model("qwen3:8b") is True
        request = seen[-1]
        assert request.method == "DELETE" and request.url.path == "/api/delete"
        assert json.loads(request.content) == {"model": "qwen3:8b"}

    def test_a_model_ollama_does_not_have_is_not_an_error(self, tmp_path):
        ollama, *_ = setup(tmp_path, lambda r: httpx.Response(404))
        assert ollama.delete_model("nothing:1b") is False

    def test_the_models_are_listed_and_an_unreachable_ollama_lists_none(self, tmp_path):
        ollama, *_ = setup(
            tmp_path,
            lambda r: httpx.Response(200, json={"models": [{"name": "a:1"}, {"name": "b"}]}),
        )
        assert ollama.model_names() == ["a:1", "b"]
        down, *_ = setup(tmp_path, not_running)
        assert down.model_names() == [] and down.delete_model("a") is False


class TestRemovingTheOllamaSiaInstalled:
    def test_the_app_the_command_and_the_data_go_when_no_other_models_remain(self, tmp_path):
        ollama, runner, _, settings = setup(tmp_path, not_running)
        settings.ollama_app.mkdir()
        (settings.ollama_app / "x").write_text("app")
        settings.ollama_data.mkdir()
        (settings.ollama_data / "models").write_text("weights")
        settings.ollama_cli.parent.mkdir()
        settings.ollama_cli.symlink_to(
            settings.ollama_app / "gone"
        )  # dangling once the app is gone
        removed = ollama.remove("download", keep_models=False)
        assert not settings.ollama_app.exists() and not settings.ollama_data.exists()
        assert not settings.ollama_cli.is_symlink()
        assert any("quit" in " ".join(c) for c in runner.commands)  # asked it to quit first
        assert "the Ollama app" in removed and any("data folder" in item for item in removed)

    def test_other_models_keep_the_data_folder(self, tmp_path):
        ollama, _, _, settings = setup(tmp_path, not_running)
        settings.ollama_app.mkdir()
        settings.ollama_data.mkdir()
        ollama.remove("download", keep_models=True)
        assert not settings.ollama_app.exists() and settings.ollama_data.exists()

    def test_a_homebrew_install_is_removed_with_homebrew(self, tmp_path):
        ollama, runner, _, _ = setup(tmp_path, not_running)
        removed = ollama.remove("brew", keep_models=True)
        assert ["brew", "uninstall", "--cask", "ollama"] in runner.commands
        assert "the Ollama app (Homebrew)" in removed

    def test_an_app_that_cannot_be_deleted_goes_to_the_trash_or_says_how(
        self, tmp_path, monkeypatch
    ):
        ollama, runner, _, settings = setup(tmp_path, not_running)
        settings.ollama_app.mkdir()

        def refuse(path):
            raise PermissionError("not yours")

        monkeypatch.setattr("sia.installer.ollama.shutil.rmtree", refuse)
        try:
            ollama.remove("download", keep_models=True)
            raise AssertionError("the app is still there: it should have said so")
        except SetupError as error:
            assert "Trash" in str(error)
        assert any("Finder" in " ".join(c) for c in runner.commands)


class TestInstallingSaysHow:
    def test_homebrew_when_there_is_one_else_the_download(self, tmp_path, monkeypatch):
        ollama, *_ = setup(tmp_path)
        monkeypatch.setattr("sia.installer.ollama.shutil.which", lambda name: "/opt/brew")
        assert ollama.install() == "brew"


class TestTheRecord:
    def test_it_survives_a_restart_and_is_private(self, tmp_path):
        path = tmp_path / "data" / "install.json"
        record = InstallRecord(path)
        record.installed_ollama("brew")
        record.pulled("qwen3:8b")
        record.pulled("qwen3:8b")
        again = InstallRecord(path)
        assert again.ollama_via == "brew" and again.models == ["qwen3:8b"]
        assert oct(path.stat().st_mode)[-3:] == "600"
        again.clear()
        assert not path.exists() and InstallRecord(path).models == []

    def test_a_damaged_file_is_an_empty_record_not_a_crash(self, tmp_path):
        path = tmp_path / "install.json"
        path.write_text("{not json")
        assert InstallRecord(path).ollama_via == ""


class TestStartingOllama:
    """A freshly installed app can wait for a click; setup must not."""

    @staticmethod
    def server(up: dict[str, bool]):
        def answer(request: httpx.Request) -> httpx.Response:
            if not up["now"]:
                raise httpx.ConnectError("closed")
            return httpx.Response(200, json={"version": "0"})

        return answer

    def test_a_running_server_is_left_alone(self, tmp_path):
        ollama, runner, _, _ = setup(tmp_path, self.server({"now": True}))
        ollama.ensure_running()
        assert runner.commands == [] and runner.started == []

    def test_the_app_is_trusted_if_macos_accepts_it_then_opened(self, tmp_path):
        up = {"now": False}
        runner = Runner(on_run=lambda args: up.update(now=True) if args[0] == "open" else None)
        ollama, _, _, settings = setup(tmp_path, self.server(up), runner)
        settings.ollama_app.mkdir()
        ollama.ensure_running()
        assert [c[0] for c in runner.commands] == ["spctl", "xattr", "open"]
        assert runner.started == []

    def test_an_app_macos_does_not_accept_keeps_its_flag(self, tmp_path):
        up = {"now": False}
        runner = Runner(refuse=("spctl",), on_run=lambda a: up.update(now=a[0] == "open"))
        ollama, _, _, settings = setup(tmp_path, self.server(up), runner)
        settings.ollama_app.mkdir()
        ollama.ensure_running()
        assert "xattr" not in [c[0] for c in runner.commands]

    def test_an_app_that_waits_for_a_click_is_bypassed_by_starting_its_server(self, tmp_path):
        up = {"now": False}
        runner = Runner()
        runner.on_start = lambda: up.update(now=True)
        ollama, _, _, settings = setup(tmp_path, self.server(up), runner)
        binary = settings.ollama_app / settings.ollama_binary
        binary.parent.mkdir(parents=True)
        binary.write_text("")
        ollama.ensure_running()
        assert runner.started == [[str(binary), "serve"]]

    def test_when_nothing_works_setup_says_what_to_do(self, tmp_path):
        import pytest

        ollama, runner, _, _ = setup(tmp_path, self.server({"now": False}))
        with pytest.raises(SetupError, match="confirm it"):
            ollama.ensure_running()
        assert runner.started == []  # no binary to start
