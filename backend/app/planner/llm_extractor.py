"""
LLM-based Natural Language Extractor for AgentForge.

Converts unstructured user prompts (e.g. "Book 2 tickets for Inception in Mumbai tomorrow evening")
into structured, validated booking parameters conforming to the BookingInput schema.
Supports AsyncOpenAI with automatic fallback handling.
"""

from __future__ import annotations

import logging
import re
from datetime import date, timedelta
from typing import List, Optional
from pydantic import BaseModel, Field

try:
    from openai import APIConnectionError, AsyncOpenAI, AuthenticationError, RateLimitError
except ImportError:  # pragma: no cover - optional when running offline/mocked
    AsyncOpenAI = None  # type: ignore[assignment,misc]

    class RateLimitError(Exception):
        pass

    class APIConnectionError(Exception):
        pass

    class AuthenticationError(Exception):
        pass

from app.core.config import settings
from app.planner.interfaces import IntentRecognizer, ParameterExtractor
from app.planner.models import Entity, Intent

logger = logging.getLogger(__name__)


class ExtractedBookingData(BaseModel):
    """Structured booking entities extracted by the LLM."""
    city: str = Field(..., description="Target city for the movie show (e.g., Mumbai, Delhi, Bengaluru).")
    movie: str = Field(..., description="Exact or normalized movie title.")
    show_date: str = Field(
        ...,
        description="Target show date in YYYY-MM-DD format, calculated relative to today."
    )
    preferred_time: Optional[str] = Field(
        default=None,
        description="Preferred time or slot (e.g., '07:30 PM', 'Night', 'Afternoon')."
    )
    preferred_theatre: Optional[str] = Field(
        default=None,
        description="Preferred cinema chain or hall name (e.g., 'PVR', 'INOX', 'Cinepolis')."
    )
    seat_preference: Optional[str] = Field(
        default=None,
        description="Seat category or preference (e.g., 'front', 'middle', 'recliner', 'any')."
    )
    ticket_count: int = Field(
        default=1,
        ge=1,
        le=10,
        description="Number of tickets to book (default 1)."
    )
    intent: str = Field(
        default="BOOK_TICKET",
        description="Detected user intent, e.g., 'BOOK_TICKET', 'CHECK_SHOWTIMES', 'UNKNOWN'."
    )
    confidence: float = Field(
        default=0.95,
        ge=0.0,
        le=1.0,
        description="Confidence score between 0.0 and 1.0."
    )


class LLMBookingExtractor(IntentRecognizer, ParameterExtractor):
    """
    OpenAI-powered extractor implementing both IntentRecognizer and ParameterExtractor.
    Uses AsyncOpenAI with structured output parsing and robust fallback.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        client: Optional[AsyncOpenAI] = None,
        allow_fallback: bool = True,
    ):
        self.api_key = api_key or settings.OPENAI_API_KEY
        self.model = model or getattr(settings, "OPENAI_MODEL", "gpt-4o-mini")
        self._client = client
        self.allow_fallback = allow_fallback

    def _get_client(self) -> AsyncOpenAI:
        if self._client is not None:
            return self._client
        if AsyncOpenAI is None:
            raise ImportError("The 'openai' package is required for live LLM extraction calls.")
        if not self.api_key:
            raise ValueError(
                "OPENAI_API_KEY is not configured. Please set OPENAI_API_KEY in backend/.env"
            )
        return AsyncOpenAI(api_key=self.api_key)

    async def parse_prompt(
        self,
        prompt: str,
        reference_date: Optional[date] = None,
    ) -> ExtractedBookingData:
        """
        Parses a natural language query into validated ExtractedBookingData.

        Args:
            prompt: User natural language input.
            reference_date: Base date for relative date math (defaults to today).
        """
        ref = reference_date or date.today()
        weekday_name = ref.strftime("%A")

        system_prompt = (
            f"You are the intelligent intent and parameter extraction engine for AgentForge.\n"
            f"Today's date is {ref.isoformat()} ({weekday_name}).\n\n"
            f"Instructions:\n"
            f"1. Extract the movie title, target city, show date, ticket count, preferred theatre, time, and seat preference.\n"
            f"2. Always compute relative dates ('today', 'tomorrow', 'this Friday', 'next weekend') into exact YYYY-MM-DD.\n"
            f"   - If no date is specified, default to today's date: {ref.isoformat()}.\n"
            f"3. Default ticket_count to 1 if not specified.\n"
            f"4. If city is not mentioned, infer from context or leave empty string if impossible.\n"
            f"5. Return strictly valid JSON adhering to the provided schema."
        )

        try:
            client = self._get_client()

            # Structured parsing with OpenAI beta parse
            completion = await client.beta.chat.completions.parse(
                model=self.model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt},
                ],
                response_format=ExtractedBookingData,
            )
            extracted = completion.choices[0].message.parsed
            if extracted is not None:
                return extracted
            raise ValueError("Model returned empty parsed response.")

        except RateLimitError as exc:
            logger.warning("OpenAI rate limit or credit balance exhausted: %s", exc)
            if self.allow_fallback:
                logger.info("Using heuristic parameter extractor fallback.")
                return self._fallback_extract(prompt, ref)
            raise exc

        except Exception as exc:
            logger.warning("Structured parse failed, checking fallback: %s", exc)
            if self.allow_fallback and not self.api_key:
                return self._fallback_extract(prompt, ref)
            raise exc

    def _fallback_extract(self, prompt: str, ref: date) -> ExtractedBookingData:
        """
        Deterministic regex/heuristic parser used when OpenAI quota is exhausted.
        Ensures local testing never halts unexpectedly.
        """
        p_lower = prompt.lower()

        # 1. Ticket count
        ticket_count = 1
        ticket_match = re.search(r"(\b\d+\b)\s*(tickets?|seats?|people)?", p_lower)
        if ticket_match:
            try:
                val = int(ticket_match.group(1))
                if 1 <= val <= 10:
                    ticket_count = val
            except ValueError:
                pass

        # 2. Date calculation
        show_date = ref
        if "tomorrow" in p_lower:
            show_date = ref + timedelta(days=1)
        elif "day after tomorrow" in p_lower:
            show_date = ref + timedelta(days=2)
        else:
            days_of_week = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
            for i, day in enumerate(days_of_week):
                if day in p_lower:
                    current_wd = ref.weekday()
                    diff = (i - current_wd) % 7
                    if diff == 0:
                        diff = 7  # Next week
                    show_date = ref + timedelta(days=diff)
                    break

        # 3. Common Indian Cities (never invent a city when omitted)
        known_cities = ["mumbai", "delhi", "bengaluru", "bangalore", "chennai", "hyderabad", "pune", "kolkata", "ahmedabad", "chandigarh", "kochi", "jaipur"]
        city = ""
        for c in known_cities:
            if c in p_lower:
                city = "Bengaluru" if c == "bangalore" else c.title()
                break

        # 4. Preferred Theatre
        theatre = None
        for chain in ["pvr", "inox", "cinepolis", "miraj", "marina mall", "phoenix"]:
            if chain in p_lower:
                theatre = chain.upper() if len(chain) <= 4 else chain.title()
                break

        # 5. Preferred Time (keep coarse window label instead of inventing an exact clock time)
        time_match = re.search(r"(\d{1,2}(?::\d{2})?\s*(?:am|pm))", p_lower)
        pref_time = time_match.group(1).upper() if time_match else None
        if not pref_time:
            for window in ("evening", "night", "morning", "afternoon"):
                if window in p_lower:
                    pref_time = window
                    break

        # 6. Movie extraction (best effort from prompt; never invent a title)
        movie = ""
        movie_match = re.search(r"(?:for|movie|watch)\s+([a-zA-Z0-9\s:&'-]+?)\s+(?:in|at|on|tomorrow|today|this|\d)", prompt, re.IGNORECASE)
        if movie_match:
            movie = movie_match.group(1).strip()
        else:
            clean = re.sub(r"\b(book|tickets?|seats?|in|at|on|for|the|please)\b", "", prompt, flags=re.IGNORECASE).strip()
            if clean and not clean.isdigit():
                movie = clean[:30].strip()

        return ExtractedBookingData(
            city=city,
            movie=movie,
            show_date=show_date.isoformat(),
            preferred_time=pref_time,
            preferred_theatre=theatre,
            seat_preference=None,
            ticket_count=ticket_count,
            intent="BOOK_TICKET",
            confidence=0.85,
        )

    # ----------------------------------------------------------------------
    # Implementation of IntentRecognizer ABC
    # ----------------------------------------------------------------------
    async def recognize(self, prompt: str) -> Intent:
        data = await self.parse_prompt(prompt)
        return Intent(name=data.intent, confidence=data.confidence)

    # ----------------------------------------------------------------------
    # Implementation of ParameterExtractor ABC
    # ----------------------------------------------------------------------
    async def extract(self, prompt: str, intent: Intent) -> List[Entity]:
        data = await self.parse_prompt(prompt)
        entities = [
            Entity(name="city", value=data.city, type_hint="str"),
            Entity(name="movie", value=data.movie, type_hint="str"),
            Entity(name="show_date", value=data.show_date, type_hint="date"),
            Entity(name="ticket_count", value=data.ticket_count, type_hint="int"),
        ]
        if data.preferred_time:
            entities.append(Entity(name="preferred_time", value=data.preferred_time, type_hint="str"))
        if data.preferred_theatre:
            entities.append(Entity(name="preferred_theatre", value=data.preferred_theatre, type_hint="str"))
        if data.seat_preference:
            entities.append(Entity(name="seat_preference", value=data.seat_preference, type_hint="str"))
        return entities
