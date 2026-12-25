"""What the tools work with: `Runtime` lives as long as the process, `Call` as long as one tool call."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Self

from . import drift
from .auth import SignIn, StoredToken
from .client import Deadline, HealthClient
from .config import CALL_SECONDS, DEFAULT_DAYS, Settings, SettingsFile
from .errors import HealthError, InputError
from .results import Json, Limits, envelope, first_that_fits
from .shaping import View
from .times import Span, read_range
from .zone import OwnerZone, ZoneFinder


class Runtime:
    """The state of one server process. It holds nothing that depends on who calls."""

    def __init__(
        self,
        folder: Path,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.folder = folder
        self.now = now
        self.monotonic = monotonic
        self.sleep = sleep
        self.settings = SettingsFile(folder)
        self.sign_in = SignIn(folder)
        self.zones = ZoneFinder(monotonic)
        self._drift: list[str] | None = None
        self._drift_lock = threading.Lock()

    def api_changes(self, deadline: Deadline) -> list[str]:
        """What Google changed in its API since this server was written. Looked up once per process."""
        with self._drift_lock:
            if self._drift is None:
                self._drift = drift.compare(drift.fetch_documents(deadline), drift.load_snapshot())
            return self._drift


class Call:
    """One tool call: its settings, its deadline, its connection to Google and the `meta` of its result.

    Used in a `with` statement, which closes the connection.
    """

    def __init__(
        self,
        runtime: Runtime,
        settings: Settings,
        *,
        check_cancelled: Callable[[], None] = lambda: None,
    ) -> None:
        self.runtime = runtime
        self.settings = settings
        self.limits = Limits(settings.max_rows, settings.max_chars)
        self.now = runtime.now()
        self.meta: Json = {}
        self.deadline = Deadline(CALL_SECONDS, runtime.monotonic)
        self._check_cancelled = check_cancelled
        self._client: HealthClient | None = None
        self._token: StoredToken | None = None
        self._zone: OwnerZone | None = None
        self._zone_problem: str | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        if self._client is not None:
            self._client.close()

    # Google

    @property
    def client(self) -> HealthClient:
        """The API client. Raises `AuthError` when there is no usable sign-in."""
        if self._client is None:
            credentials, self._token = self.runtime.sign_in.require()
            self._client = HealthClient(
                credentials,
                self._token,
                deadline=self.deadline,
                check_cancelled=self._check_cancelled,
                sleep=self.runtime.sleep,
                now=self.runtime.now,
            )
        return self._client

    @property
    def token(self) -> StoredToken:
        """The stored sign-in that `client` uses."""
        if self._token is None:
            _ = self.client
        assert self._token is not None  # noqa: S101 - `client` sets it or raises
        return self._token

    # The owner's zone and date

    def use_zone(self, zone: OwnerZone) -> None:
        """Work in this zone instead of the owner's for the rest of the call."""
        self._zone = zone

    def zone(self) -> OwnerZone:
        """The owner's zone, asking Google when it is not known yet. Raises when it cannot be found."""
        if self._zone is None:
            self._zone = self.runtime.zones.find(self.settings, lambda: self.client.settings())
        return self._zone

    def zone_if_known(self) -> OwnerZone | None:
        """The owner's zone, if it is known without a request."""
        return self._zone or self.runtime.zones.without_request(self.settings)

    def zone_if_possible(self) -> OwnerZone | None:
        """The owner's zone, for a result that is also useful without it. `meta` says why there is none."""
        try:
            return self.zone()
        except HealthError as error:
            self._zone_problem = str(error)
            return None

    def today(self) -> date:
        """Today's date where the owner lives. Raises when the owner's zone cannot be found."""
        return self.zone().today(self.now)

    def span(
        self,
        start: str | None,
        end: str | None,
        *,
        names: tuple[str, str] = ("start_date", "end_date"),
        times_allowed: bool = False,
        default_days: int = DEFAULT_DAYS,
        longest_days: int | None = None,
    ) -> Span:
        """The range the caller asked for. It is also noted in `meta`."""
        span = read_range(
            start,
            end,
            today=self.today,
            default_days=default_days,
            names=names,
            times_allowed=times_allowed,
        )
        if longest_days is not None and span.length > timedelta(days=longest_days):
            raise InputError(
                f"The range from {names[0]} to {names[1]} is longer than {longest_days} days, the most this "
                "tool takes in one call. Split it into several calls."
            )
        self.meta["range"] = span.describe()
        return span

    # The result

    def view(self, *, full: bool = False, source: bool = False, fill: bool = False) -> View:
        """How records are written in this call."""
        zone = self.zone_if_known()
        return View(
            full=full,
            source=source,
            fill=fill,
            zone=None if zone is None else zone.tz,
            granted=self.token.grant.granted,
        )

    def warn(self, text: str) -> None:
        warnings = self.meta.setdefault("warnings", [])
        if text not in warnings:
            warnings.append(text)

    def note_view(self, view: View) -> None:
        """Say in `meta` what was found while the records were written."""
        if view.text_keys:
            self.meta["untrusted_text_keys"] = sorted(view.text_keys)
        for key, permission in view.withheld.items():
            reason = self.token.grant.why_missing(permission)
            self.meta.setdefault("withheld", {})[key] = reason

    def note_cut(self, covered_from: str, why: str) -> None:
        """Say in `meta` that the range is only complete from this day or time on."""
        self.meta["truncated"] = True
        self.meta["covered"] = {**self.meta["range"], "from": covered_from}
        self.meta["truncated_because"] = f"{why} Ask for the older part in a separate call."

    def newest_that_fit(self, rows: list[Json], group: Callable[[Json], str]) -> list[Json]:
        """The rows without the oldest ones for which the result has no room.

        `rows` run from oldest to newest; those with the same `group`, usually a day, stay together.
        """
        first = first_that_fits(rows, group, self.limits, self.meta)
        if first == 0:
            return rows
        if first == len(rows):
            raise InputError(
                f"The result for {group(rows[-1])} alone is larger than {self.limits}. Ask for less detail, "
                "or raise max_rows and max_chars in config.toml."
            )
        self.note_cut(group(rows[first]), f"One result holds at most {self.limits}.")
        return rows[first:]

    def finish(self, rows: list[Json]) -> str:
        """The text of the result."""
        zone = self.zone_if_known()
        clock: Json = {"today": None, "timezone": None, "timezone_source": "unresolved"}
        if zone is not None:
            clock = {"today": zone.today(self.now).isoformat(), **zone.describe()}
            if zone.warning is not None:
                self.warn(zone.warning)
        elif self._zone_problem is not None:
            clock["timezone_problem"] = self._zone_problem
        return envelope(rows, {**clock, **self.meta})
