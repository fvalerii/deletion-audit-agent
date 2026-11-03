"""Tests for attribution, reconstruction, policy and planning (synthetic data only)."""

import unittest
from datetime import timedelta

import output_schema as out
import state as S
from input_schema import Activity, Dataset, DeletionRequest, DeletionRule, parse_timestamp as ts
from state import EvidenceKind as K
from tools import attribution as AT, planner as PL, policy as PO, reconstruction as RC
from tools.sources import base as B

AUDIT = ts("2026-09-15T12:00:00Z")


def sighting(ref, rid, at, *, presence=B.PRESENT, role="log", kind=K.LOG, category="", identifiers=(), flags=(), store="s",
             inferred=False):
    flags = list(flags) + ([("inferred", "listing")] if inferred else [])
    item = type("I", (), {"file_id": ref, "captured_at": ts(at)})()
    return B.make_sighting(item, kind, "test", rid, category=category, presence=presence, role=role, store=store,
                           observed_at=ts(at), identifiers=identifiers, flags=flags)


RULES = [
    DeletionRule("rule_01", "USER_PROFILE", "Always", "DELETE"),
    DeletionRule("rule_03", "SEARCH_INDEX_ENTRY", "Always", "DELETE"),
    DeletionRule("rule_05", "SUPPORT_MESSAGE", "shared", "REDACT"),
    DeletionRule("rule_06", "SUPPORT_ATTACHMENT", "sole", "DELETE"),
    DeletionRule("rule_07", "ANALYTICS_PROFILE", "attributable", "ANONYMIZE"),
    DeletionRule("rule_12", "SECURITY_AUDIT_LOG", "retention", "RETAIN"),
    DeletionRule("rule_14", "BACKUP_ARCHIVE", "blockable", "RETAIN"),
    DeletionRule("rule_15", "ACCOUNT_TOMBSTONE", "stable id only", "REDACT"),
]


class ReconstructionTest(unittest.TestCase):
    def state_of(self, sightings):
        (rs,) = RC.reconstruct(sightings)
        return rs

    def test_any_copy_still_holding_the_record_means_present(self):
        rs = self.state_of([
            sighting("e1", "account_1", "2026-09-10T00:00:00Z", presence=B.ABSENT, role="primary", kind=K.DATABASE),
            sighting("e2", "account_1", "2026-09-10T00:00:00Z", role="failover_replica", kind=K.DATABASE),
        ])
        self.assertEqual((rs.presence, rs.ref), (B.PRESENT, "e2"))
        self.assertEqual(dict((c, p) for c, p, _ in rs.copies), {"primary": B.ABSENT, "failover_replica": B.PRESENT})

    def test_latest_sighting_of_a_copy_wins(self):
        rs = self.state_of([
            sighting("e1", "account_1", "2026-09-01T00:00:00Z"),
            sighting("e2", "account_1", "2026-09-05T00:00:00Z", presence=B.ABSENT),
        ])
        self.assertEqual((rs.presence, rs.ref), (B.ABSENT, "e2"))

    def test_explicit_sighting_outranks_inferred_absence(self):
        rs = self.state_of([
            sighting("e1", "audit_record_1", "2026-09-10T00:00:00Z"),
            sighting("e2", "audit_record_1", "2026-09-14T00:00:00Z", presence=B.ABSENT, inferred=True, role="snapshot"),
        ])
        self.assertEqual((rs.presence, rs.ref, rs.inferred), (B.PRESENT, "e1", False))
        only = self.state_of([sighting("e2", "account_9", "2026-09-14T00:00:00Z", presence=B.ABSENT, inferred=True)])
        self.assertEqual((only.presence, only.inferred), (B.ABSENT, True))

    def test_activity_claims_never_decide_presence(self):
        claim = sighting("activity_1", "account_1", "2026-09-10T00:00:00Z", presence=B.UNKNOWN, kind=K.ACTIVITY,
                         flags=[("result", "SUCCESS"), ("ownership", "sole")])
        rs = self.state_of([claim])
        self.assertEqual((rs.presence, rs.ref), (B.UNKNOWN, ""))
        self.assertEqual(rs.flags, (("ownership", "sole"),))   # only facts about the record survive

    def test_exposure_and_attribution(self):
        exposed = self.state_of([sighting("e1", "support_1", "2026-09-10T00:00:00Z",
                                          identifiers=[(B.EMAIL, "a@x.com"), (B.USER, "user_1")])])
        self.assertEqual((exposed.exposed, exposed.attributable), ({B.EMAIL}, True))
        user_only = self.state_of([sighting("e1", "analytics_1", "2026-09-10T00:00:00Z", identifiers=[(B.USER, "user_1")])])
        self.assertEqual((user_only.exposed, user_only.attributable), (frozenset(), True))   # linkable, no direct identifier
        anonymized = self.state_of([sighting("e1", "analytics_2", "2026-09-10T00:00:00Z", flags=[("treatment", "anonymized")])])
        self.assertEqual(anonymized.attributable, False)

    def test_state_from_a_late_file_is_kept_but_only_citable_evidence_is_referenced(self):
        late, early = "e_late", "e_early"
        sights = [sighting(late, "audit_record_1", "2026-09-14T00:00:00Z"),
                  sighting(early, "account_1", "2026-09-10T00:00:00Z", presence=B.ABSENT),
                  sighting(late, "account_1", "2026-09-14T00:00:00Z", presence=B.ABSENT)]
        by = {r.resource_id: r for r in RC.reconstruct(sights, lambda ref: ref == early)}
        self.assertEqual((by["audit_record_1"].presence, by["audit_record_1"].ref), (B.PRESENT, ""))
        self.assertEqual((by["account_1"].presence, by["account_1"].ref), (B.ABSENT, early))

    def test_category_prefers_specific_over_prefix_default(self):
        rs = self.state_of([
            sighting("e1", "support_1", "2026-09-10T00:00:00Z", category="SUPPORT_ATTACHMENT", kind=K.RECORD),
            sighting("e2", "support_1", "2026-09-11T00:00:00Z", category="SUPPORT_MESSAGE", kind=K.LOG),
        ])
        self.assertEqual(rs.category, "SUPPORT_ATTACHMENT")


def res(rid, category, presence=B.PRESENT, ref="e1", **kw):
    return S.ResourceState(B.system_for(rid), rid, category, presence, ref, **kw)


class PolicyTest(unittest.TestCase):
    rules = PO.RuleBook(RULES)

    def decide(self, r):
        return PO.decide(r, self.rules, AUDIT)

    def test_delete_rule(self):
        present = self.decide(res("search_1", "SEARCH_INDEX_ENTRY"))
        self.assertEqual((present.violation, present.remediate, present.verify),
                         ("REPORT_REMAINING_RECORD", "DELETE_RECORD", "VERIFY_RECORD_ABSENT"))
        gone = self.decide(res("account_1", "USER_PROFILE", B.ABSENT))
        self.assertEqual((gone.violation, gone.remediate, gone.verify), ("", "", "VERIFY_RECORD_ABSENT"))

    def test_redact_rule_needs_exposed_identifiers_and_tombstones_are_never_deleted(self):
        exposed = self.decide(res("tombstone_1", "ACCOUNT_TOMBSTONE", exposed=frozenset({B.EMAIL})))
        self.assertEqual((exposed.violation, exposed.remediate, exposed.verify),
                         ("REPORT_EXPOSED_PII", "REDACT_RECORD", "VERIFY_RECORD_REDACTED"))
        clean = self.decide(res("tombstone_2", "ACCOUNT_TOMBSTONE"))
        self.assertEqual((clean.violation, clean.verify), ("", "VERIFY_RECORD_REDACTED"))
        for r in (exposed, clean):
            self.assertNotEqual(r.remediate, "DELETE_RECORD")

    def test_anonymize_rule_needs_attributable_record(self):
        linked = self.decide(res("analytics_1", "ANALYTICS_PROFILE", attributable=True))
        self.assertEqual((linked.violation, linked.remediate), ("REPORT_EXPOSED_PII", "ANONYMIZE_RECORD"))
        done = self.decide(res("analytics_2", "ANALYTICS_PROFILE"))
        self.assertEqual((done.violation, done.verify), ("", "VERIFY_RECORD_ANONYMIZED"))

    def test_retain_rules(self):
        audit = self.decide(res("audit_record_1", "SECURITY_AUDIT_LOG", flags=(("retention_until", "2031-01-01T00:00:00Z"),)))
        self.assertEqual((audit.violation, audit.verify, audit.remediate), ("", "VERIFY_RECORD_PRESENT", ""))
        expired = self.decide(res("audit_record_2", "SECURITY_AUDIT_LOG", flags=(("retention_until", "2025-01-01T00:00:00Z"),)))
        self.assertIsNone(expired)

    def test_backups_are_retained_but_restore_is_blocked(self):
        risky = self.decide(res("backup_1", "BACKUP_ARCHIVE", flags=(("restore_allowed", "true"),)))
        self.assertEqual((risky.violation, risky.remediate, risky.verify),
                         ("REPORT_RESTORE_RISK", "BLOCK_RESTORE", "VERIFY_RESTORE_BLOCKED"))
        safe = self.decide(res("backup_2", "BACKUP_ARCHIVE", flags=(("restore_allowed", "false"),)))
        self.assertEqual((safe.violation, safe.verify), ("", "VERIFY_RESTORE_BLOCKED"))

    def test_data_flows_are_not_a_rule_category(self):
        active = self.decide(res("data_flow_1", "DATA_FLOW", flags=(("enabled", "true"),)))
        self.assertEqual((active.rule_id, active.violation, active.remediate, active.verify),
                         ("", "REPORT_ACTIVE_DATA_FLOW", "DISABLE_DATA_FLOW", "VERIFY_DATA_FLOW_DISABLED"))
        off = self.decide(res("data_flow_2", "DATA_FLOW", flags=(("enabled", "false"),)))
        self.assertEqual(off.violation, "")

    def test_attachment_shared_with_others_is_left_alone_and_unknown_categories_skipped(self):
        self.assertIsNone(self.decide(res("support_1", "SUPPORT_ATTACHMENT", flags=(("ownership", "shared"),))))
        self.assertIsNone(self.decide(res("widget_1", "NOT_A_CATEGORY")))

    def test_record_kept_by_policy_cannot_be_proven_missing_by_a_listing(self):
        self.assertIsNone(self.decide(res("audit_record_3", "SECURITY_AUDIT_LOG", B.ABSENT, inferred=True)))
        self.assertIsNotNone(self.decide(res("account_3", "USER_PROFILE", B.ABSENT, inferred=True)))

    def test_unsupported_rule_action_is_refused(self):
        with self.assertRaises(ValueError):
            PO.RuleBook([DeletionRule("r", "X", "Always", "SHRED")])


class PlannerTest(unittest.TestCase):
    rules = PO.RuleBook(RULES)

    def plan(self, resources):
        reqs = [PO.decide(r, self.rules, AUDIT) for r in resources]
        reqs = [r for r in reqs if r]
        return PL.build_steps(reqs)

    def test_clean_case_is_complete_with_cited_verifications(self):
        status, steps = self.plan([
            res("account_1", "USER_PROFILE", B.ABSENT, "e5"),
            res("audit_record_1", "SECURITY_AUDIT_LOG", ref="e6"),
        ])
        self.assertEqual(status, out.COMPLETE)
        self.assertEqual([(s["operation"], s["evidence_id"]) for s in steps],
                         [("VERIFY_RECORD_ABSENT", "e5"), ("VERIFY_RECORD_PRESENT", "e6")])
        out.validate_steps(status, steps)

    def test_violations_produce_findings_remediation_and_uncited_verification(self):
        status, steps = self.plan([
            res("account_1", "USER_PROFILE", B.ABSENT, "e1"),
            res("search_1", "SEARCH_INDEX_ENTRY", ref="e2"),
            res("data_flow_1", "DATA_FLOW", ref="e3", flags=(("enabled", "true"),)),
            res("support_1", "SUPPORT_MESSAGE", ref="e4", exposed=frozenset({B.EMAIL})),
            res("analytics_1", "ANALYTICS_PROFILE", ref="e7", attributable=True),
            res("backup_1", "BACKUP_ARCHIVE", ref="e8", flags=(("restore_allowed", "true"),)),
        ])
        self.assertEqual(status, out.INCOMPLETE)
        by_phase = {}
        for s in steps:
            by_phase.setdefault(s["phase"], []).append((s["operation"], s["resource_id"], s["evidence_id"]))
        self.assertEqual([o for o, _, _ in by_phase["REMEDIATION"]],
                         ["DISABLE_DATA_FLOW", "BLOCK_RESTORE", "DELETE_RECORD", "REDACT_RECORD", "ANONYMIZE_RECORD"])
        self.assertTrue(all(e for _, _, e in by_phase["FINDING"]))
        self.assertTrue(all(e == "" for _, _, e in by_phase["REMEDIATION"] + by_phase["VERIFICATION"]))
        self.assertIn(("VERIFY_RECORD_ABSENT", "account_1", ""), by_phase["VERIFICATION"])   # compliant ones are re-checked
        out.validate_steps(status, steps)

    def test_findings_and_complete_verifications_need_citable_evidence(self):
        status, steps = self.plan([res("search_1", "SEARCH_INDEX_ENTRY", ref=""), res("account_1", "USER_PROFILE", B.ABSENT, "e1"),
                                   res("audit_record_1", "SECURITY_AUDIT_LOG", ref="")])
        self.assertEqual(status, out.COMPLETE)            # the violation cannot be cited, so it is not reported
        self.assertEqual([s["resource_id"] for s in steps], ["account_1"])
        status, steps = self.plan([res("search_1", "SEARCH_INDEX_ENTRY", ref="e2"), res("audit_record_1", "SECURITY_AUDIT_LOG", ref="")])
        self.assertEqual(status, out.INCOMPLETE)          # verification is future work: no citation needed
        self.assertIn("audit_record_1", [s["resource_id"] for s in steps])
        out.validate_steps(status, steps)

    def test_resources_without_established_state_are_left_out(self):
        status, steps = self.plan([
            res("account_1", "USER_PROFILE", B.UNKNOWN, ""),
            res("search_1", "SEARCH_INDEX_ENTRY", B.ABSENT, "e2"),
        ])
        self.assertEqual([s["resource_id"] for s in steps], ["search_1"])
        # a record policy keeps, but absent, cannot be verified present
        _, steps = self.plan([res("audit_record_1", "SECURITY_AUDIT_LOG", B.ABSENT, "e3"),
                              res("account_1", "USER_PROFILE", B.ABSENT, "e1")])
        self.assertEqual([s["resource_id"] for s in steps], ["account_1"])


class AttributionTest(unittest.TestCase):
    def case(self, cid, status, reported, authorized=True, resources=()):
        req = DeletionRequest(cid, f"{cid}@x.com", ts("2026-08-01T00:00:00Z"), status, ts(reported), ts("2026-09-15T00:00:00Z"), "d")
        return AT.CaseFacts(req, authorized, frozenset(resources))

    def act(self, i, when, rid, result, event="DELETE_RECORD", system="account_service"):
        return Activity(f"activity_{i}", ts(when), event, "deletion_worker", system, rid, result, "x")

    def attribute(self, cases, acts, slots=None):
        ds = Dataset("x", (), (), (), tuple(acts), (), ())
        return AT.ResourceAttribution(ds, cases, slots or [AT.SLOTS[0]])

    def test_status_and_claims_narrow_candidates_until_one_is_left(self):
        t = "2026-09-01T12:00:00Z"
        cases = {
            "c1": self.case("c1", "COMPLETE", t),
            "c2": self.case("c2", "NOT_STARTED", t),
            "c3": self.case("c3", "COMPLETE", t, resources={"account_30"}),   # evidence already ties account_30 to c3
        }
        acts = [self.act(1, "2026-09-01T11:00:00Z", "account_10", "SUCCESS"),
                self.act(2, "2026-09-01T11:10:00Z", "account_20", "FAILED"),
                self.act(3, "2026-09-01T11:20:00Z", "account_30", "SUCCESS")]
        at = self.attribute(cases, acts)
        self.assertEqual({a.resource_id for a in at.for_case("c1")}, {"account_10"})   # account_30 is claimed by c3
        self.assertEqual({a.resource_id for a in at.for_case("c2")}, {"account_20"})
        self.assertEqual(at.for_case("c3"), [])                                          # already has an account

    def test_symmetric_ties_are_left_unassigned_and_noted(self):
        t = "2026-09-01T12:00:00Z"
        cases = {"c1": self.case("c1", "COMPLETE", t), "c2": self.case("c2", "COMPLETE", t)}
        acts = [self.act(1, "2026-09-01T11:00:00Z", "account_10", "SUCCESS"),
                self.act(2, "2026-09-01T11:10:00Z", "account_20", "SUCCESS")]
        at = self.attribute(cases, acts)
        self.assertEqual((at.for_case("c1"), at.for_case("c2")), ([], []))
        self.assertIn("2 candidate", at.unresolved["c1"][0])

    def test_events_outside_the_window_and_unauthorized_cases_are_ignored(self):
        t = "2026-09-01T12:00:00Z"
        cases = {"c1": self.case("c1", "COMPLETE", t), "c2": self.case("c2", "COMPLETE", t, authorized=False)}
        acts = [self.act(1, "2026-09-01T08:00:00Z", "account_10", "SUCCESS"),    # 4 hours early
                self.act(2, "2026-09-01T11:30:00Z", "account_20", "SUCCESS")]
        at = self.attribute(cases, acts)
        self.assertEqual({a.resource_id for a in at.for_case("c1")}, {"account_20"})
        self.assertEqual(at.for_case("c2"), [])

    def test_optional_slot_is_not_assigned_when_another_case_could_take_it(self):
        t = "2026-09-01T12:00:00Z"
        cases = {"c1": self.case("c1", "COMPLETE", t), "c2": self.case("c2", "COMPLETE", t)}
        acts = [self.act(1, "2026-09-01T11:30:00Z", "analytics_5", "SUCCESS", "ANONYMIZE_RECORD", "analytics_platform")]
        at = self.attribute(cases, acts, [AT.SLOTS[1]])
        self.assertEqual((at.for_case("c1"), at.for_case("c2")), ([], []))
        solo = self.attribute({"c1": cases["c1"]}, acts, [AT.SLOTS[1]])
        self.assertEqual({a.resource_id for a in solo.for_case("c1")}, {"analytics_5"})

    def test_tool_teaches_the_profile_the_attributed_resource(self):
        t = "2026-09-01T12:00:00Z"
        cases = {"c1": self.case("c1", "COMPLETE", t)}
        at = self.attribute(cases, [self.act(1, "2026-09-01T11:30:00Z", "account_20", "SUCCESS")])
        request = cases["c1"].request
        ds = Dataset("x", (), (), (), (), (), ())
        state, ctx = S.new_case(ds, request)
        AT.make_tool(at)(state, ctx)
        self.assertEqual(state.identity.resource_ids, {"account_20"})


if __name__ == "__main__":
    unittest.main()
