"""LinkedIn requests: plain requests to the strong matches of a lead sheet, at a human pace.

The browser is replaced by a recorder in every test here: a feature test never drives the real
Chrome or touches the real site.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from jobs_helpers import ScriptedModel, sheet_table
from sia.config import JobSettings, LinkedInSettings
from sia.jobs.kinds.leads import LeadsJob
from sia.jobs.linkedin import LinkedInStopped, Outcome, SendResult
from sia.jobs.outputs import Link, XlsxWriter
from sia.prompts import JobPrompts

pytestmark = pytest.mark.feature("LinkedIn requests")

PROMPTS = JobPrompts()
PEOPLE = [
    ("Anna Berg", "Head of Automation at Alpha", "Alpha GmbH", "anna-berg", True),
    ("Jonas Weber", "CTO at Alpha", "Alpha GmbH", "jonas-weber", True),
    ("Eva Stein", "CTO at Beta", "Beta AG", "eva-stein", True),
    ("Max Frei", "Engineer", "Gamma", "max-frei", False),  # only a weak match
]
URL = "https://www.linkedin.com/in/{}"


class Sender:
    """Stands in for Chrome: records every request it was asked to send."""

    def __init__(self, answers: dict[str, Any] | None = None) -> None:
        self.answers = answers or {}
        self.sent: list[tuple[str, str, bool]] = []

    def check(self) -> None:
        """Chrome is ready."""

    def send(self, profile: str, note: str, dry_run: bool, wait: Any) -> SendResult:
        self.sent.append((profile, note, dry_run))
        answer = self.answers.get(profile)
        if isinstance(answer, BaseException):
            raise answer
        return answer or SendResult(Outcome.DRY if dry_run else Outcome.SENT)

    def close(self) -> None:
        """Nothing to close."""


def lead_sheet(folder: Path) -> Path:
    columns = list(PROMPTS.leads_columns)
    rows = []
    for name, role, company, slug, strong in PEOPLE:
        row: list[Any] = [""] * len(columns)
        at = LeadsJob.index
        row[at("person")], row[at("role")], row[at("company")] = name, role, company
        row[at("linkedin")] = Link(URL.format(slug), f"linkedin.com/in/{slug}")
        row[at("match")] = PROMPTS.match_strong if strong else PROMPTS.match_check
        rows.append(row)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "Companies - test.xlsx"
    XlsxWriter.write(path, columns, rows)
    return path


@pytest.fixture(name="linkedin")
def linkedin_fixture(monkeypatch):
    sender = Sender()
    monkeypatch.setattr("sia.server.service.ChromeLinkedIn", lambda _settings: sender)
    return sender


def server(product: Any, sender: Sender, *, with_sheet: bool = True, **limits: Any) -> Any:
    settings = JobSettings(
        model_seconds=5,
        model_tries=1,
        model_backoff_seconds=0.01,
        approval_seconds=5,
        linkedin=LinkedInSettings(
            interval_min_seconds=0,
            interval_max_seconds=0,
            **{"start_hour": 0, "end_hour": 24, **limits},
        ),
    )
    sia = product(jobs=settings, task_model=ScriptedModel())
    if with_sheet:
        lead_sheet(sia.outputs)
    return sia


def test_nothing_is_sent_until_the_user_says_yes(product, linkedin):
    sia = server(product, linkedin)
    record = sia.task("connect", "Connect with them about our robotics OS", answers=(False,))
    assert record["status"] == "done" and linkedin.sent == []


def test_after_a_yes_each_strong_match_gets_a_plain_request_and_weak_ones_none(product, linkedin):
    sia = server(product, linkedin)
    record = sia.task("connect", "Connect with them about our robotics OS")
    assert record["status"] == "done", record["error"]
    assert [p for p, _, _ in linkedin.sent] == [
        URL.format(s) for s in ("anna-berg", "jonas-weber", "eva-stein")
    ]
    assert all(note == "" for _, note, _ in linkedin.sent), "no message unless the request asks"
    result = sheet_table(Path(record["files"][-1]))
    assert [row["Result"] for row in result] == [PROMPTS.result_sent] * 3


def test_a_dry_run_only_looks(product, linkedin):
    record = server(product, linkedin).task("connect", "connect, dry run")
    assert all(dry for _, _, dry in linkedin.sent) and record["summary"].startswith("Dry run")


def test_the_daily_cap_is_kept_and_the_next_run_carries_on(product, linkedin):
    sia = server(product, linkedin, daily_cap=2)
    first = sia.task("connect", "connect with them")
    assert "2 connection requests sent" in first["summary"]
    again = sia.task("connect", "connect with them")
    assert "cap of 2" in again["summary"] and len(linkedin.sent) == 2


def test_a_sign_in_wall_or_a_limit_ends_the_task_at_once_and_keeps_what_was_done(
    product, monkeypatch
):
    sender = Sender({URL.format("jonas-weber"): LinkedInStopped("limit")})
    monkeypatch.setattr("sia.server.service.ChromeLinkedIn", lambda _settings: sender)
    record = server(product, sender).task("connect", "connect with them")
    assert record["status"] == "failed" and PROMPTS.connect_limit in record["error"]
    assert len(sender.sent) == 2 and record["files"]


def test_outside_the_sending_hours_nothing_is_sent(product, linkedin):
    from datetime import datetime

    hour = datetime.now().hour
    closed: dict[str, Any] = {"start_hour": (hour + 1) % 24, "end_hour": (hour + 2) % 24 or 24}
    if closed["start_hour"] > closed["end_hour"]:
        pytest.skip("the closed window wraps midnight at this hour")
    record = server(product, linkedin, **closed).task("connect", "connect with them")
    assert linkedin.sent == [] and "outside the sending hours" in record["summary"]


def test_with_no_lead_sheet_it_says_what_to_do(product, linkedin):
    record = server(product, linkedin, with_sheet=False).task("connect", "connect with them")
    assert PROMPTS.connect_no_sheet in record["error"]
