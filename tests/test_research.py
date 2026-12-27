"""The market scan, the research team's round, and a cycle for the stock the person chose."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest
import yaml
from conftest import NOW
from fake_desk import work
from starlette.testclient import TestClient
from test_cycle import Office
from test_feeds import exchange  # noqa: F401  a stand-in for Upstox
from test_indicators import INDIA

from qtrader import db
from qtrader.dashboard.server import build
from qtrader.feeds.source import Prices, fetch_wanted
from qtrader.feeds.upstox import FeedError
from qtrader.graph.replay import replay
from qtrader.harness.desk import Desk, Preparing, Refused
from qtrader.harness.settings import load_research, load_watchlist
from qtrader.paths import CONFIG, ROOT
from qtrader.research import scan
from qtrader.research.round import ResearchRound
from qtrader.tools.bars import DataProblem, find_instrument, load_bars, usable_history
from qtrader.trading.orders import money

SECTORS = ("Banks", "Power", "Metals")


class Feed:
    """Every stock on the list has the prices of DEMOUP, except those named in `broken`."""

    def __init__(self):
        with db.connect() as connection:
            stock = find_instrument(connection, "IN_NSE", "DEMOUP")
            self.bars = load_bars(connection, stock["id"], NOW)
        self.asked, self.broken = [], {}

    def daily_bars(self, key, start, end):
        self.asked.append(key)
        if error := self.broken.get(key):
            raise error
        return [
            (b.day, [Decimal(str(p)) for p in (b.open, b.high, b.low, b.close)], b.volume)
            for b in self.bars
            if start <= b.day <= end
        ]


def stock_list(tmp_path, count=60):
    rows = [f"Firm {i} Ltd.,{SECTORS[i % 3]},S{i:02d},EQ,ISIN{i:02d}" for i in range(count)]
    path = tmp_path / "list.csv"
    path.write_text("Company Name,Industry,Symbol,Series,ISIN Code\n" + "\n".join(rows) + "\n", "utf-8")
    return path.as_uri()


@pytest.fixture
def scanner(demo, tmp_path, monkeypatch):
    address, read = stock_list(tmp_path), scan.read_list
    monkeypatch.setattr(scan, "read_list", lambda _: read(address))
    return scan.Scanner(Feed(), CONFIG, pause=0)


def finish(scanner, now=NOW):
    while (found := scanner.step(now))[0]:
        pass
    return found[1]


def test_a_list_in_another_form_is_refused(tmp_path):
    with pytest.raises(FeedError, match="usual form"):
        scan.read_list(stock_list(tmp_path, count=3))
    odd = tmp_path / "odd.csv"
    odd.write_text("<html>not today</html>", "utf-8")
    with pytest.raises(FeedError):
        scan.read_list(odd.as_uri())


def test_every_stock_on_the_list_is_read_once_a_day(scanner):
    scanner.feed.broken["NSE_EQ|ISIN07"] = ValueError("a price is missing")
    assert finish(scanner) == []
    asked = len(scanner.feed.asked)
    assert asked == 61  # one look at which day is the newest, then each stock
    finish(scanner, NOW + timedelta(minutes=5))
    assert len(scanner.feed.asked) == asked
    finish(scanner, NOW + timedelta(minutes=31))
    assert len(scanner.feed.asked) == asked + 1  # only to see if there is a newer day

    with db.connect() as connection:
        day, rows, listed = scan.latest(connection)
    assert (day, listed, len(rows)) == (date(2026, 12, 24), 60, 60)
    assert [r["symbol"] for r in rows if r["problem"]] == ["S07"]
    found = scan.shortlist(rows, load_research())
    assert found["prices_could_not_be_used"] == 1
    sectors = [s["sector"] for s in found["stocks"]]
    assert {sectors.count(s) for s in SECTORS} == {load_research().per_sector}
    assert found == scan.shortlist(rows[::-1], load_research())


def test_a_silent_feed_is_tried_again_and_then_the_stock_is_left_out(scanner):
    scanner.feed.broken["NSE_EQ|ISIN03"] = FeedError("no answer")
    now = NOW
    for _ in range(scan.TRIES - 1):
        assert "tries again soon" in finish(scanner, now)[0]
        now += scan.AFTER_TROUBLE
    assert finish(scanner, now) == []


def test_a_stock_that_trades_too_little_or_falls_is_not_shown(scanner):
    finish(scanner)
    with db.connect() as connection:
        _, rows, _ = scan.latest(connection)
    research = load_research()
    assert scan.shortlist(rows, research)["stocks"]
    thin = [r | {"figures": r["figures"] | {"daily_value_crore": 9.9}} for r in rows]
    falling = [r | {"figures": r["figures"] | {"price": 1.0}} for r in rows]
    assert scan.shortlist(thin, research)["stocks"] == scan.shortlist(falling, research)["stocks"] == []


def test_the_days_before_a_jump_are_not_used(demo):
    bars = Feed().bars
    halved = [replace(b, close=b.close * 2, high=b.high * 2) for b in bars[:20]] + bars[20:]
    assert usable_history(INDIA, "X", halved, NOW) == bars[20:]
    late = [replace(b, close=b.close * 2, high=b.high * 2) for b in bars[:200]] + bars[200:]
    with pytest.raises(DataProblem, match="split or bonus"):
        usable_history(INDIA, "X", late, NOW)
    zero = [replace(bars[0], low=0.0), *bars[1:]]
    assert usable_history(INDIA, "X", zero, NOW) == bars[1:]


@pytest.fixture
def desk(scanner, demo):
    finish(scanner)
    return Desk(root=demo, clock=lambda: NOW)


def run(desk, answers=None):
    team, asked = ResearchRound(desk), []
    step = team.start("plan")
    while "agents" in step:
        [order] = step["agents"]
        asked.append(order["agent"])
        work(desk, order, **(answers or {}).get(order["agent"], {}))
        step = team.next()
    return step["report"], asked


def test_the_team_presents_options_with_a_reason_against_each(desk):
    report, asked = run(desk)
    assert asked == ["stock-scout", "stock-critic"]
    assert [o["symbol"] for o in report["options"]] == ["S59", "S57"]
    assert all(o["why"] and o["against"] and o["price"] > 0 for o in report["options"])
    assert [o["symbol"] for o in report["struck_off_by_the_critic"]] == ["S58"]
    assert "/cycle SYMBOL" in report["next"]
    site, _ = build(8700, desk.root, CONFIG, ROOT, lambda: NOW)
    web = TestClient(site.app(), base_url="http://127.0.0.1:8700")
    web.get(f"/enter?key={site.door.key}")
    shown = web.get("/api/research").json()["page"]
    assert [o["symbol"] for o in shown["last"]["options"]] == ["S59", "S57"]
    with db.connect() as connection:
        assert connection.execute("SELECT count(*) AS n FROM trade.orders").fetchone()["n"] == 0


def test_nothing_worth_showing_is_an_answer(desk):
    report, asked = run(desk, {"stock-scout": {"options": []}})
    assert (asked, report["status"], report["options"]) == (["stock-scout"], "done", [])


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ([("INFY", "It rises.")], "not on the shortlist"),
        ([("S59", "It rises 77.77 percent.")], "quotes 77.77"),
        ([("S59", "x"), ("S59", "x")], "named twice"),
        ([(f"S{i:02d}", "x") for i in range(6)], "at most 5"),
    ],
)
def test_the_scout_cannot_invent_a_stock_or_a_figure(desk, options, message):
    [order] = ResearchRound(desk).start("plan")["agents"]
    made = [{"symbol": s, "why": why, "wait_for": "A fall."} for s, why in options]
    assert message in work(desk, order, options=made)


def test_without_a_fresh_and_whole_scan_no_agent_is_started(demo, scanner):
    desk = Desk(root=demo, clock=lambda: NOW)
    with pytest.raises(Refused, match="not been scanned yet"):
        ResearchRound(desk).start("plan")
    scanner.step(NOW, seconds=0)
    with money() as connection:  # one stock of sixty
        connection.execute("INSERT INTO research.readings VALUES ('S00', '2026-12-24', NULL, 'x', NULL)")
    with pytest.raises(Refused, match="1 of 60"):
        ResearchRound(desk).start("plan")
    finish(scanner, NOW + timedelta(hours=1))
    desk.clock = lambda: NOW + timedelta(days=7)
    with pytest.raises(Refused, match="too old"):
        ResearchRound(desk).start("plan")


# --- a cycle for the stock the person chose --------------------------------


def test_the_person_chooses_the_stock_and_every_check_still_applies(demo):
    office = Office(demo)
    step = office.conductor.start("plan", symbol="DEMOUP")
    with pytest.raises(Refused, match="not finished"):
        office.conductor.start("plan", symbol="DEMO")
    while "agents" in step:
        for order in step["agents"]:
            office.do(order)
        step = office.conductor.next()
    report = step["report"]
    assert "ceo" not in office.asked and {"research-head", "cro", "cio"} <= set(office.asked)
    assert report["reason"] == "You asked for DEMOUP."
    assert report["outcomes"]["DEMOUP"]["result"] == "order queued"
    assert {found for _, found in replay(report["cycle"], office.root)} == {"ok"}
    with pytest.raises(Refused, match="already has a live trade"):
        office.conductor.start("plan", symbol="DEMOUP")


def test_a_chosen_stock_that_is_new_is_fetched_by_the_watch(demo, exchange):  # noqa: F811
    office = Office(demo)
    with pytest.raises(Refused, match="add-stock NOSUCH"):
        office.conductor.start("plan", symbol="NOSUCH")
    with money() as connection:
        connection.execute(
            "INSERT INTO research.stocks VALUES ('EXAMPLE', 'Example Ltd', 'Examples', 'k', %s)", (NOW,)
        )
    for _ in range(2):  # asking twice leaves one request
        with pytest.raises(Preparing, match="fetching"):
            office.conductor.start("plan", symbol="EXAMPLE")

    fetch_wanted(Prices(load_watchlist(office.config)), office.config, office.now)
    with pytest.raises(Refused, match="UPSTOX_ANALYTICS_TOKEN|Upstox") as refused:
        office.conductor.start("plan", symbol="EXAMPLE")
    assert not isinstance(refused.value, Preparing)

    office.now += timedelta(minutes=3)
    office.watch.step()
    with pytest.raises(Preparing):
        office.conductor.start("plan", symbol="EXAMPLE")
    prices = Prices(load_watchlist(office.config), exchange)
    fetch_wanted(prices, office.config, office.now)
    listed = yaml.safe_load((office.config / "watchlist.yaml").read_text("utf-8"))
    assert "EXAMPLE" in listed["IN_NSE"] and "EXAMPLE" in prices.watchlist["IN_NSE"]
    with db.connect() as connection:
        rows = connection.execute("SELECT problem FROM research.wanted ORDER BY id").fetchall()
    assert len(rows) == 2 and rows[1]["problem"] is None
