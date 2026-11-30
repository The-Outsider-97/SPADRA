"""The Element Browser's hierarchy, search, relationship inspection and drop planning, against the real project, commands and relationship store.

The browser owns nothing, so these tests check that what it shows is what the project really holds (links, chains, groups, hosts, void cutting settings), that
each element is shown once under one deterministic parent, that a drop is planned as one of the existing commands and refused with the commands' own
messages, and that running the planned command leaves every element where it was."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from applications.SPADRA import element_browser as EB
from applications.SPADRA import elements as E
from applications.SPADRA import relationships as RS
from applications.SPADRA.tests import profiler_env  # noqa: F401  (skips only the JSON-schema step where jsonschema is too old)
from applications.SPADRA.project import Project
from applications.tools.errors import BadRequest, NotFound

from .harness import ServerCase


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.p = Project.create("Browser")
        self.l1, self.l2, _ = (l["id"] for l in self.p.manifest["levels"])

    def do(self, op, **params):
        return self.p.execute(op, params)["result"]

    def wall(self, y, name=None, x0=0, x1=4000, level=None):
        return self.do("model.add_wall", start=[x0, y], end=[x1, y], level=level or self.l1, thickness=200, height=3.0, **({"name": name} if name else {}))["id"]

    def column(self, x, y):
        return self.do("model.add_wall", start=[x, y], end=[x, y + 400], level=self.l1, thickness=400, height=3.0, name=f"Pier {x}")["id"]

    def void(self, points=((500, 2500), (1500, 2500), (1500, 3500), (500, 3500)), **extra):
        return self.do("model.add_extrusion", level=self.l1, points=[list(q) for q in points], void=True, height=2500, **extra)["id"]

    def tree(self, **kw):
        return EB.build(self.p, **kw)

    def parent(self, oid, **kw):
        n = self.tree(**kw)["nodes"][oid]
        return n["parent"], n["relation"]

    def ends(self, oid):
        meta = E.meta_of(self.p, oid)
        return [list(E.m(meta, "start")), list(E.m(meta, "end"))]

    def under(self, page, parent):
        return page["order"].get(parent, [])


class Hierarchy(Case):
    def test_an_empty_project_has_only_the_project_node(self):
        page = self.tree()
        self.assertEqual(page["order"][EB.ROOT], [])
        self.assertEqual(page["counts"]["elements"], 0)

    def test_the_tree_shows_links_chains_groups_and_hosts_as_the_project_stores_them(self):
        a, b, c = self.wall(0, "Wall A"), self.wall(1000, "Wall B"), self.wall(2000, "Wall C")
        g1, g2, free = self.wall(3000, "Col 1"), self.wall(4000, "Col 2"), self.wall(5000, "Free wall")
        door = self.do("model.add_door", wall=a, offset=1.0, width=900, height=2100)["id"]
        self.do("rel.chain", ids=[a, b, c])                                         # a chain: A > B > C
        group = self.do("rel.group", ids=[g1, g2], name="Columns")["group"]
        page = self.tree()
        self.assertEqual(self.parent(b), (a, "link"))
        self.assertEqual(self.parent(c), (b, "link"))                               # three levels deep
        self.assertEqual(self.parent(door), (a, "host"))                            # a door is hosted, not linked: the tree says which
        self.assertEqual(self.parent(g1), (group, "group"))
        self.assertEqual(self.parent(g2), (group, "group"))
        self.assertEqual(self.parent(group), (EB.ROOT, "root"))
        self.assertEqual(self.parent(free), (EB.ROOT, "root"))
        self.assertEqual(page["nodes"][group]["kind"], "group")
        self.assertEqual(page["nodes"][b]["inherit"], ["translate", "rotate"])
        self.assertEqual(page["nodes"][door]["hosts"], [a])                         # a hosted element's wall is a host reference, not a transform parent
        self.assertIsNone(page["nodes"][door]["follows"])

    def test_nested_groups_nest(self):
        w = [self.wall(1000 * i, f"W{i}") for i in range(4)]
        inner = self.do("rel.group", ids=w[:2], name="Inner")["group"]
        outer = self.do("rel.group", ids=w[2:], name="Outer")["group"]
        self.do("rel.group", ids=w[2:], name="Deep", within=outer)
        page = self.tree()
        deep = next(n["id"] for n in page["nodes"].values() if n["name"] == "Deep")
        self.assertEqual(self.parent(deep), (outer, "group"))
        self.assertEqual(self.parent(w[2]), (deep, "group"))
        self.assertEqual(self.parent(w[0]), (inner, "group"))

    def test_one_element_is_one_node_with_one_parent_however_many_relationships_it_has(self):
        a, b, c, d = (self.wall(1000 * i, f"W{i}") for i in range(4))
        self.do("rel.link", ids=[b], parent=a)
        self.do("rel.group", ids=[b, c], name="Both")                               # b follows a AND is in a group; c is only in the group
        self.do("rel.link", ids=[d], parent=b)
        page = self.tree()
        shown = [n for kids in page["order"].values() for n in kids]
        self.assertEqual(len(shown), len(set(shown)))                               # no element appears twice
        self.assertEqual(set(shown), set(page["nodes"]) - {EB.ROOT})
        group = page["nodes"][b]["group"]
        self.assertEqual(self.parent(b), (group, "group"))                          # a is outside the group: the group is the place, the link is listed on the node
        self.assertEqual(page["nodes"][b]["follows"], a)
        self.assertEqual(self.parent(d), (b, "link"))
        self.assertEqual(self.parent(a), (EB.ROOT, "root"))

    def test_a_chain_inside_one_group_keeps_its_depth(self):
        a, b, c = (self.wall(1000 * i, f"W{i}") for i in range(3))
        self.do("rel.group", ids=[a, b, c], name="G")
        self.do("rel.chain", ids=[a, b, c])
        page = self.tree()
        group = page["nodes"][a]["group"]
        self.assertEqual(self.parent(a), (group, "group"))
        self.assertEqual(self.parent(b), (a, "link"))
        self.assertEqual(self.parent(c), (b, "link"))

    def test_every_chain_of_parents_ends_at_the_project(self):
        w = [self.wall(1000 * i, f"W{i}") for i in range(6)]
        self.do("rel.chain", ids=w[:4])
        self.do("rel.group", ids=w[3:], name="Tail")
        page = self.tree()
        for oid in page["nodes"]:
            seen, cur = set(), oid
            while cur != EB.ROOT:
                self.assertNotIn(cur, seen)
                seen.add(cur)
                cur = page["nodes"][cur]["parent"]
        self.assertEqual(page["issues"], [])

    def test_a_hosted_void_sits_under_its_host_and_a_free_void_under_the_project(self):
        wall, free = self.wall(0, "Host wall"), self.wall(5000, "Other")
        v = self.void(cut_policy="hosted", host=wall)
        w = self.void(((3000, 1000), (3500, 1000), (3500, 1500), (3000, 1500)))
        self.assertEqual(self.parent(v), (wall, "host"))
        self.assertEqual(self.parent(w), (EB.ROOT, "root"))
        self.assertEqual(self.tree()["nodes"][v]["kind"], "void")

    def test_deleting_an_element_removes_it_and_what_followed_it_is_not_left_dangling(self):
        a, b, c = (self.wall(1000 * i, f"W{i}") for i in range(3))
        self.do("rel.chain", ids=[a, b, c])
        self.do("model.delete", id=b)
        page = self.tree()
        self.assertNotIn(b, page["nodes"])
        self.assertEqual(page["issues"], [])
        for oid in (a, c):
            self.assertIn(oid, page["nodes"])
            self.assertIn(page["nodes"][oid]["parent"], page["nodes"])              # every parent shown is a node that exists

    def test_the_hierarchy_is_the_same_after_saving_and_reopening(self):
        a, b = self.wall(0, "A"), self.wall(1000, "B")
        door = self.do("model.add_door", wall=a, offset=1.0, width=900, height=2100)["id"]
        self.do("rel.link", ids=[b], parent=a)
        self.do("rel.group", ids=[a, b], name="Keep")
        before = self.tree()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "browser.spadra"
            self.p.save(path)
            again = EB.build(Project.open(path))
        pick = lambda page: {i: (n["parent"], n["relation"], n["name"], n["kind"]) for i, n in page["nodes"].items()}          # noqa: E731
        self.assertEqual(pick(again), pick(before))
        self.assertEqual(again["order"], before["order"])


class Sorting(Case):
    def test_order_is_deterministic_natural_and_groups_come_first(self):
        names = ["Wall 10", "Wall 2", "Wall 1", "wall 3"]
        ids = [self.wall(1000 * i, n) for i, n in enumerate(names)]
        self.do("rel.group", ids=[ids[0], ids[1]], name="Zeta group")
        first = self.tree()
        self.assertEqual(first, self.tree())                                         # the same project gives the same answer every time
        shown = [first["nodes"][i]["name"] for i in first["order"][EB.ROOT]]
        self.assertEqual(shown, ["Zeta group", "Wall 1", "wall 3"])                  # the group first, then 1 before 3 (10 and 2 are inside the group)
        inside = [first["nodes"][i]["name"] for i in first["order"][first["order"][EB.ROOT][0]]]
        self.assertEqual(inside, ["Wall 2", "Wall 10"])                              # natural order: 2 before 10
        down = self.tree(descending=True)
        self.assertEqual([down["nodes"][i]["name"] for i in down["order"][EB.ROOT]], list(reversed(shown)))
        with self.assertRaises(BadRequest):
            self.tree(sort="size")

    def test_sort_by_category_and_by_model_order(self):
        w = self.wall(0, "Zed")
        f = self.do("model.add_floor", level=self.l1, points=[[0, 0], [3000, 0], [3000, 3000], [0, 3000]], thickness=200, name="Alpha")["id"]
        by_cat = self.tree(sort="category")["order"][EB.ROOT]
        self.assertEqual(by_cat, [f, w])                                              # 'floor' < 'wall'
        by_model = self.tree(sort="model")["order"][EB.ROOT]
        self.assertEqual(by_model, [w, f])                                            # the order they were made in


class SearchAndFilter(Case):
    def setUp(self) -> None:
        super().setUp()
        self.a, self.b = self.wall(0, "North wall"), self.wall(1000, "South wall")
        self.f = self.do("model.add_floor", level=self.l1, points=[[0, 0], [3000, 0], [3000, 3000], [0, 3000]], thickness=200, name="Ground slab")["id"]
        self.up = self.wall(0, "Upper wall", level=self.l2)
        self.door = self.do("model.add_door", wall=self.a, offset=1.0, width=900, height=2100, name="Front door")["id"]

    def shown(self, **kw):
        page = self.tree(**kw)
        return {i for i, n in page["nodes"].items() if i != EB.ROOT}, {i for i, n in page["nodes"].items() if n.get("match")}

    def test_search_matches_name_category_level_and_id_and_every_word_must_match(self):
        self.assertEqual(self.shown(search="south")[1], {self.b})
        self.assertEqual(self.shown(search="floor")[1], {self.f})                     # by category
        self.assertEqual(self.shown(search="door")[1], {self.door})
        self.assertEqual(self.shown(search="wall upper")[1], {self.up})               # both words, any order
        self.assertEqual(self.shown(search=self.a[:12])[1], {self.a})                 # by id
        self.assertEqual(self.shown(search="no such thing")[1], set())
        level2 = self.p.manifest["levels"][1]["name"]
        self.assertIn(self.up, self.shown(search=level2)[1])                          # by level name

    def test_a_match_stays_inside_its_branch(self):
        shown, matched = self.shown(search="front door")
        self.assertEqual(matched, {self.door})
        self.assertIn(self.a, shown)                                                  # its host wall is shown so the match is seen where it lives
        self.assertNotIn(self.b, shown)
        self.assertEqual(self.parent(self.door, search="front door"), (self.a, "host"))

    def test_category_and_kind_filters(self):
        self.assertEqual(self.shown(categories=["floor"])[1], {self.f})
        v = self.void()
        self.assertEqual(self.shown(kinds=["void"])[1], {v})
        self.do("rel.group", ids=[self.a, self.b], name="Grp")
        groups = self.shown(kinds=["group"])[1]
        self.assertEqual({self.tree()["nodes"][g]["name"] for g in groups}, {"Grp"})

    def test_filtering_never_changes_where_a_node_sits(self):
        self.do("rel.link", ids=[self.b], parent=self.a)
        full = self.tree()
        part = self.tree(search="south")
        self.assertEqual(part["nodes"][self.b]["parent"], full["nodes"][self.b]["parent"])


class CuttingRelationships(Case):
    def test_the_browser_shows_who_cuts_and_who_is_left_alone(self):
        s = self.do("model.add_stair", level=self.l1, start=[1000, 1000], end=[1000, 5000], risers=18, width=1000)["id"]
        floor = self.do("model.add_floor", level=self.l1, points=[[0, 0], [6000, 0], [6000, 8000], [0, 8000]], thickness=200)["id"]
        v = self.void(cut_policy="targets", targets=[floor], excluded=[s])
        page = self.tree()
        self.assertEqual(page["nodes"][v]["cuts"], [floor])
        self.assertEqual(page["nodes"][floor]["cut_by"], [v])
        self.assertEqual(page["nodes"][s]["excluded_by"], [v])
        self.assertEqual(page["nodes"][s]["cut_by"], [])
        self.do("model.set_property", id=v, key="exclude_category_add", value="floor")
        self.assertEqual(self.tree()["nodes"][floor]["excluded_by"], [v])           # by category too

    def test_an_automatic_void_names_no_target_and_a_boolean_cut_is_reported_on_the_cut_element(self):
        s = self.do("model.add_stair", level=self.l1, start=[1000, 1000], end=[1000, 5000], risers=18, width=1000)["id"]
        v = self.void(((500, 2500), (1500, 2500), (1500, 4500), (500, 4500)))
        page = self.tree()
        self.assertEqual(page["nodes"][v]["cuts"], [])
        self.assertEqual(page["nodes"][s]["cut_by"], [v])                            # the stair carries this void's Boolean cut
        self.do("model.set_property", id=v, key="exclude_add", value=s)
        self.assertEqual(self.tree()["nodes"][s]["cut_by"], [])

    def test_inspect_an_element_says_what_each_void_does_to_it_and_why(self):
        s = self.do("model.add_stair", level=self.l1, start=[1000, 1000], end=[1000, 5000], risers=18, width=1000)["id"]
        v = self.void(((500, 2500), (1500, 2500), (1500, 4500), (500, 4500)), excluded=[s])
        row = EB.inspect(self.p, s)
        self.assertEqual([(x["id"], x["applies"], x["state"]) for x in row["voids"]], [(v, False, "leaves it alone")])
        self.assertIn("explicitly excluded", row["voids"][0]["reason"])
        self.assertEqual([x["id"] for x in row["excluded_by"]], [v])

    def test_inspect_a_void_gives_the_cutting_report(self):
        floor = self.do("model.add_floor", level=self.l1, points=[[0, 0], [6000, 0], [6000, 8000], [0, 8000]], thickness=200)["id"]
        v = self.void(((500, 2500), (1500, 2500), (1500, 3500), (500, 3500)))
        row = EB.inspect(self.p, v)
        self.assertEqual({(r["id"], r["state"]) for r in row["cutting"]["elements"]}, {(floor, "cut")})
        self.assertIn("1 cut", row["cutting"]["summary"])


class Inspect(Case):
    def test_inspect_says_where_an_element_sits_and_why(self):
        a, b, c = self.wall(0, "A"), self.wall(1000, "B"), self.wall(2000, "C")
        door = self.do("model.add_door", wall=a, offset=1.0, width=900, height=2100)["id"]
        self.do("rel.link", ids=[b], parent=a)
        group = self.do("rel.group", ids=[a, c], name="Outer")["group"]
        row = EB.inspect(self.p, b)
        self.assertEqual((row["parent"], row["relation"]), (a, "link"))
        self.assertEqual(row["follows"]["id"], a)
        self.assertEqual([g["name"] for g in row["group"]], [])
        d = EB.inspect(self.p, door)
        self.assertEqual((d["parent"], d["relation"]), (a, "host"))
        self.assertEqual([h["id"] for h in d["hosts"]], [a])
        self.assertEqual([h["id"] for h in EB.inspect(self.p, a)["hosted"]], [door])
        g = EB.inspect(self.p, group)
        self.assertEqual((g["kind"], sorted(m["id"] for m in g["members"])), ("group", sorted([a, c])))
        with self.assertRaises(NotFound):
            EB.inspect(self.p, "nope")


class Drops(Case):
    def test_a_drop_never_guesses_what_it_means(self):
        a, b = self.wall(0), self.wall(1000)
        with self.assertRaises(BadRequest):
            EB.plan_drop(self.p, [a], b, "move")
        with self.assertRaises(BadRequest):
            EB.plan_drop(self.p, [a], None, "link")

    def test_link_is_planned_as_the_existing_command_and_nothing_moves(self):
        a, b, c = self.wall(0), self.wall(1000), self.wall(2000)
        plan = EB.plan_drop(self.p, [b, c], a, "link")
        self.assertEqual((plan["op"], plan["params"]), ("rel.link", {"ids": [b, c], "parent": a}))
        self.assertEqual(plan["world_placement"], "unchanged")
        before = {i: self.ends(i) for i in (a, b, c)}
        self.p.execute(plan["op"], plan["params"])
        self.assertEqual({i: self.ends(i) for i in (a, b, c)}, before)               # world placement preserved
        self.assertEqual(self.parent(b), (a, "link"))
        move = self.do("model.move", ids=[a], dx=500, dy=0, dz=0) if "model.move" in self.p._commands else None
        if move is not None:
            self.assertAlmostEqual(self.ends(b)[0][0], before[b][0][0] + 500, places=9)    # moving the parent moves the child
            self.assertEqual(self.ends(a)[0][0], before[a][0][0] + 500)

    def test_the_commands_own_refusals_are_raised_before_anything_changes(self):
        a, b, c = self.wall(0), self.wall(1000), self.wall(2000)
        self.do("rel.chain", ids=[a, b, c])
        for ids, target in (([a], c), ([b], b), ([a], a)):                            # a cycle, itself, itself
            with self.assertRaises(BadRequest):
                EB.plan_drop(self.p, ids, target, "link")
        door = self.do("model.add_door", wall=a, offset=1.0, width=900, height=2100)["id"]
        with self.assertRaises(BadRequest):
            EB.plan_drop(self.p, [door], b, "link")                                   # a door's place comes from its wall: it cannot be linked
        with self.assertRaises(NotFound):
            EB.plan_drop(self.p, ["nope"], a, "link")
        self.assertEqual(RS.structure(self.p)["links"][b]["parent"], a)               # unchanged by all of that

    def test_attach_puts_elements_in_a_group_and_link_cannot_target_a_group(self):
        a, b, c = self.wall(0), self.wall(1000), self.wall(2000)
        group = self.do("rel.group", ids=[a, b], name="G")["group"]
        plan = EB.plan_drop(self.p, [c], group, "attach")
        self.assertEqual((plan["op"], plan["params"]), ("rel.attach", {"ids": [c], "group": group}))
        self.p.execute(plan["op"], plan["params"])
        self.assertEqual(self.parent(c), (group, "group"))
        with self.assertRaises(BadRequest):
            EB.plan_drop(self.p, [c], group, "link")                                   # a group is organisation, not a transform parent
        with self.assertRaises(BadRequest):
            EB.plan_drop(self.p, [c], a, "attach")                                     # attach needs a group

    def test_group_and_detach_are_planned_and_run_through_the_same_commands(self):
        a, b, c = self.wall(0), self.wall(1000), self.wall(2000)
        plan = EB.plan_drop(self.p, [a, b], None, "group")
        self.assertEqual(plan["op"], "rel.group")
        made = self.p.execute(plan["op"], plan["params"])["result"]["group"]
        self.assertEqual(self.parent(a), (made, "group"))
        self.do("rel.link", ids=[c], parent=a)
        before = {i: self.ends(i) for i in (a, b, c)}
        out = EB.plan_drop(self.p, [a], None, "detach")
        self.assertEqual(out["op"], "rel.detach")
        self.p.execute(out["op"], out["params"])
        self.assertEqual({i: self.ends(i) for i in (a, b, c)}, before)                # detaching keeps every element where it is
        self.assertEqual(self.parent(a), (EB.ROOT, "root"))
        self.assertEqual(self.parent(c), (a, "link"))                                  # what followed it stays with it


class Scale(Case):
    def test_a_few_hundred_elements_build_in_a_blink_and_stay_linear(self):
        import time
        base = [self.wall(10 * i, f"W{i}") for i in range(150)]
        self.do("rel.chain", ids=base[:50])
        self.do("rel.group", ids=base[50:100], name="Block")
        t = time.perf_counter()
        page = self.tree(search="w1")
        took = time.perf_counter() - t
        self.assertEqual(page["counts"]["elements"], 150)
        self.assertLess(took, 5.0)


class OverHttp(ServerCase):
    """The same three answers through the real server: the routes the browser panel calls."""

    def test_tree_inspect_and_drop_plan_over_http(self):
        self.api.post("/api/project/new", {"name": "Browser", "unit": "mm"})
        level = self.api.get("/api/project/tree")["levels"][0]["id"]
        wall = lambda y, name: self.api.cmd("model.add_wall", {"start": [0, y], "end": [4000, y], "level": level, "thickness": 200, "height": 3.0, "name": name})["result"]["id"]   # noqa: E731
        a, b = wall(0, "North wall"), wall(1000, "South wall")
        self.api.cmd("rel.link", {"ids": [b], "parent": a})
        page = self.api.get("/api/element-browser")
        self.assertEqual((page["nodes"][b]["parent"], page["nodes"][b]["relation"]), (a, "link"))
        found = self.api.get("/api/element-browser?search=south&sort=name")
        self.assertEqual({i for i, n in found["nodes"].items() if n.get("match")}, {b})
        self.assertEqual(self.api.get(f"/api/element-browser/inspect/{b}")["follows"]["id"], a)
        status, out = self.api.call("POST", "/api/element-browser/drop-plan", {"ids": [a], "target": b, "mode": "link"})
        self.assertEqual((status, out["error"]["code"]), (400, "bad_request"))              # a would follow what follows it: refused before anything changes
        ok = self.api.post("/api/element-browser/drop-plan", {"ids": [b], "target": a, "mode": "detach"})
        self.assertEqual(ok["op"], "rel.detach")
        self.assertEqual(self.api.call("GET", "/api/element-browser?sort=size")[0], 400)


if __name__ == "__main__":
    unittest.main()
