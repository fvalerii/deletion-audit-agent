"""Central output contract for the deletion-audit agent.

Every tool and agent must build its rows through this module. Nothing reaches
output.csv unless it passes validate_row / write_output. The vocabulary below
mirrors problem_statement.md "Allowed Operations"; do not add entries.
"""

import csv
import json
import os
import re
import tempfile
from typing import Callable, Iterable, Optional

COLUMNS = ("case_id", "deletion_status", "steps_json")

COMPLETE = "COMPLETE"
INCOMPLETE = "INCOMPLETE"
NOT_APPLICABLE = "NOT_APPLICABLE"
STATUSES = (COMPLETE, INCOMPLETE, NOT_APPLICABLE)

FINDING = "FINDING"
REMEDIATION = "REMEDIATION"
VERIFICATION = "VERIFICATION"
PHASES = (FINDING, REMEDIATION, VERIFICATION)

STEP_FIELDS = (
    "step_no",
    "phase",
    "system_id",
    "resource_id",
    "operation",
    "state",
    "evidence_id",
)

# Declaration order is the required operation order within a phase.
OPERATIONS = {
    "REPORT_REMAINING_RECORD": (FINDING, "PRESENT"),
    "REPORT_EXPOSED_PII": (FINDING, "PRESENT"),
    "REPORT_ACTIVE_DATA_FLOW": (FINDING, "ACTIVE"),
    "REPORT_RESTORE_RISK": (FINDING, "ACTIVE"),
    "DISABLE_DATA_FLOW": (REMEDIATION, "DISABLED"),
    "BLOCK_RESTORE": (REMEDIATION, "BLOCKED"),
    "DELETE_RECORD": (REMEDIATION, "ABSENT"),
    "REDACT_RECORD": (REMEDIATION, "REDACTED"),
    "ANONYMIZE_RECORD": (REMEDIATION, "ANONYMIZED"),
    "VERIFY_RECORD_ABSENT": (VERIFICATION, "ABSENT"),
    "VERIFY_RECORD_PRESENT": (VERIFICATION, "PRESENT"),
    "VERIFY_RECORD_REDACTED": (VERIFICATION, "REDACTED"),
    "VERIFY_RECORD_ANONYMIZED": (VERIFICATION, "ANONYMIZED"),
    "VERIFY_DATA_FLOW_DISABLED": (VERIFICATION, "DISABLED"),
    "VERIFY_RESTORE_BLOCKED": (VERIFICATION, "BLOCKED"),
}
OPERATION_ORDER = {op: i for i, op in enumerate(OPERATIONS)}
PHASE_ORDER = {p: i for i, p in enumerate(PHASES)}


class SchemaError(ValueError):
    """Raised when an output component violates the contract."""


def make_step(
    step_no: int,
    system_id: str,
    resource_id: str,
    operation: str,
    evidence_id: str = "",
) -> dict:
    """Build a step; phase and state are derived from the operation."""
    if operation not in OPERATIONS:
        raise SchemaError(f"unknown operation {operation!r}")
    phase, state = OPERATIONS[operation]
    return {
        "step_no": step_no,
        "phase": phase,
        "system_id": system_id,
        "resource_id": resource_id,
        "operation": operation,
        "state": state,
        "evidence_id": evidence_id,
    }


def validate_step(step: dict) -> None:
    if not isinstance(step, dict):
        raise SchemaError(f"step must be an object, got {type(step).__name__}")
    if set(step) != set(STEP_FIELDS):
        missing = sorted(set(STEP_FIELDS) - set(step))
        extra = sorted(set(step) - set(STEP_FIELDS))
        raise SchemaError(f"step fields mismatch: missing={missing} extra={extra}")
    if isinstance(step["step_no"], bool) or not isinstance(step["step_no"], int):
        raise SchemaError(f"step_no must be an int, got {step['step_no']!r}")
    for field in ("phase", "system_id", "resource_id", "operation", "state", "evidence_id"):
        if not isinstance(step[field], str):
            raise SchemaError(f"{field} must be a string, got {step[field]!r}")
    for field in ("system_id", "resource_id"):
        if not step[field]:
            raise SchemaError(f"{field} must not be empty")
    op = step["operation"]
    if op not in OPERATIONS:
        raise SchemaError(f"unknown operation {op!r}")
    phase, state = OPERATIONS[op]
    if step["phase"] != phase:
        raise SchemaError(f"{op} belongs to phase {phase}, got {step['phase']!r}")
    if step["state"] != state:
        raise SchemaError(f"{op} requires state {state}, got {step['state']!r}")


def _sort_key(step: dict):
    return (
        PHASE_ORDER[step["phase"]],
        OPERATION_ORDER[step["operation"]],
        step["system_id"],
        step["resource_id"],
    )


def sort_steps(steps: list) -> list:
    """Steps in the required order (phase, operation, system_id, resource_id), numbered from 1."""
    ordered = sorted(steps, key=_sort_key)
    return [{**step, "step_no": i} for i, step in enumerate(ordered, start=1)]


def validate_steps(
    status: str,
    steps: list,
    evidence_ok: Optional[Callable[[str], bool]] = None,
) -> None:
    """Validate a case's steps against its status.

    evidence_ok, when given, must return True for an evidence_id that exists
    and was captured at or before the case's audit_at; the caller binds it to
    the case. The schema itself never reads dataset files.
    """
    if status not in STATUSES:
        raise SchemaError(f"invalid deletion_status {status!r}")
    if not isinstance(steps, list):
        raise SchemaError("steps must be a list")

    if status == NOT_APPLICABLE:
        if steps:
            raise SchemaError("NOT_APPLICABLE requires steps_json = []")
        return
    if not steps:
        raise SchemaError(f"{status} requires at least one step")

    seen = set()
    prev_key = None
    for i, step in enumerate(steps, start=1):
        validate_step(step)
        if step["step_no"] != i:
            raise SchemaError(f"step_no must be {i}, got {step['step_no']}")
        key = _sort_key(step)
        if prev_key is not None and key < prev_key:
            raise SchemaError(
                f"step {i} out of order: phase, operation, system_id, resource_id "
                "must be non-decreasing"
            )
        prev_key = key
        ident = (step["operation"], step["system_id"], step["resource_id"])
        if ident in seen:
            raise SchemaError(f"step {i} duplicates {ident}")
        seen.add(ident)

    phases = {s["phase"] for s in steps}
    if status == COMPLETE:
        if phases != {VERIFICATION}:
            raise SchemaError("COMPLETE allows VERIFICATION steps only")
        for s in steps:
            if not s["evidence_id"]:
                raise SchemaError(f"step {s['step_no']}: COMPLETE verification must cite evidence")
    else:
        if phases != set(PHASES):
            raise SchemaError("INCOMPLETE requires FINDING, REMEDIATION and VERIFICATION steps")
        for s in steps:
            if s["phase"] == FINDING and not s["evidence_id"]:
                raise SchemaError(f"step {s['step_no']}: FINDING must cite evidence")
            if s["phase"] != FINDING and s["evidence_id"]:
                raise SchemaError(
                    f"step {s['step_no']}: {s['phase']} is future work, evidence_id must be empty"
                )

    if evidence_ok is not None:
        for s in steps:
            if s["evidence_id"] and not evidence_ok(s["evidence_id"]):
                raise SchemaError(
                    f"step {s['step_no']}: evidence {s['evidence_id']!r} unknown or after audit_at"
                )


FALLBACK_STATUS = COMPLETE


def fallback_row(case_id: str) -> tuple:
    """Placeholder row for an authorized request whose state the evidence cannot establish.

    The output needs one row per request. When no resource has an established state there is no
    evidence to cite, so the row is COMPLETE with an empty list (the status the comparable
    account-only cases have). It deliberately bypasses the step rules and may only be written
    through write_output(..., fallback_ids=...), which keeps it visible and countable.
    """
    if not isinstance(case_id, str) or not case_id:
        raise SchemaError("case_id must be a non-empty string")
    return (case_id, FALLBACK_STATUS, "[]")


def serialize_steps(steps: list) -> str:
    """Deterministic JSON: sorted keys, compact separators, array order kept."""
    return json.dumps(steps, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def validate_row(
    case_id: str,
    status: str,
    steps: list,
    evidence_ok: Optional[Callable[[str], bool]] = None,
) -> tuple:
    """Validate one case and return the (case_id, status, steps_json) row."""
    if not isinstance(case_id, str) or not case_id:
        raise SchemaError("case_id must be a non-empty string")
    try:
        validate_steps(status, steps, evidence_ok)
    except SchemaError as exc:
        raise SchemaError(f"{case_id}: {exc}") from None
    return (case_id, status, serialize_steps(steps))


def case_sort_key(case_id: str) -> tuple:
    """Natural order for case ids: digit runs compare as numbers, so case_33 comes before case_100.

    This is the order of dataset/deletion_requests.csv. The text and number parts always alternate,
    so keys of ids with the same pattern never compare a string with an int.
    """
    return tuple(int(p) if p.isdigit() else p for p in re.split(r"(\d+)", case_id))


def write_output(
    path: str,
    rows: Iterable[tuple],
    expected_case_ids: Iterable[str],
    fallback_ids: Iterable[str] = (),
) -> int:
    """Validate and write output.csv; nothing is written unless every row passes.

    rows are (case_id, status, steps_json) tuples as returned by validate_row. Rows named in
    fallback_ids must be exactly fallback_row(case_id); every other row is fully validated.
    Returns the number of data rows written.
    """
    rows = sorted(rows, key=lambda r: case_sort_key(r[0]))
    expected = sorted(set(expected_case_ids), key=case_sort_key)
    ids = [r[0] for r in rows]
    if len(ids) != len(set(ids)):
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        raise SchemaError(f"duplicate case_ids: {dupes[:5]}")
    if ids != expected:
        missing = sorted(set(expected) - set(ids))
        extra = sorted(set(ids) - set(expected))
        raise SchemaError(
            f"case_id mismatch: {len(missing)} missing {missing[:5]}, {len(extra)} extra {extra[:5]}"
        )

    # Re-validate the serialized form so hand-built rows cannot bypass the schema.
    fallback = set(fallback_ids)
    for case_id, status, steps_json in rows:
        if case_id in fallback:
            if (case_id, status, steps_json) != fallback_row(case_id):
                raise SchemaError(f"{case_id}: a fallback row must be COMPLETE with steps_json []")
            continue
        try:
            steps = json.loads(steps_json)
        except json.JSONDecodeError as exc:
            raise SchemaError(f"{case_id}: steps_json is not valid JSON: {exc}") from None
        validate_row(case_id, status, steps)

    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh, lineterminator="\n")
            writer.writerow(COLUMNS)
            writer.writerows(rows)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return len(rows)
