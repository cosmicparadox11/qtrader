"""The desk's own limits. No database and no clock: `assess` depends only on what it is given."""

from datetime import date
from decimal import Decimal as D

import pytest

from qtrader.markets import load_market
from qtrader.risk.engine import Book, Proposal, RiskInput, Stock, assess
from qtrader.risk.settings import Mandate, load_limits, load_mandate


def case(proposal=None, stock=None, book=None, limits=None):
    crore = D(10_000_000)
    return RiskInput(
        limits=load_limits().model_copy(update=limits or {}),
        costs=load_market("IN_NSE").costs,
        proposal=Proposal(
            **dict(quantity=500, entry=D(1400), stop=D(1330), target=D(1540), sessions=10) | (proposal or {})
        ),
        stock=Stock(
            **dict(
                symbol="X", sector="Steel", tick_size=D("0.1"), lot_size=1, average_daily_value=D(10**10),
                price=D(1400), currency="INR", rate=D(1), conversion_pct=D(0),
            )
            | (stock or {})
        ),
        book=Book(
            **dict(
                currency="INR", equity=crore, cash_free=crore, invested=D(0), by_sector={},
                live_symbols=[], orders_today=0, halts=[],
            )
            | (book or {})
        ),
    )  # fmt: skip


def test_a_sound_trade_passes_and_its_numbers_are_right():
    verdict = assess(case())
    assert verdict.problems == []
    assert verdict.value == 700_000 and verdict.position_pct == 7
    assert verdict.loss_at_stop == 500 * 70 + verdict.charges
    assert D(1500) < verdict.charges < D(1600)  # about 0.12% to buy and 0.10% to sell


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"proposal": {"quantity": 800, "stop": D(1330)}}, "lose"),
        ({"proposal": {"quantity": 720, "stop": D(1390)}}, "it is worth 1,008,000.00, and the limit"),
        ({"book": {"invested": D(9_500_000)}}, "all trades would total"),
        ({"book": {"by_sector": {"Steel": D(2_000_000)}}}, "trades in Steel would total"),
        ({"book": {"cash_free": D(700_000)}}, "is free"),
        ({"stock": {"average_daily_value": D(10**7)}}, "too much of the stock's daily trading"),
        ({"stock": {"price": D(1380)}}, "from the price of 1380"),
        ({"stock": {"sector": None}}, "sector of X is not known"),
        ({"stock": {"tick_size": None}}, "price step of X is not known"),
        ({"stock": {"lot_size": 3}}, "multiple of 3"),
        ({"proposal": {"entry": D("1400.05")}}, "entry 1400.05 is not on the 0.1 price step"),
        ({"proposal": {"stop": D(1400)}}, "stop must be below"),
        ({"proposal": {"target": D(1399)}}, "target above"),
        # what a real local model proposed: 6 rupees to gain, 38 to lose
        (
            {
                "proposal": dict(quantity=327, entry=D(1053), stop=D("1014.5"), target=D("1059.1")),
                "stock": {"price": D("1052.84")},
            },
            "the gain must be at least 1 times the loss",
        ),
        ({"proposal": {"stop": D(1330), "target": D(1470)}}, "the gain must be"),  # level only before charges
        ({"proposal": {"quantity": 0}}, "not a positive multiple"),
        ({"proposal": {"sessions": 21}}, "1 to 20 sessions"),
        ({"book": {"orders_today": 20}}, "orders are used up"),
        ({"book": {"live_symbols": ["X"]}}, "already has a live trade in X"),
        ({"book": {"halts": ["new trades are halted: down 2%"]}}, "halted"),
    ],
)
def test_each_limit_is_enforced(changes, expected):
    problems = assess(case(**changes)).problems
    assert any(expected in problem for problem in problems), problems


@pytest.mark.parametrize("stop", [D(1200), D(1330), D(1390), D("1399.9")])
@pytest.mark.parametrize("cash", [D(50_000), D(400_000), D(10_000_000)])
def test_most_shares_is_exactly_the_edge(stop, cash):
    def problems(quantity):
        return assess(
            case({"stop": stop, "target": D(1700), "quantity": quantity}, book={"cash_free": cash})
        ).problems

    most = assess(case({"stop": stop, "target": D(1700)}, book={"cash_free": cash})).most_shares
    assert most > 0 and problems(most) == [] and problems(most + 1) != []


def test_a_stored_decision_can_be_recomputed():
    data = case({"quantity": 900})
    again = RiskInput.model_validate_json(data.model_dump_json())
    assert assess(again) == assess(data)


def test_the_mandate():
    mandate = load_mandate()
    ask = dict(market="IN_NSE", symbol="X", value=D(500_000), invested=D(0), trades_today=0)
    ask |= {"today": date(2026, 12, 28)}
    assert mandate.outside(**ask) == []
    for change, reason in [
        ({"today": date(2027, 1, 24)}, "ended on"),
        ({"market": "US_EQ"}, "US_EQ is not in"),
        ({"value": D(1_000_001)}, "above 1,000,000.00"),
        ({"invested": D(9_600_000)}, "money invested"),
        ({"trades_today": 5}, "5 trades are used up"),
    ]:
        assert reason in " ".join(mandate.outside(**ask | change))
    narrow = mandate.model_copy(update={"symbols": ["Y"], "ask_me_first": True})
    assert len(narrow.outside(**ask)) == 2


def test_live_trading_cannot_be_switched_on():
    with pytest.raises(ValueError, match="paper"):
        Mandate.model_validate(load_mandate().model_dump() | {"mode": "live"})
