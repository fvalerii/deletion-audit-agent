"""Completion gate: when may a case be reported COMPLETE?

COMPLETE is a claim that every required treatment holds at audit_at. It needs evidence for every
resource the case covers, so anything the investigation could not settle blocks it. The gate is
deterministic and applies after the policy rules; no model output can lift a blocker, a model can
only add evidence that removes the cause (see tools/investigator.py).

Blockers:
    UNRESOLVED_STATE     a covered resource has only workflow claims, no evidence of its state
    UNCITED_STATE        a violation is known, but only from files that cannot be cited at audit_at
                         (a compliant state known only from such files is not a blocker)
    MISSING_RETAINED     a record policy requires to be kept is absent, unknown or unproven
    CONFLICT             observations of one resource disagree and nothing orders them
    GATHERING_FAILURE    a tool failed while reading evidence or resolving the identity
    EXHAUSTED_INVESTIGATION  the loop budget ran out before the evidence was settled

An account or analytics id that attribution could not assign is not a blocker: it is an unknown
identity, not unresolved evidence about a known record. It is reported in `state.notes` and counted
by the evaluation (see `open_slots`).
"""

from dataclasses import dataclass
from typing import List

from state import CaseState, Requirement
from tools.sources.base import UNKNOWN

UNRESOLVED_STATE = "UNRESOLVED_STATE"
UNCITED_STATE = "UNCITED_STATE"
MISSING_RETAINED = "MISSING_RETAINED"
CONFLICT = "CONFLICT"
GATHERING_FAILURE = "GATHERING_FAILURE"
EXHAUSTED_INVESTIGATION = "EXHAUSTED_INVESTIGATION"

# Errors the planner and the validator add because nothing could be planned; they are consequences, not causes.
_CONSEQUENCE_PREFIXES = ("PLANNING:", "VALIDATION:")


@dataclass(frozen=True)
class Blocker:
    kind: str
    resource_id: str = ""
    detail: str = ""

    def __str__(self) -> str:
        subject = f" {self.resource_id}" if self.resource_id else ""
        return f"{self.kind}{subject}: {self.detail}" if self.detail else f"{self.kind}{subject}"


def requirement_blocker(req: Requirement) -> str:
    """The blocker kind a single requirement raises, or "" when it is settled and citable."""
    if req.presence in ("", UNKNOWN):
        return MISSING_RETAINED if req.action == "RETAIN" else UNRESOLVED_STATE
    if req.action == "RETAIN" and req.presence != "PRESENT":
        return MISSING_RETAINED
    if not req.ref and req.violation:
        return UNCITED_STATE  # a proven violation that no citable file shows: COMPLETE is not an option
    return ""  # settled and compliant; if no file may be cited the step is simply left out of the plan


def blockers(state: CaseState) -> List[Blocker]:
    """Everything that stops this case from being reported COMPLETE (empty: the claim is supported)."""
    found: List[Blocker] = []
    for error in state.errors:
        if not error.startswith(_CONSEQUENCE_PREFIXES):
            found.append(Blocker(GATHERING_FAILURE, "", error))
    if state.loop_limit_hit:
        found.append(Blocker(EXHAUSTED_INVESTIGATION, "", f"{state.max_loops} loops used"))
    for req in state.requirements:
        kind = requirement_blocker(req)
        if kind:
            found.append(Blocker(kind, req.resource_id, f"{req.action} requirement, state {req.presence or 'unknown'}"))
    for res in state.resources:
        if res.conflict:
            found.append(Blocker(CONFLICT, res.resource_id, "observations disagree: " + ", ".join(res.conflict)))
    return found


def open_slots(state: CaseState) -> List[str]:
    """Slots (account, analytics) attribution left unassigned: reported, not blocking."""
    return [n for n in state.notes if n.startswith("ATTRIBUTION ")]
