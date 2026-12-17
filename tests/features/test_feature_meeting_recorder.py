"""Meeting recorder: a transcript becomes notes, action items and a follow-up draft.

The recording itself (microphone, system audio, speech recognition) is the Mac app's job and is
covered by the app's tests (``make app-test``: ``TranscriptTests``). This guards what the server
does with the transcript the app posts.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from features.rig import SwiftSuites
from jobs_helpers import ScriptedModel
from sia.prompts import JobPrompts

pytestmark = pytest.mark.feature("Meeting recorder")

PROMPTS = JobPrompts()
TRANSCRIPT = "\n".join(f"Speaker {i % 2}: we talked about item {i}." for i in range(300))
EXTRACT = (
    '{"decisions": ["Ship on Friday"], '
    '"points": [{"topic": "Pricing", "point": "Budget fine"}], '
    '"questions": ["Who owns support?"], "risks": ["Demo video is late"], '
    '"actions": [{"owner": "Ana", "task": "Send deck", "due": "Mon", "source": "[12:31]"}, '
    '{"owner": "", "task": "Send deck.", "due": "", "source": ""}]}'
)


def meeting_model(extract: str = EXTRACT) -> ScriptedModel:
    return ScriptedModel(
        ("This is part of a meeting", extract),
        ("Write a summary", "A good meeting."),
        ("Write a short follow-up email", "Thanks all."),
    )


def notes_of(record) -> str:
    return next(Path(f) for f in record["files"] if f.endswith(".md")).read_text()


def test_a_transcript_becomes_notes_with_decisions_actions_and_questions(product):
    sia = product(task_model=meeting_model())
    record = sia.task("meeting", TRANSCRIPT)
    assert record["status"] == "done", record["error"]
    notes = notes_of(record)
    for heading in (
        "## Summary",
        "## Key points by topic",
        "## Decisions",
        "## Action items",
        "## Open questions",
        "## Risks and blockers",
        "## Follow-up email (draft)",
        "## To-do",
    ):
        assert heading in notes, heading
    assert "- Ship on Friday" in notes and "- Who owns support?" in notes
    assert "| Ana | Send deck | Mon | [12:31] |" in notes
    assert "A good meeting." in notes and "Thanks all." in notes


def test_the_same_action_said_twice_is_listed_once(product):
    notes = notes_of(product(task_model=meeting_model()).task("meeting", TRANSCRIPT))
    assert notes.count("| Ana | Send deck |") == 1


def test_no_owner_or_date_is_invented(product):
    extract = '{"actions": [{"owner": "", "task": "Book a room", "due": ""}]}'
    notes = notes_of(product(task_model=meeting_model(extract)).task("meeting", TRANSCRIPT))
    assert f"| {PROMPTS.unassigned} | Book a room | {PROMPTS.no_date} |" in notes


def test_the_transcript_is_saved_beside_the_notes(product):
    record = product(task_model=meeting_model()).task(
        "meeting", "Meeting: Board call\n" + TRANSCRIPT
    )
    names = sorted(Path(f).name for f in record["files"])
    assert names == ["Meeting - Board call - transcript.txt", "Meeting - Board call.md"]


def test_me_becomes_the_users_own_name(product):
    sia = product(task_model=meeting_model())
    sia.ask("my name is Suman")
    text = "Meeting: Sync\n[00:05] Me: hello there\nOthers: hi\n" + TRANSCRIPT
    record = sia.task("meeting", text)
    saved = next(Path(f) for f in record["files"] if f.endswith(".txt")).read_text()
    assert "[00:05] Suman: hello there" in saved and "Others: hi" in saved


def test_a_long_meeting_is_read_in_pieces(product):
    model = meeting_model()
    product(task_model=model).task("meeting", TRANSCRIPT)
    assert len(model.asked("This is part of a meeting")) > 1


def test_a_short_recording_still_gets_notes_and_a_tiny_one_says_it_is_too_short(product):
    sia = product(task_model=meeting_model())
    short = "Meeting: Quick sync\n[00:01] Me: Ship on Friday?\nOthers: Yes. Ana sends the deck."
    assert sia.task("meeting", short)["status"] == "done"
    tiny = sia.task("meeting", "Meeting: Quick sync\nMe: hello", seconds=5)
    assert tiny["status"] == "failed" and tiny["error"] == PROMPTS.meeting_too_short


def test_an_audio_file_with_no_transcriber_fails_at_once_and_says_so(product, tmp_path):
    audio = tmp_path / "call.m4a"
    audio.write_bytes(b"audio")
    record = product(task_model=meeting_model()).task("meeting", f"notes for {audio}", seconds=5)
    assert record["status"] == "failed" and record["error"]


def test_the_recording_and_transcript_assembly_are_guarded_by_the_apps_swift_tests():
    assert SwiftSuites.tests_in("TranscriptTests") >= 15, "the transcript tests are gone or thinner"
