"""Answering the email the user has open, as a reply draft in the mailbox."""

import json
from typing import Any, ClassVar

from jobs_helpers import FakeHub, Rig, ScriptedModel
from sia.jobs.kinds.reply import HtmlText, MailLocator
from sia.jobs.mail import Message


def message(subject: str, name: str, address: str, preview: str = "", ident: str = "") -> Message:
    return Message(
        subject, address, name, "2026-11-20T09:00:00Z", "c", preview, address, False, ident
    )


class TestFindingTheOpenEmail:
    MESSAGES: ClassVar[list[Message]] = [
        message("Re: Quote for 40 units", "Anna Weber", "anna@acme.com", "Could you send", "A1"),
        message("Quote for 40 units", "Bo Lind", "bo@other.com", "Hi there", "B2"),
        message("Weekly digest", "News", "news@x.org", "", "N3"),
    ]

    def test_the_subject_on_the_screen_finds_it_and_a_reply_prefix_is_ignored(self):
        screen = "Inbox\nQuote for 40 units\nAnna Weber  anna@acme.com\nHello, could you send"
        assert MailLocator.best(self.MESSAGES, screen=screen, window="Inbox").id == "A1"

    def test_no_subject_on_the_screen_means_no_message(self):
        assert MailLocator.best(self.MESSAGES, screen="Calendar\nToday\nNothing here") is None
        assert MailLocator.best([], screen="anything") is None


SUBJECT_TEXT = "On-site visit of Telekinesis (meeting address: WeWork, Frankfurt)"


class TestAThreadWhereEveryMessageHasTheSameSubject:
    """What Outlook showed: 13 messages of one thread, and one of them selected."""

    SUBJECT = SUBJECT_TEXT
    THREAD: ClassVar[list[Message]] = [
        message(
            f"AW: {SUBJECT}",
            "Joerg Degener",
            "joerg@merck.com",
            "Hi all, I really enjoyed my visit to Telekinesis. I found the approach",
            "J1",
        ),
        message(
            f"RE: {SUBJECT}",
            "Prashanth Garapati",
            "prashanth@merck.com",
            "Dear Suman, Arjun and Wendi, Thank you to you",
            "P2",
        ),
        message(
            f"Automatische Antwort: {SUBJECT}",
            "Joerg Degener",
            "joerg@merck.com",
            "I'm not in the office. I have the day off.",
            "J3",
        ),
        message(
            f"RE: {SUBJECT}",
            "Andrea Hanefeld",
            "andrea@merck.com",
            "Hi Prashanth, I plan to take the S6 and will",
            "A4",
        ),
    ]
    ROWS: ClassVar[str] = "\n".join(
        [
            "Joerg Degener, AW: " + SUBJECT_TEXT + ",   09:41,   "
            "Hi all, I really enjoyed my visit to Telekinesis. I found the appro…",
            "Prashanth Garapati, RE: " + SUBJECT_TEXT + ",   27.11.26,   "
            "Dear Suman, Arjun and Wendi, Thank you to you…",
            "Joerg Degener, Automatische Antwort: " + SUBJECT_TEXT + ",   27.11.26,   "
            "I'm not in the office. I have the day off.",
            "Andrea Hanefeld, RE: " + SUBJECT_TEXT + ",   25.11.26,   "
            "Hi Prashanth, I plan to take the S6 and will…",
        ]
    )

    def row(self, number: int) -> str:
        return self.ROWS.splitlines()[number]

    def test_the_selected_row_tells_the_messages_of_the_thread_apart(self):
        for number, expected in enumerate(["J1", "P2", "J3", "A4"]):
            found = MailLocator.best(self.THREAD, row=self.row(number), screen=self.ROWS)
            assert found is not None and found.id == expected

    def test_the_reading_pane_decides_when_there_is_no_list(self):
        pane = (
            f"AW: {SUBJECT}\nTo:\nHi all,\n"
            "I really enjoyed my visit to Telekinesis. I found the approach"
        )
        assert MailLocator.best(self.THREAD, pane=pane, window=SUBJECT).id == "J1"
        other = f"RE: {SUBJECT}\nDear Suman, Arjun and Wendi,\nThank you to you for"
        assert MailLocator.best(self.THREAD, pane=other, window=SUBJECT).id == "P2"

    def test_it_never_guesses_between_messages_it_cannot_tell_apart(self):
        # Only the shared subject is known: two or more messages fit equally well.
        assert MailLocator.best(self.THREAD, window=self.SUBJECT, screen=self.SUBJECT) is None


SUBJECT = TestAThreadWhereEveryMessageHasTheSameSubject.SUBJECT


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
            "window": "Inbox",
            "row": "Anna Weber, Re: Quote for 40 units, 09:41, Could you send",
            "pane": "Quote for 40 units\nCan we meet Tuesday?",
            "visible": "Inbox\nQuote for 40 units\nAnna Weber anna@acme.com",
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

    def test_if_the_mailbox_will_not_attach_it_it_is_saved_as_a_new_message(self, tmp_path):
        rig, hub = self.rig(tmp_path, draft={"ok": True})  # no id came back
        record = rig.run("reply", self.REQUEST)
        assert record.status == "done", record.error
        (fallback,) = hub.made("create-draft-email")
        assert fallback["body"]["toRecipients"][0]["emailAddress"]["address"] == "anna@acme.com"
        assert "as a new message" in record.summary

    def test_an_email_that_is_not_on_the_screen_fails_with_what_to_do(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        request = json.dumps({"instruction": "", "window": "Calendar", "visible": "Today"})
        record = rig.run("reply", request)
        assert record.status == "failed" and "Open it" in record.error
        assert hub.made("create-reply-draft") == []

    def test_without_a_reply_tool_it_says_so_at_once(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        hub.servers["outlook"].remove("create-reply-draft")
        record = rig.run("reply", self.REQUEST)
        assert record.status == "failed" and "Outlook" in record.error

    def test_it_does_not_wait_behind_long_tasks(self, tmp_path):
        from sia.jobs.kinds.reply import ReplyJob

        assert ReplyJob.interactive is True
