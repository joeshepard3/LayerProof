"""Material and printer profiles.

Material values are typical published datasheet ranges for unfilled grades
(density, specific heat, conductivity, glass transition). They are starting
points: every profile can be overridden from a user JSON file (--profiles).
Fitting the healing constants to a user's own test coupons is on the roadmap.
Values are engineering estimates, not lab measurements of a specific spool.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, asdict, replace


@dataclass
class Material:
    name: str
    density: float        # kg/m^3
    cp: float             # J/(kg K)
    k: float              # W/(m K)
    tg: float             # glass transition (or effective softening onset), C
    t_nozzle: float       # typical nozzle temperature, C
    hot_margin: float     # previous layer above tg + margin when covered => overheating risk
    ea_kj: float          # apparent activation energy for interdiffusion, kJ/mol
    shrink: float         # relative warp tendency, PLA = 1.0
    max_flow: float       # typical hotend-limited volumetric flow, mm^3/s (0.4 mm, high-flow hotend)
    bond_ref_drop: float  # design point: tg - this = interlayer temperature that gives ~95% bond
    cost_per_kg: float    # USD/kg, default when the slicer does not say


MATERIALS = {
    "PLA":     Material("PLA",     1240, 1800, 0.13, 60, 220, 10, 84, 1.0, 21, 10, 15.99),
    "PLA-CF":  Material("PLA-CF",  1220, 1600, 0.20, 63, 220, 10, 84, 0.7, 12, 10, 31.99),
    "PETG":    Material("PETG",    1280, 1300, 0.20, 68, 250, 8, 110, 1.4, 21, 15, 15.99),
    "PETG-CF": Material("PETG-CF", 1250, 1250, 0.25, 68, 255, 8, 110, 1.0, 14, 15, 31.99),
    "ABS":     Material("ABS",     1050, 1770, 0.28, 105, 260, 5, 120, 3.0, 28.6, 20, 15.99),
    "ASA":     Material("ASA",     1050, 1400, 0.17, 100, 260, 5, 120, 2.6, 18, 20, 26.99),
    "PC":      Material("PC",      1200, 1250, 0.20, 145, 280, 5, 104, 3.2, 18, 25, 36.99),
    "PA":      Material("PA",      1040, 1700, 0.25, 70, 270, 10, 120, 3.5, 12, 15, 20),
    "PA-CF":   Material("PA-CF",   1090, 1500, 0.35, 68, 280, 10, 120, 1.6, 8, 15, 76.99),
    "TPU":     Material("TPU",     1220, 1800, 0.26, 60, 225, 15, 90, 0.6, 4, 10, 38.99),
    "HIPS":    Material("HIPS",    1060, 1400, 0.17, 100, 240, 5, 115, 2.2, 8, 20, 22.99),
    "PVA":     Material("PVA",     1270, 1700, 0.20, 75, 220, 8, 105, 1.2, 6, 15, 73.98),
    "PPS":     Material("PPS",     1360, 1100, 0.25, 90, 320, 5, 130, 1.8, 4, 20, 90),
}
ALIASES = {
    "PLA+": "PLA", "PLA SILK": "PLA", "PLA-S": "PLA", "PLA MATTE": "PLA", "PLA BASIC": "PLA",
    "PET": "PETG", "PCTG": "PETG", "PET-CF": "PETG-CF", "PA6": "PA", "PA12": "PA", "PAHT": "PA",
    "PAHT-CF": "PA-CF", "PA6-CF": "PA-CF", "PA6-GF": "PA-CF", "PA12-CF": "PA-CF", "NYLON": "PA",
    "ABS-GF": "ABS", "ASA-CF": "ASA", "PC-ABS": "PC", "PC-CF": "PC", "TPU-AMS": "TPU",
    "FLEX": "TPU", "BVOH": "PVA", "PPA-CF": "PA-CF", "PPS-CF": "PPS",
}


def get_material(name: str | None) -> Material:
    key = (name or "PLA").strip().upper()
    key = ALIASES.get(key, key)
    if key in MATERIALS:
        return MATERIALS[key]
    for k in sorted(MATERIALS, key=len, reverse=True):
        if key.startswith(k):
            return MATERIALS[k]
    return MATERIALS["PLA"]


@dataclass
class Printer:
    name: str
    max_speed: float       # mm/s, motion system ceiling we allow the optimiser to use
    max_accel: float       # mm/s^2
    max_flow: float        # mm^3/s, hotend ceiling (0.4 mm nozzle)
    enclosed: bool
    h_natural: float       # W/(m^2 K), still air convection on top surface
    h_part_fan: float      # extra W/(m^2 K) at 100% part-cooling fan
    h_aux_fan: float       # extra W/(m^2 K) at 100% auxiliary fan
    watts: float           # average electrical draw while printing, W
    scv: float = 5.0       # square-corner velocity, mm/s


PRINTERS = {
    "Bambu Lab P2S": Printer("Bambu Lab P2S", 600, 20000, 40, True, 10, 95, 40, 180),
    "Bambu Lab X1": Printer("Bambu Lab X1", 500, 20000, 32, True, 10, 90, 40, 200),
    "Bambu Lab X1 Carbon": Printer("Bambu Lab X1 Carbon", 500, 20000, 32, True, 10, 90, 40, 200),
    "Bambu Lab X1E": Printer("Bambu Lab X1E", 500, 20000, 32, True, 10, 90, 40, 220),
    "Bambu Lab P1S": Printer("Bambu Lab P1S", 500, 20000, 32, True, 10, 90, 40, 180),
    "Bambu Lab P1P": Printer("Bambu Lab P1P", 500, 20000, 32, False, 12, 90, 0, 160),
    "Bambu Lab A1": Printer("Bambu Lab A1", 500, 10000, 28, False, 12, 85, 0, 140),
    "Bambu Lab A1 mini": Printer("Bambu Lab A1 mini", 500, 10000, 28, False, 12, 85, 0, 100),
    "Bambu Lab H2D": Printer("Bambu Lab H2D", 600, 20000, 40, True, 10, 95, 40, 300),
    "Bambu Lab H2S": Printer("Bambu Lab H2S", 600, 20000, 40, True, 10, 95, 40, 280),
    "Prusa MK4": Printer("Prusa MK4", 300, 4000, 22, False, 12, 80, 0, 120),
    "Prusa MK4S": Printer("Prusa MK4S", 300, 5000, 25, False, 12, 85, 0, 120),
    "Prusa CORE One": Printer("Prusa CORE One", 400, 8000, 25, True, 10, 85, 0, 150),
    "Prusa XL": Printer("Prusa XL", 300, 5000, 22, False, 12, 80, 0, 300),
    "Voron": Printer("Voron", 500, 15000, 30, True, 10, 90, 0, 250),
    "Creality K1": Printer("Creality K1", 500, 15000, 32, True, 10, 85, 30, 200),
    "Creality Ender-3": Printer("Creality Ender-3", 150, 2000, 12, False, 12, 70, 0, 150),
    "Generic": Printer("Generic", 300, 5000, 20, False, 12, 80, 0, 150),
}


def get_printer(model: str | None) -> Printer:
    if not model:
        return PRINTERS["Generic"]
    m = model.strip().strip('"')
    if m in PRINTERS:
        return PRINTERS[m]
    low = m.lower()
    best = None
    for k in PRINTERS:
        if k.lower() in low and (best is None or len(k) > len(best)):
            best = k
    if best:
        return PRINTERS[best]
    for key in ("voron", "k1", "ender", "core one", "mk4", "xl"):
        if key in low:
            for k in PRINTERS:
                if key in k.lower():
                    return PRINTERS[k]
    return replace(PRINTERS["Generic"], name=m)


def load_overrides(path: str | None):
    """Merge a user JSON file of material/printer overrides into the libraries.

    Format: {"materials": {"PLA": {"tg": 58, ...}}, "printers": {"My Voron": {...}}}
    """
    if not path or not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    for name, vals in data.get("materials", {}).items():
        base = MATERIALS.get(name.upper(), MATERIALS["PLA"])
        MATERIALS[name.upper()] = replace(base, name=name.upper(), **vals)
    for name, vals in data.get("printers", {}).items():
        base = PRINTERS.get(name, PRINTERS["Generic"])
        PRINTERS[name] = replace(base, name=name, **vals)


def as_dict(obj) -> dict:
    return asdict(obj)
