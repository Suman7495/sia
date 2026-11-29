"""Model readiness, keys and downloads."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import httpx
import pytest

from sia.server.setup import KeyStore, ModelSetup


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for variable in KeyStore.VARIABLES.values():
        monkeypatch.delenv(variable, raising=False)


def handler_with(models: list[str]) -> httpx.Client:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": [{"name": name} for name in models]})

    return httpx.Client(transport=httpx.MockTransport(answer))


def need_of(setup: ModelSetup, model_id: str) -> str:
    for provider in setup.overview():
        for model in provider["models"]:  # type: ignore[attr-defined]
            if model["id"] == model_id:
                return str(model["need"])
    raise AssertionError(model_id)


def test_key_is_saved_private_and_used(tmp_path: Path) -> None:
    keys = KeyStore(tmp_path / "keys.json")
    keys.save("anthropic", " sk-test ")
    assert os.environ["ANTHROPIC_API_KEY"] == "sk-test"
    assert stat.S_IMODE((tmp_path / "keys.json").stat().st_mode) == 0o600
    del os.environ["ANTHROPIC_API_KEY"]
    KeyStore(tmp_path / "keys.json").apply()
    assert os.environ["ANTHROPIC_API_KEY"] == "sk-test"


@pytest.mark.parametrize("bad", ["", "two words", "x" * 501])
def test_bad_key_refused(tmp_path: Path, bad: str) -> None:
    with pytest.raises(ValueError):
        KeyStore(tmp_path / "keys.json").save("openai", bad)


def test_models_report_what_they_need(tmp_path: Path) -> None:
    keys = KeyStore(tmp_path / "keys.json")
    setup = ModelSetup(keys, "http://ollama.test", handler_with(["qwen3:8b"]))
    assert need_of(setup, "ollama:qwen3:8b") == "ready"
    assert need_of(setup, "ollama:mistral") == "download"
    assert need_of(setup, "anthropic:claude-opus-4-8") == "key"
    keys.save("anthropic", "sk-test")
    assert need_of(setup, "anthropic:claude-opus-4-8") == "ready"


def test_ollama_not_running(tmp_path: Path) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no", request=request)

    client = httpx.Client(transport=httpx.MockTransport(refuse))
    setup = ModelSetup(KeyStore(tmp_path / "k"), "http://ollama.test", client)
    assert need_of(setup, "ollama:qwen3:8b") == "ollama"


def test_only_local_models_download(tmp_path: Path) -> None:
    setup = ModelSetup(KeyStore(tmp_path / "k"), "http://ollama.test", handler_with([]))
    with pytest.raises(ValueError):
        setup.start_download("openai:gpt-4o")


def recording_client(models: list[str], seen: list[httpx.Request]) -> httpx.Client:
    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "DELETE":
            gone = request.read().decode()
            return httpx.Response(200 if any(m in gone for m in models) else 404)
        return httpx.Response(200, json={"models": [{"name": name} for name in models]})

    return httpx.Client(transport=httpx.MockTransport(answer))


def test_models_not_in_the_catalogue_are_listed(tmp_path: Path) -> None:
    setup = ModelSetup(
        KeyStore(tmp_path / "k"),
        "http://ollama.test",
        handler_with(["gemma3:4b", "mistral:latest"]),
    )
    assert need_of(setup, "ollama:gemma3:4b") == "ready"
    ids = [m["id"] for p in setup.overview() for m in p["models"]]  # type: ignore[attr-defined]
    assert ids.count("ollama:mistral") == 1
    assert not any(str(i).endswith(":latest") for i in ids)


@pytest.mark.parametrize("bad", ["", "anthropic:claude-opus-4-8", "a b", "-x", "x;rm", "a" * 101])
def test_only_valid_local_names_download(tmp_path: Path, bad: str) -> None:
    setup = ModelSetup(KeyStore(tmp_path / "k"), "http://ollama.test", handler_with([]))
    with pytest.raises(ValueError):
        setup.start_download(bad)


def test_delete_removes_the_model_and_the_record(tmp_path: Path) -> None:
    from sia.installer.record import InstallRecord

    record = InstallRecord(tmp_path / "install.json")
    record.pulled("gemma3:4b")
    seen: list[httpx.Request] = []
    setup = ModelSetup(
        KeyStore(tmp_path / "k"),
        "http://ollama.test",
        recording_client(["gemma3:4b"], seen),
        record,
    )
    assert setup.delete("ollama:gemma3:4b") is True
    assert record.models == []
    assert setup.delete("ollama:other") is False


def test_delete_refuses_other_providers(tmp_path: Path) -> None:
    setup = ModelSetup(KeyStore(tmp_path / "k"), "http://ollama.test", handler_with([]))
    with pytest.raises(ValueError):
        setup.delete("openai:gpt-4o")
