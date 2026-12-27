"""The Upstox feed against a stand-in on this computer, in the format its documentation shows."""

import gzip
import json
import threading
from datetime import date, datetime, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from conftest import NOW
from floor import IST

from qtrader import db
from qtrader.feeds import source
from qtrader.feeds.source import Prices, add_stock
from qtrader.feeds.upstox import FeedError, Upstox
from qtrader.harness.settings import add_to_watchlist, load_settings, load_watchlist
from qtrader.markets import load_market
from qtrader.tools import materials
from qtrader.tools.bars import DataProblem

KEY = "NSE_EQ|INE000A01011"
OPEN = datetime(2026, 12, 24, 11, 0, tzinfo=IST)
LISTED = {
    "segment": "NSE_EQ", "name": "EXAMPLE LIMITED", "exchange": "NSE", "isin": "INE000A01011",
    "instrument_type": "EQ", "instrument_key": KEY, "trading_symbol": "EXAMPLE",
    "tick_size": 10.0, "lot_size": 1,
}  # fmt: skip


def candles(start, end):
    market, day, rows, n = load_market("IN_NSE"), date.fromisoformat(end), [], 0
    while n < 260:
        if day.weekday() < 5 and not (day.year in market.holidays and market.holiday(day)):
            price = 1500 - n * 0.5
            rows.append([f"{day}T00:00:00+05:30", price, price + 5, price - 5, price + 1, 900000, 0])
            n += 1
        day -= timedelta(days=1)
    return rows


@pytest.fixture
def exchange():
    """`answers` can be changed by a test. `asked` holds each path, its query and the token."""
    asked = []

    def quote():
        return {
            "NSE_EQ:EXAMPLE": {
                "instrument_token": KEY, "last_price": 1501.0, "net_change": 12.5,
                "lower_circuit_limit": 1339.7, "upper_circuit_limit": 1637.3,
                "timestamp": OPEN.isoformat(),
                "depth": {"buy": [{"price": 1500.9}], "sell": [{"price": 1501.1}]},
            }
        }  # fmt: skip

    answers = {
        "/v2/market-quote/quotes": lambda q: quote(),
        "/v3/historical-candle": lambda q: {"candles": candles(q["start"], q["end"])},
        "/v2/news": lambda q: {
            KEY: [{"heading": "A headline", "summary": "Its text", "article_link": "https://example.com/1",
                   "published_time": int(OPEN.timestamp() * 1000)}]
        },
        "/key-ratios": lambda q: [
            {"name": "P/E", "company_value": "24.6", "sector_value": "27.1"},
            {"name": "ROE", "company_value": "19.8", "sector_value": "14.2"},
        ],
        "/income-statement": lambda q: {
            "units_in": "crore",
            "income_statement": [
                {"category": "Revenue", "history": [{"period": "Sep 2026", "value": 412.5, "change": "6.3%"}]}
            ],
        },
        "/profile": lambda q: {"sector": "Examples"},
    }  # fmt: skip

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/list":
                return self.reply(200, gzip.compress(json.dumps([LISTED]).encode()))
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            asked.append((unquote(url.path), query, self.headers.get("authorization")))
            if url.path.startswith("/v3"):
                query["end"], query["start"] = url.path.split("/")[-2:]
            name = next(n for n in answers if url.path.startswith(n) or url.path.endswith(n))
            answer = answers[name](query)
            if isinstance(answer, int):
                return self.reply(answer, b"{}")
            self.reply(200, json.dumps({"status": "success", "data": answer}).encode())

        def reply(self, status, content):
            self.send_response(status)
            self.send_header("content-length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_port}"
    feed = Upstox("read-only-token", address, f"{address}/list")
    feed.answers, feed.asked = answers, asked
    yield feed
    server.shutdown()
    server.server_close()


def test_a_real_stock_gets_prices_news_and_figures(url, exchange):
    stock = add_stock(exchange, "IN_NSE", "EXAMPLE", NOW)
    assert (stock["sector"], stock["tick_size"], stock["bars"]) == ("Examples", Decimal("0.1"), 260)
    prices = Prices({"IN_NSE": ["EXAMPLE"]}, exchange)
    assert prices.refresh_slow(NOW) == []
    settings, market = load_settings(), load_market("IN_NSE")
    with db.connect() as connection:
        for prepare in materials.ANALYSTS.values():
            assert prepare(connection, market, "EXAMPLE", NOW, settings).pages
        page = materials.news(connection, market, "EXAMPLE", NOW, settings).pages["get_news"]
    assert page["items"][0]["title"] == "A headline"
    assert "example.com" not in json.dumps(page)  # agents do not get links

    assert prices.refresh_quotes(OPEN) == []
    with db.connect() as connection:
        quote = connection.execute("SELECT * FROM market.quotes").fetchone()
    assert (quote["bid"], quote["last"], quote["previous_close"]) == (
        Decimal("1500.9"),
        1501,
        Decimal("1488.5"),
    )
    assert {token for _, _, token in exchange.asked} == {"Bearer read-only-token"}

    exchange.asked.clear()
    assert prices.refresh_slow(NOW + timedelta(minutes=5)) == []
    assert exchange.asked == []  # nothing is due yet
    prices.refresh_slow(NOW + timedelta(minutes=31))
    assert [path for path, _, _ in exchange.asked] == ["/v2/news"]


def test_a_silent_or_refusing_feed_is_reported_and_asked_again_later(url, exchange):
    add_stock(exchange, "IN_NSE", "EXAMPLE", NOW)
    prices = Prices({"IN_NSE": ["EXAMPLE"]}, exchange)
    exchange.answers["/v2/news"] = lambda q: 401
    exchange.answers["/v2/market-quote/quotes"] = lambda q: 500
    assert "older than a year" in prices.refresh_slow(NOW)[0]
    assert "(500)" in prices.refresh_quotes(OPEN)[0]
    exchange.asked.clear()
    prices.refresh_slow(NOW + timedelta(minutes=5))
    assert exchange.asked == []
    prices.refresh_slow(NOW + timedelta(minutes=11))
    assert exchange.asked != []


def test_without_a_token_real_stocks_have_no_data(url, exchange):
    add_stock(exchange, "IN_NSE", "EXAMPLE", NOW)
    prices = Prices({"IN_NSE": ["EXAMPLE"]})
    assert prices.refresh_quotes(OPEN) == [source.NO_KEY["IN_NSE"]]
    assert source.NO_KEY["IN_NSE"] in prices.refresh_slow(NOW)[0]


@pytest.mark.parametrize(
    ("symbol", "change", "error", "message"),
    [
        ("NOSUCH", {}, FeedError, "not on Upstox's list"),
        ("EXAMPLE", {"tick_size": 5.0}, DataProblem, "price step is 0.05, and our rule gives 0.1"),
    ],
)
def test_a_stock_that_does_not_fit_is_refused(url, exchange, monkeypatch, symbol, change, error, message):
    monkeypatch.setitem(LISTED, "tick_size", change.get("tick_size", 10.0))
    with pytest.raises(error, match=message):
        add_stock(exchange, "IN_NSE", symbol, NOW)
    with db.connect() as connection:
        assert connection.execute("SELECT 1 FROM market.instruments").fetchone() is None


def test_adding_to_the_watchlist_keeps_the_rest_of_the_file(tmp_path):
    file = tmp_path / "watchlist.yaml"
    file.write_text("# mine\nIN_NSE: [DEMO]\n", encoding="utf-8")
    add_to_watchlist("IN_NSE", "M&M", tmp_path)
    add_to_watchlist("IN_NSE", "M&M", tmp_path)
    assert file.read_text("utf-8") == "# mine\nIN_NSE: [DEMO, M&M]\n"
    assert load_watchlist(tmp_path) == {"IN_NSE": ["DEMO", "M&M"]}
