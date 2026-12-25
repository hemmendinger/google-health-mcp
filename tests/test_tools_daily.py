"""`get_daily_summary`, `get_daily_rollup` and `get_intraday` against the fake Google."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, get_args

import pytest
import requests
from conftest import Ask, Clock, ToolFailed, call_tool, make_token, store_token, write_settings
from fake_google import NO_WINDOW, FakeGoogle, day, error_answer, instant, record

from google_health_mcp.runtime import Runtime
from google_health_mcp.scopes import BY_NAME, Grant
from google_health_mcp.server import Metric
from google_health_mcp.tools.daily import COLUMNS


def constant(value: dict[str, Any]) -> Any:
    return lambda start, end: value


def fill_summary(google: FakeGoogle, date: str = "2026-01-14") -> None:
    google.rollups |= {
        "steps": constant({"countSum": "8042"}),
        "distance": constant({"millimetersSum": "6012345"}),
        "floors": constant({"countSum": "0"}),
        "total-calories": constant({"kcalSum": 2310.55}),
        "active-zone-minutes": constant({"sumInFatBurnHeartZone": "12", "sumInPeakHeartZone": "4"}),
    }
    google.add(
        record("daily-resting-heart-rate", {"date": day(date), "beatsPerMinute": "57"}),
        record(
            "daily-heart-rate-variability",
            {"date": day(date), "averageHeartRateVariabilityMilliseconds": 41.26},
        ),
        record("daily-oxygen-saturation", {"date": day(date), "averagePercentage": 96.4}),
        record("daily-respiratory-rate", {"date": day(date), "breathsPerMinute": 14.2}),
    )


def test_the_columns_of_the_summary_are_those_the_model_can_ask_for() -> None:
    assert list(COLUMNS) == list(get_args(Metric))


def test_summary_merges_all_sources_by_day(ask: Ask, google: FakeGoogle) -> None:
    fill_summary(google)
    answer = ask("get_daily_summary", start_date="2026-01-14", end_date="2026-01-15")
    assert answer.rows == [
        {
            "date": "2026-01-14",
            "steps": 8042,
            "distance_m": 6012.345,
            "floors": 0,
            "total_kcal": 2310.55,
            "active_zone_minutes": 16,
            "resting_hr_bpm": 57,
            "hrv_ms": 41.26,
            "spo2_pct": 96.4,
            "breaths_per_min": 14.2,
        },
        {
            "date": "2026-01-15",
            "steps": 8042,
            "distance_m": 6012.345,
            "floors": 0,
            "total_kcal": 2310.55,
            "active_zone_minutes": 16,
            "resting_hr_bpm": None,
            "hrv_ms": None,
            "spo2_pct": None,
            "breaths_per_min": None,
            "partial": True,
        },
    ]
    assert answer.meta == {
        "today": "2026-01-15",
        "timezone": "Europe/Berlin",
        "timezone_source": "google_health_settings",
        "range": {"from": "2026-01-14", "to": "2026-01-15"},
    }


def test_summary_defaults_to_the_last_seven_days(ask: Ask, google: FakeGoogle) -> None:
    fill_summary(google)
    answer = ask("get_daily_summary")
    assert [row["date"] for row in answer.rows] == [f"2026-01-{number:02}" for number in range(9, 16)]


def test_summary_requests_only_what_was_asked_for(ask: Ask, google: FakeGoogle) -> None:
    fill_summary(google)
    answer = ask("get_daily_summary", start_date="2026-01-14", end_date="2026-01-14", metrics=["steps"])
    assert answer.rows == [{"date": "2026-01-14", "steps": 8042}]
    assert [path for path in google.paths() if "dataTypes" in path] == [
        "/v4/users/me/dataTypes/steps/dataPoints:dailyRollUp"
    ]


def test_summary_without_columns_is_refused(ask: Ask) -> None:
    with pytest.raises(ToolFailed, match="metrics must name at least one of: steps"):
        ask("get_daily_summary", metrics=[])


def test_a_day_without_data_is_null_and_a_window_without_a_sum_is_zero(ask: Ask, google: FakeGoogle) -> None:
    google.rollups["steps"] = lambda start, end: {12: None, 13: {}, 14: NO_WINDOW}[start.day]
    answer = ask("get_daily_summary", start_date="2026-01-12", end_date="2026-01-14", metrics=["steps"])
    assert [row["steps"] for row in answer.rows] == [None, 0, None]


def test_days_that_have_not_begun_are_left_out(ask: Ask, google: FakeGoogle) -> None:
    google.rollups["steps"] = lambda start, end: {"countSum": "5"} if start.day < 15 else None
    answer = ask("get_daily_summary", start_date="2026-01-14", end_date="2026-01-20", metrics=["steps"])
    assert answer.rows == [
        {"date": "2026-01-14", "steps": 5},
        {"date": "2026-01-15", "steps": None, "partial": True},
    ]


def test_one_failing_source_leaves_its_column_null_and_says_why(ask: Ask, google: FakeGoogle) -> None:
    fill_summary(google)
    google.always["dataTypes/floors/"] = error_answer(400, "Floors are odd today.", "SOMETHING_WRONG")
    answer = ask("get_daily_summary", start_date="2026-01-14", end_date="2026-01-14")
    assert answer.rows[0]["floors"] is None
    assert answer.rows[0]["steps"] == 8042
    assert answer.meta["errors"] == {
        "floors": "Google did not accept the request: Floors are odd today. [SOMETHING_WRONG]."
    }


def test_a_missing_permission_blanks_its_columns_without_a_request(
    runtime: Runtime, google: FakeGoogle
) -> None:
    fill_summary(google)
    health = "health_metrics_and_measurements"
    granted = frozenset(BY_NAME) - {health}
    store_token(runtime.folder, make_token(Grant(granted, frozenset({health}))))
    answer = call_tool(runtime, "get_daily_summary", start_date="2026-01-14", end_date="2026-01-14")
    assert set(answer.meta["errors"]) == {"resting_hr_bpm", "hrv_ms", "spo2_pct", "breaths_per_min"}
    assert "--skip-scope health_metrics_and_measurements" in answer.meta["errors"]["hrv_ms"]
    assert not any("daily-" in path for path in google.paths())


def test_when_every_source_fails_the_call_fails(ask: Ask, google: FakeGoogle) -> None:
    google.always["dataTypes/"] = error_answer(403, "Nothing for you.")
    with pytest.raises(ToolFailed, match=r"Google refused the request: Nothing for you\."):
        ask("get_daily_summary")


def test_a_failure_that_hits_every_source_fails_the_call_at_once(ask: Ask, google: FakeGoogle) -> None:
    google.fail("dataTypes/steps/", requests.ConnectionError("no route"))
    with pytest.raises(ToolFailed, match=r"Google could not be reached \(ConnectionError\)"):
        ask("get_daily_summary")


def test_ranges_longer_than_90_days_are_refused(ask: Ask) -> None:
    with pytest.raises(ToolFailed, match="longer than 90 days"):
        ask("get_daily_summary", start_date="2025-10-01", end_date="2026-01-15")


def test_a_full_quarter_fits_into_one_summary(ask: Ask, google: FakeGoogle) -> None:
    fill_summary(google)
    answer = ask("get_daily_summary", start_date="2025-10-18", end_date="2026-01-15")
    assert len(answer.rows) == 90
    assert len(answer.text) <= 30_000
    assert "truncated" not in answer.meta


def test_long_ranges_are_split_where_google_allows_only_14_days(ask: Ask, google: FakeGoogle) -> None:
    google.rollups["heart-rate"] = lambda start, end: {
        "beatsPerMinuteAvg": 60 + start.day,
        "beatsPerMinuteMin": 50,
        "beatsPerMinuteMax": 150,
    }
    answer = ask("get_daily_rollup", data_type="heart-rate", start_date="2025-12-10", end_date="2026-01-14")
    assert len(answer.rows) == 36
    assert answer.rows[0] == {"date": "2025-12-10", "avg_bpm": 70, "min_bpm": 50, "max_bpm": 150}
    assert answer.rows[-1]["date"] == "2026-01-14"
    ranges = [seen.body["range"] for seen in google.seen if seen.path.endswith(":dailyRollUp")]
    assert [each["start"]["date"]["day"] for each in ranges] == [1, 18, 10]


def test_when_time_runs_out_the_newest_complete_part_is_returned(
    ask: Ask, google: FakeGoogle, clock: Clock
) -> None:
    google.rollups["heart-rate"] = constant({"beatsPerMinuteAvg": 60})

    def slow() -> None:
        clock.passed += 20

    google.before_answer = slow
    answer = ask("get_daily_rollup", data_type="heart-rate", start_date="2025-11-01", end_date="2026-01-14")
    assert answer.meta["truncated"] is True
    assert answer.meta["range"] == {"from": "2025-11-01", "to": "2026-01-14"}
    assert answer.meta["covered"] == {"from": answer.rows[0]["date"], "to": "2026-01-14"}
    assert "too slow" in answer.meta["truncated_because"]
    assert all(row["avg_bpm"] == 60 for row in answer.rows)


def test_a_rollup_of_a_type_without_one_names_the_right_tool(ask: Ask) -> None:
    with pytest.raises(ToolFailed, match=r"get_daily_rollup does not serve 'sleep'\. Use get_data_points or"):
        ask("get_daily_rollup", data_type="sleep")


def test_nutrition_rollup_lists_the_nutrients_google_names(ask: Ask, google: FakeGoogle) -> None:
    google.rollups["nutrition-log"] = constant(
        {
            "energy": {"kcalSum": 1900, "userProvidedUnitLast": "KILOCALORIE"},
            "totalFat": {"gramsSum": 70.25},
            "nutrients": [
                {"nutrient": "PROTEIN", "quantity": {"gramsSum": 88.5}},
                {"nutrient": "SODIUM", "quantity": {"gramsSum": 0}},
            ],
        }
    )
    answer = ask(
        "get_daily_rollup", data_type="nutrition-log", start_date="2026-01-14", end_date="2026-01-14"
    )
    assert answer.rows == [
        {
            "date": "2026-01-14",
            "kcal": 1900,
            "fat_kcal": None,
            "fat_g": 70.25,
            "carbs_g": None,
            "nutrients_g": {"PROTEIN": 88.5, "SODIUM": 0},
        }
    ]


def test_beta_types_go_to_the_beta_address_and_carry_a_warning(ask: Ask, google: FakeGoogle) -> None:
    google.rollups["speed"] = constant({"millimetersPerSecondAvg": 1234})
    answer = ask("get_daily_rollup", data_type="speed", start_date="2026-01-14", end_date="2026-01-14")
    assert answer.rows == [{"date": "2026-01-14", "avg_speed_m_per_s": 1.234}]
    assert "beta" in answer.meta["warnings"][0]
    assert "/v4beta/users/me/dataTypes/speed/dataPoints:dailyRollUp" in google.paths()


# get_intraday


def test_intraday_covers_today_until_now(ask: Ask, google: FakeGoogle) -> None:
    morning = instant("2026-01-15T07:00:00+00:00")
    google.rollups["steps"] = lambda start, end: {"countSum": "10"} if start >= morning else NO_WINDOW
    answer = ask("get_intraday", data_type="steps", window_minutes=60)
    # It is 13:30 in Berlin, which is one hour ahead of UTC.
    assert answer.rows[0] == {"start": "2026-01-15T08:00:00+01:00", "steps": 10}
    assert answer.rows[-1] == {"start": "2026-01-15T13:00:00+01:00", "steps": 10, "partial": True}
    assert answer.meta["range"] == {"from": "2026-01-15", "to": "2026-01-15"}
    assert answer.meta["window_minutes"] == 60
    assert answer.meta["windows_without_data"] == 8
    body = google.seen[-1].body
    assert body["range"] == {"startTime": "2026-01-14T23:00:00Z", "endTime": "2026-01-15T12:30:00Z"}
    assert body["windowSize"] == "3600s"


def test_only_a_window_that_is_cut_short_is_partial(ask: Ask, google: FakeGoogle) -> None:
    google.rollups["steps"] = constant({"countSum": "10"})
    day_before = {"data_type": "steps", "window_minutes": 60, "start": "2026-01-14T08:00"}
    cut = ask("get_intraday", **day_before, end="2026-01-14T10:10")
    assert [row.get("partial") for row in cut.rows] == [None, None, True]
    whole = ask("get_intraday", **day_before, end="2026-01-14T10:00")
    assert [row.get("partial") for row in whole.rows] == [None, None]


def test_intraday_uses_longer_windows_when_the_ones_asked_for_do_not_fit(
    ask: Ask, google: FakeGoogle
) -> None:
    google.rollups["steps"] = constant({"countSum": "10"})
    answer = ask("get_intraday", data_type="steps", start="2026-01-12", end="2026-01-14")
    assert answer.meta["window_minutes"] == 15
    assert len(answer.rows) == 3 * 24 * 4
    assert "Windows of 15 minutes were used" in answer.meta["warnings"][0]


def test_twelve_days_of_heart_rate_fit(ask: Ask, google: FakeGoogle) -> None:
    google.rollups["heart-rate"] = constant(
        {"beatsPerMinuteAvg": 71.234567, "beatsPerMinuteMin": 48.5, "beatsPerMinuteMax": 171.5}
    )
    answer = ask("get_intraday", data_type="heart-rate", start="2026-01-03", end="2026-01-14")
    assert len(answer.rows) == 12 * 24
    assert "truncated" not in answer.meta
    assert len(answer.text) <= 30_000


def test_intraday_drops_the_oldest_rows_when_even_the_longest_windows_are_too_much(
    ask: Ask, google: FakeGoogle
) -> None:
    zones = ("LIGHT", "MODERATE", "VIGOROUS", "PEAK")
    google.rollups["time-in-heart-rate-zone"] = constant(
        {"timeInHeartRateZones": [{"heartRateZone": zone, "duration": "754.321s"} for zone in zones]}
    )
    answer = ask("get_intraday", data_type="time-in-heart-rate-zone", start="2026-01-03", end="2026-01-14")
    assert answer.meta["window_minutes"] == 60
    assert answer.meta["truncated"] is True
    assert answer.meta["covered"] == {"from": answer.rows[0]["start"], "to": "2026-01-14"}
    assert answer.rows[-1]["start"] == "2026-01-14T23:00:00+01:00"
    assert answer.rows[-1]["zone_min"] == dict.fromkeys(zones, 12.57)
    assert 25_000 < len(answer.text) <= 30_000


def test_intraday_takes_moments_and_another_zone(ask: Ask, google: FakeGoogle) -> None:
    google.rollups["heart-rate"] = constant({"beatsPerMinuteAvg": 60})
    answer = ask(
        "get_intraday",
        data_type="heart-rate",
        start="2026-01-10T09:00",
        end="2026-01-10T10:00",
        window_minutes=30,
        timezone="Asia/Tokyo",
    )
    assert [row["start"] for row in answer.rows] == ["2026-01-10T09:00:00+09:00", "2026-01-10T09:30:00+09:00"]
    assert answer.meta["timezone"] == "Asia/Tokyo"
    assert answer.meta["timezone_source"] == "argument"
    assert answer.meta["range"] == {"from": "2026-01-10T09:00:00", "until": "2026-01-10T10:00:00"}
    assert "/v4/users/me/settings" not in google.paths()


def test_intraday_day_with_a_clock_change_has_25_hours(ask: Ask, google: FakeGoogle, clock: Clock) -> None:
    clock.start = datetime.fromisoformat("2026-10-28T12:00:00+00:00")
    google.rollups["steps"] = constant({"countSum": "1"})
    answer = ask("get_intraday", data_type="steps", start="2026-10-25", end="2026-10-25", window_minutes=60)
    starts = [row["start"] for row in answer.rows]
    assert len(starts) == 25
    assert starts[2:4] == ["2026-10-25T02:00:00+02:00", "2026-10-25T02:00:00+01:00"]


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"start": "2026-01-01", "end": "2026-01-14"}, "longer than 12 days"),
        ({"start": "2026-01-20", "end": "2026-01-20"}, "has not begun yet.*in the zone Europe/Berlin"),
        ({"start": "2026-03-29T02:30", "end": "2026-03-29T04:00"}, "does not exist"),
        ({"start": "2025-10-26T02:30", "end": "2025-10-26T04:00"}, "occurs twice"),
        ({"timezone": "CET+1"}, "timezone must be an IANA name"),
        ({"end": "2026-01-10"}, "end was given without start"),
        ({"window_minutes": 7}, "window_minutes"),
    ],
)
def test_intraday_refuses(ask: Ask, arguments: dict[str, Any], message: str) -> None:
    with pytest.raises(ToolFailed, match=message):
        ask("get_intraday", data_type="steps", **arguments)


# The owner's zone


def test_dates_can_be_read_without_knowing_the_zone(ask: Ask, google: FakeGoogle) -> None:
    google.rollups["steps"] = constant({"countSum": "5"})
    google.always["/settings"] = error_answer(500, "Settings are broken.")
    answer = ask("get_daily_summary", start_date="2026-01-14", end_date="2026-01-15", metrics=["steps"])
    assert [row["steps"] for row in answer.rows] == [5, 5]
    assert answer.meta["today"] is None
    assert answer.meta["timezone_source"] == "unresolved"
    assert "Settings are broken" in answer.meta["timezone_problem"]


def test_without_dates_an_unknown_zone_is_an_error_that_says_what_to_do(ask: Ask, google: FakeGoogle) -> None:
    google.settings = {}
    with pytest.raises(
        ToolFailed, match=r"no usable time zone\. You can also set it by hand in config\.toml"
    ):
        ask("get_daily_summary")


def test_the_zone_in_the_settings_file_wins(runtime: Runtime, google: FakeGoogle) -> None:
    write_settings(runtime.folder, 'timezone = "Pacific/Auckland"')
    google.rollups["steps"] = constant({"countSum": "5"})
    answer = call_tool(runtime, "get_daily_summary", metrics=["steps"])
    assert answer.meta["today"] == "2026-01-16"
    assert answer.meta["timezone_source"] == "config"
    assert "/v4/users/me/settings" not in google.paths()


def test_the_zone_is_asked_for_once_an_hour(ask: Ask, google: FakeGoogle, clock: Clock) -> None:
    google.rollups["steps"] = constant({"countSum": "5"})
    for passed, expected in ((0, 1), (3_000, 1), (3_700, 2)):
        clock.passed = passed
        ask("get_daily_summary", metrics=["steps"])
        assert google.paths().count("/v4/users/me/settings") == expected
    google.always["/settings"] = error_answer(500, "Settings are broken.")
    clock.passed += timedelta(hours=2).total_seconds()
    answer = ask("get_daily_summary", metrics=["steps"])
    assert answer.meta["timezone_source"] == "google_health_settings (stale)"


def test_a_raised_limit_is_used(runtime: Runtime, google: FakeGoogle) -> None:
    write_settings(runtime.folder, "max_rows = 1000\nmax_chars = 100000")
    google.rollups["steps"] = constant({"countSum": "10"})
    answer = call_tool(runtime, "get_intraday", data_type="steps", start="2026-01-12", end="2026-01-14")
    assert answer.meta["window_minutes"] == 5
    assert len(answer.rows) == 3 * 288
    assert json.loads(answer.text)["data"] == answer.rows
