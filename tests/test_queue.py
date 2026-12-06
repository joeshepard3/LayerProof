"""Print queue tests. No real printer is contacted.

  python tests/test_queue.py

Part 1 runs the queue against SimPrinter (in-process simulated printer).
Part 2 runs the real network client (BambuLan) against a fake printer on 127.0.0.1:
an MQTT broker and an implicit-FTPS server that speak the Bambu LAN protocol, over TLS
with a throwaway self-signed certificate (made with openssl; the TLS tests are skipped
if openssl is not on the PATH).
"""
import json
import os
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from layerproof import printer as pr          # noqa: E402
from layerproof import printqueue as pq       # noqa: E402

CODE = "12345678"     # test access code for the fake printer only
SERIAL = "01P00TEST0001"


def make_3mf(path, plates=(1,), filaments=((1, "PLA", "#FFFFFF"), (2, "PLA", "#D02A2A"))):
    with zipfile.ZipFile(path, "w") as z:
        for p in plates:
            z.writestr(f"Metadata/plate_{p}.gcode", "; test\nG1 X1 Y1\n")
        fil = "".join(f'<filament id="{i}" type="{t}" color="{c}" used_m="1.0"/>' for i, t, c in filaments)
        z.writestr("Metadata/slice_info.config", f'<config><plate><metadata key="index" value="1"/>{fil}</plate></config>')


def wait_for(cond, timeout=5.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.05)
    return False


# =========================================================================== part 1: queue rules

class QueueRules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="lpq-")
        self.sim = pr.SimPrinter(print_s=0.6, prepare_s=0.1)
        self.q = pq.PrintQueue(store=os.path.join(self.tmp, "store"), link=self.sim)
        self.a = os.path.join(self.tmp, "a.gcode.3mf")
        self.b = os.path.join(self.tmp, "b.gcode.3mf")
        make_3mf(self.a)
        make_3mf(self.b, plates=(1, 2))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_add_reorder_remove(self):
        ja = self.q.add(self.a)
        jb = self.q.add(self.b)
        self.assertEqual([j["id"] for j in self.q.jobs], [ja["id"], jb["id"]])
        self.assertEqual(jb["plates"], [1, 2])
        self.assertEqual(ja["ams_mapping"], [0, 1])
        self.assertTrue(os.path.isfile(ja["path"]) and ja["path"] != self.a)   # a copy
        self.q.move(jb["id"], -1)
        self.assertEqual(self.q.jobs[0]["id"], jb["id"])
        self.q.remove(jb["id"])
        self.assertEqual(len(self.q.jobs), 1)
        self.assertFalse(os.path.exists(jb["path"]))
        q2 = pq.PrintQueue(store=self.q.store, link=self.sim)                   # persisted
        self.assertEqual([j["id"] for j in q2.jobs], [ja["id"]])

    def test_rejects_other_files(self):
        bad = os.path.join(self.tmp, "x.stl")
        open(bad, "w").close()
        with self.assertRaises(pq.QueueError):
            self.q.add(bad)

    def test_start_needs_plate_cleared_in_the_same_request(self):
        j = self.q.add(self.a)
        for flag in (False, None, "yes", 1):
            with self.assertRaises(pq.QueueError):
                self.q.start_next(j["id"], flag, background=False)
        self.assertEqual(self.sim.started, [])

    def test_job_id_must_match_the_head_of_the_queue(self):
        self.q.add(self.a)
        jb = self.q.add(self.b)
        with self.assertRaises(pq.QueueError):
            self.q.start_next(jb["id"], True, background=False)
        self.assertEqual(self.sim.started, [])

    def test_full_cycle_and_no_auto_advance(self):
        ja = self.q.add(self.a)
        jb = self.q.add(self.b)
        self.q.start_next(ja["id"], True, background=False)
        self.assertEqual(self.sim.started[0]["remote"], pr.remote_name_for(ja["id"], ja["name"]))
        self.assertTrue(self.sim.started[0]["remote"].endswith(".gcode.3mf"))
        self.assertEqual(self.q.plate, "not_cleared")
        # while it prints, nothing else may start
        self.q.tick()
        self.assertTrue(wait_for(lambda: self.q.tick() and self.q.jobs[0]["status"] == pq.PRINTING))
        ok, why = self.q.can_start()
        self.assertFalse(ok)
        with self.assertRaises(pq.QueueError):
            self.q.start_next(jb["id"], True, background=False)
        # it finishes; the queue does NOT start the next job by itself
        self.assertTrue(wait_for(lambda: self.q.tick() and self.q.jobs[0]["status"] == pq.DONE))
        for _ in range(10):
            self.q.tick()
            time.sleep(0.05)
        self.assertEqual(len(self.sim.started), 1)
        self.assertEqual(self.q.jobs[1]["status"], pq.WAITING)
        # the user confirms the plate is clear: now the next job goes
        self.q.start_next(jb["id"], True, background=False)
        self.assertEqual(len(self.sim.started), 2)
        self.assertEqual(self.sim.started[1]["plate"], 1)

    def test_busy_printer_refuses_start(self):
        j = self.q.add(self.a)
        self.sim.state, self.sim.t0 = "RUNNING", time.time()   # a print started elsewhere
        self.sim.print_s = 60
        st = self.q.tick()
        self.assertEqual(st["state"], "RUNNING")
        self.assertEqual(self.q.plate, "not_cleared")
        with self.assertRaises(pq.QueueError):
            self.q.start_next(j["id"], True, background=False)

    def test_offline_printer_refuses_start(self):
        j = self.q.add(self.a)
        self.sim.online = False
        ok, why = self.q.can_start()
        self.assertFalse(ok)
        self.assertIn("not reachable", why)
        with self.assertRaises(pq.QueueError):
            self.q.start_next(j["id"], True, background=False)

    def test_no_printer_configured(self):
        q = pq.PrintQueue(store=os.path.join(self.tmp, "s2"), link=None)
        j = q.add(self.a)
        with self.assertRaises(pq.QueueError):
            q.start_next(j["id"], True, background=False)

    def test_refused_by_firmware_marks_failed_and_nothing_prints(self):
        self.sim.refuse = True
        j = self.q.add(self.a)
        self.q.start_next(j["id"], True, background=False)
        self.assertEqual(self.q.jobs[0]["status"], pq.FAILED)
        self.assertIn("Developer mode", self.q.jobs[0]["note"])
        self.assertEqual(self.sim.state, "IDLE")
        self.q.requeue(j["id"])
        self.assertEqual(self.q.jobs[0]["status"], pq.WAITING)

    def test_failed_print_is_reported(self):
        self.sim.fail_at = 0.3
        j = self.q.add(self.a)
        self.q.start_next(j["id"], True, background=False)
        self.assertTrue(wait_for(lambda: self.q.tick() and self.q.jobs[0]["status"] == pq.FAILED))

    def test_plain_gcode_is_not_sent(self):
        g = os.path.join(self.tmp, "p.gcode")
        with open(g, "w") as fh:
            fh.write("G1 X1\n")
        j = self.q.add(g)
        self.assertFalse(j["is_3mf"])
        self.assertIsNone(self.q.next_job())
        ok, why = self.q.can_start()
        self.assertFalse(ok)

    def test_cannot_remove_job_on_printer(self):
        j = self.q.add(self.a)
        self.q.start_next(j["id"], True, background=False)
        self.q.tick()
        with self.assertRaises(pq.QueueError):
            self.q.remove(j["id"])

    def test_inbox_folder(self):
        inbox = os.path.join(self.tmp, "inbox")
        os.makedirs(inbox)
        q = pq.PrintQueue(store=os.path.join(self.tmp, "s3"), link=self.sim, inbox=inbox)
        dst = os.path.join(inbox, "exported.gcode.3mf")
        make_3mf(dst)
        old = time.time() - 10
        os.utime(dst, (old, old))
        self.assertEqual(q.scan_inbox(), [])          # first sight: wait for a stable size
        added = q.scan_inbox()
        self.assertEqual(len(added), 1)
        self.assertFalse(os.path.exists(dst))
        self.assertEqual(q.jobs[0]["name"], "exported.gcode.3mf")

    def test_status_errors_block_start(self):
        j = self.q.add(self.a)
        orig = self.sim.status

        def with_hms():
            s = orig()
            s["hms"] = 1
            return s
        self.sim.status = with_hms
        with self.assertRaises(pq.QueueError):
            self.q.start_next(j["id"], True, background=False)


class PopupQueueChoice(unittest.TestCase):
    def test_add_to_queue_from_after_slice_window(self):
        from layerproof import popup
        tmp = tempfile.mkdtemp(prefix="lpp-")
        try:
            src = os.path.join(tmp, ".123.0.gcode")
            with open(src, "w") as fh:
                fh.write("G1 X1\n")
            st = popup._State(src)
            st.card = dict(score=80, grade="B", time_s=600, optimized=None)
            orig = pq.PrintQueue.__init__

            def init(self, store=None, link=None, clock=time.time, inbox=None):
                orig(self, os.path.join(tmp, "store"), link, clock, inbox)
            pq.PrintQueue.__init__ = init
            try:
                popup._decide(st, "keep", queue=True)
            finally:
                pq.PrintQueue.__init__ = orig
            self.assertIn("Added to the print queue", st.closed_text)
            q = pq.PrintQueue(store=os.path.join(tmp, "store"))
            with open(q._path if os.path.exists(q._path) else os.devnull) as fh:
                self.assertNotIn("meta", fh.read())                # popup never writes queue.json
            self.assertEqual(len(q.jobs), 0)
            q.tick()                                               # the running app takes it in
            self.assertEqual(len(q.jobs), 1)
            self.assertEqual(q.jobs[0]["meta"]["score"], 80)
            with open(src) as fh:
                self.assertEqual(fh.read(), "G1 X1\n")             # slicer file untouched
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class Settings(unittest.TestCase):
    def test_access_code_is_not_stored_in_clear(self):
        tmp = tempfile.mkdtemp(prefix="lpc-")
        try:
            c = pr.PrinterConfig(name="P2S", host="192.168.1.50", serial=SERIAL, access_code="ab12CD34")
            c.save(tmp)
            raw = open(pr.PrinterConfig.path(tmp), encoding="utf-8").read()
            self.assertNotIn("ab12CD34", raw)
            if sys.platform == "win32":
                self.assertIn("dpapi:", raw)
            d = pr.PrinterConfig.load(tmp)
            self.assertEqual(d.access_code, "ab12CD34")
            self.assertNotIn("access_code", d.public())
            self.assertTrue(d.public()["has_code"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_default_location_is_appdata(self):
        self.assertTrue(pr.PrinterConfig.path().startswith(
            os.environ.get("APPDATA") or os.path.expanduser("~")))
        pkg = os.path.dirname(os.path.abspath(pr.__file__))
        self.assertFalse(pr.PrinterConfig.path().startswith(os.path.dirname(pkg)))


# =========================================================================== part 2: fake printer on the wire

def _openssl_cert(tmp):
    if not shutil.which("openssl"):
        return None
    key, crt = os.path.join(tmp, "k.pem"), os.path.join(tmp, "c.pem")
    r = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", crt,
                        "-days", "1", "-subj", f"/CN={SERIAL}"], capture_output=True)
    return (crt, key) if r.returncode == 0 else None


def _server_ctx(cert):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(*cert)
    return ctx


class FakePrinter:
    """MQTT broker + implicit FTPS server behaving like a Bambu printer in LAN mode."""

    def __init__(self, cert=None, refuse=False):
        self.ctx = _server_ctx(cert) if cert else None
        self.refuse = refuse
        self.state = {"gcode_state": "IDLE", "mc_percent": 0, "subtask_name": "", "nozzle_temper": 28.0,
                      "bed_temper": 25.0, "layer_num": 0, "total_layer_num": 0, "hms": [], "print_error": 0}
        self.files = {}
        self.commands = []
        self.logins = []
        self.clients = []
        self.mq = socket.socket()
        self.mq.bind(("127.0.0.1", 0))
        self.mq.listen(5)
        self.ft = socket.socket()
        self.ft.bind(("127.0.0.1", 0))
        self.ft.listen(5)
        self.mqtt_port = self.mq.getsockname()[1]
        self.ftp_port = self.ft.getsockname()[1]
        self.stop = False
        threading.Thread(target=self._accept, args=(self.mq, self._mqtt), daemon=True).start()
        threading.Thread(target=self._accept, args=(self.ft, self._ftp), daemon=True).start()

    def close(self):
        self.stop = True
        for s in [self.mq, self.ft] + self.clients:
            try:
                s.close()
            except OSError:
                pass

    def _accept(self, srv, fn):
        while not self.stop:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=fn, args=(c,), daemon=True).start()

    def _wrap(self, c):
        return self.ctx.wrap_socket(c, server_side=True) if self.ctx else c

    # ---- MQTT
    def _pub(self, c, obj):
        c.sendall(pr.mqtt_publish_packet(f"device/{SERIAL}/report", json.dumps(obj).encode()))

    def _mqtt(self, c):
        try:
            c = self._wrap(c)
            self.clients.append(c)
            while True:
                t, flags, body = pr.mqtt_read_packet(c)
                if t == 1:
                    i = 2 + 4 + 1
                    fl = body[i]
                    i += 3
                    vals = []
                    while i < len(body):
                        n = struct.unpack(">H", body[i:i + 2])[0]
                        vals.append(body[i + 2:i + 2 + n].decode())
                        i += 2 + n
                    user, pw = vals[1], vals[2]
                    self.logins.append((user, fl))
                    ok = user == "bblp" and pw == CODE
                    c.sendall(b"\x20\x02\x00" + (b"\x00" if ok else b"\x05"))
                    if not ok:
                        return
                elif t == 8:
                    pid = body[:2]
                    c.sendall(b"\x90\x03" + pid + b"\x00")
                elif t == 12:
                    c.sendall(b"\xd0\x00")
                elif t == 3:
                    topic, payload, _ = pr.mqtt_parse_publish(flags, body)
                    assert topic == f"device/{SERIAL}/request", topic
                    msg = json.loads(payload)
                    self.commands.append(msg)
                    if msg.get("pushing", {}).get("command") == "pushall":
                        self._pub(c, {"print": dict(self.state, command="push_status")})
                        # then a delta, as P1-class printers send
                        self._pub(c, {"print": {"command": "push_status", "nozzle_temper": 30.5}})
                    p = msg.get("print", {})
                    if p.get("command") == "project_file":
                        ok = (not self.refuse) and p["url"] == "ftp:///" + p["file"] and p["file"] in self.files
                        self._pub(c, {"print": {"command": "project_file", "sequence_id": p["sequence_id"],
                                                "result": "success" if ok else "fail",
                                                "reason": "" if ok else "auth required"}})
                        if ok:
                            self.state.update(gcode_state="PREPARE", subtask_name=p["subtask_name"])
                            self._pub(c, {"print": {"command": "push_status", "gcode_state": "PREPARE",
                                                    "subtask_name": p["subtask_name"]}})
                elif t == 14:
                    return
        except (OSError, ConnectionError, ssl.SSLError, ValueError):
            return

    # ---- implicit FTPS
    def _ftp(self, c):
        try:
            c = self._wrap(c)
            f = c.makefile("rb")

            def say(s):
                c.sendall((s + "\r\n").encode())
            say("220 fake bambu ftp")
            user = None
            data_srv = None
            name = None
            while True:
                line = f.readline().decode().strip()
                if not line:
                    return
                cmd, _, arg = line.partition(" ")
                cmd = cmd.upper()
                if cmd == "USER":
                    user = arg
                    say("331 password")
                elif cmd == "PASS":
                    say("230 ok" if (user == "bblp" and arg == CODE) else "530 no")
                elif cmd in ("PBSZ", "PROT", "TYPE"):
                    say("200 ok")
                elif cmd == "PASV":
                    data_srv = socket.socket()
                    data_srv.bind(("127.0.0.1", 0))
                    data_srv.listen(1)
                    p = data_srv.getsockname()[1]
                    say(f"227 Entering Passive Mode (127,0,0,1,{p // 256},{p % 256})")
                elif cmd == "STOR":
                    name = arg
                    say("150 send")
                    d, _ = data_srv.accept()
                    d = self._wrap(d)
                    buf = bytearray()
                    while True:
                        try:
                            chunk = d.recv(65536)
                        except (ssl.SSLError, OSError):
                            break
                        if not chunk:
                            break
                        buf += chunk
                    d.close()
                    data_srv.close()
                    self.files[name] = bytes(buf)
                    say("226 stored")
                elif cmd == "QUIT":
                    say("221 bye")
                    return
                else:
                    say("502 no")
        except (OSError, ssl.SSLError):
            return


class WireProtocol(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="lpw-")
        cls.cert = _openssl_cert(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _link(self, fake, code=CODE, tls=True, pin=""):
        cfg = pr.PrinterConfig(host="127.0.0.1", serial=SERIAL, access_code=code, cert_sha256=pin)
        pins = []
        link = pr.BambuLan(cfg, on_pin=pins.append, use_tls=tls, port=fake.mqtt_port, ftp_port=fake.ftp_port)
        return link, pins

    def test_packet_encoding(self):
        self.assertEqual(pr._varint(0), b"\x00")
        self.assertEqual(pr._varint(127), b"\x7f")
        self.assertEqual(pr._varint(128), b"\x80\x01")
        self.assertEqual(pr._varint(16383), b"\xff\x7f")
        pkt = pr.mqtt_connect_packet("c", "bblp", "x")
        self.assertEqual(pkt[0], 0x10)

    def test_status_plaintext_and_delta_merge(self):
        fake = FakePrinter(cert=None)
        link, _ = self._link(fake, tls=False)
        try:
            self.assertTrue(wait_for(lambda: link.status()["state"] == "IDLE" and link.status()["nozzle"] == 30.5))
            st = link.status()
            self.assertEqual(st["bed"], 25.0)            # kept from the full report after the delta
            self.assertTrue(st["online"])
            self.assertEqual(fake.logins[0][0], "bblp")
            push = [m for m in fake.commands if "pushing" in m][0]["pushing"]
            self.assertEqual((push["command"], push["version"], push["push_target"]), ("pushall", 1, 1))
        finally:
            link.close()
            fake.close()

    def test_wrong_access_code(self):
        fake = FakePrinter(cert=None)
        link, _ = self._link(fake, code="wrongone", tls=False)
        try:
            self.assertTrue(wait_for(lambda: "access code" in link.status()["message"]))
            self.assertFalse(link.status()["online"])
        finally:
            link.close()
            fake.close()

    def test_tls_status_upload_and_start(self):
        if not self.cert:
            self.skipTest("openssl not available")
        fake = FakePrinter(cert=self.cert)
        link, pins = self._link(fake)
        tmp = tempfile.mkdtemp(prefix="lpj-")
        try:
            self.assertTrue(wait_for(lambda: link.status()["state"] == "IDLE"))
            self.assertEqual(len(pins), 1)                         # certificate remembered
            q = pq.PrintQueue(store=tmp, link=link)
            src = os.path.join(tmp, "plate.gcode.3mf")
            make_3mf(src)
            j = q.add(src)
            q.start_next(j["id"], True, background=False)
            remote = pr.remote_name_for(j["id"], j["name"])
            with open(j["path"], "rb") as fh:
                self.assertEqual(fake.files.get(remote), fh.read())   # upload is byte-exact
            cmd = [m["print"] for m in fake.commands if m.get("print", {}).get("command") == "project_file"][0]
            self.assertEqual(cmd["url"], "ftp:///" + remote)
            self.assertEqual(cmd["param"], "Metadata/plate_1.gcode")
            self.assertEqual(cmd["md5"], pr.file_md5(j["path"]))
            self.assertEqual(cmd["ams_mapping"], [0, 1])
            self.assertTrue(wait_for(lambda: q.tick() and q.jobs[0]["status"] == pq.PRINTING))
        finally:
            link.close()
            fake.close()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_tls_refused_start(self):
        if not self.cert:
            self.skipTest("openssl not available")
        fake = FakePrinter(cert=self.cert, refuse=True)
        link, _ = self._link(fake)
        tmp = tempfile.mkdtemp(prefix="lpj-")
        try:
            self.assertTrue(wait_for(lambda: link.status()["state"] == "IDLE"))
            q = pq.PrintQueue(store=tmp, link=link)
            src = os.path.join(tmp, "plate.gcode.3mf")
            make_3mf(src)
            j = q.add(src)
            q.start_next(j["id"], True, background=False)
            self.assertEqual(q.jobs[0]["status"], pq.FAILED)
            self.assertIn("refused", q.jobs[0]["note"])
            self.assertEqual(fake.state["gcode_state"], "IDLE")
        finally:
            link.close()
            fake.close()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_certificate_change_is_refused_before_login(self):
        if not self.cert:
            self.skipTest("openssl not available")
        fake = FakePrinter(cert=self.cert)
        link, _ = self._link(fake, pin="00" * 32)
        try:
            self.assertTrue(wait_for(lambda: "certificate changed" in link.status()["message"]))
            self.assertEqual(fake.logins, [])                       # access code never sent
        finally:
            link.close()
            fake.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
