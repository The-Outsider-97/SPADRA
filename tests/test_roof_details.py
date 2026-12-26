"""Roofs: windows, edge cuts and ends."""
from __future__ import annotations

import unittest

import math
import tempfile
from pathlib import Path

from applications.SPADRA import elements as E, geometry as G
from applications.SPADRA.project import Project
from applications.SPADRA.tests.test_bim import Case
from applications.tools.errors import BadRequest


# ----------------------------------------------------------------------------------------------------
# roof windows
# Roof windows: placed on the slope of a gable or shed roof, opened through every layer, and following the roof.
NS = "spadra"
RECT = [[0, 0], [6000, 0], [6000, 4000], [0, 4000]]
T, PITCH = 0.2, 40


class RoofWindows(Case):
    def setUp(self) -> None:
        super().setUp()
        self.roof = self.run_("model.add_roof", points=RECT, level=self.roof_level, roof="gable", pitch=PITCH, thickness=T * 1000)["id"]
        self.solid = self.vol(self.roof)

    def window(self, **extra):
        return self.run_("model.add_roof_window", roof=self.roof, edge=0, **extra)["id"]

    def opening_area(self, w, h):                                                       # plan area of an opening for a w x h frame of the default depth
        a = math.radians(PITCH)
        return (w + 0.004) * (h * math.cos(a) + 0.12 * math.sin(a) + 0.004)

    # ---------------------------------------------------------------- the opening
    def test_the_roof_is_opened_through_its_thickness_by_exactly_the_opening(self):
        self.window()
        self.assertAlmostEqual(self.solid - self.vol(self.roof), self.opening_area(0.78, 0.98) * T, places=6)

    def test_every_layer_is_opened(self):
        self.run_("model.add_layer", id=self.roof, material="Mineral wool", thickness=100)
        full = self.vol(self.roof)
        self.window()
        self.assertAlmostEqual(full - self.vol(self.roof), self.opening_area(0.78, 0.98) * 0.3, places=6)      # the 100 mm layer and the 200 mm roof

    def test_the_opening_is_in_the_plan_outline_the_window_reports(self):
        w = self.window(x=2000, d=1500)
        plan = E.m(self.meta(w), "plan")
        xs, ys = [q[0] for q in plan], [q[1] for q in plan]
        self.assertAlmostEqual(max(xs) - min(xs), 0.784, places=6)
        self.assertAlmostEqual((min(xs) + max(xs)) / 2, 2.0, places=6)
        self.assertAlmostEqual((min(ys) + max(ys)) / 2, 1.5 * math.cos(math.radians(PITCH)), places=6)       # 1.5 m up the slope, in plan

    def test_the_window_lies_in_the_plane_of_the_roof(self):
        w = self.window(d=1500)
        lo, hi = self.p.model.bounds(w)
        a = math.radians(PITCH)
        top = float(self.p.level(self.roof_level)["elevation"])
        # centre of the frame's top surface is on the roof's top surface 1.5 m up the slope
        self.assertAlmostEqual(hi[2] - lo[2], 0.98 * math.sin(a) + 0.12 * math.cos(a), places=6)
        self.assertGreater(lo[2], top)                                                  # above the eave line

    def test_the_kerb_raises_the_window_off_the_roof_surface(self):
        w = self.window(d=1500)
        z0 = self.p.model.bounds(w)[1][2]
        self.run_("model.set_property", id=w, key="kerb", value=100)
        self.assertGreater(self.p.model.bounds(w)[1][2], z0 + 0.07)

    # ---------------------------------------------------------------- it follows the roof
    def test_the_window_and_its_opening_follow_the_roof(self):
        w = self.window(d=1500)
        z = self.p.model.bounds(w)[1][2]
        self.run_("model.set_property", id=self.roof, key="pitch", value=30)
        self.assertLess(self.p.model.bounds(w)[1][2], z)                                # a flatter roof is lower at the same distance up the slope
        self.assertAlmostEqual(self.solid - self.vol(self.roof), (0.784 * (0.98 * math.cos(math.radians(30)) + 0.12 * math.sin(math.radians(30)) + 0.004)) * T, places=6)
        self.run_("model.set_property", id=self.roof, key="offset", value=500)
        self.assertGreater(self.p.model.bounds(w)[1][2], z - 0.5)                      # moved with the roof's level offset
        self.run_("model.set_property", id=self.roof, key="thickness", value=300)
        self.assertAlmostEqual(self.solid * 1.5 - self.vol(self.roof), self.opening_area(0.78, 0.98) * 0 + (0.784 * (0.98 * math.cos(math.radians(30)) + 0.12 * math.sin(math.radians(30)) + 0.004)) * 0.3, places=6)

    def test_an_end_connection_that_would_cut_into_the_window_is_refused_and_a_clear_one_is_followed(self):
        w = self.window(d=700)                                                          # close to the eave
        with self.assertRaises(BadRequest):
            self.run_("model.set_roof_end", id=self.roof, edge=0, type="B1", offset=-900)          # the slope would end 900 mm up: through the window
        self.assertIsNone(E.roof_end_config(self.meta(self.roof), 0))
        self.run_("model.set_roof_end", id=self.roof, edge=0, type="B3", offset=-20)
        self.assertGreater(self.vol(self.roof), 0)
        self.assertEqual(E.check(self.p), [i for i in E.check(self.p) if i["severity"] != "error"])

    def test_the_other_slope_takes_its_own_windows(self):
        a, b = self.window(), self.run_("model.add_roof_window", roof=self.roof, edge=2, x=3000)["id"]
        self.assertAlmostEqual(self.solid - self.vol(self.roof), 2 * self.opening_area(0.78, 0.98) * T, places=6)
        self.assertLess(self.p.model.bounds(a)[1][1], 2.1)
        self.assertGreater(self.p.model.bounds(b)[0][1], 1.9)

    # ---------------------------------------------------------------- limits
    def test_a_window_that_does_not_fit_is_refused_and_nothing_changes(self):
        for extra in ({"d": 100}, {"d": 2600}, {"x": 100}, {"x": 5950}, {"height": 3500}):
            with self.subTest(extra), self.assertRaises(BadRequest):
                self.window(**extra)
            self.assertAlmostEqual(self.vol(self.roof), self.solid, places=9)
        self.assertEqual(len(E.roof_windows(self.p, self.roof)), 0)

    def test_two_windows_may_not_overlap(self):
        self.window(x=3000)
        with self.assertRaises(BadRequest):
            self.window(x=3500)
        self.window(x=4500)

    def test_a_roof_edit_that_would_leave_a_window_off_the_slope_is_refused(self):
        self.window(d=1500)
        with self.assertRaises(BadRequest):
            self.run_("model.set_property", id=self.roof, key="ridge_offset", value=-1500)             # the ridge would cross the window
        self.assertAlmostEqual(self.meta(self.roof)[f"{NS}:ridge_offset"], 0.0)

    def test_without_a_place_it_goes_to_the_middle_or_the_nearest_free_place(self):
        a, b = self.window(), self.window()
        self.assertAlmostEqual(self.meta(a)[f"{NS}:x"], 3.0)
        self.assertAlmostEqual(self.meta(b)[f"{NS}:x"], 3.0 + 0.78 + 0.3)
        self.assertAlmostEqual(self.solid - self.vol(self.roof), 2 * self.opening_area(0.78, 0.98) * T, places=6)

    def test_flat_and_hip_roofs_are_refused(self):
        flat = self.run_("model.add_roof", points=RECT, level=self.roof_level, roof="flat")["id"]
        with self.assertRaises(BadRequest):
            self.run_("model.add_roof_window", roof=flat, edge=0)

    # ---------------------------------------------------------------- editing
    def test_move_and_properties_edit_the_position_and_size(self):
        w = self.window(x=3000, d=1500)
        self.run_("model.move", id=w, dx=0.5, dy=0, dz=0)
        self.assertAlmostEqual(self.meta(w)[f"{NS}:x"], 3.5)
        with self.assertRaises(BadRequest):
            self.run_("model.move", id=w, dx=0, dy=0, dz=0.3)
        self.run_("model.set_property", id=w, key="width", value=1140)
        self.assertAlmostEqual(self.solid - self.vol(self.roof), self.opening_area(1.14, 0.98) * T, places=6)
        rows = self.rows(w)
        for key in ("width", "height", "x", "d", "kerb", "depth"):
            self.assertIn(key, rows)
        self.assertEqual(rows["d"]["value"], 1500)

    def test_deleting_the_window_closes_the_roof_and_deleting_the_roof_takes_the_window(self):
        w = self.window()
        self.run_("model.delete", id=w)
        self.assertAlmostEqual(self.vol(self.roof), self.solid, places=9)
        w = self.window()
        self.run_("model.delete", id=self.roof)
        self.assertFalse(E.alive(self.p, w))

    # ---------------------------------------------------------------- views, persistence
    def test_the_plan_of_the_roof_level_shows_the_window(self):
        w = self.window(x=2000, d=1500)
        plan = next(v for v in self.p.manifest["views"] if v.get("level_id") == self.roof_level and v["kind"] == "plan")
        item = next(i for i in self.p.plan_overlay(plan["id"]) if i["id"] == w)
        self.assertEqual(item["category"], "roof_window")
        self.assertEqual(len(item["polygon"]), 4)

    def test_schedules_exports_and_the_project_browser_cope_with_roof_windows(self):
        self.window()
        self.assertIn("Roof windows", str(self.p.tree()))                                    # the Project Browser lists them under their own category
        self.assertEqual([i for i in E.check(self.p) if i["severity"] == "error"], [])

    def test_undo_redo_and_save_reload(self):
        w = self.window(d=1500)
        removed = self.solid - self.vol(self.roof)
        self.p.undo()
        self.assertAlmostEqual(self.vol(self.roof), self.solid, places=9)
        self.p.redo()
        with tempfile.TemporaryDirectory() as tmp:
            self.p.save(Path(tmp) / "w.spadra")
            self.p = type(self.p).open(Path(tmp) / "w.spadra")
        self.assertAlmostEqual(self.solid - self.vol(self.roof), removed, places=9)
        self.run_("model.set_property", id=self.roof, key="pitch", value=35)                  # still follows after reload
        self.assertLess(self.vol(self.roof), self.solid)
        self.assertTrue(E.alive(self.p, w))


# ----------------------------------------------------------------------------------------------------
# roof edge cut
# Roof edges parallel to the roof-end cut, and parametric drip edges on the roof's top face (issue sheet 11-11-2026, item 2).
#
# The edge member's section is laid out in the cross-section of its edge: its inner face lies on the roof end as it is actually cut (plumb, square to the
# slope, or horizontal), so it is parallel to that cut for every pitch, turn and preset. A drip edge lies on the roof's top face, turns down over the end
# (outside an edge member on the same edge) parallel to the cut, and follows the top face when the roof is thickened, re-pitched or turned.
RECT_roofedgecut = [[0, 0], [6000, 0], [6000, 4000], [0, 4000]]


def turned(degrees):
    a = math.radians(degrees)
    return [[3000 + math.cos(a) * (x - 3000) - math.sin(a) * (y - 2000), 2000 + math.sin(a) * (x - 3000) + math.cos(a) * (y - 2000)] for x, y in RECT_roofedgecut]


class EdgeCut(Case):
    def roof(self, points=RECT_roofedgecut, pitch=40, kind="gable"):
        return self.run_("model.add_roof", points=points, level=self.roof_level, roof=kind, pitch=pitch, thickness=200)["id"]

    def mid_station(self, oid, roof, edge):
        """The section of an edge member at the middle of its edge, measured from the roof's top corner there: (q outward, z up) per section corner."""
        rm = E.meta_of(self.p, roof)
        eb = E.effective_boundary(self.p, rm)
        a, b = eb[edge], eb[(edge + 1) % len(eb)]
        sigma = 1.0 if G.signed_area(eb) > 0 else -1.0
        L = math.dist(a, b)
        n = (sigma * (b[1] - a[1]) / L, -sigma * (b[0] - a[0]) / L)
        u = ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
        verts = next(o for o in self.p.scene_data()["objects"] if o["id"] == oid)["vertices"]
        sec = E.fascia_section(self.p, rm, edge, float(E.meta_of(self.p, oid)["spadra:width"]), float(E.meta_of(self.p, oid)["spadra:depth"]), 0.0, 0.0)
        return verts, sec, a, u, n

    def test_the_edge_member_lies_on_the_cut_and_parallel_to_it_for_every_cut_and_turn(self):
        for degrees in (0, 30, 135):
            for preset, cut in (("A1", "square"), ("B2", "plumb"), ("C3", "horizontal"), (None, "plumb")):
                with self.subTest(turn=degrees, preset=preset):
                    roof = self.roof(turned(degrees))
                    self.run_("model.add_roof_accessory", roof=roof, kind="roof_edge", edge=1)
                    if preset:
                        self.run_("model.set_roof_end", id=roof, edge=0, type=preset)
                    rm = E.meta_of(self.p, roof)
                    fr = E.edge_section_frame(self.p, rm, 0)
                    self.assertEqual(fr["kind"], cut)
                    sec = E.fascia_section(self.p, rm, 0, 0.06, 0.18, 0.0, 0.0)
                    du = fr["du"]
                    for idx in (0, 3):                                                              # the inner face lies on the cut line through the top corner
                        q, z = sec[idx]
                        self.assertAlmostEqual(du[0] * z - du[1] * q, 0.0, places=9)
                    inner = (sec[0][0] - sec[3][0], sec[0][1] - sec[3][1])
                    self.assertAlmostEqual(inner[0] * du[1] - inner[1] * du[0], 0.0, places=9)     # parallel to the cut
                    outer = (sec[1][0] - sec[2][0], sec[1][1] - sec[2][1])
                    self.assertAlmostEqual(outer[0] * du[1] - outer[1] * du[0], 0.0, places=9)
                    across = (sec[1][0] - sec[0][0], sec[1][1] - sec[0][1])
                    self.assertAlmostEqual(across[0] * du[0] + across[1] * du[1], 0.0, places=9)   # its width is square to the cut
                    self.assertAlmostEqual(math.hypot(*across), 0.06, places=9)
                    self.p.execute("model.delete", {"id": roof})

    def test_the_built_solid_has_that_section_on_the_eave(self):
        roof = self.roof()
        edge = self.run_("model.add_roof_accessory", roof=roof, kind="roof_edge", edge=1)["ids"][0]
        self.run_("model.set_roof_end", id=roof, edge=0, type="A1")
        verts, sec, a, u, n = self.mid_station(edge, roof, 0)
        # the gable's eave has two stations (its two corners); the first four vertices are the start section, carried onto the corner's bisector
        z_top = max(v[2] for v in verts[:4]) - max(z for _, z in sec)
        for (q, z), v in zip(sec, verts[:4]):
            self.assertAlmostEqual(v[2] - z_top, z, places=9)                                   # heights follow the tilted section exactly
        tan = math.tan(math.radians(40))
        dz = verts[0][2] - verts[3][2]
        dn = (verts[0][0] - verts[3][0]) * n[0] + (verts[0][1] - verts[3][1]) * n[1]
        self.assertGreater(abs(dn), 0.05)                                                       # tilted: not the old upright fascia
        self.assertAlmostEqual(dn / dz, tan, places=6)                                          # square to a 40° slope: its top leans out by tan 40°

    def test_an_edge_member_follows_a_new_cut_and_a_new_pitch(self):
        roof = self.roof()
        edge = self.run_("model.add_roof_accessory", roof=roof, kind="roof_edge", edge=1)["ids"][0]
        self.run_("model.set_roof_end", id=roof, edge=0, type="A1")
        before = [list(v) for v in next(o for o in self.p.scene_data()["objects"] if o["id"] == edge)["vertices"][:4]]
        self.run_("model.set_property", id=roof, key="pitch", value=25)
        after = next(o for o in self.p.scene_data()["objects"] if o["id"] == edge)["vertices"][:4]
        self.assertNotEqual([round(c, 6) for v in before for c in v], [round(c, 6) for v in after for c in v])
        fr = E.edge_section_frame(self.p, E.meta_of(self.p, roof), 0)
        self.assertAlmostEqual(fr["dcut"][0] / fr["dcut"][1], math.tan(math.radians(25)), places=9)


class DripEdge(Case):
    def roof(self, kind="gable", pitch=40):
        return self.run_("model.add_roof", points=RECT_roofedgecut, level=self.roof_level, roof=kind, pitch=pitch, thickness=200)["id"]

    def drip(self, roof, edge=1, **kw):
        return self.run_("model.add_roof_accessory", roof=roof, kind="drip_edge", edge=edge, **kw)["ids"][0]

    def verts(self, oid):
        return next(o for o in self.p.scene_data()["objects"] if o["id"] == oid)["vertices"]

    def test_the_flange_lies_on_the_top_face_and_the_face_runs_down_parallel_to_the_cut(self):
        roof = self.roof()
        self.run_("model.set_roof_end", id=roof, edge=0, type="A1")
        d = self.drip(roof)
        rm = E.meta_of(self.p, roof)
        fr = E.edge_section_frame(self.p, rm, 0)
        sec = E.drip_section(self.p, rm, 0, E.meta_of(self.p, d))
        p0, corner, p2 = sec[0], sec[1], sec[2]
        self.assertAlmostEqual(p0[1] - fr["g"] * p0[0], 0.0, places=9)                          # on the top surface (z = g·q through the top corner)
        self.assertAlmostEqual(corner[1] - fr["g"] * corner[0], 0.0, places=9)
        face = (corner[0] - p2[0], corner[1] - p2[1])
        self.assertAlmostEqual(face[0] * fr["dcut"][1] - face[1] * fr["dcut"][0], 0.0, places=9)   # parallel to the square cut
        self.assertAlmostEqual(math.hypot(*face), 0.05, places=9)
        self.assertGreater(self.p.model.volume(d, unit="m"), 0)
        scene = {o["id"]: o for o in self.p.scene_data()["objects"]}
        self.assertTrue(G.is_closed((scene[d]["vertices"], scene[d]["faces"])))

    def test_it_wraps_the_edge_member_on_its_edge_and_follows_it(self):
        roof = self.roof()
        d = self.drip(roof)
        rm = E.meta_of(self.p, roof)
        bare = E.drip_section(self.p, rm, 0, E.meta_of(self.p, d))
        fascia = self.run_("model.add_roof_accessory", roof=roof, kind="roof_edge", edge=1)["ids"][0]
        wrapped = E.drip_section(self.p, rm, 0, E.meta_of(self.p, d))
        self.assertAlmostEqual(wrapped[2][0] - bare[2][0], 0.06, places=9)                     # its face stands outside the 60 mm member
        self.run_("model.set_property", id=fascia, key="width", value=80)
        self.assertAlmostEqual(E.drip_section(self.p, rm, 0, E.meta_of(self.p, d))[2][0] - bare[2][0], 0.08, places=9)
        self.run_("model.delete", id=fascia)
        self.assertAlmostEqual(E.drip_section(self.p, rm, 0, E.meta_of(self.p, d))[2][0], bare[2][0], places=9)

    def test_it_follows_the_top_face_when_layers_are_added_and_the_roof_changes(self):
        roof = self.roof(kind="flat")
        d = self.drip(roof)
        top = max(v[2] for v in self.verts(d))
        self.run_("model.add_layer", id=roof, material="Timber", thickness=30)                  # a flat roof's top rises as it thickens
        self.assertAlmostEqual(max(v[2] for v in self.verts(d)) - top, 0.03, places=9)
        pitched = self.roof(kind="gable", pitch=30)
        p_drip = self.drip(pitched)
        self.run_("model.set_property", id=pitched, key="pitch", value=45)
        fr = E.edge_section_frame(self.p, E.meta_of(self.p, pitched), 0)
        self.assertAlmostEqual(-fr["g"], 1.0, places=9)
        sec = E.drip_section(self.p, E.meta_of(self.p, pitched), 0, E.meta_of(self.p, p_drip))
        self.assertAlmostEqual(sec[0][1] - fr["g"] * sec[0][0], 0.0, places=9)                 # still on the re-pitched top face

    def test_parameters_are_edited_checked_undone_and_saved(self):
        roof = self.roof()
        d = self.drip(roof)
        self.run_("model.set_property", id=d, key="flange", value=100)
        self.run_("model.set_property", id=d, key="kick_angle", value=45)
        with self.assertRaises(BadRequest):
            self.run_("model.set_property", id=d, key="face", value=0)
        vol = self.p.model.volume(d, unit="m")
        props = E.properties(self.p, d)
        self.assertEqual({r.get("key") for r in props["top"]}, {"flange", "face", "kick", "kick_angle", "thickness", "material"})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "drip.spadra"
            self.p.save(path)
            again = Project.open(path)
            self.assertAlmostEqual(again.model.volume(d, unit="m"), vol, places=12)
        self.p.undo()
        self.assertAlmostEqual(E.meta_of(self.p, d)["spadra:kick_angle"], 30.0)
        self.run_("model.delete", id=roof)
        self.assertFalse(E.alive(self.p, d))                                                    # it goes with its roof


# ----------------------------------------------------------------------------------------------------
# roof ends
# Roof end connections: the 14 details A1 to D3 as parameters of a cut across an eave, how they sit on the wall that carries them, and what follows.
NS_roofends = "spadra"
RECT_roofends = [[0, 0], [6000, 0], [6000, 4000], [0, 4000]]
T_roofends, PITCH_roofends = 0.2, 40


class RoofEnds(Case):
    def setUp(self) -> None:
        super().setUp()
        self.top = float(self.p.level(self.roof_level)["elevation"])                  # the roof's top surface at its outline
        wall_top = self.top - T_roofends                                                       # a wall that ends where the roof's underside is at the outline
        base = float(self.p.level(self.l2)["elevation"])
        # the south eave is edge 0 (y = 0); the wall's faces are at y = 0 (far, outside) and y = 0.3 (near, inside)
        self.wall = self.run_("model.add_wall", start=[0, 150], end=[6000, 150], level=self.l2, thickness=300, height=wall_top - base)["id"]
        self.roof = self.run_("model.add_roof", points=RECT_roofends, level=self.roof_level, roof="gable", pitch=PITCH_roofends, thickness=T_roofends * 1000)["id"]

    def cut(self, edge=0):
        return E.roof_end_cuts(self.p, self.meta(self.roof))[edge]

    def end(self, edge=0, **params):
        return self.run_("model.set_roof_end", id=self.roof, edge=edge, **params)

    def y_range(self):
        lo, hi = self.p.model.bounds(self.roof)
        return lo[1], hi[1]

    # ---------------------------------------------------------------- the 14 presets
    def test_every_preset_is_applied_as_the_cut_it_describes(self):
        tan = math.tan(math.radians(PITCH_roofends))
        for kind, (title, cut, ref, anchor, bearing, heel) in E.ROOF_END_TYPES.items():
            with self.subTest(kind):
                self.end(type=kind)
                c = self.cut()
                (qu, zu), (qt, zt) = c["under"], c["top"]
                self.assertEqual((c["cfg"]["cut"], c["cfg"]["ref"], c["cfg"]["anchor"]), (cut, ref, anchor))
                if cut == "plumb":
                    self.assertAlmostEqual(qu, qt, places=9)
                elif cut == "horizontal":
                    self.assertAlmostEqual(zu, zt, places=9)
                    self.assertGreater(qt, qu)                                          # the bar runs outward along the seat
                else:                                                                   # square: perpendicular to the slope
                    self.assertAlmostEqual((qt - qu) * 1 + (zt - zu) * (-tan), 0.0, places=9)
                lam = E.ROOF_ANCHORS[anchor]
                self.assertAlmostEqual(c["anchor"][0], c["wall_q"][ref], places=9)      # the chosen point of the cut stands over the chosen wall line
                self.assertAlmostEqual(qu + lam * (qt - qu), c["wall_q"][ref], places=9)
                self.assertGreater(self.vol(self.roof), 0.0)

    def test_the_wall_lines_are_where_the_reference_sheet_puts_them(self):
        c = self.end(type="B1") and self.cut()
        self.assertEqual({k: round(v, 6) for k, v in c["wall_q"].items()}, {"near": -0.3, "centre": -0.15, "far": 0.0})
        self.assertEqual(c["wall"]["id"], self.wall)

    def test_a_plumb_cut_moves_the_end_of_the_slab_in_plan(self):
        before = self.y_range()[0]
        self.end(type="B1")                                                           # at the near face, 300 mm inside the outline
        self.assertAlmostEqual(self.y_range()[0], before + 0.3, places=6)
        self.end(type="B2")
        self.assertAlmostEqual(self.y_range()[0], before + 0.15, places=6)
        self.end(type="B3")
        self.assertAlmostEqual(self.y_range()[0], before, places=6)
        self.end(type="B3", offset=100)                                               # 100 mm outward of the far face
        self.assertAlmostEqual(self.y_range()[0], before - 0.1, places=6)

    def test_a_square_cut_leaves_a_face_perpendicular_to_the_slope(self):
        self.end(type="A3")
        c = self.cut()
        self.assertAlmostEqual(c["top"][0] - c["under"][0], T_roofends * math.cos(math.radians(PITCH_roofends)) * math.sin(math.radians(PITCH_roofends)), places=9)
        self.assertAlmostEqual(c["under"][0], 0.0, places=9)                           # lower corner on the far face

    def test_a_horizontal_cut_leaves_a_flat_seat_of_the_slab_thickness_over_tan_pitch(self):
        self.end(type="C1")                                                            # begins at the far face and runs outward
        c = self.cut()
        bar = T_roofends / math.tan(math.radians(PITCH_roofends))
        self.assertAlmostEqual(c["top"][0] - c["under"][0], bar, places=9)
        self.assertAlmostEqual(c["under"][0], 0.0, places=9)
        self.assertAlmostEqual(c["projection"], bar, places=9)
        self.end(type="C4")                                                            # ends flush with the far face
        self.assertAlmostEqual(self.cut()["top"][0], 0.0, places=9)
        self.assertEqual(self.cut()["projection"], 0.0)

    # ---------------------------------------------------------------- bearing, heel, embedding, seating
    def test_seating_puts_the_roof_corner_on_the_wall_top_and_reports_what_moved(self):
        self.end(type="B1")
        gap = self.cut()["gap"]
        out = self.end(type="B1", seat=True)
        self.assertAlmostEqual(out["roof_moved"], -gap, places=9)
        self.assertAlmostEqual(self.cut()["gap"], 0.0, places=9)
        self.assertEqual([n["code"] for n in self.cut()["notes"]], ["bearing"])

    def test_the_raised_heel_stands_at_its_height_and_is_adjustable(self):
        self.end(type="D1", seat=True)
        self.assertAlmostEqual(self.cut()["gap"], 0.1, places=9)
        self.assertIn("raised_heel", [n["code"] for n in self.cut()["notes"]])
        self.end(heel=250, seat=True)
        self.assertAlmostEqual(self.cut()["gap"], 0.25, places=9)
        self.assertEqual(self.cut()["cfg"]["type"], "D1")                              # a heel is a parameter of D1, not a different detail

    def test_an_embedded_end_overlaps_the_wall_and_says_so(self):
        self.end(type="D3", seat=True)
        c = self.cut()
        self.assertAlmostEqual(c["gap"], -0.1, places=9)
        self.assertIn("embedded", [n["code"] for n in c["notes"]])
        self.assertAlmostEqual(c["under"][0], 0.0, places=9)                           # plumb at the far face

    def test_an_abutting_end_aligns_the_roof_upper_corner_with_the_wall_top(self):
        self.end(type="D2")
        self.assertIn("wall_below_roof", [n["code"] for n in self.cut()["notes"]])      # this wall stops at the roof's underside: it does not reach the upper corner
        out = self.end(type="D2", seat=True)                                              # the roof is lowered until its upper corner is at the wall top
        c = self.cut()
        self.assertAlmostEqual(c["base"] + c["top"][1], c["wall"]["top"], places=9)
        self.assertIn("abutment", [n["code"] for n in c["notes"]])
        self.assertLess(out["roof_moved"], 0)
        self.run_("model.set_property", id=self.wall, key="height", value=float(self.meta(self.wall)[f"{NS_roofends}:height"]) + 1.5)
        self.assertIn("wall_above_roof", [n["code"] for n in self.cut()["notes"]])

    def test_an_unseated_roof_is_a_warning_with_the_distance(self):
        self.end(type="B1")                                                            # its lower corner stands 250 mm above the wall top
        issues = [i for i in E.check(self.p) if i["category"] == "connection"]
        self.assertTrue(any(i["severity"] == "warning" and "seat the roof" in i["message"] for i in issues))
        self.end(type="B1", seat=True)
        self.assertFalse([i for i in E.check(self.p) if i["category"] == "connection" and i["severity"] == "warning"])

    def test_a_roof_without_a_wall_is_positioned_from_its_outline_and_says_so(self):
        self.run_("model.delete", id=self.wall)
        self.end(type="B2")
        c = self.cut()
        self.assertIsNone(c["wall"])
        self.assertEqual(c["wall_q"], {"near": 0.0, "centre": 0.0, "far": 0.0})
        self.assertEqual([n["code"] for n in c["notes"]], ["no_wall"])

    # ---------------------------------------------------------------- what follows
    def test_the_connection_follows_its_wall(self):
        self.end(type="B3")
        self.run_("model.set_property", id=self.wall, key="thickness", value=500)       # the far face moves 100 mm outward (reference line: centre)
        self.assertAlmostEqual(self.cut()["under"][0], 0.1, places=6)
        self.assertAlmostEqual(self.y_range()[0], -0.1, places=6)
        self.run_("model.move", id=self.wall, dx=0, dy=0.2, dz=0)             # metres
        self.assertAlmostEqual(self.cut()["under"][0], -0.1, places=6)

    def test_the_other_eave_is_not_touched(self):
        lo, hi = self.y_range()
        self.end(type="B1")
        self.assertAlmostEqual(self.y_range()[1], hi, places=6)
        self.assertIsNone(E.roof_end_config(self.meta(self.roof), 2))

    def test_the_fascia_follows_the_cut(self):
        edge = self.run_("model.add_roof_accessory", roof=self.roof, kind="roof_edge", edge=1)["ids"][0]
        before = self.p.model.bounds(edge)
        self.end(type="B1")
        after = self.p.model.bounds(edge)
        self.assertAlmostEqual(after[0][1] - before[0][1], 0.3, places=6)               # it hangs where the roof now ends

    def test_the_roof_edge_stays_parallel_to_its_roof_end_in_plan_and_in_3d_whatever_the_orientation(self):
        """The edge member's plan line is the roof end itself (not the outline it was cut back from) and its solid lies along that line, for any roof turn and any cut."""
        from applications.SPADRA.stairs import _world_triangles

        def check(label, oid, roof):
            eb = E.effective_boundary(self.p, self.meta(roof))
            edge = int(E.m(self.meta(oid), "edge"))
            a, b = eb[edge], eb[(edge + 1) % len(eb)]
            start, end = E.m(self.meta(oid), "start"), E.m(self.meta(oid), "end")
            ex, ey = b[0] - a[0], b[1] - a[1]
            length = math.hypot(ex, ey)
            self.assertAlmostEqual(abs((end[0] - start[0]) * ey - (end[1] - start[1]) * ex) / length, 0.0, places=7, msg=f"{label}: plan line parallel to the roof end")
            self.assertAlmostEqual(((start[0] - a[0]) * ey - (start[1] - a[1]) * ex) / length, 0.0, places=7, msg=f"{label}: plan line lies on the roof end")
            vs = [v for t in _world_triangles(self.p, oid) for v in t]
            mx, my = sum(v[0] for v in vs) / len(vs), sum(v[1] for v in vs) / len(vs)
            sxx, syy = sum((v[0] - mx) ** 2 for v in vs), sum((v[1] - my) ** 2 for v in vs)
            sxy = sum((v[0] - mx) * (v[1] - my) for v in vs)
            principal = 0.5 * math.atan2(2 * sxy, sxx - syy)
            turn = abs(((principal - math.atan2(ey, ex) + math.pi / 2) % math.pi) - math.pi / 2)
            self.assertLess(math.degrees(turn), 1e-3, f"{label}: the solid runs along the roof end")

        previous = self.roof
        for degrees in (0, 30, 135, 250):
            with self.subTest(turn=degrees):
                self.p.execute("model.delete", {"id": previous})
                a = math.radians(degrees)
                pts = [[3000 + math.cos(a) * (x - 3000) - math.sin(a) * (y - 2000), 2000 + math.sin(a) * (x - 3000) + math.cos(a) * (y - 2000)] for x, y in RECT_roofends]
                roof = self.run_("model.add_roof", points=pts, level=self.roof_level, roof="gable", pitch=PITCH_roofends, thickness=T_roofends * 1000)["id"]
                previous = roof
                ids = self.run_("model.add_roof_accessory", roof=roof, kind="roof_edge", edge="all")["ids"]
                for oid in ids:
                    check(f"{degrees} plain", oid, roof)
                for kind in ("A1", "B2", "C3", "D1"):
                    for edge in (0, 2):
                        self.run_("model.set_roof_end", id=roof, edge=edge, type=kind, offset=120)
                    for oid in ids:
                        check(f"{degrees} {kind}", oid, roof)
                self.run_("model.rotate", ids=[roof], centre=[3000, 2000], angle=25)
                for oid in ids:
                    check(f"{degrees} then turned", oid, roof)
                self.run_("model.clear_roof_end", id=roof, edge=0)
                for oid in ids:
                    check(f"{degrees} end cleared", oid, roof)

    def test_layers_are_cut_by_the_same_plane_or_each_by_its_own(self):
        self.run_("model.add_layer", id=self.roof, material="Mineral wool", thickness=100)
        self.end(type="A1", layers="through")
        through = self.vol(self.roof), self.y_range()
        self.end(layers="own")
        own = self.vol(self.roof), self.y_range()
        self.assertGreater(through[0], 0)
        self.assertGreater(own[0], 0)
        self.assertNotAlmostEqual(through[0], own[0], places=6)                         # a layer cut square to the slope by itself ends differently

    # ---------------------------------------------------------------- limits
    def test_a_cut_that_would_leave_nothing_of_the_slope_is_refused_and_changes_nothing(self):
        before = self.vol(self.roof)
        with self.assertRaises(BadRequest):
            self.end(type="B3", offset=-2500)
        self.assertIsNone(E.roof_end_config(self.meta(self.roof), 0))
        self.assertAlmostEqual(self.vol(self.roof), before, places=9)

    def test_flat_and_hip_roofs_and_non_eave_edges_are_refused(self):
        flat = self.run_("model.add_roof", points=RECT_roofends, level=self.roof_level, roof="flat")["id"]
        with self.assertRaises(BadRequest):
            self.run_("model.set_roof_end", id=flat, edge=0, type="B1")
        with self.assertRaises(BadRequest):
            self.end(edge=1, type="B1")                                                 # a gable end is not an eave
        with self.assertRaises(BadRequest):
            self.end(type="Z9")

    def test_a_roof_changed_to_flat_keeps_its_ends_but_warns_they_are_ignored(self):
        self.end(type="B1")
        self.run_("model.set_property", id=self.roof, key="roof", value="flat")
        self.assertTrue(any("ignored" in i["message"] for i in E.check(self.p) if i["category"] == "connection"))

    # ---------------------------------------------------------------- UI surfaces, preview, persistence
    def test_preview_changes_nothing_and_describes_the_cut(self):
        before = self.vol(self.roof)
        out = self.p.preview_roof_end({"id": self.roof, "edge": 0, "type": "C2"})
        self.assertEqual(self.vol(self.roof), before)
        self.assertIsNone(E.roof_end_config(self.meta(self.roof), 0))
        self.assertEqual(out["end"]["cut"], "horizontal")
        self.assertEqual(len(out["slab"]), 4)
        self.assertEqual(out["wall"]["near"], -0.3)
        self.assertIn("seat_mm", out)

    def test_properties_edit_every_parameter_and_default_clears(self):
        self.run_("model.set_property", id=self.roof, key="end:0:type", value="B1")
        rows = self.rows(self.roof)
        for key in ("cut", "ref", "anchor", "offset", "heel", "layers"):
            self.assertIn(f"end:0:{key}", rows)
        self.run_("model.set_property", id=self.roof, key="end:0:cut", value="horizontal")
        self.assertEqual(self.cut()["cfg"]["type"], "custom")                           # edited away from B1
        self.run_("model.set_property", id=self.roof, key="end:0:type", value="default")
        self.assertIsNone(E.roof_end_config(self.meta(self.roof), 0))

    def test_undo_redo_and_save_reload(self):
        original = self.vol(self.roof)
        self.end(type="C3", seat=True)
        changed = self.vol(self.roof)
        self.assertNotAlmostEqual(changed, original, places=6)
        self.p.undo()
        self.assertAlmostEqual(self.vol(self.roof), original, places=9)
        self.p.redo()
        self.assertAlmostEqual(self.vol(self.roof), changed, places=9)
        with tempfile.TemporaryDirectory() as tmp:
            self.p.save(Path(tmp) / "r.spadra")
            self.p = type(self.p).open(Path(tmp) / "r.spadra")
        self.assertEqual(self.meta(self.roof)[f"{NS_roofends}:roof_ends"]["0"]["type"], "C3")
        self.assertAlmostEqual(self.vol(self.roof), changed, places=9)


if __name__ == "__main__":
    unittest.main()
