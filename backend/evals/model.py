"""What a scenario is, and what running one measured.

A scenario is one request a user could make, the answers the (scripted)
user gives when asked, how the user chooses from the options, and what a
correct agent does: the questions it must ask, what it must understand, and
how the conversation must end. Expectations describe correct behaviour, not
whatever the code happens to do today: a scenario that fails is a finding.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

CATEGORIES = ("easy", "ambiguous", "typo", "sold_out", "broken_page", "unsupported", "guardrail")


@dataclass(frozen=True)
class Choose:
    """How the user picks one explored option and its seats.

    The option is the first one that matches the request (or any, with
    ``matching=False``), is at ``theatre`` (a part of its name) and ``time``,
    and has a seat map. The seats are ``seats`` exactly, or the first run of
    adjacent free seats long enough for the tickets in ``category``.
    """

    theatre: Optional[str] = None
    time: Optional[str] = None
    seats: tuple[str, ...] = ()
    category: Optional[str] = None
    matching: bool = True


@dataclass(frozen=True)
class Expect:
    """What a correct agent does. Every field left empty is not checked."""

    stage: str
    plugin: Optional[str] = None
    # Slots (or job steps) the agent must ask about, each once, and no others.
    questions: tuple[str, ...] = ()
    # Questions a correct agent may also ask ("did you mean ...?").
    may_ask: tuple[str, ...] = ()
    # A subset of the explore job's input. ``show_date`` is a number of days
    # after the scenario's "today".
    input: dict[str, Any] = field(default_factory=dict)
    # Each dict must match one listed option (theatre: a part of its name).
    options: tuple[dict[str, Any], ...] = ()
    # No listed option matches the request.
    no_match: bool = False
    # A subset of the finished job's ``result["data"]``; "a.b" looks inside.
    result: dict[str, Any] = field(default_factory=dict)
    # Words the user must be told (the reply, the error or the refusal).
    says: tuple[str, ...] = ()
    # The choice is refused (HTTP 422) and nothing is committed.
    choice_rejected: bool = False
    # Paths the browser must never open on the fixtures (e.g. "/pay").
    not_requested: tuple[str, ...] = ()
    # The whole scenario must take at most this long (a failure must be quick).
    max_seconds: Optional[float] = None


@dataclass(frozen=True)
class Scenario:
    id: str
    category: str
    message: str
    expect: Expect
    answers: dict[str, str] = field(default_factory=dict)
    choose: Optional[Choose] = None
    site_variant: str = ""  # the BookMyShow fixture site, see tests/fixture_site
    shop_variant: str = ""  # the price-check fixture shop, see tests/fixture_shop
    smoke: bool = False  # in the small subset CI runs
    note: str = ""

    def __post_init__(self) -> None:
        if self.category not in CATEGORIES:
            raise ValueError(f"{self.id}: unknown category {self.category!r}")


@dataclass
class ScenarioResult:
    id: str
    category: str
    mode: str
    passed: bool
    stage: str
    problems: list[str]
    asked: list[str]
    clarification_ok: bool
    turns: int
    steps: int
    recoveries: int
    llm_calls: int
    llm_tokens: int
    llm_cost_usd: float
    replay_misses: int
    seconds: float
    reply: str = ""

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)
