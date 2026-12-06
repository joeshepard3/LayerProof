"""Write the LayerProof Z-strength coupon as an STL file.

    python coupons/make_coupon.py [out.stl]

The coupon is a flat dog-bone, 20 mm wide, 50 mm tall and 4 mm thick, with an
8 mm x 4 mm neck 20 mm long in the middle. Print it STANDING UP so the neck is
made of stacked layers: it then breaks at a layer line, and the force it takes
measures how well those layers bonded. Print one LYING FLAT as the reference: its
neck has no layer line across it, so it shows the full strength of the plastic.
No dependencies beyond the standard library.
"""
import os
import struct
import sys

W, H, T = 20.0, 50.0, 4.0        # tab width, total height, thickness (mm)
NECK_W, TAB_H = 8.0, 15.0        # neck width, grip-tab height (mm)
NECK_Z0, NECK_Z1 = TAB_H, H - TAB_H


def outline():
    """Dog-bone outline in the X-Z plane, counter-clockwise."""
    a, b = (W - NECK_W) / 2, (W + NECK_W) / 2
    return [(0, 0), (W, 0), (W, TAB_H), (b, TAB_H), (b, H - TAB_H), (W, H - TAB_H), (W, H),
            (0, H), (0, H - TAB_H), (a, H - TAB_H), (a, TAB_H), (0, TAB_H)]


def _ear_clip(poly):
    """Triangulate a simple counter-clockwise polygon. Returns index triples."""
    idx = list(range(len(poly)))
    tris = []

    def cross(o, p, q):
        return (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0])

    def inside(pt, a, b, c):
        return cross(a, b, pt) >= 0 and cross(b, c, pt) >= 0 and cross(c, a, pt) >= 0

    while len(idx) > 3:
        for k in range(len(idx)):
            i0, i1, i2 = idx[k - 1], idx[k], idx[(k + 1) % len(idx)]
            a, b, c = poly[i0], poly[i1], poly[i2]
            if cross(a, b, c) <= 0:
                continue
            if any(inside(poly[j], a, b, c) for j in idx if j not in (i0, i1, i2)):
                continue
            tris.append((i0, i1, i2))
            idx.pop(k)
            break
        else:
            raise ValueError("outline is not a simple counter-clockwise polygon")
    tris.append(tuple(idx))
    return tris


def triangles():
    poly = outline()
    front = [(x, 0.0, z) for x, z in poly]          # y = 0 face
    back = [(x, T, z) for x, z in poly]             # y = T face
    out = []
    for i, j, k in _ear_clip(poly):
        out.append((front[i], front[j], front[k]))
        out.append((back[i], back[k], back[j]))
    n = len(poly)
    for i in range(n):
        j = (i + 1) % n
        out.append((front[i], back[j], front[j]))
        out.append((front[i], back[i], back[j]))
    return out


def _normal(a, b, c):
    u = [b[i] - a[i] for i in range(3)]
    v = [c[i] - a[i] for i in range(3)]
    n = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
    m = sum(x * x for x in n) ** 0.5 or 1.0
    return tuple(x / m for x in n)


def write_stl(path):
    tris = triangles()
    with open(path, "wb") as fh:
        fh.write(b"LayerProof Z-strength coupon".ljust(80, b" "))
        fh.write(struct.pack("<I", len(tris)))
        for a, b, c in tris:
            fh.write(struct.pack("<12fH", *_normal(a, b, c), *a, *b, *c, 0))
    return path, len(tris)


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                             "layerproof-coupon.stl")
    p, n = write_stl(out)
    print(f"wrote {p} ({n} triangles). Neck {NECK_W:g} x {T:g} mm, from z {NECK_Z0:g} to {NECK_Z1:g} mm "
          "when standing.")
