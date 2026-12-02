"""Supported sites. To add one: subclass Site and add it to default_sites()."""

from __future__ import annotations

from .base import Site, SiteContext
from .bunkr import BunkrSite
from .filester import FilesterSite
from .gofile import GofileSite
from .koofr import KoofrSite


def default_sites(gofile_token: str | None = None) -> list[Site]:
    return [GofileSite(token=gofile_token), FilesterSite(), BunkrSite(), KoofrSite()]


__all__ = ["BunkrSite", "FilesterSite", "GofileSite", "KoofrSite", "Site", "SiteContext", "default_sites"]
