"""What every screen has in common: the menu, the "Needs you today" list on Home and the Ctrl+K search.

The website asks these three addresses and so will the mobile app, so both always show a person the same things.
Nothing here gives access: each item is shown from the pages a person already holds (app/access.py), and every
screen keeps checking them for itself.
Adding a module = one entry in MENU (and its pages and entry in access.py).
"""

import logging
from collections.abc import Callable, Iterator
from datetime import timedelta
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query

from . import (
    access,
    attendance,
    auth,
    checklist,
    dashboard,
    db,
    decor,
    delegation,
    module_admin,
    o2d_screens,
    payments,
    purchase,
)
from . import modcommon as mc

router = APIRouter(prefix="/app", tags=["common structure"])
log = logging.getLogger(__name__)
ANY = access.ANY_LOGGED_IN
ADMIN_ONLY = ("admin",)  # instead of page keys: only the admin
DECOR = ("decor_owner", "decor_staff")
TASKS = ("deleg_mine", "deleg_week", "deleg_scoreboard", "deleg_manage", "chk_mine", "chk_calendar", "chk_manage")

# The order screens that are rebuilt: these open in the portal, the others on the old page (/sales/).
O2D_NEW = {"shop": "/#o2d/shop"}

# One entry per module, in menu order.
# slot = the digit of its Alt key: fixed for good, so fingers can learn it (4 is kept for Stock).
# url = where it opens. screens = (name, url, pages that open it); a url's "#part" is the tab the page opens on.
# module = its entry in access.MODULES, which gives the address, the pages and (unless there is one here) the title.
MENU: list[dict] = [
    {"key": "home", "slot": 1, "group": "", "title": "Home", "icon": "home", "note": "", "url": "/", "screens": []},
    {
        "key": "dashboard",
        "slot": 2,
        "group": "",
        "title": "Dashboard",
        "icon": "chart",
        "note": "Sales and orders at a glance",
        "url": "/#dashboard",
        "sub": True,  # its screens are listed under it in the side menu, so the page needs no tabs
        "screens": [
            ("Overview", "/#dashboard/overview", ("dashboard_overview",)),
            ("All orders", "/#dashboard/orders", ("dashboard_orders",)),
        ],
    },
    {
        "key": "o2d",
        "slot": 3,
        "group": "Daily work",
        "title": "O2D Portal",
        "icon": "truck",
        "note": "Orders, from the shop to the customer",
        "url": "/sales/",
        "sub": True,
        "screens": [
            (s["label"], O2D_NEW.get(s["view"], "/sales/#" + s["view"]), (s["page"],)) for s in access.O2D_SCREENS
        ],
    },
    {
        "key": "purchase",
        "slot": 5,
        "group": "Daily work",
        "module": "purchase",
        "icon": "bag",
        "note": "Godown and shop purchases",
        "screens": [],
    },
    {
        "key": "payments",
        "slot": 6,
        "group": "Daily work",
        "module": "payments",
        "icon": "rupee",
        "note": "Money in and out, expenses, challans",
        "screens": [
            ("Transactions", "/payments/#txn", ("pay_cashier", "pay_account")),
            ("Regular expenses", "/payments/#exp", ("pay_expense", "pay_expense_manage")),
            ("Upload challan", "/payments/#ch", ("pay_challan",)),
        ],
    },
    {
        "key": "delegation",
        "slot": 7,
        "group": "Team",
        "module": "delegation",
        "icon": "check",
        "note": "Tasks, checklists and scores",
        "screens": [
            ("My tasks", "/delegation/#mine", ("deleg_mine",)),
            ("All pending", "/delegation/#allpending", ("deleg_manage",)),
            ("All tasks", "/delegation/#all", ("deleg_manage",)),
            ("My week", "/delegation/#week", ("deleg_week",)),
            ("Extra work", "/delegation/#extra", TASKS),
            ("Scoreboard", "/delegation/#scoreboard", ("deleg_scoreboard",)),
            ("My checklist", "/delegation/#chkmine", ("chk_mine",)),
            ("Compliance calendar", "/delegation/#chkcal", ("chk_calendar",)),
            ("Manage checklists", "/delegation/#chkmanage", ("chk_manage",)),
        ],
    },
    {
        "key": "decor",
        "slot": 8,
        "group": "Team",
        "module": "decor",
        "icon": "brush",
        "note": "Site work: clients, quotations, profit",
        "screens": [
            ("Clients", "/decor/#clients", DECOR),
            ("Completed", "/decor/#completed", DECOR),
            ("Quotations", "/decor/#quotations", DECOR),
            ("New quotation", "/decor/quotation.html", DECOR),
            ("Site photos", "/decor/#photos", DECOR),
            ("GP and profit", "/decor/#gp", ("decor_owner", "decor_all")),
            ("Ledger", "/decor/#ledger", ADMIN_ONLY),
        ],
    },
    {
        "key": "attendance_owner",
        "slot": 9,
        "group": "Team",
        "module": "attendance_owner",
        "title": "Attendance",
        "icon": "clock",
        "note": "Who is in, salary and advances",
        "screens": [
            (name, "/attendance/dashboard.html#" + tab, ("att_owner",))
            for name, tab in (
                ("Today", "today"),
                ("Monthly", "report"),
                ("Salary", "salary"),
                ("Advance", "advance"),
                ("Streak", "streak"),
                ("Employees", "emps"),
            )
        ],
    },
    {
        "key": "setup",
        "slot": 0,
        "group": "Admin",
        "title": "Setup",
        "icon": "gear",
        "note": "People, access and lists",
        "url": "/#setup",
        "screens": [
            (name, "/#setup/" + tab, ADMIN_ONLY)
            for name, tab in (
                ("Members", "members"),
                ("Dropdown values", "lists"),
                ("Access and permissions", "access"),
                ("Weekly off", "schedule"),
                ("Module settings", "modsettings"),
                ("WhatsApp", "whatsapp"),
                ("Order changes", "changes"),
                ("Data", "data"),
            )
        ],
    },
]
# The revamp, screen by screen: the addresses already redesigned. Everything else shows the admin a lock in the menu,
# on Home and in Ctrl+K (staff never see it, and a locked screen opens and works as always).
# Add an address when its screen is done.
REDESIGNED = {"/", "/#dashboard/overview", "/#dashboard/orders", *O2D_NEW.values()}
_MODULES = {m["key"]: m for m in access.MODULES}


def menu_for(user) -> list[dict]:
    """The modules this person may open, each with the screens they may open in it."""
    held, admin = access.effective_pages(user), user["role"] == "admin"

    def may(pages) -> bool:
        return admin or bool(held & set(pages))

    out = []
    for m in MENU:
        src = _MODULES.get(m.get("module", ""), m)
        screens = [
            {"title": t, "url": u, "locked": admin and u not in REDESIGNED}
            for t, u, pages in m["screens"]
            if may(pages)
        ]
        # a module on an old page opens on its first rebuilt screen, if this person has one
        rebuilt = (
            "" if src["url"].startswith("/#") else next((s["url"] for s in screens if s["url"].startswith("/#")), "")
        )
        allowed = m["key"] == "home" or (may(src["pages"]) if "module" in m else bool(screens))
        if allowed:
            out.append(
                {
                    "key": m["key"],
                    "slot": m["slot"],
                    "group": m["group"],
                    "title": m.get("title") or src["title"],
                    "icon": m["icon"],
                    "note": m["note"],
                    "url": rebuilt or src["url"],
                    "screens": screens,
                    "sub": m.get("sub", False),
                    "locked": any(s["locked"] for s in screens) if screens else admin and src["url"] not in REDESIGNED,
                }
            )
    return out


# ------------------------------------------------------------------ Home: what needs this person today
def _count(sql: str, params=()) -> int:
    with db.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()["n"]


def _orders(user, can: Callable[..., bool]) -> Iterator[tuple]:
    screens = (
        ("godown", "o2d_godown", "New orders waiting for the godown"),
        ("godown_dispatch", "o2d_godown_dispatch", "Orders ready to leave the godown"),
        ("shop_dispatch", "o2d_shop_dispatch", "Orders for shop dispatch and receiving"),
        ("receiving", "o2d_receiving", "Delivered orders waiting for receiving details"),
    )
    mine = [s for s in screens if can(s[1])]
    if mine:
        n = o2d_screens.waiting_counts(user)
        yield from ((n[view], text, "/sales/#" + view) for view, _page, text in mine)


def _payments(user, can) -> Iterator[tuple]:
    if can("pay_account"):
        yield (
            _count("SELECT count(*) AS n FROM fact_payment_txn WHERE status = 'Pending'"),
            "Payments to approve",
            "/payments/#txn",
        )


def _tasks(user, can) -> Iterator[tuple]:
    if can("deleg_manage"):
        yield (
            _count("SELECT count(*) AS n FROM fact_task WHERE status = 'Completed By Staff'"),
            "Finished tasks to review",
            "/delegation/#all",
        )
    if can("deleg_mine"):
        yield (
            _count(
                "SELECT count(*) AS n FROM fact_task WHERE status = 'Pending' AND staff_user_key = %s",
                (user["user_key"],),
            ),
            "Tasks for you to finish",
            "/delegation/#mine",
        )


def _checklist(user, can) -> Iterator[tuple]:
    if can("chk_mine"):
        mine = checklist.mine("", user)
        yield len(mine["overdue"]) + len(mine["dueToday"]), "Checklist items due", "/delegation/#chkmine"


def _attendance(user, can) -> Iterator[tuple]:
    if can("att_owner"):
        yield attendance.waiting_punch_reviews(), "Attendance punches to check", "/attendance/dashboard.html#today"


def _setup(user, can) -> Iterator[tuple]:
    if user["role"] == "admin":
        yield access.pending_count(user)["pending"], "People asking for access", "/#setup/access"
        yield module_admin.masters_pending(user)["total"], "New list values to review", "/#setup/lists"


NEEDS = (_setup, _payments, _orders, _tasks, _checklist, _attendance)


def needs_for(user) -> list[dict]:
    """What waits for this person, only for work they can really do (not View only pages). Zero = not listed."""
    held = access.effective_access(user)
    out = []
    for source in NEEDS:
        try:
            out += [
                {"count": n, "text": text, "url": url}
                for n, text, url in source(user, lambda page: held.get(page) == "edit")
                if n
            ]
        except (
            Exception
        ):  # one broken count must not take Home away from everybody; it is logged, and the rest still shows
            log.exception("Home: could not work out %s", source.__name__)
    return out


# ------------------------------------------------------------------ Home: a few figures in each module's box
# Each comes from the module's own function with the person's own rights, so a box says what the screen behind it says.
def _fig(label: str, value, kind: str = "number", alert: bool = False) -> dict:
    return {"label": label, "value": float(value) if kind == "money" else value, "kind": kind, "alert": alert}


def _fig_dashboard(user, held) -> list[dict]:
    if "dashboard_overview" not in held:
        return []
    today = mc.today_ist()
    return [
        _fig("Orders today", dashboard.headline(today, today)["orders"]),
        _fig("Orders, 30 days", dashboard.headline(today - timedelta(days=29), today)["orders"]),
    ]


def _fig_o2d(user, held) -> list[dict]:
    if not held & set(access.ORDER_PAGES):
        return []
    n = dashboard.orders_now()
    return [_fig("Open orders", n["open"]), _fig("Delivered today", n["delivered_today"])]


def _fig_purchase(user, held) -> list[dict]:
    site = purchase._dashboard(user)  # "admin" = every site
    with db.cursor() as cur:
        rows = purchase.purchase_figures(cur, mc.today_ist().replace(day=1))
    rows = [r for r in rows if site in ("admin", r["slug"])]
    return [
        _fig("Month's entries", sum(r["entries"] for r in rows)),
        _fig("Month's value", sum(r["amount"] for r in rows), "money"),
    ]


def _fig_payments(user, held) -> list[dict]:
    if not held & {"pay_account", "pay_cashier"}:
        return []
    d = payments.dashboard(company="", date_from="", date_to="", user=user)
    when = ", today" if d["scopeLabel"] == "Today's Summary" else ""
    return [_fig("Cash in hand" + when, d["cashInHand"], "money"), _fig("Bank" + when, d["bankBalance"], "money")]


def _fig_delegation(user, held) -> list[dict]:
    if "deleg_manage" in held:
        with db.cursor() as cur:
            t = delegation.task_figures(cur, mc.today_ist())
        return [_fig("Open tasks", t["open_n"]), _fig("Overdue", t["overdue"], alert=t["overdue"] > 0)]
    if "deleg_mine" in held:
        mine = "SELECT count(*) AS n FROM fact_task WHERE status = 'Pending' AND staff_user_key = %s"
        return [
            _fig("Your open tasks", _count(mine, (user["user_key"],))),
            _fig("Your score", delegation.my_score(user)["totalScore"]),
        ]
    return []


def _fig_decor(user, held) -> list[dict]:
    sites = decor.get_clients(user, decor._who(user), {})["active"]
    return [_fig("Active sites", len(sites)), _fig("Balance due", sum(s["balance"] for s in sites), "money")]


def _fig_attendance(user, held) -> list[dict]:
    n = attendance.today_figures()
    return [_fig("Marked today", n["marked"]), _fig("Not marked yet", n["missing"])]


def _fig_setup(user, held) -> list[dict]:
    members = "SELECT count(*) AS n FROM dim_user WHERE deleted_at IS NULL AND password_hash <> %s"
    asking, new = access.pending_count(user)["pending"], module_admin.masters_pending(user)["total"]
    return [
        _fig("Active members", _count(members, (auth.DISABLED_HASH,))),
        _fig("Waiting for you", asking + new, alert=asking + new > 0),
    ]


FIGURES: dict[str, Callable] = {
    "dashboard": _fig_dashboard,
    "o2d": _fig_o2d,
    "purchase": _fig_purchase,
    "payments": _fig_payments,
    "delegation": _fig_delegation,
    "decor": _fig_decor,
    "attendance_owner": _fig_attendance,
    "setup": _fig_setup,
}


def figures_for(user) -> dict[str, list[dict]]:
    """module key -> its figures, only for the modules in this person's menu."""
    held, out = access.effective_pages(user), {}
    for m in menu_for(user):
        source = FIGURES.get(m["key"])
        try:
            out[m["key"]] = source(user, held) if source else []
        except Exception:  # one broken figure must not take the others away; it is logged
            log.exception("Home: no figures for %s", m["key"])
            out[m["key"]] = []
    return out


# ------------------------------------------------------------------ Ctrl+K: records (the screens come with the menu)
def search_for(user, text: str) -> list[dict]:
    """Orders matching what was typed, each with the address that opens it for this person."""
    held = access.effective_pages(user)
    full = bool(held & set(access.DASHBOARD_PAGES))  # may open the order's full details
    screen = next((s["view"] for s in access.O2D_SCREENS if s["search"] and s["page"] in held), None)
    if not (full or screen):
        return []
    lookup = O2D_NEW.get(str(screen), f"/sales/#{screen}")  # the screen that looks a bill number up
    return [
        {
            "title": f"{o['dcNo'] or 'No bill number'}  ·  {o['shippingLocation'] or 'No address'}",
            "note": f"{o['stage']}, Sl {o['slNo']}",
            "url": f"/#order/{o['slNo']}" if full else f"{lookup}/{quote(o['dcNo'], safe='')}",
        }
        for o in o2d_screens.find_orders(user, text)
        if full or o["dcNo"]
    ]


@router.get("/menu")
def menu(user=Depends(ANY)):
    return {"name": user["display_name"], "role": user["role"], "modules": menu_for(user)}


@router.get("/home")
def home(user=Depends(ANY)):
    return {"needs": needs_for(user)}


@router.get("/figures")
def figures(user=Depends(ANY)):
    return {"modules": figures_for(user)}


@router.get("/search")
def search(q: str = Query(default="", max_length=100), user=Depends(ANY)):
    return {"results": search_for(user, q) if len(q.strip()) >= 2 else []}
