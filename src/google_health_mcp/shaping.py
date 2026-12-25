"""Turns Google's verbose records into compact rows for the model.

Google sends integers as strings, durations as "1800s", lengths in millimetres and several levels of nesting.
`shapes.py` declares for every data type which of these fields become which key of a row, as a list of the
parts defined here. A part knows how to write its keys and which API fields it accounts for. The second lets a
test prove that no field of Google's schema is dropped without a stated reason.

Rules that hold for every type:
- Only declared fields are emitted. A field Google adds later is reported by the drift check, not passed on.
- Missing is not zero. A field that Google did not send is left out of a record and is null in a rollup. The
  exceptions are marked with `zero`: values that Google leaves out when they are zero or false.
- Text that a person or another app wrote is cleaned and its key is listed, so that `meta` can name it.
"""

from __future__ import annotations

import math
import re
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any

from .times import parse_instant, parse_seconds, utc_text

Json = dict[str, Any]
Convert = Callable[[Any], Any]

NAME_LIMIT = 120
TEXT_LIMIT = 500
_CUT_MARK = "... [cut]"


# Converters: one API value in, one JSON value out. None means that there is no value.


def whole(value: Any) -> int:
    """An integer. Google sends 64-bit integers as strings."""
    return int(value)


def number(value: Any) -> float | int | None:
    """A decimal number, kept to six significant digits."""
    return _tidy(float(f"{float(value):.6g}"))


def divided_by(divisor: int, digits: int = 3) -> Convert:
    """A number in another unit, for example metres from millimetres."""

    def convert(value: Any) -> float | int | None:
        return _tidy(round(float(value) / divisor, digits))

    return convert


def minutes(value: Any) -> float | int | None:
    """Minutes from a duration such as "1800s"."""
    return _tidy(round(parse_seconds(value) / 60, 2))


def milliseconds(value: Any) -> float | int | None:
    """Milliseconds from a duration such as "0.250s"."""
    return _tidy(round(parse_seconds(value) * 1000, 1))


def _tidy(value: float) -> float | int | None:
    """Drops what JSON cannot carry (NaN and infinity) and the ".0" of whole numbers."""
    if not math.isfinite(value):
        return None
    return int(value) if value == int(value) else value


def flag(value: Any) -> bool:
    return bool(value)


def enum(value: Any) -> str | None:
    """One of Google's fixed values, passed on as it is. "Unspecified" means that there is none."""
    text = str(value)
    return None if text.endswith("_UNSPECIFIED") else text


def code(value: Any) -> str:
    """A short technical string, such as a locale or a feature name, without anything that could be prose."""
    return re.sub(r"[^A-Za-z0-9_+./:~-]", "", str(value))[:NAME_LIMIT]


def last_segment(value: Any) -> str:
    """The id at the end of a resource name. The rest of the name holds the user id."""
    return code(str(value).rsplit("/", 1)[-1])


def utc_time(value: Any) -> str:
    return utc_text(parse_instant(value))


def calendar_day(value: Any) -> str:
    """A date from Google's `{"year": ..., "month": ..., "day": ...}`, whose month or day can be unknown."""
    year, month, day = (value.get(name) or 0 for name in ("year", "month", "day"))
    if not day:
        return f"{year:04}-{month:02}" if month else f"{year:04}"
    return date(year, month, day).isoformat()


def utc_offset(value: Any) -> str:
    """An offset such as "+02:00" from a duration such as "7200s"."""
    return datetime(2000, 1, 1, tzinfo=_offset(value)).isoformat()[19:]


def _offset(value: str) -> timezone:
    return timezone(timedelta(seconds=parse_seconds(value)))


def clean_text(value: Any, limit: int) -> str:
    """Text written by a person or another app, without characters that could hide something in it.

    Control characters, bidirectional controls, tag characters and other invisible ones are removed, and runs
    of white space become one space. The two joiners that emoji and some scripts need are kept.
    """
    kept = "".join(" " if char.isspace() else char for char in str(value) if not _is_hidden(char))
    text = " ".join(kept.split())
    return text if len(text) <= limit else text[:limit].rstrip() + _CUT_MARK


def _is_hidden(char: str) -> bool:
    if char.isspace() or char in "\u200c\u200d\ufe0e\ufe0f":
        return False
    is_variation_selector = "\ufe00" <= char <= "\ufe0f" or "\U000e0100" <= char <= "\U000e01ef"
    return is_variation_selector or unicodedata.category(char) in {"Cc", "Cf", "Cs"}


# Parts: what `shapes.py` is written in.


@dataclass(slots=True)
class View:
    """How much of a record to write, and what was found on the way."""

    full: bool = False
    """The whole record, with its long lists and notes, instead of a row of a list."""
    source: bool = False
    """Also say which app and device a record came from."""
    fill: bool = False
    """Write null for a value that Google did not send, so that every row has the same keys."""
    zone: tzinfo | None = None
    """For times without an offset of their own. Without it they are written in UTC."""
    granted: frozenset[str] | None = None
    """The permissions the owner granted, or None when that does not matter."""
    text_keys: set[str] = field(default_factory=set)
    """Filled while shaping: the keys that hold text written by a person or another app."""
    withheld: dict[str, str] = field(default_factory=dict)
    """Filled while shaping: keys that are null because this second permission is missing."""

    def withholds(self, permission: str | None) -> bool:
        """Whether Google leaves a value out because this second permission was not granted."""
        return permission is not None and self.granted is not None and permission not in self.granted

    def local(self, instant: Any, offset: Any) -> str:
        """An instant as local time with its UTC offset, cut to whole seconds."""
        moment = parse_instant(instant)
        zone = _offset(offset) if offset is not None else self.zone
        if zone is None:
            return utc_text(moment)
        return moment.astimezone(zone).replace(microsecond=0).isoformat()


def dig(source: Any, path: str) -> Any:
    """The value at a dotted path, or None when a step of it is missing."""
    for step in path.split("."):
        if not isinstance(source, Mapping):
            return None
        source = source.get(step)
    return source


class Part(ABC):
    """One declared piece of a record."""

    @abstractmethod
    def paths(self) -> Iterator[str]:
        """The API fields this part accounts for. "[]" marks the elements of a list."""

    @abstractmethod
    def keys(self) -> Iterator[str]:
        """The keys this part can add to a row."""

    @abstractmethod
    def write(self, source: Json, row: Json, view: View) -> None:
        """Add the keys of this part to a row."""


@dataclass(frozen=True, slots=True)
class Value(Part):
    """One API value under one key."""

    path: str
    key: str
    convert: Convert
    zero: bool = False
    """A sum, a count or a yes/no value: Google leaves it out when it is zero or false."""
    full_only: bool = False
    needs: str | None = None
    """A second permission without which Google silently leaves this value out."""

    def paths(self) -> Iterator[str]:
        yield self.path

    def keys(self) -> Iterator[str]:
        yield self.key

    def write(self, source: Json, row: Json, view: View) -> None:
        if self.full_only and not view.full:
            return
        if view.withholds(self.needs):
            row[self.key] = None
            view.withheld[self.key] = str(self.needs)
            return
        value = dig(source, self.path)
        if value is None and self.zero and _parent_is_present(source, self.path):
            value = 0
        shaped = None if value is None else self.convert(value)
        if shaped is not None or view.fill:
            row[self.key] = shaped


def _parent_is_present(source: Json, path: str) -> bool:
    parent, dot, _ = path.rpartition(".")
    return not dot or isinstance(dig(source, parent), Mapping)


@dataclass(frozen=True, slots=True)
class Values(Part):
    """A list of plain values. A long one is only counted in the rows of a list."""

    path: str
    key: str
    convert: Convert
    count_key: str | None = None

    def paths(self) -> Iterator[str]:
        yield f"{self.path}[]"

    def keys(self) -> Iterator[str]:
        yield self.key
        if self.count_key is not None:
            yield self.count_key

    def write(self, source: Json, row: Json, view: View) -> None:
        values = dig(source, self.path) or []
        if self.count_key is not None and not view.full:
            row[self.count_key] = len(values)
            return
        row[self.key] = [shaped for shaped in map(self.convert, values) if shaped is not None]


@dataclass(frozen=True, slots=True)
class Text(Part):
    """Text that a person or another app wrote."""

    path: str
    key: str
    limit: int = NAME_LIMIT
    full_only: bool = False

    def paths(self) -> Iterator[str]:
        yield self.path

    def keys(self) -> Iterator[str]:
        yield self.key

    def write(self, source: Json, row: Json, view: View) -> None:
        value = dig(source, self.path)
        if value is None or (self.full_only and not view.full):
            return
        text = clean_text(value, self.limit)
        if text:
            row[self.key] = text
            view.text_keys.add(self.key)


@dataclass(frozen=True, slots=True)
class Notes(Part):
    """The wearer's own notes. A row of a list only says that there are some."""

    def paths(self) -> Iterator[str]:
        yield "notes"

    def keys(self) -> Iterator[str]:
        yield from ("notes", "has_notes")

    def write(self, source: Json, row: Json, view: View) -> None:
        if view.full:
            Text("notes", "notes", TEXT_LIMIT).write(source, row, view)
        elif source.get("notes"):
            row["has_notes"] = True


@dataclass(frozen=True, slots=True)
class Amounts(Part):
    """A list of amounts with a name each, written as one object: `{"DEEP": 85, "REM": 90}`."""

    path: str
    key: str
    name: str
    amount: str
    convert: Convert
    zero: Any = 0
    """How Google writes a zero amount, for an entry that comes without one."""
    full_only: bool = False

    def paths(self) -> Iterator[str]:
        yield f"{self.path}[].{self.name}"
        yield f"{self.path}[].{self.amount}"

    def keys(self) -> Iterator[str]:
        yield self.key

    def write(self, source: Json, row: Json, view: View) -> None:
        if self.full_only and not view.full:
            return
        entries = dig(source, self.path)
        if entries is None:
            if view.fill:
                row[self.key] = None
            return
        amounts: dict[str, Any] = {}
        for entry in entries:
            name = enum(dig(entry, self.name) or "") or "UNKNOWN"
            value = dig(entry, self.amount)
            amount = self.convert(self.zero if value is None else value)
            if amount is not None:
                amounts[name] = amounts.get(name, 0) + amount
        row[self.key] = amounts


@dataclass(frozen=True, slots=True)
class Group(Part):
    """A nested object, written as a nested object."""

    path: str
    key: str
    parts: Sequence[Part]
    full_only: bool = False
    needs: str | None = None
    """A second permission without which Google silently leaves this object out."""

    def paths(self) -> Iterator[str]:
        for part in self.parts:
            for path in part.paths():
                yield f"{self.path}.{path}"

    def keys(self) -> Iterator[str]:
        yield self.key

    def write(self, source: Json, row: Json, view: View) -> None:
        if self.full_only and not view.full:
            return
        if view.withholds(self.needs):
            row[self.key] = None
            view.withheld[self.key] = str(self.needs)
            return
        value = dig(source, self.path)
        if isinstance(value, Mapping):
            inner = write_parts(self.parts, dict(value), view)
            if inner:
                row[self.key] = inner


@dataclass(frozen=True, slots=True)
class Rows(Part):
    """A list of objects, written as a list of rows. A long one is only counted in the rows of a list."""

    path: str
    key: str
    parts: Sequence[Part]
    full_only: bool = False
    count_key: str | None = None

    def paths(self) -> Iterator[str]:
        for part in self.parts:
            for path in part.paths():
                yield f"{self.path}[].{path}"

    def keys(self) -> Iterator[str]:
        yield self.key
        if self.count_key is not None:
            yield self.count_key

    def write(self, source: Json, row: Json, view: View) -> None:
        entries = dig(source, self.path) or []
        if self.count_key is not None and not view.full:
            row[self.count_key] = len(entries)
            return
        if self.full_only and not view.full:
            return
        row[self.key] = [write_parts(self.parts, entry, view) for entry in entries]


@dataclass(frozen=True, slots=True)
class Interval(Part):
    """Start and end of a record, on the wearer's own clock."""

    path: str = "interval."
    with_end: bool = True
    zero_is_unknown: bool = False
    """Google writes an offset of zero when it does not know the offset."""

    def paths(self) -> Iterator[str]:
        for name in ("startTime", "startUtcOffset", "endTime", "endUtcOffset"):
            yield self.path + name

    def keys(self) -> Iterator[str]:
        yield "start"
        if self.with_end:
            yield "end"

    def write(self, source: Json, row: Json, view: View) -> None:
        start = dig(source, self.path + "startTime")
        if start is not None:
            row["start"] = view.local(start, self._offset(source, "startUtcOffset"))
        end = dig(source, self.path + "endTime") if self.with_end else None
        if end is not None:
            row["end"] = view.local(end, self._offset(source, "endUtcOffset"))

    def _offset(self, source: Json, name: str) -> Any:
        offset = dig(source, self.path + name)
        return None if self.zero_is_unknown and offset is not None and not parse_seconds(offset) else offset


@dataclass(frozen=True, slots=True)
class Stretch(Part):
    """A short stretch inside a record: its start and its length in minutes."""

    has_offsets: bool = True

    def paths(self) -> Iterator[str]:
        yield from ("startTime", "endTime")
        if self.has_offsets:
            yield from ("startUtcOffset", "endUtcOffset")

    def keys(self) -> Iterator[str]:
        yield from ("start", "min")

    def write(self, source: Json, row: Json, view: View) -> None:
        start, end = source.get("startTime"), source.get("endTime")
        if start is None:
            return
        row["start"] = view.local(start, source.get("startUtcOffset"))
        if end is not None:
            length = parse_instant(end) - parse_instant(start)
            row["min"] = _tidy(round(length.total_seconds() / 60, 2))


@dataclass(frozen=True, slots=True)
class Moment(Part):
    """The time of a sample, on the wearer's own clock."""

    path: str = "sampleTime."
    time: str = "physicalTime"
    offset: str = "utcOffset"

    def paths(self) -> Iterator[str]:
        yield self.path + self.time
        yield self.path + self.offset

    def keys(self) -> Iterator[str]:
        yield "time"

    def write(self, source: Json, row: Json, view: View) -> None:
        instant = dig(source, self.path + self.time)
        if instant is not None:
            row["time"] = view.local(instant, dig(source, self.path + self.offset))


@dataclass(frozen=True, slots=True)
class Derived(Part):
    """A value this server works out from the row so far. It stands for no API field."""

    key: str
    compute: Callable[[Json], Any]

    def paths(self) -> Iterator[str]:
        return iter(())

    def keys(self) -> Iterator[str]:
        yield self.key

    def write(self, source: Json, row: Json, view: View) -> None:
        value = self.compute(row)
        if value is not None or view.fill:
            row[self.key] = value


@dataclass(frozen=True, slots=True)
class Dropped(Part):
    """API fields that are left out on purpose, with the reason."""

    reason: str
    fields: tuple[str, ...]

    def paths(self) -> Iterator[str]:
        yield from self.fields

    def keys(self) -> Iterator[str]:
        return iter(())

    def write(self, source: Json, row: Json, view: View) -> None:
        return


def write_parts(parts: Sequence[Part], source: Json, view: View) -> Json:
    """One row made of these parts."""
    row: Json = {}
    for part in parts:
        part.write(source, row, view)
    return row
