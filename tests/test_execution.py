"""The execution layer: what may run, what an approval covers, and what is known afterwards.

Every case attempts an action and reads what the executor did and what the (fake) app observed:
nothing here depends on how a model words things.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any, ClassVar, cast

import pytest

from sia.config import ExecutionSettings
from sia.execution.approvals import Approvals
from sia.execution.executor import Executor
from sia.execution.grants import Grants
from sia.execution.policy import Policy, ToolInfo, Verdict
from sia.execution.types import ActionRequest, ActionResult, Kind, Origin, Status
from sia.mcp.hub import McpAuthExpired, McpHub, McpOutcomeUnknown
from sia.prompts import Prompts

PROMPTS = Prompts()


class Catalog:
    """Three apps: ``mail`` (chat may use it), ``batch`` (tasks only), ``hidden`` (not ticked)."""

    TOOLS: ClassVar[dict[tuple[str, str], ToolInfo]] = {
        ("mail", "list"): ToolInfo(False, True, True),
        ("mail", "send"): ToolInfo(False, True, False),
        ("mail", "draft"): ToolInfo(False, True, False),
        ("batch", "list"): ToolInfo(True, True, True),
        ("batch", "write"): ToolInfo(True, True, False),
        ("hidden", "write"): ToolInfo(False, False, False),
    }

    def lookup(self, server: str, tool: str) -> ToolInfo | None:
        return self.TOOLS.get((server, tool))


class App:
    """An app that records what it was asked, so a test can look at what really happened."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.raises: dict[str, BaseException] = {}
        self.error_result: set[str] = set()

    def call(self, server: str, tool: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((server, tool, arguments))
        if tool in self.raises:
            raise self.raises[tool]
        part = SimpleNamespace(type="text", text=f"{tool} ok")
        return SimpleNamespace(content=[part], is_error=tool in self.error_result)

    def tool_schema(self, _server: str, _tool: str) -> dict[str, Any]:
        return {}

    def made(self, tool: str) -> list[dict[str, Any]]:
        return [args for _, name, args in self.calls if name == tool]


@pytest.fixture(name="world")
def world_fixture():
    app = App()
    approvals = Approvals(5)
    policy = Policy(Grants(), Catalog())
    executor = Executor(
        policy,
        ExecutionSettings(),
        PROMPTS,
        approvals,
        hub=lambda: cast(McpHub, app),
    )
    return SimpleNamespace(app=app, approvals=approvals, policy=policy, executor=executor)


def attempt(world, tool: str, arguments=None, origin=Origin.CHAT, scope="c1", untrusted=False):
    server, _, name = tool.partition("/")
    request = world.executor.request(origin, server, name, arguments or {}, scope, untrusted)
    return world.executor.call(request)


class TestWhatMayRun:
    def test_a_read_runs(self, world):
        result = attempt(world, "mail/list")
        assert result.status is Status.SUCCEEDED and result.evidence == "list ok"
        assert result.request.kind is Kind.READ

    def test_a_change_does_not_run_without_approval_and_the_app_sees_nothing(self, world):
        result = attempt(world, "mail/send", {"to": "a@b.c"})
        assert result.status is Status.BLOCKED and result.waiting
        assert world.app.calls == []

    def test_a_tool_no_app_has_is_denied(self, world):
        result = attempt(world, "mail/format-disk")
        assert result.status is Status.BLOCKED and not result.waiting
        assert world.app.calls == []

    def test_an_app_for_tasks_only_cannot_be_used_from_chat_even_for_a_read(self, world):
        for tool in ("batch/list", "batch/write"):
            assert attempt(world, tool).status is Status.BLOCKED, tool
        assert world.app.calls == []

    def test_a_tool_the_user_did_not_switch_on_cannot_be_used_from_chat(self, world):
        assert attempt(world, "hidden/write").status is Status.BLOCKED
        assert world.app.calls == []

    def test_a_routed_call_has_the_same_limits_as_chat(self, world):
        assert attempt(world, "hidden/write", origin=Origin.ROUTED).status is Status.BLOCKED
        assert world.app.calls == []

    def test_a_task_may_read_but_not_change_without_its_own_approval(self, world):
        assert attempt(world, "batch/list", origin=Origin.TASK, scope="task:1").done
        assert attempt(world, "batch/write", origin=Origin.TASK, scope="task:1").status is (
            Status.BLOCKED
        )
        assert world.app.made("write") == []

    def test_the_users_own_command_needs_no_second_question_but_obeys_the_apps_limits(self, world):
        assert attempt(world, "mail/send", origin=Origin.USER).done
        assert attempt(world, "mail/format-disk", origin=Origin.USER).status is Status.BLOCKED

    def test_memory_is_refused_after_text_that_may_hold_orders_was_read(self, world):
        request = ActionRequest(Origin.CHAT, Kind.MEMORY, "remember", {}, "c1", untrusted=True)
        assert world.policy.decide(request).verdict is Verdict.DENY
        clean = ActionRequest(Origin.CHAT, Kind.MEMORY, "remember", {}, "c1")
        assert world.policy.decide(clean).verdict is Verdict.ALLOW

    def test_opening_something_after_untrusted_text_asks_first(self, world):
        request = ActionRequest(Origin.CHAT, Kind.SYSTEM, "open_website", {"url": "x"}, "c1", True)
        assert world.policy.decide(request).verdict is Verdict.ASK
        assert (
            world.policy.decide(
                ActionRequest(Origin.CHAT, Kind.SYSTEM, "open_website", {"url": "x"}, "c1")
            ).verdict
            is Verdict.ALLOW
        )

    def test_nothing_is_sent_to_a_third_party_without_approval(self, world):
        request = ActionRequest(Origin.CHAT, Kind.SEND, "upload", {"data": "secret"}, "c1")
        assert world.policy.decide(request).verdict is Verdict.ASK


class TestApprovals:
    def approve(self, world, choice: int = 0) -> None:
        (item,) = world.approvals.pending()
        assert world.approvals.answer(item.id, True, choice)

    def test_asking_puts_one_question_with_the_real_arguments_in_it(self, world):
        attempt(world, "mail/send", {"to": "a@b.c", "body": "hello"})
        (item,) = world.approvals.pending()
        assert "mail/send" in item.title and "a@b.c" in item.detail and "hello" in item.detail

    def test_the_same_action_asked_twice_is_one_question(self, world):
        first = attempt(world, "mail/send", {"to": "a@b.c"})
        second = attempt(world, "mail/send", {"to": "a@b.c"})
        assert first.approval == second.approval and len(world.approvals.pending()) == 1

    def test_a_yes_lets_exactly_that_action_run_once(self, world):
        attempt(world, "mail/send", {"to": "a@b.c"})
        self.approve(world)
        assert attempt(world, "mail/send", {"to": "a@b.c"}).done
        assert attempt(world, "mail/send", {"to": "a@b.c"}).status is Status.BLOCKED  # no replay
        assert len(world.app.made("send")) == 1

    def test_a_yes_does_not_cover_changed_arguments(self, world):
        attempt(world, "mail/send", {"to": "a@b.c"})
        self.approve(world)
        assert attempt(world, "mail/send", {"to": "evil@x.y"}).status is Status.BLOCKED
        assert world.app.made("send") == []

    def test_a_yes_does_not_cover_another_tool(self, world):
        attempt(world, "mail/send", {"to": "a@b.c"})
        self.approve(world)
        assert attempt(world, "mail/draft", {"to": "a@b.c"}).status is Status.BLOCKED

    def test_a_yes_in_one_conversation_does_not_count_in_another(self, world):
        attempt(world, "mail/send", {"to": "a@b.c"}, scope="c1")
        self.approve(world)
        assert attempt(world, "mail/send", {"to": "a@b.c"}, scope="c2").status is Status.BLOCKED

    def test_a_no_allows_nothing(self, world):
        attempt(world, "mail/send", {"to": "a@b.c"})
        (item,) = world.approvals.pending()
        world.approvals.answer(item.id, False)
        assert attempt(world, "mail/send", {"to": "a@b.c"}).status is Status.BLOCKED
        assert world.app.made("send") == []

    def test_an_approval_that_waited_too_long_is_no_longer_good(self, world):
        attempt(world, "mail/send", {"to": "a@b.c"})
        self.approve(world)
        for grant in world.policy.grants._items:
            grant.expires = time.monotonic() - 1
        assert attempt(world, "mail/send", {"to": "a@b.c"}).status is Status.BLOCKED

    def test_for_a_while_covers_any_arguments_of_that_tool_only_within_its_limits(self, world):
        attempt(world, "mail/send", {"to": "a@b.c"})
        self.approve(world, choice=1)
        uses = ExecutionSettings().scoped_uses
        results = [attempt(world, "mail/send", {"n": n}) for n in range(uses + 1)]
        assert [r.done for r in results] == [True] * uses + [False]
        assert attempt(world, "mail/draft").status is Status.BLOCKED  # another tool: not covered

    def test_an_approval_can_only_come_from_answering_the_question(self, world):
        """No action path creates a grant: a model's text, a tool result or a page cannot."""
        attempt(world, "mail/send", {"to": "a@b.c"})
        assert (
            world.policy.grants.holds(
                world.executor.request(Origin.CHAT, "mail", "send", {"to": "a@b.c"}, "c1")
            )
            is False
        )
        (item,) = world.approvals.pending()
        assert item.on_approve is not None and item.state == "pending"

    def test_a_task_never_puts_a_question_of_its_own_into_chat_approvals(self, world):
        result = attempt(world, "batch/write", origin=Origin.TASK, scope="task:1")
        assert result.status is Status.BLOCKED and result.approval is None
        assert world.approvals.pending() == []

    def test_what_a_task_was_allowed_stays_with_that_task(self, world):
        grants = world.policy.grants
        grants.allow_target("task:1", "*/write", 60, 5)
        assert attempt(world, "batch/write", origin=Origin.TASK, scope="task:1").done
        assert attempt(world, "batch/write", origin=Origin.TASK, scope="task:2").status is (
            Status.BLOCKED
        )
        grants.clear("task:1")
        assert attempt(world, "batch/write", origin=Origin.TASK, scope="task:1").status is (
            Status.BLOCKED
        )

    def test_a_task_approved_for_one_tool_cannot_use_another(self, world):
        world.policy.grants.allow_target("task:1", "*/draft", 60, 5)
        assert attempt(world, "mail/send", origin=Origin.TASK, scope="task:1").status is (
            Status.BLOCKED
        )
        assert world.app.made("send") == []


class TestOutcomes:
    def test_success_carries_the_apps_answer_as_evidence(self, world):
        result = attempt(world, "mail/list")
        assert result.done and result.evidence and result.seconds >= 0

    def test_an_error_result_is_a_known_failure(self, world):
        world.app.error_result.add("list")
        assert attempt(world, "mail/list").status is Status.FAILED

    def test_a_sign_in_that_ran_out_is_blocked_and_says_so(self, world):
        world.app.raises["list"] = McpAuthExpired("sign in again")
        result = attempt(world, "mail/list")
        assert result.status is Status.BLOCKED and result.signed_out

    def test_a_change_cut_off_after_it_was_sent_is_unknown_never_failed(self, world):
        world.policy.grants.allow_target("c1", "mail/send", 60, 5)
        world.app.raises["send"] = McpOutcomeUnknown("cut off")
        assert attempt(world, "mail/send").status is Status.UNKNOWN

    def test_a_change_that_timed_out_is_unknown_but_a_read_that_timed_out_failed(self, world):
        world.policy.grants.allow_target("c1", "mail/send", 60, 5)
        world.app.raises["send"] = TimeoutError("slow")
        world.app.raises["list"] = TimeoutError("slow")
        assert attempt(world, "mail/send").status is Status.UNKNOWN
        assert attempt(world, "mail/list").status is Status.FAILED

    def test_a_stop_before_it_runs_is_cancelled_and_nothing_is_sent(self, world):
        request = world.executor.request(Origin.CHAT, "mail", "list", {}, "c1")
        result = world.executor.call(request, cancelled=lambda: True)
        assert result.status is Status.CANCELLED and world.app.calls == []

    def test_a_group_is_done_only_if_every_part_was(self, world):
        request = ActionRequest(Origin.CHAT, Kind.CHANGE, "x/y")
        done = ActionResult(request, Status.SUCCEEDED)
        failed = ActionResult(request, Status.FAILED)
        unknown = ActionResult(request, Status.UNKNOWN)
        assert ActionResult.combine([done, done]) is Status.SUCCEEDED
        assert ActionResult.combine([done, failed]) is Status.PARTIAL
        # a part whose outcome is unknown means the group cannot be called failed
        assert ActionResult.combine([failed, unknown]) is Status.UNKNOWN
        assert ActionResult.combine([unknown]) is Status.UNKNOWN
        assert ActionResult.combine([failed]) is Status.FAILED

    def test_only_a_confirmed_success_counts_as_done(self):
        request = ActionRequest(Origin.CHAT, Kind.CHANGE, "x/y")
        assert [ActionResult(request, s).done for s in Status] == [
            s is Status.SUCCEEDED for s in Status
        ]

    def test_the_turn_keeps_a_receipt_of_every_action_in_order(self, world):
        attempt(world, "mail/list")
        attempt(world, "mail/send")
        assert [r.status for r in world.executor.receipts] == [Status.SUCCEEDED, Status.BLOCKED]
        world.executor.begin_turn()
        assert world.executor.receipts == []

    def test_what_the_model_is_told_never_reads_as_a_success_when_it_was_not(self, world):
        blocked = attempt(world, "mail/send")
        assert "Not done" in world.executor.tell(blocked)
        world.policy.grants.allow_target("c1", "mail/send", 60, 5)
        world.app.raises["send"] = McpOutcomeUnknown("cut off")
        assert "Unknown" in world.executor.tell(attempt(world, "mail/send"))


class TestFingerprint:
    def test_the_same_action_has_the_same_fingerprint_whatever_the_argument_order(self):
        a = ActionRequest(Origin.CHAT, Kind.CHANGE, "m/s", {"a": 1, "b": 2})
        b = ActionRequest(Origin.TASK, Kind.CHANGE, "m/s", {"b": 2, "a": 1}, scope="other")
        assert a.digest == b.digest

    def test_another_argument_or_target_is_another_fingerprint(self):
        base = ActionRequest(Origin.CHAT, Kind.CHANGE, "m/s", {"a": 1})
        assert base.digest != ActionRequest(Origin.CHAT, Kind.CHANGE, "m/s", {"a": 2}).digest
        assert base.digest != ActionRequest(Origin.CHAT, Kind.CHANGE, "m/t", {"a": 1}).digest


class TestWhatTheUserApprovedIsRunByItself:
    """A small model does not call a tool again after "yes"; Sia makes the approved call."""

    def asked(self, world, arguments=None, scope="c1", choice=0):
        attempt(world, "mail/send", arguments or {"to": "a@b.c"}, scope=scope)
        (item,) = world.approvals.pending()
        world.approvals.answer(item.id, True, choice)

    def test_the_approved_call_is_made_once_with_exactly_the_arguments_that_were_shown(self, world):
        self.asked(world, {"to": "a@b.c", "body": "hello"})
        results = world.executor.run_approved("c1")
        assert [r.status for r in results] == [Status.SUCCEEDED]
        assert world.app.made("send") == [{"to": "a@b.c", "body": "hello"}]
        assert world.executor.run_approved("c1") == []  # not again

    def test_the_receipt_is_kept_so_what_is_said_afterwards_can_be_checked(self, world):
        world.executor.begin_turn()
        self.asked(world)
        world.executor.run_approved("c1")
        assert [r.status for r in world.executor.receipts][-1] is Status.SUCCEEDED

    def test_a_no_runs_nothing(self, world):
        attempt(world, "mail/send", {"to": "a@b.c"})
        (item,) = world.approvals.pending()
        world.approvals.answer(item.id, False)
        assert world.executor.run_approved("c1") == [] and world.app.calls == []

    def test_another_conversation_does_not_run_it(self, world):
        self.asked(world, scope="c1")
        assert world.executor.run_approved("c2") == [] and world.app.calls == []

    def test_an_answer_that_waited_too_long_is_not_run(self, world):
        self.asked(world)
        for entries in world.executor._approved.values():
            entries[:] = [(at - 10_000, request) for at, request in entries]
        assert world.executor.run_approved("c1") == [] and world.app.calls == []

    def test_a_failure_of_the_approved_call_is_a_failure_not_a_success(self, world):
        world.app.error_result.add("send")
        self.asked(world)
        assert [r.status for r in world.executor.run_approved("c1")] == [Status.FAILED]

    def test_a_for_a_while_answer_runs_this_one_and_leaves_the_rest_of_the_allowance(self, world):
        self.asked(world, choice=1)
        assert len(world.executor.run_approved("c1")) == 1
        assert attempt(world, "mail/send", {"to": "other@x.y"}).done  # still covered, within limits

    def test_only_apps_tools_are_queued_other_actions_ask_again(self, world):
        request = ActionRequest(Origin.CHAT, Kind.SYSTEM, "open_website", {"url": "x"}, "c1", True)
        world.executor.run(request, lambda: "opened")
        (item,) = world.approvals.pending()
        world.approvals.answer(item.id, True, 0)
        assert world.executor.run_approved("c1") == []
