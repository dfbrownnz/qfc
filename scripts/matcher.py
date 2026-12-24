"""Match source columns to QFC fields.

Run:  python scripts/matcher.py
Reads column_profiles.json (from profiler.py), qfc_catalog.json and, if present, data/name_similarity.json. It never opens the answer key.
Writes data/legacy_bank/proposed_mappings.json: one proposal per column, with the evidence.

How it works:
  1. Table stage. Each source table is scored against the 8 QFC groups, and may match none.
  2. Column stage. Its columns are scored against that group's fields only. Rules on the values can rule a match
     out; words in the name, and links to other tables, rank what is left. When no field fits the words well,
     closeness in meaning is used instead, from name_similarity.json (embed.py makes it with a local model).
     A match made that way always goes to a person.
  3. Choosing. Within one source table a QFC field gets one main column. A second column that claims it is a
     fallback if the main one is sometimes empty, otherwise a conflict. Different source tables never conflict:
     several systems may feed the same QFC table.

Everything it writes is a proposal. "auto_approvable" says no reason was found to need a person, and
"needs_review" lists the reasons when there are some. Key fields (tier 1) always need one.

Table descriptions are never used. They are free text from the source, and an instruction can hide in them.
"""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import lexicon as lex

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BANK = ROOT / "data" / "legacy_bank"
DEFAULT_CATALOG = ROOT / "qfc_catalog.json"
DEFAULT_MEANINGS = ROOT / "data" / "name_similarity.json"
VERSION = "2"

MIN_TABLE_SCORE = 0.35    # below this a table matches no QFC group
MIN_CONFIDENCE = 0.35     # below this a column matches no QFC field
AUTO_APPROVE_AT = 0.80    # evaluate.py: the highest wrong match nothing else stops scores 0.60, so this leaves a margin
CLOSE = 0.08              # two scores this near each other are too close to call
PASS = 0.95               # share of values that must pass a rule; real data has a few bad rows
WORD_WEIGHT = 0.7         # the rest of the score comes from the values
MEANING_FROM, MEANING_TO = 0.10, 0.65  # model scores at or below the first count as 0, at or above the second as 1
CLEAR_WORDS = 0.40        # when some field fits the words this well, the words decide and meaning is not used
GUESSED_WORD = 0.75       # credit for an abbreviation that was worked out rather than looked up


# --- words ----------------------------------------------------------------------------------------------------

def _stem(word: str) -> str:
    if word in lex.SYNONYMS:
        return lex.SYNONYMS[word]
    if len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "y"
    elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    return lex.SYNONYMS.get(word, word)


def text_words(text: str) -> set[str]:
    """The ideas in a QFC name or description."""
    text = text.lower()
    for pattern, replacement in lex.PHRASES:
        text = re.sub(pattern, f" {replacement} ", text)
    text = re.sub(r"\b[a-z]{1,2}\.\d+(\.\d+)*|\b[a-z]-\d", " ", text)  # field and table numbers such as A2.9
    return {_stem(w) for w in re.findall(r"[a-z]+", text) if w not in lex.STOP_WORDS}


def name_words(name: str) -> list[str]:
    """The ideas in a column or table name. SETL_DT -> [settlement, date]."""
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", name)
    parts = [p for p in re.split(r"[^a-z]+", spaced.lower()) if p]
    words = []
    for part in parts:
        for other in parts:
            if (part, other) in lex.IN_CONTEXT:
                words.append(lex.IN_CONTEXT[part, other])
                break
        else:
            words += lex.ABBREVIATIONS.get(part, part).split()
    return list(dict.fromkeys(_stem(w) for w in words if w not in lex.EMPTY_WORDS))


def phrase(name: str) -> str:
    """The name written out for the language model. SETL_DT -> "settlement date"."""
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", name).lower()
    parts = [p for p in re.split(r"[^a-z]+", spaced) if p and p not in lex.EMPTY_WORDS]
    return " ".join(lex.ABBREVIATIONS.get(p, p) for p in parts).replace("usdollar", "US dollars")


def abbreviates(short: str, word: str) -> bool:
    """Could "settlmt" stand for "settlement"? Same first letter, letters in order, and most of the consonants."""
    if len(short) < 3 or len(short) >= len(word) or short[0] != word[0]:
        return False
    if word.startswith(short):
        return len(short) >= 4 or len(short) * 2 >= len(word)
    rest = iter(word)
    if not all(c in rest for c in short):
        return False
    consonants = [c for c in word if c not in "aeiou"]
    return len(short) * 5 >= len(consonants) * 3


# --- the catalogue --------------------------------------------------------------------------------------------

class Catalog:
    def __init__(self, raw: dict, meanings: dict | None = None):
        self.meanings = {p: dict(zip(meanings["field_ids"], row)) for p, row in meanings["phrases"].items()} if meanings else {}
        self.fields = {f["field_id"]: f for f in raw["fields"]}
        self.groups = {g["group"]: g for g in raw["groups"]}
        self.names = {i: text_words(f["name"]) for i, f in self.fields.items()}
        self.words = {i: self.names[i] | text_words(f["description"]) | text_words(f["format_hint"]) for i, f in self.fields.items()}
        self.weights = {g: self._weights(v["field_ids"]) for g, v in self.groups.items()}

    def meaning(self, column: str, field_id: str) -> float:
        """How close the names are in meaning, 0 to 1. 0 when the model has not seen the name (see embed.py)."""
        raw = self.meanings.get(phrase(column), {}).get(field_id, 0.0)
        return min(max((raw - MEANING_FROM) / (MEANING_TO - MEANING_FROM), 0.0), 1.0)

    def _weights(self, field_ids: list[str]) -> dict[str, float]:
        """A word that few fields of the group use says more than one they all share."""
        used = Counter(w for i in field_ids for w in self.words[i])
        return {w: math.log(1 + len(field_ids) / n) for w, n in used.items()}

    def weight(self, group: str, word: str) -> float:
        known = self.weights[group]
        base = known.get(word, max(known.values()))  # a word the group never uses is strong evidence against
        return base * (0.4 if word in lex.KIND_WORDS else 1.0)


def similarity(catalog: Catalog, name: list[str], field_id: str) -> tuple[float, list[str]]:
    """How well the column's words fit the field, 0 to 1, and the words that matched."""
    group = catalog.fields[field_id]["group"]
    in_name, in_text = catalog.names[field_id], catalog.words[field_id]
    explained = total = 0.0
    matched, hit = [], set()
    for word in name:
        w = catalog.weight(group, word)
        total += w
        if word in in_name:
            credit, found = 1.0, word
        elif word in in_text:
            credit, found = 0.8, word
        else:
            options = sorted(t for t in in_text if abbreviates(word, t))
            credit, found = (GUESSED_WORD, options[0]) if options else (0.0, None)
        if found:
            explained += w * credit
            hit.add(found)
            matched.append(found)
    if not total:
        return 0.0, []
    wanted = sum(catalog.weight(group, w) for w in in_name)
    covered = sum(catalog.weight(group, w) for w in in_name & hit)
    return 0.7 * explained / total + 0.3 * (covered / wanted if wanted else 0), matched


# --- the values -----------------------------------------------------------------------------------------------

@dataclass
class Links:
    """What the other source tables turned out to be, so that links between tables count as evidence."""
    groups: dict[str, str | None]                  # source table -> QFC group
    lei_tables: set[str]                           # tables that hold an LEI for each id
    key_of: dict[str, str]                         # QFC group -> its shared key field


NO_LINKS = Links({}, set(), {})
VETO = None


def rule_share(col: dict, field_id: str) -> float:
    return next((r["share"] for r in col["rules_passed"] if field_id in r["field_ids"]), 0.0)


def holds_lei(col: dict) -> bool:
    return any(r["kind"] == "pattern" and "{20}" in r["value"] and r["share"] >= PASS for r in col["rules_passed"])


def is_yes_no(col: dict) -> bool:
    return any(r["kind"] == "enum" and set(r["value"]) == {"Y", "N"} and r["share"] >= PASS for r in col["rules_passed"])


def value_score(col: dict, table: str, field: dict, links: Links) -> tuple[float | None, list[str], str]:
    """(score 0 to 1 or VETO, reasons, transform kind). VETO: the values rule the match out."""
    rule, kind, sql = field["rule"], field["rule_kind"], field["sql_type"]
    family, fid = col["type_family"], field["field_id"]
    if col["empty_rate"] == 1:
        return VETO, ["the column is empty"], "unknown"

    # Dates
    is_date = col["date_format"] is not None and family != "timestamp"
    if family == "timestamp" or (sql == "Date") != is_date:
        return VETO, ["one is a date and the other is not"], "unknown"
    if is_date:
        # Every row of a snapshot has the same date, and that is what an as-of date looks like.
        snapshot = "snapshot" in catalog_words(field)
        if snapshot != (col["distinct"] == 1 and col["rows"] > 1):
            return 0.2, ["the spread of dates does not suit this field"], "format"
        iso = col["date_format"] == "YYYY-MM-DD"
        return 0.8, [f"dates written {col['date_format']}"], "direct" if iso else "format"

    # Numbers
    if sql.startswith("Num") != (family == "decimal"):
        return VETO, ["one is an amount and the other is not"], "unknown"
    if family == "decimal":
        n = col["numbers"]
        if n is None:
            return VETO, ["some values are not numbers"], "unknown"
        if rule.get("maximum") == 0 and n["sign"] not in ("zero_or_less", "zero"):
            return VETO, ["must not be above zero"], "unknown"
        if rule.get("minimum") == 0 and n["sign"] not in ("zero_or_more", "zero"):
            return VETO, ["must not be below zero"], "unknown"
        if "Num(25" not in sql:
            return (0.9, ["fits 0 to 100"], "direct") if n["within_0_100"] else (VETO, ["does not fit 0 to 100"], "unknown")
        if n["within_0_100"] and n["sign"] != "zero":
            return VETO, ["looks like a percentage"], "unknown"
        return 0.6, ["an amount"], "direct"

    # Fields with an exact rule
    if kind:
        passed = rule_share(col, fid)
        yes_no_field = kind == "enum" and "Y" in rule["enum"]
        if passed >= PASS:
            return (0.7 if yes_no_field else 0.9), [f"{passed:.0%} of values pass the field's rule"], "direct"
        if yes_no_field:
            return VETO, ["not Y/N"], "unknown"
        if kind == "enum" and 2 <= col["distinct"] <= len(rule["enum"]) and col["max_length"] <= 12:
            return 0.5, ["a code list of the right size, to be translated"], "code_lookup"
        if field["refers_to"]:
            target = next((f for f in col["values_found_in"] if f["table"] in links.lei_tables and f["share"] >= PASS), None)
            if target:
                return 0.7, [f"an id of {target['table']}, which holds the LEI"], "code_lookup"
        return VETO, ["values fail the field's rule"], "unknown"
    if field["format_hint"].startswith("LEI (") and not holds_lei(col):
        return VETO, ["the field must hold an LEI"], "unknown"
    if is_yes_no(col):
        return VETO, ["the column is Y/N and the field is not"], "unknown"
    if any(r["share"] >= PASS and r["kind"] == "format" for r in col["rules_passed"]):
        return VETO, ["the column holds emails"], "unknown"
    limit = rule.get("maxLength")
    if limit and col["max_length"] > limit:
        return VETO, [f"longer than {limit} characters"], "unknown"

    # Links to other tables
    found = [f for f in col["values_found_in"] if f["share"] >= PASS or (f["share"] >= 0.2 and col["max_length"] == 20)]
    linked = {links.key_of.get(links.groups.get(f["table"])): f for f in found}
    linked.pop(None, None)
    if field["refers_to"]:
        if field["refers_to"] in linked:
            f = linked[field["refers_to"]]
            return 1.0, [f"its values are ids in {f['table']}.{f['column']}"], "direct"
        if linked or any(k == field["refers_to"] for g, k in links.key_of.items() if g in links.groups.values()):
            return 0.15, ["its values are not ids of the table this field refers to"], "direct"
    elif linked and not col["unique"] and field["field_id"] not in links.key_of.values():
        return 0.15, ["its values are ids of another table"], "direct"
    if any(links.groups and links.groups.get(f["table"]) is None for f in found):
        return VETO, ["its values are ids of a table outside the QFC scope"], "unknown"

    # Plain text and ids
    text_field = field["format_hint"] == "Text" and sql in ("Varchar(200)", "Varchar(500)")
    prose = "space" in col["characters"]
    if prose and re.search(r"\bID\b|Alphanumeric|ISIN|LEI", field["format_hint"]):
        return VETO, ["words where an identifier is expected"], "unknown"
    if holds_lei(col):  # the QFC schema says which fields take an LEI, and prefers it to an internal number
        takes_lei = "LEI" in field["format_hint"]
        return (0.95, ["every value has the form of an LEI"], "direct") if takes_lei else (VETO, ["LEIs do not belong here"], "unknown")
    if field["primary_key"]:
        return (0.8 if col["unique"] else 0.4), ["a different value on every row" if col["unique"] else "values repeat"], "direct"
    if text_field != prose and col["max_length"] > 0:
        return 0.3, ["words where a code is expected" if prose else "a code where words are expected"], "direct"
    coded = field["format_hint"] in ("Enum/Text", "Jurisdiction code") and not prose and col["max_length"] <= 12
    if coded and col["distinct"] <= 20 and not col["unique"]:
        return 0.8, ["a short list of codes, as this field expects"], "code_lookup"
    return 0.6, ["the kind of value fits"], "code_lookup" if coded else "direct"


def catalog_words(field: dict) -> set[str]:
    return text_words(field["name"])


# --- matching -------------------------------------------------------------------------------------------------

@dataclass
class Candidate:
    column: str
    field_id: str
    score: float
    words: float
    matched: list[str]
    reasons: list[str]
    transform: str
    score_kind: str = "words_and_values"


def score_table_group(catalog: Catalog, table: dict, group: str, links: Links) -> dict[str, list[Candidate]]:
    """Every possible match between the table's columns and the group's fields, best first."""
    result = {}
    for col in table["columns"]:
        name = name_words(col["name"])
        options, possible = [], []
        for fid in catalog.groups[group]["field_ids"]:
            value, reasons, transform = value_score(col, table["table"], catalog.fields[fid], links)
            if value is not VETO:
                when = catalog.fields[fid]["required"]["when"]
                if when and when["equals"] == "Y" and col["empty_rate"] == 0:
                    value, reasons = value / 2, reasons + ["filled on every row, but the field is needed only on some"]
                possible.append((fid, value, reasons, transform, *similarity(catalog, name, fid)))
        clear = max((p[4] for p in possible), default=0.0) >= CLEAR_WORDS
        for fid, value, reasons, transform, words, matched in possible:
            meaning = 0.0 if clear else catalog.meaning(col["name"], fid)
            if name and not matched and not meaning:
                continue
            kind = "meaning_and_values" if meaning > words else "words_and_values"
            score = WORD_WEIGHT * max(words, meaning) + (1 - WORD_WEIGHT) * value
            options.append(Candidate(col["name"], fid, score, max(words, meaning), matched, reasons, transform, kind))
        result[col["name"]] = sorted(options, key=lambda c: (-round(c.score, 2), catalog.groups[group]["field_ids"].index(c.field_id)))
    return result


def choose(options: dict[str, list[Candidate]]) -> dict[str, Candidate]:
    """Best pairs first: one main column per field, and one field per column. Scores that agree to two decimals
    are a tie, and the field listed first in the QFC schema wins; such a match always goes to a person."""
    taken_fields, chosen = set(), {}
    pairs = sorted((c for cs in options.values() for c in cs if c.score >= MIN_CONFIDENCE), key=lambda c: -round(c.score, 2))
    for c in pairs:
        if c.column not in chosen and c.field_id not in taken_fields:
            chosen[c.column] = c
            taken_fields.add(c.field_id)
    return chosen


def rank_groups(catalog: Catalog, table: dict, links: Links) -> list[tuple[str, float]]:
    """How well the table as a whole fits each QFC group. Half: how much of the table is explained. Half: how
    much of what the group always needs, other than the as-of date and entity every table has, is there."""
    title = set(name_words(table["table"]))
    scores = []
    for group, info in catalog.groups.items():
        chosen = choose(score_table_group(catalog, table, group, links))
        explained = sum(c.score for c in chosen.values()) / len(table["columns"])
        needed = [i for i in info["field_ids"] if catalog.fields[i]["required"]["always"]
                  and catalog.fields[i]["name"] not in ("As of date", "Records entity identifier")]
        found = {c.field_id: c.score for c in chosen.values()}
        supplied = sum(found.get(i, 0) for i in needed) / len(needed)
        named = len(title & text_words(info["name"])) > 0
        scores.append((group, round(0.45 * explained + 0.45 * supplied + 0.10 * named, 4)))
    return sorted(scores, key=lambda x: -x[1])


def find_links(catalog: Catalog, tables: list[dict], groups: dict[str, str | None]) -> Links:
    key_of = {}
    for f in catalog.fields.values():
        if f["refers_to"]:
            key = catalog.fields[f["refers_to"]]
            key_of[key["group"]] = key["field_id"]
    lei_rules = {f["field_id"] for f in catalog.fields.values() if f["rule"].get("pattern") == "^[A-Z0-9]{20}$"}
    lei_tables = {
        t["table"] for t in tables if groups.get(t["table"]) == "CO"
        and any(c["unique"] and any(set(r["field_ids"]) & lei_rules and r["share"] >= PASS for r in c["rules_passed"]) for c in t["columns"])
    }
    return Links(groups, lei_tables, key_of)


def match_by_values(catalog: Catalog, table: dict, group: str, chosen: dict[str, Candidate], links: Links) -> None:
    """Columns whose name says nothing (USER_DEF_1). Only strong evidence counts: an exact rule, or a link."""
    for col in table["columns"]:
        if col["name"] in chosen or name_words(col["name"]):
            continue
        used = {c.field_id for c in chosen.values()}
        options = []
        for fid in catalog.groups[group]["field_ids"]:
            field = catalog.fields[fid]
            if fid in used:
                continue
            value, reasons, transform = value_score(col, table["table"], field, links)
            if value is VETO or value < 0.9:
                continue
            when = field["required"]["when"]
            # A field needed only when a flag is set suits a mostly empty column, if the table has that flag.
            suits = bool(when and when["field_id"] in used and col["empty_rate"] > 0)
            if when and not suits:
                continue
            if suits:
                reasons = reasons + [f"filled on some rows, and {when['field_id']}, which decides when it is needed, is in this table"]
            options.append(Candidate(col["name"], fid, 0.70 + 0.05 * suits, 0.0, [], reasons, transform, "values_only"))
        options.sort(key=lambda c: -c.score)
        if options and (len(options) == 1 or options[0].score > options[1].score):
            chosen[col["name"]] = options[0]


def match_table(catalog: Catalog, table: dict, group: str, links: Links) -> list[dict]:
    options = score_table_group(catalog, table, group, links)
    chosen = choose(options)
    match_by_values(catalog, table, group, chosen, links)
    columns = {c["name"]: c for c in table["columns"]}
    # Where the schema takes "an LEI or an internal number", the LEI is the main source and the number fills in.
    for name, col in columns.items():
        if name in chosen or not holds_lei(col) or col["empty_rate"] == 0:
            continue
        for want in options[name]:
            holder = next((c for c in chosen.values() if c.field_id == want.field_id), None)
            if want.score >= MIN_CONFIDENCE and holder and not holds_lei(columns[holder.column]):
                chosen[name] = want
                del chosen[holder.column]
                break
    main = {c.field_id: c for c in chosen.values()}
    proposals = []
    for name, col in columns.items():
        pick = chosen.get(name)
        role, conflict = "main", None
        if pick is None:
            # The field this column wanted most went to another column. Is it a fallback, or a rival?
            lost = next((c for c in options[name] if c.score >= MIN_CONFIDENCE and c.field_id in main), None)
            if lost:
                winner = columns[main[lost.field_id].column]
                fills_gap = winner["empty_rate"] > 0 and col["empty_rate"] < winner["empty_rate"]
                if fills_gap:
                    pick, role = lost, "fallback"
                else:
                    conflict = {"field_id": lost.field_id, "column": winner["name"], "score": round(lost.score, 4)}
        proposals.append(_proposal(catalog, table, col, group, options[name], pick, role, conflict, main))

    by_name = {p["column"]: p for p in proposals}
    for p in proposals:
        rival = p["conflict_with"]
        if rival:  # the winner needs a look only if it was close
            winner = by_name[rival["column"]]
            if winner["confidence"] - rival["score"] < CLOSE:
                _review(winner, f"{p['column']} claims the same field and scores nearly as well")
        if p["role"] == "fallback":
            _review(by_name[main[p["qfc_field_id"]].column], f"used together with {p['column']}, which fills in when it is empty")
    return proposals


def _review(p: dict, reason: str) -> None:
    p["needs_review"].append(reason)
    p["auto_approvable"] = False


def _proposal(catalog, table, col, group, options, pick, role, conflict, main) -> dict:
    p = {
        "system": table["system"], "system_name": table["system_name"], "table": table["table"], "column": col["name"],
        "qfc_group": group, "qfc_field_id": None, "qfc_field_name": None, "role": None,
        "confidence": 0.0, "score_kind": None, "similarity_score": 0.0, "transform_kind": None, "cde_tier": None,
        "also_supplies": [], "conflict_with": conflict,
        "evidence": {"words_matched": [], "values": [], "runners_up": []},
        "status": "PROPOSED", "auto_approvable": False, "needs_review": [], "matcher_version": VERSION,
    }
    others = [c for c in options if pick is None or c.field_id != pick.field_id][:2]
    p["evidence"]["runners_up"] = [{"qfc_field_id": c.field_id, "score": round(c.score, 4)} for c in others]
    if pick is None:
        p["similarity_score"] = round(max((c.words for c in options), default=0.0), 4)
        return p
    field = catalog.fields[pick.field_id]
    p |= {
        "qfc_field_id": pick.field_id, "qfc_field_name": field["name"], "role": role,
        "confidence": round(pick.score, 4), "score_kind": pick.score_kind, "similarity_score": round(pick.words, 4),
        "transform_kind": "derived" if role == "fallback" else pick.transform, "cde_tier": field["cde_tier"],
    }
    p["evidence"] |= {"words_matched": pick.matched, "values": pick.reasons}

    # "Has LEI" is not a column of its own: it is Y when the identifier it describes is an LEI.
    if holds_lei(col):
        for f in catalog.fields.values():
            if f["group"] == group and f["name"].startswith("Has LEI") and f["field_id"] not in main \
                    and re.search(rf"\b{re.escape(pick.field_id)}\b(?!\.?\d)", f["description"]):
                p["also_supplies"].append({"qfc_field_id": f["field_id"], "transform_kind": "derived"})
    # A code can also settle a more general category listed as a part of the same field (A1.7 and A1.7.2).
    if pick.transform == "code_lookup" and field["rule_kind"] is None:
        for f in catalog.fields.values():
            if f["field_id"].startswith(pick.field_id + ".") and f["rule_kind"] == "enum" and "Y" not in f["rule"]["enum"] \
                    and f["field_id"] not in main:
                p["also_supplies"].append({"qfc_field_id": f["field_id"], "transform_kind": "code_lookup"})

    free = [c for c in others if c.field_id not in main]
    if field["cde_tier"] == 1:
        p["needs_review"].append("key field: always needs a person")
    if role == "fallback":
        p["needs_review"].append(f"fallback for {main[pick.field_id].column}")
    if pick.score_kind == "values_only":
        p["needs_review"].append("the name says nothing; matched on values alone")
    if pick.score_kind == "meaning_and_values":
        p["needs_review"].append("matched by meaning, not by the words in the name")
    if p["also_supplies"]:
        p["needs_review"].append("supplies more than one field")
    if pick.transform == "code_lookup":
        p["needs_review"].append("codes need translating")
    if free and pick.score - free[0].score < CLOSE:
        p["needs_review"].append(f"{free[0].field_id} fits nearly as well")
    if pick.score < AUTO_APPROVE_AT:
        p["needs_review"].append("confidence is below the auto-approve level")
    p["auto_approvable"] = not p["needs_review"]
    return p


def load_meanings(path: Path = DEFAULT_MEANINGS) -> dict | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def identify_tables(catalog: Catalog, tables: list[dict]) -> tuple[dict, dict, Links]:
    """The table stage: the ranked groups and the chosen group of each table, and the links that follow."""
    links, groups, ranked = NO_LINKS, {}, {}
    for _ in range(2):  # the second round can use links to tables identified in the first
        ranked = {t["table"]: rank_groups(catalog, t, links) for t in tables}
        groups = {t: (r[0][0] if r[0][1] >= MIN_TABLE_SCORE else None) for t, r in ranked.items()}
        links = find_links(catalog, tables, groups)
    return ranked, groups, links


def assess(catalog: Catalog, table: dict, group: str, links: Links, column: str, field_id: str) -> Candidate | list[str]:
    """Score one chosen pair. A list of reasons means the column's values rule the field out."""
    col = next(c for c in table["columns"] if c["name"] == column)
    found = next((c for c in score_table_group(catalog, table, group, links)[column] if c.field_id == field_id), None)
    if found:
        return found
    value, reasons, transform = value_score(col, table["table"], catalog.fields[field_id], links)
    if value is VETO:
        return reasons
    return Candidate(column, field_id, (1 - WORD_WEIGHT) * value, 0.0, [], reasons, transform, "values_only")


def match_database(profiles: dict, raw_catalog: dict, meanings: dict | None = None) -> dict:
    catalog = Catalog(raw_catalog, meanings)
    tables = profiles["tables"]
    ranked, groups, links = identify_tables(catalog, tables)
    out_tables, mappings = [], []
    for t in tables:
        group = groups[t["table"]]
        out_tables.append({
            "system": t["system"], "table": t["table"], "qfc_group": group,
            "candidates": [{"qfc_group": g, "score": s} for g, s in ranked[t["table"]][:2]],
        })
        if group:
            mappings += match_table(catalog, t, group, links)
        else:
            mappings += [_proposal(catalog, t, c, None, [], None, "main", None, {}) for c in t["columns"]]
    return {
        "about": "Generated by scripts/matcher.py. Proposals only: nothing here is approved.",
        "matcher_version": VERSION, "auto_approve_at": AUTO_APPROVE_AT, "tables": out_tables, "mappings": mappings,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bank", type=Path, default=DEFAULT_BANK, help="folder with column_profiles.json")
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    args = parser.parse_args()
    profiles = json.loads((args.bank / "column_profiles.json").read_text(encoding="utf-8"))
    meanings = load_meanings()
    names = {phrase(c["name"]) for t in profiles["tables"] for c in t["columns"]} - {""}
    unknown = names - set(meanings["phrases"]) if meanings else names
    if unknown:
        print(f"  Note: {len(unknown)} column names are not in {DEFAULT_MEANINGS.name}, so only their words are used. Run embed.py.")
    result = match_database(profiles, json.loads(args.catalog.read_text(encoding="utf-8")), meanings)
    out = args.bank / "proposed_mappings.json"
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    matched = [m for m in result["mappings"] if m["qfc_field_id"]]
    print(f"Wrote {out}")
    for t in result["tables"]:
        print(f"  {t['table']:<14} -> {t['qfc_group'] or 'none':<5} {t['candidates']}")
    print(f"  {len(result['mappings'])} columns: {len(matched)} proposed, {sum(m['auto_approvable'] for m in matched)} auto-approvable")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
