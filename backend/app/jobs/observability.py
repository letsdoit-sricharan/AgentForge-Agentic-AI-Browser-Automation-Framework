"""A job's readable trace and the basic metrics over all jobs (M14).

``job_trace`` joins what the job store knows about one job into a timeline,
oldest first: its state changes (``job_transitions``) and its trace events
(``job_events``: steps, LLM calls, limits, runs), each with a sentence a
person can read, plus what it used against its limits.

``job_metrics`` sums every job: how many ended in each state, the success
rate of finished jobs, how long they ran, what their LLM calls used, and how
often a limit stopped one. Both are computed from the database, so they
survive restarts.
"""

from __future__ import annotations

from statistics import mean, median
from typing import Any, Iterable, Optional

from app.jobs import store as trace
from app.jobs.states import JobState
from app.jobs.store import Job, JobEvent, JobStore, JobUsage


def _seconds(value: Any) -> str:
    return f"{float(value):.1f} s" if isinstance(value, (int, float)) else ""


def describe(event: JobEvent) -> str:
    """One readable sentence for a trace event."""
    d, step = event.data, event.step or "?"
    kind = event.kind
    if kind == trace.RUN_STARTED:
        start = int(d.get("resume_from") or 0)
        return "Run started" + (f", resuming at step {start + 1}" if start else "") + "."
    if kind == trace.RUN_ENDED:
        return f"Run ended after {_seconds(d.get('seconds'))}."
    if kind == trace.STEP_STARTED:
        return f"Step '{step}' started."
    if kind == trace.STEP_SUCCEEDED:
        took = _seconds(d.get("seconds"))
        return f"Step '{step}' succeeded" + (f" in {took}" if took else "") + "."
    if kind == trace.STEP_FAILED:
        return f"Step '{step}' failed: {event.message or 'no reason given'}"
    if kind == trace.STEP_SKIPPED:
        return f"Step '{step}' skipped: it already took effect for this job."
    if kind == trace.CHECKPOINT:
        return f"Progress saved after step '{step}'."
    if kind == trace.NEEDS_INPUT:
        return f"Step '{step}' needs an answer: {event.message or ''}".rstrip(": ")
    if kind == trace.RECOVERY:
        return f"Recovery {d.get('outcome', '')} at step '{step}': {event.message or ''}".rstrip(": ")
    if kind == trace.WORKFLOW_ENDED:
        return f"Workflow {d.get('outcome', 'ended')}: {event.message or ''}".rstrip(": ")
    if kind == trace.LLM_CALL:
        who = "/".join(x for x in (d.get("provider"), d.get("model")) if x) or "LLM"
        text = f"LLM call to {who}: {d.get('tokens', 0)} tokens, ${float(d.get('cost_usd') or 0):.4f}"
        return text + (f", failed ({d['error']})." if d.get("error") else ".")
    if kind == trace.LLM_REFUSED:
        return f"LLM call refused: {event.message}"
    if kind == trace.LIMIT_REACHED:
        return f"Limit reached: {event.message}"
    return event.message or kind


def _limits(settings: Any, used: JobUsage) -> dict[str, Any]:
    return {
        "run_seconds": {"used": round(used.run_seconds, 3), "max": float(settings.JOB_MAX_RUN_SECONDS)},
        "llm_calls": {"used": used.llm_calls, "max": int(settings.LLM_JOB_MAX_CALLS)},
        "llm_tokens": {"used": used.llm_tokens, "max": int(settings.LLM_JOB_MAX_TOKENS)},
        "llm_cost_usd": {
            "used": round(used.llm_cost_usd, 6),
            "max": float(settings.LLM_JOB_MAX_COST_USD),
        },
        "ticket_price": {"max": float(settings.MAX_TICKET_PRICE)},
    }


def job_trace(store: JobStore, job: Job, settings: Any = None) -> dict[str, Any]:
    if settings is None:
        from app.core.config import settings
    used = store.usage(job.id)
    entries: list[dict[str, Any]] = []
    for t in store.transitions(job.id):
        came = f"{t.from_state.value} -> " if t.from_state else ""
        entries.append(
            {
                "at": t.at,
                "kind": "state",
                "step": None,
                "text": f"{came}{t.to_state.value}" + (f": {t.reason}" if t.reason else ""),
                "data": {"from": t.from_state.value if t.from_state else None, "to": t.to_state.value},
            }
        )
    for e in store.events(job.id):
        entries.append(
            {"at": e.at, "kind": e.kind, "step": e.step, "text": describe(e), "data": e.data}
        )
    entries.sort(key=lambda x: x["at"].timestamp() if x["at"] else 0.0)  # stable: ties keep order
    for entry in entries:
        entry["at"] = entry["at"].isoformat() if entry["at"] else None
    return {
        "job_id": job.id,
        "plugin": job.plugin,
        "workflow": job.workflow,
        "state": job.state.value,
        "dry_run": job.dry_run,
        "approved": job.approved,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
        "errors": list(job.errors),
        "usage": used.to_dict(),
        "limits": _limits(settings, used),
        "timeline": entries,
    }


def _summary(values: list[float]) -> Optional[dict[str, float]]:
    if not values:
        return None
    ordered = sorted(values)
    p95 = ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))]
    return {
        "mean": round(mean(ordered), 3),
        "median": round(median(ordered), 3),
        "p95": round(p95, 3),
        "max": round(ordered[-1], 3),
    }


def _group(jobs: Iterable[Job], usage: dict[str, JobUsage]) -> dict[str, Any]:
    jobs = list(jobs)
    by_state = {state.value: 0 for state in JobState}
    for job in jobs:
        by_state[job.state.value] += 1
    finished = [j for j in jobs if j.state.is_final]
    completed = sum(1 for j in finished if j.state is JobState.COMPLETED)
    llm = JobUsage()
    for job in jobs:
        llm.llm_calls += usage.get(job.id, JobUsage()).llm_calls
        llm.llm_tokens += usage.get(job.id, JobUsage()).llm_tokens
        llm.llm_cost_usd += usage.get(job.id, JobUsage()).llm_cost_usd
    return {
        "jobs": len(jobs),
        "by_state": by_state,
        "finished": len(finished),
        "success_rate": round(completed / len(finished), 4) if finished else None,
        "run_seconds": _summary([usage.get(j.id, JobUsage()).run_seconds for j in finished]),
        "llm": {
            "calls": llm.llm_calls,
            "tokens": llm.llm_tokens,
            "cost_usd": round(llm.llm_cost_usd, 6),
        },
    }


def job_metrics(store: JobStore, owner: str | None = None) -> dict[str, Any]:
    """Success rate, durations and LLM use over every job (only ``owner``'s
    when given), overall and per workflow."""
    jobs = store.list_jobs(owner=owner)
    ids = None if owner is None else [j.id for j in jobs]
    usage = store.usage_by_job(ids)
    groups: dict[str, list[Job]] = {}
    for job in jobs:
        groups.setdefault(f"{job.plugin}/{job.workflow}", []).append(job)
    return {
        **_group(jobs, usage),
        "limits_reached": store.count_events(trace.LIMIT_REACHED, ids),
        "llm_refused": store.count_events(trace.LLM_REFUSED, ids),
        "by_workflow": {name: _group(group, usage) for name, group in sorted(groups.items())},
    }
