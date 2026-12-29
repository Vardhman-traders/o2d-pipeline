# ruff: noqa: E501
"""Which records are FINISHED and may leave this server after an export (used by the guarded delete, app/vault_delete.py),
and which records are COMPLETED and may go into an export at all (app/vault_export.py): the same units and the same reasons to wait, without the
age - see Completed.

A record leaves only as part of its whole "unit", all of it or none of it:
  order      a Closed or Cancelled order + its history, photos, reminders, cashier push AND the Payments entries that push created
  client     a Completed VT Decor client's payments, expenses, items, photos, revisions, quotations + their Payments entries (the client stays)
  payment    a typed Payments entry that was Approved or Rejected
  expense, purchase (complete ones), challan photo, daily report, decided quotation without a client

and only when, for every row of the unit:
  - nothing happened to it for `keep_days` days
  - it is in the confirmed export exactly as it is now (same keyed fingerprint)
  - its photos were exported intact

Always kept: staff extra-work points (the scoreboard adds them up), voided bill numbers, VT Decor fixed expenses, and the newest order,
payment entry and quotation (the next number is worked out from them).
"""
import json
import os
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import modcommon as mc

# A payment status or payment mode whose name says the money is still open (a diary entry is credit). Such a record never leaves, however old.
OPEN_PAYMENT = r"pending|unpaid|not paid|part|partial|credit|due|balance|udhar|udhaar|baaki|baki|hold|awaiting|diary"
NEVER = {"fact_extra_work", "doc_gap_void", "decor_fixed_expense"}
TOO_RECENT, NEWEST, SHARED = "too recent", "the newest one (the next number follows it)", "shares a payment entry with another record"
ONLY_WAITING = {TOO_RECENT, NEWEST, SHARED}      # completed all the same: may be exported, just not deleted here yet
MIN_KEEP_DAYS = 30       # the screens show this month and the last 30 days, so nothing younger may ever leave


def keep_days() -> int:
    try:
        return max(MIN_KEEP_DAYS, int((os.environ.get("VAULT_KEEP_DAYS") or "30").strip()))
    except ValueError:
        return 30


def cutoff() -> date:
    """Records whose last activity was before this day (India time) are old enough."""
    return mc.today_ist() - timedelta(days=keep_days())


def rk(key) -> str:
    return json.dumps([key], separators=(",", ":"))


def key_of(row_key: str):
    return json.loads(row_key)[0]


@dataclass
class Unit:
    kind: str
    key: int
    rows: set = field(default_factory=set)        # {(table, row key)}
    why_not: str | None = None                    # the first reason it has to stay
    open: str | None = None                       # the first reason that means it is still being worked on (not just recent)

    def add(self, table: str, key) -> None:
        self.rows.add((table, rk(key)))

    def stay(self, reason: str) -> None:
        self.why_not = self.why_not or reason
        if reason not in ONLY_WAITING:
            self.open = self.open or reason


def _ist(column: str) -> str:
    return f"({column} AT TIME ZONE 'Asia/Kolkata')::date"


def _all(cur, query: str, params=None) -> list:
    cur.execute(query, params)
    return cur.fetchall()


def _orders(cur, day: date) -> dict:
    newest = _all(cur, "SELECT max(sl_no) AS n FROM fact_orders")[0]["n"]
    units: dict = {}
    for r in _all(cur, f"""
            SELECT o.order_key, o.sl_no, v.stage, COALESCE(v.payment_status, '') AS payment_status,
                   ps.cashier_review = 'yes' AND o.cashier_confirmed_at IS NULL AS cashier_open,
                   GREATEST(v.order_date, v.date_of_receiving, {_ist('o.timestamp_created')}, {_ist('o.material_delivery_datetime')},
                            {_ist('o.last_updated_at')}, {_ist('o.cashier_confirmed_at')},
                            (SELECT max({_ist('e.at')}) FROM order_event e WHERE e.order_key = o.order_key),
                            (SELECT max({_ist('a.uploaded_at')}) FROM order_attachments a WHERE a.order_key = o.order_key)) AS last_day,
                   v.stage = 'Closed' AND COALESCE(v.payment_status, '') ~* %s AS money_open
            FROM fact_orders o JOIN v_orders_archive v ON v.order_key = o.order_key
            LEFT JOIN dim_payment_status ps ON ps.payment_status_key = o.payment_status_key""", (OPEN_PAYMENT,)):   # nosec B608 - constant text only
        u = units[r["order_key"]] = Unit("order", r["order_key"])
        u.add("fact_orders", r["order_key"])
        u.add("v_orders_archive", r["order_key"])
        if r["stage"] not in ("Closed", "Cancelled"):
            u.stay("not delivered and closed yet")
        elif r["money_open"]:
            u.stay("the payment is still open")
        elif r["cashier_open"]:
            u.stay("waiting for the cashier")
        elif r["last_day"] is None or r["last_day"] >= day:
            u.stay(TOO_RECENT)
        elif r["sl_no"] == newest:
            u.stay(NEWEST)
    for table, pk in (("order_event", "event_key"), ("order_attachments", "attachment_key"), ("order_doc_read", "attachment_key"), ("order_reminder", "reminder_key")):
        for r in _all(cur, f"SELECT order_key, {pk} AS k FROM {table}"):   # nosec B608 - constant names
            units[r["order_key"]].add(table, r["k"])
    return units


def _clients(cur, day: date) -> dict:
    """A VT Decor client's records leave together, once the client is Completed and has paid the contract amount."""
    units: dict = {}
    for r in _all(cur, f"""
            SELECT c.client_key, c.status, EXISTS (SELECT 1 FROM fact_decor_payment p JOIN dim_payment_mode m ON m.mode_key = p.mode_key
                                                  WHERE p.client_key = c.client_key AND m.mode_name ~* %s) AS money_open, c.contract_amount - COALESCE(m.paid, 0)
                       - COALESCE((SELECT sum(amount) FROM fact_decor_payment p WHERE p.client_key = c.client_key), 0) AS open_amount,
                   GREATEST(c.start_date, {_ist('c.created_at')},
                     (SELECT max(GREATEST(pay_date, {_ist('created_at')})) FROM fact_decor_payment x WHERE x.client_key = c.client_key),
                     (SELECT max(GREATEST(exp_date, {_ist('created_at')})) FROM fact_decor_expense x WHERE x.client_key = c.client_key),
                     (SELECT max(GREATEST(item_date, {_ist('created_at')})) FROM fact_decor_item x WHERE x.client_key = c.client_key),
                     (SELECT max({_ist('created_at')}) FROM fact_decor_photo x WHERE x.client_key = c.client_key),
                     (SELECT max({_ist('created_at')}) FROM fact_decor_revision x WHERE x.client_key = c.client_key),
                     (SELECT max(GREATEST({_ist('created_at')}, {_ist('decided_at')})) FROM fact_decor_quotation x WHERE x.client_key = c.client_key),
                     (SELECT max({_ist('uploaded_at')}) FROM file_attachment x WHERE x.module = 'decor' AND x.record_key = c.client_key)) AS last_day
            FROM dim_decor_client c LEFT JOIN vault_moved_decor m ON m.client_key = c.client_key""", (OPEN_PAYMENT,)):   # nosec B608 - constant text only
        u = units[r["client_key"]] = Unit("client", r["client_key"])
        if r["status"] != "Completed":
            u.stay("the client is not marked Completed")
        elif r["money_open"]:
            u.stay("the payment is still open")
        elif r["open_amount"] > 0:
            u.stay("the client still has a balance to pay")
        elif r["last_day"] >= day:
            u.stay(TOO_RECENT)
    for table, pk in (("fact_decor_payment", "payment_key"), ("fact_decor_expense", "expense_key"), ("fact_decor_item", "item_key"),
                      ("fact_decor_photo", "photo_key"), ("fact_decor_revision", "revision_key"), ("fact_decor_quotation", "quotation_key")):
        for r in _all(cur, f"SELECT client_key, {pk} AS k FROM {table} WHERE client_key IS NOT NULL"):   # nosec B608 - constant names
            if r["client_key"] in units:
                units[r["client_key"]].add(table, r["k"])
    for r in _all(cur, "SELECT p.client_key, p.attachment_key AS k FROM fact_decor_photo p JOIN file_attachment f ON f.attachment_key = p.attachment_key AND f.module = 'decor' "
                       "UNION SELECT record_key, attachment_key FROM file_attachment WHERE module = 'decor'"):
        if r["client_key"] in units:
            units[r["client_key"]].add("file_attachment", r["k"])
    return units


def _simple(cur, day: date) -> list:
    """Units that are one row, or one row and its photos."""
    out = []

    def unit(kind, table, r, **checks):
        u = Unit(kind, r["k"])
        u.add(table, r["k"])
        for reason, bad in checks.items():
            if bad:
                u.stay(reason.replace("_", " "))
        if r["last_day"] is None or r["last_day"] >= day:
            u.stay(TOO_RECENT)
        out.append(u)
        return u

    for r in _all(cur, f"""SELECT e.entry_key AS k, GREATEST(d.full_date, {_ist('e.created_at')}, {_ist('e.voided_at')}) AS last_day
                           FROM fact_expense_entry e JOIN dim_date d ON d.date_key = e.entry_date_key"""):   # nosec B608 - constant text only
        unit("expense", "fact_expense_entry", r)
    files: dict = {}
    for r in _all(cur, "SELECT record_key, attachment_key, uploaded_at FROM file_attachment WHERE module = 'purchase'"):
        files.setdefault(r["record_key"], []).append(r)
    for r in _all(cur, f"""SELECT p.purchase_key AS k, p.invoice_no IS NULL OR p.invoice_amount IS NULL OR p.material_received_date_key IS NULL AS incomplete,
                                  GREATEST(md.full_date, idt.full_date, {_ist('p.created_at')}, {_ist('p.updated_at')}) AS last_day
                           FROM fact_purchase_entry p LEFT JOIN dim_date md ON md.date_key = p.material_received_date_key
                           LEFT JOIN dim_date idt ON idt.date_key = p.invoice_date_key"""):   # nosec B608 - constant text only
        u = unit("purchase", "fact_purchase_entry", r, the_invoice_or_receipt_is_not_filled_in=r["incomplete"])
        for f in files.get(r["k"], []):
            u.add("file_attachment", f["attachment_key"])
            if f["uploaded_at"].astimezone(mc.IST).date() >= day:
                u.stay(TOO_RECENT)
    for r in _all(cur, f"""SELECT c.challan_key AS k, c.attachment_key, GREATEST(d.full_date, {_ist('c.uploaded_at')}, {_ist('f.uploaded_at')}) AS last_day
                           FROM fact_challan_upload c JOIN dim_date d ON d.date_key = c.challan_date_key
                           JOIN file_attachment f ON f.attachment_key = c.attachment_key"""):   # nosec B608 - constant text only
        unit("challan photo", "fact_challan_upload", r).add("file_attachment", r["attachment_key"])
    for r in _all(cur, f"SELECT report_key AS k, GREATEST(report_date, {_ist('generated_at')}) AS last_day FROM daily_delivery_report"):   # nosec B608 - constant text only
        unit("daily report", "daily_delivery_report", r)
    for r in _all(cur, f"""SELECT quotation_key AS k, status NOT IN ('Approved', 'Lost') AS undecided,
                                  GREATEST({_ist('created_at')}, {_ist('decided_at')}) AS last_day
                           FROM fact_decor_quotation WHERE client_key IS NULL"""):   # nosec B608 - constant text only
        unit("quotation", "fact_decor_quotation", r, not_decided_yet=r["undecided"])
    return out


def _payments(cur, day: date, orders: dict, clients: dict) -> list:
    """Payments entries. One that came from an order or a VT Decor client joins that unit; the push that links them goes along."""
    newest = _all(cur, "SELECT max(txn_key) AS n FROM fact_payment_txn")[0]["n"]
    txns = {}
    for r in _all(cur, f"""SELECT t.txn_key, t.status, m.mode_name ~* %s AND t.status <> 'Rejected' AS money_open, t.order_warning IS NOT NULL AND t.status <> 'Rejected' AS warned,
                                  GREATEST(d.full_date, {_ist('t.created_at')}, {_ist('t.approved_at')}, {_ist('t.updated_at')}) AS last_day
                           FROM fact_payment_txn t JOIN dim_date d ON d.date_key = t.txn_date_key
                           JOIN dim_payment_mode m ON m.mode_key = t.mode_key""", (OPEN_PAYMENT,)):   # nosec B608 - constant text only
        u = txns[r["txn_key"]] = Unit("payment", r["txn_key"])
        u.add("fact_payment_txn", r["txn_key"])
        if r["status"] not in ("Approved", "Rejected"):
            u.stay("the payment entry is not approved yet")
        elif r["money_open"]:
            u.stay("the payment is still open")
        elif r["warned"]:
            u.stay("the payment entry has a warning to review")
        elif r["last_day"] >= day:
            u.stay(TOO_RECENT)
        elif r["txn_key"] == newest:
            u.stay(NEWEST)
    alone = []
    parent_of_pay = {key_of(k): u for u in clients.values() for t, k in u.rows if t == "fact_decor_payment"}
    parent_of_exp = {key_of(k): u for u in clients.values() for t, k in u.rows if t == "fact_decor_expense"}
    owner: dict = {}
    for r in _all(cur, f"SELECT p.*, GREATEST({_ist('p.pushed_at')}, {_ist('p.merged_at')}) AS last_day FROM payment_push p"):   # nosec B608 - constant text only
        u = orders.get(r["order_key"]) or parent_of_pay.get(r["decor_payment_key"]) or parent_of_exp.get(r["decor_expense_key"])
        if u is None:                                    # what it came from was deleted by hand long ago
            u = Unit("payment", r["push_key"])
            alone.append(u)
        u.add("payment_push", r["push_key"])
        if r["status"] != "merged" or r["edited_after_merge"]:
            u.stay("not merged into Payments yet")
        elif r["last_day"] >= day:
            u.stay(TOO_RECENT)
        for k in (r["cash_txn_key"], r["bank_txn_key"]):
            if k is None or k not in txns:
                continue
            if k in owner and owner[k] is not u:         # one entry behind two units: nobody can take it
                owner[k].stay(SHARED)
                u.stay(SHARED)
            owner[k] = u
            u.rows |= txns[k].rows
            if txns[k].why_not:
                u.stay(txns[k].why_not)
    return alone + [u for k, u in txns.items() if k not in owner]


def units(cur, day: date | None = None) -> list:
    """Every unit on this server, each with the reason it has to stay (or None when it is finished and old enough)."""
    day = day or cutoff()
    orders, clients = _orders(cur, day), _clients(cur, day)
    out = [*orders.values(), *clients.values(), *_simple(cur, day)]
    out += _payments(cur, day, orders, clients)
    newest = _all(cur, "SELECT quotation_key AS k FROM fact_decor_quotation WHERE performa_no ~ '^VT-\\d+$' ORDER BY substring(performa_no from '^VT-(\\d+)$')::int DESC LIMIT 1")
    for u in out:
        if newest and ("fact_decor_quotation", rk(newest[0]["k"])) in u.rows:
            u.stay(NEWEST)
    return out


class Completed:
    """Which rows an export may carry: all but those of a record that is still being worked on. Such an order, payment, client ... stays out
    with everything that belongs to it (history, photos, payment entries) and follows in the first export after it is completed.
    Rows that belong to no record (names and lists, an expense without a client, voided bill numbers) have nothing to wait for."""

    def __init__(self, cur):
        every = units(cur)
        while True:                                      # a payment entry behind two records waits until both are completed
            self.held = {row for u in every if u.open for row in u.rows}
            late = [u for u in every if not u.open and u.rows & self.held]
            if not late:
                break
            for u in late:
                u.stay("belongs together with a record that is not completed yet")
        self.tally: dict = {}                            # {kind: {"completed" or the reason: how many}}
        for u in every:
            self.tally.setdefault(u.kind, Counter())[u.open or "completed"] += 1
        # a client whose old records already left this server stays known at the other side, also when work starts again
        cur.execute("SELECT client_key AS k FROM vault_moved_decor UNION SELECT row_key::int FROM vault_moved_ref WHERE table_name = 'dim_decor_client'")
        moved = {r["k"] for r in cur.fetchall()}
        self.held |= {("dim_decor_client", rk(u.key)) for u in every if u.kind == "client" and u.open and u.key not in moved}

    def may_go(self, table: str, row_key: str) -> bool:
        return (table, row_key) not in self.held


def choose(all_units: list, now: dict, exported: dict, bad_files: set, allowed: set | None = None) -> tuple[dict, dict]:
    """({table: {row key}} that may leave, {kind: {reason or "leaves": how many}}).
    now / exported: {table: {row key: fingerprint}} as it is, and as of the confirmed export. allowed: rows a preview listed."""
    leave: dict = {}
    tally: dict = {}
    for u in all_units:
        if not u.rows:                                   # a client with nothing left here
            continue
        if not u.why_not:
            if any(now.get(t, {}).get(k) is None or now[t][k] != exported.get(t, {}).get(k) for t, k in u.rows):
                u.stay("new or changed since the confirmed export")
            elif u.rows & bad_files:
                u.stay("a photo could not be exported")
            elif allowed is not None and not u.rows <= allowed:
                u.stay("was not in the preview")
        tally.setdefault(u.kind, Counter())[u.why_not or "leaves"] += 1
        if not u.why_not:
            for t, k in u.rows:
                leave.setdefault(t, set()).add(k)
    return leave, {k: dict(v) for k, v in tally.items()}
