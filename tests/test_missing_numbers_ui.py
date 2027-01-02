# ruff: noqa: F811
"""The Missing Numbers panel in a real browser (Shop dashboard): enter 1 and 8 -> 2 to 7 appear on top; click one, enter it,
and it disappears. Needs Playwright + Chromium; skipped when missing."""
import re
from datetime import date, timedelta

import pytest

from tests.test_sales_ui import PW, base_url, sync_api  # noqa: F401  (fixture + helpers)

pytestmark = pytest.mark.slow


def _free_day(db_url):
    """The latest past day without a single order: the whole run shares one database, so no fixed day is safe."""
    import psycopg2
    conn = psycopg2.connect(db_url)
    with conn.cursor() as cur:
        cur.execute("SELECT full_date FROM dim_date WHERE date_key IN "
                    "(SELECT order_received_date_key FROM fact_orders)")
        used = {r[0] for r in cur.fetchall()}
    conn.close()
    return next(day for day in (date.today() - timedelta(days=n) for n in range(3, 400)) if day not in used)


def test_missing_numbers_panel_lists_clicks_and_clears(base_url, migrated_db_url):
    expect = sync_api.expect
    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(base_url)
        page.fill(".login-screen input[type=text]", "ui_shop")
        page.fill(".login-screen input[type=password]", PW)
        page.click(".login-screen button[type=submit]")
        page.wait_for_selector("text=O2D Portal")
        page.goto(base_url.rstrip("/") + "/sales/")   # the old page; the new one: test_shop_entry_ui.py
        page.wait_for_selector("#appScreen", state="visible")
        expect(page.locator("#shop_orderVia option", has_text=re.compile(r"^Call$"))).to_have_count(1, timeout=8000)

        day = _free_day(migrated_db_url)   # a day of its own: other tests in the run punch numbers too
        for dc in ("1", "8"):
            page.evaluate(f"setDatePickerValue('shop_orderRcvdDate', '{day.isoformat()}')")
            page.select_option("#shop_orderVia", label="Call")
            page.select_option("#shop_typeOfSubmission", label="Challan")
            page.fill("#shop_dcNo", dc)
            page.click("#shop_saveBtn")
            expect(page.locator("#shop_statusMsg")).to_contain_text("Order saved", timeout=8000)

        page.click("#shop_missingBody >> xpath=preceding-sibling::h2")   # the card starts collapsed
        sel = "#shop_missingWrapper a.gap-num[onclick*=\"'" + day.isoformat() + "'\"]"
        pills = page.locator(sel)   # that day's pills only
        expect(pills).to_have_text(["2", "3", "4", "5", "6", "7"], timeout=8000)
        
        pills.filter(has_text="5").click()
        expect(page.locator("#mm_dcNo")).to_have_value("5")
        page.select_option("#mm_via", label="Call")
        page.fill("#mm_loc", "Rohini")
        page.click("#mm_save")
        expect(pills).to_have_text(["2", "3", "4", "6", "7"], timeout=8000)
        assert not errors, errors
        browser.close()


def test_reports_are_one_multi_select_and_download_one_pdf_each(base_url, migrated_db_url):
    import psycopg2

    from app import auth
    conn = psycopg2.connect(migrated_db_url)
    with conn.cursor() as cur:
        cur.execute("INSERT INTO dim_user (username, password_hash, role, display_name, must_change_password) "
                    "VALUES ('ui_admin_reports', %s, 'admin', 'UI admin', false) ON CONFLICT DO NOTHING", (auth.hash_password(PW),))
    conn.commit()
    conn.close()
    expect = sync_api.expect
    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=True).new_page()
        page.goto(base_url)
        page.fill(".login-screen input[type=text]", "ui_admin_reports")
        page.fill(".login-screen input[type=password]", PW)
        page.click(".login-screen button[type=submit]")
        page.wait_for_selector("text=O2D Portal")
        page.goto(base_url.rstrip("/") + "/sales/")   # the old page; the new one: test_shop_entry_ui.py
        page.click("#overview_filterToggle", timeout=10000)          # the reports card lives inside the closed "Filters & reports" panel
        page.wait_for_selector("#overview_reportsCard", state="visible", timeout=10000)
        assert page.locator("#overview_reportsCard .ov-btn", has_text="pending orders").count() == 0   # no more button wall
        expect(page.locator("#rep_pickBtn")).to_be_hidden()          # the card starts closed
        page.click("#overview_reportsCard > h2")                     # click its heading to open it
        page.click("#rep_pickBtn")
        for kind in ("godown-pending", "receiving-pending", "shop-received-cash"):
            page.check(f'#rep_picker input[data-report="{kind}"]')
        expect(page.locator("#rep_downloadBtn")).to_have_text("⬇ Download 3 reports")
        with page.expect_download(timeout=20000) as first:
            page.click("#rep_downloadBtn")
        assert first.value.suggested_filename.endswith(".pdf")
        expect(page.locator("#rep_msg")).to_have_text("Downloaded 3 reports.", timeout=20000)
        # the cartage and "not cash" reports are no longer offered in the picker
        page.click("#rep_pickBtn")
        for kind in ("cartage-detail", "cartage-by-employee", "godown-received-other", "shop-received-other"):   # (the "not cash" reports are gone for good)
            assert page.locator(f'#rep_picker input[data-report="{kind}"]').count() == 0
        browser.close()
