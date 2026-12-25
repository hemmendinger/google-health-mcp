"""Where the server keeps its files, the limits of one tool call, and the optional settings file.

There are no environment variables: MCP clients and sshd start the server with a reduced environment, and a
variable set in only one place would split the state between the server and the `auth` command.
"""

from __future__ import annotations

import os
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .errors import ConfigError
from .times import load_zone

STATE_FOLDER_NAME = ".google-health-mcp"
SETTINGS_FILE_NAME = "config.toml"

#: One tool call returns at most this many rows and characters. `config.toml` can raise both. The defaults are
#: also the lowest allowed values, because the day limits below rely on them.
DEFAULT_MAX_ROWS = 300
DEFAULT_MAX_CHARS = 30_000
HIGHEST_MAX_ROWS = 1_000
HIGHEST_MAX_CHARS = 100_000

#: How many days a range has when none is given: today and the six days before it.
DEFAULT_DAYS = 7
#: The longest range that the daily tools and `get_intraday` accept.
MAX_DAILY_DAYS = 90
MAX_INTRADAY_DAYS = 12

#: Seconds that one tool call may take in total. MCP clients give up between 60 and 240 seconds.
CALL_SECONDS = 45.0


def state_folder() -> Path:
    """The folder that holds the client secret, the token and the settings.

    On Linux it comes from the account database and not from `HOME`, which the caller of a forced SSH command
    or a service manager could set. It is never under AppData on Windows, because packaged apps get a private
    copy of new folders there and the server and `auth` would then see different files.
    """
    if sys.platform == "win32":
        home = Path.home()
    else:
        import pwd

        home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
    return home / STATE_FOLDER_NAME


@dataclass(frozen=True, slots=True)
class Settings:
    """The contents of `config.toml`; every key is optional."""

    timezone: ZoneInfo | None = None
    max_rows: int = DEFAULT_MAX_ROWS
    max_chars: int = DEFAULT_MAX_CHARS


class SettingsFile:
    """Reads `config.toml`, and reads it again after it changed."""

    def __init__(self, folder: Path) -> None:
        self._path = folder / SETTINGS_FILE_NAME
        self._seen: tuple[int, int] | None = None
        self._settings = Settings()

    def read(self) -> Settings:
        """The settings in force. Raises `ConfigError` when the file cannot be used."""
        try:
            stat = self._path.stat()
        except FileNotFoundError:
            self._seen = None
            self._settings = Settings()
            return self._settings
        except OSError as error:
            raise ConfigError(f"{SETTINGS_FILE_NAME} cannot be read ({type(error).__name__}).") from error
        signature = (stat.st_mtime_ns, stat.st_size)
        if signature != self._seen:
            settings = _load(self._path)
            self._seen, self._settings = signature, settings
        return self._settings


def _load(path: Path) -> Settings:
    try:
        # Windows editors may put a byte order mark in front, which TOML does not allow.
        return parse_settings(path.read_text(encoding="utf-8-sig"))
    except OSError as error:
        raise ConfigError(f"{SETTINGS_FILE_NAME} cannot be read ({type(error).__name__}).") from error
    except UnicodeDecodeError as error:
        raise ConfigError(f"{SETTINGS_FILE_NAME} is not a UTF-8 text file.") from error


def parse_settings(text: str) -> Settings:
    """Check the text of a `config.toml` and turn it into settings."""
    try:
        values = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{SETTINGS_FILE_NAME} is not valid TOML: {error}") from error
    readers: dict[str, Callable[[Any], Any]] = {
        "timezone": _read_timezone,
        "max_rows": lambda value: _read_number("max_rows", value, DEFAULT_MAX_ROWS, HIGHEST_MAX_ROWS),
        "max_chars": lambda value: _read_number("max_chars", value, DEFAULT_MAX_CHARS, HIGHEST_MAX_CHARS),
    }
    unknown = sorted(set(values) - set(readers))
    if unknown:
        raise ConfigError(
            f"{SETTINGS_FILE_NAME} has an unknown key: {', '.join(unknown)}. "
            f"Known keys: {', '.join(readers)}."
        )
    return Settings(**{key: readers[key](value) for key, value in values.items()})


def _read_timezone(value: Any) -> ZoneInfo:
    zone = load_zone(value) if isinstance(value, str) else None
    if zone is None:
        raise ConfigError(
            f'{SETTINGS_FILE_NAME}: timezone must be an IANA time zone name such as "Europe/Berlin"; '
            f"{value!r} is not one."
        )
    return zone


def _read_number(key: str, value: Any, lowest: int, highest: int) -> int:
    # In Python True and False are integers too.
    if isinstance(value, bool) or not isinstance(value, int) or not lowest <= value <= highest:
        raise ConfigError(
            f"{SETTINGS_FILE_NAME}: {key} must be a whole number from {lowest} to {highest}, not {value!r}."
        )
    return value
