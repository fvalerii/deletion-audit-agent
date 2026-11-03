"""Deletion-audit agent entry point: python3 code/main.py

Reads dataset/ (relative to the repository root), audits every request in
dataset/deletion_requests.csv and writes output.csv at the repository root with exactly one
row per request, sorted by case_id.

    python3 code/main.py [--dataset DIR] [--output FILE] [--no-llm] [--strict-file-clock] [--investigator MODE] [--trace FILE]
                         [--usage-report FILE | --no-usage-report]

The run is deterministic. The optional model is used for three things only: the authorization fallback (request
texts the rules cannot classify), transcribing the PDFs and screenshots under evidence/ (cached in .cache/), and a
bounded evidence investigator that picks and reads alias pivots for still-unknown resources (tools/investigator.py).
--no-llm or AUDIT_LLM=off disables all three. Credentials come from the environment or the git-ignored .env, never from code.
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
from orchestrator import RunResult, write_results  # noqa: E402
from output_schema import SchemaError  # noqa: E402


@dataclass
class RunSummary:
    rows: int = 0
    statuses: Dict[str, int] = field(default_factory=dict)
    gated_case_ids: List[str] = field(default_factory=list)
    loop_limit_cases: List[str] = field(default_factory=list)
    security_flagged: List[str] = field(default_factory=list)
    result: Optional[RunResult] = None

    def lines(self) -> List[str]:
        out = [f"wrote {self.rows} rows: " + ", ".join(f"{k}={v}" for k, v in sorted(self.statuses.items()))]
        if self.gated_case_ids:
            out.append(f"{len(self.gated_case_ids)} cases were refused COMPLETE by the completion gate (unresolved evidence, "
                       f"tool failure, missing retained record or exhausted loops): {', '.join(self.gated_case_ids[:12])}"
                       + (" ..." if len(self.gated_case_ids) > 12 else ""))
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


def build_investigator(use_llm: bool, mode: str = "assisted"):
    """The evidence investigator's reader: the fixed rules, or rules plus a bounded model (see tools/investigator.py).

    With the model disabled the reader still answers from cached or shipped model answers (no call is made)."""
    from tools import llm_investigator

    if mode == "rules":
        return llm_investigator.make_reader("rules", None)
    live = use_llm and os.environ.get("AUDIT_LLM", "").lower() != "off"
    return llm_investigator.make_reader(mode, llm_investigator.LLMInvestigator(live=live))


def build_extractors(use_llm: bool):
    """PDF/image text extraction. Cached and shipped transcripts are always readable; the model is only called live
    when it is enabled (--no-llm and AUDIT_LLM=off make it read-only, so a file with no transcript is then unreadable)."""
    from tools.extractors import default_extractors
    live = use_llm and os.environ.get("AUDIT_LLM", "").lower() != "off"
    return default_extractors(live=live)


def run(dataset_dir: str, output_path: str, use_llm: bool = True, trace_path: Optional[str] = None,
        content_clock: bool = True, usage_report_path: Optional[str] = None, command: str = "python3 code/main.py",
        investigator_mode: str = "assisted") -> RunSummary:
    dataset = load_dataset(dataset_dir)
    orchestrator = pipeline.build_orchestrator(
        dataset, llm_fallback=build_fallback(use_llm), extractors=build_extractors(use_llm), content_clock=content_clock,
        investigator=build_investigator(use_llm, investigator_mode))
    result = orchestrator.run_all(dataset)
    summary = RunSummary(result=result)
    summary.rows = write_results(result, dataset, output_path)

    summary.statuses = dict(collections.Counter(row[1] for row in result.rows))
    summary.gated_case_ids = sorted(c for c, s in result.states.items() if any(n.startswith("GATE:") for n in s.notes))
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
    parser.add_argument("--no-llm", action="store_true", help="never call a model (cached or shipped model answers are still read)")
    parser.add_argument("--strict-file-clock", action="store_true",
                        help="do not read files whose manifest capture time is after audit_at at all (default: read them, "
                             "keep only records dated inside [requested_at, audit_at], never cite them)")
    parser.add_argument("--investigator", choices=("rules", "assisted", "model"), default="assisted",
                        help="who picks and reads the alias pivots for unknown resources: fixed rules only, rules plus a bounded "
                             "model (default; the model reads what the rules cannot), or the model alone. --no-llm forces rules.")
    parser.add_argument("--usage-report", default=os.path.join(HERE, "evaluation", "usage_report.md"),
                        help="where to write the model-usage report for this run")
    parser.add_argument("--no-usage-report", action="store_true", help="do not write the usage report")
    parser.add_argument("--trace", help="also write a per-case JSON trace (tool calls, notes, errors) to this file")
    args = parser.parse_args(argv)
    try:
        summary = run(args.dataset, args.output, use_llm=not args.no_llm, trace_path=args.trace,
                      content_clock=not args.strict_file_clock,
                      usage_report_path=None if args.no_usage_report else args.usage_report,
                      investigator_mode=args.investigator,
                      command="python3 code/main.py" + (" --no-llm" if args.no_llm else "")
                      + (" --strict-file-clock" if args.strict_file_clock else "")
                      + (f" --investigator {args.investigator}" if args.investigator != "assisted" else ""))
    except (InputError, SchemaError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print("\n".join(summary.lines()))
    print(f"output: {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
