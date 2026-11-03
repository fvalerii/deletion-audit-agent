"""Agent state for one deletion request, plus the evidence access tools share.

The orchestrator creates a CaseState from a DeletionRequest and moves it
forward through the workflow stages. Tools receive the state and a ToolContext
(dataset tables + time-boxed evidence access), record what they found as
Observations, and never see evidence stamped after the case's audit_at.
Results leave the state only through output_schema validation.
"""

import json
import os
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum, IntEnum
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Tuple

import output_schema as out
from input_schema import Dataset, DeletionRequest, EvidenceFile, normalize_email


class Stage(IntEnum):
    """Workflow order. A state may move forward (skipping is allowed), never back."""

    INTAKE = 0
    AUTHORIZATION = 1  # does request_text actually ask for deletion?
    IDENTITY_RESOLUTION = 2  # current + historical identifiers
    EVIDENCE_GATHERING = 3  # tools read logs, records, databases, documents, images
    STATE_RECONSTRUCTION = 4  # resource state at audit_at
    POLICY_APPLICATION = 5  # deletion_rules.csv per resource
    PLANNING = 6  # findings -> remediation -> verification
    VALIDATION = 7
    DONE = 8


class EvidenceKind(str, Enum):
    DATABASE = "DATABASE"  # .sql SQLite snapshots
    DOCUMENT = "DOCUMENT"  # .pdf
    IMAGE = "IMAGE"  # .png screenshots
    LOG = "LOG"  # .log
    RECORD = "RECORD"  # .json / .txt records
    ACTIVITY = "ACTIVITY"  # a system_activity.csv row
    AUDIT = "AUDIT"  # a user_audit_log.csv row


_FOLDER_KINDS = {
    "databases": EvidenceKind.DATABASE,
    "documents": EvidenceKind.DOCUMENT,
    "images": EvidenceKind.IMAGE,
    "logs": EvidenceKind.LOG,
    "records": EvidenceKind.RECORD,
}
_TEXT_KINDS = {EvidenceKind.DATABASE, EvidenceKind.LOG, EvidenceKind.RECORD}


class StateError(RuntimeError):
    """Raised on an invalid state transition or update."""


class LoopBudgetExhausted(StateError):
    """reopen() was refused because max_loops is used up; the caller should stop looping and decide."""


class EvidenceError(RuntimeError):
    """Raised when evidence is unknown, too new, unreadable, or needs a missing extractor."""


class EvidenceAccess:
    """Reads files under dataset/evidence/, restricted to one case's audit_at.

    Text-like evidence (logs, JSON/TXT records, SQL) is readable directly and
    SQL snapshots can be executed in memory. PDFs and images need an extractor
    (text extraction or OCR/vision) registered with register_extractor; until
    then extract_text raises EvidenceError and read_bytes still works.
    """

    def __init__(
        self,
        dataset: Dataset,
        audit_at: datetime,
        extractors: Optional[Dict[EvidenceKind, Callable[[bytes, str], str]]] = None,
        content_clock: bool = False,
    ):
        self._root = os.path.realpath(dataset.root)
        self._audit_at = audit_at
        # False (default): a file captured after audit_at cannot be read at all.
        # True: such a file may be read, because its records carry their own timestamps (snapshot captured_at,
        # log line time); the caller must then drop every record dated after audit_at (gathering does, centrally)
        # and may still not cite the file, which `citable` / `available` keep reporting by the manifest time.
        self.content_clock = content_clock
        self._files = dataset.evidence_by_id()
        self._extractors = dict(extractors or {})

    def register_extractor(self, kind: EvidenceKind, fn: Callable[[bytes, str], str]) -> None:
        """fn(raw_bytes, absolute_path) -> text, for DOCUMENT or IMAGE evidence."""
        self._extractors[kind] = fn

    def kind_of(self, item: EvidenceFile) -> EvidenceKind:
        folder = item.file_path.replace("\\", "/").split("/")
        # manifest paths look like evidence/<folder>/<name>
        for part in folder:
            if part in _FOLDER_KINDS:
                return _FOLDER_KINDS[part]
        raise EvidenceError(f"{item.file_id}: cannot classify {item.file_path!r}")

    def available(self, kind: Optional[EvidenceKind] = None) -> List[EvidenceFile]:
        """Manifest entries captured at or before audit_at, optionally of one kind, sorted by file_id."""
        items = [e for e in self._files.values() if e.captured_at <= self._audit_at]
        if kind is not None:
            items = [e for e in items if self.kind_of(e) == kind]
        return sorted(items, key=lambda e: e.file_id)

    def readable(self, kind: Optional[EvidenceKind] = None) -> List[EvidenceFile]:
        """Files whose content may be read: `available` by default, every file with content_clock."""
        if not self.content_clock:
            return self.available(kind)
        items = list(self._files.values())
        if kind is not None:
            items = [e for e in items if self.kind_of(e) == kind]
        return sorted(items, key=lambda e: e.file_id)

    def citable(self, file_id: str) -> bool:
        """True if the file was captured at or before audit_at, the only files a step may cite."""
        item = self._files.get(file_id)
        return item is not None and item.captured_at <= self._audit_at

    def get(self, file_id: str) -> EvidenceFile:
        item = self._files.get(file_id)
        if item is None:
            raise EvidenceError(f"unknown evidence {file_id!r}")
        if item.captured_at > self._audit_at and not self.content_clock:
            raise EvidenceError(f"{file_id} was captured after audit_at")
        return item

    def path(self, file_id: str) -> str:
        item = self.get(file_id)
        full = os.path.realpath(os.path.join(self._root, item.file_path))
        if os.path.commonpath([self._root, full]) != self._root:
            raise EvidenceError(f"{file_id}: path escapes the dataset directory")
        return full

    def read_bytes(self, file_id: str) -> bytes:
        try:
            with open(self.path(file_id), "rb") as fh:
                return fh.read()
        except OSError as exc:
            raise EvidenceError(f"{file_id}: cannot read ({exc.strerror})") from None

    def read_text(self, file_id: str) -> str:
        """Text of a log, record, or SQL file. Use extract_text for PDFs and images."""
        kind = self.kind_of(self.get(file_id))
        if kind not in _TEXT_KINDS:
            raise EvidenceError(f"{file_id} is {kind.value}; use extract_text")
        return self.read_bytes(file_id).decode("utf-8", errors="replace")

    def read_json(self, file_id: str) -> Any:
        try:
            return json.loads(self.read_text(file_id))
        except json.JSONDecodeError as exc:
            raise EvidenceError(f"{file_id}: invalid JSON ({exc})") from None

    def extract_text(self, file_id: str) -> str:
        """Text for any kind: direct for text-like files, via extractor for PDFs and images."""
        item = self.get(file_id)
        kind = self.kind_of(item)
        if kind in _TEXT_KINDS:
            return self.read_text(file_id)
        fn = self._extractors.get(kind)
        if fn is None:
            raise EvidenceError(f"{file_id}: no extractor registered for {kind.value}")
        return fn(self.read_bytes(file_id), self.path(file_id))

    def open_database(self, file_id: str) -> sqlite3.Connection:
        """Load a SQL snapshot into a fresh in-memory SQLite database (never touches disk)."""
        if self.kind_of(self.get(file_id)) != EvidenceKind.DATABASE:
            raise EvidenceError(f"{file_id} is not a database snapshot")
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        try:
            conn.executescript(self.read_text(file_id))
        except sqlite3.Error as exc:
            conn.close()
            raise EvidenceError(f"{file_id}: SQL snapshot failed to load ({exc})") from None
        return conn

    def query_database(self, file_id: str, sql: str, params: tuple = ()) -> List[dict]:
        conn = self.open_database(file_id)
        try:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        except sqlite3.Error as exc:
            raise EvidenceError(f"{file_id}: query failed ({exc})") from None
        finally:
            conn.close()


@dataclass
class IdentityProfile:
    """Every identifier known for the subject, current and historical, plus the resources linked to them."""

    user_ids: FrozenSet[str] = frozenset()
    emails: FrozenSet[str] = frozenset()  # normalized
    phones: FrozenSet[str] = frozenset()
    names: FrozenSet[str] = frozenset()
    email_hashes: FrozenSet[str] = frozenset()
    resource_ids: FrozenSet[str] = frozenset()  # resources grounded as the subject's (account_12, search_7, ...)

    def identifiers(self) -> FrozenSet[str]:
        return self.user_ids | self.emails | self.phones | self.names | self.email_hashes | self.resource_ids

    def matches(self, value: str) -> bool:
        return value in self.identifiers() or normalize_email(value) in self.emails

    def merged(self, other: "IdentityProfile") -> "IdentityProfile":
        return IdentityProfile(
            self.user_ids | other.user_ids,
            self.emails | other.emails,
            self.phones | other.phones,
            self.names | other.names,
            self.email_hashes | other.email_hashes,
            self.resource_ids | other.resource_ids,
        )


@dataclass(frozen=True)
class Observation:
    """One fact a tool extracted, tied to the evidence id that proves it."""

    ref: str  # file_id, activity_id, or audit_id
    kind: EvidenceKind
    tool: str
    fact: str
    data: Tuple[Tuple[str, str], ...] = ()  # sorted key/value pairs, hashable and deterministic


@dataclass(frozen=True)
class ToolCall:
    seq: int
    stage: Stage
    tool: str
    args: Tuple[Tuple[str, str], ...]
    ok: bool
    new_observations: int
    error: str = ""


@dataclass(frozen=True)
class Finding:
    """A policy violation or recreation risk, ready to become a FINDING step."""

    operation: str  # one of the FINDING operations in output_schema
    system_id: str
    resource_id: str
    evidence_id: str


@dataclass(frozen=True)
class ResourceState:
    """What the evidence establishes about one resource at audit_at (output of STATE_RECONSTRUCTION)."""

    system_id: str
    resource_id: str
    category: str
    presence: str  # PRESENT | ABSENT | UNKNOWN
    ref: str  # evidence id proving `presence` ("" when UNKNOWN)
    exposed: FrozenSet[str] = frozenset()  # direct identifier kinds still on the record
    attributable: bool = False  # still linkable to a user (any identifier, user_id included)
    flags: Tuple[Tuple[str, str], ...] = ()  # latest stated enabled / restore_allowed / treatment / ...
    copies: Tuple[Tuple[str, str, str], ...] = ()  # (copy, presence, ref) for the latest sighting of each copy
    inferred: bool = False  # presence rests only on absence from a store listing, never on a record naming the resource
    conflict: Tuple[str, ...] = ()  # evidence ids whose newest sightings of one copy disagree on presence (same instant)

    def flag(self, name: str, default: str = "") -> str:
        return dict(self.flags).get(name, default)


@dataclass(frozen=True)
class Requirement:
    """What policy requires of one resource and whether it currently complies (POLICY_APPLICATION)."""

    system_id: str
    resource_id: str
    category: str
    rule_id: str  # deletion_rules.csv rule, or "" for requirements outside the table (data flows)
    action: str  # DELETE | REDACT | ANONYMIZE | RETAIN | DISABLE | BLOCK
    verify: str  # the VERIFICATION operation that proves the final state
    remediate: str  # the REMEDIATION operation, or "" when nothing can/needs to be done
    violation: str  # the FINDING operation, or "" when the resource complies
    ref: str  # evidence id supporting the current state (cited by findings and by COMPLETE verifications)
    reason: str = ""
    presence: str = ""  # PRESENT | ABSENT | UNKNOWN as used for this requirement


@dataclass
class CaseState:
    request: DeletionRequest
    stage: Stage = Stage.INTAKE
    authorized: Optional[bool] = None
    authorization_reason: str = ""
    identity: IdentityProfile = field(default_factory=IdentityProfile)
    observations: List[Observation] = field(default_factory=list)
    findings: List[Finding] = field(default_factory=list)
    tool_calls: List[ToolCall] = field(default_factory=list)
    status: Optional[str] = None
    steps: Optional[List[dict]] = None
    scanned: FrozenSet[str] = frozenset()  # identifiers already searched across all evidence
    loops: int = 0
    max_loops: int = 5
    history: List[Tuple[Stage, Stage, str]] = field(default_factory=list)  # (from, to, reason) loop-backs
    loop_limit_hit: bool = False  # budget ran out; the case is decided with what was gathered
    errors: List[str] = field(default_factory=list)  # tool or validation failures, kept for review
    security_flags: List[str] = field(default_factory=list)  # suspected prompt injection etc. in untrusted text
    proposal: Optional[Tuple[str, List[dict]]] = None  # planner output awaiting VALIDATION
    resources: List[ResourceState] = field(default_factory=list)  # STATE_RECONSTRUCTION output
    requirements: List[Requirement] = field(default_factory=list)  # POLICY_APPLICATION output
    notes: List[str] = field(default_factory=list)  # decisions worth explaining (e.g. an unresolved attribution)

    @property
    def audit_at(self) -> datetime:
        return self.request.audit_at

    def advance(self, stage: Stage) -> None:
        """Normal forward movement. Going back requires reopen() so it is recorded and bounded."""
        if stage < self.stage:
            raise StateError(f"cannot move back from {self.stage.name} to {stage.name}; use reopen()")
        self.stage = stage

    def reopen(self, stage: Stage, reason: str) -> None:
        """Loop back (e.g. a newly found identifier needs another evidence sweep).

        Bounded by max_loops so a bad tool cannot loop forever. Anything derived
        from the later stages (status, steps) is discarded; observations and
        findings stay because each one is tied to evidence that is still valid.
        """
        if stage >= self.stage:
            raise StateError(f"reopen must go back, not from {self.stage.name} to {stage.name}")
        if self.loops >= self.max_loops:
            raise LoopBudgetExhausted(f"loop budget of {self.max_loops} exhausted: {reason}")
        self.loops += 1
        self.history.append((self.stage, stage, reason))
        self.stage = stage
        self.status, self.steps, self.proposal = None, None, None

    def learn_identity(self, found: IdentityProfile, ref: str) -> IdentityProfile:
        """Merge identifiers discovered anywhere (audit log, a record, a document) into the profile.

        Returns only the genuinely new ones. If any are new and the case is already
        past EVIDENCE_GATHERING, it reopens at EVIDENCE_GATHERING so they get searched.
        """
        merged = self.identity.merged(found)
        new = IdentityProfile(
            found.user_ids - self.identity.user_ids,
            found.emails - self.identity.emails,
            found.phones - self.identity.phones,
            found.names - self.identity.names,
            found.email_hashes - self.identity.email_hashes,
            found.resource_ids - self.identity.resource_ids,
        )
        if not new.identifiers():
            return new
        self.identity = merged
        if self.stage > Stage.EVIDENCE_GATHERING:
            try:
                self.reopen(Stage.EVIDENCE_GATHERING, f"new identifiers from {ref}")
            except LoopBudgetExhausted:
                # Stop and decide with what has been gathered instead of failing the case.
                self.loop_limit_hit = True
        return new

    def pending_identifiers(self) -> FrozenSet[str]:
        """Known identifiers no sweep has searched with yet; empty means the search has converged."""
        return self.identity.identifiers() - self.scanned

    def mark_scanned(self, identifiers: FrozenSet[str]) -> None:
        self.scanned = self.scanned | identifiers

    def set_authorization(self, authorized: bool, reason: str) -> None:
        self.authorized = authorized
        self.authorization_reason = reason

    def add_observation(self, obs: Observation) -> bool:
        """Record an observation; returns False if an identical one is already held."""
        if obs in self.observations:
            return False
        self.observations.append(obs)
        return True

    def observations_for(self, kind: Optional[EvidenceKind] = None) -> List[Observation]:
        return [o for o in self.observations if kind is None or o.kind == kind]

    def add_finding(self, finding: Finding, evidence_ok: Callable[[str], bool]) -> bool:
        """Record a finding after checking its operation and that its evidence is usable at audit_at."""
        spec = out.OPERATIONS.get(finding.operation)
        if spec is None or spec[0] != out.FINDING:
            raise StateError(f"{finding.operation!r} is not a FINDING operation")
        if not finding.evidence_id or not evidence_ok(finding.evidence_id):
            raise StateError(f"finding evidence {finding.evidence_id!r} unknown or after audit_at")
        if finding in self.findings:
            return False
        self.findings.append(finding)
        return True

    def propose(self, status: str, steps: List[dict]) -> None:
        """Planner output. Nothing is final until the VALIDATION stage passes it to set_result."""
        self.proposal = (status, steps)

    def set_result(
        self,
        status: str,
        steps: List[dict],
        evidence_ok: Optional[Callable[[str], bool]] = None,
    ) -> tuple:
        """Validate with output_schema and store the outcome. Returns the output row."""
        row = out.validate_row(self.request.case_id, status, steps, evidence_ok)
        self.status, self.steps = status, steps
        self.advance(Stage.DONE)
        return row

    def trace(self) -> dict:
        """JSON-safe summary for debugging or the evaluation report."""
        return {
            "case_id": self.request.case_id,
            "stage": self.stage.name,
            "loop_limit_hit": self.loop_limit_hit,
            "errors": list(self.errors),
            "notes": list(self.notes),
            "security_flags": list(self.security_flags),
            "loops": [{"from": a.name, "to": b.name, "reason": r} for a, b, r in self.history],
            "authorized": self.authorized,
            "status": self.status,
            "tool_calls": [
                {"seq": c.seq, "stage": c.stage.name, "tool": c.tool, "args": dict(c.args),
                 "ok": c.ok, "new_observations": c.new_observations, "error": c.error}
                for c in self.tool_calls
            ],
            "resources": len(self.resources),
            "requirements": len(self.requirements),
            "observations": len(self.observations),
            "findings": len(self.findings),
        }


@dataclass
class ToolContext:
    """What every tool gets: the dataset tables and evidence access bound to the case."""

    dataset: Dataset
    evidence: EvidenceAccess
    evidence_ok: Callable[[str], bool]

    @classmethod
    def for_case(cls, dataset: Dataset, request: DeletionRequest, extractors=None,
                 content_clock: bool = False) -> "ToolContext":
        return cls(
            dataset=dataset,
            evidence=EvidenceAccess(dataset, request.audit_at, extractors, content_clock),
            evidence_ok=dataset.evidence_checker(request.audit_at),
        )

    def run(self, state: CaseState, tool: str, fn: Callable[..., Any], **args: Any) -> Any:
        """Call fn(state, ctx, **args) and log it in state.tool_calls, even on failure."""
        before = len(state.observations)
        key = tuple(sorted((k, str(v)) for k, v in args.items()))
        seq = len(state.tool_calls) + 1
        try:
            result = fn(state, self, **args)
        except Exception as exc:
            state.tool_calls.append(
                ToolCall(seq, state.stage, tool, key, False, len(state.observations) - before, str(exc))
            )
            raise
        state.tool_calls.append(
            ToolCall(seq, state.stage, tool, key, True, len(state.observations) - before)
        )
        return result


def new_case(dataset: Dataset, request: DeletionRequest, extractors=None,
             content_clock: bool = False) -> Tuple[CaseState, ToolContext]:
    """Start a case at INTAKE with its time-boxed tool context (extractors: {EvidenceKind: fn(raw, path) -> text})."""
    return CaseState(request=request), ToolContext.for_case(dataset, request, extractors, content_clock)
