"""The parts that shape records, the table that uses them, the result limits and the route reader."""

from __future__ import annotations

import json
from datetime import timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fake_google import exercise, interval, sleep

from google_health_mcp import drift, shapes, shaping, tcx
from google_health_mcp.catalog import BY_ID, CATALOG
from google_health_mcp.errors import InputError
from google_health_mcp.results import Limits, cut_slice, encode, envelope, first_that_fits
from google_health_mcp.shaping import (
    Amounts,
    Derived,
    Group,
    Interval,
    Moment,
    Notes,
    Part,
    Rows,
    Stretch,
    Text,
    Value,
    Values,
    View,
    clean_text,
    number,
    whole,
    write_parts,
)

SNAPSHOT = drift.load_snapshot()


# Completeness: nothing Google offers is dropped without a stated reason


@pytest.mark.parametrize("type_id", [kind.id for kind in CATALOG])
@pytest.mark.parametrize("part", ["record", "rollup"])
def test_every_field_of_a_type_is_accounted_for(type_id: str, part: str) -> None:
    declared = [path for each in getattr(shapes.SHAPES[type_id], part) for path in each.paths()]
    assert set(declared) == set(SNAPSHOT["types"][type_id][part])


@pytest.mark.parametrize("schema", drift.OTHER_SCHEMAS)
def test_every_field_of_the_other_resources_is_accounted_for(schema: str) -> None:
    parts = shapes.SOURCE if schema == "DataSource" else shapes.ACCOUNT_SHAPES[schema]
    assert {path for each in parts for path in each.paths()} == set(SNAPSHOT["others"][schema])


@pytest.mark.parametrize("type_id", [kind.id for kind in CATALOG])
def test_no_key_is_written_twice(type_id: str) -> None:
    shape = shapes.SHAPES[type_id]
    for parts in (shape.record, shape.rollup):
        keys = [key for each in parts for key in each.keys()]  # noqa: SIM118 - a method of Part
        assert len(keys) == len(set(keys))


def test_types_with_notes_and_names_are_marked_as_free_text() -> None:
    assert shapes.text_fields(BY_ID["weight"]) == ["notes"]
    assert shapes.text_fields(BY_ID["food"]) == ["name", "brand", "description", "unit", "unit_plural"]
    assert shapes.text_fields(BY_ID["steps"]) == []


# Parts


def shaped(parts: list[Part], source: dict[str, Any], **view: Any) -> dict[str, Any]:
    return write_parts(parts, source, View(**view))


def test_missing_values_are_left_out_of_records_and_null_in_rollups() -> None:
    parts: list[Part] = [Value("a", "a", number), Value("b", "b", whole, zero=True)]
    assert shaped(parts, {}) == {"b": 0}
    assert shaped(parts, {}, fill=True) == {"a": None, "b": 0}


def test_a_missing_sum_is_zero_only_when_its_object_is_there() -> None:
    part = Value("energy.kcal", "kcal", number, zero=True)
    assert shaped([part], {"energy": {}}) == {"kcal": 0}
    assert shaped([part], {}) == {}


def test_long_lists_are_counted_in_rows_and_written_in_full_views() -> None:
    parts: list[Part] = [
        Values("samples", "samples", whole, count_key="sample_count"),
        Rows("laps", "laps", [Value("n", "n", whole)], full_only=True),
    ]
    source = {"samples": ["1", "2"], "laps": [{"n": "1"}]}
    assert shaped(parts, source) == {"sample_count": 2}
    assert shaped(parts, source, full=True) == {"samples": [1, 2], "laps": [{"n": 1}]}


def test_amounts_become_one_object() -> None:
    part = Amounts("zones", "zone_min", "zone", "time", shaping.minutes, zero="0s")
    source = {"zones": [{"zone": "PEAK", "time": "90s"}, {"zone": "LIGHT"}, {"zone": "PEAK", "time": "30s"}]}
    assert shaped([part], source) == {"zone_min": {"PEAK": 2, "LIGHT": 0}}
    assert shaped([part], {}) == {}
    assert shaped([part], {}, fill=True) == {"zone_min": None}


def test_times_are_local_with_their_own_offset() -> None:
    source = {"interval": interval("2026-01-14T23:30:00-05:00", "2026-01-15T00:30:00-05:00")}
    assert shaped([Interval()], source) == {
        "start": "2026-01-14T23:30:00-05:00",
        "end": "2026-01-15T00:30:00-05:00",
    }


def test_times_without_an_offset_use_the_owners_zone_or_utc() -> None:
    source = {"sampleTime": {"physicalTime": "2026-01-14T08:00:00.999Z"}}
    assert shaped([Moment()], source) == {"time": "2026-01-14T08:00:00Z"}
    zone = timezone(timedelta(hours=2))
    assert shaped([Moment()], source, zone=zone) == {"time": "2026-01-14T10:00:00+02:00"}


def test_stretches_have_a_length_in_minutes() -> None:
    source = {"startTime": "2026-01-14T08:00:00Z", "endTime": "2026-01-14T08:01:30Z"}
    assert shaped([Stretch()], source) == {"start": "2026-01-14T08:00:00Z", "min": 1.5}


def test_derived_values_see_the_row_so_far() -> None:
    parts: list[Part] = [Value("a", "a", whole), Derived("double", lambda row: row["a"] * 2)]
    assert shaped(parts, {"a": "4"}) == {"a": 4, "double": 8}


def test_free_text_is_marked_and_notes_only_announced_in_rows() -> None:
    parts: list[Part] = [Text("name", "name"), Notes(), Group("device", "device", [Text("model", "model")])]
    source = {"name": "Run", "notes": "Nice", "device": {"model": "W"}}
    view = View()
    assert write_parts(parts, source, view) == {"name": "Run", "has_notes": True, "device": {"model": "W"}}
    assert view.text_keys == {"name", "model"}
    view = View(full=True)
    assert write_parts(parts, source, view)["notes"] == "Nice"
    assert view.text_keys == {"name", "notes", "model"}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  two\n\tlines ", "two lines"),
        ("a\u202eb\u2066c\u200bd", "abcd"),
        ("hidden\U000e0041\U000e0042", "hidden"),
        ("family \U0001f468\u200d\U0001f469", "family \U0001f468\u200d\U0001f469"),
        ("heart \u2764\ufe0f", "heart \u2764\ufe0f"),
        ("odd\ufe01\U000e0101", "odd"),
        ("lone \ud800 surrogate", "lone surrogate"),
        ("\x00\x1b[31mred", "[31mred"),
    ],
)
def test_text_is_cleaned(raw: str, expected: str) -> None:
    assert clean_text(raw, 100) == expected


def test_long_text_is_cut_visibly() -> None:
    assert clean_text("word " * 50, 12) == "word word wo... [cut]"


def test_numbers() -> None:
    assert [number(value) for value in (3.0, 71.2345678, "12.5", 1234567.8)] == [3, 71.2346, 12.5, 1234570]
    assert [number(value) for value in ("NaN", "Infinity")] == [None, None]
    assert shaping.divided_by(1000)("6012345") == 6012.345
    assert shaping.minutes("754.321s") == 12.57
    assert shaping.milliseconds("0.2505s") == 250.5


def test_other_converters() -> None:
    assert shaping.enum("HEART_RATE_ZONE_TYPE_UNSPECIFIED") is None
    assert shaping.code("en_US; ignore this") == "en_USignorethis"
    assert shaping.last_segment("users/1/dataTypes/food/dataPoints/abc-1") == "abc-1"
    assert shaping.utc_offset("-12600s") == "-03:30"
    assert shaping.calendar_day({"year": 2020, "month": 3}) == "2020-03"
    assert shaping.calendar_day({"year": 2020}) == "2020"


# Whole records


def test_the_user_id_is_never_part_of_a_row() -> None:
    for source in (
        sleep("2026-01-13T23:00:00+01:00", "2026-01-14T07:00:00+01:00"),
        exercise("2026-01-14T18:00:00+01:00", "2026-01-14T18:30:00+01:00"),
    ):
        kind = BY_ID["sleep" if "sleep" in source else "exercise"]
        assert "1111111111" not in encode(shapes.record_row(kind, source, View(full=True, source=True)))


def test_a_sleep_session_across_a_clock_change() -> None:
    night = sleep("2026-03-28T23:00:00+01:00", "2026-03-29T07:00:00+02:00")
    row = shapes.record_row(BY_ID["sleep"], night, View())
    assert (row["start"], row["end"]) == ("2026-03-28T23:00:00+01:00", "2026-03-29T07:00:00+02:00")
    assert row["minutes_in_sleep_period"] == 420
    assert row["wake_date"] == "2026-03-29"


@pytest.mark.parametrize("metadata", [{"processed": False}, {}])
def test_an_unprocessed_night_has_no_made_up_figures(metadata: dict[str, Any]) -> None:
    """Google leaves out values that are false, and the figures it does not have yet."""
    value = {
        "interval": interval("2026-01-13T23:00:00+01:00", "2026-01-14T07:00:00+01:00"),
        "metadata": metadata,
        "summary": {"minutesInSleepPeriod": "480"},
    }
    assert shapes.record_row(BY_ID["sleep"], {"sleep": value}, View()) == {
        "start": "2026-01-13T23:00:00+01:00",
        "end": "2026-01-14T07:00:00+01:00",
        "wake_date": "2026-01-14",
        "minutes_in_sleep_period": 480,
        "processed": False,
    }


@pytest.mark.parametrize("offset", ["0s", None])
def test_an_ecg_without_a_known_offset_is_shown_in_the_owners_zone(offset: str | None) -> None:
    moment = {"startTime": "2026-01-13T23:30:00Z", "endTime": "2026-01-13T23:30:00Z"}
    offsets = {} if offset is None else {"startUtcOffset": offset, "endUtcOffset": offset}
    reading = {"electrocardiogram": {"interval": {**moment, **offsets}}}
    row = shapes.record_row(BY_ID["electrocardiogram"], reading, View(zone=ZoneInfo("Europe/Berlin")))
    assert row["start"] == "2026-01-14T00:30:00+01:00"


def test_a_nutrient_of_zero_is_not_an_unknown_one() -> None:
    nutrients = [
        {"nutrient": "SUGAR", "quantity": {"grams": 0}},
        {"nutrient": "SODIUM", "quantity": {"grams": 0.04}},
    ]
    row = shapes.record_row(BY_ID["nutrition-log"], {"nutritionLog": {"nutrients": nutrients}}, View())
    assert row["nutrients_g"] == {"SUGAR": 0, "SODIUM": 0.04}


def test_only_minutes_end_in_min() -> None:
    """The instructions of the server say so. `_per_min` is a rate."""
    parts = [part for shape in shapes.SHAPES.values() for part in shape.record + shape.rollup]
    keys = set().union(*(part.keys() for part in parts))
    ending = {key for key in keys if key.endswith("_min") and not key.endswith("_per_min")}
    assert ending == {"active_min", "sedentary_min", "stage_min", "zone_min"}


def test_a_window_without_a_value_is_all_null() -> None:
    kind = BY_ID["active-zone-minutes"]
    assert shapes.rollup_row(kind, None, View(fill=True)) == {
        "fat_burn_azm": None,
        "cardio_azm": None,
        "peak_azm": None,
        "active_zone_minutes": None,
    }
    assert shapes.rollup_row(kind, {"activeZoneMinutes": {}}, View(fill=True))["active_zone_minutes"] == 0


# The limits of a result


def rows_of(*days: int) -> list[dict[str, Any]]:
    return [{"day": f"{each:02}", "text": "x" * 80} for each in days]


def test_everything_that_fits_is_kept() -> None:
    rows = rows_of(1, 2, 3)
    assert first_that_fits(rows, lambda row: str(row["day"]), Limits(300, 30_000), {}) == 0
    assert first_that_fits([], str, Limits(300, 30_000), {}) == 0


def test_whole_groups_are_left_out_from_the_old_end() -> None:
    rows = rows_of(1, 1, 2, 2, 3, 3)
    assert first_that_fits(rows, lambda row: str(row["day"]), Limits(5, 30_000), {}) == 2
    assert first_that_fits(rows, lambda row: str(row["day"]), Limits(3, 30_000), {}) == 4
    assert first_that_fits(rows, lambda row: str(row["day"]), Limits(1, 30_000), {}) == 6


def test_the_size_counts_as_well() -> None:
    rows = rows_of(*range(1, 100))
    limits = Limits(300, 5_000)
    first = first_that_fits(rows, lambda row: str(row["day"]), limits, {"a": 1})
    assert 0 < first < 99
    assert len(envelope(rows[first:], {"a": 1})) <= 4_000 + len(encode(rows[0]))


def test_slices_cover_a_list_exactly_once() -> None:
    row = {"id": "x", "list": list(range(10_000))}
    limits = Limits(300, 5_000)
    seen: list[int] = []
    offset: int | None = 0
    while offset is not None:
        meta: dict[str, Any] = {}
        part = cut_slice(row, "list", offset, limits, meta)
        assert len(envelope([part], meta)) <= 5_000
        assert part["id"] == "x"
        seen += part["list"]
        offset = meta["sliced"]["next_offset"]
    assert seen == row["list"]


def test_slices_refuse_what_cannot_work() -> None:
    limits = Limits(300, 2_000)
    with pytest.raises(InputError, match="offset must be below 3"):
        cut_slice({"list": [1, 2, 3]}, "list", 3, limits, {})
    with pytest.raises(InputError, match=r"Raise max_chars in config\.toml"):
        cut_slice({"other": "x" * 3_000, "list": [1]}, "list", 0, limits, {})
    assert cut_slice({"list": []}, "list", 0, limits, {}) == {"list": []}


def test_results_are_compact_and_readable() -> None:
    assert envelope([{"name": "Läufe"}], {}) == '{"data":[{"name":"Läufe"}],"meta":{}}'
    with pytest.raises(ValueError, match="not JSON compliant"):
        encode(float("nan"))
    assert json.loads(encode({"a": [1, None, True]})) == {"a": [1, None, True]}


# Route files


def test_a_document_type_declaration_is_refused() -> None:
    entities = "".join(f'<!ENTITY e{n + 1} "{f"&e{n};" * 10}">' for n in range(9))
    bomb = f'<!DOCTYPE x [<!ENTITY e0 "ha">{entities}]><x>&e9;</x>'
    for body in (bomb.encode(), bomb.encode("utf-16")):
        with pytest.raises(tcx.RouteError, match="document type declaration"):
            tcx.read_track(body)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (b"", "not valid TCX"),
        (b"<x>", "not valid TCX"),
        (
            b"<x><Trackpoint><Time>soon</Time><Position><LatitudeDegrees>1</LatitudeDegrees>"
            b"<LongitudeDegrees>1</LongitudeDegrees></Position></Trackpoint></x>",
            "a value of an unknown form",
        ),
    ],
)
def test_broken_route_files(body: bytes, message: str) -> None:
    with pytest.raises(tcx.RouteError, match=message):
        tcx.read_track(body)


@pytest.mark.parametrize(("count", "most"), [(1, 2), (2, 2), (5, 2), (7, 3), (1000, 200), (201, 200)])
def test_thinning_out_keeps_both_ends_and_no_duplicates(count: int, most: int) -> None:
    points = [{"n": each} for each in range(count)]
    thin = tcx.thin_out(points, most)
    assert len(thin) == min(count, most)
    assert (thin[0], thin[-1]) == (points[0], points[-1])
    assert len({each["n"] for each in thin}) == len(thin)
