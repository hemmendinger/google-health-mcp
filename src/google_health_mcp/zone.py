"""The owner's time zone: where it comes from and how long it is remembered.

"Local" and "today" always mean the owner's zone. The zone of the machine is never used, because the server
usually runs somewhere else.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any

from .config import Settings
from .errors import HealthError, InputError, ScopeError, ZoneError
from .times import load_zone, parse_seconds, shown

_REFRESH_AFTER_SECONDS = 60 * 60
_FIXED_OFFSET = "google_health_utc_offset"


@dataclass(frozen=True, slots=True)
class OwnerZone:
    """A time zone together with where it came from."""

    tz: tzinfo
    name: str
    source: str
    stale: bool = False

    def today(self, now: datetime) -> date:
        return now.astimezone(self.tz).date()

    def describe(self) -> dict[str, str]:
        """For `meta`."""
        return {"timezone": self.name, "timezone_source": self.source + (" (stale)" if self.stale else "")}

    @property
    def warning(self) -> str | None:
        if self.source == _FIXED_OFFSET:
            return (
                "Google gave only a UTC offset for the owner's zone, so clock changes are not accounted for."
            )
        return None


def zone_from_argument(name: str) -> OwnerZone:
    """The zone a caller named for one call."""
    zone = load_zone(name)
    if zone is None:
        raise InputError(f'timezone must be an IANA name such as "Europe/Berlin", not {shown(name)}.')
    return OwnerZone(zone, name, "argument")


def zone_from_google(reply: Mapping[str, Any]) -> OwnerZone | None:
    """The zone in Google's account settings: its name when that is known here, else its fixed offset."""
    name, offset = reply.get("timeZone"), reply.get("utcOffset")
    zone = load_zone(name) if isinstance(name, str) else None
    if zone is not None:
        return OwnerZone(zone, str(name), "google_health_settings")
    if isinstance(offset, str):
        try:
            fixed = timezone(timedelta(seconds=parse_seconds(offset)))
        except ValueError:
            return None
        return OwnerZone(fixed, fixed.tzname(None), _FIXED_OFFSET)
    return None


class ZoneFinder:
    """Finds the owner's zone and remembers the answer from Google for an hour."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._found: tuple[OwnerZone, float] | None = None

    def without_request(self, settings: Settings) -> OwnerZone | None:
        """The zone, if it is known without asking Google."""
        if settings.timezone is not None:
            return OwnerZone(settings.timezone, settings.timezone.key, "config")
        if self._found is None:
            return None
        zone, found_at = self._found
        return replace(zone, stale=self._clock() - found_at > _REFRESH_AFTER_SECONDS)

    def find(self, settings: Settings, ask_google: Callable[[], Mapping[str, Any]]) -> OwnerZone:
        """The zone, asking Google when it is unknown or was last asked more than an hour ago.

        An old answer is better than none: when asking again fails, it is returned marked as stale.
        """
        known = self.without_request(settings)
        if known is not None and not known.stale:
            return known
        try:
            zone = self.learn(ask_google())
        except ScopeError as error:
            if known is not None:
                return known
            raise _unknown(str(error)) from error
        except HealthError:
            if known is not None:
                return known
            raise
        if zone is None:
            if known is not None:
                return known
            raise _unknown("Google Health returned no usable time zone.")
        return zone

    def learn(self, reply: Mapping[str, Any]) -> OwnerZone | None:
        """Remember the zone in an answer with Google's account settings."""
        zone = zone_from_google(reply)
        if zone is not None:
            self._found = (zone, self._clock())
        return zone


def _unknown(why: str) -> ZoneError:
    return ZoneError(
        f"The owner's time zone is not known. {why} "
        'You can also set it by hand in config.toml, for example: timezone = "Europe/Berlin"'
    )
