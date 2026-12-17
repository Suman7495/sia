"""Answering the email the user has open, as a reply draft in the mailbox."""

import json
from typing import Any, ClassVar

from jobs_helpers import FakeHub, Rig, ScriptedModel
from sia.jobs.kinds.reply import HtmlText, MailLocator, OpenMail
from sia.jobs.mail import Message
from sia.mcp.hub import McpOutcomeUnknown


def message(subject: str, name: str, address: str, preview: str = "", ident: str = "") -> Message:
    return Message(
        subject, address, name, "2026-11-20T09:00:00Z", "c", preview, address, False, ident
    )


def found_id(messages: list[Message], mail: "OpenMail") -> str | None:
    found = MailLocator.best(messages, mail)
    return found.id if found else None


def shown(subject: str, sender: str = "", body: str = "") -> OpenMail:
    return OpenMail(subject=subject, sender=sender, body=body)


class TestFindingTheOpenEmail:
    MESSAGES: ClassVar[list[Message]] = [
        message("Re: Quote for 40 units", "Anna Weber", "anna@acme.com", "Could you send", "A1"),
        message("Quote for 40 units", "Bo Lind", "bo@other.com", "Hi there", "B2"),
        message("Weekly digest", "News", "news@x.org", "", "N3"),
    ]

    def test_the_subject_finds_it_and_a_reply_prefix_is_ignored(self):
        assert found_id([self.MESSAGES[2]], shown("Re: Weekly digest")) == "N3"

    def test_the_sender_tells_two_messages_with_one_subject_apart(self):
        open_mail = shown("Quote for 40 units", "Anna Weber, anna@acme.com")
        assert found_id(self.MESSAGES, open_mail) == "A1"
        assert found_id(self.MESSAGES, shown("Quote for 40 units", "bo@other.com")) == "B2"

    def test_an_email_that_is_not_in_the_mailbox_answer_is_no_message(self):
        assert MailLocator.best(self.MESSAGES, shown("Calendar")) is None
        assert MailLocator.best([], shown("anything")) is None
        assert MailLocator.best(self.MESSAGES, shown("")) is None


SUBJECT = "On-site visit of Telekinesis (meeting address: WeWork, Frankfurt)"


class TestAThreadWhereEveryMessageHasTheSameSubject:
    """What Outlook showed: several messages of one thread with one subject."""

    THREAD: ClassVar[list[Message]] = [
        message(
            f"AW: {SUBJECT}",
            "Joerg Degener",
            "joerg@merck.com",
            "Hi all, I really enjoyed my visit to Telekinesis",
            "J1",
        ),
        message(
            f"RE: {SUBJECT}",
            "Prashanth Garapati",
            "prashanth@merck.com",
            "Dear Suman, Arjun and Wendi, Thank you",
            "P2",
        ),
        message(
            f"Automatische Antwort: {SUBJECT}",
            "Joerg Degener",
            "joerg@merck.com",
            "I'm not in the office.",
            "J3",
        ),
        message(
            f"RE: {SUBJECT}",
            "Andrea Hanefeld",
            "andrea@merck.com",
            "Hi Prashanth, I plan to take the S6",
            "A4",
        ),
    ]

    def test_the_sender_decides(self):
        found = MailLocator.best(
            self.THREAD, shown(f"RE: {SUBJECT}", "Prashanth Garapati, prashanth@merck.com")
        )
        assert found is not None and found.id == "P2"

    def test_the_start_of_the_text_decides_between_two_from_one_sender(self):
        twice = [
            message(
                f"RE: {SUBJECT}",
                "Joerg Degener",
                "joerg@merck.com",
                "Hi all, I really enjoyed my visit",
                "J1",
            ),
            message(
                f"RE: {SUBJECT}",
                "Joerg Degener",
                "joerg@merck.com",
                "Quick note: the S6 leaves at nine",
                "J2",
            ),
        ]
        open_mail = shown(
            f"RE: {SUBJECT}", "Joerg Degener", "Quick note: the S6 leaves at nine, see you"
        )
        assert found_id(twice, open_mail) == "J2"

    def test_it_never_guesses_between_messages_it_cannot_tell_apart(self):
        same = [
            message(f"RE: {SUBJECT}", "Joerg Degener", "joerg@merck.com", "One", "J1"),
            message(f"RE: {SUBJECT}", "Joerg Degener", "joerg@merck.com", "Two", "J2"),
        ]
        assert MailLocator.best(same, shown(f"RE: {SUBJECT}", "Joerg Degener")) is None


class TestHtmlText:
    def test_tags_scripts_and_styles_go_and_line_breaks_stay(self):
        html = (
            "<html><head><style>p{}</style></head><body><p>Hi Sam,</p>"
            "<p>See you<br>Tuesday</p><script>x()</script></body></html>"
        )
        assert HtmlText.read(html) == "Hi Sam,\n\nSee you\nTuesday"


def graph(items: list[Message]) -> dict[str, Any]:
    return {
        "value": [
            {
                "id": m.id,
                "subject": m.subject,
                "from": {"emailAddress": {"address": m.address, "name": m.name}},
                "receivedDateTime": m.when,
                "conversationId": "c",
                "bodyPreview": m.preview,
                "isRead": False,
            }
            for m in items
        ]
    }


class TestTheReplyTask:
    TOOLS: ClassVar[list[str]] = [
        "create-reply-all-draft",
        "list-mail-folder-messages",
        "list-mail-messages",
        "get-mail-message",
        "create-reply-draft",
        "update-mail-message",
        "create-draft-email",
    ]
    REQUEST = json.dumps(
        {
            "instruction": "say yes to Tuesday",
            "subject": "Re: Quote for 40 units",
            "from": "Anna Weber, anna@acme.com",
            "date": "Today at 09:41",
            "body": "Can we meet Tuesday?",
            "earlier": "Earlier we agreed on 40 units.",
        }
    )

    def rig(self, tmp_path, draft: Any = None):
        quote = (
            "<html><body><div>On Mon Anna wrote:</div>"
            "<blockquote>Can we meet Tuesday?</blockquote></body></html>"
        )
        made = {
            "id": "D9",
            "webLink": "https://outlook.office365.com/owa/?ItemID=D9",
            "body": {"contentType": "html", "content": quote},
        }
        hub = FakeHub(
            {"outlook": self.TOOLS},
            {
                "list-mail-folder-messages": graph(TestFindingTheOpenEmail.MESSAGES),
                "list-mail-messages": graph(TestFindingTheOpenEmail.MESSAGES),
                "get-mail-message": {
                    "body": {
                        "contentType": "html",
                        "content": (
                            "<p>Can we meet Tuesday?</p><p>Von: Bo Lind</p>"
                            "<p>Earlier we agreed on 40 units.</p>"
                        ),
                    },
                    "toRecipients": [{"emailAddress": {"name": "Suman Pal", "address": "s@x.com"}}],
                    "ccRecipients": [{"emailAddress": {"name": "Carl", "address": "c@x.com"}}],
                },
                "create-reply-draft": made if draft is None else draft,
                "update-mail-message": {"id": "D9"},
            },
        )
        model = ScriptedModel(("You write the user's reply", "Hi Anna,\n\nTuesday works.\n\nBest"))
        return Rig(tmp_path, model, hub=hub), hub

    def test_the_reply_is_saved_above_the_quote_of_the_open_email_with_no_question(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        record = rig.run("reply", self.REQUEST)
        assert record.status == "done", record.error
        (made,) = hub.made("create-reply-draft")
        assert made["messageId"] == "A1"
        (update,) = hub.made("update-mail-message")
        assert update["messageId"] == "D9"
        content = update["body"]["body"]["content"]
        assert content.index("Tuesday works.") < content.index("blockquote")  # above the quote
        assert "<p>Hi Anna,</p>" in content
        assert hub.made("create-draft-email") == [] and hub.made("send-mail") == []
        assert "Done" in record.summary and "Anna Weber" in record.summary
        assert record.summary.endswith("Open: https://outlook.office365.com/owa/?ItemID=D9")
        (asked,) = rig.model.asked("You write the user's reply")
        assert "say yes to Tuesday" in asked and "Can we meet Tuesday?" in asked
        assert "Sent to Suman Pal; cc Carl" in asked
        main, _, background = asked.partition("EARLIER IN THE SAME THREAD")
        assert "Can we meet Tuesday?" in main and "Earlier we agreed" not in main
        assert "Earlier we agreed on 40 units." in background

    def test_reply_all_in_the_instruction_answers_everyone(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        everyone = json.loads(self.REQUEST) | {"instruction": "reply all and say yes"}
        hub.answers["create-reply-all-draft"] = hub.answers["create-reply-draft"]
        record = rig.run("reply", json.dumps(everyone))
        assert record.status == "done", record.error
        assert hub.made("create-reply-draft") == [] and len(hub.made("create-reply-all-draft")) == 1

    def test_a_plain_text_email_gets_a_plain_text_reply_above_its_quote(self, tmp_path):
        text_draft = {
            "id": "D9",
            "body": {
                "contentType": "text",
                "content": "________\nFrom: Anna\nCan we meet Tuesday?",
            },
        }
        rig, hub = self.rig(tmp_path, draft=text_draft)
        record = rig.run("reply", self.REQUEST)
        assert record.status == "done", record.error
        (update,) = hub.made("update-mail-message")
        changed = update["body"]["body"]
        assert changed["contentType"] == "text"
        assert changed["content"].startswith("Hi Anna,\n\nTuesday works.")
        assert changed["content"].endswith("Can we meet Tuesday?")

    def test_a_draft_that_comes_back_without_its_text_is_read_before_it_is_changed(self, tmp_path):
        rig, hub = self.rig(tmp_path, draft={"id": "D9"})
        hub.answers["get-mail-message"] = {"body": {"contentType": "text", "content": "Quoted."}}
        record = rig.run("reply", self.REQUEST)
        assert record.status == "done", record.error
        (update,) = hub.made("update-mail-message")
        assert update["body"]["body"]["content"].endswith("Quoted.")

    def test_a_reply_draft_known_not_to_exist_is_saved_as_a_new_message(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        hub.failures["create-reply-draft"] = "The message cannot be replied to."  # an error result
        record = rig.run("reply", self.REQUEST)
        assert record.status == "done", record.error
        (fallback,) = hub.made("create-draft-email")
        assert fallback["body"]["toRecipients"][0]["emailAddress"]["address"] == "anna@acme.com"
        assert "as a new message" in record.summary

    def test_no_second_draft_is_made_when_the_first_may_exist(self, tmp_path):
        """The answer was lost after the request went out, or came back without an id."""
        for how in ("lost", "no id"):
            rig, hub = self.rig(tmp_path / how, draft={"ok": True} if how == "no id" else None)
            if how == "lost":
                hub.failures["create-reply-draft"] = McpOutcomeUnknown("cut off")
            record = rig.run("reply", self.REQUEST)
            assert record.status == "done", record.error
            assert hub.made("create-draft-email") == [], how
            assert len(hub.made("create-reply-draft")) == 1, how
            assert "not known whether a draft was made" in record.summary, how
            assert "Tuesday works." in record.summary, how  # the text is not lost

    def test_no_second_draft_is_made_when_only_the_text_could_not_be_put_in(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        hub.failures["update-mail-message"] = McpOutcomeUnknown("cut off")
        record = rig.run("reply", self.REQUEST)
        assert record.status == "done", record.error
        assert hub.made("create-draft-email") == [] and len(hub.made("create-reply-draft")) == 1
        assert "text could not be put into it" in record.summary
        assert "Tuesday works." in record.summary

    def test_an_email_that_is_not_on_the_screen_fails_with_what_to_do(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        record = rig.run("reply", json.dumps({"instruction": ""}))
        assert record.status == "failed" and "Click it" in record.error
        assert hub.made("create-reply-draft") == []

    def test_without_a_reply_tool_it_says_so_at_once(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        hub.servers["outlook"].remove("create-reply-draft")
        record = rig.run("reply", self.REQUEST)
        assert record.status == "failed" and "Outlook" in record.error

    def test_it_does_not_wait_behind_long_tasks(self, tmp_path):
        from sia.jobs.kinds.reply import ReplyJob

        assert ReplyJob.interactive is True
