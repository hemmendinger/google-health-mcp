"""The Google permissions (OAuth scopes) this server asks for, all of them read-only.

The table is written by hand on purpose: the drift check compares it with the API description that Google
publishes, so a change there is reported instead of being followed silently.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from .errors import ScopeError

_PREFIX = "https://www.googleapis.com/auth/googlehealth."
_READ_ONLY = ".readonly"


@dataclass(frozen=True, slots=True)
class Scope:
    """One permission, known in this code base by its short name."""

    name: str
    consent_line: str
    """How Google words it on the consent screen."""
    in_discovery: bool = True
    """Listed in Google's machine-readable API description."""

    @property
    def url(self) -> str:
        return f"{_PREFIX}{self.name}{_READ_ONLY}"


#: `logged_symptoms` and `reproductive_health` read nothing so far: Google refuses to read the data types that
#: need them. They are asked for so that no new sign-in is needed on the day that changes.
REQUESTED: tuple[Scope, ...] = (
    Scope("activity_and_fitness", "See your Google Health activity and fitness data"),
    Scope("health_metrics_and_measurements", "See your Google Health health metrics and measurement data"),
    Scope("sleep", "See your Google Health sleep data"),
    Scope("ecg", "See your Google Health ECG data"),
    Scope("irn", "See your Google Health Irregular Rhythm Notifications data"),
    Scope("location", "See exercise GPS location data in Google Health"),
    Scope("profile", "See your Google Health profile data"),
    Scope("settings", "See your Google Health settings"),
    Scope("mindfulness", "See your Google Health mindfulness data"),
    Scope("nutrition", "See your Google Health nutrition data", in_discovery=False),
    Scope("logged_symptoms", "See your Google Health logged symptoms data"),
    Scope("reproductive_health", "See your Google Health reproductive health data"),
)

#: Read permissions that exist but are not asked for, because no data type carries their data yet.
NOT_REQUESTED: frozenset[str] = frozenset({"pregnancy", "sexual_health"})

BY_NAME: dict[str, Scope] = {scope.name: scope for scope in REQUESTED}


def short_name(url: str) -> str | None:
    """The short name of a Google Health read scope, or None for any other scope."""
    if url.startswith(_PREFIX) and url.endswith(_READ_ONLY):
        return url.removeprefix(_PREFIX).removesuffix(_READ_ONLY)
    return None


@dataclass(frozen=True, slots=True)
class Grant:
    """What the owner allowed at the last sign-in, as short names."""

    granted: frozenset[str] = field(default_factory=frozenset)
    skipped: frozenset[str] = field(default_factory=frozenset)

    def why_missing(self, name: str) -> str | None:
        """Why a permission is not there, or None when it is."""
        if name in self.granted:
            return None
        if name in self.skipped:
            return (
                f"This needs the Google permission '{name}', which was left out at the last sign-in. "
                f"To include it, run `auth` again without `--skip-scope {name}`."
            )
        return (
            f"This needs the Google permission '{name}', which was not part of the last sign-in. "
            "To include it, run `auth` again."
        )

    def require(self, names: Iterable[str]) -> None:
        """Raise `ScopeError` for the first of these permissions that was not granted."""
        for name in names:
            reason = self.why_missing(name)
            if reason is not None:
                raise ScopeError(reason)
