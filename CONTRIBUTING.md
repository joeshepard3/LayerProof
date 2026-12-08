# Contributing to LayerProof

Thanks for helping. LayerProof is free and open source under GPL-3.0. By sending a contribution you agree it is released under the same license.

## The most useful things you can send

1. **Coupon results.** Print and break the test coupons in `coupons/` and attach the JSON it writes to an issue. This is the single most valuable contribution: it turns the bond model's biggest guess into a measurement.
2. **Sliced files that LayerProof gets wrong.** Open an issue with the `.gcode` or `.gcode.3mf`, what you expected and what the report said. Plate files from new printers, new slicer versions and multi-colour AMS prints are especially welcome.
   - Sliced files can contain your printer's name and your slicer's user-preset names. Check before attaching.
3. **Material and printer profiles.** Each value in `layerproof/profiles.py` needs a source: a datasheet, a slicer's shipped profile, or a paper. Put the source in the pull request.
4. **Fixes** for the parser when a slicer or firmware changes its output.

## Before a pull request

- Python 3.10 or newer, with numpy.
- Run the checks:

```powershell
python tests/make_samples.py samples
```
```powershell
python tests/make_multicolor.py samples
```
```powershell
python tests/baseline.py > before.json
```

  Make your change, run `python tests/baseline.py > after.json` and compare the two. If results move, say which and why in the pull request.

```powershell
python -m layerproof optimize samples/tower_pla.gcode
```
```powershell
python tests/test_rewrite.py samples/tower_pla.gcode samples/tower_pla.optimized.gcode
```
```powershell
python tests/test_queue.py
```
```powershell
python tests/test_support.py
python tests/test_slicer_setup.py
python tests/test_watcher.py
```

- **Weights.** Every tunable number lives in `layerproof/weights.py` or `layerproof/profiles.py` with a tag: FACT (with its source), DERIVED (show the arithmetic), INFERRED (engineering judgment) or POLICY (a product choice). Don't add bare numbers in the code. `python tests/sensitivity.py samples out.md` shows how much a weight matters.
- **Safety rules that don't change:**
  - The optimizer never changes paths or extrusion amounts, only speeds and the part fan. `test_rewrite.py` must pass.
  - It never touches outer walls, top and bottom skins, bridges, overhangs or the first layer.
  - A LayerProof error never blocks a slice.
  - The print queue never starts a print without the user confirming that the plate is empty.
  - Nothing leaves the user's computer. No telemetry or network calls, except to the user's own printer.

## Reporting a security problem

Don't open a public issue for anything that could let someone else control a printer or read files. Use GitHub's private vulnerability reporting on the repository instead.
