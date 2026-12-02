"""Exceptions shared by the engine and the site modules."""

from __future__ import annotations


class D4AError(Exception):
    """Base class for every error this package raises on purpose."""


class UnsupportedLinkError(D4AError):
    """The link does not belong to any supported site (or has an unknown shape)."""


class PasswordRequiredError(D4AError):
    """The content is password protected and no (or a wrong) password was given."""


class RetryableError(D4AError):
    """A temporary problem worth another attempt (short download, odd reply...)."""


class Cancelled(D4AError):
    """The user cancelled; partial files are kept for the next run."""


# Statuses that usually clear up on their own: timeouts, rate limiting, server/CDN errors.
RETRYABLE_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524})


class HttpError(D4AError):
    """An HTTP error. The message never contains the URL (it may hold a token)."""

    def __init__(self, status_code: int, what: str) -> None:
        hint = ""
        if status_code == 509:  # noqa: PLR2004 -- MEGA: free transfer quota used up
            hint = " (transfer quota exceeded; wait a few hours, then run again to resume)"
        super().__init__(f"HTTP {status_code} while {what}{hint}")
        self.status_code = status_code

    @property
    def retryable(self) -> bool:
        return self.status_code in RETRYABLE_STATUSES
