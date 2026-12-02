"""Koofr: public share links (app.koofr.net/links/<id>, short k00.fr/<code>).

Uses the same public JSON API as Koofr's own share page:
  GET /api/v2/public/links/<id>?password=...                 link info (name, ...)
  GET /api/v2/public/links/<id>/bundle?path=/x&password=...  a folder and its contents
and downloads each file from
  GET /content/links/<id>/files/get/<name>?path=/x/name&password=...

Checked against a real share: listing (name, type, size, modified, file/files) and
image downloads work. Downloads must send the share page as Referer, or Koofr answers
"Hotlinking not allowed" for every non-image file.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from urllib.parse import parse_qs, quote, urlparse

import requests

from ..errors import D4AError, PasswordRequiredError, UnsupportedLinkError
from ..http import check, json_or_retry, new_session
from ..models import FileInfo, Listing, RemoteFile
from ..naming import NameRegistry, safe_name
from .base import Site, SiteContext


class KoofrSite(Site):
    name = "koofr"
    HOSTS = frozenset({"app.koofr.net", "koofr.net", "www.koofr.net"})
    SHORT_HOSTS = frozenset({"k00.fr", "www.k00.fr"})
    API = "https://app.koofr.net/api/v2/public/links"
    CONTENT = "https://app.koofr.net/content/links"
    PAGE = "https://app.koofr.net/links"   # the share page; sent as Referer (see _file)
    LINK_RE = re.compile(r"^/links/([0-9A-Za-z-]+)/?$")
    SHORT_RE = re.compile(r"^/([0-9A-Za-z_-]+)/?$")

    def __init__(self) -> None:
        self.session = new_session({"User-Agent": "Mozilla/5.0", "Accept": "*/*"})

    # ------------------------------------------------------------------ links

    def can_handle(self, url: str) -> bool:
        parsed = urlparse(_with_scheme(url))
        host = parsed.netloc.lower()
        if host in self.HOSTS:
            return bool(self.LINK_RE.match(parsed.path))
        return host in self.SHORT_HOSTS and bool(self.SHORT_RE.match(parsed.path))

    def list(self, url: str, password: str | None, ctx: SiteContext) -> Listing:
        if not self.can_handle(url):
            raise UnsupportedLinkError(f"not a Koofr link: {url}")
        full = self._expand(_with_scheme(url), ctx)
        parsed = urlparse(full)
        match = self.LINK_RE.match(parsed.path)
        if not match or match.group(1).lower() == "notfound":
            raise D4AError("koofr: this link does not exist (or was removed)")
        link_id = match.group(1)
        start = _clean_path(parse_qs(parsed.query).get("path", ["/"])[0])
        pw = password or ""

        info = self._get_json(f"{self.API}/{link_id}", {"password": pw}, ctx, url,
                              what="reading the Koofr link", password_given=bool(password))
        bundle = self._bundle(link_id, start, pw, ctx, url, password_given=bool(password))
        root = bundle.get("file") if isinstance(bundle.get("file"), dict) else {}

        if root and not _is_dir(root):
            # The link (or the ?path=) points at one file.
            return Listing(self.name, url, None,
                           [self._file(link_id, start, root, (), pw)])

        files: list[RemoteFile] = []
        self._walk(link_id, start, bundle, (), pw, ctx, url, files, password_given=bool(password))
        title = str(info.get("name") or root.get("name") or "").strip()
        folder = f"{title} ({link_id[:8]})" if title else link_id
        if not files:
            raise D4AError("koofr: the shared folder is empty")
        return Listing(self.name, url, folder, files)

    # ---------------------------------------------------------------- helpers

    def _expand(self, url: str, ctx: SiteContext) -> str:
        """Follow a k00.fr short link to its app.koofr.net/links/<id> page."""
        if urlparse(url).netloc.lower() not in self.SHORT_HOSTS:
            return url

        def follow() -> str:
            response = self.session.get(url, allow_redirects=True, timeout=ctx.timeout, stream=True)
            response.close()
            if response.status_code == 404:  # noqa: PLR2004
                raise D4AError("koofr: this short link does not exist")
            check(response, "opening the Koofr short link")
            return response.url

        final = ctx.retry(follow, what="opening the Koofr short link", link=url)
        if urlparse(final).netloc.lower() not in self.HOSTS:
            raise D4AError("koofr: the short link did not lead to a Koofr share")
        return final

    def _get_json(self, api_url: str, params: dict[str, str], ctx: SiteContext, link: str,
                  *, what: str, password_given: bool) -> dict:
        def fetch() -> tuple[int, dict]:
            response = self.session.get(api_url, params=params, timeout=ctx.timeout)
            if response.status_code >= 500 or response.status_code == 429:  # noqa: PLR2004
                check(response, what)
            if response.status_code >= 400:  # noqa: PLR2004
                return response.status_code, _error_body(response)
            return response.status_code, json_or_retry(response, what)

        status, data = ctx.retry(fetch, what=what, link=link)
        if status < 400:  # noqa: PLR2004
            return data
        code = str((data.get("error") or {}).get("code") or data.get("code") or "")
        if status == 404 or code == "NotFound":  # noqa: PLR2004
            raise D4AError("koofr: this link does not exist (or was removed)")
        if status in (401, 403) or "password" in code.lower() or code == "Unauthorized":
            if password_given:
                raise PasswordRequiredError("koofr: wrong password")
            raise PasswordRequiredError("koofr: this link needs a password")
        raise D4AError(f"koofr: HTTP {status} while {what}" + (f" ({code})" if code else ""))

    def _bundle(self, link_id: str, path: str, pw: str, ctx: SiteContext, link: str,
                *, password_given: bool) -> dict:
        data = self._get_json(f"{self.API}/{link_id}/bundle", {"path": path, "password": pw},
                              ctx, link, what="listing the Koofr folder", password_given=password_given)
        if not isinstance(data.get("file"), dict) and not isinstance(data.get("files"), list):
            raise D4AError("koofr: unexpected reply while listing (the site may have changed)")
        return data

    def _walk(self, link_id: str, path: str, bundle: dict, subdir: tuple[str, ...], pw: str,
              ctx: SiteContext, link: str, out: list[RemoteFile], *, password_given: bool) -> None:
        children = bundle.get("files") or []
        folder_names = NameRegistry()
        for child in children:
            if ctx.cancel.is_set():
                return
            if not isinstance(child, dict) or not child.get("name"):
                continue
            child_path = _join(path, str(child["name"]))
            if _is_dir(child):
                child_name = folder_names.claim(safe_name(str(child["name"])), child_path)
                sub = self._bundle(link_id, child_path, pw, ctx, link, password_given=password_given)
                self._walk(link_id, child_path, sub, (*subdir, child_name), pw, ctx, link, out,
                           password_given=password_given)
            else:
                out.append(self._file(link_id, child_path, child, subdir, pw))

    def _file(self, link_id: str, path: str, data: dict, subdir: tuple[str, ...], pw: str) -> RemoteFile:
        name = str(data.get("name") or "").strip() or path.rstrip("/").rsplit("/", 1)[-1] or "file"
        size = data.get("size")
        url = (f"{self.CONTENT}/{link_id}/files/get/{quote(name)}"
               f"?path={quote(path)}&password={quote(pw)}")
        # Koofr refuses non-image downloads ("Hotlinking not allowed", HTTP 400) unless
        # the request comes from the share page. It also answers HEAD with 405, so files
        # are downloaded over one connection.
        headers = {"Referer": f"{self.PAGE}/{link_id}"}
        return RemoteFile(
            site=self.name,
            key=f"{link_id}:{path}",
            name=name,
            size=int(size) if isinstance(size, (int, float)) and size >= 0 else None,
            subdir=subdir,
            session=self.session,
            mtime=_mtime(data.get("modified")),
            resolve=lambda: FileInfo(url=url, headers=dict(headers)),
        )


def _with_scheme(url: str) -> str:
    url = url.strip()
    return url if "://" in url else f"https://{url}"


def _clean_path(path: str) -> str:
    path = "/" + path.strip().strip("/")
    return path if path != "/" else "/"


def _join(parent: str, name: str) -> str:
    return f"{parent.rstrip('/')}/{name}"


def _is_dir(data: dict) -> bool:
    kind = str(data.get("type") or "").lower()
    return kind in ("dir", "folder", "directory") or data.get("isDir") is True


def _mtime(value: object) -> datetime | None:
    """Koofr sends modification times as milliseconds since 1970."""
    if not isinstance(value, (int, float)) or value <= 0:
        return None
    seconds = value / 1000 if value > 10**11 else value  # tolerate seconds too
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _error_body(response: requests.Response) -> dict:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
