"""A local HTTP server that imitates gofile, filester, Bunkr, Koofr and MEGA for offline tests.

Everything is served from one port. Requests are recorded in FakeSites.log so tests can
check which Range headers were sent, and per-file behaviour can be scripted
(drop the connection, fail once, ignore Range, deny an old token...).
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from Crypto.Cipher import AES
from Crypto.Util import Counter


def blob(seed: int, size: int) -> bytes:
    pattern = bytes((i * 31 + seed) % 251 for i in range(4096))
    return (pattern * (size // len(pattern) + 1))[:size]


GOFILE_TOKEN = "GOFILE-SECRET-TOKEN"
FILESTER_TOKEN = "FILESTER-SECRET-TOKEN"
BUNKR_TOKEN_PREFIX = "BUNKR-SECRET-"
PASSWORD = "pw123"


# ---- MEGA crypto, written independently of sites/mega.py (Counter.new style, like
# the mega.py library), so the tests catch mistakes in either.
def mega_b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def mega_file_key(seed: int, plain: bytes) -> tuple[bytes, bytes]:
    """(32-byte link key, ciphertext) for plain."""
    k = hashlib.sha256(b"k%d" % seed).digest()[:16]
    nonce = hashlib.sha256(b"n%d" % seed).digest()[:8]
    ctr = Counter.new(128, initial_value=int.from_bytes(nonce, "big") << 64)
    cipher = AES.new(k, AES.MODE_CTR, counter=ctr).encrypt(plain)
    # MAC: CBC-MAC per chunk (iv = nonce twice), folded through a zero-IV CBC.
    folder = AES.new(k, AES.MODE_CBC, bytes(16))
    mac = bytes(16)
    pos, step = 0, 0x20000
    bounds = []
    while pos + step < len(plain):
        bounds.append((pos, step))
        pos += step
        step = min(step + 0x20000, 0x100000)
    bounds.append((pos, len(plain) - pos))
    for start, length in bounds:
        chunk = plain[start:start + length]
        chunk += bytes(-len(chunk) % 16)
        mac = folder.encrypt(AES.new(k, AES.MODE_CBC, nonce + nonce).encrypt(chunk)[-16:])
    meta = bytes(a ^ b for a, b in zip(mac[0:4], mac[4:8])) + bytes(a ^ b for a, b in zip(mac[8:12], mac[12:16]))
    tail = nonce + meta
    return bytes(a ^ b for a, b in zip(k, tail)) + tail, cipher


def mega_attrs(name: str, aes_key: bytes) -> str:
    raw = b"MEGA" + json.dumps({"n": name}).encode()
    raw += bytes(-len(raw) % 16)
    return mega_b64(AES.new(aes_key, AES.MODE_CBC, bytes(16)).encrypt(raw))


def mega_fold(full_key: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(full_key[:16], full_key[16:32]))


MEGA_FOLDER_KEY = hashlib.sha256(b"folder").digest()[:16]


class FakeSites:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {
            # gofile
            "g-a1": blob(1, 120_000), "g-a2": blob(2, 50_000), "g-s1": blob(3, 70_000),
            "g-s2": blob(4, 30_000), "g-single": blob(5, 9_000), "g-pw": blob(6, 11_000),
            # filester
            "f-1": blob(7, 200_000), "f-2": blob(8, 40_000), "f-3": blob(9, 33_000),
            "f-single": blob(10, 77_000),
            # bunkr (CDN)
            "b-1.mp4": blob(11, 90_000), "b-2.jpg": blob(12, 60_000), "b-3.zip": blob(13, 45_000),
            "b-big.bin": blob(14, 10 * 1024 * 1024 + 123),
            # koofr
            "k-1": blob(15, 80_000), "k-2": blob(16, 25_000), "k-3": blob(17, 64_000),
            "k-single": blob(18, 13_000), "k-pw": blob(19, 21_000),
        }
        # MEGA: plaintext per id; the server serves the ciphertext ("<id>.enc").
        self.mega_plain = {
            "m-single": blob(20, 250_001), "m-video": blob(21, 300_017), "m-deep": blob(22, 20),
            "m-big": blob(23, 10 * 1024 * 1024 + 5), "m-bad": blob(24, 5_000),
        }
        self.mega_keys: dict[str, bytes] = {}
        for i, (mid, plain) in enumerate(self.mega_plain.items()):
            key, cipher = mega_file_key(i, plain)
            self.mega_keys[mid] = key
            if mid == "m-bad":  # damaged on the server: decrypts, but fails the MAC check
                cipher = cipher[:100] + bytes([cipher[100] ^ 1]) + cipher[101:]
            self.files[mid + ".enc"] = cipher
        self.mega_busy = 0                        # answer the next n API calls with -3 (busy)
        self.behaviour: dict[str, dict] = {}      # file id -> {"drops": n, "fail500": n, "no_range": bool, "slow": s}
        self.log: list[tuple[str, str, str | None]] = []   # (method, path, Range)
        self.sign_count = 0
        self.denied_tokens: set[str] = set()      # bunkr tokens that answer 403
        self.lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.server.daemon_threads = True
        # Connections are dropped on purpose; don't print tracebacks for them.
        self.server.handle_error = lambda request, client_address: None  # type: ignore[method-assign]
        self.port = self.server.server_port
        self.base = f"http://127.0.0.1:{self.port}"
        self.alt_base = f"http://localhost:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    # ------------------------------------------------------------------ pages

    def gofile_tree(self, content_id: str, password_hash: str | None) -> dict:
        b = self.base
        def file(fid, name):
            return {"id": fid, "type": "file", "name": name, "size": len(self.files[fid]),
                    "link": f"{b}/gofile/dl/{fid}"}
        if content_id == "G1":
            return {"type": "folder", "name": "My Folder", "children": {
                "1": file("g-a1", "a.txt"), "2": file("g-a2", "a.txt"),
                "3": {"id": "GS1", "type": "folder", "name": "sub"},
                "4": {"id": "GS2", "type": "folder", "name": "sub"},
            }}
        if content_id == "GS1":
            return {"type": "folder", "name": "sub", "children": {"1": file("g-s1", "inner.bin")}}
        if content_id == "GS2":
            return {"type": "folder", "name": "sub", "children": {"1": file("g-s2", "inner.bin")}}
        if content_id == "GFILE":
            return file("g-single", "CON.txt")
        if content_id == "GPW":
            ok = password_hash == hashlib.sha256(PASSWORD.encode()).hexdigest()
            data = {"type": "folder", "name": "GPW", "password": True,
                    "passwordStatus": "passwordOk" if ok else ("passwordWrong" if password_hash else "passwordRequired")}
            if ok:
                data["children"] = {"1": file("g-pw", "secret.bin")}
            return data
        return {}

    # Koofr: link id -> {path: entry}; a dir entry lists child names.
    KOOFR_MTIME = 1675252800000  # 2023-02-01 12:00 UTC, in milliseconds

    def koofr_tree(self) -> dict[str, dict[str, dict]]:
        def f(fid, name):
            return {"name": name, "type": "file", "size": len(self.files[fid]),
                    "modified": self.KOOFR_MTIME, "fid": fid}
        def d(name, children):
            return {"name": name, "type": "dir", "size": 0, "modified": self.KOOFR_MTIME,
                    "children": children}
        return {
            "K1": {"/": d("Holiday Share", ["a & b.txt", "Sub", "c?.bin"]),
                   "/a & b.txt": f("k-1", "a & b.txt"),
                   "/Sub": d("Sub", ["inner.bin"]),
                   "/Sub/inner.bin": f("k-2", "inner.bin"),
                   "/c?.bin": f("k-3", "c?.bin")},
            "KFILE": {"/": f("k-single", "report.pdf")},
            "KPW": {"/": d("Secret", ["secret.bin"]),
                    "/secret.bin": f("k-pw", "secret.bin")},
        }

    @staticmethod
    def koofr_public(entry: dict) -> dict:
        return {k: v for k, v in entry.items() if k not in ("fid", "children")}

    def mega_nodes(self) -> list[dict]:
        ecb = AES.new(MEGA_FOLDER_KEY, AES.MODE_ECB)
        def folder(h, parent, name):
            key = hashlib.sha256(h.encode()).digest()[:16]
            return {"h": h, "p": parent, "t": 1, "a": mega_attrs(name, key),
                    "k": f"OWNER:{mega_b64(ecb.encrypt(key))}", "ts": 1675252800}
        def file(h, parent, mid, name):
            key = self.mega_keys[mid]
            return {"h": h, "p": parent, "t": 0, "s": len(self.mega_plain[mid]),
                    "a": mega_attrs(name, mega_fold(key)),
                    "k": f"OWNER:{mega_b64(ecb.encrypt(key))}", "ts": 1675252800}
        return [folder("ROOT", "OWNERROOT", "Mega Folder"),
                file("HVID", "ROOT", "m-video", "video.mp4"),
                folder("SUB", "ROOT", "Sub"),
                file("HDEEP", "SUB", "m-deep", "deep.bin"),
                file("HBIG", "SUB", "m-big", "big.bin"),
                {"h": "JUNK", "p": "ROOT", "t": 0, "s": 5, "a": "AAAA", "k": "OWNER:AAAA"}]

    MEGA_HANDLES = {"HVID": "m-video", "HDEEP": "m-deep", "HBIG": "m-big"}

    def mega_api(self, command: dict, folder: str | None):
        b = self.base
        if folder is None and command.get("p") in ("MFILE", "MBAD"):
            mid = "m-single" if command["p"] == "MFILE" else "m-bad"
            name = "single file.bin" if mid == "m-single" else "bad.bin"
            out = {"s": len(self.mega_plain[mid]), "at": mega_attrs(name, mega_fold(self.mega_keys[mid]))}
            if command.get("g"):
                out["g"] = f"{b}/mega/dl/{mid}.enc"
            return out
        if folder == "MFOLD" and command.get("a") == "f":
            return {"f": self.mega_nodes()}
        if folder == "MFOLD" and command.get("a") == "g" and command.get("n") in self.MEGA_HANDLES:
            mid = self.MEGA_HANDLES[command["n"]]
            return {"s": len(self.mega_plain[mid]), "g": f"{b}/mega/dl/{mid}.enc"}
        return -9

    def filester_page(self, page: int) -> str:
        def entry(name, slug, size, link=True):
            button = f"<button onclick=\"downloadFile('{slug}')\">Get</button>" if link else "<span>gone</span>"
            return f'<div class="file" data-name="{name}" data-size="{size}"><b>{name}</b>{button}</div>\n'
        if page == 1:
            return ("<html>" + entry("Q &amp; A.mp4", "f-1", 200_000)
                    + entry("dup.txt", "f-2", 40_000)
                    + entry("missing.bin", "", 5, link=False)
                    + '<a href="?page=2" class="page-link"> → </a></html>')
        return "<html>" + entry("dup.txt", "f-3", 33_000) + "</html>"

    def bunkr_album(self, page: int) -> str:
        def item(slug, date):
            return (f'<a class="after:absolute after:z-10 after:inset-0" href="/f/{slug}"></a>'
                    f'<span class="theDate">{date}</span>')
        nav = '<nav class="pagination"><a>1</a><a>2</a></nav>'
        head = '<div class="text-subs font-semibold flex text-base sm:text-lg"><h1>Holiday &amp; Fun</h1></div>'
        if page == 1:
            return f"<html>{head}{item('i1', '10:00:00 01/02/2023')}{item('i2', '11:00:00 02/02/2023')}{nav}</html>"
        return f"<html>{head}{item('i3', '12:00:00 03/02/2023')}{nav}</html>"

    def bunkr_item(self, slug: str) -> str:
        names = {"i1": ("b-1.mp4", "clip.mp4"), "i2": ("b-2.jpg", "photo.jpg"),
                 "i3": ("b-3.zip", "pack.zip"), "big": ("b-big.bin", "big.bin")}
        cdn_file, name = names[slug]
        h1 = f'<h1 class="text-subs font-semibold text-base sm:text-lg truncate">{name}</h1>'
        if slug == "i3":  # no page variables: goes through the download API
            scripts = '<script src="/x.js"></script><script data-file-id="99"></script>'
        else:
            scripts = f"<script>var jsCDN = '{self.base}/cdn/{cdn_file}'; var other = 1;</script>"
        return f"<html>{h1}{scripts}</html>"

    # ---------------------------------------------------------------- handler

    def _handler(self):  # noqa: C901
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # silence
                pass

            def _json(self, data, code=200):
                body = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _html(self, text, code=200):
                body = text.encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _status(self, code):
                self.send_response(code)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _serve(self, fid, extra_headers=(), head=False):
                data = fake.files[fid]
                beh = fake.behaviour.setdefault(fid, {})
                with fake.lock:
                    if beh.get("fail500", 0) > 0 and not head:
                        beh["fail500"] -= 1
                        return self._status(500)
                rng = self.headers.get("Range")
                start, end = 0, len(data) - 1
                partial = False
                if rng and not beh.get("no_range"):
                    a, _, b = rng.split("=", 1)[1].partition("-")
                    start = int(a)
                    end = int(b) if b else len(data) - 1
                    if start >= len(data):
                        return self._status(416)
                    partial = True
                body = data[start:end + 1]
                self.send_response(206 if partial else 200)
                if partial:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                if not beh.get("no_range"):
                    self.send_header("Accept-Ranges", "bytes")
                for k, v in extra_headers:
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if head:
                    return None
                with fake.lock:
                    drop = beh.get("drops", 0) > 0
                    if drop:
                        beh["drops"] -= 1
                if drop:
                    self.wfile.write(body[: len(body) // 3])
                    self.wfile.flush()
                    self.close_connection = True
                    self.connection.shutdown(2)
                    return None
                if beh.get("slow"):
                    for i in range(0, len(body), 8192):
                        self.wfile.write(body[i:i + 8192])
                        time.sleep(beh["slow"])
                    return None
                self.wfile.write(body)
                return None

            def do_HEAD(self):  # noqa: N802
                self._route(head=True)

            def do_GET(self):  # noqa: N802
                self._route(head=False)

            def _route(self, head):  # noqa: C901, PLR0911, PLR0912
                parsed = urlparse(self.path)
                path, query = parsed.path, parse_qs(parsed.query)
                fake.log.append((self.command, path, self.headers.get("Range")))
                # ---- gofile
                if path.startswith("/gofile/contents/"):
                    if self.headers.get("Authorization") != f"Bearer {GOFILE_TOKEN}" or not self.headers.get("X-Website-Token"):
                        return self._json({"status": "error-notPremium"}, 401)
                    cid = path.rsplit("/", 1)[-1]
                    data = fake.gofile_tree(cid, query.get("password", [None])[0])
                    if not data:
                        return self._json({"status": "error-notFound"}, 404)
                    return self._json({"status": "ok", "data": data})
                if path.startswith("/gofile/dl/"):
                    if f"accountToken={GOFILE_TOKEN}" not in (self.headers.get("Cookie") or ""):
                        return self._status(403)
                    return self._serve(path.rsplit("/", 1)[-1], head=head)
                # ---- koofr
                if path.startswith("/koofr/api/"):
                    parts = path[len("/koofr/api/"):].split("/")
                    tree = fake.koofr_tree().get(parts[0])
                    if tree is None:
                        return self._json({"error": {"code": "NotFound", "message": "Link not found"}}, 404)
                    if parts[0] == "KPW" and query.get("password", [""])[0] != PASSWORD:
                        return self._json({"error": {"code": "Unauthorized", "message": "Wrong password"}}, 401)
                    if len(parts) == 1:
                        return self._json({"id": parts[0], "name": tree["/"]["name"], "hasPassword": parts[0] == "KPW"})
                    kpath = query.get("path", ["/"])[0]
                    entry = tree.get(kpath)
                    if entry is None:
                        return self._json({"error": {"code": "NotFound", "message": "Not found"}}, 404)
                    out = {"file": fake.koofr_public(entry)}
                    if entry["type"] == "dir":
                        out["files"] = [fake.koofr_public(tree[(kpath.rstrip("/") + "/" + c)])
                                        for c in entry["children"]]
                    return self._json(out)
                if path.startswith("/koofr/content/"):
                    # /koofr/content/<id>/files/get/<name>?path=...&password=...
                    parts = path[len("/koofr/content/"):].split("/")
                    tree = fake.koofr_tree().get(parts[0], {})
                    if parts[0] == "KPW" and query.get("password", [""])[0] != PASSWORD:
                        return self._status(401)
                    entry = tree.get(query.get("path", [""])[0])
                    if entry is None or "fid" not in entry or parts[1:3] != ["files", "get"]:
                        return self._status(404)
                    if head:  # the real server answers HEAD with 405
                        return self._status(405)
                    # Like the real site: only images may be fetched without the share page as Referer.
                    referer = self.headers.get("Referer") or ""
                    if (not entry["name"].lower().endswith((".jpg", ".jpeg", ".png"))
                            and not referer.startswith(f"{fake.base}/links/{parts[0]}")):
                        return self._html("<p>Hotlinking not allowed.<p>", 400)
                    return self._serve(entry["fid"], head=head)
                if path == "/KS":
                    self.send_response(303)
                    self.send_header("Location", f"{fake.base}/links/K1")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                if path == "/GONE":
                    self.send_response(303)
                    self.send_header("Location", f"{fake.base}/links/notfound")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                if path.startswith("/links/"):
                    return self._html("<html>Koofr</html>")
                # ---- filester
                if path == "/f/FOLD":
                    return self._html(fake.filester_page(int(query.get("page", ["1"])[0])))
                if path.startswith("/fil/v2/files/"):
                    if query.get("token") != [FILESTER_TOKEN]:
                        return self._status(403)
                    slug = path.rsplit("/", 1)[-1]
                    extra = [("Content-Disposition", "attachment; filename*=UTF-8''Caf%C3%A9%20video.mp4")] if slug == "f-single" else []
                    return self._serve(slug, extra, head=head)
                # ---- bunkr
                if path == "/a/ALB":
                    if self.headers.get("Host", "").startswith("127.0.0.1"):
                        return self._status(403)  # blocked: must use the fallback host
                    return self._html(fake.bunkr_album(int(query.get("page", ["1"])[0])))
                if path.startswith("/f/"):
                    return self._html(fake.bunkr_item(path.rsplit("/", 1)[-1]))
                if path == "/bunkr/sign":
                    with fake.lock:
                        fake.sign_count += 1
                        token = f"{BUNKR_TOKEN_PREFIX}{fake.sign_count}"
                    return self._json({"token": token, "ex": "1700000000"})
                if path.startswith("/mega/dl/"):
                    return self._serve(path.rsplit("/", 1)[-1], head=head)
                if path.startswith("/cdn/"):
                    if query.get("token", [""])[0] in fake.denied_tokens:
                        return self._status(403)
                    return self._serve(path.rsplit("/", 1)[-1], head=head)
                return self._status(404)

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
                path = urlparse(self.path).path
                fake.log.append(("POST", path, None))
                if path == "/mega/cs":
                    query = parse_qs(urlparse(self.path).query)
                    with fake.lock:
                        busy = fake.mega_busy > 0
                        if busy:
                            fake.mega_busy -= 1
                    if busy:
                        return self._json(-3)
                    folder = query.get("n", [None])[0]
                    return self._json([fake.mega_api(cmd, folder) for cmd in body])
                if path == "/gofile/accounts":
                    if not self.headers.get("X-Website-Token"):
                        return self._json({"status": "error"}, 400)
                    return self._json({"status": "ok", "data": {"token": GOFILE_TOKEN}})
                if path == "/fil/api":
                    return self._json({"server": f"{fake.base}/fil", "file": f"files/{body['file_slug']}",
                                       "token": FILESTER_TOKEN})
                if path == "/bunkr/dlapi":
                    if body.get("id") == "99":
                        return self._json({"mediafiles": fake.base, "path": "/cdn/b-3.zip"})
                    return self._json({}, 404)
                return self._status(404)

        return Handler
