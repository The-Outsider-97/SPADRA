"""Vehicle model for the library: Polestar 3 (five-door electric SUV, Performance specification).

Published sizes: length 4900, body width 1968, width with mirrors 2120, height 1614, wheelbase 2985, track about 1677, ground clearance 202 mm.
The shape follows Polestar's side, top and rear views (no logos or lettering). Width is along x, length along y (the front faces -y), height along z,
standing on z = 0. Every part is an ordinary closed mesh, one per part and material, so it can be edited in Modeller.
"""
from __future__ import annotations

import math

from .build_models import Builder

LENGTH, WIDTH, MIRRORS, HEIGHT, WHEELBASE = 4900.0, 1968.0, 2120.0, 1614.0, 2985.0
FRONT_AXLE, REAR_AXLE = -1522.0, 1463.0
TYRE_R, ARCH_R = 385.0, 435.0

MATERIALS = {
    "paint": ("Snow white paint", "#EDEFF0"), "clad": ("Black cladding", "#24272B"), "gloss": ("Gloss black", "#0D0F12"),
    "glass": ("Tinted glass", "#1C262F"), "chrome": ("Satin aluminium", "#C3C7CC"), "tyre": ("Tyre rubber", "#161719"),
    "rim": ("Diamond cut alloy", "#B4B9BF"), "rimdark": ("Black alloy", "#292C31"), "gold": ("Gold brake caliper", "#D8A11C"),
    "disc": ("Brake disc steel", "#777B80"), "red": ("Tail light red", "#D0252C"), "led": ("LED white", "#F1F7FF"),
}


def lerp(table, t):
    if t <= table[0][0]:
        return table[0][1]
    for (a, va), (b, vb) in zip(table, table[1:]):
        if t <= b:
            return va + (vb - va) * (t - a) / (b - a)
    return table[-1][1]


def smooth(table, t):
    """Like ``lerp`` but with a continuous slope that never overshoots the table (monotone cubic)."""
    if t <= table[0][0]:
        return table[0][1]
    if t >= table[-1][0]:
        return table[-1][1]
    slopes = [(v1 - v0) / (t1 - t0) for (t0, v0), (t1, v1) in zip(table, table[1:])]
    m = [slopes[0]] + [0.0 if a * b <= 0 else 2 * a * b / (a + b) for a, b in zip(slopes, slopes[1:])] + [slopes[-1]]
    i = next(i for i in range(len(table) - 1) if t <= table[i + 1][0])
    (t0, v0), (t1, v1) = table[i], table[i + 1]
    h, u = t1 - t0, (t - t0) / (t1 - t0)
    return ((2 * u ** 3 - 3 * u ** 2 + 1) * v0 + (u ** 3 - 2 * u ** 2 + u) * h * m[i] + (-2 * u ** 3 + 3 * u ** 2) * v1 + (u ** 3 - u ** 2) * h * m[i + 1])


def rounded(pts, limit, parts=3):
    """A smooth curve through the points (Catmull-Rom), no wider than ``limit``."""
    out = [pts[0]]
    for i in range(len(pts) - 1):
        p0, p1, p2, p3 = pts[max(i - 1, 0)], pts[i], pts[i + 1], pts[min(i + 2, len(pts) - 1)]
        for k in range(1, parts + 1):
            u = k / parts
            q = [0.5 * (2 * p1[j] + (p2[j] - p0[j]) * u + (2 * p0[j] - 5 * p1[j] + 4 * p2[j] - p3[j]) * u * u + (3 * p1[j] - p0[j] - 3 * p2[j] + p3[j]) * u ** 3) for j in (0, 1)]
            out.append((min(max(q[0], 0.0), limit), q[1]))
    return out


FRONT, REAR = -2446.0, 2446.0
HALF_W = [(FRONT, 735), (-2390, 850), (-2250, 915), (-2000, 955), (-1522, 984), (-900, 962), (0, 958), (900, 966), (1463, 984), (1900, 968), (2200, 935), (2360, 885), (REAR, 815)]
TOP = [(FRONT, 868), (-2380, 915), (-2200, 990), (-1800, 1082), (-1150, 1162), (-750, 1158), (600, 1180), (1500, 1245), (1900, 1300), (2150, 1292), (2330, 1235), (REAR, 1085)]
FLOOR = [(FRONT, 300), (-2300, 232), (-1960, 202), (1900, 202), (2200, 335), (REAR, 420)]
CLAD = [(FRONT, 455), (-2250, 430), (-1960, 440), (-900, 460), (-600, 570), (700, 570), (980, 460), (1960, 480), (2150, 600), (REAR, 640)]
ROOF = [(-780, 1150), (-400, 1350), (0, 1505), (260, 1570), (620, 1606), (980, HEIGHT), (1300, 1600), (1600, 1556), (1900, 1480), (2150, 1405), (2300, 1345)]
ROOF_W = [(-780, 830), (-400, 755), (0, 690), (260, 655), (1000, 660), (1600, 625), (2000, 590), (2350, 610)]


def arch(y):
    for axle in (FRONT_AXLE, REAR_AXLE):
        d = y - axle
        if abs(d) <= ARCH_R:
            return TYRE_R + math.sqrt(ARCH_R ** 2 - d * d)
    return None


def lower_edge(y):
    a = arch(y)
    return max(lerp(FLOOR, y), a) if a else lerp(FLOOR, y)


def clad_top(y):
    a = arch(y)
    return max(lerp(CLAD, y), a + 75) if a else lerp(CLAD, y)


def upper_half(y):
    """(x, z) points of the painted body's right half at y, from the bottom centre round to the top centre."""
    w, zc, top = smooth(HALF_W, y), clad_top(y), smooth(TOP, y)
    h = top - zc
    flank = [(w - 14, zc), (w, zc + 0.30 * h), (w - 5, zc + 0.62 * h), (w - 42, top - min(42, 0.2 * h)), (w - 150, top - 4), (w * 0.45, top + 6), (0, top + 2)]
    return [(0, zc)] + rounded(flank, w)


def lower_half(y):
    w, z0, za, zc = smooth(HALF_W, y), lerp(FLOOR, y), lower_edge(y), clad_top(y) - 2
    return [(0, z0), (625, z0), (660, za), (w - 24, za), (w - 2, za + 22), (w - 12, zc), (0, zc)]


def glass_half(y):
    w, base, top = smooth(HALF_W, y), smooth(TOP, y) - 40, max(smooth(ROOF, y), smooth(TOP, y) + 8)
    h = top - base
    gb, gt = w - 70, min(smooth(ROOF_W, y), w - 90)
    side = [(gb, base), (gb - 0.42 * (gb - gt), base + 0.55 * h), (gt, top - min(30, 0.2 * h)), (gt * 0.62, top - min(7, 0.05 * h)), (0, top)]
    return [(0, base)] + rounded(side, gb)


def roof_edge(y):
    return glass_half(y)[1 + 2 * 3]


def stations(a, b, step=70.0):
    ys = {a, b}
    ys.update(a + (b - a) * i / int((b - a) / step) for i in range(int((b - a) / step)))
    for table in (HALF_W, TOP, FLOOR, CLAD, ROOF, ROOF_W):
        ys.update(k for k, _ in table if a < k < b)
    for axle in (FRONT_AXLE, REAR_AXLE):
        for k in (-ARCH_R - 1, -ARCH_R, -ARCH_R + 18, -ARCH_R + 55, -360, -300, -230, -150, -75, 0, 75, 150, 230, 300, 360, ARCH_R - 55, ARCH_R - 18, ARCH_R, ARCH_R + 1):
            if a < axle + k < b:
                ys.add(axle + k)
    out = []
    for y in sorted(ys):
        if not out or y - out[-1] > 0.9:
            out.append(y)
    return out


def side_x(y, z, half=upper_half):
    """Outermost x of a lofted body at (y, z)."""
    pts, best = half(y), 0.0
    for (xa, za), (xb, zb) in zip(pts, pts[1:]):
        if min(za, zb) <= z <= max(za, zb) and abs(zb - za) > 1e-6:
            best = max(best, xa + (xb - xa) * (z - za) / (zb - za))
    return best or max(p[0] for p in pts)


class Mesh:
    """Closed solids of one part. Solids whose bounding boxes are apart share a Modeller mesh (bodies must not cross themselves)."""

    def __init__(self):
        self.solids: list = []

    def add(self, verts, faces):
        vol = 0.0
        for f in faces:
            a = verts[f[0]]
            for i, j in zip(f[1:], f[2:]):
                b, c = verts[i], verts[j]
                vol += (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0]) + a[2] * (b[0] * c[1] - b[1] * c[0]))
        self.solids.append(([[round(float(q), 2) for q in p] for p in verts], [list(f) if vol >= 0 else f[::-1] for f in faces]))

    def meshes(self):
        """(vertices, faces) of each mesh body."""
        bins: list = []
        for verts, faces in self.solids:
            lo, hi = [min(c) - 0.5 for c in zip(*verts)], [max(c) + 0.5 for c in zip(*verts)]
            for bin_ in bins:
                if all(any(lo[k] > h[k] or hi[k] < l[k] for k in range(3)) for l, h in bin_[2]):
                    break
            else:
                bin_ = ([], [], [])
                bins.append(bin_)
            n = len(bin_[0])
            bin_[0].extend(verts)
            bin_[1].extend([[n + i for i in f] for f in faces])
            bin_[2].append((lo, hi))
        return [(v, f) for v, f, _ in bins]

    def prism(self, loop, offset):
        """A flat or gently curved outline pushed by ``offset``."""
        n = len(loop)
        verts = [list(p) for p in loop] + [[p[0] + offset[0], p[1] + offset[1], p[2] + offset[2]] for p in loop]
        faces = [list(range(n))[::-1], [n + i for i in range(n)]] + [[i, (i + 1) % n, n + (i + 1) % n, n + i] for i in range(n)]
        self.add(verts, faces)

    def box(self, x0, x1, y0, y1, z0, z1):
        self.prism([(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0)], (0, 0, z1 - z0))

    def loft(self, sections, caps=True):
        """Closed rings of equal length joined in order, with flat ends."""
        n = len(sections[0])
        verts = [list(p) for s in sections for p in s]
        faces = []
        for k in range(len(sections) - 1):
            a, b = k * n, (k + 1) * n
            for i in range(n):
                j = (i + 1) % n
                faces += [[a + i, a + j, b + j], [a + i, b + j, b + i]]
        faces.append(list(range(n))[::-1])
        faces.append([(len(sections) - 1) * n + i for i in range(n)])
        self.add(verts, faces)

    def turned(self, centre, side, profile, segments=72):
        """A closed (radius, outward) outline turned about an axle parallel to x."""
        n = len(profile)
        verts, faces = [], []
        for k in range(segments):
            t = 2 * math.pi * k / segments
            verts += [[centre[0] + side * a, centre[1] + r * math.cos(t), centre[2] + r * math.sin(t)] for r, a in profile]
        for k in range(segments):
            a, b = k * n, ((k + 1) % segments) * n
            faces += [[a + i, a + (i + 1) % n, b + (i + 1) % n, b + i] for i in range(n)]
        self.add(verts, faces)


def mirrored(half, y):
    pts = half(y)
    ring = pts + [(-x, z) for x, z in pts[1:-1]][::-1]
    return [(x, y, z) for x, z in ring]


def surface_band(m, y0, y1, zlo, zhi, proud=4.0, deep=14.0, half=upper_half, step=60.0, rows=4):
    """A skin on both flanks between the heights ``zlo(y)`` and ``zhi(y)``, following the body surface."""
    count = max(1, int((y1 - y0) / step))
    ys = [y0 + (y1 - y0) * i / count for i in range(count + 1)]
    for s in (1, -1):
        sections = []
        for y in ys:
            a, b = zlo(y), max(zhi(y), zlo(y) + 2)
            zs = [a + (b - a) * j / rows for j in range(rows + 1)]
            outer = [(s * (side_x(y, z, half) + proud), y, z) for z in zs]
            sections.append(outer + [(x - s * deep, yy, z) for x, yy, z in outer[::-1]])
        m.loft(sections)


def side_strip(m, path, height, proud=3.0, deep=14.0, half=upper_half):
    """A band along the body; ``path`` is (y, z of the lower edge)."""
    surface_band(m, path[0][0], path[-1][0], lambda y: lerp(path, y), lambda y: lerp(path, y) + height, proud, deep, half, rows=max(1, int(height // 30)))


def top_strip(m, y0, y1, xa, xb, lift=10.0, t=14.0, steps=3):
    """A band lying on the bonnet, between x = xa and xb (each a function of y or a number)."""
    fa = xa if callable(xa) else (lambda y: xa)
    fb = xb if callable(xb) else (lambda y: xb)
    ys = [y0 + (y1 - y0) * i / steps for i in range(steps + 1)]

    def z(x, y):
        pts = upper_half(y)[-10:]
        for (p, q), (r, s) in zip(pts, pts[1:]):
            if r <= abs(x) <= p:
                return q + (s - q) * (p - abs(x)) / (p - r)
        return pts[0][1]

    for a, b in zip(ys, ys[1:]):
        m.prism([(fa(a), a, z(fa(a), a) + lift - t), (fb(a), a, z(fb(a), a) + lift - t), (fb(b), b, z(fb(b), b) + lift - t), (fa(b), b, z(fa(b), b) + lift - t)], (0, 0, t))


def body_parts(p):
    ys = stations(FRONT, REAR)
    p["Body shell"][1].loft([mirrored(upper_half, y) for y in ys])
    p["Lower body and wheel arches"][1].loft([mirrored(lower_half, y) for y in ys])
    p["Glasshouse"][1].loft([mirrored(glass_half, y) for y in stations(-780, 2270, 80)])
    # pillar and roof edge in body colour, from the scuttle over the roof to the tail
    rail = p["Roof rails and pillars"][1]
    for s in (1, -1):
        sections = []
        for y in stations(-760, 2270, 80):
            x, z = roof_edge(y)
            sections.append([(s * (x - 30), y, z - 14), (s * (x + 16), y, z - 14), (s * (x + 16), y, z + 6), (s * (x - 30), y, z + 6)])
        rail.loft(sections)
    surface_band(rail, 1330, 2262, lambda y: min(smooth(TOP, y) - 30, roof_edge(y)[1] - 25), lambda y: min(lerp([(1330, 1212), (1500, 1262), (1905, 1400), (2080, 1420), (2262, 1320)], y), roof_edge(y)[1] - 6),
                 proud=14, deep=36, half=glass_half, rows=6)    # painted rear quarter closing the side windows
    spoiler = p["Roof spoiler"][1]
    spoiler.loft([[(x, y, z), (x, y + 30, z - 6), (x, y + 30, z + 12), (x, y, z + 20)] for x, y, z in
                  ((-600, 2185, 1385), (-300, 2200, 1398), (0, 2205, 1402), (300, 2200, 1398), (600, 2185, 1385))])
    for x0 in (-560, 0, 560):
        spoiler.box(x0 - 30, x0 + 30, 2095, 2192, 1385, 1400)


def glazing_and_trim(p):
    black, chrome = p["Pillars, seals and shut lines"][1], p["Side blades"][1]
    side_strip(black, [(420, 1150), (475, 1500)], 1, proud=4, half=glass_half)
    for s in (1, -1):
        for y0, y1 in ((418, 478),):     # B pillar
            loop = [(s * (side_x(y, z, glass_half) + 4), y, z) for y, z in ((y0, 1150), (y1, 1150), (y1 + 25, 1515), (y0 + 25, 1515))]
            black.prism(loop, (-s * 30, 0, 0))
    side_strip(black, [(y, lerp(TOP, y) - 42) for y in (-720, -350, 0, 420, 900, 1500)], 16, proud=4)     # window seal
    for y0, z0, y1, z1 in ((-735, 570, -790, 1085), (425, 578, 455, 1130), (1150, 600, 1420, 1180)):       # door shut lines
        side_strip(black, [(y0, z0), ((y0 + y1) / 2 - 2, (z0 + z1) / 2), (y1, z1)], 1, proud=0, half=upper_half)
        for s in (1, -1):
            pts = [(y0 + (y1 - y0) * i / 6, z0 + (z1 - z0) * i / 6) for i in range(7)]
            for (ya, za), (yb, zb) in zip(pts, pts[1:]):
                black.prism([(s * (side_x(y, z) + 1.5), y, z) for y, z in ((ya, za), (ya + 7, za), (yb + 7, zb), (yb, zb))], (-s * 8, 0, 0))
    handles = p["Door handles"][1]
    side_strip(handles, [(-40, 985), (170, 992)], 36, proud=7, deep=20)
    side_strip(handles, [(1000, 1020), (1200, 1030)], 36, proud=7, deep=20)
    side_strip(chrome, [(-560, 500), (0, 505), (640, 512)], 22, proud=9, deep=20, half=lower_half)
    side_strip(black, [(-700, 440), (-500, 470), (0, 475), (600, 482), (760, 450)], 90, proud=4, deep=16, half=lower_half)
    for y0, y1, z0, z1 in ((1760, 1990, 1010, 1016), (1760, 1990, 1140, 1146), (1760, 1766, 1016, 1140), (1984, 1990, 1016, 1140)):    # charge flap, left side
        black.prism([(-(side_x(y, z) + 2), y, z) for y, z in ((y0, z0), (y1, z0), (y1, z1), (y0, z1))], (8, 0, 0))


def front_end(p):
    gloss, led, clad, chrome = p["Front glass and intakes"][1], p["Headlight blades"][1], p["Front splitter"][1], p["Front emblem plate"][1]
    y = FRONT
    gloss.prism([(x, y, z) for x, z in ((-430, 640), (430, 640), (500, 700), (470, 795), (-470, 795), (-500, 700))], (0, -4, 0))     # SmartZone panel
    for s in (1, -1):
        gloss.prism([(s * x, y, z) for x, z in ((505, 735), (720, 760), (728, 850), (540, 838))], (0, -3, 0))                        # lamp housing
        for z0, z1 in ((812, 832), (772, 790)):                                                                                       # split "hammer" blades
            led.prism([(s * x, y - 3, z) for x, z in ((535, z0), (712, z0 + 8), (712, z1 + 8), (535, z1))], (0, -1, 0))
        led.prism([(s * x, y - 3, z) for x, z in ((652, 800), (668, 800), (668, 820), (652, 820))], (0, -1, 0))
        top_strip(led, -2385, -2130, (lambda t, s=s: s * (lerp(HALF_W, t) - 250)), (lambda t, s=s: s * (lerp(HALF_W, t) - 222)), lift=12)
        gloss.prism([(s * x, y, z) for x, z in ((470, 340), (680, 370), (700, 610), (610, 590))], (0, -4, 0))                        # side air curtain
        chrome.prism([(s * x, y - 3, z) for x, z in ((618, 570), (634, 568), (682, 385), (666, 383))], (0, -1, 0))
    gloss.prism([(x, y, z) for x, z in ((-400, 330), (400, 330), (440, 540), (-440, 540))], (0, -4, 0))                              # lower intake
    for z in (390, 455):
        clad.box(-390, 390, y - 3.9, y - 2, z, z + 12)
    clad.prism([(x, y + 6, z) for x, z in ((-640, 262), (640, 262), (610, 318), (-610, 318))], (0, -10, 0))
    top_strip(gloss, -2350, -2275, -455, 455, lift=12, steps=2)                                                                       # front aero wing slot
    for s in (1, -1):
        top_strip(gloss, -2200, -820, s * 520, s * 527, lift=9, steps=12)                                                             # bonnet shut lines


def rear_end(p):
    gloss, red, clad = p["Rear light band"][1], p["Tail lights"][1], p["Rear diffuser"][1]
    y = REAR
    gloss.prism([(x, y, z) for x, z in ((-800, 975), (800, 975), (790, 1068), (-790, 1068))], (0, 2, 0))
    red.box(-775, 775, y + 2, y + 4, 1047, 1058)
    for s in (1, -1):
        for x0, x1, z0, z1 in ((450, 775, 990, 1001), (760, 775, 1001, 1047)):
            red.box(*sorted((s * x0, s * x1)), y + 2, y + 4, z0, z1)
    side_strip(gloss, [(2140, 1000), (2300, 985), (2438, 975)], 92, proud=2, deep=30)
    side_strip(red, [(2170, 1062), (2300, 1052), (2438, 1045)], 13, proud=4, deep=8)
    side_strip(red, [(2170, 1012), (2300, 1000), (2438, 992)], 11, proud=4, deep=8)
    for s in (1, -1):    # tailgate shut lines
        gloss.box(*sorted((s * 590, s * 597)), y - 4, y + 1.5, 800, 972)
    gloss.box(-597, 597, y - 4, y + 1.5, 793, 800)
    clad.prism([(x, y, z) for x, z in ((-290, 640), (290, 640), (330, 770), (-330, 770))], (0, 3, 0))                                # number plate recess
    clad.prism([(x, y, z) for x, z in ((-560, 425), (560, 425), (600, 560), (-600, 560))], (0, 2.5, 0))
    for s in (1, -1):
        red.box(*sorted((s * 430, s * 660)), y + 2.5, y + 4, 505, 527)
    w = p["Rear wiper"][1]
    w.prism([(x, 2392, z) for x, z in ((-40, 1150), (290, 1188), (288, 1204), (-40, 1180))], (0, 14, 0))


def wheels(p):
    for axle, width, label in ((FRONT_AXLE, 265.0, "front"), (REAR_AXLE, 295.0, "rear")):
        for s, hand in ((1, "right"), (-1, "left")):
            name = "%s %s" % (label, hand)
            x = s * (838.0 if label == "front" else 835.0)
            c, o = (x, axle, TYRE_R), width / 2          # o: outward offset of the tyre's outer face from the wheel centre plane
            tyre, barrel, alloy, black, caliper, disc = (p["%s %s" % (k, name)][1] for k in ("Tyre", "Wheel barrel", "Alloy face", "Wheel pockets", "Brake caliper", "Brake disc"))
            half = [(286, o - 18), (318, o - 2), (352, o), (376, o - 14), (TYRE_R, o - 34)]
            grooves = []
            for g in (0.42, 0.0, -0.42):
                a = g * o
                grooves += [(TYRE_R, a + 9), (TYRE_R - 8, a + 7), (TYRE_R - 8, a - 7), (TYRE_R, a - 9)]
            tyre.turned(c, s, half + grooves + [(r, -a) for r, a in half[::-1]])
            barrel.turned(c, s, [(262, -o + 20), (286, -o + 20), (286, o - 16), (262, o - 16)])
            alloy.turned(c, s, [(262, o - 15), (286, o - 15), (284, o - 4), (266, o - 8)])          # outer lip
            alloy.turned(c, s, [(8, o - 30), (66, o - 30), (60, o - 8), (8, o - 4)], 40)            # hub
            black.turned(c, s, [(8, o - 3), (34, o - 3), (32, o), (8, o + 1)], 40)                  # centre cap

            def at(r, deg, depth):
                t = math.radians(deg)
                return (x + s * depth, axle + r * math.cos(t), TYRE_R + r * math.sin(t))

            for k in range(5):
                a = 90 + 72 * k
                for side in (1, -1):       # each spoke is a pair of blades opening towards the rim
                    alloy.prism([at(62, a + side * 2, o - 24), at(266, a + side * 5, o - 22), at(266, a + side * 25, o - 22), at(62, a + side * 30, o - 24)], (s * 14, 0, 0))
                black.prism([at(90, a, o - 46), at(258, a - 7, o - 46), at(264, a, o - 46), at(258, a + 7, o - 46)], (s * 8, 0, 0))
                black.prism([at(105, a + 36, o - 46), at(255, a + 26, o - 46), at(262, a + 36, o - 46), at(255, a + 46, o - 46)], (s * 8, 0, 0))
            disc.turned(c, s, [(70, o - 82), (225, o - 82), (225, o - 56), (70, o - 56)], 64)
            arc = [130 + 10 * i for i in range(10)] if label == "front" else [-40 + 10 * i for i in range(10)]
            caliper.prism([at(150, a, o - 36) for a in arc] + [at(245, a, o - 36) for a in arc[::-1]], (s * 9, 0, 0))


def mirrors(p):
    shell, stem, glass = p["Door mirror caps"][1], p["Door mirror stems"][1], p["Door mirror glass"][1]
    for s in (1, -1):
        sections = []
        for x, y0, y1, z0, z1 in ((900, -690, -560, 1188, 1262), (935, -715, -545, 1178, 1290), (1010, -700, -550, 1182, 1292), (1045, -665, -560, 1196, 1280),
                                  (MIRRORS / 2, -630, -575, 1215, 1262)):
            sections.append([(s * x, y0 + 45, z0), (s * x, y1, z0 + 6), (s * x, y1, z1 - 6), (s * x, y0 + 50, z1), (s * x, y0, (z0 + z1) / 2 + 8)])
        shell.loft(sections)
        stem.prism([(s * 850, -660, 1140), (s * 850, -560, 1140), (s * 930, -580, 1185), (s * 930, -640, 1185)], (0, 0, 26))
        glass.box(*sorted((s * 925, s * 1038)), -551, -543, 1197, 1272)


PARTS = [("Body shell", "paint"), ("Lower body and wheel arches", "clad"), ("Glasshouse", "glass"), ("Roof rails and pillars", "paint"), ("Roof spoiler", "paint"),
         ("Pillars, seals and shut lines", "gloss"), ("Side blades", "chrome"), ("Door handles", "paint"), ("Front glass and intakes", "gloss"),
         ("Headlight blades", "led"), ("Front splitter", "clad"), ("Front emblem plate", "chrome"), ("Rear light band", "gloss"), ("Tail lights", "red"),
         ("Rear diffuser", "clad"), ("Rear wiper", "gloss"), ("Door mirror caps", "paint"), ("Door mirror stems", "gloss"), ("Door mirror glass", "glass")]
for _n in ("front right", "front left", "rear right", "rear left"):
    PARTS += [("%s %s" % (k, _n), m) for k, m in (("Tyre", "tyre"), ("Wheel barrel", "rimdark"), ("Alloy face", "rim"), ("Wheel pockets", "rimdark"),
                                                     ("Brake caliper", "gold"), ("Brake disc", "disc"))]


def polestar_3():
    b = Builder("Car - Polestar 3", "equipment")
    parts = {name: (mat, Mesh()) for name, mat in PARTS}
    for fn in (body_parts, glazing_and_trim, front_end, rear_end, wheels, mirrors):
        fn(parts)
    for key in dict.fromkeys(m for _, m in PARTS):
        b.material(*MATERIALS[key])
    for name, (mat, mesh) in parts.items():
        for i, (verts, faces) in enumerate(mesh.meshes()):
            label = name if not i else "%s %d" % (name, i + 1)
            oid = b.run("new_object", name=label, parent=b.root, category="detail")["object"]
            b.run("set_object", object=oid, material=MATERIALS[mat][0])
            b.run("create_mesh", object=oid, vertices=verts, faces=faces, body_name=label)
    return b.S


MODELS = {"car_polestar_3": (polestar_3, "equipment", ["car", "vehicle", "suv", "electric", "polestar", "entourage", "parking"],
                             "Polestar 3 electric SUV, 4900 x 1968 (2120 with mirrors) x 1614 mm, wheelbase 2985 mm")}
