"""Reads the GPS track of a workout from the TCX file that Google exports."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, NoReturn
from xml.etree import ElementTree

from .errors import HealthError
from .shaping import number, utc_time, whole

Json = dict[str, Any]


class RouteError(HealthError):
    """The route file cannot be used."""


@dataclass(frozen=True, slots=True)
class Track:
    """The points of a route in time order, and the distance the file gives for the whole workout."""

    points: list[Json]
    distance_m: float | int | None


class _NoDoctype(ElementTree.TreeBuilder):
    """Refuses a document type declaration, the only place where XML can define entities.

    A route file has no use for one. How far entities can expand until this takes effect is limited by the
    parser itself (libexpat 2.4.1 and later).
    """

    def doctype(self, *_: object) -> NoReturn:
        raise RouteError("The route file contains a document type declaration, so it is not read.")


def read_track(body: bytes) -> Track:
    """The points that have a position. Times stay in UTC, because TCX files name no time zone."""
    try:
        parser = ElementTree.XMLParser(target=_NoDoctype())  # noqa: S314 - see _NoDoctype
        root = ElementTree.fromstring(body, parser)  # noqa: S314
    except ElementTree.ParseError as error:
        raise RouteError("The route file is not valid TCX, so it cannot be read.") from error
    try:
        points = [point for element in root.iterfind(".//{*}Trackpoint") if (point := _read_point(element))]
        laps = [
            float(text) for lap in root.iterfind(".//{*}Lap") if (text := lap.findtext("{*}DistanceMeters"))
        ]
    except ValueError as error:
        raise RouteError("The route file holds a value of an unknown form.") from error
    points.sort(key=lambda point: str(point["time"]))
    return Track(points, number(sum(laps)) if laps else None)


def _read_point(element: ElementTree.Element) -> Json | None:
    time = element.findtext("{*}Time")
    latitude = element.findtext("{*}Position/{*}LatitudeDegrees")
    longitude = element.findtext("{*}Position/{*}LongitudeDegrees")
    if not time or not latitude or not longitude:
        return None
    # Six decimals are about ten centimetres.
    point: Json = {
        "time": utc_time(time),
        "lat": round(float(latitude), 6),
        "lon": round(float(longitude), 6),
    }
    altitude = element.findtext("{*}AltitudeMeters")
    if altitude:
        point["altitude_m"] = round(float(altitude), 1)
    heart_rate = element.findtext("{*}HeartRateBpm/{*}Value")
    if heart_rate:
        point["bpm"] = whole(heart_rate)
    return point


def thin_out(points: Sequence[Json], most: int) -> list[Json]:
    """At most this many points, spread evenly over the list. The first and the last one are kept."""
    if len(points) <= most:
        return list(points)
    last = len(points) - 1
    return [points[round(step * last / (most - 1))] for step in range(most)]
