"""PLANNING tool: turn the policy requirements into the case's status and ordered steps.

* INCOMPLETE when any requirement is violated: one FINDING per violation citing the evidence of
  the state that proves it, one REMEDIATION per violation, and a VERIFICATION for every resource
  the policy covers (the violated ones after remediation, the compliant ones as a check that they
  stay compliant). Remediation and verification are future work, so they cite nothing.
* COMPLETE only when nothing is violated *and* the completion gate (tools/gate.py) finds no
  blocker: VERIFICATION steps only, each citing the evidence that proves the compliant state.
* A case the gate refuses, or whose state could not be established at all, is still answered
  with a schema-valid INCOMPLETE row: a FINDING for every blocked resource that cites the best
  workflow claim about it (an activity event), then its remediation and verification. The claim
  is not proof that the record exists; the plan says "deletion is not demonstrated" and the case
  carries a GATE note naming every blocker. Without any citable claim there is nothing a valid row
  could say, so the case stays unresolved and the run refuses to write (never a placeholder).

Ordering follows output_schema.sort_steps (phase, operation, system_id, resource_id), which already
puts DISABLE_DATA_FLOW and BLOCK_RESTORE ahead of record changes. The orchestrator's VALIDATION stage
checks every proposal, including these, against output_schema.
"""

from typing import Dict, List, Optional, Sequence

import output_schema as out
from state import CaseState, EvidenceKind, Requirement, ToolContext
from tools import gate
from tools.policy import ACTION_STEPS, ANONYMIZE, BLOCK, DELETE, DISABLE, REDACT
from tools.sources.base import ABSENT, PRESENT, Sighting

_PRESENCE_NEEDED = {  # which state of the record lets a requirement be planned
    DELETE: (PRESENT, ABSENT),
}

_CLAIM_FINDING = {  # action -> the finding that says "this treatment is not demonstrated"
    DELETE: "REPORT_REMAINING_RECORD",
    REDACT: "REPORT_EXPOSED_PII",
    ANONYMIZE: "REPORT_EXPOSED_PII",
    DISABLE: "REPORT_ACTIVE_DATA_FLOW",
    BLOCK: "REPORT_RESTORE_RISK",
}


def plannable(req: Requirement, presence: str) -> bool:
    return presence in _PRESENCE_NEEDED.get(req.action, (PRESENT,))


def build_steps(requirements: List[Requirement], blockers: Sequence[gate.Blocker] = (),
                claims: Optional[Dict[str, str]] = None) -> Optional[tuple]:
    """(status, steps) for the requirements, or None when no valid row can be formed.

    A finding must cite evidence captured by audit_at, so a violation proven only by later-captured files
    (r.ref == "") is neither reported from that file nor remediated from it. In a COMPLETE plan every
    verification cites evidence. In an INCOMPLETE plan verification is future work and stays uncited.
    `blockers` (from the gate) forbid COMPLETE; `claims` maps a resource id to the activity event that
    claims something about it, the only citation available for a resource whose state is not established.
    """
    claims = claims or {}
    plannable_reqs = [r for r in requirements if plannable(r, r.presence)]
    bad = [r for r in plannable_reqs if r.violation and r.ref]
    steps = []
    if bad:
        status, use = out.INCOMPLETE, plannable_reqs
        for r in bad:
            steps.append(out.make_step(0, r.system_id, r.resource_id, r.violation, r.ref))
            steps.append(out.make_step(0, r.system_id, r.resource_id, r.remediate))
    elif blockers:
        status = out.INCOMPLETE
        blocked = [r for r in requirements if gate.requirement_blocker(r) and r.action in _CLAIM_FINDING
                   and claims.get(r.resource_id)]
        if not blocked:
            return None  # nothing citable to put in a valid INCOMPLETE row
        use = {r.resource_id: r for r in (*plannable_reqs, *blocked)}.values()
        for r in blocked:
            steps.append(out.make_step(0, r.system_id, r.resource_id, _CLAIM_FINDING[r.action], claims[r.resource_id]))
            remediate = r.remediate or ACTION_STEPS[r.action][1]  # an unknown state has no remediation of its own yet
            if remediate:
                steps.append(out.make_step(0, r.system_id, r.resource_id, remediate))
    else:
        status, use = out.COMPLETE, [r for r in plannable_reqs if r.ref]
    for r in use:
        verify = r.verify or ACTION_STEPS[r.action][0]
        steps.append(out.make_step(0, r.system_id, r.resource_id, verify, "" if status == out.INCOMPLETE else r.ref))
    if not steps or (status == out.INCOMPLETE and not any(s["phase"] == out.REMEDIATION for s in steps)):
        return None  # nothing citable, or only retained records are blocked: no valid row can be formed
    return status, out.sort_steps(steps)


def activity_claims(state: CaseState) -> Dict[str, str]:
    """resource id -> activity id of the newest workflow event about it (claims, never proof)."""
    newest: Dict[str, tuple] = {}
    for obs in state.observations:
        if obs.kind != EvidenceKind.ACTIVITY:
            continue
        s = Sighting.from_observation(obs)
        key = (s.observed_at.isoformat() if s.observed_at else "", s.ref)
        if s.resource_id not in newest or key > newest[s.resource_id]:
            newest[s.resource_id] = key
    return {rid: key[1] for rid, key in newest.items()}


def make_tool(use_gate: bool = True):
    """PLANNING tool. use_gate=False reproduces the earlier behavior (no completion gate) for the evaluation's comparison only."""

    def plan(state: CaseState, ctx: ToolContext) -> None:
        for r in state.requirements:
            if not plannable(r, r.presence):
                note = f"PLAN skipped {r.resource_id} ({r.action}, state {r.presence})"
            elif not r.ref:
                note = f"PLAN {r.resource_id}: state known only from files captured after audit_at, nothing citable"
            else:
                continue
            if note not in state.notes:
                state.notes.append(note)
        blockers = gate.blockers(state) if use_gate else []
        result = build_steps(state.requirements, blockers, activity_claims(state))
        if result is None:
            state.errors.append("PLANNING: no valid answer can be formed from the established or claimed state")
            return
        proven_violation = any(r.violation and r.ref and plannable(r, r.presence) for r in state.requirements)
        if blockers and not proven_violation:  # the gate, not a proven violation, decided the status
            state.notes.append("GATE: COMPLETE refused: " + "; ".join(str(b) for b in blockers))
        state.propose(*result)

    return plan
