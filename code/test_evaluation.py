import unittest

import output_schema as out
from evaluation import custom_cases, metrics, report


def step(i, op, rid, ev="", system="account_service"):
    return out.make_step(i, system, rid, op, ev)


EXPECTED = [step(1, "REPORT_REMAINING_RECORD", "account_1", "evidence_1"), step(2, "DELETE_RECORD", "account_1"),
            step(3, "VERIFY_RECORD_ABSENT", "account_1")]


class MetricsTest(unittest.TestCase):
    def test_perfect_prediction(self):
        s = metrics.score_case("c", "INCOMPLETE", EXPECTED, "INCOMPLETE", list(EXPECTED))
        self.assertTrue(s.exact and s.status_ok)
        self.assertEqual((s.tp, s.fp, s.fn, s.similarity), (3, 0, 0, 1.0))
        self.assertEqual(s.field_hits, {f: 3 for f in metrics.FIELDS})

    def test_wrong_evidence_is_a_strict_miss_but_an_identity_hit(self):
        pred = [step(1, "REPORT_REMAINING_RECORD", "account_1", "evidence_2")] + EXPECTED[1:]
        s = metrics.score_case("c", "INCOMPLETE", EXPECTED, "INCOMPLETE", pred)
        self.assertEqual((s.tp, s.fp, s.fn, s.id_tp, s.id_fp, s.id_fn), (2, 1, 1, 3, 0, 0))
        self.assertEqual(s.field_hits["evidence_id"], 2)
        self.assertFalse(s.exact)

    def test_a_missing_step_shifts_the_field_comparison_but_not_the_order_score(self):
        pred = [EXPECTED[0], {**EXPECTED[2], "step_no": 2}]
        s = metrics.score_case("c", "INCOMPLETE", EXPECTED, "INCOMPLETE", pred)
        self.assertEqual((s.tp, s.fp, s.fn), (2, 0, 1))
        self.assertEqual(s.field_hits["operation"], 1)            # position 2 now holds VERIFY, expected DELETE
        self.assertAlmostEqual(s.similarity, 2 * 2 / 5)
        self.assertEqual((s.order_agree, s.order_pairs), (1, 1))

    def test_swapped_order_is_detected(self):
        pred = [EXPECTED[2], EXPECTED[1], EXPECTED[0]]
        s = metrics.score_case("c", "INCOMPLETE", EXPECTED, "INCOMPLETE", pred)
        self.assertEqual((s.order_agree, s.order_pairs), (0, 3))
        self.assertEqual(s.tp, 3)

    def test_empty_rows(self):
        s = metrics.score_case("c", "NOT_APPLICABLE", [], "NOT_APPLICABLE", [])
        self.assertTrue(s.exact)
        self.assertEqual(s.similarity, 1.0)
        miss = metrics.score_case("c", "COMPLETE", EXPECTED, "COMPLETE", [])
        self.assertEqual((miss.tp, miss.fn, miss.similarity), (0, 3, 0.0))

    def test_aggregate(self):
        a = metrics.score_case("a", "INCOMPLETE", EXPECTED, "INCOMPLETE", list(EXPECTED))
        b = metrics.score_case("b", "COMPLETE", EXPECTED, "INCOMPLETE", EXPECTED[:1])
        agg = metrics.aggregate([a, b])
        self.assertEqual((agg["cases"], agg["status_correct"], agg["exact_rows"]), (2, 1, 1))
        self.assertEqual(agg["strict"][3:], (4, 0, 2))
        self.assertAlmostEqual(agg["strict"][1], 4 / 6)
        self.assertEqual(agg["confusion"], {("INCOMPLETE", "INCOMPLETE"): 1, ("COMPLETE", "INCOMPLETE"): 1})
        self.assertEqual(agg["per_status"]["COMPLETE"], (0, 1))
        self.assertAlmostEqual(agg["field_accuracy"]["resource_id"], 4 / 6)

    def test_lcs(self):
        self.assertEqual(metrics.lcs_length("abcde", "ace"), 3)
        self.assertEqual(metrics.lcs_length("", "abc"), 0)


class CustomCasesTest(unittest.TestCase):
    def test_expected_rows_are_valid_outputs_and_the_agent_matches_them(self):
        for case, state in custom_cases.run():
            with self.subTest(case=case.case_id):
                steps = custom_cases.steps(case.expected)
                out.validate_steps(case.expected_status, steps)         # the hand-written answers obey the contract
                self.assertEqual(state.status, case.expected_status)
                self.assertEqual([(s["operation"], s["resource_id"], s["evidence_id"]) for s in state.steps],
                                 [(s["operation"], s["resource_id"], s["evidence_id"]) for s in steps])
                for name, check in case.checks:
                    self.assertTrue(check(state), name)

    def test_at_least_three_custom_cases(self):
        _, cases = custom_cases.build()
        self.assertGreaterEqual(len(cases), 3)


class ReportTest(unittest.TestCase):
    def test_render_contains_every_required_section(self):
        s = metrics.score_case("c", "INCOMPLETE", EXPECTED, "INCOMPLETE", list(EXPECTED))
        data = {"aggregate": metrics.aggregate([s]), "scores": [s], "custom": [{
            "case_id": "x", "title": "t", "expected_status": "COMPLETE", "predicted_status": "COMPLETE", "steps_ok": True,
            "checks": [], "passed": True, "expected": [], "got": []}], "failures": [], "extra_steps": [], "placeholders": [],
            "models": "rules only", "tests": "n tests.", "full_run": {"rows": 1, "statuses": {}, "fallbacks": [], "loop_limit": [],
                                                                      "flagged": [], "account_ties": 0}}
        text = report.render(data)
        for needle in ("Case-level accuracy", "Step-level accuracy", "Field-level accuracy", "Sequence accuracy",
                       "Custom evaluation cases", "Failures found and improvements made"):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
