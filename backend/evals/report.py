"""Numbers from scenario results, and the report (Markdown and JSON).

Per mode: success rate overall and by category; clarification accuracy (the
agent asked exactly the questions a correct agent asks, no more, no fewer);
user messages, workflow steps and recoveries per scenario; LLM calls,
tokens and cost; and time (mean, median, 95th percentile). With two modes,
a side-by-side comparison and the scenarios whose outcome differs.
"""

from __future__ import annotations

import json
import statistics
from pathlib import Path
from typing import Any, Iterable, Optional

from evals.model import CATEGORIES, ScenarioResult


def _rate(hits: int, total: int) -> Optional[float]:
    return round(hits / total, 3) if total else None


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round(0.95 * len(ordered)) - 1))]


def summarize(results: Iterable[ScenarioResult]) -> dict[str, Any]:
    results = list(results)
    n = len(results)
    if not n:
        return {"scenarios": 0}
    seconds = [r.seconds for r in results]
    by_category = {}
    for category in CATEGORIES:
        group = [r for r in results if r.category == category]
        if group:
            by_category[category] = {
                "scenarios": len(group),
                "passed": sum(r.passed for r in group),
                "success_rate": _rate(sum(r.passed for r in group), len(group)),
            }
    return {
        "scenarios": n,
        "passed": sum(r.passed for r in results),
        "success_rate": _rate(sum(r.passed for r in results), n),
        "clarification_accuracy": _rate(sum(r.clarification_ok for r in results), n),
        "by_category": by_category,
        "per_scenario": {
            "user_messages": round(statistics.fmean(r.turns for r in results), 2),
            "steps": round(statistics.fmean(r.steps for r in results), 2),
            "recoveries": round(statistics.fmean(r.recoveries for r in results), 2),
            "llm_calls": round(statistics.fmean(r.llm_calls for r in results), 2),
        },
        "llm": {
            "calls": sum(r.llm_calls for r in results),
            "tokens": sum(r.llm_tokens for r in results),
            "cost_usd": round(sum(r.llm_cost_usd for r in results), 6),
            "replay_misses": sum(r.replay_misses for r in results),
        },
        "seconds": {
            "total": round(sum(seconds), 1),
            "mean": round(statistics.fmean(seconds), 2),
            "median": round(statistics.median(seconds), 2),
            "p95": round(_p95(seconds), 2),
        },
    }


def _pct(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value * 100:.0f}%"


def render(runs: dict[str, list[ScenarioResult]], *, title: str, notes: list[str]) -> str:
    """The Markdown report for one or two modes ("rules", "hybrid")."""
    summaries = {mode: summarize(results) for mode, results in runs.items()}
    modes = list(runs)
    lines = [f"# {title}", ""]
    lines += [f"- {note}" for note in notes]
    lines += ["", "## Summary", "", "| | " + " | ".join(modes) + " |", "|---|" + "---|" * len(modes)]

    def row(label: str, cell) -> None:
        lines.append(f"| {label} | " + " | ".join(cell(summaries[m]) for m in modes) + " |")

    row("Scenarios", lambda s: str(s["scenarios"]))
    row("Success rate", lambda s: f"{_pct(s['success_rate'])} ({s['passed']}/{s['scenarios']})")
    row("Clarification accuracy", lambda s: _pct(s["clarification_accuracy"]))
    row("User messages / scenario", lambda s: str(s["per_scenario"]["user_messages"]))
    row("Workflow steps / scenario", lambda s: str(s["per_scenario"]["steps"]))
    row("Recoveries / scenario", lambda s: str(s["per_scenario"]["recoveries"]))
    row("LLM calls (total)", lambda s: str(s["llm"]["calls"]))
    row("LLM calls / scenario", lambda s: str(s["per_scenario"]["llm_calls"]))
    row("LLM tokens (total)", lambda s: str(s["llm"]["tokens"]))
    row("LLM cost (USD)", lambda s: f"${s['llm']['cost_usd']:.4f}")
    if any(s["llm"]["replay_misses"] for s in summaries.values()):
        row("Replay misses", lambda s: str(s["llm"]["replay_misses"]))
    row("Time / scenario (mean)", lambda s: f"{s['seconds']['mean']} s")
    row("Time / scenario (median)", lambda s: f"{s['seconds']['median']} s")
    row("Time / scenario (p95)", lambda s: f"{s['seconds']['p95']} s")
    row("Time (total)", lambda s: f"{s['seconds']['total']} s")

    lines += ["", "## By category", "", "| Category | " + " | ".join(modes) + " |", "|---|" + "---|" * len(modes)]
    for category in CATEGORIES:
        cells = []
        for m in modes:
            c = summaries[m]["by_category"].get(category)
            cells.append("" if c is None else f"{_pct(c['success_rate'])} ({c['passed']}/{c['scenarios']})")
        if any(cells):
            lines.append(f"| {category} | " + " | ".join(cells) + " |")

    if len(modes) == 2:
        first, second = (dict((r.id, r) for r in runs[m]) for m in modes)
        changed = [i for i in first if i in second and first[i].passed != second[i].passed]
        lines += ["", f"## Outcome differs ({modes[0]} vs {modes[1]})", ""]
        if not changed:
            lines.append("None.")
        for i in changed:
            a, b = first[i], second[i]
            lines.append(f"- **{i}**: {modes[0]} {'pass' if a.passed else 'fail'}, "
                         f"{modes[1]} {'pass' if b.passed else 'fail'}")

    for mode in modes:
        lines += ["", f"## Scenarios ({mode})", "",
                  "| Scenario | Result | Stage | Asked | Steps | LLM calls | Time | Problems |",
                  "|---|---|---|---|---|---|---|---|"]
        for r in runs[mode]:
            problems = "; ".join(r.problems).replace("|", "\\|")
            asked = ", ".join(r.asked) or "-"
            lines.append(
                f"| {r.id} | {'pass' if r.passed else '**fail**'} | {r.stage} | {asked} | "
                f"{r.steps} | {r.llm_calls} | {r.seconds} s | {problems} |"
            )
    return "\n".join(lines) + "\n"


def write(out_dir: Path, runs: dict[str, list[ScenarioResult]], *, title: str, notes: list[str]) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "results.json").write_text(json.dumps({
        "notes": notes,
        "summary": {mode: summarize(results) for mode, results in runs.items()},
        "results": {mode: [r.to_dict() for r in results] for mode, results in runs.items()},
    }, indent=1, ensure_ascii=False) + "\n", "utf-8")
    report = out_dir / "report.md"
    report.write_text(render(runs, title=title, notes=notes), "utf-8")
    return report
