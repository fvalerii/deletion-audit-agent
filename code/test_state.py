import os
import tempfile
import unittest

import output_schema as out
import state as S
from input_schema import Dataset, DeletionRequest, EvidenceFile, parse_timestamp as ts


def make_dataset(root):
    files = {
        "evidence/databases/db.sql": "CREATE TABLE t(id TEXT, email TEXT); INSERT INTO t VALUES('r1','a@x.com');",
        "evidence/logs/app.log": "line one\n",
        "evidence/records/rec.json": '{"user": "user_1"}',
        "evidence/documents/doc.pdf": "%PDF-fake",
        "evidence/logs/late.log": "later\n",
    }
    for rel, text in files.items():
        full = os.path.join(root, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)
    manifest = [
        EvidenceFile("evidence_01", "evidence/databases/db.sql", "o", ts("2026-01-01T00:00:00Z")),
        EvidenceFile("evidence_02", "evidence/logs/app.log", "o", ts("2026-01-02T00:00:00Z")),
        EvidenceFile("evidence_03", "evidence/records/rec.json", "o", ts("2026-01-03T00:00:00Z")),
        EvidenceFile("evidence_04", "evidence/documents/doc.pdf", "o", ts("2026-01-04T00:00:00Z")),
        EvidenceFile("evidence_05", "evidence/logs/late.log", "o", ts("2026-03-01T00:00:00Z")),
        EvidenceFile("evidence_06", "evidence/records/../../../outside.txt", "o", ts("2026-01-05T00:00:00Z")),
    ]
    return Dataset(root, (), (), (), (), (), tuple(manifest))


def make_request():
    return DeletionRequest("case_1", "a@x.com", ts("2026-01-01T00:00:00Z"), "COMPLETE",
                           ts("2026-01-05T00:00:00Z"), ts("2026-02-01T00:00:00Z"), "delete my account")


class StateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ds = make_dataset(tmp.name)
        self.state, self.ctx = S.new_case(self.ds, make_request())

    def test_stage_only_moves_forward(self):
        self.state.advance(S.Stage.IDENTITY_RESOLUTION)
        with self.assertRaises(S.StateError):
            self.state.advance(S.Stage.AUTHORIZATION)

    def test_new_identifier_after_gathering_reopens_and_converges(self):
        st = self.state
        st.learn_identity(S.IdentityProfile(emails=frozenset({"a@x.com"})), "audit_1")
        st.advance(S.Stage.EVIDENCE_GATHERING)
        st.mark_scanned(st.pending_identifiers())
        self.assertEqual(st.pending_identifiers(), frozenset())
        st.advance(S.Stage.PLANNING)
        st.status, st.steps = "INCOMPLETE", [{}]
        # an old phone shows up in a record: already-known values do not loop, new ones do
        self.assertEqual(st.learn_identity(S.IdentityProfile(emails=frozenset({"a@x.com"})), "r").identifiers(), frozenset())
        self.assertEqual(st.stage, S.Stage.PLANNING)
        st.learn_identity(S.IdentityProfile(phones=frozenset({"+1 555"})), "evidence_03")
        self.assertEqual(st.stage, S.Stage.EVIDENCE_GATHERING)
        self.assertEqual((st.loops, st.status, st.steps), (1, None, None))
        self.assertEqual(st.pending_identifiers(), frozenset({"+1 555"}))
        self.assertEqual(st.trace()["loops"][0]["reason"], "new identifiers from evidence_03")

    def test_loop_budget_is_enforced(self):
        st = self.state
        st.max_loops = 1
        st.advance(S.Stage.PLANNING)
        st.reopen(S.Stage.EVIDENCE_GATHERING, "first")
        st.advance(S.Stage.PLANNING)
        with self.assertRaisesRegex(S.StateError, "budget"):
            st.reopen(S.Stage.EVIDENCE_GATHERING, "second")
        with self.assertRaises(S.StateError):
            st.reopen(S.Stage.DONE, "not backwards")

    def test_evidence_access_by_kind_and_cutoff(self):
        ev = self.ctx.evidence
        self.assertEqual([e.file_id for e in ev.available(S.EvidenceKind.LOG)], ["evidence_02"])
        self.assertEqual(ev.read_json("evidence_03"), {"user": "user_1"})
        self.assertEqual(ev.read_text("evidence_02"), "line one\n")
        with self.assertRaisesRegex(S.EvidenceError, "after audit_at"):
            ev.read_text("evidence_05")
        with self.assertRaises(S.EvidenceError):
            ev.read_text("evidence_99")
        with self.assertRaisesRegex(S.EvidenceError, "escapes"):
            ev.read_bytes("evidence_06")

    def test_content_clock_reads_late_files_but_never_makes_them_citable(self):
        ev = S.EvidenceAccess(self.ds, make_request().audit_at, content_clock=True)
        self.assertIn("evidence_05", [e.file_id for e in ev.readable(S.EvidenceKind.LOG)])
        self.assertNotIn("evidence_05", [e.file_id for e in ev.available(S.EvidenceKind.LOG)])
        self.assertEqual(ev.read_text("evidence_05"), "later\n")
        self.assertFalse(ev.citable("evidence_05"))
        self.assertTrue(ev.citable("evidence_02"))
        strict = self.ctx.evidence
        self.assertEqual([e.file_id for e in strict.readable(S.EvidenceKind.LOG)], ["evidence_02"])

    def test_database_query_and_extractor(self):
        ev = self.ctx.evidence
        self.assertEqual(ev.query_database("evidence_01", "SELECT * FROM t"), [{"id": "r1", "email": "a@x.com"}])
        with self.assertRaises(S.EvidenceError):
            ev.query_database("evidence_01", "SELECT * FROM missing")
        with self.assertRaisesRegex(S.EvidenceError, "no extractor"):
            ev.extract_text("evidence_04")
        ev.register_extractor(S.EvidenceKind.DOCUMENT, lambda raw, path: "extracted")
        self.assertEqual(ev.extract_text("evidence_04"), "extracted")

    def test_tool_run_logs_calls_and_observations(self):
        def tool(state, ctx, file_id):
            text = ctx.evidence.read_text(file_id)
            state.add_observation(S.Observation(file_id, S.EvidenceKind.LOG, "read_log", text.strip()))

        self.ctx.run(self.state, "read_log", tool, file_id="evidence_02")
        self.assertEqual(self.state.tool_calls[0].new_observations, 1)
        with self.assertRaises(S.EvidenceError):
            self.ctx.run(self.state, "read_log", tool, file_id="evidence_05")
        self.assertFalse(self.state.tool_calls[1].ok)
        self.assertEqual(self.state.trace()["tool_calls"][1]["seq"], 2)

    def test_findings_need_finding_operation_and_usable_evidence(self):
        ok = self.ctx.evidence_ok
        f = S.Finding("REPORT_REMAINING_RECORD", "db", "r1", "evidence_01")
        self.assertTrue(self.state.add_finding(f, ok))
        self.assertFalse(self.state.add_finding(f, ok))
        with self.assertRaises(S.StateError):
            self.state.add_finding(S.Finding("DELETE_RECORD", "db", "r1", "evidence_01"), ok)
        with self.assertRaises(S.StateError):
            self.state.add_finding(S.Finding("REPORT_REMAINING_RECORD", "db", "r1", "evidence_05"), ok)

    def test_set_result_validates_through_output_schema(self):
        with self.assertRaises(out.SchemaError):
            self.state.set_result("COMPLETE", [])
        row = self.state.set_result("NOT_APPLICABLE", [])
        self.assertEqual(row, ("case_1", "NOT_APPLICABLE", "[]"))
        self.assertEqual(self.state.stage, S.Stage.DONE)

    def test_identity_profile_matches_normalized_email(self):
        p = S.IdentityProfile(user_ids=frozenset({"user_1"}), emails=frozenset({"a@x.com"}))
        self.assertTrue(p.matches("A@X.com "))
        self.assertTrue(p.matches("user_1"))
        self.assertFalse(p.matches("other"))


if __name__ == "__main__":
    unittest.main()
