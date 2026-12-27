"""What has changed on each trade the desk holds since it was bought. Worked out by code, without any agent.

The stop, the target and the time limit are guarded by `sentinel.py` whatever is found here. This only says
where a person may want a second look before one of them is reached.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg

from qtrader.graph.memory import said_before
from qtrader.harness.settings import Settings
from qtrader.markets import Market, load_market
from qtrader.tools import materials
from qtrader.tools.bars import Bar, DataProblem
from qtrader.tools.indicators import sma
from qtrader.trading import ledger, rulecheck

# When something is worth a second look. These are choices of ours, not facts about a market.
MOST_OF_THE_WAY = 50  # percent of the way from the price paid to the stop
NEARLY_THERE = 75  # and from here on it is news again, for somebody who looked before
USUAL_RANGES = 1.5  # a fall in one day, in average daily ranges
LATE = 70  # percent of the time used, while the price is not even half way to the target
MOST_NEWS = 10
SHOWN = (
    "close",
    "change_1d_pct",
    "sma_20",
    "sma_50",
    "sma_200",
    "rsi_14",
    "atr_14_pct",
    "high_20d",
    "low_20d",
)
WORDS = ("research-head", "portfolio-manager", "bull", "bear", "cro", "cio")


def look_over(connection: psycopg.Connection, now: datetime, settings: Settings) -> list[dict[str, Any]]:
    """Every open trade, with its figures and what changed. One that is being sold already is left out."""
    return [
        _one(connection, ticket, now, settings)
        for ticket in ledger.live_tickets(connection)
        if ticket["status"] == "open" and ticket["held"] > 0 and not ticket["close_requested"]
    ]


def _percent(part: Decimal, whole: Decimal) -> float:
    """How much of the way has been gone, from 0. A way without length has been gone entirely."""
    return round(max(float(part / whole * 100), 0.0), 1) if whole > 0 else 100.0


def _one(
    connection: psycopg.Connection, t: dict[str, Any], now: datetime, settings: Settings
) -> dict[str, Any]:
    market = load_market(t["market"])
    trade: dict[str, Any] = {
        "ticket": t["id"],
        "symbol": t["symbol"],
        "currency": t["currency"],
        "made_up": t["is_synthetic"],
        "bought_at": t["bought_at"].isoformat(),
        "changed": [],
        "problem": None,
    }
    try:
        desk = materials.load_prices(connection, market, t["symbol"], now)
    except DataProblem as problem:
        return trade | {"problem": str(problem)}
    last = desk.bars[-1]
    # A live price from before the last close is older than that close.
    live = t["quote_last"] is not None and t["quote_at"] >= last.closed_at - timedelta(minutes=5)
    price = t["quote_last"] if live else Decimal(str(last.close))
    paid = t["average_price"]
    held = market.sessions_since(
        t["bought_at"].astimezone(market.tz).date(), now.astimezone(market.tz).date()
    )
    trade |= {
        "paid": f"{paid:.2f}",
        "stop": f"{t['stop']:.2f}",
        "target": f"{t['target']:.2f}",
        "price": f"{price:.2f}",
        "price_at": (t["quote_at"] if live else last.closed_at)
        .astimezone(market.tz)
        .isoformat("T", "minutes"),
        "gain_pct": round(float((price / paid - 1) * 100), 2),
        "way_to_the_stop_pct": _percent(paid - price, paid - t["stop"]),
        "way_to_the_target_pct": _percent(price - paid, t["target"] - paid),
        "sessions_held": held,
        "most_sessions": t["sessions"],
        "indicators": {name: desk.indicators[name] for name in SHOWN if name in desk.indicators},
        "said_before": {
            role: words
            for role, words in said_before(connection, t["cycle_id"], t["symbol"]).items()
            if role in WORDS
        },
    }
    trade |= _news(connection, market, t, now, settings)
    found = _changes(trade, desk.bars, t["bought_at"], desk.indicators)
    if wrong := rulecheck.known_against(connection, t):
        found.append(("rules", wrong, wrong))
    trade["changed"] = [
        {"id": f"c{n}", "key": key, "mark": mark, "what": what}
        for n, (key, mark, what) in enumerate(found, start=1)
    ]
    return trade


def _news(
    connection: psycopg.Connection, market: Market, t: dict[str, Any], now: datetime, settings: Settings
) -> dict[str, Any]:
    """What was published since the purchase. News that cannot be had is said to be missing, not left out."""
    oldest = timedelta(hours=settings.news_max_age_hours)
    try:
        page = materials.load_research(connection, market, t["symbol"], "news", now, oldest)
    except DataProblem as problem:
        return {"news": [], "news_missing": str(problem)}
    new = [i for i in page["items"] if datetime.fromisoformat(i["published_at"]) > t["bought_at"]]
    new = sorted(new, key=lambda i: datetime.fromisoformat(i["published_at"]), reverse=True)[:MOST_NEWS]
    size = materials.NEWS_TEXT
    return {
        "news": [
            {
                "id": f"n{n}",
                "published_at": item["published_at"],
                "title": item["title"][:size],
                "text": item["text"][:size],
            }
            for n, item in enumerate(new, start=1)
        ],
        "news_missing": None,
    }


def _changes(
    trade: dict[str, Any], bars: list[Bar], bought_at: datetime, now: dict[str, float]
) -> list[tuple[str, str, str]]:
    """(what kind, what tells a new one from one seen before, in words). Never a stranger's words."""
    found = []
    to_stop, to_target = trade["way_to_the_stop_pct"], trade["way_to_the_target_pct"]
    if to_stop >= MOST_OF_THE_WAY:
        near = "nearly there" if to_stop >= NEARLY_THERE else ""
        found.append(
            (
                "stop",
                near,
                f"the price has gone {to_stop:.0f}% of the way from the price paid down to the stop",
            )
        )
    before = [b.close for b in bars if b.closed_at <= bought_at]
    since = [b for b in bars if b.closed_at > bought_at]
    average = sma(before, 50)
    if since and average and before[-1] >= average and now["close"] < now.get("sma_50", 0):
        found.append(("average", "", "it closed below its 50-day average, and was above it when bought"))
    fall, usual = -now["change_1d_pct"], now.get("atr_14_pct")
    if since and usual and fall >= USUAL_RANGES * usual:
        day = since[-1].day
        found.append(
            ("fall", str(day), f"it fell {fall:.2f}% on {day:%d %b}, and moves {usual:.2f}% on a usual day")
        )
    used = trade["sessions_held"] / trade["most_sessions"] * 100
    if used >= LATE and to_target < 50:
        said = (
            f"{trade['sessions_held']} of {trade['most_sessions']} trading days are used, and the price is "
        )
        found.append(("time", "", said + "not half way to the target"))
    if n := len(trade["news"]):
        said = "1 news item was" if n == 1 else f"{n} news items were"
        found.append(("news", trade["news"][0]["published_at"], f"{said} published since it was bought"))
    return found


def seen_in(page: dict[str, Any] | None) -> set[tuple[int, str, str]]:
    """Every change that was put before the agent in this second look."""
    trades = (page or {}).get("trades", [])
    seen = {(t["ticket"], c["key"], c["mark"]) for t in trades for c in t["changed"]}
    # Who saw a price close to the stop has also seen it on the way there.
    return seen | {(ticket, key, "") for ticket, key, _ in seen if key == "stop"}


def not_seen(trade: dict[str, Any], seen: set[tuple[int, str, str]]) -> list[dict[str, Any]]:
    return [c for c in trade["changed"] if (trade["ticket"], c["key"], c["mark"]) not in seen]
