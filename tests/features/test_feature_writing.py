"""Writing in any app: replies, rewrites, translations and exact edits, as text for the field."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.feature("Writing in any app")

DRAFT = "Hi Anna,\n\nThanks for the update.\n\nI will send the numbers tomorrow.\n\nBest,\nSuman"


def requests_to_the_model(sia) -> int:
    return len(sia.model.seen_messages)


def test_a_selection_is_rewritten_as_asked(product):
    sia = product(reply="Short version.")
    result = sia.write(
        app="Notes", field=DRAFT, selection="Thanks for the update.", instruction="make it shorter"
    )
    assert result["text"] == "Short version."
    assert result["replaces"] == "selection"
    assert "Thanks for the update." in str(sia.model.seen_messages[-1])


def test_an_empty_field_in_a_chat_is_a_reply_to_the_conversation(product):
    sia = product(reply="Sounds good, see you at 3.")
    result = sia.write(
        app="Slack",
        window="Anna",
        visible="Anna: can we meet tomorrow at 3?",
    )
    assert result["mode"] == "reply"
    assert result["text"] == "Sounds good, see you at 3."
    assert "can we meet tomorrow at 3?" in str(sia.model.seen_messages[-1])


def test_a_draft_is_polished_in_place(product):
    sia = product(reply="Polished draft.")
    result = sia.write(app="Mail", field="hey anna sry for the delay will send numbers tmrw")
    assert result["replaces"] == "field"
    assert result["text"] == "Polished draft."


def test_translating_names_a_language_and_changes_the_text(product):
    sia = product(reply="Hallo Anna, danke für das Update.")
    result = sia.write(
        app="Mail", field="Hi Anna, thanks for the update.", instruction="translate to German"
    )
    assert result["text"].startswith("Hallo")
    assert "German" in str(sia.model.seen_messages[-1])


def test_a_clear_deletion_is_done_exactly_without_asking_the_model(product):
    sia = product()
    before = requests_to_the_model(sia)
    result = sia.write(app="Notes", field=DRAFT, instruction="delete the second paragraph")
    assert "Thanks for the update." not in result["text"]
    assert "I will send the numbers tomorrow." in result["text"]
    assert requests_to_the_model(sia) == before, "a plain deletion must not need the model"


def test_an_edit_that_changes_nothing_says_so_and_pastes_nothing(product):
    sia = product(reply=DRAFT)
    result = sia.write(app="Notes", field=DRAFT, instruction="make it more formal")
    assert result["changed"] is False
    assert result["note"]


def test_an_email_never_gets_a_signature_name_the_user_did_not_give(product):
    sia = product(reply="Hello Ben,\n\nSee you Monday.\n\nBest regards,\nJohn Smith")
    result = sia.write(app="Mail", window="New message", instruction="write a short email to Ben")
    assert "John Smith" not in result["text"]


def test_what_was_written_is_remembered_for_the_same_again(product):
    sia = product(reply="Hi Anna, the report is ready.")
    sia.write(app="Slack", window="Anna", instruction="tell her the report is ready")
    sia.write(app="Slack", window="Ben", instruction="the same again but for Ben")
    assert "the report is ready" in str(sia.model.seen_messages[-1]).lower()
