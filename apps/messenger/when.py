"""Dates and times as people type them in a message. Pure: the caller says what today is.

It never guesses. Text it does not fully understand gives None, and an hour from 1 to 12 with no
AM or PM is reported as unclear, because the office is open from 7 in the morning to 2 at night.
"""

import re
from dataclasses import dataclass
from datetime import date, time, timedelta

MONTHS = {
    name: number
    for number, names in enumerate(
        (
            "jan january",
            "feb february",
            "mar march",
            "apr april",
            "may",
            "jun june",
            "jul july",
            "aug august",
            "sep sept september",
            "oct october",
            "nov november",
            "dec december",
        ),
        1,
    )
    for name in names.split()
}
WEEKDAYS = {
    name: number
    for number, names in enumerate(
        (
            "mon monday",
            "tue tues tuesday",
            "wed wednesday",
            "thu thur thurs thursday",
            "fri friday",
            "sat saturday",
            "sun sunday",
        )
    )
    for name in names.split()
}

_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
_TIME = re.compile(
    r"\b(?:(?P<word>noon|midnight)"
    r"|(?P<hour>[0-9]{1,2})(?::(?P<minute>[0-9]{2}))?\s*(?P<half>[ap])\.?m\.?(?![a-z])"
    r"|(?P<hour24>[0-9]{1,2}):(?P<minute24>[0-9]{2}))"
)
_NUMERIC = re.compile(r"([0-9]{1,2})[/-]([0-9]{1,2})(?:[/-]([0-9]{2}|[0-9]{4}))?")
_NAMED = re.compile(rf"({_MONTH})\.? ?([0-9]{{1,2}})(?:st|nd|rd|th)?(?: ([0-9]{{4}}))?")
_DAY_FIRST = re.compile(rf"([0-9]{{1,2}})(?:st|nd|rd|th)? (?:of )?({_MONTH})\.?(?: ([0-9]{{4}}))?")


@dataclass(frozen=True)
class Typed:
    day: date | None = None
    at: time | None = None
    unclear_time: bool = False  # an hour was given that could be morning or evening


def _time(found):
    """(time or None, unclear) from a match of _TIME."""
    if found["word"]:
        return time(12 if found["word"] == "noon" else 0), False
    if found["half"]:
        hour, minute = int(found["hour"]), int(found["minute"] or 0)
        if not (1 <= hour <= 12 and minute < 60):
            return None, False
        return time(hour % 12 + (12 if found["half"] == "p" else 0), minute), False
    written, minute = found["hour24"], int(found["minute24"])
    hour = int(written)
    if hour > 23 or minute > 59:
        return None, False
    # 13:00, 00:30 and 08:00 are clock times. 8:00 could be either end of the day.
    if hour >= 13 or hour == 0 or written.startswith("0"):
        return time(hour, minute), False
    return None, True


def _on(month, day, year, today):
    """That month and day, in the coming twelve months when no year was typed."""
    try:
        if year:
            number = int(year)
            return date(number + 2000 if number < 100 else number, month, day)
        this = date(today.year, month, day) if (month, day) != (2, 29) else None
    except ValueError:
        return None
    if this and this >= today:
        return this
    try:
        return date(today.year + 1, month, day)
    except ValueError:  # 29 February
        return None


def _day(text, today):
    if text in ("today", "tonight"):
        return today
    if text in ("tomorrow", "tmrw", "tmr"):
        return today + timedelta(days=1)
    if text in WEEKDAYS:
        ahead = (WEEKDAYS[text] - today.weekday()) % 7
        # "Friday" said on a Friday could mean today or next week.
        return today + timedelta(days=ahead) if ahead else None
    if found := _NUMERIC.fullmatch(text):
        return _on(int(found[1]), int(found[2]), found[3], today)
    if found := _NAMED.fullmatch(text):
        return _on(MONTHS[found[1]], int(found[2]), found[3], today)
    if found := _DAY_FIRST.fullmatch(text):
        return _on(MONTHS[found[2]], int(found[1]), found[3], today)
    # "Friday, Jan 1": the weekday must agree with the date.
    first, _, rest = text.partition(" ")
    if first in WEEKDAYS and rest:
        day = _day(rest, today)
        return day if day and day.weekday() == WEEKDAYS[first] else None
    return None


def parse(text, today):
    """What `text` says about a day and a time, or None when it is not only that."""
    if not isinstance(text, str) or len(text) > 60:
        return None
    text = " ".join(text.lower().replace(",", " ").split())
    times = list(_TIME.finditer(text))
    at, unclear = None, False
    if times:
        if len(times) > 1:
            return None
        found = times[0]
        at, unclear = _time(found)
        if at is None and not unclear:
            return None
        text = f"{text[: found.start()]} {text[found.end() :]}"
    words = [w for w in text.replace("@", " ").split() if w not in ("at", "on", "around")]
    rest = " ".join(words)
    if not rest:
        return Typed(None, at, unclear) if times else None
    day = _day(rest, today)
    return Typed(day, at, unclear) if day else None
