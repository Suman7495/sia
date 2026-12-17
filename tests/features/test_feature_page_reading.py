"""Page and document reading: summarize or translate the page or file the user has open."""

from __future__ import annotations

import pytest

from features.rig import article

pytestmark = pytest.mark.feature("Page and document reading")

PAGE = "https://news.example.org/story"


def shown(sia) -> str:
    return "\n".join(m.text for messages in sia.model.seen_messages for m in messages)


def test_the_open_web_page_is_read_and_given_to_the_model(product, internet):
    internet.pages[PAGE] = article(
        "Harbour opens",
        "The new harbour opened on Monday after six years of construction by the city council.",
        "Mayor Lena Voss said the harbour will handle forty thousand containers every year.",
    )
    sia = product()
    sia.ask(
        "summarize this page",
        screen={"app": "Safari", "window": "Harbour opens", "address": PAGE},
    )
    assert "forty thousand containers" in shown(sia)
    assert PAGE in internet.requested


def test_a_page_that_refuses_is_said_plainly_and_never_invented(product, internet):
    sia = product()
    sia.ask(
        "summarize this page",
        screen={"app": "Safari", "window": "Locked", "address": "https://locked.example.org/a"},
    )
    assert "not available" in shown(sia).lower()


def test_a_local_text_file_is_read(product, tmp_path):
    notes = tmp_path / "notes.md"
    notes.write_text("Meeting plan: ship the beta on Friday, invite twelve customers.")
    sia = product()
    sia.ask("summarize this document", screen={"app": "Notes", "address": str(notes)})
    assert "ship the beta on Friday" in shown(sia)


def test_secrets_and_hidden_files_are_never_read(product, tmp_path):
    env = tmp_path / ".env"
    env.write_text("API_KEY=sk-should-never-be-shown")
    sia = product()
    sia.ask("summarize this document", screen={"app": "Editor", "address": str(env)})
    assert "sk-should-never-be-shown" not in shown(sia)


def test_a_selection_wins_over_reading_the_page(product, internet):
    sia = product()
    sia.ask(
        "translate this to German",
        screen={
            "app": "Safari",
            "address": PAGE,
            "selection": "The harbour opened on Monday.",
        },
    )
    assert "The harbour opened on Monday." in shown(sia)
    assert PAGE not in internet.requested
