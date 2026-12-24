"""Words the matcher knows: database abbreviations and QFC synonyms.

General knowledge about banking databases, not facts about one bank. Add an abbreviation here when a new
system uses one the matcher does not recognise. Abbreviations not listed are still tried against the words of
the QFC fields (see matcher.py), so SETTLMT can find "settlement" without an entry.
"""

# Column-name part -> words. Several words mean the abbreviation stands for all of them.
ABBREVIATIONS = {
    "acct": "account", "accr": "accrued", "actv": "active", "addr": "address", "adj": "adjusted", "affil": "affiliate",
    "agmt": "agreement", "agr": "agreement", "agrmt": "agreement", "amt": "amount", "asst": "asset", "avg": "average",
    "bal": "balance", "bk": "booking", "bkg": "booking", "bnk": "bank", "br": "branch", "brch": "branch", "bus": "business",
    "buy": "buy", "ccy": "currency", "cd": "code", "chg": "change", "cls": "class", "cncl": "cancellation",
    "cntrpty": "counterparty", "cntry": "country", "coll": "collateral", "collat": "collateral", "cp": "counterparty",
    "cpn": "coupon", "cpty": "counterparty", "cr": "credit", "ctpy": "counterparty", "ctry": "country", "cur": "currency",
    "curr": "currency", "cust": "custodian", "custdn": "custodian", "dept": "department", "desc": "description",
    "dflt": "default", "dir": "direction", "dom": "domicile", "dt": "date", "dte": "date", "eff": "effective",
    "ent": "entity", "exch": "exchange", "exec": "execution", "exp": "expiry", "ext": "external", "flg": "flag",
    "func": "functional", "fv": "fair value", "fx": "foreign exchange", "gov": "governing", "gtee": "guarantee",
    "guar": "guarantee", "hcut": "haircut", "hc": "haircut", "id": "identifier", "ident": "identifier", "ind": "flag",
    "indic": "flag", "instr": "instrument", "int": "interest", "jur": "jurisdiction", "juris": "jurisdiction",
    "lcl": "local", "le": "entity", "lgl": "legal", "loc": "location", "lvl": "level", "mat": "maturity", "mkt": "market",
    "mgn": "margin", "mrgn": "margin", "mstr": "master", "mtm": "market value", "mv": "market value", "nbr": "number",
    "neg": "negative", "net": "net", "nm": "name", "no": "number", "notl": "notional", "num": "number", "nxt": "next",
    "orig": "original", "own": "ownership", "pct": "percentage", "ph": "phone", "pldg": "pledged", "pmt": "payment",
    "pos": "position", "posn": "position", "prin": "principal", "prnt": "parent", "prod": "product", "pstd": "pledged",
    "px": "price", "qty": "quantity", "rcv": "received", "rcvd": "received", "recd": "received", "ref": "reference",
    "reg": "regulator", "rehyp": "rehypothecation", "sched": "schedule", "schm": "scheme", "sec": "security",
    "seg": "segregated", "setl": "settlement", "settl": "settlement", "snap": "snapshot", "src": "source",
    "stat": "status", "strat": "strategy", "summ": "summary", "sys": "system", "tel": "phone", "trd": "trade",
    "ts": "timestamp", "typ": "type", "ult": "ultimate", "undl": "underlying", "undrlyg": "underlying", "upd": "updated",
    "upi": "upi product", "usd": "usdollar", "val": "value", "xdflt": "cross default", "xref": "reference",
}

# Two-letter and short parts that mean something else next to a given word: (part, other part) -> words.
IN_CONTEXT = {
    ("pos", "mtm"): "positive", ("pos", "mv"): "positive", ("pos", "neg"): "positive",
    ("sec", "settl"): "security",
}

# Phrases in QFC names and descriptions, replaced before the text is split into words. Order matters.
PHRASES = (
    (r"posted / collateral received", "direction pledged received"),
    (r"unique product identifier", "upi product identifier"),
    (r"u\.s\. dollars?|\busd\b", "usdollar"),
    (r"posted by records entity", "pledged"),
    (r"(posted by|received from) counterparty", "received"),
    (r"mark-to-market( value)?|\bmtm\b", "market value"),
    (r"third-party credit enhancement|third-party support|credit enhancement|third-party guarantee/loc|guarantee/loc", "guarantee"),
    (r"cross-default", "cross default"),
    (r"safekeeping agent|tri-party agent", "custodian"),
    (r"legal entity identifier|\blei\b", "lei"),
    (r"data extraction date|as of date", "snapshot date"),
    (r"isin / cusip / sedol|isin, cusip, sedol, internal", "security scheme"),
    (r"\bcsa\b", "agreement"),
)

# Different words for one idea. Both the column's words and the QFC words are reduced to the first of each line.
SYNONYMS = {
    word: group[0]
    for group in (
        ("identifier", "number", "id", "reference", "key"),
        ("code",),
        ("flag", "indicator", "whether", "indicates"),
        ("snapshot", "business", "effective", "asof", "extraction"),
        ("entity", "entities"),
        ("agreement", "agreements", "contract"),
        ("guarantee", "guarantor", "guaranteed", "guaranty"),
        ("custodian", "safekeeping", "depository"),
        ("pledged", "posted", "delivered"),
        ("received",),
        ("termination", "maturity", "expiry", "expiration"),
        ("execution", "executed"),
        ("trade", "deal"),
        ("notional", "principal"),
        ("domicile", "country"),
        ("location", "branch", "held", "place"),
        ("security", "instrument"),
        ("classification", "class", "category", "taxonomy"),
        ("type", "kind"),
        ("haircut", "haircuts"),
        ("rehypothecation", "rehypothecable", "reuse"),
        ("segregated", "segregation"),
        ("percentage", "percent"),
        ("phone", "telephone"),
        ("email", "mail"),
        ("settlement",),
        ("payment", "payments", "cashflow"),
        ("net", "netting"),
        ("affiliate", "affiliated", "affiliates"),
        ("ownership", "owned", "held_pct"),
        ("face", "par"),
        ("level", "hierarchy"),
        ("law", "laws"),
        ("direction",),
        ("name", "title"),
    )
    for word in group
}

# Say what kind of value a column holds. The value checks already cover that, so these count for less.
KIND_WORDS = {"identifier", "code", "flag", "date", "name", "amount", "type", "value", "percentage"}

# Say nothing about what a column holds.
EMPTY_WORDS = {"user", "def", "attr", "attribute", "custom", "field", "col", "column", "misc", "other", "free", "text",
               "spare", "filler", "reserved", "ext", "udf", "at"}
STOP_WORDS = {"a", "an", "and", "any", "applicable", "applied", "as", "available", "by", "e", "eg", "for", "from", "g", "if", "in",
              "is", "it", "its", "must", "no", "not", "of", "on", "or", "s", "than", "that", "the", "this", "to", "under", "with",
              "when", "all", "equal", "exists", "included", "includes", "record", "records", "unique", "internal"}
