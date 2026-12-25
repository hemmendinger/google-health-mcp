"""The `auth` command: signs the owner in to Google and stores the result.

It runs in a terminal, prints to it and waits for a browser. The server never imports this module: its
standard output is the protocol stream.
"""

from __future__ import annotations

import json
import os
import sys
import webbrowser
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests
from google_auth_oauthlib.flow import InstalledAppFlow
from oauthlib.oauth2.rfc6749.errors import OAuth2Error

from .auth import DEFAULT_PORT, TOKEN_NAME, StoredToken, read_sign_in, sign_in_hint
from .client import Deadline, HealthClient
from .errors import HealthError
from .loopback import HOST, Listener
from .scopes import BY_NAME, REQUESTED, Grant, Scope, short_name
from .store import (
    PlainStore,
    SecretError,
    SecretStore,
    SystemdStore,
    prepare_folder,
    read_private,
    store_to_write,
    stores_to_read,
    tpm_support,
)
from .times import utc_text

_BROWSER_SECONDS = 600
#: For connecting to Google and for its answer, when the code from the browser is exchanged.
_EXCHANGE_SECONDS = (5, 30)
_IDENTITY_SECONDS = 60.0
_CLIENT_FILES = "client_secret*.json"


class SignInError(HealthError):
    """The sign-in did not work."""


@dataclass(frozen=True, slots=True)
class Options:
    """The flags of the `auth` command."""

    switch_account: bool = False
    skip_scopes: Sequence[str] = ()
    port: int = DEFAULT_PORT
    open_browser: bool = True
    paste: bool = False
    plaintext_token: bool = False


@dataclass(frozen=True, slots=True)
class Terminal:
    """How the command talks to the owner."""

    say: Callable[[str], None] = lambda text: print(text, flush=True)
    ask: Callable[[str], str] = input


def run(options: Options, folder: Path, terminal: Terminal | None = None) -> int:
    """Sign in and store the result. Returns the exit code of the command."""
    terminal = terminal or Terminal()
    try:
        token, store = _sign_in(options, folder, terminal)
    except (KeyboardInterrupt, EOFError):
        terminal.say("\nCancelled. Nothing was stored.")
        return 130
    except (HealthError, OSError) as error:
        terminal.say(f"\nThe sign-in did not work, and nothing was stored.\n{error}")
        return 1
    try:
        _store(token, store, folder)
    except (HealthError, OSError) as error:
        terminal.say(f"\nGoogle accepted the sign-in, but it could not be stored: {error}")
        return 1
    _report(terminal, token, store)
    return 0


def _sign_in(options: Options, folder: Path, terminal: Terminal) -> tuple[StoredToken, SecretStore]:
    if sys.platform != "win32" and os.geteuid() == 0:
        raise SignInError("Run this as the account that runs the server, not as root.")
    scopes = _wanted_scopes(options.skip_scopes)
    prepare_folder(folder)
    client = _read_client(folder)
    store = _choose_store(folder, options)
    _explain(terminal, scopes, folder, store)

    flow = InstalledAppFlow.from_client_config(client, [scope.url for scope in scopes])
    answer = _ask_google(flow, options, terminal)
    grant = _check_grant(answer, scopes, options, terminal)
    token = _make_token(flow, answer, grant, store)
    return _check_account(flow, token, folder, options), store


def _store(token: StoredToken, store: SecretStore, folder: Path) -> None:
    """Replace the stored sign-in. One in another kind of store goes only when the new one can be read."""
    store.save(TOKEN_NAME, token.to_bytes())
    if store.load(TOKEN_NAME) != token.to_bytes():
        raise SignInError("what was written cannot be read back.")
    for other in stores_to_read(folder):
        if other.path(TOKEN_NAME) != store.path(TOKEN_NAME):
            other.delete(TOKEN_NAME)


def _wanted_scopes(skipped: Sequence[str]) -> list[Scope]:
    unknown = sorted(set(skipped) - BY_NAME.keys())
    if unknown:
        raise SignInError(
            f"There is no permission called {', '.join(unknown)}. The permissions are: {', '.join(BY_NAME)}."
        )
    wanted = [scope for scope in REQUESTED if scope.name not in skipped]
    if not wanted:
        raise SignInError("At least one permission must remain.")
    return wanted


def _read_client(folder: Path) -> dict[str, Any]:
    """The OAuth client that the owner downloaded from the Google Cloud Console."""
    found = sorted(folder.glob(_CLIENT_FILES))
    if not found:
        raise SignInError(
            f"There is no OAuth client file in {folder}. Create a client of the type Desktop app in the "
            "Google Cloud Console, download its JSON file and put it there as client_secret.json. The "
            "README has the steps."
        )
    if len(found) > 1:
        names = ", ".join(path.name for path in found)
        raise SignInError(f"There are several OAuth client files in {folder}: {names}. Leave only one.")
    path = found[0]
    if sys.platform != "win32" and path.stat().st_uid == os.geteuid():
        path.chmod(0o600)
    try:
        client: dict[str, Any] = json.loads(read_private(path))
        known = set(client["installed"]) >= {"client_id", "client_secret", "auth_uri", "token_uri"}
    except (ValueError, KeyError, TypeError) as error:
        raise SignInError(
            f"{path.name} is not the file of a Desktop app client. Clients of the type Web application do "
            "not work here."
        ) from error
    if not known:
        raise SignInError(f"{path.name} is incomplete. Download it from the Google Cloud Console again.")
    return client


def _choose_store(folder: Path, options: Options) -> SecretStore:
    try:
        return store_to_write(folder, plaintext=options.plaintext_token)
    except SecretError as error:
        if sys.platform == "win32":
            raise
        raise SignInError(
            f"This machine cannot encrypt the sign-in with systemd-creds: {error}. Either fix that (it needs "
            "systemd 256 or later), or run this command again with --plaintext-token. The sign-in is then "
            "stored in a file that only this account can read, but not encrypted: every copy of the home "
            "folder would hold a working key to your health data."
        ) from error


def _explain(terminal: Terminal, scopes: Sequence[Scope], folder: Path, store: SecretStore) -> None:
    say = terminal.say
    say(
        "This signs the server in to your Google Account. It asks Google for these permissions, all "
        "read-only:"
    )
    for scope in scopes:
        say(f"  - {scope.consent_line} ({scope.name})")
    names = {scope.name for scope in scopes}
    if "location" in names and "activity_and_fitness" not in names:
        say("Note: without activity_and_fitness the location permission is of no use.")
    say(f"\nThe sign-in is stored on this machine in {folder} ({store.label}).")
    if isinstance(store, PlainStore):
        say("It is NOT encrypted: every copy of that file is a working key to your health data.")
    say(
        "What the tools return, GPS routes, notes and names included, goes to the company that runs the AI "
        "model you use."
    )
    say("\nOn Google's pages:")
    say("  - Choose the Google Account that created the app. Any other one gets client_user_mismatch.")
    say("  - Tick every box.")
    say("  - If Google says that it hasn't verified the app, choose Advanced and go on. The app is your own.")
    say(
        "  - If an error page names a permission, press Ctrl+C here and run this again with "
        "--skip-scope NAME."
    )


def _ask_google(flow: Any, options: Options, terminal: Terminal) -> dict[str, Any]:
    """Send the owner to Google's consent page and return Google's token answer."""
    # Without this the library raises an exception that hides which permissions were refused.
    os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"  # noqa: S105 - a switch of the library, not a secret
    query = _pasted(flow, options, terminal) if options.paste else _from_browser(flow, options, terminal)
    try:
        # The library insists on https, although Google sends desktop apps to a local http address.
        flow.fetch_token(authorization_response=f"https://{HOST}/?{query}", timeout=_EXCHANGE_SECONDS)
    except requests.RequestException as error:
        raise SignInError(f"Google could not be reached ({type(error).__name__}). Try again.") from error
    except OAuth2Error as error:
        raise SignInError(f"Google did not complete the sign-in: {error}.") from error
    answer: dict[str, Any] = flow.oauth2session.token
    return answer


def _consent_page(flow: Any, port: int) -> tuple[str, str]:
    """The address of Google's consent page, and the random value that comes back with the answer."""
    flow.redirect_uri = f"http://{HOST}:{port}/"
    address, state = flow.authorization_url(prompt="consent")
    return str(address), str(state)


def _from_browser(flow: Any, options: Options, terminal: Terminal) -> str:
    """Google's answer, which the browser brings to a port of this machine."""
    try:
        listener = Listener(options.port)
    except OSError as error:
        raise SignInError(
            f"Port {options.port} cannot be used ({error.strerror}). Perhaps another sign-in is still "
            "waiting: end it, or choose another port with --port, at both ends if you use an SSH tunnel."
        ) from error
    with listener:
        address, state = _consent_page(flow, listener.port)
        terminal.say(f"\nOpen this address in your browser:\n\n{address}\n")
        if options.open_browser and sys.platform == "win32":
            webbrowser.open(address)
        answer = listener.wait(state, _BROWSER_SECONDS)
    if answer is None:
        raise SignInError(_no_answer(options))
    return answer


def _no_answer(options: Options) -> str:
    text = (
        f"No answer came back from the browser within {_BROWSER_SECONDS // 60} minutes. If the browser "
        "shows a Google error page with client_user_mismatch, run this again and choose the account that "
        "created the app. If the page names a permission, run this again with --skip-scope NAME."
    )
    if sys.platform != "win32":
        text += (
            " If it could not open the last page, the SSH tunnel is missing. "
            f"{sign_in_hint(options.skip_scopes, options.port)} You can also add --paste, which needs no "
            "tunnel."
        )
    return text


def _pasted(flow: Any, options: Options, terminal: Terminal) -> str:
    """Google's answer without listening for it: the owner copies the address that the browser ends on."""
    address, _ = _consent_page(flow, options.port)
    terminal.say(f"\nOpen this address in your browser:\n\n{address}\n")
    terminal.say(
        f"At the end the browser cannot open a page that starts with {flow.redirect_uri}. That is expected. "
        "Copy its whole address."
    )
    pasted = terminal.ask("Paste it here: ").strip()
    if not pasted.startswith(flow.redirect_uri):
        raise SignInError(f"The address must start with {flow.redirect_uri}")
    return urlsplit(pasted).query


def _check_grant(
    answer: dict[str, Any], scopes: Sequence[Scope], options: Options, terminal: Terminal
) -> Grant:
    """Make sure that the owner ticked every box, because Google also signs in with fewer permissions."""
    wanted = {scope.name for scope in scopes}
    raw = answer.get("scope")
    if raw is None:
        granted = wanted  # OAuth allows leaving them out when they are the ones that were asked for
    else:
        urls = raw.split() if isinstance(raw, str) else list(raw)
        granted = {short_name(url) or url for url in urls}
    missing = [scope for scope in scopes if scope.name not in granted]
    if missing:
        lines = "\n".join(f"  - {scope.consent_line} ({scope.name})" for scope in missing)
        flags = " ".join(f"--skip-scope {scope.name}" for scope in missing)
        raise SignInError(
            f"Google did not grant these permissions:\n{lines}\nGranted: {', '.join(sorted(granted))}.\n"
            f"Run this again and tick every box. To go on without them, add: {flags}"
        )
    extra = sorted(granted - wanted)
    if extra:
        terminal.say(f"Note: Google also granted permissions that were not asked for: {', '.join(extra)}.")
    return Grant(frozenset(wanted), frozenset(options.skip_scopes))


def _make_token(flow: Any, answer: dict[str, Any], grant: Grant, store: SecretStore) -> StoredToken:
    credentials = flow.credentials
    if not credentials.refresh_token:
        raise SignInError("Google sent no refresh token, so the sign-in would end within an hour. Try again.")
    expires_in = answer.get("refresh_token_expires_in")
    return StoredToken(
        refresh_token=credentials.refresh_token,
        client_id=credentials.client_id,
        client_secret=credentials.client_secret,
        health_user_id="",
        grant=grant,
        created_at=datetime.now(UTC).replace(microsecond=0),
        expires_in=None if expires_in is None else int(expires_in),
        tpm=tpm_support() if isinstance(store, SystemdStore) else None,
    )


def _check_account(flow: Any, token: StoredToken, folder: Path, options: Options) -> StoredToken:
    """Ask Google whose data this sign-in reads, and refuse a silent change to another account."""
    with closing(HealthClient(flow.credentials, token, deadline=Deadline(_IDENTITY_SECONDS))) as client:
        identity = client.identity()
    user = str(identity.get("healthUserId") or "")
    if not user:
        raise SignInError("Google did not say whose data this sign-in reads.")
    before = read_sign_in(folder).token
    if before is not None and before.health_user_id != user and not options.switch_account:
        raise SignInError(
            f"This is another Google Health account ({user}) than the one signed in so far "
            f"({before.health_user_id}). Choose the right account in the browser, or add --switch-account."
        )
    return replace(token, health_user_id=user)


def _report(terminal: Terminal, token: StoredToken, store: SecretStore) -> None:
    say = terminal.say
    say("\nSigned in.")
    say(f"  Google Health user: {token.health_user_id}")
    say(f"  Created: {utc_text(token.created_at)}")
    say(f"  Stored as: {store.label}")
    if token.expires_in is not None:
        days = token.expires_in / 86_400
        say(
            f"Warning: Google ends this sign-in after {days:.0f} days. It does that when access was given "
            'for a limited time, and to apps of the user type External with the status "Testing". The README '
            "has the set-up that avoids it."
        )
    say("A running server uses the new sign-in from its next call on.")
