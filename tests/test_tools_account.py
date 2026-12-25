"""`get_profile`, `list_devices`, `list_data_types` and `auth_status`."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
import requests
from conftest import NOW, Ask, ToolFailed, call_tool, make_token, store_token, write_settings
from fake_google import FakeGoogle, error_answer

from google_health_mcp import drift
from google_health_mcp.catalog import CATALOG, CHECKED_REVISION
from google_health_mcp.runtime import Runtime
from google_health_mcp.scopes import BY_NAME, Grant
from google_health_mcp.store import stores_to_read, write_private

# get_profile and list_devices


def test_the_profile_has_three_parts(ask: Ask, google: FakeGoogle) -> None:
    google.profile = {
        "name": "users/1111111111/profile",
        "age": 40,
        "membershipStartDate": {"year": 2019, "month": 4, "day": 2},
        "userConfiguredWalkingStrideLengthMm": 760,
    }
    answer = ask("get_profile")
    (row,) = answer.rows
    assert set(row) == {"profile", "settings", "irregular_rhythm_notifications"}
    assert row["profile"]["age"] == 40
    assert row["profile"]["member_since"] == "2019-04-02"
    assert row["settings"]["timezone"] == "Europe/Berlin"
    assert "1111111111" not in answer.text
    assert answer.meta["timezone"] == "Europe/Berlin"
    assert google.paths().count("/v4/users/me/settings") == 1, "the zone comes from the same answer"


def test_a_part_of_the_profile_can_fail(ask: Ask, google: FakeGoogle) -> None:
    google.always["irnProfile"] = error_answer(403, "Not here.")
    answer = ask("get_profile")
    assert answer.rows[0]["irregular_rhythm_notifications"] is None
    assert answer.rows[0]["profile"]["age"] == 40
    assert set(answer.meta["errors"]) == {"irregular_rhythm_notifications"}


def test_a_profile_without_any_part_is_an_error(runtime: Runtime) -> None:
    store_token(runtime.folder, make_token(Grant(frozenset({"sleep"}))))
    with pytest.raises(ToolFailed, match="needs the Google permission 'profile'"):
        call_tool(runtime, "get_profile")


def test_devices(ask: Ask, google: FakeGoogle) -> None:
    google.devices = [
        {
            "name": "users/1111111111/pairedDevices/d1",
            "deviceVersion": "Test Watch",
            "batteryLevel": 80,
            "lastSyncTime": "2026-01-15T10:00:00Z",
        }
    ]
    answer = ask("list_devices")
    assert answer.rows[0]["last_sync"] == "2026-01-15T10:00:00Z"
    assert "Test Watch" in answer.rows[0].values()
    assert "1111111111" not in answer.text


# list_data_types


def test_the_list_of_types_is_short_enough_to_be_read_often(ask: Ask, google: FakeGoogle) -> None:
    answer = ask("list_data_types")
    assert len(answer.rows) == len(CATALOG)
    assert len(answer.text) < 12_000
    assert set(answer.rows[0]) == {"type", "about", "tools", "status"}
    assert "sleep score" in answer.meta["not_in_the_google_api"]
    assert google.seen == []


def test_one_type_in_full(ask: Ask) -> None:
    (row,) = ask("list_data_types", data_type="weight").rows
    assert row["permission"] == "health_metrics_and_measurements"
    assert row["free_text_keys"] == ["notes"]
    assert "weight_kg" in row["record_keys"]
    assert row["seen_with_real_data"] is True


def test_types_without_permission_are_unavailable(runtime: Runtime) -> None:
    store_token(runtime.folder, make_token(Grant(frozenset(BY_NAME) - {"ecg"}, frozenset({"ecg"}))))
    status = {row["type"]: row["status"] for row in call_tool(runtime, "list_data_types").rows}
    assert status["electrocardiogram"] == "unavailable"
    assert (status["steps"], status["speed"]) == ("ok", "beta")
    (row,) = call_tool(runtime, "list_data_types", data_type="electrocardiogram").rows
    assert "left out at the last sign-in" in row["unavailable_because"]


def test_types_can_be_listed_without_a_sign_in(runtime: Runtime) -> None:
    stores_to_read(runtime.folder)[-1].delete("token")
    answer = call_tool(runtime, "list_data_types")
    assert len(answer.rows) == len(CATALOG)
    assert answer.meta["timezone_source"] == "unresolved"


# auth_status


@pytest.fixture
def api_changes(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """What the API-change check finds; it would otherwise read Google's real API description."""
    changes: list[Any] = []

    def compare(documents: object, snapshot: object) -> list[Any]:
        return changes

    monkeypatch.setattr(drift, "fetch_documents", lambda deadline: {})
    monkeypatch.setattr(drift, "compare", compare)
    return changes


@pytest.mark.usefixtures("api_changes")
class TestAuthStatus:
    def test_all_is_well(self, ask: Ask) -> None:
        answer = ask("auth_status")
        (row,) = answer.rows
        assert row["status"] == "ok"
        assert "problem" not in row
        assert "how_to_sign_in" not in row
        assert row["sign_in"]["created"] == "2025-12-16T12:30:00Z"
        assert row["sign_in"]["permissions"] == sorted(BY_NAME)
        assert row["settings"] == {
            "state_folder": "~/.google-health-mcp",
            "max_rows": 300,
            "max_chars": 30_000,
        }
        assert row["google_api"] == {"checked_against_revision": CHECKED_REVISION, "changes_since": []}
        assert row["server"]["version"]
        assert answer.meta["timezone"] == "Europe/Berlin"
        for secret in ("refresh-secret", "client-secret", "client-id", "1111111111"):
            assert secret not in answer.text

    def test_nobody_is_signed_in(self, runtime: Runtime, google: FakeGoogle) -> None:
        stores_to_read(runtime.folder)[-1].delete("token")
        (row,) = call_tool(runtime, "auth_status").rows
        assert row["status"] == "signed out"
        assert row["problem"] == "There is no Google sign-in on this machine yet."
        assert "To sign in, run" in row["how_to_sign_in"]
        assert row["sign_in"] is None
        assert google.seen == []

    def test_the_stored_sign_in_is_unusable(self, runtime: Runtime) -> None:
        write_private(stores_to_read(runtime.folder)[-1].path("token"), b"garbage")
        (row,) = call_tool(runtime, "auth_status").rows
        assert row["status"] == "signed out"
        assert "cannot be used" in row["problem"]
        assert set(row["sign_in"]) == {"stored_as"}

    @pytest.mark.parametrize(
        ("answer", "status", "problem"),
        [
            (error_answer(401, "No."), "signed out", "did not accept the sign-in"),
            (error_answer(400, "No.", "ACCOUNT_NOT_LINKED"), "account not linked", "Google Health app"),
            (requests.ConnectionError("no route"), "offline", "could not be reached"),
            (error_answer(500, "Oops."), "error", "HTTP status 500"),
        ],
    )
    def test_google_refuses(
        self, ask: Ask, google: FakeGoogle, answer: Any, status: str, problem: str
    ) -> None:
        google.fail("identity", *[answer] * 4)
        result = ask("auth_status")
        (row,) = result.rows
        assert row["status"] == status
        assert problem in row["problem"]
        assert result.text.count("To sign in, run") == (1 if status == "signed out" else 0)
        assert row["sign_in"]["permissions"]

    def test_a_sign_in_that_will_end(self, runtime: Runtime) -> None:
        store_token(runtime.folder, make_token(created_at=NOW - timedelta(days=1), expires_in=604_800))
        (row,) = call_tool(runtime, "auth_status").rows
        assert row["sign_in"]["ends"] == "2026-01-21T12:30:00Z"

    def test_a_broken_settings_file(self, runtime: Runtime) -> None:
        write_settings(runtime.folder, "max_rows = 1")
        (row,) = call_tool(runtime, "auth_status").rows
        assert row["status"] == "ok"
        assert "max_rows must be" in row["settings"]["problem"]

    def test_a_changed_api(self, ask: Ask, api_changes: list[str]) -> None:
        api_changes.append("steps (record) has a new field: x")
        (row,) = ask("auth_status").rows
        assert row["google_api"]["changes_since"] == ["steps (record) has a new field: x"]

    def test_without_a_connection_the_api_is_not_checked(
        self, ask: Ask, google: FakeGoogle, api_changes: list[str]
    ) -> None:
        """It would only add another wait for the same failure."""
        api_changes.append("steps (record) has a new field: x")
        google.fail("identity", requests.ConnectTimeout("no route"))
        (row,) = ask("auth_status").rows
        assert row["status"] == "offline"
        assert row["google_api"] == {"checked_against_revision": CHECKED_REVISION, "changes_since": None}


def test_the_check_for_api_changes_can_fail(
    ask: Ask, google: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def get(*args: object, **options: object) -> None:
        calls.append(1)
        raise requests.ConnectionError("no route")

    monkeypatch.setattr(requests, "get", get)
    for _ in range(2):
        (row,) = ask("auth_status").rows
        assert row["status"] == "ok"
        assert row["google_api"]["changes_since"] is None
        assert "API description could not be read (ConnectionError)" in row["google_api"]["problem"]
    assert len(calls) == 2, "a failure is not remembered"
