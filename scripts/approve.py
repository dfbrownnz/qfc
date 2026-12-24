"""Review proposals and decide on them. For a person, at a terminal.

  python scripts/approve.py list [--status PROPOSED] [--table TRDX_POSN]
  python scripts/approve.py show 12                        everything about one proposal, with its history
  python scripts/approve.py approve 12 13 [--note "..."]
  python scripts/approve.py reject 12 --note "why"
  python scripts/approve.py needs-info 12 --note "what is missing"
  python scripts/approve.py approve-safe                   approve every proposal with nothing to check

This is the only way to approve a mapping. No MCP tool does it, and the MCP server's connection to the store cannot.
Decisions ask you to type "yes", and are refused when there is no terminal, so that a script or an agent
cannot run them by accident.

Uses the standard library only.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from mapping_store import DEFAULT_STORE, STATUSES, MappingStore

VERBS = {"approve": "APPROVED", "reject": "REJECTED", "needs-info": "NEEDS_INFO"}


def line(p: dict) -> str:
    target = f"{p['qfc_field_id']} {p['qfc_field_name']}" if p["qfc_field_id"] else "no match"
    checks = f"  check: {'; '.join(p['needs_review'])}" if p["needs_review"] and p["status"] == "PROPOSED" else ""
    return f"{p['proposal_id']:>4}  {p['status']:<10} {p['source_table']}.{p['source_column']} -> {target}  ({p['confidence']:.2f}){checks}"


def show(store: MappingStore, p: dict) -> None:
    print(line(p))
    for label, value in (
        ("System", p["system_name"]), ("Role", p["role"]), ("Transform", p["transform_kind"]), ("CDE tier", p["cde_tier"]),
        ("Also supplies", ", ".join(a["qfc_field_id"] for a in p["also_supplies"])),
        ("Words matched", ", ".join(p["evidence"]["words_matched"])), ("Values", "; ".join(p["evidence"]["values"])),
        ("Runners-up", ", ".join(f"{r['qfc_field_id']} ({r['score']:.2f})" for r in p["evidence"]["runners_up"])),
    ):
        if value:
            print(f"      {label}: {value}")
    print("      History:")
    for h in store.history(p["source_table"], p["source_column"]):
        decided = f", {h['status']} by {h['decided_by']} {h['decided_at']} {h['note']}" if h["status"] else ""
        print(f"        {h['proposal_id']}: {h['qfc_field_id'] or 'no match'} proposed by {h['proposed_by']} {h['proposed_at']}{decided}")


def confirm(question: str) -> bool:
    if not sys.stdin.isatty():
        raise SystemExit("Refused: decisions need a person at a terminal.")
    return input(f"{question} Type yes to go ahead: ").strip().lower() == "yes"


def decide(store: MappingStore, proposals: list[dict], status: str, who: str, note: str) -> int:
    for p in proposals:
        print(line(p))
    if not proposals:
        print("Nothing to decide.")
        return 0
    if not confirm(f"Mark {len(proposals)} proposal(s) {status} as {who}?"):
        print("Nothing changed.")
        return 1
    for p in proposals:
        store.decide(p["proposal_id"], status, who, note)
    print(f"{len(proposals)} marked {status}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE)
    sub = parser.add_subparsers(dest="command", required=True)
    p_list = sub.add_parser("list", help="list the current proposals")
    p_list.add_argument("--status", choices=STATUSES)
    p_list.add_argument("--table")
    sub.add_parser("show", help="show one proposal in full").add_argument("id", type=int)
    for verb in VERBS:
        p = sub.add_parser(verb)
        p.add_argument("id", type=int, nargs="+")
        p.add_argument("--note", default="", required=verb != "approve")
    sub.add_parser("approve-safe", help="approve every proposal with nothing to check").set_defaults(note="approve-safe")
    args = parser.parse_args(argv)

    if not args.store.exists():
        print(f"There are no proposals yet ({args.store} does not exist).")
        return 0
    store = MappingStore.for_person(args.store)
    try:
        if args.command == "list":
            found = store.current(args.status, args.table)
            print("\n".join(map(line, found)) or "No proposals.")
            return 0
        if args.command == "approve-safe":
            safe = [p for p in store.current("PROPOSED") if p["auto_approvable"]]
            return decide(store, safe, "APPROVED", getpass.getuser(), args.note)
        ids = [args.id] if args.command == "show" else list(dict.fromkeys(args.id))
        found = {i: store.proposal(i) for i in ids}
        missing = [str(i) for i, p in found.items() if p is None]
        if missing:
            print(f"No current proposal with id {', '.join(missing)}. A newer proposal may have replaced it.")
            return 1
        if args.command == "show":
            show(store, found[args.id])
            return 0
        status = VERBS[args.command]
        already = [str(i) for i, p in found.items() if p["status"] == status]
        if already:
            print(f"Already {status}: {', '.join(already)}")
            return 1
        return decide(store, list(found.values()), status, getpass.getuser(), args.note)
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
