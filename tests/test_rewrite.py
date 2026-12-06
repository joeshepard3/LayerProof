"""Safety test: an optimized file must have identical toolpaths and extrusion.

Usage: python tests/test_rewrite.py original.gcode optimized.gcode
Checks every motion segment: X, Y, Z and E identical; only feedrate (and part-fan
and M73 progress lines) may differ. Also checks that no sped-up extrusion move
exceeds the volumetric flow limit used by the optimizer.
"""
import math, sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import numpy as np
from layerproof import gcode as gc, analysis as an

a, b = gc.parse(sys.argv[1]), gc.parse(sys.argv[2])
ok = True
def check(name, cond):
    global ok
    print(("PASS " if cond else "FAIL ") + name)
    ok &= bool(cond)
check("same segment count", len(a.x0) == len(b.x0))
for k in ("x0", "y0", "x1", "y1", "z", "e"):
    check(f"identical {k}", np.allclose(getattr(a, k), getattr(b, k), atol=1e-6))
check("same layer count", a.n_layers == b.n_layers)
changed = np.abs(a.f - b.f) > 1e-4 * a.f
print(f"info: {changed.sum()} of {len(a.f)} segments changed speed "
      f"({100*changed.mean():.1f}%), faster {np.sum(b.f > a.f * 1.0001)}, slower {np.sum(b.f < a.f * 0.9999)}")
_, _, _, ext = an.detect_settings(b, an.Options())
area = math.pi * (ext["fil_dia"] / 2) ** 2
L = np.hypot(b.x1 - b.x0, b.y1 - b.y0)
faster = (b.f > a.f * 1.0001) & (b.e > 0) & (L > 0)
flow = b.e[faster] * area / L[faster] * b.f[faster]
check("sped-up moves within flow limit", (flow <= ext["flow_limit"] * 1.001).all() if faster.any() else True)
fids = {gc.FEATURE_ID[n] for n in ("Outer wall", "Top surface", "Bottom surface", "Bridge", "Overhang wall")}
check("no cosmetic feature sped up", not np.any(faster & np.isin(b.feature, list(fids))))
print("ALL PASS" if ok else "FAILURES")
sys.exit(0 if ok else 1)
