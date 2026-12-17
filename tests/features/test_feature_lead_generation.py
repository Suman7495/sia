"""Lead generation: companies and the right people, each fact traceable to a page that was read."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from jobs_helpers import ScriptedModel, sheet_table
from sia.prompts import JobPrompts
from sia.tools.web import SearchHit, WebError

pytestmark = pytest.mark.feature("Lead generation")

PROMPTS = JobPrompts()
REQUEST = "Find German machine builders and their head of automation"
SEARCH = {
    "Maschinenbau": [
        SearchHit("Top Maschinenbau", "https://list.example/top", "list"),
        SearchHit("Video", "https://youtube.com/watch", "video"),
    ],
    "Head of Automation": [
        SearchHit(
            "Anna Berg - Head of Automation - Alpha GmbH | LinkedIn",
            "https://de.linkedin.com/in/anna-berg",
            "Head of Automation at Alpha GmbH",
        ),
    ],
    "CTO": [
        SearchHit(
            "Jonas Weber - CTO - Alpha GmbH | LinkedIn",
            "https://de.linkedin.com/in/jonas-weber",
            "CTO at Alpha GmbH",
        )
    ],
}
PAGES = {
    "https://list.example/top": (
        "<html><body><article><p>Alpha GmbH (alpha.de) in Stuttgart builds presses. "
        "Beta AG in Ulm makes tools.</p></article></body></html>"
    ),
    "https://alpha.de/": "<html><body><p>Alpha GmbH. Contact: info@alpha.de</p></body></html>",
    "https://alpha.de/kontakt": (
        "<html><body><p>Thomas Meier: thomas.meier(at)alpha.de. Mail: x@other.com. "
        "Telefon: +49 (0)711 555 0123.</p></body></html>"
    ),
}


def leads_model() -> ScriptedModel:
    return ScriptedModel(
        (
            PROMPTS.plan_leads[:40],
            '{"who": "Maschinenbau companies", "region": "Germany", '
            '"roles": ["Head of Automation", "CTO"], "count": 5}',
        ),
        ("Write up to", '["Maschinenbau Deutschland"]'),
        (
            "List the companies",
            '[{"name": "Alpha GmbH", "website": "alpha.de", "location": "Stuttgart", "note": "p"},'
            ' {"name": "Beta AG", "website": "", "location": "Ulm", "note": ""},'
            ' {"name": "Invented Corp", "website": "invented.com", "location": "", "note": ""}]',
        ),
        (
            "These are search results",
            lambda text: (
                '[{"result": 0, "name": "Anna Berg", "title": "Head of Automation"},'
                ' {"result": 1, "name": "Jonas Weber", "title": "CTO"}]'
                if "Alpha" in text
                else "[]"
            ),
        ),
    )


@pytest.fixture(name="web")
def web_fixture(internet):
    def search(query: str):
        for key, hits in SEARCH.items():
            if key in query:
                return hits
        raise WebError("nothing")

    internet.search = search
    internet.pages.update(PAGES)
    return internet


def people_in(record) -> dict[str, dict[str, str]]:
    rows = sheet_table(Path(record["files"][0]))
    return {row["Person"]: row for row in rows if row["Person"]}


def test_one_row_per_person_with_role_company_linkedin_and_email(product, web):
    record = product(task_model=leads_model()).task("leads", REQUEST)
    assert record["status"] == "done", record["error"]
    people = people_in(record)
    assert set(people) == {"Anna Berg", "Jonas Weber"}
    anna = people["Anna Berg"]
    assert anna["Company"] == "Alpha GmbH"
    assert anna["LinkedIn"] == "linkedin.com/in/anna-berg"
    assert anna["E-mail"] == "anna.berg@alpha.de"


def test_a_guessed_email_says_it_is_guessed(product, web):
    people = people_in(product(task_model=leads_model()).task("leads", REQUEST))
    source = people["Anna Berg"]["E-mail source"]
    assert "inferred" in source and "not verified" in source


def test_only_companies_found_on_a_page_that_was_read_are_listed(product, web):
    record = product(task_model=leads_model()).task("leads", REQUEST)
    companies = [row["Company"] for row in sheet_table(Path(record["files"][0]))]
    assert "Alpha GmbH" in companies and "Beta AG" in companies
    assert "Invented Corp" not in companies


def test_a_company_with_no_website_and_no_person_is_not_a_lead_and_says_why(product, web):
    rows = sheet_table(Path(product(task_model=leads_model()).task("leads", REQUEST)["files"][0]))
    beta = next(row for row in rows if row["Company"] == "Beta AG")
    assert beta["Status"].startswith("Dropped") and not beta["Person"]


def test_website_linkedin_and_email_are_clickable_in_the_sheet(product, web):
    record = product(task_model=leads_model()).task("leads", REQUEST)
    with zipfile.ZipFile(record["files"][0]) as archive:
        rels = archive.read("xl/worksheets/_rels/sheet1.xml.rels").decode()
    for target in (
        "https://alpha.de",
        "https://www.linkedin.com/in/anna-berg",
        "mailto:anna.berg@alpha.de",
    ):
        assert f'Target="{target}"' in rels


def test_the_sheet_is_a_spreadsheet_that_opens(product, web):
    record = product(task_model=leads_model()).task("leads", REQUEST)
    assert record["files"][0].endswith(".xlsx") and zipfile.is_zipfile(record["files"][0])


def test_running_it_again_gives_new_companies_not_the_same_ones(product, web):
    sia = product(task_model=leads_model())
    assert sia.task("leads", REQUEST)["status"] == "done"
    again = sia.task("leads", REQUEST)
    assert again["status"] == "failed" and "already in an earlier list" in again["error"]


def test_nothing_found_is_said_not_made_up(product, internet):
    internet.search = lambda _query: (_ for _ in ()).throw(WebError("nothing"))
    record = product(task_model=leads_model()).task("leads", REQUEST)
    assert record["status"] == "failed" and record["error"] == PROMPTS.nothing_found
