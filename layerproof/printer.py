"""Talking to a Bambu Lab printer on the local network, with the Python standard library only.

What this does
  * Reads live status over MQTT (TLS, port 8883, user "bblp", password = the printer's
    LAN access code). Read-only status works in normal cloud mode as long as LAN access
    is on; nothing is sent to the printer except a "pushall" request for a full report.
  * Sends a job only when asked (the P2S needs a USB drive in it for storage): uploads the file over implicit FTPS (port 990) and
    publishes a "project_file" print command. On firmware with Bambu's 2025
    authorization control, third-party print commands are refused unless the printer
    is in LAN-only + Developer mode; the queue then falls back to opening the file in
    Bambu Studio for the user to press Print.

The access code is stored only on this computer, in %APPDATA%\\LayerProof\\printer.json,
encrypted with Windows DPAPI (readable only by the same Windows user). It is never
written to the program folder, the reports folder or any log, and never returned to
the app page.

The printer's TLS certificate is self-signed, so it cannot be checked against a public
authority. Instead the first certificate seen is remembered (trust on first use) and a
later change is refused before the access code is sent.

SimPrinter is a simulated printer with the same interface, for tests and demo mode.
"""
from __future__ import annotations

import base64
import ftplib
import hashlib
import json
import os
import re
import socket
import ssl
import struct
import threading
import time
import zipfile

MQTT_PORT = 8883
FTPS_PORT = 990
USER = "bblp"

ACTIVE = {"PREPARE", "RUNNING", "PAUSE", "SLICING", "INIT"}      # a print owns the bed
ENDED = {"FINISH", "FAILED"}                                       # bed probably not empty
IDLE = {"IDLE"}


# --------------------------------------------------------------------------- settings

def config_dir() -> str:
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "LayerProof")


def _dpapi(data: bytes, protect: bool) -> bytes | None:
    """Windows DPAPI for the current user. None if unavailable."""
    try:
        import ctypes
        from ctypes import wintypes

        class BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        crypt = ctypes.windll.crypt32
        kernel = ctypes.windll.kernel32
        buf = ctypes.create_string_buffer(data, len(data))
        src = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        out = BLOB()
        fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
        if not fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out)):
            return None
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            kernel.LocalFree(out.pbData)
    except Exception:
        return None


def _seal(secret: str) -> str:
    enc = _dpapi(secret.encode("utf-8"), True)
    if enc is not None:
        return "dpapi:" + base64.b64encode(enc).decode("ascii")
    return "plain:" + base64.b64encode(secret.encode("utf-8")).decode("ascii")


def _unseal(blob: str) -> str:
    kind, _, b = (blob or "").partition(":")
    raw = base64.b64decode(b or "")
    if kind == "dpapi":
        dec = _dpapi(raw, False)
        return dec.decode("utf-8") if dec is not None else ""
    return raw.decode("utf-8") if kind == "plain" else ""


class PrinterConfig:
    """Printer connection settings. The access code lives only in printer.json under %APPDATA%."""

    FIELDS = ("name", "host", "serial", "cert_sha256", "mode")

    def __init__(self, name="", host="", serial="", access_code="", cert_sha256="", mode="lan"):
        self.name, self.host, self.serial = name, host, serial
        self.access_code = access_code
        self.cert_sha256 = cert_sha256
        self.mode = mode           # "lan" (real printer) or "sim" (simulated, demo)

    @property
    def complete(self) -> bool:
        if self.mode == "sim":
            return True
        return bool(self.host and self.serial and self.access_code)

    def public(self) -> dict:
        """What the app page may see: never the access code itself."""
        return dict(name=self.name, host=self.host, serial=self.serial, mode=self.mode,
                    has_code=bool(self.access_code), pinned=bool(self.cert_sha256))

    @staticmethod
    def path(base: str | None = None) -> str:
        return os.path.join(base or config_dir(), "printer.json")

    @classmethod
    def load(cls, base: str | None = None) -> "PrinterConfig":
        try:
            with open(cls.path(base), encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            return cls()
        c = cls(**{k: str(d.get(k, "")) for k in cls.FIELDS})
        c.mode = c.mode or "lan"
        try:
            c.access_code = _unseal(d.get("access_code", ""))
        except Exception:
            c.access_code = ""
        return c

    def save(self, base: str | None = None) -> None:
        p = self.path(base)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        d = {k: getattr(self, k) for k in self.FIELDS}
        d["access_code"] = _seal(self.access_code) if self.access_code else ""
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
        os.replace(tmp, p)


def valid_host(h: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9.\-:]{1,253}", h or ""))


def valid_serial(s: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9]{6,32}", s or ""))


# --------------------------------------------------------------------------- tiny MQTT 3.1.1

def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n % 128
        n //= 128
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _s(x: str | bytes) -> bytes:
    b = x.encode("utf-8") if isinstance(x, str) else x
    return struct.pack(">H", len(b)) + b


def mqtt_connect_packet(client_id: str, user: str | None, password: str | None, keepalive=30) -> bytes:
    flags = 0x02
    payload = _s(client_id)
    if user is not None:
        flags |= 0x80
        payload += _s(user)
    if password is not None:
        flags |= 0x40
        payload += _s(password)
    var = _s("MQTT") + bytes([4, flags]) + struct.pack(">H", keepalive)
    body = var + payload
    return b"\x10" + _varint(len(body)) + body


def mqtt_subscribe_packet(pid: int, topic: str, qos=0) -> bytes:
    body = struct.pack(">H", pid) + _s(topic) + bytes([qos])
    return b"\x82" + _varint(len(body)) + body


def mqtt_publish_packet(topic: str, payload: bytes) -> bytes:
    body = _s(topic) + payload
    return b"\x30" + _varint(len(body)) + body


def _read_exact(sock, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("connection closed")
        buf += chunk
    return bytes(buf)


def mqtt_read_packet(sock) -> tuple[int, int, bytes]:
    """Returns (packet type, flags, body)."""
    h = _read_exact(sock, 1)[0]
    mult, n = 1, 0
    for _ in range(4):
        b = _read_exact(sock, 1)[0]
        n += (b & 0x7F) * mult
        if not b & 0x80:
            break
        mult *= 128
    if n > 16 * 1024 * 1024:
        raise ConnectionError("oversized MQTT packet")
    return h >> 4, h & 0x0F, _read_exact(sock, n) if n else b""


def mqtt_parse_publish(flags: int, body: bytes) -> tuple[str, bytes, int | None]:
    tl = struct.unpack(">H", body[:2])[0]
    topic = body[2:2 + tl].decode("utf-8", "replace")
    i = 2 + tl
    pid = None
    if (flags >> 1) & 0x3:
        pid = struct.unpack(">H", body[i:i + 2])[0]
        i += 2
    return topic, body[i:], pid


# --------------------------------------------------------------------------- status

def _num(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def normalize(report: dict, connected: bool, age_s: float | None, message: str = "") -> dict:
    """Turn Bambu's raw 'print' report into the few numbers the queue and the page need."""
    p = report or {}
    state = str(p.get("gcode_state") or ("UNKNOWN" if connected else "OFFLINE")).upper()
    trays = []
    for unit in ((p.get("ams") or {}).get("ams") or []):
        for t in unit.get("tray") or []:
            try:
                slot = int(unit.get("id", 0)) * 4 + int(t.get("id", 0))
            except (TypeError, ValueError):
                continue
            trays.append(dict(slot=slot, type=t.get("tray_type") or "", color=(t.get("tray_color") or "")[:6]))
    return dict(
        online=bool(connected), state=state, age_s=age_s, message=message,
        percent=_num(p.get("mc_percent")), remaining_min=_num(p.get("mc_remaining_time")),
        layer=_num(p.get("layer_num")), total_layers=_num(p.get("total_layer_num")),
        nozzle=_num(p.get("nozzle_temper")), nozzle_target=_num(p.get("nozzle_target_temper")),
        bed=_num(p.get("bed_temper")), bed_target=_num(p.get("bed_target_temper")),
        job=str(p.get("subtask_name") or ""), print_error=int(_num(p.get("print_error"), 0) or 0),
        hms=len(p.get("hms") or []), ams=trays,
        last_command=dict(command=p.get("command"), result=p.get("result"), reason=p.get("reason"))
        if p.get("command") else None,
    )


def print_command(remote_name: str, plate: int = 1, subtask_name: str = "", use_ams: bool = True,
                  ams_mapping: list[int] | None = None, timelapse=False, bed_leveling=True,
                  seq: str = "1", md5: str = "") -> dict:
    """The MQTT 'project_file' command that starts a .gcode.3mf already in the printer's FTP root.

    P2S firmware 01.02 reads the integer fields auto_bed_leveling (0 off, 1 on, 2 auto) and
    extrude_cali_flag; the boolean ones are kept for X1/P1/A1. The url needs three slashes and
    must name the file where it was uploaded (the root); file:///sdcard fails on the P2S.
    Sources: OpenBambuAPI, ha-bambulab issue 2207 / PR 2224."""
    return {"print": {
        "sequence_id": seq, "command": "project_file",
        "param": f"Metadata/plate_{int(plate)}.gcode",
        "project_id": "0", "profile_id": "0", "task_id": "0", "subtask_id": "0",
        "subtask_name": subtask_name or remote_name.split(".")[0],
        "url": f"ftp:///{remote_name}", "file": remote_name, "md5": md5.upper(),
        "timelapse": bool(timelapse), "bed_type": "auto",
        "bed_leveling": bool(bed_leveling), "auto_bed_leveling": 2 if bed_leveling else 0,
        "flow_cali": False, "extrude_cali_flag": 0, "vibration_cali": False, "layer_inspect": True,
        "use_ams": bool(use_ams), "ams_mapping": list(ams_mapping or []),
    }}


def file_md5(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest().upper()


# --------------------------------------------------------------------------- .gcode.3mf helpers

def threemf_info(path: str) -> dict:
    """Plates and filaments inside a Bambu .gcode.3mf. Empty for plain G-code."""
    info = dict(is_3mf=False, plates=[], filaments=[])
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            info["is_3mf"] = True
            info["plates"] = sorted(int(m.group(1)) for n in names
                                    if (m := re.fullmatch(r"Metadata/plate_(\d+)\.gcode", n)))
            if "Metadata/slice_info.config" in names:
                xml = z.read("Metadata/slice_info.config").decode("utf-8", "replace")
                for m in re.finditer(r"<filament\b([^>]*)/?>", xml):
                    a = dict(re.findall(r'(\w+)="([^"]*)"', m.group(1)))
                    try:
                        fid = int(a.get("id", "0"))
                    except ValueError:
                        continue
                    info["filaments"].append(dict(id=fid, type=a.get("type", ""),
                                                  color=a.get("color", "").lstrip("#")[:6]))
    except (zipfile.BadZipFile, OSError, KeyError):
        pass
    return info


def default_ams_mapping(filaments: list[dict]) -> list[int]:
    """Project filament N goes to AMS slot N-1, Bambu Studio's default when colours match.
    Index = filament id - 1; unused positions are -1."""
    if not filaments:
        return []
    n = max(f["id"] for f in filaments)
    m = [-1] * n
    for f in filaments:
        m[f["id"] - 1] = f["id"] - 1
    return m


def remote_name_for(job_id: str, name: str) -> str:
    stem = name
    for ext in (".gcode.3mf", ".3mf", ".gcode"):
        if stem.lower().endswith(ext):
            stem = stem[: -len(ext)]
            break
    stem = re.sub(r"[^A-Za-z0-9_\-]", "_", stem)[:40].strip("_") or "job"
    return f"LP_{job_id}_{stem}.gcode.3mf"


# --------------------------------------------------------------------------- FTPS

class ImplicitFTPS(ftplib.FTP_TLS):
    """Implicit FTPS (TLS from the first byte) with TLS session reuse on the data channel,
    which Bambu printers require. Also skips the TLS close on the data socket, which the
    printer does not answer and which otherwise hangs ftplib."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._sock = None

    @property
    def sock(self):
        return self._sock

    @sock.setter
    def sock(self, value):
        if value is not None and not isinstance(value, ssl.SSLSocket):
            value = self.context.wrap_socket(value, server_hostname=self.host)
        self._sock = value

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(conn, server_hostname=self.host, session=self.sock.session)
        return conn, size

    def store(self, remote: str, fh, progress=None, blocksize=1 << 16):
        self.voidcmd("TYPE I")
        conn, _ = self.ntransfercmd("STOR " + remote)
        sent = 0
        try:
            while True:
                buf = fh.read(blocksize)
                if not buf:
                    break
                conn.sendall(buf)
                sent += len(buf)
                if progress:
                    progress(sent)
        finally:
            conn.close()
        return self.voidresp()


def _insecure_context() -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE      # self-signed; we pin the fingerprint instead
    # P2S firmware 01.02 does not answer a TLS 1.3 hello (ha-bambulab); 1.2 works on all models.
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    return ctx


class CertificateChanged(Exception):
    pass


class SendRefused(Exception):
    """The printer did not accept the print command (often: needs LAN-only + Developer mode)."""


# --------------------------------------------------------------------------- printer links

class PrinterLink:
    """Interface the queue uses."""

    def status(self) -> dict:
        raise NotImplementedError

    def send_job(self, local_path: str, remote_name: str, plate: int, subtask_name: str,
                 use_ams: bool, ams_mapping: list[int], progress=None) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass


class BambuLan(PrinterLink):
    """Live status over MQTT plus upload and start. One background thread; reconnects."""

    def __init__(self, cfg: PrinterConfig, on_pin=None, use_tls=True, port=MQTT_PORT,
                 ftp_port=FTPS_PORT, pushall_every_s=600):
        self.cfg = cfg
        self.on_pin = on_pin            # called with a new fingerprint on first connect
        self.use_tls = use_tls          # False only for the plaintext test broker
        self.port, self.ftp_port = port, ftp_port
        self.pushall_every_s = pushall_every_s
        self.report: dict = {}
        self.connected = False
        self.last_msg = None
        self.message = "connecting"
        self._sock = None
        self._send_lock = threading.Lock()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._seq = int(time.time()) % 100000
        self._thread = threading.Thread(target=self._run, daemon=True, name="lp-mqtt")
        self._thread.start()

    # -- connection
    def _open(self):
        raw = socket.create_connection((self.cfg.host, self.port), timeout=10)
        if not self.use_tls:
            return raw
        s = _insecure_context().wrap_socket(raw, server_hostname=self.cfg.serial or None)
        fp = hashlib.sha256(s.getpeercert(binary_form=True) or b"").hexdigest()
        if self.cfg.cert_sha256 and fp != self.cfg.cert_sha256:
            s.close()
            raise CertificateChanged("printer certificate changed since it was first seen; "
                                     "re-enter the printer settings to trust the new one")
        if not self.cfg.cert_sha256:
            self.cfg.cert_sha256 = fp
            if self.on_pin:
                self.on_pin(fp)
        return s

    def _run(self):
        backoff = 2
        while not self._stop.is_set():
            try:
                s = self._open()
                s.settimeout(10)
                s.sendall(mqtt_connect_packet(f"layerproof-{os.getpid()}", USER, self.cfg.access_code))
                t, _, body = mqtt_read_packet(s)
                if t != 2 or len(body) < 2:
                    raise ConnectionError("no CONNACK")
                if body[1] != 0:
                    raise PermissionError("printer refused the login (check the access code)"
                                          if body[1] in (4, 5) else f"printer refused connection ({body[1]})")
                s.sendall(mqtt_subscribe_packet(1, f"device/{self.cfg.serial}/report"))
                self._sock = s
                self.connected, self.message, backoff = True, "", 2
                self._pushall()
                last_ping = last_push = time.time()
                s.settimeout(1.0)
                while not self._stop.is_set():
                    now = time.time()
                    if now - last_ping > 20:
                        self._raw_send(b"\xc0\x00")
                        last_ping = now
                    if now - last_push > self.pushall_every_s:
                        self._pushall()
                        last_push = now
                    try:
                        t, flags, body = mqtt_read_packet(s)
                    except socket.timeout:
                        continue
                    if t == 3:
                        _topic, payload, pid = mqtt_parse_publish(flags, body)
                        if pid is not None:            # QoS 1: acknowledge
                            self._raw_send(b"\x40\x02" + struct.pack(">H", pid))
                        self._on_message(payload)
            except CertificateChanged as exc:
                self.message = str(exc)
                self.connected = False
                self._stop.wait(30)
            except PermissionError as exc:
                self.message = str(exc)
                self.connected = False
                self._stop.wait(30)
            except (OSError, ConnectionError, ssl.SSLError, ValueError) as exc:
                self.message = f"printer not reachable ({exc.__class__.__name__})"
                self.connected = False
            finally:
                self.connected = False
                try:
                    if self._sock:
                        self._sock.close()
                except OSError:
                    pass
                self._sock = None
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 30)

    def _raw_send(self, data: bytes):
        with self._send_lock:
            if not self._sock:
                raise ConnectionError("not connected")
            self._sock.sendall(data)

    def _publish(self, obj: dict):
        self._raw_send(mqtt_publish_packet(f"device/{self.cfg.serial}/request",
                                           json.dumps(obj).encode("utf-8")))

    def _next_seq(self) -> str:
        self._seq += 1
        return str(self._seq)

    def _pushall(self):
        self._publish({"pushing": {"sequence_id": self._next_seq(), "command": "pushall",
                                   "version": 1, "push_target": 1}})

    def _on_message(self, payload: bytes):
        try:
            msg = json.loads(payload.decode("utf-8", "replace"))
        except ValueError:
            return
        p = msg.get("print") if isinstance(msg, dict) else None
        if not isinstance(p, dict):
            return
        with self._lock:
            if p.get("command") in (None, "push_status"):
                self.report.update(p)          # status reports are deltas: merge
                self.report.pop("result", None)
                self.report.pop("reason", None)
            else:                              # reply to a command we sent
                self.report["command"] = p.get("command")
                self.report["result"] = p.get("result")
                self.report["reason"] = p.get("reason") or p.get("err_code") or ""
                self.report["reply_seq"] = str(p.get("sequence_id", ""))
            self.last_msg = time.time()

    # -- interface
    def status(self) -> dict:
        with self._lock:
            age = None if self.last_msg is None else time.time() - self.last_msg
            return normalize(dict(self.report), self.connected, age, self.message)

    def upload(self, local_path: str, remote_name: str, progress=None):
        ftp = ImplicitFTPS(context=_insecure_context(), timeout=30)
        ftp.connect(self.cfg.host, self.ftp_port)
        try:
            ftp.login(USER, self.cfg.access_code)
            ftp.prot_p()
            with open(local_path, "rb") as fh:
                ftp.store(remote_name, fh, progress)
        finally:
            try:
                ftp.quit()
            except (OSError, EOFError, ftplib.Error):
                ftp.close()

    def send_job(self, local_path, remote_name, plate, subtask_name, use_ams, ams_mapping, progress=None):
        if not self.connected:
            raise ConnectionError("printer is not connected")
        self.upload(local_path, remote_name, progress)
        seq = self._next_seq()
        with self._lock:
            self.report.pop("result", None)
            self.report.pop("reply_seq", None)
        self._publish(print_command(remote_name, plate, subtask_name, use_ams, ams_mapping, seq=seq,
                                    md5=file_md5(local_path)))
        t0 = time.time()
        while time.time() - t0 < 20:             # wait briefly for an explicit refusal
            with self._lock:
                res = self.report.get("result")
                cmd = self.report.get("command")
                reason = self.report.get("reason")
                state = str(self.report.get("gcode_state") or "").upper()
            if cmd == "project_file" and res:
                if str(res).lower() not in ("success", "ok"):
                    raise SendRefused(f"printer refused the print ({reason or res}). "
                                      "Third-party start needs LAN-only + Developer mode on current "
                                      "firmware; use Open in Bambu Studio instead.")
                return
            if state in ("PREPARE", "RUNNING"):
                return
            time.sleep(0.25)
        # No explicit reply: the queue keeps watching the state and times out if nothing starts.

    def close(self):
        self._stop.set()
        try:
            if self._sock:
                self._raw_send(b"\xe0\x00")
                self._sock.close()
        except OSError:
            pass


class SimPrinter(PrinterLink):
    """A simulated printer: same interface, runs a fake print in `print_s` seconds.

    States follow the real machine: IDLE -> PREPARE -> RUNNING -> FINISH. It never
    clears its own bed, so the queue's plate-cleared rule is exercised exactly as on the
    real printer. `refuse=True` imitates firmware that rejects third-party starts.
    """

    def __init__(self, print_s: float = 20.0, prepare_s: float = 2.0, refuse=False, online=True,
                 fail_at: float | None = None):
        self.print_s, self.prepare_s = print_s, prepare_s
        self.refuse, self.online, self.fail_at = refuse, online, fail_at
        self.state = "IDLE"
        self.job = ""
        self.t0 = None
        self.files: dict[str, int] = {}
        self.started: list[dict] = []
        self.lock = threading.Lock()

    def _tick(self):
        if self.state in ("PREPARE", "RUNNING") and self.t0 is not None:
            el = time.time() - self.t0
            if el >= self.prepare_s + self.print_s:
                self.state = "FINISH"
            elif self.fail_at is not None and el >= self.prepare_s + self.fail_at * self.print_s:
                self.state = "FAILED"
            elif el >= self.prepare_s:
                self.state = "RUNNING"

    def status(self) -> dict:
        with self.lock:
            if not self.online:
                return normalize({}, False, None, "simulated printer offline")
            self._tick()
            pct = 0
            rem = 0
            if self.t0 is not None and self.state in ("RUNNING", "FINISH", "FAILED"):
                el = max(0.0, time.time() - self.t0 - self.prepare_s)
                pct = 100 if self.state == "FINISH" else min(99, int(100 * el / self.print_s))
                rem = max(0, round((self.print_s - el) / 60))
            rep = dict(gcode_state=self.state, mc_percent=pct, mc_remaining_time=rem,
                       layer_num=int(pct / 4), total_layer_num=25, subtask_name=self.job,
                       nozzle_temper=220 if self.state == "RUNNING" else 30, nozzle_target_temper=220 if self.state == "RUNNING" else 0,
                       bed_temper=55 if self.state == "RUNNING" else 28, bed_target_temper=55 if self.state == "RUNNING" else 0,
                       ams={"ams": [{"id": "0", "tray": [{"id": str(i), "tray_type": "PLA", "tray_color": c + "FF"}
                                                          for i, c in enumerate(("FFFFFF", "D02A2A", "1F6FC2", "9A7FD1"))]}]})
            return normalize(rep, True, 0.1, "simulated printer")

    def send_job(self, local_path, remote_name, plate, subtask_name, use_ams, ams_mapping, progress=None):
        with self.lock:
            if not self.online:
                raise ConnectionError("simulated printer offline")
            self._tick()
            if self.state in ACTIVE:
                raise SendRefused("printer is busy")
            size = os.path.getsize(local_path)
            if progress:
                progress(size)
            self.files[remote_name] = size
            if self.refuse:
                raise SendRefused("simulated firmware refused the print (needs Developer mode)")
            self.started.append(dict(remote=remote_name, plate=plate, name=subtask_name,
                                     use_ams=use_ams, ams_mapping=list(ams_mapping or [])))
            self.state, self.job, self.t0 = "PREPARE", subtask_name, time.time()

    # test helpers
    def finish_now(self):
        with self.lock:
            if self.t0 is not None:
                self.t0 = time.time() - self.prepare_s - self.print_s - 1


def make_link(cfg: PrinterConfig, base: str | None = None) -> PrinterLink | None:
    if cfg.mode == "sim":
        return SimPrinter(print_s=float(os.environ.get("LAYERPROOF_SIM_SECONDS", "60")))
    if not cfg.complete:
        return None

    def pin(fp):
        try:
            cur = PrinterConfig.load(base)
            if cur.host == cfg.host and cur.serial == cfg.serial and not cur.cert_sha256:
                cur.cert_sha256 = fp
                cur.save(base)
        except OSError:
            pass
    return BambuLan(cfg, on_pin=pin)
