"""Rank every weight by how much it moves LayerProof's results.

Each weight in layerproof/weights.py, each material constant (on the sample's own
material) and the printer's cooling constants is moved down and up (x0.8 / x1.2;
temperatures +-5 C), one at a time, on every sample print. For each we record the
largest change in the overall score, in the heat-and-bond score, and how many
sample results gained or lost a finding or changed grade.

Usage: python tests/sensitivity.py samples out.md [--opt]
  --opt also re-runs the optimizer for the optimizer weights (slower).
"""
import dataclasses, json, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from layerproof import analysis as an, gcode as gc, optimize as op, profiles
from layerproof.weights import W, reset

PARSE_TIME = {"swap_unload_s", "swap_load_s", "flush_rate_mm3_s"}
OPT = {f.name for f in dataclasses.fields(W) if f.name.startswith(("up_step", "slow_step", "opt_", "fan_cut", "flow_safety", "revert"))}
MAT_FIELDS = ["density", "cp", "k", "tg", "hot_margin", "ea_kj", "shrink", "max_flow", "bond_ref_drop"]
PR_FIELDS = ["h_natural", "h_part_fan", "h_aux_fan"]


def measure(path, pg, do_opt):
    a = an.analyze(path, an.Options(), pg=pg)
    s = a.summary
    r = dict(score=s["score"], thermal=s["thermal_score"], grade=s["grade"],
             findings=tuple(sorted(i["category"] + ":" + i["severity"] for i in a.issues)))
    if do_opt:
        o = op.optimize(a, op.OptimizeOptions(mode="balanced"), an.Options())
        r.update(opt_time=o["after"].summary["time_s"], opt_thermal=o["after"].summary["thermal_score"])
    return r


def main():
    d, out = sys.argv[1], sys.argv[2]
    do_opt = "--opt" in sys.argv
    names = [n for n in sorted(os.listdir(d)) if n.endswith(".gcode") and ".optimized" not in n]
    parsed = {n: gc.parse(os.path.join(d, n)) for n in names}
    base = {n: measure(os.path.join(d, n), parsed[n], do_opt) for n in names}
    rows = []

    def trial(label, group, apply, undo, need_parse=False, opt=False):
        worst = dict(score=0.0, thermal=0.0, opt_time=0.0, opt_thermal=0.0)
        flips, grades = set(), set()
        for factor in ("down", "up"):
            for n in names:
                apply(factor, n)
                try:
                    pg = gc.parse(os.path.join(d, n)) if need_parse else parsed[n]
                    r = measure(os.path.join(d, n), pg, opt and do_opt)
                finally:
                    undo(n)
                b = base[n]
                worst["score"] = max(worst["score"], abs(r["score"] - b["score"]))
                worst["thermal"] = max(worst["thermal"], abs(r["thermal"] - b["thermal"]))
                if "opt_time" in r and "opt_time" in b:
                    worst["opt_time"] = max(worst["opt_time"], abs(r["opt_time"] - b["opt_time"]) / max(b["opt_time"], 1) * 100)
                    worst["opt_thermal"] = max(worst["opt_thermal"], abs(r["opt_thermal"] - b["opt_thermal"]))
                if r["findings"] != b["findings"]:
                    flips.add(n)
                if r["grade"] != b["grade"]:
                    grades.add(n)
        rows.append(dict(weight=label, group=group, d_score=round(worst["score"], 2), d_thermal=round(worst["thermal"], 2),
                         d_opt_time_pct=round(worst["opt_time"], 2), d_opt_thermal=round(worst["opt_thermal"], 2),
                         findings_changed=len(flips), grades_changed=len(grades)))
        print(rows[-1], flush=True)

    # weights.py
    for f in dataclasses.fields(W):
        v0 = getattr(W, f.name)
        if not isinstance(v0, (int, float)) or v0 == 0:
            continue

        def apply(factor, n, f=f, v0=v0):
            v = v0 * (0.8 if factor == "down" else 1.2)
            setattr(W, f.name, int(round(v)) if isinstance(v0, int) else v)

        trial(f.name, "model", apply, lambda n: reset(), f.name in PARSE_TIME, f.name in OPT)

    # material constants, applied to each sample's primary material
    for fld in MAT_FIELDS:
        saved = {}

        def apply(factor, n, fld=fld):
            a = an.detect_settings(parsed[n], an.Options())[0]
            key = a.name
            saved[n] = (key, profiles.MATERIALS[key])
            v0 = getattr(profiles.MATERIALS[key], fld)
            if fld in ("tg", "hot_margin", "bond_ref_drop"):
                v = v0 + (-5 if factor == "down" else 5)
            else:
                v = v0 * (0.8 if factor == "down" else 1.2)
            profiles.MATERIALS[key] = dataclasses.replace(profiles.MATERIALS[key], **{fld: v})

        def undo(n):
            key, m = saved.pop(n)
            profiles.MATERIALS[key] = m

        trial("material." + fld, "material", apply, undo)

    for fld in PR_FIELDS:
        saved = {}

        def apply(factor, n, fld=fld):
            p = an.detect_settings(parsed[n], an.Options())[1]
            key = p.name if p.name in profiles.PRINTERS else "Generic"
            saved[n] = (key, profiles.PRINTERS[key])
            v0 = getattr(profiles.PRINTERS[key], fld)
            profiles.PRINTERS[key] = dataclasses.replace(profiles.PRINTERS[key], **{fld: v0 * (0.8 if factor == "down" else 1.2)})

        def undo(n):
            key, p = saved.pop(n)
            profiles.PRINTERS[key] = p

        trial("printer." + fld, "printer", apply, undo)

    rows.sort(key=lambda r: (-(r["d_score"] + r["d_thermal"]), -r["findings_changed"], -r["d_opt_time_pct"]))
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(f"Samples: {', '.join(names)}. Each weight moved x0.8 and x1.2 (temperatures +-5 C), one at a time.\n\n")
        fh.write("| Rank | Weight | Group | Max score change (pts) | Max heat/bond change (pts) | Max optimized time change (%) | Samples whose findings changed | Samples whose grade changed |\n|---|---|---|---|---|---|---|---|\n")
        for i, r in enumerate(rows, 1):
            fh.write(f"| {i} | `{r['weight']}` | {r['group']} | {r['d_score']} | {r['d_thermal']} | {r['d_opt_time_pct'] if do_opt else 'n/a'} | {r['findings_changed']} | {r['grades_changed']} |\n")
    json.dump(rows, open(out + ".json", "w"), indent=1)


if __name__ == "__main__":
    t = time.time()
    main()
    print("done in", round(time.time() - t), "s")
