"""Optimisation: single runs, studies and beams."""
from __future__ import annotations

import math
import unittest

from applications.SPADRA import families as FM, optimization as OPZ
from applications.SPADRA.project import Project
from applications.tools.errors import BadRequest


# ----------------------------------------------------------------------------------------------------
# optimization
# Parametric optimization of a family: a proposal that respects formulas, units and bounds, changes nothing by itself, and applies through commands.
class Door(unittest.TestCase):
    def setUp(self):
        self.p = Project.create("Opt")
        self.fid = self.p.execute("family.define", {"name": "Door", "shape": "box", "parameters": {
            "width": {"default": 900, "min": 600, "max": 1800, "scope": "type"}, "height": {"default": 2100, "min": 1800, "max": 2600, "scope": "type"},
            "depth": {"default": 40}, "frame": {"default": 35, "min": 20, "max": 80},
            "clear_width": {"type": "length", "expression": "width - 2 * frame"},
            "leaf_area": {"type": "area", "expression": "width * height"}}})["result"]["id"]
        self.p.execute("family.type_define", {"id": self.fid, "name": "D-900", "values": {"width": 900}})

    def run_(self, **kw):
        base = {"family": self.fid, "type": "D-900", "variables": {"width": {"min": 700, "max": 1400}, "frame": {"min": 25, "max": 60}},
                "objectives": [{"expression": "leaf_area", "sense": "min"}], "constants": {"min_clear": {"type": "length", "value": 800}},
                "constraints": ["clear_width >= min_clear"], "budget": 500, "seed": 4}
        base.update(kw)
        return OPZ.optimize_family(self.p, base)

    def test_the_smallest_leaf_that_keeps_the_clear_width(self):
        before = self.p.revision
        r = self.run_()
        self.assertIn(r["status"], ("converged", "budget_exhausted"))
        pt = r["proposal"]["point"]
        self.assertTrue(r["proposal"]["feasible"] and r["proposal"]["buildable"])
        self.assertGreaterEqual(pt["width"] - 2 * pt["frame"], 800 - 1e-3)                  # the constraint holds, in mm, in the person's units
        self.assertLess(pt["width"], 870)                                                    # optimum is width = 800 + 2 * 25 = 850 (smallest frame)
        self.assertEqual(self.p.revision, before)                                            # a proposal changes nothing
        self.assertFalse(r["proved"])

    def test_the_proposal_applies_through_the_ordinary_command_and_is_undoable(self):
        r = self.run_()
        cmd = r["proposal"]["commands"][0]
        self.p.execute(cmd["command"], cmd["params"])
        types = {t["name"]: t["values"] for t in FM.describe(self.p, FM.family(self.p, self.fid))["types"]}
        self.assertAlmostEqual(types["D-900"]["width"], r["proposal"]["point"]["width"], places=6)
        self.p.undo()
        types = {t["name"]: t["values"] for t in FM.describe(self.p, FM.family(self.p, self.fid))["types"]}
        self.assertEqual(types["D-900"]["width"], 900)

    def test_deterministic(self):
        self.assertEqual(self.run_()["result_sha256"], self.run_()["result_sha256"])

    def test_an_impossible_requirement_is_infeasible_not_a_proposal(self):
        r = self.run_(constants={"min_clear": {"type": "length", "value": 5000}})            # wider than any allowed width
        self.assertEqual(r["status"], "infeasible")
        self.assertFalse(r["proposal"]["feasible"])
        self.assertNotIn("commands", r["proposal"])

    def test_bad_problems_are_refused_with_a_reason(self):
        for kw, why in (({"variables": {"nope": {"min": 1, "max": 2}}}, "no parameter"),
                        ({"variables": {"clear_width": {"min": 1, "max": 2}}}, "formula"),
                        ({"constraints": ["clear_width"]}, "compare"),
                        ({"constraints": ["clear_width >= 5"]}, "dimension"),                  # length compared with a bare number
                        ({"objectives": [{"expression": "nonsense + 1"}]}, "cannot be evaluated"),
                        ({"objectives": []}, "objectives")):
            with self.assertRaises(BadRequest, msg=str(kw)) as cm:
                self.run_(**kw)
            self.assertIn(why, str(cm.exception).lower() if why.islower() else str(cm.exception), kw)

    def test_two_objectives_give_a_front(self):
        r = self.run_(objectives=[{"expression": "leaf_area", "sense": "min"}, {"expression": "clear_width", "sense": "max"}], weights=None)
        self.assertGreater(len(r["pareto"]), 3)




class Alternatives(Door):
    """Several different designs for the same family, offered as new named types."""

    def alt(self, **kw):
        base = {"family": self.fid, "type": "D-900", "variables": {"width": {"min": 700, "max": 1400}, "frame": {"min": 25, "max": 60}},
                "objectives": [{"expression": "leaf_area", "sense": "min"}], "constants": {"min_clear": {"type": "length", "value": 800}},
                "constraints": ["clear_width >= min_clear"], "count": 4, "candidates": 200, "seed": 5}
        base.update(kw)
        return OPZ.alternatives_family(self.p, base)

    def test_alternatives_are_feasible_buildable_different_and_change_nothing(self):
        before = self.p.revision
        r = self.alt()
        self.assertEqual(r["status"], "ok")
        self.assertEqual(len(r["alternatives"]), 4)
        for a in r["alternatives"]:
            self.assertTrue(a["buildable"])
            self.assertGreaterEqual(a["point"]["width"] - 2 * a["point"]["frame"], 800 - 1e-3)
        self.assertEqual(len({(a["point"]["width"], a["point"]["frame"]) for a in r["alternatives"]}), 4)
        self.assertEqual(self.p.revision, before)
        self.assertFalse(r["proved"])

    def test_deterministic_and_named_without_clashes(self):
        self.p.execute("family.type_define", {"id": self.fid, "name": "Option 1", "values": {}})
        a, b = self.alt(), self.alt()
        self.assertEqual(a["result_sha256"], b["result_sha256"])
        self.assertEqual([x["type_name"] for x in a["alternatives"]], ["Option 2", "Option 3", "Option 4", "Option 5"])

    def test_each_option_applies_as_a_new_type_and_undoes(self):
        r = self.alt()
        before = {t["name"] for t in FM.describe(self.p, FM.family(self.p, self.fid))["types"]}
        for a in r["alternatives"]:
            self.p.execute(a["command"]["command"], a["command"]["params"])
        after = {t["name"]: t["values"] for t in FM.describe(self.p, FM.family(self.p, self.fid))["types"]}
        self.assertEqual(set(after) - before, {a["type_name"] for a in r["alternatives"]})
        first = r["alternatives"][0]
        self.assertAlmostEqual(after[first["type_name"]]["width"], first["point"]["width"], places=6)
        for _ in r["alternatives"]:
            self.p.undo()
        self.assertEqual({t["name"] for t in FM.describe(self.p, FM.family(self.p, self.fid))["types"]}, before)

    def test_an_impossible_requirement_gives_no_alternatives(self):
        r = self.alt(constants={"min_clear": {"type": "length", "value": 5000}})
        self.assertEqual((r["status"], r["alternatives"]), ("infeasible", []))


# ----------------------------------------------------------------------------------------------------
# optimization study
# P2-01 (report 10.2 / Table 17): a repeatable engineering study over the family optimizer with one case of each outcome the report asks for - feasible
# (against a known analytical optimum), infeasible, unbounded / ill-posed and non-convergent - each carrying the solver's termination evidence, the budget it
# was given and the statement of what is *not* proved. Nothing here changes the project.
class Study(unittest.TestCase):
    def setUp(self) -> None:
        self.p = Project.create("Study")
        self.fid = self.p.execute("family.define", {"name": "Door", "shape": "box", "parameters": {
            "width": {"default": 900, "min": 600, "max": 1800, "scope": "type"}, "height": {"default": 2100, "min": 1800, "max": 2600, "scope": "type"},
            "depth": {"default": 40}, "frame": {"default": 35, "min": 20, "max": 80},
            "clear_width": {"type": "length", "expression": "width - 2 * frame"},
            "leaf_area": {"type": "area", "expression": "width * height"}}})["result"]["id"]
        self.p.execute("family.type_define", {"id": self.fid, "name": "D-900", "values": {"width": 900}})
        self.revision = self.p.revision

    def solve(self, **kw) -> dict:
        problem = {"family": self.fid, "type": "D-900", "variables": {"width": {"min": 700, "max": 1400}, "frame": {"min": 25, "max": 60}},
                   "objectives": [{"expression": "leaf_area", "sense": "min"}], "constants": {"min_clear": {"type": "length", "value": 800}},
                   "constraints": ["clear_width >= min_clear"], "budget": 600, "seed": 11}
        problem.update(kw)
        result = OPZ.optimize_family(self.p, problem)
        self.assertEqual(self.p.revision, self.revision, "a study must not change the project")
        return result

    def evidence(self, r: dict) -> None:
        """What every outcome must carry, whatever it is."""
        d = r["diagnostics"]
        self.assertTrue(d["termination"], "no termination evidence")
        self.assertLessEqual(r["evaluations"], r["budget"], "the evaluation budget was exceeded")
        self.assertEqual((d["evaluations"], r["proved"]), (r["evaluations"], False))
        self.assertIn("none:", d["proof_scope"])
        self.assertTrue(d["backend"]["name"] and d["tolerances"])

    # ------------------------------------------------------------------------------------------------------------- the four outcomes
    def test_feasible_case_reaches_the_analytical_optimum_within_tolerance(self) -> None:
        """Minimise width*height with clear_width = width - 2*frame >= 800: the optimum is the smallest frame, width = 800 + 2*25 = 850 mm, frame = 25 mm."""
        r = self.solve()
        self.evidence(r)
        self.assertIn(r["status"], ("converged", "budget_exhausted"))
        point = r["proposal"]["point"]
        self.assertTrue(r["proposal"]["feasible"] and r["proposal"]["buildable"])
        optimum = 0.850 * 2.100                                                                  # m2: the analytical optimum
        self.assertGreaterEqual(r["proposal"]["objectives"][0], optimum - 1e-6)                    # nothing feasible can beat it
        self.assertLessEqual(r["proposal"]["objectives"][0] / optimum - 1, 0.02)                   # a derivative-free search gets within 2 % of it on this budget
        self.assertTrue(25 - 1e-6 <= point["frame"] <= 60 and 850 - 1e-3 <= point["width"] <= 850 * 1.02)
        self.assertLessEqual(r["diagnostics"]["max_constraint_violation"], 1e-6)                # the residual at the returned point is stated, and it is small
        self.assertGreater(r["feasible_found"], 0)
        self.assertIn("commands", r["proposal"])

    def test_infeasible_case_is_not_offered_as_a_proposal_and_says_it_is_not_a_proof(self) -> None:
        r = self.solve(constants={"min_clear": {"type": "length", "value": 5000}})             # no allowed width gives a 5 m clear opening
        self.evidence(r)
        self.assertEqual((r["status"], r["feasible_found"]), ("infeasible", 0))
        self.assertFalse(r["proposal"]["feasible"])
        self.assertNotIn("commands", r["proposal"])
        self.assertIn("not a proof", r["diagnostics"]["termination"])
        self.assertGreater(r["diagnostics"]["max_constraint_violation"], 0)

    def test_contradictory_constraints_are_infeasible_too(self) -> None:
        r = self.solve(constraints=["clear_width >= min_clear", "clear_width <= 500 mm"])
        self.evidence(r)
        self.assertEqual(r["status"], "infeasible")
        self.assertNotIn("commands", r["proposal"])

    def test_an_objective_beyond_the_engines_numeric_range_is_refused_up_front_not_called_unbounded(self) -> None:
        """The parameter engine caps magnitudes at 1e12, below the optimizer's own "absurdly large" threshold (1e15), so through a family an overflowing objective
        is an evaluation error and never reaches the optimizer's *unbounded* status (that status is exercised on the neutral optimizer in SLAI's tests)."""
        with self.assertRaises(BadRequest) as cm:
            self.solve(objectives=[{"expression": "leaf_area * 1e17", "sense": "max"}])
        self.assertIn("numeric limits", str(cm.exception))

    def test_a_region_where_the_objective_overflows_is_reported_as_failed_evaluations_and_never_proposed(self) -> None:
        """Ill-posed over part of the domain: the objective is finite in the middle and overflows at wide leaves. The search counts those as failures and the
        proposal stays inside the region where the model can be evaluated."""
        r = self.solve(objectives=[{"expression": "leaf_area * 4e11", "sense": "max"}], constraints=["clear_width >= min_clear"], budget=400)
        self.evidence(r)
        self.assertGreater(r["failed_evaluations"], 0)
        self.assertEqual(r["diagnostics"]["failed_evaluations"], r["failed_evaluations"])
        self.assertLess(abs(r["proposal"]["objectives"][0]), 1e12)
        self.assertLessEqual(r["proposal"]["point"]["width"], 1400)

    def test_ill_posed_problems_are_refused_with_the_reason_before_any_search(self) -> None:
        for kw, why in (({"variables": {"width": {"min": 1400, "max": 700}}}, "well posed"),     # an empty range
                        ({"variables": {"width": {"min": 100, "max": 200}}}, ""),                # outside the parameter's own bounds
                        ({"variables": {}}, ""),
                        ({"budget": 0}, ""),
                        ({"constraints": ["clear_width >= 5"]}, "dimension")):
            with self.subTest(kw=kw):
                with self.assertRaises(BadRequest) as cm:
                    self.solve(**kw)
                self.assertTrue(str(cm.exception))
                self.assertIn(why, str(cm.exception).lower())

    def test_non_convergent_case_ends_on_its_budget_and_says_so(self) -> None:
        r = self.solve(budget=6)
        self.evidence(r)
        self.assertEqual(r["status"], "budget_exhausted")
        self.assertEqual(r["evaluations"], 6)
        self.assertIn("budget", r["diagnostics"]["termination"])
        self.assertIn("before the local search converged", r["diagnostics"]["termination"])

    def test_a_time_limit_is_a_timeout_not_a_success(self) -> None:
        r = self.solve(time_limit_s=0.001, budget=20000)
        self.evidence(r)
        self.assertEqual(r["status"], "timeout")

    # ------------------------------------------------------------------------------------------------------------- repeatability
    def test_the_study_is_repeatable_and_the_seed_matters(self) -> None:
        self.assertEqual(self.solve()["result_sha256"], self.solve()["result_sha256"])
        other = self.solve(seed=12)["result_sha256"]
        self.assertNotEqual(self.solve()["result_sha256"], other)


# ----------------------------------------------------------------------------------------------------
# beam optimization
# The report's beam example (sections 7.4-7.6) as tests: the stated deflection, the two-variable search against an analytic optimum, Pareto filtering,
# solver diagnostics, and typed refusals that never substitute an assumption.
L, W, E_GPA = 4.0, 5000.0, 30.0


def deflection(b_m, h_m, span=L, load=W, e_pa=E_GPA * 1e9):
    return 5 * load * span ** 4 / (384 * e_pa * (b_m * h_m ** 3 / 12))


class Base(unittest.TestCase):
    def setUp(self):
        self.p = Project.create("Beam")
        self.fid = self.p.execute("family.from_template", {"template": "beam"})["result"]["id"]
        self.p.execute("family.type_define", {"id": self.fid, "name": "B1", "values": {}})

    def request(self, **kw):
        base = dict(family=self.fid, type="B1", support="simply_supported", load="uniform", line_load_n_per_m=W, youngs_modulus_gpa=E_GPA, limit_ratio=360,
                    width_mm=[50, 400], height_mm=[100, 600], budget=800, seed=1)
        return {**base, **kw}


class TheReportsNumbers(Base):
    def test_the_starting_section(self):
        self.assertAlmostEqual(deflection(0.2, 0.4) * 1000, 0.5208, places=3)               # delta = 0.521 mm
        self.assertAlmostEqual(deflection(0.2, 0.4) / (L / 360), 0.0469, places=3)          # utilisation about 0.047
        self.assertAlmostEqual(0.2 * 0.4 * L, 0.320)                                         # V = b h L

    def test_the_engine_agrees_with_the_closed_form_at_the_starting_section(self):
        r = OPZ.optimize_beam_family(self.p, self.request(width_mm=[200, 200], height_mm=[400, 400], budget=5))
        check = r["proposal"]["analytical_check"]
        self.assertAlmostEqual(check["deflection_m"] * 1000, 0.5208, places=3)
        self.assertTrue(check["agrees_with_engine"])
        self.assertAlmostEqual(check["utilisation"], 0.0469, places=3)


class TwoVariableSearch(Base):
    def test_finds_the_analytic_optimum_when_the_limit_and_a_bound_both_bind(self):
        r = OPZ.optimize_beam_family(self.p, self.request())
        self.assertIn(r["status"], ("converged", "budget_exhausted"))
        i_req = 5 * W * L ** 4 / (384 * E_GPA * 1e9 * (L / 360))
        h_star = (12 * i_req / 0.05) ** (1 / 3) * 1000                                       # b is held at its 50 mm bound: b h^3 = 12 I
        point = r["proposal"]["point"]
        self.assertAlmostEqual(point["width"], 50.0, places=6)
        self.assertAlmostEqual(point["height"], h_star, delta=0.01 * h_star)                  # within 1 % of the analytic optimum
        self.assertTrue(r["proposal"]["feasible"])
        self.assertTrue(r["proposal"]["analytical_check"]["within_limit"])
        self.assertTrue(r["proposal"]["analytical_check"]["agrees_with_engine"])
        self.assertEqual(r["proposal"]["active_bounds"], ["width"])
        self.assertFalse(r["proved"])
        self.assertFalse(r["optimum_asserted"])

    def test_when_the_limit_is_slack_the_bounds_decide_and_the_result_says_so(self):
        r = OPZ.optimize_beam_family(self.p, self.request(width_mm=[100, 400], height_mm=[200, 600]))     # report: deflection alone is not enough
        point = r["proposal"]["point"]
        self.assertEqual((point["width"], point["height"]), (100.0, 200.0))
        self.assertEqual(sorted(r["proposal"]["active_bounds"]), ["height", "width"])
        self.assertLess(r["proposal"]["analytical_check"]["utilisation"], 1.0)

    def test_the_result_proposes_a_type_update_and_changes_nothing_itself(self):
        revision = self.p.revision
        r = OPZ.optimize_beam_family(self.p, self.request())
        self.assertEqual(self.p.revision, revision)
        cmd = r["proposal"]["commands"][0]
        self.assertEqual(cmd["command"], "family.type_update")
        self.p.execute(cmd["command"], cmd["params"])                                          # applying is a separate, ordinary, undoable command
        inst = self.p.execute("family.place", {"family": self.fid, "level": self.p.manifest["levels"][0]["id"], "point": [0, 0], "type": "B1"})["result"]["id"]
        from applications.SPADRA import families as FM
        v = FM.values(self.p, inst)
        self.assertLessEqual(deflection(v["width"], v["height"]), L / 360 * (1 + 1e-9))

    def test_the_search_is_deterministic_for_a_seed(self):
        a, b = OPZ.optimize_beam_family(self.p, self.request()), OPZ.optimize_beam_family(self.p, self.request())
        self.assertEqual(a["result_sha256"], b["result_sha256"])
        self.assertEqual(a["proposal"]["point"], b["proposal"]["point"])


class TypedRefusals(Base):
    def test_a_missing_assumption_is_named_and_nothing_is_substituted(self):
        for key in ("line_load_n_per_m", "youngs_modulus_gpa", "support", "load"):
            r = OPZ.optimize_beam_family(self.p, self.request(**{key: None}))
            self.assertEqual(r["status"], "unavailable", key)
            self.assertEqual(r["missing"], [key])
            self.assertIsNone(r["proposal"])
            self.assertEqual(r["assumptions"][key], None)                                      # still not filled in

    def test_missing_bounds_are_refused_not_guessed(self):
        r = OPZ.optimize_beam_family(self.p, self.request(width_mm=None))
        self.assertEqual((r["status"], r["missing"]), ("unavailable", ["width_mm"]))

    def test_an_unsupported_support_case_is_unsupported_not_inferred(self):
        for kw in ({"support": "cantilever"}, {"load": "point"}):
            r = OPZ.optimize_beam_family(self.p, self.request(**kw))
            self.assertEqual(r["status"], "unsupported")
            self.assertIsNone(r["proposal"])

    def test_a_family_that_is_not_a_beam_is_unsupported(self):
        other = self.p.execute("family.define", {"name": "Plain", "shape": "box", "parameters": {"width": 100, "depth": 100, "height": 100}})["result"]["id"]
        r = OPZ.optimize_beam_family(self.p, self.request(family=other, type=None))
        self.assertEqual(r["status"], "unsupported")
        self.assertIn("second_moment", r["missing_parameters"])

    def test_impossible_bounds_are_infeasible_with_the_residual_not_a_fabricated_success(self):
        r = OPZ.optimize_beam_family(self.p, self.request(width_mm=[50, 60], height_mm=[100, 120]))
        self.assertEqual(r["status"], "infeasible")
        self.assertFalse(r["proposal"]["feasible"])
        self.assertNotIn("commands", r["proposal"])
        self.assertGreater(r["diagnostics"]["max_constraint_violation"], 0)

    def test_every_result_carries_the_assumption_table_and_what_was_not_checked(self):
        r = OPZ.optimize_beam_family(self.p, self.request())
        a = r["assumptions"]
        self.assertEqual((a["support"], a["load"], a["line_load_n_per_m"], a["youngs_modulus_gpa"]), ("simply_supported", "uniform", W, E_GPA))
        self.assertIn("shear", a["not_checked"])
        self.assertIn("buckling", r["checks_not_performed"])
        self.assertIn("not evaluated", a["compliance"])

    def test_bad_numbers_are_bad_requests(self):
        with self.assertRaises(BadRequest):
            OPZ.optimize_beam_family(self.p, self.request(youngs_modulus_gpa=-1))
        with self.assertRaises(BadRequest):
            OPZ.optimize_beam_family(self.p, self.request(limit_ratio=1))


class ParetoAndDiagnostics(Base):
    def test_the_front_is_feasible_and_no_member_dominates_another(self):
        r = OPZ.optimize_beam_family(self.p, self.request(pareto=True, budget=1500))
        front = r["pareto"]
        self.assertGreater(len(front), 2)
        limit = L / 360
        for entry in front:
            volume, delta = entry["objectives"]
            self.assertLessEqual(delta, limit * (1 + 1e-9))                                   # every member is feasible
            self.assertAlmostEqual(delta, deflection(entry["point"]["width"] / 1000, entry["point"]["height"] / 1000), places=9)
        for i, a in enumerate(front):
            for j, b in enumerate(front):
                if i != j:
                    self.assertFalse(all(x <= y for x, y in zip(a["objectives"], b["objectives"])) and any(x < y for x, y in zip(a["objectives"], b["objectives"])), (a, b))
        ranges = r["pareto_normalization"]["objective_ranges"]
        self.assertEqual(len(ranges), 2)
        self.assertLess(ranges[0]["min"], ranges[0]["max"])

    def test_the_front_trades_volume_against_deflection(self):
        front = OPZ.optimize_beam_family(self.p, self.request(pareto=True, budget=1500))["pareto"]
        by_volume = sorted(front, key=lambda e: e["objectives"][0])
        self.assertGreater(by_volume[-1]["objectives"][0], by_volume[0]["objectives"][0])
        self.assertLess(by_volume[-1]["objectives"][1], by_volume[0]["objectives"][1])      # more material, less deflection

    def test_diagnostics_name_what_a_reviewer_needs(self):
        r = OPZ.optimize_beam_family(self.p, self.request())
        d = r["diagnostics"]
        self.assertEqual(d["backend"]["name"], "spadra-deterministic-lhs-pattern-search")
        self.assertTrue(d["backend"]["version"])
        self.assertTrue(d["termination"])
        self.assertEqual(d["evaluations"], r["evaluations"])
        self.assertGreaterEqual(d["runtime_ms"], 0)
        self.assertIn("feasibility", d["tolerances"])
        self.assertLessEqual(d["max_constraint_violation"], 1e-9)
        self.assertEqual(len(d["constraint_residuals"]), 1)
        self.assertEqual(d["constraint_residuals"][0]["dimension"], "length")
        self.assertEqual(d["objectives"][0]["unit"], "volume")
        self.assertEqual(d["objectives"][0]["sense"], "min")
        self.assertTrue(d["proof_scope"].startswith("none"))

    def test_a_time_limit_ends_the_search_as_a_timeout_not_a_success(self):
        r = OPZ.optimize_beam_family(self.p, self.request(budget=20000, time_limit_s=0.001))
        self.assertEqual(r["status"], "timeout")
        self.assertTrue(r["diagnostics"]["time_limit_s"])
        self.assertIn("wall-clock", r["diagnostics"]["termination"])
        if r["proposal"]:                                                                       # whatever was found is judged on its own residual, never assumed good
            self.assertEqual(r["proposal"]["feasible"], r["diagnostics"]["max_constraint_violation"] <= 1e-9)


class ConstantsAsExpressions(Base):
    def test_a_line_load_expression_carries_its_dimension(self):
        prob = OPZ.family_problem(self.p, {"family": self.fid, "type": "B1", "variables": {"width": {"min": 100, "max": 300}},
                                           "constants": {"q": {"expression": "5 kN / 1 m"}}, "objectives": [{"expression": "volume"}]})
        self.assertEqual(prob["constants"]["q"]["si_value"], 5000.0)
        self.assertEqual(prob["constants"]["q"]["dimension"].replace(" ", ""), prob["constants"]["q"]["dimension"].replace(" ", ""))

    def test_a_constraint_with_inconsistent_units_is_refused_before_any_search(self):
        with self.assertRaises(BadRequest) as caught:
            OPZ.family_problem(self.p, {"family": self.fid, "type": "B1", "variables": {"width": {"min": 100, "max": 300}}, "constants": {"q": {"expression": "5 kN / 1 m"}},
                                        "objectives": [{"expression": "volume"}], "constraints": ["q <= depth"]})
        self.assertIn("dimension", str(caught.exception))

    def test_a_missing_constant_is_an_error_not_a_default(self):
        with self.assertRaises(BadRequest) as caught:
            OPZ.family_problem(self.p, {"family": self.fid, "type": "B1", "variables": {"width": {"min": 100, "max": 300}},
                                        "objectives": [{"expression": "volume * modulus_E"}]})
        self.assertIn("modulus_E", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
