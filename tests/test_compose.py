"""A new email, written from what the user asked and saved as a draft."""

import json
from typing import ClassVar

from jobs_helpers import FakeHub, Rig, ScriptedModel
from sia.jobs.kinds.compose import PersonFinder
from sia.jobs.mail import Message
from test_reply import graph, message


class TestFindingAPerson:
    PEOPLE: ClassVar[list[Message]] = [
        message("Quote", "Anna Weber", "anna@acme.com", "", "1"),
        message("Re: Quote", "Anna Weber", "anna@acme.com", "", "2"),
        message("Hello", "Bo Lind", "bo@other.com", "", "3"),
        message("Hi", "Anna Schmidt", "anna.schmidt@third.de", "", "4"),
    ]

    def test_an_address_in_the_request_is_taken_as_it_is(self):
        assert PersonFinder.address_in("email lee@x.org about the visit.") == "lee@x.org"
        assert PersonFinder.address_in("no address here") == ""

    def test_a_full_name_that_only_one_person_has_is_found(self):
        assert PersonFinder.find("Anna Weber", self.PEOPLE) == "anna@acme.com"
        assert PersonFinder.find("Bo", self.PEOPLE) == "bo@other.com"

    def test_two_people_with_the_same_first_name_are_not_guessed(self):
        assert PersonFinder.find("Anna", self.PEOPLE) == ""

    def test_a_stranger_is_not_found(self):
        assert PersonFinder.find("Carl Zeiss", self.PEOPLE) == ""


class TestTheComposeTask:
    TOOLS: ClassVar[list[str]] = ["list-mail-folder-messages", "create-draft-email"]

    def rig(self, tmp_path, written: dict):
        hub = FakeHub(
            {"outlook": self.TOOLS},
            {
                "list-mail-folder-messages": graph(TestFindingAPerson.PEOPLE),
                "create-draft-email": {"id": "D1", "webLink": "https://outlook.office.com/?D1"},
            },
        )
        model = ScriptedModel(("You write a NEW email", json.dumps(written)))
        return Rig(tmp_path, model, hub=hub), hub

    def test_the_draft_goes_to_the_one_person_with_that_name_and_nothing_is_sent(self, tmp_path):
        rig, hub = self.rig(
            tmp_path,
            {
                "to": "Anna Weber",
                "subject": "Demo on Friday",
                "body": "Hi Anna,\n\nFriday works.\n\nBest",
            },
        )
        record = rig.run("compose", "write a new email to Anna Weber that the demo moves to Friday")
        assert record.status == "done", record.error
        (made,) = hub.made("create-draft-email")
        text = json.dumps(made)
        assert "anna@acme.com" in text and "Demo on Friday" in text
        assert "is saved in Outlook, in Drafts" in record.summary
        assert record.summary.endswith("Open: https://outlook.office.com/?D1")

    def test_an_unclear_person_gives_a_draft_without_recipient_and_says_so(self, tmp_path):
        rig, hub = self.rig(
            tmp_path, {"to": "Anna", "subject": "Hi", "body": "Hi Anna,\n\nHello.\n\nBest"}
        )
        record = rig.run("compose", "email Anna hello")
        assert record.status == "done", record.error
        assert "no recipient yet" in record.summary
        (made,) = hub.made("create-draft-email")
        assert "toRecipients" in json.dumps(made)
        assert "anna" not in json.dumps(made).lower().replace("hi anna", "")

    def test_an_empty_request_fails_with_what_to_do(self, tmp_path):
        rig, _ = self.rig(tmp_path, {})
        record = rig.run("compose", "  ")
        assert record.status == "failed"
        assert "what the email should say" in record.error
