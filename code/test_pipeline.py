import json
import unittest

import output_schema as out
import pipeline
from input_schema import Activity, DeletionRequest, EvidenceFile, UserIdentity, parse_timestamp as ts
from orchestrator import Orchestrator
from test_policy_flow import RULES
from test_sources import build
from tools.identity import email_hash

EMAIL = "ana@example.com"


def make(snapshot_records, activity=()):
    bundle = {"snapshots": [
        {"captured_at": "2026-09-10T00:00:00Z", "data_store": "account_service", "collection": "customer_profiles", "records": []},
        {"captured_at": "2026-09-10T00:00:00Z", "data_store": "search_service", "collection": "customer_search_documents",
         "records": snapshot_records},
        {"captured_at": "2026-09-10T00:00:00Z", "data_store": "backup_service", "collection": "backup_catalog",
         "records": [{"resource_id": "backup_1", "subject_reference": "user_1", "archive_path": "s3://x", "restore_allowed": False}]},
        {"captured_at": "2026-09-10T00:00:00Z", "data_store": "security_service", "collection": "security_audit_events",
         "records": [{"resource_id": "audit_record_1", "subject_reference": "user_1", "event_name": "x"}]},
    ]}
    ds = build({"evidence/records/bundle.json": json.dumps(bundle)}, activity=activity)
    request = DeletionRequest("case_1", EMAIL, ts("2026-09-01T00:00:00Z"), "COMPLETE", ts("2026-09-05T12:00:00Z"),
                              ts("2026-09-15T12:00:00Z"), "Please delete my account")
    user = UserIdentity("user_1", "Ana Cruz", EMAIL, "+34 600 000 001", email_hash(EMAIL), ts("2026-01-01T00:00:00Z"))
    from dataclasses import replace
    return replace(ds, requests=(request,), identities=(user,), rules=tuple(RULES)), request


ACCOUNT_DELETE = Activity("activity_1", ts("2026-09-05T11:00:00Z"), "DELETE_RECORD", "deletion_worker", "account_service",
                          "account_77", "SUCCESS", "Deletion worker submitted primary profile account_77")


class PipelineTest(unittest.TestCase):
    def run_case(self, records, activity=(ACCOUNT_DELETE,)):
        ds, request = make(records, activity)
        orch = pipeline.build_orchestrator(ds, [request], max_loops=5)
        return orch.run_case(ds, request)

    def test_clean_account_is_attributed_and_verified_absent(self):
        st = self.run_case([])
        self.assertEqual(st.status, out.COMPLETE)
        ops = [(s["operation"], s["resource_id"], s["evidence_id"]) for s in st.steps]
        self.assertIn(("VERIFY_RECORD_ABSENT", "account_77", "evidence_01"), ops)   # absent from the account listing
        self.assertIn(("VERIFY_RESTORE_BLOCKED", "backup_1", "evidence_01"), ops)
        self.assertIn(("VERIFY_RECORD_PRESENT", "audit_record_1", "evidence_01"), ops)
        self.assertEqual(st.loops, 1)   # attribution taught a new resource: one loop back to gathering

    def test_remaining_search_entry_makes_the_case_incomplete(self):
        st = self.run_case([{"resource_id": "search_9", "document": {"email": EMAIL, "display_name": "Ana"}, "index_name": "d"}])
        self.assertEqual(st.status, out.INCOMPLETE)
        self.assertEqual([(s["operation"], s["resource_id"], s["evidence_id"]) for s in st.steps if s["phase"] != "VERIFICATION"],
                         [("REPORT_REMAINING_RECORD", "search_9", "evidence_01"), ("DELETE_RECORD", "search_9", "")])
        self.assertEqual([s["step_no"] for s in st.steps], list(range(1, len(st.steps) + 1)))

    def test_content_clock_is_the_default_and_uses_records_dated_by_audit_at_from_a_later_file(self):
        import json as _j
        from dataclasses import replace
        records = [{"resource_id": "search_9", "document": {"email": EMAIL, "display_name": "Ana"}, "index_name": "d"}]
        ds, request = make(records, (ACCOUNT_DELETE,))
        late = tuple(replace(e, captured_at=ts("2026-09-17T12:00:00Z")) for e in ds.evidence)   # file exported after audit_at
        ds = replace(ds, evidence=late)
        strict = pipeline.build_orchestrator(ds, [request], content_clock=False).run_case(ds, request)
        self.assertEqual([r.resource_id for r in strict.resources if r.presence != "UNKNOWN"], [])   # file never opened
        clock = pipeline.build_orchestrator(ds, [request]).run_case(ds, request)   # default: content clock
        found = {r.resource_id: r for r in clock.resources}
        self.assertEqual(found["search_9"].presence, "PRESENT")      # record dated 2026-09-10 <= audit_at is read
        self.assertEqual(found["search_9"].ref, "")                  # ...but the file was captured later: not citable
        self.assertIsNone(clock.status)                              # nothing citable, so no invented steps
        self.assertTrue(any("nothing citable" in n for n in clock.notes))

    def test_without_the_activity_row_the_account_is_unknown_and_left_out(self):
        st = self.run_case([], activity=())
        self.assertEqual(st.status, out.COMPLETE)
        self.assertNotIn("account_service", {s["system_id"] for s in st.steps})


if __name__ == "__main__":
    unittest.main()
