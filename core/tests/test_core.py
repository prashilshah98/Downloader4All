"""Offline tests for the merged core (run: python -m unittest discover -s tests -v)."""

from __future__ import annotations

import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from downloader4all import Downloader, Link, Options  # noqa: E402
from downloader4all.cli import read_links  # noqa: E402
from downloader4all.naming import NameRegistry, safe_name  # noqa: E402
from downloader4all.sites import BunkrSite, FilesterSite, GofileSite, KoofrSite, MegaSite  # noqa: E402
from fake_sites import (  # noqa: E402
    BUNKR_TOKEN_PREFIX,
    FILESTER_TOKEN,
    GOFILE_TOKEN,
    MEGA_FOLDER_KEY,
    PASSWORD,
    FakeSites,
    mega_b64,
)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeSites()
        self.addCleanup(self.fake.close)
        self.out = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.out, True)
        self.events = []
        self.events_lock = threading.Lock()

    def on_event(self, event) -> None:
        with self.events_lock:
            self.events.append(event)

    # Site objects pointed at the fake server
    def gofile(self) -> GofileSite:
        site = GofileSite()
        site.HOSTS = frozenset({f"127.0.0.1:{self.fake.port}"})
        site.API = f"{self.fake.base}/gofile"
        site.COOKIE_DOMAIN = ""
        return site

    def filester(self) -> FilesterSite:
        site = FilesterSite()
        site.HOSTS = frozenset({f"127.0.0.1:{self.fake.port}"})
        site.API_URL = f"{self.fake.base}/fil/api"
        return site

    def bunkr(self) -> BunkrSite:
        site = BunkrSite()
        hosts = {f"127.0.0.1:{self.fake.port}", f"localhost:{self.fake.port}"}
        site.is_bunkr_host = lambda host: host in hosts  # type: ignore[method-assign]
        site.FALLBACK_DOMAIN = f"localhost:{self.fake.port}"
        site.SIGN_API = f"{self.fake.base}/bunkr/sign"
        site.DOWNLOAD_API = f"{self.fake.base}/bunkr/dlapi"
        return site

    def koofr(self) -> KoofrSite:
        site = KoofrSite()
        site.HOSTS = frozenset({f"127.0.0.1:{self.fake.port}"})
        site.SHORT_HOSTS = frozenset({f"localhost:{self.fake.port}"})
        site.API = f"{self.fake.base}/koofr/api"
        site.CONTENT = f"{self.fake.base}/koofr/content"
        site.PAGE = f"{self.fake.base}/links"
        return site

    def mega(self) -> MegaSite:
        site = MegaSite()
        site.HOSTS = frozenset({f"127.0.0.1:{self.fake.port}"})
        site.API = f"{self.fake.base}/mega/cs"
        return site

    def run_dl(self, links, sites, **options):
        opts = Options(dest=str(self.out), retries=4, connect_timeout=5, read_timeout=5, **options)
        downloader = Downloader(opts, on_event=self.on_event, sites=sites)
        return downloader.download(links), downloader

    def same(self, path: Path, fid: str) -> bool:
        return path.is_file() and path.read_bytes() == self.fake.files[fid]

    def all_messages(self) -> str:
        return "\n".join(f"{e.kind} {e.file} {e.path} {e.message}" for e in self.events)

    def assert_no_tokens(self, summary) -> None:
        text = self.all_messages() + "\n".join(f.message for f in summary.failed)
        for secret in (GOFILE_TOKEN, FILESTER_TOKEN, BUNKR_TOKEN_PREFIX):
            self.assertNotIn(secret, text)


class GofileTests(Base):
    def test_folder_with_subfolders_and_duplicates(self):
        summary, _ = self.run_dl([f"{self.fake.base}/d/G1"], [self.gofile()])
        root = self.out / "gofile" / "My Folder (G1)"
        self.assertTrue(summary.ok, summary.failed)
        self.assertTrue(self.same(root / "a.txt", "g-a1"))
        self.assertTrue(self.same(root / "a (1).txt", "g-a2"))
        self.assertTrue(self.same(root / "sub" / "inner.bin", "g-s1"))
        self.assertTrue(self.same(root / "sub (1)" / "inner.bin", "g-s2"))
        self.assertEqual(len(summary.downloaded), 4)
        self.assert_no_tokens(summary)

    def test_split_when_only_the_listing_knows_the_size(self):
        # gofile lists sizes but resolve() doesn't repeat them; splitting used to hit an assert.
        summary, _ = self.run_dl([f"{self.fake.base}/d/G1"], [self.gofile()], connections=3, min_split_mb=0)
        root = self.out / "gofile" / "My Folder (G1)"
        self.assertTrue(summary.ok, summary.failed)
        self.assertTrue(self.same(root / "a.txt", "g-a1"))
        self.assertTrue(self.same(root / "sub (1)" / "inner.bin", "g-s2"))

    def test_single_file_with_reserved_name(self):
        summary, _ = self.run_dl([f"{self.fake.base}/d/GFILE"], [self.gofile()])
        self.assertTrue(summary.ok, summary.failed)
        self.assertTrue(self.same(self.out / "gofile" / "_CON.txt", "g-single"))

    def test_password(self):
        summary, _ = self.run_dl([f"{self.fake.base}/d/GPW"], [self.gofile()])
        self.assertFalse(summary.ok)
        self.assertIn("needs a password", summary.failed[0].message)

        self.events.clear()
        summary, _ = self.run_dl([Link(f"{self.fake.base}/d/GPW", "wrong")], [self.gofile()])
        self.assertIn("wrong password", summary.failed[0].message)

        summary, _ = self.run_dl([Link(f"{self.fake.base}/d/GPW", PASSWORD)], [self.gofile()])
        self.assertTrue(summary.ok, summary.failed)
        self.assertTrue(self.same(self.out / "gofile" / "GPW" / "secret.bin", "g-pw"))

    def test_missing_content(self):
        summary, _ = self.run_dl([f"{self.fake.base}/d/NOPE"], [self.gofile()])
        self.assertIn("does not exist", summary.failed[0].message)


class FilesterTests(Base):
    def test_folder_pages_entities_duplicates_and_missing_link(self):
        summary, _ = self.run_dl([f"{self.fake.base}/f/FOLD"], [self.filester()])
        root = self.out / "filester" / "FOLD"
        self.assertTrue(self.same(root / "Q & A.mp4", "f-1"))
        self.assertTrue(self.same(root / "dup.txt", "f-2"))
        self.assertTrue(self.same(root / "dup (1).txt", "f-3"))
        self.assertEqual(len(summary.failed), 1)  # missing.bin has no link
        self.assertIn("missing.bin", summary.failed[0].message)
        self.assert_no_tokens(summary)

    def test_single_file_name_from_header(self):
        summary, _ = self.run_dl([f"{self.fake.base}/d/f-single"], [self.filester()])
        self.assertTrue(summary.ok, summary.failed)
        self.assertTrue(self.same(self.out / "filester" / "Café video.mp4", "f-single"))


class BunkrTests(Base):
    def test_album_fallback_pagination_download_api_and_dates(self):
        summary, _ = self.run_dl([f"{self.fake.base}/a/ALB"], [self.bunkr()])
        root = self.out / "bunkr" / "Holiday & Fun (ALB)"
        self.assertTrue(summary.ok, summary.failed)
        self.assertTrue(self.same(root / "clip.mp4", "b-1.mp4"))
        self.assertTrue(self.same(root / "photo.jpg", "b-2.jpg"))
        self.assertTrue(self.same(root / "pack.zip", "b-3.zip"))  # via the download API
        self.assertEqual(time.gmtime((root / "clip.mp4").stat().st_mtime)[:3], (2023, 2, 1))
        self.assert_no_tokens(summary)

    def test_expired_link_is_signed_again(self):
        # The first signed link for every file is "expired" (403).
        self.fake.denied_tokens = {f"{BUNKR_TOKEN_PREFIX}1"}
        summary, _ = self.run_dl([f"{self.fake.base}/f/i1"], [self.bunkr()])
        self.assertTrue(summary.ok, summary.failed)
        self.assertTrue(self.same(self.out / "bunkr" / "clip.mp4", "b-1.mp4"))
        self.assertGreaterEqual(self.fake.sign_count, 2)


class KoofrTests(Base):
    def test_folder_with_subfolder_odd_names_and_dates(self):
        summary, _ = self.run_dl([f"{self.fake.base}/links/K1"], [self.koofr()])
        root = self.out / "koofr" / "Holiday Share (K1)"
        self.assertTrue(summary.ok, summary.failed)
        self.assertTrue(self.same(root / "a & b.txt", "k-1"))
        self.assertTrue(self.same(root / "Sub" / "inner.bin", "k-2"))
        self.assertTrue(self.same(root / "c_.bin", "k-3"))
        self.assertEqual(time.gmtime((root / "a & b.txt").stat().st_mtime)[:3], (2023, 2, 1))

    def test_videos_and_other_files_need_the_share_page_as_referer(self):
        site = self.koofr()
        site.PAGE = f"{self.fake.base}/elsewhere"  # wrong Referer -> "Hotlinking not allowed"
        summary, _ = self.run_dl([f"{self.fake.base}/links/K1"], [site])
        self.assertEqual(len(summary.failed), 3)
        self.assertTrue(all("HTTP 400" in f.message for f in summary.failed), summary.failed)

    def test_single_file_link(self):
        summary, _ = self.run_dl([f"{self.fake.base}/links/KFILE"], [self.koofr()])
        self.assertTrue(summary.ok, summary.failed)
        self.assertTrue(self.same(self.out / "koofr" / "report.pdf", "k-single"))

    def test_short_link(self):
        summary, _ = self.run_dl([f"{self.fake.alt_base}/KS"], [self.koofr()])
        self.assertTrue(summary.ok, summary.failed)
        self.assertTrue(self.same(self.out / "koofr" / "Holiday Share (K1)" / "Sub" / "inner.bin", "k-2"))

    def test_password(self):
        summary, _ = self.run_dl([f"{self.fake.base}/links/KPW"], [self.koofr()])
        self.assertIn("needs a password", summary.failed[0].message)
        summary, _ = self.run_dl([Link(f"{self.fake.base}/links/KPW", "wrong")], [self.koofr()])
        self.assertIn("wrong password", summary.failed[0].message)
        summary, _ = self.run_dl([Link(f"{self.fake.base}/links/KPW", PASSWORD)], [self.koofr()])
        self.assertTrue(summary.ok, summary.failed)
        self.assertTrue(self.same(self.out / "koofr" / "Secret (KPW)" / "secret.bin", "k-pw"))
        self.assertNotIn(PASSWORD, self.all_messages())

    def test_missing_links(self):
        summary, _ = self.run_dl([f"{self.fake.base}/links/NOPE1234", f"{self.fake.alt_base}/GONE"],
                                 [self.koofr()])
        self.assertEqual(len(summary.failed), 2)
        self.assertTrue(all("does not exist" in f.message for f in summary.failed), summary.failed)


class MegaTests(Base):
    def file_link(self, fid="MFILE", mid="m-single"):
        return f"{self.fake.base}/file/{fid}#{mega_b64(self.fake.mega_keys[mid])}"

    def folder_link(self, extra=""):
        return f"{self.fake.base}/folder/MFOLD#{mega_b64(MEGA_FOLDER_KEY)}{extra}"

    def same_mega(self, path: Path, mid: str) -> bool:
        return path.is_file() and path.read_bytes() == self.fake.mega_plain[mid]

    def test_single_file_is_decrypted_and_verified(self):
        self.fake.mega_busy = 2  # API "busy" replies are retried
        summary, _ = self.run_dl([self.file_link()], [self.mega()])
        self.assertTrue(summary.ok, summary.failed)
        self.assertTrue(self.same_mega(self.out / "mega" / "single file.bin", "m-single"))

    def test_folder_with_subfolder_and_undecryptable_item(self):
        summary, _ = self.run_dl([self.folder_link()], [self.mega()])
        root = self.out / "mega" / "Mega Folder (MFOLD)"
        self.assertTrue(self.same_mega(root / "video.mp4", "m-video"))
        self.assertTrue(self.same_mega(root / "Sub" / "deep.bin", "m-deep"))
        self.assertTrue(self.same_mega(root / "Sub" / "big.bin", "m-big"))
        self.assertEqual(len(summary.failed), 1)  # the JUNK node is reported, not fatal
        self.assertIn("could not decrypt", summary.failed[0].message)
        self.assertEqual(time.gmtime((root / "video.mp4").stat().st_mtime)[:3], (2023, 2, 1))

    def test_sub_folder_file_in_folder_and_old_style_links(self):
        summary, _ = self.run_dl([self.folder_link("/folder/SUB"), self.folder_link("/file/HVID")],
                                 [self.mega()])
        self.assertTrue(summary.ok, summary.failed)
        self.assertTrue(self.same_mega(self.out / "mega" / "Sub (MFOLD)" / "deep.bin", "m-deep"))
        self.assertTrue(self.same_mega(self.out / "mega" / "video.mp4", "m-video"))
        old_file = f"{self.fake.base}/#!MFILE!{mega_b64(self.fake.mega_keys['m-single'])}"
        old_folder = f"{self.fake.base}/#F!MFOLD!{mega_b64(MEGA_FOLDER_KEY)}!HDEEP"
        summary, _ = self.run_dl([old_file, old_folder], [self.mega()])
        self.assertTrue(summary.ok, summary.failed)
        self.assertTrue(self.same_mega(self.out / "mega" / "deep.bin", "m-deep"))

    def test_resume_and_several_connections_decrypt_from_any_offset(self):
        self.fake.behaviour["m-video.enc"] = {"drops": 2}
        self.fake.behaviour["m-big.enc"] = {"drops": 1}
        summary, _ = self.run_dl([self.folder_link()], [self.mega()], connections=3, min_split_mb=1)
        root = self.out / "mega" / "Mega Folder (MFOLD)"
        self.assertTrue(self.same_mega(root / "video.mp4", "m-video"))
        self.assertTrue(self.same_mega(root / "Sub" / "big.bin", "m-big"))
        ranged = {r for m, p, r in self.fake.log if p.endswith("/m-big.enc") and m == "GET" and r}
        self.assertGreaterEqual(len(ranged), 3)

    def test_damaged_file_fails_the_integrity_check(self):
        summary, _ = self.run_dl([self.file_link("MBAD", "m-bad")], [self.mega()])
        self.assertEqual(len(summary.failed), 1)
        self.assertIn("integrity check", summary.failed[0].message)
        self.assertFalse((self.out / "mega" / "bad.bin").exists())

    def test_bad_links(self):
        wrong_key = f"{self.fake.base}/file/MFILE#{mega_b64(bytes(32))}"
        no_key = f"{self.fake.base}/file/MFILE"
        missing = f"{self.fake.base}/file/NOPE#{mega_b64(bytes(32))}"
        summary, _ = self.run_dl([wrong_key, no_key, missing], [self.mega()])
        messages = [f.message for f in summary.failed]
        self.assertEqual(len(messages), 3, messages)
        self.assertIn("key in the link is wrong", messages[0])
        self.assertIn("no key", messages[1])
        self.assertIn("does not exist", messages[2])


class EngineTests(Base):
    def test_resume_after_dropped_connections(self):
        self.fake.behaviour["f-1"] = {"drops": 2}
        summary, _ = self.run_dl([f"{self.fake.base}/f/FOLD"], [self.filester()], workers=1)
        self.assertTrue(self.same(self.out / "filester" / "FOLD" / "Q & A.mp4", "f-1"))
        ranges = [r for m, p, r in self.fake.log if p.endswith("/f-1") and m == "GET"]
        self.assertEqual(ranges[0], None)
        self.assertTrue(all(r and r.startswith("bytes=") and not r.startswith("bytes=0-") for r in ranges[1:]),
                        ranges)
        self.assertTrue(any(e.kind == "file_retry" for e in self.events))

    def test_server_errors_are_retried(self):
        self.fake.behaviour["g-a2"] = {"fail500": 2}
        summary, _ = self.run_dl([f"{self.fake.base}/d/G1"], [self.gofile()])
        self.assertTrue(summary.ok, summary.failed)

    def test_large_file_uses_several_connections_and_survives_a_drop(self):
        self.fake.behaviour["b-big.bin"] = {"drops": 1}
        summary, _ = self.run_dl([f"{self.fake.base}/f/big"], [self.bunkr()], connections=3, min_split_mb=1)
        self.assertTrue(summary.ok, summary.failed)
        self.assertTrue(self.same(self.out / "bunkr" / "big.bin", "b-big.bin"))
        ranged = {r for m, p, r in self.fake.log if p.endswith("/b-big.bin") and m == "GET" and r}
        self.assertGreaterEqual(len(ranged), 3)
        self.assertFalse(list((self.out / "bunkr").glob("big.bin.part*")))
        self.assertFalse((self.out / "bunkr" / "big.bin.parts.json").exists())

    def test_falls_back_to_one_connection_when_ranges_are_ignored(self):
        self.fake.behaviour["b-big.bin"] = {"no_range": True}
        summary, _ = self.run_dl([f"{self.fake.base}/f/big"], [self.bunkr()], connections=3, min_split_mb=1)
        self.assertTrue(summary.ok, summary.failed)
        self.assertTrue(self.same(self.out / "bunkr" / "big.bin", "b-big.bin"))

    def test_rerun_skips_finished_files(self):
        self.run_dl([f"{self.fake.base}/d/G1"], [self.gofile()])
        summary, _ = self.run_dl([f"{self.fake.base}/d/G1"], [self.gofile()])
        self.assertEqual(len(summary.skipped), 4)
        self.assertEqual(summary.downloaded, [])

    def test_existing_different_file_is_not_overwritten(self):
        target = self.out / "gofile" / "_CON.txt"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"mine")
        summary, _ = self.run_dl([f"{self.fake.base}/d/GFILE"], [self.gofile()])
        self.assertEqual(target.read_bytes(), b"mine")
        self.assertIn("different file", self.all_messages())

    def test_include_and_ignore(self):
        summary, _ = self.run_dl([f"{self.fake.base}/d/G1"], [self.gofile()], include=["inner"])
        self.assertEqual(len(summary.downloaded), 2)
        summary, _ = self.run_dl([f"{self.fake.base}/f/FOLD"], [self.filester()], ignore=[".txt"])
        self.assertEqual(len(summary.downloaded), 1)

    def test_cancel_keeps_partial_file(self):
        self.fake.behaviour["f-1"] = {"slow": 0.05}
        opts = Options(dest=str(self.out), workers=1, connect_timeout=5, read_timeout=5)
        downloader = Downloader(opts, on_event=self.on_event, sites=[self.filester()])
        threading.Timer(0.6, downloader.cancel).start()
        summary = downloader.download([f"{self.fake.base}/f/FOLD"])
        self.assertTrue(summary.cancelled)
        partial = self.out / "filester" / "FOLD" / "Q & A.mp4.part"
        self.assertTrue(partial.is_file() and 0 < partial.stat().st_size < 200_000)
        self.assertFalse((self.out / "filester" / "FOLD" / "Q & A.mp4").exists())

    def test_mixed_links_and_unsupported_ones(self):
        links = ["https://example.com/nope", f"{self.fake.base}/d/G1", "garbage", f"{self.fake.base}/a/ALB"]
        summary, _ = self.run_dl(links, [self.gofile(), self.bunkr()])
        self.assertEqual(len(summary.downloaded), 7)
        self.assertEqual(len(summary.failed), 2)
        self.assertTrue(all("unsupported link" in f.message for f in summary.failed))


class NamingTests(unittest.TestCase):
    def test_safe_name(self):
        self.assertEqual(safe_name('a<b>:c"d|e?.txt'), "a_b__c_d_e_.txt")
        self.assertEqual(safe_name("nul"), "_nul")
        self.assertEqual(safe_name("COM1.tar.gz"), "_COM1.tar.gz")
        self.assertEqual(safe_name("movie.  "), "movie")
        self.assertEqual(safe_name("   "), "file")
        long = safe_name("é" * 300 + ".mkv")
        self.assertTrue(long.endswith(".mkv") and len(long.encode()) <= 200)

    def test_registry(self):
        names = NameRegistry()
        self.assertEqual(names.claim("a.jpg", "1"), "a.jpg")
        self.assertEqual(names.claim("A.JPG", "2"), "A (1).JPG")
        self.assertEqual(names.claim("a.jpg", "1"), "a.jpg")  # same file, same name


class CliTests(unittest.TestCase):
    def test_links_file(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        links_file = folder / "links.txt"
        links_file.write_text("# comment\nhttps://gofile.io/d/x secret pass\n\nhttps://bunkr.si/a/y\n",
                              encoding="utf-8")
        links = read_links([str(links_file), "https://filester.me/f/z"])
        self.assertEqual([(l.url, l.password) for l in links], [
            ("https://gofile.io/d/x", "secret pass"),
            ("https://bunkr.si/a/y", None),
            ("https://filester.me/f/z", None),
        ])

    def test_real_link_detection(self):
        downloader = Downloader(Options())
        self.assertEqual(downloader.find_site("https://gofile.io/d/abc").name, "gofile")
        self.assertEqual(downloader.find_site("https://filester.me/f/abc").name, "filester")
        self.assertEqual(downloader.find_site("https://filester.me/d/abc").name, "filester")
        self.assertEqual(downloader.find_site("https://bunkr.si/a/abc").name, "bunkr")
        self.assertEqual(downloader.find_site("bunkrr.su/v/abc").name, "bunkr")
        self.assertEqual(downloader.find_site(
            "https://app.koofr.net/links/35d9fb92-74a3-4930-b4ed-57f123bfb1a6").name, "koofr")
        self.assertEqual(downloader.find_site("https://k00.fr/abc123").name, "koofr")
        self.assertEqual(downloader.find_site("https://mega.nz/file/AbC123#keykey").name, "mega")
        self.assertEqual(downloader.find_site("https://mega.nz/folder/AbC123#key/file/x1").name, "mega")
        self.assertEqual(downloader.find_site("https://mega.nz/#F!AbC123!key").name, "mega")
        self.assertIsNone(downloader.find_site("https://mega.nz/pro"))
        self.assertIsNone(downloader.find_site("https://app.koofr.net/app/storage/abc"))
        self.assertIsNone(downloader.find_site("https://bunkr.si/x/abc"))
        self.assertIsNone(downloader.find_site("https://example.com/d/abc"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
