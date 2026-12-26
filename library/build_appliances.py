"""Household appliance models for the library: fridge, washer, dryer, microwave and wall air conditioner.

Sizes are the net W x H x D published by Samsung for the model named in each description; the look follows the product photos (no logos or lettering).
Built with Modeller operations only, like ``build_models``. Width is along x, depth along y (the front faces -y), height along z, standing on z = 0.
These are real products, so their sizes are fixed (no Width/Height/Depth parameters): every part is an ordinary Modeller object that can be edited.
"""
from __future__ import annotations

from applications.SPADRA.modeller.session import Session

from .build_models import Builder

WHITE, OFFWHITE, BLACK, GLASS, DARK, GREY, CHROME, SILVER = "#F4F4F1", "#E3E3DF", "#0E0F11", "#1C232B", "#2B2E33", "#9A9EA3", "#C9CCD0", "#B9BCC0"
NAMES = {WHITE: "White enamel", OFFWHITE: "Off-white plastic", BLACK: "Black glass", GLASS: "Tinted door glass", DARK: "Dark plastic", GREY: "Grey plastic",
         CHROME: "Chrome", SILVER: "Silver enamel", "#F6F7F7": "White plastic", "#2E3136": "Gentle black steel (sides)", "#3B3E44": "Gentle black steel (doors)"}


class App(Builder):
    """All lengths are mm. ``out`` is how far a front part stands in front of the front plane y = -D/2 (negative = set back)."""

    def __init__(self, name: str, width: float, height: float, depth: float):
        super().__init__(name, "equipment")
        self.W, self.H, self.D = float(width), float(height), float(depth)
        self.colours: set[str] = set()
        self.proud = 0.0          # how far the foremost part (dial, handle, nozzle) stands in front of the front plates; keeps the overall depth at D

    def mat(self, colour: str) -> str:
        name = NAMES.get(colour, "Appliance finish " + colour[1:])
        if name not in self.colours:
            self.material(name, colour)
            self.colours.add(name)
        return name

    def _new(self, name: str, colour: str, position=(0, 0, 0), rotation=(0, 0, 0)) -> str:
        oid = self.run("new_object", name=name, parent=self.root, category="detail", position=list(position), rotation=list(rotation))["object"]
        self.run("set_object", object=oid, material=self.mat(colour))
        return oid

    def block(self, name: str, colour: str, w: float, d: float, h: float, *, x: float = 0, y: float = 0, z: float = 0, r: float = 0, array: dict | None = None) -> str:
        """A box centred on (x, y) standing on z; ``r`` rounds its edges; ``array`` = {counts, spacing} repeats it on a grid."""
        oid = self._new(name, colour, (x, y, z))
        bid = self.run("create_primitive", kind="box", object=oid, args={"width": w, "depth": d, "height": h}, body_name=name)["body"]
        if r:
            self.mod(bid, "fillet", radius=r, segments=4)
        if array:
            self.mod(bid, "array_grid", **array)
        return bid

    def face(self, name: str, colour: str, w: float, h: float, *, x: float = 0, z: float = 0, t: float = 2, out: float = 0, r: float = 0, array: dict | None = None) -> str:
        """A plate on the front: its outer face is ``out`` mm in front of the front plane."""
        return self.block(name, colour, w, t, h, x=x, y=-(self.D / 2 - self.proud + out - t / 2), z=z, r=r, array=array)

    def disc(self, name: str, colour: str, radius: float, *, x: float = 0, z: float = 0, back: float = 0, t: float = 4, segments: int = 72, r: float = 0) -> str:
        """A cylinder facing the front: centre at (x, z), from ``back`` mm in front of the front plane, ``t`` mm thick."""
        oid = self._new(name, colour, (x, -(self.D / 2 - self.proud + back), z), (90, 0, 0))     # turned so its axis points out of the front
        bid = self.run("create_primitive", kind="cylinder", object=oid, args={"radius": radius, "height": t, "segments": segments, "height_segments": 1}, body_name=name)["body"]
        if r:
            self.mod(bid, "fillet", radius=r, segments=3)
        return bid

    def ring(self, name: str, colour: str, section: list, *, x: float = 0, z: float = 0, back: float = 0) -> str:
        """A turned ring facing the front: ``section`` is (radius, forward) points in mm, revolved about the ring's own axis."""
        oid = self._new(name, colour, (x, -(self.D / 2 + back), z), (90, 0, 0))
        profile = {"plane": "xz", "outer": [[float(a), float(b)] for a, b in section], "holes": []}
        bid = self.run("create_profile_body", object=oid, profile=profile, body_name=name)["body"]
        self.mod(bid, "revolve", angle=360.0, segments=72, axis_point=[0, 0, 0], axis_dir=[0, 0, 1])
        return bid

    def prism(self, name: str, colour: str, section: list, length: float, *, x: float = 0) -> str:
        """A (y, z) side section pushed out along +x from ``x``."""
        oid = self._new(name, colour, (x, 0, 0))
        bid = self.run("create_profile_body", object=oid, profile={"plane": "yz", "outer": [[float(a), float(b)] for a, b in section], "holes": []}, body_name=name)["body"]
        self.mod(bid, "extrude", distance=length)
        return bid

    def digits(self, name: str, text: str, colour: str, x0: float, z0: float, h: float, *, out: float) -> None:
        """Seven-segment read-out as one mesh of small bars; (x0, z0) is the lower left corner."""
        segs = {"0": "abcdef", "1": "bc", "2": "abged", "4": "fgbc"}
        w, s = h * 0.5, max(1.2, h * 0.1)
        verts: list[list[float]] = []
        faces: list[list[int]] = []
        front = -(self.D / 2 - self.proud + out)

        def bar(cx: float, z: float, bw: float, bh: float) -> None:
            n = len(verts)
            for y in (front, front + 1):
                verts.extend([[cx - bw / 2, y, z], [cx + bw / 2, y, z], [cx + bw / 2, y, z + bh], [cx - bw / 2, y, z + bh]])
            faces.extend([[n + i for i in f] for f in ((0, 1, 2, 3), (5, 4, 7, 6), (4, 0, 3, 7), (1, 5, 6, 2), (3, 2, 6, 7), (4, 5, 1, 0))])

        x = x0
        for ch in text:
            if ch == ":":
                for f in (0.25, 0.65):
                    bar(x + s, z0 + h * f, s, s)
                x += s * 4
                continue
            box = {"a": (w / 2, h - s, w - s - 0.6, s), "g": (w / 2, (h - s) / 2, w - s - 0.6, s), "d": (w / 2, 0, w - s - 0.6, s),
                   "f": (0, h / 2, s, h / 2 - s), "b": (w, h / 2, s, h / 2 - s), "e": (0, s / 2, s, h / 2 - s), "c": (w, s / 2, s, h / 2 - s)}
            for k in segs[ch]:
                cx, z, bw, bh = box[k]
                bar(x + cx, z0 + z, bw, bh)
            x += w + h * 0.28
        oid = self._new(name, colour)
        self.run("create_mesh", object=oid, vertices=verts, faces=faces, body_name=name)


def _laundry(b: App) -> None:
    """Cabinet, lid seam and feet shared by washer and dryer. The front plane is y = -Depth/2; the porthole stands proud inside the published depth."""
    b.block("Cabinet", WHITE, b.W, b.D - 40, b.H - 20, y=20, z=14, r=10)
    b.block("Top lid", OFFWHITE, b.W - 6, b.D - 48, 6, y=20, z=b.H - 6)
    b.block("Plinth", OFFWHITE, b.W - 24, b.D - 80, 10, y=20, z=8)
    for i, (sx, sy) in enumerate(((-1, -1), (1, -1), (-1, 1), (1, 1))):
        b.block("Foot %d" % (i + 1), GREY, 42, 42, 14, x=sx * (b.W / 2 - 55), y=-(b.D / 2 - 100) if sy < 0 else b.D / 2 - 70)


FRONT = 40          # the cabinet face of washer and dryer is 40 mm behind the front plane: the door, knob and drawer use that space


def washer() -> Session:
    b = App("Washer - Samsung WW10DB7U34GW 10kg", 600, 850, 595)
    _laundry(b)
    face = -FRONT
    b.face("Control fascia", WHITE, b.W - 4, 112, z=b.H - 122, t=16, out=face + 14, r=4)
    b.face("Fascia seam", GREY, b.W - 6, 5, z=b.H - 128, t=4, out=face + 6)
    b.face("Detergent drawer", OFFWHITE, 0.36 * b.W, 66, x=-(0.30 * b.W), z=b.H - 118, t=8, out=face + 19, r=3)
    b.face("Drawer grip", GREY, 0.23 * b.W, 14, x=-(0.32 * b.W), z=b.H - 110, t=3, out=face + 20.5)
    b.face("Drawer split", GREY, 0.36 * b.W, 2, x=-(0.30 * b.W), z=b.H - 50, t=2, out=face + 15)
    b.disc("Dial bezel", GREY, 31, x=0, z=b.H - 55, back=face + 14, t=4)
    b.disc("Dial", CHROME, 27, z=b.H - 55, back=face + 18, t=22, r=3)
    b.face("Display glass", BLACK, 0.33 * b.W, 58, x=0.27 * b.W, z=b.H - 84, t=3, out=face + 16, r=1)
    b.digits("Read-out", "1:40", "#DDEBFF", 172, b.H - 62, 18, out=face + 17)
    b.face("Touch keys", GREY, 7, 3, x=115, z=b.H - 76, t=1, out=face + 17, array={"counts": [4, 1, 1], "spacing": [34, 1, 1]})
    z = 0.54 * b.H
    b.ring("Door surround", BLACK, [(168, 0), (250, 0), (249, 12), (240, 24), (222, 31), (196, 32), (178, 27), (170, 16)], z=z, back=face - 2)
    b.ring("Door trim", CHROME, [(163, 0), (171, 0), (171, 24), (167, 27), (163, 24)], z=z, back=face)
    b.disc("Drum shadow", "#08090A", 170, z=z, back=face, t=3)
    b.disc("Drum back", DARK, 118, z=z, back=face + 3, t=2)
    for i, (dx, dz) in enumerate(((0, 72), (-62, -36), (62, -36))):
        b.disc("Drum lifter %d" % (i + 1), "#3A3F46", 27, x=dx, z=z + dz, back=face + 5, t=3, segments=32)
    b.disc("Drum hub", "#454B53", 24, z=z, back=face + 5, t=5)
    b.ring("Door glass", GLASS, [(121, 8), (163, 8), (163, 14), (150, 24), (134, 29), (121, 30), (121, 27), (134, 26), (148, 21), (159, 13), (121, 11)], z=z, back=face)
    b.face("Filter flap", GREY, 152, 122, x=0.29 * b.W, z=38, t=2, out=face + 0.5, r=0.5)
    b.face("Filter flap face", WHITE, 148, 118, x=0.29 * b.W, z=40, t=3, out=face + 1.5, r=1)
    return b.S


def dryer() -> Session:
    b = App("Dryer - Samsung DV90BB7440GE 9kg", 600, 850, 600)
    _laundry(b)
    face = -FRONT
    b.face("Control fascia", BLACK, b.W - 4, 110, z=b.H - 120, t=16, out=face + 14, r=4)
    b.face("Water tank drawer", "#17191C", 0.36 * b.W, 24, x=-(0.30 * b.W), z=b.H - 116, t=6, out=face + 18, r=2)
    b.face("Drawer grip", GREY, 0.20 * b.W, 6, x=-(0.34 * b.W), z=b.H - 100, t=2, out=face + 19)
    b.disc("Dial bezel", DARK, 31, z=b.H - 55, back=face + 14, t=4)
    b.disc("Dial", CHROME, 27, z=b.H - 55, back=face + 18, t=22, r=3)
    b.face("Display", "#1A2029", 0.30 * b.W, 46, x=0.27 * b.W, z=b.H - 78, t=2, out=face + 15)
    b.digits("Read-out", "2:10", "#DDEBFF", 160, b.H - 62, 17, out=face + 16)
    b.face("Touch keys", GREY, 7, 3, x=112, z=b.H - 74, t=1, out=face + 16, array={"counts": [4, 1, 1], "spacing": [34, 1, 1]})
    z = 0.54 * b.H
    b.ring("Door surround", BLACK, [(166, 0), (250, 0), (249, 12), (240, 23), (224, 30), (180, 31), (168, 22)], z=z, back=face - 2)
    b.disc("Drum shadow", "#0A0B0D", 168, z=z, back=face, t=3)
    b.disc("Drum back", "#202329", 132, z=z, back=face + 3, t=2)
    for n, (radius, count) in enumerate(((34, 10), (58, 16), (82, 22), (106, 28)), 1):     # perforated back plate seen through the glass
        hole = b.disc("Drum holes ring %d" % n, "#05060A", 5, x=radius, z=z, back=face + 5, t=1, segments=8)
        b.mod(hole, "array_radial", count=count, angle=360.0, axis="z", centre=[-radius, 0, 0])
    b.disc("Drum hub", CHROME, 17, z=z, back=face + 5, t=6)
    b.ring("Door glass rim", "#2A3038", [(150, 20), (166, 16), (168, 22), (152, 27)], z=z, back=face)
    b.face("Heat exchanger flap seam", GREY, 0.45 * b.W, 150, x=-(0.23 * b.W), z=34, t=2, out=face + 0.5)
    b.face("Heat exchanger flap", WHITE, 0.45 * b.W - 4, 146, x=-(0.23 * b.W), z=36, t=3, out=face + 1.5, r=1)
    b.face("Vent slots", DARK, 0.33 * b.W, 7, x=0.24 * b.W, z=44, t=2, out=face + 0.8, array={"counts": [1, 1, 7], "spacing": [1, 1, 20]})
    return b.S


def fridge() -> Session:
    b = App("Fridge - Samsung RF48A4010B4 French door", 833, 1793, 740)
    body, door, seam = "#2E3136", "#3B3E44", "#08090A"
    b.proud = 9
    b.block("Cabinet", body, b.W, b.D - 78, b.H - 58, y=39, z=30, r=8)
    b.block("Gasket", seam, b.W - 16, 14, b.H - 74, y=-(b.D/2 - 72), z=40)
    split, doorw = 0.462 * b.H, (b.W - 5) / 2          # height of the gap between upper and lower doors; width of one door
    for side, sign in (("left", -1), ("right", 1)):
        x = sign * (doorw + 5) / 2
        b.face("Upper door " + side, door, doorw, b.H - split - 34, x=x, z=split + 16, t=66, r=7)
        b.face("Lower door " + side, door, doorw, split - 66, x=x, z=42, t=66, r=7)
        b.face("Upper grip recess " + side, seam, doorw - 24, 20, x=x, z=split - 2, t=20, out=-22)
        b.face("Lower grip lip " + side, "#55595F", doorw - 16, 5, x=x, z=split - 26, t=10, out=-4)
        b.block("Hinge cover " + side, body, 74, 110, 28, x=sign * (b.W / 2 - 48), y=-(b.D/2 - 95), z=b.H - 28, r=4)
        b.block("Toe roller " + side, GREY, 48, 60, 30, x=sign * (b.W / 2 - 60), y=-(b.D/2 - 120), r=5)
        b.block("Rear foot " + side, DARK, 48, 60, 30, x=sign * (b.W / 2 - 60), y=b.D/2 - 80)
    x = -(0.22 * b.W)
    b.face("Dispenser bezel", "#15171A", 142, 232, x=x, z=0.633 * b.H, t=4, out=2, r=1.5)
    b.face("Dispenser display", BLACK, 128, 42, x=x, z=0.633 * b.H + 180, t=2, out=2.8)
    b.face("Dispenser cavity", "#050506", 114, 148, x=x, z=0.633 * b.H + 18, t=2, out=2.8)
    b.face("Water lever", GREY, 46, 72, x=x, z=0.633 * b.H + 56, t=6, out=6, r=2)
    b.face("Nozzle", CHROME, 26, 16, x=x, z=0.633 * b.H + 148, t=14, out=9, r=2)
    b.face("Drip tray", "#6B7077", 112, 10, x=x, z=0.633 * b.H + 8, t=14, out=9)
    b.face("Control strip", BLACK, 42, 262, x=0.11 * b.W, z=0.765 * b.H, t=3, out=1.2, r=1)
    for i in range(6):
        b.face("Control icon %d" % (i + 1), "#CFE4FF", 14, 5, x=0.11 * b.W, z=0.765 * b.H + 28 + i * 38, t=1, out=1.8)
    b.face("Badge", GREY, 96, 9, x=0.36 * b.W, z=b.H - 62, t=1, out=0.6)
    return b.S


def microwave() -> Session:
    b = App("Microwave - Samsung MS23K3515AS 23L", 489, 275, 374)
    b.proud = 19
    b.block("Cabinet", SILVER, b.W, b.D - 53, b.H - 10, y=26.5, z=10, r=7)
    for i, (x, y) in enumerate(((-204.5, -127), (204.5, -127), (-204.5, 142), (204.5, 142))):
        b.block("Foot %d" % (i + 1), DARK, 32, 32, 10, x=x, y=y)
    b.face("Front frame", SILVER, b.W, b.H - 12, z=12, t=30, out=-6, r=6)
    b.face("Door glass", BLACK, 0.775 * b.W, b.H - 34, x=-(0.105 * b.W), z=24, t=8, out=-2, r=2)
    b.face("Window mesh", "#1D2126", 0.54 * b.W, b.H - 110, x=-(0.16 * b.W), z=66, t=1, out=-1.6)
    b.face("Door handle", "#1A1B1E", 20, b.H - 34, x=0.256 * b.W, z=24, t=14, out=8, r=5)
    b.face("Control panel", BLACK, 0.205 * b.W, b.H - 34, x=0.388 * b.W, z=24, t=8, out=-2, r=1.5)
    b.digits("Read-out", "12:00", "#4FE3E0", 162, b.H - 66, 17, out=-1.2)
    b.face("Keys", "#AEB4BA", 24, 5, x=0.388 * b.W - 22, z=b.H - 167, t=1, out=-1.4, array={"counts": [2, 1, 4], "spacing": [44, 1, 25]})
    b.disc("Dial bezel", CHROME, 27, x=0.388 * b.W, z=77, back=-3, t=3)
    b.disc("Dial", DARK, 22, x=0.388 * b.W, z=77, back=0, t=18, r=3)
    b.disc("Dial marker", CHROME, 2.5, x=0.388 * b.W, z=92, back=18, t=1, segments=16)
    b.face("Stop key", "#8E2B2B", 34, 14, x=0.388 * b.W - 22, z=34, t=4, out=0, r=1.5)
    b.face("Start key", "#4A4F55", 34, 14, x=0.388 * b.W + 22, z=34, t=4, out=0, r=1.5)
    b.face("Badge", GREY, 58, 8, x=-(0.10 * b.W), z=42, t=1, out=-1.4)
    b.block("Side vents", DARK, 1, 4, 70, x=-(b.W / 2 - 0.3), y=-(b.D / 2 - 150), z=100,
            array={"counts": [1, 12, 1], "spacing": [1, 11, 1]})
    return b.S


def air_conditioner() -> Session:
    b = App("Air conditioner - Samsung WindFree wall unit", 889, 299, 215)
    # side section (y towards the back, z up): flat back, rounded top edge, bowed front, sloping underside with the outlet
    section = [(107.5, 0.0), (107.5, 299.0), (-52.0, 299.0), (-76.0, 294.0), (-92.0, 282.0), (-101.0, 262.0), (-106.0, 210.0), (-107.5, 150.0), (-106.0, 100.0),
               (-100.0, 74.0), (-84.0, 52.0), (-48.0, 24.0), (-10.0, 6.0), (30.0, 0.0)]
    b.prism("Casing", "#F6F7F7", section, b.W - 16, x=-(b.W - 16) / 2)
    for side, x in (("left", -b.W / 2), ("right", b.W / 2 - 8)):
        b.prism("End cap " + side, OFFWHITE, [(y * 0.99, 2 + z * 0.985) for y, z in section], 8, x=x)

    def front(z: float) -> float:
        """y of the bowed front face at height z (read from the side section)."""
        pts = sorted((pz, py) for py, pz in section if py < -20)
        for (z0, y0), (z1, y1) in zip(pts, pts[1:]):
            if z0 <= z <= z1:
                return y0 + (y1 - y0) * (z - z0) / (z1 - z0)
        return pts[-1][1]

    # WindFree micro-hole panel: a readable subset of the thousands of holes, in staggered rows that follow the curve
    for k in range(15):
        z = 104 + k * 10
        b.block("Micro holes row %d" % (k + 1), "#A7ADB2", 3, 1.2, 3, x=-(b.W / 2 - 45) + (k % 2) * 5, y=front(z + 1.5) - 0.3, z=z,
                array={"counts": [80, 1, 1], "spacing": [(b.W - 95) / 80, 1, 1]})
    seam = 0.31 * b.H
    b.block("Panel seam", "#C9CDD0", b.W - 18, 1.2, 2.5, y=front(seam) - 0.4, z=seam)
    b.block("Air outlet", "#2A2D31", b.W - 90, 40, 4, y=-72, z=33)
    b.block("Air blade", "#EDEFF0", b.W - 100, 50, 5, y=-66, z=25, r=2)
    b.block("Top intake", "#8F959A", b.W - 80, 5, 1.5, y=-40, z=b.H - 1.5, array={"counts": [1, 11, 1], "spacing": [1, 11, 1]})
    badge = 0.86 * b.H
    b.block("Badge", GREY, 72, 1.2, 9, x=-(b.W / 2 - 80), y=front(badge) - 0.8, z=badge)
    b.block("Mode mark", GREY, 62, 1.2, 7, x=b.W / 2 - 85, y=front(badge) - 0.8, z=badge)
    return b.S


MODELS = {
    "appliance_fridge": (fridge, "equipment", ["appliance", "kitchen", "fridge", "refrigerator", "french door", "samsung"],
                         "Samsung RF48A4010B4/TC French door fridge-freezer, 833 x 1793 x 740 mm, gentle black: four doors, water dispenser, control strip."),
    "appliance_washer": (washer, "equipment", ["appliance", "laundry", "washer", "washing machine", "samsung"],
                         "Samsung WW10DB7U34GWTC 10 kg front-load washer, 600 x 850 x 595 mm, white: porthole door, dial, display, detergent drawer."),
    "appliance_dryer": (dryer, "equipment", ["appliance", "laundry", "dryer", "samsung"],
                        "Samsung DV90BB7440GETC 9 kg dryer, 600 x 850 x 600 mm, white with black fascia: porthole door, perforated drum, vent slots."),
    "appliance_microwave": (microwave, "equipment", ["appliance", "kitchen", "microwave", "oven", "samsung"],
                            "Samsung MS23K3515AS/TC 23 L solo microwave, 489 x 275 x 374 mm, silver with black door, handle, read-out, keys and dial."),
    "appliance_air_conditioner": (air_conditioner, "equipment", ["appliance", "hvac", "air conditioner", "split", "windfree", "samsung"],
                                  "Samsung WindFree wall-mounted indoor unit (AR12TXCAAWK size, 889 x 299 x 215 mm). Stands on z = 0: raise it to 1.8 m or more on the wall."),
}
