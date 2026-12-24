"""Checks on the QFC field catalogue (scripts/build_qfc_catalog.py)."""

import copy
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("build_qfc_catalog", ROOT / "scripts" / "build_qfc_catalog.py")
builder = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(builder)

SCHEMA = json.loads((ROOT / "qfc_schema.json").read_text(encoding="utf-8"))
CATALOG = builder.build_catalog(SCHEMA)
FIELDS = {f["field_id"]: f for f in CATALOG["fields"]}


def test_counts_match_the_plan():
    counts = CATALOG["counts"]
    assert (counts["groups"], counts["fields"], counts["shared_keys"]) == (8, 129, 6)
    assert (counts["distinct_meanings"], counts["always_required"], counts["with_rule"]) == (97, 81, 44)
    assert sum(counts["by_tier"].values()) == 129


def test_committed_file_is_up_to_date():
    assert json.loads((ROOT / "qfc_catalog.json").read_text(encoding="utf-8")) == CATALOG


def test_shared_keys_and_references_agree():
    assert {k["field_id"] for k in CATALOG["shared_keys"]} == {"A3.3", "CP.2", "CO.2", "SA.1", "BL.1", "A1.3"}
    for key in CATALOG["shared_keys"]:
        assert key["used_by"] == [f["field_id"] for f in CATALOG["fields"] if f["refers_to"] == key["field_id"]]
        assert FIELDS[key["field_id"]]["refers_to"] is None  # one step always reaches the key itself


def test_rules_are_copied_from_the_schema():
    for table in SCHEMA["tables"].values():
        for field_id, rule in table["json_schema"]["properties"].items():
            assert FIELDS[field_id]["rule"] == rule
    assert FIELDS["A1.2"]["rule_kind"] == "pattern"
    assert FIELDS["A1.7.2"]["rule_kind"] == "enum"
    assert FIELDS["A1.8"]["rule_kind"] == "format"
    assert FIELDS["A1.3"]["rule_kind"] is None


def test_tiers_follow_the_rule_in_the_plan():
    for f in CATALOG["fields"]:
        if f["field_id"] in builder.TIER_OVERRIDES:
            continue
        shared = any(k["field_id"] == f["field_id"] for k in CATALOG["shared_keys"])
        expected = 1 if f["primary_key"] or shared else 2 if f["refers_to"] or f["required"]["always"] else 3
        assert f["cde_tier"] == expected, f["field_id"]


def test_an_owner_can_override_a_tier(monkeypatch):
    monkeypatch.setitem(builder.TIER_OVERRIDES, "A1.17", (1, "Because I said so."))
    field = next(f for f in builder.build_catalog(SCHEMA)["fields"] if f["field_id"] == "A1.17")
    assert (field["cde_tier"], field["cde_tier_reason"]) == (1, "Because I said so.")
    monkeypatch.setitem(builder.TIER_OVERRIDES, "Z9", (1, "No such field."))
    with pytest.raises(ValueError, match="Z9"):
        builder.build_catalog(SCHEMA)


def test_conditions_are_readable_and_point_to_real_fields():
    assert FIELDS["A1.15.1"]["required"] == {"always": False, "when": {"field_id": "A1.15", "equals": "Y"}}
    assert FIELDS["A1.10"]["required"] == {"always": False, "when": None}
    for f in CATALOG["fields"]:
        if f["required"]["when"]:
            assert f["required"]["when"]["field_id"] in FIELDS


def test_a_schema_that_contradicts_itself_is_refused():
    broken = copy.deepcopy(SCHEMA)
    next(iter(broken["tables"].values()))["json_schema"]["required"].pop()
    with pytest.raises(ValueError, match="always required"):
        builder.build_catalog(broken)
