"""The tools about the server itself: `auth_status` and `list_data_types`."""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from importlib import metadata
from pathlib import Path

from .. import catalog
from ..auth import SignInState, sign_in_hint
from ..catalog import DataType
from ..errors import AuthError, HealthError, NetworkError, NotLinkedError
from ..results import Json
from ..runtime import Call
from ..scopes import Grant
from ..shapes import SHAPES, text_fields
from ..shaping import Part
from ..times import utc_text

DISTRIBUTION = "google-health-mcp"

#: What people look for in Google Health or Fitbit and the API does not have.
NOT_IN_THE_API = (
    "sleep score, readiness and stress scores, electrodermal activity (EDA), goals, badges, snoring, blood "
    "pressure, medication"
)


def auth_status(call: Call, settings_problem: str | None) -> str:
    """Whether the server can read data, and if not, why. Every problem is part of the row."""
    state = call.runtime.sign_in.state()
    status, problem = _check_sign_in(call, state)
    row: Json = {"status": status}
    if problem is not None:
        row["problem"] = problem
    if state.token is None:
        row["how_to_sign_in"] = sign_in_hint()  # with a token, the problem already says it
    row["sign_in"] = _describe_sign_in(state)
    row["settings"] = {
        "state_folder": f"~/{call.runtime.folder.name}",
        "max_rows": call.settings.max_rows,
        "max_chars": call.settings.max_chars,
    }
    if settings_problem is not None:
        row["settings"]["problem"] = settings_problem
    row["server"] = {"version": metadata.version(DISTRIBUTION), "installed": _installed_at()}
    row["google_api"] = _check_api(call, reachable=status != "offline")
    if status == "ok":
        call.zone_if_possible()
    return call.finish([row])


def _check_sign_in(call: Call, state: SignInState) -> tuple[str, str | None]:
    if state.token is None:
        return "signed out", state.problem
    try:
        call.client.identity()
    except AuthError as error:
        return "signed out", str(error)
    except NotLinkedError as error:
        return "account not linked", str(error)
    except NetworkError as error:
        return "offline", str(error)
    except HealthError as error:
        return "error", str(error)
    return "ok", None


def _describe_sign_in(state: SignInState) -> Json | None:
    if state.token is None:
        return None if state.store is None else {"stored_as": state.store}
    token = state.token
    described: Json = {
        "created": utc_text(token.created_at),
        "stored_as": state.store,
        "permissions": sorted(token.grant.granted),
        "permissions_left_out": sorted(token.grant.skipped),
    }
    if token.expires_in is not None:
        described["ends"] = utc_text(token.created_at + timedelta(seconds=token.expires_in))
    if state.ignored_file is not None:
        described["unused_older_file"] = state.ignored_file
    return described


def _check_api(call: Call, *, reachable: bool) -> Json:
    described: Json = {"checked_against_revision": catalog.CHECKED_REVISION, "changes_since": None}
    if not reachable:
        return described
    try:
        described["changes_since"] = call.runtime.api_changes(call.deadline)
    except HealthError as error:
        described["problem"] = str(error)
    return described


def _installed_at() -> str:
    """When the running copy was installed. An update without a new version number is visible here."""
    package = Path(__file__).parents[1]
    newest = max(file.stat().st_mtime for file in package.rglob("*.py"))
    return utc_text(datetime.fromtimestamp(newest, UTC))


def list_data_types(call: Call, data_type: str | None) -> str:
    token = call.runtime.sign_in.state().token
    grant = None if token is None else token.grant
    if data_type is not None:
        return call.finish([_full_row(catalog.find(data_type), grant)])
    call.meta["not_in_the_google_api"] = NOT_IN_THE_API
    return call.finish([_short_row(kind, grant) for kind in catalog.CATALOG])


def _status(kind: DataType, grant: Grant | None) -> str:
    if kind.unavailable is not None or (grant is not None and kind.scope not in grant.granted):
        return "unavailable"
    if kind.is_beta:
        return "beta"
    return "ok" if kind.note is None else "uncertain"


def _short_row(kind: DataType, grant: Grant | None) -> Json:
    return {
        "type": kind.id,
        "about": kind.about,
        "tools": catalog.tools_for(kind),
        "status": _status(kind, grant),
    }


def _full_row(kind: DataType, grant: Grant | None) -> Json:
    row = _short_row(kind, grant)
    reason = kind.unavailable or (None if grant is None else grant.why_missing(kind.scope))
    if reason is not None:
        row["unavailable_because"] = reason
    if kind.note is not None:
        row["note"] = kind.note
    shape = SHAPES[kind.id]
    row |= {
        "permission": kind.scope,
        "shape": kind.shape,
        "google_operations": sorted(kind.ops),
        "google_api_version": kind.channel,
        "date_filter": kind.time_filter,
        "record_keys": _keys(shape.record) if kind.has_records else [],
        "daily_and_intraday_keys": _keys(shape.rollup),
        "free_text_keys": text_fields(kind),
        "seen_with_real_data": kind.verified,
    }
    return row


def _keys(parts: Sequence[Part]) -> list[str]:
    return list(dict.fromkeys(itertools.chain.from_iterable(part.keys() for part in parts)))
