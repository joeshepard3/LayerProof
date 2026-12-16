"""Motion-time model.

Trapezoidal velocity profile per segment with junction speeds set by the turn
angle (a junction-deviation style approximation) and a backward/forward pass so
each segment can actually reach its exit speed. Vectorised with numpy except
for the two passes, which are simple loops over the arrays.
"""
from __future__ import annotations

import numpy as np


def _limit_junctions(vj, a, length):
    """Backward pass (decelerate in time for the next junction), then forward pass
    (accelerate only so much within a segment).

    In squared speeds both passes are min-plus scans, w[i] = min(w[i], w[i+1] + c[i])
    and w[i+1] = min(w[i+1], w[i] + c[i]) with c = 2 a L, so each is a running minimum
    over prefix sums instead of a Python loop over every segment (same result to
    rounding; about 50x faster on a 580,000-move plate).
    """
    w = vj.astype(np.float64) ** 2
    c = 2.0 * a * length
    P = np.concatenate(([0.0], np.cumsum(c)))        # P[i] = sum of c[:i]
    # backward: w[i] = min over k >= i of (w[k] + P[k]) - P[i]
    w = np.minimum(w, np.minimum.accumulate((w + P)[::-1])[::-1] - P)
    # forward: w[m] = P[m] + min over k <= m of (w[k] - P[k])
    w = np.minimum(w, np.minimum.accumulate(w - P) + P)
    return np.sqrt(np.maximum(w, 0.0))


def _limit_junctions_loop(vj, a, length):
    """Reference version of _limit_junctions (kept for the test)."""
    vj = vj.copy()
    n = len(length)
    for i in range(n - 1, -1, -1):
        lim = np.sqrt(vj[i + 1] ** 2 + 2 * a[i] * length[i])
        if vj[i] > lim:
            vj[i] = lim
    for i in range(n):
        lim = np.sqrt(vj[i] ** 2 + 2 * a[i] * length[i])
        if vj[i + 1] > lim:
            vj[i + 1] = lim
    return vj


def segment_times(x0, y0, x1, y1, dz, f, accel, max_speed, max_accel, scv=5.0, e=None, jerk=0.0):
    """Return (time_s, length_mm, v_cruise) per segment."""
    dx = x1 - x0
    dy = y1 - y0
    length = np.sqrt(dx * dx + dy * dy + dz * dz)
    v = np.minimum(np.maximum(f, 0.1), max_speed)
    a = np.clip(accel, 100.0, max_accel)
    n = len(length)
    if n == 0:
        return np.zeros(0), length, v

    # Unit direction vectors (XY only matter for cornering).
    with np.errstate(invalid="ignore", divide="ignore"):
        lxy = np.sqrt(dx * dx + dy * dy)
        ux = np.where(lxy > 1e-9, dx / lxy, 0.0)
        uy = np.where(lxy > 1e-9, dy / lxy, 0.0)
    cos_t = np.ones(n)
    cos_t[1:] = ux[:-1] * ux[1:] + uy[:-1] * uy[1:]
    # Junction speed.
    vj = np.empty(n + 1)
    vj[0] = 0.0
    vj[n] = 0.0
    vprev = np.concatenate(([0.0], v[:-1]))
    vmin = np.minimum(vprev[1:], v[1:])
    if jerk and jerk > 0:
        # Classic (Marlin / Bambu slicer estimator) jerk: per-axis velocity jump <= jerk.
        dux = np.abs(ux[1:] - ux[:-1])
        duy = np.abs(uy[1:] - uy[:-1])
        du = np.maximum(dux, duy)
        with np.errstate(divide="ignore"):
            vjerk = np.where(du > 1e-9, jerk / np.maximum(du, 1e-9), np.inf)
        vj[1:n] = np.minimum(vmin, np.maximum(vjerk, np.minimum(jerk, vmin)))
    else:
        # Klipper-style: full speed when straight, scv floor on sharp corners.
        corner = np.clip((1.0 + cos_t) / 2.0, 0.0, 1.0)
        vj[1:n] = vmin * corner[1:] ** 1.5
        vj[1:n] = np.maximum(vj[1:n], np.minimum(scv, vmin))
    # Zero-length / z-only / pure-extruder segments are full stops.
    stop = lxy < 1e-6
    vj[:-1][stop] = 0.0
    vj[1:][stop] = 0.0

    vj = _limit_junctions(vj, a, length)
    L = length

    ve = np.minimum(vj[:-1], v)
    vx = np.minimum(vj[1:], v)
    d_acc = (v * v - ve * ve) / (2 * a)
    d_dec = (v * v - vx * vx) / (2 * a)
    cruise = d_acc + d_dec <= L
    t_cruise = (v - ve) / a + (v - vx) / a + (L - d_acc - d_dec) / v
    vp = np.sqrt(np.maximum((2 * a * L + ve * ve + vx * vx) / 2.0, 0.0))
    vp = np.maximum(vp, np.maximum(ve, vx))
    t_peak = (vp - ve) / a + (vp - vx) / a
    t = np.where(cruise, t_cruise, t_peak)
    # Extruder-only moves (retract/unretract): time from extruder feedrate.
    if e is not None:
        travel = np.maximum(length, np.abs(e))
    else:
        travel = length
    t = np.where(lxy < 1e-6, travel / np.minimum(np.maximum(f, 0.1), 200.0), t)
    return np.maximum(t, 0.0), length, v
