"""``python -m bench.status``: where Sia stands, from the saved runs.

One run is a file in ``bench/results``. Scores move by a task or two between runs of a small
model, so a number means something only over several runs: this prints each category's mean and
spread, the tasks that are not reliable, and the time a task takes. ``--compare`` sets two groups
of runs side by side and names the tasks that got worse, one by one (a category average hides a
task that broke).
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

RESULTS = Path(__file__).parent / "results"


class Runs:
    """Saved runs: loading, and the numbers taken from them."""

    @staticmethod
    def load(path: Path) -> dict[str, Any]:
        """One saved run. Files written before runs were repeated hold a bare list."""
        data = json.loads(path.read_text())
        if isinstance(data, list):
            return {"model": "", "held_out": False, "results": data, "path": path}
        return {**data, "path": path}

    @classmethod
    def select(
        cls, prefix: str = "", model: str = "", held_out: bool = False
    ) -> list[dict[str, Any]]:
        """Runs whose file starts with ``prefix``, for ``model`` (any if empty), oldest first."""
        runs = [cls.load(p) for p in sorted(RESULTS.glob(f"{prefix}*.json"))]
        return [
            r
            for r in runs
            if bool(r.get("held_out")) == held_out and (not model or r.get("model") in ("", model))
        ]

    @staticmethod
    def rate(results: list[dict[str, Any]]) -> float:
        """Share of tasks that passed."""
        return sum(1 for r in results if r["passed"]) / max(len(results), 1)


class Board:
    """The tables."""

    @classmethod
    def scoreboard(cls, runs: list[dict[str, Any]]) -> list[str]:
        """Pass rate per category over the runs: mean, lowest and highest."""
        per: dict[str, list[float]] = defaultdict(list)
        total = []
        for run in runs:
            groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for result in run["results"]:
                groups[result["category"]].append(result)
            for name, group in groups.items():
                per[name].append(Runs.rate(group))
            total.append(Runs.rate(run["results"]))
        lines = [f"{'category':<12} {'mean':>6} {'low':>6} {'high':>6}   ({len(runs)} runs)"]
        for name, rates in sorted(per.items()):
            lines.append(
                f"{name:<12} {100 * statistics.mean(rates):>5.0f}% {100 * min(rates):>5.0f}% "
                f"{100 * max(rates):>5.0f}%"
            )
        if total:
            lines.append(
                f"{'ALL':<12} {100 * statistics.mean(total):>5.0f}% {100 * min(total):>5.0f}% "
                f"{100 * max(total):>5.0f}%"
            )
        return lines

    @staticmethod
    def by_task(runs: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
        """Every result of each task, across the runs."""
        tasks: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for run in runs:
            for result in run["results"]:
                tasks[result["id"]].append(result)
        return tasks

    @classmethod
    def unreliable(cls, runs: list[dict[str, Any]]) -> list[str]:
        """Tasks that did not pass every time, with how often they did."""
        lines = []
        for name, results in sorted(cls.by_task(runs).items()):
            rate = Runs.rate(results)
            if rate < 1:
                lines.append(
                    f"  {name:<30} passed {sum(r['passed'] for r in results)}/{len(results)}"
                )
        return lines

    @classmethod
    def timing(cls, runs: list[dict[str, Any]]) -> list[str]:
        """The time a whole task takes, split into model and tools."""
        results = [r for run in runs for r in run["results"]]
        seconds = sorted(r["seconds"] for r in results if r.get("seconds") is not None)
        if not seconds:
            return []
        lines = [
            f"task time: median {statistics.median(seconds):.1f}s, "
            f"p90 {seconds[int(0.9 * (len(seconds) - 1))]:.1f}s"
        ]
        first = [r["first_token"] for r in results if r.get("first_token") is not None]
        if first:
            lines.append(f"first word: median {statistics.median(first):.1f}s")
        tools = [r["tool_seconds"] for r in results if "tool_seconds" in r]
        model = [r["model_seconds"] for r in results if "model_seconds" in r]
        if tools and model:
            lines.append(
                f"per task: model and the rest {statistics.mean(model):.1f}s, "
                f"tools {statistics.mean(tools):.1f}s (older runs left out)"
            )
        return lines

    @classmethod
    def compare(cls, before: list[dict[str, Any]], after: list[dict[str, Any]]) -> list[str]:
        """Task by task: what passed less often, what passed more often, what got slower."""
        old, new = cls.by_task(before), cls.by_task(after)
        worse, better, slower = [], [], []
        for name in sorted(set(old) & set(new)):
            was, now = Runs.rate(old[name]), Runs.rate(new[name])
            if now < was:
                worse.append(f"  {name:<30} {100 * was:.0f}% -> {100 * now:.0f}%")
            elif now > was:
                better.append(f"  {name:<30} {100 * was:.0f}% -> {100 * now:.0f}%")
            a = statistics.median(r["seconds"] for r in old[name])
            b = statistics.median(r["seconds"] for r in new[name])
            if b > 1.25 * a and b - a > 2:
                slower.append(f"  {name:<30} {a:.1f}s -> {b:.1f}s")
        lines = [f"WORSE ({len(worse)}):", *worse, f"BETTER ({len(better)}):", *better]
        lines += [f"SLOWER, 25% and 2 s or more ({len(slower)}):", *slower]
        return lines


class Cli:
    """The command line."""

    @classmethod
    def main(cls) -> None:
        parser = argparse.ArgumentParser(prog="python -m bench.status", description=__doc__)
        parser.add_argument("--model", default="", help="only runs of this model")
        parser.add_argument("--last", type=int, default=5, help="the newest N runs (default 5)")
        parser.add_argument("--held-out", action="store_true", help="the held-out tasks' runs")
        parser.add_argument(
            "--compare",
            nargs=2,
            metavar=("BEFORE", "AFTER"),
            help="file-name prefixes of two groups of runs (the timestamps in bench/results)",
        )
        args = parser.parse_args()
        if args.compare:
            before = Runs.select(args.compare[0], args.model, args.held_out)
            after = Runs.select(args.compare[1], args.model, args.held_out)
            if not before or not after:
                raise SystemExit("no saved runs match one of the prefixes")
            print(f"{len(before)} runs before, {len(after)} after\n")
            print("\n".join(Board.compare(before, after)))
            return
        runs = Runs.select(model=args.model, held_out=args.held_out)[-args.last :]
        if not runs:
            raise SystemExit("no saved runs: python -m bench --repeat 5")
        print("\n".join(Board.scoreboard(runs)))
        weak = Board.unreliable(runs)
        if weak:
            print("\nnot reliable:")
            print("\n".join(weak))
        print("\n" + "\n".join(Board.timing(runs)))


if __name__ == "__main__":
    Cli.main()
