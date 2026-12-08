"""Slice watcher: check every Bambu Studio slice, even when the hook did not run.

Bambu Studio writes each sliced plate to its temp folder, for example
    %TEMP%\\bamboo_model\\Tue_Dec_08\\14_28_07#29740#43\\Metadata\\.29740.0.gcode
and runs post-processing scripts only from the process preset.  A project
downloaded from MakerWorld brings its own preset, which has no LayerProof hook.

This watcher polls that folder.  When a slice finishes and its settings block
shows no LayerProof hook, it copies the file and opens the LayerProof window on
the copy (check only).  The slicer's own file is never changed: Bambu Studio has
already loaded it, so an optimized file cannot be swapped in from here.  The
window names the "- LayerProof" preset to switch to for that.
"""
from __future__ import annotations

import glob
import os
import shutil
import socket
import subprocess
import sys
import time

POLL_S = 2.0
STABLE_S = 3.0          # file unchanged this long = slicing finished
HEADER_BYTES = 512_000  # Bambu's settings block sits near the top of the file
KEEP_COPIES = 10
LOCK_PORT = 47651       # one watcher per user session


def temp_roots():
    t = os.environ.get("TEMP") or os.environ.get("TMP") or os.path.join(
        os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "Temp")
    return [os.path.join(t, "bamboo_model")]


def find_slices(roots=None):
    out = []
    for r in roots or temp_roots():
        out += glob.glob(os.path.join(r, "*", "*", "Metadata", ".*.gcode"))
    return out


def read_settings(path):
    """Selected '; key = value' lines from the top of a Bambu G-code file."""
    want = {"post_process", "print_settings_id", "printer_settings_id"}
    found = {}
    try:
        with open(path, "rb") as fh:
            head = fh.read(HEADER_BYTES).decode("utf-8", "replace")
    except OSError:
        return found
    for line in head.splitlines():
        if line.startswith("; ") and " = " in line:
            k, _, v = line[2:].partition(" = ")
            if k in want and k not in found:
                found[k] = v.strip()
    return found


def hooked(settings) -> bool:
    return "layerproof" in settings.get("post_process", "").lower()


def suggested_preset(settings, bambu_root=None):
    """The '- LayerProof' preset to switch to, if one exists for this slice's process preset."""
    from .slicer_setup import SUFFIX, bambu_dir
    name = settings.get("print_settings_id", "")
    if not name:
        return None
    if name.endswith(SUFFIX):
        return name
    target = name + SUFFIX
    root = bambu_root or bambu_dir()
    if glob.glob(os.path.join(root, "user", "*", "process", glob.escape(target) + ".json")):
        return target
    return None


def hint_text(settings, bambu_root=None):
    sug = suggested_preset(settings, bambu_root)
    used = settings.get("print_settings_id") or "this project's preset"
    if sug:
        return (f'Checked automatically: "{used}" has no LayerProof hook. '
                f'For the optimized file, pick "{sug}" in Process and slice again.')
    return (f'Checked automatically: "{used}" has no LayerProof hook. '
            'For the optimized file, pick a process preset ending in "- LayerProof" and slice again.')


def _data_dir():
    from .desktop import data_dir
    return data_dir()


def _copy_for_check(src):
    d = os.path.join(_data_dir(), "watch")
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, os.path.basename(src))    # keeps the '.29740.0.gcode' form: readable name logic
    shutil.copyfile(src, dst)
    olds = sorted(glob.glob(os.path.join(d, ".*.gcode")), key=os.path.getmtime)
    for p in olds[:-KEEP_COPIES]:
        try:
            os.remove(p)
        except OSError:
            pass
    return dst


def _self_cmd():
    if getattr(sys, "frozen", False):
        return [os.path.join(os.path.dirname(sys.executable), "LayerProof.exe")]
    return [sys.executable, "-m", "layerproof"]


def launch_check(copy, hint):
    flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
    cwd = None if getattr(sys, "frozen", False) else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return subprocess.Popen(_self_cmd() + ["post", "--analyze-only", "--hint", hint, copy],
                            creationflags=flags, close_fds=True, cwd=cwd)


class Watcher:
    def __init__(self, roots=None, on_slice=None, log=print, bambu_root=None):
        self.roots = roots
        self.log = log
        self.bambu_root = bambu_root
        self.on_slice = on_slice or self._default_on_slice
        self.seen = {}        # path -> (mtime, size) already handled
        self.pending = {}     # path -> (mtime, size, first_seen)

    def _sig(self, p):
        try:
            st = os.stat(p)
            return st.st_mtime, st.st_size
        except OSError:
            return None

    def prime(self):
        """Mark slices that already exist as handled, so start-up does not reopen old ones."""
        for p in find_slices(self.roots):
            s = self._sig(p)
            if s:
                self.seen[p] = s

    def step(self, now=None):
        now = time.time() if now is None else now
        handled = []
        for p in find_slices(self.roots):
            s = self._sig(p)
            if not s or self.seen.get(p) == s:
                continue
            prev = self.pending.get(p)
            if not prev or prev[:2] != s:
                self.pending[p] = (*s, now)
                continue
            if now - prev[2] < STABLE_S:
                continue
            del self.pending[p]
            self.seen[p] = s
            settings = read_settings(p)
            if hooked(settings):
                self.log(f"hook ran: {p}")
                continue
            handled.append(p)
            try:
                self.on_slice(p, settings)
            except Exception as exc:  # keep watching whatever happens
                self.log(f"could not check {p}: {exc}")
        for p in list(self.pending):
            if not os.path.exists(p):
                del self.pending[p]
        return handled

    def _default_on_slice(self, p, settings):
        copy = _copy_for_check(p)
        self.log(f"checking unhooked slice: {p}")
        launch_check(copy, hint_text(settings, self.bambu_root))

    def run(self):
        self.prime()
        self.log("LayerProof slice watcher running.")
        while True:
            self.step()
            time.sleep(POLL_S)


def run(log=print) -> int:
    lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        lock.bind(("127.0.0.1", LOCK_PORT))
    except OSError:
        log("LayerProof slice watcher is already running.")
        return 0
    Watcher(log=log).run()
    return 0
