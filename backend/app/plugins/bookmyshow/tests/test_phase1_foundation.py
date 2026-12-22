"""
Deterministic Phase 1 tests for BookMyShow state, observation, grounded selection,
defect corrections, and payment boundary enforcement.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from app.agent.llm_monitor import RecoveryAction
from app.browser_engine.exceptions.browser_errors import RecoverableError
from app.planner.llm_extractor import LLMBookingExtractor
from app.plugin_framework.steps.step_result import StepResult
from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins import PluginRegistry
from app.plugins.bookmyshow.models.booking_request import BookingRequest
from app.plugins.bookmyshow.observation.collector import (
    BookMyShowObserver,
    classify_stage,
    interpret_probe,
)
from app.plugins.bookmyshow.pages.seat_page import SeatPage
from app.plugins.bookmyshow.pages.theatre_page import TheatrePage
from app.plugins.bookmyshow.selection.policy import (
    SelectionDecision,
    SelectionStatus,
    enumerate_showtime_candidates,
    enumerate_theatre_candidates,
    rank_showtime_candidates,
    resolve_candidate,
    select_seats,
    select_showtime,
    select_theatre,
)
from app.plugins.bookmyshow.selection.selector import SeatSelector, ShowtimeSelector
from app.plugins.bookmyshow.state.booking_state import (
    BrowserStage,
    Candidate,
    ExecutionStatus,
    Hardness,
    booking_state_from_request,
    constraints_from_request,
    ensure_booking_state,
)
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep
from app.plugins.bookmyshow.steps.choose_seats import ChooseSeatsStep
from app.plugins.bookmyshow.steps.choose_show import ChooseShowStep
from app.plugins.bookmyshow.steps.choose_theatre import ChooseTheatreStep
from app.plugins.bookmyshow.workflows.booking_workflow import BookingWorkflow
from app.plugins.interfaces import Plugin, PluginContext, PluginMetadata
from app.runtime.orchestrator.execution_orchestrator import ExecutionOrchestrator
from app.runtime.orchestrator.models import OrchestratedRequest


def _plugin_context() -> PluginContext:
    return PluginContext(
        runtime=None,
        actions=None,
        memory=None,
        configuration=None,
        logger=None,
    )


class FakePage:
    """Minimal mock of Browser Engine Page interface for deterministic tests."""

    def __init__(
        self,
        url: str = "https://in.bookmyshow.com/buytickets/coolie/movie-chennai",
        title: str = "BookMyShow",
        probe_sequence: list[dict[str, Any]] | None = None,
        click_return: bool = True,
        eval_handler: Any = None,
    ) -> None:
        self.url = url
        self._title = title
        self._probe_sequence = list(probe_sequence or [])
        self._click_return = click_return
        self._eval_handler = eval_handler
        self.evaluate_calls: list[tuple[str, Any]] = []
        self.screenshots: list[Any] = []
        self.js_bridge = self

    async def title(self) -> str:
        return self._title

    async def screenshot(self, options: Any) -> Any:
        self.screenshots.append(options)
        return getattr(options, "path", None)

    def locator(self, selector: str) -> Any:
        class _DummyLocator:
            def first(self_inner) -> Any:
                return self_inner

            async def is_visible(self_inner) -> bool:
                return False

            async def click(self_inner, force: bool = False) -> None:
                return None

        return _DummyLocator()

    async def evaluate(self, script: str, argument: Any = None) -> Any:
        self.evaluate_calls.append((script, argument))
        if self._eval_handler is not None:
            return self._eval_handler(script, argument)
        if isinstance(argument, str) and (
            argument.startswith("showtime-")
            or argument.startswith("seat-")
            or argument.startswith("date-")
            or argument.startswith("theatre-")
        ):
            return self._click_return
        if self._probe_sequence:
            return self._probe_sequence.pop(0)
        return {}


def _showtime_probe(
    *,
    showtimes: list[dict[str, Any]] | None = None,
    theatres: list[dict[str, Any]] | None = None,
    dialogs: list[dict[str, Any]] | None = None,
    url: str = "https://in.bookmyshow.com/buytickets/coolie-chennai/movie-chn-ET001",
    city: str | None = "Chennai",
    movie: str | None = "Coolie",
) -> dict[str, Any]:
    items = showtimes if showtimes is not None else []
    return {
        "url": url,
        "title": "Coolie Showtimes",
        "observed_city": city,
        "observed_movie": movie,
        "landmarks": {"showtime_count": len(items)},
        "theatres": theatres or [],
        "showtimes": items,
        "dialogs": dialogs or [],
    }


def _seat_probe(
    *,
    seats: list[dict[str, Any]] | None = None,
    anonymous_seat_count: int = 0,
    selected_dom_indexes: list[str] | None = None,
    dialogs: list[dict[str, Any]] | None = None,
    url: str = "https://in.bookmyshow.com/seat-layout/coolie",
) -> dict[str, Any]:
    return {
        "url": url,
        "title": "Select Seats",
        "landmarks": {"seat_canvas": True},
        "seats": seats if seats is not None else [],
        "anonymous_seat_count": anonymous_seat_count,
        "selected_dom_indexes": selected_dom_indexes or [],
        "dialogs": dialogs or [],
    }


# ---------------------------------------------------------------------------
# 1. Orchestration & Step Return Value Propagation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_orchestrator_propagates_workflow_failure_and_skips_retry_after_consequential_action() -> None:
    class FailingWorkflow:
        def __init__(self, fail_mode: str = "result") -> None:
            self.calls = 0
            self.fail_mode = fail_mode

        async def execute(self, context: WorkflowContext) -> Any:
            self.calls += 1
            if self.fail_mode == "result":
                from app.plugin_framework.workflow.workflow_result import WorkflowResult

                return WorkflowResult(
                    success=False,
                    message="Postcondition unmet",
                    error=RuntimeError("boom"),
                )
            if self.fail_mode == "dict_status":
                return {"status": "failed", "error": "dict failure"}
            if self.fail_mode == "recoverable_after_consequential":
                context.state["consequential_action_taken"] = True
                raise RecoverableError("transient network hiccup after click")
            return None

    def _make_orchestrator(workflow: Any) -> ExecutionOrchestrator:
        class _Plugin(Plugin):
            def __init__(self) -> None:
                self._meta = PluginMetadata(
                    name="bookmyshow",
                    version="1.0.0",
                    description="test",
                    author="test",
                    capabilities=("booking",),
                )
                self.workflows = {"booking_workflow": workflow}

            @property
            def metadata(self) -> PluginMetadata:
                return self._meta

            def initialize(self, context: PluginContext) -> None:
                pass

            async def execute(self, context: WorkflowContext) -> Any:
                return await workflow.execute(context)

            def shutdown(self) -> None:
                pass

        registry = PluginRegistry()
        registry.register(_Plugin())
        manager = type("PM", (), {"registry": registry, "get_plugin": lambda s, n: registry.get(n)})()
        return ExecutionOrchestrator(manager)

    session = type("S", (), {})()
    page = FakePage()

    # WorkflowResult(success=False) -> OrchestratedResult(success=False)
    orch1 = _make_orchestrator(FailingWorkflow("result"))
    res1 = await orch1.execute(
        OrchestratedRequest(plugin_name="bookmyshow", workflow_name="booking_workflow"),
        session,
        page,
        _plugin_context(),
    )
    assert res1.success is False
    assert "Postcondition unmet" in res1.errors
    assert isinstance(res1.output.get("error"), str)

    # dict status="failed" -> OrchestratedResult(success=False)
    orch2 = _make_orchestrator(FailingWorkflow("dict_status"))
    res2 = await orch2.execute(
        OrchestratedRequest(plugin_name="bookmyshow", workflow_name="booking_workflow"),
        session,
        page,
        _plugin_context(),
    )
    assert res2.success is False
    assert "dict failure" in res2.errors

    # None -> OrchestratedResult(success=False)
    orch3 = _make_orchestrator(FailingWorkflow("none"))
    res3 = await orch3.execute(
        OrchestratedRequest(plugin_name="bookmyshow", workflow_name="booking_workflow"),
        session,
        page,
        _plugin_context(),
    )
    assert res3.success is False

    # RecoverableError after consequential_action_taken=True must NOT retry workflow
    wf_conseq = FailingWorkflow("recoverable_after_consequential")
    orch4 = _make_orchestrator(wf_conseq)
    res4 = await orch4.execute(
        OrchestratedRequest(plugin_name="bookmyshow", workflow_name="booking_workflow"),
        session,
        page,
        _plugin_context(),
    )
    assert res4.success is False
    assert wf_conseq.calls == 1


@pytest.mark.asyncio
async def test_base_step_handles_method_success_message_and_false_return() -> None:
    class MethodSuccessStep(BaseBookMyShowStep):
        @property
        def name(self) -> str:
            return "method_success"

        def success_message(self) -> str:
            return "Callable success message resolved."

        async def perform(self, context: WorkflowContext) -> bool:
            return True

    class FalseOutcomeStep(BaseBookMyShowStep):
        @property
        def name(self) -> str:
            return "false_outcome"

        @property
        def success_message(self) -> str:
            return "Should not appear"

        async def perform(self, context: WorkflowContext) -> bool:
            return False

    class ExplicitStepResultStep(BaseBookMyShowStep):
        @property
        def name(self) -> str:
            return "explicit_result"

        @property
        def success_message(self) -> str:
            return "Fallback"

        async def perform(self, context: WorkflowContext) -> StepResult:
            return StepResult(success=True, message="Explicit message", data={"k": "v"})

    ctx = WorkflowContext(plugin_context=_plugin_context(), page=FakePage(), session=object())

    r1 = await MethodSuccessStep().execute(ctx)
    assert r1.success is True
    assert r1.message == "Callable success message resolved."

    r2 = await FalseOutcomeStep().execute(ctx)
    assert r2.success is False
    assert "postcondition" in r2.message.lower()

    r3 = await ExplicitStepResultStep().execute(ctx)
    assert r3.success is True
    assert r3.message == "Explicit message"
    assert r3.data == {"k": "v"}


# ---------------------------------------------------------------------------
# 2. Missing Preferences & No Hardcoded Defaults
# ---------------------------------------------------------------------------


def test_missing_preferences_are_not_overwritten_with_defaults() -> None:
    req = BookingRequest(city="Chennai", movie="Coolie", show_date=date(2026, 8, 15), ticket_count=2)
    constraints = constraints_from_request(req)
    assert constraints.city.value == "Chennai"
    assert constraints.city.hardness == Hardness.HARD
    assert constraints.movie.value == "Coolie"
    assert constraints.movie.hardness == Hardness.HARD
    assert constraints.theatre.value is None
    assert constraints.theatre.hardness == Hardness.UNSPECIFIED
    assert constraints.show_time.value is None
    assert constraints.show_time.hardness == Hardness.UNSPECIFIED
    assert constraints.seat.value is None
    assert constraints.seat.hardness == Hardness.UNSPECIFIED

    extractor = LLMBookingExtractor(api_key="", allow_fallback=True)
    extracted = extractor._fallback_extract("Book 2 tickets", date(2026, 8, 15))
    assert extracted.city == ""
    assert extracted.movie == ""
    assert extracted.preferred_time is None
    assert extracted.preferred_theatre is None
    assert extracted.seat_preference is None


def test_missing_theatre_and_time_preferences_refuse_arbitrary_selection() -> None:
    obs = interpret_probe(
        _showtime_probe(
            theatres=[
                {"dom_index": "theatre-0", "label": "PVR Phoenix"},
                {"dom_index": "theatre-1", "label": "INOX Marina"},
            ],
            showtimes=[
                {"dom_index": "showtime-0", "label": "06:00 PM", "time": "06:00 PM", "theatre": "PVR Phoenix", "available": True},
                {"dom_index": "showtime-1", "label": "09:30 PM", "time": "09:30 PM", "theatre": "INOX Marina", "available": True},
            ],
        ),
        snapshot_id="snap1",
    )
    constraints = constraints_from_request(
        BookingRequest(city="Chennai", movie="Coolie", show_date=date(2026, 8, 15), ticket_count=2)
    )

    t_decision = select_theatre(obs, constraints)
    assert t_decision.status == SelectionStatus.AMBIGUOUS
    assert len(t_decision.candidates) == 2

    s_decision = select_showtime(obs, constraints)
    assert s_decision.status == SelectionStatus.AMBIGUOUS
    assert len(s_decision.candidates) == 2


# ---------------------------------------------------------------------------
# 3. Multiple Candidates, Enumeration, Ranking, Unavailable Theatre, Sold-out
# ---------------------------------------------------------------------------


def test_multiple_candidates_enumeration_ranking_and_selection() -> None:
    obs = interpret_probe(
        _showtime_probe(
            theatres=[
                {"dom_index": "theatre-0", "label": "PVR Phoenix"},
                {"dom_index": "theatre-1", "label": "PVR Phoenix Marketcity"},
                {"dom_index": "theatre-2", "label": "INOX Marina"},
            ],
            showtimes=[
                {"dom_index": "showtime-0", "label": "07:30 PM", "time": "07:30 PM", "theatre": "PVR Phoenix Marketcity", "available": True, "price": 320},
                {"dom_index": "showtime-1", "label": "07:30 PM", "time": "07:30 PM", "theatre": "PVR Phoenix", "available": True, "price": 260},
                {"dom_index": "showtime-2", "label": "10:00 PM", "time": "10:00 PM", "theatre": "INOX Marina", "available": True, "price": 220},
            ],
        ),
        snapshot_id="snap2",
    )
    assert len(enumerate_theatre_candidates(obs)) == 3
    assert len(enumerate_showtime_candidates(obs)) == 3

    # Exact theatre match ("PVR Phoenix") outranks substring match ("PVR Phoenix Marketcity")
    constraints = constraints_from_request(
        BookingRequest(
            city="Chennai",
            movie="Coolie",
            show_date=date(2026, 8, 15),
            preferred_theatre="PVR Phoenix",
            preferred_time="07:30 PM",
            ticket_count=2,
        )
    )
    ranked = rank_showtime_candidates(obs.showtime_candidates, constraints)
    assert ranked[0].theatre_label == "PVR Phoenix"

    decision = select_showtime(obs, constraints)
    assert decision.status == SelectionStatus.SELECTED
    assert decision.candidate is not None
    assert decision.candidate.theatre_label == "PVR Phoenix"
    assert decision.candidate.price == 260.0


@pytest.mark.asyncio
async def test_unavailable_preferred_theatre_is_rejected_without_substitution() -> None:
    obs = interpret_probe(
        _showtime_probe(
            theatres=[
                {"dom_index": "theatre-0", "label": "INOX Marina"},
                {"dom_index": "theatre-1", "label": "Cinepolis BSR"},
            ],
            showtimes=[
                {"dom_index": "showtime-0", "label": "07:30 PM", "time": "07:30 PM", "theatre": "INOX Marina", "available": True},
            ],
        ),
        snapshot_id="snap3",
    )
    constraints = constraints_from_request(
        BookingRequest(
            city="Chennai",
            movie="Coolie",
            show_date=date(2026, 8, 15),
            preferred_theatre="PVR",
            preferred_time="07:30 PM",
        )
    )
    assert select_theatre(obs, constraints).status == SelectionStatus.UNAVAILABLE
    assert select_showtime(obs, constraints).status == SelectionStatus.UNAVAILABLE

    # TheatrePage.find_theatre must return None instead of first theatre
    page = FakePage(eval_handler=lambda script, arg: ["INOX Marina", "Cinepolis BSR"])
    ctx = WorkflowContext(plugin_context=_plugin_context(), page=page, session=object())
    tp = TheatrePage(ctx)
    assert await tp.find_theatre("PVR") is None


def test_sold_out_show_is_rejected_without_substitution() -> None:
    obs = interpret_probe(
        _showtime_probe(
            showtimes=[
                {"dom_index": "showtime-0", "label": "07:30 PM Sold Out", "time": "07:30 PM", "theatre": "PVR", "available": False},
                {"dom_index": "showtime-1", "label": "10:15 PM", "time": "10:15 PM", "theatre": "PVR", "available": True},
            ]
        ),
        snapshot_id="snap4",
    )
    constraints = constraints_from_request(
        BookingRequest(
            city="Chennai",
            movie="Coolie",
            show_date=date(2026, 8, 15),
            preferred_theatre="PVR",
            preferred_time="07:30 PM",
        )
    )
    decision = select_showtime(obs, constraints)
    assert decision.status == SelectionStatus.UNAVAILABLE
    assert "sold out" in decision.reason.lower()


# ---------------------------------------------------------------------------
# 4. Invalid Candidate ID, Stale Observation, Dialog, Unknown Stage
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_invalid_candidate_identifier_and_stale_observation() -> None:
    obs = interpret_probe(
        _showtime_probe(
            showtimes=[
                {"dom_index": "showtime-0", "label": "07:30 PM", "time": "07:30 PM", "theatre": "PVR", "available": True}
            ]
        ),
        snapshot_id="snap_cur",
    )

    assert resolve_candidate(obs, "").status == SelectionStatus.INVALID
    assert resolve_candidate(obs, "bad-id").status == SelectionStatus.INVALID
    assert resolve_candidate(obs, "snap_cur:unknown:0").status == SelectionStatus.INVALID
    assert resolve_candidate(obs, "snap_cur:showtime:99").status == SelectionStatus.INVALID
    assert resolve_candidate(obs, "snap_old:showtime:0").status == SelectionStatus.STALE
    assert resolve_candidate(obs, "snap_cur:showtime:0").status == SelectionStatus.SELECTED

    # Selector rejects stale snapshot before clicking
    state = booking_state_from_request(
        BookingRequest(city="Chennai", movie="Coolie", show_date=date(2026, 8, 15))
    )
    state.apply_observation(obs)
    stale_cand = Candidate(
        candidate_id="snap_old:showtime:0",
        snapshot_id="snap_old",
        kind="showtime",
        label="07:30 PM",
        dom_index="showtime-0",
        available=True,
    )
    page = FakePage()
    selector = ShowtimeSelector(BookMyShowObserver())
    res_stale = await selector.select(
        page,
        state,
        SelectionDecision(status=SelectionStatus.SELECTED, reason="ok", candidates=[stale_cand]),
    )
    assert res_stale.status == SelectionStatus.STALE
    assert page.evaluate_calls == []

    # Fresh observation changed label -> STALE
    changed_probe = _showtime_probe(
        showtimes=[{"dom_index": "showtime-0", "label": "09:00 PM", "time": "09:00 PM", "theatre": "PVR", "available": True}]
    )
    res_changed = await selector.select(
        page,
        state,
        SelectionDecision(status=SelectionStatus.SELECTED, reason="ok", candidates=[obs.showtime_candidates[0]]),
        probe_sequence=[changed_probe],
    )
    assert res_changed.status == SelectionStatus.STALE
    assert page.evaluate_calls == []


def test_unexpected_dialog_and_unknown_or_unsupported_stage() -> None:
    dialog_obs = interpret_probe(
        _showtime_probe(
            showtimes=[{"dom_index": "showtime-0", "label": "07:30 PM", "time": "07:30 PM", "theatre": "PVR", "available": True}],
            dialogs=[{"name": "promo", "text": "Sign up for offers", "blocking": True}],
        ),
        snapshot_id="snap_dlg",
    )
    constraints = constraints_from_request(
        BookingRequest(city="Chennai", movie="Coolie", show_date=date(2026, 8, 15), preferred_theatre="PVR", preferred_time="07:30 PM")
    )
    assert select_theatre(dialog_obs, constraints).status == SelectionStatus.BLOCKED_BY_DIALOG
    assert select_showtime(dialog_obs, constraints).status == SelectionStatus.BLOCKED_BY_DIALOG

    unknown_obs = interpret_probe({"url": "https://in.bookmyshow.com/unexpected", "title": "Error", "landmarks": {}})
    assert unknown_obs.stage == BrowserStage.UNKNOWN
    assert unknown_obs.sufficient is False
    assert select_showtime(unknown_obs, constraints).status == SelectionStatus.INSUFFICIENT_OBSERVATION

    captcha_obs = interpret_probe({"url": "https://in.bookmyshow.com/", "title": "Verify", "landmarks": {"captcha": True}})
    assert captcha_obs.stage == BrowserStage.UNSUPPORTED
    assert captcha_obs.sufficient is False
    assert classify_stage({"url": "https://in.bookmyshow.com/", "landmarks": {"captcha": True}}) == BrowserStage.UNSUPPORTED


# ---------------------------------------------------------------------------
# 5. Insufficient Seats, Seat Preferences, Coordinate-only Refusal
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_insufficient_seats_preferences_and_coordinate_refusal() -> None:
    # Coordinate-only shapes (anonymous_seat_count > 0, no identified seats)
    anon_obs = interpret_probe(_seat_probe(seats=[], anonymous_seat_count=20), snapshot_id="snap_anon")
    assert anon_obs.sufficient is False
    assert "coordinate-only" in (anon_obs.insufficiency_reason or "").lower()
    req2 = BookingRequest(city="Chennai", movie="Coolie", show_date=date(2026, 8, 15), ticket_count=2)
    assert select_seats(anon_obs, constraints_from_request(req2)).status == SelectionStatus.INSUFFICIENT_OBSERVATION

    # Identified seats: 2 Recliner, 2 Classic
    seat_obs = interpret_probe(
        _seat_probe(
            seats=[
                {"dom_index": "seat-0", "label": "A1", "row": "A", "number": "1", "category": "Classic", "available": True, "price": 180},
                {"dom_index": "seat-1", "label": "A2", "row": "A", "number": "2", "category": "Classic", "available": True, "price": 180},
                {"dom_index": "seat-2", "label": "R1", "row": "R", "number": "1", "category": "Recliner", "available": True, "price": 450},
            ]
        ),
        snapshot_id="snap_seats",
    )

    # Insufficient seats for ticket_count=4
    req4 = BookingRequest(city="Chennai", movie="Coolie", show_date=date(2026, 8, 15), ticket_count=4)
    assert select_seats(seat_obs, constraints_from_request(req4)).status == SelectionStatus.INSUFFICIENT_SEATS

    # Preference "Balcony" unavailable -> refuse substitution
    req_balcony = BookingRequest(city="Chennai", movie="Coolie", show_date=date(2026, 8, 15), ticket_count=1, seat_preference="Balcony")
    assert select_seats(seat_obs, constraints_from_request(req_balcony)).status == SelectionStatus.UNAVAILABLE

    # Preference "Recliner" with 1 matching seat -> SELECTED
    req_recliner = BookingRequest(city="Chennai", movie="Coolie", show_date=date(2026, 8, 15), ticket_count=1, seat_preference="Recliner")
    dec = select_seats(seat_obs, constraints_from_request(req_recliner))
    assert dec.status == SelectionStatus.SELECTED
    assert dec.candidate is not None and dec.candidate.label == "R1"

    # SeatPage.verify_selection must NOT blindly return True when 0 seats selected
    page = FakePage(eval_handler=lambda script, arg: 0)
    sp = SeatPage(WorkflowContext(plugin_context=_plugin_context(), page=page, session=object()))
    assert await sp.verify_selection(expected_count=2) is False


# ---------------------------------------------------------------------------
# 6. Failed Postcondition Verification & Unauthorized Payment Prevention
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_failed_postcondition_and_payment_boundary_enforcement() -> None:
    req = BookingRequest(
        city="Chennai",
        movie="Coolie",
        show_date=date(2026, 8, 15),
        preferred_theatre="PVR",
        preferred_time="07:30 PM",
        seat_preference="Recliner",
        ticket_count=1,
    )
    state = booking_state_from_request(req)
    show_probe = _showtime_probe(
        showtimes=[{"dom_index": "showtime-0", "label": "07:30 PM", "time": "07:30 PM", "theatre": "PVR", "available": True}]
    )
    obs = interpret_probe(show_probe, snapshot_id="snap_post")
    state.apply_observation(obs)
    decision = select_showtime(obs, state.constraints)
    assert decision.status == SelectionStatus.SELECTED

    # Post-click stays on SHOWTIME_SELECTION -> POSTCONDITION_FAILED
    page = FakePage()
    ctx = WorkflowContext(plugin_context=_plugin_context(), page=page, session=object())
    selector = ShowtimeSelector(BookMyShowObserver())
    res_fail = await selector.select(page, state, decision, probe_sequence=[show_probe, show_probe], context=ctx)
    assert res_fail.status == SelectionStatus.POSTCONDITION_FAILED
    assert state.selected_show is None
    assert ctx.state["consequential_action_taken"] is True

    # Post-click hits PAYMENT_BOUNDARY -> PAYMENT_BLOCKED
    state2 = booking_state_from_request(req)
    state2.apply_observation(obs)
    payment_probe = {
        "url": "https://in.bookmyshow.com/payment-options",
        "title": "Payment",
        "landmarks": {"payment": True},
    }
    res_pay = await selector.select(page, state2, decision, probe_sequence=[show_probe, payment_probe], context=ctx)
    assert res_pay.status == SelectionStatus.PAYMENT_BLOCKED
    assert state2.payment_boundary_reached is True
    assert state2.selected_show is None

    # Successful seat selection & ChooseSeatsStep stops without clicking Pay
    seat_probe_before = _seat_probe(
        seats=[{"dom_index": "seat-0", "label": "R1", "row": "R", "number": "1", "category": "Recliner", "available": True, "price": 450}]
    )
    seat_probe_after = _seat_probe(
        seats=[{"dom_index": "seat-0", "label": "R1", "row": "R", "number": "1", "category": "Recliner", "available": False, "price": 450}],
        selected_dom_indexes=["seat-0"],
    )
    seat_obs = interpret_probe(seat_probe_before, snapshot_id="snap_s1")
    seat_state = booking_state_from_request(req)
    seat_state.apply_observation(seat_obs)
    seat_dec = select_seats(seat_obs, seat_state.constraints)
    assert seat_dec.status == SelectionStatus.SELECTED

    # Failed seat postcondition (selected_dom_indexes empty)
    seat_sel = SeatSelector(BookMyShowObserver())
    res_seat_fail = await seat_sel.select(
        page,
        seat_state,
        seat_dec,
        probe_sequence=[seat_probe_before, seat_probe_before],
    )
    assert res_seat_fail.status == SelectionStatus.POSTCONDITION_FAILED
    assert seat_state.selected_seats == []

    # Verified seat selection succeeds
    seat_state2 = booking_state_from_request(req)
    seat_state2.apply_observation(seat_obs)
    res_seat_ok = await seat_sel.select(
        page,
        seat_state2,
        seat_dec,
        probe_sequence=[seat_probe_before, seat_probe_after],
    )
    assert res_seat_ok.status == SelectionStatus.SELECTED
    assert len(seat_state2.selected_seats) == 1
    assert seat_state2.selected_seats[0].verified is True


@pytest.mark.asyncio
async def test_booking_workflow_halts_before_payment_and_refuses_skip_step() -> None:
    req = BookingRequest(city="Chennai", movie="Coolie", show_date=date(2026, 8, 15), ticket_count=1)
    wf = BookingWorkflow()

    class _OkStep:
        def __init__(self, step_name: str) -> None:
            self.name = step_name
            self.ran = False

        async def execute(self, context: WorkflowContext) -> StepResult:
            self.ran = True
            return StepResult(success=True, message=f"{self.name} ok")

    pre_steps = [_OkStep("open_homepage"), _OkStep("select_city"), _OkStep("choose_seats")]
    halt_step = _OkStep("contact_details")
    pay_step = _OkStep("generate_qr_payment")
    wf.clear_steps()
    for s in (*pre_steps, halt_step, pay_step):
        wf.add_step(s)

    ctx = WorkflowContext(
        plugin_context=_plugin_context(),
        page=FakePage(),
        session=object(),
        input_data={"booking_request": req, "request_id": "test-req-1"},
    )
    res = await wf.execute(ctx)
    assert res.success is True
    assert res.data["stopped_before_payment"] is True
    assert all(s.ran for s in pre_steps)
    assert halt_step.ran is False
    assert pay_step.ran is False
    state = ensure_booking_state(ctx, req)
    assert state.payment_boundary_reached is True
    assert state.execution_status == ExecutionStatus.STOPPED_BEFORE_PAYMENT

    # SKIP_STEP from monitor must NOT mark a failed step as succeeded
    class _FailStep:
        name = "choose_show"

        async def execute(self, context: WorkflowContext) -> StepResult:
            return StepResult(success=False, message="Showtime unmet")

    class _SkipMonitor:
        async def analyze_failure_and_recover(self, page: Any, step_name: str, err: str) -> RecoveryAction:
            return RecoveryAction(action="SKIP_STEP", reasoning="Try skipping", confidence=0.9)

        async def execute_recovery(self, page: Any, action: RecoveryAction) -> bool:
            return True

    wf2 = BookingWorkflow()
    wf2._monitor = _SkipMonitor()  # type: ignore[assignment]
    wf2.clear_steps()
    wf2.add_step(_FailStep())

    ctx2 = WorkflowContext(
        plugin_context=_plugin_context(),
        page=FakePage(),
        session=object(),
        input_data={"booking_request": req, "request_id": "test-req-2"},
    )
    res2 = await wf2.execute(ctx2)
    assert res2.success is False
    assert res2.data["booking_state"]["execution_status"] == ExecutionStatus.FAILED.value
    assert "choose_show" in res2.message


@pytest.mark.asyncio
async def test_choose_seats_step_stops_without_clicking_proceed() -> None:
    req = BookingRequest(
        city="Chennai",
        movie="Coolie",
        show_date=date(2026, 8, 15),
        seat_preference="Recliner",
        ticket_count=1,
    )
    seat_before = _seat_probe(
        seats=[{"dom_index": "seat-0", "label": "R1", "row": "R", "number": "1", "category": "Recliner", "available": True, "price": 450}]
    )
    seat_after = _seat_probe(
        seats=[{"dom_index": "seat-0", "label": "R1", "row": "R", "number": "1", "category": "Recliner", "available": False, "price": 450}],
        selected_dom_indexes=["seat-0"],
    )

    probes = [seat_before, seat_before, seat_after]
    proceed_clicked = False

    def _eval(script: str, arg: Any) -> Any:
        nonlocal proceed_clicked
        if "window.Konva.stages[0].getLayers()" in script:
            return True
        if isinstance(arg, str) and arg == "seat-0":
            return True
        if "el.click()" in script and "pay" in script.lower():
            proceed_clicked = True
            return True
        if "pay\\s*" in script.lower() or "pay\\\\s*" in script.lower() or "proceed" in script.lower():
            return True
        if "document.querySelectorAll('[role=\"dialog\"]" in script:
            return probes.pop(0)
        return {}

    page = FakePage(url="https://in.bookmyshow.com/seat-layout/coolie", eval_handler=_eval)
    ctx = WorkflowContext(
        plugin_context=_plugin_context(),
        page=page,
        session=object(),
        input_data={"booking_request": req},
    )
    res = await ChooseSeatsStep().execute(ctx)
    assert res.success is True
    assert proceed_clicked is False
    state = ensure_booking_state(ctx, req)
    assert len(state.selected_seats) == 1
    assert state.selected_seats[0].label == "R1"
    assert state.last_verified_action == "select_seats"


@pytest.mark.asyncio
async def test_choose_theatre_and_choose_show_persist_verified_state() -> None:
    req = BookingRequest(
        city="Chennai",
        movie="Coolie",
        show_date=date(2026, 8, 15),
        preferred_theatre="PVR Phoenix",
        preferred_time="07:30 PM",
        ticket_count=1,
    )
    show_probe = _showtime_probe(
        theatres=[{"dom_index": "theatre-0", "label": "PVR Phoenix"}],
        showtimes=[{"dom_index": "showtime-0", "label": "07:30 PM", "time": "07:30 PM", "theatre": "PVR Phoenix", "available": True, "price": 260}],
    )
    seat_probe = _seat_probe(
        seats=[{"dom_index": "seat-0", "label": "A1", "row": "A", "number": "1", "category": "Classic", "available": True, "price": 260}]
    )
    probes = [show_probe, show_probe, show_probe, seat_probe]

    def _eval(script: str, arg: Any) -> Any:
        if isinstance(arg, str) and arg == "showtime-0":
            return True
        return probes.pop(0)

    page = FakePage(eval_handler=_eval)
    ctx = WorkflowContext(
        plugin_context=_plugin_context(),
        page=page,
        session=object(),
        input_data={"booking_request": req},
    )

    r_th = await ChooseTheatreStep().execute(ctx)
    assert r_th.success is True
    r_sh = await ChooseShowStep().execute(ctx)
    assert r_sh.success is True

    state = ensure_booking_state(ctx, req)
    assert state.selected_theatre is not None
    assert state.selected_theatre.label == "PVR Phoenix"
    assert state.selected_show is not None
    assert state.selected_show.label == "07:30 PM"
    assert state.selected_show.verified is True
    assert state.last_verified_action == "select_showtime"


@pytest.mark.asyncio
async def test_choose_date_fails_when_date_missing_and_state_serializes_cleanly() -> None:
    import json

    page = FakePage(
        eval_handler=lambda script, arg: True
        if "b.innerText" in script and "\\b\\d{1,2}:\\d{2}\\b" in script
        else None
    )
    ctx = WorkflowContext(plugin_context=_plugin_context(), page=page, session=object())
    tp = TheatrePage(ctx)
    with pytest.raises(RuntimeError, match="2026-08-15"):
        await tp.select_date("2026-08-15")

    req = BookingRequest(city="Chennai", movie="Coolie", show_date=date(2026, 8, 15), ticket_count=2)
    state = booking_state_from_request(req)
    obs = await BookMyShowObserver().collect(
        FakePage(url="https://in.bookmyshow.com/explore/home/chennai"),
        probe={"landmarks": {"movie_search": True}},
    )
    state.apply_observation(obs)
    assert state.observed_city == "chennai"
    serialized = json.dumps(state.to_dict())
    assert '"execution_status": "not_started"' in serialized


@pytest.mark.asyncio
async def test_booking_workflow_skips_recovery_after_consequential_action() -> None:
    req = BookingRequest(city="Chennai", movie="Coolie", show_date=date(2026, 8, 15), ticket_count=1)
    monitor_calls = 0

    class _ConsequentialFailStep:
        name = "choose_show"

        def __init__(self) -> None:
            self.attempts = 0

        async def execute(self, context: WorkflowContext) -> StepResult:
            self.attempts += 1
            state = ensure_booking_state(context, req)
            state.consequential_action_taken = True
            return StepResult(success=False, message="Postcondition failed after click")

    class _CountingMonitor:
        async def analyze_failure_and_recover(self, page: Any, step_name: str, err: str) -> RecoveryAction:
            nonlocal monitor_calls
            monitor_calls += 1
            return RecoveryAction(action="RETRY", reasoning="Retry", confidence=0.8)

        async def execute_recovery(self, page: Any, action: RecoveryAction) -> bool:
            return True

    step = _ConsequentialFailStep()
    wf = BookingWorkflow()
    wf._monitor = _CountingMonitor()  # type: ignore[assignment]
    wf.clear_steps()
    wf.add_step(step)

    ctx = WorkflowContext(
        plugin_context=_plugin_context(),
        page=FakePage(),
        session=object(),
        input_data={"booking_request": req, "request_id": "test-conseq"},
    )
    res = await wf.execute(ctx)
    assert res.success is False
    assert step.attempts == 1
    assert monitor_calls == 0
