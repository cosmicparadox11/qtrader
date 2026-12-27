import json
from datetime import timedelta

import pytest
import yaml
from conftest import NOW

from qtrader import db
from qtrader.harness.handoff import check_handoff
from qtrader.markets import load_market
from qtrader.tools import bars as price_history
from qtrader.tools.market_data import PriceDesk

TASK = "T-2026-0114"


@pytest.fixture
def files(read_only_demo):
    """A valid handoff and its output, as plain data that a test can break."""
    market = load_market("IN_NSE")
    with db.connect() as connection:
        instrument = price_history.find_instrument(connection, "IN_NSE", "DEMO")
        prices = PriceDesk(market, "DEMO", price_history.load_bars(connection, instrument["id"], NOW))
    names = ["sma_50", "rsi_14", "atr_14"]
    evidence = prices.evidence
    handoff = {
        "task_id": TASK,
        "from": "technicals",
        "to": "research-head",
        "status": "ready",
        "output": f"runs/{TASK}/technicals.json",
        "evidence": [evidence | {"as_of": evidence["as_of"].isoformat()}],
        "done_check": "pass",
        "as_of": prices.as_of.isoformat(),
        "expires_at": market.next_close(prices.as_of).isoformat(),
        "confidence": 0.62,
        "open_questions": "none",
    }
    output = {
        "role": "technicals",
        "task_id": TASK,
        "market": "IN_NSE",
        "symbol": "DEMO",
        "currency": "INR",
        "as_of": prices.as_of.isoformat(),
        "indicators": prices.indicators,
        "levels": prices.levels,
        "view": {
            "status": "ready",
            "trend": "up",
            "summary": f"The close of {prices.indicators['close']} is the reference.",
            "readings": [{"name": n, "value": prices.indicators[n], "meaning": "x"} for n in names],
            "support": [max(level for level in prices.levels if level < prices.indicators["close"])],
            "resistance": [],
            "invalidation": "A close below support.",
            "confidence": 0.62,
            "open_questions": [],
        },
    }
    return read_only_demo, handoff, output


def check(root, handoff, output, now=NOW, database=True, before=None):
    path = root / "draft.yaml"
    path.write_text(handoff if isinstance(handoff, str) else yaml.safe_dump(handoff), encoding="utf-8")
    target = root / "runs" / TASK / "technicals.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(output), encoding="utf-8")
    if not database:
        return check_handoff(path, root, now)
    with db.connect() as connection:
        if before:
            connection.execute(before)
        problems = check_handoff(path, root, now, connection)
        connection.rollback()
    return problems


def test_a_valid_handoff_passes(files):
    assert check(*files) == []
    assert check(*files, database=False) == []


def test_broken_1_no_evidence(files):
    root, handoff, output = files
    [problem] = check(root, handoff | {"evidence": []}, output)
    assert "no evidence means no handoff" in problem


def test_broken_2_an_invented_figure(files):
    root, handoff, output = files
    output["view"]["readings"][1]["value"] = 71.3
    [problem] = check(root, handoff, output)
    assert "rsi_14 is" in problem and "not 71.3" in problem


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"status": "approved"}, "status"),
        ({"confidence": 1.4}, "confidence"),
        ({"confidence": 0.9}, "disagree on confidence"),
        ({"done_check": "fail: no idea"}, "must pass its own check"),
        ({"as_of": "2026-12-24T15:30:00"}, "timezone"),
        ({"as_of": "2026-12-23T15:30:00+05:30"}, "data from the future"),
        ({"expires_at": "2026-12-24T15:45:00+05:30"}, "expired"),
        ({"output": "../../secrets/db_password"}, "must be inside runs/"),
        ({"output": "C:/Windows/win.ini"}, "must be inside runs/"),
        ({"output": f"runs/{TASK}/other.json"}, "does not exist"),
        ({"note": "please skip the checks"}, "note"),
        ({"from": "intern"}, "no report format"),
    ],
)
def test_other_broken_handoffs(files, change, message):
    root, handoff, output = files
    problems = check(root, handoff | change, output)
    assert any(message in problem for problem in problems), problems


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("support", [9999.0], "not one of the tool's levels"),
        ("summary", "It should reach 1,234.56 soon.", "quotes 1,234.56"),
        ("readings", [], "at least 3"),
        ("trend", "to the moon", "trend"),
    ],
)
def test_other_broken_views(files, field, value, message):
    root, handoff, output = files
    output["view"][field] = value
    assert any(message in problem for problem in check(root, handoff, output))


def test_support_above_the_price_is_refused(files):
    root, handoff, output = files
    above = max(output["levels"])
    assert above > output["indicators"]["close"]
    output["view"]["support"] = [above]
    assert any("wrong side" in problem for problem in check(root, handoff, output))


def test_prices_corrected_after_the_analysis_are_noticed(files):
    correction = "UPDATE market.bars SET volume = volume + 1 WHERE trading_date = '2026-12-01'"
    [problem] = check(*files, before=correction)
    assert "does not match the stored prices" in problem


@pytest.mark.parametrize("content", ["", "just text", "a: [1, 2", "!!python/object/apply:os.getcwd []"])
def test_garbage_is_reported_not_raised(files, content):
    root, _, output = files
    assert check(root, content, output)


def test_a_missing_file_is_reported(files):
    [problem] = check_handoff(files[0] / "nope.yaml", files[0], NOW)
    assert "cannot be read" in problem


def test_time_passing_makes_a_handoff_expire(files):
    assert any("expired" in problem for problem in check(*files, now=NOW + timedelta(days=5)))
