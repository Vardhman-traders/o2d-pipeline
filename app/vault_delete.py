# ruff: noqa: E501
"""Guarded delete of FINISHED records that were exported (orders, payments, expenses, purchases, VT Decor and their stored photos).

Meant to be repeated: export, upload, check, confirm, delete; then again some weeks later. Every round removes only records that are finished
and untouched for VAULT_KEEP_DAYS (default and minimum 30); app/vault_finished.py says exactly which. The rest stays for the staff.

OFF BY DEFAULT: these routes exist only when the encrypted export is configured AND VAULT_DELETE_ENABLED=1. Nothing happens in one step:

  1. PREVIEW (a "plan"): password + authenticator code. Records exactly which rows would go.
  2. EXECUTE: a plan older than VAULT_DELETE_COOLING_HOURS (default 24) and not older than 7 days, the typed phrase, a tick that
     backups still hold the data, and password + a fresh authenticator code again.

What must hold (checked in the preview and again inside the delete, while the tables are locked):
  - the last export batch was CONFIRMED (an admin said it was uploaded and checked), covered everything and included the photos
  - each row is in that batch exactly as it is now (same keyed fingerprint); a new or edited record simply stays for the next round
  - its photos were exported intact, and nothing that stays here points at it
  - the delete only takes rows the preview listed

The delete is ONE transaction. In it this server also remembers what it needs afterwards (migration 064): totals and checksums so the next
export still adds up with the old records at the other side, money totals so the balances on the screens do not move, and used bill numbers.
If anything is off, or any other row count would change, everything is rolled back. Then the space is reclaimed (VACUUM FULL) and the
stored files are removed. Attendance, salary, logins, settings, tasks and the customer and reference lists are never touched.
Database backups and storage versioning keep the old data until they expire: that is outside this app and is stated in the preview.
"""
import json
import logging
import os
import secrets
import time
from datetime import timedelta
from decimal import Decimal

import psycopg2
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from psycopg2 import sql
from psycopg2.extras import Json, RealDictCursor
from pydantic import BaseModel, ConfigDict, Field

from . import db, doc_numbers, payments, vault_export, vault_finished, vault_sync
from .admin import ADMIN, audit

log = logging.getLogger("vault_delete")

PHRASE = "DELETE FINISHED RECORDS"
PLAN_MAX_AGE = timedelta(days=7)
SCOPE_GROUPS = list(vault_export.SELECTABLE_GROUPS)
# Tables that legitimately change during a delete (bookkeeping and the audit trail); every OTHER table outside the scope must not.
BOOKKEEPING = {"admin_audit_log", "vault_batch", "vault_row_state", "vault_delete_plan", "vault_delete_files", "vault_delete_row",
               "vault_moved_total", "vault_moved_key", "vault_moved_money", "vault_moved_expense", "vault_moved_decor", "vault_moved_bill", "vault_moved_ref"}
PAGE_DIR = os.path.dirname(__file__)


def scope_tables() -> list:
    """The tables rows may be deleted from. Always a subset of what the export covers (a test enforces it)."""
    names = [t for g in SCOPE_GROUPS for t in vault_export.GROUPS[g] if t != "v_orders_archive" and t not in vault_finished.NEVER]   # the view is derived data
    return names + ["file_attachment"]                                                            # only its challan / purchase / decor rows


def enabled() -> bool:
    return vault_export._env("VAULT_DELETE_ENABLED") == "1" and vault_export.enabled()


def cooling_hours() -> float:
    try:
        return max(0.0, float(vault_export._env("VAULT_DELETE_COOLING_HOURS") or 24))
    except ValueError:
        return 24.0


def _count(cur, table: str) -> int:
    cur.execute(sql.SQL("SELECT count(*) AS n FROM {}").format(sql.Identifier(table)))
    return cur.fetchone()["n"]


def _pk(cur, table: str) -> str:
    cur.execute("SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey) "
                "WHERE i.indrelid = %s::regclass AND i.indisprimary", (table,))
    cols = [r["attname"] for r in cur.fetchall()]
    if len(cols) != 1:
        raise RuntimeError(f"{table}: needs a primary key of one column")
    return cols[0]


def _links(cur) -> list:
    """Every foreign key: child, child_col, parent, parent_col, ncols."""
    cur.execute("""SELECT c.conrelid::regclass::text AS child, c.confrelid::regclass::text AS parent, cardinality(c.conkey) AS ncols,
                          (SELECT attname FROM pg_attribute WHERE attrelid = c.conrelid AND attnum = c.conkey[1]) AS child_col,
                          (SELECT attname FROM pg_attribute WHERE attrelid = c.confrelid AND attnum = c.confkey[1]) AS parent_col
                   FROM pg_constraint c WHERE c.contype = 'f'""")
    return cur.fetchall()


def _ids(row_keys) -> list:
    return sorted(vault_finished.key_of(k) for k in row_keys)


def delete_order(cur) -> list:
    """Children before parents, from the real foreign keys among the scope tables."""
    scope = set(scope_tables())
    cur.execute("SELECT conrelid::regclass::text AS child, confrelid::regclass::text AS parent FROM pg_constraint WHERE contype = 'f'")
    below: dict = {t: set() for t in scope}
    for r in cur.fetchall():
        if r["child"] in scope and r["parent"] in scope and r["child"] != r["parent"]:
            below[r["parent"]].add(r["child"])
    order, remaining = [], set(scope)
    while remaining:
        ready = sorted(t for t in remaining if not (below[t] & remaining))
        if not ready:
            raise RuntimeError("the tables to delete reference each other in a circle")
        order += ready
        remaining -= set(ready)
    return order


def held(cur, leave: dict) -> set:
    """{(table, row key)} of rows chosen to leave that a row which STAYS points at (for example an attendance record using a decor photo)."""
    scope, found = set(scope_tables()), set()
    for r in _links(cur):
        if r["parent"] not in scope or not leave.get(r["parent"]):
            continue
        if r["ncols"] != 1 or r["parent_col"] != _pk(cur, r["parent"]):
            raise RuntimeError(f"{r['child']} points at {r['parent']} in a way this delete does not support")
        going = leave.get(r["child"], set()) if r["child"] in scope else set()
        child_key = sql.Identifier(_pk(cur, r["child"])) if going else sql.SQL("NULL")
        cur.execute(sql.SQL("SELECT {} AS parent, {} AS child FROM {} WHERE {} = ANY(%s)").format(
            sql.Identifier(r["child_col"]), child_key, sql.Identifier(r["child"]), sql.Identifier(r["child_col"])), (_ids(leave[r["parent"]]),))
        found |= {(r["parent"], vault_finished.rk(x["parent"])) for x in cur.fetchall() if x["child"] is None or vault_finished.rk(x["child"]) not in going}
    return found


def other_counts(cur) -> dict:
    scope = set(scope_tables())
    cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY 1")
    out = {}
    for r in cur.fetchall():
        t = r["table_name"]
        if t not in scope and t not in BOOKKEEPING:
            cur.execute(sql.SQL("SELECT count(*) AS n FROM {}").format(sql.Identifier(t)))
            out[t] = cur.fetchone()["n"]
    return out


def _rows(conn, groups, moved: dict, only=None):
    """Every exported row as it is right now, read in the SAME way the export reads it: (table, columns, row key, values, raw row)."""
    for table, columns in vault_export.tables_for(groups).items():
        if only is not None and table not in only:
            continue
        with conn.cursor() as cur:
            cols = vault_export.layout(cur, table, columns, moved)
            names = [c for c, _, _ in cols]
            key_idx = [names.index(c) for c in vault_export.key_columns(cur, table, names)]
            query, params = vault_export.rows_query(cur, table, cols, groups)
        with conn.cursor(name="vdel_" + secrets.token_hex(4)) as stream:
            stream.itersize = 1000
            stream.execute(query, params)
            for row in stream:
                vals = tuple(vault_export.to_sqlite(v) for v in row)
                yield table, cols, vault_export.row_key_text(vals[i] for i in key_idx), vals, row


def current_fingerprints(conn, groups, key: bytes, moved: dict) -> tuple[dict, dict]:
    """({table: {row key: fingerprint}}, {table: [column names]}) right now."""
    fps: dict = {t: {} for t in vault_export.tables_for(groups)}
    columns: dict = {}
    for table, cols, rk, vals, _ in _rows(conn, groups, moved):
        fps[table][rk] = vault_export.fingerprint(key, table, vals)
        columns.setdefault(table, [c for c, _, _ in cols])
    return fps, columns


def object_keys(cur, leave: dict) -> list:
    """The stored files of the rows that leave, except a file that a row which stays also uses."""
    going, staying = set(), set()
    for t in ("order_attachments", "file_attachment"):
        cur.execute(sql.SQL("SELECT {} AS k, object_key FROM {} WHERE object_key IS NOT NULL").format(sql.Identifier(_pk(cur, t)), sql.Identifier(t)))
        for r in cur.fetchall():
            (going if vault_finished.rk(r["k"]) in leave.get(t, ()) else staying).add(r["object_key"])
    return sorted(going - staying)


def evaluate(conn, want_files: bool, allowed: set | None = None) -> dict:
    """Everything the preview shows and the delete re-checks. `blockers` must be empty to proceed. allowed: the rows a preview listed."""
    from . import attachments
    key = vault_export._env("VAULT_FINGERPRINT_KEY").encode()
    out: dict = {"blockers": [], "warnings": [], "leave": {}, "tally": {}, "confirmed_batch": None}
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        base = vault_sync.confirmed(cur)
        complete, bad = vault_sync.photos(cur)
        cur.execute("SELECT max(batch_no) AS n FROM vault_batch WHERE status = 'pending'")
        waiting = cur.fetchone()["n"]
        if not base:
            out["blockers"].append("No export batch has been confirmed yet. Export, upload, validate, then confirm the batch first.")
        else:
            out["confirmed_batch"] = base["batch_no"]
            summary = base["summary"] or {}
            groups = sorted(summary.get("groups", []))
            if groups != sorted(SCOPE_GROUPS):
                out["blockers"].append(f"The confirmed batch covered {groups}; the delete needs a confirmed export of all of {sorted(SCOPE_GROUPS)}.")
            elif "columns" not in summary:
                out["blockers"].append("The confirmed batch was made before this version. Make one more export, upload, validate and confirm it.")
            elif not complete:
                out["blockers"].append("The photos and documents were not all part of the confirmed export. Make a full fresh export with photos, upload, validate and confirm it.")
            elif waiting and waiting > base["batch_no"]:
                out["blockers"].append(f"Batch {waiting} was exported but not confirmed yet. Upload and validate it, then confirm it.")
        if not out["blockers"]:
            moved = vault_sync.moved(cur)
            now, columns = current_fingerprints(conn, SCOPE_GROUPS, key, moved)
            exported = vault_sync.load_state(cur, base["batch_no"])
            for t in columns:                       # after an update of this app: the other side must first get the new columns
                if columns[t] != summary["columns"].get(t):
                    exported[t] = {}
            every = vault_finished.units(cur)
            while True:
                out["leave"], out["tally"] = vault_finished.choose(every, now, exported, bad, allowed)
                stuck = held(cur, out["leave"])
                if not stuck:
                    break
                for u in every:
                    if u.rows & stuck:
                        u.stay("something that stays here still points at it")
            if not out["leave"]:
                out["blockers"].append("There is nothing to delete: no finished record is old enough and safely exported yet.")
        out["counts"] = {t: len(out["leave"].get(t, ())) for t in scope_tables()}
        out["staying"] = {t: _count(cur, t) - out["counts"][t] for t in scope_tables()}
        files = object_keys(cur, out["leave"])
        out["files_total"] = len(files)
        out["files"] = files if want_files else []
        out["delete_files"] = want_files and bool(files)
        if out["delete_files"] and not attachments.configured():
            out["warnings"].append("Photo storage is not configured on this server, so the stored files cannot be deleted from here; only the database rows go.")
            out["delete_files"], out["files"] = False, []
        out["other_tables"] = other_counts(cur)
    return out


# ------------------------------------------------------------------ what this server keeps in mind about the rows that leave
def remember(conn, cur, leave: dict, batch_no: int) -> None:
    """Runs just before the delete, in the same transaction (see migration 064)."""
    moved = vault_sync.moved(cur)
    totals: dict = {}
    for table, cols, rk, vals, raw in _rows(conn, SCOPE_GROUPS, moved, only=set(leave)):
        if rk not in leave[table]:
            continue
        t = totals.setdefault(table, {"rows": 0, "digest": 0, "sums": {c: Decimal(0) for c, k, _ in cols if k == "numeric"}, "columns": [[c, k] for c, k, _ in cols]})
        t["rows"] += 1
        t["digest"] = (t["digest"] + vault_export.row_digest(vault_export.trimmed(vals))) % vault_export.MOD
        for (c, k, _), v in zip(cols, raw, strict=True):
            if k == "numeric" and v is not None:
                t["sums"][c] += v
    for table, keys in leave.items():
        t = totals[table]
        if t["rows"] != len(keys):
            raise _Refused(f"{table}: {t['rows']} rows were found but {len(keys)} were chosen")
        vault_sync.add_moved(cur, table, t["rows"], t["digest"], t["sums"], t["columns"])
        cur.execute("INSERT INTO vault_moved_key (table_name, row_key) SELECT %s, unnest(%s::text[])", (table, sorted(keys)))
        cur.execute("DELETE FROM vault_row_state WHERE batch_no = %s AND table_name = %s AND row_key = ANY(%s)", (batch_no, table, sorted(keys)))
        if cur.rowcount != len(keys):
            raise _Refused(f"{table}: the record of the confirmed export does not match")
    _remember_money(cur, _ids(leave.get("fact_payment_txn", ())), _ids(leave.get("fact_expense_entry", ())))
    _remember_decor(cur, _ids(leave.get("fact_decor_payment", ())), _ids(leave.get("fact_decor_expense", ())))
    _remember_bills(cur, _ids(leave.get("fact_orders", ())))
    _remember_names(cur, leave)


def _remember_money(cur, txns: list, expenses: list) -> None:
    """What these entries add to the balances (the same sums as app/payments.py, app/module_admin.py and app/expenses.py)."""
    sign = "CASE WHEN tt.direction = 'in' THEN 1 ELSE -1 END"
    cur.execute(f"""
        INSERT INTO vault_moved_money AS m (company_key, up_to, entries, cash, bank_typed, bank_all, received, paid, cash_sales, bank_sales)
        SELECT t.company_key, max(d.full_date), count(*),
               COALESCE(SUM(CASE WHEN m.is_cash THEN {sign} * t.amount END), 0),
               COALESCE(SUM(CASE WHEN NOT m.is_cash AND NOT from_o2d AND NOT from_decor THEN {sign} * t.amount END), 0),
               COALESCE(SUM(CASE WHEN NOT m.is_cash AND tt.affects_bank THEN {sign} * t.amount END), 0),
               COALESCE(SUM(CASE WHEN tt.counts_as_received AND m.is_cash AND NOT from_o2d THEN t.amount END), 0),
               COALESCE(SUM(CASE WHEN tt.counts_as_paid AND m.is_cash AND NOT from_o2d THEN t.amount END), 0),
               COALESCE(SUM(CASE WHEN from_o2d AND m.is_cash THEN tt.sales_effect * t.amount END), 0),
               COALESCE(SUM(CASE WHEN from_o2d AND NOT m.is_cash THEN tt.sales_effect * t.amount END), 0)
        FROM (SELECT t.*, {payments.FROM_O2D} AS from_o2d, {payments.FROM_DECOR} AS from_decor FROM fact_payment_txn t WHERE t.txn_key = ANY(%s)) t
        JOIN dim_date d ON d.date_key = t.txn_date_key JOIN dim_txn_type tt ON tt.txn_type_key = t.txn_type_key
        JOIN dim_payment_mode m ON m.mode_key = t.mode_key
        WHERE t.status = 'Approved' GROUP BY t.company_key
        ON CONFLICT (company_key) DO UPDATE SET up_to = GREATEST(m.up_to, EXCLUDED.up_to), entries = m.entries + EXCLUDED.entries,
            cash = m.cash + EXCLUDED.cash, bank_typed = m.bank_typed + EXCLUDED.bank_typed, bank_all = m.bank_all + EXCLUDED.bank_all,
            received = m.received + EXCLUDED.received, paid = m.paid + EXCLUDED.paid, cash_sales = m.cash_sales + EXCLUDED.cash_sales,
            bank_sales = m.bank_sales + EXCLUDED.bank_sales""", (txns,))   # nosec B608 - constant text only
    cur.execute("""
        INSERT INTO vault_moved_expense AS m (account_key, topups, spent)
        SELECT account_key, COALESCE(SUM(amount) FILTER (WHERE kind = 'Topup'), 0), COALESCE(SUM(amount) FILTER (WHERE kind = 'Expense'), 0)
        FROM fact_expense_entry WHERE entry_key = ANY(%s) AND voided_at IS NULL GROUP BY account_key
        ON CONFLICT (account_key) DO UPDATE SET topups = m.topups + EXCLUDED.topups, spent = m.spent + EXCLUDED.spent""", (expenses,))


def _remember_decor(cur, pays: list, expenses: list) -> None:
    clients: dict = {}

    def of(client):
        return clients.setdefault(client, {"paid": Decimal(0), "spent": Decimal(0), "stages": {}, "months": {}})
    cur.execute("SELECT p.client_key, p.amount, COALESCE(s.stage_name, p.stage_text, '') AS stage, to_char(p.pay_date, 'YYYY-MM') AS month "
                "FROM fact_decor_payment p LEFT JOIN dim_decor_stage s ON s.stage_key = p.stage_key WHERE p.payment_key = ANY(%s)", (pays,))
    for r in cur.fetchall():
        c = of(r["client_key"])
        c["paid"] += r["amount"]
        for part, name in (("stages", r["stage"]), ("months", r["month"])):
            c[part][name] = c[part].get(name, Decimal(0)) + r["amount"]
    cur.execute("SELECT client_key, sum(amount) AS amount FROM fact_decor_expense WHERE expense_key = ANY(%s) GROUP BY client_key", (expenses,))
    for r in cur.fetchall():
        of(r["client_key"])["spent"] += r["amount"]
    for client, c in clients.items():
        cur.execute("SELECT stages, months FROM vault_moved_decor WHERE client_key = %s", (client,))
        old = cur.fetchone()
        for part in ("stages", "months"):
            for name, amount in (old[part] if old else {}).items():
                c[part][name] = c[part].get(name, Decimal(0)) + Decimal(amount)
        cur.execute("INSERT INTO vault_moved_decor AS m (client_key, paid, spent, stages, months) VALUES (%s, %s, %s, %s, %s) ON CONFLICT (client_key) "
                    "DO UPDATE SET paid = m.paid + EXCLUDED.paid, spent = m.spent + EXCLUDED.spent, stages = EXCLUDED.stages, months = EXCLUDED.months",
                    (client, c["paid"], c["spent"], *(json.dumps({k: str(v) for k, v in c[p].items()}) for p in ("stages", "months"))))


def _remember_bills(cur, orders: list) -> None:
    cur.execute("SELECT o.sl_no, o.dc_inv_no, o.bill_series AS chosen, st.bill_series, d.full_date FROM fact_orders o "
                "JOIN dim_date d ON d.date_key = o.order_received_date_key JOIN dim_submission_type st ON st.submission_type_key = o.submission_type_key "
                "WHERE o.order_key = ANY(%s) AND st.bill_series IS NOT NULL", (orders,))
    for r in cur.fetchall():
        for doc_type in doc_numbers.series_in(r["bill_series"]):
            n = doc_numbers.number_in(doc_type, r["bill_series"], r["dc_inv_no"], r["chosen"])
            if n is not None and n < 1 << 63:
                cur.execute("INSERT INTO vault_moved_bill (doc_type, order_date, doc_no, sl_no) VALUES (%s, %s, %s, %s)", (doc_type, r["full_date"], n, r["sl_no"]))


def _remember_names(cur, leave: dict) -> None:
    """Which customers, people, modes ... the leaving rows name, so the other side can keep those names even if they are deleted here."""
    scope, lists = set(scope_tables()), set(vault_export.GROUPS["reference"]) - {"file_attachment", "dim_date"}
    for r in _links(cur):
        if r["child"] in scope and r["parent"] in lists and leave.get(r["child"]):
            cur.execute(sql.SQL("INSERT INTO vault_moved_ref (table_name, row_key) SELECT DISTINCT %s, {c}::text FROM {t} WHERE {k} = ANY(%s) AND {c} IS NOT NULL "
                                "ON CONFLICT DO NOTHING").format(c=sql.Identifier(r["child_col"]), t=sql.Identifier(r["child"]), k=sql.Identifier(_pk(cur, r["child"]))),
                        (r["parent"], _ids(leave[r["child"]])))


# ------------------------------------------------------------------ routes
router = APIRouter(prefix="/admin/vault/delete", tags=["vault-delete"])


class PlanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(max_length=200)
    totp: str = Field(max_length=12)
    delete_files: bool = True


class ExecuteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(max_length=200)
    totp: str = Field(max_length=12)
    plan_id: str = Field(max_length=60)
    phrase: str = Field(max_length=100)
    backups_understood: bool = False


class RetryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(max_length=200)
    totp: str = Field(max_length=12)
    plan_id: str = Field(max_length=60)


def _gate(request: Request, admin: dict, body) -> None:
    vault_export._gate(request, admin, vault_export.GateIn(password=body.password, totp=body.totp))


def _json(data, status: int = 200):
    resp = JSONResponse(data, status_code=status)
    return vault_export._no_store(resp)


def _asset(name: str, media: str):
    with open(os.path.join(PAGE_DIR, name), "rb") as f:
        return vault_export._no_store(Response(f.read(), media_type=media))


@router.get("/page", response_class=HTMLResponse)
def page():
    """Only the form (a typed address cannot carry a login header). It holds no data; every action behind it is gated."""
    with open(os.path.join(PAGE_DIR, "vault_delete_page.html"), encoding="utf-8") as f:
        return vault_export._no_store(HTMLResponse(f.read()))


@router.get("/page.js")
def page_script():
    return _asset("vault_delete_page.js", "text/javascript")


@router.get("/page.css")
def page_style():
    return _asset("vault_export_page.css", "text/css")


@router.get("/status")
def status(admin=Depends(ADMIN)):
    with db.cursor() as cur:
        cur.execute("SELECT plan_id, created_at, created_by, status, confirmed_batch, executed_at FROM vault_delete_plan ORDER BY created_at DESC LIMIT 10")
        plans = [{**r, "created_at": r["created_at"].isoformat(), "executed_at": r["executed_at"].isoformat() if r["executed_at"] else None}
                 for r in cur.fetchall()]
    return _json({"cooling_hours": cooling_hours(), "phrase_required": PHRASE, "plans": plans})


@router.post("/plan")
def make_plan(request: Request, body: PlanIn, admin=Depends(ADMIN)):
    """Preview: nothing is deleted. Records what WOULD be deleted and why it may be blocked."""
    _gate(request, admin, body)
    conn = psycopg2.connect(os.environ["DATABASE_URL"], connect_timeout=15)
    try:
        conn.set_session(isolation_level="REPEATABLE READ", readonly=True)
        ev = evaluate(conn, body.delete_files)
    finally:
        conn.close()
    plan_id = secrets.token_urlsafe(18)
    with db.cursor() as cur:
        cur.execute("DELETE FROM vault_delete_row WHERE plan_id IN (SELECT plan_id FROM vault_delete_plan WHERE status <> 'planned' OR created_at < now() - interval '8 days')")
        cur.execute("INSERT INTO vault_delete_plan (plan_id, created_by, status, confirmed_batch, counts, files_total, delete_files, blockers) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    (plan_id, admin["username"], "blocked" if ev["blockers"] else "planned", ev["confirmed_batch"],
                     Json(ev["counts"]), ev["files_total"], ev["delete_files"], Json(ev["blockers"])))
        for t, keys in ev["leave"].items():
            cur.execute("INSERT INTO vault_delete_row (plan_id, table_name, row_key) SELECT %s, %s, unnest(%s::text[])", (plan_id, t, sorted(keys)))
        audit(cur, admin, "vault_delete_plan", plan_id, {"blocked": bool(ev["blockers"]), "counts": ev["counts"], "files": ev["files_total"]})
        cur.execute("SELECT now() + (%s * interval '1 hour') AS t", (cooling_hours(),))
        earliest = cur.fetchone()["t"]
    return _json({"plan_id": plan_id, "can_execute": not ev["blockers"], "blockers": ev["blockers"], "warnings": ev["warnings"],
                  "confirmed_batch": ev["confirmed_batch"], "will_delete": ev["counts"], "will_stay": ev["staying"], "records": ev["tally"],
                  "keep_days": vault_finished.keep_days(), "stored_files": ev["files_total"],
                  "delete_stored_files": ev["delete_files"], "will_not_touch": ev["other_tables"],
                  "earliest_execute_at": earliest.isoformat(), "phrase_required": PHRASE,
                  "after_it": ["Backups of the database and any storage versioning keep the old data until they expire: purge them too for a complete removal.",
                               "Balances, client totals and used bill numbers stay right on this server. Lists, searches, charts and date filters here no longer include the deleted records: look those up in the Vault."]})


def _fail(plan_id: str, error: str) -> None:
    try:
        with db.cursor() as cur:
            cur.execute("UPDATE vault_delete_plan SET status = 'failed', result = %s WHERE plan_id = %s AND status = 'planned'",
                        (Json({"error": error}), plan_id))
    except Exception:
        log.exception("could not record the failure of plan %s", plan_id)


@router.post("/execute")
def execute(request: Request, body: ExecuteIn, admin=Depends(ADMIN)):
    _gate(request, admin, body)
    if body.phrase != PHRASE:
        raise HTTPException(422, "The confirmation phrase does not match.")
    if not body.backups_understood:
        raise HTTPException(422, "Tick that you understand backups still hold the data.")
    with db.cursor() as cur:
        cur.execute("SELECT *, now() - created_at AS age FROM vault_delete_plan WHERE plan_id = %s", (body.plan_id,))
        plan = cur.fetchone()
        cur.execute("SELECT table_name, row_key FROM vault_delete_row WHERE plan_id = %s", (body.plan_id,))
        listed = {(r["table_name"], r["row_key"]) for r in cur.fetchall()}
    if not plan:
        raise HTTPException(404, "No such preview. Make a new one.")
    if plan["status"] != "planned":
        raise HTTPException(409, f"This preview cannot be used (it is {plan['status']}). Make a new one.")
    if plan["age"] > PLAN_MAX_AGE:
        raise HTTPException(409, "This preview is too old. Make a new one.")
    if plan["age"] < timedelta(hours=cooling_hours()):
        wait = timedelta(hours=cooling_hours()) - plan["age"]
        raise HTTPException(409, f"Cooling-off: this preview can be used in {int(wait.total_seconds() // 60) + 1} minute(s).")

    started = time.time()
    order = []
    deleted: dict = {}
    keys: list = []
    conn = psycopg2.connect(os.environ["DATABASE_URL"], connect_timeout=15)
    try:
        conn.autocommit = False
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SET LOCAL lock_timeout = '20s'")
            vault_sync.lock(cur)
            order = delete_order(cur)
            for t in order:     # stop all writes to these tables for the few seconds the check and the delete take
                cur.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(sql.Identifier(t)))
            before_other, before = other_counts(cur), {t: _count(cur, t) for t in scope_tables()}
            ev = evaluate(conn, plan["delete_files"], listed)
            if ev["blockers"]:
                raise _Refused("Conditions no longer hold: " + " ".join(ev["blockers"]))
            vault_sync.supersede_unconfirmed(cur)          # an export being made right now would be built on rows that are about to go
            leave, keys = ev["leave"], ev["files"]
            for k in keys:
                cur.execute("INSERT INTO vault_delete_files (plan_id, object_key) VALUES (%s, %s)", (plan["plan_id"], k))
            remember(conn, cur, leave, ev["confirmed_batch"])
            for t in order:
                going = _ids(leave.get(t, ()))
                if going:
                    cur.execute(sql.SQL("DELETE FROM {} WHERE {} = ANY(%s)").format(sql.Identifier(t), sql.Identifier(_pk(cur, t))), (going,))
                    if cur.rowcount != len(going):
                        raise _Refused(f"{t}: deleted {cur.rowcount} rows but {len(going)} were chosen")
                deleted[t] = len(going)
            for t in scope_tables():
                if _count(cur, t) != before[t] - deleted[t]:
                    raise _Refused(f"Safety stop: more rows of {t} would have gone than were chosen")
            for t, n in other_counts(cur).items():
                if before_other.get(t) != n:
                    raise _Refused(f"Safety stop: {t} would have changed from {before_other.get(t)} to {n} rows")
            cur.execute("UPDATE vault_delete_plan SET status = 'executed', executed_at = now(), result = %s WHERE plan_id = %s",
                        (Json({"deleted": deleted, "files_queued": len(keys)}), plan["plan_id"]))
            audit(cur, admin, "vault_delete_executed", plan["plan_id"], {"deleted": deleted, "files_queued": len(keys), "confirmed_batch": plan["confirmed_batch"]})
        conn.commit()
    except _Refused as e:
        conn.rollback()
        _fail(plan["plan_id"], str(e))          # a preview that no longer matches reality is never reusable
        raise HTTPException(409, str(e))
    except Exception as e:
        conn.rollback()
        log.exception("vault delete failed and was rolled back")
        _fail(plan["plan_id"], type(e).__name__)
        raise HTTPException(500, "The delete failed and was rolled back: nothing was deleted.")
    finally:
        conn.close()

    result: dict = {"deleted": deleted, "rows_total": sum(deleted.values()), "stored_files": file_cleanup(plan["plan_id"], admin), "space": reclaim([t for t in order if deleted[t]])}
    result["seconds"] = round(time.time() - started, 1)
    return _json(result)


class _Refused(Exception):
    pass


def reclaim(tables) -> dict:
    """VACUUM FULL cannot run inside a transaction, so it follows the commit. Returns table sizes now (bytes)."""
    conn = psycopg2.connect(os.environ["DATABASE_URL"], connect_timeout=15)
    out: dict = {}
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            for t in tables:
                cur.execute(sql.SQL("VACUUM (FULL) {}").format(sql.Identifier(t)))
            cur.execute("SELECT sum(pg_total_relation_size(c)) FROM unnest(%s::regclass[]) c", (list(tables),))
            out["scope_tables_bytes_after"] = int((cur.fetchone() or (0,))[0] or 0)
    except Exception:
        log.exception("could not reclaim space; the delete itself is complete")
        out["note"] = "The delete is complete, but reclaiming the disk space failed; run it again later."
    finally:
        conn.close()
    return out


def file_cleanup(plan_id: str, admin: dict) -> dict:
    """Remove the stored photo/document files listed for this plan. Failures stay 'pending' so they can be retried."""
    from . import attachments
    with db.cursor() as cur:
        cur.execute("SELECT object_key FROM vault_delete_files WHERE plan_id = %s AND status <> 'deleted' ORDER BY object_key", (plan_id,))
        todo = [r["object_key"] for r in cur.fetchall()]
    if not todo:
        return {"deleted": 0, "failed": 0}
    done = failed = 0
    if not attachments.configured():
        return {"deleted": 0, "failed": len(todo), "note": "photo storage is not configured here; retry from a server that has it"}
    for i in range(0, len(todo), 1000):
        chunk = todo[i:i + 1000]
        try:
            resp = attachments.storage().delete_objects(Bucket=attachments._bucket(), Delete={"Objects": [{"Key": k} for k in chunk], "Quiet": False})
            bad = {e["Key"] for e in resp.get("Errors", [])}
        except Exception:
            log.exception("could not delete a batch of stored files")
            bad = set(chunk)
        good = [k for k in chunk if k not in bad]
        done += len(good)
        failed += len(bad)
        with db.cursor() as cur:
            if good:
                cur.execute("UPDATE vault_delete_files SET status = 'deleted' WHERE plan_id = %s AND object_key = ANY(%s)", (plan_id, good))
            if bad:
                cur.execute("UPDATE vault_delete_files SET status = 'failed' WHERE plan_id = %s AND object_key = ANY(%s)", (plan_id, sorted(bad)))
    with db.cursor() as cur:
        audit(cur, admin, "vault_delete_files", plan_id, {"deleted": done, "failed": failed})
    return {"deleted": done, "failed": failed}


@router.post("/retry-files")
def retry_files(request: Request, body: RetryIn, admin=Depends(ADMIN)):
    _gate(request, admin, body)
    with db.cursor() as cur:
        cur.execute("SELECT status FROM vault_delete_plan WHERE plan_id = %s", (body.plan_id,))
        row = cur.fetchone()
    if not row or row["status"] != "executed":
        raise HTTPException(404, "No executed delete with that id.")
    return _json(file_cleanup(body.plan_id, admin))

