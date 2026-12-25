"""The probe, run against the fake Google: silent where it agrees with the tables, precise where not."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import probe
import pytest
import requests
from conftest import Clock, store_token
from fake_google import Answer, FakeGoogle, error_answer, exercise, interval, record, sample_time, sleep

from google_health_mcp import drift
from google_health_mcp.catalog import CATALOG, find
from google_health_mcp.errors import HealthError

UNSUPPORTED = error_answer(400, "Not supported.", "UNSUPPORTED_DATA_TYPE_ACTION")
EMPTY: Answer = (200, {"Content-Type": "application/json"}, "{}")


class Run:
    """A probe whose lines are kept."""

    def __init__(self, folder: Path, clock: Clock) -> None:
        self.lines: list[str] = []
        self.probe = probe.Probe(folder, say=self.lines.append, now=clock.now, sleep=clock.sleep)

    def types(self, *names: str) -> list[str]:
        """Probe these types and return the differences."""
        for name in names:
            self.probe.data_type(find(name))
        return self.probe.differences

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


@pytest.fixture
def run(folder: Path, google: FakeGoogle, clock: Clock) -> Run:
    store_token(folder)
    return Run(folder, clock)


def weight(day: str, record_id: str, **more: Any) -> dict[str, Any]:
    value = {"sampleTime": sample_time(f"{day}T07:00:00+01:00"), "weightGrams": 81_234.5}
    return record("weight", value | more, record_id)


def add_a_week_of_steps(google: FakeGoogle) -> None:
    """One record a day, as many steps as the daily total has."""
    for day in range(8, 15):
        span = interval(f"2026-01-{day:02}T12:00:00+01:00", f"2026-01-{day:02}T12:01:00+01:00")
        google.add(record("steps", {"interval": span, "count": "4711"}))
    google.rollups["steps"] = lambda start, end: {"countSum": "4711"}


def test_nothing_differs_when_google_behaves_as_documented(run: Run, google: FakeGoogle) -> None:
    google.add(sleep("2026-01-13T23:00:00+01:00", "2026-01-14T07:00:00+01:00", "s1"))
    google.add(sleep("2026-01-12T23:00:00+01:00", "2026-01-13T07:00:00+01:00", "s2"))
    google.add(exercise("2026-01-14T18:00:00+01:00", "2026-01-14T18:30:00+01:00", notes="private words"))
    google.add(weight("2026-01-14", "w1"))
    height = {"sampleTime": sample_time("2026-01-14T07:00:00+01:00"), "heightMillimeters": "1800"}
    google.add(record("height", height, "h1"))
    add_a_week_of_steps(google)
    google.tcx["e1"] = b"<TrainingCenterDatabase/>"
    run.probe.account()
    assert run.types(*(kind.id for kind in CATALOG)) == []
    assert run.probe.report() == 0
    assert run.probe.confirmed == ["height"], "the others are marked as verified already"
    assert "Settings: ok" in run.text
    assert "reconcile gives the newest first" in run.text
    assert "route of the newest list record: ok 25 bytes" in run.text
    assert "route of a made-up id: not-found" in run.text
    assert "Differences: 0" in run.text


def test_no_value_is_printed(run: Run, google: FakeGoogle) -> None:
    google.add(exercise("2026-01-14T18:00:00+01:00", "2026-01-14T18:30:00+01:00", notes="private words"))
    google.add(weight("2026-01-14", "w1", madeUp="private field value"))
    google.profile = {"age": 47}
    run.probe.account()
    run.types("exercise", "weight")
    run.probe.outline(find("exercise"))
    run.probe.report()
    for value in ("private", "Evening run", "47", "81234", "81.2", "148", "2026-01-14", "refresh-secret"):
        assert value not in run.text, value


def test_error_messages_lose_what_they_say_about_the_owner(run: Run, google: FakeGoogle) -> None:
    google.add(exercise("2026-01-14T18:00:00+01:00", "2026-01-14T18:30:00+01:00"))
    text = "Data point users/1234567890/dataTypes/exercise/dataPoints/a1b2-c3d4: no route (code 987654321)."
    google.always["exercise/dataPoints/e1:exportExerciseTcx"] = error_answer(400, text)
    google.always["weight"] = error_answer(403, "Not granted.", "MISSING_OAUTH_SCOPE")
    run.types("exercise", "weight")
    run.probe.report()
    assert "users/<id>/dataTypes/exercise/dataPoints/<id>: no route (code <id>)." in run.text
    assert "this permission is no longer granted: Not granted." in run.text
    for detail in ("1234567890", "a1b2", "987654321", "To sign in", "google-health-mcp"):
        assert detail not in run.text, detail


def test_an_operation_that_does_not_work_is_named(run: Run, google: FakeGoogle) -> None:
    google.always["steps/dataPoints:reconcile"] = UNSUPPORTED
    assert run.types("steps") == [
        "steps reconcile: unsupported, but it should work. "
        "Google did not accept the request: Not supported. [UNSUPPORTED_DATA_TYPE_ACTION]."
    ]
    assert run.probe.report() == 1


def test_an_operation_that_works_against_the_table_is_named(run: Run, google: FakeGoogle) -> None:
    google.fail("floors/dataPoints", EMPTY)
    assert run.types("floors") == ["floors list: empty, but it is not in the table."]


def test_records_that_google_leaves_out_are_noticed(run: Run, google: FakeGoogle) -> None:
    add_a_week_of_steps(google)
    google.records["steps"].pop()
    assert run.types("steps") == ["steps: the records of a week do not add up to its daily totals."]
    assert "4711" not in run.text


def test_unknown_fields_and_unreadable_values_are_named(run: Run, google: FakeGoogle) -> None:
    google.add(weight("2026-01-14", "w1", bodyWater={"percentage": 55}))
    google.add(weight("2026-01-13", "w2", weightGrams={"unexpected": "form"}))
    google.rollups["weight"] = lambda start, end: {"weightGramsMedian": 81_000}
    assert run.types("weight") == [
        "weight: Google sent the unknown field bodyWater.",
        "weight: cannot be shaped (TypeError). Compare with --outline.",
        "weight (rollup): Google sent the unknown field weightGramsMedian.",
    ]
    assert run.probe.confirmed == []


def test_a_type_that_can_be_read_after_all_is_named(run: Run, google: FakeGoogle) -> None:
    google.fail("symptoms/dataPoints", EMPTY)
    assert run.types("symptoms") == ["symptoms list: empty, but it is not in the table."]


def test_a_lost_connection_stops_the_probe(run: Run, google: FakeGoogle) -> None:
    google.fail("steps", requests.ConnectionError("no route"))
    with pytest.raises(HealthError, match="could not be reached"):
        run.types("steps")


def test_repeated_requests_are_counted(run: Run, google: FakeGoogle) -> None:
    google.fail("steps/dataPoints", error_answer(429, "Slow down."))
    assert run.types("steps") == []
    run.probe.report()
    assert "Requests that Google asked to repeat later: 1" in run.text


def test_requests_are_spread_out(run: Run, clock: Clock, google: FakeGoogle) -> None:
    run.types("steps")
    data_requests = [path for path in google.paths() if "dataTypes" in path]
    assert clock.passed >= len(data_requests) * 0.5


# Helpers


def test_the_outline_describes_values() -> None:
    value = {
        "time": "2026-01-14T07:00:00Z",
        "offset": "3600s",
        "count": "12",
        "kind": "RUNNING",
        "text": "Evening run",
        "number": 1.5,
        "flag": True,
        "rows": [{"a": 1}, {"b": "x"}],
        "codes": ["AB", "CD"],
        "none": [],
    }
    assert probe.describe(value) == {
        "time": "<time>",
        "offset": "<duration>",
        "count": "<whole number as text>",
        "kind": "<NAME>",
        "text": "<text>",
        "number": "<float>",
        "flag": "<bool>",
        "rows": [{"a": "<int>", "b": "<text>"}],
        "codes": ["<NAME>"],
        "none": [],
    }


def test_unknown_paths() -> None:
    declared = {"a", "b.c", "d[].e", "f[]"}
    value = {"a": {"x": 1}, "b": {"c": 1, "y": 2}, "d": [{"e": 1}, {"z": 3}], "f": [1, 2], "new": {"n": 1}}
    assert list(probe.unknown_paths(value, declared)) == ["b.y", "d[].z", "new"]


# The command


@pytest.fixture
def command(monkeypatch: pytest.MonkeyPatch, folder: Path, google: FakeGoogle) -> Any:
    monkeypatch.setattr(probe, "state_folder", lambda: folder)
    monkeypatch.setattr(probe, "SECONDS_BETWEEN_REQUESTS", 0)
    documents = {"fetched": True}
    monkeypatch.setattr(drift, "fetch_documents", lambda deadline: documents)
    monkeypatch.setattr(drift, "compare", lambda *_: ["steps: new field pace"])
    monkeypatch.setattr(drift, "make_snapshot", lambda given: {"revision": "20270101", **given})

    def call(*arguments: str) -> int:
        monkeypatch.setattr(sys, "argv", ["probe.py", *arguments])
        return probe.main()

    return call


def test_probing_one_type(command: Any, folder: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store_token(folder)
    assert command("--type", "steps", "--type", "weight") == 0
    printed = capsys.readouterr().out
    assert "steps: list=empty" in printed
    assert "weight: list=empty" in printed
    assert "The account" not in printed


def test_a_full_run_also_compares_the_api_description(
    command: Any, folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store_token(folder)
    monkeypatch.setattr(probe, "CATALOG", (find("steps"),))
    assert command() == 1
    printed = capsys.readouterr().out
    assert "The account" in printed
    assert "  - API description: steps: new field pace" in printed


def test_the_outline(
    command: Any, folder: Path, google: FakeGoogle, capsys: pytest.CaptureFixture[str]
) -> None:
    store_token(folder)
    google.rollups["steps"] = lambda start, end: {"countSum": "4711"}
    assert command("--outline", "steps") == 0
    assert '"countSum": "<whole number as text>"' in capsys.readouterr().out


def test_without_a_sign_in_the_probe_says_so(command: Any, capsys: pytest.CaptureFixture[str]) -> None:
    assert command("--type", "steps") == 2
    assert "The probe stopped" in capsys.readouterr().err
    assert command("--type", "stepz") == 2
    assert "Similar names: steps" in capsys.readouterr().err


def test_writing_the_snapshot(
    command: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(drift, "__file__", str(tmp_path / "drift.py"))
    assert command("--write-snapshot") == 0
    written = (tmp_path / "schema_snapshot.json").read_text(encoding="utf-8")
    assert json.loads(written) == {"revision": "20270101", "fetched": True}
    assert "revision 20270101" in capsys.readouterr().out
