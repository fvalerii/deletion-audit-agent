import tempfile
import unittest
from dataclasses import replace

import state as S
from input_schema import AuditEvent, Dataset, UserIdentity, parse_timestamp as ts
from test_state import make_dataset, make_request
from tools import identity as ID


def user(uid, name, email, phone, updated="2026-05-01T00:00:00Z"):
    return UserIdentity(uid, name, email, phone, ID.email_hash(email), ts(updated))


def event(aid, uid, when, field, old, new):
    return AuditEvent(aid, uid, ts(when), field, old, new)


USERS = (
    user("user_1", "Ana Cruz", "ana.new@example.com", "+34 600 000 002"),
    user("user_2", "Bob Roe", "old.shared@example.com", "+1 555 0100"),   # got the address user_3 gave up
    user("user_3", "Cy Dee", "cy@example.com", "+1 555 0101"),
    user("user_4", "Ana Cruz", "twin@example.com", "+1 555 0102"),         # same name as user_1
)
EVENTS = (
    event("audit_1", "user_1", "2025-01-01T00:00:00Z", "email", "ana.old@example.com", "ana.mid@example.com"),
    event("audit_2", "user_1", "2025-06-01T00:00:00Z", "email", "ana.mid@example.com", "ana.new@example.com"),
    event("audit_3", "user_1", "2025-06-01T00:00:00Z", "email_hash", ID.email_hash("ana.mid@example.com"), ID.email_hash("ana.new@example.com")),
    event("audit_4", "user_1", "2025-03-01T00:00:00Z", "phone", "+34 600 000 001", "+34 600 000 002"),
    event("audit_5", "user_3", "2025-02-01T00:00:00Z", "email", "old.shared@example.com", "cy@example.com"),
    event("audit_6", "user_2", "2025-04-01T00:00:00Z", "email", "bob.first@example.com", "old.shared@example.com"),
    event("audit_7", "user_1", "2026-12-01T00:00:00Z", "phone", "+34 600 000 002", "+34 600 000 999"),  # after audit_at
)


class IdentityTest(unittest.TestCase):
    def setUp(self):
        self.ds = replace(Dataset("x", (), USERS, EVENTS, (), (), ()))
        self.resolver = ID.IdentityResolver(self.ds)
        self.audit_at = ts("2026-02-01T00:00:00Z")

    def resolve(self, email):
        return self.resolver.resolve(email, self.audit_at)

    def test_current_and_historical_email_resolve_to_same_user_with_full_profile(self):
        for email in ("ana.new@example.com", "ANA.OLD@example.com ", "ana.mid@example.com"):
            with self.subTest(email=email):
                r = self.resolve(email)
                self.assertEqual((r.status, r.user_ids), (ID.RESOLVED, ("user_1",)))
                p = r.profile
                self.assertEqual(p.emails, {"ana.old@example.com", "ana.mid@example.com", "ana.new@example.com"})
                self.assertEqual(p.phones, {"+34 600 000 001", "+34 600 000 002"})   # audit_7 is after audit_at
                self.assertEqual(p.names, {"Ana Cruz"})
                self.assertIn(ID.email_hash("ana.old@example.com"), p.email_hashes)
                self.assertEqual({e.audit_id for e in r.events}, {"audit_1", "audit_2", "audit_3", "audit_4"})

    def test_reassigned_address_resolves_to_current_owner_only(self):
        r = self.resolve("old.shared@example.com")
        self.assertEqual((r.status, r.user_ids), (ID.RESOLVED, ("user_2",)))
        self.assertNotIn("cy@example.com", r.profile.emails)  # the previous holder's other data is not merged

    def test_unknown_address_and_future_address(self):
        self.assertEqual(self.resolve("nobody@example.com").status, ID.UNKNOWN)
        early = self.resolver.resolve("ana.new@example.com", ts("2025-01-15T00:00:00Z"))
        self.assertEqual(early.status, ID.UNKNOWN)   # that address did not exist yet at that time

    def test_ambiguous_when_two_users_hold_it_at_audit_at(self):
        users = USERS + (user("user_9", "Zed", "dupe@example.com", "1"), user("user_8", "Yan", "dupe@example.com", "2"))
        r = ID.IdentityResolver(replace(self.ds, identities=users)).resolve("dupe@example.com", self.audit_at)
        self.assertEqual((r.status, r.user_ids), (ID.AMBIGUOUS, ("user_8", "user_9")))

    def test_phone_normalization(self):
        self.assertEqual(ID.normalize_phone("+34 612 847-593"), "+34612847593")
        self.assertEqual(ID.normalize_phone("(555) 0100"), "5550100")


class ToolTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = make_dataset(tmp.name)
        self.ds = replace(base, identities=USERS, audit_log=EVENTS)
        self.tool = ID.make_tool()

    def run_tool(self, email):
        request = replace(make_request(), email=email, audit_at=ts("2026-02-01T00:00:00Z"))
        state, ctx = S.new_case(self.ds, request)
        ctx.run(state, "resolve_identity", self.tool)
        return state

    def test_fills_profile_observations_and_pending_identifiers(self):
        st = self.run_tool("ana.old@example.com")
        self.assertEqual(st.identity.user_ids, {"user_1"})
        self.assertEqual({o.ref for o in st.observations}, {"audit_1", "audit_2", "audit_3", "audit_4"})
        self.assertIn("ana.new@example.com", st.pending_identifiers())
        self.assertEqual(st.errors, [])
        self.assertEqual(st.stage, S.Stage.INTAKE)  # the tool never moves the stage itself

    def test_unknown_and_ambiguous_are_reported_not_guessed(self):
        st = self.run_tool("ghost@example.com")
        self.assertEqual(st.identity.user_ids, frozenset())
        self.assertEqual(st.identity.emails, {"ghost@example.com"})
        self.assertIn("no user matches", st.errors[0])


if __name__ == "__main__":
    unittest.main()
