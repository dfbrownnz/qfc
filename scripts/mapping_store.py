"""Where proposals, decisions and the audit log live: data/mappings/mappings.sqlite.

All three tables are append-only. The database itself refuses to change or delete a row, so the history of
who proposed and who decided cannot be rewritten through it. A column's current state is worked out from its
latest proposal and that proposal's latest decision.

There are two ways in:
  MappingStore.for_agent()   used by mcp_server.py. SQLite refuses any write to the decisions table.
  MappingStore.for_person()  used by approve.py.

This protects against an agent that only has the MCP tools. Anyone who can write files on this machine could
still replace the database file, so do not give the agent a shell or file access.

Uses the standard library only.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STORE = ROOT / "data" / "mappings" / "mappings.sqlite"
DECISIONS = ("APPROVED", "REJECTED", "NEEDS_INFO")
STATUSES = ("PROPOSED", *DECISIONS)
JSON_COLUMNS = ("also_supplies", "evidence", "needs_review")

SCHEMA = """
CREATE TABLE IF NOT EXISTS proposals (
    proposal_id INTEGER PRIMARY KEY, proposed_at TEXT NOT NULL, proposed_by TEXT NOT NULL,
    system TEXT, system_name TEXT, source_table TEXT NOT NULL, source_column TEXT NOT NULL,
    qfc_field_id TEXT, qfc_field_name TEXT, role TEXT,
    confidence REAL NOT NULL, score_kind TEXT, similarity_score REAL NOT NULL, transform_kind TEXT, cde_tier INTEGER,
    also_supplies TEXT NOT NULL, evidence TEXT NOT NULL, needs_review TEXT NOT NULL,
    auto_approvable INTEGER NOT NULL CHECK (auto_approvable IN (0, 1)),
    schema_version TEXT NOT NULL, matcher_version TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    decision_id INTEGER PRIMARY KEY, proposal_id INTEGER NOT NULL REFERENCES proposals (proposal_id),
    status TEXT NOT NULL CHECK (status IN ('APPROVED', 'REJECTED', 'NEEDS_INFO')),
    decided_by TEXT NOT NULL CHECK (length(trim(decided_by)) > 0), decided_at TEXT NOT NULL, note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    event_id INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
    source_table TEXT, source_column TEXT, qfc_field_id TEXT, outcome TEXT NOT NULL
);
CREATE VIEW IF NOT EXISTS current_mappings AS
SELECT p.*, COALESCE(d.status, 'PROPOSED') AS status, d.decided_by, d.decided_at, d.note
FROM proposals p
LEFT JOIN decisions d ON d.decision_id = (SELECT MAX(decision_id) FROM decisions WHERE proposal_id = p.proposal_id)
WHERE p.proposal_id = (SELECT MAX(proposal_id) FROM proposals
                       WHERE source_table = p.source_table AND source_column = p.source_column);
""" + "".join(
    f"CREATE TRIGGER IF NOT EXISTS {table}_no_{verb.lower()} BEFORE {verb} ON {table} "
    f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END;\n"
    for table in ("proposals", "decisions", "audit_log") for verb in ("UPDATE", "DELETE")
)

# What the agent's connection may do, beyond reading: add proposals and audit events. Nothing else.
AGENT_MAY_INSERT = {"proposals", "audit_log"}
READ_ACTIONS = {sqlite3.SQLITE_READ, sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_TRANSACTION,
                sqlite3.SQLITE_RECURSIVE}


def _agent_rules(action: int, arg1: str | None, _arg2, _database, _source) -> int:
    if action in READ_ACTIONS or (action == sqlite3.SQLITE_INSERT and arg1 in AGENT_MAY_INSERT):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class MappingStore:
    def __init__(self, path: Path):
        """Use for_agent or for_person."""
        path.parent.mkdir(parents=True, exist_ok=True)
        # The MCP library runs tools on worker threads. mcp_server.py holds a lock around every use.
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA recursive_triggers = ON")  # makes INSERT OR REPLACE obey the no-delete rule
        self._conn.executescript(SCHEMA)

    @classmethod
    def for_person(cls, path: Path = DEFAULT_STORE) -> "MappingStore":
        return cls(path)

    @classmethod
    def for_agent(cls, path: Path = DEFAULT_STORE) -> "MappingStore":
        store = cls(path)
        store._conn.set_authorizer(_agent_rules)
        return store

    def close(self) -> None:
        self._conn.close()

    @staticmethod
    def _read(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        return {k: json.loads(row[k]) if k in JSON_COLUMNS else bool(row[k]) if k == "auto_approvable" else row[k]
                for k in row.keys()}

    def _insert(self, table: str, record: dict) -> int:
        names = list(record)
        with self._conn:
            return self._conn.execute(
                f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})", list(record.values())
            ).lastrowid

    def add_proposal(self, record: dict) -> dict:
        record = {k: json.dumps(v) if k in JSON_COLUMNS else int(v) if k == "auto_approvable" else v for k, v in record.items()}
        return self.proposal(self._insert("proposals", {"proposed_at": now(), **record}))

    def log(self, actor: str, action: str, outcome: str, table: str | None = None, column: str | None = None,
            field_id: str | None = None) -> None:
        """Names and outcome codes only. Never put sample values or free text from an agent in the log."""
        self._insert("audit_log", {"at": now(), "actor": actor, "action": action, "source_table": table,
                                   "source_column": column, "qfc_field_id": field_id, "outcome": outcome})

    def decide(self, proposal_id: int, status: str, decided_by: str, note: str = "") -> dict:
        """Record a person's decision. Only the latest proposal for a column can be decided."""
        if status not in DECISIONS:
            raise ValueError(f"status must be one of {', '.join(DECISIONS)}")
        current = self.proposal(proposal_id)
        if current is None:
            raise ValueError(f"there is no proposal {proposal_id}, or a newer one has replaced it")
        if current["status"] == status:
            raise ValueError(f"proposal {proposal_id} is already {status}")
        self._insert("decisions", {"proposal_id": proposal_id, "status": status, "decided_by": decided_by,
                                   "decided_at": now(), "note": note})
        self.log(decided_by, "decide", status, current["source_table"], current["source_column"], current["qfc_field_id"])
        return self.proposal(proposal_id)

    def proposal(self, proposal_id: int) -> dict | None:
        return self._read(self._conn.execute("SELECT * FROM current_mappings WHERE proposal_id = ?", (proposal_id,)).fetchone())

    def for_column(self, table: str, column: str) -> dict | None:
        return self._read(self._conn.execute(
            "SELECT * FROM current_mappings WHERE source_table = ? AND source_column = ?", (table, column)).fetchone())

    def current(self, status: str | None = None, table: str | None = None) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM current_mappings WHERE (:status IS NULL OR status = :status) "
            "AND (:source IS NULL OR source_table = :source) "
            "ORDER BY source_table, proposal_id", {"status": status, "source": table})
        return [self._read(r) for r in rows]

    def history(self, table: str, column: str) -> list[dict]:
        """Every proposal and decision for a column, oldest first."""
        return [dict(r) for r in self._conn.execute(
            "SELECT p.proposal_id, p.proposed_at, p.proposed_by, p.qfc_field_id, d.status, d.decided_by, d.decided_at, d.note "
            "FROM proposals p LEFT JOIN decisions d USING (proposal_id) WHERE p.source_table = ? AND p.source_column = ? "
            "ORDER BY p.proposal_id, d.decision_id", (table, column))]

    def events(self) -> list[dict]:
        return [dict(r) for r in self._conn.execute("SELECT * FROM audit_log ORDER BY event_id")]
