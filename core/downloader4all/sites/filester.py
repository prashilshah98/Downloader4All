"""filester.me: public folders (/f/<id>, paginated) and single files (/d/<id>).

Ported from sintaxx/filester-downloader (with its fixes). The folder page HTML is read
for each file's name, size and id; the public download API then returns a short-lived
ticket for the actual download.
"""

from __future__ import annotations

import html as html_lib
import re
from urllib.parse import quote, unquote, urljoin, urlparse

from ..errors import D4AError, RetryableError, UnsupportedLinkError
from ..http import check, json_or_retry, new_session
from ..models import FileInfo, Listing, RemoteFile
from .base import Site, SiteContext


class FilesterSite(Site):
    name = "filester"
    HOSTS = frozenset({"filester.me", "www.filester.me"})
    API_URL = "https://filester.me/v2/api/public/download"
    FOLDER_RE = re.compile(r"^/f/([A-Za-z0-9]+)")
    FILE_LINK_RE = re.compile(r"^/d/([^/?#]+)")
    ENTRY_RE = re.compile(r'data-name="(?P<name>[^"]*)"')
    SIZE_RE = re.compile(r'data-size="(?P<size>\d+)"')
    SLUG_RE = re.compile(r"window\.location\.href='/d/(?P<slug1>[^']+)'|downloadFile\('(?P<slug2>[^']+)'\)")
    NEXT_RE = re.compile(r'<a href="\?page=(?P<page>\d+)" class="page-link">\s*→\s*</a>')

    def __init__(self) -> None:
        self.session = new_session({"User-Agent": "Mozilla/5.0"})

    def can_handle(self, url: str) -> bool:
        parsed = urlparse(url)
        if parsed.netloc.lower() not in self.HOSTS:
            return False
        return bool(self.FOLDER_RE.match(parsed.path) or self.FILE_LINK_RE.match(parsed.path))

    def list(self, url: str, password: str | None, ctx: SiteContext) -> Listing:  # noqa: ARG002
        if not self.can_handle(url):
            raise UnsupportedLinkError(f"not a filester link: {url}")
        path = urlparse(url).path
        single = self.FILE_LINK_RE.match(path)
        if single:
            return self._single(url, unquote(single.group(1)), ctx)

        folder_id = self.FOLDER_RE.match(path).group(1)  # type: ignore[union-attr]
        files, unlinked = self._list_folder(url, ctx)
        warnings = [f"no download link found for {name!r}; skipped" for name in unlinked]
        if not files and not unlinked:
            raise D4AError("filester: the folder has no downloadable files")
        return Listing(self.name, url, folder_id, files, warnings)

    # ----------------------------------------------------------------- folders

    def _list_folder(self, folder_url: str, ctx: SiteContext) -> tuple[list[RemoteFile], list[str]]:
        parsed = urlparse(folder_url)
        base = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        files: list[RemoteFile] = []
        unlinked: list[str] = []
        seen: set[tuple[str, str, int]] = set()
        visited: set[str] = set()
        page_url = folder_url

        while page_url not in visited and not ctx.cancel.is_set():
            visited.add(page_url)
            current = page_url

            def fetch(page: str = current) -> str:
                response = self.session.get(page, headers={"Referer": folder_url}, timeout=ctx.timeout)
                return check(response, "reading the filester folder page").text

            html = ctx.retry(fetch, what="reading the filester folder page", link=folder_url)
            entries, page_unlinked = self.parse_files(html)
            unlinked.extend(page_unlinked)
            for slug, name, size in entries:
                if (slug, name, size) in seen:
                    continue
                seen.add((slug, name, size))
                files.append(self._remote(slug, name, size, folder_url))

            next_match = self.NEXT_RE.search(html)
            if next_match is None:
                break
            page_url = urljoin(base, f"?page={next_match.group('page')}")
        return files, unlinked

    @classmethod
    def parse_files(cls, html: str) -> tuple[list[tuple[str, str, int]], list[str]]:
        """Return ([(slug, name, size)], [names without a download link]).

        The page is split into one chunk per file entry, and the download id is only
        searched inside that chunk, so an entry can never take the next entry's link.
        """
        entries = []
        for match in cls.ENTRY_RE.finditer(html):
            tag_start = html.rfind("<", 0, match.start())
            entries.append((tag_start if tag_start >= 0 else match.start(), match))

        files: list[tuple[str, str, int]] = []
        unlinked: list[str] = []
        for i, (start, name_match) in enumerate(entries):
            end = entries[i + 1][0] if i + 1 < len(entries) else len(html)
            tag_end = html.find(">", name_match.end())
            tag = html[start: tag_end if tag_end != -1 else end]
            size_match = cls.SIZE_RE.search(tag)
            if size_match is None:
                continue  # data-name used for something that is not a file
            name = html_lib.unescape(name_match.group("name"))
            slug_match = cls.SLUG_RE.search(html[start:end])
            if slug_match is None:
                unlinked.append(name)
                continue
            slug = html_lib.unescape(slug_match.group("slug1") or slug_match.group("slug2"))
            files.append((slug, name, int(size_match.group("size"))))
        return files, unlinked

    # ------------------------------------------------------------ single file

    def _single(self, url: str, slug: str, ctx: SiteContext) -> Listing:
        # The /d/ page layout is unknown, so ask the download API and read the name and
        # size from the download response headers.
        def probe() -> tuple[str, int]:
            ticket = self._ticket_url(slug, url, ctx)
            with self.session.get(ticket, headers={"Referer": url, "Accept-Encoding": "identity"},
                                  stream=True, timeout=ctx.timeout) as response:
                check(response, "looking up the filester file")
                length = response.headers.get("Content-Length", "")
                name = filename_from_disposition(response.headers.get("Content-Disposition", ""))
            if not length.isdigit():
                raise D4AError("filester: the server did not report the file size")
            if not name:
                name = unquote(urlparse(ticket).path.rsplit("/", 1)[-1]) or f"{slug}.bin"
            return name, int(length)

        name, size = ctx.retry(probe, what="looking up the filester file", link=url)
        return Listing(self.name, url, None, [self._remote(slug, name, size, url)])

    # -------------------------------------------------------------- downloads

    def _remote(self, slug: str, name: str, size: int, source_url: str) -> RemoteFile:
        def resolve() -> FileInfo:
            # Tickets are short-lived: a new one for every attempt.
            return FileInfo(url=self._ticket_url(slug, source_url, None),
                            headers={"Referer": source_url})

        return RemoteFile(site=self.name, key=slug, name=name, size=size,
                          session=self.session, resolve=resolve)

    def _ticket_url(self, slug: str, source_url: str, ctx: SiteContext | None) -> str:
        timeout = ctx.timeout if ctx else (15.0, 60.0)
        response = self.session.post(
            self.API_URL,
            json={"file_slug": slug},
            headers={"Referer": source_url, "Accept": "application/json"},
            timeout=timeout,
        )
        check(response, "requesting a filester download link")
        payload = json_or_retry(response, "requesting a filester download link")
        server = str(payload.get("server") or "").rstrip("/")
        file_path = str(payload.get("file") or "").lstrip("/")
        token = str(payload.get("token") or "")
        if not server or not file_path or not token:
            missing = [k for k, v in (("server", server), ("file", file_path), ("token", token)) if not v]
            reason = payload.get("message") or payload.get("error") or ""
            # Never show the payload itself: it can contain the token.
            raise RetryableError(
                f"filester returned an incomplete download ticket (missing: {', '.join(missing)})"
                + (f"; server said: {reason}" if reason else ""),
            )
        return f"{server}/v2/{quote(file_path)}?token={quote(token)}&download=true"


def filename_from_disposition(value: str) -> str:
    match = re.search(r"filename\*\s*=\s*(?:[\w-]+)?'[^']*'([^;]+)", value, re.IGNORECASE)
    if match:
        return unquote(match.group(1).strip().strip('"'))
    match = (re.search(r'filename\s*=\s*"([^"]*)"', value, re.IGNORECASE)
             or re.search(r"filename\s*=\s*([^;]+)", value, re.IGNORECASE))
    return match.group(1).strip() if match else ""
