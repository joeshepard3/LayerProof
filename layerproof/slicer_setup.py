"""Add the LayerProof hook to Bambu Studio without touching its own presets.

Bambu Studio runs post-processing scripts from the *process* preset, and a
project file brings back whatever preset it was saved with.  So a hook placed
in one user preset is easily lost.  This module writes one user preset per
system process preset that fits the printers you have set up, named
"<system name> - LayerProof", each inheriting the system preset and adding
only the post-processing line.  Existing files are never changed.
"""
import json
import os
import sys
import time

SUFFIX = " - LayerProof"


def default_exe():
    if getattr(sys, "frozen", False):
        return os.path.join(os.path.dirname(sys.executable), "LayerProof.exe")
    return os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
                        "Programs", "LayerProof", "LayerProof.exe")


def hook_line(exe):
    return f'"{exe}" post --open'


def bambu_dir():
    return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "BambuStudio")


def _load(path):
    with open(path, encoding="utf-8") as fh:
        obj, _ = json.JSONDecoder().raw_decode(fh.read())  # BambuStudio.conf has a trailing hash line
    return obj


def my_printers(root):
    """Printer names like 'Bambu Lab P2S 0.4 nozzle' for every model and nozzle set up in Bambu Studio."""
    try:
        conf = _load(os.path.join(root, "BambuStudio.conf"))
    except (OSError, ValueError):
        return set()
    out = set()
    for m in conf.get("models") or []:
        for d in str(m.get("nozzle_diameter", "")).split(";"):
            if m.get("model") and d:
                out.add(f"{m['model']} {d} nozzle")
    cur = (conf.get("presets") or {}).get("machine")
    if cur:
        out.add(cur)
    return out


def _vendor_version(sysdir, vendor):
    """'02.09.00.89' in BBL.json -> '2.9.0.89', the form Bambu Studio writes in user presets."""
    try:
        v = str(_load(os.path.join(sysdir, vendor + ".json")).get("version", ""))
        return ".".join(str(int(x)) for x in v.split("."))
    except (OSError, ValueError):
        return None


def system_presets(root, printers):
    """System process presets (name -> dict) that fit at least one of `printers`."""
    found = {}
    sysdir = os.path.join(root, "system")
    if not os.path.isdir(sysdir):
        return found
    for vendor in os.listdir(sysdir):
        pdir = os.path.join(sysdir, vendor, "process")
        if not os.path.isdir(pdir):
            continue
        for fn in os.listdir(pdir):
            if not fn.endswith(".json"):
                continue
            try:
                d = _load(os.path.join(pdir, fn))
            except (OSError, ValueError):
                continue
            if str(d.get("instantiation", "")).lower() != "true":
                continue
            if printers.intersection(d.get("compatible_printers") or []):
                d.setdefault("version", _vendor_version(sysdir, vendor))
                found[d["name"]] = d
    return found


def _user_dirs(root):
    udir = os.path.join(root, "user")
    if not os.path.isdir(udir):
        return []
    return [os.path.join(udir, u) for u in sorted(os.listdir(udir))
            if os.path.isdir(os.path.join(udir, u))]


def preset_for(sysd, exe):
    name = sysd["name"] + SUFFIX
    d = {"from": "User", "inherits": sysd["name"], "name": name,
         "post_process": [hook_line(exe)], "print_settings_id": name}
    for k in ("print_extruder_id", "print_extruder_variant", "version"):
        if sysd.get(k) is not None:
            d[k] = sysd[k]
    return dict(sorted(d.items()))


def setup_bambu(root=None, exe=None, dry_run=False, log=print):
    """Write missing '- LayerProof' presets. Returns the list of files written (or that would be)."""
    root = root or bambu_dir()
    exe = exe or default_exe()
    if not os.path.isdir(root):
        log("Bambu Studio settings folder not found: " + root)
        return []
    printers = my_printers(root)
    presets = system_presets(root, printers)
    if not presets:
        log("No Bambu Studio process presets found for: " + (", ".join(sorted(printers)) or "no printers"))
        return []
    written = []
    for ud in _user_dirs(root):
        uid = os.path.basename(ud)
        pdir = os.path.join(ud, "process")
        for sname, sysd in sorted(presets.items()):
            path = os.path.join(pdir, sname + SUFFIX + ".json")
            if os.path.exists(path):
                continue
            written.append(path)
            if dry_run:
                continue
            os.makedirs(pdir, exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(preset_for(sysd, exe), fh, indent=4)
                fh.write("\n")
            if uid != "default":
                info = (f"sync_info = \nuser_id = {uid}\nsetting_id = \n"
                        f"base_id = {sysd.get('setting_id', '')}\nupdated_time = {int(time.time())}\n")
                with open(path[:-5] + ".info", "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(info)
    verb = "Would add" if dry_run else "Added"
    log(f"{verb} {len(written)} LayerProof preset(s) for {', '.join(sorted(printers))}.")
    if written and not dry_run:
        log("Restart Bambu Studio, then pick a process preset ending in '- LayerProof'.")
    return written
