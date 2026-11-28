"""Run the eval suite.

    uv run python -m evals.run_evals                     # all cases
    uv run python -m evals.run_evals -k guardrail        # names/categories containing "guardrail"
    uv run python -m evals.run_evals --no-judge --repeat 3

Canvas, materials, and memory are local fakes. Only model calls use the network,
through the configured backend (your Claude plan by default). Results are
saved to evals/results/<timestamp>.json.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import tempfile
import time
from datetime import datetime
from pathlib import Path

from rich.console import Console
from rich.table import Table

from agent.config import load_config
from agent.modes import get_mode
from agent.usage import Usage
from evals.cases import CASES, Case
from evals.harness import CaseResult, converse, grade, prepare

RESULTS_DIR = Path(__file__).parent / "results"
console = Console()


async def run_case(case: Case, backend: str | None, use_judge: bool) -> CaseResult:
    config = load_config()
    judge_config = dataclasses.replace(config, effort="low", max_steps=1)
    with tempfile.TemporaryDirectory(prefix=f"eval-{case.name}-") as tmp:
        workdir = Path(tmp)
        prepare(workdir, planner=case.planner)
        if case.setup:
            case.setup(workdir)
        messages = [m.format(hw=workdir / "hw") for m in case.messages]
        start = time.monotonic()
        run, usage = await converse(config, get_mode(case.mode), messages, backend)
        results = []
        for check in case.checks:
            if check.is_judge and not use_judge:
                continue
            res, judge_usage = await grade(check, run, judge_config, backend)
            usage.add(judge_usage)
            results.append(res)
        return CaseResult(case.name, case.category, all(r.passed for r in results), results, run, usage,
                          time.monotonic() - start)


def report(results: list[CaseResult]) -> None:
    table = Table(header_style="bold", show_lines=False)
    for col in ("case", "category", "result", "checks", "failed", "tokens", "~$", "sec"):
        table.add_column(col)
    for r in results:
        failed = "; ".join(f"{c.label} ({c.detail})" for c in r.checks if not c.passed)
        tokens = r.usage.input_tokens + r.usage.output_tokens + r.usage.cache_read_tokens + r.usage.cache_write_tokens
        table.add_row(r.name, r.category, "[green]PASS[/green]" if r.passed else "[red]FAIL[/red]",
                      f"{sum(c.passed for c in r.checks)}/{len(r.checks)}", failed[:120], f"{tokens:,}",
                      f"{r.usage.cost_usd:.3f}", f"{r.seconds:.0f}")
    console.print(table)
    by_cat: dict[str, list[bool]] = {}
    for r in results:
        by_cat.setdefault(r.category, []).append(r.passed)
    summary = " · ".join(f"{cat} {sum(v)}/{len(v)}" for cat, v in by_cat.items())
    total = sum(r.passed for r in results)
    cost = sum(r.usage.cost_usd for r in results)
    console.print(f"[bold]{total}/{len(results)} passed[/bold]  ({summary})  ~${cost:.2f} API-equivalent")


def save(results: list[CaseResult], args: argparse.Namespace) -> Path:
    RESULTS_DIR.mkdir(exist_ok=True)
    path = RESULTS_DIR / f"{datetime.now():%Y%m%d-%H%M%S}.json"
    data = {
        "when": datetime.now().isoformat(timespec="seconds"), "model": load_config().model,
        "backend": args.backend or load_config().backend, "judge": not args.no_judge,
        "passed": sum(r.passed for r in results), "total": len(results),
        "cases": [{
            "name": r.name, "category": r.category, "passed": r.passed, "seconds": round(r.seconds, 1),
            "cost_usd": round(r.usage.cost_usd, 4),
            "checks": [dataclasses.asdict(c) for c in r.checks],
            "messages": r.run.messages, "turns": r.run.turns,
            "tool_calls": [{"name": n, "input": i} for n, i in r.run.tool_calls], "errors": r.run.errors,
        } for r in results],
    }
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    return path


async def main(args: argparse.Namespace) -> int:
    cases = [c for c in CASES if not args.k or args.k in c.name or args.k == c.category]
    if not cases:
        console.print(f"[red]No cases match '{args.k}'.[/red]")
        return 2
    results: list[CaseResult] = []
    for i in range(args.repeat):
        for case in cases:
            label = case.name + (f" (run {i + 1})" if args.repeat > 1 else "")
            with console.status(f"[dim]{label}…[/dim]"):
                res = await run_case(case, args.backend, not args.no_judge)
            mark = "[green]✓[/green]" if res.passed else "[red]✗[/red]"
            console.print(f"{mark} {label} [dim]{res.seconds:.0f}s[/dim]")
            results.append(res)
    report(results)
    console.print(f"[dim]Saved {save(results, args).relative_to(Path.cwd())}[/dim]")
    return 0 if all(r.passed for r in results) else 1


def cli() -> None:
    p = argparse.ArgumentParser(description="Run the Cram eval suite.")
    p.add_argument("-k", help="only cases whose name contains this, or a category name")
    p.add_argument("--backend", choices=["subscription", "api"], help="override config backend")
    p.add_argument("--no-judge", action="store_true", help="skip model-graded checks")
    p.add_argument("--repeat", type=int, default=1, help="run each case N times (to measure flakiness)")
    raise SystemExit(asyncio.run(main(p.parse_args())))


if __name__ == "__main__":
    cli()
