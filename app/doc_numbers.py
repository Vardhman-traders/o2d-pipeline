"""Bill numbers: the two series, the rules on entering them, and finding the ones nobody has punched.

Challan  - a daily bill; the number restarts at 1 every day.
Invoice  - the BUSY bill; one running series per financial year (1 April to 31 March).
Sales Return Challan / Sales Return Invoice - the same two formats and reset rules (daily / financial year), each its own series, so
a return challan 5 never clashes with challan 5. A type can be tagged to exactly one of the four, or to "Both" (the form asks Challan or Invoice) or "Goods Return" (the form asks Challan
or Invoice, and the order goes to Sales Return Challan or Sales Return Invoice).
The submission type of an order says which series it belongs to - an admin setting on each type (Setup > Dropdown values >
Submission type > "Bill number series", column dim_submission_type.bill_series). Orders of any other type are free-form.
An order is always tagged to ONE series. A type set to "Both" means "either": the order form asks Challan or Invoice and the
choice is stored on the order (fact_orders.bill_series). Orders saved before that, as "12/345", still count in both series.
"""
import re
from datetime import date, timedelta
from itertools import islice

from fastapi import HTTPException

from . import access, roles

SERIES = {"challan": "Challan", "invoice": "Invoice", "both": "Both",
          "sales_return_challan": "Sales Return Challan", "sales_return_invoice": "Sales Return Invoice",
          "goods_return": "Goods Return"}
DAILY = {"Challan", "Sales Return Challan"}       # numbers restart every day; every other series restarts each financial year
RETURN_SERIES = {"Sales Return Challan", "Sales Return Invoice"}


def tag_of(doc_type: str) -> str:
    """The Challan / Invoice pick an order carries (fact_orders.bill_series) that puts it in this series: 'challan' or 'invoice'."""
    return "challan" if doc_type.endswith("Challan") else "invoice"


def slug(doc_type: str) -> str:
    """'Sales Return Challan' -> 'sales_return_challan' (the value stored in dim_submission_type.bill_series)."""
    return doc_type.lower().replace(" ", "_")

BOTH_RE = re.compile(r"^\s*(\d+)\s*/\s*(\d+)\s*$")
CHOOSE_HELP = "choose whether this order is a Challan or an Invoice"


def split_both(dc: str | None) -> tuple[str, str] | None:
    """'12/345' -> ('12', '345'); anything else -> None."""
    m = BOTH_RE.match(dc or "")
    return (m.group(1), m.group(2)) if m else None


def number_in(doc_type: str, bill_series: str, dc: str | None, chosen: str | None = None) -> int | None:
    """The Challan / Invoice number an order carries. A single-series type: its whole DC / Inv No. A "both" type: the whole number
    if the order was tagged to this series, nothing if it was tagged to the other; an order saved before the choice existed
    (no tag) may still hold "challan/invoice" in one field."""
    dc = (dc or "").strip()
    if bill_series == "goods_return":        # tagged by the form's Challan / Invoice pick, counted in the matching sales-return series
        return int(dc) if chosen == tag_of(doc_type) and doc_type in RETURN_SERIES and dc.isdigit() else None
    if bill_series == "both":
        if chosen:
            return int(dc) if chosen == doc_type.lower() and dc.isdigit() else None
        p = split_both(dc)
        return int(p[0 if doc_type == "Challan" else 1]) if p else None
    return int(dc) if dc.isdigit() else None


def series_in(bill_series: str) -> tuple:
    """The series a submission type's orders can belong to ('both' -> Challan and Invoice)."""
    return {"both": ("Challan", "Invoice"), "goods_return": ("Sales Return Challan", "Sales Return Invoice")}.get(bill_series) or (SERIES[bill_series],)


MAX_LISTED = 200          # a typo like 99999 must not produce a list of thousands of "missing" numbers


def series_of(cur, type_name: str | None) -> str | None:
    """'Challan' / 'Invoice' when this submission type is a numbered bill (per the admin setting), else None."""
    name = (type_name or "").strip()
    if not name:
        return None
    cur.execute("SELECT bill_series FROM dim_submission_type WHERE lower(btrim(type_name)) = lower(%s)", (name,))
    row = cur.fetchone()
    return SERIES.get(row["bill_series"]) if row and row["bill_series"] else None


def types_by_series(cur) -> dict[str, list[str]]:
    """{'Challan': [type names], 'Invoice': [...]} - for the screens (which type to pre-select when a missing number is clicked).
    A 'both' type is listed under each, after the single-series types (it needs two numbers, so it is a poorer default)."""
    cur.execute("SELECT type_name, bill_series FROM dim_submission_type WHERE bill_series IS NOT NULL "
                "ORDER BY (bill_series = 'both'), sort_order, lower(type_name)")
    out: dict[str, list[str]] = {"Challan": [], "Invoice": [], "Sales Return Challan": [], "Sales Return Invoice": []}
    for r in cur.fetchall():
        for label in (("Challan", "Invoice") if r["bill_series"] == "both" else
                      ("Sales Return Challan", "Sales Return Invoice") if r["bill_series"] == "goods_return" else (SERIES[r["bill_series"]],)):
            out[label].append(r["type_name"])
    return out


def fy_label(d: date) -> str:
    start = d.year if d.month >= 4 else d.year - 1
    return f"{start}-{str(start + 1)[2:]}"


def fy_bounds(d: date) -> tuple[date, date]:
    start = d.year if d.month >= 4 else d.year - 1
    return date(start, 4, 1), date(start + 1, 3, 31)


def series_key(doc_type: str, d: date) -> str:
    return d.isoformat() if doc_type in DAILY else fy_label(d)


def _window(doc_type: str, d: date) -> tuple[date, date]:
    return (d, d) if doc_type in DAILY else fy_bounds(d)


# ------------------------------------------------------------------ rules when an order is saved
def validate(cur, user, *, dc_no: str | None, type_name: str | None, order_date: date | None, own_order_key=None,
             chosen: str | None = None):
    """Challan / Invoice numbers must be digits and must not repeat inside their series. Test accounts are exempt:
    they tag their orders TEST-... so they stay apart from real data. `chosen` is the order's Challan / Invoice tag,
    required when the submission type allows either."""
    doc_type = series_of(cur, type_name)
    dc = (dc_no or "").strip()
    if not doc_type or not dc or order_date is None or roles.is_test_user(user):
        return
    if doc_type in ("Both", "Goods Return"):
        if chosen not in ("challan", "invoice"):
            raise HTTPException(400, f"This submission type can be a Challan or an Invoice: {CHOOSE_HELP}.")
        doc_type = SERIES[chosen] if doc_type == "Both" else ("Sales Return Challan" if chosen == "challan" else "Sales Return Invoice")
    if not dc.isdigit():
        raise HTTPException(400, f"A {doc_type} number must be digits only (got \"{dc}\").")
    _check_unused(cur, doc_type, dc, order_date, own_order_key)
    if user.get("role") != "admin":       # admins may deliberately enter an unusual number (and fix a wrong one)
        lo, hi = _window(doc_type, order_date)
        why = suspect_reason(doc_type, int(dc), set(_present(cur, doc_type, lo, hi)))
        if why and not access.can_use(user, "o2d_manage"):     # "Manage orders": the same freedom as an admin
            raise HTTPException(422, why)


def _check_unused(cur, doc_type: str, dc: str, order_date: date, own_order_key=None):
    """No other order already carries this number in this series (an order saved as "12/345" counts in each of its two)."""
    lo, hi = _window(doc_type, order_date)
    series = slug(doc_type)
    # "Both" types only ever hold Challan / Invoice numbers; a sales-return series is never shared with them
    cur.execute("SELECT o.sl_no, d.full_date FROM fact_orders o JOIN dim_date d ON d.date_key = o.order_received_date_key "
                "JOIN dim_submission_type st ON st.submission_type_key = o.submission_type_key "
                "WHERE (st.bill_series = %s OR (%s AND st.bill_series = 'both' AND (o.bill_series = %s "
                "OR (o.bill_series IS NULL AND o.dc_inv_no LIKE '%%/%%'))) "
                "OR (%s AND st.bill_series = 'goods_return' AND o.bill_series = %s)) "
                "AND ltrim(CASE WHEN st.bill_series = 'both' AND o.bill_series IS NULL THEN btrim(split_part(o.dc_inv_no, '/', %s)) "
                "ELSE btrim(o.dc_inv_no) END, '0') = ltrim(%s, '0') "
                "AND d.full_date BETWEEN %s AND %s AND (%s::int IS NULL OR o.order_key <> %s::int) LIMIT 1",
                (series, doc_type not in RETURN_SERIES, series, doc_type in RETURN_SERIES, tag_of(doc_type),
                 1 if doc_type == "Challan" else 2, dc, lo, hi, own_order_key, own_order_key))
    dup = cur.fetchone()
    if not dup and int(dc) < 1 << 63:      # a bill whose order was moved out to the archive is still used
        cur.execute("SELECT sl_no, order_date AS full_date FROM vault_moved_bill WHERE doc_type = %s AND doc_no = %s AND order_date BETWEEN %s AND %s LIMIT 1",
                    (doc_type, int(dc), lo, hi))
        dup = cur.fetchone()
    if dup:
        where = f"on {dup['full_date']:%d-%m-%Y}" if doc_type in DAILY else f"in FY {fy_label(order_date)}"
        raise HTTPException(409, f"{doc_type} {dc} is already used {where} (Sl {dup['sl_no']}).")


# ------------------------------------------------------------------ the wrong series (an invoice number in the challan field, or the reverse)
# Both are plain digit strings, so nothing in the number says which series it is; only its SIZE can. A Challan restarts at 1 every day, so
# a day's numbers are small and close together; an Invoice runs through a whole financial year, so its numbers are large. These rules catch
# the clear cases: a challan far above that day's highest (an invoice number typed in the challan field) and an invoice far below the
# year's usual size (a challan number typed in the invoice field). Anything in between cannot be told apart by a computer.
SUSPECT_JUMP = 100          # a daily-series number this far above the day's highest is not a challan
SUSPECT_RATIO = 10          # a yearly-series number this many times smaller than the year's median is not an invoice
SUSPECT_MIN_MEDIAN = 50     # ...once the year has numbers that large (a new series has nothing to compare with)


def suspect_reason(doc_type: str, number: int, others: set[int]) -> str | None:
    """Why `number` looks like it belongs to the other bill series, or None when it looks fine. `others` = the numbers already in this
    series' window (the day for a daily series, the financial year otherwise)."""
    if doc_type in DAILY:
        top = max(others) if others else 0
        if others and number > top + SUSPECT_JUMP and number > top * SUSPECT_RATIO:      # needs a number already entered that day to compare with
            return (f"{number} is far above the highest {doc_type} number of that day ({top}). {doc_type} numbers restart at 1 every "
                    "day, so this looks like an Invoice number typed in the wrong place. Check the number and the submission type, "
                    "or ask an admin if it is right.")
        return None
    if others:
        median = sorted(others)[len(others) // 2]
        if median >= SUSPECT_MIN_MEDIAN and number * SUSPECT_RATIO < median:
            return (f"{number} is far below the usual {doc_type} numbers this financial year (around {median}). Small numbers are Challan "
                    "numbers, so this looks like a Challan number typed in the wrong place. Check the number and the submission type, "
                    "or ask an admin if it is right.")
    return None


def suspected_mismatches(cur, limit: int = 300) -> list[dict]:
    """Orders whose bill number looks like the other series' (see suspect_reason), for Setup > Order changes: each daily window's
    outliers (a number far above the rest) and each year's tiny numbers. Detectable only when the number is clearly out of scale; an
    invoice 12 typed as a challan 12 is invisible."""
    cur.execute("SELECT v.sl_no, v.dc_inv_no, v.order_date, v.submission_type, st.bill_series, o.bill_series AS chosen "
                "FROM v_orders_archive v JOIN fact_orders o ON o.order_key = v.order_key "
                "JOIN dim_submission_type st ON st.submission_type_key = o.submission_type_key "
                "WHERE st.bill_series IS NOT NULL AND v.dc_inv_no ~ '^[0-9]+$' ORDER BY v.order_date, v.sl_no")
    rows = cur.fetchall()
    out: list[dict] = []
    for doc_type in ("Challan", "Invoice", "Sales Return Challan", "Sales Return Invoice"):
        groups: dict[str, list[tuple[int, dict]]] = {}
        for r in rows:
            bs = r["bill_series"]
            if not (bs == slug(doc_type) or (bs == "both" and doc_type not in RETURN_SERIES) or (bs == "goods_return" and doc_type in RETURN_SERIES)):
                continue
            n = number_in(doc_type, bs, r["dc_inv_no"], r["chosen"])
            if n is not None:
                groups.setdefault(series_key(doc_type, r["order_date"]), []).append((n, r))
        for key, members in groups.items():
            lo, hi = _window(doc_type, members[0][1]["order_date"])
            old = set(_moved(cur, doc_type, lo, hi))
            for n, r in members:
                why = suspect_reason(doc_type, n, old | {m for m, _ in members if m != n})
                if why:
                    out.append({"slNo": r["sl_no"], "dcNo": r["dc_inv_no"], "date": r["order_date"].isoformat(), "series": doc_type,
                                "type": r["submission_type"], "reason": why})
    return out[:limit]


# ------------------------------------------------------------------ finding gaps
def _moved(cur, doc_type: str, lo: date | None, hi: date) -> dict[int, date]:
    """Numbers whose orders were moved out to the archive and deleted here (app/vault_delete.py): used, so never a gap."""
    cur.execute("SELECT doc_no, order_date FROM vault_moved_bill WHERE doc_type = %s AND order_date BETWEEN COALESCE(%s::date, DATE '1900-01-01') AND %s", (doc_type, lo, hi))
    return {r["doc_no"]: r["order_date"] for r in cur.fetchall()}


def _present(cur, doc_type: str, lo: date, hi: date) -> dict[int, date]:
    cur.execute("SELECT v.dc_inv_no, v.order_date, st.bill_series, o.bill_series AS chosen FROM v_orders_archive v "
                "JOIN fact_orders o ON o.order_key = v.order_key "
                "JOIN dim_submission_type st ON st.submission_type_key = o.submission_type_key "
                "WHERE (st.bill_series IN (%s, %s) OR (%s AND st.bill_series = 'goods_return' AND o.bill_series = %s)) "
                "AND v.order_date BETWEEN %s AND %s",
                (slug(doc_type), "both" if doc_type not in RETURN_SERIES else slug(doc_type), doc_type in RETURN_SERIES, tag_of(doc_type), lo, hi))
    out: dict[int, date] = {}
    for r in cur.fetchall():
        n = number_in(doc_type, r["bill_series"], r["dc_inv_no"], r.get("chosen"))
        if n is not None:
            out.setdefault(n, r["order_date"])
    return {**_moved(cur, doc_type, lo, hi), **out}


def _voided(cur, doc_type: str, key: str) -> set[int]:
    cur.execute("SELECT doc_no FROM doc_gap_void WHERE doc_type = %s AND series_key = %s", (doc_type, key))
    return {r["doc_no"] for r in cur.fetchall()}


def _ranges(missing: list[int], present: dict[int, date]) -> list[dict]:
    out: list[dict] = []
    for n in missing:
        if out and out[-1]["to"] == n - 1:
            out[-1]["to"] = n
            out[-1]["count"] += 1
        else:
            prev = present.get(n - 1)  # the number just before the hole, so people know roughly when it was skipped
            out.append({"from": n, "to": n, "count": 1, "afterDate": prev.isoformat() if prev else None})
    return out


def _gaps_in(cur, doc_type: str, key: str, present: dict[int, date], start: int, voided: set[int] | None = None) -> dict | None:
    if not present:
        return None
    hi = max(present)
    voided = _voided(cur, doc_type, key) if voided is None else voided
    # the count is arithmetic, so a mistyped huge number (say 99999999) costs nothing; only the newest stretch is actually walked
    total = (hi - start + 1) - sum(1 for n in present if n >= start) - sum(1 for n in voided if start <= n <= hi and n not in present)
    if total <= 0:
        return None
    walk_from = max(start, hi - SCAN_WINDOW + 1)
    missing = [n for n in range(walk_from, hi + 1) if n not in present and n not in voided]
    # a long list keeps the NEWEST gaps: old holes (e.g. before the records were imported) must not bury a number skipped today
    return {"series": key, "highest": hi, "total": total, "ranges": _ranges(missing[-MAX_LISTED:], present),
            "truncated": total > MAX_LISTED}


SCAN_WINDOW = 50000      # how far below the highest number the missing ones are walked one by one
MAX_DAYS_LISTED = 60      # newest days with open gaps shown; older ones are only counted (clear them with "No bill / voided")


def open_gaps(cur, today: date, days: int | None = None) -> dict:
    """Challan: every day that still has an open gap, newest first, each counted from 1 - a day drops off once its numbers are entered
    or closed ("No bill / voided"), however old it is (`days` limits how far back, default: all). Invoice: this financial year (last
    year's too during April), counted from 1, since BUSY restarts the series every 1 April."""
    since = today - timedelta(days=days - 1) if days else None

    def daily(doc_type: str) -> list[dict]:
        found = []
        rows = _present_by_day(cur, since, today, doc_type)
        cur.execute("SELECT series_key, doc_no FROM doc_gap_void WHERE doc_type = %s", (doc_type,))
        voids: dict[str, set[int]] = {}
        for r in cur.fetchall():
            voids.setdefault(r["series_key"], set()).add(r["doc_no"])
        for d in sorted(rows, reverse=True):
            g = _gaps_in(cur, doc_type, d.isoformat(), rows[d], 1, voids.get(d.isoformat(), set()))
            if g:
                found.append({"date": d.isoformat(), **g})
        return found
    challan = daily("Challan")
    older_days = max(0, len(challan) - MAX_DAYS_LISTED)
    all_challan_total = sum(g["total"] for g in challan)
    challan = challan[:MAX_DAYS_LISTED]
    invoice = []
    years = [today] + ([date(today.year - 1, 4, 1)] if today.month == 4 else [])
    for ref in years:
        lo, hi = fy_bounds(ref)
        present = _present(cur, "Invoice", lo, hi)
        g = _gaps_in(cur, "Invoice", fy_label(ref), present, 1)
        if g:
            invoice.append({"fy": fy_label(ref), **g})
    # the two sales-return series follow the same rules; each is listed only when it has an open gap (today / this financial year)
    sr_challan = daily("Sales Return Challan")[:MAX_DAYS_LISTED]
    sr_invoice = []
    for ref in years:
        lo, hi = fy_bounds(ref)
        g = _gaps_in(cur, "Sales Return Invoice", fy_label(ref), _present(cur, "Sales Return Invoice", lo, hi), 1)
        if g:
            sr_invoice.append({"fy": fy_label(ref), **g})
    returns = {"salesReturnChallan": sr_challan, "salesReturnInvoice": sr_invoice}
    return {"challan": challan, "invoice": invoice, "olderChallanDays": older_days, **returns,
            "total": all_challan_total + sum(g["total"] for g in invoice) + sum(g["total"] for k in returns.values() for g in k)}


def _present_by_day(cur, lo: date | None, hi: date, doc_type: str = "Challan") -> dict[date, dict[int, date]]:
    cur.execute("SELECT v.dc_inv_no, v.order_date, st.bill_series, o.bill_series AS chosen FROM v_orders_archive v "
                "JOIN fact_orders o ON o.order_key = v.order_key "
                "JOIN dim_submission_type st ON st.submission_type_key = o.submission_type_key "
                "WHERE (st.bill_series IN (%s, %s) OR (%s AND st.bill_series = 'goods_return' AND o.bill_series = %s)) "
                "AND v.order_date >= COALESCE(%s::date, DATE '1900-01-01') AND v.order_date <= %s",
                (slug(doc_type), "both" if doc_type not in RETURN_SERIES else slug(doc_type), doc_type in RETURN_SERIES, tag_of(doc_type), lo, hi))
    out: dict[date, dict[int, date]] = {}
    for r in cur.fetchall():
        n = number_in(doc_type, r["bill_series"], r["dc_inv_no"], r.get("chosen"))
        if n is not None:
            out.setdefault(r["order_date"], {}).setdefault(n, r["order_date"])
    cur.execute("SELECT doc_no, order_date FROM vault_moved_bill WHERE doc_type = %s AND order_date BETWEEN COALESCE(%s::date, DATE '1900-01-01') AND %s", (doc_type, lo, hi))
    for r in cur.fetchall():
        out.setdefault(r["order_date"], {}).setdefault(r["doc_no"], r["order_date"])
    return out


def next_number(cur, doc_type: str, order_date: date) -> dict:
    """What comes next in a series, for the order form: the highest one entered ("last") and the one after it ("next").
    A daily series starts at 1; a yearly series with nothing entered yet has no advice. Numbers closed as "no bill" are
    passed over."""
    present = _present(cur, doc_type, *_window(doc_type, order_date))
    if not present and doc_type not in DAILY:
        return {"last": None, "next": None}
    voided = _voided(cur, doc_type, series_key(doc_type, order_date))
    n = max(present, default=0) + 1
    while n in voided:
        n += 1
    return {"last": max(present, default=None), "next": n}


def check_entry(cur, doc_type: str, order_date: date, number: int) -> dict:
    """Advice for the order form while a number is being typed: is it taken, and does it skip ahead of the series?"""
    lo, hi = _window(doc_type, order_date)
    present = _present(cur, doc_type, lo, hi)
    out = {"duplicate": number in present, "skipped": []}
    if present and number > max(present) + 1:
        voided = _voided(cur, doc_type, series_key(doc_type, order_date))
        # stops at 20: a mistyped huge number (say 500000000) must not walk every number below it
        out["skipped"] = list(islice((n for n in range(max(present) + 1, number) if n not in voided), 20))
        out["last"] = max(present)
    elif not present and doc_type in DAILY and number > 1:
        out["skipped"] = list(range(1, number)[:20])
        out["last"] = 0
    return out
