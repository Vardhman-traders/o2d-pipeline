"""Code Blue API. Run: uvicorn app.main:app"""
import mimetypes
import os
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from psycopg2 import errors as pgerr
from psycopg2.extras import Json
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import (access, admin, admin_tools, attachments, auth, challans, checklist, config, db, delegation, expenses, module_admin, o2d_cartage,
               o2d_cashier, o2d_reports, o2d_screens, payment_merge, payments, purchase, decor, attendance, attendance_pdf, doc_check, reconcile, roles, data_tools,
               timeline, doc_numbers, whatsapp, daily_reports, notify, shell, vault_delete, vault_export)


@asynccontextmanager
async def lifespan(app):
    auth.check_config()
    db.init_pool()
    scheduler = daily_reports.start_scheduler()   # 7:00 PM IST delivery reports (VT_SCHEDULER=off disables)
    att_jobs = attendance.start_scheduler()       # WhatsApp retries every 5 min + the daily auto check-out
    yield
    for s in (scheduler, att_jobs):
        if s:
            s.stop()
    db.close_pool()


# API docs are a map of the system: only expose them when explicitly asked (ENABLE_DOCS=1).
_docs = os.environ.get("ENABLE_DOCS") == "1"
app = FastAPI(title="Code Blue API", lifespan=lifespan,
              docs_url="/docs" if _docs else None, redoc_url=None,
              openapi_url="/openapi.json" if _docs else None)
# The screens' JSON (lists of orders / payments) and the large page + vendor scripts shrink 5-10x compressed, which is most of the wait on
# shop / godown phones on mobile data. Level 6: nearly the size of 9 for much less CPU on the small instance.
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)

CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data: https://*.r2.cloudflarestorage.com; "   # order photos (signed R2 links)
       "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")

mimetypes.add_type("font/woff2", ".woff2")   # Python's own list lacks it, on Render too

# The Payments / Delegation / Purchase screens keep their original look, which uses Tailwind, Chart.js, jsPDF, SheetJS and
# Font Awesome. The scripts are served from this app (static/vendor), so script-src stays "self"; only stylesheets and fonts
# may come from the two CDNs that host Font Awesome and Google Fonts.
MODULE_PATHS = ("/payments", "/delegation", "/purchase", "/decor", "/attendance")
CSP_MODULE = ("default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com "
              "https://fonts.googleapis.com; "
              "font-src 'self' https://cdnjs.cloudflare.com https://fonts.gstatic.com data:; "
              "img-src 'self' data: blob: https://*.r2.cloudflarestorage.com; connect-src 'self'; frame-ancestors 'none'; "
              "base-uri 'none'; form-action 'self'")

CSP_INLINE = CSP.replace("script-src 'self'", "script-src 'self' 'unsafe-inline'").replace(
    "style-src 'self'", "style-src 'self' 'unsafe-inline'").replace(
    "img-src 'self' data:", "img-src 'self' data: blob:")


@app.middleware("http")
async def security_headers(request, call_next):
    timeline.set_client_ip(request)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    # The O2D screens (static/sales) ship their own inline script/style, kept as originally written;
    # only that path gets the relaxed policy. TODO: move to external files, then drop this.
    path = request.url.path
    response.headers["Content-Security-Policy"] = (CSP_MODULE if path.startswith(MODULE_PATHS) else
                                                   CSP_INLINE if path.startswith("/sales") else CSP)
    if request.url.path.startswith(("/app/", "/auth", "/admin", "/access", "/orders", "/lookups", "/people", "/links",
                                    "/o2d", "/sales", "/payments", "/delegation", "/checklist", "/purchase", "/decor", "/attendance")):
        response.headers["Cache-Control"] = "no-store"
    elif path.endswith(".woff2"):   # the version is in the file name, so a browser may keep it for good
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif request.url.path.endswith((".js", ".css")):
        # No build-time hashing on these files, so without this a browser can keep running JS/CSS from
        # before the latest deploy. no-cache still allows a fast 304, it just forces revalidation first.
        response.headers["Cache-Control"] = "no-cache"
    return response

LOOKUPS = config.LOOKUPS  # shared with admin.py's CRUD over the same tables
PERSON_ROLES = Literal["ready_by", "colour_making", "delivery"]
ANY_ORDER_ROLE = auth.require_roles(*roles.ORDER_ROLES)
# Read-only: lets admin view every order (roles.VISIBILITY["admin"] = unrestricted),
# without touching write access - admin has no entry in EDITABLE_FIELDS, so
# create/update stay blocked regardless of which dependency guards the route.
# admin, cashier, accounts, cartage all get read-only order visibility (roles.VISIBILITY);
# none of them can actually write anything (no role_field_permissions rows), so including
# them here only ever grants viewing, whichever write endpoint this guards.
ANY_ORDER_ROLE_OR_ADMIN = auth.require_roles(*roles.ORDER_ROLES, "admin", "cashier", "accounts", "cartage")


def date_key(d: Optional[date]) -> Optional[int]:
    return int(d.strftime("%Y%m%d")) if d else None


# ---------------------------------------------------------------- auth
class LoginIn(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=200)


class ChangePasswordIn(BaseModel):
    current_password: str = Field(max_length=200)
    new_password: str = Field(min_length=10, max_length=200)


@app.get("/health")
def health():
    with db.cursor() as cur:
        cur.execute("SELECT 1")
    return {"ok": True}


@app.post("/auth/login")
def login(body: LoginIn, request: Request):
    ip = request.client.host if request.client else None
    auth.check_not_locked(body.username, ip)
    user = auth.authenticate(body.username, body.password)
    if not user:
        auth.record_failure(body.username, ip)
        raise HTTPException(401, "Invalid username or password")
    auth.clear_failures(body.username, ip)
    return {"access_token": auth.make_token(user), "token_type": "bearer",
            "must_change_password": user["must_change_password"],
            "user": {"username": user["username"], "role": user["role"],
                     "display_name": user["display_name"]}}


@app.get("/auth/me")
def me(user=Depends(auth.current_user)):
    # editable_fields lets the front end show/hide fields based on whatever admin
    # has actually granted this role in Setup -> Permissions, instead of a
    # hardcoded assumption baked into the UI.
    return {**user, "editable_fields": sorted(config.editable_fields_for_user(user)),
            # pages this person may open; the portal and the O2D screens build their menus from this
            "pages": sorted(access.effective_pages(user)),
            "view_only_pages": sorted(k for k, v in access.effective_access(user).items() if v == "view"),
            "o2d_views": access.o2d_screens_for(user), "modules": access.modules_for(user)}


@app.post("/auth/change-password")
def change_password(body: ChangePasswordIn, user=Depends(auth.current_user)):
    if body.new_password == body.current_password:
        raise HTTPException(422, "New password must differ from the current one")
    with db.cursor() as cur:
        cur.execute("SELECT password_hash FROM dim_user WHERE user_key = %s", (user["user_key"],))
        if not auth.verify_password(body.current_password, cur.fetchone()["password_hash"]):
            raise HTTPException(401, "Current password is incorrect")
        cur.execute("UPDATE dim_user SET password_hash = %s, must_change_password = false WHERE user_key = %s",
                    (auth.hash_password(body.new_password), user["user_key"]))
    return {"ok": True}


# ---------------------------------------------------------------- lookups
class NameIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def clean(cls, v):
        v = " ".join(v.split())
        if not v:
            raise ValueError("name must not be blank")
        return v


def _lookup(kind, user):
    if kind not in LOOKUPS or not roles.can_access(user, roles.LOOKUP_ACCESS[kind]):
        # same answer for unknown and forbidden, so nothing is revealed
        raise HTTPException(404, "Unknown lookup")
    return LOOKUPS[kind]


@app.get("/lookups/{kind}")
def list_lookup(kind: str, user=Depends(ANY_ORDER_ROLE_OR_ADMIN)):
    table, key, name = _lookup(kind, user)
    with db.cursor() as cur:
        cur.execute(f"SELECT {key} AS key, {name} AS name FROM {table} ORDER BY lower({name})")
        return cur.fetchall()


@app.post("/lookups/{kind}")
def get_or_create_lookup(kind: str, body: NameIn, user=Depends(ANY_ORDER_ROLE_OR_ADMIN)):
    """Return the existing value (matched ignoring case/spacing) or create it."""
    table, key, name = _lookup(kind, user)
    with db.cursor() as cur:
        cur.execute(
            f"INSERT INTO {table} ({name}) VALUES (%s) "
            f"ON CONFLICT (lower(btrim({name}))) DO NOTHING RETURNING {key} AS key, {name} AS name",
            (body.name,))
        row = cur.fetchone()
        created = row is not None
        if not created:
            cur.execute(f"SELECT {key} AS key, {name} AS name FROM {table} "
                        f"WHERE lower(btrim({name})) = lower(%s)", (body.name,))
            row = cur.fetchone()
    return {**row, "created": created}


class PersonIn(BaseModel):
    full_name: str = Field(min_length=1, max_length=150)
    person_role: PERSON_ROLES
    phone_number: Optional[str] = Field(default=None, max_length=30)

    @field_validator("full_name")
    @classmethod
    def clean(cls, v):
        v = " ".join(v.split())
        if not v:
            raise ValueError("full_name must not be blank")
        return v


def _check_people_role(person_role, user):
    if not roles.can_access(user, roles.PEOPLE_ACCESS[person_role]):
        raise HTTPException(403, "Your role is not allowed to use this list")


@app.get("/people")
def list_people(role: PERSON_ROLES, user=Depends(ANY_ORDER_ROLE_OR_ADMIN)):
    _check_people_role(role, user)
    with db.cursor() as cur:
        cur.execute("SELECT person_key AS key, full_name, phone_number, person_role FROM dim_person "
                    "WHERE person_role = %s ORDER BY sort_order, lower(full_name)", (role,))
        return cur.fetchall()


@app.post("/people")
def get_or_create_person(body: PersonIn, user=Depends(ANY_ORDER_ROLE_OR_ADMIN)):
    _check_people_role(body.person_role, user)
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO dim_person (full_name, phone_number, person_role) VALUES (%s, %s, %s) "
            "ON CONFLICT (lower(btrim(full_name)), person_role) DO NOTHING "
            "RETURNING person_key AS key, full_name, phone_number, person_role",
            (body.full_name, body.phone_number, body.person_role))
        row = cur.fetchone()
        created = row is not None
        if not created:
            cur.execute(
                "SELECT person_key AS key, full_name, phone_number, person_role FROM dim_person "
                "WHERE lower(btrim(full_name)) = lower(%s) AND person_role = %s",
                (body.full_name, body.person_role))
            row = cur.fetchone()
    return {**row, "created": created}


# ---------------------------------------------------------------- orders
ORDER_FROM = """
FROM fact_orders o
JOIN dim_date d ON d.date_key = o.order_received_date_key
LEFT JOIN dim_date rd ON rd.date_key = o.date_of_receiving_key
LEFT JOIN dim_order_channel c ON c.channel_key = o.order_via_key
LEFT JOIN dim_submission_type st ON st.submission_type_key = o.submission_type_key
LEFT JOIN dim_delivery_status ds ON ds.status_key = o.delivery_status_key
LEFT JOIN dim_payment_status ps ON ps.payment_status_key = o.payment_status_key
LEFT JOIN dim_person rp ON rp.person_key = o.ready_by_person_key
LEFT JOIN dim_person cp ON cp.person_key = o.colour_making_person_key
LEFT JOIN dim_person dp ON dp.person_key = o.delivered_by_person_key
LEFT JOIN dim_user cu ON cu.user_key = o.created_by_user_key
LEFT JOIN dim_user lu ON lu.user_key = o.last_updated_by_user_key
"""

ORDER_SELECT = """
SELECT o.order_key, o.sl_no, o.dc_inv_no,
       d.full_date AS order_received_date,
       o.order_via_key, c.channel_name AS order_via,
       o.submission_type_key, st.type_name AS submission_type,
       o.delivery_status_key, ds.status_name AS delivery_status, ds.dispatch_route,
       CASE WHEN st.bill_series IN ('sales_return_challan', 'sales_return_invoice', 'goods_return') THEN 'subtract' ELSE ds.amount_effect END AS amount_effect,
       o.ready_by_person_key, rp.full_name AS ready_by,
       o.colour_making_person_key, cp.full_name AS colour_making_by,
       o.delivered_by_person_key, dp.full_name AS delivered_by, dp.phone_number AS delivered_by_phone,
       o.payment_status_key, ps.status_name AS payment_status,
       cu.display_name AS created_by, lu.display_name AS last_updated_by,
       o.shipping_location, o.detailed_remarks, o.timestamp_created,
       o.material_delivery_datetime, rd.full_date AS date_of_receiving,
       o.last_updated_at, o.amount_received, o.cartage, o.is_cancelled, o.delivered_by_detail, o.bill_series,
       o.amount_locked_at, o.amount_locked_stage, o.cashier_confirmed_at
""" + ORDER_FROM

Money = Optional[Decimal]


class OrderFields(BaseModel):
    """Unknown fields are rejected (422) instead of silently ignored."""
    model_config = ConfigDict(extra="forbid")

    dc_inv_no: Optional[str] = Field(default=None, max_length=50)
    bill_series: Optional[Literal["challan", "invoice"]] = None   # which series a "Both" submission type is tagged to
    order_received_date: Optional[date] = None
    order_via_key: Optional[int] = None
    submission_type_key: Optional[int] = None
    delivery_status_key: Optional[int] = None
    ready_by_person_key: Optional[int] = None
    colour_making_person_key: Optional[int] = None
    delivered_by_person_key: Optional[int] = None
    delivered_by_detail: Optional[str] = Field(default=None, max_length=200)
    payment_status_key: Optional[int] = None
    shipping_location: Optional[str] = None
    detailed_remarks: Optional[str] = None
    material_delivery_datetime: Optional[datetime] = None
    date_of_receiving: Optional[date] = None
    amount_received: Money = Field(default=None, ge=0, max_digits=10, decimal_places=2)
    cartage: Money = Field(default=None, ge=0, max_digits=10, decimal_places=2)


class OrderIn(OrderFields):
    order_received_date: date  # required on create


class OrderPatch(OrderFields):
    pass


# The amount and the payment mode: entered at the shop as an advance, they are locked for everyone downstream (see apply_order_update).
AMOUNT_FIELDS = {"amount_received", "payment_status_key"}
AMOUNT_LOCKED_MESSAGE = ("The amount and payment mode of this order were entered at the shop and are locked. "
                         "The cashier can correct them until they are merged into Payments; after that only an admin can.")

PLAIN_COLUMNS = {
    "dc_inv_no", "bill_series", "order_via_key", "submission_type_key", "delivery_status_key",
    "ready_by_person_key", "colour_making_person_key", "delivered_by_person_key",
    "payment_status_key", "shipping_location", "detailed_remarks",
    "material_delivery_datetime", "amount_received", "cartage", "delivered_by_detail",
}
# is_cancelled is never client-writable: it follows the delivery status.
CANCELLED_SQL = ("COALESCE((SELECT lower(btrim(status_name)) = 'cancelled' "
                 "FROM dim_delivery_status WHERE status_key = %s), false)")


def _db_columns(fields: dict) -> dict:
    cols = {k: v for k, v in fields.items() if k in PLAIN_COLUMNS}
    if "order_received_date" in fields:
        cols["order_received_date_key"] = date_key(fields["order_received_date"])
    if "date_of_receiving" in fields:
        cols["date_of_receiving_key"] = date_key(fields["date_of_receiving"])
    return cols


def _check_editable(fields: dict, user):
    allowed = set(config.editable_fields_for_user(user))
    if "submission_type_key" in allowed:
        allowed.add("bill_series")   # the Challan / Invoice tag goes with the submission type
    denied = sorted(set(fields) - allowed)
    if denied:
        raise HTTPException(403, f"Your role ({user['role']}) may not set: {', '.join(denied)}")


def _check_test_dc(fields: dict, user):
    """Test accounts must tag their orders so they stay separate from real data."""
    if roles.is_test_user(user) and "dc_inv_no" in fields and \
            not (fields["dc_inv_no"] or "").upper().startswith(roles.TEST_DC_PREFIX):
        raise HTTPException(400, f"Test accounts must use a DC/Inv No starting with {roles.TEST_DC_PREFIX}")


def _check_doc_number(cur, user, fields: dict, before: dict | None = None):
    """Challan / Invoice numbers: digits only, no repeats inside their series (see doc_numbers.py). Only checked when
    the number, type or date is being set, so unrelated edits to an older order are never blocked."""
    if not ({"dc_inv_no", "submission_type_key", "order_received_date", "bill_series"} & set(fields)):
        return
    b = before or {}
    key = fields.get("submission_type_key", b.get("submission_type_key"))
    type_name = None
    if key is not None:
        cur.execute("SELECT type_name FROM dim_submission_type WHERE submission_type_key = %s", (key,))
        row = cur.fetchone()
        type_name = row["type_name"] if row else None
    doc_numbers.validate(cur, user, dc_no=fields.get("dc_inv_no", b.get("dc_inv_no")), type_name=type_name,
                         order_date=fields.get("order_received_date", b.get("order_received_date")),
                         own_order_key=b.get("order_key"), chosen=fields.get("bill_series", b.get("bill_series")))


def _fk_error(exc):
    detail = getattr(exc.diag, "message_detail", "") or ""
    return HTTPException(400, f"Invalid reference (id or date not found): {detail}")


@app.get("/orders")
def list_orders(
    delivery_status_key: Optional[int] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    q: Optional[str] = Query(default=None, max_length=100,
                             description="matches DC/Inv no or shipping location"),
    include_cancelled: bool = True,
    archived: Optional[bool] = Query(default=None, description="admin only: True shows archived orders instead of active ones"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user=Depends(ANY_ORDER_ROLE_OR_ADMIN),
):
    vis_sql, vis_params = roles.visibility(user, archived=archived)
    where, params = [vis_sql], list(vis_params)
    if delivery_status_key is not None:
        where.append("o.delivery_status_key = %s"); params.append(delivery_status_key)
    if date_from:
        where.append("d.full_date >= %s"); params.append(date_from)
    if date_to:
        where.append("d.full_date <= %s"); params.append(date_to)
    if q:
        where.append("(o.dc_inv_no ILIKE %s OR o.shipping_location ILIKE %s)")
        params += [f"%{q}%", f"%{q}%"]
    if not include_cancelled:
        where.append("NOT o.is_cancelled AND COALESCE(lower(btrim(st.type_name)), '') <> 'cancelled'")
    sql = ORDER_SELECT + " WHERE " + " AND ".join(where) + \
        " ORDER BY o.timestamp_created DESC, o.order_key DESC LIMIT %s OFFSET %s"
    with db.cursor() as cur:
        cur.execute(sql, params + [limit, offset])
        return cur.fetchall()


@app.get("/orders/{sl_no}")
def get_order(sl_no: int, archived: Optional[bool] = Query(default=None), user=Depends(ANY_ORDER_ROLE_OR_ADMIN)):
    vis_sql, vis_params = roles.visibility(user, archived=archived)
    with db.cursor() as cur:
        cur.execute(ORDER_SELECT + f" WHERE o.sl_no = %s AND {vis_sql}", [sl_no] + vis_params)
        row = cur.fetchone()
    if not row:  # missing and not-yours look identical
        raise HTTPException(404, "Order not found")
    return row


@app.post("/orders", status_code=201)
def create_order(body: OrderIn, user=Depends(auth.require_roles(*roles.CREATE_ORDER_ROLES))):
    return insert_order(body, user)


def insert_order(body: OrderIn, user, *, check_fields: bool = True, shop_advance: bool = False):
    """The one create path. check_fields=False is for callers that already gated the person another way
    (the O2D "missing number" entry, which is switched on per person under Setup > Access).
    shop_advance=True: the shop entered an advance (amount + payment mode) - the order is saved with it and the amount is locked."""
    fields = body.model_dump(exclude_unset=True)
    if check_fields:
        _check_editable({k: v for k, v in fields.items() if not (shop_advance and k in AMOUNT_FIELDS)}, user)
    _check_test_dc({"dc_inv_no": fields.get("dc_inv_no")} if roles.is_test_user(user) else {}, user)
    cols = _db_columns(fields)
    if shop_advance:
        cols.update(amount_locked_at=datetime.now(UTC), amount_locked_by_user_key=user["user_key"], amount_locked_stage="shop")
    cols["created_by_user_key"] = cols["last_updated_by_user_key"] = user["user_key"]
    names = list(cols)
    try:
        with db.cursor() as cur:
            # Serialise serial-number assignment so concurrent creates can't collide.
            cur.execute("SELECT pg_advisory_xact_lock(7001)")
            _check_doc_number(cur, user, fields)
            cur.execute("SELECT COALESCE(MAX(sl_no), 0) + 1 AS n FROM fact_orders")
            sl_no = cur.fetchone()["n"]
            cur.execute(
                f"INSERT INTO fact_orders (sl_no, timestamp_created, last_updated_at, {', '.join(names)}) "
                f"VALUES (%s, now(), now(), {', '.join(['%s'] * len(names))})",
                [sl_no] + [cols[n] for n in names])
            cur.execute(ORDER_SELECT + " WHERE o.sl_no = %s", (sl_no,))
            created = cur.fetchone()
            timeline.record_created(cur, created["order_key"], user)
            return created
    except pgerr.ForeignKeyViolation as e:
        raise _fk_error(e)


@app.patch("/orders/{sl_no}")
def update_order(sl_no: int, body: OrderPatch, archived: Optional[bool] = Query(default=None),
                  user=Depends(ANY_ORDER_ROLE_OR_ADMIN)):
    return save_order(sl_no, body, archived, user, allow_closed=access.can_use(user, "o2d_manage"))


def save_order(sl_no: int, body: OrderPatch, archived, user, allow_closed: bool = False, shop_advance: dict | None = None):
    """update_order for in-process callers. allow_closed lets an admin change a closed order (All orders > Edit); it is deliberately
    not something a request can ask for."""
    try:
        with db.cursor() as cur:
            return apply_order_update(cur, sl_no, body, archived, user, allow_closed=allow_closed, shop_advance=shop_advance)[1]
    except pgerr.ForeignKeyViolation as e:
        raise _fk_error(e)


CLOSED_MESSAGE = ("This order is closed (every stage is done), so it can no longer be edited here. "
                  "Only an admin, or someone given \"Manage orders\", can change it, from Dashboard > All orders.")


def is_closed(o: dict) -> bool:
    """All stages done: sent by the godown, dispatched, received and paid - the same rule as the 'Closed' stage of v_orders.
    A cancelled order is its own stage, not a closed one."""
    cancelled = bool(o.get("is_cancelled")) or (o.get("submission_type") or "").strip().lower() == "cancelled"
    return (not cancelled and o.get("delivery_status_key") is not None and o.get("material_delivery_datetime") is not None
            and o.get("date_of_receiving") is not None and o.get("payment_status_key") is not None)


def _shop_advance_change(before: dict, wanted: dict, user) -> tuple[dict, str]:
    """What the shop's edit form may do to the advance: (order fields to write, "lock" / "unlock" / "").
    The shop can add an advance to an order that has no amount yet, and change or remove it until the cashier has confirmed it; after that
    only the cashier (until it is merged into Payments) or an admin can. Repeating the saved values changes nothing."""
    amount, mode = wanted.get("amount_received"), wanted.get("payment_status_key")
    if before.get("amount_locked_at"):
        if amount == before["amount_received"] and mode == before["payment_status_key"]:
            return {}, ""
        if before.get("cashier_confirmed_at") and not access.can_use(user, "o2d_manage"):
            raise HTTPException(403, "The cashier has already confirmed this advance, so it can no longer be changed here. "
                                     "Ask the cashier to correct it (until it is merged into Payments) or an admin.")
        if not wanted:
            return {"amount_received": None, "payment_status_key": None}, "unlock"
        return {"amount_received": amount, "payment_status_key": mode}, ""
    if not wanted:
        return {}, ""
    if before["amount_received"] is not None or before["payment_status_key"] is not None:
        raise HTTPException(409, "This order already has an amount and payment mode from the receiving screen, so an advance cannot be added here.")
    return {"amount_received": amount, "payment_status_key": mode}, "lock"


def apply_order_update(cur, sl_no: int, body: OrderPatch, archived, user, allow_closed: bool = False, shop_advance: dict | None = None):
    """The one update path (permission, test-account, visibility and bill-number checks, the write and the order_event row) on a cursor
    the caller owns - so the bulk "Mark done" can save several orders in one transaction with exactly the single-order rules.
    shop_advance: the advance the shop edit form carries - None (the form says nothing about it), {} (no advance) or
    {amount_received, payment_status_key}. See _shop_advance_change.
    Returns (order before, order after)."""
    fields = body.model_dump(exclude_unset=True)
    _check_editable(fields, user)
    _check_test_dc(fields, user)
    if not fields:
        raise HTTPException(422, "No fields to update")
    if fields.get("order_received_date", True) is None:
        raise HTTPException(422, "order_received_date cannot be null")
    vis_sql, vis_params = roles.visibility(user, archived=archived)
    # Lock the row only if this user is allowed to see it.
    cur.execute(
        "SELECT o.order_key FROM fact_orders o "
        "LEFT JOIN dim_delivery_status ds ON ds.status_key = o.delivery_status_key "
        "LEFT JOIN dim_submission_type st ON st.submission_type_key = o.submission_type_key "
        f"WHERE o.sl_no = %s AND {vis_sql} FOR UPDATE OF o", [sl_no] + vis_params)
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "Order not found")
    cur.execute(ORDER_SELECT + " WHERE o.order_key = %s", (row["order_key"],))
    before = cur.fetchone()
    if not allow_closed and is_closed(before):   # a closed order is editable only by an admin from All orders (allow_closed)
        raise HTTPException(403, CLOSED_MESSAGE)
    if before.get("amount_locked_at") and not access.can_use(user, "o2d_manage"):
        # Entered at the shop: saving a form that merely repeats the locked values is fine, changing them is not.
        for k in AMOUNT_FIELDS & set(fields):
            if fields[k] != before[k]:
                raise HTTPException(403, AMOUNT_LOCKED_MESSAGE)
            del fields[k]
        if not fields and shop_advance is None:
            return before, before
    lock_sql, lock_params = "", []
    if shop_advance is not None:
        change, lock = _shop_advance_change(before, shop_advance, user)
        fields.update(change)
        if lock == "lock":
            lock_sql, lock_params = ", amount_locked_at = now(), amount_locked_by_user_key = %s, amount_locked_stage = 'shop'", [user["user_key"]]
        elif lock == "unlock":
            lock_sql = ", amount_locked_at = NULL, amount_locked_by_user_key = NULL, amount_locked_stage = NULL"
        if not fields:
            return before, before
    cols = _db_columns(fields)
    sets = [f"{c} = %s" for c in cols]
    params = list(cols.values())
    if "delivery_status_key" in fields:
        sets.append(f"is_cancelled = {CANCELLED_SQL}")
        params.append(fields["delivery_status_key"])
    _check_doc_number(cur, user, fields, before)
    cur.execute(
        f"UPDATE fact_orders SET {', '.join(sets)}{lock_sql}, last_updated_by_user_key = %s, "
        f"last_updated_at = now() WHERE order_key = %s",
        params + lock_params + [user["user_key"], row["order_key"]])
    cur.execute(ORDER_SELECT + " WHERE o.order_key = %s", (row["order_key"],))
    after = cur.fetchone()
    timeline.record_update(cur, row["order_key"], user, before, after)
    return before, after


@app.delete("/orders/{sl_no}")
def delete_order(sl_no: int, archived: bool | None = Query(default=None), admin=Depends(o2d_screens._may_delete_orders)):
    """Permanently removes the order (the admin, or a person given "Manage orders" at the level "Manage + delete"). Unlike cancelling (which keeps the row, just flagged), this
    cannot be undone - the row and its history are gone. A snapshot goes to admin_audit_log first,
    since that is the only record left of what existed."""
    vis_sql, vis_params = roles.visibility(admin, archived=archived)
    with db.cursor() as cur:
        cur.execute(f"SELECT o.order_key, o.dc_inv_no, d.full_date AS order_date FROM fact_orders o "
                    f"JOIN dim_date d ON d.date_key = o.order_received_date_key "
                    f"WHERE o.sl_no = %s AND {vis_sql}", [sl_no] + vis_params)
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "Order not found")
        cur.execute(
            "INSERT INTO admin_audit_log (admin_user_key, admin_username, action, target, details) "
            "VALUES (%s, %s, %s, %s, %s)",
            (admin["user_key"], admin["username"], "order.delete", str(sl_no),
             Json({"dc_inv_no": row["dc_inv_no"], "order_date": str(row["order_date"])})))
        cur.execute("DELETE FROM fact_orders WHERE order_key = %s", (row["order_key"],))
    return {"ok": True}


# ---------------------------------------------------------------- admin routes + portal pages
app.include_router(o2d_screens.router)
app.include_router(attachments.router)
app.include_router(doc_check.router)
app.include_router(o2d_cartage.router)
app.include_router(o2d_cashier.router)
app.include_router(payment_merge.router)
app.include_router(payments.router)
app.include_router(delegation.router)
app.include_router(checklist.router)
app.include_router(expenses.router)
app.include_router(challans.router)
app.include_router(purchase.router)
app.include_router(decor.router)
app.include_router(attendance.router)
app.include_router(attendance_pdf.router)
app.include_router(data_tools.router)
app.include_router(module_admin.router)
app.include_router(whatsapp.router)
app.include_router(notify.router)
app.include_router(daily_reports.router)
app.include_router(o2d_reports.router)
app.include_router(admin.router)
app.include_router(admin_tools.router)
app.include_router(reconcile.router)
if vault_export.enabled():   # off unless VAULT_EXPORT_ENABLED=1 and fully configured; otherwise these routes do not exist at all
    app.include_router(vault_export.router)
    if vault_delete.enabled():   # a second, separate switch (VAULT_DELETE_ENABLED=1) for the guarded delete
        app.include_router(vault_delete.router)
app.include_router(shell.router)
app.include_router(access.router)
app.include_router(access.public_router)
app.include_router(admin.public_router)
# Must be last: serves the login/portal pages for any path not matched above.
app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="portal")
