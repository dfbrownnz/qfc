# QFC Schema Mapper

Maps the tables and columns of a bank's source systems to the fields of the FDIC Qualified Financial Contract
(QFC) recordkeeping schema, 12 CFR Part 371. For each source column it will propose the QFC field it supplies
(or say that it supplies none), with evidence and a confidence score, and a person approves or rejects the
proposal. The main output is a coverage report: which QFC fields have a source and which don't.

**Status:** early. The target schema and the test data exist. The matcher does not yet. See [PLAN.md](PLAN.md)
for the design, the phases, and the open questions.

## What is here

| Path | What it is |
|---|---|
| [PLAN.md](PLAN.md) | The plan: reasoning, decisions, open questions, phases. |
| [qfc_schema.json](qfc_schema.json) | The target: 8 QFC tables, 129 fields, with keys, required flags, and JSON Schema rules. Kept as received. |
| [scripts/build_qfc_catalog.py](scripts/build_qfc_catalog.py) | Builds [qfc_catalog.json](qfc_catalog.json): one entry per QFC field, with its rule, shared key and CDE tier. |
| [scripts/make_legacy_bank.py](scripts/make_legacy_bank.py) | Generates the test data: a synthetic legacy bank in SQLite. |
| [scripts/profiler.py](scripts/profiler.py) | Profiles every source column into [column_profiles.json](data/legacy_bank/column_profiles.json), with at most 2 masked samples each. Run it again after changing the database. |
| [scripts/matcher.py](scripts/matcher.py) | Proposes a QFC field for each source column, with evidence, in [proposed_mappings.json](data/legacy_bank/proposed_mappings.json). Its word list is [lexicon.py](scripts/lexicon.py). |
| [scripts/evaluate.py](scripts/evaluate.py) | Scores the proposals against the answer key. `--names renamed` repeats it with unfamiliar column names. |
| [scripts/embed.py](scripts/embed.py) | Compares column names with QFC fields by meaning, using a small model on this machine. Needed only when column names change. |
| [data/legacy_bank/gold_mappings.json](data/legacy_bank/gold_mappings.json) | The answer key: each source column and the QFC field it maps to, or none. Generated. |
| [data/legacy_bank/table_descriptions.json](data/legacy_bank/table_descriptions.json) | System and description for each source table. Generated. |
| [api/](api/README.md) | A small Node API for reading and editing the rows of the synthetic bank. |
| [web/](web/) | The answer key review app (React). Served by the API at `/app`. |
| `data/reviews/gold_review.json` | Your review answers. Written by the app; a database reset does not touch it. |
| [tests/](tests/) | Tests on the generated bank, the answer key, the QFC catalogue, the profiler, the matcher, the store and the MCP server. |

## The synthetic legacy bank

Test data for the matcher. Everything in it is invented.

- 3 made-up systems: trading (`TRDX_`), collateral and legal agreements (`CLM_`), reference data (`RDM_`). A fourth,
  TradeY (`TRDY_`), is registered but has no columns or data yet.
- 8 tables and 118 columns. 93 columns map to a QFC field and 25 map to nothing.
- Deliberately awkward: three date formats, generic column names such as `USER_DEF_1`, columns that look like
  QFC fields but aren't, and 4 prompt-injection test cases hidden in the data and descriptions.

Build it (standard library only, Python 3.10+):

```powershell
python scripts/make_legacy_bank.py
```

This writes `data/legacy_bank/legacy_bank.sqlite` and regenerates the two JSON files. The same seed always gives
the same data. The `.sqlite` file is not committed. To change a column or its answer, edit the column spec in
the script and run it again.

Run the tests from the `.venv` (see Matching, below), or the MCP server's tests are skipped:

```powershell
.venv\Scripts\python -m pytest -q
```

## Matching

```powershell
python scripts/profiler.py    # after the database changes
python scripts/matcher.py     # proposes the matches
python scripts/evaluate.py    # scores them against the answer key
```

When there are new column names, run the local model after the profiler and before the matcher. Set it up once:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python scripts\embed.py
```

The first run downloads the model (about 90 MB); later runs work offline. Everything else, tests included, runs without it.

## Proposing and approving

An agent works through an MCP server that lets it look and propose, but not approve:

```powershell
.venv\Scripts\python scripts\mcp_server.py    # normally started by the MCP client
```

You decide, at a terminal:

```powershell
python scripts/approve.py list --status PROPOSED
python scripts/approve.py show 12
python scripts/approve.py approve 12
python scripts/approve.py reject 13 --note "why"
python scripts/approve.py approve-safe            # everything with nothing to check, after you confirm
```

Proposals, decisions and a log of what the agent tried are in `data/mappings/mappings.sqlite`. Nothing in it can be
edited or deleted, so do not delete the file unless you mean to lose the history. Do not give the agent a shell or file
access as well: that would get around these limits.

## Background

This project replaces an earlier one, "Schema Classifier", which matched columns to a small invented
records-management taxonomy. That project was retired when the goal changed to mapping against the QFC schema.
Its README records the reasons.
