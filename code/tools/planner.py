"""PLANNING tool: turn the policy requirements into the case's status and ordered steps.

* INCOMPLETE when any requirement is violated: one FINDING per violation citing the evidence of
  the state that proves it, one REMEDIATION per violation, and a VERIFICATION for every resource
  the policy covers (the violated ones after remediation, the compliant ones as a check that they
  stay compliant). Remediation and verification are future work, so they cite nothing.
* COMPLETE when nothing is violated: VERIFICATION steps only, each citing the evidence that
  proves the compliant state at audit_at.

Resources whose state is not established (unknown, or absent where the policy needs a record that
still exists) are left out, as are COMPLETE verifications and findings that would have to cite a file captured
after audit_at. They are listed
in `state.notes`. The orchestrator's VALIDATION stage checks the proposal against output_schema.
Ordering follows output_schema.sort_steps (phase, operation, system_id, resource_id), which already
puts DISABLE_DATA_FLOW and BLOCK_RESTORE ahead of record changes.
"""

from typing import List

import output_schema as out
from state import CaseState, Requirement, ToolContext
from tools.policy import DELETE
from tools.sources.base import ABSENT, PRESENT

_PRESENCE_NEEDED = {  # which state of the record lets a requirement be planned
    DELETE: (PRESENT, ABSENT),
}


def plannable(req: Requirement, presence: str) -> bool:
    return presence in _PRESENCE_NEEDED.get(req.action, (PRESENT,))


def build_steps(requirements: List[Requirement]) -> tuple:
    """(status, steps) for the plannable requirements (each requirement carries the presence it was judged on).

    A finding must cite evidence captured by audit_at, so a violation proven only by later-captured files
    (r.ref == "") is neither reported nor remediated. In a COMPLETE plan every verification cites evidence, so
    resources without a citable proof are left out; in an INCOMPLETE plan verification is future work and stays uncited.
    """
    plannable_reqs = [r for r in requirements if plannable(r, r.presence)]
    bad = [r for r in plannable_reqs if r.violation and r.ref]
    status = out.INCOMPLETE if bad else out.COMPLETE
    use = plannable_reqs if bad else [r for r in plannable_reqs if r.ref]
    steps = []
    for r in bad:
        steps.append(out.make_step(0, r.system_id, r.resource_id, r.violation, r.ref))
        steps.append(out.make_step(0, r.system_id, r.resource_id, r.remediate))
    for r in use:
        steps.append(out.make_step(0, r.system_id, r.resource_id, r.verify, "" if bad else r.ref))
    return status, out.sort_steps(steps)


def make_tool():
    def plan(state: CaseState, ctx: ToolContext) -> None:
        usable = [r for r in state.requirements if plannable(r, r.presence)]
        for r in state.requirements:
            if r not in usable:
                note = f"PLAN skipped {r.resource_id} ({r.action}, state {r.presence})"
            elif not r.ref:
                note = f"PLAN {r.resource_id}: state known only from files captured after audit_at, nothing citable"
            else:
                continue
            if note not in state.notes:
                state.notes.append(note)
        if not any(r.ref for r in usable):
            state.errors.append("PLANNING: no resource with a citable established state, no steps to propose")
            return
        state.propose(*build_steps(state.requirements))

    return plan
