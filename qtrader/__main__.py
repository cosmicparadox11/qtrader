"""Command line:  uv run python -m qtrader --help"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import sys
from contextlib import ExitStack
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import psycopg

from qtrader import db
from qtrader.feeds import demo
from qtrader.harness.teams import TEAMS, Team, is_working, run_claude
from qtrader.markets import load_market, load_markets
from qtrader.paths import CODE, DESK, HOME, HOME_CONFIG, ROOT
from qtrader.tools import bars as price_history


def show_markets(options: argparse.Namespace) -> int:
    now = datetime.now(UTC)
    for market in load_markets().values():
        local = now.astimezone(market.tz)
        state = str(market.session_at(now)).replace("_", " ")
        switch = "on " if market.enabled else "off"
        print(f"{switch} {market.code:8} {market.currency}  {local:%a %d %b %H:%M}  {state}")
        print(f"    next regular close: {market.next_close(now):%a %d %b %Y %H:%M %Z}")
        for need in market.before_enabling:
            print(f"    needs: {need}")
    return 0


def migrate(options: argparse.Namespace) -> int:
    applied = db.migrate()
    print("applied " + ", ".join(applied) if applied else "database is up to date")
    return 0


def import_bars(options: argparse.Namespace) -> int:
    market = load_market(options.market)
    with db.connect() as connection:
        count = price_history.import_csv(
            connection,
            market,
            options.symbol,
            options.name or options.symbol,
            options.file,
            source=f"csv:{options.file.name}",
            now=datetime.now(UTC),
            series=options.series,
        )
    print(f"{options.symbol}: {count} daily bars stored")
    return 0


def demo_data(options: argparse.Namespace) -> int:
    now = datetime.now(UTC)
    with db.connect() as connection:
        for symbol in demo.SHAPES:
            count = demo.store_history(connection, symbol, now)
            print(f"{symbol}: {count} made-up daily bars stored")
    return 0


ON_A_PLAN = """The desk runs on your own Claude plan, so Claude Code starts the agents:

1. Open this folder in Claude Code (the Claude desktop app's Code tab, or `claude` in a terminal):
   {folder}
2. The first time, sign in with your own plan (Pro or higher), trust the folder and approve the desk's tools.
3. Type:  {command}

To run without a plan, add --on local (free, through Ollama) or --on api (billed)."""


def _ask(question: str) -> bool:
    """Only a person at a keyboard can answer this. A script or an agent cannot."""
    if not sys.stdin.isatty():
        print("this needs a person at the keyboard", file=sys.stderr)
        return False
    return input(f"{question} Type yes: ").strip().lower() == "yes"


def _secrets(*names: str) -> list[str]:
    """Values the person put into .env. An empty one means it is not set."""
    found = {name: os.environ.get(name, "") for name in names}
    if not all(found.values()) and (ROOT / ".env").exists():
        for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")
            if found.get(name.strip()) == "":
                found[name.strip()] = value.strip().strip("\"'")
    return list(found.values())


def _feeds() -> dict:
    """The price feeds for real stocks, by market, as far as the person has set them up."""
    from qtrader.feeds.upstox import Upstox
    from qtrader.feeds.us import UsData

    token = _secrets("UPSTOX_ANALYTICS_TOKEN")
    us = _secrets("ALPACA_KEY_ID", "ALPACA_SECRET_KEY", "SEC_CONTACT")
    return {
        "IN_NSE": Upstox(*token) if all(token) else None,
        "US_EQ": UsData(*us) if all(us) else None,
    }


def watch(options: argparse.Namespace) -> int:
    from qtrader.community.aitrader import AiTrader
    from qtrader.feeds.macro import Economy
    from qtrader.feeds.source import Prices
    from qtrader.feeds.upstox import Upstox
    from qtrader.harness.settings import load_community, load_watchlist
    from qtrader.research.results import Collector
    from qtrader.research.scan import Scanner
    from qtrader.trading.rulecheck import RuleCheck
    from qtrader.trading.upstox import TestDesk
    from qtrader.watch import run_forever

    print("watching prices, orders and stops. Leave this window open. Stop it with Ctrl+C.", flush=True)
    try:
        feeds = _feeds()
        prices = Prices(load_watchlist(HOME_CONFIG), feeds["IN_NSE"], Economy(), feeds["US_EQ"])
        [token] = _secrets("AI_TRADER_TOKEN")
        community = AiTrader(token, load_community(HOME_CONFIG).address) if token else None
        [test] = _secrets("UPSTOX_SANDBOX_TOKEN")
        [upstox] = _secrets("UPSTOX_ANALYTICS_TOKEN")
        scanner = Scanner(Upstox(upstox), HOME_CONFIG)  # daily prices are answered without a token too
        collector = Collector(Upstox(upstox)) if upstox else None  # company results need the token
        if not collector:
            print("company results are not collected: UPSTOX_ANALYTICS_TOKEN is not set", flush=True)
        desk = TestDesk(test) if test else None
        rules = RuleCheck(Upstox(upstox))  # the calendar and the list of stocks need no token
        return run_forever(prices, HOME, HOME_CONFIG, community, desk, scanner, collector, rules)
    except KeyboardInterrupt:
        print("stopped. Nothing guards your open trades until you start it again.")
        return 0


def practice(options: argparse.Namespace) -> int:
    from qtrader.feeds.upstox import FeedError
    from qtrader.trading.practice import progress, try_every_kind
    from qtrader.trading.upstox import TestDesk

    if options.orders:
        [token] = _secrets("UPSTOX_SANDBOX_TOKEN")
        if not token:
            print("put UPSTOX_SANDBOX_TOKEN in .env first. README.md says how to get it", file=sys.stderr)
            return 2
        try:
            for kind, accepted, answer in try_every_kind(TestDesk(token), datetime.now(UTC)):
                print(
                    f"{'accepted' if accepted else 'REFUSED '}  {kind}" + ("" if accepted else f": {answer}")
                )
        except (LookupError, FeedError) as error:
            print(error, file=sys.stderr)
            return 1
        print()
    with db.connect() as connection:
        found = progress(connection, HOME_CONFIG)
    for part in found["parts"]:
        print(f"{'done    ' if part['done'] else 'not yet '}  {part['what']}: {part['seen']}. {part['note']}")
    print("\nThis is practice. The desk trades on paper, and nothing here switches that.")
    return 0


def ready(options: argparse.Namespace) -> int:
    from qtrader.trading.ready import standing

    with db.connect() as connection:
        found = standing(connection, HOME_CONFIG, datetime.now(UTC))
    print(f"{found['done']} of {len(found['parts'])} points that code can check are done.\n")
    for part in found["parts"]:
        note = f". {part['note']}" if part["note"] else ""
        print(f"{'done    ' if part['done'] else 'not yet '}  {part['what']}: {part['seen']}{note}")
    print("\nOnly you can settle these, and code cannot see them:")
    for part in found["yours"]:
        print(f"  {part['what']}. {part['note']}")
    print("\nThe desk trades on paper. It has no switch for real money, and this list does not add one.")
    return 0


def scorecard(options: argparse.Namespace) -> int:
    from qtrader.feeds.upstox import FeedError
    from qtrader.trading import forward

    now = datetime.now(UTC)
    try:
        if options.start:
            forward.start(_feeds()["IN_NSE"], HOME_CONFIG, now)
        if options.stop and _ask("Stop the forward test? It cannot go on later."):
            print("stopped" if forward.stop(now) else "no test is running")
    except (forward.CannotStart, FeedError) as error:
        print(f"not started: {error}", file=sys.stderr)
        return 1
    with db.connect() as connection:
        found = forward.scorecard(connection, HOME_CONFIG, now)
    if found is None:
        print("no forward test yet. Start one with: uv run python -m qtrader scorecard --start")
        return 0
    trades = found["groups"][0]["trades"]
    print(f"{found['weeks']} of {found['weeks_needed']} weeks, {trades} of {found['closed_needed']} trades")
    print(f"the desk {found['desk_pct']}%, holding {found['fund']} {found['fund_pct']}%: {found['verdict']}")
    for group in found["groups"]:
        if group["trades"]:
            print(
                f"{group['name']}: {group['trades']} trades, {group['average_pct']}% on average after costs"
            )
    print(f"models: {found['models']}")
    return 0


def cycle(options: argparse.Namespace) -> int:
    from qtrader.harness.desk import Desk, Refused
    from qtrader.harness.runner import NotReady, Runner
    from qtrader.harness.settings import load_models

    run_on = options.on or load_models(HOME_CONFIG).run_on
    if run_on == "plan":
        print(ON_A_PLAN.format(folder=DESK, command="/cycle"))
        return 2
    try:
        runner = Runner(Desk(root=HOME, config=HOME_CONFIG))
        report = asyncio.run(
            runner.run_cycle(run_on, options.slot, lambda line: print(line, flush=True), options.symbol)
        )
    except (NotReady, Refused) as error:
        print(error, file=sys.stderr)
        return 2
    print((HOME / "briefs" / f"{report['cycle']}.md").read_text(encoding="utf-8"))
    return 0


def replay(options: argparse.Namespace) -> int:
    from qtrader.graph.replay import replay as play

    try:
        lines = play(options.cycle, HOME)
    except LookupError as error:
        print(error, file=sys.stderr)
        return 2
    for name, found in lines:
        print(f"{'same' if found == 'ok' else 'DIFFERENT'}  {name}" + ("" if found == "ok" else f": {found}"))
    return int(any(found != "ok" for _, found in lines))


def book(options: argparse.Namespace) -> int:
    from qtrader.harness.settings import home_market
    from qtrader.trading.overview import overview

    with db.connect() as connection:
        books = overview(connection, home_market(HOME_CONFIG), datetime.now(UTC))
    if books["books_open"]:
        print(f"equity {books['equity']}, cash {books['cash']}, all {books['money']}")
    else:
        print("the books are not open yet. The watch opens them when it first runs")
    if not books["watch_running"]:
        print("the watch is not running: nothing sends orders or guards stops")
    for reason in books["halts"]:
        print(f"HALTED: {reason}")
    for t in books["trades"]:
        price = f", bought at {t['average_price']}, now {t['price']}" if t["held"] else ""
        print(
            f"ticket {t['ticket']}: {t['symbol']} {t['status']}, holds {t['held']} of {t['quantity']}, "
            f"entry {t['entry']}, stop {t['stop']}, target {t['target']}{price}"
            + (f". {t['because']}" if "because" in t else "")
        )
    return 0


def approve(options: argparse.Namespace) -> int:
    from qtrader.harness.settings import home_market
    from qtrader.tools.bars import DataProblem
    from qtrader.trading import person, rates, tickets

    with db.connect() as connection:
        try:
            ticket = tickets.get_ticket(connection, options.ticket)
            home, currency = home_market(HOME_CONFIG), ticket["currency"]
            rate = rates.recent(connection, currency, home, datetime.now(UTC), HOME_CONFIG)
            value = ticket["quantity"] * ticket["entry"] * rate
            print(f"buy {ticket['quantity']} {ticket['symbol']} at up to {ticket['entry']:,.2f} {currency}")
            print(f"{value:,.2f} {home.currency}, simulated. It waits because: {ticket['problem']}")
            print(f"sells at {ticket['stop']:,.2f} (stop) or {ticket['target']:,.2f} (target)")
            if not _ask("Approve this trade?"):
                return 1
            person.approve(connection, HOME, HOME_CONFIG, options.ticket, datetime.now(UTC))
        except (LookupError, ValueError, DataProblem) as error:
            print(error, file=sys.stderr)
            return 1
    print("approved. The watch checks it once more and sends it.")
    return 0


def close(options: argparse.Namespace) -> int:
    from qtrader.trading import person

    found = person.close(options.symbol)
    print("the watch sells it as soon as the market is open" if found else "the desk has no open trade in it")
    return int(not found)


def halt(options: argparse.Namespace) -> int:
    from qtrader.trading import person

    person.halt(HOME)
    print("halted: no agent starts and no order goes out, not even a stop. End it with: resume")
    return 0


def resume(options: argparse.Namespace) -> int:
    from qtrader.trading import person

    now = datetime.now(UTC)
    with db.connect() as connection:
        halts = person.halted_because(connection, HOME, now)
    if not halts:
        print("nothing is halted")
        return 0
    for found in halts:
        print(f"halted: {found['reason']}")
    if not _ask("Start trading again?"):
        return 1
    person.resume(HOME, halts, now)
    print("trading may go on")
    return 0


def dashboard(options: argparse.Namespace) -> int:
    from qtrader.dashboard.server import run as serve

    try:
        serve(options.port, not options.no_browser)
    except KeyboardInterrupt:
        print("stopped")
    return 0


def give_pass(options: argparse.Namespace) -> int:
    from qtrader.office.door import make_pass

    try:
        number, key = make_pass(HOME_CONFIG, options.role, options.name, options.days, datetime.now(UTC))
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"pass {number} for {options.name}, with the rank of {options.role}, for {options.days} days:")
    print(f"  http://127.0.0.1:{options.port}/enter?key={key}")
    print("It is shown this once. It works on this computer only, while the dashboard runs, and it can only")
    print(f"look. End it at any moment: uv run python -m qtrader passes --end {number}")
    return 0


def show_passes(options: argparse.Namespace) -> int:
    from qtrader.office.door import end_pass, passes
    from qtrader.office.reports import DOOR

    now = datetime.now(UTC)
    if options.end:
        try:
            end_pass(options.end, now)
        except LookupError as error:
            print(error, file=sys.stderr)
            return 1
        print(f"pass {options.end} has ended")
        return 0
    with db.connect(role=DOOR) as connection:
        found = passes(connection, now)
    for p in found:
        state = f"works until {p['expires_at']:%d %b %Y}" if p["works"] else "has ended"
        print(f"{p['id']:4}  {p['role']:18} {p['given_to']:24} {state}")
    if not found:
        print("you have given no pass")
    return 0


def change(options: argparse.Namespace) -> int:
    """Show one change, or have the tech team work on a request without Claude Code."""
    from qtrader.changes.files import Workcopy
    from qtrader.harness.desk import Desk, Refused
    from qtrader.harness.runner import NotReady, Runner
    from qtrader.harness.settings import load_models

    if options.request and re.fullmatch(r"CH-\d{4}-\d{4,}", options.request):
        with db.connect() as connection:
            query = "SELECT * FROM ops.changes WHERE id = %s"
            row = connection.execute(query, (options.request,)).fetchone()
            if row is None:
                print(f"there is no change {options.request}", file=sys.stderr)
                return 1
            diff = Workcopy(row["id"], CODE).diff(connection)
        print(f"{row['id']}, {row['status'].replace('_', ' ')}\nyou asked: {row['request']}")
        print(f"{row['problem'] or row['summary'] or ''}\n\n{diff}")
        return 0
    run_on = options.on or load_models(HOME_CONFIG).run_on
    if run_on == "plan":
        print(ON_A_PLAN.format(folder=DESK, command=f"/change {options.request or ''}".rstrip()))
        return 2
    try:
        runner = Runner(Desk(root=HOME, config=HOME_CONFIG))
        report = asyncio.run(runner.run_change(options.request, run_on, lambda line: print(line, flush=True)))
    except (NotReady, Refused) as error:
        print(error, file=sys.stderr)
        return 2
    print(f"{report['change']}: {report['status']}. {report['problem'] or report['what']}\n{report['next']}")
    return 0


def study(options: argparse.Namespace) -> int:
    from qtrader.harness.desk import Desk, Refused
    from qtrader.harness.runner import NotReady, Runner
    from qtrader.harness.settings import load_models

    run_on = options.on or load_models(HOME_CONFIG).run_on
    if run_on == "plan":
        print(ON_A_PLAN.format(folder=DESK, command="/study"))
        return 2
    try:
        runner = Runner(Desk(root=HOME, config=HOME_CONFIG))
        report = asyncio.run(runner.run_study(run_on, lambda line: print(line, flush=True)))
    except (NotReady, Refused) as error:
        print(error, file=sys.stderr)
        return 2
    print(f"{report['study']}: {report['status']}. {report['problem'] or report['what']}")
    for tried in report["tried"]:
        print(f"  {tried['model']} on {tried['question']}: " + ("; ".join(tried["failed"]) or "passed"))
    print(report["next"])
    return 0


def community(options: argparse.Namespace) -> int:
    from qtrader.harness.desk import Desk, Refused
    from qtrader.harness.runner import NotReady, Runner
    from qtrader.harness.settings import load_models

    run_on = options.on or load_models(HOME_CONFIG).run_on
    if run_on == "plan":
        print(ON_A_PLAN.format(folder=DESK, command="/community"))
        return 2
    try:
        runner = Runner(Desk(root=HOME, config=HOME_CONFIG))
        report = asyncio.run(runner.run_community(run_on, lambda line: print(line, flush=True)))
    except (NotReady, Refused) as error:
        print(error, file=sys.stderr)
        return 2
    print(
        f"{report['community']}: {report['status']}. {report['problem'] or report['read']}\n{report['next']}"
    )
    return 0


def security(options: argparse.Namespace) -> int:
    from qtrader.harness.desk import Desk, Refused
    from qtrader.harness.runner import NotReady, Runner
    from qtrader.harness.settings import load_models

    run_on = options.on or load_models(HOME_CONFIG).run_on
    if run_on == "plan":
        print(ON_A_PLAN.format(folder=DESK, command="/security"))
        return 2
    try:
        runner = Runner(Desk(root=HOME, config=HOME_CONFIG))
        report = asyncio.run(runner.run_security(run_on, lambda line: print(line, flush=True)))
    except (NotReady, Refused) as error:
        print(error, file=sys.stderr)
        return 2
    print(f"{report['security']}: {report['status']}. {report['problem'] or report['summary']}")
    for c in report["failed_checks"] + report["could_not_be_checked"]:
        print(f"\n{c['check']}: {'no' if c['passed'] is False else 'not checked'}. {c['seen']}")
    for f in report["findings"]:
        print(f"\n{f['severity']}: {f['title']} ({f['file']})\n  how: {f['abuse']}\n  fix: {f['fix']}")
    print(f"\n{report['limits']}\n{report['next']}")
    return 0 if report["status"] == "done" else 1


def research(options: argparse.Namespace) -> int:
    from qtrader.harness.desk import Desk, Refused
    from qtrader.harness.runner import NotReady, Runner
    from qtrader.harness.settings import load_models

    run_on = options.on or load_models(HOME_CONFIG).run_on
    if run_on == "plan":
        print(ON_A_PLAN.format(folder=DESK, command="/research"))
        return 2
    try:
        runner = Runner(Desk(root=HOME, config=HOME_CONFIG))
        report = asyncio.run(runner.run_research(run_on, lambda line: print(line, flush=True)))
    except (NotReady, Refused) as error:
        print(error, file=sys.stderr)
        return 2
    print(f"{report['research']}: {report['status']}. {report['problem'] or report['summary']}")
    for o in report["options"]:
        print(f"\n{o['symbol']} ({o['sector']}), {o['price']}\n  for: {o['why']}\n  against: {o['against']}")
        print(f"  wait for: {o['wait_for']}")
    print(f"\n{report['caution']}\n{report['next']}")
    return 0


def review(options: argparse.Namespace) -> int:
    from qtrader.harness.desk import Desk, Refused
    from qtrader.harness.runner import NotReady, Runner
    from qtrader.harness.settings import load_models

    run_on = options.on or load_models(HOME_CONFIG).run_on
    if run_on == "plan":
        print(ON_A_PLAN.format(folder=DESK, command="/review"))
        return 2
    try:
        runner = Runner(Desk(root=HOME, config=HOME_CONFIG))
        report = asyncio.run(runner.run_review(run_on, lambda line: print(line, flush=True)))
    except (NotReady, Refused) as error:
        print(error, file=sys.stderr)
        return 2
    print(f"{report['review']}: {report['status']}. {report['problem'] or report['summary']}")
    for t in report["trades"]:
        print(f"\n{t['decision'].upper()} {t['symbol']}, {t['gain_pct']:+.2f}%\n  why: {t['why']}")
        print(f"  changed: {'; '.join(t['changed'])}\n  wrong if: {t['wrong_if']}")
    print(f"\n{report['caution']}\n{report['next']}")
    return 0


def simulate(options: argparse.Namespace) -> int:
    """Pretend money on real prices: start it, move it on to the newest close, or end it."""
    from qtrader.feeds.upstox import FeedError
    from qtrader.simulation import run as simulation
    from qtrader.simulation import show
    from qtrader.simulation.ranking import CannotAnswer

    now = datetime.now(UTC)
    try:
        if options.stop:
            print("the simulation has ended" if simulation.stop(now) else "no simulation is under way")
            return 0
        if options.wider:
            from qtrader.simulation import wider

            wider.add(HOME_CONFIG, lambda: datetime.now(UTC), say=lambda line: print(line, flush=True))
        if options.amount is not None:
            simulation.begin(HOME_CONFIG, options.amount, now)
        simulation.work(HOME_CONFIG, now, say=lambda line: print(line, flush=True))
    except simulation.Busy as busy:
        print(busy)
        return 0
    except (simulation.CannotSimulate, CannotAnswer, FeedError) as error:
        print(error, file=sys.stderr)
        return 1
    with db.connect() as connection:
        found = show.page(connection, now)
    for leg, title in (("replay", "the past two years, played day by day"), ("live", "since the start")):
        print(f"\n{title}:")
        for a in found[leg]["accounts"]:
            beats = "" if a["beats_pct"] is None else f", better than {a['beats_pct']:.0f}% of random choices"
            print(f"  {a['account']:9} {a['worth']:>12}  {a['gain_pct']:+7.2f}%{beats}")
    print("\nPretend money. The Simulation page of the dashboard shows it all.")
    return 0


def simulation_team(options: argparse.Namespace) -> int:
    from qtrader.harness.desk import Desk, Refused
    from qtrader.harness.runner import NotReady, Runner

    try:
        runner = Runner(Desk(root=HOME, config=HOME_CONFIG))
        report = asyncio.run(runner.run_simulation(options.on, lambda line: print(line, flush=True)))
    except (NotReady, Refused) as error:
        print(error, file=sys.stderr)
        return 2
    print(f"{report['status']}. {report['problem'] or report['summary']}")
    for kind in ("buys", "sells"):
        for t in report[kind]:
            print(f"  {kind[:-1]} {t['symbol']}: {t['why']}")
    print(f"\n{report['caution']}\n{report['next']}")
    return 0


def _has_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def team(options: argparse.Namespace) -> int:
    """Run one team in this terminal, unless the desk is halted or that team is already running."""
    try:
        return _run_team(TEAMS[options.name], options.request, options.on)
    except KeyboardInterrupt:
        print("stopped. Start the team again to go on with unfinished work.")
        return 130


def _run_team(chosen: Team, request: str | None, on: str | None) -> int:
    from qtrader.harness.settings import load_models

    if request and chosen.name != "tech":
        print('only the tech team takes a request: team tech "what should change"', file=sys.stderr)
        return 2
    run_on = on or load_models(HOME_CONFIG).run_on
    program = None
    if run_on == "plan":
        if not _has_terminal():
            print("this needs a person at the keyboard", file=sys.stderr)
            return 2
        program = shutil.which("claude")
        if program is None:
            print("the claude command was not found\n", file=sys.stderr)
            print(ON_A_PLAN.format(folder=DESK, command=chosen.command))
            return 2
        if request and program.lower().endswith((".cmd", ".bat")):
            # Windows would read characters such as & and % in the request as commands.
            print(
                "this installation of Claude Code cannot take the request from here. Run "
                "`uv run python -m qtrader team tech` without it, and type the request in the window",
                file=sys.stderr,
            )
            return 2
    with ExitStack() as held:  # keeps the team's place until the team has ended
        try:
            if not held.enter_context(db.only_one(f"team {chosen.name}")):
                print(f"{chosen.title}: already running in another window", file=sys.stderr)
                return 2
            if _must_not_start(chosen):
                return 2
        except psycopg.OperationalError:
            print(
                "the database cannot be reached, so halts cannot be checked. The team was not started",
                file=sys.stderr,
            )
            return 2
        if program:
            return run_claude(program, f"{chosen.command} {request or ''}".rstrip())
        run_here = {
            "trading": cycle,
            "review": review,
            "ideas": research,
            "simulation": simulation_team,
            "tech": change,
            "security": security,
            "models": study,
            "community": community,
        }[chosen.name]
        return run_here(argparse.Namespace(on=run_on, slot=None, symbol=None, request=request))


def _must_not_start(chosen: Team) -> bool:
    """Say why the team may not start now. Any halt is a reason, and so is the same team at work."""
    from qtrader.trading import person

    with db.connect() as connection:
        halts = person.halted_because(connection, HOME, datetime.now(UTC))
        working = is_working(connection, chosen)
    for found in halts:
        print(f"halted: {found['reason']}", file=sys.stderr)
    if halts:
        print("no team starts during a halt. End it with: uv run python -m qtrader resume", file=sys.stderr)
    elif working:
        print(f"{chosen.title}: already working", file=sys.stderr)
    return bool(halts or working)


def posts(options: argparse.Namespace) -> int:
    """Show each post that waits, exactly as it would go out, and ask."""
    from qtrader.community import posts as drafts
    from qtrader.harness.material import page_hash

    with db.connect() as connection:
        waiting = drafts.waiting(connection)
    if not waiting:
        print("no post waits for you")
    for post in waiting:
        body = drafts.payload(post)
        print(f"\n--- post {post['id']}, a {post['kind']}. Reviewed: {post['note']}")
        print("\n".join(f"{name}: {value}" for name, value in body.items()))
        yes = _ask("\nPost this on AI-Trader, where everyone can read it?")
        if not yes and not _ask("Refuse it for good? Otherwise it keeps waiting."):
            continue
        drafts.decide(post["id"], yes, page_hash(body), datetime.now(UTC))
        print("approved. The watch sends it." if yes else "refused. It will not be posted.")
    return 0


def copy(options: argparse.Namespace) -> int:
    from qtrader.community import leaders
    from qtrader.risk.engine import trim

    now = datetime.now(UTC)
    if options.signal is None:
        with db.connect() as connection:
            buys = leaders.recent_buys(connection, HOME_CONFIG, now)
        for b in buys:
            verdict = (b["score"] or {}).get("verdict", "not judged yet")
            print(f"{b['signal']}: {b['name']} bought {b['symbol']} at {trim(b['price'])}, {verdict}")
            print(f"    {'cannot be copied: ' + b['not_now'] if b['not_now'] else 'can be copied'}")
        if not buys:
            print("no recent purchases by others are known")
        return 0
    try:
        buy = leaders.ask_for_copy(HOME_CONFIG, options.signal, now)
    except (LookupError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    print(f"the next cycle looks at {buy['symbol']}. It still has to pass every check of the desk.")
    return 0


def website(options: argparse.Namespace) -> int:
    from qtrader.dashboard.site import build, serve

    with db.connect() as connection:
        folder, whole = build(connection, HOME, HOME_CONFIG, CODE, datetime.now(UTC))
    print(
        f"made {folder} from {whole['closed']} closed trades" + (", some made up" if whole["made_up"] else "")
    )
    print(f"preview, on this computer only: http://127.0.0.1:{options.port}/  Stop it with Ctrl+C.")
    try:
        serve(folder, options.port)
    except KeyboardInterrupt:
        print("stopped. Nothing was published.")
    return 0


def release(options: argparse.Namespace) -> int:
    from qtrader.changes.release import CannotRelease
    from qtrader.dashboard.controls import release_by_person

    if change(argparse.Namespace(request=options.change, on=None)):
        return 1
    if not _ask("\nIs every line above what you want? If it has code in it, every test runs first."):
        return 1
    try:
        print(release_by_person(options.change, CODE, datetime.now(UTC)))
    except (LookupError, CannotRelease) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


def refuse(options: argparse.Namespace) -> int:
    from qtrader.changes.release import CannotRelease
    from qtrader.changes.release import refuse as refuse_change

    try:
        with db.connect() as connection:
            refuse_change(connection, options.change, datetime.now(UTC))
    except (LookupError, CannotRelease) as error:
        print(error, file=sys.stderr)
        return 1
    print("refused. Nothing was changed.")
    return 0


def rollback(options: argparse.Namespace) -> int:
    from qtrader.changes.release import CannotRelease, roll_back

    try:
        with db.connect() as connection:
            print("rolled back: " + ", ".join(roll_back(connection, options.change, CODE, datetime.now(UTC))))
    except (LookupError, CannotRelease) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


def add_stock(options: argparse.Namespace) -> int:
    from qtrader.feeds.source import NO_KEY
    from qtrader.feeds.source import add_stock as add
    from qtrader.feeds.upstox import FeedError
    from qtrader.harness.settings import add_to_watchlist

    symbol, code = options.symbol.upper(), options.market.upper()
    feed = _feeds().get(code)
    if feed is None:
        print(
            f"{NO_KEY.get(code, 'there is no price feed for ' + code)}. README.md says how.", file=sys.stderr
        )
        return 2
    try:
        stock = add(feed, code, symbol, datetime.now(UTC))
    except FeedError as error:
        print(error, file=sys.stderr)
        return 1
    add_to_watchlist(code, symbol, HOME_CONFIG)
    print(f"{symbol}: {stock['name']}, {stock['sector'] or 'no sector given'}, {stock['bars']} daily bars")
    print("it is on the watchlist. Restart the watch and Claude Code's desk window to use it.")
    return 0


def run(options: argparse.Namespace) -> int:
    from qtrader.harness.desk import Desk
    from qtrader.harness.runner import NotReady, Runner
    from qtrader.harness.settings import load_models

    run_on = options.on or load_models().run_on
    if run_on == "plan":
        print(ON_A_PLAN.format(folder=DESK, command=f"/analyse {options.symbol}"))
        return 2
    try:
        work = Runner(Desk()).run(options.role, options.market, options.symbol, options.instructions, run_on)
        result = asyncio.run(work)
    except NotReady as error:
        print(error, file=sys.stderr)
        return 2
    print(f"{result.task_id}: {result.status}, answers: {result.attempts}, cost: ${result.cost_usd:.4f}")
    print(result.problem or result.handoff.read_text(encoding="utf-8"))
    return int(result.status == "blocked")


async def _desk_tools() -> list[str]:
    """Start the desk's tools the way Claude Code will, and ask what they are."""
    from mcp import ClientSession, StdioServerParameters, stdio_client

    entry = json.loads((DESK / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["desk"]
    arguments = [a.replace("${CLAUDE_PROJECT_DIR:-.}", str(DESK)) for a in entry["args"]]
    server = StdioServerParameters(command=entry["command"], args=arguments, cwd=DESK)
    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        return [tool.name for tool in (await session.list_tools()).tools]


def setup(options: argparse.Namespace) -> int:
    migrate(options)
    demo_data(options)
    print("starting the desk's tools once, which is slow the first time...")
    print(f"the desk's tools work: {len(asyncio.run(_desk_tools()))} found")
    print()
    print(ON_A_PLAN.format(folder=DESK, command="/cycle"))
    print(
        "\nA cycle needs the watch. Start it in a terminal and leave it open: uv run python -m qtrader watch"
    )
    return 0


def audit(options: argparse.Namespace) -> int:
    with db.connect() as connection:
        broken = connection.execute("SELECT audit.first_broken() AS id").fetchone()["id"]
        count = connection.execute("SELECT count(*) AS n FROM audit.events").fetchone()["n"]
    print(f"{count} events, " + ("intact" if broken is None else f"broken from event {broken}"))
    return int(broken is not None)


def _amount(text: str) -> Decimal:
    try:
        value = Decimal(text.replace(",", "").replace("₹", ""))
    except InvalidOperation:
        value = Decimal("NaN")
    if not value.is_finite():
        raise argparse.ArgumentTypeError(f"{text} is not an amount of money")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(prog="qtrader")
    commands = parser.add_subparsers(required=True, metavar="command")

    def add(name: str, action, text: str) -> argparse.ArgumentParser:
        command = commands.add_parser(name, help=text)
        command.set_defaults(action=action)
        return command

    add("setup", setup, "get everything ready, and show how to start")
    add("migrate", migrate, "create or update the database")
    add("markets", show_markets, "show each market, its hours and what it still needs")
    add("demo-data", demo_data, "store two made-up stocks, DEMO and DEMOUP")
    add("audit", audit, "check that the audit trail is intact")
    add("watch", watch, "send approved orders and guard open trades. Leave it running")
    add("book", book, "show the money, the trades and what waits for you")
    add("approve", approve, "approve a trade that waits for you").add_argument("ticket", type=int)
    add("close", close, "sell a stock the desk holds, as soon as the market is open").add_argument("symbol")
    add("halt", halt, "stop everything now")
    pages = add("dashboard", dashboard, "show the desk in your browser. Leave it running")
    pages.add_argument("--port", type=int, default=8700, help="the controls use the next one")
    pages.add_argument("--no-browser", action="store_true", help="only print the links")
    guest = add("pass", give_pass, "let somebody else see the website with the rank of one employee")
    guest.add_argument("role", help="whose rank, for example ceo or research-head")
    guest.add_argument("name", help="who gets it")
    guest.add_argument("--days", type=int, default=7)
    guest.add_argument("--port", type=int, default=8700, help="the port the dashboard uses")
    given = add("passes", show_passes, "show the passes you gave, or end one")
    given.add_argument("--end", type=int, metavar="NUMBER")
    asked = add("change", change, "show a change, or have the tech team work on one without Claude Code")
    asked.add_argument("request", nargs="?", help="a change's number, or what should change")
    asked.add_argument("--on", choices=["plan", "local", "api"])
    models = add("study", study, "have the model team look for a better prediction model")
    models.add_argument("--on", choices=["plan", "local", "api"])
    talk = add("community", community, "have the community team read AI-Trader and draft posts")
    talk.add_argument("--on", choices=["plan", "local", "api"])
    ideas = add("research", research, "have the research team present stocks from the market scan")
    ideas.add_argument("--on", choices=["plan", "local", "api"])
    again = add("review", review, "have the desk look again at the trades it holds, and say keep or sell")
    again.add_argument("--on", choices=["plan", "local", "api"])
    pretend = add("simulate", simulate, "trade pretend money on real prices, and see how the models do")
    pretend.add_argument("--amount", type=_amount, help="start one with this many rupees, such as 10000")
    pretend.add_argument("--stop", action="store_true", help="end the one that is under way")
    pretend.add_argument(
        "--wider",
        action="store_true",
        help="add an account that chooses among the 1,000 most traded companies",
    )
    one = add("team", team, "run one team in this terminal: " + ", ".join(TEAMS))
    one.formatter_class = argparse.RawDescriptionHelpFormatter
    one.description = "Run one team in this terminal. On a Claude plan it opens Claude Code.\n\n" + "\n".join(
        f"  {t.name:10} {t.title}. {t.what}" for t in TEAMS.values()
    )
    one.add_argument("name", choices=list(TEAMS))
    one.add_argument("request", nargs="?", help="what should change, for the tech team only")
    one.add_argument("--on", choices=["plan", "local", "api"], help="default: run_on in config/models.yaml")
    safety = add("security", security, "have the security team audit the whole desk")
    safety.add_argument("--on", choices=["plan", "local", "api"])
    add("posts", posts, "read each post that waits for you, and approve or refuse it")
    copied = add("copy", copy, "show what others bought, or have the next cycle look at one of those trades")
    copied.add_argument("signal", nargs="?", type=int, help="its number in the list")
    site = add("website", website, "make the public website from closed trades and show it on this computer")
    site.add_argument("--port", type=int, default=8702)
    test = add("scorecard", scorecard, "compare the desk with holding the market, in a forward test")
    test.add_argument("--start", action="store_true", help="begin the test with today's books")
    test.add_argument("--stop", action="store_true")
    add("ready", ready, "show what still stands between the desk and real money")
    tried = add("practice", practice, "show how the practice run with Upstox is going")
    tried.add_argument(
        "--orders", action="store_true", help="try every kind of order in its test environment"
    )
    add("release", release, "read a change, and put it live").add_argument("change")
    add("refuse", refuse, "end a change without using it").add_argument("change")
    add("rollback", rollback, "take a released change out again").add_argument("change")
    add("resume", resume, "end a halt")
    stock = add("add-stock", add_stock, "add a real stock. Needs the free key of its market's price feed")
    stock.add_argument("symbol")
    stock.add_argument("--market", default="IN_NSE", help="IN_NSE or US_EQ")
    add("replay", replay, "play a finished cycle again and compare every step").add_argument("cycle")
    whole = add("cycle", cycle, "run a trading cycle on a local model or the API")
    whole.add_argument("--on", choices=["plan", "local", "api"], help="default: run_on in config/models.yaml")
    whole.add_argument("--symbol", type=str.upper, help="the stock to study. Without it the CEO chooses")
    whole.add_argument("--slot", help="the scheduled time it belongs to. The watch fills this in")
    bars = add("import-bars", import_bars, "store daily prices from a CSV file")
    bars.add_argument("file", type=Path)
    bars.add_argument("--symbol", required=True)
    bars.add_argument("--name")
    bars.add_argument("--series", default="EQ")
    bars.add_argument("--market", default="IN_NSE")
    agent = add("run", run, "run one agent on one stock")
    agent.add_argument("--on", choices=["plan", "local", "api"], help="default: run_on in config/models.yaml")
    agent.add_argument("role")
    agent.add_argument("symbol")
    agent.add_argument("--market", default="IN_NSE")
    agent.add_argument("--instructions", default="Give your view for the next 5 to 20 sessions.")
    options = parser.parse_args()
    try:
        return options.action(options)
    except price_history.DataProblem as problem:
        print(problem, file=sys.stderr)
        return 1
    except (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn):
        print("the database is older than this code. Run: uv run python -m qtrader setup", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
