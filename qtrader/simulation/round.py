"""The agents' turn in the simulation: sim-trader chooses after a close, sim-checker strikes off weak choices.

What they choose is stored, and nothing more. The simulation itself buys at the next opening, by the rules
that hold for every other account, and only if the choice was made before that opening.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from qtrader import db
from qtrader.harness.desk import Refused, Task
from qtrader.harness.material import Material
from qtrader.harness.teamwork import TeamWork
from qtrader.simulation import run as simulation
from qtrader.simulation.engine import Account, Floor
from qtrader.simulation.models import picks_in_order
from qtrader.simulation.ranking import BEST

LOOK_BACK = 420  # calendar days of prices, enough for an average of 200 days
CAUTION = (
    "This is pretend money. The models here have not passed the desk's exam. Whatever happens in the "
    "simulation says how it went and is no advice."
)
HOW = (
    "Start one in a terminal in the QTrader folder, with any amount: "
    "uv run python -m qtrader simulate --amount 10000"
)


class SimulationRound(TeamWork):
    name, kind = "simulation round", "simulation"
    table, column, numbers = "sim.rounds", "sim_id", "sim.round_number"
    prefix, lock, actor = "SIM", 7300012, "simulation"
    working = ("choosing", "checking")
    start_text = (
        "Start this agent now with exactly its message. When it has ended, call next_simulation_step."
    )
    report_text = "The agents have chosen. Tell the user what they chose, using only this report."

    def steps(self) -> dict[str, Any]:
        return {"choosing": self._choose, "checking": self._check}

    def ready(self, connection: psycopg.Connection) -> None:
        self._run(connection)

    def _run(self, connection: psycopg.Connection) -> dict[str, Any]:
        """The simulation the agents choose for, or why they cannot choose now."""
        run, now = simulation.current(connection), self.desk.clock()
        if run is None:
            raise Refused(f"no simulation is under way. {HOW}")
        if run["status"] == "preparing":
            raise Refused(
                f"the simulation is still being prepared: {run['doing'] or 'it was cut off'}. {HOW}"
            )
        market = simulation.Terms(run).market
        if now >= market.next_open(market.close_of(run["through"])):
            raise Refused(
                f"the simulation knows prices up to {run['through']:%d %b %Y}, and the market has opened "
                "since. The agents choose in the evening, once that day's prices are in. The watch fetches "
                "them, or this does: uv run python -m qtrader simulate"
            )
        return run

    def _hold(self) -> None:
        """A round for an earlier close is over, because its choice would come too late."""
        super()._hold()
        with db.connect() as connection:
            connection.execute(
                "UPDATE sim.rounds SET status = 'stopped', finished_at = %s, problem = 'it was cut off' "
                "WHERE status = ANY(%s) AND NOT EXISTS (SELECT 1 FROM sim.runs r WHERE r.status = 'running' "
                "AND r.id = rounds.run AND r.through = rounds.day)",
                (self.desk.clock(), list(self.working)),
            )

    # --- the steps ------------------------------------------------------------

    def _choose(self, row: dict[str, Any]) -> Task | None:
        if row["page"] is None:
            with db.connect() as connection:
                run = self._run(connection)
                connection.execute(
                    "UPDATE sim.rounds SET page = %s, run = %s, day = %s WHERE id = %s",
                    (Jsonb(page_for(connection, run)), run["id"], run["through"], row["id"]),
                )
            row = self._row()
        page = row["page"]
        brief = f"choose for the agents' account in the simulation, after the close of {row['day']}."
        view = self.ask(row, "sim-trader", lambda c: self._made("get_simulation", brief, page))
        if isinstance(view, Task) or view is None:
            return view
        with db.connect() as connection:
            choice = {"buys": view["buys"], "sells": view["sells"]}
            connection.execute("UPDATE sim.rounds SET choice = %s WHERE id = %s", (Jsonb(choice), row["id"]))
            self.set_status(connection, "checking" if view["buys"] else "done", view["summary"])
        return None

    def _check(self, row: dict[str, Any]) -> Task | None:
        known = {c["symbol"]: c for c in row["page"]["candidates"]}
        page = {
            "caution": CAUTION,
            "prices_until": row["page"]["prices_until"],
            "rules": row["page"]["rules"],
            "models_so_far": row["page"]["models_so_far"],
            "choices": [known[b["symbol"]] | {"the_trader_says": b["why"]} for b in row["choice"]["buys"]],
        }
        brief = f"argue against each of {len(page['choices'])} purchases in the simulation."
        view = self.ask(row, "sim-checker", lambda c: self._made("get_choices", brief, page))
        if isinstance(view, Task) or view is None:
            return view
        said = {r["symbol"]: r for r in view["reviews"]}
        choice = row["choice"] | {
            "buys": [
                b | {"kept": said[b["symbol"]]["decision"] == "keep", "against": said[b["symbol"]]["against"]}
                for b in row["choice"]["buys"]
            ]
        }
        with db.connect() as connection:
            connection.execute("UPDATE sim.rounds SET choice = %s WHERE id = %s", (Jsonb(choice), row["id"]))
            self.set_status(connection, "done")
        return None

    def _made(self, tool: str, brief: str, page: dict[str, Any]) -> Material:
        return Material(self.desk.home, "DESK", self.desk.clock(), brief, {tool: page}, page)

    def report(self, connection: psycopg.Connection, row: dict[str, Any]) -> dict[str, Any]:
        return chosen_in(row)


def chosen_in(row: dict[str, Any]) -> dict[str, Any]:
    """What one round chose, as the person sees it."""
    choice = row["choice"] if row["status"] == "done" else None
    buys = (choice or {}).get("buys", [])
    return {
        "status": row["status"],
        "problem": row["problem"],
        "summary": row["summary"],
        "prices_until": row["day"] and row["day"].isoformat(),
        "account": row["page"] and row["page"]["account"],
        "buys": [b for b in buys if b.get("kept")],
        "struck_off_by_the_checker": [b for b in buys if not b.get("kept")],
        "sells": (choice or {}).get("sells", []),
        "caution": CAUTION,
        "next": "The simulation carries this out at the next opening price, once that day's prices are in. "
        "The watch does that after every close, or `uv run python -m qtrader simulate` does. A stock that "
        "opens too high is left out.",
    }


# --- what the agents see ----------------------------------------------------------


def _pct(now: float, before: float) -> float:
    return round((now / before - 1) * 100, 2)


def page_for(connection: psycopg.Connection, run: dict[str, Any]) -> dict[str, Any]:
    """The account and the stocks to choose from, after the last close the simulation has taken in."""
    terms = simulation.Terms(run)
    state = connection.execute(
        "SELECT state FROM sim.accounts WHERE run = %s AND leg = 'live' AND account = %s",
        (run["id"], simulation.AGENTS),
    ).fetchone()["state"]
    account = Account.load(simulation.AGENTS, state)
    since = run["through"] - timedelta(days=LOOK_BACK)
    prices = simulation.Prices(connection, run["symbols"], terms.all.fund, since)
    table = prices.table
    day = int(table.days.searchsorted(run["through"].toordinal()))
    floor, place = Floor(table, terms.market, terms.rules), account.worth / terms.all.positions
    said: dict[str, dict[str, tuple[float, float]]] = {}
    for f in connection.execute(
        "SELECT model, symbol, value, usual FROM sim.forecasts WHERE run = %s AND day = %s",
        (run["id"], run["through"]),
    ).fetchall():
        said.setdefault(f["model"], {})[f["symbol"]] = (f["value"], f["usual"])
    order = {
        m.name: sorted(said.get(m.name, {}), key=lambda s, name=m.name: (-said[name][s][0], s))
        for m in terms.models
        if m.question is BEST
    }

    def forecasts(symbol: str) -> dict[str, Any]:
        found = {}
        for m in terms.models:
            if symbol not in said.get(m.name, {}):
                continue
            value, usual = said[m.name][symbol]
            if m.name in order:
                found[m.name] = {
                    "place_among_all_stocks": order[m.name].index(symbol) + 1,
                    "of": len(order[m.name]),
                    "looks_ahead_days": m.question.days,
                }
            elif m.question.kind == "move":
                found[m.name] = {
                    "moves_a_day_pct": round(100 * math.sqrt(value), 2),
                    "lately_pct": round(100 * math.sqrt(usual), 2),
                }
            else:
                found[m.name] = {
                    "makes_money_pct": round(100 * value, 1),
                    "any_stock_pct": round(100 * usual, 1),
                }
        return found

    def fits(symbol: str) -> bool:
        closed, usual = table.at("close", day, symbol), table.at("range", day, symbol)
        if closed is None or usual is None or symbol in account.holdings:
            return False
        limit = Decimal(str(round(closed, 2))) * (1 + terms.rules.most_gap)
        return (
            floor.fits(floor.size(place, closed, usual), limit) > 0
            and closed > float(terms.rules.stop_ranges) * usual
        )

    # Each model and the plain rule put stocks forward in turn, until the page is full.
    sources = {"plain_rule": table.strongest(day)} | {
        m.name: picks_in_order(said.get(m.name, {}), m.wants) for m in terms.models if m.trades
    }
    put_forward: dict[str, list[str]] = {}
    turns = {name: iter([s for s in found if fits(s)]) for name, found in sources.items()}
    while turns and len(put_forward) < terms.all.candidates:
        for name in list(turns):
            symbol = next(turns[name], None)
            if symbol is None:
                del turns[name]
            elif symbol in put_forward or len(put_forward) < terms.all.candidates:
                put_forward.setdefault(symbol, []).append(name)

    def figures(symbol: str) -> dict[str, Any]:
        column = table.close[: day + 1, table.column[symbol]]
        closes = column[column == column]
        return {
            "symbol": symbol,
            "sector": table.sectors[symbol],
            "price": round(float(closes[-1]), 2),
            "change_1m_pct": _pct(closes[-1], closes[-22]) if len(closes) > 21 else None,
            "change_3m_pct": _pct(closes[-1], closes[-64]) if len(closes) > 63 else None,
            "change_6m_pct": _pct(closes[-1], closes[-127]) if len(closes) > 126 else None,
            "below_its_high_of_3m_pct": round((1 - closes[-1] / closes[-63:].max()) * 100, 2),
            "usual_range_of_a_day_pct": round(100 * table.at("range", day, symbol) / closes[-1], 2),
            "forecasts": forecasts(symbol),
        }

    return {
        "caution": CAUTION,
        "currency": terms.market.currency,
        "prices_until": run["through"].isoformat(),
        "account": {
            "began_with": float(terms.amount),
            "worth": float(account.worth),
            "cash": float(account.cash),
            "free_places": terms.all.positions - len(account.holdings),
            "a_place_is_worth": float(round(place, 2)),
            "buying_and_selling_one_place_costs_pct": round(100 * terms.cost, 2),
        },
        "holds": [
            {
                "symbol": h.symbol,
                "quantity": h.quantity,
                "bought_on": h.bought_on,
                "paid": float(h.paid),
                "price": float(h.price),
                "gain_pct": _pct(float(h.price), float(h.paid)),
                "stop": float(h.stop),
                "trading_days_left": terms.all.sessions - h.held,
                "forecasts": forecasts(h.symbol),
            }
            for h in account.holdings.values()
        ],
        "candidates": [figures(s) | {"put_forward_by": by} for s, by in put_forward.items()],
        "models_so_far": [r for r in records(connection, run["id"]) if r["model"] != simulation.WIDE],
        "rules": [
            f"{terms.all.positions} places, each a part of the money of the same size",
            f"at most {terms.all.per_sector} stocks of one sector",
            f"sold {terms.all.stop_ranges} usual daily ranges below the price paid, or after "
            f"{terms.all.sessions} trading days",
            *(
                [f"less money for a stock that usually moves more than {terms.all.calm_pct}% a day"]
                if terms.all.calm_pct
                else []
            ),
            f"not bought if it opens more than {terms.all.most_gap_pct}% higher",
        ],
    }


def records(connection: psycopg.Connection, run: int) -> list[dict[str, Any]]:
    """How each model did, on the replayed past and since the start, against its simple baseline."""
    rows = connection.execute(
        "SELECT leg, model, count(*) AS days, sum(forecasts)::int AS forecasts, sum(error) AS error, "
        "sum(simple) AS simple, sum(picks)::int AS picks, sum(won)::int AS won, "
        "sum(picked_net) AS picked, sum(any_net) AS any FROM sim.scores WHERE run = %s "
        "GROUP BY leg, model ORDER BY model, leg DESC",
        (run,),
    ).fetchall()
    return [
        {
            "model": r["model"],
            "leg": r["leg"],
            "days": r["days"],
            "forecasts": r["forecasts"],
            "better_than_the_baseline_pct": round(100 * (1 - r["error"] / r["simple"]), 2),
            "picks": r["picks"],
            "picks_that_made_money_pct": round(100 * r["won"] / r["picks"], 1) if r["picks"] else None,
            "average_pick_net_pct": round(100 * r["picked"] / r["picks"], 2) if r["picks"] else None,
            "average_stock_net_pct": round(100 * r["any"] / r["forecasts"], 2) if r["picks"] else None,
        }
        for r in rows
    ]


def last_round(connection: psycopg.Connection, run: int) -> dict[str, Any] | None:
    return connection.execute(
        "SELECT * FROM sim.rounds WHERE run = %s ORDER BY created_at DESC LIMIT 1", (run,)
    ).fetchone()


def choose_until(run: dict[str, Any]) -> datetime:
    """Until when the agents may choose on the last close."""
    market = simulation.Terms(run).market
    return market.next_open(market.close_of(run["through"]))
