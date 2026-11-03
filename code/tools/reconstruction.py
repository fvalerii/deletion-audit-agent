"""STATE_RECONSTRUCTION tool: what is the state of each of the subject's resources at audit_at?

Input is the sightings the gathering tools stored as observations (all within [requested_at,
audit_at]); output is one `ResourceState` per resource. Claims from the activity stream never
decide presence: they are workflow reports, and `reported_status` / `reported_result` are not proof.

Copies. A resource can exist in several places: the primary store and replicas (read, regional,
reporting, failover). Each replica is its own copy; everything else (primary tables, snapshots,
lookups, service logs, probes) describes the primary and is one copy. For each copy the latest
sighting wins, so a later "not found" supersedes an earlier hit. The resource is PRESENT when any
copy still has it (replication drift: a deleted record surviving in a replica is a remaining
record), ABSENT when every copy that was observed lacks it, UNKNOWN when nothing but claims exists.

The evidence id of a state is the latest *citable* sighting that supports the overall presence (a record
read from a file captured after audit_at may establish the state but can never be cited); it is empty when none may be. A sighting that
names the resource (a record, a lookup, a log line) always outranks absence inferred from a listing
(`inferred=listing`); `ResourceState.inferred` says when only inferred absence exists.
"""

from collections import Counter, defaultdict
from typing import Callable, Dict, FrozenSet, Iterable, List, Optional, Tuple

from state import CaseState, EvidenceKind, ResourceState, ToolContext
from tools.sources.base import ABSENT, PRESENT, UNKNOWN, Sighting, category_for, system_for

_STATED_BY_ACTIVITY = ("ownership",)  # the only activity-derived flag that is a fact about the record, not a claim
_EXPLICIT_KINDS = (EvidenceKind.DATABASE, EvidenceKind.RECORD)


def copy_of(s: Sighting) -> str:
    return s.role if "replica" in s.role else "primary"


def _newest(items: Iterable[Sighting]) -> Sighting:
    return max(items, key=lambda s: (s.observed_at, s.ref, s.store))


def _category(group: List[Sighting], resource_id: str) -> str:
    votes = Counter(s.category for s in group if s.category and s.kind in _EXPLICIT_KINDS)
    if not votes:
        votes = Counter(s.category for s in group if s.category)
    if not votes:
        return category_for(resource_id)
    default = category_for(resource_id)
    best = max(votes.values())
    top = sorted(c for c, n in votes.items() if n == best)
    return next((c for c in top if c != default), top[0])  # a specific category beats the id-prefix default


def reconstruct(sightings: Iterable[Sighting], citable: Optional[Callable[[str], bool]] = None) -> List[ResourceState]:
    by_resource: Dict[str, List[Sighting]] = defaultdict(list)
    for s in sightings:
        by_resource[s.resource_id].append(s)

    states: List[ResourceState] = []
    for rid in sorted(by_resource):
        group = by_resource[rid]
        observed = [s for s in group if s.kind != EvidenceKind.ACTIVITY and s.presence in (PRESENT, ABSENT)]
        # A record that names the resource beats absence from a listing: snapshots are often built for a
        # group of cases, so a resource missing from one may simply not be in its scope.
        explicit = [s for s in observed if s.flag("inferred") != "listing"]
        evidence = explicit or observed

        latest: Dict[str, Sighting] = {}
        for copy in sorted({copy_of(s) for s in evidence}):
            latest[copy] = _newest(s for s in evidence if copy_of(s) == copy)
        conflict = set()  # same copy, same instant, opposite presence: nothing orders them
        for copy, newest in latest.items():
            tied = [s for s in evidence if copy_of(s) == copy and s.observed_at == newest.observed_at]
            if len({s.presence for s in tied}) > 1:
                conflict.update(s.ref for s in tied)
        conflict = sorted(conflict)
        present = [s for s in latest.values() if s.presence == PRESENT]
        absent = [s for s in latest.values() if s.presence == ABSENT]
        usable = citable or (lambda ref: True)

        def cite(proof: List[Sighting]) -> str:
            """Newest evidence id among the sightings that support the state and may be cited ("" if none may)."""
            ok = [s for s in proof if usable(s.ref)]
            return _newest(ok).ref if ok else ""

        if present:
            presence, ref = PRESENT, cite(present)
            ref = ref or cite([s for s in evidence if s.presence == PRESENT])
        elif absent:
            presence, ref = ABSENT, cite(absent)
            ref = ref or cite([s for s in evidence if s.presence == ABSENT])
        else:
            presence, ref = UNKNOWN, ""

        flags: Dict[str, Tuple] = {}
        for s in sorted(group, key=lambda s: (s.observed_at, s.ref)):
            for name, value in s.flags:
                if s.kind == EvidenceKind.ACTIVITY and name not in _STATED_BY_ACTIVITY:
                    continue
                flags[name] = value
        exposed: FrozenSet[str] = frozenset().union(*(s.exposed for s in present)) if present else frozenset()
        treatment = flags.get("treatment", "")
        attributable = bool(present) and treatment != "anonymized" and (
            any(s.identifiers for s in present) or treatment == "identifiable"
        )
        if treatment == "identifiable" and not exposed:
            exposed = frozenset({"identifiable"})  # the source says so without printing the value

        system = Counter(s.system_id for s in group if s.system_id).most_common(1)
        states.append(ResourceState(
            system_id=system[0][0] if system else system_for(rid), resource_id=rid,
            category=_category(group, rid), presence=presence, ref=ref, exposed=exposed,
            attributable=attributable, flags=tuple(sorted(flags.items())), inferred=bool(observed) and not explicit,
            copies=tuple((copy, s.presence, s.ref) for copy, s in sorted(latest.items())),
            conflict=tuple(conflict),
        ))
    return states


def rebuild(state: CaseState, ctx: ToolContext) -> None:
    """Rebuild `state.resources` from the stored sightings (also called by the investigator after it adds some)."""
    sightings = [Sighting.from_observation(o) for o in state.observations if o.kind != EvidenceKind.AUDIT]
    state.resources = reconstruct(sightings, ctx.evidence_ok)


def make_tool():
    """STATE_RECONSTRUCTION tool: rebuild `state.resources` from the stored sightings."""

    return rebuild
