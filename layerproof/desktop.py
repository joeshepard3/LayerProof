"""Native-feeling windows without extra dependencies.

LayerProof's interface is HTML served from 127.0.0.1. On Windows we show it in a
Microsoft Edge "app mode" window: no address bar or tabs, its own taskbar entry,
sized like an app. Edge ships with every copy of Windows 10 and 11. A separate
Edge profile under %LOCALAPPDATA%\\LayerProof keeps it apart from the user's own
browsing. If Edge is missing we fall back to the default browser.

Also: the app icon, drawn in code so no image files have to ship.
"""
from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
import webbrowser
import zlib

import numpy as np


def data_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    d = os.path.join(base, "LayerProof")
    os.makedirs(d, exist_ok=True)
    return d


def find_edge() -> str | None:
    cands = []
    for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        root = os.environ.get(env)
        if root:
            cands.append(os.path.join(root, "Microsoft", "Edge", "Application", "msedge.exe"))
    for c in cands:
        if os.path.isfile(c):
            return c
    return shutil.which("msedge")


def open_window(url: str, width: int = 1180, height: int = 860, profile: str = "app", position=None):
    """Open url in an app-style window. Returns the Popen handle, or None on fallback."""
    edge = find_edge() if sys.platform == "win32" else None
    if edge:
        prof = os.path.join(data_dir(), "webview", profile)
        args = [edge, f"--app={url}", f"--window-size={width},{height}",
                f"--user-data-dir={prof}", "--no-first-run", "--no-default-browser-check",
                "--disable-features=msEdgeSidebarV2,msHubApps,msUndersideButton",
                "--disable-sync", "--no-service-autorun", "--hide-crash-restore-bubble",
                "--disable-session-crashed-bubble", "--disable-background-timer-throttling",
                "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows"]
        if position:
            args.append(f"--window-position={position[0]},{position[1]}")
        flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
        try:
            return subprocess.Popen(args, creationflags=flags, close_fds=True)
        except OSError:
            pass
    webbrowser.open(url)
    return None


# --------------------------------------------------------------------------- icon

def icon_rgba(size: int = 256) -> np.ndarray:
    """LayerProof mark: a blue rounded tile with a stack of print layers, the top one warm."""
    s = size
    y, x = np.mgrid[0:s, 0:s].astype(np.float32) + 0.5
    img = np.zeros((s, s, 4), np.float32)
    r = s * 0.22
    m = s * 0.04
    # rounded-rect mask with 1px anti-aliasing
    cx = np.clip(x, m + r, s - m - r)
    cy = np.clip(y, m + r, s - m - r)
    dist = np.hypot(x - cx, y - cy) - r
    a = np.clip(0.5 - dist, 0, 1)
    top = np.array([0.20, 0.55, 0.93])
    bot = np.array([0.10, 0.36, 0.75])
    t = (y / s)[..., None]
    img[..., :3] = top * (1 - t) + bot * t
    img[..., 3] = a
    # layers
    n = 5
    lh = s * 0.075
    gap = s * 0.045
    total = n * lh + (n - 1) * gap
    y0 = (s - total) / 2 + s * 0.02
    for i in range(n):
        yt = y0 + i * (lh + gap)
        half = s * (0.20 + 0.035 * i)
        col = np.array([1.0, 0.55, 0.35]) if i == 0 else np.array([1.0, 1.0, 1.0])
        rr = lh / 2
        cxx = np.clip(x, s / 2 - half + rr, s / 2 + half - rr)
        d2 = np.hypot(x - cxx, y - (yt + rr)) - rr
        aa = np.clip(0.5 - d2, 0, 1) * a
        img[..., :3] = img[..., :3] * (1 - aa[..., None]) + col * aa[..., None]
    return (np.clip(img, 0, 1) * 255).astype(np.uint8)


def png_bytes(rgba: np.ndarray) -> bytes:
    h, w = rgba.shape[:2]
    raw = b"".join(b"\x00" + rgba[i].tobytes() for i in range(h))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def ico_bytes(sizes=(256, 64, 48, 32, 16)) -> bytes:
    pngs = [png_bytes(icon_rgba(sz)) for sz in sizes]
    out = struct.pack("<HHH", 0, 1, len(pngs))
    off = 6 + 16 * len(pngs)
    for sz, p in zip(sizes, pngs):
        out += struct.pack("<BBBBHHII", sz % 256, sz % 256, 0, 0, 1, 32, len(p), off)
        off += len(p)
    return out + b"".join(pngs)


_FAVICON = None


def favicon_png() -> bytes:
    global _FAVICON
    if _FAVICON is None:
        _FAVICON = png_bytes(icon_rgba(64))
    return _FAVICON
