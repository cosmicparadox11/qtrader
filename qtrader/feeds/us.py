"""Real US prices and news from Alpaca's free data plan, and company figures from the SEC.

The Alpaca key belongs to a free paper account that the person opens. This file only ever talks to Alpaca's
data address, which cannot place an order. On the free plan live prices come from one exchange, IEX.
Formats are from https://docs.alpaca.markets/us/reference and https://www.sec.gov/search-filings/edgar-application-programming-interfaces,
read on 24 December 2026. The SEC wants automated callers to say who they are, so the person gives a contact.
"""  # noqa: E501

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from qtrader.feeds.quotes import Quote
from qtrader.feeds.upstox import FeedError

ALPACA = "https://data.alpaca.markets"
SEC, SEC_DATA = "https://www.sec.gov", "https://data.sec.gov"
STEP = Decimal("0.0001")
SALES = (
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "Revenues",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
)
FLOWS = {  # name on the page: what companies call it in their filings, and the unit
    "Sales": (SALES, "USD"),
    "Operating profit": (("OperatingIncomeLoss",), "USD"),
    "Net profit": (("NetIncomeLoss",), "USD"),
    "Profit per share": (("EarningsPerShareDiluted",), "USD/shares"),
}
STOCKS = {
    "Shareholders' equity": (("StockholdersEquity",), "USD"),
    "Long-term debt": (("LongTermDebt", "LongTermDebtNoncurrent"), "USD"),
}


class UsData:
    source = "Alpaca (IEX) and SEC filings"

    def __init__(
        self,
        key: str,
        secret: str,
        contact: str,
        alpaca: str = ALPACA,
        sec: str = SEC,
        sec_data: str = SEC_DATA,
    ):
        self._alpaca = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
        self._sec = {"User-Agent": f"trading desk {contact}"}
        self.alpaca, self.sec, self.sec_data = alpaca, sec, sec_data

    @staticmethod
    def _get(url: str, headers: dict[str, str]) -> Any:
        host = url.split("/")[2]
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as reply:
                return json.loads(reply.read(), parse_float=Decimal)
        except urllib.error.HTTPError as error:
            hint = ". The key or the contact in .env may be wrong" if error.code in (401, 403) else ""
            raise FeedError(f"{host} refused the request ({error.code}){hint}") from error
        except (OSError, ValueError) as error:
            raise FeedError(f"{host} did not answer: {error}") from error

    def _data(self, path: str, **query: Any) -> dict[str, Any]:
        return self._get(f"{self.alpaca}{path}?{urllib.parse.urlencode(query)}", self._alpaca)

    # --- prices -----------------------------------------------------------

    def quotes(self, keys: list[str]) -> dict[str, Quote]:
        """Live prices by feed key. A stock with no buyers or no sellers is left out."""
        by_symbol = {key.split("|")[0]: key for key in keys}
        if not by_symbol:
            return {}
        found = {}
        for symbol, item in self._data(
            "/v2/stocks/snapshots", symbols=",".join(by_symbol), feed="iex"
        ).items():
            try:
                bid, ask = (Decimal(item["latestQuote"][side]).quantize(STEP) for side in ("bp", "ap"))
                if symbol not in by_symbol or not 0 < bid <= ask:
                    continue
                found[by_symbol[symbol]] = Quote(
                    bid=bid,
                    ask=ask,
                    last=Decimal(item["latestTrade"]["p"]).quantize(STEP),
                    previous_close=Decimal(item["prevDailyBar"]["c"]).quantize(STEP),
                    band_low=None,
                    band_high=None,
                    at=datetime.fromisoformat(item["latestQuote"]["t"]),
                    source="Alpaca (IEX)",
                )
            except (KeyError, TypeError, ArithmeticError, ValueError) as error:
                raise FeedError(f"Alpaca sent a price that cannot be read: {error!r}") from error
        return found

    def daily_bars(self, key: str, start: date, end: date) -> list[tuple[date, list[Decimal], int]]:
        """Daily prices of all US exchanges together, adjusted for splits."""
        symbol, rows, page = key.split("|")[0], [], None
        while True:
            answer = self._data(
                "/v2/stocks/bars", symbols=symbol, timeframe="1Day", start=start, end=end, feed="sip",
                adjustment="split", limit=10_000, **({"page_token": page} if page else {}),
            )  # fmt: skip
            for bar in answer["bars"].get(symbol, []):
                prices = [Decimal(bar[k]).quantize(STEP) for k in ("o", "h", "l", "c")]
                rows.append((datetime.fromisoformat(bar["t"]).date(), prices, int(bar["v"])))
            page = answer.get("next_page_token")
            if not page:
                return sorted(rows)

    def news(self, keys: list[str]) -> dict[str, list[dict[str, Any]]]:
        """Headlines and summaries, newest first."""
        found = {}
        for key in keys:
            answer = self._data("/v1beta1/news", symbols=key.split("|")[0], limit=50, sort="desc")
            found[key] = [
                {
                    "title": item["headline"],
                    "text": item["summary"] or "",
                    "link": item["url"] or "",
                    "published_at": item["created_at"],
                }
                for item in answer["news"]
            ]
        return found

    # --- companies --------------------------------------------------------

    def find_stock(self, symbol: str) -> dict[str, Any]:
        """The company behind a symbol, from the SEC's own list."""
        listed = self._get(f"{self.sec}/files/company_tickers.json", self._sec).values()
        match = next((row for row in listed if row["ticker"] == symbol), None)
        if match is None:
            raise FeedError(f"{symbol} is not on the SEC's list of US companies")
        number = f"{match['cik_str']:010d}"
        about = self._get(f"{self.sec_data}/submissions/CIK{number}.json", self._sec)
        return {
            "instrument_key": f"{symbol}|{number}",
            "name": match["title"],
            "instrument_type": None,
            "sector": about.get("sicDescription") or None,
        }

    def financials(self, number: str) -> list[dict[str, Any]]:
        """Sales, profit, equity and debt as filed: the last quarters and years, each with its period."""
        filed = self._get(f"{self.sec_data}/api/xbrl/companyfacts/CIK{number}.json", self._sec)
        facts = filed["facts"].get("us-gaap", {})
        figures = []
        for name, (concepts, unit) in FLOWS.items():
            rows = _latest(facts, concepts, unit)
            for label, days, count in (("quarter", range(80, 101), 5), ("year", range(350, 380), 3)):
                spans = [r for r in rows if _days(r) in days]
                figures += [_figure(name, f"{label} to {r['end']}", r, unit) for r in spans[:count]]
        for name, (concepts, unit) in STOCKS.items():
            figures += [_figure(name, f"on {r['end']}", r, unit) for r in _latest(facts, concepts, unit)[:5]]
        return figures


def _days(row: dict[str, Any]) -> int:
    return (date.fromisoformat(row["end"]) - date.fromisoformat(row["start"])).days


def _latest(facts: dict[str, Any], concepts: Iterable[str], unit: str) -> list[dict[str, Any]]:
    """One row for each period, newest first, as last filed. A company may change the name it files under."""
    best: list[dict[str, Any]] = []
    for concept in concepts:
        periods = {}
        for row in sorted(facts.get(concept, {}).get("units", {}).get(unit, []), key=lambda r: r["filed"]):
            periods[row.get("start"), row["end"]] = row
        rows = sorted(periods.values(), key=lambda r: r["end"], reverse=True)
        if rows and (not best or rows[0]["end"] > best[0]["end"]):
            best = rows
    if best:
        oldest = date.fromisoformat(best[0]["end"]) - timedelta(days=1200)
        best = [r for r in best if date.fromisoformat(r["end"]) > oldest]
    return best


def _figure(name: str, period: str, row: dict[str, Any], unit: str) -> dict[str, Any]:
    value = Decimal(row["val"])
    if unit == "USD":
        return {"name": name, "period": period, "value": f"{value / 10**6:f}", "unit": "dollars, million"}
    return {"name": name, "period": period, "value": str(value), "unit": "dollars"}
