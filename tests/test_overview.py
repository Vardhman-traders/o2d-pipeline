# ruff: noqa: F811  (the shared fixtures are imported by name, the usual pytest pattern in this repo)
"""Dashboard > Overview (app/dashboard.py): one story, one period, each figure as its module shows it."""

from datetime import date, timedelta

import pytest

from app import dashboard, db, delegation, modcommon
from tests.conftest import bill_no
from tests.test_modules import days, txn, user  # noqa: F401  (days is a fixture)
from tests.test_o2d_screens import add, client, ensure_date, login, seed  # noqa: F401  (fixtures)


def _story(client, h, a, b=None, **params) -> dict:
    r = client.get("/admin/dashboard", params={"date_from": a, "date_to": b or a, **params}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def _orders(client, db_conn, h, day, n) -> list[str]:
    ensure_date(db_conn, day)
    dcs = [bill_no() for _ in range(n)]
    for dc in dcs:
        assert add(client, h, modcommon.today_ist(), dc)["success"]
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE fact_orders SET order_received_date_key = %s WHERE dc_inv_no = ANY(%s)",
            (int(day.strftime("%Y%m%d")), dcs),
        )
    db_conn.commit()
    return dcs


def _sql(db_conn, sql, *params):
    with db_conn.cursor() as cur:
        cur.execute(sql, params)
    db_conn.commit()


def test_archived_orders_count_and_the_steps_add_up(client, db_conn, days, seed):
    admin = login(client, db_conn, "admin")
    day = days - timedelta(days=17)
    before = _story(client, admin, day)["headline"]
    dcs = _orders(client, db_conn, admin, day, 5)
    _sql(db_conn, "UPDATE fact_orders SET is_cancelled = true WHERE dc_inv_no = %s", dcs[0])
    _sql(
        db_conn,
        "UPDATE fact_orders SET material_delivery_datetime = now(), archived_at = now(), "
        "date_of_receiving_key = order_received_date_key, "
        "delivery_status_key = (SELECT min(status_key) FROM dim_delivery_status), "
        "payment_status_key = (SELECT min(payment_status_key) FROM dim_payment_status) WHERE dc_inv_no = %s",
        dcs[1],
    )
    now = _story(client, admin, day)["headline"]
    grew = {k: now[k] - before[k] for k in ("orders", "cancelled", "closed", "awaiting_godown")}
    assert grew == {"orders": 4, "cancelled": 1, "closed": 1, "awaiting_godown": 3}  # the archived one is there
    steps = ("awaiting_godown", "awaiting_dispatch", "awaiting_receiving", "closed")
    assert now["orders"] == sum(now[k] for k in steps)
    listed = client.get(
        "/admin/orders",
        params={"date_from": day, "date_to": day, "stage": "Closed", "include_archived": True},
        headers=admin,
    ).json()
    assert listed["total"] == now["closed"] and dcs[1] in {r["dc_inv_no"] for r in listed["rows"]}
    summary = client.get("/admin/orders/summary", params={"date_from": day, "date_to": day}, headers=admin).json()
    assert (summary["total"], summary["closed"], summary["cancelled"]) == (
        now["orders"] + now["cancelled"],
        now["closed"],
        now["cancelled"],
    )


def test_what_waits_is_counted_by_place_and_age(client, db_conn, days, seed):
    admin = login(client, db_conn, "admin")
    before = _story(client, admin, days)["waiting"]
    for ago in (0, 3, 7, 9):  # 8 days ago belongs to test_missing_numbers_flow
        _orders(client, db_conn, admin, days - timedelta(days=ago), 1)
    now = _story(client, admin, days)["waiting"]
    godown, was = now["stages"][0], before["stages"][0]
    assert [a - b for a, b in zip(godown["ages"], was["ages"], strict=True)] == [1, 1, 1, 1]
    for stage in now["stages"]:
        assert sum(stage["ages"]) == stage["orders"]
        for age, n in zip(now["ages"], stage["ages"], strict=True):  # a part of a bar opens exactly its own orders
            params = {
                "stage": stage["stage"],
                "min_age": age["min_age"],
                "max_age": age["max_age"],
                "include_archived": True,
            }
            params = {k: v for k, v in params.items() if v is not None}
            assert client.get("/admin/orders", params=params, headers=admin).json()["total"] == n
    assert now["orders"] == dashboard.orders_now()["open"]
    assert client.get("/admin/orders/summary", headers=admin).json()["open"] == now["orders"]


def test_orders_in_and_out_by_day_and_by_week(client, db_conn, days, seed):
    admin = login(client, db_conn, "admin")
    old = days - timedelta(days=12)
    dcs = _orders(client, db_conn, admin, old, 2)
    before = _story(client, admin, days)["flow"]
    _sql(db_conn, "UPDATE fact_orders SET material_delivery_datetime = now() WHERE dc_inv_no = %s", dcs[0])
    now = _story(client, admin, days)["flow"]
    assert (
        now["delivered"] - before["delivered"] == 1 and now["placed"] == before["placed"]
    )  # placed earlier, delivered today
    long = _story(client, admin, days - timedelta(days=89), days)["flow"]
    assert long["by"] == "week" and sum(p["placed"] for p in long["points"]) == long["placed"]
    assert sum(p["delivered"] for p in long["points"]) == long["delivered"]
    edges = [(date.fromisoformat(p["from"]), date.fromisoformat(p["to"])) for p in long["points"]]
    assert edges[0][0] == days - timedelta(days=89) and edges[-1][1] == days
    assert all(a[1] + timedelta(days=1) == b[0] for a, b in zip(edges, edges[1:], strict=False))


def test_filters_reach_the_orders_but_not_the_money(client, db_conn, days, seed):
    admin = login(client, db_conn, "admin")
    assert add(client, admin, days, bill_no(), via="Walk-in")["success"]
    everything, some = _story(client, admin, days), _story(client, admin, days, channel="Walk-in")
    listed = client.get(
        "/admin/orders/summary", params={"date_from": days, "date_to": days, "channel": "Walk-in"}, headers=admin
    )
    assert some["headline"]["orders"] + some["headline"]["cancelled"] == listed.json()["total"]
    assert some["headline"]["orders"] >= 1 and some["money"] == everything["money"]


def test_money_is_what_payments_says_and_each_entry_counts_once(client, db_conn, days, seed):
    admin = login(client, db_conn, "admin")
    before = _story(client, admin, days)["money"]

    def enter(**kw):
        r = client.post("/payments/transactions", json=txn(**kw), headers=admin).json()
        assert r["success"], r
        return r["txnId"]

    enter(amount=1000)
    enter(amount=300, mode="Bank")
    enter(type="Payment Paid", amount=400)
    enter(type="Cash Deposit", mode="Bank", amount=700)  # from cash to bank: neither in nor out
    pushed = enter(amount=250)
    with db_conn.cursor() as cur:  # as if an order had brought it
        cur.execute(
            "UPDATE fact_payment_txn SET txn_type_key = "
            "(SELECT txn_type_key FROM dim_txn_type WHERE type_name = 'Sales') "
            "WHERE txn_no = %s",
            (pushed,),
        )
    db_conn.commit()
    now = _story(client, admin, days)["money"]
    grew = {k: round(now[k] - before[k], 2) for k in ("received", "paid", "sales", "in", "out")}
    assert grew == {"received": 1300, "paid": 400, "sales": 250, "in": 1550, "out": 400}
    screen = client.get("/payments/dashboard", headers=admin).json()
    assert now["now"] == {
        "cash": screen["cashInHand"],
        "bank": screen["bankBalance"],
    }  # no second way to work out the bank
    dated = client.get(
        "/payments/dashboard", params={"date_from": days.isoformat(), "date_to": days.isoformat()}, headers=admin
    ).json()
    assert round(now["orders"], 2) == round(dated["cashSales"] + dated["bankSales"], 2)


def test_purchases_follow_the_period_and_what_is_unfinished_is_named(client, db_conn, days, seed):
    admin = login(client, db_conn, "admin")
    godown, _ = user(client, db_conn, "purchase_godown")
    last_week = days - timedelta(days=7)

    def bought(a):
        return _story(client, admin, a)["purchase"]

    before, before_old = bought(days), bought(last_week)
    for when, amount in ((days, 100), (last_week, 40)):
        r = client.post(
            "/purchase/entries/godown",
            json={"vendorName": "Story Vendor", "materialReceivedDate": when.isoformat(), "invoiceAmount": amount},
            headers=godown,
        )
        assert r.status_code == 200, r.text
    now = bought(days)
    assert now["amount"] - before["amount"] == 100 and bought(last_week)["amount"] - before_old["amount"] == 40
    cashier = login(client, db_conn, "cashier")
    assert client.post("/payments/transactions", json=txn(mode="PENDING", amount=77), headers=cashier).json()["success"]
    story = _story(client, admin, days)
    todo = {x["key"]: x for x in story["to_settle"]}
    assert todo["purchase"]["count"] == now["incomplete"] >= 1  # no bill number
    waiting = client.get("/payments/dashboard", headers=admin).json()["pendingEntries"]
    assert todo["payments"]["count"] == waiting >= 1


def test_every_breakdown_adds_up_and_opens_its_own_orders(client, db_conn, days, seed):
    admin = login(client, db_conn, "admin")
    day = days - timedelta(days=15)
    dcs = _orders(client, db_conn, admin, day, 6)
    for dc, hours in zip(dcs, (2, 6, 30, 72), strict=False):
        _sql(
            db_conn,
            "UPDATE fact_orders SET delivery_status_key = (SELECT min(status_key) FROM dim_delivery_status), "
            "delivered_by_person_key = (SELECT min(person_key) FROM dim_person WHERE person_role = 'delivery'), "
            "material_delivery_datetime = timestamp_created + make_interval(hours => %s) WHERE dc_inv_no = %s",
            hours,
            dc,
        )
    _sql(db_conn, "UPDATE fact_orders SET shipping_location = 'Breakdown Nagar' WHERE dc_inv_no = ANY(%s)", dcs[:5])
    d = _story(client, admin, day)
    for group in ("channels", "areas"):
        g = d[group]
        assert sum(r["orders"] for r in g["rows"]) + g["rest"] == g["total"] == d["headline"]["orders"]
    assert d["carriers"]["total"] == d["headline"]["delivered"]
    assert all(s["orders"] >= 1 for s in d["speeds"])
    area = next(r for r in d["areas"]["rows"] if r["name"] == "Breakdown Nagar")

    def listed(**params):
        base = {"date_from": day, "date_to": day, "include_archived": True, "cancelled": "exclude"}
        r = client.get(
            "/admin/orders", params={**base, **{k: v for k, v in params.items() if v is not None}}, headers=admin
        )
        return r.json()["total"]

    assert area["orders"] == listed(shipping_location="Breakdown Nagar") == 5
    for s in d["speeds"]:
        assert listed(min_hours=s["min_hours"], under_hours=s["under_hours"]) == s["orders"]


def test_money_by_day_and_by_vendor_add_up_to_the_totals(client, db_conn, days, seed):
    admin = login(client, db_conn, "admin")
    for kind, amount in (("Payment Received", 900), ("Payment Paid", 350), ("Cash Deposit", 5000)):
        sent = txn(type=kind, amount=amount, mode="Bank" if kind == "Cash Deposit" else "Cash")
        assert client.post("/payments/transactions", json=sent, headers=admin).json()["success"]
    for back in (29, 89):  # drawn by day, and by week
        d = _story(client, admin, days - timedelta(days=back), days)
        for way, step in (("in", "came"), ("out", "went")):
            assert round(sum(p[step] for p in d["money"]["points"]), 2) == round(d["money"][way], 2) > 0
        vendors = d["purchase"]["vendors"]
        assert sum(v["amount"] for v in vendors) <= d["purchase"]["amount"]
        assert [v["amount"] for v in vendors] == sorted((v["amount"] for v in vendors), reverse=True)


def test_tasks_by_person_match_delegation(client, db_conn, days, seed):
    admin = login(client, db_conn, "admin")
    _h, name = user(client, db_conn, "staff")
    key = int(days.strftime("%Y%m%d"))
    past = int((days - timedelta(days=5)).strftime("%Y%m%d"))
    for status, due, done, score in (
        ("Approved", key, key, 10),
        ("Approved", past, key, -5),
        ("Pending", past, None, None),
        ("Pending", key, None, None),
    ):
        _sql(
            db_conn,
            "INSERT INTO fact_task (staff_user_key, assigned_by_user_key, "
            "description, assigned_date_key, due_date_key, status, "
            "completed_date_key, score) "
            "SELECT user_key, user_key, 'x', %s, %s, %s, %s, %s FROM dim_user WHERE username = %s",
            *(past, due, status, done, score, name),
        )
    d = _story(client, admin, days)
    me = next(p for p in d["people"] if p["name"] == name.title())
    assert me == {"name": name.title(), "on_time": 1, "late": 1, "open": 2, "overdue": 1}
    with db.cursor() as cur:
        everybody = delegation.task_figures(cur, days)
    assert sum(p["open"] for p in d["people"]) == everybody["open_n"]
    assert sum(p["overdue"] for p in d["people"]) == everybody["overdue"]


def test_one_broken_module_leaves_the_rest_of_the_story(client, db_conn, days, seed, monkeypatch):
    admin = login(client, db_conn, "admin")
    monkeypatch.setattr(dashboard.payments, "flow", lambda *a: 1 / 0)
    d = _story(client, admin, days)
    assert d["money"] is None and d["words"]["money"] is None and d["words"]["title"] and d["purchase"] is not None


def test_the_overview_needs_its_own_page_right(client, db_conn, days, seed):
    for role in ("shop", "purchase_godown"):
        h = login(client, db_conn, role)
        assert client.get("/admin/dashboard", headers=h).status_code == 403
        assert client.get("/admin/orders", headers=h).status_code == 403


# ------------------------------------------ the words: what is written must be true of the figures
def _said(n, before, out, stages=(0, 0, 0), late=0, came=0, went=0):
    now = {"orders": n, "median_hours": 5 if out else None}
    wait = {
        "orders": sum(stages),
        "late": late,
        "stages": [{"where": w, "orders": k} for w, k in zip(("here", "there", "yonder"), stages, strict=True)],
    }
    was = None if before is None else {"orders": before}
    return dashboard._words(30, now, was, {"placed": n, "delivered": out}, wait, {"in": came, "out": went}, None)


@pytest.mark.parametrize(
    "n,before,out,title",
    [
        (108, 100, 107, "Orders are up 8% on the 30 days before and deliveries kept pace"),
        (50, 100, 20, "Orders are down 50% on the 30 days before and deliveries fell behind"),
        (102, 100, 130, "Orders are steady and deliveries caught up"),
        (1234567, None, 1234567, "12,34,567 orders came in and deliveries kept pace"),
        (1, None, 1, "1 order came in and deliveries kept pace"),
        (0, 10, 0, "No orders were placed in this period"),
        (0, 10, 3, "No orders were placed in this period, but deliveries caught up"),
    ],
)
def test_the_headline(n, before, out, title):
    assert _said(n, before, out)["title"] == title


def test_the_sentences():
    w = _said(108, 100, 107, stages=(5, 2, 0), late=3, came=1500000, went=200)
    assert w["lead"] == (
        "108 orders came in, against 100 in the 30 days before, and 107 went out, older orders included. "
        "Delivery usually takes 5 hours. "
        "7 orders are open right now; the largest group, 5, is waiting here."
    )
    assert w["waiting"] == "7 orders are waiting, 3 of them for over 7 days"
    assert w["money"] == "₹15,00,000 came in and ₹200 went out, ₹14,99,800 more in than out"
    assert _said(0, None, 0, stages=(0, 1, 0), late=1)["waiting"] == "1 order is waiting for over 7 days"
    assert _said(3, None, 3)["waiting"] == "No order is waiting"
    assert _said(3, None, 3)["money"] == "No money was recorded in this period"


def test_it_says_what_it_compares_with_and_how_the_parts_follow(client, db_conn, days, seed):
    admin = login(client, db_conn, "admin")
    day = days - timedelta(days=19)
    _orders(client, db_conn, admin, day - timedelta(days=1), 1)
    _orders(client, db_conn, admin, day, 2)
    d = _story(client, admin, day)
    before = dashboard._day(day - timedelta(days=1))
    assert f"({before})" in d["words"]["lead"] and d["words"]["compared"] == f"▲ and ▼ compare with {before}."
    assert str(d["range"]["previous_from"]) == str(d["range"]["previous_to"]) == str(day - timedelta(days=1))
    links, unfinished = d["words"]["links"], d["headline"]["orders"] - d["headline"]["closed"]
    assert links["waiting"].startswith(f"{unfinished} of these ")
    older = d["waiting"]["orders"] - unfinished
    assert (f"With {older} more from other dates" in links["waiting"]) == (older > 0)
    today = _story(client, admin, days)["words"]
    if "so far today" in today["title"]:  # a day still running is not judged against a whole one
        assert "%" not in today["title"]
        assert "Today is not over yet" in (today["compared"] or "Today is not over yet")


def test_the_scorecards_add_up(client, db_conn, seed):
    admin = login(client, db_conn, "admin")
    k = client.get("/admin/orders/summary", headers=admin).json()
    assert k["open"] + k["closed"] + k["cancelled"] == k["total"]
    assert k["awaiting_godown"] + k["awaiting_dispatch"] + k["awaiting_receiving"] == k["open"]


def test_the_sentences_over_the_breakdowns():
    group = {"rows": [{"name": None, "orders": 1}, {"name": "Call", "orders": 6}], "rest": 3, "total": 10}
    people = [{"on_time": 3, "late": 1}, {"on_time": 0, "late": 1}]
    w = dashboard._more_words(
        {"within_24h": 0.8},
        {"channels": group, "areas": group, "speeds": [{"orders": 9}, {"orders": 2}], "people": people},
    )
    assert w["source"] == "60% of the orders came by Call; most went to Call (6)"
    assert w["speed"] == "80% of the deliveries were made within a day; 2 took over 2 days"
    assert w["team"] == "60% of the team's tasks were finished on time (3 of 5)"
    assert dashboard._more_words({"within_24h": None}, {}) == {"source": None, "speed": None, "team": None}


@pytest.mark.parametrize(
    "v,text", [(0, "0"), (999, "999"), (1000, "1,000"), (1234567.4, "12,34,567"), (-123456, "-1,23,456")]
)
def test_whole_numbers_are_written_the_indian_way(v, text):
    assert modcommon.inr(v) == text
