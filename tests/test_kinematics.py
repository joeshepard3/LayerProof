"""Motion-time model: the vectorised junction passes match the reference loop.

Usage: python tests/test_kinematics.py
"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import numpy as np
from layerproof import kinematics as k

fails = 0
rng = np.random.default_rng(7)
for n in (1, 2, 10, 1000, 100000):
    L = rng.exponential(2.0, n)
    L[rng.random(n) < 0.05] = 0.0                     # zero-length moves
    a = rng.uniform(500.0, 20000.0, n)
    vj = rng.uniform(0.0, 500.0, n + 1)
    vj[0] = vj[-1] = 0.0
    vj[1:][rng.random(n) < 0.03] = 0.0                # full stops
    ref = k._limit_junctions_loop(vj, a, L)
    got = k._limit_junctions(vj, a, L)
    err = float(np.max(np.abs(ref - got)))
    ok = err < 1e-3                                   # mm/s
    fails += 0 if ok else 1
    print(("PASS" if ok else "FAIL") + f" n={n} max difference {err:.2e} mm/s")
print("all passed" if not fails else f"{fails} failed")
sys.exit(1 if fails else 0)
