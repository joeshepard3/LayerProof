r"""Slicer post-processing hook.

Bambu Studio / OrcaSlicer / PrusaSlicer: Process > Others > Post-processing scripts:
    "C:\path\to\python.exe" "C:\path\to\LayerProof\lp_post.py";
The slicer appends the G-code path. LayerProof analyses it, optimises it in place
(balanced mode by default) and writes the report to ~/LayerProof Reports.
Set LAYERPROOF_MODE=analyze to only analyse, or speed / strength / quality.
Errors never block the slicer: the original file is left untouched on failure.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from layerproof.cli import main  # noqa: E402

mode = os.environ.get("LAYERPROOF_MODE", "balanced").lower()
args = ["post", sys.argv[-1]]
args += ["--analyze-only"] if mode == "analyze" else ["--mode", mode]
if os.environ.get("LAYERPROOF_OPEN", "1") == "1":
    args.append("--open")
sys.exit(main(args))
