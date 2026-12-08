"""Command line interface.

  python -m layerproof analyze  part.gcode            -> part.layerproof.html
  python -m layerproof optimize part.gcode [--mode balanced|speed|strength|quality]
  python -m layerproof post     part.gcode            -> slicer post-processing hook
  python -m layerproof app                            -> local drag-and-drop web app
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import webbrowser

from . import __version__, analysis as an, optimize as op, report, profiles


_TEMP = re.compile(r"^\.\d+\.\d+\.(gcode|gco|g)$", re.I)


def is_slicer_temp(src) -> bool:
    """Bambu/Orca/Prusa hand the post-processor a temp file such as '.8288.6.gcode'."""
    return bool(_TEMP.match(os.path.basename(src)))


def _hm(secs):
    m = int(round((secs or 0) / 60))
    return f"{m // 60} h {m % 60:02d} m" if m >= 60 else f"{m} min"


def display_name(src, a=None) -> str:
    """A name people recognise. Slicers that set SLIC3R_PP_OUTPUT_NAME give the real file
    name; otherwise a slicer temp file is named from what it prints."""
    out = os.environ.get("SLIC3R_PP_OUTPUT_NAME", "")
    if out and not is_slicer_temp(out):     # Bambu Studio sets it to the temp name itself
        base = os.path.basename(out)
        for ext in (".gcode.3mf", ".3mf", ".gcode"):
            if base.lower().endswith(ext):
                base = base[: -len(ext)]
        if base:
            return base
    base = os.path.basename(src)
    if not is_slicer_temp(src) or a is None:
        for ext in (".gcode.3mf", ".3mf", ".gcode", ".gco", ".g"):
            if base.lower().endswith(ext):
                return base[: -len(ext)]
        return base
    s = a.summary
    printer = (s.get("printer_label") or s.get("printer") or "").replace("Bambu Lab ", "")
    t = s.get("slicer_time_s") or s.get("time_s")
    return f"{printer} {s.get('material', '')} {s.get('grams', 0):.0f} g {_hm(t)}".strip()


def _safe(name) -> str:
    return re.sub(r"[^\w.\- ]", "_", name).strip(" .")[:80] or "print"


def _paths(src, out_dir=None, name_stem=None):
    base = os.path.basename(src)
    for ext in (".gcode.3mf", ".3mf", ".gcode", ".gco", ".g"):
        if base.lower().endswith(ext):
            stem, ext_keep = base[: -len(ext)], ext
            break
    else:
        stem, ext_keep = os.path.splitext(base)
    if name_stem:
        stem = name_stem
    d = out_dir or os.path.dirname(os.path.abspath(src))
    return (os.path.join(d, stem + ".layerproof.html"),
            os.path.join(d, stem + ".optimized" + ext_keep))


def _aopts(args):
    return an.Options(material=args.material, printer=args.printer, chamber_c=args.chamber,
                      nozzle_c=args.nozzle, bed_c=args.bed, electricity_per_kwh=args.kwh_price,
                      machine_per_hour=args.machine_rate)


def card(a, opt, rep_path, written):
    """Small JSON summary of one run, for the home page and the after-slice window."""
    import time as _t
    s = a.summary
    c = dict(file=s["file"], name=getattr(a, "display_name", None) or s["file"], report=os.path.basename(rep_path), when=_t.strftime("%Y-%m-%d %H:%M"),
             printer=s["printer_label"] or s["printer"], material=s["material"], score=round(s["score"]),
             grade=s["grade"], outcome=s["outcome"], time_s=s["time_s"], grams=s["grams"],
             cost=s["cost_total"], thermal=round(s["thermal_score"], 1),
             findings=[dict(severity=i["severity"], title=i["title"], fix=i["fix"]) for i in a.issues[:6]],
             n_findings=len(a.issues), optimized=None)
    if opt:
        b = opt["after"].summary
        c.update(optimized=os.path.basename(written["path"]) if written else None, mode=opt["mode"],
                 time_after_s=b["time_s"], score_after=round(b["score"]), grade_after=b["grade"], outcome_after=b["outcome"],
                 thermal_after=round(b["thermal_score"], 1), n_findings_after=len(opt["after"].issues))
    return c


def run(src, do_optimize=False, mode="balanced", out_dir=None, aopts=None, open_report=False,
        in_place=False, quiet=False):
    aopts = aopts or an.Options()
    log = (lambda *a: None) if quiet else (lambda *a: print(*a, flush=True))
    log(f"LayerProof {__version__}: analysing {os.path.basename(src)}")
    a = an.analyze(src, aopts)
    s = a.summary
    log(f"  {s['printer']} | {s['material']} | {s['layers']} layers | {s['time_s'] / 60:.1f} min "
        f"(slicer {((s['slicer_time_s'] or 0) / 60):.1f}) | score {s['score']:.0f} {s['grade']} | "
        f"{len(a.issues)} findings | {a.elapsed_s:.1f} s")
    a.display_name = display_name(src, a)
    log(f"  name: {a.display_name}")
    stem = None
    if is_slicer_temp(src):   # temp names repeat between slicer sessions: never reuse them
        stem = _safe(a.display_name) + time.strftime(" %Y-%m-%d %H%M%S")
    rep_path, opt_path = _paths(src, out_dir, stem)
    os.makedirs(os.path.dirname(rep_path), exist_ok=True)
    opt = None
    written = None
    if do_optimize:
        log(f"  optimising ({mode}) ...")
        opt = op.optimize(a, op.OptimizeOptions(mode=mode), aopts)
        target = src if in_place else opt_path
        written = op.write_gcode(a, opt, target)
        b = opt["after"].summary
        log(f"  time {s['time_s'] / 60:.1f} -> {b['time_s'] / 60:.1f} min, thermal "
            f"{s['thermal_score']:.1f} -> {b['thermal_score']:.1f}; wrote {target}")
    report.build(a, opt, written["path"] if written else None, rep_path)
    log(f"  report: {rep_path}")
    try:
        with open(rep_path[: -len(".html")] + ".json", "w", encoding="utf-8") as fh:
            json.dump(card(a, opt, rep_path, written), fh, default=str)
    except OSError:
        pass
    if open_report:
        webbrowser.open("file:///" + os.path.abspath(rep_path).replace("\\", "/"))
    return a, opt, rep_path, written


def main(argv=None):
    p = argparse.ArgumentParser(prog="layerproof", description="Local thermal analysis for 3D prints")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd")

    def common(sp):
        sp.add_argument("file")
        sp.add_argument("--material")
        sp.add_argument("--printer")
        sp.add_argument("--chamber", type=float)
        sp.add_argument("--nozzle", type=float)
        sp.add_argument("--bed", type=float)
        sp.add_argument("--kwh-price", type=float, default=0.16)
        sp.add_argument("--machine-rate", type=float, default=0.0, help="USD per printer hour")
        sp.add_argument("--out-dir")
        sp.add_argument("--profiles", help="JSON file of material/printer overrides")
        sp.add_argument("--open", action="store_true", help="open the report when done")
        sp.add_argument("--json", action="store_true", help="also print the summary as JSON")

    common(sub.add_parser("analyze", help="analyse a sliced file and write an HTML report"))
    o = sub.add_parser("optimize", help="analyse, optimise and write a new G-code file")
    common(o)
    o.add_argument("--mode", default="balanced", choices=["balanced", "speed", "strength", "quality"])
    po = sub.add_parser("post", help="slicer post-processing hook (edits the file in place)")
    common(po)
    po.add_argument("--mode", default="balanced", choices=["balanced", "speed", "strength", "quality"])
    po.add_argument("--analyze-only", action="store_true")
    po.add_argument("--hint", help=argparse.SUPPRESS)   # note shown in the window (slice watcher)
    po.add_argument("--no-popup", action="store_true",
                    help="no choice window: optimize in place silently (also LAYERPROOF_POPUP=0)")
    ap = sub.add_parser("app", help="start the local web app")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--browser", action="store_true", help="open in the default browser, not an app window")
    sub.add_parser("profiles", help="list built-in material and printer profiles")
    sub.add_parser("watch", help="check every Bambu Studio slice, even without the hook (runs in the background)")
    bs = sub.add_parser("bambu-setup", help="add the LayerProof hook to a copy of every Bambu Studio process preset")
    bs.add_argument("--dry-run", action="store_true", help="list what would be added, change nothing")
    bs.add_argument("--exe", help="path to LayerProof.exe for the hook line")
    bs.add_argument("--bambu-dir", help="Bambu Studio settings folder (default: BambuStudio under APPDATA)")

    args = p.parse_args(argv)
    if args.cmd is None:
        p.print_help()
        return 0
    if args.cmd == "app":
        from . import app
        return app.serve(args.port, window=not args.browser)
    if args.cmd == "profiles":
        print("Materials:", ", ".join(profiles.MATERIALS))
        print("Printers:", ", ".join(profiles.PRINTERS))
        return 0
    if args.cmd == "watch":
        from . import watcher
        return watcher.run()
    if args.cmd == "bambu-setup":
        from . import slicer_setup
        slicer_setup.setup_bambu(args.bambu_dir, args.exe, args.dry_run)
        return 0
    profiles.load_overrides(args.profiles)
    try:
        if args.cmd == "analyze":
            a, *_ = run(args.file, False, out_dir=args.out_dir, aopts=_aopts(args), open_report=args.open)
        elif args.cmd == "optimize":
            a, *_ = run(args.file, True, args.mode, args.out_dir, _aopts(args), args.open)
        else:  # post: slicers pass the temp G-code path; we must leave a valid file there
            out_dir = args.out_dir or os.path.join(os.path.expanduser("~"), "LayerProof Reports")
            os.makedirs(out_dir, exist_ok=True)
            if not args.no_popup and os.environ.get("LAYERPROOF_POPUP", "1") != "0":
                from . import popup
                return popup.run_post(args.file, args.mode, out_dir, _aopts(args), args.analyze_only,
                                      hint=args.hint)
            a, *_ = run(args.file, not args.analyze_only, args.mode, out_dir, _aopts(args),
                        args.open, in_place=True)
    except Exception as exc:  # never break a slicer export
        print(f"LayerProof error: {exc}", file=sys.stderr)
        return 0 if args.cmd == "post" else 1
    if args.json:
        print(json.dumps(a.summary, default=str, indent=2))
    return 0
