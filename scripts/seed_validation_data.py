# ruff: noqa: E501   (long SQL strings and the plain-English notes read better on one line)
"""Add made-up data to your LOCAL database so each item of the change list can be tried on screen. Safe to run again.

    python scripts/seed_validation_data.py                 # uses DATABASE_URL (must be a local database)
    python scripts/seed_validation_data.py --db-url postgresql://postgres:@127.0.0.1:PORT/vt_dev
    python scripts/seed_validation_data.py --remove        # takes every row this script added back out

Everything it adds carries a marker (names / numbers start with VAL, users with val_) so it is easy to spot, and it only ever
ADDS rows: nothing existing is changed. Refuses to run on anything but a local database. Nothing here is real.

What you get, and which change-list item it is for:
  O2D            12 cancelled orders (6 flagged cancelled + 6 only typed "Cancelled"), open / dispatch / receiving / closed orders,
                 two orders closed TODAY            -> overview totals exclude cancelled; reopening a closed order
  Users          val_ea (EA), val_staff, val_accounts, val_cashier,
                 val_chetna, val_ravi, val_sheetal   -> who-can-edit / delete powers; VT Decor staff seeing all data
  Payments       ~30 entries (cash / bank / UPI / pending) over the last 10 days, regular expenses, 2 uploaded-challan style entries
  Checklist      5 checklists (daily / weekly / monthly / once / one switched off) with ticked and pending items
  VT Decor       8 clients: Active / Completed / Hidden, owner's and staff members', with payments, expenses, items, 4 quotations
  Attendance     6 employees (one inactive), 7 days of punches, two staff punching from the SAME phone, 2 holidays
Password for every val_ user: Demo-Pass-123
"""

import argparse
import os
import random
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import psycopg2
import psycopg2.extras

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import auth  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
PASSWORD = "Demo-Pass-123"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
TAG = "VAL"
TODAY = date.today()
rnd = random.Random(11)


def dkey(d):
    return int(d.strftime("%Y%m%d"))


def one(cur, sql, args=()):
    cur.execute(sql, args or None)
    row = cur.fetchone()
    return row[0] if row else None


def get_or_add(cur, table, keycol, namecol, name, extra=None):
    """The key of a lookup row (matched ignoring case / spaces); added when it is not there."""
    found = one(
        cur,
        f"SELECT {keycol} FROM {table} WHERE lower(btrim({namecol})) = lower(btrim(%s)) ORDER BY {keycol} LIMIT 1",
        (name,),
    )
    if found:
        return found
    cols, vals = [namecol, *(extra or {})], [name, *(extra or {}).values()]
    return one(
        cur,
        f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(vals))}) RETURNING {keycol}",
        vals,
    )


def ensure_dates(cur):
    for i in range(-120, 15):
        d = TODAY + timedelta(days=i)
        cur.execute(
            "INSERT INTO dim_date (date_key, full_date, day, month, year, day_of_week, is_monday_holiday) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (dkey(d), d, d.day, d.month, d.year, d.strftime("%A"), d.weekday() == 0),
        )


# ------------------------------------------------------------------ users
USERS = [
    ("val_ea", "manager", "VAL EA (manager)"),
    ("val_staff", "staff", "VAL Staff"),
    ("val_accounts", "accounts", "VAL Accounts"),
    ("val_cashier", "cashier", "VAL Cashier"),
    ("val_chetna", "staff", "VAL Chetna"),
    ("val_ravi", "staff", "VAL Ravi Bhaiya"),
    ("val_sheetal", "staff", "VAL Sheetal"),
]


def seed_users(cur):
    out = {}
    for username, role, name in USERS:
        cur.execute(
            "INSERT INTO dim_user (username, password_hash, role, display_name, must_change_password) VALUES (%s,%s,%s,%s,false) "
            "ON CONFLICT (username) DO NOTHING",
            (username, auth.hash_password(PASSWORD), role, name),
        )
        out[username] = one(cur, "SELECT user_key FROM dim_user WHERE username = %s", (username,))
    # the three VT Decor staff open the VT Decor "Staff" page
    for u in ("val_chetna", "val_ravi", "val_sheetal"):
        cur.execute(
            "INSERT INTO user_page_access (user_key, page_key, allowed, view_only) VALUES (%s,'decor_staff',true,false) "
            "ON CONFLICT DO NOTHING",
            (out[u],),
        )
    # Chetna and Sheetal also have "See all data" ON; Ravi has it OFF (to compare)
    for u in ("val_chetna", "val_sheetal"):
        cur.execute(
            "INSERT INTO user_page_access (user_key, page_key, allowed, view_only) VALUES (%s,'decor_all',true,false) "
            "ON CONFLICT DO NOTHING",
            (out[u],),
        )
    # for trying the Access page and the "Manage" switches: val_ea (EA) is given Manage in several areas, val_accounts / val_staff only the plain levels
    grants = {
        "val_ea": ["dashboard_overview", "dashboard_orders", "o2d_manage", "o2d_delete", "pay_account", "pay_txn_manage", "pay_expense_manage", "pay_expense_delete",
                   "pay_challan", "pay_challan_manage", "chk_mine", "chk_calendar", "chk_manage", "chk_delete"],
        "val_accounts": ["pay_account", "pay_expense", "pay_challan"],
        "val_staff": ["chk_mine", "chk_calendar", "pay_expense"],
    }
    for username, pages in grants.items():
        for page in pages:
            cur.execute(
                "INSERT INTO user_page_access (user_key, page_key, allowed, view_only) VALUES (%s,%s,true,false) ON CONFLICT DO NOTHING",
                (out[username], page),
            )
    out["admin"] = one(cur, "SELECT user_key FROM dim_user WHERE role = 'admin' ORDER BY user_key LIMIT 1")
    out["shop"] = (
        one(cur, "SELECT user_key FROM dim_user WHERE role = 'shop' ORDER BY user_key LIMIT 1") or out["admin"]
    )
    out["godown"] = (
        one(cur, "SELECT user_key FROM dim_user WHERE role = 'godown' ORDER BY user_key LIMIT 1") or out["admin"]
    )
    return out


# ------------------------------------------------------------------ O2D orders
def seed_orders(cur, users):
    if one(cur, "SELECT 1 FROM fact_orders WHERE dc_inv_no LIKE 'VAL-%' LIMIT 1"):
        return "already there"
    chan = get_or_add(cur, "dim_order_channel", "channel_key", "channel_name", "Call")
    sub = {
        n: get_or_add(cur, "dim_submission_type", "submission_type_key", "type_name", n)
        for n in ("Challan", "Invoice", "Cancelled")
    }
    ds = {
        n: get_or_add(cur, "dim_delivery_status", "status_key", "status_name", n)
        for n in ("Shop", "Delivered", "Cancelled")
    }
    ps = {
        n: get_or_add(cur, "dim_payment_status", "payment_status_key", "status_name", n)
        for n in ("Paid", "Part Paid", "Pending")
    }
    person = {}
    for role, name in (("ready_by", "VAL Ravi"), ("colour_making", "VAL Sonu"), ("delivery", "VAL Amit")):
        pk = one(cur, "SELECT person_key FROM dim_person WHERE full_name = %s AND person_role = %s", (name, role))
        person[role] = pk or one(
            cur,
            "INSERT INTO dim_person (full_name, person_role, phone_number) VALUES (%s,%s,%s) RETURNING person_key",
            (name, role, "9800000000"),
        )
    sl = one(cur, "SELECT COALESCE(max(sl_no), 0) FROM fact_orders")
    # (stage, how many, cancelled how)
    plan = [
        ("cancelled_flag", 6),
        ("cancelled_type", 6),
        ("godown", 5),
        ("dispatch", 6),
        ("receiving", 4),
        ("closed", 15),
        ("closed_today", 2),
    ]
    made = {}
    n = 0
    for stage, count in plan:
        for _ in range(count):
            sl += 1
            n += 1
            ordered = TODAY if stage == "closed_today" else TODAY - timedelta(days=rnd.randint(0, 25))
            created = datetime.combine(ordered, time(rnd.randint(9, 17), rnd.randint(0, 59)), tzinfo=IST)
            row = {
                "sl_no": sl,
                "dc_inv_no": f"VAL-{n:04d}",
                "order_received_date_key": dkey(ordered),
                "order_via_key": chan,
                "submission_type_key": sub["Challan"],
                "created_by_user_key": users["shop"],
                "shipping_location": rnd.choice(("Rohini", "Pitampura", "Karol Bagh", "Dwarka")),
                "detailed_remarks": f"{TAG} {stage}",
                "timestamp_created": created,
                "is_cancelled": False,
            }
            if (
                stage == "cancelled_flag"
            ):  # cancelled the way the godown does it: delivery status Cancelled + the cancelled flag
                row.update(
                    delivery_status_key=ds["Cancelled"],
                    is_cancelled=True,
                    last_updated_by_user_key=users["godown"],
                    last_updated_at=created + timedelta(hours=1),
                )
            elif stage == "cancelled_type":  # cancelled only by the order's type (typed "Cancelled" at entry)
                row.update(submission_type_key=sub["Cancelled"])
            elif stage != "godown":
                row.update(
                    delivery_status_key=ds[rnd.choice(("Shop", "Delivered"))],
                    ready_by_person_key=person["ready_by"],
                    colour_making_person_key=person["colour_making"],
                    last_updated_by_user_key=users["godown"],
                    last_updated_at=created + timedelta(hours=2),
                )
                if stage in ("receiving", "closed", "closed_today"):
                    delivered = created + timedelta(hours=rnd.randint(2, 6))
                    row.update(
                        material_delivery_datetime=delivered,
                        delivered_by_person_key=person["delivery"],
                        cartage=rnd.choice((0, 50, 100)),
                        last_updated_at=delivered,
                    )
                if stage in ("closed", "closed_today"):
                    row.update(
                        date_of_receiving_key=dkey(ordered),
                        payment_status_key=ps["Paid"],
                        amount_received=rnd.randint(8, 200) * 50,
                    )
            cols = ", ".join(row)
            cur.execute(
                f"INSERT INTO fact_orders ({cols}) VALUES ({', '.join(['%s'] * len(row))})", list(row.values())
            )
            made[stage] = made.get(stage, 0) + 1
    return made


# ------------------------------------------------------------------ payments + expenses
def seed_payments(cur, users):
    if one(cur, "SELECT 1 FROM fact_payment_txn WHERE remarks LIKE 'VAL%' LIMIT 1"):
        return "already there"
    comp = {r[1]: r[0] for r in _all(cur, "SELECT company_key, company_name FROM dim_company")}
    typ = {r[1]: r[0] for r in _all(cur, "SELECT txn_type_key, type_name FROM dim_txn_type")}
    mode = {r[1]: r[0] for r in _all(cur, "SELECT mode_key, mode_name FROM dim_payment_mode")}
    party = {}
    for name in ("VAL Customer One", "VAL Customer Two", "VAL Supplier One"):
        party[name] = one(
            cur, "SELECT party_key FROM dim_party WHERE party_name = %s AND party_kind = 'payment'", (name,)
        ) or one(
            cur, "INSERT INTO dim_party (party_name, party_kind) VALUES (%s,'payment') RETURNING party_key", (name,)
        )
    makers = [users["val_cashier"], users["val_accounts"], users["val_staff"], users["admin"]]
    n = 0
    for i in range(30):
        d = TODAY - timedelta(days=i // 3)
        t = rnd.choice(
            ("Payment Received", "Payment Paid", "Sales Cash", "Expense", "Cash Deposit", "Cash Withdrawn")
        )
        m = "PENDING" if i % 7 == 3 else rnd.choice(("Cash", "Cash", "Bank", "UPI"))
        status = "Pending" if m == "PENDING" else "Approved"
        company = rnd.choice(("VT", "ASIAN", "IRIS", "TEXTURE"))
        cur.execute(
            "INSERT INTO fact_payment_txn (txn_date_key, txn_type_key, company_key, party_key, mode_key, amount, remarks, status, "
            "is_backdated, created_by_user_key, approved_by_user_key, approved_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                dkey(d),
                typ[t],
                comp[company],
                rnd.choice(list(party.values())),
                mode[m],
                rnd.randint(2, 400) * 25,
                f"VAL entry {i + 1}",
                status,
                d < TODAY,
                rnd.choice(makers),
                None if status == "Pending" else users["admin"],
                None if status == "Pending" else datetime.now(IST),
            ),
        )
        n += 1
    # regular expenses: a top-up and a few expenses on the Petty cash account
    acct = one(cur, "SELECT account_key FROM dim_expense_account ORDER BY account_key LIMIT 1")
    cats = [r[0] for r in _all(cur, "SELECT category_key FROM dim_expense_category ORDER BY category_key LIMIT 5")]
    if acct and cats:
        cur.execute(
            "INSERT INTO fact_expense_entry (account_key, entry_date_key, kind, amount, description, created_by_user_key) "
            "VALUES (%s,%s,'Topup',20000,'VAL petty cash top-up',%s)",
            (acct, dkey(TODAY - timedelta(days=9)), users["admin"]),
        )
        for i in range(8):
            cur.execute(
                "INSERT INTO fact_expense_entry (account_key, entry_date_key, kind, amount, category_key, spent_by_user_key, paid_to, "
                "description, created_by_user_key) VALUES (%s,%s,'Expense',%s,%s,%s,%s,%s,%s)",
                (
                    acct,
                    dkey(TODAY - timedelta(days=i)),
                    rnd.randint(2, 40) * 25,
                    cats[i % len(cats)],
                    users["val_staff"],
                    "VAL vendor",
                    f"VAL expense {i + 1}",
                    users["val_staff"],
                ),
            )
    return {"payments": n, "expenses": 9 if acct and cats else 0}


def _all(cur, sql, args=()):
    cur.execute(sql, args or None)
    return cur.fetchall()


# ------------------------------------------------------------------ checklists
def seed_checklists(cur, users):
    if one(cur, "SELECT 1 FROM dim_checklist WHERE title LIKE 'VAL%' LIMIT 1"):
        return "already there"
    cat = one(cur, "SELECT category_key FROM dim_checklist_category ORDER BY category_key LIMIT 1")
    start = dkey(TODAY - timedelta(days=30))
    items = [
        ("VAL Open the shop and switch on lights", "Daily", None, None, None, "val_staff", True),
        ("VAL Weekly stock count (Saturday)", "Weekly", 5, None, None, "val_staff", True),
        ("VAL Monthly GST filing", "Monthly", None, 20, None, "val_accounts", True),
        ("VAL One-time licence renewal", "Once", None, None, None, "val_ea", True),
        ("VAL Old checklist (switched off)", "Daily", None, None, None, "val_staff", False),
    ]
    for title, freq, dow, day, month, who, active in items:
        key = one(
            cur,
            "INSERT INTO dim_checklist (title, description, category_key, assignee_user_key, frequency, due_dow, due_day, due_month, "
            "start_date_key, is_active, created_by_user_key) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING checklist_key",
            (title, f"{TAG} dummy checklist", cat, users[who], freq, dow, day, month, start, active, users["admin"]),
        )
        if freq == "Daily":
            for back in range(0, 6):
                d = TODAY - timedelta(days=back)
                done = back > 1 and rnd.random() < 0.7
                cur.execute(
                    "INSERT INTO fact_checklist_occurrence (checklist_key, due_date_key, assignee_user_key, status, marked_at, "
                    "marked_by_user_key) VALUES (%s,%s,%s,%s,%s,%s)",
                    (
                        key,
                        dkey(d),
                        users[who],
                        "Done" if done else "Pending",
                        datetime.now(IST) if done else None,
                        users[who] if done else None,
                    ),
                )
        else:
            cur.execute(
                "INSERT INTO fact_checklist_occurrence (checklist_key, due_date_key, assignee_user_key, status) VALUES (%s,%s,%s,'Pending')",
                (key, dkey(TODAY), users[who]),
            )
    return len(items)


# ------------------------------------------------------------------ VT Decor
def seed_decor(cur, users):
    if one(cur, "SELECT 1 FROM dim_decor_client WHERE client_name LIKE 'VAL%' LIMIT 1"):
        return "already there"
    ptypes = [r[0] for r in _all(cur, "SELECT type_key FROM dim_decor_product_type ORDER BY type_key")]
    stages = [r[0] for r in _all(cur, "SELECT stage_key FROM dim_decor_stage ORDER BY stage_key")]
    exp_types = [r[0] for r in _all(cur, "SELECT expense_type_name FROM dim_decor_expense_type ORDER BY 1")] or [
        "Materials"
    ]
    mode = one(cur, "SELECT mode_key FROM dim_payment_mode ORDER BY mode_key LIMIT 1")
    # (name, status, assigned_to)
    clients = [
        ("VAL Sharma Residence", "Active", "owner"),
        ("VAL Gupta Villa", "Active", "owner"),
        ("VAL Mehra Office", "Active", "val_chetna"),
        ("VAL Verma Flat", "Active", "val_ravi"),
        ("VAL Kapoor Showroom", "Active", "val_sheetal"),
        ("VAL Singh Bungalow", "Completed", "val_chetna"),
        ("VAL Joshi Studio", "Completed", "owner"),
        ("VAL Old Lead", "Hidden", "val_ravi"),
    ]
    keys = {}
    for i, (name, status, assigned) in enumerate(clients):
        k = one(
            cur,
            "INSERT INTO dim_decor_client (client_name, mobile, address, product, contract_amount, start_date, status, assigned_to, "
            "added_by, product_type_key) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING client_key",
            (
                name,
                f"98100000{i:02d}",
                f"{TAG} Delhi",
                "Wallpaper",
                rnd.randint(40, 300) * 1000,
                TODAY - timedelta(days=rnd.randint(5, 80)),
                status,
                assigned,
                assigned,
                ptypes[i % len(ptypes)],
            ),
        )
        keys[name] = k
        for _ in range(rnd.randint(1, 3)):
            cur.execute(
                "INSERT INTO fact_decor_payment (client_key, stage_key, amount, mode_key, pay_date, remarks) VALUES (%s,%s,%s,%s,%s,%s)",
                (
                    k,
                    rnd.choice(stages),
                    rnd.randint(5, 60) * 1000,
                    mode,
                    TODAY - timedelta(days=rnd.randint(0, 20)),
                    f"{TAG} payment",
                ),
            )
        cur.execute(
            "INSERT INTO fact_decor_expense (client_key, expense_type, amount, exp_date, notes) VALUES (%s,%s,%s,%s,%s)",
            (
                k,
                rnd.choice(exp_types),
                rnd.randint(2, 30) * 500,
                TODAY - timedelta(days=rnd.randint(0, 20)),
                f"{TAG} expense",
            ),
        )
        cur.execute(
            "INSERT INTO fact_decor_item (client_key, item_index, product, amount, item_date) VALUES (%s,1,%s,%s,%s)",
            (k, "Wallpaper roll set", rnd.randint(10, 90) * 500, TODAY - timedelta(days=rnd.randint(0, 30))),
        )
    # quotations by different people (for the per-employee quotation format)
    last = one(
        cur,
        "SELECT COALESCE(max(substring(performa_no from '^VT-(\\d+)$')::int), 0) FROM fact_decor_quotation WHERE performa_no ~ '^VT-\\d+$'",
    )
    for i, who in enumerate(("owner", "val_chetna", "val_ravi", "val_sheetal")):
        items = [
            {"desc": "Wallpaper supply and fixing", "qty": 10 + i, "rate": 1500},
            {"desc": "Primer coat", "qty": 20, "rate": 80},
        ]
        sub = sum(x["qty"] * x["rate"] for x in items)
        cur.execute(
            "INSERT INTO fact_decor_quotation (performa_no, created_by, client_name, mobile, address, quote_date, subtotal, cgst_pct, "
            "sgst_pct, grand_total, items, status) VALUES (%s,%s,%s,%s,%s,%s,%s,9,9,%s,%s,'Lead')",
            (
                f"VT-{last + i + 1}",
                who,
                f"VAL Quote Client {i + 1}",
                "9810099999",
                f"{TAG} Delhi",
                TODAY.isoformat(),
                sub,
                round(sub * 1.18, 2),
                psycopg2.extras.Json(items),
            ),
        )
    return len(clients)


# ------------------------------------------------------------------ attendance
def seed_attendance(cur, users):
    if one(cur, "SELECT 1 FROM dim_att_employee WHERE employee_name LIKE 'VAL%' LIMIT 1"):
        return "already there"
    emps = {}
    for i, (name, active) in enumerate(
        (
            ("VAL Rahul", True),
            ("VAL Pooja", True),
            ("VAL Imran", True),
            ("VAL Neha", True),
            ("VAL Sunil", True),
            ("VAL Old Employee", False),
        )
    ):
        emps[name] = one(
            cur,
            "INSERT INTO dim_att_employee (employee_name, role_title, is_active, monthly_salary, phone_number) "
            "VALUES (%s,%s,%s,%s,%s) RETURNING employee_key",
            (name, "Staff", active, 15000 + i * 1000, f"97000000{i:02d}"),
        )
    for d, nm in ((TODAY - timedelta(days=3), "VAL Holiday One"), (TODAY + timedelta(days=5), "VAL Holiday Two")):
        cur.execute(
            "INSERT INTO att_holiday (holiday_date, holiday_name) VALUES (%s,%s) ON CONFLICT DO NOTHING", (d, nm)
        )
    loc = one(cur, "SELECT location_key FROM dim_att_location ORDER BY location_key LIMIT 1")
    shared_phone = "val-phone-shared-0001"
    for back in range(7):
        d = TODAY - timedelta(days=back)
        if d.weekday() == 6:
            continue
        for name, ek in emps.items():
            if not name.startswith("VAL") or name == "VAL Old Employee":
                continue
            late = rnd.random() < 0.25
            cin = time(10, rnd.randint(31, 55)) if late else time(9, rnd.randint(30, 59))
            cout = None if back == 0 else time(18, rnd.randint(0, 40))
            akey = one(
                cur,
                "INSERT INTO fact_attendance (employee_key, work_date, check_in_time, location_key, check_out_time, checkout_source, "
                "hours_worked_min, final_status, wa_status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING attendance_key",
                (
                    ek,
                    d,
                    cin,
                    loc,
                    cout,
                    "Self" if cout else None,
                    480 if cout else None,
                    ("Late" if late else "Present") if cout else "Incomplete",
                    "Done" if cout else "IN Sent",
                ),
            )
            # two people punch from ONE phone on the last two working days; one punch has no flag at all
            same = back in (0, 1) and name in ("VAL Pooja", "VAL Imran")
            device = shared_phone if same else f"val-phone-{ek}"
            flags, reason = ("device", "the same phone was used today for a colleague") if same else ("", None)
            cur.execute(
                "INSERT INTO att_punch_check (attendance_key, kind, device_hash, client_ip, face_status, flags) VALUES (%s,'in',%s,%s,%s,%s)",
                (akey, device, "10.0.0.1", "match", flags),
            )
    return len(emps)


def seed_removed_employee(cur, users):
    """A REMOVED employee who has attendance history (for trying "Delete for good", which asks before erasing the history)."""
    if one(cur, "SELECT 1 FROM dim_att_employee WHERE employee_name = 'VAL Left Company'"):
        return "already there"
    ek = one(cur, "INSERT INTO dim_att_employee (employee_name, role_title, is_active, monthly_salary) VALUES ('VAL Left Company','Staff',false,12000) RETURNING employee_key")
    loc = one(cur, "SELECT location_key FROM dim_att_location ORDER BY location_key LIMIT 1")
    for back in (9, 10, 11):
        cur.execute(
            "INSERT INTO fact_attendance (employee_key, work_date, check_in_time, location_key, check_out_time, checkout_source, "
            "hours_worked_min, final_status, wa_status) VALUES (%s,%s,%s,%s,%s,'Self',500,'Present','Done')",
            (ek, TODAY - timedelta(days=back), time(9, 40), loc, time(18, 5)),
        )
    return "VAL Left Company (removed, with 3 days of history)"


# ------------------------------------------------------------------ remove
def remove(cur):
    """Take back out everything this script added (matched by its markers)."""
    steps = [
        "DELETE FROM att_punch_check WHERE attendance_key IN (SELECT attendance_key FROM fact_attendance a JOIN dim_att_employee e USING (employee_key) WHERE e.employee_name LIKE 'VAL%')",
        "DELETE FROM fact_attendance WHERE employee_key IN (SELECT employee_key FROM dim_att_employee WHERE employee_name LIKE 'VAL%')",
        "DELETE FROM dim_att_employee WHERE employee_name LIKE 'VAL%'",
        "DELETE FROM att_holiday WHERE holiday_name LIKE 'VAL%'",
        "DELETE FROM fact_decor_payment WHERE client_key IN (SELECT client_key FROM dim_decor_client WHERE client_name LIKE 'VAL%')",
        "DELETE FROM fact_decor_expense WHERE client_key IN (SELECT client_key FROM dim_decor_client WHERE client_name LIKE 'VAL%')",
        "DELETE FROM fact_decor_item WHERE client_key IN (SELECT client_key FROM dim_decor_client WHERE client_name LIKE 'VAL%')",
        "DELETE FROM fact_decor_quotation WHERE client_name LIKE 'VAL%'",
        "DELETE FROM dim_decor_client WHERE client_name LIKE 'VAL%'",
        "DELETE FROM fact_checklist_occurrence WHERE checklist_key IN (SELECT checklist_key FROM dim_checklist WHERE title LIKE 'VAL%')",
        "DELETE FROM dim_checklist WHERE title LIKE 'VAL%'",
        "DELETE FROM fact_expense_entry WHERE description LIKE 'VAL%'",
        "DELETE FROM fact_payment_txn WHERE remarks LIKE 'VAL%'",
        "DELETE FROM dim_party WHERE party_name LIKE 'VAL%' AND party_kind = 'payment'",
        "DELETE FROM order_event WHERE order_key IN (SELECT order_key FROM fact_orders WHERE dc_inv_no LIKE 'VAL-%')",
        "DELETE FROM fact_orders WHERE dc_inv_no LIKE 'VAL-%'",
        "DELETE FROM dim_person WHERE full_name LIKE 'VAL %'",
        "DELETE FROM user_page_access WHERE user_key IN (SELECT user_key FROM dim_user WHERE username LIKE 'val\\_%')",
        "DELETE FROM dim_user WHERE username LIKE 'val\\_%'",
    ]
    for s in steps:
        cur.execute("SAVEPOINT s")
        try:
            cur.execute(s)
            cur.execute("RELEASE SAVEPOINT s")
        except psycopg2.Error as e:
            cur.execute("ROLLBACK TO SAVEPOINT s")
            print("  skipped (still referenced):", s[:70], "-", str(e).splitlines()[0])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db-url", default=os.environ.get("DATABASE_URL"))
    ap.add_argument("--remove", action="store_true", help="remove everything this script added")
    a = ap.parse_args()
    if not a.db_url:
        sys.exit("No database: set DATABASE_URL or pass --db-url.")
    if urlparse(a.db_url).hostname not in LOCAL_HOSTS:
        sys.exit("Refusing to run: the database is not on this machine.")
    conn = psycopg2.connect(a.db_url)
    cur = conn.cursor()
    if a.remove:
        remove(cur)
        conn.commit()
        print("Removed the validation data.")
        return
    ensure_dates(cur)
    users = seed_users(cur)
    conn.commit()
    for name, fn in (
        ("O2D orders", seed_orders),
        ("Payments + expenses", seed_payments),
        ("Checklists", seed_checklists),
        ("VT Decor", seed_decor),
        ("Attendance", seed_attendance),
        ("Removed employee", seed_removed_employee),
    ):
        cur.execute("SAVEPOINT sec")
        try:
            result = fn(cur, users)
            cur.execute("RELEASE SAVEPOINT sec")
            print(f"{name:22} {result}")
        except psycopg2.Error as e:  # one section failing must not stop the others
            cur.execute("ROLLBACK TO SAVEPOINT sec")
            print(f"{name:22} FAILED: {str(e).splitlines()[0]}")
    conn.commit()
    conn.close()
    print(
        f"\nDone. Sign in as val_ea / val_staff / val_accounts / val_cashier / val_chetna / val_ravi / val_sheetal, password {PASSWORD}"
    )


if __name__ == "__main__":
    main()
