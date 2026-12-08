"""Bridge between the Android app (Kotlin) and the downloader4all core.

Kotlin calls start(text, options_json, listener) on a background thread; it blocks until
the run ends and returns a JSON summary. cancel() can be called from any thread. Every
core Event is passed to listener.onEvent(...) (a Kotlin object) from worker threads.
"""

from __future__ import annotations

import dataclasses
import json
import threading

from downloader4all import Downloader, Options
from downloader4all.cli import parse_link_lines

_lock = threading.Lock()
_active: Downloader | None = None


def start(text: str, options_json: str, listener) -> str:
    global _active
    raw = json.loads(options_json or "{}")
    known = {f.name for f in dataclasses.fields(Options)}
    options = Options(**{key: value for key, value in raw.items() if key in known})

    def on_event(event) -> None:
        listener.onEvent(
            event.kind, event.link, event.file, event.path,
            int(event.done), -1 if event.total is None else int(event.total),
            float(event.speed), int(event.count), event.message,
        )

    downloader = Downloader(options, on_event=on_event)
    with _lock:
        _active = downloader
    try:
        links = parse_link_lines(text)
        if not links:
            return json.dumps({"downloaded": 0, "skipped": 0, "failed": [], "cancelled": False,
                               "message": "no links"})
        summary = downloader.download(links)
    finally:
        with _lock:
            if _active is downloader:
                _active = None
    return json.dumps({
        "downloaded": len(summary.downloaded),
        "skipped": len(summary.skipped),
        "failed": [{"link": f.link, "file": f.file, "message": f.message} for f in summary.failed],
        "cancelled": summary.cancelled,
    })


def cancel() -> None:
    with _lock:
        downloader = _active
    if downloader is not None:
        downloader.cancel()
