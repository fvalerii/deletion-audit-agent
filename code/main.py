"""Deletion-audit agent entry point: python3 code/main.py

Reads dataset/ (relative to the repository root), audits every request in
dataset/deletion_requests.csv and writes output.csv at the repository root with exactly one
row per request, sorted by case_id.

    python3 code/main.py [--dataset DIR] [--output FILE] [--no-llm] [--strict-file-clock] [--trace FILE]
                         [--usage-report FILE | --no-usage-report]

The run is deterministic. The optional model is used for two things only: the authorization fallback (request texts the rules
cannot classify) and transcribing the PDFs and screenshots under evidence/ (cached in .cache/); --no-llm or AUDIT_LLM=off disables it. Credentials come
from the environment or the git-ignored .env, never from code.
"""

import argparse
import collections
import json
import os
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import pipeline  # noqa: E402
import usage  # noqa: E402
from input_schema import InputError, load_dataset  # noqa: E402
from orchestrator import RunResult, fallback_cases, write_results  # noqa: E402
from output_schema import SchemaError  # noqa: E402


@dataclass
class RunSummary:
    rows: int = 0
    statuses: Dict[str, int] = field(default_factory=dict)
    fallback_case_ids: List[str] = field(default_factory=list)
    loop_limit_cases: List[str] = field(default_factory=list)
    security_flagged: List[str] = field(default_factory=list)
    result: Optional[RunResult] = None

    def lines(self) -> List[str]:
        out = [f"wrote {self.rows} rows: " + ", ".join(f"{k}={v}" for k, v in sorted(self.statuses.items()))]
        if self.fallback_case_ids:
            out.append(f"{len(self.fallback_case_ids)} cases had no establishable state and got the "
                       f"COMPLETE/[] fallback row: {', '.join(self.fallback_case_ids)}")
        if self.loop_limit_cases:
            out.append(f"{len(self.loop_limit_cases)} cases hit the loop limit and were decided with what was gathered")
        if self.security_flagged:
            out.append(f"{len(self.security_flagged)} cases carried suspected prompt-injection text (neutralized)")
        return out


def build_fallback(use_llm: bool):
    """The optional LLM authorization fallback, or None."""
    if not use_llm or os.environ.get("AUDIT_LLM", "").lower() == "off":
        return None
    from tools.llm_authorization import LLMAuthorizer
    return LLMAuthorizer()


def build_extractors(use_llm: bool):
    """PDF/image text extraction ({} when models are disabled: those files are then reported as unreadable)."""
    if not use_llm or os.environ.get("AUDIT_LLM", "").lower() == "off":
        return {}
    from tools.extractors import default_extractors
    return default_extractors()


def run(dataset_dir: str, output_path: str, use_llm: bool = True, trace_path: Optional[str] = None,
        content_clock: bool = True, usage_report_path: Optional[str] = None, command: str = "python3 code/main.py") -> RunSummary:
    dataset = load_dataset(dataset_dir)
    orchestrator = pipeline.build_orchestrator(
        dataset, llm_fallback=build_fallback(use_llm), extractors=build_extractors(use_llm), content_clock=content_clock)
    result = orchestrator.run_all(dataset)
    summary = RunSummary(result=result, fallback_case_ids=fallback_cases(result))
    summary.rows = write_results(result, dataset, output_path)

    statuses = collections.Counter(row[1] for row in result.rows)
    statuses["COMPLETE"] += len(summary.fallback_case_ids)
    summary.statuses = dict(statuses)
    summary.loop_limit_cases = sorted(c for c, s in result.states.items() if s.loop_limit_hit)
    summary.security_flagged = sorted(c for c, s in result.states.items() if s.security_flags)

    if usage_report_path:
        with open(usage_report_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(usage.render_report(usage.TRACKER, len(dataset.requests), command))

    if trace_path:
        trace = {cid: state.trace() for cid, state in sorted(result.states.items())}
        with open(trace_path, "w", encoding="utf-8") as fh:
            json.dump(trace, fh, indent=1, sort_keys=True)
    return summary


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Audit every deletion request and write output.csv.")
    parser.add_argument("--dataset", default=os.path.join(REPO_ROOT, "dataset"), help="dataset directory")
    parser.add_argument("--output", default=os.path.join(REPO_ROOT, "output.csv"), help="where to write output.csv")
    parser.add_argument("--no-llm", action="store_true", help="never call a model (rules only)")
    parser.add_argument("--strict-file-clock", action="store_true",
                        help="do not read files whose manifest capture time is after audit_at at all (default: read them, "
                             "keep only records dated inside [requested_at, audit_at], never cite them)")
    parser.add_argument("--usage-report", default=os.path.join(HERE, "evaluation", "usage_report.md"),
                        help="where to write the model-usage report for this run")
    parser.add_argument("--no-usage-report", action="store_true", help="do not write the usage report")
    parser.add_argument("--trace", help="also write a per-case JSON trace (tool calls, notes, errors) to this file")
    args = parser.parse_args(argv)
    try:
        summary = run(args.dataset, args.output, use_llm=not args.no_llm, trace_path=args.trace,
                      content_clock=not args.strict_file_clock,
                      usage_report_path=None if args.no_usage_report else args.usage_report,
                      command="python3 code/main.py" + (" --no-llm" if args.no_llm else "")
                      + (" --strict-file-clock" if args.strict_file_clock else ""))
    except (InputError, SchemaError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print("\n".join(summary.lines()))
    print(f"output: {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
