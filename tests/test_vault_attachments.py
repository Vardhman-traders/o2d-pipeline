# ruff: noqa: F811, E501
"""Photos and documents in the encrypted export: only allowed modules travel, every file is encrypted on its own with a padded size,
a missing or mismatching file is recorded rather than fatal, and the packs hold ciphertext only. Throwaway keys, fake storage."""
import hashlib
import sqlite3
import threading
import time
import uuid
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidTag

from app import attachments, vault_attachments, vault_crypto, vault_export
from tests import vault_ref
from tests.test_o2d_screens import client, login, seed  # noqa: F401  (fixtures)
from tests.test_vault_export import _seed_rows, _wait_ready, vault_client  # noqa: F401  (fixtures + helpers)


def _attach_rows(db_conn, sl):
    """One file_attachment row per module (attendance, face and delegation must never travel) plus an order photo."""
    with db_conn.cursor() as cur:
        cur.execute("SELECT order_key FROM fact_orders WHERE sl_no = %s", (sl,))
        order_key = cur.fetchone()[0]
        for module in ("attendance", "attface", "delegation", "decor", "purchase", "challan"):
            cur.execute("INSERT INTO file_attachment (module, record_key, kind, object_key, content_type, size_bytes, sha256) "
                        "VALUES (%s, 0, 'photo', %s, 'image/jpeg', 10, NULL)", (module, f"{module}/0/{uuid.uuid4().hex}.jpg"))
        cur.execute("INSERT INTO order_attachments (order_key, kind, object_key, content_type, size_bytes) "
                    "VALUES (%s, 'dispatch', %s, 'image/jpeg', 10)", (order_key, f"order/{order_key}/{uuid.uuid4().hex}.jpg"))
    db_conn.commit()


def test_file_attachment_rows_are_limited_to_allowed_modules(client, db_conn, seed, migrated_db_url):
    _attach_rows(db_conn, _seed_rows(client, db_conn, seed))
    for groups, allowed in ((["orders", "money", "decor"], {"challan", "purchase", "decor"}), (["orders"], {"challan"}), (["decor"], {"decor"})):
        data, report = vault_export.build_snapshot(migrated_db_url, groups)
        lite = sqlite3.connect(":memory:")
        lite.deserialize(data)
        assert {r[0] for r in lite.execute("SELECT DISTINCT module FROM file_attachment")} == allowed
        flt = lite.execute("SELECT row_filter FROM _vault_tables WHERE name = 'file_attachment'").fetchone()[0]
        assert "module = ANY" in flt and "attendance" not in flt and "attface" not in flt   # recorded for the validation step
        assert report["tables"]["file_attachment"]["rows"] == lite.execute("SELECT count(*) FROM file_attachment").fetchone()[0]


def test_bucketed_per_file_encryption():
    priv, pub = vault_ref.new_keypair()
    a, id_a = vault_crypto.encrypt_file(b"x", pub)
    b, id_b = vault_crypto.encrypt_file(b"y" * 60_000, pub)
    c, _ = vault_crypto.encrypt_file(b"z" * 70_000, pub)
    assert len(a) == len(b) and len(c) > len(a)                                           # 1 byte and 60 KB look the same size
    assert vault_crypto.bucket_for(0) == 65536 and vault_crypto.bucket_for(65532) == 65536 and vault_crypto.bucket_for(65533) == 131072
    assert vault_ref.decrypt_file(a, priv) == b"x" and vault_ref.decrypt_file(b, priv) == b"y" * 60_000
    assert vault_ref.decrypt_file(c, priv) == b"z" * 70_000
    assert id_a != id_b and a[93:141] != b[93:141]                                        # every file has its own key
    other, _ = vault_ref.new_keypair()
    with pytest.raises(InvalidTag):
        vault_ref.decrypt_file(a, other)
    with pytest.raises(InvalidTag):
        vault_ref.decrypt_file(a[:-1] + bytes([a[-1] ^ 1]), priv)
    with pytest.raises(InvalidTag):
        vault_ref.decrypt_file(a[:65] + id_b + a[81:], priv)                              # a record cannot pose as another file
    with pytest.raises(ValueError):
        vault_crypto.encrypt_file(b"q" * (vault_crypto.MAX_FILE_BYTES + 1), pub)


def test_pack_writer_survives_a_missing_file_and_splits_packs(tmp_path):
    priv, pub = vault_ref.new_keypair()
    store = {"a": b"A" * 1000, "b": b"B" * 2000, "c": b"C" * 3000}
    w = vault_attachments.PackWriter(tmp_path, pub, fetch=lambda key: store[key], target=100_000)   # one record is ~65 KB: one per pack
    e = [w.add(k, None) for k in ("a", "nope", "b", "c")]
    packs = w.finish()
    assert [x["status"] for x in e] == ["ok", "missing", "ok", "ok"] and w.counts == {"files": 3, "missing": 1, "checksum_differs": 0}
    assert len(packs) == 3 and all(p["size"] > 0 for p in packs)
    for x, original in ((e[0], store["a"]), (e[2], store["b"]), (e[3], store["c"])):
        raw = open(packs[x["pack"]]["path"], "rb").read()
        assert hashlib.sha256(raw).hexdigest() == packs[x["pack"]]["sha256"]
        assert vault_ref.decrypt_file(raw[x["offset"]:x["offset"] + x["length"]], priv) == original
        assert x["sha256"] == hashlib.sha256(original).hexdigest() and b"AAAA" not in raw and b"BBBB" not in raw
    assert w.add("a", "0" * 64)["status"] == "checksum_differs"                              # the database says one thing, storage holds another


def test_export_with_photos_end_to_end(vault_client, db_conn, seed, tmp_path, monkeypatch):
    client, priv, body = vault_client
    admin = login(client, db_conn, "admin")
    _attach_rows(db_conn, _seed_rows(client, db_conn, seed))
    with db_conn.cursor() as cur:
        cur.execute("SELECT 'order_attachments', attachment_key, object_key FROM order_attachments UNION ALL "
                    "SELECT 'file_attachment', attachment_key, object_key FROM file_attachment")
        originals = {obj: (b"PHOTO-" + obj.encode()) * 50 for _, _, obj in cur.fetchall()}
        decor_key = next(k for k in originals if k.startswith("decor/0/"))
        cur.execute("UPDATE file_attachment SET sha256 = %s WHERE object_key = %s", (hashlib.sha256(originals[decor_key]).hexdigest(), decor_key))
        missing_key = next(k for k in originals if k.startswith("purchase/0/"))
    db_conn.commit()
    asked = []

    def fake_fetch(key):
        asked.append(key)
        if key == missing_key:
            raise OSError("gone")
        return originals[key]
    real_init = vault_attachments.PackWriter.__init__
    monkeypatch.setattr(attachments, "configured", lambda: True)
    monkeypatch.setattr(vault_attachments.PackWriter, "__init__", lambda self, d, pub, **kw: real_init(self, d, pub, fetch=fake_fetch, target=100_000))
    # mode="full": an earlier test may have left a confirmed batch, and a delta would skip photos it already carried
    job = client.post("/admin/vault/export", json=body(mode="full"), headers=admin).json()["job"]
    s = _wait_ready(client, admin, job)
    assert s["state"] == "ready" and s["files"]["missing"] == 1 and s["files"]["files"] >= 3 and len(s["packs"]) >= 2
    assert not any(k.startswith(("attendance/", "attface/", "delegation/")) for k in asked)   # never even fetched
    db_blob = client.get(f"/admin/vault/export/{job}/download", headers=admin).content
    lite = sqlite3.connect(":memory:")
    lite.deserialize(vault_ref.decrypt_export(db_blob, priv))
    objs = {(r[0], r[1]): r[2] for r in lite.execute("SELECT 'order_attachments', attachment_key, object_key FROM order_attachments UNION ALL "
                                                     "SELECT 'file_attachment', attachment_key, object_key FROM file_attachment")}
    assert not any(o.startswith(("attendance/", "attface/", "delegation/")) for o in objs.values())   # other tests may leave real order photos; these never
    index = {(r[0], r[1]): r for r in lite.execute("SELECT source, attachment_key, file_id, pack, offset, length, size, sha256, status FROM _vault_files")}
    statuses = {objs[k]: r[8] for k, r in index.items()}
    assert statuses[missing_key] == "missing" and statuses[decor_key] == "ok"
    packs = {p["n"]: client.get(f"/admin/vault/export/{job}/pack/{p['n']}", headers=admin).content for p in s["packs"]}
    for p in s["packs"]:
        assert hashlib.sha256(packs[p["n"]]).hexdigest() == p["sha256"] and b"PHOTO-" not in packs[p["n"]]
    done = 0
    for key, row in index.items():
        if row[8] == "missing":
            continue
        _, _, _, pack, off, ln, size, sha, _ = row
        plain = vault_ref.decrypt_file(packs[pack][off:off + ln], priv)
        assert plain == originals[objs[key]] and len(plain) == size and hashlib.sha256(plain).hexdigest() == sha
        done += 1
    assert done >= 3
    assert len(list((tmp_path / "vault").glob("*.bin"))) == len(packs) + 1                  # sending alone deletes nothing: a broken download can be repeated
    for part in ["db", *(f"pack{n}" for n in packs)]:
        assert client.post(f"/admin/vault/export/{job}/saved/{part}", headers=admin).status_code == 200
    assert not list((tmp_path / "vault").glob("*.bin")) and job not in vault_export._jobs   # all deleted once the page has every part


def _writer(tmp_path, j):
    """A pack writer wired up as in a real export, with one photo per pack."""
    _, pub = vault_ref.new_keypair()
    w = vault_attachments.PackWriter(tmp_path, pub, fetch=lambda key: b"P" * 60_000, target=100_000)
    w.on_pack = lambda n, pk: j["parts"].__setitem__(f"pack{n}", pk["path"])
    w.before_pack = lambda: vault_export._wait_for_room(j, w.packs, w.target)
    return w


def test_photos_larger_than_the_disk_quota_leave_while_the_export_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(vault_export, "ON_DISK_MAX_BYTES", 300_000)
    j = {"parts": {}, "state": "running"}
    vault_export._jobs["t"] = j
    w = _writer(tmp_path, j)
    peak, taken, done = 0, [], threading.Event()

    def page():                                                              # what the page does: take each finished pack, then say so
        while not (done.is_set() and not j["parts"]):
            for part in list(j["parts"]):
                taken.append((part, hashlib.sha256(Path(j["parts"][part]).read_bytes()).hexdigest()))
                vault_export._part_saved("t", part)
            time.sleep(0.01)

    def size(p):
        try:
            return p.stat().st_size
        except FileNotFoundError:        # the page took it between the listing and this look: it is off the disk
            return 0
    t = threading.Thread(target=page)
    t.start()
    try:
        for i in range(25):
            w.add(f"photo/{i}", None)
            peak = max(peak, sum(size(p) for p in tmp_path.glob("*.bin")))
        w.finish()
    finally:
        done.set()
        t.join(20)
        vault_export._jobs.pop("t", None)
    assert len(w.packs) == 25 and sum(p["size"] for p in w.packs) > 4 * 300_000 and peak <= 300_000
    assert taken == [(f"pack{n}", p["sha256"]) for n, p in enumerate(w.packs)] and not list(tmp_path.glob("*.bin"))


def test_a_full_quota_waits_can_be_stopped_and_gives_up_in_the_end(tmp_path, monkeypatch):
    monkeypatch.setattr(vault_export, "ON_DISK_MAX_BYTES", 300_000)
    for how in ("stop", "nobody"):
        j = {"parts": {}, "state": "running"}
        w = _writer(tmp_path / how, j)
        monkeypatch.setattr(vault_export, "COLLECT_WAIT_SECONDS", 0.2 if how == "nobody" else 60)
        if how == "stop":
            threading.Timer(0.3, lambda j=j: j.update(stop=True)).start()
        with pytest.raises(vault_export.Stopped if how == "stop" else vault_export.ExportRefused):
            for i in range(9):
                w.add(f"photo/{i}", None)
        assert j["stage"] == "waiting" and sum(p.stat().st_size for p in (tmp_path / how).glob("*.bin")) <= 300_000


def test_time_left_is_judged_from_the_pace_of_the_photos(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(vault_export.time, "time", lambda: now[0])
    j = {"state": "running"}
    vault_export._step(j, "tables", 3, 40)
    assert vault_export._seconds_left(j) is None
    for done in range(1, 22):
        vault_export._step(j, "files", done, 101)
        if done == 3:
            assert vault_export._seconds_left(j) is None                     # too early to say
        now[0] += 2
    assert vault_export._seconds_left(j) == 168                              # 20 photos took 42 seconds, 80 are left
    j["stage"], now[0] = "waiting", now[0] + 42
    assert vault_export._seconds_left(j) == 336                              # a pause for slow downloads counts too
    vault_export._step(j, "saving", 0, 0)
    assert vault_export._seconds_left(j) is None


def test_one_pack_that_is_larger_than_the_quota_does_not_block_forever(tmp_path, monkeypatch):
    monkeypatch.setattr(vault_export, "ON_DISK_MAX_BYTES", 10)
    w = _writer(tmp_path, {"parts": {}})
    w.add("photo/1", None)
    assert len(w.finish()) == 1


def test_a_new_export_clears_files_that_nobody_can_use_any_more(tmp_path, monkeypatch):
    monkeypatch.setattr(vault_export, "EXPORT_DIR", tmp_path)
    for n in ("old", "orphan"):
        (tmp_path / f"{n}.bin").write_bytes(b"x")
    mine = {"state": "running", "parts": {}}
    monkeypatch.setattr(vault_export, "_jobs", {"a": {"state": "ready", "parts": {"db": str(tmp_path / "old.bin")}}, "b": mine})
    vault_export._clear_old_files(mine)
    assert not list(tmp_path.glob("*.bin")) and vault_export._jobs == {"b": mine}
