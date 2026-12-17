"""``python -m bench``: run SiaBench against a fresh Sia server and print the scores."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from bench.runner import BenchServer, Report, Runner
from bench.tasks import TaskSet


class Cli:
    """The command line."""

    @classmethod
    def main(cls) -> None:
        parser = argparse.ArgumentParser(prog="python -m bench", description=__doc__)
        parser.add_argument(
            "--model", default="ollama:qwen3:8b", help="provider:model (default %(default)s)"
        )
        parser.add_argument(
            "--area", action="append", help="only this area (email, teams, linkedin, notion, ...)"
        )
        parser.add_argument("--category", action="append", help="only this category")
        parser.add_argument("--only", help="only these task ids, comma separated")
        parser.add_argument("--limit", type=int, help="run at most this many tasks")
        parser.add_argument(
            "--offline", action="store_true", help="skip tasks that need the internet"
        )
        parser.add_argument(
            "--held-out",
            action="store_true",
            help="run the held-out tasks (never used to tune anything), not the ordinary ones",
        )
        parser.add_argument(
            "--repeat", type=int, default=1, help="run the whole set this many times (default 1)"
        )
        parser.add_argument("--list", action="store_true", help="list the tasks and exit")
        parser.add_argument(
            "--out", help="where to save the results (default bench/results/<time>.json)"
        )
        args = parser.parse_args()

        tasks = [t for t in TaskSet.all() if t.held_out == args.held_out]
        if args.area:
            tasks = [t for t in tasks if t.area in args.area]
        if args.category:
            tasks = [t for t in tasks if t.category in args.category]
        if args.only:
            wanted = set(args.only.split(","))
            tasks = [t for t in tasks if t.id in wanted]
        if args.offline:
            tasks = [t for t in tasks if not t.network]
        if args.limit:
            tasks = tasks[: args.limit]
        if args.list:
            for task in tasks:
                print(f"{task.id:<30} {task.area:<9} {task.category}")
            print(f"{len(tasks)} tasks")
            return

        stamp = time.strftime("%Y%m%d-%H%M%S")
        server = BenchServer(args.model)
        print(f"starting a server on port {server.port} with {args.model} ...", flush=True)
        server.start()
        try:
            for run in range(args.repeat):
                suffix = f"-{run + 1}" if args.repeat > 1 else ""
                out = (
                    Path(args.out)
                    if args.out and args.repeat == 1
                    else Path(__file__).parent / "results" / f"{stamp}{suffix}.json"
                )
                out.parent.mkdir(parents=True, exist_ok=True)

                def save(results: list, out: Path = out) -> None:
                    document = {"model": args.model, "held_out": args.held_out}
                    document["results"] = [r.to_json() for r in results]
                    out.write_text(json.dumps(document, indent=1))

                results = Runner(server, lambda line: print(line, flush=True)).run(tasks, save)
                print(Report.text(results, args.model))
                print(f"\nresults saved to {out}")
        finally:
            server.stop()


if __name__ == "__main__":
    Cli.main()
