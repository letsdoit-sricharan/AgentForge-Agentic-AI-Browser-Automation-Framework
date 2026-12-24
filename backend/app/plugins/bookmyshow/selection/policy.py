"""
Deterministic movie, theatre, showtime and seat selection (constraint solving).

No model chooses here. On a valid observation every decision has exactly one
of three outcomes (``SelectionDecision.outcome``):

* ``selected``    one option satisfies every constraint and is chosen;
* ``ask``         several options satisfy the constraints and nothing the user
                  said separates them (status AMBIGUOUS): the candidates are
                  the choices to offer;
* ``unavailable`` no option satisfies the constraints (UNAVAILABLE,
                  NO_CANDIDATES, INSUFFICIENT_SEATS): the reason names the
                  constraint that ruled them out. Nothing is substituted.

The remaining statuses (a blocking dialog, an unknown page, the payment
boundary, a stale or malformed id) mean the page could not be judged at all:
outcome ``not_evaluated``.

Rules:

1. A named theatre, time or seat is binding (HARD) unless the user softened it
   ("prefer PVR", or ``*_hardness='soft'``). A soft preference narrows the
   choice when it can be met; when it cannot, the feasible options are
   offered (ask), never picked.
2. The time window (earliest/latest) and the price limit are hard. A price the
   page does not show cannot pass a price limit at the seat stage; on the
   showtimes page it is checked only when shown (the seat stage checks again).
3. N tickets need N free seats side by side in one row (consecutive numbers).
   Seats are never split. Among the blocks that satisfy the constraints the
   policy picks: the cheapest category, then the block nearest the middle of
   its row, then the first row. A seat preference only filters.
4. Showtimes and theatres are never picked by rank alone: if several remain,
   ask.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from enum import Enum

from app.plugins.bookmyshow.state.booking_state import (
    BookingConstraints,
    BookingObservation,
    BrowserStage,
    Candidate,
    Hardness,
    Preference,
)


class SelectionStatus(str, Enum):
    SELECTED = "selected"
    AMBIGUOUS = "ambiguous"
    UNAVAILABLE = "unavailable"
    NO_CANDIDATES = "no_candidates"
    STALE = "stale"
    INVALID = "invalid"
    BLOCKED_BY_DIALOG = "blocked_by_dialog"
    INSUFFICIENT_OBSERVATION = "insufficient_observation"
    POSTCONDITION_FAILED = "postcondition_failed"
    INSUFFICIENT_SEATS = "insufficient_seats"
    PAYMENT_BLOCKED = "payment_blocked"


class Outcome(str, Enum):
    SELECTED = "selected"
    ASK = "ask"
    UNAVAILABLE = "unavailable"
    NOT_EVALUATED = "not_evaluated"


_OUTCOMES = {
    SelectionStatus.SELECTED: Outcome.SELECTED,
    SelectionStatus.AMBIGUOUS: Outcome.ASK,
    SelectionStatus.UNAVAILABLE: Outcome.UNAVAILABLE,
    SelectionStatus.NO_CANDIDATES: Outcome.UNAVAILABLE,
    SelectionStatus.INSUFFICIENT_SEATS: Outcome.UNAVAILABLE,
}


@dataclass
class SelectionDecision:
    status: SelectionStatus
    reason: str
    candidates: list[Candidate] = field(default_factory=list)
    soft_fallback_used: bool = False

    @property
    def candidate(self) -> Candidate | None:
        if self.status == SelectionStatus.SELECTED and self.candidates:
            return self.candidates[0]
        return None

    @property
    def outcome(self) -> Outcome:
        return _OUTCOMES.get(self.status, Outcome.NOT_EVALUATED)


def _norm(value: str | None) -> str:
    return "".join(ch for ch in (value or "").lower() if ch.isalnum())


def _blocks(observation: BookingObservation) -> SelectionDecision | None:
    if any(dialog.blocking for dialog in observation.dialogs):
        names = ", ".join(dialog.name for dialog in observation.dialogs) or "unnamed"
        return SelectionDecision(
            status=SelectionStatus.BLOCKED_BY_DIALOG,
            reason=f"A visible dialog is blocking selection: {names}.",
        )
    if observation.stage in (BrowserStage.UNKNOWN, BrowserStage.UNSUPPORTED) or not observation.sufficient:
        return SelectionDecision(
            status=SelectionStatus.INSUFFICIENT_OBSERVATION,
            reason=observation.insufficiency_reason or "The observation is not sufficient for selection.",
        )
    if observation.stage == BrowserStage.PAYMENT_BOUNDARY:
        return SelectionDecision(
            status=SelectionStatus.PAYMENT_BLOCKED,
            reason="The page is already at the payment boundary. Autonomous selection stops here.",
        )
    return None


def _require_stage(observation: BookingObservation, stage: BrowserStage, what: str) -> SelectionDecision | None:
    blocked = _blocks(observation)
    if blocked:
        return blocked
    if observation.stage != stage:
        return SelectionDecision(
            status=SelectionStatus.INSUFFICIENT_OBSERVATION,
            reason=f"{what} requires the {stage.value} stage. Observed stage: {observation.stage.value}.",
        )
    return None


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------
_CLOCK_RE = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(AM|PM)?\b", re.IGNORECASE)


def parse_time_minutes(value: str | None) -> int | None:
    """Parse clock time like '7 PM', '07:30 PM', or '19:30' into minutes since midnight."""
    if not value:
        return None
    m = _CLOCK_RE.search(value.strip())
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    ampm = (m.group(3) or "").upper()
    if minute < 0 or minute > 59 or hour > 23:
        return None
    if ampm == "PM" and hour < 12:
        hour += 12
    elif ampm == "AM" and hour == 12:
        hour = 0
    return hour * 60 + minute


def _show_minutes(candidate: Candidate) -> int | None:
    return parse_time_minutes(candidate.show_time or candidate.label)


def _time_match_score(preference: str, candidate: Candidate) -> int:
    wanted = _norm(preference)
    observed = _norm(candidate.show_time or candidate.label)
    label_norm = _norm(candidate.label)
    if not wanted:
        return 0
    if wanted == observed:
        return 2
    wanted_mins = parse_time_minutes(preference)
    cand_mins = _show_minutes(candidate)
    if wanted_mins is not None and cand_mins is not None and wanted_mins == cand_mins:
        return 2
    if wanted in label_norm:
        return 1
    return 0


def _time_matches(preference: str, candidate: Candidate) -> bool:
    return _time_match_score(preference, candidate) > 0


def _theatre_match_score(preference: str, candidate: Candidate) -> int:
    wanted = _norm(preference)
    observed = _norm(candidate.theatre_label or candidate.label)
    if not wanted or not observed:
        return 0
    if wanted == observed:
        return 2
    if wanted in observed or observed in wanted:
        return 1
    return 0


def _theatre_matches(preference: str, candidate: Candidate) -> bool:
    return _theatre_match_score(preference, candidate) > 0


def _value(pref: Preference) -> str | None:
    if pref.hardness == Hardness.UNSPECIFIED or not pref.value:
        return None
    if _norm(pref.value) in {"any", "unspecified"}:
        return None
    return pref.value


def _window(constraints: BookingConstraints) -> tuple[int | None, int | None]:
    return parse_time_minutes(constraints.earliest_time), parse_time_minutes(constraints.latest_time)


def _in_window(candidate: Candidate, constraints: BookingConstraints) -> bool:
    lo, hi = _window(constraints)
    if lo is None and hi is None:
        return True
    minutes = _show_minutes(candidate)
    if minutes is None:
        return False  # a show whose time cannot be read cannot be shown to be in the window
    return (lo is None or minutes >= lo) and (hi is None or minutes <= hi)


def _window_text(constraints: BookingConstraints) -> str:
    lo, hi = constraints.earliest_time, constraints.latest_time
    if lo and hi:
        return f"between {lo} and {hi}"
    return f"from {lo}" if lo else f"until {hi}"


def _price_ok(candidate: Candidate, constraints: BookingConstraints, *, unknown_ok: bool) -> bool:
    if constraints.max_price is None:
        return True
    if candidate.price is None:
        return unknown_ok
    return candidate.price <= constraints.max_price


def _money(value: float) -> str:
    return f"₹{value:g}"


# "Around 9 pm": a show this many minutes either side still fits.
SOFT_TIME_MINUTES = 90


def _near(preference: str, candidate: Candidate) -> bool:
    wanted, minutes = parse_time_minutes(preference), _show_minutes(candidate)
    if wanted is None or minutes is None:
        return _time_matches(preference, candidate)
    return abs(minutes - wanted) <= SOFT_TIME_MINUTES


def show_satisfies(candidate: Candidate, constraints: BookingConstraints) -> bool:
    """Whether one listed show meets the request's showtime constraints (availability aside).

    A firm time must be the show's time; a soft one ("around 9 pm") accepts
    shows within ``SOFT_TIME_MINUTES``. A soft theatre ("PVR if possible")
    never rules a show out. Within what fits, shows are ranked by closeness
    (see ``explore.options.inspection_order``).
    """
    theatre = _value(constraints.theatre)
    time = _value(constraints.show_time)
    if theatre and constraints.theatre.hardness == Hardness.HARD and not _theatre_matches(theatre, candidate):
        return False
    if time and constraints.show_time.hardness == Hardness.HARD and not _time_matches(time, candidate):
        return False
    if time and constraints.show_time.hardness == Hardness.SOFT and not _near(time, candidate):
        return False
    return _in_window(candidate, constraints) and _price_ok(candidate, constraints, unknown_ok=True)


def describe(candidate: Candidate) -> str:
    """How a candidate is shown to the user in a question or an explanation."""
    if candidate.kind == "showtime" and candidate.theatre_label:
        return f"{candidate.theatre_label}, {candidate.show_time or candidate.label}"
    return candidate.label


def _listing(candidates: list[Candidate], limit: int = 8) -> str:
    names = [describe(c) for c in candidates[:limit]]
    more = len(candidates) - len(names)
    return "; ".join(names) + (f"; and {more} more" if more > 0 else "")


# ---------------------------------------------------------------------------
# Enumeration and ranking
# ---------------------------------------------------------------------------
def enumerate_theatre_candidates(observation: BookingObservation) -> list[Candidate]:
    """Enumerate observed theatre candidates, deriving from showtimes only if unnamed."""
    labelled = list(observation.theatre_candidates)
    if not labelled:
        seen: set[str] = set()
        for show in observation.showtime_candidates:
            if not show.theatre_label or show.theatre_label in seen:
                continue
            seen.add(show.theatre_label)
            labelled.append(_theatre_from_show(observation, show))
    return labelled


def _theatre_from_show(observation: BookingObservation, show: Candidate) -> Candidate:
    return Candidate(
        candidate_id=f"{observation.snapshot_id}:theatre:{_norm(show.theatre_label)}",
        snapshot_id=observation.snapshot_id,
        kind="theatre",
        label=show.theatre_label or "",
        dom_index=show.dom_index,
        available=show.available,
        theatre_label=show.theatre_label,
    )


def enumerate_showtime_candidates(observation: BookingObservation) -> list[Candidate]:
    """Enumerate observed showtime candidates from the current snapshot."""
    return list(observation.showtime_candidates)


def enumerate_seat_candidates(observation: BookingObservation) -> list[Candidate]:
    """Enumerate observed identified seat candidates from the current snapshot."""
    return list(observation.seat_candidates)


def _rank_key_showtime(candidate: Candidate, constraints: BookingConstraints) -> tuple[int, int, int, int, float]:
    theatre_pref = _value(constraints.theatre)
    time_pref = _value(constraints.show_time)
    t_score = _time_match_score(time_pref, candidate) if time_pref else 0
    th_score = _theatre_match_score(theatre_pref, candidate) if theatre_pref else 0
    avail_score = 1 if candidate.available is True else 0
    proximity = 0
    if time_pref:
        wanted_mins = parse_time_minutes(time_pref)
        cand_mins = _show_minutes(candidate)
        if wanted_mins is not None and cand_mins is not None:
            proximity = -abs(cand_mins - wanted_mins)
    return (t_score, th_score, proximity, avail_score, -(candidate.price if candidate.price is not None else 0.0))


def rank_showtime_candidates(
    candidates: list[Candidate],
    constraints: BookingConstraints,
) -> list[Candidate]:
    """Order showtimes by how well they match the request (for presenting choices)."""
    return sorted(candidates, key=lambda c: _rank_key_showtime(c, constraints), reverse=True)


def _top_ranked_group(candidates: list[Candidate], score_fn) -> list[Candidate]:
    if not candidates:
        return []
    scored = [(score_fn(c), c) for c in candidates]
    best_score = max(score for score, _ in scored)
    return [c for score, c in scored if score == best_score]


# ---------------------------------------------------------------------------
# Showtimes and theatres
# ---------------------------------------------------------------------------
@dataclass
class _Solved:
    """Shows that satisfy every constraint, or the decision explaining why none do."""

    shows: list[Candidate]
    unmet_soft: list[str]
    refusal: SelectionDecision | None = None


def _solve_showtimes(observation: BookingObservation, constraints: BookingConstraints) -> _Solved:
    pool = enumerate_showtime_candidates(observation)
    if constraints.show_date and any(item.date_label for item in pool):
        pool = [item for item in pool if item.date_label in (None, constraints.show_date)]
    if not pool:
        return _Solved([], [], SelectionDecision(
            status=SelectionStatus.NO_CANDIDATES,
            reason="No showtimes are listed on this page.",
        ))

    unmet_soft: list[str] = []
    shows = list(pool)

    def narrow(pref: Preference, matches, what: str) -> SelectionDecision | None:
        nonlocal shows
        wanted = _value(pref)
        if not wanted:
            return None
        matched = [item for item in shows if matches(wanted, item)]
        if matched:
            shows = matched
            return None
        if pref.hardness == Hardness.HARD:
            return SelectionDecision(
                status=SelectionStatus.UNAVAILABLE,
                reason=(
                    f"No show {what} '{wanted}' is listed. Listed: {_listing(shows)}. "
                    "No other show was substituted."
                ),
                candidates=rank_showtime_candidates(shows, constraints),
            )
        unmet_soft.append(f"{what} '{wanted}'")
        return None

    refusal = (
        narrow(constraints.theatre, _theatre_matches, "at")
        or narrow(constraints.show_time, _time_matches, "at time")
    )
    if refusal:
        return _Solved([], unmet_soft, refusal)

    if constraints.earliest_time or constraints.latest_time:
        timed = [item for item in shows if _in_window(item, constraints)]
        if not timed:
            return _Solved([], unmet_soft, SelectionDecision(
                status=SelectionStatus.UNAVAILABLE,
                reason=(
                    f"No matching show starts {_window_text(constraints)}. "
                    f"Matching shows: {_listing(shows)}. No other show was substituted."
                ),
                candidates=rank_showtime_candidates(shows, constraints),
            ))
        shows = timed

    if constraints.max_price is not None:
        priced = [item for item in shows if _price_ok(item, constraints, unknown_ok=True)]
        if not priced:
            return _Solved([], unmet_soft, SelectionDecision(
                status=SelectionStatus.UNAVAILABLE,
                reason=(
                    f"Every matching show costs more than {_money(constraints.max_price)} a ticket. "
                    "No other show was substituted."
                ),
                candidates=rank_showtime_candidates(shows, constraints),
            ))
        shows = priced

    bookable = [item for item in shows if item.available is True]
    if not bookable:
        sold = [item for item in shows if item.available is False]
        what = "sold out" if sold and len(sold) == len(shows) else "sold out or not confirmed as bookable"
        return _Solved([], unmet_soft, SelectionDecision(
            status=SelectionStatus.UNAVAILABLE,
            reason=f"The matching show(s) are {what}: {_listing(shows)}. No other show was substituted.",
            candidates=shows,
        ))
    return _Solved(bookable, unmet_soft)


def _soft_question(solved: _Solved, choices: list[Candidate], kind: str) -> SelectionDecision:
    return SelectionDecision(
        status=SelectionStatus.AMBIGUOUS,
        reason=(
            f"The preferred {', '.join(solved.unmet_soft)} is not available. "
            f"Choose another {kind} or change the request."
        ),
        candidates=choices,
        soft_fallback_used=True,
    )


def select_showtime(
    observation: BookingObservation,
    constraints: BookingConstraints,
) -> SelectionDecision:
    refused = _require_stage(observation, BrowserStage.SHOWTIME_SELECTION, "Showtime selection")
    if refused:
        return refused

    solved = _solve_showtimes(observation, constraints)
    if solved.refusal:
        return solved.refusal
    ranked = rank_showtime_candidates(solved.shows, constraints)
    if solved.unmet_soft:
        return _soft_question(solved, ranked, "show")

    theatre_pref = _value(constraints.theatre)
    time_pref = _value(constraints.show_time)
    top = _top_ranked_group(
        ranked,
        lambda c: (
            _time_match_score(time_pref, c) if time_pref else 0,
            _theatre_match_score(theatre_pref, c) if theatre_pref else 0,
        ),
    )
    if len(top) > 1:
        return SelectionDecision(
            status=SelectionStatus.AMBIGUOUS,
            reason=f"{len(top)} shows match the request. Which one?",
            candidates=top,
        )
    return SelectionDecision(
        status=SelectionStatus.SELECTED,
        reason=f"Selected the only matching show: {describe(top[0])}.",
        candidates=top,
    )


def select_theatre(
    observation: BookingObservation,
    constraints: BookingConstraints,
) -> SelectionDecision:
    """The theatre with a show that satisfies the request.

    Judged from the listed shows when they name their theatre, so a time,
    window or price constraint narrows the theatres too.
    """
    refused = _require_stage(observation, BrowserStage.SHOWTIME_SELECTION, "Theatre selection")
    if refused:
        return refused

    labelled = enumerate_theatre_candidates(observation)
    if not labelled:
        return SelectionDecision(
            status=SelectionStatus.NO_CANDIDATES,
            reason="No theatre name was visible, so a theatre was not assumed.",
        )

    theatre_pref = _value(constraints.theatre)
    if any(show.theatre_label for show in observation.showtime_candidates):
        solved = _solve_showtimes(observation, constraints)
        if solved.refusal:
            return replace(solved.refusal, candidates=[])
        theatres: list[Candidate] = []
        for show in solved.shows:
            if not show.theatre_label or any(_norm(t.label) == _norm(show.theatre_label) for t in theatres):
                continue
            named = [t for t in labelled if _norm(t.label) == _norm(show.theatre_label)]
            theatres.append(named[0] if named else _theatre_from_show(observation, show))
        if solved.unmet_soft:
            return _soft_question(solved, theatres, "theatre")
    else:
        # The page did not tie shows to theatres: judge the theatre names alone.
        theatres = labelled
        if theatre_pref:
            matched = [t for t in labelled if _theatre_matches(theatre_pref, t)]
            if not matched and constraints.theatre.hardness == Hardness.HARD:
                return SelectionDecision(
                    status=SelectionStatus.UNAVAILABLE,
                    reason=(
                        f"Theatre '{theatre_pref}' is not listed. Listed: {_listing(labelled)}. "
                        "No other theatre was substituted."
                    ),
                )
            if not matched:
                return SelectionDecision(
                    status=SelectionStatus.AMBIGUOUS,
                    reason=f"The preferred theatre '{theatre_pref}' is not listed. Choose another theatre.",
                    candidates=labelled,
                    soft_fallback_used=True,
                )
            theatres = matched

    if theatre_pref:
        theatres = _top_ranked_group(theatres, lambda c: _theatre_match_score(theatre_pref, c))
    if len(theatres) == 1:
        return SelectionDecision(
            status=SelectionStatus.SELECTED,
            reason=f"Theatre '{theatres[0].label}' is the only one with a matching show.",
            candidates=theatres,
        )
    return SelectionDecision(
        status=SelectionStatus.AMBIGUOUS,
        reason=f"{len(theatres)} theatres have a matching show. Which one?",
        candidates=theatres,
    )


def with_theatre(constraints: BookingConstraints, theatre: str) -> BookingConstraints:
    """Constraints narrowed to a theatre already chosen (by the policy or the user)."""
    return replace(constraints, theatre=Preference(value=theatre, hardness=Hardness.HARD))


# ---------------------------------------------------------------------------
# Movies (search suggestions)
# ---------------------------------------------------------------------------
@dataclass
class TitleMatch:
    status: SelectionStatus
    reason: str
    index: int | None = None
    options: list[str] = field(default_factory=list)
    indices: list[int] = field(default_factory=list)  # position of each option in the results

    @property
    def outcome(self) -> Outcome:
        return _OUTCOMES.get(self.status, Outcome.NOT_EVALUATED)


# How close a misspelt title must be to a shown one to ask "did you mean".
CLOSE_TITLE = 0.8


def _title_words(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]", " ", (text or "").lower())).strip()


def match_movie_title(results: list[str], wanted: str) -> TitleMatch:
    """Pick the search suggestion for ``wanted``: one exact title, else one containing it.

    ``results`` are the suggestion texts (title on the first line). Two exact
    titles, or no exact title and several containing the name, is a question;
    so is a title that is only close to the name (a misspelling: "did you
    mean"). No title containing or close to the name is unavailable.
    """
    target = _title_words(wanted)
    titles = [(i, _title_words((text or "").strip().split("\n")[0])) for i, text in enumerate(results) if text]
    if not target or not titles:
        return TitleMatch(SelectionStatus.NO_CANDIDATES, f"No search suggestions were shown for '{wanted}'.")

    exact = [i for i, title in titles if title == target]
    found = exact or [i for i, title in titles if target in title]
    options = [" - ".join(line.strip() for line in (results[i] or "").strip().split("\n") if line.strip()) for i in found]
    if not found:
        close = [i for i, title in titles if SequenceMatcher(None, target, title).ratio() >= CLOSE_TITLE]
        if close:
            options = [" - ".join(line.strip() for line in (results[i] or "").strip().split("\n") if line.strip()) for i in close]
            return TitleMatch(
                SelectionStatus.AMBIGUOUS,
                f"No movie is called '{wanted}'. Did you mean one of these?",
                options=options,
                indices=close,
            )
        shown = ", ".join(title for _, title in titles[:8])
        return TitleMatch(
            SelectionStatus.UNAVAILABLE,
            f"No suggestion matches the movie '{wanted}'. Shown: {shown}. No other movie was substituted.",
        )
    if len(found) == 1:
        kind = "exactly" if exact else "as part of its title"
        return TitleMatch(
            SelectionStatus.SELECTED,
            f"'{options[0]}' is the only suggestion naming '{wanted}' {kind}.",
            index=found[0],
            options=options,
            indices=found,
        )
    return TitleMatch(
        SelectionStatus.AMBIGUOUS,
        f"{len(found)} movies match '{wanted}'. Which one?",
        options=options,
        indices=found,
    )


# ---------------------------------------------------------------------------
# Answers to a question
# ---------------------------------------------------------------------------
def resolve_answer(answer: str | None, options: list[str]) -> int | None:
    """Index of the option the user's answer names: its number, or its text.

    The text must equal one option (letters and digits compared), or be
    contained in exactly one.
    """
    text = (answer or "").strip()
    if not text or not options:
        return None
    if text.isdigit():  # a bare number is a choice number, never part of a name
        return int(text) - 1 if 1 <= int(text) <= len(options) else None
    wanted = _norm(text)
    if not wanted:
        return None
    exact = [i for i, option in enumerate(options) if _norm(option) == wanted]
    if len(exact) == 1:
        return exact[0]
    contained = [i for i, option in enumerate(options) if wanted in _norm(option)]
    return contained[0] if len(contained) == 1 else None


def apply_answer(decision: SelectionDecision, answer: str | None) -> SelectionDecision:
    """Settle a question (AMBIGUOUS) with the user's answer; anything else is unchanged.

    An answer that names no single choice leaves the question open, with a
    note, so the user is asked again.
    """
    if decision.status != SelectionStatus.AMBIGUOUS or not answer:
        return decision
    index = resolve_answer(answer, [describe(c) for c in decision.candidates])
    if index is None:
        return replace(
            decision,
            reason=f"The answer '{answer}' did not name one of the choices. {decision.reason}",
        )
    chosen = decision.candidates[index]
    return SelectionDecision(
        status=SelectionStatus.SELECTED,
        reason=f"Selected {describe(chosen)}, as the user answered.",
        candidates=[chosen],
    )


def question(decision: SelectionDecision) -> str:
    """The question for an AMBIGUOUS decision, with numbered choices."""
    choices = "\n".join(f"{i}. {describe(c)}" for i, c in enumerate(decision.candidates, 1))
    return f"{decision.reason}\n{choices}\nAnswer with a number or a name."


# ---------------------------------------------------------------------------
# Candidate ids
# ---------------------------------------------------------------------------
def resolve_candidate(observation: BookingObservation, candidate_id: str) -> SelectionDecision:
    if not isinstance(candidate_id, str) or not candidate_id.strip():
        return SelectionDecision(
            status=SelectionStatus.INVALID,
            reason="Candidate identifier must be a non-empty string.",
        )
    parts = candidate_id.split(":", 2)
    if len(parts) != 3 or not parts[0] or parts[1] not in {"date", "theatre", "showtime", "seat"} or not parts[2]:
        return SelectionDecision(
            status=SelectionStatus.INVALID,
            reason=f"Candidate identifier '{candidate_id}' is malformed.",
        )
    if parts[0] != observation.snapshot_id:
        return SelectionDecision(
            status=SelectionStatus.STALE,
            reason="The candidate belongs to a different observation snapshot.",
        )
    found = [
        item
        for item in (
            *observation.date_candidates,
            *observation.theatre_candidates,
            *observation.showtime_candidates,
            *observation.seat_candidates,
        )
        if item.candidate_id == candidate_id
    ]
    if not found:
        return SelectionDecision(
            status=SelectionStatus.INVALID,
            reason=f"Candidate '{candidate_id}' is not in the current observation.",
        )
    return SelectionDecision(
        status=SelectionStatus.SELECTED,
        reason="Candidate is present in the current observation.",
        candidates=found,
    )


def candidate_still_current(candidate: Candidate, fresh: BookingObservation) -> bool:
    """A later snapshot is current only when the same index still shows the same label."""
    for item in (
        *fresh.showtime_candidates,
        *fresh.seat_candidates,
        *fresh.theatre_candidates,
        *fresh.date_candidates,
    ):
        if item.kind == candidate.kind and item.dom_index == candidate.dom_index and item.label == candidate.label:
            return item.available is not False
    return False


# ---------------------------------------------------------------------------
# Seats
# ---------------------------------------------------------------------------
def _seat_matches(preference: str, candidate: Candidate) -> bool:
    wanted = _norm(preference)
    if not wanted:
        return False
    haystack = _norm(" ".join(
        part for part in (candidate.category, candidate.seat_row, candidate.label) if part
    ))
    aliases = {
        "center": "middle",
        "centre": "middle",
    }
    wanted = aliases.get(wanted, wanted)
    return wanted in haystack


def _seat_number(seat: Candidate) -> int | None:
    number = seat.seat_number or ""
    return int(number) if number.isdigit() else None


def adjacent_blocks(seats: list[Candidate], size: int) -> list[list[Candidate]]:
    """Every run of ``size`` seats with consecutive numbers in one row (overlapping).

    Consecutive numbers are taken as side by side; an aisle the page does not
    mark (same numbering across a gap) is not detected.
    """
    if size < 1:
        return []
    by_row: dict[str, list[Candidate]] = {}
    for seat in seats:
        if seat.seat_row and _seat_number(seat) is not None:
            by_row.setdefault(seat.seat_row, []).append(seat)
    blocks: list[list[Candidate]] = []
    for row in by_row:  # first-seen order: the page's row order
        row_seats = sorted(by_row[row], key=lambda s: _seat_number(s) or 0)
        for start in range(len(row_seats) - size + 1):
            block = row_seats[start:start + size]
            first = _seat_number(block[0]) or 0
            if all(_seat_number(s) == first + k for k, s in enumerate(block)):
                blocks.append(block)
    return blocks


def adjacent_runs(seats: list[Candidate], minimum: int) -> list[list[str]]:
    """Maximal runs of free seats side by side in one row, at least ``minimum`` long."""
    by_row: dict[str, list[Candidate]] = {}
    for seat in seats:
        if seat.seat_row and _seat_number(seat) is not None:
            by_row.setdefault(seat.seat_row, []).append(seat)
    runs: list[list[str]] = []
    for row in sorted(by_row):
        run: list[Candidate] = []
        for seat in sorted(by_row[row], key=lambda s: _seat_number(s) or 0):
            if run and _seat_number(seat) != (_seat_number(run[-1]) or 0) + 1:
                if len(run) >= minimum:
                    runs.append([s.label for s in run])
                run = []
            run.append(seat)
        if len(run) >= minimum:
            runs.append([s.label for s in run])
    return runs


def _block_key(block: list[Candidate], row_numbers: dict[str, tuple[int, int]], row_order: dict[str, int]):
    prices = [s.price for s in block]
    price = sum(p for p in prices if p is not None) if all(p is not None for p in prices) else float("inf")
    row = block[0].seat_row or ""
    low, high = row_numbers.get(row, (0, 0))
    middle = (low + high) / 2
    centre = (sum(_seat_number(s) or 0 for s in block) / len(block))
    return (price, abs(centre - middle), row_order.get(row, 0))


def select_seats(
    observation: BookingObservation,
    constraints: BookingConstraints,
) -> SelectionDecision:
    refused = _require_stage(observation, BrowserStage.SEAT_SELECTION, "Seat selection")
    if refused:
        return refused
    if observation.anonymous_seat_count and not observation.seat_candidates:
        return SelectionDecision(
            status=SelectionStatus.INSUFFICIENT_OBSERVATION,
            reason=observation.insufficiency_reason or "Seat shapes had no identifiers.",
        )

    count = constraints.ticket_count
    if count is None or count < 1:
        return SelectionDecision(
            status=SelectionStatus.INSUFFICIENT_OBSERVATION,
            reason="Ticket count is unspecified, so seats were not chosen.",
        )

    pool = [item for item in observation.seat_candidates if item.available is True and item.dom_index]
    preference = _value(constraints.seat)
    if preference:
        matched = [item for item in pool if _seat_matches(preference, item)]
        if not matched:
            return SelectionDecision(
                status=SelectionStatus.UNAVAILABLE,
                reason=f"No free seat matches '{preference}'. Other seats were not substituted.",
            )
        pool = matched

    if constraints.max_price is not None and len(pool) >= count:
        priced = [item for item in pool if _price_ok(item, constraints, unknown_ok=False)]
        if not priced and all(s.price is None for s in pool):
            return SelectionDecision(
                status=SelectionStatus.UNAVAILABLE,
                reason=(
                    "The seat prices cannot be read on the page, so no seat can be checked "
                    f"against the limit of {_money(constraints.max_price)} a ticket. Nothing was selected."
                ),
            )
        if not priced:
            cheapest = min((s.price for s in pool if s.price is not None), default=None)
            seen = f" The cheapest matching free seat costs {_money(cheapest)}." if cheapest is not None else ""
            return SelectionDecision(
                status=SelectionStatus.UNAVAILABLE,
                reason=(
                    f"No free seat costs {_money(constraints.max_price)} or less.{seen} "
                    "Other seats were not substituted."
                ),
            )
        pool = priced

    if len(pool) < count:
        return SelectionDecision(
            status=SelectionStatus.INSUFFICIENT_SEATS,
            reason=f"Need {count} free seats that match the request; only {len(pool)} are free.",
            candidates=pool,
        )

    blocks = adjacent_blocks(pool, count)
    if not blocks:
        return SelectionDecision(
            status=SelectionStatus.UNAVAILABLE,
            reason=(
                f"{len(pool)} matching seats are free, but no {count} of them are side by side "
                "in one row. Seats were not split."
            ),
            candidates=pool,
        )

    # Every seat of a row, free or not, gives the row's middle.
    row_numbers: dict[str, tuple[int, int]] = {}
    row_order: dict[str, int] = {}
    for seat in observation.seat_candidates:
        number = _seat_number(seat)
        if not seat.seat_row or number is None:
            continue
        row_order.setdefault(seat.seat_row, len(row_order))
        low, high = row_numbers.get(seat.seat_row, (number, number))
        row_numbers[seat.seat_row] = (min(low, number), max(high, number))

    best = min(blocks, key=lambda block: _block_key(block, row_numbers, row_order))
    labels = ", ".join(s.label for s in best)
    why = f"matching '{preference}'" if preference else "with no seat preference given"
    return SelectionDecision(
        status=SelectionStatus.SELECTED,
        reason=(
            f"Selected {labels}: {count} seat(s) side by side {why}, "
            "cheapest first, then nearest the middle of the row."
        ),
        candidates=list(best),
    )


def select_named_seats(
    observation: BookingObservation,
    labels: list[str],
    constraints: BookingConstraints,
) -> SelectionDecision:
    """Select exactly the seats the user chose (commit phase). Never substitutes.

    Every label must appear exactly once on the current seat map and be free.
    """
    refused = _require_stage(observation, BrowserStage.SEAT_SELECTION, "Seat selection")
    if refused:
        return refused
    count = constraints.ticket_count
    if count is None or len(labels) != count or len(set(labels)) != len(labels):
        return SelectionDecision(
            status=SelectionStatus.INVALID,
            reason=f"{len(labels)} distinct chosen seat(s) do not match the ticket count {count}.",
        )
    chosen: list[Candidate] = []
    missing: list[str] = []
    taken: list[str] = []
    for label in labels:
        found = [item for item in observation.seat_candidates if item.label == label and item.dom_index]
        if len(found) != 1:
            missing.append(label)
        elif found[0].available is not True:
            taken.append(label)
        else:
            chosen.append(found[0])
    if missing:
        return SelectionDecision(
            status=SelectionStatus.NO_CANDIDATES,
            reason=f"Chosen seat(s) not found exactly once on the seat map: {', '.join(missing)}.",
        )
    if taken:
        return SelectionDecision(
            status=SelectionStatus.UNAVAILABLE,
            reason=(
                f"Chosen seat(s) no longer free: {', '.join(taken)}. "
                "Other seats were not substituted."
            ),
        )
    # The price limit is checked on the live page, right before any click: a
    # seat whose price cannot be read cannot be shown to be within it.
    if constraints.max_price is not None:
        unknown = [item.label for item in chosen if item.price is None]
        if unknown:
            return SelectionDecision(
                status=SelectionStatus.UNAVAILABLE,
                reason=(
                    f"The price of seat(s) {', '.join(unknown)} cannot be read on the page, "
                    f"so it cannot be checked against the limit of {_money(constraints.max_price)} "
                    "a ticket. Nothing was selected."
                ),
            )
        dear = [item for item in chosen if not _price_ok(item, constraints, unknown_ok=False)]
        if dear:
            listed = ", ".join(f"{item.label} ({_money(item.price)})" for item in dear)
            return SelectionDecision(
                status=SelectionStatus.UNAVAILABLE,
                reason=(
                    f"Seat(s) {listed} cost more than the limit of "
                    f"{_money(constraints.max_price)} a ticket. Nothing was selected."
                ),
            )
    return SelectionDecision(
        status=SelectionStatus.SELECTED,
        reason=f"Selected the {count} chosen seat(s).",
        candidates=chosen,
    )
