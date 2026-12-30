from pathlib import Path
import tempfile
import unittest

from applications.SPADRA.modeller import geom, render, sgeo_io
from applications.SPADRA.modeller.model import Model
from applications.SPADRA.modeller.errors import ModellerError
from applications.SPADRA.modeller.session import Session


class InteractiveEdits(unittest.TestCase):
    def setUp(self):
        self.s = Session(Model())
        r = self.s.run("create_primitive", {"kind": "box", "args": {"width": 10, "height": 10, "depth": 10}})["result"]
        self.b, self.o = r["body"], r["object"]
        self.edit("convert_to_mesh")
        self.face = next(iter(self.mesh().f))
        self.v = self.mesh().f[self.face]

    def mesh(self):
        return self.s.state.bodies[self.b].mesh

    def edit(self, op, **args):
        return self.s.run(op, dict(body=self.b, **args))["result"]

    def mark(self, action, mode, ids):
        self.s.run("selection_state", dict(action=action, mode=mode, groups={self.b: ids}))

    def test_merge(self):
        for at, target in [("first",0), ("last",1), ("center",None), (list(self.mesh().v[self.v[0]]),0)]:
            old = self.mesh()
            result = self.edit("merge_vertices", vertices=self.v[:2], at=at)
            point = self.mesh().v[result["vertex"]]
            self.assertEqual(point, old.v[self.v[target]] if target is not None else
                             tuple((x+y)/2 for x,y in zip(*(old.v[v] for v in self.v[:2]))))
            self.s.undo_one()

    def test_multi_edge(self):
        before = self.mesh()
        edges = list(before.edges())[:3]
        for count in (1, 2.5, 66):
            with self.assertRaises(ModellerError):
                self.edit("split_edge", edges=edges, segments=count)
        cuts = self.edit("split_edge", edges=edges, segments=4)["cuts"]
        for e, ids in cuts.items():
            a,b = e.split("|")
            chain = [a,*ids,b]
            for u,v in zip(chain,chain[1:]):
                self.assertEqual(len(self.mesh().edges()[geom.edge_id(u,v)]),2)
                self.assertAlmostEqual(geom.length(geom.sub(self.mesh().v[u],self.mesh().v[v])),2.5)

    def test_atomic(self):
        b = self.s.run("duplicate_object", {"object":self.o})["result"]["map"][self.b]
        args = {"items":[dict(op="connect_vertices",args=dict(body=k,vertices=self.v[::2])) for k in (self.b,b)]}
        d = self.s.model.digest()
        self.s.preview("edit_selection",args)
        self.assertEqual(d,self.s.model.digest())
        args["items"][1]["args"]["vertices"] = self.v[:2]
        with self.assertRaises(ModellerError):
            self.s.run("edit_selection",args)
        self.assertEqual(d,self.s.model.digest())
        args["items"][1]["args"]["vertices"] = self.v[::2]
        self.s.run("edit_selection",args)
        self.s.undo_one()
        self.assertEqual(len(self.mesh().f),6)
        self.s.redo_one()
        self.assertEqual(len(self.s.state.bodies[b].mesh.f),7)

    def test_polygon(self):
        m = geom.PolyMesh()
        for i,p in enumerate([(0,0),(4,0),(4,4),(2,1),(0,4)]):
            m.vertex(str(i), (*p,0))
        m.face("p",list("01234"))
        model = Model()
        self.b = model.add_body(model.add_object(),dict(kind="mesh",mesh=m.to_dict()))
        self.s = Session(model)
        with self.assertRaises(ModellerError):
            self.edit("connect_vertices",vertices=["2","4"])
        self.edit("connect_vertices",vertices=["0","3","1"])
        self.assertEqual(len(self.mesh().f),3)
        self.s.undo_one()
        self.edit("subdivide_faces",faces=["p"],mode="triangles")
        self.assertEqual(sum(self.mesh().face_area(f) for f in self.mesh().f),10)

    def test_guards(self):
        child = self.s.run("link_object",{"object":self.o})["result"]["object"]
        self.s.run("reparent_object",dict(object=child,parent=self.o))
        self.s.run("set_object",dict(object=child,locked=True))
        with self.assertRaises(ModellerError):
            self.s.run("move_objects",dict(objects=[self.o],delta=[1,2,3]))
        self.s.undo_one()
        self.mark("pin","face",[self.face])
        with self.assertRaises(ModellerError):
            self.edit("move_vertices",vertices=self.v[:1],delta=[1,0,0])
        self.mark("unpin","face",[self.face])
        self.edit("delete_components",edges=[geom.edge_id(*self.v[:2])])
        self.assertEqual(len(self.mesh().f),4)

    def test_masks_and_save(self):
        def payload():
            return render.scene(self.s.model,self.s.state)["bodies"][0]
        self.mark("hide","face",[self.face])
        self.assertEqual(len(payload()["indices"]),30)
        self.mark("isolate","vertex",self.v[:2])
        self.assertEqual(payload()["vertex_ids"],[v for v in self.mesh().v if v in self.v[:2]])
        self.mark("exit","vertex",[])
        self.assertEqual(len(payload()["indices"]),30)
        self.mark("pin","vertex",self.v[:1])
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder)/"editable.sgeo")
            sgeo_io.save(self.s,path)
            other,_ = sgeo_io.open_file(path)
            body = other.model.body(self.b)
            self.assertEqual(body["pins"]["vertex"],self.v[:1])
            self.assertEqual(body["source_definition"]["base"]["kind"],"box")


    def test_isolated_subdivision_keeps_children_and_ids(self):
        self.mark("isolate","face",[self.face])
        kids = self.edit("subdivide_faces",faces=[self.face],mode="quad")["faces"][self.face]
        self.assertIn(self.face,kids)
        self.assertEqual(len(kids),4)
        visible = render.scene(self.s.model,self.s.state)["bodies"][0]
        self.assertEqual(len(visible["indices"]),24)
        self.assertEqual(len(self.mesh().f),9)
        self.assertEqual(self.s.state.reports[self.b]["class"],"closed_solid")
        self.mark("exit","face",[])
        self.edit("subdivide_faces",faces=[self.face],mode="fan")
        self.assertEqual(len(self.mesh().f),12)

    def test_pinned_edge_rejects_split_preview_and_commit(self):
        e = next(iter(self.mesh().edges()))
        self.mark("pin","edge",[e])
        before = self.s.model.digest()
        for run in (self.s.preview,self.s.run):
            with self.assertRaises(ModellerError):
                run("split_edge",dict(body=self.b,edges=[e]))
            self.assertEqual(before,self.s.model.digest())
        self.mark("unpin","edge",[e])
        self.mark("isolate","edge",[e])
        self.edit("split_edge",edges=[e],segments=3)
        visible = render.scene(self.s.model,self.s.state)["bodies"][0]
        self.assertEqual(len(visible["edges"]),6)

    def test_material_link_and_reference(self):
        self.s.run("define_material",dict(name="Oak",colour="#aaaa00"))
        self.edit("set_body",material="Oak")
        instance = self.s.run("link_object",dict(object=self.o))["result"]["bodies"][self.b]
        copy = self.s.run("duplicate_object",dict(object=self.o))["result"]["map"][self.b]
        ref = self.edit("make_reference",kind="vertex",element=self.v[0])["reference"]
        self.edit("merge_vertices",vertices=self.v[:2],at="last")
        self.assertEqual(self.s.model.d["references"][ref]["element"],self.v[1])
        self.assertEqual(len(self.s.state.bodies[instance].mesh.v),7)
        self.assertEqual(len(self.s.state.bodies[copy].mesh.v),8)
        self.assertEqual(self.s.model.body(instance)["material"],"Oak")

    def test_dissolve_internal_seam(self):
        diagonal = geom.edge_id(*self.v[::2])
        self.edit("connect_vertices",vertices=self.v[::2])
        self.assertIn(diagonal,self.mesh().edges())
        self.edit("delete_components",edges=[diagonal])
        self.assertEqual(len(self.mesh().f),6)
        self.assertNotIn(diagonal,self.mesh().edges())
        self.assertEqual(self.s.state.reports[self.b]["class"],"closed_solid")

    def test_solver_and_menu_share_pins(self):
        self.mark("pin","object",[self.o])
        self.assertIn(self.o,self.s.run("constraints")["result"]["pinned"])
        with self.assertRaises(ModellerError):
            self.s.run("move_objects",dict(objects=[self.o],delta=[1,0,0]))
        self.s.run("pin_object",dict(object=self.o,pinned=False))
        self.s.run("move_objects",dict(objects=[self.o],delta=[1,0,0]))
        self.assertEqual(self.s.model.object(self.o)["transform"]["pos"][0],1)
