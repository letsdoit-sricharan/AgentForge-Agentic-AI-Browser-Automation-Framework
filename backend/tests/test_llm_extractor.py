"""
Unit tests for the LLM Natural Language Parameter Extractor.
"""

import asyncio
import sys
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.planner.llm_extractor import LLMBookingExtractor, ExtractedBookingData
from app.api.endpoints.bookings import ParsePromptInput, parse_prompt_endpoint


def test_llm_extractor_parse_prompt_mocked():
    """Verify parse_prompt parses OpenAI response into ExtractedBookingData."""
    async def _run():
        mock_parsed_data = ExtractedBookingData(
            city="Mumbai",
            movie="Deadpool & Wolverine",
            show_date="2026-07-25",
            preferred_time="07:30 PM",
            preferred_theatre="PVR Phoenix",
            seat_preference="middle",
            ticket_count=2,
            intent="BOOK_TICKET",
            confidence=0.98,
        )

        mock_completion = MagicMock()
        mock_choice = MagicMock()
        mock_message = MagicMock()
        mock_message.parsed = mock_parsed_data
        mock_choice.message = mock_message
        mock_completion.choices = [mock_choice]

        mock_client = MagicMock()
        mock_client.beta.chat.completions.parse = AsyncMock(return_value=mock_completion)

        extractor = LLMBookingExtractor(api_key="test-mock-key", client=mock_client)

        result = await extractor.parse_prompt(
            "Book 2 tickets for Deadpool & Wolverine in Mumbai on 2026-07-25 at 7:30 PM at PVR Phoenix",
            reference_date=date(2026, 7, 24),
        )

        assert result.city == "Mumbai"
        assert result.movie == "Deadpool & Wolverine"
        assert result.show_date == "2026-07-25"
        assert result.ticket_count == 2
        assert result.preferred_time == "07:30 PM"
        assert result.preferred_theatre == "PVR Phoenix"
        assert result.intent == "BOOK_TICKET"

    asyncio.run(_run())


def test_parse_prompt_endpoint():
    """Verify FastAPI endpoint transforms parsed LLM result into BookingInput."""
    async def _run():
        mock_data = ExtractedBookingData(
            city="Bengaluru",
            movie="Interstellar",
            show_date="2026-08-01",
            preferred_time="09:00 PM",
            preferred_theatre="INOX Forum",
            seat_preference="recliner",
            ticket_count=3,
            intent="BOOK_TICKET",
            confidence=0.95,
        )

        with patch("app.planner.llm_extractor.LLMBookingExtractor.parse_prompt", new_callable=AsyncMock) as mock_parse:
            mock_parse.return_value = mock_data
            payload = ParsePromptInput(prompt="Book 3 recliner seats for Interstellar at INOX Forum Bengaluru on Aug 1st")
            response = await parse_prompt_endpoint(payload)

            assert response.booking_input.city == "Bengaluru"
            assert response.booking_input.movie == "Interstellar"
            assert response.booking_input.show_date == date(2026, 8, 1)
            assert response.booking_input.ticket_count == 3
            assert response.booking_input.preferred_theatre == "INOX Forum"
            assert response.booking_input.seat_preference == "recliner"
            assert response.intent == "BOOK_TICKET"
            assert response.confidence == 0.95

    asyncio.run(_run())


if __name__ == "__main__":
    test_llm_extractor_parse_prompt_mocked()
    print("test_llm_extractor_parse_prompt_mocked: PASSED")
    test_parse_prompt_endpoint()
    print("test_parse_prompt_endpoint: PASSED")
    print("ALL TESTS PASSED!")
