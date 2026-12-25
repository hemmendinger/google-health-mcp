"""Keeping a secret on disk. What only one system can do is tested on that system."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from conftest import linux_only, windows_only

from google_health_mcp.store import (
    DpapiStore,
    PlainStore,
    SecretError,
    SystemdStore,
    prepare_folder,
    read_private,
    store_to_write,
    stores_to_read,
    tpm_support,
    write_private,
)

SECRET = b'{"refresh_token": "refresh-secret"}'


def test_a_secret_comes_back_unchanged(folder: Path) -> None:
    store = stores_to_read(folder)[-1]
    store.save("token", SECRET)
    assert store.load("token") == SECRET
    store.save("token", b"another")
    assert store.load("token") == b"another"
    assert [path.name for path in folder.iterdir()] == [store.path("token").name]
    store.delete("token")
    store.delete("token")
    with pytest.raises(FileNotFoundError):
        store.load("token")


def test_a_failed_write_keeps_the_old_file(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = folder / "file"
    write_private(path, b"old")

    def fail(*args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("google_health_mcp.store.os.fsync", fail)
    with pytest.raises(OSError, match="disk full"):
        write_private(path, b"new")
    assert path.read_bytes() == b"old"
    assert [each.name for each in folder.iterdir()] == ["file"]


# Windows


@windows_only
def test_windows_encrypts_the_secret(folder: Path) -> None:
    store = store_to_write(folder, plaintext=False)
    assert isinstance(store, DpapiStore)
    store.save("token", SECRET)
    assert b"refresh" not in store.path("token").read_bytes()
    assert store.path("token").name == "token.bin"


@windows_only
def test_windows_offers_no_plain_file(folder: Path) -> None:
    with pytest.raises(SecretError, match="Windows encrypts the token"):
        store_to_write(folder, plaintext=True)


@windows_only
def test_a_file_that_this_windows_user_cannot_decrypt(folder: Path) -> None:
    store = DpapiStore(folder)
    store.path("token").write_bytes(b"garbage")
    with pytest.raises(SecretError, match="another Windows user or on another computer"):
        store.load("token")


# Linux. `systemd-creds` is replaced by a small program, because the real one needs a running service.

FAKE_CREDS = f"""#!{sys.executable}
import sys
_, mode, verb, name, source, target = sys.argv
assert (mode, source, target) == ("--user", "-", "-"), sys.argv
data = sys.stdin.buffer.read()
header = name.encode() + b"\\n"
if verb == "encrypt":
    sys.stdout.buffer.write(header + data[::-1])
elif data.startswith(header):
    sys.stdout.buffer.write(data[len(header):][::-1])
else:
    sys.exit("Failed to decrypt: name does not match")
"""


@pytest.fixture
def programs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder that is the only one where programs are looked for."""
    found = tmp_path / "bin"
    found.mkdir()
    monkeypatch.setenv("PATH", str(found))
    return found


def add_program(folder: Path, name: str, text: str) -> None:
    program = folder / name
    program.write_text(text, encoding="utf-8")
    program.chmod(0o755)


@linux_only
def test_systemd_keeps_the_secret(folder: Path, programs: Path) -> None:
    add_program(programs, "systemd-creds", FAKE_CREDS)
    store = store_to_write(folder, plaintext=False)
    assert isinstance(store, SystemdStore)
    store.save("token", SECRET)
    assert b"refresh" not in store.path("token").read_bytes()
    assert store.load("token") == SECRET
    # Another name must not open it.
    store.path("other").write_bytes(store.path("token").read_bytes())
    store.path("other").chmod(0o600)
    with pytest.raises(
        SecretError, match=r"decrypt failed with status 1: .*name does not match \(a restored"
    ):
        store.load("other")


@linux_only
@pytest.mark.parametrize(
    ("program", "message"),
    [
        (None, "systemd-creds is not installed"),
        ("#!/bin/sh\necho 'unknown option --user' >&2\nexit 1\n", "status 1: unknown option --user"),
        ("#!/bin/sh\nexit 0\n", "did not come back unchanged"),
    ],
)
def test_a_system_without_a_usable_systemd(
    folder: Path, programs: Path, program: str | None, message: str
) -> None:
    if program is not None:
        add_program(programs, "systemd-creds", program)
    with pytest.raises(SecretError, match=message):
        store_to_write(folder, plaintext=False)
    assert isinstance(store_to_write(folder, plaintext=True), PlainStore)


@linux_only
@pytest.mark.parametrize(
    ("answer", "expected"),
    [("echo yes", "yes"), ("echo partial; exit 3", "no"), ("echo no; exit 1", "no"), ("exit 1", "unknown")],
)
def test_the_security_chip(programs: Path, answer: str, expected: str) -> None:
    assert tpm_support() == "unknown"
    add_program(programs, "systemd-analyze", f'#!/bin/sh\n[ "$1" = has-tpm2 ] || exit 9\n{answer}\n')
    assert tpm_support() == expected


@linux_only
def test_files_are_private_from_the_start(folder: Path) -> None:
    write_private(folder / "file", b"x")
    assert (folder / "file").stat().st_mode & 0o777 == 0o600
    assert read_private(folder / "file") == b"x"


@linux_only
def test_a_file_that_others_can_read_is_refused(folder: Path) -> None:
    write_private(folder / "file", b"x")
    (folder / "file").chmod(0o640)
    with pytest.raises(SecretError, match=r"run: chmod 600 ~/\.google-health-mcp/file"):
        read_private(folder / "file")


@linux_only
def test_a_link_is_refused(folder: Path) -> None:
    write_private(folder / "file", b"x")
    (folder / "link").symlink_to(folder / "file")
    with pytest.raises(SecretError, match="link is a symbolic link"):
        read_private(folder / "link")


@linux_only
def test_the_state_folder_is_made_private(tmp_path: Path) -> None:
    state = tmp_path / "state"
    prepare_folder(state)
    assert state.stat().st_mode & 0o777 == 0o700
    state.chmod(0o755)
    prepare_folder(state)
    assert state.stat().st_mode & 0o777 == 0o700
    (tmp_path / "link").symlink_to(state)
    (tmp_path / "file").touch()
    for name in ("link", "file"):
        with pytest.raises(SecretError, match="must be a real folder"):
            prepare_folder(tmp_path / name)
