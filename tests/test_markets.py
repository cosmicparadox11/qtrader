from datetime import UTC, date, datetime
from decimal import Decimal as D
from zoneinfo import ZoneInfo

import pytest

from qtrader.markets import MarketDataMissing, load_market, load_markets
from qtrader.markets.checks import Instrument, OrderRequest, check_order
from qtrader.markets.rulebook import Product, Session, Side

IST = ZoneInfo("Asia/Kolkata")
NY = ZoneInfo("America/New_York")
INDIA = load_market("IN_NSE")
US = load_market("US_EQ")


def ist(*parts):
    return datetime(*parts, tzinfo=IST)


def test_every_rulebook_loads_and_both_markets_are_on():
    assert {code: m.enabled for code, m in load_markets().items()} == {"IN_NSE": True, "US_EQ": True}


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (ist(2026, 12, 24, 9, 5), Session.PRE_OPEN),
        (ist(2026, 12, 24, 9, 10), Session.CLOSED),  # the gap between pre-open and open
        (ist(2026, 12, 24, 9, 15), Session.REGULAR),
        (ist(2026, 12, 24, 15, 29, 59), Session.REGULAR),
        (ist(2026, 12, 24, 15, 30), Session.CLOSING_AUCTION),
        (ist(2026, 12, 24, 15, 39), Session.CLOSED),  # the auction can end at random from 15:38
        (ist(2026, 12, 25, 11, 0), Session.CLOSED),  # Christmas
        (ist(2026, 12, 26, 11, 0), Session.CLOSED),  # Saturday
        (datetime(2026, 12, 24, 4, 0, tzinfo=UTC), Session.REGULAR),  # 09:30 in India
        (ist(2027, 10, 29, 18, 30), Session.CLOSED),  # Muhurat trading, hours not announced
    ],
)
def test_india_sessions(moment, expected):
    assert INDIA.session_at(moment) is expected


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (datetime(2026, 12, 24, 12, 59, tzinfo=NY), Session.REGULAR),
        (datetime(2026, 12, 24, 13, 0, tzinfo=NY), Session.CLOSED),  # early close
        (datetime(2027, 1, 15, 14, 30, tzinfo=UTC), Session.REGULAR),  # 09:30, winter time
        (datetime(2027, 7, 15, 13, 30, tzinfo=UTC), Session.REGULAR),  # 09:30, summer time
        (datetime(2027, 7, 15, 13, 29, tzinfo=UTC), Session.CLOSED),
        (datetime(2027, 7, 5, 11, 0, tzinfo=NY), Session.CLOSED),  # Independence Day, observed
    ],
)
def test_us_sessions(moment, expected):
    assert US.session_at(moment) is expected


def test_last_and_next_close_skip_holidays_and_weekends():
    monday_morning = ist(2026, 12, 28, 8, 0)
    assert INDIA.last_close(monday_morning) == ist(2026, 12, 24, 15, 30)
    assert INDIA.next_close(ist(2026, 12, 24, 15, 30)) == ist(2026, 12, 28, 15, 30)


def test_a_year_without_a_holiday_list_stops_the_desk():
    with pytest.raises(MarketDataMissing, match="2028"):
        INDIA.is_trading_day(date(2028, 1, 3))


def test_times_without_a_zone_are_refused():
    with pytest.raises(ValueError, match="time zone"):
        INDIA.session_at(datetime(2026, 12, 24, 10, 0))


@pytest.mark.parametrize(
    ("price", "tick"),
    [
        ("249.99", "0.01"), ("250", "0.05"), ("1000", "0.05"), ("1000.05", "0.10"), ("5000", "0.10"),
        ("5000.10", "0.50"), ("10000", "0.50"), ("20000", "1.00"), ("20001", "5.00"),
    ],
)  # fmt: skip
def test_nse_tick_sizes_match_the_circular(price, tick):
    assert INDIA.tick_for(D(price)) == D(tick)


def test_india_delivery_costs():
    """100 shares at 1,000 rupees, worked out by hand from the published rates."""
    buy = INDIA.cost(Side.BUY, Product.DELIVERY, D(1000), 100)
    assert (buy.brokerage, buy.transaction_tax, buy.exchange, buy.regulator, buy.stamp_duty) == (
        D("0.00"), D("100.00"), D("3.07"), D("0.10"), D("15.00"),
    )  # fmt: skip
    assert buy.service_tax == D("0.57")  # 18% of 3.07 + 0.10
    assert buy.total == D("118.74")
    sell = INDIA.cost(Side.SELL, Product.DELIVERY, D(1000), 100)
    assert sell.stamp_duty == 0
    assert sell.total == D("119.08")  # no stamp duty, but 15.34 depository fee


def test_india_intraday_costs_cap_brokerage_and_tax_only_the_sale():
    buy = INDIA.cost(Side.BUY, Product.INTRADAY, D(1000), 100)
    sell = INDIA.cost(Side.SELL, Product.INTRADAY, D(1000), 100)
    assert buy.brokerage == sell.brokerage == D("20.00")  # 0.03% would be 30
    assert (buy.transaction_tax, sell.transaction_tax) == (0, D("25.00"))


def test_unverified_costs_are_not_guessed():
    with pytest.raises(MarketDataMissing, match="charges"):
        US.cost(Side.BUY, Product.INTRADAY, D(100), 1)


STOCK = Instrument("RELIANCE", "INR", D("0.10"), "EQ", previous_close=D(1500), price_band_pct=D(10))
OPEN = ist(2026, 12, 24, 11, 0)


def order(**changes):
    base = dict(side=Side.BUY, product=Product.DELIVERY, order_type="limit", quantity=10, price=D("1500.10"))
    return OrderRequest(**(base | changes))


def test_a_good_order_passes():
    assert check_order(INDIA, STOCK, order(), OPEN) == []


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"price": D("1500.05")}, "tick"),
        ({"price": D("1650.10")}, "band"),
        ({"price": D("1349.90")}, "band"),
        ({"price": None}, "needs a price"),
        ({"order_type": "market", "price": None}, "market orders are not allowed"),
        ({"quantity": 0}, "quantity"),
        ({"side": Side.SELL}, "short sale"),
        ({"orders_this_second": 5}, "limit is 5"),
    ],
)
def test_each_broken_rule_is_named(changes, message):
    problems = check_order(INDIA, STOCK, order(**changes), OPEN)
    assert len(problems) == 1 and message in problems[0]


def test_selling_held_shares_and_intraday_shorts_are_allowed():
    assert check_order(INDIA, STOCK, order(side=Side.SELL, held_quantity=10), OPEN) == []
    assert check_order(INDIA, STOCK, order(side=Side.SELL, product=Product.INTRADAY), OPEN) == []


def test_holiday_wrong_currency_restricted_series_and_missing_band():
    [problem] = check_order(INDIA, STOCK, order(), ist(2026, 12, 25, 11, 0))
    assert "Christmas" in problem
    foreign = Instrument("AAPL", "USD", D("0.10"), "BE")
    problems = check_order(INDIA, foreign, order(), OPEN)
    for word in ("USD", "series BE", "band is missing"):
        assert any(word in p for p in problems)


def test_closing_auction_is_only_for_eligible_stocks():
    from dataclasses import replace

    auction = ist(2026, 12, 24, 15, 35)
    assert check_order(INDIA, STOCK, order(), auction) != []
    assert check_order(INDIA, replace(STOCK, in_closing_auction=True), order(), auction) == []


def test_orders_are_refused_while_a_market_is_off():
    apple = Instrument("AAPL", "USD", D("0.01"))
    off = US.model_copy(update={"enabled": False, "before_enabling": ["something"]})
    [problem] = check_order(off, apple, order(price=D("250.01")), datetime(2027, 1, 15, 11, 0, tzinfo=NY))
    assert "switched off" in problem


def test_missing_calendar_is_a_failure_not_a_crash():
    [problem] = check_order(INDIA, STOCK, order(), ist(2028, 1, 3, 11, 0))
    assert "no holiday list for 2028" in problem
