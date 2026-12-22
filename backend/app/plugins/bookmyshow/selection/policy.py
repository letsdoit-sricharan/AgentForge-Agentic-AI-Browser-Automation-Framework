"""
Deterministic theatre, showtime, and seat selection.

Phase 1 does not ask a model to choose. A preference is used only as a filter.
When more than one candidate remains, or the preferred option is absent, the
policy refuses to invent a selection.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import re

from app.plugins.bookmyshow.state.booking_state import (
    BookingConstraints,
    BookingObservation,
    BrowserStage,
    Candidate,
    Hardness,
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


def _time_match_score(preference: str, candidate: Candidate) -> int:
    wanted = _norm(preference)
    observed = _norm(candidate.show_time or candidate.label)
    label_norm = _norm(candidate.label)
    if not wanted:
        return 0
    if wanted == observed:
        return 2
    wanted_mins = parse_time_minutes(preference)
    cand_mins = parse_time_minutes(candidate.show_time or candidate.label)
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


def enumerate_theatre_candidates(observation: BookingObservation) -> list[Candidate]:
    """Enumerate observed theatre candidates, deriving from showtimes only if unnamed."""
    labelled = list(observation.theatre_candidates)
    if not labelled:
        seen: set[str] = set()
        for show in observation.showtime_candidates:
            if not show.theatre_label or show.theatre_label in seen:
                continue
            seen.add(show.theatre_label)
            labelled.append(
                Candidate(
                    candidate_id=f"{observation.snapshot_id}:theatre:{_norm(show.theatre_label)}",
                    snapshot_id=observation.snapshot_id,
                    kind="theatre",
                    label=show.theatre_label,
                    dom_index=show.dom_index,
                    available=show.available,
                    theatre_label=show.theatre_label,
                )
            )
    return labelled


def enumerate_showtime_candidates(observation: BookingObservation) -> list[Candidate]:
    """Enumerate observed showtime candidates from the current snapshot."""
    return list(observation.showtime_candidates)


def enumerate_seat_candidates(observation: BookingObservation) -> list[Candidate]:
    """Enumerate observed identified seat candidates from the current snapshot."""
    return list(observation.seat_candidates)


def _rank_key_showtime(candidate: Candidate, constraints: BookingConstraints) -> tuple[int, int, int, int, float]:
    theatre_pref = constraints.theatre.value if constraints.theatre.hardness != Hardness.UNSPECIFIED else None
    time_pref = constraints.show_time.value if constraints.show_time.hardness != Hardness.UNSPECIFIED else None
    t_score = _time_match_score(time_pref, candidate) if time_pref else 0
    th_score = _theatre_match_score(theatre_pref, candidate) if theatre_pref else 0
    avail_score = 1 if candidate.available is True else 0
    proximity = 0
    if time_pref:
        wanted_mins = parse_time_minutes(time_pref)
        cand_mins = parse_time_minutes(candidate.show_time or candidate.label)
        if wanted_mins is not None and cand_mins is not None:
            proximity = -abs(cand_mins - wanted_mins)
    return (t_score, th_score, proximity, avail_score, -(candidate.price if candidate.price is not None else 0.0))


def rank_showtime_candidates(
    candidates: list[Candidate],
    constraints: BookingConstraints,
) -> list[Candidate]:
    """Rank showtime candidates deterministically according to soft preferences."""
    return sorted(
        candidates,
        key=lambda c: _rank_key_showtime(c, constraints),
        reverse=True,
    )


def _top_ranked_group(
    candidates: list[Candidate],
    score_fn,
) -> list[Candidate]:
    if not candidates:
        return []
    scored = [(score_fn(c), c) for c in candidates]
    best_score = max(score for score, _ in scored)
    return [c for score, c in scored if score == best_score]


def select_theatre(
    observation: BookingObservation,
    constraints: BookingConstraints,
) -> SelectionDecision:
    blocked = _blocks(observation)
    if blocked:
        return blocked
    if observation.stage != BrowserStage.SHOWTIME_SELECTION:
        return SelectionDecision(
            status=SelectionStatus.INSUFFICIENT_OBSERVATION,
            reason=f"Theatre selection requires the showtime stage. Observed stage: {observation.stage.value}.",
        )

    labelled = enumerate_theatre_candidates(observation)
    if not labelled:
        return SelectionDecision(
            status=SelectionStatus.NO_CANDIDATES,
            reason="No theatre name was visible, so a theatre was not assumed.",
        )
    preference = constraints.theatre
    if preference.hardness == Hardness.UNSPECIFIED or not preference.value:
        if len(labelled) == 1:
            return SelectionDecision(
                status=SelectionStatus.SELECTED,
                reason="Exactly one theatre was observed, so it is the unambiguous selection.",
                candidates=[labelled[0]],
            )
        return SelectionDecision(
            status=SelectionStatus.AMBIGUOUS,
            reason="No theatre preference was provided and more than one theatre is possible.",
            candidates=list(labelled),
        )

    matches = [item for item in labelled if _theatre_matches(preference.value, item)]
    if not matches:
        if preference.hardness == Hardness.HARD:
            return SelectionDecision(
                status=SelectionStatus.UNAVAILABLE,
                reason=f"Hard theatre constraint '{preference.value}' was not in the observed theatres.",
            )
        # Soft preference: preserve feasible alternatives instead of returning UNAVAILABLE.
        if len(labelled) == 1:
            return SelectionDecision(
                status=SelectionStatus.SELECTED,
                reason=(
                    f"Soft preference '{preference.value}' was absent; "
                    f"selected the only feasible theatre '{labelled[0].label}'."
                ),
                candidates=[labelled[0]],
                soft_fallback_used=True,
            )
        return SelectionDecision(
            status=SelectionStatus.AMBIGUOUS,
            reason=(
                f"Soft preference '{preference.value}' was absent; "
                "feasible alternative theatres remain available."
            ),
            candidates=list(labelled),
            soft_fallback_used=True,
        )

    ranked = sorted(
        matches,
        key=lambda c: _theatre_match_score(preference.value or "", c),
        reverse=True,
    )
    top = _top_ranked_group(ranked, lambda c: _theatre_match_score(preference.value or "", c))
    if len(top) == 1:
        return SelectionDecision(
            status=SelectionStatus.SELECTED,
            reason=f"Theatre '{top[0].label}' matches the requested preference.",
            candidates=top,
        )
    return SelectionDecision(
        status=SelectionStatus.AMBIGUOUS,
        reason=f"More than one observed theatre matches '{preference.value}'.",
        candidates=ranked,
    )


def select_showtime(
    observation: BookingObservation,
    constraints: BookingConstraints,
) -> SelectionDecision:
    blocked = _blocks(observation)
    if blocked:
        return blocked
    if observation.stage != BrowserStage.SHOWTIME_SELECTION:
        return SelectionDecision(
            status=SelectionStatus.INSUFFICIENT_OBSERVATION,
            reason=f"Showtime selection requires the showtime stage. Observed stage: {observation.stage.value}.",
        )

    pool = enumerate_showtime_candidates(observation)
    if constraints.show_date:
        dated = [item for item in pool if item.date_label and item.date_label != constraints.show_date]
        if dated:
            pool = [item for item in pool if item.date_label in (None, constraints.show_date)]

    if not pool:
        return SelectionDecision(
            status=SelectionStatus.NO_CANDIDATES,
            reason="No showtime candidates were present in this observation.",
        )

    available = [item for item in pool if item.available is True]
    if not available:
        return SelectionDecision(
            status=SelectionStatus.UNAVAILABLE,
            reason="All observed showtimes are sold out or lack confirmed availability.",
        )

    theatre_pref = constraints.theatre.value if constraints.theatre.hardness != Hardness.UNSPECIFIED else None
    time_pref = constraints.show_time.value if constraints.show_time.hardness != Hardness.UNSPECIFIED else None
    soft_fallback_used = False

    # 1. Enforce HARD constraints strictly; rank/prefer SOFT preferences while keeping alternatives.
    filtered = list(available)
    if theatre_pref:
        theatre_matches = [item for item in filtered if _theatre_matches(theatre_pref, item)]
        if constraints.theatre.hardness == Hardness.HARD:
            if not theatre_matches:
                return SelectionDecision(
                    status=SelectionStatus.UNAVAILABLE,
                    reason=f"Hard theatre constraint '{theatre_pref}' has no available showtimes.",
                )
            filtered = theatre_matches
        else:
            if theatre_matches:
                filtered = theatre_matches
            else:
                soft_fallback_used = True

    if time_pref:
        timed = [item for item in filtered if _time_matches(time_pref, item)]
        if constraints.show_time.hardness == Hardness.HARD:
            if not timed:
                sold = [
                    item for item in observation.showtime_candidates
                    if _time_matches(time_pref, item) and item.available is False
                ]
                if sold:
                    return SelectionDecision(
                        status=SelectionStatus.UNAVAILABLE,
                        reason=f"Hard showtime constraint '{time_pref}' is sold out or disabled. No other showtime was substituted.",
                    )
                return SelectionDecision(
                    status=SelectionStatus.UNAVAILABLE,
                    reason=f"Hard showtime constraint '{time_pref}' was not in the available candidates.",
                )
            filtered = timed
        else:
            if timed:
                filtered = timed
            else:
                soft_fallback_used = True

    if not filtered:
        return SelectionDecision(
            status=SelectionStatus.NO_CANDIDATES,
            reason="No available showtime remained after applying the booking constraints.",
        )

    ranked = rank_showtime_candidates(filtered, constraints)
    if soft_fallback_used:
        if len(ranked) == 1:
            return SelectionDecision(
                status=SelectionStatus.SELECTED,
                reason=f"Soft preference unavailable; selected remaining feasible showtime '{ranked[0].label}'.",
                candidates=ranked,
                soft_fallback_used=True,
            )
        return SelectionDecision(
            status=SelectionStatus.AMBIGUOUS,
            reason="Soft preference was unavailable; ranked feasible alternatives remain.",
            candidates=ranked,
            soft_fallback_used=True,
        )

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
            reason="More than one showtime matches the request. No arbitrary showtime was selected.",
            candidates=ranked,
        )
    return SelectionDecision(
        status=SelectionStatus.SELECTED,
        reason=f"Selected observed showtime '{top[0].label}'.",
        candidates=top,
    )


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


def select_seats(
    observation: BookingObservation,
    constraints: BookingConstraints,
) -> SelectionDecision:
    blocked = _blocks(observation)
    if blocked:
        return blocked
    if observation.stage != BrowserStage.SEAT_SELECTION:
        return SelectionDecision(
            status=SelectionStatus.INSUFFICIENT_OBSERVATION,
            reason=f"Seat selection requires the seat stage. Observed stage: {observation.stage.value}.",
        )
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
    preference = constraints.seat.value if constraints.seat.hardness != Hardness.UNSPECIFIED else None
    if preference and _norm(preference) not in {"any", "unspecified"}:
        matched = [item for item in pool if _seat_matches(preference, item)]
        if not matched:
            return SelectionDecision(
                status=SelectionStatus.UNAVAILABLE,
                reason=(
                    f"No available identified seat matched preference '{preference}'. "
                    "Other seats were not substituted."
                ),
            )
        pool = matched

    if len(pool) < count:
        return SelectionDecision(
            status=SelectionStatus.INSUFFICIENT_SEATS,
            reason=f"Need {count} available identified seats, observed {len(pool)}.",
            candidates=pool,
        )
    if len(pool) > count:
        return SelectionDecision(
            status=SelectionStatus.AMBIGUOUS,
            reason=(
                f"{len(pool)} identified seats match and {count} were requested. "
                "No arbitrary subset was selected."
            ),
            candidates=pool,
        )
    return SelectionDecision(
        status=SelectionStatus.SELECTED,
        reason=f"Selected {count} identified seat(s) from the current observation.",
        candidates=list(pool),
    )


def select_named_seats(
    observation: BookingObservation,
    labels: list[str],
    constraints: BookingConstraints,
) -> SelectionDecision:
    """Select exactly the seats the user chose (commit phase). Never substitutes.

    Every label must appear exactly once on the current seat map and be free.
    """
    blocked = _blocks(observation)
    if blocked:
        return blocked
    if observation.stage != BrowserStage.SEAT_SELECTION:
        return SelectionDecision(
            status=SelectionStatus.INSUFFICIENT_OBSERVATION,
            reason=f"Seat selection requires the seat stage. Observed stage: {observation.stage.value}.",
        )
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
    return SelectionDecision(
        status=SelectionStatus.SELECTED,
        reason=f"Selected the {count} chosen seat(s).",
        candidates=chosen,
    )
