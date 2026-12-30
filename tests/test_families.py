"""Families: the contract, types, schedules and requests in plain language."""
from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from applications.SPADRA import documentation as D, families as FM, family_nl as NL, family_schedule as FS, interop as IO, project as PJ, reports as RP
from applications.SPADRA.assistant import ASSISTANT
from applications.SPADRA.project import Project
from applications.SPADRA.tests.harness import ServerCase
from applications.SPADRA.tests.test_bim import Case
from applications.tools.errors import AppError, BadRequest, Conflict, NotFound
from src.utils.sgeo import SGEODocument
from src.utils.spatial_formats.common.helpers import canonical_json, digest


# ----------------------------------------------------------------------------------------------------
# fault injection
# P0-03 (report Table 16): a fault injected at *each stage* of a model command leaves the committed model, every drawing, the manifest, the revision and
# the undo/redo history exactly as they were, and the same command then succeeds when the fault is gone.
#
# A command runs in stages: the handler itself, then the reconcilers that make dependent things follow the change (foundations, arrays, façades, voids,
# attachments, rooms, tags, linked dimensions). Each one is failed in turn, *after* it has done its work (the partial-update case, the worst one), while the
# scenario has something for every stage to change: a wall with a plan dimension on its face, a room, a tag and a family instance.
STAGES = [("foundations", "FD", "reconcile"), ("arrays", "AY", "reconcile"), ("facades", "PG", "reconcile"), ("voids", "FX", "reconcile"),
          ("attachments", "AT", "reconcile"), ("rooms", "AR", "reconcile"), ("tags", "AN", "sync_tags"), ("dimensions", "DL", "sync")]


def fingerprint(p) -> dict:
    """Everything a person could observe: SGEO model, each SDRW drawing, the manifest, the revision and the history depth."""
    def digest(obj) -> str:
        return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()
    return {"model": digest(p.model.as_dict()), "drawings": {k: digest(d.as_dict()) for k, d in sorted(p.drawings.items())},
            "manifest": digest(p.manifest), "revision": p.revision, "undo": len(p.undo_stack), "redo": len(p.redo_stack)}


class FaultAtEveryStage(Case):
    def setUp(self) -> None:
        super().setUp()
        self.south = self.wall(a=(0, 0), b=(6000, 0))
        self.north = self.wall(a=(0, 4000), b=(6000, 4000))
        self.west = self.wall(a=(0, 0), b=(0, 4000))
        self.east = self.wall(a=(6000, 0), b=(6000, 4000))
        self.plan = next(v["id"] for v in self.p.manifest["views"] if v.get("level_id") == self.l1)
        self.dim = self.run_("draw.dimension", drawing=self.plan, p1=[3000, 125], p2=[3000, 3875], dimline_point=[3500, 2000])["id"]
        self.fid = self.table()
        self.table_id = self.run_("family.place", family=self.fid, level=self.l1, point=[3000, 2000])["id"]

    def command(self):
        return self.p.execute("model.add_layer", {"id": self.south, "side": "left", "thickness": 50, "material": "Plasterboard"})

    def test_the_scenario_really_exercises_the_stages(self) -> None:
        """Without a fault the command changes the model, the plan dimension and the history, so a rollback has real work to undo."""
        before = fingerprint(self.p)
        self.command()
        after = fingerprint(self.p)
        self.assertNotEqual(before["model"], after["model"])
        self.assertNotEqual(before["drawings"][self.plan], after["drawings"][self.plan])
        self.assertEqual((after["revision"], after["undo"]), (before["revision"] + 1, before["undo"] + 1))

    def test_a_fault_in_any_stage_changes_nothing_and_a_retry_then_succeeds(self) -> None:
        for label, module, name in STAGES:
            with self.subTest(stage=label):
                before = fingerprint(self.p)
                target = getattr(PJ, module)
                real = getattr(target, name)

                def failing_after_its_work(project, _real=real, _label=label):
                    _real(project)
                    raise RuntimeError(f"injected fault after {_label}")

                with mock.patch.object(target, name, failing_after_its_work):
                    with self.assertRaisesRegex(RuntimeError, f"injected fault after {label}"):
                        self.command()
                self.assertEqual(fingerprint(self.p), before, f"a fault after the {label} stage left a partial update")
                self.p.undo_stack.clear()                                                    # a retry on a clean slate: the fault was the only difference
                ok = self.command()
                self.assertEqual(ok["revision"], before["revision"] + 1)
                self.p.undo()                                                                  # back to the starting model for the next stage
                self.p.redo_stack.clear()

    def test_a_fault_inside_the_handler_after_it_changed_things_changes_nothing(self) -> None:
        before = fingerprint(self.p)
        real = FM._placement

        def flaky(*args, **kwargs):
            out = real(*args, **kwargs)
            raise RuntimeError("injected fault in regeneration")

        with mock.patch.object(FM, "_placement", flaky):
            with self.assertRaisesRegex(RuntimeError, "injected fault in regeneration"):
                self.p.execute("family.update", {"id": self.fid, "parameters": {"height": {"default": 900}}})
        self.assertEqual(fingerprint(self.p), before)

    def test_a_fault_while_a_drawing_command_has_touched_the_model_changes_nothing(self) -> None:
        """A drawing edit that also changes the model (a dimension linked to a wall) is one transaction across documents."""
        before = fingerprint(self.p)
        real = PJ.DL.bind

        def failing(project):
            real(project)
            raise RuntimeError("injected fault while linking")

        with mock.patch.object(PJ.DL, "bind", failing):
            with self.assertRaises(RuntimeError):
                self.p.execute("draw.dimension", {"drawing": self.plan, "p1": [1000, 125], "p2": [1000, 3875], "dimline_point": [1500, 2000]})
        self.assertEqual(fingerprint(self.p), before)

    def test_a_refused_command_leaves_the_same_fingerprint(self) -> None:
        before = fingerprint(self.p)
        for op, params in (("model.add_layer", {"id": self.south, "side": "left", "thickness": -5, "material": "x"}),
                           ("model.add_layer", {"id": "no-such-wall", "side": "left", "thickness": 50, "material": "x"}),
                           ("family.define", {"name": "Bad", "shape": "box", "parameters": {"width": {"type": "nonsense", "default": 1}}})):
            with self.subTest(op=op, params=params), self.assertRaises(Exception):
                self.p.execute(op, params)
            self.assertEqual(fingerprint(self.p), before)


# ----------------------------------------------------------------------------------------------------
# family contract
# P0-01 (report Table 16): the typed family contract is versioned, older files migrate, and invalid types or units are refused with the model unchanged.
#
# * A family travels as a native SGEO *family file*. It is written at the current SGEO version and read back (types, bounds, formulas, units) without loss;
#   a file written by an older SGEO (0.1.0 and 0.2.0 fixtures assembled the way those writers did) is upgraded in memory and the report says so.
# * Importing is a command: one revision, one undo step, nothing half-imported when a file is refused.
# * Every invalid type, unit, bound, formula dimension or tampered file leaves the project's full fingerprint (model, drawings, manifest, revision, history) as it was.
def family_project() -> tuple[Project, str]:
    p = Project.create("Source")
    fid = p.execute("family.define", {"name": "Door", "shape": "box", "parameters": {
        "width": {"default": 900, "min": 600, "max": 1800, "scope": "type"}, "height": {"default": 2100, "min": 1800, "max": 2600},
        "depth": {"default": 40}, "frame": {"default": 35}, "clear_width": {"type": "length", "expression": "width - 2 * frame"},
        "swing": {"type": "angle", "default": 90, "min": 0, "max": 180}, "leaf_mass": {"type": "mass", "default": 25}}})["result"]["id"]
    for name, w in (("D-800", 800), ("D-1000", 1000)):
        p.execute("family.type_define", {"id": fid, "name": name, "values": {"width": w}})
    return p, fid


def legacy_family_package(version: str, schema: str, family_body: dict) -> bytes:
    """A genuine older-version family package: the members and manifest a 0.1/0.2 writer produced (no materials/images/modifiers before 0.2/0.3)."""
    doc = SGEODocument.new("old", unit="m", document_kind="family")
    body = doc.model.as_dict()
    body["families"] = [family_body]
    for key in (("materials", "images", "modifiers") if version == "0.1.0" else ("modifiers",)):
        body.pop(key, None)
    members = {"scene.json": canonical_json(body)}
    manifest = {"format_id": "slai.sgeo", "format_version": version, "schema": schema, "spatial_dimension": 3, "document_kind": "family",
                "document_id": body["document_id"], "revision": body["revision"], "units": "m", "axis_up": "+Z", "handedness": "right",
                "requires": ["scene-graph", "analytic-primitives", "triangle-mesh"],
                "parts": [{"path": n, "size": len(r), "sha256": digest(r)} for n, r in sorted(members.items())]}
    out = io.BytesIO()
    with ZipFile(out, "w", allowZip64=False) as z:
        for name, raw, comp in [("mimetype", b"application/x-slai-sgeo+zip", ZIP_STORED), ("manifest.json", canonical_json(manifest), ZIP_DEFLATED)] + \
                [(n, r, ZIP_DEFLATED) for n, r in sorted(members.items())]:
            info = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.compress_type = comp
            info.external_attr = 0o100644 << 16
            z.writestr(info, raw)
    return out.getvalue()


def rewrite_member(data: bytes, member: str, change) -> bytes:
    """The same package with one member edited (and the manifest's size/hash left as it was: a tampered file)."""
    out = io.BytesIO()
    with ZipFile(io.BytesIO(data)) as zin, ZipFile(out, "w") as zout:
        for info in zin.infolist():
            raw = zin.read(info.filename)
            if info.filename == member:
                raw = change(raw)
            zout.writestr(info, raw)
    return out.getvalue()


class FamilyFiles(unittest.TestCase):
    def setUp(self) -> None:
        self.src, self.fid = family_project()
        self.raw = FM.export_family_file(self.src, self.fid)

    def load(self, project: Project, raw: bytes, name: str = "Door.sgeo") -> dict:
        import base64
        return project.execute("model.import", {"format": "sgeo", "name": name, "data": base64.b64encode(raw).decode()})["result"]

    def test_the_file_declares_its_schema_and_version(self) -> None:
        with ZipFile(io.BytesIO(self.raw)) as z:
            manifest = json.loads(z.read("manifest.json"))
        self.assertEqual((manifest["format_id"], manifest["document_kind"]), ("slai.sgeo", "family"))
        self.assertRegex(manifest["format_version"], r"^\d+\.\d+\.\d+$")
        self.assertEqual(manifest["schema"], "slai.sgeo/" + ".".join(manifest["format_version"].split(".")[:2]))

    def test_a_family_round_trips_through_the_model_import_command(self) -> None:
        q = Project.create("Target")
        rev, depth = q.revision, len(q.undo_stack)
        result = self.load(q, self.raw)
        self.assertEqual((result["objects"], result["report"]["converted"]["families"], result["report"]["converted"]["family_types"]), (0, 1, 2))
        (fam,) = FM.families(q)
        original = FM.family(self.src, self.fid)
        self.assertEqual(fam["parameters"], original["parameters"])                    # types, bounds, formulas, units, scope: all of it
        self.assertEqual(fam["types"], original["types"])
        self.assertEqual((q.revision, len(q.undo_stack)), (rev + 1, depth + 1))        # one revision, one undo step
        placed = q.execute("family.place", {"family": fam["id"], "level": q.manifest["levels"][0]["id"], "point": [0, 0], "type": "D-1000"})["result"]["id"]
        self.assertEqual(round(FM.values(q, placed)["clear_width"], 6), 0.93)         # the imported formula really evaluates
        q.undo()
        q.undo() if q.undo_stack and FM.families(q) else None
        self.assertEqual(FM.families(q), [])

    def test_importing_again_adds_nothing_and_a_name_clash_is_renamed(self) -> None:
        q = Project.create("Target")
        self.load(q, self.raw)
        again = self.load(q, self.raw)
        self.assertEqual(again["report"]["converted"]["families"], 0)
        self.assertTrue(any("already in the project unchanged" in a for a in again["report"]["assumptions"]))
        other, _ = family_project()
        clash = FM.export_family_file(other, FM.families(other)[0]["id"])              # a different document with the same name, new ids
        twice = self.load(q, clash)
        self.assertEqual(twice["report"]["converted"]["families"], 1)
        self.assertEqual(sorted(f["name"] for f in FM.families(q)), ["Door", "Door 2"])

    def test_older_versions_are_upgraded_in_memory_and_the_report_says_so(self) -> None:
        body = FM.family(self.src, self.fid)
        body.pop("instance_count", None)
        for version, schema in (("0.1.0", "slai.sgeo/0.1"), ("0.2.0", "slai.sgeo/0.2")):
            with self.subTest(version=version):
                legacy = legacy_family_package(version, schema, body)
                self.assertEqual(SGEODocument.from_bytes(legacy).source_version, version)
                q = Project.create("Target")
                result = self.load(q, legacy, name=f"Door-{version}.sgeo")
                self.assertEqual(result["report"]["converted"]["families"], 1)
                self.assertTrue(any(version in a and "upgraded in memory" in a for a in result["report"]["assumptions"]), result["report"]["assumptions"])
                self.assertEqual(FM.families(q)[0]["parameters"], body["parameters"])
                self.assertEqual(FM.families(q)[0]["types"], body["types"])

    def test_a_tampered_or_invalid_file_is_refused_and_the_project_is_unchanged(self) -> None:
        q = Project.create("Target")
        q.execute("family.define", {"name": "Existing", "shape": "box", "parameters": {"width": {"default": 500}, "depth": {"default": 400}, "height": {"default": 700}}})
        before = fingerprint(q)

        def edit_scene(change):
            def apply(raw: bytes) -> bytes:
                scene = json.loads(raw)
                change(scene)
                return json.dumps(scene).encode()
            return apply

        cases = {
            "hash mismatch": rewrite_member(self.raw, "scene.json", lambda raw: raw + b" "),
            "unknown parameter type": rewrite_member(self.raw, "scene.json", edit_scene(lambda s: s["families"][0]["parameters"]["width"].update(type="furlongs"))),
            "not a package": b"PK\x03\x04 this is not a family",
            "wrong kind of bytes": b"{}",
        }
        for label, raw in cases.items():
            with self.subTest(case=label), self.assertRaises(AppError):
                self.load(q, raw)
            self.assertEqual(fingerprint(q), before, label)


class InvalidTypesAndUnits(unittest.TestCase):
    """Typed values are checked where they enter: a wrong type, unit, bound or formula dimension never reaches the model."""

    def setUp(self) -> None:
        self.p, self.fid = family_project()
        self.level = self.p.manifest["levels"][0]["id"]
        self.door = self.p.execute("family.place", {"family": self.fid, "level": self.level, "point": [0, 0]})["result"]["id"]

    def refuse(self, op: str, params: dict, message: str | None = None) -> None:
        before = fingerprint(self.p)
        with self.assertRaises(BadRequest) as ctx:
            self.p.execute(op, params)
        if message:
            self.assertRegex(str(ctx.exception), message)
        self.assertEqual(fingerprint(self.p), before, f"{op} {params} changed the project although it was refused")

    def test_a_definition_with_an_unknown_type_or_a_missing_default_is_refused(self) -> None:
        self.refuse("family.define", {"name": "A", "shape": "box", "parameters": {"width": {"type": "furlongs", "default": 1}}})
        self.refuse("family.define", {"name": "B", "shape": "box", "parameters": {"width": {"type": "length"}}})
        self.refuse("family.define", {"name": "C", "shape": "box", "parameters": {"width": {"type": "length", "default": "wide"}}})
        self.refuse("family.define", {"name": "D", "shape": "box", "parameters": {"width": {"type": "length", "default": True}}})

    def test_a_default_outside_its_own_bounds_is_refused(self) -> None:
        self.refuse("family.define", {"name": "E", "shape": "box", "parameters": {"width": {"default": 5000, "min": 100, "max": 1000}}})
        self.refuse("family.define", {"name": "F", "shape": "box", "parameters": {"width": {"default": 500, "min": 1000, "max": 100}}})

    def test_a_formula_that_mixes_dimensions_is_refused_and_names_the_problem(self) -> None:
        self.refuse("family.update", {"id": self.fid, "parameters": {"clear_width": {"type": "length", "expression": "width + swing"}}},
                    "length|angle|dimension")
        self.refuse("family.update", {"id": self.fid, "parameters": {"clear_width": {"type": "length", "expression": "width * leaf_mass"}}})

    def test_an_instance_value_of_the_wrong_type_or_outside_bounds_is_refused(self) -> None:
        self.refuse("model.set_property", {"id": self.door, "key": "param:width", "value": "wide"})
        self.refuse("model.set_property", {"id": self.door, "key": "param:width", "value": 99999})
        self.refuse("model.set_property", {"id": self.door, "key": "param:clear_width", "value": 800})       # a derived parameter is not overridable
        self.refuse("model.set_property", {"id": self.door, "key": "param:swing", "value": 400})            # beyond 180°
        self.refuse("model.set_property", {"id": self.door, "key": "param:nonexistent", "value": 1})

    def test_a_type_value_of_the_wrong_kind_is_refused(self) -> None:
        self.refuse("family.type_define", {"id": self.fid, "name": "Bad", "values": {"width": "a lot"}})
        self.refuse("family.type_define", {"id": self.fid, "name": "Bad2", "values": {"clear_width": 700}}, "formula")
        self.refuse("family.type_define", {"id": self.fid, "name": "Bad3", "values": {"width": 50}})                  # below the minimum


# ----------------------------------------------------------------------------------------------------
# family types
# Named family types, typed parameters and formula assistance in SPADRA (P0-01/04/05): the door workflow end to end, through the real
# SGEO engine, Project.execute, undo/redo, save and reopen.
class Doors(unittest.TestCase):
    def setUp(self) -> None:
        self.p = Project.create("Doors")                              # drawing unit mm
        self.level = self.p.manifest["levels"][0]["id"]
        self.fid = self.run_("family.define", name="Single Leaf Door", shape="box", parameters={
            "width": {"default": 900, "min": 600, "max": 1800, "scope": "type"},
            "height": {"default": 2100, "min": 1800, "max": 2600, "scope": "type"},
            "thickness": {"default": 40, "min": 20, "max": 100},
            "frame": {"default": 35},
            "depth": {"expression": "thickness"},
            "clear_width": {"type": "length", "expression": "width - 2 * frame"},
            "swing": {"type": "angle", "default": 90, "min": 0, "max": 180},
            "leaf_mass": {"type": "mass", "default": 25},
            "closer_force": {"type": "force", "default": 0.05},
            "finish": {"type": "enumeration", "choices": ["paint", "stain", "veneer"], "default": "paint"}})["id"]
        for name, w, h in (("D-800", 800, 2100), ("D-900", 900, 2100), ("D-1000", 1000, 2300)):
            self.run_("family.type_define", id=self.fid, name=name, values={"width": w, "height": h})

    def run_(self, op, **params):
        return self.p.execute(op, params)["result"]

    def place(self, x=0, **extra):
        return self.run_("family.place", family=self.fid, level=self.level, point=[x, 0], **extra)["id"]

    def size_mm(self, oid):
        return [round(v * 1000, 6) for v in self.p.model.get(oid)["geometry"]["size"]]

    def info(self):
        return FM.describe(self.p, FM.family(self.p, self.fid))

    # ---------------------------------------------------------------------------------------------------- the report's door
    def test_the_door_workflow(self):
        a, b, c = self.place(0, type="D-800"), self.place(2000, type="D-900"), self.place(4000, type="D-1000")
        self.assertEqual([self.size_mm(i) for i in (a, b, c)], [[800, 40, 2100], [900, 40, 2100], [1000, 40, 2300]])
        self.assertAlmostEqual(FM.values(self.p, c)["clear_width"], 0.93)                           # the derived clear width: 1000 - 2 * 35
        self.run_("model.set_property", id=b, key="param:thickness", value=60)                       # a permitted instance override
        self.assertEqual(self.size_mm(b), [900, 60, 2100])
        self.run_("family.type_update", id=self.fid, name="D-900", values={"width": 950})           # editing a type moves its elements
        self.assertEqual(self.size_mm(b), [950, 60, 2100])
        self.assertEqual(self.size_mm(a), [800, 40, 2100])
        types = {t["name"]: t for t in self.info()["types"]}
        self.assertEqual(types["D-900"]["instances"], 1) and self.assertEqual(types["D-900"]["values"]["width"], 950)
        # reset the override, then undo and redo the type edit
        self.assertEqual(self.run_("family.reset_overrides", id=b)["reset"], ["thickness"])
        self.assertEqual(self.size_mm(b), [950, 40, 2100])
        self.p.undo()
        self.assertEqual(self.size_mm(b), [950, 60, 2100])
        self.p.undo()
        self.assertEqual(self.size_mm(b), [900, 60, 2100])
        self.p.redo()
        self.p.redo()
        self.assertEqual(self.size_mm(b), [950, 40, 2100])

    def test_save_and_reopen_keep_types_assignments_and_overrides(self):
        a = self.place(0, type="D-1000", parameters={"thickness": 55})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "doors.spadra"
            self.p.save(path)
            q = Project.open(path)
        info = FM.describe(q, FM.family(q, self.fid))
        self.assertEqual([t["name"] for t in info["types"]], ["D-800", "D-900", "D-1000"])           # natural order, before and after a save
        self.assertEqual(q.model.get(a)["family_type"], "D-1000")
        self.assertEqual([round(v * 1000, 6) for v in q.model.get(a)["geometry"]["size"]], [1000, 55, 2300])

    # -------------------------------------------------------------------------------------------------------- rules and refusals
    def test_scope_formulas_and_bounds_protect_the_type(self):
        a = self.place(0, type="D-800")
        rev = self.p.revision
        for bad in ({"key": "param:width", "value": 700}, {"key": "param:thickness", "value": 5}):
            with self.assertRaises(BadRequest):
                self.run_("model.set_property", id=a, **bad)
        with self.assertRaisesRegex(BadRequest, "type parameter"):
            self.run_("family.place", family=self.fid, level=self.level, point=[0, 0], parameters={"width": 700})
        with self.assertRaisesRegex(BadRequest, "follows a formula"):
            self.run_("family.type_define", id=self.fid, name="X", values={"clear_width": 500})
        with self.assertRaises(BadRequest):
            self.run_("family.type_define", id=self.fid, name="Too wide", values={"width": 5000})
        with self.assertRaises(Conflict):
            self.run_("family.type_define", id=self.fid, name="d-800")                              # names are not case-sensitive
        self.assertEqual(self.p.revision, rev)                                                       # every refusal left the project untouched

    def test_a_type_in_use_cannot_be_deleted_and_an_unused_one_can(self):
        self.place(0, type="D-800")
        with self.assertRaisesRegex(Conflict, "1 element uses the type 'D-800'"):
            self.run_("family.type_delete", id=self.fid, name="D-800")
        self.run_("family.type_delete", id=self.fid, name="D-1000")
        self.assertEqual([t["name"] for t in self.info()["types"]], ["D-800", "D-900"])
        with self.assertRaises(NotFound):
            self.place(0, type="D-1000")

    def test_renaming_a_type_follows_its_elements_and_undo_restores_the_name(self):
        a = self.place(0, type="D-800")
        self.run_("family.type_rename", id=self.fid, name="D-800", new_name="D-0800")
        self.assertEqual(self.p.model.get(a)["family_type"], "D-0800")
        self.p.undo()
        self.assertEqual(self.p.model.get(a)["family_type"], "D-800")
        self.assertEqual([t["name"] for t in self.info()["types"]], ["D-800", "D-900", "D-1000"])

    def test_duplicate_assign_and_return_to_family_defaults(self):
        out = self.run_("family.type_duplicate", id=self.fid, name="D-900", new_name="D-900 FD30")
        self.run_("family.type_update", id=self.fid, name="D-900 FD30", values={"thickness": None, "width": 920})
        a = self.place(0, type="D-900")
        self.run_("family.assign_type", id=a, type=out["type"])
        self.assertEqual(self.size_mm(a)[0], 920)
        self.run_("family.assign_type", id=a, type="")
        self.assertEqual(self.size_mm(a), [900, 40, 2100])                                           # the family defaults
        self.assertNotIn("family_type", self.p.model.get(a))
        with self.assertRaises(NotFound):
            self.run_("family.assign_type", id=a, type="Ghost")

    def test_a_failed_type_edit_rolls_back_every_instance(self):
        ids = [self.place(i * 1000, type="D-900") for i in range(3)]
        before = [self.size_mm(i) for i in ids]
        rev = self.p.revision
        with self.assertRaises(BadRequest):
            self.run_("family.type_update", id=self.fid, name="D-900", values={"width": 400})
        self.assertEqual([self.size_mm(i) for i in ids], before)
        self.assertEqual(self.p.revision, rev)

    def test_fault_injected_into_regeneration_leaves_model_and_history_untouched(self):
        """P0-03: a failure after some elements were already re-placed must not leave a partial update, a revision bump or an undo entry."""
        ids = [self.place(i * 1000, type="D-900") for i in range(4)]
        before = {i: self.p.model.get(i) for i in ids}
        rev, depth = self.p.revision, len(self.p.undo_stack)
        calls = []
        original = FM._placement

        def flaky(project, oid, *known):
            calls.append(oid)
            if len(calls) == 3:
                raise RuntimeError("injected failure")
            return original(project, oid, *known)

        FM._placement = flaky
        try:
            with self.assertRaises(RuntimeError):
                self.run_("family.type_update", id=self.fid, name="D-900", values={"width": 1100})
        finally:
            FM._placement = original
        self.assertEqual(len(calls), 3)
        self.assertEqual({i: self.p.model.get(i) for i in ids}, before)
        self.assertEqual((self.p.revision, len(self.p.undo_stack)), (rev, depth))
        self.assertEqual(FM.family(self.p, self.fid)["types"]["D-900"], {"width": 0.9, "height": 2.1})

    def test_a_fault_in_a_later_batch_undoes_the_batches_already_applied(self):
        """Placements are applied in batches of at most FM.BATCH; the second batch failing must leave the first one's work undone too."""
        ids = [self.place(i * 1000, type="D-900") for i in range(5)]
        before = {i: self.p.model.get(i) for i in ids}
        rev, depth = self.p.revision, len(self.p.undo_stack)
        real_apply, calls, old_batch = self.p.model.apply, [], FM.BATCH

        def flaky(operations, **kw):
            calls.append(len(operations))
            if len(calls) == 3 and operations and operations[0]["op"] == "transform":
                raise RuntimeError("injected failure in batch")
            return real_apply(operations, **kw)

        FM.BATCH = 2
        self.p.model.apply = flaky
        try:
            with self.assertRaises(Exception):
                self.run_("family.type_update", id=self.fid, name="D-900", values={"width": 1100})
        finally:
            self.p.model.apply = real_apply
            FM.BATCH = old_batch
        self.assertEqual({i: self.p.model.get(i) for i in ids}, before)
        self.assertEqual((self.p.revision, len(self.p.undo_stack)), (rev, depth))

    def test_a_type_update_re_places_every_instance_in_batches(self):
        ids = [self.place(i * 1000, type="D-900") for i in range(5)]
        old = FM.BATCH
        FM.BATCH = 2
        try:
            self.run_("family.type_update", id=self.fid, name="D-900", values={"width": 1100})
        finally:
            FM.BATCH = old
        self.assertEqual([self.size_mm(i) for i in ids], [[1100, 40, 2100]] * 5)
        self.p.undo()
        self.assertEqual([self.size_mm(i) for i in ids], [[900, 40, 2100]] * 5)

    def test_family_update_cannot_strand_a_type_value(self):
        self.place(0, type="D-1000")
        with self.assertRaises(BadRequest):
            self.run_("family.update", id=self.fid, parameters={"height": {"max": 2200}})           # D-1000 fixes 2300, above the new bound
        self.assertEqual(FM.family(self.p, self.fid)["parameters"]["height"]["max"], 2.6)

    # ----------------------------------------------------------------------------------------------------------- the table
    def test_the_parameter_table_describes_scope_units_dependencies_and_types(self):
        info = self.info()
        rows = {r["name"]: r for r in info["parameters"]}
        self.assertEqual(rows["width"]["scope"], "type")
        self.assertEqual(rows["thickness"]["scope"], "instance")
        self.assertEqual(rows["clear_width"]["scope"], "derived")
        self.assertTrue(rows["clear_width"]["read_only"])
        self.assertEqual(rows["clear_width"]["depends_on"], ["frame", "width"])
        self.assertEqual(rows["width"]["dependents"], ["clear_width"])
        self.assertEqual((rows["leaf_mass"]["unit"], rows["leaf_mass"]["default"]), ("kg", 25))
        self.assertEqual((rows["closer_force"]["unit"], rows["closer_force"]["default"]), ("kN", 0.05))
        self.assertEqual((rows["swing"]["unit"], rows["swing"]["default"]), ("°", 90))
        self.assertEqual(rows["finish"]["choices"], ["paint", "stain", "veneer"])
        self.assertIn(["clear_width", "width"], info["graph"]["edges"])
        sg = FM.family(self.p, self.fid)["parameters"]
        self.assertEqual(sg["closer_force"]["default"], 50.0)                                        # stored in newtons
        self.assertAlmostEqual(sg["swing"]["default"], 1.5707963267948966)

    def test_the_properties_panel_shows_type_scope_and_derived_rows(self):
        a = self.place(0, type="D-900", parameters={"thickness": 50})
        out = self.p.properties({"model": a}, relations=True)
        rows = {r.get("key") or r["label"]: r for r in out["top"]}
        self.assertEqual(rows["family_type"]["value"], "D-900")
        self.assertEqual([c["value"] for c in rows["family_type"]["choices"]], ["", "D-800", "D-900", "D-1000"])
        self.assertEqual(rows["param:thickness"]["label"], "thickness")                            # overridden here
        self.assertIn("param:frame", rows)
        self.assertEqual(rows["Width (type D-900)"]["type"], "readonly")                            # a type parameter cannot be edited on the element
        self.assertTrue(any(k == "clear_width (formula)" for k in rows))
        self.run_("model.set_property", id=a, key="family_type", value="D-1000")
        self.assertEqual(self.size_mm(a)[0], 1000)

    def test_enumeration_and_vector_parameters_validate(self):
        a = self.place(0)
        self.run_("model.set_property", id=a, key="param:finish", value="stain")
        self.assertEqual(FM.values(self.p, a)["finish"], "stain")
        with self.assertRaises(BadRequest):
            self.run_("model.set_property", id=a, key="param:finish", value="chrome")
        fid = self.run_("family.define", name="Marker", shape="cylinder", parameters={
            "radius": {"default": 50}, "height": {"default": 100},
            "origin": {"type": "coordinate", "default": [1000, 2000, 0]}})["id"]
        self.assertEqual(FM.family(self.p, fid)["parameters"]["origin"]["default"], [1.0, 2.0, 0.0])
        self.assertEqual(next(r for r in FM.describe(self.p, FM.family(self.p, fid))["parameters"] if r["name"] == "origin")["default"], [1000.0, 2000.0, 0.0])

    # ------------------------------------------------------------------------------------------------------ formula assistance
    def test_formula_check_previews_in_the_users_units_and_names_the_problem(self):
        ok = FM.check_formula(self.p, {"family": self.fid, "parameter": "clear_width", "expression": "width - 2 * frame * 2"})
        self.assertTrue(ok["ok"]) and self.assertAlmostEqual(ok["value"], 760.0) and self.assertEqual(ok["unit"], "mm")
        self.assertEqual(ok["dependencies"], ["frame", "width"])
        bad = FM.check_formula(self.p, {"family": self.fid, "parameter": "clear_width", "expression": "width * frame"})
        self.assertFalse(bad["ok"]) and self.assertEqual((bad["error"]["expected"], bad["error"]["actual"]), ("length", "area"))
        cyc = FM.check_formula(self.p, {"family": self.fid, "parameter": "width", "expression": "clear_width + length(1)", "type": "length"})
        self.assertFalse(cyc["ok"]) and self.assertEqual(set(cyc["error"]["cycle"]), {"width", "clear_width"})
        new = FM.check_formula(self.p, {"family": self.fid, "parameter": "leaf_area", "type": "area", "expression": "width * height"})
        self.assertTrue(new["ok"]) and self.assertAlmostEqual(new["value"], 0.9 * 2.1) and self.assertEqual(new["unit"], "m2")
        with self.assertRaises(BadRequest):
            FM.check_formula(self.p, {"family": self.fid, "parameter": "x", "type": "string", "expression": "1"})
        self.assertNotIn("leaf_area", FM.family(self.p, self.fid)["parameters"])                    # the check changed nothing
        self.assertTrue(any(f["name"] == "atan2" for f in FM.functions()))

    def test_a_cyclic_formula_edit_is_rejected_with_the_path_and_the_family_survives(self):
        rev = self.p.revision
        with self.assertRaisesRegex(BadRequest, "cyclic parameter dependencies"):
            self.run_("family.update", id=self.fid, parameters={"frame": {"expression": "clear_width / 10"}})
        self.assertEqual(self.p.revision, rev)
        self.assertEqual(FM.family(self.p, self.fid)["parameters"]["frame"]["default"], 0.035)

    # ------------------------------------------------------------------------------------------------------------ file exchange
    def test_a_family_file_carries_its_types(self):
        from src.utils.sgeo import SGEODocument
        data = FM.export_family_file(self.p, self.fid)
        doc = SGEODocument.from_bytes(data)
        self.assertEqual(set(doc.families()[0]["types"]), {"D-800", "D-900", "D-1000"})
        q = Project.create("Other")
        ids = FM.import_family_file(q, doc)
        self.assertEqual(set(FM.family(q, ids[0]["id"])["types"]), {"D-800", "D-900", "D-1000"})


# ----------------------------------------------------------------------------------------------------
# family schedule
# Parametric schedules: a schedule of one family whose columns are its typed parameters and whose rows are its placed instances, read live from SGEO's resolved values.
# The tests change parameters, types, formulas and instances and check the schedule follows, that every value says where it came from, and that the other places that
# show schedules (the project browser, the CSV, the SLDC project report) carry it.
class Base(unittest.TestCase):
    def setUp(self):
        self.p = Project.create("Family schedule")
        self.l0, self.l1 = (self.p.manifest["levels"][i]["id"] for i in (0, 1))
        self.fid = self.x("family.define", name="Panel", shape="box",
                          parameters={"width": {"default": 1000}, "height": {"default": 2000}, "depth": {"default": 100, "scope": "type"},
                                      "area": {"type": "area", "expression": "width * height"}, "wide": {"type": "boolean", "expression": "width > 1100 mm"}})["id"]
        self.x("family.type_define", id=self.fid, name="Deep", values={"depth": 150})
        self.a = self.place([1000, 1000], level=self.l0)
        self.b = self.place([3000, 1000], level=self.l0, type="Deep", parameters={"width": 1200})
        self.c = self.place([500, 500], level=self.l1, parameters={"height": 1500})
        self.vid = self.x("view.add_family_schedule", family=self.fid)["id"]

    def x(self, op, **kw):
        return self.p.execute(op, kw)["result"]

    def place(self, point, **kw):
        return self.x("family.place", family=self.fid, point=point, **kw)["id"]

    def schedule(self):
        return self.p.schedule(self.vid)

    def row(self, oid):
        return next(r for r in self.schedule()["rows"] if r["id"] == oid)


class Contents(Base):
    def test_columns_are_the_familys_parameters_with_their_units(self):
        cols = {c["key"]: c for c in self.schedule()["columns"]}
        self.assertEqual([c["key"] for c in self.schedule()["columns"]][:4], ["no", "name", "type", "level"])
        self.assertEqual((cols["p_width"]["unit"], cols["p_depth"]["unit"], cols["p_area"]["unit"]), ("mm", "mm", "m2"))
        self.assertIn("(formula)", cols["p_area"]["label"])
        self.assertTrue(cols["p_area"]["total"] and not cols["p_width"]["total"])             # areas add up, widths do not
        self.assertEqual(cols["p_wide"]["align"], "left")

    def test_values_are_what_sgeo_resolves(self):
        s = self.schedule()
        self.assertEqual(s["count"], 3)
        ra, rb, rc = self.row(self.a), self.row(self.b), self.row(self.c)
        self.assertEqual((ra["p_width"], ra["p_height"], ra["p_depth"], ra["p_area"], ra["p_wide"]), (1000.0, 2000.0, 100.0, 2.0, "No"))
        self.assertEqual((rb["p_width"], rb["p_depth"], rb["p_area"], rb["p_wide"]), (1200.0, 150.0, 2.4, "Yes"))
        self.assertEqual((rc["p_height"], rc["p_area"]), (1500.0, 1.5))
        self.assertAlmostEqual(s["totals"]["p_area"], 5.9, places=9)

    def test_each_value_says_where_it_came_from(self):
        self.assertEqual(self.row(self.a)["sources"], {"width": "default", "height": "default", "depth": "default", "area": "formula", "wide": "formula"})
        self.assertEqual(self.row(self.b)["sources"], {"width": "instance", "height": "default", "depth": "type", "area": "formula", "wide": "formula"})
        self.assertEqual(self.row(self.c)["sources"]["height"], "instance")

    def test_rows_are_ordered_by_level_then_position_and_numbered(self):
        rows = self.schedule()["rows"]
        self.assertEqual([r["id"] for r in rows], [self.a, self.b, self.c])
        self.assertEqual([r["no"] for r in rows], ["PA01", "PA02", "PA03"])
        self.assertEqual([r["level"] for r in rows][:1], [self.p.level(self.l0)["name"]])
        self.assertEqual((self.row(self.a)["type"], self.row(self.b)["type"]), ("-", "Deep"))


class Live(Base):
    def test_an_instance_edit_updates_the_row_and_the_derived_value(self):
        self.x("model.set_property", id=self.a, key="param:width", value=1500)
        r = self.row(self.a)
        self.assertEqual((r["p_width"], r["p_area"], r["p_wide"], r["sources"]["width"]), (1500.0, 3.0, "Yes", "instance"))

    def test_a_type_edit_updates_every_instance_of_the_type(self):
        self.x("family.type_update", id=self.fid, name="Deep", values={"depth": 220})
        self.assertEqual(self.row(self.b)["p_depth"], 220.0)
        self.assertEqual(self.row(self.a)["p_depth"], 100.0)

    def test_a_formula_edit_changes_the_derived_column(self):
        self.x("family.update", id=self.fid, parameters={"area": {"expression": "width * height * 2"}})
        self.assertAlmostEqual(self.row(self.a)["p_area"], 4.0)

    def test_a_new_parameter_becomes_a_column(self):
        self.x("family.update", id=self.fid, parameters={"fin": {"default": 40}})
        self.assertIn("p_fin", [c["key"] for c in self.schedule()["columns"]])
        self.assertEqual(self.row(self.a)["p_fin"], 40.0)

    def test_deleting_an_instance_removes_its_row_and_undo_brings_it_back(self):
        self.x("model.delete", id=self.b)
        self.assertEqual([r["id"] for r in self.schedule()["rows"]], [self.a, self.c])
        self.p.undo()
        self.assertEqual(self.schedule()["count"], 3)

    def test_placing_another_instance_adds_a_row(self):
        d = self.place([5000, 1000], level=self.l0)
        self.assertEqual(self.schedule()["count"], 4)
        self.assertEqual(self.row(d)["p_area"], 2.0)


class Elsewhere(Base):
    def test_the_view_is_a_schedule_in_the_project_browser(self):
        self.assertIn("Panel Schedule", repr(self.p.tree()))

    def test_the_csv_has_units_in_the_headers_and_the_total(self):
        csv = D.schedule_csv(self.schedule())
        lines = csv.strip().split("\r\n")
        self.assertIn("Width (mm)", lines[0])
        self.assertIn("Area (formula) (m2)", lines[0])
        self.assertEqual(len(lines), 1 + 3 + 1)
        self.assertTrue(lines[-1].startswith("Total"))
        self.assertIn("5.9", lines[-1])

    def test_the_project_report_carries_it(self):
        rid = self.x("report.create", name="R", sections=["schedules"])["id"]
        md = RP.view(self.p, rid)["markdown"]
        self.assertIn("Panel Schedule", md)
        self.assertIn("Area (formula) (m2)", md)

    def test_the_properties_of_the_view_count_the_rows(self):
        rows = [r for g in self.p.properties({"view": self.vid})["groups"] for r in g["rows"] if r["label"] in ("Lists", "Rows")]
        self.assertEqual({r["label"]: r["value"] for r in rows}, {"Lists": "instances of one family", "Rows": "3"})

    def test_a_schedule_view_survives_save_and_reopen(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "project.spadra"
            self.p.save(target)
            q = Project.open(target)
            s = q.schedule(self.vid)
            self.assertEqual((s["count"], s["category"], s["family"]), (3, "family", self.fid))
            self.assertAlmostEqual(s["totals"]["p_area"], 5.9, places=9)


class Refusals(Base):
    def test_one_schedule_per_family(self):
        with self.assertRaises(Conflict):
            self.x("view.add_family_schedule", family=self.fid)

    def test_unknown_family(self):
        with self.assertRaises((NotFound, BadRequest)):
            self.x("view.add_family_schedule", family="nope")

    def test_a_deleted_family_leaves_an_empty_schedule_that_says_so(self):
        self.x("model.delete", id=self.a)
        self.x("model.delete", id=self.b)
        self.x("model.delete", id=self.c)
        self.x("family.delete", id=self.fid)
        s = self.schedule()
        self.assertEqual((s["count"], s["rows"]), (0, []))
        self.assertIn("no longer exists", s["note"])
        self.assertEqual(self.p.properties({"view": self.vid})["groups"][-1]["rows"][-1]["value"], "0")           # the browser still opens it

    def test_the_ordinary_schedule_dialog_is_unchanged(self):
        self.assertNotIn("family", D.SCHEDULES)
        self.x("view.add_schedule", category="door")
        self.assertEqual(self.p.schedule([v for v in self.p.manifest["views"] if v.get("category") == "door"][0]["id"])["category"], "door")


# ----------------------------------------------------------------------------------------------------
# family nl
# Requirement in words -> typed family draft (report 8.2). A fixed pattern interpreter, so these tests pin what it recognises, what it reports as not understood, and
# that it never chooses an engineering value invisibly: the report's own worked numbers (4.4-4.6) come out of the drafts, and nothing is created without a person's approval.
REPORT_WINDOW = "Create a configurable three-panel window with adjustable width and height"
ANSWERS = {"width": 1500, "height": 1200, "frame_width": 60, "mullion": 40}


def open_names(draft):
    return [u["parameter"] for u in draft["unresolved"] if u["blocking"]]


class Understanding(unittest.TestCase):
    def test_understanding(self):
        with self.subTest("the reports example request"):
            d = NL.interpret(REPORT_WINDOW)
            self.assertEqual((d["status"], d["kind"], d["template"]), ("needs_input", "window", "window"))
            self.assertEqual([(e["parameter"], e["value"], e["basis"]) for e in d["extracted"]], [("panels", 3, "explicit")])
            self.assertEqual(d["adjustable"], ["height", "width"])
            params = d["family"]["parameters"]
            self.assertNotIn("scope", {k: v for k, v in params["width"].items() if k != "scope"})            # width and height may differ per placed window ...
            self.assertEqual((params["width"]["scope"], params["height"]["scope"]), ("instance", "instance"))
            self.assertEqual(params["frame_width"]["scope"], "type")                                           # ... and nothing else was made adjustable
            self.assertEqual(d["generator"], {"kind": "box", "verified": True, "note": d["generator"]["note"]})
            self.assertIn("procedural.lights", d["generator"]["note"])
            self.assertFalse(d["interpreter"]["language_model"])
        with self.subTest("it asks rather than choosing"):
            d = NL.interpret(REPORT_WINDOW)
            self.assertEqual(open_names(d), ["width", "height", "frame_width", "mullion"])
            self.assertFalse(d["commit_allowed"])
            by_name = {u["parameter"]: u for u in d["unresolved"]}
            self.assertTrue(by_name["frame_width"]["question"])
            self.assertEqual(by_name["frame_width"]["template_default"], 60)                                    # a starting point, shown and not silently used
            self.assertFalse(by_name["max_panel_span"]["blocking"])                                            # the report's other example of an open choice
            self.assertIsNone(by_name["max_panel_span"]["template_default"])
        with self.subTest("answers resolve the choices and give the reports window numbers"):
            d = NL.interpret(REPORT_WINDOW, overrides=ANSWERS)
            self.assertEqual(d["status"], "draft")
            self.assertTrue(d["commit_allowed"])
            v = d["preview"]["values"]
            self.assertEqual((v["clear_span"], v["show_muntin"]), (1380.0, True))                              # section 4.5: 1500 - 2 * 60
            self.assertAlmostEqual(v["light_width"], 1300 / 3, places=6)                                       # (1380 - 80) / 3 = 433.33 mm
            self.assertEqual({e["parameter"]: e["basis"] for e in d["extracted"]}["frame_width"], "given")
        with self.subTest("door numbers from the report"):
            d = NL.interpret("a single-leaf door 900 x 2100 with frame 35 mm and clearance 10 mm")
            self.assertEqual(d["status"], "draft")
            v = d["preview"]["values"]
            self.assertEqual((v["clear_width"], v["clearance_budget"], v["show_threshold"]), (830.0, 820.0, True))   # section 4.4, Table 5
            self.assertTrue(any("width x height" in a for a in d["assumptions"]))                              # the order of "900 x 2100" is stated as an assumption
            self.assertTrue(any("millimetres were assumed" in a for a in d["assumptions"]))
        with self.subTest("beam numbers from the report and what is not modelled"):
            d = NL.interpret("a timber beam 200 mm wide, 400 mm deep and 4 m span")
            self.assertEqual(d["status"], "draft")
            v = d["preview"]["values"]
            self.assertAlmostEqual(v["area"], 0.08)                                                            # m^2
            self.assertAlmostEqual(v["second_moment"] * 1e-12, 0.0010667, places=7)                             # mm^4 -> m^4, section 4.6
            self.assertEqual(d["preview"]["units"]["area"], "m2")
            self.assertEqual({e["parameter"]: e["value"] for e in d["extracted"]}, {"width": 200.0, "height": 400.0, "depth": 4000.0})
            self.assertIn("timber", [i["phrase"] for i in d["not_modelled"]])
            self.assertTrue(any("loads, supports and material" in a for a in d["assumptions"]))
        with self.subTest("units and ranges"):
            d = NL.interpret("window 120 cm wide, 1.2 m high, 3 lights, frame 60 mm, mullion 40 mm, width between 900 and 1800 mm")
            self.assertEqual({e["parameter"]: e["value"] for e in d["extracted"] if e["parameter"] in ("width", "height")}, {"width": 1200.0, "height": 1200.0})
            self.assertEqual((d["family"]["parameters"]["width"]["min"], d["family"]["parameters"]["width"]["max"]), (900.0, 1800.0))
            self.assertEqual(d["status"], "draft")
        with self.subTest("a range without a default leaves the default open"):
            d = NL.interpret("window width between 800 and 1600 mm, 1.2 m high, 2 lights")
            self.assertIn("width", open_names(d))
            self.assertEqual(d["family"]["parameters"]["width"]["min"], 800.0)
        with self.subTest("what it cannot model is listed not dropped"):
            d = NL.interpret("a triple-glazed window with u-value 1.1, fire rated, arched top, 1200 x 1500, 2 lights, frame 60, mullion 40")
            phrases = " | ".join(i["phrase"] for i in d["not_modelled"]).lower()
            for expected in ("triple-glaz", "u-value", "fire", "arch"):
                self.assertIn(expected, phrases)
            self.assertTrue(all(i["why"] for i in d["not_modelled"]))

    def test_understanding_2(self):
        with self.subTest("the door hinge is reported as set on the placed door"):
            d = NL.interpret("left hand door 900 x 2100 frame 35 mm clearance 10 mm")
            self.assertIn("hinge / swing", [i["phrase"] for i in d["not_modelled"]])
        with self.subTest("an optional span limit becomes a checked rule"):
            ok = NL.interpret("window 1200 x 1500, 2 lights, frame 50, mullion 40, max panel span 700 mm")
            self.assertEqual(ok["status"], "draft")
            self.assertTrue(ok["preview"]["values"]["span_ok"])
            self.assertEqual(ok["preview"]["values"]["light_width"], 530.0)
            self.assertNotIn("max_panel_span", [u["parameter"] for u in ok["unresolved"]])
            bad = NL.interpret("window 1200 x 1500, 3 lights, frame 60, mullion 40, max panel span 300 mm")      # lights come out at 333 mm: wider than the limit
            self.assertEqual(bad["status"], "invalid")
            self.assertFalse(bad["commit_allowed"])
            self.assertIn("light_width", bad["preview"]["refused"])
        with self.subTest("a value outside the template range is a visible choice"):
            d = NL.interpret("window 5000 mm wide, 1200 mm high, 3 lights, frame 60, mullion 40")
            self.assertEqual(d["family"]["parameters"]["width"]["max"], 5000.0)
            self.assertIn("width", open_names(d))
            self.assertFalse(d["commit_allowed"])
        with self.subTest("same text same draft"):
            self.assertEqual(NL.interpret(REPORT_WINDOW), NL.interpret(REPORT_WINDOW))
        with self.subTest("unsupported and ambiguous requests say so"):
            d = NL.interpret("a spiral staircase")
            self.assertEqual((d["status"], d["commit_allowed"], d["kind"]), ("unsupported", False, None))
            self.assertEqual(sorted(d["supported"]), ["beam", "door", "window"])
            both = NL.interpret("a window next to a door")
            self.assertEqual(both["status"], "unsupported")
            self.assertIn("more than one", both["reason"])
        with self.subTest("bad input is refused"):
            for text in ("", "   ", "x" * 2001, None):
                with self.assertRaises(BadRequest):
                    NL.interpret(text)
            for text, extra in (("door 900 x 2100 frame 450 mm clearance 10 mm", {}), ("window with 20 lights", {}), ("window width between 1600 and 800 mm", {}),
                                (REPORT_WINDOW, {"overrides": {"nonsense": 1}})):
                with self.subTest(text=text):
                    with self.assertRaises(BadRequest):
                        NL.interpret(text, **extra)
        with self.subTest("creating the draft touches nothing"):
            p = Project.create("N")
            revision = p.revision
            NL.interpret(REPORT_WINDOW, overrides=ANSWERS)
            self.assertEqual((p.revision, FM.families(p)), (revision, []))


class Proposal(unittest.TestCase):
    def setUp(self):
        self.p = Project.create("N")

    def test_open_choices_block_the_proposal_and_are_listed(self):
        with self.assertRaises(BadRequest) as ctx:
            NL.propose(self.p, REPORT_WINDOW)
        self.assertEqual([u["parameter"] for u in ctx.exception.details["unresolved"]], ["width", "height", "frame_width", "mullion"])
        self.assertEqual(FM.families(self.p), [])

    def test_accepting_a_default_is_explicit_and_recorded(self):
        out = NL.propose(self.p, REPORT_WINDOW, accept=["width", "height", "frame_width", "mullion"])
        text = out["proposal"]["proposal"]["explanation"]
        self.assertIn("Accepted at its template default: frame_width", text)
        self.assertEqual(FM.families(self.p), [])                                                           # a proposal changes nothing
        with self.assertRaises(BadRequest):
            NL.propose(self.p, REPORT_WINDOW, accept=["width", "height", "frame_width"])                    # one still open

    def test_a_proposal_needs_approval_then_creates_the_family_and_can_be_undone(self):
        out = NL.propose(self.p, REPORT_WINDOW, overrides=ANSWERS)
        prop = out["proposal"]["proposal"]
        self.assertEqual(prop["operation"], ["family.define"])
        self.assertEqual(FM.families(self.p), [])
        with self.assertRaises(Conflict):
            ASSISTANT.run(self.p, prop["id"])                                                                 # no consent, no run
        ASSISTANT.approve(self.p, prop["id"])
        fam = FM.describe(self.p, FM.families(self.p)[0])
        by = {r["name"]: r for r in fam["parameters"]}
        self.assertEqual((by["width"]["default"], by["clear_span"]["expression"]), (1500.0, "width - 2 * frame_width"))
        values = FM.values(self.p, self.p.model.instantiate(fam["id"], {}, name="check"))                   # SGEO's own evaluation of the committed family
        self.assertAlmostEqual(values["clear_span"], 1.380, places=9)
        self.assertEqual(by["width"]["scope"], "instance")
        self.assertEqual(by["frame_width"]["scope"], "type")
        self.p.undo()
        self.assertEqual(FM.families(self.p), [])

    def test_a_rejected_proposal_creates_nothing(self):
        out = NL.propose(self.p, REPORT_WINDOW, overrides=ANSWERS)
        ASSISTANT.reject(self.p, out["proposal"]["proposal"]["id"])
        self.assertEqual(FM.families(self.p), [])

    def test_a_proposal_made_before_another_change_is_stale(self):
        out = NL.propose(self.p, REPORT_WINDOW, overrides=ANSWERS)
        self.p.execute("family.from_template", {"template": "beam"})
        with self.assertRaises(Conflict):
            ASSISTANT.approve(self.p, out["proposal"]["proposal"]["id"])
        self.assertEqual(len(FM.families(self.p)), 1)

    def test_unsupported_and_invalid_drafts_are_not_proposed(self):
        with self.assertRaises(BadRequest):
            NL.propose(self.p, "a spiral staircase")
        with self.assertRaises(BadRequest):
            NL.propose(self.p, "window 1200 x 1500, 3 lights, frame 60, mullion 40, max panel span 300 mm")

    def test_the_family_name_stays_unique(self):
        for _ in range(2):
            out = NL.propose(self.p, REPORT_WINDOW, overrides=ANSWERS)
            ASSISTANT.approve(self.p, out["proposal"]["proposal"]["id"])
        self.assertEqual(sorted(f["name"] for f in FM.families(self.p)), ["Window", "Window 2"])


class Http(ServerCase):
    def test_draft_and_propose_routes(self):
        a = self.api
        a.post("/api/project/new", {"name": "N", "unit": "mm"})
        d = a.post("/api/families/draft", {"text": REPORT_WINDOW})
        self.assertEqual((d["status"], d["kind"]), ("needs_input", "window"))
        status, out = a.call("POST", "/api/families/draft/propose", {"text": REPORT_WINDOW})
        self.assertEqual(status, 400)
        self.assertEqual([u["parameter"] for u in out["error"]["details"]["unresolved"]][:2], ["width", "height"])
        out = a.post("/api/families/draft/propose", {"text": REPORT_WINDOW, "overrides": ANSWERS})
        self.assertEqual(out["message"]["proposal"]["status"], "pending")
        self.assertEqual(a.get("/api/families")["families"], [])
        self.assertEqual(a.call("POST", "/api/families/draft", {"text": ""})[0], 400)


if __name__ == "__main__":
    unittest.main()
