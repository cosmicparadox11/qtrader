"""Do our rules for the market still agree with what the broker publishes today?

Runs in `qtrader watch`, once each morning. NSE can add a holiday at a few days' notice, move a stock to
another series or change its price step. Until a day's check has been made, no real stock is bought on it.
The check never edits a rulebook: a person does that, after reading the exchange's own notice.

Upstox lists the holidays of the running year only, and calls every day it does not know open. So its list
counts only if it covers this year, and "open" from it never opens a day that our calendar has closed.
Price bands are not compared here: they come with each live price, and an order without one is refused.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from qtrader import db
from qtrader.feeds.upstox import FeedError, ListedDay, Upstox
from qtrader.markets import Market, MarketDataMissing, load_market
from qtrader.markets.rulebook import Hours, Session

HERE = "IN_NSE"  # the only market with somebody to ask
FROM = time(8)  # local. A check counts for a day only if it was made after this, before the first cycle
RETRY = timedelta(minutes=10)  # after no answer
AGAIN = timedelta(hours=1)  # while something is wrong, in case it was put right


def compare_days(
    market: Market, listed: Sequence[ListedDay], hours: Hours | None, today: date
) -> tuple[str | None, list[str]]:
    """Why nothing may be bought today, and what a person should look at for later days."""
    if not any(d.day.year == today.year for d in listed):
        raise FeedError(f"Upstox does not list the holidays of {today.year} yet")
    file, stop, notes = f"config/markets/{market.code.lower()}.yaml", None, []
    if market.is_trading_day(today):
        ours = Hours(start=market.sessions[Session.REGULAR].start, end=market.regular_close(today))
        if hours is None:
            stop = f"Upstox says {market.name} is closed today, and our calendar has it open"
        elif hours != ours:
            stop = (
                f"Upstox says {market.name} trades from {hours.start:%H:%M} to {hours.end:%H:%M} today, "
                f"and our rules say {ours.start:%H:%M} to {ours.end:%H:%M}"
            )
    closed = {d.day: d for d in listed if d.closed}
    for day in sorted(closed):
        if day == today and market.is_trading_day(day):
            stop = f"{market.name} is closed today ({closed[day].name}), and {file} does not say so"
        elif day > today and market.is_trading_day(day):
            notes.append(f"{day:%d %b %Y} is a holiday ({closed[day].name}). Add it to {file}")
    for holiday in market.holidays[today.year]:
        if holiday.day >= today and holiday.day.weekday() < 5 and holiday.day not in closed:
            notes.append(
                f"{holiday.day:%d %b %Y} ({holiday.name}) is a holiday in {file} and not at Upstox. "
                "The desk stays closed that day"
            )
    known = {s.day: s.hours for s in market.special_sessions}
    for special in listed:
        if special.day >= today and special.hours and not market.is_trading_day(special.day):
            if known.get(special.day) != special.hours:
                notes.append(
                    f"a special session on {special.day:%d %b %Y} ({special.name}), "
                    f"{special.hours.start:%H:%M} to {special.hours.end:%H:%M}, is not in {file}. "
                    "The desk stays closed then"
                )
    return stop, notes


def compare_stocks(
    stocks: Sequence[dict[str, Any]], listed: Sequence[dict[str, Any]]
) -> dict[str, str | None]:
    """Each stock, and what is wrong with it if its stored series or price step is not today's."""
    theirs = {s["instrument_key"]: s for s in listed}
    found: dict[str, str | None] = {}
    for stock in stocks:
        now = theirs.get(stock["feed_key"])
        if now is None:
            found[stock["symbol"]] = "it is not on Upstox's list of NSE stocks today"
        elif now["instrument_type"] != stock["series"]:
            found[stock["symbol"]] = (
                f"NSE trades it in series {now['instrument_type']} now, and we have {stock['series']}"
            )
        elif stock["tick_size"] is None or now["tick_size"] / 100 != stock["tick_size"]:  # theirs is in paise
            found[stock["symbol"]] = (
                f"its price step is {now['tick_size'] / 100:f} today, and we have {stock['tick_size']}"
            )
        else:
            found[stock["symbol"]] = None
    return found


def money():
    return db.connect(role="qtrader_money")


def _latest(connection: psycopg.Connection, code: str) -> dict[str, Any] | None:
    return connection.execute(
        "SELECT * FROM market.rule_checks WHERE market = %s ORDER BY id DESC LIMIT 1", (code,)
    ).fetchone()


def _counts(row: dict[str, Any] | None, market: Market, now: datetime) -> bool:
    """Whether this check was made this morning or later today."""
    begins = datetime.combine(now.astimezone(market.tz).date(), FROM, market.tz)
    return row is not None and begins <= row["checked_at"] <= now


def said(row: dict[str, Any]) -> list[str]:
    """A check in words, the most urgent first. Empty if everything agreed."""
    found = [f"no real stock is bought today: {row['today']}"] if row["today"] else []
    found += [
        f"{symbol} is not bought: {why}. To read it in again: uv run python -m qtrader add-stock {symbol}"
        for symbol, why in row["stocks"].items()
        if why
    ]
    return found + row["notes"]


def against(row: dict[str, Any]) -> list[str]:
    """What stands against buying on the day of this check. Notes on later days are not among it."""
    found = [row["today"]] if row["today"] else []
    return found + [f"{symbol}: {why}" for symbol, why in row["stocks"].items() if why]


def today(connection: psycopg.Connection, now: datetime) -> dict[str, Any] | None:
    row = _latest(connection, HERE)
    return row if _counts(row, load_market(HERE), now) else None


def not_today(connection: psycopg.Connection, stock: dict[str, Any], now: datetime) -> tuple[bool, list[str]]:
    """Whether today's check was made, and what it says against buying this stock."""
    if stock["market"] != HERE or stock["is_synthetic"]:
        return True, []
    row = today(connection, now)
    if row is None or stock["symbol"] not in row["stocks"]:
        return False, []
    return True, [p for p in (row["today"], row["stocks"][stock["symbol"]]) if p]


def known_against(connection: psycopg.Connection, stock: dict[str, Any]) -> str | None:
    """What the last check, of whatever day, found wrong with this stock. For before any agent studies it."""
    if stock["market"] != HERE or stock["is_synthetic"]:
        return None
    row = _latest(connection, HERE)
    return row and row["stocks"].get(stock["symbol"])


class RuleCheck:
    def __init__(self, feed: Upstox):
        self.feed = feed
        self._tried: datetime | None = None
        self.notes: list[str] = []

    def step(self, now: datetime) -> list[str]:
        """Make today's check if it is due. Returns what the person should know."""
        market = load_market(HERE)
        local = now.astimezone(market.tz)
        if local.time() < FROM:
            return []
        with money() as connection:
            row = _latest(connection, HERE)
            stocks = connection.execute(
                "SELECT symbol, feed_key, series, tick_size FROM market.instruments "
                "WHERE market = %s AND NOT is_synthetic AND feed_key IS NOT NULL ORDER BY symbol",
                (HERE,),
            ).fetchall()
        done = _counts(row, market, now)
        if done:
            self.notes = said(row)
            complete = all(s["symbol"] in row["stocks"] for s in stocks)
            fine = row["today"] is None and not any(row["stocks"].values())
            if complete and (fine or now - row["checked_at"] < AGAIN):
                return self.notes
        if self._tried and now - self._tried < RETRY:
            return self.notes
        self._tried = now
        try:
            stop, notes = compare_days(
                market, self.feed.listed_days(), self.feed.hours_on(local.date()), local.date()
            )
            wrong = compare_stocks(stocks, self.feed.shares()) if stocks else {}
        except (FeedError, MarketDataMissing, KeyError, TypeError) as error:
            if not done:
                self.notes = [f"today's market rules are not checked, so no real stock is bought: {error}"]
            return self.notes
        with money() as connection:
            row = connection.execute(
                "INSERT INTO market.rule_checks (market, checked_at, source, today, notes, stocks) "
                "VALUES (%s, %s, %s, %s, %s, %s) RETURNING *",
                (HERE, now, self.feed.source, stop, Jsonb(notes), Jsonb(wrong)),
            ).fetchone()
            db.record_event(
                connection,
                "rulecheck",
                "rules.checked",
                {"market": HERE, "today": stop, "wrong": [s for s, why in wrong.items() if why]},
            )
        self.notes = said(row)
        return self.notes
