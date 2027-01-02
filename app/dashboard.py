"""The Overview: one story about the business over one period, told from the orders to the money.

Nothing is worked out twice.
Orders are picked by the same filter as the All orders list (order_filters.build_where), archived ones included.
Money, purchases and tasks come from their own modules (payments, purchase, delegation), for the same dates.
The sentences are written here too, so the portal and the mobile app say the same thing."""

import logging
from datetime import date, timedelta
from typing import Any

from . import db, delegation, order_filters, payments, purchase
from . import modcommon as mc

IST = "Asia/Kolkata"
log = logging.getLogger(__name__)

# What a set of orders adds up to. Cancelled orders are counted on their own, never among the orders.
TOTALS = """
       count(*) FILTER (WHERE stage <> 'Cancelled')                      AS orders,
       count(*) FILTER (WHERE stage = 'Cancelled')                       AS cancelled,
       count(*) FILTER (WHERE material_delivery_datetime IS NOT NULL
                          AND stage <> 'Cancelled')                      AS delivered,
       count(*) FILTER (WHERE stage = 'Closed')                          AS closed,
       count(*) FILTER (WHERE stage = 'Awaiting godown')                 AS awaiting_godown,
       count(*) FILTER (WHERE stage = 'Awaiting dispatch')               AS awaiting_dispatch,
       count(*) FILTER (WHERE stage = 'Awaiting receiving')              AS awaiting_receiving,
       COALESCE(sum(amount_received), 0)                                 AS amount_received,
       COALESCE(sum(cartage) FILTER (WHERE stage <> 'Cancelled' AND date_of_receiving IS NOT NULL
                                         AND payment_status IS NOT NULL), 0)     AS cartage,   -- due only once received
       avg(hours_to_deliver)                                             AS avg_hours,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY hours_to_deliver)     AS median_hours,
       percentile_cont(0.9) WITHIN GROUP (ORDER BY hours_to_deliver)     AS p90_hours,
       (count(*) FILTER (WHERE hours_to_deliver <= 24))::float
           / NULLIF(count(hours_to_deliver), 0)                          AS within_24h"""
OPEN_STAGES = ("Awaiting godown", "Awaiting dispatch", "Awaiting receiving")
WHERE_IT_WAITS = {
    "Awaiting godown": "with the godown",
    "Awaiting dispatch": "for delivery",
    "Awaiting receiving": "for receiving or payment details",
}
AGES = (
    (0, 1, "Up to 1 day"),
    (2, 3, "2 to 3 days"),
    (4, 7, "4 to 7 days"),
    (8, None, "Over 7 days"),
)  # days since the order date
SPEEDS = (
    (0, 6, "Under 6 hours"),
    (6, 24, "6 to 24 hours"),
    (24, 48, "1 to 2 days"),
    (48, None, "Over 2 days"),
)  # from placing the order to delivering it: from, up to (not included)
DAILY_UP_TO = 45  # a longer period is drawn week by week
STEADY = 0.05  # a change smaller than this is called "steady"


def _rows(cur, sql, params=()):
    cur.execute(sql, params)
    return cur.fetchall()


def orders_of(date_from: date, date_to: date, filters: dict | None) -> tuple[str, list]:
    """(where, params) for the orders dated date_from..date_to, archived ones included."""
    return order_filters.build_where(
        {
            **(filters or {}),
            "include_archived": True,
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
        }
    )


def totals(cur, date_from: date, date_to: date, filters: dict | None = None) -> dict:
    where, params = orders_of(date_from, date_to, filters)
    cur.execute(f"SELECT {TOTALS} FROM v_orders_archive v WHERE {where}", params)
    return cur.fetchone()


def headline(date_from: date, date_to: date, filters: dict | None = None) -> dict:
    with db.cursor() as cur:
        return totals(cur, date_from, date_to, filters)


def orders_now() -> dict:
    """The orders still open (neither closed nor cancelled, whatever their age) and those delivered today."""
    with db.cursor() as cur:
        cur.execute(
            """SELECT count(*) FILTER (WHERE stage NOT IN ('Closed', 'Cancelled')) AS open,
                              count(*) FILTER (WHERE stage <> 'Cancelled'
                                               AND (material_delivery_datetime AT TIME ZONE %s)::date
                                                     = (now() AT TIME ZONE %s)::date) AS delivered_today
                       FROM v_orders""",
            (IST, IST),
        )
        return cur.fetchone()


def in_steps(date_from: date, date_to: date, **series: dict[date, Any]) -> list[dict]:
    """Figures kept per day, summed per step of the chart: a day, or a week (from Monday) when the period is long."""
    weekly = (date_to - date_from).days + 1 > DAILY_UP_TO
    points: dict[date, dict[str, Any]] = {}
    for i in range((date_to - date_from).days + 1):
        d = date_from + timedelta(days=i)
        start = max(date_from, d - timedelta(days=d.weekday())) if weekly else d
        p = points.setdefault(start, {"from": start, "to": d, **dict.fromkeys(series, 0)})
        p["to"] = d
        for name, per_day in series.items():
            p[name] += per_day.get(d, 0)
    return list(points.values())


def in_and_out(cur, date_from: date, date_to: date, filters: dict | None = None) -> dict:
    """Orders placed (by order date) and delivered (by delivery date, whenever they were placed), per day or week."""
    where, params = orders_of(date_from, date_to, filters)
    placed = {
        r["day"]: r["n"]
        for r in _rows(
            cur,
            f"SELECT v.order_date AS day, count(*) AS n FROM v_orders_archive v "
            f"WHERE {where} AND v.stage <> 'Cancelled' GROUP BY 1",
            params,
        )
    }
    where, params = order_filters.build_where({**(filters or {}), "include_archived": True})
    day = f"(v.material_delivery_datetime AT TIME ZONE '{IST}')::date"
    out = {
        r["day"]: r["n"]
        for r in _rows(
            cur,
            f"SELECT {day} AS day, count(*) AS n FROM v_orders_archive v WHERE {where} "
            f"AND v.stage <> 'Cancelled' AND {day} BETWEEN %s AND %s GROUP BY 1",
            [*params, date_from, date_to],
        )
    }
    return {
        "by": "week" if (date_to - date_from).days + 1 > DAILY_UP_TO else "day",
        "points": in_steps(date_from, date_to, placed=placed, delivered=out),
        "placed": sum(placed.values()),
        "delivered": sum(out.values()),
    }


def orders_by(cur, column: str, date_from: date, date_to: date, filters: dict | None, limit: int = 7) -> dict:
    """The orders of these dates by one of the filters' columns (channel, shipping_location, delivered_by ...): the largest
    groups with their speed, and how many orders the rest hold."""
    col = order_filters.MULTI[column]
    where, params = orders_of(date_from, date_to, filters)
    delivered = " AND v.material_delivery_datetime IS NOT NULL" if column == "delivered_by" else ""
    rows = _rows(
        cur,
        f"SELECT {col} AS name, count(*) AS orders, "
        "percentile_cont(0.5) WITHIN GROUP (ORDER BY v.hours_to_deliver) AS median_hours, "
        "(count(*) FILTER (WHERE v.hours_to_deliver <= 24))::float / NULLIF(count(v.hours_to_deliver), 0) AS within_24h "
        f"FROM v_orders_archive v WHERE {where} AND v.stage <> 'Cancelled'{delivered} "
        f"GROUP BY 1 ORDER BY orders DESC, name",
        params,
    )
    return {
        "rows": rows[:limit],
        "rest": sum(r["orders"] for r in rows[limit:]),
        "total": sum(r["orders"] for r in rows),
    }


def speeds(cur, date_from: date, date_to: date, filters: dict | None = None) -> list[dict]:
    """How long the delivered orders of these dates took, in four steps."""
    where, params = orders_of(date_from, date_to, filters)
    counts = ", ".join(
        f"count(*) FILTER (WHERE v.hours_to_deliver >= {lo}"
        + (f" AND v.hours_to_deliver < {hi}" if hi else "")
        + f") AS s{i}"
        for i, (lo, hi, _label) in enumerate(SPEEDS)
    )
    r = _rows(cur, f"SELECT {counts} FROM v_orders_archive v WHERE {where}", params)[0]
    return [
        {"label": label, "min_hours": lo, "under_hours": hi, "orders": r[f"s{i}"]}
        for i, (lo, hi, label) in enumerate(SPEEDS)
    ]


def waiting_now(cur, filters: dict | None = None) -> dict:
    """Every open order, whatever its date: where it waits and for how long, and the five oldest."""
    where, params = order_filters.build_where({**(filters or {}), "include_archived": True})
    base = f"FROM v_orders_archive v WHERE {where} AND v.stage = ANY(%s)"
    params = [*params, list(OPEN_STAGES)]
    days = order_filters.AGE_DAYS
    ages = ", ".join(
        f"count(*) FILTER (WHERE {days} >= {lo}" + (f" AND {days} <= {hi}" if hi is not None else "") + f") AS a{i}"
        for i, (lo, hi, _label) in enumerate(AGES)
    )
    found = {
        r["stage"]: r for r in _rows(cur, f"SELECT v.stage, count(*) AS n, {ages} {base} GROUP BY v.stage", params)
    }
    stages: list[dict[str, Any]] = [
        {
            "stage": s,
            "where": WHERE_IT_WAITS[s],
            "orders": found[s]["n"] if s in found else 0,
            "ages": [found[s][f"a{i}"] if s in found else 0 for i in range(len(AGES))],
        }
        for s in OPEN_STAGES
    ]
    oldest = _rows(
        cur,
        f"SELECT v.sl_no, v.dc_inv_no, v.order_date, v.stage, v.shipping_location, {days} AS days {base} "
        "ORDER BY v.order_date, v.sl_no LIMIT 5",
        params,
    )
    return {
        "orders": sum(s["orders"] for s in stages),
        "late": sum(s["ages"][-1] for s in stages),
        "stages": stages,
        "ages": [{"label": label, "min_age": lo, "max_age": hi} for lo, hi, label in AGES],
        "oldest": oldest,
    }


def _moved_out(cur, date_from: date, date_to: date) -> int:
    """Finished orders of these dates that were moved out to the archive file and deleted here: no longer countable."""
    cur.execute(
        "SELECT count(DISTINCT sl_no) AS n FROM vault_moved_bill WHERE order_date BETWEEN %s AND %s",
        (date_from, date_to),
    )
    return cur.fetchone()["n"]


# ------------------------------------------------------------------ the words
def _hours(h: float) -> str:
    return (
        f"{round(h * 60)} minutes"
        if h < 1
        else f"{h:.1f}".removesuffix(".0") + " hours"
        if h < 48
        else f"{h / 24:.1f}".removesuffix(".0") + " days"
    )


def _n(n: int, one: str, many: str | None = None) -> str:
    return f"{mc.inr(n)} {one if n == 1 else many or one + 's'}"


def _words(
    days: int,
    now: dict,
    before: dict | None,
    flow: dict,
    wait: dict,
    money: dict | None,
    bought: dict | None,
    more: dict | None = None,
    then: str | None = None,
    so_far: bool = False,
) -> dict:
    """`then`: the dates of the period before, in words ("1 Jan", "4 Nov to 3 Dec"). `so_far`: only
    today is shown, and a day that is still running is not judged against a whole one."""
    the_time_before = f"the {_n(days, 'day') if days > 1 else 'day'} before"
    n, gap = now["orders"], flow["placed"] - flow["delivered"]
    if not n:
        title = "No orders were placed in this period"
    elif before and before["orders"]:
        change = (n - before["orders"]) / before["orders"]
        title = (
            "Orders are steady"
            if abs(change) < STEADY
            else f"Orders are {'up' if change > 0 else 'down'} {abs(change):.0%} on {the_time_before}"
        )
    else:
        title = f"{_n(n, 'order')} came in"
    if abs(gap) <= STEADY * max(n, 1):
        pace = "deliveries kept pace" if n or flow["delivered"] else ""
        kept = "Deliveries kept pace with the orders coming in"
    elif gap > 0:
        pace, kept = "deliveries fell behind", f"{mc.inr(gap)} more came in than went out"
    else:
        pace, kept = "deliveries caught up", f"{mc.inr(-gap)} more went out than came in"
    title += (" and " if n else ", but ") + pace if pace else ""
    if so_far and (n or flow["delivered"]):
        title = f"{_n(n, 'order')} so far today, {_n(flow['delivered'], 'delivery', 'deliveries')} made"
    lead = ""
    if n or flow["delivered"]:
        against = (
            f", against {mc.inr(before['orders'])} {'in' if days > 1 else 'on'} {the_time_before}"
            + (f" ({then})," if then else ",")
            if before
            else ""
        )
        lead = f"{_n(n, 'order')} came in{against} and {mc.inr(flow['delivered'])} went out, older orders included. "
        if now["median_hours"] is not None:
            lead += f"Delivery usually takes {_hours(float(now['median_hours']))}. "
    if wait["orders"]:
        most = max(wait["stages"], key=lambda s: s["orders"])
        lead += f"{_n(wait['orders'], 'order is', 'orders are')} open right now" + (
            f", all waiting {most['where']}."
            if most["orders"] == wait["orders"]
            else f"; the largest group, {mc.inr(most['orders'])}, is waiting {most['where']}."
        )
        stuck = f"{_n(wait['orders'], 'order is', 'orders are')} waiting" + (
            ""
            if not wait["late"]
            else " for over 7 days"
            if wait["late"] == wait["orders"]
            else f", {mc.inr(wait['late'])} of them for over 7 days"
        )
    else:
        lead += "Nothing is waiting."
        stuck = "No order is waiting"
    cash = None
    if money:
        went, came = money["out"], money["in"]
        if came or went:
            cash = f"₹{mc.inr(came)} came in and ₹{mc.inr(went)} went out, " + (
                f"₹{mc.inr(came - went)} more in than out"
                if came >= went
                else f"₹{mc.inr(went - came)} more out than in"
            )
        else:
            cash = "No money was recorded in this period"
        if bought and bought["amount"]:
            cash += f". Goods worth ₹{mc.inr(bought['amount'])} were bought"
    return {
        "title": title,
        "lead": lead,
        "pace": kept,
        "waiting": stuck,
        "money": cash,
        **_more_words(now, more or {}),
    }


def _day(d: date) -> str:
    return f"{d.day} {d:%b}" + (
        "" if d.year == mc.today_ist().year or (mc.today_ist() - d).days < 330 else f" {d.year}"
    )


def _dates(a: date, b: date) -> str:
    return _day(a) if a == b else f"{_day(a)} to {_day(b)}"


def _compared(then: str, now: dict, before: dict | None, today_in_it: bool) -> str | None:
    """What the arrows on the page compare with, said once and plainly."""
    if not now["orders"]:
        return None
    said = (
        f"▲ and ▼ compare with {then}."
        if before
        else f"Nothing is compared: the orders of {then} are not all in the system."
    )
    return said + (" Today is not over yet, so its figures will still grow." if today_in_it else "")


def _links(now: dict, wait: dict, money: dict | None) -> dict:
    """One sentence per part of the page that says how it follows from the part before it."""
    n, done = now["orders"], now["orders"] - now["awaiting_godown"] - now["awaiting_dispatch"]
    unfinished = n - now["closed"]
    older = wait["orders"] - unfinished
    these = "this order" if n == 1 else f"these {mc.inr(n)} orders"
    waiting = (
        f"{mc.inr(unfinished)} of {these} {'is' if unfinished == 1 else 'are'} not finished. " if unfinished > 0 else ""
    )
    if older > 0:
        waiting += f"{'With' if waiting else 'Counting'} {mc.inr(older)} more from other dates, "
        waiting += "this is everything open right now."
    elif waiting:
        waiting += "Nothing else is open."
    from_orders = money["orders"] if money else 0
    return {
        "source": f"It starts with the customer: how {these} reached the shop, and where the goods had to go.",
        "pace": "Every order that comes in has to go out. This is how deliveries kept up, day after day.",
        "speed": f"{mc.inr(done)} of {these} {'has' if done == 1 else 'have'} been delivered. "
        "This is how long those customers waited.",
        "waiting": waiting or None,
        "money": (
            f"Finished orders bring in the money: ₹{mc.inr(from_orders)} of what came in was from orders."
            if from_orders
            else "This is the money that moved in the same period."
        ),
        "team": "Besides the orders, the team had other tasks to finish in this period.",
        "settle": "The figures above are only as complete as the entries behind them. These still need someone.",
    }


def _share(part: int, whole: int) -> str:
    return f"{part / whole:.0%}"


def _more_words(now: dict, more: dict) -> dict:
    """The sentences over the breakdowns: where orders come from, how fast they go, how the team's tasks went."""
    source = speed = team = None
    ways = [r for r in more["channels"]["rows"] if r["name"]] if more.get("channels") else []
    areas = [r for r in more["areas"]["rows"] if r["name"]] if more.get("areas") else []
    if ways:
        source = f"{_share(ways[0]['orders'], more['channels']['total'])} of the orders came by {ways[0]['name']}"
        if areas:
            source += f"; most went to {areas[0]['name']} ({mc.inr(areas[0]['orders'])})"
    if now.get("within_24h") is not None:
        speed = f"{now['within_24h']:.0%} of the deliveries were made within a day"
        slow = more["speeds"][-1]["orders"] if more.get("speeds") else 0
        speed += f"; {mc.inr(slow)} took over 2 days" if slow else ""
    people = more.get("people") or []
    done, good = sum(p["on_time"] + p["late"] for p in people), sum(p["on_time"] for p in people)
    if done:
        team = f"{good / done:.0%} of the team's tasks were finished on time ({mc.inr(good)} of {mc.inr(done)})"
    elif people:
        team = "No task was finished in this period"
    return {"source": source, "speed": speed, "team": team}


# ------------------------------------------------------------------ the whole page
def _part(name: str, source):
    """One module's figures. If it fails, the rest of the page is still shown; the failure is logged."""
    try:
        return source()
    except Exception:
        log.exception("Overview: no figures from %s", name)
        return None


def _money(date_from: date, date_to: date) -> dict:
    with db.cursor() as cur:
        return {
            **payments.flow(cur, date_from, date_to),
            "now": payments.balances(cur),
            "pending": payments.pending(cur),
            "points": _money_points(cur, date_from, date_to),
        }


def _money_points(cur, date_from: date, date_to: date) -> list[dict]:
    days = payments.flow_by_day(cur, date_from, date_to)
    came, went = ({d: v[way] for d, v in days.items()} for way in ("in", "out"))
    return in_steps(date_from, date_to, came=came, went=went)


def _bought(date_from: date, date_to: date) -> dict:
    with db.cursor() as cur:
        sites = purchase.purchase_figures(cur, date_from, date_to)
        vendors = purchase.top_vendors(cur, date_from, date_to)
    return {
        "sites": sites,
        "vendors": vendors,
        **{k: sum(s[k] for s in sites) for k in ("entries", "amount", "incomplete")},
    }


def _people(date_from: date, date_to: date) -> list[dict]:
    with db.cursor() as cur:
        return delegation.people_figures(cur, date_from, date_to, mc.today_ist())


def _tasks() -> dict:
    with db.cursor() as cur:
        return dict(delegation.task_figures(cur, mc.today_ist()))


def _to_settle(money: dict | None, bought: dict | None, tasks: dict | None) -> list[dict]:
    """What is unfinished elsewhere and makes this story incomplete: count, what, why, and where to settle it."""
    out = []
    if money and money["pending"]["count"]:
        p = money["pending"]
        out.append(
            {
                "key": "payments",
                "count": p["count"],
                "text": "payment to approve" if p["count"] == 1 else "payments to approve",
                "why": f"₹{mc.inr(p['amount'])} is not in the money figures until then",
                "url": "/payments/#txn",
            }
        )
    if bought and bought["incomplete"]:
        n = bought["incomplete"]
        out.append(
            {
                "key": "purchase",
                "count": n,
                "text": f"purchase{'' if n == 1 else 's'} without a bill number or amount",
                "why": "What was bought in this period is understated",
                "url": "/purchase/",
            }
        )
    if tasks and tasks["overdue"]:
        n = tasks["overdue"]
        out.append(
            {
                "key": "delegation",
                "count": n,
                "text": f"overdue task{'' if n == 1 else 's'}",
                "why": f"Of {_n(tasks['open_n'], 'open task')} given to the team",
                "url": "/delegation/#allpending",
            }
        )
    return out


def build(date_from: date, date_to: date, filters: dict | None = None) -> dict:
    days = (date_to - date_from).days + 1
    prev_to = date_from - timedelta(days=1)
    prev_from = prev_to - timedelta(days=days - 1)
    with db.cursor() as cur:
        db.plan_cheaply(cur)
        now = totals(cur, date_from, date_to, filters)
        started = _rows(cur, "SELECT min(order_date) AS d FROM v_orders_archive")[0]["d"]
        whole = (
            bool(started) and prev_from >= started and not _moved_out(cur, prev_from, date_to)
        )  # else a % would mislead
        before = totals(cur, prev_from, prev_to, filters) if whole else None
        flow, wait = in_and_out(cur, date_from, date_to, filters), waiting_now(cur, filters)
        moved = _moved_out(cur, date_from, date_to)
        more = {
            "channels": orders_by(cur, "channel", date_from, date_to, filters),
            "areas": orders_by(cur, "shipping_location", date_from, date_to, filters),
            "carriers": orders_by(cur, "delivered_by", date_from, date_to, filters),
            "speeds": speeds(cur, date_from, date_to, filters),
        }
    money = _part("payments", lambda: _money(date_from, date_to))
    bought = _part("purchase", lambda: _bought(date_from, date_to))
    then = _dates(prev_from, prev_to)
    more["people"] = _part("delegation", lambda: _people(date_from, date_to))
    return {
        "range": {"from": date_from, "to": date_to, "days": days, "previous_from": prev_from, "previous_to": prev_to},
        "words": {
            **_words(days, now, before, flow, wait, money, bought, more, then, days == 1 and date_to == mc.today_ist()),
            "links": _links(now, wait, money),
            "compared": _compared(then, now, before, date_from <= mc.today_ist() <= date_to),
        },
        "headline": now,
        "previous": before,
        "flow": flow,
        "waiting": wait,
        **more,
        "money": money,
        "purchase": bought,
        "to_settle": _to_settle(money, bought, _part("delegation", _tasks)),
        "moved_out": moved,
    }
