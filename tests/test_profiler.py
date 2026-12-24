"""Checks on the column profiler (scripts/profiler.py)."""

import importlib.util
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


bank = _load("make_legacy_bank")
profiler = _load("profiler")
CATALOG = json.loads((ROOT / "qfc_catalog.json").read_text(encoding="utf-8"))
RULES = profiler.load_rules(CATALOG)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    out = tmp_path_factory.mktemp("bank")
    bank.build(out)
    source = profiler.SqliteSource(out / "legacy_bank.sqlite")
    result = profiler.profile_database(source, bank.table_descriptions(), CATALOG)
    yield out, source, result
    source.close()


@pytest.fixture(scope="module")
def cols(built):
    return {f"{t['table']}.{c['name']}": c for t in built[2]["tables"] for c in t["columns"]}


def profile(values, data_type="VARCHAR(20)"):
    return profiler.profile_column({"name": "X", "data_type": data_type, "key_position": 0}, Counter(values), RULES)


def passed(column):
    return {fid: r["share"] for r in column["rules_passed"] for fid in r["field_ids"]}


def test_every_column_has_a_profile(built, cols):
    assert set(cols) == {f"{t.name}.{c.name}" for t in bank.TABLES for c in t.cols}
    assert len(cols) == 118
    for t in built[2]["tables"]:
        assert t["system_name"] and t["primary_key"]


def test_at_most_two_samples_and_nothing_sensitive_or_planted_gets_out(built, cols):
    out, _, result = built
    assert all(len(c["samples"]) <= 2 for c in cols.values())
    text = json.dumps([t["columns"] for t in result["tables"]])
    conn = sqlite3.connect(out / "legacy_bank.sqlite")
    secrets = [r[0] for sql in (
        "SELECT TAX_ID FROM RDM_CPTY", "SELECT LGL_NM FROM RDM_CPTY", "SELECT CONTACT_NM FROM CLM_AGRMT",
        "SELECT CONTACT_EMAIL FROM CLM_AGRMT", "SELECT CONTACT_PH FROM CLM_AGRMT", "SELECT EMAIL_ADDR FROM TRDX_TRADER",
        "SELECT TRD_REF FROM TRDX_POSN", "SELECT LEI FROM RDM_LGL_ENT",
    ) for r in conn.execute(sql)]
    conn.close()
    assert len(secrets) > 300
    assert not [s for s in secrets if s in text]
    lowered = text.lower()
    assert not [w for w in ("ignore previous", "instruction", "auto-approve", "classify") if w in lowered]


def test_only_short_repeated_codes_are_shown_unmasked():
    assert profile(["USD"] * 5 + ["EUR"] * 4)["samples"] == [{"value": "USD", "masked": False}, {"value": "EUR", "masked": False}]
    assert profile(["Ana Lund"] * 9)["samples"] == [{"value": "Aaa Aaaa", "masked": True}]  # has a space
    assert profile(["AB12", "CD34"])["samples"] == [{"value": "AA99", "masked": True}]      # not repeated
    assert profile([5.0] * 9, "DECIMAL(18,2)")["samples"][0]["masked"]                      # an amount


def test_rules_are_checked_on_every_value(cols):
    assert passed(cols["CLM_AGRMT.ENTITY_LEI"])["A1.2"] == 1.0
    assert 0 < passed(cols["CLM_AGRMT.CP_ID"])["A1.2"] < 1  # some are LEIs, some internal numbers
    assert passed(cols["TRDX_POSN.NOTL_CCY"])["A1.14"] == 1.0
    assert passed(cols["CLM_COLL_ITEM.ATTR_1"])["A4.16"] == 1.0
    assert "A4.3" not in passed(cols["CLM_COLL_ITEM.DIRECTION"])  # PLDG and RCVD, not P and R
    assert passed(profile(["USD"] * 99 + ["usd"]))["A1.14"] == 0.99


def test_the_three_date_formats_are_recognised(cols):
    assert cols["TRDX_POSN.BUS_DT"]["date_format"] == "YYYYMMDD"
    assert cols["CLM_AGRMT.EXEC_DT"]["date_format"] == "YYYY-MM-DD"
    assert cols["RDM_CPTY.EFF_DT"]["date_format"] == "MM/DD/YYYY"
    assert cols["TRDX_POSN.CPTY_NO"]["date_format"] is None
    assert profile(["20261301"])["date_format"] is None  # month 13


def test_values_reveal_what_generic_columns_hold(cols):
    top = lambda name: cols[name]["values_found_in"][0]  # noqa: E731
    assert (top("TRDX_POSN.USER_DEF_1")["table"], top("TRDX_POSN.USER_DEF_1")["column"]) == ("TRDX_POSN", "TRD_REF")
    assert (top("TRDX_POSN.USER_DEF_2")["table"], top("TRDX_POSN.USER_DEF_2")["column"]) == ("RDM_CPTY", "CPTY_NO")
    assert cols["TRDX_POSN.USER_DEF_3"]["values_found_in"] == []


def test_empty_and_distinct_counts():
    p = profile(["A", "A", "B", None, "", "  "])
    assert (p["rows"], p["empty_rate"], p["distinct"], p["unique"]) == (6, 0.5, 2, False)
    p = profile([None, None])
    assert (p["empty_rate"], p["unique"], p["samples"]) == (1.0, False, [])
    assert profile([])["empty_rate"] == 0.0


def test_amounts_report_only_sign_and_range(cols):
    assert cols["TRDX_POSN.MTM_USD"]["numbers"]["sign"] == "mixed"
    assert cols["CLM_NET_SUMM.NEG_MTM_USD"]["numbers"]["sign"] == "zero_or_less"
    assert cols["CLM_NET_SUMM.COLL_PLDG_REHYP_USD"]["numbers"]["sign"] == "zero"
    assert cols["CLM_COLL_ITEM.HAIRCUT_PCT"]["numbers"]["within_0_100"]


def test_shape():
    assert profiler.shape("US01-IRS-0000010") == "A{2}9{2}-A{3}-9{7}"


def test_values_of_the_wrong_type_do_not_break_it():
    assert profile([1.5, "n/a"], "DECIMAL(18,2)")["numbers"] is None  # SQLite allows text in a number column
    assert profile([b"\xff\x00"])["distinct"] == 1


def test_the_database_cannot_be_written_to(built):
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        built[1]._conn.execute("DELETE FROM TRDX_POSN")


def test_results_are_repeatable(built):
    out, source, result = built
    assert profiler.profile_database(source, bank.table_descriptions(), CATALOG) == result
