# ruff: noqa: F811  (the shared fixtures are imported by name, the usual pytest pattern in this repo)
"""What the new order form asks the server: the lists to choose from, the usual addresses and the next bill number."""

from datetime import date, timedelta

import pytest

from app import doc_numbers, o2d_screens
from tests.conftest import bill_no
from tests.test_o2d_screens import add, client, ensure_date, login, seed  # noqa: F401  (fixtures)

LISTS = ("orderVia", "typeOfSubmission", "eitherTypes", "advanceMode")


def _next(client, h, type_name, day, **more):
    r = client.get("/o2d/next-number", headers=h, params={"type_name": type_name, "date": day.isoformat(), **more})
    assert r.status_code == 200, r.text
    return r.json()


def test_the_form_offers_what_the_shop_screen_offers(client, db_conn, seed):
    shop = login(client, db_conn, "shop")
    form = client.get("/o2d/order-form", headers=shop).json()
    old = client.get("/o2d/shop", headers=shop).json()["dropdowns"]
    assert {k: form[k] for k in LISTS} == {k: old[k] for k in LISTS} and form["orderVia"]
    for role in ("godown", "receiving"):
        h = login(client, db_conn, role)
        assert client.get("/o2d/order-form", headers=h).status_code == 403
        assert client.get(
            "/o2d/next-number", headers=h, params={"type_name": "Challan", "date": date.today().isoformat()}
        ).status_code in (403,)


def test_usual_addresses_are_listed_once_most_used_first(client, db_conn, seed):
    shop = login(client, db_conn, "shop")
    ensure_date(db_conn, date.today())
    rare, often = "Rare " + bill_no(), "Often " + bill_no()
    for place in (rare, often, often.upper(), often):
        add(client, shop, date.today(), bill_no(), shippingLocation=place)
    got = client.get("/o2d/order-form", headers=shop).json()["addresses"]
    assert got.count(often) == 1 and often.upper() not in got
    assert got.index(often) < got.index(rare)


def test_the_next_number_follows_the_series(client, db_conn, seed):
    shop, today = login(client, db_conn, "shop"), date.today()
    dc = bill_no()
    ensure_date(db_conn, today)
    assert add(client, shop, today, dc)["success"]
    got = _next(client, shop, "Challan", today)
    assert got["series"] == "Challan" and got["next"] == got["last"] + 1 and got["last"] >= int(dc)
    free = {"type_name": "Challan", "date": today.isoformat(), "number": str(got["next"])}
    check = client.get("/o2d/doc-check", headers=shop, params=free).json()
    assert check["duplicate"] is False and check["skipped"] == []  # the form would not complain about its own advice
    assert _next(client, shop, "Challan", today + timedelta(days=3000))["next"] == 1  # every day starts at 1
    unnumbered = f"No series {dc}"  # a type of its own: other tests change the shared ones
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO dim_submission_type (type_name) VALUES (%s)", (unnumbered,))
    db_conn.commit()
    assert _next(client, shop, unnumbered, today) == {"ok": True, "series": None, "last": None, "next": None}


def _order(**more):
    o = dict.fromkeys(
        ("deliveryStatusRaw", "dispatchRoute", "materialDeliveryDateTime", "dateOfReceiving", "paymentStatus"), ""
    )
    return o | {"orderRcvdDate": "2027-01-03", "typeOfSubmission": "Challan", "amountEffect": ""} | more


GOES = {
    "godown": {"deliveryStatusRaw": "Delivered", "dispatchRoute": "godown"}
}  # the status is only a word: no delivery yet
GOES["shop"] = {"deliveryStatusRaw": "Shop", "dispatchRoute": "shop"}
GOES["stay"] = {"deliveryStatusRaw": "Processing", "dispatchRoute": "none"}
SENT = {"materialDeliveryDateTime": "2027-01-08T15:00"}
DONE = SENT | {"dateOfReceiving": "2027-01-09", "paymentStatus": "Cash"}


@pytest.mark.parametrize(
    "order,at,todo,days",
    [
        (_order(), "godown", "start", 7),
        (_order(**GOES["stay"]), "godown", "prepare", 7),
        (_order(**GOES["godown"]), "godown_dispatch", "deliver", 7),
        (_order(**GOES["godown"], **SENT), "receiving", "receive", 2),  # counted from the delivery
        (_order(**GOES["shop"]), "shop_dispatch", "deliver", 7),
        (_order(**GOES["shop"], **SENT), "shop_dispatch", "receive", 2),
        (_order(**GOES["shop"], **(DONE | {"paymentStatus": ""})), "shop_dispatch", "receive", 2),
        (_order(**GOES["godown"], **DONE), None, None, None),
        (_order(**GOES["shop"], **DONE), None, None, None),
        (_order(typeOfSubmission="Cancelled"), None, None, None),
        (_order(orderRcvdDate="2027-01-12"), "godown", "start", 0),  # an order dated ahead never counts backwards
    ],
)
def test_where_an_order_is(order, at, todo, days):
    got = o2d_screens.whereabouts(order, date(2027, 1, 10))
    assert got == {"nowAt": at, "todo": todo, "waitingDays": days}
    # and that is the very screen whose own list holds it
    lists = {
        "godown": o2d_screens.awaiting_godown(order) or o2d_screens.under_processing(order),
        "shop_dispatch": o2d_screens.ready_for_dispatch(order, "shop"),
        "godown_dispatch": o2d_screens.ready_for_dispatch(order, "godown"),
        "receiving": o2d_screens.awaiting_receiving_godown(order),
    }
    assert [screen for screen, holds in lists.items() if holds] == ([at] if at else [])


def test_every_open_order_is_on_the_screen_the_card_names(client, db_conn, seed):
    """The Shop says "Godown Dispatch": then it really is on the Godown Dispatch screen."""
    boss = login(client, db_conn, "admin")
    ensure_date(db_conn, date.today())
    assert add(client, boss, date.today(), bill_no())["success"]
    d = client.get("/o2d/shop", headers=boss).json()
    assert [s["view"] for s in d["screens"]] == ["godown", "godown_dispatch", "receiving", "shop_dispatch"]
    # (a sales return that stays with the godown is on no work list, so there is nothing to compare it with)
    here = [o for o in d["recentOrders"] if o["nowAt"] and o["amountEffect"] != "subtract"]
    there = {
        "godown": [client.get("/o2d/godown", headers=boss).json()[k] for k in ("pending", "completed")],
        "receiving": [client.get("/o2d/receiving", headers=boss).json()["pending"]],
    }
    for view in ("godown_dispatch", "shop_dispatch"):
        there[view] = [client.get("/o2d/dispatch", params={"view_as": view}, headers=boss).json()["pending"]]
    on = {view: {o["slNo"] for rows in found for o in rows} for view, found in there.items()}
    assert here and [(o["slNo"], o["nowAt"]) for o in here if o["slNo"] not in on[o["nowAt"]]] == []


def test_closed_numbers_are_passed_over(monkeypatch):
    monkeypatch.setattr(doc_numbers, "_present", lambda *_: {4: None, 7: None})
    monkeypatch.setattr(doc_numbers, "_voided", lambda *_: {8, 9})
    assert doc_numbers.next_number(None, "Challan", date(2027, 1, 2)) == {"last": 7, "next": 10}
    monkeypatch.setattr(doc_numbers, "_present", lambda *_: {})
    monkeypatch.setattr(doc_numbers, "_voided", lambda *_: set())
    assert doc_numbers.next_number(None, "Challan", date(2027, 1, 2)) == {"last": None, "next": 1}
    assert doc_numbers.next_number(None, "Invoice", date(2027, 1, 2)) == {"last": None, "next": None}
