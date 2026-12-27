"""
The two phases of a booking (M6).

``explore_workflow`` (read-only)
    homepage -> city -> movie -> date -> collect options. Returns the shows
    for that date (theatre, time, availability, price when shown) and, for a
    few of them, the seat map summary: categories, prices, free seats and runs
    of adjacent free seats. It has no irreversible step and never clicks a
    seat.

``commit_workflow``
    opens the seat map of ONE chosen option, selects exactly the seats the
    user chose, then skip food -> contact details -> verify. Contact details
    and everything after stay behind the safety gate (dry run by default,
    approval per job). It cannot start without a chosen option.

Both reuse the step loop of :class:`BookingWorkflow` (checkpoints, cancel,
safety gate, recovery), which stays registered for the one-shot flow.
"""

from __future__ import annotations

from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.explore.options import OPTIONS_KEY
from app.plugins.bookmyshow.steps.choose_date import ChooseDateStep
from app.plugins.bookmyshow.steps.choose_seats import ChooseSeatsStep
from app.plugins.bookmyshow.steps.collect_options import CollectOptionsStep
from app.plugins.bookmyshow.steps.contact_details import ContactDetailsStep
from app.plugins.bookmyshow.steps.open_chosen_show import OpenChosenShowStep
from app.plugins.bookmyshow.steps.open_homepage import OpenHomepageStep
from app.plugins.bookmyshow.steps.search_movie import SearchMovieStep
from app.plugins.bookmyshow.steps.select_city import SelectCityStep
from app.plugins.bookmyshow.steps.select_movie import SelectMovieStep
from app.plugins.bookmyshow.steps.skip_food import SkipFoodStep
from app.plugins.bookmyshow.steps.verify_booking import VerifyBookingStep
from app.plugins.bookmyshow.workflows.booking_workflow import BookingWorkflow


class ExploreWorkflow(BookingWorkflow):
    workflow_name = "explore_workflow"

    def _build_steps(self) -> list:
        return [
            OpenHomepageStep(),
            SelectCityStep(),
            SearchMovieStep(),
            SelectMovieStep(),
            ChooseDateStep(),
            CollectOptionsStep(),
        ]

    def _completion_problem(self, context: WorkflowContext) -> str | None:
        if OPTIONS_KEY not in context.state:
            return "Explore finished without collecting options; run it again."
        return None

    def _extra_data(self, context: WorkflowContext) -> dict:
        return {
            "options": list(context.state.get(OPTIONS_KEY) or []),
            # Which language the shows are in, what else was offered, and a
            # note when it is not the one asked for (M18).
            "language": context.state.get("show_language"),
            # Things the user should know about these options; the
            # conversation adds them to its reply.
            "notes": [note] if (note := (context.state.get("show_language") or {}).get("note")) else [],
        }


class CommitWorkflow(BookingWorkflow):
    workflow_name = "commit_workflow"

    def _build_steps(self) -> list:
        return [
            OpenChosenShowStep(),
            ChooseSeatsStep(),
            SkipFoodStep(),
            ContactDetailsStep(),
            VerifyBookingStep(),
        ]

    def _check_input(self, context: WorkflowContext) -> str | None:
        option = context.input_data.get("chosen_option")
        if not isinstance(option, dict) or not option.get("option_id"):
            return "A commit needs a chosen option from an explore job; none was given."
        if not (option.get("seat_map") or {}).get("seat_layout_url"):
            return "The chosen option has no explored seat map; the commit cannot start."
        seats = context.input_data.get("chosen_seats")
        request = context.input_data.get("booking_request")
        if not seats or len(seats) != getattr(request, "ticket_count", None):
            return "A commit needs exactly one chosen seat per ticket."
        return None

    def _extra_data(self, context: WorkflowContext) -> dict:
        option = context.input_data.get("chosen_option") or {}
        return {
            "option_id": option.get("option_id"),
            "chosen_seats": list(context.input_data.get("chosen_seats") or []),
        }
