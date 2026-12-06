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


def _pack_maps(th):
    """Per-layer cell ids + quantised TI and interlayer temperature, deflated + base64."""
    parts, index = [], []
    off = 0
    for cells, ti, til, over in zip(th.layer_cells, th.layer_ti, th.layer_til, th.layer_overhang):
        n = len(cells)
        q = np.where(np.isnan(ti), 127, np.clip(np.round(ti * 100), -100, 100)).astype(np.int8)
        if len(over):
            q = np.where(over, 126, q).astype(np.int8)
        t = np.where(np.isnan(til), 0, np.clip(np.round(til), 1, 255)).astype(np.uint8)
        # cells as delta-encoded sorted uint32 compress far better
        o = np.argsort(cells)
        c = cells[o].astype(np.int64)
        d = np.diff(np.concatenate(([0], c))).astype(np.uint32)
        parts += [d.tobytes(), q[o].tobytes(), t[o].tobytes()]
        index.append([off, n])
        off += n * 6
    raw = b"".join(parts)
    return base64.b64encode(zlib.compress(raw, 6)).decode("ascii"), index


def _layer_rows(layers):
    keys = ["layer", "z", "time_s", "ti_med", "ti_p05", "ti_p95", "hot_frac", "cold_frac",
            "til_med", "til_p95", "bond_mean", "overhang_frac", "flow_p99", "fan", "n"]
    rows = []
    for s in layers:
        rows.append([round(float(s.get(k, float("nan"))), 4) if k in s else None for k in keys])
    return keys, rows


def build(analysis, opt=None, optimized_file=None, out_path=None) -> str:
    a = analysis
    s = dict(a.summary)
    keys, rows = _layer_rows(a.layers)
    maps, idx = _pack_maps(a.th)
    data = dict(
        version=__version__, generated=datetime.now().strftime("%Y-%m-%d %H:%M"),
        summary=s, issues=a.issues, keys=keys, layers=rows,
        grid=dict(nx=a.th.nx, ny=a.th.ny, cell=a.th.cell, x0=a.th.grid_x0, y0=a.th.grid_y0),
        maps=maps, mapIndex=idx,
        material=dict(name=a.material.name, tg=a.material.tg, hot=a.material.tg + a.material.hot_margin),
        settings=dict(chamber=a.settings.chamber_c, bed=a.settings.bed_c, nozzle=a.settings.nozzle_c),
        support=SUPPORT_URL,
    )
    if opt is not None:
        b = opt["after"]
        k2, rows2 = _layer_rows(b.layers)
        m2, i2 = _pack_maps(b.th)
        data["opt"] = dict(
            mode=opt["mode"], summary=b.summary, layers=rows2, maps=m2, mapIndex=i2,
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
.viewer{display:grid;grid-template-columns:minmax(0,1fr) 260px;gap:16px}
@media(max-width:820px){.viewer{grid-template-columns:1fr}.hero{grid-template-columns:1fr}}
.mapbox{position:relative;background:var(--bg);border-radius:10px;overflow:hidden}
#map{display:block;margin:0 auto;max-width:100%;max-height:68vh;image-rendering:pixelated}
input[type=range]{flex:1;width:auto;min-width:120px}
.viewer .row{flex-wrap:nowrap}
.kv{display:grid;grid-template-columns:1fr auto;gap:4px 10px;font-size:13px}.kv div:nth-child(odd){color:var(--text2)}
table{border-collapse:collapse;width:100%;font-size:12px}th,td{padding:4px 6px;border-bottom:1px solid var(--line);text-align:right}
th:first-child,td:first-child{text-align:left}details summary{cursor:pointer;color:var(--text2)}
.muted{color:var(--text2);font-size:12px}.seg{display:inline-flex;border:1px solid var(--line);border-radius:8px;overflow:hidden}
.seg button{border:0;border-radius:0}.seg button.on{background:var(--accent);color:#fff}
footer{color:var(--text2);font-size:12px;margin-top:20px}
</style></head><body><div class="wrap">
<header><div class="brand">Layer<span>Proof</span></div><div class="file" id="file"></div></header>

<section class="card hero">
  <div><div class="score" id="score"></div><div class="muted" style="margin-top:6px">Print health score</div></div>
  <div><div class="outcome" id="outcome"></div><div class="muted" id="outsub"></div>
  <div class="tiles" id="tiles"></div></div>
</section>

<section class="card" id="optcard" style="display:none"><h2>Optimization</h2><div class="tiles" id="optTiles"></div>
<p class="muted" id="optNote"></p></section>

<section class="card" id="upsell" style="display:none"><h2>Fix these automatically</h2><p class="muted" style="margin:0">Run this file again with <b>Analyze + optimize</b> and LayerProof rewrites its speeds layer by layer to clear the findings below. It only touches internal features, stays inside the flow limit, and leaves outer walls and surfaces as the slicer set them.</p></section>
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

<section class="card"><div class="row" style="justify-content:space-between">
<h2 style="margin:0">Layer map</h2><div class="seg" id="setSel2"></div></div>
<div class="viewer" style="margin-top:12px">
 <div><div class="mapbox"><canvas id="map"></canvas><div class="tip" id="tip3"></div></div>
  <div class="row" style="margin-top:10px"><button id="prev" aria-label="Previous layer">&#9664;</button>
  <input type="range" id="slider" min="1" value="1" aria-label="Layer"><button id="next" aria-label="Next layer">&#9654;</button></div>
  <div class="legend"><span>Too cold</span><span class="grad"></span><span>Too hot</span>
  <span><span class="sw" style="background:var(--over)"></span>No layer below</span></div></div>
 <div><h3 id="lhead"></h3><div class="kv" id="lkv"></div></div>
</div></section>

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
$('file').textContent=S.file+'  |  '+S.printer_label+'  |  '+S.material_label+' ('+S.material+' model)';
$('score').innerHTML=Math.round(S.score)+'<small>/100</small><span class="grade">'+S.grade+'</span>';
$('outcome').textContent=S.outcome;
$('outsub').textContent=`${S.layers} layers, ${S.height_mm.toFixed(1)} mm tall, footprint ${S.footprint_mm[0]} x ${S.footprint_mm[1]} mm. Analysed locally in ${S.analysis_s.toFixed(1)} s.`;
function tile(k,v,s){return `<div class="tile"><div class="k">${k}</div><div class="v">${v}</div>${s?`<div class="s">${s}</div>`:''}</div>`}
$('tiles').innerHTML=[
 tile('Print time',fmtT(S.time_s),S.slicer_time_s?('Slicer says '+fmtT(S.slicer_time_s)):''),
 tile('Thermal quality',S.thermal_score.toFixed(0)+'/100',`${S.cold_pct.toFixed(1)}% cold, ${S.hot_pct.toFixed(1)}% hot`),
 tile('Layer bond (avg)',pct(S.bond_mean),S.weakest_layer?`Weakest: layer ${S.weakest_layer} at ${pct(S.weakest_bond)}`:''),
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
 for(const id of ['setSel1','setSel2']){$(id).innerHTML='<button data-v="before" class="on">Original</button><button data-v="after">Optimized</button>';
  $(id).addEventListener('click',e=>{const v=e.target.dataset.v;if(!v)return;cur=v;document.querySelectorAll('.seg button').forEach(b=>b.classList.toggle('on',b.dataset.v===v));drawAll();});}
}
const rows=()=>cur==='after'&&O?O.layers:D.layers;
if(!O&&D.issues.some(i=>['Overheating','Weak layer bonding','Flow limit'].includes(i.category)))$('upsell').style.display='';
// ---------- issues
const SEV={high:['var(--crit)','High','&#9650;'],medium:['var(--serious)','Medium','&#9679;'],low:['var(--warn)','Low','&#9632;']};
function drawIssues(){const list=cur==='after'&&O?O.issues:D.issues;
 $('issHead').textContent=list.length?`Findings (${list.length})`:'Findings';
 $('issues').innerHTML=list.length?list.map((it,i)=>{const s=SEV[it.severity];return `<div class="issue"><div><span class="sev"><span style="color:${s[0]}">${s[2]}</span>${s[1]}</span><div class="muted">${it.category}</div></div>
 <div><div class="t">${it.title}</div><div class="d">${it.detail}</div><div class="f"><b>Fix:</b> ${it.fix}</div>${it.layers.length?`<button data-l="${it.layers[0]}">Show layer ${it.layers[0]+1}</button>`:''}</div></div>`}).join('')
 :'<div class="issue"><div><span class="sev"><span style="color:var(--good)">&#10003;</span>Clear</span></div><div><div class="t">No significant risks found</div><div class="d">Thermal history, bonding, flow and warping all sit inside the model\'s limits.</div></div></div>';
 $('issues').querySelectorAll('button[data-l]').forEach(b=>b.onclick=()=>{setLayer(+b.dataset.l+1);$('map').scrollIntoView({behavior:'smooth',block:'center'})});}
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
// ---------- maps
async function inflate(b64){const bin=Uint8Array.from(atob(b64),c=>c.charCodeAt(0));
 const ds=new DecompressionStream('deflate');const buf=await new Response(new Blob([bin]).stream().pipeThrough(ds)).arrayBuffer();return buf}
const MAPS={};let layerNo=1;
async function loadMaps(){MAPS.before={buf:await inflate(D.maps),idx:D.mapIndex};if(O)MAPS.after={buf:await inflate(O.maps),idx:O.mapIndex};}
function hex2rgb(h){h=h.replace('#','');if(h.length===3)h=h.split('').map(x=>x+x).join('');return [0,2,4].map(i=>parseInt(h.substr(i,2),16))}
function mix(a,b,t){return [0,1,2].map(i=>Math.round(a[i]+(b[i]-a[i])*t))}
function layerData(set,li){const M=MAPS[set];if(!M)return null;const [off,n]=M.idx[li];const dv=new DataView(M.buf);
 const cells=new Uint32Array(n);let acc=0;for(let k=0;k<n;k++){acc+=dv.getUint32(off+4*k,true);cells[k]=acc}
 const ti=new Int8Array(M.buf,off+4*n,n);const til=new Uint8Array(M.buf,off+5*n,n);return {cells,ti,til}}
function drawMap(){const G=D.grid,cv=$('map');const set=cur==='after'&&O?'after':'before';const li=layerNo-1;const L=layerData(set,li);if(!L)return;
 const sc=Math.max(1,Math.floor(Math.min(1400/G.nx,1400/G.ny)));cv.width=G.nx*sc;cv.height=G.ny*sc;const c=cv.getContext('2d');
 const img=c.createImageData(G.nx,G.ny);const cold=hex2rgb(css('--cold')),hot=hex2rgb(css('--hot')),mid=hex2rgb(css('--mid')),ov=hex2rgb(css('--over')),bgc=hex2rgb(css('--bg'));
 for(let i=0;i<img.data.length;i+=4){img.data[i]=bgc[0];img.data[i+1]=bgc[1];img.data[i+2]=bgc[2];img.data[i+3]=255}
 // faint outline of the previous layer
 if(li>0){const P=layerData(set,li-1);const pc=mix(bgc,mid,.5);for(const cell of P.cells){const x=cell%G.nx,y=G.ny-1-Math.floor(cell/G.nx);const p=(y*G.nx+x)*4;img.data[p]=pc[0];img.data[p+1]=pc[1];img.data[p+2]=pc[2]}}
 for(let k=0;k<L.cells.length;k++){const cell=L.cells[k],q=L.ti[k];let col;
  if(q===126)col=ov;else if(q===127)col=mid;else{const t=q/100;col=t<0?mix(mid,cold,Math.min(1,-t)):mix(mid,hot,Math.min(1,t))}
  const x=cell%G.nx,y=G.ny-1-Math.floor(cell/G.nx);const p=(y*G.nx+x)*4;img.data[p]=col[0];img.data[p+1]=col[1];img.data[p+2]=col[2]}
 const tmp=document.createElement('canvas');tmp.width=G.nx;tmp.height=G.ny;tmp.getContext('2d').putImageData(img,0,0);
 c.imageSmoothingEnabled=false;c.drawImage(tmp,0,0,cv.width,cv.height);
 const R=rows()[li];$('lhead').textContent=`Layer ${layerNo} of ${D.layers.length} · z ${R[K.z].toFixed(2)} mm`;
 $('lkv').innerHTML=[['Layer time',R[K.time_s].toFixed(1)+' s'],['Thermal index (median)',R[K.ti_med]==null?'n/a':R[K.ti_med].toFixed(2)],
 ['Layer below when covered',R[K.til_med]==null?'n/a':R[K.til_med].toFixed(0)+' °C (95%: '+R[K.til_p95].toFixed(0)+' °C)'],
 ['Softening limit',D.material.hot.toFixed(0)+' °C'],['Bond (avg)',pct(R[K.bond_mean])],['Too hot',pct(R[K.hot_frac])],['Too cold',pct(R[K.cold_frac])],
 ['No layer below',pct(R[K.overhang_frac])],['Peak flow',R[K.flow_p99].toFixed(1)+' mm³/s'],['Part fan',pct(R[K.fan])]].concat(O?[['Speed factor',O.factors[li].toFixed(2)+'x']]:[])
 .map(([k,v])=>`<div>${k}</div><div>${v}</div>`).join('');
 cv.onmousemove=e=>{const b=cv.getBoundingClientRect();const gx=Math.floor((e.clientX-b.left)/b.width*G.nx),gy=G.ny-1-Math.floor((e.clientY-b.top)/b.height*G.ny);const cell=gy*G.nx+gx;
  let lo=0,hi=L.cells.length-1,f=-1;while(lo<=hi){const m=(lo+hi)>>1;if(L.cells[m]===cell){f=m;break}if(L.cells[m]<cell)lo=m+1;else hi=m-1}
  const tip=$('tip3');if(f<0){tip.style.display='none';return}const q=L.ti[f];
  tip.innerHTML=`X ${(G.x0+(gx+.5)*G.cell).toFixed(1)} Y ${(G.y0+(gy+.5)*G.cell).toFixed(1)} mm<br>`+(q===126?'No material below (overhang/bridge)':q===127?'First layer':`Thermal index ${(q/100).toFixed(2)}<br>Layer below ${L.til[f]} °C when covered`);
  tip.style.display='block';tip.style.left=Math.min(e.clientX-b.left+14,b.width-tip.offsetWidth-4)+'px';tip.style.top=(e.clientY-b.top+14)+'px'};
 cv.onmouseleave=()=>$('tip3').style.display='none';}
function setLayer(n){layerNo=Math.max(1,Math.min(D.layers.length,n));$('slider').value=layerNo;drawMap()}
$('slider').max=D.layers.length;$('slider').oninput=e=>setLayer(+e.target.value);$('prev').onclick=()=>setLayer(layerNo-1);$('next').onclick=()=>setLayer(layerNo+1);
document.addEventListener('keydown',e=>{if(e.target.tagName==='INPUT'&&e.target.type!=='range')return;if(e.key==='ArrowLeft')setLayer(layerNo-1);if(e.key==='ArrowRight')setLayer(layerNo+1)});
// ---------- details + table
$('details').innerHTML=[['Slicer',S.slicer],['Printer',S.printer_label+(S.printer!==S.printer_label?' (model: '+S.printer+')':'')],['Material',S.material_label+' (model: '+S.material+', Tg '+D.material.tg+' °C)'],
 ['Nozzle / bed / chamber',`${S.nozzle_c} / ${S.bed_c} / ${S.chamber_c} °C`],['Flow limit',S.flow_limit.toFixed(1)+' mm³/s'],['Brim',S.has_brim?'Yes':'No'],
 ['Energy',S.kwh.toFixed(2)+' kWh'],['Moves analysed',S.segments.toLocaleString()],['Thermal grid',S.grid_cell_mm.toFixed(2)+' mm cells']].map(([k,v])=>`<div>${k}</div><div>${v}</div>`).join('');
function table(){const R=rows();$('ltable').innerHTML='<tr><th>Layer</th><th>z mm</th><th>Time s</th><th>TI med</th><th>Below °C</th><th>Bond</th><th>Hot</th><th>Cold</th><th>Overhang</th><th>Flow mm³/s</th></tr>'+
 R.map(r=>`<tr><td>${r[K.layer]+1}</td><td>${r[K.z].toFixed(2)}</td><td>${r[K.time_s].toFixed(1)}</td><td>${r[K.ti_med]==null?'':r[K.ti_med].toFixed(2)}</td><td>${r[K.til_med]==null?'':r[K.til_med].toFixed(0)}</td><td>${pct(r[K.bond_mean])}</td><td>${pct(r[K.hot_frac])}</td><td>${pct(r[K.cold_frac])}</td><td>${pct(r[K.overhang_frac])}</td><td>${r[K.flow_p99].toFixed(1)}</td></tr>`).join('')}
$('foot').textContent=`LayerProof ${D.version} · generated ${D.generated} · local analysis, nothing uploaded. Predictions are engineering estimates; verify critical parts with test prints. Free and open source (GPL-3.0).`;
if(D.support){const a=document.createElement('a');a.href=D.support;a.target='_blank';a.textContent=' Support LayerProof';$('foot').appendChild(a)}
function drawAll(skipMap){tiChart();ltChart();if(!skipMap){drawMap();drawIssues();table()}}
window.addEventListener('resize',()=>drawAll(true));
loadMaps().then(()=>{drawAll();const first=(D.issues.find(i=>i.layers.length)||{}).layers;setLayer(first?first[0]+1:Math.min(2,D.layers.length))});
drawIssues();table();tiChart();ltChart();
</script></body></html>"""
