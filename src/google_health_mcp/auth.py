"""The stored Google sign-in, as the server uses it.

The server only reads what the `auth` command stored. Making a sign-in needs a browser and a terminal; that is
in `signin.py`, which the server never imports.
"""

from __future__ import annotations

import json
import shlex
import sys
import sysconfig
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from google.oauth2.credentials import Credentials

from .config import state_folder
from .errors import AuthError
from .scopes import Grant
from .store import SecretError, stores_to_read
from .times import utc_text

TOKEN_NAME = "token"  # noqa: S105 - the name of the file, not a secret
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105

#: The port that `auth` listens on for Google's answer, at both ends of the SSH tunnel.
DEFAULT_PORT = 8765
#: The SSH alias that the README sets up for the owner's own logins to the server.
ADMIN_ALIAS = "health-admin"


@dataclass(frozen=True, slots=True)
class StoredToken:
    """Everything needed to act for the owner. The fields that are secret are left out of its `repr`."""

    refresh_token: str = field(repr=False)
    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    health_user_id: str = field(repr=False)
    grant: Grant
    created_at: datetime
    expires_in: int | None = None
    """Seconds until Google ends this sign-in, when Google said that it will."""
    tpm: str | None = None
    """What `store.tpm_support` said when the token was stored through systemd."""

    def to_bytes(self) -> bytes:
        return json.dumps(
            {
                "refresh_token": self.refresh_token,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "health_user_id": self.health_user_id,
                "granted_scopes": sorted(self.grant.granted),
                "skipped_scopes": sorted(self.grant.skipped),
                "created_at": self.created_at.isoformat(),
                "refresh_token_expires_in": self.expires_in,
                "tpm": self.tpm,
            },
            indent=1,
        ).encode()

    @classmethod
    def from_bytes(cls, data: bytes) -> StoredToken:
        """Raises `ValueError` when this is not a token that `to_bytes` wrote."""
        try:
            values: dict[str, Any] = json.loads(data)
            created_at = datetime.fromisoformat(values["created_at"])
            if created_at.tzinfo is None:
                raise ValueError("the creation time has no offset")
            return cls(
                refresh_token=str(values["refresh_token"]),
                client_id=str(values["client_id"]),
                client_secret=str(values["client_secret"]),
                health_user_id=str(values["health_user_id"]),
                grant=Grant(frozenset(values["granted_scopes"]), frozenset(values["skipped_scopes"])),
                created_at=created_at,
                expires_in=values.get("refresh_token_expires_in"),
                tpm=values.get("tpm"),
            )
        except (KeyError, TypeError, AttributeError) as error:
            raise ValueError("a field is missing or has the wrong type") from error

    def credentials(self) -> Credentials:
        """Credentials that get and renew their short-lived access token by themselves.

        No scope list is given, so a renewal asks for exactly what was granted.
        """
        return Credentials(
            token=None,
            refresh_token=self.refresh_token,
            token_uri=TOKEN_URL,
            client_id=self.client_id,
            client_secret=self.client_secret,
        )


class SignInStatus(StrEnum):
    OK = "ok"
    MISSING = "missing"
    UNREADABLE = "unreadable"


@dataclass(frozen=True, slots=True)
class SignInState:
    """What is stored on this machine, usable or not."""

    status: SignInStatus
    token: StoredToken | None = None
    store: str | None = None
    problem: str | None = None
    ignored_file: str | None = None
    """An older token file of another kind that is still there."""


def read_sign_in(folder: Path) -> SignInState:
    """Read the stored sign-in. A missing or unusable one is reported, never raised."""
    found = []
    for store in stores_to_read(folder):
        try:
            found.append((store.path(TOKEN_NAME).stat().st_mtime_ns, store))
        except OSError:
            continue
    if not found:
        return SignInState(SignInStatus.MISSING, problem="There is no Google sign-in on this machine yet.")
    found.sort(key=lambda pair: pair[0], reverse=True)
    store = found[0][1]
    ignored = found[1][1].path(TOKEN_NAME).name if len(found) > 1 else None
    try:
        token = StoredToken.from_bytes(store.load(TOKEN_NAME))
    except FileNotFoundError:
        return SignInState(SignInStatus.MISSING, problem="There is no Google sign-in on this machine yet.")
    except (SecretError, OSError, ValueError) as error:
        why = str(error) if isinstance(error, SecretError | ValueError) else type(error).__name__
        return SignInState(
            SignInStatus.UNREADABLE,
            store=store.label,
            problem=f"The stored Google sign-in cannot be used: {why}.",
            ignored_file=ignored,
        )
    return SignInState(SignInStatus.OK, token, _describe_store(store.label, token), ignored_file=ignored)


def _describe_store(label: str, token: StoredToken) -> str:
    detail = {"yes": ", TPM-bound", "no": ", host key only", "unknown": ", key type unknown"}
    return label + detail.get(token.tpm or "", "")


class SignIn:
    """The sign-in that one server process uses.

    It reads the token file again whenever the file changed, so a new sign-in works without a restart. All
    calls share the short-lived access token, which is only ever kept in memory.
    """

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._lock = threading.Lock()
        self._signature: tuple[tuple[str, int, int], ...] = ()
        self._current: tuple[SignInState, Credentials | None] | None = None

    def state(self) -> SignInState:
        return self._read()[0]

    def require(self) -> tuple[Credentials, StoredToken]:
        """The shared credentials and the token behind them. Raises `AuthError` without a usable sign-in."""
        state, credentials = self._read()
        if credentials is None or state.token is None:
            raise AuthError(f"{state.problem} {sign_in_hint()}")
        return credentials, state.token

    def _read(self) -> tuple[SignInState, Credentials | None]:
        with self._lock:
            signature = self._file_signature()
            if self._current is None or signature != self._signature:
                state = read_sign_in(self._folder)
                credentials = state.token.credentials() if state.token is not None else None
                self._current = (state, credentials)
                self._signature = signature
            current = self._current
            if current[1] is None:
                # A failure can be passing, so it is looked at again on the next call.
                self._current = None
            return current

    def _file_signature(self) -> tuple[tuple[str, int, int], ...]:
        signature = []
        for store in stores_to_read(self._folder):
            path = store.path(TOKEN_NAME)
            try:
                status = path.stat()
            except OSError:
                continue
            signature.append((path.name, status.st_mtime_ns, status.st_size))
        return tuple(signature)


def sign_in_hint(skipped: Iterable[str] = (), port: int = DEFAULT_PORT) -> str:
    """How the owner signs in, as a command that works from any folder.

    `skipped` are the permissions that the owner left out so far; the command leaves them out again. On Linux
    the server is remote and the command runs on the owner's own computer; it forwards the port that Google's
    answer arrives on. The real host name is never part of it.
    """
    launcher = Path(sysconfig.get_path("scripts")) / "google-health-mcp"
    arguments = "auth" + "".join(f" --skip-scope {name}" for name in sorted(skipped))
    if port != DEFAULT_PORT:
        arguments += f" --port {port}"
    if sys.platform == "win32":
        command = f'& "{launcher}" {arguments}' if " " in str(launcher) else f"{launcher} {arguments}"
        return f"To sign in, run this in a terminal on the computer that runs the server: {command}"
    home = state_folder().parent
    shown = launcher.relative_to(home) if launcher.is_relative_to(home) else launcher
    return (
        "To sign in, run this on your own computer: ssh -t -o ExitOnForwardFailure=yes "
        f"-L {port}:127.0.0.1:{port} {ADMIN_ALIAS} {shlex.quote(str(shown))} {arguments}"
    )


def likely_cause(token: StoredToken, now: datetime) -> str:
    """Why Google may have ended a sign-in, judged from what was stored with it."""
    age = now - token.created_at
    created = f"It was made on {utc_text(token.created_at)}."
    if token.expires_in is not None or timedelta(days=6) <= age <= timedelta(days=8):
        return (
            f"{created} Google ends a sign-in after 7 days while the Google Cloud project's publishing "
            'status is "Testing", or when access was given for a limited time.'
        )
    if age > timedelta(days=180):
        return (
            f"{created} Google ends a sign-in that went unused for about six months; otherwise access was "
            "removed in the Google Account."
        )
    return f"{created} Access was probably removed in the Google Account."
