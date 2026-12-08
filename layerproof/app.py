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
<style>:root{--bg:#f6f6f4;--surface:#fff;--surface2:#f0f0ed;--text:#191919;--text2:#666;--line:#e3e3e0;--accent:#257de0;--good:#1c8a4b;--warn:#c27c00;--bad:#d23b3b}
@media (prefers-color-scheme:dark){:root{--bg:#111;--surface:#191919;--surface2:#222;--text:#efefef;--text2:#9c9c9c;--line:#2c2c2c;--accent:#338ced;--good:#3fb36d;--warn:#e0a030;--bad:#ef5b5b}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 system-ui,"Segoe UI",sans-serif}
.wrap{max-width:860px;margin:0 auto;padding:28px 20px 40px}
.top{display:flex;align-items:center;gap:12px;flex-wrap:wrap}.top img{width:36px;height:36px}
.brand{font-size:24px;font-weight:700}.brand span{color:var(--accent)}
.nav{margin-left:auto;display:flex;gap:16px}.tag{color:var(--text2);font-size:14px;margin:4px 0 18px}
a{color:var(--accent)}.muted{color:var(--text2);font-size:13px}
.drop{display:block;border:2px dashed var(--line);border-radius:14px;padding:34px 20px;text-align:center;background:var(--surface);cursor:pointer;transition:border-color .15s,background .15s}
.drop:hover,.drop.on{border-color:var(--accent)}.drop b{font-size:17px}
.opts{display:flex;gap:10px 18px;flex-wrap:wrap;align-items:center;margin:12px 2px 0;font-size:14px}
select,button,input{font:inherit;padding:6px 10px;border-radius:8px;border:1px solid var(--line);background:var(--surface);color:var(--text)}
#status{margin-top:14px;padding:0;white-space:pre-wrap}#status.on{padding:12px 14px;border-radius:10px;background:var(--surface);border:1px solid var(--line)}
.bar{height:4px;border-radius:2px;background:var(--line);overflow:hidden;margin-top:8px}.bar i{display:block;height:100%;width:35%;background:var(--accent);animation:slide 1.2s infinite ease-in-out}
@keyframes slide{0%{margin-left:-35%}100%{margin-left:100%}}
h2{font-size:16px;margin:30px 0 10px;display:flex;align-items:baseline;gap:12px}h2 .sp{flex:1}
.linkbtn{background:none;border:0;padding:0;color:var(--accent);cursor:pointer;font:inherit;font-size:13px}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:10px}
.card{position:relative;display:flex;gap:12px;align-items:flex-start;padding:12px;border:1px solid var(--line);border-radius:12px;background:var(--surface)}
.card:hover{border-color:var(--accent)}
.gr{flex:none;width:46px;height:46px;border-radius:10px;color:#fff;display:flex;flex-direction:column;align-items:center;justify-content:center;font-weight:700;line-height:1.05}
.gr b{font-size:19px}.gr small{font-size:11px;opacity:.9;font-weight:600}
.cb{min-width:0;flex:1}.nm{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;display:block;color:var(--text);text-decoration:none}
.nm:hover{color:var(--accent)}.meta{font-size:12.5px;color:var(--text2)}.acts{font-size:12.5px;margin-top:3px;display:flex;gap:10px;flex-wrap:wrap}
.menu{position:absolute;top:6px;right:6px;opacity:0;transition:opacity .1s}.card:hover .menu,.menu:focus-within{opacity:1}
.menu button{padding:1px 7px;font-size:12px;border-radius:6px;background:var(--surface2)}
.empty{padding:22px;text-align:center;border:1px dashed var(--line);border-radius:12px}
footer{margin-top:34px;border-top:1px solid var(--line);padding-top:12px}</style></head><body><div class="wrap">
<div class="top"><img src="/icon.png" alt=""><div class="brand">Layer<span>Proof</span></div>
<div class="nav"><a href="/queue">Print queue</a></div></div>
<div class="tag">Check a sliced print for weak layers, overheating, warping and flow problems before you print it, then fix the speeds automatically.</div>
<label class="drop" id="drop"><input type="file" id="f" accept=".gcode,.3mf,.gco,.g" hidden>
<b>Drop a sliced .gcode or .gcode.3mf here</b><br><span class="muted">or click to choose. Bambu Studio: File &gt; Export &gt; Export plate sliced file.</span></label>
<div class="opts"><label>Action <select id="mode"><option value="">Check only</option>
<option value="balanced" selected>Check + optimize (balanced)</option><option value="speed">Check + optimize (fastest)</option>
<option value="strength">Check + optimize (strongest)</option><option value="quality">Check + optimize (fix risks only)</option></select></label>
<label>Material <select id="mat"><option value="">Auto-detect</option>__MATS__</select></label>
<label>Chamber °C <input id="ch" type="number" style="width:76px" placeholder="auto"></label></div>
<div id="status"></div>
<h2>Recent checks<span class="sp"></span><button class="linkbtn" id="reveal">Open reports folder</button></h2>__RECENT__
<footer class="muted">LayerProof __VER__ · free and open source (GPL-3.0) · runs on this computer, nothing is uploaded.__LINKS__</footer></div>
<script>
const WIN=__WIN__;if(WIN){const hb=()=>fetch('/ping',{cache:'no-store'}).catch(()=>{});hb();setInterval(hb,3000);}
const $=id=>document.getElementById(id);
$('reveal').onclick=()=>fetch('/reveal',{method:'POST'});
const drop=$('drop'),f=$('f'),st=$('status');
['dragenter','dragover'].forEach(e=>drop.addEventListener(e,ev=>{ev.preventDefault();drop.classList.add('on')}));
['dragleave','drop'].forEach(e=>drop.addEventListener(e,ev=>{ev.preventDefault();drop.classList.remove('on')}));
drop.addEventListener('drop',ev=>{if(ev.dataTransfer.files[0])go(ev.dataTransfer.files[0])});
f.addEventListener('change',()=>{if(f.files[0])go(f.files[0])});
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function go(file){st.className='on';st.innerHTML='Checking <b>'+esc(file.name)+'</b>. Large plates take about a minute.<div class="bar"><i></i></div>';
 const q=new URLSearchParams({name:file.name,mode:$('mode').value,material:$('mat').value,chamber:$('ch').value});
 try{const r=await fetch('/analyze?'+q,{method:'POST',body:file});const j=await r.json();
  if(!r.ok)throw new Error(j.error||r.statusText);
  st.innerHTML=`<b>Done.</b> ${esc(j.line)}<br><a href="${j.report}" target="_blank">Open the report</a>`+(j.optimized?` · <a href="${j.optimized}" download>Download optimized file</a>`:'')+
   ` · <button class="linkbtn" onclick="toQueue('${esc(j.queue_file)}',this)">Add ${j.optimized?'optimized file ':''}to print queue</button>`;
  window.open(j.report,'_blank');refreshRecent();}catch(e){st.textContent='Error: '+e.message}}
async function toQueue(file,btn){btn.disabled=true;const r=await fetch('/api/queue/addwork',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({file})});
 const j=await r.json().catch(()=>({}));btn.outerHTML=r.ok?'<a href="/queue">Added to the print queue</a>':'<span>Queue: '+esc(j.error||r.statusText)+'</span>';}
async function refreshRecent(){const r=await fetch('/recent');if(r.ok)$('recent').outerHTML=await r.text();}
async function checkAct(act,id,cur){let body={id};
 if(act==='rename'){const n=prompt('New name for this check:',cur);if(n===null||!n.trim())return;body.name=n.trim();}
 else if(!confirm('Delete this check? Its report'+(cur?' and optimized file':'')+' will be removed from the reports folder.'))return;
 const r=await fetch('/checks/'+act,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 if(!r.ok){const j=await r.json().catch(()=>({}));alert(j.error||r.statusText);}refreshRecent();}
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
        if path == "/recent":
            return self._send(200, _recent_html())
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
        if u.path not in ("/analyze", "/reveal", "/checks/rename", "/checks/delete") and not u.path.startswith("/api/"):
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
        if u.path in ("/checks/rename", "/checks/delete"):
            n = min(int(self.headers.get("Content-Length", "0") or 0), 4096)
            try:
                req = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                req = {}
            found = _check_files(str(req.get("id", "")))
            if not found:
                return self._send(404, json.dumps({"error": "check not found"}), "application/json")
            files, c = found
            if u.path.endswith("rename"):
                c["name"] = str(req.get("name", "")).strip()[:120] or c.get("name")
                with open(files[0], "w", encoding="utf-8") as fh:
                    json.dump(c, fh, default=str)
            else:
                for fp in files:
                    try:
                        os.remove(fp)
                    except OSError:
                        pass
            return self._send(200, "{}", "application/json")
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


def _checks():
    """Every check in the reports folder, newest first: (id, card)."""
    try:
        items = [n for n in os.listdir(WORK) if n.endswith(".layerproof.json")]
    except OSError:
        return []
    items.sort(key=lambda n: os.path.getmtime(os.path.join(WORK, n)), reverse=True)
    out = []
    for n in items:
        try:
            with open(os.path.join(WORK, n), encoding="utf-8") as fh:
                out.append((n[: -len(".layerproof.json")], json.load(fh)))
        except (OSError, ValueError):
            continue
    return out


def _hm(secs):
    m = int(round((secs or 0) / 60))
    return f"{m // 60} h {m % 60:02d} m" if m >= 60 else f"{m} min"


def _recent_html(limit=12):
    rows = []
    for cid, c in _checks()[:limit]:
        g = c.get("grade_after") or c.get("grade", "")
        sc = c.get("score_after", c.get("score", ""))
        t = c.get("time_after_s") or c.get("time_s") or 0
        name = c.get("name") or c.get("file", "")
        if name.startswith(".") and name[1:2].isdigit():      # pre-0.4.1 checks from the slicer
            name = " ".join(x for x in (str(c.get("printer", "")).replace("Bambu Lab ", ""), str(c.get("material", "")),
                                        f"{c.get('grams') or 0:.0f} g", _hm(c.get("time_s"))) if x)
        rep = "/files/" + urllib.parse.quote(c.get("report", ""))
        acts = [f'<a href="{rep}" target="_blank">Report</a>']
        if c.get("optimized"):
            acts.append(f'<a href="/files/{urllib.parse.quote(c["optimized"])}" download>Optimized file</a>')
        meta = " · ".join(x for x in (str(c.get("printer", "")).replace("Bambu Lab ", ""), str(c.get("material", "")),
                                       _hm(t), (f"{c['grams']:.0f} g" if c.get("grams") else ""), c.get("when", "")) if x)
        jid, jname = html.escape(json.dumps(cid)), html.escape(json.dumps(name))
        rows.append(
            f'<div class="card"><div class="gr" style="background:{GRADE_COL.get(g, "#888")}"><b>{html.escape(str(g))}</b>'
            f'<small>{html.escape(str(sc))}</small></div><div class="cb">'
            f'<a class="nm" href="{rep}" target="_blank" title="{html.escape(name)}">{html.escape(name)}</a>'
            f'<div class="meta">{html.escape(meta)}</div><div class="acts">{"".join(acts[:1])}'
            f'{(" " + acts[1]) if len(acts) > 1 else ""}</div></div>'
            f'<div class="menu"><button title="Rename" onclick=\'checkAct("rename",{jid},{jname})\'>Rename</button> '
            f'<button title="Delete" onclick=\'checkAct("delete",{jid},{"true" if c.get("optimized") else "false"})\'>Delete</button></div></div>')
    if not rows:
        return '<div id="recent" class="empty muted">Nothing checked yet. Drop a sliced file above, or slice in Bambu Studio with the LayerProof hook.</div>'
    return '<div id="recent" class="cards">' + "".join(rows) + "</div>"


def _check_files(cid):
    """Files that belong to one check, all inside WORK."""
    if not cid or "/" in cid or "\\" in cid or cid.startswith(".."):
        return None
    files = [os.path.join(WORK, cid + ext) for ext in (".layerproof.json", ".layerproof.html")]
    try:
        with open(files[0], encoding="utf-8") as fh:
            c = json.load(fh)
        if c.get("optimized"):
            files.append(os.path.join(WORK, os.path.basename(c["optimized"])))
    except (OSError, ValueError):
        return None
    return files, c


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
