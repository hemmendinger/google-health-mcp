"""Dates and times: reading what the caller and Google send, and writing what the caller reads.

Nothing in this module knows the current time or the owner's time zone; both are passed in.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from functools import lru_cache
from zoneinfo import ZoneInfo, available_timezones

from .errors import InputError

_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_DATE_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(:[0-9]{2})?")
_INSTANT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})"
)
_DURATION = re.compile(r"(-?[0-9]+(?:\.[0-9]+)?)s")

_ONE_DAY = timedelta(days=1)
_EARLIEST_YEAR = 1900
_LATEST_YEAR = 2100


@lru_cache(maxsize=1)
def _known_zones() -> frozenset[str]:
    return frozenset(available_timezones())


def load_zone(name: str) -> ZoneInfo | None:
    """The time zone with this IANA name, or None when there is none.

    The name is looked up in the list of zones first, because `ZoneInfo` uses it as a file name: on Windows a
    name such as "CON" opens the console and waits for ever.
    """
    return ZoneInfo(name) if name in _known_zones() else None


@dataclass(frozen=True, slots=True)
class Span:
    """A range of local wall-clock time. The end is not part of the range."""

    start: datetime
    end: datetime
    whole_days: bool

    @classmethod
    def of_days(cls, first: date, last: date) -> Span:
        """The range from the first to the last day, both included."""
        midnight = time()
        return cls(datetime.combine(first, midnight), datetime.combine(last + _ONE_DAY, midnight), True)

    @property
    def first_day(self) -> date:
        return self.start.date()

    @property
    def last_day(self) -> date:
        return (self.end - timedelta.resolution).date()

    @property
    def length(self) -> timedelta:
        return self.end - self.start

    def days(self) -> list[date]:
        """Every day the range touches, oldest first."""
        count = (self.last_day - self.first_day).days + 1
        return [self.first_day + timedelta(days=offset) for offset in range(count)]

    def as_days(self) -> Span:
        """The same range in whole days, with the days of both given ends included."""
        return self if self.whole_days else Span.of_days(self.start.date(), self.end.date())

    def to_instants(self, zone: tzinfo) -> tuple[datetime, datetime]:
        """Start and end as UTC instants. A day starts at its local midnight."""
        if self.whole_days:
            return start_of_day(self.start.date(), zone), start_of_day(self.end.date(), zone)
        return to_instant(self.start, zone), to_instant(self.end, zone)

    def describe(self) -> dict[str, str]:
        """For `meta.range`: `to` is part of the range, `until` is not."""
        if self.whole_days:
            return {"from": self.first_day.isoformat(), "to": self.last_day.isoformat()}
        return {"from": self.start.isoformat(), "until": self.end.isoformat()}


def read_range(
    start: str | None,
    end: str | None,
    *,
    today: Callable[[], date],
    default_days: int,
    names: tuple[str, str],
    times_allowed: bool,
) -> Span:
    """The range a tool was asked for.

    `today` is called only when the answer depends on it, because finding it can need a request. Without a
    start the range is the last `default_days` days; without an end it runs to the end of today.
    """
    start_name, end_name = names
    if start is None and end is not None:
        raise InputError(f"{end_name} was given without {start_name}. Give both, or only {start_name}.")
    first = None if start is None else _read_moment(start_name, start, times_allowed)
    last = None if end is None else _read_moment(end_name, end, times_allowed)
    if first is not None and last is not None and isinstance(first, datetime) != isinstance(last, datetime):
        raise InputError(f"{start_name} and {end_name} must both be dates or both be date-times.")
    if last is None:
        last = today()
    if first is None:
        first = last - timedelta(days=default_days - 1)
    if isinstance(first, datetime):
        final = last if isinstance(last, datetime) else datetime.combine(last + _ONE_DAY, time())
        if first >= final:
            raise InputError(
                f"{start_name} ({first.isoformat()}) must be before {end_name} ({final.isoformat()})."
            )
        return Span(first, final, whole_days=False)
    if first > last:
        raise InputError(
            f"{start_name} ({first.isoformat()}) must not be after {end_name} ({last.isoformat()})."
        )
    return Span.of_days(first, last)


def _read_moment(name: str, text: str, times_allowed: bool) -> date | datetime:
    rule = f"{name} must be a date such as 2026-01-31"
    if times_allowed:
        rule += " or a local date-time without an offset such as 2026-01-31T14:30"
    try:
        if _DATE.fullmatch(text):
            moment: date | datetime = date.fromisoformat(text)
        elif times_allowed and _DATE_TIME.fullmatch(text):
            moment = datetime.fromisoformat(text)
        else:
            raise InputError(f"{rule}, not {shown(text)}.")
    except ValueError as error:
        raise InputError(f"{rule}; {shown(text)} is not on the calendar.") from error
    _check_year(name, moment, text)
    return moment


def _check_year(name: str, moment: date, text: str) -> None:
    if not _EARLIEST_YEAR <= moment.year <= _LATEST_YEAR:
        raise InputError(
            f"{name} must be in the years {_EARLIEST_YEAR} to {_LATEST_YEAR}, not {shown(text)}."
        )


def read_instant(name: str, text: str) -> datetime:
    """An exact time that a tool returned earlier, with its offset or `Z`, as a UTC instant."""
    rule = (
        f"{name} must be the start of the record exactly as it was returned, such as "
        "2026-01-31T14:30:00+01:00"
    )
    if not _INSTANT.fullmatch(text):
        raise InputError(f"{rule}, not {shown(text)}.")
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as error:
        raise InputError(f"{rule}; {shown(text)} is not on the calendar.") from error
    _check_year(name, moment, text)
    return moment.astimezone(UTC)


def shown(text: str) -> str:
    """A caller's own text as it is quoted back in an error message."""
    return repr(text if len(text) <= 60 else text[:60] + "...")


def start_of_day(day: date, zone: tzinfo) -> datetime:
    """The instant a day begins. Where a clock change skips midnight, that is the moment of the change."""
    return datetime.combine(day, time(), tzinfo=zone).astimezone(UTC)


def to_instant(local: datetime, zone: tzinfo) -> datetime:
    """Turn a local wall-clock time into a UTC instant.

    A time that a clock change skips or repeats is refused, because any choice made here would be a guess.
    """
    earlier = local.replace(tzinfo=zone, fold=0)
    if earlier.utcoffset() == local.replace(tzinfo=zone, fold=1).utcoffset():
        return earlier.astimezone(UTC)
    exists = earlier.astimezone(UTC).astimezone(zone).replace(tzinfo=None) == local
    problem = "occurs twice" if exists else "does not exist"
    raise InputError(
        f"The local time {local.isoformat()} {problem}, because the clocks change on that day. "
        "Use a time at least an hour away from it."
    )


def parse_instant(text: str) -> datetime:
    """A timestamp from Google, which always carries an offset or `Z`."""
    instant = datetime.fromisoformat(text)
    if instant.tzinfo is None:
        raise ValueError("a timestamp has no offset")
    return instant


def parse_seconds(text: str) -> float:
    """A duration from Google, such as "1800s" or "-0.250s", in seconds."""
    match = _DURATION.fullmatch(text)
    if match is None:
        raise ValueError("a duration has an unknown form")
    return float(match.group(1))


def utc_text(instant: datetime) -> str:
    """An instant in UTC, cut to whole seconds, as Google's filters and requests want it."""
    return instant.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
