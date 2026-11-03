"""Scoring of predicted output rows against expected rows (pure functions, no I/O).

A row is (status, steps) where steps is the list of step dicts from output.csv.

* case level      deletion_status equals the expected one
* step level      a predicted step counts only if it matches an expected step exactly (phase, operation,
                  system_id, resource_id, state, evidence_id); micro precision / recall / F1 over all
                  steps of all cases. `identity` scoring ignores evidence_id, which separates "found the
                  right resource" from "cited the same evidence".
* field level     predicted and expected steps are compared position by position (step 1 with step 1, ...);
                  per field, the share of expected steps whose field is right (a missing step is wrong in
                  every field). This is the strictest reading: one missing step shifts all later ones.
* sequence level  (a) exact: status and the whole ordered step list identical; (b) order-aware similarity:
                  2*LCS/(len(expected)+len(predicted)) over step identities (1.0 when both are empty);
                  (c) pairwise order: among steps present in both, the share of pairs in the same
                  relative order.
"""

from collections import Counter
from dataclasses import dataclass, field
from itertools import combinations
from typing import Dict, Iterable, List, Sequence, Tuple

FIELDS = ("step_no", "phase", "system_id", "resource_id", "operation", "state", "evidence_id")
PHASES = ("FINDING", "REMEDIATION", "VERIFICATION")
STATUSES = ("COMPLETE", "INCOMPLETE", "NOT_APPLICABLE")


def strict_key(step: dict) -> Tuple[str, ...]:
    return (step["phase"], step["operation"], step["system_id"], step["resource_id"], step["state"], step["evidence_id"])


def identity_key(step: dict) -> Tuple[str, ...]:
    return strict_key(step)[:4]


def lcs_length(a: Sequence, b: Sequence) -> int:
    prev = [0] * (len(b) + 1)
    for x in a:
        cur = [0]
        for j, y in enumerate(b, 1):
            cur.append(prev[j - 1] + 1 if x == y else max(prev[j], cur[j - 1]))
        prev = cur
    return prev[-1]


def pairwise_order(expected: Sequence, predicted: Sequence) -> Tuple[int, int]:
    """(pairs in the same relative order, pairs) among items present in both lists."""
    pos = {k: i for i, k in enumerate(predicted)}
    common = [k for k in expected if k in pos]
    pairs = list(combinations(common, 2))
    agree = sum(1 for a, b in pairs if pos[a] < pos[b])
    return agree, len(pairs)


@dataclass
class CaseScore:
    case_id: str
    expected_status: str
    predicted_status: str
    expected_steps: List[dict]
    predicted_steps: List[dict]
    status_ok: bool = False
    tp: int = 0
    fp: int = 0
    fn: int = 0
    id_tp: int = 0
    id_fp: int = 0
    id_fn: int = 0
    phase_counts: Dict[str, Tuple[int, int, int]] = field(default_factory=dict)  # phase -> (tp, fp, fn), strict
    field_hits: Dict[str, int] = field(default_factory=dict)
    exact: bool = False
    similarity: float = 0.0
    order_agree: int = 0
    order_pairs: int = 0

    @property
    def missing(self) -> List[dict]:
        got = {strict_key(s) for s in self.predicted_steps}
        return [s for s in self.expected_steps if strict_key(s) not in got]

    @property
    def extra(self) -> List[dict]:
        want = {strict_key(s) for s in self.expected_steps}
        return [s for s in self.predicted_steps if strict_key(s) not in want]


def score_case(case_id: str, expected_status: str, expected_steps: List[dict], predicted_status: str,
               predicted_steps: List[dict]) -> CaseScore:
    s = CaseScore(case_id, expected_status, predicted_status, expected_steps, predicted_steps)
    s.status_ok = expected_status == predicted_status
    E, P = Counter(strict_key(x) for x in expected_steps), Counter(strict_key(x) for x in predicted_steps)
    common = E & P
    s.tp = sum(common.values())
    s.fp = sum(P.values()) - s.tp
    s.fn = sum(E.values()) - s.tp
    Ei, Pi = Counter(identity_key(x) for x in expected_steps), Counter(identity_key(x) for x in predicted_steps)
    ci = Ei & Pi
    s.id_tp = sum(ci.values())
    s.id_fp = sum(Pi.values()) - s.id_tp
    s.id_fn = sum(Ei.values()) - s.id_tp
    for phase in PHASES:
        ep = Counter(strict_key(x) for x in expected_steps if x["phase"] == phase)
        pp = Counter(strict_key(x) for x in predicted_steps if x["phase"] == phase)
        t = sum((ep & pp).values())
        s.phase_counts[phase] = (t, sum(pp.values()) - t, sum(ep.values()) - t)
    s.field_hits = {f: 0 for f in FIELDS}
    for i, want in enumerate(expected_steps):
        got = predicted_steps[i] if i < len(predicted_steps) else None
        for f in FIELDS:
            if got is not None and got.get(f) == want.get(f):
                s.field_hits[f] += 1
    s.exact = s.status_ok and [strict_key(x) for x in expected_steps] == [strict_key(x) for x in predicted_steps]
    ek, pk = [identity_key(x) for x in expected_steps], [identity_key(x) for x in predicted_steps]
    s.similarity = 1.0 if not ek and not pk else 2 * lcs_length(ek, pk) / (len(ek) + len(pk))
    s.order_agree, s.order_pairs = pairwise_order(ek, pk)
    return s


def prf(tp: int, fp: int, fn: int) -> Tuple[float, float, float]:
    p = tp / (tp + fp) if tp + fp else 1.0
    r = tp / (tp + fn) if tp + fn else 1.0
    return p, r, (2 * p * r / (p + r) if p + r else 0.0)


def aggregate(scores: Iterable[CaseScore]) -> dict:
    scores = list(scores)
    n = len(scores)
    tp, fp, fn = (sum(getattr(s, k) for s in scores) for k in ("tp", "fp", "fn"))
    itp, ifp, ifn = (sum(getattr(s, k) for s in scores) for k in ("id_tp", "id_fp", "id_fn"))
    expected_steps = sum(len(s.expected_steps) for s in scores)
    pairs = sum(s.order_pairs for s in scores)
    confusion = Counter((s.expected_status, s.predicted_status) for s in scores)
    per_status = {}
    for status in STATUSES:
        rows = [s for s in scores if s.expected_status == status]
        per_status[status] = (sum(s.status_ok for s in rows), len(rows))
    per_phase = {ph: prf(*(sum(s.phase_counts[ph][i] for s in scores) for i in range(3))) for ph in PHASES}
    return {
        "cases": n,
        "status_correct": sum(s.status_ok for s in scores),
        "status_accuracy": sum(s.status_ok for s in scores) / n if n else 0.0,
        "per_status": per_status,
        "confusion": dict(confusion),
        "expected_steps": expected_steps,
        "predicted_steps": sum(len(s.predicted_steps) for s in scores),
        "strict": prf(tp, fp, fn) + (tp, fp, fn),
        "identity": prf(itp, ifp, ifn) + (itp, ifp, ifn),
        "per_phase": per_phase,
        "field_accuracy": {f: (sum(s.field_hits[f] for s in scores) / expected_steps if expected_steps else 1.0)
                           for f in FIELDS},
        "exact_rows": sum(s.exact for s in scores),
        "exact_rate": sum(s.exact for s in scores) / n if n else 0.0,
        "mean_similarity": sum(s.similarity for s in scores) / n if n else 0.0,
        "pairwise_order": (sum(s.order_agree for s in scores) / pairs) if pairs else 1.0,
    }
