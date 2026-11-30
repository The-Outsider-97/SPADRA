"""The new HTTP routes on a real SPADRA server: references (list/pick, by ray and by viewer pixel), supervised execution (dry run, repair that needs confirmation) and
reconstruction topology. Each call is made the way the browser makes it, through the token handshake of ``harness``."""
from __future__ import annotations

import math
import unittest

from applications.SPADRA.tests.harness import ServerCase

S3 = math.sqrt(3.0)


def corner_cut(oid, eps):
    d = 3 / S3 - eps
    return {"id": oid, "operation": "split", "policy": "exact", "parameters": {"origin": [d / S3] * 3, "normal": [1 / S3] * 3, "side": "negative"}}


class Routes(ServerCase):
    def setUp(self):
        super().setUp()
        a = self.api
        a.post("/api/project/new", {"name": "Geo", "unit": "mm"})
        with self.app.lock:                                                                # there is no add-box command: the SGEO document makes the solid, as the importers do
            self.box = self.app.require().model.add_box(width=2, depth=2, height=2, center=(0, 0, 0), name="b")

    def test_references_are_listed_and_picked_by_ray_and_by_pixel(self):
        a = self.api
        ref = a.cmd("ref.bind", {"id": self.box, "normal": [0, -1, 0], "label": "front"})["result"]["ref"]
        out = a.get(f"/api/refs/{self.box}")
        self.assertEqual([r["id"] for r in out["references"]], [ref])
        self.assertEqual(len(out["topology"]["faces"]), 6)
        self.assertEqual([f["ref"] for f in out["topology"]["faces"] if f["ref"]], [ref])
        hit = a.post("/api/refs/pick", {"origin": [0.2, -5, 0.3], "direction": [0, 1, 0], "tolerance": 0.01})
        self.assertEqual((hit["selected"], hit["face"]["ref"]), ("face", ref))
        px = a.post("/api/refs/pick", {"camera": {"eye": [0, -8, 0], "target": [0, 0, 0], "width": 800, "height": 600}, "x": 400, "y": 300, "tolerance": 0.01})
        self.assertEqual((px["selected"], px["face"]["ref"]), ("face", ref))
        self.assertEqual(px["revision"], out["revision"])                                  # picking changes nothing

    def test_bad_pick_requests_are_400s(self):
        a = self.api
        for body in ({"camera": {"eye": [0, 0, 0], "target": [0, 0, 0]}, "x": 1, "y": 1}, {"camera": {"eye": [0, -8, 0], "target": [0, 0, 0]}, "x": "a", "y": 1}, {"origin": [0, 0], "direction": [0, 1, 0]}):
            status, _ = a.call("POST", "/api/refs/pick", body)
            self.assertEqual(status, 400, body)

    def test_a_dry_run_changes_nothing_and_a_repair_needs_confirmation(self):
        a = self.api
        rev = a.get(f"/api/refs/{self.box}")["revision"]
        from applications.SPADRA import georef as GR
        with self.app.lock:
            original = GR.fingerprint(*GR.local_mesh(self.app.require(), self.box))
        dry = a.post("/api/exec/run", {"command": "model.modifier", "params": corner_cut(self.box, 1e-6), "dry_run": True})
        self.assertEqual((dry["status"], dry["revision_after"]), ("verified", rev))
        out = a.post("/api/exec/run", {"command": "model.modifier", "params": corner_cut(self.box, 1e-8)})
        self.assertEqual(out["status"], "needs_confirmation")
        self.assertEqual(out["project"]["revision"], rev)
        done = a.post("/api/exec/run", {"command": "model.modifier", "params": corner_cut(self.box, 1e-8), "confirm_repair": out["proposal"]["id"], "expected_revision": rev})
        self.assertEqual((done["status"], done["revision_after"]), ("committed", rev + 1))
        with self.app.lock:
            changed = GR.fingerprint(*GR.local_mesh(self.app.require(), self.box))
        a.post("/api/undo")                                                                # and it is one undo step like any command
        with self.app.lock:
            self.assertEqual(GR.fingerprint(*GR.local_mesh(self.app.require(), self.box)), original)
        self.assertNotEqual(changed, original)

    def test_a_stale_revision_is_a_conflict_and_a_bad_body_a_400(self):
        a = self.api
        status, _ = a.call("POST", "/api/exec/run", {"command": "model.modifier", "params": corner_cut(self.box, 1e-6), "expected_revision": 9999})
        self.assertEqual(status, 409)
        status, _ = a.call("POST", "/api/exec/run", {"params": {}})
        self.assertEqual(status, 400)

    def test_topology_route_proposes_but_never_invents(self):
        a = self.api
        walls = [{"id": "w0", "start": [0, 0], "end": [4000, 0], "thickness_mm": 200, "length_mm": 4000, "openings": [], "confidence": 0.9, "evidence": {}},
                 {"id": "w1", "start": [4000, 0], "end": [4000, 3000], "thickness_mm": 200, "length_mm": 3000, "openings": [], "confidence": 0.9, "evidence": {}},
                 {"id": "w2", "start": [3600, 3000], "end": [0, 3000], "thickness_mm": 200, "length_mm": 3600, "openings": [], "confidence": 0.9, "evidence": {}},
                 {"id": "w3", "start": [0, 3000], "end": [0, 0], "thickness_mm": 200, "length_mm": 3000, "openings": [], "confidence": 0.9, "evidence": {}}]
        model = {"version": "spadra.reconstruction.v1", "walls": walls, "spaces": []}
        out = a.post("/api/reconstruct/topology", {"model": model})
        self.assertEqual((len(out["model"]["walls"]), out["topology"]["nothing_invented"], len(out["topology"]["closures"])), (4, True, 1))
        cid = out["topology"]["closures"][0]["id"]
        acc = a.post("/api/reconstruct/topology", {"model": model, "accept": [cid]})
        self.assertEqual((len(acc["model"]["walls"]), acc["topology"]["rooms"][0]["state"]), (5, "inferred"))
        built = a.cmd("reconstruct.build", {"model": acc["model"], "min_confidence": 0})["result"]
        self.assertEqual(len(built["walls"]), 5)
        for body in ({"model": model, "accept": "c0"}, {"model": model, "accept": ["nope"]}, {"model": {"version": "x"}}, {"model": model, "options": {"snap_mm": -1}}):
            status, _ = a.call("POST", "/api/reconstruct/topology", body)
            self.assertEqual(status, 400, body)


if __name__ == "__main__":
    unittest.main()
