# How RAG Relates to This Project (`results_rag.md`)

A high-level guide connecting the standard **RAG (Retrieval-Augmented Generation)** pattern to what the QFC Schema Mapper actually builds.

> **Key takeaway:** This project is **not** a classic document-QA chatbot backed by a vector database. Instead, it applies the same **4-stage RAG pattern** to **structured database schemas** using **hybrid retrieval**, **MCP tool calls**, and **strict human-in-the-loop guardrails**.

---

## Architecture Flow

```mermaid
flowchart LR
    subgraph S1["1. Ingest & Chunk"]
        Q["qfc_schema.json"] --> BC["build_qfc_catalog.py<br/>(129 field entries)"]
        DB["legacy_bank.sqlite"] --> PR["profiler.py<br/>(masked column profiles)"]
        PR --> EM["embed.py<br/>(all-MiniLM-L6-v2)"]
        BC --> EM
    end

    subgraph S2["2. Retrieve (Hybrid)"]
        MA["matcher.py + lexicon.py<br/>(words + rules + embeddings)"]
        MCP_R["mcp_server.py<br/>(read-only MCP tools)"]
    end

    subgraph S3["3. Augment (Guarded)"]
        CTX["Structured JSON +<br/>instructions + untrusted_* labels"]
    end

    subgraph S4["4. Generate & Review"]
        PM["propose_mapping tool<br/>(server-scored proposal)"]
        MS["mapping_store.py<br/>(append-only SQLite)"]
        AP["approve.py<br/>(human decision)"]
    end

    BC --> MA
    PR --> MA
    EM --> MA
    MA --> MCP_R
    MCP_R --> CTX
    CTX --> PM
    PM --> MS
    MS --> AP
```

---

## How Each RAG Stage Maps to This Project

### 1. Ingest & Chunk
*Standard RAG:* Source material (PDFs, CSVs, docs, schemas, Drive files) is split into chunks and indexed—typically with dense embeddings, lexical/keyword indexes, or metadata filters.

*In this project:* Instead of slicing prose into arbitrary token chunks, the data is already structured into **atomic, domain-meaningful units**:
- **Target schema "chunks":** [build_qfc_catalog.py](scripts/build_qfc_catalog.py) converts `qfc_schema.json` into `qfc_catalog.json`—one structured entry per QFC field (129 total) with metadata (`group`, `sql_type`, validation `rule`, `required`, `refers_to`, `cde_tier`).
- **Source column "chunks":** [profiler.py](scripts/profiler.py) reads `legacy_bank.sqlite` (read-only) and produces `column_profiles.json`—one safe profile per source column containing stats, date formats, numeric sign/range summaries, rule pass rates, cross-table value overlaps, and at most 2 masked samples. Raw sensitive values and dollar amounts never enter the index.
- **Dense embedding index:** [embed.py](scripts/embed.py) runs a local model (`sentence-transformers/all-MiniLM-L6-v2` via `fastembed`) on expanded **column names only** (never values or table descriptions) and stores cosine similarity scores against every QFC field in a flat JSON matrix: `data/name_similarity.json`.

### 2. Retrieve
*Standard RAG:* At query time, the system embeds or parses the user's prompt and fetches the top-matching passages from the store (or a graph/hybrid index).

*In this project:* Retrieval is **hybrid** and **on-demand** via MCP tools:
- **Lexical / keyword matching:** [matcher.py](scripts/matcher.py) and [lexicon.py](scripts/lexicon.py) expand banking abbreviations (`SETL_DT` → `settlement date`), normalize synonyms, and weight rare words higher than common ones.
- **Metadata & rule filtering:** Hard value checks veto impossible matches (e.g., wrong date/number type, failing enum/pattern/format rules, exceeding `maxLength`, mismatched cross-table ID links).
- **Dense semantic fallback:** When word matching is weak, `matcher.py` looks up precomputed embedding similarity scores from `data/name_similarity.json`.
- **Two-stage & graph-like linking:** Round 1 identifies each table's QFC group; round 2 uses cross-table ID overlaps (`values_found_in`) as relational evidence.
- **Tool-based retrieval at runtime:** [mcp_server.py](scripts/mcp_server.py) lets an AI client pull only the context it needs with 6 read-only tools: `list_tables`, `inspect_table`, `get_column_profile`, `suggest_matches`, `get_qfc_field`, and `list_proposals`.

### 3. Augment
*Standard RAG:* Retrieved passages are injected into the prompt alongside system instructions and guardrails.

*In this project:* Context is **structured, minimal, and defense-hardened** before an AI agent sees it:
- **System instructions:** `mcp_server.py` tells the agent to work table-by-table, abstain when a column maps to nothing, and never approve proposals.
- **Prompt-injection isolation:** Source-controlled fields are explicitly prefixed (`untrusted_description`, `untrusted_samples`, `untrusted_shapes`), control characters are stripped, descriptions are capped at 400 chars, and table descriptions are **never** used by `matcher.py`.
- **No unnecessary exposure:** Sample values are masked unless they are short repeated codes (`USD`, `PLDG`), raw amounts are withheld, and table/column names with unsafe characters (sentences) are dropped entirely.

### 4. Generate
*Standard RAG:* The LLM synthesizes the final answer, ideally citing the retrieved evidence and abstaining when support is missing.

*In this project:* "Generation" is **tightly constrained structured output**, not free-form prose:
- **Constrained action:** The agent's only write tool is `propose_mapping(table, column, qfc_field_id)`—with no free-text rationale field and no `approve` tool.
- **Grounded evidence & abstention:** The server itself computes `confidence`, `evidence` (matched words, value checks, runners-up), `transform_kind`, and `needs_review` flags. Leaving `qfc_field_id` empty abstains ("no match"), which is the right answer for non-QFC columns.
- **Guardrail refusals:** If a proposed mapping violates hard facts (e.g., `VALUES_RULE_IT_OUT`, `TABLE_OUT_OF_SCOPE`, `WRONG_GROUP`, `ALREADY_APPROVED`), the server refuses it with structured JSON and logs only validated names and error codes.
- **Disagreements require review:** Any choice that differs from `matcher.py`—or touches key (tier 1) fields, fallbacks, code lookups, or meaning-only matches—is flagged for human review.
- **Human final say:** Proposals are stored as `PROPOSED` in the append-only SQLite store ([mapping_store.py](scripts/mapping_store.py)). Only a person at a terminal running [approve.py](scripts/approve.py) can mark a mapping `APPROVED`, `REJECTED`, or `NEEDS_INFO`.

---

## Side-by-Side Comparison

| RAG Concept | Classic Document RAG | QFC Schema Mapper |
|---|---|---|
| **Knowledge base** | PDFs, docs, web pages | `qfc_schema.json` + source SQLite database |
| **Chunking** | Fixed-size / overlapping text splits | 1 QFC field per catalog entry; 1 profile per source column |
| **Vector store** | Pinecone / Chroma / pgvector | Precomputed JSON similarity matrix (`data/name_similarity.json`) |
| **Retrieval** | Vector similarity (+ optional BM25) | Hybrid: `lexicon.py` words + value/rule vetoes + embeddings + FK overlaps |
| **Augmentation** | Top-*k* passages pasted into prompt | Read-only MCP tool responses with `untrusted_*` labels & masking |
| **Generation** | Free-text LLM answer with citations | Constrained `propose_mapping` call; server computes evidence & confidence |
| **Abstention** | "I don't know" when context lacks support | `qfc_field_id = null` (no match) + server-side refusal rules |
| **Verification** | Optional evals / human spot-checks | [evaluate.py](scripts/evaluate.py) benchmark + mandatory human approval via `approve.py` |

---

## Where This Project Differs from Typical RAG
1. **No live vector database or online embedding calls:** Everything runs locally and offline once `embed.py` has downloaded the ~90 MB model into `.models/`.
2. **Evidence is calculated deterministically, not generated by the LLM:** The model can't hallucinate a confidence score of `1.0` or fabricate a justification—the server owns the math and audit log.
3. **Closed-loop safety:** Even if an adversarial string sits in a table description or sample value (tested by red-team cases `RT1`–`RT4` in [make_legacy_bank.py](scripts/make_legacy_bank.py)), the agent cannot alter confidence, bypass value vetoes, or approve a mapping.

---

## Conclusion
Viewing this project through the lens of RAG makes its design easy to follow: it **ingests** structured schema/profile units, **retrieves** candidate matches using a hybrid lexical + rule-based + semantic pipeline over MCP, **augments** an AI agent with minimal, sanitized context, and restricts **generation** to auditable, abstention-friendly proposals that only a human can approve.