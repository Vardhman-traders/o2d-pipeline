# ruff: noqa: F811, E501
"""Setup > Access & permissions, the simple view: areas with levels over the same stored page settings, and the five new "Manage" switches
(O2D manage orders, Payments manage transactions, Regular expenses delete for good, Challan manage, Checklist delete with history)."""
from app import access
from tests.test_checklist_expenses_places import grant
from tests.test_edit_access_2026_10 import _expense
from tests.test_modules import days, txn, user  # noqa: F401  (days: a fixture)
from tests.test_o2d_screens import client, login, seed  # noqa: F401  (fixtures)


# ------------------------------------------------------------------ the list of areas itself (no database needed)
def test_every_page_belongs_to_an_area_and_no_area_names_an_unknown_page():
    covered = set()
    for a in access.AREAS:
        for lv in a["levels"]:
            for p in lv["pages"] + lv["core"] + lv["within"]:
                assert p in access.PAGES, (a["key"], p)
                covered.add(p)
            assert set(lv["core"]) <= set(lv["within"]) and set(lv["pages"]) <= set(lv["within"]), (a["key"], lv["key"])
    assert covered == set(access.PAGES)          # nothing is reachable only through the Advanced list


def test_a_level_is_recognised_only_when_it_matches_exactly_else_it_is_custom():
    pay = access.AREA_BY_KEY["pay_txn"]
    assert access.detect_level(pay, {})["level"] == "none"
    assert access.detect_level(pay, {"pay_cashier": "edit"})["level"] == "cashier"
    assert access.detect_level(pay, {"pay_account": "edit", "pay_txn_manage": "edit"})["level"] == "manage"
    both = access.detect_level(pay, {"pay_cashier": "edit", "pay_account": "edit"})       # not one of the levels: shown as custom, never rewritten
    assert both["level"] == "custom" and both["pages"] == ["pay_account", "pay_cashier"]
    one = access.detect_level(pay, {"pay_cashier": "view"})
    assert one["level"] == "cashier" and one["view_only"] is True
    chk = access.AREA_BY_KEY["checklist"]                                                  # a manager who holds only the Manager page is still a Manager
    assert access.detect_level(chk, {"chk_manage": "edit"})["level"] == "manage"
    assert access.detect_level(chk, {"chk_mine": "edit", "chk_calendar": "edit", "chk_manage": "edit", "chk_delete": "edit"})["level"] == "delete"


# ------------------------------------------------------------------ by role
def _role_pages(db_conn, role):
    with db_conn.cursor() as cur:
        cur.execute("SELECT page_key FROM page_access WHERE role = %s ORDER BY page_key", (role,))
        return [r[0] for r in cur.fetchall()]


def test_setting_a_role_level_changes_only_that_area_and_round_trips(client, db_conn, seed):
    admin = login(client, db_conn, "admin")
    before_all = _role_pages(db_conn, "staff")
    d = client.get("/admin/access/areas", headers=admin).json()
    assert "staff" in d["roles"] and {a["key"] for a in d["areas"]} == {a["key"] for a in access.AREAS}
    # choosing the level a role already has changes nothing at all
    for area in access.AREAS:
        cell = d["cells"]["staff"][area["key"]]
        if cell["level"] != "custom":
            assert client.put("/admin/access/areas/role", json={"role": "staff", "area": area["key"], "level": cell["level"]}, headers=admin).status_code == 200
    assert _role_pages(db_conn, "staff") == before_all
    # a real change: Manage in Transactions, then none - and nothing else moves
    put = lambda level: client.put("/admin/access/areas/role", json={"role": "staff", "area": "pay_txn", "level": level}, headers=admin)  # noqa: E731
    assert put("manage").json()["cell"]["level"] == "manage"
    pages = _role_pages(db_conn, "staff")
    assert "pay_account" in pages and "pay_txn_manage" in pages
    assert put("none").json()["cell"]["level"] == "none"
    own = ("pay_account", "pay_txn_manage", "pay_cashier")
    assert [p for p in _role_pages(db_conn, "staff") if p not in own] == [p for p in before_all if p not in own]
    assert client.put("/admin/access/areas/role", json={"role": "staff", "area": "nope", "level": "none"}, headers=admin).status_code == 422
    assert client.put("/admin/access/areas/role", json={"role": "staff", "area": "pay_txn", "level": "wizard"}, headers=admin).status_code == 422
    assert client.put("/admin/access/areas/role", json={"role": "admin", "area": "pay_txn", "level": "none"}, headers=admin).status_code == 422
    nobody, _ = user(client, db_conn, "cashier")
    assert client.get("/admin/access/areas", headers=nobody).status_code == 403


# ------------------------------------------------------------------ one person
def test_one_person_exceptions_make_them_hold_exactly_the_level_and_same_removes_them(client, db_conn, seed):
    admin = login(client, db_conn, "admin")
    headers, name = user(client, db_conn, "godown")
    with db_conn.cursor() as cur:
        cur.execute("SELECT user_key FROM dim_user WHERE username = %s", (name,))
        key = cur.fetchone()[0]
    url = f"/admin/access/areas/users/{key}"
    put = lambda **b: client.put(url, json=b, headers=admin)  # noqa: E731
    assert put(area="pay_txn", level="accounts").json()["effective"]["level"] == "accounts"
    assert access.effective_access({"user_key": key, "role": "godown"}).get("pay_account") == "edit"
    assert put(area="pay_txn", level="manage").json()["effective"]["level"] == "manage"
    out = put(area="pay_txn", level="accounts", view_only=True).json()["effective"]          # view only where the screens really stop saving
    assert out["level"] == "accounts" and out["view_only"] is True
    assert access.is_view_only({"user_key": key, "role": "godown"}, "pay_account")
    assert put(area="o2d_godown", level="use", view_only=True).status_code == 422        # View only is not enforced on this screen
    assert client.get(url, headers=admin).json()["areas"]["pay_txn"]["exception"] is True
    assert put(area="pay_txn", level="same").json()["effective"]["level"] == "none"
    assert client.get(url, headers=admin).json()["areas"]["pay_txn"]["exception"] is False
    role_level = client.get(url, headers=admin).json()["areas"]["o2d_godown"]["role"]["level"]
    assert put(area="o2d_godown", level="none").json()["effective"]["level"] == "none"   # block a page the role gives
    assert put(area="o2d_godown", level="same").json()["effective"]["level"] == role_level


def test_view_only_that_does_nothing_is_listed_for_the_admin(client, db_conn, seed):
    admin = login(client, db_conn, "admin")
    _, name = user(client, db_conn, "godown")
    grant(db_conn, name, "o2d_godown", view_only=True)            # the screen does not stop saving: this does nothing today
    grant(db_conn, name, "pay_cashier", view_only=True)           # this one really works
    listed = client.get("/admin/access/areas", headers=admin).json()["ineffective_view_only"]
    mine = {w["page_key"] for w in listed}
    assert "o2d_godown" in mine and "pay_cashier" not in mine


def test_a_snapshot_of_everyones_rights_is_stable_when_nothing_is_edited(client, db_conn, seed):
    user(client, db_conn, "shop")
    assert access.snapshot_all() == access.snapshot_all()


# ------------------------------------------------------------------ the new Manage switches
def test_manage_transactions_edits_and_deletes_any_entry_and_nothing_less_can(client, db_conn, days, seed):
    cashier, _ = user(client, db_conn, "cashier")
    acct, acct_name = user(client, db_conn, "accounts")
    mgr, mgr_name = user(client, db_conn, "accounts")
    grant(db_conn, acct_name, "pay_account")
    grant(db_conn, mgr_name, "pay_account", "pay_txn_manage")
    no = client.post("/payments/transactions", json=txn(), headers=cashier).json()["txnId"]
    admin = login(client, db_conn, "admin")
    assert client.post(f"/payments/transactions/{no}/decision", json={"decision": "Approved"}, headers=admin).status_code == 200
    body = txn(amount=2222)
    assert client.put(f"/payments/transactions/{no}", json=body, headers=acct).json()["success"] is False     # Accounts: approved + someone else's
    assert client.delete(f"/payments/transactions/{no}", headers=acct).status_code == 403
    assert client.put(f"/payments/transactions/{no}", json=body, headers=mgr).json()["success"] is True       # Manage: any entry
    assert client.get("/payments/bootstrap", headers=mgr).json()["canManageTxn"] is True
    assert client.get("/payments/bootstrap", headers=acct).json()["canManageTxn"] is False
    assert client.delete(f"/payments/transactions/{no}", headers=mgr).json()["success"] is True
    with db_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM admin_audit_log WHERE action = 'payment.delete' AND target = %s", (no,))
        assert cur.fetchone()[0] == 1


def test_expense_delete_for_good_needs_its_own_switch(client, db_conn, days, seed):
    admin = login(client, db_conn, "admin")
    boss, boss_name = user(client, db_conn, "cashier")
    grant(db_conn, boss_name, "pay_expense_manage")
    cat = client.get("/payments/expenses/bootstrap", headers=admin).json()["categories"][0]
    made = _expense(client, boss, category=cat)
    assert made.status_code == 201, made.text
    key = made.json()["key"]
    entries = client.get("/payments/expenses/entries", headers=boss).json()["entries"]
    assert client.delete(f"/payments/expenses/entries/{key}", headers=boss).status_code == 403          # the manager level alone cannot delete
    assert not any(e["canDelete"] for e in entries)
    grant(db_conn, boss_name, "pay_expense_delete")
    assert any(e["canDelete"] for e in client.get("/payments/expenses/entries", headers=boss).json()["entries"])
    assert client.delete(f"/payments/expenses/entries/{key}", headers=boss).status_code == 200
    assert client.delete(f"/payments/expenses/entries/{key}", headers=admin).status_code == 404


def test_challan_delete_needs_manage_challans(client, db_conn, seed):
    plain, plain_name = user(client, db_conn, "cashier")
    boss, boss_name = user(client, db_conn, "cashier")
    grant(db_conn, plain_name, "pay_challan")
    grant(db_conn, boss_name, "pay_challan", "pay_challan_manage")
    assert client.delete("/payments/challans/999999", headers=plain).status_code == 403         # no switch: refused before anything is looked up
    assert client.delete("/payments/challans/999999", headers=boss).status_code == 404          # switch: allowed through, this one just does not exist


def test_manage_orders_opens_the_admin_edit_but_not_delete(client, db_conn, seed):
    plain, plain_name = user(client, db_conn, "manager")
    boss, boss_name = user(client, db_conn, "manager")
    grant(db_conn, plain_name, "dashboard_orders")
    grant(db_conn, boss_name, "dashboard_orders", "o2d_manage")
    assert client.put("/o2d/orders/999999/admin", json={"detailedRemarks": "x"}, headers=plain).status_code == 403
    assert client.put("/o2d/orders/999999/admin", json={"detailedRemarks": "x"}, headers=boss).status_code != 403
    assert client.delete("/o2d/orders/999999", headers=boss).status_code in (403, 404, 405)      # deleting an order stays with the admin
    from app import config
    assert config.editable_fields_for_user({"user_key": 1, "username": "x", "role": "manager"}) is not None


def test_delete_a_checklist_with_history_needs_the_switch_and_shows_a_warning_first(client, db_conn, days, seed):
    from app import modcommon
    mgr, mgr_name = user(client, db_conn, "manager")
    staff, staff_name = user(client, db_conn, "cashier")
    grant(db_conn, mgr_name, "chk_manage", "chk_calendar")
    grant(db_conn, staff_name, "chk_mine")
    today = modcommon.today_ist()
    body = {"title": "Warn before delete", "category": "GST", "assignee": staff_name, "frequency": "Once", "startDate": today.isoformat()}
    made = client.post("/checklist/checklists", json=body, headers=mgr)
    assert made.status_code == 201, made.text
    key = made.json()["key"]
    item = next(i for i in client.get("/checklist/mine", headers=staff).json()["dueToday"] if i["title"] == "Warn before delete")
    assert client.post(f"/checklist/occurrences/{item['key']}/mark", json={"status": "Done"}, headers=staff).status_code == 200
    # a manager without the switch: refused, as always
    r = client.delete(f"/checklist/checklists/{key}", headers=mgr)
    assert r.status_code == 409 and "cannot be deleted" in r.json()["detail"]
    grant(db_conn, mgr_name, "chk_delete")
    # with the switch: first a warning that says how many marked items would go, and nothing is deleted yet
    r = client.delete(f"/checklist/checklists/{key}", headers=mgr)
    assert r.status_code == 409 and "erases all of that history" in r.json()["detail"] and "1 item" in r.json()["detail"]
    with db_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM dim_checklist WHERE checklist_key = %s", (key,))
        assert cur.fetchone()[0] == 1
    assert client.delete(f"/checklist/checklists/{key}?force=true", headers=mgr).status_code == 200
    with db_conn.cursor() as cur:
        cur.execute("SELECT (SELECT count(*) FROM dim_checklist WHERE checklist_key = %s), (SELECT count(*) FROM fact_checklist_occurrence WHERE checklist_key = %s)", (key, key))
        assert cur.fetchone() == (0, 0)
        cur.execute("SELECT details FROM admin_audit_log WHERE action = 'checklist.delete' AND target = 'Warn before delete'")
        assert cur.fetchone()[0]["marked_items_erased"] == 1


def test_manage_orders_edits_a_closed_order_completely(client, db_conn, seed):
    from tests.test_o2d_screens import add
    from tests.test_order_journey import _dc, _dispatch, _status, people as _people  # noqa: F401
    gen = _people.__wrapped__(client, db_conn, seed) if hasattr(_people, "__wrapped__") else None
    h, today = next(gen)
    try:
        sl = add(client, h["shop"], today, _dc())["slNo"]
        _status(client, h, sl, "Godown to Dispatch")
        _dispatch(client, h, "godown_dispatch", sl)
        assert client.put(f"/o2d/orders/{sl}/receiving", headers=h["receiving"],
                          json={"dateOfReceiving": today.isoformat(), "paymentStatus": "Paid", "amountReceived": 100}).json()["success"]
        again = client.put(f"/o2d/orders/{sl}/receiving", headers=h["receiving"], json={"amountReceived": 250}).json()
        assert again["success"] is False and "closed" in again["message"]                         # the normal screens still refuse a closed order
        plain, plain_name = user(client, db_conn, "manager")
        boss, boss_name = user(client, db_conn, "manager")
        grant(db_conn, plain_name, "dashboard_orders")
        grant(db_conn, boss_name, "dashboard_orders", "o2d_manage")
        assert client.put(f"/o2d/orders/{sl}/admin", json={"detailedRemarks": "fixed"}, headers=plain).status_code == 403
        done = client.put(f"/o2d/orders/{sl}/admin", json={"detailedRemarks": "fixed after closing", "amountReceived": 250, "cartage": 40}, headers=boss).json()
        assert done["success"] is True, done                                                      # any field of a closed order
        with db_conn.cursor() as cur:
            cur.execute("SELECT detailed_remarks, cartage FROM fact_orders WHERE sl_no = %s", (sl,))
            assert cur.fetchone() == ("fixed after closing", 40)
    finally:
        try:
            next(gen)
        except StopIteration:
            pass
