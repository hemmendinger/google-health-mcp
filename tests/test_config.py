"""The settings file and the state folder."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from conftest import windows_only, write_settings

from google_health_mcp import config
from google_health_mcp.config import Settings, SettingsFile, parse_settings
from google_health_mcp.errors import ConfigError


def test_an_empty_file_means_the_defaults() -> None:
    assert parse_settings("# nothing set\n") == Settings(None, 300, 30_000)


def test_every_setting_can_be_given() -> None:
    settings = parse_settings('timezone = "Europe/Berlin"\nmax_rows = 1000\nmax_chars = 100000')
    assert settings.timezone is not None
    assert settings.timezone.key == "Europe/Berlin"
    assert (settings.max_rows, settings.max_chars) == (1000, 100_000)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("max_rows = 299", "max_rows must be a whole number from 300 to 1000, not 299"),
        ("max_rows = 1001", "from 300 to 1000"),
        ("max_rows = true", "not True"),
        ("max_rows = 300.0", "not 300.0"),
        ('max_chars = "30000"', "max_chars must be a whole number from 30000 to 100000"),
        ('timezone = "Berlin"', "'Berlin' is not one"),
        ("timezone = 1", "1 is not one"),
        ("time_zone = 1", "unknown key: time_zone. Known keys: timezone, max_rows, max_chars"),
        ("timezone = ", "not valid TOML"),
    ],
)
def test_mistakes_are_explained(text: str, message: str) -> None:
    with pytest.raises(ConfigError) as failure:
        parse_settings(text)
    assert message in str(failure.value)


def test_a_change_of_the_file_is_noticed(folder: Path) -> None:
    file = SettingsFile(folder)
    assert file.read().max_rows == 300
    write_settings(folder, "max_rows = 400")
    assert file.read().max_rows == 400
    write_settings(folder, "max_rows = 1")
    for _ in range(2):
        with pytest.raises(ConfigError):
            file.read()
    (folder / "config.toml").unlink()
    assert file.read() == Settings()


def test_files_from_windows_editors_work(folder: Path) -> None:
    (folder / "config.toml").write_bytes("max_rows = 400\r\n".encode("utf-8-sig"))
    assert SettingsFile(folder).read().max_rows == 400


def test_a_file_that_is_not_text_is_refused(folder: Path) -> None:
    (folder / "config.toml").write_bytes('timezone = "Europe/Berlin"'.encode("utf-16"))
    with pytest.raises(ConfigError, match="not a UTF-8 text file"):
        SettingsFile(folder).read()


@windows_only
def test_the_state_folder_on_windows_is_not_in_appdata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert config.state_folder() == tmp_path / ".google-health-mcp"


if sys.platform != "win32":

    def test_the_state_folder_on_linux_ignores_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
        import pwd

        monkeypatch.setenv("HOME", "/somewhere/else")
        home = pwd.getpwuid(os.geteuid()).pw_dir
        assert config.state_folder() == Path(home) / ".google-health-mcp"
