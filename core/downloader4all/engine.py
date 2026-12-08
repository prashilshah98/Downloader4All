"""Shared download engine: resume, retries, size checks and multi-connection downloads.

For every file:
  1. resolve() the file (fresh link; also gives the name/size when the listing didn't),
  2. pick a unique, safe name and skip it if it is already complete on disk,
  3. download into "<name>.part" (resuming with a Range request), or for large files
     on servers that support ranges, into "<name>.partN" pieces over several
     connections, then verify the size and rename into place,
  4. on a temporary error, wait and retry with a freshly resolved link; partial data
     is always kept, so later attempts (and later runs) continue where they stopped.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from .errors import Cancelled, D4AError, HttpError, RetryableError
from .http import backoff_delay, check, describe, is_retryable
from .models import Event, FileInfo, RemoteFile
from .naming import NameRegistry, safe_name

if TYPE_CHECKING:
    import requests

    from .ratelimit import RateLimiter

KB = 1024
MB = 1024 * KB
READ_SIZE = 64 * KB
PART_SUFFIX = ".part"
PLAN_SUFFIX = ".parts.json"
_CONTENT_RANGE_RE = re.compile(r"bytes (\d+)-(\d+)/(\d+|\*)")


@dataclass
class EngineOptions:
    retries: int = 5                      # attempts per file
    connect_timeout: float = 15.0
    read_timeout: float = 60.0            # longest silence between received bytes
    connections: int = 4                  # connections per large file (1 = off)
    min_split_size: int = 64 * MB         # only split files at least this big
    include: list[str] = field(default_factory=list)   # keep names containing any
    ignore: list[str] = field(default_factory=list)    # drop names containing any


@dataclass
class FileResult:
    status: str     # "done" or "skipped"
    path: Path
    reason: str = ""


class _Progress:
    """Counts bytes for one file (from one or many threads) and emits throttled events."""

    def __init__(self, emit: Callable[[Event], None], link: str, name: str, path: Path,
                 total: int | None, already: int) -> None:
        self._emit = emit
        self._link = link
        self._name = name
        self._path = str(path)
        self.total = total
        self.done = already
        self._session_bytes = 0
        self._started = time.monotonic()
        self._last_emit = 0.0
        self._lock = threading.Lock()

    def add(self, num_bytes: int) -> None:
        with self._lock:
            self.done += num_bytes
            self._session_bytes += num_bytes
            now = time.monotonic()
            if now - self._last_emit < 0.25:  # noqa: PLR2004
                return
            self._last_emit = now
            event = self._event(now)
        self._emit(event)

    def _event(self, now: float) -> Event:
        speed = self._session_bytes / max(now - self._started, 1e-6)
        return Event("file_progress", link=self._link, file=self._name, path=self._path,
                     done=self.done, total=self.total, speed=speed)


class _NoRanges(Exception):
    """The server ignored a Range request; fall back to a single connection."""


class Engine:
    def __init__(self, options: EngineOptions, cancel: threading.Event,
                 emit: Callable[[Event], None], limiter: RateLimiter) -> None:
        self.options = options
        self.cancel = cancel
        self.emit = emit
        self.limiter = limiter

    # ------------------------------------------------------------------ public

    def run(self, remote: RemoteFile, folder: Path, names: NameRegistry, link: str) -> FileResult:
        """Download one file into folder. Raises on failure (D4AError, Cancelled...)."""
        opts = self.options
        info: FileInfo | None = None

        name = remote.name
        if name is None:
            info = self._resolve(remote, link)
            name = info.name or remote.key.rstrip("/").rsplit("/", 1)[-1] or "file"
        name = names.claim(safe_name(name), remote.key)
        path = folder / name

        if opts.include and not any(word.lower() in name.lower() for word in opts.include):
            return self._skipped(link, name, path, "not in the include list")
        if opts.ignore and any(word.lower() in name.lower() for word in opts.ignore):
            return self._skipped(link, name, path, "matches the ignore list")

        known_size = remote.size if remote.size is not None else (info.size if info else None)
        if path.exists():
            existing = path.stat().st_size
            if known_size is None or existing == known_size:
                return self._skipped(link, name, path, "already downloaded")
            return self._skipped(
                link, name, path,
                f"a different file with this name already exists ({existing} bytes, "
                f"expected {known_size}); delete or rename it to download again",
            )

        folder.mkdir(parents=True, exist_ok=True)
        self.emit(Event("file_started", link=link, file=name, path=str(path), total=known_size))

        refreshed_after_denied = False
        no_ranges = False
        last_error: BaseException | None = None
        attempt = 0
        while attempt < max(1, opts.retries):
            attempt += 1
            if self.cancel.is_set():
                raise Cancelled()
            try:
                if info is None:
                    info = self._resolve(remote, link)
                size = remote.size if remote.size is not None else info.size
                if not no_ranges and self._should_split(remote.session, info, size):
                    try:
                        self._download_split(remote.session, info, path, link, name,
                                             size if size is not None else info.size)
                    except _NoRanges:
                        no_ranges = True
                        self._download_single(remote.session, info, path, size, link, name)
                else:
                    self._download_single(remote.session, info, path, size, link, name)
                if remote.verify is not None:
                    try:
                        remote.verify(path)
                    except Exception:
                        path.unlink(missing_ok=True)  # damaged: download again next attempt
                        raise
            except Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001 -- classified below
                last_error = exc
                info = None  # get a fresh (re-signed) link for the next attempt
                denied = isinstance(exc, HttpError) and exc.status_code in (401, 403, 410)
                if denied and not refreshed_after_denied and attempt < opts.retries:
                    # Signed links expire; one immediate retry with a new link.
                    refreshed_after_denied = True
                    self._retry_event(link, name, attempt, exc, 0)
                    continue
                if not is_retryable(exc) or attempt >= opts.retries:
                    break
                delay = backoff_delay(attempt)
                self._retry_event(link, name, attempt, exc, delay)
                if self.cancel.wait(delay):
                    raise Cancelled() from None
                continue

            mtime = info.mtime or remote.mtime
            if mtime is not None:
                try:
                    stamp = mtime.timestamp()
                    os.utime(path, (stamp, stamp))
                except (OSError, OverflowError, ValueError):
                    pass
            self.emit(Event("file_done", link=link, file=name, path=str(path),
                            done=path.stat().st_size, total=path.stat().st_size))
            return FileResult("done", path)

        message = describe(last_error) if last_error else "unknown error"
        if last_error is not None and is_retryable(last_error):
            message = f"gave up after {opts.retries} attempts: {message}"
        raise D4AError(f"{message} (partial data kept; run again to resume)")

    # ----------------------------------------------------------------- helpers

    def _resolve(self, remote: RemoteFile, link: str) -> FileInfo:
        """Call remote.resolve() with retries for temporary errors."""
        attempts = max(1, self.options.retries)
        for attempt in range(1, attempts + 1):
            if self.cancel.is_set():
                raise Cancelled()
            try:
                return remote.resolve()
            except Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                if not is_retryable(exc) or attempt >= attempts:
                    raise
                delay = backoff_delay(attempt)
                self._retry_event(link, remote.name or remote.key, attempt, exc, delay)
                if self.cancel.wait(delay):
                    raise Cancelled() from None
        raise D4AError("could not resolve the file")  # pragma: no cover

    def _skipped(self, link: str, name: str, path: Path, reason: str) -> FileResult:
        self.emit(Event("file_skipped", link=link, file=name, path=str(path), message=reason))
        return FileResult("skipped", path, reason)

    def _retry_event(self, link: str, name: str, attempt: int, exc: BaseException,
                     delay: float) -> None:
        when = f"in {delay:.0f}s" if delay >= 1 else "now"
        self.emit(Event("file_retry", link=link, file=name,
                        message=f"attempt {attempt} failed ({describe(exc)}); retrying {when}"))

    def _timeout(self) -> tuple[float, float]:
        return (self.options.connect_timeout, self.options.read_timeout)

    def _headers(self, info: FileInfo, extra: dict[str, str] | None = None) -> dict[str, str]:
        # identity: sizes must match bytes on disk (no transparent gzip)
        return {**info.headers, "Accept-Encoding": "identity", **(extra or {})}

    def _write_stream(self, response: requests.Response, handle, progress: _Progress,
                      transform: Callable[[bytes], bytes] | None = None) -> int:
        written = 0
        for chunk in response.iter_content(chunk_size=READ_SIZE):
            if self.cancel.is_set():
                raise Cancelled()
            if not chunk:
                continue
            if transform is not None:
                chunk = transform(chunk)
            handle.write(chunk)
            written += len(chunk)
            self.limiter.consume(len(chunk))
            progress.add(len(chunk))
        return written

    # ------------------------------------------------------- single connection

    def _download_single(self, session: requests.Session, info: FileInfo, path: Path,
                         size: int | None, link: str, name: str) -> None:
        temp = path.with_name(path.name + PART_SUFFIX)
        existing = temp.stat().st_size if temp.is_file() else 0
        if size is not None and existing > size:
            temp.unlink()
            existing = 0
        if size is not None and existing == size and size > 0:
            temp.replace(path)
            return

        extra = {"Range": f"bytes={existing}-"} if existing else None
        with session.get(info.url, headers=self._headers(info, extra), stream=True,
                         timeout=self._timeout()) as response:
            if response.status_code == 416 and existing:  # noqa: PLR2004
                temp.unlink(missing_ok=True)
                raise RetryableError("the server refused to resume; starting over")
            check(response, f"downloading {name}")

            total = size
            if existing and response.status_code == 206:  # noqa: PLR2004
                match = _CONTENT_RANGE_RE.fullmatch(response.headers.get("Content-Range", ""))
                if match is None or int(match.group(1)) != existing:
                    temp.unlink(missing_ok=True)
                    raise RetryableError("the server resumed at the wrong position; starting over")
                if total is None and match.group(3) != "*":
                    total = int(match.group(3))
            else:
                existing = 0  # full file (server ignored or we didn't send Range)
                length = response.headers.get("Content-Length")
                if total is None and length and length.isdigit():
                    total = int(length)

            progress = _Progress(self.emit, link, name, path, total, existing)
            transform = info.decrypt(existing) if info.decrypt else None
            with temp.open("ab" if existing else "wb") as handle:
                self._write_stream(response, handle, progress, transform)

        actual = temp.stat().st_size
        if total is not None:
            if actual > total:
                temp.unlink(missing_ok=True)
                raise RetryableError(f"received more data than expected ({actual} > {total} bytes)")
            if actual < total:
                raise RetryableError(f"the download ended early ({actual} of {total} bytes)")
        elif actual == 0:
            raise RetryableError("the server sent an empty file")
        temp.replace(path)

    # ----------------------------------------------------- several connections

    def _should_split(self, session: requests.Session, info: FileInfo, size: int | None) -> bool:
        opts = self.options
        if opts.connections <= 1:
            return False
        if size is not None and size < opts.min_split_size:
            return False
        try:
            head = session.head(info.url, headers=self._headers(info), allow_redirects=True,
                                timeout=self._timeout())
        except Exception:  # noqa: BLE001 -- HEAD is only a hint
            return False
        if head.status_code >= 400:  # noqa: PLR2004
            return False
        length = head.headers.get("Content-Length", "")
        if not length.isdigit():
            return False
        head_size = int(length)
        if size is not None and head_size != size:
            return False
        if size is None:
            info.size = head_size
        return (head.headers.get("Accept-Ranges", "").lower() == "bytes"
                and head_size >= opts.min_split_size)

    def _plan(self, path: Path, size: int) -> list[tuple[int, int]]:
        """Byte ranges for the pieces; saved so a resumed download reuses them."""
        plan_path = path.with_name(path.name + PLAN_SUFFIX)
        if plan_path.is_file():
            try:
                data = json.loads(plan_path.read_text(encoding="utf-8"))
                if data.get("size") == size:
                    return [(int(a), int(b)) for a, b in data["ranges"]]
            except (ValueError, KeyError, TypeError, OSError):
                pass
        units = max(1, self.options.connections) * 4
        unit = min(max(size // units, 4 * MB), 64 * MB)
        ranges = [(start, min(start + unit, size) - 1) for start in range(0, size, unit)]
        try:
            plan_path.write_text(json.dumps({"size": size, "ranges": ranges}), encoding="utf-8")
        except OSError:
            pass
        return ranges

    def _download_split(self, session: requests.Session, info: FileInfo, path: Path,
                        link: str, name: str, size: int | None) -> None:
        # size comes from the listing (gofile, Filester: resolve() doesn't repeat it) or,
        # when the listing didn't know it, from the HEAD request in _should_split.
        if size is None:
            raise _NoRanges()
        ranges = self._plan(path, size)
        pieces = [path.with_name(f"{path.name}{PART_SUFFIX}{i}") for i in range(len(ranges))]

        already = 0
        for piece, (start, end) in zip(pieces, ranges):
            if piece.is_file():
                have = piece.stat().st_size
                if have > end - start + 1:
                    piece.unlink()
                else:
                    already += have
        progress = _Progress(self.emit, link, name, path, size, already)

        errors: list[BaseException] = []
        no_ranges = threading.Event()

        def fetch_piece(index: int) -> None:
            if self.cancel.is_set() or no_ranges.is_set() or errors:
                return
            piece = pieces[index]
            start, end = ranges[index]
            have = piece.stat().st_size if piece.is_file() else 0
            if have == end - start + 1:
                return
            extra = {"Range": f"bytes={start + have}-{end}"}
            try:
                with session.get(info.url, headers=self._headers(info, extra), stream=True,
                                 timeout=self._timeout()) as response:
                    check(response, f"downloading {name}")
                    if response.status_code != 206:  # noqa: PLR2004
                        no_ranges.set()
                        return
                    match = _CONTENT_RANGE_RE.fullmatch(response.headers.get("Content-Range", ""))
                    if match is None or int(match.group(1)) != start + have:
                        raise RetryableError("the server sent the wrong part of the file")
                    transform = info.decrypt(start + have) if info.decrypt else None
                    with piece.open("ab") as handle:
                        self._write_stream(response, handle, progress, transform)
                if piece.stat().st_size != end - start + 1:
                    raise RetryableError("a part of the file ended early")
            except BaseException as exc:  # noqa: BLE001 -- reported after all pieces stop
                errors.append(exc)

        with ThreadPoolExecutor(max_workers=max(1, self.options.connections)) as pool:
            list(pool.map(fetch_piece, range(len(ranges))))

        if self.cancel.is_set():
            raise Cancelled()
        if no_ranges.is_set():
            raise _NoRanges()
        if errors:
            cancelled = [e for e in errors if isinstance(e, Cancelled)]
            raise cancelled[0] if cancelled else errors[0]

        # All pieces complete: join them into "<name>.part", then rename into place.
        temp = path.with_name(path.name + PART_SUFFIX)
        with temp.open("wb") as out:
            for piece in pieces:
                with piece.open("rb") as handle:
                    while True:
                        block = handle.read(4 * MB)
                        if not block:
                            break
                        out.write(block)
        if temp.stat().st_size != size:
            temp.unlink(missing_ok=True)
            raise RetryableError("joined file has the wrong size")
        temp.replace(path)
        for piece in pieces:
            piece.unlink(missing_ok=True)
        path.with_name(path.name + PLAN_SUFFIX).unlink(missing_ok=True)
