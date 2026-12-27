"""Interest rates and exchange rates from the offices that set or publish them. No account, no key.

Read on 24 December 2026: the New York Fed's markets API, the US Treasury's daily yield file and the European
Central Bank's daily reference rates.
"""

from __future__ import annotations

import csv
import io
import json
import re
import urllib.request
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import NamedTuple

from qtrader.feeds.upstox import FeedError
from qtrader.trading.orders import money

FED = "https://markets.newyorkfed.org/api/rates/unsecured/effr/last/30.json"
TREASURY = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/"
    "{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv"
)
ECB = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"
EVERY = timedelta(hours=20)


class Point(NamedTuple):
    series: str
    day: date
    value: Decimal
    source: str


def fetch(url: str) -> str:
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; desk)"})
        with urllib.request.urlopen(request, timeout=15) as reply:
            return reply.read(5_000_000).decode("utf-8-sig")
    except (OSError, ValueError) as error:
        raise FeedError(f"{url.split('/')[2]} did not answer: {error}") from error


def policy_rate(text: str) -> list[Point]:
    rows = json.loads(text, parse_float=Decimal)["refRates"]
    return [
        Point("us_policy_rate", date.fromisoformat(r["effectiveDate"]), Decimal(r["targetRateTo"]), "NY Fed")
        for r in rows
    ]


def yields(text: str) -> list[Point]:
    points = []
    for row in csv.DictReader(io.StringIO(text)):
        day = datetime.strptime(row["Date"], "%m/%d/%Y").date()
        for series, column in (("us_10y", "10 Yr"), ("us_2y", "2 Yr")):
            points.append(Point(series, day, Decimal(row[column]), "US Treasury"))
    return points


def exchange_rates(text: str) -> list[Point]:
    """The bank gives every currency per euro. Rupees per dollar follow from the two."""
    points = []
    for day, block in re.findall(r"""<Cube time=["']([\d-]+)["']>(.*?)</Cube>""", text, re.DOTALL):
        per_euro = dict(re.findall(r"""currency=["'](\w+)["'] rate=["']([\d.]+)["']""", block))
        rate = (Decimal(per_euro["INR"]) / Decimal(per_euro["USD"])).quantize(Decimal("0.0001"))
        points.append(Point("usd_inr", date.fromisoformat(day), rate, "European Central Bank"))
    return points


class Economy:
    """Fetches what is due and stores it. One source that fails does not stop the others."""

    def __init__(self, get=fetch):
        self.get = get
        self._tried: datetime | None = None

    def refresh(self, now: datetime) -> list[str]:
        if self._tried and now - self._tried < timedelta(minutes=30):
            return []
        with money() as connection:
            last = connection.execute(
                "SELECT min(at) AS at FROM (SELECT max(fetched_at) AS at FROM market.macro GROUP BY source) s"
                " HAVING count(*) = 3"
            ).fetchone()
        if last and last["at"] and now - last["at"] < EVERY:
            return []
        self._tried, problems = now, []
        for url, read in (
            (FED, policy_rate),
            (TREASURY.format(year=now.year), yields),
            (ECB, exchange_rates),
        ):
            try:
                points = [p for p in read(self.get(url)) if p.day <= now.date()]
                if not points and not (read is yields and now.month == 1):  # January's file starts empty
                    raise ValueError("it holds no figures")
                if any(p.value <= 0 for p in points):
                    raise ValueError("a figure is not above zero")
            except FeedError as error:
                problems.append(str(error))
                continue
            except (ValueError, KeyError, TypeError, InvalidOperation) as error:
                problems.append(f"{url.split('/')[2]} answered in a form that cannot be read: {error}")
                continue
            self._store(points, now)
        return problems

    @staticmethod
    def _store(points: list[Point], now: datetime) -> None:
        with money() as connection, connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO market.macro (series, day, value, source, fetched_at) "
                "VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (series, day) DO UPDATE SET value = excluded.value, source = excluded.source, "
                "fetched_at = excluded.fetched_at",
                [(*p, now) for p in points],
            )
