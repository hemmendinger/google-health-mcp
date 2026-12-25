"""The one exception family of this package.

Every message is written for the person or the model that made the call. It never holds a token, a header or a
health value; the only outside text in it is Google's own error message. `server.py` passes these messages on
and replaces every other exception with a generic one, so a message that should reach the caller must be
raised as one of these.
"""

from __future__ import annotations


class HealthError(Exception):
    """A failure the caller can act on, with a message that is safe to show."""

    #: True when the cause is not specific to one request, so that every other request of the call would fail
    #: too. Tools that merge several sources raise these, and report the others beside the data they did get.
    fails_every_source = False


class InputError(HealthError):
    """An argument is not acceptable. The message states the rule."""


class ConfigError(HealthError):
    """`config.toml` cannot be used."""

    fails_every_source = True


class AuthError(HealthError):
    """There is no usable Google sign-in. The message says how to get one."""

    fails_every_source = True


class NotLinkedError(HealthError):
    """The Google Account has no Google Health data behind it."""

    fails_every_source = True


class NetworkError(HealthError):
    """Google could not be reached."""

    fails_every_source = True


class ScopeError(HealthError):
    """The permission that this data needs was not granted."""


class ZoneError(HealthError):
    """The owner's time zone is not known."""


class DeadlineError(HealthError):
    """The time allowed for one tool call is used up."""


class ApiError(HealthError):
    """Google answered with an error."""

    def __init__(self, message: str, *, status: int, reasons: frozenset[str] = frozenset()) -> None:
        super().__init__(message)
        self.status = status
        self.reasons = reasons


class NotFoundError(ApiError):
    """The record that was asked for by id does not exist."""


class BetaUnavailableError(ApiError):
    """Google does not serve this beta data type (any more)."""


class BusyError(ApiError):
    """Google was rate limiting or unavailable, also after the retries."""
