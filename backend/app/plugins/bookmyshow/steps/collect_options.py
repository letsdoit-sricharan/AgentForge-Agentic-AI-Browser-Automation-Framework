"""
Explore step: collect the options on the showtimes page, read-only.

Lists every observed show for the chosen date, then opens the seat map of a
few bookable shows (those matching the request first) to record categories,
prices, free seats and runs of adjacent free seats. It never clicks a seat
and never goes past the seat map: opening a seat map and choosing a ticket
count reserve nothing.

The options are left in ``context.state[OPTIONS_KEY]``; the explore workflow
returns them as its result.
"""

from __future__ import annotations

import asyncio
import logging

from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.explore.options import (
    OPTIONS_KEY,
    find_showtime,
    inspection_order,
    show_options,
    summarize_seat_map,
)
from app.plugins.bookmyshow.observation.collector import (
    CLICK_CANDIDATE_SCRIPT,
    BookMyShowObserver,
)
from app.plugins.bookmyshow.pages.seat_page import SeatPage
from app.plugins.bookmyshow.selection.policy import _theatre_matches, _time_matches
from app.plugins.bookmyshow.state.booking_state import (
    BookingObservation,
    BrowserStage,
    Candidate,
    ensure_booking_state,
    save_booking_state,
)
from app.plugins.bookmyshow.steps.base_step import BaseBookMyShowStep

logger = logging.getLogger(__name__)

DEFAULT_MAX_SEAT_MAPS = 3
MAX_SEAT_MAPS = 10


async def _observe_until(observer, page, ready, timeout_sec: float = 10.0) -> BookingObservation:
    """Observe until ``ready(observation)`` or the deadline; return the last observation."""
    deadline = asyncio.get_running_loop().time() + timeout_sec
    while True:
        observation = await observer.collect(page)
        if ready(observation) or asyncio.get_running_loop().time() >= deadline:
            return observation
        await asyncio.sleep(0.25)


def _shows_listed(observation: BookingObservation) -> bool:
    return observation.stage == BrowserStage.SHOWTIME_SELECTION and bool(
        observation.showtime_candidates
    )


def _same_show(option: dict, observation: BookingObservation) -> str | None:
    """Why the seat page is not the option's show, or None if nothing contradicts it."""
    probe = Candidate(
        candidate_id="",
        snapshot_id="",
        kind="showtime",
        label=observation.observed_show_time or "",
        dom_index="",
        theatre_label=observation.observed_theatre,
        show_time=observation.observed_show_time,
    )
    if observation.observed_theatre and not _theatre_matches(option["theatre"], probe):
        return f"the seat page shows theatre '{observation.observed_theatre}'"
    if observation.observed_show_time and not _time_matches(option["time"], probe):
        return f"the seat page shows time '{observation.observed_show_time}'"
    return None


def max_seat_maps(context: WorkflowContext) -> int:
    raw = context.input_data.get("max_seat_maps")
    value = DEFAULT_MAX_SEAT_MAPS if raw is None else int(raw)
    return max(0, min(MAX_SEAT_MAPS, value))


class CollectOptionsStep(BaseBookMyShowStep):
    """Workflow step: list the shows and summarize a few seat maps."""

    # Up to MAX_SEAT_MAPS seat maps, each with a 30 s canvas deadline.
    timeout_seconds = 60.0 + 40.0 * MAX_SEAT_MAPS

    @property
    def name(self) -> str:
        return "collect_options"

    @property
    def success_message(self) -> str:
        return "Options collected. Nothing was selected or reserved."

    async def perform(self, context: WorkflowContext) -> None:
        request = context.input_data["booking_request"]
        state = ensure_booking_state(context, request)
        page = context.page
        observer = BookMyShowObserver()

        listing = await _observe_until(observer, page, _shows_listed)
        state.apply_observation(listing)
        save_booking_state(context, state)
        if listing.stage != BrowserStage.SHOWTIME_SELECTION:
            raise RuntimeError(
                f"Expected the showtimes page, observed stage '{listing.stage.value}'."
            )
        showtimes_url = page.url
        show_date = state.selected_date.label if state.selected_date else state.constraints.show_date
        options = show_options(listing, state.constraints, show_date)
        if not options:
            raise RuntimeError("No show with both a theatre and a time was observed.")
        # Every show on this listing is in the language chosen in the popup (M18).
        shown_in = context.state.get("show_language") or {}
        for option in options:
            option["language"] = shown_in.get("language")
            option["format"] = shown_in.get("format")

        ticket_count = int(state.constraints.ticket_count or 1)
        to_inspect = inspection_order(options, max_seat_maps(context), state.constraints)
        logger.info(
            "  [collect_options] %d show(s) listed; opening %d seat map(s)",
            len(options),
            len(to_inspect),
        )

        for option in to_inspect:
            option["seat_map_error"] = await self._inspect(
                context, observer, option, ticket_count
            )
            if option["seat_map_error"]:
                logger.info(
                    "  [collect_options] %s %s: %s",
                    option["theatre"],
                    option["time"],
                    option["seat_map_error"],
                )
            await page.goto(showtimes_url)
            back = await _observe_until(observer, page, _shows_listed)
            if not _shows_listed(back):
                raise RuntimeError("Could not get back to the showtimes page after a seat map.")
            state.apply_observation(back)

        context.state[OPTIONS_KEY] = options
        save_booking_state(context, state)

    async def _inspect(self, context, observer, option: dict, ticket_count: int) -> str | None:
        """Open one show's seat map and summarize it into ``option``. Returns an error or None."""
        page = context.page
        fresh = await _observe_until(observer, page, _shows_listed)
        candidate = find_showtime(fresh, option)
        if candidate is None:
            return "the show was not found again on the showtimes page"
        if not await page.evaluate(CLICK_CANDIDATE_SCRIPT, candidate.dom_index):
            return "the show could not be clicked"

        after = await _observe_until(
            observer,
            page,
            lambda o: o.stage in (BrowserStage.SEAT_SELECTION, BrowserStage.PAYMENT_BOUNDARY),
        )
        if after.stage == BrowserStage.PAYMENT_BOUNDARY:
            raise RuntimeError("Opening a show reached the payment boundary; explore stopped.")
        if after.stage != BrowserStage.SEAT_SELECTION:
            return f"the seat page did not open (observed stage '{after.stage.value}')"

        seat_page = SeatPage(context)
        if not await seat_page.wait_for_canvas(timeout_sec=30.0, ticket_count=ticket_count):
            return "the seat map did not load"
        seats = await observer.collect(page)
        mismatch = _same_show(option, seats)
        if mismatch:
            return mismatch
        if not seats.seat_candidates:
            return "no identified seats on the seat map"
        option["seat_map"] = summarize_seat_map(seats, ticket_count, page.url)
        return None
