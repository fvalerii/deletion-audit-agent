import os
import tempfile
import unittest
from dataclasses import replace

import output_schema as out
import state as S
from orchestrator import Orchestrator, RunResult, fallback_cases, write_results
from test_state import make_dataset, make_request


def with_requests(ds, *requests):
    return replace(ds, requests=tuple(requests))


def authorize(yes):
    def tool(state, ctx):
        state.set_authorization(yes, "test")
    return ("authorize", tool)


def incomplete_plan(state, ctx):
    state.propose(out.INCOMPLETE, [
        out.make_step(1, "db", "r1", "REPORT_REMAINING_RECORD", "evidence_01"),
        out.make_step(2, "db", "r1", "DELETE_RECORD"),
        out.make_step(3, "db", "r1", "VERIFY_RECORD_ABSENT"),
    ])


class OrchestratorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.ds = make_dataset(self.tmp)
        self.request = make_request()

    def run_case(self, toolbox, **kw):
        return Orchestrator(toolbox, **kw).run_case(self.ds, self.request)

    def test_non_deletion_request_is_not_applicable(self):
        st = self.run_case({S.Stage.AUTHORIZATION: [authorize(False)], S.Stage.EVIDENCE_GATHERING: [
            ("never", lambda s, c: self.fail("must not gather evidence"))]})
        self.assertEqual((st.status, st.steps, st.stage), (out.NOT_APPLICABLE, [], S.Stage.DONE))

    def test_undecided_authorization_is_unresolved_not_guessed(self):
        st = self.run_case({})
        self.assertIsNone(st.status)
        self.assertIn("AUTHORIZATION", st.errors[0])

    def test_full_flow_runs_stages_in_order(self):
        order = []

        def mark(name):
            return (name, lambda s, c: order.append(name))

        def find(state, ctx):
            order.append("gather")
            state.add_finding(S.Finding("REPORT_REMAINING_RECORD", "db", "r1", "evidence_01"), ctx.evidence_ok)

        st = self.run_case({
            S.Stage.AUTHORIZATION: [authorize(True), mark("auth")],
            S.Stage.IDENTITY_RESOLUTION: [("identity", lambda s, c: s.learn_identity(
                S.IdentityProfile(emails=frozenset({"a@x.com"})), "request"))],
            S.Stage.EVIDENCE_GATHERING: [("find", find)],
            S.Stage.POLICY_APPLICATION: [mark("policy")],
            S.Stage.PLANNING: [mark("plan"), ("planner", incomplete_plan)],
        })
        self.assertEqual(order, ["auth", "gather", "policy", "plan"])
        self.assertEqual(st.status, out.INCOMPLETE)
        self.assertEqual(len(st.findings), 1)
        self.assertEqual([c.tool for c in st.tool_calls],
                         ["authorize", "auth", "identity", "find", "policy", "plan", "planner"])

    def test_hidden_identity_loops_back_and_converges(self):
        sweeps = []

        def identity(state, ctx):
            state.learn_identity(S.IdentityProfile(emails=frozenset({"a@x.com"})), "request")

        def gather(state, ctx):
            sweeps.append(sorted(state.pending_identifiers() | state.scanned))

        def plan(state, ctx):
            if "+1 555" not in state.identity.phones:  # found late, e.g. in a document
                state.learn_identity(S.IdentityProfile(phones=frozenset({"+1 555"})), "evidence_03")
            if state.stage == S.Stage.PLANNING:
                incomplete_plan(state, ctx)

        st = self.run_case({
            S.Stage.AUTHORIZATION: [authorize(True)],
            S.Stage.IDENTITY_RESOLUTION: [("identity", identity)],
            S.Stage.EVIDENCE_GATHERING: [("gather", gather)],
            S.Stage.PLANNING: [("plan", plan)],
        })
        self.assertEqual(len(sweeps), 2)  # first with the email, again once the phone was learned
        self.assertEqual(st.loops, 1)
        self.assertFalse(st.loop_limit_hit)
        self.assertEqual(st.status, out.INCOMPLETE)

    def test_loop_limit_decides_instead_of_failing(self):
        counter = []

        def plan(state, ctx):
            counter.append(1)
            state.learn_identity(S.IdentityProfile(phones=frozenset({f"+1 555 {len(counter)}"})), "endless")
            if state.stage == S.Stage.PLANNING:
                incomplete_plan(state, ctx)

        st = self.run_case({
            S.Stage.AUTHORIZATION: [authorize(True)],
            S.Stage.PLANNING: [("plan", plan)],
        }, max_loops=2)
        self.assertTrue(st.loop_limit_hit)
        self.assertEqual(st.loops, 2)
        self.assertEqual(st.status, out.INCOMPLETE)  # decided with what was gathered
        self.assertEqual(st.errors, [])

    def test_direct_reopen_past_budget_also_decides(self):
        def plan(state, ctx):
            state.reopen(S.Stage.EVIDENCE_GATHERING, "always")

        st = self.run_case({
            S.Stage.AUTHORIZATION: [authorize(True)],
            S.Stage.PLANNING: [("plan", plan), ("late", incomplete_plan)],
        }, max_loops=1)
        self.assertTrue(st.loop_limit_hit)
        self.assertEqual(st.status, out.INCOMPLETE)

    def test_tool_failure_is_recorded_and_case_continues(self):
        def boom(state, ctx):
            raise ValueError("bad tool")

        st = self.run_case({
            S.Stage.AUTHORIZATION: [authorize(True)],
            S.Stage.POLICY_APPLICATION: [("boom", boom)],
            S.Stage.PLANNING: [("plan", incomplete_plan)],
        })
        self.assertEqual(st.status, out.INCOMPLETE)
        self.assertEqual(st.errors, ["POLICY_APPLICATION/boom: bad tool"])

    def test_invalid_proposal_is_rejected_at_validation(self):
        def bad(state, ctx):  # evidence_05 was captured after audit_at
            state.propose(out.COMPLETE, [out.make_step(1, "db", "r1", "VERIFY_RECORD_ABSENT", "evidence_05")])

        st = self.run_case({S.Stage.AUTHORIZATION: [authorize(True)], S.Stage.PLANNING: [("bad", bad)]})
        self.assertIsNone(st.status)
        self.assertIn("VALIDATION", st.errors[0])

    def test_run_all_orders_cases_and_write_refuses_unresolved(self):
        r2 = replace(self.request, case_id="case_0")
        ds = with_requests(self.ds, self.request, r2)
        orch = Orchestrator({S.Stage.AUTHORIZATION: [authorize(False)]})
        result = orch.run_all(ds)
        self.assertEqual([r[0] for r in result.rows], ["case_0", "case_1"])
        path = os.path.join(self.tmp, "output.csv")
        self.assertEqual(write_results(result, ds, path), 2)

        unresolved = Orchestrator({}).run_all(ds)
        with self.assertRaisesRegex(out.SchemaError, "unresolved"):
            write_results(unresolved, ds, os.path.join(self.tmp, "none.csv"))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "none.csv")))

    def test_authorized_case_without_a_proposal_gets_the_documented_fallback_row(self):
        r2 = replace(self.request, case_id="case_0")
        ds = with_requests(self.ds, self.request, r2)
        result = Orchestrator({S.Stage.AUTHORIZATION: [authorize(True)]}).run_all(ds)   # no planner: nothing proposed
        self.assertEqual(fallback_cases(result), ["case_0", "case_1"])
        path = os.path.join(self.tmp, "fallback.csv")
        self.assertEqual(write_results(result, ds, path), 2)
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(fh.read().splitlines(), ["case_id,deletion_status,steps_json", "case_0,COMPLETE,[]", "case_1,COMPLETE,[]"])


if __name__ == "__main__":
    unittest.main()
