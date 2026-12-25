# ruff: noqa: E501
"""Batch bookkeeping for the encrypted export: which batch the other side is known to have, and what every exported row looked like then.

Lifecycle of a batch:  building -> pending (file made, not yet confirmed) -> confirmed (an admin says it was uploaded and checked)
A new export is always built against the last CONFIRMED batch. A batch that was made but never confirmed is superseded by the next
export, so nothing is ever skipped just because a file was created: the next delta repeats it, and applying the same rows twice is harmless.
"""
import json
from decimal import Decimal

from psycopg2.extras import execute_values

CHUNK = 5000
LOCK_ID = 640_064      # one at a time: starting an export, finishing one, confirming one, and the delete


class Superseded(Exception):
    """This batch was overtaken (by another export or by a delete) while it was being made."""


def lock(cur) -> None:
    """Held until the transaction ends, so a delete can never slip in between reading the last confirmed batch and building on it."""
    cur.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))


# ------------------------------------------------------------------ what already left this server (written by the guarded delete)
def moved(cur) -> dict:
    """{table: {"rows", "digest" (int), "sums" {column: Decimal}, "columns" [[name, type]]}} for every table old rows were moved out of."""
    cur.execute("SELECT table_name, row_count, digest, sums, columns FROM vault_moved_total")
    return {r["table_name"]: {"rows": r["row_count"], "digest": int(r["digest"], 16), "sums": {k: Decimal(v) for k, v in r["sums"].items()},
                              "columns": r["columns"]} for r in cur.fetchall()}


def moved_keys(cur) -> dict:
    out: dict = {}
    cur.execute("SELECT table_name, row_key FROM vault_moved_key")
    for r in cur.fetchall():
        out.setdefault(r["table_name"], set()).add(r["row_key"])
    return out


def add_moved(cur, table: str, rows: int, digest: int, sums: dict, columns: list) -> None:
    old = moved(cur).get(table)
    if old:
        rows, digest = rows + old["rows"], (digest + old["digest"]) % (1 << 256)
        sums = {k: sums.get(k, Decimal(0)) + old["sums"].get(k, Decimal(0)) for k in {*sums, *old["sums"]}}
    cur.execute("INSERT INTO vault_moved_total (table_name, row_count, digest, sums, columns) VALUES (%s, %s, %s, %s, %s) ON CONFLICT (table_name) "
                "DO UPDATE SET row_count = EXCLUDED.row_count, digest = EXCLUDED.digest, sums = EXCLUDED.sums, columns = EXCLUDED.columns",
                (table, rows, f"{digest:064x}", json.dumps({k: str(v) for k, v in sums.items()}), json.dumps(columns)))


def photos(cur) -> tuple[bool, set]:
    """(does the other side have every photo it could get, {(table, row key)} of the ones that could not be read or were damaged)."""
    cur.execute("SELECT kind, summary FROM vault_batch WHERE status = 'confirmed' ORDER BY batch_no")
    complete, bad = False, set()
    for b in cur.fetchall():
        s = b["summary"] or {}
        if "photos" in s:
            complete, bad = s["photos"]["complete"], {(t, k) for t, k in s["photos"]["bad"]}
        else:                                      # made before the list existed: only good if nothing was wrong at all
            f = s.get("files")
            clean = f is not None and not (f.get("missing") or f.get("checksum_differs") or f.get("too_large"))
            complete, bad = clean and (b["kind"] == "full" or complete), set()
    return complete, bad


def confirmed(cur) -> dict | None:
    """The last confirmed batch (batch_no, kind, summary) or None."""
    cur.execute("SELECT batch_no, kind, summary FROM vault_batch WHERE status = 'confirmed' ORDER BY batch_no DESC LIMIT 1")
    return cur.fetchone()


def supersede_unconfirmed(cur) -> None:
    """Throw away the fingerprints of batches that were made but never confirmed; the new export covers their changes again."""
    cur.execute("DELETE FROM vault_row_state WHERE batch_no IN (SELECT batch_no FROM vault_batch WHERE status IN ('building', 'pending'))")
    cur.execute("UPDATE vault_batch SET status = 'superseded' WHERE status IN ('building', 'pending')")


def new_batch(cur, kind: str, base_batch: int) -> int:
    cur.execute("INSERT INTO vault_batch (kind, base_batch) VALUES (%s, %s) RETURNING batch_no", (kind, base_batch))
    return cur.fetchone()["batch_no"]


def load_state(cur, batch_no: int) -> dict:
    """{table: {row_key: fingerprint bytes}} as of a confirmed batch."""
    state: dict = {}
    cur.execute("SELECT table_name, row_key, fp FROM vault_row_state WHERE batch_no = %s", (batch_no,))
    for r in cur.fetchall():
        state.setdefault(r["table_name"], {})[r["row_key"]] = bytes(r["fp"])
    return state


def save_state(cur, batch_no: int, state: dict) -> None:
    rows = [(batch_no, t, k, fp) for t, keys in state.items() for k, fp in keys.items()]
    for i in range(0, len(rows), CHUNK):
        execute_values(cur, "INSERT INTO vault_row_state (batch_no, table_name, row_key, fp) VALUES %s", rows[i:i + CHUNK])


def mark_pending(cur, batch_no: int, export_id: str, summary: dict) -> None:
    from psycopg2.extras import Json
    cur.execute("UPDATE vault_batch SET status = 'pending', export_id = %s, summary = %s WHERE batch_no = %s AND status = 'building'",
                (export_id, Json(summary), batch_no))
    if cur.rowcount != 1:
        raise Superseded


def mark_failed(cur, batch_no: int) -> None:
    cur.execute("DELETE FROM vault_row_state WHERE batch_no = %s", (batch_no,))
    cur.execute("UPDATE vault_batch SET status = 'failed' WHERE batch_no = %s AND status <> 'superseded'", (batch_no,))


def confirm(cur, batch_no: int) -> str:
    """'ok', 'unknown' or 'not_pending'. Confirming makes this batch the base of the next delta and drops older fingerprints."""
    lock(cur)
    cur.execute("SELECT status FROM vault_batch WHERE batch_no = %s FOR UPDATE", (batch_no,))
    row = cur.fetchone()
    if not row:
        return "unknown"
    if row["status"] != "pending":
        return "not_pending"
    cur.execute("UPDATE vault_batch SET status = 'confirmed', confirmed_at = now() WHERE batch_no = %s", (batch_no,))
    cur.execute("DELETE FROM vault_row_state WHERE batch_no < %s", (batch_no,))
    return "ok"


def listing(cur) -> list:
    cur.execute("SELECT batch_no, kind, base_batch, status, export_id, created_at, confirmed_at, summary FROM vault_batch ORDER BY batch_no DESC LIMIT 50")
    return cur.fetchall()
