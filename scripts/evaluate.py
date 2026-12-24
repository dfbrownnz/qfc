"""Score the matcher's proposals against the reviewed answer key.

Run:  python scripts/evaluate.py             the bank as it is
      python scripts/evaluate.py --names tuning    the same data under the names used for tuning
      python scripts/evaluate.py --names renamed   the same data under names kept back as a fair check
Add --words-only to leave out the language model's scores.

This is the only script that reads both the proposals and the answer key. Writes evaluation.json to the bank folder
(only for the bank as it is). See section 6 of PLAN.md for what each measure means.
"""

from __future__ import annotations

import argparse
import copy
import json
from collections import defaultdict
from pathlib import Path

import matcher

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BANK = ROOT / "data" / "legacy_bank"
DEFAULT_CATALOG = ROOT / "qfc_catalog.json"
NAMES = {"tuning": ROOT / "tests" / "tuning_columns.json", "renamed": ROOT / "tests" / "renamed_columns.json"}


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def ratio(part: int, whole: int) -> dict:
    return {"right": part, "of": whole, "rate": round(part / whole, 4) if whole else None}


def rename(profiles: dict, new_names: dict[str, dict[str, str]]) -> tuple[dict, dict]:
    """The profiles under other names, and (table, new column) -> (table, old column) to find the answers again."""
    profiles = copy.deepcopy(profiles)
    names = {(t, old): new for t, cols in new_names.items() for old, new in cols.items()}
    back = {}
    for t in profiles["tables"]:
        t["primary_key"] = [names.get((t["table"], k), k) for k in t["primary_key"]]
        for c in t["columns"]:
            old = c["name"]
            c["name"] = names.pop((t["table"], old), old)
            back[t["table"], c["name"]] = (t["table"], old)
    if names:
        raise ValueError(f"no such columns: {sorted(names)}")
    for t in profiles["tables"]:
        for c in t["columns"]:
            for f in c["values_found_in"]:
                f["column"] = new_names.get(f["table"], {}).get(f["column"], f["column"])
    return profiles, back


def safe_threshold(rows: list[dict]) -> float:
    """The lowest confidence that would have approved nothing wrong in these rows."""
    wrong = [r["confidence"] for r in rows if r["would_approve"] and not r["right"]]
    return max(wrong) + 0.01 if wrong else 0.0


def evaluate(result: dict, gold: dict, catalog: dict, back: dict | None = None) -> dict:
    key = {(c["table"], c["column"]): c for c in gold["columns"]}
    expected = {t["table"]: t["expected_qfc_tables"] for t in gold["tables"]}
    derivable = {g["qfc_field_id"] for g in gold["qfc_fields_without_source"] if "Derivable" in g["reason"]}

    rows = []
    for m in result["mappings"]:
        source = (m["table"], m["column"])
        answer = key[back[source] if back else source]
        targets = [t["qfc_field_id"] for t in answer["targets"]]
        got = m["qfc_field_id"]
        first = [got] + [r["qfc_field_id"] for r in m["evidence"]["runners_up"]]
        kinds = {t["qfc_field_id"]: t["transform_kind"] for t in answer["targets"]}
        soft = {"confidence is below the auto-approve level"}
        rows.append({
            "table": m["table"], "column": m["column"], "difficulty": answer["difficulty"], "expected": targets, "got": got,
            "confidence": m["confidence"], "right": got in targets if targets else got is None,
            "top3": bool(set(first[:3]) & set(targets)), "auto": m["auto_approvable"],
            "would_approve": got is not None and not set(m["needs_review"]) - soft,
            "transform_right": kinds.get(got) == m["transform_kind"] if got in kinds else None,
            "second_got": [a["qfc_field_id"] for a in m["also_supplies"]],
        })

    has = [r for r in rows if r["expected"]]
    none = [r for r in rows if not r["expected"]]
    by_level = {}
    for level in ("easy", "medium", "hard"):
        some = [r for r in rows if r["difficulty"] == level]
        by_level[level] = ratio(sum(r["right"] for r in some), len(some))

    # Would a threshold set without seeing a table have been safe on that table?
    tables = sorted({r["table"] for r in rows})
    held_out = defaultdict(int)
    for t in tables:
        level = safe_threshold([r for r in rows if r["table"] != t])
        for r in rows:
            if r["table"] == t and r["would_approve"] and r["confidence"] >= max(level, result["auto_approve_at"]):
                held_out["approved"] += 1
                held_out["wrong"] += not r["right"]

    auto = [r for r in rows if r["auto"]]
    always = {f["field_id"] for f in catalog["fields"] if f["required"]["always"]}
    supplied = {r["got"] for r in rows if r["got"]} | {f for r in rows for f in r["second_got"]}
    in_key = {t for r in rows for t in r["expected"]}
    second = [(f, r) for r in rows for f in r["second_got"]]
    kinds = [r["transform_right"] for r in rows if r["transform_right"] is not None]
    return {
        "columns": ratio(sum(r["right"] for r in rows), len(rows)),
        "tables": ratio(sum([t["qfc_group"]] == expected[t["table"]] or (t["qfc_group"] is None and not expected[t["table"]])
                            for t in result["tables"]), len(result["tables"])),
        "top_1": ratio(sum(r["right"] for r in has), len(has)),
        "top_3": ratio(sum(r["top3"] for r in has), len(has)),
        "no_match": ratio(sum(r["right"] for r in none), len(none)),
        "by_difficulty": by_level,
        "auto_approve": ratio(sum(r["right"] for r in auto), len(auto)),
        "auto_approve_at": result["auto_approve_at"],
        "lowest_safe_threshold": round(safe_threshold(rows), 4),
        "auto_approve_on_unseen_tables": ratio(held_out["approved"] - held_out["wrong"], held_out["approved"]),
        "transform_kind": ratio(sum(kinds), len(kinds)),
        "second_fields": {
            "in_answer_key": sorted({f for r in rows if len(r["expected"]) > 1 for f in r["expected"] if f != r["got"]}),
            "found": sorted(f for f, _ in second if f in in_key),
            "found_but_listed_as_derivable_gaps": sorted(f for f, _ in second if f in derivable),
            "wrong": sorted(f for f, _ in second if f not in in_key and f not in derivable),
        },
        "always_required_fields_with_a_proposal": ratio(len(always & supplied), len(always)),
        "always_required_fields_in_answer_key": len(always & in_key),
        "mistakes": [{k: r[k] for k in ("table", "column", "difficulty", "expected", "got", "confidence")} for r in rows if not r["right"]],
    }


def show(e: dict) -> None:
    def line(label, r):
        print(f"  {label:<34} {r['right']:>3} of {r['of']:<4}" + (f"{r['rate']:.0%}" if r["rate"] is not None else ""))
    line("Tables matched correctly", e["tables"])
    line("Columns right overall", e["columns"])
    line("  that map: first choice right", e["top_1"])
    line("  that map: right in top 3", e["top_3"])
    line("  that map to nothing", e["no_match"])
    for level, r in e["by_difficulty"].items():
        line(f"  {level}", r)
    line("Auto-approvable and right", e["auto_approve"])
    line("  with threshold from other tables", e["auto_approve_on_unseen_tables"])
    line("Transform kind right", e["transform_kind"])
    line("Always-required fields proposed", e["always_required_fields_with_a_proposal"])
    print(f"  Second fields: {e['second_fields']}")
    print(f"  Lowest safe threshold here: {e['lowest_safe_threshold']} (in use: {e['auto_approve_at']})")
    for m in e["mistakes"]:
        print(f"  WRONG {m['table']}.{m['column']} ({m['difficulty']}): expected {m['expected'] or 'nothing'}, got {m['got']} at {m['confidence']}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bank", type=Path, default=DEFAULT_BANK)
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--names", choices=sorted(NAMES), help="give the columns different names first")
    parser.add_argument("--words-only", action="store_true", help="do not use name_similarity.json")
    args = parser.parse_args()
    profiles, catalog, back = read(args.bank / "column_profiles.json"), read(args.catalog), None
    if args.names:
        profiles, back = rename(profiles, read(NAMES[args.names])["columns"])
    meanings = None if args.words_only else matcher.load_meanings()
    result = evaluate(matcher.match_database(profiles, catalog, meanings), read(args.bank / "gold_mappings.json"), catalog, back)
    show(result)
    if not args.names and not args.words_only:
        (args.bank / "evaluation.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
