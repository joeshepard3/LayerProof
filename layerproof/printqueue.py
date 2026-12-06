"""Print queue: line up checked files and send them to the printer one at a time.

Safety rule: the queue never starts a print by itself. Every start needs the user to
press "Plate is clear - start next" in the app, and that press is only accepted when
the printer is reachable, its status is fresh, and it is not printing, preparing or
paused. Starting a print, or seeing any print begin (including one started from Bambu
Studio or the printer screen), marks the plate as not cleared again.

Jobs and their files live under %LOCALAPPDATA%\\LayerProof\\queue (the job files are
copies, so the slicer's temp files and the reports folder can change freely).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import uuid

from . import printer as pr

STALE_S = 30            # status older than this is not good enough to start a print
START_TIMEOUT_S = 180   # printer must show PREPARE/RUNNING this long after a send

WAITING, SENDING, STARTING, PRINTING, DONE, FAILED, HANDED_OFF = (
    "waiting", "sending", "starting", "printing", "done", "failed", "in_studio")
OPEN = (WAITING, HANDED_OFF)
BUSY = (SENDING, STARTING, PRINTING)


class QueueError(Exception):
    pass


def queue_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "LayerProof", "queue")


def inbox_dir() -> str:
    """Files saved here (e.g. Bambu Studio: Export plate sliced file) join the queue by themselves."""
    return os.path.join(os.path.expanduser("~"), "LayerProof Queue")


def find_bambu_studio() -> str | None:
    for env in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        root = os.environ.get(env)
        if root:
            p = os.path.join(root, "Bambu Studio", "bambu-studio.exe")
            if os.path.isfile(p):
                return p
    return None


class PrintQueue:
    def __init__(self, store: str | None = None, link: pr.PrinterLink | None = None, clock=time.time,
                 inbox: str | None = None):
        self.store = store or queue_dir()
        self.inbox = inbox
        self._seen: dict[str, tuple] = {}
        self._last_scan = 0.0
        os.makedirs(os.path.join(self.store, "files"), exist_ok=True)
        self.link = link
        self.clock = clock
        self.lock = threading.RLock()
        self.jobs: list[dict] = []
        self.plate = "unknown"         # unknown | not_cleared | cleared
        self.plate_note = ""
        self.last_state = None
        self.events: list[str] = []
        self._load()

    # ------------------------------------------------------------------ persistence
    @property
    def _path(self):
        return os.path.join(self.store, "queue.json")

    def _load(self):
        try:
            with open(self._path, encoding="utf-8") as fh:
                d = json.load(fh)
            self.jobs = [j for j in d.get("jobs", []) if isinstance(j, dict) and j.get("id")]
        except (OSError, ValueError):
            self.jobs = []
        # After a restart nothing is "cleared": the plate must be confirmed again.
        for j in self.jobs:
            if j["status"] == SENDING:
                j["status"], j["note"] = WAITING, "send was interrupted; check the printer, then try again"

    def _save(self):
        tmp = self._path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"jobs": self.jobs}, fh, indent=1)
        os.replace(tmp, self._path)

    def _log(self, text):
        self.events.append(time.strftime("%H:%M:%S ") + text)
        del self.events[:-30]

    # ------------------------------------------------------------------ editing
    def add(self, path: str, name: str | None = None, meta: dict | None = None, defer: bool = False) -> dict:
        """Copy a file into the queue. defer=True is for other processes (the after-slice window):
        the job is written to pending/ and the app takes it in on its next tick, so two
        processes never write queue.json."""
        if not os.path.isfile(path):
            raise QueueError("file not found")
        name = name or os.path.basename(path)
        low = name.lower()
        if not (low.endswith(".3mf") or low.endswith(".gcode")):
            raise QueueError("only .gcode.3mf or .gcode files can be queued")
        jid = uuid.uuid4().hex[:8]
        dst = os.path.join(self.store, "files", f"{jid}_{os.path.basename(name)}")
        shutil.copyfile(path, dst)
        info = pr.threemf_info(dst)
        job = dict(id=jid, name=name, path=dst, added=time.strftime("%Y-%m-%d %H:%M"),
                   status=WAITING, note="", plate=(info["plates"] or [1])[0], plates=info["plates"],
                   is_3mf=info["is_3mf"], filaments=info["filaments"],
                   ams_mapping=pr.default_ams_mapping(info["filaments"]), use_ams=bool(info["filaments"]),
                   meta=meta or {})
        if not info["is_3mf"]:
            job["note"] = ("plain G-code: the printer starts .3mf projects, so send this one with "
                           "Open in Bambu Studio, or export the plate as a .gcode.3mf and queue that")
        if defer:
            pend = os.path.join(self.store, "pending")
            os.makedirs(pend, exist_ok=True)
            tmp = os.path.join(pend, jid + ".tmp")
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(job, fh)
            os.replace(tmp, os.path.join(pend, jid + ".json"))
            return job
        with self.lock:
            self.jobs.append(job)
            self._save()
        self._log(f"added {name}")
        return job

    def ingest_pending(self) -> int:
        pend = os.path.join(self.store, "pending")
        try:
            names = sorted((n for n in os.listdir(pend) if n.endswith(".json")),
                           key=lambda n: os.path.getmtime(os.path.join(pend, n)))
        except OSError:
            return 0
        n_added = 0
        with self.lock:
            for n in names:
                full = os.path.join(pend, n)
                try:
                    with open(full, encoding="utf-8") as fh:
                        job = json.load(fh)
                    if job.get("id") and not any(j["id"] == job["id"] for j in self.jobs):
                        self.jobs.append(job)
                        n_added += 1
                        self._log(f"added {job.get('name')} from the after-slice window")
                    os.remove(full)
                except (OSError, ValueError):
                    continue
            if n_added:
                self._save()
        return n_added

    def scan_inbox(self, min_age_s: float = 3.0) -> list[dict]:
        """Add finished files from the inbox folder, then delete them there. A file joins only
        once its size and time are unchanged between two scans (the export has finished)."""
        added = []
        if not self.inbox or not os.path.isdir(self.inbox):
            return added
        for n in sorted(os.listdir(self.inbox)):
            full = os.path.join(self.inbox, n)
            low = n.lower()
            if not os.path.isfile(full) or not (low.endswith(".gcode.3mf") or low.endswith(".gcode")):
                continue
            try:
                sig = (os.path.getsize(full), os.path.getmtime(full))
            except OSError:
                continue
            if self._seen.get(full) != sig or time.time() - sig[1] < min_age_s:
                self._seen[full] = sig
                continue
            try:
                added.append(self.add(full, n, meta={"source": "LayerProof Queue folder"}))
                os.remove(full)
            except (OSError, QueueError) as exc:
                self._log(f"could not add {n} from the folder: {exc}")
            self._seen.pop(full, None)
        return added

    def _find(self, jid) -> dict:
        for j in self.jobs:
            if j["id"] == jid:
                return j
        raise QueueError("no such job")

    def remove(self, jid: str):
        with self.lock:
            j = self._find(jid)
            if j["status"] in BUSY:
                raise QueueError("this job is on the printer; it can be removed once it finishes")
            self.jobs.remove(j)
            self._save()
        try:
            os.remove(j["path"])
        except OSError:
            pass
        self._log(f"removed {j['name']}")

    def move(self, jid: str, delta: int):
        with self.lock:
            j = self._find(jid)
            i = self.jobs.index(j)
            k = max(0, min(len(self.jobs) - 1, i + int(delta)))
            self.jobs.insert(k, self.jobs.pop(i))
            self._save()

    def set_options(self, jid: str, plate=None, use_ams=None, ams_mapping=None):
        with self.lock:
            j = self._find(jid)
            if j["status"] not in OPEN and j["status"] not in (DONE, FAILED):
                raise QueueError("job is on the printer")
            if plate is not None:
                plate = int(plate)
                if j["plates"] and plate not in j["plates"]:
                    raise QueueError("that plate is not in the file")
                j["plate"] = plate
            if use_ams is not None:
                j["use_ams"] = bool(use_ams)
            if ams_mapping is not None:
                j["ams_mapping"] = [int(x) for x in ams_mapping]
            self._save()

    def requeue(self, jid: str):
        with self.lock:
            j = self._find(jid)
            if j["status"] in BUSY:
                raise QueueError("job is on the printer")
            j["status"], j["note"] = WAITING, ""
            self._save()

    def clear_finished(self):
        with self.lock:
            for j in [j for j in self.jobs if j["status"] == DONE]:
                self.jobs.remove(j)
                try:
                    os.remove(j["path"])
                except OSError:
                    pass
            self._save()

    # ------------------------------------------------------------------ printer
    def status(self) -> dict:
        if self.link is None:
            return pr.normalize({}, False, None, "no printer set up")
        try:
            return self.link.status()
        except Exception as exc:          # a broken link must not break the page
            return pr.normalize({}, False, None, f"status error: {exc}")

    def next_job(self) -> dict | None:
        for j in self.jobs:
            if j["status"] == WAITING and j["is_3mf"]:
                return j
        return None

    def tick(self) -> dict:
        """Follow the printer: update the job on it, re-arm the plate rule. Call every few seconds."""
        self.ingest_pending()
        if self.inbox and time.time() - self._last_scan > 2:
            self._last_scan = time.time()
            self.scan_inbox()
        st = self.status()
        with self.lock:
            state = st["state"] if st["online"] else None
            if state in pr.ACTIVE:
                if self.plate != "not_cleared":
                    self.plate, self.plate_note = "not_cleared", "a print is on the plate"
            prev, self.last_state = self.last_state, state
            changed = False
            for j in self.jobs:
                if j["status"] == STARTING:
                    if state in ("PREPARE", "RUNNING", "PAUSE"):
                        j["status"], j["note"], j["started"] = PRINTING, "", time.strftime("%Y-%m-%d %H:%M")
                        changed = True
                        self._log(f"printing {j['name']}")
                    elif self.clock() - j.get("sent_at", 0) > START_TIMEOUT_S:
                        j["status"] = FAILED
                        j["note"] = ("the printer did not start within 3 minutes. Current firmware may "
                                     "need LAN-only + Developer mode for third-party starts; try "
                                     "Open in Bambu Studio")
                        changed = True
                elif j["status"] == PRINTING and state is not None:
                    if state == "FINISH":
                        j["status"], j["note"] = DONE, "finished " + time.strftime("%H:%M")
                        changed = True
                        self._log(f"finished {j['name']}")
                    elif state == "FAILED" or (state == "IDLE" and prev in pr.ACTIVE):
                        j["status"], j["note"] = FAILED, "print stopped or failed on the printer"
                        changed = True
                elif j["status"] == HANDED_OFF and state in pr.ACTIVE and st.get("job"):
                    if _same_job(st["job"], j["name"]):
                        j["status"], j["note"] = PRINTING, "started from Bambu Studio"
                        changed = True
            if changed:
                self._save()
        return st

    def can_start(self, st: dict | None = None) -> tuple[bool, str]:
        st = st or self.status()
        if not st["online"]:
            return False, "printer not reachable: " + (st.get("message") or "offline")
        if st.get("age_s") is None or st["age_s"] > STALE_S:
            return False, "waiting for fresh printer status"
        if st["state"] in pr.ACTIVE:
            return False, "printer is busy (" + st["state"].lower() + ")"
        if st["state"] not in pr.IDLE | pr.ENDED:
            return False, f"printer state {st['state']} is not ready"
        if st.get("print_error") or st.get("hms"):
            return False, "printer reports an error or alert; clear it on the printer first"
        if any(j["status"] in BUSY for j in self.jobs):
            return False, "a job is already being sent or printed"
        if self.next_job() is None:
            return False, "nothing waiting in the queue"
        return True, ""

    def start_next(self, job_id: str, plate_cleared: bool, background=True) -> dict:
        """Start the first waiting job. The user must confirm the plate is clear in the same request,
        and job_id must be the job the user saw at the top of the queue."""
        if plate_cleared is not True:
            raise QueueError("confirm the plate is clear first")
        if self.link is None:
            raise QueueError("set up the printer first")
        with self.lock:
            st = self.status()
            ok, why = self.can_start(st)
            if not ok:
                raise QueueError(why)
            job = self.next_job()
            if job is None or job["id"] != job_id:
                raise QueueError("the queue changed; check the next job and try again")
            self.plate, self.plate_note = "not_cleared", "print sent; clear the plate when it finishes"
            job["status"], job["note"], job["sent_at"] = SENDING, "uploading", self.clock()
            job["progress"] = 0
            self._save()
        self._log(f"plate confirmed clear; sending {job['name']}")
        if background:
            threading.Thread(target=self._send, args=(job,), daemon=True).start()
        else:
            self._send(job)
        return job

    def _send(self, job):
        size = max(1, os.path.getsize(job["path"]))

        def prog(n):
            job["progress"] = round(100 * n / size)
        try:
            self.link.send_job(job["path"], pr.remote_name_for(job["id"], job["name"]), job["plate"],
                               os.path.splitext(os.path.splitext(job["name"])[0])[0],
                               job["use_ams"], job["ams_mapping"], prog)
            with self.lock:
                job["status"], job["note"], job["sent_at"] = STARTING, "sent; waiting for the printer to start", self.clock()
                self._save()
        except Exception as exc:
            with self.lock:
                job["status"], job["note"] = FAILED, f"send failed: {exc}"
                # Nothing started, so the plate is as clear as the user said it was.
                self.plate, self.plate_note = "unknown", "confirm again before the next start"
                self._save()
            self._log(f"send failed for {job['name']}: {exc}")

    def open_in_studio(self, jid: str) -> str:
        """Fallback: hand the file to Bambu Studio. The user presses Print there."""
        with self.lock:
            j = self._find(jid)
        exe = find_bambu_studio()
        if exe:
            subprocess.Popen([exe, j["path"]], close_fds=True)
        else:
            os.startfile(j["path"])  # type: ignore[attr-defined]
        with self.lock:
            if j["status"] == WAITING:
                j["status"], j["note"] = HANDED_OFF, "opened in Bambu Studio; press Print there"
                self._save()
        return exe or "default app"

    def mark(self, jid: str, status: str):
        if status not in (DONE, WAITING, FAILED):
            raise QueueError("bad status")
        with self.lock:
            j = self._find(jid)
            if j["status"] in (SENDING, STARTING):
                raise QueueError("job is being sent")
            j["status"], j["note"] = status, "marked by you"
            self._save()

    def snapshot(self) -> dict:
        st = self.tick()
        ok, why = self.can_start(st)
        with self.lock:
            nxt = self.next_job()
            jobs = [{k: v for k, v in j.items() if k != "path"} for j in self.jobs]
            return dict(printer=st, jobs=jobs, can_start=ok, why=why, plate=self.plate,
                        plate_note=self.plate_note, next=nxt["id"] if nxt else None,
                        events=list(self.events[-8:]))


def _same_job(printer_job: str, name: str) -> bool:
    a = printer_job.lower()
    b = name.lower()
    for ext in (".gcode.3mf", ".3mf", ".gcode"):
        a = a[: -len(ext)] if a.endswith(ext) else a
        b = b[: -len(ext)] if b.endswith(ext) else b
    return bool(a) and (a in b or b in a)
