"""Source: JSON and TXT records under evidence/records.

Layouts, recognised by structure rather than file name:

* snapshot bundle     {"snapshots": [{"data_store", "collection", "captured_at", "records": [...]}]}
* collection export   {"collection", "source", "captured_at", "records": [...]}
* service export      {"service_exports": {service: {list: [...]}}}: probes of single resources
* lookup list         {"origin", "records": [{system, resource_id, record_type, result, subject_reference}]}
* shift handover TXT  "- TS | system | resource | TYPE | RESULT | subject" lines

Bundles and collection exports enumerate a whole collection, so they also yield `Listing`s:
a resource missing from one is absent at that snapshot. Service exports and lookups only say
something about the resources they mention.

An unrecognised layout raises, which the gathering tool records as a source error instead of
silently reading nothing.
"""

import json
import re
from datetime import datetime
from typing import List, Optional

from input_schema import EvidenceFile, parse_timestamp
from state import EvidenceAccess, EvidenceKind
from tools.sources.base import ABSENT, Listing, Parsed, Sighting, Source, classify_value
from tools.sources.catalog import (
    CATEGORY_SYSTEM, COLLECTION_CATEGORY, KNOWN_SYSTEMS, lookup_sighting, record_sighting,
)

_SERVICE_LISTS = {  # service export list name -> collection naming the category
    "profile_lookups": "customer_profiles",
    "profiles": "customer_analytics_reports",
    "restore_entries": "backup_catalog",
    "exports": "customer_export_jobs",
    "connectors": "connector_configurations",
    "index_queries": "customer_search_documents",
    "audit_records": "security_audit_events",
    "tickets": "support_conversations",
}
_HANDOVER_LINE = re.compile(
    r"^-\s*(\d{4}-\d\d-\d\dT[\d:]+Z)\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*(.+?)\s*$"
)


def _when(value: object, default: datetime) -> datetime:
    try:
        return parse_timestamp(str(value)) if value else default
    except Exception:
        return default


class RecordSource(Source):
    name = "records"
    kinds = (EvidenceKind.RECORD,)

    def parse(self, evidence: EvidenceAccess, item: EvidenceFile) -> Parsed:
        text = evidence.read_text(item.file_id)
        if item.file_path.lower().endswith(".txt"):
            return self._handover(item, text)
        doc = json.loads(text)
        if not isinstance(doc, dict):
            raise ValueError("JSON record is not an object")
        if "snapshots" in doc:
            return self._bundle(item, doc)
        if "service_exports" in doc:
            return self._service_export(item, doc)
        if "collection" in doc and isinstance(doc.get("records"), list):
            return self._collection(item, doc["collection"], str(doc.get("source", "")), doc, doc["records"])
        if isinstance(doc.get("records"), list):
            return self._lookups(item, doc)
        raise ValueError("unrecognised record layout")

    # -- layouts ------------------------------------------------------------------------------

    def _bundle(self, item: EvidenceFile, doc: dict) -> Parsed:
        sightings: List[Sighting] = []
        listings: List[Listing] = []
        for snap in doc["snapshots"]:
            part = self._collection(item, snap["collection"], snap.get("data_store", ""), snap, snap["records"])
            sightings += part.sightings
            listings += part.listings
        return Parsed(tuple(sightings), tuple(listings))

    def _collection(self, item: EvidenceFile, collection: str, system: str, meta: dict, records: list) -> Parsed:
        when = _when(meta.get("captured_at") or meta.get("exported_at"), item.captured_at)
        category = COLLECTION_CATEGORY.get(collection, "")
        sightings: List[Sighting] = []
        members = set()
        for rec in records:
            if "record_type" in rec and "result" in rec:  # operational history: lookup answers, not data records
                s = lookup_sighting(
                    item, EvidenceKind.RECORD, self.name, resource_id=str(rec.get("resource_id") or ""),
                    result=str(rec["result"]), record_type=str(rec["record_type"]), system_id=str(rec.get("system") or ""),
                    subject=rec.get("lookup_value"), observed_at=_when(rec.get("recorded_at"), when),
                    store=collection,
                )
            else:
                s = record_sighting(item, EvidenceKind.RECORD, self.name, rec, category=category, system_id=system,
                                    store=collection, role="snapshot", observed_at=when)
                if s:
                    members.add(s.resource_id)
            if s:
                sightings.append(s)
        listings = []
        if category:
            home = system if system in KNOWN_SYSTEMS else CATEGORY_SYSTEM.get(category, "")
            listings.append(Listing(item.file_id, EvidenceKind.RECORD, self.name, home, frozenset({category}),
                                    collection, "snapshot", when, frozenset(members)))
        return Parsed(tuple(sightings), tuple(listings))

    def _service_export(self, item: EvidenceFile, doc: dict) -> Parsed:
        sightings: List[Sighting] = []
        for service, lists in doc["service_exports"].items():
            for list_name, entries in lists.items():
                collection = _SERVICE_LISTS.get(list_name)
                if collection is None:
                    continue
                for entry in entries:
                    sightings += self._probe(item, service, list_name, collection, entry)
        return Parsed(tuple(sightings))

    def _probe(self, item: EvidenceFile, service: str, list_name: str, collection: str, entry: dict) -> List[Sighting]:
        category = COLLECTION_CATEGORY[collection]
        when = _when(entry.get("observed_at"), item.captured_at)
        rid = str(entry.get("resource_id") or "")
        store = f"{service}.{list_name}"
        if list_name == "profile_lookups":
            profile = entry.get("profile")
            rec = {"resource_id": rid, **(profile or {})}
            gone = entry.get("status_code") == 404 or profile is None
            s = record_sighting(item, EvidenceKind.RECORD, self.name, rec, category=category, system_id=service,
                                store=store, role="probe", observed_at=when, presence=ABSENT if gone else "PRESENT")
            return [s] if s else []
        if list_name == "index_queries":
            hits = (entry.get("hits") or {})
            out: List[Sighting] = []
            for doc in hits.get("documents") or []:
                s = record_sighting(item, EvidenceKind.RECORD, self.name, doc, category=category, system_id=service,
                                    store=store, role="probe", observed_at=when)
                if s:
                    out.append(s)
            if not out and hits.get("total", 0) == 0:  # the query found nothing: the entry it probed is gone
                query = classify_value(entry.get("query"))
                s = record_sighting(item, EvidenceKind.RECORD, self.name, {"resource_id": rid}, category=category,
                                    system_id=service, store=store, role="probe", observed_at=when,
                                    presence=ABSENT, extra_identifiers=[query] if query else [])
                if s:
                    out.append(s)
            return out
        s = record_sighting(item, EvidenceKind.RECORD, self.name, entry, category=category, system_id=service,
                            store=store, role="probe", observed_at=when)
        return [s] if s else []

    def _lookups(self, item: EvidenceFile, doc: dict) -> Parsed:
        out = []
        for rec in doc["records"]:
            s = lookup_sighting(
                item, EvidenceKind.RECORD, self.name, resource_id=str(rec.get("resource_id") or ""),
                result=str(rec.get("result") or ""), record_type=str(rec.get("record_type") or ""),
                system_id=str(rec.get("system") or ""), subject=rec.get("subject_reference"),
                observed_at=_when(rec.get("recorded_at"), item.captured_at), store=str(doc.get("origin", "")),
            )
            if s:
                out.append(s)
        return Parsed(tuple(out))

    def _handover(self, item: EvidenceFile, text: str) -> Parsed:
        out = []
        for line in text.splitlines():
            m = _HANDOVER_LINE.match(line.strip())
            if not m:
                continue
            when, system, rid, rtype, result, subject = m.groups()
            s = lookup_sighting(item, EvidenceKind.RECORD, self.name, resource_id=rid, result=result,
                                record_type=rtype, system_id=system, subject=subject,
                                observed_at=_when(when, item.captured_at), store="handover")
            if s:
                out.append(s)
        if not out:
            raise ValueError("no handover lines recognised")
        return Parsed(tuple(out))
