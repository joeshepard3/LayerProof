"""Synthetic Bambu Studio style multi-colour test prints (P2S, AMS colour changes).

sign_3color:     60 x 40 mm PLA sign, 5 mm tall. White base; the top 12 layers carry a red and
                 a blue inlay, so each of those layers has two colour changes. The red-to-white
                 purge is set deliberately low to exercise the colour-bleed check.
mixed_pla_petg:  the same sign with the inlays in PETG instead of PLA, printed as part (not
                 support), to exercise the mixed-material check.

Usage: python tests/make_multicolor.py samples
"""
import math, os, sys

EPM = lambda lh: 0.45 * lh / (math.pi * 0.875 ** 2)   # filament mm per mm of road


class G:
    def __init__(self):
        self.out = []
        self.p = (0.0, 0.0)

    def travel(self, x, y):
        self.out.append(f"G1 X{x:.3f} Y{y:.3f} F30000")
        self.p = (x, y)

    def ext(self, x, y, lh):
        d = math.hypot(x - self.p[0], y - self.p[1])
        self.out.append(f"G1 X{x:.3f} Y{y:.3f} E{d * EPM(lh):.5f}")
        self.p = (x, y)

    def rect_fill(self, x0, y0, x1, y1, lh, speed, feature, spacing=0.45):
        self.out += [f"; FEATURE: Outer wall"]
        self.travel(x0, y0)
        self.out.append(f"G1 F{speed * 0.6 * 60:.0f}")
        for a, b in ((x1, y0), (x1, y1), (x0, y1), (x0, y0)):
            self.ext(a, b, lh)
        self.out += [f"; FEATURE: {feature}"]
        yy, flip = y0 + 0.45, False
        self.travel(x0 + 0.45, yy)
        self.out.append(f"G1 F{speed * 60:.0f}")
        while yy < y1 - 0.45:
            xa = x1 - 0.45 if not flip else x0 + 0.45
            self.ext(xa, yy, lh)
            yy = min(yy + spacing, y1 - 0.45)
            self.out.append(f"G1 X{xa:.3f} Y{yy:.3f}")
            self.p = (xa, yy)
            flip = not flip
            if yy >= y1 - 0.45:
                break

    def change(self, frm, to, flush_mm3):
        flush_len = flush_mm3 / (math.pi * 0.875 ** 2)
        self.out += [f"M620 S{to}A", "M204 S9000", "G1 Z10 F1200", "M400", "M106 P1 S0",
                     f"M620.10 A0 F300 L{flush_len:.1f} H0.4 T220 P220 S1", f"T{to}",
                     f"SYNC T{math.ceil(flush_len / 80) * 5}", f"M1002 set_filament_type:PLA", "M400",
                     "G1 Y247 F30000", "G1 Y217 F18000", f"M621 S{to}A", "G1 Y256 F18000", "M106 P1 S255"]


def write(path, types, colours, matrix, inlay_tools):
    lh, n, top = 0.2, 25, 12
    g = G()
    g.out += ["; HEADER_BLOCK_START", "; BambuStudio 02.03.00.00 (synthetic test)", "; HEADER_BLOCK_END",
              "M620 S0A", "T0", "M621 S0A", "; MACHINE_START_GCODE_END", "G90", "M83", "M204 S10000"]
    cx, cy = 128.0, 128.0
    x0, y0, x1, y1 = cx - 30, cy - 20, cx + 30, cy + 20
    red = (cx - 24, cy - 12, cx - 4, cy + 12)
    blue = (cx + 4, cy - 12, cx + 24, cy + 12)
    tool = 0
    for L in range(n):
        z = round((L + 1) * lh, 3)
        g.out += ["; CHANGE_LAYER", f"; Z_HEIGHT: {z}", f"; LAYER_HEIGHT: {lh}", f"G1 Z{z} F600",
                  f"M106 P1 S{0 if L == 0 else 255}"]
        v = 50 if L == 0 else 200
        if L < n - top:
            g.rect_fill(x0, y0, x1, y1, lh, v, "Sparse infill" if 2 < L < n - top - 2 else "Internal solid infill",
                        spacing=2.0 if 2 < L < n - top - 2 else 0.45)
            continue
        # top layers: white frame strips around the inlays, then the inlays
        jobs = [(0, (x0, y0, x1, red[1])), (0, (x0, red[3], x1, y1)), (0, (x0, red[1], red[0], red[3])),
                (0, (red[2], red[1], blue[0], red[3])), (0, (blue[2], red[1], x1, red[3])),
                (inlay_tools[0], red), (inlay_tools[1], blue)]
        groups = []
        for t in (0, inlay_tools[0], inlay_tools[1]):
            groups.append((t, [r for tt, r in jobs if tt == t]))
        if (L - (n - top)) % 2 == 1:
            groups.reverse()                       # slicer starts each layer with the colour it ended on
        for t, rects in groups:
            if t != tool:
                g.change(tool, t, matrix[tool * len(types) + t])
                tool = t
            for r in rects:
                g.rect_fill(*r, lh, v, "Top surface" if L == n - 1 else "Internal solid infill")
    g.out += ["; MACHINE_END_GCODE_START", "M400 S5", "M104 S0", "M140 S0", "; CONFIG_BLOCK_START",
              "; filament_type = " + ";".join(types), "; filament_colour = " + ";".join(colours),
              "; nozzle_temperature = " + ",".join("250" if t == "PETG" else "220" for t in types),
              "; hot_plate_temp = 55", "; curr_bed_type = High Temp Plate", "; printer_model = Bambu Lab P2S",
              "; flush_volumes_matrix = " + ",".join(str(v) for v in matrix), "; flush_multiplier = 1",
              "; machine_load_filament_time = 26", "; machine_unload_filament_time = 31", "; nozzle_volume = 107",
              "; filament_max_volumetric_speed = 21,21,21", "; filament_diameter = 1.75,1.75,1.75",
              "; filament_density = 1.26,1.26,1.26", "; filament_cost = 15.99,15.99,15.99", "; brim_type = no_brim",
              "; machine_max_jerk_x = 9", "; enable_prime_tower = 0", "; CONFIG_BLOCK_END"]
    open(path, "w").write("\n".join(g.out) + "\n")


d = sys.argv[1]
os.makedirs(d, exist_ok=True)
cols = ["#FFFFFF", "#DE4343", "#0078BF"]
# from-row, to-column. Red->white (row 1, col 0) is set to 150 mm3 on purpose; Bambu's formula asks
# for about 564. The other pairs match the formula (W->R 273, R->B 292, B->R 444).
mx = [0, 276, 470, 150, 0, 300, 560, 450, 0]
write(os.path.join(d, "sign_3color.gcode"), ["PLA", "PLA", "PLA"], cols, mx, (1, 2))
write(os.path.join(d, "mixed_pla_petg.gcode"), ["PLA", "PETG", "PETG"], cols, mx, (1, 2))
print("ok")
