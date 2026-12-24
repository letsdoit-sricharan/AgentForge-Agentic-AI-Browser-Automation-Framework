"""How the conversation API drives BookMyShow (M12).

- ``understand``: M9's slot filling (one question at a time, nothing guessed)
  turns messages into an explore request.
- ``options``: the shows a finished explore job found.
- ``build_commit_input``: one explored option and its exact seats become a
  commit job's input. The option is always taken from the explore result,
  never from what the client sends.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Optional

from pydantic import ValidationError

from app.plugins.bookmyshow.explore.options import ChoiceError, validate_choice
from app.plugins.bookmyshow.models.request_fields import ExploreInput
from app.plugins.bookmyshow.state.booking_state import ticket_price_limit
from app.plugins.interfaces.manifest import ChoiceRejected, ConversationSpec, InputRejected, Understood
from app.understanding import TaskDraft, Understander


async def understand(
    message: str, draft: Optional[dict[str, Any]], expecting: Optional[str], today: date
) -> Understood:
    result = await Understander().understand(
        message,
        draft=TaskDraft.model_validate(draft) if draft else None,
        expecting=expecting,
        today=today,
    )
    request = None
    if result.complete:
        try:
            request = ExploreInput(**result.draft.to_request_fields()).model_dump(mode="json", exclude_none=True)
        except ValidationError as exc:  # e.g. earliest after latest
            reasons = "; ".join(str(e["msg"]).removeprefix("Value error, ") for e in exc.errors())
            raise InputRejected(f"I can't use that: {reasons}.") from exc
    return Understood(
        complete=result.complete,
        draft=result.draft.model_dump(mode="json"),
        question=result.question.model_dump(mode="json") if result.question else None,
        input=request,
        source=result.source,
    )


def options(result: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    """The options of a finished explore job (empty when it found none)."""
    return list(((result or {}).get("data") or {}).get("options") or [])


def build_commit_input(
    explore_input: dict[str, Any],
    explored: list[dict[str, Any]],
    option_id: str,
    seats: list[str],
    dry_run: bool,
) -> dict[str, Any]:
    """The commit job's input, or ChoiceRejected saying why it cannot start."""
    request = ExploreInput.model_validate(explore_input)
    try:
        option = validate_choice(
            explored, option_id, seats, request.ticket_count, ticket_price_limit(request.max_price)
        )
    except ChoiceError as exc:
        raise ChoiceRejected(str(exc)) from exc
    return {
        **request.model_dump(mode="json", exclude={"max_seat_maps"}),
        "dry_run": dry_run,
        "chosen_option": option,
        "chosen_seats": list(seats),
    }


CONVERSATION = ConversationSpec(
    understand=understand,
    options=options,
    commit_workflow="commit_workflow",
    build_commit_input=build_commit_input,
)
