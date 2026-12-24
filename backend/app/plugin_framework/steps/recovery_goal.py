"""What a step is for, in words a recovery agent can act on (M11).

A step's goal is shown to the recovery agent when the step fails. ``values``
are the only texts the agent may type into the page, referred to by name:
the agent never invents text, so it cannot type something the user did not
ask for (or leak anything it saw on the page).
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class RecoveryGoal:
    description: str
    values: dict[str, str] = field(default_factory=dict)
