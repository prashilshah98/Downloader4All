"""File and folder names that are valid on Windows, Linux and Android storage."""

from __future__ import annotations

import re
import threading
import unicodedata

_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_RESERVED = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
# Most file systems allow 255 bytes per name; stay well below so ".part" suffixes fit.
MAX_NAME_BYTES = 200


def _split_ext(name: str) -> tuple[str, str]:
    """Split 'movie.part1.mkv' into ('movie.part1', '.mkv'); short, space-free exts only."""
    dot = name.rfind(".")
    if dot > 0:
        ext = name[dot:]
        if len(ext) <= 16 and " " not in ext:  # noqa: PLR2004
            return name[:dot], ext
    return name, ""


def _truncate(name: str, max_bytes: int = MAX_NAME_BYTES) -> str:
    if len(name.encode("utf-8")) <= max_bytes:
        return name
    stem, ext = _split_ext(name)
    budget = max(1, max_bytes - len(ext.encode("utf-8")))
    stem = stem.encode("utf-8")[:budget].decode("utf-8", "ignore").rstrip(" .")
    return (stem or "file") + ext


def safe_name(name: str, fallback: str = "file") -> str:
    """Make one file/folder name safe everywhere.

    Replaces characters Windows/Android reject, collapses whitespace, strips trailing
    dots and spaces (Windows drops them silently), prefixes reserved device names
    (CON, NUL.txt ...) with '_' and limits the length.
    """
    name = unicodedata.normalize("NFC", name or "")
    name = _FORBIDDEN.sub("_", name)
    name = re.sub(r"\s+", " ", name).strip().rstrip(" .")
    if not name or name in {".", ".."}:
        name = fallback
    if name.split(".", 1)[0].strip().upper() in _RESERVED:
        name = f"_{name}"
    return _truncate(name)


def numbered(name: str, number: int) -> str:
    """'clip.mp4', 2 -> 'clip (2).mp4' (still within the length limit)."""
    stem, ext = _split_ext(name)
    suffix = f" ({number})"
    budget = MAX_NAME_BYTES - len(ext.encode("utf-8")) - len(suffix)
    stem = stem.encode("utf-8")[: max(1, budget)].decode("utf-8", "ignore").rstrip(" .")
    return f"{stem or 'file'}{suffix}{ext}"


class NameRegistry:
    """Hands out unique names inside one folder during a run (thread-safe).

    Two different files called 'a.jpg' become 'a.jpg' and 'a (1).jpg'. The same file
    (same key) always gets the name it was given first. Names compare
    case-insensitively, like on Windows.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._taken: set[str] = set()
        self._by_key: dict[str, str] = {}

    def claim(self, name: str, key: str) -> str:
        with self._lock:
            if key in self._by_key:
                return self._by_key[key]
            candidate = name
            number = 1
            while candidate.lower() in self._taken:
                candidate = numbered(name, number)
                number += 1
            self._taken.add(candidate.lower())
            self._by_key[key] = candidate
            return candidate
