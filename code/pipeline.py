"""Wires the stage tools into a Toolbox for a cohort of requests.

The activity stream is shared by every request, so attributing resources by elimination needs to
know what the evidence already ties to each case. `build_toolbox` therefore makes a first sweep
(authorization, identity, evidence gathering) over the whole cohort, builds the attribution from
it, and returns the full toolbox. The first-sweep tools are reused, so their parse caches carry over.
"""

import os
from typing import Callable, List, Optional, Sequence

from input_schema import Dataset, DeletionRequest, load_requests
from orchestrator import Orchestrator, Toolbox
from state import Stage
from tools import authorization, identity, planner, policy, reconstruction
from tools import investigator as investigator_tool
from tools.attribution import ResourceAttribution
from tools import attribution as attribution_tool
from tools.sources import gathering_tools


def cohort(dataset: Dataset, sample_path: Optional[str] = None) -> List[DeletionRequest]:
    """All requests that share the activity stream: the evaluation requests plus the public samples."""
    path = sample_path or os.path.join(dataset.root, "sample_deletion_requests.csv")
    samples = load_requests(path) if os.path.exists(path) else []
    seen = {r.case_id for r in dataset.requests}
    return list(dataset.requests) + [r for r in samples if r.case_id not in seen]


def build_toolbox(
    dataset: Dataset, requests: Optional[Sequence[DeletionRequest]] = None,
    llm_fallback: Optional[Callable[[str], Optional[bool]]] = None, max_loops: int = 5, extractors=None,
    content_clock: bool = True, investigator=None, use_gate: bool = True, use_investigator: bool = True,
) -> Toolbox:
    requests = list(requests if requests is not None else cohort(dataset))
    first = {
        Stage.AUTHORIZATION: [("authorization", authorization.make_tool(llm_fallback))],
        Stage.IDENTITY_RESOLUTION: [("identity", identity.make_tool())],
        Stage.EVIDENCE_GATHERING: gathering_tools(),
    }
    sweep = Orchestrator(first, max_loops=max_loops, extractors=extractors, content_clock=content_clock)
    states = {r.case_id: sweep.run_case(dataset, r) for r in requests}
    attribution = ResourceAttribution.from_states(dataset, states)
    return {
        **first,
        Stage.STATE_RECONSTRUCTION: [
            ("attribute_resources", attribution_tool.make_tool(attribution)),
            ("reconstruct_state", reconstruction.make_tool()),
            *([("investigate", investigator_tool.make_tool(investigator))] if use_investigator else []),  # aliases of unknown resources
        ],
        Stage.POLICY_APPLICATION: [("apply_policy", policy.make_tool())],
        Stage.PLANNING: [("plan", planner.make_tool(use_gate))],
    }


def build_orchestrator(
    dataset: Dataset, requests: Optional[Sequence[DeletionRequest]] = None,
    llm_fallback: Optional[Callable[[str], Optional[bool]]] = None, extractors=None, max_loops: int = 5,
    content_clock: bool = True, investigator=None, use_gate: bool = True, use_investigator: bool = True,
) -> Orchestrator:
    """The complete agent: all stage tools plus the PDF/image extractors (shared with the first sweep).

    content_clock=True (the agent's policy): files exported after audit_at are read, but only records dated inside
    [requested_at, audit_at] are kept and such files are never cited. False: those files are not read at all.
    """
    toolbox = build_toolbox(dataset, requests, llm_fallback, max_loops, extractors, content_clock, investigator,
                            use_gate, use_investigator)
    return Orchestrator(toolbox, max_loops=max_loops, extractors=extractors, content_clock=content_clock)
