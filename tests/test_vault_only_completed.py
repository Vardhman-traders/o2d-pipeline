# ruff: noqa: F811, E501
"""Only completed records are exported. Whatever is still being worked on stays here, with all that belongs to it, until it is completed."""
from app import vault_finished
from tests import row_factory as rf
from tests.test_vault_delete import conn, cur_of, data, ddb, dv, plan  # noqa: F401  (fixtures + helpers)
from tests.test_vault_rounds import do_delete, new_photos, vault  # noqa: F401  (fixtures + helpers)


def _open_records(w, cur) -> dict:
    """{table: keys} of made-up records that are all unfinished, each for its own reason."""
    status = w.pick("dim_payment_status", "payment_status_key", "status_name", "Payment pending", {})
    orders = [w.order(50, bill=21, merged=False, delivery_status_key=None, material_delivery_datetime=None, date_of_receiving_key=None),    # new
              w.order(50, bill=22, merged=False, date_of_receiving_key=None),                                                                # on the way
              w.order(50, bill=23, merged=False, payment_status_key=status),                                                                 # credit
              w.order(50, bill=24, merged=False, cashier_confirmed_at=None)]                                                                  # not with the cashier yet
    txn = w.txn(50, status="Pending", approved_at=None)
    client = w.client(50, status="Active")
    purchase = w.purchase(50, invoice_no=None, invoice_amount=None)
    quotation = rf.make_row(cur, "fact_decor_quotation", {"status": "Lead", "client_key": None})["quotation_key"]
    out = {"fact_orders": set(orders), "v_orders_archive": set(orders), "fact_payment_txn": {txn}, "dim_decor_client": {client}, "fact_purchase_entry": {purchase},
           "fact_decor_quotation": {quotation}}

    def of(table, pk, where, params):
        cur.execute(f"SELECT {pk} AS k FROM {table} WHERE {where}", params)
        out.setdefault(table, set()).update(r["k"] for r in cur.fetchall())
    for table, pk in (("order_event", "event_key"), ("order_attachments", "attachment_key"), ("order_reminder", "reminder_key"), ("order_doc_read", "attachment_key")):
        of(table, pk, "order_key = ANY(%s)", (orders,))
    for table, pk in (("fact_decor_payment", "payment_key"), ("fact_decor_expense", "expense_key"), ("fact_decor_item", "item_key"), ("fact_decor_photo", "photo_key"),
                      ("fact_decor_revision", "revision_key"), ("fact_decor_quotation", "quotation_key")):
        of(table, pk, "client_key = %s", (client,))
    of("file_attachment", "attachment_key", "(module = 'decor' AND record_key = %s) OR (module = 'purchase' AND record_key = %s)", (client, purchase))
    of("payment_push", "push_key", "decor_payment_key = ANY(%s) OR decor_expense_key = ANY(%s)", (list(out["fact_decor_payment"]), list(out["fact_decor_expense"])))
    of("fact_payment_txn", "txn_key", "txn_key IN (SELECT cash_txn_key FROM payment_push WHERE push_key = ANY(%s))", (list(out["payment_push"]),))
    assert all(out.values()), out
    return out


def test_only_completed_records_are_exported_and_the_preview_says_what_waits(dv, vault, conn):
    cur = cur_of(conn)
    waiting = _open_records(dv.data["w"], cur)
    new_photos(dv)
    p = dv.client.post("/admin/vault/plan", json=dv.gate(), headers=dv.h).json()
    vault.round_trip()                                                       # the other side accepts it: rows, checksums and sums add up
    for table, keys in waiting.items():
        there = set(vault.rows(table))
        cur.execute("SELECT a.attname AS k FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0] WHERE i.indisprimary AND i.indrelid = %s::regclass", (table,))
        pk = (cur.fetchone() or {"k": "order_key"})["k"]
        only = " WHERE module IN ('decor', 'purchase', 'challan')" if table == "file_attachment" else ""
        cur.execute(f"SELECT {pk} AS k FROM {table}{only}")
        assert there == {r["k"] for r in cur.fetchall()} - keys, table       # nothing unfinished went, and nothing else was left out
        assert p["tables"][table] == len(there), table                       # the preview counted the same
    # recent but completed goes too: the 30 days are only about deleting here
    assert dv.data["open_order"] in vault.rows("fact_orders")
    assert {"not delivered and closed yet": 2, "the payment is still open": 1, "waiting for the cashier": 1}.items() <= p["records"]["order"].items()
    assert p["records"]["order"]["completed"] == 2 and p["records"]["client"] == {"completed": 1, "the client is not marked Completed": 1}
    assert vault.state.execute("SELECT value FROM _vault_meta WHERE key = 'scope'").fetchone()[0] == "completed records only"
    asked = {o for t, k in waiting.items() if t == "order_attachments" for o in k}
    assert not asked & {k for (k,) in vault.state.execute("SELECT attachment_key FROM _vault_files WHERE source = 'order_attachments'")}


def test_an_open_order_follows_once_it_is_closed_and_a_reopened_one_waits_again(dv, vault, conn):
    cur, w = cur_of(conn), dv.data["w"]
    o = w.order(1, bill=31, merged=False, date_of_receiving_key=None)
    new_photos(dv)
    vault.round_trip()
    assert o not in vault.rows("fact_orders")
    received = w.date(0)
    cur.execute("UPDATE fact_orders SET date_of_receiving_key = %s WHERE order_key = %s", (received, o))
    cur.execute("SELECT count(*) AS n FROM order_attachments WHERE order_key = %s", (o,))
    photos = cur.fetchone()["n"]
    s = vault.round_trip()
    assert s["kind"] == "delta" and o in vault.rows("fact_orders")
    assert sum(1 for a in vault.rows("order_attachments").values() if a["order_key"] == o) == photos == 1
    cur.execute("UPDATE fact_orders SET date_of_receiving_key = NULL WHERE order_key = %s", (o,))        # put back to work
    s = vault.round_trip()
    assert s["changes"]["fact_orders"]["removed"] == 1 and o not in vault.rows("fact_orders") and dv.data["order"] in vault.rows("fact_orders")
    # after a delete here the other side still keeps what left, while the open order goes on waiting
    do_delete(dv, vault, {"order": 1, "client": 1})
    vault.round_trip()
    assert dv.data["order"] in vault.rows("fact_orders") and o not in vault.rows("fact_orders")
    # a client whose records left stays known there, even when work with them starts again
    cur.execute("UPDATE dim_decor_client SET status = 'Active' WHERE client_key = %s", (dv.data["client"],))
    vault.round_trip()
    assert dv.data["client"] in vault.rows("dim_decor_client")
    cur.execute("UPDATE fact_orders SET date_of_receiving_key = %s WHERE order_key = %s", (received, o))
    vault.round_trip()
    assert {o, dv.data["order"]} <= set(vault.rows("fact_orders"))


def test_records_from_before_this_rule_are_taken_out_of_the_copy_until_completed(dv, vault, conn, monkeypatch):
    """The batches made so far hold open orders too. The next one removes those there; here they stay as they are."""
    o = dv.data["w"].order(1, bill=41, merged=False, date_of_receiving_key=None)
    new_photos(dv)
    with monkeypatch.context() as m:
        m.setattr(vault_finished.Completed, "may_go", lambda self, table, key: True)
        vault.round_trip()
    assert o in vault.rows("fact_orders")
    s = vault.round_trip()
    assert s["kind"] == "delta" and s["changes"]["fact_orders"]["removed"] == 1
    assert o not in vault.rows("fact_orders") and dv.data["order"] in vault.rows("fact_orders")
    cur = cur_of(conn)
    cur.execute("SELECT count(*) AS n FROM fact_orders WHERE order_key = %s", (o,))
    assert cur.fetchone()["n"] == 1


def test_a_payment_entry_shared_with_an_open_record_waits_and_a_row_without_a_client_goes(dv, conn):
    cur, w = cur_of(conn), dv.data["w"]
    done, busy = w.order(50, bill=51), w.order(50, bill=52, merged=False, date_of_receiving_key=None)
    cur.execute("SELECT cash_txn_key FROM payment_push WHERE order_key = %s", (done,))
    t = cur.fetchone()["cash_txn_key"]
    rf.make_row(cur, "payment_push", {"order_key": busy, "kind": "sales", "status": "merged", "cash_txn_key": t})
    c = vault_finished.Completed(cur)
    key = vault_finished.rk
    assert not c.may_go("fact_payment_txn", key(t)) and not c.may_go("fact_orders", key(done)) and not c.may_go("fact_orders", key(busy))
    assert c.may_go("fact_orders", key(dv.data["order"])) and c.may_go("fact_decor_expense", key(-1)) and c.may_go("dim_party", key(1))
