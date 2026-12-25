"""The tool with one row per window of minutes: `get_intraday`."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from .. import catalog
from ..catalog import DataType
from ..config import MAX_INTRADAY_DAYS
from ..errors import InputError
from ..results import Json, encode
from ..runtime import Call
from ..shapes import rollup_row
from ..shaping import View
from ..times import parse_instant
from ..zone import zone_from_argument

#: The lengths of a window that can be asked for, in minutes.
WINDOWS = (1, 5, 15, 30, 60)


def get_intraday(
    call: Call,
    data_type: str,
    start: str | None,
    end: str | None,
    window_minutes: int,
    timezone: str | None,
) -> str:
    kind = catalog.find(data_type)
    catalog.require_tool(kind, "get_intraday")
    if timezone is not None:
        call.use_zone(zone_from_argument(timezone))
    zone = call.zone()
    span = call.span(
        start,
        end,
        names=("start", "end"),
        times_allowed=True,
        default_days=1,
        longest_days=MAX_INTRADAY_DAYS,
    )
    first, last = span.to_instants(zone.tz)
    if first >= call.now:
        now = call.now.astimezone(zone.tz).replace(microsecond=0)
        raise InputError(f"The range has not begun yet: it is {now.isoformat()} in the zone {zone.name}.")
    last = min(last, call.now)

    view = call.view(fill=True)
    windows = [minutes for minutes in WINDOWS if minutes >= window_minutes]
    fitting = [minutes for minutes in windows if _count(first, last, minutes) <= call.limits.rows]
    for used in fitting or windows[-1:]:
        rows = _fetch(call, kind, first, last, used, view)
        if sum(len(encode(each)) + 1 for each in rows) <= call.limits.room(call.meta):
            break
    call.meta["window_minutes"] = used
    if used != window_minutes:
        call.warn(f"Windows of {used} minutes were used, because shorter ones do not fit into one result.")
    without_data = _count(first, last, used) - len(rows)
    if without_data > 0:
        call.meta["windows_without_data"] = without_data
    if kind.is_beta:
        call.warn(catalog.BETA_WARNING)
    return call.finish(call.newest_that_fit(rows, lambda each: str(each["start"])))


def _count(first: datetime, last: datetime, minutes: int) -> int:
    """How many windows a range has. The last one can be shorter than the others."""
    return -((first - last) // timedelta(minutes=minutes))


def _fetch(
    call: Call, kind: DataType, first: datetime, last: datetime, minutes: int, view: View
) -> list[Json]:
    """The windows for which Google has data, oldest first."""

    def has_data(point: dict[str, Any]) -> bool:
        return point.get(kind.response_key) is not None

    points = filter(has_data, call.client.rollup(kind, first, last, timedelta(minutes=minutes)))
    rows = []
    for point in sorted(points, key=lambda point: parse_instant(point["startTime"])):
        row = {"start": view.local(point["startTime"], None), **rollup_row(kind, point, view)}
        if parse_instant(point["startTime"]) + timedelta(minutes=minutes) > last:
            row["partial"] = True  # a shorter window has lower sums, which is not a drop in activity
        rows.append(row)
    return rows
