"""A stand-in for Google's token service and the Google Health API.

It follows Google's documentation, and the real API where that behaves differently (`docs/RESULTS.md`), but
not this server's own tables: it reads filters, pages its answers, leaves out records where Google does,
limits ranges, and refuses operations a data type does not have. All data is made up.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import requests
import responses

Json = dict[str, Any]
Answer = tuple[int, dict[str, str], str]

USER = "1111111111"
API = "https://health.googleapis.com"
TOKEN_URL = "https://oauth2.googleapis.com/token"

#: Returned by a rollup function when Google would leave the window out altogether.
NO_WINDOW = "no window"

#: Google cuts larger page sizes to this without saying so.
LARGEST_PAGE = 5_000
_AT_MOST_25 = {"sleep", "exercise", "food", "food-measurement-unit"}
_SESSIONS = {
    "sleep",
    "exercise",
    "electrocardiogram",
    "irregular-rhythm-notification",
    "nutrition-log",
    "hydration-log",
    "mindfulness-session",
}
#: All other reconciled records come newest first.
_RECONCILED_OLDEST_FIRST = {"swim-lengths-data"}
_SHORT_ROLLUPS = {"heart-rate", "total-calories", "active-minutes", "calories-in-heart-rate-zone"}
_ONLY_ROLLUPS = {"total-calories", "calories-in-heart-rate-zone"}
_WITH_ROLLUPS = {
    "active-energy-burned",
    "active-minutes",
    "active-zone-minutes",
    "altitude",
    "blood-glucose",
    "body-fat",
    "calories-in-heart-rate-zone",
    "core-body-temperature",
    "distance",
    "floors",
    "heart-rate",
    "hydration-log",
    "mindfulness-session",
    "nutrition-log",
    "run-vo2-max",
    "running-vertical-oscillation",
    "sedentary-period",
    "speed",
    "step-cadence",
    "steps",
    "stride-length",
    "swim-lengths-data",
    "time-in-heart-rate-zone",
    "total-calories",
    "weight",
}
_ONLY_LIST = {
    "electrocardiogram",
    "irregular-rhythm-notification",
    "food",
    "food-measurement-unit",
    "heart-rate-notification",
}
_ONLY_WRITE = {"menstrual-period", "ovulation-test", "symptoms", "moods"}
_WITH_GET = {
    "exercise",
    "sleep",
    "core-body-temperature",
    "weight",
    "body-fat",
    "blood-glucose",
    "height",
    "nutrition-log",
    "hydration-log",
    "food",
    "food-measurement-unit",
    "heart-rate-notification",
    "mindfulness-session",
}
_BETA = {
    "running-vertical-oscillation",
    "speed",
    "step-cadence",
    "stride-length",
    "heart-rate-notification",
    "skin-temperature-sensors",
    "mindfulness-session",
}


def camel(type_id: str) -> str:
    first, *others = type_id.split("-")
    return first + "".join(word.capitalize() for word in others)


def snake(type_id: str) -> str:
    return type_id.replace("-", "_")


# Building records


def instant(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _offset(moment: datetime) -> str:
    offset = moment.utcoffset()
    assert offset is not None
    return f"{int(offset.total_seconds())}s"


def _civil(moment: datetime) -> Json:
    return {
        "date": {"year": moment.year, "month": moment.month, "day": moment.day},
        "time": {"hours": moment.hour, "minutes": moment.minute},
    }


def interval(start: str, end: str) -> Json:
    """An interval from two local times with their offset, as in 2026-01-31T23:10:00+01:00."""
    first, last = instant(start), instant(end)
    return {
        "startTime": _stamp(first),
        "startUtcOffset": _offset(first),
        "endTime": _stamp(last),
        "endUtcOffset": _offset(last),
        "civilStartTime": _civil(first),
        "civilEndTime": _civil(last),
    }


def sample_time(time: str) -> Json:
    moment = instant(time)
    return {"physicalTime": _stamp(moment), "utcOffset": _offset(moment), "civilTime": _civil(moment)}


def day(text: str) -> Json:
    value = date.fromisoformat(text)
    return {"year": value.year, "month": value.month, "day": value.day}


SOURCE: Json = {
    "recordingMethod": "AUTOMATICALLY_RECORDED",
    "platform": "FITBIT",
    "device": {"displayName": "Test Watch", "manufacturer": "Example", "formFactor": "WATCH"},
    "application": {"packageName": "com.example.health", "webClientId": "client-id-of-an-app"},
}


def record(type_id: str, value: Json, record_id: str = "r1", source: Json | None = None) -> Json:
    return {
        "name": f"users/{USER}/dataTypes/{type_id}/dataPoints/{record_id}",
        "dataSource": source or SOURCE,
        camel(type_id): value,
    }


def sleep(start: str, end: str, record_id: str = "s1", **more: Any) -> Json:
    """A night with 40 minutes awake and plausible stages."""
    minutes = int((instant(end) - instant(start)).total_seconds() // 60)
    value: Json = {
        "interval": interval(start, end),
        "type": "STAGES",
        "metadata": {"mainSleep": True, "processed": True, "stagesStatus": "SUCCEEDED", "externalId": "x-1"},
        "summary": {
            "minutesAsleep": str(minutes - 40),
            "minutesAwake": "40",
            "minutesInSleepPeriod": str(minutes),
            "minutesToFallAsleep": "0",
            "stagesSummary": [
                {"type": "LIGHT", "minutes": str(minutes - 160), "count": "20"},
                {"type": "DEEP", "minutes": "60", "count": "3"},
                {"type": "REM", "minutes": "60", "count": "4"},
                {"type": "AWAKE", "minutes": "40", "count": "22"},
            ],
        },
        "stages": [
            {
                **{key: text for key, text in interval(start, end).items() if not key.startswith("civil")},
                "type": "LIGHT",
                "createTime": "2026-01-01T00:00:00Z",
                "updateTime": "2026-01-01T00:00:00Z",
            }
        ],
    }
    return record("sleep", value | more, record_id)


def exercise(start: str, end: str, record_id: str = "e1", **more: Any) -> Json:
    seconds = int((instant(end) - instant(start)).total_seconds())
    value: Json = {
        "interval": interval(start, end),
        "exerciseType": "RUNNING",
        "displayName": "Evening run",
        "activeDuration": f"{seconds}s",
        "metricsSummary": {
            "distanceMillimeters": 5_200_000,
            "caloriesKcal": 410.4,
            "averageHeartRateBeatsPerMinute": "148",
            "steps": "5400",
            "activeZoneMinutes": "28",
            "elevationGainMillimeters": 31_500,
            "averagePaceSecondsPerMeter": 0.35,
        },
        "exerciseMetadata": {"hasGps": True},
    }
    return record("exercise", value | more, record_id)


# The service


@dataclass
class Seen:
    """One request as it arrived."""

    method: str
    path: str
    params: dict[str, str]
    body: Json
    headers: Mapping[str, str]


class _Refused(Exception):
    def __init__(self, status: int, message: str, reason: str | None = None) -> None:
        super().__init__(message)
        self.answer = error_answer(status, message, reason)


def error_answer(status: int, message: str, reason: str | None = None, detailed: str | None = None) -> Answer:
    """An error in the form Google documents (google.rpc.Status)."""
    error: Json = {"code": status, "message": message, "status": "INVALID_ARGUMENT"}
    if reason is not None:
        error["details"] = [
            {
                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                "reason": reason,
                "domain": "health.googleapis.com",
                "metadata": {} if detailed is None else {"detailedReasons": detailed},
            }
        ]
    return status, {"Content-Type": "application/json"}, json.dumps({"error": error})


RollupValue = Callable[[datetime, datetime], "Json | str | None"]


@dataclass
class FakeGoogle:
    records: dict[str, list[Json]] = field(default_factory=lambda: defaultdict(list))
    rollups: dict[str, RollupValue] = field(default_factory=dict)
    identity: Json = field(default_factory=lambda: {"healthUserId": USER, "legacyUserId": "ABC123"})
    settings: Json = field(
        default_factory=lambda: {
            "name": f"users/{USER}/settings",
            "timeZone": "Europe/Berlin",
            "utcOffset": "3600s",
            "distanceUnit": "DISTANCE_UNIT_KILOMETERS",
        }
    )
    profile: Json = field(default_factory=lambda: {"name": f"users/{USER}/profile", "age": 40})
    irn_profile: Json = field(default_factory=lambda: {"onboardingStatus": True, "enrollmentStatus": True})
    devices: list[Json] = field(default_factory=list)
    tcx: dict[str, bytes] = field(default_factory=dict)
    newest_first: bool = True
    """Google documents this order for `list` only."""
    largest_page: int = LARGEST_PAGE
    """Smaller in tests that need several pages at the largest size."""
    planned: list[tuple[str, Answer | Exception]] = field(default_factory=list)
    """Answers to give instead, once each, to the next request whose path holds this text."""
    always: dict[str, Answer] = field(default_factory=dict)
    """Answers to give instead to every request whose path holds this text."""
    seen: list[Seen] = field(default_factory=list)
    token_answers: list[Answer | Exception] = field(default_factory=list)
    token_requests: list[dict[str, str]] = field(default_factory=list)
    before_answer: Callable[[], None] = lambda: None
    """Called for every API request, for example to let time pass."""
    before_token: Callable[[], None] = lambda: None
    """The same for every request to the token service."""
    time_limits: list[tuple[float, float]] = field(default_factory=list)
    """How long each request, of either kind, was allowed to take to connect and to wait for data."""

    def install(self, mock: responses.RequestsMock) -> None:
        mock.add_callback(responses.POST, TOKEN_URL, callback=self._token)
        for method in (responses.GET, responses.POST):
            mock.add_callback(method, re.compile(re.escape(API) + "/v4.*"), callback=self._api)

    def add(self, *records: Json) -> None:
        for each in records:
            type_id = each["name"].split("/")[3]
            self.records[type_id].append(each)

    def fail(self, path: str, *answers: Answer | Exception) -> None:
        self.planned += [(path, answer) for answer in answers]

    def paths(self) -> list[str]:
        return [each.path for each in self.seen]

    # The token service

    def _token(self, request: requests.PreparedRequest) -> Answer | Exception:
        body = request.body.decode() if isinstance(request.body, bytes) else str(request.body)
        self.token_requests.append({key: values[0] for key, values in parse_qs(body).items()})
        self.time_limits.append(vars(request)["req_kwargs"]["timeout"])
        self.before_token()
        if self.token_answers:
            return self.token_answers.pop(0)
        answer = {"access_token": f"access-{len(self.token_requests)}", "expires_in": 3599}
        return 200, {"Content-Type": "application/json"}, json.dumps(answer | {"token_type": "Bearer"})

    # The API

    def _api(self, request: requests.PreparedRequest) -> Answer | Exception:
        parts = urlsplit(request.url or "")
        raw_body = request.body.decode() if isinstance(request.body, bytes) else request.body
        seen = Seen(
            request.method or "",
            str(parts.path),
            {key: values[0] for key, values in parse_qs(str(parts.query)).items()},
            json.loads(raw_body) if raw_body else {},
            request.headers,
        )
        self.seen.append(seen)
        self.time_limits.append(vars(request)["req_kwargs"]["timeout"])
        self.before_answer()
        for position, (text, answer) in enumerate(self.planned):
            if text in seen.path:
                del self.planned[position]
                return answer
        for text, answer in self.always.items():
            if text in seen.path:
                return answer
        if not seen.headers.get("Authorization", "").startswith("Bearer access-"):
            return error_answer(401, "Request had invalid authentication credentials.")
        try:
            result = self._route(seen)
        except _Refused as refused:
            return refused.answer
        if isinstance(result, bytes):
            return 200, {"Content-Type": "application/octet-stream"}, result.decode()
        return 200, {"Content-Type": "application/json"}, json.dumps(result)

    def _route(self, seen: Seen) -> Json | bytes:
        version, rest = re.fullmatch(r"/(v4|v4beta)/users/me/(.+)", seen.path).groups()  # type: ignore[union-attr]
        account = {
            "identity": self.identity,
            "profile": self.profile,
            "settings": self.settings,
            "irnProfile": self.irn_profile,
        }
        if rest in account:
            return account[rest]
        if rest == "pairedDevices":
            return self._page(seen, self.devices, "pairedDevices", _page_size(seen, 100))
        found = re.fullmatch(r"dataTypes/([a-z0-9-]+)/dataPoints(?:/([^/:]+))?(?::(\w+))?", rest)
        if found is None:
            raise _Refused(404, "Method not found.")
        type_id, record_id, method = found.groups()
        if (type_id in _BETA) != (version == "v4beta"):
            raise _Refused(400, f"Unknown data type {type_id}.", "INVALID_DATA_TYPE")
        if method == "exportExerciseTcx":
            if seen.params.get("alt") != "media":
                raise _Refused(400, "Use alt=media.")
            if record_id not in self.tcx:
                raise _unknown_record(type_id, record_id)
            return self.tcx[record_id]
        if record_id is not None:
            return self._get(type_id, record_id)
        if method in {"dailyRollUp", "rollUp"} and seen.method == "POST":
            return self._roll_up(type_id, method, seen.body)
        if seen.method == "GET" and method in {None, "reconcile"}:
            return self._list(type_id, method, seen)
        raise _Refused(404, "Method not found.")

    def _get(self, type_id: str, record_id: str) -> Json:
        if type_id not in _WITH_GET:
            raise _Refused(400, "Not supported.", "UNSUPPORTED_DATA_TYPE_ACTION")
        for each in self.records[type_id]:
            if each["name"].endswith(f"/{record_id}"):
                return each
        raise _unknown_record(type_id, record_id)

    def _list(self, type_id: str, method: str | None, seen: Seen) -> Json:
        only_list, only_reconcile = type_id in _ONLY_LIST, type_id == "floors"
        no_records = type_id in _ONLY_ROLLUPS | _ONLY_WRITE
        if no_records or (method and only_list) or (method is None and only_reconcile):
            raise _Refused(400, "Not supported.", "UNSUPPORTED_DATA_TYPE_ACTION")
        kept = [each for each in self.records[type_id] if _matches(type_id, each, seen.params.get("filter"))]
        oldest_first = method == "reconcile" and type_id in _RECONCILED_OLDEST_FIRST
        kept.sort(key=lambda each: _order(type_id, each), reverse=self.newest_first and not oldest_first)

        most = 25 if type_id in _AT_MOST_25 else self.largest_page
        size = _page_size(seen, most)
        if type_id not in _WITH_GET | _SESSIONS and not type_id.startswith("daily-"):
            times = [instant(_order(type_id, each)) for each in kept]
            small_pages = method == "reconcile" and size < min(most, len(kept))
            long_range = method is None and bool(kept) and max(times) - min(times) > timedelta(days=1)
            if small_pages or long_range:
                kept = [each for number, each in enumerate(kept) if number % 3 != 1]
        return self._page(seen, [_as_sent(type_id, method, each) for each in kept], "dataPoints", size)

    @staticmethod
    def _page(seen: Seen, everything: list[Json], key: str, size: int) -> Json:
        others = {name: value for name, value in seen.params.items() if name not in {"pageToken", "pageSize"}}
        start = 0
        if "pageToken" in seen.params:
            start, given = json.loads(seen.params["pageToken"])
            if given != others:
                raise _Refused(400, "The arguments changed between pages.", "INVALID_PAGE_TOKEN")
        page: Json = {key: everything[start : start + size]} if everything else {}
        if start + size < len(everything):
            page["nextPageToken"] = json.dumps([start + size, others])
        return page

    def _roll_up(self, type_id: str, method: str, body: Json) -> Json:
        if type_id not in _WITH_ROLLUPS:
            raise _Refused(400, "Not supported.", "UNSUPPORTED_DATA_TYPE_ACTION")
        value_of = self.rollups.get(type_id)
        if value_of is None:
            return {}
        limit = timedelta(days=14 if type_id in _SHORT_ROLLUPS else 90)
        points = []
        if method == "dailyRollUp":
            start, end = (_from_civil(body["range"][name]) for name in ("start", "end"))
            window, names = timedelta(days=body["windowSizeDays"]), ("civilStartTime", "civilEndTime")
        else:
            start, end = (instant(body["range"][name]) for name in ("startTime", "endTime"))
            window, names = timedelta(seconds=float(body["windowSize"].rstrip("s"))), ("startTime", "endTime")
        if start >= end or end - start > limit:
            raise _Refused(400, f"The range must be positive and at most {limit.days} days.", "INVALID_RANGE")
        at = start
        while at < end:
            until = min(at + window, end)
            value = value_of(at, until)
            if value != NO_WINDOW:
                write = _civil if method == "dailyRollUp" else _stamp
                point: Json = {names[0]: write(at), names[1]: write(until)}
                if value is not None:
                    point[camel(type_id)] = value
                points.append(point)
            at = until
        points.reverse()
        size = int(body.get("pageSize", 10_000))
        first = int(body.get("pageToken", "0"))
        page: Json = {"rollupDataPoints": points[first : first + size]}
        if first + size < len(points):
            page["nextPageToken"] = str(first + size)
        return page


# Records and pages


def _page_size(seen: Seen, most: int) -> int:
    size = int(seen.params.get("pageSize", most))
    if size < 0:
        raise _Refused(400, "pageSize must not be negative.", "INVALID_PAGE_SIZE")
    return min(size or most, most)


def _as_sent(type_id: str, method: str | None, each: Json) -> Json:
    """A record as `list` or `reconcile` returns it. Only types with records of their own have names."""
    sent = {key: value for key, value in each.items() if key != "name"}
    if type_id in _WITH_GET | _SESSIONS:
        sent["name" if method is None else "dataPointName"] = each["name"]
    if method == "reconcile":
        del sent["dataSource"]
    return sent


def _unknown_record(type_id: str, record_id: str) -> _Refused:
    if type_id in _AT_MOST_25 and not record_id.isdigit():
        return _Refused(400, "Invalid data point name.", "INVALID_DATA_POINT_NAME")
    if type_id in _AT_MOST_25 - {"exercise"} and record_id == "0":
        return _Refused(400, "Request contains an invalid argument.", "INVALID_ARGUMENT")
    return _Refused(404, "Data point not found.", "RESOURCE_NOT_FOUND")


# Filters


def _from_civil(value: Json) -> datetime:
    return datetime(**value["date"], **value.get("time", {}))


def _local(value: Json, time: str, offset: str) -> datetime:
    shift = timedelta(seconds=float(value.get(offset, "0s").rstrip("s")))
    return (instant(value[time]) + shift).replace(tzinfo=None)


def _order(type_id: str, each: Json) -> str:
    value = each[camel(type_id)]
    if "interval" in value:
        return str(value["interval"]["startTime"])
    if "sampleTime" in value:
        return str(value["sampleTime"]["physicalTime"])
    if "date" in value:
        return "{year:04}-{month:02}-{day:02}".format(**value["date"])
    return ""


def _matches(type_id: str, each: Json, text: str | None) -> bool:
    if text is None:
        return True
    return all(_term(type_id, each, term) for term in text.split(" AND "))


def _term(type_id: str, each: Json, term: str) -> bool:
    found = re.fullmatch(r'([a-z0-9_.]+) (>=|<) "([^"]+)"', term)
    if found is None:
        raise _Refused(400, f"Cannot parse the filter: {term}", "INVALID_FILTER")
    path, operator, literal = found.groups()
    prefix, _, name = path.partition(".")
    if prefix != snake(type_id):
        raise _Refused(400, f"Unknown field {path}.", "INVALID_FILTER")
    value = each[camel(type_id)]
    if type_id == "electrocardiogram":
        allowed = {"interval.start_time": lambda: instant(value["interval"]["startTime"])}
        if operator != ">=":
            raise _Refused(400, "Only >= is supported.", "INVALID_FILTER")
    elif type_id == "sleep":
        allowed = {"interval.civil_end_time": lambda: _local(value["interval"], "endTime", "endUtcOffset")}
    elif "interval" in value:
        allowed = {
            "interval.civil_start_time": lambda: _local(value["interval"], "startTime", "startUtcOffset")
        }
    elif "sampleTime" in value:
        allowed = {"sample_time.civil_time": lambda: _local(value["sampleTime"], "physicalTime", "utcOffset")}
    elif "date" in value:
        allowed = {"date": lambda: datetime(**value["date"])}
    else:
        allowed = {}
    if name not in allowed:
        raise _Refused(400, f"Filtering on {path} is not supported.", "INVALID_FILTER")
    pattern = r"\d{4}-\d\d-\d\d" if name == "date" else r"\d{4}-\d\d-\d\d(T\d\d:\d\d:\d\d)?"
    if name == "interval.start_time":
        pattern = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"
    if re.fullmatch(pattern, literal) is None:
        raise _Refused(400, f"Cannot parse the time {literal}.", "INVALID_FILTER")
    actual, bound = allowed[name](), instant(literal)
    return actual >= bound if operator == ">=" else actual < bound
