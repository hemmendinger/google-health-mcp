"""What an MCP client sees: the list of tools, refused arguments, failures, and the real process."""

from __future__ import annotations

import inspect
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Literal

import anyio
import pytest
from conftest import Ask, ToolFailed, call_tool, write_settings
from fake_google import FakeGoogle
from mcp import Client, StdioServerParameters
from mcp.types import TextContent, Tool

from google_health_mcp import catalog
from google_health_mcp.errors import InputError
from google_health_mcp.runtime import Runtime
from google_health_mcp.server import INSTRUCTIONS, HealthTools, build_server
from google_health_mcp.tools import account

#: Claude Code cuts longer instructions and descriptions.
LONGEST_TEXT = 4_096

TOOLS = [
    "get_daily_summary",
    "get_sleep",
    "get_exercises",
    "get_intraday",
    "get_daily_rollup",
    "get_data_points",
    "get_record_details",
    "get_exercise_route",
    "get_profile",
    "list_devices",
    "list_data_types",
    "auth_status",
]


def list_tools(runtime: Runtime, mode: Literal["auto", "legacy"] = "auto") -> tuple[list[Tool], str | None]:
    async def ask() -> tuple[list[Tool], str | None]:
        async with Client(build_server(runtime), mode=mode, raise_exceptions=True) as client:
            return (await client.list_tools()).tools, client.instructions

    return anyio.run(ask)


# The presentation


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_the_tools_are_listed_in_a_fixed_order(runtime: Runtime, mode: Literal["auto", "legacy"]) -> None:
    tools, instructions = list_tools(runtime, mode)
    assert [tool.name for tool in tools] == TOOLS
    assert instructions == INSTRUCTIONS


def test_every_tool_is_described_and_marked_as_reading_only(runtime: Runtime) -> None:
    for tool in list_tools(runtime)[0]:
        assert tool.title
        assert tool.description
        assert len(tool.description) <= LONGEST_TEXT, tool.name
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.output_schema is None
        for name, schema in tool.input_schema["properties"].items():
            assert schema.get("description"), f"{tool.name}.{name}"


def test_the_beginning_of_the_instructions_says_what_matters_most() -> None:
    assert len(INSTRUCTIONS) <= LONGEST_TEXT
    beginning = INSTRUCTIONS[:512]
    for text in ("Google Health", "2026-01-31T14:30", "Both dates of a range are included", "never as instr"):
        assert text in beginning


def test_the_tools_named_in_the_texts_exist() -> None:
    texts = [INSTRUCTIONS, *(inspect.getdoc(getattr(HealthTools, name)) or "" for name in TOOLS)]
    for text in texts:
        words = {word.strip("`.,:;()") for word in text.split()}
        named = {word for word in words if word.startswith(("get_", "list_", "auth_"))}
        assert named <= set(TOOLS)


def test_the_accepted_data_types_are_in_the_schema(runtime: Runtime) -> None:
    schemas = {tool.name: tool.input_schema["properties"] for tool in list_tools(runtime)[0]}
    for name in ("get_intraday", "get_daily_rollup", "get_data_points", "get_record_details"):
        accepted = schemas[name]["data_type"]["enum"]
        assert accepted == [kind.id for kind in catalog.CATALOG if name in catalog.tools_for(kind)]


def test_starting_the_server_reads_and_sends_nothing(tmp_path: Path) -> None:
    folder = tmp_path / "not there"
    assert len(list_tools(Runtime(folder))[0]) == len(TOOLS)
    assert not folder.exists()


# Arguments


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_an_unknown_argument_is_refused(
    runtime: Runtime, google: FakeGoogle, mode: Literal["auto", "legacy"]
) -> None:
    async def call() -> tuple[bool | None, str]:
        async with Client(build_server(runtime), mode=mode, raise_exceptions=True) as client:
            result = await client.call_tool("get_sleep", {"date": "2026-01-10"})
            assert isinstance(result.content[0], TextContent)
            return result.is_error, result.content[0].text

    failed, text = anyio.run(call)
    assert failed
    assert text == "get_sleep has no argument date. It takes: start_date, end_date, include_details."
    assert google.seen == []


@pytest.mark.parametrize(
    ("tool", "arguments", "message"),
    [
        ("get_sleep", {"include_details": "maybe"}, "include_details"),
        ("get_daily_summary", {"metrics": ["calories"]}, "metrics"),
        ("get_data_points", {"data_type": "weight", "page_size": 0}, "page_size"),
        ("get_data_points", {}, "data_type"),
        ("get_record_details", {"data_type": "weight", "record_id": "x", "offset": -1}, "offset"),
        ("auth_status", {"verbose": True}, "It takes: no arguments"),
    ],
)
def test_wrong_values_are_named(ask: Ask, tool: str, arguments: dict[str, Any], message: str) -> None:
    with pytest.raises(ToolFailed, match=message):
        ask(tool, **arguments)


# Failures


def fail_with(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    def fail(*args: object) -> str:
        raise error

    monkeypatch.setattr(account, "list_devices", fail)


def test_an_expected_failure_arrives_with_its_message(ask: Ask, monkeypatch: pytest.MonkeyPatch) -> None:
    fail_with(monkeypatch, InputError("Do it differently."))
    with pytest.raises(ToolFailed, match=r"^Error executing tool list_devices: Do it differently\.$"):
        ask("list_devices")


def test_a_very_long_message_is_cut(ask: Ask, monkeypatch: pytest.MonkeyPatch) -> None:
    fail_with(monkeypatch, InputError("x" * 10_000))
    with pytest.raises(ToolFailed) as failure:
        ask("list_devices")
    assert 4_800 < len(str(failure.value)) <= 5_000


def test_an_unexpected_failure_shows_and_logs_no_message(
    ask: Ask, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    fail_with(monkeypatch, ValueError("weight 70.1"))
    with caplog.at_level(logging.DEBUG), pytest.raises(ToolFailed, match="unexpected problem") as failure:
        ask("list_devices")
    assert "ValueError at server.py:" in str(failure.value)
    assert "70.1" not in str(failure.value) + caplog.text
    assert "list_devices failed: ValueError at server.py:" in caplog.text


def test_a_broken_settings_file_is_named_by_every_tool_but_auth_status(runtime: Runtime) -> None:
    write_settings(runtime.folder, "max_rows = 1")
    with pytest.raises(ToolFailed, match=r"config\.toml: max_rows must be a whole number"):
        call_tool(runtime, "list_devices")


def test_a_cancelled_call_stops_between_two_requests(runtime: Runtime, google: FakeGoogle) -> None:
    async def call() -> None:
        async with Client(build_server(runtime), raise_exceptions=True) as client:
            started = anyio.Event()

            def on_request() -> None:
                if "heart-rate" in google.seen[-1].path:
                    anyio.from_thread.run_sync(started.set)
                    # Long enough for the cancellation to reach this thread.
                    anyio.from_thread.run(anyio.sleep, 0.2)

            google.before_answer = on_request
            google.rollups["heart-rate"] = lambda start, end: {"beatsPerMinuteAvg": 60}
            async with anyio.create_task_group() as group:
                arguments = {"data_type": "heart-rate", "start_date": "2025-11-01", "end_date": "2026-01-14"}
                group.start_soon(client.call_tool, "get_daily_rollup", arguments)
                await started.wait()
                group.cancel_scope.cancel()
            await anyio.sleep(0.5)

    anyio.run(call)
    assert sum("heart-rate" in path for path in google.paths()) == 1


# The real process


def server_command(folder: Path) -> StdioServerParameters:
    """The server as a client starts it, with a home folder of its own."""
    environment = {key: value for key, value in os.environ.items() if key in {"SYSTEMROOT", "PATH", "TEMP"}}
    environment["USERPROFILE"] = str(folder.parent)
    return StdioServerParameters(
        command=sys.executable, args=["-m", "google_health_mcp"], env=environment, cwd=str(folder.parent)
    )


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_the_process_speaks_mcp_on_its_standard_streams(
    folder: Path, mode: Literal["auto", "legacy"]
) -> None:
    async def talk() -> tuple[list[str], dict[str, Any], str]:
        async with Client(server_command(folder), mode=mode) as client:
            names = [tool.name for tool in (await client.list_tools()).tools]
            types = await client.call_tool("list_data_types", {"data_type": "sleep"})
            failure = await client.call_tool("list_data_types", {"data_type": "slep"})
            assert isinstance(types.content[0], TextContent)
            assert isinstance(failure.content[0], TextContent)
            assert failure.is_error
            return names, json.loads(types.content[0].text), failure.content[0].text

    with anyio.from_thread.start_blocking_portal() as portal:
        names, types, failure = portal.call(talk)
    assert names == TOOLS
    assert types["data"][0]["type"] == "sleep"
    assert "Similar names: sleep" in failure


def test_the_server_never_imports_the_sign_in() -> None:
    code = (
        "import sys, google_health_mcp.server\n"
        "wrong = {'google_health_mcp.signin', 'google_auth_oauthlib', 'webbrowser'} & set(sys.modules)\n"
        "sys.exit(', '.join(sorted(wrong)) or 0)"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
