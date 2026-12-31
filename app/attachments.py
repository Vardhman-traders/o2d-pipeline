"""Photos attached to an order at dispatch or receiving. The image bytes live in Cloudflare R2 (S3 compatible); the
database only keeps the object key and who/when. Nothing is public: the API checks the person may see the order
(same rule as the order screens), then hands out a short-lived signed link.

Switched on by four environment variables on the web service. Without them the screens simply hide the photo box:
    R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET
"""
import hashlib
import logging
import os
import uuid
from zoneinfo import ZoneInfo

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from starlette.concurrency import run_in_threadpool

from . import access, db, roles

IST = ZoneInfo("Asia/Kolkata")
log = logging.getLogger("o2d.photos")
router = APIRouter(prefix="/o2d", tags=["o2d-photos"])
ANY_VIEWER = access.require_page(*access.ORDER_PAGES)   # whoever can see the order lists can see its photos

MAX_BYTES = 8 * 1024 * 1024          # the screens shrink photos first; this only stops abuse
MAX_PER_KIND = 5                     # photos per order and kind
LINK_SECONDS = 600
EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/heic": "heic"}
ORDER_DOC_TYPES = {**EXT, "application/pdf": "pdf"}   # what may be attached to an order: a photo of the challan, or its PDF (read by doc_check)
DUPLICATE_CHECKED = {"decor", "purchase", "challan"}   # modules where the same picture twice is a wrong photo
PDF_MODULES = {"decor", "challan"}   # modules whose documents (challans) may also be a PDF
# which O2D pages may attach / see each kind of photo
UPLOAD_PAGES = {"dispatch": ("o2d_shop_dispatch", "o2d_godown_dispatch"),
                "receiving": ("o2d_receiving", "o2d_shop_dispatch")}

_client = None


def configured() -> bool:
    return all(os.environ.get(k) for k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"))


def storage():
    """The S3 client for R2 (created once). Tests replace it with a fake via set_storage()."""
    global _client
    if _client is None:
        import boto3
        from botocore.config import Config
        _client = boto3.client(
            "s3", endpoint_url=f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
            aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"], aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
            region_name="auto", config=Config(signature_version="s3v4", retries={"max_attempts": 3}))
    return _client


def set_storage(client):
    global _client
    _client = client


def _bucket() -> str:
    return os.environ["R2_BUCKET"]


def _visible_order(user, sl_no: int) -> dict:
    from . import main
    try:
        return main.get_order(sl_no, archived=None, user=user)  # 404 when missing or not theirs
    except HTTPException:
        if not access.can_use(user, "o2d_manage"):
            raise
        return main.get_order(sl_no, archived=True, user=user)  # an admin / order manager works on archived orders too


def _may_upload(user, kind: str) -> bool:
    return bool(access.effective_pages(user) & set(UPLOAD_PAGES[kind]))


def duplicate_check_on() -> bool:
    """The same picture attached twice is refused (a wrong photo). VT_PHOTO_DUPLICATE_CHECK=off switches it off (the tests reuse one picture)."""
    return os.environ.get("VT_PHOTO_DUPLICATE_CHECK", "on").lower() != "off"


def _order_duplicate(cur, sha: str, order_key: int) -> str | None:
    """A sentence naming the OTHER order this exact picture is already attached to, or None."""
    cur.execute("SELECT o.sl_no, o.dc_inv_no FROM order_attachments a JOIN fact_orders o ON o.order_key = a.order_key "
                "WHERE a.sha256 = %s AND a.order_key <> %s ORDER BY a.attachment_key DESC LIMIT 1", (sha, order_key))
    r = cur.fetchone()
    if not r:
        return None
    return (f"This photo is already attached to another order (Sl {r['sl_no']}" + (f", DC / Inv {r['dc_inv_no']}" if r["dc_inv_no"] else "") +
            "). It looks like the wrong photo - please attach the right one.")


def save_photo(user, sl_no: int, kind: str, data: bytes, content_type: str) -> dict:
    order = _visible_order(user, sl_no)
    sha = hashlib.sha256(data).hexdigest()
    msg = None
    if duplicate_check_on():
        with db.cursor() as cur:
            msg = _order_duplicate(cur, sha, order["order_key"])
    if msg:
        raise HTTPException(409, msg)
    key = f"orders/{order['order_key']}/{kind}/{uuid.uuid4().hex}.{ORDER_DOC_TYPES[content_type]}"
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM order_attachments WHERE order_key = %s AND kind = %s",
                    (order["order_key"], kind))
        if cur.fetchone()["n"] >= MAX_PER_KIND:
            raise HTTPException(409, f"At most {MAX_PER_KIND} {kind} photos per order.")
    storage().put_object(Bucket=_bucket(), Key=key, Body=data, ContentType=content_type)
    try:
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO order_attachments (order_key, kind, object_key, content_type, size_bytes, "
                "uploaded_by_key, uploaded_by, sha256) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING attachment_key",
                (order["order_key"], kind, key, content_type, len(data), user["user_key"],
                 user.get("display_name") or user["username"], sha))
            return {"id": cur.fetchone()["attachment_key"], "orderKey": order["order_key"]}
    except Exception:
        try:  # don't leave an orphan object behind
            storage().delete_object(Bucket=_bucket(), Key=key)
        except Exception:
            log.exception("could not remove orphaned photo %s", key)
        raise


def photo_counts(order_keys: list[int]) -> dict[int, int]:
    """order_key -> how many photos it has (for the camera badge on the lists). Needs no storage access."""
    if not order_keys:
        return {}
    with db.cursor() as cur:
        cur.execute("SELECT order_key, count(*) AS n FROM order_attachments WHERE order_key = ANY(%s) GROUP BY order_key", (list(order_keys),))
        return {r["order_key"]: r["n"] for r in cur.fetchall()}


WHATSAPP_LINK_SECONDS = 7 * 24 * 3600     # the longest a private-storage link may live: a WhatsApp message is read later than a screen is


def photo_links(order_key: int, kind: str, seconds: int = WHATSAPP_LINK_SECONDS) -> list[str]:
    """Download links for an order's photos of one kind (for a WhatsApp message). Nothing without photo storage or photos."""
    if not configured():
        return []
    with db.cursor() as cur:
        cur.execute("SELECT object_key FROM order_attachments WHERE order_key = %s AND kind = %s ORDER BY uploaded_at", (order_key, kind))
        keys = [r["object_key"] for r in cur.fetchall()]
    return [storage().generate_presigned_url("get_object", Params={"Bucket": _bucket(), "Key": k}, ExpiresIn=seconds) for k in keys]


def list_photos(user, sl_no: int) -> list[dict]:
    order = _visible_order(user, sl_no)
    with db.cursor() as cur:
        cur.execute("SELECT attachment_key, kind, object_key, content_type, size_bytes, uploaded_by, uploaded_at "
                    "FROM order_attachments WHERE order_key = %s ORDER BY uploaded_at", (order["order_key"],))
        rows = cur.fetchall()
    out = []
    for r in rows:
        url = storage().generate_presigned_url(
            "get_object", Params={"Bucket": _bucket(), "Key": r["object_key"]}, ExpiresIn=LINK_SECONDS)
        out.append({"id": r["attachment_key"], "kind": r["kind"], "url": url, "contentType": r["content_type"], "uploadedBy": r["uploaded_by"] or "",
                    "uploadedAt": r["uploaded_at"].isoformat(), "size": r["size_bytes"]})
    return out


@router.post("/orders/{sl_no}/photos")
async def upload_photo(sl_no: int, request: Request, background: BackgroundTasks, kind: str = Query(pattern="^(dispatch|receiving)$"),
                       user=Depends(ANY_VIEWER)):
    """Body is the raw file (Content-Type image/jpeg|png|webp|heic, or application/pdf) - no multipart needed. Once saved, the file is read in the
    background for the PERFECT check (doc_check)."""
    if not configured():
        raise HTTPException(503, "Photo storage is not set up yet. Ask the administrator.")
    if not access.can_use(user, "o2d_manage"):   # an admin / order manager adds photos from All orders > Edit, whatever the stage
        if not _may_upload(user, kind):
            raise HTTPException(403, access.NO_ACCESS_MESSAGE)
        access.require_edit(user, *UPLOAD_PAGES[kind])
    ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if ctype not in ORDER_DOC_TYPES:
        raise HTTPException(415, "The file must be a JPEG, PNG, WebP or HEIC photo, or a PDF.")
    if int(request.headers.get("content-length") or 0) > MAX_BYTES:
        raise HTTPException(413, "Photo is too large (8 MB maximum).")
    data = await request.body()
    if not data or len(data) > MAX_BYTES:
        raise HTTPException(413 if data else 422, "Photo is too large (8 MB maximum)." if data else "Empty photo.")
    res = await run_in_threadpool(save_photo, user, sl_no, kind, data, ctype)
    from . import doc_check
    background.add_task(doc_check.check_after_upload, res["orderKey"], res["id"], user)
    return {"ok": True, "success": True, "id": res["id"]}


@router.get("/orders/{sl_no}/photos")
def order_photos(sl_no: int, user=Depends(ANY_VIEWER)):
    if not configured():
        return {"ok": True, "enabled": False, "photos": []}
    return {"ok": True, "enabled": True, "photos": list_photos(user, sl_no)}


@router.delete("/orders/{sl_no}/photos/{attachment_key}")
def delete_photo(sl_no: int, attachment_key: int, admin=Depends(ANY_VIEWER)):
    """The admin or a person given "Manage orders" at the level "Manage + delete" (the All orders details): remove one photo of an order - the record and the stored file. Recorded in the admin audit log."""
    from .admin import audit
    if not access.can_delete_orders(admin):
        raise HTTPException(403, "Only an admin, or someone given \"Manage orders: Manage + delete\", can delete a photo.")
    order = _visible_order(admin, sl_no)
    with db.cursor() as cur:
        cur.execute("DELETE FROM order_attachments WHERE attachment_key = %s AND order_key = %s RETURNING kind, object_key, uploaded_by",
                    (attachment_key, order["order_key"]))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "Photo not found.")
        audit(cur, admin, "order.photo_delete", f"Sl {sl_no}", {"kind": row["kind"], "uploaded_by": row["uploaded_by"]})
    if configured():
        try:
            storage().delete_object(Bucket=_bucket(), Key=row["object_key"])
        except Exception:   # the record is gone; a stray file in storage is harmless and logged
            log.exception("could not remove photo file %s", row["object_key"])
    return {"ok": True}


# ------------------------------------------------------------------ generic files for the other modules
# (Delegation task proofs, Purchase invoice photos, ...). Same storage, same signed links, but any module/record.
def put_file(module: str, record_key: int, kind: str, user, data: bytes, content_type: str) -> int:
    ext = EXT.get(content_type) or ("pdf" if content_type == "application/pdf" and module in PDF_MODULES else None)
    if not ext:
        raise HTTPException(415, "Photo must be a JPEG, PNG, WebP or HEIC image." + (" (A PDF is also fine here.)" if module in PDF_MODULES else ""))
    if not data or len(data) > MAX_BYTES:
        raise HTTPException(413, "Photo is too large (8 MB maximum)." if data else "Empty photo.")
    sha = hashlib.sha256(data).hexdigest()
    if module in DUPLICATE_CHECKED and duplicate_check_on():
        with db.cursor() as cur:
            cur.execute("SELECT uploaded_at FROM file_attachment WHERE module = %s AND sha256 = %s ORDER BY attachment_key DESC LIMIT 1", (module, sha))
            earlier = cur.fetchone()
        if earlier:
            raise HTTPException(409, "This photo was already uploaded on " + earlier["uploaded_at"].astimezone(IST).strftime("%d-%m-%Y %H:%M") +
                                ". It looks like the wrong photo - please attach the right one.")
    key = f"{module}/{record_key}/{uuid.uuid4().hex}.{ext}"
    storage().put_object(Bucket=_bucket(), Key=key, Body=data, ContentType=content_type)
    try:
        with db.cursor() as cur:
            cur.execute("INSERT INTO file_attachment (module, record_key, kind, object_key, content_type, size_bytes, uploaded_by_key, sha256) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING attachment_key",
                        (module, record_key, kind, key, content_type, len(data), user["user_key"], sha))
            return cur.fetchone()["attachment_key"]
    except Exception:
        try:
            storage().delete_object(Bucket=_bucket(), Key=key)
        except Exception:
            log.exception("could not remove orphaned file %s", key)
        raise


def put_data_url(module: str, record_key: int, kind: str, user, data_url: str) -> int:
    """A browser 'data:image/jpeg;base64,...' string (what the old screens sent) -> stored file."""
    import base64
    import re
    m = re.match(r"^data:([\w/+.-]+);base64,(.*)$", data_url or "", re.S)
    if not m:
        raise HTTPException(422, "That is not a photo.")
    try:
        data = base64.b64decode(m.group(2), validate=False)
    except Exception:
        raise HTTPException(422, "That is not a photo.")
    return put_file(module, record_key, kind, user, data, m.group(1).lower())


def file_urls(module: str, record_keys: list[int], kind: str | None = None) -> dict[int, list[str]]:
    """record_key -> signed links (newest last). Empty when storage is not configured."""
    if not record_keys or not configured():
        return {}
    with db.cursor() as cur:
        cur.execute("SELECT record_key, object_key FROM file_attachment WHERE module = %s AND record_key = ANY(%s) "
                    "AND (%s::text IS NULL OR kind = %s) ORDER BY attachment_key", (module, list(record_keys), kind, kind))
        rows = cur.fetchall()
    out: dict[int, list[str]] = {}
    for r in rows:
        url = storage().generate_presigned_url("get_object", Params={"Bucket": _bucket(), "Key": r["object_key"]}, ExpiresIn=LINK_SECONDS)
        out.setdefault(r["record_key"], []).append(url)
    return out
