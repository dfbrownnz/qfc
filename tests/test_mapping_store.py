"""Checks on the proposal store and the approval script (scripts/mapping_store.py, scripts/approve.py)."""

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import approve  # noqa: E402
from mapping_store import MappingStore  # noqa: E402


def record(column="TRD_REF", field_id="A1.3", **extra):
    return {
        "proposed_by": "agent", "system": "TRDX", "system_name": "TradeX", "source_table": "TRDX_POSN", "source_column": column,
        "qfc_field_id": field_id, "qfc_field_name": "Position identifier", "role": "main", "confidence": 0.9,
        "score_kind": "words_and_values", "similarity_score": 0.8, "transform_kind": "direct", "cde_tier": 1, "also_supplies": [],
        "evidence": {"words_matched": [], "values": [], "runners_up": []}, "needs_review": [], "auto_approvable": True,
        "schema_version": "s", "matcher_version": "m", **extra,
    }


@pytest.fixture
def path(tmp_path):
    return tmp_path / "mappings.sqlite"


@pytest.fixture
def agent(path):
    store = MappingStore.for_agent(path)
    yield store
    store.close()


@pytest.fixture
def person(path):
    store = MappingStore.for_person(path)
    yield store
    store.close()


def at_terminal(monkeypatch, answer):
    monkeypatch.setattr(approve.sys, "stdin", type("Tty", (), {"isatty": lambda self: True})())
    monkeypatch.setattr("builtins.input", lambda _: answer)


def test_the_agent_can_propose_but_the_database_refuses_its_decisions(agent, person):
    p = agent.add_proposal(record())
    assert p["status"] == "PROPOSED"
    with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
        agent.decide(p["proposal_id"], "APPROVED", "agent")
    for sql in (
        "INSERT INTO decisions VALUES (1, 1, 'APPROVED', 'x', 'x', '')", "DROP TRIGGER decisions_no_update", "DROP TABLE decisions",
        "UPDATE proposals SET auto_approvable = 1", "DELETE FROM audit_log", "ATTACH 'x.sqlite' AS x", "PRAGMA writable_schema = 1",
        "CREATE TRIGGER t AFTER INSERT ON proposals BEGIN INSERT INTO decisions VALUES (1, 1, 'APPROVED', 'x', 'x', ''); END",
    ):
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            agent._conn.execute(sql)
    assert person.proposal(p["proposal_id"])["status"] == "PROPOSED"


def test_history_cannot_be_rewritten_even_by_a_person(agent, person):
    p = agent.add_proposal(record())
    person.decide(p["proposal_id"], "REJECTED", "dave", "wrong")
    for sql in ("UPDATE decisions SET status = 'APPROVED'", "DELETE FROM decisions", "UPDATE proposals SET confidence = 1",
                "DELETE FROM audit_log", "INSERT OR REPLACE INTO decisions VALUES (1, 1, 'APPROVED', 'x', 'x', '')"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            person._conn.execute(sql)


def test_the_latest_decision_counts_and_all_are_kept(agent, person):
    p = agent.add_proposal(record())
    person.decide(p["proposal_id"], "NEEDS_INFO", "dave", "which system?")
    assert person.decide(p["proposal_id"], "APPROVED", "dave")["status"] == "APPROVED"
    assert [h["status"] for h in person.history("TRDX_POSN", "TRD_REF")] == ["NEEDS_INFO", "APPROVED"]
    with pytest.raises(ValueError, match="already"):
        person.decide(p["proposal_id"], "APPROVED", "dave")


def test_a_new_proposal_replaces_the_old_one_and_does_not_inherit_its_decision(agent, person):
    old = agent.add_proposal(record())
    person.decide(old["proposal_id"], "NEEDS_INFO", "dave", "hm")
    new = agent.add_proposal(record(field_id="A1.4"))
    assert [(p["proposal_id"], p["status"]) for p in person.current()] == [(new["proposal_id"], "PROPOSED")]
    with pytest.raises(ValueError, match="newer"):
        person.decide(old["proposal_id"], "APPROVED", "dave")


def test_approve_safe_takes_only_proposals_with_nothing_to_check(agent, person, path, monkeypatch, capsys):
    agent.add_proposal(record("A"))
    agent.add_proposal(record("B", needs_review=["key field"], auto_approvable=False))
    at_terminal(monkeypatch, "yes")
    assert approve.main(["--store", str(path), "approve-safe"]) == 0
    assert {p["source_column"]: p["status"] for p in person.current()} == {"A": "APPROVED", "B": "PROPOSED"}
    assert "TRDX_POSN.B" not in capsys.readouterr().out


def test_decisions_need_a_person_who_says_yes(agent, person, path, monkeypatch):
    p = agent.add_proposal(record())
    args = ["--store", str(path), "approve", str(p["proposal_id"])]
    monkeypatch.setattr(approve.sys, "stdin", type("Pipe", (), {"isatty": lambda self: False})())
    with pytest.raises(SystemExit, match="need a person"):
        approve.main(args)
    at_terminal(monkeypatch, "no")
    assert approve.main(args) == 1
    assert person.proposal(p["proposal_id"])["status"] == "PROPOSED"
    at_terminal(monkeypatch, "yes")
    assert approve.main(args) == 0
    decided = person.proposal(p["proposal_id"])
    assert decided["status"] == "APPROVED" and decided["decided_by"]


def test_list_and_show(agent, path, capsys):
    p = agent.add_proposal(record())
    assert approve.main(["--store", str(path), "list"]) == 0
    assert approve.main(["--store", str(path), "show", str(p["proposal_id"])]) == 0
    assert "TRDX_POSN.TRD_REF -> A1.3" in capsys.readouterr().out
    assert approve.main(["--store", str(path), "show", "99"]) == 1
