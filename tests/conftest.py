"""Fixtures shared by all tests: a signed-in server in front of a fake Google, and a clock that tests move."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import pytest
import responses
from fake_google import USER, FakeGoogle
from mcp import Client
from mcp.types import TextContent

from google_health_mcp.auth import TOKEN_NAME, StoredToken
from google_health_mcp.runtime import Runtime
from google_health_mcp.scopes import BY_NAME, Grant
from google_health_mcp.server import build_server
from google_health_mcp.store import stores_to_read, write_private

Json = dict[str, Any]

#: "Now" in every test: 13:30 in Berlin, the zone of the fake account.
NOW = datetime(2026, 1, 15, 12, 30, tzinfo=UTC)
ALL_SCOPES = Grant(frozenset(BY_NAME))


class ToolFailed(Exception):
    """A tool answered with an error."""


@dataclass
class Clock:
    """Time that passes only when a test or a pause of the server says so."""

    start: datetime = NOW
    passed: float = 0.0
    pauses: list[float] = field(default_factory=list)

    def now(self) -> datetime:
        return self.start + timedelta(seconds=self.passed)

    def monotonic(self) -> float:
        return self.passed

    def sleep(self, seconds: float) -> None:
        self.pauses.append(seconds)
        self.passed += seconds


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """An empty state folder."""
    state = tmp_path / ".google-health-mcp"
    state.mkdir(mode=0o700)
    return state


@pytest.fixture
def google() -> Iterator[FakeGoogle]:
    """The fake Google. A request to any other address fails the test."""
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        fake = FakeGoogle()
        fake.install(mock)
        yield fake


def make_token(grant: Grant = ALL_SCOPES, **changes: Any) -> StoredToken:
    values: Json = {
        "refresh_token": "refresh-secret",
        "client_id": "client-id",
        "client_secret": "client-secret",
        "health_user_id": USER,
        "grant": grant,
        "created_at": NOW - timedelta(days=30),
    }
    return StoredToken(**values | changes)


def store_token(folder: Path, token: StoredToken | None = None) -> None:
    """Store a token the way this platform does without systemd: DPAPI on Windows, else a plain file."""
    stores_to_read(folder)[-1].save(TOKEN_NAME, (token or make_token()).to_bytes())


def write_settings(folder: Path, text: str) -> None:
    write_private(folder / "config.toml", text.encode())


@pytest.fixture
def runtime(folder: Path, google: FakeGoogle, clock: Clock) -> Runtime:
    """A signed-in server process."""
    store_token(folder)
    return Runtime(folder, now=clock.now, monotonic=clock.monotonic, sleep=clock.sleep)


@dataclass(frozen=True)
class Answer:
    """The result of a tool, parsed."""

    rows: list[Json]
    meta: Json
    text: str


def call_tool(runtime: Runtime, name: str, **arguments: Any) -> Answer:
    """Call a tool the way an MCP client does, and return its rows and its meta."""

    async def call() -> tuple[bool, str]:
        async with Client(build_server(runtime), raise_exceptions=True) as client:
            result = await client.call_tool(name, arguments)
            (content,) = result.content
            assert isinstance(content, TextContent)
            assert result.structured_content is None
            return bool(result.is_error), content.text

    failed, text = anyio.run(call)
    if failed:
        raise ToolFailed(text)
    envelope = json.loads(text)
    assert set(envelope) == {"data", "meta"}
    return Answer(envelope["data"], envelope["meta"], text)


Ask = Callable[..., Answer]


@pytest.fixture
def ask(runtime: Runtime) -> Ask:
    """Calls a tool of the signed-in server: `ask("get_sleep", start_date="2026-01-10")`."""

    def run(name: str, **arguments: Any) -> Answer:
        return call_tool(runtime, name, **arguments)

    return run


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
linux_only = pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX accounts and permissions")
