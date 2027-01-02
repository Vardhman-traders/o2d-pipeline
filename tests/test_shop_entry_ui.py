# ruff: noqa: F811  (the shared fixtures are imported by name, the usual pytest pattern in this repo)
"""The Shop screen in a real browser. Orders are entered without a mouse, and arrive exactly as typed."""

from datetime import date

import psycopg2
import pytest

from tests.conftest import bill_no
from tests.test_admin_ui import base_url, sync_api  # noqa: F401  (fixture)
from tests.test_shell_ui import _new_order, boss, browser  # noqa: F401  (fixtures)

pytestmark = pytest.mark.slow
expect = sync_api.expect


def _keys(page, *words):
    for w in words:
        page.keyboard.type(w)
        page.keyboard.press("Enter")


def _saved(page, base_url, dc):
    token = page.evaluate("sessionStorage.getItem('vt_token')")
    r = page.request.get(base_url + "o2d/search?dc_no=" + dc, headers={"Authorization": "Bearer " + token})
    return [o for o in r.json()["results"] if o["dcNo"] == dc]


def test_an_order_is_placed_without_a_mouse(boss, base_url):
    dc = bill_no()
    token = boss.evaluate("sessionStorage.getItem('vt_token')")
    cash = "Cashbox " + dc  # a way to pay that the cashier confirms
    made = boss.request.post(
        base_url + "admin/lookups/payment-statuses",
        headers={"Authorization": "Bearer " + token},
        data={"name": cash, "fields": {"cashier_review": "yes"}},
    )
    assert made.ok, made.text()
    boss.keyboard.press("F8")
    expect(boss.locator("#so_via")).to_be_focused(timeout=12000)
    _keys(boss, "ca", "chal")
    expect(boss.locator("#so_no")).to_be_focused()
    _keys(boss, dc, "Rohini", "Ring before 5", "500")
    expect(boss.locator("#so_paid")).to_be_focused()  # only because there is an amount
    _keys(boss, "cashb " + dc)
    expect(boss.locator("#so_save")).to_be_focused()
    boss.keyboard.press("Enter")
    expect(boss.locator(".entry-msg.good")).to_contain_text("Saved: " + dc, timeout=8000)
    expect(boss.locator("#so_via")).to_be_focused()  # ready for the next one
    expect(boss.locator("#so_no")).to_have_value("")
    expect(boss.locator("#shopTable tr.fresh")).to_contain_text(dc, timeout=8000)
    (o,) = _saved(boss, base_url, dc)
    got = {k: o[k] for k in ("orderVia", "typeOfSubmission", "shippingLocation", "detailedRemarks", "orderRcvdDate")}
    assert got == {
        "orderVia": "Call",
        "typeOfSubmission": "Challan",
        "shippingLocation": "Rohini",
        "detailedRemarks": "Ring before 5",
        "orderRcvdDate": date.today().isoformat(),
    }
    assert float(o["amountReceivedRaw"]) == 500 and o["amountLocked"] and o["paymentStatus"] == cash

    # The next one: Enter takes the same channel and type again, the arrow fills the next number, F2 saves
    for _ in range(2):
        boss.keyboard.press("Enter")
    expect(boss.locator("#so_noNote")).to_contain_text("fills", timeout=8000)
    boss.keyboard.press("ArrowDown")
    nxt = boss.locator("#so_no").input_value()
    assert int(nxt) > int(dc)
    boss.keyboard.press("F2")
    expect(boss.locator(".entry-msg.good")).to_contain_text("Saved: " + nxt, timeout=8000)
    (o,) = _saved(boss, base_url, nxt)
    assert (o["orderVia"], o["typeOfSubmission"], o["amountReceivedRaw"]) == ("Call", "Challan", "")

    # F7 copies the last order, without its number
    boss.keyboard.press("F7")
    expect(boss.locator("#so_type")).to_have_value("Challan")
    expect(boss.locator("#so_no")).to_be_focused()
    expect(boss.locator("#so_no")).to_have_value("")


def test_mistakes_are_named_and_nothing_wrong_is_saved(boss, base_url):
    dc = _new_order(boss, base_url)
    boss.keyboard.press("F8")
    expect(boss.locator("#so_via")).to_be_focused(timeout=12000)
    boss.keyboard.press("F2")
    expect(boss.locator(".entry-msg")).to_contain_text("how the order was received")
    boss.keyboard.type("zzz")
    boss.keyboard.press("Enter")  # no such choice: it does not move on
    expect(boss.locator("#so_via")).to_be_focused()
    boss.keyboard.press("F2")
    expect(boss.locator(".entry-msg")).to_contain_text("from the list")
    boss.locator("#so_via").fill("")
    _keys(boss, "walk", "chal", dc)
    expect(boss.locator("#so_noNote")).to_contain_text("already used", timeout=8000)
    boss.keyboard.press("F2")
    expect(boss.locator(".entry-msg:not(.good)")).to_contain_text(dc, timeout=8000)
    expect(boss.locator("#so_no")).to_have_value(dc)  # what was typed is still there
    assert len(_saved(boss, base_url, dc)) == 1


def test_an_order_is_found_opened_and_edited_by_keyboard(boss, base_url):
    dc = _new_order(boss, base_url, "Karol Bagh")
    boss.goto(base_url + "#o2d/shop/" + dc)
    expect(boss.locator("#shopTable tbody tr")).to_have_count(1, timeout=12000)
    boss.locator("#shopTable tbody tr").press("Enter")
    expect(boss.locator("dialog .facts")).to_contain_text("Karol Bagh")
    boss.keyboard.press("Enter")  # Edit
    expect(boss.locator("#se_via")).to_be_focused()
    boss.locator("#se_address").fill("Model Town")
    boss.keyboard.press("Escape")  # leaving asks first
    boss.get_by_role("button", name="Cancel", exact=True).last.click()
    expect(boss.locator("#se_address")).to_have_value("Model Town")
    boss.keyboard.press("F2")
    expect(boss.locator("dialog")).to_have_count(0, timeout=8000)
    (o,) = _saved(boss, base_url, dc)
    assert (o["shippingLocation"], o["orderVia"], o["typeOfSubmission"]) == ("Model Town", "Call", "Challan")


def _closed_order(page, base_url):
    """An order taken through every stage by the real calls: godown, delivery, receiving."""
    dc = _new_order(page, base_url, "Closed Lane")
    (o,) = _saved(page, base_url, dc)
    token = page.evaluate("sessionStorage.getItem('vt_token')")
    head, got = {"Authorization": "Bearer " + token}, {}
    for key, kind in (("deliveryStatus", "delivery-statuses"), ("paymentStatus", "payment-statuses")):
        name = f"{kind[:3]} {dc}"
        made = page.request.post(base_url + "admin/lookups/" + kind, headers=head, data={"name": name})
        assert made.ok, made.text()
        got[key] = name
    today = date.today().isoformat()
    form = {**got, "materialDeliveryDateTime": today + "T10:00", "dateOfReceiving": today}
    r = page.request.put(f"{base_url}o2d/orders/{o['slNo']}/admin", headers=head, data=form)
    assert r.json()["success"], r.text()
    (o,) = _saved(page, base_url, dc)
    assert o["stage"] == "Closed"
    return dc


def test_a_closed_order_is_not_listed_but_found_and_changed(boss, base_url):
    dc, other = _closed_order(boss, base_url), _new_order(boss, base_url, "Open Lane")
    boss.goto(base_url + "#o2d/shop")
    expect(boss.locator("#shopTable")).to_be_visible(timeout=12000)
    token = boss.evaluate("sessionStorage.getItem('vt_token')")
    listed = boss.request.get(base_url + "o2d/shop", headers={"Authorization": "Bearer " + token}).json()[
        "recentOrders"
    ]
    still = [o for o in listed if o["nowAt"]]
    assert dc not in [o["dcNo"] for o in still] and other in [o["dcNo"] for o in still]
    expect(boss.locator("[data-view=all] b")).to_have_text(f"{len(still):,}")
    boss.locator("#so_address").fill("half typed")
    boss.fill("#shopFind", dc)
    line = boss.locator("#shopTable tbody tr")
    expect(line).to_have_count(1, timeout=8000)
    expect(line).to_contain_text("Closed")
    expect(boss.locator("#so_address")).to_be_hidden()  # the new order folds away while a search is on
    line.get_by_role("button", name="Edit").click()  # a manager may change a closed order
    boss.locator("dialog .field", has_text="Remarks").locator("input").fill("Changed after closing")
    boss.keyboard.press("F2")
    expect(line).to_contain_text("Changed after closing", timeout=8000)  # the search stays on, with the new text
    boss.keyboard.press("F8")
    expect(boss.locator("#so_address")).to_have_value("half typed")
    expect(boss.locator("#so_via")).to_be_focused()
    expect(boss.locator("#shopFind")).to_have_value("")


def test_the_form_folds_and_a_card_explains_itself(boss, base_url):
    _new_order(boss, base_url)
    boss.keyboard.press("F8")
    expect(boss.locator("#so_via")).to_be_focused(timeout=12000)
    boss.locator("#so_address").fill("half typed")
    boss.click("#so_fold")
    expect(boss.locator("#so_address")).to_be_hidden()
    boss.keyboard.press("F8")
    expect(boss.locator("#so_address")).to_have_value("half typed")  # folding loses nothing
    boss.click("#so_fold")
    boss.reload()
    expect(boss.locator("#shopTable")).to_be_visible(timeout=12000)
    expect(boss.locator("#so_address")).to_be_hidden()  # this browser remembers it
    about = boss.locator("#does_godown")
    expect(about).to_be_hidden()
    boss.locator(".t-godown .tile-eye").hover()
    expect(about).to_contain_text("Gets the goods ready")
    boss.keyboard.press("Alt+1")
    boss.keyboard.press("F8")
    expect(boss.locator("#so_via")).to_be_focused(timeout=12000)  # F8 always means: I want the form


def test_a_missing_number_is_entered_or_closed(boss, base_url, migrated_db_url):
    from tests.test_o2d_screens import ensure_date

    day = date(2024, 2, 7)  # a day of its own: nothing else in the tests uses it
    with psycopg2.connect(migrated_db_url) as conn:
        ensure_date(conn, day)
    conn.close()
    token = boss.evaluate("sessionStorage.getItem('vt_token')")
    form = {"orderRcvdDate": day.isoformat(), "orderVia": "Call", "dcNo": "4", "typeOfSubmission": "Challan"}
    made = boss.request.post(base_url + "o2d/orders", headers={"Authorization": "Bearer " + token}, data=form)
    assert made.json()["success"], made.text()
    boss.goto(base_url + "#o2d/shop")
    boss.click("#missingBtn", timeout=12000)
    gap = boss.locator(".gap", has_text="7 Feb")
    expect(gap.locator("[data-gap]")).to_have_text(["1", "2", "3"], timeout=8000)
    gap.locator("[data-gap='3']").press("Enter")
    expect(boss.locator("#sm_date")).to_have_value(day.isoformat())
    expect(boss.locator("#sm_no")).to_have_value("3")
    expect(boss.locator("#sm_advance")).to_be_hidden()
    _keys(boss, "ca")
    boss.keyboard.press("F2")
    expect(gap.locator("[data-gap]")).to_have_text(["1", "2"], timeout=8000)
    gap.get_by_role("button", name="No bill").click()
    boss.keyboard.type("voided in BUSY")
    boss.keyboard.press("F2")
    expect(gap).to_have_count(0, timeout=8000)


def test_view_only_looks_but_has_no_form(boss, browser, base_url, migrated_db_url):
    import uuid

    from app import auth
    from tests.test_admin_ui import PW
    from tests.test_shell_ui import _sign_in

    _new_order(boss, base_url)
    name, errors = "vo_" + uuid.uuid4().hex[:6], []
    with psycopg2.connect(migrated_db_url) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO dim_user (username, password_hash, role, display_name, must_change_password) "
            "VALUES (%s, %s, 'accounts', 'Only Looks', false) RETURNING user_key",
            (name, auth.hash_password(PW)),
        )
        cur.execute(
            "INSERT INTO user_page_access (user_key, page_key, allowed, view_only) VALUES (%s, 'o2d_shop', true, true)",
            (cur.fetchone()[0],),
        )
    conn.close()
    page = _sign_in(browser, base_url, name, errors, width=390, height=800)
    page.goto(base_url + "#o2d/shop")
    expect(page.locator("#shopTable")).to_be_visible(timeout=12000)
    expect(page.locator("#so")).to_have_count(0)
    expect(page.locator("#shopTable .btn")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    assert not errors, errors
