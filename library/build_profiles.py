"""Builds the 8 parametric Profiler profiles of the library with Profiler itself (see ``_profile_kit``). Run through ``build_library.py``.

Orientation of a frame profile in SPADRA: x is the width of the face shown in the wall opening (0 = rough opening edge, growing into the room side), y is the
depth through the wall. Every profile is one closed outline; every edge length is a driving dimension linked to a named parameter or to a formula of
named parameters, so the sketch re-solves when a parameter changes.
"""
from __future__ import annotations

from ._profile_kit import build_profile

# name -> (file stem, params, steps, description)
PROFILES = {}


def _reg(stem: str, name: str, params: dict, steps: list, description: str, group: str) -> None:
    PROFILES[stem] = {"name": name, "params": params, "steps": steps, "description": description, "group": group}


# ------------------------------------------------------------------------------------------------------------------------------ door frames
_reg("door_frame_timber_rebated", "Door frame - timber, rebated",
     {"Face": (70, 30, 200, "Visible face width of the frame"), "Depth": (100, 40, 250, "Depth through the wall"),
      "RebateW": (16, 5, 60, "Width of the door stop (rebate) seen from the room"), "RebateD": (22, 5, 120, "Depth of the rebate in which the leaf closes")},
     [("Face", "0"), ("0", "Depth - RebateD"), ("-RebateW", "0"), ("0", "RebateD"), ("-(Face - RebateW)", "0"), ("0", "-Depth")],
     "Solid timber door lining with a rectangular stop: the leaf closes against the rebate. Parameters: Face, Depth, RebateW, RebateD.", "door frame")

_reg("door_frame_timber_architrave", "Door frame - timber with architrave",
     {"Face": (120, 60, 250, "Overall face width including the architrave"), "Jamb": (45, 20, 120, "Width of the jamb lining that sits in the opening"),
      "Depth": (100, 40, 250, "Depth through the wall"), "ArchT": (20, 8, 40, "Thickness of the architrave flange"), "Bevel": (6, 0.5, 15, "Bevel on the outer edge of the architrave")},
     [("Face - Bevel", "0"), ("Bevel", "Bevel"), ("0", "ArchT - Bevel"), ("-(Face - Jamb)", "0"), ("0", "Depth - ArchT"), ("-Jamb", "0"), ("0", "-Depth")],
     "Door lining (jamb) with a bevelled architrave flange that covers the joint with the wall. Parameters: Face, Jamb, Depth, ArchT, Bevel.", "door frame")

_reg("door_frame_steel_channel", "Door frame - pressed steel channel",
     {"Face": (64, 30, 150, "Face width of the frame"), "Depth": (110, 50, 250, "Depth through the wall"), "Sheet": (2.5, 1.0, 8, "Sheet steel thickness")},
     [("Face", "0"), ("0", "Sheet"), ("-(Face - Sheet)", "0"), ("0", "Depth - 2*Sheet"), ("Face - Sheet", "0"), ("0", "Sheet"), ("-Face", "0"), ("0", "-Depth")],
     "Folded sheet-steel frame: a channel open towards the wall, as built into masonry. Parameters: Face, Depth, Sheet.", "door frame")

# ---------------------------------------------------------------------------------------------------------------------------- window frames
_reg("window_frame_timber_casement", "Window frame - timber casement",
     {"Face": (68, 30, 160, "Face width of the frame"), "Depth": (78, 30, 200, "Depth through the wall"), "GlassW": (20, 5, 60, "Width of the sash rebate"),
      "GlassD": (30, 8, 100, "Depth of the sash rebate"), "Drip": (10, 1, 30, "Weathering chamfer on the outer edge")},
     [("Face - Drip", "0"), ("Drip", "Drip"), ("0", "Depth - GlassD - Drip"), ("-GlassW", "0"), ("0", "GlassD"), ("-(Face - GlassW)", "0"), ("0", "-Depth")],
     "Timber casement frame with a sash rebate and a weathering chamfer on the outside corner. Parameters: Face, Depth, GlassW, GlassD, Drip.", "window frame")

_reg("window_frame_aluminium_stepped", "Window frame - aluminium, stepped",
     {"Face": (60, 30, 160, "Face width of the frame"), "Depth": (75, 30, 200, "Depth through the wall"), "Step1": (24, 5, 80, "Height of the first step"),
      "StepW1": (18, 4, 60, "Width of the first step"), "Step2": (20, 5, 80, "Height of the second step"), "StepW2": (14, 4, 60, "Width of the second step")},
     [("Face", "0"), ("0", "Step1"), ("-StepW1", "0"), ("0", "Step2"), ("-StepW2", "0"), ("0", "Depth - Step1 - Step2"), ("-(Face - StepW1 - StepW2)", "0"), ("0", "-Depth")],
     "Thermal-break aluminium frame seen as one outline with two steps (outer weather lip and glazing seat). Parameters: Face, Depth, Step1, StepW1, Step2, StepW2.", "window frame")

_reg("window_frame_pvc_bevelled", "Window frame - PVC, bevelled",
     {"Face": (70, 30, 160, "Face width of the frame"), "Depth": (80, 30, 200, "Depth through the wall"), "GlassW": (22, 5, 60, "Width of the glazing rebate"),
      "GlassD": (24, 6, 80, "Depth of the glazing rebate"), "Bevel": (12, 1, 30, "Bevel on the room-side corner")},
     [("Face", "0"), ("0", "Depth - GlassD"), ("-GlassW", "0"), ("0", "GlassD"), ("-(Face - GlassW - Bevel)", "0"), ("-Bevel", "-Bevel"), ("0", "-(Depth - Bevel)")],
     "PVC window frame with a glazing rebate and a bevelled inner corner. Parameters: Face, Depth, GlassW, GlassD, Bevel.", "window frame")

# --------------------------------------------------------------------------------------------------------------------------------- grid bars
_reg("grid_bar_chamfered_flat", "Glazing bar - flat, chamfered",
     {"Width": (24, 6, 80, "Visible width of the bar"), "Depth": (22, 6, 80, "Depth of the bar (across the glass)"), "Chamfer": (4, 0.5, 10, "Chamfer on both outer corners")},
     [("Width", "0"), ("0", "Depth - Chamfer"), ("-Chamfer", "Chamfer"), ("-(Width - 2*Chamfer)", "0"), ("-Chamfer", "-Chamfer"), ("0", "-(Depth - Chamfer)")],
     "Rectangular glazing bar with both outer corners chamfered (a flat Georgian muntin). Parameters: Width, Depth, Chamfer.", "grid bar")

_reg("grid_bar_georgian_ridge", "Glazing bar - Georgian ridge",
     {"Width": (28, 8, 80, "Visible width of the bar"), "Base": (14, 4, 60, "Height of the straight base"), "Rise": (10, 2, 40, "Rise of the ridge above the base")},
     [("Width", "0"), ("0", "Base"), ("-Width/2", "Rise"), ("-Width/2", "-Rise"), ("0", "-Base")],
     "Traditional glazing bar with a pitched ridge (a putty-bar section). Parameters: Width, Base, Rise.", "grid bar")


def build(stem: str):
    spec = PROFILES[stem]
    S = build_profile(spec["name"], spec["params"], spec["steps"], description=spec["description"])
    return S


# ------------------------------------------------------------------------------------------------------------ profiles used by the handle models
def _head_steps(theta: list[float]) -> tuple[list[tuple[str, str]], float, float]:
    """The head of a turned knob as straight steps on a circle of radius KnobR: one step per angle interval (angles from the bottom pole, in degrees)."""
    import math
    steps: list[tuple[str, str]] = []
    dx_sum = dy_sum = 0.0
    for a, b in zip(theta, theta[1:]):
        ra, rb = math.radians(a), math.radians(b)
        dx, dy = math.sin(rb) - math.sin(ra), math.cos(ra) - math.cos(rb)
        steps.append(("%.12f*KnobR" % dx, "%.12f*KnobR" % dy))
        dx_sum += dx
        dy_sum += dy
    return steps, dx_sum, dy_sum


_HEAD, _HX, _HY = _head_steps([30, 45, 60, 75, 90, 105, 120, 135, 150, 165, 180])

_reg("handle_lever_outline", "Handle - lever outline",
     {"LeverLen": (140, 60, 260, "Length of the lever from the pivot"), "BarW": (20, 8, 40, "Thickness of the grip"), "HubH": (44, 20, 80, "Height of the hub at the pivot"),
      "Hub": (38, 16, 80, "Width of the hub"), "Slope": (28, 4, 100, "Length of the slope between hub and grip")},
     [("LeverLen", "0"), ("0", "BarW"), ("-(LeverLen - Hub - Slope)", "0"), ("-Slope", "HubH - BarW"), ("-Hub", "0"), ("0", "-HubH")],
     "Side outline of a door lever handle: a hub at the pivot sloping down into the grip. Parameters: LeverLen, BarW, HubH, Hub, Slope.", "handle")

_reg("handle_knob_section", "Handle - knob section",
     {"KnobR": (28, 15, 50, "Radius of the knob head"), "NeckR": (9, 4, 14, "Radius of the neck (less than half KnobR)"), "RoseR": (32, 20, 60, "Radius of the rose on the door"),
      "RoseT": (7, 3, 20, "Thickness of the rose"), "NeckH": (16, 5, 60, "Height of the neck")},
     [("RoseR", "0"), ("0", "RoseT"), ("-(RoseR - NeckR)", "0"), ("0", "NeckH"), ("0.5*KnobR - NeckR", "0")] + _HEAD + [("0", "-(RoseT + NeckH + %.12f*KnobR)" % _HY)],
     "Half section of a turned door knob (revolve it about its left edge): rose, neck and a round head made of 10 facets. Parameters: KnobR, NeckR, RoseR, RoseT, NeckH.", "handle")

_reg("handle_window_lever", "Handle - window lever outline",
     {"Len": (110, 50, 200, "Length of the lever"), "BarW": (16, 8, 30, "Thickness of the grip"), "Hub": (30, 14, 60, "Width of the hub"), "HubH": (30, 14, 60, "Height of the hub"),
      "Toe": (18, 4, 60, "Length of the bent end")},
     [("Len", "0"), ("0", "BarW + Toe"), ("-BarW", "0"), ("0", "-Toe"), ("-(Len - BarW - Hub)", "0"), ("0", "HubH - BarW"), ("-Hub", "0"), ("0", "-(HubH)")],
     "Side outline of a tilt-and-turn window handle: hub, straight grip and a bent end. Parameters: Len, BarW, Hub, HubH, Toe.", "handle")

_reg("handle_window_cockspur", "Handle - cockspur plate",
     {"PlateL": (120, 60, 220, "Length of the back plate"), "PlateW": (24, 12, 50, "Width of the back plate"), "Cut": (6, 0.5, 14, "Chamfer of the plate corners")},
     [("PlateL - 2*Cut", "0"), ("Cut", "Cut"), ("0", "PlateW - 2*Cut"), ("-Cut", "Cut"), ("-(PlateL - 2*Cut)", "0"), ("-Cut", "-Cut"), ("0", "-(PlateW - 2*Cut)"), ("Cut", "-Cut")],
     "Back plate of a cockspur window fastener, with chamfered corners. Parameters: PlateL, PlateW, Cut.", "handle")
