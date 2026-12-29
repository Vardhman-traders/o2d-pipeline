"""Who may see and change what. Everything role-related lives here so it is easy to audit."""

from . import config

ORDER_ROLES = {"shop", "godown", "shop_dispatch", "godown_dispatch", "receiving"}
# Roles with no built-in operational workflow. "No access" is the default for them,
# not a permanent rule - admin can grant read-only visibility to any of these from
# Setup -> Permissions (role_view_access table). "admin" itself always sees everything
# regardless (see VISIBILITY below); "legacy" is disabled-login historical accounts,
# never assignable.
NO_ACCESS_ROLES = {"admin", "cashier", "accounts", "cartage", "legacy",
                   # people who work in the other modules (Delegation, Purchase) and have no order screens
                   "staff", "manager", "purchase_godown", "purchase_shop", "runner"}
ALL_ROLES = ORDER_ROLES | NO_ACCESS_ROLES

_DISPATCH = {"delivery_status_key", "material_delivery_datetime", "delivered_by_person_key", "cartage"}
_RECEIVING = {"date_of_receiving", "payment_status_key", "amount_received"}

# Historical default / seed data for the role_field_permissions table (migration 006).
# No longer read at request time - app/main.py's _check_editable() now calls
# config.editable_fields_for_role(), which is DB-backed and editable from the admin
# dashboard's Setup -> Permissions screen. Kept here as the documented starting point.
EDITABLE_FIELDS = {
    "shop": {"order_received_date", "order_via_key", "submission_type_key", "dc_inv_no",
             "shipping_location", "detailed_remarks"},
    "godown": {"ready_by_person_key", "colour_making_person_key", "delivery_status_key"},
    "godown_dispatch": _DISPATCH,
    "shop_dispatch": _DISPATCH | _RECEIVING,
    "receiving": _RECEIVING,
}

CREATE_ORDER_ROLES = {"shop", "admin"}

# Dropdown lookups: which roles may read and add values (the dropdown they fill in).
LOOKUP_ACCESS = {
    "channels": {"shop"},
    "submission-types": {"shop"},
    "delivery-statuses": {"godown", "shop_dispatch", "godown_dispatch"},
    # godown included so its Mat. Payment Status field (Setup -> Permissions can grant
    # payment_status_key to godown) has a list to read from, if admin turns it on.
    "payment-statuses": {"shop_dispatch", "godown_dispatch", "godown", "receiving"},
}

# People lists (include phone numbers): which roles may read/add each kind.
PEOPLE_ACCESS = {
    "ready_by": {"godown"},
    "colour_making": {"godown"},
    "delivery": {"shop_dispatch", "godown_dispatch"},
}


def can_access(user, allowed_roles) -> bool:
    """True for anyone in allowed_roles, or for admin, always - admin is a
    super-user: same powers as every operating role, on every screen."""
    return user["role"] == "admin" or user["role"] in allowed_roles

# Order visibility. Expressions use aliases: o = fact_orders, ds = dim_delivery_status,
# st = dim_submission_type. %s is the user's user_key (repeated where needed).
_OPEN = "(o.material_delivery_datetime IS NULL OR o.date_of_receiving_key IS NULL OR o.payment_status_key IS NULL)"
_STATUS = "lower(btrim(ds.status_name))"
# With the 11 PM clean-up switched on (Setup > Module settings, off by default) fully closed orders stay listed only until it: closed (updated)
# after the most recent 11 PM IST. Switched off, they stay on the dashboards until they are archived.
_CLEANUP_SQL = ("o.last_updated_at > ((date_trunc('day', now() AT TIME ZONE 'Asia/Kolkata') + interval '23 hours' - "
                "CASE WHEN (now() AT TIME ZONE 'Asia/Kolkata')::time >= time '23:00' THEN interval '0 hours' "
                "ELSE interval '1 day' END) AT TIME ZONE 'Asia/Kolkata')")


def since_cleanup_sql() -> str:
    return _CLEANUP_SQL if config.cleanup_enabled() else "TRUE"


_CLOSED = "(o.material_delivery_datetime IS NOT NULL AND o.date_of_receiving_key IS NOT NULL AND o.payment_status_key IS NOT NULL)"
NOT_CANCELLED = "(NOT o.is_cancelled AND COALESCE(lower(btrim(st.type_name)), '') <> 'cancelled')"
# Which orders a SCREEN lists. This is about the screen, never about who is looking: anyone who holds the page sees every order the
# screen's rule picks, whoever logged it or touched it last. (A screen's lists are cut down further by the order rules in o2d_screens.)
def screen_filter(screen: str) -> str:
    since = since_cleanup_sql()
    return {
        # waiting for godown work (no delivery status yet) or sent on by the godown and still waiting to be dispatched ("under processing")
        "godown": ("((o.delivery_status_key IS NULL AND COALESCE(lower(btrim(st.type_name)), '') <> 'cancelled')"
                   " OR (o.delivery_status_key IS NOT NULL AND o.material_delivery_datetime IS NULL))"),
        # Shop Dispatch & Receiving: statuses that "go to" the shop side, not fully closed (and the closed ones, until the clean-up if it is on)
        "shop_dispatch": f"(ds.dispatch_route = 'shop' AND ({_OPEN} OR {since}))",
        # Godown Dispatch: statuses that "go to" the godown side, not fully closed
        "godown_dispatch": f"(ds.dispatch_route = 'godown' AND {_OPEN})",
        # Godown Receiving: delivered godown-side orders still missing receiving details, plus the received ones (until the clean-up if it is on)
        "receiving": ("(o.material_delivery_datetime IS NOT NULL AND ds.dispatch_route IS DISTINCT FROM 'shop'"
                      f" AND (o.date_of_receiving_key IS NULL OR o.payment_status_key IS NULL OR {since}))"),
    }[screen]


# TEMPORARY test guard (remove before go-live): accounts named test_* only ever see, and may only
# create, orders whose DC/Inv no starts with TEST-. Keeps testing away from real orders.
TEST_USER_PREFIX = "test_"
TEST_DC_PREFIX = "TEST-"


def is_test_user(user):
    return user["username"].startswith(TEST_USER_PREFIX)


def visibility(user, archived=None):
    """(sql, params) restricting orders to those this user may see. Deny by default.

    There is no role-level filter: admin, and anyone who holds an order page (any O2D screen or Dashboard page) or whose role was switched
    on under Setup > View access, sees every order. Which orders a particular screen lists is that screen's rule (SCREEN_FILTERS).

    archived: only meaningful for admin and "O2D - Manage orders" - None/False means "active only" (everyone
    else's behavior, unconditionally); True means "archived only", for the admin
    dashboard's Current/Archive toggle. Nobody else can ever see archived orders,
    regardless of this argument - operating screens never pass it.
    """
    if not _sees_orders(user):
        return "FALSE", []
    sql = "TRUE"
    if is_test_user(user):
        sql = f"upper(o.dc_inv_no) LIKE '{TEST_DC_PREFIX}%%'"
    from . import access  # late: access imports this module

    if archived and access.can_use(user, "o2d_manage"):
        archived_clause = "o.archived_at IS NOT NULL"
    else:
        archived_clause = "o.archived_at IS NULL"
    return f"{archived_clause} AND ({sql})", []


def _sees_orders(user) -> bool:
    if user["role"] == "admin" or config.can_view_all_orders(user["role"]):
        return True
    from . import access  # late: access imports this module

    return bool(access.effective_pages(user) & set(access.ORDER_PAGES))
