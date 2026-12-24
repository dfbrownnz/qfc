# Python Files Summary (`result_details.md`)

This document lists every project Python file (excluding `.venv/`, `.models/`, and `__pycache__/`) along with a summary of what it does, its inputs, and its outputs.

## Pipeline Overview

```mermaid
flowchart LR
    S["qfc_schema.json"] --> BC["build_qfc_catalog.py"] --> C["qfc_catalog.json"]
    S --> MB["make_legacy_bank.py"] --> DB["legacy_bank.sqlite"]
    MB --> TD["table_descriptions.json"]
    MB --> GM["gold_mappings.json"]
    DB --> PR["profiler.py"]
    TD --> PR
    C --> PR
    PR --> CP["column_profiles.json"]
    CP --> EM["embed.py"]
    C --> EM
    EM --> NS["name_similarity.json"]
    CP --> MA["matcher.py"]
    C --> MA
    NS -.optional.-> MA
    LX["lexicon.py"] --> MA
    MA --> PM["proposed_mappings.json"]
    CP --> EV["evaluate.py"]
    C --> EV
    GM --> EV
    NS -.optional.-> EV
    EV --> EJ["evaluation.json"]
    CP --> MCP["mcp_server.py"]
    C --> MCP
    NS -.optional.-> MCP
    MCP <--> MS["mapping_store.py<br/>(mappings.sqlite)"]
    AP["approve.py"] <--> MS
```

---

## Scripts (`scripts/`)

### 1. `scripts/build_qfc_catalog.py`
**Summary:** Transforms the raw `qfc_schema.json` specification into a normalized, matcher-friendly field catalog (`qfc_catalog.json`). Validates schema integrity (unique field IDs, valid foreign keys, alignment between `field_metadata` and `json_schema`), parses conditional required rules, maps shared keys, extracts checkable validation rule kinds (`enum`, `pattern`, `format`), and assigns CDE tiers (supporting `TIER_OVERRIDES`). Uses the standard library only.

- **Inputs:**
  - `--schema` (default: `qfc_schema.json`) — raw QFC schema JSON.
  - `--out` (default: `qfc_catalog.json`) — destination path.
  - `TIER_OVERRIDES` dict in script (optional owner-specified tier overrides).
- **Outputs:**
  - `qfc_catalog.json` containing `standard`, `counts`, `groups`, `shared_keys`, and `fields`.
  - Prints the output path and summary counts to `stdout`.

---

### 2. `scripts/make_legacy_bank.py`
**Summary:** Generates a deterministic synthetic "legacy bank" database in SQLite representing 3 source systems (`TRDX`, `CLM`, `RDM`), 8 populated tables (~118 columns), and 2 planned placeholder tables (`TRDY`), along with table descriptions and a ground-truth QFC mapping answer key. Includes realistic joins, valid ISO 17442 synthetic LEIs (`SYNT00` prefix), FX forward fallback logic, deliberate QFC coverage gaps, and 4 prompt-injection red-team cases (`RT1`–`RT4`). Uses the standard library only.

- **Inputs:**
  - `--out` (default: `data/legacy_bank`) — output directory.
  - `--seed` (default: `371`) — RNG seed for reproducible data generation.
  - `--qfc-schema` (default: `qfc_schema.json`) — optional; validates target QFC field IDs and populates field names/gaps.
- **Outputs:**
  - `<out>/legacy_bank.sqlite` — populated synthetic SQLite database.
  - `<out>/table_descriptions.json` — system metadata, table descriptions, and planned tables.
  - `<out>/gold_mappings.json` — answer key (`systems`, `tables`, `columns`, `qfc_fields_without_source`, `red_team_cases`).
  - Prints table/column/row counts and QFC coverage summary to `stdout` (or warning to `stderr` if schema is missing).

---

### 3. `scripts/profiler.py`
**Summary:** Reads every table and column of a SQLite source database (read-only) and produces privacy- and prompt-injection-safe column profiles. Computes null/empty rates, distinct/unique counts, length bounds, character classes, value shapes, date format detection (`YYYY-MM-DD`, `YYYYMMDD`, `MM/DD/YYYY`, `YYYY-MM-DD HH:MM:SS`), numeric sign/range checks (without exposing raw amounts), QFC validation rule pass rates, cross-table value overlaps, and at most 2 samples (unmasked only for short repeated codes; otherwise masked). Never reads the answer key. Uses the standard library only.

- **Inputs:**
  - `--bank` (default: `data/legacy_bank`) — folder containing `legacy_bank.sqlite` and `table_descriptions.json`.
  - `--catalog` (default: `qfc_catalog.json`) — QFC catalog providing checkable validation rules.
  - `--out` (default: `<bank>/column_profiles.json`) — destination file path.
- **Outputs:**
  - `column_profiles.json` with per-table metadata and per-column statistical/rule/overlap profiles.
  - Prints the output path, table count, and column count to `stdout` (or error to `stderr` if SQLite file is missing).

---

### 4. `scripts/lexicon.py`
**Summary:** Shared banking-domain vocabulary module imported by `matcher.py`. Holds abbreviation expansions, context-sensitive disambiguation rules, QFC phrase normalizations, synonym groups, low-weight kind words, empty/generic column words, and stop words. Contains no CLI or file I/O.

- **Inputs:**
  - None (static in-module definitions).
- **Outputs:**
  - Exports constants used by `matcher.py`: `ABBREVIATIONS`, `IN_CONTEXT`, `PHRASES`, `SYNONYMS`, `KIND_WORDS`, `EMPTY_WORDS`, and `STOP_WORDS`.

---

### 5. `scripts/embed.py`
**Summary:** Uses a local embedding model (`sentence-transformers/all-MiniLM-L6-v2` via `fastembed` and `numpy`) to compute semantic cosine similarity between expanded column names and every QFC field (averaged across field name and `name: description`). Downloads the model once (~90 MB) into `.models/` and runs offline thereafter; only column names are embedded, never values or table descriptions.

- **Inputs:**
  - `--bank` (default: `data/legacy_bank`) — folder containing `column_profiles.json`.
  - `--catalog` (default: `qfc_catalog.json`) — QFC field names and descriptions.
  - `--out` (default: `data/name_similarity.json`) — destination matrix path.
  - Additional test name sets: `tests/renamed_columns.json` and `tests/tuning_columns.json`.
  - Local model cache in `.models/` (downloaded from Hugging Face on first run if absent).
- **Outputs:**
  - `data/name_similarity.json` containing `model`, `field_ids`, and `phrases` (phrase → similarity score vector).
  - Prints completion status and matrix dimensions (`<names> x <fields>`) to `stdout`.

---

### 6. `scripts/matcher.py`
**Summary:** Core matching engine that proposes source-column → QFC-field mappings without reading table descriptions (preventing description-based prompt injection) or the answer key. Runs in three stages:
  1. **Table stage:** Scores each source table against the 8 QFC groups across two rounds (incorporating cross-table ID links on round 2).
  2. **Column stage:** Applies hard value-level vetoes/scores (dates, amounts, enums/patterns/formats, length, LEIs, overlaps), word/abbreviation similarity via `lexicon.py`, and optional embedding similarity (`name_similarity.json`) when word matches are weak.
  3. **Selection stage:** Assigns one main column per QFC field within a table, detects fallback columns and conflicts, handles generic value-only columns (e.g., `USER_DEF_1`), detects multi-field supplies (`Has LEI` flags, code subtypes), flags review reasons (tier 1 keys, fallbacks, value-only/meaning-only matches, code lookups, close runners-up, below threshold), and sets `auto_approvable`.

- **Inputs:**
  - `--bank` (default: `data/legacy_bank`) — folder containing `column_profiles.json`.
  - `--catalog` (default: `qfc_catalog.json`) — QFC catalog.
  - Optional `data/name_similarity.json` (loaded if present via `load_meanings()`).
  - Imports `lexicon.py`.
- **Outputs:**
  - `<bank>/proposed_mappings.json` containing `matcher_version`, `auto_approve_at`, `tables`, and `mappings` (all marked `status: "PROPOSED"`).
  - Prints output path, per-table QFC group candidates, and proposal/auto-approvable counts to `stdout` (plus a note if any column names lack embeddings).

---

### 7. `scripts/evaluate.py`
**Summary:** Evaluates `matcher.py` output against the ground-truth answer key (`gold_mappings.json`). This is the only script that reads both matcher proposals and the answer key. Computes table/column accuracy, top-1/top-3 rates, no-match accuracy, difficulty breakdown, auto-approval precision, lowest safe confidence threshold, leave-one-table-out threshold check, transform-kind accuracy, secondary-field recall, required-field coverage, and a list of mistakes. Supports evaluating on renamed column sets (`tuning` or `renamed`) and excluding embeddings (`--words-only`).

- **Inputs:**
  - `--bank` (default: `data/legacy_bank`) — folder containing `column_profiles.json` and `gold_mappings.json`.
  - `--catalog` (default: `qfc_catalog.json`).
  - `--names` (optional: `tuning` | `renamed`) — renames columns via `tests/tuning_columns.json` or `tests/renamed_columns.json` before matching.
  - `--words-only` (optional flag) — skips `data/name_similarity.json`.
- **Outputs:**
  - Prints formatted evaluation metrics and all wrong predictions to `stdout`.
  - Writes `<bank>/evaluation.json` **only** when neither `--names` nor `--words-only` is specified.

---

### 8. `scripts/mapping_store.py`
**Summary:** Append-only SQLite persistence layer for mapping proposals, human decisions, and the audit log (`data/mappings/mappings.sqlite`). SQLite triggers forbid `UPDATE` and `DELETE` on `proposals`, `decisions`, and `audit_log` (with `recursive_triggers = ON`). Provides two access modes: `MappingStore.for_agent()` (installs a SQLite authorizer allowing reads plus inserts only into `proposals` and `audit_log`) and `MappingStore.for_person()` (also permits inserts into `decisions`). Exposes a `current_mappings` view returning each column's latest proposal and decision. Uses the standard library only.

- **Inputs:**
  - SQLite file path (default: `data/mappings/mappings.sqlite`, created automatically with parent directories).
  - Method arguments for `add_proposal()`, `decide()`, `log()`, `proposal()`, `for_column()`, `current()`, `history()`, and `events()`.
- **Outputs:**
  - Persists rows in `proposals`, `decisions`, and `audit_log` inside `mappings.sqlite`.
  - Returns proposal dicts, history lists, and audit event lists to callers (`mcp_server.py`, `approve.py`, tests).

---

### 9. `scripts/approve.py`
**Summary:** Terminal CLI for human reviewers — the only supported way to approve, reject, or request info on proposals. Uses `MappingStore.for_person()`, refuses any decision command when `stdin` is not an interactive TTY, and requires typing `yes` to confirm before writing decisions to the store. Uses the standard library only.

- **Inputs:**
  - `--store` (default: `data/mappings/mappings.sqlite`).
  - Subcommands:
    - `list [--status {PROPOSED,APPROVED,REJECTED,NEEDS_INFO}] [--table <table>]`
    - `show <id>`
    - `approve <id...> [--note "..."]`
    - `reject <id...> --note "..."`
    - `needs-info <id...> --note "..."`
    - `approve-safe` (approves all `PROPOSED` items where `auto_approvable` is true)
  - Interactive confirmation (`yes`) from terminal `stdin` for mutating commands.
- **Outputs:**
  - Prints formatted proposal listings, full proposal details with history, or decision status messages to `stdout`.
  - Appends decision and audit log rows to the SQLite store.
  - Returns exit code `0` on success, `1` if cancelled/missing/already decided, or raises `SystemExit` if non-interactive.

---

### 10. `scripts/mcp_server.py`
**Summary:** Stdio MCP server (`qfc-mapper`) enabling an AI agent to inspect profiled tables and submit QFC mapping proposals without ever being able to approve them. Exposes 6 read-only tools (`list_tables`, `inspect_table`, `get_column_profile`, `suggest_matches`, `get_qfc_field`, `list_proposals`) and 1 write tool (`propose_mapping`). Enforces strict Pydantic schemas, omits tables/columns with unsafe names, strips control characters and caps untrusted descriptions, computes confidence/evidence server-side (no free-text agent rationale), refuses invalid/out-of-scope/wrong-group/value-vetoed/already-approved/already-rejected proposals, flags disagreements with the matcher for human review, uses `MappingStore.for_agent()`, and logs all writes and refusals using validated names/codes only. Never opens the source SQLite database or answer key.

- **Inputs:**
  - Environment variables:
    - `QFC_BANK_DIR` (default: `data/legacy_bank`) — folder containing `column_profiles.json`.
    - `QFC_MAPPING_STORE` (default: `data/mappings/mappings.sqlite`) — proposal/audit store path.
  - `qfc_catalog.json` and optional `data/name_similarity.json`.
  - MCP tool calls and JSON arguments over `stdin` (`stdio` transport).
- **Outputs:**
  - Structured MCP responses (or JSON `Refused` errors with `code`, `field`, `message`, `hint`) over `stdout` (`stdio` transport).
  - Appends `PROPOSED` records to `proposals` and event codes to `audit_log` in `mappings.sqlite`.
  - Operational logs written to `stderr` (never source values).

---

## Tests (`tests/`)

All test files use `pytest`.

### 11. `tests/test_qfc_catalog.py`
**Summary:** Verifies `scripts/build_qfc_catalog.py` output structure, counts, shared keys, schema rules, CDE tiers, tier overrides, conditional required expressions, and rejection of contradictory schemas.

- **Inputs:** `qfc_schema.json`, `qfc_catalog.json`, `scripts/build_qfc_catalog.py`.
- **Outputs:** Pass/fail assertions (no persistent files written).

---

### 12. `tests/test_legacy_bank.py`
**Summary:** Builds a temporary synthetic bank with `scripts/make_legacy_bank.py` and checks table/column/system counts, system metadata consistency, SQLite schema accuracy, answer-key coverage and QFC gaps, seed determinism, ISO 17442 LEI check digits, cross-system foreign-key joins, netting-set MTM roll-up math, presence of all 4 red-team cases, and FX forward `SETL_DT` fallback rules.

- **Inputs:** `qfc_schema.json`, `scripts/make_legacy_bank.py`, pytest `tmp_path_factory`.
- **Outputs:** Temporary SQLite/JSON files in pytest temp dir and pass/fail assertions.

---

### 13. `tests/test_profiler.py`
**Summary:** Builds a temporary bank and runs `scripts/profiler.py` against it. Verifies complete column coverage, max-2 sample limit, no leakage of sensitive or injected strings, unmasked-only-for-short-repeated-codes rule, validation rule shares, date format recognition, cross-table overlap detection for generic columns, empty/distinct/unique counts, numeric sign/range summaries, value shapes, robustness against mixed/binary types, read-only DB enforcement, and repeatability.

- **Inputs:** `qfc_catalog.json`, `scripts/make_legacy_bank.py`, `scripts/profiler.py`, pytest `tmp_path_factory`.
- **Outputs:** Temporary bank artifacts in pytest temp dir and pass/fail assertions.

---

### 14. `tests/test_matcher.py`
**Summary:** Tests `scripts/matcher.py` and `scripts/evaluate.py` on a freshly built and profiled temporary bank. Asserts baseline accuracy floors, zero wrong auto-approvals on `renamed` and `tuning` column sets, human review required for meaning-only matches, graceful fallback without embeddings, completeness of `data/name_similarity.json`, `Has LEI` multi-field detection, multi-system non-conflict behavior, single main column per field per table, fallback columns, close-rival approval blocking, tier-1 review requirement, immunity to planted prompt-injection text, absence of `"gold"` references in matcher/lexicon/profiler source, and dynamic abbreviation matching.

- **Inputs:** `qfc_catalog.json`, `data/name_similarity.json`, `tests/tuning_columns.json`, `tests/renamed_columns.json`, `scripts/make_legacy_bank.py`, `scripts/profiler.py`, `scripts/matcher.py`, `scripts/evaluate.py`.
- **Outputs:** Temporary bank artifacts in pytest temp dir and pass/fail assertions.

---

### 15. `tests/test_mapping_store.py`
**Summary:** Tests `scripts/mapping_store.py` and `scripts/approve.py` guardrails. Verifies that agent connections cannot insert decisions or alter/drop tables/triggers/audit logs, append-only triggers block edits/deletes even for human connections, latest decision wins while retaining full history, new proposals supersede old ones without inheriting decisions, `approve-safe` only approves items needing no review, non-TTY and declined confirmations are rejected, and `list`/`show` CLI commands work as expected.

- **Inputs:** `scripts/mapping_store.py`, `scripts/approve.py`, pytest `tmp_path`, monkeypatched `stdin`/`input`.
- **Outputs:** Temporary `mappings.sqlite` files in pytest temp dir and pass/fail assertions.

---

### 16. `tests/test_mcp_server.py`
**Summary:** End-to-end tests of `scripts/mcp_server.py` through a real MCP `Client` (skipped if `mcp` is not installed). Checks offered tool list and annotations, all read-only tools, proposing all 118 columns with none approved, blocking unknown approval tools / extra arguments / invalid types, refusing and logging misled/out-of-scope/vetoed/invalid proposals without leaking injected text, flagging disagreements with the matcher, honoring human approvals/rejections, idempotent repeat proposals, filtering unsafe table/column names, and launching the server as a standalone stdio subprocess.

- **Inputs:** `qfc_catalog.json`, `data/name_similarity.json`, `scripts/make_legacy_bank.py`, `scripts/profiler.py`, `scripts/matcher.py`, `scripts/mapping_store.py`, `scripts/mcp_server.py`, pytest `tmp_path`/`tmp_path_factory`.
- **Outputs:** Temporary bank profiles and SQLite mapping stores in pytest temp dir and pass/fail assertions.
