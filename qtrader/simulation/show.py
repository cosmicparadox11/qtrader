"""What a person sees of the simulation. Only reads."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import psycopg

from qtrader.forecast.questions import QUESTIONS
from qtrader.simulation import run as simulation
from qtrader.simulation.ranking import BEST
from qtrader.simulation.round import choose_until, chosen_in, last_round, records

ORDER = ("agents", "blend", simulation.WIDE, "tabicl", "lightgbm", "logistic", "rule", "fund", "luck")
SHOWN_TRADES = 30  # of each part
ASKED = QUESTIONS | {BEST.name: BEST}


def newest(connection: psycopg.Connection) -> dict[str, Any] | None:
    """The simulation that runs, or else the last one."""
    return connection.execute(
        "SELECT * FROM sim.runs ORDER BY (status <> 'stopped') DESC, id DESC LIMIT 1"
    ).fetchone()


def _gain(worth: Any, amount: Any) -> float:
    return round(float(worth / amount - 1) * 100, 2)


def _leg(connection: psycopg.Connection, run: dict[str, Any], leg: str) -> dict[str, Any] | None:
    key, amount = (run["id"], leg), run["amount"]
    days: list[str] = []
    seen: dict[str, dict[str, float]] = {}
    worth: dict[str, str] = {}
    for r in connection.execute(
        "SELECT account, day, worth FROM sim.equity WHERE run = %s AND leg = %s ORDER BY account, day", key
    ).fetchall():
        seen.setdefault(r["account"], {})[r["day"].isoformat()] = _gain(r["worth"], amount)
        worth[r["account"]] = str(r["worth"])
        if r["account"] == simulation.FUND:
            days.append(r["day"].isoformat())
    # The account with the wider list takes in a close after the others, so its last days may be missing.
    lines = {name: [found.get(day) for day in days] for name, found in seen.items()}
    trades = {
        r["account"]: r
        for r in connection.execute(
            "SELECT account, count(*) AS n, count(*) FILTER (WHERE net > 0) AS won, sum(charges) AS charges "
            "FROM sim.trades WHERE run = %s AND leg = %s GROUP BY account",
            key,
        ).fetchall()
    }
    accounts = []
    for a in connection.execute(
        "SELECT account, state, beats FROM sim.accounts WHERE run = %s AND leg = %s", key
    ).fetchall():
        name, done = a["account"], trades.get(a["account"])
        line = [gain for gain in lines.get(name, []) if gain is not None] or [0.0]
        high, fall = 100.0, 0.0
        for gain in line:
            high = max(high, 100 + gain)
            fall = max(fall, 1 - (100 + gain) / high)
        accounts.append(
            {
                "account": name,
                "gain_pct": line[-1],
                "worth": worth.get(name, str(amount)),
                "worst_fall_pct": None if name == simulation.LUCK else round(100 * fall, 1),
                "beats_pct": None if a["beats"] is None else float(a["beats"]),
                "trades": done["n"] if done else 0,
                "won": done["won"] if done else 0,
                "charges": str(done["charges"]) if done else "0",
                "holds": [
                    {
                        "symbol": h["symbol"],
                        "quantity": h["quantity"],
                        "paid": h["paid"],
                        "price": h["price"],
                        "stop": h["stop"],
                        "gain_pct": round((float(h["price"]) / float(h["paid"]) - 1) * 100, 2),
                        "days": h["held"],
                        "why": h["why"],
                    }
                    for h in a["state"].get("holdings", [])
                ],
                "buys_next": [
                    {"symbol": o["symbol"], "quantity": o["quantity"], "limit": o["limit"]}
                    for o in a["state"].get("orders", [])
                ],
            }
        )
    if not accounts:
        return None
    accounts.sort(key=lambda a: ORDER.index(a["account"]) if a["account"] in ORDER else len(ORDER))
    return {"days": days, "lines": lines, "accounts": accounts}


def _months(connection: psycopg.Connection, run: int) -> list[dict[str, Any]]:
    """How each model did month by month, by the day it said something."""
    return [
        {
            "month": r["month"],
            "leg": r["leg"],
            "model": r["model"],
            "better_pct": round(100 * (1 - r["error"] / r["simple"]), 2) if r["simple"] else None,
            "picks": r["picks"],
            "pick_pct": round(100 * r["picked"] / r["picks"], 2) if r["picks"] else None,
            "any_pct": round(100 * r["any"] / r["forecasts"], 2),
        }
        for r in connection.execute(
            "SELECT to_char(day, 'YYYY-MM') AS month, leg, model, sum(error) AS error, "
            "sum(simple) AS simple, "
            "sum(picks)::int AS picks, sum(picked_net) AS picked, sum(any_net) AS any, "
            "sum(forecasts)::int AS forecasts FROM sim.scores WHERE run = %s "
            "GROUP BY 1, 2, 3 ORDER BY 1, leg DESC, model",
            (run,),
        ).fetchall()
    ]


def page(connection: psycopg.Connection, now: datetime) -> dict[str, Any]:
    run = newest(connection)
    if run is None:
        return {"run": None}
    terms = run["terms"]
    trades = connection.execute(
        "SELECT * FROM (SELECT t.*, row_number() OVER (PARTITION BY leg "
        "ORDER BY sold_on DESC, id DESC) AS place FROM sim.trades t WHERE run = %s) t WHERE place <= %s "
        "ORDER BY leg, place",
        (run["id"], SHOWN_TRADES),
    ).fetchall()
    chosen = last_round(connection, run["id"])
    wider = connection.execute("SELECT * FROM sim.wider WHERE run = %s", (run["id"],)).fetchone()
    until = choose_until(run) if run["status"] == "running" else None
    return {
        "run": {
            "amount": str(run["amount"]),
            "status": run["status"],
            "doing": run["doing"],
            "started_at": run["started_at"].isoformat(),
            "replay_from": run["replay_from"] and run["replay_from"].isoformat(),
            "live_after": run["live_after"] and run["live_after"].isoformat(),
            "through": run["through"] and run["through"].isoformat(),
            "notes": run["notes"],
            "places": terms["positions"],
            "sessions": terms["sessions"],
            "stop_ranges": terms["stop_ranges"],
            "luck_runs": terms["luck_runs"],
            "stocks": len(run["symbols"]),
            "looks_ahead": {name: ASKED[m["question"]].days for name, m in terms["models"].items()}
            | ({simulation.WIDE: BEST.days} if wider else {}),
        },
        "wider": wider
        and {
            "companies": wider["terms"]["companies"],
            "of": len(wider["symbols"]),
            "asked_on": wider["asked_on"].isoformat(),
            "through": wider["through"].isoformat(),
            "ask_every": wider["terms"]["ask_every"],
        },
        "live": _leg(connection, run, "live"),
        "replay": _leg(connection, run, "replay"),
        "models": records(connection, run["id"]),
        "months": _months(connection, run["id"]),
        "trades": [
            {
                "leg": t["leg"],
                "account": t["account"],
                "symbol": t["symbol"],
                "quantity": t["quantity"],
                "bought_on": t["bought_on"].isoformat(),
                "paid": str(t["paid"]),
                "sold_on": t["sold_on"].isoformat(),
                "sold": str(t["sold"]),
                "net": str(t["net"]),
                "because": t["because"],
                "why": t["why"],
            }
            for t in trades
        ],
        "agents_may_choose_until": until.isoformat() if until and now < until else None,
        "agents": chosen_in(chosen) | {"at": chosen["created_at"].isoformat()} if chosen else None,
    }
