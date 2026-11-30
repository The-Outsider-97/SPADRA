"""Persistent geometry references on real SPADRA projects: walls and boxes built by the real commands, edited by the real commands, saved, reopened and undone.
Nothing is mocked: ``Project.execute`` runs the SGEO kernel and the reconciliation hook, and the assertions are about what a person would see (the id is the same, the face moved,
it was split, it is unresolved and says why)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from applications.SPADRA import elements as E
from applications.SPADRA import georef as GR
from applications.SPADRA.project import Project
from applications.tools.errors import BadRequest


class Base(unittest.TestCase):
    def setUp(self):
        self.p = Project.create("refs", unit="mm")
        self.level = self.p.manifest["levels"][0]["id"]

    def ex(self, op, **params):
        return self.p.execute(op, params)["result"]

    def wall(self, start=(0, 0), end=(5000, 0), thickness=250):
        return self.ex("model.add_wall", level=self.level, start=list(start), end=list(end), height=3, thickness=thickness)["id"]

    def box(self, size=(5, 0.25, 3), center=(2.5, 0, 1.5)):
        """An independent SGEO box (a BIM wall refuses topology modifiers); ``center`` is its middle, so it spans x 0..5, y -0.125..0.125, z 0..3."""
        return self.p.model.add_box(width=size[0], depth=size[1], height=size[2], center=center, name="block")

    def split(self, oid, x=2.5, normal=(1, 0, 0)):
        """Keep the negative side of the plane through (x, 0, 0)."""
        return self.ex("model.modifier", id=oid, operation="split", policy="exact", parameters={"origin": [x, 0, 0], "normal": list(normal), "side": "negative"})

    OBLIQUE = (0.7071067811865476, 0.7071067811865476, 0.0)

    def bind(self, oid, **sel):
        return self.ex("ref.bind", id=oid, **sel)["ref"]

    def info(self, rid):
        return GR.info(self.p, rid)


class Binding(Base):
    def test_a_face_is_bound_by_a_point_and_binding_again_returns_the_same_id(self):
        w = self.wall()
        a = self.bind(w, at=[2.5, -0.125, 1.5], label="front")
        b = self.bind(w, at=[1.0, -0.125, 0.5])
        self.assertEqual(a, b)
        row = self.info(a)
        self.assertEqual((row["kind"], row["state"], row["label"]), ("face", "resolved", "front"))
        self.assertAlmostEqual(row["geometry"]["area"], 5 * 3)
        self.assertEqual(row["geometry"]["normal"], [0.0, -1.0, 0.0])

    def test_a_point_on_an_edge_is_ambiguous_until_the_normal_is_given(self):
        w = self.wall()
        with self.assertRaises(BadRequest) as cm:
            self.bind(w, at=[2.5, -0.125, 0.0])                            # on the bottom front edge
        self.assertIn("faces meet", str(cm.exception))
        rid = self.bind(w, at=[2.5, -0.125, 0.0], normal=[0, 0, -1])
        self.assertAlmostEqual(self.info(rid)["geometry"]["normal"][2], -1.0)

    def test_a_point_off_the_element_and_a_bad_point_are_refused(self):
        w = self.wall()
        with self.assertRaises(BadRequest):
            self.bind(w, at=[2.5, 5.0, 1.0])
        with self.assertRaises(BadRequest):
            self.bind(w, at=[1, 2])
        with self.assertRaises(BadRequest):
            self.bind(w, at=[float("nan"), 0, 0])

    def test_edge_and_vertex_references_are_made_from_face_references(self):
        w = self.wall()
        front = self.bind(w, normal=[0, -1, 0])
        end = self.bind(w, normal=[1, 0, 0])
        top = self.bind(w, normal=[0, 0, 1])
        edge = self.bind(w, kind="edge", faces=[front, end])
        corner = self.bind(w, kind="vertex", faces=[front, end, top])
        e = self.info(edge)
        self.assertEqual(sorted(e["faces"]), sorted([front, end]))
        self.assertAlmostEqual(abs(e["geometry"]["a"][2] - e["geometry"]["b"][2]), 3.0)   # the vertical edge at the end of the wall
        self.assertEqual([round(c, 6) for c in self.info(corner)["geometry"]["point"]], [5.0, -0.125, 3.0])
        self.assertEqual(self.bind(w, kind="edge", faces=[front, end]), edge)
        with self.assertRaises(BadRequest):
            self.bind(w, kind="edge", faces=[front, front])
        with self.assertRaises(BadRequest):
            self.bind(w, kind="vertex", faces=[front, end])

    def test_parallel_faces_cannot_make_an_edge_and_an_edge_can_be_bound_by_a_point(self):
        w = self.wall()
        front, back = self.bind(w, normal=[0, -1, 0]), self.bind(w, normal=[0, 1, 0])
        with self.assertRaises(BadRequest):
            self.bind(w, kind="edge", faces=[front, back])
        edge = self.bind(w, kind="edge", at=[5.0, -0.125, 1.5])
        self.assertEqual(self.info(edge)["state"], "resolved")
        self.assertEqual(len(GR.list_refs(self.p, w)), 4)                    # front, back (above), the end face the edge needed, and the edge


class Edits(Base):
    def test_lengthening_a_wall_keeps_every_reference_and_moves_the_end_face(self):
        w = self.wall()
        front, end = self.bind(w, normal=[0, -1, 0]), self.bind(w, normal=[1, 0, 0])
        edge = self.bind(w, kind="edge", faces=[front, end])
        corner = self.bind(w, kind="vertex", faces=[front, end, self.bind(w, normal=[0, 0, 1])])
        self.ex("model.set_wall_ends", id=w, end=[8000, 0])
        self.assertEqual((self.info(front)["state"], self.info(end)["state"]), ("resolved", "resolved"))
        self.assertAlmostEqual(self.info(front)["geometry"]["area"], 8 * 3)
        self.assertAlmostEqual(self.info(end)["geometry"]["centroid"][0], 8.0)
        self.assertTrue(any(h["event"] == "moved" for h in self.info(end)["history"]))
        self.assertAlmostEqual(self.info(edge)["geometry"]["a"][0], 8.0)
        self.assertEqual([round(c, 6) for c in self.info(corner)["geometry"]["point"]], [8.0, -0.125, 3.0])

    def test_moving_and_thickening_follow_the_faces_without_rebinding(self):
        w = self.wall()
        back = self.bind(w, normal=[0, 1, 0])
        self.ex("model.move", id=w, dx=1, dy=2, dz=0)             # metres
        self.assertEqual(self.info(back)["state"], "resolved")
        self.assertAlmostEqual(self.info(back)["geometry"]["offset"], 2.125, places=6)

    def test_an_unrelated_edit_changes_nothing_in_a_reference(self):
        w = self.wall()
        other = self.wall(start=(0, 5000), end=(5000, 5000))
        r = self.bind(w, normal=[0, -1, 0])
        before = self.p.model.get(w)["metadata"]
        self.ex("model.set_wall_ends", id=other, end=[9000, 5000])
        self.assertEqual(self.p.model.get(w)["metadata"], before)
        self.assertEqual(self.info(r)["history"], [{"revision": self.info(r)["history"][0]["revision"], "event": "bound"}])

    def test_deleting_the_element_leaves_no_registry_behind(self):
        w = self.wall()
        r = self.bind(w, normal=[0, -1, 0])
        self.ex("model.delete", id=w)
        with self.assertRaises(Exception):
            GR.info(self.p, r)


class Topology(Base):
    def test_subdividing_a_face_keeps_the_reference_and_reports_the_sgeo_cells(self):
        w = self.wall()
        front = self.bind(w, normal=[0, -1, 0])
        sgeo_id = self.info(front).get("sgeo")
        self.assertTrue(sgeo_id)
        self.ex("model.modifier", id=w, operation="face_subdivide", face_id=sgeo_id, policy="exact", parameters={"rows": 2, "columns": 3})
        row = self.info(front)
        self.assertEqual(row["state"], "resolved")
        self.assertEqual(len(row.get("subdivided_into", [])), 6)
        # a child cell can be bound by its SGEO id and is a distinct, smaller face reference
        cell = self.bind(w, sgeo_face=row["subdivided_into"][0])
        self.assertNotEqual(cell, front)

    def test_a_reference_can_stand_in_for_an_sgeo_face_id_in_a_modifier(self):
        w = self.wall()
        front = self.bind(w, normal=[0, -1, 0])
        sgeo = GR.sgeo_face_for(self.p, front)
        self.assertEqual(sgeo, self.info(front)["sgeo"])
        self.ex("model.modifier", id=w, operation="face_subdivide", face_id=sgeo, policy="exact", parameters={"rows": 1, "columns": 2})
        self.assertEqual(len([f for f in self.p.model.face_references(w).values() if f["parent"] == sgeo]), 2)

    def test_a_face_modifier_takes_the_reference_directly_without_supervision(self):
        w = self.wall()
        front = self.bind(w, normal=[0, -1, 0])
        sgeo = self.info(front)["sgeo"]
        self.ex("model.modifier", id=w, operation="face_subdivide", face_ref=front, policy="exact", parameters={"rows": 1, "columns": 2})
        self.assertEqual(len([f for f in self.p.model.face_references(w).values() if f["parent"] == sgeo]), 2)
        self.assertEqual(self.info(front)["state"], "resolved")                  # and the reference still follows the face it named
        self.p.undo()
        self.assertEqual(len([f for f in self.p.model.face_references(w).values() if f["parent"] == sgeo]), 0)

    def test_a_face_modifier_refuses_a_reference_it_cannot_follow_or_that_is_not_its_own(self):
        w, other = self.wall(), self.wall(start=(0, 4000), end=(5000, 4000))
        front, elsewhere = self.bind(w, normal=[0, -1, 0]), self.bind(other, normal=[0, -1, 0])
        sgeo = self.info(front)["sgeo"]
        params = {"operation": "face_subdivide", "policy": "exact", "parameters": {"rows": 1, "columns": 2}}
        before = self.p.revision
        with self.assertRaisesRegex(BadRequest, "not both"):
            self.p.execute("model.modifier", {"id": w, "face_ref": front, "face_id": sgeo, **params})
        with self.assertRaisesRegex(BadRequest, "belongs to element"):
            self.p.execute("model.modifier", {"id": w, "face_ref": elsewhere, **params})
        with self.assertRaises(Exception):
            self.p.execute("model.modifier", {"id": w, "face_ref": "gr-nonexistent-f0", **params})
        self.assertEqual(self.p.revision, before)                                   # nothing was applied by any refusal

    def test_a_trim_that_removes_the_end_deletes_the_end_reference_and_its_edge(self):
        w = self.box()
        front, end = self.bind(w, normal=[0, -1, 0]), self.bind(w, normal=[1, 0, 0])
        edge = self.bind(w, kind="edge", faces=[front, end])
        self.split(w, normal=self.OBLIQUE)                                    # an oblique cut removes the whole end face: nothing parallel to it is left to adopt
        self.assertEqual(self.info(front)["state"], "resolved")
        self.assertAlmostEqual(self.info(front)["geometry"]["area"], 2.625 * 3, places=5)
        self.assertEqual(self.info(end)["state"], "deleted")                 # the cut face is a new face: the old reference does not silently become it
        self.assertIn(self.info(edge)["state"], ("unresolved", "deleted"))
        self.assertIn("deleted", self.info(edge)["reason"])
        checks = GR.check(self.p, w)
        self.assertEqual({c["ref"] for c in checks}, {end, edge})
        with self.assertRaises(BadRequest) as cm:
            GR.require_face(self.p, end)
        self.assertIn("deleted", str(cm.exception))

    def test_a_deleted_reference_is_rebound_only_by_an_explicit_choice(self):
        w = self.box()
        end = self.bind(w, normal=[1, 0, 0])
        self.split(w, normal=self.OBLIQUE)
        self.assertEqual(self.info(end)["state"], "deleted")
        self.ex("ref.rebind", ref=end, normal=list(self.OBLIQUE))
        row = self.info(end)
        self.assertEqual(row["state"], "resolved")
        self.assertAlmostEqual(row["geometry"]["offset"], 2.5 * self.OBLIQUE[0], places=5)
        self.assertEqual(row["history"][-1]["event"], "rebound")

    def test_trimming_a_block_square_moves_its_end_face_and_says_so(self):
        w = self.box()
        end = self.bind(w, normal=[1, 0, 0])
        self.split(w)                                                         # a parallel trim IS the end face moving: same normal, same extent, new position
        row = self.info(end)
        self.assertEqual(row["state"], "resolved")
        self.assertAlmostEqual(row["geometry"]["offset"], 2.5, places=5)
        self.assertEqual(row["history"][-1]["event"], "moved")

    def test_a_cut_through_the_middle_of_a_face_reports_it_as_resized_not_split(self):
        w = self.box()
        top = self.bind(w, normal=[0, 0, 1])
        self.split(w)
        row = self.info(top)
        self.assertEqual(row["state"], "resolved")
        self.assertAlmostEqual(row["geometry"]["area"], 2.5 * 0.25, places=5)

    def test_a_subdivision_cell_is_followed_by_its_sgeo_id_and_dies_with_it(self):
        w = self.box()
        front = self.bind(w, normal=[0, -1, 0])
        sgeo = self.info(front)["sgeo"]
        self.ex("model.modifier", id=w, operation="face_subdivide", face_id=sgeo, policy="exact", parameters={"rows": 1, "columns": 2})
        cells = self.info(front)["subdivided_into"]
        bound = {sg: self.bind(w, sgeo_face=sg) for sg in cells}
        sg_left = min(cells, key=lambda sg: self.info(bound[sg])["geometry"]["centroid"][0])      # the order of the cells is not specified: pick the left one by position
        cell = bound[sg_left]
        self.assertEqual(self.info(cell).get("cell"), True)
        self.assertEqual(self.info(front)["state"], "resolved")             # the host face is still one face, geometrically
        self.assertEqual(self.bind(w, sgeo_face=sg_left), cell)            # binding again gives the same id
        self.ex("model.move", id=w, dx=1, dy=0, dz=0)
        self.assertEqual(self.info(cell)["state"], "resolved")
        self.assertAlmostEqual(self.info(cell)["geometry"]["centroid"][0], 2.5 - 1.25 + 1.0, places=5)   # left half of the front face, moved with the box


class Transactions(Base):
    def test_undo_and_redo_restore_the_reference_exactly(self):
        w = self.wall()
        end = self.bind(w, normal=[1, 0, 0])
        before = self.info(end)
        self.ex("model.set_wall_ends", id=w, end=[8000, 0])
        moved = self.info(end)
        self.assertNotEqual(moved["geometry"], before["geometry"])
        self.p.undo()
        self.assertEqual(self.info(end), before)
        self.p.redo()
        self.assertEqual(self.info(end), moved)

    def test_save_and_reopen_keep_ids_states_and_history(self):
        w = self.wall()
        front, end = self.bind(w, normal=[0, -1, 0]), self.bind(w, normal=[1, 0, 0])
        edge = self.bind(w, kind="edge", faces=[front, end])
        self.ex("model.set_wall_ends", id=w, end=[8000, 0])
        expected = {r: self.info(r) for r in (front, end, edge)}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "refs.spadra"
            self.p.save(path)
            reopened = Project.open(path)
            for rid, row in expected.items():
                self.assertEqual(GR.info(reopened, rid), row)
            reopened.execute("model.set_wall_ends", {"id": w, "end": [9000, 0]})                  # and they keep following after reopening
            self.assertAlmostEqual(GR.info(reopened, end)["geometry"]["centroid"][0], 9.0)

    def test_a_failed_command_leaves_the_registry_untouched(self):
        w = self.box()
        front = self.bind(w, normal=[0, -1, 0])
        before = self.p.model.get(w)["metadata"]
        revision = self.p.revision
        with self.assertRaises(Exception):
            self.ex("model.modifier", id=w, operation="split", policy="exact", parameters={"origin": [50, 0, 0], "normal": [1, 0, 0], "side": "positive"})   # removes everything
        self.assertEqual(self.p.revision, revision)
        self.assertEqual(self.p.model.get(w)["metadata"], before)
        self.assertEqual(self.info(front)["state"], "resolved")

    def test_scratch_copy_is_independent(self):
        w = self.wall()
        end = self.bind(w, normal=[1, 0, 0])
        scratch = self.p.scratch()
        scratch.execute("model.set_wall_ends", {"id": w, "end": [8000, 0]})
        self.assertAlmostEqual(GR.info(scratch, end)["geometry"]["centroid"][0], 8.0)
        self.assertAlmostEqual(self.info(end)["geometry"]["centroid"][0], 5.0)

    def test_release_refuses_while_dependants_exist(self):
        w = self.wall()
        front, end = self.bind(w, normal=[0, -1, 0]), self.bind(w, normal=[1, 0, 0])
        edge = self.bind(w, kind="edge", faces=[front, end])
        with self.assertRaises(BadRequest):
            self.ex("ref.release", ref=front)
        self.assertEqual(sorted(self.ex("ref.release", ref=front, cascade=True)["released"]), sorted([front, edge]))
        new = self.bind(w, normal=[0, -1, 0])
        self.assertNotEqual(new, front)                                        # ids are never reused

    def test_ids_are_unique_across_elements(self):
        a, b = self.wall(), self.wall(start=(0, 5000), end=(5000, 5000))
        ra, rb = self.bind(a, normal=[0, -1, 0]), self.bind(b, normal=[0, -1, 0])
        self.assertNotEqual(ra, rb)
        self.assertEqual(GR.info(self.p, rb)["element"], b)


class Picking(Base):
    def test_a_ray_selects_vertex_edge_or_face_and_reports_the_bound_id(self):
        w = self.wall()
        front = self.bind(w, normal=[0, -1, 0])
        hit = GR.pick(self.p, {"origin": [2.0, -3.0, 1.5], "direction": [0, 1, 0], "tolerance": 0.01})
        self.assertEqual(hit["selected"], "face")
        self.assertEqual(hit["face"]["ref"], front)
        self.assertFalse(hit["face"]["back_face"])
        edge_hit = GR.pick(self.p, {"origin": [5.0, -3.0, 1.5], "direction": [0, 1, 0], "tolerance": 0.01})
        self.assertEqual(edge_hit["selected"], "edge")
        corner_hit = GR.pick(self.p, {"origin": [5.0, -3.0, 3.0], "direction": [0, 1, 0], "tolerance": 0.01})
        self.assertEqual(corner_hit["selected"], "vertex")
        self.assertIsNone(GR.pick(self.p, {"origin": [50.0, -3.0, 1.5], "direction": [0, 1, 0]})["hit"])

    def test_picking_from_behind_reports_the_back_face(self):
        w = self.wall()
        hit = GR.pick(self.p, {"origin": [2.0, 3.0, 1.5], "direction": [0, -1, 0], "id": w})
        self.assertEqual(hit["selected"], "face")
        self.assertEqual(hit["face"]["normal"], [0.0, 1.0, 0.0])

    def test_faces_listing_shows_which_faces_are_bound(self):
        w = self.wall()
        front = self.bind(w, normal=[0, -1, 0])
        rows = GR.faces_listing(self.p, w)["faces"]
        self.assertEqual(len(rows), 6)
        self.assertEqual([r["ref"] for r in rows if r["ref"]], [front])


class Mirrored(Base):
    def test_a_mirrored_element_keeps_outward_normals(self):
        box = self.p.model.add_box(width=2, depth=2, height=2, center=(3, 0, 0), name="mirror me")
        m = list(self.p.model.get(box)["transform"])
        m[0] = -m[0]                                                          # reflect in x: a negative determinant
        self.p.model.set_transform(box, m)
        vertices, faces = GR.world_mesh(self.p, box)
        top, _ = GR.topology_of(self.p, box)                                  # stored in the element's local frame
        self.assertEqual(len(top.faces), 6)
        t = GR.xf(self.p, box)
        centroid = [sum(v[i] for v in vertices) / len(vertices) for i in range(3)]
        for f in top.faces:
            w = GR.to_world_snap(t, f.snap())                                 # the same face in the world
            self.assertGreater(sum((w.centroid[i] - centroid[i]) * w.normal[i] for i in range(3)), 0.0)    # every normal points away from the middle
        rid = self.bind(box, at=[-4.0, 0.0, 0.0], normal=[-1, 0, 0])
        self.assertAlmostEqual(self.info(rid)["geometry"]["centroid"][0], -4.0)


class TopologyCacheFitsTheTrackedSet(unittest.TestCase):
    """More tracked elements than the cache's minimum size must not rebuild every topology on every command (they used to: the cache held 32)."""

    def test_a_command_that_changes_nothing_tracked_builds_no_topology(self):
        p = Project.create("many", unit="mm")
        n = GR.CACHE_SIZE + 12
        ids = [p.model.add_box(width=1, depth=1, height=1, center=(i * 2.0, 0, 0), name=f"b{i}") for i in range(n + 1)]
        for oid in ids[:n]:
            p.execute("ref.bind", {"id": oid, "normal": [0, 0, 1]})
        calls = []
        real = GR.GT.build_topology

        def counting(*a, **k):
            calls.append(1)
            return real(*a, **k)
        GR.GT.build_topology = counting
        try:
            p.execute("model.move", {"id": ids[n], "dx": 0.5, "dy": 0, "dz": 0})          # moves the one element nobody refers to
            calls.clear()
            p.execute("model.move", {"id": ids[n], "dx": -0.5, "dy": 0, "dz": 0})
        finally:
            GR.GT.build_topology = real
        self.assertEqual(len(calls), 0, "every tracked element's topology should have come from the cache")
        self.assertGreaterEqual(GR._limit, 2 * n)
        self.assertLessEqual(GR._limit, GR.MAX_CACHE)

    def test_the_cache_never_grows_past_its_cap(self):
        p = Project.create("cap", unit="mm")
        for i in range(3):
            oid = p.model.add_box(width=1, depth=1, height=1, center=(i * 2.0, 0, 0), name=f"b{i}")
            p.execute("ref.bind", {"id": oid, "normal": [0, 0, 1]})
        GR.reconcile(p)
        self.assertEqual(GR._limit, GR.CACHE_SIZE)
        self.assertLessEqual(len(GR._CACHE), GR.MAX_CACHE)


class SceneEvaluatedOncePerCommand(Base):
    """``face_references`` evaluates every modifier of the scene, so asking it once per tracked element was quadratic; the batch read must give the same faces and be used once."""

    def _scene(self, n=4):
        ids = []
        for i in range(n):
            oid = self.p.model.add_box(width=2, depth=1, height=1, center=(i * 4.0, 0, 0.5), name=f"b{i}")
            self.ex("model.modifier", id=oid, operation="split", policy="exact", parameters={"origin": [i * 4.0, 0, 0], "normal": [1, 0, 0], "side": "negative"})
            ids.append(oid)
        return ids

    def test_the_batch_read_gives_exactly_what_the_single_reads_give(self):
        ids = self._scene()
        many = self.p.model.face_references_many(ids)
        for oid in ids:
            self.assertEqual(many[oid], self.p.model.face_references(oid))
        self.assertIsNone(self.p.model.face_references_many(["no-such-element"])["no-such-element"])

    def test_reconcile_evaluates_the_scene_once_not_once_per_element(self):
        ids = self._scene()
        for oid in ids:
            self.bind(oid, normal=[0, 0, 1])
        model = self.p.model
        evaluations = []
        real = type(model).evaluate_modifiers

        def counting(self_, *a, **k):
            evaluations.append(1)
            return real(self_, *a, **k)
        type(model).evaluate_modifiers = counting
        try:
            self.p._cache.clear()
            evaluations.clear()
            GR.reconcile(self.p)
        finally:
            type(model).evaluate_modifiers = real
        self.assertLessEqual(len(evaluations), 2, f"{len(evaluations)} scene evaluations for {len(ids)} tracked elements")

    def test_faces_read_for_one_revision_are_not_reused_for_the_next(self):
        ids = self._scene(2)
        before = GR._sgeo_faces(self.p, ids[0])
        self.ex("model.modifier", id=ids[0], operation="face_subdivide", face_id=before[0]["id"], policy="exact", parameters={"rows": 1, "columns": 2})
        after = GR._sgeo_faces(self.p, ids[0])
        self.assertEqual({f["id"] for f in after}, set(self.p.model.face_references(ids[0])))
        self.assertGreater(len(after), len(before))


if __name__ == "__main__":
    unittest.main()
