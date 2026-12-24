"""
Typed BookMyShow booking state.

Unknown values stay None or Hardness.UNSPECIFIED. This module does not
invent cities, theatres, showtimes, prices, or seat identifiers.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from enum import Enum
from typing import Any


class BrowserStage(str, Enum):
    UNKNOWN = "unknown"
    HOMEPAGE = "homepage"
    CITY_SELECTION = "city_selection"
    MOVIE_SEARCH = "movie_search"
    MOVIE_DETAILS = "movie_details"
    SHOWTIME_SELECTION = "showtime_selection"
    SEAT_SELECTION = "seat_selection"
    FOOD = "food"
    CHECKOUT = "checkout"
    PAYMENT_BOUNDARY = "payment_boundary"
    UNSUPPORTED = "unsupported"


class Hardness(str, Enum):
    HARD = "hard"
    SOFT = "soft"
    UNSPECIFIED = "unspecified"


class ExecutionStatus(str, Enum):
    NOT_STARTED = "not_started"
    RUNNING = "running"
    BLOCKED = "blocked"
    FAILED = "failed"
    STOPPED_BEFORE_PAYMENT = "stopped_before_payment"
    COMPLETED = "completed"


@dataclass
class Preference:
    """A user constraint. Unspecified means the user did not provide a value."""

    value: str | None = None
    hardness: Hardness = Hardness.UNSPECIFIED


@dataclass
class BookingConstraints:
    city: Preference
    movie: Preference
    show_date: str | None
    ticket_count: int | None
    theatre: Preference
    show_time: Preference
    seat: Preference
    # Hard limits (M7). Times are clock strings ('6 PM', '21:30'); the price
    # is per ticket. None means no limit.
    earliest_time: str | None = None
    latest_time: str | None = None
    max_price: float | None = None


@dataclass
class Candidate:
    """A selectable option tied to one observation snapshot."""

    candidate_id: str
    snapshot_id: str
    kind: str
    label: str
    dom_index: str
    available: bool | None = None
    price: float | None = None
    theatre_label: str | None = None
    show_time: str | None = None
    date_label: str | None = None
    seat_row: str | None = None
    seat_number: str | None = None
    category: str | None = None
    evidence: str | None = None
    selected: bool | None = None


@dataclass
class DialogObservation:
    name: str
    text_excerpt: str
    blocking: bool = True


@dataclass
class BookingObservation:
    snapshot_id: str
    stage: BrowserStage
    url: str
    title: str
    observed_city: str | None
    observed_movie: str | None
    date_candidates: list[Candidate] = field(default_factory=list)
    theatre_candidates: list[Candidate] = field(default_factory=list)
    showtime_candidates: list[Candidate] = field(default_factory=list)
    seat_candidates: list[Candidate] = field(default_factory=list)
    dialogs: list[DialogObservation] = field(default_factory=list)
    sufficient: bool = False
    insufficiency_reason: str | None = None
    anonymous_seat_count: int = 0
    selected_dom_indexes: list[str] = field(default_factory=list)
    observed_theatre: str | None = None
    observed_show_time: str | None = None
    observed_date: str | None = None


@dataclass
class VerifiedSelection:
    candidate_id: str
    snapshot_id: str
    label: str
    kind: str
    verified: bool


def _to_plain(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, list):
        return [_to_plain(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _to_plain(v) for k, v in value.items()}
    return value


@dataclass
class BookingState:
    """Goal, constraints, and the latest grounded observation."""

    stage: BrowserStage
    goal_summary: str
    constraints: BookingConstraints
    observed_city: str | None = None
    observed_movie: str | None = None
    observation: BookingObservation | None = None
    selected_date: VerifiedSelection | None = None
    selected_theatre: VerifiedSelection | None = None
    selected_show: VerifiedSelection | None = None
    selected_seats: list[VerifiedSelection] = field(default_factory=list)
    visible_dialogs: list[DialogObservation] = field(default_factory=list)
    last_verified_action: str | None = None
    observation_version: int = 0
    snapshot_id: str | None = None
    execution_status: ExecutionStatus = ExecutionStatus.NOT_STARTED
    failure: str | None = None
    payment_boundary_reached: bool = False
    consequential_action_taken: bool = False

    @property
    def date_candidates(self) -> list[Candidate]:
        return list(self.observation.date_candidates) if self.observation else []

    @property
    def theatre_candidates(self) -> list[Candidate]:
        return list(self.observation.theatre_candidates) if self.observation else []

    @property
    def showtime_candidates(self) -> list[Candidate]:
        return list(self.observation.showtime_candidates) if self.observation else []

    @property
    def seat_candidates(self) -> list[Candidate]:
        return list(self.observation.seat_candidates) if self.observation else []

    def apply_observation(self, observation: BookingObservation) -> None:
        self.observation = observation
        self.stage = observation.stage
        self.snapshot_id = observation.snapshot_id
        self.observation_version += 1
        # A page that does not show the city or movie (e.g. the seat map)
        # keeps the last observed value; a page that shows a different one
        # replaces it.
        if observation.observed_city:
            self.observed_city = observation.observed_city
        if observation.observed_movie:
            self.observed_movie = observation.observed_movie
        self.visible_dialogs = list(observation.dialogs)
        if observation.stage == BrowserStage.PAYMENT_BOUNDARY:
            self.payment_boundary_reached = True

    def to_dict(self) -> dict[str, Any]:
        return _to_plain(asdict(self))


STATE_KEY = "booking_state"


_HARD_PREFIXES = ("only ", "must be ", "strictly ", "exact ", "exactly ")
_SOFT_PREFIXES = ("prefer ", "preferably ", "around ", "approx ", "approximately ", "near ")


def parse_constraint_preference(
    value: str | None,
    hardness_when_set: Hardness,
    explicit_hardness: str | None = None,
) -> Preference:
    """Normalize a constraint value and classify hard vs soft qualifier phrases."""
    if value is None or str(value).strip() == "":
        return Preference(value=None, hardness=Hardness.UNSPECIFIED)

    raw = str(value).strip()
    lowered = raw.lower()
    hardness = hardness_when_set

    if explicit_hardness:
        eh = str(explicit_hardness).strip().lower()
        if eh == Hardness.HARD.value:
            hardness = Hardness.HARD
        elif eh == Hardness.SOFT.value:
            hardness = Hardness.SOFT

    for prefix in _HARD_PREFIXES:
        if lowered.startswith(prefix):
            raw = raw[len(prefix):].strip()
            if not explicit_hardness:
                hardness = Hardness.HARD
            break
    else:
        for prefix in _SOFT_PREFIXES:
            if lowered.startswith(prefix):
                raw = raw[len(prefix):].strip()
                if not explicit_hardness:
                    hardness = Hardness.SOFT
                break

    if not raw:
        return Preference(value=None, hardness=Hardness.UNSPECIFIED)
    return Preference(value=raw, hardness=hardness)


def _preference(value: str | None, hardness_when_set: Hardness) -> Preference:
    return parse_constraint_preference(value, hardness_when_set)


def constraints_from_request(request: Any) -> BookingConstraints:
    """Map a BookingRequest onto constraints without filling missing preferences."""
    show_date = getattr(request, "show_date", None)
    if isinstance(show_date, date):
        show_date_text: str | None = show_date.isoformat()
    elif show_date:
        show_date_text = str(show_date)
    else:
        show_date_text = None

    ticket_count = getattr(request, "ticket_count", None)
    if ticket_count is not None:
        ticket_count = int(ticket_count)

    return BookingConstraints(
        city=parse_constraint_preference(getattr(request, "city", None), Hardness.HARD),
        movie=parse_constraint_preference(getattr(request, "movie", None), Hardness.HARD),
        show_date=show_date_text,
        ticket_count=ticket_count,
        # A named theatre, time or seat is binding unless the user softens it
        # ("prefer ...", or an explicit *_hardness of 'soft'): M7, no substitution.
        theatre=parse_constraint_preference(
            getattr(request, "preferred_theatre", None),
            Hardness.HARD,
            getattr(request, "theatre_hardness", None),
        ),
        show_time=parse_constraint_preference(
            getattr(request, "preferred_time", None),
            Hardness.HARD,
            getattr(request, "time_hardness", None),
        ),
        seat=parse_constraint_preference(
            getattr(request, "seat_preference", None),
            Hardness.HARD,
            getattr(request, "seat_hardness", None),
        ),
        earliest_time=_text_or_none(getattr(request, "earliest_time", None)),
        latest_time=_text_or_none(getattr(request, "latest_time", None)),
        max_price=ticket_price_limit(getattr(request, "max_price", None)),
    )


def ticket_price_limit(requested: Any = None) -> float:
    """The most one ticket may cost: the request's ``max_price``, never above
    ``settings.MAX_TICKET_PRICE`` (M14). A request cannot raise the ceiling."""
    from app.core.config import settings

    ceiling = float(settings.MAX_TICKET_PRICE)
    asked = _price_or_none(requested)
    return ceiling if asked is None else min(asked, ceiling)


def _text_or_none(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _price_or_none(value: Any) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


def booking_state_from_request(request: Any) -> BookingState:
    constraints = constraints_from_request(request)
    movie = constraints.movie.value or "unspecified movie"
    city = constraints.city.value or "unspecified city"
    when = constraints.show_date or "unspecified date"
    count = constraints.ticket_count if constraints.ticket_count is not None else "unspecified"
    return BookingState(
        stage=BrowserStage.UNKNOWN,
        goal_summary=f"Book {count} ticket(s) for {movie} in {city} on {when}.",
        constraints=constraints,
    )


def save_booking_state(context: Any, state: BookingState) -> None:
    """Store state on WorkflowContext and mirror safety flags for the orchestrator."""
    context.state[STATE_KEY] = state
    context.state["consequential_action_taken"] = state.consequential_action_taken
    context.state["payment_boundary_reached"] = state.payment_boundary_reached


def load_booking_state(context: Any) -> BookingState | None:
    state = context.state.get(STATE_KEY)
    if isinstance(state, BookingState):
        return state
    return None


def _candidate(data: dict[str, Any]) -> Candidate:
    return Candidate(**data)


def _selection(data: dict[str, Any] | None) -> VerifiedSelection | None:
    return VerifiedSelection(**data) if data else None


def _observation(data: dict[str, Any] | None) -> BookingObservation | None:
    if not data:
        return None
    data = dict(data)
    data["stage"] = BrowserStage(data["stage"])
    for key in ("date_candidates", "theatre_candidates", "showtime_candidates", "seat_candidates"):
        data[key] = [_candidate(c) for c in data.get(key) or []]
    data["dialogs"] = [DialogObservation(**d) for d in data.get("dialogs") or []]
    return BookingObservation(**data)


def booking_state_from_dict(data: dict[str, Any]) -> BookingState:
    """Inverse of :meth:`BookingState.to_dict` (used to resume a saved job)."""
    data = dict(data)
    constraints = dict(data["constraints"])
    for key in ("city", "movie", "theatre", "show_time", "seat"):
        pref = constraints[key]
        constraints[key] = Preference(value=pref["value"], hardness=Hardness(pref["hardness"]))
    data["constraints"] = BookingConstraints(**constraints)
    data["stage"] = BrowserStage(data["stage"])
    data["execution_status"] = ExecutionStatus(data["execution_status"])
    data["observation"] = _observation(data.get("observation"))
    for key in ("selected_date", "selected_theatre", "selected_show"):
        data[key] = _selection(data.get(key))
    data["selected_seats"] = [VerifiedSelection(**s) for s in data.get("selected_seats") or []]
    data["visible_dialogs"] = [DialogObservation(**d) for d in data.get("visible_dialogs") or []]
    return BookingState(**data)


def ensure_booking_state(context: Any, request: Any) -> BookingState:
    existing = load_booking_state(context)
    if existing is not None:
        return existing
    state = booking_state_from_request(request)
    save_booking_state(context, state)
    return state
