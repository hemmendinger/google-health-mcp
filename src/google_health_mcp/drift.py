"""Compares the API description that Google publishes with what this code base was written against.

Google changes this API about monthly. The check reports new, changed and removed data types, permissions and
fields, so that they show up as a finding instead of as silently missing data. It never changes anything:
`schema_snapshot.json` is rewritten only by `scripts/probe.py --write-snapshot`.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from importlib import resources
from typing import Any

import requests

from .catalog import CATALOG, CHECKED_REVISION, Channel, DataType, Op
from .client import Deadline
from .errors import NetworkError
from .scopes import NOT_REQUESTED, REQUESTED, short_name

Json = dict[str, Any]
Documents = Mapping[Channel, Json]

DISCOVERY_URL = "https://health.googleapis.com/$discovery/rest"
_SNAPSHOT_FILE = "schema_snapshot.json"

#: Schemas that are compared field by field although they do not belong to one data type.
OTHER_SCHEMAS = ("DataSource", "Profile", "Settings", "IrnProfile", "PairedDevice")

#: Google's schemas for a date and for a local date-time count as one field each.
_LEAF_SCHEMAS = frozenset({"Date", "CivilDateTime"})

#: Which schema holds the values of which operation, and its fields that are not data types.
_CONTAINERS: dict[Op, tuple[str, frozenset[str]]] = {
    Op.LIST: ("DataPoint", frozenset({"name", "dataSource"})),
    Op.RECONCILE: ("ReconciledDataPoint", frozenset({"dataPointName"})),
    Op.ROLL_UP: ("RollupDataPoint", frozenset({"startTime", "endTime"})),
    Op.DAILY_ROLL_UP: ("DailyRollupDataPoint", frozenset({"civilStartTime", "civilEndTime"})),
}

#: What the schemas offer although the API refuses it.
_KNOWN_EXTRAS: dict[Op, frozenset[str]] = {
    Op.LIST: frozenset({"floors", "menstrualPeriod", "ovulationTest", "symptoms", "moods"}),
    Op.RECONCILE: frozenset(),
    Op.ROLL_UP: frozenset({"activityLevel"}),
    Op.DAILY_ROLL_UP: frozenset(
        {"activityLevel", "restingHeartRatePersonalRange", "heartRateVariabilityPersonalRange"}
    ),
}


def fetch_documents(deadline: Deadline) -> dict[Channel, Json]:
    """Google's current API descriptions. They are public, so no credential is sent."""
    documents = {}
    for channel in Channel:
        try:
            response = requests.get(
                DISCOVERY_URL, params={"version": channel.value}, timeout=deadline.time_limit()
            )
            response.raise_for_status()
            documents[channel] = response.json()
        except requests.RequestException as error:
            raise NetworkError(
                f"Google's API description could not be read ({type(error).__name__})."
            ) from error
    return documents


def load_snapshot() -> Json:
    """The fields this code base was written against."""
    text = resources.files(__package__).joinpath(_SNAPSHOT_FILE).read_text(encoding="utf-8")
    snapshot: Json = json.loads(text)
    return snapshot


def make_snapshot(documents: Documents) -> Json:
    """The fields of every data type and of the other resources, as dotted paths."""
    return {
        "revision": documents[Channel.V4]["revision"],
        "types": {row.id: _type_paths(documents[row.channel], row) for row in CATALOG},
        "others": {name: _schema_paths(documents[Channel.V4], name) for name in OTHER_SCHEMAS},
    }


def _type_paths(document: Json, row: DataType) -> dict[str, list[str]]:
    kinds = {"record": (Op.LIST, Op.RECONCILE), "rollup": (Op.ROLL_UP, Op.DAILY_ROLL_UP)}
    found = {}
    for kind, ops in kinds.items():
        paths: set[str] = set()
        for op in ops:
            schema = _value_schema(document, op, row) if op in row.ops else None
            if schema is not None:
                paths.update(_schema_paths(document, schema))
        found[kind] = sorted(paths)
    return found


def _value_schema(document: Json, op: Op, row: DataType) -> str | None:
    container, _ = _CONTAINERS[op]
    reference = document["schemas"].get(container, {}).get("properties", {}).get(row.response_key, {})
    name = reference.get("$ref")
    return None if name is None else str(name)


def _schema_paths(document: Json, schema: str) -> list[str]:
    schemas = document["schemas"]

    def walk(properties: Mapping[str, Any], prefix: str) -> Iterator[str]:
        for name, definition in properties.items():
            path = prefix + name
            if definition.get("type") == "array":
                path, definition = path + "[]", definition["items"]
            inner = definition.get("$ref")
            if inner is None or inner in _LEAF_SCHEMAS:
                yield path
            else:
                yield from walk(schemas[inner].get("properties", {}), path + ".")

    return sorted(walk(schemas.get(schema, {}).get("properties", {}), ""))


def compare(documents: Documents, snapshot: Json) -> list[str]:
    """What changed at Google since this code base was checked, in words. Empty when nothing did."""
    changes = [
        *_compare_revisions(documents),
        *_compare_scopes(documents),
        *_compare_types(documents),
        *_compare_fields(documents, snapshot),
    ]
    return list(dict.fromkeys(changes))


def _compare_revisions(documents: Documents) -> Iterator[str]:
    for channel, document in documents.items():
        revision = document.get("revision")
        if revision != CHECKED_REVISION:
            yield (
                f"Google's {channel} API description is revision {revision}; "
                f"this server was checked against {CHECKED_REVISION}."
            )


def _compare_scopes(documents: Documents) -> Iterator[str]:
    listed: set[str] = set()
    for document in documents.values():
        for url in document.get("auth", {}).get("oauth2", {}).get("scopes", {}):
            name = short_name(url)
            if name is not None:
                listed.add(name)
    for scope in REQUESTED:
        if scope.in_discovery and scope.name not in listed:
            yield f"The permission '{scope.name}' is no longer listed."
        if not scope.in_discovery and scope.name in listed:
            yield f"The permission '{scope.name}' is now listed; it was only in Google's guides before."
    known = {scope.name for scope in REQUESTED} | NOT_REQUESTED
    for name in sorted(listed - known):
        yield f"There is a new read permission '{name}'."
    for name in sorted(NOT_REQUESTED - listed):
        yield f"The permission '{name}', which this server does not ask for, is no longer listed."


def _compare_types(documents: Documents) -> Iterator[str]:
    for channel, document in documents.items():
        # The beta description repeats every stable type.
        rows = [row for row in CATALOG if channel is Channel.V4BETA or row.channel is channel]
        for op, (container, envelope) in _CONTAINERS.items():
            offered = set(document["schemas"].get(container, {}).get("properties", {})) - envelope
            expected = {row.response_key for row in rows if op in row.ops}
            for key in sorted(offered - expected - _KNOWN_EXTRAS[op]):
                yield f"{channel}: '{key}' is new in {container}."
            for key in sorted(expected - offered):
                yield f"{channel}: '{key}' is gone from {container}."


def _compare_fields(documents: Documents, snapshot: Json) -> Iterator[str]:
    current = make_snapshot(documents)
    pairs = [
        (f"{type_id} ({kind})", paths, current["types"].get(type_id, {}).get(kind, []))
        for type_id, kinds in snapshot["types"].items()
        for kind, paths in kinds.items()
    ]
    pairs += [(name, paths, current["others"].get(name, [])) for name, paths in snapshot["others"].items()]
    for name, before, now in pairs:
        for path in sorted(set(now) - set(before)):
            yield f"{name} has a new field: {path}"
        for path in sorted(set(before) - set(now)):
            yield f"{name} no longer has the field: {path}"
