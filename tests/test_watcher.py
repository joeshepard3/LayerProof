"""Checks for the slice watcher against a fake Bambu Studio temp folder (no windows opened)."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from layerproof import watcher as w  # noqa: E402

ok = fail = 0


def check(name, cond):
    global ok, fail
    print(("OK   " if cond else "FAIL ") + name)
    ok, fail = ok + bool(cond), fail + (not cond)


def gcode(path, post, preset="0.16mm High Quality @BBL P2S", body="G1 X1\n"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f"; HEADER_BLOCK_START\n; CONFIG_BLOCK_START\n; post_process = {post}\n"
                 f"; print_settings_id = {preset}\n; CONFIG_BLOCK_END\n{body}")


with tempfile.TemporaryDirectory() as tmp:
    root = os.path.join(tmp, "bamboo_model")
    meta = os.path.join(root, "Tue_Dec_08", "14_28_07#29740#43", "Metadata")
    old = os.path.join(meta, ".29740.9.gcode")
    gcode(old, "")
    bambu = os.path.join(tmp, "BambuStudio")
    os.makedirs(os.path.join(bambu, "user", "1", "process"))
    open(os.path.join(bambu, "user", "1", "process", "0.16mm High Quality @BBL P2S - LayerProof.json"), "w").close()

    calls = []
    wt = w.Watcher(roots=[root], on_slice=lambda p, s: calls.append((p, s)), log=lambda *a: None,
                   bambu_root=bambu)
    wt.prime()
    t = 1000.0
    wt.step(t); wt.step(t + 5)
    check("slices from before start-up are ignored", calls == [])

    new = os.path.join(meta, ".29740.0.gcode")
    gcode(new, "")
    wt.step(t + 10)
    check("not checked while the file may still be growing", calls == [])
    wt.step(t + 11)
    check("still waiting before it has been stable 3 s", calls == [])
    wt.step(t + 14)
    check("checked once stable", len(calls) == 1 and calls[0][0] == new)
    wt.step(t + 20)
    check("not checked twice", len(calls) == 1)

    hooked = os.path.join(meta, ".29740.1.gcode")
    gcode(hooked, '"\\"C:\\LP\\LayerProof.exe\\" post --open"')
    wt.step(t + 30); wt.step(t + 34)
    check("skipped when the LayerProof hook ran", len(calls) == 1)

    gcode(new, "", body="G1 X2\nG1 X3\n")
    os.utime(new, (t + 40, t + 40))
    wt.step(t + 40); wt.step(t + 44)
    check("a re-slice of the same plate is checked again", len(calls) == 2)

    s = w.read_settings(new)
    check("reads the process preset", s.get("print_settings_id") == "0.16mm High Quality @BBL P2S")
    check("suggests the matching LayerProof preset",
          w.suggested_preset(s, bambu) == "0.16mm High Quality @BBL P2S - LayerProof")
    check("hint names it", "0.16mm High Quality @BBL P2S - LayerProof" in w.hint_text(s, bambu))
    s2 = {"print_settings_id": "0.20mm Strength @BBL P2S"}
    check("generic hint when no matching preset", "ending in" in w.hint_text(s2, bambu))

    def boom(p, s):
        raise RuntimeError("x")
    wb = w.Watcher(roots=[root], on_slice=boom, log=lambda *a: None, bambu_root=bambu)
    gcode(os.path.join(meta, ".29740.2.gcode"), "")
    try:
        wb.step(t); wb.step(t + 4)
        check("an error in one check does not stop the watcher", True)
    except Exception:
        check("an error in one check does not stop the watcher", False)

print(f"{ok} passed, {fail} failed")
sys.exit(1 if fail else 0)
