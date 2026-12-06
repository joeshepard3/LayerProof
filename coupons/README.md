# Coupon test kit: help calibrate LayerProof's bond model

LayerProof predicts how well layers fuse. The biggest uncertainty in that prediction is one number, `calib_tau_s` in `layerproof/weights.py`. No datasheet gives it; only printed and broken test pieces can. Each set of results you send in makes the predictions better for everyone who prints that material.

You need a vise or clamp, a luggage scale or force gauge that records the peak reading (in kg), and a strap or cable tie.

## 1. Make the coupon

```powershell
python coupons/make_coupon.py
```

This writes `coupons/layerproof-coupon.stl`, a flat dog-bone 20 mm wide, 50 mm tall and 4 mm thick, with an 8 x 4 mm neck in the middle.

## 2. Print three plates from the same spool

Use your normal profile for that filament. Change nothing between plates except what is listed.

| Plate | What to put on it | Why |
|---|---|---|
| A | 1 coupon **standing up** (50 mm tall) | Short layer time: the hottest, best-fused layers |
| B | 5 coupons **standing up**, spread across the plate | About 5 times the layer time: cooler layers |
| F | 2 coupons **lying flat** | The full strength of the plastic, with no layer line across the neck |

Export each plate's sliced file (Bambu Studio: File > Export > Export plate sliced file) and keep it next to your results. LayerProof needs the sliced file to know the real layer times and temperatures.

Optional, and very useful: plate C, 1 standing coupon with the part fan at 100% for the whole print, or with a high minimum layer time.

## 3. Break them

1. Clamp the bottom tab of the coupon in the vise, up to the shoulder.
2. Loop the strap under the shoulders of the top tab and hook the scale to it.
3. Pull straight up, slowly and steadily, until it breaks. Write down the peak reading.
4. Note where it broke. A break in the neck counts. A break at the shoulder or in a tab does not; print another.

Wear eye protection: brittle filaments can throw fragments.

## 4. Fit and share

Copy `results-template.csv` next to your sliced files and fill in one row per **standing** coupon:

- `file`: the sliced file of the plate it was on
- `standing_kg`: its peak force
- `flat_kg`: the average of your flat coupons
- `coupon_x`, `coupon_y`: on plate B, the centre of that coupon on the bed in mm (shown in the slicer's object list). Leave them blank on single-coupon plates.

Then run:

```powershell
python coupons/fit_coupons.py results.csv
```

It prints the `calib_tau_s` that best matches your breaks, and an interface factor `g`: how strong a fully fused layer line is compared with solid plastic.

It also writes `my-coupon-results.json`, which holds only the numbers, the material, the printer model and a few temperatures. It holds no names, file paths or locations. Attach it to a new GitHub issue titled `Coupon results: <material> on <printer>`. Results from many printers and spools let the project set a measured default per material instead of one engineering guess.
