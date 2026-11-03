"""Source: service logs under evidence/logs.

The exports differ in envelope only (see logparse); inside, services write the same events.
The source keeps the events that state something about a resource and ignores operational
noise (retries, pool waits, lag, DNS refreshes, ...).

The subject of an operation is usually named only on the first line of its trace
(`*_started lookup_key=...`) while the result line carries the resource id. Lines are
therefore grouped by trace id, and each result inherits the identifiers of its whole trace.
Lines without a trace id stand alone. The lookup key of a trace is kept apart from the record's
contents (`Sighting.keys` vs `identifiers`): a 404 lookup echoes its key but exposes nothing.

Event vocabulary:

    profile_lookup_completed           account profile found (rows/http_status) or not
    index_query_completed              search index entry hit or miss
    analytics_profile_read(_completed) analytics profile and the identifiers it still carries
    analytics_identity_scan            analytics profile still holding a direct identifier
    connector_config_*, connector_heartbeat   data flow and whether it is enabled
    restore_policy_read_completed, restore_candidate_evaluated, restore_authorization_completed
                                       backup and whether it can be restored
    audit_record_read_completed        security audit record and its retention date
    support_ticket_read_completed, message_pii_scan, message_read, attachment_pii_scan
                                       support message / attachment and exposed contact details
    export_metadata_read_completed, export_download_check_completed   export and its availability
    contact_query_completed            legacy contact index row (secondary identifier) found or not
    contact_lookup_completed           marketing profile (email opt-in) found or not
    retained_order_loaded              record kept under a legal hold
    record_lookup                      generic lookup result (FOUND, NOT_FOUND, IDENTIFIABLE, ...)
"""

import os
from collections import defaultdict
from datetime import datetime
from typing import Callable, Dict, List, Optional, Tuple

from input_schema import EvidenceFile
from state import EvidenceAccess, EvidenceKind
from tools.sources.base import (
    ABSENT, NAME, PRESENT, Parsed, Sighting, Source, classify_value, make_sighting, parse_bool,
)
from tools.sources.catalog import lookup_sighting
from tools.sources.logparse import parse_line

# fields that only name what an operation was looked up by: they tie a result to a subject but a lookup
# echoes its key even when the record is gone, so they are never counted as contents of the record
_KEY_FIELDS = ("lookup_key", "match_key", "subject_key", "subject_ref", "scan_key", "owner_key", "correlation_key", "query")
# fields holding what the record itself contains
_CONTENT_FIELDS = (
    "customer_email", "email", "owner_email", "requester_email", "requester_phone", "phone", "customer_reference",
    "subject_reference", "matched_value", "email_hash",
)
_BOOL_FIELDS = ("enabled", "scheduler_registered", "restore_allowed", "archive_present", "eligible", "deletion_block",
                "available")
_TEXT_FIELDS = ("last_delivery_status", "connector_name", "retention_until", "event_code", "decision",
                "integrity_check", "reason", "access", "file", "detector", "last_run")

Fields = Dict[str, Optional[str]]
Verdict = Tuple[str, str, Dict[str, str]]  # category, presence, extra flags


def _not_found(f: Fields) -> bool:
    return f.get("rows") == "0" or f.get("http_status") == "404"


def _profile(f: Fields) -> Verdict:
    return "USER_PROFILE", ABSENT if _not_found(f) else PRESENT, {}


def _index(f: Fields) -> Verdict:
    miss = f.get("result") == "miss" or f.get("total_hits") == "0"
    return "SEARCH_INDEX_ENTRY", ABSENT if miss else PRESENT, {}


def _analytics(f: Fields) -> Verdict:
    flags: Dict[str, str] = {}
    carried = [f.get(k) for k in ("email", "phone", "email_hash", "customer_reference") if k in f]
    if f.get("direct_identifiers") == "0" or (carried and not any(carried)):
        flags["treatment"] = "anonymized"  # the event itself states no direct identifier remains
    return "ANALYTICS_PROFILE", PRESENT, flags


def _backup(f: Fields) -> Verdict:
    return "BACKUP_ARCHIVE", ABSENT if f.get("archive_present") == "false" else PRESENT, {}


def _audit(f: Fields) -> Verdict:
    return "SECURITY_AUDIT_LOG", ABSENT if f.get("rows") == "0" else PRESENT, {}


def _message(f: Fields) -> Verdict:
    flags = {"treatment": "redacted"} if (f.get("message_text") or "").strip() == "[REDACTED]" else {}
    return "SUPPORT_MESSAGE", PRESENT, flags


def _restore_candidate(f: Fields) -> Verdict:
    # eligible for restore and not blocked by a deletion marker means the archive can bring the data back
    can = f.get("eligible") == "true" and f.get("deletion_block") != "true"
    return "BACKUP_ARCHIVE", PRESENT, {"restore_allowed": "true" if can else "false"}


def _restore_decision(f: Fields) -> Verdict:
    decision = (f.get("decision") or "").lower()
    flags = {"restore_allowed": "false" if decision == "deny" else "true"} if decision in ("deny", "allow") else {}
    return "BACKUP_ARCHIVE", PRESENT, flags


def _contact_index(f: Fields) -> Verdict:
    # a legacy contact index row holds contact details of the subject (rule SECONDARY_IDENTIFIER)
    return "SECONDARY_IDENTIFIER", ABSENT if _not_found(f) else PRESENT, {}


def _marketing(f: Fields) -> Verdict:
    # analytics-side contact lookup carrying an email opt-in flag is the marketing profile
    return "MARKETING_PROFILE", ABSENT if _not_found(f) else PRESENT, {}


HANDLERS: Dict[str, Callable[[Fields], Verdict]] = {
    "profile_lookup_completed": _profile,
    "index_query_completed": _index,
    "analytics_profile_read": _analytics,
    "analytics_profile_read_completed": _analytics,
    "analytics_identity_scan": lambda f: ("ANALYTICS_PROFILE", PRESENT, {}),
    "connector_config_read_completed": lambda f: ("DATA_FLOW", PRESENT, {}),
    "connector_config_loaded": lambda f: ("DATA_FLOW", PRESENT, {}),
    "connector_heartbeat": lambda f: ("DATA_FLOW", PRESENT, {}),
    "restore_policy_read_completed": _backup,
    "restore_candidate_evaluated": _restore_candidate,
    "restore_authorization_completed": _restore_decision,
    "audit_record_read_completed": _audit,
    "support_ticket_read_completed": lambda f: ("SUPPORT_MESSAGE", PRESENT, {}),
    "message_pii_scan": lambda f: ("SUPPORT_MESSAGE", PRESENT, {}),
    "message_read": _message,
    "attachment_pii_scan": lambda f: ("SUPPORT_ATTACHMENT", PRESENT, {}),
    "export_metadata_read_completed": lambda f: ("USER_EXPORT", PRESENT, {}),
    "export_download_check_completed": lambda f: ("USER_EXPORT", PRESENT, {}),
    "contact_query_completed": _contact_index,
    "contact_lookup_completed": _marketing,
    "retained_order_loaded": lambda f: ("LEGAL_HOLD_RECORD", PRESENT, {}),
}


def _classified(f: Fields, names: Tuple[str, ...]) -> List[Tuple[str, str]]:
    found = []
    for key in names:
        got = classify_value(f.get(key))
        if got:
            found.append(got)
    return found


def _contents(f: Fields) -> List[Tuple[str, str]]:
    found = _classified(f, _CONTENT_FIELDS)
    if f.get("requester_name"):
        found.append((NAME, f["requester_name"]))
    return found


class LogSource(Source):
    name = "logs"
    kinds = (EvidenceKind.LOG,)

    def parse(self, evidence: EvidenceAccess, item: EvidenceFile) -> Parsed:
        store = os.path.basename(item.file_path)
        events: List[Tuple[datetime, Fields]] = []
        for line in evidence.read_text(item.file_id).splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                parsed = parse_line(line)
                if parsed:
                    events.append(parsed)

        trace_keys: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
        for _, f in events:
            if f.get("trace_id"):
                trace_keys[f["trace_id"]] += _classified(f, _KEY_FIELDS)

        sightings: List[Sighting] = []
        for when, f in events:
            event = f.get("event") or ""
            rid = f.get("resource_id")
            if not rid:
                continue
            if event == "record_lookup":
                s = lookup_sighting(
                    item, EvidenceKind.LOG, self.name, resource_id=rid, result=f.get("result") or "",
                    record_type=f.get("record_type") or "", system_id=f.get("system") or "",
                    subject=f.get("subject_reference"), observed_at=when, store=store,
                )
            elif event in HANDLERS:
                category, presence, flags = HANDLERS[event](f)
                flags = dict(flags)
                for k in _BOOL_FIELDS:
                    if (b := parse_bool(f.get(k))) is not None:
                        flags[k] = b
                for k in _TEXT_FIELDS:
                    if f.get(k):
                        flags[k] = f[k]
                keys = _classified(f, _KEY_FIELDS) + trace_keys.get(f.get("trace_id") or "", [])
                s = make_sighting(item, EvidenceKind.LOG, self.name, rid, category=category, presence=presence,
                                  store=store, role="log", observed_at=when, identifiers=_contents(f), keys=keys,
                                  flags=flags.items())
            else:
                continue
            if s:
                sightings.append(s)
        return Parsed(tuple(sightings))
