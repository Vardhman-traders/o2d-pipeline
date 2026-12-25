# ruff: noqa: E501
"""Test helper: made-up orders, payments, expenses, purchases and VT Decor clients of any age, finished or not."""
import uuid
from datetime import datetime, timedelta

from app import modcommon as mc
from tests import row_factory as rf


def day(ago):
    return mc.today_ist() - timedelta(days=ago)


def at(ago):
    d = day(ago)
    return datetime(d.year, d.month, d.day, 12, 0, tzinfo=mc.IST)


class World:
    def __init__(self, cur):
        self.cur = cur
        self.sl, self.recent_sl = 1000, 5000
        self.challan = self.pick("dim_submission_type", "submission_type_key", "type_name", "Test challan", {"bill_series": "challan"})
        self.invoice = self.pick("dim_submission_type", "submission_type_key", "type_name", "Test invoice", {"bill_series": "invoice"})
        self.delivered = self.pick("dim_delivery_status", "status_key", "status_name", "Delivered", {})
        self.paid_cash = self.pick("dim_payment_status", "payment_status_key", "status_name", "Cash", {"cashier_review": "yes", "payments_split": "cash"})
        self.company = self.key("dim_company", "company_key", "company_name", "VT")
        self.cash, self.bank = (self.key("dim_payment_mode", "mode_key", "mode_name", n) for n in ("Cash", "Bank"))
        self.types = {n: self.key("dim_txn_type", "txn_type_key", "type_name", n) for n in ("Sales", "Payment Received", "Payment Paid", "Expense")}
        self.product = self.pick("dim_decor_product_type", "type_key", "type_name", "Test product", {})

    def key(self, table, pk, name, value):
        self.cur.execute(f'SELECT {pk} AS k FROM {table} WHERE {name} = %s', (value,))
        r = self.cur.fetchone()
        return r["k"] if r else None

    def pick(self, table, pk, name, value, more):
        return self.key(table, pk, name, value) or rf.make_row(self.cur, table, {name: value, **more})[pk]

    def date(self, ago):
        d = day(ago)
        k = int(d.strftime("%Y%m%d"))
        self.cur.execute("SELECT 1 FROM dim_date WHERE date_key = %s", (k,))
        if not self.cur.fetchone():
            rf.make_row(self.cur, "dim_date", {"date_key": k, "full_date": d, "day": d.day, "month": d.month, "year": d.year, "day_of_week": d.strftime("%A")})
        return k

    def party(self, name=None):
        return rf.make_row(self.cur, "dim_party", {"party_name": name or "Party " + uuid.uuid4().hex[:12]})["party_key"]

    def file(self, module, record_key, ago):
        return rf.make_row(self.cur, "file_attachment", {"module": module, "record_key": record_key, "object_key": f"{module}/{uuid.uuid4().hex}.jpg", "uploaded_at": at(ago)})

    def txn(self, ago, amount=100, type="Payment Received", mode=None, **more):
        return rf.make_row(self.cur, "fact_payment_txn", {
            "txn_date_key": self.date(ago), "txn_type_key": self.types[type], "company_key": self.company, "party_key": more.pop("party_key", None) or self.party(),
            "mode_key": mode or self.cash, "amount": amount, "status": "Approved", "created_at": at(ago), "approved_at": at(ago), "updated_at": at(ago), **more})["txn_key"]

    def order(self, ago, bill=None, amount=10000, merged=True, photo=True, **more):
        """A delivered, paid, cashier-confirmed order, merged into Payments (entered 10000 = shown 100)."""
        if ago < 30:
            self.recent_sl += 1
        else:
            self.sl += 1
        sl = self.recent_sl if ago < 30 else self.sl
        o = rf.make_row(self.cur, "fact_orders", {
            "sl_no": sl, "dc_inv_no": str(bill or sl), "order_received_date_key": self.date(ago), "submission_type_key": self.challan,
            "delivery_status_key": self.delivered, "payment_status_key": self.paid_cash, "date_of_receiving_key": self.date(ago), "amount_received": amount,
            "shipping_location": "Dummy street " + uuid.uuid4().hex[:6], "timestamp_created": at(ago), "material_delivery_datetime": at(ago),
            "last_updated_at": at(ago), "cashier_confirmed_at": at(ago), **more})["order_key"]
        rf.make_row(self.cur, "order_event", {"order_key": o, "at": at(ago)})
        rf.make_row(self.cur, "order_reminder", {"order_key": o, "sent_at": at(ago)})
        if photo:
            a = rf.make_row(self.cur, "order_attachments", {"order_key": o, "object_key": f"order/{uuid.uuid4().hex}.jpg", "uploaded_at": at(ago)})
            rf.make_row(self.cur, "order_doc_read", {"attachment_key": a["attachment_key"], "order_key": o})
        if merged:
            t = self.txn(ago, amount / 100, "Sales")
            rf.make_row(self.cur, "payment_push", {"order_key": o, "kind": "sales", "status": "merged", "cash_txn_key": t, "pushed_at": at(ago), "merged_at": at(ago)})
        return o

    def expense(self, ago, amount=10, kind="Expense"):
        category = self.pick("dim_expense_category", "category_key", "category_name", "Test category", {}) if kind == "Expense" else None
        self.cur.execute("SELECT min(account_key) AS k FROM dim_expense_account")
        return rf.make_row(self.cur, "fact_expense_entry", {"account_key": self.cur.fetchone()["k"], "entry_date_key": self.date(ago), "kind": kind, "amount": amount,
                                                             "category_key": category, "created_at": at(ago)})["entry_key"]

    def purchase(self, ago, **more):
        p = rf.make_row(self.cur, "fact_purchase_entry", {"material_received_date_key": self.date(ago), "invoice_date_key": self.date(ago), "invoice_no": "P1", "invoice_amount": 55.5,
                                                          "created_at": at(ago), "updated_at": at(ago), **more})["purchase_key"]
        self.file("purchase", p, ago)
        return p

    def small(self, ago):
        """A challan photo, a daily report and a decided quotation."""
        rf.make_row(self.cur, "fact_challan_upload", {"challan_date_key": self.date(ago), "attachment_key": self.file("challan", 0, ago)["attachment_key"], "uploaded_at": at(ago)})
        rf.make_row(self.cur, "daily_delivery_report", {"report_date": day(ago), "generated_at": at(ago), "pdf": b"%PDF dummy"})
        rf.make_row(self.cur, "fact_decor_quotation", {"status": "Lost", "created_at": at(ago), "decided_at": at(ago)})

    def client(self, ago, status="Completed", contract=300, paid=300, spent=40):
        c = rf.make_row(self.cur, "dim_decor_client", {"client_name": "Client " + uuid.uuid4().hex[:8], "status": status, "contract_amount": contract, "start_date": day(ago),
                                                      "created_at": at(ago), "product_type_key": self.product})["client_key"]
        p = rf.make_row(self.cur, "fact_decor_payment", {"client_key": c, "amount": paid, "pay_date": day(ago), "created_at": at(ago), "stage_text": "Advance", "mode_key": self.cash})["payment_key"]
        e = rf.make_row(self.cur, "fact_decor_expense", {"client_key": c, "amount": spent, "exp_date": day(ago), "created_at": at(ago)})["expense_key"]
        for col, k, amount, type in (("decor_payment_key", p, paid, "Payment Received"), ("decor_expense_key", e, spent, "Expense")):     # the triggers staged them
            t = self.txn(ago, amount, type)
            self.cur.execute(f"UPDATE payment_push SET status = 'merged', cash_txn_key = %s, pushed_at = %s, merged_at = %s WHERE {col} = %s", (t, at(ago), at(ago), k))
        f = self.file("decor", c, ago)["attachment_key"]
        rf.make_row(self.cur, "fact_decor_photo", {"client_key": c, "attachment_key": f, "payment_key": p, "created_at": at(ago)})
        for t, more in (("fact_decor_item", {"item_date": day(ago)}), ("fact_decor_revision", {}), ("fact_decor_quotation", {"status": "Approved", "decided_at": at(ago)})):
            rf.make_row(self.cur, t, {"client_key": c, "created_at": at(ago), **more})
        return c
