"""Local and private: a local model, nothing leaves the Mac, only the owner can reach the server."""

from __future__ import annotations

import logging
import os
import stat

import pytest

from sia.config import ServerSettings, SiaConfig

pytestmark = pytest.mark.feature("Local and private")


def test_the_default_model_runs_on_this_mac():
    assert SiaConfig().model.startswith("ollama:")


def test_the_server_only_listens_on_this_computer():
    assert ServerSettings.HOST == "127.0.0.1"


def test_a_chat_that_needs_no_web_sends_nothing_over_the_network(product, internet):
    sia = product()
    sia.ask("hi")
    sia.ask("my name is Dana")
    sia.ask("what do you remember about me?")
    assert internet.requested == [], f"data left the Mac: {internet.requested}"


def test_every_request_without_the_token_is_refused(product):
    sia = product()
    for method, path in [("get", "/v1/memory"), ("post", "/v1/chat"), ("post", "/v1/tasks")]:
        assert sia.client.request(method, path).status_code == 401


def test_a_web_page_cannot_talk_to_the_server_even_with_the_token(product):
    sia = product()
    refused = sia.client.get("/v1/memory", headers={**sia.auth, "Origin": "https://evil.example"})
    assert refused.status_code == 403


def test_a_web_page_cannot_reach_it_under_its_own_domain_name(product):
    sia = product()
    assert sia.client.get("/v1/health", headers={"Host": "evil.example:8927"}).status_code == 400


def test_what_is_remembered_is_in_a_file_only_the_owner_can_read(product):
    sia = product()
    sia.ask("my name is Dana")
    folder = sia.directory
    assert stat.S_IMODE(os.stat(folder / "memory.db").st_mode) == 0o600
    assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700


def test_the_log_never_holds_what_was_said(product, caplog):
    sia = product(reply="The launch code is tangerine-77.")
    with caplog.at_level(logging.INFO):
        sia.ask("my secret word is pineapple-4242")
    assert "pineapple-4242" not in caplog.text
    assert "tangerine-77" not in caplog.text


def test_the_user_can_see_and_erase_everything_remembered(product):
    sia = product()
    sia.ask("my name is Dana")
    assert sia.client.get("/v1/memory", headers=sia.auth).json()["facts"]
    assert sia.client.delete("/v1/memory", headers=sia.auth).status_code == 204
    again = sia.client.get("/v1/memory", headers=sia.auth).json()
    assert again["facts"] == [] and again["conversations"] == 0
