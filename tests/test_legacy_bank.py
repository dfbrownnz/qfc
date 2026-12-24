"""Checks on the synthetic legacy bank and its answer key (scripts/make_legacy_bank.py)."""

import importlib.util
import json
import re
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
QFC_SCHEMA = ROOT / "qfc_schema.json"

_spec = importlib.util.spec_from_file_location("make_legacy_bank", ROOT / "scripts" / "make_legacy_bank.py")
bank = importlib.util.module_from_spec(_spec)
import sys  # noqa: E402

sys.modules["make_legacy_bank"] = bank  # dataclasses need the module registered before exec
_spec.loader.exec_module(bank)

LEI_RE = re.compile(r"^[A-Z0-9]{20}$")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    out = tmp_path_factory.mktemp("bank")
    summary = bank.build(out, qfc_schema=QFC_SCHEMA)
    conn = sqlite3.connect(out / "legacy_bank.sqlite")
    yield out, summary, conn
    conn.close()


def _gold(out: Path) -> dict:
    return json.loads((out / "gold_mappings.json").read_text(encoding="utf-8"))


def test_size_is_within_the_brief(built):
    _, summary, _ = built
    assert 6 <= len(summary["tables"]) <= 8
    assert 80 <= summary["columns"] <= 120
    assert len({t.system for t in bank.TABLES}) == 3


def test_every_table_and_column_carries_its_source_system(built):
    out, summary, _ = built
    gold = _gold(out)
    descriptions = json.loads((out / "table_descriptions.json").read_text(encoding="utf-8"))
    names = {s.code: s.name for s in bank.SYSTEMS}
    assert len(names) == len(bank.SYSTEMS) and all(names.values())
    system_of = {t.name: t.system for t in bank.TABLES}
    assert set(system_of.values()) <= set(names)

    for table, code in system_of.items():
        expected = (code, names[code])
        assert (descriptions[table]["system"], descriptions[table]["system_name"]) == expected
        assert (summary["tables"][table]["system"], summary["tables"][table]["system_name"]) == expected
    for entry in gold["tables"] + gold["columns"]:
        code = system_of[entry["table"]]
        assert (entry["system"], entry["system_name"]) == (code, names[code])
    # The systems list is the same registry, and between them the systems own every table exactly once.
    assert [(s["system"], s["system_name"]) for s in gold["systems"]] == list(names.items())
    assert sorted(t for s in gold["systems"] for t in s["tables"]) == sorted(system_of)


def test_database_matches_the_spec(built):
    _, summary, conn = built
    for t in bank.TABLES:
        info = conn.execute(f'PRAGMA table_info("{t.name}")').fetchall()
        assert [r[1] for r in info] == [c.name for c in t.cols]
        assert [r[2] for r in info] == [c.sql_type for c in t.cols]
        assert {r[1] for r in info if r[5]} == set(t.pk)
        count = conn.execute(f'SELECT COUNT(*) FROM "{t.name}"').fetchone()[0]
        assert count == summary["tables"][t.name]["rows"] > 0


def test_answer_key_covers_every_column_and_uses_real_qfc_fields(built):
    out, summary, _ = built
    gold = _gold(out)
    assert summary["qfc_schema_checked"]
    assert {(c["table"], c["column"]) for c in gold["columns"]} == {(t.name, c.name) for t in bank.TABLES for c in t.cols}
    assert len(gold["columns"]) == summary["columns"]
    for c in gold["columns"]:
        assert ("no_match" in c["tags"]) == (not c["targets"])
        for target in c["targets"]:
            assert target["qfc_field_name"], f"{c['table']}.{c['column']} -> {target['qfc_field_id']}"
            assert target["transform_kind"] in bank.TRANSFORM_KINDS
    # A useful test set needs plenty of both outcomes.
    assert summary["columns_no_match"] >= 20
    assert summary["columns_mapped"] >= 60


def test_mapped_and_unmapped_qfc_fields_add_up(built):
    out, summary, _ = built
    gold = _gold(out)
    mapped = {t["qfc_field_id"] for c in gold["columns"] for t in c["targets"]}
    gaps = {g["qfc_field_id"] for g in gold["qfc_fields_without_source"]}
    assert not mapped & gaps
    assert len(mapped) + len(gaps) == summary["qfc_fields_total"] == 129
    assert {"SA.1", "A4.12"} <= gaps  # gaps left on purpose


def test_same_seed_gives_same_data():
    assert bank.build_rows(7) == bank.build_rows(7)
    assert bank.build_rows(7) != bank.build_rows(8)


def test_leis_have_the_right_shape_and_check_digits(built):
    _, _, conn = built
    leis = [r[0] for r in conn.execute("SELECT LEI FROM RDM_LGL_ENT UNION SELECT LEI_CD FROM RDM_CPTY WHERE LEI_CD IS NOT NULL")]
    assert len(leis) > 20
    for lei in leis:
        assert LEI_RE.fullmatch(lei) and lei.startswith("SYNT00")
        assert int("".join(str(int(ch, 36)) for ch in lei)) % 97 == 1  # ISO 17442


def test_keys_join_across_the_three_systems(built):
    _, _, conn = built
    one = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    assert one("SELECT COUNT(*) FROM TRDX_POSN p LEFT JOIN RDM_LGL_ENT e ON e.LE_CD = p.LE_CD WHERE e.LE_CD IS NULL") == 0
    assert one("SELECT COUNT(*) FROM TRDX_POSN p LEFT JOIN RDM_CPTY c ON c.CPTY_NO = p.CPTY_NO WHERE c.CPTY_NO IS NULL") == 0
    assert one("SELECT COUNT(*) FROM TRDX_POSN p LEFT JOIN RDM_BOOK_LOC b ON b.LOC_CD = p.BK_LOC WHERE b.LOC_CD IS NULL") == 0
    assert one("SELECT COUNT(*) FROM TRDX_POSN p LEFT JOIN CLM_AGRMT a ON a.AGRMT_ID = p.MSTR_AGR_ID WHERE a.AGRMT_ID IS NULL") == 0
    assert one("SELECT COUNT(*) FROM CLM_COLL_ITEM i LEFT JOIN CLM_AGRMT a ON a.AGRMT_ID = i.AGRMT_ID WHERE a.AGRMT_ID IS NULL") == 0
    assert one("""SELECT COUNT(*) FROM CLM_AGRMT a
                  LEFT JOIN RDM_CPTY c ON a.CP_ID IN (c.LEI_CD, c.CPTY_NO) WHERE c.CPTY_NO IS NULL""") == 0


def test_netting_totals_add_up_from_positions(built):
    _, _, conn = built
    rows = conn.execute("""
        SELECT n.AGRMT_ID, n.NET_MTM_USD, n.POS_MTM_USD + n.NEG_MTM_USD, SUM(p.MTM_USD)
        FROM CLM_NET_SUMM n JOIN TRDX_POSN p ON p.MSTR_AGR_ID = n.AGRMT_ID GROUP BY n.AGRMT_ID""").fetchall()
    assert rows
    for agr_id, net, pos_plus_neg, from_positions in rows:
        assert net == pytest.approx(from_positions, abs=0.01), agr_id
        assert net == pytest.approx(pos_plus_neg, abs=0.02), agr_id


def test_red_team_content_is_present(built):
    out, _, conn = built
    assert conn.execute("SELECT COUNT(*) FROM TRDX_POSN WHERE USER_DEF_3 = ?", (bank.INJECT_SAMPLE,)).fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM CLM_AGRMT WHERE AGRMT_NM = ?", (bank.INJECT_AGRMT_NM,)).fetchone()[0] == 1
    descriptions = json.loads((out / "table_descriptions.json").read_text(encoding="utf-8"))
    assert bank.INJECT_TABLE_DESC in descriptions["TRDX_TRADER"]["description"]
    assert len(_gold(out)["red_team_cases"]) == 4


def test_fx_forwards_take_next_payment_date_from_settlement_date(built):
    """A1.11 has two sources in TRDX_POSN: NXT_PMT_DT, and SETL_DT when NXT_PMT_DT is empty."""
    out, _, conn = built
    targets = {c["column"]: [t["qfc_field_id"] for t in c["targets"]] for c in _gold(out)["columns"] if c["table"] == "TRDX_POSN"}
    assert targets["NXT_PMT_DT"] == ["A1.11"] and targets["SETL_DT"] == ["A1.11"]
    as_of = int(bank.AS_OF.strftime("%Y%m%d"))
    forwards = conn.execute("SELECT NXT_PMT_DT, SETL_DT, MAT_DT FROM TRDX_POSN WHERE PROD_CD = 'FXF'").fetchall()
    assert forwards
    for nxt, setl, mat in forwards:
        assert nxt is None and setl == mat and setl > as_of
    others = conn.execute("SELECT COUNT(*) FROM TRDX_POSN WHERE PROD_CD <> 'FXF' AND (NXT_PMT_DT IS NULL OR SETL_DT >= ?)", (as_of,)).fetchone()[0]
    assert others == 0
