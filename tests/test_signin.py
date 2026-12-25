"""The `auth` command, with Google's real client library in front of the fake Google."""

from __future__ import annotations

import http.client
import json
import re
import socket
import sys
import threading
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
import requests
from conftest import ALL_SCOPES, linux_only, make_token, store_token, windows_only
from fake_google import USER, FakeGoogle, error_answer

from google_health_mcp import signin, store
from google_health_mcp.auth import SignInStatus, StoredToken, read_sign_in
from google_health_mcp.scopes import REQUESTED, Grant
from google_health_mcp.signin import Options, Terminal
from google_health_mcp.store import PlainStore, SystemdStore, stores_to_read, write_private

CLIENT = {
    "installed": {
        "client_id": "client-id",
        "client_secret": "client-secret",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": ["http://localhost"],
    }
}
SCOPE_URLS = " ".join(scope.url for scope in REQUESTED)
#: systemd does not work in the test environment, so the tests store what this platform always can.
PLAINTEXT = sys.platform != "win32"


@pytest.fixture
def client_file(folder: Path) -> Path:
    path = folder / "client_secret_123.apps.googleusercontent.com.json"
    write_private(path, json.dumps(CLIENT).encode())
    return path


def exchange(google: FakeGoogle, scope: str | None = SCOPE_URLS, **more: Any) -> None:
    """Make the token service answer the next request with a new sign-in."""
    answer = {
        "access_token": "access-new",
        "refresh_token": "new-refresh-secret",
        "expires_in": 3599,
        "token_type": "Bearer",
        **more,
    }
    if scope is not None:
        answer["scope"] = scope
    google.token_answers.append((200, {"Content-Type": "application/json"}, json.dumps(answer)))


class Owner:
    """The person at the terminal, who copies the address that the browser ended on."""

    def __init__(self, answer: Callable[[str], str] | None = None) -> None:
        self.lines: list[str] = []
        self._answer = answer or self.approve

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    @property
    def consent(self) -> dict[str, list[str]]:
        """The arguments of the address that leads to Google's consent page."""
        (address,) = re.findall(r"^https://accounts\.google\.com\S+", self.text, re.MULTILINE)
        return parse_qs(urlsplit(address).query)

    def approve(self, prompt: str) -> str:
        state = self.consent["state"][0]
        return f"  http://127.0.0.1:8765/?{urlencode({'state': state, 'code': 'a-code', 'scope': 'x'})}\n"

    def run(self, folder: Path, **options: Any) -> int:
        values = {"paste": True, "plaintext_token": PLAINTEXT, **options}
        return signin.run(Options(**values), folder, Terminal(self.lines.append, self._answer))


def stored(folder: Path) -> StoredToken:
    state = read_sign_in(folder)
    assert state.status is SignInStatus.OK
    assert state.token is not None
    return state.token


@pytest.mark.usefixtures("client_file")
class TestSignIn:
    def test_a_first_sign_in(self, folder: Path, google: FakeGoogle) -> None:
        exchange(google)
        owner = Owner()
        assert owner.run(folder) == 0
        token = stored(folder)
        assert (token.refresh_token, token.client_id, token.client_secret) == (
            "new-refresh-secret",
            "client-id",
            "client-secret",
        )
        assert token.health_user_id == USER
        assert token.grant == ALL_SCOPES
        assert token.expires_in is None

        consent = owner.consent
        assert consent["scope"] == [SCOPE_URLS]
        assert consent["redirect_uri"] == ["http://127.0.0.1:8765/"]
        assert (consent["access_type"], consent["prompt"]) == (["offline"], ["consent"])
        assert consent["code_challenge_method"] == ["S256"]
        assert google.token_requests[0]["code"] == "a-code"
        assert google.token_requests[0]["redirect_uri"] == "http://127.0.0.1:8765/"

        assert "goes to the company that runs the AI model you use" in owner.text
        for scope in REQUESTED:
            assert scope.consent_line in owner.text
        assert f"Google Health user: {USER}" in owner.text
        for secret in ("new-refresh-secret", "client-secret", "access-new"):
            assert secret not in owner.text

    def test_permissions_can_be_left_out(self, folder: Path, google: FakeGoogle) -> None:
        kept = [scope for scope in REQUESTED if scope.name not in {"ecg", "irn"}]
        exchange(google, " ".join(scope.url for scope in kept))
        owner = Owner()
        assert owner.run(folder, skip_scopes=["ecg", "irn"]) == 0
        assert "ecg" not in owner.consent["scope"][0]
        assert stored(folder).grant == Grant(
            frozenset(scope.name for scope in kept), frozenset({"ecg", "irn"})
        )

    def test_a_box_that_was_not_ticked_stores_nothing(self, folder: Path, google: FakeGoogle) -> None:
        exchange(google, SCOPE_URLS.replace(REQUESTED[3].url, "").replace(REQUESTED[5].url, ""))
        owner = Owner()
        assert owner.run(folder) == 1
        assert read_sign_in(folder).status is SignInStatus.MISSING
        assert "See your Google Health ECG data (ecg)" in owner.text
        assert "--skip-scope ecg --skip-scope location" in owner.text

    def test_an_extra_permission_is_only_mentioned(self, folder: Path, google: FakeGoogle) -> None:
        exchange(google, f"{SCOPE_URLS} openid")
        owner = Owner()
        assert owner.run(folder) == 0
        assert "were not asked for: openid" in owner.text
        assert stored(folder).grant == ALL_SCOPES

    def test_an_answer_without_permissions_means_all_of_them(self, folder: Path, google: FakeGoogle) -> None:
        exchange(google, scope=None)
        assert Owner().run(folder) == 0
        assert stored(folder).grant == ALL_SCOPES

    def test_a_sign_in_that_will_end_is_announced(self, folder: Path, google: FakeGoogle) -> None:
        exchange(google, refresh_token_expires_in=604_800)
        owner = Owner()
        assert owner.run(folder) == 0
        assert "Google ends this sign-in after 7 days" in owner.text
        assert stored(folder).expires_in == 604_800

    def test_another_account_needs_a_flag(self, folder: Path, google: FakeGoogle) -> None:
        store_token(folder, make_token(health_user_id="2222"))
        exchange(google)
        owner = Owner()
        assert owner.run(folder) == 1
        assert f"another Google Health account ({USER}) than the one signed in so far (2222)" in owner.text
        assert stored(folder).health_user_id == "2222"
        exchange(google)
        assert Owner().run(folder, switch_account=True) == 0
        assert stored(folder).health_user_id == USER

    def test_an_unreadable_old_sign_in_does_not_stop_a_new_one(
        self, folder: Path, google: FakeGoogle
    ) -> None:
        write_private(stores_to_read(folder)[-1].path("token"), b"garbage")
        exchange(google)
        assert Owner().run(folder) == 0
        assert stored(folder).health_user_id == USER

    def test_a_denied_consent(self, folder: Path) -> None:
        owner = Owner(
            lambda _: f"http://127.0.0.1:8765/?error=access_denied&state={owner.consent['state'][0]}"
        )
        assert owner.run(folder) == 1
        assert "Google did not complete the sign-in: (access_denied)" in owner.text

    @pytest.mark.parametrize(
        ("pasted", "message"),
        [
            ("https://evil.example/?code=1&state=2", "must start with http://127.0.0.1:8765/"),
            ("http://127.0.0.1:8765.evil.example/?code=1", "must start with"),
            ("http://[127.0.0.1:8765/?code=1", "must start with"),
            ("http://127.0.0.1:8765/?code=1&state=wrong", "mismatching_state"),
            ("http://127.0.0.1:8765/", "did not complete the sign-in"),
            ("", "must start with"),
        ],
    )
    def test_a_wrong_address_is_refused(
        self, folder: Path, google: FakeGoogle, pasted: str, message: str
    ) -> None:
        owner = Owner(lambda _: pasted)
        assert owner.run(folder) == 1
        assert message in owner.text
        assert google.token_requests == []

    def test_google_refuses_the_code(self, folder: Path, google: FakeGoogle) -> None:
        body = '{"error": "invalid_grant", "error_description": "Malformed auth code."}'
        google.token_answers.append((400, {"Content-Type": "application/json"}, body))
        owner = Owner()
        assert owner.run(folder) == 1
        assert "(invalid_grant) Malformed auth code." in owner.text

    def test_no_connection(self, folder: Path, google: FakeGoogle) -> None:
        google.token_answers.append(requests.ConnectionError("no route"))
        owner = Owner()
        assert owner.run(folder) == 1
        assert "Google could not be reached (ConnectionError)" in owner.text

    def test_google_health_refuses_a_permission(self, folder: Path, google: FakeGoogle) -> None:
        exchange(google)
        google.fail("identity", error_answer(403, "Not allowed.", "DISALLOWED_OAUTH_SCOPES"))
        owner = Owner()
        assert owner.run(folder) == 1
        assert "leave that permission out with `--skip-scope NAME`" in owner.text
        assert read_sign_in(folder).status is SignInStatus.MISSING

    def test_an_account_without_google_health(self, folder: Path, google: FakeGoogle) -> None:
        exchange(google)
        google.fail("identity", error_answer(400, "No.", "ACCOUNT_NOT_LINKED"))
        owner = Owner()
        assert owner.run(folder) == 1
        assert "Sign in to the Google Health app with the same account once" in owner.text

    def test_an_answer_without_a_refresh_token(self, folder: Path, google: FakeGoogle) -> None:
        exchange(google, refresh_token=None)
        owner = Owner()
        assert owner.run(folder) == 1
        assert "no refresh token" in owner.text

    @pytest.mark.parametrize("ending", [KeyboardInterrupt, EOFError])
    def test_cancelling(self, folder: Path, ending: type[BaseException]) -> None:
        def end(prompt: str) -> str:
            raise ending

        owner = Owner(end)
        assert owner.run(folder) == 130
        assert "Cancelled. Nothing was stored." in owner.text

    @pytest.mark.parametrize(
        ("skipped", "message"),
        [(["sleeep"], "no permission called sleeep"), ([scope.name for scope in REQUESTED], "At least one")],
    )
    def test_impossible_choices(self, folder: Path, skipped: list[str], message: str) -> None:
        owner = Owner()
        assert owner.run(folder, skip_scopes=skipped) == 1
        assert message in owner.text

    # With a listener

    def test_the_browser_answers_by_itself(self, folder: Path, google: FakeGoogle) -> None:
        exchange(google)
        owner = Owner()
        codes: list[int] = []
        command = threading.Thread(
            target=lambda: codes.append(owner.run(folder, paste=False, port=0, open_browser=False))
        )
        command.start()
        end = time.monotonic() + 20
        while "https://accounts.google.com" not in owner.text:
            assert time.monotonic() < end, f"no address was printed: {owner.text}"
            time.sleep(0.02)
        consent = owner.consent
        target = urlsplit(consent["redirect_uri"][0])
        assert target.hostname == "127.0.0.1"
        browser = http.client.HTTPConnection("127.0.0.1", target.port, timeout=10)
        browser.request("GET", f"/?{urlencode({'state': consent['state'][0], 'code': 'a-code'})}")
        answer = browser.getresponse()
        assert b"Go back to the terminal" in answer.read()
        browser.close()
        command.join(20)
        assert codes == [0], owner.text
        assert stored(folder).refresh_token == "new-refresh-secret"

    def test_nobody_answers(self, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(signin, "_BROWSER_SECONDS", 0.1)
        owner = Owner()
        assert owner.run(folder, paste=False, port=0, open_browser=False, skip_scopes=["ecg"]) == 1
        assert "No answer came back from the browser" in owner.text
        assert "--skip-scope NAME" in owner.text
        if sys.platform != "win32":
            assert "auth --skip-scope ecg --port 0" in owner.text

    @windows_only
    def test_windows_opens_the_browser(self, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        opened: list[str] = []
        monkeypatch.setattr(webbrowser, "open", opened.append)
        monkeypatch.setattr(signin, "_BROWSER_SECONDS", 0.1)
        owner = Owner()
        assert owner.run(folder, paste=False, port=0) == 1
        assert len(opened) == 1
        assert opened[0] in owner.text

    def test_a_port_that_is_taken(self, folder: Path) -> None:
        with socket.create_server(("127.0.0.1", 0)) as taken:
            port = taken.getsockname()[1]
            owner = Owner()
            assert owner.run(folder, paste=False, port=port, open_browser=False) == 1
        assert f"Port {port} cannot be used" in owner.text

    # Where it is stored

    def test_a_sign_in_that_cannot_be_written(
        self, folder: Path, google: FakeGoogle, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def full(path: Path, data: bytes) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(store, "write_private", full)
        exchange(google)
        owner = Owner()
        assert owner.run(folder) == 1
        assert "it could not be stored: [Errno 28] No space left on device" in owner.text
        assert "Signed in" not in owner.text

    @linux_only
    def test_the_old_sign_in_stays_until_the_new_one_can_be_read(
        self, folder: Path, google: FakeGoogle, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write_private(SystemdStore(folder).path("token"), b"old")
        monkeypatch.setattr(PlainStore, "_open", lambda self, name, sealed: b"something else")
        monkeypatch.setattr(PlainStore, "check", lambda self: None)
        exchange(google)
        owner = Owner()
        assert owner.run(folder, plaintext_token=True) == 1
        assert "it could not be stored: what was written cannot be read back" in owner.text
        assert SystemdStore(folder).path("token").exists()

    @linux_only
    def test_without_systemd_the_owner_has_to_agree_to_a_plain_file(
        self, folder: Path, google: FakeGoogle, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("PATH", str(tmp_path))
        owner = Owner()
        assert owner.run(folder, plaintext_token=False) == 1
        assert "systemd-creds is not installed" in owner.text
        assert "--plaintext-token" in owner.text
        exchange(google)
        owner = Owner()
        assert owner.run(folder, plaintext_token=True) == 0
        assert "It is NOT encrypted" in owner.text

    @linux_only
    def test_a_new_sign_in_removes_the_one_in_another_store(self, folder: Path, google: FakeGoogle) -> None:
        write_private(SystemdStore(folder).path("token"), b"old")
        exchange(google)
        assert Owner().run(folder, plaintext_token=True) == 0
        assert not SystemdStore(folder).path("token").exists()
        assert PlainStore(folder).path("token").exists()

    @linux_only
    def test_a_downloaded_client_file_becomes_private(
        self, folder: Path, client_file: Path, google: FakeGoogle
    ) -> None:
        client_file.chmod(0o644)
        exchange(google)
        assert Owner().run(folder) == 0
        assert client_file.stat().st_mode & 0o777 == 0o600

    @windows_only
    def test_windows_offers_no_plain_file(self, folder: Path) -> None:
        owner = Owner()
        assert owner.run(folder, plaintext_token=True) == 1
        assert "Windows encrypts the token" in owner.text


# The OAuth client file


def test_a_missing_client_file(folder: Path) -> None:
    owner = Owner()
    assert owner.run(folder) == 1
    assert "There is no OAuth client file" in owner.text


def test_two_client_files(folder: Path, client_file: Path) -> None:
    write_private(folder / "client_secret.json", client_file.read_bytes())
    owner = Owner()
    assert owner.run(folder) == 1
    assert "several OAuth client files" in owner.text


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ({"web": CLIENT["installed"]}, "not the file of a Desktop app client"),
        ({"installed": {"client_id": "x"}}, "is incomplete"),
        ([], "not the file of a Desktop app client"),
        (None, "not the file of a Desktop app client"),
    ],
)
def test_a_wrong_client_file(folder: Path, content: Any, message: str) -> None:
    write_private(folder / "client_secret.json", b"" if content is None else json.dumps(content).encode())
    owner = Owner()
    assert owner.run(folder) == 1
    assert message in owner.text
