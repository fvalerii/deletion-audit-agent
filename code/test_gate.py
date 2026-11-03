"""Tests for the completion gate, the planner's blocked-case plans and conflict detection (synthetic data only)."""
import unittest

import output_schema as out
import state as S
from input_schema import DeletionRequest, parse_timestamp as ts
from state import Requirement
from tools import gate, planner as PL, reconstruction as RC
from tools.sources import base as B


def req(rid, action="DELETE", presence="ABSENT", ref="e1", violation="", system="account_service", category="USER_PROFILE"):
    verify = {"DELETE": "VERIFY_RECORD_ABSENT", "RETAIN": "VERIFY_RECORD_PRESENT", "REDACT": "VERIFY_RECORD_REDACTED"}[action]
    remediate = {"DELETE": "DELETE_RECORD", "RETAIN": "", "REDACT": "REDACT_RECORD"}[action]
    return Requirement(system, rid, category, "rule_1", action, verify, remediate if violation else "", violation, ref, "", presence)


def new_state(**kw):
    request = DeletionRequest("case_1", "a@x.com", ts("2026-09-01T00:00:00Z"), "COMPLETE", ts("2026-09-05T00:00:00Z"),
                              ts("2026-09-15T00:00:00Z"), "delete")
    state, _ = S.new_case(None, request) if False else (S.CaseState(request=request), None)
    for k, v in kw.items():
        setattr(state, k, v)
    return state


class GateTest(unittest.TestCase):
    def kinds(self, state):
        return sorted(b.kind for b in gate.blockers(state))

    def test_settled_case_has_no_blocker(self):
        state = new_state(requirements=[req("account_1"), req("audit_record_1", "RETAIN", "PRESENT", category="SECURITY_AUDIT_LOG")])
        self.assertEqual(gate.blockers(state), [])

    def test_unknown_state_blocks(self):
        self.assertEqual(self.kinds(new_state(requirements=[req("export_1", presence="UNKNOWN", ref="")])), [gate.UNRESOLVED_STATE])

    def test_retained_record_must_be_present(self):
        for presence, ref in (("ABSENT", "e1"), ("UNKNOWN", ""), ("", "")):
            with self.subTest(presence=presence):
                state = new_state(requirements=[req("audit_record_1", "RETAIN", presence, ref, category="SECURITY_AUDIT_LOG")])
                self.assertEqual(self.kinds(state), [gate.MISSING_RETAINED])

    def test_uncited_state_blocks_only_when_it_is_a_violation(self):
        compliant = new_state(requirements=[req("account_1", presence="ABSENT", ref="")])
        self.assertEqual(gate.blockers(compliant), [])
        violated = new_state(requirements=[req("account_1", presence="PRESENT", ref="", violation="REPORT_REMAINING_RECORD")])
        self.assertEqual(self.kinds(violated), [gate.UNCITED_STATE])

    def test_tool_failures_and_exhausted_loops_block_but_planner_consequences_do_not(self):
        state = new_state(errors=["records/evidence_3: bad json", "PLANNING: nothing", "VALIDATION: no proposal"], loop_limit_hit=True)
        self.assertEqual(self.kinds(state), [gate.EXHAUSTED_INVESTIGATION, gate.GATHERING_FAILURE])

    def test_conflicting_observations_block(self):
        res = S.ResourceState("account_service", "account_1", "USER_PROFILE", "PRESENT", "e1", conflict=("e1", "e2"))
        self.assertEqual(self.kinds(new_state(resources=[res])), [gate.CONFLICT])

    def test_unassigned_slots_are_reported_not_blocking(self):
        state = new_state(notes=["ATTRIBUTION account: 2 candidate(s) left"])
        self.assertEqual(gate.blockers(state), [])
        self.assertEqual(gate.open_slots(state), state.notes)


class PlannerGateTest(unittest.TestCase):
    def blocked(self, *reqs, claims=None):
        state = new_state(requirements=list(reqs))
        return PL.build_steps(state.requirements, gate.blockers(state) or [gate.Blocker(gate.UNRESOLVED_STATE)], claims)

    def test_unknown_resource_gives_a_valid_incomplete_row_that_cites_the_claim(self):
        status, steps = self.blocked(req("account_1"), req("export_1", presence="UNKNOWN", ref=""), claims={"export_1": "activity_9"})
        self.assertEqual(status, out.INCOMPLETE)
        out.validate_steps(status, steps)
        finding = [s for s in steps if s["phase"] == "FINDING"]
        self.assertEqual([(s["operation"], s["resource_id"], s["evidence_id"]) for s in finding],
                         [("REPORT_REMAINING_RECORD", "export_1", "activity_9")])
        self.assertIn("DELETE_RECORD", [s["operation"] for s in steps])

    def test_no_claim_means_no_row(self):
        self.assertIsNone(self.blocked(req("export_1", presence="UNKNOWN", ref="")))

    def test_only_a_retained_record_blocked_means_no_row(self):
        retained = req("audit_record_1", "RETAIN", "ABSENT", "e1", category="SECURITY_AUDIT_LOG")
        self.assertIsNone(self.blocked(retained, claims={"audit_record_1": "activity_2"}))

    def test_unblocked_planning_is_unchanged(self):
        status, steps = PL.build_steps([req("account_1")], [], {})
        self.assertEqual((status, [s["evidence_id"] for s in steps]), (out.COMPLETE, ["e1"]))
        self.assertIsNone(PL.build_steps([], [], {}))       # nothing to say: never an empty COMPLETE

    def test_activity_claims_pick_the_newest_event_per_resource(self):
        def obs(ref, when):
            return B.Sighting(ref, S.EvidenceKind.ACTIVITY, "activity", "export_service", "export_1", "", B.UNKNOWN,
                              observed_at=ts(when)).to_observation()
        state = new_state(observations=[obs("activity_1", "2026-09-02T00:00:00Z"), obs("activity_2", "2026-09-03T00:00:00Z")])
        self.assertEqual(PL.activity_claims(state), {"export_1": "activity_2"})


class ConflictDetectionTest(unittest.TestCase):
    def sight(self, ref, presence, when="2026-09-05T00:00:00Z"):
        return B.Sighting(ref, S.EvidenceKind.RECORD, "records", "account_service", "account_1", "USER_PROFILE", presence,
                          observed_at=ts(when))

    def test_same_instant_opposite_presence_is_a_conflict(self):
        (res,) = RC.reconstruct([self.sight("e1", B.PRESENT), self.sight("e2", B.ABSENT)])
        self.assertEqual(res.conflict, ("e1", "e2"))

    def test_a_later_sighting_orders_them(self):
        (res,) = RC.reconstruct([self.sight("e1", B.PRESENT), self.sight("e2", B.ABSENT, "2026-09-06T00:00:00Z")])
        self.assertEqual((res.conflict, res.presence), ((), B.ABSENT))

    def test_different_copies_are_replica_drift_not_conflict(self):
        replica = B.Sighting("e2", S.EvidenceKind.DATABASE, "databases", "account_service", "account_1", "USER_PROFILE", B.ABSENT,
                             role="read_replica", observed_at=ts("2026-09-05T00:00:00Z"))
        (res,) = RC.reconstruct([self.sight("e1", B.PRESENT), replica])
        self.assertEqual((res.conflict, res.presence), ((), B.PRESENT))


if __name__ == "__main__":
    unittest.main()
