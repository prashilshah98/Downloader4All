"""Downloader4All: one downloader for gofile.io, filester.me, Bunkr, Koofr and MEGA links."""

from __future__ import annotations

from .api import Downloader, Options
from .errors import Cancelled, D4AError, HttpError, PasswordRequiredError, UnsupportedLinkError
from .models import Event, Failure, Link, Summary

__version__ = "0.1.0"

__all__ = [
    "Cancelled",
    "D4AError",
    "Downloader",
    "Event",
    "Failure",
    "HttpError",
    "Link",
    "Options",
    "PasswordRequiredError",
    "Summary",
    "UnsupportedLinkError",
    "__version__",
]
