# ruff: noqa: F811, E501
"""Attendance: the same phone is not a warning (only a photo problem is); and a removed employee can be deleted for good."""
from tests.test_attendance import own, owner_user
from tests.test_attendance_face_check import _check, _employee, _in, fake_faces, photo  # noqa: F401
from tests.test_o2d_screens import client, login, seed  # noqa: F401  (fixtures)


def _same_phone_check_off(client, db_conn):
    """The standard setting is OFF; earlier tests of the session may have left it on."""
    assert client.put("/admin/module-settings", json={"key": "att_device_check_on", "value": 0}, headers=login(client, db_conn, "admin")).status_code == 200


def test_the_same_phone_is_not_a_warning_but_a_wrong_face_still_is(client, db_conn, seed, fake_faces):
    _same_phone_check_off(client, db_conn)
    boss = owner_user(client, db_conn)
    _employee(client, db_conn, "Office One")
    _employee(client, db_conn, "Office Two")
    assert own(client, boss, "addEmployeeFace", "Office Two", photo("ALICE-ref"))["status"] == "ok"
    assert _in(client, "Office One", photo("ALICE-a"), device="office-phone-0001")["status"] == "ok"
    assert _in(client, "Office Two", photo("OTHER-b"), device="office-phone-0001")["status"] == "ok"      # one phone, two people, wrong face for Two
    assert _check(db_conn, "Office One", "in")[2] == ""                         # one phone is no longer a flag
    assert _check(db_conn, "Office Two", "in")[2] == "face"                     # only the face problem is
    items = {i["name"]: i for i in own(client, boss, "getPunchReviews")["items"]}
    assert "Office One" not in items and items["Office Two"]["flags"] == ["face"] and "phone" not in items["Office Two"]["reason"].lower()
    for name in ("Office One", "Office Two"):     # leave nothing behind: a reference photo would confuse the "who is this face" tests
        own(client, boss, "deleteEmployee", name)
        own(client, boss, "purgeEmployee", name, True)


def test_an_old_phone_only_flag_is_hidden_from_the_review_list(client, db_conn, seed, fake_faces):
    _same_phone_check_off(client, db_conn)
    boss = owner_user(client, db_conn)
    _employee(client, db_conn, "Old Flag")
    assert _in(client, "Old Flag", photo("ALICE-x"), device="phone-old-flag-1")["status"] == "ok"
    with db_conn.cursor() as cur:
        cur.execute("UPDATE att_punch_check SET flags = 'device' WHERE attendance_key IN (SELECT a.attendance_key FROM fact_attendance a "
                    "JOIN dim_att_employee e ON e.employee_key = a.employee_key WHERE e.employee_name = 'Old Flag')")
    db_conn.commit()
    assert "Old Flag" not in [i["name"] for i in own(client, boss, "getPunchReviews")["items"]]


def test_a_removed_employee_can_be_deleted_for_good(client, db_conn, seed, fake_faces):
    boss = owner_user(client, db_conn)
    _employee(client, db_conn, "Purge Me")
    _employee(client, db_conn, "Purge Clean")
    assert own(client, boss, "purgeEmployee", "Purge Me")["status"] == "error"                      # still active: remove it first
    assert _in(client, "Purge Me", photo("ALICE-p"), device="phone-purge-me-01")["status"] == "ok"   # now it has attendance history
    assert own(client, boss, "deleteEmployee", "Purge Me")["status"] == "ok"
    asked = own(client, boss, "purgeEmployee", "Purge Me")
    assert asked["status"] == "has_history" and asked["attendance"] == 1 and asked["advances"] == 0      # asks before erasing history
    names = lambda: {e["name"] for e in own(client, boss, "getAllEmployees")["employees"]}   # noqa: E731
    assert "Purge Me" in names()
    done = own(client, boss, "purgeEmployee", "Purge Me", True)
    assert done["status"] == "ok" and "Purge Me" not in names()
    with db_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM admin_audit_log WHERE action = 'attendance.purge_employee' AND target = 'Purge Me'")
        assert cur.fetchone()[0] == 1
    # one with no history goes at once
    assert own(client, boss, "deleteEmployee", "Purge Clean")["status"] == "ok"
    assert own(client, boss, "purgeEmployee", "Purge Clean")["status"] == "ok" and "Purge Clean" not in names()
    assert own(client, boss, "purgeEmployee", "Nobody Here")["status"] == "error"
