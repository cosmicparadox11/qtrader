"""Phase 6: a model must be honest, better than its baseline and proven live before the desk may read it."""

from datetime import date, datetime, timedelta
from decimal import Decimal

import numpy as np
import psycopg
import pytest
from conftest import NOW
from fake_desk import answer
from psycopg.types.json import Jsonb
from test_cycle import Office

from qtrader import db
from qtrader.forecast import exam, features, kinds, questions, registry
from qtrader.forecast.study import Studies
from qtrader.harness.desk import Desk, Refused
from qtrader.markets import load_market
from qtrader.paths import CONFIG
from qtrader.tools.bars import store_bars

LIMITS = registry.load_limits(CONFIG).checks
SOME = ["return_5", "return_20", "strength", "move_22", "volume"]


def made(seed, days=1500, calm=False, drift=0.0003):
    """Prices whose direction is pure chance. Their daily moves come in waves, as real ones do."""
    rng, level, rows, price = np.random.default_rng(seed), np.log(2e-4), [], 1000.0
    for _ in range(days):
        if not calm:
            level = 0.03 * np.log(2e-4) + 0.97 * level + 0.22 * rng.normal()
        size = np.exp(level / 2)
        opened = price * np.exp(0.1 * size * rng.normal())
        price *= np.exp(drift + size * rng.normal())
        high = max(opened, price) * np.exp(abs(rng.normal()) * size / 2)
        low = min(opened, price) * np.exp(-abs(rng.normal()) * size / 2)
        rows.append((opened, high, low, price, 1e6 * np.exp(0.3 * rng.normal())))
    return np.array(rows)


def stocks(count=4, **how):
    days = np.arange(735000, 735000 + how.get("days", 1500))
    return [features.Stock(f"S{i}", days, *made(i, **how).T) for i in range(count)]


def sit(kind, question, names=(), prices=None, attempts=0):
    data = questions.build(questions.QUESTIONS[question], prices or stocks(), list(names), 0.0025)
    return exam.examine(kind, data, list(names), LIMITS, [], attempts)


def failed(result):
    return {c["check"] for c in result["checks"] if not c["passed"]}


# --- the exam ----------------------------------------------------------------


def test_no_feature_the_desk_offers_sees_the_future():
    assert features.looks_ahead(stocks(2), list(features.CATALOGUE)) == []


@pytest.mark.parametrize(
    "leak",
    [
        lambda s: np.append(np.log(s.close[1:] / s.close[:-1]), np.nan),  # tomorrow's return
        lambda s: (s.close - s.close.mean()) / s.close.std(),  # an average over days still to come
        lambda s: np.append(s.high[1:], s.high[-1]) / s.close,  # tomorrow's high
    ],
)
def test_a_deliberately_leaky_model_is_caught(monkeypatch, leak):
    monkeypatch.setitem(features.CATALOGUE, "leak", ("a leak", leak))
    result = sit("lightgbm", "up_5", ["return_5", "leak"])
    assert "no feature sees the future" in failed(result) and not result["passed"]


def test_a_leak_in_the_data_itself_is_too_good_to_be_true(monkeypatch):
    """Cutting the history short cannot find this one: the outcome was already written into the past."""
    prices = stocks()
    for s in prices:
        ahead = np.append(s.close[5:] / s.close[:-5], np.ones(5))
        s.volume[:] = 1e6 * ahead**20  # someone stored the future under a harmless name
    monkeypatch.setitem(features.CATALOGUE, "tip", ("volume", lambda s: np.log(s.volume)))
    result = sit("logistic", "up_5", ["tip"], prices)
    assert result["numbers"]["auc"] > 0.9
    assert failed(result) >= {"not too good to be true"}


def test_luck_does_not_pass_as_skill():
    for kind in ("logistic", "lightgbm"):
        for question in ("up_5", "target_first"):
            assert not sit(kind, question, SOME)["passed"], (kind, question)


def test_a_real_edge_in_how_much_prices_move_passes():
    result = sit("log_har", "move_5")
    assert result["passed"], failed(result)
    assert result["skill_pct"] > 5


@pytest.mark.parametrize(
    ("kind", "variant"),
    [("log_har", {"lags": [1, 5, 22], "market": True}), ("garch", {"window": 1000, "ranges": True})],
)
def test_the_wider_forms_of_the_move_models_never_see_the_future(kind, variant):
    whole = stocks()
    cut = whole[0].days[1200]
    short = [s.until(int(np.searchsorted(s.days, cut)) + 1) for s in whole]
    said = []
    for some in (whole, short):
        data = questions.build(questions.QUESTIONS["move_5"], some, [], 0.0, open_too=True)
        fitted = kinds.fit(kind, variant, data, np.flatnonzero(data.ends < cut))
        said.append(kinds.predict(kind, fitted, data, np.flatnonzero(data.day == cut)))
    assert len(said[0]) == len(whole)
    np.testing.assert_allclose(said[0], said[1], rtol=1e-9)


def test_a_model_stored_before_the_wider_forms_still_answers():
    data = questions.build(questions.QUESTIONS["move_5"], stocks(), [], 0.0)
    rows = np.arange(len(data.day))
    har, garch = (
        kinds.fit("log_har", {"lags": [1, 5, 22]}, data, rows),
        kinds.fit("garch", {"window": 0}, data, rows),
    )
    assert set(har) == {"lags", "weights", "spread"} and set(garch) == {"stocks"}
    assert np.isfinite(kinds.predict("log_har", har, data, rows)).all()
    assert np.isfinite(kinds.predict("garch", garch, data, rows)).all()


def test_every_further_attempt_makes_the_exam_harder():
    gains = np.random.default_rng(1).normal(0.25, 1, 150)
    chances = [exam.deflated(gains, n, []) for n in (1, 5, 50, 500)]
    assert chances == sorted(chances, reverse=True) and chances[0] > 0.95 > chances[2]


@pytest.mark.parametrize("splitter", [exam.walk_forward, exam.mixed_splits])
def test_training_never_overlaps_with_what_is_tested(splitter):
    data = questions.build(questions.QUESTIONS["up_20"], stocks(2, days=900), [], 0.0025)
    splits = splitter(data)
    assert len(splits) == (6 if splitter is exam.walk_forward else 15)
    for train, test in splits:
        assert len(train) > 100 and len(test) > 100
        for i in range(0, len(test), 97):
            row = test[i]
            clash = (data.day[train] <= data.ends[row]) & (data.ends[train] >= data.day[row])
            assert not clash.any()


def test_a_model_made_elsewhere_is_only_tested_on_days_after_its_release():
    data = questions.build(questions.QUESTIONS["up_5"], stocks(2), [], 0.0025)
    release = 735000 + 1200
    for _, test in exam.walk_forward(data, start=release):
        assert data.day[test].min() >= release


def test_the_stop_counts_when_a_day_touches_both_prices():
    s = stocks(1, days=100)[0]
    i = 60
    for k in range(i + 1, i + 22):
        s.open[k] = s.close[k] = s.close[i]
        s.high[k], s.low[k] = s.close[i] * 1.5, s.close[i] * 0.5
    y, result = questions.outcomes(questions.QUESTIONS["target_first"], s, 0.0025)
    assert y[i] == 0 and result[i] < 0


def as_owner():
    """For changes that no role of the desk may make."""
    return psycopg.connect(db.database_url())


# --- a study, from the request to the trial -------------------------------------


class Lab:
    """A desk with two stocks and six years of prices, and the clock in the test's hands."""

    def __init__(self, root, days=1500, calm=False):
        self.root, self.now, self.answers, self.asked = root, NOW, {}, []
        self.market, self.trading = load_market("IN_NSE"), []
        self.prices = {s: made(i, days + 90, calm) for i, s in enumerate(("DEMO", "DEMOUP"))}
        day = date(2026, 12, 24)
        while len(self.trading) < days:
            if day.weekday() < 5 and (
                day.year not in self.market.holidays or self.market.is_trading_day(day)
            ):
                self.trading.append(day)
            day -= timedelta(days=1)
        self.trading.reverse()
        self.first = 0
        with db.connect() as c:
            self.ids = {r["symbol"]: r["id"] for r in c.execute("SELECT * FROM market.instruments")}
        self.store(self.trading, 0)
        self.window()

    def window(self):
        if hasattr(self, "studies"):
            self.studies._let_go()
        self.desk = Desk(root=self.root, config=CONFIG, clock=lambda: self.now)
        self.studies = Studies(self.desk)

    def store(self, days, start):
        with db.connect() as c:
            for symbol, table in self.prices.items():
                rows = [
                    (d, [Decimal(f"{x:.2f}") for x in table[start + i][:4]], int(table[start + i][4]))
                    for i, d in enumerate(days)
                ]
                store_bars(c, self.market, self.ids[symbol], symbol, rows, "test")

    def do(self, order, works=(), **changes):
        role, task = order["agent"], order["task_id"]
        self.asked.append(role)
        page = self.desk.look(task, self.desk.tasks[task].material.must_read)
        said = [self.desk.look(task, "train_model", w) for w in works]
        self.said = self.desk.submit(task, role, answer(role, page, **changes))
        return said

    def rows(self, query):
        with db.connect() as c:
            return c.execute(query).fetchall()


HAR = dict(question="move_5", model="log_har", features=[])
TREES = dict(question="up_5", model="lightgbm", features=SOME)


@pytest.fixture
def lab(demo):
    return Lab(demo)


def on_trial(lab):
    [order] = lab.studies.start("plan")["agents"]
    [tried] = lab.do(order, [HAR], decision="propose", experiment=1)
    assert tried["passed"], tried["failed"]
    lab.do(lab.studies.next()["agents"][0])
    return lab.studies.next()["report"]


def test_a_good_model_goes_on_trial_and_nobody_sees_it_yet(lab):
    report = on_trial(lab)
    assert lab.asked == ["ml-engineer", "model-validator"]
    assert report["status"] == "on trial" and "nobody on the desk sees it" in report["next"]
    assert registry.daily(CONFIG, lab.now) == []
    [version] = lab.rows("SELECT * FROM models.versions")
    assert version["status"] == "shadow" and version["fitted"]["model"]["weights"]
    assert lab.rows("SELECT count(*) AS n FROM models.forecasts")[0]["n"] == 2
    with db.connect() as c:
        assert registry.forecasts_for(c, lab.ids["DEMO"]) == []


def test_a_failed_model_cannot_be_proposed_and_stays_on_record(lab):
    [order] = lab.studies.start("plan")["agents"]
    [tried] = lab.do(order, [TREES], decision="propose", experiment=1)
    assert not tried["passed"] and "did not pass, so it cannot be proposed" in lab.said
    lab.desk.submit(
        order["task_id"], "ml-engineer", answer("ml-engineer", {}, decision="nothing", experiment=None)
    )
    report = lab.studies.next()["report"]
    assert report["status"] == "nothing" and report["tried"][0]["failed"]
    assert lab.rows("SELECT passed FROM models.experiments") == [{"passed": False}]
    with pytest.raises(Exception, match="permission denied"):
        lab.rows("DELETE FROM models.experiments")


def test_the_validator_can_refuse_and_a_cut_off_study_goes_on(lab):
    [order] = lab.studies.start("plan")["agents"]
    lab.do(order, [HAR], decision="propose", experiment=1)
    lab.window()  # Claude Code was closed here
    [order] = lab.studies.start("plan")["agents"]
    assert order["agent"] == "model-validator"
    lab.do(order, decision="reject", reason="All of its skill is from one year.")
    assert lab.studies.next()["report"]["status"] == "refused"
    assert lab.rows("SELECT * FROM models.versions") == []


def test_an_engineer_gets_four_models_and_only_sensible_ones(lab):
    [order] = lab.studies.start("plan")["agents"]
    task = order["task_id"]
    lab.desk.look(task, "get_models")
    for wrong, why in [
        (HAR | {"model": "lightgbm"}, "can be answered by"),
        (HAR | {"question": "tomorrow"}, "no question"),
        (TREES | {"features": ["insider"]}, "no feature"),
        (TREES | {"features": []}, "needs features"),
    ]:
        with pytest.raises(Refused, match=why):
            lab.desk.look(task, "train_model", wrong)
    lab.window()
    [order] = lab.studies.start("plan")["agents"]
    for _ in range(4):
        lab.desk.look(order["task_id"], "train_model", HAR)
    with pytest.raises(Refused, match="has tried its 4 models"):
        lab.desk.look(order["task_id"], "train_model", HAR)
    tried = lab.rows("SELECT result FROM models.experiments ORDER BY id")
    seen = [next(c["seen"] for c in t["result"]["checks"] if "attempt" in c["check"]) for t in tried]
    assert "after 2 attempts" in seen[0] and "after 8 attempts" in seen[3]


def test_a_study_needs_enough_prices(demo):
    desk = Desk(root=demo, config=CONFIG, clock=lambda: NOW)
    with pytest.raises(Refused, match="750 days of prices for at least 2 stocks"):
        Studies(desk).start("plan")


# --- the trial ----------------------------------------------------------------


def go_on(lab, days, change=None):
    """Let trading days pass, one close at a time in the forecasts' eyes."""
    start, day, added = len(lab.trading), lab.trading[-1], []
    while len(added) < days:
        day += timedelta(days=1)
        if lab.market.is_trading_day(day):
            added.append(day)
    for i, d in enumerate(added):
        if change:
            for table in lab.prices.values():
                change(table, start + i)
        lab.store([d], start + i)
        lab.trading.append(d)
        lab.now = datetime(d.year, d.month, d.day, 18, 0, tzinfo=NOW.tzinfo)
        registry.daily(CONFIG, lab.now)


def test_a_model_that_proves_itself_live_is_switched_on_and_a_bad_one_off(lab):
    on_trial(lab)
    go_on(lab, 34)
    assert lab.rows("SELECT status FROM models.versions") == [{"status": "shadow"}]
    go_on(lab, 1)
    [version] = lab.rows("SELECT * FROM models.versions")
    assert version["status"] == "active", version["why"]
    with db.connect() as c:
        [found] = registry.forecasts_for(c, lab.ids["DEMO"])
    assert found["says"].endswith("% a day") and found["live_record"]["days"] == 30
    with as_owner() as c:  # from now on it is far off
        fitted = version["fitted"]
        fitted["model"]["weights"][0] += 3
        c.execute("UPDATE models.versions SET fitted = %s", (Jsonb(fitted),))
    go_on(lab, 25)
    [version] = lab.rows("SELECT * FROM models.versions")
    assert version["status"] == "retired" and "no better than the baseline" in version["why"]


def test_real_prices_retire_a_model_that_learned_from_made_up_ones(lab):
    on_trial(lab)
    with as_owner() as c:
        c.execute("UPDATE market.instruments SET is_synthetic = false")
    registry.daily(CONFIG, lab.now)
    [version] = lab.rows("SELECT * FROM models.versions")
    assert version["status"] == "retired" and "made-up" in version["why"]


# --- what the desk makes of a forecast --------------------------------------------


def test_the_desk_heads_read_a_forecast_and_must_answer_it(demo):
    office = Office(demo)
    fitted = {
        "model": {"lags": [1, 5, 22], "weights": [-9.0, 0, 0, 0], "spread": 0.0},
        "usual": 0,
        "ranges": [],
    }
    with db.connect() as c:
        c.execute("INSERT INTO models.studies (id, run_on, created_at) VALUES ('M-2026-0001', 'plan', now())")
        c.execute(
            "INSERT INTO models.experiments (study_id, question, kind, features, data_sha256, "
            "made_up, result, passed, at) VALUES ('M-2026-0001', 'move_5', 'log_har', '{}', repeat('a', 64), "
            "true, '{}', true, now())"
        )
        c.execute(
            "INSERT INTO models.versions (experiment_id, question, kind, features, fitted, status, "
            "shadow_from, active_from) VALUES (1, 'move_5', 'log_har', '{}', %s, 'active', '2026-12-01', "
            "'2026-12-20')",
            (Jsonb(fitted),),
        )
    registry.daily(office.config, office.now)
    office.answers["research-head"] = dict(forecasts="It expects calm days, and I agree.")
    office.cycle()
    pages = {t.agent.role: next(iter(t.material.pages.values())) for t in office.desk.tasks.values()}
    [seen] = pages["research-head"]["forecasts"]
    assert seen["says"] == "1.11% a day" and pages["portfolio-manager"]["forecasts"] == [seen]
    assert "forecasts" not in pages["bull"] and office.same() == []
    head = next(t for t in office.desk.tasks.values() if t.agent.role == "research-head")
    assert head.attempts == 1
