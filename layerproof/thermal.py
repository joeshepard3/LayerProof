"""Thermal history model.

The part is discretised into vertical columns on an XY grid. Each column carries
two thermal nodes:

    T1  the most recently deposited road (one layer thick)
    T2  the material beneath it (an effective substrate up to 2 mm deep)

Between depositions each column follows the exact solution of the linear
two-node ODE (convection from the top and sides, conduction between the nodes,
conduction down toward the bed). When the next layer covers a column we record
the temperature the old layer had at that instant: the interlayer temperature.

Interlayer bond strength is estimated from polymer interdiffusion (reptation)
healing at the interface: Healing = integral(dt / t_rep(T)), bond = Healing^(1/4),
capped at 1, with an Arrhenius t_rep. The rate constant is set per material so
that a stated design point gives 95% bond (rate_scale re-tunes it; coupon-test
fitting is on the roadmap).

The output per covered cell is a Thermal Index (TI):
    TI < 0   too cold: the interface is predicted to bond below target
    TI = 0   in the window
    TI > 0   too hot: the layer underneath is still soft when covered, which
             leads to sagging, poor overhangs, curling and dimensional error
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .weights import W

R_GAS = 8.314
K0 = 273.15


@dataclass
class ThermalSettings:
    chamber_c: float = 25.0      # air temperature far from the bed, C
    bed_c: float = 60.0
    nozzle_c: float = 220.0
    deposit_drop_c: float = None # extrudate cools this much between nozzle and contact (W)
    max_cells: int = 320         # grid resolution cap on the long axis
    substrate_mm: float = None

    def __post_init__(self):
        if self.deposit_drop_c is None:
            self.deposit_drop_c = W.deposit_drop_c
        if self.substrate_mm is None:
            self.substrate_mm = W.substrate_mm


def _expm2_apply(a11, a12, a21, a22, t, v1, v2):
    """Apply exp(A t) to vectors (v1, v2) for many independent 2x2 systems."""
    s = 0.5 * (a11 + a22) * t
    half = 0.5 * (a11 - a22)
    q = np.sqrt(np.maximum(half * half + a12 * a21, 0.0)) * t
    ep = np.exp(s + q)
    em = np.exp(s - q)
    ch = 0.5 * (ep + em)
    with np.errstate(invalid="ignore", divide="ignore"):
        sh_q = np.where(q > 1e-9, 0.5 * (ep - em) / np.where(q > 1e-9, q, 1.0), np.exp(s))
    m11 = a11 * t - s
    m22 = a22 * t - s
    m12 = a12 * t
    m21 = a21 * t
    r1 = ch * v1 + sh_q * (m11 * v1 + m12 * v2)
    r2 = ch * v2 + sh_q * (m21 * v1 + m22 * v2)
    return r1, r2


class BondModel:
    """Interdiffusion healing at a fresh interface, calibrated per material."""

    def __init__(self, mat, t_deposit_c: float, rate_scale: float = 1.0):
        self.mat = mat
        self.t_dep = t_deposit_c
        self.tg_k = mat.tg + K0
        self.tref_k = mat.tg + W.tref_above_tg_c + K0
        self.ea = mat.ea_kj * 1000.0
        self.tt = np.concatenate(([0.0], np.geomspace(1e-3, 30.0, 47)))
        # Calibrate: design point gives 95% bond.
        h_unit = self._healing(np.array([mat.tg - mat.bond_ref_drop]), np.array([W.calib_tau_s]), t_ref=1.0)[0]
        self.t_ref = h_unit / (W.bond_design_point ** (1.0 / W.bond_exponent)) / rate_scale

    def _healing(self, t_il_c, tau_s, t_ref):
        tc = t_il_c + W.contact_mix * (self.t_dep - t_il_c)                      # contact temperature, C
        tinf = t_il_c
        T = tinf[:, None] + (tc - tinf)[:, None] * np.exp(-self.tt[None, :] / tau_s[:, None]) + K0
        rate = np.zeros_like(T)
        hot = T > self.tg_k               # below Tg nothing heals: skip the exp there
        rate[hot] = np.exp(-self.ea / R_GAS * (1.0 / T[hot] - 1.0 / self.tref_k)) / t_ref
        dt = np.diff(self.tt)
        return np.sum(0.5 * (rate[:, 1:] + rate[:, :-1]) * dt[None, :], axis=1)

    def bond(self, t_il_c, tau_s):
        if len(t_il_c) == 0:
            return np.zeros(0)
        h = self._healing(np.asarray(t_il_c, float), np.asarray(tau_s, float), self.t_ref)
        return np.minimum(1.0, np.power(np.maximum(h, 0.0), W.bond_exponent))


@dataclass
class ThermalResult:
    grid_x0: float
    grid_y0: float
    cell: float
    nx: int
    ny: int
    layer_cells: list        # per layer: int32 flat cell ids covered this layer
    layer_ti: list           # per layer: float32 TI for covered cells (nan where unsupported)
    layer_til: list          # per layer: float32 interlayer temperature (nan where unsupported)
    layer_bond: list         # per layer: float32 bond fraction
    layer_overhang: list     # per layer: bool, cell had no material below
    stats: list              # per-layer dict of summary numbers
    layer_float: list = None   # per layer: bool, part cell printing in mid-air (nothing within one cell below)
    layer_feat: list = None    # per layer: uint8 feature id of the first road on each cell


# How well two different materials fuse when one is printed on the other, 0..1.
# INFERRED from common practice: PLA and PETG are used as each other's support
# interface precisely because they do not bond; soluble supports (PVA, BVOH)
# bond to PLA; styrenics bond to each other; TPU bonds to PLA and PETG.
# Same family (PLA and PLA-CF) counts as 1. Unlisted pairs get COMPAT_DEFAULT.
COMPAT = {
    frozenset(("PLA", "PETG")): 0.1, frozenset(("PLA", "PVA")): 0.8, frozenset(("PETG", "PVA")): 0.3,
    frozenset(("PLA", "TPU")): 0.8, frozenset(("PETG", "TPU")): 0.8, frozenset(("ABS", "ASA")): 0.9,
    frozenset(("ABS", "HIPS")): 0.9, frozenset(("ASA", "HIPS")): 0.8, frozenset(("ABS", "PC")): 0.7,
    frozenset(("PLA", "ABS")): 0.2, frozenset(("PLA", "ASA")): 0.2, frozenset(("PETG", "ABS")): 0.3,
    frozenset(("PA", "PLA")): 0.1, frozenset(("PA", "PETG")): 0.1, frozenset(("PA", "ABS")): 0.1,
    frozenset(("ABS", "TPU")): 0.5,
}
COMPAT_DEFAULT = 0.3
_FAMILY = {"PLA-CF": "PLA", "PETG-CF": "PETG", "PA-CF": "PA", "PPS-CF": "PPS"}


def compat(a: str, b: str) -> float:
    fa, fb = _FAMILY.get(a, a), _FAMILY.get(b, b)
    if fa == fb:
        return 1.0
    return COMPAT.get(frozenset((fa, fb)), COMPAT_DEFAULT)


def simulate(pg, seg_t0, seg_dt, mat, printer, ts: ThermalSettings, rate_scale=1.0,
             tool_mats=None, tool_nozzle=None) -> ThermalResult:
    """Simulate the heat history. tool_mats / tool_nozzle give each tool's material and
    nozzle temperature for multi-material prints; when omitted every tool is `mat`."""
    from .gcode import FEATURE_ID
    skip = {FEATURE_ID["Tool change"]}
    ext = (pg.e > 0) & ((pg.x1 != pg.x0) | (pg.y1 != pg.y0)) & ~np.isin(pg.feature, list(skip))
    idx = np.nonzero(ext)[0]
    xs = np.concatenate((pg.x0[idx], pg.x1[idx]))
    ys = np.concatenate((pg.y0[idx], pg.y1[idx]))
    xmin, xmax = np.percentile(xs, [0, 100])
    ymin, ymax = np.percentile(ys, [0, 100])
    span = max(xmax - xmin, ymax - ymin, 1.0)
    cell = max(0.6, span / ts.max_cells)
    gx0, gy0 = xmin - cell, ymin - cell
    nx = int((xmax - gx0) / cell) + 3
    ny = int((ymax - gy0) / cell) + 3
    ncell = nx * ny

    # --- per-tool properties ------------------------------------------------------
    seg_tool = getattr(pg, "tool", None)
    if seg_tool is None or len(seg_tool) != len(pg.x0):
        seg_tool = np.zeros(len(pg.x0), np.int16)
    ntool = int(seg_tool.max()) + 1 if len(seg_tool) else 1
    tool_mats = list(tool_mats or [])
    tool_nozzle = list(tool_nozzle or [])
    while len(tool_mats) < ntool:
        tool_mats.append(mat)
    while len(tool_nozzle) < ntool:
        tool_nozzle.append(ts.nozzle_c)
    RC = np.array([m.density * m.cp for m in tool_mats])
    KK = np.array([m.k for m in tool_mats])
    HOT = np.array([m.tg + m.hot_margin for m in tool_mats])
    TDEP = np.array([float(t) - ts.deposit_drop_c for t in tool_nozzle])
    names = [m.name for m in tool_mats]
    CMP = np.array([[compat(names[i], names[j]) for j in range(ntool)] for i in range(ntool)])
    support_like = np.zeros(len(FEATURE_ID) + 1, bool)
    for nme in ("Support", "Support interface", "Prime tower"):
        support_like[FEATURE_ID[nme]] = True
    support_feat = np.zeros(len(FEATURE_ID) + 1, bool)
    for nme in ("Support", "Support interface"):
        support_feat[FEATURE_ID[nme]] = True
    # Features that must not print in mid-air. Bridges are meant to; infill and
    # internal solid sit inside the part over sparse infill, so they are left out.
    must_rest = np.zeros(len(FEATURE_ID) + 1, bool)
    for nme in ("Outer wall", "Inner wall", "Overhang wall", "Bottom surface", "Top surface", "Gap infill"):
        must_rest[FEATURE_ID[nme]] = True
    bond_cache = {}

    def bond_model(nt, ot):
        # The higher-Tg side limits interdiffusion; the new road brings the heat.
        m = tool_mats[nt] if tool_mats[nt].tg >= tool_mats[ot].tg else tool_mats[ot]
        key = (m.name, round(TDEP[nt], 1))
        if key not in bond_cache:
            bond_cache[key] = BondModel(m, TDEP[nt], rate_scale)
        return bond_cache[key]

    # --- sample every extrusion segment at half-cell spacing -----------------
    L = np.hypot(pg.x1[idx] - pg.x0[idx], pg.y1[idx] - pg.y0[idx])
    nsamp = np.maximum(1, np.ceil(L / (0.5 * cell)).astype(np.int64))
    seg_of = np.repeat(np.arange(len(idx)), nsamp)
    start = np.cumsum(nsamp) - nsamp
    k = np.arange(len(seg_of)) - np.repeat(start, nsamp)
    frac = (k + 0.5) / np.repeat(nsamp, nsamp)
    gi = idx[seg_of]
    sx = pg.x0[gi] + (pg.x1[gi] - pg.x0[gi]) * frac
    sy = pg.y0[gi] + (pg.y1[gi] - pg.y0[gi]) * frac
    st = seg_t0[gi] + seg_dt[gi] * frac
    scell = ((sy - gy0) / cell).astype(np.int64) * nx + ((sx - gx0) / cell).astype(np.int64)
    slayer = pg.layer[gi]
    stool = seg_tool[gi].astype(np.int64)
    sfeat = pg.feature[gi].astype(np.int64)
    del sx, sy, k, frac, seg_of

    # Per-layer fan levels (time weighted) and layer heights.
    nl = pg.n_layers
    lw = np.bincount(pg.layer, weights=seg_dt, minlength=nl)
    fan_l = np.bincount(pg.layer, weights=seg_dt * pg.fan, minlength=nl) / np.maximum(lw, 1e-9)
    aux_l = np.bincount(pg.layer, weights=seg_dt * pg.aux, minlength=nl) / np.maximum(lw, 1e-9)

    # Column state
    T1 = np.full(ncell, ts.chamber_c)
    T2 = np.full(ncell, ts.chamber_c)
    tl = np.zeros(ncell)
    zt = np.zeros(ncell)
    filled = np.zeros(ncell, bool)
    h1c = np.full(ncell, printer.h_natural)   # top convection at last deposition
    hsc = np.zeros(ncell)                     # side loss factor at last deposition
    dzc = np.full(ncell, 2e-4)
    ctool = np.zeros(ncell, np.int64)         # tool that printed the column's top road
    cfeat = np.zeros(ncell, np.int64)         # its feature

    order = np.argsort(slayer, kind="stable")
    bounds = np.searchsorted(slayer[order], np.arange(nl + 1))

    res_cells, res_ti, res_til, res_bond, res_over, stats = [], [], [], [], [], []
    res_float, res_feat = [], []
    grid_tmp = np.zeros(ncell, np.float32)

    for li in range(nl):
        sel = order[bounds[li]:bounds[li + 1]]
        zl = pg.layer_z[li]
        dz_mm = max(pg.layer_h[li], 0.05)
        if len(sel) == 0:
            for lst in (res_cells, res_ti, res_til, res_bond, res_over, res_float, res_feat):
                lst.append(np.zeros(0, np.float32))
            stats.append(dict(layer=li, z=zl, n=0))
            continue
        cells_s = scell[sel]
        times_s = st[sel]
        # first visit time per cell in this layer
        o2 = np.lexsort((times_s, cells_s))
        cs = cells_s[o2]
        first = np.ones(len(cs), bool)
        first[1:] = cs[1:] != cs[:-1]
        cells = cs[first]
        tdep = times_s[o2][first]
        ntl = stool[sel][o2][first]
        nft = sfeat[sel][o2][first]

        # local fill fraction (3x3) -> exposure of thin features
        grid_tmp[:] = 0
        grid_tmp[cells] = 1
        g = grid_tmp.reshape(ny, nx)
        nb = g.copy()
        nb[1:, :] += g[:-1, :]; nb[:-1, :] += g[1:, :]
        nb[:, 1:] += g[:, :-1]; nb[:, :-1] += g[:, 1:]
        nfrac = np.clip(nb.reshape(-1)[cells] / W.neighbour_norm, 0.0, 1.0)

        dz = dz_mm * 1e-3
        h_top = printer.h_natural + printer.h_part_fan * fan_l[li] + printer.h_aux_fan * aux_l[li]
        side = (1.0 - nfrac) * W.side_area_gain * dz_mm / W.road_width_mm   # thin walls lose heat sideways
        air = ts.chamber_c + (ts.bed_c - ts.chamber_c) * W.bed_air_gain * np.exp(-zl / W.bed_air_decay_mm)

        # --- support check (read only; the heat model below is unchanged) -----
        # A cell rests on something when the layer just below (or a support top
        # within support_gap_mm) has material in it or in any of its 8 neighbours, which
        # allows overhangs up to about one cell (0.6 mm) per layer.
        floating = np.zeros(len(cells), bool)
        n_need = 0
        if li > 0:
            near = filled & (zt >= zl - 1.5 * dz_mm - 1e-3)
            sup_top = filled & support_like[cfeat] & (zt >= zl - dz_mm - W.support_gap_mm - 1e-3)
            rest = must_rest[nft]
            for k_, base in enumerate((near | sup_top, near & ~support_feat[cfeat])):
                gb = base.reshape(ny, nx)
                dil = gb.copy()
                dil[1:, :] |= gb[:-1, :]; dil[:-1, :] |= gb[1:, :]
                dil[:, 1:] |= gb[:, :-1]; dil[:, :-1] |= gb[:, 1:]
                dil[1:, 1:] |= gb[:-1, :-1]; dil[:-1, :-1] |= gb[1:, 1:]   # diagonals: corner steps
                dil[1:, :-1] |= gb[:-1, 1:]; dil[:-1, 1:] |= gb[1:, :-1]
                fl = rest & ~dil.reshape(-1)[cells]
                if k_ == 0:
                    # walls along the edge of a bridge hang from it: not mid-air
                    bridge_c = cells[nft == FEATURE_ID["Bridge"]]
                    if len(bridge_c) and fl.any():
                        grid_tmp[:] = 0
                        grid_tmp[bridge_c] = 1
                        bg = grid_tmp.reshape(ny, nx) > 0
                        bd = bg.copy()
                        bd[1:, :] |= bg[:-1, :]; bd[:-1, :] |= bg[1:, :]
                        bd[:, 1:] |= bg[:, :-1]; bd[:, :-1] |= bg[:, 1:]
                        bd[1:, 1:] |= bg[:-1, :-1]; bd[:-1, :-1] |= bg[1:, 1:]
                        bd[1:, :-1] |= bg[:-1, 1:]; bd[:-1, 1:] |= bg[1:, :-1]
                        fl = fl & ~bd.reshape(-1)[cells]
                    floating = fl
                else:
                    n_need = int(fl.sum())      # would float if the supports were taken away
        float_plate = floating & ~filled[cells]  # nothing anywhere below: support can stand on the plate
        sup = filled[cells]
        c_sup = cells[sup]
        t_il = np.full(len(cells), np.nan, np.float32)
        bond = np.full(len(cells), np.nan, np.float32)
        ti = np.full(len(cells), np.nan, np.float32)
        tau_i = np.ones(len(cells))
        mixed_weak = 0
        if len(c_sup):
            ot = ctool[c_sup]
            nt = ntl[sup]
            rc_o = RC[ot]
            k_o = KK[ot]
            dt = np.maximum(tdep[sup] - tl[c_sup], 0.0)
            zprev = zt[c_sup]
            d2 = np.clip(zprev, 0.2, ts.substrate_mm) * 1e-3
            dzp = dzc[c_sup]
            C1 = rc_o * dzp
            C2 = rc_o * d2
            G12 = k_o / (0.5 * (dzp + d2))
            G2b = k_o / np.maximum(zprev * 1e-3 - 0.5 * d2, 1e-4)
            h1 = h1c[c_sup] * (1.0 + hsc[c_sup])
            hs2 = h1c[c_sup] * hsc[c_sup] * (d2 / dzp) * 0.5
            a11 = -(h1 + G12) / C1
            a12 = G12 / C1
            a21 = G12 / C2
            a22 = -(G12 + G2b + hs2) / C2
            b1 = h1 * air / C1
            b2 = (G2b * ts.bed_c + hs2 * air) / C2
            det = a11 * a22 - a12 * a21
            e1 = -(a22 * b1 - a12 * b2) / det
            e2 = -(-a21 * b1 + a11 * b2) / det
            r1, r2 = _expm2_apply(a11, a12, a21, a22, dt, T1[c_sup] - e1, T2[c_sup] - e2)
            n1 = r1 + e1
            n2 = r2 + e2
            t_il[sup] = n1
            # merge old top into substrate (capacity-weighted)
            T2[c_sup] = (C1 * n1 + C2 * n2) / (C1 + C2)
            # interface time constant of the new road on this column
            k_n = KK[nt]
            G12n = k_n / (0.5 * (dz + d2))
            tau_i[sup] = (RC[nt] * dz) / (h_top * (1.0 + side[sup]) + G12n)
            bsup = np.empty(len(c_sup))
            tau_s = tau_i[sup]
            for a_t, b_t in {(int(x), int(y)) for x, y in zip(nt, ot)} if ntool > 1 else {(0, 0)}:
                gsel = (nt == a_t) & (ot == b_t) if ntool > 1 else slice(None)
                bsup[gsel] = bond_model(a_t, b_t).bond(n1[gsel], tau_s[gsel])
            cmp = CMP[nt, ot]
            bsup = np.minimum(bsup, cmp)
            bond[sup] = bsup
            hot_lim = HOT[ot]
            hot = n1 > hot_lim
            ti_v = np.where(hot, np.minimum(1.0, (n1 - hot_lim) / W.hot_ramp_c),
                            -np.clip((W.cold_bond_ok - bsup) / W.cold_ramp, 0.0, 1.0))
            # A deliberate interface (support on part or part on support in a
            # different material) is meant not to bond: leave it out of the index.
            # Part-on-part pairs that fuse poorly are reported once, as their own
            # "Mixed materials" finding, so they are left out of the index too.
            deliberate = (cmp < 1.0) & (support_like[nft[sup]] | support_like[cfeat[c_sup]])
            mixed_weak = int(np.sum((cmp < W.cold_bond_ok) & ~deliberate))
            ti_v = np.where(cmp < 1.0, np.nan, ti_v)
            ti[sup] = ti_v
        uns = ~sup
        c_uns = cells[uns]
        new_t = TDEP[ntl]
        if len(c_uns):
            T2[c_uns] = ts.bed_c if li == 0 else new_t[uns]
        T1[cells] = new_t
        tl[cells] = tdep
        zt[cells] = zl
        dzc[cells] = dz
        filled[cells] = True
        h1c[cells] = h_top
        hsc[cells] = side
        ctool[cells] = ntl
        cfeat[cells] = nft

        over = uns.copy() if li > 0 else np.zeros(len(cells), bool)
        res_cells.append(cells.astype(np.int32))
        res_ti.append(ti)
        res_til.append(t_il)
        res_bond.append(bond)
        res_over.append(over)
        res_float.append(floating)
        res_feat.append(nft.astype(np.uint8))
        v = ti[~np.isnan(ti)]
        tv = t_il[~np.isnan(t_il)]
        bv = bond[~np.isnan(ti)]
        st_ = dict(layer=li, z=zl, n=int(len(cells)),
                   area_mm2=float(len(cells) * cell * cell),
                   overhang_frac=float(over.mean()) if li > 0 else 0.0,
                   fan=float(fan_l[li]), aux=float(aux_l[li]), mixed_weak=mixed_weak,
                   tools=int(len(np.unique(ntl))),
                   float_mm2=float(floating.sum() * cell * cell),
                   float_plate_mm2=float(float_plate.sum() * cell * cell),
                   need_support_mm2=float(n_need * cell * cell),
                   bridge_mm2=float(np.sum(nft == FEATURE_ID["Bridge"]) * cell * cell),
                   support_mm2=float(np.sum(support_feat[nft]) * cell * cell))
        if floating.any():
            fc = cells[floating]
            st_.update(float_x=float(gx0 + (np.mean(fc % nx) + 0.5) * cell),
                       float_y=float(gy0 + (np.mean(fc // nx) + 0.5) * cell))
        if len(v):
            # one percentile call per array (the 50th equals np.median)
            vp = np.percentile(v, [5, 50, 95])
            tp = np.percentile(tv, [5, 50, 95])
            st_.update(ti_med=float(vp[1]), ti_p05=float(vp[0]), ti_p95=float(vp[2]),
                       cold_frac=float(np.mean(v < -W.ti_flag)), hot_frac=float(np.mean(v > W.ti_flag)),
                       til_med=float(tp[1]), til_p95=float(tp[2]), til_p05=float(tp[0]),
                       bond_mean=float(np.mean(bv)), bond_p05=float(np.percentile(bv, 5)))
        stats.append(st_)

    return ThermalResult(gx0, gy0, cell, nx, ny, res_cells, res_ti, res_til, res_bond, res_over, stats,
                         res_float, res_feat)
