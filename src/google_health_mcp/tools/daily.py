"""The tools with one row per day: `get_daily_summary` and `get_daily_rollup`."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from .. import catalog
from ..catalog import DataType, Op
from ..config import MAX_DAILY_DAYS
from ..errors import DeadlineError, HealthError, InputError
from ..filters import span_filter
from ..results import Json
from ..runtime import Call
from ..shapes import record_row, rollup_row
from ..shaping import View, calendar_day
from ..times import Span

#: The columns of `get_daily_summary`. Each is the key of the same name in the rows of this data type.
COLUMNS: dict[str, str] = {
    "steps": "steps",
    "distance_m": "distance",
    "floors": "floors",
    "total_kcal": "total-calories",
    "active_zone_minutes": "active-zone-minutes",
    "resting_hr_bpm": "daily-resting-heart-rate",
    "hrv_ms": "daily-heart-rate-variability",
    "spo2_pct": "daily-oxygen-saturation",
    "breaths_per_min": "daily-respiratory-rate",
}


def get_daily_summary(
    call: Call, start_date: str | None, end_date: str | None, metrics: Sequence[str] | None
) -> str:
    columns = list(COLUMNS) if metrics is None else list(dict.fromkeys(metrics))
    if not columns:
        raise InputError(f"metrics must name at least one of: {', '.join(COLUMNS)}.")
    span = call.span(start_date, end_date, longest_days=MAX_DAILY_DAYS)
    by_day: dict[date, Json] = {day: dict.fromkeys(columns) for day in span.days()}
    failures: dict[str, HealthError] = {}
    for column in columns:
        try:
            values = _values_by_day(call, catalog.BY_ID[COLUMNS[column]], span)
        except HealthError as error:
            if error.fails_every_source:
                raise
            failures[column] = error
            continue
        for day in by_day.keys() & values.keys():
            by_day[day][column] = values[day].get(column)
    if len(failures) == len(columns):
        raise failures[columns[0]]
    if failures:
        call.meta["errors"] = {column: str(error) for column, error in failures.items()}
    return _finish(call, by_day)


def get_daily_rollup(call: Call, data_type: str, start_date: str | None, end_date: str | None) -> str:
    kind = catalog.find(data_type)
    catalog.require_tool(kind, "get_daily_rollup")
    span = call.span(start_date, end_date, longest_days=MAX_DAILY_DAYS)
    view = call.view(fill=True)
    found: dict[date, Json] = {}
    complete_from: date | None = None
    try:
        for chunk in call.client.daily_rollup(kind, span.first_day, span.last_day):
            found |= _rollups_by_day(kind, chunk.points, view)
            complete_from = chunk.first
    except DeadlineError:
        if complete_from is None:
            raise
        call.note_cut(complete_from.isoformat(), "Google Health was too slow to answer everything in time.")
        span = Span.of_days(complete_from, span.last_day)
    if kind.is_beta:
        call.warn(catalog.BETA_WARNING)
    nothing = rollup_row(kind, None, view)
    return _finish(call, {day: found.get(day, nothing) for day in span.days()})


def _values_by_day(call: Call, kind: DataType, span: Span) -> dict[date, Json]:
    """The rows of one data type by date, from its daily rollup or from its one record per day."""
    view = call.view(fill=True)
    found: dict[date, Json] = {}
    if Op.DAILY_ROLL_UP in kind.ops:
        for chunk in call.client.daily_rollup(kind, span.first_day, span.last_day):
            found |= _rollups_by_day(kind, chunk.points, view)
        return found
    token: str | None = None
    while True:
        page = call.client.reconcile(kind, filter=span_filter(kind, span), page_token=token)
        for record in page.records:
            shaped = record_row(kind, record, view)
            found[date.fromisoformat(shaped["date"])] = shaped
        token = page.next_token
        if token is None:
            return found


def _rollups_by_day(kind: DataType, points: Sequence[Json], view: View) -> dict[date, Json]:
    return {
        date.fromisoformat(calendar_day(point["civilStartTime"]["date"])): rollup_row(kind, point, view)
        for point in points
    }


def _finish(call: Call, by_day: dict[date, Json]) -> str:
    """One row per day, oldest first. Days that have not begun yet are left out unless they have data."""
    zone = call.zone_if_possible()
    today = None if zone is None else zone.today(call.now)
    rows = []
    for day, values in sorted(by_day.items()):
        if today is not None and day > today and all(value is None for value in values.values()):
            continue
        row = {"date": day.isoformat(), **values}
        if day == today:
            row["partial"] = True
        rows.append(row)
    return call.finish(call.newest_that_fit(rows, lambda row: str(row["date"])))
