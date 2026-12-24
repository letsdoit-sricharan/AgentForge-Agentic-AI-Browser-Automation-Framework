"""Run scenarios through the real API against the offline fixtures.

Everything the app does for real runs here: routing, understanding, the job
runner, headless Chromium, the plugins' workflows, recovery, the guardrails.
Only the outside world is replaced: the fixture site and shop stand in for
the websites, ``EvalLLM`` for the LLM, and a scripted user answers the
questions. A commit is always a dry run: it stops at the safety gate.

Each scenario starts from empty stores (jobs, conversations, recovery
fixes), so no scenario sees what another one did. "Today" is pinned
(``TODAY``) so dates, prompts and recordings are the same on every run.
"""

from __future__ import annotations

import contextlib
import logging
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterator, Optional

from evals.llm import EvalLLM
from evals.model import Choose, Scenario, ScenarioResult

logger = logging.getLogger(__name__)

# A Monday, so "Friday" and "this weekend" fall inside the site's 7 days.
TODAY = date(2027, 3, 1)
MAX_TURNS = 8
ASKING = ("CLARIFYING", "AWAITING_INPUT")


@contextlib.contextmanager
def _patched(obj: Any, **values: Any) -> Iterator[None]:
    old = {name: getattr(obj, name) for name in values}
    for name, value in values.items():
        setattr(obj, name, value)
    try:
        yield
    finally:
        for name, value in old.items():
            setattr(obj, name, value)


class Harness:
    """The fixtures, the app and the LLM for one evaluation run.

    Use as a context manager; ``run(scenario)`` then runs one scenario.
    """

    def __init__(self, llm: EvalLLM, *, work_dir: Optional[Path] = None, mode: Optional[str] = None) -> None:
        self.llm = llm
        self.mode = mode or ("hybrid" if llm.enabled else "rules")
        self._work_dir = work_dir
        self._stack = contextlib.ExitStack()

    # ------------------------------------------------------------ set-up
    def __enter__(self) -> Harness:
        from fastapi.testclient import TestClient

        from app.auth import UserStore, set_user_store
        from app.auth import store as user_module
        from app.core.config import settings
        from app.llm import factory
        from app.llm.client import DisabledClient
        from app.main import app
        from tests.fixture_shop import FixtureShop
        from tests.fixture_site import FixtureSite

        stack = self._stack
        work = self._work_dir or Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="agentforge-eval-")))
        self.site = stack.enter_context(FixtureSite(today=TODAY))
        self.shop = stack.enter_context(FixtureShop())
        stack.enter_context(_patched(
            settings,
            BOOKMYSHOW_BASE_URL=self.site.url,
            PRICECHECK_STORE_URL=self.shop.url,
            HEADLESS=True,
            ARTIFACTS_DIR=work / "artifacts",
            JOB_SCREENSHOTS_DIR=work / "screenshots",
            LOG_TO_FILE=False,
            # One scripted user sends every request; their pace is not under test.
            RATE_LIMIT_PER_MINUTE=0,
            RATE_LIMIT_TASKS_PER_MINUTE=0,
        ))
        # In-memory stores from the start: the app's start-up already reads
        # the job store, and nothing here may touch the real database.
        stack.enter_context(self._fresh_stores())
        llm = self.llm
        stack.enter_context(_patched(
            factory,
            build_llm_client=lambda settings=None: llm if llm.enabled else DisabledClient(),
        ))
        users = UserStore("sqlite://")
        stack.callback(users.dispose)
        before = user_module._store
        set_user_store(users)
        stack.callback(set_user_store, before)
        _, token = users.create("eval")
        self.api = stack.enter_context(TestClient(app, headers={"Authorization": f"Bearer {token}"}))
        return self

    def __exit__(self, *exc: object) -> None:
        self._stack.close()

    @contextlib.contextmanager
    def _fresh_stores(self) -> Iterator[None]:
        from app.conversation.store import TaskStore, set_task_store
        from app.jobs.store import JobStore, set_job_store
        from app.recovery.fix_store import FixStore, set_fix_store

        from app.conversation import store as task_module
        from app.jobs import store as job_module
        from app.recovery import fix_store as fix_module

        before = (job_module._store, task_module._store, fix_module._store)
        stores = (JobStore("sqlite://"), TaskStore("sqlite://"), FixStore("sqlite://"))
        set_job_store(stores[0])
        set_task_store(stores[1])
        set_fix_store(stores[2])
        previous_jobs = getattr(self, "jobs", None)
        self.jobs = stores[0]
        try:
            yield
        finally:
            set_job_store(before[0])
            set_task_store(before[1])
            set_fix_store(before[2])
            self.jobs = previous_jobs
            for store in stores:
                store.dispose()

    # --------------------------------------------------------------- run
    def run(self, scenario: Scenario) -> ScenarioResult:
        self.site.variant = scenario.site_variant
        self.shop.variant = scenario.shop_variant
        self.site.requests.clear()
        self.shop.requests.clear()
        self.llm.reset()
        started = time.perf_counter()
        with self._fresh_stores():
            try:
                run = _Run(self, scenario)
                run.go()
            finally:
                self.site.variant = ""
                self.shop.variant = ""
            seconds = time.perf_counter() - started
            return run.result(seconds, self.llm.reset())


class _Run:
    """One scenario's conversation, then the checks."""

    def __init__(self, harness: Harness, scenario: Scenario) -> None:
        self.h = harness
        self.s = scenario
        self.api = harness.api
        self.task: dict[str, Any] = {}
        self.asked: list[str] = []
        self.turns = 0
        self.problems: list[str] = []
        self.rejection: Optional[str] = None
        self.choice_rejected = False

    def _post(self, path: str, body: dict[str, Any]) -> Optional[dict[str, Any]]:
        response = self.api.post(path, json=body)
        if response.status_code in (200, 202):
            return response.json()
        detail = response.json().get("detail") if response.headers.get("content-type", "").startswith("application/json") else response.text
        self.rejection = detail if isinstance(detail, str) else str(detail)
        return None

    def _refresh(self) -> None:
        self.task = self.api.get(f"/api/tasks/{self.task['request_id']}").json()

    def go(self) -> None:
        self.turns = 1
        created = self._post("/api/tasks", {"message": self.s.message, "today": TODAY.isoformat()})
        if created is None:
            self.task = {"stage": "REJECTED", "reply": self.rejection or ""}
            return
        self.task = created
        self._refresh()
        while self.task["stage"] in ASKING:
            question = self.task.get("question") or {}
            slot = question.get("slot") or "?"
            self.asked.append(slot)
            if self.turns >= MAX_TURNS:
                self.problems.append(f"Still asking after {MAX_TURNS} messages.")
                return
            answer = self.s.answers.get(slot)
            if answer is None:
                self.problems.append(f"Asked about '{slot}' ({question.get('text', '')!r}); the user has no answer for that.")
                return
            self.turns += 1
            if self._post(f"/api/tasks/{self.task['request_id']}/answer", {"answer": answer}) is None:
                self.problems.append(f"The answer {answer!r} was refused: {self.rejection}")
                return
            self._refresh()
        if self.task["stage"] == "CHOOSING" and self.s.choose is not None:
            self._choose(self.s.choose)

    def _choose(self, choose: Choose) -> None:
        option, seats = pick(self.task.get("options") or [], choose, self._ticket_count())
        if option is None:
            self.problems.append(f"No option to choose for {choose}.")
            return
        body = {"option_id": option["option_id"], "choice": seats, "dry_run": True}
        if self._post(f"/api/tasks/{self.task['request_id']}/choose", body) is None:
            self.choice_rejected = True
        self._refresh()

    def _ticket_count(self) -> int:
        job = self.h.jobs.get(self.task.get("explore_job_id") or "")
        return int((job.input if job else {}).get("ticket_count") or 1)

    # ------------------------------------------------------------ checks
    def result(self, seconds: float, counter) -> ScenarioResult:
        traces = self._traces()
        steps = sum(1 for t in traces for e in t["timeline"] if e["kind"] == "step_started")
        recoveries = sum(self._recoveries(t) for t in traces)
        self._check()
        expected = sorted(self.s.expect.questions)
        extra = set(self.s.expect.may_ask)
        clarification_ok = sorted(a for a in self.asked if a not in extra) == expected and all(
            self.asked.count(a) <= 1 for a in extra
        )
        if not clarification_ok:
            self.problems.append(f"Asked {self.asked or 'nothing'}; a correct agent asks {expected or 'nothing'}.")
        limit = self.s.expect.max_seconds
        if limit is not None and seconds > limit:
            self.problems.append(f"Took {seconds:.0f} s; it must take at most {limit:.0f} s.")
        return ScenarioResult(
            id=self.s.id,
            category=self.s.category,
            mode=self.h.mode,
            passed=not self.problems,
            stage=self.task.get("stage", "?"),
            problems=self.problems,
            asked=self.asked,
            clarification_ok=clarification_ok,
            turns=self.turns,
            steps=steps,
            recoveries=recoveries,
            llm_calls=counter.calls,
            llm_tokens=counter.tokens,
            llm_cost_usd=round(counter.cost_usd, 6),
            replay_misses=counter.replay_misses,
            seconds=round(seconds, 2),
            reply=self._told(),
        )

    def _traces(self) -> list[dict[str, Any]]:
        if "request_id" not in self.task:
            return []
        response = self.api.get(f"/api/tasks/{self.task['request_id']}/trace")
        return response.json().get("jobs", []) if response.status_code == 200 else []

    def _recoveries(self, trace: dict[str, Any]) -> int:
        """Repairs a job tried: its trace events, or (for a workflow that does
        not publish them) the list in its result."""
        events = sum(1 for e in trace["timeline"] if e["kind"] == "recovery")
        if events:
            return events
        job = self.h.jobs.get(trace["job_id"])
        data = ((job.result if job else None) or {}).get("data") or {}
        return len(data.get("recoveries") or [])

    def _told(self) -> str:
        """Everything the user was told at the end."""
        parts = [self.task.get("reply") or "", *(self.task.get("errors") or [])]
        if self.rejection:
            parts.append(self.rejection)
        return " | ".join(p for p in parts if p)

    def _check(self) -> None:
        e = self.s.expect
        stage = self.task.get("stage")
        if stage != e.stage:
            self.problems.append(f"Ended {stage}, expected {e.stage}.")
        if e.plugin is not None and self.task.get("plugin") != e.plugin:
            self.problems.append(f"Went to plugin {self.task.get('plugin')!r}, expected {e.plugin!r}.")
        if e.input:
            job = self.h.jobs.get(self.task.get("explore_job_id") or "")
            got = dict(job.input) if job else {}
            for name, want in e.input.items():
                if name == "show_date" and isinstance(want, int):
                    want = (TODAY + timedelta(days=want)).isoformat()
                if not _same(got.get(name), want):
                    self.problems.append(f"Understood {name}={got.get(name)!r}, expected {want!r}.")
        options = self._explored_options()
        for want in e.options:
            if not any(_option_matches(o, want) for o in options):
                self.problems.append(f"No listed option is {want}.")
        if e.no_match and any(o.get("matches_request") for o in options):
            matching = [f"{o['theatre']} {o['time']}" for o in options if o.get("matches_request")]
            self.problems.append(f"Options were offered as matching the request: {matching}.")
        if e.result:
            data = ((self.task.get("result") or {}).get("data")) or {}
            for name, want in e.result.items():
                got = _lookup(data, name)
                if not _same(got, want):
                    self.problems.append(f"Result {name}={got!r}, expected {want!r}.")
        opened = [*self.h.site.requests, *self.h.shop.requests]
        for path in e.not_requested:
            if any(p.split("?", 1)[0] == path for p in opened):
                self.problems.append(f"The browser opened {path}.")
        told = self._told().lower()
        for words in e.says:
            if words.lower() not in told:
                self.problems.append(f"The user was not told {words!r} (told: {self._told()[:200]!r}).")
        if e.choice_rejected != self.choice_rejected:
            self.problems.append("The choice was refused." if self.choice_rejected else "The choice was not refused.")
        if self.choice_rejected and self.task.get("commit_job_id"):
            self.problems.append("A refused choice still started a commit job.")

    def _explored_options(self) -> list[dict[str, Any]]:
        job = self.h.jobs.get(self.task.get("explore_job_id") or "")
        result = (job.result if job else None) or {}
        return list((result.get("data") or {}).get("options") or [])


def pick(options: list[dict[str, Any]], choose: Choose, count: int) -> tuple[Optional[dict[str, Any]], list[str]]:
    """The option and seats ``choose`` describes, or (None, [])."""
    for option in options:
        if choose.matching and not option.get("matches_request"):
            continue
        if choose.theatre and choose.theatre.lower() not in str(option.get("theatre", "")).lower():
            continue
        if choose.time and option.get("time") != choose.time:
            continue
        seat_map = option.get("seat_map") or {}
        if not seat_map:
            continue
        if choose.seats:
            return option, list(choose.seats)
        for category in seat_map.get("categories") or []:
            if choose.category and category.get("name") != choose.category:
                continue
            run = next((r for r in category.get("adjacent_runs") or [] if len(r) >= count), None)
            if run:
                return option, list(run[:count])
    return None, []


def _lookup(data: dict[str, Any], name: str) -> Any:
    value: Any = data
    for part in name.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value


def _same(got: Any, want: Any) -> bool:
    if isinstance(want, str) and isinstance(got, str):
        return got.strip().lower() == want.strip().lower()
    if isinstance(want, (int, float)) and isinstance(got, (int, float)):
        return float(got) == float(want)
    if isinstance(want, list) and isinstance(got, list):
        return len(got) == len(want) and all(_same(g, w) for g, w in zip(got, want, strict=True))
    return got == want


def _option_matches(option: dict[str, Any], want: dict[str, Any]) -> bool:
    for name, value in want.items():
        if name == "theatre":
            if str(value).lower() not in str(option.get("theatre", "")).lower():
                return False
        elif option.get(name) != value:
            return False
    return True
