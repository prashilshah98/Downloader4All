"""Data passed between the site modules, the engine and the caller (CLI or app)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from pathlib import Path

    import requests


@dataclass
class FileInfo:
    """Everything needed for one download attempt of one file.

    Produced by RemoteFile.resolve(), which the engine calls before every attempt, so
    short-lived signed links are always fresh.
    """

    url: str
    headers: dict[str, str] = field(default_factory=dict)
    name: str | None = None      # filled in when the listing did not know the name
    size: int | None = None      # filled in when known
    mtime: datetime | None = None
    # Encrypted downloads (MEGA): decrypt(offset) returns a function that turns the
    # bytes received from that file offset on into the real file bytes.
    decrypt: Callable[[int], Callable[[bytes], bytes]] | None = None


@dataclass
class RemoteFile:
    """One file found behind a link."""

    site: str
    key: str                                  # stable id (slug, link, item page...)
    resolve: Callable[[], FileInfo]           # returns a fresh download link
    session: requests.Session                 # session (cookies/auth) to download with
    name: str | None = None                   # None = only known after resolve()
    size: int | None = None                   # None = unknown until downloading
    subdir: tuple[str, ...] = ()              # sub-folders inside the link's folder
    mtime: datetime | None = None             # upload date, applied to the saved file
    # Optional integrity check of the finished file (MEGA's MAC); raises if it is bad.
    verify: Callable[[Path], None] | None = None


@dataclass
class Listing:
    """What a link points to: a folder/album of files, or a single file."""

    site: str
    url: str
    folder: str | None                        # None = single file, no own folder
    files: list[RemoteFile]
    warnings: list[str] = field(default_factory=list)


@dataclass
class Link:
    """A link to download, with an optional password (gofile)."""

    url: str
    password: str | None = None


@dataclass
class Event:
    """Progress/status notification sent to the caller's on_event callback.

    kind is one of:
      link_started, link_listed, link_failed, warning,
      file_started, file_progress, file_retry, file_done, file_skipped, file_failed,
      finished
    """

    kind: str
    link: str = ""
    file: str = ""            # file name (display)
    path: str = ""            # full local path, when known
    done: int = 0             # bytes written so far (file_progress)
    total: int | None = None  # file size, when known
    speed: float = 0.0        # bytes per second (file_progress)
    count: int = 0            # number of files (link_listed)
    message: str = ""


@dataclass
class Failure:
    link: str
    file: str
    message: str


@dataclass
class Summary:
    """Result of Downloader.download()."""

    downloaded: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[Failure] = field(default_factory=list)
    cancelled: bool = False

    @property
    def ok(self) -> bool:
        return not self.failed and not self.cancelled
