"""Collects the quarterly results of every company on the list and writes down when each was first seen.

The feed names the quarter and not the day a result came out. A model that used a result from the end of its
quarter would see the future. So each figure is kept with two moments: the last look without it, and the first
look with it. Rows are only added. Companies that leave the list are still followed, or only winners would
remain.

Upstox lets the person keep the figures for their own use and lets nobody show them to others. So the role
behind the pages and the agents cannot read a figure (migration 0016).
"""

from __future__ import annotations

import calendar
import time
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg

from qtrader.feeds.source import company
from qtrader.feeds.upstox import FeedError, Upstox
from qtrader.trading.orders import money

EVERY = timedelta(hours=20)  # once a day, whenever the watch happens to run
AFTER_TROUBLE = timedelta(minutes=30)
PAUSE = 0.25  # seconds between requests. Upstox allows 500 a minute and 2000 in half an hour
UNKNOWN = (400, 404)  # the feed does not have this company, or not on this basis


def quarter_end(period: str) -> date:
    """The last day of `Mar 2026`."""
    try:
        month = datetime.strptime(period, "%b %Y")
    except (TypeError, ValueError) as error:
        raise FeedError(f"a result names its period in an unknown form: {period!r}") from error
    return date(month.year, month.month, calendar.monthrange(month.year, month.month)[1])


class Collector:
    """Works through the companies in small pieces, like the market scan."""

    def __init__(self, feed: Upstox, pause: float = PAUSE):
        self.feed, self.pause = feed, pause
        self._wait_until: datetime | None = None
        self.notes: list[str] = []

    def step(self, now: datetime, seconds: float = 10) -> tuple[bool, list[str]]:
        """Collect for a while. Returns whether there is more to do, and what the person should know."""
        if self._wait_until and now < self._wait_until:
            return False, self.notes
        began = time.monotonic()
        with money() as connection:
            due = connection.execute(
                "SELECT s.symbol, s.feed_key FROM research.stocks s LEFT JOIN research.result_checks c "
                "ON c.isin = split_part(s.feed_key, '|', 2) WHERE c.tried_at IS NULL OR c.tried_at <= %s "
                "ORDER BY c.tried_at NULLS FIRST, s.symbol",
                (now - EVERY,),
            ).fetchall()
        for stock in due:
            if time.monotonic() - began > seconds:
                return True, []
            isin, problem, found = company(stock["feed_key"]), None, None
            try:
                found = self._ask(isin)
            except FeedError as error:
                if _refusal(error) not in UNKNOWN:  # it is the feed that has trouble, not this company
                    self._wait_until = now + AFTER_TROUBLE
                    self.notes = [f"company results could not be collected, trying again later: {error}"]
                    return False, self.notes
                problem = "the feed has no results for it"
            # The moment is taken after the answer, so a result is never dated before it was here.
            seen = now + timedelta(seconds=time.monotonic() - began)
            with money() as connection:
                store(connection, isin, stock["symbol"], found, problem, seen)
        self._wait_until, self.notes = None, []
        return False, []

    def _ask(self, isin: str) -> tuple[str, dict[tuple[date, str], Decimal]] | None:
        """The results of the whole group. Only a company without a group is read on its own."""
        refused = None
        for basis in ("consolidated", "standalone"):
            time.sleep(self.pause)
            try:
                rows = self.feed.quarters(isin, basis)
            except FeedError as error:
                if _refusal(error) not in UNKNOWN:
                    raise
                refused = error
                continue
            if rows:
                return basis, {(quarter_end(period), category): crore for period, category, crore in rows}
        if refused:
            raise refused
        return None


def _refusal(error: FeedError) -> int | None:
    return getattr(error.__cause__, "code", None)


def store(
    connection: psycopg.Connection,
    isin: str,
    symbol: str,
    found: tuple[str, dict[tuple[date, str], Decimal]] | None,
    problem: str | None,
    now: datetime,
) -> int:
    """Keep what is new or different. Returns how many figures were added."""
    before = connection.execute(
        "SELECT answered_at FROM research.result_checks WHERE isin = %s FOR UPDATE", (isin,)
    ).fetchone()
    connection.execute(
        "INSERT INTO research.result_checks VALUES (%s, %s, %s, %s, %s) ON CONFLICT (isin) DO UPDATE SET "
        "symbol = excluded.symbol, tried_at = excluded.tried_at, problem = excluded.problem, "
        "answered_at = coalesce(excluded.answered_at, research.result_checks.answered_at)",
        (isin, symbol, now, now if problem is None else None, problem),
    )
    if not found:
        return 0
    basis, figures = found
    known = {
        (r["period_end"], r["category"]): r["crore"]
        for r in connection.execute(
            "SELECT DISTINCT ON (period_end, category) period_end, category, crore FROM research.results "
            "WHERE isin = %s AND basis = %s ORDER BY period_end, category, seen_at DESC",
            (isin, basis),
        ).fetchall()
    }
    quarters = {end for end, _ in known}
    added = []
    for (end, category), value in sorted(figures.items()):
        crore = value.quantize(Decimal("0.0001"))
        if known.get((end, category)) == crore:
            continue
        if not known:
            what = "there"
        elif (end, category) in known:
            what = "corrected"
        else:
            what = "new" if end > max(quarters) else "filled"
        since = None if what == "there" else before["answered_at"]
        added.append((isin, basis, end, category, crore, what, since, now))
    with connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO research.results "
            "(isin, basis, period_end, category, crore, what, not_seen_at, seen_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            added,
        )
    return len(added)


def progress(connection: psycopg.Connection) -> dict[str, Any]:
    """How the collection is going, in counts only. A page never gets a figure or a company's name."""
    checks = connection.execute(
        "SELECT count(*) FILTER (WHERE answered_at IS NOT NULL) AS answered, "
        "count(*) FILTER (WHERE problem IS NOT NULL) AS refused, max(answered_at) AS last "
        "FROM research.result_checks"
    ).fetchone()
    counts = connection.execute(
        "SELECT count(DISTINCT isin) AS companies, min(seen_at) AS since, "
        "count(DISTINCT (isin, period_end)) FILTER (WHERE what = 'there') AS undated, "
        "count(DISTINCT (isin, period_end)) FILTER (WHERE what = 'new') AS dated, "
        "count(DISTINCT period_end) FILTER (WHERE what = 'new') AS quarters, "
        "count(*) FILTER (WHERE what = 'corrected') AS corrected FROM research.results"
    ).fetchone()
    listed = connection.execute("SELECT count(*) AS n FROM research.stocks").fetchone()["n"]
    return {"listed": listed} | checks | counts
