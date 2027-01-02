"""Page access: who may open which page, how people ask for access, and how admins decide.

A page is anything an admin can switch on or off for someone. Admin always opens every page, and Setup is
admin-only (never listed here). Everyone else opens a page if their ROLE has it by default (page_access)
unless a PERSON-level exception (user_page_access) says otherwise: allowed = true grants it, false blocks it.

Opening a page is not the same as editing through it: what a person may see and change inside the O2D
screens follows the screens they hold (config.PAGE_FIELD_ROLE and Setup > Rules).
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import auth, db, roles
from . import modcommon as mc

# The screens of the O2D app, in the order the "View as" switcher lists them. This is the ONE place that names them:
# the page switch in Setup > Access, the switcher, the screen titles and the home tile all come from here.
# view = key the front end uses; page = the access page that opens it; section = the block of the screen it shows.
O2D_SCREENS: list[dict] = [
    {"view": "overview", "page": "o2d_overview", "section": "overviewSection", "label": "Overview",
     "title": "Overview", "page_label": "O2D - Overview board", "search": False},
    {"view": "shop", "page": "o2d_shop", "section": "shopSection", "label": "Shop",
     "title": "Shop Dashboard", "page_label": "O2D - Shop screen", "search": True},
    {"view": "godown", "page": "o2d_godown", "section": "godownSection", "label": "Godown",
     "title": "Godown Dashboard", "page_label": "O2D - Godown screen", "search": True},
    {"view": "shop_dispatch", "page": "o2d_shop_dispatch", "section": "dispatchSection", "label": "Shop Dispatch & Receiving",
     "title": "Shop Dispatch & Receiving Dashboard", "page_label": "O2D - Shop dispatch & receiving screen", "search": True},
    {"view": "godown_dispatch", "page": "o2d_godown_dispatch", "section": "dispatchSection", "label": "Godown Dispatch",
     "title": "Godown Dispatch Dashboard", "page_label": "O2D - Godown dispatch screen", "search": True},
    {"view": "cartage", "page": "o2d_cartage", "section": "cartageSection", "label": "Cartage",
     "title": "Cartage Dashboard", "page_label": "O2D - Cartage screen (cartage and delivery-person payments)", "search": False},
    {"view": "receiving", "page": "o2d_receiving", "section": "receivingSection", "label": "Godown Receiving",
     "title": "Godown Receiving Dashboard", "page_label": "O2D - Godown receiving screen", "search": True},
    {"view": "cashier", "page": "o2d_cashier", "section": "cashierSection", "label": "Cashier",
     "title": "Cashier Dashboard", "page_label": "O2D - Cashier screen (confirm cash / bank receipts; View only = look, not confirm)", "search": False},
]

# key -> (group, label). The group is the module it lives under on the home screen.
PAGES: dict[str, tuple[str, str]] = {
    "dashboard_overview": ("Dashboard", "Dashboard - Overview"),
    "dashboard_orders": ("Dashboard", "Dashboard - All orders"),
    **{s["page"]: ("O2D Portal", s["page_label"]) for s in O2D_SCREENS},
    "o2d_missing_entry": ("O2D Portal", "O2D - Enter a missing bill number (click it)"),
    "o2d_reports": ("O2D Portal", "O2D - Reports (PDF downloads)"),
    "o2d_manage": ("O2D Portal", "O2D - Manage orders (on top of the screens: every order, also closed and archived ones, on Dashboard > "
                                 "All orders: add, edit, cancel, add photos; deleting is a page of its own; the admin always can; View only = no)"),
    "o2d_delete": ("O2D Portal", "O2D - Delete orders (on top of Manage orders, does nothing without it: delete an order or its photos for good; logged; "
                                 "the admin always can; View only = no)"),
    # ---- Payments (the role the old script gave a login - Cashier / Account - is now simply which pages a person holds)
    "pay_cashier": ("Payments", "Payments - Cashier (enter and edit own entries for today)"),
    "pay_account": ("Payments", "Payments - Account (see all entries, approve or reject, edit pending)"),
    "pay_challan": ("Payments", "Payments - Upload challan (upload challan photos / PDFs and see the list; View only = look, not upload)"),
    "pay_expense": ("Payments", "Payments - Regular expenses (record expenses, see the balance, export)"),
    "pay_expense_manage": ("Payments", "Payments - Regular expenses manager (also add money to the account and void wrong entries)"),
    "pay_expense_void": ("Payments", "Payments - Regular expenses: cancel anyone's entry (on top of Regular expenses; cancels a wrong entry of any person or "
                                     "day, but cannot add money to the account; the admin always can; View only = no)"),
    "pay_txn_manage": ("Payments", "Payments - Manage transactions (on top of Account: edit any entry, approved or old, and delete an entry for good; "
                                   "every change is logged; the admin always can; View only = no)"),
    "pay_expense_delete": ("Payments", "Payments - Regular expenses: delete for good (on top of the manager level; removes an entry completely, "
                                       "logged; the admin always can; View only = no)"),
    "pay_challan_manage": ("Payments", "Payments - Manage challans (on top of Upload challan: edit anyone's challan and delete a challan; logged; "
                                       "the admin always can; View only = no)"),
    # ---- Delegation
    "deleg_mine": ("Delegation", "Delegation - My tasks"),
    "deleg_week": ("Delegation", "Delegation - My week (planned vs actual)"),
    "deleg_scoreboard": ("Delegation", "Delegation - Scoreboard"),
    "deleg_manage": ("Delegation", "Delegation - Manager (assign, review, follow up, all tasks)"),
    "deleg_edit": ("Delegation", "Delegation - Edit tasks (change a task's wording, person or deadline, or delete it; the admin always can; View only = no)"),
    # ---- Checklist (a part of the Delegation screen; each page below is one switch)
    "chk_mine": ("Checklist", "Checklist - My checklist (mark my items Done / Not Done)"),
    "chk_calendar": ("Checklist", "Checklist - Compliance calendar (my own items; a manager sees everyone's)"),
    "chk_manage": ("Checklist", "Checklist - Manager (create, edit, assign and stop checklists, see everyone's)"),
    "chk_edit": ("Checklist", "Checklist - Edit anyone's items (on top of My checklist: see everyone's list and mark Done / Not Done / re-open items "
                              "given to other people; the admin always can; View only = no)"),
    "chk_delete": ("Checklist", "Checklist - Delete with history (on top of Manager: delete a checklist even after items were marked, which erases "
                                "those records; a warning is shown first; the admin always can; View only = no)"),
    # ---- Purchase report
    "po_godown": ("Purchase", "Purchase - Godown entries"),
    "po_shop": ("Purchase", "Purchase - Shop entries"),
    "po_all": ("Purchase", "Purchase - All entries combined (filter, edit, delete)"),
    # ---- VT Decor
    "decor_owner": ("VT Decor", "VT Decor - Owner (every client, GP & profit, ledger, staff view, settings, edit and delete)"),
    "decor_staff": ("VT Decor", "VT Decor - Staff (own clients, payments, expenses, photos, quotations)"),
    "decor_edit": ("VT Decor", "VT Decor - Edit & delete (on top of Staff or Owner: delete payments, expenses, items and photos, revise the contract "
                               "amount, mark Completed / Active, on the clients the person can see; the admin always can; View only = no)"),
    "decor_all": ("VT Decor", "VT Decor - See all data (on top of Staff or Owner: sees every client, payment, expense, quotation and photo, the Staff "
                              "view and GP & profit. With Staff: view only. With Owner: also edits and deletes everyone's; the ledger stays admin-only)"),
    # ---- Attendance (the check-in page needs no sign-in: it is a button on the login page, so it is not a page here)
    "att_owner": ("Attendance", "Attendance - Owner dashboard (today, reports, salary, advances, PINs, employees)"),
}

# The business modules shown as tiles on the home screen. A person sees a tile when they hold at least one of its pages.
# Adding a module = one entry here + its pages above; the home screen, access matrix and admin overview follow.
MODULES: list[dict] = [
    {"key": "payments", "title": "Payments", "icon": "💳", "url": "/payments/",
     "pages": ["pay_cashier", "pay_account", "pay_expense", "pay_expense_manage", "pay_challan"]},
    {"key": "delegation", "title": "Delegation", "icon": "✅", "url": "/delegation/",
     "pages": ["deleg_mine", "deleg_week", "deleg_scoreboard", "deleg_manage", "chk_mine", "chk_calendar", "chk_manage"]},
    {"key": "purchase", "title": "Purchase Report", "icon": "🧾", "url": "/purchase/", "pages": ["po_godown", "po_shop", "po_all"]},
    {"key": "decor", "title": "VT Decor", "icon": "🎨", "url": "/decor/", "pages": ["decor_owner", "decor_staff"]},
    {"key": "attendance_owner", "title": "Attendance - Owner", "icon": "📊", "url": "/attendance/dashboard.html", "pages": ["att_owner"]},
]
DASHBOARD_PAGES = ("dashboard_overview", "dashboard_orders")
O2D_PAGES = tuple(k for k in PAGES if k.startswith("o2d_"))
# The pages that list orders: holding any of them means seeing every order. (The Cashier, Cartage, Reports and "enter a missing number"
# pages work on their own data and do not open the order lists.)
ORDER_PAGES = ("o2d_overview", "o2d_shop", "o2d_godown", "o2d_shop_dispatch", "o2d_godown_dispatch", "o2d_receiving") + DASHBOARD_PAGES
# Roles that can be given pages in the matrix (admin has everything, legacy cannot sign in).
MATRIX_ROLES = sorted(roles.ALL_ROLES - {"admin", "legacy"})

NO_ACCESS_MESSAGE = "Access not provided for this page. Use “Request access” on the home screen to ask an admin."


# ------------------------------------------------------------------ AREAS: the simple view of the pages above
# One row per thing a person can be given. Each row is a short ladder of LEVELS; a level is just a set of the pages above, so the
# stored settings (page_access, user_page_access) are exactly what they always were - this only presents them in a friendlier way.
#   pages  = what choosing the level grants          core / within = how an existing setting is recognised as this level
#            (default: exactly `pages`). A setting that matches no level is shown as "Custom" and is never changed.
# view_only_ok: the pages of the area really stop saving for a person who holds them as "View only" (checked in the code of each screen).
VIEW_ONLY_WORKS = frozenset({
    "o2d_overview", "o2d_shop", "o2d_godown", "o2d_shop_dispatch", "o2d_godown_dispatch", "o2d_receiving",
    "o2d_cartage", "o2d_cashier", "pay_cashier", "pay_account", "pay_challan", "pay_expense", "pay_expense_manage", "pay_expense_void",
    "pay_txn_manage", "pay_expense_delete", "pay_challan_manage", "chk_mine", "chk_manage", "chk_edit", "chk_delete", "deleg_manage",
    "deleg_edit", "po_godown", "po_shop", "po_all", "decor_staff", "decor_owner", "decor_edit", "decor_all", "att_owner",
})


def _lv(key, label, pages, help_, core=None, within=None):
    return {"key": key, "label": label, "pages": list(pages), "help": help_,
            "core": list(core if core is not None else pages), "within": list(within if within is not None else pages)}


AREAS: list[dict] = [
    {"key": "dashboard", "group": "Dashboard", "label": "Dashboard", "help": "The business overview and the list of all orders.", "levels": [
        _lv("overview", "Overview", ["dashboard_overview"], "Sees the charts and figures, and the orders behind them."),
        _lv("orders", "Overview + All orders", ["dashboard_overview", "dashboard_orders"], "Also sees the list of all orders (read-only)."),
        _lv("list", "All orders only", ["dashboard_orders"], "Sees the list of all orders (read-only), without the charts.")]},
    *[{"key": "o2d_" + s["view"], "group": "O2D", "label": s["label"] + " screen", "help": "", "levels": [
        _lv("use", "Use", [s["page"]], "Opens the screen and does its work.")]}
      for s in O2D_SCREENS if s["page"] != "o2d_overview"],
    {"key": "o2d_overview", "group": "O2D", "label": "Overview board", "help": "", "levels": [
        _lv("use", "Use", ["o2d_overview"], "Sees the board of all orders by stage.")]},
    {"key": "o2d_missing", "group": "O2D", "label": "Enter a missing bill number", "help": "", "levels": [
        _lv("use", "Use", ["o2d_missing_entry"], "Can enter an order for a missing bill number.")]},
    {"key": "o2d_reports", "group": "O2D", "label": "Reports (PDF downloads)", "help": "", "levels": [
        _lv("use", "Use", ["o2d_reports"], "Can download the daily and pending reports.")]},
    {"key": "o2d_manage", "group": "O2D", "label": "Manage orders", "help": "Power over orders beyond the screens above.", "levels": [
        _lv("manage", "Manage", ["o2d_manage"], "Every order, on Dashboard > All orders (the level opens that page): add, edit any field (closed and "
                                               "archived ones too), cancel, and add dispatch and receiving photos. Cannot delete. Every change is logged."),
        _lv("delete", "Manage + delete", ["o2d_manage", "o2d_delete"], "Also deletes an order, or its photos, for good (logged).")]},
    {"key": "pay_txn", "group": "Payments", "label": "Transactions", "help": "Payment entries (money in and out).", "levels": [
        _lv("cashier", "Cashier", ["pay_cashier"], "Enters entries; edits only their own entries of today."),
        _lv("accounts", "Accounts", ["pay_account"], "Sees all entries, approves or rejects, edits pending ones."),
        _lv("manage", "Manage", ["pay_account", "pay_txn_manage"], "Everything Accounts can, plus edit any entry (approved or old), delete an entry for good and clear the order-changed warnings. Logged.")]},
    {"key": "pay_expense", "group": "Payments", "label": "Regular expenses", "help": "The petty-cash style expense book.", "levels": [
        _lv("use", "Use", ["pay_expense"], "Records expenses, sees the balance; cancels or edits only their own entries of today."),
        _lv("void", "Use + cancel anyone's", ["pay_expense", "pay_expense_void"], "Also cancels a wrong entry of any person or day (cannot add money to the account)."),
        _lv("manage", "Manager", ["pay_expense_manage"], "Also adds money to the account and cancels or edits any entry.",
            core=["pay_expense_manage"], within=["pay_expense_manage", "pay_expense", "pay_expense_void"]),
        _lv("delete", "Manager + delete", ["pay_expense_manage", "pay_expense_delete"], "Also deletes an entry for good (logged).")]},
    {"key": "pay_challan", "group": "Payments", "label": "Upload challan", "help": "Challan photos and PDFs.", "levels": [
        _lv("use", "Use", ["pay_challan"], "Uploads challans and sees the list; edits only their own uploads."),
        _lv("manage", "Manage", ["pay_challan", "pay_challan_manage"], "Also edits anyone's challan, replaces its photo / PDF and deletes a challan. Logged.")]},
    {"key": "delegation", "group": "Delegation", "label": "Delegation (tasks)", "help": "Tasks given to people and how they score.", "levels": [
        _lv("use", "My tasks, week, scoreboard", ["deleg_mine", "deleg_week", "deleg_scoreboard"], "Sees and does their own tasks."),
        _lv("manage", "Manager", ["deleg_mine", "deleg_week", "deleg_scoreboard", "deleg_manage"], "Also assigns, reviews and follows up everyone's tasks."),
        _lv("edit", "Manager + edit and delete tasks", ["deleg_mine", "deleg_week", "deleg_scoreboard", "deleg_manage", "deleg_edit"],
            "Also changes a task's wording, person or deadline, and deletes a task for good (logged).")]},
    {"key": "checklist", "group": "Checklist", "label": "Checklist", "help": "Recurring compliance and routine checklists.", "levels": [
        _lv("use", "My checklist", ["chk_mine", "chk_calendar"], "Marks their own items Done / Not Done."),
        _lv("edit", "My checklist + everyone's", ["chk_mine", "chk_calendar", "chk_edit"], "Also sees and marks other people's items, and re-opens them."),
        _lv("manage", "Manager", ["chk_mine", "chk_calendar", "chk_manage"], "Also creates, edits, assigns and stops checklists, and deletes one nobody has marked.",
            core=["chk_manage"], within=["chk_mine", "chk_calendar", "chk_manage"]),
        _lv("delete", "Manager + delete with history", ["chk_mine", "chk_calendar", "chk_manage", "chk_delete"],
            "Also deletes a checklist after items were marked (erases those records; a warning is shown first).",
            core=["chk_manage", "chk_delete"], within=["chk_mine", "chk_calendar", "chk_manage", "chk_delete"])]},
    {"key": "purchase", "group": "Purchase", "label": "Purchase report", "help": "Purchase entries of the godown and the shop.", "levels": [
        _lv("godown", "Godown entries", ["po_godown"], "Enters and sees the godown's purchases."),
        _lv("shop", "Shop entries", ["po_shop"], "Enters and sees the shop's purchases."),
        _lv("both", "Godown + Shop", ["po_godown", "po_shop"], "Both of the above."),
        _lv("all", "All entries", ["po_all"], "Sees all entries together and edits or deletes them.")]},
    {"key": "decor", "group": "VT Decor", "label": "VT Decor", "help": "Site-work clients, payments and profit.", "levels": [
        _lv("staff", "Staff", ["decor_staff"], "Own clients: payments, expenses, photos, quotations."),
        _lv("staff_edit", "Staff + edit and delete", ["decor_staff", "decor_edit"], "Also deletes payments, expenses, items and photos, revises the contract amount, marks Completed."),
        _lv("owner", "Owner", ["decor_owner"], "Every client of their own, GP and profit, edit and delete. To edit and delete everyone's, also give See all data.")]},
    {"key": "decor_all", "group": "VT Decor", "label": "VT Decor: see all data", "help": "", "levels": [
        _lv("all", "See all data", ["decor_all"], "Sees every client, payment, quotation and photo of everyone. Together with Owner: also edits and deletes them. With Staff, or as view only: only looks.")]},
    {"key": "attendance", "group": "Attendance", "label": "Attendance - owner dashboard", "help": "", "levels": [
        _lv("owner", "Owner dashboard", ["att_owner"], "Today, reports, salary, advances, PINs and employees.")]},
]
AREA_BY_KEY = {a["key"]: a for a in AREAS}


def area_pages(area: dict) -> set[str]:
    return {p for lv in area["levels"] for p in lv["pages"]} | {p for lv in area["levels"] for p in lv["within"]}


def area_view_only_ok(area: dict) -> bool:
    return all(p in VIEW_ONLY_WORKS for p in area_pages(area))


def detect_level(area: dict, held: dict[str, str]) -> dict:
    """What a person / role holds in this area, as a level: {"level": "none" | <key> | "custom", "view_only": bool, "pages": [...]}.
    `held` maps page -> "edit" / "view". Anything that is not exactly a level is "custom" (and is never changed by the page)."""
    mine = {p: v for p, v in held.items() if p in area_pages(area)}
    if not mine:
        return {"level": "none", "view_only": False, "pages": []}
    keys = set(mine)
    for lv in area["levels"]:
        if set(lv["core"]) <= keys <= set(lv["within"]):
            views = {mine[p] for p in keys}
            return {"level": lv["key"], "view_only": views == {"view"}, "pages": sorted(keys),
                    "mixed": len(views) > 1}
    return {"level": "custom", "view_only": False, "pages": sorted(keys)}


def can_use(user, page_key: str) -> bool:
    """The admin always; else holding the page with full (not View only) access - for the add-on "Manage" switches."""
    return user["role"] == "admin" or effective_access(user).get(page_key) == "edit"


def can_delete_orders(user) -> bool:
    """Delete an order or its photos for good: the admin, or "Manage orders" at the level "Manage + delete"."""
    return can_use(user, "o2d_manage") and can_use(user, "o2d_delete")


def page_list() -> list[dict]:
    return [{"key": k, "group": g, "label": lbl} for k, (g, lbl) in PAGES.items()]


def effective_access(user) -> dict[str, str]:
    """page key -> "edit" (full use) or "view" (opens and reads, never saves). Pages not listed are not available."""
    if user["role"] == "admin":
        return {k: "edit" for k in PAGES}
    # Asked several times per request (the page guard, the save checks, the menu), so db.read keeps the answer until either table is
    # written - Setup > Access changes show on the very next request.
    out = {r["page_key"]: "edit" for r in
           db.read("SELECT page_key FROM page_access WHERE role = %s", (user["role"],), tables=("page_access",))}
    blocked = set()
    for r in db.read("SELECT page_key, allowed, view_only FROM user_page_access WHERE user_key = %s", (user["user_key"],),
                     tables=("user_page_access",)):
        if not r["allowed"]:
            out.pop(r["page_key"], None)
            blocked.add(r["page_key"])
        else:
            out[r["page_key"]] = "view" if r["view_only"] else "edit"
    if out.get("o2d_manage") == "edit" and "dashboard_orders" not in blocked:
        out["dashboard_orders"] = "edit"      # "Manage orders" is done on Dashboard > All orders, so it opens that page
    return {k: v for k, v in out.items() if k in PAGES}


def effective_pages(user) -> set[str]:
    return set(effective_access(user))


def users_with_page(page_key: str) -> set[int]:
    """Everyone who holds a page, from the role defaults and the per-person exceptions (admins excluded)."""
    with db.cursor() as cur:
        cur.execute("""SELECT u.user_key FROM dim_user u
                       WHERE u.role <> 'admin' AND u.password_hash <> %s
                         AND ((EXISTS (SELECT 1 FROM page_access a WHERE a.page_key = %s AND a.role = u.role)
                               AND NOT EXISTS (SELECT 1 FROM user_page_access x WHERE x.user_key = u.user_key
                                               AND x.page_key = %s AND NOT x.allowed))
                              OR EXISTS (SELECT 1 FROM user_page_access x WHERE x.user_key = u.user_key
                                         AND x.page_key = %s AND x.allowed))""", (auth.DISABLED_HASH, page_key, page_key, page_key))
        return {r["user_key"] for r in cur.fetchall()}


def holders(page_key: str) -> list[dict]:
    """The people who can open a page (name, role), for the admin "who sees which orders" pickers."""
    keys = users_with_page(page_key)
    if not keys:
        return []
    with db.cursor() as cur:
        cur.execute("SELECT user_key, username, display_name, role FROM dim_user WHERE user_key = ANY(%s) ORDER BY lower(display_name)",
                    (sorted(keys),))
        return cur.fetchall()


def user_by_key(user_key: int) -> dict:
    with db.cursor() as cur:
        cur.execute("SELECT user_key, username, display_name, role, must_change_password FROM dim_user WHERE user_key = %s", (user_key,))
        row = cur.fetchone()
    if not row:
        raise HTTPException(404, "User not found")
    return row


def modules_for(user) -> list[dict]:
    """The business modules this person may open (admin: all of them)."""
    held = effective_access(user)
    return [{k: m[k] for k in ("key", "title", "icon", "url")} for m in MODULES if set(m["pages"]) & set(held)]


def o2d_screens_for(user) -> list[dict]:
    """The O2D screens this person may open, in switcher order (admin: all of them)."""
    held = effective_access(user)
    return [{k: s[k] for k in ("view", "page", "section", "label", "title", "search")}
            for s in O2D_SCREENS if s["page"] in held]


def is_view_only(user, *page_keys: str) -> bool:
    """True when the person holds the page(s) a screen belongs to, but only as "View only"."""
    acc = effective_access(user)
    held = [acc[k] for k in page_keys if k in acc]
    return bool(held) and all(v == "view" for v in held)


def require_edit(user, *page_keys: str):
    if is_view_only(user, *page_keys):
        raise HTTPException(403, "You have view-only access to this page, so you cannot save changes here.")


def require_page(*page_keys: str):
    """Dependency: signed in, password change done, and allowed to open at least one of page_keys."""
    wanted = set(page_keys)
    unknown = wanted - set(PAGES)
    if unknown:
        raise RuntimeError(f"unknown page key(s): {sorted(unknown)}")

    def dep(user=Depends(auth.current_user)):
        if user["must_change_password"]:
            raise HTTPException(403, "Password change required. POST /auth/change-password first.")
        if not (effective_pages(user) & wanted):
            raise HTTPException(403, NO_ACCESS_MESSAGE)
        return user
    return dep


ANY_LOGGED_IN = auth.require_roles(*roles.ALL_ROLES)
ADMIN = auth.require_roles("admin")


_audit = mc.audit


# ------------------------------------------------------------------ for every signed-in person
public_router = APIRouter(prefix="/access", tags=["access"])


class RequestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page_key: str
    reason: str = Field(min_length=5, max_length=500)


@public_router.get("/pages")
def my_pages(user=Depends(auth.current_user)):
    """What I can open, every page that exists, and my own requests (newest first)."""
    mine = effective_pages(user)
    with db.cursor() as cur:
        cur.execute("SELECT request_key, page_key, reason, status, created_at, decided_at, decision_note "
                    "FROM access_request WHERE user_key = %s ORDER BY created_at DESC LIMIT 20", (user["user_key"],))
        requests = cur.fetchall()
    return {"pages": sorted(mine), "all_pages": page_list(), "requests": requests}


@public_router.post("/request", status_code=201)
def request_access(body: RequestIn, user=Depends(auth.current_user)):
    if body.page_key not in PAGES:
        raise HTTPException(422, "Unknown page.")
    if body.page_key in effective_pages(user):
        raise HTTPException(409, "You already have access to that page.")
    reason = " ".join(body.reason.split())
    if len(reason) < 5:
        raise HTTPException(422, "Please say briefly why you need access.")
    with db.cursor() as cur:
        cur.execute("SELECT 1 FROM access_request WHERE user_key = %s AND page_key = %s AND status = 'pending'",
                    (user["user_key"], body.page_key))
        if cur.fetchone():
            raise HTTPException(409, "You already have a request waiting for that page.")
        cur.execute("INSERT INTO access_request (user_key, page_key, reason) VALUES (%s, %s, %s) RETURNING request_key",
                    (user["user_key"], body.page_key, reason))
        return {"ok": True, "request_key": cur.fetchone()["request_key"]}


# ------------------------------------------------------------------ admin: matrix, per-person exceptions, requests
router = APIRouter(prefix="/admin/access", tags=["access-admin"])


@router.get("/matrix")
def get_matrix(admin=Depends(ADMIN)):
    with db.cursor() as cur:
        cur.execute("SELECT page_key, role FROM page_access")
        granted = [{"page_key": r["page_key"], "role": r["role"]} for r in cur.fetchall()]
    return {"pages": page_list(), "roles": MATRIX_ROLES, "granted": granted}


class MatrixIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page_key: str
    role: str
    allowed: bool


@router.put("/matrix")
def set_matrix(body: MatrixIn, admin=Depends(ADMIN)):
    if body.page_key not in PAGES:
        raise HTTPException(422, "Unknown page.")
    if body.role not in MATRIX_ROLES:
        raise HTTPException(422, "Unknown role.")
    with db.cursor() as cur:
        if body.allowed:
            cur.execute("INSERT INTO page_access (page_key, role) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                        (body.page_key, body.role))
        else:
            cur.execute("DELETE FROM page_access WHERE page_key = %s AND role = %s", (body.page_key, body.role))
        _audit(cur, admin, "access.role", f"{body.role}:{body.page_key}", {"allowed": body.allowed})
    return {"ok": True}


@router.get("/users/{user_key}")
def get_user_access(user_key: int, admin=Depends(ADMIN)):
    with db.cursor() as cur:
        cur.execute("SELECT user_key, username, display_name, role FROM dim_user WHERE user_key = %s", (user_key,))
        person = cur.fetchone()
        if not person:
            raise HTTPException(404, "Member not found")
        cur.execute("SELECT page_key, allowed, view_only FROM user_page_access WHERE user_key = %s", (user_key,))
        rows = cur.fetchall()
        overrides = {r["page_key"]: r["allowed"] for r in rows}
        view_only = {r["page_key"]: r["view_only"] for r in rows}
        cur.execute("SELECT page_key FROM page_access WHERE role = %s", (person["role"],))
        role_pages = {r["page_key"] for r in cur.fetchall()}
    return {"user": person, "pages": [
        {**p, "role_default": p["key"] in role_pages or person["role"] == "admin",
         "override": overrides.get(p["key"]), "view_only": bool(view_only.get(p["key"]))} for p in page_list()]}


class UserAccessIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page_key: str
    allowed: bool | None  # true = grant, false = block, null = back to the role's default
    view_only: bool = False  # with allowed = true: the page opens but nothing can be saved through it


@router.put("/users/{user_key}")
def set_user_access(user_key: int, body: UserAccessIn, admin=Depends(ADMIN)):
    if body.page_key not in PAGES:
        raise HTTPException(422, "Unknown page.")
    with db.cursor() as cur:
        cur.execute("SELECT username FROM dim_user WHERE user_key = %s", (user_key,))
        person = cur.fetchone()
        if not person:
            raise HTTPException(404, "Member not found")
        if body.allowed is None:
            cur.execute("DELETE FROM user_page_access WHERE user_key = %s AND page_key = %s", (user_key, body.page_key))
        else:
            view_only = bool(body.allowed and body.view_only)
            cur.execute("INSERT INTO user_page_access (user_key, page_key, allowed, view_only, set_by_user_key) "
                        "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (user_key, page_key) DO UPDATE "
                        "SET allowed = EXCLUDED.allowed, view_only = EXCLUDED.view_only, "
                        "set_by_user_key = EXCLUDED.set_by_user_key, set_at = now()",
                        (user_key, body.page_key, body.allowed, view_only, admin["user_key"]))
        _audit(cur, admin, "access.user", f"{person['username']}:{body.page_key}",
               {"allowed": body.allowed, "view_only": body.view_only})
    return {"ok": True}


# ------------------------------------------------------------------ admin: the simple view (areas and levels)
def _area_json(a: dict) -> dict:
    return {"key": a["key"], "group": a["group"], "label": a["label"], "help": a["help"], "view_only_ok": area_view_only_ok(a),
            "levels": [{"key": lv["key"], "label": lv["label"], "help": lv["help"], "pages": lv["pages"]} for lv in a["levels"]]}


def _role_held(cur) -> dict[str, dict[str, str]]:
    cur.execute("SELECT page_key, role FROM page_access")
    out: dict[str, dict[str, str]] = {}
    for r in cur.fetchall():
        if r["page_key"] in PAGES:
            out.setdefault(r["role"], {})[r["page_key"]] = "edit"
    return out


def ineffective_view_only(cur) -> list[dict]:
    """People who were given a page as "View only" where the screen does not actually stop them saving (the setting does nothing there)."""
    cur.execute("SELECT x.user_key, u.display_name, u.role, x.page_key FROM user_page_access x JOIN dim_user u ON u.user_key = x.user_key "
                "WHERE x.allowed AND x.view_only AND u.password_hash <> %s ORDER BY lower(u.display_name), x.page_key", (auth.DISABLED_HASH,))
    return [{"user_key": r["user_key"], "name": r["display_name"], "role": r["role"], "page_key": r["page_key"], "page": PAGES[r["page_key"]][1]}
            for r in cur.fetchall() if r["page_key"] in PAGES and r["page_key"] not in VIEW_ONLY_WORKS]


def what_they_see(person) -> list[dict]:
    """The modules and screens in this person's own menu, from the menu itself: what Setup shows is what they get."""
    from . import shell  # late: shell imports this module

    return [{"title": m["title"], "screens": [s["title"] for s in m["screens"]]} for m in shell.menu_for(person) if m["key"] != "home"]


def _comes_with(area: dict, held: dict[str, str], given: set[str]) -> str | None:
    """"Manage orders" opens the All orders page by itself. Say so, or the Dashboard would seem given by nobody."""
    return "Manage orders" if area["key"] == "dashboard" and "dashboard_orders" in held and "dashboard_orders" not in given else None


@router.get("/people")
def get_people(admin=Depends(ADMIN)):
    """Everyone who can sign in, each with the areas they hold in words and how many differ from their role."""
    with db.cursor() as cur:
        cur.execute("SELECT user_key, username, display_name, role, must_change_password, (password_hash = %s) AS disabled "
                    "FROM dim_user WHERE deleted_at IS NULL ORDER BY lower(display_name)", (auth.DISABLED_HASH,))
        people = cur.fetchall()
        role_held = _role_held(cur)
    for p in people:
        mine, theirs = effective_access(p), role_held.get(p["role"], {})
        p["different"] = 0 if p["role"] == "admin" else sum(
            detect_level(a, mine) != detect_level(a, theirs) and not _comes_with(a, mine, set(theirs)) for a in AREAS)
    return people


@router.get("/areas")
def get_areas(admin=Depends(ADMIN)):
    """The areas with their levels, and for every role the level it holds in each area (none / a level / custom)."""
    with db.cursor() as cur:
        held = _role_held(cur)
        warn = ineffective_view_only(cur)
    cells = {role: {a["key"]: detect_level(a, held.get(role, {})) for a in AREAS} for role in MATRIX_ROLES}
    return {"areas": [_area_json(a) for a in AREAS], "roles": MATRIX_ROLES, "cells": cells, "ineffective_view_only": warn,
            "sees": {role: what_they_see({"role": role, "user_key": 0}) for role in MATRIX_ROLES}}


class AreaRoleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str
    area: str
    level: str      # "none" or a level key of the area


@router.put("/areas/role")
def set_area_role(body: AreaRoleIn, admin=Depends(ADMIN)):
    area = AREA_BY_KEY.get(body.area)
    if not area:
        raise HTTPException(422, "Unknown area.")
    if body.role not in MATRIX_ROLES:
        raise HTTPException(422, "Unknown role.")
    level = next((lv for lv in area["levels"] if lv["key"] == body.level), None)
    if body.level != "none" and not level:
        raise HTTPException(422, "Unknown level.")
    wanted = set(level["pages"]) if level else set()
    with db.cursor() as cur:
        cur.execute("SELECT page_key FROM page_access WHERE role = %s", (body.role,))
        before = {r["page_key"] for r in cur.fetchall()} & area_pages(area)
        for page in before - wanted:
            cur.execute("DELETE FROM page_access WHERE page_key = %s AND role = %s", (page, body.role))
        for page in wanted - before:
            cur.execute("INSERT INTO page_access (page_key, role) VALUES (%s, %s) ON CONFLICT DO NOTHING", (page, body.role))
        _audit(cur, admin, "access.role_level", f"{body.role}:{body.area}", {"level": body.level, "before": sorted(before), "after": sorted(wanted)})
        cur.execute("SELECT page_key FROM page_access WHERE role = %s", (body.role,))
        now = {r["page_key"]: "edit" for r in cur.fetchall()}
    return {"ok": True, "cell": detect_level(area, now)}


@router.get("/areas/users/{user_key}")
def get_areas_for_user(user_key: int, admin=Depends(ADMIN)):
    """One person: in each area the level they actually hold, the level their role gives them, and whether they have an exception."""
    person = user_by_key(user_key)
    with db.cursor() as cur:
        held_roles = _role_held(cur)
        cur.execute("SELECT page_key FROM user_page_access WHERE user_key = %s", (user_key,))
        exc = {r["page_key"] for r in cur.fetchall()}
    mine = effective_access({"user_key": user_key, "role": person["role"]})
    role_held = held_roles.get(person["role"], {})
    out = {}
    for a in AREAS:
        out[a["key"]] = {"comes_with": _comes_with(a, mine, exc | set(role_held)), "effective": detect_level(a, mine), "role": detect_level(a, role_held), "exception": bool(exc & area_pages(a))}
    return {"user": {k: person[k] for k in ("user_key", "username", "display_name", "role")}, "areas": out,
            "sees": what_they_see(person)}


class AreaUserIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    area: str
    level: str          # "same" (as the role), "none", or a level key
    view_only: bool = False


@router.put("/areas/users/{user_key}")
def set_area_for_user(user_key: int, body: AreaUserIn, admin=Depends(ADMIN)):
    """Make the person hold exactly this level in this area, by adding / removing exceptions on top of what their role gives.
    "same" removes every exception in the area. Nothing outside the area is touched."""
    area = AREA_BY_KEY.get(body.area)
    if not area:
        raise HTTPException(422, "Unknown area.")
    person = user_by_key(user_key)
    if person["role"] == "admin":
        raise HTTPException(422, "An admin always has everything.")
    level = next((lv for lv in area["levels"] if lv["key"] == body.level), None)
    if body.level not in ("same", "none") and not level:
        raise HTTPException(422, "Unknown level.")
    if body.view_only and (not level or not area_view_only_ok(area)):
        raise HTTPException(422, "'View only' does not stop saving in this area, so it cannot be chosen here.")
    pages = area_pages(area)
    with db.cursor() as cur:
        role_held = set(_role_held(cur).get(person["role"], {})) & pages
        if body.level == "same":
            cur.execute("DELETE FROM user_page_access WHERE user_key = %s AND page_key = ANY(%s)", (user_key, sorted(pages)))
        else:
            wanted = set(level["pages"]) if level else set()
            for page in pages:
                cur.execute("DELETE FROM user_page_access WHERE user_key = %s AND page_key = %s", (user_key, page))
                if page in wanted and (body.view_only or page not in role_held):
                    cur.execute("INSERT INTO user_page_access (user_key, page_key, allowed, view_only, set_by_user_key) VALUES (%s,%s,true,%s,%s)",
                                (user_key, page, bool(body.view_only), admin["user_key"]))
                elif page not in wanted and page in role_held:
                    cur.execute("INSERT INTO user_page_access (user_key, page_key, allowed, view_only, set_by_user_key) VALUES (%s,%s,false,false,%s)",
                                (user_key, page, admin["user_key"]))
        _audit(cur, admin, "access.user_level", f"{person['username']}:{body.area}", {"level": body.level, "view_only": body.view_only})
    mine = effective_access({"user_key": user_key, "role": person["role"]})
    return {"ok": True, "effective": detect_level(area, mine), "sees": what_they_see(person)}


def snapshot_all() -> dict:
    """Everything that decides what each person may do, as plain data - taken before and after a change and compared, to prove
    nothing was relaxed or tightened: the pages they hold (and as View only?) and the order fields they may edit."""
    from . import config
    with db.cursor() as cur:
        cur.execute("SELECT user_key, username, role FROM dim_user WHERE deleted_at IS NULL ORDER BY username")
        people = cur.fetchall()
    out = {}
    for u in people:
        user = {"user_key": u["user_key"], "username": u["username"], "role": u["role"]}
        out[u["username"]] = {"role": u["role"], "pages": dict(sorted(effective_access(user).items())),
                              "order_fields": sorted(config.editable_fields_for_user(user))}
    return out


def level_with(person, page_key: str) -> tuple[dict, dict | None]:
    """The area of a page, and the smallest level that gives this person the page without taking away anything they hold there."""
    area = next(a for a in AREAS if page_key in area_pages(a))
    wanted = {p for p in effective_access(person) if p in area_pages(area)} | {page_key}
    fits = [lv for lv in area["levels"] if wanted <= set(lv["pages"])]
    return area, min(fits, key=lambda lv: len(lv["pages"])) if fits else None


@router.get("/requests")
def list_requests(status: str = "pending", admin=Depends(ADMIN)):
    if status not in ("pending", "approved", "rejected", "all"):
        raise HTTPException(422, "status must be pending, approved, rejected or all")
    with db.cursor() as cur:
        cur.execute(
            "SELECT r.request_key, r.page_key, r.reason, r.status, r.created_at, r.decided_at, r.decision_note, "
            "       u.user_key, u.username, u.display_name, u.role, a.display_name AS decided_by "
            "FROM access_request r JOIN dim_user u ON u.user_key = r.user_key "
            "LEFT JOIN dim_user a ON a.user_key = r.decided_by_user_key "
            "WHERE (%s = 'all' OR r.status = %s) ORDER BY r.created_at DESC LIMIT 200", (status, status))
        rows = cur.fetchall()
    for r in rows:
        r["page_label"] = PAGES.get(r["page_key"], ("", r["page_key"]))[1]
        if r["status"] == "pending" and r["page_key"] in PAGES:      # what pressing Approve would give, in the words of Setup > People
            area, level = level_with(r, r["page_key"])
            r["gives"] = f"{area['label']}: {level['label']}" if level else r["page_label"]
    return rows


@router.get("/requests/count")
def pending_count(admin=Depends(ADMIN)):
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM access_request WHERE status = 'pending'")
        return {"pending": cur.fetchone()["n"]}


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str | None = Field(default=None, max_length=300)


def _decide(request_key: int, admin, approve: bool, note: str | None):
    with db.cursor() as cur:
        cur.execute("SELECT r.*, u.username, u.role FROM access_request r JOIN dim_user u ON u.user_key = r.user_key "
                    "WHERE r.request_key = %s FOR UPDATE OF r", (request_key,))
        req = cur.fetchone()
        if not req:
            raise HTTPException(404, "Request not found")
        if req["status"] != "pending":
            raise HTTPException(409, f"Already {req['status']}.")
        cur.execute("UPDATE access_request SET status = %s, decided_by_user_key = %s, decided_at = now(), "
                    "decision_note = %s WHERE request_key = %s",
                    ("approved" if approve else "rejected", admin["user_key"],
                     (note or "").strip() or None, request_key))
        if approve:  # the person gets it; their colleagues in the same role do not
            if req["page_key"] not in PAGES:
                raise HTTPException(410, "That page no longer exists. Decline the request.")
            _, level = level_with(req, req["page_key"])
            held = effective_access(req)
            for page in [p for p in (level["pages"] if level else [req["page_key"]]) if held.get(p) != "edit"]:
                cur.execute("INSERT INTO user_page_access (user_key, page_key, allowed, view_only, set_by_user_key) "
                            "VALUES (%s, %s, TRUE, FALSE, %s) ON CONFLICT (user_key, page_key) DO UPDATE "
                            "SET allowed = TRUE, view_only = FALSE, set_by_user_key = EXCLUDED.set_by_user_key, set_at = now()",
                            (req["user_key"], page, admin["user_key"]))
        action = "access.approve" if approve else "access.reject"
        _audit(cur, admin, action, f"{req['username']}:{req['page_key']}",
               {"request_key": request_key, "reason": req["reason"], "note": note})
    return {"ok": True}


@router.post("/requests/{request_key}/approve")
def approve_request(request_key: int, body: DecisionIn | None = None, admin=Depends(ADMIN)):
    return _decide(request_key, admin, True, body.note if body else None)


@router.post("/requests/{request_key}/reject")
def reject_request(request_key: int, body: DecisionIn | None = None, admin=Depends(ADMIN)):
    return _decide(request_key, admin, False, body.note if body else None)
