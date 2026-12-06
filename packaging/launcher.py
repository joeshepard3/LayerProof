"""Entry point for the packaged LayerProof.exe (windowed) and layerproof-cli.exe (console).

Double-click (no arguments): open the LayerProof app window.
With arguments: the normal command line, e.g.
    LayerProof.exe post --open        (slicer hook: shows the after-slice window)
    layerproof-cli.exe analyze part.gcode --open
"""
import multiprocessing
import os
import sys

from layerproof.cli import main


def _log_streams():
    """Windowed builds have no console: send output to a log file instead of nowhere."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "LayerProof")
    try:
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "layerproof.log")
        if os.path.isfile(p) and os.path.getsize(p) > 2_000_000:
            os.replace(p, p + ".old")
        fh = open(p, "a", encoding="utf-8", buffering=1)
    except OSError:
        fh = open(os.devnull, "w")
    if sys.stdout is None:
        sys.stdout = fh
    if sys.stderr is None:
        sys.stderr = fh


if __name__ == "__main__":
    multiprocessing.freeze_support()
    _log_streams()
    if len(sys.argv) == 1:
        sys.exit(main(["app"]))
    sys.exit(main(sys.argv[1:]))
