import os
import tempfile
import unittest

import output_schema as S


def incomplete_steps():
    return [
        S.make_step(1, "account_service", "account_005", "REPORT_REMAINING_RECORD", "evidence_01"),
        S.make_step(2, "account_service", "account_005", "DELETE_RECORD"),
        S.make_step(3, "account_service", "account_005", "VERIFY_RECORD_ABSENT"),
    ]


class OutputSchemaTest(unittest.TestCase):
    def test_not_applicable_requires_empty(self):
        S.validate_row("case_000", S.NOT_APPLICABLE, [])
        with self.assertRaises(S.SchemaError):
            S.validate_row("case_000", S.NOT_APPLICABLE, incomplete_steps())

    def test_incomplete_ok(self):
        row = S.validate_row("case_001", S.INCOMPLETE, incomplete_steps())
        self.assertEqual(row[0], "case_001")

    def test_complete_needs_evidence_and_verification_only(self):
        ok = [S.make_step(1, "a", "r", "VERIFY_RECORD_ABSENT", "file_01")]
        S.validate_row("c", S.COMPLETE, ok)
        with self.assertRaises(S.SchemaError):
            S.validate_row("c", S.COMPLETE, [S.make_step(1, "a", "r", "VERIFY_RECORD_ABSENT")])
        with self.assertRaises(S.SchemaError):
            S.validate_row("c", S.COMPLETE, incomplete_steps())

    def test_rejects_invented_operation_and_wrong_state(self):
        with self.assertRaises(S.SchemaError):
            S.make_step(1, "a", "r", "WIPE_RECORD")
        step = incomplete_steps()[1]
        step["state"] = "DELETED"
        with self.assertRaises(S.SchemaError):
            S.validate_step(step)

    def test_rejects_bad_numbering_order_and_evidence_rules(self):
        steps = incomplete_steps()
        steps[1]["step_no"] = 5
        with self.assertRaises(S.SchemaError):
            S.validate_row("c", S.INCOMPLETE, steps)
        steps = list(reversed(incomplete_steps()))
        for i, s in enumerate(steps, 1):
            s["step_no"] = i
        with self.assertRaises(S.SchemaError):
            S.validate_row("c", S.INCOMPLETE, steps)
        steps = incomplete_steps()
        steps[1]["evidence_id"] = "evidence_02"
        with self.assertRaises(S.SchemaError):
            S.validate_row("c", S.INCOMPLETE, steps)

    def test_evidence_checker(self):
        with self.assertRaises(S.SchemaError):
            S.validate_row("c", S.INCOMPLETE, incomplete_steps(), evidence_ok=lambda e: False)

    def test_write_output(self):
        rows = [
            S.validate_row("case_002", S.NOT_APPLICABLE, []),
            S.validate_row("case_001", S.INCOMPLETE, incomplete_steps()),
        ]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "output.csv")
            self.assertEqual(S.write_output(path, rows, ["case_001", "case_002"]), 2)
            with open(path, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
            self.assertEqual(lines[0], "case_id,deletion_status,steps_json")
            self.assertTrue(lines[1].startswith("case_001,"))
            self.assertEqual(lines[2], "case_002,NOT_APPLICABLE,[]")
            with self.assertRaises(S.SchemaError):
                S.write_output(path, rows[:1], ["case_001", "case_002"])
            self.assertEqual(len(os.listdir(d)), 1)  # no temp file left behind


class RowOrderTest(unittest.TestCase):
    def test_case_ids_are_written_in_numeric_order(self):
        ids = ["case_100", "case_5", "case_33", "case_01", "case_1000"]
        rows = [S.validate_row(c, S.NOT_APPLICABLE, []) for c in ids]
        path = os.path.join(tempfile.mkdtemp(), "o.csv")
        S.write_output(path, rows, ids)
        with open(path, encoding="utf-8") as fh:
            written = [line.split(",")[0] for line in fh.read().splitlines()[1:]]
        self.assertEqual(written, ["case_01", "case_5", "case_33", "case_100", "case_1000"])
        self.assertEqual(sorted(ids, key=S.case_sort_key), written)


class NoExemptionTest(unittest.TestCase):
    def test_a_completed_claim_without_evidence_cannot_be_written(self):
        path = os.path.join(tempfile.mkdtemp(), "o.csv")
        with self.assertRaises(S.SchemaError):          # COMPLETE with no steps: the old placeholder shape
            S.write_output(path, [("case_1", S.COMPLETE, "[]")], ["case_1"])
        with self.assertRaises(S.SchemaError):          # INCOMPLETE without findings fails the same validation
            S.write_output(path, [("case_1", S.INCOMPLETE, "[]")], ["case_1"])
        self.assertFalse(os.path.exists(path))
        self.assertFalse(hasattr(S, "fallback_row"))
        with self.assertRaises(TypeError):
            S.write_output(path, [], [], fallback_ids=["case_1"])


if __name__ == "__main__":
    unittest.main()
