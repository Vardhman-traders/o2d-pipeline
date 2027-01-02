"""Delegation module: managers hand out dated tasks, staff mark them done (optionally with a photo), the manager approves,
sends back or rejects, and every staff member is scored and tracked week by week (Green / Yellow / Red, planned vs actual).

How it works:
  - staff are the same people as everywhere else (dim_user); "Admin / Manager / Staff" is worked out from the pages a person
    holds (Setup > Access);
  - the scoring numbers and the first day of the week are settings (Setup > Module settings), not constants in code;
  - revisions and deadline extensions are counted separately, so the weekly view never has to guess how many of each there were;
  - proof photos go to private storage with short-lived links.
"""
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException
from psycopg2 import errors as pgerr
from pydantic import BaseModel, ConfigDict

from . import access, attachments, auth, checklist, db, modcommon as mc, notify, roles
from .admin import audit

router = APIRouter(prefix="/delegation", tags=["delegation"])
ANY = auth.require_roles(*roles.ALL_ROLES)
PAGES = ("deleg_mine", "deleg_week", "deleg_scoreboard", "deleg_manage")

TASK_SELECT = """
SELECT t.task_key, t.task_no, u.username AS staff_id, u.display_name AS staff_name, u.role AS staff_role,
       t.description, ad.full_date AS assigned_date, dd.full_date AS due_date, t.status, t.extra_work_notes, t.remark,
       t.score, t.revision_count, t.extension_count, t.staff_user_key
FROM fact_task t
JOIN dim_user u ON u.user_key = t.staff_user_key
JOIN dim_date ad ON ad.date_key = t.assigned_date_key
JOIN dim_date dd ON dd.date_key = t.due_date_key
"""


# ------------------------------------------------------------------ who is who
def _who(user) -> str:
    """Admin / Manager / Staff, from the pages the person holds."""
    if user["role"] == "admin":
        return "Admin"
    if user.get("must_change_password"):
        raise HTTPException(403, "Password change required. POST /auth/change-password first.")
    held = access.effective_access(user)
    if "deleg_manage" in held:
        return "Manager"
    if (set(PAGES) | set(checklist.PAGES)) & set(held):
        return "Staff"
    raise HTTPException(403, access.NO_ACCESS_MESSAGE)


def _privileged(who: str) -> bool:
    return who in ("Admin", "Manager")


def _need_manager(user) -> str:
    who = _who(user)
    if not _privileged(who):
        raise HTTPException(403, "Only a manager or admin can do this.")
    access.require_edit(user, "deleg_manage")
    return who


def _may_edit_tasks(user) -> bool:
    """The admin always; anyone else only with the page "Delegation - Edit tasks" at full (not View only) access - Setup > Access."""
    return user["role"] == "admin" or access.effective_access(user).get("deleg_edit") == "edit"


def _need_editor(user):
    _who(user)
    if not _may_edit_tasks(user):
        raise HTTPException(403, "Only an admin, or someone given \"Delegation - Edit tasks\" in Setup > Access, can edit a task.")


def _need_page(user, page: str):
    held = access.effective_access(user)
    if user["role"] != "admin" and page not in held:
        raise HTTPException(403, access.NO_ACCESS_MESSAGE)


def _settings() -> dict:
    return {"on_time": mc.int_setting("deleg_on_time_score", 10), "late": mc.int_setting("deleg_late_score", -5),
            "revise": mc.int_setting("deleg_revise_penalty", -3), "extend": mc.int_setting("deleg_extend_penalty", -5),
            "extra_entry": mc.int_setting("deleg_extra_entry_score", 5), "extra_hour": mc.int_setting("deleg_extra_hour_score", 0),
            "week_start": mc.int_setting("deleg_week_start_dow", 6)}


def assignable_staff() -> list[dict]:
    """Everyone who works through Delegation and is not a manager/admin (the people tasks are handed to)."""
    mine, managers = access.users_with_page("deleg_mine"), access.users_with_page("deleg_manage")
    keys = sorted(mine - managers)
    if not keys:
        return []
    with db.cursor() as cur:
        cur.execute("SELECT user_key, username, display_name FROM dim_user WHERE user_key = ANY(%s) ORDER BY lower(display_name)", (keys,))
        return [{"id": r["username"], "name": r["display_name"], "user_key": r["user_key"]} for r in cur.fetchall()]


def _staff_by_username(cur, username: str) -> dict | None:
    cur.execute("SELECT user_key, username, display_name FROM dim_user WHERE lower(username) = lower(%s) AND password_hash <> %s",
                (username, auth.DISABLED_HASH))
    return cur.fetchone()


@router.get("/me")
def me(user=Depends(ANY)):
    """Who the screen is for: id (username), name and Admin / Manager / Staff, plus which sub pages are switched on."""
    who = _who(user)
    held = access.effective_access(user)
    return {"success": True, "id": user["username"], "name": user["display_name"], "role": who,
            "pages": sorted(p for p in PAGES + checklist.PAGES if user["role"] == "admin" or p in held),
            "canWrite": user["role"] == "admin" or not access.is_view_only(user, "deleg_manage"),
            "canEditTasks": _may_edit_tasks(user),
            "photosEnabled": attachments.configured(),
            "scoring": {k: v for k, v in _settings().items() if k in ("on_time", "late", "revise", "extend", "extra_entry", "extra_hour")}}


# ------------------------------------------------------------------ tasks
def _deadline_state(r: dict, today: date) -> str:
    if r["status"] == "Pending":
        if r["due_date"] < today:
            return "overdue"
        return "today" if r["due_date"] == today else "ontime"
    return "late" if (r["score"] is not None and r["score"] < 0) else "done"


def _task(r: dict, today: date, photos: dict) -> dict:
    urls = photos.get(r["task_key"]) or []
    return {"taskId": r["task_no"], "assignedRole": r["staff_role"], "assignedName": r["staff_name"], "assignedId": r["staff_id"],
            "taskDesc": r["description"], "date": r["assigned_date"].isoformat(), "dueDate": r["due_date"].isoformat(),
            "status": r["status"], "extraWork": r["extra_work_notes"] or "", "photoUrl": urls[-1] if urls else "",
            "remark": r["remark"] or "", "score": r["score"], "deadlineState": _deadline_state(r, today)}


@router.get("/tasks")
def tasks(due: str = "", user=Depends(ANY)):
    """A staff member gets their own tasks; a manager or admin gets everyone's (the old privacy filter)."""
    who = _who(user)
    due_d = mc.parse_date(due, "Due date")
    where, params = ["TRUE"], []
    if not _privileged(who):
        where.append("t.staff_user_key = %s"); params.append(user["user_key"])
    if due_d:
        where.append("dd.full_date = %s"); params.append(due_d)
    with db.cursor() as cur:
        cur.execute(TASK_SELECT + " WHERE " + " AND ".join(where) + " ORDER BY t.task_key DESC LIMIT 3000", params)
        rows = cur.fetchall()
    photos = attachments.file_urls("delegation", [r["task_key"] for r in rows], "proof")
    today = mc.today_ist()
    return [_task(r, today, photos) for r in rows]


@router.get("/staff")
def staff(user=Depends(ANY)):
    _need_manager_or_week(user)
    return [{"id": s["id"], "name": s["name"]} for s in assignable_staff()]


def _need_manager_or_week(user):
    """Who may see the list of staff: managers and admins, and anyone allowed to edit tasks (the edit form offers the same list)."""
    if not (_privileged(_who(user)) or _may_edit_tasks(user)):
        raise HTTPException(403, "Only a manager or admin can do this.")


class AssignIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    staffId: str = ""
    staffName: str = ""
    desc: str = ""
    dueDate: str = ""


@router.post("/tasks")
def assign(body: AssignIn, user=Depends(ANY)):
    _need_manager(user)
    desc = body.desc.strip()
    if not body.staffId or not desc or not body.dueDate:
        return "All fields including deadline are required!"
    due = mc.parse_date(body.dueDate, "Deadline")
    if due < mc.today_ist():
        return "The deadline cannot be in the past."
    try:
        with db.cursor() as cur:
            person = _staff_by_username(cur, body.staffId)
            if not person:
                return "Staff not found!"
            if person["user_key"] not in {s["user_key"] for s in assignable_staff()}:   # the people the screen offers: staff, not managers / admins
                return "That person cannot be given tasks - tasks go to staff who use Delegation (not to managers)."
            cur.execute("INSERT INTO fact_task (staff_user_key, assigned_by_user_key, description, assigned_date_key, due_date_key) "
                        "VALUES (%s, %s, %s, %s, %s) RETURNING task_no", (person["user_key"], user["user_key"], desc, mc.date_key(mc.today_ist()), mc.date_key(due)))
            task_no = cur.fetchone()["task_no"]
    except pgerr.ForeignKeyViolation as e:
        raise mc.date_fk_error(e)
    _tell_assigned(person, desc, due, user, task_no)
    return f"Task assigned to {person['display_name']} — due {due.isoformat()}!"


def _tell_assigned(person: dict, desc: str, due: date, by_user: dict, task_no: str) -> None:
    """WhatsApp + the web bell for the person the task is for (and the EA / admin when Setup > WhatsApp says so)."""
    notify.fire("deleg_assigned", {"name": person["display_name"], "task": desc, "due": f"{due:%d-%m-%Y}", "task_id": task_no,
                                   "assigned_by": by_user.get("display_name") or by_user["username"]}, assignee_user_key=person["user_key"], actor_user_key=by_user["user_key"])


class PhotoIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    notes: str = ""
    photo: str = ""


def _attach(user, record_key: int, kind: str, data_url: str) -> str:
    """Store the photo if there is one. Returns a sentence to add to the message when it could not be kept."""
    if not data_url:
        return ""
    if not attachments.configured():
        return " (Photo storage is not set up yet, so the photo was not saved.)"
    try:
        attachments.put_data_url("delegation", record_key, kind, user, data_url)
    except HTTPException as e:
        return f" (Photo not saved: {e.detail})"
    return ""


@router.post("/tasks/{task_no}/complete")
def complete(task_no: str, body: PhotoIn, user=Depends(ANY)):
    """Staff submits their own pending task: scored on time / late, plus any earlier revision and extension penalties."""
    _who(user)
    s = _settings()
    with db.cursor() as cur:
        cur.execute(TASK_SELECT + " WHERE t.task_no = %s FOR UPDATE OF t", (task_no,))
        r = cur.fetchone()
        if not r:
            return "Task Not Found"
        if r["staff_user_key"] != user["user_key"] and user["role"] != "admin":
            return "You can only complete your own tasks."
        if r["status"] != "Pending":
            return "This task is not pending any more."
        today = mc.today_ist()
        base = s["on_time"] if today <= r["due_date"] else s["late"]
        score = base + r["revision_count"] * s["revise"] + r["extension_count"] * s["extend"]
        cur.execute("UPDATE fact_task SET status = 'Completed By Staff', completed_date_key = %s, score = %s, "
                    "extra_work_notes = COALESCE(NULLIF(%s, ''), extra_work_notes), updated_at = now() WHERE task_key = %s",
                    (mc.date_key(today), score, body.notes.strip(), r["task_key"]))
    extra = _attach(user, r["task_key"], "proof", body.photo)
    notify.fire("deleg_done", {"name": r["staff_name"], "task": r["description"], "due": f"{r['due_date']:%d-%m-%Y}", "task_id": task_no,
                               "timing": "on time" if today <= r["due_date"] else "late", "score": score, "notes": body.notes.strip() or "-"},
                assignee_user_key=r["staff_user_key"], actor_user_key=user["user_key"])
    return (f"Task submitted! +{score} points." if score > 0 else f"Task submitted — {score} points.") + extra


class EditIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    staffId: str = ""
    desc: str = ""
    dueDate: str = ""


@router.put("/tasks/{task_no}")
def edit_task(task_no: str, body: EditIn, user=Depends(ANY)):
    """Change a task's wording, the person it is for or its deadline - the admin, or anyone given "Delegation - Edit tasks" (Setup > Access).
    The person can only be changed while the task is still pending (a finished task keeps its owner and its points). Points, revision and
    extension counts are never touched here. A deadline cannot be moved into the past."""
    _need_editor(user)
    desc = body.desc.strip()
    if not desc or not body.dueDate:
        return "Task detail and deadline are required!"
    due = mc.parse_date(body.dueDate, "Deadline")
    try:
        with db.cursor() as cur:
            cur.execute(TASK_SELECT + " WHERE t.task_no = %s FOR UPDATE OF t", (task_no,))
            r = cur.fetchone()
            if not r:
                return "Task Not Found"
            person = r if not body.staffId or body.staffId.lower() == r["staff_id"].lower() else None
            reassigned = person is None
            if reassigned:
                if r["status"] != "Pending":
                    return "Only a task that is still pending can be given to someone else."
                person = _staff_by_username(cur, body.staffId)
                if not person:
                    return "Staff not found!"
                if person["user_key"] not in {s["user_key"] for s in assignable_staff()}:
                    return "That person cannot be given tasks - tasks go to staff who use Delegation (not to managers)."
            if due != r["due_date"] and due < mc.today_ist():
                return "The deadline cannot be moved into the past."
            changes = {k: v for k, v in (("description", [r["description"], desc] if desc != r["description"] else None),
                                         ("due", [r["due_date"].isoformat(), due.isoformat()] if due != r["due_date"] else None),
                                         ("staff", [r["staff_id"], person["username"] if reassigned else r["staff_id"]] if reassigned else None)) if v}
            if not changes:
                return "Nothing was changed."
            new_key = person["user_key"] if reassigned else r["staff_user_key"]
            cur.execute("UPDATE fact_task SET description = %s, due_date_key = %s, staff_user_key = %s, updated_at = now() WHERE task_key = %s",
                        (desc, mc.date_key(due), new_key, r["task_key"]))
            audit(cur, user, "delegation.edit", task_no, changes)
    except pgerr.ForeignKeyViolation as e:
        raise mc.date_fk_error(e)
    if reassigned:      # it is a new task for the new person
        _tell_assigned(person, desc, due, user, task_no)
    return "Task updated" + (f" and given to {person['display_name']}." if reassigned else ".")


@router.delete("/tasks/{task_no}")
def delete_task(task_no: str, user=Depends(ANY)):
    """Remove a task for good (its photos go with it, and its points leave the scoreboard) - the admin, or anyone given
    "Delegation - Edit tasks". What it was stays in the audit log."""
    _need_editor(user)
    with db.cursor() as cur:
        cur.execute(TASK_SELECT + " WHERE t.task_no = %s FOR UPDATE OF t", (task_no,))
        r = cur.fetchone()
        if not r:
            return "Task Not Found"
        cur.execute("DELETE FROM file_attachment WHERE module = 'delegation' AND record_key = %s AND kind = 'proof'", (r["task_key"],))
        cur.execute("DELETE FROM fact_task WHERE task_key = %s", (r["task_key"],))
        audit(cur, user, "delegation.delete", task_no, {"description": r["description"], "staff": r["staff_id"], "status": r["status"],
                                                        "due": r["due_date"].isoformat()})
    return "Task deleted."


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: str = ""
    remark: str = ""


@router.post("/tasks/{task_no}/review")
def review(task_no: str, body: ReviewIn, user=Depends(ANY)):
    _need_manager(user)
    if body.status not in ("Approved", "Rejected", "Revise"):
        return "Invalid decision."
    s = _settings()
    with db.cursor() as cur:
        cur.execute("SELECT task_key, status FROM fact_task WHERE task_no = %s FOR UPDATE", (task_no,))
        r = cur.fetchone()
        if not r:
            return "Task Not Found"
        if r["status"] != "Completed By Staff":
            return "This task is not waiting for review."
        if body.status == "Revise":
            cur.execute("UPDATE fact_task SET revision_count = revision_count + 1, status = 'Pending', score = NULL, remark = %s, "
                        "updated_at = now() WHERE task_key = %s", (body.remark.strip() or "Sent back for revision", r["task_key"]))
            return f"Sent back for revision — {s['revise']} points applied."
        # Approved keeps the points earned at submission; Rejected earns nothing (no score, so it is not counted on the scoreboard)
        cur.execute("UPDATE fact_task SET status = %s, remark = %s, score = CASE WHEN %s = 'Rejected' THEN NULL ELSE score END, "
                    "updated_at = now() WHERE task_key = %s", (body.status, body.remark.strip(), body.status, r["task_key"]))
    return f"Task {body.status} successfully!"


class ExtendIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    newDueDate: str = ""
    remark: str = ""


@router.post("/tasks/{task_no}/extend")
def extend(task_no: str, body: ExtendIn, user=Depends(ANY)):
    """Follow-up: give a task that missed its deadline a new one. The miss costs the extension penalty when it is finally done."""
    _need_manager(user)
    if not body.newDueDate:
        return "Task and new deadline are required!"
    new_due = mc.parse_date(body.newDueDate, "New deadline")
    if new_due < mc.today_ist():
        return "The new deadline cannot be in the past."
    s = _settings()
    try:
        with db.cursor() as cur:
            cur.execute(TASK_SELECT + " WHERE t.task_no = %s FOR UPDATE OF t", (task_no,))
            r = cur.fetchone()
            if not r:
                return "Task Not Found"
            if r["status"] != "Pending":
                return "Only a still-pending task can have its deadline revised."
            if r["due_date"] < mc.today_ist():       # the deadline was missed: the extension costs the penalty
                remark = body.remark.strip() or f"Missed deadline ({r['due_date'].isoformat()}) — revised to {new_due.isoformat()}, {s['extend']} pts"
                cur.execute("UPDATE fact_task SET due_date_key = %s, extension_count = extension_count + 1, remark = %s, updated_at = now() "
                            "WHERE task_key = %s", (mc.date_key(new_due), remark, r["task_key"]))
                penalty = True
            else:                                    # moved before it was missed: nobody is penalised for that
                remark = body.remark.strip() or f"Deadline moved from {r['due_date'].isoformat()} to {new_due.isoformat()}"
                cur.execute("UPDATE fact_task SET due_date_key = %s, remark = %s, updated_at = now() WHERE task_key = %s",
                            (mc.date_key(new_due), remark, r["task_key"]))
                penalty = False
    except pgerr.ForeignKeyViolation as e:
        raise mc.date_fk_error(e)
    if penalty:
        return f"Deadline revised to {new_due.isoformat()} — {s['extend']} points applied."
    return f"Deadline moved to {new_due.isoformat()} — no penalty, the old deadline had not been missed."


# ------------------------------------------------------------------ scores
def scoreboard_rows(cur, user_key: int | None = None) -> list[dict]:
    """One row per person: points from tasks (on time / late) plus points from approved extra work. Someone with only extra work is listed too."""
    cur.execute("""WITH task AS (
                       SELECT t.staff_user_key AS uk, SUM(t.score) AS pts, COUNT(*) FILTER (WHERE t.score > 0) AS on_time,
                              COUNT(*) FILTER (WHERE t.score <= 0) AS late
                       FROM fact_task t WHERE t.score IS NOT NULL GROUP BY t.staff_user_key),
                   extra AS (
                       SELECT e.user_key AS uk, SUM(COALESCE(e.points, 0)) AS pts, COUNT(*) AS n, SUM(COALESCE(e.hours, 0)) AS hrs
                       FROM fact_extra_work e WHERE e.status = 'Approved' GROUP BY e.user_key)
                   SELECT u.username AS id, u.display_name AS name, u.role, COALESCE(task.pts, 0) AS task_pts, COALESCE(extra.pts, 0) AS extra_pts,
                          COALESCE(task.on_time, 0) AS on_time, COALESCE(task.late, 0) AS late, COALESCE(extra.n, 0) AS extra_n,
                          COALESCE(extra.hrs, 0) AS extra_hours
                   FROM dim_user u LEFT JOIN task ON task.uk = u.user_key LEFT JOIN extra ON extra.uk = u.user_key
                   WHERE (task.uk IS NOT NULL OR extra.uk IS NOT NULL) AND (%s::int IS NULL OR u.user_key = %s)
                   ORDER BY COALESCE(task.pts, 0) + COALESCE(extra.pts, 0) DESC, lower(u.display_name)""", (user_key, user_key))
    return [{"id": r["id"], "name": r["name"], "role": r["role"], "totalScore": int(r["task_pts"]) + int(r["extra_pts"]), "taskScore": int(r["task_pts"]),
             "extraScore": int(r["extra_pts"]), "extraCount": r["extra_n"], "extraHours": float(r["extra_hours"]), "onTime": r["on_time"], "late": r["late"]}
            for r in cur.fetchall()]


@router.get("/scoreboard")
def scoreboard(user=Depends(ANY)):
    _who(user)
    _need_page(user, "deleg_scoreboard")
    with db.cursor() as cur:
        return scoreboard_rows(cur)


@router.get("/my-score")
def my_score(user=Depends(ANY)):
    _who(user)
    with db.cursor() as cur:
        rows = scoreboard_rows(cur, user["user_key"])
    return rows[0] if rows else {"id": user["username"], "totalScore": 0, "taskScore": 0, "extraScore": 0, "extraCount": 0, "extraHours": 0,
                                 "onTime": 0, "late": 0}


# ------------------------------------------------------------------ the week (Green / Yellow / Red)
def week_bounds(anchor: date, week_start_dow: int) -> tuple[date, date]:
    """Weeks run from `week_start_dow` (0 = Sunday .. 6 = Saturday, as the old script) for seven days."""
    py_dow = (anchor.weekday() + 1) % 7              # python: Monday=0 -> our Sunday=0
    start = anchor - timedelta(days=(py_dow - week_start_dow) % 7)
    return start, start + timedelta(days=6)


def classify(r: dict, today: date) -> str:
    """green = done on time, no revisions; yellow = done after one revision; red = late / 2+ revisions / extended /
    rejected / still open past its deadline; pending = not due yet or waiting for the manager."""
    st = r["status"]
    if st == "Pending":
        return "red" if today > r["due_date"] else "pending"
    if st == "Completed By Staff":
        return "pending"
    if st == "Rejected":
        return "red"
    if st == "Approved":
        if r["extension_count"] or r["revision_count"] >= 2:
            return "red"
        if r["revision_count"] == 1:
            return "yellow"
        return "green" if (r["score"] or 0) > 0 else "red"
    return "pending"


def _plan(cur, user_key: int, week_start: date):
    cur.execute("SELECT green_pct, yellow_pct, red_pct FROM fact_weekly_plan WHERE staff_user_key = %s AND week_start_key = %s",
                (user_key, mc.date_key(week_start)))
    p = cur.fetchone()
    return {"green": float(p["green_pct"]), "yellow": float(p["yellow_pct"]), "red": float(p["red_pct"])} if p else None


def _staff_for_week(user, staff_id: str, cur) -> dict:
    who = _who(user)
    _need_page(user, "deleg_week")
    person = _staff_by_username(cur, staff_id or user["username"])
    if not person:
        raise HTTPException(404, "Staff not found.")
    if not _privileged(who) and person["user_key"] != user["user_key"]:
        raise HTTPException(403, "You can only see your own week.")
    return person


@router.get("/weekly")
def weekly(staff_id: str = "", anchor: str = "", user=Depends(ANY)):
    s = _settings()
    a = mc.parse_date(anchor, "Week") or mc.today_ist()
    with db.cursor() as cur:
        person = _staff_for_week(user, staff_id, cur)
        start, end = week_bounds(a, s["week_start"])
        cur.execute(TASK_SELECT + " WHERE t.staff_user_key = %s AND dd.full_date BETWEEN %s AND %s", (person["user_key"], start, end))
        today = mc.today_ist()
        counts = {"green": 0, "yellow": 0, "red": 0, "pending": 0}
        for r in cur.fetchall():
            counts[classify(r, today)] += 1
        nstart, nend = week_bounds(end + timedelta(days=1), s["week_start"])
        plan, nplan = _plan(cur, person["user_key"], start), _plan(cur, person["user_key"], nstart)
    return {"weekStart": start.isoformat(), "weekEnd": end.isoformat(), "counts": counts, "plan": plan,
            "nextWeekStart": nstart.isoformat(), "nextWeekEnd": nend.isoformat(), "nextPlan": nplan}


class PlanIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    staffId: str = ""
    weekStart: str = ""
    green: float = 0
    yellow: float = 0
    red: float = 0


@router.post("/weekly-plan")
def save_plan(body: PlanIn, user=Depends(ANY)):
    if min(body.green, body.yellow, body.red) < 0 or max(body.green, body.yellow, body.red) > 100:
        return "ERROR: Each share must be between 0% and 100%."
    if round(body.green + body.yellow + body.red) != 100:
        return "ERROR: Green + Yellow + Red must add up to 100%."
    ws = mc.parse_date(body.weekStart, "Week")
    if not ws:
        return "ERROR: Week is required."
    try:
        with db.cursor() as cur:
            person = _staff_for_week(user, body.staffId, cur)
            cur.execute("INSERT INTO fact_weekly_plan (staff_user_key, week_start_key, green_pct, yellow_pct, red_pct) "
                        "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (staff_user_key, week_start_key) DO UPDATE "
                        "SET green_pct = EXCLUDED.green_pct, yellow_pct = EXCLUDED.yellow_pct, red_pct = EXCLUDED.red_pct, saved_at = now()",
                        (person["user_key"], mc.date_key(ws), body.green, body.yellow, body.red))
    except pgerr.ForeignKeyViolation as e:
        raise mc.date_fk_error(e)
    return f"Plan saved for the week of {ws.isoformat()}!"


# ------------------------------------------------------------------ extra work (logged by staff, approved by a manager, counted in the scorecard)
class ExtraIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    desc: str = ""
    photo: str = ""
    hours: float | str = ""
    date: str = ""


@router.post("/extra-work")
def extra_work(body: ExtraIn, user=Depends(ANY)):
    """Anyone with Delegation access logs their own extra work (what, how many hours, optional photo). It waits for a manager / admin; only an
    approved entry adds points to the scorecard."""
    _who(user)
    if not body.desc.strip():
        return "Work details are required!"
    hours = None
    if str(body.hours).strip() != "":
        try:
            hours = round(float(body.hours), 2)
        except ValueError:
            return "Hours must be a number."
        if not 0 <= hours <= 24:
            return "Hours must be between 0 and 24."
    day = mc.parse_date(body.date, "Date") or mc.today_ist()
    if day > mc.today_ist():
        return "The date cannot be in the future."
    try:
        with db.cursor() as cur:
            cur.execute("INSERT INTO fact_extra_work (user_key, work_date_key, description, hours) VALUES (%s, %s, %s, %s) RETURNING extra_key",
                        (user["user_key"], mc.date_key(day), body.desc.strip(), hours))
            key = cur.fetchone()["extra_key"]
    except pgerr.ForeignKeyViolation as e:
        raise mc.date_fk_error(e)
    return "Extra work logged - it counts towards your score once a manager approves it." + _attach(user, key, "extra_work", body.photo)


def _extra_row(r: dict, photos: dict) -> dict:
    urls = photos.get(r["extra_key"]) or []
    return {"id": r["extra_key"], "staffId": r["staff_id"], "staffName": r["staff_name"], "date": r["work_date"].isoformat(),
            "desc": r["description"], "hours": float(r["hours"]) if r["hours"] is not None else None, "status": r["status"],
            "points": r["points"], "remark": r["remark"] or "", "decidedBy": r["decided_by"] or "", "photoUrl": urls[-1] if urls else "",
            "loggedAt": r["created_at"].astimezone(mc.IST).strftime("%d-%m-%Y %H:%M")}


@router.get("/extra-work")
def extra_work_list(staff_id: str = "", status: str = "", user=Depends(ANY)):
    """Staff see their own entries; a manager or admin sees everyone's (optionally one person's, or one status)."""
    who = _who(user)
    where, params = ["TRUE"], []
    if not _privileged(who):
        where.append("e.user_key = %s"); params.append(user["user_key"])
    elif staff_id:
        where.append("lower(u.username) = lower(%s)"); params.append(staff_id)
    if status in ("Pending", "Approved", "Rejected"):
        where.append("e.status = %s"); params.append(status)
    with db.cursor() as cur:
        cur.execute("SELECT e.extra_key, u.username AS staff_id, u.display_name AS staff_name, d.full_date AS work_date, e.description, e.hours, e.status, "
                    "e.points, e.remark, e.created_at, dby.display_name AS decided_by FROM fact_extra_work e JOIN dim_user u ON u.user_key = e.user_key "
                    "JOIN dim_date d ON d.date_key = e.work_date_key LEFT JOIN dim_user dby ON dby.user_key = e.decided_by_user_key "
                    "WHERE " + " AND ".join(where) + " ORDER BY e.extra_key DESC LIMIT 3000", params)
        rows = cur.fetchall()
    totals = {"approved": 0, "pending": 0, "points": 0, "hours": 0.0}
    for r in rows:
        if r["status"] == "Pending":
            totals["pending"] += 1
        elif r["status"] == "Approved":
            totals["approved"] += 1
            totals["points"] += r["points"] or 0
            totals["hours"] += float(r["hours"] or 0)
    photos = attachments.file_urls("delegation", [r["extra_key"] for r in rows], "extra_work")
    s = _settings()
    return {"success": True, "canReview": _privileged(who) and (user["role"] == "admin" or not access.is_view_only(user, "deleg_manage")),
            "scoring": {"entry": s["extra_entry"], "hour": s["extra_hour"]}, "totals": totals, "rows": [_extra_row(r, photos) for r in rows]}


class ExtraReviewIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: str = ""
    points: int | str = ""      # blank = worked out from the settings (points per entry + points per hour x hours)
    remark: str = ""


@router.post("/extra-work/{extra_key}/review")
def extra_work_review(extra_key: int, body: ExtraReviewIn, user=Depends(ANY)):
    _need_manager(user)
    if body.status not in ("Approved", "Rejected"):
        return "Invalid decision."
    s = _settings()
    with db.cursor() as cur:
        cur.execute("SELECT extra_key, hours FROM fact_extra_work WHERE extra_key = %s FOR UPDATE", (extra_key,))
        r = cur.fetchone()
        if not r:
            return "That extra work entry was not found."
        points = None
        if body.status == "Approved":
            if str(body.points).strip() != "":
                try:
                    points = int(body.points)
                except ValueError:
                    return "Points must be a whole number."
                if not -1000 <= points <= 1000:
                    return "Points must be between -1000 and 1000."
            else:
                points = int(round(s["extra_entry"] + s["extra_hour"] * float(r["hours"] or 0)))
        cur.execute("UPDATE fact_extra_work SET status = %s, points = %s, remark = %s, decided_by_user_key = %s, decided_at = now() WHERE extra_key = %s",
                    (body.status, points, body.remark.strip()[:500] or None, user["user_key"], extra_key))
    return f"Extra work approved - {points:+d} point(s) added to the score." if body.status == "Approved" else "Extra work rejected - no points."


# ------------------------------------------------------------------ figures for Home and the Overview
def task_figures(cur, today: date) -> dict:
    """Delegation in numbers, everybody's tasks together (done30 and on_time30: the last 30 days)."""
    d30 = today - timedelta(days=29)
    cur.execute("""SELECT COUNT(*) FILTER (WHERE t.status = 'Pending') AS open_n,
                          COUNT(*) FILTER (WHERE t.status = 'Pending' AND dd.full_date < %s) AS overdue,
                          COUNT(*) FILTER (WHERE t.status = 'Pending' AND dd.full_date = %s) AS due_today,
                          COUNT(*) FILTER (WHERE t.status = 'Completed By Staff') AS review,
                          COUNT(*) FILTER (WHERE t.score IS NOT NULL AND cd.full_date >= %s) AS done30,
                          COUNT(*) FILTER (WHERE t.score > 0 AND cd.full_date >= %s) AS on_time30
                   FROM fact_task t JOIN dim_date dd ON dd.date_key = t.due_date_key
                   LEFT JOIN dim_date cd ON cd.date_key = t.completed_date_key""", (today, today, d30, d30))
    return cur.fetchone()


def people_figures(cur, date_from: date, date_to: date, today: date) -> list[dict]:
    """Each person's tasks: finished between these dates (on time, late), and what is open and overdue now."""
    cur.execute("""SELECT u.display_name AS name,
                          COUNT(*) FILTER (WHERE t.score > 0 AND cd.full_date BETWEEN %s AND %s) AS on_time,
                          COUNT(*) FILTER (WHERE t.score <= 0 AND cd.full_date BETWEEN %s AND %s) AS late,
                          COUNT(*) FILTER (WHERE t.status = 'Pending') AS open,
                          COUNT(*) FILTER (WHERE t.status = 'Pending' AND dd.full_date < %s) AS overdue
                   FROM fact_task t JOIN dim_user u ON u.user_key = t.staff_user_key
                   JOIN dim_date dd ON dd.date_key = t.due_date_key
                   LEFT JOIN dim_date cd ON cd.date_key = t.completed_date_key
                   GROUP BY u.user_key, u.display_name""", (date_from, date_to, date_from, date_to, today))
    rows = [dict(r) for r in cur.fetchall() if r["on_time"] or r["late"] or r["open"]]
    return sorted(rows, key=lambda r: (-(r["on_time"] + r["late"]), r["name"]))
