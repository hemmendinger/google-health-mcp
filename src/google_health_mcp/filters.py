"""Builds the filter expressions of Google's `list` and `reconcile` requests.

Google accepts only `>=` and `<`, joined by `AND`, on one time field that depends on the data type.
"""

from __future__ import annotations

from datetime import date, datetime

from .catalog import DataType, TimeFilter
from .times import Span, utc_text

_FIELD = {
    TimeFilter.CIVIL_START: "interval.civil_start_time",
    TimeFilter.CIVIL_SAMPLE: "sample_time.civil_time",
    TimeFilter.DATE: "date",
    TimeFilter.CIVIL_END: "interval.civil_end_time",
    TimeFilter.PHYSICAL_START: "interval.start_time",
}


def span_filter(row: DataType, span: Span) -> str:
    """Records inside a range of local time, on the wearer's own clock."""
    if row.time_filter is TimeFilter.DATE:
        span = span.as_days()
    start: date | datetime = span.start
    end: date | datetime = span.end
    if span.whole_days:
        start, end = span.start.date(), span.end.date()
    field = _field(row)
    return f'{field} >= "{start.isoformat()}" AND {field} < "{end.isoformat()}"'


def from_instant_filter(row: DataType, instant: datetime) -> str:
    """Records from an instant on. The only filter Google offers for ECG readings."""
    return f'{_field(row)} >= "{utc_text(instant)}"'


def _field(row: DataType) -> str:
    return f"{row.filter_prefix}.{_FIELD[row.time_filter]}"
