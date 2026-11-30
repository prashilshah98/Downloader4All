"""HTTP helpers: sessions, retries with backoff, and token-free error messages."""

from __future__ import annotations

import random
import re
import threading
from typing import Callable, TypeVar

import requests
from requests.adapters import HTTPAdapter

from .errors import Cancelled, D4AError, HttpError, RetryableError

T = TypeVar("T")

# requests reports a dropped connection (http.client.RemoteDisconnected and friends)
# as requests.ConnectionError, and a body cut short as ChunkedEncodingError.
NETWORK_ERRORS: tuple[type[Exception], ...] = (
    requests.ConnectionError,
    requests.Timeout,
    requests.exceptions.ChunkedEncodingError,
)

_QUERY_RE = re.compile(r"\?[^\s'\")]*")


def new_session(headers: dict[str, str], pool_size: int = 16) -> requests.Session:
    """Create a session with a connection pool big enough for parallel downloads."""
    session = requests.Session()
    session.headers.update(headers)
    adapter = HTTPAdapter(pool_connections=pool_size, pool_maxsize=pool_size)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


def describe(exc: BaseException) -> str:
    """A readable error message with query strings removed (they can hold tokens)."""
    if isinstance(exc, D4AError):
        text = str(exc)
    elif isinstance(exc, requests.Timeout):
        text = "the server took too long to respond"
    elif isinstance(exc, requests.exceptions.ChunkedEncodingError):
        text = "the connection broke during the download"
    elif isinstance(exc, requests.ConnectionError):
        text = "could not connect / the connection was dropped"
    else:
        text = f"{type(exc).__name__}: {exc}"
    return _QUERY_RE.sub("?...", text)


def check(response: requests.Response, what: str) -> requests.Response:
    """Raise HttpError (without the URL) for 4xx/5xx responses."""
    if response.status_code >= 400:  # noqa: PLR2004
        raise HttpError(response.status_code, what)
    return response


def is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, (*NETWORK_ERRORS, RetryableError)):
        return True
    if isinstance(exc, HttpError):
        return exc.retryable
    return False


def backoff_delay(attempt: int) -> float:
    """1, 2, 4, 8 ... seconds (max 30) plus a little jitter."""
    return min(2 ** (attempt - 1), 30) + random.uniform(0, 0.5)  # noqa: S311


def with_retries(
    action: Callable[[], T],
    *,
    attempts: int,
    what: str,
    cancel: threading.Event,
    on_retry: Callable[[int, int, BaseException, float], None] | None = None,
) -> T:
    """Run action, retrying temporary failures with exponential backoff."""
    attempts = max(1, attempts)
    last_error: BaseException | None = None
    for attempt in range(1, attempts + 1):
        if cancel.is_set():
            raise Cancelled()
        try:
            return action()
        except Exception as exc:  # noqa: BLE001 -- classified below
            if not is_retryable(exc):
                raise
            last_error = exc
            if attempt < attempts:
                delay = backoff_delay(attempt)
                if on_retry is not None:
                    on_retry(attempt, attempts, exc, delay)
                if cancel.wait(delay):
                    raise Cancelled() from None
    raise D4AError(f"gave up after {attempts} attempts while {what}: {describe(last_error)}")


def json_or_retry(response: requests.Response, what: str) -> dict:
    """Parse a JSON object reply; a non-JSON reply counts as a temporary problem."""
    try:
        data = response.json()
    except ValueError:
        raise RetryableError(f"unexpected (non-JSON) reply while {what}") from None
    if not isinstance(data, dict):
        raise RetryableError(f"unexpected reply while {what}")
    return data
