# ruff: noqa: F811, E501
"""Change list 29 Dec 2026: cancelled orders are not open orders; a deleted member / employee is really gone; every "Manage" level has full
rights in its area; cartage is due (dashboard, reports, delivery report) only once the order is received, for shop and godown both."""
from datetime import timedelta
from urllib.parse import quote

import pytest

from app import attachments, attendance, o2d_cartage, o2d_screens
from tests.test_attendance import own
from tests.test_checklist_expenses_places import grant
from tests.test_modules import PW, FakeStore, days, txn, user  # noqa: F401  (days: a fixture)
from tests.test_o2d_cashier import _dc
from tests.test_o2d_cashier import _status as pay_mode
from tests.test_o2d_screens import add, client, ensure_date, login, seed  # noqa: F401  (fixtures)

JPEG = "data:image/jpeg;base64,/9j/4AAQSkZJRg=="


@pytest.fixture()
def store(monkeypatch):
    for k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
        monkeypatch.setenv(k, "bkt" if k == "R2_BUCKET" else "x")
    monkeypatch.setenv("VT_PHOTO_DUPLICATE_CHECK", "off")
    fake = FakeStore()
    attachments.set_storage(fake)
    yield fake
    attachments.set_storage(None)


def _key(db_conn, username):
    with db_conn.cursor() as cur:
        cur.execute("SELECT user_key FROM dim_user WHERE username = %s", (username,))
        return cur.fetchone()[0]


def _one(db_conn, sql, *params):
    db_conn.rollback()
    with db_conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()


# ------------------------------------------------------------------ 1. cancelled orders
def test_cancelled_orders_are_not_open_orders(client, db_conn, seed):
    admin, today = login(client, db_conn, "admin"), o2d_screens.today_ist()
    ensure_date(db_conn, today)
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO dim_submission_type (type_name) VALUES ('Cancelled') ON CONFLICT DO NOTHING")
    db_conn.commit()
    summary = lambda: client.get("/admin/orders/summary", headers=admin).json()  # noqa: E731
    before = summary()
    running, by_status, by_type = (add(client, admin, today, _dc())["slNo"] for _ in range(3))
    assert client.put(f"/o2d/orders/{by_status}/admin", headers=admin, json={"deliveryStatus": "Cancelled"}).json()["success"]
    with db_conn.cursor() as cur:       # cancelled through the submission type: the is_cancelled flag stays off
        cur.execute("UPDATE fact_orders SET submission_type_key = (SELECT submission_type_key FROM dim_submission_type WHERE lower(type_name) = 'cancelled' LIMIT 1) "
                    "WHERE sl_no = %s", (by_type,))
    db_conn.commit()
    after = summary()
    assert {k: after[k] - before[k] for k in ("open", "in_progress", "cancelled", "active", "total")} == {
        "open": 1, "in_progress": 1, "cancelled": 2, "active": 1, "total": 3}

    def listed(**q):
        rows = client.get("/admin/orders/search", params={"limit": 200, "sort": "sl_no", "dir": "desc", **q}, headers=admin).json()["rows"]
        return {r["sl_no"] for r in rows} & {running, by_status, by_type}
    assert listed(view="open") == listed(view="in_progress") == listed(view="active") == listed(cancelled="exclude") == {running}
    assert listed(view="cancelled") == listed(cancelled="only") == {by_status, by_type}


# ------------------------------------------------------------------ 2. removing people
def test_a_member_with_records_in_every_module_can_be_deleted(client, db_conn, days, seed, store):
    admin = login(client, db_conn, "admin")
    who, name = user(client, db_conn, "staff")
    key = _key(db_conn, name)
    grant(db_conn, name, "pay_account", "pay_txn_manage", "pay_expense_manage", "pay_challan", "deleg_mine", "chk_mine", "chk_calendar", "po_all", "o2d_shop")
    attendance.sync_members(force=True)
    assert client.post("/payments/transactions", json=txn(), headers=who).json()["success"]
    boot = client.get("/payments/expenses/bootstrap", headers=who).json()
    spent = client.post("/payments/expenses/entries", headers=who, json={"kind": "Expense", "amount": 5, "category": boot["categories"][0], "description": "x"})
    challan = client.post("/payments/challans", headers=who, json={"data": JPEG, "reference": "R"})
    assert spent.status_code == challan.status_code == 201
    due = (days + timedelta(days=2)).isoformat()
    assert client.post("/delegation/tasks", headers=admin, json={"staffId": name, "desc": "T", "dueDate": due}).json().startswith("Task assigned")
    assert client.post("/checklist/checklists", headers=admin, json={"title": "C " + name, "category": "GST", "assignee": name, "frequency": "Once",
                                                                     "startDate": days.isoformat()}).status_code == 201
    assert client.post("/purchase/entries/shop", headers=who, json={"vendorName": "V", "materialReceivedDate": days.isoformat()}).json()["success"]
    sl = add(client, who, days, _dc())["slNo"]

    # work still waits for them: refused, and the message says what
    r = client.delete(f"/admin/users/{key}", headers=admin)
    assert r.status_code == 409 and "1 pending task(s) in Delegation (T-" in r.json()["detail"] and f"1 running checklist(s) (C {name})" in r.json()["detail"]
    assert client.get("/auth/me", headers=who).status_code == 200                         # nothing happened to them
    task = _one(db_conn, "SELECT task_no FROM fact_task WHERE staff_user_key = %s", key)[0]
    assert client.delete(f"/delegation/tasks/{task}", headers=admin).json() == "Task deleted."
    assert "task" not in client.delete(f"/admin/users/{key}", headers=admin).json()["detail"].split("(C ")[0]
    item = next(i for i in client.get("/checklist/mine", headers=who).json()["dueToday"])
    assert client.post(f"/checklist/occurrences/{item['key']}/mark", json={"status": "Done"}, headers=who).status_code == 200   # done: no longer waiting
    r = client.delete(f"/admin/users/{key}", headers=admin)
    assert r.status_code == 200, r.text
    assert r.json()["orders_reassigned"] == 1 and "Their name stays" in r.json()["note"]
    # gone from every list, signed out, no access left, and cannot be touched again
    assert key not in {u["user_key"] for u in client.get("/admin/users", headers=admin).json()}
    assert client.get("/auth/me", headers=who).status_code == 401
    assert client.post("/auth/login", json={"username": name, "password": PW}).status_code == 401
    assert client.delete(f"/admin/users/{key}", headers=admin).status_code == 404
    assert client.post(f"/admin/users/{key}/reset-password", headers=admin, json={"password": "Another-Pass-1"}).status_code == 404
    assert _one(db_conn, "SELECT count(*) FROM user_page_access WHERE user_key = %s", key)[0] == 0
    # the old entries still say who made them; the order went to the admin
    assert _one(db_conn, "SELECT count(*) FROM fact_payment_txn WHERE created_by_user_key = %s", key)[0] == 1
    assert _one(db_conn, "SELECT created_by_user_key FROM fact_orders WHERE sl_no = %s", sl)[0] != key
    # removed in Attendance too, and the username is free again
    emp = _one(db_conn, "SELECT is_active, user_key FROM dim_att_employee WHERE employee_name = %s", name.title())
    assert emp == (False, None)
    assert client.post("/admin/users", headers=admin, json={"username": name, "display_name": name.title(), "role": "shop", "password": PW + "-long"}).status_code == 201
    attendance.sync_members(force=True)      # the same person back: on the attendance list again
    assert _one(db_conn, "SELECT is_active FROM dim_att_employee WHERE employee_name = %s", name.title())[0] is True
    # the database is shared by the whole session and other tests count these two lists
    assert client.delete(f"/payments/expenses/entries/{spent.json()['key']}", headers=admin).status_code == 200
    assert client.delete(f"/payments/challans/{challan.json()['key']}", headers=admin).status_code == 200


def test_a_member_without_records_leaves_the_database(client, db_conn, seed):
    admin = login(client, db_conn, "admin")
    _, name = user(client, db_conn, "shop")
    key = _key(db_conn, name)
    assert client.delete(f"/admin/users/{key}", headers=admin).status_code == 200
    assert _one(db_conn, "SELECT count(*) FROM dim_user WHERE user_key = %s", key)[0] == 0


def test_a_removed_and_deleted_attendance_employee_does_not_come_back(client, db_conn, seed):
    admin = login(client, db_conn, "admin")
    _, name = user(client, db_conn, "shop")
    shown = "Asha D'Souza " + name[-6:]
    with db_conn.cursor() as cur:
        cur.execute("UPDATE dim_user SET display_name = %s WHERE username = %s", (shown, name))
    db_conn.commit()

    def employee():
        attendance.sync_members(force=True)
        return next((e for e in own(client, admin, "getAllEmployees")["employees"] if e["name"] == shown), None)
    assert employee()["active"] is True
    assert own(client, admin, "deleteEmployee", shown)["status"] == "ok"
    assert employee()["active"] is False                                                # Remove holds
    assert own(client, admin, "purgeEmployee", shown, True)["status"] == "ok"
    assert employee() is None                                                           # Delete holds, although the login still exists
    assert own(client, admin, "addEmployee", shown, "Shop")["status"] == "ok"
    assert employee()["active"] is True                                                 # adding them by name brings them back
    # the list's Delete button: straight away, without Remove first - and it still asks when there is history
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO fact_att_advance (employee_key, advance_date, amount) SELECT employee_key, current_date, 5 FROM dim_att_employee WHERE employee_name = %s", (shown,))
    db_conn.commit()
    asked = own(client, admin, "purgeEmployee", shown, False, True)
    assert asked["status"] == "has_history" and employee()["active"] is True
    assert own(client, admin, "purgeEmployee", shown, True, True)["status"] == "ok" and employee() is None


# ------------------------------------------------------------------ 3. "Manage" = full rights in its area
def test_manage_orders_alone_can_do_everything_to_any_order(client, db_conn, seed, store):
    today = o2d_screens.today_ist()
    ensure_date(db_conn, today)
    boss, boss_name = user(client, db_conn, "staff")
    looker, look_name = user(client, db_conn, "staff")
    grant(db_conn, boss_name, "o2d_manage", "o2d_delete")      # Manage + delete, nothing else: the level opens All orders by itself
    grant(db_conn, look_name, "dashboard_orders")
    grant(db_conn, look_name, "o2d_manage", view_only=True)
    assert client.get("/admin/orders/search", headers=boss).status_code == 200

    dc = _dc()
    sl = add(client, boss, today, dc)["slNo"]                                                               # add
    edit = lambda who, **f: client.put(f"/o2d/orders/{sl}/admin", headers=who, json=f)  # noqa: E731
    assert edit(boss, shippingLocation="Rohini", deliveryStatus="Delivered").json()["success"]              # edit
    img = {"Content-Type": "image/jpeg"}
    photo = lambda who, kind: client.post(f"/o2d/orders/{sl}/photos?kind={kind}", headers={**who, **img}, content=b"\xff\xd8\xff" + kind.encode())  # noqa: E731
    ids = [photo(boss, k).json()["id"] for k in ("dispatch", "receiving")]                                  # attach
    assert client.delete(f"/o2d/orders/{sl}/photos/{ids[0]}", headers=looker).status_code == 403
    assert client.delete(f"/o2d/orders/{sl}/photos/{ids[0]}", headers=boss).status_code == 200              # remove ...
    assert photo(boss, "dispatch").status_code == 200                                                       # ... and attach another
    assert len(client.get(f"/o2d/orders/{sl}/photos", headers=boss).json()["photos"]) == 2
    assert edit(boss, deliveryStatus="Cancelled").json()["success"]                                         # cancel
    assert client.get(f"/admin/orders/{sl}/detail", headers=boss).json()["order"]["stage"] == "Cancelled"
    with db_conn.cursor() as cur:
        cur.execute("UPDATE fact_orders SET archived_at = now() WHERE sl_no = %s", (sl,))
    db_conn.commit()
    assert client.put(f"/o2d/orders/{sl}/admin?archived=true", headers=boss, json={"detailedRemarks": "archived edit"}).json()["success"]
    assert client.get(f"/o2d/orders/{sl}/photos", headers=boss).status_code == 200
    # View only never gets any of it
    assert photo(looker, "dispatch").status_code == 403 and edit(looker, detailedRemarks="x").status_code == 403
    assert client.delete(f"/orders/{sl}?archived=true", headers=looker).status_code == 403
    assert client.post("/o2d/orders", headers=looker, json={"orderRcvdDate": today.isoformat(), "orderVia": "Call", "dcNo": _dc(), "typeOfSubmission": "Challan"}).status_code == 403
    assert client.delete(f"/orders/{sl}?archived=true", headers=boss).status_code == 200                    # delete
    assert _one(db_conn, "SELECT count(*) FROM fact_orders WHERE sl_no = %s", sl)[0] == 0
    assert _one(db_conn, "SELECT admin_username FROM admin_audit_log WHERE action = 'order.delete' AND target = %s", str(sl))[0] == boss_name


def test_manage_orders_without_delete_edits_and_cancels_but_deletes_nothing(client, db_conn, seed, store):
    today = o2d_screens.today_ist()
    ensure_date(db_conn, today)
    admin = login(client, db_conn, "admin")
    who, name = user(client, db_conn, "staff")
    level = lambda lv: client.put(f"/admin/access/areas/users/{_key(db_conn, name)}", headers=admin, json={"area": "o2d_manage", "level": lv})  # noqa: E731
    assert level("manage").json()["effective"]["level"] == "manage"
    pages = client.get("/auth/me", headers=who).json()["pages"]
    assert "dashboard_orders" in pages and "o2d_delete" not in pages
    sl = add(client, who, today, _dc())["slNo"]
    photo = client.post(f"/o2d/orders/{sl}/photos?kind=dispatch", headers={**who, "Content-Type": "image/jpeg"}, content=b"\xff\xd8\xffx").json()["id"]
    assert client.put(f"/o2d/orders/{sl}/admin", headers=who, json={"detailedRemarks": "edited"}).json()["success"]
    assert client.put(f"/o2d/orders/{sl}/admin", headers=who, json={"deliveryStatus": "Cancelled"}).json()["success"]
    refused = client.delete(f"/orders/{sl}", headers=who)
    assert refused.status_code == 403 and "Manage + delete" in refused.json()["detail"]
    assert client.delete(f"/o2d/orders/{sl}/photos/{photo}", headers=who).status_code == 403
    # the delete page on its own does nothing
    alone, alone_name = user(client, db_conn, "staff")
    grant(db_conn, alone_name, "dashboard_orders", "o2d_delete")
    assert client.delete(f"/orders/{sl}", headers=alone).status_code == 403
    # one level up: both work; and back down again
    assert level("delete").json()["effective"]["level"] == "delete"
    assert client.delete(f"/o2d/orders/{sl}/photos/{photo}", headers=who).status_code == 200
    assert client.delete(f"/orders/{sl}", headers=who).status_code == 200
    assert level("manage").json()["effective"]["pages"] == ["o2d_manage"]


def test_whoever_managed_orders_before_the_split_keeps_deleting(client, db_conn, seed):
    from tests.conftest import ROOT
    keeps, looks, blocked, none = (user(client, db_conn, "staff")[1] for _ in range(4))
    grant(db_conn, keeps, "o2d_manage")
    grant(db_conn, looks, "o2d_manage", view_only=True)
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO user_page_access (user_key, page_key, allowed) VALUES (%s, 'o2d_manage', false)", (_key(db_conn, blocked),))
        cur.execute("INSERT INTO page_access (page_key, role) VALUES ('o2d_manage', 'runner')")
        cur.execute((ROOT / "migrations/066_manage_orders_delete_level.sql").read_text(encoding="utf-8"))
        cur.execute("SELECT u.username, x.allowed, x.view_only FROM user_page_access x JOIN dim_user u USING (user_key) "
                    "WHERE x.page_key = 'o2d_delete' AND u.username = ANY(%s)", ([keeps, looks, blocked, none],))
        got = {r[0]: r[1:] for r in cur.fetchall()}
        cur.execute("SELECT count(*) FROM page_access WHERE page_key = 'o2d_delete' AND role = 'runner'")
        by_role = cur.fetchone()[0]
    db_conn.rollback()
    assert got == {keeps: (True, False), looks: (True, True), blocked: (False, False)} and by_role == 1


def test_manage_transactions_and_challans_have_full_rights(client, db_conn, days, seed, store):
    maker, maker_name = user(client, db_conn, "accounts")
    boss, boss_name = user(client, db_conn, "cashier")
    grant(db_conn, maker_name, "pay_challan")
    grant(db_conn, boss_name, "pay_account", "pay_txn_manage", "pay_challan", "pay_challan_manage")
    mine = client.post("/payments/transactions", json=txn(), headers=maker).json()["txnId"]
    assert client.post(f"/payments/transactions/{mine}/clear-warning", headers=maker).status_code == 403
    assert client.get(f"/payments/transactions/{mine}/order-change", headers=boss).status_code == 200
    assert client.post(f"/payments/transactions/{mine}/clear-warning", headers=boss).status_code == 200
    # also when the person holds the Cashier page only
    solo, solo_name = user(client, db_conn, "cashier")
    grant(db_conn, solo_name, "pay_txn_manage")
    assert client.put(f"/payments/transactions/{mine}", json=txn(amount=77, date=(days - timedelta(days=3)).isoformat()), headers=solo).json()["success"]
    assert client.put(f"/payments/transactions/{mine}", json=txn(amount=78), headers=solo).json()["success"]   # a past day's entry of someone else
    assert client.delete(f"/payments/transactions/{mine}", headers=boss).status_code == 200

    ch = client.post("/payments/challans", headers=maker, json={"data": JPEG, "reference": "A"}).json()["key"]
    before = set(store.objects)
    assert client.put(f"/payments/challans/{ch}", headers=boss, json={"reference": "B", "data": JPEG}).status_code == 200
    assert set(store.objects) != before and len(store.objects) == len(before)                                  # the file was replaced
    assert client.delete(f"/payments/challans/{ch}", headers=boss).status_code == 200


def test_manage_expenses_checklists_tasks_and_purchases_have_full_rights(client, db_conn, days, seed, store):
    staff, staff_name = user(client, db_conn, "staff")
    boss, boss_name = user(client, db_conn, "staff")
    grant(db_conn, staff_name, "pay_expense", "deleg_mine", "chk_mine", "po_shop")
    grant(db_conn, boss_name, "pay_expense_manage", "pay_expense_delete", "deleg_mine", "deleg_manage", "deleg_edit",
          "chk_mine", "chk_calendar", "chk_manage", "chk_delete", "po_all")
    # expenses: add money, edit, cancel, delete
    cat = client.get("/payments/expenses/bootstrap", headers=boss).json()["categories"][0]
    spend = lambda who, **k: client.post("/payments/expenses/entries", headers=who, json={"kind": "Expense", "amount": 5, "category": cat, "description": "x", **k})  # noqa: E731
    a, b = spend(staff).json()["key"], spend(staff).json()["key"]
    assert client.post(f"/payments/expenses/entries/{a}/void", headers=boss, json={"reason": "wrong"}).status_code == 200
    assert client.delete(f"/payments/expenses/entries/{b}", headers=staff).status_code == 403
    assert [client.delete(f"/payments/expenses/entries/{k}", headers=boss).status_code for k in (a, b)] == [200, 200]
    # tasks: assign, edit, delete
    due = (days + timedelta(days=2)).isoformat()
    assert client.post("/delegation/tasks", headers=boss, json={"staffId": staff_name, "desc": "Task " + staff_name, "dueDate": due}).json().startswith("Task assigned")
    no = _one(db_conn, "SELECT task_no FROM fact_task WHERE description = %s", "Task " + staff_name)[0]
    assert client.put(f"/delegation/tasks/{no}", headers=boss, json={"desc": "Changed", "dueDate": due}).json() == "Task updated."
    assert client.delete(f"/delegation/tasks/{no}", headers=staff).status_code == 403
    assert client.delete(f"/delegation/tasks/{no}", headers=boss).json() == "Task deleted."
    assert client.delete(f"/delegation/tasks/{no}", headers=boss).json() == "Task Not Found"
    # checklists: create, edit, delete although an item was marked
    body = {"title": "CL " + staff_name, "category": "GST", "assignee": staff_name, "frequency": "Once", "startDate": days.isoformat()}
    ck = client.post("/checklist/checklists", headers=boss, json=body).json()["key"]
    item = next(i for i in client.get("/checklist/mine", headers=staff).json()["dueToday"] if i["title"] == body["title"])
    assert client.post(f"/checklist/occurrences/{item['key']}/mark", json={"status": "Done"}, headers=staff).status_code == 200
    assert client.put(f"/checklist/checklists/{ck}", headers=boss, json={**body, "title": body["title"] + " 2"}).status_code == 200
    assert client.delete(f"/checklist/checklists/{ck}?force=true", headers=boss).status_code == 200
    # purchases: edit with other photos, delete
    url = client.post("/purchase/photos/shop", headers=staff, json={"data": JPEG}).json()["url"]
    pk = client.post("/purchase/entries/shop", headers=staff, json={"vendorName": "V", "materialReceivedDate": days.isoformat(), "photos": url}).json()["rowId"]
    new = client.post("/purchase/photos/shop", headers=boss, json={"data": JPEG}).json()["url"]
    assert client.put(f"/purchase/entries/shop/{pk}", headers=boss, json={"vendorName": "W", "materialReceivedDate": days.isoformat(), "photos": new}).json()["success"]
    row = next(e for e in client.get("/purchase/entries?site=shop", headers=boss).json() if e["vendorName"] == "W")
    assert row["photos"].count("https://") == 1                                                                # the old photo is gone
    assert client.delete(f"/purchase/entries/shop/{pk}", headers=boss).json()["success"]


# ------------------------------------------------------------------ 4. cartage is due when the order is received
@pytest.mark.parametrize("side", ["godown", "shop"])
def test_cartage_shows_only_after_receiving(client, db_conn, seed, side):
    """The order carries a shop advance, so its payment status is filled from the start - the case that made cartage appear at dispatch."""
    from app import daily_reports
    admin, today = login(client, db_conn, "admin"), o2d_screens.today_ist()
    ensure_date(db_conn, today)
    cash, dc = pay_mode(client, admin, True), _dc()
    sl = add(client, login(client, db_conn, "shop"), today, dc, advanceAmount=5000, advanceMode=cash)["slNo"]
    client.put(f"/o2d/orders/{sl}/godown", headers=login(client, db_conn, "godown"), json={"deliveryStatus": "Shop" if side == "shop" else "Delivered"})
    screen = side + "_dispatch"
    who = login(client, db_conn, screen)
    kpi = lambda: float(client.get("/admin/dashboard", headers=admin).json()["headline"]["cartage"])  # noqa: E731
    start = kpi()
    form = {"materialDeliveryDateTime": f"{today}T11:00", "deliveredByWhom": "Amit", "cartage": 333, "paymentStatus": cash, "amountReceived": 5000, "viewAs": screen}
    if side == "godown":      # a receiving date the page sends along by mistake is not a receiving
        form["dateOfReceiving"] = today.isoformat()
    assert client.put(f"/o2d/orders/{sl}/dispatch", headers=who, json=form).json()["success"]

    due = lambda: dc in {o["dcNo"] for o in client.get("/o2d/cartage", headers=admin).json()["orders"]}  # noqa: E731
    in_report = lambda: any(r["dc_inv_no"] == dc for r in o2d_cartage.fetch_cartage(today, today, "Amit"))  # noqa: E731
    daily = lambda: next(r["cartage"] for r in daily_reports.rows_for("Amit", today) if r["dc_inv_no"] == dc)  # noqa: E731
    assert not due() and not in_report() and daily() is None and kpi() == start
    # received: now it is due, everywhere
    done = {"dateOfReceiving": today.isoformat(), "paymentStatus": cash, "amountReceived": 5000}
    if side == "godown":
        r = client.put(f"/o2d/orders/{sl}/receiving", headers=login(client, db_conn, "receiving"), json=done)
    else:
        r = client.put(f"/o2d/orders/{sl}/dispatch", headers=who, json={**form, **done})
    assert r.json()["success"], r.text
    assert due() and in_report() and float(daily()) == 333 and kpi() == start + 333
    for url in ("cartage-by-employee.pdf", f"cartage-detail.xlsx?delivered_by={quote('Amit')}"):
        assert client.get(f"/o2d/reports/{url}", headers=admin).status_code == 200
    # cancelled afterwards: no longer due
    assert client.put(f"/o2d/orders/{sl}/admin", headers=admin, json={"deliveryStatus": "Cancelled"}).json()["success"]
    assert not due() and kpi() == start


def test_the_dispatch_page_does_not_fill_in_a_receiving_date_by_itself():
    from tests.conftest import ROOT
    page = (ROOT / "app/static/sales/index.html").read_text(encoding="utf-8")
    assert "setDatePickerValue('dispatch_dateOfReceiving', o.dateOfReceiving || isoToday_())" not in page
    assert "o.dateOfReceiving || (shopDispatch ? '' : isoToday_())" in page          # the bulk "Mark done" on the shop dispatch screen


def test_every_action_the_attendance_dashboard_calls_is_in_its_bridge():
    """The dashboard's "Delete" for a removed employee did nothing for months: the page called an action the bridge (api.js) did not list."""
    import re

    from tests.conftest import ROOT
    page = (ROOT / "app/static/attendance/dashboard.html").read_text(encoding="utf-8")
    bridge = (ROOT / "app/static/modules/api.js").read_text(encoding="utf-8")
    called = set(re.findall(r"\.(\w+)\(PWD\b", page))
    assert {"deleteEmployee", "purgeEmployee"} <= called
    assert {n for n in called if f"'{n}'" not in bridge} == set()


def test_the_payments_page_is_told_everything_the_server_says_about_the_person(client, db_conn, seed):
    """"Manage" on Transactions showed no Edit / Delete buttons: the bridge (api.js) copied the server's answer field by field and left out
    canManageTxn. Runs the real api.js on the real answer."""
    import json
    import shutil
    import subprocess

    from tests.conftest import ROOT
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    boss, name = user(client, db_conn, "accounts")
    grant(db_conn, name, "pay_account", "pay_txn_manage", "pay_expense_manage", "pay_challan")
    told = client.get("/payments/bootstrap", headers=boss).json()
    assert told["canManageTxn"] is True
    script = """
      const [answer, bridge] = JSON.parse(process.argv[1]);
      global.window = { VT_MODULE: 'payments', location: {} };
      global.document = { addEventListener() {} };
      global.sessionStorage = { getItem: () => 't' };
      global.fetch = async () => ({ ok: true, status: 200, text: async () => JSON.stringify(answer) });
      require(bridge);
      window.VT.run.withSuccessHandler((r) => console.log(JSON.stringify(r))).login();
    """
    given = json.dumps([told, str(ROOT / "app/static/modules/api.js")])
    out = subprocess.run([node, "-e", script, given], capture_output=True, text=True, encoding="utf-8", timeout=30, check=True).stdout
    assert json.loads(out) == {**told, "success": True}
