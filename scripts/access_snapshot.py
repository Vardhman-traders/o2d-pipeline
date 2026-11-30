# ruff: noqa: E501
"""Prove that a change did not relax or tighten anyone's access.

    python scripts/access_snapshot.py --out before.json        # take a snapshot (read-only; run it BEFORE the change goes live)
    python scripts/access_snapshot.py --compare before.json    # run it AFTER: prints every difference, exits 1 if there is any

A snapshot holds, for every member: the pages they can open (and whether each is "View only"), the order fields they may edit, and whether
their role may see all orders. It only reads the database named by DATABASE_URL.
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def diff(before: dict, after: dict) -> list[str]:
    out = []
    for name in sorted(set(before) | set(after)):
        if name not in after:
            out.append(f"{name}: member no longer exists")
        elif name not in before:
            out.append(f"{name}: new member")
        elif before[name] != after[name]:
            b, a = before[name], after[name]
            for page in sorted(set(b["pages"]) | set(a["pages"])):
                if b["pages"].get(page) != a["pages"].get(page):
                    out.append(f"{name}: page {page}: {b['pages'].get(page, 'no access')} -> {a['pages'].get(page, 'no access')}")
            if b["order_fields"] != a["order_fields"]:
                out.append(f"{name}: order fields: {sorted(set(b['order_fields']) ^ set(a['order_fields']))} changed")
            if b["sees_all_orders"] != a["sees_all_orders"]:
                out.append(f"{name}: sees all orders: {b['sees_all_orders']} -> {a['sees_all_orders']}")
            if b["role"] != a["role"]:
                out.append(f"{name}: role {b['role']} -> {a['role']}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", help="write a snapshot to this file")
    ap.add_argument("--compare", help="compare the database now with this snapshot")
    a = ap.parse_args()
    if not a.out and not a.compare:
        ap.error("give --out or --compare")
    if not os.environ.get("DATABASE_URL"):
        sys.exit("DATABASE_URL is not set.")
    os.environ.setdefault("JWT_SECRET", "snapshot-" + "x" * 40)
    from app import access, db
    db.init_pool()
    now = access.snapshot_all()
    if a.out:
        Path(a.out).write_text(json.dumps(now, indent=1, sort_keys=True), encoding="utf-8")
        print(f"Saved the access of {len(now)} member(s) to {a.out}")
    if a.compare:
        changes = diff(json.loads(Path(a.compare).read_text(encoding="utf-8")), now)
        if changes:
            print("ACCESS CHANGED:")
            print("\n".join("  " + c for c in changes))
            return 1
        print(f"No difference: all {len(now)} member(s) have exactly the access they had in the snapshot.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
