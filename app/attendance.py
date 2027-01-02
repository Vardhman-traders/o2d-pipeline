"""Attendance module: employees check in and out from their phone (GPS spot + photo), the owner sees the day, the month, salary,
advances and streaks. This replaces the Google Apps Script "Attendance" project; both pages are the original ones.

How it works:
  - Two sets of calls, both "one call per button" (POST .../rpc {action, args}), named exactly like the script's functions:
      /attendance/public/rpc  what an employee does on the check-in page: pick own name, check location, check in / out, see own
                              salary after the PIN. Open to anyone with the link (as before) while Setup > Module settings
                              "Employee page open to anyone with the link" is 1; set it to 0 and the page needs a portal sign-in.
      /attendance/owner/rpc   the owner dashboard: today, reports, salary, advances, PINs, employees. Needs the page access
                              "Attendance - Owner dashboard" (the old OWNER_PASSWORD / MASTER_PASSWORD no longer exist).
  - the rules are Setup, not code: the Godown / Shop spots and radius (Setup > Dropdown values), the late / half-day / absent times,
    the 8 PM auto check-out time, the weekly-off day and the 30 base salary days (Setup > Module settings), who gets no WhatsApp
    message (employee list), and the message wording and group (Setup > WhatsApp);
  - an employee's salary PIN is kept hashed. Five wrong tries lock it for fifteen minutes (both numbers are settings). The owner
    can set or reset a PIN but can never read one;
  - WhatsApp messages (check-in, check-out, 8 PM summary) are sent right after the check-in / check-out and retried every five
    minutes for today's entries that did not go out; a background job also does the auto check-out once a day after 9 PM.
"""
import hashlib
import hmac
import logging
import math
import os
import threading
import time as _time
from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg2.extras import Json
from pydantic import BaseModel, ConfigDict

from . import access, attachments, auth, daily_reports, db, face_match, module_admin, modcommon as mc, whatsapp

log = logging.getLogger("attendance")
router = APIRouter(prefix="/attendance", tags=["attendance"])
OWNER_PAGE = "att_owner"
JS_DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
MONTHS_SHORT = [m[:3] for m in MONTHS]
WA = {"IN_PENDING": "IN Pending", "IN_SENT": "IN Sent", "OUT_PENDING": "OUT Pending", "BOTH_PENDING": "IN+OUT Pending",
      "DONE": "Done", "AUTO_DONE": "Done (Auto)", "SKIPPED": "Skipped (No WA)"}
AUTO_RUN_LOCK = 7004


# ------------------------------------------------------------------ rules (Setup > Module settings)
class Rules:
    """The numbers the script kept as constants, read once per request from Setup."""
    def __init__(self):
        spec = {s["key"]: s for s in module_admin.SETTINGS}
        val = lambda k: module_admin.setting_value(spec[k])  # noqa: E731
        mins = lambda k: self._minutes(str(val(k)), str(spec[k]["default"]))  # noqa: E731
        self.late_after = mins("att_late_after")
        self.half_checkin = mins("att_half_day_checkin")
        self.absent_before = mins("att_absent_before")
        self.half_before = mins("att_half_day_before")
        self.full_until = mins("att_full_day_until")
        self.auto_out = mins("att_auto_checkout_time")
        self.auto_out_text = f"{self.auto_out // 60:02d}:{self.auto_out % 60:02d}"
        self.auto_run_at = mins("att_auto_run_time")
        self.earliest_in = mins("att_earliest_checkin")
        self.latest_out = mins("att_latest_checkout")
        self.off_day = int(val("att_weekly_off_day"))
        self.base_days = int(val("att_salary_base_days"))
        self.link_on = int(val("att_employee_link_on")) == 1
        self.pin_attempts = int(val("att_pin_max_attempts"))
        self.pin_lock_minutes = int(val("att_pin_lock_minutes"))
        self.face_on = int(val("att_face_check_on")) == 1
        self.face_threshold = float(val("att_face_threshold"))
        self.device_check_on = int(val("att_device_check_on")) == 1

    @staticmethod
    def _minutes(text: str, default: str) -> int:
        try:
            h, m = text.split(":")
            return int(h) * 60 + int(m)
        except (ValueError, AttributeError):
            h, m = default.split(":")
            return int(h) * 60 + int(m)

    def punch_window_error(self, kind: str, now: datetime) -> str | None:
        """A sentence when a self check-in is before the earliest time / a self check-out is after the latest time set in Setup, else None."""
        mins = now.hour * 60 + now.minute
        fmt = lambda m: datetime(2000, 1, 1, m // 60, m % 60).strftime("%I:%M %p").lstrip("0")  # noqa: E731
        if kind == "in" and mins < self.earliest_in:
            return f"Check-in opens at {fmt(self.earliest_in)}. Please try again then."
        if kind == "out" and mins > self.latest_out:
            return f"Check-out closed at {fmt(self.latest_out)}. Please ask the admin to correct your attendance."
        return None

    # --- the classification rules, exactly as the script had them
    def checkin_status(self, in_min: int) -> str:
        if in_min >= self.half_checkin:
            return "Half Day"
        if in_min >= self.late_after:
            return "Late"
        return "Present"

    def final_status(self, in_min: int, out_min: int) -> str:
        if out_min < self.absent_before:
            return "Absent"
        if out_min < self.half_before:
            return "Half Day"
        if out_min <= self.full_until:
            if in_min >= self.half_checkin:
                return "Half Day"
            return "Late" if in_min >= self.late_after else "Present"
        return "Late" if in_min >= self.late_after else "Present"

    def resolve(self, final: str | None, in_min: int | None) -> str:
        """An 'Incomplete' day counts as an auto check-out at the auto time (so salary, reports and streaks agree)."""
        st = (final or "").strip()
        if st and st != "Incomplete":
            return st
        return self.final_status(in_min, self.auto_out) if in_min is not None else "Incomplete"

    def js_dow(self, d: date) -> int:
        return (d.weekday() + 1) % 7

    def is_off(self, d: date) -> bool:
        return self.js_dow(d) == self.off_day


def _mins(t: time | None) -> int | None:
    return t.hour * 60 + t.minute if t else None


def _hhmm(t: time | None) -> str:
    return t.strftime("%H:%M") if t else ""


def _to12h(hhmm: str) -> str:
    try:
        h, m = (int(x) for x in str(hhmm).split(":")[:2])
    except ValueError:
        return hhmm or "—"
    return f"{(h % 12) or 12:02d}:{m:02d} {'PM' if h >= 12 else 'AM'}"


def _hours(in_min: int | None, out_min: int | None) -> tuple[str, int | None]:
    if in_min is None or out_min is None or out_min - in_min < 0:
        return "—", None
    d = out_min - in_min
    return f"{d // 60}h {d % 60:02d}m", d


def _hours_text(minutes: int | None) -> str:
    return "—" if minutes is None else f"{minutes // 60}h {minutes % 60:02d}m"


def _round(x: float) -> int:
    return int(math.floor(x + 0.5))   # JavaScript's Math.round (halves go up)


def _now() -> datetime:
    return datetime.now(mc.IST)


def _dmy(d: date) -> str:
    return d.strftime("%d-%m-%Y")


# ------------------------------------------------------------------ employees, places
def _find_employee(cur, name, active_only=True) -> dict | None:
    cur.execute("SELECT * FROM dim_att_employee WHERE lower(btrim(employee_name)) = lower(btrim(%s))" +
                (" AND is_active" if active_only else ""), (str(name or ""),))
    return cur.fetchone()


def _haversine(lat1, lng1, lat2, lng2) -> float:
    r, f1, f2 = 6371000, math.radians(lat1), math.radians(lat2)
    df, dl = math.radians(lat2 - lat1), math.radians(lng2 - lng1)
    a = math.sin(df / 2) ** 2 + math.cos(f1) * math.cos(f2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def allowed_place_keys(cur, emp_key: int | None) -> list[int]:
    """The work places this employee is tagged to (Attendance owner dashboard > Employees). Empty = any work place."""
    if not emp_key:
        return []
    cur.execute("SELECT location_key FROM att_employee_location WHERE employee_key = %s", (emp_key,))
    return [r["location_key"] for r in cur.fetchall()]


ANYWHERE = "Anywhere (no fixed work place)"


def check_location(cur, lat, lng, emp_key: int | None = None) -> dict:
    """Nearest work place whose own radius contains the phone.

    An employee tagged to particular work places can only mark from those: standing at another work place (or anywhere else)
    gives 'wrong_location' with a sentence naming where they may mark from or 'out_of_range' with every distance.
    An employee with NO work place set may mark from anywhere: status 'ok', site ANYWHERE, location_key None, anywhere True
    (a phone position is still required, so every mark carries where it was made)."""
    try:
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError):
        return {"status": "error", "msg": "Location not received. Allow location access and try again."}
    cur.execute("SELECT * FROM dim_att_location ORDER BY sort_order, location_key")
    places = [(p, _haversine(lat, lng, float(p["latitude"]), float(p["longitude"]))) for p in cur.fetchall()]
    allowed = allowed_place_keys(cur, emp_key)
    if not places:
        if not allowed:   # nothing is set up and nobody is tied to a place: the phone's position is all there is to go on
            return {"status": "ok", "site": ANYWHERE, "dist": None, "location_key": None, "icon": "📍", "anywhere": True}
        return {"status": "error", "msg": "No work location is set up. Ask the administrator (Setup > Dropdown values)."}
    inside = [(p, d) for p, d in places if d <= p["radius_m"]]
    out: dict = {"radius": max(p["radius_m"] for p, _ in places)}
    for p, d in places:   # the page shows the two spots as "Godown" / "Shop"
        out["dist" + p["location_name"].strip().title().replace(" ", "")] = _round(d)
    if allowed:
        mine = [(p, d) for p, d in places if p["location_key"] in allowed]
        if mine and not any(p["location_key"] in allowed for p, _ in inside):
            names = [p["location_name"] for p, _ in mine]
            at = min(inside, key=lambda x: x[1])[0]["location_name"] if inside else None
            where = f"You are at {at}, which is not one of your work places." if at else "You are not at any of your work places."
            near, near_d = min(mine, key=lambda x: x[1])
            return {**out, "status": "wrong_location", "site": near["location_name"], "dist": _round(near_d), "allowed": names,
                    "msg": f"Attendance can only be marked from {' or '.join(names)}. {where}"}
        if mine:
            inside = [(p, d) for p, d in inside if p["location_key"] in allowed]
    if inside:
        p, d = min(inside, key=lambda x: x[1])
        return {**out, "status": "ok", "site": p["location_name"], "dist": _round(d), "location_key": p["location_key"], "icon": p["icon"]}
    p, d = min(places, key=lambda x: x[1])
    if not allowed:   # no work place is set for this person: they may mark from anywhere (the row records no work place)
        return {**out, "status": "ok", "site": ANYWHERE, "dist": _round(d), "location_key": None, "icon": "📍", "anywhere": True}
    return {**out, "status": "out_of_range", "site": p["location_name"], "dist": _round(d)}


# ------------------------------------------------------------------ WhatsApp
def _wa_ok(code: int, body: str) -> bool:
    return whatsapp.reply_ok(code, body)


def _log_wa(kind: str, name: str, code, ok: bool, body: str):
    try:
        with db.cursor() as cur:
            cur.execute("INSERT INTO att_wa_log (kind, employee_name, http_code, ok, response) VALUES (%s, %s, %s, %s, %s)",
                        (kind, name, code if isinstance(code, int) else None, ok, (body or "")[:500]))
    except Exception:
        log.exception("could not write the WhatsApp log")


def _send(alert_key: str, values: dict, kind: str, name: str, logs: list | None = None) -> str:
    """'sent' | 'failed' | 'off' (the alert is switched off in Setup). Every attempt is logged. A caller that is holding a database
    connection passes `logs` and writes the entries itself once the connection is back: logging here would need a second one."""
    note = _log_wa if logs is None else (lambda *entry: logs.append(entry))
    try:
        out = whatsapp.send_alert(alert_key, values, post=whatsapp._http_post)   # looked up now, so tests can swap the sender
    except Exception as exc:
        note(kind, name, None, False, f"EXCEPTION: {exc}")
        return "failed"
    if out.get("skipped"):
        if "switched off" in out["reason"]:
            return "off"
        note(kind, name, None, False, out["reason"])
        return "failed"
    ok = _wa_ok(out.get("code"), out.get("body", ""))
    note(kind, name, out.get("code"), ok, out.get("body", ""))
    return "sent" if ok else "failed"


ROW_SQL = """SELECT a.*, e.employee_name, e.skip_whatsapp, l.location_name, l.icon
             FROM fact_attendance a JOIN dim_att_employee e ON e.employee_key = a.employee_key
             LEFT JOIN dim_att_location l ON l.location_key = a.location_key"""


def _in_values(r: dict, rules: Rules) -> dict:
    st = rules.checkin_status(_mins(r["check_in_time"]))
    return {"icon": {"Present": "🟢", "Late": "🟡"}.get(st, "🟠"), "name": r["employee_name"], "time": _to12h(_hhmm(r["check_in_time"])),
            "status": st, "site_icon": r["icon"] or "📍", "site": r["location_name"] or "Anywhere",
            "dist": f" ({r['distance_m']}m)" if r["distance_m"] is not None else "", "date": r["work_date"].strftime("%d %b %Y")}


def _out_values(r: dict) -> dict:
    return {"name": r["employee_name"], "check_in": _to12h(_hhmm(r["check_in_time"])), "check_out": _to12h(_hhmm(r["check_out_time"])),
            "hours": _hours_text(r["hours_worked_min"]), "final_status": r["final_status"],
            "by_line": "🙋 *Checkout by:* Owner (Manual)\n" if r["checkout_source"] == "Manual (Owner)" else "",
            "date": r["work_date"].strftime("%d %b %Y")}


# The row stays locked (and its connection checked out) while the WhatsApp call is out, up to 10 s each. A rush of check-ins used to
# put one such call per request on the pool, and each then asked for a second connection to log it: with every connection held by a
# waiting sender, nothing could finish until the 10 s wait ran out - "connection pool exhausted" for the whole site. So only a few
# sends may be in flight; any other caller gets 'busy' and the five-minute retry sends its message.
_WA_SLOTS = threading.BoundedSemaphore(3)
WA_SLOT_WAIT_S = 2


def process_wa_row(attendance_key: int) -> dict:
    """Send what is pending for one attendance row. One at a time per row (a second caller gets 'busy', never a double message)."""
    if not _WA_SLOTS.acquire(timeout=WA_SLOT_WAIT_S):
        return {"status": "busy"}
    logs: list = []
    try:
        return _process_wa_row(attendance_key, logs)
    finally:
        _WA_SLOTS.release()
        for entry in logs:   # the row's connection is back in the pool by now
            _log_wa(*entry)


def _process_wa_row(attendance_key: int, logs: list) -> dict:
    rules = Rules()
    with db.cursor() as cur:
        cur.execute(ROW_SQL + " WHERE a.attendance_key = %s FOR UPDATE OF a SKIP LOCKED", (attendance_key,))
        r = cur.fetchone()
        if r is None:
            return {"status": "busy"}
        st = (r["wa_status"] or "").strip()
        need_in, need_out = st in (WA["IN_PENDING"], WA["BOTH_PENDING"]), st in (WA["OUT_PENDING"], WA["BOTH_PENDING"])
        if not need_in and not need_out:
            return {"status": "nothing", "waStatus": st}
        if r["skip_whatsapp"]:
            cur.execute("UPDATE fact_attendance SET wa_status = %s WHERE attendance_key = %s", (WA["SKIPPED"], attendance_key))
            return {"status": "nothing", "waStatus": WA["SKIPPED"]}
        if need_in:
            res = _send("att_checkin", _in_values(r, rules), "CHECK-IN", r["employee_name"], logs)
            if res == "failed":
                return {"status": "failed", "waStatus": st}
            st = WA["OUT_PENDING"] if need_out else WA["IN_SENT"]
            cur.execute("UPDATE fact_attendance SET wa_status = %s WHERE attendance_key = %s", (st, attendance_key))
        if need_out:
            res = _send("att_checkout", _out_values(r), "CHECK-OUT", r["employee_name"], logs)
            if res == "failed":
                cur.execute("UPDATE fact_attendance SET wa_status = %s WHERE attendance_key = %s", (WA["OUT_PENDING"], attendance_key))
                return {"status": "failed", "waStatus": WA["OUT_PENDING"]}
            st = WA["DONE"]
            cur.execute("UPDATE fact_attendance SET wa_status = %s WHERE attendance_key = %s", (st, attendance_key))
        return {"status": "sent", "waStatus": st}


def process_pending_whatsapp() -> dict:
    today = mc.today_ist()
    with db.cursor() as cur:
        cur.execute("SELECT attendance_key FROM fact_attendance WHERE work_date = %s AND wa_status IN (%s, %s, %s) ORDER BY attendance_key LIMIT 100",
                    (today, WA["IN_PENDING"], WA["OUT_PENDING"], WA["BOTH_PENDING"]))
        keys = [r["attendance_key"] for r in cur.fetchall()]
    sent = failed = 0
    for k in keys:
        res = process_wa_row(k)["status"]
        sent += res == "sent"
        failed += res == "failed"
    return {"sent": sent, "failed": failed}


def _next_wa_after_checkout(current: str | None) -> str:
    return WA["BOTH_PENDING"] if (current or "").strip() in (WA["IN_PENDING"], WA["BOTH_PENDING"]) else WA["OUT_PENDING"]


# ------------------------------------------------------------------ photos
def _store_photo(attendance_key: int, kind: str, data_url: str) -> int | None:
    """Keep the check-in / check-out photo; without storage (or on a bad file) the attendance still counts, just without a photo."""
    if not data_url or not attachments.configured():
        return None
    if not data_url.startswith("data:"):
        data_url = "data:image/jpeg;base64," + data_url
    try:
        return attachments.put_data_url("attendance", attendance_key, kind, {"user_key": None}, data_url)
    except HTTPException:
        return None
    except Exception:
        log.exception("attendance photo upload failed")
        return None


def _photo_url(attachment_key: int | None) -> str:
    if not attachment_key or not attachments.configured():
        return ""
    with db.cursor() as cur:
        cur.execute("SELECT object_key FROM file_attachment WHERE attachment_key = %s", (attachment_key,))
        r = cur.fetchone()
    if not r:
        return ""
    return attachments.storage().generate_presigned_url("get_object", Params={"Bucket": attachments._bucket(), "Key": r["object_key"]},
                                                        ExpiresIn=attachments.LINK_SECONDS)


# ------------------------------------------------------------------ the employee page (public)
_ELIGIBLE = "u.role NOT IN ('admin', 'legacy') AND u.password_hash <> %s"
_sync_at = 0.0


def sync_members(force: bool = False) -> None:
    """Keep the attendance employee list in step with the portal members: a member with the same name is linked to the existing
    employee, any other member is added, a renamed member renames the employee, a disabled member is made inactive. A member whose
    employee was deleted for good (attendance_excluded) is not added back. At most every 5 s."""
    global _sync_at
    if not force and _time.time() - _sync_at < 5:
        return
    _sync_at = _time.time()
    d = auth.DISABLED_HASH
    with db.cursor() as cur:
        cur.execute(f"""UPDATE dim_att_employee e SET user_key = u.user_key, is_active = true FROM dim_user u
                        WHERE e.user_key IS NULL AND NOT u.attendance_excluded AND {_ELIGIBLE} AND lower(btrim(e.employee_name)) = lower(btrim(u.display_name))
                          AND NOT EXISTS (SELECT 1 FROM dim_att_employee x WHERE x.user_key = u.user_key)""", (d,))
        cur.execute(f"""INSERT INTO dim_att_employee (employee_name, role_title, user_key)
                        SELECT DISTINCT ON (lower(btrim(u.display_name))) left(btrim(u.display_name), 100), initcap(replace(u.role, '_', ' ')), u.user_key
                        FROM dim_user u WHERE {_ELIGIBLE} AND NOT u.attendance_excluded AND btrim(u.display_name) <> ''
                          AND NOT EXISTS (SELECT 1 FROM dim_att_employee x WHERE x.user_key = u.user_key)
                          AND NOT EXISTS (SELECT 1 FROM dim_att_employee x WHERE lower(btrim(x.employee_name)) = lower(btrim(u.display_name)))
                        ORDER BY lower(btrim(u.display_name)), u.user_key""", (d,))
        cur.execute("""UPDATE dim_att_employee e SET employee_name = left(btrim(u.display_name), 100) FROM dim_user u
                       WHERE e.user_key = u.user_key AND e.employee_name <> left(btrim(u.display_name), 100) AND btrim(u.display_name) <> ''
                         AND NOT EXISTS (SELECT 1 FROM dim_att_employee x WHERE x.employee_key <> e.employee_key
                                         AND lower(btrim(x.employee_name)) = lower(btrim(u.display_name)))""")
        cur.execute("""UPDATE dim_att_employee e SET is_active = false FROM dim_user u
                       WHERE e.user_key = u.user_key AND e.is_active AND (u.password_hash = %s OR u.role = 'legacy')""", (d,))


def get_employees(rules=None) -> list[dict]:
    sync_members()
    with db.cursor() as cur:
        cur.execute("SELECT employee_name, role_title FROM dim_att_employee WHERE is_active ORDER BY lower(employee_name)")
        return [{"name": r["employee_name"], "role": r["role_title"] or ""} for r in cur.fetchall()]


FACE_ID_MARGIN = 0.05   # the best match must beat the next different person by this much, or the page asks for the name


def _signed_in_employee(user_key) -> dict | None:
    """The attendance employee linked to the portal user who opened the page (None when nobody is signed in or they are not staff)."""
    if not user_key:
        return None
    with db.cursor() as cur:
        cur.execute("SELECT employee_name, role_title FROM dim_att_employee WHERE user_key = %s AND is_active", (user_key,))
        r = cur.fetchone()
    return {"name": r["employee_name"], "role": r["role_title"] or ""} if r else None


def identify_face(data_url, user_key=None) -> dict:
    """Who is in this selfie? Compared with every active employee's saved reference photos (the attendance page uses it so nobody has to
    pick a name). {status: 'ok', name, role, score} for one clear match, else {status: 'unknown', reason, available}: the page then asks
    for the name as before. Never blocks anyone - the punch itself is still checked and flagged by _punch_checks."""
    photo = _decode_photo(data_url)

    def unmatched(reason: str, available: bool = True) -> dict:
        """Not recognised: when a staff member is signed in on this phone they are marked as themselves (the punch is flagged and the
        admins told, see _punch_checks); otherwise nobody can be named and the page asks for a retake."""
        who = _signed_in_employee(user_key)
        if who and photo:
            return {"status": "unmatched", "reason": reason, "available": available, **who}
        return {"status": "unknown", "reason": reason, "available": available}

    if not photo:
        return {"status": "unknown", "reason": "no_photo", "available": True}
    rules = Rules()
    if not rules.face_on or not face_match.available():
        return unmatched("unavailable", False)
    state, vec = face_match.embed(photo)
    if state == "no_face":
        return unmatched("no_face")
    if state != "ok":
        return unmatched("unavailable", False)
    best: dict[str, tuple[float, str]] = {}
    with db.cursor() as cur:
        cur.execute("SELECT e.employee_name, e.role_title, f.embedding FROM att_employee_face f JOIN dim_att_employee e "
                    "ON e.employee_key = f.employee_key WHERE e.is_active")
        for r in cur.fetchall():
            score = face_match.similarity(vec, r["embedding"])
            if r["employee_name"] not in best or score > best[r["employee_name"]][0]:
                best[r["employee_name"]] = (score, r["role_title"] or "")
    ranked = sorted(best.items(), key=lambda kv: kv[1][0], reverse=True)
    if not ranked or ranked[0][1][0] < rules.face_threshold:
        return unmatched("no_match")
    if len(ranked) > 1 and ranked[0][1][0] - ranked[1][1][0] < FACE_ID_MARGIN:
        return unmatched("ambiguous")
    name, (score, role) = ranked[0]
    return {"status": "ok", "name": name, "role": role, "score": round(score, 2)}


def _today_row(cur, emp_key: int, day: date) -> dict | None:
    cur.execute(ROW_SQL + " WHERE a.employee_key = %s AND a.work_date = %s", (emp_key, day))
    return cur.fetchone()


def get_today_status(name):
    day = mc.today_ist()
    with db.cursor() as cur:
        emp = _find_employee(cur, name)
        r = _today_row(cur, emp["employee_key"], day) if emp else None
    if not r:
        return {"checkedIn": False, "checkedOut": False}
    out = r["check_out_time"] is not None
    return {"checkedIn": True, "checkedOut": out, "checkInTime": _hhmm(r["check_in_time"]), "checkOutTime": _hhmm(r["check_out_time"]),
            "hoursWorked": _hours_text(r["hours_worked_min"]) if out else "", "finalStatus": r["final_status"], "rowIndex": r["attendance_key"]}


def check_location_rpc(lat, lng, name=None):
    with db.cursor() as cur:
        emp = _find_employee(cur, name) if name else None
        out = check_location(cur, lat, lng, emp["employee_key"] if emp else None)
    out.pop("location_key", None)
    return out


def save_attendance(data: dict, ip: str = ""):
    data = data or {}
    rules = Rules()
    with db.cursor() as cur:
        emp = _find_employee(cur, data.get("name"))
        if not emp:
            return {"status": "error", "msg": "Employee list mein naam nahi mila. Page reload karo."}
        loc = check_location(cur, data.get("lat"), data.get("lng"), emp["employee_key"])
        if loc["status"] == "error":
            return loc
        if loc["status"] != "ok":
            return {k: v for k, v in loc.items() if k.startswith("dist") or k in ("radius", "status", "msg", "allowed")}
        now = _now()
        too_early = rules.punch_window_error("in", now)
        if too_early:
            return {"status": "error", "msg": too_early}
        existing = _today_row(cur, emp["employee_key"], now.date())
        if existing:
            return {"status": "already_marked", "time": _to12h(_hhmm(existing["check_in_time"])), "rowIndex": existing["attendance_key"]}
        photo_bytes = _decode_photo(data.get("photo"))
        if not photo_bytes:       # the page always sends the selfie; a request without one did not come from the page
            return {"status": "error", "msg": "Please take your selfie with the camera first."}
        cur.execute("INSERT INTO fact_attendance (employee_key, work_date, check_in_time, location_key, distance_m, final_status, wa_status) "
                    "VALUES (%s, %s, %s, %s, %s, 'Incomplete', %s) ON CONFLICT (employee_key, work_date) DO NOTHING RETURNING attendance_key",
                    (emp["employee_key"], now.date(), now.time().replace(microsecond=0), loc["location_key"], loc["dist"],
                     WA["SKIPPED"] if emp["skip_whatsapp"] else WA["IN_PENDING"]))
        row = cur.fetchone()
        if not row:   # a second tap a moment later
            again = _today_row(cur, emp["employee_key"], now.date())
            return {"status": "already_marked", "time": _to12h(_hhmm(again["check_in_time"])), "rowIndex": again["attendance_key"]}
        key = row["attendance_key"]
    photo = _store_photo(key, "in", data.get("photo") or "")
    if photo:
        with db.cursor() as cur:
            cur.execute("UPDATE fact_attendance SET photo_in_key = %s WHERE attendance_key = %s", (photo, key))
    _punch_checks(emp, key, "in", photo_bytes, data.get("device"), ip, now.date(), now.strftime("%I:%M %p"), rules, bool(data.get("unmatched")))
    return {"status": "ok", "time": now.strftime("%I:%M %p"), "dist": loc["dist"],
            "site": loc["site"], "email": "Not logged in", "rowIndex": key, "photoSaved": bool(photo)}


def save_checkout(data: dict, ip: str = ""):
    data = data or {}
    rules = Rules()
    with db.cursor() as cur:
        emp = _find_employee(cur, data.get("name"))
        if not emp:
            return {"status": "error", "msg": "Employee list mein naam nahi mila. Page reload karo."}
        loc = check_location(cur, data.get("lat"), data.get("lng"), emp["employee_key"])
        if loc["status"] == "error":
            return loc
        if loc["status"] != "ok":
            return {k: v for k, v in loc.items() if k.startswith("dist") or k in ("radius", "status", "msg", "allowed")}
        now = _now()
        r = _today_row(cur, emp["employee_key"], now.date())
        if not r:
            return {"status": "no_checkin", "msg": "Aaj ka check-in nahi mila"}
        if r["check_out_time"] is not None:
            return {"status": "already_checkout", "time": _to12h(_hhmm(r["check_out_time"])), "rowIndex": r["attendance_key"]}
        too_late = rules.punch_window_error("out", now)
        if too_late:
            return {"status": "error", "msg": too_late}
        photo_bytes = _decode_photo(data.get("photo"))
        if not photo_bytes:
            return {"status": "error", "msg": "Please take your selfie with the camera first."}
        in_min, out_min = _mins(r["check_in_time"]), now.hour * 60 + now.minute
        hours_text, hours_min = _hours(in_min, out_min)
        status = rules.final_status(in_min, out_min)
        cur.execute("UPDATE fact_attendance SET check_out_time = %s, checkout_source = 'Self', hours_worked_min = %s, final_status = %s, "
                    "wa_status = %s, updated_at = now() WHERE attendance_key = %s",
                    (now.time().replace(second=0, microsecond=0), hours_min, status,
                     WA["SKIPPED"] if emp["skip_whatsapp"] else _next_wa_after_checkout(r["wa_status"]), r["attendance_key"]))
        key, check_in_text = r["attendance_key"], _to12h(_hhmm(r["check_in_time"]))
    photo = _store_photo(key, "out", data.get("photo") or "")
    if photo:
        with db.cursor() as cur:
            cur.execute("UPDATE fact_attendance SET photo_out_key = %s WHERE attendance_key = %s", (photo, key))
    _punch_checks(emp, key, "out", photo_bytes, data.get("device"), ip, now.date(), now.strftime("%I:%M %p"), rules, bool(data.get("unmatched")))
    return {"status": "ok", "time": now.strftime("%I:%M %p"), "hoursWorked": hours_text, "checkInTime": check_in_text,
            "finalStatus": status, "rowIndex": key, "photoSaved": bool(photo)}


# ------------------------------------------------------------------ is it really them? Flag and tell the admins - never block
# A punch is flagged (and every admin told, by WhatsApp group and the web bell) when the selfie does not look like the employee's reference
# photos, the exact same photo was used for another punch, or the same phone marked another employee the same day. The owner then marks it OK
# or "not the same person" (Attendance owner dashboard > Today). A flagged punch still counts: nothing here ever stops anyone.
FACE_PHOTOS_MAX = 5


def _decode_photo(data_url) -> bytes | None:
    import base64
    text = str(data_url or "")
    if text.startswith("data:"):
        text = text.partition(",")[2]
    try:
        return base64.b64decode(text, validate=False) or None
    except Exception:
        return None


def _device_hash(device) -> str | None:
    """The phone's random id (kept in the browser by the page), stored only as a hash."""
    text = str(device or "").strip()
    if not 12 <= len(text) <= 100:
        return None
    return hashlib.sha256(("att-device:" + text).encode()).hexdigest()


def _tell_review(name: str, kind: str, when_text: str, day: date, reason: str) -> None:
    try:
        from . import notify
        notify.fire("att_review", {"name": name, "kind": "Check-in" if kind == "in" else "Check-out", "time": when_text,
                                   "date": day.strftime("%d %b %Y"), "reason": reason[:1].upper() + reason[1:]})
    except Exception:
        log.exception("could not send the attendance review notification")


def _punch_checks(emp: dict, attendance_key: int, kind: str, photo: bytes | None, device, ip: str, day: date, when_text: str, rules: Rules,
                  unmatched: bool = False) -> None:
    """Record which phone / address and which photo a punch came from, compare the face, and flag it when it looks like someone else's.
    Never raises and never changes the punch."""
    try:
        flags, reasons = [], []
        sha = hashlib.sha256(photo).hexdigest() if photo else None
        dev = _device_hash(device)
        refs: list = []
        with db.cursor() as cur:
            if sha and attachments.duplicate_check_on():
                cur.execute("SELECT 1 FROM att_punch_check WHERE photo_sha256 = %s AND NOT (attendance_key = %s AND kind = %s) LIMIT 1", (sha, attendance_key, kind))
                if cur.fetchone():
                    flags.append("photo")
                    reasons.append("this exact photo was already used for another punch")
            if dev and rules.device_check_on:
                cur.execute("SELECT DISTINCT e.employee_name FROM att_punch_check c JOIN fact_attendance a ON a.attendance_key = c.attendance_key "
                            "JOIN dim_att_employee e ON e.employee_key = a.employee_key WHERE c.device_hash = %s AND a.work_date = %s "
                            "AND a.employee_key <> %s ORDER BY 1 LIMIT 3", (dev, day, emp["employee_key"]))
                others = [r["employee_name"] for r in cur.fetchall()]
                if others:
                    flags.append("device")
                    reasons.append("the same phone was used today for " + ", ".join(others))
            if rules.face_on and photo:
                cur.execute("SELECT embedding FROM att_employee_face WHERE employee_key = %s", (emp["employee_key"],))
                refs = [r["embedding"] for r in cur.fetchall()]
        face_status, score = "unavailable", None
        if rules.face_on and photo:
            if not refs:
                face_status = "not_enrolled"
            else:
                state, vec = face_match.embed(photo)
                if state == "ok":
                    score = max(face_match.similarity(vec, ref) for ref in refs)
                    face_status = "match" if score >= rules.face_threshold else "mismatch"
                    if face_status == "mismatch":
                        flags.append("face")
                        reasons.append(f"the selfie does not look like {emp['employee_name']}'s reference photos (score {score:.2f})")
                elif state == "no_face":
                    face_status = "no_face"
                    flags.append("face")
                    reasons.append("no face could be found in the selfie")
        if unmatched and face_status != "match" and "face" not in flags:   # the page could not tell who it was: always a warning for the admins
            flags.append("face")
            reasons.append(f"the face was not recognised; marked as {emp['employee_name']} without a face match")
        with db.cursor() as cur:
            cur.execute("INSERT INTO att_punch_check (attendance_key, kind, device_hash, client_ip, photo_sha256, face_status, face_score, flags) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (attendance_key, kind) DO UPDATE SET device_hash = EXCLUDED.device_hash, "
                        "client_ip = EXCLUDED.client_ip, photo_sha256 = EXCLUDED.photo_sha256, face_status = EXCLUDED.face_status, "
                        "face_score = EXCLUDED.face_score, flags = EXCLUDED.flags, review_result = NULL, reviewed_by_user_key = NULL, reviewed_at = NULL",
                        (attendance_key, kind, dev, (ip or "")[:64] or None, sha, face_status, score, ",".join(flags)))
        if flags:
            _tell_review(emp["employee_name"], kind, when_text, day, "; ".join(reasons))
    except Exception:
        log.exception("the punch checks failed for attendance %s", attendance_key)


def _real_flags(flags: str, rules: "Rules | None" = None) -> str:
    """The flags that are warnings. "device" (same phone as a colleague) is one only when Setup > Module settings switches it on: the
    office's own phone is normally used by everybody, so it is not a warning by default and is left out of every list."""
    on = (rules or Rules()).device_check_on
    return ",".join(f for f in (flags or "").split(",") if f and (f != "device" or on))


def _reason_text(flags: str, status: str, score) -> str:
    parts = []
    if "face" in flags:
        parts.append("Face does not match the reference photos" + (f" (score {float(score):.2f})" if score is not None else "") if status == "mismatch"
                     else "No face found in the selfie" if status == "no_face" else "Face not recognised (marked without a face match)")
    if "photo" in flags:
        parts.append("Same photo used before")
    if "device" in flags:
        parts.append("Same phone as another employee today")
    return "; ".join(parts)


def waiting_punch_reviews(days: int = 14) -> int:
    """How many flagged punches of the last `days` days nobody has looked at yet (the number on Home)."""
    with db.cursor() as cur:
        cur.execute("SELECT c.flags FROM att_punch_check c "
                    "JOIN fact_attendance a ON a.attendance_key = c.attendance_key "
                    "WHERE c.flags <> '' AND c.review_result IS NULL AND a.work_date >= %s",
                    (mc.today_ist() - timedelta(days=days),))
        rules = Rules()
        return sum(1 for r in cur.fetchall() if _real_flags(r["flags"], rules))


def get_punch_reviews(user, days=14):
    """Punches that were flagged in the last `days` days: not yet looked at first, then the ones already decided."""
    try:
        days = max(1, min(int(days or 14), 90))
    except (TypeError, ValueError):
        days = 14
    with db.cursor() as cur:
        cur.execute("SELECT c.attendance_key, c.kind, c.flags, c.face_status, c.face_score, c.review_result, c.reviewed_at, c.client_ip, a.work_date, "
                    "a.check_in_time, a.check_out_time, a.photo_in_key, a.photo_out_key, e.employee_key, e.employee_name, ru.display_name AS reviewed_by "
                    "FROM att_punch_check c JOIN fact_attendance a ON a.attendance_key = c.attendance_key "
                    "JOIN dim_att_employee e ON e.employee_key = a.employee_key LEFT JOIN dim_user ru ON ru.user_key = c.reviewed_by_user_key "
                    "WHERE c.flags <> '' AND a.work_date >= %s ORDER BY (c.review_result IS NOT NULL), a.work_date DESC, c.created_at DESC LIMIT 300",
                    (mc.today_ist() - timedelta(days=days),))
        rules = Rules()
        rows = [r for r in cur.fetchall() if _real_flags(r["flags"], rules)]
        cur.execute("SELECT employee_key, attachment_key FROM att_employee_face WHERE attachment_key IS NOT NULL AND employee_key = ANY(%s) ORDER BY face_key",
                    ([r["employee_key"] for r in rows] or [0],))
        refs: dict[int, list[int]] = {}
        for r in cur.fetchall():
            refs.setdefault(r["employee_key"], []).append(r["attachment_key"])
    urls = _signed([(r["photo_in_key"] if r["kind"] == "in" else r["photo_out_key"]) for r in rows] + [k for v in refs.values() for k in v[:2]])
    out = []
    for r in rows:
        shot = r["photo_in_key"] if r["kind"] == "in" else r["photo_out_key"]
        at = r["check_in_time"] if r["kind"] == "in" else r["check_out_time"]
        out.append({"attendanceKey": r["attendance_key"], "kind": r["kind"], "name": r["employee_name"], "date": _dmy(r["work_date"]), "time": _to12h(_hhmm(at)),
                    "reason": _reason_text(_real_flags(r["flags"], rules), r["face_status"], r["face_score"]), "flags": _real_flags(r["flags"], rules).split(","),
                    "score": float(r["face_score"]) if r["face_score"] is not None else None, "photo": urls.get(shot, ""),
                    "reference": [urls.get(k, "") for k in refs.get(r["employee_key"], [])[:2]], "ip": r["client_ip"] or "",
                    "review": r["review_result"] or "", "reviewedBy": r["reviewed_by"] or "",
                    "reviewedAt": r["reviewed_at"].astimezone(mc.IST).strftime("%d-%m-%Y %H:%M") if r["reviewed_at"] else ""})
    return {"status": "ok", "pending": sum(1 for x in out if not x["review"]), "items": out}


def review_punch(user, attendance_key, kind, result, note=""):
    """The owner's verdict on a flagged punch: 'ok' (it is them) or 'not_same' (someone else marked it)."""
    if result not in ("ok", "not_same") or kind not in ("in", "out"):
        return {"status": "error", "msg": "Choose OK or Not the same person."}
    try:
        key = int(attendance_key)
    except (TypeError, ValueError):
        return {"status": "error", "msg": "Invalid row"}
    with db.cursor() as cur:
        cur.execute("UPDATE att_punch_check SET review_result = %s, reviewed_by_user_key = %s, reviewed_at = now(), review_note = %s "
                    "WHERE attendance_key = %s AND kind = %s AND flags <> '' RETURNING attendance_key", (result, user["user_key"], (note or "").strip()[:300] or None, key, kind))
        if not cur.fetchone():
            return {"status": "error", "msg": "That punch was not found."}
        cur.execute("INSERT INTO admin_audit_log (admin_user_key, admin_username, action, target) VALUES (%s, %s, 'attendance.review_punch', %s)",
                    (user["user_key"], user["username"], f"{key}/{kind} {result}"))
    return {"status": "ok"}


def get_employee_faces(user, name):
    with db.cursor() as cur:
        emp = _need_emp(cur, name)
        cur.execute("SELECT face_key, attachment_key, created_at FROM att_employee_face WHERE employee_key = %s ORDER BY face_key", (emp["employee_key"],))
        rows = cur.fetchall()
    urls = _signed([r["attachment_key"] for r in rows if r["attachment_key"]])
    return {"status": "ok", "available": face_match.available(), "max": FACE_PHOTOS_MAX,
            "faces": [{"id": r["face_key"], "url": urls.get(r["attachment_key"], ""), "addedOn": _dmy(r["created_at"].astimezone(mc.IST).date())} for r in rows]}


def add_employee_face(user, name, data_url):
    """A clear photo of the employee for the face check (the admin may pick it from the gallery: it is the reference, not a punch)."""
    photo = _decode_photo(data_url)
    if not photo:
        return {"status": "error", "msg": "Choose a photo first."}
    with db.cursor() as cur:
        emp = _need_emp(cur, name)
        cur.execute("SELECT count(*) AS n FROM att_employee_face WHERE employee_key = %s", (emp["employee_key"],))
        if cur.fetchone()["n"] >= FACE_PHOTOS_MAX:
            return {"status": "error", "msg": f"At most {FACE_PHOTOS_MAX} photos per employee. Delete one first."}
    vec, problem = face_match.check_enrolment(photo)
    if not vec:
        return {"status": "error", "msg": problem}
    attachment = None
    if attachments.configured():
        text = str(data_url)
        attachment = attachments.put_data_url("attface", emp["employee_key"], "face", user, text if text.startswith("data:") else "data:image/jpeg;base64," + text)
    with db.cursor() as cur:
        cur.execute("INSERT INTO att_employee_face (employee_key, attachment_key, embedding, created_by_user_key) VALUES (%s, %s, %s, %s)",
                    (emp["employee_key"], attachment, vec, user["user_key"]))
        cur.execute("INSERT INTO admin_audit_log (admin_user_key, admin_username, action, target) VALUES (%s, %s, 'attendance.add_face', %s)",
                    (user["user_key"], user["username"], emp["employee_name"]))
    return {"status": "ok"}


def delete_employee_face(user, face_key):
    try:
        key = int(face_key)
    except (TypeError, ValueError):
        return {"status": "error", "msg": "Invalid row"}
    with db.cursor() as cur:
        cur.execute("DELETE FROM att_employee_face f USING dim_att_employee e WHERE f.face_key = %s AND e.employee_key = f.employee_key "
                    "RETURNING f.attachment_key, e.employee_name", (key,))
        row = cur.fetchone()
        if not row:
            return {"status": "error", "msg": "Photo not found."}
        object_key = None
        if row["attachment_key"]:
            cur.execute("DELETE FROM file_attachment WHERE attachment_key = %s RETURNING object_key", (row["attachment_key"],))
            gone = cur.fetchone()
            object_key = gone["object_key"] if gone else None
        cur.execute("INSERT INTO admin_audit_log (admin_user_key, admin_username, action, target) VALUES (%s, %s, 'attendance.delete_face', %s)",
                    (user["user_key"], user["username"], row["employee_name"]))
    if object_key and attachments.configured():
        try:
            attachments.storage().delete_object(Bucket=attachments._bucket(), Key=object_key)
        except Exception:
            log.exception("could not remove the reference photo file")
    return {"status": "ok"}


def notify_attendance(row_index, name):
    try:
        key = int(row_index)
    except (TypeError, ValueError):
        return {"status": "error", "msg": "Invalid row"}
    with db.cursor() as cur:
        cur.execute("SELECT e.employee_name FROM fact_attendance a JOIN dim_att_employee e ON e.employee_key = a.employee_key "
                    "WHERE a.attendance_key = %s", (key,))
        r = cur.fetchone()
    if not r:
        return {"status": "error", "msg": "Invalid row"}
    if not name or r["employee_name"].strip().lower() != str(name).strip().lower():
        return {"status": "error", "msg": "Name mismatch"}
    return process_wa_row(key)


def holidays_in(cur, year: int, month: int) -> dict[int, str]:
    """{day of month: holiday name} for a month."""
    cur.execute("SELECT holiday_date, holiday_name FROM att_holiday WHERE extract(year FROM holiday_date) = %s AND extract(month FROM holiday_date) = %s",
                (year, month))
    return {r["holiday_date"].day: r["holiday_name"] for r in cur.fetchall()}


def _month_records(cur, emp_key: int, year: int, month: int) -> dict[int, dict]:
    cur.execute("SELECT work_date, check_in_time, check_out_time, checkout_source, final_status, hours_worked_min, l.location_name, "
                "a.corrected_at, a.correction_note FROM fact_attendance a LEFT JOIN dim_att_location l ON l.location_key = a.location_key "
                "WHERE a.employee_key = %s AND extract(year FROM work_date) = %s AND extract(month FROM work_date) = %s", (emp_key, year, month))
    return {r["work_date"].day: r for r in cur.fetchall()}


def _advances_for(cur, emp_key: int, year: int, month: int) -> list[dict]:
    """The advances dated in this month (the date the advance is FOR - it can be typed, so an October advance entered in November counts in October)."""
    cur.execute("SELECT advance_date, created_at, amount, note FROM fact_att_advance WHERE employee_key = %s "
                "AND extract(year FROM advance_date) = %s AND extract(month FROM advance_date) = %s ORDER BY advance_date, advance_key", (emp_key, year, month))
    return [{"date": r["advance_date"].strftime("%d-%m-%Y"), "enteredAt": r["created_at"].astimezone(mc.IST).strftime("%d-%m-%Y %H:%M"),
             "amount": float(r["amount"]), "note": r["note"] or ""} for r in cur.fetchall()]


# ------------------------------------------------------------------ "My salary": an employee sees only their own, after their own PIN
# The page never sends a name that decides whose salary comes back: a correct PIN gives a pass (signed by the server, valid ten minutes) that
# names ONE employee, and the salary call reads the employee from the pass. Wrong PINs lock that employee after the number of tries set in
# Setup > Module settings, and one device (address) that keeps failing is slowed down for everyone it tries.
SALARY_PASS_SECONDS = 600
SALARY_MONTHS_BACK = 12


def _pass_sig(emp_key: int, exp: int) -> str:
    return hmac.new(auth._secret().encode(), f"att-salary:{emp_key}:{exp}".encode(), hashlib.sha256).hexdigest()[:40]


def _make_pass(emp_key: int) -> str:
    exp = int(_time.time()) + SALARY_PASS_SECONDS
    return f"{emp_key}.{exp}.{_pass_sig(emp_key, exp)}"


def _read_pass(token) -> int | None:
    """The employee a pass was given to, or None when it is forged, changed or expired."""
    try:
        key, exp, sig = str(token or "").split(".")
        key, exp = int(key), int(exp)
    except ValueError:
        return None
    if exp < _time.time() or not hmac.compare_digest(sig, _pass_sig(key, exp)):
        return None
    return key


_NO_PIN_HASH = "$2b$12$" + "." * 53
_pin_ip_fails: dict[str, list[float]] = {}      # device address -> when its wrong PINs happened (kept apart from the portal sign-in's counter)
_pin_ip_lock = threading.Lock()
PIN_IP_MAX_FAILS, PIN_IP_WINDOW = 20, 15 * 60


def _pin_ip_blocked(ip: str) -> bool:
    now = _time.time()
    with _pin_ip_lock:
        recent = [t for t in _pin_ip_fails.get(ip, []) if now - t < PIN_IP_WINDOW]
        _pin_ip_fails[ip] = recent
        return len(recent) >= PIN_IP_MAX_FAILS


def _pin_ip_failed(ip: str) -> None:
    with _pin_ip_lock:
        _pin_ip_fails.setdefault(ip, []).append(_time.time())
        if len(_pin_ip_fails) > 5000:
            now = _time.time()
            for k in [k for k, v in _pin_ip_fails.items() if not v or now - v[-1] > PIN_IP_WINDOW]:
                _pin_ip_fails.pop(k, None)


def verify_employee_pin(name, pin, ip: str = ""):
    """-> {status: ok, token} after the right PIN. The answer for a wrong name and a wrong PIN is the same, and a bcrypt check always runs,
    so the reply does not tell which people exist or how long a PIN is."""
    rules = Rules()
    pin = str(pin or "").strip()
    wrong = {"status": "error", "msg": "Name or PIN is not right."}
    with db.cursor() as cur:
        emp = _find_employee(cur, name, active_only=True)
        if _pin_ip_blocked(ip):
            return {"status": "error", "msg": "Too many wrong tries from this phone. Please wait a few minutes and try again."}
        now = datetime.now(mc.IST)
        if emp and emp["pin_locked_until"] and emp["pin_locked_until"] > now:
            mins = max(1, math.ceil((emp["pin_locked_until"] - now).total_seconds() / 60))
            return {"status": "error", "msg": f"Too many wrong tries. This PIN is locked for {mins} more minute(s)."}
        if emp and not emp["pin_hash"]:
            return {"status": "error", "msg": "Your PIN is not set yet. Please ask the owner to set it."}
        ok = auth.verify_password(pin, emp["pin_hash"] if emp else _NO_PIN_HASH)
        if not (emp and ok):
            _pin_ip_failed(ip)
            if emp:
                failed = (emp["pin_failed_count"] or 0) + 1
                if failed >= rules.pin_attempts:
                    cur.execute("UPDATE dim_att_employee SET pin_failed_count = 0, pin_locked_until = now() + make_interval(mins => %s) WHERE employee_key = %s",
                                (rules.pin_lock_minutes, emp["employee_key"]))
                else:
                    cur.execute("UPDATE dim_att_employee SET pin_failed_count = %s WHERE employee_key = %s", (failed, emp["employee_key"]))
            return wrong
        cur.execute("UPDATE dim_att_employee SET pin_failed_count = 0, pin_locked_until = NULL WHERE employee_key = %s", (emp["employee_key"],))
        return {"status": "ok", "name": emp["employee_name"], "token": _make_pass(emp["employee_key"]), "validSeconds": SALARY_PASS_SECONDS}


def get_employee_salary_view(name, token, year=None, month=None):
    """The signed-in employee's own salary slip for a month (this month by default, up to a year back). Whose it is comes from the pass."""
    emp_key = _read_pass(token)
    if emp_key is None:
        return {"status": "error", "msg": "Please enter your PIN again.", "needPin": True}
    today = mc.today_ist()
    try:
        year, month = int(year or today.year), int(month or today.month)
        asked = date(year, month, 1)
    except (TypeError, ValueError):
        return {"status": "error", "msg": "Month is not valid."}
    first_this = date(today.year, today.month, 1)
    oldest = date(first_this.year - 1, first_this.month, 1) if SALARY_MONTHS_BACK == 12 else first_this
    if asked > first_this or asked < oldest:
        return {"status": "error", "msg": "Pick this month or one of the last twelve."}
    with db.cursor() as cur:
        cur.execute("SELECT employee_name FROM dim_att_employee WHERE employee_key = %s AND is_active", (emp_key,))
        row = cur.fetchone()
    if not row or (name and str(name).strip().lower() != row["employee_name"].strip().lower()):
        return {"status": "error", "msg": "Please enter your PIN again.", "needPin": True}
    return get_salary_report(None, row["employee_name"], year, month)


PUBLIC_IP = {      # the calls that also need the caller's address
    "verifyEmployeePIN": lambda a, ip: verify_employee_pin(a[0], a[1], ip),
    "saveAttendance": lambda a, ip: save_attendance(a[0], ip),
    "saveCheckout": lambda a, ip: save_checkout(a[0], ip),
}


def _optional_user_key(request: Request):
    """The portal user behind the Authorization header, when the page was opened from a signed-in portal session (else None)."""
    head = request.headers.get("authorization") or ""
    if not head.lower().startswith("bearer "):
        return None
    try:
        payload = auth.jwt.decode(head[7:].strip(), auth._secret(), algorithms=[auth.ALGORITHM])
        return int(payload["sub"])
    except Exception:
        return None

PUBLIC = {
    "getEmployees": lambda a: get_employees(),
    "getEmployeeSalaryView": lambda a: get_employee_salary_view(a[0], a[1] if len(a) > 1 else "", a[2] if len(a) > 2 else None, a[3] if len(a) > 3 else None),
    "getTodayStatus": lambda a: get_today_status(a[0]),
    "checkLocation": lambda a: check_location_rpc(a[0], a[1], a[2] if len(a) > 2 else None),
    "notifyAttendance": lambda a: notify_attendance(a[0], a[1]),
    "getDashboardUrl": lambda a: "/attendance/dashboard.html",
}


# ------------------------------------------------------------------ throttling the open endpoints
_hits: dict[str, list[float]] = {}
_hits_lock = threading.Lock()
RATE_PER_MINUTE = 90


def _client_ip(request: Request) -> str:
    """The caller's address. Behind Render's proxy the proxy ADDS the address it saw to the END of X-Forwarded-For; the entries before it are
    whatever the caller typed, so they cannot be trusted (VT_PROXY_HOPS = how many proxies are in front of the app, default 1)."""
    parts = [x.strip() for x in (request.headers.get("x-forwarded-for") or "").split(",") if x.strip()]
    if parts:
        hops = max(1, int(os.environ.get("VT_PROXY_HOPS", "1") or 1))
        return parts[-hops] if len(parts) >= hops else parts[0]
    return request.client.host if request.client else "?"


def _throttle(request: Request):
    ip = _client_ip(request)
    now = _time.time()
    with _hits_lock:
        recent = [t for t in _hits.get(ip, []) if now - t < 60]
        if len(recent) >= RATE_PER_MINUTE:
            raise HTTPException(429, "Too many requests. Wait a minute and try again.")
        recent.append(now)
        _hits[ip] = recent
        if len(_hits) > 5000:
            for k in [k for k, v in _hits.items() if not v or now - v[-1] > 60]:
                _hits.pop(k, None)


class RpcIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    action: str
    args: list = []


@router.post("/public/rpc")
def public_rpc(body: RpcIn, request: Request):
    _throttle(request)
    if not Rules().link_on:
        raise HTTPException(403, "The employee check-in page is switched off. Ask the administrator.")
    if body.action == "identifyFace":
        return identify_face(body.args[0] if body.args else "", _optional_user_key(request))
    if body.action in PUBLIC_IP:
        return PUBLIC_IP[body.action](body.args, _client_ip(request))
    fn = PUBLIC.get(body.action)
    if not fn:
        raise HTTPException(404, "Unknown action")
    return fn(body.args)


@router.get("/public/status")
def public_status():
    """Tells the employee page whether it may be used without signing in (so it can ask for the portal sign-in instead)."""
    return {"open": Rules().link_on}


# ------------------------------------------------------------------ the owner dashboard
OWNER_DEP = access.require_page(OWNER_PAGE)


def _need_emp(cur, name) -> dict:
    emp = _find_employee(cur, name, active_only=False)
    if not emp:
        raise HTTPException(404, "Employee not found")
    return emp


def _marked_row(r: dict, rules: Rules, urls: dict) -> dict:
    out = r["check_out_time"] is not None
    return {"name": r["employee_name"], "time": _hhmm(r["check_in_time"]), "site": r["location_name"] or "",
            "checkinStatus": rules.checkin_status(_mins(r["check_in_time"])), "finalStatus": r["final_status"], "checkedOut": out,
            "checkoutTime": _hhmm(r["check_out_time"]) if out else "—", "hoursWorked": _hours_text(r["hours_worked_min"]) if out else "—",
            "corrected": r.get("corrected_at") is not None, "photoIn": urls.get(r["photo_in_key"], ""), "photoOut": urls.get(r["photo_out_key"], "")}


def _signed(keys: list[int]) -> dict[int, str]:
    keys = [k for k in keys if k]
    if not keys or not attachments.configured():
        return {}
    with db.cursor() as cur:
        cur.execute("SELECT attachment_key, object_key FROM file_attachment WHERE attachment_key = ANY(%s)", (keys,))
        rows = cur.fetchall()
    return {r["attachment_key"]: attachments.storage().generate_presigned_url(
        "get_object", Params={"Bucket": attachments._bucket(), "Key": r["object_key"]}, ExpiresIn=attachments.LINK_SECONDS) for r in rows}


def today_figures() -> dict:
    """How many employees marked attendance today, and how many have not yet (nobody is expected on a weekly off)."""
    today = mc.today_ist()
    with db.cursor() as cur:
        cur.execute("""SELECT (SELECT count(*) FROM fact_attendance WHERE work_date = %s) AS marked,
                              (SELECT count(*) FROM dim_att_employee e WHERE e.is_active AND NOT EXISTS
                                   (SELECT 1 FROM fact_attendance a
                                    WHERE a.employee_key = e.employee_key AND a.work_date = %s)) AS missing""",
                    (today, today))
        r = cur.fetchone()
    return {"marked": r["marked"], "missing": 0 if Rules().is_off(today) else r["missing"]}


def get_today_attendance(user):
    rules, today = Rules(), mc.today_ist()
    with db.cursor() as cur:
        cur.execute(ROW_SQL + " WHERE a.work_date = %s ORDER BY a.check_in_time", (today,))
        rows = cur.fetchall()
        cur.execute("SELECT employee_key, employee_name, role_title FROM dim_att_employee WHERE is_active ORDER BY lower(employee_name)")
        emps = cur.fetchall()
    urls = _signed([r["photo_in_key"] for r in rows] + [r["photo_out_key"] for r in rows])
    marked = [_marked_row(r, rules, urls) for r in rows]
    checks: dict[int, dict] = {}
    if rows:
        with db.cursor() as cur:
            cur.execute("SELECT attendance_key, kind, face_status, face_score, flags, review_result FROM att_punch_check WHERE attendance_key = ANY(%s)",
                        ([r["attendance_key"] for r in rows],))
            rules = Rules()
            for c in cur.fetchall():
                real = _real_flags(c["flags"], rules)
                checks.setdefault(c["attendance_key"], {})[c["kind"]] = {"face": c["face_status"], "score": float(c["face_score"]) if c["face_score"] is not None else None,
                                                                          "flags": [f for f in real.split(",") if f], "review": c["review_result"] or "",
                                                                          "reason": _reason_text(real, c["face_status"], c["face_score"])}
    for r, m in zip(rows, marked):
        m["attendanceKey"], m["checks"] = r["attendance_key"], checks.get(r["attendance_key"], {})
    seen = {r["employee_key"] for r in rows}
    off = rules.is_off(today)
    absent = [] if off else [{"name": e["employee_name"], "role": e["role_title"] or ""} for e in emps if e["employee_key"] not in seen]
    clock = lambda m: _to12h(f"{m // 60:02d}:{m % 60:02d}").lstrip("0").replace(":00 ", " ")  # noqa: E731
    return {"status": "ok", "date": _dmy(today), "dateIso": today.isoformat(), "isWeeklyOff": off, "marked": marked, "absent": absent, "totalEmployees": len(emps),
            "rules": {"absentBefore": clock(rules.absent_before), "halfBefore": clock(rules.half_before), "fullUntil": clock(rules.full_until),
                      "lateAfter": clock(rules.late_after)}}


def manual_checkout(user, name, checkout_time):
    _admin_only(user)
    rules, now = Rules(), _now()
    with db.cursor() as cur:
        emp = _find_employee(cur, name)
        if not emp:
            return {"status": "error", "msg": "Aaj ka check-in nahi mila"}
        r = _today_row(cur, emp["employee_key"], now.date())
        if not r:
            return {"status": "error", "msg": "Aaj ka check-in nahi mila"}
        if r["check_out_time"] is not None:
            return {"status": "already_checkout", "time": _hhmm(r["check_out_time"])}
        out_text = str(checkout_time or "").strip() or now.strftime("%H:%M")
        try:
            oh, om = (int(x) for x in out_text.split(":")[:2])
            out_t = time(oh, om)
        except (ValueError, TypeError):
            return {"status": "error", "msg": "Checkout time is not valid."}
        in_min, out_min = _mins(r["check_in_time"]), oh * 60 + om
        hours_text, hours_min = _hours(in_min, out_min)
        status = rules.final_status(in_min, out_min)
        cur.execute("UPDATE fact_attendance SET check_out_time = %s, checkout_source = 'Manual (Owner)', hours_worked_min = %s, final_status = %s, "
                    "wa_status = %s, updated_at = now() WHERE attendance_key = %s",
                    (out_t, hours_min, status, WA["SKIPPED"] if emp["skip_whatsapp"] else _next_wa_after_checkout(r["wa_status"]), r["attendance_key"]))
        key = r["attendance_key"]
        cur.execute("INSERT INTO admin_audit_log (admin_user_key, admin_username, action, target, details) VALUES (%s, %s, 'attendance.manual_checkout', %s, %s)",
                    (user["user_key"], user["username"], emp["employee_name"], Json({"time": out_text, "status": status})))
    wa = process_wa_row(key)
    return {"status": "ok", "hoursWorked": hours_text, "time": out_text, "finalStatus": status, "waSent": wa["status"] == "sent"}


# --- salary
def set_employee_salary(user, name, salary):
    try:
        amount = float(salary)
    except (TypeError, ValueError):
        amount = 0
    if not name or amount <= 0:
        return {"status": "error", "msg": "Valid name and salary required"}
    with db.cursor() as cur:
        emp = _need_emp(cur, name)
        had = emp["monthly_salary"] is not None
        cur.execute("UPDATE dim_att_employee SET monthly_salary = %s, salary_set_at = now(), salary_set_by_user_key = %s WHERE employee_key = %s",
                    (round(amount, 2), user["user_key"], emp["employee_key"]))
    return {"status": "ok", "action": "updated" if had else "set", "name": emp["employee_name"], "salary": amount}


def get_all_salaries(user):
    with db.cursor() as cur:
        cur.execute("SELECT e.employee_name, e.monthly_salary, e.salary_set_at, u.display_name FROM dim_att_employee e "
                    "LEFT JOIN dim_user u ON u.user_key = e.salary_set_by_user_key WHERE e.monthly_salary IS NOT NULL ORDER BY lower(e.employee_name)")
        return {"status": "ok", "salaries": [{"name": r["employee_name"], "salary": float(r["monthly_salary"]),
                                              "setOn": r["salary_set_at"].astimezone(mc.IST).strftime("%d-%m-%Y %H:%M") if r["salary_set_at"] else "",
                                              "setBy": r["display_name"] or "Owner"} for r in cur.fetchall()]}


CARRY_MONTHS_BACK = 24      # how far back an unrecovered advance is followed into later months


def _month_figures(rules: Rules, recs: dict, holidays: dict, year: int, month: int, today: date) -> dict:
    """One month's days, counts and the days that cost salary - the salary rules, with no money in them yet.

    Leave ("chhutti") = a full absent day (Absent, Incomplete). A half day or a late mark is not a leave.
      * 0 leaves, no half day, no late mark and the month is over  -> a bonus day;
      * 1 leave -> nothing is cut for it; 2 or more -> every leave day is cut;
      * a Monday (the weekly off) worked cancels one leave (half for a half day); with no leave to cancel it earns nothing extra;
      * a weekly off next to an absent day (before OR after it) is cut as well - the "Monday cut" - on top of the leave rule;
      * a half day costs half a day; a public holiday costs nothing."""
    days_in_month = (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)).day
    arr = []
    for d in range(1, days_in_month + 1):
        dt = date(year, month, d)
        dow = rules.js_dow(dt)
        rec = recs.get(d)
        st, t_in, t_out, hrs, worked_off = "Absent", "", "—", "—", None
        if dow == rules.off_day:
            st = "Weekly Off"
            if rec and dt <= today:
                shown = rules.resolve(rec["final_status"], _mins(rec["check_in_time"]))
                if shown in ("Present", "Late", "Half Day"):
                    worked_off = shown          # worked on the weekly off: shown as they checked in, and it cancels a leave
                    t_in = _hhmm(rec["check_in_time"])
                    t_out = _hhmm(rec["check_out_time"]) if rec["check_out_time"] else "—"
                    hrs = _hours_text(rec["hours_worked_min"]) if rec["check_out_time"] else "—"
        elif d in holidays and not rec:
            st = "Holiday"          # a public holiday: nobody is absent, nothing is cut (someone who did come in is shown as they checked in)
        elif dt > today:
            st = "Future"
        elif rec:
            st = rules.resolve(rec["final_status"], _mins(rec["check_in_time"]))
            t_in = _hhmm(rec["check_in_time"])
            t_out = _hhmm(rec["check_out_time"]) if rec["check_out_time"] else "—"
            hrs = _hours_text(rec["hours_worked_min"]) if rec["check_out_time"] else "—"
        arr.append({"day": d, "dow": dow, "status": st, "time": t_in, "checkoutTime": t_out, "hoursWorked": hrs, "sandwichApplied": False,
                    "workedOnOff": worked_off})
    before = [x["status"] for x in arr]
    for i, day in enumerate(arr):   # the Monday cut: a weekly off that was not worked, next to an absent day (either side)
        if day["status"] == "Weekly Off" and not day["workedOnOff"]:
            near = [before[j] for j in (i - 1, i + 1) if 0 <= j < len(arr)]
            if any(x in ("Absent", "Incomplete") for x in near):
                day["status"], day["sandwichApplied"] = "Absent (Sandwich)", True
    stats = {"present": 0, "late": 0, "halfDay": 0, "absent": 0, "sandwich": 0, "incomplete": 0, "weeklyOff": 0, "holiday": 0, "future": 0,
             "offWorked": 0}
    offset = 0.0
    for day in arr:
        st = day["status"]
        if st == "Present":
            stats["present"] += 1
        elif st == "Late":
            stats["late"] += 1
        elif st == "Half Day":
            stats["halfDay"] += 1
        elif st == "Absent":
            stats["absent"] += 1
        elif st == "Absent (Sandwich)":
            stats["absent"] += 1
            stats["sandwich"] += 1
        elif st == "Incomplete":
            stats["incomplete"] += 1
        elif st == "Weekly Off":
            stats["weeklyOff"] += 1
        elif st == "Holiday":
            stats["holiday"] += 1
        elif st == "Future":
            stats["future"] += 1
        if day["workedOnOff"]:
            stats["offWorked"] += 1
            offset += 0.5 if day["workedOnOff"] == "Half Day" else 1.0
    leaves = stats["absent"] - stats["sandwich"] + stats["incomplete"]
    left = max(0.0, leaves - offset)
    leave_days = left if left > 1 else 0.0
    ded = leave_days + 0.5 * stats["halfDay"] + stats["sandwich"]
    month_over = today > date(year, month, days_in_month)
    bonus = month_over and leaves == 0 and stats["sandwich"] == 0 and stats["halfDay"] == 0 and stats["late"] == 0 and stats["incomplete"] == 0
    return {"days": arr, "stats": stats, "leaves": leaves, "offsetDays": offset, "leavesAfterOffset": left, "leaveDeductionDays": leave_days,
            "deductionDays": ded, "bonus": bonus, "monthOver": month_over}


def _carry_in(cur, emp_key: int, monthly: float, year: int, month: int, rules: Rules, today: date) -> float:
    """What is still owed from advances of earlier months: each month's advances (plus what was carried in) are taken from that month's
    salary; whatever the salary could not cover moves on to the next month."""
    first_this = date(year, month, 1)
    cur.execute("SELECT advance_date, amount FROM fact_att_advance WHERE employee_key = %s AND advance_date < %s ORDER BY advance_date", (emp_key, first_this))
    rows = cur.fetchall()
    if not rows:
        return 0.0
    by_month: dict[tuple[int, int], float] = {}
    for r in rows:
        k = (r["advance_date"].year, r["advance_date"].month)
        by_month[k] = by_month.get(k, 0.0) + float(r["amount"])
    y, m = min(by_month)
    floor_y, floor_m = divmod(year * 12 + month - 1 - CARRY_MONTHS_BACK, 12)
    if (y, m) < (floor_y, floor_m + 1):
        y, m = floor_y, floor_m + 1
    per_day = monthly / rules.base_days
    carry = 0.0
    while (y, m) < (year, month):
        fig = _month_figures(rules, _month_records(cur, emp_key, y, m), holidays_in(cur, y, m), y, m, today)
        base = max(0.0, monthly - fig["deductionDays"] * per_day + (per_day if fig["bonus"] else 0.0))
        carry = max(0.0, round(by_month.get((y, m), 0.0) + carry - base, 2))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return carry


def get_salary_report(user, name, year, month, override=None, rules: Rules | None = None):
    rules = rules or Rules()
    try:
        year, month = int(year), int(month)
        if not (1 <= month <= 12):
            raise ValueError
    except (TypeError, ValueError):
        return {"status": "error", "msg": "Year and month are not valid."}
    today = mc.today_ist()
    with db.cursor() as cur:
        emp = _find_employee(cur, name, active_only=False)
        if not emp:
            return {"status": "error", "msg": "Employee not found"}
        try:
            monthly = float(override or 0)
        except (TypeError, ValueError):
            monthly = 0
        if monthly <= 0:
            if emp["monthly_salary"] and float(emp["monthly_salary"]) > 0:
                monthly = float(emp["monthly_salary"])
            else:
                return {"status": "error", "msg": "Salary not set. Please set salary from Salary tab first."}
        recs = _month_records(cur, emp["employee_key"], year, month)
        advances = _advances_for(cur, emp["employee_key"], year, month)
        holidays = holidays_in(cur, year, month)
        carry = _carry_in(cur, emp["employee_key"], monthly, year, month, rules, today)
    fig = _month_figures(rules, recs, holidays, year, month, today)
    per_day = monthly / rules.base_days
    ded, stats = fig["deductionDays"], fig["stats"]
    bonus = per_day if fig["bonus"] else 0.0
    total_adv = sum(a["amount"] for a in advances)
    earned = max(0.0, monthly - ded * per_day + bonus)           # what the attendance leaves of the salary (never below nothing)
    net = earned - total_adv - carry                              # below nothing = more advance than salary: the balance moves to next month
    counted, percent = stat_percentages(stats, total_adv, monthly)
    return {"status": "ok", "employeeName": emp["employee_name"], "year": year, "month": month, "monthlySalary": monthly,
            "countedDays": counted, "percent": percent,
            "perDaySalary": round(per_day * 100) / 100, "baseDays": rules.base_days, "totalDeductionDays": ded,
            "deductionAmount": _round(ded * per_day), "totalAdvance": total_adv, "advances": advances, "netSalary": _round(net),
            "totalPaidDays": round(max(0, rules.base_days - ded) * 10) / 10 + (1 if bonus else 0), "stats": stats, "days": fig["days"],
            "bonus": _round(bonus), "bonusEarned": fig["bonus"], "monthOver": fig["monthOver"], "leaves": fig["leaves"],
            "leavesAfterOffset": fig["leavesAfterOffset"], "leaveDeductionDays": fig["leaveDeductionDays"], "offsetDays": fig["offsetDays"],
            "carryIn": _round(carry), "carryForward": _round(-net) if net < 0 else 0}


def stat_percentages(stats: dict, advance: float = 0, monthly: float = 0) -> tuple[int, dict]:
    """(days counted, % under each salary-slip card). The base is the days that count towards pay: present + late + half day + absent
    + incomplete - weekly offs and days still to come are left out. Absent already holds the sandwich days, so Sandwich is shown as its
    own share of the same base (the cards are not meant to add up to 100). Advance is a share of the gross salary."""
    counted = stats["present"] + stats["late"] + stats["halfDay"] + stats["absent"] + stats["incomplete"]

    def pct(n):
        return round(n * 100 / counted, 1) if counted else 0.0
    out = {k: pct(stats[k]) for k in ("present", "late", "halfDay", "absent", "sandwich", "incomplete")}
    out["advance"] = round(advance * 100 / monthly, 1) if monthly else 0.0
    return counted, out


# --- advances
def add_advance(user, name, amount, note, day=None):
    """`day` = the date the advance is for (yyyy-mm-dd or dd-mm-yyyy; default today; not in the future). It decides the month it is cut from."""
    try:
        amt = float(amount)
    except (TypeError, ValueError):
        amt = 0
    if not name or amt <= 0:
        return {"status": "error", "msg": "Valid name and amount required"}
    when = mc.today_ist()
    if day not in (None, ""):
        text = str(day).strip()
        try:
            when = date.fromisoformat(text[:10]) if text[:4].isdigit() else datetime.strptime(text[:10], "%d-%m-%Y").date()
        except ValueError:
            return {"status": "error", "msg": "The advance date is not valid."}
        if when > mc.today_ist():
            return {"status": "error", "msg": "An advance cannot be dated in the future."}
    with db.cursor() as cur:
        emp = _find_employee(cur, name, active_only=False)
        if not emp:
            return {"status": "error", "msg": "Employee not found. Pick the name from the list."}
        cur.execute("INSERT INTO fact_att_advance (employee_key, advance_date, amount, note, added_by_user_key) VALUES (%s, %s, %s, %s, %s)",
                    (emp["employee_key"], when, round(amt, 2), (note or "").strip() or None, user["user_key"]))
    return {"status": "ok", "name": emp["employee_name"], "amount": amt, "date": when.strftime("%d-%m-%Y")}


def get_all_advances(user, name=None):
    with db.cursor() as cur:
        cur.execute("SELECT a.advance_key, a.advance_date, a.created_at, a.amount, a.note, e.employee_name, u.display_name FROM fact_att_advance a "
                    "JOIN dim_att_employee e ON e.employee_key = a.employee_key LEFT JOIN dim_user u ON u.user_key = a.added_by_user_key "
                    "WHERE (%s::text IS NULL OR lower(e.employee_name) LIKE '%%' || lower(%s) || '%%') ORDER BY a.advance_date DESC, a.advance_key DESC",
                    (str(name).strip() or None if name else None,) * 2)
        return {"status": "ok", "advances": [{"id": r["advance_key"], "date": r["advance_date"].strftime("%d-%m-%Y"), "enteredAt": r["created_at"].astimezone(mc.IST).strftime("%d-%m-%Y %H:%M"),
                                              "name": r["employee_name"], "amount": float(r["amount"]), "note": r["note"] or "",
                                              "addedBy": r["display_name"] or "Owner"} for r in cur.fetchall()]}


def delete_advance(user, advance_id):
    with db.cursor() as cur:
        cur.execute("DELETE FROM fact_att_advance WHERE advance_key = %s RETURNING advance_key", (int(advance_id or 0),))
        if not cur.fetchone():
            return {"status": "error", "msg": "Invalid row"}
    return {"status": "ok"}


# --- employees and PINs
def get_all_employees(user):
    sync_members()
    with db.cursor() as cur:
        cur.execute("SELECT * FROM dim_att_employee ORDER BY lower(employee_name)")
        emps = cur.fetchall()
        cur.execute("SELECT el.employee_key, l.location_name FROM att_employee_location el "
                    "JOIN dim_att_location l ON l.location_key = el.location_key ORDER BY l.sort_order, l.location_key")
        places: dict[int, list[str]] = {}
        for r in cur.fetchall():
            places.setdefault(r["employee_key"], []).append(r["location_name"])
        cur.execute("SELECT employee_key, count(*) AS n FROM att_employee_face GROUP BY employee_key")
        faces = {r["employee_key"]: r["n"] for r in cur.fetchall()}
        return {"status": "ok", "employees": [{"name": r["employee_name"], "role": r["role_title"] or "", "active": r["is_active"],
                                               "addedOn": _dmy(r["added_on"]), "places": places.get(r["employee_key"], []),
                                               "faces": faces.get(r["employee_key"], 0)} for r in emps]}


def get_work_places(user):
    with db.cursor() as cur:
        cur.execute("SELECT location_name, icon FROM dim_att_location ORDER BY sort_order, location_key")
        return {"status": "ok", "places": [{"name": r["location_name"], "icon": r["icon"]} for r in cur.fetchall()]}


def set_employee_places(user, name, places):
    """Tag the work places an employee may mark attendance from. An empty list = any work place."""
    wanted = [str(p).strip().lower() for p in (places or []) if str(p).strip()]
    with db.cursor() as cur:
        emp = _need_emp(cur, name)
        cur.execute("SELECT location_key, location_name FROM dim_att_location")
        known = {r["location_name"].strip().lower(): r for r in cur.fetchall()}
        missing = [p for p in wanted if p not in known]
        if missing:
            return {"status": "error", "msg": "Unknown work place: " + ", ".join(missing)}
        keys = sorted({known[p]["location_key"] for p in wanted})
        cur.execute("DELETE FROM att_employee_location WHERE employee_key = %s", (emp["employee_key"],))
        for k in keys:
            cur.execute("INSERT INTO att_employee_location (employee_key, location_key) VALUES (%s, %s)", (emp["employee_key"], k))
        cur.execute("INSERT INTO admin_audit_log (admin_user_key, admin_username, action, target, details) VALUES (%s, %s, 'attendance.set_places', %s, %s)",
                    (user["user_key"], user["username"], emp["employee_name"], Json({"places": [known[p]["location_name"] for p in sorted(set(wanted))]})))
    return {"status": "ok", "name": emp["employee_name"], "count": len(keys)}


def add_employee(user, name, role):
    clean, role = " ".join(str(name or "").split()), str(role or "").strip()
    if not clean:
        return {"status": "error", "msg": "Name is required"}
    with db.cursor() as cur:
        cur.execute("UPDATE dim_user SET attendance_excluded = false WHERE attendance_excluded AND lower(btrim(display_name)) = lower(%s)", (clean,))
        ex = _find_employee(cur, clean, active_only=False)
        if ex:
            if not ex["is_active"]:
                cur.execute("UPDATE dim_att_employee SET is_active = true, role_title = COALESCE(NULLIF(%s, ''), role_title) WHERE employee_key = %s",
                            (role, ex["employee_key"]))
                return {"status": "reactivated", "name": ex["employee_name"]}
            return {"status": "error", "msg": "Employee already exists"}
        cur.execute("INSERT INTO dim_att_employee (employee_name, role_title) VALUES (%s, %s)", (clean[:100], role[:100] or None))
    return {"status": "ok", "name": clean}


def delete_employee(user, name):
    with db.cursor() as cur:
        cur.execute("UPDATE dim_att_employee SET is_active = false WHERE lower(btrim(employee_name)) = lower(btrim(%s)) RETURNING employee_key", (str(name or ""),))
        if not cur.fetchone():
            return {"status": "error", "msg": "Employee not found"}
    return {"status": "ok"}


def purge_employee(user, name, force=False, even_active=False):
    """Delete an employee for good: a REMOVED one, or with even_active (the list's own Delete button) one who still works here. An employee with attendance or advance history is only deleted when `force` says the history
    may go too (the page asks first and shows the counts). Their portal login is not touched, but it no longer adds them back to this
    list; adding the employee by name again does. Written to the audit log."""
    with db.cursor() as cur:
        cur.execute("SELECT employee_key, employee_name, is_active, user_key FROM dim_att_employee WHERE lower(btrim(employee_name)) = lower(btrim(%s))",
                    (str(name or ""),))
        emp = cur.fetchone()
        if not emp:
            return {"status": "error", "msg": "Employee not found"}
        if emp["is_active"] and not even_active:
            return {"status": "error", "msg": "Remove the employee first; only a removed employee can be deleted for good."}
        key = emp["employee_key"]
        cur.execute("SELECT count(*) AS n FROM fact_attendance WHERE employee_key = %s", (key,))
        days = cur.fetchone()["n"]
        cur.execute("SELECT count(*) AS n FROM fact_att_advance WHERE employee_key = %s", (key,))
        advances = cur.fetchone()["n"]
        if (days or advances) and not force:
            return {"status": "has_history", "attendance": days, "advances": advances, "name": emp["employee_name"]}
        cur.execute("SELECT attachment_key FROM att_employee_face WHERE employee_key = %s AND attachment_key IS NOT NULL "
                    "UNION SELECT photo_in_key FROM fact_attendance WHERE employee_key = %s AND photo_in_key IS NOT NULL "
                    "UNION SELECT photo_out_key FROM fact_attendance WHERE employee_key = %s AND photo_out_key IS NOT NULL", (key, key, key))
        files = [r["attachment_key"] for r in cur.fetchall()]
        cur.execute("DELETE FROM fact_attendance WHERE employee_key = %s", (key,))       # their punch checks go with it
        cur.execute("DELETE FROM fact_att_advance WHERE employee_key = %s", (key,))
        cur.execute("UPDATE dim_user SET attendance_excluded = true WHERE user_key = %s OR lower(btrim(display_name)) = lower(btrim(%s))",
                    (emp["user_key"], emp["employee_name"]))
        cur.execute("DELETE FROM dim_att_employee WHERE employee_key = %s", (key,))       # their face photos and work places go with it
        objects = []
        if files:
            cur.execute("DELETE FROM file_attachment WHERE attachment_key = ANY(%s) RETURNING object_key", (files,))
            objects = [r["object_key"] for r in cur.fetchall()]
        cur.execute("INSERT INTO admin_audit_log (admin_user_key, admin_username, action, target, details) VALUES (%s, %s, 'attendance.purge_employee', %s, %s)",
                    (user["user_key"], user["username"], emp["employee_name"], Json({"attendance_days": days, "advances": advances, "files": len(objects)})))
    if objects and attachments.configured():
        for object_key in objects:
            try:
                attachments.storage().delete_object(Bucket=attachments._bucket(), Key=object_key)
            except Exception:
                log.exception("could not remove a file of the deleted employee")
    return {"status": "ok", "name": emp["employee_name"], "attendance": days, "advances": advances}


def set_employee_pin(user, name, pin):
    pin = str(pin or "").strip()
    if not name or not pin:
        return {"status": "error", "msg": "Name aur PIN dono required hain"}
    if len(pin) < 4 or not pin.isdigit():
        return {"status": "error", "msg": "PIN kam se kam 4 digits ka hona chahiye (sirf numbers)"}
    with db.cursor() as cur:
        emp = _need_emp(cur, name)
        cur.execute("UPDATE dim_att_employee SET pin_hash = %s, pin_set_at = now(), pin_failed_count = 0, pin_locked_until = NULL WHERE employee_key = %s",
                    (auth.hash_password(pin), emp["employee_key"]))
        cur.execute("INSERT INTO admin_audit_log (admin_user_key, admin_username, action, target) VALUES (%s, %s, 'attendance.set_pin', %s)",
                    (user["user_key"], user["username"], emp["employee_name"]))
    return {"status": "ok", "action": "updated" if emp["pin_hash"] else "set", "name": emp["employee_name"]}


def get_all_pins(user):
    with db.cursor() as cur:
        cur.execute("SELECT employee_name, pin_set_at FROM dim_att_employee WHERE pin_hash IS NOT NULL ORDER BY lower(employee_name)")
        # the PIN itself is never readable again; the page only needs to know who has one
        return {"status": "ok", "pins": [{"name": r["employee_name"], "pin": "••••",
                                          "setOn": r["pin_set_at"].astimezone(mc.IST).strftime("%d-%m-%Y %H:%M") if r["pin_set_at"] else ""}
                                         for r in cur.fetchall()]}


# --- reports
def _fmt_month_days(year: int, month: int) -> int:
    if not (1 <= month <= 12 and 2000 <= year <= 2100):
        raise ValueError("month / year out of range")
    return (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)).day


def get_monthly_report(user, name, year, month):
    rules = Rules()
    try:
        year, month = int(year), int(month)
        _fmt_month_days(year, month)
    except (TypeError, ValueError):
        return {"status": "error", "msg": "Year and month are not valid."}
    with db.cursor() as cur:
        emp = _find_employee(cur, name, active_only=False)
        recs = _month_records(cur, emp["employee_key"], year, month) if emp else {}
        holidays = holidays_in(cur, year, month)
    return _monthly_from(rules, recs, year, month, holidays)


def _monthly_from(rules: Rules, recs: dict, year: int, month: int, holidays: dict | None = None) -> dict:
    n = _fmt_month_days(year, month)
    holidays = holidays or {}
    today, days = mc.today_ist(), []
    stats = {"present": 0, "late": 0, "halfDay": 0, "absent": 0, "weeklyOff": 0, "holiday": 0, "incomplete": 0}
    for d in range(1, n + 1):
        dt = date(year, month, d)
        dow, rec = rules.js_dow(dt), recs.get(d)
        status, t_in, t_out, hrs = "", "", "", "—"
        if rec:
            status = rules.resolve(rec["final_status"], _mins(rec["check_in_time"]))
            t_in = _hhmm(rec["check_in_time"])
            t_out = _hhmm(rec["check_out_time"]) if rec["check_out_time"] else "—"
            hrs = _hours_text(rec["hours_worked_min"]) if rec["check_out_time"] else "—"
            key = {"Present": "present", "Late": "late", "Half Day": "halfDay", "Absent": "absent", "Incomplete": "incomplete"}.get(status)
            if key:
                stats[key] += 1
        elif dow == rules.off_day:
            status = "Weekly Off"
            stats["weeklyOff"] += 1
        elif d in holidays:
            status = "Holiday"
            stats["holiday"] += 1
        elif dt > today:
            status = "—"
        else:
            status = "Absent"
            stats["absent"] += 1
        days.append({"day": d, "dayName": JS_DAYS[dow], "date": dt.isoformat(), "status": status, "time": t_in, "checkoutTime": t_out,
                     "hoursWorked": hrs, "hasRecord": rec is not None, "site": (rec["location_name"] or "") if rec else "",
                     "corrected": bool(rec and rec.get("corrected_at")), "note": (rec.get("correction_note") or "") if rec else ""})
    stats["totalWorkingDays"] = n - stats["weeklyOff"] - stats["holiday"]
    stats["paidDays"] = stats["present"] + stats["late"] + stats["halfDay"] * 0.5
    return {"status": "ok", "days": days, "stats": stats}


def get_monthly_all(user, year, month):
    """Every active employee's month in one answer (the Excel export of the whole team): per employee the day-wise status, times and totals."""
    rules = Rules()
    try:
        year, month = int(year), int(month)
        _fmt_month_days(year, month)
    except (TypeError, ValueError):
        return {"status": "error", "msg": "Year and month are not valid."}
    out = []
    with db.cursor() as cur:
        cur.execute("SELECT employee_key, employee_name, role_title FROM dim_att_employee WHERE is_active ORDER BY lower(employee_name)")
        emps = cur.fetchall()
        holidays = holidays_in(cur, year, month)
        for e in emps:
            rep = _monthly_from(rules, _month_records(cur, e["employee_key"], year, month), year, month, holidays)
            out.append({"name": e["employee_name"], "role": e["role_title"] or "", "stats": rep["stats"], "days": rep["days"]})
    return {"status": "ok", "year": year, "month": month, "employees": out}


def get_salary_all(user, year, month):
    """The whole team's salary sheet for a month: one row per active employee (employees with no salary set are listed as such)."""
    rules = Rules()
    try:
        year, month = int(year), int(month)
        _fmt_month_days(year, month)
    except (TypeError, ValueError):
        return {"status": "error", "msg": "Year and month are not valid."}
    with db.cursor() as cur:
        cur.execute("SELECT employee_name, role_title FROM dim_att_employee WHERE is_active ORDER BY lower(employee_name)")
        emps = cur.fetchall()
    rows = []
    for e in emps:
        r = get_salary_report(user, e["employee_name"], year, month, None, rules)
        if r.get("status") != "ok":
            rows.append({"name": e["employee_name"], "role": e["role_title"] or "", "salarySet": False})
            continue
        s = r["stats"]
        rows.append({"name": e["employee_name"], "role": e["role_title"] or "", "salarySet": True, "monthlySalary": r["monthlySalary"],
                     "perDay": r["perDaySalary"], "present": s["present"], "late": s["late"], "halfDay": s["halfDay"], "absent": s["absent"],
                     "sandwich": s["sandwich"], "incomplete": s["incomplete"], "weeklyOff": s["weeklyOff"], "deductionDays": r["totalDeductionDays"],
                     "deductionAmount": r["deductionAmount"], "advance": r["totalAdvance"], "bonus": r["bonus"], "carryIn": r["carryIn"],
                     "netSalary": r["netSalary"], "paidDays": r["totalPaidDays"]})
    return {"status": "ok", "year": year, "month": month, "baseDays": rules.base_days, "rows": rows}


# --- the admin corrects a wrongly punched day (only an admin; every change is in the audit log and marked on the day)
CORRECTABLE = ("Present", "Late", "Half Day", "Absent")


def _admin_only(user) -> None:
    if user["role"] != "admin":
        raise HTTPException(403, "Only the admin can correct or edit attendance.")


def _parse_hhmm(text, what: str, required: bool) -> time | None:
    text = str(text or "").strip()
    if not text:
        if required:
            raise HTTPException(422, f"{what} is required.")
        return None
    try:
        h, m = (int(x) for x in text.split(":")[:2])
        return time(h, m)
    except (ValueError, TypeError):
        raise HTTPException(422, f"{what} is not a valid time (use HH:MM).")


def _day_of(text) -> date:
    try:
        d = date.fromisoformat(str(text or "").strip())
    except ValueError:
        raise HTTPException(422, "The date is not valid.")
    if d > mc.today_ist():
        raise HTTPException(422, "Attendance cannot be set for a future day.")
    return d


def _snapshot(r: dict | None) -> dict | None:
    return None if r is None else {"in": _hhmm(r["check_in_time"]), "out": _hhmm(r["check_out_time"]), "status": r["final_status"],
                                   "site": r.get("location_name") or ""}


def correct_attendance(user, data):
    """data: {name, date, checkIn, checkOut?, status? (blank = worked out from the times by the rules), site?, reason}. Updates the day, or adds it
    when the person has no punch that day. A correction never sends a WhatsApp message."""
    _admin_only(user)
    data = data or {}
    rules = Rules()
    day = _day_of(data.get("date"))
    t_in = _parse_hhmm(data.get("checkIn"), "Check-in time", True)
    t_out = _parse_hhmm(data.get("checkOut"), "Check-out time", False)
    reason = " ".join(str(data.get("reason") or "").split())[:200]
    if not reason:
        raise HTTPException(422, "Write the reason for the correction (it is kept with the day).")
    forced = str(data.get("status") or "").strip()
    if forced and forced not in CORRECTABLE:
        raise HTTPException(422, "Status must be Present, Late, Half Day or Absent (or left blank).")
    in_min, out_min = _mins(t_in), _mins(t_out)
    if t_out is not None and out_min < in_min:
        raise HTTPException(422, "Check-out cannot be before check-in.")
    hours_min = _hours(in_min, out_min)[1] if t_out is not None else None
    status = forced or (rules.final_status(in_min, out_min) if t_out is not None else "Incomplete")
    with db.cursor() as cur:
        emp = _find_employee(cur, data.get("name"), active_only=False)
        if not emp:
            raise HTTPException(404, "Employee not found")
        loc_key = None
        site = str(data.get("site") or "").strip()
        if site:
            cur.execute("SELECT location_key FROM dim_att_location WHERE lower(btrim(location_name)) = lower(%s)", (site,))
            loc = cur.fetchone()
            if not loc:
                raise HTTPException(422, "Choose the place from the list.")
            loc_key = loc["location_key"]
        existing = _today_row(cur, emp["employee_key"], day)
        source = "Manual (Owner)" if t_out is not None else None
        if existing:
            cur.execute("UPDATE fact_attendance SET check_in_time = %s, check_out_time = %s, checkout_source = %s, hours_worked_min = %s, final_status = %s, "
                        "location_key = COALESCE(%s, location_key), corrected_at = now(), corrected_by_user_key = %s, correction_note = %s, updated_at = now() "
                        "WHERE attendance_key = %s", (t_in, t_out, source, hours_min, status, loc_key, user["user_key"], reason, existing["attendance_key"]))
        else:
            cur.execute("INSERT INTO fact_attendance (employee_key, work_date, check_in_time, check_out_time, checkout_source, hours_worked_min, final_status, "
                        "location_key, wa_status, corrected_at, corrected_by_user_key, correction_note) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now(), %s, %s)",
                        (emp["employee_key"], day, t_in, t_out, source, hours_min, status, loc_key, WA["SKIPPED"], user["user_key"], reason))
        cur.execute("INSERT INTO admin_audit_log (admin_user_key, admin_username, action, target, details) VALUES (%s, %s, 'attendance.correct', %s, %s)",
                    (user["user_key"], user["username"], f"{emp['employee_name']} {day.isoformat()}",
                     Json({"before": _snapshot(existing), "after": {"in": _hhmm(t_in), "out": _hhmm(t_out), "status": status, "site": site}, "reason": reason})))
    return {"status": "ok", "created": existing is None, "finalStatus": status, "hoursWorked": _hours_text(hours_min) if t_out is not None else "—"}


def delete_attendance(user, data):
    """data: {name, date, reason}. Removes a punch made by mistake - the day then counts like any day with no punch (absent, or the weekly off)."""
    _admin_only(user)
    data = data or {}
    day = _day_of(data.get("date"))
    reason = " ".join(str(data.get("reason") or "").split())[:200]
    if not reason:
        raise HTTPException(422, "Write the reason (it is kept in the audit log).")
    with db.cursor() as cur:
        emp = _find_employee(cur, data.get("name"), active_only=False)
        if not emp:
            raise HTTPException(404, "Employee not found")
        row = _today_row(cur, emp["employee_key"], day)
        if not row:
            raise HTTPException(404, "There is no attendance on that day.")
        cur.execute("DELETE FROM fact_attendance WHERE attendance_key = %s", (row["attendance_key"],))
        cur.execute("INSERT INTO admin_audit_log (admin_user_key, admin_username, action, target, details) VALUES (%s, %s, 'attendance.delete', %s, %s)",
                    (user["user_key"], user["username"], f"{emp['employee_name']} {day.isoformat()}", Json({"before": _snapshot(row), "reason": reason})))
    return {"status": "ok"}


def _working_days_back(rules: Rules, count: int, limit: int) -> list[date]:
    """The last `count` working days before today: weekly offs and public holidays are not working days."""
    with db.cursor() as cur:
        cur.execute("SELECT holiday_date FROM att_holiday WHERE holiday_date >= %s", (mc.today_ist() - timedelta(days=limit + 1),))
        holidays = {r["holiday_date"] for r in cur.fetchall()}
    out, d, scanned = [], mc.today_ist(), 0
    while len(out) < count and scanned < limit:
        d -= timedelta(days=1)
        scanned += 1
        if not rules.is_off(d) and d not in holidays:
            out.append(d)
    return out


# --- public holidays (Attendance owner dashboard > Employees)
def get_holidays(user, year=None):
    try:
        year = int(year or mc.today_ist().year)
    except (TypeError, ValueError):
        return {"status": "error", "msg": "Year is not valid."}
    with db.cursor() as cur:
        cur.execute("SELECT holiday_date, holiday_name FROM att_holiday WHERE extract(year FROM holiday_date) = %s ORDER BY holiday_date", (year,))
        return {"status": "ok", "year": year, "holidays": [{"date": r["holiday_date"].isoformat(), "name": r["holiday_name"]} for r in cur.fetchall()]}


def add_holiday(user, day, name):
    try:
        d = date.fromisoformat(str(day or "")[:10])
    except ValueError:
        return {"status": "error", "msg": "Choose the date of the holiday."}
    name = " ".join(str(name or "").split())[:80]
    if not name:
        return {"status": "error", "msg": "Give the holiday a name (e.g. Diwali)."}
    with db.cursor() as cur:
        cur.execute("INSERT INTO att_holiday (holiday_date, holiday_name, created_by_user_key) VALUES (%s, %s, %s) "
                    "ON CONFLICT (holiday_date) DO UPDATE SET holiday_name = EXCLUDED.holiday_name", (d, name, user["user_key"]))
        cur.execute("INSERT INTO admin_audit_log (admin_user_key, admin_username, action, target) VALUES (%s, %s, 'attendance.add_holiday', %s)",
                    (user["user_key"], user["username"], f"{d.isoformat()} {name}"))
    return {"status": "ok", "date": d.isoformat(), "name": name}


def delete_holiday(user, day):
    try:
        d = date.fromisoformat(str(day or "")[:10])
    except ValueError:
        return {"status": "error", "msg": "Date is not valid."}
    with db.cursor() as cur:
        cur.execute("DELETE FROM att_holiday WHERE holiday_date = %s RETURNING holiday_name", (d,))
        row = cur.fetchone()
        if not row:
            return {"status": "error", "msg": "That holiday was not found."}
        cur.execute("INSERT INTO admin_audit_log (admin_user_key, admin_username, action, target) VALUES (%s, %s, 'attendance.delete_holiday', %s)",
                    (user["user_key"], user["username"], f"{d.isoformat()} {row['holiday_name']}"))
    return {"status": "ok"}


def get_absent_streak(user, days):
    rules = Rules()
    try:
        days = int(days)
    except (TypeError, ValueError):
        days = 0
    if days < 1:
        return {"status": "error", "msg": "Invalid days"}
    wd = _working_days_back(rules, days, days * 3)
    if not wd:
        return {"status": "ok", "days": days, "workingDays": 0, "employees": []}
    with db.cursor() as cur:
        cur.execute("SELECT employee_key, employee_name, role_title FROM dim_att_employee WHERE is_active ORDER BY lower(employee_name)")
        emps = cur.fetchall()
        cur.execute("SELECT employee_key, work_date, check_in_time, final_status FROM fact_attendance WHERE work_date = ANY(%s)", (wd,))
        present = {(r["employee_key"], r["work_date"]) for r in cur.fetchall()
                   if rules.resolve(r["final_status"], _mins(r["check_in_time"])) != "Absent"}
    out = [{"name": e["employee_name"], "role": e["role_title"] or ""} for e in emps
           if not any((e["employee_key"], d) in present for d in wd)]
    return {"status": "ok", "days": days, "workingDays": len(wd), "fromDate": _dmy(wd[-1]), "toDate": _dmy(wd[0]), "employees": out}


def get_employee_streak(user, name):
    rules = Rules()
    if not name:
        return {"status": "error", "msg": "Name required"}
    wd = _working_days_back(rules, 30, 90)
    with db.cursor() as cur:
        emp = _find_employee(cur, name, active_only=False)
        cur.execute("SELECT work_date, check_in_time, check_out_time, hours_worked_min, final_status FROM fact_attendance WHERE employee_key = %s "
                    "AND work_date = ANY(%s)", (emp["employee_key"] if emp else 0, wd))
        att = {r["work_date"]: r for r in cur.fetchall()}
    out, streak, max_streak = [], 0, 0
    tot = {"Absent": 0, "Present": 0, "Late": 0, "Half Day": 0}
    for d in wd:
        rec = att.get(d)
        if rec:
            status = rules.resolve(rec["final_status"], _mins(rec["check_in_time"]))
            t_in, t_out = _hhmm(rec["check_in_time"]), _hhmm(rec["check_out_time"]) if rec["check_out_time"] else "—"
            hrs = _hours_text(rec["hours_worked_min"]) if rec["check_out_time"] else "—"
        else:
            status, t_in, t_out, hrs = "Absent", "", "", "—"
        if status in tot:
            tot[status] += 1
        streak = streak + 1 if status == "Absent" else 0
        max_streak = max(max_streak, streak)
        out.append({"date": _dmy(d), "status": status, "time": t_in, "checkoutTime": t_out, "hoursWorked": hrs})
    current = 0
    for d in out:
        if d["status"] in ("Absent", "Incomplete"):
            current += 1
        else:
            break
    return {"status": "ok", "employeeName": name, "days": out, "currentStreak": current, "maxStreak": max_streak, "totalAbsent": tot["Absent"],
            "totalPresent": tot["Present"], "totalLate": tot["Late"], "totalHalfDay": tot["Half Day"], "workingDays": len(wd)}


# (name, function, takes the old password argument first)
OWNER = {
    "verifyOwnerPassword": lambda u, a: {"ok": True},
    "getEmployees": lambda u, a: get_employees(),
    "getTodayAttendance": lambda u, a: get_today_attendance(u),
    "manualCheckout": lambda u, a: manual_checkout(u, a[1], a[2] if len(a) > 2 else None),
    "getAllSalaries": lambda u, a: get_all_salaries(u),
    "setEmployeeSalary": lambda u, a: set_employee_salary(u, a[1], a[2]),
    "getAllAdvances": lambda u, a: get_all_advances(u, a[1] if len(a) > 1 else None),
    "addAdvancePayment": lambda u, a: add_advance(u, a[1], a[2], a[3] if len(a) > 3 else "", a[4] if len(a) > 4 else None),
    "deleteAdvance": lambda u, a: delete_advance(u, a[1]),
    "getSalaryReport": lambda u, a: get_salary_report(u, a[1], a[2], a[3], a[4] if len(a) > 4 else None),
    "getMonthlyReport": lambda u, a: get_monthly_report(u, a[1], a[2], a[3]),
    "getMonthlyAll": lambda u, a: get_monthly_all(u, a[1], a[2]),
    "getSalaryAll": lambda u, a: get_salary_all(u, a[1], a[2]),
    "correctAttendance": lambda u, a: correct_attendance(u, a[1]),
    "deleteAttendance": lambda u, a: delete_attendance(u, a[1]),
    "getAbsentStreak": lambda u, a: get_absent_streak(u, a[1]),
    "getEmployeeStreak": lambda u, a: get_employee_streak(u, a[1]),
    "getAllEmployees": lambda u, a: get_all_employees(u),
    "getWorkPlaces": lambda u, a: get_work_places(u),
    "setEmployeePlaces": lambda u, a: set_employee_places(u, a[1], a[2] if len(a) > 2 else []),
    "addEmployee": lambda u, a: add_employee(u, a[1], a[2] if len(a) > 2 else ""),
    "deleteEmployee": lambda u, a: delete_employee(u, a[1]),
    "purgeEmployee": lambda u, a: purge_employee(u, a[1], len(a) > 2 and bool(a[2]), len(a) > 3 and bool(a[3])),
    "getHolidays": lambda u, a: get_holidays(u, a[1] if len(a) > 1 else None),
    "addHoliday": lambda u, a: add_holiday(u, a[1], a[2] if len(a) > 2 else ""),
    "deleteHoliday": lambda u, a: delete_holiday(u, a[1]),
    "getAllPINs": lambda u, a: get_all_pins(u),
    "setEmployeePIN": lambda u, a: set_employee_pin(u, a[1], a[2]),
    "getPunchReviews": lambda u, a: get_punch_reviews(u, a[1] if len(a) > 1 else 14),
    "reviewPunch": lambda u, a: review_punch(u, a[1], a[2], a[3], a[4] if len(a) > 4 else ""),
    "getEmployeeFaces": lambda u, a: get_employee_faces(u, a[1]),
    "addEmployeeFace": lambda u, a: add_employee_face(u, a[1], a[2]),
    "deleteEmployeeFace": lambda u, a: delete_employee_face(u, a[1]),
}


@router.post("/owner/rpc")
def owner_rpc(body: RpcIn, user=Depends(OWNER_DEP)):
    if body.action in ("correctAttendance", "deleteAttendance", "manualCheckout", "setEmployeeSalary", "addAdvancePayment", "deleteAdvance", "addEmployee", "deleteEmployee", "purgeEmployee", "setEmployeePIN", "setEmployeePlaces", "addHoliday", "deleteHoliday"):
        access.require_edit(user, OWNER_PAGE)
    if body.action in ("reviewPunch", "addEmployeeFace", "deleteEmployeeFace"):
        access.require_edit(user, OWNER_PAGE)
    fn = OWNER.get(body.action)
    if not fn:
        raise HTTPException(404, "Unknown action")
    try:
        return fn(user, body.args)
    except HTTPException as e:
        return {"status": "error", "msg": e.detail}
    except IndexError:
        return {"status": "error", "msg": "Missing information."}


@router.get("/owner/me")
def owner_me(user=Depends(OWNER_DEP)):
    return {"ok": True, "name": user["display_name"], "role": user["role"], "canCorrect": user["role"] == "admin"}


# ------------------------------------------------------------------ the 8 PM auto check-out and the five-minute WhatsApp retry
def auto_checkout(now: datetime | None = None) -> int:
    """Everyone who checked in today and never checked out is checked out at the auto time (default 8 PM). One summary message."""
    rules, now = Rules(), now or _now()
    day = now.date()
    done: list[dict] = []
    with db.cursor() as cur:
        cur.execute(ROW_SQL + " WHERE a.work_date = %s AND a.check_out_time IS NULL ORDER BY a.check_in_time FOR UPDATE OF a", (day,))
        for r in cur.fetchall():
            in_min = _mins(r["check_in_time"])
            status = rules.final_status(in_min, rules.auto_out)
            _, hmin = _hours(in_min, rules.auto_out)
            cur.execute("UPDATE fact_attendance SET check_out_time = %s, checkout_source = 'Auto (8 PM)', hours_worked_min = %s, final_status = %s, "
                        "wa_status = %s, updated_at = now() WHERE attendance_key = %s",
                        (time(rules.auto_out // 60, rules.auto_out % 60), hmin, status,
                         WA["SKIPPED"] if r["skip_whatsapp"] else WA["AUTO_DONE"], r["attendance_key"]))
            if not r["skip_whatsapp"]:
                done.append({"name": r["employee_name"], "in": _hhmm(r["check_in_time"]), "status": status})
    if done:
        lines = "\n".join(f"{i}. *{d['name']}* — In {_to12h(d['in'])} → {d['status']}" for i, d in enumerate(done, 1))
        _send("att_auto_summary", {"auto_time": _to12h(rules.auto_out_text), "list": lines, "date": day.strftime("%d %b %Y")},
              "AUTO-SUMMARY", f"{len(done)} employees")
    return len(done)


def run_jobs(now: datetime | None = None) -> dict:
    """Called every minute by the background thread."""
    rules, now = Rules(), now or _now()
    out = {"retried": None, "auto": None}
    if now.minute % 5 == 0:
        out["retried"] = process_pending_whatsapp()
    if now.hour * 60 + now.minute >= rules.auto_run_at:
        # The lock is held on its own connection: the sends below commit row by row on theirs. Run inside one cursor, they would all
        # share its transaction, and a late failure would roll back rows whose message had already gone out (sent again next time).
        with db.advisory_lock(AUTO_RUN_LOCK) as got:
            if got:
                with db.cursor() as cur:
                    cur.execute("SELECT 1 FROM att_auto_run WHERE run_date = %s", (now.date(),))
                    done_today = cur.fetchone() is not None
                if not done_today:
                    process_pending_whatsapp()
                    n = auto_checkout(now)
                    with db.cursor() as cur:
                        cur.execute("INSERT INTO att_auto_run (run_date, closed) VALUES (%s, %s) ON CONFLICT DO NOTHING", (now.date(), n))
                        cur.execute("DELETE FROM att_wa_log WHERE log_key < (SELECT COALESCE(max(log_key), 0) - 3000 FROM att_wa_log)")
                    out["auto"] = n
    return out


def start_scheduler():
    if os.environ.get("VT_SCHEDULER", "on").lower() == "off":
        return None
    s = daily_reports.Scheduler(run_jobs, "attendance-jobs")
    s.start()
    return s
