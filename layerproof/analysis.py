"""Analysis pipeline: parse -> time model -> thermal model -> findings and scores."""
from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass, field

import numpy as np

from .weights import W
from . import gcode as gc
from . import kinematics, thermal, profiles
from .gcode import FEATURES

FIL_AREA = math.pi * (1.75 / 2) ** 2  # mm^2, overwritten from config when present


@dataclass
class Options:
    material: str | None = None        # override detected material
    printer: str | None = None         # override detected printer
    chamber_c: float | None = None
    nozzle_c: float | None = None
    bed_c: float | None = None
    electricity_per_kwh: float = 0.16  # USD
    machine_per_hour: float = 0.0      # USD, printer depreciation/overhead (farms)
    rate_scale: float = 1.0            # bond-model rate factor (1.0 = design point)
    max_cells: int = 320


@dataclass
class Analysis:
    path: str
    pg: gc.ParsedGcode
    material: profiles.Material
    printer: profiles.Printer
    settings: thermal.ThermalSettings
    seg_dt: np.ndarray
    seg_len: np.ndarray
    th: thermal.ThermalResult
    layers: list
    issues: list
    summary: dict
    elapsed_s: float = 0.0
    extras: dict = field(default_factory=dict)


def _num(config, *keys, default=None):
    for k in keys:
        v = gc.cfg_first(config, k)
        if v is not None:
            return v
    return default


def detect_settings(pg, opts: Options):
    cfg = pg.config
    types = gc.cfg_list(cfg, "filament_type", str)
    temps = gc.cfg_list(cfg, "nozzle_temperature") or gc.cfg_list(cfg, "temperature")
    tools = pg.tool if getattr(pg, "tool", None) is not None and len(pg.tool) else np.zeros(1, np.int16)
    used = np.bincount(tools.astype(np.int64), weights=np.where(pg.e > 0, pg.e, 0.0) if len(pg.e) == len(tools)
                       else None, minlength=max(len(types), 1))
    primary = int(np.argmax(used)) if used.sum() > 0 else int(getattr(pg, "first_tool", 0))
    mat_name = opts.material or (types[primary] if primary < len(types) else gc.cfg_first(cfg, "filament_type", cast=str))
    mat = profiles.get_material(mat_name)
    pmodel = opts.printer or gc.cfg_first(cfg, "printer_model", cast=str) \
        or gc.cfg_first(cfg, "printer_settings_id", cast=str) or gc.cfg_first(cfg, "printer_notes", cast=str)
    pr = profiles.get_printer(pmodel)
    nozzle = opts.nozzle_c or (temps[primary] if primary < len(temps) and temps[primary] else None) \
        or _num(cfg, "nozzle_temperature", "temperature", default=mat.t_nozzle)
    ntool = max(len(types), int(tools.max()) + 1 if len(tools) else 1)
    tool_mats, tool_nozzle = [], []
    for t in range(ntool):
        m = profiles.get_material(types[t]) if (t < len(types) and not opts.material) else mat
        tool_mats.append(m)
        tn = temps[t] if t < len(temps) and temps[t] else (nozzle if m is mat else m.t_nozzle)
        tool_nozzle.append(float(opts.nozzle_c or tn))
    bed_type = (gc.cfg_first(cfg, "curr_bed_type", cast=str) or "").lower()
    bed_key = {"textured pei plate": "textured_plate_temp", "cool plate": "cool_plate_temp",
               "engineering plate": "eng_plate_temp", "high temp plate": "hot_plate_temp",
               "smooth pei plate": "hot_plate_temp", "supertack plate": "supertack_plate_temp"}.get(bed_type)
    bed = opts.bed_c or (_num(cfg, bed_key) if bed_key else None) or \
        _num(cfg, "hot_plate_temp", "bed_temperature", "material_bed_temperature", default=60.0)
    ch = opts.chamber_c
    if ch is None:
        cfg_ch = _num(cfg, "chamber_temperatures", "chamber_temperature", default=0.0) or 0.0
        if cfg_ch > 0:
            ch = cfg_ch
        elif pr.enclosed:
            ch = 25.0 + W.enclosed_chamber_gain * max(bed - 25.0, 0.0)
        else:
            ch = 25.0
    ts = thermal.ThermalSettings(chamber_c=float(ch), bed_c=float(bed), nozzle_c=float(nozzle),
                                 max_cells=opts.max_cells)
    flow_limit = _num(cfg, "filament_max_volumetric_speed", default=None) or mat.max_flow
    flow_limit = min(flow_limit, pr.max_flow)
    dia = _num(cfg, "filament_diameter", "material_diameter", default=1.75)
    density = _num(cfg, "filament_density", default=mat.density / 1000.0)
    cost_kg = _num(cfg, "filament_cost", default=mat.cost_per_kg)
    jerk = _num(cfg, "machine_max_jerk_x", default=0.0) or 0.0
    used_tools = [t for t in range(len(used)) if used[t] > 0]
    labels = sorted({(types[t] if t < len(types) else mat.name) for t in used_tools}) or [mat_name or mat.name]
    return mat, pr, ts, dict(flow_limit=float(flow_limit), fil_dia=float(dia), density_gcc=float(density),
                             cost_per_kg=float(cost_kg), jerk=float(jerk), bed_type=bed_type,
                             material_label=" + ".join(labels) if len(labels) > 1 else (mat_name or mat.name),
                             printer_label=pmodel or pr.name, tool_mats=tool_mats, tool_nozzle=tool_nozzle,
                             used_tools=used_tools, primary_tool=primary,
                             colours=gc.cfg_list(cfg, "filament_colour", str),
                             nozzle_volume=gc.cfg_first(cfg, "nozzle_volume", default=None))


def motion_times(pg, pr, jerk, f=None):
    return kinematics.segment_times(pg.x0, pg.y0, pg.x1, pg.y1, pg.dz,
                                    pg.f if f is None else f, pg.accel,
                                    pr.max_speed if jerk == 0 else 1000.0,
                                    pr.max_accel, pr.scv, e=pg.e, jerk=jerk)


def _ranges(idx):
    """Group a sorted list of ints into (start, end) runs."""
    out = []
    for i in idx:
        if out and i <= out[-1][1] + 1:
            out[-1][1] = i
        else:
            out.append([i, i])
    return [(a, b) for a, b in out]


def _ranges_gap(idx, gap):
    """Like _ranges, but runs closer than `gap` layers apart are merged."""
    out = []
    for i in idx:
        if out and i <= out[-1][1] + gap:
            out[-1][1] = i
        else:
            out.append([i, i])
    return [(a, b) for a, b in out]


def _support_settings(mat, plate_only, has_support):
    angle = 30 if mat.name in ("PLA", "PLA-CF", "PETG", "TPU") else 40
    s = ("In Bambu Studio / Orca: Support > Enable support, Type: Tree (auto), "
         f"Threshold angle: {angle} degrees, ")
    s += ("On build plate only: on (every flagged area sits over the plate), " if plate_only else
          "On build plate only: off (some flagged areas sit over the part itself), ")
    s += "Top Z distance 0.2 mm, 2 interface layers. "
    s += ("To save material, use Support painting on just these areas instead of support everywhere, "
          "or rotate the part so the flagged face rests on the plate.")
    if has_support:
        s = ("The file already has support but it does not reach these areas. Lower the threshold angle by "
             "5-10 degrees, check 'On build plate only' is not blocking them, or paint support onto them. ") + s
    return s


def _support_findings(add, pg, layers, vol, grams, ext, mat):
    """Mid-air printing, support recommendations and support cost."""
    fid = gc.FEATURE_ID
    sup_ids = [fid["Support"], fid["Support interface"]]
    sup_vol = float(vol[np.isin(pg.feature, sup_ids)].sum())
    sup_g = sup_vol / 1000.0 * ext["density_gcc"]
    pct = 100.0 * sup_g / grams if grams > 0 else 0.0
    stype = (gc.cfg_first(pg.config, "support_type", cast=str) or "").strip()
    has_support = sup_g > 0.1
    out = dict(grams=sup_g, pct=pct, type=stype if has_support else "", needs=False, unneeded=False)

    fl = [s["layer"] for s in layers[1:] if s.get("float_mm2", 0) >= W.float_mm2]
    runs = _ranges_gap(fl, W.float_merge_layers)
    for a, b in runs:
        seg = [layers[i] for i in range(a, b + 1)]
        peak = max(seg, key=lambda s: s.get("float_mm2", 0))
        tot = sum(s.get("float_mm2", 0) for s in seg)
        plate = sum(s.get("float_plate_mm2", 0) for s in seg)
        plate_only = tot > 0 and plate / tot >= 0.95
        where = ""
        if "float_x" in peak:
            where = f" around X {peak['float_x']:.0f}, Y {peak['float_y']:.0f} mm on the plate"
        n = b - a + 1
        sev = "high" if peak["float_mm2"] >= W.float_high_mm2 else "medium"
        add(sev, "Needs support",
            (f"Layers {a + 1}-{b + 1}: prints in mid-air" if a != b else f"Layer {a + 1}: prints in mid-air"),
            f"About {peak['float_mm2']:.0f} mm2 of wall or surface on layer {peak['layer'] + 1} (z {peak['z']:.2f} mm){where} "
            f"has nothing under it within one line width, across {n} layer{'s' if n != 1 else ''}. "
            "This is a steep overhang or a floating island, not a bridge. Expect it to droop, string, or "
            "fail and knock the print loose.",
            _support_settings(mat, plate_only, has_support), list(range(a, b + 1)))
        out["needs"] = True

    if has_support and not runs:
        need = sum(s.get("need_support_mm2", 0) for s in layers)
        if need < W.float_mm2:
            out["unneeded"] = True
            add("low", "Support", "Support may not be needed",
                f"The file prints {sup_g:.1f} g of support ({pct:.0f}% of the print), but LayerProof finds no wall or "
                "surface that would print in mid-air without it. Bridges are fine on their own.",
                "Try slicing with support off and compare in the slicer preview. Keep it if the part has thin "
                "overhangs steeper than about 60 degrees from vertical that LayerProof's 0.6 mm grid can miss.", [])
        elif pct >= 100 * W.support_heavy_frac:
            tree = "tree" in stype.lower()
            add("low", "Support", f"Support is {pct:.0f}% of the material",
                f"The file prints {sup_g:.1f} g of support out of {grams:.0f} g"
                + (f" ({stype})." if stype else "."),
                ("Tree supports already in use: paint support only where it is needed, raise the threshold angle "
                 "a few degrees, or rotate the part to reduce overhangs." if tree else
                 "Switch Type to Tree (auto); it usually uses much less material and peels off cleaner. Or paint "
                 "support only where needed, or rotate the part to reduce overhangs."), [])

    bridge = [s["layer"] for s in layers[1:] if s["n"] > 20 and s.get("bridge_mm2", 0) / max(s.get("area_mm2", 1), 1e-9)
              > W.overhang_frac and s["layer"] not in set(fl)]
    for a, b in _ranges(bridge):
        hot = any(layers[i].get("hot_frac", 0) > 0.05 for i in range(a, b + 1))
        if not hot:
            continue        # bridges are normal; only worth a note when the area is also running hot
        peak = max(layers[i]["bridge_mm2"] / max(layers[i]["area_mm2"], 1e-9) for i in range(a, b + 1))
        add("medium", "Bridges",
            f"Layers {a + 1}-{b + 1}: large bridged area" if a != b else f"Layer {a + 1}: large bridged area",
            f"Up to {100 * peak:.0f}% of the layer is bridged over open air"
            + ", and the area around it is running hot, which makes droop worse.",
            "Keep bridge fan at 100% and bridge speed low (Bambu default 50 mm/s or less). For spans over about "
            "30 mm, add support under the middle.", list(range(a, b + 1)))
    return out


def analyze(path: str, opts: Options | None = None, pg=None, feed_override=None) -> Analysis:
    t_start = time.time()
    opts = opts or Options()
    if pg is None:
        pg = gc.parse(path)
    mat, pr, ts, ext = detect_settings(pg, opts)
    dt, ln, v = motion_times(pg, pr, ext["jerk"], feed_override)
    pause = pg.pause if getattr(pg, "pause", None) is not None and len(pg.pause) == len(dt) else np.zeros(len(dt))
    t0 = np.cumsum(dt + pause) - dt            # colour changes and dwells hold the clock still
    th = thermal.simulate(pg, t0, dt, mat, pr, ts, rate_scale=opts.rate_scale,
                          tool_mats=ext["tool_mats"], tool_nozzle=ext["tool_nozzle"])

    nl = pg.n_layers
    fil_area = math.pi * (ext["fil_dia"] / 2) ** 2
    extr = (pg.e > 0) & (ln > 0) & (pg.feature != gc.FEATURE_ID["Tool change"])
    vol = np.where(extr, pg.e * fil_area, 0.0)                        # mm^3
    flow = np.where(extr & (dt > 0), vol / np.maximum(dt, 1e-9), 0.0)  # mm^3/s
    layer_time = np.bincount(pg.layer, weights=dt + pause, minlength=nl)
    layer_vol = np.bincount(pg.layer, weights=vol, minlength=nl)
    layer_ext_time = np.bincount(pg.layer, weights=np.where(extr, dt, 0.0), minlength=nl)

    layers = []
    for li in range(nl):
        s = dict(th.stats[li])
        sel = pg.layer == li
        fl = flow[sel & extr]
        s.update(time_s=float(layer_time[li]), volume_mm3=float(layer_vol[li]),
                 flow_p99=float(np.percentile(fl, 99)) if len(fl) else 0.0,
                 flow_mean=float(layer_vol[li] / layer_ext_time[li]) if layer_ext_time[li] > 0 else 0.0,
                 h=float(pg.layer_h[li]),
                 part=bool(pg.layer_part[li]) if li < len(pg.layer_part) else True)
        layers.append(s)

    # ---- totals -------------------------------------------------------------
    total_time = float(dt.sum() + pg.dwell_s)
    flush_vol = float(sum(c["flush_mm3"] for c in pg.changes))
    change_s = float(sum(c["pause_s"] for c in pg.changes))
    total_vol = float(vol.sum()) + flush_vol
    grams = total_vol / 1000.0 * ext["density_gcc"]
    kwh = pr.watts * total_time / 3600.0 / 1000.0
    cost_fil = grams / 1000.0 * ext["cost_per_kg"]
    cost_power = kwh * opts.electricity_per_kwh
    cost_machine = total_time / 3600.0 * opts.machine_per_hour
    slicer_t = gc.slicer_time_estimate_s(pg)

    # ---- thermal scoring ----------------------------------------------------
    # Support-only and prime-tower-only layers are left out: support is meant to
    # bond weakly, and those layers are not the part (independent support layer
    # height puts many of them between part layers).
    keep = [li for li in range(nl) if layers[li]["part"]] or list(range(nl))
    all_ti = np.concatenate([th.layer_ti[li][~np.isnan(th.layer_ti[li])] for li in keep
                             if len(th.layer_ti[li])] or [np.zeros(0)]) if nl else np.zeros(0)
    all_bond = np.concatenate([th.layer_bond[li][~np.isnan(th.layer_bond[li])] for li in keep
                               if len(th.layer_bond[li])] or [np.zeros(0)]) if nl else np.zeros(0)
    if len(all_ti):
        thermal_score = float(100.0 * np.mean(1.0 - np.abs(all_ti)))
        cold_pct = float(100.0 * np.mean(all_ti < -W.ti_flag))
        hot_pct = float(100.0 * np.mean(all_ti > W.ti_flag))
        bond_mean = float(np.mean(all_bond))
    else:
        thermal_score, cold_pct, hot_pct, bond_mean = 100.0, 0.0, 0.0, 1.0
    weakest = None
    # Layers on the heated bed read cold in the model more often than they print
    # weak; skip them unless the bond is clearly poor (W.bed_zone_layers).
    for s in layers[max(1, W.bed_zone_layers):]:
        if "bond_p05" in s and s["n"] > 20 and s["part"]:
            if weakest is None or s["bond_mean"] < weakest["bond_mean"]:
                weakest = s

    # ---- geometry -----------------------------------------------------------
    first = th.layer_cells[0] if nl else np.zeros(0, int)
    if len(first):
        fx = (first % th.nx) * th.cell
        fy = (first // th.nx) * th.cell
        fp_w, fp_d = float(fx.max() - fx.min() + th.cell), float(fy.max() - fy.min() + th.cell)
        fp_area = float(len(first) * th.cell ** 2)
    else:
        fp_w = fp_d = fp_area = 0.0
    height = float(pg.layer_z[-1]) if nl else 0.0
    diag = math.hypot(fp_w, fp_d)

    # ---- warp risk (heuristic, documented) ----------------------------------
    brim = (gc.cfg_first(pg.config, "brim_type", cast=str) or "").lower()
    has_brim = brim not in ("", "no_brim", "none") or any(
        (pg.feature == gc.FEATURE_ID["Skirt/Brim"]) & (pg.layer == 0) & (pg.e > 0))
    chamber_gap = max(mat.tg - ts.chamber_c, 0.0) / max(mat.tg - 25.0, 1.0)
    lower = [s for s in layers[1:] if s["z"] <= 5.0 and "cold_frac" in s and s["part"]]
    cold_low = float(np.mean([s["cold_frac"] for s in lower])) if lower else 0.0
    warp = mat.shrink * (diag / W.warp_ref_diag_mm) * (W.warp_base + W.warp_chamber * chamber_gap) * (1.0 + cold_low)
    warp *= W.warp_brim if has_brim else 1.0
    warp_risk = "low" if warp < W.warp_moderate else ("moderate" if warp < W.warp_high else "high")

    # ---- findings -----------------------------------------------------------
    issues = []

    def add(sev, cat, title, detail, fix, layer_list=None):
        issues.append(dict(severity=sev, category=cat, title=title, detail=detail, fix=fix,
                           layers=layer_list or []))

    hot_layers = [s["layer"] for s in layers if s.get("hot_frac", 0) > W.hot_layer_frac and s["n"] > W.min_cells
                  and s["part"]]
    for a, b in _ranges(hot_layers):
        seg = layers[a:b + 1]
        worst = max(seg, key=lambda s: s.get("til_p95", 0))
        prev_t = layers[max(worst["layer"] - 1, 0)]["time_s"]
        need = _needed_layer_time(worst, mat, ts, prev_t)
        add("high" if worst.get("hot_frac", 0) > W.hot_high_frac else "medium", "Overheating",
            f"Layers {a + 1}-{b + 1}: covered while still soft" if a != b else f"Layer {a + 1}: covered while still soft",
            f"At z {seg[0]['z']:.2f}-{seg[-1]['z']:.2f} mm the layer underneath is still about "
            f"{worst.get('til_p95', 0):.0f} C when the next layer lands; {mat.name} starts to soften above "
            f"{mat.tg + mat.hot_margin:.0f} C. The layer before took about {prev_t:.1f} s. Expect sagging, "
            f"curling edges, blobby small features and dimensional error here.",
            f"Raise minimum layer time to about {need:.0f} s (Bambu/Orca: Filament > Cooling > "
            f"'Slow printing down for better layer cooling'), print a second copy or a cooling tower "
            f"alongside, or let LayerProof Optimize slow just these layers.", list(range(a, b + 1)))
    cold_layers = [s["layer"] for s in layers if s.get("cold_frac", 0) > W.cold_layer_frac and s["n"] > W.min_cells
                   and s["part"] and (s["layer"] >= W.bed_zone_layers or s.get("bond_mean", 1) < W.cold_high_bond)]
    for a, b in _ranges(cold_layers):
        seg = layers[a:b + 1]
        worst = min(seg, key=lambda s: s.get("bond_mean", 1))
        add("high" if worst.get("bond_mean", 1) < W.cold_high_bond else "medium", "Weak layer bonding",
            f"Layers {a + 1}-{b + 1}: interlayer bond below target" if a != b else f"Layer {a + 1}: interlayer bond below target",
            f"The previous layer has cooled to about {worst.get('til_med', 0):.0f} C before it is covered. "
            f"Predicted interlayer bond is {100 * worst.get('bond_mean', 1):.0f}% of a fully fused joint "
            f"(target 90% or more). Parts loaded across these layers are weaker and {mat.name} may delaminate."
            + _change_note(pg, a, b),
            _cold_fix(mat, ts, worst), list(range(a, b + 1)))
    if weakest and weakest["bond_mean"] < W.weak_note_bond and not cold_layers:
        add("low", "Weak layer bonding", f"Weakest layer: {weakest['layer'] + 1}",
            f"Predicted bond {100 * weakest['bond_mean']:.0f}% at z {weakest['z']:.2f} mm.",
            _cold_fix(mat, ts, weakest), [weakest["layer"]])

    support = _support_findings(add, pg, layers, vol, grams, ext, mat)

    flim = ext["flow_limit"]
    over_flow = [s["layer"] for s in layers if s["flow_p99"] > flim * W.flow_margin]
    if over_flow:
        add("medium", "Flow limit", f"{len(over_flow)} layers exceed the hotend flow limit",
            f"Peak volumetric flow reaches {max(layers[i]['flow_p99'] for i in over_flow):.1f} mm3/s against a "
            f"limit of {flim:.1f} mm3/s for {mat.name} on this printer. Expect under-extrusion.",
            "Lower Max volumetric speed in the filament profile, or reduce speeds for the flagged features.",
            over_flow)

    if warp_risk != "low":
        add("high" if warp_risk == "high" else "medium", "Warping",
            f"{warp_risk.capitalize()} warping risk",
            f"First-layer footprint is {fp_w:.0f} x {fp_d:.0f} mm in {mat.name} with the chamber at about "
            f"{ts.chamber_c:.0f} C and glass transition {mat.tg:.0f} C. Large flat {mat.name} footprints pull "
            f"up at the corners as the part cools{'.' if has_brim else ', and there is no brim.'}",
            ("Add a brim (5-8 mm), " if not has_brim else "") +
            ("close the enclosure and pre-heat the chamber, " if mat.shrink >= 2 else "") +
            "use glue stick or the recommended plate, and avoid drafts.", [0])

    if mat.name in ("ABS", "ASA", "PC", "PA", "PA-CF") and ts.bed_c < 90:
        add("medium", "Bed adhesion", "Bed may be too cool for this material",
            f"Bed is {ts.bed_c:.0f} C; {mat.name} usually wants 90-110 C.",
            "Raise bed temperature in the filament profile.", [0])

    min_fp = min(fp_w, fp_d) if fp_w and fp_d else 0.0
    if min_fp > 0 and height / min_fp > W.tall_ratio:
        add("medium", "Stability", "Tall, narrow part",
            f"The part is {height:.0f} mm tall on a {min_fp:.0f} mm wide base (ratio {height / min_fp:.1f}). "
            "The nozzle can knock it loose or it can wobble, which shows as ringing near the top.",
            "Add a brim, lower outer-wall acceleration for the top half, or print two copies spaced apart.", [])

    if pg.changes:
        _colour_findings(add, pg, ext, layers, grams, flush_vol, change_s, total_time, mat)
    mixed = sum(l.get("mixed_weak", 0) for l in layers)
    if mixed > 50:
        mixed_layers = [l["layer"] for l in layers if l.get("mixed_weak", 0) > 10]
        names = sorted({m.name for i, m in enumerate(ext["tool_mats"]) if i in ext["used_tools"]})
        add("high", "Mixed materials", "Different materials stacked where they will not fuse",
            f"About {mixed * th.cell * th.cell:.0f} mm2 of part (not support) prints in one material directly on "
            f"another ({', '.join(names)}). These pairs bond poorly, so the part can split along these layers.",
            "Keep load-bearing regions in one material, or use the second material only as support interface.",
            mixed_layers[:200])

    sev_rank = {"high": 0, "medium": 1, "low": 2}
    first = {"Needs support": 0, "Mixed materials": 1}      # these can fail the print outright
    issues.sort(key=lambda d: (sev_rank[d["severity"]], first.get(d["category"], 9),
                               d["layers"][0] if d["layers"] else 0))

    # Overall score: thermal quality less penalties for the other risks.
    penalty = sum({"high": W.penalty_high, "medium": W.penalty_medium, "low": W.penalty_low}[i["severity"]] for i in issues
                  if i["category"] not in ("Overheating", "Weak layer bonding"))
    score = max(0.0, min(100.0, thermal_score - penalty))
    grade = ("A" if score >= W.grade_a else "B" if score >= W.grade_b else "C" if score >= W.grade_c
             else "D" if score >= W.grade_d else "F")
    outcome = ("Likely to print well" if score >= W.outcome_good and not any(i["severity"] == "high" for i in issues)
               else "Printable, with risks to review" if score >= W.outcome_ok else "High risk of defects or failure")

    summary = dict(
        file=os.path.basename(path), slicer=pg.flavor, printer=pr.name, printer_label=ext["printer_label"],
        material=mat.name, material_label=ext["material_label"],
        nozzle_c=ts.nozzle_c, bed_c=ts.bed_c, chamber_c=round(ts.chamber_c, 1),
        layers=nl, height_mm=height, footprint_mm=[round(fp_w, 1), round(fp_d, 1)],
        footprint_area_mm2=round(fp_area, 0),
        time_s=total_time, slicer_time_s=slicer_t, grams=grams, volume_cm3=total_vol / 1000.0,
        kwh=kwh, cost_filament=cost_fil, cost_power=cost_power, cost_machine=cost_machine,
        cost_total=cost_fil + cost_power + cost_machine, cost_per_kg=ext["cost_per_kg"],
        thermal_score=thermal_score, score=score, grade=grade, outcome=outcome,
        cold_pct=cold_pct, hot_pct=hot_pct, bond_mean=bond_mean,
        support_g=support["grams"], support_pct=support["pct"], support_type=support["type"],
        needs_support=support["needs"], support_unneeded=support["unneeded"],
        weakest_layer=(weakest["layer"] + 1) if weakest else None,
        weakest_bond=weakest["bond_mean"] if weakest else None,
        warp_index=warp, warp_risk=warp_risk, flow_limit=flim, has_brim=bool(has_brim),
        grid_cell_mm=th.cell, segments=int(len(pg.x0)),
    )
    a = Analysis(path, pg, mat, pr, ts, dt, ln, th, layers, issues, summary)
    a.extras = ext
    a.elapsed_s = time.time() - t_start
    a.summary["analysis_s"] = a.elapsed_s
    return a


def _needed_layer_time(layer_stats, mat, ts, prev_time):
    """Rough minimum layer time to bring the covered layer under the softening limit.

    Assumes exponential cooling toward the local air temperature with a time
    constant fitted from the layer's own numbers.
    """
    t_hot = layer_stats.get("til_p95", mat.tg)
    lim = mat.tg + mat.hot_margin - 3.0
    air = ts.chamber_c + 5.0
    t_dep = ts.nozzle_c - ts.deposit_drop_c
    prev_time = max(prev_time, 0.5)
    try:
        tau = prev_time / math.log(max((t_dep - air) / max(t_hot - air, 1.0), 1.0001))
        need = tau * math.log(max((t_dep - air) / max(lim - air, 1.0), 1.0001))
    except (ValueError, ZeroDivisionError):
        need = prev_time * 2
    return max(prev_time * 1.2, min(need, 60.0))


def _cold_fix(mat, ts, s):
    tips = []
    if mat.name in ("ABS", "ASA", "PC", "PA", "PA-CF", "HIPS"):
        tips.append("reduce part-cooling fan for these layers (0-20% for ABS/ASA/PC)")
        tips.append(f"raise chamber temperature (now about {ts.chamber_c:.0f} C)")
    else:
        tips.append("reduce part-cooling fan for these layers")
    tips.append(f"print 5-10 C hotter (now {ts.nozzle_c:.0f} C)")
    tips.append("shorten the layer time (print fewer parts at once, or let LayerProof Optimize speed up infill)")
    return "Options: " + "; ".join(tips) + "."


def _rgb(hexs):
    h = (hexs or "#FFFFFF").strip().lstrip("#")
    if len(h) < 6:
        return (1.0, 1.0, 1.0)
    try:
        r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except ValueError:
        return (1.0, 1.0, 1.0)
    if len(h) >= 8 and int(h[6:8], 16) < 128:       # transparent: Bambu treats it as white
        return (1.0, 1.0, 1.0)
    return (r, g, b)


def bambu_flush(frm_hex, to_hex, nozzle_volume=107.0, cap=900.0):
    """Bambu Studio / OrcaSlicer default purge volume between two colours, mm3.

    Re-implemented from FlushVolCalc.cpp (identical in both): dark to light needs far
    more purge than light to dark. FACT (source read 12/06/2026 by the research agent).
    """
    import colorsys
    r1, g1, b1 = _rgb(frm_hex)
    r2, g2, b2 = _rgb(to_hex)
    l1 = 0.3 * r1 + 0.59 * g1 + 0.11 * b1
    l2 = 0.3 * r2 + 0.59 * g2 + 0.11 * b2
    h1, s1, v1 = colorsys.rgb_to_hsv(r1, g1, b1)
    h2, s2, v2 = colorsys.rgb_to_hsv(r2, g2, b2)
    p1 = (math.cos(2 * math.pi * h1) * s1 * v1, math.sin(2 * math.pi * h1) * s1 * v1)
    p2 = (math.cos(2 * math.pi * h2) * s2 * v2, math.sin(2 * math.pi * h2) * s2 * v2)
    hs = min(1.2, math.hypot(p1[0] - p2[0], p1[1] - p2[1]))
    if l2 >= l1:
        lumi = (l2 - l1) ** 0.7 * 560.0
    else:
        lumi = (l1 - l2) * 80.0
        hs = min(hs, 0.67 * v2 + 0.33 * v1)
    a, b = 230.0 * hs, lumi
    vol = max(60.0, math.sqrt(a * a + b * b + a * b))
    return min(vol + nozzle_volume, cap)


def _colour_findings(add, pg, ext, layers, grams, flush_vol, change_s, total_time, mat):
    n = len(pg.changes)
    flush_g = flush_vol / 1000.0 * ext["density_gcc"]
    share_t = change_s / max(total_time, 1.0)
    share_m = flush_g / max(grams, 1e-6)
    per_layer = {}
    for c in pg.changes:
        per_layer[c["layer"]] = per_layer.get(c["layer"], 0) + 1
    busiest = max(per_layer.values()) if per_layer else 0
    sev = "medium" if (share_t >= 0.15 or share_m >= 0.25) else "low"
    add(sev, "Colour changes", f"{n} colour changes: {change_s / 60:.0f} min and {flush_g:.0f} g of purge",
        f"The colour changes take about {change_s / 60:.0f} min ({100 * share_t:.0f}% of the print) and purge about "
        f"{flush_g:.0f} g of filament ({100 * share_m:.0f}% of what is used), across {len(per_layer)} layers "
        f"with up to {busiest} changes on one layer. The part cools during each change; that is included in "
        f"the heat and bond results.",
        "Turn on 'Flush into objects' infill' or 'Flush into support', lower the flush multiplier only for light-to-"
        "dark changes, and keep colours that share layers to as few as possible.",
        sorted(per_layer)[:200])
    cols = ext.get("colours") or []
    nv = ext.get("nozzle_volume") or W.nozzle_volume_mm3
    short = []
    seen = set()
    for c in pg.changes:
        key = (c["frm"], c["to"])
        if key in seen or c["frm"] >= len(cols) or c["to"] >= len(cols):
            continue
        seen.add(key)
        want = bambu_flush(cols[c["frm"]], cols[c["to"]], nv)
        if c["flush_mm3"] < W.flush_short_frac * want:
            short.append((c["frm"] + 1, c["to"] + 1, c["flush_mm3"], want))
    if short:
        worst = min(short, key=lambda x: x[2] / x[3])
        add("medium", "Colour bleed", f"Purge may be too small for {len(short)} colour pair(s)",
            f"Filament {worst[0]} to filament {worst[1]} purges {worst[2]:.0f} mm3; Bambu's own colour formula asks "
            f"for about {worst[3]:.0f} mm3. Too little purge leaves the old colour streaking into the new one, "
            f"worst when going from dark to light.",
            "Click 'Auto-calculate' in Bambu Studio's flushing volumes, or raise the flush multiplier to 1.0 or more.",
            [])


def _change_note(pg, a, b):
    """Sentence linking a cold-bond range to the colour changes that paused it."""
    ch = [c for c in pg.changes if a - 1 <= c["layer"] <= b]
    if not ch:
        return ""
    avg = sum(c["pause_s"] for c in ch) / len(ch)
    return (f" {len(ch)} colour changes on these layers stop the print for about {avg:.0f} s each, "
            f"which is when the layer cools.")
