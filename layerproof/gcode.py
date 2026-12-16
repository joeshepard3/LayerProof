"""G-code parser.

Turns a sliced G-code file (Bambu Studio, OrcaSlicer, PrusaSlicer, SuperSlicer,
Cura, Klipper/Marlin flavours) into flat numpy arrays of motion segments that the
kinematic, thermal and optimisation stages work on.

Everything runs locally. Nothing is uploaded anywhere.
"""
from __future__ import annotations

import io
import math
import re
import zipfile
from dataclasses import dataclass, field

import numpy as np

from .weights import W

# Feature names are normalised to these ids so every slicer maps onto one list.
FEATURES = [
    "Other", "Outer wall", "Inner wall", "Sparse infill", "Internal solid infill",
    "Top surface", "Bottom surface", "Bridge", "Overhang wall", "Gap infill",
    "Support", "Support interface", "Skirt/Brim", "Prime tower", "Ironing", "Custom",
    "Tool change",   # moves inside a filament-change block (purge, cut, park); not part of the part
]
FEATURE_ID = {n: i for i, n in enumerate(FEATURES)}

_FEATURE_ALIASES = {
    # Bambu / Orca
    "outer wall": "Outer wall", "inner wall": "Inner wall", "sparse infill": "Sparse infill",
    "internal solid infill": "Internal solid infill", "solid infill": "Internal solid infill",
    "top surface": "Top surface", "bottom surface": "Bottom surface", "bridge": "Bridge",
    "internal bridge": "Bridge", "overhang wall": "Overhang wall", "overhang perimeter": "Overhang wall",
    "gap infill": "Gap infill", "support": "Support", "support material": "Support",
    "support interface": "Support interface", "support material interface": "Support interface",
    "support transition": "Support", "skirt": "Skirt/Brim", "brim": "Skirt/Brim",
    "skirt/brim": "Skirt/Brim", "prime tower": "Prime tower", "wipe tower": "Prime tower",
    "ironing": "Ironing", "custom": "Custom", "floating vertical shell": "Internal solid infill",
    # PrusaSlicer / SuperSlicer
    "external perimeter": "Outer wall", "perimeter": "Inner wall", "internal infill": "Sparse infill",
    "top solid infill": "Top surface", "bridge infill": "Bridge", "overhang perimeter ": "Overhang wall",
    # Cura
    "wall-outer": "Outer wall", "wall-inner": "Inner wall", "fill": "Sparse infill",
    "skin": "Top surface", "support-interface": "Support interface", "prime-tower": "Prime tower",
}

# Features whose speed can be raised without touching visible surface quality.
SPEEDUP_SAFE = {FEATURE_ID[n] for n in (
    "Inner wall", "Sparse infill", "Internal solid infill", "Support", "Gap infill")}
# Features that must never be sped up (cosmetic or physically sensitive).
NEVER_SPEEDUP = {FEATURE_ID[n] for n in (
    "Outer wall", "Top surface", "Bottom surface", "Bridge", "Overhang wall", "Ironing",
    "Support interface", "Skirt/Brim", "Prime tower", "Custom", "Tool change")}


def normalise_feature(name: str) -> int:
    key = name.strip().lower()
    if key in _FEATURE_ALIASES:
        return FEATURE_ID[_FEATURE_ALIASES[key]]
    for k, v in _FEATURE_ALIASES.items():
        if k in key:
            return FEATURE_ID[v]
    return FEATURE_ID["Other"]


@dataclass
class ParsedGcode:
    # Per segment arrays (length N)
    x0: np.ndarray
    y0: np.ndarray
    x1: np.ndarray
    y1: np.ndarray
    z: np.ndarray
    e: np.ndarray          # filament length extruded on the segment, mm (relative)
    f: np.ndarray          # commanded feedrate, mm/s
    accel: np.ndarray      # commanded acceleration, mm/s^2
    layer: np.ndarray      # layer index (0 based)
    feature: np.ndarray    # feature id
    fan: np.ndarray        # part-cooling fan 0..1
    aux: np.ndarray        # auxiliary fan 0..1 (Bambu P2)
    line: np.ndarray       # source line index (0 based) the segment came from
    dz: np.ndarray         # z travel on the segment
    # Per layer
    layer_z: list
    layer_h: list
    layer_first_line: list
    # Extras
    dwell_s: float                  # explicit G4 / M400 S waits in the print body
    lines: list                     # raw lines (kept for rewriting)
    header: dict = field(default_factory=dict)
    config: dict = field(default_factory=dict)
    flavor: str = "generic"
    body_start: int = 0
    body_end: int = 0
    tool_changes: int = 0
    tool: np.ndarray = None         # per segment: tool / filament index that printed it
    pause: np.ndarray = None        # per segment: seconds of standstill just before it
    changes: list = field(default_factory=list)   # one dict per filament change
    first_tool: int = 0
    layer_h_slicer: list = field(default_factory=list)   # per layer: height as the slicer wrote it
    layer_part: list = field(default_factory=list)       # per layer: True when it prints part features

    @property
    def n_layers(self) -> int:
        return len(self.layer_z)


_num = re.compile(r"([A-Z])([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)")


def read_gcode_text(path: str) -> tuple[str, str]:
    """Return (text, label). Accepts .gcode and Bambu/Orca .gcode.3mf archives."""
    if path.lower().endswith(".3mf"):
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".gcode")]
            if not names:
                raise ValueError(
                    "This .3mf has no sliced G-code in it. Slice the plate and export "
                    "'Export plate sliced file' (.gcode.3mf) or plain G-code.")
            names.sort()
            name = names[0]
            return z.read(name).decode("utf-8", errors="replace"), name
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read(), path


def _parse_config(lines: list[str]) -> tuple[dict, dict, str]:
    header, config = {}, {}
    flavor = "generic"
    for ln in lines[:4000] + lines[-6000:]:
        if not ln.startswith(";"):
            continue
        s = ln[1:].strip()
        low = s.lower()
        if "bambustudio" in low or "bambu studio" in low:
            flavor = "bambu"
        elif "orcaslicer" in low and flavor == "generic":
            flavor = "orca"
        elif "prusaslicer" in low and flavor == "generic":
            flavor = "prusa"
        elif "superslicer" in low and flavor == "generic":
            flavor = "prusa"
        elif low.startswith("generated with cura") or low.startswith("flavor:"):
            flavor = "cura" if flavor == "generic" else flavor
        if " = " in s:
            k, v = s.split(" = ", 1)
            config.setdefault(k.strip(), v.strip())
        elif ":" in s:
            k, v = s.split(":", 1)
            header.setdefault(k.strip(), v.strip())
    return header, config, flavor


def cfg_first(config: dict, key: str, default=None, cast=float):
    """First value of a slicer setting. Handles '220,220', 'PLA;PLA', '50%'."""
    v = config.get(key)
    if v is None or v == "":
        return default
    v = re.split(r"[,;]", v)[0].strip().strip('"')
    if cast is str:
        return v
    try:
        if v.endswith("%"):
            return cast(float(v[:-1]))
        return cast(v)
    except ValueError:
        return default


def cfg_list(config: dict, key: str, cast=float) -> list:
    """All values of a per-filament slicer setting, e.g. 'PLA;PETG' or '220,250'."""
    v = config.get(key)
    if not v:
        return []
    out = []
    for x in re.split(r"[,;]", v):
        x = x.strip().strip('"')
        if cast is str:
            out.append(x)
            continue
        try:
            out.append(cast(float(x[:-1]) if x.endswith("%") else x))
        except ValueError:
            out.append(None)
    return out


def _change_model(config):
    """Time and purge for one filament change, from the slicer's own settings where present."""
    unload = cfg_first(config, "machine_unload_filament_time")
    load = cfg_first(config, "machine_load_filament_time")
    f_load = cfg_list(config, "filament_load_time")
    f_unload = cfg_list(config, "filament_unload_time")
    mat = cfg_list(config, "flush_volumes_matrix")
    mult = cfg_first(config, "flush_multiplier", default=1.0) or 1.0
    nfil = max(len(cfg_list(config, "filament_type", str)), 1)
    dia = cfg_first(config, "filament_diameter", default=1.75) or 1.75
    area = math.pi * (dia / 2) ** 2

    def swap_s(to, frm, bambu):
        if bambu:
            return (unload if unload is not None else W.swap_unload_s) + \
                   (load if load is not None else W.swap_load_s)
        t = 0.0
        if frm < len(f_unload) and f_unload[frm]:
            t += f_unload[frm]
        if to < len(f_load) and f_load[to]:
            t += f_load[to]
        return t

    def flush(frm, to):
        if len(mat) >= nfil * nfil and frm < nfil and to < nfil and mat[frm * nfil + to] is not None:
            return float(mat[frm * nfil + to]) * mult
        return 280.0 * mult      # Bambu Studio default off-diagonal flush volume

    return swap_s, flush, area


def parse(path: str, arc_seg_mm: float = 1.0) -> ParsedGcode:
    text, _label = read_gcode_text(path)
    lines = text.splitlines()
    header, config, flavor = _parse_config(lines)

    # Locate the print body so start/end machine code (purge lines, calibration,
    # wipes) does not pollute the thermal analysis.
    body_start, body_end = 0, len(lines)
    for i, ln in enumerate(lines):
        if ln.startswith("; MACHINE_START_GCODE_END") or ln.startswith(";MACHINE_START_GCODE_END"):
            body_start = i + 1
            break
    for i in range(len(lines) - 1, -1, -1):
        ln = lines[i]
        if ln.startswith("; MACHINE_END_GCODE_START") or ln.startswith(";MACHINE_END_GCODE_START") \
                or ln.startswith("; filament end gcode") or ln.startswith(";End of Gcode") \
                or ln.startswith("; EXECUTABLE_BLOCK_END"):
            body_end = i
            break

    rel_e = False
    absolute_xyz = True
    x = y = z = 0.0
    e_abs = 0.0
    f = 3000.0 / 60.0
    accel = 5000.0
    fan = 0.0
    aux = 0.0
    feature = FEATURE_ID["Other"]
    layer = -1
    layer_z, layer_h, layer_first = [], [], []
    pending_layer = False
    pending_h = None
    dwell = 0.0
    tool_changes = 0
    in_body = False
    tool = 0
    tool_set = False
    first_tool = 0
    pending = 0.0
    changes = []
    blk = None          # open Bambu M620..M621 block
    feature_saved = None
    swap_s, flush_tab, fil_area = _change_model(config)

    X0, Y0, X1, Y1, Z, E, F, A, L, FT, FN, AX, LN, DZ, TL, PS = ([] for _ in range(16))

    def start_layer(i, zval, h=None):
        nonlocal layer
        layer += 1
        layer_z.append(zval)
        layer_h.append(h if h is not None else (zval - layer_z[-2] if len(layer_z) > 1 else zval))
        layer_first.append(i)

    def emit(i, nx, ny, nz, de):
        nonlocal pending
        TL.append(tool); PS.append(pending); pending = 0.0
        X0.append(x); Y0.append(y); X1.append(nx); Y1.append(ny); Z.append(nz)
        E.append(de); F.append(f); A.append(accel); L.append(max(layer, 0))
        FT.append(feature); FN.append(fan); AX.append(aux); LN.append(i); DZ.append(nz - z)

    for i, raw in enumerate(lines):
        if not raw:
            continue
        c = raw[0]
        if c == ";":
            s = raw[1:].strip()
            if s.startswith("CHANGE_LAYER") or s == "LAYER_CHANGE" or s.startswith("LAYER:"):
                pending_layer = True
                if s.startswith("LAYER:"):          # Cura: ;LAYER:n
                    pending_layer = "cura"
            elif s.startswith("Z_HEIGHT:") or s.startswith("Z:"):
                if pending_layer and i >= body_start:
                    try:
                        zv = float(s.split(":", 1)[1])
                    except ValueError:
                        zv = z
                    start_layer(i, zv, pending_h)
                    pending_layer = False
                    pending_h = None
            elif s.startswith("LAYER_HEIGHT:") or s.startswith("HEIGHT:"):
                try:
                    hv = float(s.split(":", 1)[1])
                except ValueError:
                    hv = None
                if layer >= 0 and layer_first and layer_first[-1] >= i - 6:
                    layer_h[-1] = hv if hv else layer_h[-1]
                else:
                    pending_h = hv
            elif s.startswith("FEATURE:") or s.startswith("TYPE:"):
                feature = normalise_feature(s.split(":", 1)[1])
            continue
        if i < body_start or i >= body_end:
            # Track state in start/end code but do not record segments.
            in_body = False
        else:
            in_body = True
        if c not in "GMT":
            continue
        code = raw.split(";", 1)[0]
        parts = code.split()
        if not parts:
            continue
        cmd = parts[0]
        if cmd in ("G1", "G0", "G2", "G3"):
            vals = {}
            for p in parts[1:]:
                if len(p) > 1 and p[0] in "XYZEFIJRP":
                    try:
                        vals[p[0]] = float(p[1:])
                    except ValueError:
                        pass
            if "F" in vals:
                f = vals["F"] / 60.0
            nx = vals.get("X", x if absolute_xyz else 0.0)
            ny = vals.get("Y", y if absolute_xyz else 0.0)
            nz = vals.get("Z", z if absolute_xyz else 0.0)
            if not absolute_xyz:
                nx, ny, nz = x + nx, y + ny, z + nz
            de = 0.0
            if "E" in vals:
                if rel_e:
                    de = vals["E"]
                else:
                    de = vals["E"] - e_abs
                    e_abs = vals["E"]
            if blk is not None and de > 0:
                blk["e"] += de
            if pending_layer == "cura" and in_body and ("Z" in vals):
                start_layer(i, nz, pending_h)
                pending_layer = False
            if in_body and layer < 0 and de > 0 and (nx != x or ny != y):
                # Slicer without layer markers: start layer 0 at first extrusion.
                start_layer(i, nz, nz)
            if in_body and layer >= 0 and flavor in ("generic", "cura") and "Z" in vals \
                    and nz > layer_z[-1] + 1e-4 and not pending_layer and de == 0:
                # Z-change based layer detection fallback (generic slicers).
                pass
            if cmd in ("G2", "G3") and ("I" in vals or "J" in vals) and in_body:
                cx = x + vals.get("I", 0.0)
                cy = y + vals.get("J", 0.0)
                r = math.hypot(x - cx, y - cy)
                a0 = math.atan2(y - cy, x - cx)
                a1 = math.atan2(ny - cy, nx - cx)
                sweep = a1 - a0
                if cmd == "G2":  # clockwise
                    if sweep >= 0:
                        sweep -= 2 * math.pi
                else:
                    if sweep <= 0:
                        sweep += 2 * math.pi
                if abs(nx - x) < 1e-9 and abs(ny - y) < 1e-9 and "P" in vals:
                    sweep = (2 * math.pi) * (1 if cmd == "G3" else -1) * max(1.0, vals["P"])
                n = max(1, int(abs(sweep) * r / arc_seg_mm))
                n = min(n, 720)
                z0 = z
                for k in range(1, n + 1):
                    t = k / n
                    ang = a0 + sweep * t
                    px = cx + r * math.cos(ang) if k < n else nx
                    py = cy + r * math.sin(ang) if k < n else ny
                    pz = z0 + (nz - z0) * t
                    if layer >= 0:
                        emit(i, px, py, pz, de / n)
                    x, y, z = px, py, pz
                continue
            if in_body and layer >= 0 and (nx != x or ny != y or nz != z or de != 0):
                emit(i, nx, ny, nz, de)
            x, y, z = nx, ny, nz
        elif cmd == "M83":
            rel_e = True
        elif cmd == "M82":
            rel_e = False
        elif cmd == "G90":
            absolute_xyz = True
        elif cmd == "G91":
            absolute_xyz = False
        elif cmd == "G92":
            for p in parts[1:]:
                if p.startswith("E"):
                    try:
                        e_abs = float(p[1:])
                    except ValueError:
                        e_abs = 0.0
        elif cmd == "M204":
            for p in parts[1:]:
                if p[0] in "SP" and len(p) > 1:
                    try:
                        accel = float(p[1:])
                    except ValueError:
                        pass
                    break
        elif cmd == "M106" or cmd == "M107":
            pidx = 0
            sval = 255.0 if cmd == "M106" else 0.0
            for p in parts[1:]:
                if p.startswith("P"):
                    try:
                        pidx = int(float(p[1:]))
                    except ValueError:
                        pass
                elif p.startswith("S"):
                    try:
                        sval = float(p[1:])
                    except ValueError:
                        pass
            v = sval / 255.0 if sval > 1.0 or cmd == "M107" else sval
            v = max(0.0, min(1.0, v))
            if pidx in (0, 1):
                fan = v
            elif pidx == 2:
                aux = v
        elif cmd == "G4" and in_body:
            for p in parts[1:]:
                try:
                    if p.startswith("S"):
                        dwell += float(p[1:]); pending += float(p[1:])
                    elif p.startswith("P"):
                        dwell += float(p[1:]) / 1000.0; pending += float(p[1:]) / 1000.0
                except ValueError:
                    pass
        elif cmd == "M400" and in_body:
            for p in parts[1:]:
                if p.startswith("S"):
                    try:
                        dwell += float(p[1:]); pending += float(p[1:])
                    except ValueError:
                        pass
        elif c == "T" and cmd[1:].isdigit():
            n = int(cmd[1:])
            if n < 255:                      # T255, T1000, T65535 are Bambu housekeeping codes
                if in_body and tool_set and n != tool:
                    tool_changes += 1
                    ch = dict(layer=max(layer, 0), frm=tool, to=n, line=i, flush_mm3=0.0, pause_s=0.0)
                    changes.append(ch)
                    if blk is not None:
                        blk["change"] = ch
                    else:                    # other slicers: purge is in the G-code (wipe tower)
                        ch["pause_s"] = swap_s(n, tool, bambu=False)
                        pending += ch["pause_s"]; dwell += ch["pause_s"]
                if not tool_set:
                    first_tool = n
                tool = n
                tool_set = True
        elif cmd == "M620" and in_body and len(parts) > 1 and parts[1].startswith("S") and parts[1].endswith("A"):
            blk = dict(sync=0.0, e=0.0, change=None)
            feature_saved = feature
            feature = FEATURE_ID["Tool change"]
        elif cmd == "M621" and in_body and blk is not None:
            ch = blk["change"]
            if ch is not None:
                explicit = blk["e"] * fil_area
                ch["flush_mm3"] = explicit if explicit > 50.0 else flush_tab(ch["frm"], ch["to"])
                extra = swap_s(ch["to"], ch["frm"], bambu=True)
                if blk["sync"] == 0.0 and explicit <= 50.0:   # firmware flush with no time hint
                    extra += ch["flush_mm3"] / W.flush_rate_mm3_s
                ch["pause_s"] = extra + blk["sync"]
                pending += extra; dwell += extra
            blk = None
            if feature_saved is not None:
                feature = feature_saved
                feature_saved = None
        elif cmd == "SYNC" and in_body:
            for p in parts[1:]:
                if p.startswith("T"):
                    try:
                        v = float(p[1:])
                    except ValueError:
                        continue
                    dwell += v; pending += v
                    if blk is not None:
                        blk["sync"] += v

    if not X0:
        raise ValueError("No printable moves found. Is this a sliced G-code file?")

    arr = lambda v, dt=np.float64: np.asarray(v, dtype=dt)
    layer_h = [h if (h and h > 0) else 0.2 for h in layer_h]
    layer_h_slicer = list(layer_h)
    layer_part = part_layers(len(layer_z), arr(L, np.int32), arr(FT, np.int16), arr(E),
                             np.hypot(arr(X1) - arr(X0), arr(Y1) - arr(Y0)))
    layer_h = part_layer_heights(layer_z, layer_h, layer_part)
    pg = ParsedGcode(
        x0=arr(X0), y0=arr(Y0), x1=arr(X1), y1=arr(Y1), z=arr(Z), e=arr(E), f=arr(F),
        accel=arr(A), layer=arr(L, np.int32), feature=arr(FT, np.int16), fan=arr(FN),
        aux=arr(AX), line=arr(LN, np.int64), dz=arr(DZ),
        layer_z=layer_z, layer_h=layer_h, layer_h_slicer=layer_h_slicer, layer_part=layer_part.tolist(),
        layer_first_line=layer_first, dwell_s=dwell, lines=lines, header=header,
        config=config, flavor=flavor, body_start=body_start, body_end=body_end,
        tool_changes=tool_changes, tool=arr(TL, np.int16), pause=arr(PS), changes=changes,
        first_tool=first_tool,
    )
    return pg


# Features that make up the part itself. Support, brim, prime tower, ironing and
# tool-change moves are left out: they do not set how thick a part layer is.
PART_FEATURES = frozenset(FEATURE_ID[n] for n in (
    "Outer wall", "Inner wall", "Sparse infill", "Internal solid infill", "Top surface",
    "Bottom surface", "Bridge", "Overhang wall", "Gap infill"))


def part_layers(n, seg_layer, seg_feature, seg_e, seg_len=None):
    """Per layer: True when the layer prints part features (walls, infill, surfaces).

    Only moves that travel in XY count: a bare unretract (G1 E.4) carries the
    last feature name and is not part. Support-only and prime-tower-only layers
    come out False.
    """
    has_part = np.zeros(n, bool)
    if n == 0 or len(seg_layer) == 0:
        return has_part
    pf = np.zeros(max(FEATURE_ID.values()) + 1, bool)
    pf[list(PART_FEATURES)] = True
    ok = (seg_e > 0) & pf[seg_feature] & (seg_layer >= 0) & (seg_layer < n)
    if seg_len is not None:
        ok &= seg_len > 1e-3
    has_part[seg_layer[ok]] = True
    return has_part


def part_layer_heights(layer_z, layer_h, has_part):
    """Height of each layer as the part sees it.

    With independent support layer height (Bambu, Orca) the slicer inserts
    support-only layers between part layers, and the next part layer's
    LAYER_HEIGHT is only the gap to that support layer (Bambu wrote 0.12 mm for
    a 0.2 mm part layer, plate checked 12/16/2026). The part is still 0.2 mm
    thick there, so a layer that prints part features takes its height from the
    last layer that also printed part features. Support-only layers keep the
    slicer's value. Files without inserted layers come out unchanged.
    """
    out = list(layer_h)
    prev = None
    for li in range(len(layer_z)):
        if not has_part[li]:
            continue
        if prev is not None:
            gap = layer_z[li] - layer_z[prev]
            # Only ever raise the slicer's height, and only within a sane range.
            if out[li] < gap <= W.part_layer_max_mm:
                out[li] = gap
        prev = li
    return out


def slicer_time_estimate_s(pg: ParsedGcode) -> float | None:
    """The slicer's own time estimate, in seconds, when the file carries one."""
    cand = []
    for k, v in list(pg.header.items()):
        lk = k.lower()
        if "estimated printing time" in lk or "model printing time" in lk or lk == "time" \
                or "total estimated time" in lk:
            cand.append(v)
    # Bambu packs two values on one line: "model printing time: 3h 7m 6s; total estimated time: 3h 14m 8s"
    for v in cand:
        m = re.findall(r"(\d+)\s*([dhms])", v)
        if m:
            tot = 0
            for n, u in m:
                tot += int(n) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[u]
            # Prefer the model time (first group up to ';')
            first = v.split(";")[0]
            m1 = re.findall(r"(\d+)\s*([dhms])", first)
            if m1:
                tot = sum(int(n) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[u] for n, u in m1)
            return float(tot)
        try:
            return float(v)  # Cura ;TIME:seconds
        except ValueError:
            continue
    return None
