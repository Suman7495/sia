"""Finding a person's address by trying the usual patterns against the company's mail server."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import ClassVar

import pytest

from jobs_helpers import PROMPTS, FakeReader, Rig, ScriptedModel
from sia.jobs.core import JobContext, JobRecord
from sia.jobs.emails import EmailFinder
from sia.jobs.history import PatternBook
from sia.jobs.mailcheck import DomainState, MailDomains, SmtpChecker, Verdict


class FakeMailbox:
    """A mail server: these mailboxes exist; the domain is in this state."""

    def __init__(self, existing=(), state=DomainState.PROBEABLE, unknown=()):
        self.existing, self.state, self.unknown = set(existing), state, set(unknown)
        self.asked: list[str] = []

    def domain_state(self, domain: str) -> DomainState:
        return self.state

    def check(self, address: str) -> Verdict:
        self.asked.append(address)
        if address in self.unknown:
            return Verdict.UNKNOWN
        return Verdict.EXISTS if address in self.existing else Verdict.MISSING


def finder(tmp_path, mailbox=None, book=None) -> EmailFinder:
    rig = Rig(tmp_path, ScriptedModel(), reader=FakeReader({}), mailbox=mailbox, patterns=book)
    ctx = JobContext(JobRecord(1, "x", ""), rig.services, threading.Event())
    return EmailFinder(ctx)


def discover(found: EmailFinder, name: str, domain: str = "alpha.de"):
    return found.discover(None, domain, name, lambda _: None)


class TestPatternsAreTriedAndLearned:
    def test_the_first_pattern_that_exists_is_the_companys_and_is_learned(self, tmp_path):
        mailbox = FakeMailbox(existing={"a.berg@alpha.de"})
        book = PatternBook(tmp_path / "patterns.json")
        found = finder(tmp_path, mailbox, book)
        address, how, check = discover(found, "Anna Berg")
        assert address == "a.berg@alpha.de" and "pattern f.last" in how
        assert check == PROMPTS.email_check_verified
        assert mailbox.asked == ["anna.berg@alpha.de", "a.berg@alpha.de"]  # first.last said no
        assert PatternBook(tmp_path / "patterns.json").pattern_of("alpha.de") == "f.last"

    def test_the_next_person_starts_with_the_learned_pattern(self, tmp_path):
        mailbox = FakeMailbox(existing={"a.berg@alpha.de", "j.weber@alpha.de"})
        found = finder(tmp_path, mailbox, PatternBook(None))
        discover(found, "Anna Berg")
        mailbox.asked.clear()
        address, how, _ = discover(found, "Jonas Weber")
        assert address == "j.weber@alpha.de" and mailbox.asked == ["j.weber@alpha.de"]
        assert "known for this company" in how

    def test_when_every_pattern_is_refused_there_is_no_address(self, tmp_path):
        mailbox = FakeMailbox()
        assert discover(finder(tmp_path, mailbox, PatternBook(None)), "Anna Berg") == ("", "", "")
        assert len(mailbox.asked) == 8  # the limit: no endless asking

    def test_an_umlaut_is_written_the_way_addresses_are(self, tmp_path):
        mailbox = FakeMailbox(existing={"juergen.mueller@alpha.de"})
        address, *_ = discover(finder(tmp_path, mailbox), "Jürgen Müller")
        assert address == "juergen.mueller@alpha.de"

    def test_a_temporary_answer_stops_the_asking_and_says_it_is_not_verified(self, tmp_path):
        mailbox = FakeMailbox(unknown={"anna.berg@alpha.de"})
        address, how, check = discover(finder(tmp_path, mailbox), "Anna Berg")
        assert address == "anna.berg@alpha.de" and "not verified" in how
        assert check == PROMPTS.email_check_blocked and mailbox.asked == ["anna.berg@alpha.de"]


class TestWhenAskingTellsNothing:
    @pytest.mark.parametrize(
        ("state", "label"),
        [
            (DomainState.CATCH_ALL, PROMPTS.email_check_catch_all),
            (DomainState.BLOCKED, PROMPTS.email_check_blocked),
        ],
    )
    def test_a_guess_is_offered_and_labelled(self, tmp_path, state, label):
        mailbox = FakeMailbox(state=state)
        address, how, check = discover(finder(tmp_path, mailbox), "Anna Berg")
        assert address == "anna.berg@alpha.de" and how.startswith("guessed")
        assert check == label and mailbox.asked == []  # nothing was learned from "yes to all"

    def test_a_domain_that_takes_no_mail_gives_nothing(self, tmp_path):
        mailbox = FakeMailbox(state=DomainState.NO_MAIL)
        assert discover(finder(tmp_path, mailbox), "Anna Berg") == ("", "", "")

    def test_a_single_name_gives_nothing_to_build(self, tmp_path):
        assert discover(finder(tmp_path, FakeMailbox()), "Madonna") == ("", "", "")


class FakeSmtp:
    """smtplib.SMTP with a script: what RCPT answers for which address."""

    answers: ClassVar[dict[str, tuple[int, bytes]]] = {}
    unreachable: ClassVar[bool] = False
    log: ClassVar[list[str]] = []

    def __init__(self, **_):
        pass

    def connect(self, host, port):
        if self.unreachable:
            raise OSError("timed out")
        self.log.append(f"connect {host}:{port}")

    def ehlo_or_helo_if_needed(self):
        pass

    def mail(self, sender):
        self.log.append(f"mail from <{sender}>")
        return 250, b"ok"

    def rcpt(self, address):
        self.log.append(f"rcpt {address}")
        local = address.partition("@")[0]
        for key, answer in self.answers.items():
            if key in local:
                return answer
        return 250, b"ok"

    def quit(self):
        self.log.append("quit")

    def close(self):
        pass


class FakeDomains(MailDomains):
    def __init__(self, accepts: bool | None = True):
        super().__init__(resolv_conf=Path("/nonexistent"))
        self._accepts = accepts

    def accepts_mail(self, domain: str):
        return self._accepts

    def hosts(self, domain: str):
        return [f"mx.{domain}"]


def smtp(**more) -> SmtpChecker:
    FakeSmtp.log, FakeSmtp.unreachable = [], False
    FakeSmtp.answers = {"sia-": (550, b"5.1.1 user unknown"), "anna": (250, b"ok")}
    return SmtpChecker(
        FakeDomains(), pause=0, connect=FakeSmtp, sleep=lambda _: None,
        missing=r"user unknown|5\.1\.1", **more,
    )  # fmt: skip


class TestTheSmtpConversation:
    def test_a_mailbox_is_asked_for_and_no_mail_is_ever_sent(self):
        checker = smtp()
        assert checker.domain_state("alpha.de") is DomainState.PROBEABLE
        assert checker.check("anna@alpha.de") is Verdict.EXISTS
        assert not any("data" in line.lower() for line in FakeSmtp.log)
        assert FakeSmtp.log.count("quit") >= 2 and "mail from <>" in FakeSmtp.log

    def test_a_refusal_that_says_the_mailbox_is_missing_is_missing(self):
        FakeSmtp.answers = {
            "sia-": (550, b"5.1.1 user unknown"),
            "bob": (550, b"5.1.1 user unknown"),
        }
        checker = SmtpChecker(FakeDomains(), pause=0, connect=FakeSmtp, sleep=lambda _: None,
                              missing=r"user unknown|5\.1\.1")  # fmt: skip
        assert checker.check("bob@alpha.de") is Verdict.MISSING

    def test_a_policy_refusal_or_a_temporary_answer_is_not_a_no(self):
        FakeSmtp.answers = {"x": (550, b"5.7.1 blocked by policy"), "y": (451, b"try later")}
        checker = SmtpChecker(FakeDomains(), pause=0, connect=FakeSmtp, sleep=lambda _: None,
                              missing=r"user unknown")  # fmt: skip
        assert checker.check("x@alpha.de") is Verdict.UNKNOWN
        assert checker.check("y@alpha.de") is Verdict.UNKNOWN

    def test_a_server_that_accepts_anything_is_a_catch_all(self):
        FakeSmtp.answers = {}
        checker = SmtpChecker(FakeDomains(), pause=0, connect=FakeSmtp, sleep=lambda _: None)
        assert checker.domain_state("alpha.de") is DomainState.CATCH_ALL

    def test_a_closed_port_is_blocked_not_missing(self):
        FakeSmtp.unreachable = True
        checker = SmtpChecker(FakeDomains(), pause=0, connect=FakeSmtp, sleep=lambda _: None)
        assert checker.domain_state("alpha.de") is DomainState.BLOCKED
        assert checker.check("anna@alpha.de") is Verdict.UNKNOWN

    def test_a_domain_without_mail_is_no_mail(self):
        checker = SmtpChecker(FakeDomains(False), pause=0, connect=FakeSmtp, sleep=lambda _: None)
        assert checker.domain_state("alpha.de") is DomainState.NO_MAIL


class TestMxHosts:
    def test_hosts_are_read_in_order_of_preference_with_compressed_names(self):
        def mx(preference: int, name: bytes) -> bytes:
            data = preference.to_bytes(2, "big") + name
            return b"\xc0\x0c\x00\x0f\x00\x01\x00\x00\x00\x3c" + len(data).to_bytes(2, "big") + data

        header = b"ab\x81\x80\x00\x01\x00\x02\x00\x00\x00\x00"
        question = b"\x05alpha\x02de\x00\x00\x0f\x00\x01"
        second = b"\x03mx2\xc0\x0c"  # "mx2" + a pointer to alpha.de
        first = b"\x03mx1\xc0\x0c"
        data = header + question + mx(20, second) + mx(10, first)
        assert MailDomains.mx_hosts(data, b"ab") == ["mx1.alpha.de", "mx2.alpha.de"]
        assert MailDomains.mx_hosts(b"short", b"ab") is None


def test_the_checker_never_asks_dns_for_this_computers_name(monkeypatch):
    import socket

    def refuse(*_args):
        raise AssertionError("getfqdn asks DNS and can stall for a minute")

    monkeypatch.setattr(socket, "getfqdn", refuse)
    assert smtp()._helo
