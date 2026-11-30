"""Background tasks must not hang, crash or lose work: failures are injected everywhere."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from jobs_helpers import (
    PROMPTS,
    FakeBackend,
    FakeHub,
    FakeReader,
    Rig,
    ScriptedModel,
    sheet_table,
    wait_until,
)
from sia.config import JobSettings
from sia.jobs import Job, JobBlocked, JobContext, JobKinds, JobRecord, JobRunner
from sia.jobs.emails import EmailFinder
from sia.jobs.schema import Schema
from sia.tools.web import SearchHit
from test_jobs import (
    ALPHA_SITE,
    LIST_PAGE,
    MAIL,
    SEARCH_RESULTS,
    TestFollowUps,
    TestMeeting,
    leads_model,
)

QUICK = JobSettings(model_seconds=1, model_tries=2, model_backoff_seconds=0.01)


def context(rig: Rig, stopped: threading.Event | None = None) -> JobContext:
    return JobContext(JobRecord(1, "x", ""), rig.services, stopped or threading.Event())


class TestTheModel:
    def test_a_failed_request_is_tried_again(self, tmp_path):
        calls = []

        class Flaky:
            def invoke(self, messages: list[Any]) -> Any:
                calls.append(1)
                if len(calls) == 1:
                    raise RuntimeError("Cannot send a request, as the client has been closed.")
                return SimpleNamespace(text="fine")

        rig = Rig(tmp_path, ScriptedModel())
        rig.services.model = lambda: Flaky()  # type: ignore[assignment, return-value]
        assert context(rig).ask("s", "p") == "fine" and len(calls) == 2

    def test_a_model_that_always_fails_ends_in_a_clear_message(self, tmp_path):
        rig = Rig(tmp_path, ScriptedModel(("", ConnectionError("refused"))))
        with pytest.raises(Exception, match="refused") as caught:
            context(rig).ask("s", "p")
        assert PROMPTS.model_failed.split("{")[0] in str(caught.value)
        assert len(rig.model.calls) == QUICK.model_tries or len(rig.model.calls) == 2

    def test_a_model_that_hangs_does_not_hang_the_task(self, tmp_path):
        class Hung:
            def invoke(self, messages: list[Any]) -> Any:
                time.sleep(30)

        rig = Rig(tmp_path, ScriptedModel(), settings=JobSettings(model_seconds=1, model_tries=1))
        rig.services.model = lambda: Hung()  # type: ignore[assignment, return-value]
        started = time.monotonic()
        with pytest.raises(Exception, match="did not answer within 1 seconds"):
            context(rig).ask("s", "p")
        assert time.monotonic() - started < 5

    def test_stopping_is_honoured_during_a_model_request(self, tmp_path):
        class Slow:
            def invoke(self, messages: list[Any]) -> Any:
                time.sleep(30)

        rig = Rig(tmp_path, ScriptedModel())
        rig.services.model = lambda: Slow()  # type: ignore[assignment, return-value]
        stopped = threading.Event()
        threading.Timer(0.3, stopped.set).start()
        started = time.monotonic()
        from sia.jobs import JobCancelled

        with pytest.raises(JobCancelled):
            context(rig, stopped).ask("s", "p")
        assert time.monotonic() - started < 3


class TestIsolation:
    def test_one_failing_item_is_skipped_and_counted_not_fatal(self, tmp_path):
        rig = Rig(tmp_path, ScriptedModel())
        ctx = context(rig)

        def boom() -> int:
            raise ValueError("bad page")

        assert ctx.isolated("page 1", boom, default=-1) == -1
        assert ctx.isolated("page 2", lambda: 7) == 7
        assert ctx.skipped == ["page 1: bad page"]
        assert "1 items were skipped" in ctx.skipped_note() and "bad page" in ctx.skipped_note()

    def test_too_many_failures_in_a_row_end_the_task(self, tmp_path):
        rig = Rig(tmp_path, ScriptedModel(), settings=JobSettings(max_failures_in_a_row=3))
        ctx = context(rig)

        def boom() -> None:
            raise ValueError("down")

        for _ in range(2):
            ctx.isolated("x", boom)
        with pytest.raises(JobBlocked, match="Too many steps failed"):
            ctx.isolated("x", boom)

    def test_a_success_resets_the_count(self, tmp_path):
        rig = Rig(tmp_path, ScriptedModel(), settings=JobSettings(max_failures_in_a_row=3))
        ctx = context(rig)

        def boom() -> None:
            raise ValueError("down")

        for _ in range(10):
            ctx.isolated("x", boom)
            ctx.isolated("y", lambda: 1)  # never three in a row

    def test_a_blocking_failure_is_not_swallowed(self, tmp_path):
        ctx = context(Rig(tmp_path, ScriptedModel()))

        def signed_out() -> None:
            raise JobBlocked("sign in")

        with pytest.raises(JobBlocked):
            ctx.isolated("x", signed_out)


class TestTheRunner:
    def slow_kinds(self, started: threading.Event, release: threading.Event):
        class Slow(Job):
            kind = "slow"
            title = "Slow"

            def run(self, ctx: JobContext, request: str) -> Any:
                ctx.step("working", 0.5)
                ctx.partial(Path(request))
                started.set()
                while not release.is_set():
                    ctx.check()
                    time.sleep(0.01)
                from sia.jobs import JobResult

                return JobResult("done")

        return {"slow": Slow}

    def test_a_job_that_crashes_is_a_failed_task_not_a_dead_thread(self, tmp_path):
        class Crash(Job):
            kind = "crash"
            title = "Crash"

            def run(self, ctx: JobContext, request: str) -> Any:
                raise ValueError("kaboom")

        rig = Rig(tmp_path, ScriptedModel())
        runner = JobRunner({"crash": Crash}, rig.services)
        record = runner.start("crash", "x")
        assert wait_until(lambda: not record.open)
        assert record.status == "failed" and "kaboom" in record.error

    def test_a_task_that_was_running_when_the_server_stopped_comes_back_interrupted(self, tmp_path):
        started, release = threading.Event(), threading.Event()
        file = tmp_path / "tasks.json"
        rig = Rig(tmp_path, ScriptedModel())
        runner = JobRunner(self.slow_kinds(started, release), rig.services, file)
        runner.SAVE_EVERY_SECONDS = 0
        partial = tmp_path / "out" / "partial.xlsx"
        record = runner.start("slow", str(partial))
        assert started.wait(3)
        assert wait_until(lambda: file.exists() and '"running"' in file.read_text())
        # the server dies here: a new one reads the file
        again = JobRunner(JobKinds.factories(), rig.services, file)
        (back,) = again.list()
        assert back.id == record.id and back.status == "interrupted"
        assert back.files == [str(partial)] and back.error == PROMPTS.interrupted
        assert back.finished is not None and not back.open
        release.set()

    def test_only_a_set_number_run_at_once_and_the_rest_queue(self, tmp_path):
        started, release = threading.Event(), threading.Event()
        rig = Rig(tmp_path, ScriptedModel(), settings=JobSettings(max_parallel_tasks=1))
        runner = JobRunner(self.slow_kinds(started, release), rig.services)
        first = runner.start("slow", str(tmp_path / "a"))
        assert started.wait(3)
        second = runner.start("slow", str(tmp_path / "b"))
        time.sleep(0.4)
        assert first.status == "running" and second.status == "queued"
        release.set()
        assert wait_until(lambda: first.status == "done" and second.status == "done")

    def test_a_queued_task_can_be_stopped_before_it_starts(self, tmp_path):
        started, release = threading.Event(), threading.Event()
        rig = Rig(tmp_path, ScriptedModel(), settings=JobSettings(max_parallel_tasks=1))
        runner = JobRunner(self.slow_kinds(started, release), rig.services)
        runner.start("slow", str(tmp_path / "a"))
        assert started.wait(3)
        waiting = runner.start("slow", str(tmp_path / "b"))
        assert runner.stop(waiting.id)
        assert wait_until(lambda: waiting.status == "stopped")
        release.set()

    def test_stopping_a_task_that_waits_for_an_answer_ends_it_at_once(self, tmp_path):
        hub = FakeHub({"outlook": MAIL}, {})
        rig, hub = TestFollowUps().rig(tmp_path)
        record = rig.runner.start("followups", "investors I wrote to who did not answer")
        assert wait_until(lambda: bool(rig.approvals.pending()), 10)
        started = time.monotonic()
        assert rig.runner.stop(record.id)
        assert wait_until(lambda: not record.open, 3)
        assert record.status == "stopped" and time.monotonic() - started < 3
        assert hub.made("create-draft-email") == []  # a stop is a no
        assert rig.approvals.pending() == []

    def test_stop_all_stops_everything_and_keeps_what_was_made(self, tmp_path):
        started, release = threading.Event(), threading.Event()
        rig = Rig(tmp_path, ScriptedModel())
        runner = JobRunner(self.slow_kinds(started, release), rig.services)
        record = runner.start("slow", str(tmp_path / "keep.xlsx"))
        assert started.wait(3)
        runner.stop_all()
        assert wait_until(lambda: record.status == "stopped")
        assert record.files == [str(tmp_path / "keep.xlsx")] and "kept" in record.summary
        assert not runner.running()

    def test_an_unreadable_history_file_does_not_stop_the_server(self, tmp_path):
        file = tmp_path / "tasks.json"
        file.write_text("{not json")
        rig = Rig(tmp_path, ScriptedModel())
        assert JobRunner(JobKinds.factories(), rig.services, file).list() == []


class TestLeadsUnderFailure:
    def rig(self, tmp_path: Path, backend: FakeBackend | None = None, reader: Any = None) -> Rig:
        return Rig(
            tmp_path,
            leads_model(),
            backend or FakeBackend(SEARCH_RESULTS),
            reader or FakeReader({"https://list.example/top": LIST_PAGE, **ALPHA_SITE}),
            settings=QUICK,
        )

    def test_a_company_whose_people_search_breaks_stays_in_the_sheet_and_is_counted(self, tmp_path):
        rig = self.rig(tmp_path)
        rig.model.rules.insert(
            0,
            (
                "These are search results",
                lambda text: (_ for _ in ()).throw(ValueError("boom")) if "Alpha" in text else "[]",
            ),
        )
        record = rig.run("leads", "x")
        assert record.status == "done", record.error
        rows = sheet_table(Path(record.files[0]))
        alpha = next(r for r in rows if r["Company"] == "Alpha GmbH")
        assert alpha["Status"] == PROMPTS.status_no_contact and "Beta AG" in [
            r["Company"] for r in rows
        ]
        assert "skipped" in record.summary

    def test_a_company_that_cannot_be_checked_at_all_is_marked_skipped(self, tmp_path, monkeypatch):
        from sia.jobs.emails import EmailFinder

        def explode(self: Any, site: Any, name: str) -> Any:
            raise ValueError("odd name")

        monkeypatch.setattr(EmailFinder, "for_person", explode)
        record = self.rig(tmp_path).run("leads", "x")
        rows = sheet_table(Path(record.files[0]))
        alpha = next(r for r in rows if r["Company"] == "Alpha GmbH")
        assert alpha["Status"] == PROMPTS.status_skipped and "skipped" in record.summary

    def test_an_error_while_looking_for_an_address_leaves_the_person_without_one(self, tmp_path):
        reader = FakeReader(
            {"https://list.example/top": LIST_PAGE, "https://alpha.de/": RuntimeError("tls")}
        )
        rows = sheet_table(Path(self.rig(tmp_path, reader=reader).run("leads", "x").files[0]))
        anna = next(r for r in rows if r["Person"] == "Anna Berg")
        # The site could not be read: no address seen there; at most a guess, and labelled as one.
        assert anna["LinkedIn"] and "found on" not in anna["E-mail source"]
        assert not anna["E-mail"] or "not verified" in anna["E-mail source"]

    def test_a_search_that_raises_is_skipped_not_fatal(self, tmp_path):
        backend = FakeBackend({**SEARCH_RESULTS, "CTO": RuntimeError("rate limited")})
        record = self.rig(tmp_path, backend).run("leads", "x")
        assert record.status == "done"
        assert [r["Person"] for r in sheet_table(Path(record.files[0])) if r["Person"]] == [
            "Anna Berg"
        ]

    def test_a_stop_in_the_middle_keeps_the_sheet_so_far(self, tmp_path):
        rig = self.rig(tmp_path)
        real = rig.services.backend

        class Stopping(FakeBackend):
            def hits(self, query: str) -> list[SearchHit]:
                if "Head of Automation" in query and "Alpha GmbH" in query:  # the contact search
                    rig.runner.stop(1)
                return real.hits(query)  # type: ignore[union-attr]

        rig.services.backend = Stopping(SEARCH_RESULTS)
        record = rig.run("leads", "x")
        assert record.status == "stopped" and len(record.files) == 1
        rows = sheet_table(Path(record.files[0]))
        assert {r["Company"] for r in rows} == {"Alpha GmbH", "Beta AG"}  # found, not yet looked at
        assert all(r["Status"] == PROMPTS.status_pending for r in rows)
        assert "kept" in record.summary

    def test_the_sheet_is_saved_as_it_grows(self, tmp_path):
        rig = self.rig(tmp_path)
        rig.settings  # noqa: B018
        saves: list[int] = []
        original = rig.outputs.table

        def watching(name: str, headers: Any, rows: Any, sheet: str = "Sheet1") -> Path:
            saves.append(len(rows))
            return original(name, headers, rows, sheet)

        rig.outputs.table = watching  # type: ignore[method-assign]
        rig.run("leads", "x")
        assert saves and saves[0] == 2  # after discovery, before any person was looked up


class TestFollowUpsUnderFailure:
    def test_one_draft_that_cannot_be_written_is_skipped(self, tmp_path):
        rig, hub = TestFollowUps().rig(tmp_path)
        calls = []

        def writer(text: str) -> str:
            calls.append(1)
            if len(calls) <= 2:  # both tries of the first draft
                raise ConnectionError("model gone")
            return "Just checking in."

        rig.model.rules[2] = ("Write a short, warm follow-up", writer)
        record = rig.run("followups", "investors who did not answer")
        assert record.status == "done"
        assert len(hub.made("create-draft-email")) == 1 and "skipped" in record.summary

    def test_one_draft_the_app_refuses_does_not_stop_the_others(self, tmp_path):
        rig, hub = TestFollowUps().rig(tmp_path)
        seen = []

        def draft(arguments: dict[str, Any]) -> Any:
            seen.append(arguments)
            if len(seen) == 1:
                raise ValueError("quota")
            return {"id": "d"}

        hub.answers["create-draft-email"] = draft
        record = rig.run("followups", "investors who did not answer")
        assert record.status == "done" and "1 drafts saved" in record.summary
        assert "skipped" in record.summary

    def test_no_draft_written_at_all_is_a_failure_with_the_reason(self, tmp_path):
        rig, _ = TestFollowUps().rig(tmp_path)
        rig.model.rules[2] = ("Write a short, warm follow-up", ConnectionError("model gone"))
        record = rig.run("followups", "investors who did not answer")
        assert record.status == "failed" and "No draft could be written" in record.error

    def test_a_typed_sign_in_error_from_the_apps_layer_is_understood(self, tmp_path):
        rig, hub = TestFollowUps().rig(tmp_path)

        class Expired(Exception):
            needs_sign_in = True

        hub.failures["list-mail-messages"] = Expired("auth")
        record = rig.run("followups", "investors who did not answer")
        assert record.status == "failed" and "Sign in to outlook again" in record.error

    def test_a_report_file_is_written_as_drafts_come_in(self, tmp_path):
        rig, _ = TestFollowUps().rig(tmp_path)
        record = rig.run("followups", "investors who did not answer", (False,))
        text = Path(record.files[0]).read_text()
        assert text.count("## ") == 2 and "bob@fund-b.com" in text


class TestMeetingUnderFailure:
    def test_a_part_that_cannot_be_read_is_skipped_the_notes_are_still_made(self, tmp_path):
        rig = Rig(tmp_path, TestMeeting().model(), settings=QUICK)
        calls = []

        def extract(text: str) -> str:
            calls.append(1)
            if len(calls) <= 2:  # both tries of the first part
                raise ConnectionError("gone")
            return TestMeeting.EXTRACT

        rig.model.rules[0] = ("This is part of a meeting", extract)
        record = rig.run("meeting", TestMeeting.TRANSCRIPT)
        assert record.status == "done" and "skipped" in record.summary
        assert any(f.endswith(".md") for f in record.files)

    def test_a_summary_that_fails_is_replaced_by_a_note_the_rest_is_kept(self, tmp_path):
        rig = Rig(tmp_path, TestMeeting().model(), settings=QUICK)
        rig.model.rules[1] = ("Write a summary", ConnectionError("gone"))
        record = rig.run("meeting", TestMeeting.TRANSCRIPT)
        notes = next(Path(f) for f in record.files if f.endswith(".md")).read_text()
        assert PROMPTS.meeting_no_summary in notes and "- Ship on Friday" in notes

    def test_a_transcript_nothing_can_be_read_from_fails_but_keeps_the_transcript(self, tmp_path):
        rig = Rig(tmp_path, ScriptedModel(("This is part", "no json")), settings=QUICK)
        record = rig.run("meeting", TestMeeting.TRANSCRIPT)
        assert record.status == "failed" and PROMPTS.meeting_nothing_read in record.error
        assert any(f.endswith("transcript.txt") for f in record.files)  # never lost

    def test_a_notes_page_the_app_refuses_does_not_lose_the_notes(self, tmp_path):
        hub = FakeHub(
            {"notion": ["notion-create-pages"]},
            {},
            failures={"notion-create-pages": "validation_error"},
        )
        record = Rig(tmp_path, TestMeeting().model(), hub=hub).run(
            "meeting", TestMeeting.TRANSCRIPT
        )
        assert record.status == "done" and "skipped" in record.summary
        assert any(f.endswith(".md") for f in record.files)


class TestMarketUnderFailure:
    def test_a_competitor_that_cannot_be_researched_is_skipped_and_a_section_may_fail(
        self, tmp_path
    ):
        class Researcher:
            def research(self, question: str) -> str:
                if "Beta" in question:
                    raise RuntimeError("blocked")
                return "evidence"

        model = leads_model()
        model.rules[0] = (PROMPTS.plan_market[:40], '{"market": "robotics", "count": 2}')
        model.rules[1] = ("Write up to", '["robotics vendors"]')
        model.rules += [
            ("From this evidence only", '{"Pricing": "high"}'),
            ("Write one section", ConnectionError("gone")),
        ]
        rig = Rig(
            tmp_path,
            model,
            FakeBackend({"robotics": [SearchHit("Top", "https://list.example/top", "list")]}),
            FakeReader({"https://list.example/top": LIST_PAGE}),
            researcher=Researcher(),
            settings=QUICK,
        )
        record = rig.run("market", "x")
        assert record.status == "done", record.error
        assert [r["Company"] for r in sheet_table(Path(record.files[0]))] == ["Alpha GmbH"]
        report = next(Path(f) for f in record.files if f.endswith(".md")).read_text()
        assert PROMPTS.section_missing in report and "skipped" in record.summary


class TestEmails:
    def finder(self, tmp_path: Path, pages: dict[str, Any], backend: FakeBackend | None = None):
        from sia.jobs.emails import EmailFinder

        rig = Rig(tmp_path, ScriptedModel(), backend, FakeReader(pages))
        return EmailFinder(context(rig))

    def test_obfuscated_addresses_and_other_domains(self):
        from sia.jobs.emails import EmailFinder

        text = (
            "Write to anna.berg [at] alpha [dot] de or x.y(at)alpha.de, "
            "a@other.com, b@sub.alpha.de."
        )
        # the obfuscated 'alpha [dot] de' form is joined; foreign domains are dropped
        assert EmailFinder.addresses(text, "alpha.de") == [
            "anna.berg@alpha.de",
            "x.y@alpha.de",
            "b@sub.alpha.de",
        ]

    def test_generic_and_personal_are_told_apart(self, tmp_path):
        finder = self.finder(tmp_path, {})
        assert finder.is_generic("info@alpha.de") and finder.is_generic("karriere.team@alpha.de")
        assert not finder.is_generic("anna.berg@alpha.de")

    def test_other_pattern_f_last_and_german_umlauts(self, tmp_path):
        from sia.jobs.emails import SiteEmails

        finder = self.finder(tmp_path, {})
        site = SiteEmails("alpha.de", personal=[("t.meier@alpha.de", "https://alpha.de/")])
        assert finder.for_person(site, "Jürgen Müller")[0] == "j.mueller@alpha.de"
        assert finder.for_person(site, "Dr. Anna Berg")[0] == "a.berg@alpha.de"

    def test_two_equally_common_patterns_infer_nothing(self, tmp_path):
        from sia.jobs.emails import SiteEmails

        finder = self.finder(tmp_path, {})
        site = SiteEmails(
            "alpha.de",
            personal=[("t.meier@alpha.de", "u"), ("anna.berg@alpha.de", "u")],
        )
        assert finder.for_person(site, "Max Frei") == ("", "")

    def test_a_single_name_has_no_address(self, tmp_path):
        from sia.jobs.emails import SiteEmails

        finder = self.finder(tmp_path, {})
        site = SiteEmails("alpha.de", personal=[("t.meier@alpha.de", "u")])
        assert finder.for_person(site, "Madonna") == ("", "")

    def test_the_site_is_found_by_search_and_directories_are_skipped(self, tmp_path):
        backend = FakeBackend(
            {
                "official website": [
                    SearchHit("Alpha GmbH - Firmenprofil", "https://www.northdata.de/alpha", ""),
                    SearchHit("Alpha GmbH | Pressen", "https://www.alpha-pressen.de/de", ""),
                ]
            }
        )
        finder = self.finder(tmp_path, {}, backend)
        assert finder.find_domain("Alpha GmbH", "") == "alpha-pressen.de"
        assert finder.find_domain("Zed AG", "") == ""
        assert finder.find_domain("Zed AG", "https://www.zed.com/de") == "zed.com"

    def test_only_the_companys_own_site_is_read(self, tmp_path):
        pages = {
            "https://alpha.de/": "mail info@alpha.de",
            "https://evil.example/": "x@evil.example",
        }
        finder = self.finder(tmp_path, pages)
        site = finder.site_emails("alpha.de")
        assert site.generic == [("info@alpha.de", "https://alpha.de/")]
        assert all("evil" not in url for _, url in site.generic + site.personal)
        assert finder._ctx.services.reader.fetched[0] == "https://alpha.de/"


class RawReader:
    """A reader that can also hand over a page's HTML (as the real PageReader can)."""

    def __init__(self, pages: dict[str, str]) -> None:
        self.pages = pages
        self.fetched: list[str] = []

    def _fetch(self, url: str) -> tuple[bytes, str, str]:
        from sia.tools.web import WebError

        self.fetched.append(url)
        if url not in self.pages:
            raise WebError("The page answered with status 404.")
        return self.pages[url].encode(), "text/html", "utf-8"


class TestEmailsFromHtml:
    def finder(self, tmp_path: Path, pages: dict[str, str]):
        from sia.jobs.emails import EmailFinder

        rig = Rig(tmp_path, ScriptedModel())
        rig.services.reader = RawReader(pages)  # type: ignore[assignment]
        return EmailFinder(context(rig)), rig.services.reader

    def test_the_contact_page_the_home_page_links_to_is_read_and_footers_count(self, tmp_path):
        pages = {
            "https://alpha.de/": (
                '<html><footer><a href="/de/kontakt/">Kontakt</a>'
                '<a href="https://other.com/kontakt">x</a></footer></html>'
            ),
            "https://alpha.de/de/kontakt/": (
                '<a href="mailto:info@alpha.de">info</a> Anna Berg: anna.berg&#64;alpha.de'
            ),
        }
        finder, reader = self.finder(tmp_path, pages)
        site = finder.site_emails("alpha.de")
        assert site.generic == [("info@alpha.de", "https://alpha.de/de/kontakt/")]
        assert site.personal == [("anna.berg@alpha.de", "https://alpha.de/de/kontakt/")]
        assert "https://other.com/kontakt" not in reader.fetched  # another site is never read

    def test_the_www_name_is_tried_when_the_bare_one_does_not_answer(self, tmp_path):
        finder, reader = self.finder(tmp_path, {"https://www.alpha.de/": "mail info@alpha.de"})
        assert finder.site_emails("alpha.de").generic[0][0] == "info@alpha.de"
        assert reader.fetched[:2] == ["https://alpha.de/", "https://www.alpha.de/"]

    def test_cloudflare_protected_addresses_are_decoded(self, tmp_path):
        key = 0x42
        hidden = bytes([key]) + bytes(b ^ key for b in b"anna.berg@alpha.de")
        page = f'<a href="/cdn-cgi/l/email-protection#{hidden.hex()}">[email protected]</a>'
        finder, _ = self.finder(tmp_path, {"https://alpha.de/": page})
        assert finder.site_emails("alpha.de").personal[0][0] == "anna.berg@alpha.de"

    def test_a_site_that_does_not_answer_gives_nothing_and_is_asked_once(self, tmp_path):
        finder, reader = self.finder(tmp_path, {})
        assert finder.site_emails("gone.de").personal == []
        finder.site_emails("gone.de")
        assert reader.fetched == ["https://gone.de/", "https://www.gone.de/"]  # not asked again


class TestSchema:
    SCHEMA: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "body": {
                "type": "object",
                "properties": {
                    "contentType": {"anyOf": [{"const": "html"}, {"enum": ["text"]}]},
                    "list": {"type": "array", "items": {"type": "string"}},
                },
            }
        },
        "required": ["body"],
    }

    def test_nested_properties_and_choices_are_found(self):
        prop = Schema.find(self.SCHEMA, "contentType")
        assert Schema.options(prop) == ["html", "text"]
        assert Schema.choose(prop, "TEXT", "x") == "text"
        assert Schema.choose(None, "text", "text") == "text"
        assert Schema.required(self.SCHEMA) == ["body"]
        assert Schema.takes_strings(Schema.find(self.SCHEMA, "list"))
        assert Schema.find(self.SCHEMA, "missing") is None
        assert Schema.properties("not a schema") == {}


class TestNotionDataRoom:
    PAGES: ClassVar[dict[str, Any]] = {
        "results": [
            {"id": "1", "title": "Cap table 2025", "url": "https://www.notion.so/captable1"},
            {"id": "2", "title": "Pitch deck v4", "url": "https://www.notion.so/pitch2"},
            {"id": "3", "title": "Lunch menu", "url": "https://www.notion.so/lunch3"},
            {"id": "4", "title": "Data Room", "url": "https://www.notion.so/old4"},
        ]
    }

    def hub(self) -> FakeHub:
        return FakeHub(
            {"notion": ["notion-search", "notion-create-pages"]},
            {"notion-search": self.PAGES, "notion-create-pages": {"ok": True}},
            schemas={
                "notion-search": {"query": {}},
                "notion-create-pages": {"pages": {"type": "array"}, "parent": {"type": "object"}},
            },
        )

    def model(self) -> ScriptedModel:
        return ScriptedModel(("Which document of an investor", '{"result": null}'))

    def test_the_data_room_is_made_from_notion_pages_and_written_back_after_a_yes(self, tmp_path):
        hub = self.hub()
        rig = Rig(
            tmp_path, self.model(), hub=hub, settings=JobSettings(model_seconds=5, notion_pages=10)
        )
        record = rig.run("dataroom", "Build a data room from our Notion", answers=(True,))
        assert record.status == "done", record.error
        index = sheet_table(next(Path(f) for f in record.files if f.endswith(".xlsx")))
        titles = {r["File or page"]: r for r in index}
        assert titles["Cap table 2025"]["Document"] == "Cap table"
        assert titles["Cap table 2025"]["Location"] == "https://www.notion.so/captable1"
        assert titles["Pitch deck v4"]["Document"] == "Pitch deck"
        assert "Data Room" not in titles  # not its own earlier page
        (page,) = hub.made("notion-create-pages")
        body = page["pages"][0]
        assert body["properties"]["title"] == "Data Room"
        assert "[Cap table 2025](https://www.notion.so/captable1)" in body["content"]
        assert "- [ ] Shareholder agreement: (missing)" in body["content"]
        assert "## Missing" in body["content"] and "documents found" in body["content"]
        assert "Data Room page is in notion" in record.summary

    def test_it_asks_where_to_build_it_and_builds_it_inside_the_page_chosen(self, tmp_path):
        hub = self.hub()
        hub.answers["notion-search"] = {
            "results": [
                {
                    "id": "1",
                    "title": "Cap table 2025",
                    "url": f"https://www.notion.so/Cap-{'a' * 32}",
                }
            ]
        }
        rig = Rig(
            tmp_path, self.model(), hub=hub, settings=JobSettings(model_seconds=5, notion_pages=10)
        )
        asked = []
        original = rig.approvals.choose

        def spy(job, title, detail, options, cancelled, allow_text=False):
            asked.append((title, options, allow_text))
            return original(job, title, detail, options, cancelled, allow_text)

        rig.approvals.choose = spy  # type: ignore[method-assign]
        record = rig.run("dataroom", "Build a data room from our Notion", answers=(1,))
        assert record.status == "done", record.error
        title, options, allow_text = asked[0]
        assert "Where in notion" in title and allow_text
        assert options[0].startswith("At the top") and "Cap table 2025" in options
        (call,) = hub.made("notion-create-pages")
        assert call["parent"]["page_id"] == "a" * 32
        assert "inside" in record.summary

    def test_a_typed_page_name_is_searched_and_asked_about_again(self, tmp_path):
        hub = self.hub()
        rig = Rig(
            tmp_path, self.model(), hub=hub, settings=JobSettings(model_seconds=5, notion_pages=10)
        )
        record = rig.run(
            "dataroom", "Build a data room from our Notion", answers=("Fundraising", 0)
        )
        assert record.status == "done", record.error
        searched = [a for a in hub.made("notion-search") if a.get("query") == "Fundraising"]
        assert searched
        (call,) = hub.made("notion-create-pages")
        assert "parent" not in call  # the top of the workspace was picked the second time

    def test_nothing_is_created_in_notion_without_a_yes(self, tmp_path):
        hub = self.hub()
        rig = Rig(tmp_path, self.model(), hub=hub)
        record = rig.run("dataroom", "data room from Notion", answers=(False,))
        assert record.status == "done" and hub.made("notion-create-pages") == []
        assert len(hub.made("notion-search")) > 5  # one search per document

    def test_one_search_that_fails_is_skipped(self, tmp_path):
        hub = self.hub()
        calls = []

        def search(arguments: dict[str, Any]) -> Any:
            calls.append(arguments)
            if len(calls) == 2:
                raise ValueError("rate limit")
            return self.PAGES

        hub.answers["notion-search"] = search
        record = Rig(tmp_path, self.model(), hub=hub).run(
            "dataroom", "from Notion", answers=(False,)
        )
        assert record.status == "done" and "skipped" in record.summary

    def test_a_signed_out_notion_fails_before_starting(self, tmp_path):
        hub = FakeHub(
            {"notion": ["notion-search", "notion-create-pages"]}, {}, needs_sign_in=("notion",)
        )
        record = Rig(tmp_path, self.model(), hub=hub).runner.start("dataroom", "from Notion")
        assert record.status == "failed" and "Sign in to notion again" in record.error

    def test_notion_named_but_not_connected_asks_for_it_or_a_folder(self, tmp_path):
        record = Rig(tmp_path, self.model()).runner.start("dataroom", "data room from Notion")
        assert record.status == "failed" and record.error == PROMPTS.need_folder_or_notes

    def test_search_results_are_read_in_several_shapes(self):
        from sia.jobs.notion import Notion

        assert [
            p.title
            for p in Notion.parse(json.dumps([{"title": "A", "url": "https://notion.so/a"}]))
        ] == ["A"]
        assert (
            Notion.parse(json.dumps({"results": [{"id": "ab-cd", "name": "B"}]}))[0].url
            == "https://www.notion.so/abcd"
        )
        text = (
            "Found: [Roadmap](https://www.notion.so/r1) and\n"
            "https://www.notion.so/plain-2 Plain page"
        )
        assert [p.title for p in Notion.parse(text)] == ["Roadmap", "Plain page"]
        assert Notion.parse("nothing here") == []

    def test_a_flat_create_tool_gets_flat_arguments(self, tmp_path):
        hub = self.hub()
        hub.schemas["notion-create-pages"] = {"title": {}, "content": {}}
        Rig(tmp_path, self.model(), hub=hub).run("dataroom", "from Notion", answers=(True,))
        (made,) = hub.made("notion-create-pages")
        assert made["title"] == "Data Room" and "content" in made

    def test_a_local_folder_can_also_be_written_to_notion(self, tmp_path):
        source = tmp_path / "docs"
        source.mkdir()
        (source / "Cap table.csv").write_text("x")
        hub = self.hub()
        record = Rig(tmp_path, self.model(), hub=hub).run(
            "dataroom", f"data room from {source}, also into Notion", answers=(False, True)
        )
        assert record.status == "done"
        (made,) = hub.made("notion-create-pages")
        assert "Cap table.csv" in made["pages"][0]["content"]
        assert (
            len(hub.made("notion-search")) <= 3
        )  # only the pages offered as a place, none for documents


def test_every_kind_is_registered_and_checked_early():
    assert set(JobKinds.factories()) == {
        "leads",
        "connect",
        "market",
        "dataroom",
        "followups",
        "meeting",
        "reply",
        "compose",
    }


class TestHiddenAddresses:
    @staticmethod
    def hide(text: str) -> str:
        """What TYPO3 does: move each character two places forward in its group."""
        return EmailFinder.typo3_decoded(text, offset=2)

    def test_a_typo3_protected_address_is_read(self):
        hidden = self.hide("mailto:anna.berg@alpha.de")
        markup = f"<a href=\"javascript:linkTo_UnCryptMailto('{hidden}');\">write</a>"
        assert EmailFinder.addresses(EmailFinder.uncloaked(markup), "alpha.de") == [
            "anna.berg@alpha.de"
        ]


class TestAppsAddedAfterTheStart:
    """The runner is made when the server starts; apps connected later must still reach tasks."""

    def test_a_task_sees_an_app_given_to_the_runner_later(self, tmp_path):
        rig, hub = TestFollowUps().rig(tmp_path)
        rig.services.hub = None  # the server started with no apps
        assert (
            JobContext.app_with(SimpleNamespace(services=rig.services), "create-draft-email")  # type: ignore[arg-type]
            is None
        )
        rig.runner.use_hub(hub)  # type: ignore[arg-type]
        context = SimpleNamespace(services=rig.services)
        assert JobContext.app_with(context, "create-draft-email") is not None  # type: ignore[arg-type]
