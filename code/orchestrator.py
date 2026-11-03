"""Orchestrator skeleton: drives each deletion request through the workflow stages.

The orchestrator owns control flow only. Domain logic lives in tools registered
per stage in a Toolbox; a tool is a function fn(state, ctx) that reads inputs
through ctx, records Observations / Findings / identifiers on the state, and
(in PLANNING) hands its answer over with state.propose(status, steps). The
VALIDATION stage is the only place a proposal becomes a result, and it goes
through output_schema.

Control flow rules:
- Stages run in order, but a tool may send the case back (state.reopen, or
  state.learn_identity on a newly found identifier). The loop reads state.stage
  after every stage, so a loop-back is simply picked up.
- EVIDENCE_GATHERING repeats its tools until no known identifier is unsearched.
- When the loop budget is exhausted the case is decided with what was gathered
  (state.loop_limit_hit is set); it is never failed for that reason.
- A failing tool is recorded in state.errors and the case continues. A case
  with no valid proposal at the end is "unresolved" and never gets a made-up row (write_results then
  applies the documented fallback only to authorized requests).
"""

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Sequence, Tuple

import output_schema as out
from input_schema import Dataset, DeletionRequest
from state import CaseState, LoopBudgetExhausted, Stage, ToolContext, new_case

ToolFn = Callable[[CaseState, ToolContext], None]
Toolbox = Dict[Stage, Sequence[Tuple[str, ToolFn]]]

MAX_SWEEPS = 20  # hard stop for the gathering loop; identifier sets are finite, this is a backstop


@dataclass
class RunResult:
    rows: List[tuple] = field(default_factory=list)  # validated (case_id, status, steps_json)
    unresolved: List[CaseState] = field(default_factory=list)
    states: Dict[str, CaseState] = field(default_factory=dict)


class Orchestrator:
    def __init__(self, toolbox: Toolbox, max_loops: int = 5, extractors=None, content_clock: bool = False):
        self.toolbox = {stage: tuple(tools) for stage, tools in toolbox.items()}
        self.max_loops = max_loops
        self.content_clock = content_clock
        self.extractors = dict(extractors or {})  # {EvidenceKind: fn(raw, path) -> text} for PDFs and images

    def run_case(self, dataset: Dataset, request: DeletionRequest) -> CaseState:
        state, ctx = new_case(dataset, request, self.extractors, self.content_clock)
        state.max_loops = self.max_loops
        state.advance(Stage.AUTHORIZATION)

        while state.stage < Stage.DONE:
            stage = state.stage
            if stage == Stage.EVIDENCE_GATHERING:
                self._gather(state, ctx)
            elif stage == Stage.VALIDATION:
                self._validate(state, ctx)
                break  # validation either finishes the case or leaves it unresolved
            else:
                self._run_tools(state, ctx, stage)

            if state.stage != stage:
                continue  # a tool looped back; resume from the new stage
            if stage == Stage.AUTHORIZATION:
                if state.authorized is None:
                    state.errors.append("AUTHORIZATION: no tool decided whether deletion was requested")
                    break
                if state.authorized is False:  # nothing to investigate; straight to validation
                    state.propose(out.NOT_APPLICABLE, [])
                    state.advance(Stage.VALIDATION)
                    continue
            state.advance(Stage(stage + 1))
        return state

    # -- stage helpers -------------------------------------------------------

    def _run_tools(self, state: CaseState, ctx: ToolContext, stage: Stage) -> None:
        for name, fn in self.toolbox.get(stage, ()):
            try:
                ctx.run(state, name, fn)
            except LoopBudgetExhausted:
                state.loop_limit_hit = True  # stop and decide with what we have
            except Exception as exc:  # a broken tool must not take down the whole run
                state.errors.append(f"{stage.name}/{name}: {exc}")
            if state.stage != stage:
                return  # tool reopened an earlier stage; stop running this one

    def _gather(self, state: CaseState, ctx: ToolContext) -> None:
        """Sweep evidence with every unsearched identifier until the set stops growing."""
        for _ in range(MAX_SWEEPS):
            pending = state.pending_identifiers()
            if not pending:
                return
            state.mark_scanned(pending)
            self._run_tools(state, ctx, Stage.EVIDENCE_GATHERING)
            if state.stage != Stage.EVIDENCE_GATHERING:
                return
        state.errors.append(f"EVIDENCE_GATHERING: still had unsearched identifiers after {MAX_SWEEPS} sweeps")

    def _validate(self, state: CaseState, ctx: ToolContext) -> None:
        if state.proposal is None:
            state.errors.append("VALIDATION: no proposal was made")
            return
        status, steps = state.proposal
        try:
            state.set_result(status, steps, ctx.evidence_ok)
        except out.SchemaError as exc:
            state.errors.append(f"VALIDATION: {exc}")

    # -- whole dataset -------------------------------------------------------

    def run_all(self, dataset: Dataset) -> RunResult:
        """Run every request in case_id order; deterministic for a deterministic toolbox."""
        result = RunResult()
        for request in sorted(dataset.requests, key=lambda r: r.case_id):
            state = self.run_case(dataset, request)
            result.states[request.case_id] = state
            if state.status is None:
                result.unresolved.append(state)
            else:
                result.rows.append(out.validate_row(request.case_id, state.status, state.steps, None))
        return result


def fallback_cases(result: RunResult) -> List[str]:
    """Authorized requests whose state could not be established: they get the placeholder row."""
    return sorted(s.request.case_id for s in result.unresolved if s.authorized is True)


def write_results(result: RunResult, dataset: Dataset, path: str) -> int:
    """Write output.csv with one row per request.

    A request that is authorized but has no establishable state (no proposal) gets out.fallback_row,
    and is listed by fallback_cases() so reports can count it. Any other unresolved case (for example
    an authorization nobody could decide) is never invented: nothing is written and the gaps are named.
    """
    fallback = fallback_cases(result)
    stuck = [s.request.case_id for s in result.unresolved if s.request.case_id not in set(fallback)]
    if stuck:
        raise out.SchemaError(f"{len(stuck)} unresolved cases without a fallback, nothing written: {stuck[:10]}")
    rows = list(result.rows) + [out.fallback_row(cid) for cid in fallback]
    return out.write_output(path, rows, [r.case_id for r in dataset.requests], fallback_ids=fallback)
