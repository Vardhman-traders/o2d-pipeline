# ruff: noqa: E501
"""TEST-ONLY copy of tools/replay.py of the viewer (the other side), so the tests here prove that what we export is what it will show.

Replay of export batches into one database (the viewer side of incremental sync). See docs/SYNC_SPEC.md.

Input: the decrypted SQLite payloads of every batch uploaded so far, in any order, duplicates allowed.
Output: one database holding the data as of the newest batch, or a clear refusal. Rules:
  - a batch already applied (same number) is skipped; the same number with different content is an error
  - a full batch replaces everything; a delta must be built on a batch no newer than the one already applied (otherwise: gap, refused)
  - every batch carries the row count, checksum and exact money sums of each table AFTER it; they are recomputed and compared, and any
    difference rolls the whole batch back, so a wrong base or a damaged batch can never leave half-applied data behind
Plain standard library only, so it can be reviewed in one sitting.
"""
import hashlib
import json
import sqlite3
from decimal import Decimal

MOD = 1 << 256
INTERNAL = {"_vault_meta", "_vault_tables", "_vault_columns", "_vault_files", "_vault_tombstones", "_vault_packs", "_vault_manifest"}
ATTACHMENT_SOURCES = ("order_attachments", "file_attachment")


class ReplayError(Exception):
    pass


class GapError(ReplayError):
    pass


class VerifyError(ReplayError):
    pass


# ---- the same encoding the exporter uses for checksums (values as stored in SQLite)
def _cell(v) -> bytes:
    if v is None:
        return b"N"
    if isinstance(v, int):
        return b"I" + str(v).encode() + b";"
    if isinstance(v, float):
        return b"F" + repr(v).encode() + b";"
    b = v if isinstance(v, bytes) else v.encode("utf-8")
    return (b"B" if isinstance(v, bytes) else b"S") + str(len(b)).encode() + b":" + b


def row_digest(values, trim: bool = False) -> int:
    """trim (meta digest_rule = "trim"): empty cells at the end do not count, so a column added later leaves older rows' checksums as they were."""
    values = list(values)
    while trim and values and values[-1] is None:
        values.pop()
    h = hashlib.sha256()
    for v in values:
        h.update(_cell(v))
    return int.from_bytes(h.digest(), "big")


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def load(payload: bytes) -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.deserialize(payload)
    return con


def meta(con) -> dict:
    return dict(con.execute("SELECT key, value FROM _vault_meta").fetchall())


DIGEST_RULES = (None, "trim")


def table_totals(con, table: str, numeric_cols, columns=None, trim: bool = False) -> tuple:
    """(row count, order-independent digest as 64 hex chars, {numeric column: exact sum}) of a whole table, read in the order of `columns`."""
    total, count = 0, 0
    sums = {c: Decimal(0) for c in numeric_cols}
    names = columns or [r[1] for r in con.execute(f"PRAGMA table_info({_q(table)})")]
    idx = {c: names.index(c) for c in numeric_cols}
    for row in con.execute(f"SELECT {', '.join(_q(n) for n in names)} FROM {_q(table)}"):  # nosec B608 - only table/column names from the authenticated data, always quoted
        total = (total + row_digest(row, trim)) % MOD
        count += 1
        for c, i in idx.items():
            if row[i] is not None:
                sums[c] += Decimal(row[i])
    return count, f"{total:064x}", sums


def _columns(batch, table: str) -> list:
    return [r[1] for r in batch.execute(f"PRAGMA table_info({_q(table)})")]


def _verify(state, batch) -> None:
    rule = meta(batch).get("digest_rule")
    if rule not in DIGEST_RULES:
        raise ReplayError("this batch was made by a newer version of the exporter; update this program first")
    for name, count, digest, sums_json in batch.execute("SELECT name, row_count, digest, sums FROM _vault_tables").fetchall():
        numeric = [r[0] for r in batch.execute("SELECT column_name FROM _vault_columns WHERE table_name = ? AND pg_type = 'numeric'", (name,))]
        got_count, got_digest, got_sums = table_totals(state, name, numeric, _columns(batch, name), rule == "trim")
        want_sums = {k: Decimal(v) for k, v in json.loads(sums_json or "{}").items()}
        if (got_count, got_digest) != (count, digest) or got_sums != want_sums:
            raise VerifyError(f"{name}: the data does not match what the batch says it should be "
                              f"(rows {got_count} vs {count}); the batch was not applied")


def _create_like(state, batch, table: str) -> None:
    sql = batch.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()[0]
    state.execute(sql.replace("CREATE TABLE", "CREATE TABLE IF NOT EXISTS", 1))


def _copy_internal(state, batch, table: str) -> None:
    _create_like(state, batch, table)
    state.execute(f"DELETE FROM {_q(table)}")  # nosec B608 - only table/column names from the authenticated data, always quoted
    cols = len(list(batch.execute(f"PRAGMA table_info({_q(table)})")))
    state.executemany(f"INSERT INTO {_q(table)} VALUES ({', '.join('?' * cols)})", batch.execute(f"SELECT * FROM {_q(table)}").fetchall())  # nosec B608 - only table/column names from the authenticated data, always quoted


def apply_batch(state, batch) -> dict:
    """Apply one batch (an opened payload) to `state` atomically: on any problem nothing changes and ReplayError is raised."""
    m = meta(batch)
    full = m["kind"] == "full"
    state.execute("BEGIN")
    try:
        if full:
            for (t,) in state.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
                if t not in INTERNAL:
                    state.execute(f"DROP TABLE {_q(t)}")
            if state.execute("SELECT 1 FROM sqlite_master WHERE name = '_vault_files'").fetchone():
                state.execute("DELETE FROM _vault_files")
        changed = removed = 0
        for name, keys_json in batch.execute("SELECT name, key_columns FROM _vault_tables").fetchall():
            _create_like(state, batch, name)
            keys = json.loads(keys_json)
            state.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {_q('ux_' + name)} ON {_q(name)} ({', '.join(_q(k) for k in keys)})")
            cols = _columns(batch, name)
            have = _columns(state, name)
            for c, kind in [(r[1], r[2]) for r in batch.execute(f"PRAGMA table_info({_q(name)})")]:
                if c not in have:                      # a column added since: empty in the rows that are already here
                    state.execute(f"ALTER TABLE {_q(name)} ADD COLUMN {_q(c)} {kind}")
            rows = batch.execute(f"SELECT * FROM {_q(name)}").fetchall()  # nosec B608 - only table/column names from the authenticated data, always quoted
            state.executemany(f"INSERT OR REPLACE INTO {_q(name)} ({', '.join(_q(c) for c in cols)}) VALUES ({', '.join('?' * len(cols))})", rows)
            changed += len(rows)
            for (rk,) in batch.execute("SELECT row_key FROM _vault_tombstones WHERE table_name = ?", (name,)).fetchall():
                vals = json.loads(rk)
                if len(vals) != len(keys):
                    raise ReplayError(f"{name}: a removal does not match the table's key")
                state.execute(f"DELETE FROM {_q(name)} WHERE " + " AND ".join(f"{_q(k)} = ?" for k in keys), vals)  # nosec B608 - only table/column names from the authenticated data, always quoted
                removed += 1
        # the photo/document index: new entries replace older ones for the same attachment; entries of removed attachments go
        _create_like(state, batch, "_vault_files")
        for source, key in batch.execute("SELECT source, attachment_key FROM _vault_files").fetchall():
            state.execute("DELETE FROM _vault_files WHERE source = ? AND attachment_key = ?", (source, key))
        n_cols = len(list(batch.execute("PRAGMA table_info(_vault_files)")))
        state.executemany(f"INSERT INTO _vault_files VALUES ({', '.join('?' * n_cols)})", batch.execute("SELECT * FROM _vault_files").fetchall())  # nosec B608 - only table/column names from the authenticated data, always quoted
        for src in ATTACHMENT_SOURCES:
            if state.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (src,)).fetchone():
                state.execute(f"DELETE FROM _vault_files WHERE source = ? AND attachment_key NOT IN (SELECT attachment_key FROM {_q(src)})", (src,))  # nosec B608 - only table/column names from the authenticated data, always quoted
        for t in ("_vault_meta", "_vault_tables", "_vault_columns", "_vault_manifest"):    # the newest batch's description wins
            if batch.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (t,)).fetchone():
                _copy_internal(state, batch, t)
        if batch.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = '_vault_packs'").fetchone():
            _create_like(state, batch, "_vault_packs")                    # which uploaded pack is which (by checksum), accumulated over batches
            if full:
                state.execute("DELETE FROM _vault_packs")
            for b_no, pack in batch.execute("SELECT batch_no, pack FROM _vault_packs").fetchall():
                state.execute("DELETE FROM _vault_packs WHERE batch_no = ? AND pack = ?", (b_no, pack))
            state.executemany("INSERT INTO _vault_packs VALUES (?,?,?,?)", batch.execute("SELECT * FROM _vault_packs").fetchall())
        _verify(state, batch)
        state.execute("COMMIT")
    except Exception:
        state.execute("ROLLBACK")
        raise
    return {"batch_no": int(m["batch_no"]), "kind": m["kind"], "rows_applied": changed, "rows_removed": removed}


def replay(payloads) -> tuple:
    """payloads: list of decrypted batch payload bytes. Returns (state database, report)."""
    batches = []
    for p in payloads:
        con = load(p)
        batches.append((int(meta(con)["batch_no"]), con))
    batches.sort(key=lambda b: b[0])
    state = sqlite3.connect(":memory:", isolation_level=None)
    head, applied, skipped, seen = 0, [], [], {}
    for n, con in batches:
        sig = tuple(con.execute("SELECT name, row_count, digest FROM _vault_tables ORDER BY name").fetchall())
        if n in seen:
            if seen[n] != sig:
                raise ReplayError(f"batch {n} was uploaded twice with different content")
            skipped.append(n)
            continue
        seen[n] = sig
        if n <= head:
            skipped.append(n)
            continue
        m = meta(con)
        if m["kind"] == "delta" and int(m["base_batch"]) > head:
            raise GapError(f"batch {n} was built on batch {m['base_batch']}, but only batch {head} has been applied: "
                           f"a batch is missing, upload it first")
        apply_batch(state, con)
        head = n
        applied.append(n)
    return state, {"head": head, "applied": applied, "skipped": skipped}
