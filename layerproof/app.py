"""Local web app: drag a sliced file onto the page, get the report.

Binds to 127.0.0.1 only. Files go from the browser to this process on the same
computer and are written to ~/LayerProof Reports. Nothing leaves the machine.
"""
from __future__ import annotations

import html
import json
import os
import re
import threading
import time
import traceback
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, SOURCE_URL, SUPPORT_URL
from .cli import run
from . import analysis as an
from . import desktop
from . import queue_web

WORK = os.path.join(os.path.expanduser("~"), "LayerProof Reports")
MAX_BYTES = 1024 * 1024 * 1024  # 1 GB

PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>LayerProof</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" href="/icon.png">
<style>:root{--bg:#f6f6f4;--surface:#fff;--text:#191919;--text2:#666;--line:#e3e3e0;--accent:#257de0}
@media (prefers-color-scheme:dark){:root{--bg:#111;--surface:#191919;--text:#efefef;--text2:#9c9c9c;--line:#2c2c2c;--accent:#338ced}}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 system-ui,"Segoe UI",sans-serif}
.wrap{max-width:760px;margin:0 auto;padding:48px 20px}.brand{font-size:26px;font-weight:700}.brand span{color:var(--accent)}
.drop{display:block;margin:24px 0;border:2px dashed var(--line);border-radius:14px;padding:48px 20px;text-align:center;background:var(--surface);cursor:pointer}
.drop.on{border-color:var(--accent)}.muted{color:var(--text2);font-size:13px}
.row{display:flex;gap:12px;flex-wrap:wrap;align-items:center;margin-top:12px}
select,button{font:inherit;padding:7px 12px;border-radius:8px;border:1px solid var(--line);background:var(--surface);color:var(--text)}
button.primary{background:var(--accent);color:#fff;border-color:var(--accent)}
#status{margin-top:16px;white-space:pre-wrap}a{color:var(--accent)}
ul{padding-left:18px}.top{display:flex;align-items:center;gap:12px}.top img{width:40px;height:40px}
.recent{width:100%;border-collapse:collapse;font-size:14px}.recent td{padding:7px 6px;border-bottom:1px solid var(--line)}
.recent td.n{text-align:right;font-variant-numeric:tabular-nums}.g{display:inline-block;min-width:22px;text-align:center;padding:1px 7px;border-radius:999px;color:#fff;font-weight:700;font-size:12px}
.linkbtn{background:none;border:0;padding:0;color:var(--accent);cursor:pointer;font:inherit}</style></head><body><div class="wrap">
<div class="top"><img src="/icon.png" alt=""><div class="brand">Layer<span>Proof</span></div><a href="/queue" style="margin-left:auto">Print queue</a></div>
<p>Check a print before you print it. Drop in a sliced file and LayerProof predicts the following, then can rewrite the speeds to fix what it finds:</p>
<ul><li>where layers will bond weakly</li><li>where layers will overheat and sag</li><li>warping risk</li><li>flow problems</li><li>print time and cost</li></ul>
<p class="muted">Runs on this computer only. Your files are never uploaded. Version __VER__.</p>
<label class="drop" id="drop"><input type="file" id="f" accept=".gcode,.3mf,.gco,.g" hidden>
<b>Drop a .gcode or .gcode.3mf file here</b><br><span class="muted">or click to choose. Bambu Studio: File &gt; Export &gt; Export plate sliced file.</span></label>
<div class="row"><label>Action <select id="mode"><option value="">Analyze only</option>
<option value="balanced" selected>Analyze + optimize (balanced)</option><option value="speed">Analyze + optimize (fastest)</option>
<option value="strength">Analyze + optimize (strongest)</option><option value="quality">Analyze + optimize (fix risks only, no speed-ups)</option></select></label>
<label>Material <select id="mat"><option value="">Auto-detect</option>__MATS__</select></label>
<label>Chamber °C <input id="ch" type="number" style="width:70px" placeholder="auto"></label></div>
<div id="status" class="muted"></div>
<div style="margin-top:28px"><div style="display:flex;justify-content:space-between;align-items:baseline"><b>Recent checks</b>
<button class="linkbtn" id="reveal">Open reports folder</button></div>__RECENT__</div>
<div class="muted" style="margin-top:28px;border-top:1px solid var(--line);padding-top:14px">LayerProof is free and open source (GPL-3.0). Everything runs on this computer; nothing is uploaded.__LINKS__</div></div>
<script>
const WIN=__WIN__;if(WIN){const hb=()=>fetch('/ping',{cache:'no-store'}).catch(()=>{});hb();setInterval(hb,3000);}
document.getElementById('reveal').onclick=()=>fetch('/reveal',{method:'POST'});
const drop=document.getElementById('drop'),f=document.getElementById('f'),st=document.getElementById('status');
['dragenter','dragover'].forEach(e=>drop.addEventListener(e,ev=>{ev.preventDefault();drop.classList.add('on')}));
['dragleave','drop'].forEach(e=>drop.addEventListener(e,ev=>{ev.preventDefault();drop.classList.remove('on')}));
drop.addEventListener('drop',ev=>{if(ev.dataTransfer.files[0])go(ev.dataTransfer.files[0])});
f.addEventListener('change',()=>{if(f.files[0])go(f.files[0])});
async function go(file){st.textContent='Analysing '+file.name+' ... large plates take about a minute.';
 const q=new URLSearchParams({name:file.name,mode:document.getElementById('mode').value,material:document.getElementById('mat').value,chamber:document.getElementById('ch').value});
 try{const r=await fetch('/analyze?'+q,{method:'POST',body:file});const j=await r.json();
  if(!r.ok)throw new Error(j.error||r.statusText);
  st.innerHTML=`Done. <a href="${j.report}" target="_blank">Open the report</a>`+(j.optimized?` · <a href="${j.optimized}" download>Download optimized file</a>`:'')+
   ` · <button class="linkbtn" onclick="toQueue('${j.queue_file}',this)">Add ${j.optimized?'optimized file ':''}to print queue</button><br>${j.line}`;
  window.open(j.report,'_blank');}catch(e){st.textContent='Error: '+e.message}}
async function toQueue(file,btn){btn.disabled=true;const r=await fetch('/api/queue/addwork',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({file})});
 const j=await r.json().catch(()=>({}));btn.outerHTML=r.ok?'<a href="/queue">Added to the print queue</a>':'<span>Queue: '+(j.error||r.statusText)+'</span>';}
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "LayerProof/" + __version__

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="text/html; charset=utf-8", extra=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/":
            from .profiles import MATERIALS
            mats = "".join(f"<option>{html.escape(m)}</option>" for m in MATERIALS)
            page = PAGE.replace("__VER__", __version__).replace("__MATS__", mats)
            page = page.replace("__RECENT__", _recent_html()).replace("__WIN__", "true" if STATE["window"] else "false")
            return self._send(200, page.replace("__LINKS__", _links_html()))
        if path == "/ping":
            STATE["last_ping"] = time.time()
            return self._send(200, "layerproof", "text/plain")
        if path in ("/icon.png", "/favicon.ico"):
            return self._send(200, desktop.favicon_png(), "image/png")
        if path.startswith("/files/"):
            name = os.path.basename(urllib.parse.unquote(path[7:]))
            full = os.path.join(WORK, name)
            if not os.path.isfile(full):
                return self._send(404, "not found", "text/plain")
            ctype = "text/html; charset=utf-8" if name.endswith(".html") else "application/octet-stream"
            extra = {} if name.endswith(".html") else {"Content-Disposition": f'attachment; filename="{name}"'}
            with open(full, "rb") as fh:
                return self._send(200, fh.read(), ctype, extra)
        r = queue_web.handle_get(path)
        if r is not None:
            body = r[1].replace("__WIN__", "true" if STATE["window"] else "false") if path == "/queue" else r[1]
            return self._send(r[0], body, r[2])
        return self._send(404, "not found", "text/plain")

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        if u.path not in ("/analyze", "/reveal") and not u.path.startswith("/api/"):
            return self._send(404, "{}", "application/json")
        # Same-origin guard: only this page may post.
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        if origin and urllib.parse.urlparse(origin).netloc != host:
            return self._send(403, json.dumps({"error": "cross-origin request refused"}), "application/json")
        if u.path.startswith("/api/"):
            q = dict(urllib.parse.parse_qsl(u.query))
            q["_len"] = self.headers.get("Content-Length", "0")
            left = [int(q["_len"] or 0)]

            def read_body(limit):
                n = min(limit, left[0])
                left[0] -= n
                return self.rfile.read(n) if n > 0 else b""
            STATE["busy"] += 1
            try:
                r = queue_web.handle_post(u.path, q, read_body, WORK)
            finally:
                STATE["busy"] -= 1
                STATE["last_ping"] = time.time()
            if r is None:
                return self._send(404, "{}", "application/json")
            return self._send(*r)
        if u.path == "/reveal":
            os.makedirs(WORK, exist_ok=True)
            try:
                os.startfile(WORK)  # type: ignore[attr-defined]
            except (AttributeError, OSError):
                webbrowser.open("file:///" + WORK.replace(os.sep, "/"))
            return self._send(200, "{}", "application/json")
        q = dict(urllib.parse.parse_qsl(u.query))
        n = int(self.headers.get("Content-Length", "0"))
        if n <= 0 or n > MAX_BYTES:
            return self._send(400, json.dumps({"error": "empty or too large"}), "application/json")
        name = re.sub(r"[^\w.\- ]", "_", os.path.basename(q.get("name", "upload.gcode")))[:120]
        os.makedirs(WORK, exist_ok=True)
        src = os.path.join(WORK, name)
        with open(src, "wb") as fh:
            remaining = n
            while remaining:
                chunk = self.rfile.read(min(remaining, 1 << 20))
                if not chunk:
                    break
                fh.write(chunk)
                remaining -= len(chunk)
        STATE["busy"] += 1
        try:
            ch = q.get("chamber")
            aopts = an.Options(material=q.get("material") or None,
                               chamber_c=float(ch) if ch else None)
            mode = q.get("mode") or ""
            a, opt, rep, written = run(src, bool(mode), mode or "balanced", WORK, aopts, quiet=True)
            s = a.summary
            line = (f"{s['printer']} · {s['material']} · score {s['score']:.0f} ({s['grade']}) · "
                    f"{len(a.issues)} findings")
            if opt:
                line += f" · time {s['time_s'] / 60:.0f} → {opt['after'].summary['time_s'] / 60:.0f} min"
            body = dict(report="/files/" + urllib.parse.quote(os.path.basename(rep)), line=line,
                        optimized=("/files/" + urllib.parse.quote(os.path.basename(written["path"])))
                        if written else None,
                        queue_file=os.path.basename(written["path"]) if written else os.path.basename(src))
            return self._send(200, json.dumps(body), "application/json")
        except Exception as exc:
            traceback.print_exc()
            return self._send(500, json.dumps({"error": str(exc)}), "application/json")
        finally:
            STATE["busy"] -= 1
            STATE["last_ping"] = time.time()


def _links_html():
    out = []
    if SOURCE_URL:
        out.append(f'<a href="{html.escape(SOURCE_URL)}" target="_blank">Source code</a>')
    if SUPPORT_URL:
        out.append(f'<a href="{html.escape(SUPPORT_URL)}" target="_blank">Support LayerProof</a>')
    return (" " + " · ".join(out)) if out else ""


STATE = {"window": False, "last_ping": None, "busy": 0}
GRADE_COL = {"A": "#1c8a4b", "B": "#1c8a4b", "C": "#c27c00", "D": "#d23b3b", "F": "#d23b3b"}


def _recent_html(limit=8):
    try:
        items = [os.path.join(WORK, n) for n in os.listdir(WORK) if n.endswith(".layerproof.json")]
    except OSError:
        items = []
    items.sort(key=os.path.getmtime, reverse=True)
    rows = []
    for p in items[:limit]:
        try:
            with open(p, encoding="utf-8") as fh:
                c = json.load(fh)
        except (OSError, ValueError):
            continue
        g = c.get("grade_after") or c.get("grade", "")
        sc = c.get("score_after", c.get("score", ""))
        t = c.get("time_after_s") or c.get("time_s") or 0
        rep = "/files/" + urllib.parse.quote(c.get("report", ""))
        opt = (f' · <a href="/files/{urllib.parse.quote(c["optimized"])}" download>optimized file</a>'
               if c.get("optimized") else "")
        rows.append(f'<tr><td><a href="{rep}" target="_blank">{html.escape(c.get("file", ""))}</a>{opt}'
                    f'<div class="muted">{html.escape(str(c.get("printer", "")))} · '
                    f'{html.escape(str(c.get("material", "")))} · {html.escape(c.get("when", ""))}</div></td>'
                    f'<td class="n">{t / 60:.0f} min</td><td class="n">{sc}</td>'
                    f'<td><span class="g" style="background:{GRADE_COL.get(g, "#888")}">{html.escape(g)}</span></td></tr>')
    if not rows:
        return '<p class="muted">Nothing yet. Checked files will be listed here.</p>'
    return '<table class="recent">' + "".join(rows) + "</table>"


def _alive(port) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/ping", timeout=1.5) as r:
            return r.read(20) == b"layerproof"
    except Exception:
        return False


def serve(port=8765, open_browser=True, window=True):
    """Start the app. With window=True it opens as a desktop window and exits when that closes."""
    port_file = os.path.join(desktop.data_dir(), "app.port")
    try:
        with open(port_file) as fh:
            old = int(fh.read().strip() or 0)
        if old and _alive(old):            # already running: just show another window
            if window:
                desktop.open_window(f"http://127.0.0.1:{old}/")
            else:
                webbrowser.open(f"http://127.0.0.1:{old}/")
            return 0
    except (OSError, ValueError):
        pass
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    try:
        with open(port_file, "w") as fh:
            fh.write(str(port))
    except OSError:
        pass
    STATE["window"] = bool(window)
    print(f"LayerProof {__version__} running at {url}" + ("" if window else "  (Ctrl+C to stop)"))
    if open_browser:
        if window:
            desktop.open_window(url)
        else:
            threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    if window:
        def watchdog():
            t0 = time.time()
            while True:
                time.sleep(2)
                lp = STATE["last_ping"]
                idle = time.time() - (lp or t0)
                if STATE["busy"] == 0 and idle > (20 if lp else 90) and not queue_web.sending():
                    httpd.shutdown()
                    return
        threading.Thread(target=watchdog, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            with open(port_file) as fh:
                same = fh.read().strip() == str(port)
            if same:
                os.remove(port_file)
        except OSError:
            pass
    return 0
