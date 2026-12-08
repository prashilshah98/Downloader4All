"""Command line: python -m downloader4all <links or links.txt> [options]."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import threading
import time
from pathlib import Path

from . import __version__
from .api import Downloader, Options
from .models import Event, Link


def human(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} GB"


def parse_link_lines(text: str) -> list[Link]:
    """One 'url [password]' per line; blank lines and lines starting with '#' are skipped.

    Shared by links.txt files and apps (e.g. the Android app's links box). A '#' inside a
    link (MEGA keys) is kept: only a '#' at the start of a line makes a comment.
    """
    links: list[Link] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(maxsplit=1)
        links.append(Link(parts[0], parts[1].strip() if len(parts) > 1 else None))
    return links


def read_links(sources: list[str]) -> list[Link]:
    """URLs as given, plus the lines of any text file ('url [password]', '#' comments)."""
    links: list[Link] = []
    for source in sources:
        path = Path(source).expanduser()
        if "://" not in source and path.is_file():
            links.extend(parse_link_lines(path.read_text(encoding="utf-8-sig")))
        else:
            links.append(Link(source))
    return links


class Console:
    """Prints status lines and keeps one live progress line at the bottom (terminals only)."""

    def __init__(self, *, quiet: bool) -> None:
        self.quiet = quiet
        self.live = sys.stdout.isatty() and not quiet
        self.width = max(40, min(shutil.get_terminal_size((100, 20)).columns - 1, 150))
        self.lock = threading.Lock()
        self.active: dict[str, Event] = {}
        self.last_draw = 0.0
        self.drawn = False

    def line(self, text: str, *, error: bool = False, always: bool = False) -> None:
        with self.lock:
            self._clear()
            if error or always or not self.quiet:
                print(text, file=sys.stderr if error else sys.stdout, flush=True)
            self._draw(force=True)

    def _clear(self) -> None:
        if self.drawn:
            sys.stdout.write("\r" + " " * self.width + "\r")
            sys.stdout.flush()
            self.drawn = False

    def _draw(self, *, force: bool = False) -> None:
        if not self.live or not self.active:
            return
        now = time.monotonic()
        if not force and now - self.last_draw < 0.3:  # noqa: PLR2004
            return
        self.last_draw = now
        parts = []
        speed = sum(e.speed for e in self.active.values())
        for event in list(self.active.values())[:3]:
            percent = f"{event.done / event.total * 100:4.0f}%" if event.total else human(event.done)
            parts.append(f"{event.file[:28]} {percent}")
        text = f"[{len(self.active)} active, {human(speed)}/s] " + " | ".join(parts)
        sys.stdout.write("\r" + text[: self.width].ljust(self.width))
        sys.stdout.flush()
        self.drawn = True

    def handle(self, event: Event) -> None:  # noqa: C901, PLR0912
        kind = event.kind
        if kind == "file_progress":
            with self.lock:
                self.active[event.path] = event
                self._draw()
            return
        if kind in ("file_done", "file_skipped", "file_failed"):
            with self.lock:
                self.active.pop(event.path, None)
        if kind == "link_started":
            self.line(f"\n>> {event.link}")
        elif kind == "link_listed":
            self.line(f"   {event.count} file(s) -> {event.path}")
        elif kind == "link_failed":
            self.line(f"   [FAIL] {event.message}", error=True)
        elif kind == "warning":
            self.line(f"   [warn] {event.message}")
        elif kind == "file_started":
            size = f" ({human(event.total)})" if event.total else ""
            self.line(f"   [get ] {event.file}{size}")
        elif kind == "file_retry":
            self.line(f"   [retry] {event.file}: {event.message}")
        elif kind == "file_done":
            self.line(f"   [done] {event.file} ({human(event.total or 0)})")
        elif kind == "file_skipped":
            self.line(f"   [skip] {event.file}: {event.message}")
        elif kind == "file_failed":
            self.line(f"   [FAIL] {event.file}: {event.message}", error=True)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="downloader4all",
        description="Download gofile.io, filester.me, Bunkr, Koofr and MEGA links (folders, albums or files).",
    )
    parser.add_argument("links", nargs="+",
                        help="links and/or text files with one link per line ('url [password]')")
    parser.add_argument("-o", "--output", default="downloads", help="base folder (default: ./downloads)")
    parser.add_argument("-p", "--password", help="password for links that need one (gofile, Koofr)")
    parser.add_argument("-w", "--workers", type=int, default=3, help="files at the same time (default 3)")
    parser.add_argument("-c", "--connections", type=int, default=4,
                        help="connections per large file, 1 = off (default 4)")
    parser.add_argument("--min-split-mb", type=int, default=64,
                        help="only use several connections for files this big (default 64)")
    parser.add_argument("-r", "--retries", type=int, default=5, help="attempts per file (default 5)")
    parser.add_argument("--timeout", type=float, default=60.0,
                        help="seconds without data before retrying (default 60)")
    parser.add_argument("--rate-limit", type=float, metavar="KB/S", help="total speed limit in KB/s")
    parser.add_argument("--include", nargs="+", default=[], metavar="TEXT",
                        help="only download files whose names contain one of these")
    parser.add_argument("--ignore", nargs="+", default=[], metavar="TEXT",
                        help="skip files whose names contain one of these")
    parser.add_argument("--no-site-folders", action="store_true",
                        help="don't put files under <output>/<site>/")
    parser.add_argument("--no-link-folders", action="store_true",
                        help="don't create a folder per album/folder link")
    parser.add_argument("--gofile-token", default=os.environ.get("GF_TOKEN"),
                        help="your gofile account token (default: $GF_TOKEN, else a guest account)")
    parser.add_argument("-q", "--quiet", action="store_true", help="only print errors and the summary")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass

    args = parse_args(sys.argv[1:] if argv is None else argv)
    links = read_links(args.links)
    if not links:
        print("No links given.", file=sys.stderr)
        return 2

    options = Options(
        dest=args.output, workers=args.workers, connections=args.connections,
        min_split_mb=args.min_split_mb, retries=args.retries, read_timeout=args.timeout,
        rate_limit_kbps=args.rate_limit, include=args.include, ignore=args.ignore,
        site_folders=not args.no_site_folders, link_folders=not args.no_link_folders,
        password=args.password, gofile_token=args.gofile_token,
    )
    console = Console(quiet=args.quiet)
    downloader = Downloader(options, on_event=console.handle)

    started = time.monotonic()
    summary = downloader.download(links)
    elapsed = time.monotonic() - started

    console.line(
        f"\nFinished in {elapsed:.0f}s: {len(summary.downloaded)} downloaded, "
        f"{len(summary.skipped)} skipped, {len(summary.failed)} failed"
        + (" (stopped by you - run the same command again to resume)" if summary.cancelled else ""),
        always=True,
    )
    for failure in summary.failed:
        target = f"{failure.file}: " if failure.file else ""
        console.line(f"  - {failure.link}\n    {target}{failure.message}", error=True)

    if summary.cancelled:
        return 130
    return 0 if summary.ok else 1
