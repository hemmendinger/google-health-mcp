"""The set-up scripts for the Linux machine, run in a home folder of their own.

What they fetch from the internet is replaced: `curl` hands out an installer that installs a stand-in for uv,
and the repository they update from is a local one.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import linux_only
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet

from google_health_mcp.config import state_folder

PROJECT = Path(__file__).parents[1]
DEPLOY = PROJECT / "deploy"
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIO0H2VzZTgWnO5dVDSyGqNVQ1hXeNNNIOAyJBdqyEHCr"


def test_the_installed_uv_satisfies_the_project() -> None:
    project = tomllib.loads((PROJECT / "pyproject.toml").read_text(encoding="utf-8"))
    version = (DEPLOY / "uv-version").read_text(encoding="utf-8").strip()
    assert version in SpecifierSet(project["tool"]["uv"]["required-version"])
    (build_tool,) = map(Requirement, project["build-system"]["requires"])
    assert build_tool.name == "uv_build"
    assert version in build_tool.specifier, "uv would download a build tool that uv.lock does not cover"


def test_the_scripts_have_unix_line_ends() -> None:
    for script in DEPLOY.glob("*.sh"):
        assert b"\r" not in script.read_bytes(), script.name


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    return folder


def run(script: Path, *arguments: str, given: str = "") -> subprocess.CompletedProcess[str]:
    command = ["sh", str(script), *arguments]
    return subprocess.run(command, input=given, capture_output=True, text=True, check=False)


# add-app-key.sh


@pytest.fixture
def add_key(home: Path) -> Path:
    """The script in an installed checkout."""
    if shutil.which("ssh-keygen") is None:
        pytest.skip("needs ssh-keygen")
    shutil.copytree(DEPLOY, home / "google-health-mcp" / "deploy")
    launcher = home / "google-health-mcp" / ".venv" / "bin" / "google-health-mcp"
    launcher.parent.mkdir(parents=True)
    launcher.touch(mode=0o755)
    return home / "google-health-mcp" / "deploy" / "add-app-key.sh"


@linux_only
def test_an_app_key_can_only_start_the_server(add_key: Path, home: Path) -> None:
    keys = home / ".ssh" / "authorized_keys"
    keys.parent.mkdir()
    keys.write_text("ssh-ed25519 AAAAadmin admin without a line end")
    (home / "app.pub").write_text(f"{KEY} my laptop\r\n")
    done = run(add_key, str(home / "app.pub"))
    assert done.returncode == 0, done.stderr
    assert "can only start the server" in done.stdout
    assert keys.read_text().splitlines() == [
        "ssh-ed25519 AAAAadmin admin without a line end",
        f'restrict,command="{home}/google-health-mcp/.venv/bin/google-health-mcp serve" {KEY} my laptop',
    ]
    assert keys.stat().st_mode & 0o777 == 0o600
    assert keys.parent.stat().st_mode & 0o777 == 0o700
    again = run(add_key, given=f"{KEY} the same key with another comment\n")
    assert again.returncode == 1
    assert "already" in again.stderr
    assert len(keys.read_text().splitlines()) == 2


@linux_only
@pytest.mark.parametrize(
    ("given", "message"),
    [
        ("", "must start with ssh-ed25519"),
        (f"{KEY}\n{KEY}\n", "exactly one key"),
        (f'command="sh" {KEY}\n', "must start with ssh-ed25519"),
        (f" {KEY}\n", "must start with ssh-ed25519"),
        ("ssh-ed25519 garbage\n", "not a valid key"),
        ("ssh-rsa AAAAB3NzaC1yc2E x\n", "must start with ssh-ed25519"),
        ("-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n", "the private key"),
    ],
)
def test_other_input_adds_nothing(add_key: Path, home: Path, given: str, message: str) -> None:
    done = run(add_key, given=given)
    assert done.returncode == 1
    assert message in done.stderr
    assert not (home / ".ssh" / "authorized_keys").exists()


@linux_only
def test_a_key_needs_an_installed_server(add_key: Path) -> None:
    (add_key.parents[1] / ".venv" / "bin" / "google-health-mcp").unlink()
    done = run(add_key, given=KEY)
    assert "not installed yet" in done.stderr


# install.sh

FAKE_CURL = """#!/bin/sh
echo "curl $*" >>"$LOG"
while [ $# -gt 1 ]; do
    [ "$1" = --output ] && cat >"$2" <<'END'
mkdir -p "$UV_INSTALL_DIR"
cp "$STAND_IN" "$UV_INSTALL_DIR/uv"
echo "installer UV_NO_MODIFY_PATH=$UV_NO_MODIFY_PATH" >>"$LOG"
END
    shift
done
"""
FAKE_UV = """#!/bin/sh
[ "$1" = --version ] && echo "uv $(cat "$VERSION") (x 2026-01-01)" && exit
echo "uv $*" >>"$LOG"
[ "$1" = sync ] || exit 0
mkdir -p .venv/bin
printf '#!/bin/sh\\necho 0.0.0\\n' >.venv/bin/python
chmod 755 .venv/bin/python
"""


def git(folder: Path, *arguments: str) -> str:
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
    command = ["git", "-C", str(folder), *identity, *arguments]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()


class Machine:
    """A server machine with a checkout of a repository that has two commits."""

    def __init__(self, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.home = home
        self.origin = home.parent / "origin"
        shutil.copytree(DEPLOY, self.origin / "deploy")
        git(self.origin, "init", "--quiet", "--initial-branch=main")
        self.commits = [self.commit("first"), self.commit("second")]
        self.checkout = home / "google-health-mcp"
        git(home, "clone", "--quiet", str(self.origin), str(self.checkout))
        programs = home.parent / "programs"
        programs.mkdir()
        for name, text in (("curl", FAKE_CURL), ("stand-in", FAKE_UV)):
            (programs / name).write_text(text)
            (programs / name).chmod(0o755)
        self.log = home.parent / "log"
        monkeypatch.setenv("PATH", f"{programs}:{os.environ['PATH']}")
        monkeypatch.setenv("LOG", str(self.log))
        monkeypatch.setenv("STAND_IN", str(programs / "stand-in"))
        monkeypatch.setenv("VERSION", str(self.origin / "deploy" / "uv-version"))

    def commit(self, message: str) -> str:
        (self.origin / "file").write_text(message)
        git(self.origin, "add", ".")
        git(self.origin, "commit", "--quiet", "-m", message)
        return git(self.origin, "rev-parse", "HEAD")

    def install(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        self.log.write_text("")
        return run(self.checkout / "deploy" / "install.sh", *arguments)

    @property
    def installed(self) -> str:
        return git(self.checkout, "rev-parse", "HEAD")


@pytest.fixture
def machine(home: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    if shutil.which("git") is None or shutil.which("pgrep") is None:
        pytest.skip("needs git and pgrep")
    return Machine(home, monkeypatch)


@linux_only
def test_installing_and_updating(machine: Machine) -> None:
    done = machine.install()
    assert done.returncode == 0, done.stderr
    assert machine.installed == machine.commits[1]
    version = (DEPLOY / "uv-version").read_text().strip()
    log = machine.log.read_text().splitlines()
    assert log[0].endswith(f"https://astral.sh/uv/{version}/install.sh")
    assert log[1:] == [
        "installer UV_NO_MODIFY_PATH=1",
        "uv python install",
        "uv sync --locked --no-dev --no-editable --managed-python --compile-bytecode "
        "--reinstall-package google-health-mcp",
    ]
    assert "Installed google-health-mcp 0.0.0 from commit" in done.stdout
    assert done.stdout.rstrip().endswith(": second")
    state = machine.home / state_folder().name
    assert state.stat().st_mode & 0o777 == 0o700

    third = machine.commit("third")
    done = machine.install()
    assert machine.installed == third
    assert "curl" not in machine.log.read_text(), "uv is there already"


@linux_only
def test_going_back_and_choosing_a_branch(machine: Machine) -> None:
    machine.install(machine.commits[0][:10])
    assert machine.installed == machine.commits[0]
    git(machine.origin, "checkout", "--quiet", "-b", "try")
    tried = machine.commit("a try")
    git(machine.origin, "checkout", "--quiet", "main")
    machine.install("try")
    assert machine.installed == tried
    machine.install()
    assert machine.installed == machine.commits[1]


@linux_only
@pytest.mark.parametrize("wanted", ["no-such-branch", "--force"])
def test_an_unknown_version_installs_nothing(machine: Machine, wanted: str) -> None:
    done = machine.install(wanted)
    assert done.returncode == 1
    assert f"'{wanted}'" in done.stderr
    assert machine.log.read_text() == ""


@pytest.fixture
def running_server() -> Iterator[None]:
    waiting = [sys.executable, "-c", "input()", "google-health-mcp serve"]
    with subprocess.Popen(waiting, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        yield
        process.kill()


@linux_only
@pytest.mark.usefixtures("running_server")
def test_a_running_server_is_not_replaced(machine: Machine) -> None:
    done = machine.install()
    assert done.returncode == 1
    assert "the server is running" in done.stderr
    assert machine.log.read_text() == ""
