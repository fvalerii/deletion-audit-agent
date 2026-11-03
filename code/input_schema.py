"""Input contract and parsing for the participant-facing CSV files in dataset/.

Each loader checks the exact header, parses timestamps into timezone-aware
datetimes, rejects empty required fields and duplicate keys, and returns frozen
records. Failures raise InputError naming the file and line. Columns whose
vocabulary the problem statement does not fix (event types, rule actions,
field names) are kept as plain strings and not enumerated here.
"""

import csv
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Dict, List, Tuple

REPORTED_STATUSES = ("COMPLETE", "PARTIALLY_COMPLETE", "NOT_STARTED")

FILES = {
    "requests": "deletion_requests.csv",
    "identities": "user_identities.csv",
    "audit_log": "user_audit_log.csv",
    "activity": "system_activity.csv",
    "rules": "deletion_rules.csv",
    "evidence": "evidence_files.csv",
}


class InputError(ValueError):
    """Raised when an input file violates the expected contract."""


def parse_timestamp(value: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp such as 2026-07-16T08:00:00Z."""
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError(f"invalid timestamp {value!r}") from None
    if parsed.tzinfo is None:
        raise ValueError(f"timestamp {value!r} has no timezone")
    return parsed.astimezone(timezone.utc)


def normalize_email(value: str) -> str:
    """Canonical form for comparing request emails with identity values."""
    return value.strip().lower()


def available_at(moment: datetime, audit_at: datetime) -> bool:
    """True when information stamped `moment` may be used for a case audited at `audit_at`."""
    return moment <= audit_at


@dataclass(frozen=True)
class DeletionRequest:
    case_id: str
    email: str
    requested_at: datetime
    reported_status: str
    reported_at: datetime
    audit_at: datetime
    request_text: str


@dataclass(frozen=True)
class UserIdentity:
    user_id: str
    name: str
    email: str
    phone: str
    email_hash: str
    updated_at: datetime


@dataclass(frozen=True)
class AuditEvent:
    audit_id: str
    user_id: str
    event_time: datetime
    field_name: str
    old_value: str
    new_value: str


@dataclass(frozen=True)
class Activity:
    activity_id: str
    event_time: datetime
    event_type: str
    source_system: str
    target_system: str
    resource_id: str
    reported_result: str
    details: str


@dataclass(frozen=True)
class DeletionRule:
    rule_id: str
    data_category: str
    condition: str
    required_action: str


@dataclass(frozen=True)
class EvidenceFile:
    file_id: str
    file_path: str
    origin: str
    captured_at: datetime


# Per file: (record class, required non-empty columns, timestamp columns, key column, extra checks).
def _check_request(row: dict) -> None:
    if row["reported_status"] not in REPORTED_STATUSES:
        raise ValueError(f"reported_status {row['reported_status']!r} not in {REPORTED_STATUSES}")


_SPECS = {
    "requests": (
        DeletionRequest,
        ("case_id", "email", "requested_at", "reported_status", "reported_at", "audit_at", "request_text"),
        ("requested_at", "reported_at", "audit_at"),
        "case_id",
        _check_request,
    ),
    "identities": (
        UserIdentity,
        ("user_id", "name", "email", "phone", "email_hash", "updated_at"),
        ("updated_at",),
        "user_id",
        None,
    ),
    "audit_log": (
        AuditEvent,
        ("audit_id", "user_id", "event_time", "field_name", "old_value", "new_value"),
        ("event_time",),
        "audit_id",
        None,
    ),
    "activity": (
        Activity,
        ("activity_id", "event_time", "event_type", "source_system", "target_system", "resource_id",
         "reported_result", "details"),
        ("event_time",),
        "activity_id",
        None,
    ),
    "rules": (
        DeletionRule,
        ("rule_id", "data_category", "condition", "required_action"),
        (),
        "rule_id",
        None,
    ),
    "evidence": (
        EvidenceFile,
        ("file_id", "file_path", "origin", "captured_at"),
        ("captured_at",),
        "file_id",
        None,
    ),
}

# Columns allowed to be blank (an unset value is meaningful there, e.g. a first-time field).
_OPTIONAL = {
    "audit_log": {"old_value", "new_value"},
    "activity": {"resource_id", "reported_result", "details", "source_system", "target_system"},
    "identities": {"phone"},
}


def _load(kind: str, path: str) -> List:
    cls, columns, stamps, key, check = _SPECS[kind]
    optional = _OPTIONAL.get(kind, set())
    records, seen = [], set()
    try:
        fh = open(path, encoding="utf-8-sig", newline="")
    except OSError as exc:
        raise InputError(f"{path}: cannot open ({exc.strerror})") from None
    with fh:
        reader = csv.DictReader(fh)
        if tuple(reader.fieldnames or ()) != columns:
            raise InputError(f"{path}: header {tuple(reader.fieldnames or ())} != expected {columns}")
        for row in reader:
            line = reader.line_num
            try:
                if None in row or None in row.values():
                    raise ValueError("row has the wrong number of columns")
                for col in columns:
                    if col not in optional and not row[col].strip():
                        raise ValueError(f"{col} is empty")
                if check:
                    check(row)
                values = dict(row)
                for col in stamps:
                    values[col] = parse_timestamp(row[col])
                if row[key] in seen:
                    raise ValueError(f"duplicate {key} {row[key]!r}")
                seen.add(row[key])
                records.append(cls(**values))
            except ValueError as exc:
                raise InputError(f"{os.path.basename(path)} line {line}: {exc}") from None
    return records


def load_requests(path: str) -> List[DeletionRequest]:
    return _load("requests", path)


def load_identities(path: str) -> List[UserIdentity]:
    return _load("identities", path)


def load_audit_log(path: str) -> List[AuditEvent]:
    return _load("audit_log", path)


def load_activity(path: str) -> List[Activity]:
    return _load("activity", path)


def load_rules(path: str) -> List[DeletionRule]:
    return _load("rules", path)


def load_evidence_manifest(path: str) -> List[EvidenceFile]:
    return _load("evidence", path)


@dataclass(frozen=True)
class Dataset:
    root: str
    requests: Tuple[DeletionRequest, ...]
    identities: Tuple[UserIdentity, ...]
    audit_log: Tuple[AuditEvent, ...]
    activity: Tuple[Activity, ...]
    rules: Tuple[DeletionRule, ...]
    evidence: Tuple[EvidenceFile, ...]

    def evidence_path(self, item: EvidenceFile) -> str:
        """Absolute path of an evidence file; the manifest path is relative to the dataset root."""
        return os.path.join(self.root, item.file_path)

    def evidence_by_id(self) -> Dict[str, EvidenceFile]:
        return {e.file_id: e for e in self.evidence}

    def evidence_checker(self, audit_at: datetime) -> Callable[[str], bool]:
        """Build the `evidence_ok` callback for output_schema.validate_row.

        Accepts a file_id, activity_id or audit_id that exists and was
        created at or before `audit_at`.
        """
        times = {e.file_id: e.captured_at for e in self.evidence}
        times.update({a.activity_id: a.event_time for a in self.activity})
        times.update({a.audit_id: a.event_time for a in self.audit_log})
        return lambda ref: ref in times and available_at(times[ref], audit_at)


def load_dataset(root: str) -> Dataset:
    """Load every participant-facing CSV under `root` (the dataset/ directory)."""
    paths = {k: os.path.join(root, name) for k, name in FILES.items()}
    return Dataset(
        root=root,
        requests=tuple(load_requests(paths["requests"])),
        identities=tuple(load_identities(paths["identities"])),
        audit_log=tuple(load_audit_log(paths["audit_log"])),
        activity=tuple(load_activity(paths["activity"])),
        rules=tuple(load_rules(paths["rules"])),
        evidence=tuple(load_evidence_manifest(paths["evidence"])),
    )
