"""
Request -> structured task, one message at a time.

``Understander.understand(message, draft=..., expecting=...)`` reads the
message (LLM first, the rule parser when the LLM is not configured or fails),
merges it into what earlier messages said, and returns either a complete task
or exactly one question. An incomplete or ambiguous request always produces a
question, never a guess.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date
from typing import Literal, Optional

from app.llm import DisabledClient, LLMClient, LLMError, LLMNotConfigured, job_llm_client
from app.understanding import rules
from app.understanding.clarify import Question, next_question, pick_choice
from app.understanding.llm_reader import LLMReading, reading_to_draft, system_prompt
from app.understanding.slots import ALL_SLOTS, TaskDraft

logger = logging.getLogger(__name__)

Source = Literal["llm", "rules"]


@dataclass
class Understanding:
    status: Literal["complete", "needs_input"]
    draft: TaskDraft
    question: Optional[Question]
    source: Source

    @property
    def complete(self) -> bool:
        return self.status == "complete"


def _uses_llm(client: LLMClient) -> bool:
    inner = getattr(client, "inner", client)
    return not isinstance(inner, DisabledClient)


def _fill_gaps(primary: TaskDraft, extra: TaskDraft) -> TaskDraft:
    """Add what ``extra`` read for slots ``primary`` says nothing about."""
    data = primary.model_dump()
    for name in ALL_SLOTS:
        if (
            data[name] is None
            and name not in primary.ambiguous
            and name not in primary.invalid
            and getattr(extra, name) is not None
        ):
            data[name] = getattr(extra, name)
    for name, choices in extra.ambiguous.items():
        if data.get(name) is None and name not in primary.ambiguous and name not in primary.invalid:
            data["ambiguous"][name] = [c.model_dump() for c in choices]
    for name, reason in extra.invalid.items():
        if data.get(name) is None and name not in primary.ambiguous and name not in primary.invalid:
            data["invalid"][name] = reason
    # A hardness only means something next to its value.
    if data["preferred_time"] is None and "preferred_time" not in data["ambiguous"]:
        data["time_hardness"] = None
    if data["preferred_theatre"] is None:
        data["theatre_hardness"] = None
    if data["language"] is None and "language" not in data["ambiguous"]:
        data["language_hardness"] = None
    return TaskDraft.model_validate(data)


def _as_slot_value(slot: str, value: str) -> object:
    if slot == "show_date":
        return date.fromisoformat(value)
    if slot == "ticket_count":
        return int(value)
    if slot == "max_price":
        return float(value)
    return value


class Understander:
    """Slot filling with clarification. ``client`` defaults to the configured LLM(s)."""

    def __init__(self, client: Optional[LLMClient] = None):
        self._client = client if client is not None else job_llm_client()

    async def read(self, message: str, *, draft: TaskDraft, expecting: Optional[str], today: date) -> tuple[TaskDraft, Source]:
        """What this one message says, and which path read it."""
        ruled = rules.parse_rules(message, today, expecting=expecting)
        if not _uses_llm(self._client):
            return ruled, "rules"
        try:
            result = await self._client.complete_json(
                LLMReading,
                system=system_prompt(today, draft.known(), expecting),
                user=message,
            )
        except LLMError as exc:
            if not isinstance(exc, LLMNotConfigured):
                logger.warning("LLM slot filling failed (%s); using the rule parser.", exc)
            return ruled, "rules"
        read = reading_to_draft(result.value, message, today)
        # The rule parser only reads what is written, so its findings are safe
        # to add where the LLM said nothing.
        return _fill_gaps(read, ruled), "llm"

    async def understand(
        self,
        message: str,
        *,
        draft: Optional[TaskDraft] = None,
        expecting: Optional[str] = None,
        today: Optional[date] = None,
        profile: Optional[dict[str, object]] = None,
    ) -> Understanding:
        """
        Merge ``message`` into ``draft``. ``expecting`` is the slot of the
        question the message answers (from the previous ``Understanding``).
        ``profile``: the user's saved preferences (M18); they fill the
        profile slots the conversation left empty (``TaskDraft.with_profile``).
        """
        today = today or date.today()
        draft = draft or TaskDraft()
        new, source = await self.read(message, draft=draft, expecting=expecting, today=today)

        # An answer to "which one do you mean?"
        choices = draft.ambiguous.get(expecting or "")
        if choices and getattr(new, expecting) is None:
            value, only_a_pick = pick_choice(message, choices)
            if value is not None:
                if only_a_pick:
                    new = TaskDraft()  # "2" picks a choice; it is not also a ticket count
                data = new.model_dump()
                data[expecting] = _as_slot_value(expecting, value)
                data["ambiguous"].pop(expecting, None)
                data["invalid"].pop(expecting, None)
                if expecting == "preferred_time" and draft.time_hardness:
                    data["time_hardness"] = data["time_hardness"] or draft.time_hardness
                new = TaskDraft.model_validate(data)
            elif re.fullmatch(r"\s*(?:option\s+|number\s+)?\d{1,3}\s*[.!]?\s*", message):
                # A number that is not one of the choices: ask again rather
                # than read it as something else (a ticket count).
                new = TaskDraft()

        # Answering "9 AM or 9 PM?" with "9 pm" settles which time, not how
        # firmly: "around 9" stays a preference.
        if expecting == "preferred_time" and draft.time_hardness == "soft" and new.preferred_time:
            new = new.model_copy(update={"time_hardness": "soft"})

        merged = draft.merge(new)
        if profile:
            merged = merged.with_profile(profile)
        question = next_question(merged)
        return Understanding(
            status="complete" if question is None else "needs_input",
            draft=merged,
            question=question,
            source=source,
        )
