"""Which orders: one filter for every screen that lists or counts them (All orders, the Overview, the Excel files)."""

from datetime import date
from typing import Any

from fastapi import HTTPException, Request

BILL_KINDS = ("Challan", "Invoice")  # v_orders.bill_kind - which bill series an order belongs to
SALE_KINDS = ("Sales", "Sales return")  # v_orders.sale_kind
NONE_TOKEN = "__none__"  # "no value" in a multi-select filter, e.g. orders with no payment status yet

# ------------------------------------------------------------------ filters
MULTI = {
    "stage": "v.stage",
    "channel": "v.channel",
    "submission_type": "v.submission_type",
    "delivery_status": "v.delivery_status",
    "payment_status": "v.payment_status",
    "ready_by": "v.ready_by",
    "colour_making_by": "v.colour_making_by",
    "delivered_by": "v.delivered_by",
    "created_by": "v.created_by",
    "bill_kind": "v.bill_kind",
    "sale_kind": "v.sale_kind",
    "shipping_location": "v.shipping_location",
}  # Challan / Invoice, Sales / Sales return
AGE_DAYS = "((now() AT TIME ZONE 'Asia/Kolkata')::date - v.order_date)"  # how many days ago the order was placed
NUMBERS = {
    "min_amount": ("v.amount_received", ">="),
    "max_amount": ("v.amount_received", "<="),
    "min_cartage": ("v.cartage", ">="),
    "max_cartage": ("v.cartage", "<="),
    "min_hours": ("v.hours_to_deliver", ">="),
    "max_hours": ("v.hours_to_deliver", "<="),
    "under_hours": ("v.hours_to_deliver", "<"),
    "min_age": (AGE_DAYS, ">="),
    "max_age": (AGE_DAYS, "<="),
}
SORTS = {
    "sl_no": "v.sl_no",
    "order_date": "v.order_date",
    "dc_inv_no": "v.dc_inv_no",
    "stage": "v.stage",
    "delivery_status": "v.delivery_status",
    "payment_status": "v.payment_status",
    "channel": "v.channel",
    "amount_received": "v.amount_received",
    "cartage": "v.cartage",
    "hours_to_deliver": "v.hours_to_deliver",
}
# The KPI cards on the All orders page; clicking one sets this as the "view". No view means the default: active orders.
VIEWS = {
    "total": None,
    "active": "(v.archived_at IS NULL AND v.stage <> 'Cancelled')",  # cancelled orders have their own count
    "archived": "v.archived_at IS NOT NULL",
    "in_progress": "(v.archived_at IS NULL AND v.stage NOT IN ('Closed', 'Cancelled'))",
    "closed": "v.stage = 'Closed'",
    # the All orders page opens on this: everything still running, with the fully closed and the cancelled entries out
    # of the way (they stay one click away on the Closed / Cancelled cards, or by searching their number)
    "open": "(v.archived_at IS NULL AND v.stage NOT IN ('Closed', 'Cancelled'))",
    # the stage, not the is_cancelled flag alone: an order whose submission type is Cancelled is cancelled too
    "cancelled": "v.stage = 'Cancelled'",
}
FILTER_KEYS = (
    {"date_from", "date_to", "q", "sl_no", "cancelled", "include_archived", "view", "batch_id"}
    | set(MULTI)
    | set(NUMBERS)
)


def normalise_filter(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and clean a filter (from the query string or a saved definition). Unknown keys are dropped."""
    out: dict[str, Any] = {}
    try:
        for k in ("date_from", "date_to"):
            if raw.get(k):
                out[k] = date.fromisoformat(str(raw[k])).isoformat()
        if raw.get("q"):
            out["q"] = str(raw["q"]).strip()[:100]
        if raw.get("sl_no"):
            out["sl_no"] = str(raw["sl_no"]).strip()[:50]
        for k in MULTI:
            vals = raw.get(k)
            if isinstance(vals, str):
                vals = [vals]
            vals = [str(v)[:100] for v in (vals or []) if str(v).strip()][:50]
            if vals:
                out[k] = vals
        for k in NUMBERS:
            if raw.get(k) not in (None, ""):
                out[k] = float(raw[k])
        if raw.get("cancelled") in ("exclude", "only"):
            out["cancelled"] = raw["cancelled"]
        if str(raw.get("include_archived", "")).lower() in ("1", "true", "yes"):
            out["include_archived"] = True
        if raw.get("view") in VIEWS:
            out["view"] = raw["view"]
        if raw.get("batch_id") not in (None, ""):
            out["batch_id"] = int(raw["batch_id"])
    except (ValueError, TypeError) as e:
        raise HTTPException(422, f"Invalid filter value: {e}")
    return out


def filter_from_query(request: Request) -> dict[str, Any]:
    qp = request.query_params
    raw: dict[str, Any] = {k: qp.get(k) for k in FILTER_KEYS if k not in MULTI}
    for k in MULTI:
        raw[k] = qp.getlist(k)
    return normalise_filter(raw)


def build_where(f: dict[str, Any]) -> tuple[str, list]:
    where, params = [], []
    if f.get("view"):
        view = VIEWS[f["view"]]
        if view:
            where.append(view)
    elif not f.get("include_archived"):
        where.append("v.archived_at IS NULL")
    if f.get("date_from"):
        where.append("v.order_date >= %s")
        params.append(f["date_from"])
    if f.get("date_to"):
        where.append("v.order_date <= %s")
        params.append(f["date_to"])
    if f.get("sl_no"):  # one order by its Sl number, or by DC/Inv number text
        if f["sl_no"].isdigit():  # a number is an exact Sl no. (or an exact DC/Inv no.), never a partial match
            where.append("(v.sl_no::text = %s OR v.dc_inv_no = %s)")
            params += [f["sl_no"], f["sl_no"]]
        else:
            where.append("v.dc_inv_no ILIKE %s")
            params.append(f"%{f['sl_no']}%")
    if f.get("q"):
        where.append("(v.dc_inv_no ILIKE %s OR v.shipping_location ILIKE %s OR v.detailed_remarks ILIKE %s)")
        params += [f"%{f['q']}%"] * 3
    for key, col in MULTI.items():
        vals = f.get(key)
        if not vals:
            continue
        real = [x for x in vals if x != NONE_TOKEN]
        parts, sub = [], []
        if real:
            parts.append(f"{col} = ANY(%s)")
            sub.append(real)
        if NONE_TOKEN in vals:
            parts.append(f"{col} IS NULL")
        where.append("(" + " OR ".join(parts) + ")")
        params += sub
    for key, (col, op) in NUMBERS.items():
        if key in f:
            where.append(f"{col} {op} %s")
            params.append(f[key])
    if f.get("cancelled") == "exclude":
        where.append("v.stage <> 'Cancelled'")
    elif f.get("cancelled") == "only":
        where.append("v.stage = 'Cancelled'")
    if "batch_id" in f:
        where.append("f.import_batch_id = %s")
        params.append(f["batch_id"])
    return (" AND ".join(where) or "TRUE"), params
