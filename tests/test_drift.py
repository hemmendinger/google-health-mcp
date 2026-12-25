"""The comparison with Google's API description, tested on descriptions built from this server's snapshot."""

from __future__ import annotations

import copy
from typing import Any

import pytest
import requests
import responses

from google_health_mcp import drift
from google_health_mcp.catalog import CATALOG, CHECKED_REVISION, Channel, Op
from google_health_mcp.client import Deadline
from google_health_mcp.errors import NetworkError
from google_health_mcp.scopes import NOT_REQUESTED, REQUESTED

Json = dict[str, Any]
SNAPSHOT = drift.load_snapshot()
CONTAINERS = {
    Op.LIST: "DataPoint",
    Op.RECONCILE: "ReconciledDataPoint",
    Op.ROLL_UP: "RollupDataPoint",
    Op.DAILY_ROLL_UP: "DailyRollupDataPoint",
}


def add_schema(schemas: Json, name: str, paths: list[str]) -> None:
    """Add a schema with these fields, in the form Google uses: every nested object is a schema of its own."""
    properties: Json = {}
    nested: dict[str, list[str]] = {}
    for path in paths:
        head, _, rest = path.partition(".")
        is_list = head.endswith("[]")
        key = head.removesuffix("[]")
        value: Json = {"$ref": f"{name}_{key}"} if rest else {"type": "string"}
        properties[key] = {"type": "array", "items": value} if is_list else value
        if rest:
            nested.setdefault(key, []).append(rest)
    schemas[name] = {"properties": properties}
    for key, inner in nested.items():
        add_schema(schemas, f"{name}_{key}", inner)


def make_document(channel: Channel) -> Json:
    schemas: Json = {name: {"properties": {}} for name in CONTAINERS.values()}
    for schema, paths in SNAPSHOT["others"].items():
        add_schema(schemas, schema, paths)
    for kind in CATALOG:
        if channel is Channel.V4 and kind.is_beta:
            continue
        for part, ops in (("record", (Op.LIST, Op.RECONCILE)), ("rollup", (Op.ROLL_UP, Op.DAILY_ROLL_UP))):
            name = f"{kind.response_key}_{part}"
            add_schema(schemas, name, SNAPSHOT["types"][kind.id][part])
            for op in ops:
                if op in kind.ops:
                    schemas[CONTAINERS[op]]["properties"][kind.response_key] = {"$ref": name}
    scopes = [scope.url for scope in REQUESTED if scope.in_discovery]
    scopes += [f"https://www.googleapis.com/auth/googlehealth.{name}.readonly" for name in NOT_REQUESTED]
    scopes.append("https://www.googleapis.com/auth/googlehealth.sleep.writeonly")
    return {
        "revision": CHECKED_REVISION,
        "schemas": schemas,
        "auth": {"oauth2": {"scopes": {scope: {"description": ""} for scope in scopes}}},
    }


DOCUMENTS = {channel: make_document(channel) for channel in Channel}


@pytest.fixture
def documents() -> dict[Channel, Json]:
    return copy.deepcopy(DOCUMENTS)


def test_no_change_gives_no_report(documents: dict[Channel, Json]) -> None:
    assert drift.compare(documents, SNAPSHOT) == []


def test_known_extras_are_not_reported(documents: dict[Channel, Json]) -> None:
    for key in ("floors", "symptoms"):
        documents[Channel.V4]["schemas"]["DataPoint"]["properties"][key] = {"$ref": key}
    assert drift.compare(documents, SNAPSHOT) == []


def test_changes_are_named(documents: dict[Channel, Json]) -> None:
    stable = documents[Channel.V4]
    stable["revision"] = "20991231"
    schemas = stable["schemas"]
    schemas["DataPoint"]["properties"]["bloodPressure"] = {"$ref": "BloodPressure"}
    del schemas["RollupDataPoint"]["properties"]["steps"]
    schemas["weight_record"]["properties"]["bmi"] = {"type": "number"}
    del schemas["weight_record"]["properties"]["notes"]
    schemas["Settings"]["properties"]["birthday"] = {"$ref": "Date"}
    for document in documents.values():
        scopes = document["auth"]["oauth2"]["scopes"]
        del scopes["https://www.googleapis.com/auth/googlehealth.sleep.readonly"]
        del scopes["https://www.googleapis.com/auth/googlehealth.pregnancy.readonly"]
        for name in ("nutrition", "blood"):
            scopes[f"https://www.googleapis.com/auth/googlehealth.{name}.readonly"] = {}
    assert drift.compare(documents, SNAPSHOT) == [
        "Google's v4 API description is revision 20991231; "
        f"this server was checked against {CHECKED_REVISION}.",
        "The permission 'sleep' is no longer listed.",
        "The permission 'nutrition' is now listed; it was only in Google's guides before.",
        "There is a new read permission 'blood'.",
        "The permission 'pregnancy', which this server does not ask for, is no longer listed.",
        "v4: 'bloodPressure' is new in DataPoint.",
        "v4: 'steps' is gone from RollupDataPoint.",
        "weight (record) has a new field: bmi",
        "weight (record) no longer has the field: notes",
        "Settings has a new field: birthday",
    ]


def test_the_snapshot_can_be_made_again(documents: dict[Channel, Json]) -> None:
    assert drift.make_snapshot(documents) == SNAPSHOT


def test_the_snapshot_belongs_to_the_catalog() -> None:
    assert SNAPSHOT["revision"] == CHECKED_REVISION
    assert SNAPSHOT["types"].keys() == {kind.id for kind in CATALOG}


def test_both_descriptions_are_read_without_a_credential() -> None:
    with responses.RequestsMock() as google:
        for channel in Channel:
            google.get(
                f"{drift.DISCOVERY_URL}?version={channel}", json=DOCUMENTS[channel], match_querystring=None
            )
        assert drift.fetch_documents(Deadline(45)) == DOCUMENTS
        for call in google.calls:
            assert "Authorization" not in call.request.headers


@pytest.mark.parametrize(
    "answer", [{"status": 503}, {"body": "not json"}, {"body": requests.ConnectTimeout("slow")}]
)
def test_an_unreadable_description(answer: Json) -> None:
    with responses.RequestsMock() as google:
        google.get(drift.DISCOVERY_URL, **answer)
        with pytest.raises(NetworkError, match="API description could not be read"):
            drift.fetch_documents(Deadline(45))
