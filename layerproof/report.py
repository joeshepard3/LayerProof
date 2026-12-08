"""Self-contained HTML report (no internet, no external libraries)."""
from __future__ import annotations

import base64
import html
import json
import math
import os
import zlib
from datetime import datetime

import numpy as np

from . import __version__, SUPPORT_URL
from .weights import W


# Feature groups for the toolpath view (a spatial map, so at most three hues plus grey).
_GROUPS = {"Outer wall": 0, "Inner wall": 0, "Overhang wall": 0,
           "Sparse infill": 1, "Internal solid infill": 1, "Top surface": 1, "Bottom surface": 1,
           "Gap infill": 1, "Ironing": 1, "Bridge": 2, "Support": 3, "Support interface": 3}


def _feat_lut():
    from .gcode import FEATURES
    lut = np.full(256, 4, np.uint8)
    for i, n in enumerate(FEATURES):
        lut[i] = _GROUPS.get(n, 4)
    return lut


def _crop(th, margin=3):
    """Cell bounding box of everything printed, plus a margin: (x0, y0, x1, y1) inclusive."""
    xs0, ys0, xs1, ys1 = th.nx, th.ny, -1, -1
    for cells in th.layer_cells:
        if len(cells):
            x, y = cells % th.nx, cells // th.nx
            xs0, xs1 = min(xs0, int(x.min())), max(xs1, int(x.max()))
            ys0, ys1 = min(ys0, int(y.min())), max(ys1, int(y.max()))
    if xs1 < 0:
        return [0, 0, th.nx - 1, th.ny - 1]
    return [max(0, xs0 - margin), max(0, ys0 - margin), min(th.nx - 1, xs1 + margin), min(th.ny - 1, ys1 + margin)]


def _pack_maps(th, crop=None):
    """Per-layer cell ids + quantised TI, interlayer temperature and feature group
    (high bit = printing in mid-air), deflated + base64. Also a front side view:
    one row per layer, one value per X column (mean TI, 127 empty, 126 mid-air)."""
    crop = crop or _crop(th)
    lut = _feat_lut()
    cx0, cx1 = crop[0], crop[2]
    wx = cx1 - cx0 + 1
    parts, index, side = [], [], []
    off = 0
    nl = len(th.layer_cells)
    feats = th.layer_feat or [np.zeros(len(c), np.uint8) for c in th.layer_cells]
    floats = th.layer_float or [np.zeros(len(c), bool) for c in th.layer_cells]
    for cells, ti, til, over, ft, fl in zip(th.layer_cells, th.layer_ti, th.layer_til, th.layer_overhang, feats, floats):
        n = len(cells)
        q = np.where(np.isnan(ti), 127, np.clip(np.round(ti * 100), -100, 100)).astype(np.int8)
        if len(over):
            q = np.where(over, 126, q).astype(np.int8)
        t = np.where(np.isnan(til), 0, np.clip(np.round(til), 1, 255)).astype(np.uint8)
        g = lut[ft.astype(np.int64)] if len(ft) else np.zeros(0, np.uint8)
        if len(fl):
            g = (g | np.where(fl, 0x80, 0)).astype(np.uint8)
        # cells as delta-encoded sorted uint32 compress far better
        o = np.argsort(cells)
        c = cells[o].astype(np.int64)
        d = np.diff(np.concatenate(([0], c))).astype(np.uint32)
        parts += [d.tobytes(), q[o].tobytes(), t[o].tobytes(), g[o].tobytes()]
        index.append([off, n])
        off += n * 7
        row = np.full(wx, 127, np.int8)
        if n:
            x = (cells % th.nx).astype(np.int64) - cx0
            ok = (x >= 0) & (x < wx)
            has = np.bincount(x[ok], minlength=wx) > 0
            v = ~np.isnan(ti) & ok
            sm = np.bincount(x[v], weights=ti[v], minlength=wx)
            ct = np.bincount(x[v], minlength=wx)
            mean = np.where(ct > 0, sm / np.maximum(ct, 1), 0.0)
            row = np.where(has, np.clip(np.round(mean * 100), -100, 100), 127).astype(np.int8)
            if len(fl) and fl.any():
                fx = x[fl & ok]
                row[np.unique(fx)] = 126
        side.append(row.tobytes())
    raw = b"".join(parts)
    pack = lambda b: base64.b64encode(zlib.compress(b, 6)).decode("ascii")
    return pack(raw), index, dict(data=pack(b"".join(side)), w=wx, n=nl)


def _layer_rows(layers):
    keys = ["layer", "z", "time_s", "ti_med", "ti_p05", "ti_p95", "hot_frac", "cold_frac",
            "til_med", "til_p95", "bond_mean", "overhang_frac", "flow_p99", "fan", "n",
            "float_mm2", "bridge_mm2", "support_mm2", "area_mm2"]
    rows = []
    for s in layers:
        rows.append([round(float(s.get(k, float("nan"))), 4) if k in s else None for k in keys])
    return keys, rows


def build(analysis, opt=None, optimized_file=None, out_path=None) -> str:
    a = analysis
    s = dict(a.summary)
    keys, rows = _layer_rows(a.layers)
    crop = _crop(a.th)
    maps, idx, side = _pack_maps(a.th, crop)
    data = dict(
        version=__version__, generated=datetime.now().strftime("%Y-%m-%d %H:%M"),
        name=getattr(a, "display_name", None) or s["file"],
        summary=s, issues=a.issues, keys=keys, layers=rows,
        grid=dict(nx=a.th.nx, ny=a.th.ny, cell=a.th.cell, x0=a.th.grid_x0, y0=a.th.grid_y0, crop=crop),
        maps=maps, mapIndex=idx, side=side,
        material=dict(name=a.material.name, tg=a.material.tg, hot=a.material.tg + a.material.hot_margin),
        settings=dict(chamber=a.settings.chamber_c, bed=a.settings.bed_c, nozzle=a.settings.nozzle_c),
        support=SUPPORT_URL, floatMin=W.float_mm2,
    )
    if opt is not None:
        b = opt["after"]
        k2, rows2 = _layer_rows(b.layers)
        m2, i2, side2 = _pack_maps(b.th, crop)
        data["opt"] = dict(
            mode=opt["mode"], summary=b.summary, layers=rows2, maps=m2, mapIndex=i2, side=side2,
            factors=[round(float(x), 3) for x in opt["factors"]],
            fan=[round(float(x), 2) for x in opt["fan_scale"]],
            file=os.path.basename(optimized_file) if optimized_file else None,
            issues=b.issues,
        )
    payload = json.dumps(data, separators=(",", ":"), allow_nan=False, default=_clean)
    page = TEMPLATE.replace("__DATA__", payload.replace("</", "<\\/")).replace(
        "__TITLE__", html.escape(f"LayerProof report - {s['file']}"))
    if out_path:
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write(page)
    return page


def _clean(o):
    if isinstance(o, (np.floating,)):
        v = float(o)
        return None if math.isnan(v) or math.isinf(v) else v
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    return str(o)


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<style>
:root{--bg:#f6f6f4;--surface:#ffffff;--text:#191919;--text2:#666666;--line:#e3e3e0;--grid:#ececea;
--cold:#257de0;--hot:#ec4647;--mid:#efefef;--accent:#257de0;--over:#8d8d8d;
--good:#0aac23;--warn:#fbb315;--serious:#f18a59;--crit:#dc3c3d;--goodtext:#006c10}
@media (prefers-color-scheme:dark){:root{--bg:#111111;--surface:#191919;--text:#efefef;--text2:#9c9c9c;
--line:#2c2c2c;--grid:#262626;--cold:#338ced;--hot:#eb6263;--mid:#383838;--accent:#338ced;--over:#6a6a6a;--goodtext:#53c556}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:24px 20px 60px}
header{display:flex;align-items:center;gap:16px;flex-wrap:wrap;margin-bottom:18px}
.brand{font-weight:700;font-size:18px;letter-spacing:.2px}.brand span{color:var(--accent)}
.file{color:var(--text2);font-size:13px;word-break:break-all}
.card{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:18px;margin-bottom:16px}
h2{font-size:15px;margin:0 0 12px}h3{font-size:13px;margin:0 0 6px;color:var(--text2);font-weight:600}
.hero{display:grid;grid-template-columns:auto 1fr;gap:22px;align-items:center}
.score{font-size:54px;font-weight:700;line-height:1}.score small{font-size:16px;color:var(--text2);font-weight:500}
.grade{display:inline-block;margin-left:8px;font-size:20px;padding:2px 10px;border-radius:8px;border:1px solid var(--line)}
.outcome{font-size:18px;font-weight:600;margin-bottom:4px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-top:14px}
.tile{border:1px solid var(--line);border-radius:10px;padding:10px 12px}
.tile .k{font-size:12px;color:var(--text2)}.tile .v{font-size:20px;font-weight:650;margin-top:2px}
.tile .s{font-size:12px;color:var(--text2)}
.delta-good{color:var(--goodtext);font-weight:600}
.issue{display:grid;grid-template-columns:110px 1fr;gap:12px;padding:12px 0;border-top:1px solid var(--line)}
.issue:first-of-type{border-top:0}
.sev{display:inline-flex;align-items:center;gap:6px;font-size:12px;font-weight:600;height:24px}
.dot{width:10px;height:10px;border-radius:50%}
.issue .t{font-weight:600}.issue .d{color:var(--text2);margin:3px 0}.issue .f{font-size:13px}
.issue button{margin-top:6px}
button,select{font:inherit;font-size:13px;background:var(--surface);color:var(--text);border:1px solid var(--line);
border-radius:8px;padding:5px 10px;cursor:pointer}button:hover{border-color:var(--accent)}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.chart{position:relative;width:100%}.chart canvas{width:100%;display:block}
.tip{position:absolute;pointer-events:none;background:var(--surface);border:1px solid var(--line);border-radius:8px;
padding:8px 10px;font-size:12px;box-shadow:0 4px 14px rgba(0,0,0,.18);display:none;white-space:nowrap;z-index:5}
.legend{display:flex;gap:14px;flex-wrap:wrap;font-size:12px;color:var(--text2);margin-top:8px;align-items:center}
.sw{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:5px;vertical-align:-2px}
.grad{width:160px;height:10px;border-radius:5px;background:linear-gradient(90deg,var(--cold),var(--mid),var(--hot))}
.viewer3{display:grid;grid-template-columns:150px minmax(0,1fr) 250px;gap:16px}
@media(max-width:1000px){.viewer3{grid-template-columns:120px minmax(0,1fr)}.viewer3>div:last-child{grid-column:1/-1}}
@media(max-width:620px){.viewer3{grid-template-columns:minmax(0,1fr)}.hero{grid-template-columns:1fr}.sidecol canvas{height:200px}.ctl{flex-wrap:wrap}}
.sidecol canvas{width:100%;height:420px;display:block;border-radius:8px;background:var(--bg);cursor:ns-resize;touch-action:none}
.maps{display:grid;gap:10px}.maps.two{grid-template-columns:1fr 1fr}
.mapbox{position:relative;background:var(--bg);border-radius:10px;overflow:hidden}
.mapbox canvas{display:block;margin:0 auto;max-width:100%;max-height:62vh;image-rendering:pixelated}
.maplab{position:absolute;left:8px;top:6px;font-size:12px;color:var(--text2);pointer-events:none}
input[type=range]{flex:1;width:auto;min-width:120px}
.ctl{flex-wrap:wrap}.lnum{font-size:12px;color:var(--text2);text-align:right;white-space:nowrap}
.pname{font-weight:650;font-size:16px}
.todo h2{display:flex;align-items:center;gap:8px}
.todo ol{margin:0;padding-left:22px}.todo li{margin:0 0 10px}.todo li .f{color:var(--text2);font-size:13px;margin-top:2px}
.todo .good{display:flex;gap:12px;align-items:center}.todo .big{font-size:22px;color:var(--good)}
.todo button{margin-top:4px}
:root{--f-wall:#257de0;--f-bridge:#f47230;--f-sup:#00b894}
@media (prefers-color-scheme:dark){:root{--f-wall:#338ced;--f-bridge:#e76624;--f-sup:#00a888}}
.kv{display:grid;grid-template-columns:1fr auto;gap:4px 10px;font-size:13px}.kv div:nth-child(odd){color:var(--text2)}
table{border-collapse:collapse;width:100%;font-size:12px}th,td{padding:4px 6px;border-bottom:1px solid var(--line);text-align:right}
th:first-child,td:first-child{text-align:left}details summary{cursor:pointer;color:var(--text2)}
.muted{color:var(--text2);font-size:12px}.seg{display:inline-flex;border:1px solid var(--line);border-radius:8px;overflow:hidden}
.seg button{border:0;border-radius:0}.seg button.on{background:var(--accent);color:#fff}
footer{color:var(--text2);font-size:12px;margin-top:20px}
</style></head><body><div class="wrap">
<header><div class="brand">Layer<span>Proof</span></div><div><div class="pname" id="pname"></div><div class="file" id="file"></div></div></header>

<section class="card hero">
  <div><div class="score" id="score"></div><div class="muted" style="margin-top:6px">Print health score</div></div>
  <div><div class="outcome" id="outcome"></div><div class="muted" id="outsub"></div>
  <div class="tiles" id="tiles"></div></div>
</section>

<section class="card todo" id="todo"></section>

<section class="card" id="optcard" style="display:none"><h2>Optimization</h2><div class="tiles" id="optTiles"></div>
<p class="muted" id="optNote"></p></section>

<section class="card" id="viewerCard"><div class="row" style="justify-content:space-between">
<h2 style="margin:0">Layer viewer</h2>
<div class="row"><div class="seg" id="modeSel"><button data-m="heat" class="on">Heat</button><button data-m="feat">Toolpaths</button></div><div class="seg" id="setSel2"></div></div></div>
<div class="viewer3" style="margin-top:12px">
 <div class="sidecol"><canvas id="side" aria-label="Side view of every layer; drag to choose a layer"></canvas>
  <div class="muted" style="margin-top:6px">Front view, every layer. Drag to scrub. Ticks mark findings.</div></div>
 <div><div class="maps" id="maps"><div class="mapbox"><canvas id="map"></canvas><div class="tip" id="tip3"></div><div class="maplab" id="lab1"></div></div>
  <div class="mapbox" id="mapbox2" style="display:none"><canvas id="map2"></canvas><div class="maplab" id="lab2"></div></div></div>
  <div class="row ctl" style="margin-top:10px"><button id="play" aria-label="Play through the layers">Play</button><button id="prev" aria-label="Previous layer">&#9664;</button>
  <input type="range" id="slider" min="1" value="1" aria-label="Layer"><button id="next" aria-label="Next layer">&#9654;</button><span class="lnum" id="lnum"></span></div>
  <div class="legend" id="mapLegend"></div></div>
 <div><h3 id="lhead"></h3><div class="kv" id="lkv"></div></div>
</div>
<p class="muted" style="margin:10px 0 0">Keys (after clicking the viewer): arrows one layer, Page Up / Page Down ten, Home / End first and last.</p></section>

<section class="card"><h2 id="issHead">Findings</h2><div id="issues"></div></section>

<section class="card"><div class="row" style="justify-content:space-between">
<h2 style="margin:0">Thermal index by layer</h2>
<div class="seg" id="setSel1"></div></div>
<p class="muted">Below zero: the layer underneath has cooled too far, so bonding is weak. Above zero: it is still soft when covered, so it sags or curls. The line is the median; the band covers 90% of the layer.</p>
<div class="chart"><canvas id="tiChart" height="240"></canvas><div class="tip" id="tip1"></div></div>
</section>

<section class="card"><h2>Layer time (s)</h2>
<div class="chart"><canvas id="ltChart" height="170"></canvas><div class="tip" id="tip2"></div></div>
<div class="legend" id="ltLegend"></div></section>

<section class="card"><h2>Print details</h2><div class="kv" id="details" style="max-width:560px"></div>
<details style="margin-top:14px"><summary>Layer table</summary><div style="overflow:auto;max-height:420px;margin-top:8px"><table id="ltable"></table></div></details>
<details style="margin-top:10px"><summary>How LayerProof works</summary><div class="muted" style="margin-top:8px;max-width:820px">
Everything runs on your computer. The G-code is never uploaded. LayerProof rebuilds every move with a motion model (acceleration, cornering, flow) and times it.
It then follows each column of the part on a fine grid with a two-node heat model: convection from the fans, conduction into the layers below, and heat loss from thin walls.
When a new layer lands, it records how hot the layer underneath still is. Interlayer bond strength is estimated from polymer interdiffusion at the interface (a reptation healing model).
Overheating is flagged when the layer underneath is above the material's softening limit. The optimizer changes speed layer by layer, and only on internal features, so surface finish does not change.
Every speed-up is capped by the hotend flow limit. Where the material needs it, the optimizer also lowers the fan on cold layers. It re-simulates the result, and reverts any layer that got worse.
The model is set from engineering design points, not measured on your spool. Treat the numbers as relative risk, and confirm critical parts with a test print.</div></details>
</section>
<footer id="foot"></footer>
</div>
<script>
const D=__DATA__;
const $=id=>document.getElementById(id);
const css=n=>getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const fmtT=s=>{if(s==null)return'n/a';s=Math.round(s);const h=Math.floor(s/3600),m=Math.round((s%3600)/60);return h?`${h} h ${m} min`:`${m} min`};
const pct=x=>x==null?'n/a':(100*x).toFixed(0)+'%';
const S=D.summary;const K={};D.keys.forEach((k,i)=>K[k]=i);
const ml=String(S.material_label||'');
$('pname').textContent=D.name||S.file;
$('file').textContent=[D.name&&D.name!==S.file?S.file:null,S.printer_label,ml.toLowerCase().includes(String(S.material).toLowerCase())?ml:(ml+' ('+S.material+' model)')].filter(Boolean).join('  |  ');
$('score').innerHTML=Math.round(S.score)+'<small>/100</small><span class="grade">'+S.grade+'</span>';
$('outcome').textContent=S.outcome;
$('outsub').textContent=`${S.layers} layers, ${S.height_mm.toFixed(1)} mm tall, footprint ${S.footprint_mm[0]} x ${S.footprint_mm[1]} mm. Analysed locally in ${S.analysis_s.toFixed(1)} s.`;
function tile(k,v,s){return `<div class="tile"><div class="k">${k}</div><div class="v">${v}</div>${s?`<div class="s">${s}</div>`:''}</div>`}
function supportTile(){if(S.support_g==null)return '';
 if(S.needs_support)return tile('Support','<span style="color:var(--crit)">Needed</span>','Some walls print in mid-air');
 if(S.support_g>0.1)return tile('Support',S.support_g.toFixed(0)+' g',`${S.support_pct.toFixed(0)}% of material`+(S.support_unneeded?', may not be needed':''));
 return tile('Support','None needed','Nothing prints in mid-air')}
$('tiles').innerHTML=[
 tile('Print time',fmtT(S.time_s),S.slicer_time_s?('Slicer says '+fmtT(S.slicer_time_s)):''),
 tile('Thermal quality',S.thermal_score.toFixed(0)+'/100',`${Math.max(0,100-S.cold_pct-S.hot_pct).toFixed(0)}% of the part in the safe range`),
 tile('Layer bond (avg)',pct(S.bond_mean),S.weakest_layer&&S.weakest_bond<0.95?`Weakest: layer ${S.weakest_layer} at ${pct(S.weakest_bond)}`:''),
 supportTile(),
 tile('Warping risk',S.warp_risk[0].toUpperCase()+S.warp_risk.slice(1),'Index '+S.warp_index.toFixed(2)),
 tile('Filament',S.grams.toFixed(0)+' g',S.volume_cm3.toFixed(1)+' cm³'),
 tile('Cost to print','$'+S.cost_total.toFixed(2),`Filament $${S.cost_filament.toFixed(2)}, power $${S.cost_power.toFixed(2)}`)
].join('');
// ---------- optimisation
const O=D.opt;let cur='before';
if(O){$('optcard').style.display='';const A=O.summary;const dt=S.time_s-A.time_s;
 $('optTiles').innerHTML=[
  tile('Print time',fmtT(A.time_s),`<span class="${dt>0?'delta-good':''}">${dt>=0?'Saves ':'Adds '}${fmtT(Math.abs(dt))} (${dt>=0?'-':'+'}${Math.abs(100*dt/S.time_s).toFixed(1)}%)</span>`),
  tile('Thermal quality',A.thermal_score.toFixed(0)+'/100',`was ${S.thermal_score.toFixed(0)}`),
  tile('Layer bond (avg)',pct(A.bond_mean),`was ${pct(S.bond_mean)}`),
  tile('Hot / cold area',`${A.hot_pct.toFixed(1)}% / ${A.cold_pct.toFixed(1)}%`,`was ${S.hot_pct.toFixed(1)}% / ${S.cold_pct.toFixed(1)}%`),
 ].join('');
 const up=O.factors.filter(f=>f>1.001).length,dn=O.factors.filter(f=>f<0.999).length,fan=O.fan.filter(f=>f<1).length;
 $('optNote').textContent=`Mode: ${O.mode}. ${up} layers sped up on internal features only, ${dn} layers slowed for cooling`+(fan?`, part fan lowered on ${fan} layers`:'')+'. '+(O.file?('Optimized file: '+O.file+'.'):'');
 $('setSel1').innerHTML='<button data-v="before" class="on">Original</button><button data-v="after">Optimized</button>';
 $('setSel2').innerHTML='<button data-v="before" class="on">Original</button><button data-v="after">Optimized</button><button data-v="both">Side by side</button>';
 for(const id of ['setSel1','setSel2'])$(id).addEventListener('click',e=>{const v=e.target.dataset.v;if(!v)return;cur=v;
  document.querySelectorAll('#setSel1 button,#setSel2 button').forEach(b=>b.classList.toggle('on',b.dataset.v===v||(v==='both'&&b.dataset.v==='after'&&b.parentElement.id==='setSel1')));drawAll();});
}
const useAfter=()=>cur!=='before'&&!!O;
const rows=()=>useAfter()?O.layers:D.layers;
// ---------- what to do
const cap=t=>t?t[0].toUpperCase()+t.slice(1):t;
const OPTCAT=['Overheating','Weak layer bonding','Flow limit'];
function drawTodo(){const all=useAfter()?O.issues:D.issues;const list=all.filter(i=>i.severity!=='low');const minor=all.length-list.length;
 const btn=it=>it.layers.length?`<button data-l="${it.layers[0]}">Show layer ${it.layers[0]+1}</button>`:'';
 if(!list.length){$('todo').innerHTML=`<h2>What to do</h2><div class="good"><span class="big">&#10003;</span><div><div class="t" style="font-weight:600">Good to print as sliced.</div><div class="muted">No high or medium risks found.${minor?` ${minor} minor note${minor>1?'s':''} under Findings.`:''}</div></div></div>`}
 else{const top=list.slice(0,3);
  $('todo').innerHTML=`<h2>What to do</h2><ol>`+top.map(it=>{const s=SEV[it.severity];return `<li><b><span style="color:${s[0]}">${s[2]}</span> ${it.title}.</b><div class="f">${cap(it.fix)}</div>${btn(it)}</li>`}).join('')+`</ol>`+
  (list.length>3?`<div class="muted">${list.length-3} more under Findings.</div>`:'')+
  (!O&&list.some(i=>OPTCAT.includes(i.category))?`<p class="muted" style="margin:8px 0 0">Speed and cooling items can be fixed for you: check this file again with <b>Check + optimize</b>. LayerProof only changes internal features and stays inside the flow limit.</p>`:'')}
 $('todo').querySelectorAll('button[data-l]').forEach(b=>b.onclick=()=>{setLayer(+b.dataset.l+1);$('viewerCard').scrollIntoView({behavior:'smooth',block:'start'})});}
// ---------- issues
const SEV={high:['var(--crit)','High','&#9650;'],medium:['var(--serious)','Medium','&#9679;'],low:['var(--warn)','Low','&#9632;']};
function drawIssues(){const list=useAfter()?O.issues:D.issues;
 $('issHead').textContent=list.length?`Findings (${list.length})`:'Findings';
 $('issues').innerHTML=list.length?list.map((it,i)=>{const s=SEV[it.severity];return `<div class="issue"><div><span class="sev"><span style="color:${s[0]}">${s[2]}</span>${s[1]}</span><div class="muted">${it.category}</div></div>
 <div><div class="t">${it.title}</div><div class="d">${it.detail}</div><div class="f"><b>Fix:</b> ${cap(it.fix)}</div>${it.layers.length?`<button data-l="${it.layers[0]}">Show layer ${it.layers[0]+1}</button>`:''}</div></div>`}).join('')
 :'<div class="issue"><div><span class="sev"><span style="color:var(--good)">&#10003;</span>Clear</span></div><div><div class="t">No significant risks found</div><div class="d">Thermal history, bonding, support, flow and warping all sit inside the model\'s limits.</div></div></div>';
 $('issues').querySelectorAll('button[data-l]').forEach(b=>b.onclick=()=>{setLayer(+b.dataset.l+1);$('viewerCard').scrollIntoView({behavior:'smooth',block:'start'})});}
// ---------- canvas helpers
function setup(cv){const r=devicePixelRatio||1,w=cv.clientWidth;if(!cv.dataset.h)cv.dataset.h=cv.getAttribute('height');const h=+cv.dataset.h;cv.width=w*r;cv.height=h*r;cv.style.height=h+'px';const c=cv.getContext('2d');c.setTransform(r,0,0,r,0,0);return [c,w,h]}
const PAD={l:44,r:12,t:10,b:26};
function axes(c,w,h,n,ymin,ymax,yt,fmt){c.strokeStyle=css('--grid');c.fillStyle=css('--text2');c.lineWidth=1;c.font='11px system-ui';
 for(const v of yt){const y=PAD.t+(h-PAD.t-PAD.b)*(1-(v-ymin)/(ymax-ymin));c.beginPath();c.moveTo(PAD.l,y+.5);c.lineTo(w-PAD.r,y+.5);c.stroke();c.textAlign='right';c.fillText(fmt(v),PAD.l-6,y+4)}
 c.textAlign='center';const step=Math.max(1,Math.ceil(n/8));for(let i=0;i<n;i+=step){c.fillText(i+1,xpos(i,w,n),h-8)}}
const xpos=(i,w,n)=>PAD.l+(w-PAD.l-PAD.r)*(n<=1?.5:(i/(n-1)));
const ypos=(v,h,a,b)=>PAD.t+(h-PAD.t-PAD.b)*(1-(v-a)/(b-a));
function tiChart(){const cv=$('tiChart');const [c,w,h]=setup(cv);const R=rows(),n=R.length;
 axes(c,w,h,n,-1,1,[-1,-.5,0,.5,1],v=>v==0?'0':v.toFixed(1));
 c.fillStyle=css('--text2');c.textAlign='left';c.fillText('too hot',PAD.l+4,PAD.t+12);c.fillText('too cold',PAD.l+4,h-PAD.b-6);
 // band
 c.beginPath();let st=false;R.forEach((r,i)=>{if(r[K.ti_p95]==null)return;const x=xpos(i,w,n),y=ypos(r[K.ti_p95],h,-1,1);st?c.lineTo(x,y):(c.moveTo(x,y),st=true)});
 for(let i=n-1;i>=0;i--){const r=R[i];if(r[K.ti_p05]==null)continue;c.lineTo(xpos(i,w,n),ypos(r[K.ti_p05],h,-1,1))}
 c.closePath();c.globalAlpha=.18;c.fillStyle=css('--accent');c.fill();c.globalAlpha=1;
 c.strokeStyle=css('--text2');c.setLineDash([3,3]);c.beginPath();c.moveTo(PAD.l,ypos(0,h,-1,1)+.5);c.lineTo(w-PAD.r,ypos(0,h,-1,1)+.5);c.stroke();c.setLineDash([]);
 c.strokeStyle=css('--accent');c.lineWidth=2;c.beginPath();st=false;R.forEach((r,i)=>{if(r[K.ti_med]==null)return;const x=xpos(i,w,n),y=ypos(r[K.ti_med],h,-1,1);st?c.lineTo(x,y):(c.moveTo(x,y),st=true)});c.stroke();
 hover(cv,$('tip1'),n,w,i=>{const r=R[i];return `<b>Layer ${i+1}</b> · z ${r[K.z].toFixed(2)} mm<br>Thermal index ${r[K.ti_med]==null?'n/a':r[K.ti_med].toFixed(2)} (90%: ${r[K.ti_p05]==null?'':r[K.ti_p05].toFixed(2)} to ${r[K.ti_p95]==null?'':r[K.ti_p95].toFixed(2)})<br>Layer below when covered: ${r[K.til_med]==null?'n/a':r[K.til_med].toFixed(0)+' °C'}<br>Hot ${pct(r[K.hot_frac])}, cold ${pct(r[K.cold_frac])}, bond ${pct(r[K.bond_mean])}`},i=>{const r=R[i];return r[K.ti_med]==null?null:ypos(r[K.ti_med],h,-1,1)});}
function ltChart(){const cv=$('ltChart');const [c,w,h]=setup(cv);const A=D.layers,B=O?O.layers:null,n=A.length;
 let mx=0;A.forEach(r=>mx=Math.max(mx,r[K.time_s]));if(B)B.forEach(r=>mx=Math.max(mx,r[K.time_s]));mx=niceMax(mx);
 axes(c,w,h,n,0,mx,[0,mx/2,mx],v=>v.toFixed(0));
 const line=(R,col)=>{c.strokeStyle=col;c.lineWidth=2;c.beginPath();R.forEach((r,i)=>{const x=xpos(i,w,n),y=ypos(r[K.time_s],h,0,mx);i?c.lineTo(x,y):c.moveTo(x,y)});c.stroke()};
 line(A,css('--text2'));if(B)line(B,css('--accent'));
 $('ltLegend').innerHTML=B?'<span><span class="sw" style="background:var(--text2)"></span>Original</span><span><span class="sw" style="background:var(--accent)"></span>Optimized</span>':'';
 hover(cv,$('tip2'),n,w,i=>`<b>Layer ${i+1}</b><br>Original ${A[i][K.time_s].toFixed(1)} s`+(B?`<br>Optimized ${B[i][K.time_s].toFixed(1)} s`:''),i=>ypos((B||A)[i][K.time_s],h,0,mx));}
function niceMax(v){if(v<=0)return 1;const p=Math.pow(10,Math.floor(Math.log10(v)));for(const m of [1,2,2.5,5,10])if(m*p>=v)return m*p;return v}
function hover(cv,tip,n,w,html,yf){const box=cv.parentElement;let ov=box.querySelector('.ov');
 cv.onmousemove=e=>{const b=cv.getBoundingClientRect();const x=e.clientX-b.left;let i=Math.round((x-PAD.l)/(w-PAD.l-PAD.r)*(n-1));i=Math.max(0,Math.min(n-1,i));
  tip.innerHTML=html(i);tip.style.display='block';const tx=Math.min(x+14,b.width-tip.offsetWidth-4);tip.style.left=Math.max(4,tx)+'px';tip.style.top='8px';
  drawCross(cv,i,n,w,yf(i))};cv.onmouseleave=()=>{tip.style.display='none';drawAll(true)}; cv.onclick=e=>{const b=cv.getBoundingClientRect();let i=Math.round((e.clientX-b.left-PAD.l)/(w-PAD.l-PAD.r)*(n-1));setLayer(Math.max(0,Math.min(n-1,i))+1)}}
let crossBusy=false;
function drawCross(cv,i,n,w,y){if(crossBusy)return;crossBusy=true;requestAnimationFrame(()=>{crossBusy=false; const keep=cv.onmousemove;(cv.id==='tiChart'?tiChartDraw:ltChartDraw)();cv.onmousemove=keep;const c=cv.getContext('2d');const h=+cv.dataset.h;const x=xpos(i,w,n);
 c.strokeStyle=css('--text2');c.lineWidth=1;c.beginPath();c.moveTo(x+.5,PAD.t);c.lineTo(x+.5,h-PAD.b);c.stroke();
 if(y!=null){c.fillStyle=css('--accent');c.strokeStyle=css('--surface');c.lineWidth=2;c.beginPath();c.arc(x,y,4.5,0,7);c.fill();c.stroke()}})}
function tiChartDraw(){const cv=$('tiChart');const mm=cv.onmousemove,ml=cv.onmouseleave,mc=cv.onclick;tiChart();cv.onmousemove=mm;cv.onmouseleave=ml;cv.onclick=mc}
function ltChartDraw(){const cv=$('ltChart');const mm=cv.onmousemove,ml=cv.onmouseleave,mc=cv.onclick;ltChart();cv.onmousemove=mm;cv.onmouseleave=ml;cv.onclick=mc}
// ---------- layer viewer
async function inflate(b64){const bin=Uint8Array.from(atob(b64),c=>c.charCodeAt(0));
 const ds=new DecompressionStream('deflate');const buf=await new Response(new Blob([bin]).stream().pipeThrough(ds)).arrayBuffer();return buf}
const MAPS={};let layerNo=1,mode='heat',playing=null,viewerActive=false;
const NL=D.layers.length;
async function loadMaps(){MAPS.before={buf:await inflate(D.maps),idx:D.mapIndex,side:D.side?new Int8Array(await inflate(D.side.data)):null};
 if(O)MAPS.after={buf:await inflate(O.maps),idx:O.mapIndex,side:O.side?new Int8Array(await inflate(O.side.data)):null};}
function hex2rgb(h){h=h.replace('#','');if(h.length===3)h=h.split('').map(x=>x+x).join('');return [0,2,4].map(i=>parseInt(h.substr(i,2),16))}
function mix(a,b,t){return [0,1,2].map(i=>Math.round(a[i]+(b[i]-a[i])*t))}
function layerData(set,li){const M=MAPS[set];if(!M)return null;const [off,n]=M.idx[li];const dv=new DataView(M.buf);
 const cells=new Uint32Array(n);let acc=0;for(let k=0;k<n;k++){acc+=dv.getUint32(off+4*k,true);cells[k]=acc}
 const ti=new Int8Array(M.buf,off+4*n,n);const til=new Uint8Array(M.buf,off+5*n,n);const ft=new Uint8Array(M.buf,off+6*n,n);return {cells,ti,til,ft}}
const GROUP=['Wall','Infill or surface','Bridge','Support','Skirt, brim or other'];
function palette(){const bg=hex2rgb(css('--bg')),t2=hex2rgb(css('--text2'));
 return {bg,cold:hex2rgb(css('--cold')),hot:hex2rgb(css('--hot')),mid:hex2rgb(css('--mid')),ov:hex2rgb(css('--over')),crit:hex2rgb(css('--crit')),
  feat:[hex2rgb(css('--f-wall')),mix(bg,t2,.38),hex2rgb(css('--f-bridge')),hex2rgb(css('--f-sup')),mix(bg,t2,.18)],prev:mix(bg,hex2rgb(css('--mid')),.5),t2}}
function cellColor(P,q,f){if(f&0x80)return P.crit;
 if(mode==='feat')return P.feat[f&0x7f]||P.feat[4];
 if(q===126)return P.ov;if(q===127)return P.mid;const t=q/100;return t<0?mix(P.mid,P.cold,Math.min(1,-t)):mix(P.mid,P.hot,Math.min(1,t))}
function paint(cv,set,li){const G=D.grid,cr=G.crop||[0,0,G.nx-1,G.ny-1];const cw=cr[2]-cr[0]+1,ch=cr[3]-cr[1]+1;
 const L=layerData(set,li);if(!L)return null;const P=palette();
 const sc=Math.max(1,Math.floor(Math.min(1100/cw,900/ch)));cv.width=cw*sc;cv.height=ch*sc;const c=cv.getContext('2d');
 const img=c.createImageData(cw,ch);const d=img.data;
 for(let i=0;i<d.length;i+=4){d[i]=P.bg[0];d[i+1]=P.bg[1];d[i+2]=P.bg[2];d[i+3]=255}
 const put=(cell,col)=>{const x=cell%G.nx-cr[0],y=ch-1-(Math.floor(cell/G.nx)-cr[1]);if(x<0||y<0||x>=cw||y>=ch)return;const p=(y*cw+x)*4;d[p]=col[0];d[p+1]=col[1];d[p+2]=col[2]};
 if(li>0){const Pv=layerData(set,li-1);for(const cell of Pv.cells)put(cell,P.prev)}
 for(let k=0;k<L.cells.length;k++)put(L.cells[k],cellColor(P,L.ti[k],L.ft[k]));
 const tmp=document.createElement('canvas');tmp.width=cw;tmp.height=ch;tmp.getContext('2d').putImageData(img,0,0);
 c.imageSmoothingEnabled=false;c.drawImage(tmp,0,0,cv.width,cv.height);
 // ring the mid-air cells so they read without colour
 c.strokeStyle=css('--text');c.lineWidth=Math.max(1,sc/4);
 for(let k=0;k<L.cells.length;k++)if(L.ft[k]&0x80){const cell=L.cells[k];const x=cell%G.nx-cr[0],y=ch-1-(Math.floor(cell/G.nx)-cr[1]);c.strokeRect(x*sc+.5,y*sc+.5,sc-1,sc-1)}
 return {L,cr,cw,ch}}
function legend(){const P=palette();const sw=c=>`<span class="sw" style="background:rgb(${c.join(',')})"></span>`;
 const mid=`<span>${sw(P.crit)}Prints in mid-air (needs support)</span>`;
 $('mapLegend').innerHTML=mode==='feat'?GROUP.map((g,i)=>`<span>${sw(P.feat[i])}${g}</span>`).join('')+mid:
  `<span>Too cold</span><span class="grad"></span><span>Too hot</span><span>${sw(P.ov)}Bridge or overhang</span>`+mid+`<span>${sw(P.prev)}Layer below</span>`}
function drawMap(){const two=cur==='both'&&O;$('maps').classList.toggle('two',!!two);$('mapbox2').style.display=two?'':'none';
 const set=useAfter()&&!two?'after':'before';const li=layerNo-1;const r1=paint($('map'),set,li);if(!r1)return;
 $('lab1').textContent=two?'Original':(O?(set==='after'?'Optimized':'Original'):'');
 if(two){paint($('map2'),'after',li);$('lab2').textContent='Optimized'}
 legend();
 const R=rows()[li];$('lhead').textContent=`Layer ${layerNo} of ${NL} · z ${R[K.z].toFixed(2)} mm`;$('lnum').textContent=`${layerNo} / ${NL}`;
 const mm=v=>v==null?'n/a':v.toFixed(0)+' mm²';
 $('lkv').innerHTML=[['Layer time',R[K.time_s].toFixed(1)+' s'],['Thermal index (median)',R[K.ti_med]==null?'n/a':R[K.ti_med].toFixed(2)],
 ['Layer below when covered',R[K.til_med]==null?'n/a':R[K.til_med].toFixed(0)+' °C (95%: '+R[K.til_p95].toFixed(0)+' °C)'],
 ['Softening limit',D.material.hot.toFixed(0)+' °C'],['Bond (avg)',pct(R[K.bond_mean])],['Too hot',pct(R[K.hot_frac])],['Too cold',pct(R[K.cold_frac])],
 ['Area printed',mm(R[K.area_mm2])],['In mid-air',!R[K.float_mm2]?'none':R[K.float_mm2]>=(D.floatMin||5)?`<b style="color:var(--crit)">${mm(R[K.float_mm2])}</b>`:mm(R[K.float_mm2])+' (small, prints fine)'],['Bridged',mm(R[K.bridge_mm2])],['Support',mm(R[K.support_mm2])],
 ['Peak flow',R[K.flow_p99].toFixed(1)+' mm³/s'],['Part fan',pct(R[K.fan])]].concat(O?[['Speed factor',O.factors[li].toFixed(2)+'x']]:[])
 .map(([k,v])=>`<div>${k}</div><div>${v}</div>`).join('');
 const cv=$('map'),G=D.grid,{L,cr,cw,ch}=r1;
 cv.onmousemove=e=>{const b=cv.getBoundingClientRect();const gx=cr[0]+Math.floor((e.clientX-b.left)/b.width*cw),gy=cr[1]+ch-1-Math.floor((e.clientY-b.top)/b.height*ch);const cell=gy*G.nx+gx;
  let lo=0,hi=L.cells.length-1,f=-1;while(lo<=hi){const m=(lo+hi)>>1;if(L.cells[m]===cell){f=m;break}if(L.cells[m]<cell)lo=m+1;else hi=m-1}
  const tip=$('tip3');if(f<0){tip.style.display='none';return}const q=L.ti[f],ft=L.ft[f];
  tip.innerHTML=`X ${(G.x0+(gx+.5)*G.cell).toFixed(1)} Y ${(G.y0+(gy+.5)*G.cell).toFixed(1)} mm · ${GROUP[ft&0x7f]||''}<br>`+
   (ft&0x80?'<b>Prints in mid-air: nothing under it</b><br>':'')+(q===126?'Bridge or overhang (no layer below)':q===127?'First layer':`Thermal index ${(q/100).toFixed(2)}<br>Layer below ${L.til[f]} °C when covered`);
  tip.style.display='block';tip.style.left=Math.min(e.clientX-b.left+14,b.width-tip.offsetWidth-4)+'px';tip.style.top=(e.clientY-b.top+14)+'px'};
 cv.onmouseleave=()=>$('tip3').style.display='none';
 drawSide();}
// side view: one row per layer (layer 1 at the bottom), X across; doubles as a vertical slider
function drawSide(){const cv=$('side');const M=MAPS[useAfter()&&cur!=='both'?'after':'before'];if(!M||!M.side)return;
 const r=devicePixelRatio||1,w=cv.clientWidth,h=cv.clientHeight;cv.width=w*r;cv.height=h*r;const c=cv.getContext('2d');c.setTransform(r,0,0,r,0,0);
 const P=palette();const sw=D.side.w,n=NL;const img=new ImageData(sw,n);const d=img.data;
 for(let li=0;li<n;li++)for(let x=0;x<sw;x++){const q=M.side[li*sw+x];const p=((n-1-li)*sw+x)*4;let col;
  if(q===127)col=P.bg;else if(q===126)col=P.crit;else{const t=q/100;col=t<0?mix(P.mid,P.cold,Math.min(1,-t)):mix(P.mid,P.hot,Math.min(1,t))}
  d[p]=col[0];d[p+1]=col[1];d[p+2]=col[2];d[p+3]=255}
 const tmp=document.createElement('canvas');tmp.width=sw;tmp.height=n;tmp.getContext('2d').putImageData(img,0,0);
 const gw=w-14;c.imageSmoothingEnabled=false;c.clearRect(0,0,w,h);c.drawImage(tmp,0,0,gw,h);
 // finding ticks on the right edge
 const list=useAfter()?O.issues:D.issues;const sevc={high:css('--crit'),medium:css('--serious'),low:css('--warn')};
 for(const it of list){c.fillStyle=sevc[it.severity];for(const l of it.layers){const y=h-(l+1)/n*h;c.fillRect(gw+3,y,9,Math.max(2,h/n))}}
 // current layer
 const y=h-(layerNo-.5)/n*h;c.strokeStyle=css('--accent');c.lineWidth=2;c.beginPath();c.moveTo(0,y);c.lineTo(w,y);c.stroke();
 c.fillStyle=css('--accent');c.beginPath();c.moveTo(w,y-5);c.lineTo(w-7,y);c.lineTo(w,y+5);c.fill();}
(function(){const cv=$('side');let down=false;const pick=e=>{const b=cv.getBoundingClientRect();setLayer(Math.ceil((1-(e.clientY-b.top)/b.height)*NL))};
 cv.addEventListener('pointerdown',e=>{down=true;viewerActive=true;cv.setPointerCapture(e.pointerId);pick(e)});
 cv.addEventListener('pointermove',e=>{if(down)pick(e)});cv.addEventListener('pointerup',()=>down=false);})();
function setLayer(n){layerNo=Math.max(1,Math.min(NL,n|0));$('slider').value=layerNo;drawMap()}
function play(){if(playing){clearInterval(playing);playing=null;$('play').textContent='Play';return}
 if(layerNo>=NL)setLayer(1);$('play').textContent='Pause';
 playing=setInterval(()=>{if(layerNo>=NL){play();return}setLayer(layerNo+1)},Math.max(40,Math.min(250,9000/NL)))}
$('slider').max=NL;$('slider').oninput=e=>setLayer(+e.target.value);$('prev').onclick=()=>setLayer(layerNo-1);$('next').onclick=()=>setLayer(layerNo+1);$('play').onclick=play;
$('modeSel').addEventListener('click',e=>{const m=e.target.dataset.m;if(!m)return;mode=m;$('modeSel').querySelectorAll('button').forEach(b=>b.classList.toggle('on',b.dataset.m===m));drawMap()});
document.addEventListener('pointerdown',e=>{viewerActive=$('viewerCard').contains(e.target)});
document.addEventListener('keydown',e=>{if(e.target.tagName==='INPUT'&&e.target.type!=='range')return;
 const k=e.key;const step={ArrowLeft:-1,ArrowRight:1,ArrowDown:-1,ArrowUp:1,PageDown:-10,PageUp:10}[k];
 if(!viewerActive&&!(k==='ArrowLeft'||k==='ArrowRight'))return;
 if(step){setLayer(layerNo+step);e.preventDefault()}else if(k==='Home'){setLayer(1);e.preventDefault()}else if(k==='End'){setLayer(NL);e.preventDefault()}});
// ---------- details + table
$('details').innerHTML=[['Slicer',S.slicer],['Printer',S.printer_label+(S.printer!==S.printer_label?' (model: '+S.printer+')':'')],['Material',S.material_label+' (model: '+S.material+', Tg '+D.material.tg+' °C)'],
 ['Nozzle / bed / chamber',`${S.nozzle_c} / ${S.bed_c} / ${S.chamber_c} °C`],['Flow limit',S.flow_limit.toFixed(1)+' mm³/s'],['Brim',S.has_brim?'Yes':'No'],
 ['Support',S.support_g==null?'n/a':(S.support_g>0.1?`${S.support_g.toFixed(1)} g${S.support_type?' ('+S.support_type+')':''}`:'None')],
 ['Energy',S.kwh.toFixed(2)+' kWh'],['Moves analysed',S.segments.toLocaleString()],['Thermal grid',S.grid_cell_mm.toFixed(2)+' mm cells']].map(([k,v])=>`<div>${k}</div><div>${v}</div>`).join('');
function table(){const R=rows();const f=v=>v==null?'':v.toFixed(0);$('ltable').innerHTML='<tr><th>Layer</th><th>z mm</th><th>Time s</th><th>TI med</th><th>Below °C</th><th>Bond</th><th>Hot</th><th>Cold</th><th>Mid-air mm²</th><th>Bridge mm²</th><th>Flow mm³/s</th></tr>'+
 R.map(r=>`<tr><td>${r[K.layer]+1}</td><td>${r[K.z].toFixed(2)}</td><td>${r[K.time_s].toFixed(1)}</td><td>${r[K.ti_med]==null?'':r[K.ti_med].toFixed(2)}</td><td>${r[K.til_med]==null?'':r[K.til_med].toFixed(0)}</td><td>${pct(r[K.bond_mean])}</td><td>${pct(r[K.hot_frac])}</td><td>${pct(r[K.cold_frac])}</td><td>${f(r[K.float_mm2])}</td><td>${f(r[K.bridge_mm2])}</td><td>${r[K.flow_p99].toFixed(1)}</td></tr>`).join('')}
$('foot').textContent=`LayerProof ${D.version} · generated ${D.generated} · local analysis, nothing uploaded. Predictions are engineering estimates; verify critical parts with test prints. Free and open source (GPL-3.0).`;
if(D.support){const a=document.createElement('a');a.href=D.support;a.target='_blank';a.textContent=' Support LayerProof';$('foot').appendChild(a)}
function drawAll(skipMap){tiChart();ltChart();if(!skipMap){drawMap();drawIssues();drawTodo();table()}else drawSide()}
window.addEventListener('resize',()=>drawAll(true));
drawTodo();drawIssues();table();tiChart();ltChart();
loadMaps().then(()=>{const first=(D.issues.find(i=>i.severity!=='low'&&i.layers.length)||D.issues.find(i=>i.layers.length)||{}).layers;setLayer(first?first[0]+1:Math.min(2,NL))});
</script></body></html>"""
