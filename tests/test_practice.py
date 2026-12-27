"""The practice run with Upstox, against stand-ins in the form of its documentation."""

import json
import re
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import psycopg
import pytest
from floor import MONDAY, D, Floor

from qtrader import db
from qtrader.feeds.upstox import FeedError, Upstox
from qtrader.harness.settings import load_practice
from qtrader.paths import ROOT
from qtrader.trading import practice
from qtrader.trading.upstox import Refusal, TestDesk

KEY = "NSE_EQ|INE000A01011"
FORM = {
    "instrument_token", "transaction_type", "quantity", "product", "validity", "order_type", "price",
    "trigger_price", "disclosed_quantity", "is_amo", "slice", "tag",
}  # fmt: skip


@pytest.fixture
def upstox():
    """`orders` holds what the test environment got. `reads` and `refuse` can be changed by a test."""

    class Stand:
        orders, tokens, refuse = [], [], None
        reads = {
            "/v2/user/get-funds-and-margin": {"equity": {"available_margin": 15507.46}},
            "/v2/portfolio/long-term-holdings": [{"instrument_token": KEY, "quantity": 36}],
            "/v2/portfolio/short-term-positions": [],
        }
        candles = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _reply(self, code, content):
            content = json.dumps(content).encode()
            self.send_response(code)
            self.send_header("content-length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            path = unquote(urlsplit(self.path).path)
            if "/historical-candle/" in path:
                return self._reply(200, {"status": "success", "data": {"candles": stand.candles}})
            if path not in stand.reads:
                return self._reply(403, {"status": "error"})
            self._reply(200, {"status": "success", "data": stand.reads[path]})

        def _order(self):
            stand.tokens.append(self.headers["authorization"])
            url = urlsplit(self.path)
            size = int(self.headers.get("content-length") or 0)
            body = json.loads(self.rfile.read(size)) if size else parse_qs(url.query)
            stand.orders.append((self.command, url.path, body))
            if stand.refuse:
                error = {"errorCode": "UDAPI1", "message": "Invalid price"}
                return self._reply(stand.refuse, {"status": "error", "errors": [error]})
            data = {"order_ids": ["77"]} if url.path.endswith("place") else {"order_id": "77"}
            self._reply(200, {"status": "success", "data": data, "metadata": {"latency": 30}})

        do_POST = do_PUT = do_DELETE = _order

    stand = Stand()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_port}"
    stand.desk, stand.feed = TestDesk("test-token", address), Upstox("read-token", address)
    yield stand
    server.shutdown()
    server.server_close()


@pytest.fixture
def floor(demo, upstox):
    """The floor, with DEMO as if it were a real stock."""
    floor = Floor(demo)
    with psycopg.connect(db.database_url()) as owner:
        owner.execute(
            "UPDATE market.instruments SET is_synthetic = false, feed_key = %s WHERE symbol = 'DEMO'", (KEY,)
        )
    floor.feeds = {"IN_NSE": upstox.feed}
    floor.refresh_slow = lambda now: []
    floor.watch.test_desk = upstox.desk
    floor.rules_checked()
    return floor


def parts(floor):
    with db.connect() as connection:
        return practice.progress(connection, floor.config)["parts"]


def test_orders_can_only_go_to_the_test_environment():
    for address in ("https://api.upstox.com", "https://api-hft.upstox.com", "http://127.0.0.1.evil.example"):
        with pytest.raises(ValueError, match="only go to the broker's test environment"):
            TestDesk("token", address)
    code = "".join(p.read_text("utf-8") for p in (ROOT / "qtrader").rglob("*.py"))
    assert "api-hft" not in code  # the address of the real order desk is nowhere in the program
    assert re.findall(r"https://[\w.-]*sandbox[\w.-]*", code) == ["https://api-sandbox.upstox.com"]


def test_every_kind_of_order_is_tried(floor, upstox):
    found = practice.try_every_kind(upstox.desk, floor.now)
    assert [(kind, ok) for kind, ok, _ in found] == [(k, True) for k in practice.KINDS]
    assert [(m, p) for m, p, _ in upstox.orders] == [
        ("POST", "/v3/order/place"), ("POST", "/v3/order/place"), ("POST", "/v3/order/place"),
        ("PUT", "/v3/order/modify"), ("DELETE", "/v3/order/cancel"),
    ]  # fmt: skip
    buy, sell, stop = (body for _, _, body in upstox.orders[:3])
    assert set(buy) == set(stop) == FORM
    assert (buy["order_type"], buy["product"], buy["trigger_price"]) == ("LIMIT", "D", 0)
    assert stop["order_type"] == "SL" and stop["price"] < stop["trigger_price"] < sell["price"]
    assert set(upstox.tokens) == {"Bearer test-token"}
    assert parts(floor)[0]["done"]


def test_paper_orders_go_to_the_test_environment_once_and_trading_does_not_care(floor, upstox):
    floor.buy()
    floor.step()
    floor.step()
    assert floor.held() == 100
    floor.watch.study()
    floor.now += timedelta(minutes=6)
    floor.watch.study()
    [(_, _, sent)] = upstox.orders
    order = floor.orders()[0]
    assert (sent["tag"], sent["quantity"], sent["price"]) == (order["client_id"], 100, 1402.0)
    upstox.refuse = 400
    floor.step(price="1359")  # through the stop
    floor.step()
    assert floor.held() == 0
    floor.now += timedelta(minutes=6)
    floor.watch.study()
    assert any("Invalid price" in note for note in floor.watch.slow_notes)
    assert parts(floor)[0]["note"].startswith("1 of 2") and not parts(floor)[0]["done"]
    assert floor.watch.sentinel.reconcile() == []


def test_a_made_up_stock_is_not_sent(demo, upstox):
    floor = Floor(demo)
    floor.buy()
    floor.step()
    assert practice.copy_orders(upstox.desk, floor.now) == [] == upstox.orders
    with pytest.raises(LookupError, match="no real NSE"):
        practice.try_every_kind(upstox.desk, floor.now)


def test_an_expired_token_is_said_and_the_order_waits(floor, upstox):
    floor.buy()
    floor.step()
    upstox.refuse = 401
    assert "make a new one" in practice.copy_orders(upstox.desk, floor.now)[0]
    upstox.refuse = None
    assert practice.copy_orders(upstox.desk, floor.now) == []
    assert len(floor.rows("SELECT * FROM practice.orders")) == 1


def test_a_day_counts_only_with_prices_and_the_account(floor, upstox):
    floor.step()
    practice.count_minute(floor.now, 60)
    floor.watch.study()
    [day] = floor.rows("SELECT * FROM practice.days")
    assert (day["session_minutes"], day["account_read"], day["problem"]) == (375, True, None)
    assert day["good_minutes"] == 2 and day["account_read"]
    assert "15507" not in json.dumps(floor.rows("SELECT * FROM practice.days"), default=str)
    assert parts(floor)[1]["seen"] == "0 of 20"  # two minutes are not a day
    with psycopg.connect(db.database_url()) as owner:
        owner.execute("UPDATE practice.days SET good_minutes = session_minutes * 0.9 + 1")
        owner.execute(
            "INSERT INTO practice.days SELECT d::date, 370, 375, d::date <> '2026-12-02' "
            "FROM generate_series('2026-12-01'::timestamptz, '2026-12-21', '1 day') d"
        )
    assert (parts(floor)[1]["seen"], parts(floor)[1]["done"]) == ("21 of 20", True)
    before = floor.rows("SELECT good_minutes AS n FROM practice.days ORDER BY day DESC")[0]["n"]
    practice.count_minute(floor.now + timedelta(minutes=5), 60)  # the prices are old by then
    assert floor.rows("SELECT good_minutes AS n FROM practice.days ORDER BY day DESC")[0]["n"] == before


def test_an_account_that_cannot_be_read_is_reported(floor, upstox):
    del upstox.reads["/v2/portfolio/long-term-holdings"]
    floor.watch.study()
    assert "fixed internet address" in floor.watch.slow_notes[0]
    upstox.reads["/v2/portfolio/long-term-holdings"] = [{"no": 1}]
    with pytest.raises(FeedError, match="unknown form"):
        upstox.feed.check_account()


@pytest.mark.parametrize(
    "low, high, volume, verdict",
    [
        (1399, 1401, 90000, "true"),
        (1405, 1410, 90000, "outside"),
        (1399, 1401, 500, "too big"),
        (1399, 1401, 0, "no trades"),
    ],
)
def test_a_fill_is_compared_with_what_the_market_did(floor, upstox, low, high, volume, verdict):
    floor.buy()
    floor.step()
    floor.step()
    minute = MONDAY.replace(second=0).isoformat()
    upstox.candles = [[minute, 1400, high, low, 1400, volume, 0]]
    assert practice.check_fills(upstox.feed, floor.config, floor.now) == []
    assert floor.rows("SELECT * FROM practice.fills") == []  # the minute is not over yet
    floor.now += timedelta(minutes=5)
    practice.check_fills(upstox.feed, floor.config, floor.now)
    assert [r["verdict"] for r in floor.rows("SELECT * FROM practice.fills")] == [verdict]


def test_the_agents_program_cannot_write_the_results(demo):
    for table in ("orders", "days", "fills"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), db.connect() as connection:
            connection.execute(f"DELETE FROM practice.{table}")


def test_the_settings_ask_for_at_least_twenty_days():
    assert load_practice().trading_days >= 20 and load_practice().least_true_fills_pct == D(95)
    assert issubclass(Refusal, FeedError)
