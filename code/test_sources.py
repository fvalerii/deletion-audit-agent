import json
import os
import tempfile
import unittest

import state as S
from input_schema import Activity, Dataset, DeletionRequest, EvidenceFile, parse_timestamp as ts
from state import EvidenceKind as K
from tools.sources import SOURCES, activity as ACT, gathering_tools
from tools.sources import base as B
from tools.sources.catalog import lookup_sighting, record_sighting
from tools.sources.databases import DatabaseSource, store_role
from tools.sources.logparse import parse_line
from tools.sources.logs import LogSource
from tools.sources.records import RecordSource

AUDIT_AT = "2026-09-15T12:00:00Z"
HASH = "a" * 64


def build(files, captured="2026-09-10T00:00:00Z", activity=()):
    """Dataset over a temp dir holding {relative path: text}; evidence ids are evidence_01, 02, ..."""
    root = tempfile.mkdtemp()
    manifest = []
    for i, (rel, text) in enumerate(files.items(), 1):
        full = os.path.join(root, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)
        when = captured[rel] if isinstance(captured, dict) else captured
        manifest.append(EvidenceFile(f"evidence_{i:02d}", rel, "origin", ts(when)))
    return Dataset(root, (), (), (), tuple(activity), (), tuple(manifest))


def case(ds, **profile):
    request = DeletionRequest("case_1", "a@x.com", ts("2026-09-01T00:00:00Z"), "COMPLETE",
                              ts("2026-09-05T00:00:00Z"), ts(AUDIT_AT), "delete")
    state, ctx = S.new_case(ds, request)
    state.learn_identity(S.IdentityProfile(**{k: frozenset(v) for k, v in profile.items()}), "test")
    return state, ctx


def run_all(state, ctx):
    for _, tool in gathering_tools():
        tool(state, ctx)


def sightings(state):
    return [B.Sighting.from_observation(o) for o in state.observations]


def item(file_id="evidence_01", path="evidence/records/x.json", captured="2026-09-10T00:00:00Z"):
    return EvidenceFile(file_id, path, "origin", ts(captured))


class LogParseTest(unittest.TestCase):
    def test_every_envelope_flattens_to_the_same_fields(self):
        body = 'resource_id="account_1" event="profile_lookup_completed" rows="0" http_status="404"'
        lines = [
            '2026-09-01T10:00:00Z level=INFO service=account_service trace_id=tr-1 resource_id=account_1 event=profile_lookup_completed rows=0 http_status=404',
            '2026-09-01T10:00:00Z [INFO] [account_service] [tr-1] profile_lookup_completed: ' + body,
            '2026-09-01T10:00:00Z | INFO | account_service | tr-1 | profile_lookup_completed | ' + body,
            '2026-09-01T10:00:00Z <14>1 node-1 account_service tr-1 - - level=INFO ' + body,
            '2026-09-01T10:00:00Z requestId=tr-1 level=INFO function=account_service message="'
            + body.replace('"', '\\"') + '"',
            '2026-09-01T10:00:00Z {"severity":"INFO","logger":"account_service","trace_id":"tr-1","resource_id":"account_1",'
            '"event":"profile_lookup_completed","rows":"0","http_status":"404"}',
        ]
        for line in lines:
            with self.subTest(line=line[:60]):
                when, f = parse_line(line)
                self.assertEqual(when, ts("2026-09-01T10:00:00Z"))
                self.assertEqual((f["service"], f["trace_id"], f["event"]), ("account_service", "tr-1", "profile_lookup_completed"))
                self.assertEqual((f["resource_id"], f["rows"], f["http_status"]), ("account_1", "0", "404"))

    def test_nulls_and_garbage(self):
        _, f = parse_line('2026-09-01T10:00:00Z level=INFO event=x email=null phone="null" k=v')
        self.assertEqual((f["email"], f["phone"], f["k"]), (None, None, "v"))
        self.assertIsNone(parse_line("not a log line"))
        self.assertIsNone(parse_line("2026-09-01T10:00:00Z {broken json"))


class ValueTest(unittest.TestCase):
    def test_classify_value(self):
        self.assertEqual(B.classify_value(" A@X.com "), (B.EMAIL, "a@x.com"))
        self.assertEqual(B.classify_value("user_7"), (B.USER, "user_7"))
        self.assertEqual(B.classify_value(HASH.upper()), (B.HASH, HASH))
        self.assertEqual(B.classify_value("+34 600 000 001"), (B.PHONE, "+34600000001"))
        for junk in (None, "", "null", "[REDACTED]", "17", "account_5", "CS-8715", 5):
            self.assertIsNone(B.classify_value(junk), junk)

    def test_resource_ids(self):
        self.assertEqual(B.system_for("data_flow_9522"), "integration_service")
        self.assertEqual(B.system_for("audit_record_3"), "security_service")
        self.assertEqual(B.category_for("tombstone_440"), "ACCOUNT_TOMBSTONE")
        self.assertEqual(B.system_for("widget_1"), "")
        self.assertEqual(B.resources_in_text("see account_12 and search_7, not widget_9"), ["account_12", "search_7"])

    def test_sighting_round_trips_through_observation(self):
        s = B.make_sighting(item(), K.RECORD, "records", "support_1", presence=B.PRESENT, store="t", role="primary",
                            identifiers=[(B.EMAIL, "a@x.com"), (B.NAME, "Ana")], links=["account_1"],
                            flags=[("treatment", "redacted")])
        self.assertEqual(B.Sighting.from_observation(s.to_observation()), s)
        self.assertEqual(s.exposed, {B.EMAIL, B.NAME})


class CatalogTest(unittest.TestCase):
    def test_lookup_vocabulary(self):
        def look(result, rtype="USER_PROFILE", subject="a@x.com"):
            return lookup_sighting(item(), K.RECORD, "records", resource_id="account_1", result=result,
                                   record_type=rtype, subject=subject)
        self.assertEqual(look("NOT_FOUND").presence, B.ABSENT)
        self.assertEqual(look("FOUND").presence, B.PRESENT)
        self.assertEqual(look("IDENTIFIABLE", "SUPPORT_MESSAGE").flag("treatment"), "identifiable")
        self.assertEqual(look("REDACTED").flag("treatment"), "redacted")
        self.assertEqual(look("ANONYMIZED", subject="no direct identifier").identifiers, ())
        self.assertEqual(look("ACTIVE", "DATA_FLOW").flag("enabled"), "true")
        self.assertEqual(look("DISABLED", "DATA_FLOW").flag("enabled"), "false")
        self.assertEqual(look("ACTIVE", "BACKUP_ARCHIVE").flag("restore_allowed"), "true")
        self.assertEqual(look("BLOCKED", "BACKUP_ARCHIVE").flag("restore_allowed"), "false")
        self.assertIsNone(look("ACTIVE", "USER_PROFILE"))   # ambiguous meaning for this record type
        self.assertIsNone(look("WEIRD"))
        self.assertEqual(look("FOUND").values(B.EMAIL), {"a@x.com"})

    def test_record_sighting_reads_platform_conventions(self):
        s = record_sighting(item(), K.RECORD, "records", {
            "resource_id": "support_1", "customer_reference": "user_5", "requester_name": "Ana Cruz",
            "requester_email": "ANA@x.com", "message_excerpt": "call +34 600 000 001 please",
            "download_available": True, "enabled": 0, "ticket_id": "CS-1", "source_resource_id": "account_9",
            "integrity_seal": "sha256:" + "0" * 64, "metrics": {"orders": 3},
        }, category="SUPPORT_MESSAGE", store="t", role="primary")
        self.assertEqual(s.system_id, "support_platform")
        self.assertEqual(s.values(B.EMAIL), {"ana@x.com"})
        self.assertEqual(s.values(B.PHONE), {"+34600000001"})
        self.assertEqual(s.values(B.USER), {"user_5"})
        self.assertEqual(s.values(B.NAME), {"Ana Cruz"})
        self.assertEqual(s.links, ("account_9",))
        self.assertEqual((s.flag("available"), s.flag("enabled")), ("true", "false"))
        self.assertEqual(s.values(B.HASH), frozenset())

    def test_redacted_text_and_missing_resource(self):
        s = record_sighting(item(), K.RECORD, "records", {"resource_id": "support_2", "message_text": "[REDACTED]"},
                            category="SUPPORT_MESSAGE")
        self.assertEqual((s.flag("treatment"), s.identifiers), ("redacted", ()))
        self.assertIsNone(record_sighting(item(), K.RECORD, "records", {"email": "a@x.com"}, category="X"))


class RecordSourceTest(unittest.TestCase):
    def parse(self, text, path="evidence/records/x.json"):
        ds = build({path: text})
        ev = S.EvidenceAccess(ds, ts(AUDIT_AT))
        return RecordSource().parse(ev, ds.evidence[0])

    def test_bundle_yields_sightings_and_complete_listings(self):
        doc = {"snapshots": [
            {"captured_at": "2026-09-14T00:00:00Z", "data_store": "account_service", "collection": "customer_profiles",
             "records": []},
            {"captured_at": "2026-09-14T00:00:00Z", "data_store": "identity_service", "collection": "deleted_customer_references",
             "records": [{"resource_id": "tombstone_1", "subject_reference": "user_1", "name": "Ana", "email": "a@x.com",
                          "phone": None, "email_hash": None, "account_status": "DELETED"}]},
        ]}
        parsed = self.parse(json.dumps(doc))
        (tomb,) = parsed.sightings
        self.assertEqual((tomb.system_id, tomb.category, tomb.exposed), ("identity_service", "ACCOUNT_TOMBSTONE", {B.EMAIL, B.NAME}))
        self.assertEqual(tomb.flag("account_status"), "DELETED")
        by_store = {l.store: l for l in parsed.listings}
        self.assertEqual(by_store["customer_profiles"].members, frozenset())
        self.assertEqual(by_store["customer_profiles"].system_id, "account_service")
        self.assertEqual(by_store["deleted_customer_references"].members, {"tombstone_1"})

    def test_service_export_probes(self):
        doc = {"service_exports": {
            "account_service": {"profile_lookups": [
                {"observed_at": "2026-09-14T00:00:00Z", "profile": None, "resource_id": "account_1", "status_code": 404},
                {"observed_at": "2026-09-14T00:00:00Z", "profile": {"email": "b@x.com"}, "resource_id": "account_2", "status_code": 200}]},
            "search_service": {"index_queries": [
                {"observed_at": "2026-09-14T00:00:00Z", "query": "c@x.com", "resource_id": "search_3", "hits": {"total": 0, "documents": []}}]},
            "integration_service": {"connectors": [
                {"observed_at": "2026-09-14T00:00:00Z", "resource_id": "data_flow_4", "customer_reference": "user_4",
                 "enabled": False, "connector_name": "bridge"}]},
        }}
        got = {s.resource_id: s for s in self.parse(json.dumps(doc)).sightings}
        self.assertEqual(got["account_1"].presence, B.ABSENT)
        self.assertEqual(got["account_2"].presence, B.PRESENT)
        self.assertEqual(got["search_3"].presence, B.ABSENT)
        self.assertEqual(got["search_3"].values(B.EMAIL), {"c@x.com"})
        self.assertEqual((got["data_flow_4"].flag("enabled"), got["data_flow_4"].values(B.USER)), ("false", {"user_4"}))

    def test_lookup_list_and_handover_text(self):
        doc = {"origin": "security_audit_service", "records": [
            {"recorded_at": "2026-09-14T00:00:00Z", "system": "security_service", "resource_id": "audit_record_1",
             "record_type": "SECURITY_AUDIT_LOG", "result": "FOUND", "subject_reference": "user_3"}]}
        (s,) = self.parse(json.dumps(doc)).sightings
        self.assertEqual((s.resource_id, s.presence, s.values(B.USER)), ("audit_record_1", B.PRESENT, {"user_3"}))
        txt = ("SHIFT HANDOVER\nSnapshot: x\n\n"
               "- 2026-09-14T12:00:00Z | account_service | account_9 | USER_PROFILE | NOT_FOUND | A@X.COM\n"
               "- 2026-09-14T12:00:00Z | analytics_platform | analytics_2 | ANALYTICS_PROFILE | ANONYMIZED | no direct identifier\n")
        got = self.parse(txt, "evidence/records/handover.txt").sightings
        self.assertEqual([(g.resource_id, g.presence) for g in got], [("account_9", B.ABSENT), ("analytics_2", B.PRESENT)])
        self.assertEqual(got[0].values(B.EMAIL), {"a@x.com"})
        self.assertEqual(got[1].flag("treatment"), "anonymized")

    def test_unrecognised_layouts_raise(self):
        with self.assertRaises(ValueError):
            self.parse(json.dumps({"hello": 1}))
        with self.assertRaises(ValueError):
            self.parse("just words", "evidence/records/x.txt")


SQL = """
BEGIN TRANSACTION;
CREATE TABLE customer_data_primary (resource_id TEXT PRIMARY KEY, origin_system TEXT, collection_name TEXT, record_json TEXT, updated_at TEXT);
CREATE TABLE customer_data_read_replica (resource_id TEXT PRIMARY KEY, origin_system TEXT, collection_name TEXT, record_json TEXT, updated_at TEXT);
INSERT INTO customer_data_primary VALUES('search_1','search_service','customer_search_documents','{"resource_id":"search_1","document":{"email":"a@x.com","display_name":"Ana"}}','t');
INSERT INTO customer_data_read_replica VALUES('search_1','search_service','customer_search_documents','{"resource_id":"search_1","document":{"email":"a@x.com","display_name":"Ana"}}','t');
INSERT INTO customer_data_read_replica VALUES('search_2','search_service','customer_search_documents','{"resource_id":"search_2","document":{"email":"b@x.com"}}','t');
CREATE TABLE support_records (resource_id TEXT, customer_reference TEXT, requester_name TEXT, requester_email TEXT, requester_phone TEXT, message_excerpt TEXT, updated_at TEXT);
INSERT INTO support_records VALUES('support_7','user_7',NULL,NULL,NULL,'[REDACTED]','t');
CREATE TABLE snapshot_scope (origin_system TEXT, captured_at TEXT);
COMMIT;
"""


class DatabaseSourceTest(unittest.TestCase):
    def setUp(self):
        ds = build({"evidence/databases/db.sql": SQL})
        self.parsed = DatabaseSource().parse(S.EvidenceAccess(ds, ts(AUDIT_AT)), ds.evidence[0])

    def test_store_roles(self):
        self.assertEqual(store_role("customer_data_primary"), "primary")
        self.assertEqual(store_role("customer_data_read_replica"), "read_replica")
        self.assertEqual(store_role("customer_data_replica_ap_south"), "replica_ap_south")
        self.assertEqual(store_role("customer_profiles_failover_replica"), "failover_replica")
        self.assertEqual(store_role("customer_profiles"), "primary")

    def test_envelope_tables_become_separate_stores_with_listings(self):
        by = {(s.store, s.resource_id): s for s in self.parsed.sightings}
        self.assertEqual(by[("customer_data_read_replica", "search_2")].role, "read_replica")
        self.assertEqual(by[("customer_data_primary", "search_1")].values(B.EMAIL), {"a@x.com"})   # document.email
        self.assertNotIn(("customer_data_primary", "search_2"), by)                                 # the drift
        listings = {l.store: l for l in self.parsed.listings}
        self.assertEqual(listings["customer_data_primary"].members, {"search_1"})
        self.assertEqual(listings["customer_data_read_replica"].members, {"search_1", "search_2"})

    def test_typed_tables_and_bookkeeping(self):
        (support,) = [s for s in self.parsed.sightings if s.resource_id == "support_7"]
        self.assertEqual((support.system_id, support.category, support.flag("treatment")),
                         ("support_platform", "SUPPORT_MESSAGE", "redacted"))
        self.assertNotIn("snapshot_scope", {l.store for l in self.parsed.listings})

    def test_bad_sql_is_an_evidence_error(self):
        ds = build({"evidence/databases/bad.sql": "CREATE TABLE ("})
        with self.assertRaises(S.EvidenceError):
            DatabaseSource().parse(S.EvidenceAccess(ds, ts(AUDIT_AT)), ds.evidence[0])


class LogSourceTest(unittest.TestCase):
    LOG = "\n".join([
        '2026-09-01T10:00:00Z level=DEBUG service=account_service trace_id=tr-1 event=profile_lookup_started resource_id=account_1 lookup_key=A@X.COM',
        '2026-09-01T10:00:01Z level=INFO service=account_service trace_id=tr-1 event=profile_lookup_completed resource_id=account_1 rows=0 http_status=404',
        '2026-09-01T10:00:02Z level=INFO service=search_service trace_id=tr-2 event=index_query_completed resource_id=search_9 result=hit total_hits=1 email=a@x.com',
        '2026-09-01T10:00:03Z level=INFO service=integration_service trace_id=tr-3 event=connector_heartbeat resource_id=data_flow_5 enabled=true scheduler_registered=true correlation_key=user_1',
        '2026-09-01T10:00:04Z level=INFO service=backup_service trace_id=tr-4 event=restore_policy_read_completed resource_id=backup_6 archive_present=true restore_allowed=false customer_reference=user_1',
        '2026-09-01T10:00:05Z level=INFO service=analytics_platform trace_id=tr-5 event=analytics_profile_read_completed resource_id=analytics_8 customer_reference=null email=null phone=null email_hash=null',
        '2026-09-01T10:00:06Z level=INFO service=support_platform trace_id=tr-6 event=message_read resource_id=support_3 subject_ref=user_1 message_text="[REDACTED]"',
        '2026-09-01T10:00:07Z level=WARN service=dns_cache event=cache_refresh entries=85',
        '2026-09-01T10:00:08Z level=INFO service=search_service trace_id=tr-7 event=connection_acquired pool=x wait_ms=5',
        "garbage line",
    ])

    def setUp(self):
        ds = build({"evidence/logs/app.log": self.LOG})
        parsed = LogSource().parse(S.EvidenceAccess(ds, ts(AUDIT_AT)), ds.evidence[0])
        self.by = {s.resource_id: s for s in parsed.sightings}

    def test_results_inherit_the_subject_of_their_trace(self):
        self.assertEqual(set(self.by), {"account_1", "search_9", "data_flow_5", "backup_6", "analytics_8", "support_3"})
        a = self.by["account_1"]
        self.assertEqual((a.presence, a.category, a.key_values(B.EMAIL), a.exposed), (B.ABSENT, "USER_PROFILE", {"a@x.com"}, frozenset()))

    def test_facts_from_events(self):
        self.assertEqual(self.by["search_9"].presence, B.PRESENT)
        self.assertEqual(self.by["data_flow_5"].flag("enabled"), "true")
        self.assertEqual(self.by["data_flow_5"].key_values(B.USER), {"user_1"})
        self.assertEqual(self.by["backup_6"].flag("restore_allowed"), "false")
        self.assertEqual(self.by["analytics_8"].flag("treatment"), "anonymized")
        self.assertEqual(self.by["support_3"].flag("treatment"), "redacted")
        self.assertEqual(self.by["support_3"].role, "log")


class GatheringToolTest(unittest.TestCase):
    def dataset(self, extra=None, captured="2026-09-10T00:00:00Z"):
        files = {
            "evidence/records/bundle.json": json.dumps({"snapshots": [
                {"captured_at": "2026-09-10T00:00:00Z", "data_store": "account_service", "collection": "customer_profiles",
                 "records": [{"resource_id": "account_2", "customer_reference": "user_2", "full_name": "Ana Cruz",
                              "email": "other@x.com", "phone": "+1 555 0100", "account_status": "ACTIVE"}]},
                {"captured_at": "2026-09-10T00:00:00Z", "data_store": "search_service", "collection": "customer_search_documents",
                 "records": [{"resource_id": "search_1", "document": {"email": "A@X.COM", "display_name": "Ana Cruz"},
                              "index_name": "dir"},
                             {"resource_id": "search_5", "document": {"email": "ana@x.com", "display_name": "Ana Cruz"},
                              "index_name": "dir"}]}]}),
        }
        files.update(extra or {})
        return build(files, captured)

    def test_matches_by_identifier_and_never_by_name_alone(self):
        ds = self.dataset()
        state, ctx = case(ds, emails=["a@x.com"], names=["Ana Cruz"])
        run_all(state, ctx)
        seen = {s.resource_id for s in sightings(state)}
        self.assertIn("search_1", seen)
        self.assertNotIn("account_2", seen)   # same name, other person
        self.assertNotIn("search_5", seen)

    def test_matched_records_teach_new_identifiers_and_resources(self):
        ds = self.dataset({"evidence/records/more.json": json.dumps({"origin": "o", "records": [
            {"recorded_at": "2026-09-10T00:00:00Z", "system": "export_service", "resource_id": "export_4",
             "record_type": "USER_EXPORT", "result": "FOUND", "subject_reference": "user_9"},
            {"recorded_at": "2026-09-10T00:00:00Z", "system": "search_service", "resource_id": "search_1",
             "record_type": "SEARCH_INDEX_ENTRY", "result": "FOUND", "subject_reference": "user_9"}]})})
        state, ctx = case(ds, emails=["a@x.com"])
        # search_1 matches by email and carries user_9 in the second file only via the shared resource id
        for _ in range(3):
            run_all(state, ctx)
        self.assertIn("search_1", state.identity.resource_ids)
        self.assertIn("user_9", state.identity.user_ids)
        self.assertIn("export_4", {s.resource_id for s in sightings(state)})

    def test_phone_and_hash_match(self):
        ds = self.dataset({"evidence/records/c.json": json.dumps({"captured_at": "2026-09-10T00:00:00Z", "source": "s",
            "collection": "customer_analytics_reports", "records": [
            {"resource_id": "analytics_1", "user_id": None, "email": None, "phone": "+34 600-000-001", "email_hash": None},
            {"resource_id": "analytics_2", "user_id": None, "email": None, "phone": None, "email_hash": HASH}]})})
        state, ctx = case(ds, phones=["+34 600 000 001"], email_hashes=[HASH])
        run_all(state, ctx)
        self.assertEqual({s.resource_id for s in sightings(state)}, {"analytics_1", "analytics_2"})

    def test_audit_cutoff_applies_to_files_and_records(self):
        ds = self.dataset({"evidence/records/late.json": json.dumps({"origin": "o", "records": [
            {"recorded_at": "2026-09-14T00:00:00Z", "system": "export_service", "resource_id": "export_7",
             "record_type": "USER_EXPORT", "result": "FOUND", "subject_reference": "a@x.com"},
            {"recorded_at": "2026-09-20T00:00:00Z", "system": "export_service", "resource_id": "export_8",
             "record_type": "USER_EXPORT", "result": "FOUND", "subject_reference": "a@x.com"}]})},
            captured={"evidence/records/bundle.json": "2026-09-10T00:00:00Z", "evidence/records/late.json": "2026-09-14T00:00:00Z"})
        state, ctx = case(ds, emails=["a@x.com"])
        run_all(state, ctx)
        seen = {s.resource_id for s in sightings(state)}
        self.assertIn("export_7", seen)
        self.assertNotIn("export_8", seen)       # recorded after audit_at
        ds2 = self.dataset({"evidence/records/late.json": json.dumps({"origin": "o", "records": [
            {"recorded_at": "2026-09-14T00:00:00Z", "system": "export_service", "resource_id": "export_7",
             "record_type": "USER_EXPORT", "result": "FOUND", "subject_reference": "a@x.com"}]})},
            captured="2026-09-16T00:00:00Z")      # whole file captured after audit_at
        state2, ctx2 = case(ds2, emails=["a@x.com"])
        run_all(state2, ctx2)
        self.assertEqual(sightings(state2), [])

    def test_absence_from_a_complete_listing_is_reported_for_linked_resources_only(self):
        ds = self.dataset()
        state, ctx = case(ds, emails=["a@x.com"], resource_ids=["account_7", "search_1", "export_3"])
        run_all(state, ctx)
        absent = {(s.resource_id, s.ref) for s in sightings(state) if s.presence == B.ABSENT}
        self.assertIn(("account_7", "evidence_01"), absent)         # customer_profiles lists only account_2
        self.assertNotIn("search_1", {r for r, _ in absent})        # listed
        self.assertNotIn("export_3", {r for r, _ in absent})        # no listing for the export store in this file

    def test_unreadable_files_are_reported_once_and_do_not_stop_others(self):
        ds = self.dataset({"evidence/records/broken.json": "{not json", "evidence/documents/a.pdf": "%PDF"})
        state, ctx = case(ds, emails=["a@x.com"])
        run_all(state, ctx)
        run_all(state, ctx)
        broken = [e for e in state.errors if "evidence_02" in e or "evidence_03" in e]
        self.assertEqual(len(broken), 2)
        self.assertIn("search_1", {s.resource_id for s in sightings(state)})

    def test_document_source_uses_the_registered_extractor(self):
        ds = self.dataset({"evidence/documents/a.pdf": "%PDF"})
        state, ctx = case(ds, emails=["a@x.com"])
        ctx.evidence.register_extractor(K.DOCUMENT, lambda raw, path: "Delivery note for support_9: ship to a@x.com")
        run_all(state, ctx)
        got = [s for s in sightings(state) if s.kind == K.DOCUMENT]
        self.assertEqual([(s.resource_id, s.ref) for s in got], [("support_9", "evidence_02")])

    def test_every_source_is_registered_once(self):
        names = [n for n, _ in gathering_tools()]
        self.assertEqual(names, ["gather_records", "gather_databases", "gather_logs", "gather_documents", "gather_activity"])
        self.assertEqual(len({s.name for s in SOURCES}), len(SOURCES))


class ActivityTest(unittest.TestCase):
    def acts(self):
        def a(i, when, event, target, rid, result, details):
            return Activity(f"activity_{i}", ts(when), event, "worker", target, rid, result, details)
        return (
            a(1, "2026-09-01T00:00:00Z", "LINK_RESOURCE_IDENTITY", "object_storage", "object_19", "SUCCESS",
              "Attachment catalog confirmed object_19 (x.pdf) belongs only to a@x.com and user_7; no other subject is linked."),
            a(2, "2026-09-02T00:00:00Z", "CHECK_RESTORE_ACCESS", "backup_service", "backup_3", "SUCCESS",
              "Restore-access check confirmed that archive backup_3 can still be restored."),
            a(3, "2026-09-02T00:00:00Z", "CHECK_RESTORE_ACCESS", "backup_service", "backup_4", "SUCCESS", "unrelated"),
            a(4, "2026-09-20T00:00:00Z", "LINK_RESOURCE_IDENTITY", "search_service", "search_8", "SUCCESS",
              "Data catalog linked search_8 (search_8) to a@x.com and user_7."),
        )

    def test_link_rows_extend_the_subject_and_claims_are_cited_without_proving_state(self):
        ds = build({}, activity=self.acts())
        state, ctx = case(ds, emails=["a@x.com"])
        gather = ACT.make_tool()
        gather(state, ctx)
        gather(state, ctx)
        self.assertEqual(state.identity.resource_ids, {"object_19"})
        self.assertEqual(state.identity.user_ids, {"user_7"})
        by = {s.ref: s for s in sightings(state)}
        self.assertEqual(set(by), {"activity_1"})                    # activity_4 is after audit_at
        self.assertEqual((by["activity_1"].presence, by["activity_1"].flag("ownership")), (B.UNKNOWN, "sole"))
        state.learn_identity(S.IdentityProfile(resource_ids=frozenset({"backup_3"})), "x")
        gather(state, ctx)
        by = {s.ref: s for s in sightings(state)}
        self.assertEqual(set(by), {"activity_1", "activity_2"})      # claim about a linked resource, not learned from
        self.assertNotIn("backup_4", state.identity.resource_ids)


if __name__ == "__main__":
    unittest.main()
