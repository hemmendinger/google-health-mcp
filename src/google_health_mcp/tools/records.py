"""The tools that return single records: `get_data_points`, `get_sleep` and `get_exercises`."""

from __future__ import annotations

import zlib
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Self

from .. import catalog
from ..catalog import DataType, Op, Shape, TimeFilter
from ..errors import ApiError, DeadlineError, InputError
from ..filters import from_instant_filter, span_filter
from ..results import Json, count_that_fit, first_that_fits
from ..runtime import Call
from ..shapes import record_row, record_time
from ..times import Span

_LONG_AGO = datetime.min.replace(tzinfo=UTC) + timedelta(days=2)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)
_ONE_DAY = timedelta(days=1)

_OTHER_CALL = (
    "page_token does not belong to this call. Leave all other arguments as they were in the call it came "
    "from, or leave page_token out to begin again with the newest records."
)


# One page of records of any type


@dataclass(frozen=True, slots=True)
class _Place:
    """A record's place in what Google returns. The next page begins after the last record of this one.

    Our pages are smaller than Google's, because Google leaves records out when it is asked for small ones.
    The place is told by the record's time, so newer records that arrive between two calls move nothing.
    """

    google_token: str | None
    """Of the page of Google's that has the record."""
    time: datetime
    number: int
    """Counts the records of that page that have exactly this time."""

    @classmethod
    def read(cls, page_token: str, arguments: str) -> Self:
        try:
            given, number, time, google_token = page_token.split(".", 3)
            place = cls(google_token or None, _EPOCH + int(time) * _MICROSECOND, int(number))
        except (ValueError, OverflowError) as error:
            raise InputError(_OTHER_CALL) from error
        if given != arguments:
            raise InputError(_OTHER_CALL)
        return place

    def write(self, arguments: str) -> str:
        """As a page token. `arguments` stands for those that must be the same in the next call."""
        time = (self.time - _EPOCH) // _MICROSECOND
        return f"{arguments}.{self.number}.{time}.{self.google_token or ''}"

    def follows(self, other: _Place) -> bool:
        """Whether this record comes after the other one, so further back in time."""
        if self.google_token != other.google_token:
            return True  # Google's pages are only read onwards
        return (self.time, -self.number) < (other.time, -other.number)


def get_data_points(
    call: Call,
    data_type: str,
    start: str | None,
    end: str | None,
    raw: bool,
    page_size: int,
    page_token: str | None,
) -> str:
    kind = catalog.find(data_type)
    catalog.require_tool(kind, "get_data_points")
    as_uploaded = raw or Op.RECONCILE not in kind.ops
    if as_uploaded and Op.LIST not in kind.ops:
        raise InputError(f"Google does not offer the uploaded records of '{kind.id}'. Leave out raw.")
    span = _range(call, kind, start, end)
    has_ids = kind.shape not in {Shape.INTERVAL, Shape.SAMPLE} or Op.GET in kind.ops
    if as_uploaded and not has_ids and span is not None and span.length > _ONE_DAY:
        raise InputError(
            f"Uploaded records of '{kind.id}' can only be read for one day at a time, because Google leaves "
            "some of them out of longer ranges. Set start and end to the same day."
        )
    call.meta["records"] = "as uploaded, can overlap" if as_uploaded else "duplicates removed"

    arguments = f"{zlib.crc32(repr((kind.id, as_uploaded, span)).encode()):08x}"
    after = None if page_token is None else _Place.read(page_token, arguments)
    most = min(page_size, call.limits.rows)
    found, more = _read_after(call, kind, span, after, most, as_uploaded=as_uploaded)
    view = call.view(source=raw)
    rows = [record_row(kind, record, view) for record, _ in found[:most]]
    call.note_view(view)
    if kind.is_beta:
        call.warn(catalog.BETA_WARNING)
    if not rows and kind.note is not None:
        call.warn(kind.note)

    fitting = count_that_fit(rows, call.limits, call.meta)
    if rows and not fitting:
        raise InputError(
            f"The next record alone is longer than the {call.limits.chars:,} characters one result can hold. "
            "Raise max_chars in config.toml."
        )
    rows = rows[:fitting]
    more = more or fitting < len(found)
    call.meta["next_page_token"] = found[fitting - 1][1].write(arguments) if more else None
    if kind.time_filter is not TimeFilter.NONE:
        rows.reverse()
    return call.finish(rows)


def _range(call: Call, kind: DataType, start: str | None, end: str | None) -> Span | None:
    if kind.time_filter is TimeFilter.NONE:
        if start is not None or end is not None:
            raise InputError(f"'{kind.id}' has no dates, so start and end cannot be used with it.")
        call.meta["range"] = None
        return None
    span = call.span(start, end, names=("start", "end"), times_allowed=True)
    if kind.shape is Shape.DAILY:
        span = span.as_days()
        call.meta["range"] = span.describe()
    call.zone_if_possible()
    return span


def _read_after(
    call: Call, kind: DataType, span: Span | None, after: _Place | None, enough: int, *, as_uploaded: bool
) -> tuple[list[tuple[Json, _Place]], bool]:
    """The records after a place, newest first, until there are enough, and whether there can be more."""
    text, last = None, None
    if span is not None and kind.time_filter is TimeFilter.PHYSICAL_START:
        # Google can filter these from an instant on only, so later records are dropped here.
        first, last = span.to_instants(call.zone().tz)
        text = from_instant_filter(kind, first)
    elif span is not None:
        text = span_filter(kind, span)
    fetch = call.client.list_records if as_uploaded else call.client.reconcile

    found: list[tuple[Json, _Place]] = []
    given = token = None if after is None else after.google_token
    oldest_first = False
    while True:
        try:
            page = fetch(kind, filter=text, page_token=token)
        except ApiError as error:
            if error.status == 400 and token is not None and token == given:
                raise InputError(_OTHER_CALL) from error
            raise
        if oldest_first and page.records:
            raise InputError(
                f"This range has too many records of '{kind.id}' to begin with the newest. Ask for a shorter "
                "one."
            )
        records = [(_sort_key(kind, record), record) for record in page.records]
        oldest_first = oldest_first or (len(records) > 1 and records[0][0] < records[-1][0])
        records.sort(key=lambda each: each[0], reverse=True)
        numbers: Counter[datetime] = Counter()
        for time, record in records:
            numbers[time] += 1
            place = _Place(token, time, numbers[time])
            if (after is None or place.follows(after)) and (last is None or time < last):
                found.append((record, place))
        token = page.next_token
        if token is None or (len(found) >= enough and not oldest_first):
            return found, token is not None


def _sort_key(kind: DataType, record: Json) -> datetime:
    time = record_time(kind, record)
    if time is None:
        return _LONG_AGO
    if isinstance(time, datetime):
        return time
    return datetime(time.year, time.month, time.day, tzinfo=UTC)


# All sessions of a range of days


def get_sleep(call: Call, start_date: str | None, end_date: str | None, include_details: bool) -> str:
    return _sessions(call, "sleep", start_date, end_date, include_details, lambda row: str(row["wake_date"]))


def get_exercises(call: Call, start_date: str | None, end_date: str | None, include_details: bool) -> str:
    return _sessions(
        call, "exercise", start_date, end_date, include_details, lambda row: str(row["start"])[:10]
    )


def _sessions(
    call: Call,
    type_id: str,
    start_date: str | None,
    end_date: str | None,
    include_details: bool,
    day_of: Callable[[Json], str],
) -> str:
    """Every session of the range, or those of the newest whole days when there is no room for all."""
    kind = catalog.BY_ID[type_id]
    span = call.span(start_date, end_date)
    call.zone_if_possible()
    view = call.view(full=include_details)
    fetched: list[tuple[datetime, Json]] = []
    newest_first = True
    token: str | None = None
    while True:
        try:
            page = call.client.reconcile(kind, filter=span_filter(kind, span), page_token=token)
        except DeadlineError:
            fetched = _without_oldest_day(fetched, day_of) if newest_first else []
            if not fetched:
                raise
            why = "Google Health was too slow to answer everything in time."
            call.note_cut(day_of(fetched[0][1]), why)
            break
        for record in page.records:
            time = _sort_key(kind, record)
            newest_first = newest_first and (not fetched or time <= fetched[-1][0])
            fetched.append((time, record_row(kind, record, view)))
        token = page.next_token
        if token is None:
            break
        # Google does not document the order of these records. Only when they come newest first does a full
        # result mean that every further page is older than what is kept.
        if newest_first and first_that_fits(_oldest_first(fetched), day_of, call.limits, call.meta) > 0:
            break
    rows = call.newest_that_fit(_oldest_first(fetched), day_of)
    call.note_view(view)
    return call.finish(rows)


def _oldest_first(fetched: list[tuple[datetime, Json]]) -> list[Json]:
    return [row for _, row in sorted(fetched, key=lambda pair: pair[0])]


def _without_oldest_day(
    fetched: list[tuple[datetime, Json]], day_of: Callable[[Json], str]
) -> list[tuple[datetime, Json]]:
    """Leave out the oldest day fetched so far, because the rest of it may be on the next page."""
    if not fetched:
        return []
    ordered = sorted(fetched, key=lambda pair: pair[0])
    oldest = day_of(ordered[0][1])
    return [(time, row) for time, row in ordered if day_of(row) != oldest]
