"""
Apply a policy decision by clicking only a candidate index from the current
observation, then verify the page independently of the click's return value.
"""

from __future__ import annotations

import re
from typing import Any

from app.plugins.bookmyshow.observation.collector import (
    CLICK_CANDIDATE_SCRIPT,
    BookMyShowObserver,
)
from app.plugins.bookmyshow.selection.policy import (
    SelectionDecision,
    SelectionStatus,
    _blocks,
    candidate_still_current,
)
from app.plugins.bookmyshow.state.booking_state import (
    BookingState,
    BrowserStage,
    Candidate,
    VerifiedSelection,
    save_booking_state,
)

_DOM_INDEX_RE = re.compile(r"^(showtime|seat|date|theatre)-\d+$")


def show_postcondition_met(observation: Any) -> bool:
    """Seat stage after a showtime click. Payment is never a successful show selection."""
    return observation.stage == BrowserStage.SEAT_SELECTION


def _precheck_candidate(state: BookingState, candidate: Candidate) -> SelectionDecision | None:
    if not candidate.candidate_id or not candidate.dom_index or not _DOM_INDEX_RE.match(candidate.dom_index):
        return SelectionDecision(
            status=SelectionStatus.INVALID,
            reason=f"Candidate '{candidate.candidate_id}' has an invalid identifier or DOM binding.",
        )
    if state.snapshot_id and candidate.snapshot_id != state.snapshot_id:
        return SelectionDecision(
            status=SelectionStatus.STALE,
            reason="Candidate belongs to a stale observation snapshot.",
        )
    if candidate.available is False:
        return SelectionDecision(
            status=SelectionStatus.UNAVAILABLE,
            reason=f"Candidate '{candidate.label}' is marked unavailable.",
        )
    return None


def _persist(context: Any | None, state: BookingState) -> None:
    if context is not None:
        save_booking_state(context, state)


class ShowtimeSelector:
    """Click one validated showtime and require an independent seat-stage observation."""

    def __init__(self, observer: BookMyShowObserver | None = None) -> None:
        self._observer = observer or BookMyShowObserver()

    async def select(
        self,
        page: Any,
        state: BookingState,
        decision: SelectionDecision,
        probe_sequence: list[dict[str, Any]] | None = None,
        context: Any | None = None,
    ) -> SelectionDecision:
        if decision.status != SelectionStatus.SELECTED or not decision.candidate:
            state.failure = decision.reason
            _persist(context, state)
            return decision

        candidate = decision.candidate
        precheck = _precheck_candidate(state, candidate)
        if precheck is not None:
            state.failure = precheck.reason
            _persist(context, state)
            return precheck

        fresh_probe = probe_sequence.pop(0) if probe_sequence else None
        fresh = await self._observer.collect(page, probe=fresh_probe)
        blocked = _blocks(fresh)
        if blocked is not None:
            state.apply_observation(fresh)
            state.failure = blocked.reason
            _persist(context, state)
            return blocked

        if not candidate_still_current(candidate, fresh):
            refused = SelectionDecision(
                status=SelectionStatus.STALE,
                reason="The chosen showtime was not present with the same label in a fresh observation.",
            )
            state.apply_observation(fresh)
            state.failure = refused.reason
            _persist(context, state)
            return refused

        state.consequential_action_taken = True
        _persist(context, state)

        clicked = await page.evaluate(CLICK_CANDIDATE_SCRIPT, candidate.dom_index)
        after_probe = probe_sequence.pop(0) if probe_sequence else None
        after = await self._observer.collect(page, probe=after_probe)
        state.apply_observation(after)

        if after.stage == BrowserStage.PAYMENT_BOUNDARY:
            state.payment_boundary_reached = True
            refused = SelectionDecision(
                status=SelectionStatus.PAYMENT_BLOCKED,
                reason="Showtime activation reached the payment boundary. The selection was not accepted.",
            )
            state.failure = refused.reason
            _persist(context, state)
            return refused

        if not clicked or not show_postcondition_met(after):
            refused = SelectionDecision(
                status=SelectionStatus.POSTCONDITION_FAILED,
                reason="The showtime click did not reach a verified seat stage.",
            )
            state.failure = refused.reason
            _persist(context, state)
            return refused

        state.selected_show = VerifiedSelection(
            candidate_id=candidate.candidate_id,
            snapshot_id=candidate.snapshot_id,
            label=candidate.label,
            kind=candidate.kind,
            verified=True,
        )
        if candidate.theatre_label:
            state.selected_theatre = VerifiedSelection(
                candidate_id=candidate.candidate_id,
                snapshot_id=candidate.snapshot_id,
                label=candidate.theatre_label,
                kind="theatre",
                verified=True,
            )
        state.last_verified_action = "select_showtime"
        state.failure = None
        _persist(context, state)
        return decision


class SeatSelector:
    """Click identified seats and require the page to report those indexes as selected."""

    def __init__(self, observer: BookMyShowObserver | None = None) -> None:
        self._observer = observer or BookMyShowObserver()

    async def select(
        self,
        page: Any,
        state: BookingState,
        decision: SelectionDecision,
        probe_sequence: list[dict[str, Any]] | None = None,
        context: Any | None = None,
    ) -> SelectionDecision:
        if decision.status != SelectionStatus.SELECTED or not decision.candidates:
            state.failure = decision.reason
            _persist(context, state)
            return decision

        for candidate in decision.candidates:
            precheck = _precheck_candidate(state, candidate)
            if precheck is not None:
                state.failure = precheck.reason
                _persist(context, state)
                return precheck

        fresh_probe = probe_sequence.pop(0) if probe_sequence else None
        fresh = await self._observer.collect(page, probe=fresh_probe)
        blocked = _blocks(fresh)
        if blocked is not None:
            state.apply_observation(fresh)
            state.failure = blocked.reason
            _persist(context, state)
            return blocked

        for candidate in decision.candidates:
            if not candidate_still_current(candidate, fresh):
                refused = SelectionDecision(
                    status=SelectionStatus.STALE,
                    reason=f"Seat '{candidate.label}' is not in the fresh observation.",
                )
                state.apply_observation(fresh)
                state.failure = refused.reason
                _persist(context, state)
                return refused

        state.consequential_action_taken = True
        _persist(context, state)

        for candidate in decision.candidates:
            clicked = await page.evaluate(CLICK_CANDIDATE_SCRIPT, candidate.dom_index)
            if not clicked:
                refused = SelectionDecision(
                    status=SelectionStatus.POSTCONDITION_FAILED,
                    reason=f"Identified seat '{candidate.label}' could not be clicked.",
                )
                state.failure = refused.reason
                _persist(context, state)
                return refused

        after_probe = probe_sequence.pop(0) if probe_sequence else None
        after = await self._observer.collect(page, probe=after_probe)
        state.apply_observation(after)

        if after.stage == BrowserStage.PAYMENT_BOUNDARY:
            state.payment_boundary_reached = True
            refused = SelectionDecision(
                status=SelectionStatus.PAYMENT_BLOCKED,
                reason="Seat selection transitioned to the payment boundary unexpectedly.",
            )
            state.failure = refused.reason
            _persist(context, state)
            return refused

        indexes = [item.dom_index for item in decision.candidates]
        if after.stage != BrowserStage.SEAT_SELECTION or not set(indexes).issubset(set(after.selected_dom_indexes)):
            refused = SelectionDecision(
                status=SelectionStatus.POSTCONDITION_FAILED,
                reason="Seat clicks were not confirmed by an independent selection readout.",
            )
            state.failure = refused.reason
            _persist(context, state)
            return refused

        state.selected_seats = [
            VerifiedSelection(
                candidate_id=item.candidate_id,
                snapshot_id=item.snapshot_id,
                label=item.label,
                kind="seat",
                verified=True,
            )
            for item in decision.candidates
        ]
        state.last_verified_action = "select_seats"
        state.failure = None
        _persist(context, state)
        return decision
