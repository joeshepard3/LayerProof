"""Thermal-aware optimiser and G-code writer.

Levers (more than speed alone):
  * per-layer speed for extrusion moves: slower where the layer below would be
    covered while still soft, faster where there is thermal and flow headroom
  * speed-ups only touch internal features (inner walls, infill, solid infill,
    support, gap fill); outer walls, top/bottom skins, bridges and overhangs keep
    the slicer's speeds, so surface finish is untouched
  * every sped-up move is capped by the hotend volumetric flow limit and the
    printer's speed ceiling
  * optional part-fan reduction on cold layers for materials that bond poorly
    when over-cooled (ABS, ASA, PC, PA, PETG)
The result is re-simulated and the before/after numbers are reported. Layers
that got worse are reverted before the file is written.
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import zipfile
from dataclasses import dataclass

import numpy as np

from .weights import W
from . import analysis as an
from .gcode import SPEEDUP_SAFE, NEVER_SPEEDUP, FEATURE_ID

FAN_SENSITIVE = {"ABS", "ASA", "PC", "PA", "PA-CF", "HIPS", "PETG", "PETG-CF", "PPS"}


@dataclass
class OptimizeOptions:
    mode: str = "balanced"         # balanced | speed | strength | quality
    max_speedup: float = 1.6       # per-layer ceiling on speed factor
    min_slowdown: float = 0.1      # never below 10% of slicer speed
    min_speed: float = 10.0        # mm/s floor
    iterations: int = 6
    adjust_fan: bool = True


def _feeds(pg, factors, flow_limit, fil_area, pr, opts, seg_len):
    """New feedrate per segment (mm/s) from per-layer factors with flow/speed caps."""
    f = pg.f.copy()
    extr = (pg.e > 0) & (seg_len > 0) & (pg.feature != FEATURE_ID["Tool change"])
    lf = factors[pg.layer]
    safe = np.isin(pg.feature, list(SPEEDUP_SAFE))
    up = extr & (lf > 1.0) & safe
    down = extr & (lf < 1.0)
    # mm^3 per mm of travel for each segment
    area = np.where(extr, pg.e * fil_area / np.maximum(seg_len, 1e-9), 0.0)
    vcap = np.where(area > 0, (flow_limit * W.flow_safety) / np.maximum(area, 1e-9), np.inf)
    vmax = min(pr.max_speed, 1000.0)
    fu = np.minimum(np.minimum(pg.f * lf, vcap), vmax)
    f = np.where(up, np.maximum(fu, pg.f), f)          # never slower than original on speed-up
    fd = np.maximum(pg.f * lf, np.minimum(opts.min_speed, pg.f))
    f = np.where(down, fd, f)
    return f


def optimize(a: an.Analysis, opts: OptimizeOptions | None = None, aopts: an.Options | None = None):
    opts = opts or OptimizeOptions()
    aopts = aopts or an.Options()
    pg = a.pg
    nl = pg.n_layers
    fil_area = math.pi * (a.extras["fil_dia"] / 2) ** 2
    flow_limit = a.extras["flow_limit"]
    mat = a.material
    seg_len = a.seg_len
    base_layers = a.layers

    factors = np.ones(nl)
    if opts.mode == "quality":
        speed_up_allowed = False
    else:
        speed_up_allowed = True
    up_step = {"speed": W.up_step_speed, "balanced": W.up_step_balanced,
               "strength": W.up_step_strength, "quality": 1.0}[opts.mode]

    # Which layer shows how layer li cooled: the next layer that prints the part.
    # Support-only layers (independent support layer height) sit in between and
    # carry only support, so they neither steer a part layer nor get steered.
    part = [bool(x) for x in pg.layer_part] if len(pg.layer_part) == nl else [True] * nl
    follow = [None] * nl
    nxt_part = None
    for li in range(nl - 1, -1, -1):
        follow[li] = nxt_part if part[li] else None
        if part[li]:
            nxt_part = li

    cur = a
    history = []
    for it in range(opts.iterations):
        L = cur.layers
        new = factors.copy()
        for li in range(nl - 1):
            if follow[li] is None:
                continue
            nxt = L[follow[li]]       # the next part layer measures how layer li cooled
            if nxt.get("n", 0) == 0 or "ti_med" not in nxt:
                continue
            hot = nxt.get("hot_frac", 0.0)
            cold = nxt.get("cold_frac", 0.0)
            if hot > W.opt_hot_trigger:
                need = an._needed_layer_time(nxt, mat, a.settings, L[li]["time_s"])
                ratio = L[li]["time_s"] / max(need, 1e-6)
                step = min(W.slow_step_max, max(W.slow_step_min, ratio))
                new[li] = max(opts.min_slowdown, factors[li] * step)
            elif cold > W.opt_cold_trigger and opts.mode in ("strength", "balanced", "speed"):
                new[li] = min(opts.max_speedup, factors[li] * up_step) if speed_up_allowed else factors[li]
            elif speed_up_allowed and opts.mode in ("speed", "balanced") and nxt.get("ti_p95", 0) < 0.1 \
                    and hot == 0.0:
                new[li] = min(opts.max_speedup, factors[li] * up_step)
        new[0] = min(new[0], 1.0)         # never speed up the first layer (adhesion)
        if np.allclose(new, factors):
            break
        factors = new
        f = _feeds(pg, factors, flow_limit, fil_area, a.printer, opts, seg_len)
        cur = an.analyze(a.path, aopts, pg=pg, feed_override=f)
        history.append(dict(iteration=it + 1, time_s=cur.summary["time_s"], score=cur.summary["thermal_score"]))

    # Revert any layer whose successor got hotter or colder than the baseline.
    if cur is not a:
        changed = False
        for li in range(nl - 1):
            if follow[li] is None:
                continue
            b, c = base_layers[follow[li]], cur.layers[follow[li]]
            if "ti_med" not in b or "ti_med" not in c:
                continue
            worse_hot = c.get("hot_frac", 0) > b.get("hot_frac", 0) + W.revert_tolerance
            worse_cold = c.get("cold_frac", 0) > b.get("cold_frac", 0) + W.revert_tolerance
            if (worse_hot and factors[li] > 1.0) or (worse_cold and factors[li] < 1.0):
                factors[li] = 1.0
                changed = True
        if changed:
            f = _feeds(pg, factors, flow_limit, fil_area, a.printer, opts, seg_len)
            cur = an.analyze(a.path, aopts, pg=pg, feed_override=f)

    feeds = _feeds(pg, factors, flow_limit, fil_area, a.printer, opts, seg_len)

    # Fan lever: cold layers on fan-sensitive materials.
    fan_scale = np.ones(nl)
    if opts.adjust_fan and mat.name in FAN_SENSITIVE and opts.mode != "speed":
        for li in range(1, nl):
            s = cur.layers[li]
            if s.get("cold_frac", 0) > W.cold_layer_frac:
                fan_scale[li - 1] = W.fan_cut_petg if mat.name in ("PETG", "PETG-CF") else W.fan_cut_other
                fan_scale[li] = fan_scale[li - 1]
        if (fan_scale < 1).any():
            pg_fan = pg.fan.copy()
            pg.fan = pg.fan * fan_scale[pg.layer]
            cur = an.analyze(a.path, aopts, pg=pg, feed_override=feeds)
            pg.fan = pg_fan

    result = dict(
        factors=factors, feeds=feeds, fan_scale=fan_scale, before=a, after=cur, history=history,
        time_saved_s=a.summary["time_s"] - cur.summary["time_s"],
        mode=opts.mode,
    )
    return result


# --------------------------------------------------------------------------- writer

_F_TOKEN = re.compile(r"\s+F[-+]?\d*\.?\d+")


def write_gcode(a: an.Analysis, opt: dict, out_path: str) -> dict:
    """Write optimised G-code. Only the print body is touched."""
    pg = a.pg
    lines = pg.lines
    feeds = opt["feeds"]
    fan_scale = opt["fan_scale"]
    after = opt["after"]

    # New feedrate per source line (min over the line's segments) for changed segments.
    changed = np.abs(feeds - pg.f) > 1e-6
    line_f = {}
    for ln_i, fv in zip(pg.line[changed].tolist(), feeds[changed].tolist()):
        if ln_i in line_f:
            line_f[ln_i] = min(line_f[ln_i], fv)
        else:
            line_f[ln_i] = fv

    # Remaining-time for M73 rewriting.
    new_dt = after.seg_dt
    total_new = float(new_dt.sum() + pg.dwell_s)
    cum_new = np.cumsum(new_dt)
    seg_lines = pg.line

    layer_of_line = np.zeros(len(lines), np.int32) - 1
    starts = list(pg.layer_first_line) + [len(lines)]
    for li in range(pg.n_layers):
        layer_of_line[starts[li]:starts[li + 1]] = li

    out = []
    orig_f = None       # modal feed as the slicer intended (mm/min)
    orig_tok = None     # ...exactly as the slicer wrote it
    emitted_f = None    # modal feed actually in effect in the output
    n_feed = n_fan = n_m73 = 0
    for i, ln in enumerate(lines):
        if i < pg.body_start or i >= pg.body_end or not ln or ln[0] not in "GM":
            out.append(ln)
            continue
        code, sep, comment = ln.partition(";")
        parts = code.split()
        if not parts:
            out.append(ln)
            continue
        cmd = parts[0]
        if cmd in ("G0", "G1", "G2", "G3"):
            fm = None
            for p in parts[1:]:
                if p.startswith("F"):
                    try:
                        fm = float(p[1:])
                        ftok = p[1:]
                    except ValueError:
                        pass
            if fm is not None:
                orig_f = fm
                orig_tok = ftok
            axes = [p for p in parts[1:] if p and p[0] in "XYZEIJRP"]
            if not axes:
                # Pure feed-set line: carried forward onto the next motion line.
                continue
            if i in line_f:
                want, tok = line_f[i] * 60.0, f"{line_f[i] * 60.0:.3f}".rstrip("0").rstrip(".")
            else:
                want, tok = orig_f, orig_tok
            base = _F_TOKEN.sub("", code).rstrip()
            if want is not None and (emitted_f is None or abs(want - emitted_f) > 1e-9):
                base += " F" + tok
                emitted_f = want
                if i in line_f:
                    n_feed += 1
            out.append(base + ((" ;" + comment) if sep else ""))
            continue
        if cmd == "M106" and fan_scale is not None:
            li = layer_of_line[i]
            if li >= 0 and fan_scale[li] < 1.0:
                pidx = 0
                for p in parts[1:]:
                    if p.startswith("P"):
                        try:
                            pidx = int(float(p[1:]))
                        except ValueError:
                            pass
                if pidx in (0, 1):
                    new_parts = []
                    for p in parts:
                        if p.startswith("S"):
                            try:
                                p = f"S{float(p[1:]) * fan_scale[li]:.0f}"
                            except ValueError:
                                pass
                        new_parts.append(p)
                    out.append(" ".join(new_parts) + ((" ;" + comment) if sep else ""))
                    n_fan += 1
                    continue
        if cmd == "M73" and any(p.startswith("R") for p in parts[1:]):
            k = np.searchsorted(seg_lines, i)
            done = float(cum_new[k - 1]) if k > 0 else 0.0
            rem = max(total_new - done, 0.0)
            pct = int(round(100.0 * done / total_new)) if total_new > 0 else 0
            new_parts = [cmd]
            for p in parts[1:]:
                if p.startswith("R"):
                    p = f"R{int(round(rem / 60.0))}"
                elif p.startswith("P"):
                    p = f"P{min(pct, 100)}"
                new_parts.append(p)
            out.append(" ".join(new_parts) + ((" ;" + comment) if sep else ""))
            n_m73 += 1
            continue
        out.append(ln)

    b, af = opt["before"].summary, after.summary
    stamp = [
        "; ---- LayerProof thermal optimisation ----",
        f"; mode: {opt['mode']}",
        f"; estimated time: {b['time_s'] / 60:.1f} min -> {af['time_s'] / 60:.1f} min",
        f"; thermal score: {b['thermal_score']:.1f} -> {af['thermal_score']:.1f}",
        f"; feed changes: {n_feed}  fan changes: {n_fan}  progress lines updated: {n_m73}",
        "; ------------------------------------------",
    ]
    # insert after the first header block, or at the top
    ins = 0
    for i, ln in enumerate(out[:200]):
        if ln.startswith("; HEADER_BLOCK_END"):
            ins = i + 1
            break
    out[ins:ins] = stamp
    text = "\n".join(out) + "\n"

    if out_path.lower().endswith(".3mf"):
        _write_3mf(a.path, out_path, text)
    else:
        with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    return dict(path=out_path, feed_changes=n_feed, fan_changes=n_fan, m73_updates=n_m73)


def _write_3mf(src, dst, gcode_text):
    """Copy a .gcode.3mf replacing the plate G-code and its .md5."""
    data = gcode_text.encode("utf-8")
    md5 = hashlib.md5(data).hexdigest().upper()
    tmp = dst + ".tmp"
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        names = sorted(n for n in zin.namelist() if n.lower().endswith(".gcode"))
        target = names[0]
        for item in zin.infolist():
            if item.filename == target:
                zout.writestr(item, data)
            elif item.filename == target + ".md5":
                zout.writestr(item, md5)
            else:
                zout.writestr(item, zin.read(item.filename))
    os.replace(tmp, dst)
