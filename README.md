# Downloader4All core

One downloader for **gofile.io**, **filester.me**, **Bunkr**, **Koofr** and **MEGA** links: a shared
engine plus one small module per site. It works the same
from the command line and from an app (the planned Android app embeds this package).

## Command line

From the project root (Windows):

```powershell
.\d4a.cmd https://gofile.io/d/abc123 https://bunkr.si/a/xyz https://filester.me/f/def
.\d4a.cmd https://app.koofr.net/links/35d9fb92-74a3-4930-b4ed-57f123bfb1a6 https://k00.fr/abc123
.\d4a.cmd "https://mega.nz/folder/AbCdEfGh#key-from-the-link"
.\d4a.cmd links.txt
```

`links.txt` holds one link per line; add a password after a space for protected gofile
or Koofr links, and start a line with `#` to comment it out:

```
https://gofile.io/d/abc123 mypassword
https://bunkr.si/a/xyz
# https://filester.me/f/def
```

MEGA links must include the key after `#`. Put them in quotes on the command line.

Files go to `downloads\<site>\<album or folder>\...` (single-file links go straight into
`downloads\<site>\`). Run the same command again to resume: finished files are skipped
and partial `.part` files continue where they stopped.

Useful options (`.\d4a.cmd --help` lists them all):

| Option | Meaning |
|---|---|
| `-o FOLDER` | Save somewhere else |
| `-p PASSWORD` | Password for links without their own (gofile, Koofr) |
| `-w 3` | Files downloaded at the same time |
| `-c 4` | Connections per large file (64 MB+, servers that allow it); `1` turns it off |
| `-r 5` | Attempts per file |
| `--rate-limit 2000` | Total speed limit in KB/s |
| `--include TEXT...` / `--ignore TEXT...` | Only / skip files whose names contain any TEXT |
| `--no-site-folders`, `--no-link-folders` | Flatter folder layout |
| `--gofile-token TOKEN` | Your own gofile account (or set `GF_TOKEN`) |
| `-q` | Only errors and the summary |

Exit code: 0 all good, 1 something failed (listed at the end), 130 stopped with Ctrl-C.

## Window (PC)

Double-click `d4a-gui.cmd` in the project root (or run `.\d4a-gui.cmd`). Paste links into the
box (same format as `links.txt`: one per line, password after a space, `#` comments), or use
**Load file...**, pick where to save, and press **Start**. The Files tab shows each file's
size, progress, speed and status; the Log tab shows the same messages as the command line.
**Stop** keeps partial files, and pressing **Start** again with the same links resumes them.
Double-click a finished file to open its folder.

The options match the command-line ones (Only/Skip names take comma-separated text). The
window remembers the folder and options in `%APPDATA%\Downloader4All\gui.json`; the password
and gofile token are not saved (the token still defaults to `GF_TOKEN`). It uses tkinter,
which comes with Python, so nothing extra is installed.

### Windows .exe

To get a single `Downloader4All.exe` that runs on any 64-bit Windows PC without Python:

```powershell
.\build_exe.cmd
```

It installs PyInstaller into `core\.venv` (the `build` group in `core\pyproject.toml`), draws the
icon (`packaging\make_icon.py`) and writes `dist\Downloader4All.exe` (about 16 MB). Copy that
file anywhere and double-click it. The exe saves to `Downloads\Downloader4All` in your user
folder until you pick another folder. It takes a second or two to start because it unpacks
itself first. Windows SmartScreen may warn about an unknown publisher the first time (the exe
isn't code-signed): choose **More info -> Run anyway**. Rebuild after changing the code.

## Using it from code (apps)

```python
from downloader4all import Downloader, Link, Options

def on_event(event):            # called from worker threads
    if event.kind == "file_progress":
        print(event.file, event.done, event.total, event.speed)

downloader = Downloader(Options(dest="/storage/emulated/0/Download/D4A"), on_event=on_event)
summary = downloader.download(["https://bunkr.si/a/xyz", Link("https://gofile.io/d/abc", "pw")])
# downloader.cancel() from another thread stops it; partial files are kept.
print(summary.downloaded, summary.skipped, summary.failed)
```

Event kinds: `link_started`, `link_listed`, `link_failed`, `warning`, `file_started`,
`file_progress`, `file_retry`, `file_done`, `file_skipped`, `file_failed`, `finished`.

## Android app

`android/` is a phone app (installed as an APK, not from the Play Store) that runs this same
core through Chaquopy, so the phone and the PC always behave the same. Paste links (or use
Share -> Downloader4All from a browser), press Start; downloads keep going in the background
with a progress notification. Files go to `Download/Downloader4All/<site>/...` and runs
resume like on the PC. Settings mirror the command-line options.

Build (needs JDK 17, the Android SDK and a Python 3.13 for Chaquopy; set `sdk.dir` and, if
Python 3.13 isn't on PATH, `buildPython` in `android/local.properties`):

```powershell
.\android\gradlew.bat -p android assembleDebug
```

The APK is `android\app\build\outputs\apk\debug\app-debug.apk`. The build copies
`core/downloader4all` into the app every time, so there is only one copy of the Python code.

## How it is built

```
downloader4all/
  api.py        Downloader + Options: links -> sites -> parallel file downloads -> Summary
  engine.py     resume (.part + Range), size checks, retries with a fresh link each time,
                several connections for big files (.partN + .parts.json), speed limit, cancel
  http.py       sessions, retry/backoff, error messages with tokens removed
  naming.py     names valid on Windows/Linux/Android; "(1)" suffixes for duplicates
  sites/
    gofile.py   guest account + X-Website-Token, sub-folders, passwords
    filester.py folder pages (/f/), single files (/d/), short-lived download tickets
    bunkr.py    albums (pagination, 403 -> bunkr.cr fallback), signed CDN links, upload dates
    koofr.py    public share links (/links/<id>, k00.fr short links), sub-folders, passwords
    mega.py     file/folder links (new and old style), AES decryption while downloading, MAC check
  cli.py        the command line
  gui.py        the PC window (tkinter), same Downloader and events as the CLI
```

To add a site: subclass `sites.base.Site` (`can_handle(url)` and `list(url, password, ctx)`
returning a `Listing` of `RemoteFile`s whose `resolve()` gives a download URL, plus an
optional `decrypt` for encrypted downloads and `verify` to check the finished file) and add it
to `sites.default_sites()`.

Requirements: Python 3.10+, `requests`, `beautifulsoup4`, `pycryptodome` (for MEGA). Set up with `python -m uv sync` in this folder.

## Tests

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The tests run offline against a local fake server that imitates all five sites
(dropped connections, server errors, expired links, passwords, pagination, ...).
They don't prove the real sites still behave the same: each site module depends on
that site's current API/page layout.

## Known limits

- Bunkr file names are only known once each item page is read, so for a Bunkr album
  "already downloaded" is decided by name (size isn't known in advance).
- gofile depends on a value copied from gofile's website code (`WEBSITE_SALT`); if gofile
  changes it, listing fails until it is updated.
- Filester and Bunkr are read from their HTML pages; layout changes can break them.
- Koofr uses the public API its own share page calls. Downloads must look like they come
  from the share page (Referer), otherwise Koofr blocks every non-image file as
  "hotlinking". Koofr doesn't answer HEAD requests, so its files use one connection each.
- MEGA free downloads have a transfer quota per IP address (a few GB every few hours).
  When it runs out, files fail with HTTP 509; run again later and they resume.
- After each MEGA file, the whole file is read once more to check its MAC, which takes a
  moment for very large files.
