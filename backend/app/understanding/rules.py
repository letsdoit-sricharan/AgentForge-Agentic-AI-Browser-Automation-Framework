"""
Rule-based slot filling: the fallback when no LLM answer is available, and the
exact date and time arithmetic for the LLM path ("the LLM finds, code
computes").

``parse_rules(text, today)`` reads one message and returns a ``TaskDraft``
holding only what the message says. It never fills a slot by default: no
ticket count, date or city is assumed. When the message allows several
readings ("next Friday", "this weekend", "at 9" with no am/pm, two cities) the
slot is marked ambiguous with the choices; when what it says cannot be used
(a date in the past, 14 tickets) the slot is marked invalid with the reason.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta
from difflib import get_close_matches
from typing import Optional

from app.understanding.slots import MAX_TICKETS, Choice, TaskDraft

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MONTHS = {
    name: index
    for index in range(1, 13)
    for name in (calendar.month_name[index].lower(), calendar.month_abbr[index].lower())
}
MONTHS["sept"] = 9
_MONTH_RE = (
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)

NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15,
    "twenty": 20,
}
_N = r"(\d{1,3}|" + "|".join(NUMBER_WORDS) + r")"

# Shorthand and common misspellings that difflib cannot reach.
ALIASES = {
    "tmrw": "tomorrow", "tmr": "tomorrow", "tmrow": "tomorrow", "tmro": "tomorrow",
    "tomo": "tomorrow", "2morrow": "tomorrow", "2moro": "tomorrow", "tomoro": "tomorrow",
    "tonite": "tonight", "2nite": "tonight", "nite": "night", "tdy": "today",
    "tix": "tickets", "tkts": "tickets", "tkt": "ticket",
    "fri": "friday", "tue": "tuesday", "tues": "tuesday", "wed": "wednesday",
    "thu": "thursday", "thur": "thursday", "thurs": "thursday", "wknd": "weekend",
}

# Words worth correcting when misspelled ("tomorow", "tikets", "satuday").
_KEYWORDS = (
    ["tomorrow", "tonight", "today", "tickets", "ticket", "people", "weekend", "evening",
     "morning", "afternoon", "between", "before", "around", "recliner"]
    + WEEKDAYS
    + [calendar.month_name[i].lower() for i in range(1, 13)]
)

# Canonical BookMyShow city names, with the other names people use.
CITY_ALIASES = {
    "mumbai": "Mumbai", "bombay": "Mumbai",
    "navi mumbai": "Navi Mumbai", "thane": "Thane",
    "delhi": "Delhi", "new delhi": "Delhi", "delhi ncr": "Delhi",
    "noida": "Noida", "gurgaon": "Gurugram", "gurugram": "Gurugram",
    "bengaluru": "Bengaluru", "bangalore": "Bengaluru",
    "chennai": "Chennai", "madras": "Chennai",
    "hyderabad": "Hyderabad", "secunderabad": "Hyderabad",
    "pune": "Pune", "kolkata": "Kolkata", "calcutta": "Kolkata",
    "ahmedabad": "Ahmedabad", "chandigarh": "Chandigarh", "jaipur": "Jaipur",
    "kochi": "Kochi", "cochin": "Kochi", "lucknow": "Lucknow", "indore": "Indore",
    "nagpur": "Nagpur", "surat": "Surat", "vadodara": "Vadodara", "baroda": "Vadodara",
    "coimbatore": "Coimbatore", "madurai": "Madurai", "mysuru": "Mysuru", "mysore": "Mysuru",
    "visakhapatnam": "Visakhapatnam", "vizag": "Visakhapatnam",
    "vijayawada": "Vijayawada", "bhubaneswar": "Bhubaneswar", "goa": "Goa",
    "thiruvananthapuram": "Thiruvananthapuram", "trivandrum": "Thiruvananthapuram",
    "bhopal": "Bhopal", "patna": "Patna", "guwahati": "Guwahati", "nashik": "Nashik",
}
_SINGLE_WORD_CITIES = [alias for alias in CITY_ALIASES if " " not in alias]

# Languages films are shown in, with the other names people use (M18).
LANGUAGES = {
    "english": "English", "hindi": "Hindi", "tamil": "Tamil", "telugu": "Telugu",
    "kannada": "Kannada", "malayalam": "Malayalam", "marathi": "Marathi", "bengali": "Bengali",
    "bangla": "Bengali", "punjabi": "Punjabi", "gujarati": "Gujarati", "odia": "Odia",
    "oriya": "Odia",
}
_LANGUAGE_RE = re.compile(r"\b(" + "|".join(LANGUAGES) + r")\b")


def canonical_language(name: str) -> Optional[str]:
    """'hindi' -> 'Hindi'; None for a name that is not a known language."""
    return LANGUAGES.get(name.strip().lower())


THEATRE_CHAINS = {
    "pvr": "PVR", "inox": "INOX", "cinepolis": "Cinepolis", "cinépolis": "Cinepolis",
    "miraj": "Miraj", "carnival": "Carnival", "mukta": "Mukta", "movietime": "MovieTime",
    "sathyam": "Sathyam", "ags": "AGS", "rohini": "Rohini", "prasads": "Prasads",
    "gopalan": "Gopalan", "asian": "Asian",
}

# Seat words that only mean a seat preference next to row/seat/section.
_SEAT_POSITION = {"front": "front", "back": "back", "last": "back", "middle": "middle",
                  "centre": "middle", "center": "middle", "corner": "corner"}
_SEAT_CLASS = ("recliner", "balcony", "premium", "executive", "platinum")

# Time-of-day words -> hard window (earliest, latest) in minutes.
WINDOWS = {
    "morning": (6 * 60, 11 * 60 + 59),
    "afternoon": (12 * 60, 16 * 60 + 59),
    "matinee": (12 * 60, 16 * 60 + 59),
    "evening": (17 * 60, 20 * 60 + 59),
    "night": (21 * 60, 23 * 60 + 59),
}
TONIGHT_EARLIEST = 17 * 60

_SOFT_BEFORE = re.compile(r"\b(prefer(?:ably|red|ence)?|ideally|maybe|if possible,?)\s*\W*\s*$")
_SOFT_AFTER = re.compile(r"^\s*\W*\s*(if possible|preferably|ideally|if available|would be nice)\b")

# Phrases that end a movie title.
_TITLE_END = (
    r"(?=\s+(?:in|at|on|near|for|tomorrow|today|tonight|this|next|coming|day\s+after|around|about"
    r"|after|before|between|by|from|with|under|below|within|please|pls|ideally|preferably"
    r"|morning|afternoon|evening|night|weekend|tickets?|seats?|"
    + "|".join(WEEKDAYS) + "|(?i:" + "|".join(LANGUAGES) + ")"
    + r")\b|\s+\d{1,2}\s*(?:tickets?|seats?|people|persons?|pax|am\b|pm\b|[:/]|st\b|nd\b|rd\b|th\b)"
    + r"|\s+" + _MONTH_RE + r"\s+\d"
    + r"|\s*[,.!?;()]|\s*$)"
)
_NOT_A_TITLE = set(
    ["me", "us", "it", "them", "tickets", "ticket", "seats", "a movie", "any movie", "a film",
     "some movie", "the movie", "movie", "film", "show", "a show", "the show", "today",
     "tomorrow", "tonight", "now", "later", "weekend", "the weekend", "this weekend", "something",
     "anything", "a ticket", "my family", "my friends", "you",
     # What is left of "a movie" once "movie" is cut off the end.
     "a", "an", "the", "some", "any"]
    + WEEKDAYS
    + list(NUMBER_WORDS)
)


@dataclass
class _Found:
    """A slot reading: one value, or several to choose from."""

    values: list[str]
    labels: list[str]


# ---------------------------------------------------------------------------
# Formatting helpers (shared with the LLM path)
# ---------------------------------------------------------------------------
def format_minutes(minutes: int) -> str:
    hour, minute = divmod(minutes, 60)
    suffix = "AM" if hour < 12 else "PM"
    shown = hour % 12 or 12
    return f"{shown:02d}:{minute:02d} {suffix}"


def date_label(value: date, today: date) -> str:
    base = f"{value.strftime('%a')} {value.day} {value.strftime('%b')}"
    if value.year != today.year:
        base += f" {value.year}"
    if value == today:
        return f"today ({base})"
    if value == today + timedelta(days=1):
        return f"tomorrow ({base})"
    return base


def canonical_city(name: str) -> Optional[str]:
    """The canonical name for a known city or one of its other names."""
    key = re.sub(r"\s+", " ", name.strip().lower())
    if key in CITY_ALIASES:
        return CITY_ALIASES[key]
    close = get_close_matches(key, _SINGLE_WORD_CITIES, n=1, cutoff=0.8)
    return CITY_ALIASES[close[0]] if close else None


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------
def normalise(text: str) -> str:
    """Fix shorthand and misspelled keywords; keep everything else as typed."""

    def fix(match: re.Match[str]) -> str:
        word = match.group(0)
        low = word.lower()
        if low in ALIASES:
            return ALIASES[low]
        if len(low) >= 5 and low not in _KEYWORDS and low.isalpha():
            close = get_close_matches(low, _KEYWORDS, n=1, cutoff=0.84)
            if close and abs(len(close[0]) - len(low)) <= 2:
                return close[0]
        return word

    text = text.replace("’", "'").replace("‘", "'")
    return re.sub(r"[A-Za-z0-9']+", fix, text)


def _month(name: str) -> int:
    return MONTHS.get(name) or MONTHS[name[:3]]


def _number(token: str) -> int:
    return int(token) if token.isdigit() else NUMBER_WORDS[token]


# ---------------------------------------------------------------------------
# Ticket count
# ---------------------------------------------------------------------------
_COUNT_PATTERNS = [
    re.compile(rf"\b{_N}\s+or\s+{_N}\s+(?:tickets?|seats?|people|persons?)\b"),
    re.compile(
        rf"\b{_N}\s*(?:x\s*)?(?:(?:recliner|premium|balcony|executive|platinum|front|back|middle|corner)\s+)?"
        r"(?:tickets?|seats?|people|persons?|pax|adults?|of us|members)\b"
    ),
    re.compile(rf"\b(?:tickets?|seats?)\s+for\s+{_N}\b(?!\s*(?::|am\b|pm\b|o'?clock|\.\d))"),
    re.compile(rf"\bfor\s+{_N}\s*(?:people|persons?|of us|adults?)\b"),
]
_ONE = re.compile(r"\b(?:a|single|just one)\s+(?:ticket|seat)\b|\bjust me\b|\bonly me\b|\bmyself\b|\bsolo\b")
_TWO = re.compile(
    r"\b(?:a\s+)?(?:couple|pair)(?:\s+of)?\s+(?:tickets?|seats?)\b|\bfor\s+(?:a\s+)?couple\b"
    r"|\bme and my (?:wife|husband|friend|partner|girlfriend|boyfriend|son|daughter|mom|dad"
    r"|mother|father|brother|sister|colleague)\b"
)


# "200 rupees a ticket", "₹180 per seat", "each ticket": a price, not a count.
_PER_TICKET = re.compile(
    r"(?:\d\s*|\b(?:rupees?|rs\.?|inr|bucks)\s+)(?:a|an|per|each)\s+(?:ticket|seat)\b"
    r"|\b(?:per|each)\s+(?:ticket|seat)\b"
)


def _ticket_counts(low: str, expecting: Optional[str]) -> list[int]:
    low = _PER_TICKET.sub(" ", low)
    counts: list[int] = []
    for pattern in _COUNT_PATTERNS:
        for match in pattern.finditer(low):
            counts.extend(_number(group) for group in match.groups() if group)
    if _ONE.search(low):
        counts.append(1)
    if _TWO.search(low):
        counts.append(2)
    if not counts and expecting == "ticket_count":
        bare = re.fullmatch(rf"\s*(?:just\s+|only\s+)?{_N}\s*(?:please|pls|tickets?)?\s*[.!]?\s*", low)
        if bare:
            counts.append(_number(bare.group(1)))
    return list(dict.fromkeys(counts))


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------
def _upcoming(today: date, weekday: int, *, include_today: bool) -> date:
    diff = (weekday - today.weekday()) % 7
    if diff == 0 and not include_today:
        diff = 7
    return today + timedelta(days=diff)


def _safe_date(year: int, month: int, day: int) -> Optional[date]:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def read_dates(low: str, today: date) -> tuple[list[list[date]], list[str]]:
    """Every date reading in the message (each a list of options), plus problems."""
    readings: list[list[date]] = []
    problems: list[str] = []
    text = low

    def take(pattern: str, handler) -> None:
        nonlocal text
        for match in list(re.finditer(pattern, text)):
            result = handler(match)
            if result:
                readings.append(result)
        text = re.sub(pattern, " ", text)

    def explicit(day: int, month: int, year: Optional[int]) -> Optional[list[date]]:
        if year is not None:
            found = _safe_date(year, month, day)
            if found is None:
                problems.append(f"{day}/{month}/{year} is not a real date")
                return None
            if found < today:
                problems.append(f"{date_label(found, today)} is in the past")
                return None
            return [found]
        found = _safe_date(today.year, month, day)
        if found is not None and found < today:
            found = _safe_date(today.year + 1, month, day)
        if found is None:
            problems.append(f"{day}/{month} is not a real date")
            return None
        return [found]

    take(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b",
         lambda m: explicit(int(m.group(3)), int(m.group(2)), int(m.group(1))))
    take(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH_RE}\b(?:,?\s+(\d{{4}}))?",
         lambda m: explicit(int(m.group(1)), _month(m.group(2)),
                            int(m.group(3)) if m.group(3) else None))
    take(rf"\b{_MONTH_RE}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}}))?",
         lambda m: explicit(int(m.group(2)), _month(m.group(1)),
                            int(m.group(3)) if m.group(3) else None))
    take(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b",
         lambda m: explicit(int(m.group(1)), int(m.group(2)),
                            (int(m.group(3)) + 2000 if len(m.group(3)) == 2 else int(m.group(3)))
                            if m.group(3) else None))

    def day_of_month(day: int) -> Optional[list[date]]:
        found = _safe_date(today.year, today.month, day)
        if found is None or found < today:
            month = today.month % 12 + 1
            year = today.year + (1 if month == 1 else 0)
            found = _safe_date(year, month, day)
        if found is None:
            problems.append(f"the {day}th is not a real date")
            return None
        return [found]

    take(r"\b(?:on\s+)?the\s+(\d{1,2})(?:st|nd|rd|th)\b|\bon\s+(\d{1,2})(?:st|nd|rd|th)\b",
         lambda m: day_of_month(int(m.group(1) or m.group(2))))

    take(r"\bday after tomorrow\b", lambda m: [today + timedelta(days=2)])
    take(r"\btomorrow\b", lambda m: [today + timedelta(days=1)])
    take(r"\b(?:today|tonight)\b", lambda m: [today])
    take(rf"\bin\s+{_N}\s+days?\b", lambda m: [today + timedelta(days=_number(m.group(1)))])

    def weekend(m: re.Match[str]) -> list[date]:
        if today.weekday() == 6:  # Sunday: this weekend is today
            this, following = [today], today + timedelta(days=6)
        else:
            saturday = _upcoming(today, 5, include_today=True)
            this, following = [saturday, saturday + timedelta(days=1)], saturday + timedelta(days=7)
        if m.group(1) == "next":  # read either way: ask
            return this + [following, following + timedelta(days=1)]
        return this

    take(r"\b(this|next|coming)?\s*weekend\b", weekend)

    def weekday(m: re.Match[str]) -> list[date]:
        qualifier, name = m.group(1), m.group(2)
        index = WEEKDAYS.index(name)
        if qualifier in ("this", "coming", "upcoming"):
            return [_upcoming(today, index, include_today=True)]
        if qualifier == "next":
            first = _upcoming(today, index, include_today=False)
            return [first, first + timedelta(days=7)]
        first = _upcoming(today, index, include_today=True)
        return [first, first + timedelta(days=7)] if first == today else [first]

    take(rf"\b(?:(this|next|coming|upcoming)\s+)?({'|'.join(WEEKDAYS)})\b", weekday)
    return readings, problems


# ---------------------------------------------------------------------------
# Times
# ---------------------------------------------------------------------------
_T = r"(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?"


def _minutes(hour: str, minute: Optional[str], suffix: Optional[str], context: Optional[str]) -> list[int]:
    """Minutes since midnight; two readings when am/pm is unknown."""
    h, mins = int(hour), int(minute or 0)
    if h > 23 or mins > 59:
        return []
    suffix = (suffix or "").replace(".", "") or None
    if suffix:
        if h == 0 or h > 12:
            return []
        return [(h % 12 + (12 if suffix == "pm" else 0)) * 60 + mins]
    if h == 0 or h > 12:  # 24-hour clock
        return [h * 60 + mins]
    if context:
        return [(h % 12 + (12 if context == "pm" else 0)) * 60 + mins]
    am = (h % 12) * 60 + mins
    return [am, am + 12 * 60]


def read_times(low: str) -> dict[str, list[int]]:
    """'preferred', 'soft', 'earliest', 'latest' -> readings in minutes."""
    found: dict[str, list[int]] = {}
    text = low
    if re.search(r"\bmorning\b", text):
        context = "am"
    elif re.search(r"\b(?:evening|night|tonight|afternoon)\b", text):
        context = "pm"
    else:
        context = None
    text = re.sub(r"\bnoon\b", "12 pm", text)

    def add(kind: str, values: list[int]) -> None:
        if values:
            found.setdefault(kind, [])
            found[kind].extend(v for v in values if v not in found[kind])

    def strip(pattern: str, handler) -> None:
        nonlocal text
        for match in list(re.finditer(pattern, text)):
            handler(match)
        text = re.sub(pattern, " ", text)

    def between(m: re.Match[str]) -> None:
        h1, m1, s1, h2, m2, s2 = m.groups()
        s2n = (s2 or "").replace(".", "") or context
        s1n = (s1 or "").replace(".", "") or None
        if s1n is None and s2n:
            s1n = s2n
            if int(h1) % 12 > int(h2) % 12 and s2n == "pm":
                s1n = "am"
        add("earliest", _minutes(h1, m1, s1n, context))
        add("latest", _minutes(h2, m2, s2n, context))

    strip(rf"\bbetween\s+{_T}\s+(?:and|to|-)\s+{_T}", between)
    strip(rf"\b{_T}\s*(?:-|to)\s*{_T}(?=\s|$|[,.])" , lambda m: between(m) if (m.group(3) or m.group(6)) else None)
    strip(rf"\b(?:after|from|not before|no earlier than|later than|post)\s+{_T}",
          lambda m: add("earliest", _minutes(m.group(1), m.group(2), m.group(3), context)))
    strip(rf"\b(?:before|until|till|by|not after|no later than|earlier than)\s+{_T}",
          lambda m: add("latest", _minutes(m.group(1), m.group(2), m.group(3), context)))
    strip(rf"\b(?:around|about|approx(?:imately)?|roughly|close to|near)\s+{_T}",
          lambda m: add("soft", _minutes(m.group(1), m.group(2), m.group(3), context)))
    strip(rf"\b{_T}\s*(?:ish\b|or so\b)",
          lambda m: add("soft", _minutes(m.group(1), m.group(2), m.group(3), context)))
    def plain(m: re.Match[str], suffix: Optional[str]) -> None:
        kind = "soft" if _is_soft(text, m.start(), m.end()) else "preferred"
        add(kind, _minutes(m.group(1), m.group(2), suffix, context))

    strip(r"\bat\s+(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?(?!\s*(?:tickets?|seats?|people|/|-\d))",
          lambda m: plain(m, m.group(3)))
    # Any other clock time: needs am/pm, or hh:mm.
    strip(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)", lambda m: plain(m, m.group(3)))
    strip(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", lambda m: plain(m, None))
    return found


def window_for(low: str) -> Optional[tuple[int, Optional[int]]]:
    for word, window in WINDOWS.items():
        if re.search(rf"\b{word}\b", low):
            return window
    if re.search(r"\btonight\b", low):
        return (TONIGHT_EARLIEST, None)
    return None


# ---------------------------------------------------------------------------
# Other slots
# ---------------------------------------------------------------------------
_PRICE = [
    re.compile(
        r"\b(?:under|below|less than|max(?:imum)?|up ?to|within|not more than|no more than"
        r"|budget(?: of| is)?|cheaper than|at most)\s*(?:rs\.?|inr|₹)?\s*(\d{2,5})(?:\.\d+)?"
        r"(?!\s*(?:tickets?|seats?|people|persons?|am\b|pm\b|:|%))"
    ),
    re.compile(r"(?:rs\.?|₹|inr)\s*(\d{2,5})\s*(?:max|or less|and below|tops|at most)\b"),
]


def _max_price(low: str) -> list[float]:
    prices = [float(m.group(1)) for pattern in _PRICE for m in pattern.finditer(low)]
    return list(dict.fromkeys(prices))


def _seat_preference(low: str) -> Optional[str]:
    match = re.search(r"\b(front|back|last|middle|centre|center|corner)\s+(?:rows?|seats?|section|side)\b", low)
    if match:
        return _SEAT_POSITION[match.group(1)]
    for word in _SEAT_CLASS:
        if re.search(rf"\b{word}s?\b", low):
            return word
    return None


def _is_soft(low: str, start: int, end: int) -> bool:
    return bool(_SOFT_BEFORE.search(low[max(0, start - 30):start]) or _SOFT_AFTER.search(low[end:end + 25]))


_THEATRE_STOP = {
    "on", "for", "at", "in", "tomorrow", "today", "tonight", "this", "next", "around", "after",
    "before", "between", "by", "with", "and", "or", "please", "if", "ideally", "preferably",
    *WEEKDAYS, *MONTHS, *CITY_ALIASES,
}


def _theatre(text: str) -> tuple[Optional[str], Optional[str], tuple[int, int]]:
    """(name, 'soft'|'hard', span) of a named theatre."""
    low = text.lower()
    chain = re.search(r"\b(" + "|".join(THEATRE_CHAINS) + r")\b", low)
    if chain:
        words = [THEATRE_CHAINS[chain.group(1)]]
        end = chain.end()
        for word_match in re.finditer(r"\S+", text[chain.end():]):
            raw = word_match.group(0)
            word = raw.rstrip(".,!?;")
            if (
                not word
                or len(words) >= 4
                or word.lower() in _THEATRE_STOP
                or not (word[0].isupper() or word[0].isdigit())
                or re.fullmatch(r"\d+(?:[:.]\d{2})?(?:am|pm)?", word.lower())
            ):
                break
            words.append(word)
            end = chain.end() + word_match.start() + len(word)
            if raw != word:  # punctuation ends the name
                break
        return " ".join(words), "soft" if _is_soft(low, chain.start(), end) else "hard", (chain.start(), end)
    generic = re.search(
        r"\bat\s+((?:[A-Z][\w'&.-]*\s+){0,3}?[A-Z][\w'&.-]*)\s+(cinemas?|theat(?:re|er)s?|multiplex)\b", text
    )
    if generic:
        name = f"{generic.group(1)} {generic.group(2)}"
        return name, "soft" if _is_soft(low, generic.start(), generic.end()) else "hard", generic.span()
    return None, None, (0, 0)


_AT_NAME = re.compile(r"\b(?i:at)\s+([A-Z][\w'&.-]*(?:\s+[A-Z][\w'&.-]*){0,3})")


def _theatre_at(text: str) -> tuple[Optional[str], Optional[str], tuple[int, int]]:
    """A capitalised name after "at" ("at Galaxy", "at Marina Mall") that is
    not a city, a day or a time: a theatre that is not a known chain."""
    for match in _AT_NAME.finditer(text):
        after = text[match.start(1):].lower()
        if any(re.match(rf"{re.escape(alias)}\b", after) for alias in CITY_ALIASES):
            continue  # "at Navi Mumbai" is a city
        words = []
        for word in match.group(1).split():
            word = word.rstrip(".,!?;")
            if not word or word.lower() in _THEATRE_STOP or word.lower() in _OPENING_WORDS:
                break
            words.append(word)
        name = " ".join(words)
        if not name:
            continue
        end = match.start(1) + len(name)
        low = text.lower()
        return name, "soft" if _is_soft(low, match.start(), end) else "hard", (match.start(), end)
    return None, None, (0, 0)


# "watch a film in Pune": what follows "film" is the city, not a title.
_NO_SLOT_NEXT = r"(?!(?:in|at|on|near|for|tomorrow|today|tonight|this|next)\b)"

_TITLE_STARTERS = [
    r"\b(?:tickets?|seats?)\s+(?:for|to|of)\s+(?:the\s+(?:movie|film)\s+)?",
    r"\b(?:watch|see|catch)\s+(?:(?:the|a|an)\s+(?:movie|film)\s+(?:called\s+|named\s+)?)?" + _NO_SLOT_NEXT,
    r"\b(?:movie|film)\s+(?:called\s+|named\s+)?" + _NO_SLOT_NEXT,
    r"\bfor\s+(?:the\s+(?:movie|film)\s+)?(?!(?:\d|me\b|us\b|a couple\b))",
    r"\bbook\s+(?:me\s+)?(?!(?:\d|a\b|an\b|the\s+tickets?\b|tickets?\b|seats?\b|"
    + "|".join(NUMBER_WORDS) + r")\b)",
]


_OPENING_WORDS = {
    "i", "i'm", "i'd", "im", "id", "we", "we're", "book", "get", "can", "could", "would", "please",
    "pls", "hi", "hey", "hello", "need", "want", "my", "me", "show", "find", "any", "is", "are",
    "what", "how", "tickets", "ticket", "seats", "let's", "lets", "reserve",
    "buy", "just", "only", "in", "at", "on", "for", *NUMBER_WORDS, *WEEKDAYS, "today",
    "tomorrow", "tonight", "this", "next",
}


def _movie(text: str, today: date) -> tuple[Optional[str], tuple[int, int]]:
    quoted = re.search(r"[\"“]([^\"“”]{1,80}?)[\"”]", text)
    if quoted:
        return quoted.group(1).strip(), quoted.span()
    for starter in _TITLE_STARTERS:
        for match in re.finditer(starter + r"(.+?)" + _TITLE_END, text, re.IGNORECASE):
            title = _clean_title(match.group(1), today)
            if title:
                return title, match.span(1)
    # A capitalised title opening the message: "Dune tickets for 4", "Kalki at 9".
    # Also after a short lead-in clause: "just me, Dune in Pune".
    starts = [0] + [m.end() for m in re.finditer(r",\s*", text[:40])]
    for start in starts:
        opening = re.compile(r"\s*([A-Z0-9].*?)" + _TITLE_END).match(text, start)
        if opening and opening.group(1).split()[0].lower() not in _OPENING_WORDS:
            title = _clean_title(opening.group(1), today)
            if title:
                return title, opening.span(1)
    # A list of slots, typed in lower case: "the lost orbit, chennai, tomorrow, 3".
    if text.count(",") >= 2:
        position = 0
        for item in text.split(","):
            start = position + len(item) - len(item.lstrip())
            position += len(item) + 1
            words = item.split()
            if not words or words[0].lower() in _OPENING_WORDS or re.search(r"\d", item):
                continue
            title = _clean_title(item, today)
            if title:
                return title, (start, start + len(item.strip()))
    return None, (0, 0)


def _looks_like_another_slot(title: str, today: date) -> bool:
    low = title.lower()
    if low in _NOT_A_TITLE or title.isdigit() or low in CITY_ALIASES or low in LANGUAGES:
        return True
    if re.fullmatch(r"[\d\s:.]*(?:am|pm|a\.m\.|p\.m\.)?", low):
        return True
    readings, _ = read_dates(low, today)
    return bool(readings) and len(low.split()) <= 3


def _clean_title(raw: str, today: date) -> Optional[str]:
    title = re.sub(r"\s+", " ", raw).strip(" -:,.'\"")
    title = re.sub(r"^(?:the\s+)?(?:movie|film)\s+", "", title, flags=re.IGNORECASE)
    title = re.sub(r"\s+(?:movie|film|show)?\s*(?:tickets?|seats?)?$", "", title, flags=re.IGNORECASE)
    title = re.sub(r"\s+(?:movie|film|show)$", "", title, flags=re.IGNORECASE)
    if not title or _looks_like_another_slot(title, today):
        return None
    return title


_ANSWER_LEADS = re.compile(
    r"^(?:(?:it'?s|its|it is|the movie is|movie is|the movie|i want(?: to (?:watch|see))?|i'd like(?: to (?:watch|see))?"
    r"|let'?s (?:watch|see|go to)|watch|see|book|in|at|i'?m in|i am in|i live in|city is|the city is|near|for)\s+)+",
    re.IGNORECASE,
)


def _bare_answer(text: str) -> Optional[str]:
    answer = _ANSWER_LEADS.sub("", text.strip())
    answer = re.sub(r"\s*(?:please|pls|thanks|thank you)\W*$", "", answer, flags=re.IGNORECASE)
    answer = answer.strip(" .!?,\"'")
    return answer or None


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def parse_rules(text: str, today: date, *, expecting: Optional[str] = None) -> TaskDraft:
    """
    Fill the slots one message states. ``expecting`` is the slot the last
    question asked for: a bare answer ("3", "Chennai", "Dune") is read as it.
    """
    fixed = normalise(text)
    low = fixed.lower()
    draft = TaskDraft()

    # Movie first: a city or a number inside the title is not a slot.
    movie, movie_span = _movie(fixed, today)
    outside = low[: movie_span[0]] + " " * (movie_span[1] - movie_span[0]) + low[movie_span[1]:]

    theatre, theatre_hardness, theatre_span = _theatre(fixed)
    if not theatre:
        # Not inside the title ("Breakfast at Tiffany's").
        blanked = fixed[: movie_span[0]] + " " * (movie_span[1] - movie_span[0]) + fixed[movie_span[1]:]
        theatre, theatre_hardness, theatre_span = _theatre_at(blanked)
    if theatre:
        outside = outside[: theatre_span[0]] + " " * (theatre_span[1] - theatre_span[0]) + outside[theatre_span[1]:]
        draft.preferred_theatre = theatre
        draft.theatre_hardness = theatre_hardness

    # City
    cities: list[str] = []
    for alias in sorted(CITY_ALIASES, key=len, reverse=True):
        if re.search(rf"\b{re.escape(alias)}\b", outside):
            outside_city = re.sub(rf"\b{re.escape(alias)}\b", " ", outside)
            if CITY_ALIASES[alias] not in cities:
                cities.append(CITY_ALIASES[alias])
            outside = outside_city
    if not cities:
        for token in re.findall(r"[a-z]{5,}", outside):
            if token in _KEYWORDS:
                continue
            close = get_close_matches(token, _SINGLE_WORD_CITIES, n=1, cutoff=0.8)
            if close and CITY_ALIASES[close[0]] not in cities:
                cities.append(CITY_ALIASES[close[0]])

    # Dates
    readings, date_problems = read_dates(outside, today)
    options = sorted({d for reading in readings for d in reading})
    if len(readings) == 1 and len(readings[0]) == 1 or len(options) == 1:
        draft.show_date = options[0]
    elif options:
        draft.ambiguous["show_date"] = [
            Choice(label=date_label(d, today), value=d.isoformat()) for d in options
        ]
    elif date_problems:
        draft.invalid["show_date"] = date_problems[0]

    # Times
    times = read_times(outside)
    for kind, slot in (("earliest", "earliest_time"), ("latest", "latest_time")):
        values = times.get(kind, [])
        if len(values) == 1:
            setattr(draft, slot, format_minutes(values[0]))
        elif values:
            draft.ambiguous[slot] = [Choice(label=format_minutes(v), value=format_minutes(v)) for v in values]
    preferred = times.get("preferred", []) + [v for v in times.get("soft", []) if v not in times.get("preferred", [])]
    if len(preferred) == 1:
        draft.preferred_time = format_minutes(preferred[0])
        draft.time_hardness = "soft" if preferred[0] in times.get("soft", []) else "hard"
    elif preferred:
        draft.ambiguous["preferred_time"] = [
            Choice(label=format_minutes(v), value=format_minutes(v)) for v in preferred
        ]
        draft.time_hardness = "soft" if times.get("soft") else "hard"
    if not times:
        window = window_for(outside)
        if window:
            draft.earliest_time = format_minutes(window[0])
            if window[1] is not None:
                draft.latest_time = format_minutes(window[1])

    # Count
    counts = _ticket_counts(outside, expecting)
    usable = [c for c in counts if 1 <= c <= MAX_TICKETS]
    if len(usable) == 1 and len(counts) == 1:
        draft.ticket_count = usable[0]
    elif len(usable) > 1:
        draft.ambiguous["ticket_count"] = [
            Choice(label=f"{c} ticket" + ("s" if c > 1 else ""), value=str(c)) for c in usable
        ]
    elif counts:
        wrong = next(c for c in counts if not 1 <= c <= MAX_TICKETS)
        draft.invalid["ticket_count"] = f"I can book 1 to {MAX_TICKETS} tickets at a time, not {wrong}"

    # Price and seat
    prices = _max_price(outside)
    if len(prices) == 1:
        draft.max_price = prices[0]
    elif prices:
        draft.ambiguous["max_price"] = [Choice(label=f"₹{p:g}", value=f"{p:g}") for p in prices]
    draft.seat_preference = _seat_preference(outside)

    # Language: "in Hindi", "the Tamil version", "preferably Telugu".
    languages: list[str] = []
    hardness = "hard"
    for match in _LANGUAGE_RE.finditer(outside):
        name = LANGUAGES[match.group(1)]
        if name not in languages:
            languages.append(name)
        # "preferably in Hindi", "ideally the Tamil version"
        before = re.sub(r"(?:\b(?:in|the)\s+)+$", "", outside[max(0, match.start() - 40):match.start()])
        if _SOFT_BEFORE.search(before) or _SOFT_AFTER.search(outside[match.end():match.end() + 35]):
            hardness = "soft"
    if len(languages) == 1:
        draft.language = languages[0]
        draft.language_hardness = hardness
    elif languages:
        draft.ambiguous["language"] = [Choice(label=n, value=n) for n in languages]
        draft.language_hardness = hardness

    # A bare answer to the question just asked ("Dune", "Tirupati").
    if expecting in ("movie", "city") and (movie is None if expecting == "movie" else not cities):
        answer = _bare_answer(fixed)
        head = re.match(r"\s*(.+?)" + _TITLE_END, answer or "", re.IGNORECASE)
        candidate = re.sub(r"\s+", " ", head.group(1)).strip(" .,!?'\"") if head else ""
        if candidate and not _looks_like_another_slot(candidate, today):
            if expecting == "movie":
                movie = candidate
            elif re.fullmatch(r"[A-Za-z][A-Za-z .-]{1,40}", candidate) and len(candidate.split()) <= 3:
                cities.append(canonical_city(candidate) or candidate.title())

    draft.movie = movie
    if len(cities) == 1:
        draft.city = cities[0]
    elif cities:
        draft.ambiguous["city"] = [Choice(label=c, value=c) for c in cities]
    return TaskDraft.model_validate(draft.model_dump())


# ---------------------------------------------------------------------------
# Saved preferences (M18): "remember I like the back rows at PVR"
# ---------------------------------------------------------------------------
_NAMED_THEATRE = re.compile(
    r"\b(?:theat(?:re|er)|cinema|multiplex)\s+is\s+([A-Za-z0-9][\w'&:. -]{1,60}?)\s*(?=[,;!?]|\.\s|\.?$|\s+and\b)",
    re.IGNORECASE,
)
_NAMED_CITY = re.compile(
    r"\b(?:city\s+is|i\s+live\s+in|i'?m\s+in|i\s+am\s+in|i'?m\s+based\s+in|i\s+am\s+based\s+in)\s+"
    r"([A-Za-z][A-Za-z .-]{1,40}?)\s*(?=[,;!?]|\.\s|\.?$|\s+and\b)",
    re.IGNORECASE,
)
FORGET_WORDS = {
    "city": "city",
    "theatre": "preferred_theatre", "theater": "preferred_theatre", "cinema": "preferred_theatre",
    "seat": "seat_preference", "seats": "seat_preference", "row": "seat_preference", "rows": "seat_preference",
    "budget": "max_price", "price": "max_price", "prices": "max_price",
    "language": "language",
}


def parse_preferences(text: str) -> dict[str, object]:
    """The preferences one message states: city, preferred_theatre,
    seat_preference, max_price, language. Only what is written; a slot with
    two readings (two cities, two prices) is left out, never guessed.

    Unlike ``parse_rules`` this does not look for a movie: in "Remember my
    city is Chennai" nothing is a title.
    """
    fixed = normalise(text)
    found: dict[str, object] = {}

    theatre, _, span = _theatre(fixed)
    if not theatre:
        named = _NAMED_THEATRE.search(fixed)
        if named:
            theatre, span = named.group(1).strip(" .,'\""), named.span(1)
    if not theatre:
        theatre, _, span = _theatre_at(fixed)
    if not theatre:
        bare = re.search(r"((?:[A-Z][\w'&.-]*\s+){0,3}?[A-Z][\w'&.-]*\s+(?:Cinemas?|Theat(?:re|er)s?|Multiplex))\b", fixed)
        if bare:
            theatre, span = bare.group(1), bare.span(1)
    if theatre:
        found["preferred_theatre"] = theatre
        fixed = fixed[: span[0]] + " " * (span[1] - span[0]) + fixed[span[1]:]
    low = fixed.lower()

    cities = []
    for alias in sorted(CITY_ALIASES, key=len, reverse=True):
        if re.search(rf"\b{re.escape(alias)}\b", low):
            low = re.sub(rf"\b{re.escape(alias)}\b", " ", low)
            if CITY_ALIASES[alias] not in cities:
                cities.append(CITY_ALIASES[alias])
    if not cities:
        named = _NAMED_CITY.search(fixed)
        if named and len(named.group(1).split()) <= 3 and not _LANGUAGE_RE.search(named.group(1).lower()):
            cities.append(canonical_city(named.group(1)) or named.group(1).strip().title())
    if len(cities) == 1:
        found["city"] = cities[0]

    languages = list(dict.fromkeys(LANGUAGES[m.group(1)] for m in _LANGUAGE_RE.finditer(low)))
    if len(languages) == 1:
        found["language"] = languages[0]

    seat = _seat_preference(low)
    if seat:
        found["seat_preference"] = seat

    prices = _max_price(low)
    if len(prices) == 1:
        found["max_price"] = prices[0]
    return found


def preferences_to_forget(text: str) -> list[str]:
    """Which saved preferences "forget my city and seats" names; every one
    for "forget my preferences" / "clear everything"."""
    low = text.lower()
    if re.search(r"\b(?:preferences?|everything|all of (?:it|them)|defaults?|profile)\b", low):
        return ["city", "preferred_theatre", "seat_preference", "max_price", "language"]
    return list(dict.fromkeys(slot for word, slot in FORGET_WORDS.items() if re.search(rf"\b{word}\b", low)))
