"""Custom 3D panels (imported .sgeo) for windows and doors: A01, A02, A05, A06, A09 and the asset-portability and validation gates. Every panel is a real SGEO
file from ``fixtures/panels`` (written by ``make_panel_fixtures.py`` with the SGEO library) or a malformed variant of one."""
from __future__ import annotations

import base64
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from applications.SPADRA import elements as E
from applications.SPADRA import geometry as G
from applications.SPADRA import panel_assets as PA
from applications.SPADRA import window_ops as WO
from applications.SPADRA.project import Project
from applications.tools.errors import BadRequest, NotFound

from .test_window_operation import WindowCase, world

FIXTURES = Path(__file__).with_name("fixtures") / "panels"


def raw(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def b64(name: str) -> str:
    return base64.b64encode(raw(name)).decode("ascii")


def bounds(verts):
    return [min(v[i] for v in verts) for i in range(3)], [max(v[i] for v in verts) for i in range(3)]


def volume(project, oid):
    verts, faces = world(project, oid)
    return G.mesh_volume(([list(v) for v in verts], [list(f) for f in faces]))


class PanelCase(WindowCase):
    def use(self, name, oid=None, **extra):
        return self.cmd("model.set_panel_asset", id=oid or self.w, data=b64(name), name=name, **extra)

    def manifest_assets(self):
        return self.p.manifest.get("panel_assets", {})

    def panel_row(self, oid=None):
        return next(r for g in self.p.properties({"model": oid or self.w})["groups"] for r in g["rows"] if r.get("type") == "panel_asset")

    def knob(self, verts):
        """The corner of an asymmetric panel that sticks out across the wall: its mean (x, z)."""
        k = [v for v in verts if abs(v[1]) > 0.0305]
        return (sum(v[0] for v in k) / len(k), sum(v[2] for v in k) / len(k))


class Fixtures(unittest.TestCase):
    def test_the_fixture_files_are_real_sgeo_packages(self):
        names = sorted(p.name for p in FIXTURES.glob("*.sgeo"))
        self.assertEqual(names, ["panel_assembly.sgeo", "panel_asymmetric.sgeo", "panel_glazed.sgeo", "panel_open_shell.sgeo", "panel_plain.sgeo", "panel_wide_cm.sgeo"])
        for n in names:
            self.assertTrue(raw(n).startswith(b"PK"), n)                       # an SGEO package is a zip container


class Import(PanelCase):
    def test_a_window_starts_with_the_generated_panel_and_offers_to_browse(self):
        row = self.panel_row()
        self.assertEqual(row["panel"]["state"], "generated")
        self.assertEqual(row["actions"], ["browse"])
        self.assertEqual(self.manifest_assets(), {})

    def test_importing_a_panel_places_it_in_the_leaf_at_its_own_size(self):
        r = self.use("panel_plain.sgeo")
        self.assertEqual(r["changed"], [self.w])
        lo, hi = bounds(world(self.p, self.w)[0])
        self.assertEqual([round(c, 6) for c in lo], [4.0, -0.03, 1.0])         # 1000 × 60 × 1000 mm centred in the 1200 × 1200 leaf at x = 4.5 m, sill 900
        self.assertEqual([round(c, 6) for c in hi], [5.0, 0.03, 2.0])
        row = self.panel_row()
        self.assertEqual(row["panel"]["state"], "asset")
        self.assertEqual(row["panel"]["asset"]["size_mm"], [1000.0, 60.0, 1000.0])
        self.assertEqual(row["actions"], ["browse", "replace", "remove"])
        self.assertIn("panel_plain", row["text"])

    def test_the_unit_of_the_file_is_converted(self):
        info = PA.inspect(raw("panel_wide_cm.sgeo"), "wide.sgeo")
        self.assertTrue(info["valid"])
        self.assertEqual(info["size_mm"], [1500.0, 50.0, 600.0])               # saved in centimetres

    def test_the_preview_and_a_cancelled_import_change_nothing(self):
        depth = len(self.p.undo_stack)
        manifest = json.dumps(self.p.manifest, sort_keys=True)
        info = PA.inspect(raw("panel_glazed.sgeo"), "glazed.sgeo")
        self.assertTrue(info["valid"])
        self.assertEqual(len(info["preview"]["faces"]), 24)                    # two closed boxes
        self.assertEqual({g["name"] for g in info["groups"]}, {"Aluminium", "Glass"})
        self.assertEqual(info["materials"], 2)
        self.assertTrue(info["glazing_region"])
        self.assertEqual((len(self.p.undo_stack), json.dumps(self.p.manifest, sort_keys=True)), (depth, manifest))
        self.assertEqual(self.panel_row()["panel"]["state"], "generated")

    def test_the_asset_is_stored_in_the_project_with_its_identity_and_no_path(self):
        self.use("panel_plain.sgeo")
        (aid, rec), = self.manifest_assets().items()
        self.assertEqual(rec["revision"], 1)
        self.assertEqual(len(rec["source"]["sha256"]), 64)
        self.assertNotIn(str(FIXTURES), json.dumps(self.p.manifest))           # embedded, not linked: nothing refers to where the file was
        self.assertEqual(self.p.model.get(self.w)["metadata"]["spadra:panel_asset"], aid)

    def test_importing_the_same_file_again_reuses_the_asset(self):
        other = self.cmd("model.add_window", wall=self.walls[2], offset=3.0, width=1200, height=1200, sill=900)["id"]
        self.use("panel_plain.sgeo")
        self.use("panel_plain.sgeo", other)
        self.assertEqual(len(self.manifest_assets()), 1)

    def test_remove_returns_to_the_generated_panel_and_drops_the_unused_asset(self):
        generated = world(self.p, self.w)
        self.use("panel_plain.sgeo")
        self.cmd("model.set_panel_asset", id=self.w, asset=None)
        self.assertEqual(self.panel_row()["panel"]["state"], "generated")
        self.assertEqual(self.manifest_assets(), {})
        self.assertEqual(world(self.p, self.w), generated)

    def test_import_replace_and_remove_are_each_one_undoable_step(self):
        generated = world(self.p, self.w)
        self.use("panel_plain.sgeo")
        self.p.undo()
        self.assertEqual((world(self.p, self.w), self.manifest_assets()), (generated, {}))
        self.p.redo()
        self.assertEqual(self.panel_row()["panel"]["state"], "asset")
        aid = next(iter(self.manifest_assets()))
        self.cmd("model.replace_panel_asset", asset=aid, data=b64("panel_glazed.sgeo"), name="glazed.sgeo")
        self.assertEqual(self.manifest_assets()[aid]["revision"], 2)
        self.p.undo()
        self.assertEqual(self.manifest_assets()[aid]["revision"], 1)
        self.cmd("model.set_panel_asset", id=self.w, asset=None)
        self.p.undo()
        self.assertEqual(self.panel_row()["panel"]["state"], "asset")


class Validation(PanelCase):
    def refused(self, data, *, contains=None):
        before = (json.dumps(self.p.manifest, sort_keys=True), world(self.p, self.w), len(self.p.undo_stack))
        with self.assertRaises(BadRequest) as c:
            self.cmd("model.set_panel_asset", id=self.w, data=base64.b64encode(data).decode(), name="bad.sgeo")
        if contains:
            self.assertIn(contains, str(c.exception))
        self.assertEqual((json.dumps(self.p.manifest, sort_keys=True), world(self.p, self.w), len(self.p.undo_stack)), before)    # a failed import leaves the previous state
        return c.exception

    def test_files_that_are_not_sgeo_are_refused_and_change_nothing(self):
        good = raw("panel_plain.sgeo")
        self.refused(b"hello", contains="not a readable SGEO")
        self.refused(good[:len(good) // 2], contains="not a readable SGEO")        # truncated
        self.refused(b"solid x\nendsolid x\n", contains="not a readable SGEO")      # ASCII STL
        self.refused(good[:30] + bytes(b ^ 0xFF for b in good[30:80]) + good[80:])  # corrupted inside
        self.refused(b"\x00" * 64)

    def test_an_open_surface_is_not_a_panel(self):
        e = self.refused(raw("panel_open_shell.sgeo"), contains="not a closed solid")
        self.assertIn("Close the holes", getattr(e, "hint", "") or str(e))

    def test_a_file_with_no_geometry_is_refused(self):
        from src.utils.sgeo import SGEODocument
        empty = SGEODocument.new("Empty", unit="mm")
        empty.add_group("only a group")
        self.refused(empty.dumps(), contains="no geometry")

    def test_a_panel_of_the_wrong_size_is_refused_with_the_unit_to_check(self):
        from src.utils.sgeo import SGEODocument
        tiny = SGEODocument.new("Tiny", unit="m")
        tiny.add_box(width=0.001, depth=0.001, height=0.001)
        self.refused(tiny.dumps(), contains="measures")

    def test_resource_limits_are_enforced(self):
        original = (PA.MAX_TRIANGLES, PA.MAX_OBJECTS)
        try:
            PA.MAX_TRIANGLES = 6
            self.refused(raw("panel_glazed.sgeo"), contains="triangles")        # two boxes are 24
            PA.MAX_TRIANGLES, PA.MAX_OBJECTS = original[0], 1
            self.refused(raw("panel_glazed.sgeo"), contains="objects")
        finally:
            PA.MAX_TRIANGLES, PA.MAX_OBJECTS = original
        original_bytes = PA.MAX_ASSET_BYTES
        try:
            PA.MAX_ASSET_BYTES = 100
            self.refused(raw("panel_plain.sgeo"), contains="MB")
        finally:
            PA.MAX_ASSET_BYTES = original_bytes

    def test_a_file_is_only_read_as_data(self):
        """Nothing in the file is executed or followed: a name that looks like code or a path is just a name."""
        from src.utils.sgeo import SGEODocument
        doc = SGEODocument.new("__import__('os').system('x')", unit="mm")
        doc.add_box(width=100, depth=20, height=100, name="../../etc/passwd")
        rec = PA.read(doc.dumps(), "../../evil.sgeo")
        self.assertEqual(rec["counts"]["triangles"], 12)
        out = self.cmd("model.set_panel_asset", id=self.w, data=base64.b64encode(doc.dumps()).decode(), name="../../evil.sgeo")
        self.assertEqual(out["asset"]["name"], "evil")

    def test_unknown_options_and_values_are_refused(self):
        self.use("panel_plain.sgeo")
        for options in ({"panel_fit": "stretch"}, {"panel_rotation": 45}, {"panel_mirror": "maybe"}, {"panel_dx": float("nan")}, {"panel_dy": 99999}, {"bogus": 1}):
            with self.assertRaises(BadRequest, msg=str(options)):
                self.cmd("model.set_panel_options", id=self.w, options=options)

    def test_a_missing_asset_id_and_a_non_opening_are_refused(self):
        with self.assertRaises(NotFound):
            self.cmd("model.set_panel_asset", id=self.w, asset="pa-nothing")
        with self.assertRaises(BadRequest):
            self.cmd("model.set_panel_asset", id=self.walls[0], data=b64("panel_plain.sgeo"), name="x.sgeo")


class Fit(PanelCase):
    def test_a_panel_bigger_than_the_leaf_is_refused_with_the_numbers_and_what_to_do(self):
        before = world(self.p, self.w)
        with self.assertRaises(BadRequest) as c:
            self.use("panel_assembly.sgeo")                                     # a baked 1300 × 1300 assembly in a 1200 × 1200 leaf
        text = str(c.exception) + " " + str(getattr(c.exception, "hint", ""))
        self.assertIn("1300", text)
        self.assertIn("1200", text)
        self.assertIn("Fit inside the leaf", text)
        self.assertEqual((world(self.p, self.w), self.manifest_assets()), (before, {}))

    def test_fit_inside_scales_uniformly_and_never_stretches(self):
        self.use("panel_assembly.sgeo", options={"panel_fit": "contain"})
        lo, hi = bounds(world(self.p, self.w)[0])
        size = [hi[i] - lo[i] for i in range(3)]
        self.assertAlmostEqual(size[0], 1.2, places=6)
        self.assertAlmostEqual(size[2], 1.2, places=6)
        self.assertAlmostEqual(size[1], 0.1 * 1.2 / 1.3, places=6)              # its depth scaled with it: the proportions are the file's
        self.use("panel_wide_cm.sgeo", options={"panel_fit": "contain"})
        lo, hi = bounds(world(self.p, self.w)[0])
        self.assertAlmostEqual((hi[0] - lo[0]) / (hi[2] - lo[2]), 1500 / 600, places=6)   # 2.5 : 1 stays 2.5 : 1 in a square leaf
        self.assertAlmostEqual(hi[0] - lo[0], 1.2, places=6)

    def test_a_panel_thicker_than_the_wall_is_refused(self):
        self.cmd("model.set_property", id=self.walls[0], key="thickness", value=40)
        with self.assertRaises(BadRequest) as c:
            self.use("panel_plain.sgeo")                                         # 60 mm in a 40 mm wall
        self.assertIn("thick", str(c.exception))

    def test_resizing_the_window_refits_the_panel_or_refuses_whole(self):
        self.use("panel_plain.sgeo", options={"panel_fit": "contain"})
        self.cmd("model.set_property", id=self.w, key="width", value=800)
        lo, hi = bounds(world(self.p, self.w)[0])
        self.assertAlmostEqual(hi[0] - lo[0], 0.8, places=6)
        self.cmd("model.set_property", id=self.w, key="width", value=1200)
        self.cmd("model.set_panel_options", id=self.w, options={"panel_fit": "intrinsic"})
        with self.assertRaises(BadRequest) as c:
            self.cmd("model.set_property", id=self.w, key="width", value=600)    # a 1000 mm panel in a 600 mm leaf
        self.assertIn("600", str(c.exception))
        self.assertEqual(self.p.model.get(self.w)["metadata"]["spadra:width"], 1.2)        # refused whole: the window is as it was
        with self.assertRaises(BadRequest):
            self.cmd("model.set_property", id=self.w, key="width", value=900)

    def test_offsets_that_would_leave_the_leaf_are_refused(self):
        self.use("panel_plain.sgeo")
        self.cmd("model.set_panel_options", id=self.w, options={"panel_dx": 90})   # 1000 mm in 1200: 100 mm of play each side
        with self.assertRaises(BadRequest):
            self.cmd("model.set_panel_options", id=self.w, options={"panel_dx": 150})
        self.assertAlmostEqual(self.p.model.get(self.w)["metadata"]["spadra:panel_dx"], 0.09)

    def test_the_door_and_the_window_host_cut_do_not_depend_on_the_panel(self):
        wall_before = volume(self.p, self.walls[0])
        self.use("panel_plain.sgeo")
        self.assertAlmostEqual(volume(self.p, self.walls[0]), wall_before, places=9)   # the opening in the wall is the opening, whatever stands in it
        self.assertAlmostEqual(volume(self.p, self.w), 1.0 * 0.06 * 1.0, places=6)


class Orientation(PanelCase):
    def setUp(self):
        super().setUp()
        self.use("panel_asymmetric.sgeo")

    def test_the_default_orientation_puts_the_knob_at_upper_right_of_the_leaf(self):
        x, z = self.knob(world(self.p, self.w)[0])
        self.assertGreater(x, 4.5)                                              # x > centre: toward the wall's end
        self.assertGreater(z, 1.5)

    def test_mirror_and_quarter_turns_move_the_knob_as_documented(self):
        self.cmd("model.set_property", id=self.w, key="panel_mirror", value="yes")
        x, z = self.knob(world(self.p, self.w)[0])
        self.assertLess(x, 4.5)
        self.assertGreater(z, 1.5)
        self.assertEqual(volume(self.p, self.w) > 0, True)                      # a mirror reverses winding: the solid is still outward-facing
        self.cmd("model.set_property", id=self.w, key="panel_mirror", value="no")
        self.cmd("model.set_property", id=self.w, key="panel_rotation", value="90")
        x, z = self.knob(world(self.p, self.w)[0])
        self.assertGreater(x, 4.5)
        self.assertLess(z, 1.5)                                                 # 90° about the wall-plane normal: upper right goes to lower right
        self.cmd("model.set_property", id=self.w, key="panel_rotation", value="180")
        x, z = self.knob(world(self.p, self.w)[0])
        self.assertLess(x, 4.5)
        self.assertLess(z, 1.5)

    def test_flipping_the_wall_keeps_the_panel_exactly_where_it_is_in_the_room(self):
        before = sorted((round(v[0], 5), round(v[1], 5), round(v[2], 5)) for v in world(self.p, self.w)[0])
        self.cmd("model.flip_wall", id=self.walls[0])
        after = sorted((round(v[0], 5), round(v[1], 5), round(v[2], 5)) for v in world(self.p, self.w)[0])
        self.assertEqual(before, after)

    def test_a_mirrored_copy_of_the_wall_mirrors_its_panel(self):
        res = self.cmd("model.mirror", ids=[self.walls[0]], p1=[3000, -1000], p2=[3000, 1000], copy=True)
        wall = res["ids"][0]
        window = next(h for h in E.hosted(self.p, wall) if E.category(self.p, h) == "window")
        original = {(round(v[0], 5), round(v[1], 5), round(v[2], 5)) for v in world(self.p, self.w)[0]}
        mirrored = {(round(6.0 - v[0], 5), round(v[1], 5), round(v[2], 5)) for v in world(self.p, window)[0]}
        self.assertEqual(original, mirrored)                                    # the copy is the reflection, knob included
        self.assertEqual(self.p.model.get(window)["metadata"]["spadra:panel_asset"], self.p.model.get(self.w)["metadata"]["spadra:panel_asset"])

    def test_a_copy_shares_the_asset_and_does_not_duplicate_it(self):
        self.cmd("model.mirror", ids=[self.walls[0]], p1=[3000, -1000], p2=[3000, 1000], copy=True)
        self.assertEqual(len(self.manifest_assets()), 1)


class Operation(PanelCase):
    def test_a_panel_that_is_a_whole_assembly_is_never_treated_as_operable(self):
        self.use("panel_assembly.sgeo", options={"panel_fit": "contain"})
        self.assertFalse(E.opens(self.p.model.get(self.w)["metadata"]))          # a fixed window with a baked assembly stays fixed
        self.assertNotIn("leaf_end", self.plan_symbol())
        with self.assertRaises(BadRequest):
            self.cmd("model.set_property", id=self.w, key="opening_angle", value=30)

    def test_the_panel_of_an_operable_window_moves_with_its_sash(self):
        self.cmd("model.set_property", id=self.w, key="operation", value="casement")
        self.use("panel_plain.sgeo", options={"panel_fit": "contain"})            # a 1:1 panel fills the 1.2 × 1.2 leaf, so its free edge is the sash's
        closed = world(self.p, self.w)[0]
        self.cmd("model.set_property", id=self.w, key="show_open", value="open")
        opened = world(self.p, self.w)[0]
        self.assertEqual(len(closed), len(opened))
        self.assertNotEqual(sorted(closed), sorted(opened))
        sym = self.plan_symbol()
        end = (round(sym["leaf_end"][0] / 1000, 4), round(sym["leaf_end"][1] / 1000, 4))
        self.assertIn(end, {(round(v[0], 4), round(v[1], 4)) for v in opened})   # the symbol's free end is a corner of the turned custom panel

    def test_the_swing_arc_uses_the_panel_thickness(self):
        self.cmd("model.set_property", id=self.w, key="operation", value="casement")
        base = self.plan_symbol()["hinge"]
        self.use("panel_plain.sgeo")
        thick = self.plan_symbol()["hinge"]
        self.assertNotEqual(base, thick)                                         # the hinge pin is on the face of a 60 mm leaf, not of the 30 mm glass

    def test_changing_the_window_type_keeps_the_panel_and_refits_it(self):
        self.cmd("model.set_property", id=self.w, key="operation", value="casement")
        self.use("panel_plain.sgeo")
        aid = self.p.model.get(self.w)["metadata"]["spadra:panel_asset"]
        for t in ("awning", "fixed", "hopper"):                                   # one sash of the same size: the panel still fits and is kept
            self.cmd("model.set_property", id=self.w, key="operation", value=t)
            self.assertEqual(self.p.model.get(self.w)["metadata"]["spadra:panel_asset"], aid, t)
        self.assertEqual(self.panel_row()["panel"]["state"], "asset")
        self.cmd("model.set_property", id=self.w, key="operation", value="sliding_h")   # two 620 mm sashes: a 1000 mm panel cannot be one of them
        meta = self.p.model.get(self.w)["metadata"]
        self.assertIsNone(meta.get("spadra:panel_asset"))                          # not refused, not left unbuildable: removed, and the change says so
        self.assertIn("does not fit the new sashes", " ".join(meta["spadra:type_notes"]))
        self.assertEqual(self.manifest_assets(), {})
        self.p.undo()
        self.assertEqual(self.p.model.get(self.w)["metadata"]["spadra:panel_asset"], aid)

    def test_each_leaf_of_a_paired_window_can_have_its_own_panel(self):
        self.cmd("model.set_property", id=self.w, key="operation", value="casement")
        self.cmd("model.set_property", id=self.w, key="leaves", value="2")
        generated = world(self.p, self.w)[0]
        r = self.use("panel_plain.sgeo", sash="s1", options={"panel_fit": "contain"})
        verts = world(self.p, self.w)[0]
        asset = [v for v in verts if abs(abs(v[1]) - 0.018) < 1e-9]               # the 60 mm panel scaled by 0.6 is 36 mm deep; the generated glass is 30 mm
        glass = [v for v in verts if abs(abs(v[1]) - 0.015) < 1e-9]
        lo, hi = bounds(asset)
        self.assertEqual([round(lo[0], 6), round(hi[0], 6)], [4.5, 5.1])           # sash ids count from the viewer's left: with the interior on the far face that is the wall's end
        self.assertAlmostEqual(hi[1] - lo[1], 0.036, places=6)
        self.assertAlmostEqual(hi[2] - lo[2], 0.6, places=6)
        self.assertEqual(set(glass), {v for v in generated if v[0] <= 4.5 + 1e-9})      # the other leaf is exactly the generated glass it was
        self.assertEqual(r["changed"], [self.w])
        with self.assertRaises(BadRequest):
            self.use("panel_plain.sgeo", sash="s9")

    def test_a_panel_of_a_paired_window_that_does_not_fit_a_leaf_says_which_leaf(self):
        self.cmd("model.set_property", id=self.w, key="operation", value="casement")
        self.cmd("model.set_property", id=self.w, key="leaves", value="2")
        with self.assertRaises(BadRequest) as c:
            self.use("panel_plain.sgeo", sash="s2")
        self.assertIn("sash s2", str(c.exception))


class Scope(PanelCase):
    def setUp(self):
        super().setUp()
        self.w2 = self.cmd("model.add_window", wall=self.walls[2], offset=2.0, width=1200, height=1200, sill=900)["id"]
        self.w3 = self.cmd("model.add_window", wall=self.walls[2], offset=4.0, width=1200, height=1200, sill=900)["id"]

    def asset_of(self, oid):
        return self.p.model.get(oid)["metadata"].get("spadra:panel_asset")

    def test_instance_scope_changes_only_the_selected_window(self):
        self.use("panel_plain.sgeo", self.w2)
        self.assertEqual([self.asset_of(self.w), self.asset_of(self.w3)], [None, None])
        self.assertIsNotNone(self.asset_of(self.w2))

    def test_type_scope_changes_every_window_of_the_type_that_shared_the_old_panel(self):
        self.use("panel_glazed.sgeo", self.w3)                                    # this one has its own panel already
        r = self.use("panel_plain.sgeo", self.w2, scope="type")
        self.assertEqual(sorted(r["changed"]), sorted([self.w2, self.w]))
        self.assertEqual(r["skipped_with_their_own_panel"], [self.w3])
        self.assertEqual(self.asset_of(self.w), self.asset_of(self.w2))
        self.assertNotEqual(self.asset_of(self.w3), self.asset_of(self.w2))

    def test_several_selected_windows_are_one_step(self):
        depth = len(self.p.undo_stack)
        self.cmd("model.set_panel_asset", ids=[self.w, self.w2, self.w3], data=b64("panel_plain.sgeo"), name="plain.sgeo")
        self.assertEqual(len(self.p.undo_stack), depth + 1)
        self.assertTrue(all(self.asset_of(o) for o in (self.w, self.w2, self.w3)))
        self.p.undo()
        self.assertEqual([self.asset_of(o) for o in (self.w, self.w2, self.w3)], [None] * 3)

    def test_replacing_an_asset_updates_every_user_and_keeps_its_identity(self):
        self.cmd("model.set_panel_asset", ids=[self.w, self.w2], data=b64("panel_plain.sgeo"), name="plain.sgeo")
        aid = self.asset_of(self.w)
        r = self.cmd("model.replace_panel_asset", asset=aid, data=b64("panel_glazed.sgeo"), name="glazed.sgeo")
        self.assertEqual(r["asset"]["revision"], 2)
        self.assertEqual(sorted(r["elements"]), sorted([self.w, self.w2]))
        self.assertEqual(self.asset_of(self.w), aid)
        self.assertEqual(len(world(self.p, self.w)[1]), 24)                     # both windows now carry the two-part panel
        self.assertEqual(len(world(self.p, self.w2)[1]), 24)

    def test_a_replacement_that_does_not_fit_one_of_the_users_changes_nothing(self):
        self.cmd("model.set_panel_asset", ids=[self.w, self.w2], data=b64("panel_plain.sgeo"), name="plain.sgeo")
        aid = self.asset_of(self.w)
        before = (world(self.p, self.w), world(self.p, self.w2), json.dumps(self.p.manifest, sort_keys=True))
        with self.assertRaises(BadRequest):
            self.cmd("model.replace_panel_asset", asset=aid, data=b64("panel_assembly.sgeo"), name="assembly.sgeo")
        self.assertEqual((world(self.p, self.w), world(self.p, self.w2), json.dumps(self.p.manifest, sort_keys=True)), before)


class Persistence(PanelCase):
    def test_the_project_is_portable_with_its_panels(self):
        self.use("panel_asymmetric.sgeo")
        self.cmd("model.set_property", id=self.w, key="operation", value="casement")
        self.cmd("model.set_property", id=self.w, key="show_open", value="open")
        expected = sorted((round(v[0], 5), round(v[1], 5), round(v[2], 5)) for v in world(self.p, self.w)[0])
        aid = next(iter(self.manifest_assets()))
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "a.spadra"
            self.p.save(first)
            second = Path(tmp) / "elsewhere" / "b.spadra"
            second.parent.mkdir()
            shutil.copytree(first, second)                                       # moved to another place: nothing points back at the original file
            shutil.rmtree(first)
            for path in (second,):
                reopened = Project.open(path)
                self.assertEqual(reopened.manifest["panel_assets"][aid]["revision"], 1)
                self.assertEqual(reopened.manifest["panel_assets"][aid]["source"]["sha256"], self.manifest_assets()[aid]["source"]["sha256"])
                got = sorted((round(v[0], 5), round(v[1], 5), round(v[2], 5)) for v in world(reopened, self.w)[0])
                self.assertEqual(got, expected)
                self.assertNotIn(str(FIXTURES), (path / "project.json").read_text(encoding="utf-8"))

    def test_a_project_saved_before_panels_existed_opens_and_is_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.spadra"
            self.p.save(path)
            manifest = json.loads((path / "project.json").read_text(encoding="utf-8"))
            manifest.pop("panel_assets", None)                                    # exactly what an older SPADRA wrote
            (path / "project.json").write_text(json.dumps(manifest), encoding="utf-8")
            reopened = Project.open(path)
            self.assertEqual(reopened.manifest["panel_assets"], {})
            self.assertEqual(sorted(world(reopened, self.w)[0]), sorted(world(self.p, self.w)[0]))

    def test_a_missing_or_damaged_asset_is_shown_and_does_not_break_the_model(self):
        self.use("panel_plain.sgeo")
        aid = next(iter(self.manifest_assets()))
        rec = self.manifest_assets()[aid]
        rec["v"] = rec["v"][:-8]                                                  # damaged buffer
        PA._CACHE.clear()
        self.cmd("model.set_property", id=self.w, key="sill", value=950)        # the wall rebuilds around it: no crash
        row = self.panel_row()
        self.assertEqual(row["panel"]["state"], "damaged")
        self.assertTrue(any(r.get("label") == "Problem" for g in self.p.properties({"model": self.w})["groups"] for r in g["rows"]))
        del self.manifest_assets()[aid]
        self.cmd("model.set_property", id=self.w, key="sill", value=900)
        self.assertEqual(self.panel_row()["panel"]["state"], "missing")
        self.assertEqual(len(world(self.p, self.w)[1]), 12)                       # the generated panel stands in
        self.cmd("model.set_panel_asset", id=self.w, data=b64("panel_plain.sgeo"), name="plain.sgeo")      # Replace: choose the file again
        self.assertEqual(self.panel_row()["panel"]["state"], "asset")


class Schedules(PanelCase):
    def test_the_window_schedule_names_the_hand_panel_and_grid_without_changing_the_numbers(self):
        from applications.SPADRA import documentation as D
        self.cmd("model.set_property", id=self.w, key="operation", value="casement")
        row = next(r for r in D.schedule_data(self.p, "window")["rows"] if r["id"] == self.w)
        self.assertEqual((row["hand"], row["panel"], row["grid"]), ("right", "-", "-"))
        area, width = row["area"], row["width"]
        self.use("panel_plain.sgeo")
        self.cmd("model.set_property", id=self.w, key="grid_enabled", value="off")
        row = next(r for r in D.schedule_data(self.p, "window")["rows"] if r["id"] == self.w)
        self.assertEqual(row["panel"], "panel_plain r1")
        self.assertEqual((row["area"], row["width"]), (area, width))               # glazing quantities are the window's, not the mesh's


class Door(PanelCase):
    def test_a_door_takes_a_custom_leaf_that_swings_about_its_hinge(self):
        door = self.door
        before = volume(self.p, door)
        self.cmd("model.set_property", id=door, key="height", value=1200)
        self.cmd("model.set_property", id=door, key="height", value=2100)
        self.use("panel_plain.sgeo", door, options={"panel_fit": "contain"})
        lo, hi = bounds(world(self.p, door)[0])
        self.assertLessEqual(hi[0] - lo[0], 0.9 + 1e-9)
        self.assertAlmostEqual((hi[2] - lo[2]) / (hi[0] - lo[0]), 1.0, places=6)    # the 1:1 panel keeps its proportions in a 900 × 2100 leaf
        self.assertNotAlmostEqual(volume(self.p, door), before, places=3)
        view = next(v for v in self.p.manifest["views"] if v["kind"] == "plan")
        sym = {i["id"]: i for i in self.p.plan_overlay(view["id"])}[door]["symbol"]
        self.cmd("model.set_property", id=door, key="show_open", value="open")
        opened = world(self.p, door)[0]
        end = (round(sym["leaf_end"][0] / 1000, 4), round(sym["leaf_end"][1] / 1000, 4))
        self.assertIn(end, {(round(v[0], 4), round(v[1], 4)) for v in opened})
        self.cmd("model.flip_wall", id=self.walls[0])
        self.assertEqual(self.panel_row(door)["panel"]["state"], "asset")

    def test_a_door_of_several_leaves_or_a_sliding_door_has_no_single_leaf_and_says_so(self):
        door = self.door
        self.cmd("model.set_property", id=door, key="door_type", value="sliding")
        with self.assertRaises(BadRequest) as c:
            self.use("panel_plain.sgeo", door, options={"panel_fit": "contain"})
        self.assertIn("several leaves or slides", str(c.exception))
        self.assertFalse(any(r.get("type") == "panel_asset" for g in self.p.properties({"model": door})["groups"] for r in g["rows"]))      # no row is offered for it
        self.assertFalse(self.manifest_assets())                                          # a refused import adds nothing to the project

    def test_making_a_door_with_a_panel_slide_removes_the_panel_with_a_note(self):
        door = self.door
        self.use("panel_plain.sgeo", door, options={"panel_fit": "contain"})
        self.assertEqual(self.panel_row(door)["panel"]["state"], "asset")
        self.cmd("model.set_property", id=door, key="door_type", value="sliding")
        self.assertFalse(self.p.model.get(door)["metadata"].get("spadra:panel_asset"))
        self.assertFalse(self.manifest_assets())
        self.assertTrue(self.p.model.get(door)["metadata"].get("spadra:type_notes"))
        self.p.undo()
        self.assertEqual(self.panel_row(door)["panel"]["state"], "asset")                 # one undo restores the door and its panel together


class GenericSetter(PanelCase):
    """The Panel geometry row is applied through the same model.set_property every other row uses (a row's own value is always accepted back)."""

    def test_the_row_value_is_accepted_back_unchanged_for_a_window_and_a_door(self):
        for oid in (self.w, self.door):
            self.use("panel_plain.sgeo", oid, options={"panel_fit": "contain"})
            before = self.p.model.get(oid)["metadata"]["spadra:panel_asset"]
            row = self.panel_row(oid)
            self.cmd("model.set_property", id=oid, key="panel_asset", value=row["value"])
            self.assertEqual(self.p.model.get(oid)["metadata"]["spadra:panel_asset"], before)

    def test_an_empty_value_removes_the_panel_and_an_asset_already_in_the_project_can_be_assigned(self):
        aid = self.use("panel_plain.sgeo")["asset"]
        self.use("panel_plain.sgeo", self.door, options={"panel_fit": "contain"})          # the door keeps the asset in the project while the window lets go of it
        self.cmd("model.set_property", id=self.w, key="panel_asset", value="")
        self.assertEqual(self.panel_row(self.w)["panel"]["state"], "generated")
        self.cmd("model.set_property", id=self.w, key="panel_asset", value=aid)
        self.assertEqual(self.panel_row(self.w)["panel"]["state"], "asset")
        with self.assertRaises(Exception):
            self.cmd("model.set_property", id=self.w, key="panel_asset", value="pa-doesnotexist")
        self.p.undo()
        self.assertEqual(self.panel_row(self.w)["panel"]["state"], "generated")
        self.cmd("model.set_property", id=self.door, key="panel_asset", value="")
        self.assertNotIn(aid["id"] if isinstance(aid, dict) else aid, self.manifest_assets())                                     # nothing holds it any more: it leaves the project with the last user


if __name__ == "__main__":
    unittest.main()
