"""DB-backed settings the admin portal manages at runtime: which order fields each
role may write, and which roles may view orders. Editable without a redeploy.

A short in-process cache keeps this off the hot path (checked on every order
read/write) - it's per-process, so on a multi-instance deploy a change can take up
to TTL seconds to reach every instance. Fine for a single small Render service.
"""
import re
import time

from . import db

TTL = 30

# Shared between main.py (the operating API) and admin.py (admin CRUD over the same
# tables) - name -> (table, key column, name column); static, safe to interpolate.
LOOKUPS = {
    "channels": ("dim_order_channel", "channel_key", "channel_name"),
    "submission-types": ("dim_submission_type", "submission_type_key", "type_name"),
    "delivery-statuses": ("dim_delivery_status", "status_key", "status_name"),
    "payment-statuses": ("dim_payment_status", "payment_status_key", "status_name"),
}
PERSON_ROLES = ("ready_by", "colour_making", "delivery")

WEEKLY_OFF_DAYS_KEY = "weekly_off_days"
DEFAULT_WEEKLY_OFF_DAYS = {0}  # Monday, same default the app has always used
WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


# Extra single-choice settings on a lookup list's values: slug -> [(column, label, [(value, label)])]. Add one here (plus the column) and
# Setup > Dropdown values shows it as a column and in Add / Edit.
LOOKUP_FIELDS = {
    "delivery-statuses": [
        ("dispatch_route", "Goes to", [
            ("godown", "Godown Dispatch - ready for dispatch"), ("shop", "Shop Dispatch & Receiving - ready for dispatch"),
            ("none", "Stays with the godown (under processing, no dispatch screen)")]),
        ("amount_effect", "Amount in reports", [("", "Normal - the amount is added"), ("subtract", "Sales return - the amount is subtracted")])],
    "payment-statuses": [("cashier_review", "Cashier dashboard", [
        ("", "No - not shown on the Cashier dashboard"),
        ("yes", "Yes - orders with this payment status go to the Cashier dashboard to be confirmed")]),
        ("payments_split", "Cash / bank split (Payments)", [
            ("", "Not set - the cashier enters the Cash and Bank amounts"), ("cash", "Cash - the whole amount is cash"),
            ("bank", "Bank - the whole amount is bank"), ("both", "Cash + Bank - the cashier splits the amount")])],
    "submission-types": [("bill_series", "Bill number series", [
        ("", "Not a numbered bill"), ("challan", "Challan - numbers restart every day"),
        ("invoice", "Invoice - one running series per financial year"),
        ("sales_return_challan", "Sales Return Challan - numbers restart every day (its own series)"),
        ("sales_return_invoice", "Sales Return Invoice - one running series per financial year (its own series)"),
        ("both", "Either - the order form asks Challan or Invoice, and the order is tagged to the one picked"),
        ("goods_return", "Goods return - the order form asks Challan or Invoice, and the order goes to Sales Return Challan (daily) or Sales Return Invoice (yearly)")])],
}

# Which O2D screens can offer each value of a lookup list (screen id = the O2D role). A value with no screens set is offered everywhere.
# Adding a list here is all it takes for Setup > Dropdown values to show its "Offered on" choice.
LOOKUP_SCREENS = {
    "delivery-statuses": [("godown", "Godown"), ("godown_dispatch", "Godown Dispatch"),
                          ("shop_dispatch", "Shop Dispatch & Receiving"), ("receiving", "Godown Receiving")],
    "payment-statuses": [("shop_dispatch", "Shop Dispatch & Receiving"), ("receiving", "Godown Receiving")],
}
# How a built-in value is worded in dropdowns and lists, when that differs from the name the order rules rely on.
DISPLAY_LABELS = {"delivery-statuses": {"shop": "Dispatch for Shop"}}


def display_label(kind: str, name: str | None) -> str | None:
    return DISPLAY_LABELS.get(kind, {}).get((name or "").strip().lower(), name)


# Hard-coded display rule: every dashboard, report and export shows "Amount received" as the entered value divided by 100
# (enter 10,000 -> shown as 100). The stored value is untouched. The admin views apply the same rule in SQL (migration 022).
AMOUNT_RECEIVED_DIVISOR = 100


def shown_amount(v, effect=None):
    """The amount as dashboards show it (None stays None): entered / 100, and negative for a sales return (delivery status whose
    "Amount in reports" is "subtract", e.g. Goods Return). The admin views apply the same rule in SQL (migration 025)."""
    from decimal import Decimal
    if v is None:
        return None
    out = (Decimal(str(v)) / AMOUNT_RECEIVED_DIVISOR).quantize(Decimal("0.01"))
    return -out if effect == "subtract" else out


DELIVERED_BY_TERMS_KEY = "delivered_by_custom_terms"
DEFAULT_DELIVERED_BY_TERMS = "Porter / By Company / Transport"


def delivered_by_custom_terms() -> list[str]:
    """Delivered-by values that open the extra free-text box on the dispatch screens (admin setting)."""
    raw = get(DELIVERED_BY_TERMS_KEY) or DEFAULT_DELIVERED_BY_TERMS
    return [t.strip() for t in raw.replace(",", "/").split("/") if t.strip()]


def needs_delivered_by_detail(name: str | None, terms: list[str] | None = None) -> bool:
    terms = [t.lower() for t in (terms if terms is not None else delivered_by_custom_terms())]
    parts = [p.strip().lower() for p in (name or "").replace(",", "/").split("/")]
    # a term counts when it is the whole value or a whole word(s) inside it, so "By Porter" / "Transport (Tempo)" match too
    return any(p and any(re.search(rf"(?<!\w){re.escape(t)}(?!\w)", p) for t in terms) for p in parts)


def weekly_off_days() -> set[int]:
    """Which weekdays (0=Monday..6=Sunday) count as the weekly off, for the dashboard's
    'previous working day' window. Admin-configurable (Setup), not hardcoded."""
    raw = get(WEEKLY_OFF_DAYS_KEY)
    if not raw:
        return set(DEFAULT_WEEKLY_OFF_DAYS)
    try:
        return {int(d) for d in raw.split(",") if d.strip()}
    except ValueError:
        return set(DEFAULT_WEEKLY_OFF_DAYS)


def set_weekly_off_days(days: set[int], updated_by=None):
    bad = [d for d in days if d not in range(7)]
    if bad:
        raise ValueError(f"Invalid weekday(s): {bad}")
    set_value(WEEKLY_OFF_DAYS_KEY, ",".join(str(d) for d in sorted(days)), updated_by)

_value_cache: dict = {}
_value_cache_at: dict = {}


def get(key, default=None):
    now = time.time()
    if key in _value_cache and now - _value_cache_at.get(key, 0) < TTL:
        return _value_cache[key]
    with db.cursor() as cur:
        cur.execute("SELECT value FROM app_config WHERE key = %s", (key,))
        row = cur.fetchone()
    value = row["value"] if row else default
    _value_cache[key] = value
    _value_cache_at[key] = now
    return value


def set_value(key, value, updated_by=None):
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO app_config (key, value, updated_by) VALUES (%s, %s, %s) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now(), updated_by = EXCLUDED.updated_by",
            (key, value, updated_by))
    _value_cache[key] = value
    _value_cache_at[key] = time.time()


# Every field an order can carry - the canonical list used both for admin's
# unrestricted access and to validate the Permissions screen's role x field matrix.
ALL_ORDER_FIELDS = frozenset({
    "order_received_date", "order_via_key", "submission_type_key", "dc_inv_no",
    "shipping_location", "detailed_remarks", "ready_by_person_key", "colour_making_person_key",
    "delivery_status_key", "material_delivery_datetime", "delivered_by_person_key", "delivered_by_detail", "cartage",
    "date_of_receiving", "payment_status_key", "amount_received",
})

_perm_cache: "dict | None" = None
_perm_cache_at = 0.0


def editable_fields_for_role(role: str) -> set:
    if role == "admin":  # super-user: every field, on every screen
        return set(ALL_ORDER_FIELDS)
    global _perm_cache, _perm_cache_at
    now = time.time()
    if _perm_cache is None or now - _perm_cache_at > TTL:
        with db.cursor() as cur:
            cur.execute("SELECT role, field_name FROM role_field_permissions WHERE editable")
            rows = cur.fetchall()
        m: dict = {}
        for r in rows:
            m.setdefault(r["role"], set()).add(r["field_name"])
        _perm_cache = m
        _perm_cache_at = now
    return _perm_cache.get(role, set())


# The order fields a person may set follow the O2D screens they hold (their role is not asked): each screen brings the fields set for it
# under Setup > Role permissions, so one person can work on several screens (e.g. Shop Dispatch and Godown Dispatch) with the rights of both.
PAGE_FIELD_ROLE = {"o2d_shop": "shop", "o2d_godown": "godown", "o2d_shop_dispatch": "shop_dispatch",
                   "o2d_godown_dispatch": "godown_dispatch", "o2d_receiving": "receiving"}


def editable_fields_for_user(user) -> set:
    if user["role"] == "admin":
        return set(ALL_ORDER_FIELDS)
    from . import access
    held = access.effective_access(user)
    if held.get("o2d_manage") == "edit":     # "O2D - Manage orders": every field, like an admin
        return set(ALL_ORDER_FIELDS)
    out: set = set()
    for page, screen_role in PAGE_FIELD_ROLE.items():
        if held.get(page) == "edit":
            out |= editable_fields_for_role(screen_role)
    return out


def cleanup_enabled() -> bool:
    """The 11 PM clean-up (fully closed orders drop off the dashboards each night). Off unless an admin switches it on under Setup > Module settings."""
    try:
        return int(float(get("o2d_cleanup_enabled") or 0)) == 1
    except (TypeError, ValueError):
        return False


def all_field_permissions() -> list:
    """Every (role, field_name, editable) row, for the admin Permissions screen."""
    with db.cursor() as cur:
        cur.execute("SELECT role, field_name, editable FROM role_field_permissions ORDER BY role, field_name")
        return cur.fetchall()


def set_field_permission(role: str, field_name: str, editable: bool):
    global _perm_cache
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO role_field_permissions (role, field_name, editable) VALUES (%s, %s, %s) "
            "ON CONFLICT (role, field_name) DO UPDATE SET editable = EXCLUDED.editable",
            (role, field_name, editable))
    _perm_cache = None  # invalidate; next read repopulates


# ---- view access for roles with no built-in operational workflow (cashier, accounts,
# cartage, ...): a pure admin-controlled on/off switch, defaulting to no access.
_view_cache: "dict | None" = None
_view_cache_at = 0.0


def can_view_all_orders(role: str) -> bool:
    global _view_cache, _view_cache_at
    now = time.time()
    if _view_cache is None or now - _view_cache_at > TTL:
        with db.cursor() as cur:
            cur.execute("SELECT role, can_view FROM role_view_access")
            _view_cache = {r["role"]: r["can_view"] for r in cur.fetchall()}
        _view_cache_at = now
    return bool(_view_cache.get(role, False))


def all_view_access() -> list:
    """Every (role, can_view) row, for the admin Permissions screen."""
    with db.cursor() as cur:
        cur.execute("SELECT role, can_view FROM role_view_access ORDER BY role")
        return cur.fetchall()


def set_view_access(role: str, can_view: bool):
    global _view_cache
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO role_view_access (role, can_view) VALUES (%s, %s) "
            "ON CONFLICT (role) DO UPDATE SET can_view = EXCLUDED.can_view",
            (role, can_view))
    _view_cache = None
