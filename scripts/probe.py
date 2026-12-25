"""Asks Google for a little of every kind of data and reports where this server's tables are wrong.

    uv run python scripts/probe.py                    everything; takes about five minutes
    uv run python scripts/probe.py --type sleep       one data type; can be repeated
    uv run python scripts/probe.py --outline sleep    the structure of the records, without their values
    uv run python scripts/probe.py --write-snapshot   accept Google's current API description

It uses the sign-in of this computer and only reads, at most two requests a second. It prints counts, sizes
and field names, but no value of a record, so its output can be shown to others. Google's error messages are
part of it; ids are taken out of them.

Every line under "Differences" means that `catalog.py`, `shapes.py` or `scopes.py` needs a change.
"""

from __future__ import annotations

import argparse
import functools
import itertools
import json
import math
import re
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from google_health_mcp import drift
from google_health_mcp.catalog import CATALOG, DataType, Op, TimeFilter, find
from google_health_mcp.client import Deadline, HealthClient
from google_health_mcp.config import CALL_SECONDS, state_folder
from google_health_mcp.errors import ApiError, BetaUnavailableError, HealthError, NotFoundError, ScopeError
from google_health_mcp.filters import from_instant_filter, span_filter
from google_health_mcp.google_errors import UNSUPPORTED_ACTION
from google_health_mcp.results import encode
from google_health_mcp.runtime import Call, Runtime
from google_health_mcp.shapes import ACCOUNT_SHAPES, SHAPES, record_id, record_row, record_time, rollup_row
from google_health_mcp.shaping import Part, View, write_parts
from google_health_mcp.times import Span
from google_health_mcp.zone import zone_from_google

Json = dict[str, Any]

DAYS = 30
SECONDS_BETWEEN_REQUESTS = 0.5
RECORD_OPS = (Op.LIST, Op.RECONCILE)
ROLLUP_OPS = (Op.ROLL_UP, Op.DAILY_ROLL_UP)
#: A well-formed id that no record has.
MADE_UP_ID = "0"
#: Quantities that single records and daily totals both have, with the field in each.
ADDS_UP = {"steps": ("count", "countSum"), "distance": ("millimeters", "millimetersSum")}


@dataclass(frozen=True)
class Outcome:
    """What came back from one request."""

    label: str
    records: list[Json] = field(default_factory=list)
    detail: str = ""

    @property
    def worked(self) -> bool:
        return self.label in {"ok", "empty"}


#: The user and the record in the names that Google uses, and every long number.
_IDS = re.compile(r"(?<=users/)(?!me\b)[^/\s]+|(?<=dataPoints/)[^\s:,;\"']+|\d{6,}")


def for_others(message: str) -> str:
    """An error message without what it can say about the owner: ids, and where this server is installed."""
    return _IDS.sub("<id>", message.partition(" To sign in, run")[0])


def label_of(error: HealthError) -> str:
    """One word for the failure of one request."""
    if isinstance(error, ApiError) and UNSUPPORTED_ACTION in error.reasons:
        return "unsupported"
    if isinstance(error, BetaUnavailableError):
        return "beta-unavailable"
    if isinstance(error, NotFoundError):
        return "not-found"
    if isinstance(error, ScopeError) or (isinstance(error, ApiError) and error.status == 403):
        return "denied"
    if isinstance(error, ApiError) and error.status == 400:
        return "rejected"
    return "failed"


class Probe:
    """One run. What does not agree with this server's tables is collected in `differences`."""

    def __init__(
        self,
        folder: Path,
        *,
        say: Callable[[str], None] = print,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._say = say
        self._sleep = sleep
        self._runtime = Runtime(folder, now=now, sleep=self._pause_before_retry)
        self._retries = 0
        self.differences: list[str] = []
        self.confirmed: list[str] = []
        """Types with a real record that agreed with the tables."""

    def report(self) -> int:
        """Print the summary. Returns the exit code of the script: 0 when nothing differs."""
        if self.confirmed:
            self._say(f"\nSeen with real data; can be marked verified: {', '.join(self.confirmed)}")
        self._say(f"\nRequests that Google asked to repeat later: {self._retries}")
        self._say(f"Differences: {len(self.differences)}")
        for line in self.differences:
            self._say(f"  - {line}")
        return 1 if self.differences else 0

    # What is probed

    def account(self) -> None:
        """The methods that do not belong to a data type."""
        self._say("The account")
        self._say(f"  Identity: {self._ask(lambda client: [client.identity()]).label}")
        methods: dict[str, Callable[[HealthClient], list[Json]]] = {
            "Settings": lambda client: [client.settings()],
            "Profile": lambda client: [client.profile()],
            "IrnProfile": lambda client: [client.irn_profile()],
            "PairedDevice": lambda client: client.paired_devices(),
        }
        for schema, request in methods.items():
            outcome = self._ask(request)
            self._say(f"  {schema}: {outcome.label} {outcome.detail}".rstrip())
            if not outcome.worked:
                self._differs(f"{schema} cannot be read: {outcome.detail}")
            for reply in outcome.records:
                parts = ACCOUNT_SHAPES[schema]
                self._check_shape(schema, reply, parts, functools.partial(write_parts, parts, reply))
                if schema == "Settings":
                    zone = zone_from_google(reply)
                    self._say(f"    time zone: {'not usable' if zone is None else zone.source}")

    def data_type(self, kind: DataType) -> None:
        """Every operation of one data type, also those that this server's table does not have."""
        differences_before = len(self.differences)
        found = {op: self._records(kind, op) for op in RECORD_OPS}
        ids = {op: record_id(outcome.records[0]) for op, outcome in found.items() if outcome.records}
        known_id = next((each for each in ids.values() if each), None)
        found[Op.GET] = self._get(kind, known_id or MADE_UP_ID)
        found |= {op: self._rollup(kind, op) for op in ROLLUP_OPS}

        for op, outcome in found.items():
            nothing_to_get = op is Op.GET and known_id is None and outcome.label != "unsupported"
            if outcome.worked != (op in kind.ops) and not nothing_to_get:
                expected = "should work" if op in kind.ops else "is not in the table"
                self._differs(
                    f"{kind.id} {op}: {outcome.label}, but it {expected}. {outcome.detail}".rstrip()
                )
        shown = "  ".join(f"{op}={outcome.label}" for op, outcome in found.items())
        self._say(f"{kind.id}: {shown}{_size_and_order(kind, found)}")

        values = 0
        for op, outcome in found.items():
            for record in outcome.records:
                if record.get(kind.response_key) is not None:
                    values += 1
                    self._check_record(kind, op, record)
                elif op not in ROLLUP_OPS:
                    self._differs(f"{kind.id}: a record has no '{kind.response_key}'.")
        self._check_ids(kind, ids)
        if kind.id in ADDS_UP:
            self._check_sum(kind)
        if kind.id == "exercise":
            for op, each in ids.items():
                self._route(f"the newest {op} record", each or MADE_UP_ID)
            self._route("a made-up id", MADE_UP_ID)
        if values and len(self.differences) == differences_before and not kind.verified:
            self.confirmed.append(kind.id)

    def outline(self, kind: DataType) -> None:
        """Print the structure of the records of each operation, with a description for every value."""
        for op in (*RECORD_OPS, *ROLLUP_OPS):
            if op in kind.ops:
                outcome = self._rollup(kind, op) if op in ROLLUP_OPS else self._records(kind, op)
                self._say(f"{kind.id} {op}: {outcome.label} {outcome.detail}".rstrip())
                if outcome.records:
                    self._say(json.dumps(describe(outcome.records)[0], indent=2))

    # Requests

    def _ask(self, request: Callable[[HealthClient], list[Json]]) -> Outcome:
        """Send one request. A problem that would stop every other request as well is raised."""
        self._sleep(SECONDS_BETWEEN_REQUESTS)
        try:
            with self._call() as call:
                records = request(call.client)
        except HealthError as error:
            if error.fails_every_source:
                raise
            return Outcome(label_of(error), detail=for_others(str(error)))
        return Outcome("ok" if records else "empty", records)

    def _call(self) -> Call:
        return Call(self._runtime, self._runtime.settings.read())

    def _pause_before_retry(self, seconds: float) -> None:
        self._retries += 1
        self._sleep(seconds)

    def _records(self, kind: DataType, op: Op) -> Outcome:
        """Google's first page of the last weeks."""
        with self._call() as call:
            today, zone = call.today(), call.zone()
        span = Span.of_days(today - timedelta(days=DAYS - 1), today)
        if kind.time_filter is TimeFilter.NONE:
            text = None
        elif kind.time_filter is TimeFilter.PHYSICAL_START:
            text = from_instant_filter(kind, span.to_instants(zone.tz)[0])
        else:
            text = span_filter(kind, span)

        def request(client: HealthClient) -> list[Json]:
            fetch = client.reconcile if op is Op.RECONCILE else client.list_records
            return fetch(kind, filter=text).records

        return self._ask(request)

    def _rollup(self, kind: DataType, op: Op) -> Outcome:
        """The values of yesterday."""
        with self._call() as call:
            day, zone = call.today() - timedelta(days=1), call.zone()
        start, end = Span.of_days(day, day).to_instants(zone.tz)

        def request(client: HealthClient) -> list[Json]:
            if op is Op.ROLL_UP:
                return client.rollup(kind, start, end, timedelta(hours=1))
            return [point for chunk in client.daily_rollup(kind, day, day) for point in chunk.points]

        return self._ask(request)

    def _get(self, kind: DataType, wanted: str) -> Outcome:
        return self._ask(lambda client: [client.get_record(kind, wanted)])

    # Checks

    def _check_ids(self, kind: DataType, ids: dict[Op, str | None]) -> None:
        """Whether `get` takes the ids of both kinds of records, and what it says about an unknown one."""
        if Op.GET not in kind.ops:
            return
        for op, each in ids.items():
            if each and not self._get(kind, each).worked:
                self._differs(f"{kind.id}: get does not accept the id of a {op} record.")
        unknown = self._get(kind, MADE_UP_ID)
        if unknown.label not in {"not-found", "beta-unavailable"}:
            self._differs(f"{kind.id}: get answers an unknown id with {unknown.label}. {unknown.detail}")

    def _check_sum(self, kind: DataType) -> None:
        """Whether the records of a week add up to its daily totals.

        Google leaves records out of some answers without saying so. `HealthClient.reconcile` asks in the one
        way that was found to be complete, and nothing in Google's documentation promises that it stays so.
        """
        with self._call() as call:
            last = call.today() - timedelta(days=1)
        first = last - timedelta(days=6)

        def records(client: HealthClient) -> list[Json]:
            text = span_filter(kind, Span.of_days(first, last))
            page = client.reconcile(kind, filter=text)
            found = page.records
            while page.next_token is not None:
                page = client.reconcile(kind, filter=text, page_token=page.next_token)
                found += page.records
            return found

        def totals(client: HealthClient) -> list[Json]:
            return [point for chunk in client.daily_rollup(kind, first, last) for point in chunk.points]

        def total(outcome: Outcome, key: str) -> float:
            return sum(float((each.get(kind.response_key) or {}).get(key, 0)) for each in outcome.records)

        single, daily = self._ask(records), self._ask(totals)
        key, daily_key = ADDS_UP[kind.id]
        both_worked = single.worked and daily.worked
        if both_worked and not math.isclose(total(single, key), total(daily, daily_key), rel_tol=0.001):
            self._differs(f"{kind.id}: the records of a week do not add up to its daily totals.")

    def _route(self, about: str, wanted: str) -> None:
        sizes: list[int] = []

        def request(client: HealthClient) -> list[Json]:
            sizes.append(len(client.exercise_tcx(wanted)))
            return [{}]

        outcome = self._ask(request)
        size = f"{sizes[0]:,} bytes" if sizes else ""
        self._say(f"    route of {about}: {outcome.label} {size}{outcome.detail}".rstrip())

    def _check_record(self, kind: DataType, op: Op, record: Json) -> None:
        shape, value = SHAPES[kind.id], record[kind.response_key]
        if op in ROLLUP_OPS:
            write = functools.partial(rollup_row, kind, record)
            self._check_shape(f"{kind.id} (rollup)", value, shape.rollup, write)
        else:
            self._check_shape(kind.id, value, shape.record, functools.partial(record_row, kind, record))

    def _check_shape(
        self, name: str, value: Json, parts: Sequence[Part], write: Callable[[View], Json]
    ) -> None:
        """Whether this server knows every field of a value and can turn it into a row."""
        declared = {path for part in parts for path in part.paths()}
        for path in sorted(set(unknown_paths(value, declared))):
            self._differs(f"{name}: Google sent the unknown field {path}.")
        try:
            write(View(full=True, source=True))
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            # The message of the exception could quote a value.
            self._differs(f"{name}: cannot be shaped ({type(error).__name__}). Compare with --outline.")

    def _differs(self, text: str) -> None:
        if text not in self.differences:
            self.differences.append(text)


def _size_and_order(kind: DataType, found: dict[Op, Outcome]) -> str:
    """The size of the longest record, and the order, which Google documents for `list` only."""
    text = ""
    sizes = [len(encode(record)) for outcome in found.values() for record in outcome.records]
    if sizes:
        text += f"  longest={max(sizes):,} characters"
    times = [str(record_time(kind, record) or "") for record in found[Op.RECONCILE].records]
    if times and times[0] != times[-1]:
        text += f"  reconcile gives the {'newest' if times[0] > times[-1] else 'OLDEST'} first"
    return text


def unknown_paths(value: Json, declared: set[str]) -> Iterator[str]:
    """The fields of a value that are not declared, as dotted paths in the form of `Part.paths`."""

    def walk(each: Any, path: str) -> Iterator[str]:
        if path in declared:
            return
        if isinstance(each, list) and not path.endswith("[]"):
            for inner in each:
                yield from walk(inner, f"{path}[]")
        elif isinstance(each, dict) and any(known.startswith(f"{path}.") for known in declared):
            for key, inner in each.items():
                yield from walk(inner, f"{path}.{key}")
        else:
            yield path

    for key, inner in value.items():
        yield from walk(inner, key)


_FORMS = {
    "<time>": re.compile(r"\d{4}-\d\d-\d\dT.*"),
    "<duration>": re.compile(r"-?\d+(\.\d+)?s"),
    "<whole number as text>": re.compile(r"-?\d+"),
    "<NAME>": re.compile(r"[A-Z][A-Z0-9_]+"),
}


def describe(value: Any) -> Any:
    """The structure of a JSON value. The objects in a list are described together, as one."""
    if isinstance(value, dict):
        return {key: describe(inner) for key, inner in value.items()}
    if isinstance(value, list):
        kinds = [describe(inner) for inner in value]
        if kinds and all(isinstance(each, dict) for each in kinds):
            return [dict(itertools.chain.from_iterable(each.items() for each in kinds))]
        return kinds[:1]
    if isinstance(value, str):
        return next((name for name, form in _FORMS.items() if form.fullmatch(value)), "<text>")
    return f"<{type(value).__name__}>"


def write_snapshot(path: Path) -> None:
    """Replace the file that the check for API changes compares with."""
    snapshot = drift.make_snapshot(drift.fetch_documents(Deadline(CALL_SECONDS)))
    path.write_text(json.dumps(snapshot, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(
        f"Wrote {path.name} for revision {snapshot['revision']}. Now set CHECKED_REVISION in catalog.py to "
        "it and run the tests: they name every field that shapes.py does not know."
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compare this server's tables with the real Google Health API."
    )
    parser.add_argument(
        "--type", action="append", metavar="TYPE", help="only this data type; can be repeated"
    )
    parser.add_argument("--outline", metavar="TYPE", help="the structure of its records, without the values")
    parser.add_argument(
        "--write-snapshot", action="store_true", help="accept Google's current API description"
    )
    options = parser.parse_args()
    try:
        if options.write_snapshot:
            write_snapshot(Path(drift.__file__).with_name("schema_snapshot.json"))
            return 0
        probe = Probe(state_folder())
        if options.outline:
            probe.outline(find(options.outline))
            return 0
        kinds = [find(each) for each in options.type] if options.type else CATALOG
        print(f"Probe of {datetime.now(UTC):%Y-%m-%d}\n")
        if not options.type:
            changes = drift.compare(drift.fetch_documents(Deadline(CALL_SECONDS)), drift.load_snapshot())
            probe.differences += [f"API description: {change}" for change in changes]
            probe.account()
        for kind in kinds:
            probe.data_type(kind)
        return probe.report()
    except HealthError as error:
        print(f"The probe stopped: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
