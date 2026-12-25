"""Checks a server from the outside, the way an AI app uses it. Prints sizes and never a value.

    uv run python scripts/smoke.py                      the server in this folder
    uv run python scripts/smoke.py ssh -T health-mcp    any other command that starts a server

It calls every tool once over a short range and reports each one. The exit code is 0 when all of them worked.
"""

from __future__ import annotations

import json
import os
import sys
import sysconfig
import time
from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import anyio
from mcp import Client, StdioServerParameters
from mcp.types import TextContent

#: A well-formed id that no record has.
MADE_UP_ID = "0"
#: How far back to look for a workout and an ECG reading, whose ids two of the tools need.
DAYS_FOR_IDS = 90

NOT_FOUND = "Record not found"
NOT_GRANTED = "This needs the Google permission"


class Smoke:
    """Calls the tools and keeps the score."""

    def __init__(self, client: Client) -> None:
        self._client = client
        self._listed: list[str] = []
        self._called: set[str] = set()
        self.failures = 0

    async def run(self) -> None:
        self._listed = [tool.name for tool in (await self._client.list_tools()).tools]
        print(f"The connection works. The server has {len(self._listed)} tools.")
        status = await self._call("auth_status")
        if status is None:
            return
        row = status["data"][0]
        if row["status"] != "ok":
            print(f"The server cannot read data yet: {row['status']}. {row.get('problem', '')}")
            print(row.get("how_to_sign_in", ""))
            self.failures += 1
            return

        today = date.fromisoformat(status["meta"]["today"] or date.today().isoformat())  # noqa: DTZ011
        two_days = {"start_date": str(today - timedelta(days=1)), "end_date": str(today)}
        long_ago = str(today - timedelta(days=DAYS_FOR_IDS))
        await self._call("list_data_types")
        await self._call("get_profile")
        await self._call("list_devices")
        await self._call("get_daily_summary", **two_days)
        await self._call("get_daily_rollup", data_type="steps", **two_days)
        await self._call("get_intraday", data_type="heart-rate", window_minutes=60)
        await self._call("get_sleep", **two_days)
        workouts = await self._call("get_exercises", start_date=long_ago, end_date=str(today))
        readings = await self._call("get_data_points", data_type="electrocardiogram", start=long_ago)

        workout = _newest(workouts)
        await self._call_for("record_id", workout, "get_record_details", data_type="exercise")
        await self._call_for("exercise_id", _newest(workouts, "has_gps"), "get_exercise_route")
        reading = _newest(readings)
        if reading is not None:
            wanted = {"record_id": reading["id"], "record_start": reading["start"]}
            await self._call("get_record_details", data_type="electrocardiogram", **wanted)

        not_called = [name for name in self._listed if name not in self._called]
        if not_called:
            print(f"Not checked, because this script does not know them: {', '.join(not_called)}")

    async def _call_for(self, name: str, row: dict[str, Any] | None, tool: str, **arguments: str) -> None:
        """Call a tool that takes the id of a record as the argument `name`.

        Without a record, a made-up id is sent, and the tool must answer that there is no such record.
        """
        if row is None:
            await self._call(tool, accept=NOT_FOUND, **{name: MADE_UP_ID}, **arguments)
        else:
            await self._call(tool, **{name: row["id"]}, **arguments)

    async def _call(self, tool: str, accept: str | None = None, **arguments: Any) -> dict[str, Any] | None:
        """Call a tool, print one line about it and return its result, or None when there is none."""
        if tool not in self._listed:
            return None
        self._called.add(tool)
        started = time.perf_counter()
        answer = await self._client.call_tool(tool, arguments)
        seconds = time.perf_counter() - started
        content = answer.content[0]
        text = content.text if isinstance(content, TextContent) else ""
        about = f"{tool} {arguments.get('data_type', '')}".strip()
        if answer.is_error:
            expected = NOT_GRANTED in text or (accept is not None and accept in text)
            self.failures += not expected
            print(f"  {'ok    ' if expected else 'FAILED'} {about}: {text}")
            return None
        result: dict[str, Any] = json.loads(text)
        size = f"{len(result['data'])} rows, {len(text):,} characters, {seconds:.1f} s"
        missing = result["meta"].get("errors")
        note = f", without {', '.join(missing)}" if missing else ""
        print(f"  ok     {about}: {size}{note}")
        return result


def _newest(result: dict[str, Any] | None, flag: str | None = None) -> dict[str, Any] | None:
    rows = [] if result is None else [row for row in result["data"] if flag is None or row.get(flag)]
    return rows[-1] if rows else None


def server_command(arguments: Sequence[str]) -> StdioServerParameters:
    if arguments:
        command, *rest = arguments
    else:
        command, rest = str(Path(sysconfig.get_path("scripts")) / "google-health-mcp"), []
    # MCP clients start commands with few variables. An SSH client needs this one to find its agent.
    agent = os.environ.get("SSH_AUTH_SOCK")
    return StdioServerParameters(command=command, args=rest, env={"SSH_AUTH_SOCK": agent} if agent else None)


async def check(command: StdioServerParameters) -> int:
    async with Client(command) as client:
        smoke = Smoke(client)
        await smoke.run()
    print("Everything works." if smoke.failures == 0 else "Not everything works.")
    return 1 if smoke.failures else 0


if __name__ == "__main__":
    sys.exit(anyio.run(check, server_command(sys.argv[1:])))
