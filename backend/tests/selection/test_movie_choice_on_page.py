"""M7: MoviePage clicks a suggestion only when the title rule (or the user's
answer) names exactly one; otherwise it clicks nothing and reports why."""

from __future__ import annotations

import pytest

from app.plugin_framework.workflow.workflow_context import WorkflowContext
from app.plugins.bookmyshow.pages.movie_page import MoviePage
from app.plugins.bookmyshow.selection.policy import SelectionStatus


class SuggestionsPage:
    """The search dropdown: the first evaluate lists suggestions, later ones are clicks."""

    url = "http://fixture/"

    def __init__(self, suggestions: list[str]) -> None:
        self.suggestions = suggestions
        self.clicked: list[str] = []
        self.js_bridge = self

    async def evaluate(self, script, argument=None):
        if argument is None:
            return list(self.suggestions)
        self.clicked.append(argument)
        return "CLICKED:A:" + argument[:20]


def _page(suggestions):
    fake = SuggestionsPage(suggestions)
    return fake, MoviePage(WorkflowContext(plugin_context=None, page=fake, session=object()))


TWO = ["Starfall: Part Two", "Starfall Rising", "The Lost Orbit"]
DUPLICATES = ["Monsoon Express\nTamil", "Monsoon Express\nHindi"]


@pytest.mark.parametrize(
    ("suggestions", "wanted", "answer", "status", "clicked"),
    [
        (TWO, "Starfall", None, SelectionStatus.AMBIGUOUS, []),
        (TWO, "Starfall", "2", SelectionStatus.SELECTED, ["starfall rising"]),
        (TWO, "Starfall", "part two", SelectionStatus.SELECTED, ["starfall part two"]),
        (TWO, "Starfall", "Orbit", SelectionStatus.AMBIGUOUS, []),  # not one of the choices
        (DUPLICATES, "Monsoon Express", "hindi", SelectionStatus.SELECTED, ["Monsoon Express\nHindi"]),
        (TWO, "Lost Orbit", None, SelectionStatus.SELECTED, ["the lost orbit"]),
        (TWO, "Coolie", "1", SelectionStatus.UNAVAILABLE, []),  # an answer cannot override unavailable
    ],
)
async def test_select_movie(suggestions, wanted, answer, status, clicked):
    fake, page = _page(suggestions)
    match = await page.select_movie(wanted, answer)
    assert match.status is status, match.reason
    assert fake.clicked == clicked
