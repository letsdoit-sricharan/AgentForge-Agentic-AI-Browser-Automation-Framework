"""Failure recovery for workflow steps (M11). See ``engine`` for the design."""

from app.recovery.actions import AgentDecision, FixAction, Target
from app.recovery.engine import RecoveryEngine, RecoveryLimits, RecoveryOutcome
from app.recovery.fix_store import FixStore, get_fix_store, set_fix_store
from app.recovery.observation import Element, Observation, observe

__all__ = [
    "AgentDecision",
    "Element",
    "FixAction",
    "FixStore",
    "Observation",
    "RecoveryEngine",
    "RecoveryLimits",
    "RecoveryOutcome",
    "Target",
    "get_fix_store",
    "observe",
    "set_fix_store",
]
