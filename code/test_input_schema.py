import os
import tempfile
import unittest
from datetime import datetime, timezone

import input_schema as I

REQ_HEADER = "case_id,email,requested_at,reported_status,reported_at,audit_at,request_text\n"
REQ_ROW = "case_1,A.B@Example.com,2026-07-16T08:00:00Z,COMPLETE,2026-07-18T02:00:00Z,2026-07-19T13:00:00Z,\"Delete me, please\"\n"


def write(directory, name, text):
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    return path


class InputSchemaTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def test_parse_timestamp(self):
        self.assertEqual(I.parse_timestamp("2026-07-16T08:00:00Z"),
                         datetime(2026, 7, 16, 8, 0, tzinfo=timezone.utc))
        with self.assertRaises(ValueError):
            I.parse_timestamp("2026-07-16T08:00:00")
        with self.assertRaises(ValueError):
            I.parse_timestamp("yesterday")

    def test_loads_request_with_quoted_comma(self):
        path = write(self.dir, "r.csv", REQ_HEADER + REQ_ROW)
        (req,) = I.load_requests(path)
        self.assertEqual(req.request_text, "Delete me, please")
        self.assertEqual(I.normalize_email(req.email), "a.b@example.com")
        self.assertTrue(I.available_at(req.requested_at, req.audit_at))

    def test_rejects_bad_header_status_duplicates_and_empty(self):
        with self.assertRaises(I.InputError):
            I.load_requests(write(self.dir, "a.csv", "case_id,email\nx,y\n"))
        bad_status = REQ_ROW.replace("COMPLETE", "DONE")
        with self.assertRaisesRegex(I.InputError, "line 2"):
            I.load_requests(write(self.dir, "b.csv", REQ_HEADER + bad_status))
        with self.assertRaisesRegex(I.InputError, "duplicate"):
            I.load_requests(write(self.dir, "c.csv", REQ_HEADER + REQ_ROW + REQ_ROW))
        empty_email = REQ_ROW.replace("A.B@Example.com", "")
        with self.assertRaisesRegex(I.InputError, "email is empty"):
            I.load_requests(write(self.dir, "d.csv", REQ_HEADER + empty_email))
        with self.assertRaises(I.InputError):
            I.load_requests(os.path.join(self.dir, "missing.csv"))

    def test_optional_blank_audit_value_allowed(self):
        text = "audit_id,user_id,event_time,field_name,old_value,new_value\n" \
               "audit_1,user_1,2025-01-01T00:00:00Z,phone,,+1 555 0100\n"
        (ev,) = I.load_audit_log(write(self.dir, "l.csv", text))
        self.assertEqual(ev.old_value, "")

    def test_evidence_checker_respects_audit_at(self):
        ds = I.Dataset(
            root=self.dir, requests=(), identities=(), rules=(),
            audit_log=(I.AuditEvent("audit_1", "u", I.parse_timestamp("2026-01-01T00:00:00Z"), "email", "a", "b"),),
            activity=(),
            evidence=(I.EvidenceFile("evidence_1", "evidence/x.log", "o", I.parse_timestamp("2026-02-01T00:00:00Z")),),
        )
        ok = ds.evidence_checker(I.parse_timestamp("2026-01-15T00:00:00Z"))
        self.assertTrue(ok("audit_1"))
        self.assertFalse(ok("evidence_1"))  # captured after audit_at
        self.assertFalse(ok("evidence_99"))  # unknown


if __name__ == "__main__":
    unittest.main()
