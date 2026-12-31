# ruff: noqa: F811, E501
"""VT Decor "See all data": a person with the page sees every client / payment / quotation, but cannot change anyone else's.
Also the GP & Profit site-group and staff filters."""
from tests.test_checklist_expenses_places import grant
from tests.test_decor import rpc, staff
from tests.test_o2d_screens import client, login, seed  # noqa: F401  (fixtures)


def test_see_all_is_view_only_and_gp_filters(client, db_conn, seed):
    owner = login(client, db_conn, "admin")
    asha, asha_name = staff(client, db_conn)
    boss, boss_name = staff(client, db_conn)
    with db_conn.cursor() as cur:   # the boss holds the Staff page AND "See all data"
        cur.execute("INSERT INTO user_page_access (user_key, page_key, allowed, view_only) "
                    "SELECT user_key, 'decor_all', true, false FROM dim_user WHERE lower(username) = %s", (boss_name,))
    db_conn.commit()

    code = rpc(client, asha, "addClient", name="Asha Site", mobile="9000000001", amount=100000, productType="Wallpaper")["clientId"]
    assert rpc(client, asha, "addPayment", clientId=code, stage="Stage 1 - Visit", amount=40000, mode="Cash")["ok"]
    boss_code = rpc(client, boss, "addClient", name="Boss Site", mobile="9000000002", amount=50000, productType="Wallpaper")["clientId"]
    quote = rpc(client, asha, "saveQuotation", client="Q Client", mobile="9000000003", items=[{"desc": "x", "qty": 1, "rate": 10}],
                subtotal=10, cgst_pct=9, sgst_pct=9, grand=11.8)["performaNo"]

    # sees everything
    cfg = rpc(client, boss, "getConfig")
    assert cfg["all"] is True and any(s["id"] == asha_name for s in cfg["staff"])
    assert {c["clientId"] for c in rpc(client, boss, "getClients")["active"]} >= {code, boss_code}
    detail = rpc(client, boss, "getClientDetail", clientId=code)
    assert detail["ok"] and detail["readOnly"] is True and detail["client"]["totalPaid"] == 40000
    assert rpc(client, asha, "getClientDetail", clientId=code)["readOnly"] is False
    assert rpc(client, boss, "getClientDetail", clientId=boss_code)["readOnly"] is False
    assert any(q["performaNo"] == quote for q in rpc(client, boss, "getQuotations")["list"])
    assert rpc(client, boss, "getQuotation", performaNo=quote)["ok"]
    assert any(s["clientId"] == code for s in rpc(client, boss, "getGPData", month="", year="")["sites"])

    # ...but cannot change someone else's client, payment, expense or quotation
    msg = "only its own staff member or an admin"
    assert msg in rpc(client, boss, "addPayment", clientId=code, stage="Stage 2 - Measurement", amount=1000, mode="Cash").get("msg", "")
    assert rpc(client, boss, "addExpenseWithPhoto", clientId=code, type="Labour", amount=100, date="2026-11-01").get("ok") is not True
    pay_id = detail["payments"][0]["rowIndex"]
    assert rpc(client, boss, "editPayment", clientId=code, rowIndex=pay_id, amount=5000).get("ok") is not True
    assert rpc(client, boss, "deletePayment", clientId=code, rowIndex=pay_id).get("ok") is not True
    assert rpc(client, boss, "updateQuotation", performaNo=quote, client="x", mobile="1", items=[{"desc": "y"}]).get("ok") is not True
    assert rpc(client, boss, "getClientDetail", clientId=code)["client"]["totalPaid"] == 40000     # nothing moved

    # a person WITHOUT the switch still sees only their own
    assert rpc(client, asha, "getClients")["active"] and all(c["clientId"] == code for c in rpc(client, asha, "getClients")["active"])
    # and "See all data" does not open the whole-business ledger
    assert rpc(client, boss, "getAllBusinessLedger").get("ok") is not True

    # GP filters: Active / Completed / Inactive (= Hidden) and the staff the site is assigned to
    assert rpc(client, owner, "markCompleted", clientId=code)["ok"]
    gp = lambda **kw: {s["clientId"] for s in rpc(client, owner, "getGPData", month="", year="", **kw)["sites"]}  # noqa: E731
    assert code in gp() and boss_code in gp()
    assert code in gp(siteStatus="Completed") and boss_code not in gp(siteStatus="Completed")
    assert boss_code in gp(siteStatus="Active") and code not in gp(siteStatus="Active")
    assert not (gp(siteStatus="Inactive") & {code, boss_code})
    assert rpc(client, owner, "hideClient", clientId=boss_code)["ok"]
    assert boss_code in gp(siteStatus="Inactive") and boss_code not in gp(siteStatus="Active")
    assert code in gp(staff=asha_name) and boss_code not in gp(staff=asha_name)


def test_an_owner_with_see_all_edits_and_deletes_everyones_and_nothing_less_does(client, db_conn, seed):
    asha, _ = staff(client, db_conn)
    boss, boss_name = staff(client, db_conn, page="decor_owner")
    looker, look_name = staff(client, db_conn, page="decor_owner")
    grant(db_conn, boss_name, "decor_all")
    grant(db_conn, look_name, "decor_all", view_only=True)             # Owner, but "See all data" as View only
    code = rpc(client, asha, "addClient", name="Asha Site", mobile="9000000001", amount=100000, productType="Wallpaper")["clientId"]
    stage = "Stage 1 - Visit"
    assert rpc(client, asha, "addPayment", clientId=code, stage=stage, amount=400, mode="Cash")["ok"]
    assert rpc(client, asha, "addExpense", clientId=code, type="Labour", amount=20)["ok"]
    assert rpc(client, asha, "addItem", clientId=code, product="Border", amount=10)["ok"]
    quote = {"client": "Q", "mobile": "9", "items": [{"desc": "x"}], "subtotal": 1, "grand": 1}
    no = rpc(client, asha, "saveQuotation", **quote)["performaNo"]
    d = rpc(client, boss, "getClientDetail", clientId=code)
    pay, exp, item = (d[k][0]["rowIndex"] for k in ("payments", "expenses", "items"))
    steps = [("editPayment", dict(rowIndex=pay, stage=stage, amount=500, mode="Cash")), ("editExpense", dict(rowIndex=exp, type="Labour", amount=30)),
             ("reviseAmount", dict(newAmount=5000)), ("deletePayment", dict(rowIndex=pay)), ("deleteExpense", dict(rowIndex=exp)),
             ("deleteItem", dict(rowIndex=item)), ("updateQuotation", dict(performa_no=no, **quote)), ("deleteQuotation", dict(performaNo=no)),
             ("deleteClient", {})]

    assert rpc(client, looker, "getConfig")["full"] is False and rpc(client, looker, "getClientDetail", clientId=code)["readOnly"] is True
    for action, extra in steps:
        assert rpc(client, looker, action, clientId=code, **extra)["ok"] is False, action

    assert rpc(client, boss, "getConfig")["full"] is True and d["readOnly"] is False and d["locked"] is False
    for action, extra in steps:
        assert rpc(client, boss, action, clientId=code, **extra)["ok"] is True, action
    assert rpc(client, asha, "getClientDetail", clientId=code)["ok"] is False                       # really gone
    assert rpc(client, boss, "getAllBusinessLedger")["ok"] is False                                 # still administrator-only
