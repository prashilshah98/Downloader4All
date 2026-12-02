"""MEGA (mega.nz): public file and folder links, decrypted while downloading.

Link shapes:
  https://mega.nz/file/<id>#<key>                 one file
  https://mega.nz/folder/<id>#<key>               a folder (with sub-folders)
  https://mega.nz/folder/<id>#<key>/folder/<sub>  only that sub-folder
  https://mega.nz/folder/<id>#<key>/file/<sub>    only that file
  https://mega.nz/#!<id>!<key>, https://mega.nz/#F!<id>!<key>[!<sub>]   (old style)

Everything on MEGA is encrypted with the key after '#', which never leaves this
computer. File names come from encrypted attributes; file data is AES-128-CTR, so it can
be decrypted from any offset (resume and several connections keep working). After a
download the file's MAC is checked against the key, so a damaged file is not kept.

Free MEGA users have a transfer quota (a few GB per some hours, per IP address); when it
runs out the servers answer HTTP 509. Partial files are kept, so run again later.
"""

from __future__ import annotations

import base64
import json
import random
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from Crypto.Cipher import AES

from ..errors import D4AError, RetryableError, UnsupportedLinkError
from ..http import check, new_session
from ..models import FileInfo, Listing, RemoteFile
from ..naming import NameRegistry, safe_name
from .base import Site, SiteContext

# MEGA API error codes worth naming.
_RETRY_CODES = {-3: "server busy", -4: "rate limited", -6: "too many requests",
                -18: "temporarily unavailable"}
_ERRORS = {
    -2: "the link is not valid",
    -9: "this file or folder does not exist (or was removed)",
    -11: "access denied",
    -14: "the key in the link is wrong",
    -16: "this file or folder was taken down / blocked",
    -17: "transfer quota exceeded; wait a few hours, then run again",
}


class MegaSite(Site):
    name = "mega"
    HOSTS = frozenset({"mega.nz", "www.mega.nz", "mega.co.nz", "www.mega.co.nz"})
    API = "https://g.api.mega.co.nz/cs"

    def __init__(self) -> None:
        self.session = new_session({"User-Agent": "Mozilla/5.0", "Accept": "*/*"})
        self._seq = random.randint(0, 0xFFFFFFFF)  # noqa: S311 -- request counter, not security
        self._seq_lock = threading.Lock()

    # ------------------------------------------------------------------ links

    def can_handle(self, url: str) -> bool:
        parsed = urlparse(_with_scheme(url))
        if parsed.netloc.lower() not in self.HOSTS:
            return False
        return parse_link(parsed.path, parsed.fragment) is not None

    def list(self, url: str, password: str | None, ctx: SiteContext) -> Listing:  # noqa: ARG002
        parsed = urlparse(_with_scheme(url))
        info = parse_link(parsed.path, parsed.fragment) if parsed.netloc.lower() in self.HOSTS else None
        if info is None:
            raise UnsupportedLinkError(f"not a MEGA link: {url}")
        kind, node_id, key_text, sub_kind, sub_id = info
        if not key_text:
            raise D4AError("mega: the link has no key (the part after '#'); copy the full link")
        try:
            key = b64decode(key_text)
        except ValueError:
            raise D4AError("mega: the key in the link is not valid") from None
        if kind == "file":
            return self._list_file(url, node_id, key, ctx)
        return self._list_folder(url, node_id, key, sub_kind, sub_id, ctx)

    # ------------------------------------------------------------------ files

    def _list_file(self, url: str, file_id: str, key: bytes, ctx: SiteContext) -> Listing:
        if len(key) != 32:  # noqa: PLR2004
            raise D4AError("mega: the key in the link is not valid")
        data = self._api([{"a": "g", "p": file_id}], ctx, url)
        attrs = decrypt_attrs(str(data.get("at") or ""), file_aes_key(key))
        if attrs is None:
            raise D4AError("mega: the key in the link is wrong (could not read the file name)")
        remote = self._remote(
            key=f"{file_id}", name=str(attrs.get("n") or file_id), size=data.get("s"), full_key=key,
            subdir=(), mtime=None, request={"a": "g", "g": 1, "ssl": 2, "p": file_id},
            folder_id=None, ctx=ctx, link=url,
        )
        return Listing(self.name, url, None, [remote])

    # ---------------------------------------------------------------- folders

    def _list_folder(self, url: str, folder_id: str, folder_key: bytes, sub_kind: str | None,
                     sub_id: str | None, ctx: SiteContext) -> Listing:
        if len(folder_key) != 16:  # noqa: PLR2004
            raise D4AError("mega: the key in the link is not valid")
        data = self._api([{"a": "f", "c": 1, "r": 1, "ca": 1}], ctx, url, folder_id=folder_id)
        nodes: dict[str, dict] = {}
        unreadable: list[tuple[str, str]] = []  # (handle, parent) of items we can't decrypt
        for raw in data.get("f") or []:
            node = self._read_node(raw, folder_key)
            if node is None:
                unreadable.append((str(raw.get("h")), str(raw.get("p") or "")))
                continue
            nodes[node["h"]] = node
        if not nodes:
            raise D4AError("mega: the folder is empty or the key in the link is wrong")

        children: dict[str, list[dict]] = {}
        for node in nodes.values():
            children.setdefault(node["p"], []).append(node)

        if sub_id:
            start = nodes.get(sub_id)
            if start is None:
                raise D4AError("mega: the sub-folder/file in the link was not found in the folder")
        else:
            roots = [n for n in nodes.values() if n["t"] == 1 and n["p"] not in nodes]
            if not roots:
                raise D4AError("mega: unexpected folder listing (no top folder)")
            start = roots[0]

        if start["t"] == 0:  # a single file inside the shared folder
            return Listing(self.name, url, None, [self._node_remote(start, (), folder_id, ctx, url)])

        files: list[RemoteFile] = []
        visited: set[str] = set()
        self._walk(start["h"], (), children, folder_id, ctx, url, files, visited)
        warnings = [f"could not decrypt an item ({handle}); skipped"
                    for handle, parent in unreadable if parent in visited]
        title = str(start["attrs"].get("n") or "").strip()
        folder = f"{title} ({folder_id})" if title else folder_id
        if not files and not warnings:
            raise D4AError("mega: the folder has no files")
        return Listing(self.name, url, folder, files, warnings)

    def _read_node(self, raw: dict, folder_key: bytes) -> dict | None:
        handle, kind = raw.get("h"), raw.get("t")
        if not isinstance(handle, str) or kind not in (0, 1):
            return None  # other node types (trash, inbox...) don't appear in public folders
        node_key = None
        ecb = AES.new(folder_key, AES.MODE_ECB)
        for part in str(raw.get("k") or "").split("/"):
            _, _, enc = part.partition(":")
            try:
                enc_key = b64decode(enc)
            except ValueError:
                continue
            if len(enc_key) == (32 if kind == 0 else 16):
                node_key = ecb.decrypt(enc_key)
                break
        if node_key is None:
            return None
        attrs = decrypt_attrs(str(raw.get("a") or ""),
                              file_aes_key(node_key) if kind == 0 else node_key)
        if attrs is None:
            return None
        return {"h": handle, "p": str(raw.get("p") or ""), "t": kind, "key": node_key,
                "attrs": attrs, "s": raw.get("s"), "ts": raw.get("ts")}

    def _walk(self, parent: str, subdir: tuple[str, ...], children: dict[str, list[dict]],
              folder_id: str, ctx: SiteContext, link: str, out: list[RemoteFile],
              visited: set[str]) -> None:
        visited.add(parent)
        folder_names = NameRegistry()
        for node in children.get(parent, []):
            if ctx.cancel.is_set():
                return
            if node["t"] == 1:
                name = folder_names.claim(safe_name(str(node["attrs"].get("n") or "folder")), node["h"])
                self._walk(node["h"], (*subdir, name), children, folder_id, ctx, link, out, visited)
            else:
                out.append(self._node_remote(node, subdir, folder_id, ctx, link))

    def _node_remote(self, node: dict, subdir: tuple[str, ...], folder_id: str,
                     ctx: SiteContext, link: str) -> RemoteFile:
        ts = node.get("ts")
        mtime = datetime.fromtimestamp(ts, tz=timezone.utc) if isinstance(ts, int) and ts > 0 else None
        return self._remote(
            key=f"{folder_id}:{node['h']}", name=str(node["attrs"].get("n") or node["h"]),
            size=node.get("s"), full_key=node["key"], subdir=subdir, mtime=mtime,
            request={"a": "g", "g": 1, "ssl": 2, "n": node["h"]}, folder_id=folder_id,
            ctx=ctx, link=link,
        )

    # ---------------------------------------------------------------- helpers

    def _remote(self, *, key: str, name: str, size: object, full_key: bytes,
                subdir: tuple[str, ...], mtime: datetime | None, request: dict,
                folder_id: str | None, ctx: SiteContext, link: str) -> RemoteFile:
        aes_key = file_aes_key(full_key)
        nonce = full_key[16:24]
        meta_mac = full_key[24:32]
        known_size = int(size) if isinstance(size, (int, float)) and size >= 0 else None

        def resolve() -> FileInfo:
            data = self._api_once([request], ctx, folder_id=folder_id)
            url = data.get("g")
            if not isinstance(url, str) or not url:
                raise RetryableError("mega: no download link in the reply")
            return FileInfo(url=url, size=data.get("s") if isinstance(data.get("s"), int) else None,
                            decrypt=lambda offset: ctr_decryptor(aes_key, nonce, offset))

        def verify(path: Path) -> None:
            if path.stat().st_size == 0:
                return
            if file_meta_mac(path, aes_key, nonce) != meta_mac:
                raise RetryableError("mega: the downloaded file failed MEGA's integrity check")

        return RemoteFile(site=self.name, key=key, name=name, size=known_size, subdir=subdir,
                          session=self.session, mtime=mtime, resolve=resolve, verify=verify)

    def _next_id(self) -> int:
        with self._seq_lock:
            self._seq = (self._seq + 1) & 0xFFFFFFFF
            return self._seq

    def _api_once(self, commands: list, ctx: SiteContext, *, folder_id: str | None = None) -> dict:
        """One MEGA API request; RetryableError/HttpError for temporary problems."""
        params: dict[str, str | int] = {"id": self._next_id()}
        if folder_id:
            params["n"] = folder_id
        response = self.session.post(self.API, params=params, data=json.dumps(commands),
                                     headers={"Content-Type": "application/json"},
                                     timeout=ctx.timeout)
        check(response, "talking to the MEGA API")
        try:
            data = response.json()
        except ValueError:
            raise RetryableError("unexpected (non-JSON) reply from the MEGA API") from None
        if isinstance(data, list) and data:
            data = data[0]
        if isinstance(data, int):
            if data in _RETRY_CODES:
                raise RetryableError(f"mega: {_RETRY_CODES[data]}")
            raise D4AError(f"mega: {_ERRORS.get(data, f'MEGA API error {data}')}")
        if not isinstance(data, dict):
            raise RetryableError("unexpected reply from the MEGA API")
        return data

    def _api(self, commands: list, ctx: SiteContext, link: str, *, folder_id: str | None = None) -> dict:
        return ctx.retry(lambda: self._api_once(commands, ctx, folder_id=folder_id),
                         what="talking to the MEGA API", link=link)


# ---------------------------------------------------------------------- links

_ID = r"[0-9A-Za-z_-]+"
_NEW_FILE = re.compile(rf"^/(?:file|embed)/({_ID})/?$")
_NEW_FOLDER = re.compile(rf"^/folder/({_ID})/?$")
_NEW_SUB = re.compile(rf"^([0-9A-Za-z_,-]*)(?:/(file|folder)/({_ID}))?/?$")
_OLD_FILE = re.compile(rf"^!({_ID})!([0-9A-Za-z_,-]*)$")
_OLD_FOLDER = re.compile(rf"^F!({_ID})!([0-9A-Za-z_,-]*?)(?:!({_ID}))?$")


def parse_link(path: str, fragment: str) -> tuple[str, str, str, str | None, str | None] | None:
    """(kind, id, key, sub kind, sub id) for a MEGA link, or None if it isn't one."""
    match = _NEW_FILE.match(path)
    if match:
        return "file", match.group(1), fragment.split("/")[0], None, None
    match = _NEW_FOLDER.match(path)
    if match:
        sub = _NEW_SUB.match(fragment)
        if sub is None:
            return "folder", match.group(1), fragment, None, None
        return "folder", match.group(1), sub.group(1), sub.group(2), sub.group(3)
    if path in ("", "/"):
        match = _OLD_FILE.match(fragment)
        if match:
            return "file", match.group(1), match.group(2), None, None
        match = _OLD_FOLDER.match(fragment)
        if match:
            sub_id = match.group(3)
            return "folder", match.group(1), match.group(2), ("node" if sub_id else None), sub_id
    return None


# --------------------------------------------------------------------- crypto

def b64decode(text: str) -> bytes:
    """MEGA's base64: URL-safe alphabet, no padding."""
    text = text.strip().replace("-", "+").replace("_", "/").replace(",", "")
    try:
        return base64.b64decode(text + "=" * (-len(text) % 4), validate=True)
    except ValueError as exc:  # binascii.Error is a ValueError
        raise ValueError("bad base64") from exc


def b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _xor(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b))


def file_aes_key(full_key: bytes) -> bytes:
    """A file's 32-byte key folds into its 16-byte AES key."""
    return _xor(full_key[:16], full_key[16:32])


def decrypt_attrs(encoded: str, aes_key: bytes) -> dict | None:
    try:
        raw = b64decode(encoded)
    except ValueError:
        return None
    if not raw or len(raw) % 16:
        return None
    plain = AES.new(aes_key, AES.MODE_CBC, iv=bytes(16)).decrypt(raw)
    if not plain.startswith(b"MEGA{"):
        return None
    try:
        data = json.loads(plain[4:].rstrip(b"\0").decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def ctr_decryptor(aes_key: bytes, nonce: bytes, offset: int) -> Callable[[bytes], bytes]:
    """Decrypts file bytes starting at the given offset (AES-CTR, 64-bit block counter)."""
    block, skip = divmod(offset, 16)
    cipher = AES.new(aes_key, AES.MODE_CTR, nonce=nonce, initial_value=block)
    if skip:
        cipher.decrypt(bytes(skip))
    return cipher.decrypt


def mac_chunks(size: int):
    """MEGA's MAC chunks: 128 KB, 256 KB ... 1 MB, then 1 MB each."""
    pos, step = 0, 0x20000
    while pos + step < size:
        yield step
        pos += step
        if step < 0x100000:  # noqa: PLR2004
            step += 0x20000
    yield size - pos


def file_meta_mac(path: Path, aes_key: bytes, nonce: bytes) -> bytes:
    """The 8-byte MAC MEGA stores in the file key, computed from the decrypted file."""
    ecb = AES.new(aes_key, AES.MODE_ECB)
    mac_iv = nonce + nonce
    file_mac = bytes(16)
    with path.open("rb") as handle:
        for length in mac_chunks(path.stat().st_size):
            data = handle.read(length)
            if len(data) % 16:
                data += bytes(16 - len(data) % 16)
            chunk_mac = AES.new(aes_key, AES.MODE_CBC, iv=mac_iv).encrypt(data)[-16:]
            file_mac = ecb.encrypt(_xor(file_mac, chunk_mac))
    return _xor(file_mac[0:4], file_mac[4:8]) + _xor(file_mac[8:12], file_mac[12:16])


def _with_scheme(url: str) -> str:
    url = url.strip()
    return url if "://" in url else f"https://{url}"
