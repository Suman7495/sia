"""Market reports: a sheet that compares the companies and a report written from what was read."""

from __future__ import annotations

from pathlib import Path

import pytest

from jobs_helpers import ScriptedModel, sheet_rows
from sia.config import JobSettings
from sia.prompts import JobPrompts
from sia.tools.web import SearchHit

pytestmark = pytest.mark.feature("Market reports")

PROMPTS = JobPrompts()
LIST_URL = "https://list.example/top"
LIST_PAGE = (
    "<html><body><article><h1>Robotics software vendors</h1>"
    "<p>Alpha GmbH (alpha.de) in Stuttgart builds robot control software for presses.</p>"
    "<p>Beta AG in Ulm makes tools for warehouse robots and sells them to logistics firms.</p>"
    "</article></body></html>"
)


@pytest.fixture(name="market")
def market_fixture(internet):
    internet.search = lambda query: [SearchHit("Top vendors", LIST_URL, "list")]
    internet.pages[LIST_URL] = LIST_PAGE
    return ScriptedModel(
        (PROMPTS.plan_market[:40], '{"market": "robotics software", "count": 2}'),
        ("Write up to", '["robotics software vendors"]'),
        (
            "List the companies",
            '[{"name": "Alpha GmbH", "website": "alpha.de", "location": "Stuttgart", "note": "x"},'
            ' {"name": "Beta AG", "website": "", "location": "Ulm", "note": ""},'
            ' {"name": "Invented Corp", "website": "invented.com", "location": "", "note": ""}]',
        ),
        ("From this evidence only", '{"What they do": "Software", "Pricing": ""}'),
        ("Write one section", "Section text."),
    )


def test_a_report_and_a_comparison_sheet_are_written(product, market):
    sia = product(task_model=market)
    record = sia.task("market", "Research the robotics software market")
    assert record["status"] == "done", record["error"]
    sheet = next(Path(f) for f in record["files"] if f.endswith(".xlsx"))
    report = next(Path(f) for f in record["files"] if f.endswith(".md"))
    rows = sheet_rows(sheet)
    assert rows[0][0] == "Company"
    text = report.read_text()
    assert text.count("Section text.") == len(JobSettings().market_sections)
    assert PROMPTS.market_caveat in text, "the report must say what it could not check"


def test_only_companies_named_on_a_page_that_was_read_are_listed(product, market):
    sia = product(task_model=market)
    record = sia.task("market", "Research the robotics software market")
    sheet = next(Path(f) for f in record["files"] if f.endswith(".xlsx"))
    names = {row[0] for row in sheet_rows(sheet)[1:]}
    assert {"Alpha GmbH", "Beta AG"} <= names
    assert "Invented Corp" not in names


def test_it_starts_from_the_chat_and_runs_in_the_background(product, market):
    sia = product(task_model=market)
    started = sia.client.post(
        "/v1/tasks",
        json={"kind": "market", "request": "Research the robotics software market"},
        headers=sia.auth,
    )
    assert started.status_code == 202 and started.json()["kind"] == "market"


def test_with_the_web_off_it_says_so_at_once(product, market):
    sia = product(
        task_model=market,
        web=__import__("dataclasses").replace(
            __import__("sia.config", fromlist=["WebSettings"]).WebSettings(), enabled=False
        ),
    )
    record = sia.task("market", "Research the robotics software market", seconds=5)
    assert record["status"] == "failed" and record["error"]
