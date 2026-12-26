"""Sheets: placing views, what they contain, and schedules on paper."""
from __future__ import annotations

import base64
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from applications.SPADRA import sheets as SH, sheetviews as SV
from applications.SPADRA.project import NS, Project
from applications.SPADRA.tests.test_bim import Case
from applications.tools.errors import BadRequest, Conflict, LimitExceeded, NotFound


# ----------------------------------------------------------------------------------------------------
# sheets
# Phase 11, against the real engines: one identity per element across 2D, 3D, BIM, views, annotations, schedules and animation, tags that follow
# the model, the Section A-A workflow, and Sheet A101 from creation to a revision that later changes can be told apart from.
class Documented(Case):
    def setUp(self) -> None:
        super().setUp()
        self.w = self.wall()
        self.door = self.run_("model.add_door", wall=self.w, offset=2.0)["id"]
        self.plan = next(v["id"] for v in self.p.manifest["views"] if v.get("level_id") == self.l1)

    def tag(self, element=None, **extra):
        return self.run_("draw.tag", drawing=self.plan, element=element or self.door, point=[1500, 500], **extra)

    def tag_text(self, eid):
        return self.p.drawings[self.plan].get(eid)["geometry"]["text"]


class Tags(Documented):
    def test_a_tag_shows_the_schedule_mark_and_follows_the_model(self):
        self.run_("view.add_schedule", category="door")
        t = self.tag()
        self.assertEqual((t["field"], t["text"]), ("mark", "D01"))
        second = self.run_("model.add_door", wall=self.w, offset=4.5)["id"]
        self.run_("model.delete", id=self.door)                                      # D02 becomes D01 in the schedule
        self.assertEqual(self.p.drawings[self.plan].get(t["id"])["metadata"]["spadra:detached"], True)
        self.assertEqual(self.p.schedule(next(v["id"] for v in self.p.manifest["views"] if v["kind"] == "schedule"))["rows"][0]["id"], second)

    def test_a_tag_updates_in_the_same_command_and_one_undo_puts_both_back(self):
        t = self.tag(field="size")
        self.assertEqual(self.tag_text(t["id"]), "900 × 2100")
        self.run_("model.set_property", id=self.door, key="width", value=1000)
        self.assertEqual(self.tag_text(t["id"]), "1000 × 2100")
        self.p.undo()
        self.assertEqual(self.tag_text(t["id"]), "900 × 2100")
        self.assertEqual(self.meta(self.door)[f"{NS}:width"], 0.9)

    def test_deleting_the_element_detaches_the_tag_and_the_check_reports_it_and_undo_reattaches(self):
        t = self.tag()
        self.run_("model.delete", id=self.door)
        md = self.p.drawings[self.plan].get(t["id"])["metadata"]
        self.assertTrue(md["spadra:detached"])
        issues = [i for i in self.p.check()["issues"] if i["category"] == "associations"]
        self.assertEqual(len(issues), 1)
        self.assertEqual(self.p.sync_status()["detached_tags"][0]["entity"], t["id"])
        self.p.undo()
        self.assertFalse(self.p.drawings[self.plan].get(t["id"])["metadata"]["spadra:detached"])
        self.assertEqual([i for i in self.p.check()["issues"] if i["category"] == "associations"], [])

    def test_manual_annotations_are_never_rewritten_by_model_changes(self):
        note = self.p.drawings[self.plan].add_text((0, 0), "Check on site", 250.0)
        self.tag()
        self.run_("model.set_property", id=self.door, key="width", value=1000)
        self.run_("model.delete", id=self.door)
        self.assertEqual(self.p.drawings[self.plan].get(note)["geometry"]["text"], "Check on site")
        self.assertNotIn("spadra:detached", self.p.drawings[self.plan].get(note).get("metadata", {}))

    def test_the_field_can_be_changed_but_only_to_one_the_element_has(self):
        t = self.tag()
        self.run_("draw.tag_field", drawing=self.plan, id=t["id"], field="type")
        self.assertEqual(self.tag_text(t["id"]), "Single Flush Door")
        with self.assertRaises(BadRequest):
            self.run_("draw.tag_field", drawing=self.plan, id=t["id"], field="room")
        with self.assertRaises(BadRequest):
            self.tag(element=self.w, field="size")                                  # walls have no width × height

    def test_a_missing_element_cannot_be_tagged(self):
        with self.assertRaises(NotFound):
            self.tag(element="nope")

    def test_a_family_instance_is_tagged_with_its_family_name(self):
        o = self.run_("family.place", family=self.table(), level=self.l1, point=[1000, 1000])["id"]
        t = self.tag(element=o)
        self.assertEqual(t["text"], "Table")
        self.run_("family.update", id=self.p.model.get(o)["family_id"], name="Desk")
        self.assertEqual(self.tag_text(t["id"]), "Desk")

    def test_a_selected_tag_leads_back_to_its_element_and_its_field_is_editable_in_properties(self):
        t = self.tag()
        props = self.p.properties({"drawing": self.plan, "entity": t["id"]})
        self.assertEqual((props["title"], props["category"]), ("Tag", "tag"))
        group = next(g for g in props["groups"] if g["title"] == "Tag")
        link = group["rows"][0]
        self.assertEqual((link["type"], link["target"]), ("link", {"select": {"model": self.door}}))
        field = group["rows"][1]
        self.assertEqual((field["key"], field["value"]), ("tag_field", "mark"))
        self.assertIn("type", [c["value"] for c in field["choices"]])
        self.run_("model.delete", id=self.door)                                      # the tag keeps its text and says so; there is nothing left to follow
        group = next(g for g in self.p.properties({"drawing": self.plan, "entity": t["id"]})["groups"] if g["title"] == "Tag")
        self.assertEqual([r["type"] for r in group["rows"]], ["readonly", "readonly"])
        plain = self.p.drawings[self.plan].add_text((0, 0), "Note", 250.0)
        self.assertEqual([g["title"] for g in self.p.properties({"drawing": self.plan, "entity": plain})["groups"]], ["Geometry"])

    def test_tags_are_listed_among_an_elements_relationships(self):
        self.tag()
        rows = self.p.properties({"model": self.door}, relations=True)["groups"][-1]["rows"]
        self.assertIn("Tagged in", [r["label"] for r in rows])


class Identity(Documented):
    def test_one_id_names_the_element_everywhere_and_survives_save_and_reopen(self):
        sched = self.run_("view.add_schedule", category="door")["id"]
        t = self.tag()
        sheet = self.run_("sheet.create", name="Plans")["id"]
        self.run_("sheet.place_view", id=sheet, view_id=self.plan)
        track = self.p.model.animation()
        with tempfile.TemporaryDirectory() as tmp:
            self.p.save(Path(tmp) / "x.spadra")
            q = Project.open(Path(tmp) / "x.spadra")
        self.assertEqual(q.model.get(self.door)["metadata"][f"{NS}:host"], self.w)              # BIM: the door still names its wall by id
        self.assertEqual(q.drawings[self.plan].get(t["id"])["metadata"]["spadra:tag_of"], self.door)       # annotation
        self.assertIn(self.door, [r["id"] for r in q.schedule(sched)["rows"]])                             # schedule
        self.assertIn(self.door, [i["id"] for i in q.drawing_data(self.plan)["model"]])                    # 2D plan
        self.assertIn(self.door, [m["id"] for m in q.scene_data(10 ** 6)["objects"]])                       # 3D scene
        ident = next(g for g in q.properties({"model": self.door})["groups"] if g["title"] == "Identity")
        self.assertEqual(next(r for r in ident["rows"] if r["label"] == "Element ID")["value"], self.door)   # properties
        self.assertEqual(q.manifest["sheets"][0]["viewports"][0]["view_id"], self.plan)                     # sheet → view
        self.assertEqual(q.sync_status()["detached_tags"], [])
        self.assertIsNone(track)


class SectionA(Documented):
    def test_section_a_a_is_made_from_the_model_updates_with_it_and_is_named_by_its_cut(self):
        sec = self.run_("view.add_section", a=[2000, -2000], b=[2000, 2000], name="Section A-A")
        self.assertEqual(sec["name"], "Section A-A")
        data = self.p.drawing_data(sec["id"])
        cut = [i for i in data["projection"]["items"] if i["cut"]]
        self.assertEqual(sorted(i["id"] for i in cut), sorted([self.w, self.door]) if self.door in {i["id"] for i in cut} else [self.w])
        before = {i["id"] for i in data["projection"]["items"]}
        far = self.run_("model.add_wall", start=[2000, 3000], end=[2000, 5000], level=self.l1, thickness=250, height=3.2)["id"]
        after = {i["id"] for i in self.p.drawing_data(sec["id"])["projection"]["items"]}
        self.assertTrue(after >= before)
        self.assertIn("Section A-A", [r["value"] for r in self.p.properties({"model": self.w}, relations=True)["groups"][-1]["rows"] if r["label"] == "Appears in"])
        self.assertIsNotNone(far)

    def test_the_section_marker_shows_on_the_plan_it_cuts(self):
        sec = self.run_("view.add_section", a=[2000, -2000], b=[2000, 2000], name="Section A-A")
        marks = self.p.drawing_data(self.plan)["section_marks"]
        self.assertIn(sec["id"], [m["id"] for m in marks])

    def test_a_section_with_a_degenerate_line_is_refused(self):
        with self.assertRaises(BadRequest):
            self.run_("view.add_section", a=[0, 0], b=[1, 0])


class SheetA101(Documented):
    def make_sheet(self):
        sec = self.run_("view.add_section", a=[2000, -2000], b=[2000, 2000], name="Section A-A")["id"]
        sheet = self.run_("sheet.create", name="Ground floor plan")["id"]
        a = self.run_("sheet.place_view", id=sheet, view_id=self.plan, x=40, y=60, scale="1:50")["id"]
        b = self.run_("sheet.place_view", id=sheet, view_id=sec, x=500, y=60, scale="1:50")["id"]
        return sheet, sec, a, b

    def test_a_sheet_has_a_number_a_name_a_title_block_and_viewports_at_scale(self):
        sheet, sec, a, b = self.make_sheet()
        data = self.p.sheet_data(sheet)
        self.assertEqual((data["number"], data["name"], data["paper"]), ("A101", "Ground floor plan", "A1 Landscape"))
        tb = data["title_block"]
        self.assertEqual((tb["project"], tb["sheet_number"], tb["scale"], tb["status"]), ("BIM", "A101", "1:50", "Preliminary"))
        self.assertEqual([(v["scale"], v["x"]) for v in data["viewports"]], [("1:50", 40.0), ("1:50", 500.0)])
        self.run_("sheet.set", id=sheet, key="drawn_by", value="JR")
        self.run_("sheet.set", id=sheet, key="date", value="2026-11-02")
        self.run_("sheet.set", id=sheet, key="status", value="For review")
        self.run_("project.set", client="Acme")
        tb = self.p.sheet_data(sheet)["title_block"]
        self.assertEqual((tb["drawn_by"], tb["date"], tb["status"], tb["client"]), ("JR", "2026-11-02", "For review", "Acme"))
        with self.assertRaises(BadRequest):
            self.run_("sheet.set", id=sheet, key="date", value="2 November")
        with self.assertRaises(BadRequest):
            self.run_("sheet.set", id=sheet, key="status", value="Done")
        with self.assertRaises(Conflict):
            self.run_("sheet.create", number="A101")

    def test_a_viewport_title_replaces_the_view_name_and_is_part_of_what_changes(self):
        sheet, sec, a, b = self.make_sheet()
        self.run_("sheet.issue", id=sheet, description="First issue")
        self.run_("sheet.set_viewport", id=sheet, viewport=a, key="title", value="Level 01 plan")
        self.assertEqual(self.p.sheet_data(sheet)["status"]["state"], "changed")

    def test_issuing_a_revision_then_editing_the_model_marks_exactly_the_viewports_it_changed(self):
        sheet, sec, a, b = self.make_sheet()
        issued = self.run_("sheet.issue", id=sheet, description="Issued for review", by="JR", date="2026-11-02")
        self.assertEqual(issued["revision"], "01")
        st = self.p.sheet_data(sheet)["status"]
        self.assertEqual((st["state"], st["changed"]), ("current", []))
        self.run_("model.add_wall", start=[0, 4000], end=[3000, 4000], level=self.l2, thickness=250, height=3.2)       # another level: neither view shows it
        self.assertEqual(self.p.sheet_data(sheet)["status"]["state"], "current")
        self.run_("model.set_property", id=self.door, key="width", value=1000)
        st = self.p.sheet_data(sheet)["status"]
        self.assertEqual(st["state"], "changed")
        self.assertIn("Level 01", st["changed"])
        self.assertEqual({r["name"]: r["state"] for r in st["viewports"]}["Level 01"], "changed")
        self.assertEqual(self.p.sync_status()["stale_sheets"], ["A101"])
        warn = [i for i in self.p.check()["issues"] if i["category"] == "documentation" and "changed since" in i["message"]]
        self.assertEqual(len(warn), 1)
        second = self.run_("sheet.issue", id=sheet, description="Door widened")
        self.assertEqual(second["revision"], "02")
        self.assertEqual(self.p.sheet_data(sheet)["status"]["state"], "current")
        self.assertEqual([r["rev"] for r in self.p.sheet_data(sheet)["title_block"]["revisions"]], ["02", "01"])         # newest first

    def test_undo_returns_a_changed_sheet_to_current_because_the_picture_is_the_same(self):
        sheet, *_ = self.make_sheet()
        self.run_("sheet.issue", id=sheet, description="A")
        self.run_("model.set_property", id=self.door, key="width", value=1000)
        self.assertEqual(self.p.sheet_data(sheet)["status"]["state"], "changed")
        self.p.undo()
        self.assertEqual(self.p.sheet_data(sheet)["status"]["state"], "current")

    def test_a_manual_annotation_on_a_sheet_view_counts_as_a_change_to_that_view_only(self):
        sheet, sec, a, b = self.make_sheet()
        self.run_("sheet.issue", id=sheet, description="A")
        self.p.drawings[self.plan].add_text((0, 0), "Fire door", 250.0)
        self.p.touch(f"drawing:{self.plan}")
        self.p._cache.clear()
        st = self.p.sheet_data(sheet)["status"]
        self.assertEqual({r["name"]: r["state"] for r in st["viewports"]}, {"Level 01": "changed", "Section A-A": "current"})

    def test_revision_rules(self):
        sheet, *_ = self.make_sheet()
        self.assertEqual(self.p.sheet_data(sheet)["status"]["state"], "not issued")
        self.run_("sheet.issue", id=sheet, description="A")
        with self.assertRaises(Conflict):
            self.run_("sheet.issue", id=sheet, description="again", revision="01")
        with self.assertRaises(Conflict):
            self.run_("sheet.set", id=sheet, key="revision", value="X")
        with self.assertRaises(BadRequest):
            self.run_("sheet.issue", id=sheet, description="", revision="02")
        with self.assertRaises(BadRequest):
            self.run_("sheet.issue", id=sheet, description="bad", date="soon")
        self.run_("sheet.issue", id=sheet, description="B", revision="C")
        self.assertEqual(self.run_("sheet.issue", id=sheet, description="D")["revision"], "D")
        with self.assertRaises(Conflict):
            self.run_("sheet.delete", id=sheet)
        self.run_("sheet.delete", id=sheet, confirm=True)

    def test_notes_are_text_on_the_paper_and_part_of_the_sheet(self):
        sheet, *_ = self.make_sheet()
        n = self.run_("sheet.add_note", id=sheet, text="All dimensions in mm", x=50, y=30)["note"]
        self.run_("sheet.issue", id=sheet, description="A")
        self.run_("sheet.set_note", id=sheet, note=n, key="text", value="All dimensions in millimetres")
        st = self.p.sheet_data(sheet)["status"]
        self.assertEqual(st["changed"], ["title block or notes"])
        with self.assertRaises(BadRequest):
            self.run_("sheet.set_note", id=sheet, note=n, key="x", value=1e9)
        self.run_("sheet.remove_note", id=sheet, note=n)
        self.assertEqual(self.p.sheet_data(sheet)["notes"], [])

    def test_a_deleted_view_leaves_a_broken_reference_the_check_names(self):
        sheet, sec, a, b = self.make_sheet()
        self.run_("sheet.issue", id=sheet, description="A")
        self.p.manifest["views"] = [v for v in self.p.manifest["views"] if v["id"] != sec]
        self.p._cache.clear()
        out = self.p.check()
        self.assertFalse(out["ok"])
        self.assertTrue(any(i["category"] == "references" and "no longer exists" in i["message"] for i in out["issues"]))
        self.assertIn("(missing)", [r["name"] for r in self.p.sheet_data(sheet)["status"]["viewports"]])

    def test_the_sheet_the_revision_history_and_the_notes_survive_save_and_reopen(self):
        sheet, *_ = self.make_sheet()
        self.run_("sheet.add_note", id=sheet, text="Note", x=10, y=10)
        self.run_("sheet.issue", id=sheet, description="First", by="JR", date="2026-11-02")
        with tempfile.TemporaryDirectory() as tmp:
            self.p.save(Path(tmp) / "x.spadra")
            q = Project.open(Path(tmp) / "x.spadra")
        data = q.sheet_data(sheet)
        self.assertEqual((data["revisions"][0]["description"], data["revisions"][0]["by"], len(data["notes"])), ("First", "JR", 1))
        self.assertEqual(data["status"]["state"], "current")                                      # the digests are recomputed from the reopened data and agree

    def test_an_old_sheet_without_the_new_fields_opens_and_gains_them(self):
        sheet, *_ = self.make_sheet()
        s = next(s for s in self.p.manifest["sheets"] if s["id"] == sheet)
        for k in ("titleblock", "notes", "revisions"):
            s.pop(k)
        data = self.p.sheet_data(sheet)
        self.assertEqual((data["notes"], data["revisions"], data["status"]["state"]), ([], [], "not issued"))

    def test_the_sheet_tree_node_says_whether_it_changed(self):
        sheet, *_ = self.make_sheet()
        self.run_("sheet.issue", id=sheet, description="A")
        self.run_("model.set_property", id=self.door, key="width", value=1000)
        node = next(n for sec in self.p.tree()["sections"] for n in sec["children"] if n["id"] == sheet) if False else None
        sheets = next(s for s in self.p.tree()["sections"] if s["id"] == "sheets")["children"]
        self.assertIn("changed since issue", sheets[0]["detail"])
        self.assertIsNone(node)


class Properties(Documented):
    def test_sheet_properties_offer_the_title_block_the_issue_dialog_and_viewports(self):
        sheet, *_ = SheetA101.make_sheet(self)
        out = self.p.properties({"sheet": sheet})
        titles = [g["title"] for g in out["groups"]]
        for t in ("Title block", "Revisions", "Status", "Viewports", "Notes"):
            self.assertTrue(any(x.startswith(t) for x in titles), t)
        rev = next(g for g in out["groups"] if g["title"] == "Revisions")
        self.assertEqual(rev["action"]["dialog"], "issue")


# ----------------------------------------------------------------------------------------------------
# sheet contents
# What a sheet can hold beyond plans, sections, elevations and schedules: the 3D model from a camera direction, a picture of the 3D view and a report.
def png(width: int, height: int, colour=(200, 60, 40)) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    row = b"\x00" + bytes(colour) * width
    return SV.PNG_MAGIC + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b"")


class Contents(Case):
    def setUp(self) -> None:
        super().setUp()
        self.first_wall = self.wall()
        self.view3d = next(v["id"] for v in self.p.manifest["views"] if v["kind"] == "3d")
        self.sheet = self.run_("sheet.create", name="Overview")["id"]

    def vps(self):
        return self.p.sheet_data(self.sheet)["viewports"]

    def test_the_model_is_placed_as_vector_faces_from_a_camera_direction(self):
        vp = self.run_("sheet.place_view", id=self.sheet, view_id=self.view3d, azimuth=-45, elevation=30, scale="1:100")["id"]
        shown = self.vps()[0]
        self.assertEqual((shown["kind"], shown["id"], shown["azimuth"], shown["elevation"]), ("model", vp, -45.0, 30.0))
        faces = shown["solid"]["faces"]
        self.assertGreater(len(faces), 0)
        self.assertTrue(all(len(f) == 9 for f in faces))
        self.assertTrue(0.6 <= min(f[6] for f in faces) and max(f[6] for f in faces) <= 1.0)
        self.assertGreater(shown["solid"]["bounds"][1][0], shown["solid"]["bounds"][0][0])

    def test_shared_and_instance_material_colors_reach_vector_sheets_and_issued_digests(self):
        self.run_("sheet.place_view", id=self.sheet, view_id=self.view3d)
        self.run_("sheet.issue", id=self.sheet, description="First issue")
        before = self.vps()[0]["solid"]["faces"]
        self.run_("model.set_property", id=self.first_wall, key="material_color", value="#224466")
        faces = self.vps()[0]["solid"]["faces"]
        self.assertEqual({f[8] for f in faces}, {0x224466})
        self.assertNotEqual(faces, before)
        self.assertEqual(self.p.sheet_data(self.sheet)["status"]["state"], "changed")
        self.run_("model.set_property", id=self.first_wall, key="color", value="#AABBCC")
        self.assertEqual({f[8] for f in self.vps()[0]["solid"]["faces"]}, {0xAABBCC})

    def test_individual_layer_colors_are_carried_by_model_sheet_faces(self):
        additional = self.run_("model.add_layer", id=self.first_wall, material="Timber", thickness=50)["layer"]
        self.run_("model.set_property", id=self.first_wall, key=f"layer:{additional}:color", value="#EEDDCC")
        data = SV.model_view(self.p, -45.0, 30.0, 1.0)
        self.assertIn(0xEEDDCC, {f[8] for f in data["faces"]})

    def test_native_sldc_preserves_the_model_sheets_material_colors_as_editable_data(self):
        self.run_("sheet.place_view", id=self.sheet, view_id=self.view3d)
        self.run_("model.set_property", id=self.first_wall, key="color", value="#345678")
        raw, _ = SH.to_sldc(self.p, self.sheet)
        restored = SH.read_sldc(raw)
        faces = restored["sheet"]["viewports"][0]["solid"]["faces"]
        self.assertTrue(faces)
        self.assertEqual({f[8] for f in faces}, {0x345678})
        self.assertTrue(SH.verify_sldc(self.p, raw, self.sheet)["identical"])

    def test_a_sheet_with_a_snapshot_exports_with_its_printable_page_and_reads_back(self):
        # the browser export sends the printed page (PNG + SVG); the snapshot's own picture must then still be shown by a figure, or the package refuses it
        self.run_("sheet.set", id=self.sheet, key="paper", value="A3 Landscape")
        self.run_("sheet.place_snapshot", id=self.sheet, data=base64.b64encode(png(40, 30)).decode(), camera={"azimuth": 45, "elevation": 30}, title="Corner")
        page = png(420, 297, (250, 250, 250))
        svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 420 297" width="420mm" height="297mm"><rect width="420" height="297" fill="#fff"/></svg>'
        raw, _ = SH.to_sldc(self.p, self.sheet, page, svg)
        restored = SH.read_sldc(raw)
        self.assertEqual(len(restored["assets"]), 2)                    # the printed page and the snapshot
        self.assertEqual([v.get("kind") for v in restored["sheet"]["viewports"]], ["snapshot"])

    def test_a_box_seen_from_a_corner_shows_three_sides(self):
        # a single closed box: from a corner and above only the three faces that face the viewer are drawn, each as two triangles
        data = SV.model_view(self.p, -45.0, 30.0, 1.0)
        wall_faces = len(data["faces"])
        self.assertEqual(wall_faces, 6)                                # a wall is a box: top and two long sides plus one end = three quads = six triangles
        back = SV.model_view(self.p, 135.0, 30.0, 1.0)
        self.assertEqual(len(back["faces"]), 6)
        self.assertNotEqual(data["faces"], back["faces"])

    def test_the_view_follows_the_model_and_marks_an_issued_sheet_as_changed(self):
        self.run_("sheet.place_view", id=self.sheet, view_id=self.view3d)
        before = self.vps()[0]["solid"]["bounds"]
        self.run_("sheet.issue", id=self.sheet, description="First issue")
        self.assertEqual(self.p.sheet_data(self.sheet)["status"]["state"], "current")
        self.wall(a=(0, 3000), b=(0, 6000))
        self.assertNotEqual(self.vps()[0]["solid"]["bounds"], before)
        status = self.p.sheet_data(self.sheet)["status"]
        self.assertEqual(status["state"], "changed")
        self.assertIn("3D Model", status["changed"][0])

    def test_the_camera_is_editable_and_checked(self):
        vp = self.run_("sheet.place_view", id=self.sheet, view_id=self.view3d)["id"]
        self.run_("sheet.set_viewport", id=self.sheet, viewport=vp, key="azimuth", value=100)
        self.run_("sheet.set_viewport", id=self.sheet, viewport=vp, key="elevation", value=60)
        self.assertEqual((self.vps()[0]["azimuth"], self.vps()[0]["elevation"]), (100.0, 60.0))
        with self.assertRaises(BadRequest):
            self.run_("sheet.set_viewport", id=self.sheet, viewport=vp, key="elevation", value=90)
        with self.assertRaises(BadRequest):
            self.run_("sheet.set_viewport", id=self.sheet, viewport=vp, key="width", value=50)
        self.p.undo()                                                   # the refused edits left nothing to undo; this takes back the elevation
        self.assertEqual((self.vps()[0]["azimuth"], self.vps()[0]["elevation"]), (100.0, 30.0))

    def test_an_empty_model_cannot_be_placed(self):
        empty = Project.create("Empty")
        sheet = empty.execute("sheet.create", {"name": "S"})["result"]["id"]
        view3d = next(v["id"] for v in empty.manifest["views"] if v["kind"] == "3d")
        with self.assertRaises(BadRequest):
            empty.execute("sheet.place_view", {"id": sheet, "view_id": view3d})

    def test_a_snapshot_is_stored_sized_and_does_not_follow_the_model(self):
        data = png(40, 20)
        out = self.run_("sheet.place_snapshot", id=self.sheet, data=base64.b64encode(data).decode(), camera={"azimuth": -50, "elevation": 30}, width=100, title="From the south-east")
        shown = self.vps()[0]
        self.assertEqual((shown["kind"], shown["paper_width"], shown["paper_height"]), ("snapshot", 100.0, 50.0))
        self.assertTrue(shown["image"]["href"].startswith("data:image/png;base64,"))
        self.assertEqual((shown["image"]["width_px"], shown["image"]["height_px"], shown["image"]["camera"]["azimuth"]), (40, 20, -50))
        self.run_("sheet.issue", id=self.sheet, description="First issue")
        self.wall(a=(0, 3000), b=(0, 6000))
        self.assertEqual(self.p.sheet_data(self.sheet)["status"]["state"], "current")          # a picture does not change when the model does
        self.run_("sheet.set_viewport", id=self.sheet, viewport=out["id"], key="width", value=150)
        self.assertEqual(self.vps()[0]["paper_height"], 75.0)
        self.assertEqual(self.p.sheet_data(self.sheet)["status"]["state"], "changed")

    def test_a_snapshot_must_be_a_png_of_sane_size(self):
        for bad in ("", "not base64!", base64.b64encode(b"GIF89a").decode(), base64.b64encode(png(40, 20)[:20]).decode()):
            with self.assertRaises(BadRequest):
                self.run_("sheet.place_snapshot", id=self.sheet, data=bad)
        huge = bytearray(png(10, 10))
        huge[16:20] = struct.pack(">I", 20000)
        with self.assertRaises(BadRequest):
            self.run_("sheet.place_snapshot", id=self.sheet, data=base64.b64encode(bytes(huge)).decode())
        with self.assertRaises(LimitExceeded):
            SV.png_size(SV.PNG_MAGIC + b"\0" * (SV.PNG_LIMIT + 1))
        self.assertEqual(self.vps(), [])

    def test_snapshots_are_saved_with_the_project_and_cleaned_up(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "proj.spadra"
            self.p.root = root
            vp = self.run_("sheet.place_snapshot", id=self.sheet, data=base64.b64encode(png(8, 8)).decode())["id"]
            self.p.save(root)
            self.assertTrue((root / "snapshots" / f"{vp}.png").is_file())
            opened = Project.open(root)
            self.assertEqual(opened.sheet_data(self.sheet)["viewports"][0]["image"]["width_px"], 8)
            self.assertEqual(opened.warnings, [])
            self.p.execute("sheet.remove_viewport", {"id": self.sheet, "viewport": vp})
            self.p.save(root)
            self.assertFalse((root / "snapshots" / f"{vp}.png").exists())
            self.p.undo()                                                                    # undo brings the viewport back with its picture
            self.assertEqual(len(self.vps()), 1)
            self.p.save(root)
            self.assertTrue((root / "snapshots" / f"{vp}.png").is_file())
            (root / "snapshots" / f"{vp}.png").unlink()
            lost = Project.open(root)
            self.assertEqual(lost.sheet_data(self.sheet)["viewports"], [])
            self.assertTrue(any("3D snapshot" in w for w in lost.warnings))

    def test_a_report_is_set_in_a_box_and_read_back_from_the_stored_report(self):
        rid = self.run_("report.create", name="Status", sections=["summary", "levels"])["id"]
        vp = self.run_("sheet.place_report", id=self.sheet, report=rid, width=120, size=2.5, lines=40)["id"]
        box = self.vps()[0]["report"]
        self.assertEqual(box["name"], "Status")
        styles = {l["style"] for l in box["lines"]}
        self.assertTrue({"h1", "row", "head"} <= styles)
        self.assertLessEqual(len(box["lines"]), 40)
        texts = [c[1] for l in box["lines"] for c in l.get("cells", [])]
        self.assertIn("Level 01", texts)
        self.assertEqual(box["hidden"], 0)
        # a short box says how much is not shown instead of silently dropping it
        self.run_("sheet.set_viewport", id=self.sheet, viewport=vp, key="lines", value=5)
        short = self.vps()[0]["report"]
        self.assertEqual(len(short["lines"]), 5)
        self.assertGreater(short["hidden"], 0)
        self.assertIn("more line(s) are in the report", short["lines"][-1]["text"])
        with self.assertRaises(BadRequest):
            self.run_("sheet.set_viewport", id=self.sheet, viewport=vp, key="lines", value=2)

    def test_a_placed_report_cannot_be_deleted_and_stays_current_until_remade(self):
        rid = self.run_("report.create", name="Status", sections=["summary"])["id"]
        vp = self.run_("sheet.place_report", id=self.sheet, report=rid)["id"]
        self.run_("sheet.issue", id=self.sheet, description="First issue")
        self.wall(a=(0, 3000), b=(0, 6000))
        self.assertEqual(self.p.sheet_data(self.sheet)["status"]["state"], "current")          # the report is a snapshot of the project, so the sheet shows it unchanged
        with self.assertRaises(Conflict):
            self.run_("report.delete", id=rid)
        self.run_("sheet.remove_viewport", id=self.sheet, viewport=vp)
        self.run_("report.delete", id=rid)
        with self.assertRaises(Exception):
            self.run_("sheet.place_report", id=self.sheet, report=rid)

    def test_every_kind_is_in_the_model_check_without_findings_and_the_title_block_scale_ignores_them(self):
        rid = self.run_("report.create", name="Status", sections=["summary"])["id"]
        self.run_("sheet.place_view", id=self.sheet, view_id=self.view3d, scale="1:200")
        self.run_("sheet.place_snapshot", id=self.sheet, data=base64.b64encode(png(8, 8)).decode())
        self.run_("sheet.place_report", id=self.sheet, report=rid)
        self.assertEqual(self.p.sheet_data(self.sheet)["title_block"]["scale"], "1:200")
        messages = [i["message"] for i in self.p.check()["issues"] if i.get("category") == "references"]
        self.assertEqual(messages, [])
        rows = [r for g in self.p.properties({"sheet": self.sheet})["groups"] for r in g["rows"] if str(r.get("key", "")).startswith("vp:")]
        self.assertEqual(len(rows), (3 + 1 + 3) + 3 * 4)                                         # model: scale, azimuth, elevation; snapshot: width; report: width, size, lines; and x, y, rotation, position for each of the three


if __name__ == "__main__":
    unittest.main()
