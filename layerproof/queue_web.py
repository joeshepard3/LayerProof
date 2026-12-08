"""The Print queue page of the LayerProof app window, and its small JSON API.

Routes (all on 127.0.0.1, same-origin POSTs only; app.py enforces the origin check):
  GET  /queue                  the page
  GET  /api/queue              queue + live printer status
  POST /api/queue/add?name=    body = file bytes
  POST /api/queue/addwork      body = {"file": "<name in LayerProof Reports>"}
  POST /api/queue/<action>     body = JSON {"id": ...}; actions: remove, up, down, top, start,
                               studio, done, retry, options, clear
  GET  /api/printer            printer settings without the access code
  POST /api/printer            save printer settings (the user types the access code)
"""
from __future__ import annotations

import json
import os
import re
import threading

from . import printer as pr
from . import printqueue as pq

_lock = threading.Lock()
_queue: pq.PrintQueue | None = None


def get_queue() -> pq.PrintQueue:
    global _queue
    with _lock:
        if _queue is None:
            os.makedirs(pq.inbox_dir(), exist_ok=True)
            _queue = pq.PrintQueue(link=pr.make_link(pr.PrinterConfig.load()), inbox=pq.inbox_dir())
        return _queue


def reset_link(cfg: pr.PrinterConfig):
    q = get_queue()
    old = q.link
    q.link = pr.make_link(cfg)
    if old is not None:
        old.close()


_TEMP = re.compile(r"^(\.\d+\.\d+)\.(gcode|gco|g)$", re.I)


def _readable(name: str) -> str:
    """Jobs queued before 0.4.1 kept the slicer's temp name (.8288.6.gcode). Show the
    name from that check's card in LayerProof Reports instead, if it is still there."""
    m = _TEMP.match(name or "")
    if not m:
        return name
    try:
        with open(os.path.join(os.path.expanduser("~"), "LayerProof Reports", m.group(1) + ".layerproof.json"),
                  encoding="utf-8") as fh:
            c = json.load(fh)
    except (OSError, ValueError):
        return name
    if c.get("name") and not _TEMP.match(c["name"]):
        return c["name"]
    secs = int(round((c.get("time_s") or 0) / 60))
    t = f"{secs // 60} h {secs % 60:02d} m" if secs >= 60 else f"{secs} min"
    bits = [str(c.get("printer", "")).replace("Bambu Lab ", ""), str(c.get("material", "")),
            f"{c.get('grams') or 0:.0f} g", t]
    return " ".join(x for x in bits if x) or name


def handle_get(path: str):
    """Returns (code, body, ctype) or None if the path is not ours."""
    if path == "/queue":
        return 200, PAGE, "text/html; charset=utf-8"
    if path == "/api/queue":
        snap = get_queue().snapshot()
        cfg = pr.PrinterConfig.load()
        snap["printer_name"] = cfg.name or ("Simulated printer" if cfg.mode == "sim" else "Printer")
        for j in snap.get("jobs", []):
            j["name"] = _readable(j.get("name", ""))
        return 200, json.dumps(snap, default=str), "application/json"
    if path == "/api/printer":
        return 200, json.dumps(pr.PrinterConfig.load().public()), "application/json"
    return None


def _json(body: bytes) -> dict:
    try:
        d = json.loads(body.decode("utf-8") or "{}")
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def handle_post(path: str, query: dict, read_body, work_dir: str):
    """read_body(limit) -> bytes. Returns (code, body, ctype) or None."""
    if not (path.startswith("/api/queue/") or path == "/api/printer"):
        return None
    try:
        q = get_queue()
        if path == "/api/printer":
            d = _json(read_body(4096))
            cfg = pr.PrinterConfig.load()
            mode = d.get("mode", "lan")
            if mode not in ("lan", "sim"):
                raise pq.QueueError("bad mode")
            host, serial = str(d.get("host", "")).strip(), str(d.get("serial", "")).strip().upper()
            if mode == "lan":
                if not pr.valid_host(host):
                    raise pq.QueueError("enter the printer's IP address (printer screen: Settings > Network)")
                if not pr.valid_serial(serial):
                    raise pq.QueueError("enter the printer's serial number (printer screen: Settings > Device)")
            if (host, serial) != (cfg.host, cfg.serial):
                cfg.cert_sha256 = ""          # a different printer: trust its certificate afresh
            cfg.host, cfg.serial, cfg.mode = host, serial, mode
            cfg.name = str(d.get("name", ""))[:60]
            code = str(d.get("access_code", "")).strip()
            if code:
                if not re.fullmatch(r"[A-Za-z0-9]{4,32}", code):
                    raise pq.QueueError("the access code is the 8 characters on the printer screen")
                cfg.access_code = code
            if d.get("forget_code"):
                cfg.access_code = ""
            cfg.save()
            reset_link(cfg)
            return 200, json.dumps(cfg.public()), "application/json"
        action = path[len("/api/queue/"):]
        if action == "add":
            n = int(query.get("_len", "0"))
            if n <= 0 or n > 1024 * 1024 * 1024:
                raise pq.QueueError("empty or too large")
            name = re.sub(r"[^\w.\- ]", "_", os.path.basename(query.get("name", "job.gcode.3mf")))[:120]
            tmp_dir = os.path.join(q.store, "incoming")
            os.makedirs(tmp_dir, exist_ok=True)
            tmp = os.path.join(tmp_dir, name)
            with open(tmp, "wb") as fh:
                left = n
                while left:
                    chunk = read_body(min(left, 1 << 20))
                    if not chunk:
                        break
                    fh.write(chunk)
                    left -= len(chunk)
            try:
                job = q.add(tmp, name)
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            return 200, json.dumps({"id": job["id"]}), "application/json"
        d = _json(read_body(65536))
        if action == "addwork":
            name = os.path.basename(str(d.get("file", "")))
            full = os.path.join(work_dir, name)
            if not name or not os.path.isfile(full):
                raise pq.QueueError("file not found in the reports folder")
            job = q.add(full, name, meta=d.get("meta") or {})
            return 200, json.dumps({"id": job["id"]}), "application/json"
        jid = str(d.get("id", ""))
        if action == "remove":
            q.remove(jid)
        elif action in ("up", "down", "top"):
            q.move(jid, {"up": -1, "down": 1, "top": -10_000}[action])
        elif action == "start":
            job = q.start_next(jid, d.get("plate_cleared") is True)
            return 200, json.dumps({"started": job["id"]}), "application/json"
        elif action == "studio":
            q.open_in_studio(jid)
        elif action == "done":
            q.mark(jid, pq.DONE)
        elif action == "retry":
            q.requeue(jid)
        elif action == "options":
            q.set_options(jid, d.get("plate"), d.get("use_ams"), d.get("ams_mapping"))
        elif action == "clear":
            q.clear_finished()
        elif action == "inbox":
            os.makedirs(pq.inbox_dir(), exist_ok=True)
            os.startfile(pq.inbox_dir())  # type: ignore[attr-defined]
        else:
            return 404, json.dumps({"error": "unknown action"}), "application/json"
        return 200, "{}", "application/json"
    except pq.QueueError as exc:
        return 400, json.dumps({"error": str(exc)}), "application/json"
    except Exception as exc:
        return 500, json.dumps({"error": f"{exc.__class__.__name__}: {exc}"}), "application/json"


PAGE = r"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>LayerProof - Print queue</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" href="/icon.png">
<style>:root{--bg:#f6f6f4;--surface:#fff;--text:#191919;--text2:#666;--line:#e3e3e0;--accent:#257de0;--good:#1c8a4b;--warn:#c27c00;--bad:#d23b3b}
@media (prefers-color-scheme:dark){:root{--bg:#111;--surface:#191919;--text:#efefef;--text2:#9c9c9c;--line:#2c2c2c;--accent:#338ced;--good:#3fb46e;--warn:#e0a030;--bad:#ef6060}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 system-ui,"Segoe UI",sans-serif}
.wrap{max-width:860px;margin:0 auto;padding:32px 20px}.top{display:flex;align-items:center;gap:12px}.top img{width:36px;height:36px}
.brand{font-size:22px;font-weight:700}.brand span{color:var(--accent)}.nav{margin-left:auto;font-size:14px}
a{color:var(--accent)}.card{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:16px;margin-top:16px}
.muted{color:var(--text2);font-size:13px}.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
button,input,select{font:inherit;padding:6px 11px;border-radius:8px;border:1px solid var(--line);background:var(--surface);color:var(--text)}
button{cursor:pointer}button.primary{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:600}
button.go{background:var(--good);border-color:var(--good);color:#fff;font-weight:600;padding:10px 16px}
button:disabled{opacity:.45;cursor:default}.sm{padding:3px 8px;font-size:13px}
.pill{display:inline-block;padding:1px 9px;border-radius:999px;font-size:12px;font-weight:600;color:#fff;background:var(--text2)}
.stat{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:10px;margin-top:10px}
.stat div b{display:block;font-size:20px}.bar{height:8px;background:var(--line);border-radius:4px;overflow:hidden;margin-top:8px}.bar i{display:block;height:100%;background:var(--good)}
table{width:100%;border-collapse:collapse}td{padding:9px 6px;border-bottom:1px solid var(--line);vertical-align:top}tr:last-child td{border-bottom:0}
.job{display:grid;grid-template-columns:26px minmax(0,1fr) auto;gap:4px 10px;padding:11px 2px;border-bottom:1px solid var(--line);align-items:start}
.job:last-child{border-bottom:0}.job .n{color:var(--text2);font-size:13px;padding-top:2px}.job .nm{font-weight:600;word-break:break-word}
.job .ctl{display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end}
@media(max-width:640px){.job{grid-template-columns:22px minmax(0,1fr)}.job .ctl{grid-column:2;justify-content:flex-start}}
.top{flex-wrap:wrap}.nav{white-space:nowrap}.drop{border:2px dashed var(--line);border-radius:12px;padding:18px;text-align:center;cursor:pointer;display:block}
.drop.on{border-color:var(--accent)}.err{color:var(--bad)}.sw{display:inline-block;width:12px;height:12px;border-radius:3px;border:1px solid var(--line);vertical-align:-1px}
.banner{border-left:4px solid var(--warn)}dialog{border:1px solid var(--line);border-radius:12px;background:var(--surface);color:var(--text);max-width:520px}
label.f{display:block;margin-top:8px;font-size:13px;color:var(--text2)}label.f input,label.f select{display:block;width:100%;margin-top:3px;color:var(--text)}
</style></head><body><div class="wrap">
<div class="top"><img src="/icon.png" alt=""><div class="brand">Layer<span>Proof</span> <span style="color:var(--text);font-weight:600">Print queue</span></div>
<div class="nav"><a href="/">Check a file</a> · <a href="#" id="setup">Printer settings</a></div></div>

<div class="card" id="pcard"><div class="row"><b id="pname">Printer</b><span class="pill" id="pstate">...</span><span class="muted" id="pmsg"></span></div>
<div class="stat" id="pstat"></div><div class="bar"><i id="pbar" style="width:0"></i></div></div>

<div class="card banner" id="next" hidden></div>

<div class="card"><div class="row" style="justify-content:space-between"><b>Queue</b><span><button class="sm" id="clear">Remove finished</button></span></div>
<div id="jobs"></div>
<label class="drop" id="drop"><input type="file" id="f" accept=".3mf,.gcode" hidden multiple><b>Add files</b> <span class="muted">drop .gcode.3mf files here, or click. Or in Bambu Studio choose File &gt; Export &gt; Export plate sliced file and save it in <a href="#" id="inbox">your LayerProof Queue folder</a>; it joins the queue by itself.</span></label>
<div id="msg" class="muted" style="margin-top:8px"></div></div>

<div class="card muted" id="log"></div>
<p class="muted">LayerProof never starts a print on its own. Each start needs you to confirm the plate is clear, and the printer must be idle or finished. Your access code stays on this PC.</p>
</div>

<dialog id="dlg"><form method="dialog" id="pform"><b>Printer settings</b>
<p class="muted">On the printer screen, open Settings &gt; Network (or WLAN) for the IP address and LAN access code, and Settings &gt; Device for the serial number. LAN access must be on. The access code is saved only on this PC, encrypted for your Windows account.</p>
<p class="muted">Live status works with LAN access on. <b>Sending</b> a print from LayerProof also needs LAN Only mode with Developer Mode on (this turns off Bambu cloud and the Handy app) and a USB drive in the printer. Without that, use Open in Studio and press Print there.</p>
<label class="f">Connection <select name="mode"><option value="lan">Bambu printer on my network</option><option value="sim">Simulated printer (try the queue without printing)</option></select></label>
<label class="f">Name <input name="label" placeholder="P2S"></label>
<label class="f">IP address <input name="host" placeholder="192.168.1.50" autocomplete="off"></label>
<label class="f">Serial number <input name="serial" autocomplete="off"></label>
<label class="f">LAN access code <input name="access_code" type="password" autocomplete="new-password" placeholder=""></label>
<label class="f" style="display:flex;gap:6px;align-items:center"><input type="checkbox" name="forget_code" style="width:auto;display:inline"> Forget the saved access code</label>
<div id="perr" class="err"></div>
<div class="row" style="margin-top:14px;justify-content:flex-end"><button value="cancel" formnovalidate>Cancel</button><button class="primary" id="psave" value="default">Save</button></div></form></dialog>

<dialog id="cdlg"><b>Start the next print?</b><div id="cbody" style="margin-top:8px"></div>
<label style="display:flex;gap:8px;margin-top:12px;align-items:flex-start"><input type="checkbox" id="ccheck" style="margin-top:4px"> <span><b>The build plate is empty and clean</b>, and it is seated on the printer.</span></label>
<div id="cerr" class="err"></div>
<div class="row" style="margin-top:14px;justify-content:flex-end"><button id="cno">Cancel</button><button class="go" id="cyes" disabled>Start print</button></div></dialog>

<script>
const WIN=__WIN__;if(WIN){const hb=()=>fetch('/ping',{cache:'no-store'}).catch(()=>{});hb();setInterval(hb,3000);}
const $=id=>document.getElementById(id);
const esc=t=>String(t??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const SL={waiting:'Waiting',sending:'Sending',starting:'Starting',printing:'Printing',done:'Printed',failed:'Failed',in_studio:'Opened in Studio'};
const SC={waiting:'var(--text2)',sending:'var(--accent)',starting:'var(--accent)',printing:'var(--good)',done:'var(--good)',failed:'var(--bad)',in_studio:'var(--warn)'};
const PC={RUNNING:'var(--good)',PREPARE:'var(--accent)',PAUSE:'var(--warn)',FINISH:'var(--good)',FAILED:'var(--bad)',IDLE:'var(--text2)',OFFLINE:'var(--bad)'};
let snap=null,lastState=null;
async function post(a,body){const r=await fetch('/api/queue/'+a,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})});
 const j=await r.json().catch(()=>({}));if(!r.ok){$('msg').innerHTML='<span class="err">'+esc(j.error||r.statusText)+'</span>';throw new Error(j.error)}$('msg').textContent='';refresh();return j}
const mins=m=>m==null?'-':(m>=60?Math.floor(m/60)+' h '+Math.round(m%60)+' min':Math.round(m)+' min');
function render(s){snap=s;const p=s.printer;$('pname').textContent=s.printer_name||'Printer';
 $('pstate').textContent=p.online?p.state:'OFFLINE';$('pstate').style.background=PC[p.online?p.state:'OFFLINE']||'var(--text2)';
 $('pmsg').textContent=p.online?(p.job?p.job:''):(p.message||'');
 $('pstat').innerHTML=p.online?`<div><b>${p.percent??'-'}%</b><span class="muted">progress</span></div><div><b>${mins(p.remaining_min)}</b><span class="muted">left</span></div>
  <div><b>${p.layer??'-'} / ${p.total_layers??'-'}</b><span class="muted">layer</span></div><div><b>${p.nozzle??'-'}°</b><span class="muted">nozzle ${p.nozzle_target?'→ '+p.nozzle_target+'°':''}</span></div>
  <div><b>${p.bed??'-'}°</b><span class="muted">bed ${p.bed_target?'→ '+p.bed_target+'°':''}</span></div>`+(p.hms?`<div><b class="err">${p.hms}</b><span class="muted">printer alerts</span></div>`:''):'';
 $('pbar').style.width=(p.online&&p.percent?p.percent:0)+'%';
 if(lastState&&lastState!=='FINISH'&&p.state==='FINISH'){document.title='Print finished - clear the plate';try{const c=new AudioContext(),o=c.createOscillator();o.connect(c.destination);o.start();o.stop(c.currentTime+0.25)}catch(e){}}
 lastState=p.state;
 const nx=s.jobs.find(j=>j.id===s.next);
 if(nx){$('next').hidden=false;$('next').innerHTML=`<div class="row" style="justify-content:space-between"><div><b>Next: ${esc(nx.name)}</b><div class="muted">${s.can_start?'Printer is ready. Clear the plate, then start.':esc(s.why)}</div></div>
  <button class="go" id="startbtn" ${s.can_start?'':'disabled'}>Plate is clear - start next</button></div>`;$('startbtn').onclick=()=>confirmStart(nx)}else{$('next').hidden=true}
 $('jobs').innerHTML=s.jobs.length?s.jobs.map((j,i)=>{const m=j.meta||{};
  const fil=(j.filaments||[]).map(f=>`<span class="sw" style="background:#${esc(f.color)}" title="${esc(f.type)}"></span>`).join(' ');
  const busy=['sending','starting','printing'].includes(j.status);
  return `<div class="job"><div class="n">${i+1}</div><div><span class="nm">${esc(j.name)}</span> <span class="pill" style="background:${SC[j.status]}">${esc(j.status==='waiting'&&!j.is_3mf?'Waiting · Studio only':(SL[j.status]||j.status.replace('_',' ')))}${j.status==='sending'&&j.progress!=null?' '+j.progress+'%':''}</span>
   <div class="muted">${m.score!=null?'score '+esc(m.score)+' '+esc(m.grade||'')+' · ':''}${m.time_min?esc(m.time_min)+' min · ':''}${j.is_3mf?'plate '+j.plate+(j.plates&&j.plates.length>1?' of '+j.plates.length:''):'plain G-code'} ${fil} · added ${esc(j.added)}</div>
   ${j.note?`<div class="muted">${esc(j.note)}</div>`:''}</div>
   <div class="ctl">${busy?'':`<button class="sm" title="Move up" onclick="post('up',{id:'${j.id}'})">↑</button><button class="sm" title="Move down" onclick="post('down',{id:'${j.id}'})">↓</button>
   ${j.plates&&j.plates.length>1?`<select class="sm" onchange="post('options',{id:'${j.id}',plate:+this.value})">${j.plates.map(n=>`<option ${n==j.plate?'selected':''}>${n}</option>`).join('')}</select>`:''}
   <button class="sm" title="Open in Bambu Studio and press Print there" onclick="post('studio',{id:'${j.id}'})">Open in Studio</button>
   ${['failed','done','in_studio'].includes(j.status)?`<button class="sm" onclick="post('retry',{id:'${j.id}'})">Requeue</button>`:''}
   ${j.status==='in_studio'?`<button class="sm" onclick="post('done',{id:'${j.id}'})">Mark printed</button>`:''}
   <button class="sm" title="Remove from queue" onclick="if(confirm('Remove ${esc(j.name).replace(/'/g,'')} from the queue?'))post('remove',{id:'${j.id}'})">✕</button>`}</div></div>`}).join(''):'<div class="muted" style="padding:8px 2px">The queue is empty. Add checked files below, or choose Add to queue in the after-slice window.</div>';
 $('log').innerHTML=s.events.length?s.events.map(esc).join('<br>'):'No activity yet.';}
async function refresh(){try{const r=await fetch('/api/queue',{cache:'no-store'});render(await r.json())}catch(e){}}
function confirmStart(j){const p=snap.printer;
 const ams=(j.filaments||[]).map(f=>{const slot=(j.ams_mapping||[])[f.id-1];const t=(p.ams||[]).find(x=>x.slot===slot);
  return `<div class="muted"><span class="sw" style="background:#${esc(f.color)}"></span> filament ${f.id} ${esc(f.type)} → ${slot>=0?'AMS slot '+(slot+1):'external spool'} ${t?`<span class="sw" style="background:#${esc(t.color)}"></span> ${esc(t.type)}`:''}${t&&t.type&&f.type&&t.type!==f.type?' <span class="err">type differs</span>':''}</div>`}).join('');
 $('cbody').innerHTML=`<div><b>${esc(j.name)}</b>, plate ${j.plate}</div><div class="muted">Printer: ${esc(p.state)}${p.job?' (last job '+esc(p.job)+')':''}</div>${ams?'<div style="margin-top:6px">'+ams+'</div>':''}`;
 $('ccheck').checked=false;$('cyes').disabled=true;$('cerr').textContent='';$('cdlg').showModal();
 $('cyes').onclick=async()=>{$('cyes').disabled=true;try{await post('start',{id:j.id,plate_cleared:$('ccheck').checked===true});$('cdlg').close()}catch(e){$('cerr').textContent=e.message}}}
$('ccheck').onchange=()=>{$('cyes').disabled=!$('ccheck').checked};$('cno').onclick=()=>$('cdlg').close();
$('clear').onclick=()=>post('clear');$('inbox').onclick=ev=>{ev.preventDefault();ev.stopPropagation();post('inbox')};
$('setup').onclick=async ev=>{ev.preventDefault();const c=await (await fetch('/api/printer')).json();const f=$('pform');
 f.mode.value=c.mode||'lan';f.elements.label.value=c.name||'';f.host.value=c.host||'';f.serial.value=c.serial||'';f.access_code.value='';f.forget_code.checked=false;
 f.access_code.placeholder=c.has_code?'saved (leave blank to keep)':'8 characters from the printer screen';$('perr').textContent='';$('dlg').showModal()};
$('psave').onclick=async ev=>{ev.preventDefault();const f=$('pform');
 const body={mode:f.mode.value,name:f.elements.label.value,host:f.host.value,serial:f.serial.value,access_code:f.access_code.value,forget_code:f.forget_code.checked};
 f.access_code.value='';const r=await fetch('/api/printer',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 const j=await r.json();if(!r.ok){$('perr').textContent=j.error;return}$('dlg').close();refresh()};
const drop=$('drop'),fi=$('f');
['dragenter','dragover'].forEach(e=>drop.addEventListener(e,ev=>{ev.preventDefault();drop.classList.add('on')}));
['dragleave','drop'].forEach(e=>drop.addEventListener(e,ev=>{ev.preventDefault();drop.classList.remove('on')}));
drop.addEventListener('drop',ev=>addFiles(ev.dataTransfer.files));fi.addEventListener('change',()=>addFiles(fi.files));
async function addFiles(files){for(const file of files){$('msg').textContent='Adding '+file.name+' ...';
 const r=await fetch('/api/queue/add?name='+encodeURIComponent(file.name),{method:'POST',body:file});const j=await r.json().catch(()=>({}));
 if(!r.ok){$('msg').innerHTML='<span class="err">'+esc(j.error||r.statusText)+'</span>';return}}$('msg').textContent='';fi.value='';refresh()}
refresh();setInterval(refresh,2500);
</script></body></html>"""


def sending() -> bool:
    """True while a job is uploading or waiting to start: keep the app alive until it is handed over."""
    q = _queue
    if q is None:
        return False
    return any(j["status"] in (pq.SENDING, pq.STARTING) for j in q.jobs)
