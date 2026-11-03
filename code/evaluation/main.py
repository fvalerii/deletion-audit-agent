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
from evaluation import custom_cases, metrics, report  # noqa: E402
from input_schema import Dataset, InputError, load_dataset, load_requests  # noqa: E402
from orchestrator import fallback_cases  # noqa: E402
from state import EvidenceKind  # noqa: E402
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
    """(status, steps, used_placeholder) exactly as write_results would emit the case."""
    if state.status is not None:
        return state.status, state.steps or [], False
    if state.authorized is True:
        return out.FALLBACK_STATUS, [], True   # the documented placeholder row
    return "UNRESOLVED", [], False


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


def evaluate(dataset_dir: str, use_llm: bool, with_tests: bool = True, content_clock: bool = True) -> dict:
    entry = load_agent_entry()  # code/main.py: same agent construction as the submission run

    dataset = load_dataset(dataset_dir)
    extractors = entry.build_extractors(use_llm)
    orchestrator = pipeline.build_orchestrator(
        dataset, llm_fallback=entry.build_fallback(use_llm), extractors=extractors, content_clock=content_clock)

    samples = load_requests(os.path.join(dataset_dir, "sample_deletion_requests.csv"))
    expected = load_expected(os.path.join(dataset_dir, "sample_output.csv"))
    where = visible_resources(dataset, extractors)

    scores, failures, extras, placeholders = [], [], [], []
    for request in samples:
        state = orchestrator.run_case(dataset, request)
        want_status, want_steps = expected[request.case_id]
        status, steps, used_placeholder = outcome(state)
        if used_placeholder:
            placeholders.append(request.case_id)
        score = metrics.score_case(request.case_id, want_status, want_steps, status, steps)
        scores.append(score)
        for step in score.missing:
            reason = "different evidence id cited" if any(
                metrics.identity_key(step) == metrics.identity_key(p) for p in score.predicted_steps) \
                else classify(step, state, where)
            failures.append((request.case_id, short(step), reason))
        for step in score.extra:
            extras.append((request.case_id, short(step)))

    custom = []
    for case, state in custom_cases.run():
        want = custom_cases.steps(case.expected)
        got = state.steps or []
        status, got, _ = outcome(state)
        score = metrics.score_case(case.case_id, case.expected_status, want, status, got)
        checks = [(name, bool(fn(state))) for name, fn in case.checks]
        steps_ok = score.exact
        custom.append({
            "case_id": case.case_id, "title": case.title, "expected_status": case.expected_status,
            "predicted_status": status, "steps_ok": steps_ok, "checks": checks,
            "passed": score.status_ok and steps_ok and all(ok for _, ok in checks),
            "expected": [short(s) for s in want], "got": [short(s) for s in got],
        })

    result = orchestrator.run_all(dataset)
    statuses = collections.Counter(row[1] for row in result.rows)
    fallbacks = fallback_cases(result)
    statuses["COMPLETE"] += len(fallbacks)
    full_run = {
        "rows": len(result.rows) + len(fallbacks), "statuses": dict(statuses), "fallbacks": fallbacks,
        "loop_limit": [c for c, s in result.states.items() if s.loop_limit_hit],
        "flagged": [c for c, s in result.states.items() if s.security_flags],
        "account_ties": sum(1 for s in result.states.values() if any(n.startswith("ATTRIBUTION account") for n in s.notes)),
    }
    return {
        "aggregate": metrics.aggregate(scores), "scores": scores, "custom": custom, "failures": failures,
        "extra_steps": extras, "full_run": full_run, "placeholders": placeholders,
        "models": ("rules only" if not use_llm else "claude-sonnet-5-5 for authorization fallback and PDF/image transcription"),
        "tests": run_unit_tests() if with_tests else "not run.",
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate the agent on the public samples and custom cases.")
    parser.add_argument("--dataset", default=os.path.join(REPO_ROOT, "dataset"))
    parser.add_argument("--report", default=os.path.join(HERE, "evaluation_report.md"))
    parser.add_argument("--no-llm", action="store_true", help="rules only: PDFs/images stay unreadable")
    parser.add_argument("--skip-tests", action="store_true")
    parser.add_argument("--strict-file-clock", action="store_true", help="same switch as code/main.py")
    args = parser.parse_args(argv)
    try:
        data = evaluate(args.dataset, use_llm=not args.no_llm, with_tests=not args.skip_tests,
                        content_clock=not args.strict_file_clock)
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
