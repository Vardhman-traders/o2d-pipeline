"""Admin-only routes: members, dashboard numbers, Excel export, app links, audit log.
Also the /links route every logged-in user calls to see which apps they may open."""
import io
import re
from datetime import date, datetime, timedelta
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from psycopg2 import errors as pgerr
from psycopg2.extras import Json
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import access, auth, config, dashboard, db, roles, timeline

ADMIN = auth.require_roles("admin")
ANY_LOGGED_IN = auth.require_roles(*roles.ALL_ROLES)
router = APIRouter(prefix="/admin", tags=["admin"])
public_router = APIRouter(tags=["links"])

ASSIGNABLE_ROLES = sorted(roles.ALL_ROLES - {"legacy"})
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,39}$")
MAX_EXPORT_DAYS = 400


def audit(cur, admin, action, target=None, details=None):
    cur.execute("INSERT INTO admin_audit_log (admin_user_key, admin_username, action, target, details) "
                "VALUES (%s, %s, %s, %s, %s)",
                (admin["user_key"], admin["username"], action, target, Json(details) if details else None))


# ------------------------------------------------------------------ members
class NewUser(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str
    display_name: str = Field(min_length=1, max_length=150)
    role: str
    password: str = Field(min_length=10, max_length=200)

    @field_validator("username")
    @classmethod
    def _u(cls, v):
        v = v.strip().lower()
        if not USERNAME_RE.match(v):
            raise ValueError("username: 3-40 chars, lowercase letters, digits, . _ -")
        return v

    @field_validator("display_name")
    @classmethod
    def _d(cls, v):
        v = " ".join(v.split())
        if not v:
            raise ValueError("display_name must not be blank")
        return v


class EditUser(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: Optional[str] = Field(default=None, min_length=1, max_length=150)
    role: Optional[str] = None


class PasswordIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=10, max_length=200)


def _check_role(role):
    if role not in ASSIGNABLE_ROLES:
        raise HTTPException(422, f"Unknown role. Choose one of: {', '.join(ASSIGNABLE_ROLES)}")


@router.get("/roles")
def list_roles(admin=Depends(ADMIN)):
    return {"roles": ASSIGNABLE_ROLES, "order_roles": sorted(roles.ORDER_ROLES)}


@router.get("/users")
def list_users(admin=Depends(ADMIN)):
    with db.cursor() as cur:
        cur.execute("""
            SELECT u.user_key, u.username, u.display_name, u.role,
                   (u.password_hash = %s) AS disabled, u.must_change_password,
                   (SELECT count(*) FROM fact_orders o WHERE o.created_by_user_key = u.user_key) AS orders_created
            FROM dim_user u WHERE u.deleted_at IS NULL ORDER BY (u.password_hash = %s), u.role, u.username""",
                    (auth.DISABLED_HASH, auth.DISABLED_HASH))
        return cur.fetchall()


@router.post("/users", status_code=201)
def create_user(body: NewUser, admin=Depends(ADMIN)):
    _check_role(body.role)
    try:
        with db.cursor() as cur:
            cur.execute("INSERT INTO dim_user (username, password_hash, role, display_name, must_change_password) "
                        "VALUES (%s, %s, %s, %s, true) RETURNING user_key",
                        (body.username, auth.hash_password(body.password), body.role, body.display_name))
            key = cur.fetchone()["user_key"]
            audit(cur, admin, "user.create", body.username, {"role": body.role, "display_name": body.display_name})
    except pgerr.UniqueViolation:
        raise HTTPException(409, "That username already exists")
    return {"user_key": key}


def _get_user(cur, user_key):
    cur.execute("SELECT user_key, username, role, display_name FROM dim_user WHERE user_key = %s AND deleted_at IS NULL FOR UPDATE", (user_key,))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "User not found")
    return row


@router.patch("/users/{user_key}")
def edit_user(user_key: int, body: EditUser, admin=Depends(ADMIN)):
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(422, "Nothing to change")
    if "role" in changes:
        _check_role(changes["role"])
        if user_key == admin["user_key"] and changes["role"] != admin["role"]:
            raise HTTPException(400, "You cannot change your own role")
    if "display_name" in changes:
        changes["display_name"] = " ".join(changes["display_name"].split())
    with db.cursor() as cur:
        target = _get_user(cur, user_key)
        sets = ", ".join(f"{k} = %s" for k in changes)
        cur.execute(f"UPDATE dim_user SET {sets} WHERE user_key = %s", list(changes.values()) + [user_key])
        audit(cur, admin, "user.edit", target["username"],
              {"before": {k: target[k] for k in changes}, "after": changes})
    return {"ok": True}


@router.post("/users/{user_key}/reset-password")
def reset_password(user_key: int, body: PasswordIn, admin=Depends(ADMIN)):
    with db.cursor() as cur:
        target = _get_user(cur, user_key)
        cur.execute("UPDATE dim_user SET password_hash = %s, must_change_password = true WHERE user_key = %s",
                    (auth.hash_password(body.password), user_key))
        audit(cur, admin, "user.reset_password", target["username"])
    return {"ok": True}


@router.post("/users/{user_key}/disable")
def disable_user(user_key: int, admin=Depends(ADMIN)):
    if user_key == admin["user_key"]:
        raise HTTPException(400, "You cannot disable your own account")
    with db.cursor() as cur:
        target = _get_user(cur, user_key)
        cur.execute("UPDATE dim_user SET password_hash = %s WHERE user_key = %s", (auth.DISABLED_HASH, user_key))
        audit(cur, admin, "user.disable", target["username"])
    return {"ok": True}


def _unfinished_work(cur, user_key: int) -> list[str]:
    """What still waits for this person, in words with some examples. Empty: the member can be deleted."""
    out = []
    cur.execute("SELECT task_no || ' ' || left(description, 40) AS name, count(*) OVER () AS n FROM fact_task "
                "WHERE staff_user_key = %s AND status = 'Pending' ORDER BY task_key LIMIT 3", (user_key,))
    tasks = cur.fetchall()
    # a one-time checklist that was marked is finished; so is one whose end date has passed
    cur.execute("""SELECT c.title AS name, count(*) OVER () AS n FROM dim_checklist c LEFT JOIN dim_date e ON e.date_key = c.end_date_key
                   WHERE c.assignee_user_key = %s AND c.is_active AND (e.full_date IS NULL OR e.full_date >= (now() AT TIME ZONE 'Asia/Kolkata')::date)
                     AND (c.frequency <> 'Once' OR NOT EXISTS (SELECT 1 FROM fact_checklist_occurrence o WHERE o.checklist_key = c.checklist_key AND o.status <> 'Pending'))
                   ORDER BY lower(c.title) LIMIT 3""", (user_key,))
    for rows, what in ((tasks, "pending task(s) in Delegation"), (cur.fetchall(), "running checklist(s)")):
        if rows:
            n = rows[0]["n"]
            out.append(f"{n} {what} ({', '.join(r['name'] for r in rows)}{', ...' if n > len(rows) else ''})")
    return out


@router.delete("/users/{user_key}")
def delete_user(user_key: int, admin=Depends(ADMIN)):
    """Remove a member, e.g. someone who has left. Orders in their name are not blocked: they are reassigned to the
    admin doing the delete, each with a note in the order's timeline. The audit log keeps the old username.

    Other records (payments, expenses, tasks, checklists, purchases, VT Decor, challans ...) keep the person's name. When there are any, the
    account cannot leave the database, so it is hidden instead: signed out for good, in no list, no access left, its username free again.

    Refused, with the reason, while work is still waiting for this person: nobody else would see it any more."""
    if user_key == admin["user_key"]:
        raise HTTPException(400, "You cannot delete your own account")
    with db.cursor() as cur:
        target = _get_user(cur, user_key)
        waiting = _unfinished_work(cur, user_key)
        if waiting:
            raise HTTPException(409, f"{target['display_name'] or target['username']} cannot be deleted yet: " + " and ".join(waiting)
                                + ". Give this to someone else, finish it or delete it, then delete the member. To stop their sign-in right now, use Disable.")
        cur.execute("SELECT order_key FROM fact_orders WHERE created_by_user_key = %s OR last_updated_by_user_key = %s",
                    (user_key, user_key))
        order_keys = [r["order_key"] for r in cur.fetchall()]
        who = target["display_name"] or target["username"]
        title = f"Owner changed to {admin['display_name']}: {who} was removed from the portal"
        for ok in order_keys:
            cur.execute("INSERT INTO order_event (order_key, event_type, title, by_user_key, by_name, by_role, by_ip) "
                        "VALUES (%s, 'reassigned', %s, %s, %s, %s, %s)",
                        (ok, title[:120], admin["user_key"], admin["display_name"], admin["role"], timeline.client_ip()))
        cur.execute("UPDATE fact_orders SET created_by_user_key = %s WHERE created_by_user_key = %s",
                    (admin["user_key"], user_key))
        cur.execute("UPDATE fact_orders SET last_updated_by_user_key = %s WHERE last_updated_by_user_key = %s",
                    (admin["user_key"], user_key))
        cur.execute("UPDATE admin_audit_log SET admin_user_key = %s WHERE admin_user_key = %s",  # admin_username still names them
                    (admin["user_key"], user_key))
        cur.execute("UPDATE import_batch SET created_by_user_key = %s WHERE created_by_user_key = %s",
                    (admin["user_key"], user_key))
        # their attendance employee is "Removed" with them (the attendance history stays); unlinked, so the name can be used again
        cur.execute("UPDATE dim_att_employee SET is_active = false, user_key = NULL WHERE user_key = %s", (user_key,))
        kept = False
        try:
            with db.cursor() as inner:      # a savepoint: refused when any other record still names them
                inner.execute("DELETE FROM dim_user WHERE user_key = %s", (user_key,))
        except pgerr.ForeignKeyViolation:
            kept = True
            for table in ("user_page_access", "access_request", "app_notification"):
                cur.execute(f"DELETE FROM {table} WHERE user_key = %s", (user_key,))
            cur.execute("UPDATE dim_user SET deleted_at = now(), password_hash = %s, username = left(username, 80) || ' (removed ' || user_key || ')' "
                        "WHERE user_key = %s", (auth.DISABLED_HASH, user_key))
        audit(cur, admin, "user.delete", target["username"], {"orders_reassigned_to_admin": len(order_keys), "name_kept_on_old_records": kept})
    note = (f"{len(order_keys)} order(s) that were in {who}'s name now belong to you ({admin['display_name']})."
            if order_keys else "They had no orders.")
    if kept:
        note += " Their name stays on the older entries they made (payments, tasks, checklists and so on)."
    return {"ok": True, "orders_reassigned": len(order_keys), "note": note}


# ------------------------------------------------------------------ dashboard
def _range(date_from, date_to):
    with db.cursor() as cur:
        today = dashboard.today_ist(cur)
    date_to = date_to or today
    date_from = date_from or (date_to - timedelta(days=29))
    if date_from > date_to:
        raise HTTPException(422, "date_from must not be after date_to")
    if (date_to - date_from).days > MAX_EXPORT_DAYS:
        raise HTTPException(422, f"Choose a range of at most {MAX_EXPORT_DAYS} days")
    return date_from, date_to


@router.get("/dashboard")
def get_dashboard(
    date_from: date | None = None, date_to: date | None = None,
    stage: list[str] | None = Query(default=None), channel: list[str] | None = Query(default=None),
    submission_type: list[str] | None = Query(default=None),
    delivery_status: list[str] | None = Query(default=None),
    payment_status: list[str] | None = Query(default=None), ready_by: list[str] | None = Query(default=None),
    colour_making_by: list[str] | None = Query(default=None),
    delivered_by: list[str] | None = Query(default=None),
    created_by: list[str] | None = Query(default=None), bill_kind: list[str] | None = Query(default=None),
    sale_kind: list[str] | None = Query(default=None), viewer=Depends(access.require_page("dashboard_overview")),
):
    date_from, date_to = _range(date_from, date_to)
    filters = {"stage": stage, "channel": channel, "submission_type": submission_type,
               "delivery_status": delivery_status, "payment_status": payment_status, "ready_by": ready_by,
               "colour_making_by": colour_making_by, "delivered_by": delivered_by, "created_by": created_by,
               "bill_kind": bill_kind, "sale_kind": sale_kind}
    return dashboard.build(date_from, date_to, filters)


# Backs the dashboard's "click a bar to see the orders" drill-down. date_from/date_to
# scope it to the selected period (or omit both for the pipeline chart, which is
# always "right now" regardless of period); stage and the hour range narrow further.
@router.get("/orders")
def admin_list_orders(
    date_from: Optional[date] = None, date_to: Optional[date] = None,
    stage: Optional[str] = Query(default=None, description="one stage, or several comma-separated"),
    min_hours: Optional[float] = None, max_hours: Optional[float] = None,
    limit: int = Query(default=200, ge=1, le=500), viewer=Depends(access.require_page(*access.DASHBOARD_PAGES)),
):
    where, params = ["1=1"], []
    if date_from:
        where.append("order_date >= %s"); params.append(date_from)
    if date_to:
        where.append("order_date <= %s"); params.append(date_to)
    if stage:
        stages = [s.strip() for s in stage.split(",") if s.strip()]
        where.append("stage = ANY(%s)"); params.append(stages)
    if min_hours is not None:
        where.append("hours_to_deliver >= %s"); params.append(min_hours)
    if max_hours is not None:
        where.append("hours_to_deliver < %s"); params.append(max_hours)
    with db.cursor() as cur:
        cur.execute(f"""
            SELECT sl_no, dc_inv_no, order_date, stage, delivery_status, channel, submission_type,
                   shipping_location, amount_received, cartage, hours_to_deliver, created_by
            FROM v_orders WHERE {' AND '.join(where)}
            ORDER BY order_date DESC, sl_no DESC LIMIT %s""", params + [limit])
        return cur.fetchall()


# ------------------------------------------------------------------ Excel export
EXPORT_COLUMNS = [  # (header, view column, width)
    ("Sl No", "sl_no", 8), ("DC / Inv No", "dc_inv_no", 14), ("Order date", "order_date", 12),
    ("Order via", "channel", 12), ("Submission type", "submission_type", 24), ("Stage", "stage", 18),
    ("Delivery status", "delivery_status", 18), ("Ready by", "ready_by", 16),
    ("Colour making by", "colour_making_by", 16), ("Delivered by", "delivered_by", 22),
    ("Delivered-by phone", "delivered_by_phone", 15), ("Payment status", "payment_status", 20),
    ("Amount received (Rs)", "amount_received", 14), ("Cartage (Rs)", "cartage", 12),
    ("Hours to deliver", "hours_to_deliver", 12), ("Shipping location", "shipping_location", 30),
    ("Remarks", "detailed_remarks", 34), ("Logged at (IST)", "timestamp_created", 18),
    ("Material delivered (IST)", "material_delivery_datetime", 18), ("Date received", "date_of_receiving", 12),
    ("Created by", "created_by", 14), ("Last updated by", "last_updated_by", 14),
    ("Last updated (IST)", "last_updated_at", 18), ("Cancelled", "is_cancelled", 10),
]
IST_COLS = {"timestamp_created", "material_delivery_datetime", "last_updated_at"}


@router.get("/export.xlsx")
def export_xlsx(date_from: date, date_to: date, viewer=Depends(access.require_page("dashboard_overview"))):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from zoneinfo import ZoneInfo

    date_from, date_to = _range(date_from, date_to)
    ist = ZoneInfo(dashboard.IST)
    with db.cursor() as cur:
        cur.execute(f"SELECT {', '.join(c for _, c, _ in EXPORT_COLUMNS)} FROM v_orders "
                    "WHERE order_date BETWEEN %s AND %s ORDER BY order_date, sl_no", (date_from, date_to))
        rows = cur.fetchall()
        audit(cur, viewer, "export", f"{date_from} to {date_to}", {"rows": len(rows)})
    summary = dashboard.headline(date_from, date_to)

    wb = Workbook()
    ws = wb.active
    ws.title = "Orders"
    ws.append([h for h, _, _ in EXPORT_COLUMNS])
    head_fill = PatternFill("solid", fgColor="10263D")
    for i, (h, _, w) in enumerate(EXPORT_COLUMNS, 1):
        cell = ws.cell(row=1, column=i)
        cell.font, cell.fill = Font(bold=True, color="FFFFFF"), head_fill
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(i)].width = w
    for r in rows:
        line = []
        for _, col, _ in EXPORT_COLUMNS:
            v = r[col]
            if col in IST_COLS and isinstance(v, datetime):
                v = v.astimezone(ist).replace(tzinfo=None)
            elif col == "hours_to_deliver" and v is not None:
                v = round(float(v), 1)
            elif col in ("amount_received", "cartage") and v is not None:
                v = float(v)
            elif col == "is_cancelled":
                v = "Yes" if v else "No"
            line.append(v)
        ws.append(line)
        for c in ws[ws.max_row]:  # text that starts with "=" must stay text, never a formula
            if isinstance(c.value, str) and c.value.startswith("="):
                c.data_type = "s"
    fmt = {"order_date": "dd-mmm-yyyy", "date_of_receiving": "dd-mmm-yyyy",
           "timestamp_created": "dd-mmm-yy hh:mm", "material_delivery_datetime": "dd-mmm-yy hh:mm",
           "last_updated_at": "dd-mmm-yy hh:mm", "amount_received": "#,##0.00", "cartage": "#,##0.00",
           "hours_to_deliver": "0.0"}
    for i, (_, col, _) in enumerate(EXPORT_COLUMNS, 1):
        if col in fmt:
            for cell in ws.iter_cols(min_col=i, max_col=i, min_row=2, max_row=ws.max_row):
                for c in cell:
                    c.number_format = fmt[col]
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions

    s = wb.create_sheet("Summary")
    lines = [("Period", f"{date_from:%d-%b-%Y} to {date_to:%d-%b-%Y}"), ("Orders (excluding cancelled)", summary["orders"]),
             ("Cancelled", summary["cancelled"]), ("Delivered", summary["delivered"]),
             ("Fully closed", summary["closed"]), ("Amount received (Rs)", float(summary["amount_received"])),
             ("Cartage (Rs)", float(summary["cartage"])),
             ("Avg hours to deliver", round(summary["avg_hours"], 1) if summary["avg_hours"] is not None else None),
             ("Median hours to deliver", round(summary["median_hours"], 1) if summary["median_hours"] is not None else None),
             ("Delivered within 24 h", round(summary["within_24h"], 3) if summary["within_24h"] is not None else None),
             ("Generated (IST)", datetime.now(ist).strftime("%d-%b-%Y %H:%M"))]
    for a, b in lines:
        s.append([a, b])
    s.column_dimensions["A"].width, s.column_dimensions["B"].width = 26, 28
    for c in s["A"]:
        c.font = Font(bold=True)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    name = f"vardhman_orders_{date_from}_to_{date_to}.xlsx"
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ------------------------------------------------------------------ audit log
@router.get("/audit")
def get_audit(limit: int = Query(default=100, ge=1, le=500), admin=Depends(ADMIN)):
    with db.cursor() as cur:
        cur.execute("SELECT audit_key, at, admin_username, action, target, details FROM admin_audit_log "
                    "ORDER BY at DESC, audit_key DESC LIMIT %s", (limit,))
        return cur.fetchall()


# ------------------------------------------------------------------ permissions (field access per role)
FIELD_NAMES = sorted(config.ALL_ORDER_FIELDS)


@router.get("/permissions")
def get_permissions(admin=Depends(ADMIN)):
    rows = config.all_field_permissions()
    have = {(r["role"], r["field_name"]) for r in rows if r["editable"]}
    return {
        "roles": sorted(roles.ORDER_ROLES),
        "fields": FIELD_NAMES,
        "editable": [{"role": role, "field_name": f, "editable": (role, f) in have}
                     for role in sorted(roles.ORDER_ROLES) for f in FIELD_NAMES],
    }


class PermissionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str
    field_name: str
    editable: bool

    @field_validator("role")
    @classmethod
    def _role(cls, v):
        if v not in roles.ORDER_ROLES:
            raise ValueError(f"role must be one of: {', '.join(sorted(roles.ORDER_ROLES))}")
        return v

    @field_validator("field_name")
    @classmethod
    def _field(cls, v):
        if v not in FIELD_NAMES:
            raise ValueError(f"unknown field: {v}")
        return v


@router.put("/permissions")
def set_permission(body: PermissionIn, admin=Depends(ADMIN)):
    config.set_field_permission(body.role, body.field_name, body.editable)   # commits and clears its cache before the audit row is written
    with db.cursor() as cur:
        audit(cur, admin, "permission.set", f"{body.role}.{body.field_name}", {"editable": body.editable})
    return {"ok": True}


# ------------------------------------------------------------------ view access (non-operational roles)
# Roles with no built-in order workflow (shop/godown/etc. already have their own
# visibility logic baked into roles.py and aren't included here). Whether one of
# these can view orders at all is entirely admin's call, defaulting to no access.
VIEW_ACCESS_ROLES = sorted(roles.NO_ACCESS_ROLES - {"admin", "legacy"})


@router.get("/view-access")
def get_view_access(admin=Depends(ADMIN)):
    have = {r["role"]: r["can_view"] for r in config.all_view_access()}
    return {"roles": VIEW_ACCESS_ROLES,
            "access": [{"role": r, "can_view": have.get(r, False)} for r in VIEW_ACCESS_ROLES]}


class ViewAccessIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str
    can_view: bool

    @field_validator("role")
    @classmethod
    def _role(cls, v):
        if v not in VIEW_ACCESS_ROLES:
            raise ValueError(f"role must be one of: {', '.join(VIEW_ACCESS_ROLES)}")
        return v


@router.put("/view-access")
def set_view_access(body: ViewAccessIn, admin=Depends(ADMIN)):
    config.set_view_access(body.role, body.can_view)
    with db.cursor() as cur:
        audit(cur, admin, "view_access.set", body.role, {"can_view": body.can_view})
    return {"ok": True}


@router.get("/weekly-off-days")
def get_weekly_off_days(admin=Depends(ADMIN)):
    return {"days": sorted(config.weekly_off_days()), "day_names": config.WEEKDAY_NAMES}


class WeeklyOffDaysIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    days: list[int]

    @field_validator("days")
    @classmethod
    def _days(cls, v):
        if any(d not in range(7) for d in v):
            raise ValueError("days must be 0 (Monday) through 6 (Sunday)")
        return v


@router.put("/weekly-off-days")
def set_weekly_off_days(body: WeeklyOffDaysIn, admin=Depends(ADMIN)):
    config.set_weekly_off_days(set(body.days), admin["username"])
    with db.cursor() as cur:
        audit(cur, admin, "weekly_off_days.set", None, {"days": sorted(body.days)})
    return {"ok": True}


# ------------------------------------------------------------------ app links
class LinkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(max_length=2000)
    roles: List[str] = []
    sort_order: int = 0
    active: bool = True

    @field_validator("url")
    @classmethod
    def _https(cls, v):
        v = v.strip()
        own_page = v.startswith("/") and not v.startswith("//")
        if not (v.startswith("https://") or own_page):
            raise ValueError("url must start with https:// or be a page of this app, like /sales/")
        return v

    @field_validator("roles")
    @classmethod
    def _roles(cls, v):
        bad = [r for r in v if r not in ASSIGNABLE_ROLES]
        if bad:
            raise ValueError(f"unknown role(s): {', '.join(bad)}")
        return sorted(set(v))


@router.get("/links")
def admin_links(admin=Depends(ADMIN)):
    with db.cursor() as cur:
        cur.execute("SELECT link_key, name, url, roles, sort_order, active FROM app_links ORDER BY sort_order, name")
        return cur.fetchall()


@router.post("/links", status_code=201)
def add_link(body: LinkIn, admin=Depends(ADMIN)):
    with db.cursor() as cur:
        cur.execute("INSERT INTO app_links (name, url, roles, sort_order, active) VALUES (%s, %s, %s, %s, %s) "
                    "RETURNING link_key", (body.name, body.url, body.roles, body.sort_order, body.active))
        key = cur.fetchone()["link_key"]
        audit(cur, admin, "link.create", body.name, body.model_dump())
    return {"link_key": key}


@router.put("/links/{link_key}")
def edit_link(link_key: int, body: LinkIn, admin=Depends(ADMIN)):
    with db.cursor() as cur:
        cur.execute("UPDATE app_links SET name=%s, url=%s, roles=%s, sort_order=%s, active=%s WHERE link_key=%s",
                    (body.name, body.url, body.roles, body.sort_order, body.active, link_key))
        if cur.rowcount == 0:
            raise HTTPException(404, "Link not found")
        audit(cur, admin, "link.edit", body.name, body.model_dump())
    return {"ok": True}


@router.delete("/links/{link_key}")
def delete_link(link_key: int, admin=Depends(ADMIN)):
    with db.cursor() as cur:
        cur.execute("DELETE FROM app_links WHERE link_key = %s RETURNING name", (link_key,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "Link not found")
        audit(cur, admin, "link.delete", row["name"])
    return {"ok": True}


# ------------------------------------------------------------------ what each user may open
@public_router.get("/links")
def my_links(user=Depends(ANY_LOGGED_IN)):
    with db.cursor() as cur:
        if user["role"] == "admin":
            cur.execute("SELECT link_key, name, url FROM app_links WHERE active ORDER BY sort_order, name")
        else:
            cur.execute("SELECT link_key, name, url FROM app_links WHERE active AND %s = ANY(roles) "
                        "ORDER BY sort_order, name", (user["role"],))
        return cur.fetchall()


# ------------------------------------------------------------------ dropdown values (lookups + people)
# Every dropdown value used to only be creatable implicitly (an operating user typing
# a new one) - admin can now directly rename, delete or add any of them.
LOOKUP_FK_COLUMN = {
    "channels": "order_via_key", "submission-types": "submission_type_key",
    "delivery-statuses": "delivery_status_key", "payment-statuses": "payment_status_key",
}
PERSON_FK_COLUMN = {
    "ready_by": "ready_by_person_key", "colour_making": "colour_making_person_key",
    "delivery": "delivered_by_person_key",
}


def _lookup_or_404(kind):
    if kind not in config.LOOKUPS:
        raise HTTPException(404, "Unknown lookup")
    return config.LOOKUPS[kind]


class LookupValueIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=150)
    # the screens that offer this value (Delivery / Payment status only); empty or all of them = every screen
    screens: Optional[list[str]] = None
    # extra single-choice settings of this list (config.LOOKUP_FIELDS), e.g. {"bill_series": "challan"}; "" = none
    fields: Optional[dict[str, Optional[str]]] = None

    @field_validator("name")
    @classmethod
    def _clean(cls, v):
        v = " ".join(v.split())
        if not v:
            raise ValueError("name must not be blank")
        return v


def _screens_value(kind: str, screens: Optional[list[str]]):
    """The list to store: None (every screen) unless a real subset of the screens this list can be offered on was chosen."""
    allowed = [s for s, _ in config.LOOKUP_SCREENS.get(kind, [])]
    if screens is None:
        return None
    bad = [s for s in screens if s not in allowed]
    if bad or (screens and not allowed):
        raise HTTPException(422, "Unknown screen: " + ", ".join(bad or screens))
    if not screens:
        raise HTTPException(422, "Choose at least one screen for this value to be offered on.")
    return None if set(screens) == set(allowed) else [s for s in allowed if s in screens]


def _extra_fields(kind: str, given: Optional[dict]) -> dict:
    """The validated {column: value or None} to store for this list's extra settings (only the ones that were sent)."""
    spec = {col: {v for v, _ in opts} for col, _, opts in config.LOOKUP_FIELDS.get(kind, [])}
    out = {}
    for col, value in (given or {}).items():
        if col not in spec or (value or "") not in spec[col]:
            raise HTTPException(422, f"Not a valid setting: {col}")
        out[col] = value or None
    return out


@router.get("/lookup-fields")
def admin_lookup_fields(admin=Depends(ADMIN)):
    """{lookup kind: [{name, label, options: [[value, label]]}]} for the lists with extra single-choice settings."""
    return {k: [{"name": c, "label": lbl, "options": [list(o) for o in opts]} for c, lbl, opts in fields]
            for k, fields in config.LOOKUP_FIELDS.items()}


@router.get("/lookup-screens")
def admin_lookup_screens(admin=Depends(ADMIN)):
    """{lookup kind: [[screen id, label], ...]} for the lists whose values can be limited to some screens."""
    return {k: [list(o) for o in opts] for k, opts in config.LOOKUP_SCREENS.items()}


@router.get("/lookups/{kind}")
def admin_list_lookup(kind: str, admin=Depends(ADMIN)):
    table, key, name = _lookup_or_404(kind)
    extra = (", screens" if kind in config.LOOKUP_SCREENS else "") + "".join(f", {c}" for c, _, _ in config.LOOKUP_FIELDS.get(kind, []))
    with db.cursor() as cur:
        cur.execute(f"SELECT {key} AS key, {name} AS name{extra} FROM {table} ORDER BY sort_order, lower({name})")
        return cur.fetchall()


@router.post("/lookups/{kind}", status_code=201)
def admin_add_lookup(kind: str, body: LookupValueIn, admin=Depends(ADMIN)):
    table, key, name = _lookup_or_404(kind)
    screens = _screens_value(kind, body.screens)
    extra = _extra_fields(kind, body.fields)
    try:
        with db.cursor() as cur:
            cols, vals = [name], [body.name]
            if kind in config.LOOKUP_SCREENS:
                cols.append("screens"); vals.append(screens)
            for col, value in extra.items():
                cols.append(col); vals.append(value)
            cur.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING {key} AS key, {name} AS name", vals)
            row = cur.fetchone()
            audit(cur, admin, "lookup.add", f"{kind}:{body.name}")
    except pgerr.UniqueViolation:
        raise HTTPException(409, "That value already exists (case/spacing-insensitive).")
    return row


@router.put("/lookups/{kind}/{value_key}")
def admin_rename_lookup(kind: str, value_key: int, body: LookupValueIn, admin=Depends(ADMIN)):
    table, key, name = _lookup_or_404(kind)
    screens = _screens_value(kind, body.screens)
    try:
        with db.cursor() as cur:
            sets, vals = [f"{name} = %s"], [body.name]
            if kind in config.LOOKUP_SCREENS and "screens" in body.model_fields_set:
                sets.append("screens = %s"); vals.append(screens)
            for col, value in _extra_fields(kind, body.fields).items():
                sets.append(f"{col} = %s"); vals.append(value)
            cur.execute(f"UPDATE {table} SET {', '.join(sets)} WHERE {key} = %s RETURNING {key}", vals + [value_key])
            if not cur.fetchone():
                raise HTTPException(404, "Value not found")
            audit(cur, admin, "lookup.rename", f"{kind}:{value_key}", {"name": body.name, "screens": screens})
    except pgerr.UniqueViolation:
        raise HTTPException(409, "That value already exists (case/spacing-insensitive).")
    return {"ok": True}


@router.delete("/lookups/{kind}/{value_key}")
def admin_delete_lookup(kind: str, value_key: int, admin=Depends(ADMIN)):
    table, key, name = _lookup_or_404(kind)
    fk_col = LOOKUP_FK_COLUMN[kind]
    with db.cursor() as cur:
        cur.execute(f"SELECT count(*) AS n FROM fact_orders WHERE {fk_col} = %s", (value_key,))
        refs = cur.fetchone()["n"]
        if refs:
            raise HTTPException(409, f"Can't delete: {refs} order(s) use this value.")
        cur.execute(f"SELECT {name} AS name FROM {table} WHERE {key} = %s", (value_key,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "Value not found")
        cur.execute(f"DELETE FROM {table} WHERE {key} = %s", (value_key,))
        audit(cur, admin, "lookup.delete", f"{kind}:{row['name']}")
    return {"ok": True}


class PersonValueIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    full_name: str = Field(min_length=1, max_length=150)
    phone_number: Optional[str] = Field(default=None, max_length=30)
    # which dispatch screen offers this person under "Delivered by" (only meaningful for the delivery list)
    dispatch_scope: Literal["both", "shop", "godown"] = "both"


@router.get("/people")
def admin_list_people(role: str = Query(...), admin=Depends(ADMIN)):
    if role not in PERSON_FK_COLUMN:
        raise HTTPException(422, f"role must be one of: {', '.join(PERSON_FK_COLUMN)}")
    with db.cursor() as cur:
        cur.execute("SELECT person_key AS key, full_name, phone_number, dispatch_scope FROM dim_person "
                    "WHERE person_role = %s ORDER BY sort_order, lower(full_name)", (role,))
        return cur.fetchall()


@router.post("/people", status_code=201)
def admin_add_person(role: str = Query(...), body: PersonValueIn = ..., admin=Depends(ADMIN)):
    if role not in PERSON_FK_COLUMN:
        raise HTTPException(422, f"role must be one of: {', '.join(PERSON_FK_COLUMN)}")
    try:
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO dim_person (full_name, phone_number, person_role, dispatch_scope) VALUES (%s, %s, %s, %s) "
                "RETURNING person_key AS key, full_name, phone_number, dispatch_scope",
                (body.full_name, body.phone_number, role, body.dispatch_scope))
            row = cur.fetchone()
            audit(cur, admin, "person.add", f"{role}:{body.full_name}")
    except pgerr.UniqueViolation:
        raise HTTPException(409, "That name already exists for this list.")
    return row


@router.put("/people/{person_key}")
def admin_edit_person(person_key: int, body: PersonValueIn, admin=Depends(ADMIN)):
    try:
        with db.cursor() as cur:
            cur.execute(
                "UPDATE dim_person SET full_name = %s, phone_number = %s, dispatch_scope = %s "
                "WHERE person_key = %s RETURNING person_key",
                (body.full_name, body.phone_number, body.dispatch_scope, person_key))
            if not cur.fetchone():
                raise HTTPException(404, "Person not found")
            audit(cur, admin, "person.edit", str(person_key), {"full_name": body.full_name})
    except pgerr.UniqueViolation:
        raise HTTPException(409, "That name already exists for this list.")
    return {"ok": True}


@router.delete("/people/{person_key}")
def admin_delete_person(person_key: int, admin=Depends(ADMIN)):
    with db.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM fact_orders WHERE ready_by_person_key = %s "
            "OR colour_making_person_key = %s OR delivered_by_person_key = %s",
            (person_key, person_key, person_key))
        refs = cur.fetchone()["n"]
        if refs:
            raise HTTPException(409, f"Can't delete: {refs} order(s) use this person.")
        cur.execute("SELECT full_name FROM dim_person WHERE person_key = %s", (person_key,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "Person not found")
        cur.execute("DELETE FROM dim_person WHERE person_key = %s", (person_key,))
        audit(cur, admin, "person.delete", row["full_name"])
    return {"ok": True}
