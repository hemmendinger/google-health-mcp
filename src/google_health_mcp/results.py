"""The one result format of all tools, and what is done when a result would be too large.

Every tool returns the JSON text `{"data": [...], "meta": {...}}`. The text goes into the context of a model,
so its size is limited. A range that does not fit loses its oldest whole days and `meta` says so; one long
list inside a record is returned in slices.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from .errors import InputError

Json = dict[str, Any]

#: Characters kept free for what is added to `meta` after the rows were chosen.
_RESERVE = 1_000


def encode(value: Any) -> str:
    """Compact JSON. Characters outside ASCII are kept, because escapes would cost a model more to read."""
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def envelope(rows: Sequence[Json], meta: Json) -> str:
    return encode({"data": rows, "meta": meta})


@dataclass(frozen=True, slots=True)
class Limits:
    """The most that one result may hold."""

    rows: int
    chars: int

    def room(self, meta: Json) -> int:
        """The characters left for rows beside this `meta`."""
        return self.chars - len(envelope([], meta)) - _RESERVE

    def __str__(self) -> str:
        return f"{self.rows} rows and {self.chars:,} characters"


def first_that_fits(rows: Sequence[Json], group: Callable[[Json], str], limits: Limits, meta: Json) -> int:
    """How many of the oldest rows to leave out so that the rest fits.

    `rows` run from oldest to newest. Rows of the same group, usually one day, are kept or left out together.
    When not even the newest group fits, the answer is all of them.
    """
    room = limits.room(meta)
    first = len(rows)
    while first > 0:
        start = first - 1
        name = group(rows[start])
        while start > 0 and group(rows[start - 1]) == name:
            start -= 1
        room -= sum(len(encode(row)) + 1 for row in rows[start:first])
        if room < 0 or len(rows) - start > limits.rows:
            break
        first = start
    return first


def count_that_fit(rows: Sequence[Json], limits: Limits, meta: Json) -> int:
    """How many rows fit into one result, counted from the first."""
    room = limits.room(meta)
    lengths = itertools.accumulate(len(encode(row)) + 1 for row in rows[: limits.rows])
    return sum(length <= room for length in lengths)


def cut_slice(
    row: Json, key: str, offset: int, limits: Limits, meta: Json, *, most: int | None = None
) -> Json:
    """The record with only as many elements of one long list as fit, starting at `offset`.

    `most` limits their number as well. `meta` gets what is needed to ask for the next slice.
    """
    elements = row[key]
    total = len(elements)
    if offset > 0 and offset >= total:
        raise InputError(f"offset must be below {total}, the number of elements in '{key}'.")
    room = limits.room(meta) - len(encode({**row, key: []}))
    last = total if most is None else min(total, offset + most)
    end = offset
    while end < last:
        room -= len(encode(elements[end])) + 1
        if room < 0:
            break
        end += 1
    if end == offset and total > 0:
        raise InputError(
            f"This record is too large for a result of {limits.chars:,} characters. "
            "Raise max_chars in config.toml."
        )
    meta["sliced"] = {
        "key": key,
        "total": total,
        "offset": offset,
        "count": end - offset,
        "next_offset": end if end < total else None,
    }
    return {**row, key: elements[offset:end]}
