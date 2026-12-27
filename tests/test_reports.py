"""Each agent's answer is checked against what it was shown, and a wrong one never gets through."""

import pytest
from conftest import NOW
from fake_desk import GOOD, answer
from pydantic import ValidationError

from qtrader.harness.reports import VIEWS, build_report, view_schema

HEAD = dict(task_id="T-2026-0001", market="IN_NSE", symbol="DEMOUP", currency="INR", as_of=NOW)
RISK = {
    "limits": dict(
        starting_cash="10000000", loss_at_stop_pct="0.5", gain_per_loss="1", position_pct="10",
        exposure_pct="100", sector_pct="25",
        daily_loss_halt_pct="2", drawdown_halt_pct="8", limit_distance_pct="1", share_of_daily_value_pct="1",
        max_orders_per_day=20, max_sessions=20, quote_age_seconds=60, approval_minutes=15,
        approval_move_pct="0.5", paper_slippage_pct="0.05",
    ),
}  # fmt: skip
FIGURES = [
    {"name": "P/E", "period": "latest", "value": "24.6"},
    {"name": "Sales", "period": "Sep 2026", "value": "412.5"},
    {"name": "Sales", "period": "Jun 2026", "value": "388.2"},
]
FACTS = {
    "ceo": {
        "candidates": [{"symbol": "DEMO"}, {"symbol": "DEMOUP", "close": 1000.4}],
        "picks_allowed": 1,
    },
    "fundamentals": {"figures": FIGURES},
    "news": {"items": [{"id": 1, "title": "Profit up 14.2%"}, {"id": 2, "title": "x"}]},
    "research-head": {"reports": {"technicals": {"rsi": 61.25}, "news": {}}},
    "cro": {"proposal": {"quantity": 500}, "quantity": 500, "lot_size": 1, "loss": "21850.10"},
    "execution-trader": {
        "entry": "1004.0", "price": "1000.4", "price_step": "0.1", "limit_distance_pct": "1",
    },
    "trade-reviewer": {
        "trades": [
            {"symbol": "DEMO", "gain_pct": -1.25, "changed": [{"id": "c1", "what": "x"}], "news": []},
            {"symbol": "DEMOUP", "gain_pct": 3.4, "changed": [{"id": "c1", "what": "x"}],
             "news": [{"id": "n1"}]},
        ]
    },
}  # fmt: skip


def looked(symbol, decision="sell", **changes):
    given = dict(rests_on=["c1"], why="The reason for buying it is gone.", wrong_if="It rises again.")
    return dict(symbol=symbol, decision=decision) | given | changes


def problems(role, **changes):
    view = VIEWS[role].model_validate(answer(role, FACTS[role], **changes))
    return build_report(role, HEAD, FACTS[role], view).problems()


@pytest.mark.parametrize("role", FACTS)
def test_a_good_answer_passes(role):
    assert problems(role) == []


def test_a_decision_can_be_left_to_a_person():
    assert problems("research-head", status="needs_decision", decision="stop") == []


FIGURE = {"name": "P/E", "period": "latest", "value": "24.6", "meaning": "x"}


@pytest.mark.parametrize(
    ("role", "changes", "message"),
    [
        ("ceo", {"picks": [{"symbol": "TCS", "why": "x"}]}, "TCS is not a candidate"),
        ("ceo", {"picks": [{"symbol": s, "why": "x"} for s in ("DEMO", "DEMOUP")]}, "pick at most 1"),
        ("ceo", {"reason": "It closed at 1000.9."}, "quotes 1000.9"),
        ("ceo", {"confidence": 1.2}, "not between 0 and 1"),
        ("fundamentals", {"figures": [FIGURE] * 3}, "at least 3 different figures"),
        ("fundamentals", {"figures": [FIGURE | {"value": "12.1"}]}, "is 24.6, not 12.1"),
        ("fundamentals", {"figures": [FIGURE | {"period": "Sep 2027"}]}, "no figure named P/E for Sep 2027"),
        ("fundamentals", {"red_flags": ["Debt is 4.75 times equity"]}, "quotes 4.75"),
        ("news", {"items": [{"id": 9, "effect": "positive", "why": "x"}]}, "there is no item 9"),
        ("news", {"items": []}, "positive stance needs at least one item"),
        ("news", {"summary": "Profit rose 15.2%."}, "quotes 15.2"),
        ("research-head", {"weighed": []}, "weigh each of these reports once: news, technicals"),
        ("research-head", {"confidence": 0.5}, "go needs a confidence above 0.5"),
        ("research-head", {"status": "needs_decision"}, "the decision is stop. If not, the status is ready"),
        ("cro", {"status": "needs_decision"}, "the decision is veto. If not, the status is ready"),
        ("cro", {"quantity": 600}, "approve does not fit a quantity of 600"),
        ("cro", {"decision": "shrink", "quantity": 500}, "shrink does not fit"),
        ("cro", {"decision": "shrink", "quantity": 501}, "shrink does not fit"),
        ("cro", {"decision": "veto", "quantity": 500}, "veto does not fit"),
        ("trade-reviewer", {"reviews": [looked("DEMO")]}, "DEMOUP"),
        ("trade-reviewer", {"reviews": [looked("DEMO"), looked("DEMO"), looked("DEMOUP")]}, "DEMO"),
        ("trade-reviewer", {"reviews": [looked("INFY")]}, "INFY"),
        ("trade-reviewer", {"reviews": [looked("DEMO", rests_on=[])]}, "must rest on something that changed"),
        (
            "trade-reviewer",
            {"reviews": [looked("DEMO", rests_on=["n1"])]},
            "n1 is not a change or a news item",
        ),
        ("trade-reviewer", {"reviews": [looked("DEMO", why="It is up 3.40 percent.")]}, "quotes 3.40"),
        ("trade-reviewer", {"reviews": [looked("DEMO", why="Bad.")]}, "say why for DEMO"),
        ("trade-reviewer", {"summary": "Both lost 9.99 percent."}, "quotes 9.99"),
        ("execution-trader", {"limit_price": 1004.1}, "above the approved entry of 1004.0"),
        ("execution-trader", {"limit_price": 1000.05}, "not on the 0.1 price step"),
        ("execution-trader", {"limit_price": 980.0}, "more than 1% from 1000.4"),
        ("execution-trader", {"slices": 4}, "use 1 to 3 slices"),
        ("execution-trader", {"slices": 3, "minutes_between": 6}, "within 10 minutes"),
    ],
)
def test_a_wrong_answer_is_named(role, changes, message):
    assert any(message in problem for problem in problems(role, **changes)), problems(role, **changes)


@pytest.mark.parametrize("extra", [{"decision": "buy more"}, {"stop": "1380.00"}, {"quantity": 5}])
def test_a_second_look_can_only_say_keep_or_sell(extra):
    with pytest.raises(ValidationError):
        problems("trade-reviewer", reviews=[looked("DEMO") | extra, looked("DEMOUP")])


def test_figures_from_the_page_may_be_quoted():
    assert problems("news", summary="Profit rose 14.2%.") == []
    assert problems("cro", reason="The loss at the stop is 21,850.10.") == []


def test_every_agent_has_a_form_that_ends_with_its_confidence():
    assert set(VIEWS) == set(GOOD)
    for role in VIEWS:
        schema = view_schema(role)
        assert list(schema["properties"])[-2:] == ["confidence", "open_questions"]
        assert set(schema["required"]) == set(schema["properties"])
