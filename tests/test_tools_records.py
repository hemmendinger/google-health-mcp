"""`get_data_points`, `get_sleep`, `get_exercises`, `get_record_details` and `get_exercise_route`."""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any

import pytest
from conftest import Ask, Clock, ToolFailed, call_tool, make_token, store_token, write_settings
from fake_google import FakeGoogle, day, error_answer, exercise, interval, record, sample_time, sleep

from google_health_mcp.runtime import Runtime
from google_health_mcp.scopes import BY_NAME, Grant


def night(wake_day: date, number: int = 0) -> dict[str, Any]:
    before = wake_day - timedelta(days=1)
    return sleep(f"{before}T23:10:00+01:00", f"{wake_day}T07:10:00+01:00", f"night-{wake_day}-{number}")


def weight(time: str, grams: int, record_id: str, **more: Any) -> dict[str, Any]:
    return record("weight", {"sampleTime": sample_time(time), "weightGrams": grams, **more}, record_id)


# get_sleep


def test_a_night_belongs_to_the_day_it_ends(ask: Ask, google: FakeGoogle) -> None:
    google.add(night(date(2026, 1, 12)), night(date(2026, 1, 13)), night(date(2026, 1, 14)))
    answer = ask("get_sleep", start_date="2026-01-13", end_date="2026-01-13")
    assert answer.rows == [
        {
            "id": "night-2026-01-13-0",
            "start": "2026-01-12T23:10:00+01:00",
            "end": "2026-01-13T07:10:00+01:00",
            "wake_date": "2026-01-13",
            "minutes_asleep": 440,
            "minutes_awake": 40,
            "minutes_in_sleep_period": 480,
            "efficiency_pct": 92,
            "stage_min": {"LIGHT": 320, "DEEP": 60, "REM": 60, "AWAKE": 40},
            "main_sleep": True,
            "processed": True,
            "stages_status": "SUCCEEDED",
        }
    ]
    assert answer.meta["range"] == {"from": "2026-01-13", "to": "2026-01-13"}
    assert google.seen[-1].params["filter"] == (
        'sleep.interval.civil_end_time >= "2026-01-13" AND sleep.interval.civil_end_time < "2026-01-14"'
    )


def test_sleep_follows_googles_pages_and_sorts_from_old_to_new(ask: Ask, google: FakeGoogle) -> None:
    google.add(*(night(date(2025, 11, 20) + timedelta(days=number)) for number in range(56)))
    answer = ask("get_sleep", start_date="2025-11-01", end_date="2026-01-14")
    dates = [row["wake_date"] for row in answer.rows]
    assert len(dates) == 56
    assert dates == sorted(dates)
    assert sum(path.endswith("/sleep/dataPoints:reconcile") for path in google.paths()) == 3
    assert "truncated" not in answer.meta


def test_sleep_keeps_the_newest_whole_days_when_there_is_too_much(ask: Ask, google: FakeGoogle) -> None:
    first = date(2025, 5, 1)
    google.add(*(night(first + timedelta(days=number // 2), number % 2) for number in range(400)))
    answer = ask("get_sleep", start_date="2025-05-01", end_date="2026-01-14")
    assert answer.meta["truncated"] is True
    assert answer.meta["covered"] == {"from": answer.rows[0]["wake_date"], "to": "2026-01-14"}
    assert len(answer.text) <= 30_000
    per_day: dict[str, int] = {}
    for row in answer.rows:
        per_day[row["wake_date"]] = per_day.get(row["wake_date"], 0) + 1
    assert set(per_day.values()) == {2}, "no day may be split"
    assert answer.rows[-1]["wake_date"] == str(first + timedelta(days=199))
    # It stopped asking when the result was full.
    assert sum(path.endswith(":reconcile") for path in google.paths()) < 400 // 25


def test_an_unexpected_order_does_not_lose_the_newest_nights(ask: Ask, google: FakeGoogle) -> None:
    google.newest_first = False
    first = date(2025, 5, 1)
    google.add(*(night(first + timedelta(days=number)) for number in range(200)))
    answer = ask("get_sleep", start_date="2025-05-01", end_date="2026-01-14")
    assert answer.rows[-1]["wake_date"] == str(first + timedelta(days=199))
    assert answer.meta["truncated"] is True


def test_when_time_runs_out_only_complete_days_are_returned(
    ask: Ask, google: FakeGoogle, clock: Clock
) -> None:
    first = date(2025, 11, 1)
    google.add(*(night(first + timedelta(days=number // 2), number % 2) for number in range(140)))

    def slow() -> None:
        clock.passed += 14

    google.before_answer = slow
    answer = ask("get_sleep", start_date="2025-11-01", end_date="2026-01-14")
    # The settings and three pages of 25 fit into 45 seconds. The 75th record is the first half of a day.
    assert len(answer.rows) == 74
    assert answer.meta["truncated"] is True
    assert "too slow" in answer.meta["truncated_because"]


def test_details_add_the_stages_without_googles_bookkeeping(ask: Ask, google: FakeGoogle) -> None:
    google.add(night(date(2026, 1, 13)))
    row = ask("get_sleep", start_date="2026-01-13", end_date="2026-01-13", include_details=True).rows[0]
    assert row["stages"] == [{"start": "2026-01-12T23:10:00+01:00", "min": 480, "stage": "LIGHT"}]
    assert row["stage_counts"][0] == {"stage": "LIGHT", "times": 20}
    assert "minutes_to_fall_asleep" not in row, "Google writes 0 when it was not measured"


def test_a_day_that_does_not_fit_at_all_is_an_error(ask: Ask, google: FakeGoogle) -> None:
    long = sleep("2026-01-12T23:10:00+01:00", "2026-01-13T07:10:00+01:00")
    long["sleep"]["stages"] *= 600
    google.add(long)
    with pytest.raises(ToolFailed, match="The result for 2026-01-13 alone is larger than 300 rows"):
        ask("get_sleep", start_date="2026-01-13", end_date="2026-01-13", include_details=True)


# get_exercises


def test_workouts_come_with_their_totals(ask: Ask, google: FakeGoogle) -> None:
    google.add(exercise("2026-01-14T18:00:00+01:00", "2026-01-14T18:31:30+01:00", notes="Felt good"))
    answer = ask("get_exercises", start_date="2026-01-14", end_date="2026-01-14")
    assert answer.rows == [
        {
            "id": "e1",
            "start": "2026-01-14T18:00:00+01:00",
            "end": "2026-01-14T18:31:30+01:00",
            "exercise_type": "RUNNING",
            "name": "Evening run",
            "active_min": 31.5,
            "distance_m": 5200,
            "kcal": 410.4,
            "avg_bpm": 148,
            "steps": 5400,
            "active_zone_minutes": 28,
            "elevation_gain_m": 31.5,
            "has_gps": True,
            "has_notes": True,
        }
    ]
    assert answer.meta["untrusted_text_keys"] == ["name"]


def test_workout_details_have_notes_and_pace(ask: Ask, google: FakeGoogle) -> None:
    google.add(exercise("2026-01-14T18:00:00+01:00", "2026-01-14T18:31:30+01:00", notes="Felt\u202e good"))
    answer = ask("get_exercises", start_date="2026-01-14", end_date="2026-01-14", include_details=True)
    assert answer.rows[0]["notes"] == "Felt good"
    assert answer.rows[0]["avg_pace_s_per_km"] == 350
    assert answer.meta["untrusted_text_keys"] == ["name", "notes"]


# get_data_points


def weights(count: int) -> list[dict[str, Any]]:
    """One a day, the newest on 15 January."""
    first = date(2026, 1, 16) - timedelta(days=count)
    return [
        weight(f"{first + timedelta(days=number)}T07:00:00+01:00", 70_000 + number, f"w{number}")
        for number in range(count)
    ]


def every_page(ask: Ask, **arguments: Any) -> list[list[dict[str, Any]]]:
    """The rows of each page, following the tokens to the end."""
    pages, token = [], None
    while True:
        answer = ask("get_data_points", **arguments, page_token=token)
        pages.append(answer.rows)
        token = answer.meta["next_page_token"]
        if token is None:
            return pages


def page_of_google(google: FakeGoogle, *records: dict[str, Any]) -> tuple[int, dict[str, str], str]:
    """An answer with these records and a token for the first page of the last request."""
    others = {name: value for name, value in google.seen[-1].params.items() if name != "pageSize"}
    page = {"dataPoints": list(records), "nextPageToken": json.dumps([0, others])}
    return 200, {"Content-Type": "application/json"}, json.dumps(page)


def test_records_are_paged_from_new_to_old(ask: Ask, google: FakeGoogle) -> None:
    google.add(
        *(
            weight(f"2026-01-{number:02}T07:00:00+01:00", 70_000 + number, f"w{number}")
            for number in range(9, 16)
        )
    )
    first = ask("get_data_points", data_type="weight", page_size=3)
    assert [row["id"] for row in first.rows] == ["w13", "w14", "w15"]
    assert first.rows[0] == {"id": "w13", "time": "2026-01-13T07:00:00+01:00", "weight_kg": 70.013}
    assert first.meta["records"] == "duplicates removed"
    token = first.meta["next_page_token"]
    second = ask("get_data_points", data_type="weight", page_size=3, page_token=token)
    assert [row["id"] for row in second.rows] == ["w10", "w11", "w12"]
    last = ask("get_data_points", data_type="weight", page_size=3, page_token=second.meta["next_page_token"])
    assert [row["id"] for row in last.rows] == ["w9"]
    assert last.meta["next_page_token"] is None


def test_pages_are_complete_across_the_pages_of_google(ask: Ask, google: FakeGoogle) -> None:
    google.largest_page = 4
    google.add(*weights(11))
    pages = every_page(ask, data_type="weight", start="2026-01-01", page_size=3)
    assert [[row["id"] for row in rows] for rows in pages] == [
        ["w8", "w9", "w10"],
        ["w5", "w6", "w7"],
        ["w2", "w3", "w4"],
        ["w0", "w1"],
    ]


def test_an_empty_page_of_google_is_not_the_end(ask: Ask, google: FakeGoogle) -> None:
    google.add(*weights(3))
    ask("get_data_points", data_type="weight")
    google.fail("weight", *[page_of_google(google)] * 20)
    assert len(ask("get_data_points", data_type="weight").rows) == 3


def step_minutes(day: str) -> list[dict[str, Any]]:
    """Four single minutes with steps, spread over the day."""
    return [
        record(
            "steps",
            {
                "interval": interval(f"{day}T{hour:02}:00:00+01:00", f"{day}T{hour:02}:01:00+01:00"),
                "count": "9",
            },
        )
        for hour in (0, 8, 16, 23)
    ]


def test_uploaded_records_without_ids_are_read_by_the_day(ask: Ask, google: FakeGoogle) -> None:
    google.add(*step_minutes("2026-01-13"), *step_minutes("2026-01-14"))
    for start, end in (("2026-01-13", "2026-01-14"), ("2026-01-13T12:00", "2026-01-14T12:01"), (None, None)):
        with pytest.raises(ToolFailed, match="'steps' can only be read for one day at a time"):
            ask("get_data_points", data_type="steps", raw=True, start=start, end=end)
    answer = ask("get_data_points", data_type="steps", raw=True, start="2026-01-14", end="2026-01-14")
    assert len(answer.rows) == 4
    assert len(ask("get_data_points", data_type="steps").rows) == 8, "duplicates removed: no such limit"


def test_uploaded_records_with_ids_are_read_over_any_range(ask: Ask, google: FakeGoogle) -> None:
    google.largest_page = 4
    google.add(*weights(40))
    pages = every_page(ask, data_type="weight", raw=True, start="2025-11-01", page_size=15)
    assert [len(rows) for rows in pages] == [15, 15, 10]


def swim_length(number: int) -> dict[str, Any]:
    start, end = f"2026-01-14T18:{number:02}:00+01:00", f"2026-01-14T18:{number:02}:40+01:00"
    return record("swim-lengths-data", {"interval": interval(start, end), "strokeCount": str(number)})


def test_records_that_google_returns_oldest_first(ask: Ask, google: FakeGoogle) -> None:
    google.add(*(swim_length(number) for number in range(5)))
    pages = every_page(ask, data_type="swim-lengths-data", page_size=2)
    assert [[row["start"][14:16] for row in rows] for rows in pages] == [["03", "04"], ["01", "02"], ["00"]]
    google.fail("swim-lengths-data", page_of_google(google, *(swim_length(number) for number in range(3))))
    with pytest.raises(ToolFailed, match="too many records of 'swim-lengths-data' to begin with the newest"):
        ask("get_data_points", data_type="swim-lengths-data", page_size=2)


def test_an_empty_last_page_does_not_matter(ask: Ask, google: FakeGoogle) -> None:
    ask("get_data_points", data_type="swim-lengths-data")
    google.fail("swim-lengths-data", page_of_google(google, swim_length(1), swim_length(2)))
    assert len(ask("get_data_points", data_type="swim-lengths-data").rows) == 2


def test_records_that_arrive_between_two_pages_change_nothing(ask: Ask, google: FakeGoogle) -> None:
    google.add(*weights(6))
    first = ask("get_data_points", data_type="weight", page_size=3)
    google.add(weight("2026-01-15T12:00:00+01:00", 70_500, "new"))
    token = first.meta["next_page_token"]
    second = ask("get_data_points", data_type="weight", page_size=3, page_token=token)
    assert [row["id"] for row in second.rows] == ["w0", "w1", "w2"]


def test_records_of_the_same_time_are_each_returned_once(ask: Ask, google: FakeGoogle) -> None:
    google.add(*(weight("2026-01-14T07:00:00+01:00", 70_000 + number, f"w{number}") for number in range(5)))
    pages = every_page(ask, data_type="weight", page_size=2)
    assert [len(rows) for rows in pages] == [2, 2, 1]
    assert {row["id"] for rows in pages for row in rows} == {"w0", "w1", "w2", "w3", "w4"}


@pytest.mark.parametrize("change", [{"start": "2026-01-02"}, {"data_type": "body-fat"}, {"raw": True}])
def test_a_page_token_belongs_to_its_arguments(ask: Ask, google: FakeGoogle, change: dict[str, Any]) -> None:
    google.add(*weights(6))
    arguments = {"data_type": "weight", "start": "2026-01-01", "page_size": 3}
    token = ask("get_data_points", **arguments).meta["next_page_token"]
    with pytest.raises(ToolFailed, match="page_token does not belong to this call"):
        ask("get_data_points", **arguments | change, page_token=token)
    other_size = ask("get_data_points", **arguments | {"page_size": 2}, page_token=token)
    assert [row["id"] for row in other_size.rows] == ["w1", "w2"]


@pytest.mark.parametrize(
    "page_token", ["", "next", "1.2.3", "a.b.c.d", f"0.0.{10**30}.", f"0.0.{'9' * 5_000}."]
)
def test_a_made_up_page_token_is_refused(ask: Ask, page_token: str) -> None:
    with pytest.raises(ToolFailed, match="page_token does not belong to this call"):
        ask("get_data_points", data_type="weight", page_token=page_token)


def test_a_page_token_that_google_no_longer_takes(ask: Ask, google: FakeGoogle) -> None:
    google.largest_page = 4
    google.add(*weights(12))
    arguments: dict[str, Any] = {"data_type": "weight", "start": "2026-01-01", "page_size": 4}
    second = ask("get_data_points", **arguments).meta["next_page_token"]
    third = ask("get_data_points", **arguments, page_token=second).meta["next_page_token"]
    google.fail("weight", error_answer(400, "Too old.", "INVALID_PAGE_TOKEN"))
    with pytest.raises(ToolFailed, match="page_token does not belong to this call"):
        ask("get_data_points", **arguments, page_token=third)


def test_raw_records_carry_their_source_but_no_client_ids(ask: Ask, google: FakeGoogle) -> None:
    google.add(weight("2026-01-14T07:00:00+01:00", 70_000, "w1"))
    answer = ask("get_data_points", data_type="weight", raw=True)
    assert answer.rows[0]["source"] == {
        "app": "com.example.health",
        "device": "Test Watch",
        "manufacturer": "Example",
        "form_factor": "WATCH",
        "platform": "FITBIT",
        "recording_method": "AUTOMATICALLY_RECORDED",
    }
    assert answer.meta["records"] == "as uploaded, can overlap"
    assert answer.meta["untrusted_text_keys"] == ["app", "device", "manufacturer"]
    assert "client-id" not in answer.text
    assert google.paths()[-1] == "/v4/users/me/dataTypes/weight/dataPoints"


def test_a_type_without_uploaded_records_says_so(ask: Ask) -> None:
    with pytest.raises(ToolFailed, match="does not offer the uploaded records of 'floors'"):
        ask("get_data_points", data_type="floors", raw=True)


def test_daily_types_use_whole_days_even_for_moments(ask: Ask, google: FakeGoogle) -> None:
    google.add(record("daily-resting-heart-rate", {"date": day("2026-01-13"), "beatsPerMinute": "57"}))
    answer = ask(
        "get_data_points",
        data_type="daily-resting-heart-rate",
        start="2026-01-12T18:00",
        end="2026-01-13T06:00",
    )
    assert answer.rows == [{"date": "2026-01-13", "resting_hr_bpm": 57}]
    assert answer.meta["range"] == {"from": "2026-01-12", "to": "2026-01-13"}


def test_types_without_dates_take_no_range(ask: Ask, google: FakeGoogle) -> None:
    google.add(record("food-measurement-unit", {"displayName": "cup", "pluralDisplayName": "cups"}, "u1"))
    answer = ask("get_data_points", data_type="food-measurement-unit")
    assert answer.rows == [{"id": "u1", "name": "cup", "plural_name": "cups"}]
    assert answer.meta["range"] is None
    assert "filter" not in google.seen[-1].params
    with pytest.raises(ToolFailed, match="'food-measurement-unit' has no dates"):
        ask("get_data_points", data_type="food-measurement-unit", start="2026-01-01")


def test_lists_without_dates_keep_the_order_of_google(ask: Ask, google: FakeGoogle) -> None:
    google.add(*(record("food", {"displayName": f"Food {number:02}"}, f"{number}") for number in range(30)))
    pages = every_page(ask, data_type="food", page_size=20)
    assert [len(rows) for rows in pages] == [20, 10]
    assert [row["name"] for rows in pages for row in rows] == [f"Food {number:02}" for number in range(30)]


def test_a_page_can_be_larger_than_the_pages_of_google(ask: Ask, google: FakeGoogle) -> None:
    google.add(*(night(date(2025, 12, 1) + timedelta(days=number)) for number in range(40)))
    answer = ask("get_data_points", data_type="sleep", start="2025-12-01", end="2026-01-14")
    assert len(answer.rows) == 40
    assert answer.meta["next_page_token"] is None


def test_a_page_has_no_more_than_fits_and_nothing_is_lost(ask: Ask, google: FakeGoogle) -> None:
    nutrients = [{"nutrient": f"NUTRIENT_{number}", "quantity": {"grams": 1.5}} for number in range(39)]
    google.add(
        *(
            record(
                "nutrition-log",
                {
                    "interval": interval(
                        f"2026-01-14T{hour:02}:{minute:02}:00+01:00", "2026-01-14T23:59:00+01:00"
                    ),
                    "foodDisplayName": "Something to eat",
                    "energy": {"kcal": 100},
                    "nutrients": nutrients,
                },
                f"n{hour}-{minute:02}",
            )
            for hour in range(4)
            for minute in range(20)
        )
    )
    first = ask("get_data_points", data_type="nutrition-log")
    assert 25_000 < len(first.text) <= 30_000
    assert first.rows[-1]["id"] == "n3-19"
    pages = every_page(ask, data_type="nutrition-log")
    assert len(pages) > 2
    ids = [row["id"] for rows in reversed(pages) for row in rows]
    assert ids == [f"n{hour}-{minute:02}" for hour in range(4) for minute in range(20)]


def test_a_record_that_never_fits_is_an_error(ask: Ask, google: FakeGoogle) -> None:
    nutrients = [{"nutrient": f"NUTRIENT_{number}", "quantity": {"grams": 1.5}} for number in range(3_900)]
    span = interval("2026-01-14T08:00:00+01:00", "2026-01-14T08:10:00+01:00")
    google.add(record("nutrition-log", {"interval": span, "nutrients": nutrients}))
    with pytest.raises(ToolFailed, match="record alone is longer than the 30,000 characters"):
        ask("get_data_points", data_type="nutrition-log")


def test_an_empty_answer_for_a_doubtful_type_is_explained(ask: Ask) -> None:
    answer = ask("get_data_points", data_type="basal-energy-burned")
    assert answer.rows == []
    assert "does not show that there is no data" in answer.meta["warnings"][0]
    assert "warnings" not in ask("get_data_points", data_type="weight").meta


def test_a_type_that_cannot_be_read_says_why(ask: Ask, google: FakeGoogle) -> None:
    with pytest.raises(ToolFailed, match="'symptoms' cannot be read: Google lets other apps add this data"):
        ask("get_data_points", data_type="symptoms")
    assert google.seen == []


def test_unknown_types_get_suggestions(ask: Ask) -> None:
    with pytest.raises(ToolFailed, match=r"no data type called 'heartrate'\. Similar names: heart-rate"):
        ask("get_data_points", data_type="heartrate")


# Electrocardiograms, which Google can filter by a lower bound only


def ecg(start: str, record_id: str, samples: int = 5) -> dict[str, Any]:
    return record(
        "electrocardiogram",
        {
            "interval": interval(start, start),
            "resultClassification": "NORMAL_SINUS_RHYTHM",
            "beatsPerMinuteAvg": "62",
            "samplingFrequencyHertz": 250,
            "millivoltsScalingFactor": 10_922,
            "leadNumber": 1,
            "waveformSamples": [number % 700 - 300 for number in range(samples)],
            "medicalDeviceInfo": {"deviceModel": "Test Watch", "algorithmVersion": "2.0"},
        },
        record_id,
    )


def test_ecg_readings_after_the_end_are_dropped_here(ask: Ask, google: FakeGoogle) -> None:
    google.add(*(ecg(f"2026-01-{number:02}T09:00:00+01:00", f"ecg{number}") for number in range(1, 16)))
    answer = ask("get_data_points", data_type="electrocardiogram", start="2026-01-03", end="2026-01-04")
    assert answer.rows == [
        {
            "id": f"ecg{number}",
            "start": f"2026-01-0{number}T09:00:00+01:00",
            "classification": "NORMAL_SINUS_RHYTHM",
            "avg_bpm": 62,
            "sampling_hz": 250,
            "waveform_sample_count": 5,
        }
        for number in (3, 4)
    ]
    assert (
        google.seen[-1].params["filter"] == 'electrocardiogram.interval.start_time >= "2026-01-02T23:00:00Z"'
    )
    assert answer.meta["next_page_token"] is None


def test_an_ecg_waveform_comes_in_slices(ask: Ask, google: FakeGoogle) -> None:
    google.add(
        ecg("2026-01-14T09:00:00+01:00", "ecg1", samples=7_500), ecg("2026-01-14T10:00:00+01:00", "ecg2")
    )
    row = ask("get_data_points", data_type="electrocardiogram").rows[0]
    waveform: list[int] = []
    offset: int | None = 0
    while offset is not None:
        answer = ask(
            "get_record_details",
            data_type="electrocardiogram",
            record_id=row["id"],
            record_start=row["start"],
            offset=offset,
        )
        assert len(answer.text) <= 30_000
        waveform += answer.rows[0]["waveform"]
        offset = answer.meta["sliced"]["next_offset"]
    assert waveform == [number % 700 - 300 for number in range(7_500)]
    assert answer.meta["sliced"]["total"] == 7_500
    assert answer.rows[0]["device"] == {"model": "Test Watch", "algorithm_version": "2.0"}
    assert answer.rows[0]["waveform_units_per_mv"] == 10_922


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"record_id": "ecg1"}, "record_start is needed"),
        ({"record_id": "ecg1", "record_start": "2026-01-14"}, "exactly as it was returned"),
        ({"record_id": "ecg1", "record_start": "0001-01-01T00:00:00+01:00"}, "in the years 1900 to 2100"),
        ({"record_id": "nope", "record_start": "2026-01-14T09:00:00+01:00"}, "Record not found"),
        (
            {"record_id": "ecg1", "record_start": "2026-01-14T09:00:00+01:00", "offset": 5},
            "offset must be below 5",
        ),
    ],
)
def test_ecg_details_refuse(ask: Ask, google: FakeGoogle, arguments: dict[str, Any], message: str) -> None:
    google.add(ecg("2026-01-14T09:00:00+01:00", "ecg1"))
    with pytest.raises(ToolFailed, match=message):
        ask("get_record_details", data_type="electrocardiogram", **arguments)


def test_irregular_rhythm_heartbeats_are_listed_together(ask: Ask, google: FakeGoogle) -> None:
    def window(start: str, end: str, *beats: str) -> dict[str, Any]:
        heart_beats = [
            {"physicalTime": beat, "utcOffset": "3600s", "beatsPerMinute": "88"} for beat in reversed(beats)
        ]
        return {**interval(start, end), "positive": True, "heartBeats": heart_beats}

    google.add(
        record(
            "irregular-rhythm-notification",
            {
                "interval": interval("2026-01-14T01:00:00+01:00", "2026-01-14T03:00:00+01:00"),
                "alertWindows": [
                    window(
                        "2026-01-14T01:00:00+01:00",
                        "2026-01-14T01:05:00+01:00",
                        "2026-01-14T00:00:01.100Z",
                        "2026-01-14T00:00:01.900Z",
                        "2026-01-14T00:04:00Z",
                    ),
                    window(
                        "2026-01-14T01:03:00+01:00",
                        "2026-01-14T01:08:00+01:00",
                        "2026-01-14T00:04:00Z",
                        "2026-01-14T00:07:00Z",
                    ),
                ],
            },
            "irn1",
        )
    )
    row = ask("get_data_points", data_type="irregular-rhythm-notification").rows[0]
    assert [each["heart_beat_count"] for each in row["alert_windows"]] == [3, 2]
    full = ask(
        "get_record_details",
        data_type="irregular-rhythm-notification",
        record_id=row["id"],
        record_start=row["start"],
    ).rows[0]
    # The windows overlap. The heartbeat that is in both is listed once.
    assert [(beat["windows"], beat["time"]) for beat in full["heart_beats"]] == [
        ([1], "2026-01-14T01:00:01+01:00"),
        ([1], "2026-01-14T01:00:01+01:00"),
        ([1, 2], "2026-01-14T01:04:00+01:00"),
        ([2], "2026-01-14T01:07:00+01:00"),
    ]


# get_record_details for types that Google can look up


def test_details_show_notes_and_source(ask: Ask, google: FakeGoogle) -> None:
    google.add(weight("2026-01-14T07:00:00+01:00", 70_000, "w1", notes="After\u0007 breakfast"))
    assert ask("get_data_points", data_type="weight").rows[0]["has_notes"] is True
    answer = ask("get_record_details", data_type="weight", record_id="w1")
    assert answer.rows[0]["notes"] == "After breakfast"
    assert answer.rows[0]["source"]["device"] == "Test Watch"
    assert "sliced" not in answer.meta


def test_a_long_record_of_any_type_comes_in_slices(ask: Ask, google: FakeGoogle) -> None:
    long = sleep("2026-01-12T23:10:00+01:00", "2026-01-13T07:10:00+01:00", "long")
    long["sleep"]["stages"] *= 900
    google.add(long)
    seen, offset = 0, 0
    while offset is not None:
        answer = ask("get_record_details", data_type="sleep", record_id="long", offset=offset)
        assert answer.meta["sliced"]["key"] == "stages"
        seen += len(answer.rows[0]["stages"])
        offset = answer.meta["sliced"]["next_offset"]
    assert seen == 900


@pytest.mark.parametrize("record_id", ["..", "a/b", "a b", "", "x" * 201, "a?b=1", "a%2Fb"])
def test_an_id_cannot_change_the_address(ask: Ask, google: FakeGoogle, record_id: str) -> None:
    with pytest.raises(ToolFailed, match="exactly as a tool returned it"):
        ask("get_record_details", data_type="weight", record_id=record_id)
    assert google.seen == []


@pytest.mark.parametrize(("data_type", "record_id"), [("weight", "gone"), ("sleep", "0"), ("sleep", "gone")])
def test_a_missing_record_is_named_as_such(ask: Ask, data_type: str, record_id: str) -> None:
    with pytest.raises(ToolFailed, match="Record not found: Google has no record with this id"):
        ask("get_record_details", data_type=data_type, record_id=record_id)


def test_types_without_details_name_the_right_tool(ask: Ask) -> None:
    with pytest.raises(ToolFailed, match="get_record_details does not serve 'steps'"):
        ask("get_record_details", data_type="steps", record_id="x")


def test_a_field_behind_a_second_permission_is_null_and_explained(
    runtime: Runtime, google: FakeGoogle
) -> None:
    value = {
        "interval": interval("2026-01-14T07:00:00+01:00", "2026-01-14T07:10:00+01:00"),
        "heartRateSummary": {"averageBeatsPerMinute": "60"},
        "pauseIntervals": [{"startTime": "2026-01-14T06:02:00Z", "endTime": "2026-01-14T06:03:00Z"}],
    }
    google.add(record("mindfulness-session", value, "m1"))
    everything = call_tool(runtime, "get_data_points", data_type="mindfulness-session")
    assert everything.rows[0]["heart_rate"] == {"avg_bpm": 60}
    assert everything.rows[0]["pause_count"] == 1
    granted = frozenset(BY_NAME) - {"health_metrics_and_measurements"}
    store_token(runtime.folder, make_token(Grant(granted)))
    answer = call_tool(runtime, "get_data_points", data_type="mindfulness-session")
    assert answer.rows[0]["heart_rate"] is None
    assert "health_metrics_and_measurements" in answer.meta["withheld"]["heart_rate"]


# get_exercise_route

TCX = """<?xml version="1.0" encoding="UTF-8"?>
<TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2">
 <Activities><Activity Sport="Running"><Id>2026-01-14T17:00:00Z</Id>
  <Lap StartTime="2026-01-14T17:00:00Z"><DistanceMeters>1500.5</DistanceMeters><Track>{points}</Track></Lap>
 </Activity></Activities>
</TrainingCenterDatabase>"""


def track(count: int) -> bytes:
    points = "".join(
        f"<Trackpoint><Time>2026-01-14T17:{number // 60:02}:{number % 60:02}.000Z</Time>"
        f"<Position><LatitudeDegrees>{10 + number / 100_000}</LatitudeDegrees>"
        f"<LongitudeDegrees>{20 - number / 100_000}</LongitudeDegrees></Position>"
        f"<AltitudeMeters>{30 + number / 10}</AltitudeMeters>"
        f"<HeartRateBpm><Value>{100 + number % 60}</Value></HeartRateBpm></Trackpoint>"
        for number in range(count)
    )
    return TCX.format(points=points).encode()


def test_a_route_is_thinned_out_but_keeps_both_ends(ask: Ask, google: FakeGoogle) -> None:
    google.tcx["e1"] = track(1_800)
    answer = ask("get_exercise_route", exercise_id="e1")
    assert len(answer.rows) == 200
    assert answer.rows[0] == {
        "time": "2026-01-14T17:00:00Z",
        "lat": 10,
        "lon": 20,
        "altitude_m": 30,
        "bpm": 100,
    }
    assert answer.rows[-1]["time"] == "2026-01-14T17:29:59Z"
    assert answer.meta["route"] == {
        "start": "2026-01-14T17:00:00Z",
        "end": "2026-01-14T17:29:59Z",
        "distance_m": 1500.5,
        "points_recorded": 1800,
    }


def test_every_point_of_a_route_can_be_read_in_slices(ask: Ask, google: FakeGoogle) -> None:
    google.tcx["e1"] = track(1_800)
    times: list[str] = []
    offset: int | None = 0
    while offset is not None:
        answer = ask("get_exercise_route", exercise_id="e1", max_points=0, offset=offset)
        assert len(answer.rows) <= 300
        times += [row["time"] for row in answer.rows]
        offset = answer.meta["sliced"]["next_offset"]
    assert len(set(times)) == 1_800


def test_a_workout_without_a_route_hints_at_gps(ask: Ask) -> None:
    with pytest.raises(
        ToolFailed, match=r"Record not found.*Only exercises with has_gps = true have a route"
    ):
        ask("get_exercise_route", exercise_id="e1")


def test_a_route_file_without_positions_is_empty(ask: Ask, google: FakeGoogle) -> None:
    google.tcx["e1"] = track(0)
    answer = ask("get_exercise_route", exercise_id="e1")
    assert answer.rows == []
    assert "no positions" in answer.meta["warnings"][0]


def test_a_route_needs_both_permissions(runtime: Runtime, google: FakeGoogle) -> None:
    store_token(runtime.folder, make_token(Grant(frozenset(BY_NAME) - {"location"})))
    with pytest.raises(ToolFailed, match="needs the Google permission 'location'"):
        call_tool(runtime, "get_exercise_route", exercise_id="e1")
    assert google.seen == []


@pytest.mark.parametrize("points", [1, 301])
def test_a_route_cannot_have_one_point_or_too_many(ask: Ask, points: int) -> None:
    with pytest.raises(ToolFailed, match="max_points must be 0 for all points, or from 2 to 300"):
        ask("get_exercise_route", exercise_id="e1", max_points=points)


def test_large_limits_let_a_page_be_larger(runtime: Runtime, google: FakeGoogle) -> None:
    write_settings(runtime.folder, "max_rows = 500")
    google.add(
        *(
            weight(f"2026-01-14T07:{number // 60:02}:{number % 60:02}+01:00", 70_000, f"w{number}")
            for number in range(400)
        )
    )
    answer = call_tool(runtime, "get_data_points", data_type="weight", page_size=400)
    assert len(answer.rows) == 400


def test_a_google_error_reaches_the_model_with_its_reason(ask: Ask, google: FakeGoogle) -> None:
    google.fail(
        "dataTypes/weight", error_answer(400, "Bad filter.", "INVALID_ARGUMENT", "INVALID_FILTER, OTHER")
    )
    with pytest.raises(ToolFailed, match=r"Bad filter\. \[INVALID_ARGUMENT, INVALID_FILTER, OTHER\]"):
        ask("get_data_points", data_type="weight")
