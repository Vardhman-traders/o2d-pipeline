# ruff: noqa: F811  (the shared fixtures are imported by name, the usual pytest pattern in this repo)
"""The common structure (app/shell.py): the menu, "Needs you today" on Home and the Ctrl+K search.
They show a person only what the person's rights open, and Home counts exactly what the screens themselves list."""

import re
import uuid
from datetime import date, timedelta

from app import access, attendance, db, delegation, modcommon, o2d_screens, shell
from tests.conftest import ROOT, bill_no
from tests.test_modules import days  # noqa: F401  (fixture)
from tests.test_o2d_screens import add, client, ensure_date, login, seed  # noqa: F401  (fixtures)


def _menu(client, h) -> dict:
    return {m["key"]: m for m in client.get("/app/menu", headers=h).json()["modules"]}


def _needs(client, h) -> dict:
    r = client.get("/app/home", headers=h)
    assert r.status_code == 200, r.text
    return {n["url"]: n["count"] for n in r.json()["needs"]}


def _give(db_conn, h, client, *pages, view_only=False):
    """Give exactly these pages to the signed-in person, on top of their role."""
    me = client.get("/auth/me", headers=h).json()["user_key"]
    with db_conn.cursor() as cur:
        for p in pages:
            cur.execute(
                "INSERT INTO user_page_access (user_key, page_key, allowed, view_only) VALUES (%s, %s, true, %s) "
                "ON CONFLICT (user_key, page_key) DO UPDATE SET allowed = true, view_only = excluded.view_only",
                (me, p, view_only),
            )
    db_conn.commit()


# ------------------------------------------------------------------ the menu
def test_every_module_is_in_the_menu_once_with_a_key_of_its_own():
    assert {m["key"] for m in access.MODULES} == {m["module"] for m in shell.MENU if "module" in m}
    assert len({m["slot"] for m in shell.MENU}) == len(shell.MENU) == len({m["key"] for m in shell.MENU})
    assert 4 not in {m["slot"] for m in shell.MENU}  # Alt 4 is kept for Stock
    known = set(access.PAGES) | {"admin"}
    assert all(set(pages) <= known for m in shell.MENU for _t, _u, pages in m["screens"])


def test_every_address_in_the_menu_is_a_page(client, db_conn, seed):
    menu = _menu(client, login(client, db_conn, "admin"))
    assert list(menu) == [m["key"] for m in shell.MENU]  # the admin has everything
    for m in menu.values():
        for url in [m["url"], *(s["url"] for s in m["screens"])]:
            page = client.get(url.split("#")[0])
            assert page.status_code == 200 and "ui/shell.js" in page.text, url


def test_the_menu_shows_only_what_the_person_may_open(client, db_conn, seed):
    shop = _menu(client, login(client, db_conn, "shop"))
    assert "setup" not in shop and "dashboard" not in shop and "payments" not in shop
    assert "/sales/#shop" in {s["url"] for s in shop["o2d"]["screens"]}
    assert "/sales/#godown" not in {s["url"] for s in shop["o2d"]["screens"]}
    h = login(client, db_conn, "cartage")
    before = _menu(client, h)
    _give(db_conn, h, client, "pay_expense")
    after = _menu(client, h)
    assert "payments" not in before and [s["title"] for s in after["payments"]["screens"]] == ["Regular expenses"]


def test_the_common_addresses_need_a_sign_in(client, db_conn, seed):
    for path in ("/app/menu", "/app/home", "/app/figures", "/app/search?q=abc"):
        assert client.get(path).status_code in (401, 403)
        assert client.get(path, headers=login(client, db_conn, "shop", must_change=True)).status_code == 403
    assert client.get("/app/menu", headers=login(client, db_conn, "shop")).headers["cache-control"] == "no-store"


# ------------------------------------------------------------------ Home
def test_home_counts_what_the_screens_list(client, db_conn, seed):
    admin = login(client, db_conn, "admin")
    today = date.today()
    ensure_date(db_conn, today)
    first = _needs(client, admin)
    dcs = [bill_no() for _ in range(5)]
    for dc in dcs:
        assert add(client, admin, today, dc)["success"]
    with db_conn.cursor() as cur:  # one order in each place, plus one left with the godown
        cur.execute(
            "INSERT INTO dim_delivery_status (status_name, dispatch_route) "
            "VALUES ('Home test godown', 'godown'), ('Home test shop', 'shop') "
            "ON CONFLICT DO NOTHING"
        )
        for dc, status, delivered in (
            (dcs[1], "Home test godown", None),
            (dcs[2], "Home test shop", None),
            (dcs[3], "Home test godown", today),
        ):
            cur.execute(
                "UPDATE fact_orders SET delivery_status_key = "
                "(SELECT status_key FROM dim_delivery_status WHERE status_name = %s), "
                "material_delivery_datetime = %s WHERE dc_inv_no = %s",
                (status, delivered, dc),
            )
        cur.execute("UPDATE fact_orders SET is_cancelled = true WHERE dc_inv_no = %s", (dcs[4],))
    db_conn.commit()
    now = _needs(client, admin)
    added = {
        view: now.get("/sales/#" + view, 0) - first.get("/sales/#" + view, 0)
        for view in ("godown", "godown_dispatch", "shop_dispatch", "receiving")
    }
    assert added == {
        "godown": 1,
        "godown_dispatch": 1,
        "shop_dispatch": 1,
        "receiving": 1,
    }  # the cancelled order is nowhere
    for view, path in (
        ("godown", "/o2d/godown"),
        ("godown_dispatch", "/o2d/dispatch?view_as=godown_dispatch"),
        ("shop_dispatch", "/o2d/dispatch?view_as=shop_dispatch"),
        ("receiving", "/o2d/receiving"),
    ):
        assert now["/sales/#" + view] == len(client.get(path, headers=admin).json()["pending"]), view
    godown = _needs(client, login(client, db_conn, "godown"))
    assert godown["/sales/#godown"] == now["/sales/#godown"] and "/sales/#receiving" not in godown


def test_home_counts_payments_tasks_and_checklists(client, db_conn, days, seed):
    admin, worker = login(client, db_conn, "admin"), login(client, db_conn, "cartage")
    _give(db_conn, worker, client, "deleg_mine", "chk_mine")
    me = client.get("/auth/me", headers=worker).json()
    ensure_date(db_conn, date.today() + timedelta(days=1))
    assert _needs(client, worker) == {}
    r = client.post(
        "/delegation/tasks",
        headers=admin,
        json={
            "staffId": me["username"],
            "staffName": me["display_name"],
            "desc": "Count the tins",
            "dueDate": (date.today() + timedelta(days=1)).isoformat(),
        },
    )
    assert r.status_code == 200, r.text
    assert _needs(client, worker) == {"/delegation/#mine": 1}
    waiting = _needs(client, admin).get("/payments/#txn", 0)
    assert waiting == client.get("/payments/dashboard", headers=admin).json()["pendingEntries"]
    with db_conn.cursor() as cur:
        cur.execute("UPDATE fact_task SET status = 'Completed By Staff' WHERE staff_user_key = %s", (me["user_key"],))
    db_conn.commit()
    assert _needs(client, worker) == {} and _needs(client, admin)["/delegation/#all"] >= 1


def test_home_lists_people_asking_for_access_and_punches_like_their_screens(client, db_conn, seed):
    admin = login(client, db_conn, "admin")
    before = _needs(client, admin).get("/#setup/access", 0)
    r = client.post(
        "/access/request",
        headers=login(client, db_conn, "cartage"),
        json={"page_key": "pay_expense", "reason": "For the petty cash"},
    )
    assert r.status_code in (200, 201), r.text
    assert _needs(client, admin)["/#setup/access"] == before + 1
    assert attendance.waiting_punch_reviews() == attendance.get_punch_reviews(None)["pending"]


def test_view_only_work_is_not_asked_of_a_person(client, db_conn, seed):
    admin, looker = login(client, db_conn, "admin"), login(client, db_conn, "cartage")
    ensure_date(db_conn, date.today())
    assert add(client, admin, date.today(), bill_no())["success"]
    _give(db_conn, looker, client, "o2d_godown", view_only=True)
    assert "o2d" in _menu(client, looker) and _needs(client, looker) == {}


def test_one_broken_count_does_not_take_home_away(client, db_conn, seed, monkeypatch):
    admin = login(client, db_conn, "admin")
    ensure_date(db_conn, date.today())
    assert add(client, admin, date.today(), bill_no())["success"]

    def broken(user, can):
        raise RuntimeError("no")
        yield

    monkeypatch.setattr(shell, "NEEDS", (broken, *shell.NEEDS))
    assert _needs(client, admin)["/sales/#godown"] >= 1


# ------------------------------------------------------------------ the figures in the boxes
def _figs(client, h) -> dict:
    r = client.get("/app/figures", headers=h)
    assert r.status_code == 200, r.text
    return {key: {f["label"]: f["value"] for f in figs} for key, figs in r.json()["modules"].items()}


def test_the_boxes_say_what_the_screens_say(client, db_conn, days, seed):
    admin = login(client, db_conn, "admin")
    today = o2d_screens.today_ist()
    ensure_date(db_conn, today)
    before = _figs(client, admin)
    assert set(before) == {m["key"] for m in shell.MENU}
    assert all(len(figs) == 2 for key, figs in before.items() if key != "home")
    dcs = [bill_no() for _ in range(3)]
    for dc in dcs:
        assert add(client, admin, today, dc)["success"]
    with db_conn.cursor() as cur:
        cur.execute("UPDATE fact_orders SET is_cancelled = true WHERE dc_inv_no = %s", (dcs[2],))
        cur.execute("UPDATE fact_orders SET material_delivery_datetime = now() WHERE dc_inv_no = %s", (dcs[1],))
    db_conn.commit()
    now = _figs(client, admin)
    assert (
        now["dashboard"]["Orders today"] - before["dashboard"]["Orders today"] == 2
    )  # the cancelled one is not counted
    assert now["o2d"]["Open orders"] - before["o2d"]["Open orders"] == 2
    assert now["o2d"]["Delivered today"] - before["o2d"]["Delivered today"] == 1

    money = client.get("/payments/dashboard", headers=admin).json()
    assert now["payments"] == {"Cash in hand": money["cashInHand"], "Bank": money["bankBalance"]}
    story = client.get(
        "/admin/dashboard", params={"date_from": today.replace(day=1), "date_to": today}, headers=admin
    ).json()
    assert now["purchase"]["Month's value"] == story["purchase"]["amount"]
    with db.cursor() as cur:
        tasks = delegation.task_figures(cur, today)
    assert now["delegation"] == {"Open tasks": tasks["open_n"], "Overdue": tasks["overdue"]}
    assert now["purchase"]["Month's entries"] == story["purchase"]["entries"]
    att = attendance.get_today_attendance(None)
    assert now["attendance_owner"] == {"Marked today": len(att["marked"]), "Not marked yet": len(att["absent"])}
    members = [u for u in client.get("/admin/users", headers=admin).json() if not u["disabled"]]
    assert now["setup"]["Active members"] == len(members)


def test_the_boxes_follow_a_persons_rights(client, db_conn, seed):
    assert set(_figs(client, login(client, db_conn, "shop"))) <= {"home", "o2d", "delegation"}
    h = login(client, db_conn, "cartage")
    _give(db_conn, h, client, "pay_expense", "dashboard_orders")
    figs = _figs(client, h)
    assert figs["payments"] == {} and figs["dashboard"] == {}  # expenses only: no cash, no bank; no overview: no totals
    cashier = _figs(client, login(client, db_conn, "cashier"))
    assert "Cash in hand" not in cashier.get("payments", {})  # a cashier sees today's money only, and the box says so


# ------------------------------------------------------------------ what is left to redesign
def test_only_the_admin_sees_which_screens_are_left(client, db_conn, seed):
    menu = _menu(client, login(client, db_conn, "admin"))
    urls = {u for m in menu.values() for u in [m["url"], *(s["url"] for s in m["screens"])]}
    assert shell.REDESIGNED <= urls  # a wrongly typed address would stay locked for ever
    assert not menu["home"]["locked"] and not menu["dashboard"]["locked"]
    assert menu["purchase"]["locked"] and menu["setup"]["locked"]
    for role in ("shop", "godown"):
        staff = _menu(client, login(client, db_conn, role))
        assert not any(m["locked"] or any(s["locked"] for s in m["screens"]) for m in staff.values())


# ------------------------------------------------------------------ Ctrl+K
def test_search_finds_an_order_by_number_and_by_address(client, db_conn, seed):
    admin = login(client, db_conn, "admin")
    ensure_date(db_conn, date.today())
    place, dc = "Plot " + uuid.uuid4().hex[:8], bill_no()
    assert add(client, admin, date.today(), dc, shippingLocation=place + " 50% Market")["success"]

    def find(q, h=admin):
        return client.get("/app/search", params={"q": q}, headers=h).json()["results"]

    hit = find(dc)[0]
    assert (
        hit["title"].startswith(dc) and hit["url"].startswith("/#order/") and hit["note"].startswith("Awaiting godown")
    )
    assert [r["url"] for r in find(f"market {place}")] == [hit["url"]]  # any order of the words, every word must match
    assert find(place + " elsewhere") == [] and find(dc[0]) == []  # one letter is not a search
    assert [r["url"] for r in find(place + " 50%")] == [hit["url"]] and find(
        place + " 5_%"
    ) == []  # % and _ are ordinary letters
    # the godown has no Dashboard: the same order opens on its own screen
    assert find(dc, login(client, db_conn, "godown"))[0]["url"] == f"/sales/#godown/{dc}"
    # a person who may not see orders finds none
    assert find(dc, login(client, db_conn, "cartage")) == []


def test_an_exact_bill_number_comes_first(client, db_conn, seed):
    admin = login(client, db_conn, "admin")
    ensure_date(db_conn, date.today())
    dc = bill_no()
    assert add(client, admin, date.today(), dc)["success"]
    assert add(client, admin, date.today(), bill_no(), shippingLocation="Near shop " + dc)["success"]
    titles = [r["title"] for r in client.get("/app/search", params={"q": dc}, headers=admin).json()["results"]]
    assert len(titles) == 2 and titles[0].startswith(dc)


# ------------------------------------------------------------------ the font
def test_the_font_is_served_by_the_app_and_allowed_on_every_page(client):
    css = client.get("/ui/shell.css").text
    files = re.findall(r"url\((fonts/[^)]+)\)", css)
    assert len(files) == 2
    for f in files:
        r = client.get("/ui/" + f)
        assert r.status_code == 200 and r.content[:4] == b"wOF2" and r.headers["content-type"] == "font/woff2"
        assert "immutable" in r.headers["cache-control"]
    for page in ("/", "/sales/", "/payments/", "/decor/", "/attendance/dashboard.html"):
        assert "font-src 'self'" in client.get(page).headers["content-security-policy"], page


# ------------------------------------------------------------------ one copy of each shared rule
def test_shared_helpers_have_one_copy():
    assert o2d_screens.today_ist is modcommon.today_ist
    assert access._audit is modcommon.audit
    sources = {p.name: p.read_text(encoding="utf-8") for p in (ROOT / "app").glob("*.py")}
    for rule in ("def today_ist() -> date", "def _audit(cur, admin"):
        assert [n for n, text in sources.items() if rule in text] in ([], ["modcommon.py"]), rule
