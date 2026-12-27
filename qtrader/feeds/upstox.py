"""Real Indian prices, news and company figures from Upstox, with its read-only Analytics Token.

The token cannot place orders. It is free, lasts a year and is made by the person in their own Upstox account.
Formats are from https://upstox.com/developer/api-documentation, read on 24 December 2026.
"""

from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from qtrader.feeds.quotes import Quote
from qtrader.markets.rulebook import Hours

API = "https://api.upstox.com"
STOCK_LIST = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
NAME = "trading-desk/1.0"
PAISA = Decimal("0.01")
INDIA = ZoneInfo("Asia/Kolkata")  # its times are moments, and the exchange's hours are local


class FeedError(RuntimeError):
    """The feed did not answer, or answered with something that cannot be used."""


@dataclass(frozen=True)
class ListedDay:
    """A day on Upstox's calendar that is not like the others, as far as NSE's market for shares goes."""

    day: date
    name: str
    closed: bool
    hours: Hours | None  # given when it is open on this day


class Upstox:
    source = "Upstox"

    def __init__(self, token: str | None, api: str = API, stock_list: str = STOCK_LIST):
        self._token, self.api, self.stock_list = token, api, stock_list

    def _get(self, path: str, **query: Any) -> Any:
        url = f"{self.api}{path}" + (f"?{urllib.parse.urlencode(query)}" if query else "")
        headers = {"Accept": "application/json", "User-Agent": NAME}  # it refuses Python's own default name
        if self._token:  # daily prices are answered without one
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10) as reply:
                body = json.loads(reply.read(), parse_float=Decimal)
        except urllib.error.HTTPError as error:
            hint = ". The token may be wrong or older than a year" if error.code == 401 else ""
            raise FeedError(f"Upstox refused {path} ({error.code}){hint}") from error
        except (OSError, ValueError) as error:
            raise FeedError(f"Upstox did not answer {path}: {error}") from error
        if body.get("status") != "success" or "data" not in body:
            raise FeedError(f"Upstox could not answer {path}")
        return body["data"]

    # --- prices -----------------------------------------------------------

    def quotes(self, keys: list[str]) -> dict[str, Quote]:
        """Live prices by instrument key. A stock with no buyers or no sellers is left out."""
        if not keys:
            return {}
        found = {}
        for item in self._get("/v2/market-quote/quotes", instrument_key=",".join(keys)).values():
            try:
                bid, ask = (Decimal(item["depth"][side][0]["price"]) for side in ("buy", "sell"))
                last = Decimal(item["last_price"]).quantize(PAISA)
                if bid <= 0 or ask <= 0:
                    continue
                found[item["instrument_token"]] = Quote(
                    bid=bid,
                    ask=ask,
                    last=last,
                    previous_close=(last - Decimal(item["net_change"])).quantize(PAISA),
                    band_low=Decimal(item["lower_circuit_limit"]),
                    band_high=Decimal(item["upper_circuit_limit"]),
                    at=datetime.fromisoformat(item["timestamp"]),
                    source=self.source,
                )
            except (KeyError, IndexError, TypeError, ArithmeticError, ValueError) as error:
                raise FeedError(f"Upstox sent a price that cannot be read: {error!r}") from error
        return found

    def daily_bars(self, key: str, start: date, end: date) -> list[tuple[date, list[Decimal], int]]:
        name = urllib.parse.quote(key, safe="")
        candles = self._get(f"/v3/historical-candle/{name}/days/1/{end}/{start}")["candles"]
        rows = [
            (datetime.fromisoformat(c[0]).date(), [Decimal(p).quantize(PAISA) for p in c[1:5]], int(c[5]))
            for c in candles
        ]
        return sorted(rows)

    def minutes(self, key: str, day: date, today: bool) -> list[tuple[datetime, Decimal, Decimal, int]]:
        """Start, low, high and volume of each minute of one day."""
        name = urllib.parse.quote(key, safe="")
        path = f"intraday/{name}/minutes/1" if today else f"{name}/minutes/1/{day}/{day}"
        return [
            (datetime.fromisoformat(c[0]), Decimal(c[3]), Decimal(c[2]), int(c[5]))
            for c in self._get(f"/v3/historical-candle/{path}")["candles"]
        ]

    # --- the calendar, which needs no token -------------------------------

    @staticmethod
    def _hours(sessions: list[dict[str, Any]]) -> Hours | None:
        """NSE's hours among those of all exchanges. None if it is not there, which means closed."""
        for one in sessions:
            if one["exchange"] == "NSE":
                start, end = (
                    datetime.fromtimestamp(int(one[k]) / 1000, INDIA).time().replace(microsecond=0)
                    for k in ("start_time", "end_time")
                )
                return Hours(start=start, end=end)
        return None

    def listed_days(self) -> list[ListedDay]:
        """Holidays and special sessions. It covers the running year and nothing after it."""
        try:
            return [
                ListedDay(
                    date.fromisoformat(d["date"]),
                    str(d["description"]),
                    "NSE" in d["closed_exchanges"],
                    self._hours(d["open_exchanges"]),
                )
                for d in self._get("/v2/market/holidays")
            ]
        except (KeyError, TypeError, ValueError) as error:
            raise FeedError(f"Upstox sent a calendar that cannot be read: {error!r}") from error

    def hours_on(self, day: date) -> Hours | None:
        """When NSE's market for shares trades on this day. None: it does not."""
        try:
            return self._hours(self._get(f"/v2/market/timings/{day}"))
        except (KeyError, TypeError, ValueError) as error:
            raise FeedError(f"Upstox sent hours that cannot be read: {error!r}") from error

    # --- the person's own account -----------------------------------------

    def check_account(self) -> None:
        """Raises FeedError unless cash, holdings and positions can all be read. Returns none of it."""
        try:
            Decimal(self._get("/v2/user/get-funds-and-margin")["equity"]["available_margin"])
            for path in ("long-term-holdings", "short-term-positions"):
                for item in self._get(f"/v2/portfolio/{path}"):
                    int(item["quantity"]), str(item["instrument_token"])
        except FeedError as error:
            hint = "this needs a fixed internet address, registered at Upstox. See docs/always-on.md"
            raise FeedError(f"{error} ({hint})") from error
        except (KeyError, TypeError, ArithmeticError, ValueError) as error:
            raise FeedError(f"Upstox described the account in an unknown form: {error!r}") from error

    # --- companies --------------------------------------------------------

    def shares(self) -> list[dict[str, Any]]:
        """The public list of what trades on NSE's market for shares."""
        try:
            with urllib.request.urlopen(self.stock_list, timeout=60) as reply:
                listed = json.loads(gzip.decompress(reply.read()), parse_float=Decimal)
        except (OSError, ValueError) as error:
            raise FeedError(f"the list of NSE stocks could not be read: {error}") from error
        return [s for s in listed if s.get("segment") == "NSE_EQ"]

    def companies(self) -> list[dict[str, Any]]:
        """Every company on the main board. Funds, bonds and the board for small firms are other series."""
        return [
            s
            for s in self.shares()
            if s.get("instrument_type") in ("EQ", "BE", "BZ") and s.get("isin", "").startswith("INE")
        ]

    def listed(self, symbol: str) -> dict[str, Any]:
        matches = [s for s in self.shares() if s.get("trading_symbol") == symbol]
        if len(matches) != 1:
            raise FeedError(f"{symbol} is not on Upstox's list of NSE stocks")
        return matches[0]

    def find_stock(self, symbol: str) -> dict[str, Any]:
        found = self.listed(symbol)
        isin = found["instrument_key"].split("|", 1)[1]
        return found | {
            "sector": self._get(f"/v2/fundamentals/{isin}/profile").get("sector") or None,
            "price_step": found["tick_size"] / 100,  # the list gives it in paise
        }

    def news(self, keys: list[str]) -> dict[str, list[dict[str, Any]]]:
        """Headlines and summaries from the past 7 days, newest first."""
        found: dict[str, list[dict[str, Any]]] = {key: [] for key in keys}
        for start in range(0, len(keys), 30):  # the most one request may ask for
            part = keys[start : start + 30]
            data = self._get("/v2/news", category="instrument_keys", instrument_keys=",".join(part))
            for key, items in data.items():
                found[key] = [
                    {
                        "title": item["heading"],
                        "text": item.get("summary") or "",
                        "link": item["article_link"],
                        "published_at": datetime.fromtimestamp(
                            item["published_time"] / 1000, UTC
                        ).isoformat(),
                    }
                    for item in items
                ]
        return found

    def quarters(self, isin: str, basis: str) -> list[tuple[str, str, Decimal]]:
        """Period, category and crore rupees of each quarter. It does not say when a result came out."""
        path = f"/v2/fundamentals/{isin}/income-statement"
        found = self._get(path, type=basis, time_period="quarterly")
        try:
            rows = [
                (row["period"], line["category"], Decimal(row["value"]))
                for line in found.get("income_statement") or []
                for row in line["history"]
                if row["value"] is not None
            ]
            if rows and found["units_in"] != "crore":
                raise ValueError(f"the unit is {found['units_in']}")
            if not all(value.is_finite() for _, _, value in rows):
                raise ValueError("a figure is not a number")
        except (KeyError, TypeError, AttributeError, ArithmeticError, ValueError) as error:
            raise FeedError(f"Upstox sent results in an unknown form: {error!r}") from error
        return rows

    def financials(self, isin: str) -> list[dict[str, Any]]:
        """Ratios, and up to 6 quarters of sales and profit. Every figure carries its name and period."""
        facts = []
        for ratio in self._get(f"/v2/fundamentals/{isin}/key-ratios"):
            facts.append(
                {
                    "name": ratio["name"],
                    "period": "latest",
                    "value": ratio["company_value"],
                    "sector_value": ratio["sector_value"],
                }
            )
        income = self._get(
            f"/v2/fundamentals/{isin}/income-statement", type="consolidated", time_period="quarterly"
        )
        for line in income["income_statement"]:
            for row in line["history"][:6]:
                facts.append(
                    {
                        "name": line["category"],
                        "period": row["period"],
                        "value": str(row["value"]),
                        "unit": f"rupees, {income['units_in']}",
                    }
                    | ({"change": row["change"]} if row.get("change") else {})
                )
        return facts
