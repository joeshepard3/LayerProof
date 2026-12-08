# LayerProof 0.4.4

Know your print will work before you hit print, without uploading anything.

LayerProof is free and open source under the GNU GPL v3 (see `LICENSE`). There are no paid tiers, no accounts, no ads and no telemetry.

LayerProof reads a sliced G-code file and predicts five things:

- where layers will bond weakly
- where layers will be covered while still soft, causing sagging, curling and blobs
- where walls or surfaces print in mid-air and need support, with the slicer settings to use (or whether the support in the file is needed at all)
- warping risk
- flow-limit problems

The report opens with a short "What to do" list, then a layer viewer: a front view of every layer you can drag through like a slicer preview, a heat or toolpath map of each layer with mid-air areas marked, play and keyboard controls, and original and optimized side by side. It also reports print time and cost. It can then rewrite the speeds layer by layer to fix what it finds, or to print faster where there is room. Everything runs on your own computer.

## Windows program (no Python needed)

Download the Windows zip from the project's Releases page (about 25 MB). Unzip it, then right-click `install.ps1` and choose Run with PowerShell. That installs to `%LOCALAPPDATA%\Programs\LayerProof` and adds Start-menu and desktop shortcuts with the LayerProof icon; no admin rights are needed.

- **`LayerProof.exe`** opens LayerProof in its own window (a Microsoft Edge app window: no address bar or tabs, its own taskbar entry, and a separate Edge profile). The home page lists recent checks with score and grade. The program closes itself about 20 seconds after its last window closes. Opening it again while it runs just opens another window.
- **`layerproof-cli.exe`** is the same program for the command line, with output in the terminal.
- **The slicer hook** is `"...LayerProof.exe" post --open;`. It shows the after-slice window described below.
- **Without Edge** it falls back to the default browser.
- **Logs** from the windowed program go to `%LOCALAPPDATA%\LayerProof\layerproof.log`.

To rebuild it: `python -m pip install --user pyinstaller`, then `python -m PyInstaller --noconfirm --clean --distpath <dist> --workpath <work> packaging\LayerProof.spec`. Do not override `APPDATA` while building.

## Quick start from source (Windows)

1. Python 3.10 or newer with numpy installed (`python -m pip install numpy`).
2. Double-click `LayerProof.bat`. A page opens in your browser at `http://127.0.0.1:8765`.
3. Drop in a `.gcode` or `.gcode.3mf` file and pick an action. To get the file from Bambu Studio, use File > Export > Export plate sliced file. The report opens in a new tab, along with the optimized file if you asked for one.

## Command line

```powershell
python -m layerproof analyze "part.gcode" --open
```
```powershell
python -m layerproof optimize "part.gcode" --mode balanced --open
```

- Modes:
  - `balanced`: the default. Fixes risks and speeds up only where it is safe.
  - `speed`: the fastest result.
  - `strength`: prioritizes interlayer bonding.
  - `quality`: fixes risks only and never speeds anything up.
- Overrides: `--material ABS`, `--printer "Prusa MK4"`, `--chamber 45`, `--nozzle 250`, `--bed 100`.
- Cost inputs: `--kwh-price 0.16` and `--machine-rate 1.50` (USD per printer hour, for farms).
- Custom profiles: `--profiles my_profiles.json`. The format is in `layerproof/profiles.py`.

## Automatic on every slice (post-processing)

Bambu Studio, OrcaSlicer and PrusaSlicer can all run a script after slicing.

**Bambu Studio, the easy way.** The Windows installer runs `layerproof-cli bambu-setup`. It adds a copy of every Bambu process preset for your printers, named "... - LayerProof", with the hook already in it. Your own presets are not changed. Restart Bambu Studio and pick a process preset ending in "- LayerProof". The hook lives in the process preset, and a project brings back the preset it was saved with, so check the preset name if LayerProof does not appear after a slice. Run `layerproof-cli bambu-setup --dry-run` to see what it would add.

**Slice watcher.** Projects downloaded from MakerWorld bring their own process preset, which has no hook. The installer also starts `LayerProof.exe watch` and adds it to the Windows Startup folder. It watches the folder where Bambu Studio writes each slice (`%TEMP%amboo_model`). When a slice finishes and its settings show no LayerProof hook, it opens the LayerProof window on a copy of the file: the score, the findings, and which "- LayerProof" preset to switch to for the optimized file. It never changes the slicer's file. Slices the hook already handled are skipped.

To add the hook by hand in Bambu Studio:

1. Turn on Advanced mode in the Process panel.
2. Open the Others tab and find Post-processing scripts.
3. Add this line:

```
"C:\path\to\python.exe" "C:\path\to\LayerProof\lp_post.py";
```

Each slice is then analyzed and optimized in place, and the report opens. Reports are saved to `%USERPROFILE%\LayerProof Reports`. Environment variables change the behavior:

- `LAYERPROOF_MODE=analyze`: analyze only, without changing the file.
- `LAYERPROOF_OPEN=0`: do not open the report.

With the installed Windows program, use `"%LOCALAPPDATA%\Programs\LayerProof\LayerProof.exe" post --open;` instead. After each slice it shows a small LayerProof window with the score, the top findings and a before-and-after table:

- Choose **Use optimized file** or **Keep original**.
- **Open the full report** is a link in the window.
- **The original is always the safe default.** It is kept if the window is closed, if analysis fails, or if there is no answer in 10 minutes. The slicer waits while the window is open.
- **To skip the window** and optimize in place silently (the 0.1.0 behavior), add `--no-popup` or set `LAYERPROOF_POPUP=0`.

A LayerProof error never blocks a slice; the original file is left alone.

## Print queue (Bambu Lab printers)

In the app window, click **Print queue**.

- **Add files:** drop checked `.gcode.3mf` files on the page, save them into `%USERPROFILE%\LayerProof Queue` (they join by themselves), tick "Also add to the LayerProof print queue" in the after-slice window, or press "Add to print queue" after a check.
- **Manage:** reorder jobs, pick a plate, remove jobs, and see live printer status: state, progress, layer, temperatures and AMS.
- **Printer settings:** type the printer's IP address, serial number and LAN access code. The code is stored only in `%APPDATA%\LayerProof\printer.json`, encrypted with Windows DPAPI, and is never shown back. The printer's certificate is pinned on first connection.
- **What you need:**
  - Live status needs LAN access on.
  - Sending a print also needs LAN Only + Developer Mode, which is required on current Bambu firmware, and on the P2S a USB drive in the printer.
  - Without those, **Open in Studio** hands the file to Bambu Studio and you press Print there. Plain `.gcode` jobs are always Studio only.
- **Safety:** LayerProof never starts a print by itself. Each start needs you to confirm that the plate is empty, and it is refused unless the printer is reachable, its status is fresh, and it is idle or finished with no errors.
- **Tests:** `python tests/test_queue.py` runs the queue against a simulated printer, and the network client against a fake printer over TLS. No real printer is contacted. "Simulated printer" in Printer settings lets you try the page without printing.

## Free and open source

- **Everything is free**, including the optimizer and the after-slice window. There is no license key.
- **License:** GNU General Public License v3.0. Copyright (C) 2026 the LayerProof authors. You can use, study, share and change it. If you distribute a changed version, it must stay under the same license, with its source.
- **Support the project:** if LayerProof saves you prints, donations keep it maintained. The links appear in the app and in each report once they are set in `layerproof/__init__.py` (`SUPPORT_URL`, `SOURCE_URL`).
- **Help calibrate it:** the coupon test kit in `coupons/` is the most useful contribution. See `CONTRIBUTING.md`.

## What the optimizer changes, and what it never touches

- **It changes speed, layer by layer, on internal features only:**
  - inner walls
  - sparse infill and solid infill
  - support
  - gap fill
- **It never changes:**
  - outer walls
  - top and bottom skins
  - bridges and overhangs
  - the first layer
- **Slow-downs for cooling can apply to the whole layer.**
- **Every speed-up is capped** by the filament's max volumetric speed and the printer's ceiling.
- **For ABS, ASA, PC, PA and PETG it can also lower the part fan** on layers that are predicted to bond weakly.
- **Paths and extrusion amounts are never changed.** `tests/test_rewrite.py` proves this on any file pair:

```powershell
python tests/test_rewrite.py original.gcode original.optimized.gcode
```

- **The printer's progress (M73) time remaining is updated** to match the new timing.

## How it works, briefly

1. **Motion model.** Every move gets an acceleration and cornering profile. It uses classic jerk on Bambu machines and junction deviation elsewhere. On a 3-hour Bambu P2S plate it matched Bambu Studio's own estimate to within 0.4%.
2. **Thermal model.** The part is followed column by column on a grid of about 0.6 mm. Each column has two heat nodes, the newest road and the material beneath it. The model includes:
   - fan-dependent convection
   - conduction into the lower layers and toward the bed
   - extra cooling on thin walls

   When a new layer lands, the model records how hot the layer under it still is.
3. **Bond model.** Interlayer strength is estimated from polymer interdiffusion at the interface (reptation healing with an Arrhenius rate), set per material.
4. **Thermal Index.** The index runs from -1 (too cold, weak bond) through 0 (in the window) to +1 (too hot, still soft). The report shows it per layer and as a top-down map of every layer.

## Multi-colour and multi-material prints

- **Every move knows its filament.** LayerProof follows the slicer's tool changes (`T` commands, and Bambu's `M620`/`M621` change blocks). Each filament gets its own material, nozzle temperature and bond model.
- **Colour changes are in the heat model.** The pause during a change is part of the print's timeline, so the part cools in the simulation the way it does on the printer. The pause is the slicer's own load and unload time, plus Bambu's `SYNC` flush time, plus any explicit purge moves.
- **Time and waste.** The report adds the change time and the purged filament. It reads purge volumes from Bambu's flushing table and the flush multiplier.
- **Colour bleed check.** Each colour pair actually used is compared with Bambu Studio's own colour formula (re-implemented from `FlushVolCalc.cpp`). A purge below 80% of the formula's value is flagged.
- **Mixed materials.** Some pairs fuse poorly, such as PLA and PETG. When part (not support) of one is printed on the other, it is flagged High. Deliberate support interfaces are left out of the check.
- **Test prints:** `python tests/make_multicolor.py samples` makes a 3-colour PLA sign and a PLA/PETG version.

## The weights

Every tunable number is in `layerproof/weights.py` (model, scores, findings, optimizer and colour-change timing) or `layerproof/profiles.py` (materials and printers). Each carries a tag: FACT, DERIVED, INFERRED or POLICY. `tests/sensitivity.py` moves each one up and down 20% and ranks them by how much they change the results. `tests/baseline.py` prints the key results for every sample, so you can check that a code change did not move them. The latest ranking is in `tests/sensitivity-results-12-06-26.md`.

## Limits (read these)

- **No physical validation yet.** Material constants are datasheet-typical, and the bond model is set to an engineering design point, not measured on your spool. The coupon kit in `coupons/` is how that gets fixed. Treat the numbers as relative risk, and confirm critical parts with a test print.
- **Warping is a scored heuristic**, not a stress simulation.
- **Bambu Studio and OrcaSlicer output** is the best-tested input. PrusaSlicer and Cura parse, but have had less testing.
- **The material pair table for mixed materials is an estimate**, based on common practice (for example, PLA and PETG are used as each other's support interface because they do not bond). It is not measured.

## Files

| Path | What |
|---|---|
| `layerproof/gcode.py` | Parser (Bambu, Orca, Prusa, Cura; arcs; .gcode.3mf) |
| `layerproof/kinematics.py` | Motion-time model |
| `layerproof/thermal.py` | Thermal and bond model, per-tool materials, material pair table |
| `layerproof/weights.py` | Every model, score and optimizer weight, with its source tag |
| `layerproof/analysis.py` | Findings, scores, cost |
| `layerproof/optimize.py` | Optimizer and safe G-code writer |
| `layerproof/report.py` | Self-contained HTML report |
| `layerproof/app.py` | Local drag-and-drop app, recent checks (binds to 127.0.0.1 only) |
| `layerproof/desktop.py` | Edge app-window launcher and the icon, drawn in code |
| `layerproof/popup.py` | After-slice choice window for the slicer hook |
| `packaging/` | `LayerProof.spec` (two programs, one folder), launcher, icon, install and uninstall scripts, README-FIRST |
| `lp_post.py` | Slicer post-processing hook |
| `coupons/` | Z-strength coupon kit: STL generator, test protocol, fitting script |
| `LICENSE`, `CONTRIBUTING.md` | GPL-3.0 text; how to contribute |
| `tests/` | Synthetic test prints (`make_samples.py`, `make_multicolor.py`), the rewrite safety test, `baseline.py`, `sensitivity.py` |
| `samples/` | Test files and their reports |
