"""Source: SQLite-compatible SQL snapshots under evidence/databases.

A snapshot is executed in memory (never touching disk) and every table is read as a complete
listing of its store. Two table shapes occur:

* typed tables (`customer_profiles`, `support_records`, `connector_subscriptions`, ...): one table
  per data category, columns named by the platform's conventions;
* envelope tables (`customer_data_primary`, `customer_data_read_replica`,
  `customer_data_replica_ap_south`, ...): `(resource_id, origin_system, collection_name, record_json)`
  holding records of many systems. A primary and its replicas live side by side in one file, so
  replication drift shows up as the same resource listed in a replica and missing from the primary.

Each table is its own store with a role (`primary`, `read_replica`, ...), because whether a copy is
a problem depends on which store holds it. For envelope tables the set of (system, collection)
pairs is taken from the whole file, so a store that has no row for a pair other stores have is
correctly reported as lacking it.
"""

import json
import sqlite3
from typing import Dict, List, Set, Tuple

from input_schema import EvidenceFile
from state import EvidenceAccess, EvidenceError, EvidenceKind
from tools.sources.base import Listing, Parsed, Sighting, Source
from tools.sources.catalog import CATEGORY_SYSTEM, COLLECTION_CATEGORY, KNOWN_SYSTEMS, record_sighting

_ENVELOPE_COLUMNS = {"resource_id", "origin_system", "collection_name", "record_json"}
_STRIP_PREFIXES = ("customer_data_", "customer_profiles_", "search_documents_")


def store_role(table: str) -> str:
    """primary | failover_replica | read_replica | replica_ap_south | reporting_replica ..."""
    if "replica" not in table:
        return "primary"
    for prefix in _STRIP_PREFIXES:
        if table.startswith(prefix):
            return table[len(prefix):]
    return table


class DatabaseSource(Source):
    name = "databases"
    kinds = (EvidenceKind.DATABASE,)

    def parse(self, evidence: EvidenceAccess, item: EvidenceFile) -> Parsed:
        conn = evidence.open_database(item.file_id)
        try:
            tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            columns = {t: [c[1] for c in conn.execute(f'PRAGMA table_info("{t}")')] for t in tables}
            envelopes = [t for t in tables if _ENVELOPE_COLUMNS <= set(columns[t])]
            pairs: Set[Tuple[str, str]] = set()
            rows: Dict[str, List[sqlite3.Row]] = {}
            for t in envelopes:
                rows[t] = conn.execute(f'SELECT * FROM "{t}" ORDER BY resource_id').fetchall()
                pairs.update((r["origin_system"], r["collection_name"]) for r in rows[t])

            sightings: List[Sighting] = []
            listings: List[Listing] = []
            for t in envelopes:
                s, l = self._envelope(item, t, rows[t], pairs)
                sightings += s
                listings += l
            for t in tables:
                if t in envelopes or t not in COLLECTION_CATEGORY:
                    continue  # snapshot_scope and other bookkeeping tables carry no records
                s, l = self._typed(item, conn, t)
                sightings += s
                listings += l
        except sqlite3.Error as exc:
            raise EvidenceError(f"{item.file_id}: SQL read failed ({exc})") from None
        finally:
            conn.close()
        return Parsed(tuple(sightings), tuple(listings))

    def _envelope(self, item, table, rows, pairs):
        role = store_role(table)
        sightings: List[Sighting] = []
        members: Dict[Tuple[str, str], Set[str]] = {pair: set() for pair in pairs}
        for row in rows:
            try:
                record = json.loads(row["record_json"])
            except (TypeError, json.JSONDecodeError):
                continue
            record.setdefault("resource_id", row["resource_id"])
            category = COLLECTION_CATEGORY.get(row["collection_name"], "")
            s = record_sighting(item, EvidenceKind.DATABASE, self.name, record, category=category,
                                system_id=row["origin_system"], store=table, role=role)
            if s:
                sightings.append(s)
                members[(row["origin_system"], row["collection_name"])].add(s.resource_id)
        listings = [
            Listing(item.file_id, EvidenceKind.DATABASE, self.name, system if system in KNOWN_SYSTEMS else
                    CATEGORY_SYSTEM.get(COLLECTION_CATEGORY.get(coll, ""), ""),
                    frozenset({COLLECTION_CATEGORY[coll]}), table, role, item.captured_at, frozenset(ids))
            for (system, coll), ids in sorted(members.items()) if coll in COLLECTION_CATEGORY
        ]
        return sightings, listings

    def _typed(self, item, conn, table):
        category = COLLECTION_CATEGORY[table]
        role = store_role(table)
        sightings: List[Sighting] = []
        for row in conn.execute(f'SELECT * FROM "{table}" ORDER BY resource_id'):
            s = record_sighting(item, EvidenceKind.DATABASE, self.name, dict(row), category=category,
                                system_id=CATEGORY_SYSTEM.get(category, ""), store=table, role=role)
            if s:
                sightings.append(s)
        listing = Listing(item.file_id, EvidenceKind.DATABASE, self.name, CATEGORY_SYSTEM.get(category, ""),
                          frozenset({category}), table, role, item.captured_at,
                          frozenset(s.resource_id for s in sightings))
        return sightings, [listing]
