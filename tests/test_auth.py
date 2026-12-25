"""The stored sign-in as the server reads it."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from conftest import linux_only, make_token, store_token, windows_only

from google_health_mcp.auth import SignIn, SignInStatus, StoredToken, read_sign_in, sign_in_hint
from google_health_mcp.errors import AuthError
from google_health_mcp.scopes import Grant
from google_health_mcp.store import PlainStore, SystemdStore, stores_to_read, write_private


def test_a_token_survives_storing() -> None:
    token = make_token(Grant(frozenset({"sleep"}), frozenset({"ecg"})), expires_in=604_800, tpm="no")
    assert StoredToken.from_bytes(token.to_bytes()) == token


def test_a_token_does_not_show_its_secrets() -> None:
    text = repr(make_token())
    for secret in ("refresh-secret", "client-secret", "client-id", "1111111111"):
        assert secret not in text


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"[]",
        b"{}",
        b"\xff",
        json.dumps({**json.loads(make_token().to_bytes()), "created_at": "2026-01-01T00:00:00"}).encode(),
        json.dumps({**json.loads(make_token().to_bytes()), "granted_scopes": None}).encode(),
    ],
)
def test_broken_tokens_are_refused(data: bytes) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - the text comes from several places
        StoredToken.from_bytes(data)


def test_without_a_file_nobody_is_signed_in(folder: Path) -> None:
    state = read_sign_in(folder)
    assert state.status is SignInStatus.MISSING
    with pytest.raises(AuthError, match=r"no Google sign-in on this machine yet\. To sign in, run"):
        SignIn(folder).require()


def test_a_broken_file_is_reported_without_its_content(folder: Path) -> None:
    stores_to_read(folder)[-1].save("token", b'{"refresh_token": "refresh-secret"}')
    state = read_sign_in(folder)
    assert state.status is SignInStatus.UNREADABLE
    assert (
        state.problem == "The stored Google sign-in cannot be used: a field is missing or has the wrong type."
    )


def test_the_file_is_read_again_only_after_a_change(folder: Path) -> None:
    sign_in = SignIn(folder)
    assert sign_in.state().status is SignInStatus.MISSING
    store_token(folder)
    credentials, token = sign_in.require()
    again, same = sign_in.require()
    assert same is token
    assert again is credentials, "the access token is shared"
    store_token(folder, make_token(refresh_token="another"))
    credentials, token = sign_in.require()
    assert credentials is not again
    assert token.refresh_token == "another"
    stores_to_read(folder)[-1].delete("token")
    assert sign_in.state().status is SignInStatus.MISSING


@linux_only
def test_the_newer_of_two_files_wins(folder: Path) -> None:
    write_private(SystemdStore(folder).path("token"), b"cannot be decrypted here")
    PlainStore(folder).save("token", make_token().to_bytes())
    os.utime(SystemdStore(folder).path("token"), (1, 1))
    state = read_sign_in(folder)
    assert state.status is SignInStatus.OK
    assert state.ignored_file == "token.cred"
    os.utime(PlainStore(folder).path("token"), (0, 0))
    assert read_sign_in(folder).status is SignInStatus.UNREADABLE


@windows_only
def test_the_hint_on_windows_is_a_local_command() -> None:
    hint = sign_in_hint()
    assert str(Path(sys.executable).parent) in hint
    assert hint.endswith("auth")
    assert "ssh" not in hint
    assert sign_in_hint({"irn", "ecg"}).endswith("auth --skip-scope ecg --skip-scope irn")


@linux_only
def test_the_hint_on_linux_is_an_ssh_command() -> None:
    hint = sign_in_hint()
    assert "ssh -t -o ExitOnForwardFailure=yes -L 8765:127.0.0.1:8765 health-admin " in hint
    assert hint.endswith("google-health-mcp auth")
    hint = sign_in_hint({"irn"}, 9999)
    assert "-L 9999:127.0.0.1:9999 health-admin " in hint
    assert hint.endswith("google-health-mcp auth --skip-scope irn --port 9999")
