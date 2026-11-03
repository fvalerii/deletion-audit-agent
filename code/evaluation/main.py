"""Evaluation entry point: python3 code/evaluation/main.py [--no-llm] [--report FILE]

Scores the agent on the 32 public samples (status, step, field and sequence accuracy), runs the
participant-written custom cases, summarizes the full 518-request run, and writes
code/evaluation/evaluation_report.md. Sample answers are used only here, for scoring.
"""

import argparse
import collections
import csv
import io
import json
import os
import sys
import unittest
from typing import Dict, List, Optional, Set

HERE = os.path.dirname(os.path.abspath(__file__))
CODE_DIR = os.path.dirname(HERE)
REPO_ROOT = os.path.dirname(CODE_DIR)
if CODE_DIR not in sys.path:
    sys.path.insert(0, CODE_DIR)

import output_schema as out  # noqa: E402
import pipeline  # noqa: E402
import usage  # noqa: E402
from evaluation import custom_cases, metrics, report  # noqa: E402
from input_schema import Dataset, InputError, load_dataset, load_requests  # noqa: E402
from state import EvidenceKind  # noqa: E402
from tools import gate  # noqa: E402
from tools.sources.base import resources_in_text  # noqa: E402


def load_expected(path: str) -> Dict[str, tuple]:
    with open(path, encoding="utf-8", newline="") as fh:
        return {r["case_id"]: (r["deletion_status"], json.loads(r["steps_json"])) for r in csv.DictReader(fh)}


def visible_resources(dataset: Dataset, extractors) -> Dict[str, Set[str]]:
    """Where each resource id appears in participant-visible data: 'activity' and/or 'evidence'."""
    where: Dict[str, Set[str]] = collections.defaultdict(set)
    for a in dataset.activity:
        where[a.resource_id].add("activity")
    for item in dataset.evidence:
        path = dataset.evidence_path(item)
        folder = item.file_path.split("/")[1] if "/" in item.file_path else ""
        try:
            raw = open(path, "rb").read()
            if folder in ("logs", "records", "databases"):
                text = raw.decode("utf-8", errors="replace")
            else:
                fn = extractors.get(EvidenceKind.DOCUMENT if folder == "documents" else EvidenceKind.IMAGE)
                text = fn(raw, path) if fn else ""
        except Exception:
            text = ""
        for rid in resources_in_text(text):
            where[rid].add("evidence")
    return where


def classify(step: dict, state, where: Dict[str, Set[str]]) -> str:
    """Why an expected step could not be produced, judged from participant-visible data only."""
    rid = step["resource_id"]
    slot = rid.rsplit("_", 1)[0]
    places = where.get(rid, set())
    if not places:
        return "id in no visible file"
    if slot in ("account", "analytics") and any(n.startswith(f"ATTRIBUTION {slot}") for n in state.notes):
        return "tie, not guessed"
    if places == {"activity"}:
        return "only in activity stream"
    return "visible, but nothing ties it to the subject"


def outcome(state) -> tuple:
    """(status, steps) exactly as write_results would emit the case; a case with no valid answer is UNRESOLVED."""
    if state.status is not None:
        return state.status, state.steps or []
    return "UNRESOLVED", []


def short(step: dict) -> str:
    ev = f" ({step['evidence_id']})" if step["evidence_id"] else ""
    return f"{step['operation']} {step['resource_id']}{ev}"


def run_unit_tests() -> str:
    stream = io.StringIO()
    suite = unittest.defaultTestLoader.discover(CODE_DIR, pattern="test_*.py", top_level_dir=CODE_DIR)
    result = unittest.TextTestRunner(stream=stream, verbosity=0).run(suite)
    verdict = "all passed" if result.wasSuccessful() else f"{len(result.failures) + len(result.errors)} FAILING"
    return f"{result.testsRun} unit tests, {verdict}."


def load_agent_entry():
    """Import code/main.py by path (this file is also called main.py, so a plain import would be ambiguous)."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("agent_main", os.path.join(CODE_DIR, "main.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The comparison arms. `extractors=False` leaves PDFs/screenshots unreadable (no model at all); `mode` is the
# investigator ("off" removes it; "rules" is the fixed workflow; "assisted" and "model" add the bounded model).
ARMS = [
    ("A", "Previous behavior: no gate, no investigator", dict(use_gate=False, mode="off", extractors=True)),
    ("B", "Completion gate only", dict(use_gate=True, mode="off", extractors=True)),
    ("C", "Gate + fixed investigator (rules)", dict(use_gate=True, mode="rules", extractors=True)),
    ("D", "Gate + model-assisted investigator", dict(use_gate=True, mode="assisted", extractors=True)),
    ("E", "Gate + model-only investigator", dict(use_gate=True, mode="model", extractors=True)),
    ("F", "Gate + fixed investigator, no model at all", dict(use_gate=True, mode="rules", extractors=False)),
]
PRIMARY_FOR_MODE = {"rules": "C", "assisted": "D", "model": "E"}
PURPOSES = ("PDF/image transcription", "evidence action selection", "evidence reading", "request authorization fallback")


def usage_snapshot() -> Dict[str, tuple]:
    snap = {}
    for (_, purpose), u in usage.TRACKER.by_purpose.items():
        snap[purpose] = (u.calls, u.input_tokens, u.output_tokens)
    for purpose, hits in usage.TRACKER.cache_hits.items():
        snap["cache:" + purpose] = (hits, 0, 0)
    return snap


def usage_delta(before: Dict[str, tuple], after: Dict[str, tuple]) -> Dict[str, tuple]:
    keys = set(before) | set(after)
    delta = {k: tuple(a - b for a, b in zip(after.get(k, (0, 0, 0)), before.get(k, (0, 0, 0)))) for k in keys}
    return {k: v for k, v in delta.items() if any(v)}


def run_samples(orchestrator, dataset, samples, expected):
    scores, states = [], {}
    for request in samples:
        state = orchestrator.run_case(dataset, request)
        want_status, want_steps = expected[request.case_id]
        status, steps = outcome(state)
        scores.append(metrics.score_case(request.case_id, want_status, want_steps, status, steps))
        states[request.case_id] = state
    return scores, states


def completion_audit(states: dict, labels: Optional[dict] = None, placeholders: bool = False) -> dict:
    """What the COMPLETE answers stand on. A COMPLETE answer is unsupported when the completion gate would have found a
    blocker for the case; `labels` (samples only) adds false and missed completions. `placeholders=True` counts a case
    with no valid answer as the COMPLETE/[] placeholder the earlier version wrote for it (only the "previous behavior" arm)."""
    claimed = {cid: st for cid, st in states.items()
               if st.status == out.COMPLETE or (placeholders and st.status is None and st.authorized is True)}
    unsupported = sorted(cid for cid, st in claimed.items() if st.status is None or gate.blockers(st))
    audit = {
        "complete_claims": len(claimed), "unsupported": unsupported,
        "placeholder_claims": sorted(cid for cid, st in claimed.items() if st.status is None),
        "open_slots": sorted(cid for cid, st in claimed.items() if st.status == out.COMPLETE and gate.open_slots(st)),
        "gated": sorted(cid for cid, st in states.items() if any(n.startswith("GATE:") for n in st.notes)),
        "unresolved": sorted(cid for cid, st in states.items() if st.status is None and st.authorized is True),
    }
    if labels is not None:
        audit["false_complete"] = sorted(c for c, st in states.items() if st.status == out.COMPLETE and labels[c][0] != out.COMPLETE)
        audit["missed_complete"] = sorted(c for c, st in states.items() if st.status != out.COMPLETE and labels[c][0] == out.COMPLETE)
    return audit


def run_arm(key: str, label: str, cfg: dict, dataset, samples, expected, entry, use_llm: bool, content_clock: bool) -> dict:
    """One configuration of the agent: sample scores, completion audit, the full run, the custom cases and its model usage."""
    before = usage_snapshot()
    extractors = entry.build_extractors(use_llm) if cfg["extractors"] else {}
    reader = entry.build_investigator(use_llm, cfg["mode"]) if cfg["mode"] != "off" else None
    orchestrator = pipeline.build_orchestrator(
        dataset, llm_fallback=entry.build_fallback(use_llm), extractors=extractors, content_clock=content_clock,
        investigator=reader, use_gate=cfg["use_gate"], use_investigator=cfg["mode"] != "off")
    scores, states = run_samples(orchestrator, dataset, samples, expected)
    result = orchestrator.run_all(dataset)
    custom = []
    for case, state in custom_cases.run(entry.build_fallback(use_llm), reader, cfg["use_gate"], cfg["mode"] != "off"):
        status, got = outcome(state)
        score = metrics.score_case(case.case_id, case.expected_status, custom_cases.steps(case.expected), status, got)
        checks = [(name, bool(fn(state))) for name, fn in case.checks]
        custom.append({"case_id": case.case_id, "title": case.title, "expected_status": case.expected_status,
                       "predicted_status": status, "steps_ok": score.exact, "checks": checks,
                       "passed": score.status_ok and score.exact and all(ok for _, ok in checks),
                       "expected": [short(x) for x in custom_cases.steps(case.expected)], "got": [short(x) for x in got]})
    rows = {r[0]: (r[1], r[2]) for r in result.rows}
    rows.update({cid: ("UNRESOLVED", "") for cid in (s.request.case_id for s in result.unresolved)})
    statuses = collections.Counter(r[1] for r in result.rows)
    return {
        "key": key, "label": label, "cfg": cfg, "scores": scores, "states": states, "aggregate": metrics.aggregate(scores),
        "sample_audit": completion_audit(states, expected, not cfg["use_gate"]),
        "full_audit": completion_audit(result.states, None, not cfg["use_gate"]),
        "full": {"rows": len(result.rows), "statuses": dict(statuses), "unresolved": len(result.unresolved),
                 "loop_limit": [c for c, s in result.states.items() if s.loop_limit_hit],
                 "flagged": [c for c, s in result.states.items() if s.security_flags],
                 "account_ties": sum(1 for s in result.states.values() if any(n.startswith("ATTRIBUTION account") for n in s.notes)),
                 "investigated": sorted(c for c, s in result.states.items() if any(n.startswith("INVESTIGATOR") for n in s.notes))},
        "rows": rows, "custom": custom, "usage": usage_delta(before, usage_snapshot()),
    }


def evaluate(dataset_dir: str, use_llm: bool, with_tests: bool = True, content_clock: bool = True,
             investigator_mode: str = "assisted") -> dict:
    entry = load_agent_entry()  # code/main.py: same agent construction as the submission run

    dataset = load_dataset(dataset_dir)
    samples = load_requests(os.path.join(dataset_dir, "sample_deletion_requests.csv"))
    expected = load_expected(os.path.join(dataset_dir, "sample_output.csv"))
    where = visible_resources(dataset, entry.build_extractors(use_llm))

    arms = [run_arm(k, label, cfg, dataset, samples, expected, entry, use_llm, content_clock) for k, label, cfg in ARMS]
    primary_key = PRIMARY_FOR_MODE[investigator_mode]
    primary = next(a for a in arms if a["key"] == primary_key)
    reference = next(a for a in arms if a["key"] == "C")
    for a in arms:
        a["differs_from_fixed"] = sorted(c for c in a["rows"] if a["rows"][c] != reference["rows"].get(c))

    scores, states = primary["scores"], primary["states"]
    failures, extras = [], []
    for score in scores:
        state = states[score.case_id]
        for step in score.missing:
            reason = "different evidence id cited" if any(
                metrics.identity_key(step) == metrics.identity_key(p) for p in score.predicted_steps) \
                else classify(step, state, where)
            failures.append((score.case_id, short(step), reason))
        for step in score.extra:
            extras.append((score.case_id, short(step)))

    full = primary["full"]
    full_run = {
        "rows": full["rows"], "statuses": full["statuses"], "unresolved": full["unresolved"], "loop_limit": full["loop_limit"],
        "flagged": full["flagged"], "account_ties": full["account_ties"], "audit": primary["full_audit"],
        "investigated": full["investigated"],
    }
    return {
        "aggregate": primary["aggregate"], "scores": scores, "custom": primary["custom"], "failures": failures,
        "extra_steps": extras, "full_run": full_run, "sample_audit": primary["sample_audit"], "arms": arms,
        "primary": primary_key, "investigator_mode": investigator_mode,
        "models": ("rules only" if not use_llm else "claude-sonnet-5-5 for authorization fallback, PDF/image transcription "
                   "and the bounded evidence investigator"),
        "tests": run_unit_tests() if with_tests else "not run.",
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate the agent on the public samples and custom cases.")
    parser.add_argument("--dataset", default=os.path.join(REPO_ROOT, "dataset"))
    parser.add_argument("--report", default=os.path.join(HERE, "evaluation_report.md"))
    parser.add_argument("--no-llm", action="store_true", help="never call a model (cached and shipped model answers are still read)")
    parser.add_argument("--investigator", choices=("rules", "assisted", "model"), default="assisted",
                        help="which arm the detailed sections describe (the comparison always runs every arm)")
    parser.add_argument("--skip-tests", action="store_true")
    parser.add_argument("--strict-file-clock", action="store_true", help="same switch as code/main.py")
    args = parser.parse_args(argv)
    try:
        data = evaluate(args.dataset, use_llm=not args.no_llm, with_tests=not args.skip_tests,
                        content_clock=not args.strict_file_clock, investigator_mode=args.investigator)
    except (InputError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    with open(args.report, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(report.render(data))
    agg = data["aggregate"]
    print(f"samples: status {agg['status_correct']}/{agg['cases']}, strict step P/R/F1 "
          f"{agg['strict'][0]:.3f}/{agg['strict'][1]:.3f}/{agg['strict'][2]:.3f}, exact rows {agg['exact_rows']}/{agg['cases']}")
    print(f"custom: {sum(c['passed'] for c in data['custom'])}/{len(data['custom'])} pass; report: {args.report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
