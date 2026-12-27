"""Whole trading cycles: the real graph, checks, books and paper broker, with stand-in agents and a clock."""

import re
from dataclasses import replace
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
import yaml
from conftest import NOW
from fake_desk import work
from floor import IST, D, Floor

from qtrader import db
from qtrader.feeds import demo as demo_feed
from qtrader.feeds.source import Prices
from qtrader.graph import conductor as conducting
from qtrader.graph.conductor import Conductor
from qtrader.graph.replay import replay
from qtrader.harness.desk import Desk, Refused
from qtrader.trading import tickets
from qtrader.trading.approvals import Signer
from qtrader.trading.orders import money
from qtrader.watch import Schedule

BEFORE_OPEN = datetime(2026, 12, 28, 8, 45, tzinfo=IST)
OPEN = datetime(2026, 12, 28, 10, 0, tzinfo=IST)
UP = "DEMOUP"


class PowerCut(BaseException):
    """Not an Exception, so that no code between here and the test can handle it."""


class Office(Floor):
    """The floor, and a desk with its agents above it. Prices come from the made-up feed."""

    def __init__(self, root, now=BEFORE_OPEN, **config):
        self.feed = Prices({"IN_NSE": ["DEMO", UP]})
        super().__init__(root, now, **config)
        self.shift = 1  # moves DEMOUP's live price, to try out a stop or a jump
        self.watch.study()
        self.watch.step()
        self.answers = {}  # by agent: changes to its answer
        self.asked = []
        self.open_window()

    def open_window(self):
        """What happens when Claude Code is opened: a new program that remembers nothing."""
        if hasattr(self, "conductor") and self.conductor._held:
            self.conductor._held.close()
        self.desk = Desk(root=self.root, config=self.config, clock=lambda: self.now)
        self.conductor = Conductor(self.desk)

    def refresh_slow(self, now):
        return self.feed.refresh_slow(now)

    def refresh_quotes(self, now):
        def shifted(symbol, *rest):
            quote = made_up(symbol, *rest)
            if quote is None or symbol != UP:
                return quote
            return replace(
                quote, **{k: getattr(quote, k) * D(str(self.shift)) for k in ("bid", "ask", "last")}
            )

        made_up = demo_feed.quote
        with patch.object(demo_feed, "quote", shifted):
            return self.feed.refresh_quotes(now) if self.fresh else []

    def do(self, order):
        self.asked.append(order["agent"])
        changes = self.answers.get(order["agent"], {})
        return work(self.desk, order, **(changes(self) if callable(changes) else changes))

    def cycle(self, stop_before=None):
        """Work through a cycle and return its report."""
        step = self.conductor.start("plan")
        while "agents" in step:
            for order in step["agents"]:
                if order["agent"] == stop_before:
                    return step
                self.do(order)
            self.now += timedelta(seconds=30)
            self.watch.step()
            step = self.conductor.next()
        return step["report"]

    def same(self, cycle_id="C-2026-0001"):
        """The steps that do not come out the same when the cycle is played again."""
        return [line for line in replay(cycle_id, self.root) if line[1] != "ok"]


@pytest.fixture
def office(demo):
    return Office(demo)


def end(report):
    return {s: (o["result"], o["by"]) for s, o in report["outcomes"].items()}


def test_a_cycle_buys_and_sells_with_nobody_there(office):
    report = office.cycle()
    assert end(report) == {UP: ("order queued", "place")}, report["outcomes"]
    assert sorted(office.asked[1:5]) == ["fundamentals", "news", "quant", "technicals"]
    assert sorted(office.asked[5:7]) == ["bear", "bull"]
    assert office.asked[7:] == ["research-head", "portfolio-manager", "cro", "cio", "execution-trader"]
    assert office.orders()[0]["send_after"] == datetime(2026, 12, 28, 9, 15, tzinfo=IST)

    office.step()  # the market is still shut
    assert office.orders()[0]["status"] == "ready"
    office.step(now=datetime(2026, 12, 28, 9, 15, 5, tzinfo=IST))
    office.step()
    assert office.held() == 600

    office.shift = 0.93  # the price falls through the stop
    for _ in range(3):
        office.step()
    assert office.held() == 0
    assert [o["purpose"] for o in office.orders()] == ["entry", "stop"]
    assert office.ticket(1)["status"] == "closed"
    assert office.watch.sentinel.reconcile() == []  # our books and the broker's agree
    assert office.same() == []
    assert "order queued" in (office.root / "briefs" / "C-2026-0001.md").read_text("utf-8")


@pytest.mark.parametrize(
    "role, changes, result",
    [
        ("research-head", {"decision": "stop"}, "no trade"),
        (
            "portfolio-manager",
            {"decision": "pass"} | dict.fromkeys(("quantity", "entry", "stop", "target", "sessions")),
            "no trade",
        ),
        ("cro", {"decision": "veto", "quantity": 0}, "no trade"),
        ("cio", {"decision": "veto", "quantity": 0}, "no trade"),
        ("news", {"status": "needs_decision", "open_questions": ["Is this the same company?"]}, "needs you"),
        ("technicals", {"summary": "It closed at 1.23."}, "stopped"),
    ],
)
def test_any_of_them_can_end_an_idea(office, role, changes, result):
    office.answers[role] = changes
    report = office.cycle(stop_before="technicals" if result == "stopped" else None)
    if result == "stopped":  # an answer that is wrong three times
        assert len(report["agents"]) == 4
        for order in report["agents"]:
            for _ in range(3 if order["agent"] == role else 1):
                if office.desk.tasks[order["task_id"]].status == "running":
                    office.do(order)
        report = office.conductor.next()["report"]
    assert end(report) == {UP: (result, role)}
    assert report["outcomes"][UP]["why"]
    assert office.rows("SELECT * FROM trade.tickets") == []
    assert office.same() == []


def test_the_ceo_may_pick_nothing(office):
    office.answers["ceo"] = {"picks": []}
    report = office.cycle()
    assert (report["outcomes"], office.asked) == ({}, ["ceo"])
    assert office.same() == []


def test_a_quiet_week_needs_no_news_agent(office):
    office.answers["ceo"] = {"picks": [{"symbol": "DEMO", "why": "x"}]}
    assert end(office.cycle()) == {"DEMO": ("order queued", "place")}
    assert "news" not in office.asked
    assert office.same() == []


def test_the_smallest_size_wins(office):
    office.answers["cro"] = {"decision": "shrink", "quantity": 400}
    office.answers["cio"] = {"decision": "shrink", "quantity": 300}
    office.cycle()
    assert office.ticket(1)["quantity"] == 300
    assert office.same() == []


def test_a_trade_outside_the_mandate_waits_for_the_person(demo):
    office = Office(demo, mandate={"max_order_value": 100000})
    report = office.cycle()
    assert end(report) == {UP: ("waits for you", "approve")}
    assert "execution-trader" not in office.asked
    assert (office.ticket(1)["status"], office.orders()) == ("waiting_person", [])
    assert office.same() == []


def test_books_that_change_send_the_proposal_back(office):
    """Between the proposal and the risk check, a halt begins. The manager hears of it and passes."""

    def halt(office):
        with money() as connection:
            connection.execute(
                "INSERT INTO risk.halts (kind, reason, began_at) VALUES ('drawdown', 'a long fall', %s)",
                (office.now,),
            )
        office.answers["portfolio-manager"] = {"decision": "pass"} | dict.fromkeys(
            ("quantity", "entry", "stop", "target", "sessions")
        )
        return {}

    step = office.cycle(stop_before="portfolio-manager")
    office.do(step["agents"][0])
    halt(office)
    step = office.conductor.next()
    order = step["agents"][0]
    page = office.desk.tasks[order["task_id"]].material.pages["get_thesis"]
    assert order["agent"] == "portfolio-manager"
    assert "a long fall" in page["your_last_proposal_was_sent_back"][0]
    office.do(order)
    assert end(office.conductor.next()["report"]) == {UP: ("no trade", "portfolio-manager")}
    assert office.same() == []


def test_a_price_that_moved_since_the_approval_is_not_bought(demo):
    office = Office(demo, now=OPEN)
    step = office.cycle(stop_before="execution-trader")
    office.do(step["agents"][0])
    office.shift = 1.02
    office.step()
    office.answers = {"portfolio-manager": lambda o: {"decision": "pass"} | dict.fromkeys(
        ("quantity", "entry", "stop", "target", "sessions"))}  # fmt: skip
    step = office.conductor.next()
    assert "agents" in step, step
    assert [o["agent"] for o in step["agents"]] == ["portfolio-manager"]
    assert office.ticket(1)["status"] == "expired"
    assert office.orders() == []
    office.do(step["agents"][0])
    assert end(office.conductor.next()["report"]) == {UP: ("no trade", "portfolio-manager")}
    assert office.same() == []


def test_no_live_price_ends_the_idea(demo):
    office = Office(demo, now=OPEN)
    step = office.cycle(stop_before="portfolio-manager")
    office.do(step["agents"][0])
    office.fresh = False  # the feed has fallen silent
    office.now += timedelta(minutes=5)
    office.watch.step()
    report = office.conductor.next()["report"]
    assert end(report) == {UP: ("stopped", "risk")}
    assert "no live price" in report["outcomes"][UP]["why"]
    assert office.same() == []


def test_company_figures_are_required(office):
    with money() as connection:
        connection.execute("UPDATE market.research SET fetched_at = fetched_at - interval '8 days'")
    with pytest.raises(Refused, match="no stock on the watchlist can be studied now.*company figures"):
        office.cycle()
    assert office.asked == []


# --- closing the window ----------------------------------------------------


@pytest.mark.parametrize("role", ["ceo", "news", "portfolio-manager", "cio", "execution-trader"])
def test_a_closed_window_loses_nothing(office, role):
    """The program is shut at any agent. A new one goes on, asks only for what is missing, and trades once."""
    office.cycle(stop_before=role)
    before = list(office.asked)
    office.open_window()
    report = office.cycle()
    assert end(report) == {UP: ("order queued", "place")}, report["outcomes"]
    finished = [a for a in before if a not in ("technicals", "fundamentals")]
    assert not set(finished) & set(office.asked[len(before) :])
    assert len(office.rows("SELECT * FROM trade.tickets")) == len(office.orders()) == 1
    assert office.same() == []


@pytest.mark.parametrize("step", ["risk", "approve", "place"])
@pytest.mark.parametrize("when", ["before", "after"])
def test_a_crash_inside_a_code_step_trades_once(office, monkeypatch, step, when):
    """The power goes out just before or just after the step is stored."""
    services = office.conductor.services
    real, crashes = getattr(services, step), [1]

    def crash(state):
        if when == "after":
            real(state)
        if crashes:
            crashes.clear()
            raise PowerCut
        return real(state)

    with monkeypatch.context() as patched:
        patched.setattr(services, step, crash)
        with pytest.raises(PowerCut):
            office.cycle()
    office.open_window()
    assert end(office.cycle()) == {UP: ("order queued", "place")}
    assert len(office.rows("SELECT * FROM trade.tickets")) == len(office.orders()) == 1
    assert office.same() == []


def test_yesterdays_cycle_is_not_continued(office):
    office.cycle(stop_before="news")
    office.open_window()
    office.now += timedelta(days=1)
    office.watch.study()
    office.watch.step()
    assert office.cycle()["cycle"] == "C-2026-0002"
    assert [c["status"] for c in office.rows("SELECT * FROM desk.cycles ORDER BY id")] == ["stopped", "done"]


def test_two_windows_cannot_run_a_cycle_together(office):
    office.cycle(stop_before="ceo")
    other = Conductor(Desk(root=office.root, config=office.config, clock=lambda: office.now))
    with pytest.raises(Refused, match="another window"):
        other.start("plan")


# --- when no cycle may start -----------------------------------------------


def test_reasons_not_to_start(office):
    office.desk.permissions = office.desk.permissions.model_copy(update={"daily_runs": {"plan": 8}})
    with pytest.raises(Refused, match="can need 14 agent runs, and only 8 are left"):
        office.conductor.start("plan")
    (office.root / "HALT").touch()
    with pytest.raises(Refused, match="halted"):
        office.conductor.start("plan")
    (office.root / "HALT").unlink()
    office.now += timedelta(minutes=2)
    with pytest.raises(Refused, match="watch is not running"):
        office.conductor.start("plan")
    with pytest.raises(Refused, match="only inside a trading cycle"):
        office.desk.start_task("ceo", "IN_NSE", UP, "", "plan")
    assert office.rows("SELECT * FROM desk.cycles") == []


def test_a_stock_the_desk_already_holds_is_left_out(office):
    office.cycle()
    office.now += timedelta(minutes=1)
    office.watch.step()
    office.cycle(stop_before="ceo")
    page = next(iter(office.desk.tasks[max(office.desk.tasks)].material.pages.values()))
    assert [c["symbol"] for c in page["candidates"]] == ["DEMO"]
    assert page["left_out"] == {UP: "the desk already has a live trade in it"}
    assert page["recent_ideas"][0]["result"] == "order queued"


# --- replay ------------------------------------------------------------------


def test_replay_notices_changes(office):
    office.cycle()
    task = office.rows("SELECT id FROM desk.tasks WHERE role = 'cio'")[0]["id"]
    file = office.root / "runs" / task / "cio.json"
    file.write_text(file.read_text("utf-8").replace("Sound.", "Superb."), "utf-8")
    assert office.same() == [(f"cio:{UP}:0", "the report was changed")]


def test_replay_notices_a_decision_that_would_differ_now(office, monkeypatch):
    office.cycle()
    monkeypatch.setitem(
        conducting.LiveServices.approve.__globals__["_DECIDE"], "risk", lambda data: {"problems": ["x"]}
    )
    assert office.same() == [(f"risk:{UP}:0", "the same input now gives another decision")]


# --- the schedule -----------------------------------------------------------


def test_cycles_start_on_time_and_once(office, monkeypatch):
    settings = yaml.safe_load((office.config / "desk.yaml").read_text("utf-8"))
    times = [datetime.strptime(t, "%H:%M").time() for t in settings["cycles"]]
    started = []

    class Program:
        returncode = None

        def poll(self):
            return self.returncode

    def start(slot):
        started.append((slot, Program()))
        return started[-1][1]

    def at(hour, minute, day=28):
        return schedule.check(datetime(2026, 12, day, hour, minute, tzinfo=IST))

    schedule = Schedule(times, office.market, "local", office.root)
    monkeypatch.setattr(schedule, "_start", start)
    assert at(8, 45, day=25) == at(12, 30, day=26) == []  # a holiday and a Saturday
    assert at(8, 44) == []
    assert at(8, 45) == at(8, 46) == ["the 2026-12-28 08:45 cycle is running"]
    started[0][1].returncode = 2
    assert "failed" in at(9, 0)[0]
    assert "12:30 cycle is running" in at(12, 40)[0]
    started[1][1].returncode = 0
    assert at(13, 0) == []
    assert at(15, 16) == []  # half an hour late is too late
    assert [slot for slot, _ in started] == ["2026-12-28 08:45", "2026-12-28 12:30"]

    on_a_plan = Schedule(times, office.market, "plan", office.root)
    monkeypatch.setattr(on_a_plan, "_start", start)
    assert on_a_plan.check(BEFORE_OPEN) == []
    assert len(started) == 2


def test_a_slot_runs_once_even_after_a_restart(office):
    office.conductor.start("plan", "2026-12-28 08:45")
    office.conductor._release()
    with db.connect() as connection:
        connection.execute("UPDATE desk.cycles SET status = 'stopped'")
    with pytest.raises(Refused, match="already been run"):
        office.conductor.start("plan", "2026-12-28 08:45")


def test_the_mandate_runs_out(demo):
    office = Office(demo, mandate={"valid_until": "2026-12-27"})
    assert re.search("ended|expired|valid", office.cycle()["outcomes"][UP]["why"])


def test_the_signing_key_is_the_watchs_key(office):
    office.cycle()
    with db.connect() as connection:
        assert Signer(office.root).ticket_is_genuine(tickets.get_ticket(connection, 1))
    assert NOW < BEFORE_OPEN
