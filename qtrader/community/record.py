"""The desk's results as the outside world may see them: percentages, closed trades only, losers included.

This is the only source of the website and of posts about the whole record. It never holds the size of a
position, an open trade, a plan, a file name or anything about the person.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg

from qtrader.harness.settings import load_settings
from qtrader.markets import load_market
from qtrader.risk.settings import load_limits

WHY_SOLD = {
    "stop": "fell to its stop",
    "target": "reached its target",
    "time": "time limit",
    "person": "sold by the owner",
}
CLOSED = """
SELECT i.symbol, i.name, i.market, i.is_synthetic, p.result, p.average_cost, p.bought_at,
       (SELECT sum(f.quantity) FROM trade.fills f JOIN trade.orders o ON o.id = f.order_id
        WHERE o.ticket_id = t.id AND o.side = 'buy') AS bought, x.at AS sold_at, x.purpose
FROM trade.tickets t JOIN trade.positions p ON p.ticket_id = t.id
JOIN market.instruments i ON i.id = t.instrument_id
JOIN LATERAL (SELECT o.purpose, f.at FROM trade.orders o JOIN trade.fills f ON f.order_id = o.id
              WHERE o.ticket_id = t.id AND o.side = 'sell' ORDER BY f.id DESC LIMIT 1) x ON true
WHERE t.status = 'closed' ORDER BY x.at DESC, t.id DESC
"""


def record(connection: psycopg.Connection, config: Path, now: datetime) -> dict[str, Any]:
    settings, limits = load_settings(config), load_limits(config)
    home, start = load_market(settings.home_market), limits.starting_cash
    days = connection.execute(
        "SELECT DISTINCT ON (day) (at AT TIME ZONE %s)::date AS day, equity FROM trade.equity "
        "ORDER BY day, at DESC",
        (home.timezone,),
    ).fetchall()
    top = worst = Decimal(0)
    for row in days:
        top = max(top, row["equity"], start)
        worst = max(worst, 1 - row["equity"] / top)
    trades = []
    for row in connection.execute(CLOSED).fetchall():
        result = row["result"] / (row["average_cost"] * row["bought"]) * 100
        market = load_market(row["market"])
        bought, sold = (row[k].astimezone(market.tz).date() for k in ("bought_at", "sold_at"))
        trades.append(
            {
                "symbol": row["symbol"],
                "name": row["name"],
                "market": market.name,
                "made_up": row["is_synthetic"],
                "bought": str(bought),
                "sold": str(sold),
                "days": (sold - bought).days,
                "why_sold": WHY_SOLD[row["purpose"]],
                "result_pct": f"{result:.2f}",
            }
        )
    won = sum(t["result_pct"][0] != "-" and Decimal(t["result_pct"]) > 0 for t in trades)
    open_now = connection.execute("SELECT count(*) AS n FROM trade.tickets WHERE status = 'open'").fetchone()
    return {
        "as_of": now.astimezone(home.tz).isoformat(timespec="minutes"),
        "paper": True,
        "made_up": any(t["made_up"] for t in trades),
        "since": str(days[0]["day"]) if days else None,
        "days": len(days),
        "gain_pct": f"{(days[-1]['equity'] / start - 1) * 100:.2f}" if days else "0.00",
        "worst_fall_pct": f"{worst * 100:.2f}",
        "closed": len(trades),
        "won": won,
        "lost": len(trades) - won,
        "open": open_now["n"],
        "curve": [{"day": str(r["day"]), "pct": f"{(r['equity'] / start - 1) * 100:.2f}"} for r in days],
        "trades": trades,
        "rules": {
            "most_lost_at_a_stop_pct": str(limits.loss_at_stop_pct),
            "most_in_one_stock_pct": str(limits.position_pct),
            "most_in_one_sector_pct": str(limits.sector_pct),
            "longest_days_held": limits.max_sessions,
        },
    }
