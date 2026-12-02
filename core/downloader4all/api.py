"""The public entry point: Downloader.download(links) -> Summary.

Used the same way by the command line and by apps (e.g. an Android UI):

    from downloader4all import Downloader, Options

    downloader = Downloader(Options(dest="/sdcard/Download/D4A"), on_event=print)
    summary = downloader.download(["https://gofile.io/d/abc", "https://bunkr.si/a/xyz"])
    # From another thread (e.g. a Cancel button): downloader.cancel()

on_event is called from worker threads; keep it quick and thread-safe.
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from .engine import MB, Engine, EngineOptions
from .errors import Cancelled, UnsupportedLinkError
from .http import describe
from .models import Event, Failure, Link, Listing, RemoteFile, Summary
from .naming import NameRegistry, safe_name
from .ratelimit import RateLimiter
from .sites import Site, SiteContext, default_sites

log = logging.getLogger("downloader4all")


@dataclass
class Options:
    dest: str = "downloads"              # base folder
    workers: int = 3                     # files downloaded at the same time
    connections: int = 4                 # connections per large file (1 = off)
    min_split_mb: int = 64               # split files at least this big
    retries: int = 5                     # attempts per file / per request
    connect_timeout: float = 15.0
    read_timeout: float = 60.0
    rate_limit_kbps: float | None = None  # total speed cap in KB/s (None = unlimited)
    include: list[str] = field(default_factory=list)
    ignore: list[str] = field(default_factory=list)
    site_folders: bool = True            # dest/<site>/...
    link_folders: bool = True            # dest/<site>/<album or folder>/...
    password: str | None = None          # default password for links without one
    gofile_token: str | None = None      # your own gofile account token (optional)


class Downloader:
    def __init__(self, options: Options | None = None,
                 on_event: Callable[[Event], None] | None = None,
                 sites: list[Site] | None = None) -> None:
        self.options = options or Options()
        self._on_event = on_event
        self._cancel = threading.Event()
        self.sites = sites if sites is not None else default_sites(self.options.gofile_token)
        self._limiter = RateLimiter(
            self.options.rate_limit_kbps * 1024 if self.options.rate_limit_kbps else None,
        )
        self._registries: dict[str, NameRegistry] = {}
        self._registries_lock = threading.Lock()
        self._engine = Engine(
            EngineOptions(
                retries=self.options.retries,
                connect_timeout=self.options.connect_timeout,
                read_timeout=self.options.read_timeout,
                connections=self.options.connections,
                min_split_size=self.options.min_split_mb * MB,
                include=list(self.options.include),
                ignore=list(self.options.ignore),
            ),
            self._cancel,
            self._emit,
            self._limiter,
        )

    # ------------------------------------------------------------------ public

    def cancel(self) -> None:
        """Stop as soon as possible; partial files are kept for the next run."""
        self._cancel.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def find_site(self, url: str) -> Site | None:
        return next((site for site in self.sites if site.can_handle(url)), None)

    def download(self, links: Iterable[str | Link]) -> Summary:
        """Download every link. Never raises for per-link/per-file problems."""
        summary = Summary()
        executor = ThreadPoolExecutor(max_workers=max(1, self.options.workers))
        pending: dict[Future, tuple[str, str]] = {}
        try:
            for item in links:
                if self._cancel.is_set():
                    break
                link = item if isinstance(item, Link) else Link(str(item))
                listing = self._list(link, summary)
                if listing is None:
                    continue
                for remote, folder in self._plan(listing):
                    future = executor.submit(self._download_one, remote, folder, listing.url)
                    pending[future] = (listing.url, remote.name or remote.key)
                self._collect(pending, summary, block=False)
            while pending:
                self._collect(pending, summary, block=True)
        except KeyboardInterrupt:
            # Ctrl-C (CLI): stop workers, keep partial files, still return a summary.
            self._cancel.set()
            executor.shutdown(wait=True, cancel_futures=True)
            self._collect(pending, summary, block=False)
            summary.cancelled = True
        finally:
            executor.shutdown(wait=True, cancel_futures=True)

        summary.cancelled = summary.cancelled or self._cancel.is_set()
        self._emit(Event("finished", count=len(summary.downloaded),
                         message=f"{len(summary.downloaded)} downloaded, "
                                 f"{len(summary.skipped)} skipped, {len(summary.failed)} failed"
                                 + (", cancelled" if summary.cancelled else "")))
        return summary

    # ----------------------------------------------------------------- helpers

    def _emit(self, event: Event) -> None:
        if self._on_event is None:
            return
        try:
            self._on_event(event)
        except Exception:  # noqa: BLE001 -- a broken UI callback must not stop downloads
            log.exception("on_event callback failed")

    def _context(self) -> SiteContext:
        return SiteContext(cancel=self._cancel, emit=self._emit, retries=self.options.retries,
                           connect_timeout=self.options.connect_timeout,
                           read_timeout=self.options.read_timeout)

    def _list(self, link: Link, summary: Summary) -> Listing | None:
        url = link.url.strip()
        self._emit(Event("link_started", link=url))
        site = self.find_site(url)
        try:
            if site is None:
                raise UnsupportedLinkError(
                    "unsupported link (supported: gofile.io/d/..., filester.me/f/... or /d/..., "
                    "bunkr.*/a/..., /f/..., /v/..., /i/..., app.koofr.net/links/..., k00.fr/..., "
                    "mega.nz/file/...#key or mega.nz/folder/...#key)",
                )
            listing = site.list(url, link.password or self.options.password, self._context())
        except Cancelled:
            return None
        except Exception as exc:  # noqa: BLE001 -- reported, then the next link runs
            message = describe(exc)
            summary.failed.append(Failure(url, "", message))
            self._emit(Event("link_failed", link=url, message=message))
            return None

        for warning in listing.warnings:
            summary.failed.append(Failure(url, "", warning))
            self._emit(Event("warning", link=url, message=warning))
        self._emit(Event("link_listed", link=url, count=len(listing.files),
                         path=str(self._link_folder(listing)), message=listing.folder or ""))
        return listing

    def _link_folder(self, listing: Listing) -> Path:
        folder = Path(self.options.dest)
        if self.options.site_folders:
            folder /= listing.site
        if self.options.link_folders and listing.folder:
            folder /= safe_name(listing.folder, fallback=listing.site)
        return folder

    def _plan(self, listing: Listing) -> list[tuple[RemoteFile, Path]]:
        base = self._link_folder(listing)
        planned = [(remote, base.joinpath(*remote.subdir)) for remote in listing.files]
        # Hand out names in listing order *before* downloading in parallel, so that
        # same-named files always get the same "(1)", "(2)" suffix on every run
        # (otherwise a re-run could swap them and see the wrong file as existing).
        for remote, folder in planned:
            if remote.name is not None:
                self._registry(folder).claim(safe_name(remote.name), remote.key)
        return planned

    def _registry(self, folder: Path) -> NameRegistry:
        key = str(folder.resolve()).lower()
        with self._registries_lock:
            return self._registries.setdefault(key, NameRegistry())

    def _download_one(self, remote: RemoteFile, folder: Path, link: str):
        return self._engine.run(remote, folder, self._registry(folder), link)

    def _collect(self, pending: dict[Future, tuple[str, str]], summary: Summary, *, block: bool) -> None:
        if not pending:
            return
        done, _ = wait(pending, timeout=0.5 if block else 0, return_when=FIRST_COMPLETED)
        for future in done:
            link, name = pending.pop(future)
            if future.cancelled():
                continue
            try:
                result = future.result()
            except Cancelled:
                continue
            except Exception as exc:  # noqa: BLE001
                message = describe(exc)
                summary.failed.append(Failure(link, name, message))
                self._emit(Event("file_failed", link=link, file=name, message=message))
                continue
            (summary.downloaded if result.status == "done" else summary.skipped).append(str(result.path))
