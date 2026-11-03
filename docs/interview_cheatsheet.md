# Cheat sheet: Ghost Data Still Exists

**One-liner:** A deterministic, orchestrated audit pipeline with bounded feedback loops. The LLM reads messy PDFs and screenshots, and rules make every decision.

## Pipeline (8 stages, shared case state)

Intake → Authorization → Identity → Evidence gathering → State reconstruction → Policy → Planning → Validation

- The orchestrator owns control flow only. Tools hold the domain logic.
- A new identifier reopens gathering through `learn_identity`. Loops are budgeted, and the case is decided with what was gathered.
- `output_schema.py` is the single output contract. Runs are byte-identical, and rows sort numerically by case id.

## Key logic

| Area | Rule |
|---|---|
| Identity | Current and historical email, phone and SHA-256 hash. Never match on a name alone. 508 of 508 authorized requests resolved (100 via a historical email). |
| State | Each replica is its own copy. Any copy holding the record means PRESENT. A named record outranks listing-inferred absence. Claims and `reported_status` never decide. |
| Policy | 15 rules. A tombstone keeps only `user_id` (exposed PII → redact, never delete). A backup is kept and its restore blocked. |
| Plan | INCOMPLETE: findings, then remediation, then verification (flows and restores first). COMPLETE: cited verification only. |

## Numbers (32 public samples)

Status **32/32** · precision **1.00** · recall **0.93** · exact rows **21/32** · custom cases **7/7**

Full run: 518 rows = 352 INCOMPLETE, 156 COMPLETE (2 fallback), 10 NOT_APPLICABLE. LLM: 15 transcription calls, about $0.19.

## Design decisions to defend

- **Deterministic over ReAct:** every finding cites an id, and runs are reproducible. The cost is recall on unanticipated patterns. Do not claim a ReAct comparison unless you ran one.
- **Ties:** unresolved ties stay unassigned and noted, never guessed. A timing law would resolve 9 of 10 tied samples. It was not shipped because it is a generator artifact.
- **Content clock:** late exports are read if the record's own timestamp is inside `[requested_at, audit_at]`, and never cited. `--strict-file-clock` reverses it (recall 0.896 vs 0.933).
- **Guardrails:** untrusted text is sanitized, flagged sentences are stripped, flagged text never goes to the LLM, and an undecidable case is left unresolved.

## Known weaknesses (say them first)

1. **case_126:** a violation proven only by a late file cannot be cited, so it reads COMPLETE.
2. **Fallback rows (case_33, case_61):** unestablishable state maps to COMPLETE with `steps_json=[]`. User-approved. The base rate favors INCOMPLETE, and the only support is one sample (case_04).
3. **Ties can hide violations.** They cost recall and can cause a false COMPLETE.
4. **case_533-542:** the non-deletion lexicon is unlabeled there. A "don't delete" sentence in plain text can suppress an audit.
5. **Injection blocklist:** the detector is a heuristic. Forged facts inside documents are the uncovered surface.
6. **Sample-tuned choices** (content clock) may not hold on hidden data.

## Prep before the interview

- [ ] Count the COMPLETE rows that have a dropped-tie or unknown-state note.
- [ ] Decide your answer on the late-evidence asymmetry (case_126).
- [ ] Decide what cross-checks document facts against logs or SQL.
- [ ] Decide whether you check that a file's inner timestamp never exceeds its export time.

## Delivery rules

- Lead with the principle, then give the limits before the judge finds them.
- Avoid "agentic", "mathematically necessary", and "the test set is flawed".
- Present sample-tuned choices as measured, reversible decisions.
