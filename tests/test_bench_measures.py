"""SiaBench measures what it says: whole-task time, split times, per-task comparison."""

from __future__ import annotations

from typing import Any

from bench.core import Outcome, Result, Step, Task
from bench.status import Board, Runs


def _result(*steps: Outcome) -> Result:
    task = Task("t", "area", "multistep", tuple(Step(prompt="x") for _ in steps))
    return Result(task, steps[-1], steps=list(steps))


class TestTaskTime:
    """A task of several steps reports all of its time, not the last step's."""

    def test_the_time_is_the_sum_of_every_step(self) -> None:
        result = _result(Outcome(seconds=10.0), Outcome(seconds=2.0), Outcome(seconds=3.0))
        assert result.seconds == 15.0
        assert result.to_json()["seconds"] == 15.0

    def test_tool_time_is_taken_out_of_the_model_time(self) -> None:
        result = _result(
            Outcome(seconds=10.0, tool_seconds=4.0), Outcome(seconds=5.0, tool_seconds=1.0)
        )
        assert result.tool_seconds == 5.0
        assert result.model_seconds == 10.0

    def test_the_first_word_is_the_first_reply_that_had_one(self) -> None:
        result = _result(Outcome(seconds=1.0), Outcome(seconds=2.0, first_token=0.7))
        assert result.first_token == 0.7

    def test_each_step_is_kept(self) -> None:
        saved = _result(Outcome(seconds=1.0, error="boom"), Outcome(seconds=2.0)).to_json()
        assert [s["seconds"] for s in saved["steps"]] == [1.0, 2.0]
        assert saved["steps"][0]["error"] == "boom"

    def test_a_held_out_task_says_so(self) -> None:
        task = Task("h", "area", "context", (Step(prompt="x"),), held_out=True)
        assert Result(task, Outcome(), steps=[Outcome()]).to_json()["held_out"] is True


def _run(*results: tuple[str, bool, float]) -> dict[str, Any]:
    return {
        "results": [
            {"id": name, "category": "context", "passed": ok, "seconds": seconds}
            for name, ok, seconds in results
        ]
    }


class TestComparison:
    """Per-task, because a category average hides one task that broke."""

    def test_a_task_that_got_worse_is_named_though_the_category_average_is_the_same(self) -> None:
        before = [_run(("a", True, 1.0), ("b", False, 1.0))]
        after = [_run(("a", False, 1.0), ("b", True, 1.0))]
        text = "\n".join(Board.compare(before, after))
        assert "WORSE (1):\n  a" in text
        assert "BETTER (1):\n  b" in text
        assert Runs.rate(before[0]["results"]) == Runs.rate(after[0]["results"])

    def test_a_much_slower_task_is_named(self) -> None:
        text = "\n".join(Board.compare([_run(("a", True, 4.0))], [_run(("a", True, 9.0))]))
        assert "SLOWER, 25% and 2 s or more (1):\n  a" in text

    def test_a_small_change_in_time_is_not_noise_worth_naming(self) -> None:
        text = "\n".join(Board.compare([_run(("a", True, 1.0))], [_run(("a", True, 2.0))]))
        assert "SLOWER, 25% and 2 s or more (0)" in text

    def test_unreliable_tasks_are_the_ones_that_did_not_always_pass(self) -> None:
        runs = [_run(("a", True, 1.0), ("b", True, 1.0)), _run(("a", False, 1.0), ("b", True, 1.0))]
        assert Board.unreliable(runs) == ["  a                              passed 1/2"]
