"""Checks for `layerproof bambu-setup` against a fake Bambu Studio settings folder."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from layerproof import slicer_setup as ss  # noqa: E402

ok = fail = 0


def check(name, cond):
    global ok, fail
    print(("OK   " if cond else "FAIL ") + name)
    ok, fail = ok + bool(cond), fail + (not cond)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def write(path, obj, tail=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(obj, indent=4) + tail)


with tempfile.TemporaryDirectory() as root:
    write(os.path.join(root, "BambuStudio.conf"),
          {"models": [{"model": "Bambu Lab P2S", "nozzle_diameter": "0.4", "vendor": "BBL"}],
           "presets": {"machine": "Bambu Lab P2S 0.4 nozzle"}}, "\n# MD5 checksum 0123\n")
    write(os.path.join(root, "system", "BBL.json"), {"version": "02.09.00.89"})
    proc = os.path.join(root, "system", "BBL", "process")
    write(os.path.join(proc, "0.20mm Standard @BBL P2S.json"),
          {"name": "0.20mm Standard @BBL P2S", "instantiation": "true", "setting_id": "GP155",
           "compatible_printers": ["Bambu Lab P2S 0.4 nozzle"], "print_extruder_id": ["1"]})
    write(os.path.join(proc, "0.20mm Standard @BBL X1C.json"),
          {"name": "0.20mm Standard @BBL X1C", "instantiation": "true",
           "compatible_printers": ["Bambu Lab X1 Carbon 0.4 nozzle"]})
    write(os.path.join(proc, "fdm_process_common.json"),
          {"name": "fdm_process_common", "instantiation": "false",
           "compatible_printers": ["Bambu Lab P2S 0.4 nozzle"]})
    user = os.path.join(root, "user", "123", "process")
    mine = os.path.join(user, "0.20mm Standard @BBL P2S - LayerProof.json")
    os.makedirs(user)
    os.makedirs(os.path.join(root, "user", "default"))

    dry = ss.setup_bambu(root, r"C:\LP\LayerProof.exe", dry_run=True, log=lambda *a: None)
    check("dry run lists one preset per user folder", len(dry) == 2)
    check("dry run writes nothing", not os.listdir(user))

    out = ss.setup_bambu(root, r"C:\LP\LayerProof.exe", log=lambda *a: None)
    check("writes only presets for my printer", len(out) == 2 and all("P2S" in p for p in out))
    d = json.loads(read(mine))
    check("inherits the system preset", d["inherits"] == "0.20mm Standard @BBL P2S" and d["from"] == "User")
    check("hook line", d["post_process"] == [r'"C:\LP\LayerProof.exe" post --open'])
    check("version in user-preset form", d.get("version") == "2.9.0.89")
    check("extruder fields copied", d.get("print_extruder_id") == ["1"])
    info = read(mine[:-5] + ".info")
    check(".info has user id and base id", "user_id = 123" in info and "base_id = GP155" in info)
    check("no .info in the signed-out folder",
          not any(f.endswith(".info") for f in os.listdir(os.path.join(root, "user", "default", "process"))))

    with open(mine, "w", encoding="utf-8") as fh:
        fh.write("edited by the user")
    again = ss.setup_bambu(root, r"C:\LP\LayerProof.exe", log=lambda *a: None)
    check("second run adds nothing", again == [])
    check("never overwrites an existing preset", read(mine) == "edited by the user")

    check("missing folder is handled", ss.setup_bambu(os.path.join(root, "nope"), log=lambda *a: None) == [])

print(f"{ok} passed, {fail} failed")
sys.exit(1 if fail else 0)
