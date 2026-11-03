"""Reading structured records: shared by the JSON/TXT record source and the SQL source.

Two layouts reach the sources, whatever their envelope:

* data records (a profile, an index document, a connector, a backup entry, ...): flat or
  lightly nested objects whose field names follow the platform's conventions. `record_sighting`
  reads them the same way wherever they come from (JSON bundle, SQL row, service export).
* lookup results (`system | resource | record_type | result | subject`): a probe that answered
  FOUND, NOT_FOUND, IDENTIFIABLE, REDACTED, ANONYMIZED, ACTIVE, DISABLED or BLOCKED.
  `lookup_sighting` owns that vocabulary.

Only facts the record states are extracted. Which of them is a violation is decided later.
"""

from datetime import datetime
from typing import Dict, Iterable, List, Mapping, Optional, Tuple

from input_schema import EvidenceFile
from state import EvidenceKind
from tools.sources.base import (
    ABSENT, EMAIL, NAME, PHONE, PRESENT, RESOURCE_PREFIXES, Sighting, classify_value, is_resource_id,
    make_sighting, parse_bool, scan_text, system_for,
)

# deletion_rules data_category for every collection or table name the platform exports
COLLECTION_CATEGORY: Dict[str, str] = {
    "customer_profiles": "USER_PROFILE",
    "customer_profiles_primary": "USER_PROFILE",
    "customer_profiles_failover_replica": "USER_PROFILE",
    "customer_search_documents": "SEARCH_INDEX_ENTRY",
    "search_documents_primary": "SEARCH_INDEX_ENTRY",
    "customer_analytics_reports": "ANALYTICS_PROFILE",
    "customer_analytics_profiles": "ANALYTICS_PROFILE",
    "support_conversations": "SUPPORT_MESSAGE",
    "support_records": "SUPPORT_MESSAGE",
    "ticket_attachments": "SUPPORT_ATTACHMENT",
    "customer_export_jobs": "USER_EXPORT",
    "customer_exports": "USER_EXPORT",
    "connector_configurations": "DATA_FLOW",
    "connector_subscriptions": "DATA_FLOW",
    "backup_catalog": "BACKUP_ARCHIVE",
    "backup_restore_entries": "BACKUP_ARCHIVE",
    "security_audit_events": "SECURITY_AUDIT_LOG",
    "security_audit_records": "SECURITY_AUDIT_LOG",
    "deleted_customer_references": "ACCOUNT_TOMBSTONE",
    "retained_order_records": "LEGAL_HOLD_RECORD",
}

CATEGORY_SYSTEM: Dict[str, str] = {category: system for system, category in RESOURCE_PREFIXES.values()}
CATEGORY_SYSTEM["SUPPORT_ATTACHMENT"] = "support_platform"  # attachments live with their ticket
KNOWN_SYSTEMS = frozenset(CATEGORY_SYSTEM.values())

_NAME_KEYS = frozenset({"name", "full_name", "display_name", "requester_name"})
_TEXT_KEYS = frozenset({"message_text", "message_excerpt"})
_BOOL_FLAGS = {  # field -> flag name; every spelling of the same fact ends up under one flag
    "enabled": "enabled", "restore_allowed": "restore_allowed", "download_available": "available",
    "available": "available", "archive_present": "archive_present", "eligible": "eligible",
    "deletion_block": "deletion_block", "scheduler_registered": "scheduler_registered",
}
_TEXT_FLAGS = (
    "account_status", "last_delivery_status", "retention_until", "retained_until", "event_code", "event_name",
    "mode", "destination", "connector_name", "index_name", "retention_reason", "storage_class", "status_code",
    "decision", "last_run",
)
_REDACTED = "[REDACTED]"


def flatten(record: Mapping, prefix: str = "") -> Dict[str, object]:
    """Nested objects joined with dots; lists and anything else non-scalar are left out."""
    flat: Dict[str, object] = {}
    for key, value in record.items():
        name = f"{prefix}{key}"
        if isinstance(value, Mapping):
            flat.update(flatten(value, f"{name}."))
        elif not isinstance(value, (list, tuple)):
            flat[name] = value
    return flat


def record_sighting(
    item: EvidenceFile, kind: EvidenceKind, source: str, record: Mapping, *,
    category: str, system_id: str = "", store: str = "", role: str = "",
    observed_at: Optional[datetime] = None, presence: str = PRESENT,
    extra_identifiers: Iterable[Tuple[str, str]] = (),
) -> Optional[Sighting]:
    """A data record as a sighting; None when it carries no resource id."""
    flat = flatten(record)
    resource_id = str(flat.get("resource_id") or "").strip()
    if not resource_id:
        return None
    identifiers: List[Tuple[str, str]] = list(extra_identifiers)
    links: List[str] = []
    flags: Dict[str, str] = {}
    for key, value in flat.items():
        leaf = key.rsplit(".", 1)[-1]
        if leaf == "resource_id":
            continue
        if leaf in _NAME_KEYS and isinstance(value, str) and value.strip() and value.strip() != _REDACTED:
            identifiers.append((NAME, value.strip()))
        elif leaf in _TEXT_KEYS and isinstance(value, str):
            if value.strip() == _REDACTED:
                flags["treatment"] = "redacted"
            identifiers.extend(scan_text(value))
        elif leaf in _BOOL_FLAGS:
            flag = parse_bool(value)
            if flag is not None:
                flags[_BOOL_FLAGS[leaf]] = flag
        elif leaf in _TEXT_FLAGS and value is not None:
            flags[leaf] = str(value)
        elif isinstance(value, str) and is_resource_id(value):
            links.append(value)
        else:
            found = classify_value(value)
            if found:
                identifiers.append(found)
    category = category or ""
    return make_sighting(
        item, kind, source, resource_id,
        system_id=system_id if system_id in KNOWN_SYSTEMS else (system_for(resource_id) or CATEGORY_SYSTEM.get(category, "")),
        category=category, presence=presence, store=store, role=role, observed_at=observed_at,
        identifiers=identifiers, links=links, flags=flags.items(),
    )


# -- lookup results ---------------------------------------------------------------------------

_TREATMENTS = {"IDENTIFIABLE": "identifiable", "REDACTED": "redacted", "ANONYMIZED": "anonymized"}


def lookup_sighting(
    item: EvidenceFile, kind: EvidenceKind, source: str, *, resource_id: str, result: str,
    record_type: str = "", system_id: str = "", subject: object = None, observed_at: Optional[datetime] = None,
    store: str = "", role: str = "lookup",
) -> Optional[Sighting]:
    """A probe answer as a sighting. Unknown answers yield None rather than a guess."""
    result = (result or "").strip().upper()
    flags: Dict[str, str] = {}
    presence = PRESENT
    if result == "NOT_FOUND":
        presence = ABSENT
    elif result in _TREATMENTS:
        flags["treatment"] = _TREATMENTS[result]
    elif result == "FOUND":
        pass
    elif result in ("ACTIVE", "DISABLED", "BLOCKED"):
        if record_type == "BACKUP_ARCHIVE":
            flags["restore_allowed"] = "true" if result == "ACTIVE" else "false"
        elif record_type == "DATA_FLOW":
            flags["enabled"] = "true" if result == "ACTIVE" else "false"
        else:
            return None
    else:
        return None
    identifiers: List[Tuple[str, str]] = []
    found = classify_value(subject)
    if found:
        identifiers.append(found)
    return make_sighting(
        item, kind, source, resource_id, system_id=system_id if system_id in KNOWN_SYSTEMS else "",
        category=record_type, presence=presence, store=store, role=role, observed_at=observed_at,
        identifiers=identifiers, flags=flags.items(),
    )
