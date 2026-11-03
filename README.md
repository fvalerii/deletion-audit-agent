# Ghost Data Still Exists: deletion-audit agent

HackerRank Orchestrate, October 2026. For every request in `dataset/deletion_requests.csv` the agent decides whether
deletion was really requested, rebuilds the state of the person's data at `audit_at` from the supplied evidence, applies
`deletion_rules.csv`, and writes one row to `output.csv`:

```text
case_id,deletion_status,steps_json
```

`COMPLETE` rows carry evidence-backed verification steps; `INCOMPLETE` rows carry the findings, an ordered remediation
plan and the checks that must pass afterwards; `NOT_APPLICABLE` rows (access, correction, export, marketing opt-out) carry `[]`.
The full contract is in [`problem_statement.md`](./problem_statement.md).

## Requirements

- Python 3.9 or newer (developed and tested on 3.12). The standard library is enough to run everything.
- The `anthropic` package (`code/requirements.txt`) and an API key are needed only for the two optional model uses below.
  Without them the agent still runs; PDFs and screenshots are then reported as unreadable (see `--no-llm`).
- The `dataset/` directory must sit next to `code/` (it is not part of `code.zip`).

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r code/requirements.txt        # only needed for the model-backed parts
cp .env.example .env                                  # then put your key in .env (git-ignored)
```

Credentials are read from the environment or from `.env` (`ANTHROPIC_API_KEY=...`); they are never written to
code, logs or reports. Optional variables: `AUDIT_LLM_MODEL` (default `claude-sonnet-5-5`) and `AUDIT_LLM=off`
(never call a model).

## Run

```bash
python3 code/main.py                 # writes output.csv at the repository root (+ code/evaluation/usage_report.md)
```

| Option | Effect |
| --- | --- |
| `--dataset DIR`, `--output FILE` | other input directory / output path |
| `--no-llm` | rules only: no model call; the 15 PDF/PNG files stay unreadable |
| `--strict-file-clock` | do not read files whose manifest capture time is after `audit_at` (default: read them, keep only records dated inside `[requested_at, audit_at]`, never cite them) |
| `--trace FILE` | per-case JSON trace (tool calls, notes, errors) for debugging |
| `--usage-report FILE` / `--no-usage-report` | where to write the model-usage report, or skip it |

The run is deterministic (sorted iteration, no sampling): two runs give byte-identical `output.csv`. Rows are sorted by `case_id` in
numeric order (`case_33` before `case_100`), the order of `dataset/deletion_requests.csv`. Transcripts of the PDFs/screenshots are cached in `.cache/extractions/` (git-ignored); delete
that folder before the run whose usage you want to report, otherwise `usage_report.md` is marked "Not final". The committed
`usage_report.md` was produced by a run with an empty cache, in the same run as the committed `output.csv`.

## Evaluate and test

```bash
python3 code/evaluation/main.py                       # writes code/evaluation/evaluation_report.md
cd code && python3 -B -m unittest discover -p "test_*.py"
```

The evaluation scores the 32 public samples (case status, strict and identity step precision/recall, positional
field accuracy, exact rows, order-aware similarity) and runs seven hand-written custom cases on a synthetic dataset.
`sample_output.csv` is read only by this script; the agent never sees it.

## Results

| Measure | Value |
| --- | --- |
| `output.csv` | 518 rows: 352 `INCOMPLETE`, 156 `COMPLETE` (2 are placeholder rows, `case_33` and `case_61`), 10 `NOT_APPLICABLE` |
| Samples: case status | 32/32 (`case_04` only through the placeholder row) |
| Samples: step precision / recall / F1 (strict) | 1.000 / 0.933 / 0.965 |
| Samples: exact rows | 21/32 |
| Custom cases (synthetic) | 7/7 |
| Unit tests | 144 passing |
| Model use for the committed run | 15 calls, 55,904 tokens, about 0.19 USD (all PDF/image transcription) |

The full reports are `code/evaluation/evaluation_report.md` and `code/evaluation/usage_report.md`.

## How it works

Each request moves through stages driven by `code/orchestrator.py`; domain logic lives in small tools registered per stage.
A tool that learns a new identifier or resource sends the case back to evidence gathering (bounded; when the loop budget is
used up the case is decided with what was gathered, never failed).

| Stage | Tool | What it does |
| --- | --- | --- |
| AUTHORIZATION | `tools/authorization.py` | multilingual rule classifier: does the text ask for deletion? A model is asked only when the rules cannot tell (`tools/llm_authorization.py`); injected sentences are stripped first (`guardrails.py`) |
| IDENTITY_RESOLUTION | `tools/identity.py` | request email (current or historical) -> user, with every email, hash and phone known at `audit_at` |
| EVIDENCE_GATHERING | `tools/sources/*` | one tool per source: JSON/TXT records, SQL snapshots (primary and replicas), six log formats, PDFs and screenshots, the activity stream. Each emits neutral "sightings" (resource present/absent/claimed, identifiers, flags) |
| STATE_RECONSTRUCTION | `tools/attribution.py`, `tools/reconstruction.py` | attributes account and analytics ids that no evidence ties to an identifier by elimination over the shared activity stream; rebuilds each resource's state across copies (replication drift) |
| POLICY_APPLICATION | `tools/policy.py` | applies `deletion_rules.csv` (delete / redact / anonymize / retain; tombstones are redacted, never deleted; backups are kept but their restore is blocked; enabled data flows are disabled) |
| PLANNING | `tools/planner.py` | findings, ordered remediation, verification; COMPLETE vs INCOMPLETE |
| VALIDATION | `output_schema.py` | every row is checked against the contract (phases, operation/state pairs, ordering, numbering, evidence rules) before it is written |

Design points worth knowing:

- **Evidence is read through sources, not by case.** Adding a source means subclassing `tools/sources/base.Source` and listing it in `tools/sources/__init__.py`.
- **Claims are not proof.** `reported_status` and activity `reported_result` never decide a resource's state.
- **Time.** Evidence for a case is used only inside `[requested_at, audit_at]` by the record's own timestamp. Anything later is forbidden; anything earlier belongs to an older request by the same person. A file *exported* after `audit_at` may hold records dated before it; those records are used (content clock) but such a file is never cited.
- **Absence** is claimed only from a complete listing or an explicit "not found"; a record that names the resource always outranks absence inferred from a snapshot built for other cases.
- **Ties are not guessed.** When the activity stream fits an account or analytics id to two or more cases equally, it is left out rather than assigning another person's record.
- **Placeholder rows.** A request that is authorized but whose state cannot be established still gets a row (`COMPLETE`, `[]`) so the output has one row per request; they are listed in the run summary and the evaluation report.
- **Prompt-injection safety.** Request text, log lines and document transcripts are untrusted: sanitized, injected sentences removed, never concatenated into instructions, and models have no tools and only schema-limited or transcript-only outputs.

## Model use

Only two things call a model (`claude-sonnet-5-5`, Anthropic API); everything else is deterministic code. Prompts are the
`SYSTEM_PROMPT` constants in `code/tools/llm_authorization.py` and `code/tools/extractors.py`.

1. Authorization fallback, for request texts the rules cannot classify (none were needed on the evaluation set).
2. Transcription of the 15 PDF/PNG evidence files so the document source can read the resource rows printed on them.

In the run that produced `output.csv`, the transcription made 15 calls (45,800 input and 10,104 output tokens, about 0.19 USD)
and the authorization fallback made none. The per-model table is in `code/evaluation/usage_report.md`.

## Repository layout

```text
README.md                    this file
output.csv                   the answers (518 rows)
code/
  main.py                    entry point
  pipeline.py                wires the stage tools; builds the orchestrator
  orchestrator.py state.py   control flow and per-case state
  input_schema.py output_schema.py   dataset loading and the output contract
  guardrails.py env.py usage.py      injection defence, .env loader, model-usage accounting
  tools/                     authorization, identity, attribution, reconstruction, policy, planner, extractors
  tools/sources/             one module per evidence source
  evaluation/                main.py, metrics, custom cases, evaluation_report.md, usage_report.md
  test_*.py                  unit tests (standard library unittest)
dataset/                     participant-facing data (not packaged)
```

## Known limitations

- Account and anonymized-analytics ids that only the activity stream implies are left out when two or more cases fit equally (about a fifth of the evaluation requests lack that verification step).
- A few expected ids appear in no participant-visible file and cannot be recovered.
- A violation proven only by a file exported after `audit_at` cannot be cited, so it is not reported (one such case in the evaluation set; it reads `COMPLETE` and is noted in the trace).
- Attribution by elimination can still pick the wrong id when the remaining candidates fit the reported status equally and nothing else separates them; one such pick looks wrong (`case_103`: a lookup dated after its audit time ties the chosen account id to another person, so it cannot be used for that case).
- Follow-up that is investigated but not in this code: the deletion worker's events for one request follow a fixed schedule (steps of 7 or 19 minutes with a regular second-level pattern), and so does the account event relative to them. A prototype that used this to break ties resolved 9 of the 10 tied sample resources with no wrong assignment on the samples (attributed resources in the full cohort rose from 182 to 330), but it was found late and is not part of the submitted pipeline. Trace ids in the readback logs carry no identifier for the tied resources, so they give no signal; server and region fields were not examined.
- Scores in the evaluation report come from 32 public samples and may not carry over to the hidden set.
- Cost figures use list prices entered by hand; check them against the provider's current price list.

## Packaging

From the repository root, without the dataset:

```bash
zip -r code.zip README.md .env.example code -x "*/__pycache__/*" "*/.venv/*" "*/venv/*" "*/.git/*" "*/.DS_Store" "*/.cache/*"
```

`code.zip` contains the code, the README, `.env.example` and `code/evaluation/{evaluation_report.md,usage_report.md}`. It does not contain
`dataset/`, `.env`, `.venv/`, `.cache/` or any nested archive.
