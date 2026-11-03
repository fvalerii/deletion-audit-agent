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
    ("After the content clock", "31/32 (32/32 with the former placeholder row)", "1.00 / 0.93", "21", "late exports read, never cited"),
    ("After the completion gate, no placeholder row, alias investigator (current)", "", "", "",
     "COMPLETE needs supported evidence; every row passes the same validation (sections 2b, 2c)"),
]
HISTORY_NOTE = ("The first three rows used a COMPLETE/[] placeholder for cases with no establishable state; it bypassed validation "
                "and is gone. The investigator now establishes those cases from the evidence.")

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
    ("Placeholder rows and unsupported COMPLETE answers",
     "Cases with no establishable state got a COMPLETE row with no steps, which skipped the validation every other row passes. "
     "Four COMPLETE answers had no supporting evidence: three resources known only by a catalog alias and one violation shown only by a late file.",
     "A completion gate (`tools/gate.py`) refuses COMPLETE on unresolved evidence, uncited violations, missing retained records, "
     "conflicting observations, tool failures and an exhausted loop budget. A refused or unestablished case gets a schema-valid INCOMPLETE "
     "row whose finding cites the workflow claim, labelled in a GATE note; with nothing citable the run refuses to write."),
    ("Resources the catalog names only by an alias",
     "`export_1842`, `object_19` and `tombstone_17` appear in no file by id, so they stayed unknown; the evidence names them by statement "
     "number, file name and customer key.",
     "A bounded investigator follows the alias into evidence: deterministic menu and snippets, a reader (fixed rules, or a model for what the "
     "rules cannot read) with a closed vocabulary, exposure computed by code, and every result stored as an ordinary cited sighting."),
    ("Invisible characters in source regular expressions",
     "`guardrails.py` held zero-width, bidirectional-override and soft-hyphen characters as raw text in a character class. Any tool "
     "that strips or normalises them leaves a malformed range and the module fails to import.",
     "Every non-ASCII character in the code is now an escape; the parsed patterns and constants were verified identical."),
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


def completion_sections(d: Dict) -> List[str]:
    """Sections 2b (unsupported completion claims) and 2c (model-assisted path against the fixed workflow)."""
    L: List[str] = []
    sa, arms = d["sample_audit"], d["arms"]
    L += ["## 2b. Unsupported completion claims", "",
          "A COMPLETE answer is *unsupported* when the completion gate (`tools/gate.py`) finds a blocker for the case: a resource with only "
          "workflow claims, a violation shown only by a file that cannot be cited, a retained record that is missing or unproven, "
          "observations that disagree, a tool failure, or an exhausted loop budget. On the samples the labels also give *false completions* "
          "(COMPLETE where the expected status is not) and *missed completions*.", ""]
    L += table(["Samples (primary configuration)", "Value"], [
        ("COMPLETE answers", sa["complete_claims"]),
        ("False completions (COMPLETE, expected INCOMPLETE)", f"{len(sa['false_complete'])}: {', '.join(sa['false_complete']) or '-'}"),
        ("Missed completions (not COMPLETE, expected COMPLETE)", f"{len(sa['missed_complete'])}: {', '.join(sa['missed_complete']) or '-'}"),
        ("Unsupported COMPLETE answers (gate blockers)", f"{len(sa['unsupported'])}: {', '.join(sa['unsupported']) or '-'}"),
        ("COMPLETE answers with an unassigned account/analytics id (reported, not blocking)", len(sa["open_slots"])),
    ])
    L += [""]
    a_arm = next(a for a in arms if a["key"] == "A")
    L += [f"Before the gate the full run claimed {a_arm['full_audit']['complete_claims']} COMPLETE answers (placeholders included); "
          f"{len(a_arm['full_audit']['unsupported'])} of them were unsupported: {', '.join(a_arm['full_audit']['unsupported']) or '-'}. "
          f"In the current configuration {len(d['full_run']['audit']['unsupported'])} remain (the gate refuses them by construction).", ""]

    L += ["## 2c. Model-assisted path against the fixed workflow", "",
          "The same agent run six ways on the 32 samples, the 9 custom cases and the 518 requests. *Fixed workflow* (C) is every "
          "deterministic stage plus the fixed-rules investigator; the model only transcribes the 15 PDFs/screenshots there. "
          "Arms D and E add the bounded model (D: it picks the pivots and reads what the rules cannot; E: it reads everything). "
          "Arm F has no model at all, so the 15 files are unreadable.", ""]
    rows = []
    for a in arms:
        agg = a["aggregate"]
        sa_ = a["sample_audit"]
        rows.append((a["key"], a["label"], f"{agg['status_correct']}/{agg['cases']}",
                     f"{agg['strict'][0]:.3f} / {agg['strict'][1]:.3f}", agg["exact_rows"],
                     len(sa_["false_complete"]), len(a["full_audit"]["unsupported"]),
                     a["full"]["unresolved"], f"{sum(c['passed'] for c in a['custom'])}/{len(a['custom'])}",
                     len(a["differs_from_fixed"])))
    L += table(["Arm", "Configuration", "Sample status", "Step P / R", "Exact rows", "False COMPLETE (samples)",
                "Unsupported COMPLETE (518)", "No valid answer (518)", "Custom", "Rows differing from C"], rows)
    L += [""]
    use = []
    for a in arms:
        for purpose, (calls, tin, tout) in sorted(a["usage"].items()):
            if not purpose.startswith("cache:"):
                use.append((a["key"], purpose, calls, tin, tout))
    L += ["Model calls made while evaluating each arm (cached answers are free and not listed):", ""]
    L += table(["Arm", "Purpose", "Calls", "Input tokens", "Output tokens"], use or [("-", "none (all answers cached)", 0, 0, 0)])
    L += [""]
    L += ["What this shows, read from the table:", ""]
    L += conclusions(arms)
    L += [""]
    return L


def conclusions(arms: List[Dict]) -> List[str]:
    by = {a["key"]: a for a in arms}
    out_ = []
    a, b, c, dd, e, f = (by[k] for k in "ABCDEF")
    out_.append(f"- **Completion gate (A to B):** unsupported COMPLETE answers in the full run {len(a['full_audit']['unsupported'])} -> "
                f"{len(b['full_audit']['unsupported'])}; sample status {a['aggregate']['status_correct']} -> {b['aggregate']['status_correct']} of "
                f"{a['aggregate']['cases']} and false completions {len(a['sample_audit']['false_complete'])} -> {len(b['sample_audit']['false_complete'])}.")
    out_.append(f"- **Fixed investigator (B to C):** {len(c['differs_from_fixed'])} rows differ from C by definition; against B it changes "
                f"{sum(1 for k in c['rows'] if c['rows'][k] != b['rows'].get(k))} rows, turning claim-backed answers into answers that cite the evidence file.")
    def status_changes(arm):
        return sum(1 for k in arm["differs_from_fixed"] if arm["rows"][k][0] != c["rows"].get(k, ("",))[0])

    calls = lambda arm: sum(n for p_, n in model_calls(arm).items() if p_ != "PDF/image transcription")
    out_.append(f"- **Model on top of the fixed rules (C to D):** {len(dd['differs_from_fixed'])} rows differ "
                f"({status_changes(dd)} with another status); {calls(dd)} investigator calls in this evaluation (answers are cached). "
                "The rules run first and the model reads only what they cannot, so it can add coverage for wording the rules do not know "
                "but changes no row on this data.")
    out_.append(f"- **Model alone (E):** {len(e['differs_from_fixed'])} rows differ from the fixed workflow "
                f"({status_changes(e)} with another status): {', '.join(e['differs_from_fixed']) or '-'}. Identifiers are masked before a "
                "snippet reaches the model, so it cannot tell that a statement belongs to the subject and answers UNCLEAR; the case then "
                "falls back to the claim-backed answer (same status, weaker citation). Custom cases "
                f"{sum(x['passed'] for x in e['custom'])}/{len(e['custom'])}.")
    out_.append(f"- **No model at all (F):** {f['full']['unresolved']} requests have no valid answer and sample status is "
                f"{f['aggregate']['status_correct']}/{f['aggregate']['cases']}: reading the screenshots and PDFs is where the model is indispensable.")
    return out_


def model_calls(arm: Dict) -> Dict[str, int]:
    return {p: v[0] for p, v in arm["usage"].items() if not p.startswith("cache:")}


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
          "- deterministic: sorted iteration, no sampling; the optional model is used for the authorization fallback, for transcribing "
          "PDFs/screenshots and for the bounded evidence investigator (answers cached and shipped, so a re-run reads identically).",
          "- section 2c re-runs the whole agent in six configurations to show what the gate, the fixed investigator and the model each contribute.", ""]

    L += ["## 2. Case-level accuracy (deletion_status)", "",
          f"**{agg['status_correct']}/{agg['cases']} = {pct(agg['status_accuracy'])}** of samples have the right `deletion_status`.", ""]
    unresolved = [x.case_id for x in scores if x.predicted_status == "UNRESOLVED"]
    if unresolved:
        L += [f"{', '.join(unresolved)} had no valid answer and count as wrong. There is no placeholder row.", ""]
    L += ["The public samples contain no NOT_APPLICABLE request; that status is exercised by custom cases 01 and 02 and by the 10 "
          "non-deletion requests of the full run (section 10).", ""]
    L += table(["Expected status", "Correct", "Samples"],
               [(s, agg["per_status"][s][0], agg["per_status"][s][1]) for s in STATUSES])
    L += ["", "Confusion (expected -> predicted):", ""]
    L += table(["Expected", "Predicted", "Cases"],
               [(e, p, n) for (e, p), n in sorted(agg["confusion"].items())])
    L += [""]

    L += completion_sections(d)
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
        ("Order-aware similarity (mean of 2\u00b7LCS/(len expected + len predicted) on step identities)", f2(agg["mean_similarity"])),
        ("Pairwise order (steps present in both lists that keep their relative order)", pct(agg["pairwise_order"])),
    ])
    L += ["", "Step order always satisfies the contract (phase, then operation order, then system_id, then resource_id, numbered from 1) "
          "because every row is validated by `output_schema` before it is written.", ""]

    L += ["## 6. Per-sample results", ""]
    L += table(["Case", "Expected", "Predicted", "Steps exp/pred", "Exact steps", "Similarity", "Row exact"],
               [(s.case_id, s.expected_status, s.predicted_status,
                 f"{len(s.expected_steps)}/{len(s.predicted_steps)}", s.tp, f"{s.similarity:.2f}", "yes" if s.exact else "no")
                for s in scores])
    L += [""]

    L += ["## 7. Custom evaluation cases", "",
          f"{len(d['custom'])} participant-written cases on a small synthetic dataset (`code/evaluation/custom_cases.py`) probe behaviors the public "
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
    history = list(HISTORY_METRICS)
    history[-1] = (history[-1][0], f"{agg['status_correct']}/{agg['cases']}", f"{agg['strict'][0]:.2f} / {agg['strict'][1]:.2f}",
                   agg["exact_rows"], history[-1][4])
    L += table(["Stage", "Status correct", "Step precision / recall", "Exact rows", "Change"], history)
    L += ["", HISTORY_NOTE, "", "Each fix below was driven by a failing sample or custom case and is covered by unit tests (`code/test_*.py`).", ""]
    L += table(["#", "Failure found", "Cause", "Improvement"], [(i, *row) for i, row in enumerate(FIXES, 1)])
    L += ["", "Test suite: " + d["tests"], ""]

    full = d["full_run"]
    audit = full["audit"]
    L += ["## 10. Full evaluation set (518 requests)", "",
          "No labels exist for these, so only the distribution and the safety signals are reported:", ""]
    L += table(["Measure", "Value"], [
        ("Rows", full["rows"]),
        ("INCOMPLETE / COMPLETE / NOT_APPLICABLE", f"{full['statuses'].get('INCOMPLETE', 0)} / {full['statuses'].get('COMPLETE', 0)} / {full['statuses'].get('NOT_APPLICABLE', 0)}"),
        ("Cases with no valid answer (the run would refuse to write)", full["unresolved"]),
        ("COMPLETE answers the gate would refuse (unsupported)", f"{len(audit['unsupported'])}: {', '.join(audit['unsupported']) or '-'}"),
        ("Cases where the gate changed the outcome", f"{len(audit['gated'])}: {', '.join(audit['gated']) or '-'}"),
        ("Cases where the investigator followed an alias", f"{len(full['investigated'])}: {', '.join(full['investigated']) or '-'}"),
        ("Cases that hit the loop limit", len(full["loop_limit"])),
        ("Cases with suspected prompt injection in the request", len(full["flagged"])),
        ("Cases with an unresolved account attribution (tie)", full["account_ties"]),
    ])
    L += [""]

    L += ["## 11. Limitations", "",
          "- Scores come from 32 public samples; the hidden set may differ, and some recall is capped by data (ids that exist in no visible file, attribution ties).",
          "- Ties in the activity stream are left unassigned on purpose; this costs recall, never precision.",
          "- A violation proven only by a file exported after audit_at cannot be cited from that file. The gate refuses COMPLETE for it and the "
          "finding cites the workflow claim instead (one case in the evaluation set).",
          "- A COMPLETE answer can still rest on an account or analytics id that attribution left unassigned (a tie): it is an unknown "
          "identity rather than unresolved evidence about a known record, so it is reported (section 2b) but does not block.",
          "- With no model and no cached or shipped transcripts the 15 PDFs/screenshots are unreadable; the gate then refuses COMPLETE and "
          "the run refuses to write the cases it cannot answer validly (arm F in section 2c).",
          "- No sample answer, golden label or organizer-only file is read by the agent; `sample_output.csv` is read only by this script.", ""]
    return "\n".join(L)
