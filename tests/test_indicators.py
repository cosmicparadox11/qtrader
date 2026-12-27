import csv
from datetime import UTC, date, datetime, timedelta

import pytest
from conftest import NOW

from qtrader import db
from qtrader.markets import load_market
from qtrader.tools import bars as price_history
from qtrader.tools.indicators import Bar, atr, compute, rsi, sma, swing_levels, volatility

INDIA = load_market("IN_NSE")


def series(closes, spread=1.0):
    start = datetime(2026, 1, 1, 10, tzinfo=UTC)
    return [
        Bar((start + timedelta(i)).date(), start + timedelta(i), c, c + spread, c - spread, c, 1000)
        for i, c in enumerate(closes)
    ]


def test_moving_average_by_hand():
    assert sma([1, 2, 3, 4, 5], 5) == 3
    assert sma([1, 2, 3], 5) is None


def test_rsi_matches_wilders_published_example():
    """The 14-day worked example from StockCharts' RSI page: 70.46 on day 15, then 66.25 (rounded inputs)."""
    closes = [
        44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42,
        45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28, 46.00,
    ]  # fmt: skip
    assert rsi(closes[:15]) == pytest.approx(70.46, abs=0.1)
    assert rsi(closes) == pytest.approx(66.25, abs=0.1)


def test_rsi_extremes():
    assert rsi(list(range(1, 40))) == 100
    assert rsi(list(range(40, 1, -1))) == 0
    assert rsi([5.0] * 40) == 50


def test_atr_counts_gaps():
    assert atr(series([100.0] * 30)) == pytest.approx(2)
    gap = series([100.0] * 15 + [110.0])
    assert atr(gap) == pytest.approx((2 * 13 + 11) / 14)  # 111 high against a 100 close


def test_volatility_of_a_steady_trend_is_zero():
    assert volatility([100 * 1.01**i for i in range(30)]) == pytest.approx(0, abs=1e-6)


def test_missing_history_leaves_indicators_out():
    values = compute(series([100.0 + i for i in range(60)]))
    assert "sma_50" in values and "sma_200" not in values and "high_52w" not in values
    with pytest.raises(ValueError, match="at least 30"):
        compute(series([100.0] * 29))


def test_swing_levels_find_the_turning_points():
    closes = [100 + min(i % 20, 20 - i % 20) for i in range(60)]
    assert swing_levels(series(closes)) == [99, 111]


def write(path, rows):
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, rows[0])
        writer.writeheader()
        writer.writerows(rows)
    return path


def load(path, symbol="TEST", now=NOW):
    with db.connect() as connection:
        return price_history.import_csv(connection, INDIA, symbol, symbol, path, "test", now, "EQ")


def history(symbol, until=NOW):
    with db.connect() as connection:
        instrument = price_history.find_instrument(connection, "IN_NSE", symbol)
        return instrument, price_history.load_bars(connection, instrument["id"], until)


def test_import_stores_rupee_prices_and_the_right_tick(read_only_demo):
    instrument, bars = history("DEMO")
    assert (instrument["currency"], instrument["series"], instrument["is_synthetic"]) == ("INR", "EQ", True)
    november = [b.close for b in bars if b.day < date(2026, 12, 1)][-1]
    assert instrument["tick_size"] == INDIA.tick_for(price_history.Decimal(str(november)))
    assert len(bars) == 300 and bars[-1].closed_at == INDIA.close_of(NOW.date())


def test_history_never_includes_the_future(read_only_demo):
    _, bars = history("DEMO", NOW - timedelta(days=1))
    assert bars[-1].day == date(2026, 12, 23)
    _, bars = history("DEMO", NOW.replace(hour=15, minute=29))  # today has not closed yet
    assert bars[-1].day == date(2026, 12, 23)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"close": "abc"}, "line 3 cannot be read"),
        ({"date": "2026-12-28"}, "has not closed yet"),
        ({"date": "2026-12-22"}, "same date twice"),
    ],
)
def test_one_bad_row_rejects_the_file(url, tmp_path, change, message):
    good = dict(date="2026-12-22", open=100, high=102, low=99, close=101, volume=10)
    path = write(tmp_path / "bad.csv", [good, good | {"date": "2026-12-23"} | change])
    with pytest.raises(price_history.DataProblem, match=message):
        load(path)
    with pytest.raises(price_history.DataProblem, match="not in the IN_NSE instrument list"):
        history("TEST")


def test_old_prices_and_unadjusted_splits_are_refused(read_only_demo):
    _, bars = history("DEMO")
    price_history.check_history(INDIA, "DEMO", bars, NOW)
    with pytest.raises(price_history.DataProblem, match="last closed on 29 Dec 2026"):
        price_history.check_history(INDIA, "DEMO", bars, NOW + timedelta(days=5))
    split = bars[:-1] + [Bar(**(vars(bars[-1]) | {"close": bars[-1].close / 2}))]
    with pytest.raises(price_history.DataProblem, match="split or bonus"):
        price_history.check_history(INDIA, "DEMO", split, NOW)


def test_an_import_is_in_the_audit_trail(read_only_demo):
    with db.connect() as connection:
        events = connection.execute("SELECT actor, kind, payload FROM audit.events").fetchall()
    assert [(e["actor"], e["kind"]) for e in events] == [("operator", "bars.imported")] * 3
    assert events[0]["payload"] == {"market": "IN_NSE", "symbol": "DEMO", "source": "made up", "bars": 300}
