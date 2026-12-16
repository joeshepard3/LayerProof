"""Support check: a slab over open air is flagged with settings; the supported copy is not.

Usage: python tests/test_support.py
"""
import os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
from layerproof import analysis as an
import make_overhang

d = tempfile.mkdtemp(prefix="lp-support-")
make_overhang.write(os.path.join(d, "o.gcode"), False)
make_overhang.write(os.path.join(d, "s.gcode"), True)
fails = 0


def check(name, ok, info=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({info})" if info and not ok else ""))
    fails += 0 if ok else 1


a = an.analyze(os.path.join(d, "o.gcode"))
need = [i for i in a.issues if i["category"] == "Needs support"]
check("unsupported slab is flagged", len(need) == 1, [i["title"] for i in a.issues])
if need:
    i = need[0]
    check("flag starts at the first slab layer (41)", i["layers"][0] == 40, i["layers"][:3])
    check("severity high (wide wing)", i["severity"] == "high", i["severity"])
    check("recommends tree support and build-plate-only", "Tree (auto)" in i["fix"] and "On build plate only: on" in i["fix"], i["fix"])
check("summary needs_support", a.summary["needs_support"] is True)
check("no support printed", a.summary["support_g"] == 0)

b = an.analyze(os.path.join(d, "s.gcode"))
check("supported copy has no mid-air finding", not any(i["category"] == "Needs support" for i in b.issues),
      [i["title"] for i in b.issues])
check("support grams counted", b.summary["support_g"] > 0.5, b.summary["support_g"])
check("support not marked unneeded", b.summary["support_unneeded"] is False)
check("support type read", b.summary["support_type"] == "tree(auto)", b.summary["support_type"])

# Independent support layer height: support-only layers between part layers
make_overhang.write_interleaved(os.path.join(d, "i.gcode"))
c = an.analyze(os.path.join(d, "i.gcode"))
part = [li for li, p in enumerate(c.pg.layer_part) if p]
check("interleaved: support-only layers are not part layers", len(part) == 30 and len(c.pg.layer_part) == 58,
      (len(part), len(c.pg.layer_part)))
check("interleaved: part layers read 0.2 mm thick", all(abs(c.pg.layer_h[li] - 0.2) < 1e-6 for li in part[1:]),
      [round(c.pg.layer_h[li], 3) for li in part[:6]])
check("interleaved: slicer heights kept", abs(min(c.pg.layer_h_slicer[li] for li in part[3:]) - 0.122) < 1e-3,
      [round(c.pg.layer_h_slicer[li], 3) for li in part[:6]])
check("interleaved: no mid-air finding", not any(i["category"] == "Needs support" for i in c.issues),
      [i["title"] for i in c.issues])
check("interleaved: no weak-bond finding on support-only layers",
      not any(i["category"] == "Weak layer bonding" and not all(c.pg.layer_part[l] for l in i["layers"])
              for i in c.issues), [i["title"] for i in c.issues])

import shutil
shutil.rmtree(d, ignore_errors=True)
print("all passed" if not fails else f"{fails} failed")
sys.exit(1 if fails else 0)
