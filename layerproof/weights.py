"""Every tunable number in LayerProof's model, in one place.

Material and printer constants live in profiles.py. Everything else that shapes a
result (the heat model, the scores, the findings, the optimizer, multi-colour
timing) lives here, with what it does and where the value came from. The weights
sensitivity results (tests/sensitivity-results-*.md) rank each one by how much it moves results.

Tags in comments:
    FACT     read from a cited source
    DERIVED  computed from facts
    INFERRED engineering judgment; candidate for coupon-test calibration
    POLICY   a product choice (what counts as a finding), not physics

To experiment: `from layerproof.weights import W; W.hot_ramp_c = 30`. The
sensitivity harness (tests/sensitivity.py) does this for every field.
"""
from __future__ import annotations

from dataclasses import dataclass, fields


@dataclass
class Weights:
    # ---- heat model ------------------------------------------------------------
    deposit_drop_c: float = 15.0      # INFERRED extrudate cools this much nozzle -> contact
    substrate_mm: float = 2.0         # INFERRED depth of the "material below" node
    contact_mix: float = 0.5          # DERIVED  contact temp = mix of new road and old layer (equal effusivity)
    bed_air_gain: float = 0.5         # INFERRED warm air layer over the bed: fraction of (bed - chamber)
    bed_air_decay_mm: float = 20.0    # INFERRED that warm layer fades over this height
    road_width_mm: float = 0.45       # FACT     typical 0.4 mm nozzle line width
    side_area_gain: float = 2.0       # DERIVED  a lone wall loses heat from 2 sides
    neighbour_norm: float = 5.0       # DERIVED  3x3 plus-shaped neighbourhood = 5 cells
    enclosed_chamber_gain: float = 0.25  # INFERRED closed printer, no chamber heater: air = 25 + gain*(bed-25)
    # ---- bond model --------------------------------------------------------------
    bond_design_point: float = 0.95   # POLICY   bond at (Tg - bond_ref_drop) after 1 s interface time
    bond_exponent: float = 0.25       # FACT     reptation healing: strength ~ t^(1/4) (Wool & O'Connor)
    tref_above_tg_c: float = 100.0    # INFERRED Arrhenius reference temperature = Tg + this
    calib_tau_s: float = 1.0          # INFERRED interface cooling time at the design point; the strongest
                                      #          lever in the bond model. Set by coupon tests (coupons/).
    # ---- Thermal Index -----------------------------------------------------------
    hot_ramp_c: float = 25.0          # POLICY   TI reaches +1 this far above the softening limit
    cold_bond_ok: float = 0.90        # POLICY   bonds at or above this are "in the window"
    cold_ramp: float = 0.40           # POLICY   TI reaches -1 this far below cold_bond_ok
    ti_flag: float = 0.30             # POLICY   |TI| above this counts a cell as hot or cold
    # ---- findings ----------------------------------------------------------------
    hot_layer_frac: float = 0.10      # POLICY   layer flagged when this share of cells is hot
    hot_high_frac: float = 0.40       # POLICY   ...and High severity above this
    cold_layer_frac: float = 0.25     # POLICY   layer flagged when this share of cells is cold
    cold_high_bond: float = 0.70      # POLICY   High severity when mean bond below this
    weak_note_bond: float = 0.85      # POLICY   "weakest layer" note below this
    overhang_frac: float = 0.15       # POLICY   large-bridge finding: share of a layer printed as bridge
    bed_zone_layers: int = 3          # POLICY   first layers sit on the heated bed; weak-bond notes skip them
                                      #          unless the bond is below cold_high_bond
    support_gap_mm: float = 0.6       # INFERRED support top Z distance a part layer may sit above support
    part_layer_max_mm: float = 1.0    # POLICY   largest gap between part layers read as one layer's thickness
    float_mm2: float = 5.0            # POLICY   a layer counts as printing in mid-air above this area
                                      #          (2.0 flagged gentle curved overhangs that print fine, 12/07/2026)
    float_high_mm2: float = 25.0      # POLICY   ...High severity when one layer floats this much
    float_merge_layers: int = 3       # POLICY   mid-air layers this close together form one finding
    support_heavy_frac: float = 0.15  # POLICY   "heavy supports" note when support is this share of grams
    flow_margin: float = 1.05         # POLICY   flow finding when p99 flow exceeds limit x this
    tall_ratio: float = 6.0           # INFERRED height / base width for the stability finding
    min_cells: int = 5                # POLICY   ignore layers with fewer covered cells
    # ---- warp heuristic ----------------------------------------------------------
    warp_ref_diag_mm: float = 150.0   # INFERRED footprint diagonal that scores 1.0 for PLA
    warp_base: float = 0.4            # INFERRED share of warp risk that a hot chamber cannot remove
    warp_chamber: float = 0.6         # INFERRED share that scales with (Tg - chamber)
    warp_brim: float = 0.75           # INFERRED a brim removes 25% of the risk
    warp_moderate: float = 1.0        # POLICY
    warp_high: float = 2.0            # POLICY
    # ---- overall score -----------------------------------------------------------
    penalty_high: float = 12.0        # POLICY   points off per High non-thermal finding
    penalty_medium: float = 5.0       # POLICY
    penalty_low: float = 1.0          # POLICY
    grade_a: float = 90.0             # POLICY
    grade_b: float = 80.0
    grade_c: float = 70.0
    grade_d: float = 55.0
    outcome_good: float = 85.0        # POLICY   "Likely to print well"
    outcome_ok: float = 65.0          # POLICY   "Printable, with risks to review"
    # ---- multi-colour ------------------------------------------------------------
    swap_unload_s: float = 28.0       # FACT     Bambu X1C/P1S machine profile (P2S 31, H2D 26)
    swap_load_s: float = 29.0         # FACT     Bambu common machine profile (P2S 26, H2D 26)
    flush_rate_mm3_s: float = 38.5    # DERIVED  P2S/X1 template SYNC T = 5 s per 80 mm of 1.75 mm filament
                                      #          (80 x 2.405 mm2 / 5 s); H2D template is 125 mm -> 60
    flush_short_frac: float = 0.80    # POLICY   colour-bleed warning when flush < this x Bambu's own formula
    nozzle_volume_mm3: float = 107.0  # FACT     Bambu X1C/P1S nozzle volume added to every flush
    # ---- optimizer -----------------------------------------------------------------
    flow_safety: float = 0.97         # POLICY   speed-ups stop at 97% of the flow limit
    up_step_speed: float = 1.35       # INFERRED per-iteration speed-up step by mode
    up_step_balanced: float = 1.25
    up_step_strength: float = 1.15
    slow_step_min: float = 0.35       # INFERRED largest single slow-down step
    slow_step_max: float = 0.90       # INFERRED smallest single slow-down step
    opt_hot_trigger: float = 0.05     # POLICY   optimizer acts when this share of a layer is hot
    opt_cold_trigger: float = 0.10    # POLICY   ...or this share is cold
    revert_tolerance: float = 0.02    # POLICY   undo a layer change that made things this much worse
    fan_cut_petg: float = 0.50        # INFERRED part fan scale on cold PETG layers
    fan_cut_other: float = 0.25       # INFERRED part fan scale on cold ABS/ASA/PC/PA layers

    def names(self):
        return [f.name for f in fields(self)]


W = Weights()


def reset():
    """Restore every weight to its default (used by tests)."""
    d = Weights()
    for f in fields(d):
        setattr(W, f.name, getattr(d, f.name))
