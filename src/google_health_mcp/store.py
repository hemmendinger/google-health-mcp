"""Where a secret is kept on disk: one interface with three back ends.

A secret is a name and its bytes. The Google token is one name, so a later secret needs a second name and not
a second store. Only the `auth` command writes; the server only reads.
"""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import subprocess
import sys
import tempfile
from abc import ABC, abstractmethod
from pathlib import Path
from typing import ClassVar

from .errors import HealthError

_SYSTEMD_TIMEOUT_SECONDS = 10
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class SecretError(HealthError):
    """A secret cannot be read or kept. The message says why, never what the secret is."""


class SecretStore(ABC):
    """Keeps each secret in a file of its own."""

    label: ClassVar[str]
    """What the owner is told about how the secret is protected."""
    suffix: ClassVar[str]

    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def path(self, name: str) -> Path:
        return self._folder / (name + self.suffix)

    def load(self, name: str) -> bytes:
        """The secret. Raises `FileNotFoundError` when there is none and `SecretError` when it is unusable."""
        return self._open(name, read_private(self.path(name)))

    def save(self, name: str, secret: bytes) -> None:
        write_private(self.path(name), self._seal(name, secret))

    def delete(self, name: str) -> None:
        self.path(name).unlink(missing_ok=True)

    def check(self) -> None:
        """Raise `SecretError` when this machine cannot protect and recover a secret this way."""
        dummy = b"round trip"
        if self._open("check", self._seal("check", dummy)) != dummy:
            raise SecretError("a test value did not come back unchanged")

    @abstractmethod
    def _seal(self, name: str, secret: bytes) -> bytes: ...

    @abstractmethod
    def _open(self, name: str, sealed: bytes) -> bytes: ...


class DpapiStore(SecretStore):
    """Windows encrypts the secret for the signed-in Windows user."""

    label = "Windows DPAPI, encrypted for this Windows user"
    suffix = ".bin"

    def _seal(self, name: str, secret: bytes) -> bytes:
        import win32crypt

        return bytes(
            win32crypt.CryptProtectData(
                secret, _credential_name(name), None, None, None, _CRYPTPROTECT_UI_FORBIDDEN
            )
        )

    def _open(self, name: str, sealed: bytes) -> bytes:
        import pywintypes
        import win32crypt

        try:
            _, secret = win32crypt.CryptUnprotectData(sealed, None, None, None, _CRYPTPROTECT_UI_FORBIDDEN)
        except pywintypes.error as error:
            raise SecretError("it was stored by another Windows user or on another computer") from error
        return bytes(secret)


class SystemdStore(SecretStore):
    """systemd encrypts the secret for this machine and this account.

    The secret travels only through standard input and output, never through an argument or a file. The output
    of the program is captured, because the standard output of the server is the protocol stream.
    """

    label = "systemd credential"
    suffix = ".cred"

    def _seal(self, name: str, secret: bytes) -> bytes:
        return self._run("encrypt", name, secret)

    def _open(self, name: str, sealed: bytes) -> bytes:
        return self._run("decrypt", name, sealed)

    @staticmethod
    def _run(verb: str, name: str, data: bytes) -> bytes:
        program = shutil.which("systemd-creds")
        if program is None:
            raise SecretError("the program systemd-creds is not installed")
        # systemd stores the name inside the ciphertext and refuses to decrypt under another one.
        command = [program, "--user", verb, f"--name={_credential_name(name)}", "-", "-"]
        try:
            done = subprocess.run(  # noqa: S603 - fixed arguments, no shell
                command, input=data, capture_output=True, timeout=_SYSTEMD_TIMEOUT_SECONDS, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise SecretError(f"systemd-creds {verb} did not finish ({type(error).__name__})") from error
        if done.returncode != 0:
            reason = " ".join(done.stderr.decode("utf-8", "replace").split())[:200]
            hint = " (a restored or copied machine, a renamed account and a new machine id cause this)"
            raise SecretError(
                f"systemd-creds {verb} failed with status {done.returncode}: {reason}"
                + (hint if verb == "decrypt" else "")
            )
        return done.stdout


class PlainStore(SecretStore):
    """A file that only this account can read. Written only when the owner asks for it."""

    label = "plain file, not encrypted by this server"
    suffix = ".json"

    def _seal(self, name: str, secret: bytes) -> bytes:
        return secret

    def _open(self, name: str, sealed: bytes) -> bytes:
        return sealed


def _credential_name(name: str) -> str:
    return f"google-health-{name}"


def stores_to_read(folder: Path) -> list[SecretStore]:
    """Every store that a secret can be in on this kind of machine."""
    if sys.platform == "win32":
        return [DpapiStore(folder)]
    return [SystemdStore(folder), PlainStore(folder)]


def store_to_write(folder: Path, *, plaintext: bool) -> SecretStore:
    """The store for a new secret, after checking that it works. Raises `SecretError` when it does not."""
    if sys.platform == "win32":
        if plaintext:
            raise SecretError("Windows encrypts the token, so an unencrypted file is not offered here")
        store: SecretStore = DpapiStore(folder)
    else:
        store = PlainStore(folder) if plaintext else SystemdStore(folder)
    store.check()
    return store


def tpm_support() -> str:
    """Whether systemd can bind a credential to a security chip: "yes", "no" or "unknown"."""
    program = shutil.which("systemd-analyze")
    if program is None:
        return "unknown"
    try:
        done = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            [program, "has-tpm2"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_SYSTEMD_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    # The first line is "yes", "partial" or "no"; systemd before 257 does not know the command.
    answer = done.stdout.decode("utf-8", "replace").split(maxsplit=1)
    return {"yes": "yes", "partial": "no", "no": "no"}.get(answer[0] if answer else "", "unknown")


def read_private(path: Path) -> bytes:
    """Read a file that holds a secret, and refuse one that other accounts could have read or replaced."""
    if sys.platform == "win32":
        return path.read_bytes()
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise SecretError(f"{path.name} is a symbolic link; put the file itself there") from error
        raise
    with os.fdopen(descriptor, "rb") as file:
        status = os.fstat(descriptor)
        if status.st_uid != os.geteuid():
            raise SecretError(f"{path.name} belongs to another account")
        if status.st_mode & 0o077:
            raise SecretError(
                f"{path.name} can be read by other accounts; run: chmod 600 ~/{path.parent.name}/{path.name}"
            )
        return file.read()


def write_private(path: Path, data: bytes) -> None:
    """Replace a file in one step, readable by this account only."""
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        Path(temporary).replace(path)
    except BaseException:
        with contextlib.suppress(OSError):
            Path(temporary).unlink()
        raise
    if sys.platform != "win32":
        folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)


def prepare_folder(folder: Path) -> None:
    """Create the state folder and make sure that it is private to this account."""
    if sys.platform == "win32":
        folder.mkdir(parents=True, exist_ok=True)
        return
    with contextlib.suppress(FileExistsError):
        folder.mkdir(mode=0o700, parents=True)
    status = folder.lstat()
    if folder.is_symlink() or not folder.is_dir():
        raise SecretError(f"~/{folder.name} must be a real folder, not a link or a file")
    if status.st_uid != os.geteuid():
        raise SecretError(f"~/{folder.name} belongs to another account")
    folder.chmod(0o700)
