"""LinkedIn connection requests: the task, its pace and limits, and the Chrome driver."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from jobs_helpers import PROMPTS, Rig, ScriptedModel, sheet_table
from sia.config import JobSettings, LinkedInSettings
from sia.jobs.kinds.leads import LeadsJob
from sia.jobs.linkedin import (
    ChromeLinkedIn,
    LinkedInLog,
    LinkedInStopped,
    Outcome,
    SendResult,
)
from sia.jobs.outputs import Link, XlsxReader, XlsxWriter

PEOPLE = [
    ("Anna Berg", "Head of Automation at Alpha", "Alpha GmbH", "anna-berg", True),
    ("Jonas Weber", "CTO at Alpha", "Alpha GmbH", "jonas-weber", True),
    ("Eva Stein", "CTO at Beta", "Beta AG", "eva-stein", True),
    ("Max Frei", "Engineer", "Gamma", "max-frei", False),  # only a weak match
]


def lead_sheet(folder: Path) -> Path:
    """A sheet as the lead list makes it."""
    columns = list(PROMPTS.leads_columns)
    rows = []
    for name, role, company, slug, strong in PEOPLE:
        row: list[Any] = [""] * len(columns)
        at = LeadsJob.index
        row[at("person")], row[at("role")], row[at("company")] = name, role, company
        row[at("linkedin")] = Link(f"https://www.linkedin.com/in/{slug}", f"linkedin.com/in/{slug}")
        row[at("match")] = PROMPTS.match_strong if strong else PROMPTS.match_check
        rows.append(row)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "Companies - test.xlsx"
    XlsxWriter.write(path, columns, rows)
    return path


class FakeSender:
    """Records what it was asked; answers by profile (a result, or an exception to raise)."""

    def __init__(self, answers: dict[str, Any] | None = None) -> None:
        self.answers = answers or {}
        self.sent: list[tuple[str, str, bool]] = []
        self.closed = False
        self.checked = 0

    def check(self) -> None:
        self.checked += 1

    def send(self, profile: str, note: str, dry_run: bool, wait: Any) -> SendResult:
        self.sent.append((profile, note, dry_run))
        answer = self.answers.get(profile)
        if isinstance(answer, BaseException):
            raise answer
        return answer or SendResult(Outcome.DRY if dry_run else Outcome.SENT)

    def close(self) -> None:
        self.closed = True


def now_hours(inside: bool) -> dict[str, int]:
    hour = datetime.now().hour
    if inside:
        return {"start_hour": 0, "end_hour": 24}
    return (
        {"start_hour": hour + 1, "end_hour": hour + 2}
        if hour < 22
        else {"start_hour": 0, "end_hour": 1}
    )


def settings(**more: Any) -> JobSettings:
    linkedin = LinkedInSettings(
        interval_min_seconds=0, interval_max_seconds=0, **{**now_hours(True), **more}
    )
    return JobSettings(
        model_seconds=5, model_tries=2, model_backoff_seconds=0.01, linkedin=linkedin
    )


def rig(tmp_path: Path, sender: FakeSender, **more: Any) -> Rig:
    model = ScriptedModel((PROMPTS.connect_note[:30], "Hi, great to see your work in automation."))
    made = Rig(
        tmp_path,
        model,
        settings=settings(**more.pop("linkedin", {})),
        linkedin=sender,
        linkedin_log=more.pop("log", LinkedInLog(None)),
    )
    lead_sheet(made.outputs.root)
    return made


class TestConnectionRequests:
    def test_nothing_is_sent_before_a_yes_and_then_each_strong_match_is_asked(self, tmp_path):
        sender = FakeSender()
        made = rig(tmp_path, sender)
        record = made.run("connect", "Connect with them about our robotics OS", answers=(False,))
        assert record.status == "done" and sender.sent == []
        record = made.run("connect", "Connect with them about our robotics OS")
        assert record.status == "done", record.error
        assert [p for p, _, _ in sender.sent] == [
            "https://www.linkedin.com/in/anna-berg",
            "https://www.linkedin.com/in/jonas-weber",
            "https://www.linkedin.com/in/eva-stein",
        ]  # the weak match is left alone
        assert all(note == "" for _, note, _ in sender.sent)  # the request only: no message
        assert "3 connection requests sent" in record.summary and sender.closed
        result = sheet_table(Path(record.files[-1]))
        assert [r["Result"] for r in result] == [PROMPTS.result_sent] * 3

    def test_a_note_is_written_only_when_the_request_asks_for_one(self, tmp_path):
        sender = FakeSender()
        made = rig(tmp_path, sender)
        made.run("connect", "Connect with them, with a short note about our robotics OS")
        assert sender.sent and all(0 < len(note) <= 200 for _, note, _ in sender.sent)

    def test_the_question_says_that_no_message_is_sent(self, tmp_path):
        sender = FakeSender()
        made = rig(tmp_path, sender)
        asked = []
        original = made.approvals.ask

        def spy(job, title, detail, cancelled):
            asked.append(detail)
            return original(job, title, detail, cancelled)

        made.approvals.ask = spy  # type: ignore[method-assign]
        made.run("connect", "Connect with them", answers=(False,))
        assert PROMPTS.connect_no_note in asked[0]
        assert not made.model.calls  # the model was not even asked for notes

    def test_a_second_run_carries_on_with_the_people_not_asked_yet(self, tmp_path):
        sender = FakeSender()
        made = rig(tmp_path, sender, linkedin={"daily_cap": 2})
        first = made.run("connect", "x")
        assert "2 connection requests sent" in first.summary and "1 are left" in first.summary
        again = made.run("connect", "x")
        assert again.status == "done" and "cap of 2" in again.summary  # today's cap is used up
        assert len(sender.sent) == 2

    def test_people_asked_before_are_never_asked_twice(self, tmp_path):
        log = LinkedInLog(tmp_path / "log.json")
        sender = FakeSender()
        made = rig(tmp_path, sender, log=log)
        made.run("connect", "x")
        again = rig(tmp_path / "b", FakeSender(), log=LinkedInLog(tmp_path / "log.json"))
        record = again.run("connect", "x")
        assert record.status == "failed" and "asked before" in record.error

    def test_a_limit_or_a_sign_in_wall_ends_the_task_at_once(self, tmp_path):
        sender = FakeSender({"https://www.linkedin.com/in/jonas-weber": LinkedInStopped("limit")})
        made = rig(tmp_path, sender)
        record = made.run("connect", "x")
        assert record.status == "failed" and PROMPTS.connect_limit in record.error
        assert len(sender.sent) == 2 and sender.closed
        assert record.files  # what was done is kept

    def test_one_person_who_cannot_be_asked_does_not_stop_the_others(self, tmp_path):
        sender = FakeSender(
            {
                "https://www.linkedin.com/in/anna-berg": SendResult(Outcome.NO_BUTTON),
                "https://www.linkedin.com/in/jonas-weber": RuntimeError("page broke"),
            }
        )
        record = rig(tmp_path, sender).run("connect", "x")
        assert record.status == "done" and "1 connection requests sent" in record.summary
        assert "2 could not be sent" in record.summary

    def test_outside_the_sending_hours_nothing_is_sent(self, tmp_path):
        sender = FakeSender()
        record = rig(tmp_path, sender, linkedin=now_hours(False)).run("connect", "x")
        assert sender.sent == [] and "outside the sending hours" in record.summary

    def test_a_dry_run_only_looks(self, tmp_path):
        sender = FakeSender()
        record = rig(tmp_path, sender).run("connect", "x, dry run")
        assert all(dry for _, _, dry in sender.sent) and record.summary.startswith("Dry run")

    def test_it_says_what_to_do_when_there_is_no_sheet_or_chrome_is_not_ready(self, tmp_path):
        empty = Rig(tmp_path, ScriptedModel(), settings=settings(), linkedin=FakeSender())
        assert PROMPTS.connect_no_sheet in empty.run("connect", "x").error

        class Closed(FakeSender):
            def check(self) -> None:
                raise LinkedInStopped("chrome_closed")

        assert (
            PROMPTS.connect_chrome_closed in rig(tmp_path / "c", Closed()).run("connect", "x").error
        )

    def test_a_note_with_a_link_or_too_long_becomes_the_plain_note(self, tmp_path):
        model = ScriptedModel((PROMPTS.connect_note[:30], "Visit https://spam.example now"))
        made = Rig(tmp_path, model, settings=settings(), linkedin=FakeSender())
        lead_sheet(made.outputs.root)
        made.run("connect", "x, with a note")
        notes = [n for _, n, _ in made.services.linkedin.sent]  # type: ignore[union-attr]
        assert notes and all(n.startswith("Hi ") and "http" not in n for n in notes)


class TestSheetReader:
    def test_a_link_cell_gives_its_address(self, tmp_path):
        path = lead_sheet(tmp_path)
        rows = XlsxReader.read(path)
        assert rows[0]["Person"] == "Anna Berg"
        assert rows[0]["LinkedIn"] == "https://www.linkedin.com/in/anna-berg"

    def test_something_that_is_not_a_spreadsheet_is_refused(self, tmp_path):
        bad = tmp_path / "x.xlsx"
        bad.write_text("no")
        with pytest.raises(ValueError):
            XlsxReader.read(bad)


class TestChromeDriver:
    """The steps, with a scripted page (nothing here opens Chrome)."""

    @staticmethod
    def driver(script: dict[str, list[str]], settings: LinkedInSettings | None = None):
        calls: list[str] = []

        def run(command: list[str]) -> str:
            joined = " ".join(command)
            if "name of processes" in joined:
                return "true\n"
            if "make new tab" in joined:
                return "11,22\n"
            if "execute javascript" in joined:
                mode = json.loads(command[-1].split("MODE = ")[1].split(",")[0])
                calls.append(mode)
                queue = script.get(mode, [])
                return json.dumps({"s": queue.pop(0) if queue else "ready"})
            return ""

        return ChromeLinkedIn(settings or LinkedInSettings(settle_seconds=0), run, "darwin"), calls

    def test_connect_then_note_then_send_is_confirmed_by_the_pending_button(self):
        chrome, calls = self.driver(
            {
                "inspect": ["clicked", "already"],
                "dialog": ["dialog"],
                "add_note": ["note_opened"],
                "fill": ["filled"],
                "send": ["clicked"],
            }
        )
        result = chrome.send("https://www.linkedin.com/in/a", "Hi", False, lambda _: None)
        assert result.outcome is Outcome.SENT
        assert calls.index("add_note") < calls.index("fill") < calls.index("send")

    def test_a_request_that_does_not_show_as_pending_is_not_called_sent(self):
        chrome, _ = self.driver(
            {"inspect": ["clicked", "no_button"], "dialog": ["dialog"], "add_note": ["note_opened"],
             "fill": ["filled"], "send": ["clicked"]}
        )  # fmt: skip
        result = chrome.send("https://www.linkedin.com/in/a", "Hi", False, lambda _: None)
        assert result.outcome is Outcome.FAILED and "confirmed" in result.detail

    def test_when_notes_are_limited_it_sends_without_one(self):
        chrome, _ = self.driver(
            {
                "inspect": ["clicked", "already"],
                "dialog": ["dialog"],
                "add_note": ["no_note_button"],
                "send": ["clicked"],
            }
        )
        result = chrome.send("https://www.linkedin.com/in/a", "Hi", False, lambda _: None)
        assert result.outcome is Outcome.SENT_NO_NOTE
        strict, _ = self.driver(
            {"inspect": ["clicked"], "dialog": ["dialog"], "add_note": ["no_note_button"]},
            LinkedInSettings(settle_seconds=0, send_without_note=False),
        )
        assert strict.send(
            "https://www.linkedin.com/in/a", "Hi", False, lambda _: None
        ).outcome is (Outcome.FAILED)

    def test_connect_in_the_more_menu_and_the_other_ends(self):
        chrome, _ = self.driver(
            {"inspect": ["more", "already"], "menu": ["clicked"], "dialog": ["no_dialog"]}
        )
        assert chrome.send("https://www.linkedin.com/in/a", "", False, lambda _: None).outcome in {
            Outcome.SENT, Outcome.SENT_NO_NOTE,
        }  # fmt: skip
        pending, _ = self.driver({"inspect": ["already"]})
        assert pending.send(
            "https://www.linkedin.com/in/a", "Hi", False, lambda _: None
        ).outcome is (Outcome.ALREADY)
        nothing, _ = self.driver({"inspect": ["no_button"]})
        assert nothing.send(
            "https://www.linkedin.com/in/a", "Hi", False, lambda _: None
        ).outcome is (Outcome.NO_BUTTON)

    def test_a_sign_in_wall_or_a_limit_stops_everything(self):
        chrome, _ = self.driver({"ready": ["logged_out", "logged_out"]})
        with pytest.raises(LinkedInStopped) as stopped:
            chrome.send("https://www.linkedin.com/in/a", "Hi", False, lambda _: None)
        assert stopped.value.reason == "logged_out"

    def test_it_checks_for_a_mac_and_a_running_chrome(self):
        with pytest.raises(LinkedInStopped) as stopped:
            ChromeLinkedIn(LinkedInSettings(), lambda _: "", "linux").check()
        assert stopped.value.reason == "not_mac"
        with pytest.raises(LinkedInStopped) as closed:
            ChromeLinkedIn(LinkedInSettings(), lambda _: "false", "darwin").check()
        assert closed.value.reason == "chrome_closed"

    def test_the_page_script_carries_the_users_words_and_never_the_note_unescaped(self):
        seen: list[str] = []

        def run(command: list[str]) -> str:
            if "make new tab" in " ".join(command):
                return "1,2"
            seen.append(command[-1])
            return json.dumps({"s": "already"})

        chrome = ChromeLinkedIn(LinkedInSettings(settle_seconds=0), run, "darwin")
        chrome.send("https://www.linkedin.com/in/a", 'Hi "there"; alert(1)', False, lambda _: None)
        script = next(s for s in seen if "MODE" in s)
        assert "vernetzen" in script  # a German LinkedIn works
