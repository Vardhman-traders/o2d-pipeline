"""What every screen has in common: the menu, the "Needs you today" list on Home and the Ctrl+K search.

The website asks these three addresses and so will the mobile app, so both always show a person the same things.
Nothing here gives access: each item is shown from the pages a person already holds (app/access.py), and every
screen keeps checking them for itself.
Adding a module = one entry in MENU (and its pages and entry in access.py).
"""

import logging
from collections.abc import Callable, Iterator
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query

from . import access, attendance, checklist, db, module_admin, o2d_screens

router = APIRouter(prefix="/app", tags=["common structure"])
log = logging.getLogger(__name__)
ANY = access.ANY_LOGGED_IN
ADMIN_ONLY = ("admin",)  # instead of page keys: only the admin
DECOR = ("decor_owner", "decor_staff")
TASKS = ("deleg_mine", "deleg_week", "deleg_scoreboard", "deleg_manage", "chk_mine", "chk_calendar", "chk_manage")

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
        "screens": [(s["label"], "/sales/#" + s["view"], (s["page"],)) for s in access.O2D_SCREENS],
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
_MODULES = {m["key"]: m for m in access.MODULES}


def menu_for(user) -> list[dict]:
    """The modules this person may open, each with the screens they may open in it."""
    held, admin = access.effective_pages(user), user["role"] == "admin"

    def may(pages) -> bool:
        return admin or bool(held & set(pages))

    out = []
    for m in MENU:
        src = _MODULES.get(m.get("module", ""), m)
        screens = [{"title": t, "url": u} for t, u, pages in m["screens"] if may(pages)]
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
                    "url": src["url"],
                    "screens": screens,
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


# ------------------------------------------------------------------ Ctrl+K: records (the screens come with the menu)
def search_for(user, text: str) -> list[dict]:
    """Orders matching what was typed, each with the address that opens it for this person."""
    held = access.effective_pages(user)
    full = bool(held & set(access.DASHBOARD_PAGES))  # may open the order's full details
    screen = next((s["view"] for s in access.O2D_SCREENS if s["search"] and s["page"] in held), None)
    if not (full or screen):
        return []
    return [
        {
            "title": f"{o['dcNo'] or 'No bill number'}  ·  {o['shippingLocation'] or 'No address'}",
            "note": f"{o['stage']}, Sl {o['slNo']}",
            "url": f"/#order/{o['slNo']}" if full else f"/sales/#{screen}/{quote(o['dcNo'], safe='')}",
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


@router.get("/search")
def search(q: str = Query(default="", max_length=100), user=Depends(ANY)):
    return {"results": search_for(user, q) if len(q.strip()) >= 2 else []}
