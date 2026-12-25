"""The smoke check, run against the server in front of the fake Google."""

from __future__ import annotations

from pathlib import Path

import anyio
import pytest
from conftest import Clock, make_token, store_token
from fake_google import FakeGoogle, error_answer, exercise, interval, record
from mcp import Client
from smoke import Smoke, server_command

from google_health_mcp.runtime import Runtime
from google_health_mcp.scopes import BY_NAME, Grant
from google_health_mcp.server import build_server


def check(runtime: Runtime) -> int:
    """Run the smoke check in memory and return the number of failures."""

    async def run() -> int:
        async with Client(build_server(runtime), raise_exceptions=True) as client:
            smoke = Smoke(client)
            await smoke.run()
            return smoke.failures

    return anyio.run(run)


def ecg() -> dict[str, object]:
    times = interval("2026-01-10T09:00:00+01:00", "2026-01-10T09:00:30+01:00")
    value = {"interval": times, "resultClassification": "NORMAL_SINUS_RHYTHM"}
    return record("electrocardiogram", value, "ecg1")


def test_every_tool_is_called(
    runtime: Runtime, google: FakeGoogle, capsys: pytest.CaptureFixture[str]
) -> None:
    google.add(exercise("2026-01-14T18:00:00+01:00", "2026-01-14T18:30:00+01:00"), ecg())
    google.tcx["e1"] = b"<TrainingCenterDatabase/>"
    assert check(runtime) == 0
    printed = capsys.readouterr().out
    assert "The server has 12 tools" in printed
    assert printed.count("  ok     ") == 13
    assert "ok     get_record_details electrocardiogram: 1 rows" in printed
    assert "Not checked" not in printed
    assert "Evening run" not in printed


def test_an_account_without_records_passes(
    runtime: Runtime, google: FakeGoogle, capsys: pytest.CaptureFixture[str]
) -> None:
    assert check(runtime) == 0
    printed = capsys.readouterr().out
    assert "get_record_details exercise: Error executing tool get_record_details: Record not found" in printed
    assert "get_exercise_route: Error executing tool get_exercise_route: Record not found" in printed


def test_a_permission_that_was_left_out_is_no_failure(
    folder: Path, google: FakeGoogle, clock: Clock, capsys: pytest.CaptureFixture[str]
) -> None:
    store_token(folder, make_token(Grant(frozenset(BY_NAME) - {"ecg"}, frozenset({"ecg"}))))
    assert check(Runtime(folder, now=clock.now, monotonic=clock.monotonic, sleep=clock.sleep)) == 0
    assert "This needs the Google permission 'ecg'" in capsys.readouterr().out


def test_a_tool_that_fails_is_counted(
    runtime: Runtime, google: FakeGoogle, capsys: pytest.CaptureFixture[str]
) -> None:
    google.always["dataTypes/sleep/"] = error_answer(500, "Internal error.")
    assert check(runtime) == 1
    assert "FAILED get_sleep: " in capsys.readouterr().out


def test_a_server_without_a_sign_in_fails_with_the_hint(
    folder: Path, google: FakeGoogle, clock: Clock, capsys: pytest.CaptureFixture[str]
) -> None:
    assert check(Runtime(folder, now=clock.now, monotonic=clock.monotonic, sleep=clock.sleep)) == 1
    printed = capsys.readouterr().out
    assert "The server cannot read data yet: signed out" in printed
    assert "google-health-mcp" in printed


def test_the_command_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    own = server_command([])
    assert Path(own.command).name == "google-health-mcp"
    assert own.args == []
    monkeypatch.setenv("SSH_AUTH_SOCK", "/run/agent")
    remote = server_command(["ssh", "-T", "health-mcp"])
    assert (remote.command, remote.args) == ("ssh", ["-T", "health-mcp"])
    assert remote.env == {"SSH_AUTH_SOCK": "/run/agent"}
