"""Hotkey bar: tap Right Option and a small bar answers or writes, from any app.

The key, the bar's look and its decisions (chat or write, hide on click, pop up when an answer is
ready) are the Mac app's (``WriteKeyTests``, ``BarBehaviorTests``, ``PanelPlacementTests``). Here:
the server calls the bar makes.
"""

from __future__ import annotations

import threading
import time

import pytest

from features.rig import SwiftSuites

pytestmark = pytest.mark.feature("Hotkey bar")


def test_a_question_from_the_bar_streams_an_answer_and_ends_cleanly(product):
    sia = product(reply="Paris.")
    reply = sia.ask("what is the capital of France?")
    names = [name for name, _ in reply.events]
    assert reply.text == "Paris." and names[-1] == "done" and "error" not in names


def test_the_bar_can_wake_the_model_when_it_opens(product):
    sia = product()
    assert sia.client.post("/v1/wake", headers=sia.auth).status_code == 202


def test_a_write_from_the_bar_returns_the_text_and_what_it_replaces(product):
    sia = product(reply="Short version.")
    result = sia.write(app="Notes", field="A long and rambling draft.", instruction="shorter")
    assert result["text"] == "Short version." and result["replaces"] in ("field", "selection")


def test_a_second_message_while_the_first_is_answered_is_refused_not_queued(product):
    sia = product()
    sia.model.hold = threading.Event()  # the first reply waits here
    first = threading.Thread(target=lambda: sia.ask("a long question"))
    first.start()
    try:
        for _ in range(500):
            if sia.service.busy:
                break
            time.sleep(0.01)
        refused = sia.client.post("/v1/chat", json={"message": "hi"}, headers=sia.auth)
        assert refused.status_code == 409, "the bar shows the state; it must not be left waiting"
    finally:
        sia.model.hold.set()
        first.join(10)


def test_the_bar_can_stop_a_reply(product):
    sia = product()
    assert sia.client.post("/v1/interrupt", headers=sia.auth).status_code == 204


def test_a_new_chat_starts_empty_and_the_old_one_stays_listed(product):
    sia = product()
    sia.ask("hello there")
    assert sia.client.post("/v1/conversation/new", headers=sia.auth).status_code == 200
    assert sia.client.get("/v1/conversation", headers=sia.auth).json()["messages"] == []
    assert sia.client.get("/v1/memory", headers=sia.auth).json()["conversations"] >= 1


@pytest.mark.parametrize(
    ("suite", "least"),
    [
        ("WriteKeyTests", 8),  # a tap, a hold, and a tap spoiled by another key
        ("BarBehaviorTests", 10),  # chat or write, in code
        ("PanelPlacementTests", 8),  # beside the pointer, never off screen
        ("EditShortcutTests", 4),
        ("OpenRequestTests", 3),  # "open X" is done in code
        ("FieldSuggestionTests", 3),
    ],
)
def test_the_bar_itself_is_guarded_by_its_swift_tests(suite, least):
    assert SwiftSuites.tests_in(suite) >= least, f"{suite} is missing or thinner than it was"
