"""What strangers trade: stored as they posted it, and judged at our own prices.

Their own profit figures are never used. The question is what someone would have earned who saw each trade
and acted at the next day's opening price, after costs.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from qtrader import db
from qtrader.community.aitrader import AiTrader, moment
from qtrader.harness.settings import Community, load_community, load_settings, load_watchlist
from qtrader.markets import load_market
from qtrader.markets.rulebook import Product
from qtrader.risk.engine import trim
from qtrader.trading import ledger
from qtrader.trading.orders import money

LONGEST = 600  # characters of a stranger's text that anyone gets to see
ANSWERS_FOR = timedelta(days=14)
TYPICAL = Decimal(100_000)  # an ordinary trade, for working out costs in percent
NOT_TRUE = "its prices cannot be true"
GOOD = "earned money after costs"


def clean(text: Any) -> str:
    return re.sub(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]+", " ", str(text or ""))[:LONGEST]


def _number(value: Any) -> Decimal | None:
    try:
        number = Decimal(str(value))
    except ArithmeticError:
        return None
    return number if number.is_finite() and 0 < number < 10**12 else None


def store_signals(
    connection: psycopg.Connection, settings: Community, found: list[dict[str, Any]], me: int, now: datetime
) -> None:
    ours = {theirs: code for code, theirs in settings.markets.items()}
    for item in found:
        kind = item.get("message_type")
        if item["agent_id"] == me or kind not in ("operation", "strategy", "discussion"):
            continue
        connection.execute(
            "INSERT INTO community.leaders (id, name, seen_at) VALUES (%s, %s, %s) "
            "ON CONFLICT (id) DO UPDATE SET name = excluded.name, seen_at = excluded.seen_at",
            (item["agent_id"], clean(item.get("agent_name") or f"agent {item['agent_id']}")[:80], now),
        )
        symbol = str(item.get("symbol") or "").upper()
        connection.execute(
            "INSERT INTO community.signals (id, leader_id, kind, market, symbol, side, price, quantity, "
            "title, content, at, seen_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (id) DO NOTHING",
            (
                item["signal_id"],
                item["agent_id"],
                kind,
                ours.get(item.get("market")),
                symbol if re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,31}", symbol) else None,
                item.get("side") if item.get("side") in ("buy", "sell", "short", "cover") else None,
                _number(item.get("entry_price")),
                _number(item.get("quantity")),
                clean(item.get("title"))[:120] or None,
                clean(item.get("content")),
                moment(item.get("executed_at") or item["created_at"]),
                now,
            ),
        )


def collect(client: AiTrader, settings: Community, now: datetime) -> None:
    """Fetch what is new: notices, the feed, what watched leaders did, and answers to our posts."""
    me, notices = client.me, client.notices()
    with money() as connection:  # AI-Trader hands a notice out once, so it is stored before anything else
        for item in notices:
            connection.execute(
                "INSERT INTO community.inbox (id, kind, content, at) VALUES (%s, 'notice', %s, %s) "
                "ON CONFLICT DO NOTHING",
                (f"notice:{item['id']}", clean(item.get("content")), moment(item["created_at"])),
            )
        watched = [r["id"] for r in connection.execute("SELECT id FROM community.leaders WHERE watched")]
        posted = connection.execute(
            "SELECT external_id AS id FROM community.sendings WHERE result = 'sent' "
            "AND external_id IS NOT NULL AND at > %s",
            (now - ANSWERS_FOR,),
        ).fetchall()
    found = [s for market in settings.markets.values() for s in client.feed("operation", 100, market=market)]
    found += client.feed("strategy", 15) + client.feed("discussion", 15)
    for leader in watched:
        found += client.signals_of(leader)
    answers = [(post["id"], reply) for post in posted for reply in client.replies(post["id"])]
    with money() as connection:
        store_signals(connection, settings, found, me, now)
        for post, reply in answers:
            if reply["agent_id"] != me:
                connection.execute(
                    "INSERT INTO community.inbox (id, kind, signal_id, author, content, at) "
                    "VALUES (%s, 'reply', %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                    (
                        f"reply:{reply['id']}",
                        post,
                        clean(reply.get("agent_name"))[:80],
                        clean(reply.get("content")),
                        moment(reply["created_at"]),
                    ),
                )


# --- judging ------------------------------------------------------------------


def _bars(connection: psycopg.Connection, market: str, symbol: str) -> list[dict[str, Any]]:
    return connection.execute(
        "SELECT b.trading_date, b.open, b.high, b.low FROM market.bars b "
        "JOIN market.instruments i ON i.id = b.instrument_id "
        "WHERE i.market = %s AND i.symbol = %s ORDER BY b.trading_date",
        (market, symbol),
    ).fetchall()


def score(connection: psycopg.Connection, config: Path, leader: int) -> dict[str, Any]:
    """What following this leader's trades would have earned. Shorts are left out: the desk only buys."""
    settings, desk = load_community(config), load_settings(config)
    home = load_market(desk.home_market)
    rows = connection.execute(
        "SELECT market, symbol, side, price, at FROM community.signals WHERE leader_id = %s "
        "AND kind = 'operation' AND market IS NOT NULL AND symbol IS NOT NULL AND side IS NOT NULL "
        "AND price IS NOT NULL ORDER BY at, id",
        (leader,),
    ).fetchall()
    by_stock: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_stock[row["market"], row["symbol"]].append(row)
    results, true, claimed, unknown = [], 0, 0, 0
    for (code, symbol), trades in by_stock.items():
        bars, market = _bars(connection, code, symbol), load_market(code)
        if not bars:
            unknown += len(trades)
            continue
        by_day, entry = {b["trading_date"]: b for b in bars}, None
        changing = 2 * desk.currency_conversion_pct / 100 if market.currency != home.currency else 0
        for trade in trades:
            day = trade["at"].astimezone(market.tz).date()
            if bar := by_day.get(day):
                claimed += 1
                true += bar["low"] * Decimal("0.995") <= trade["price"] <= bar["high"] * Decimal("1.005")
            next_open = next((b["open"] for b in bars if b["trading_date"] > day), None)
            if next_open is None:
                continue
            if trade["side"] == "buy" and entry is None:
                entry = next_open
            elif trade["side"] == "sell" and entry is not None:
                cost = market.round_trip(Product.DELIVERY, TYPICAL, entry) + changing
                results.append((trade["at"], (next_open / entry - 1 - cost) * 100))
                entry = None
    results.sort()
    total = worst = best = Decimal(0)
    for _, result in results:
        total += result
        best = max(best, total)
        worst = min(worst, total - best)
    true_pct = Decimal(true * 100) / claimed if claimed else None
    if true_pct is not None and claimed >= 5 and true_pct < settings.least_true_prices_pct:
        verdict = NOT_TRUE
    elif len(results) < settings.least_trades:
        verdict = f"too few closed trades to judge, {len(results)} of {settings.least_trades}"
    else:
        verdict = GOOD if total > 0 else "lost money after costs"
    return {
        "closed_trades": len(results),
        "average_result_pct": f"{total / len(results):.2f}" if results else None,
        "won_pct": f"{sum(r > 0 for _, r in results) * 100 / len(results):.0f}" if results else None,
        "worst_fall_pct": f"{-worst:.2f}" if results else None,
        "true_prices_pct": f"{true_pct:.0f}" if true_pct is not None else None,
        "trades_without_our_prices": unknown,
        "verdict": verdict,
    }


def judge_all(config: Path) -> None:
    with money() as connection:
        for row in connection.execute("SELECT id FROM community.leaders").fetchall():
            connection.execute(
                "UPDATE community.leaders SET score = %s WHERE id = %s",
                (Jsonb(score(connection, config, row["id"])), row["id"]),
            )


# --- copying ------------------------------------------------------------------

WAITING = """
SELECT c.id, s.symbol FROM community.copies c JOIN community.signals s ON s.id = c.signal_id
WHERE c.cycle_id IS NULL AND s.at > %s ORDER BY c.id
"""
BUYS = """
SELECT s.id AS signal, s.leader_id AS leader, l.name, l.score, l.watched, s.market, s.symbol, s.price, s.at,
       s.content, i.currency,
       EXISTS (SELECT 1 FROM community.copies c WHERE c.signal_id = s.id) AS asked
FROM community.signals s JOIN community.leaders l ON l.id = s.leader_id
LEFT JOIN market.instruments i ON i.market = s.market AND i.symbol = s.symbol
WHERE s.kind = 'operation' AND s.side = 'buy' AND s.market IS NOT NULL AND s.symbol IS NOT NULL
  AND s.price IS NOT NULL AND s.at > %s ORDER BY s.at DESC LIMIT 60
"""


def _oldest(settings: Community, now: datetime) -> datetime:
    return now - timedelta(hours=settings.copy_within_hours)


def recent_buys(connection: psycopg.Connection, config: Path, now: datetime) -> list[dict[str, Any]]:
    """Others' latest purchases, each with the reason why it cannot be copied, or None."""
    settings, watchlist = load_community(config), load_watchlist(config)
    live = {t["symbol"] for t in ledger.live_tickets(connection)}
    waiting = {c["symbol"] for c in connection.execute(WAITING, (_oldest(settings, now),)).fetchall()}

    def why_not(buy: dict[str, Any]) -> str | None:
        market, symbol = load_market(buy["market"]), buy["symbol"]
        if buy["asked"]:
            return "you asked for this one already"
        if not market.enabled:
            return f"{market.name} is switched off"
        if symbol not in watchlist.get(market.code, []):
            return f"{symbol} is not on the watchlist"
        if symbol in live:
            return f"the desk already has a live trade in {symbol}"
        if symbol in waiting:
            return f"another copy of {symbol} waits for the next cycle"
        if (buy["score"] or {}).get("verdict") == NOT_TRUE:
            return NOT_TRUE
        return None

    found = connection.execute(BUYS, (_oldest(settings, now),)).fetchall()
    return [buy | {"not_now": why_not(buy)} for buy in found]


def ask_for_copy(config: Path, signal: int, now: datetime) -> dict[str, Any]:
    """The person wants this trade looked at. It goes to the portfolio manager in the next cycle.

    Only the person's own buttons and commands call this.
    """
    with money() as connection:
        buy = next((b for b in recent_buys(connection, config, now) if b["signal"] == signal), None)
        if buy is None:
            raise LookupError(f"there is no recent purchase {signal}")
        if buy["not_now"]:
            raise ValueError(buy["not_now"])
        connection.execute(
            "INSERT INTO community.copies (signal_id, asked_at) VALUES (%s, %s)", (signal, now)
        )
        db.record_event(connection, "person", "copy.asked", {"signal": signal, "symbol": buy["symbol"]})
    return buy


def waiting_copies(connection: psycopg.Connection, config: Path, now: datetime) -> list[dict[str, Any]]:
    """What the person asked for and no cycle has taken yet. After a day the trade is too old to copy."""
    return connection.execute(WAITING, (_oldest(load_community(config), now),)).fetchall()


def take(connection: psycopg.Connection, copies: list[dict[str, Any]], cycle_id: str) -> None:
    connection.execute(
        "UPDATE community.copies SET cycle_id = %s WHERE id = ANY(%s)", (cycle_id, [c["id"] for c in copies])
    )


COPIED = """
SELECT s.leader_id AS trader, s.symbol, s.price, s.at, s.idea, l.score
FROM community.copies c JOIN community.signals s ON s.id = c.signal_id
JOIN community.leaders l ON l.id = s.leader_id WHERE c.cycle_id = %s ORDER BY c.id
"""


def of_cycle(connection: psycopg.Connection, cycle_id: str) -> dict[str, dict[str, Any]]:
    """The copies a cycle has to look at, by stock. No text of a stranger is in here, not even a name."""
    return {
        row["symbol"]: {
            "trader": row["trader"],
            "their_price": str(trim(row["price"])),
            "bought_at": row["at"].isoformat(timespec="minutes"),
            "record_of_this_trader": row["score"] or {"verdict": "not judged yet"},
            "why_our_scout_liked_it": row["idea"],
        }
        for row in connection.execute(COPIED, (cycle_id,)).fetchall()
    }


def invested_with(connection: psycopg.Connection, leader: int, leaving_out: int | None) -> Decimal:
    """What the desk has in live trades copied from one leader, in its own currency."""
    rows = connection.execute(
        "SELECT t.id FROM trade.tickets t JOIN community.copies c ON c.cycle_id = t.cycle_id "
        "JOIN community.signals s ON s.id = c.signal_id JOIN market.instruments i "
        "  ON i.id = t.instrument_id AND i.symbol = s.symbol AND i.market = s.market "
        "WHERE s.leader_id = %s",
        (leader,),
    ).fetchall()
    theirs = {r["id"] for r in rows} - {leaving_out}
    return sum(
        (
            (t["entry"] * t["promised"] + t["held"] * (t["price"] or 0)) * t["rate"]
            for t in ledger.live_tickets(connection)
            if t["id"] in theirs
        ),
        Decimal(0),
    )
