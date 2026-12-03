"""Starting points for a new model. Each is built by running ordinary Modeller operations on a fresh session, so a template can never contain anything the editor
could not have made, and it is validated the same way."""
from __future__ import annotations

from typing import Any, Callable

from .errors import ModellerError
from .model import Model
from .session import Session


def _blank(S: Session, v: dict) -> None:
    return None


def _tower(S: Session, v: dict) -> None:
    S.run("define_param", {"name": "Width", "type": "length", "value": v.get("width", 12000), "min": 1000, "group": "Plan"})
    S.run("define_param", {"name": "Height", "type": "length", "value": v.get("height", 60000), "min": 1000, "group": "Form"})
    S.run("define_param", {"name": "Twist", "type": "angle", "value": v.get("twist", 90), "group": "Form"})
    S.run("define_param", {"name": "TopScale", "type": "number", "value": v.get("top_scale", 0.7), "min": 0.1, "max": 2, "group": "Form"})
    r = S.run("create_primitive", {"kind": "box", "name": "Tower", "category": "generic",
                                    "args": {"width": "Width", "depth": "Width", "height": "Height", "nx": 4, "ny": 4, "nz": 40}})["result"]
    S.run("add_modifier", {"body": r["body"], "kind": "taper", "args": {"top_scale": "TopScale"}})
    S.run("add_modifier", {"body": r["body"], "kind": "twist", "args": {"angle": "Twist"}})


def _column(S: Session, v: dict) -> None:
    S.run("define_param", {"name": "Diameter", "type": "length", "value": v.get("diameter", 400), "min": 20, "group": "Size"})
    S.run("define_param", {"name": "Height", "type": "length", "value": v.get("height", 3000), "min": 100, "group": "Size"})
    S.run("create_primitive", {"kind": "cylinder", "name": "Column", "category": "column",
                               "args": {"radius": "Diameter / 2", "height": "Height", "segments": 32}})


def _slab(S: Session, v: dict) -> None:
    S.run("define_param", {"name": "Length", "type": "length", "value": v.get("length", 6000), "min": 100, "group": "Size"})
    S.run("define_param", {"name": "Width", "type": "length", "value": v.get("width", 4000), "min": 100, "group": "Size"})
    S.run("define_param", {"name": "Thickness", "type": "length", "value": v.get("thickness", 200), "min": 10, "group": "Size"})
    S.run("create_primitive", {"kind": "box", "name": "Slab", "category": "slab", "args": {"width": "Length", "depth": "Width", "height": "Thickness"}})


def _facade(S: Session, v: dict) -> None:
    """A curved façade: a grid of Columns x Rows faces arched (BendAcross) and twisted (Twist), then made into panels with joints. The arch alone is a developable
    surface (flat panels fit it exactly); the twist makes it doubly curved, which is why each panel's warp is measured and reported. Hung upright."""
    for name, typ, val, kw in (("Width", "length", 24000, {"min": 1000}), ("Height", "length", 12000, {"min": 1000}), ("Columns", "number", 20, {"min": 1, "max": 200}),
                               ("Rows", "number", 24, {"min": 1, "max": 200}), ("BendAcross", "angle", 40, {}), ("Twist", "angle", 30, {}),
                               ("Gap", "length", 20, {"min": 1}), ("PanelThickness", "length", 80, {"min": 1}), ("MaxPanel", "length", 1500, {"min": 100}),
                               ("MaxWarp", "length", 0, {"min": 0})):
        S.run("define_param", {"name": name, "type": typ, "value": v.get(name.lower(), val), "group": "Façade", **kw})
    r = S.run("create_primitive", {"kind": "plane", "name": "Façade", "category": "curtain_wall",
                                    "args": {"width": "Width", "depth": "Height", "nx": "Columns", "ny": "Rows"}})["result"]
    S.run("add_modifier", {"body": r["body"], "kind": "bend", "args": {"angle": "BendAcross", "axis": "y", "toward": "z"}})
    S.run("add_modifier", {"body": r["body"], "kind": "twist", "args": {"angle": "Twist", "axis": "y"}})
    S.run("add_modifier", {"body": r["body"], "kind": "panelize", "name": "Panels",
                            "args": {"gap": "Gap", "thickness": "PanelThickness", "max_panel": "MaxPanel", "max_warp": "MaxWarp"}})
    S.run("set_transform", {"object": r["object"], "rotation": [90, 0, 0]})


def _shell(S: Session, v: dict) -> None:
    """A curved shell of constant thickness: a grid arched and twisted, then solidified."""
    for name, typ, val, kw in (("Span", "length", 12000, {"min": 1000}), ("Depth", "length", 8000, {"min": 1000}), ("Rise", "angle", 50, {}),
                               ("Twist", "angle", 25, {}), ("Thickness", "length", 150, {"min": 5})):
        S.run("define_param", {"name": name, "type": typ, "value": v.get(name.lower(), val), "group": "Shell", **kw})
    r = S.run("create_primitive", {"kind": "plane", "name": "Shell", "category": "roof", "args": {"width": "Span", "depth": "Depth", "nx": 24, "ny": 16}})["result"]
    S.run("add_modifier", {"body": r["body"], "kind": "bend", "args": {"angle": "Rise", "axis": "y", "toward": "z"}})
    S.run("add_modifier", {"body": r["body"], "kind": "twist", "args": {"angle": "Twist", "axis": "y"}})
    S.run("add_modifier", {"body": r["body"], "kind": "solidify", "args": {"thickness": "Thickness", "direction": "inside"}})


def _space_frame(S: Session, v: dict) -> None:
    """A curved space frame: nodes and struts over a bent grid."""
    for name, typ, val, kw in (("Span", "length", 9000, {"min": 1000}), ("Depth", "length", 6000, {"min": 1000}), ("Rise", "angle", 35, {}),
                               ("Strut", "length", 60, {"min": 5}), ("Node", "length", 100, {"min": 10})):
        S.run("define_param", {"name": name, "type": typ, "value": v.get(name.lower(), val), "group": "Frame", **kw})
    r = S.run("create_primitive", {"kind": "plane", "name": "Frame", "category": "generic", "args": {"width": "Span", "depth": "Depth", "nx": 9, "ny": 6}})["result"]
    S.run("add_modifier", {"body": r["body"], "kind": "bend", "args": {"angle": "Rise", "axis": "y", "toward": "z"}})
    S.run("add_modifier", {"body": r["body"], "kind": "space_frame", "args": {"strut": "Strut", "node": "Node"}})


def _sunflower(S: Session, v: dict) -> None:
    from .examples import sunflower
    sunflower.populate(S, float(v.get("height_mm", 1000.0)))


TEMPLATES: dict[str, dict[str, Any]] = {
    "blank": {"label": "Blank model", "detail": "An empty model to build in.", "build": _blank},
    "tower": {"label": "Twisted tower", "detail": "A tapered, twisting tower driven by Width, Height, Twist and TopScale.", "build": _tower},
    "column": {"label": "Column", "detail": "A round column driven by Diameter and Height.", "build": _column},
    "slab": {"label": "Slab", "detail": "A rectangular slab driven by Length, Width and Thickness.", "build": _slab},
    "facade": {"label": "Curved façade", "detail": "A curved, twisted façade of separate panels: Columns, Rows, BendAcross, Twist, joint gap, thickness and a largest panel size that is enforced.", "build": _facade},
    "shell": {"label": "Curved shell", "detail": "A curved, twisted shell of constant thickness driven by Span, Depth, Rise, Twist and Thickness.", "build": _shell},
    "sunflower": {"label": "Sunflower", "detail": "A whole sunflower driven by Height alone: a taller plant gets a thicker stem, more petals and leaves and a bigger head, and its top stays at Height.", "build": _sunflower},
    "space_frame": {"label": "Space frame", "detail": "Nodes and struts over a curved grid, driven by Span, Depth, Rise, Strut and Node.", "build": _space_frame},
}


def listing() -> list[dict[str, str]]:
    return [{"id": k, "label": v["label"], "detail": v["detail"]} for k, v in TEMPLATES.items()]


def build(template: str, name: str, unit: str, values: dict | None = None) -> Model:
    spec = TEMPLATES.get(template)
    if spec is None:
        raise ModellerError("unknown template %r" % template, details={"known": sorted(TEMPLATES)})
    S = Session(Model(name, unit))
    spec["build"](S, dict(values or {}))
    m = S.model
    m.d["revision"] = 0
    return m
