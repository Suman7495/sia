"""Email drafting: replies, follow-ups and new emails are saved as mailbox drafts. Nothing sends.

The mailbox is a real MCP app (``mail_server.py``) reached through the real connection code.
"""

from __future__ import annotations

import json
import sys
import time

import pytest

from features.rig import Mailbox
from jobs_helpers import ScriptedModel
from sia.mcp.presets import McpPresets
from sia.prompts import JobPrompts

pytestmark = pytest.mark.feature("Email drafting")

PROMPTS = JobPrompts()


@pytest.fixture(name="mailbox")
def mailbox_fixture(tmp_path):
    return Mailbox(tmp_path)


def followup_model() -> ScriptedModel:
    return ScriptedModel(
        (PROMPTS.plan_followups[:40], '{"who": "investors", "days": 42}'),
        ("These are messages the user sent", "[0, 1, 2]"),
        ("Write a short, warm follow-up", "Just checking in."),
    )


def addresses(drafts) -> list[str]:
    return sorted(d["body"]["toRecipients"][0]["emailAddress"]["address"] for d in drafts)


def test_follow_ups_go_to_investors_who_did_not_answer_after_a_yes(product, mailbox):
    sia = product(task_model=followup_model(), apps=[mailbox.config])
    record = sia.task("followups", "follow up with investors who did not answer", (True,))
    assert record["status"] == "done", record["error"]
    drafts = mailbox.calls("create-draft-email")
    assert addresses(drafts) == ["bob@fund-b.com", "carl@fund-c.com"], "anna already answered"
    assert all(d["body"]["body"]["content"] == "Just checking in." for d in drafts)


def test_a_no_creates_no_draft(product, mailbox):
    sia = product(task_model=followup_model(), apps=[mailbox.config])
    sia.task("followups", "follow up with investors who did not answer", (False,))
    assert mailbox.calls("create-draft-email") == []


def test_the_user_sees_who_and_what_before_anything_is_saved(product, mailbox):
    sia = product(task_model=followup_model(), apps=[mailbox.config])
    started = sia.client.post(
        "/v1/tasks",
        json={"kind": "followups", "request": "follow up with investors who did not answer"},
        headers=sia.auth,
    )
    assert started.status_code == 202
    import time

    for _ in range(300):
        asked = sia.client.get("/v1/tasks", headers=sia.auth).json()["approvals"]
        if asked:
            break
        time.sleep(0.02)
    assert asked, "the task never asked"
    assert "bob@fund-b.com" in json.dumps(asked[0]) and "Just checking in" in json.dumps(asked[0])
    sia.client.post(f"/v1/approvals/{asked[0]['id']}", json={"allow": False}, headers=sia.auth)


def test_a_reply_is_a_draft_above_the_quote_of_the_open_email(product, mailbox):
    request = json.dumps(
        {
            "instruction": "say yes to Tuesday",
            "subject": "Quote for 40 units",
            "from": "Anna, anna@acme.com",
            "date": "Today at 09:41",
            "body": "Can we meet Tuesday?",
            "earlier": "",
        }
    )
    model = ScriptedModel(("You write the user's reply", "Hi Anna,\n\nTuesday works.\n\nBest"))
    sia = product(task_model=model, apps=[mailbox.config])
    record = sia.task("reply", request)
    assert record["status"] == "done", record["error"]
    (made,) = mailbox.calls("create-reply-draft")
    assert made["messageId"] == "R-q1", "it must find the email by its subject and sender"
    (update,) = mailbox.calls("update-mail-message")
    assert "Tuesday works." in json.dumps(update) and "Anna wrote" in json.dumps(update)


def test_a_new_email_is_a_draft_to_the_person_named(product, mailbox):
    model = ScriptedModel(
        (
            "You write a NEW email",
            json.dumps(
                {"to": "anna@acme.com", "subject": "Demo", "body": "Hi Anna,\n\nFriday.\n\nBest"}
            ),
        )
    )
    sia = product(task_model=model, apps=[mailbox.config])
    record = sia.task("compose", "write a new email to anna@acme.com that the demo moves to Friday")
    assert record["status"] == "done", record["error"]
    (made,) = mailbox.calls("create-draft-email")
    assert "anna@acme.com" in json.dumps(made) and "Demo" in json.dumps(made)
    assert "Open:" in record["summary"]


def test_a_mailbox_added_in_the_apps_page_after_start_is_seen_by_tasks(product, mailbox):
    """Regression: tasks once kept the hub of start-up and said "no mailbox is connected"."""

    sia = product(task_model=followup_model())
    assert sia.task("followups", "follow up with investors", seconds=5)["status"] == "failed"
    added = sia.client.post(
        "/v1/apps",
        json={
            "name": "outlook",
            "command": sys.executable,
            "args": [str(Mailbox.SERVER)],
            "env": {"MAIL_STORE": str(mailbox.store)},
            "allow_actions": True,
            "reads": list(McpPresets.MAIL_READS),
        },
        headers=sia.auth,
    )
    assert added.status_code == 202, added.text
    for _ in range(300):
        apps = sia.client.get("/v1/apps", headers=sia.auth).json()
        if not apps["reloading"] and any(a["connected"] for a in apps["apps"]):
            break
        time.sleep(0.1)
    record = sia.task("followups", "follow up with investors who did not answer", (True,))
    assert record["status"] == "done", record["error"]
    assert mailbox.calls("create-draft-email"), "the draft never reached the mailbox"


def test_with_no_mailbox_a_task_fails_at_once_and_says_what_to_connect(product):
    sia = product(task_model=followup_model())
    record = sia.task("followups", "follow up with investors", seconds=5)
    assert record["status"] == "failed" and "mail" in record["error"].lower()
