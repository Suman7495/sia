"""The user's own reply goes before a task's next model request; mass mail is not answered."""

import threading
import time
from dataclasses import replace

from jobs_helpers import FAST, FakeHub, Rig, ScriptedModel
from sia.jobs.mail import Mailbox, Message


class TestChatFirst:
    def rig(self, tmp_path, busy):
        settings = replace(FAST, chat_first_seconds=3)
        model = ScriptedModel(("system", "answer"))
        rig = Rig(tmp_path, model, settings=settings)
        rig.services.chat_busy = busy
        return rig

    def context(self, rig):
        from sia.jobs.core import JobContext, JobRecord

        record = JobRecord(id=1, kind="leads", request="x")
        return JobContext(record, rig.services, threading.Event())

    def test_a_task_waits_while_the_chat_is_answering_and_then_goes_on(self, tmp_path):
        until = time.monotonic() + 0.6
        rig = self.rig(tmp_path, lambda: time.monotonic() < until)
        started = time.monotonic()
        assert self.context(rig).ask("system", "hello") == "answer"
        assert 0.5 <= time.monotonic() - started < 2.5

    def test_a_task_the_user_waits_for_does_not_wait(self, tmp_path):
        rig = self.rig(tmp_path, lambda: True)
        from sia.jobs.core import JobContext, JobRecord

        record = JobRecord(id=2, kind="reply", request="x")
        started = time.monotonic()
        JobContext(record, rig.services, threading.Event()).ask("system", "hello")
        assert time.monotonic() - started < 1.0

    def test_no_wait_is_longer_than_the_limit(self, tmp_path):
        rig = self.rig(tmp_path, lambda: True)
        started = time.monotonic()
        self.context(rig).ask("system", "hello")
        assert 2.5 <= time.monotonic() - started < 5


class TestMassMail:
    def test_newsletters_and_offers_are_recognised_by_their_first_words(self, tmp_path):
        hub = FakeHub({"outlook": ["list-mail-folder-messages", "create-draft-email"]}, {})
        rig = Rig(tmp_path, ScriptedModel(), hub=hub)
        from sia.jobs.core import JobContext, JobRecord

        ctx = JobContext(
            JobRecord(id=3, kind="followups", request="x"), rig.services, threading.Event()
        )
        mailbox = Mailbox(ctx)

        def preview(text):
            return Message("s", "a@b.c", "A", "2026-11-20T09:00:00Z", "c", text)

        assert mailbox.bulk(preview("Your Cyber Deal is waiting: 25% discount on your Pro plan"))
        assert mailbox.bulk(preview("Click to unsubscribe from these mails"))
        assert not mailbox.bulk(preview("Hi Suman, can we move our call to Thursday?"))
