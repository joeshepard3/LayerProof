"""Fit LayerProof's bond anchor (calib_tau_s) to your coupon break tests.

    python coupons/fit_coupons.py results.csv [--out my-coupon-results.json]

results.csv has one row per standing coupon (see results-template.csv):
    file                 sliced .gcode or .gcode.3mf of the plate the coupon was on,
                         relative to the CSV's folder
    material             e.g. PLA (blank: auto-detect from the file)
    standing_kg          peak force when the standing coupon broke
    flat_kg              peak force for a flat coupon from the same spool (the 100% reference)
    coupon_x, coupon_y   optional: centre of this coupon on the plate in mm, when the
                         plate held several parts

The measured ratio is standing_kg / flat_kg. For each candidate calib_tau_s, LayerProof
re-runs its thermal model on the file and predicts the weakest layer bond in the
neck (z 16 to 34 mm). A standing coupon never reaches the flat strength even when its
layers are fully fused, because the joint between two rounded roads is narrower than the
road. So the fit also finds one interface factor g (measured = g x predicted bond). The
calib_tau_s and g with the smallest squared error are reported. This needs at least two
standing coupons printed with clearly different layer times.

The JSON it writes holds only the forces, the predictions, the material, the printer
model and a few temperatures read from the file. It holds no names, file paths or
locations, so it is safe to attach to a public GitHub issue.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np  # noqa: E402

from layerproof import __version__, analysis as an  # noqa: E402
from layerproof.weights import W, reset  # noqa: E402

NECK = (16.0, 34.0)          # neck z range in mm, 1 mm clear of the shoulders
GRID = [0.25, 0.35, 0.5, 0.7, 1.0, 1.4, 2.0, 2.8, 4.0]
NEAR_MM = 12.0               # cells within this distance of coupon_x/y belong to the coupon


def _neck_layers(a):
    return [s for s in a.layers if NECK[0] <= s.get("z", -1.0) <= NECK[1] and "bond_mean" in s]


def _bond_near(a, xy, neck):
    """Weakest mean neck-layer bond over grid cells near the coupon centre."""
    th = a.th
    ids = np.arange(th.nx * th.ny)
    cx = (ids % th.nx + 0.5) * th.cell + th.grid_x0
    cy = (ids // th.nx + 0.5) * th.cell + th.grid_y0
    near = (cx - xy[0]) ** 2 + (cy - xy[1]) ** 2 < NEAR_MM ** 2
    worst = None
    for s in neck:
        cells, bond = th.layer_cells[s["layer"]], th.layer_bond[s["layer"]]
        if len(cells) == 0:
            continue
        m = near[cells] & ~np.isnan(bond)
        if m.sum() >= 3:
            v = float(np.mean(bond[m]))
            worst = v if worst is None else min(worst, v)
    if worst is None:
        raise SystemExit(f"No printed cells within {NEAR_MM:g} mm of coupon centre {xy}. Check coupon_x/coupon_y.")
    return worst


def predicted_bond(path, material, xy=None):
    a = an.analyze(path, an.Options(material=material or None))
    neck = _neck_layers(a)
    if not neck:
        raise SystemExit(f"{os.path.basename(path)}: no layers between z {NECK[0]:g} and {NECK[1]:g} mm. "
                         "Was the coupon printed standing up?")
    if xy is not None:
        return _bond_near(a, xy, neck), a
    return float(min(s["bond_mean"] for s in neck)), a


def _meta(a):
    s = a.summary
    times = [x["time_s"] for x in a.layers if "time_s" in x]
    return dict(material=s["material"], printer=s["printer"], nozzle_c=a.settings.nozzle_c,
                bed_c=a.settings.bed_c, chamber_c=a.settings.chamber_c, layers=s["layers"],
                neck_layer_time_s=round(float(np.median([x["time_s"] for x in _neck_layers(a)
                                                          if "time_s" in x])), 1) if times else None)


def read_rows(path):
    base = os.path.dirname(os.path.abspath(path))
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            if not (r.get("file") or "").strip():
                continue
            flat = float(r["flat_kg"])
            if flat <= 0:
                raise SystemExit(f"{r['file']}: flat_kg must be above zero")
            meas = float(r["standing_kg"]) / flat
            xy = None
            if (r.get("coupon_x") or "").strip():
                xy = (float(r["coupon_x"]), float(r["coupon_y"]))
            rows.append(dict(path=os.path.join(base, r["file"].strip()), material=(r.get("material") or "").strip(),
                             measured=min(meas, 1.0), measured_raw=meas, xy=xy))
    return rows


def main(argv=None):
    p = argparse.ArgumentParser(description="Fit calib_tau_s to coupon break tests.")
    p.add_argument("csv")
    p.add_argument("--out", default="my-coupon-results.json")
    args = p.parse_args(argv)
    rows = read_rows(args.csv)
    if not rows:
        raise SystemExit("No rows with a file name in " + args.csv)

    default_tau = W.calib_tau_s
    table, meta = {}, {}
    try:
        for tau in GRID:
            reset()
            W.calib_tau_s = tau
            for i, r in enumerate(rows):
                b, a = predicted_bond(r["path"], r["material"], r["xy"])
                table.setdefault(i, {})[tau] = b
                if i not in meta:
                    meta[i] = _meta(a)
    finally:
        reset()

    gain, err = {}, {}
    m = np.array([r["measured"] for r in rows])
    for tau in GRID:
        b = np.array([table[i][tau] for i in range(len(rows))])
        g = float(np.clip(np.dot(m, b) / max(float(np.dot(b, b)), 1e-9), 0.3, 1.0))
        gain[tau], err[tau] = g, float(np.sum((g * b - m) ** 2))
    best = min(err, key=err.get)
    print(f"LayerProof {__version__} coupon fit, {len(rows)} coupon(s)")
    print(f"{'coupon':<30}{'measured':>10}{'model bond':>12}{'g x bond':>10}")
    for i, r in enumerate(rows):
        print(f"{os.path.basename(r['path'])[:29]:<30}{r['measured']:>10.2f}{table[i][best]:>12.2f}"
              f"{gain[best] * table[i][best]:>10.2f}")
    print(f"\nBest calib_tau_s = {best:g} (current default {default_tau:g}), interface factor g = {gain[best]:.2f}.")
    print("Squared error by value:")
    for tau in GRID:
        print(f"  {tau:>5g}  g {gain[tau]:.2f}  error {err[tau]:.4f}" + ("   <- best" if tau == best else ""))
    if len(rows) < 2:
        print("Only one standing coupon: the interface factor absorbs any difference, so calib_tau_s "
              "cannot be fitted. Add coupons printed with different layer times (see coupons/README.md).")
    if best in (GRID[0], GRID[-1]):
        print("The best value is at the edge of the range searched, so the true value may lie beyond it.")
    if len({round(table[i][t], 3) for i in table for t in GRID}) == 1:
        print("Every prediction is the same, so these coupons cannot tell the values apart. "
              "Print coupons with different layer times (see coupons/README.md).")

    out = dict(layerproof=__version__, best_calib_tau_s=best, interface_factor=round(gain[best], 4),
               error_by_tau={str(k): v for k, v in err.items()},
               coupons=[dict(measured_ratio=round(r["measured_raw"], 4),
                             predicted={str(t): round(table[i][t], 4) for t in GRID}, **meta.get(i, {}))
                        for i, r in enumerate(rows)])
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1, default=str)
    print(f"\nWrote {args.out}. Attach it to a GitHub issue titled 'Coupon results: <material> on <printer>'.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
