"""Desktop window for Downloader4All: python -m downloader4all.gui [-o FOLDER].

Built on tkinter (part of Python), so it needs nothing beyond the core's own packages.
It runs the same Downloader as the command line; events from the worker threads go
through a queue that the window reads every 100 ms.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, font, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from . import __version__
from .api import Downloader, Options
from .cli import human, parse_link_lines
from .models import Event, Summary

POLL_MS = 100
MIN_TABLE_HEIGHT = 200   # px the file list keeps when Options is opened
SETTINGS_FILE = Path(os.environ.get("APPDATA") or Path.home() / ".config") / "Downloader4All" / "gui.json"
SITES = "gofile  ·  Filester  ·  Bunkr  ·  Koofr  ·  MEGA"
SUPPORTED = ("Supported: gofile.io, filester.me, Bunkr, Koofr (app.koofr.net / k00.fr), "
             "MEGA (link must include the #key)")

# Colours
BG = "#eef1f8"          # page
CARD = "#ffffff"
BORDER = "#dde2ee"
TEXT = "#1e2433"
MUTED = "#6b7385"
ACCENT = "#5b4be8"      # indigo-violet
ACCENT_DARK = "#4636c9"
ACCENT_SOFT = "#ecebff"
HEADER_2 = "#7c3aed"
GREEN, GREEN_DARK, GREEN_SOFT = "#17a058", "#11804a", "#e3f7ec"
RED, RED_DARK, RED_SOFT = "#e0393e", "#bf2a2f", "#fde8e8"
AMBER, AMBER_SOFT = "#c27c0e", "#fff4dc"
BLUE_SOFT = "#e8f0ff"
GREY_SOFT = "#f1f2f5"
LOG_BG, LOG_FG = "#161a26", "#d7dbe6"


def open_path(path: Path) -> None:
    """Open a folder in Explorer / Finder / the file manager."""
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])  # noqa: S603, S607
    else:
        subprocess.Popen(["xdg-open", str(path)])  # noqa: S603, S607


def split_words(text: str) -> list[str]:
    """'a, b ,c' -> ['a', 'b', 'c'] (include/ignore filters; names may contain spaces)."""
    return [part.strip() for part in text.split(",") if part.strip()]


def base_family() -> str:
    families = set(font.families())
    for name in ("Segoe UI", "Helvetica Neue", "Ubuntu", "DejaVu Sans"):
        if name in families:
            return name
    return font.nametofont("TkDefaultFont").actual("family")


def app_icon(size: int = 32) -> tk.PhotoImage:
    """Indigo rounded square with a white down arrow, drawn pixel by pixel (no image files)."""
    img = tk.PhotoImage(width=size, height=size)
    radius = size // 5
    mid = size / 2
    corners = []
    for y in range(size):
        row = []
        for x in range(size):
            cx, cy = min(x, size - 1 - x), min(y, size - 1 - y)
            if cx < radius and cy < radius and (radius - cx) ** 2 + (radius - cy) ** 2 > radius ** 2:
                corners.append((x, y))
            shaft = abs(x + 0.5 - mid) <= size * 0.09 and size * 0.18 <= y <= size * 0.58
            head = size * 0.45 <= y <= size * 0.74 and abs(x + 0.5 - mid) <= size * 0.74 - y
            bar = size * 0.8 <= y <= size * 0.87 and size * 0.22 <= x <= size * 0.78
            row.append("#ffffff" if shaft or head or bar else ACCENT)
        img.put("{" + " ".join(row) + "}", to=(0, y))
    for x, y in corners:
        img.transparency_set(x, y, True)
    return img


def checkbox_image(size: int, *, checked: bool, hover: bool) -> tk.PhotoImage:
    """Rounded checkbox: white with a grey border, or accent-filled with a white tick."""
    img = tk.PhotoImage(width=size, height=size)
    fill = (ACCENT_DARK if hover else ACCENT) if checked else ("#f3f2ff" if hover else "#ffffff")
    edge = fill if checked else (ACCENT if hover else "#b4bacb")
    r = max(2, size // 5)
    # tick: short arm from (0.22,0.52) to (0.42,0.72), long arm to (0.78,0.32)
    def on_tick(x: float, y: float) -> bool:
        w = size * 0.09
        for (x0, y0), (x1, y1) in (((0.22, 0.52), (0.42, 0.72)), ((0.42, 0.72), (0.78, 0.30))):
            ax, ay, bx, by = x0 * size, y0 * size, x1 * size, y1 * size
            dx, dy = bx - ax, by - ay
            k = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy)))
            if (x - ax - k * dx) ** 2 + (y - ay - k * dy) ** 2 <= w * w:
                return True
        return False
    clear = []
    for y in range(size):
        row = []
        for x in range(size):
            cx, cy = min(x, size - 1 - x), min(y, size - 1 - y)
            if cx < r and cy < r and (r - cx - 0.5) ** 2 + (r - cy - 0.5) ** 2 > r * r:
                clear.append((x, y))
                row.append(CARD)
            elif checked and on_tick(x + 0.5, y + 0.5):
                row.append("#ffffff")
            elif cx == 0 or cy == 0 or (cx < r and cy < r and (r - cx - 0.5) ** 2 + (r - cy - 0.5) ** 2 > (r - 1.2) ** 2):
                row.append(edge)
            else:
                row.append(fill)
        img.put("{" + " ".join(row) + "}", to=(0, y))
    for x, y in clear:
        img.transparency_set(x, y, True)
    return img


def setup_style(root: tk.Tk) -> dict[str, tuple]:
    family = base_family()
    fonts = {
        "base": (family, 10), "bold": (family, 10, "bold"), "small": (family, 9),
        "title": (family, 18, "bold"), "card": (family, 11, "bold"), "big": (family, 16, "bold"),
        "button": (family, 11, "bold"), "mono": ("Consolas", 10), "mono_small": ("Consolas", 9),
    }
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
        font.nametofont(name).configure(family=family, size=10)

    root.configure(bg=BG)
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=CARD, foreground=TEXT, font=fonts["base"], bordercolor=BORDER,
                    lightcolor=CARD, darkcolor=CARD, troughcolor=GREY_SOFT, focuscolor=ACCENT)
    style.configure("Page.TFrame", background=BG)
    style.configure("Page.TLabel", background=BG, foreground=MUTED)
    style.configure("Muted.TLabel", foreground=MUTED, font=fonts["small"])
    style.configure("CardTitle.TLabel", font=fonts["card"])

    # Buttons
    def button(name: str, bg: str, fg: str, hover: str, pressed: str, disabled_bg: str,
               *, pad: tuple = (12, 6), weight: str = "base") -> None:
        style.configure(name, background=bg, foreground=fg, bordercolor=bg, lightcolor=bg,
                        darkcolor=bg, padding=pad, font=fonts[weight], relief="flat", focusthickness=0)
        style.map(name,
                  background=[("disabled", disabled_bg), ("pressed", pressed), ("active", hover)],
                  bordercolor=[("disabled", disabled_bg), ("pressed", pressed), ("active", hover)],
                  lightcolor=[("disabled", disabled_bg), ("pressed", pressed), ("active", hover)],
                  darkcolor=[("disabled", disabled_bg), ("pressed", pressed), ("active", hover)],
                  foreground=[("disabled", "#ffffff" if fg == "#ffffff" else "#a0a6b5")])

    button("TButton", GREY_SOFT, TEXT, "#e3e6ee", "#d6dae5", GREY_SOFT)
    button("Accent.TButton", ACCENT, "#ffffff", ACCENT_DARK, ACCENT_DARK, "#b9b2f5")
    button("Start.TButton", GREEN, "#ffffff", GREEN_DARK, GREEN_DARK, "#a9d9bf",
           pad=(22, 9), weight="button")
    button("Stop.TButton", RED, "#ffffff", RED_DARK, RED_DARK, "#f1b3b5", pad=(18, 9), weight="button")
    button("Soft.TButton", ACCENT_SOFT, ACCENT, "#dedbff", "#cfcafd", GREY_SOFT)
    style.configure("Link.TButton", background=CARD, foreground=ACCENT, bordercolor=CARD,
                    lightcolor=CARD, darkcolor=CARD, padding=(2, 2), font=fonts["bold"], relief="flat")
    style.map("Link.TButton", background=[("active", CARD)], foreground=[("active", ACCENT_DARK)],
              bordercolor=[("active", CARD)], lightcolor=[("active", CARD)], darkcolor=[("active", CARD)])

    # Inputs
    for widget in ("TEntry", "TSpinbox"):
        style.configure(widget, fieldbackground="#fbfbfe", bordercolor=BORDER, lightcolor="#fbfbfe",
                        darkcolor="#fbfbfe", padding=(6, 4), arrowcolor=MUTED, background=GREY_SOFT)
        style.map(widget, bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT_SOFT)],
                  darkcolor=[("focus", ACCENT_SOFT)])
    scale = max(1.0, root.winfo_fpixels("1i") / 96)
    box = round(16 * scale)
    images = {name: checkbox_image(box, checked=checked, hover=hover)
              for name, checked, hover in (("off", False, False), ("off_hover", False, True),
                                           ("on", True, False), ("on_hover", True, True))}
    root._d4a_check_images = images  # type: ignore[attr-defined]  # keep references alive
    style.element_create("Tick.indicator", "image", images["off"],
                         ("selected", "active", images["on_hover"]), ("selected", images["on"]),
                         ("active", images["off_hover"]), border=0, sticky="w")
    style.layout("TCheckbutton", [("Checkbutton.padding", {"sticky": "nswe", "children": [
        ("Tick.indicator", {"side": "left", "sticky": ""}),
        ("Checkbutton.label", {"side": "left", "sticky": "nswe"})]})])
    style.configure("TCheckbutton", padding=(0, 2), background=CARD)
    style.map("TCheckbutton", background=[("active", CARD)])

    # Progress bar
    style.configure("Main.Horizontal.TProgressbar", troughcolor="#e1e5f0", background=ACCENT,
                    bordercolor="#e1e5f0", lightcolor=ACCENT, darkcolor=ACCENT, thickness=14)
    style.configure("Done.Horizontal.TProgressbar", troughcolor="#e1e5f0", background=GREEN,
                    bordercolor="#e1e5f0", lightcolor=GREEN, darkcolor=GREEN, thickness=14)
    style.configure("Fail.Horizontal.TProgressbar", troughcolor="#e1e5f0", background=AMBER,
                    bordercolor="#e1e5f0", lightcolor=AMBER, darkcolor=AMBER, thickness=14)

    # Tabs and table
    style.configure("TNotebook", background=BG, bordercolor=BORDER, tabmargins=(0, 0, 0, 0))
    style.configure("TNotebook.Tab", background="#e1e5f0", foreground=MUTED, padding=(16, 6),
                    bordercolor=BORDER, lightcolor="#e1e5f0", font=fonts["bold"])
    style.map("TNotebook.Tab", background=[("selected", CARD)], foreground=[("selected", ACCENT)],
              lightcolor=[("selected", CARD)])
    style.configure("Treeview", background=CARD, fieldbackground=CARD, foreground=TEXT, rowheight=28,
                    bordercolor=CARD, lightcolor=CARD, darkcolor=CARD)
    style.map("Treeview", background=[("selected", ACCENT_SOFT)], foreground=[("selected", TEXT)])
    style.configure("Treeview.Heading", background="#f4f5fb", foreground=MUTED, font=fonts["bold"],
                    bordercolor=BORDER, lightcolor="#f4f5fb", darkcolor="#f4f5fb", relief="flat",
                    padding=(8, 6))
    style.map("Treeview.Heading", background=[("active", ACCENT_SOFT)])
    style.configure("Vertical.TScrollbar", background="#d5d9e4", troughcolor=CARD, bordercolor=CARD,
                    lightcolor="#d5d9e4", darkcolor="#d5d9e4", arrowcolor=MUTED)
    return fonts


class Card(tk.Frame):
    """White panel with a thin border and a padded inner ttk frame (self.body)."""

    def __init__(self, parent: tk.Misc, title: str, fonts: dict, *, step: str = "") -> None:
        super().__init__(parent, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        self.head = ttk.Frame(self)
        self.head.pack(fill="x", padx=14, pady=(12, 0))
        if step:
            tk.Label(self.head, text=step, bg=ACCENT, fg="#ffffff", font=fonts["bold"],
                     width=2).pack(side="left", padx=(0, 8))
        ttk.Label(self.head, text=title, style="CardTitle.TLabel").pack(side="left")
        self.body = ttk.Frame(self)
        self.body.pack(fill="both", expand=True, padx=14, pady=(8, 12))


class StatTile(tk.Frame):
    def __init__(self, parent: tk.Misc, caption: str, colour: str, soft: str, fonts: dict) -> None:
        super().__init__(parent, bg=soft, padx=14, pady=6)
        tk.Frame(self, bg=colour, width=4).pack(side="left", fill="y", padx=(0, 10))
        inner = tk.Frame(self, bg=soft)
        inner.pack(side="left", fill="both", expand=True)
        self.value = tk.Label(inner, text="0", bg=soft, fg=colour, font=fonts["big"], anchor="w")
        self.value.pack(fill="x")
        tk.Label(inner, text=caption, bg=soft, fg=MUTED, font=fonts["small"], anchor="w").pack(fill="x")

    def set(self, text: str) -> None:
        self.value.configure(text=text)


class App:
    COLUMNS = (("name", "File", 330), ("size", "Size", 90), ("progress", "Progress", 90),
               ("speed", "Speed", 100), ("status", "Status", 280))

    def __init__(self, root: tk.Tk, default_dest: str) -> None:
        self.root = root
        self.events: queue.Queue[Event | Summary] = queue.Queue()
        self.downloader: Downloader | None = None
        self.worker: threading.Thread | None = None
        self.rows: dict[object, str] = {}              # local path or (link, name) -> tree item
        self.row_paths: dict[str, str] = {}            # tree item -> local path
        self.active: dict[str, Event] = {}             # tree item -> last progress event
        self.total_files = 0
        self.finished_files = 0
        self.counts = {"done": 0, "skipped": 0, "failed": 0}
        self.started_at = 0.0
        self.grown_for_options = 0   # px added to the window height by opening Options

        self.fonts = setup_style(root)
        root.title("Downloader4All")
        self.icon = app_icon()
        root.iconphoto(True, self.icon)
        root.minsize(820, 640)
        settings = self._load_settings()
        height = min(900, root.winfo_screenheight() - 90)
        root.geometry(settings.get("geometry", f"1060x{height}"))

        self.dest = tk.StringVar(value=settings.get("dest", default_dest))
        self.workers = tk.IntVar(value=settings.get("workers", 3))
        self.connections = tk.IntVar(value=settings.get("connections", 4))
        self.retries = tk.IntVar(value=settings.get("retries", 5))
        self.rate_limit = tk.StringVar(value=settings.get("rate_limit", ""))
        self.include = tk.StringVar(value=settings.get("include", ""))
        self.ignore = tk.StringVar(value=settings.get("ignore", ""))
        self.site_folders = tk.BooleanVar(value=settings.get("site_folders", True))
        self.link_folders = tk.BooleanVar(value=settings.get("link_folders", True))
        self.show_options = settings.get("show_options", False)
        # Secrets are not saved to disk; the gofile token still defaults to $GF_TOKEN.
        self.password = tk.StringVar()
        self.gofile_token = tk.StringVar(value=os.environ.get("GF_TOKEN", ""))
        self.status = tk.StringVar(value="Ready. Paste links above and press Start.")
        self.percent = tk.StringVar(value="")
        self.options_summary = tk.StringVar()

        self._build()
        for var in (self.workers, self.connections, self.retries, self.rate_limit, self.include,
                    self.ignore, self.site_folders, self.link_folders):
            var.trace_add("write", lambda *_: self._update_options_summary())
        self._update_options_summary()
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.after(POLL_MS, self._poll)

    # ------------------------------------------------------------------ layout

    def _build(self) -> None:
        f = self.fonts
        self._build_header()
        self._build_status_bar()

        page = ttk.Frame(self.root, style="Page.TFrame", padding=(16, 12, 16, 12))
        page.pack(fill="both", expand=True)
        page.columnconfigure(0, weight=1)
        page.rowconfigure(4, weight=1)

        self._build_links(page).grid(row=0, column=0, sticky="nsew")
        self._build_save(page).grid(row=1, column=0, sticky="ew", pady=(12, 0))

        # Start / Stop + progress
        run = ttk.Frame(page, style="Page.TFrame")
        run.grid(row=2, column=0, sticky="ew", pady=(14, 0))
        run.columnconfigure(2, weight=1)
        self.start_button = ttk.Button(run, text="▶  Start download", style="Start.TButton",
                                       command=self._start, cursor="hand2")
        self.start_button.grid(row=0, column=0)
        self.stop_button = ttk.Button(run, text="■  Stop", style="Stop.TButton", command=self._stop,
                                      state="disabled", cursor="hand2")
        self.stop_button.grid(row=0, column=1, padx=(8, 0))
        self.progress = ttk.Progressbar(run, mode="determinate", style="Main.Horizontal.TProgressbar")
        self.progress.grid(row=0, column=2, sticky="ew", padx=(16, 10))
        self.percent_label = tk.Label(run, textvariable=self.percent, bg=BG, fg=ACCENT, font=f["big"],
                                      width=5, anchor="e")
        self.percent_label.grid(row=0, column=3)

        # Stats
        stats = ttk.Frame(page, style="Page.TFrame")
        stats.grid(row=3, column=0, sticky="ew", pady=(12, 0))
        self.tiles = {
            "done": StatTile(stats, "Downloaded", GREEN, GREEN_SOFT, f),
            "skipped": StatTile(stats, "Already there / skipped", MUTED, "#e6e9f1", f),
            "failed": StatTile(stats, "Failed", RED, RED_SOFT, f),
            "speed": StatTile(stats, "Speed", ACCENT, ACCENT_SOFT, f),
        }
        for i, tile in enumerate(self.tiles.values()):
            stats.columnconfigure(i, weight=1, uniform="tiles")
            tile.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 10, 0))
        self.tiles["speed"].set("–")

        self._build_tabs(page).grid(row=4, column=0, sticky="nsew", pady=(12, 0))

    def _build_status_bar(self) -> None:
        f = self.fonts
        bar = tk.Frame(self.root, bg="#e1e5f0")
        bar.pack(fill="x", side="bottom")
        self.status_dot = tk.Label(bar, text="●", bg="#e1e5f0", fg=MUTED, font=f["base"])
        self.status_dot.pack(side="left", padx=(16, 4), pady=5)
        tk.Label(bar, textvariable=self.status, bg="#e1e5f0", fg=TEXT, font=f["small"],
                 anchor="w").pack(side="left", fill="x", expand=True)
        tk.Label(bar, text=f"v{__version__}", bg="#e1e5f0", fg=MUTED,
                 font=f["small"]).pack(side="right", padx=16)

    def _build_header(self) -> None:
        f = self.fonts
        header = tk.Canvas(self.root, height=78, highlightthickness=0, bg=ACCENT)
        header.pack(fill="x")

        def draw(_event: tk.Event | None = None) -> None:
            header.delete("all")
            width = max(header.winfo_width(), 1)
            # left-to-right gradient ACCENT -> HEADER_2
            a = [int(ACCENT[i:i + 2], 16) for i in (1, 3, 5)]
            b = [int(HEADER_2[i:i + 2], 16) for i in (1, 3, 5)]
            steps = 64
            for s in range(steps):
                t = s / (steps - 1)
                colour = "#%02x%02x%02x" % tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))  # noqa: UP031
                x0 = width * s / steps
                header.create_rectangle(x0, 0, width * (s + 1) / steps + 1, 78, fill=colour, width=0)
            header.create_image(22, 39, image=self.icon, anchor="w")
            header.create_text(66, 28, text="Downloader4All", fill="#ffffff", font=f["title"], anchor="w")
            header.create_text(67, 55, text=SITES, fill="#e4dfff", font=f["base"], anchor="w")
            header.create_text(width - 20, 39, text="Paste · Start · Done", fill="#d9d3ff",
                               font=f["bold"], anchor="e")

        header.bind("<Configure>", draw)

    def _build_links(self, parent: tk.Misc) -> Card:
        card = Card(parent, "Links", self.fonts, step="1")
        tools = ttk.Frame(card.head)
        tools.pack(side="right")
        ttk.Button(tools, text="Paste", style="Soft.TButton", command=self._paste,
                   cursor="hand2").pack(side="left")
        ttk.Button(tools, text="Load .txt…", command=self._load_file, cursor="hand2").pack(side="left", padx=6)
        ttk.Button(tools, text="Clear", command=self._clear_links, cursor="hand2").pack(side="left")

        body = card.body
        body.columnconfigure(0, weight=1)
        box = tk.Frame(body, bg="#fbfbfe", highlightthickness=1, highlightbackground=BORDER,
                       highlightcolor=ACCENT)
        box.grid(row=0, column=0, sticky="nsew")
        self.links_text = ScrolledText(box, height=4, wrap="none", undo=True, font=self.fonts["mono"],
                                       relief="flat", borderwidth=0, bg="#fbfbfe", fg=TEXT,
                                       insertbackground=ACCENT, selectbackground=ACCENT_SOFT,
                                       selectforeground=TEXT, padx=8, pady=6)
        self.links_text.pack(fill="both", expand=True)
        self.links_box = box
        self.links_text.bind("<FocusIn>", lambda _e: box.configure(highlightbackground=ACCENT))
        self.links_text.bind("<FocusOut>", lambda _e: box.configure(highlightbackground=BORDER))
        self.hint = tk.Label(box, bg="#fbfbfe", fg="#a3a9b8", justify="left", anchor="nw",
                             font=self.fonts["mono"],
                             text="Paste links here, one per line, for example:\n"
                                  "https://gofile.io/d/abc123\n"
                                  "https://bunkr.si/a/xyz   mypassword   (password after a space)")
        self.hint.place(x=10, y=7)
        self.hint.bind("<Button-1>", lambda _e: self.links_text.focus_set())
        for sequence in ("<KeyRelease>", "<<Paste>>", "<FocusIn>", "<FocusOut>"):
            self.links_text.bind(sequence, lambda _e: self.root.after_idle(self._update_hint), add="+")
        ttk.Label(body, text=SUPPORTED, style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=(6, 0))
        return card

    def _build_save(self, parent: tk.Misc) -> Card:
        card = Card(parent, "Save to & options", self.fonts, step="2")
        body = card.body
        body.columnconfigure(0, weight=1)
        ttk.Entry(body, textvariable=self.dest).grid(row=0, column=0, sticky="ew")
        ttk.Button(body, text="Browse…", style="Soft.TButton", command=self._browse,
                   cursor="hand2").grid(row=0, column=1, padx=(8, 0))
        ttk.Button(body, text="Open folder", command=self._open_dest,
                   cursor="hand2").grid(row=0, column=2, padx=(6, 0))

        toggle_row = ttk.Frame(body)
        toggle_row.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self.options_toggle = ttk.Button(toggle_row, style="Link.TButton", command=self._toggle_options,
                                         cursor="hand2")
        self.options_toggle.pack(side="left")
        ttk.Label(toggle_row, textvariable=self.options_summary, style="Muted.TLabel").pack(side="left",
                                                                                          padx=(8, 0))

        self.options_frame = opts = ttk.Frame(body)
        for col in (1, 3, 5):
            opts.columnconfigure(col, weight=1)

        def label(row: int, col: int, text: str) -> None:
            ttk.Label(opts, text=text).grid(row=row, column=col, sticky="w",
                                            padx=(0 if col == 0 else 16, 6), pady=(6, 0))

        def spin(row: int, col: int, text: str, var: tk.IntVar, high: int, tip: str) -> None:
            label(row, col, text)
            box = ttk.Spinbox(opts, from_=1, to=high, textvariable=var, width=5)
            box.grid(row=row, column=col + 1, sticky="w", pady=(6, 0))
            Tooltip(box, tip)

        def entry(row: int, col: int, text: str, var: tk.StringVar, tip: str, *, show: str = "") -> None:
            label(row, col, text)
            box = ttk.Entry(opts, textvariable=var, show=show)
            box.grid(row=row, column=col + 1, sticky="ew", pady=(6, 0))
            Tooltip(box, tip)

        spin(0, 0, "Files at once", self.workers, 16, "Files downloaded at the same time")
        spin(0, 2, "Connections per file", self.connections, 16,
             "Connections per large file (64 MB+, servers that allow it); 1 turns it off")
        spin(0, 4, "Attempts per file", self.retries, 50, "How often a file is retried before it fails")
        entry(1, 0, "Speed limit (KB/s)", self.rate_limit, "Total speed limit; leave empty for unlimited")
        entry(1, 2, "Only names with", self.include, "Comma-separated; only files whose names contain one")
        entry(1, 4, "Skip names with", self.ignore, "Comma-separated; skip files whose names contain one")
        entry(2, 0, "Password", self.password, "For gofile/Koofr links without their own password", show="•")
        entry(2, 2, "gofile token", self.gofile_token, "Your own gofile account token (optional)", show="•")
        checks = ttk.Frame(opts)
        checks.grid(row=2, column=4, columnspan=2, sticky="w", padx=(16, 0), pady=(6, 0))
        ttk.Checkbutton(checks, text="  Folder per site", variable=self.site_folders).pack(side="left")
        ttk.Checkbutton(checks, text="  Folder per link", variable=self.link_folders).pack(side="left",
                                                                                          padx=(12, 0))
        self._apply_options_visibility()
        return card

    def _build_tabs(self, parent: tk.Misc) -> ttk.Notebook:
        tabs = self.tabs = ttk.Notebook(parent)
        files = tk.Frame(tabs, bg=CARD, highlightthickness=0)
        files.columnconfigure(0, weight=1)
        files.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(files, columns=[c[0] for c in self.COLUMNS], show="headings")
        for key, title, width in self.COLUMNS:
            self.tree.heading(key, text=title, anchor="w" if key in ("name", "status") else "e")
            anchor = "w" if key in ("name", "status") else "e"
            self.tree.column(key, width=width, anchor=anchor, stretch=key in ("name", "status"))
        scroll = ttk.Scrollbar(files, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        self.tree.tag_configure("active", background=BLUE_SOFT, foreground=TEXT)
        self.tree.tag_configure("retry", background=AMBER_SOFT, foreground=AMBER)
        self.tree.tag_configure("done", background=GREEN_SOFT, foreground=GREEN_DARK)
        self.tree.tag_configure("failed", background=RED_SOFT, foreground=RED_DARK)
        self.tree.tag_configure("skipped", background=GREY_SOFT, foreground=MUTED)
        self.tree.bind("<Double-1>", self._open_row)
        self.empty = tk.Label(files, bg=CARD, fg="#a3a9b8", font=self.fonts["card"],
                              text="No downloads yet  ·  paste links above and press Start download")
        self._show_empty()
        tabs.add(files, text="  Files  ")

        self.log = ScrolledText(tabs, height=8, state="disabled", font=self.fonts["mono_small"],
                                bg=LOG_BG, fg=LOG_FG, relief="flat", borderwidth=0, padx=10, pady=8,
                                insertbackground=LOG_FG, selectbackground="#3b3f63")
        self.log.tag_configure("error", foreground="#ff8a8f")
        self.log.tag_configure("head", foreground="#b7adff", font=(self.fonts["mono_small"][0], 9, "bold"))
        self.log.tag_configure("done", foreground="#6ee7a4")
        self.log.tag_configure("warn", foreground="#fcd27b")
        self.log.tag_configure("muted", foreground="#8c93a8")
        tabs.add(self.log, text="  Log  ")
        return tabs

    # ----------------------------------------------------------- small helpers

    def _show_empty(self) -> None:
        self.empty.place(relx=0.5, y=70, anchor="n")

    def _update_hint(self) -> None:
        empty = not self.links_text.get("1.0", "end-1c").strip()
        if empty:
            self.hint.place(x=10, y=7)
        else:
            self.hint.place_forget()

    def _toggle_options(self) -> None:
        self.show_options = not self.show_options
        self._apply_options_visibility()

    def _apply_options_visibility(self) -> None:
        resize = hasattr(self, "tabs")  # not while the window is being built
        if self.show_options:
            if resize:
                self.root.update_idletasks()
                table_before = self.tabs.winfo_height()
            self.options_frame.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(2, 0))
            self.options_toggle.configure(text="⚙  Options  ▴")
            if resize:
                self.root.update_idletasks()
                table_after = table_before - self.options_frame.winfo_reqheight() - 2
                self._resize_for_options(MIN_TABLE_HEIGHT - table_after)
        else:
            self.options_frame.grid_remove()
            self.options_toggle.configure(text="⚙  Options  ▾")
            if resize and self.grown_for_options:
                self._resize_for_options(-self.grown_for_options)

    def _resize_for_options(self, change: int) -> None:
        """Opening Options must not squeeze the file list away, so the window grows (if the
        screen has room) by what the list would lose; closing Options gives exactly that back.
        """
        match = re.fullmatch(r"(\d+)x(\d+)([+-]-?\d+)\+(-?\d+)", self.root.geometry())
        if match is None or self.root.state() == "zoomed":
            self.grown_for_options = 0
            return
        width, height, x, y = int(match[1]), int(match[2]), match[3], int(match[4])
        if change > 0:
            room = self.root.winfo_screenheight() - 60 - (y + height)
            lift = max(0, min(change - max(0, room), y))  # move up if the bottom is out of room
            change = min(change, max(0, room) + lift)
            y -= lift
            self.grown_for_options = max(0, change)
        else:
            self.grown_for_options = 0
        if change:
            # Position is written back exactly as Tk reported it, so the window doesn't drift.
            self.root.geometry(f"{width}x{height + change}{x}+{y}")

    def _update_options_summary(self) -> None:
        def get(var: tk.Variable, default: object) -> object:
            try:
                return var.get()
            except (ValueError, tk.TclError):
                return default

        parts = [f"{get(self.workers, '?')} files at once", f"{get(self.connections, '?')} connections",
                 f"{get(self.retries, '?')} attempts"]
        rate = str(get(self.rate_limit, "")).strip()
        parts.append(f"limit {rate} KB/s" if rate else "no speed limit")
        if str(get(self.include, "")).strip():
            parts.append("name filter on")
        if str(get(self.ignore, "")).strip():
            parts.append("skip filter on")
        self.options_summary.set("  ·  ".join(parts))

    def _set_state(self, colour: str, text: str) -> None:
        self.status_dot.configure(fg=colour)
        self.status.set(text)

    # ----------------------------------------------------------------- actions

    def _paste(self) -> None:
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            return
        current = self.links_text.get("1.0", "end-1c")
        if current and not current.endswith("\n"):
            text = "\n" + text
        self.links_text.insert("end", text.strip() + "\n")
        self._update_hint()

    def _clear_links(self) -> None:
        self.links_text.delete("1.0", "end")
        self._update_hint()

    def _load_file(self) -> None:
        name = filedialog.askopenfilename(title="Load links",
                                          filetypes=[("Text files", "*.txt"), ("All files", "*.*")])
        if name:
            self.links_text.delete("1.0", "end")
            self.links_text.insert("1.0", Path(name).read_text(encoding="utf-8-sig"))
            self._update_hint()

    def _browse(self) -> None:
        folder = filedialog.askdirectory(initialdir=self.dest.get() or None, title="Save downloads to")
        if folder:
            self.dest.set(str(Path(folder)))

    def _open_dest(self) -> None:
        folder = Path(self.dest.get() or ".")
        folder.mkdir(parents=True, exist_ok=True)
        open_path(folder)

    def _open_row(self, _event: tk.Event) -> None:
        item = self.tree.focus()
        path = self.row_paths.get(item)
        if path:
            folder = Path(path).parent
            if folder.is_dir():
                open_path(folder)

    def _options(self) -> Options | None:
        try:
            rate = float(self.rate_limit.get()) if self.rate_limit.get().strip() else None
            workers, connections, retries = self.workers.get(), self.connections.get(), self.retries.get()
        except (ValueError, tk.TclError):
            messagebox.showerror("Downloader4All", "The numbers in Options must be whole numbers "
                                                   "(speed limit: a number or empty).")
            return None
        if not self.dest.get().strip():
            messagebox.showerror("Downloader4All", "Choose a folder to save to.")
            return None
        return Options(
            dest=self.dest.get().strip(), workers=max(1, workers), connections=max(1, connections),
            retries=max(1, retries), rate_limit_kbps=rate if rate and rate > 0 else None,
            include=split_words(self.include.get()), ignore=split_words(self.ignore.get()),
            site_folders=self.site_folders.get(), link_folders=self.link_folders.get(),
            password=self.password.get() or None, gofile_token=self.gofile_token.get().strip() or None,
        )

    def _start(self) -> None:
        links = parse_link_lines(self.links_text.get("1.0", "end"))
        if not links:
            messagebox.showinfo("Downloader4All", "Paste at least one link first.")
            return
        options = self._options()
        if options is None:
            return
        self._save_settings()

        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        self.row_paths.clear()
        self.active.clear()
        self.total_files = self.finished_files = 0
        self.counts = {"done": 0, "skipped": 0, "failed": 0}
        self._update_tiles()
        self.empty.place_forget()
        self.progress.configure(value=0, maximum=1, style="Main.Horizontal.TProgressbar")
        self.percent_label.configure(fg=ACCENT)
        self.percent.set("0%")
        self._log(f"Started {time.strftime('%H:%M:%S')} - {len(links)} link(s) -> {options.dest}", "head")

        self.downloader = Downloader(options, on_event=self.events.put)
        self.started_at = time.monotonic()
        downloader = self.downloader

        def work() -> None:
            try:
                summary = downloader.download(links)
            except Exception as exc:  # noqa: BLE001 -- shown in the window instead of lost
                summary = Summary()
                self.events.put(Event("link_failed", message=f"unexpected error: {exc}"))
            self.events.put(summary)

        self.worker = threading.Thread(target=work, name="d4a-download", daemon=True)
        self.worker.start()
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self._set_state(ACCENT, "Reading links…")

    def _stop(self) -> None:
        if self.downloader is not None:
            self.downloader.cancel()
            self.stop_button.configure(state="disabled")
            self._set_state(AMBER, "Stopping… partial files are kept; press Start again to resume.")

    def _on_close(self) -> None:
        if self.worker is not None and self.worker.is_alive():
            if not messagebox.askyesno("Downloader4All",
                                       "Downloads are running. Stop them and close?\n"
                                       "Partial files are kept; starting the same links again resumes."):
                return
            if self.downloader is not None:
                self.downloader.cancel()
            self.worker.join(timeout=5)
        self._save_settings()
        self.root.destroy()

    # ------------------------------------------------------------------ events

    def _poll(self) -> None:
        try:
            for _ in range(2000):  # bounded so a flood of progress events can't freeze the window
                item = self.events.get_nowait()
                if isinstance(item, Summary):
                    self._finished(item)
                else:
                    self._handle(item)
        except queue.Empty:
            pass
        self._refresh_progress()
        self.root.after(POLL_MS, self._poll)

    def _row(self, event: Event) -> str:
        # Rows are keyed by local path (unique even for same-named files in sub-folders);
        # retry/failure events without a path fall back to the latest row with that name.
        by_name = (event.link, event.file)
        item = self.rows.get(event.path) if event.path else self.rows.get(by_name)
        if item is None:
            item = self.tree.insert("", "end", values=(event.file, "", "", "", "Waiting"))
            self.tree.see(item)
        if event.path:
            self.rows[event.path] = item
            self.row_paths[item] = event.path
        self.rows[by_name] = item
        return item

    def _set(self, item: str, **values: str) -> None:
        for column, value in values.items():
            self.tree.set(item, column, value)

    def _handle(self, event: Event) -> None:  # noqa: C901, PLR0912, PLR0915
        kind = event.kind
        if kind == "file_progress":
            item = self._row(event)
            if item not in self.active:
                self.tree.item(item, tags=("active",))
            self.active[item] = event
            return
        if kind == "link_started":
            self._log(f"\n>> {event.link}", "head")
        elif kind == "link_listed":
            self.total_files += event.count
            self._log(f"   {event.count} file(s) -> {event.path}", "muted")
        elif kind == "link_failed":
            self.counts["failed"] += 1
            self._log(f"   [FAIL] {event.message}", "error")
        elif kind == "warning":
            self.counts["failed"] += 1
            self._log(f"   [warn] {event.message}", "warn")
        elif kind == "file_started":
            item = self._row(event)
            self._set(item, size=human(event.total) if event.total else "?", status="⬇  Downloading")
            self.tree.item(item, tags=("active",))
        elif kind == "file_retry":
            item = self._row(event)
            self._set(item, status=f"↻  Retrying: {event.message}")
            self.tree.item(item, tags=("retry",))
            self._log(f"   [retry] {event.file}: {event.message}", "warn")
        elif kind in ("file_done", "file_skipped", "file_failed"):
            item = self._row(event)
            self.active.pop(item, None)
            self.finished_files += 1
            if kind == "file_done":
                self.counts["done"] += 1
                self._set(item, size=human(event.total or 0), progress="100%", speed="", status="✔  Done")
                self.tree.item(item, tags=("done",))
                self._log(f"   [done] {event.file} ({human(event.total or 0)})", "done")
            elif kind == "file_skipped":
                self.counts["skipped"] += 1
                self._set(item, speed="", status=f"↷  Skipped: {event.message}")
                self.tree.item(item, tags=("skipped",))
                self._log(f"   [skip] {event.file}: {event.message}", "muted")
            else:
                self.counts["failed"] += 1
                self._set(item, speed="", status=f"✖  Failed: {event.message}")
                self.tree.item(item, tags=("failed",))
                self._log(f"   [FAIL] {event.file}: {event.message}", "error")
        self._update_tiles()

    def _update_tiles(self) -> None:
        for key in ("done", "skipped", "failed"):
            self.tiles[key].set(str(self.counts[key]))

    def _refresh_progress(self) -> None:
        for item, event in self.active.items():
            percent = f"{event.done / event.total * 100:.0f}%" if event.total else human(event.done)
            self._set(item, progress=percent, speed=f"{human(event.speed)}/s",
                      size=human(event.total) if event.total else "?")
        if self.worker is None or not self.worker.is_alive():
            return
        partial = sum(e.done / e.total for e in self.active.values() if e.total)
        total = max(1, self.total_files)
        value = self.finished_files + partial
        self.progress.configure(maximum=total, value=value)
        if self.total_files:
            self.percent.set(f"{value / total * 100:.0f}%")
        speed = sum(e.speed for e in self.active.values())
        self.tiles["speed"].set(f"{human(speed)}/s" if self.active else "–")
        if self.downloader is not None and self.downloader.cancelled:
            return
        elapsed = time.monotonic() - self.started_at
        self._set_state(ACCENT, f"Downloading…  {self.finished_files} of {self.total_files} file(s) "
                                f"finished  ·  {len(self.active)} active  ·  {elapsed:.0f}s")

    def _finished(self, summary: Summary) -> None:
        self.active.clear()
        self._refresh_progress()
        elapsed = time.monotonic() - self.started_at
        text = (f"Finished in {elapsed:.0f}s: {len(summary.downloaded)} downloaded, "
                f"{len(summary.skipped)} skipped, {len(summary.failed)} failed")
        if summary.cancelled:
            text = text.replace("Finished", "Stopped after") + "  -  press Start again to resume"
            colour, bar = AMBER, "Fail.Horizontal.TProgressbar"
        elif summary.failed:
            colour, bar = RED, "Fail.Horizontal.TProgressbar"
        else:
            colour, bar = GREEN, "Done.Horizontal.TProgressbar"
        self._set_state(colour, text)
        total = max(1, self.total_files)
        self.progress.configure(maximum=total, value=self.finished_files, style=bar)
        self.percent_label.configure(fg=colour)
        self.percent.set(f"{self.finished_files / total * 100:.0f}%" if self.total_files else "")
        self.tiles["speed"].set("–")
        self.counts["failed"] = len(summary.failed)
        self._update_tiles()
        self._log(f"\n{text}", "head")
        for failure in summary.failed:
            target = f"{failure.file}: " if failure.file else ""
            self._log(f"  - {failure.link}\n    {target}{failure.message}", "error")
        if not self.tree.get_children():
            self._show_empty()
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self.worker = None
        self.downloader = None
        if summary.failed and not summary.cancelled:
            self.root.bell()

    def _log(self, text: str, tag: str | None = None) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n", tag or ())
        self.log.see("end")
        self.log.configure(state="disabled")

    # ---------------------------------------------------------------- settings

    @staticmethod
    def _load_settings() -> dict:
        try:
            return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_settings(self) -> None:
        def number(var: tk.IntVar, default: int) -> int:
            try:
                return int(var.get())
            except (ValueError, tk.TclError):
                return default

        data = {
            "geometry": self.root.geometry(), "dest": self.dest.get(),
            "workers": number(self.workers, 3), "connections": number(self.connections, 4),
            "retries": number(self.retries, 5), "rate_limit": self.rate_limit.get(),
            "include": self.include.get(), "ignore": self.ignore.get(),
            "site_folders": self.site_folders.get(), "link_folders": self.link_folders.get(),
            "show_options": self.show_options,
        }
        try:
            SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
            SETTINGS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except OSError:
            pass


class Tooltip:
    """Small hover hint for a widget."""

    def __init__(self, widget: tk.Widget, text: str) -> None:
        self.widget, self.text = widget, text
        self.tip: tk.Toplevel | None = None
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")

    def _show(self, _event: tk.Event) -> None:
        x = self.widget.winfo_rootx() + 10
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        self.tip.wm_geometry(f"+{x}+{y}")
        tk.Label(self.tip, text=self.text, background=TEXT, foreground="#ffffff",
                 padx=8, pady=4).pack()

    def _hide(self, _event: tk.Event) -> None:
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="downloader4all.gui", description="Downloader4All window")
    # The .exe can be started from anywhere (desktop, Downloads...), so it saves to the
    # user's Downloads folder; from the source tree, d4a-gui.cmd passes <project>\downloads.
    frozen = getattr(sys, "frozen", False)
    default = Path.home() / "Downloads" / "Downloader4All" if frozen else Path("downloads").resolve()
    parser.add_argument("-o", "--output", default=str(default),
                        help="folder used until you pick another one in the window")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # type: ignore[attr-defined]  # sharp text
            # own taskbar button/icon instead of Python's
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Downloader4All.GUI")  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            pass

    root = tk.Tk()
    App(root, args.output)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
