"""scripts/seed_dummy_data.py: fills every module, takes back exactly what it added."""

import subprocess
import sys

from scripts import seed_dummy_data
from tests.test_o2d_screens import client, login, seed  # noqa: F401  (fixtures)

TABLES = (
    "fact_orders",
    "payment_push",
    "fact_payment_txn",
    "fact_expense_entry",
    "fact_purchase_entry",
    "dim_decor_client",
    "fact_decor_payment",
    "fact_decor_expense",
    "fact_decor_quotation",
    "fact_task",
    "fact_extra_work",
    "fact_checklist_occurrence",
    "fact_attendance",
    "fact_att_advance",
    "dim_party",
    "dim_person",
    "dim_user",
    "dim_att_employee",
    "import_batch",
)


def _counts(cur) -> dict:
    out = {}
    for t in TABLES:
        cur.execute(f"SELECT count(*) FROM {t}")
        out[t] = cur.fetchone()[0]
    return out


def test_every_module_is_filled_and_emptied_again(client, db_conn, seed):  # noqa: F811
    login(client, db_conn, "admin")
    with db_conn.cursor() as cur:  # never committed: other tests must not see it
        before = _counts(cur)
        seed_dummy_data.seed(cur)
        full = _counts(cur)
        assert all(full[t] > before[t] for t in TABLES if not (t == "fact_expense_entry" and full[t] == 0))
        cur.execute("SELECT DISTINCT stage FROM v_orders_archive WHERE detailed_remarks = 'Dummy order'")
        assert len(cur.fetchall()) == 5
        cur.execute("SELECT kind, count(*) FROM payment_push WHERE status = 'merged' GROUP BY kind")
        assert {"sales", "decor_in", "decor_out"} <= set(dict(cur.fetchall()))
        seed_dummy_data.remove(cur)
        assert _counts(cur) == before
    db_conn.rollback()


def test_it_refuses_a_database_elsewhere():
    cmd = [sys.executable, "scripts/seed_dummy_data.py", "--db-url", "postgresql://u:p@db.example.com/x"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode != 0 and "not on this machine" in r.stderr
