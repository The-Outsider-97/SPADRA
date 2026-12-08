"""Builds the 7 parametric models of the library with Modeller itself: 3 door panels, 2 door handles, 2 window handles.

Everything is made with Modeller operations (parameters with formulas, primitives, profile bodies made from Profiler regions, modifiers whose arguments are
formulas), so changing a parameter in Modeller rebuilds the model. Parts are built upright and positioned with *reflection* modifiers (a reflection about x=0 and
then about x=d/2 moves a body by d, and d can be a formula). Parts never share an edge (a joint gap, or a plane contact between parts of different size), so each
model is a set of closed solids that SPADRA can import as a panel.

Door panels follow SPADRA's panel frame: width along x, thickness along y, height along z, standing on z = 0 (SPADRA centres the asset when it imports it).
Handles stand on the door face (z = 0) and point out along +z.
"""
from __future__ import annotations

from typing import Any

from applications.SPADRA.modeller.model import Model
from applications.SPADRA.modeller.session import Session

from . import build_profiles as BP

TIMBER, PAINT, STEEL, GLASS, BRASS = "#B07A45", "#EDEBE4", "#8E959C", "#9CC9DE", "#B08D3C"


class Builder:
    def __init__(self, name: str, category: str):
        self.S = Session(Model(name, "mm"))
        self.name = name
        self.root = self.run("new_object", name=name, category=category)["object"]

    def run(self, op: str, **a: Any) -> dict:
        return self.S.run(op, a)["result"]

    def param(self, name: str, value: Any, ptype: str = "length", desc: str = "", group: str = "", lo: float | None = None, hi: float | None = None) -> None:
        kw: dict[str, Any] = {"name": name, "type": ptype, "description": desc, "group": group}
        if isinstance(value, str):
            kw["expression"] = value
        else:
            kw["value"] = value
            if lo is not None:
                kw["min"] = lo
            if hi is not None:
                kw["max"] = hi
        self.run("define_param", **kw)

    def material(self, name: str, colour: str) -> None:
        self.run("define_material", name=name, colour=colour)

    def mod(self, bid: str, kind: str, **args: Any) -> None:
        self.run("add_modifier", body=bid, kind=kind, args=args)

    def shift(self, bid: str, axis: str, distance: str, negative: bool = False) -> None:
        """Move a body by a formula. Reflection planes must be at a non-negative offset, so a move towards -x/-y/-z reflects about d/2 first and then about 0."""
        if distance.strip() in ("0", "0 mm"):
            return
        first, second = ("0 mm", "(%s)/2" % distance) if not negative else ("(%s)/2" % distance, "0 mm")
        self.mod(bid, "reflection", axis=axis, offset=first)
        self.mod(bid, "reflection", axis=axis, offset=second)

    def part(self, name: str, material: str, kind: str, args: dict, *, x: str = "0", y: str = "0", z: str = "0", xneg: bool = False, yneg: bool = False, count: str | None = None,
             pitch: tuple[str, str, str] = ("0", "0", "0")) -> str:
        """A part: a primitive standing on z=0 and centred on x and y, moved by formulas, optionally repeated ``count`` times by ``pitch``."""
        oid = self.run("new_object", name=name, parent=self.root, category="detail")["object"]
        self.run("set_object", object=oid, material=material)
        bid = self.run("create_primitive", kind=kind, object=oid, args=args, body_name=name)["body"]
        for axis, d, neg in (("x", x, xneg), ("y", y, yneg), ("z", z, False)):
            self.shift(bid, axis, d, neg)
        if count:
            self.mod(bid, "array_linear", count=count, offset=[0 if c == "0" else c for c in pitch])
        return bid

    def box(self, name: str, material: str, w: str, d: str, h: str, **kw: Any) -> str:
        return self.part(name, material, "box", {"width": w, "depth": d, "height": h}, **kw)

    def profile_part(self, name: str, material: str, stem: str, *, extrude: str | None = None, revolve: bool = False, plane: str = "xy", offset: tuple[float, float] = (0, 0)) -> str:
        """A body made from a Profiler region: the profile is built (and checked) by Profiler, then handed over exactly as Profiler's Send to Modeller does."""
        from applications.SPADRA.modeller import interop as IP
        PS = BP.build(stem)
        check = PS.run("check", {"purpose": "revolve" if revolve else "extrude"})["result"]
        if not check["suitable"]:
            raise RuntimeError("%s: Check Profile found a problem: %s" % (stem, check["issues"]))
        prof = IP.profile_from_sketch(PS.sk, "mm", plane=plane)
        p = prof["profile"]
        if offset != (0, 0):
            p["outer"] = [[x + offset[0], y + offset[1]] for x, y in p["outer"]]
        oid = self.run("new_object", name=name, parent=self.root, category="detail")["object"]
        self.run("set_object", object=oid, material=material)
        out = self.run("create_from_profiler", kind="revolve" if revolve else "extrude", profile=p, source=prof["source"], name=name) if False else None
        bid = self.run("create_profile_body", object=oid, profile=p, body_name=name)["body"]
        self.S.model.object(oid)["meta"]["profile_source"] = dict(prof["source"], kind="revolve" if revolve else "extrude", file="profiles/%s.sdrw" % stem)
        if revolve:
            self.mod(bid, "revolve", angle=360.0, segments=48, axis_point=[0, 0, 0], axis_dir=[0, 0, 1])
        else:
            self.mod(bid, "extrude", distance=extrude)
        return bid


def _door_params(b: Builder, width: int = 900, height: int = 2100, thickness: int = 44) -> None:
    b.param("Width", width, desc="Width of the leaf", group="Size", lo=400, hi=2400)
    b.param("Height", height, desc="Height of the leaf", group="Size", lo=1200, hi=3200)
    b.param("Thickness", thickness, desc="Thickness of the leaf", group="Size", lo=30, hi=80)


def plank_door() -> Session:
    b = Builder("Door panel - plank", "envelope")
    b.material("oak", "#9C6B3A")
    b.material("ledge", "#7B5330")
    _door_params(b, thickness=40)
    b.param("BoardW", 120, desc="Target width of a board", group="Boards", lo=60, hi=300)
    b.param("Gap", 3, desc="Joint between boards", group="Boards", lo=1, hi=10)
    b.param("Boards", "round((Width + Gap) / (BoardW + Gap))", "integer", "Number of boards across the leaf", "Boards")
    b.param("BoardWA", "(Width - (Boards - 1) * Gap) / Boards", desc="Actual board width: the boards always fill the leaf exactly", group="Boards")
    b.param("LedgeH", 120, desc="Height of a ledge on the back", group="Ledges", lo=40, hi=250)
    b.param("LedgeT", 22, desc="Thickness of a ledge", group="Ledges", lo=10, hi=50)
    b.param("LedgeEdge", 200, desc="Distance from the leaf's top and bottom edges to the outer ledges", group="Ledges", lo=50, hi=600)
    b.param("LedgeStep", "(Height - 2 * LedgeEdge - LedgeH) / 2", desc="Spacing of the three ledges", group="Ledges")
    b.param("LedgeW", "Width - 2 * 30 mm", desc="Length of a ledge: short of the leaf edges by 30 mm", group="Ledges")
    b.box("Boards", "oak", "BoardWA", "Thickness", "Height", x="(Width - BoardWA)/2", xneg=True, count="Boards", pitch=("BoardWA + Gap", "0", "0"))
    b.box("Ledges", "ledge", "LedgeW", "LedgeT", "LedgeH", y="(Thickness + LedgeT)/2", z="LedgeEdge", count="3", pitch=("0", "0", "LedgeStep"))
    return b.S


def panelled_door() -> Session:
    b = Builder("Door panel - four panel", "envelope")
    b.material("painted timber", "#E6E2D8")
    b.material("panel", "#D8D3C6")
    _door_params(b)
    b.param("StileW", 110, desc="Width of the two stiles", group="Frame", lo=60, hi=200)
    b.param("TopRailH", 110, desc="Height of the top rail", group="Frame", lo=60, hi=250)
    b.param("MidRailH", 150, desc="Height of the lock rail", group="Frame", lo=60, hi=300)
    b.param("BottomRailH", 230, desc="Height of the bottom rail", group="Frame", lo=80, hi=400)
    b.param("MuntinW", 110, desc="Width of the centre muntin", group="Frame", lo=40, hi=250)
    b.param("Joint", 1, desc="Open joint between the parts of the frame", group="Frame", lo=0.5, hi=5)
    b.param("PanelT", 16, desc="Thickness of a panel (thinner than the frame, so it sits recessed)", group="Panels", lo=6, hi=40)
    b.param("LowerFrac", 0.42, "number", "Share of the free height taken by the lower panels", "Panels", lo=0.2, hi=0.7)
    b.param("Inner", "Width - 2 * StileW", desc="Clear width between the stiles", group="Derived")
    b.param("PanelW", "(Inner - MuntinW - 4 * Joint) / 2", desc="Width of one panel (and of one half of the lock rail)", group="Derived")
    b.param("Free", "Height - BottomRailH - MidRailH - TopRailH - 4 * Joint", desc="Height left for the panels", group="Derived")
    b.param("LowerH", "Free * LowerFrac", desc="Height of the lower panels", group="Derived")
    b.param("UpperH", "Free - LowerH", desc="Height of the upper panels", group="Derived")
    b.param("Pitch", "PanelW + MuntinW + 2 * Joint", desc="Distance between the centres of the left and right panels", group="Derived")
    b.param("LowerZ", "BottomRailH + Joint", desc="Height of the underside of the lower panels", group="Derived")
    b.param("MidZ", "LowerZ + LowerH + Joint", desc="Height of the underside of the lock rail", group="Derived")
    b.param("UpperZ", "MidZ + MidRailH + Joint", desc="Height of the underside of the upper panels", group="Derived")
    b.box("Stiles", "painted timber", "StileW", "Thickness", "Height", x="(Width - StileW)/2", xneg=True, count="2", pitch=("Width - StileW", "0", "0"))
    b.box("Top rail", "painted timber", "Inner - 2 * Joint", "Thickness", "TopRailH", z="Height - TopRailH")
    b.box("Bottom rail", "painted timber", "Inner - 2 * Joint", "Thickness", "BottomRailH")
    b.box("Muntin", "painted timber", "MuntinW", "Thickness", "UpperZ + UpperH - LowerZ", z="LowerZ")
    b.box("Lock rail", "painted timber", "PanelW", "Thickness", "MidRailH", x="Pitch/2", xneg=True, z="MidZ", count="2", pitch=("Pitch", "0", "0"))
    b.box("Lower panels", "panel", "PanelW", "PanelT", "LowerH", x="Pitch/2", xneg=True, z="LowerZ", count="2", pitch=("Pitch", "0", "0"))
    b.box("Upper panels", "panel", "PanelW", "PanelT", "UpperH", x="Pitch/2", xneg=True, z="UpperZ", count="2", pitch=("Pitch", "0", "0"))
    return b.S


def glazed_door() -> Session:
    b = Builder("Door panel - glazed", "envelope")
    b.material("timber", "#B07A45")
    b.material("glass", GLASS)
    _door_params(b)
    b.param("StileW", 100, desc="Width of the two stiles", group="Frame", lo=60, hi=200)
    b.param("TopRailH", 100, desc="Height of the top rail", group="Frame", lo=60, hi=250)
    b.param("BottomRailH", 260, desc="Height of the bottom rail", group="Frame", lo=80, hi=500)
    b.param("Joint", 1, desc="Open joint between the parts of the frame", group="Frame", lo=0.5, hi=5)
    b.param("GlassT", 6, desc="Glass thickness", group="Glazing", lo=3, hi=30)
    b.param("Rows", 3, "integer", "Panes of glass one above the other", "Glazing", lo=1, hi=8)
    b.param("BarW", 28, desc="Height of a glazing bar", group="Glazing", lo=12, hi=80)
    b.param("BarT", 26, desc="Thickness of a glazing bar", group="Glazing", lo=10, hi=60)
    b.param("Opening", "Height - TopRailH - BottomRailH - 2 * Joint", desc="Height of the glazed opening", group="Derived")
    b.param("PaneH", "(Opening - (Rows - 1) * (BarW + 2 * Joint)) / Rows", desc="Height of one pane of glass", group="Derived")
    b.param("PaneW", "Width - 2 * StileW - 2 * Joint", desc="Width of the glass", group="Derived")
    b.param("Step", "PaneH + BarW + 2 * Joint", desc="Distance from one pane to the next", group="Derived")
    b.param("Z0", "BottomRailH + Joint", desc="Height of the underside of the glazed opening", group="Derived")
    b.box("Stiles", "timber", "StileW", "Thickness", "Height", x="(Width - StileW)/2", xneg=True, count="2", pitch=("Width - StileW", "0", "0"))
    b.box("Top rail", "timber", "PaneW", "Thickness", "TopRailH", z="Height - TopRailH")
    b.box("Bottom rail", "timber", "PaneW", "Thickness", "BottomRailH")
    b.box("Glazing", "glass", "PaneW", "GlassT", "PaneH", z="Z0", count="Rows", pitch=("0", "0", "Step"))
    b.box("Glazing bars", "timber", "PaneW", "BarT", "BarW", z="Z0 + PaneH + Joint", count="max(Rows - 1, 1)", pitch=("0", "0", "Step"))
    return b.S


def lever_handle() -> Session:
    b = Builder("Door handle - lever", "detail")
    b.material("brass", BRASS)
    b.material("satin steel", STEEL)
    b.param("RoseD", 54, desc="Diameter of the rose on the door", group="Rose", lo=30, hi=90)
    b.param("RoseT", 8, desc="Thickness of the rose", group="Rose", lo=3, hi=25)
    b.param("NeckD", 18, desc="Diameter of the neck", group="Lever", lo=8, hi=30)
    b.param("Projection", 46, desc="Distance from the door face to the underside of the lever", group="Lever", lo=20, hi=90)
    b.param("LeverLen", 140, desc="Length of the lever (the profile is scaled to this length)", group="Lever", lo=80, hi=240)
    b.param("LeverT", 18, desc="Thickness of the grip (across the lever)", group="Lever", lo=8, hi=40)
    b.part("Rose", "satin steel", "cylinder", {"radius": "RoseD/2", "height": "RoseT", "segments": 48, "height_segments": 1})
    b.part("Neck", "satin steel", "cylinder", {"radius": "NeckD/2", "height": "Projection - RoseT", "segments": 32, "height_segments": 1}, z="RoseT")
    lever = b.profile_part("Lever", "brass", "handle_lever_outline", extrude="LeverT", offset=(-19.0, -22.0))
    b.mod(lever, "stretch", factor="LeverLen / 140 mm", axis="x")
    b.shift(lever, "z", "Projection")
    return b.S


def knob_handle() -> Session:
    b = Builder("Door handle - knob", "detail")
    b.material("brass", BRASS)
    b.param("KnobD", 56, desc="Diameter of the knob (the profile is scaled to this size)", group="Knob", lo=30, hi=90)
    b.profile_part("Knob", "brass", "handle_knob_section", revolve=True, plane="xz")
    s = b.S.model.d["bodies"]
    bid = next(iter(s))
    for ax in "xyz":
        b.mod(bid, "stretch", factor="KnobD / 56 mm", axis=ax)
    return b.S


def window_lever() -> Session:
    b = Builder("Window handle - tilt and turn", "detail")
    b.material("white", "#F2F2EE")
    b.material("satin steel", STEEL)
    b.param("PlateL", 140, desc="Length of the back plate", group="Plate", lo=80, hi=220)
    b.param("PlateW", 36, desc="Width of the back plate", group="Plate", lo=20, hi=60)
    b.param("PlateT", 5, desc="Thickness of the back plate", group="Plate", lo=2, hi=12)
    b.param("Projection", 38, desc="Distance from the frame to the underside of the grip", group="Grip", lo=20, hi=70)
    b.param("GripLen", 110, desc="Length of the grip (the profile is scaled to it)", group="Grip", lo=60, hi=180)
    b.param("GripT", 17, desc="Thickness of the grip (across the lever)", group="Grip", lo=8, hi=32)
    b.box("Back plate", "white", "PlateL", "PlateW", "PlateT")
    b.part("Spindle", "satin steel", "cylinder", {"radius": "7 mm", "height": "Projection - PlateT", "segments": 32, "height_segments": 1}, z="PlateT")
    g = b.profile_part("Grip", "white", "handle_window_lever", extrude="GripT", offset=(-15.0, -15.0))
    b.mod(g, "stretch", factor="GripLen / 110 mm", axis="x")
    b.shift(g, "z", "Projection")
    return b.S


def cockspur_handle() -> Session:
    b = Builder("Window handle - cockspur", "detail")
    b.material("brass", BRASS)
    b.param("PlateL", 120, desc="Length of the back plate (the profile is scaled to it)", group="Plate", lo=70, hi=200)
    b.param("PlateT", 5, desc="Thickness of the back plate", group="Plate", lo=2, hi=12)
    b.param("Rise", 30, desc="Height of the thumb piece above the frame", group="Fastener", lo=14, hi=60)
    b.param("ThumbL", 56, desc="Length of the thumb piece", group="Fastener", lo=24, hi=100)
    b.param("ThumbW", 14, desc="Width of the thumb piece", group="Fastener", lo=6, hi=30)
    plate = b.profile_part("Back plate", "brass", "handle_window_cockspur", extrude="PlateT", offset=(-60.0, -12.0))
    b.mod(plate, "stretch", factor="PlateL / 120 mm", axis="x")
    b.box("Pivot", "brass", "ThumbW", "ThumbW", "Rise", z="PlateT")
    b.box("Thumb piece", "brass", "ThumbL", "ThumbW", "PlateT * 1.6", x="max(ThumbL/2 - ThumbW/2, 0 mm)", z="PlateT + Rise")
    return b.S


MODELS = {
    "door_panel_plank": (plank_door, "envelope", ["door", "panel", "leaf", "timber", "plank", "ledged"], "Ledged plank door leaf: boards across the whole width plus three ledges on the back."),
    "door_panel_four_panel": (panelled_door, "envelope", ["door", "panel", "leaf", "panelled", "timber", "stile", "rail"], "Four-panel door leaf: stiles, top, lock and bottom rails, a centre muntin and four recessed panels."),
    "door_panel_glazed": (glazed_door, "envelope", ["door", "panel", "leaf", "glazed", "glass", "bars"], "Glazed door leaf: stiles, rails, a glazing region made of stacked panes (object Glazing) and the bars between them."),
    "door_handle_lever": (lever_handle, "detail", ["door", "handle", "lever", "hardware"], "Lever door handle: rose, neck and a lever whose outline comes from a Profiler profile. Stands on the door face and points out along +z."),
    "door_handle_knob": (knob_handle, "detail", ["door", "handle", "knob", "hardware"], "Turned door knob revolved from a Profiler section. Stands on the door face and points out along +z."),
    "window_handle_tilt_turn": (window_lever, "detail", ["window", "handle", "tilt and turn", "hardware"], "Tilt-and-turn window handle: back plate, spindle and a bent grip from a Profiler profile."),
    "window_handle_cockspur": (cockspur_handle, "detail", ["window", "handle", "cockspur", "fastener", "hardware"], "Cockspur window fastener: chamfered back plate from a Profiler profile, a pivot post and a thumb piece."),
}
