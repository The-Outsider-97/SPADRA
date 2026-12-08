"""Writes the real SGEO panel fixtures the window/door tests import. Run from the repository root:

    python -m applications.SPADRA.tests.make_panel_fixtures

Each file is a genuine ``.sgeo`` package written by the SGEO library (not hand-assembled bytes). They are checked in beside this script so the tests exercise the same
bytes on every machine; regenerate them only when the SGEO format changes."""
from __future__ import annotations

from pathlib import Path

from src.utils.sgeo import SGEODocument

OUT = Path(__file__).with_name("fixtures") / "panels"


def _save(doc: SGEODocument, name: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    doc.validate().raise_for_errors()
    (OUT / name).write_bytes(doc.dumps())


def plain() -> None:
    """1000 × 60 × 1000 mm slab in millimetres: one object, one closed box."""
    doc = SGEODocument.new("Plain panel", unit="mm")
    doc.add_box(width=1000, depth=60, height=1000, name="Slab")
    _save(doc, "panel_plain.sgeo")


def glazed() -> None:
    """A 1 × 0.06 × 1 m sash (metal) with a 0.7 × 0.04 × 0.7 m part named Glazing (glass): the explicit glazing region of the panel. In metres."""
    doc = SGEODocument.new("Glazed panel", unit="m")
    metal = doc.add_material("Aluminium", base_color=[0.6, 0.6, 0.65, 1.0], metallic=0.9, roughness=0.4)
    glass = doc.add_material("Glass", base_color=[0.6, 0.8, 0.9, 0.3], metallic=0.0, roughness=0.05)
    doc.add_box(width=1.0, depth=0.06, height=1.0, name="Sash frame", material=metal)
    doc.add_box(width=0.7, depth=0.04, height=0.7, name="Glazing", material=glass)
    _save(doc, "panel_glazed.sgeo")


def asymmetric() -> None:
    """A 1000 × 120 × 1000 mm slab with a knob in its upper right corner (seen from +y... x > 0, z > 0): the one shape that shows a mirror, a flip or a turn."""
    doc = SGEODocument.new("Asymmetric panel", unit="mm")
    doc.add_box(width=1000, depth=60, height=1000, name="Slab")
    doc.add_box(size=(100, 120, 100), center=(450, 0, 450), name="Knob")
    _save(doc, "panel_asymmetric.sgeo")


def wide() -> None:
    """A 1500 × 50 × 600 mm panel in centimetres: a proportion that does not suit a square leaf, and a unit that is not mm."""
    doc = SGEODocument.new("Wide panel", unit="cm")
    doc.add_box(width=150, depth=5, height=60, name="Wide slab")
    _save(doc, "panel_wide_cm.sgeo")


def assembly() -> None:
    """A baked complete assembly, 1300 × 100 × 1300 mm (frame, sash and glass together): bigger than the leaf of a 1200 mm window, so it must be refused as a leaf."""
    doc = SGEODocument.new("Baked assembly", unit="mm")
    doc.add_box(width=1300, depth=100, height=1300, name="Whole window")
    _save(doc, "panel_assembly.sgeo")


def open_shell() -> None:
    """A single quad (two triangles): a surface, not a closed solid."""
    doc = SGEODocument.new("Open shell", unit="mm")
    doc.add_mesh([(-500, 0, -500), (500, 0, -500), (500, 0, 500), (-500, 0, 500)], [(0, 1, 2), (0, 2, 3)], name="Quad")
    _save(doc, "panel_open_shell.sgeo")


def main() -> None:
    for build in (plain, glazed, asymmetric, wide, assembly, open_shell):
        build()
    print("wrote", ", ".join(sorted(p.name for p in OUT.glob("*.sgeo"))))


if __name__ == "__main__":
    main()
