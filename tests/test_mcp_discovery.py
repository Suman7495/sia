"""Finding and running tools that are not in the model's list, and the limits that stay."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast

import pytest
from bench.tools_scale import Catalogue, Measure
from mcp.types import Tool, ToolAnnotations

from sia.config import DiscoverySettings, McpSettings
from sia.execution.approvals import Approvals
from sia.execution.executor import Executor
from sia.execution.grants import Grants
from sia.execution.policy import Policy
from sia.mcp import McpServerConfig, McpTools
from sia.mcp.catalog import McpCatalog
from sia.mcp.hub import McpHub, ServerStatus
from sia.mcp.index import Tokens, ToolEntry, ToolIndex
from sia.mcp.validate import ArgumentCheck
from sia.prompts import Prompts

PROMPTS = Prompts()
SETTINGS = DiscoverySettings()


def entry(app: str, name: str, text: str = "", args: dict[str, Any] | None = None) -> ToolEntry:
    properties = {key: {"type": "string"} for key in (args or {})}
    schema = {"type": "object", "properties": properties, "required": list(args or {})[:1]}
    return ToolEntry(app, name, text, schema)


class TestTheIndex:
    def test_words_are_found_whatever_the_case_style_of_the_name(self):
        index = ToolIndex(
            [entry("a", "createCalendarEvent"), entry("a", "list_mail_messages")], SETTINGS
        )
        assert index.search("calendar event")[0].entry.name == "createCalendarEvent"
        assert index.search("mail messages")[0].entry.name == "list_mail_messages"

    def test_accents_and_capitals_do_not_matter(self):
        index = ToolIndex([entry("a", "x", "Réservation d'une salle de réunion")], SETTINGS)
        assert index.search("RESERVATION salle")

    def test_a_word_with_a_different_ending_still_finds_the_tool(self):
        index = ToolIndex([entry("a", "list-meetings", "Lists meetings")], SETTINGS)
        assert index.search("meeting")

    def test_text_without_spaces_is_found_by_pairs_of_characters(self):
        index = ToolIndex([entry("a", "x", "カレンダーに予定を追加する")], SETTINGS)
        assert index.search("予定を追加")

    def test_a_query_with_no_known_word_finds_nothing_rather_than_something(self):
        index = ToolIndex([entry("a", "list-mail")], SETTINGS)
        assert index.search("zzzz qqqq") == [] and index.search("") == []

    def test_the_best_match_comes_first_and_ties_are_in_a_fixed_order(self):
        tools = [entry("b", "same-tool", "send a note"), entry("a", "same-tool", "send a note")]
        first = [h.entry.key for h in ToolIndex(tools, SETTINGS).search("send note")]
        again = [
            h.entry.key for h in ToolIndex(list(reversed(tools)), SETTINGS).search("send note")
        ]
        assert first == again == ["a/same-tool", "b/same-tool"]

    def test_only_what_was_put_in_can_be_found(self):
        index = ToolIndex([entry("mail", "list-mail")], SETTINGS)
        assert index.get("crm/delete-everything") is None
        assert not index.search("delete everything")

    def test_tokens_are_not_english_only(self):
        words = Tokens(5).of("Besprechungsraum buchen für Müller")
        assert "muller" in words and "buchen" in words


class Hub:
    """An app with scripted tools that records what it was sent."""

    def __init__(
        self, tools: list[Tool], tasks_only: bool = False, ticks=None, reads: tuple[str, ...] = ()
    ) -> None:
        self.servers = [
            McpServerConfig("app", "x", tasks_only=tasks_only, tools=ticks, reads=reads)
        ]
        self._tools = tools
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.settings = McpSettings()

    def status(self) -> list[ServerStatus]:
        if not hasattr(self, "_status"):
            self._status = [ServerStatus("app", connected=True)]
        return self._status

    def tools(self, _server: str) -> list[Tool]:
        return self._tools

    def tool_schema(self, _server: str, tool: str) -> dict[str, Any]:
        found = next((t for t in self._tools if t.name == tool), None)
        return dict(found.input_schema) if found else {}

    def call(self, _server: str, tool: str, arguments: dict[str, Any]) -> Any:
        self.sent.append((tool, arguments))
        part = SimpleNamespace(type="text", text=f"{tool} done")
        return SimpleNamespace(content=[part], is_error=False)


def remote(name: str, text: str, read: bool = True, args=("id",), required=("id",)) -> Tool:
    return Tool(
        name=name,
        description=text,
        input_schema={
            "type": "object",
            "properties": {a: {"type": "string"} for a in args},
            "required": list(required),
        },
        annotations=ToolAnnotations(read_only_hint=read),
    )


def build(hub: Hub, **config: Any):
    approvals = Approvals(5)
    executor = Executor(
        Policy(Grants(), McpCatalog(lambda: cast(McpHub, hub))),
        SimpleNamespace(
            **{"once_seconds": 600, "scoped_seconds": 600, "scoped_uses": 20, "describe_chars": 400}
        ),  # type: ignore[arg-type]
        PROMPTS,
        approvals,
        hub=lambda: cast(McpHub, hub),
    )
    tools = McpTools.create(
        cast(McpHub, hub),
        hub.servers,
        McpSettings(**config),
        PROMPTS,
        executor,
        lambda: ("c1", False),
        SETTINGS,
    )
    return {t.name: t for t in tools}, executor, approvals


def many(count: int, **kwargs: Any) -> list[Tool]:
    return [remote(f"get-thing-{n}", f"Reads thing number {n}", **kwargs) for n in range(count)]


class TestDiscoveryInTheAgent:
    def test_small_setups_get_no_discovery_tools_and_so_no_extra_prompt(self):
        tools, _, _ = build(Hub(many(3)))
        assert "find_tools" not in tools and "use_tool" not in tools

    def test_when_not_everything_fits_two_fixed_tools_reach_the_rest(self):
        tools, _, _ = build(Hub(many(40)), max_prompt_chars=900)
        assert {"find_tools", "use_tool"} <= set(tools)
        assert len([n for n in tools if n.startswith("app__")]) < 40

    def test_the_users_ticks_come_first_whatever_the_order_the_app_lists_them(self):
        listed = [remote(f"tool-{n}", "x") for n in range(30)]
        hub = Hub(listed, ticks=("tool-29", "tool-3"))
        tools, _, _ = build(hub, max_prompt_chars=400)
        names = [n for n in tools if n.startswith("app__")]
        assert names == ["app__tool-29", "app__tool-3"]

    def test_the_start_of_the_prompt_is_the_same_whatever_the_catalogue_size(self):
        """Ollama's cache of the prompt start must survive finding tools and big catalogues."""

        def head(count: int) -> list[str]:
            tools, _, _ = build(Hub(many(count)), max_prompt_chars=600)
            return [json.dumps([t.name, t.description]) for t in tools.values()][-2:]

        assert head(150) == head(1000)  # the two discovery tools are fixed text

    def test_finding_returns_the_best_tool_with_its_arguments_and_not_the_whole_schema(self):
        hub = Hub(
            [
                *many(40),
                remote(
                    "schedule-meeting",
                    "Put a meeting in the calendar",
                    args=("subject", "start"),
                    required=("subject",),
                ),
            ]
        )
        tools, _, _ = build(hub, max_prompt_chars=300)
        answer = tools["find_tools"].invoke({"query": "put a meeting in the calendar"})
        assert answer.startswith("app/schedule-meeting")
        assert "subject: string" in answer and "start?: string" in answer
        assert len(answer) < SETTINGS.result_chars

    def test_no_match_says_so_plainly(self):
        tools, _, _ = build(Hub(many(40)), max_prompt_chars=300)
        assert tools["find_tools"].invoke({"query": "qqqq"}) == PROMPTS.find_tools_none

    def test_a_found_read_runs(self):
        hub = Hub(many(40), reads=("get-thing-39",))  # the user said it only reads
        tools, _, _ = build(hub, max_prompt_chars=300)
        out = tools["use_tool"].invoke({"name": "app/get-thing-39", "arguments": {"id": "1"}})
        assert "get-thing-39 done" in out and hub.sent == [("get-thing-39", {"id": "1"})]

    def test_an_apps_own_read_only_claim_is_not_enough_to_run_without_asking(self):
        hub = Hub(many(40))  # annotated read-only by the app, listed as a read by nobody
        tools, _, approvals = build(hub, max_prompt_chars=300)
        tools["use_tool"].invoke({"name": "app/get-thing-39", "arguments": {"id": "1"}})
        assert hub.sent == [] and approvals.pending()

    def test_a_found_change_still_needs_the_users_yes(self):
        hub = Hub([*many(40), remote("send-it", "Sends the thing", read=False)], ticks=None)
        hub.servers[0] = McpServerConfig("app", "x", allow_actions=True)
        tools, executor, approvals = build(hub, max_prompt_chars=300)
        out = tools["use_tool"].invoke({"name": "app/send-it", "arguments": {"id": "1"}})
        assert hub.sent == [] and approvals.pending() and "approval" in out.lower()
        assert [r.status.value for r in executor.receipts] == ["blocked"]

    def test_a_tool_the_user_did_not_allow_is_neither_found_nor_runnable(self):
        hub = Hub([*many(40), remote("drop-everything", "Deletes it all", read=False)])
        tools, _, _ = build(hub, max_prompt_chars=300)
        assert tools["find_tools"].invoke({"query": "drop everything"}) == PROMPTS.find_tools_none
        out = tools["use_tool"].invoke({"name": "app/drop-everything", "arguments": {}})
        assert hub.sent == [] and "no tool named" in out

    def test_an_app_for_tasks_only_is_not_reachable_from_chat(self):
        hub = Hub(many(40), tasks_only=True)
        tools, _, _ = build(hub, max_prompt_chars=300)
        assert "find_tools" not in tools

    def test_a_bare_name_that_two_apps_share_is_never_guessed(self):
        index = ToolIndex([entry("mail", "search"), entry("files", "search")], SETTINGS)
        ran: list[str] = []
        from sia.mcp.discovery import UseTool

        def run(found: ToolEntry, _arguments: dict[str, Any]) -> str:
            ran.append(found.key)
            return "ok"

        tool = UseTool(lambda: index, run, PROMPTS)
        out = tool.invoke({"name": "search", "arguments": {}})
        assert ran == [] and "files/search" in out and "mail/search" in out
        assert tool.invoke({"name": "mail/search", "arguments": {}}) == "ok" and ran == [
            "mail/search"
        ]


class TestArgumentsAreCheckedAgainstTheCompleteSchema:
    def test_a_missing_required_argument_sends_nothing(self):
        hub = Hub([remote("get-one", "Reads", args=("id", "mode"), required=("id", "mode"))])
        tools, executor, _ = build(hub)
        out = tools["app__get-one"].invoke({"id": "1"})
        assert hub.sent == [] and "mode" in out and "Nothing was sent" in out
        assert executor.receipts[-1].status.value == "failed"

    def test_a_wrong_type_and_a_value_outside_the_choices_are_refused(self):
        schema = {
            "type": "object",
            "properties": {"n": {"type": "integer"}, "kind": {"enum": ["text", "html"]}},
            "required": ["n"],
        }
        assert ArgumentCheck.problems(schema, {"n": 1, "kind": "text"}) == []
        problems = ArgumentCheck.problems(schema, {"n": "one", "kind": "Text"})
        assert len(problems) == 2

    def test_what_the_model_never_saw_is_still_checked(self):
        """The prompt gets a compact schema; execution checks the complete one."""
        full = {
            "type": "object",
            "properties": {"count": {"type": "integer", "minimum": 1, "maximum": 5}},
            "required": ["count"],
        }
        compact = McpTools.compact(full)
        assert "minimum" not in json.dumps(compact)
        assert ArgumentCheck.problems(full, {"count": 9})

    def test_an_unusable_schema_does_not_stop_the_call(self):
        assert ArgumentCheck.problems({"type": "nonsense"}, {"a": 1}) == []

    def test_invalid_arguments_are_not_put_to_the_user_for_approval(self):
        hub = Hub([remote("send-it", "Sends", read=False, args=("to",), required=("to",))])
        hub.servers[0] = McpServerConfig("app", "x", allow_actions=True)
        tools, _, approvals = build(hub)
        tool = next(iter(tools.values()))
        tool.invoke({})
        assert approvals.pending() == [] and hub.sent == []


class TestHowWellToolsAreFound:
    @pytest.mark.parametrize("size", [150, 500, 1000])
    def test_the_right_tool_is_among_the_first_five_for_requests_in_the_tools_language(self, size):
        numbers = Measure().run(size)
        assert numbers["recall_at_5_english"] == 1.0, numbers

    def test_a_search_stays_fast_and_small_at_a_thousand_tools(self):
        numbers = Measure().run(1000)
        assert cast(float, numbers["search_ms"]) < 25
        assert cast(int, numbers["answer_chars_per_search"]) < SETTINGS.result_chars

    def test_the_catalogue_is_the_same_every_time(self):
        assert [e.key for e in Catalogue(200).entries] == [e.key for e in Catalogue(200).entries]


class TestNothingIsPickedJustBecauseItCameFirst:
    """Which app, which page: decided by what identifies it, or left to the model and the user."""

    def router(self, *apps: str):
        from sia.agent.routing import AppRouter

        return AppRouter({app: (f"{app}__search", "query") for app in apps})

    def test_a_message_naming_one_app_searches_that_app(self):
        route = self.router("notion", "slack").route("find the roadmap in notion")
        assert route and route["name"] == "notion__search"

    def test_a_message_naming_two_apps_is_left_to_the_model(self):
        assert self.router("notion", "slack").route("compare notion and slack roadmaps") is None

    def test_a_word_two_apps_share_names_neither(self):
        assert self.router("google-drive", "google-docs").route("find it in google") is None

    def test_my_own_notes_go_to_the_only_app_that_could_hold_them(self):
        assert self.router("notion").route("find my meeting notes")

    def test_my_own_notes_with_two_apps_that_could_hold_them_are_not_sent_to_the_first(self):
        assert self.router("notion", "slack").route("find my meeting notes") is None

    def test_one_result_is_the_page(self):
        from sia.agent.routing import SearchHits

        text = "- Trip (id: 1, url: https://n.so/trip-1)"
        assert SearchHits.pick(text, "anything", 2) == ["https://n.so/trip-1"]

    def test_the_result_that_carries_the_whole_title_is_the_page(self):
        from sia.agent.routing import SearchHits

        text = (
            "- Berlin offsite budget (id: 1, url: https://n.so/a)\n"
            "- Trip to Berlin (id: 2, url: https://n.so/b)\n"
        )
        assert SearchHits.pick(text, "Trip to  BERLIN", 2) == ["https://n.so/b"]

    def test_accents_and_capitals_do_not_hide_the_title(self):
        from sia.agent.routing import SearchHits

        text = "- Café Réunion (id: 1, url: https://n.so/a)\n- Other (id: 2, url: https://n.so/b)"
        assert SearchHits.pick(text, "cafe reunion", 2) == ["https://n.so/a"]

    def test_two_results_that_both_fit_are_both_read_not_decided_by_their_order(self):
        from sia.agent.routing import SearchHits

        text = "- Plan 2025 (url: https://n.so/a)\n- Plan 2025 (url: https://n.so/b)"
        assert SearchHits.pick(text, "plan 2025", 2) == ["https://n.so/a", "https://n.so/b"]

    def test_many_results_that_do_not_settle_it_are_left_to_the_model(self):
        from sia.agent.routing import SearchHits

        text = "\n".join(f"- Page {n} (url: https://n.so/{n})" for n in range(5))
        assert SearchHits.pick(text, "gamma", 2) == []

    def test_results_in_json_are_read_by_object(self):
        from sia.agent.routing import SearchHits

        data = {
            "results": [
                {"title": "Alpha", "url": "https://n.so/a"},
                {"title": "Beta Plan", "url": "https://n.so/b"},
            ]
        }
        assert SearchHits.pick(json.dumps(data), "beta plan", 2) == ["https://n.so/b"]


class TestJobsNeverPickTheFirstConnectedApp:
    def context(self, *apps: tuple[str, bool]):
        from sia.jobs.core import JobContext

        hub = SimpleNamespace(
            status=lambda: [
                SimpleNamespace(name=name, connected=True, error=None, needs_sign_in=out)
                for name, out in apps
            ],
            tools=lambda _name: [SimpleNamespace(name="create-draft-email")],
        )
        ctx = SimpleNamespace(services=SimpleNamespace(hub=hub), prompts=PROMPTS.jobs)
        return JobContext, ctx

    def test_one_app_is_that_app(self):
        klass, ctx = self.context(("outlook", False))
        assert klass.app_with(ctx, "create-draft-email") == "outlook"

    def test_two_apps_that_both_offer_it_end_the_task_with_a_question_not_a_guess(self):
        from sia.jobs.core import JobBlocked

        klass, ctx = self.context(("outlook", False), ("work-mail", False))
        with pytest.raises(JobBlocked, match="outlook, work-mail"):
            klass.app_with(ctx, "create-draft-email")

    def test_an_app_that_needs_signing_in_is_set_aside_when_another_is_ready(self):
        klass, ctx = self.context(("old", True), ("current", False))
        assert klass.app_with(ctx, "create-draft-email") == "current"


class TestThePageThatFitsTheRequestIsRead:
    """A result is chosen by what identifies it: not because the app listed it first."""

    TEXT = (
        "- Project Phoenix Roadmap (id: pg_2, url: https://n.so/roadmap)\n"
        "- Data Room Index (id: pg_0, url: https://n.so/index)\n"
        "- Meeting Notes - Acme sync (id: pg_1, url: https://n.so/notes)\n"
    )

    def pick(self, query, text=None, room=2):
        from sia.agent.routing import SearchHits

        return SearchHits.pick(text or self.TEXT, query, room)

    def test_the_page_that_shares_the_most_words_is_read_wherever_it_is_listed(self):
        assert self.pick("what's missing in the data room") == ["https://n.so/index"]

    def test_the_ids_and_addresses_in_a_result_are_not_words_of_its_title(self):
        # "notion", "pg" and "https" are in every line's noise: they must not decide anything
        assert self.pick("notion pg https id url") == []  # nothing shared, three results: none read

    def test_a_tie_at_the_top_reads_the_tied_pages_not_the_first(self):
        text = (
            "- Plan A budget (url: https://n.so/a)\n- Plan B budget (url: https://n.so/b)\n"
            "- Other (url: https://n.so/c)"
        )
        assert self.pick("budget plan", text) == ["https://n.so/a", "https://n.so/b"]

    def test_a_tie_wider_than_the_room_reads_nothing(self):
        text = "\n".join(f"- Budget {n} (url: https://n.so/{n})" for n in range(4))
        assert self.pick("budget", text) == []

    def test_other_languages_overlap_too(self):
        text = (
            "- Reunion de equipo (url: https://n.so/a)\n"
            "- Presupuesto anual (url: https://n.so/b)\n"
            "- Otro (url: https://n.so/c)"
        )
        assert self.pick("presupuesto del año", text) == ["https://n.so/b"]
