# ruff: noqa: F811, E501
"""Several whole rounds of export -> check at the other side -> confirm -> delete, on made-up data. After every round:
  - the other side (tests/vault_replay_ref.py, the viewer's own rules) accepts the batch and still holds EVERY record ever exported, unchanged
  - this server's balances, client totals and used bill numbers have not moved by a paisa"""
import json
import os
from pathlib import Path

import pytest

from app import decor, doc_numbers, expenses
from app import modcommon as mc
from tests import row_factory as rf
from tests import vault_ref, vault_replay_ref
from tests.finished_world import at, day
from tests.test_vault_delete import conn, cur_of, data, ddb, dv, execute, export, plan  # noqa: F401  (fixtures + helpers)

VIEW_AND_SCOPE = [*__import__("app.vault_delete", fromlist=["x"]).scope_tables(), "v_orders_archive"]


class Vault:
    """The other side: every batch that was uploaded."""
    def __init__(self, dv, priv):
        self.dv, self.priv, self.batches = dv, priv, []

    def round_trip(self, confirm=True, **kw):
        job, s = export(self.dv, **kw)
        blob = self.dv.client.get(f"/admin/vault/export/{job}/download", headers=self.dv.h).content
        self.batches.append(vault_ref.decrypt_export(blob, self.priv))
        self.state, _ = vault_replay_ref.replay(self.batches)             # raises if anything does not add up
        if confirm:
            r = self.dv.client.post(f"/admin/vault/batches/{s['batch_no']}/confirm", json=self.dv.gate(), headers=self.dv.h)
            assert r.status_code == 200, r.text
        return s

    def rows(self, table) -> dict:
        cur = self.state.execute(f'SELECT * FROM "{table}"')
        names = [d[0] for d in cur.description]
        pk = json.loads(self.state.execute("SELECT key_columns FROM _vault_tables WHERE name = ?", (table,)).fetchone()[0])[0]
        return {r[pk]: r for r in (dict(zip(names, row, strict=True)) for row in cur.fetchall())}


@pytest.fixture()
def vault(dv, monkeypatch):
    import base64
    priv, pub = vault_ref.new_keypair()
    monkeypatch.setenv("VAULT_PUBLIC_KEY", base64.b64encode(pub).decode())
    v = Vault(dv, priv)
    yield v
    if os.environ.get("VAULT_DUMP_DIR"):                                   # to replay the same batches with the viewer's JavaScript
        for i, b in enumerate(v.batches):
            Path(os.environ["VAULT_DUMP_DIR"], f"{os.environ['PYTEST_CURRENT_TEST'].split('::')[1].split()[0]}_{i}.sqlite").write_bytes(b)


def figures(dv) -> dict:
    """Every number on the screens that is added up from history."""
    out = {}
    cur = cur_of(dv.conn)
    d = dv.client.get("/payments/dashboard", headers=dv.h).json()
    out["payments"] = {k: round(d[k], 2) for k in ("cashInHand", "bankBalance", "totalReceived", "totalPaid", "cashSales", "bankSales")}
    d = dv.client.get("/payments/dashboard?company=VT", headers=dv.h).json()
    out["payments VT"] = {k: round(d[k], 2) for k in ("cashInHand", "bankBalance", "cashSales")}
    k = dv.client.get("/admin/module-kpis", headers=dv.h).json()["payments"]
    out["overview"] = (round(k["cashInHand"], 2), round(k["bankBalance"], 2))
    out["expenses"] = {a: b["balance"] for a, b in expenses.balances(cur).items()}
    out["decor"] = (decor._paid_map(cur), decor._spent_map(cur))
    who = {"admin": True, "all": True, "me": "x"}
    out["months"] = decor.get_monthly_collection(None, who, {})["monthly"]
    out["bills"] = {t: sorted(doc_numbers._present(cur, t, day(400), day(0)).items()) for t in ("Challan", "Invoice")}
    gaps = doc_numbers.open_gaps(cur, mc.today_ist())
    out["gaps"] = (gaps["total"], [(g["date"], g["total"]) for g in gaps["challan"]])
    return out


def do_delete(dv, vault, expect):
    """Preview and delete, and prove that the figures here did not move and that the Vault keeps what left."""
    before = figures(dv)
    p = plan(dv)
    assert p["can_execute"], p["blockers"]
    for kind, n in expect.items():
        assert p["records"][kind].get("leaves", 0) == n, (kind, p["records"])
    r = execute(dv, p)
    assert r.status_code == 200, r.text
    assert figures(dv) == before
    return r.json()


def new_photos(dv):
    """Today's work: one more payment entry (the newest one always stays), and the photos of everything made so far are in storage."""
    dv.data["w"].txn(0, 1)
    cur = cur_of(dv.conn)
    cur.execute("SELECT object_key FROM file_attachment UNION SELECT object_key FROM order_attachments")
    for r in cur.fetchall():
        dv.store.objects.setdefault(r["object_key"], b"PHOTO-" + r["object_key"].encode())


def test_four_rounds_keep_everything_in_the_vault_and_the_balances_here(dv, vault, conn):
    w, cur = dv.data["w"], cur_of(conn)
    w.txn(80, 999.99, "Payment Received", mode=w.bank)
    w.txn(80, 12.34, "Payment Paid")
    w.expense(75, 500, "Topup")
    for n in (2, 3, 5):
        w.order(70, bill=n)                                                  # 1 and 4 are missing on that day, and must stay "missing"
    w.order(65, bill=5001, submission_type_key=w.invoice)
    new_photos(dv)

    # ---- round 1: a full export
    s = vault.round_trip()
    assert s["kind"] == "full"
    ever = {t: vault.rows(t) for t in VIEW_AND_SCOPE}
    do_delete(dv, vault, {"order": 5, "client": 1})

    # ---- round 2: the staff worked on; a customer the old orders name was renamed, another one was deleted
    cur.execute("SELECT DISTINCT row_key FROM vault_moved_ref WHERE table_name = 'dim_party' ORDER BY 1")
    parties = [int(r["row_key"]) for r in cur.fetchall()]
    cur.execute("UPDATE dim_party SET party_name = 'Renamed customer' WHERE party_key = %s", (parties[0],))
    lost = next(p for p in parties[1:] if not _used(cur, p))
    cur.execute("SELECT party_name FROM dim_party WHERE party_key = %s", (lost,))
    lost_name = cur.fetchone()["party_name"]
    cur.execute("DELETE FROM dim_party WHERE party_key = %s", (lost,))
    unknown = w.party()
    cur.execute("UPDATE fact_orders SET detailed_remarks = 'the staff wrote this' WHERE order_key = %s", (dv.data["open_order"],))
    w.order(40, bill=7)
    w.client(45)
    w.expense(40, 25)
    new_photos(dv)
    s = vault.round_trip()
    assert s["kind"] == "delta" and all(c["removed"] == 0 for c in s["changes"].values()), s["changes"]
    names = {k: r["party_name"] for k, r in vault.rows("dim_party").items()}
    assert names[parties[0]] == "Renamed customer" and names[lost] == lost_name
    check_kept(vault, ever)
    ever = {t: vault.rows(t) for t in VIEW_AND_SCOPE}
    assert ever["fact_orders"][dv.data["open_order"]]["detailed_remarks"] == "the staff wrote this"
    do_delete(dv, vault, {"order": 1, "client": 1, "expense": 1})

    # ---- round 3: the app was updated in between and has a new column; an unused customer was deleted (that one may go)
    cur.execute("DELETE FROM dim_party WHERE party_key = %s", (unknown,))
    cur.execute("ALTER TABLE fact_orders ADD COLUMN test_extra text")
    try:
        cur.execute("UPDATE fact_orders SET test_extra = 'new' WHERE order_key = %s", (dv.data["open_order"],))
        p = plan(dv)
        assert not p["can_execute"]                                          # nothing may go before the other side has the new column
        w.order(33, bill=9)
        new_photos(dv)
        vault.round_trip()
        assert unknown not in vault.rows("dim_party") and lost in vault.rows("dim_party")
        check_kept(vault, ever, extra={"fact_orders": {"test_extra"}})
        assert vault.rows("fact_orders")[dv.data["open_order"]]["test_extra"] == "new"
        ever = {t: vault.rows(t) for t in VIEW_AND_SCOPE}
        do_delete(dv, vault, {"order": 1})
        vault.round_trip()
        check_kept(vault, ever)
    finally:
        cur.execute("ALTER TABLE fact_orders DROP COLUMN test_extra")

    # ---- round 4: that column is gone again; months later the open order is finished too
    cur.execute("UPDATE fact_orders SET detailed_remarks = 'closed' WHERE order_key = %s", (dv.data["open_order"],))
    last = w.order(1, bill=11)
    age(cur, dv.data["open_order"], 50)
    new_photos(dv)
    vault.round_trip()
    ever = {t: vault.rows(t) for t in VIEW_AND_SCOPE}
    assert ever["fact_orders"][dv.data["open_order"]]["detailed_remarks"] == "closed"
    do_delete(dv, vault, {"order": 1})
    s = vault.round_trip()
    check_kept(vault, ever)
    cur.execute("SELECT order_key FROM fact_orders")
    assert [r["order_key"] for r in cur.fetchall()] == [last]
    assert len(vault.rows("fact_orders")) == 9 and len(vault.batches) == 6
    files = {(x, k): st for x, k, st in vault.state.execute("SELECT source, attachment_key, status FROM _vault_files")}
    assert set(files.values()) == {"ok"} and {k for x, k in files if x == "order_attachments"} == set(vault.rows("order_attachments"))
    assert {k for x, k in files if x == "file_attachment"} == set(vault.rows("file_attachment"))


def _used(cur, party) -> bool:
    cur.execute("SELECT EXISTS (SELECT 1 FROM fact_payment_txn WHERE party_key = %s) OR EXISTS (SELECT 1 FROM fact_purchase_entry WHERE vendor_party_key = %s) AS u", (party, party))
    return cur.fetchone()["u"]


def age(cur, order, ago):
    """As if the order and its payment had been finished `ago` days ago."""
    cur.execute("UPDATE order_event SET at = %s WHERE order_key = %s", (at(ago), order))
    cur.execute("UPDATE order_attachments SET uploaded_at = %s WHERE order_key = %s", (at(ago), order))
    cur.execute("UPDATE payment_push SET pushed_at = %s, merged_at = %s WHERE order_key = %s RETURNING cash_txn_key", (at(ago), at(ago), order))
    k = int(day(ago).strftime("%Y%m%d"))
    from tests.finished_world import World
    World(cur).date(ago)
    cur.execute("UPDATE fact_payment_txn SET txn_date_key = %s, created_at = %s, approved_at = %s, updated_at = %s WHERE txn_key IN (SELECT cash_txn_key FROM payment_push WHERE order_key = %s)",
                (k, at(ago), at(ago), at(ago), order))
    cur.execute("UPDATE fact_orders SET order_received_date_key = %s, date_of_receiving_key = %s, timestamp_created = %s, last_updated_at = %s, material_delivery_datetime = %s, "
                "cashier_confirmed_at = %s WHERE order_key = %s", (k, k, at(ago), at(ago), at(ago), at(ago), order))


def check_kept(vault, ever, extra=None):
    """Nothing that was ever at the other side is gone, and what is no longer here is exactly as it was."""
    cur = cur_of(vault.dv.conn)
    for t, rows in ever.items():
        now = vault.rows(t)
        assert set(rows) <= set(now), t
        cur.execute("SELECT row_key FROM vault_moved_key WHERE table_name = %s", (t,))
        for k in (json.loads(r["row_key"])[0] for r in cur.fetchall()):
            got = dict(now[k])
            for c in (extra or {}).get(t, ()):
                assert got.pop(c) is None
            assert got == rows[k], (t, k)


def test_after_a_delete_no_export_can_replace_the_only_copy(dv, vault):
    vault.round_trip()
    do_delete(dv, vault, {"order": 1})
    for bad, word in (({"mode": "full"}, "fresh"), ({"groups": ["orders"]}, "all three"), ({"attachments": False}, "photos")):
        r = dv.client.post("/admin/vault/export", json=dv.gate(**bad), headers=dv.h)
        assert r.status_code == 409 and word in r.json()["detail"], bad
    assert vault.round_trip()["kind"] == "delta"


def test_an_unconfirmed_batch_in_between_does_no_harm(dv, vault):
    """Exported and uploaded, never confirmed, then exported again and confirmed: the usual rule still holds after a delete."""
    vault.round_trip()
    do_delete(dv, vault, {"order": 1})
    dv.data["w"].order(35, bill=8)
    new_photos(dv)
    vault.round_trip(confirm=False)
    dv.data["w"].order(36, bill=9)
    new_photos(dv)
    vault.round_trip()
    do_delete(dv, vault, {"order": 2})
    vault.round_trip()
    assert len(vault.rows("fact_orders")) == 4


def test_a_moved_bill_number_stays_used_and_old_dates_say_so(dv, vault, conn):
    vault.round_trip()
    do_delete(dv, vault, {"order": 1})
    cur = cur_of(conn)
    with pytest.raises(Exception, match="already used"):
        doc_numbers._check_unused(cur, "Challan", "001", day(60))
    doc_numbers._check_unused(cur, "Challan", "1", day(59))                  # challans restart every day
    d = dv.client.get(f"/payments/dashboard?date_from={day(90)}&date_to={day(50)}", headers=dv.h).json()
    assert "archive" in d["scopeLabel"]
    d = dv.client.get(f"/payments/dashboard?date_from={day(20)}", headers=dv.h).json()
    assert "archive" not in d["scopeLabel"]


def test_the_client_page_still_shows_what_a_moved_client_paid(dv, vault, conn):
    vault.round_trip()
    do_delete(dv, vault, {"client": 1})
    cur = cur_of(conn)
    cur.execute("SELECT client_code FROM dim_decor_client WHERE client_key = %s", (dv.data["client"],))
    user = {"user_key": 1, "username": "delete_admin", "role": "admin"}
    c = decor.get_client_detail(user, {"admin": True, "all": True, "me": "delete_admin"}, {"clientId": cur.fetchone()["client_code"]})
    assert c["payments"] == [] and c["client"]["totalPaid"] == 300 and c["client"]["totalExpenses"] == 40 and c["client"]["balance"] == 0


def test_a_password_is_never_remembered_with_a_deleted_member(dv, conn):
    cur = cur_of(conn)
    u = rf.make_row(cur, "dim_user", {"username": "leaver", "display_name": "Leaver", "role": "shop", "password_hash": "SECRET-HASH"})["user_key"]
    cur.execute("INSERT INTO vault_moved_ref (table_name, row_key) VALUES ('dim_user', %s)", (str(u),))
    cur.execute("DELETE FROM dim_user WHERE user_key = %s", (u,))
    cur.execute("SELECT old_row FROM vault_moved_ref WHERE table_name = 'dim_user' AND row_key = %s", (str(u),))
    assert cur.fetchone()["old_row"] == {"user_key": u, "username": "leaver", "display_name": "Leaver", "role": "shop"}
