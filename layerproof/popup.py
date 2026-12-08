"""After-slice window: the slicer hook shows a small LayerProof window with the result
and lets the user choose the optimized file or keep the original.

The slicer waits for this process, so we block until a choice is made. Every path
that is not an explicit "Use optimized" leaves the slicer's file untouched:
closing the window, an error, or 10 minutes without an answer all keep the original.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
import traceback
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, desktop

WAIT_LIMIT_S = 600       # no answer in 10 minutes: keep the original
FIRST_LOAD_S = 60        # window must load within this long
GONE_AFTER_S = 8         # window stopped polling: treat as closed

PAGE = r"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>LayerProof</title>
<link rel="icon" href="/icon.png"><meta name="viewport" content="width=device-width,initial-scale=1">
<style>:root{--bg:#f6f6f4;--surface:#fff;--text:#191919;--text2:#666;--line:#e3e3e0;--accent:#257de0;
--good:#1c8a4b;--warn:#c27c00;--bad:#d23b3b}
@media (prefers-color-scheme:dark){:root{--bg:#141414;--surface:#1d1d1d;--text:#efefef;--text2:#a0a0a0;--line:#2e2e2e;--accent:#4a9af0;--good:#3fb46e;--warn:#e0a030;--bad:#ef6060}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,"Segoe UI",sans-serif;user-select:none}
.wrap{padding:22px 24px}.top{display:flex;align-items:center;gap:10px}.top img{width:28px;height:28px}
.brand{font-size:18px;font-weight:700}.brand span{color:var(--accent)}.file{color:var(--text2);font-size:12px;margin-top:2px;word-break:break-all}
.card{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:16px;margin-top:14px}
.hero{display:flex;align-items:center;gap:16px}.big{font-size:44px;font-weight:700;line-height:1}
.grade{display:inline-block;padding:2px 9px;border-radius:999px;font-weight:700;font-size:13px;color:#fff}
.muted{color:var(--text2);font-size:12px}table{width:100%;border-collapse:collapse;margin-top:4px}
td{padding:6px 0;border-bottom:1px solid var(--line)}td:nth-child(2),td:nth-child(4){text-align:right;font-variant-numeric:tabular-nums}
td:nth-child(2),td:nth-child(4){width:96px}td:nth-child(3){text-align:center;color:var(--text2);width:30px}tr:last-child td{border-bottom:0}
.better{color:var(--good);font-weight:600}.f{display:flex;gap:8px;padding:5px 0;align-items:baseline}
.dot{width:8px;height:8px;border-radius:50%;flex:none;transform:translateY(-1px)}
.btns{display:flex;gap:10px;margin-top:16px}button{font:inherit;font-weight:600;padding:10px 14px;border-radius:9px;border:1px solid var(--line);background:var(--surface);color:var(--text);cursor:pointer;flex:1}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff}button:hover{filter:brightness(1.05)}
a{color:var(--accent);cursor:pointer}.links{margin-top:12px;text-align:center;font-size:13px}
.spin{width:34px;height:34px;border:3px solid var(--line);border-top-color:var(--accent);border-radius:50%;animation:s 0.9s linear infinite;margin:26px auto 12px}
@keyframes s{to{transform:rotate(360deg)}}.center{text-align:center}.up{margin-top:12px;font-size:12px;color:var(--text2);text-align:center}
.hint{border-color:var(--accent);font-size:13px}.q{display:flex;gap:8px;align-items:center;margin-top:14px;font-size:13px;cursor:pointer}
</style></head><body><div class="wrap">
<div class="top"><img src="/icon.png" alt=""><div><div class="brand">Layer<span>Proof</span></div><div class="file" id="file"></div></div></div>
<div id="view"><div class="card center"><div class="spin"></div><b>Checking your print</b><div class="muted" id="sub">Simulating heat and layer bonding, layer by layer.</div></div></div>
<div class="card hint" id="hint" style="display:none"></div>
<div class="up" id="note">Your slicer is waiting for this window. Closing it keeps the original file.</div>
</div>
<script>
const $=id=>document.getElementById(id);const t0=Date.now();
const gcol=g=>({A:'var(--good)',B:'var(--good)',C:'var(--warn)',D:'var(--bad)',F:'var(--bad)'}[g]||'var(--text2)');
const scol=s=>({high:'var(--bad)',medium:'var(--warn)',low:'var(--text2)'}[s]);
const mins=s=>{s=Math.round(s/60);return s>=60?Math.floor(s/60)+' h '+(s%60)+' min':s+' min'};
const esc=t=>String(t).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
let shown=false,hinted=false;
async function poll(){try{const r=await fetch('/status',{cache:'no-store'});const j=await r.json();
 $('file').textContent=(j.card&&j.card.name)||j.file||'';
 if(j.hint&&!hinted){hinted=true;$('note').textContent='';$('hint').textContent=j.hint;$('hint').style.display='block'}
 if(j.phase==='working'){$('sub').textContent='Simulating heat and layer bonding, layer by layer. '+Math.round((Date.now()-t0)/1000)+' s';}
 else if(!shown){shown=true;render(j)}
 if(j.phase==='closed'){finish(j.closed_text);return}}catch(e){}
 setTimeout(poll,1000)}
function row(label,a,b,better){return `<tr><td>${label}</td><td>${a}</td><td>${b!==undefined?'→':''}</td><td class="${better?'better':''}">${b!==undefined?b:''}</td></tr>`}
function render(j){
 if(j.phase==='error'){$('view').innerHTML=`<div class="card"><b>LayerProof could not check this file.</b><div class="muted" style="margin-top:6px">${esc(j.error)}</div>
  <div class="muted" style="margin-top:6px">Your sliced file is unchanged.</div></div><div class="btns"><button class="primary" onclick="choose('keep')">Continue</button></div>`;return}
 const c=j.card,o=c.optimized;
 let h=`<div class="card"><div class="hero"><div class="big">${o?c.score_after:c.score}</div><div><span class="grade" style="background:${gcol(o?c.grade_after:c.grade)}">${o?c.grade_after:c.grade}</span>
  <div style="margin-top:4px;font-weight:600">${esc(o?c.outcome_after:c.outcome)}</div><div class="muted">${esc(c.printer)} · ${esc(c.material)} · ${c.grams.toFixed(0)} g · $${c.cost.toFixed(2)}</div></div></div>`;
 if(o){const dt=c.time_s-c.time_after_s;
  h+=`<table style="margin-top:12px">${row('Print score',c.score,c.score_after,c.score_after>c.score)}${row('Heat and bonding',c.thermal,c.thermal_after,c.thermal_after>c.thermal)}
   ${row('Print time',mins(c.time_s),mins(c.time_after_s),dt>30)}${row('Findings',c.n_findings,c.n_findings_after,c.n_findings_after<c.n_findings)}</table>
   <div class="muted" style="margin-top:6px">${dt>30?'Saves '+mins(dt)+'. ':dt<-30?'Adds '+mins(-dt)+' to fix weak or hot layers. ':''}Only speeds${c.fan?' and fan':''} change; the toolpath and extrusion are identical.</div>`}
 h+='</div>';
 if(c.findings.length){h+=`<div class="card"><b>${o?'What it found in the original':'What to look at'}</b>`+c.findings.slice(0,3).map(f=>`<div class="f"><span class="dot" style="background:${scol(f.severity)}"></span><span>${esc(f.title)}</span></div>`).join('')+
  (c.n_findings>3?`<div class="muted">and ${c.n_findings-3} more in the full report</div>`:'')+'</div>'}
 h+=`<label class="q"><input type="checkbox" id="q"> Also add to the LayerProof print queue</label>`;
 if(o){h+=`<div class="btns"><button onclick="choose('keep')">Keep original</button><button class="primary" onclick="choose('use')">Use optimized file</button></div>`}
 else{h+=`<div class="btns"><button class="primary" onclick="choose('keep')">Continue</button></div>`;}
 h+=`<div class="links"><a onclick="openReport()">Open the full report</a></div>`;
 $('view').innerHTML=h}
async function choose(c){$('view').querySelectorAll('button').forEach(b=>b.disabled=true);const q=$('q')&&$('q').checked;await fetch('/choose',{method:'POST',body:c+(q?'+queue':'')});}
async function openReport(){await fetch('/report',{method:'POST'})}
function finish(t){$('view').innerHTML=`<div class="card center" style="padding:28px"><b>${esc(t)}</b><div class="muted" style="margin-top:6px">You can close this window.</div></div>`;$('note').textContent='';setTimeout(()=>window.close(),900)}
poll();
</script></body></html>"""


class _State:
    def __init__(self, src, hint=None):
        self.src = src
        self.hint = hint
        from .cli import is_slicer_temp
        self.file = "Plate from your slicer" if is_slicer_temp(src) else os.path.basename(src)
        self.phase = "working"      # working -> ready | error -> closed
        self.card = None
        self.error = None
        self.rep_path = None
        self.opt_path = None
        self.choice = None
        self.closed_text = ""
        self.last_poll = None
        self.done = threading.Event()
        self.lock = threading.Lock()


def _make_handler(st: _State):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            if path == "/":
                return self._send(200, PAGE, "text/html; charset=utf-8")
            if path in ("/icon.png", "/favicon.ico"):
                return self._send(200, desktop.favicon_png(), "image/png")
            if path == "/status":
                st.last_poll = time.time()
                with st.lock:
                    body = dict(phase=st.phase, file=st.file, card=st.card, error=st.error,
                                closed_text=st.closed_text, hint=st.hint)
                return self._send(200, json.dumps(body, default=str))
            return self._send(404, "{}")

        def do_POST(self):
            origin = self.headers.get("Origin")
            if origin and urllib.parse.urlparse(origin).netloc != self.headers.get("Host", ""):
                return self._send(403, "{}")
            path = urllib.parse.urlparse(self.path).path
            n = min(int(self.headers.get("Content-Length", "0") or 0), 64)
            body = self.rfile.read(n).decode("ascii", "ignore").strip()
            if path == "/report":
                if st.rep_path and os.path.isfile(st.rep_path):
                    webbrowser.open("file:///" + os.path.abspath(st.rep_path).replace("\\", "/"))
                return self._send(200, "{}")
            if path == "/choose" and body.split("+")[0] in ("use", "keep"):
                choice, _, extra = body.partition("+")
                _decide(st, choice, queue=(extra == "queue"))
                return self._send(200, "{}")
            return self._send(404, "{}")
    return H


def _decide(st: _State, choice: str, queue: bool = False):
    with st.lock:
        if st.choice is not None:
            return
        if choice == "use" and st.opt_path and os.path.isfile(st.opt_path):
            try:
                shutil.copyfile(st.opt_path, st.src)
                st.closed_text = "Optimized file sent to your slicer."
            except OSError as exc:
                choice = "keep"
                st.closed_text = f"Could not replace the file ({exc}). The original is kept."
        else:
            choice = "keep"
            st.closed_text = "Done. Your slicer's file was not changed." if st.hint else "Original file kept."
        st.choice = choice
        if queue:
            st.closed_text += " " + _add_to_queue(st)
        st.phase = "closed"
    st.done.set()


def _job_name(src: str, card=None) -> str:
    """The same readable name the report and the home page use."""
    from .cli import display_name
    name = (card or {}).get("name") or display_name(src)
    return name if name.lower().endswith(".gcode") else name + ".gcode"


def _add_to_queue(st: _State) -> str:
    """Copy the file the slicer will use (after the choice) into the print queue."""
    try:
        from . import printqueue as pq
        meta = {"source": "after-slice window"}
        c = st.card
        if c:
            use_opt = st.choice == "use" and c.get("optimized")
            secs = c.get("time_after_s") if use_opt else c.get("time_s")
            meta.update(score=c.get("score_after") if use_opt else c.get("score"),
                        grade=c.get("grade_after") if use_opt else c.get("grade"),
                        time_min=round(secs / 60) if secs else None)
        pq.PrintQueue(link=None).add(st.src, _job_name(st.src, st.card), meta, defer=True)
        return "Added to the print queue."
    except Exception as exc:
        traceback.print_exc()
        return f"Could not add to the queue ({exc})."


def _work(st: _State, mode, out_dir, aopts, analyze_only):
    from .cli import run, card
    try:
        a, opt, rep, written = run(st.src, not analyze_only, mode, out_dir, aopts, quiet=True)
        c = card(a, opt, rep, written)
        if opt is not None:
            c["fan"] = bool(opt.get("fan_scale") is not None and any(
                abs(x - 1.0) > 1e-6 for x in list(opt["fan_scale"])))
        with st.lock:
            st.rep_path = rep
            st.opt_path = written["path"] if written else None
            st.card = c
            st.phase = "ready"
    except Exception as exc:
        traceback.print_exc()
        with st.lock:
            st.error = str(exc) or exc.__class__.__name__
            st.phase = "error"


def _keep_in_front(st: _State, before: set):
    """Keep the watcher's window on top of the slicer until it closes.

    It is started in the background, so Windows opens it behind the slicer, and the
    slicer brings itself forward again after loading the preview.  The window can
    also take a while to open while the analysis is using the processor."""
    h = None
    end = time.time() + WAIT_LIMIT_S
    while time.time() < end and st.phase != "closed":
        if h is None:
            new = desktop.windows_titled("LayerProof") - before
            if new:
                h = max(new)
                desktop.bring_to_front(h, stay_on_top=True)
        if h is not None and st.phase in ("ready", "error"):
            time.sleep(1.0)
            print(f"watcher window raised: {desktop.bring_to_front(h, stay_on_top=True)}", flush=True)
            return
        time.sleep(0.5)


def _center(w, h):
    try:
        import ctypes
        sw = ctypes.windll.user32.GetSystemMetrics(0)
        sh = ctypes.windll.user32.GetSystemMetrics(1)
        return max(0, (sw - w) // 2), max(0, (sh - h) // 3)
    except Exception:
        return None


def run_post(src, mode="balanced", out_dir=None, aopts=None, analyze_only=False, hint=None) -> int:
    """Show the after-slice window. Always returns 0 so the slicer never fails.

    hint: set by the slice watcher, which checks a copy after the slicer has finished.
    The window then shows the hint instead of "Your slicer is waiting"."""
    st = _State(src, hint)
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(st))
    except OSError:
        traceback.print_exc()
        return 0
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    threading.Thread(target=_work, args=(st, mode, out_dir, aopts, analyze_only), daemon=True).start()
    w, h = 520, 640
    before = desktop.windows_titled("LayerProof") if hint else set()
    proc = desktop.open_window(f"http://127.0.0.1:{port}/", w, h, profile="popup", position=_center(w, h))
    if hint:   # started by the slice watcher in the background: the window would open behind the slicer
        threading.Thread(target=_keep_in_front, args=(st, before), daemon=True).start()
    t_start = time.time()
    try:
        while not st.done.wait(0.5):
            now = time.time()
            if now - t_start > WAIT_LIMIT_S:
                break
            if st.last_poll is None:
                if now - t_start > FIRST_LOAD_S:
                    break
            elif now - st.last_poll > GONE_AFTER_S:
                break   # window closed
    finally:
        if st.choice is None:
            _decide(st, "keep")
        time.sleep(1.5)      # let the page show the result and close itself
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        httpd.shutdown()
    return 0
