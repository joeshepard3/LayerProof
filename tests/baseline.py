"""Print key numbers for every sample (analysis and balanced optimize) as JSON.

Usage: python tests/baseline.py > before.json ; ...change code... ; python tests/baseline.py > after.json
"""
import json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from layerproof import analysis as an, optimize as op

HERE = os.path.join(os.path.dirname(__file__), "..", "samples")
NAMES = [n for n in sorted(os.listdir(HERE)) if n.endswith(".gcode") and ".optimized" not in n]
out = {}
for n in (sys.argv[1:] or NAMES):
    a = an.analyze(os.path.join(HERE, n), an.Options())
    s = a.summary
    o = op.optimize(a, op.OptimizeOptions(mode="balanced"), an.Options())
    b = o["after"].summary
    out[n] = dict(score=round(s["score"], 3), thermal=round(s["thermal_score"], 3), time_s=round(s["time_s"], 1),
                  cold=round(s["cold_pct"], 3), hot=round(s["hot_pct"], 3), bond=round(s["bond_mean"], 4),
                  warp=round(s["warp_index"], 4), grams=round(s["grams"], 2), findings=[i["title"] for i in a.issues],
                  opt_time_s=round(b["time_s"], 1), opt_thermal=round(b["thermal_score"], 3))
print(json.dumps(out, indent=1))
