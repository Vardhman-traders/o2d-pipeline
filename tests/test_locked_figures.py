# ruff: noqa: F811  (the shared fixtures are imported by name, the usual pytest pattern in this repo)
"""LOCKED FIGURES - the money results nobody may change by accident.

Every expected figure below was worked out by hand (the sum is written next to it), never copied from the program's own
output. If one of these fails, the code now gives the business a different answer than before. Do not edit the figure to
make the test pass: a figure changes only when the owner has decided that the rule itself changes.

The tests go through the same addresses the screens (and later the mobile app) use, so the code behind them can be moved
and rewritten freely as long as the answers stay the same.
"""
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest

from app import config, doc_numbers, modcommon, o2d_screens
from tests.conftest import _create_db, _drop_db, bill_no, run_migrations
from tests.test_attendance import own
from tests.test_decor import rpc
from tests.test_modules import days  # noqa: F401  (fixture)
from tests.test_o2d_cashier import _cashier, _confirm, _received, _status
from tests.test_o2d_screens import add, client, ensure_date, login, seed  # noqa: F401  (fixtures)
from tests.test_salary_rules import _employee, _month
from tests.test_sales_ui import PW, base_url, sync_api  # noqa: F401  (fixture)


@pytest.fixture(scope="module")
def migrated_db_url():
    """A database of its own: these entries must not reach the tests of other files, nor theirs these figures."""
    name, url = _create_db()
    assert run_migrations(url) == 0, "migrations failed on a fresh database"
    yield url
    _drop_db(name)


def _name(prefix: str) -> str:
    """A name of its own, so that the totals asked for are this test's only."""
    return f"{prefix} {uuid.uuid4().hex[:8]}"


# ------------------------------------------------------------------ amounts typed without a decimal point
@pytest.mark.parametrize("typed,effect,shown", [
    (5000, None, "50.00"), (12345, None, "123.45"), (1, None, "0.01"), (0, None, "0.00"), (12345, "subtract", "-123.45")])
def test_an_order_amount_is_shown_divided_by_100(typed, effect, shown):
    assert config.shown_amount(typed, effect) == Decimal(shown)


def test_no_amount_stays_no_amount():
    assert config.shown_amount(None) is None


# ------------------------------------------------------------------ Payments
def test_payment_balances(client, db_conn, days, seed):
    admin = login(client, db_conn, "admin")
    company = _name("Locked Co")
    assert client.post("/payments/companies", json={"name": company}, headers=admin).json()["success"]

    def enter(type_name, mode, typed, who=admin):
        r = client.post("/payments/transactions", headers=who, json={
            "date": days.isoformat(), "type": type_name, "company": company, "party": "Locked Party", "mode": mode,
            "amount": typed, "invoice": "", "remarks": ""}).json()
        assert r["success"], r

    enter("Payment Received", "Cash", 1234550)      # 12,345.50
    enter("Payment Paid", "Cash", 30025)            #    300.25
    enter("Payment Received", "Bank", 500075)       #  5,000.75
    enter("Payment Paid", "Bank", 100010)           #  1,000.10
    cashier = login(client, db_conn, "cashier")
    enter("Payment Received", "PENDING", 999900, who=cashier)     # 9,999.00, still waiting for approval: in no balance
    d = client.get("/payments/dashboard", params={"company": company}, headers=admin).json()
    assert d["cashInHand"] == 12045.25              # 12,345.50 - 300.25
    assert d["bankBalance"] == 4000.65              #  5,000.75 - 1,000.10
    assert d["totalReceived"] == 12345.50           # cash only
    assert d["totalPaid"] == 300.25                 # cash only
    assert d["pendingEntries"] == 1


def test_regular_expense_balance(client, db_conn, days, seed):
    admin = login(client, db_conn, "admin")
    account = _name("Locked float")
    r = client.post("/admin/masters/expense_account", json={"name": account, "opening_balance": 1000}, headers=admin)
    assert r.status_code in (200, 201), r.text
    cat = client.get("/payments/expenses/bootstrap", headers=admin).json()["categories"][0]

    def enter(**kw):
        r = client.post("/payments/expenses/entries", json={"account": account, **kw}, headers=admin)
        assert r.status_code == 201, r.text
        return r.json()

    assert enter(kind="Topup", amount=500.50)["balance"] == 1500.50
    assert enter(kind="Expense", amount=250.25, category=cat, paidTo="Tea")["balance"] == 1250.25
    wrong = enter(kind="Expense", amount=2000, category=cat, paidTo="Typed wrong")
    assert wrong["balance"] == -749.75 and wrong["overdrawn"] is True
    r = client.post(f"/payments/expenses/entries/{wrong['key']}/void", json={"reason": "typed wrong"}, headers=admin)
    assert r.json()["balance"] == 1250.25           # a cancelled entry leaves the balance


# ------------------------------------------------------------------ salary
def test_salary_with_leaves_a_half_day_and_an_advance(client, db_conn, seed):
    """27,500 a month over 30 days = 916.67 a day. Wed 10, Thu 11, Fri 12 June absent and Tue 16 a half day = 3.5 days cut."""
    name = _name("Locked Salary")
    boss, key = _employee(client, db_conn, name, salary=27500)
    _month(db_conn, key, 2026, 6, absent=(10, 11, 12), half=(16,))
    assert own(client, boss, "addAdvancePayment", name, 3333.33, "", "2026-06-20")["status"] == "ok"
    r = own(client, boss, "getSalaryReport", name, 2026, 6)
    assert r["perDaySalary"] == 916.67
    assert r["leaves"] == 3 and r["totalDeductionDays"] == 3.5 and r["bonus"] == 0
    assert r["deductionAmount"] == 3208             # 3.5 x 916.666 = 3,208.33
    assert r["totalAdvance"] == 3333.33
    assert r["netSalary"] == 20958                  # 27,500 - 3,208.33 - 3,333.33 = 20,958.33
    sheet = {x["name"]: x for x in own(client, boss, "getSalaryAll", 2026, 6)["rows"]}[name]
    assert sheet["netSalary"] == 20958              # the sheet for everybody says the same as the person's own report


def test_salary_of_a_full_month_has_the_bonus_day(client, db_conn, seed):
    name = _name("Locked Bonus")
    boss, key = _employee(client, db_conn, name, salary=27500)
    _month(db_conn, key, 2026, 6)
    r = own(client, boss, "getSalaryReport", name, 2026, 6)
    assert r["bonus"] == 917 and r["totalDeductionDays"] == 0
    assert r["netSalary"] == 28417                  # 27,500 + 916.67 = 28,416.67


# ------------------------------------------------------------------ VT Decor
def test_decor_balance_and_profit(client, db_conn, seed):
    owner = login(client, db_conn, "admin")
    before = rpc(client, owner, "getAllBusinessLedger")
    code = rpc(client, owner, "addClient", name=_name("Locked Site"), mobile="9999900001", amount=100000.50,
               productType="Wallpaper")["clientId"]
    assert rpc(client, owner, "addItem", clientId=code, product="Border", amount=5000.25)["ok"]
    for amount, mode in ((40000.50, "UPI"), (10000.25, "Cash")):
        assert rpc(client, owner, "addPayment", clientId=code, stage="", amount=amount, mode=mode)["ok"]
    for amount, kind in ((3000.40, "Labour"), (500.10, "Transport")):
        assert rpc(client, owner, "addExpense", clientId=code, type=kind, amount=amount)["ok"]

    c = rpc(client, owner, "getClientDetail", clientId=code)["client"]
    assert c["amount"] == pytest.approx(105000.75)          # 1,00,000.50 + 5,000.25
    assert c["totalPaid"] == pytest.approx(50000.75)        #   40,000.50 + 10,000.25
    assert c["balance"] == pytest.approx(55000.00)          # 1,05,000.75 - 50,000.75
    assert c["totalExpenses"] == pytest.approx(3500.50)     #    3,000.40 + 500.10
    assert c["grossProfit"] == pytest.approx(46500.25)      #   50,000.75 - 3,500.50 (received, not contract, less expenses)
    gp = next(s for s in rpc(client, owner, "getGPData")["sites"] if s["clientId"] == code)
    assert gp["gp"] == pytest.approx(46500.25) and gp["gpPct"] == "93.0"     # 46,500.25 / 50,000.75 = 92.999%

    after = rpc(client, owner, "getAllBusinessLedger")
    added = {k: round(after[k] - before[k], 2) for k in
             ("totalContract", "totalReceived", "totalExpenses", "totalBalance", "totalProfit")}
    assert added == {"totalContract": 105000.75, "totalReceived": 50000.75, "totalExpenses": 3500.50,
                     "totalBalance": 55000.00, "totalProfit": 46500.25}


@pytest.mark.slow
def test_quotation_gst_in_the_browser(base_url, client, db_conn, seed):
    """The GST is worked out by the page itself, so this runs the page.
    3 x 1,499.50 = 4,498.50, less 10% (449.85), less 50 = 3,998.65. With 2 x 250 = 500 the subtotal is 4,498.65.
    CGST 9% = 404.88, SGST 9% = 404.88, total 5,308.41 (4,498.65 x 1.18 = 5,308.407)."""
    admin = login(client, db_conn, "admin")
    token = admin["Authorization"].removeprefix("Bearer ")
    party = _name("Locked GST")
    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_context().new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        # signed in the way the portal leaves it; the test server has its own signing key, so sign in there
        page.goto(base_url)
        token = page.evaluate("""async ([u, pw]) => (await (await fetch('/auth/login', {method: 'POST',
            headers: {'Content-Type': 'application/json'}, body: JSON.stringify({username: u, password: pw})})).json()).access_token""",
                              [client.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).json()["username"], PW])
        assert token, "could not sign in on the test server"
        page.evaluate("t => sessionStorage.setItem('vt_token', t)", token)
        with page.expect_response("**/decor/rpc"):
            page.goto(base_url + "/decor/quotation.html")
        page.wait_for_function("document.getElementById('q_pno').value !== ''", timeout=10000)
        page.evaluate("document.getElementById('itemsBody').innerHTML = ''; addRow(); addRow();")
        for i, item in enumerate(({"d": "Wallpaper", "q": "3", "m": "1499.50", "p": "10", "da": "50"},
                                  {"d": "Border", "q": "2", "m": "250", "p": "0", "da": "0"})):
            for css, value in item.items():
                page.locator("#itemsBody tr").nth(i).locator("." + css).fill(value)
        page.fill("#q_client", party)
        page.fill("#q_mobile", "9999900002")
        page.fill("#q_cgst", "9")
        page.fill("#q_sgst", "9")
        shown = {k: page.locator("#" + k).text_content() for k in ("tSub", "tCgst", "tSgst", "tGrand")}
        assert shown == {"tSub": "Rs.4,498.65", "tCgst": "Rs.404.88", "tSgst": "Rs.404.88", "tGrand": "Rs.5,308.41"}
        page.click("text=Save & Preview")
        sync_api.expect(page.locator("#pvTotals")).to_contain_text("Rs.5,308.41", timeout=10000)
        words = page.locator("#pvAdv").text_content()
        assert "Five Thousand Three Hundred Eight Only" in words
        browser.close()
    assert not errors, errors
    with db_conn.cursor() as cur:
        cur.execute("SELECT subtotal, cgst_pct, sgst_pct, grand_total FROM fact_decor_quotation WHERE client_name = %s", (party,))
        saved = [round(float(x), 2) for x in cur.fetchone()]
    assert saved == [4498.65, 9, 9, 5308.41]                # what is saved is what was shown


# ------------------------------------------------------------------ the cashier
def test_cashier_totals(client, db_conn, seed):
    admin = login(client, db_conn, "admin")
    cash = _status(client, admin, True)                     # a payment status of its own: its line holds this test's orders only
    cashier = _cashier(client, db_conn)
    first, _ = _received(client, db_conn, cash, amount=5000)        #  50.00
    _received(client, db_conn, cash, amount=12345)                  # 123.45
    today = o2d_screens.today_ist()                 # and a cancelled order of 20.00, which counts as minus
    gone = add(client, login(client, db_conn, "shop"), today, bill_no())["slNo"]
    godown, desk = login(client, db_conn, "godown"), login(client, db_conn, "shop_dispatch")
    r = client.put(f"/o2d/orders/{gone}/godown", headers=godown, json={"deliveryStatus": "Cancelled"})
    assert r.json()["success"]
    assert client.put(f"/o2d/orders/{gone}/dispatch", headers=desk, json={
        "dateOfReceiving": today.isoformat(), "paymentStatus": cash, "amountReceived": 2000}).json()["success"]

    def line(box):
        s = client.get("/o2d/cashier", headers=cashier).json()["summary"][box]
        return next(((m["orders"], round(m["amount"], 2)) for m in s["byMode"] if m["mode"] == cash), (0, 0))

    assert line("awaiting") == (3, 153.45)                  # 50.00 + 123.45 - 20.00
    assert _confirm(client, cashier, first).json()["success"]
    assert line("awaiting") == (2, 103.45) and line("confirmed") == (1, 50.00)


# ------------------------------------------------------------------ bill numbers
def test_challans_restart_daily_and_invoices_each_financial_year():
    last, first = date(2027, 3, 31), date(2027, 4, 1)
    for daily in ("Challan", "Sales Return Challan"):
        assert doc_numbers.series_key(daily, last) == "2027-03-31"
        assert doc_numbers.series_key(daily, first) == "2027-04-01"
    for yearly in ("Invoice", "Sales Return Invoice"):
        assert doc_numbers.series_key(yearly, last) == "2026-27" and doc_numbers.series_key(yearly, first) == "2027-28"
    assert doc_numbers.fy_bounds(last) == (date(2026, 4, 1), date(2027, 3, 31))


def test_a_challan_number_is_used_once_a_day_and_an_invoice_number_once_a_year(client, db_conn, seed):
    shop = login(client, db_conn, "shop")
    d1, d2 = (o2d_screens.today_ist() - timedelta(days=n) for n in (4, 5))
    for d in (d1, d2):
        ensure_date(db_conn, d)
    no = bill_no()

    def save(day, typ):
        r = client.post("/o2d/orders", headers=shop, json={
            "orderRcvdDate": day.isoformat(), "orderVia": "Call", "dcNo": no, "typeOfSubmission": typ})
        return r.status_code == 200 and r.json().get("success") is True

    assert save(d1, "Challan") and not save(d1, "Challan")          # the same day: refused
    assert save(d2, "Challan")                                      # another day: a new series
    assert save(d1, "Invoice") and not save(d1, "Invoice")
    if doc_numbers.fy_label(d1) == doc_numbers.fy_label(d2):        # (not so when 1 April falls between)
        assert not save(d2, "Invoice")                              # another day of the same year: still refused


def test_today_is_the_indian_date():
    assert modcommon.today_ist() == o2d_screens.today_ist()
