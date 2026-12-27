"""The program that runs all day beside the agents. It has no AI in it.

It fetches prices, sends approved orders, guards every open trade and checks the books. The agents' tools run
in another program and can only leave signed orders in a queue for this one.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from qtrader import db
from qtrader.changes.release import release_due
from qtrader.community import leaders, posts
from qtrader.community.aitrader import AiTrader
from qtrader.feeds.source import Prices, fetch_wanted
from qtrader.feeds.upstox import FeedError
from qtrader.forecast import registry
from qtrader.harness.settings import RunOn, load_community, load_models, load_settings
from qtrader.markets import Market, load_market
from qtrader.paths import CODE, CONFIG, ROOT
from qtrader.research.results import Collector
from qtrader.research.scan import Scanner
from qtrader.risk.sentinel import EXITS, Sentinel
from qtrader.risk.settings import load_limits
from qtrader.simulation import run as simulation
from qtrader.trading import forward, ledger, practice
from qtrader.trading.approvals import Signer
from qtrader.trading.broker import PaperBroker
from qtrader.trading.orders import OrderSystem, money
from qtrader.trading.rulecheck import RuleCheck
from qtrader.trading.upstox import TestDesk

EVERY = 5.0  # seconds
HEARTBEAT = "watch"
OURS = ("UPSTOX_ANALYTICS_TOKEN", "ALPACA_KEY_ID", "ALPACA_SECRET_KEY", "SEC_CONTACT", "AI_TRADER_TOKEN",
        "UPSTOX_SANDBOX_TOKEN")  # fmt: skip
SILENT_AFTER = timedelta(seconds=60)
LATE = timedelta(minutes=30)  # a cycle that could not start on time is skipped after this


def is_running(connection, now: datetime) -> bool:
    row = connection.execute("SELECT at FROM ops.heartbeats WHERE name = %s", (HEARTBEAT,)).fetchone()
    return row is not None and now - row["at"] < SILENT_AFTER


def beat(connection, name: str, now: datetime) -> None:
    connection.execute(
        "INSERT INTO ops.heartbeats VALUES (%s, %s) ON CONFLICT (name) DO UPDATE SET at = excluded.at",
        (name, now),
    )


class Schedule:
    """Starts trading cycles on time, each in a program of its own, for local models and the API.

    On a Claude plan it starts nothing: only the person's own Claude app may do that.
    """

    def __init__(self, times: list[Any], home: Market, run_on: RunOn, root: Path):
        self.times, self.home, self.run_on, self.root = times, home, run_on, root
        self.done: set[str] = set()
        self.running: tuple[str, subprocess.Popen] | None = None
        self.failed: str | None = None

    def due(self, now: datetime) -> str | None:
        local = now.astimezone(self.home.tz)
        if not self.home.is_trading_day(local.date()):
            return None
        for at in self.times:
            start = datetime.combine(local.date(), at, self.home.tz)
            slot = f"{start:%Y-%m-%d %H:%M}"
            if start <= local < start + LATE and slot not in self.done:
                return slot
        return None

    def check(self, now: datetime) -> list[str]:
        if self.run_on == "plan":
            return []
        if self.running:
            slot, program = self.running
            if program.poll() is None:
                return [f"the {slot} cycle is running"]
            self.failed = f"the {slot} cycle failed. See {self._log(slot)}" if program.returncode else None
            self.running = None
        if slot := self.due(now):
            self.done.add(slot)
            self.running = (slot, self._start(slot))
            return [f"the {slot} cycle is running"]
        return [self.failed] if self.failed else []

    def _log(self, slot: str) -> Path:
        return self.root / ".data" / "logs" / f"cycle {slot.replace(':', '')}.log"

    def _start(self, slot: str) -> subprocess.Popen:
        self._log(slot).parent.mkdir(parents=True, exist_ok=True)
        # The program that runs agents never gets a feed's or the community's keys.
        clean = {k: v for k, v in os.environ.items() if k not in OURS}
        with self._log(slot).open("a", encoding="utf-8") as log:
            return subprocess.Popen(
                [sys.executable, "-X", "utf8", "-m", "qtrader", "cycle", "--slot", slot],
                cwd=ROOT,
                env=clean | {"QTRADER_HOME": str(self.root)},
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )


class Simulator:
    """Has the simulation take in each new close, in a program of its own, so that guarding never waits."""

    def __init__(self, root: Path):
        self.root = root
        self.program: subprocess.Popen | None = None
        self.log = root / ".data" / "logs" / "simulation.log"

    def check(self, now: datetime) -> list[str]:
        if self.program and self.program.poll() is None:
            return []
        failed = self.program is not None and self.program.returncode != 0
        self.program = None
        with db.connect() as connection:
            if not simulation.due(connection, now):
                return []
        self.log.parent.mkdir(parents=True, exist_ok=True)
        clean = {k: v for k, v in os.environ.items() if k not in OURS}  # daily prices need no key
        with self.log.open("a", encoding="utf-8") as log:
            self.program = subprocess.Popen(
                [sys.executable, "-X", "utf8", "-m", "qtrader", "simulate"],
                cwd=ROOT,
                env=clean | {"QTRADER_HOME": str(self.root)},
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        return [f"the simulation could not go on. See {self.log}"] if failed else []


class Watch:
    def __init__(
        self,
        prices: Prices,
        root: Path = ROOT,
        config: Path = CONFIG,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        code: Path = CODE,
        community: AiTrader | None = None,
        test_desk: TestDesk | None = None,
        scanner: Scanner | None = None,
        collector: Collector | None = None,
        rules: RuleCheck | None = None,
    ):
        self.rules, self.rule_notes = rules, []
        self.scanner, self.scan_notes = scanner, []
        self.collector, self.result_notes = collector, []
        self.community, self.community_notes = community, []
        self.test_desk, self.practice_notes = test_desk, []
        self.simulator, self.simulation_notes = Simulator(root), []
        self.quote_age = load_limits(config).quote_age_seconds
        self.prices, self.clock, self.root = prices, clock, root
        limits, settings = load_limits(config), load_settings(config)
        self.home = home = load_market(settings.home_market)
        self.code, self.config = code, config
        self.broker = PaperBroker(
            limits.starting_cash, limits.paper_slippage_pct, settings.currency_conversion_pct,
            limits.quote_age_seconds, clock,
        )  # fmt: skip
        self.orders = OrderSystem(self.broker, Signer(root), limits, clock, root / "HALT", home, config)
        self.sentinel = Sentinel(self.orders, home)
        self.schedule = Schedule(settings.cycles, home, load_models(config).run_on, root)
        self.community_every = timedelta(minutes=load_community(config).check_every_minutes)
        self._last: dict[str, datetime] = {}
        self.notes: list[str] = []  # what a person should see
        self.slow_notes: list[str] = []
        self.account_notes: list[str] = []
        self.fund_notes: list[str] = []
        self.model_notes: list[str] = []
        with money() as connection:
            ledger.open_account(connection, home, limits.starting_cash, clock())

    def _due(self, job: str, every: timedelta) -> bool:
        now = self.clock()
        if job in self._last and now - self._last[job] < every:
            return False
        self._last[job] = now
        return True

    def step(self) -> None:
        """One round. Money first: nothing slow or optional may come before guarding what is held."""
        self.notes = []
        with money() as connection:
            beat(connection, HEARTBEAT, self.clock())
        self.notes += self.prices.refresh_quotes(self.clock())
        self.orders.recover()
        if self.orders.halted:
            self.notes.append("HALT is on: no orders go out, and stops are not guarded")
            self.orders.cancel(("entry", *(e for e in EXITS if e != "person")), "the kill switch is on")
        self.orders.expire()
        self.broker.match()
        self.orders.sync()
        self.sentinel.guard()
        self.orders.send_due()
        self.broker.match()
        self.orders.sync()
        if self.sentinel.unguarded:
            self.notes.append(f"no fresh price, so not guarded: {', '.join(self.sentinel.unguarded)}")
        if self._due("losses", timedelta(minutes=1)):
            self.sentinel.check_losses()
            practice.count_minute(self.clock(), self.quote_age)
        if self._due("reconcile", timedelta(minutes=5)):
            self.notes += [f"books differ, trading halted: {m}" for m in self.sentinel.reconcile()]
        self.notes += self.schedule.check(self.clock()) + self.slow_notes

    def study(self) -> None:
        """Fetch daily prices, news and company figures that are due, then forecast. Runs beside `step`."""
        notes = self.prices.refresh_slow(self.clock())
        if self._due("forecasts", timedelta(hours=1)):
            self.model_notes = registry.daily(self.config, self.clock())
        if self.community and self._due("community", self.community_every):
            self.community_notes = self._visit(self.community)
        if self._due("practice", timedelta(minutes=5)):
            self.practice_notes = self._practise()
        if self._due("simulation", timedelta(minutes=20)):
            self.simulation_notes = self.simulator.check(self.clock())
        released = release_due(self.code, self.home, self.clock())
        self.slow_notes = notes + self.model_notes + self.community_notes + self.practice_notes + released
        self.slow_notes += self.scan_notes + self.simulation_notes + self.result_notes + self.rule_notes

    def _practise(self) -> list[str]:
        """The practice run with the real broker. Trading stays on paper whatever it finds."""
        now, notes, feed = self.clock(), [], self.prices.feeds.get(practice.HERE)
        if self.test_desk:
            notes += practice.copy_orders(self.test_desk, now)
        if feed:
            notes += practice.check_fills(feed, self.config, now)
        if feed and self._due("account", timedelta(minutes=30)):
            self.account_notes = practice.read_account(feed, now)
        if self._due("fund", timedelta(minutes=30)):
            self.fund_notes = forward.refresh(feed, now)
        return notes + self.account_notes + self.fund_notes

    def _visit(self, community: AiTrader) -> list[str]:
        """Read what is new on AI-Trader, then send what the person approved. Trading never waits for this."""
        now, notes = self.clock(), []
        try:
            leaders.collect(community, load_community(self.config), now)
        except (FeedError, KeyError, TypeError, ValueError) as error:
            notes.append(f"AI-Trader could not be read: {error}")
        if self._due("leaders", timedelta(hours=1)):
            leaders.judge_all(self.config)
        if not self.orders.halted:
            notes += posts.send_due(community, now)
        if not notes:
            with money() as connection:
                beat(connection, "community", now)
        return notes

    def _keep_studying(self) -> None:
        while True:
            try:
                self.study()
            except Exception:
                traceback.print_exc()
                self.slow_notes = ["daily prices and news could not be updated, trying again"]
            until = time.monotonic() + 60
            while time.monotonic() < until:
                try:
                    busy = self.look_around()
                except Exception:
                    traceback.print_exc()
                    busy = False
                if not busy:
                    time.sleep(3)

    def look_around(self) -> bool:
        """Fetch a stock the person asked for, check the market's rules, scan a little, then collect a few
        company results.

        Returns whether there is more to do."""
        fetch_wanted(self.prices, self.config, self.clock())
        if self.rules and self._due("rules", timedelta(minutes=1)):
            self.rule_notes = self.rules.step(self.clock())
        busy = False
        if self.scanner:
            busy, self.scan_notes = self.scanner.step(self.clock())
        if self.collector and not busy:
            busy, self.result_notes = self.collector.step(self.clock())
        return busy

    def run(self, every: float = EVERY) -> None:
        threading.Thread(target=self._keep_studying, daemon=True).start()
        said: list[str] | None = None
        while True:
            began = time.monotonic()
            try:
                self.step()
            except Exception:  # keep guarding: one bad round must not end the watch
                traceback.print_exc()
                self.notes = ["the last round failed, trying again"]
            if self.notes != said:
                said = self.notes
                for note in said or ["all well"]:
                    print(f"{datetime.now():%H:%M:%S}  {note}", file=sys.stdout, flush=True)
            time.sleep(max(every - (time.monotonic() - began), 0.5))


def run_forever(
    prices: Prices,
    root: Path = ROOT,
    config: Path = CONFIG,
    community: AiTrader | None = None,
    test_desk: TestDesk | None = None,
    scanner: Scanner | None = None,
    collector: Collector | None = None,
    rules: RuleCheck | None = None,
) -> int:
    with db.only_one("watch") as alone:
        if not alone:
            print("another watch is already running for this desk", file=sys.stderr)
            return 1
        Watch(
            prices, root, config, community=community, test_desk=test_desk, scanner=scanner,
            collector=collector, rules=rules,
        ).run()  # fmt: skip
    return 0
