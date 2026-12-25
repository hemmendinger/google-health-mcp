"""The catalog of data types and the filters built from it."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from google_health_mcp import catalog
from google_health_mcp.catalog import BY_ID, CATALOG, Channel, Op, Shape
from google_health_mcp.errors import InputError, ScopeError
from google_health_mcp.filters import from_instant_filter, span_filter
from google_health_mcp.scopes import BY_NAME, NOT_REQUESTED, REQUESTED, Grant, short_name
from google_health_mcp.shapes import SHAPES
from google_health_mcp.times import Span


def test_the_catalog_has_every_type_once() -> None:
    assert len(CATALOG) == len(BY_ID) == 51
    assert sum(kind.channel is Channel.V4 for kind in CATALOG) == 44
    assert SHAPES.keys() == BY_ID.keys()


def test_every_row_is_complete() -> None:
    for kind in CATALOG:
        assert kind.scope in BY_NAME, kind.id
        assert bool(kind.ops) == (kind.unavailable is None), kind.id
        assert bool(catalog.tools_for(kind)) == bool(kind.ops), kind.id
        assert kind.about[0].isupper(), kind.id
        assert not kind.about.endswith("."), kind.id
        assert (Op.ROLL_UP in kind.ops) == (Op.DAILY_ROLL_UP in kind.ops), kind.id
        assert bool(SHAPES[kind.id].rollup) == (Op.ROLL_UP in kind.ops), kind.id
        assert bool(SHAPES[kind.id].record) == kind.has_records, kind.id


def test_every_requested_permission_is_used() -> None:
    methods = (
        catalog.PROFILE,
        catalog.SETTINGS,
        catalog.IRN_PROFILE,
        catalog.PAIRED_DEVICES,
        catalog.EXPORT_TCX,
    )
    used = {kind.scope for kind in CATALOG} | {name for method in methods for name in method.scopes}
    assert used == {scope.name for scope in REQUESTED}


def test_names_derived_from_the_id() -> None:
    kind = BY_ID["daily-resting-heart-rate"]
    assert (kind.filter_prefix, kind.response_key) == ("daily_resting_heart_rate", "dailyRestingHeartRate")


def test_types_with_a_short_rollup_range() -> None:
    short = {kind.id for kind in CATALOG if Op.ROLL_UP in kind.ops and kind.rollup_days == 14}
    assert short == {"heart-rate", "total-calories", "active-minutes", "calories-in-heart-rate-zone"}


@pytest.mark.parametrize(
    ("type_id", "tools"),
    [
        ("steps", ["get_daily_rollup", "get_intraday", "get_data_points"]),
        ("total-calories", ["get_daily_rollup", "get_intraday"]),
        ("sleep", ["get_data_points", "get_sleep", "get_record_details"]),
        ("exercise", ["get_data_points", "get_exercises", "get_exercise_route", "get_record_details"]),
        ("electrocardiogram", ["get_data_points", "get_record_details"]),
        ("moods", []),
    ],
)
def test_tools_for(type_id: str, tools: list[str]) -> None:
    assert catalog.tools_for(BY_ID[type_id]) == tools


def test_a_wrong_tool_is_refused_with_the_right_ones() -> None:
    with pytest.raises(InputError, match="Use get_daily_rollup or get_intraday for it"):
        catalog.require_tool(BY_ID["total-calories"], "get_data_points")


def test_a_type_that_cannot_be_read_is_refused_with_the_reason() -> None:
    with pytest.raises(InputError, match="'moods' cannot be read: Google lets other apps add this data"):
        catalog.require_tool(BY_ID["moods"], "get_data_points")


def test_unknown_types_without_a_similar_name() -> None:
    with pytest.raises(InputError, match=r"called 'zzz'\. `list_data_types`"):
        catalog.find("zzz")


# Filters. The expected texts are the examples of Google's documentation where there is one.

DAY = Span.of_days(date(2023, 11, 24), date(2023, 11, 24))
MOMENTS = Span(datetime(2024, 8, 14, 12, 34, 56), datetime(2024, 8, 14, 13), whole_days=False)


@pytest.mark.parametrize(
    ("type_id", "span", "expected"),
    [
        (
            "steps",
            DAY,
            'steps.interval.civil_start_time >= "2023-11-24" AND '
            'steps.interval.civil_start_time < "2023-11-25"',
        ),
        (
            "exercise",
            DAY,
            'exercise.interval.civil_start_time >= "2023-11-24" AND '
            'exercise.interval.civil_start_time < "2023-11-25"',
        ),
        (
            "sleep",
            DAY,
            'sleep.interval.civil_end_time >= "2023-11-24" AND sleep.interval.civil_end_time < "2023-11-25"',
        ),
        (
            "weight",
            DAY,
            'weight.sample_time.civil_time >= "2023-11-24" AND weight.sample_time.civil_time < "2023-11-25"',
        ),
        (
            "distance",
            MOMENTS,
            'distance.interval.civil_start_time >= "2024-08-14T12:34:56" AND '
            'distance.interval.civil_start_time < "2024-08-14T13:00:00"',
        ),
        (
            "daily-heart-rate-variability",
            MOMENTS,
            'daily_heart_rate_variability.date >= "2024-08-14" AND '
            'daily_heart_rate_variability.date < "2024-08-15"',
        ),
    ],
)
def test_filters(type_id: str, span: Span, expected: str) -> None:
    assert span_filter(BY_ID[type_id], span) == expected


def test_filters_with_a_lower_bound_only() -> None:
    instant = datetime(2024, 8, 14, 12, 34, 56, 999_999, tzinfo=UTC)
    assert from_instant_filter(BY_ID["electrocardiogram"], instant) == (
        'electrocardiogram.interval.start_time >= "2024-08-14T12:34:56Z"'
    )


def test_every_dated_type_has_a_filter() -> None:
    for kind in CATALOG:
        if kind.shape is not Shape.FOOD:
            assert span_filter(kind, DAY).startswith(f"{kind.filter_prefix}.")


# Permissions


def test_short_names_of_permissions() -> None:
    for scope in REQUESTED:
        assert short_name(scope.url) == scope.name
    assert short_name("https://www.googleapis.com/auth/googlehealth.sleep.writeonly") is None
    assert short_name("openid") is None
    assert not NOT_REQUESTED & BY_NAME.keys()


def test_a_grant_says_why_something_is_missing() -> None:
    grant = Grant(frozenset({"sleep"}), frozenset({"ecg"}))
    grant.require(["sleep"])
    with pytest.raises(ScopeError, match="'ecg', which was left out at the last sign-in"):
        grant.require(["sleep", "ecg"])
    with pytest.raises(ScopeError, match="'irn', which was not part of the last sign-in"):
        grant.require(["irn"])
