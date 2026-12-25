"""The command line."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from google_health_mcp import __main__, server, signin
from google_health_mcp.signin import Options


class FakeServer:
    """Counts how often it was run."""

    runs = 0

    def run(self) -> None:
        self.runs += 1


@pytest.mark.parametrize("arguments", [[], ["serve"]])
def test_serving_is_the_default(monkeypatch: pytest.MonkeyPatch, arguments: list[str]) -> None:
    fake = FakeServer()
    monkeypatch.setattr(server, "build_server", lambda: fake)
    assert __main__.main(arguments) == 0
    assert fake.runs == 1


def test_a_person_who_starts_the_server_gets_a_hint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(server, "build_server", FakeServer)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    __main__.main([])
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "run this command again with `auth`" in captured.err


@pytest.fixture
def chosen(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[Any]:
    """The arguments that `signin.run` was called with."""
    seen: list[Any] = []

    def run(options: Options, folder: Path) -> int:
        seen.extend([options, folder])
        return 7

    monkeypatch.setattr(signin, "run", run)
    monkeypatch.setattr(__main__, "state_folder", lambda: tmp_path)
    return seen


def test_signing_in_with_the_defaults(chosen: list[Any], tmp_path: Path) -> None:
    assert __main__.main(["auth"]) == 7
    assert chosen == [Options(), tmp_path]


def test_every_flag_arrives(chosen: list[Any]) -> None:
    flags = "--skip-scope ecg --skip-scope irn --switch-account --port 9000 --no-browser --paste"
    __main__.main(["auth", *flags.split(), "--plaintext-token"])
    assert chosen[0] == Options(
        switch_account=True,
        skip_scopes=("ecg", "irn"),
        port=9000,
        open_browser=False,
        paste=True,
        plaintext_token=True,
    )


@pytest.mark.parametrize("port", ["0", "65536", "-1", "http"])
def test_an_impossible_port_is_refused(port: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        __main__.main(["auth", f"--port={port}"])
    assert "argument --port: a port is a number from 1 to 65535" in capsys.readouterr().err


@pytest.mark.parametrize("arguments", [["auth", "--skip-scope", "everything"], ["login"], ["--http"]])
def test_mistakes_are_refused(arguments: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as failure:
        __main__.main(arguments)
    assert failure.value.code == 2
    assert "usage: google-health-mcp" in capsys.readouterr().err
