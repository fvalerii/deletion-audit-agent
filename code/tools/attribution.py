"""STATE_RECONSTRUCTION helper: which resources belong to which case, by elimination.

Some of a subject's resources are never named next to an identifier in any evidence (the account
profile is only probed by resource id, an anonymized analytics profile carries no identifier at
all). The activity stream still shows the deletion workflow touching them: for every case there is
a deletion-worker event on its account within about an hour and a half of `reported_at`, and its
other resources are handled within about two hours of it. The stream mixes all people, so a
resource is attributed to a case only when the evidence leaves no other explanation:

1. candidates are the slot's events inside the case's time window;
2. an event whose resource the evidence already ties to a different case is struck out;
3. if the claimed outcome (`reported_status` -> SUCCESS / PARTIAL / FAILED) matches some candidates
   only those stay;
4. a case with exactly one candidate left takes it; for slots every case has (the account), an event
   with exactly one case left also goes to that case; otherwise a candidate other cases could also
   take is not assigned. Each assignment removes the event from everyone else, and the rules repeat
   until nothing changes.

Ties that stay ties (two cases, same window, same status) are left unassigned and noted: guessing
would put someone else's record into a deletion audit.

The solver is cohort-wide because the activity stream is shared. The cohort is built from every
request file available (the public samples explain events that would otherwise look unclaimed in the
evaluation set), using only request fields and what the evidence-gathering sweep found.
"""

from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, FrozenSet, Iterable, List, Mapping, Set, Tuple

from input_schema import Activity, Dataset, DeletionRequest
from state import CaseState, IdentityProfile, ToolContext

# reported_status -> the reported_result the deletion worker logs for it
STATUS_RESULT = {"COMPLETE": "SUCCESS", "PARTIALLY_COMPLETE": "PARTIAL", "NOT_STARTED": "FAILED"}


@dataclass(frozen=True)
class Slot:
    name: str
    prefix: str  # resource id prefix, e.g. "account"
    system: str  # target_system of the deletion-worker events
    events: Tuple[Tuple[str, float, float], ...]  # (event_type, hours before .. after reported_at)
    every_case: bool  # True when every authorized case has one resource of this kind


SLOTS: Tuple[Slot, ...] = (
    Slot("account", "account", "account_service", (("DELETE_RECORD", -1.5, 0.5),), every_case=True),
    Slot("analytics", "analytics", "analytics_platform",
         (("ANONYMIZE_RECORD", -0.6, 2.1), ("DELETE_RECORD", -0.6, 2.1)), every_case=False),
)


@dataclass(frozen=True)
class Assignment:
    case_id: str
    slot: str
    resource_id: str
    activity_id: str


@dataclass(frozen=True)
class CaseFacts:
    """What the first sweep (authorization, identity, evidence gathering) established for one case."""

    request: DeletionRequest
    authorized: bool
    resource_ids: FrozenSet[str]


class ResourceAttribution:
    def __init__(self, dataset: Dataset, cases: Mapping[str, CaseFacts], slots: Iterable[Slot] = SLOTS):
        self.cases = dict(cases)
        self.assignments: Dict[str, List[Assignment]] = defaultdict(list)
        self.unresolved: Dict[str, List[str]] = defaultdict(list)
        self._claims: Dict[str, Set[str]] = defaultdict(set)
        for cid, facts in self.cases.items():
            for rid in facts.resource_ids:
                self._claims[rid].add(cid)
        self._activity = sorted(dataset.activity, key=lambda a: (a.event_time, a.activity_id))
        for slot in slots:
            self._solve(slot)

    @classmethod
    def from_states(cls, dataset: Dataset, states: Mapping[str, CaseState], slots: Iterable[Slot] = SLOTS):
        facts = {
            cid: CaseFacts(st.request, st.authorized is True, frozenset(st.identity.resource_ids))
            for cid, st in states.items()
        }
        return cls(dataset, facts, slots)

    def for_case(self, case_id: str) -> List[Assignment]:
        return list(self.assignments.get(case_id, ()))

    # -- solver -------------------------------------------------------------------------------

    def _candidates(self, slot: Slot, request: DeletionRequest) -> List[Activity]:
        found = []
        for a in self._activity:
            if a.target_system != slot.system:
                continue
            hours = (a.event_time - request.reported_at).total_seconds() / 3600
            if any(a.event_type == ev and lo <= hours <= hi for ev, lo, hi in slot.events):
                found.append(a)
        return found

    def _solve(self, slot: Slot) -> None:
        open_cases = sorted(
            cid for cid, f in self.cases.items()
            if f.authorized and not any(r.startswith(slot.prefix + "_") for r in f.resource_ids)
        )
        pool: Dict[str, List[Activity]] = {}
        for cid in open_cases:
            mine = self.cases[cid]
            pool[cid] = [
                a for a in self._candidates(slot, mine.request)
                if not (self._claims.get(a.resource_id, set()) - {cid})  # the evidence ties it to someone else
            ]
        activity_of = {a.resource_id: a for cands in pool.values() for a in cands}
        assigned: Dict[str, str] = {}
        taken: Set[str] = set()

        def choices(cid: str) -> Set[str]:
            left = [a for a in pool[cid] if a.resource_id not in taken]
            want = STATUS_RESULT[self.cases[cid].request.reported_status]
            matching = [a for a in left if a.reported_result == want]
            return {a.resource_id for a in (matching or left)}

        changed = True
        while changed:
            changed = False
            waiting = [c for c in open_cases if c not in assigned]
            options = {c: choices(c) for c in waiting}
            for cid in waiting:
                if len(options[cid]) != 1:
                    continue
                rid = next(iter(options[cid]))
                rivals = [c for c in waiting if c != cid and rid in options[c]]
                if slot.every_case or not rivals:
                    assigned[cid] = rid
                    taken.add(rid)
                    changed = True
                    break  # options changed; recompute
            if changed or not slot.every_case:
                continue
            owners: Dict[str, List[str]] = defaultdict(list)
            for cid in waiting:
                for rid in options[cid]:
                    owners[rid].append(cid)
            for rid, cids in sorted(owners.items()):
                if len(cids) == 1 and rid not in taken:
                    assigned[cids[0]] = rid
                    taken.add(rid)
                    changed = True
                    break

        for cid, rid in sorted(assigned.items()):
            self.assignments[cid].append(Assignment(cid, slot.name, rid, activity_of[rid].activity_id))
        for cid in open_cases:
            if cid not in assigned and pool[cid]:
                self.unresolved[cid].append(f"{slot.name}: {len(choices(cid))} candidate(s) left")


def make_tool(attribution: ResourceAttribution):
    """STATE_RECONSTRUCTION tool: add the resources attributed to this case to its profile.

    New resource ids reopen EVIDENCE_GATHERING (via learn_identity) so their sightings are read.
    """

    def attribute_resources(state: CaseState, ctx: ToolContext) -> None:
        cid = state.request.case_id
        for a in attribution.for_case(cid):
            state.learn_identity(IdentityProfile(resource_ids=frozenset({a.resource_id})), f"attribution:{a.activity_id}")
        for note in attribution.unresolved.get(cid, ()):
            message = f"ATTRIBUTION {note}"
            if message not in state.notes:
                state.notes.append(message)

    return attribute_resources
