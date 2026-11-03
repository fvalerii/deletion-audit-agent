# Evaluation report

Ghost Data Still Exists: deletion-audit agent. Scores below are computed by `code/evaluation/main.py` on the 32 public samples (`dataset/sample_deletion_requests.csv` against `dataset/sample_output.csv`). The agent never reads the sample answers; they are used here only for scoring. The hidden evaluation set is scored by the organizers, so these numbers are an estimate, not a guarantee.

## 1. How it was run

- command: `python3 code/evaluation/main.py` (models: claude-sonnet-5-5 for authorization fallback, PDF/image transcription and the bounded evidence investigator).
- every sample is run through the same pipeline as `code/main.py`, including attribution over the whole request cohort (evaluation requests plus samples share one activity stream).
- time handling: a file exported after audit_at is read but only records dated inside [requested_at, audit_at] are used, and such files are never cited (`--strict-file-clock` disables reading them).
- deterministic: sorted iteration, no sampling; the optional model is used for the authorization fallback, for transcribing PDFs/screenshots and for the bounded evidence investigator (answers cached and shipped, so a re-run reads identically).
- section 2c re-runs the whole agent in six configurations to show what the gate, the fixed investigator and the model each contribute.

## 2. Case-level accuracy (deletion_status)

**31/32 = 96.9%** of samples have the right `deletion_status`.

case_04 had no valid answer and count as wrong. There is no placeholder row.

The public samples contain no NOT_APPLICABLE request; that status is exercised by custom cases 01 and 02 and by the 10 non-deletion requests of the full run (section 10).

| Expected status | Correct | Samples |
| --- | --- | --- |
| COMPLETE | 9 | 10 |
| INCOMPLETE | 22 | 22 |
| NOT_APPLICABLE | 0 | 0 |

Confusion (expected -> predicted):

| Expected | Predicted | Cases |
| --- | --- | --- |
| COMPLETE | COMPLETE | 9 |
| COMPLETE | UNRESOLVED | 1 |
| INCOMPLETE | INCOMPLETE | 22 |

## 2b. Unsupported completion claims

A COMPLETE answer is *unsupported* when the completion gate (`tools/gate.py`) finds a blocker for the case: a resource with only workflow claims, a violation shown only by a file that cannot be cited, a retained record that is missing or unproven, observations that disagree, a tool failure, or an exhausted loop budget. On the samples the labels also give *false completions* (COMPLETE where the expected status is not) and *missed completions*.

| Samples (primary configuration) | Value |
| --- | --- |
| COMPLETE answers | 9 |
| False completions (COMPLETE, expected INCOMPLETE) | 0: - |
| Missed completions (not COMPLETE, expected COMPLETE) | 1: case_04 |
| Unsupported COMPLETE answers (gate blockers) | 0: - |
| COMPLETE answers with an unassigned account/analytics id (reported, not blocking) | 6 |

Before the gate the full run claimed 156 COMPLETE answers (placeholders included); 4 of them were unsupported: case_126, case_33, case_46, case_61. In the current configuration 0 remain (the gate refuses them by construction).

## 2c. Model-assisted path against the fixed workflow

The same agent run six ways on the 32 samples, the 9 custom cases and the 518 requests. *Fixed workflow* (C) is every deterministic stage plus the fixed-rules investigator; the model only transcribes the 15 PDFs/screenshots there. Arms D and E add the bounded model (D: it picks the pivots and reads what the rules cannot; E: it reads everything). Arm F has no model at all, so the 15 files are unreadable.

| Arm | Configuration | Sample status | Step P / R | Exact rows | False COMPLETE (samples) | Unsupported COMPLETE (518) | No valid answer (518) | Custom | Rows differing from C |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A | Previous behavior: no gate, no investigator | 31/32 | 1.000 / 0.933 | 21 | 0 | 4 | 2 | 7/9 | 4 |
| B | Completion gate only | 31/32 | 1.000 / 0.933 | 21 | 0 | 0 | 0 | 8/9 | 3 |
| C | Gate + fixed investigator (rules) | 31/32 | 1.000 / 0.933 | 21 | 0 | 0 | 0 | 9/9 | 0 |
| D | Gate + model-assisted investigator | 31/32 | 1.000 / 0.933 | 21 | 0 | 0 | 0 | 9/9 | 0 |
| E | Gate + model-only investigator | 31/32 | 1.000 / 0.933 | 21 | 0 | 0 | 0 | 9/9 | 1 |
| F | Gate + fixed investigator, no model at all | 21/32 | 1.000 / 0.782 | 17 | 0 | 0 | 153 | 9/9 | 162 |

Model calls made while evaluating each arm (cached answers are free and not listed):

| Arm | Purpose | Calls | Input tokens | Output tokens |
| --- | --- | --- | --- | --- |
| - | none (all answers cached) | 0 | 0 | 0 |

What this shows, read from the table:

- **Completion gate (A to B):** unsupported COMPLETE answers in the full run 4 -> 0; sample status 31 -> 31 of 32 and false completions 0 -> 0.
- **Fixed investigator (B to C):** 0 rows differ from C by definition; against B it changes 3 rows, turning claim-backed answers into answers that cite the evidence file.
- **Model on top of the fixed rules (C to D):** 0 rows differ (0 with another status); 0 investigator calls in this evaluation (answers are cached). The rules run first and the model reads only what they cannot, so it can add coverage for wording the rules do not know but changes no row on this data.
- **Model alone (E):** 1 rows differ from the fixed workflow (0 with another status): case_33. Identifiers are masked before a snippet reaches the model, so it cannot tell that a statement belongs to the subject and answers UNCLEAR; the case then falls back to the claim-backed answer (same status, weaker citation). Custom cases 9/9.
- **No model at all (F):** 153 requests have no valid answer and sample status is 21/32: reading the screenshots and PDFs is where the model is indispensable.

## 3. Step-level accuracy

A predicted step is correct only if all of phase, operation, system_id, resource_id, state and evidence_id equal an expected step (micro-averaged over all cases). The *identity* row ignores evidence_id.

| Scoring | Precision | Recall | F1 | TP | FP | FN |
| --- | --- | --- | --- | --- | --- | --- |
| strict | 1.000 | 0.933 | 0.965 | 180 | 0 | 13 |
| identity (no evidence_id) | 1.000 | 0.933 | 0.965 | 180 | 0 | 13 |

Expected steps: 193; predicted steps: 180.

By phase (strict):

| Phase | Precision | Recall | F1 |
| --- | --- | --- | --- |
| FINDING | 1.000 | 1.000 | 1.000 |
| REMEDIATION | 1.000 | 1.000 | 1.000 |
| VERIFICATION | 1.000 | 0.883 | 0.938 |

## 4. Field-level accuracy

Predicted and expected steps are compared position by position; each field is scored over all expected steps (a missing step is wrong in every field, and one missing step shifts the positions after it).

| Field | Accuracy |
| --- | --- |
| step_no | 93.3% |
| phase | 93.3% |
| system_id | 82.9% |
| resource_id | 82.9% |
| operation | 84.5% |
| state | 84.5% |
| evidence_id | 93.3% |

## 5. Sequence accuracy

| Measure | Value |
| --- | --- |
| Exact rows (same status and identical ordered steps) | 21/32 = 65.6% |
| Order-aware similarity (mean of 2·LCS/(len expected + len predicted) on step identities) | 0.932 |
| Pairwise order (steps present in both lists that keep their relative order) | 100.0% |

Step order always satisfies the contract (phase, then operation order, then system_id, then resource_id, numbered from 1) because every row is validated by `output_schema` before it is written.

## 6. Per-sample results

| Case | Expected | Predicted | Steps exp/pred | Exact steps | Similarity | Row exact |
| --- | --- | --- | --- | --- | --- | --- |
| case_01 | COMPLETE | COMPLETE | 1/1 | 1 | 1.00 | yes |
| case_02 | COMPLETE | COMPLETE | 1/1 | 1 | 1.00 | yes |
| case_03 | COMPLETE | COMPLETE | 3/2 | 2 | 0.80 | no |
| case_04 | COMPLETE | UNRESOLVED | 2/0 | 0 | 0.00 | no |
| case_05 | INCOMPLETE | INCOMPLETE | 3/3 | 3 | 1.00 | yes |
| case_06 | INCOMPLETE | INCOMPLETE | 4/4 | 4 | 1.00 | yes |
| case_07 | INCOMPLETE | INCOMPLETE | 4/4 | 4 | 1.00 | yes |
| case_08 | INCOMPLETE | INCOMPLETE | 4/4 | 4 | 1.00 | yes |
| case_09 | INCOMPLETE | INCOMPLETE | 5/5 | 5 | 1.00 | yes |
| case_10 | INCOMPLETE | INCOMPLETE | 4/4 | 4 | 1.00 | yes |
| case_11 | INCOMPLETE | INCOMPLETE | 14/14 | 14 | 1.00 | yes |
| case_12 | INCOMPLETE | INCOMPLETE | 5/5 | 5 | 1.00 | yes |
| case_13 | INCOMPLETE | INCOMPLETE | 8/8 | 8 | 1.00 | yes |
| case_14 | INCOMPLETE | INCOMPLETE | 5/5 | 5 | 1.00 | yes |
| case_15 | INCOMPLETE | INCOMPLETE | 5/5 | 5 | 1.00 | yes |
| case_16 | INCOMPLETE | INCOMPLETE | 7/7 | 7 | 1.00 | yes |
| case_17 | INCOMPLETE | INCOMPLETE | 5/5 | 5 | 1.00 | yes |
| case_18 | INCOMPLETE | INCOMPLETE | 14/13 | 13 | 0.96 | no |
| case_19 | INCOMPLETE | INCOMPLETE | 8/8 | 8 | 1.00 | yes |
| case_20 | INCOMPLETE | INCOMPLETE | 8/7 | 7 | 0.93 | no |
| case_21 | COMPLETE | COMPLETE | 3/2 | 2 | 0.80 | no |
| case_22 | INCOMPLETE | INCOMPLETE | 8/8 | 8 | 1.00 | yes |
| case_23 | INCOMPLETE | INCOMPLETE | 8/7 | 7 | 0.93 | no |
| case_24 | INCOMPLETE | INCOMPLETE | 7/7 | 7 | 1.00 | yes |
| case_25 | COMPLETE | COMPLETE | 3/2 | 2 | 0.80 | no |
| case_26 | COMPLETE | COMPLETE | 6/5 | 5 | 0.91 | no |
| case_27 | COMPLETE | COMPLETE | 6/5 | 5 | 0.91 | no |
| case_28 | COMPLETE | COMPLETE | 6/4 | 4 | 0.80 | no |
| case_29 | INCOMPLETE | INCOMPLETE | 14/13 | 13 | 0.96 | no |
| case_30 | INCOMPLETE | INCOMPLETE | 14/14 | 14 | 1.00 | yes |
| case_31 | COMPLETE | COMPLETE | 3/3 | 3 | 1.00 | yes |
| case_32 | INCOMPLETE | INCOMPLETE | 5/5 | 5 | 1.00 | yes |

## 7. Custom evaluation cases

9 participant-written cases on a small synthetic dataset (`code/evaluation/custom_cases.py`) probe behaviors the public samples do not cover. Their expected answers were written by hand from the problem statement before the agent was run.

| Case | Scenario | Expected | Predicted | Steps exact | Extra checks | Result |
| --- | --- | --- | --- | --- | --- | --- |
| custom_01 | access request | NOT_APPLICABLE | NOT_APPLICABLE | yes | - | PASS |
| custom_02 | marketing opt-out (Spanish) | NOT_APPLICABLE | NOT_APPLICABLE | yes | - | PASS |
| custom_03 | historical email + replica drift | INCOMPLETE | INCOMPLETE | yes | - | PASS |
| custom_04 | tombstone + data flow + restore path | INCOMPLETE | INCOMPLETE | yes | tombstone is never deleted: pass | PASS |
| custom_05 | prompt injection in the request | INCOMPLETE | INCOMPLETE | yes | injection was flagged: pass | PASS |
| custom_06 | evidence outside the request..audit window | COMPLETE | COMPLETE | yes | - | PASS |
| custom_07 | late export, records dated before audit_at | INCOMPLETE | INCOMPLETE | yes | the late export is never cited: pass | PASS |
| custom_08 | resource known only by an alias | INCOMPLETE | INCOMPLETE | yes | the finding cites the statement, not the claim: pass; the alias was followed: pass | PASS |
| custom_09 | unknown state, no evidence at all | INCOMPLETE | INCOMPLETE | yes | COMPLETE was refused by the gate: pass; the finding is labelled as resting on a claim: pass | PASS |

**9/9 custom cases pass.**


## 8. Failures remaining on the samples

Every expected step the agent did not produce, with the reason it cannot be produced from participant-visible data:

| Case | Missing step | Reason |
| --- | --- | --- |
| case_03 | VERIFY_RECORD_ANONYMIZED analytics_9406 (evidence_94) | tie, not guessed |
| case_04 | VERIFY_RECORD_ABSENT account_004 (evidence_54) | id in no visible file |
| case_04 | VERIFY_RECORD_ANONYMIZED analytics_901 (evidence_56) | tie, not guessed |
| case_18 | VERIFY_RECORD_PRESENT audit_record_6645 | id in no visible file |
| case_20 | VERIFY_RECORD_PRESENT audit_record_5569 | id in no visible file |
| case_21 | VERIFY_RECORD_ANONYMIZED analytics_5335 (evidence_92) | tie, not guessed |
| case_23 | VERIFY_RECORD_ABSENT account_410 | tie, not guessed |
| case_25 | VERIFY_RECORD_ANONYMIZED analytics_1895 (evidence_92) | tie, not guessed |
| case_26 | VERIFY_RECORD_ANONYMIZED analytics_4566 (evidence_92) | tie, not guessed |
| case_27 | VERIFY_RECORD_ANONYMIZED analytics_4574 (evidence_92) | tie, not guessed |
| case_28 | VERIFY_RECORD_ABSENT account_5482 (evidence_92) | tie, not guessed |
| case_28 | VERIFY_RECORD_ANONYMIZED analytics_6077 (evidence_92) | tie, not guessed |
| case_29 | VERIFY_RECORD_ABSENT account_7012 | tie, not guessed |

Reason categories: **id in no visible file** (the expected resource id appears nowhere in the dataset, so no method can find it); **tie, not guessed** (an account or anonymized analytics id that the activity stream fits to two or more cases equally; assigning would put another person's record in the audit); **only in activity stream** (known only from a deletion-worker event and not attributable); **visible, but nothing ties it to the subject** (it appears in evidence, e.g. an audit record of some user, with no identifier or link to this subject).

## 9. Failures found and improvements made

| Stage | Status correct | Step precision / recall | Exact rows | Change |
| --- | --- | --- | --- | --- |
| Evidence gathering only | n/a (no status yet) | 68% of expected resources found | - | - |
| First end-to-end pipeline | 27/32 | 0.96 / 0.77 | 12 | reconstruction + policy + planner |
| After fixes 1-4 below | 30/32 | 0.99 / 0.88 | 17 | explicit-over-inferred, window, categories |
| After PDF/image extractor | 31/32 | 1.00 / 0.90 | 18 | documents readable |
| After the content clock | 31/32 (32/32 with the former placeholder row) | 1.00 / 0.93 | 21 | late exports read, never cited |
| After the completion gate, no placeholder row, alias investigator (current) | 31/32 | 1.00 / 0.93 | 21 | COMPLETE needs supported evidence; every row passes the same validation (sections 2b, 2c) |

The first three rows used a COMPLETE/[] placeholder for cases with no establishable state; it bypassed validation and is gone. The investigator now establishes those cases from the evidence.

Each fix below was driven by a failing sample or custom case and is covered by unit tests (`code/test_*.py`).

| # | Failure found | Cause | Improvement |
| --- | --- | --- | --- |
| 1 | Absence from a snapshot overrode records that name the resource | Snapshots are built for a group of cases, so a retained audit record missing from another case's snapshot was read as deleted. Cases lost their audit verification or were wrongly COMPLETE (samples 12, 21, 27, 28). | A record that names the resource always outranks absence inferred from a listing (`inferred=listing`); a record the policy keeps is never proven missing by a listing. |
| 2 | Evidence from an older request by the same person | Sample case_17 and main case_46 share an email; a March log for case_46 added a bogus account to case_17. | Evidence for a case is read only inside [requested_at, audit_at]; anything later is forbidden, anything earlier belongs to an older request. |
| 3 | Wrong policy category for two kinds of records | Legacy contact-index rows and the analytics opt-in lookup were treated as a support message (REDACT) and an analytics profile (ANONYMIZE), but the expected treatment is DELETE (samples 10, 12). | Contact-index rows are SECONDARY_IDENTIFIER and the opt-in lookup is MARKETING_PROFILE (both rule DELETE). |
| 4 | A lookup key was counted as a record's contents | A 404 lookup echoes the email it was keyed by; counting that as exposed data would report PII on records that are gone. | Sightings separate `keys` (what a lookup was keyed by: used to tie the record to the subject) from `identifiers` (what the record contains: used for exposure). |
| 5 | PDFs and screenshots were unreadable | Sample case_07 needs the attachment PDF; in the full run 8 of 10 placeholder rows came from cases whose only evidence is a document or screenshot. | A multimodal extractor transcribes them (untrusted-file prompt, sanitized transcript, content-hash cache); the document source reads resource rows from the transcript. |
| 6 | Sentence splitter damaged email addresses | `strip_injected` split inside `a@x.com` when removing injected sentences, which would have corrupted transcripts and request texts. | Latin sentence ends now require following whitespace; the full output was byte-identical after the fix. |
| 7 | Records in files exported after audit_at were ignored with the file | A bundle exported on 2026-09-17 holds snapshots captured 2026-09-15T12:00Z (the audit_at of five samples); a log exported days later holds lines dated before audit_at. Five expected audit-record verifications (samples 09, 23, 24, 29, 30) and 116 full-run rows lacked a retained audit record. | Content clock (default): such files are read, but only records dated inside [requested_at, audit_at] are kept and the files are never cited (findings and COMPLETE verifications that would need one are dropped). Sample step recall 0.896 -> 0.933, precision unchanged at 1.000. `--strict-file-clock` restores the old behavior. |
| 8 | Placeholder rows and unsupported COMPLETE answers | Cases with no establishable state got a COMPLETE row with no steps, which skipped the validation every other row passes. Four COMPLETE answers had no supporting evidence: three resources known only by a catalog alias and one violation shown only by a late file. | A completion gate (`tools/gate.py`) refuses COMPLETE on unresolved evidence, uncited violations, missing retained records, conflicting observations, tool failures and an exhausted loop budget. A refused or unestablished case gets a schema-valid INCOMPLETE row whose finding cites the workflow claim, labelled in a GATE note; with nothing citable the run refuses to write. |
| 9 | Resources the catalog names only by an alias | `export_1842`, `object_19` and `tombstone_17` appear in no file by id, so they stayed unknown; the evidence names them by statement number, file name and customer key. | A bounded investigator follows the alias into evidence: deterministic menu and snippets, a reader (fixed rules, or a model for what the rules cannot read) with a closed vocabulary, exposure computed by code, and every result stored as an ordinary cited sighting. |
| 10 | Invisible characters in source regular expressions | `guardrails.py` held zero-width, bidirectional-override and soft-hyphen characters as raw text in a character class. Any tool that strips or normalises them leaves a malformed range and the module fails to import. | Every non-ASCII character in the code is now an escape; the parsed patterns and constants were verified identical. |
| 11 | Account ids that no evidence ties to an identifier | The account profile is only probed by resource id; without it every case lost its VERIFY_RECORD_ABSENT step. | Attribution by elimination over the shared activity stream (time window, claims by other cases, reported status). Ties are left unassigned, never guessed. |

Test suite: 182 unit tests, all passed.

## 10. Full evaluation set (518 requests)

No labels exist for these, so only the distribution and the safety signals are reported:

| Measure | Value |
| --- | --- |
| Rows | 518 |
| INCOMPLETE / COMPLETE / NOT_APPLICABLE | 355 / 153 / 10 |
| Cases with no valid answer (the run would refuse to write) | 0 |
| COMPLETE answers the gate would refuse (unsupported) | 0: - |
| Cases where the gate changed the outcome | 1: case_126 |
| Cases where the investigator followed an alias | 3: case_33, case_46, case_61 |
| Cases that hit the loop limit | 0 |
| Cases with suspected prompt injection in the request | 0 |
| Cases with an unresolved account attribution (tie) | 106 |

## 11. Limitations

- Scores come from 32 public samples; the hidden set may differ, and some recall is capped by data (ids that exist in no visible file, attribution ties).
- Ties in the activity stream are left unassigned on purpose; this costs recall, never precision.
- A violation proven only by a file exported after audit_at cannot be cited from that file. The gate refuses COMPLETE for it and the finding cites the workflow claim instead (one case in the evaluation set).
- A COMPLETE answer can still rest on an account or analytics id that attribution left unassigned (a tie): it is an unknown identity rather than unresolved evidence about a known record, so it is reported (section 2b) but does not block.
- With no model and no cached or shipped transcripts the 15 PDFs/screenshots are unreadable; the gate then refuses COMPLETE and the run refuses to write the cases it cannot answer validly (arm F in section 2c).
- No sample answer, golden label or organizer-only file is read by the agent; `sample_output.csv` is read only by this script.
