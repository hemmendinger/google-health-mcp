"""Reading and writing dates and times."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from google_health_mcp.errors import InputError
from google_health_mcp.times import (
    Span,
    load_zone,
    parse_instant,
    parse_seconds,
    read_instant,
    read_range,
    start_of_day,
    to_instant,
    utc_text,
)

BERLIN = ZoneInfo("Europe/Berlin")
TODAY = date(2026, 1, 15)


def span(start: str | None, end: str | None, **options: Any) -> Span:
    values: dict[str, Any] = {"today": lambda: TODAY, "default_days": 7, "times_allowed": True}
    return read_range(start, end, names=("start", "end"), **values | options)


def test_a_range_of_days_includes_both() -> None:
    found = span("2026-01-10", "2026-01-12")
    assert found.describe() == {"from": "2026-01-10", "to": "2026-01-12"}
    assert found.days() == [date(2026, 1, 10), date(2026, 1, 11), date(2026, 1, 12)]
    assert found.end == datetime(2026, 1, 13)
    assert found.length == timedelta(days=3)


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (None, None, {"from": "2026-01-09", "to": "2026-01-15"}),
        ("2026-01-01", None, {"from": "2026-01-01", "to": "2026-01-15"}),
        ("2026-01-15", "2026-01-15", {"from": "2026-01-15", "to": "2026-01-15"}),
        ("2026-01-15T08:00", None, {"from": "2026-01-15T08:00:00", "until": "2026-01-16T00:00:00"}),
        (
            "2026-01-10T08:00",
            "2026-01-10T09:30:15",
            {"from": "2026-01-10T08:00:00", "until": "2026-01-10T09:30:15"},
        ),
    ],
)
def test_ranges(start: str | None, end: str | None, expected: dict[str, str]) -> None:
    assert span(start, end).describe() == expected


def test_today_is_looked_up_only_when_it_matters() -> None:
    def fail() -> date:
        raise AssertionError("not needed")

    assert span("2026-01-10", "2026-01-12", today=fail).whole_days


@pytest.mark.parametrize(
    ("start", "end", "message"),
    [
        (None, "2026-01-10", "end was given without start"),
        ("2026-01-12", "2026-01-10", r"start \(2026-01-12\) must not be after end \(2026-01-10\)"),
        ("2026-01-10T10:00", "2026-01-10T10:00", "must be before"),
        ("2026-01-10T10:00", "2026-01-11", "must both be dates or both be date-times"),
        ("2026-02-30", None, "'2026-02-30' is not on the calendar"),
        ("10.01.2026", None, "start must be a date such as 2026-01-31 or a local date-time"),
        ("2026-01-10T10:00:00Z", None, "without an offset"),
        ("2026-1-5", None, "start must be a date"),
        ("٢٠٢٦-٠١-١٠", None, "start must be a date"),
        ("0001-01-01", None, "in the years 1900 to 2100"),
        ("x" * 500, None, r"'x{60}\.\.\.'"),
        ("2026-01-10\n", None, "start must be a date"),
    ],
)
def test_ranges_that_are_refused(start: str | None, end: str | None, message: str) -> None:
    with pytest.raises(InputError, match=message):
        span(start, end)


def test_times_can_be_disallowed() -> None:
    with pytest.raises(InputError, match="start must be a date such as 2026-01-31, not '2026-01-10T10:00'"):
        span("2026-01-10T10:00", None, times_allowed=False)


def test_moments_can_be_widened_to_days() -> None:
    assert span("2026-01-10T10:00", "2026-01-12T00:00").as_days().describe() == {
        "from": "2026-01-10",
        "to": "2026-01-12",
    }


# Clock changes: Berlin skips 02:00 to 03:00 on 2026-03-29 and repeats it on 2026-10-25.


def test_a_day_with_a_clock_change_is_shorter_or_longer() -> None:
    hours = []
    for day in ("2026-03-29", "2026-10-25", "2026-07-01"):
        start, end = span(day, day).to_instants(BERLIN)
        hours.append((end - start) / timedelta(hours=1))
    assert hours == [23, 25, 24]


def test_where_midnight_does_not_exist_the_day_begins_with_the_change() -> None:
    # Beirut goes from 00:00 to 01:00.
    assert start_of_day(date(2026, 3, 29), ZoneInfo("Asia/Beirut")) == datetime(2026, 3, 28, 22, tzinfo=UTC)


@pytest.mark.parametrize(
    ("local", "problem"), [("2026-03-29T02:30", "does not exist"), ("2026-10-25T02:30", "occurs twice")]
)
def test_doubtful_local_times_are_refused(local: str, problem: str) -> None:
    with pytest.raises(InputError, match=problem):
        to_instant(datetime.fromisoformat(local), BERLIN)


@pytest.mark.parametrize("local", ["2026-03-29T01:59:59", "2026-03-29T03:00", "2026-10-25T03:00"])
def test_times_next_to_a_clock_change_are_fine(local: str) -> None:
    moment = datetime.fromisoformat(local)
    assert to_instant(moment, BERLIN).astimezone(BERLIN).replace(tzinfo=None) == moment


# Zones, instants and durations


@pytest.mark.parametrize("name", ["CON", "NUL", "../../etc/passwd", "", "Europe", "europe/berlin", "C:\\x"])
def test_names_that_are_no_zone_are_not_opened(name: str) -> None:
    assert load_zone(name) is None


def test_zones_are_found_by_name() -> None:
    assert load_zone("Australia/Sydney") == ZoneInfo("Australia/Sydney")


def test_instants_are_read_as_a_tool_wrote_them() -> None:
    expected = datetime(2026, 1, 14, 8, 0, 5, tzinfo=UTC)
    assert read_instant("record_start", "2026-01-14T09:00:05+01:00") == expected
    assert read_instant("record_start", "2026-01-14T08:00:05Z") == expected
    for wrong in ("2026-01-14", "2026-01-14T09:00:05", "2026-13-14T09:00:05Z"):
        with pytest.raises(InputError, match="exactly as it was returned"):
            read_instant("record_start", wrong)
    for far in ("0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00"):
        with pytest.raises(InputError, match="in the years 1900 to 2100"):
            read_instant("record_start", far)


def test_googles_times_and_durations() -> None:
    assert utc_text(parse_instant("2026-01-14T08:00:05.123456789Z")) == "2026-01-14T08:00:05Z"
    assert [parse_seconds(text) for text in ("1800s", "0.250s", "-3600s")] == [1800, 0.25, -3600]
    with pytest.raises(ValueError, match="no offset"):
        parse_instant("2026-01-14T08:00:05")
    with pytest.raises(ValueError, match="unknown form"):
        parse_seconds("30m")
