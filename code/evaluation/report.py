"""Markdown rendering of the evaluation report (content only, no I/O)."""

from typing import Dict, List, Sequence

from evaluation.metrics import FIELDS, PHASES, STATUSES, CaseScore

# Measured during development on the same 32 public samples (the code never reads sample labels; the
# samples were only used to score). Later rows include every earlier fix.
HISTORY_METRICS = [
    ("Evidence gathering only", "n/a (no status yet)", "68% of expected resources found", "-", "-"),
    ("First end-to-end pipeline", "27/32", "0.96 / 0.77", "12", "reconstruction + policy + planner"),
    ("After fixes 1-4 below", "30/32", "0.99 / 0.88", "17", "explicit-over-inferred, window, categories"),
    ("After PDF/image extractor", "31/32", "1.00 / 0.90", "18", "documents readable"),
    ("After the content clock (current)", "31/32", "1.00 / 0.93", "21", "late exports read, never cited"),
]
HISTORY_NOTE = ("Status counts a case with no establishable state as wrong; with the documented placeholder row the last "
                "three rows are 32/32 (section 2).")

FIXES = [
    ("Absence from a snapshot overrode records that name the resource",
     "Snapshots are built for a group of cases, so a retained audit record missing from another case's snapshot was read as deleted. "
     "Cases lost their audit verification or were wrongly COMPLETE (samples 12, 21, 27, 28).",
     "A record that names the resource always outranks absence inferred from a listing (`inferred=listing`); a record the policy "
     "keeps is never proven missing by a listing."),
    ("Evidence from an older request by the same person",
     "Sample case_17 and main case_46 share an email; a March log for case_46 added a bogus account to case_17.",
     "Evidence for a case is read only inside [requested_at, audit_at]; anything later is forbidden, anything earlier belongs to an older request."),
    ("Wrong policy category for two kinds of records",
     "Legacy contact-index rows and the analytics opt-in lookup were treated as a support message (REDACT) and an analytics profile "
     "(ANONYMIZE), but the expected treatment is DELETE (samples 10, 12).",
     "Contact-index rows are SECONDARY_IDENTIFIER and the opt-in lookup is MARKETING_PROFILE (both rule DELETE)."),
    ("A lookup key was counted as a record's contents",
     "A 404 lookup echoes the email it was keyed by; counting that as exposed data would report PII on records that are gone.",
     "Sightings separate `keys` (what a lookup was keyed by: used to tie the record to the subject) from `identifiers` (what the record contains: used for exposure)."),
    ("PDFs and screenshots were unreadable",
     "Sample case_07 needs the attachment PDF; in the full run 8 of 10 placeholder rows came from cases whose only evidence is a document or screenshot.",
     "A multimodal extractor transcribes them (untrusted-file prompt, sanitized transcript, content-hash cache); the document source reads resource rows from the transcript."),
    ("Sentence splitter damaged email addresses",
     "`strip_injected` split inside `a@x.com` when removing injected sentences, which would have corrupted transcripts and request texts.",
     "Latin sentence ends now require following whitespace; the full output was byte-identical after the fix."),
    ("Records in files exported after audit_at were ignored with the file",
     "A bundle exported on 2026-09-17 holds snapshots captured 2026-09-15T12:00Z (the audit_at of five samples); a log exported "
     "days later holds lines dated before audit_at. Five expected audit-record verifications (samples 09, 23, 24, 29, 30) and "
     "116 full-run rows lacked a retained audit record.",
     "Content clock (default): such files are read, but only records dated inside [requested_at, audit_at] are kept and the "
     "files are never cited (findings and COMPLETE verifications that would need one are dropped). Sample step recall "
     "0.896 -> 0.933, precision unchanged at 1.000. `--strict-file-clock` restores the old behavior."),
    ("Account ids that no evidence ties to an identifier",
     "The account profile is only probed by resource id; without it every case lost its VERIFY_RECORD_ABSENT step.",
     "Attribution by elimination over the shared activity stream (time window, claims by other cases, reported status). Ties are left unassigned, never guessed."),
]


def pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def f2(x: float) -> str:
    return f"{x:.3f}"


def table(header: Sequence[str], rows: Sequence[Sequence]) -> List[str]:
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return lines


def render(d: Dict) -> str:
    agg, scores = d["aggregate"], d["scores"]
    L: List[str] = ["# Evaluation report", ""]
    L += ["Ghost Data Still Exists: deletion-audit agent. Scores below are computed by `code/evaluation/main.py` "
          "on the 32 public samples (`dataset/sample_deletion_requests.csv` against `dataset/sample_output.csv`). "
          "The agent never reads the sample answers; they are used here only for scoring. The hidden evaluation set is "
          "scored by the organizers, so these numbers are an estimate, not a guarantee.", ""]

    L += ["## 1. How it was run", "",
          f"- command: `python3 code/evaluation/main.py` (models: {d['models']}).",
          "- every sample is run through the same pipeline as `code/main.py`, including attribution over the whole request cohort "
          "(evaluation requests plus samples share one activity stream).",
          "- time handling: a file exported after audit_at is read but only records dated inside [requested_at, audit_at] are used, "
          "and such files are never cited (`--strict-file-clock` disables reading them).",
          "- deterministic: sorted iteration, no sampling; the optional model is used only for authorization fallback and for "
          "transcribing PDFs/screenshots (cached).", ""]

    L += ["## 2. Case-level accuracy (deletion_status)", "",
          f"**{agg['status_correct']}/{agg['cases']} = {pct(agg['status_accuracy'])}** of samples have the right `deletion_status`.", ""]
    if d["placeholders"]:
        L += [f"Of these, {', '.join(d['placeholders'])} ({len(d['placeholders'])} sample) is correct only through the documented placeholder row "
              "(COMPLETE with `[]`, used when no state can be established): the agent found nothing to cite, so all of its expected "
              "steps count as missing in the step scores below.", ""]
    L += ["The public samples contain no NOT_APPLICABLE request; that status is exercised by custom cases 01 and 02 and by the 10 "
          "non-deletion requests of the full run (section 10).", ""]
    L += table(["Expected status", "Correct", "Samples"],
               [(s, agg["per_status"][s][0], agg["per_status"][s][1]) for s in STATUSES])
    L += ["", "Confusion (expected -> predicted):", ""]
    L += table(["Expected", "Predicted", "Cases"],
               [(e, p, n) for (e, p), n in sorted(agg["confusion"].items())])
    L += [""]

    p, r, f = agg["strict"][:3]
    ip, ir, if1 = agg["identity"][:3]
    L += ["## 3. Step-level accuracy", "",
          "A predicted step is correct only if all of phase, operation, system_id, resource_id, state and evidence_id equal an expected step "
          "(micro-averaged over all cases). The *identity* row ignores evidence_id.", ""]
    L += table(["Scoring", "Precision", "Recall", "F1", "TP", "FP", "FN"],
               [("strict", f2(p), f2(r), f2(f), *agg["strict"][3:]),
                ("identity (no evidence_id)", f2(ip), f2(ir), f2(if1), *agg["identity"][3:])])
    L += ["", f"Expected steps: {agg['expected_steps']}; predicted steps: {agg['predicted_steps']}.", "", "By phase (strict):", ""]
    L += table(["Phase", "Precision", "Recall", "F1"], [(ph, *(f2(x) for x in agg["per_phase"][ph])) for ph in PHASES])
    L += [""]

    L += ["## 4. Field-level accuracy", "",
          "Predicted and expected steps are compared position by position; each field is scored over all expected steps "
          "(a missing step is wrong in every field, and one missing step shifts the positions after it).", ""]
    L += table(["Field", "Accuracy"], [(fld, pct(agg["field_accuracy"][fld])) for fld in FIELDS])
    L += [""]

    L += ["## 5. Sequence accuracy", ""]
    L += table(["Measure", "Value"], [
        ("Exact rows (same status and identical ordered steps)", f"{agg['exact_rows']}/{agg['cases']} = {pct(agg['exact_rate'])}"),
        ("Order-aware similarity (mean of 2·LCS/(len expected + len predicted) on step identities)", f2(agg["mean_similarity"])),
        ("Pairwise order (steps present in both lists that keep their relative order)", pct(agg["pairwise_order"])),
    ])
    L += ["", "Step order always satisfies the contract (phase, then operation order, then system_id, then resource_id, numbered from 1) "
          "because every row is validated by `output_schema` before it is written.", ""]

    L += ["## 6. Per-sample results", ""]
    L += table(["Case", "Expected", "Predicted", "Steps exp/pred", "Exact steps", "Similarity", "Row exact"],
               [(s.case_id, s.expected_status, s.predicted_status + (" (placeholder)" if s.case_id in d["placeholders"] else ""),
                 f"{len(s.expected_steps)}/{len(s.predicted_steps)}", s.tp, f"{s.similarity:.2f}", "yes" if s.exact else "no")
                for s in scores])
    L += [""]

    L += ["## 7. Custom evaluation cases", "",
          "Seven participant-written cases on a small synthetic dataset (`code/evaluation/custom_cases.py`) probe behaviors the public "
          "samples do not cover. Their expected answers were written by hand from the problem statement before the agent was run.", ""]
    L += table(["Case", "Scenario", "Expected", "Predicted", "Steps exact", "Extra checks", "Result"],
               [(c["case_id"], c["title"], c["expected_status"], c["predicted_status"], "yes" if c["steps_ok"] else "no",
                 "; ".join(f"{name}: {'pass' if ok else 'FAIL'}" for name, ok in c["checks"]) or "-",
                 "PASS" if c["passed"] else "FAIL") for c in d["custom"]])
    L += ["", f"**{sum(c['passed'] for c in d['custom'])}/{len(d['custom'])} custom cases pass.**", ""]
    for c in d["custom"]:
        if not c["passed"]:
            L += [f"- {c['case_id']} expected `{c['expected']}` got `{c['got']}`"]
    L += [""]

    L += ["## 8. Failures remaining on the samples", ""]
    if d["failures"]:
        L += ["Every expected step the agent did not produce, with the reason it cannot be produced from participant-visible data:", ""]
        L += table(["Case", "Missing step", "Reason"], d["failures"])
    else:
        L += ["None."]
    if d["extra_steps"]:
        L += ["", "Steps produced that are not expected:", ""]
        L += table(["Case", "Extra step"], d["extra_steps"])
    L += [""]
    L += ["Reason categories: **id in no visible file** (the expected resource id appears nowhere in the dataset, so no method can find it); "
          "**tie, not guessed** (an account or anonymized analytics id that the activity stream fits to two or more cases equally; assigning would put another person's record in the audit); "
          "**only in activity stream** (known only from a deletion-worker event and not attributable); "
          "**visible, but nothing ties it to the subject** (it appears in evidence, e.g. an audit record of some user, with no identifier or link to this subject).", ""]

    L += ["## 9. Failures found and improvements made", ""]
    L += table(["Stage", "Status correct", "Step precision / recall", "Exact rows", "Change"], HISTORY_METRICS)
    L += ["", HISTORY_NOTE, "", "Each fix below was driven by a failing sample or custom case and is covered by unit tests (`code/test_*.py`).", ""]
    L += table(["#", "Failure found", "Cause", "Improvement"], [(i, *row) for i, row in enumerate(FIXES, 1)])
    L += ["", "Test suite: " + d["tests"], ""]

    full = d["full_run"]
    L += ["## 10. Full evaluation set (518 requests)", "",
          "No labels exist for these, so only the distribution and the safety signals are reported:", ""]
    L += table(["Measure", "Value"], [
        ("Rows", full["rows"]),
        ("INCOMPLETE / COMPLETE / NOT_APPLICABLE", f"{full['statuses'].get('INCOMPLETE', 0)} / {full['statuses'].get('COMPLETE', 0)} / {full['statuses'].get('NOT_APPLICABLE', 0)}"),
        ("Placeholder rows (COMPLETE with `[]`, no establishable state)", f"{len(full['fallbacks'])}: {', '.join(full['fallbacks']) or '-'}"),
        ("Cases that hit the loop limit", len(full["loop_limit"])),
        ("Cases with suspected prompt injection in the request", len(full["flagged"])),
        ("Cases with an unresolved account attribution (tie)", full["account_ties"]),
    ])
    L += [""]

    L += ["## 11. Limitations", "",
          "- Scores come from 32 public samples; the hidden set may differ, and some recall is capped by data (ids that exist in no visible file, attribution ties).",
          "- Ties in the activity stream are left unassigned on purpose; this costs recall, never precision.",
          f"- {len(full['fallbacks'])} requests could not be established and carry the documented placeholder row.",
          "- A violation proven only by a file exported after audit_at cannot be cited, so it is not reported; if it were the only violation "
          "the case would read COMPLETE. The planner records a note for each such resource.",
          "- No sample answer, golden label or organizer-only file is read by the agent; `sample_output.csv` is read only by this script.", ""]
    return "\n".join(L)
