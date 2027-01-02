# ruff: noqa: F811  (the shared fixtures are imported by name, the usual pytest pattern in this repo)
"""The common structure in a real browser: the side menu, Home, Ctrl+K and the shortcuts,
on the portal and on the pages not rebuilt yet."""

import re
import uuid
from datetime import date

import psycopg2
import pytest

from tests.conftest import bill_no
from tests.test_admin_ui import PW, base_url, sync_api  # noqa: F401  (fixture)

pytestmark = pytest.mark.slow
expect = sync_api.expect


@pytest.fixture()
def browser():
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture()
def boss(browser, base_url):
    errors: list[str] = []
    page = _sign_in(browser, base_url, "ui_admin", errors)
    yield page
    assert not errors, errors


def _sign_in(browser, base_url, username, errors, width=1366, height=800):
    ctx = browser.new_context(viewport={"width": width, "height": height})
    ctx.route(
        lambda url: not url.startswith(base_url), lambda route: route.abort()
    )  # fonts from outside: not needed here
    page = ctx.new_page()
    page.on("pageerror", lambda e: errors.append(f"{page.url}: {e}"))
    page.goto(base_url)
    page.fill(".login-screen input[type=text]", username)
    page.fill(".login-screen input[type=password]", PW)
    page.click(".login-screen button[type=submit]")
    expect(page.locator("#needs")).not_to_contain_text("Looking", timeout=8000)
    return page


def _new_order(page, base_url, place="Karol Bagh") -> str:
    token, dc = page.evaluate("sessionStorage.getItem('vt_token')"), bill_no()
    made = page.request.post(
        base_url + "o2d/orders",
        headers={"Authorization": "Bearer " + token},
        data={
            "orderRcvdDate": date.today().isoformat(),
            "orderVia": "Call",
            "dcNo": dc,
            "typeOfSubmission": "Challan",
            "shippingLocation": place,
        },
    )
    assert made.json()["success"], made.text()
    return dc


def _go(page, words):
    page.keyboard.press("Control+k")
    expect(page.locator("#vsSearch")).to_be_focused()
    page.keyboard.type(words)
    page.keyboard.press("Enter")


def test_menu_home_and_the_alt_keys(boss, base_url):
    _new_order(boss, base_url)
    boss.reload()
    expect(boss.locator(".need", has_text="New orders waiting for the godown")).to_be_visible(timeout=8000)
    expect(boss.locator("main")).not_to_contain_text("null")
    expect(boss.locator(".vs-item")).to_have_count(9)
    boss.keyboard.press("Alt+2")
    expect(boss.locator(".vs-sub")).to_have_text(["Overview", "All orders"])
    expect(boss).to_have_url(base_url + "#dashboard/overview")
    expect(boss.locator(".vs-sub.on")).to_have_text("Overview")
    expect(boss.locator(".vs-item.on")).to_contain_text("Dashboard")
    boss.locator(".vs-sub", has_text="All orders").press("Enter")
    expect(boss).to_have_url(base_url + "#dashboard/orders")
    expect(boss.locator(".vs-sub.on")).to_have_text("All orders")
    boss.keyboard.press("Alt+0")
    expect(boss.locator("#panel table")).to_be_visible(timeout=8000)
    expect(boss.locator(".vs-sub")).to_have_count(0)
    boss.locator(".module-tabs .subtab").first.press("ArrowRight")
    expect(boss.locator(".module-tabs .subtab", has_text="Dropdown values")).to_be_focused()
    boss.go_back()
    boss.go_back()
    expect(boss.locator(".vs-item.on")).to_contain_text("Dashboard")
    boss.reload()  # a refresh stays on the same screen
    expect(boss.locator(".vs-sub.on")).to_have_text("All orders", timeout=8000)
    boss.keyboard.press("Alt+4")
    expect(boss.locator("#vsToast")).to_contain_text("nothing for you on Alt 4")
    boss.keyboard.press("F1")
    expect(boss.locator("dialog")).to_contain_text("New order, from any screen")
    boss.keyboard.press("Escape")
    expect(boss.locator("dialog")).to_have_count(0)


def test_home_shuts_its_list_shows_figures_and_what_is_left_to_redesign(boss, base_url):
    _new_order(boss, base_url)
    boss.reload()
    expect(boss.locator("#needsCount")).not_to_be_empty(timeout=8000)
    boss.locator("#needsToggle").press("Enter")
    expect(boss.locator("#needs")).to_be_hidden()
    expect(boss.locator("#needsCount")).to_be_visible()  # shut, it still says how much waits
    boss.reload()
    expect(boss.locator("#needsToggle")).to_have_attribute("aria-expanded", "false", timeout=8000)  # remembered
    boss.locator("#needsToggle").click()
    expect(boss.locator(".need").first).to_be_visible(timeout=8000)

    expect(boss.locator("#tileO2d .fig")).to_have_count(2, timeout=8000)
    expect(boss.locator("#tileO2d")).to_contain_text("Open orders")
    expect(boss.locator("#tile_payments .fig b").first).to_contain_text("₹")
    expect(boss.locator("#tileO2d .tile-lock")).to_be_visible()
    expect(boss.locator("#tileDashboard .tile-lock")).to_have_count(0)
    expect(boss.locator(".vs-item.vs-old")).to_have_count(7)
    boss.click("#revampBtn")
    expect(boss.locator("dialog h2")).to_contain_text("Redesign so far: 4 of")
    boss.locator("dialog a.vs-rev", has_text="Weekly off").click()  # a locked screen still opens
    expect(boss).to_have_url(base_url + "#setup/schedule")
    expect(boss.locator(".module-tabs .vs-lock")).to_have_count(8)


def test_the_overview_leads_to_the_orders_behind_it(boss, base_url):
    dc = _new_order(boss, base_url)
    boss.goto(base_url + "#dashboard/overview")
    expect(boss.locator(".journey li").first).to_contain_text("Orders placed", timeout=8000)
    topics = boss.locator(".chapter-btn .topic").all_inner_texts()  # the headings; their charts open on a click
    five = ["Orders", "Deliveries", "Waiting now", "Money", "Team and open points"]
    assert topics[:3] == five[:3]
    assert topics == [t for t in five if t in topics]  # one with nothing behind it is left out
    expect(boss.locator(".chapter-body:visible")).to_have_count(0)
    for key in ("orders", "deliveries", "waiting"):
        boss.locator(f"[data-chapter={key}]").press("Enter")
    expect(boss.locator(".chapter-body:visible")).to_have_count(3)
    for chart in ("#pace .line", "#channels .ring circle", "#areas .hbar", "#waiting .stack-row"):
        expect(boss.locator(chart).first).to_be_attached()
    boss.locator("#areas .hbar").first.press("Enter")  # a bar: the orders it stands for
    expect(boss.locator("dialog .note").first).to_contain_text("order", timeout=8000)
    boss.keyboard.press("Escape")
    boss.locator(".stack-track button").first.press("Enter")  # a part of a bar: the orders in it
    expect(boss.locator("dialog .note").first).to_contain_text("order", timeout=8000)
    boss.keyboard.press("Escape")
    chart = boss.locator(".lines")
    chart.press("End")  # the last day, read out without a mouse
    expect(boss.locator("#tip")).to_contain_text("placed")
    chart.press("Enter")
    expect(boss.locator("dialog")).to_contain_text(dc, timeout=8000)
    boss.keyboard.press("Escape")
    boss.locator("#paceTable").press("Enter")
    expect(boss.locator("#pace table tbody tr")).to_have_count(30)
    waiting = boss.locator("[data-chapter=waiting] .finding").inner_text().split()[0]
    boss.click("#ovAllOpen")
    expect(boss.locator("#f_period")).to_have_value("any")
    expect(boss.locator("#orderKpis .k-open b")).to_have_text(waiting, timeout=8000)


def test_go_anywhere_opens_screens_and_orders(boss, base_url):
    dc = _new_order(boss, base_url, place="Lane " + uuid.uuid4().hex[:6])
    _go(boss, "weekly")
    expect(boss).to_have_url(base_url + "#setup/schedule")
    _go(boss, dc)  # Enter before the answer is there: it waits for it
    expect(boss.locator("dialog.order-modal h2")).to_contain_text(dc, timeout=8000)
    boss.keyboard.press("Escape")
    expect(boss).to_have_url(base_url + "#setup/schedule")  # still on the screen the search was opened from
    boss.keyboard.press("Control+k")
    boss.keyboard.type("zzzz nothing")
    expect(boss.locator(".vs-info")).to_contain_text("Nothing found", timeout=8000)
    boss.keyboard.press("Escape")
    boss.goto(base_url + "#order/999999")  # a link to an order opens it over the screen you are on
    expect(boss.locator("dialog.order-modal")).to_contain_text("Order not found", timeout=8000)


def test_a_form_is_filled_and_saved_without_the_mouse(boss, base_url):
    name = "kb" + uuid.uuid4().hex[:6]
    boss.keyboard.press("Alt+0")
    boss.get_by_role("button", name="+ Add member").click()
    boss.keyboard.type("Key Board")
    boss.keyboard.press("Enter")
    boss.keyboard.type(name)
    boss.keyboard.press("Alt+1")
    expect(boss.locator("#vsLeave")).to_be_visible()
    boss.keyboard.press("Enter")
    expect(boss.locator("#vsLeave")).to_have_count(0)
    expect(boss.locator("dialog input").nth(1)).to_be_focused()  # back in the box the person was in, not the first one
    boss.keyboard.press("Shift+Enter")
    expect(boss.locator("dialog input").first).to_be_focused()
    boss.keyboard.press("Alt+1")  # a slip of the finger does not lose what was typed
    expect(boss.locator("#vsLeave")).to_be_visible()
    boss.keyboard.press("Enter")  # "Stay here" is ready
    expect(boss.locator("dialog input").nth(1)).to_have_value(name)
    boss.locator("dialog input").first.focus()
    boss.keyboard.press("Enter")  # name and role are filled: straight to the password
    expect(boss.locator("dialog input").nth(2)).to_be_focused()
    boss.keyboard.type("Temp-Pass-12345")
    boss.keyboard.press("F2")
    expect(boss.locator("dialog h2")).to_have_text("Member created", timeout=8000)
    boss.keyboard.press("Escape")
    expect(boss.locator("#panel tbody tr", has_text=name)).to_have_count(1, timeout=8000)
    boss.keyboard.press("Alt+1")  # saved: nothing left to ask about
    expect(boss.locator(".home-head")).to_be_visible()


def test_arrows_move_in_the_order_list_and_enter_opens(boss, base_url):
    _new_order(boss, base_url)
    dc = _new_order(boss, base_url)
    boss.goto(base_url + "#dashboard/orders")
    boss.reload()
    row = boss.locator("#ordersTable tbody tr")
    expect(row.first).to_contain_text(dc, timeout=8000)
    boss.keyboard.press("ArrowDown")
    expect(row.nth(0)).to_be_focused()
    boss.keyboard.press("ArrowDown")
    expect(row.nth(1)).to_be_focused()
    boss.keyboard.press("ArrowUp")
    boss.keyboard.press("Enter")
    expect(boss.locator("dialog.order-modal h2")).to_contain_text(dc, timeout=8000)


@pytest.mark.parametrize(
    "words,page_path,shown",
    [
        ("pay challan", "payments/#ch", "#payTabCh.active"),
        ("decor quotations", "decor/#quotations", "#tabBar .tab.active[data-tab=quotations]"),
        ("att salary", "attendance/dashboard.html#salary", "#t-salary.active"),
        ("compliance", "delegation/#chkcal", "#tabChkCalBtn.vt-tab-active"),
        ("godown receiving", "sales/#receiving", "#receivingSection:visible"),
        ("purchase", "purchase/", "#vsMenuBtn"),
    ],
)
def test_pages_not_rebuilt_yet_open_on_the_right_part(boss, base_url, words, page_path, shown):
    _go(boss, words)
    expect(boss.locator(shown)).to_be_visible(timeout=12000)
    expect(boss).to_have_url(base_url + page_path)
    boss.click("#vsMenuBtn")  # the same menu there
    expect(boss.locator(".vs-drawer .vs-item")).to_have_count(9)
    boss.keyboard.press("Escape")
    boss.keyboard.press("F8")  # and the same keys
    expect(boss.locator("#so_via")).to_be_focused(timeout=12000)
    boss.keyboard.press("Alt+1")
    expect(boss.locator(".home-head")).to_be_visible(timeout=8000)


def test_half_typed_order_is_not_lost_to_a_shortcut(boss, base_url):
    boss.keyboard.press("F8")
    box = boss.locator("#so_remarks")
    expect(box).to_be_visible(timeout=12000)
    box.fill("Some words")
    boss.keyboard.press("F8")  # already there: what is typed stays
    expect(boss.locator("#so_via")).to_be_focused()
    expect(box).to_have_value("Some words")
    boss.keyboard.press("Alt+1")
    expect(boss.locator("#vsLeave")).to_be_visible()
    boss.keyboard.press("Escape")
    expect(box).to_have_value("Some words")
    boss.keyboard.press("Alt+1")
    boss.click("#vsLeave")
    expect(boss.locator(".home-head")).to_be_visible(timeout=8000)


def test_the_godown_on_a_phone(browser, base_url, migrated_db_url):
    from app import auth

    name, errors = "ph_" + uuid.uuid4().hex[:6], []
    with psycopg2.connect(migrated_db_url) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO dim_user (username, password_hash, role, display_name, must_change_password) "
            "VALUES (%s, %s, 'godown', 'Phone Person', false)",
            (name, auth.hash_password(PW)),
        )
    conn.close()
    page = _sign_in(browser, base_url, name, errors, width=390, height=800)
    dc = _new_order(_sign_in(browser, base_url, "ui_admin", errors), base_url)
    assert page.evaluate("document.documentElement.scrollWidth") <= 390  # nothing runs off the side
    expect(page.locator(".vs-lock, #revampBtn")).to_have_count(0)  # the locks are the admin's
    expect(page.locator("#newOrderBtn, #tileSetup, #tileDashboard")).to_have_count(0)
    page.click("#accountBtn")  # who is signed in: top right, also on a phone
    expect(page.locator("#accountMenu")).to_contain_text("Phone Person")
    page.keyboard.press("Escape")
    expect(page.locator("#accountMenu")).to_be_hidden()
    page.click("#menuBtn")
    expect(page.locator(".vs-drawer")).not_to_contain_text("Setup")
    page.keyboard.press("Escape")
    page.keyboard.press("F8")
    expect(page.locator("#vsToast")).to_contain_text("cannot place orders")
    page.click("#goBtn")
    page.keyboard.type(dc)
    page.locator(".vs-row", has_text=dc).click()
    expect(page).to_have_url(
        re.compile("/sales/#godown/" + dc), timeout=8000
    )  # no Dashboard: it opens on the godown's own screen
    expect(page.locator("#topbar_searchBody")).to_contain_text(dc, timeout=12000)
    assert not errors, errors


def test_the_hidden_keys_still_reach_the_server(boss):
    expect(boss.locator("#tileSetup")).to_be_visible()
    with boss.expect_request("**/admin/vault/knock") as sent:
        boss.keyboard.type("abc-123")
        boss.keyboard.press("Enter")
    assert sent.value.post_data_json == {"keys": "abc-123"}


@pytest.mark.parametrize("width", [1280, 1366])
def test_the_menu_button_fits_in_the_order_screens_bar(boss, base_url, width):
    """The old bar never wraps, so anything added to it can push Logout off the screen."""
    boss.set_viewport_size({"width": width, "height": 800})
    boss.goto(base_url + "sales/#shop")
    expect(boss.locator("#vsMenuBtn")).to_be_visible(timeout=8000)
    expect(boss.locator("#topbar_search")).to_be_visible(timeout=12000)
    assert boss.evaluate("document.documentElement.scrollWidth") <= width


def test_a_key_pressed_before_the_menu_has_loaded_is_not_lost(boss, base_url):
    def slow(route):
        boss.wait_for_timeout(600)
        route.continue_()

    boss.route("**/app/menu", slow)
    boss.goto(base_url + "sales/", wait_until="domcontentloaded")
    boss.keyboard.press("Alt+1")
    expect(boss.locator(".home-head")).to_be_visible(timeout=8000)


@pytest.mark.parametrize("width", [1366, 390])
def test_signing_in_by_keyboard_in_the_design_font(browser, base_url, width):
    ctx = browser.new_context(viewport={"width": width, "height": 800})
    ctx.route(lambda url: not url.startswith(base_url), lambda route: route.abort())  # nothing may come from outside
    page = ctx.new_page()
    page.goto(base_url)
    expect(page.locator("#loginUser")).to_be_focused()
    expect(page.locator("#markAttendanceBtn")).to_be_in_viewport()
    expect(page.locator(".login-go")).to_be_in_viewport()
    assert page.evaluate("document.fonts.ready.then(() => document.fonts.check(\"16px 'Anek Latin'\"))")
    assert page.evaluate("[...document.fonts].some((f) => f.family.includes('Anek') && f.status === 'loaded')")
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    page.keyboard.type("ui_admin")
    page.keyboard.press("Enter")
    expect(page.locator("#loginPass")).to_be_focused()
    page.keyboard.type("not the password")
    page.keyboard.press("Enter")
    expect(page.locator(".login-box .msg.error")).not_to_be_empty(timeout=8000)
    expect(page.locator("#loginPass")).to_be_focused()
    page.keyboard.type(PW)
    page.click("#showPassword")
    expect(page.locator("#loginPass")).to_have_attribute("type", "text")
    page.keyboard.press("Enter")
    expect(page.locator(".home-head")).to_be_visible(timeout=8000)


def test_every_table_of_the_overview_stays_inside_its_frame(boss, base_url):
    _new_order(boss, base_url)
    boss.keyboard.press("Alt+2")
    expect(boss.locator(".journey li").first).to_contain_text("Orders placed", timeout=8000)
    boss.click("#ovAll")
    expect(boss.locator("#ovAll")).to_have_text("Close all")
    for button in boss.locator(".report figcaption .linklike").all():
        button.click()
    inside = boss.evaluate("""() => [...document.querySelectorAll('.report .table-wrap')].map((w) => {
        const t = w.querySelector('table').getBoundingClientRect(), f = w.getBoundingClientRect();
        const scrolls = getComputedStyle(w).overflowY === 'auto';
        return t.bottom <= f.bottom + 1 || (scrolls && w.scrollHeight > w.clientHeight); })""")
    assert len(inside) >= 4 and all(inside)


def test_a_manager_without_the_shop_screen_gets_one_new_order_button_too(browser, base_url, migrated_db_url):
    from app import auth

    name, errors = "mg_" + uuid.uuid4().hex[:6], []
    with psycopg2.connect(migrated_db_url) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO dim_user (username, password_hash, role, display_name, must_change_password) "
            "VALUES (%s, %s, 'accounts', 'Order Manager', false) RETURNING user_key",
            (name, auth.hash_password(PW)),
        )
        key = cur.fetchone()[0]
        for page_key in ("dashboard_orders", "o2d_manage"):
            cur.execute(
                "INSERT INTO user_page_access (user_key, page_key, allowed) VALUES (%s, %s, true)", (key, page_key)
            )
    conn.close()
    page = _sign_in(browser, base_url, name, errors)
    page.goto(base_url + "#dashboard/orders")
    expect(page.locator("#orderCount")).to_be_visible(timeout=8000)
    expect(page.locator("#newOrderBtn")).to_have_count(0)
    page.get_by_role("button", name="New order").click()  # strict: there is exactly one
    expect(page.locator("dialog h2")).to_have_text("New order")
    dc = bill_no()
    for words in ("ca", "chal", dc, "Rohini"):  # the shop's own form, in a window
        page.keyboard.type(words)
        page.keyboard.press("Enter")
    page.keyboard.press("F2")
    expect(page.locator("#actionSummary")).to_contain_text(f"Order {dc}", timeout=8000)
    assert not errors, errors


def test_pages_of_orders_and_one_way_to_add_one(boss, base_url):
    for _ in range(30):
        _new_order(boss, base_url)
    boss.goto(base_url + "#dashboard/orders")
    boss.locator("#orderKpis .k-total .score-main").click(timeout=8000)
    boss.select_option("#f_period", "any")
    boss.select_option("#perPage", "25")
    expect(boss.locator("#ordersTable tbody tr")).to_have_count(25, timeout=8000)
    first = boss.locator("#ordersTable tbody tr td").first.inner_text()
    boss.locator('.pager [data-go="next"]').click()
    expect(boss.locator("#orderCount")).to_contain_text("Showing 26–", timeout=8000)
    expect(boss.locator('.pager [data-go="next"], .pager [aria-current]').first).to_be_visible()
    expect(boss.locator("#ordersTable tbody tr td").first).not_to_have_text(first)
    expect(boss.locator(".pager [aria-current]")).to_have_text("2")
    expect(boss.get_by_role("button", name="New order")).to_have_count(1)  # the one at the top; no second form here
    expect(boss.locator("#addOrderBtn")).to_have_count(0)


def test_signing_out_leaves_no_menu_behind(boss, base_url):
    boss.keyboard.press("Alt+0")
    expect(boss.locator("#panel table")).to_be_visible(timeout=8000)
    boss.click("#accountBtn")
    boss.get_by_role("button", name="Sign out").click()
    expect(boss.locator(".login-screen")).to_be_visible()
    expect(boss).to_have_url(base_url)
    boss.keyboard.press("Control+k")
    expect(boss.locator("dialog")).to_have_count(0)
