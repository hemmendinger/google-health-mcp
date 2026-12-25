"""Requests to the Google Health API, all of them read-only.

One `HealthClient` serves one tool call: its requests share a deadline and a connection, and each is preceded
by a check whether the call was cancelled. The host, the `users/me` prefix and the HTTP methods are fixed
here, and no argument can change them.
"""

from __future__ import annotations

import random
import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import partial
from typing import Any, NamedTuple
from urllib.parse import quote

import requests
from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

from . import catalog, google_errors
from .auth import StoredToken
from .catalog import Channel, DataType, ReadMethod
from .errors import ApiError, DeadlineError, InputError, NetworkError
from .times import utc_text

Json = dict[str, Any]

_HOST = "https://health.googleapis.com"
_CONNECT_SECONDS = 5.0
_LONGEST_READ_SECONDS = 30.0
#: Pauses before the second, third and fourth attempt, to which up to a second is added.
_RETRY_PAUSES = (1.0, 2.0, 4.0)
_DEVICES_PER_PAGE = 100
#: What every request for records asks for. In small pages Google leaves records out, up to a third of them in
#: pages of 100, and says nothing. Reconciled records in pages of the largest size were always complete, and
#: `scripts/probe.py` checks that. Google itself cuts the size to 5,000, for some types to 25.
_LARGEST_PAGE = 10_000
#: The largest route file that is read. A day of one-second GPS points is about this size.
TCX_LIMIT_BYTES = 20 * 1024 * 1024
#: Ids are put into the address of a request. A name made only of dots would change the address.
_RECORD_ID = re.compile(r"(?!\.+$)[A-Za-z0-9._~-]{1,200}")


class Deadline:
    """The time one tool call has left for its requests."""

    def __init__(self, seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._end = clock() + seconds

    def left(self) -> float:
        return self._end - self._clock()

    def check(self) -> None:
        if self.left() <= 0:
            raise DeadlineError(
                "Google Health was too slow to answer everything in time. Try again, or ask for a shorter "
                "range."
            )

    def time_limit(self) -> tuple[float, float]:
        """The seconds that the next request may take to connect and to wait for data."""
        self.check()
        left = max(0.1, self.left())
        return min(_CONNECT_SECONDS, left), min(_LONGEST_READ_SECONDS, left)


class Page(NamedTuple):
    """One page of records. The token asks for the next one; None means that this was the last.

    A page can be empty although more records follow.
    """

    records: list[Json]
    next_token: str | None


class RollupChunk(NamedTuple):
    """The daily rollups of a part of the range, complete for every day in it."""

    first: date
    last: date
    points: list[Json]


@dataclass(frozen=True, slots=True)
class _Target:
    """What a request is about, for the permission check and for error messages."""

    scopes: Sequence[str]
    data_type: DataType | None = None
    names_record: bool = False


class HealthClient:
    """The Google Health API as this server uses it. Whoever makes one closes it.

    google-auth has a session that renews access tokens as well (`AuthorizedSession`). It gives every request
    of a series the same time limit, so a call could take minutes. Here each one gets the time that is left.
    """

    def __init__(
        self,
        credentials: Credentials,
        token: StoredToken,
        *,
        deadline: Deadline,
        check_cancelled: Callable[[], None] = lambda: None,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._credentials = credentials
        # Not shared with other calls: they run on other threads, and an idle connection may be dead.
        self._session = requests.Session()
        self._token_service = Request(self._session)
        self._token = token
        self._deadline = deadline
        self._check_cancelled = check_cancelled
        self._sleep = sleep
        self._now = now

    def close(self) -> None:
        self._session.close()

    # Records

    def reconcile(self, data_type: DataType, *, filter: str | None, page_token: str | None = None) -> Page:
        """Records without the duplicates that several devices and apps produce."""
        return self._records(data_type, ":reconcile", filter, page_token)

    def list_records(self, data_type: DataType, *, filter: str | None, page_token: str | None = None) -> Page:
        """Records as they were uploaded, each with its source. Overlapping ones are all returned.

        Google silently leaves some of those without ids, such as the minutes of steps, out of a range that is
        longer than a day.
        """
        return self._records(data_type, "", filter, page_token)

    def _records(self, data_type: DataType, method: str, filter: str | None, page_token: str | None) -> Page:
        params = {"pageSize": str(_LARGEST_PAGE)}
        if filter is not None:
            params["filter"] = filter
        if page_token is not None:
            params["pageToken"] = page_token
        target = _Target((data_type.scope,), data_type)
        reply = self._get_json(_points_url(data_type) + method, target, params)
        return Page(_list_of(reply, "dataPoints"), reply.get("nextPageToken") or None)

    def get_record(self, data_type: DataType, record_id: str) -> Json:
        """One record as it was uploaded."""
        target = _Target((data_type.scope,), data_type, names_record=True)
        return self._get_json(f"{_points_url(data_type)}/{_id_segment(record_id)}", target)

    # Rollups

    def daily_rollup(self, data_type: DataType, first: date, last: date) -> Iterator[RollupChunk]:
        """One value per local day, newest days first.

        Google limits the range of one request, so a long range is split. Each part is complete when it is
        handed over, which lets a caller keep the newest parts when the time runs out.
        """
        end = last
        while end >= first:
            start = max(first, end - timedelta(days=data_type.rollup_days - 1))
            civil_range = {"start": _civil_date(start), "end": _civil_date(end + timedelta(days=1))}
            body: Json = {"range": civil_range, "windowSizeDays": 1}
            yield RollupChunk(start, end, self._all_rollups(data_type, ":dailyRollUp", body))
            end = start - timedelta(days=1)

    def rollup(self, data_type: DataType, start: datetime, end: datetime, window: timedelta) -> list[Json]:
        """One value per window of time between two instants."""
        windows = -((start - end) // window)
        body: Json = {
            "range": {"startTime": utc_text(start), "endTime": utc_text(end)},
            "windowSize": f"{int(window.total_seconds())}s",
            "pageSize": windows,
        }
        return self._all_rollups(data_type, ":rollUp", body)

    def _all_rollups(self, data_type: DataType, method: str, body: Json) -> list[Json]:
        target = _Target((data_type.scope,), data_type)
        points: list[Json] = []
        while True:
            reply = self._send("POST", _points_url(data_type) + method, target, body=body)
            page = _json_object(reply)
            points += _list_of(page, "rollupDataPoints")
            if not page.get("nextPageToken"):
                return points
            body = {**body, "pageToken": page["nextPageToken"]}

    # The account

    def identity(self) -> Json:
        return self._account(catalog.IDENTITY, "identity")

    def profile(self) -> Json:
        return self._account(catalog.PROFILE, "profile")

    def settings(self) -> Json:
        return self._account(catalog.SETTINGS, "settings")

    def irn_profile(self) -> Json:
        return self._account(catalog.IRN_PROFILE, "irnProfile")

    def paired_devices(self) -> list[Json]:
        devices: list[Json] = []
        params = {"pageSize": str(_DEVICES_PER_PAGE)}
        while True:
            page = self._account(catalog.PAIRED_DEVICES, "pairedDevices", params)
            devices += _list_of(page, "pairedDevices")
            if not page.get("nextPageToken"):
                return devices
            params["pageToken"] = page["nextPageToken"]

    def _account(self, method: ReadMethod, path: str, params: Mapping[str, str] | None = None) -> Json:
        return self._get_json(f"{_user_url(Channel.V4)}/{path}", _Target(method.scopes), params)

    # Routes

    def exercise_tcx(self, exercise_id: str) -> bytes:
        """The GPS track of a workout as a TCX file. It is kept in memory only."""
        exercise = catalog.BY_ID["exercise"]
        url = f"{_points_url(exercise)}/{_id_segment(exercise_id)}:exportExerciseTcx"
        target = _Target(catalog.EXPORT_TCX.scopes, exercise, names_record=True)
        response = self._send("GET", url, target, params={"alt": "media"}, stream=True)
        body = bytearray()
        try:
            with response:
                for piece in response.iter_content(64 * 1024):
                    body += piece
                    if len(body) > TCX_LIMIT_BYTES:
                        raise ApiError(
                            f"The route file is larger than {TCX_LIMIT_BYTES // 1024 // 1024} MB, which this "
                            "server does not read.",
                            status=response.status_code,
                        )
                    self._deadline.check()
        except requests.RequestException as error:
            raise _unreachable(error) from error
        return bytes(body)

    # The one way out

    def _get_json(self, url: str, target: _Target, params: Mapping[str, str] | None = None) -> Json:
        return _json_object(self._send("GET", url, target, params=params))

    def _send(
        self,
        method: str,
        url: str,
        target: _Target,
        *,
        params: Mapping[str, str] | None = None,
        body: Json | None = None,
        stream: bool = False,
    ) -> requests.Response:
        """Send one request and return its successful answer; everything else is raised."""
        self._token.grant.require(target.scopes)
        for pause in (*_RETRY_PAUSES, None):
            self._check_cancelled()
            response = self._attempt(method, url, params, body, stream)
            if response.status_code == requests.codes.ok:
                return response
            if response.status_code in google_errors.RETRY_STATUSES and pause is not None:
                pause += random.random()  # noqa: S311 - spreads retries, protects nothing
                if pause < self._deadline.left():
                    response.close()
                    self._sleep(pause)
                    continue
            break
        raise google_errors.from_response(
            response, self._token, data_type=target.data_type, names_record=target.names_record
        )

    def _attempt(
        self, method: str, url: str, params: Mapping[str, str] | None, body: Json | None, stream: bool
    ) -> requests.Response:
        """Send a request, with a new access token if the old one has ended or Google does not accept it."""
        send = partial(
            self._session.request,
            method,
            url,
            params=params,
            json=body,
            stream=stream,
            auth=self._authorize,
            allow_redirects=False,  # so the access token only ever goes to the fixed host
        )
        try:
            if self._credentials.valid:
                response = send(timeout=self._deadline.time_limit())
                if response.status_code != requests.codes.unauthorized:
                    return response
                response.close()
            self._credentials.refresh(self._send_renewal)
            return send(timeout=self._deadline.time_limit())
        except RefreshError as error:
            raise google_errors.from_refresh_error(error, self._token, self._now()) from error
        except (TransportError, requests.RequestException) as error:
            raise _unreachable(error) from error

    def _authorize(self, request: requests.PreparedRequest) -> requests.PreparedRequest:
        self._credentials.apply(request.headers)
        return request

    def _send_renewal(self, *arguments: Any, **options: Any) -> Any:
        """Sends the requests by which google-auth gets a new access token. It may repeat one."""
        options |= {"timeout": self._deadline.time_limit(), "allow_redirects": False}
        return self._token_service(*arguments, **options)


def _unreachable(error: Exception) -> NetworkError | DeadlineError:
    if isinstance(error, requests.ReadTimeout):
        # Google was reached, so other requests of the same call can still succeed.
        return DeadlineError("Google Health did not answer in time. Try again, or ask for a shorter range.")
    reason = type(error.__cause__ or error).__name__  # google-auth wraps the exception that says it
    return NetworkError(
        f"Google could not be reached ({reason}). Check the network connection and try again."
    )


def _user_url(channel: Channel) -> str:
    return f"{_HOST}/{channel}/users/me"


def _points_url(data_type: DataType) -> str:
    return f"{_user_url(data_type.channel)}/dataTypes/{data_type.id}/dataPoints"


def _id_segment(record_id: str) -> str:
    if not _RECORD_ID.fullmatch(record_id):
        raise InputError("A record id is the `id` of a row exactly as a tool returned it.")
    return quote(record_id, safe="")


def _civil_date(day: date) -> Json:
    return {"date": {"year": day.year, "month": day.month, "day": day.day}}


def _json_object(response: requests.Response) -> Json:
    try:
        body = response.json()
    except ValueError as error:
        raise ApiError(
            "Google's answer could not be read as JSON. Try again.", status=response.status_code
        ) from error
    if not isinstance(body, dict):
        raise ApiError("Google's answer has an unknown form.", status=response.status_code)
    return body


def _list_of(reply: Json, key: str) -> list[Json]:
    return list(reply.get(key) or [])
