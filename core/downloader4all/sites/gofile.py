"""gofile.io: folders (with sub-folders) and single files, optionally password protected.

Ported from ltsdw/gofile-downloader (with its fixes). Uses gofile's JSON API with a
guest account (or your own token) and the X-Website-Token header the website sends.
"""

from __future__ import annotations

import hashlib
import threading
import time
from urllib.parse import urlparse

from ..errors import D4AError, PasswordRequiredError, RetryableError, UnsupportedLinkError
from ..http import check, json_or_retry, new_session
from ..models import FileInfo, Listing, RemoteFile
from ..naming import NameRegistry, safe_name
from .base import Site, SiteContext


class GofileSite(Site):
    name = "gofile"
    HOSTS = frozenset({"gofile.io", "www.gofile.io"})
    API = "https://api.gofile.io"
    COOKIE_DOMAIN = ".gofile.io"
    USER_AGENT = "Mozilla/5.0"
    # Fixed value from gofile's website code, mixed into X-Website-Token. If gofile
    # changes it, listing fails with "error-notPremium"/401 until this is updated.
    WEBSITE_SALT = "12af056dacea0b"

    def __init__(self, token: str | None = None) -> None:
        self._token = token or None
        self._lock = threading.Lock()
        self.session = new_session({
            "User-Agent": self.USER_AGENT,
            "Accept": "*/*",
            "Accept-Encoding": "gzip",
            "Origin": "https://gofile.io",
            "Referer": "https://gofile.io/",
        })
        if self._token:
            self._apply_token(self._token)

    # ------------------------------------------------------------------ links

    def can_handle(self, url: str) -> bool:
        parsed = urlparse(url)
        parts = [p for p in parsed.path.split("/") if p]
        return parsed.netloc.lower() in self.HOSTS and len(parts) >= 2 and parts[0] == "d"  # noqa: PLR2004

    def list(self, url: str, password: str | None, ctx: SiteContext) -> Listing:
        if not self.can_handle(url):
            raise UnsupportedLinkError(f"not a gofile link: {url}")
        content_id = [p for p in urlparse(url).path.split("/") if p][1]
        self._account_token(ctx, url)
        hashed = hashlib.sha256(password.encode()).hexdigest() if password else None

        root = self._contents(content_id, hashed, ctx, url, password_given=bool(password))
        if root.get("type") != "folder":
            return Listing(self.name, url, None, [self._file(root, ())])

        files: list[RemoteFile] = []
        self._walk(root, (), hashed, ctx, url, files, password_given=bool(password))
        root_name = str(root.get("name") or "")
        folder = f"{root_name} ({content_id})" if root_name and root_name != content_id else content_id
        return Listing(self.name, url, folder, files)

    # ---------------------------------------------------------------- helpers

    def _website_token(self, account_token: str) -> str:
        slot = int(time.time()) // 14400
        raw = f"{self.USER_AGENT}::en-US::{account_token}::{slot}::{self.WEBSITE_SALT}"
        return hashlib.sha256(raw.encode()).hexdigest()

    def _apply_token(self, token: str) -> None:
        self.session.headers["Authorization"] = f"Bearer {token}"
        # Download servers (store*.gofile.io) check the accountToken cookie.
        if self.COOKIE_DOMAIN:
            self.session.cookies.set("accountToken", token, domain=self.COOKIE_DOMAIN)
        else:
            self.session.cookies.set("accountToken", token)

    def _account_token(self, ctx: SiteContext, link: str) -> str:
        with self._lock:
            if self._token:
                return self._token

            def create() -> dict:
                response = self.session.post(
                    f"{self.API}/accounts",
                    headers={"X-Website-Token": self._website_token(""), "X-BL": "en-US"},
                    timeout=ctx.timeout,
                )
                check(response, "creating a gofile guest account")
                return json_or_retry(response, "creating a gofile guest account")

            data = ctx.retry(create, what="creating a gofile guest account", link=link)
            token = data.get("data", {}).get("token") if isinstance(data.get("data"), dict) else None
            if data.get("status") != "ok" or not token:
                raise D4AError(
                    f"gofile guest account creation failed (status: {data.get('status', 'no reply')}); "
                    "you can pass your own account token instead",
                )
            self._token = token
            self._apply_token(token)
            return token

    def _contents(self, content_id: str, hashed: str | None, ctx: SiteContext, link: str,
                  *, password_given: bool) -> dict:
        params = {"cache": "true", "sortField": "createTime", "sortDirection": "1"}
        if hashed:
            params["password"] = hashed

        def fetch() -> dict:
            response = self.session.get(
                f"{self.API}/contents/{content_id}",
                params=params,
                headers={"X-Website-Token": self._website_token(self._token or ""), "X-BL": "en-US"},
                timeout=ctx.timeout,
            )
            if response.status_code >= 500 or response.status_code == 429:  # noqa: PLR2004
                check(response, "listing gofile content")
            data = json_or_retry(response, "listing gofile content")
            if data.get("status") == "error-rateLimit":
                raise RetryableError("gofile rate limit reached")
            return data

        data = ctx.retry(fetch, what="listing gofile content", link=link)
        status = data.get("status")
        if status != "ok":
            if status == "error-notFound":
                raise D4AError("gofile: this content does not exist (or was deleted)")
            if status == "error-passwordRequired":
                raise PasswordRequiredError("gofile: this link needs a password")
            raise D4AError(f"gofile: listing failed (status: {status or 'no reply'})")

        content = data.get("data")
        if not isinstance(content, dict):
            raise D4AError("gofile: unexpected reply while listing")
        password_status = content.get("passwordStatus")
        if "password" in content and password_status and password_status != "passwordOk":
            if password_given:
                raise PasswordRequiredError("gofile: wrong password")
            raise PasswordRequiredError("gofile: this link needs a password")
        return content

    def _file(self, data: dict, subdir: tuple[str, ...]) -> RemoteFile:
        link = str(data.get("link") or "")
        if not link:
            raise D4AError(f"gofile: no download link for {data.get('name')!r}")
        size = data.get("size")
        return RemoteFile(
            site=self.name,
            key=str(data.get("id") or link),
            name=str(data.get("name") or "file"),
            size=int(size) if isinstance(size, (int, float)) else None,
            subdir=subdir,
            session=self.session,
            resolve=lambda: FileInfo(url=link),
        )

    def _walk(self, folder: dict, subdir: tuple[str, ...], hashed: str | None,
              ctx: SiteContext, link: str, out: list[RemoteFile], *, password_given: bool) -> None:
        children = folder.get("children") or {}
        folder_names = NameRegistry()  # two sub-folders with the same name stay apart
        for child in children.values():
            if ctx.cancel.is_set():
                return
            if child.get("type") == "folder":
                child_name = folder_names.claim(safe_name(str(child.get("name") or "folder")),
                                                str(child.get("id")))
                sub = self._contents(str(child["id"]), hashed, ctx, link, password_given=password_given)
                self._walk(sub, (*subdir, child_name), hashed, ctx, link, out,
                           password_given=password_given)
            else:
                out.append(self._file(child, subdir))
