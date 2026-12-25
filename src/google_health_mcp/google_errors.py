"""Turns Google's error answers into the exceptions of `errors.py`, with a message that says what to do."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import requests
from google.auth.exceptions import RefreshError

from .auth import StoredToken, likely_cause, sign_in_hint
from .catalog import DataType
from .errors import (
    ApiError,
    AuthError,
    BetaUnavailableError,
    BusyError,
    HealthError,
    NetworkError,
    NotFoundError,
    NotLinkedError,
    ScopeError,
)

#: Answers that are worth trying again.
RETRY_STATUSES = frozenset({429, 503, 504})

#: The reason Google gives when a data type has no such operation.
UNSUPPORTED_ACTION = "UNSUPPORTED_DATA_TYPE_ACTION"

_LONGEST_MESSAGE = 1_500
_BETA_REASONS = frozenset(
    {
        "INVALID_DATA_TYPE",
        "INVALID_PARENT_DATA_TYPE_COLLECTION",
        UNSUPPORTED_ACTION,
        "API_PRIVATE_PREVIEW_ACCESS_DENIED",
    }
)
#: The reasons for refusing an id that Google cannot have given out.
_BAD_ID = frozenset({"INVALID_ARGUMENT", "INVALID_DATA_POINT_NAME"})
_CLIENT_PROBLEMS = frozenset({"invalid_client", "unauthorized_client", "deleted_client", "disabled_client"})


@dataclass(frozen=True, slots=True)
class _Answer:
    """The parts of an error answer that matter here."""

    message: str
    reasons: frozenset[str]

    def __str__(self) -> str:
        codes = f" [{', '.join(sorted(self.reasons))}]" if self.reasons else ""
        return f"{self.message}{codes}"


def _read_answer(response: requests.Response) -> _Answer:
    """Read a `google.rpc.Status` body, or the start of any other body."""
    try:
        body = response.json()
    except ValueError:
        body = None
    error = body.get("error") if isinstance(body, Mapping) else None
    if not isinstance(error, Mapping):
        return _Answer(" ".join(response.text[:200].split()) or "no explanation", frozenset())
    reasons: set[str] = set()
    details = error.get("details")
    for detail in details if isinstance(details, list) else []:
        if not isinstance(detail, Mapping):
            continue
        metadata = detail.get("metadata")
        detailed = metadata.get("detailedReasons") if isinstance(metadata, Mapping) else None
        for text in (detail.get("reason"), detailed):
            # The detailed reasons are documented as one field that can hold several codes.
            reasons.update(re.findall(r"[A-Z][A-Z0-9_]{2,}", str(text or "")))
    message = " ".join(str(error.get("message") or "no explanation").split())
    return _Answer(message[:_LONGEST_MESSAGE], frozenset(reasons))


def from_response(
    response: requests.Response,
    token: StoredToken,
    *,
    data_type: DataType | None = None,
    names_record: bool = False,
) -> HealthError:
    """The exception for an answer that is not a success.

    `token` is the sign-in it was sent with. `data_type` is the type the request was about; `names_record`
    says that it asked for one record by its id.
    """
    status, answer = response.status_code, _read_answer(response)
    reasons = answer.reasons
    how_to_sign_in = sign_in_hint(token.grant.skipped)

    def has(reason: str) -> bool:
        return reason in reasons or reason in answer.message

    if has("ACCOUNT_NOT_LINKED"):
        return NotLinkedError(
            "This Google Account has no Google Health data. Sign in to the Google Health app with the same "
            "account once, then try again."
        )
    if data_type is not None and data_type.is_beta and (status == 404 or reasons & _BETA_REASONS):
        maybe_record = " The record may also not exist." if names_record else ""
        return BetaUnavailableError(
            f"Google does not serve the beta type '{data_type.id}' at the moment: {answer}.{maybe_record}",
            status=status,
            reasons=reasons,
        )
    bad_id = status == 400 and reasons and reasons <= _BAD_ID
    if names_record and (status == 404 or bad_id):
        return NotFoundError(
            "Record not found: Google has no record with this id.", status=status, reasons=reasons
        )
    if status == 401:
        return AuthError(f"Google did not accept the sign-in. {how_to_sign_in}")
    if status == 403 and has("DISALLOWED_OAUTH_SCOPES"):
        return AuthError(
            f"The sign-in includes a permission that Google Health does not allow: {answer}. Sign in again "
            f"and leave that permission out with `--skip-scope NAME`. {how_to_sign_in}"
        )
    if status == 403 and has("MISSING_OAUTH_SCOPE"):
        return ScopeError(
            f"Google says that this permission is no longer granted: {answer}. {how_to_sign_in}"
        )
    if status == 403:
        return ApiError(
            f"Google refused the request: {answer}. This also happens when a Fitbit account was not yet "
            "moved to a Google Account.",
            status=status,
            reasons=reasons,
        )
    if status == 429:
        return BusyError(
            "Google is limiting the number of requests. Wait a minute and try again.",
            status=status,
            reasons=reasons,
        )
    if status in RETRY_STATUSES:
        return BusyError(
            "Google Health is not available right now. Wait a minute and try again.",
            status=status,
            reasons=reasons,
        )
    if status == 400:
        return ApiError(f"Google did not accept the request: {answer}.", status=status, reasons=reasons)
    return ApiError(f"Google answered with HTTP status {status}: {answer}.", status=status, reasons=reasons)


def from_refresh_error(error: RefreshError, token: StoredToken, now: datetime) -> HealthError:
    """The exception for a sign-in that could not be renewed."""
    body: Any = error.args[1] if len(error.args) > 1 else None
    how_to_sign_in = sign_in_hint(token.grant.skipped)
    if error.retryable:
        return NetworkError("Google's sign-in service is not available right now. Try again in a minute.")
    if not isinstance(body, Mapping):
        # Google always explains a refusal in JSON, so this is an outage page or a proxy.
        return NetworkError(
            "Google's sign-in service gave no usable answer. Try again in a minute. If it keeps happening, "
            f"sign in again. {how_to_sign_in}"
        )
    code = str(body.get("error") or "")
    if code == "invalid_grant":
        return AuthError(f"The Google sign-in has ended. {likely_cause(token, now)} {how_to_sign_in}")
    if code in _CLIENT_PROBLEMS:
        return AuthError(
            f"Google no longer accepts the OAuth client of this server ({code}). Check it in the Google "
            "Cloud Console under Google Auth Platform, Clients, and replace client_secret.json if you made a "
            f"new one. {how_to_sign_in}"
        )
    explanation = " ".join(str(body.get("error_description") or "").split())[:_LONGEST_MESSAGE]
    return AuthError(f"Google refused to renew the sign-in ({code}: {explanation}). {how_to_sign_in}")
