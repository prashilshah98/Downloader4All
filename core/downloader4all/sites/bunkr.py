"""Bunkr (bunkr.si, bunkr.fi, bunkr.cr, bunkrr.su, ...): albums (/a/) and files (/f/, /v/, /i/).

Ported from Lysagxra/BunkrDownloader (with its fixes). Album pages are read with
BeautifulSoup; each item page then gives the file name, and a CDN path that Bunkr's
signing service turns into a short-lived download link. Because the link expires, it is
signed again before every download attempt.
"""

from __future__ import annotations

import contextlib
import html as html_lib
import re
from datetime import datetime, timezone
from pathlib import PurePosixPath
from urllib.parse import parse_qs, unquote, urlencode, urlparse, urlunparse

from bs4 import BeautifulSoup

from ..errors import D4AError, UnsupportedLinkError
from ..http import check, json_or_retry, new_session
from ..models import FileInfo, Listing, RemoteFile
from .base import Site, SiteContext

FIREFOX_UA = "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:136.0) Gecko/20100101 Firefox/136.0"
_HOST_RE = re.compile(r"^(?:www\.)?bunkr+\.[a-z]{2,}$")
_ALBUM, _MEDIA = "album", "media"
_URL_TYPES = {"a": _ALBUM, "f": _MEDIA, "i": _MEDIA, "v": _MEDIA}
_JS_VARS_RE = re.compile(r"var\s+(\w+)\s*=\s*(\".*?\"|'.*?'|[^;]+);", re.DOTALL)
_UNICODE_ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})")
_DATE_FORMATS = ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d/%m/%Y",
                 "%B %d, %Y", "%b %d, %Y", "%H:%M:%S %d/%m/%Y")


class BunkrSite(Site):
    name = "bunkr"
    FALLBACK_DOMAIN = "bunkr.cr"
    SIGN_API = "https://glb-apisign.cdn.cr/sign"
    DOWNLOAD_API = "https://dl.bunkr.cr/api/_001_v2"
    DOWNLOAD_REFERER = "https://dl.bunkrr.cr/"

    def __init__(self) -> None:
        self.session = new_session({"User-Agent": FIREFOX_UA})

    # ------------------------------------------------------------------ links

    def is_bunkr_host(self, host: str) -> bool:
        return bool(_HOST_RE.match(host.lower()))

    def can_handle(self, url: str) -> bool:
        parsed = urlparse(_with_scheme(url))
        return self.is_bunkr_host(parsed.netloc) and _url_type(parsed.path) is not None

    def list(self, url: str, password: str | None, ctx: SiteContext) -> Listing:  # noqa: ARG002
        url = _normalize(url)
        kind = _url_type(urlparse(url).path)
        if not self.is_bunkr_host(urlparse(url).netloc) or kind is None:
            raise UnsupportedLinkError(f"not a Bunkr album or file link: {url}")

        soup, url = self.fetch_page(url, ctx)
        if kind == _MEDIA:
            return Listing(self.name, url, None, [self._remote(url, soup)])

        album_id = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
        title = album_title(soup)
        host = f"{urlparse(url).scheme}://{urlparse(url).netloc}"
        item_pages = album_item_pages(soup, host)
        dates = dict(zip(item_pages, album_item_dates(soup)))

        for page_number in range(2, album_page_count(soup) + 1):
            if ctx.cancel.is_set():
                break
            page_soup, _ = self.fetch_page(f"{url}?page={page_number}", ctx)
            page_items = album_item_pages(page_soup, host)
            item_pages.extend(page_items)
            dates.update(zip(page_items, album_item_dates(page_soup)))

        if not item_pages:
            raise D4AError("bunkr: no files found in this album (or the page layout changed)")
        # Keep the order but drop repeats (an item can show up on two pages).
        item_pages = list(dict.fromkeys(item_pages))
        files = [self._remote(page, None, dates.get(page)) for page in item_pages]
        folder = f"{title} ({album_id})" if title else album_id
        return Listing(self.name, url, folder, files)

    # ---------------------------------------------------------------- fetching

    def fetch_page(self, url: str, ctx: SiteContext) -> tuple[BeautifulSoup, str]:
        """Fetch and parse a page. A first 403 switches to the fallback domain."""
        state = {"url": url, "fallback_used": False}

        def fetch() -> BeautifulSoup:
            response = self.session.get(state["url"], timeout=ctx.timeout)
            if response.status_code == 403 and not state["fallback_used"]:  # noqa: PLR2004
                state["fallback_used"] = True
                state["url"] = _replace_host(state["url"], self.FALLBACK_DOMAIN)
                response = self.session.get(state["url"], timeout=ctx.timeout)
            check(response, "loading the Bunkr page")
            # Raw bytes let BeautifulSoup detect the encoding.
            return BeautifulSoup(response.content, "html.parser")

        soup = ctx.retry(fetch, what="loading the Bunkr page", link=url)
        return soup, state["url"]

    def _remote(self, item_url: str, soup: BeautifulSoup | None,
                album_date: datetime | None = None) -> RemoteFile:
        first_soup = {"soup": soup}

        def resolve() -> FileInfo:
            # Reuse the page we already have once; afterwards re-fetch it so the
            # download link is signed again (signed links expire).
            page_soup = first_soup.pop("soup", None)
            if page_soup is None:
                page_soup = self._fetch_item(item_url)
            link = self._signed_link(item_url, page_soup)
            name = item_filename(page_soup)
            if not name:
                name = unquote(PurePosixPath(urlparse(link).path).name) or "file"
            return FileInfo(
                url=link,
                headers={"Referer": self.DOWNLOAD_REFERER, "Connection": "keep-alive"},
                name=name,
                mtime=album_date or item_date(page_soup),
            )

        return RemoteFile(site=self.name, key=item_url, name=None, size=None,
                          session=self.session, resolve=resolve, mtime=album_date)

    def _fetch_item(self, item_url: str) -> BeautifulSoup:
        """Single attempt (the engine retries resolve() as a whole)."""
        response = self.session.get(item_url, timeout=(15, 60))
        if response.status_code == 403:  # noqa: PLR2004
            response = self.session.get(_replace_host(item_url, self.FALLBACK_DOMAIN), timeout=(15, 60))
        check(response, "loading the Bunkr item page")
        return BeautifulSoup(response.content, "html.parser")

    def _signed_link(self, item_url: str, soup: BeautifulSoup) -> str:
        page_vars = page_variables(soup)
        cdn_url = page_vars.get("jsCDN")

        unsigned_url = None
        if not page_vars:
            # Assets without the usual page variables (archives, some videos): ask the
            # download API for the file location instead.
            file_id = extract_file_id(soup)
            if file_id:
                response = self.session.post(self.DOWNLOAD_API, json={"id": file_id},
                                             headers={"Accept-Encoding": "gzip, deflate"},
                                             timeout=(15, 30))
                check(response, "asking Bunkr for the file location")
                data = json_or_retry(response, "asking Bunkr for the file location")
                base, path = data.get("mediafiles"), data.get("path")
                if base and path:
                    unsigned_url = urlunparse(urlparse(str(base))._replace(path=str(path)))

        if not cdn_url and not unsigned_url:
            raise D4AError("bunkr: could not find a download link on the item page "
                           "(the file may be gone, or the page layout changed)")

        media_slug = PurePosixPath(urlparse(unsigned_url or item_url).path).name
        media_path = urlparse(cdn_url).path if cdn_url else f"/storage/media/{media_slug}"
        response = self.session.get(self.SIGN_API, params={"path": media_path}, timeout=(15, 30))
        check(response, "signing the Bunkr download link")
        data = json_or_retry(response, "signing the Bunkr download link")
        token, expires = data.get("token"), data.get("ex")
        base_url = cdn_url or unsigned_url
        if token and expires:
            return f"{base_url}?token={token}&ex={expires}"
        return str(base_url)


# ------------------------------------------------------------- page parsing


def _with_scheme(url: str) -> str:
    url = url.strip()
    return url if "://" in url else f"https://{url}"


def _normalize(url: str) -> str:
    """https:// prefix and no ?page= parameter."""
    parsed = urlparse(_with_scheme(url))
    query = parse_qs(parsed.query)
    query.pop("page", None)
    return urlunparse(parsed._replace(query=urlencode(query, doseq=True)))


def _url_type(path: str) -> str | None:
    parts = [p for p in path.split("/") if p]
    if len(parts) >= 2:  # noqa: PLR2004
        return _URL_TYPES.get(parts[-2])
    return None


def _replace_host(url: str, host: str) -> str:
    return urlunparse(urlparse(url)._replace(netloc=host))


def _fix_mojibake(text: str) -> str:
    """Repair UTF-8 text that was decoded as Latin-1 (e.g. 'Ã©' -> 'é')."""
    with contextlib.suppress(UnicodeEncodeError, UnicodeDecodeError):
        return text.encode("latin1").decode("utf-8")
    return text


def album_title(soup: BeautifulSoup) -> str | None:
    container = soup.find("div", {"class": "text-subs font-semibold flex text-base sm:text-lg"})
    heading = container.find("h1") if container else None
    if not heading:
        return None
    title = _fix_mojibake(html_lib.unescape(heading.get_text(strip=True)))
    return title or None


def album_item_pages(soup: BeautifulSoup, host: str) -> list[str]:
    anchors = soup.find_all("a", {"class": "after:absolute after:z-10 after:inset-0", "href": True})
    pages = []
    for anchor in anchors:
        href = str(anchor.get("href"))
        pages.append(href if href.startswith("http") else f"{host}{href}")
    return pages


def album_page_count(soup: BeautifulSoup) -> int:
    nav = soup.find("nav", {"class": "pagination"})
    numbers = [int(n) for n in re.findall(r"\d+", nav.get_text())] if nav else []
    return max(numbers, default=1)


def album_item_dates(soup: BeautifulSoup) -> list[datetime | None]:
    return [parse_date(tag.get_text(strip=True)) for tag in soup.find_all(class_="theDate")]


def item_date(soup: BeautifulSoup) -> datetime | None:
    time_tag = soup.find("time")
    if time_tag and time_tag.get("datetime"):
        parsed = parse_date(str(time_tag["datetime"]))
        if parsed:
            return parsed
    for tag in soup.find_all(attrs={"title": True}):
        if re.search(r"\bago\b|\byesterday\b|\btoday\b", tag.get_text(strip=True), re.IGNORECASE):
            parsed = parse_date(str(tag["title"]))
            if parsed:
                return parsed
    return None


def parse_date(text: str) -> datetime | None:
    text = text.strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        pass
    else:
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    for date_format in _DATE_FORMATS:
        try:
            return datetime.strptime(text, date_format).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def item_filename(soup: BeautifulSoup) -> str | None:
    container = soup.find("h1", {"class": "text-subs font-semibold text-base sm:text-lg truncate"})
    if container is None:
        return None
    # Cloudflare hides text that looks like an e-mail address; decode it back.
    cf_tag = container.find(class_="__cf_email__")
    if cf_tag and cf_tag.get("data-cfemail"):
        with contextlib.suppress(ValueError, UnicodeDecodeError):
            raw = bytes.fromhex(str(cf_tag["data-cfemail"]))
            cf_tag.replace_with(bytes(b ^ raw[0] for b in raw[1:]).decode("utf-8"))
    name = _fix_mojibake(container.get_text().strip())
    return name or None


def page_variables(soup: BeautifulSoup) -> dict[str, str]:
    for script in soup.find_all("script"):
        if script.string and "var jsCDN" in script.string:
            return {key: _unescape_js(value).strip("'\"")
                    for key, value in _JS_VARS_RE.findall(script.string)}
    return {}


def _unescape_js(value: str) -> str:
    value = _UNICODE_ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 16)), value)
    return value.replace(r"\/", "/").replace("\\\\", "\\")


def extract_file_id(soup: BeautifulSoup) -> str | None:
    tag = soup.find("script", attrs={"data-file-id": True}) or soup.find(attrs={"data-file-id": True})
    if tag is None:
        return None
    return str(tag.get("data-file-id")).strip() or None
