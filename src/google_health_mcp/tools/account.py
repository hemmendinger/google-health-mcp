"""The tools about the Google Health account: `get_profile` and `list_devices`."""

from __future__ import annotations

from collections.abc import Callable

from ..errors import HealthError
from ..results import Json
from ..runtime import Call
from ..shapes import ACCOUNT_SHAPES
from ..shaping import write_parts


def get_profile(call: Call) -> str:
    """One row with three parts. A part that Google refuses is null; `meta.errors` says why."""
    client = call.client

    def read_settings() -> Json:
        reply = client.settings()
        call.runtime.zones.learn(reply)
        return reply

    parts: dict[str, tuple[str, Callable[[], Json]]] = {
        "profile": ("Profile", client.profile),
        "settings": ("Settings", read_settings),
        "irregular_rhythm_notifications": ("IrnProfile", client.irn_profile),
    }
    view = call.view()
    row: Json = {}
    failures: dict[str, HealthError] = {}
    for name, (schema, read) in parts.items():
        try:
            row[name] = write_parts(ACCOUNT_SHAPES[schema], read(), view)
        except HealthError as error:
            if error.fails_every_source:
                raise
            row[name] = None
            failures[name] = error
    if len(failures) == len(parts):
        raise next(iter(failures.values()))
    if failures:
        call.meta["errors"] = {name: str(error) for name, error in failures.items()}
    call.note_view(view)
    return call.finish([row])


def list_devices(call: Call) -> str:
    view = call.view()
    rows = [
        write_parts(ACCOUNT_SHAPES["PairedDevice"], device, view) for device in call.client.paired_devices()
    ]
    call.note_view(view)
    return call.finish(rows)
