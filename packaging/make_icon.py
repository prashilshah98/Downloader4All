"""Write packaging/downloader4all.ico from the same drawing the window uses (no image files).

ICO entries may hold PNG data, and Tk can write PNGs, so this needs nothing extra.
"""

from __future__ import annotations

import struct
import sys
import tempfile
import tkinter as tk
from pathlib import Path

from downloader4all.gui import app_icon

SIZES = (16, 24, 32, 48, 64, 128, 256)


def main(out: Path) -> None:
    root = tk.Tk()
    root.withdraw()
    images = []
    with tempfile.TemporaryDirectory() as tmp:
        for size in SIZES:
            png = Path(tmp) / f"{size}.png"
            app_icon(size).write(str(png), format="png")
            images.append((size, png.read_bytes()))
    root.destroy()

    header = struct.pack("<HHH", 0, 1, len(images))
    offset = len(header) + 16 * len(images)
    entries, blobs = b"", b""
    for size, data in images:
        dim = 0 if size >= 256 else size  # 0 means 256 in the ICO format
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset + len(blobs))
        blobs += data
    out.write_bytes(header + entries + blobs)
    print(f"wrote {out}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
