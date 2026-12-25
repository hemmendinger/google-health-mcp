"""The tools for one record in full: `get_record_details` and `get_exercise_route`."""

from __future__ import annotations

from datetime import datetime, timedelta

from .. import catalog, tcx
from ..catalog import DataType, Op, TimeFilter
from ..errors import ApiError, InputError, NotFoundError
from ..filters import from_instant_filter, span_filter
from ..results import Json, cut_slice, encode
from ..runtime import Call
from ..shapes import SLICED_KEYS, record_id, record_row
from ..times import Span, read_instant


def get_record_details(
    call: Call, data_type: str, wanted_id: str, record_start: str | None, offset: int
) -> str:
    kind = catalog.find(data_type)
    catalog.require_tool(kind, "get_record_details")
    if Op.GET in kind.ops:
        record = call.client.get_record(kind, wanted_id)
    elif record_start is None:
        raise InputError(
            f"'{kind.id}' records are looked up by time, so record_start is needed as well: the `start` of "
            "the row that has this id, exactly as it was returned."
        )
    else:
        record = _search(call, kind, wanted_id, read_instant("record_start", record_start))
        call.zone_if_possible()  # these records can lack an offset of their own

    view = call.view(full=True, source=True)
    row = record_row(kind, record, view)
    call.note_view(view)
    if kind.is_beta:
        call.warn(catalog.BETA_WARNING)
    return call.finish([_slice(call, kind, row, offset)])


def _search(call: Call, kind: DataType, wanted_id: str, started: datetime) -> Json:
    """Find a record of a type that Google can only list."""
    if kind.time_filter is TimeFilter.PHYSICAL_START:
        text = from_instant_filter(kind, started)
    else:
        # The filter works on the wearer's own clock, which can be up to a day away from UTC.
        day = started.date()
        text = span_filter(kind, Span.of_days(day - timedelta(days=1), day + timedelta(days=1)))
    token: str | None = None
    while True:
        page = call.client.list_records(kind, filter=text, page_token=token)
        for record in page.records:
            if record_id(record) == wanted_id:
                return record
        token = page.next_token
        if token is None:
            raise NotFoundError(
                "Record not found: Google has no record with this id at this time.", status=404
            )


def _slice(call: Call, kind: DataType, row: Json, offset: int) -> Json:
    """The record as it is when it fits, otherwise with a part of its longest list."""
    key = SLICED_KEYS.get(kind.id)
    if key is None and (offset > 0 or len(encode(row)) > call.limits.room(call.meta)):
        key = _longest_list(row)
    if key is not None:
        return cut_slice(row, key, offset, call.limits, call.meta)
    if offset > 0:
        raise InputError("This record has no list to continue, so offset must be 0.")
    return row


def _longest_list(row: Json) -> str | None:
    sizes = {key: len(encode(value)) for key, value in row.items() if isinstance(value, list) and value}
    return max(sizes, key=lambda key: sizes[key]) if sizes else None


def get_exercise_route(call: Call, exercise_id: str, max_points: int, offset: int) -> str:
    if max_points == 1 or max_points > call.limits.rows:
        raise InputError(f"max_points must be 0 for all points, or from 2 to {call.limits.rows}.")
    try:
        body = call.client.exercise_tcx(exercise_id)
    except ApiError as error:
        if error.status in {400, 404}:
            hint = "Only exercises with has_gps = true have a route."
            raise type(error)(f"{error} {hint}", status=error.status, reasons=error.reasons) from error
        raise
    track = tcx.read_track(body)
    if not track.points:
        call.warn("The route file of this exercise holds no positions.")
        return call.finish([])
    points = tcx.thin_out(track.points, max_points) if max_points else track.points
    call.meta["route"] = {
        "start": track.points[0]["time"],
        "end": track.points[-1]["time"],
        "distance_m": track.distance_m,
        "points_recorded": len(track.points),
    }
    shown = cut_slice({"points": points}, "points", offset, call.limits, call.meta, most=call.limits.rows)
    return call.finish(shown["points"])
