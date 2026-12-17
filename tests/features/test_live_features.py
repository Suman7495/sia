"""The features against the real local model and the real web: ``make verify``.

The offline feature tests prove the wiring; these prove the model and the internet still cooperate,
which is where a feature breaks without any unit test noticing. A small model is not deterministic:
each check looks for a fact in the answer, not for exact words. Every test here is marked ``live``
and is left out of ``make check`` and of CI.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

from features.rig import Mailbox
from sia.mcp import McpServerConfig

pytestmark = pytest.mark.live

DEMO = str(Path(__file__).parents[1] / "mcp_demo_server.py")
EMAIL = (
    "Subject: Invoice 2291\nFrom: Anna Weber\n\n"
    "Hi Suman, the amount due is 4,200 euros, payable by 15 December. Thanks, Anna"
)


@pytest.mark.feature("Weather")
def test_weather_in_a_real_city_gives_a_real_temperature(live_product):
    reply = live_product().ask("what's the weather like in Berlin right now?")
    assert reply.errors == []
    assert re.search(r"-?\d+\s*°", reply.text), reply.text
    assert "Berlin" in reply.text


@pytest.mark.feature("Web research")
def test_a_factual_question_is_answered_from_the_web(live_product):
    reply = live_product().ask("What is the capital city of Australia?")
    assert "Canberra" in reply.text, reply.text


@pytest.mark.feature("Page and document reading")
def test_a_real_page_is_summarized(live_product):
    reply = live_product().ask(
        "summarize this page in one sentence",
        screen={"app": "Safari", "window": "Example Domain", "address": "https://example.com/"},
    )
    assert re.search(r"example|illustrat|documentation|domain", reply.text, re.I), reply.text


@pytest.mark.feature("Screen awareness")
def test_a_question_about_the_selection_uses_the_selection(live_product):
    reply = live_product().ask(
        "what is the target?",
        screen={
            "app": "Safari",
            "window": "Plan",
            "selection": "Revenue target: 4.2 million euros by June.",
        },
    )
    assert "4.2" in reply.text, reply.text


@pytest.mark.feature("Chat and email reading")
def test_a_question_about_the_open_email_is_answered_from_it(live_product):
    reply = live_product().ask(
        "what amount is she asking for?",
        screen={"app": "Microsoft Outlook", "window": "Invoice 2291 - Mail", "visible": EMAIL},
    )
    assert re.search(r"4[,.]?200", reply.text), reply.text


@pytest.mark.feature("Writing in any app")
def test_a_translation_is_really_in_the_other_language(live_product):
    result = live_product().write(
        app="Mail",
        field="Hello Anna, thank you for your help yesterday.",
        instruction="translate to German",
    )
    assert result["changed"] and re.search(r"Hallo|Danke|danke|gestern|Hilfe", result["text"]), (
        result
    )


@pytest.mark.feature("Local and private")
def test_it_remembers_the_name_it_was_told_and_says_it_back(live_product):
    sia = live_product()
    sia.ask("my name is Dana")
    assert "Dana" in sia.ask("what is my name?").text


@pytest.mark.feature("Connected apps")
def test_the_real_model_uses_an_apps_tool_correctly(live_product):
    app = McpServerConfig(name="demo", command=sys.executable, args=(DEMO,))
    reply = live_product(apps=[app]).ask("Use the demo app's add tool to add 17 and 25.")
    assert "demo__add" in reply.tools and "42" in reply.text, (reply.tools, reply.text)


@pytest.mark.feature("Meeting recorder")
def test_a_real_meeting_becomes_notes_with_the_owner_of_each_action(live_product):
    transcript = (
        "Meeting: Launch sync\n"
        "[00:01] Me: Let's decide the launch date. I suggest Friday the 12th.\n"
        "Others: Friday works for me. Ana, can you send the press deck to the agency by Monday?\n"
        "[00:03] Me: Ana will send the press deck by Monday. I will book the venue today.\n"
        "Others: Agreed. One open question: who answers support mails during launch week?\n"
    )
    sia = live_product()
    record = sia.task("meeting", transcript, seconds=240)
    assert record["status"] == "done", record["error"]
    notes = next(Path(f) for f in record["files"] if f.endswith(".md")).read_text()
    assert "## Decisions" in notes and "## Action items" in notes
    assert re.search(r"Friday|12", notes) and "Ana" in notes and "press deck" in notes.lower()


@pytest.mark.feature("Data room creation")
def test_a_real_model_files_an_unlabelled_scan_by_reading_it(live_product, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "Cap table 2025.csv").write_text("holder,shares\nFounder,800000")
    (folder / "scan0042.txt").write_text(
        "ANNUAL ACCOUNTS 2024 of Acme GmbH. Balance sheet as of 31 December 2024. "
        "Total assets 1.2m."
    )
    record = live_product().task(
        "dataroom", f"Make a data room from {folder}", (False,), seconds=240
    )
    assert record["status"] == "done", record["error"]
    gaps = next(Path(f) for f in record["files"] if f.endswith(".md")).read_text()
    assert "[x] Cap table" in gaps and "[x] Annual accounts" in gaps, gaps


@pytest.mark.feature("Email drafting")
def test_real_follow_up_drafts_for_unanswered_investors(live_product, tmp_path):
    box = Mailbox(tmp_path)
    sia = live_product(apps=[box.config])
    record = sia.task(
        "followups",
        "follow up with investors who did not answer me on the seed round",
        (True,),
        300,
    )
    assert record["status"] == "done", record["error"]
    drafts = box.calls("create-draft-email")
    assert drafts, record["summary"]
    recipients = {d["body"]["toRecipients"][0]["emailAddress"]["address"] for d in drafts}
    assert "anna@fund-a.com" not in recipients, "she already answered"
    assert "dad@family.com" not in recipients, "not an investor"


@pytest.mark.feature("Lead generation")
def test_real_leads_name_companies_with_the_page_each_was_found_on(live_product):
    from jobs_helpers import sheet_table

    record = live_product().task(
        "leads",
        "Find 3 German machine builders (Maschinenbau) and their head of automation or CTO",
        seconds=600,
    )
    assert record["status"] == "done", record["error"]
    rows = sheet_table(Path(record["files"][0]))
    assert rows, "the sheet is empty"
    assert all(row["Found on"].startswith("http") for row in rows if row["Company"]), (
        "every company must keep the page it was found on"
    )


@pytest.mark.feature("Market reports")
def test_a_real_market_report_has_sections_and_a_comparison(live_product):
    from jobs_helpers import sheet_rows

    record = live_product().task(
        "market", "Research the market for open-source vector databases", seconds=900
    )
    assert record["status"] == "done", record["error"]
    report = next(Path(f) for f in record["files"] if f.endswith(".md")).read_text()
    assert len(report) > 800, "the report is nearly empty"
    sheet = next(Path(f) for f in record["files"] if f.endswith(".xlsx"))
    assert len(sheet_rows(sheet)) >= 2, "the comparison has no companies"
