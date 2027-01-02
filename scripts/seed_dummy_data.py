"""Fill every module of a LOCAL database with four months of made-up business, up to today. Nothing here is real.

    python scripts/seed_dummy_data.py --db-url postgresql://postgres:@127.0.0.1:PORT/vt_dev
    python scripts/seed_dummy_data.py --db-url ... --remove      # takes out exactly what this script added

What it adds:
about 900 orders in every stage, the payments they brought in, other payments and expenses, purchases for both
sites, VT Decor clients with payments and costs, tasks, extra work, checklists, and attendance with advances.
It only ever ADDS rows.
They belong to import batches called "Dummy data", or to people and names that start with "Dummy",
which is how --remove finds them. It refuses any database that is not on this machine.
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
from psycopg2.extras import Json, execute_values

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import auth  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
PASSWORD = "Demo-Pass-123"  # local only
BATCH = "Dummy data"
DAYS = 120
STAFF = ("Asha", "Bharat", "Charu", "Dinesh", "Esha", "Farhan")
AREAS = {
    "Rohini": 24,
    "Pitampura": 20,
    "Karol Bagh": 13,
    "Shalimar Bagh": 11,
    "Dwarka": 9,
    "Janakpuri": 8,
    "Laxmi Nagar": 6,
    "Punjabi Bagh": 5,
    "Model Town": 4,
}
CHANNELS = {"Call": 52, "Walk-in": 27, "Online": 13, "Company": 8}
TASKS = (
    "Call dealers about old dues",
    "Update the rate list",
    "Arrange display boards",
    "File the delivery challans",
    "Check damaged stock",
    "Follow up on wallpaper samples",
    "Match the bank statement",
    "Collect the signed bills",
)


def dkey(d: date) -> int:
    return int(d.strftime("%Y%m%d"))


def pick(rnd: random.Random, weighted: dict):
    return rnd.choices(list(weighted), weights=list(weighted.values()))[0]


class Seeder:
    def __init__(self, cur, today: date):
        self.cur, self.today, self.rnd = cur, today, random.Random(2027)
        self.start = today - timedelta(days=DAYS - 1)
        self.open_days = [d for d in (self.start + timedelta(days=i) for i in range(DAYS)) if d.weekday() != 0]

    # -------------------------------------------------------------- helpers
    def one(self, sql: str, *args):
        self.cur.execute(sql, args or None)
        row = self.cur.fetchone()
        return row[0] if row else None

    def keys(self, table: str, key: str, name: str, where: str = "TRUE") -> dict:
        self.cur.execute(f"SELECT {name}, {key} FROM {table} WHERE {where} ORDER BY {key}")
        return dict(self.cur.fetchall())

    def add(self, table: str, row: dict, key: str | None = None):
        back = f" RETURNING {key}" if key else ""
        self.cur.execute(
            f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))}){back}", list(row.values())
        )
        return self.cur.fetchone()[0] if key else None

    def add_many(self, table: str, rows: list[dict]):
        if rows:
            execute_values(
                self.cur,
                f"INSERT INTO {table} ({', '.join(rows[0])}) VALUES %s",
                [list(r.values()) for r in rows],
                page_size=500,
            )

    def batch(self, entity: str) -> int:
        row = {"entity": entity, "filename": BATCH, "row_count": 0, "created_by_user_key": self.users["admin"]}
        return self.add("import_batch", row, "batch_id")

    def at(self, d: date, first: int = 9, last: int = 18) -> datetime:
        return datetime.combine(d, time(self.rnd.randint(first, last), self.rnd.randint(0, 59)), tzinfo=IST)

    # -------------------------------------------------------------- people and days
    def basics(self):
        for i in range(-2, DAYS + 30):
            d = self.start + timedelta(days=i)
            self.cur.execute(
                "INSERT INTO dim_date (date_key, full_date, day, month, year, day_of_week, is_monday_holiday) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (dkey(d), d, d.day, d.month, d.year, d.strftime("%A"), d.weekday() == 0),
            )
        admin = self.one("SELECT user_key FROM dim_user WHERE role = 'admin' ORDER BY user_key LIMIT 1")
        if admin is None:
            raise SystemExit("This database has no admin yet. Start the app once with scripts/run_local.py first.")
        self.users = {"admin": admin}
        hashed = auth.hash_password(PASSWORD)
        for name in STAFF:
            row = {
                "username": f"dummy_{name.lower()}",
                "password_hash": hashed,
                "role": "staff",
                "display_name": f"Dummy {name}",
                "must_change_password": False,
            }
            self.users[name] = self.add("dim_user", row, "user_key")

    # -------------------------------------------------------------- orders and the money they bring
    def orders(self) -> int:
        rnd, lists = self.rnd, {}
        for field, table, key, name in (
            ("channel", "dim_order_channel", "channel_key", "channel_name"),
            ("kind", "dim_submission_type", "submission_type_key", "type_name"),
            ("how", "dim_delivery_status", "status_key", "status_name"),
            ("paid", "dim_payment_status", "payment_status_key", "status_name"),
        ):
            lists[field] = self.keys(table, key, name)
        for field, name in (
            *(("channel", c) for c in CHANNELS),
            *(("kind", x) for x in ("Challan", "Invoice")),
            *(("how", x) for x in ("Shop", "Delivered")),
            *(("paid", x) for x in ("Paid", "Part Paid", "Pending")),
        ):
            if name not in lists[field]:
                table, key, col = {
                    "channel": ("dim_order_channel", "channel_key", "channel_name"),
                    "kind": ("dim_submission_type", "submission_type_key", "type_name"),
                    "how": ("dim_delivery_status", "status_key", "status_name"),
                    "paid": ("dim_payment_status", "payment_status_key", "status_name"),
                }[field]
                lists[field][name] = self.add(table, {col: name}, key)
        people = {}
        for role, names in (
            ("ready_by", ("Dummy Mohan", "Dummy Salim", "Dummy Tarun")),
            ("colour_making", ("Dummy Ganesh", "Dummy Hari")),
            ("delivery", ("Dummy Ajay", "Dummy Babu", "Dummy Chand", "Dummy Dev", "Dummy Feroz")),
        ):
            people[role] = [
                self.add(
                    "dim_person", {"full_name": n, "person_role": role, "phone_number": "9800000000"}, "person_key"
                )
                for n in names
            ]
        pace = dict(zip(people["delivery"], (0.7, 0.9, 1.0, 1.4, 2.1), strict=True))  # some are quicker than others
        mode = self.keys("dim_payment_mode", "mode_key", "mode_name")
        types = self.keys("dim_txn_type", "txn_type_key", "type_name")
        company = self.keys("dim_company", "company_key", "company_name")
        batch, money_batch = self.batch("orders"), self.batch("payments")
        sl, bill = self.one("SELECT COALESCE(max(sl_no), 0) FROM fact_orders"), 70000
        now = datetime.now(IST)
        made = 0
        for i, d in enumerate(self.open_days):
            busy = (
                6 + 3.5 * i / len(self.open_days) + (3 if d.weekday() in (5, 6) else 0)
            )  # growing; weekends are busier
            for _ in range(max(1, round(rnd.gauss(busy, 1.8)))):
                created = self.at(d)
                if created > now:
                    continue
                made, sl, bill = made + 1, sl + 1, bill + 1
                age = (self.today - d).days
                row = {
                    "sl_no": sl,
                    "dc_inv_no": str(bill),
                    "order_received_date_key": dkey(d),
                    "order_via_key": lists["channel"][pick(rnd, CHANNELS)],
                    "submission_type_key": lists["kind"][pick(rnd, {"Challan": 70, "Invoice": 30})],
                    "created_by_user_key": self.users["admin"],
                    "shipping_location": pick(rnd, AREAS),
                    "detailed_remarks": "Dummy order",
                    "timestamp_created": created,
                    "import_batch_id": batch,
                }
                order_key, amount = self._one_order(row, lists, people, pace, age, now)
                if amount:
                    self._order_money(order_key, row, amount, d, age, mode, types, company, money_batch)
        return made

    def _one_order(self, row, lists, people, pace, age, now):
        """One order, as far along as its age suggests. Gives its key, and its amount in rupees when it is closed."""
        rnd, created, amount = self.rnd, row["timestamp_created"], 0
        if rnd.random() < 0.045:
            row |= {"is_cancelled": True}
        elif not (rnd.random() < (0.75 if age == 0 else 0.3 if age <= 2 else 0.05 if age <= 9 else 0.004)):
            who = rnd.choice(people["delivery"])
            row |= {
                "delivery_status_key": lists["how"][pick(rnd, {"Delivered": 68, "Shop": 32})],
                "ready_by_person_key": rnd.choice(people["ready_by"]),
                "colour_making_person_key": rnd.choice(people["colour_making"]),
                "last_updated_at": min(now, created + timedelta(hours=1)),
            }
            delivered = created + timedelta(hours=rnd.lognormvariate(2.0, 0.95) * pace[who])
            if delivered < now and rnd.random() > (0.25 if age <= 3 else 0.006):
                row |= {
                    "material_delivery_datetime": delivered,
                    "delivered_by_person_key": who,
                    "cartage": rnd.choice((0, 0, 60, 100, 150, 250)),
                    "last_updated_at": delivered,
                }
                if rnd.random() > (0.55 if age <= 4 else 0.02):
                    amount = round(rnd.lognormvariate(8.3, 0.75) / 10) * 10
                    row |= {
                        "date_of_receiving_key": dkey(min(self.today, delivered.date())),
                        "payment_status_key": lists["paid"][pick(rnd, {"Paid": 78, "Part Paid": 12, "Pending": 10})],
                        "amount_received": amount * 100,  # kept as typed, shown divided by 100
                        "archived_at": now if age >= 8 else None,
                    }
        return self.add("fact_orders", row, "order_key"), amount

    def _order_money(self, order_key, row, amount, d, age, mode, types, company, batch):
        """The payment an order brought: most are in Payments, the newest still wait to be merged or approved."""
        rnd = self.rnd
        cash = rnd.random() < 0.55
        push = {
            "order_key": order_key,
            "kind": "sales",
            "cash_amount": amount if cash else 0,
            "bank_amount": 0 if cash else amount,
            "order_amount": amount,
        }
        if age > 3 or rnd.random() < 0.4:
            waiting = age <= 2
            txn = self.add(
                "fact_payment_txn",
                self.txn(d, types["Sales"], company["VT"], mode["Cash" if cash else "UPI"], amount, batch, waiting)
                | {"account_name": row["shipping_location"], "invoice_no": row["dc_inv_no"]},
                "txn_key",
            )
            push |= {
                "status": "merged",
                "merged_at": datetime.now(IST),
                "merged_kind": "sales",
                "merged_cash": push["cash_amount"],
                "merged_bank": push["bank_amount"],
                "txn_date": d,
                "company_key": company["VT"],
                ("cash_txn_key" if cash else "bank_txn_key"): txn,
            }
        self.add("payment_push", push)

    def txn(self, d, type_key, company_key, mode_key, amount, batch, waiting=False) -> dict:
        admin = self.users["admin"]
        return {
            "txn_date_key": dkey(d),
            "txn_type_key": type_key,
            "company_key": company_key,
            "party_key": self.rnd.choice(self.parties),
            "mode_key": mode_key,
            "amount": amount,
            "remarks": "Dummy entry",
            "status": "Pending" if waiting else "Approved",
            "is_backdated": False,
            "created_by_user_key": admin,
            "approved_by_user_key": None if waiting else admin,
            "approved_at": None if waiting else self.at(d),
            "import_batch_id": batch,
        }

    # -------------------------------------------------------------- Payments, regular expenses
    def add_parties(self):
        batch = self.batch("parties")
        names = (
            "Gupta Hardware",
            "Sharma Paints",
            "Bansal Interiors",
            "City Builders",
            "Verma Traders",
            "Om Decorators",
        )
        row = {"party_kind": "payment", "review_status": "approved", "import_batch_id": batch}
        self.parties = [self.add("dim_party", {"party_name": f"Dummy {n}", **row}, "party_key") for n in names]

    def payments(self) -> int:
        rnd, batch = self.rnd, self.batch("payments")
        mode = self.keys("dim_payment_mode", "mode_key", "mode_name")
        types = self.keys("dim_txn_type", "txn_type_key", "type_name")
        company = [k for n, k in self.keys("dim_company", "company_key", "company_name").items() if "Personal" not in n]
        rows = []
        for d in self.open_days:
            age = (self.today - d).days
            for name, chance, low, high in (
                ("Sales Cash", 0.9, 6, 30),
                ("Payment Received", 0.8, 10, 60),
                ("Payment Received", 0.6, 30, 120),
                ("Payment Paid", 0.85, 20, 140),
                ("Expense", 0.7, 1, 9),
                ("Cash Deposit", 0.2, 10, 40),
            ):
                if rnd.random() > chance:
                    continue
                how = "Bank" if name == "Cash Deposit" else "Cash" if name == "Sales Cash" else ""
                bank = 50 if name == "Payment Received" else 20
                how = how or pick(rnd, {"Cash": 90 - bank, "Bank": bank, "UPI": 10})
                amount = rnd.randint(low * 10, high * 10) * 100
                waiting = age <= 2 and rnd.random() < 0.5
                rows.append(self.txn(d, types[name], rnd.choice(company), mode[how], amount, batch, waiting))
        self.add_many("fact_payment_txn", rows)
        account = self.one("SELECT account_key FROM dim_expense_account ORDER BY account_key LIMIT 1")
        kinds = list(self.keys("dim_expense_category", "category_key", "category_name").values())
        small = []
        for i, d in enumerate(self.open_days if account and kinds else []):
            base = {
                "account_key": account,
                "entry_date_key": dkey(d),
                "created_by_user_key": self.users["admin"],
                "spent_by_user_key": self.users[rnd.choice(STAFF)],
            }
            if i % 24 == 0:
                top_up = {"kind": "Topup", "amount": 20000, "category_key": None, "description": "Dummy top-up"}
                small.append(base | top_up)
            if rnd.random() < 0.7:
                spent = {"kind": "Expense", "amount": rnd.randint(4, 60) * 20, "category_key": rnd.choice(kinds)}
                small.append(base | spent | {"description": "Dummy expense"})
        self.add_many("fact_expense_entry", small)
        return len(rows) + len(small)

    # -------------------------------------------------------------- Purchase Report
    def purchases(self) -> int:
        rnd, batch, vendor_batch = self.rnd, self.batch("purchases"), self.batch("vendors")
        row = {"party_kind": "vendor", "review_status": "approved", "import_batch_id": vendor_batch}
        names = (
            "Asian Colour Depot",
            "Delhi Wallpaper House",
            "Texture World",
            "Royal Paint Agencies",
            "Brush & Roller Co",
        )
        names += ("Metro Primers", "Star Hardware", "Classic Adhesives")
        vendors = [self.add("dim_party", {"party_name": f"Dummy {n}", **row}, "party_key") for n in names]
        sites = list(self.keys("dim_purchase_site", "site_key", "site_name").values())
        rows = []
        for d in self.open_days:
            for _ in range(rnd.choice((0, 1, 1, 2, 3))):
                whole = rnd.random() > ((self.today - d).days < 15) * 0.3 + 0.02
                rows.append(
                    {
                        "site_key": sites[0] if rnd.random() < 0.7 else sites[-1],
                        "vendor_party_key": rnd.choices(vendors, weights=(30, 20, 14, 12, 9, 7, 5, 3))[0],
                        "material_received_date_key": dkey(d),
                        "invoice_date_key": dkey(d) if whole else None,
                        "invoice_no": f"DV-{rnd.randint(1000, 9999)}" if whole else None,
                        "invoice_amount": round(rnd.lognormvariate(9.7, 0.6) / 10) * 10 if whole else None,
                        "remarks": "Dummy purchase",
                        "created_by_user_key": self.users["admin"],
                        "created_at": self.at(d),
                        "import_batch_id": batch,
                    }
                )
        self.add_many("fact_purchase_entry", rows)
        return len(rows)

    # -------------------------------------------------------------- VT Decor
    def decor(self) -> int:
        rnd = self.rnd
        batch = {k: self.batch(f"decor_{k}") for k in ("clients", "items", "quotations")}
        products = list(self.keys("dim_decor_product_type", "type_key", "type_name").items())
        kinds = list(self.keys("dim_decor_expense_type", "expense_type_name", "expense_type_name")) or ["Materials"]
        mode = self.keys("dim_payment_mode", "mode_key", "mode_name")
        types = self.keys("dim_txn_type", "txn_type_key", "type_name")
        company = self.keys("dim_company", "company_key", "company_name")
        names = ("Arora Residence", "Bhatia Villa", "Chawla Office", "Dua Showroom", "Elite Clinic", "Fateh Farmhouse")
        names += ("Green Park Flat", "Hotel Sunrise", "Iyer Apartment", "Jain Duplex", "Khanna Studio", "Lotus Cafe")
        for i, name in enumerate(names):
            began = self.start + timedelta(days=i * 9)
            product, product_key = products[i % len(products)]
            worth, finished = rnd.randint(8, 45) * 10000, i < 4
            client = self.add(
                "dim_decor_client",
                {
                    "client_name": f"Dummy {name}",
                    "mobile": f"98110000{i:02d}",
                    "address": f"{pick(rnd, AREAS)}, Delhi",
                    "product": product,
                    "contract_amount": worth,
                    "start_date": began,
                    "status": "Completed" if finished else "Active",
                    "assigned_to": "owner",
                    "added_by": "owner",
                    "product_type_key": product_key,
                    "import_batch_id": batch["clients"],
                },
                "client_key",
            )
            self.cur.execute(
                "SELECT stage_key FROM dim_decor_stage WHERE product_type_key = %s ORDER BY stage_name", (product_key,)
            )
            stages = [r[0] for r in self.cur.fetchall()]
            item = {"client_key": client, "item_index": 1, "product": f"{product} work", "amount": worth}
            self.add("fact_decor_item", item | {"item_date": began, "import_batch_id": batch["items"]})
            shares = (0.4, 0.3, 0.2, 0.1) if finished else (0.4, 0.3, 0.2)[: rnd.randint(1, 3)]
            for n, share in enumerate(shares):
                paid_on = min(self.today, began + timedelta(days=3 + 11 * n + rnd.randint(0, 5)))
                cash = rnd.random() < 0.4
                got = {
                    "client_key": client,
                    "stage_key": stages[min(n, len(stages) - 1)],
                    "amount": round(worth * share),
                    "mode_key": mode["Cash" if cash else "Bank"],
                    "pay_date": paid_on,
                    "remarks": "Dummy payment",
                    "created_by_user_key": self.users["admin"],
                }  # no batch: imported rows count as history and would not be listed for Payments
                key = self.add("fact_decor_payment", got, "payment_key")
                self._decor_money("decor_payment_key", key, got, paid_on, cash, types["Payment Received"], company)
                spent_on = min(self.today, paid_on + timedelta(days=rnd.randint(1, 6)))
                spent = {
                    "client_key": client,
                    "expense_type": rnd.choice(kinds),
                    "amount": round(worth * share * rnd.uniform(0.45, 0.75)),
                    "exp_date": spent_on,
                    "notes": "Dummy cost",
                    "created_by_user_key": self.users["admin"],
                }
                key = self.add("fact_decor_expense", spent, "expense_key")
                self._decor_money("decor_expense_key", key, spent, spent_on, True, types["Payment Paid"], company)
        last = self.one(
            r"SELECT COALESCE(max(substring(performa_no from '^VT-(\d+)$')::int), 0) FROM fact_decor_quotation"
        )
        for i in range(8):
            lines = [{"desc": "Wallpaper supply and fixing", "qty": 8 + i, "rate": 1650}]
            lines.append({"desc": "Primer coat", "qty": 20 + i, "rate": 85})
            net = sum(x["qty"] * x["rate"] for x in lines)
            row = {"performa_no": f"VT-{last + i + 1}", "created_by": "owner", "client_name": f"Dummy Enquiry {i + 1}"}
            row |= {"mobile": "9811099999", "address": "Delhi", "quote_date": self.today - timedelta(days=i * 6)}
            row |= {"subtotal": net, "cgst_pct": 9, "sgst_pct": 9, "grand_total": round(net * 1.18, 2)}
            row |= {"items": Json(lines), "status": "Lead", "import_batch_id": batch["quotations"]}
            self.add("fact_decor_quotation", row)
        return len(names)

    def _decor_money(self, column, key, entry, d, cash, type_key, company):
        """The database lists a VT Decor entry for Payments by itself; anything older than a week is already merged."""
        if (self.today - d).days < 7:
            return
        mode = "mode_key" if "mode_key" in entry else None
        cash_mode = self.one("SELECT mode_key FROM dim_payment_mode WHERE is_cash ORDER BY mode_key LIMIT 1")
        batch = self.one("SELECT max(batch_id) FROM import_batch WHERE filename = %s AND entity = 'payments'", BATCH)
        txn = self.txn(d, type_key, company["VT"], entry[mode] if mode else cash_mode, entry["amount"], batch)
        txn_key = self.add("fact_payment_txn", txn, "txn_key")
        side = "cash" if cash else "bank"
        self.cur.execute(
            f"UPDATE payment_push SET status = 'merged', merged_at = now(), merged_kind = kind, merged_cash = %s, "
            f"merged_bank = %s, {side}_txn_key = %s WHERE {column} = %s",
            (entry["amount"] if cash else 0, 0 if cash else entry["amount"], txn_key, key),
        )

    # -------------------------------------------------------------- Delegation and checklists
    def tasks(self) -> int:
        rnd, batch = self.rnd, self.batch("tasks")
        good = dict(zip(STAFF, (0.95, 0.85, 0.8, 0.7, 0.6, 0.45), strict=True))
        rows = []
        for d in self.open_days:
            for name in STAFF:
                if rnd.random() > 0.22:
                    continue
                due = d + timedelta(days=rnd.randint(1, 5))
                on_time = rnd.random() < good[name]
                done = due - timedelta(days=rnd.randint(0, 1)) if on_time else due + timedelta(days=rnd.randint(1, 4))
                finished = done <= self.today and rnd.random() > 0.05
                new = (self.today - done).days < 4
                rows.append(
                    {
                        "staff_user_key": self.users[name],
                        "assigned_by_user_key": self.users["admin"],
                        "description": f"Dummy: {rnd.choice(TASKS)}",
                        "assigned_date_key": dkey(d),
                        "due_date_key": dkey(due),
                        "status": "Pending" if not finished else "Completed By Staff" if new else "Approved",
                        "completed_date_key": dkey(done) if finished else None,
                        "score": (10 if on_time else -5) if finished else None,
                        "created_at": self.at(d),
                        "import_batch_id": batch,
                    }
                )
        self.add_many("fact_task", rows)
        extra = []
        for d in self.open_days[::6]:
            agreed = (self.today - d).days > 5
            extra.append(
                {
                    "user_key": self.users[rnd.choice(STAFF)],
                    "work_date_key": dkey(d),
                    "description": "Dummy: stayed late for stock counting",
                    "hours": rnd.randint(1, 3),
                    "status": "Approved" if agreed else "Pending",
                    "points": 5 if agreed else None,
                }
            )
        self.add_many("fact_extra_work", extra)
        category = self.one("SELECT category_key FROM dim_checklist_category ORDER BY category_key LIMIT 1")
        for name, title in zip(
            STAFF, ("Open the shop", "Count the cash", "Clean the display", "Lock up"), strict=False
        ):
            check = self.add(
                "dim_checklist",
                {
                    "title": f"Dummy: {title}",
                    "category_key": category,
                    "assignee_user_key": self.users[name],
                    "frequency": "Daily",
                    "start_date_key": dkey(self.today - timedelta(days=30)),
                    "is_active": True,
                    "created_by_user_key": self.users["admin"],
                },
                "checklist_key",
            )
            ticks = []
            for d in self.open_days[-26:]:
                status = "Pending" if d == self.today else pick(rnd, {"Done": 88, "Not Done": 12})
                marked = None if status == "Pending" else self.at(d)
                row = {"checklist_key": check, "due_date_key": dkey(d), "assignee_user_key": self.users[name]}
                ticks.append(row | {"status": status, "marked_at": marked})
            self.add_many("fact_checklist_occurrence", ticks)
        return len(rows)

    # -------------------------------------------------------------- Attendance
    def attendance(self) -> int:
        rnd, batch, people_batch = self.rnd, self.batch("att_attendance"), self.batch("att_employees")
        place = list(self.keys("dim_att_location", "location_key", "location_name").values()) or [None]
        rows, advances = [], []
        advance_batch = self.batch("att_advances")
        now = datetime.now(IST)
        for i, name in enumerate((*STAFF, "Gopal", "Heena", "Irfan", "Jyoti", "Kishan", "Lata")):
            who = self.add(
                "dim_att_employee",
                {
                    "employee_name": f"Dummy {name}",
                    "role_title": ("Sales", "Billing", "Godown", "Delivery")[i % 4],
                    "is_active": True,
                    "skip_whatsapp": True,
                    "monthly_salary": 14000 + 1500 * i,
                    "import_batch_id": people_batch,
                },
                "employee_key",
            )
            for d in self.open_days:
                if rnd.random() < 0.05:
                    continue  # away
                late = rnd.random() < 0.06 + 0.02 * i
                came = time(10, rnd.randint(35, 59)) if late else time(rnd.choice((9, 10)), rnd.randint(0, 25))
                if d == self.today and came > now.time():
                    continue
                left = None if d == self.today else time(rnd.choice((18, 19)), rnd.randint(0, 59))
                worked = (left.hour - came.hour) * 60 + left.minute - came.minute if left else None
                rows.append(
                    {
                        "employee_key": who,
                        "work_date": d,
                        "check_in_time": came,
                        "location_key": place[i % len(place)],
                        "check_out_time": left,
                        "checkout_source": "Self" if left else None,
                        "hours_worked_min": worked,
                        "final_status": ("Late" if late else "Present") if left else "Incomplete",
                        "wa_status": "Skipped (No WA)",
                        "import_batch_id": batch,
                    }
                )
            if i % 3 == 0:
                given = {"employee_key": who, "advance_date": self.today - timedelta(days=12 + i), "amount": 2000}
                given |= {"note": "Dummy advance", "added_by_user_key": self.users["admin"]}
                advances.append(given | {"import_batch_id": advance_batch})
        self.add_many("fact_attendance", rows)
        self.add_many("fact_att_advance", advances)
        return len(rows)


def seed(cur, today: date | None = None) -> dict:
    cur.execute("SELECT 1 FROM import_batch WHERE filename = %s LIMIT 1", (BATCH,))
    if cur.fetchone():
        raise SystemExit("The dummy data is already there. Run with --remove first to start again.")
    s = Seeder(cur, today or datetime.now(IST).date())
    s.basics()
    s.add_parties()
    return {
        "orders": s.orders(),
        "payments": s.payments(),
        "purchases": s.purchases(),
        "VT Decor clients": s.decor(),
        "tasks": s.tasks(),
        "attendance days": s.attendance(),
    }


def remove(cur) -> int:
    """Take out what seed() added, and nothing else. All or nothing: an error leaves everything as it was."""
    cur.execute("SELECT batch_id FROM import_batch WHERE filename = %s", (BATCH,))
    ids = [r[0] for r in cur.fetchall()]
    gone = 0
    mine = "import_batch_id = ANY(%(ids)s)"
    staff = r"(SELECT user_key FROM dim_user WHERE username LIKE 'dummy\_%%')"
    sites = f"(SELECT client_key FROM dim_decor_client WHERE {mine})"
    lists = f"(SELECT checklist_key FROM dim_checklist WHERE title LIKE 'Dummy:%%' AND assignee_user_key IN {staff})"
    for what in (
        f"payment_push WHERE order_key IN (SELECT order_key FROM fact_orders WHERE {mine})",
        f"payment_push WHERE decor_payment_key IN "
        f"(SELECT payment_key FROM fact_decor_payment WHERE client_key IN {sites})",
        f"payment_push WHERE decor_expense_key IN "
        f"(SELECT expense_key FROM fact_decor_expense WHERE client_key IN {sites})",
        f"fact_decor_payment WHERE client_key IN {sites}",
        f"fact_decor_expense WHERE client_key IN {sites}",
        *(
            f"{t} WHERE {mine}"
            for t in (
                "fact_payment_txn",
                "fact_orders",
                "fact_purchase_entry",
                "fact_decor_item",
                "fact_decor_quotation",
                "dim_decor_client",
                "fact_task",
                "fact_attendance",
                "fact_att_advance",
                "dim_att_employee",
                "dim_party",
            )
        ),
        "fact_expense_entry WHERE description IN ('Dummy expense', 'Dummy top-up') AND spent_by_user_key IN " + staff,
        f"fact_checklist_occurrence WHERE checklist_key IN {lists}",
        f"dim_checklist WHERE checklist_key IN {lists}",
        f"fact_extra_work WHERE user_key IN {staff}",
        "dim_person WHERE full_name LIKE 'Dummy %%'",
        r"dim_user WHERE username LIKE 'dummy\_%%'",
        "import_batch WHERE batch_id = ANY(%(ids)s)",
    ):
        cur.execute("DELETE FROM " + what, {"ids": ids})
        gone += cur.rowcount
    return gone


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db-url", default=os.environ.get("DATABASE_URL"))
    ap.add_argument("--remove", action="store_true", help="remove everything this script added")
    a = ap.parse_args()
    if not a.db_url:
        sys.exit("No database: pass --db-url, or set DATABASE_URL.")
    if urlparse(a.db_url).hostname not in LOCAL_HOSTS:
        sys.exit("Refusing to run: the database is not on this machine.")
    conn = psycopg2.connect(a.db_url)
    with conn, conn.cursor() as cur:  # one transaction
        if a.remove:
            print(f"Removed {remove(cur)} dummy rows.")
        else:
            for name, n in seed(cur).items():
                print(f"{name:18} {n}")
    conn.close()


if __name__ == "__main__":
    main()
