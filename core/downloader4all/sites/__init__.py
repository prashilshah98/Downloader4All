"""Supported sites. To add one: subclass Site and add it to default_sites()."""

from __future__ import annotations

from .base import Site, SiteContext
from .bunkr import BunkrSite
from .filester import FilesterSite
from .gofile import GofileSite


def default_sites(gofile_token: str | None = None) -> list[Site]:
    return [GofileSite(token=gofile_token), FilesterSite(), BunkrSite()]


__all__ = ["BunkrSite", "FilesterSite", "GofileSite", "Site", "SiteContext", "default_sites"]
