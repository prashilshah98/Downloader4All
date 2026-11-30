"""What every site module provides."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, TypeVar

from ..http import describe, with_retries
from ..models import Event, Listing

if TYPE_CHECKING:
    pass

T = TypeVar("T")


@dataclass
class SiteContext:
    """Settings and hooks a site needs while listing a link."""

    cancel: threading.Event
    emit: Callable[[Event], None]
    retries: int = 5
    connect_timeout: float = 15.0
    read_timeout: float = 60.0

    @property
    def timeout(self) -> tuple[float, float]:
        return (self.connect_timeout, self.read_timeout)

    def retry(self, action: Callable[[], T], *, what: str, link: str = "") -> T:
        """Run action with retries, reporting each retry as a warning event."""

        def on_retry(attempt: int, attempts: int, exc: BaseException, delay: float) -> None:
            self.emit(Event("warning", link=link,
                            message=f"{what}: attempt {attempt}/{attempts} failed "
                                    f"({describe(exc)}); retrying in {delay:.0f}s"))

        return with_retries(action, attempts=self.retries, what=what,
                            cancel=self.cancel, on_retry=on_retry)


class Site:
    """A supported file host."""

    name: str = ""

    def can_handle(self, url: str) -> bool:
        raise NotImplementedError

    def list(self, url: str, password: str | None, ctx: SiteContext) -> Listing:
        """Find the files behind url. Raises D4AError subclasses on failure."""
        raise NotImplementedError
