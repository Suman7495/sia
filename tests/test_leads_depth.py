"""Lead lists that start from people, check that a company fits, and add a person's team."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from jobs_helpers import PROMPTS, FakeBackend, FakeReader, Rig, ScriptedModel, sheet_table
from sia.tools.web import SearchHit

ANNA = SearchHit(
    "Anna Berg - Head of Automation, Robotics Division - Alpha GmbH | LinkedIn",
    "https://de.linkedin.com/in/anna-berg",
    "Head of Automation, Robotics Division at Alpha GmbH. Stuttgart.",
)
JONAS = SearchHit(
    "Jonas Weber - Robotics Engineer - Alpha GmbH | LinkedIn",
    "https://www.linkedin.com/in/jonas-weber",
    "Robotics Engineer at Alpha GmbH",
)
EVA = SearchHit(
    "Eva Stein - Marketing Manager - Alpha GmbH | LinkedIn",
    "https://www.linkedin.com/in/eva-stein",
    "Marketing Manager at Alpha GmbH",
)
RESULTS = {
    "Alpha GmbH Robotics Division": [JONAS, EVA, ANNA],
    "Alpha GmbH official website": [SearchHit("Alpha GmbH", "https://alpha.de/", "presses")],
    "Head of Automation": [ANNA],
}
PICK_ANNA = (
    '[{"result": 0, "name": "Anna Berg", "title": "Head of Automation", "company": "Alpha GmbH"}]'
)
HOME = "Alpha GmbH builds robotic presses and automation systems in Stuttgart, Germany. " * 3


def model(
    fits: str = '{"fits": true, "reason": "builds automation"}', division: str = "Robotics Division"
):
    return ScriptedModel(
        (PROMPTS.plan_leads[:40], '{"who": "automation companies", "region": "Germany", '
         '"roles": ["Head of Automation"], "count": 3}'),
        ("Write up to", "[]"),
        ("LinkedIn profile search results. Which ones show a person who holds",
         PICK_ANNA),
        ("name the person's team", '{"division": "' + division + '"}'),
        ("work in the same team or function",
         '[{"result": 0, "name": "Jonas Weber", "title": "Robotics Engineer"},'
         ' {"result": 1, "name": "Eva Stein", "title": "Marketing Manager"}]'),
        ("Does this company match", fits),
    )  # fmt: skip


def rows(tmp_path: Path, scripted: Any = None) -> list[dict[str, str]]:
    made = Rig(
        tmp_path,
        scripted or model(),
        FakeBackend(RESULTS),
        FakeReader({"https://alpha.de/": HOME}),
    )
    record = made.run("leads", "Find German automation companies and their head of automation")
    assert record.status == "done", record.error
    return sheet_table(Path(record.files[0]))


class TestStartingFromPeople:
    def test_a_company_is_found_through_the_person_who_holds_the_role(self, tmp_path):
        table = rows(tmp_path)
        anna = next(r for r in table if r["Person"] == "Anna Berg")
        assert anna["Company"] == "Alpha GmbH" and anna["Website"] == "alpha.de"
        assert anna["LinkedIn match"] == PROMPTS.match_strong

    def test_a_person_the_result_does_not_show_at_that_company_is_not_taken(self, tmp_path):
        wrong = ScriptedModel(
            (
                PROMPTS.plan_leads[:40],
                '{"who": "x", "region": "", "roles": ["Head of Automation"]}',
            ),
            ("Write up to", "[]"),
            ("LinkedIn profile search results. Which ones show a person who holds",
             PICK_ANNA.replace("Alpha GmbH", "Zeta")),
        )  # fmt: skip
        made = Rig(tmp_path, wrong, FakeBackend(RESULTS), FakeReader({}))
        assert made.run("leads", "x").status == "failed"  # nothing real was found


class TestTeams:
    def test_colleagues_in_the_same_team_get_rows_and_other_departments_do_not(self, tmp_path):
        table = rows(tmp_path)
        by_person = {r["Person"]: r for r in table if r["Person"]}
        assert set(by_person) == {"Anna Berg", "Jonas Weber"}  # Eva is in marketing
        assert by_person["Anna Berg"]["Team"] == "Robotics Division"
        assert by_person["Anna Berg"]["Works with"] == ""
        assert by_person["Jonas Weber"]["Works with"] == "Anna Berg"
        assert by_person["Jonas Weber"]["Team"] == "Robotics Division"

    def test_a_division_the_profile_does_not_say_is_not_invented(self, tmp_path):
        table = rows(tmp_path, model(division="Quantum Division"))
        anna = next(r for r in table if r["Person"] == "Anna Berg")
        assert anna["Team"] == ""

    def test_the_team_stays_together_under_its_lead_and_the_lead_scores_higher(self, tmp_path):
        table = rows(tmp_path)
        order = [r["Person"] for r in table if r["Person"]]
        assert order == ["Anna Berg", "Jonas Weber"]
        scores = {r["Person"]: int(r["Score"]) for r in table if r["Person"]}
        assert scores["Anna Berg"] > scores["Jonas Weber"] > 0


class TestCompaniesThatDoNotFit:
    def test_a_clear_no_with_a_reason_drops_the_company_but_keeps_it_visible(self, tmp_path):
        table = rows(tmp_path, model('{"fits": false, "reason": "makes toys, not automation"}'))
        assert [r["Person"] for r in table if r["Person"]] == []
        dropped = next(r for r in table if r["Company"] == "Alpha GmbH")
        assert dropped["Status"] == "Dropped: makes toys, not automation"

    def test_an_unclear_answer_keeps_the_company(self, tmp_path):
        table = rows(tmp_path, model('{"fits": null}'))
        assert any(r["Person"] == "Anna Berg" for r in table)


class TestWhatTheSearchEngineReturns:
    """Real results: titles with the next results glued on, headlines in the snippet."""

    def test_glued_titles_are_cut_to_their_own(self):
        from sia.jobs.companies import ContactFinder

        glued = SearchHit(
            "Jan Melter - Head of Marketing at Bihl+Wiedemann | LinkedInFabricio Granados - X | "
            "LinkedInJan Efland - Managing Director at Bihl ...John Pasqua",
            "https://de.linkedin.com/in/jan-melter-9739552a/en",
            "Head of Marketing at Bihl+Wiedemann · Marketing Manager",
        )
        assert ContactFinder.tidy(glued).title == "Jan Melter - Head of Marketing at Bihl+Wiedemann"
        assert (
            ContactFinder.profile_url(glued.url)
            == "https://www.linkedin.com/in/jan-melter-9739552a"
        )
        cut = SearchHit("Roberto Solé - Managing | Sales | Automation ...", "https://x/in/a", "")
        assert ContactFinder.tidy(cut).title == "Roberto Solé - Managing | Sales | Automation"

    def test_a_role_only_in_the_snippets_headline_line_counts(self):
        import threading

        from jobs_helpers import ScriptedModel
        from sia.jobs.companies import ContactFinder
        from sia.jobs.core import JobContext, JobRecord

        rig = Rig(Path("/tmp/unused-leads-depth"), ScriptedModel())
        finder = ContactFinder(JobContext(JobRecord(1, "x", ""), rig.services, threading.Event()))
        hit = SearchHit(
            "Fabricio Granados – Bihl+Wiedemann",  # noqa: RUF001
            "https://www.linkedin.com/in/fabricio-granados",
            "Head of Automation at Bihl+Wiedemann · Experience: Bihl+Wiedemann",
        )
        assert finder.shows(hit, "Bihl+Wiedemann", "Head of Automation", "Fabricio Granados")
        free = SearchHit(hit.title, hit.url, "Automation at Bihl+Wiedemann is about ASi")
        assert not finder.shows(free, "Bihl+Wiedemann", "Head of Automation", "Fabricio Granados")


class TestDivisions:
    def test_the_companys_own_name_is_not_a_division(self, tmp_path):
        table = rows(tmp_path, model(division="Alpha GmbH"))
        anna = next(r for r in table if r["Person"] == "Anna Berg")
        assert anna["Team"] == ""
