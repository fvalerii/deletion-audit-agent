# Ghost Data Still Exists — Deletion-Audit Agent

<p align="center">
  <img src="https://img.shields.io/badge/HackerRank%20Orchestrate-Oct%202026-2EC866?style=for-the-badge&logo=hackerrank&logoColor=white" alt="HackerRank Orchestrate Oct 2026"/>
  <img src="https://img.shields.io/badge/Bronze%20Medal-592%20%2F%204%2C094-CD7F32?style=for-the-badge" alt="Bronze Medal 592/4094"/>
  <img src="https://img.shields.io/badge/Python-3.9%2B-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.9+"/>
  <img src="https://img.shields.io/badge/Claude-Sonnet%205.5-D97757?style=for-the-badge" alt="Claude Sonnet 5.5"/>
  <img src="https://img.shields.io/badge/Strict%20F1-0.965-0F766E?style=for-the-badge" alt="Strict F1 0.965"/>
  <img src="https://img.shields.io/badge/Tests-182%20Passing-22C55E?style=for-the-badge" alt="182 Passing Tests"/>
  <img src="https://img.shields.io/badge/API%20Cost-~%240.20-1E293B?style=for-the-badge" alt="API Cost ~$0.20"/>
</p>

<p align="center">
  <img src="./assets/hackerrank-orchestrate-october26.gif" alt="HackerRank Orchestrate Certificate" width="600"/>
</p>
*HackerRank Orchestrate Hackathon (October 2026) — Bronze Medal (Ranked 592 / 4,094)*

---

For every request in `dataset/deletion_requests.csv`, the agent decides whether deletion was really requested, rebuilds the state of the person's data at `audit_at` from the supplied evidence, applies `deletion_rules.csv`, and writes one row to `output.csv`:

```text
case_id,deletion_status,steps_json
```

`COMPLETE` rows carry evidence-backed verification steps; `INCOMPLETE` rows carry the findings, an ordered remediation plan, and the checks that must pass afterwards; `NOT_APPLICABLE` rows (access, correction, export, marketing opt-out) carry `[]`. The full contract is in [`problem_statement.md`](./problem_statement.md).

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

Credentials are read from the environment or from `.env` (`ANTHROPIC_API_KEY=...`); they are never written to code, logs, or reports. Optional variables: `AUDIT_LLM_MODEL` (default `claude-sonnet-5-5`) and `AUDIT_LLM=off` (never call a model).

## Run

```bash
python3 code/main.py                 # writes output.csv at the repository root (+ code/evaluation/usage_report.md)
```

| Option | Effect |
| --- | --- |
| `--dataset DIR`, `--output FILE` | other input directory / output path |
| `--no-llm` | never call a model; cached and shipped model answers (see `code/precomputed/`) are still read |
| `--investigator rules\|assisted\|model` | who picks and reads alias pivots for unknown resources: fixed rules, rules plus a bounded model (default), or the model alone |
| `--strict-file-clock` | do not read files whose manifest capture time is after `audit_at` (default: read them, keep only records dated inside `[requested_at, audit_at]`, never cite them) |
| `--trace FILE` | per-case JSON trace (tool calls, notes, errors) for debugging |
| `--usage-report FILE` / `--no-usage-report` | where to write the model-usage report, or skip it |

The run is deterministic (sorted iteration, no sampling): two runs give byte-identical `output.csv`. Rows are sorted by `case_id` in
numeric order (`case_33` before `case_100`), the order of `dataset/deletion_requests.csv`. Transcripts of the PDFs/screenshots are cached in `.cache/extractions/` (git-ignored); delete
that folder before the run whose usage you want to report, otherwise `usage_report.md` is marked "Not final". The committed
`usage_report.md` was produced by a run with an empty cache, in the same run as the committed `output.csv`.

`code/precomputed/` holds the model answers from that run (the 15 transcripts and the investigator's answers, keyed by content hash and model).
They are read before any API call, so a run **without an API key reproduces `output.csv` byte for byte**; they are derived from the dataset
files, so delete the folder to force live calls (a different `AUDIT_LLM_MODEL` also misses them).

## Evaluate and test

```bash
python3 code/evaluation/main.py                       # writes code/evaluation/evaluation_report.md
cd code && python3 -B -m unittest discover -p "test_*.py"
```

The evaluation scores the 32 public samples (case status, strict and identity step precision/recall, positional
field accuracy, exact rows, order-aware similarity) and runs nine hand-written custom cases on a synthetic dataset. It also runs the agent in six
configurations (previous behavior, gate only, fixed investigator, model-assisted, model-only, no model) to show what each part contributes.
`sample_output.csv` is read only by this script; the agent never sees it.

## Results

| Measure | Value |
| --- | --- |
| `output.csv` | 518 rows: 355 `INCOMPLETE`, 153 `COMPLETE`, 10 `NOT_APPLICABLE`; every row passes the same validation |
| Unsupported `COMPLETE` answers | 0 (the earlier version had 4: `case_33`, `case_46`, `case_61`, `case_126`) |
| Samples: case status | 31/32 (`case_04` knows no resource at all, so it gets no answer instead of a placeholder); 0 false completions |
| Samples: step precision / recall / F1 (strict) | 1.000 / 0.933 / 0.965 |
| Samples: exact rows | 21/32 |
| Custom cases (synthetic) | 9/9 |
| Unit tests | 182 passing |
| Model use for the committed run | 19 calls, 59,208 tokens, about 0.20 USD (15 transcriptions, 3 action selections, 1 reading) |

The full reports are `code/evaluation/evaluation_report.md` and `code/evaluation/usage_report.md`.

## How it works

Each request moves through stages driven by `code/orchestrator.py`; domain logic lives in small tools registered per stage.
A tool that learns a new identifier or resource sends the case back to evidence gathering (bounded; when the loop budget is
used up the completion gate refuses `COMPLETE`).

| Stage | Tool | What it does |
| --- | --- | --- |
| AUTHORIZATION | `tools/authorization.py` | multilingual rule classifier: does the text ask for deletion? A model is asked only when the rules cannot tell (`tools/llm_authorization.py`); injected sentences are stripped first (`guardrails.py`) |
| IDENTITY_RESOLUTION | `tools/identity.py` | request email (current or historical) -> user, with every email, hash and phone known at `audit_at` |
| EVIDENCE_GATHERING | `tools/sources/*` | one tool per source: JSON/TXT records, SQL snapshots (primary and replicas), six log formats, PDFs and screenshots, the activity stream. Each emits neutral "sightings" (resource present/absent/claimed, identifiers, flags) |
| STATE_RECONSTRUCTION | `tools/attribution.py`, `tools/reconstruction.py`, `tools/investigator.py` | attributes account and analytics ids that no evidence ties to an identifier by elimination over the shared activity stream; rebuilds each resource's state across copies (replication drift) |
| POLICY_APPLICATION | `tools/policy.py` | applies `deletion_rules.csv` (delete / redact / anonymize / retain; tombstones are redacted, never deleted; backups are kept but their restore is blocked; enabled data flows are disabled) |
| PLANNING | `tools/planner.py`, `tools/gate.py` | findings, ordered remediation, verification; `COMPLETE` only if the completion gate finds no blocker, otherwise a valid `INCOMPLETE` |
| VALIDATION | `output_schema.py` | every row is checked against the contract (phases, operation/state pairs, ordering, numbering, evidence rules) before it is written |

Design points worth knowing:

- **Evidence is read through sources, not by case.** Adding a source means subclassing `tools/sources/base.Source` and listing it in `tools/sources/__init__.py`.
- **Claims are not proof.** `reported_status` and activity `reported_result` never decide a resource's state.
- **Time.** Evidence for a case is used only inside `[requested_at, audit_at]` by the record's own timestamp. Anything later is forbidden; anything earlier belongs to an older request by the same person. A file *exported* after `audit_at` may hold records dated before it; those records are used (content clock) but such a file is never cited.
- **Absence** is claimed only from a complete listing or an explicit "not found"; a record that names the resource always outranks absence inferred from a snapshot built for other cases.
- **Ties are not guessed.** When the activity stream fits an account or analytics id to two or more cases equally, it is left out rather than assigning another person's record.
- **Completion gate.** `COMPLETE` is refused (the case becomes `INCOMPLETE`) on a resource with only workflow claims, a violation shown only by a file that cannot be cited, a retained record that is missing or unproven, observations that disagree, a tool failure, or an exhausted loop budget. The `INCOMPLETE` row is built by the same planner and passes the same validator; its finding cites the workflow claim and a `GATE:` note says so. When nothing citable exists the run refuses to write rather than invent a row; there is no placeholder.
- **Bounded investigator.** Some resources are named by the catalog only through an alias (a file name, a statement number, a customer key). `tools/investigator.py` finds the evidence files that mention the alias, cuts short snippets, and a reader labels each one with a closed vocabulary (present, absent, redacted, anonymized, not about the resource, unclear). The fixed rules read first; a model may choose which pivots to follow and read what the rules cannot. The model sees masked snippets, never decides policy, cannot invent exposure (computed from the text), and any failure leaves the resource unknown, which the gate then reports.
- **Prompt-injection safety.** Request text, log lines and document transcripts are untrusted: sanitized, injected sentences removed, never concatenated into instructions, and models have no tools and only schema-limited or transcript-only outputs.

## Model use

Three things call a model (`claude-sonnet-5-5`, Anthropic API); everything else, including every policy check and the completion gate, is deterministic code. Prompts are the
`SYSTEM_PROMPT` constants in `code/tools/llm_authorization.py`, `code/tools/extractors.py` and `code/tools/llm_investigator.py`.

1. Authorization fallback, for request texts the rules cannot classify (none were needed on the evaluation set).
2. Transcription of the 15 PDF/PNG evidence files so the document source can read the resource rows printed on them.
3. The bounded evidence investigator: choosing which alias pivots to follow and reading snippets the fixed rules cannot. On this data it changes no row (section 2c of the evaluation report); its value here is a measured comparison, and fixed rules remain the fallback.

In the run that produced `output.csv` there were 19 calls: 15 transcriptions (45,800 input / 10,130 output tokens), 3 action selections and 1 reading (about 0.20 USD in total);
the authorization fallback made none. The per-model table is in `code/evaluation/usage_report.md`.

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
  tools/                     authorization, identity, attribution, reconstruction, policy, gate, planner, investigator, extractors
  precomputed/               shipped model answers (transcripts, investigator answers) read before any API call
  tools/sources/             one module per evidence source
  evaluation/                main.py, metrics, custom cases, evaluation_report.md, usage_report.md
  test_*.py                  unit tests (standard library unittest)
dataset/                     participant-facing data (not packaged)
```

## Known limitations

- Account and anonymized-analytics ids that only the activity stream implies are left out when two or more cases fit equally (about a fifth of the evaluation requests lack that verification step).
- A few expected ids appear in no participant-visible file and cannot be recovered.
- A violation proven only by a file exported after `audit_at` cannot be cited from that file (one case, `case_126`): the gate refuses `COMPLETE` and the finding cites the workflow claim instead.
- A `COMPLETE` answer can still rest on an account or analytics id that attribution left unassigned. That is an unknown identity rather than unresolved evidence about a known record, so it is reported (evaluation report, section 2b) but does not block.
- With no API key, no cache and no `code/precomputed/`, the 15 PDFs and screenshots are unreadable; the gate then refuses `COMPLETE` and the run refuses to write the 153 requests it cannot answer validly (arm F of the evaluation).
- The model-only investigator is weaker than the rules-first one: masked identifiers stop it attributing a statement to the subject (`case_33`), so it falls back to a claim-backed answer.
- Attribution by elimination can still pick the wrong id when the remaining candidates fit the reported status equally and nothing else separates them; one such pick looks wrong (`case_103`: a lookup dated after its audit time ties the chosen account id to another person, so it cannot be used for that case).
- Follow-up that is investigated but not in this code: the deletion worker's events for one request follow a fixed schedule (steps of 7 or 19 minutes with a regular second-level pattern), and so does the account event relative to them. A prototype that used this to break ties resolved 9 of the 10 tied sample resources with no wrong assignment on the samples (attributed resources in the full cohort rose from 182 to 330), but it was found late and is not part of the submitted pipeline. Trace ids in the readback logs carry no identifier for the tied resources, so they give no signal; server and region fields were not examined.
- Scores in the evaluation report come from 32 public samples and may not carry over to the hidden set.
- Cost figures use list prices entered by hand; check them against the provider's current price list.

## Packaging

From the repository root, without the dataset:

```bash
zip -r code.zip README.md .env.example code -x "*/__pycache__/*" "*/.venv/*" "*/venv/*" "*/.git/*" "*/.DS_Store" "*/.cache/*"
```

`code.zip` contains the code (including `code/precomputed/`), the README, `.env.example` and `code/evaluation/{evaluation_report.md,usage_report.md}`. It does not contain
`dataset/`, `.env`, `.venv/`, `.cache/` or any nested archive.
