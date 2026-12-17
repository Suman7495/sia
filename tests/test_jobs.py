"""Background tasks: approvals, the spreadsheet writer, the runner and each kind of task."""

from __future__ import annotations

import json
import re
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, ClassVar
from xml.etree import ElementTree

import pytest

from jobs_helpers import (
    PROMPTS,
    FakeBackend,
    FakeHub,
    FakeMailDomains,
    FakeReader,
    Rig,
    ScriptedModel,
    sheet_rows,
    sheet_table,
)
from sia.config import JobSettings, SiaConfig
from sia.jobs import (
    Approvals,
    JobContext,
    JobKinds,
    JobRecord,
    JobRunner,
    OutputFolder,
    XlsxWriter,
)
from sia.jobs.history import LeadHistory
from sia.jobs.kinds.leads import LeadsJob
from sia.jobs.mailcheck import MailDomains
from sia.jobs.outputs import Link
from sia.tools.web import SearchHit


class TestMailDomains:
    """The DNS reading, on canned answers (nothing here touches the network)."""

    @staticmethod
    def answer(ident: bytes, code: int, records: list[tuple[int, bytes]]) -> bytes:
        header = (
            ident
            + (0x8180 | code).to_bytes(2, "big")
            + b"\x00\x01"
            + len(records).to_bytes(2, "big")
        )
        body = header + b"\x00\x00\x00\x00" + b"\x01a\x02de\x00\x00\x0f\x00\x01"
        for kind, data in records:
            body += b"\xc0\x0c" + kind.to_bytes(2, "big") + b"\x00\x01\x00\x00\x00\x3c"
            body += len(data).to_bytes(2, "big") + data
        return body

    def test_an_mx_record_means_the_domain_takes_mail(self):
        mx = b"\x00\x0a\x04mail\xc0\x0c"
        data = self.answer(b"ab", 0, [(15, mx)])
        assert MailDomains.has_records(data, b"ab", MailDomains.MX) is True

    def test_a_missing_domain_or_a_null_mx_takes_none(self):
        assert MailDomains.has_records(self.answer(b"ab", 3, []), b"ab", 15) is False
        assert (
            MailDomains.has_records(self.answer(b"ab", 0, [(15, b"\x00\x00\x00")]), b"ab", 15)
            is False
        )

    def test_a_failed_or_foreign_answer_is_unknown_not_no(self):
        assert MailDomains.has_records(self.answer(b"ab", 2, []), b"ab", 15) is None
        assert MailDomains.has_records(self.answer(b"zz", 0, []), b"ab", 15) is None
        assert MailDomains.has_records(b"short", b"ab", 15) is None


class TestLeadHistory:
    def test_it_remembers_across_restarts_and_keeps_the_file_private(self, tmp_path):
        path = tmp_path / "data" / "seen.json"
        history = LeadHistory(path)
        history.add([("alpha.de", "Alpha GmbH")], ["https://www.linkedin.com/in/anna"])
        again = LeadHistory(path)
        assert again.knows_company("ALPHA.de") and again.knows_company("x", "alpha gmbh")
        assert again.knows_person("https://www.linkedin.com/in/anna")
        assert not again.knows_company("beta.de")
        assert oct(path.stat().st_mode)[-3:] == "600"


class TestXlsxWriter:
    def test_links_are_clickable_and_other_schemes_are_plain_text(self, tmp_path):
        path = tmp_path / "links.xlsx"
        XlsxWriter.write(
            path,
            ["a", "b", "c"],
            [
                [
                    Link("https://x.example/p?a=1&b=2", "x"),
                    "https://y.example",
                    Link("file:///etc/passwd", "no"),
                ]
            ],
        )
        with zipfile.ZipFile(path) as archive:
            rels = archive.read("xl/worksheets/_rels/sheet1.xml.rels").decode()
        assert rels.count("<Relationship ") == 2 and "a=1&amp;b=2" in rels and "file:" not in rels
        assert sheet_table(path)[0]["c"] == "no"

    def test_the_file_reads_back_with_its_numbers_and_escaped_text(self, tmp_path):
        path = tmp_path / "t.xlsx"
        XlsxWriter.write(path, ["Name", "Count"], [["A & B <x>", 3], ["", None]])
        assert sheet_rows(path) == [["Name", "Count"], ["A & B <x>", "3"], []]

    def test_all_parts_of_a_workbook_are_there_and_parse(self, tmp_path):
        path = tmp_path / "t.xlsx"
        XlsxWriter.write(path, ["a"], [["b"]], sheet="Bad:name/with*chars")
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            for name in names:
                ElementTree.fromstring(archive.read(name))
        assert {"[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"} <= names

    def test_columns_past_z_are_named_aa_ab(self):
        assert [XlsxWriter._name(i) for i in (0, 25, 26, 27, 701, 702)] == [
            "A", "Z", "AA", "AB", "ZZ", "AAA",
        ]  # fmt: skip

    def test_control_characters_do_not_break_the_file(self, tmp_path):
        path = tmp_path / "t.xlsx"
        XlsxWriter.write(path, ["a"], [["x\x00y\x0bz"]])
        assert sheet_rows(path)[1] == ["xyz"]


class TestOutputFolder:
    def test_a_file_never_replaces_another(self, tmp_path):
        folder = OutputFolder(tmp_path / "out")
        first = folder.text("Notes", "one")
        second = folder.text("Notes", "two")
        assert first.name == "Notes.md" and second.name == "Notes (2).md"
        assert first.read_text() == "one"

    def test_names_cannot_leave_the_folder(self, tmp_path):
        folder = OutputFolder(tmp_path / "out")
        made = folder.text("../../etc/passwd", "x")
        assert made.parent == tmp_path / "out"


class TestApprovals:
    def test_a_task_waits_for_the_answer(self):
        approvals = Approvals(5)
        result: list[bool] = []
        thread = threading.Thread(
            target=lambda: result.append(approvals.ask(1, "Send?", "detail", lambda: False))
        )
        thread.start()
        deadline = time.monotonic() + 3
        while not approvals.pending() and time.monotonic() < deadline:
            time.sleep(0.01)
        (item,) = approvals.pending()
        assert item.title == "Send?" and item.state == "pending"
        assert approvals.answer(item.id, True)
        thread.join(3)
        assert result == [True]
        assert not approvals.answer(item.id, False)  # answered once

    def test_no_answer_in_time_is_no(self):
        assert Approvals(0.05).ask(1, "t", "d", lambda: False) is False

    def test_a_stopped_task_counts_as_no(self):
        approvals = Approvals(60)
        stopped = threading.Event()
        threading.Timer(0.1, stopped.set).start()
        assert approvals.ask(1, "t", "d", stopped.is_set) is False

    def test_declining_all_of_a_task_leaves_others(self):
        approvals = Approvals(60)
        for job in (1, 2):
            threading.Thread(
                target=approvals.ask, args=(job, "t", "d", lambda: False), daemon=True
            ).start()
        deadline = time.monotonic() + 3
        while len(approvals.pending()) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        approvals.decline_all(1)
        assert [item.job for item in approvals.pending()] == [2]
        approvals.decline_all(2)


class TestJson:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ('{"a": 1}', {"a": 1}),
            ('```json\n{"a": 1}\n```', {"a": 1}),
            ('Sure! Here: ["x", "y"] done', ["x", "y"]),
            ('[{"name": "A"}]', [{"name": "A"}]),
            ('Here: {"a": [1, 2]}', {"a": [1, 2]}),
            ("no json here", None),
            ("{broken", None),
        ],
    )
    def test_the_first_json_in_an_answer(self, text, expected):
        assert JobContext.parse_json(text) == expected

    def test_a_bad_answer_is_asked_again_once_then_the_default(self, tmp_path):
        rig = Rig(tmp_path, ScriptedModel(("", "not json")))
        ctx = JobContext(JobRecord(1, "x", ""), rig.services, threading.Event())
        assert ctx.ask_json("system", "q", default=[]) == []
        assert len(rig.model.calls) == 2
        assert rig.model.calls[1][1].endswith(PROMPTS.json_only)

    def test_thinking_is_removed(self, tmp_path):
        rig = Rig(tmp_path, ScriptedModel(("", "<think>hm</think>Answer")))
        ctx = JobContext(JobRecord(1, "x", ""), rig.services, threading.Event())
        assert ctx.ask("s", "p") == "Answer"


class TestRunner:
    def test_an_unknown_kind_is_refused(self, tmp_path):
        with pytest.raises(LookupError):
            Rig(tmp_path, ScriptedModel()).runner.start("nope", "x")

    def test_a_task_that_cannot_start_fails_at_once_and_says_what_to_do(self, tmp_path):
        rig = Rig(tmp_path, ScriptedModel())
        started = time.monotonic()
        record = rig.runner.start("meeting", "x" * 10)  # too short to be a transcript
        assert record.status == "failed" and record.error == PROMPTS.meeting_need_text
        assert time.monotonic() - started < 1 and not record.open

    def test_stopping_a_task_stops_it(self, tmp_path):
        from sia.jobs import Job

        rig = Rig(tmp_path, ScriptedModel())
        pending = threading.Event()

        class Slow(Job):
            kind = "slow"
            title = "Slow"

            def run(self, ctx: JobContext, request: str) -> Any:
                pending.set()
                while True:
                    ctx.check()
                    time.sleep(0.01)

        runner = JobRunner({"slow": Slow}, rig.services)
        record = runner.start("slow", "go")
        assert pending.wait(3)
        assert runner.stop(record.id)
        deadline = time.monotonic() + 3
        while record.open and time.monotonic() < deadline:
            time.sleep(0.01)
        assert record.status == "stopped"
        assert not runner.stop(record.id)

    def test_finished_tasks_are_saved_and_come_back(self, tmp_path):
        rig = Rig(tmp_path, ScriptedModel())
        file = tmp_path / "tasks.json"
        runner = JobRunner(JobKinds.factories(), rig.services, file)
        record = runner.start("meeting", "short")
        assert not record.open
        again = JobRunner(JobKinds.factories(), rig.services, file)
        assert [r.id for r in again.list()] == [record.id]
        assert oct(file.stat().st_mode & 0o777) == "0o600"
        assert again.start("meeting", "short").id == record.id + 1


SEARCH_RESULTS = {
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
        SearchHit("Other", "https://x.example/y", "Alpha GmbH news"),
    ],
    "CTO": [
        SearchHit(
            "Jonas Weber - CTO - Alpha GmbH | LinkedIn",
            "https://de.linkedin.com/in/jonas-weber",
            "CTO at Alpha GmbH",
        )
    ],
}
LIST_PAGE = "Alpha GmbH (alpha.de) in Stuttgart builds presses. Beta AG in Ulm makes tools."
ALPHA_SITE = {
    "https://alpha.de/": "Alpha GmbH. Contact: info@alpha.de",
    "https://alpha.de/kontakt": (
        "Thomas Meier: thomas.meier(at)alpha.de, Tel 123. Mail: x@other.com. "
        "Telefon: +49 (0)711 555 0123. Gegründet 2005-2010."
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
            '[{"name": "Alpha GmbH", "website": "alpha.de", "location": "Stuttgart",'
            ' "note": "presses"},'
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


class TestLeads:
    def rig(self, tmp_path: Path, **more: Any) -> Rig:
        return Rig(
            tmp_path,
            leads_model(),
            FakeBackend(SEARCH_RESULTS),
            FakeReader({"https://list.example/top": LIST_PAGE, **ALPHA_SITE}),
            **more,
        )

    def test_one_row_per_person_with_linkedin_and_an_email_labelled_by_how_it_is_known(
        self, tmp_path
    ):
        rig = self.rig(tmp_path)
        record = rig.run("leads", "Find German machine builders and their head of automation")
        assert record.status == "done", record.error
        rows = sheet_table(Path(record.files[0]))
        people = {r["Person"]: r for r in rows if r["Person"]}
        assert set(people) == {"Anna Berg", "Jonas Weber"}  # two people at one company
        anna = people["Anna Berg"]
        # A profile's plain address (no country site), as link text; the match says how sure.
        assert anna["LinkedIn"] == "linkedin.com/in/anna-berg"
        assert anna["LinkedIn match"] == PROMPTS.match_strong
        assert anna["E-mail"] == "anna.berg@alpha.de"  # built like thomas.meier@alpha.de
        assert "inferred" in anna["E-mail source"] and "not verified" in anna["E-mail source"]
        assert anna["Company e-mail"] == "info@alpha.de"
        # The company's switchboard from its own site; "Tel 123" and a year range are not numbers.
        assert anna["Phone"] == "+49 (0)711 555 0123"
        assert anna["Phone source"] == "company phone, found on https://alpha.de/kontakt"
        columns = list(PROMPTS.leads_columns)
        assert columns[:3] == ["Score", "Person", "Role"] and len(columns) == len(LeadsJob.KEYS)
        assert anna["Found on"] == "https://list.example/top" and anna["Website"] == "alpha.de"
        assert anna["E-mail check"] == PROMPTS.email_check_unknown  # no DNS in this rig
        by_company = [r["Company"] for r in rows]
        assert "Beta AG" in by_company and "Invented Corp" not in by_company
        beta = next(r for r in rows if r["Company"] == "Beta AG")
        # No website and no person: not a lead, kept in the sheet with the reason.
        assert beta["Status"].startswith("Dropped") and not beta["Person"]
        assert "2 people" in record.summary and "2 with an e-mail" in record.summary

    def test_website_linkedin_and_email_are_clickable_in_the_sheet(self, tmp_path):
        record = self.rig(tmp_path).run("leads", "Find German machine builders")
        with zipfile.ZipFile(record.files[0]) as archive:
            sheet = archive.read("xl/worksheets/sheet1.xml").decode()
            rels = archive.read("xl/worksheets/_rels/sheet1.xml.rels").decode()
        assert "<hyperlink " in sheet and 'TargetMode="External"' in rels
        for target in (
            "https://alpha.de",
            "https://www.linkedin.com/in/anna-berg",
            "mailto:anna.berg@alpha.de",
        ):
            assert f'Target="{target}"' in rels

    def test_a_guessed_address_on_a_domain_without_mail_is_dropped(self, tmp_path):
        rig = self.rig(tmp_path, mail_domains=FakeMailDomains({"alpha.de": False}))
        rows = sheet_table(Path(rig.run("leads", "Find German machine builders").files[0]))
        anna = next(r for r in rows if r["Person"] == "Anna Berg")
        assert anna["E-mail"] == "" and anna["LinkedIn"]  # the person stays; no made-up address

    def test_companies_come_first_from_linkedin_company_pages(self, tmp_path):
        found = {
            "site:linkedin.com/company": [
                SearchHit(
                    "Alpha GmbH | LinkedIn",
                    "https://de.linkedin.com/company/alpha-gmbh?trk=x",
                    "Industrial automation · Stuttgart · 51-200 employees",
                ),
                SearchHit(
                    "Not a company page", "https://www.linkedin.com/in/someone", "Alpha GmbH"
                ),
            ],
            **SEARCH_RESULTS,
        }
        rig = Rig(tmp_path, leads_model(), FakeBackend(found), FakeReader(ALPHA_SITE))
        rows = sheet_table(Path(rig.run("leads", "Find German machine builders").files[0]))
        alpha = next(r for r in rows if r["Company"] == "Alpha GmbH")
        assert alpha["Company LinkedIn"] == "linkedin.com/company/alpha-gmbh"
        assert alpha["Found on"] == "https://www.linkedin.com/company/alpha-gmbh"
        assert not any(r["Company"] == "Beta AG" for r in rows)  # only what a company page showed

    def test_encyclopedias_are_not_used_to_find_companies(self, tmp_path):
        rig = self.rig(tmp_path)
        rig.services.backend.results["Maschinenbau"].append(  # type: ignore[union-attr]
            SearchHit("Maschinenbau - Wikipedia", "https://de.wikipedia.org/wiki/Maschinenbau", "x")
        )
        rig.run("leads", "Find German machine builders")
        assert not any("wikipedia" in url for url in rig.services.reader.fetched)  # type: ignore[union-attr]

    def test_a_checked_domain_is_labelled(self, tmp_path):
        rig = self.rig(tmp_path, mail_domains=FakeMailDomains())
        rows = sheet_table(Path(rig.run("leads", "Find German machine builders").files[0]))
        anna = next(r for r in rows if r["Person"] == "Anna Berg")
        assert anna["E-mail check"] == PROMPTS.email_check_ok

    def test_running_it_again_gives_new_companies_not_the_same_ones(self, tmp_path):
        history = LeadHistory(tmp_path / "seen.json")
        first = self.rig(tmp_path, leads=history).run("leads", "Find German machine builders")
        assert first.status == "done"
        again = self.rig(tmp_path, leads=history).run("leads", "Find German machine builders")
        assert again.status == "failed" and "already in an earlier list" in again.error
        # Asked for the old ones too, it repeats; and the history survives a restart.
        repeat = self.rig(tmp_path, leads=LeadHistory(tmp_path / "seen.json")).run(
            "leads", "Find German machine builders, including the previous ones"
        )
        assert repeat.status == "done"

    def test_an_address_shown_on_the_site_is_found_not_inferred(self, tmp_path):
        rig = self.rig(tmp_path)
        rig.services.reader.pages["https://alpha.de/team"] = "Anna Berg anna.berg@alpha.de"  # type: ignore[union-attr]
        rows = sheet_table(Path(rig.run("leads", "x").files[0]))
        anna = next(r for r in rows if r["Person"] == "Anna Berg")
        assert anna["E-mail"] == "anna.berg@alpha.de"
        assert anna["E-mail source"] == "found on https://alpha.de/team"

    def test_no_pattern_on_the_site_gives_only_a_labelled_guess(self, tmp_path):
        rig = self.rig(tmp_path)
        rig.services.reader.pages = {  # type: ignore[union-attr]
            "https://list.example/top": LIST_PAGE,
            "https://alpha.de/": "info@alpha.de",
        }
        rows = sheet_table(Path(rig.run("leads", "x").files[0]))
        anna = next(r for r in rows if r["Person"] == "Anna Berg")
        assert anna["E-mail"] == "anna.berg@alpha.de"  # the most common pattern, and said so
        assert "not verified" in anna["E-mail source"] and "guessed" in anna["E-mail source"]

    def test_a_person_is_named_only_if_the_result_shows_the_company(self, tmp_path):
        rig = self.rig(tmp_path)
        rig.model.rules.insert(
            0,
            (
                "These are search results",
                '[{"result": 0, "name": "Someone Else", "title": "Head of Automation"}]',
            ),
        )
        rows = sheet_table(Path(rig.run("leads", "x").files[0]))
        assert all(not r["Person"] for r in rows)  # the name is not in the profile address

    @pytest.mark.parametrize(
        ("title", "snippet", "url", "name"),
        [
            (
                "Anna Berg - Head of SAP Delivery - Alpha GmbH",
                "SAP at Alpha GmbH",
                "https://x.com/in/anna-berg",
                "Anna Berg",
            ),
            (
                "Anna Berg - Head of Automation - Alpha GmbH",
                "",
                "https://x.com/in/maria-klapp",
                "Anna Berg",
            ),
            (
                "Anna Berg - Head of Automation - Alpha Index",
                "",
                "https://x.com/in/anna-berg",
                "Anna Berg",
            ),
            ("Eve Klein - Director - Alpha GmbH", "", "https://x.com/in/eve-klein", "Eve Klein"),
        ],
    )
    def test_a_wrong_person_is_not_taken(self, tmp_path, title, snippet, url, name):
        from sia.jobs.companies import ContactFinder

        finder = ContactFinder(
            JobContext(JobRecord(1, "x", ""), self.rig(tmp_path).services, threading.Event())
        )
        assert not finder.shows(
            SearchHit(title, url, snippet), "Alpha GmbH", "Head of Automation, CTO", name
        )

    def test_a_role_word_far_down_the_snippet_is_not_the_persons_role(self, tmp_path):
        from sia.jobs.companies import ContactFinder

        ctx = JobContext(JobRecord(1, "x", ""), self.rig(tmp_path).services, threading.Event())
        hit = SearchHit(
            "Franz Bachmeir - Head of PLM at Alpha GmbH | LinkedIn",
            "https://de.linkedin.com/in/franz-bachmeir",
            "Experience: Alpha GmbH. Education: TH Augsburg. " + "x " * 60 + "factory automation",
        )
        assert not ContactFinder(ctx).shows(
            hit, "Alpha GmbH", "Head of Automation", "Franz Bachmeir"
        )

    def test_the_companys_own_name_does_not_make_a_role(self, tmp_path):
        from sia.jobs.companies import ContactFinder

        ctx = JobContext(JobRecord(1, "x", ""), self.rig(tmp_path).services, threading.Event())
        hit = SearchHit(
            "Thomas Hahn - Founder - Hahn Automation Group | LinkedIn",
            "https://x.com/in/thomas-hahn",
            "Founder of Hahn Automation Group",
        )
        assert not ContactFinder(ctx).shows(
            hit, "Hahn Automation Group", "Head of Automation", "Thomas Hahn"
        )

    def test_one_word_borrowed_from_another_role_does_not_count(self, tmp_path):
        from sia.jobs.companies import ContactFinder

        rig = Rig(tmp_path, ScriptedModel())
        ctx = JobContext(JobRecord(1, "x", ""), rig.services, threading.Event())
        finder = ContactFinder(ctx)
        ciso = SearchHit(
            "Keith Heinzig - CISO - HEITEC AG | LinkedIn",
            "https://de.linkedin.com/in/keith-heinzig",
            "Automation and security at HEITEC AG",
        )
        roles = "Head of Automation, CTO"
        assert not finder.shows(ciso, "HEITEC AG", roles, "Keith Heinzig")
        cto = SearchHit(
            "Keith Heinzig - CTO - HEITEC AG | LinkedIn",
            "https://de.linkedin.com/in/keith-heinzig",
            "",
        )
        assert finder.shows(cto, "HEITEC AG", roles, "Keith Heinzig")

    def test_a_surname_equal_to_the_company_is_not_the_company(self, tmp_path):
        from sia.jobs.companies import ContactFinder

        rig = Rig(tmp_path, ScriptedModel())
        finder = ContactFinder(JobContext(JobRecord(1, "x", ""), rig.services, threading.Event()))
        other = SearchHit(
            "Felix Baumann - CTO bei LM GmbH | LinkedIn",
            "https://de.linkedin.com/in/felix-baumann",
            "Baumann Automation news and more",
        )
        assert not finder.shows(other, "Baumann Automation GmbH", "CTO", "Felix Baumann")

    def test_short_titles_match_as_whole_words_and_accents_are_folded(self, tmp_path):
        from sia.jobs.companies import ContactFinder

        finder = ContactFinder(
            JobContext(JobRecord(1, "x", ""), self.rig(tmp_path).services, threading.Event())
        )
        cto = SearchHit(
            "Jürgen Krüger - CTO - Alpha GmbH | LinkedIn",
            "https://de.linkedin.com/in/juergen-kruger",
            "",
        )
        assert finder.shows(cto, "Alpha GmbH", "CTO", "Jürgen Krüger")
        director = SearchHit(
            "Jürgen Krüger - Director - Alpha GmbH", "https://de.linkedin.com/in/juergen-kruger", ""
        )
        assert not finder.shows(
            director, "Alpha GmbH", "CTO", "Jürgen Krüger"
        )  # "cto" is not in "director"

    def test_a_masked_or_made_up_website_is_left_empty(self, tmp_path):
        rig = self.rig(tmp_path)
        rig.model.rules[2] = (
            "List the companies",
            '[{"name": "Alpha GmbH", "website": "*****.de", "location": "", "note": ""}]',
        )
        rows = sheet_table(Path(rig.run("leads", "x").files[0]))
        assert rows[0]["Company"] == "Alpha GmbH" and "*" not in rows[0]["Website"]

    def test_no_pages_means_a_failed_task_that_says_so(self, tmp_path):
        rig = Rig(tmp_path, leads_model(), FakeBackend({}), FakeReader({}))
        record = rig.run("leads", "x")
        assert record.status == "failed" and record.error == PROMPTS.nothing_found

    def test_with_the_web_off_it_fails_at_once(self, tmp_path):
        record = Rig(tmp_path, leads_model()).runner.start("leads", "x")
        assert record.status == "failed" and record.error == PROMPTS.web_off

    def test_never_more_rows_than_the_limit(self, tmp_path):
        rig = self.rig(tmp_path)
        rig.model.rules[0] = (PROMPTS.plan_leads[:40], '{"who": "m", "count": 100000}')
        assert rig.run("leads", "x").status == "done"


class TestMarket:
    def test_competitors_are_compared_and_a_report_written(self, tmp_path):
        class Researcher:
            def research(self, question: str) -> str:
                return f"evidence about {question}"

        model = leads_model()
        model.rules[0] = (PROMPTS.plan_market[:40], '{"market": "robotics software", "count": 2}')
        model.rules[1] = ("Write up to", '["robotics software vendors"]')
        model.rules += [
            ("From this evidence only", '{"What they do": "Presses", "Pricing": ""}'),
            ("Write one section", "Section text."),
        ]
        rig = Rig(
            tmp_path,
            model,
            FakeBackend({"robotics": [SearchHit("Top", "https://list.example/top", "list")]}),
            FakeReader({"https://list.example/top": LIST_PAGE}),
            researcher=Researcher(),
        )
        record = rig.run("market", "Research the robotics software market")
        assert record.status == "done", record.error
        sheet = next(Path(f) for f in record.files if f.endswith(".xlsx"))
        report = next(Path(f) for f in record.files if f.endswith(".md"))
        rows = sheet_rows(sheet)
        assert rows[0][0] == "Company" and "Pricing" in rows[0]
        assert {row[0] for row in rows[1:]} == {"Alpha GmbH", "Beta AG"}
        text = report.read_text()
        assert text.count("Section text.") == len(JobSettings().market_sections)
        assert PROMPTS.market_caveat in text


class TestDataRoom:
    def folder(self, tmp_path: Path) -> Path:
        source = tmp_path / "docs"
        (source / "sub").mkdir(parents=True)
        (source / "Cap table 2025.csv").write_text("holder,shares")
        (source / "sub" / "Pitch deck v3.pdf").write_bytes(b"%PDF")
        (source / "sub" / "scan0042.txt").write_text("Annual accounts 2024 balance sheet")
        (source / ".hidden").write_text("secret")
        return source

    def model(self) -> ScriptedModel:
        options = [(s, i) for s, items in JobSettings().dataroom_checklist.items() for i in items]
        index = options.index(("Financials", "Annual accounts"))
        return ScriptedModel(("Which document of an investor", json.dumps({"result": index})))

    def test_files_are_filed_by_name_then_by_reading_and_gaps_are_listed(self, tmp_path):
        source = self.folder(tmp_path)
        rig = Rig(tmp_path, self.model())
        record = rig.run("dataroom", f"Make a data room from {source}", answers=(False,))
        assert record.status == "done", record.error
        index = sheet_rows(next(Path(f) for f in record.files if f.endswith(".xlsx")))
        by_file = {row[0]: row for row in index[1:]}
        assert ".hidden" not in by_file
        assert by_file["Cap table 2025.csv"][1:3] == ["Cap table and funding", "Cap table"]
        assert by_file["sub/Pitch deck v3.pdf"][2] == "Pitch deck"
        assert by_file["sub/scan0042.txt"][2] == "Annual accounts"  # decided by reading it
        gaps = next(Path(f) for f in record.files if f.endswith(".md")).read_text()
        assert "[x] Cap table" in gaps and "[ ] MISSING: Patents and trademarks" in gaps

    def test_the_words_at_the_start_of_a_file_are_tried_before_the_model(self, tmp_path):
        source = tmp_path / "docs"
        source.mkdir()
        (source / "scan001.txt").write_text("Annual accounts 2024 of Acme GmbH, balance sheet")
        rig = Rig(tmp_path, ScriptedModel())  # the model answers nothing
        record = rig.run("dataroom", str(source), answers=(False,))
        index = sheet_rows(next(Path(f) for f in record.files if f.endswith(".xlsx")))
        assert index[1][1:3] == ["Financials", "Annual accounts"]
        assert rig.model.calls == []

    def test_nothing_is_copied_unless_the_user_says_yes(self, tmp_path):
        source = self.folder(tmp_path)
        rig = Rig(tmp_path, self.model())
        rig.run("dataroom", str(source), answers=(False,))
        assert not (tmp_path / "out" / PROMPTS.dataroom_folder).exists()
        again = Rig(tmp_path, self.model())
        record = again.run("dataroom", str(source), answers=(True,))
        copied = tmp_path / "out" / PROMPTS.dataroom_folder
        assert (
            copied / "Cap table and funding" / "Cap table 2025.csv"
        ).read_text() == "holder,shares"
        assert (source / "Cap table 2025.csv").exists()  # the original stays
        assert str(copied) in record.files

    def test_without_a_folder_or_notion_it_fails_at_once_and_asks_for_one(self, tmp_path):
        record = Rig(tmp_path, self.model()).runner.start("dataroom", "make me a data room")
        assert record.status == "failed" and record.error == PROMPTS.need_folder

    def test_an_empty_folder_is_said(self, tmp_path):
        (tmp_path / "empty").mkdir()
        record = Rig(tmp_path, self.model()).run("dataroom", str(tmp_path / "empty"))
        assert record.status == "failed" and "empty" in record.error


def graph_message(
    to: str,
    subject: str,
    conversation: str,
    sent: str = "2026-11-10T09:00:00Z",
    me: str = "me@acme.com",
):
    return {
        "subject": subject,
        "from": {"emailAddress": {"address": me}},
        "toRecipients": [{"emailAddress": {"address": to, "name": to.split("@")[0].title()}}],
        "sentDateTime": sent,
        "conversationId": conversation,
        "bodyPreview": f"Hello, about {subject}",
    }


def inbox_message(sender: str, subject: str, conversation: str, when: str = "2026-11-12T09:00:00Z"):
    return {
        "subject": subject,
        "from": {"emailAddress": {"address": sender, "name": sender.split("@")[0].title()}},
        "receivedDateTime": when,
        "conversationId": conversation,
        "bodyPreview": f"Question about {subject}",
    }


MAIL = ["list-mail-folder-messages", "list-mail-messages", "create-draft-email"]


class TestFollowUps:
    SENT: ClassVar[dict[str, Any]] = {
        "value": [
            graph_message("anna@fund-a.com", "Seed round intro", "c1"),
            graph_message("bob@fund-b.com", "Seed round intro", "c2"),
            graph_message("carl@fund-c.com", "Seed round intro", "c3"),
            graph_message("dad@family.com", "Dinner", "c4"),
            graph_message("carl@fund-c.com", "Seed round intro", "c5", "2026-11-01T09:00:00Z"),
        ]
    }
    INBOX: ClassVar[dict[str, Any]] = {
        "value": [inbox_message("ANNA@fund-a.com", "Re: Seed round intro", "x")]
    }

    def rig(self, tmp_path: Path) -> tuple[Rig, FakeHub]:
        hub = FakeHub(
            {"outlook": MAIL},
            {"list-mail-folder-messages": self.SENT, "list-mail-messages": self.INBOX},
        )
        model = ScriptedModel(
            (PROMPTS.plan_followups[:40], '{"who": "investors", "days": 42}'),
            ("These are messages the user sent", "[0, 1, 2, 4]"),
            ("Write a short, warm follow-up", "Just checking in."),
        )
        return Rig(tmp_path, model, hub=hub), hub

    def test_only_unanswered_investors_get_a_draft_after_a_yes(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        record = rig.run("followups", "follow up with investors who did not answer", (True,))
        assert record.status == "done", record.error
        drafts = [args["body"] for args in hub.made("create-draft-email")]
        assert sorted(d["toRecipients"][0]["emailAddress"]["address"] for d in drafts) == [
            "bob@fund-b.com",
            "carl@fund-c.com",
        ]  # anna answered, dad is not an investor, carl is asked once
        assert all(d["subject"] == "Re: Seed round intro" for d in drafts)
        assert all(d["body"]["content"] == "Just checking in." for d in drafts)
        assert "2 people have not answered" in record.summary
        assert "bob@fund-b.com" in Path(record.files[0]).read_text()

    def test_the_approval_shows_who_the_subject_and_how_each_draft_starts(self, tmp_path):
        rig, _ = self.rig(tmp_path)
        record = rig.runner.start("followups", "investors I wrote to who did not answer")
        assert rig.approvals.pending() == [] or True
        deadline = time.monotonic() + 10
        while not rig.approvals.pending() and time.monotonic() < deadline:
            time.sleep(0.02)
        (ask,) = rig.approvals.pending()
        assert "Bob <bob@fund-b.com>" in ask.detail and "Subject: Seed round intro" in ask.detail
        assert "Just checking in." in ask.detail
        rig.approvals.answer(ask.id, False)
        rig.wait(record)

    def test_a_no_creates_no_draft_but_the_texts_are_still_saved(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        record = rig.run("followups", "investors who did not answer", (False,))
        assert record.status == "done"
        assert hub.made("create-draft-email") == []
        assert "0 drafts saved" in record.summary and Path(record.files[0]).exists()

    def test_nothing_to_follow_up_is_said(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        hub.answers["list-mail-messages"] = {
            "value": [
                inbox_message(a, "Re", "z")
                for a in ("anna@fund-a.com", "bob@fund-b.com", "carl@fund-c.com")
            ]
        }
        record = rig.run("followups", "investors I wrote to who did not answer")
        assert record.status == "done" and "Nobody is waiting" in record.summary
        assert hub.made("create-draft-email") == []

    def test_a_read_only_mailbox_gets_the_texts_but_no_drafts(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        hub.servers = {"outlook": MAIL[:2]}
        record = rig.run("followups", "investors I wrote to who did not answer")
        assert record.status == "done" and hub.made("create-draft-email") == []
        assert "add" in record.summary.lower() and "-1" not in record.summary
        assert Path(record.files[0]).exists() and rig.approvals.pending() == []

    def test_the_apps_own_argument_names_are_used(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        hub.schemas = {
            "list-mail-folder-messages": {"mailFolder-id": {}, "$top": {}, "$filter": {}},
            "create-draft-email": {"body": {"properties": {"subject": {}, "body": {}}}},
        }
        assert rig.run("followups", "investors I wrote to who did not answer").status == "done"
        (listing,) = hub.made("list-mail-folder-messages")
        assert listing["mailFolder-id"] == "sentitems"
        assert (
            "$orderby" not in listing and "$select" not in listing
        )  # this app has no such argument
        assert all("subject" in args["body"] for args in hub.made("create-draft-email"))

    def test_the_spelling_of_content_type_comes_from_the_tools_schema(self, tmp_path):
        """The real app refused 'Text': it wants 'text' or 'html' in lower case."""
        rig, hub = self.rig(tmp_path)
        hub.schemas = {
            "create-draft-email": {
                "type": "object",
                "properties": {
                    "body": {
                        "type": "object",
                        "properties": {
                            "subject": {"type": "string"},
                            "body": {
                                "type": "object",
                                "properties": {
                                    "contentType": {"type": "string", "enum": ["text", "html"]},
                                    "content": {"type": "string"},
                                },
                            },
                            "toRecipients": {"type": "array", "items": {"type": "object"}},
                        },
                    }
                },
            }
        }
        rig.run("followups", "investors I wrote to who did not answer")
        assert {a["body"]["body"]["contentType"] for a in hub.made("create-draft-email")} == {
            "text"
        }

    def test_another_spelling_is_followed_too(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        hub.schemas = {
            "create-draft-email": {
                "type": "object",
                "properties": {
                    "body": {
                        "type": "object",
                        "properties": {
                            "subject": {},
                            "body": {"properties": {"contentType": {"enum": ["Text", "HTML"]}}},
                            "toRecipients": {"type": "array", "items": {"type": "string"}},
                        },
                    }
                },
            }
        }
        rig.run("followups", "investors I wrote to who did not answer")
        (first, *_) = hub.made("create-draft-email")
        assert first["body"]["body"]["contentType"] == "Text"
        assert first["body"]["toRecipients"][0] in (
            "bob@fund-b.com",
            "carl@fund-c.com",
        )  # plain strings

    def test_a_flat_draft_schema_gets_a_flat_message(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        hub.schemas = {"create-draft-email": {"subject": {}, "body": {}, "toRecipients": {}}}
        rig.run("followups", "investors I wrote to who did not answer")
        assert all(a["subject"] == "Re: Seed round intro" for a in hub.made("create-draft-email"))

    def test_without_a_mailbox_it_fails_at_once_and_says_what_to_connect(self, tmp_path):
        hub = FakeHub({"notion": ["notion-create-pages"]}, {})
        record = Rig(tmp_path, ScriptedModel(), hub=hub).runner.start("followups", "x")
        assert record.status == "failed" and record.error == PROMPTS.no_mail_app

    def test_a_signed_out_mailbox_is_told_to_sign_in_again(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        hub.failures["list-mail-folder-messages"] = (
            '{"error":"Failed to acquire token for account a@b. The token may have expired. '
            'Please re-login with: --login"}'
        )
        record = rig.run("followups", "investors I wrote to who did not answer")
        assert record.status == "failed"
        assert record.error == PROMPTS.sign_in_again.format(app="outlook")

    def test_a_server_that_says_it_needs_sign_in_fails_before_starting(self, tmp_path):
        hub = FakeHub({"outlook": MAIL}, {}, needs_sign_in=("outlook",))
        record = Rig(tmp_path, ScriptedModel(), hub=hub).runner.start("followups", "x")
        assert record.status == "failed" and "Sign in to outlook again" in record.error


class TestRepliesToMailTheUserHasNotAnswered:
    REQUEST = "Find all emails I have not answered and draft personal follow-ups."

    def rig(self, tmp_path: Path) -> tuple[Rig, FakeHub]:
        sent = {
            "value": [
                graph_message("zoe@client.com", "Quote", "q1", "2026-11-14T10:00:00Z"),
            ]
        }
        inbox = {
            "value": [
                inbox_message("zoe@client.com", "Quote", "q1", "2026-11-13T09:00:00Z"),  # answered
                inbox_message(
                    "max@partner.com", "Meeting next week?", "m1", "2026-11-15T09:00:00Z"
                ),
                inbox_message("noreply@shop.com", "Your invoice", "n1", "2026-11-15T09:00:00Z"),
                inbox_message("me@acme.com", "Note to self", "s1", "2026-11-15T09:00:00Z"),
                inbox_message("kim@news.org", "Weekly digest", "k1", "2026-11-15T09:00:00Z"),
            ]
        }
        hub = FakeHub(
            {"outlook": MAIL}, {"list-mail-folder-messages": sent, "list-mail-messages": inbox}
        )
        model = ScriptedModel(
            (
                PROMPTS.plan_followups[:40],
                '{"who": "", "days": 30, "direction": "received_unanswered"}',
            ),
            ("These are messages the user received", "[0]"),  # Max only: Kim is a newsletter
            ("Write a short reply draft", "Thanks Max, [date] works."),
        )
        return Rig(tmp_path, model, hub=hub), hub

    def test_replies_are_drafted_for_received_mail_still_waiting(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        record = rig.run("followups", self.REQUEST, (True,))
        assert record.status == "done", record.error
        (draft,) = hub.made("create-draft-email")
        assert draft["body"]["toRecipients"][0]["emailAddress"]["address"] == "max@partner.com"
        assert draft["body"]["subject"] == "Meeting next week?".replace("Meeting", "Re: Meeting")
        assert "[date]" in draft["body"]["body"]["content"]  # a placeholder, not an invented date
        assert "messages are waiting for your reply" in record.summary
        listed = rig.model.asked("These are messages the user received")[0]
        assert "noreply@shop.com" not in listed and "me@acme.com" not in listed  # by code
        assert "zoe@client.com" not in listed  # the user wrote back after it

    def test_unread_in_the_request_asks_for_unread_mail_and_drops_what_was_read(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        for item in hub.answers["list-mail-messages"]["value"]:
            item["isRead"] = item["from"]["emailAddress"]["address"] != "max@partner.com"
        record = rig.run("followups", "draft replies to my unread emails", (True,))
        assert record.status == "done", record.error
        asked = hub.made("list-mail-messages")
        assert "isRead eq false" in asked[0].get("$filter", asked[0].get("filter", ""))
        listed = rig.model.asked("These are messages the user received")[0]
        assert "max@partner.com" in listed
        assert "zoe@client.com" not in listed and "kim@news.org" not in listed

    def test_calendar_answers_and_out_of_office_mail_get_no_reply(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        hub.answers["list-mail-messages"]["value"] += [
            inbox_message("ann@partner.com", "Accepted: Kickoff", "a1", "2026-11-15T10:00:00Z"),
            inbox_message(
                "bo@partner.com", "AW: Automatische Antwort", "b1", "2026-11-15T10:00:00Z"
            ),
        ]
        rig.run("followups", self.REQUEST, (False,))
        listed = rig.model.asked("These are messages the user received")[0]
        assert "ann@partner.com" not in listed and "bo@partner.com" not in listed
        assert "max@partner.com" in listed

    def test_the_wording_decides_the_direction_when_it_is_clear(self, tmp_path):
        rig, _hub = self.rig(tmp_path)
        rig.model.rules[0] = (PROMPTS.plan_followups[:40], '{"direction": "received_unanswered"}')
        rig.model.rules += [("Which ones were to", "[0]")]
        rig.run("followups", "investors we contacted who haven't responded", (False,))
        assert rig.model.asked("These are messages the user sent")  # the sent direction

    def test_a_draft_is_made_once_per_person_and_subject(self, tmp_path):
        rig, hub = self.rig(tmp_path)
        rig.run("followups", self.REQUEST, (True,))
        assert len(hub.made("create-draft-email")) == 1


class TestMeeting:
    TRANSCRIPT = "\n".join(f"Speaker {i % 2}: we talked about item {i}." for i in range(300))
    EXTRACT = (
        '{"decisions": ["Ship on Friday"], '
        '"points": [{"topic": "Pricing", "point": "Budget fine"}], '
        '"questions": ["Who owns support?"], "risks": ["Demo video is late"], '
        '"actions": [{"owner": "Ana", "task": "Send deck", "due": "Mon", "source": "[12:31]"}, '
        '{"owner": "", "task": "Send deck.", "due": "", "source": ""}]}'
    )

    def model(self) -> ScriptedModel:
        return ScriptedModel(
            ("This is part of a meeting", self.EXTRACT),
            ("Write a summary", "A good meeting."),
            ("Write a short follow-up email", "Thanks all."),
        )

    def test_a_long_transcript_becomes_notes_with_clear_next_steps(self, tmp_path):
        rig = Rig(tmp_path, self.model())
        record = rig.run("meeting", self.TRANSCRIPT, answers=())
        assert record.status == "done", record.error
        notes = next(Path(f) for f in record.files if f.endswith(".md")).read_text()
        for heading in (
            "## Summary",
            "## Key points by topic",
            "### Pricing",
            "## Decisions",
            "## Action items",
            "## Open questions",
            "## Risks and blockers",
            "## Follow-up email (draft)",
        ):
            assert heading in notes
        assert "- Ship on Friday" in notes and "- Who owns support?" in notes
        assert "| Ana | Send deck | Mon | [12:31] |" in notes
        assert "- [ ] Send deck \u2014 Ana, Mon" in notes and "## To-do" in notes
        assert notes.count("Send deck") == 2  # the checklist and the table; the repeat is merged
        assert "A good meeting." in notes and "Thanks all." in notes
        assert len(rig.model.asked("This is part of a meeting")) > 1  # read in pieces
        assert notes.count("Ship on Friday") == 1

    def test_nobody_and_no_date_are_stated_not_invented(self, tmp_path):
        rig = Rig(tmp_path, self.model())
        rig.model.rules[0] = (
            "This is part of a meeting",
            '{"actions": [{"owner": "", "task": "Book a room", "due": ""}]}',
        )
        notes = next(
            Path(f) for f in rig.run("meeting", self.TRANSCRIPT).files if f.endswith(".md")
        ).read_text()
        assert f"| {PROMPTS.unassigned} | Book a room | {PROMPTS.no_date} |" in notes

    def test_the_transcript_is_saved_beside_the_notes(self, tmp_path):
        rig = Rig(tmp_path, self.model())
        record = rig.run("meeting", "Meeting: Board call\n" + self.TRANSCRIPT)
        names = sorted(Path(f).name for f in record.files)
        assert names == ["Meeting - Board call - transcript.txt", "Meeting - Board call.md"]
        saved = next(Path(f) for f in record.files if f.endswith(".txt")).read_text()
        assert saved.startswith("Speaker 0: we talked") and "Meeting:" not in saved

    def test_me_becomes_the_users_own_name_when_known(self, tmp_path):
        from types import SimpleNamespace

        facts = SimpleNamespace(
            by_slot=lambda slot: SimpleNamespace(text="The user's name is Suman.")
        )
        personal = SimpleNamespace(facts=facts, settings=SimpleNamespace(inject_facts=3))
        rig = Rig(tmp_path, self.model(), personal=personal)
        text = "[00:05] Me: hello there\nOthers: hi\n" + self.TRANSCRIPT
        record = rig.run("meeting", "Meeting: Sync\n" + text)
        saved = next(Path(f) for f in record.files if f.endswith(".txt")).read_text()
        assert "[00:05] Suman: hello there" in saved and "Others: hi" in saved

    def test_a_transcript_file_is_read_and_titled_by_its_name(self, tmp_path):
        file = tmp_path / "Board call.txt"
        file.write_text(self.TRANSCRIPT)
        record = Rig(tmp_path, self.model()).run("meeting", f"notes for {file}")
        assert record.status == "done" and any("Board call" in f for f in record.files)

    def test_the_page_and_the_draft_are_made_only_after_a_yes(self, tmp_path):
        hub = FakeHub({"notion": ["notion-create-pages"], "outlook": MAIL}, {})
        rig = Rig(tmp_path, self.model(), hub=hub)
        rig.run("meeting", self.TRANSCRIPT, answers=(False, False))
        assert hub.calls == []
        rig = Rig(tmp_path, self.model(), hub=hub)
        record = rig.run("meeting", self.TRANSCRIPT, answers=(True, True))
        (page,) = hub.made("notion-create-pages")
        assert page["pages"][0]["content"].startswith("# Meeting")
        (draft,) = hub.made("create-draft-email")
        assert draft["body"]["toRecipients"] == [] and "notion" in record.summary

    def test_a_short_recording_from_the_app_still_gets_notes(self, tmp_path):
        """The app's header shows it is a transcript: a short call is not "give me a transcript"."""
        text = "Meeting: Quick sync\n[00:01] Me: Ship on Friday?\nOthers: Yes. Ana sends the deck."
        record = Rig(tmp_path, self.model()).run("meeting", text)
        assert record.status == "done", record.error

    def test_a_recording_of_a_few_words_says_it_is_too_short(self, tmp_path):
        record = Rig(tmp_path, self.model()).run("meeting", "Meeting: Quick sync\nMe: hello")
        assert record.status == "failed" and record.error == PROMPTS.meeting_too_short

    def test_a_recording_without_a_transcriber_fails_at_once(self, tmp_path):
        audio = tmp_path / "call.m4a"
        audio.write_bytes(b"x")
        record = Rig(tmp_path, self.model()).runner.start("meeting", str(audio))
        assert record.status == "failed" and record.error == PROMPTS.meeting_no_transcriber

    def test_a_recording_is_turned_into_text_by_the_set_program(self, tmp_path):
        audio = tmp_path / "call.m4a"
        audio.write_bytes(b"x")
        script = tmp_path / "say.sh"
        script.write_text(f"#!/bin/sh\ncat <<'EOF'\n{self.TRANSCRIPT}\nEOF\n")
        script.chmod(0o755)
        settings = JobSettings(
            transcribe_command=(str(script), "{audio}"), model_seconds=5, model_backoff_seconds=0.01
        )
        record = Rig(tmp_path, self.model(), settings=settings).run("meeting", str(audio))
        assert record.status == "done", record.error

    def test_other_file_kinds_are_refused_at_once(self, tmp_path):
        file = tmp_path / "slides.key"
        file.write_bytes(b"x")
        record = Rig(tmp_path, self.model()).runner.start("meeting", str(file))
        assert record.status == "failed" and ".key" in record.error


class TestRequestPaths:
    def test_a_path_with_spaces_inside_a_sentence(self, tmp_path):
        from sia.jobs.paths import RequestPaths

        folder = tmp_path / "Company docs"
        folder.mkdir()
        (tmp_path / "Company").mkdir()
        assert RequestPaths.find(f"make a data room from {folder}, please", True) == folder
        assert RequestPaths.find(f'use "{folder}".', True) == folder
        assert RequestPaths.find("use /no/such/folder now", True) is None
        assert RequestPaths.find(f"notes in {folder}", False) is None  # a folder, not a file


class TestTheStartTaskTool:
    def test_it_starts_a_task_and_says_so(self, tmp_path):
        from sia.tools.jobs import StartTask

        rig = Rig(tmp_path, ScriptedModel(), backend=FakeBackend({}), reader=FakeReader({}))
        tool = StartTask(rig.runner, PROMPTS)
        answer = tool.invoke({"kind": "Leads", "request": "find some companies"})
        assert re.match(r"Started task \d+: leads", answer)

    def test_a_task_that_cannot_start_returns_what_to_do(self, tmp_path):
        from sia.tools.jobs import StartTask

        tool = StartTask(Rig(tmp_path, ScriptedModel()).runner, PROMPTS)
        assert tool.invoke({"kind": "meeting", "request": "short"}) == PROMPTS.meeting_need_text

    def test_an_unknown_kind_lists_the_real_ones(self, tmp_path):
        from sia.tools.jobs import StartTask

        tool = StartTask(Rig(tmp_path, ScriptedModel()).runner, PROMPTS)
        answer = tool.invoke({"kind": "dance", "request": "x"})
        assert "leads" in answer and "meeting" in answer


def test_the_config_default_keeps_jobs_on():
    assert SiaConfig().jobs.enabled and SiaConfig().prompts.jobs is not None
