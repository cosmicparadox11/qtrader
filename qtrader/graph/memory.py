"""What the desk learned from its closed trades. The coach words a lesson, and code decides if it counts.

A lesson reaches the agents once 5 closed trades support it and at most half as many speak against it. It goes
quiet 90 days after the last trade that said anything about it.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import psycopg

NEEDED = 5
LASTS = timedelta(days=90)
SHOWN = 5  # lessons on one page
AT_ONCE = 5  # closed trades reviewed in one cycle
LEARNERS = ("ceo", "bull", "bear", "research-head", "portfolio-manager", "cro", "cio")


def standing(supports: int, contradicts: int, last: datetime, now: datetime) -> str:
    if now - last > LASTS:
        return "expired"
    if supports >= NEEDED and supports >= 2 * contradicts:
        return "active"
    return "doubted" if contradicts > supports else "being tested"


def lessons(connection: psycopg.Connection, now: datetime) -> list[dict[str, Any]]:
    """Every lesson, the best supported first."""
    rows = connection.execute(
        "SELECT l.id, l.text, l.roles, l.at, count(*) FILTER (WHERE e.effect = 'supports') AS supports, "
        "count(*) FILTER (WHERE e.effect = 'contradicts') AS contradicts, max(e.at) AS last "
        "FROM memory.lessons l JOIN memory.evidence e ON e.lesson_id = l.id WHERE e.at <= %s "
        "GROUP BY l.id ORDER BY supports DESC, l.id",
        (now,),
    ).fetchall()
    return [row | {"status": standing(row["supports"], row["contradicts"], row["last"], now)} for row in rows]


def for_role(connection: psycopg.Connection, role: str, now: datetime) -> list[str]:
    found = [x["text"] for x in lessons(connection, now) if x["status"] == "active" and role in x["roles"]]
    return found[:SHOWN]


def earlier_ideas(connection: psycopg.Connection, symbol: str, before: str) -> list[dict[str, Any]]:
    """How the last ideas in this stock ended, and what the trade made if there was one."""
    rows = connection.execute(
        "SELECT c.id, c.started_at, c.report->'outcomes'->%(s)s AS o, p.result, t.status FROM desk.cycles c "
        "LEFT JOIN market.instruments i ON i.symbol = %(s)s "
        "LEFT JOIN trade.tickets t ON t.cycle_id = c.id AND t.instrument_id = i.id "
        "LEFT JOIN trade.positions p ON p.ticket_id = t.id "
        "WHERE c.report->'outcomes' ? %(s)s AND c.id <> %(c)s ORDER BY c.started_at DESC LIMIT 3",
        {"s": symbol, "c": before},
    ).fetchall()
    return [
        {"day": f"{r['started_at']:%d %b %Y}", "result": r["o"]["result"], "why": r["o"]["why"]}
        | ({"trade_result": f"{r['result']:.2f}"} if r["status"] == "closed" else {})
        for r in rows
    ]


CLOSED = """
SELECT t.id, t.cycle_id, i.symbol, i.currency, t.quantity, t.entry, t.stop, t.target, t.sessions,
       p.average_price, p.result, p.bought_at, x.purpose AS sold_by, x.at AS sold_at, x.price AS sold_price,
       (SELECT currency FROM trade.books) AS books
FROM trade.tickets t JOIN market.instruments i ON i.id = t.instrument_id
JOIN trade.positions p ON p.ticket_id = t.id
JOIN LATERAL (SELECT o.purpose, f.at, f.price FROM trade.orders o JOIN trade.fills f ON f.order_id = o.id
              WHERE o.ticket_id = t.id AND o.side = 'sell' ORDER BY f.id DESC LIMIT 1) x ON true
WHERE t.status = 'closed' AND t.cycle_id IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM memory.reviews r WHERE r.ticket_id = t.id)
ORDER BY t.id LIMIT %s
"""


def said_before(connection: psycopg.Connection, cycle_id: str | None, symbol: str) -> dict[str, Any]:
    """What each agent said about this stock in the cycle that led to the trade."""
    words = ("summary", "case", "thesis", "reason", "wrong_if", "stance", "trend", "decision")
    rows = connection.execute(
        "SELECT DISTINCT ON (t.role) t.role, c.output FROM desk.tasks t "
        "JOIN desk.agent_calls c ON c.task_id = t.id WHERE t.cycle_id = %s AND t.status = 'ready' "
        "AND split_part(t.step, ':', 2) = %s ORDER BY t.role, t.created_at DESC",
        (cycle_id, symbol),
    ).fetchall()
    return {
        r["role"]: {k: r["output"][k] for k in words if r["output"].get(k)}
        | {"confidence": r["output"].get("confidence")}
        for r in rows
    }


def unreviewed(connection: psycopg.Connection, tz: Any) -> list[dict[str, Any]]:
    """Closed trades nobody has looked back on yet, with what was said when they were opened."""
    trades = []
    for row in connection.execute(CLOSED, (AT_ONCE,)).fetchall():
        trades.append(
            {
                "ticket": row["id"],
                "symbol": row["symbol"],
                "currency": row["currency"],
                "quantity": row["quantity"],
                "stop": f"{row['stop']:.2f}",
                "target": f"{row['target']:.2f}",
                "paid": f"{row['average_price']:.2f}",
                "sold_at": f"{row['sold_price']:.2f}",
                "sold_because": row["sold_by"],
                "bought_on": f"{row['bought_at'].astimezone(tz):%Y-%m-%d}",
                "sold_on": f"{row['sold_at'].astimezone(tz):%Y-%m-%d}",
                "result_after_charges": f"{row['result']:.2f}",
                "result_currency": row["books"],
                "said_before": said_before(connection, row["cycle_id"], row["symbol"]),
            }
        )
    return trades


def learn(connection: psycopg.Connection, task_id: str, view: dict[str, Any], now: datetime) -> None:
    """Store a review once, however often this is called."""
    if connection.execute("SELECT 1 FROM memory.reviews WHERE task_id = %s", (task_id,)).fetchone():
        return

    def speak(lesson: int, ticket: int, effect: str) -> None:
        connection.execute(
            "INSERT INTO memory.evidence VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (lesson, ticket, effect, task_id, now),
        )

    for review in view["reviews"]:
        connection.execute(
            "INSERT INTO memory.reviews VALUES (%s, %s, %s, %s)",
            (review["ticket"], task_id, review["summary"], now),
        )
    for lesson in view["new_lessons"]:
        number = connection.execute(
            "INSERT INTO memory.lessons (text, roles, task_id, at) VALUES (%s, %s, %s, %s) RETURNING id",
            (lesson["text"], lesson["roles"], task_id, now),
        ).fetchone()["id"]
        for ticket in lesson["tickets"]:
            speak(number, ticket, "supports")
    for item in view["evidence"]:
        speak(item["lesson"], item["ticket"], item["effect"])
