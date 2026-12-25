"""Requests, retries, deadlines and error messages, seen from the tools and from the client itself."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

import pytest
import requests
from conftest import Ask, Clock, ToolFailed, call_tool, make_token, store_token
from fake_google import USER, FakeGoogle, error_answer, record, sample_time

from google_health_mcp import catalog
from google_health_mcp.auth import StoredToken
from google_health_mcp.client import Deadline, HealthClient
from google_health_mcp.errors import (
    ApiError,
    AuthError,
    BetaUnavailableError,
    BusyError,
    DeadlineError,
    HealthError,
    NetworkError,
    NotFoundError,
    NotLinkedError,
    ScopeError,
)
from google_health_mcp.runtime import Runtime
from google_health_mcp.scopes import Grant

BUSY = error_answer(503, "The service is currently unavailable.")
JSON_HEADERS = {"Content-Type": "application/json"}


def client_for(token: StoredToken, clock: Clock, **options: Any) -> HealthClient:
    deadline = Deadline(45, clock.monotonic)
    return HealthClient(
        token.credentials(), token, deadline=deadline, sleep=clock.sleep, now=clock.now, **options
    )


@pytest.fixture
def client(google: FakeGoogle, clock: Clock) -> HealthClient:
    return client_for(make_token(), clock)


STEPS = catalog.BY_ID["steps"]
WEIGHT = catalog.BY_ID["weight"]
SPEED = catalog.BY_ID["speed"]


# The credential


def test_the_access_token_is_asked_for_once_and_without_a_scope_list(ask: Ask, google: FakeGoogle) -> None:
    ask("get_data_points", data_type="weight")
    ask("get_data_points", data_type="height")
    assert google.token_requests == [
        {
            "grant_type": "refresh_token",
            "refresh_token": "refresh-secret",
            "client_id": "client-id",
            "client_secret": "client-secret",
        }
    ]


def test_a_new_sign_in_is_used_without_a_restart(runtime: Runtime, google: FakeGoogle) -> None:
    call_tool(runtime, "list_devices")
    store_token(runtime.folder, make_token(refresh_token="another-refresh-secret"))
    call_tool(runtime, "list_devices")
    assert [each["refresh_token"] for each in google.token_requests] == [
        "refresh-secret",
        "another-refresh-secret",
    ]


def test_an_access_token_that_ended_early_is_renewed(client: HealthClient, google: FakeGoogle) -> None:
    client.identity()
    google.fail("identity", error_answer(401, "Expired."))
    assert client.identity()["healthUserId"] == USER
    assert [each.headers["Authorization"] for each in google.seen] == [
        "Bearer access-1",
        "Bearer access-1",
        "Bearer access-2",
    ]


def test_a_new_access_token_that_is_refused_is_not_renewed_again(
    client: HealthClient, google: FakeGoogle
) -> None:
    google.always["identity"] = error_answer(401, "No.")
    with pytest.raises(AuthError, match="did not accept the sign-in"):
        client.identity()
    assert (len(google.token_requests), len(google.seen)) == (1, 1)


def test_the_token_never_leaves_the_fixed_host(client: HealthClient, google: FakeGoogle) -> None:
    google.fail("identity", (302, {"Location": "https://elsewhere.example/"}, ""))
    with pytest.raises(ApiError, match="HTTP status 302"):
        client.identity()
    assert len(google.seen) == 1


def test_the_sign_in_never_leaves_the_token_service(client: HealthClient, google: FakeGoogle) -> None:
    google.token_answers = [(307, {"Location": "https://elsewhere.example/"}, "")]
    with pytest.raises(NetworkError, match="gave no usable answer"):
        client.identity()
    assert len(google.token_requests) == 1


# Retries and the deadline


def test_busy_answers_are_tried_again_with_growing_pauses(
    client: HealthClient, google: FakeGoogle, clock: Clock
) -> None:
    google.fail("identity", BUSY, error_answer(429, "Slow down."), error_answer(504, "Timeout."))
    assert client.identity()["healthUserId"] == USER
    assert len(clock.pauses) == 3
    for pause, least in zip(clock.pauses, (1, 2, 4), strict=True):
        assert least <= pause <= least + 1


def test_four_busy_answers_are_enough(client: HealthClient, google: FakeGoogle) -> None:
    google.always["identity"] = error_answer(429, "Slow down.")
    with pytest.raises(BusyError, match="limiting the number of requests"):
        client.identity()
    assert len(google.seen) == 4


def test_other_errors_are_not_tried_again(client: HealthClient, google: FakeGoogle) -> None:
    google.always["identity"] = error_answer(500, "Oops.")
    with pytest.raises(ApiError, match=r"Google answered with HTTP status 500: Oops\."):
        client.identity()
    assert len(google.seen) == 1


def test_no_pause_goes_past_the_deadline(client: HealthClient, google: FakeGoogle, clock: Clock) -> None:
    google.always["identity"] = BUSY
    clock.passed = 43.5
    with pytest.raises(BusyError):
        client.identity()
    assert clock.passed < 45


def test_after_the_deadline_nothing_is_sent(client: HealthClient, google: FakeGoogle, clock: Clock) -> None:
    clock.passed = 46
    with pytest.raises(DeadlineError, match="ask for a shorter range"):
        client.identity()
    assert google.seen == []


def test_each_request_gets_the_time_that_is_left(
    client: HealthClient, google: FakeGoogle, clock: Clock
) -> None:
    def slow() -> None:
        clock.passed += 10

    google.before_token = google.before_answer = slow
    client.identity()
    google.fail("identity", error_answer(401, "Expired."))
    client.identity()
    assert google.time_limits == [(5, 30), (5, 30), (5, 25), (5, 15), (5, 5)]


def test_a_slow_renewal_uses_up_the_time_of_the_call(
    client: HealthClient, google: FakeGoogle, clock: Clock
) -> None:
    def slow() -> None:
        clock.passed += 10

    google.before_token = slow
    clock.passed = 41
    with pytest.raises(DeadlineError):
        client.identity()
    assert google.time_limits == [(4, 4)]
    assert google.seen == []


def test_a_cancelled_call_sends_no_further_request(google: FakeGoogle, clock: Clock) -> None:
    class Cancelled(BaseException):
        pass

    def cancel() -> None:
        if google.seen:
            raise Cancelled

    google.rollups["heart-rate"] = lambda start, end: {"beatsPerMinuteAvg": 60}
    client = client_for(make_token(), clock, check_cancelled=cancel)
    chunks = client.daily_rollup(catalog.BY_ID["heart-rate"], date(2025, 11, 1), date(2026, 1, 14))
    with pytest.raises(Cancelled):
        list(chunks)
    assert len(google.seen) == 1


# Splitting and paging


def test_daily_rollups_are_split_without_gaps(client: HealthClient, google: FakeGoogle) -> None:
    google.rollups["heart-rate"] = lambda start, end: {"beatsPerMinuteAvg": 60}
    first, last = date(2025, 12, 1), date(2026, 1, 14)
    chunks = list(client.daily_rollup(catalog.BY_ID["heart-rate"], first, last))
    days = [
        chunk.first + timedelta(days=number)
        for chunk in reversed(chunks)
        for number in range((chunk.last - chunk.first).days + 1)
    ]
    assert days == [first + timedelta(days=number) for number in range(45)]
    assert [len(chunk.points) for chunk in chunks] == [14, 14, 14, 3]


def test_rollups_follow_pages_and_ask_for_as_many_as_there_are(
    client: HealthClient, google: FakeGoogle
) -> None:
    google.rollups["steps"] = lambda start, end: {"countSum": "1"}
    start = datetime.fromisoformat("2026-01-14T00:00:00+00:00")
    points = client.rollup(STEPS, start, start + timedelta(minutes=50), timedelta(minutes=15))
    assert len(points) == 4
    assert google.seen[-1].body["pageSize"] == 4


def test_records_are_asked_for_in_the_largest_pages(client: HealthClient, google: FakeGoogle) -> None:
    client.reconcile(STEPS, filter=None)
    client.list_records(STEPS, filter=None)
    assert [each.params["pageSize"] for each in google.seen] == ["10000", "10000"]


def test_devices_are_read_to_the_last_page(client: HealthClient, google: FakeGoogle) -> None:
    google.devices = [{"deviceVersion": f"Watch {number}"} for number in range(230)]
    assert len(client.paired_devices()) == 230


# What every kind of failure becomes


@pytest.mark.parametrize(
    ("answer", "expected", "message"),
    [
        (error_answer(400, "No account.", "ACCOUNT_NOT_LINKED"), NotLinkedError, "Google Health app"),
        (error_answer(401, "Bad token."), AuthError, "did not accept the sign-in. To sign in, run"),
        (error_answer(403, "No.", "MISSING_OAUTH_SCOPE"), ScopeError, "no longer granted"),
        (error_answer(403, "No.", "DISALLOWED_OAUTH_SCOPES"), AuthError, "--skip-scope NAME"),
        (error_answer(403, "No.", "OTHER"), ApiError, r"No\. \[OTHER\]. This also happens when a Fitbit"),
        (error_answer(404, "No.", "RESOURCE_NOT_FOUND"), NotFoundError, "Record not found"),
        (error_answer(400, "No.", "INVALID_ARGUMENT"), NotFoundError, "Record not found"),
        (
            error_answer(400, "No.", "INVALID_ARGUMENT", "INVALID_DATA_POINT_NAME"),
            NotFoundError,
            "Record not found",
        ),
        (
            error_answer(400, "No.", "INVALID_ARGUMENT", "UNSUPPORTED_DATA_TYPE_ACTION"),
            ApiError,
            r"did not accept the request: No\. \[INVALID_ARGUMENT, UNSUPPORTED_DATA_TYPE_ACTION\]",
        ),
        ((502, {}, "<html>Bad\n gateway</html>"), ApiError, "HTTP status 502: <html>Bad gateway</html>"),
        ((400, JSON_HEADERS, "[]"), ApiError, r"did not accept the request: \[\]"),
        ((400, JSON_HEADERS, '{"error": "text"}'), ApiError, "did not accept the request"),
        ((400, {}, ""), ApiError, "no explanation"),
        ((200, {}, "not json"), ApiError, "could not be read as JSON"),
        ((200, JSON_HEADERS, "[1]"), ApiError, "unknown form"),
        (requests.ConnectionError("no route"), NetworkError, r"could not be reached \(ConnectionError\)"),
        (requests.ConnectTimeout("slow"), NetworkError, "could not be reached"),
        (requests.ReadTimeout("slow"), DeadlineError, "did not answer in time"),
    ],
)
def test_failures(
    client: HealthClient, google: FakeGoogle, answer: Any, expected: type[HealthError], message: str
) -> None:
    google.fail("weight", answer)
    with pytest.raises(expected, match=message) as failure:
        client.get_record(WEIGHT, "w1")
    assert type(failure.value) is expected
    assert "refresh-secret" not in str(failure.value)
    assert "access-" not in str(failure.value)


def test_a_beta_type_that_is_gone_is_named_as_such(client: HealthClient, google: FakeGoogle) -> None:
    google.fail("speed", error_answer(404, "Unknown.", "INVALID_DATA_TYPE"))
    with pytest.raises(BetaUnavailableError, match="does not serve the beta type 'speed'"):
        client.reconcile(SPEED, filter=None)


@pytest.mark.parametrize(
    ("answer", "expected", "message"),
    [
        (
            (400, JSON_HEADERS, '{"error": "invalid_grant", "error_description": "Bad Request"}'),
            AuthError,
            "sign-in has ended.*Access was probably removed.*To sign in",
        ),
        (
            (401, JSON_HEADERS, '{"error": "deleted_client"}'),
            AuthError,
            r"no longer accepts the OAuth client of this server \(deleted_client\)",
        ),
        (
            (400, JSON_HEADERS, '{"error": "odd", "error_description": "Something new"}'),
            AuthError,
            r"refused to renew the sign-in \(odd: Something new\)",
        ),
        ((400, {}, "<html>proxy</html>"), NetworkError, "gave no usable answer"),
        (requests.ConnectionError("no route"), NetworkError, r"could not be reached \(ConnectionError\)"),
        (requests.ReadTimeout("slow"), NetworkError, r"could not be reached \(ReadTimeout\)"),
    ],
)
def test_failures_to_renew_the_sign_in(
    client: HealthClient, google: FakeGoogle, answer: Any, expected: type[HealthError], message: str
) -> None:
    google.token_answers = [answer] * 10
    with pytest.raises(expected, match=message):
        client.identity()
    assert google.seen == []


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"created_at": datetime.fromisoformat("2026-01-08T12:00:00+00:00")}, 'status is "Testing"'),
        ({"expires_in": 604_800}, 'status is "Testing"'),
        ({"created_at": datetime.fromisoformat("2025-05-01T12:00:00+00:00")}, "unused for about six months"),
    ],
)
def test_the_likely_cause_of_an_ended_sign_in(
    google: FakeGoogle, clock: Clock, changes: dict[str, Any], message: str
) -> None:
    google.token_answers = [(400, JSON_HEADERS, '{"error": "invalid_grant"}')]
    with pytest.raises(AuthError, match=message):
        client_for(make_token(**changes), clock).identity()


@pytest.mark.parametrize("where", ["the renewal", "the request"])
def test_the_way_to_sign_in_again_keeps_what_was_left_out(
    google: FakeGoogle, clock: Clock, where: str
) -> None:
    if where == "the renewal":
        google.token_answers = [(400, JSON_HEADERS, '{"error": "invalid_grant"}')]
    else:
        google.fail("identity", error_answer(401, "Bad token."))
    token = make_token(Grant(frozenset({"sleep"}), frozenset({"irn", "ecg"})))
    with pytest.raises(AuthError, match=r"auth --skip-scope ecg --skip-scope irn$"):
        client_for(token, clock).identity()


def test_a_missing_permission_is_found_before_any_request(google: FakeGoogle, clock: Clock) -> None:
    client = client_for(make_token(Grant(frozenset({"sleep"}))), clock)
    with pytest.raises(ScopeError, match="'activity_and_fitness', which was not part of the last sign-in"):
        client.reconcile(STEPS, filter=None)
    assert google.seen == []
    assert google.token_requests == []


def test_a_large_route_file_is_not_read_to_the_end(
    client: HealthClient, google: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("google_health_mcp.client.TCX_LIMIT_BYTES", 1024 * 1024)
    google.tcx["e1"] = b" " * (1024 * 1024 + 1)
    with pytest.raises(ApiError, match="larger than 1 MB"):
        client.exercise_tcx("e1")


def test_a_very_long_error_of_google_is_cut(ask: Ask, google: FakeGoogle) -> None:
    google.fail("weight", error_answer(400, "x" * 20_000))
    with pytest.raises(ToolFailed) as failure:
        ask("get_data_points", data_type="weight")
    assert len(str(failure.value)) < 5_000


def test_an_unexpected_answer_does_not_leak_its_values(
    ask: Ask, google: FakeGoogle, caplog: pytest.LogCaptureFixture
) -> None:
    value = {"sampleTime": sample_time("2026-01-14T07:00:00+01:00"), "weightGrams": "seventy-kilos"}
    google.add(record("weight", value))
    with pytest.raises(ToolFailed, match=r"unexpected problem \(ValueError at shaping\.py:\d+\)") as failure:
        ask("get_data_points", data_type="weight")
    assert "seventy" not in str(failure.value)
    assert "seventy" not in caplog.text
    assert "get_data_points failed: ValueError at shaping.py" in caplog.text
