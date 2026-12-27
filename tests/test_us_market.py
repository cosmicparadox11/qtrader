"""The first market abroad: dollar prices and dollar charges, in books that stay in rupees."""

import json
import threading
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest
import yaml
from fake_desk import work
from floor import IST, D, Floor

from qtrader import db
from qtrader.dashboard.data import Board
from qtrader.feeds import demo as demo_feed
from qtrader.feeds.quotes import store_quote
from qtrader.feeds.source import NO_KEY, Prices, add_stock
from qtrader.feeds.upstox import FeedError
from qtrader.feeds.us import UsData
from qtrader.graph.conductor import Conductor
from qtrader.graph.replay import replay
from qtrader.harness.desk import Desk
from qtrader.markets import load_market
from qtrader.markets.rulebook import Product, Side
from qtrader.risk.engine import Proposal
from qtrader.risk.settings import load_mandate
from qtrader.tools.bars import DataProblem, find_instrument
from qtrader.trading import ledger, rates, tickets
from qtrader.trading.orders import money

US = load_market("US_EQ")
NEW_YORK = ZoneInfo("America/New_York")
EVENING = datetime(2026, 12, 28, 20, 30, tzinfo=IST)  # 10:00 in New York, and the Indian market is shut


def set_rate(value, day=date(2026, 12, 24)):
    with money() as connection:
        connection.execute(
            "INSERT INTO market.macro VALUES ('usd_inr', %s, %s, 'test', now()) "
            "ON CONFLICT (series, day) DO UPDATE SET value = excluded.value",
            (day, D(value)),
        )


class Abroad(Floor):
    """The trading floor, with DEMOUS at a price the test controls."""

    def __init__(self, root, now=EVENING, price="190", **config):
        super().__init__(root, now, price, **config)
        self.market = US

    def refresh_quotes(self, now):
        if self.fresh and US.session_at(now) == "regular":
            half = D("0.01")
            quote = demo_feed.Quote(
                self.price - half, self.price + half, self.price, D(190), None, None, now, "test"
            )
            with money() as connection:
                store_quote(connection, find_instrument(connection, "US_EQ", "DEMOUS")["id"], quote)
        return []

    def buy(self, quantity=40, entry="190.50", stop="180", target="215"):
        proposal = Proposal(quantity=quantity, entry=D(entry), stop=D(stop), target=D(target), sessions=10)
        with db.connect() as connection:
            stock = find_instrument(connection, "US_EQ", "DEMOUS")
            rate = rates.recent(connection, "USD", load_market("IN_NSE"), self.now, self.config)
            ticket, waits = tickets.open_ticket(
                connection, self.signer, load_mandate(self.config), self.limits, load_market("IN_NSE"), US,
                rate, stock, proposal, self.price, self.now,
            )  # fmt: skip
            if not waits:
                self.queue(connection, ticket, entry)
        return ticket

    def equity(self):
        with db.connect() as connection:
            return ledger.equity(connection)[1]


@pytest.fixture
def abroad(demo):
    set_rate("90")
    return Abroad(demo, mandate={"markets": ["IN_NSE", "US_EQ"]})


# --- charges ------------------------------------------------------------------


def test_us_charges_are_right_to_the_cent():
    buy = US.cost(Side.BUY, Product.DELIVERY, D(200), 100)
    assert (buy.brokerage, buy.exchange, buy.service_tax) == (D("20.00"), D("1.00"), D("3.60"))
    assert buy.regulator == 0 and buy.total == D("24.60")
    sell = US.cost(Side.SELL, Product.DELIVERY, D(200), 100)
    assert sell.regulator == D("0.43")  # SEC 0.412, FINRA 0.0195, audit trail 0.0002
    small = US.cost(Side.BUY, Product.DELIVERY, D(20), 1)
    assert small.brokerage == 1 and small.service_tax == D("0.18")  # the least it takes, and GST on that


def test_the_fee_on_shares_stops_at_its_cap():
    cheap = US.cost(Side.SELL, Product.DELIVERY, D("0.50"), 1_000_000)
    assert cheap.regulator == D("10.30") + D("9.79") + 2  # 195 dollars without the cap


# --- the books ----------------------------------------------------------------


def test_a_dollar_trade_is_booked_in_rupees_at_the_rate_of_each_fill(abroad):
    start = abroad.equity()
    abroad.buy()
    abroad.step()
    fill = abroad.rows("SELECT * FROM trade.fills")[0]
    assert fill["rate"] == D("90.45")  # 90, and half a percent for changing the money
    paid = fill["price"] * 40
    assert abroad.cash() == start - round(paid * D("90.45"), 2) - round(fill["charges"] * D("90.45"), 2)
    assert abroad.watch.sentinel.reconcile() == []

    set_rate("95", date(2026, 12, 28))
    abroad.step(price="185")
    sold_at = D("95") * D("0.995")
    assert abroad.equity() == (abroad.cash() + 40 * 185 * 95).quantize(D("0.01"))
    abroad.step(price="179.90")  # through the stop
    abroad.step()
    assert abroad.held() == 0
    out = abroad.rows("SELECT * FROM trade.fills ORDER BY id DESC LIMIT 1")[0]
    assert out["rate"] == sold_at
    result = (out["price"] * 40 - out["charges"]) * sold_at - (paid + fill["charges"]) * D("90.45")
    booked = abroad.rows("SELECT result FROM trade.positions")[0]["result"]
    assert abs(booked - result) < D("0.0001")
    assert abs(abroad.equity() - start - result) < D("0.03")
    assert abroad.watch.sentinel.reconcile() == []


def test_rupee_totals_follow_the_exchange_rate_and_nothing_else(abroad):
    abroad.buy()
    abroad.step()
    before = abroad.equity()
    set_rate("99", date(2026, 12, 28))
    assert abroad.equity() == before + 40 * 190 * 9
    with db.connect() as connection:
        book = ledger.load_book(connection, load_market("IN_NSE"), abroad.now)
        board = Board(connection, abroad.root, abroad.config, abroad.now)
        shown = board.overview()["positions"][0]
    assert book.currency == "INR" and book.invested == 40 * 190 * 99
    assert shown["price"] == "190" and D(shown["value"]) == 40 * 190 * 99
    paid = abroad.rows("SELECT average_cost FROM trade.positions")[0]["average_cost"]
    assert D(shown["gain"]) == round(40 * (190 * 99 - paid), 2)  # most of it from the dollar


def test_a_fall_of_the_dollar_can_halt_new_trades(demo):
    set_rate("90")
    abroad = Abroad(demo, mandate={"markets": ["US_EQ"], "max_order_value": "10000000"})
    abroad.buy(quantity=500, stop="189")
    abroad.step()
    abroad.step(now=abroad.now + timedelta(minutes=2))
    set_rate("85", date(2026, 12, 28))
    abroad.step(now=abroad.now + timedelta(minutes=2))
    assert [h["kind"] for h in abroad.rows("SELECT kind FROM risk.halts")] == ["daily_loss"]


def test_an_old_exchange_rate_holds_up_buying_but_never_a_stop(abroad):
    abroad.buy()
    abroad.step()
    assert abroad.held() == 40
    late = datetime(2027, 1, 4, 20, 30, tzinfo=IST)  # the last rate is from 24 December
    with db.connect() as connection, pytest.raises(DataProblem, match="is from 2026-12-24"):
        rates.recent(connection, "USD", load_market("IN_NSE"), late, abroad.config)
    abroad.step(price="179", now=late)
    abroad.step()
    assert abroad.held() == 0 and abroad.orders()[-1]["purpose"] == "stop"


def test_an_order_waits_while_the_exchange_rate_is_old(abroad):
    abroad.buy()
    with money() as connection:
        connection.execute("UPDATE market.macro SET day = '2026-12-01'")
    abroad.step()
    assert abroad.orders()[0]["status"] == "ready"
    set_rate("90")
    abroad.step()
    assert abroad.held() == 40


def test_the_mandate_counts_in_rupees(demo):
    set_rate("90")
    abroad = Abroad(demo, mandate={"markets": ["IN_NSE", "US_EQ"], "max_order_value": "600000"})
    ticket = abroad.ticket(abroad.buy())  # 7,620 dollars
    assert ticket["status"] == "waiting_person" and "685,800.00" in ticket["problem"]


def test_a_us_trade_waits_for_the_person_until_the_mandate_names_the_market(demo):
    set_rate("90")
    abroad = Abroad(demo)
    assert "US_EQ is not in the mandate" in abroad.ticket(abroad.buy())["problem"]


def test_the_books_keep_the_currency_they_were_opened_in(abroad):
    path = abroad.config / "desk.yaml"
    path.write_text(path.read_text("utf-8").replace("home_market: IN_NSE", "home_market: US_EQ"), "utf-8")
    with pytest.raises(ValueError, match="the books are in INR"):
        abroad.restart()


# --- a whole cycle ------------------------------------------------------------


def test_a_cycle_can_buy_a_us_stock(demo):
    """Studied in the Indian afternoon. The order goes out when New York opens."""
    set_rate("90")
    now = datetime(2026, 12, 28, 14, 45, tzinfo=IST)
    config = demo / "config"
    stocks = {"IN_NSE": [], "US_EQ": ["DEMOUS"]}
    floor = Abroad(demo, now, mandate={"markets": ["IN_NSE", "US_EQ"]}, watchlist=stocks)
    feed = Prices(stocks)
    floor.refresh_slow, floor.refresh_quotes = feed.refresh_slow, feed.refresh_quotes
    floor.watch.study()
    floor.step()
    desk = Desk(root=demo, config=config, clock=lambda: floor.now)
    conductor = Conductor(desk)
    step = conductor.start("plan")
    while "agents" in step:
        for order in step["agents"]:
            work(desk, order, **({"quantity": 30} if order["agent"] == "portfolio-manager" else {}))
        floor.now += timedelta(seconds=30)
        floor.watch.step()
        step = conductor.next()
    outcome = step["report"]["outcomes"]["DEMOUS"]
    assert outcome["result"] == "order queued", outcome
    assert outcome["why"] == "it goes out from 28 Dec 2026 20:00"
    assert [line for line in replay(step["report"]["cycle"], demo) if line[1] != "ok"] == []
    stored = floor.rows("SELECT input FROM desk.decisions WHERE step = 'risk'")[0]["input"]["risk_input"]
    assert stored["stock"]["currency"] == "USD" and D(stored["stock"]["rate"]) == 90
    assert stored["book"]["currency"] == "INR"
    floor.step(now=EVENING.replace(hour=20, minute=0, second=5))
    floor.step()
    assert floor.held() > 0
    worth = floor.rows("SELECT sum(quantity * price * rate) AS n FROM trade.fills")[0]["n"]
    assert 0 < worth <= 1_010_000  # a tenth of one crore, in rupees
    assert floor.watch.sentinel.reconcile() == []


# --- the price feed -----------------------------------------------------------


def filing(end, value, start=None, filed="2026-11-03"):
    return {"end": end, "val": value, "filed": filed} | ({"start": start} if start else {})


@pytest.fixture
def america():
    """Stands in for Alpaca and the SEC, in the form their real answers have."""
    asked = []
    days = [d for n in range(420) if US.last_close(EVENING).date() >= (d := date(2025, 11, 3) + timedelta(n))]
    days = [d for d in days if d.weekday() < 5 and (d.year == 2025 or not US.holiday(d))]
    bars = [
        {
            "t": f"{d}T05:00:00Z",
            "o": 340 + i,
            "h": 342 + i,
            "l": 339 + i,
            "c": 341.123456 + i,
            "v": 40_000_000,
        }
        for i, d in enumerate(days)
    ]
    answers = {
        "/v2/stocks/snapshots": lambda q: {
            "AAPL": {
                "latestQuote": {"bp": 500.1, "ap": 500.2, "t": "2026-12-28T15:00:01.052763263Z"},
                "latestTrade": {"p": 500.15},
                "prevDailyBar": {"c": 499.5},
            },
            "QUIET": {"latestQuote": {"bp": 0, "ap": 0, "t": "2026-12-28T15:00:01Z"}},
        },
        "/v2/stocks/bars": lambda q: (
            {"bars": {"AAPL": bars[200:]}, "next_page_token": None}
            if "page_token" in q
            else {"bars": {"AAPL": bars[:200]}, "next_page_token": "more"}
        ),
        "/v1beta1/news": lambda q: {
            "news": [
                {"headline": "A headline", "summary": "", "url": None, "created_at": "2026-12-28T14:00:00Z"}
            ]
        },
        "/files/company_tickers.json": lambda q: {
            "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."}
        },
        "/submissions/CIK0000320193.json": lambda q: {"sicDescription": "Electronic Computers"},
        "/api/xbrl/companyfacts/CIK0000320193.json": lambda q: {
            "facts": {
                "us-gaap": {
                    "Revenues": {"units": {"USD": [filing("2018-09-29", 1, "2018-07-01", "2018-11-05")]}},
                    "RevenueFromContractWithCustomerExcludingAssessedTax": {
                        "units": {
                            "USD": [
                                filing("2026-06-27", 109_000_000_000, "2026-03-29", "2026-07-31"),
                                filing("2026-06-27", 109_417_000_000, "2026-03-29", "2026-08-15"),
                                filing("2026-06-27", 364_357_000_000, "2025-09-28", "2026-07-31"),
                                filing("2026-09-26", 478_834_000_000, "2025-09-28"),
                            ]
                        }
                    },
                    "EarningsPerShareDiluted": {
                        "units": {"USD/shares": [filing("2026-09-26", 8.98, "2025-09-28")]}
                    },
                    "StockholdersEquity": {"units": {"USD": [filing("2026-09-26", 112_093_000_000)]}},
                }
            }
        },
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            url = urlsplit(self.path)
            asked.append((url.path, dict(self.headers)))
            answer = answers[url.path]({k: v[0] for k, v in parse_qs(url.query).items()})
            content = json.dumps(answer).encode()
            self.send_response(answer if isinstance(answer, int) else 200)
            self.send_header("content-length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_port}"
    feed = UsData("key", "secret", "Someone someone@example.com", address, address, address)
    feed.answers, feed.asked = answers, asked
    yield feed
    server.shutdown()
    server.server_close()


def test_a_real_us_stock_gets_prices_news_and_figures(url, america):
    stock = add_stock(america, "US_EQ", "AAPL", EVENING)
    assert (stock["name"], stock["sector"]) == ("Apple Inc.", "Electronic Computers")
    assert (stock["currency"], stock["tick_size"], stock["feed_key"]) == ("USD", D("0.01"), "AAPL|0000320193")
    assert stock["bars"] > 250  # both pages
    prices = Prices({"US_EQ": ["AAPL"]}, us=america)
    assert prices.refresh_quotes(EVENING + timedelta(minutes=1)) == []
    assert prices.refresh_slow(EVENING) == []
    with db.connect() as connection:
        quote = connection.execute("SELECT * FROM market.quotes").fetchone()
        research = {r["kind"]: r for r in connection.execute("SELECT * FROM market.research").fetchall()}
    assert (quote["bid"], quote["last"], quote["band_low"]) == (D("500.1"), D("500.15"), None)
    assert research["news"]["content"]["items"][0]["title"] == "A headline"
    figures = {(f["name"], f["period"]): f["value"] for f in research["financials"]["content"]["figures"]}
    assert figures == {
        ("Sales", "quarter to 2026-06-27"): "109417",  # as last filed. Nine months are neither
        ("Sales", "year to 2026-09-26"): "478834",
        ("Profit per share", "year to 2026-09-26"): "8.98",
        ("Shareholders' equity", "on 2026-09-26"): "112093",
    }


def test_each_office_gets_only_its_own_key(america):
    america.quotes(["AAPL|0000320193"])
    america.financials("0000320193")
    (_, prices), (_, filings) = america.asked
    prices, filings = ({k.lower(): v for k, v in h.items()} for h in (prices, filings))
    assert prices["apca-api-key-id"] == "key" and "example.com" not in prices["user-agent"]
    assert "someone@example.com" in filings["user-agent"] and "apca-api-secret-key" not in filings


def test_faults_of_the_us_feed_are_reported(url, america):
    add_stock(america, "US_EQ", "AAPL", EVENING)
    with pytest.raises(FeedError, match="not on the SEC's list"):
        america.find_stock("NOPE")
    america.answers["/v2/stocks/snapshots"] = lambda q: 403
    assert "may be wrong" in Prices({"US_EQ": ["AAPL"]}, us=america).refresh_quotes(EVENING)[0]
    assert Prices({"US_EQ": ["AAPL"]}).refresh_quotes(EVENING) == [NO_KEY["US_EQ"]]


def test_the_watchlist_and_mandate_the_desk_ships_with_do_not_trade_abroad():
    from qtrader.paths import CONFIG

    assert yaml.safe_load((CONFIG / "watchlist.yaml").read_text("utf-8"))["US_EQ"] == []
    assert load_mandate().markets == ["IN_NSE"]
