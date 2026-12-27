"""The money path: orders, fills, stops, crashes and the kill switch, on the real database."""

import subprocess
import sys
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path

import psycopg
import pytest
from floor import IST, MONDAY, Floor

from qtrader import db
from qtrader.markets import load_market
from qtrader.markets.rulebook import Product, Side
from qtrader.trading import tickets
from qtrader.trading.broker import BrokerDown
from qtrader.trading.overview import overview

CRORE = D(10_000_000)


@pytest.fixture
def floor(demo):
    return lambda **options: Floor(demo, **options)


def test_the_books_open_when_the_watch_first_runs(demo):
    def seen():
        with db.connect() as connection:
            return overview(connection, load_market("IN_NSE"), MONDAY)

    assert not seen()["books_open"]
    Floor(demo).step()
    assert seen()["books_open"] and seen()["equity"] == "10,000,000.00"


def test_buy_then_stop_with_nobody_there(floor):
    floor = floor()
    ticket = floor.buy()
    floor.step()
    assert floor.held() == 100 and floor.ticket(ticket)["status"] == "open"
    [bought] = floor.rows("SELECT * FROM trade.fills")
    assert bought["price"] == D("1400.80")  # the asking price of 1400.10, plus 0.05% slippage
    buying = floor.market.cost(Side.BUY, Product.DELIVERY, bought["price"], 100).total
    assert bought["charges"] == buying
    assert floor.cash() == CRORE - 140_080 - buying

    floor.step("1361")
    assert floor.held() == 100
    floor.step("1360")  # the stop, approved together with the entry
    assert floor.held() == 0 and floor.ticket(ticket)["status"] == "closed"
    [_, sale] = floor.orders()
    assert (sale["purpose"], sale["status"]) == ("stop", "filled")
    [result] = floor.rows("SELECT result FROM trade.positions")
    assert floor.cash() == CRORE + result["result"]
    assert floor.watch.sentinel.reconcile() == []


def test_target_and_time_limit(floor):
    floor = floor()
    floor.buy(sessions=2)
    floor.step()
    floor.step("1480.2", MONDAY + timedelta(hours=1))
    assert floor.held() == 0 and floor.orders()[-1]["purpose"] == "target"

    floor.price = D(1400)
    floor.buy(sessions=2)
    floor.step()
    floor.step(now=MONDAY + timedelta(days=1))
    assert floor.held() == 100
    floor.step(now=MONDAY + timedelta(days=2))
    assert floor.held() == 0 and floor.orders()[-1]["purpose"] == "time"


def test_a_stop_below_a_falling_market_is_lowered_until_it_sells(floor):
    floor = floor()
    floor.buy()
    floor.step()
    broker = floor.watch.broker
    real, broker.match = broker.match, lambda: None  # nobody buys at the first price
    floor.step("1359")
    assert floor.orders()[-1]["status"] == "open"
    first = floor.orders()[-1]["limit_price"]
    broker.match = real
    floor.step("1330")
    floor.step()
    assert floor.held() == 0
    assert floor.orders()[-1]["limit_price"] < first
    assert floor.watch.sentinel.reconcile() == []


def test_a_trade_outside_the_mandate_waits_for_the_person(floor):
    floor = floor(mandate={"max_order_value": "100000"})
    ticket = floor.buy()
    floor.step()
    assert floor.orders() == [] and "above 100,000.00" in floor.ticket(ticket)["problem"]
    with db.connect() as connection:
        tickets.approve_by_person(connection, floor.signer, floor.limits, floor.market, ticket, floor.now)
        floor.queue(connection, ticket, "1402")
    floor.step()
    assert floor.held() == 100 and floor.ticket(ticket)["approved_by"] == "person"

    floor.step("1360")  # selling at the stop needs no approval
    ticket = floor.buy(entry="1362", stop="1330")
    floor.step(now=MONDAY + timedelta(hours=6))
    assert floor.ticket(ticket)["status"] == "expired"


@pytest.mark.parametrize(
    "change",
    ["quantity = 200", "limit_price = 1401", "expires_at = expires_at + interval '1 day'", "side = side"],
)
def test_a_changed_order_is_refused(floor, change):
    floor = floor()
    floor.buy()
    with psycopg.connect(db.database_url()) as owner:
        owner.execute(f"UPDATE trade.orders SET {change}")
    floor.step()
    [order] = floor.orders()
    if change == "side = side":  # the control: nothing was really changed
        assert order["status"] == "filled"
    else:
        assert (order["status"], floor.held()) == ("refused", 0)
        assert "not the one that was approved" in order["problem"]


def test_a_changed_ticket_is_refused_so_a_stop_cannot_be_moved(floor):
    floor = floor()
    floor.buy()
    with psycopg.connect(db.database_url()) as owner:
        owner.execute("UPDATE trade.tickets SET stop = 1000")
    floor.step()
    assert "ticket is not the one" in floor.orders()[0]["problem"]


def test_exchange_rules_are_checked_again_when_sending(floor):
    floor = floor()
    floor.band = (D(1300), D(1401))
    floor.buy()
    floor.step()
    assert "outside today's band" in floor.orders()[0]["problem"]
    assert floor.rows("SELECT * FROM paper.orders") == []


def test_an_order_approved_before_the_open_goes_out_at_the_open(floor):
    floor = floor(now=MONDAY.replace(hour=8, minute=45))
    ticket = floor.buy()
    floor.step()
    assert floor.orders()[0]["status"] == "ready"
    floor.step(now=MONDAY.replace(hour=9, minute=14, second=59))
    assert floor.orders()[0]["status"] == "ready"
    floor.step(now=MONDAY.replace(hour=9, minute=15))
    assert floor.held() == 100 and floor.ticket(ticket)["status"] == "open"


def test_a_weekend_and_a_holiday_are_waited_out(floor):
    christmas_eve = MONDAY.replace(day=24, hour=20)
    floor = floor(now=christmas_eve)
    floor.buy()
    [order] = floor.orders()
    assert order["send_after"].astimezone(IST) == MONDAY.replace(hour=9, minute=15)
    for day in (25, 26, 27):
        floor.step(now=MONDAY.replace(day=day))
    assert floor.held() == 0
    floor.step(now=MONDAY.replace(hour=9, minute=16))
    assert floor.held() == 100


def test_the_approval_lapses_when_the_price_moves_or_time_passes(floor):
    floor = floor()
    first = floor.buy()
    floor.step("1392")
    assert "the price moved 0.57%" in floor.ticket(first)["problem"]

    floor.price, floor.fresh = D(1400), False
    second = floor.buy()
    floor.step(now=MONDAY + timedelta(minutes=14))
    assert floor.orders()[-1]["status"] == "ready"  # no fresh price, so it waits
    floor.fresh = True
    floor.step(now=MONDAY + timedelta(minutes=16))
    assert floor.ticket(second)["status"] == "expired"


def test_an_unfilled_order_is_cancelled_when_its_approval_ends(floor):
    floor = floor()
    ticket = floor.buy(limit="1395")
    floor.step()
    assert floor.orders()[0]["status"] == "open"
    floor.step(now=MONDAY + timedelta(minutes=15))
    assert floor.ticket(ticket)["status"] == "cancelled"
    floor.step("1390")
    assert floor.held() == 0


def test_slices_add_up_and_go_out_in_turn(floor):
    floor = floor()
    floor.buy(quantity=100, slices=3)
    assert [o["quantity"] for o in floor.orders()] == [34, 33, 33]
    floor.step()
    assert floor.held() == 34
    floor.step("1359", MONDAY + timedelta(minutes=1))  # the stop cancels what was still to be bought
    assert floor.held() == 0
    assert [o["status"] for o in floor.orders()] == ["filled", "cancelled", "cancelled", "filled"]


# --- crashes and silence --------------------------------------------------


@pytest.mark.parametrize("arrived", [True, False])
def test_a_silent_broker_never_gets_the_order_twice(floor, arrived):
    floor = floor()
    floor.buy()
    broker = floor.watch.broker
    submit, calls = broker.submit, []

    def silent(*order):
        calls.append(order)
        if arrived:
            submit(*order)
        raise BrokerDown("no answer")

    broker.submit = silent
    floor.step()
    broker.submit = submit
    assert floor.orders()[0]["status"] == "sending" and len(calls) == 1
    floor.step()
    assert floor.held() == 100
    assert len(floor.rows("SELECT * FROM paper.orders")) == 1
    assert floor.watch.sentinel.reconcile() == []


CRASH = """
import os, sys
from pathlib import Path
sys.path.insert(0, {tests!r})
from floor import Floor
floor = Floor(Path({root!r}))
floor.buy()
orders, broker = floor.watch.orders, floor.watch.broker
submit, book = broker.submit, orders._book_fills
moment = {moment!r}
if moment == "before the broker":
    broker.submit = lambda *order: os._exit(9)
elif moment == "after the broker":
    broker.submit = lambda *order: (submit(*order), os._exit(9))
elif moment == "while booking the fill":
    def die(connection, order, fills):
        book(connection, order, fills)
        if fills:
            os._exit(9)
    orders._book_fills = die
floor.step()
os._exit(0)
"""


@pytest.mark.parametrize("moment", ["before the broker", "after the broker", "while booking the fill"])
def test_a_program_killed_mid_order_loses_nothing(floor, demo, moment):
    code = CRASH.format(tests=str(Path(__file__).parent), root=str(demo), moment=moment)
    dead = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=50)
    assert dead.returncode == 9, dead.stderr[-2000:]
    floor = floor()
    floor.step()
    floor.step()
    assert floor.held() == 100
    assert len(floor.rows("SELECT * FROM paper.orders")) == 1
    assert len(floor.rows("SELECT * FROM trade.fills")) == 1
    assert floor.watch.sentinel.reconcile() == []


# --- halts ----------------------------------------------------------------


def test_the_kill_switch(floor, demo):
    floor = floor()
    floor.buy()
    floor.step()
    (demo / "HALT").touch()
    floor.step("1350")
    assert floor.held() == 100 and any("HALT is on" in note for note in floor.watch.notes)
    floor.rows("UPDATE trade.tickets SET close_requested = true RETURNING id")  # the person's own sale
    floor.step()
    assert floor.held() == 0 and floor.orders()[-1]["purpose"] == "person"

    ticket = floor.buy(entry="1352", stop="1330")
    floor.step()
    assert floor.ticket(ticket)["status"] == "cancelled"


def test_a_bad_day_halts_new_trades_but_not_the_stop(floor):
    floor = floor(risk={"daily_loss_halt_pct": "0.03"})
    floor.buy()
    floor.step()
    floor.step("1365", MONDAY + timedelta(minutes=2))
    [halt] = floor.rows("SELECT * FROM risk.halts")
    assert halt["kind"] == "daily_loss" and halt["ends_at"].astimezone(IST) == MONDAY.replace(day=29, hour=0)
    floor.step("1360")
    assert floor.held() == 0
    ticket = floor.buy(entry="1362", stop="1330")
    floor.step()
    assert "new trades are halted: down" in floor.ticket(ticket)["problem"]
    floor.now += timedelta(days=1)
    floor.buy(entry="1362", stop="1330")
    floor.step()
    assert floor.held() == 100


def test_a_long_fall_halts_until_a_person_ends_it(floor):
    floor = floor(risk={"drawdown_halt_pct": "0.03"})
    floor.buy()
    floor.step()
    floor.step("1365", MONDAY + timedelta(minutes=2))
    floor.step("1365", MONDAY + timedelta(days=3))
    [halt] = floor.rows("SELECT * FROM risk.halts")
    assert (halt["kind"], halt["ends_at"]) == ("drawdown", None)


def test_books_that_differ_halt_new_trades(floor):
    floor = floor()
    floor.buy()
    floor.step()
    with psycopg.connect(db.database_url()) as owner:
        owner.execute("UPDATE paper.fills SET quantity = 90")
    [shares, cash] = floor.watch.sentinel.reconcile()
    assert shares == "DEMO: our books hold 100, the broker holds 90" and cash.startswith("cash:")
    assert floor.rows("SELECT kind FROM risk.halts") == [{"kind": "mismatch"}]


def test_a_held_stock_without_a_fresh_price_is_reported(floor):
    floor = floor()
    floor.buy()
    floor.step()
    floor.fresh = False
    floor.step(now=MONDAY + timedelta(minutes=2))
    assert floor.watch.notes == ["no fresh price, so not guarded: DEMO"]


# --- who can do what ------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "UPDATE trade.orders SET status = 'open'",
        "UPDATE trade.tickets SET quantity = 1",
        "INSERT INTO trade.cash (at, kind, amount) VALUES (now(), 'start', 1)",
        "DELETE FROM trade.orders",
        "INSERT INTO risk.halts (kind, reason, began_at) VALUES ('drawdown', 'x', now())",
        "UPDATE market.quotes SET last = 1",
        "SELECT * FROM paper.orders",
    ],
)
def test_the_agents_side_cannot_send_orders_or_touch_the_books(url, query):
    with pytest.raises(psycopg.errors.InsufficientPrivilege), db.connect() as connection:
        connection.execute(query)


def test_only_one_watch_can_run(url):
    with db.only_one("watch") as first, db.only_one("watch") as second:
        assert (first, second) == (True, False)
