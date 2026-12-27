"""Runs a trading cycle: says which agents are needed next, feeds their answers in, and writes the report.

It never starts an agent itself. On a Claude plan, Claude Code asks for the next step through the desk's
tools. For local models and the API, the runner asks. If the program stops, the next one goes on where it was.
"""

from __future__ import annotations

import os

os.environ["LANGSMITH_TRACING"] = "false"  # nothing about the desk is sent to LangChain's own service

from datetime import timedelta  # noqa: E402
from typing import Any  # noqa: E402

import psycopg  # noqa: E402
from langgraph.checkpoint.postgres import PostgresSaver  # noqa: E402
from langgraph.types import Command  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

from qtrader import db  # noqa: E402
from qtrader.community import leaders  # noqa: E402
from qtrader.graph import flow  # noqa: E402
from qtrader.graph.services import LiveServices  # noqa: E402
from qtrader.harness.desk import Desk, Preparing, Refused, Task  # noqa: E402
from qtrader.harness.settings import RunOn, load_watchlist  # noqa: E402
from qtrader.trading import forward, ledger  # noqa: E402
from qtrader.watch import is_running  # noqa: E402

START = (
    "Start each of these agents now, all at once, each with exactly its message. "
    "When all of them have ended, call next_step."
)
MOST_COPIES = 2  # trades of others in one cycle. They come before the desk's own ideas
REPORT = "The cycle is over. Tell the user what happened, using only this report."


def step_key(step: dict[str, Any]) -> str:
    return f"{step['role']}:{step['symbol']}:{step['round']}"


class Conductor:
    def __init__(self, desk: Desk):
        self.desk = desk
        self.services = LiveServices(desk, load_watchlist(desk.config))
        self.cycle: dict[str, Any] | None = None
        self._held: psycopg.Connection | None = None
        self._graph: Any = None

    # --- starting and ending ----------------------------------------------

    def start(self, run_on: RunOn, slot: str | None = None, symbol: str | None = None) -> dict[str, Any]:
        """Begin a cycle, or go on with one from today that was cut off. `symbol` is the person's choice."""
        if self.cycle:
            self._same_stock(symbol)
            return self.next()
        if self.desk.halted:
            raise Refused("the desk is halted")
        with db.connect() as connection:
            if not is_running(connection, self.desk.clock()):
                raise Refused(
                    "the desk's watch is not running, so nothing could send an order or guard a stop. "
                    "Ask the user to run this in a terminal in the QTrader folder and leave it open: "
                    "uv run python -m qtrader watch"
                )
        self._hold()
        try:
            self.services.watchlist = load_watchlist(self.desk.config)  # it may have grown meanwhile
            self.cycle = self._unfinished(run_on)
            self._same_stock(symbol)
            self.cycle = self.cycle or self._new(run_on, slot, symbol)
            if not self._graph.get_state(self._config).created_at:
                self._graph.invoke({"cycle_id": self.cycle["id"]}, self._config, durability="sync")
            return self.next()
        except BaseException:
            self._release()
            raise

    def _same_stock(self, symbol: str | None) -> None:
        if self.cycle and symbol and self.cycle["wanted"] != symbol:
            raise Refused(
                f"{self.cycle['id']} from today is not finished. Go on with it first, by asking for a cycle "
                f"without a stock. After that, ask for {symbol} again"
            )

    def _fetch(self, connection: psycopg.Connection, symbol: str) -> None:
        """Ask the watch for a stock that is not on the watchlist. It must be on the public list we scan."""
        listed = connection.execute("SELECT 1 FROM research.stocks WHERE symbol = %s", (symbol,)).fetchone()
        if not listed:
            raise Refused(
                f"{symbol} is not on the watchlist or on the list the desk scans. To add another stock, the "
                f"user runs: uv run python -m qtrader add-stock {symbol}"
            )
        last = connection.execute(
            "SELECT * FROM research.wanted WHERE symbol = %s ORDER BY id DESC LIMIT 1", (symbol,)
        ).fetchone()
        now = self.desk.clock()
        if last and last["problem"] and now - last["done_at"] < timedelta(minutes=2):
            raise Refused(f"{symbol} could not be fetched: {last['problem']}")
        if not last or last["done_at"]:
            connection.execute(
                "INSERT INTO research.wanted (symbol, asked_at) VALUES (%s, %s)", (symbol, now)
            )
            connection.commit()
        raise Preparing(f"the watch is fetching prices, news and figures for {symbol}. Ask again in a minute")

    def _hold(self) -> None:
        """Only one program may run cycles. The database frees the place if this program dies."""
        held = psycopg.connect(
            db.database_url(), autocommit=True, row_factory=dict_row, options="-c search_path=graph"
        )
        held.execute("SET ROLE qtrader_app")
        if not held.execute("SELECT pg_try_advisory_lock(7300006) AS mine").fetchone()["mine"]:
            held.close()
            raise Refused("another window is running a trading cycle right now")
        self._held = held
        self._graph = flow.build(self.services, PostgresSaver(held))

    def _release(self) -> None:
        if self._held:
            self._held.close()
        self._held = self._graph = self.cycle = None

    @property
    def _config(self) -> dict[str, Any]:
        return {"configurable": {"thread_id": self.cycle["id"]}}

    def _unfinished(self, run_on: RunOn) -> dict[str, Any] | None:
        with db.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM desk.cycles WHERE status = 'running' ORDER BY started_at DESC"
            ).fetchall()
            today = (r for r in rows if r["started_at"] >= self.desk.today() and r["flow"] == flow.VERSION)
            keep = next(today, None)
            for row in rows:
                if row is not keep:
                    connection.execute(
                        "UPDATE desk.cycles SET status = 'stopped', finished_at = %s WHERE id = %s",
                        (self.desk.clock(), row["id"]),
                    )
        return keep and keep | {"run_on": run_on}

    def _new(self, run_on: RunOn, slot: str | None, symbol: str | None = None) -> dict[str, Any]:
        now, left = self.desk.clock(), self.desk.runs_left(run_on)
        for_ideas = left - flow.RUNS_PER_CYCLE
        if for_ideas < flow.RUNS_PER_IDEA:
            needed = flow.RUNS_PER_IDEA + flow.RUNS_PER_CYCLE
            raise Refused(f"a cycle can need {needed} agent runs, and only {left} are left today")
        with db.connect() as connection:
            if symbol and not any(symbol in stocks for stocks in self.services.watchlist.values()):
                self._fetch(connection, symbol)
            each = len(flow.AFTER_PROPOSAL)
            most = min(MOST_COPIES, (for_ideas - flow.RUNS_PER_IDEA) // each)
            copies = leaders.waiting_copies(connection, self.desk.config, now)[:most]
            for_picks = for_ideas - len(copies) * each
            picks = min(self.desk.settings.ideas_per_cycle, for_picks // flow.RUNS_PER_IDEA)
            good, left_out = self.services.candidates(connection)
            if symbol and symbol in left_out:
                raise Refused(f"{symbol} cannot be studied now. {left_out[symbol]}")
            if not good and not copies and not self.services.back_office(connection):
                reasons = "; ".join(f"{symbol}: {why}" for symbol, why in left_out.items())
                raise Refused(f"no stock on the watchlist can be studied now. {reasons}")
            if slot and connection.execute("SELECT 1 FROM desk.cycles WHERE slot = %s", (slot,)).fetchone():
                raise Refused(f"the cycle for {slot} has already been run")
            number = connection.execute("SELECT nextval('desk.cycle_number') AS n").fetchone()["n"]
            cycle_id = f"C-{now.astimezone(self.desk.home.tz):%Y}-{number:04d}"
            row = connection.execute(
                "INSERT INTO desk.cycles (id, run_on, slot, picks, started_at, flow, with_models, wanted) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING *",
                (
                    cycle_id,
                    run_on,
                    slot,
                    picks,
                    now,
                    flow.VERSION,
                    forward.shows_models(connection, cycle_id),
                    symbol,
                ),
            ).fetchone()
            leaders.take(connection, copies, cycle_id)
            db.record_event(connection, "conductor", "cycle.started", {"cycle": cycle_id, "slot": slot})
        return row

    # --- the steps --------------------------------------------------------

    def next(self) -> dict[str, Any]:
        """Take in the answers that are ready, then name the agents to start, or give the report."""
        if not self.cycle:
            raise Refused("no trading cycle is running. Use start_cycle.")
        try:
            return self._next()
        except psycopg.OperationalError as error:
            self._release()
            raise Refused("the database was lost for a moment. Use start_cycle to go on.") from error

    def _next(self) -> dict[str, Any]:
        with self.desk._lock:
            while pending := self._graph.get_state(self._config).interrupts:
                answers, tasks = {}, []
                for item in pending:
                    task = self._task_for(item.value)
                    if isinstance(task, Task) and task.status == "running":
                        tasks.append(task)
                    else:
                        answers[item.id] = self.desk.answer(task if isinstance(task, str) else task.id)
                if not answers:
                    agents = [self.desk.order(t) for t in tasks]
                    return {"cycle": self.cycle["id"], "do": START, "agents": agents}
                self._graph.invoke(Command(resume=answers), self._config, durability="sync")
            return self._finish()

    def _task_for(self, step: dict[str, Any]) -> Task | str:
        key = step_key(step)

        def start() -> Task:
            market = self.desk.home if step["symbol"] == "DESK" else self.services.market_of(step["symbol"])
            return self.desk.open_task(
                step["role"], market, step["symbol"], "", self.cycle["run_on"],
                lambda connection: self.services.material(connection, step | {"cycle": self.cycle}),
                self.cycle["id"], key,
            )  # fmt: skip

        return self.desk.step_task("cycle_id", self.cycle["id"], key, start)

    # --- the report -------------------------------------------------------

    def _finish(self) -> dict[str, Any]:
        state, now = self._graph.get_state(self._config).values, self.desk.clock()
        outcomes, opening, incident = state.get("outcomes") or {}, state["opening"], state.get("incident")
        if "plan" in state:
            plan = state["plan"]
        elif incident:
            said = incident.get("view") or {}
            why = (
                f"{said['cause']}. {said['explanation']} Next: {said['next_step']}"
                if said
                else (f"nobody could explain it: {incident['problem']}")
            )
            plan = {"status": "stopped", "problem": f"our books and the broker's differ. {why}"}
        else:
            why = "; ".join(opening["problems"]) or f"nothing to study. {opening['nothing_to_study']}"
            plan = {"status": "stopped", "problem": why}
        with db.connect() as connection:
            book = ledger.load_book(connection, self.desk.home, now)
            stocks = connection.execute(
                "SELECT symbol FROM market.instruments WHERE is_synthetic AND symbol = ANY(%s)",
                (list(outcomes),),
            ).fetchall()
            report = {
                "cycle": self.cycle["id"],
                "ended": now.astimezone(self.desk.home.tz).isoformat(timespec="minutes"),
                "picked": [p["symbol"] for p in plan["view"]["picks"]] if "view" in plan else [],
                "reason": plan["view"]["reason"] if "view" in plan else plan["problem"],
                "economy": self._economy(state.get("macro")),
                "outcomes": outcomes,
                "copied_from_others": {s: c["trader"] for s, c in opening["copies"].items()},
                "trades_reviewed": (state.get("review") or {}).get("tickets", []),
                "made_up_stocks": [row["symbol"] for row in stocks],
                "equity": f"{book.equity:,.2f} {self.desk.home.currency}, simulated",
                "live_trades": book.live_symbols,
                "halts": book.halts,
            }
            reviewed = opening["nothing_to_study"] and not opening["problems"] and not incident
            status = "done" if plan["status"] == "ready" or reviewed else "stopped"
            connection.execute(
                "UPDATE desk.cycles SET status = %s, report = %s, finished_at = %s WHERE id = %s",
                (status, Jsonb(report), now, self.cycle["id"]),
            )
            ended = {"cycle": self.cycle["id"], "outcomes": {s: o["result"] for s, o in outcomes.items()}}
            db.record_event(connection, "conductor", f"cycle.{status}", ended)
        self._write_brief(report)
        self._release()
        return {"cycle": report["cycle"], "do": REPORT, "report": report}

    @staticmethod
    def _economy(macro: dict[str, Any] | None) -> str:
        if macro is None:
            return "not looked at"
        return macro["view"]["summary"] if macro["status"] == "ready" else f"missing: {macro['problem']}"

    def _write_brief(self, report: dict[str, Any]) -> None:
        lines = [f"# {report['cycle']}, {report['ended'][:16].replace('T', ' ')}", ""]
        lines += [
            f"Paper trading. Equity {report['equity']}.",
            "",
            report["reason"],
            "",
            f"Economy: {report['economy']}",
            "",
        ]
        for symbol, end in report["outcomes"].items():
            made_up = " (made up)" if symbol in report["made_up_stocks"] else ""
            lines.append(f"- **{symbol}**{made_up}: {end['result']}, by {end['by']}. {end['why']}")
        path = self.desk.root / "briefs" / f"{report['cycle']}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def prepare_checkpoints(url: str) -> None:
    """Create LangGraph's own tables in the `graph` schema. Safe to repeat."""
    with psycopg.connect(
        url, autocommit=True, row_factory=dict_row, options="-c search_path=graph"
    ) as connection:
        PostgresSaver(connection).setup()
