"""What each dashboard page shows. Only reads, and never touches a price feed or a model."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from statistics import median
from typing import Any

import psycopg

from qtrader.community import leaders, posts
from qtrader.forecast import registry
from qtrader.forecast.questions import QUESTIONS
from qtrader.graph import memory
from qtrader.harness.settings import (
    load_agent,
    load_models,
    load_permissions,
    load_research,
    load_settings,
)  # fmt: skip
from qtrader.markets import load_market
from qtrader.paths import AGENTS
from qtrader.research import results, scan
from qtrader.research.round import presented
from qtrader.risk.engine import trim
from qtrader.risk.settings import load_limits, load_mandate
from qtrader.security.audit import presented as presented_audit
from qtrader.simulation import show as simulation
from qtrader.trading import forward, ledger, ready, second_look
from qtrader.watch import is_running

MOST_POINTS = 400
MOST_CLOSED = 100
PAST = 60  # days of prices shown beside an open trade
WORKING = ("planning", "building", "testing", "securing", "reviewing")
WAITS = {"waiting_person": "waiting for you", "waiting_close": "waiting for the market to close"}


# What the page shows of each stock that was read
SHOWN = (
    "price", "change_1m_pct", "change_3m_pct", "change_6m_pct", "sma_50", "sma_200", "below_52w_high_pct",
    "rsi_14", "atr_14_pct", "daily_value_crore",
)  # fmt: skip
SCORE = ("closed_trades", "average_result_pct", "won_pct", "worst_fall_pct", "verdict")


def _post_status(p: dict[str, Any]) -> str:
    if p["status"] != "waiting":
        return {"writing": "being written", "refused": "refused by compliance"}.get(p["status"], "left out")
    if p["approved"] is None:
        return "waiting for you"
    if not p["approved"]:
        return "you refused it"
    return {"sent": "posted", "refused": "not posted", None: "goes out soon"}.get(p["result"], "trying again")


def _pct(part: Decimal, whole: Decimal) -> str:
    return f"{part / whole * 100:.2f}" if whole else "0.00"


class Board:
    """One reading of the desk. `connection` must be read-only, and `now` is the same for the whole page."""

    def __init__(
        self, connection: psycopg.Connection, root: Path, config: Path, now: datetime, controls: str = ""
    ):
        self.db, self.root, self.config, self.now, self.controls = connection, root, config, now, controls
        self.settings = load_settings(config)
        self.home = load_market(self.settings.home_market)

    def _all(self, query: str, *values: Any) -> list[dict[str, Any]]:
        return self.db.execute(query, values).fetchall()

    def _time(self, moment: datetime | None) -> str | None:
        return moment and moment.astimezone(self.home.tz).isoformat(timespec="seconds")

    def common(self) -> dict[str, Any]:
        """What the top of every page shows."""
        halts = [h["reason"] for h in ledger.active_halts(self.db, self.now)]
        if (self.root / "HALT").exists():
            halts.insert(0, "the kill switch is on")
        waiting = self._all(
            "SELECT (SELECT count(*) FROM trade.tickets WHERE status = 'waiting_person') + "
            "(SELECT count(*) FROM ops.changes WHERE status = 'waiting_person') AS n"
        )[0]["n"] + len(posts.waiting(self.db))
        return {
            "now": self._time(self.now),
            "market": self.home.name,
            "session": str(self.home.session_at(self.now)).replace("_", " "),
            "next_open": self._time(self.home.next_open(self.now)),
            "currency": self.home.currency,
            "simulated": True,
            "watch_running": is_running(self.db, self.now),
            "halts": halts,
            "waiting": waiting,
            "controls": self.controls,
        }

    # --- money ------------------------------------------------------------

    def overview(self) -> dict[str, Any]:
        limits, mandate = load_limits(self.config), load_mandate(self.config)
        opened = ledger.is_open(self.db)
        cash, equity = ledger.equity(self.db)
        today = ledger.start_of_day(self.home, self.now)
        before = self._all("SELECT equity FROM trade.equity WHERE at < %s ORDER BY at DESC LIMIT 1", today)
        start = limits.starting_cash
        yesterday = before[0]["equity"] if before else start
        return {
            "books_open": opened,
            "equity": str(equity),
            "cash": str(cash),
            "start": str(start),
            "gain": str(equity - start) if opened else "0.00",
            "gain_pct": _pct(equity - start, start) if opened else "0.00",
            "today": str(equity - yesterday) if opened else "0.00",
            "today_pct": _pct(equity - yesterday, yesterday) if opened else "0.00",
            "asks_first": mandate.ask_me_first,
            "mandate_until": mandate.valid_until.isoformat(),
            "curve": self._curve(),
            "positions": self._positions(),
            "closed": self._closed(),
        }

    def _curve(self) -> list[dict[str, str]]:
        """The last equity of each day, and of each quarter hour of the last day."""
        rows = self._all(
            "SELECT DISTINCT ON (slot) at, equity FROM (SELECT at, equity, "
            "  CASE WHEN at >= (SELECT max(at) FROM trade.equity) - interval '12 hours' "
            "  THEN date_bin('15 minutes', at, '2000-01-01') "
            "  ELSE date_trunc('day', at AT TIME ZONE %s) AT TIME ZONE %s END AS slot FROM trade.equity) e "
            "ORDER BY slot DESC, at DESC LIMIT %s",
            self.home.timezone, self.home.timezone, MOST_POINTS,
        )  # fmt: skip
        return [{"at": self._time(r["at"]), "equity": str(r["equity"])} for r in reversed(rows)]

    def _positions(self) -> list[dict[str, Any]]:
        found = []
        for t in ledger.live_tickets(self.db):
            if t["status"] != "open" or not t["held"]:
                continue
            value = t["held"] * t["price"] * t["rate"]
            cost = t["held"] * t["average_cost"]
            found.append(
                {
                    "ticket": t["id"],
                    "symbol": t["symbol"],
                    "held": int(t["held"]),
                    **{k: str(trim(t[k])) for k in ("average_price", "price", "stop", "target")},
                    "value": f"{value:.2f}",
                    "gain": f"{value - cost:.2f}",
                    "gain_pct": _pct(value - cost, cost),
                    "bought_at": self._time(t["bought_at"]),
                    "currency": t["currency"],
                    "made_up": t["is_synthetic"],
                }
            )
        return found

    def _closed(self) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT t.id, i.symbol, i.is_synthetic, p.result, p.bought_at, t.created_at, t.approved_by, "
            "t.cycle_id, t.sessions, p.average_cost * (SELECT sum(f.quantity) FROM trade.fills f JOIN "
            "  trade.orders o ON o.id = f.order_id WHERE o.ticket_id = t.id AND o.side = 'buy') AS cost, "
            "(SELECT max(f.at) FROM trade.fills f JOIN trade.orders o ON o.id = f.order_id "
            "  WHERE o.ticket_id = t.id) AS closed_at, "
            "(SELECT o.purpose FROM trade.orders o WHERE o.ticket_id = t.id AND o.side = 'sell' "
            "  AND o.status = 'filled' ORDER BY o.id DESC LIMIT 1) AS reason "
            "FROM trade.tickets t JOIN trade.positions p ON p.ticket_id = t.id "
            "JOIN market.instruments i ON i.id = t.instrument_id "
            "WHERE t.status = 'closed' AND p.bought_at IS NOT NULL ORDER BY closed_at DESC LIMIT %s",
            MOST_CLOSED,
        )
        return [
            {
                "ticket": r["id"],
                "symbol": r["symbol"],
                "result": f"{r['result']:.2f}",
                "result_pct": _pct(r["result"], r["cost"]),
                "planned_at": self._time(r["created_at"]),
                "approved_by": r["approved_by"],
                "cycle": r["cycle_id"],
                "sold_because": r["reason"],
                "bought_at": self._time(r["bought_at"]),
                "closed_at": self._time(r["closed_at"]),
                "made_up": r["is_synthetic"],
            }
            for r in rows
        ]

    def second_looks(self) -> dict[int, dict[str, Any]]:
        """By trade: what changed since the purchase, and what the last second look says."""
        return second_look.standing(self.db, self.now, self.settings)

    def trades(self) -> dict[str, Any]:
        """Every trade from the plan to the sale: what is open, what is planned, what it earned."""
        plans = {
            t["id"]: t
            for t in self._all(
                "SELECT t.id, t.instrument_id, t.cycle_id, t.sessions, t.approved_by, t.created_at, "
                "i.name, i.sector FROM trade.tickets t JOIN market.instruments i ON i.id = t.instrument_id "
                "WHERE t.status = 'open'"
            )
        }
        held, looks = [], self.second_looks()
        for p in self._positions():
            plan = plans[p["ticket"]]
            bars = self._all(
                "SELECT trading_date, close FROM market.bars WHERE instrument_id = %s "
                "ORDER BY trading_date DESC LIMIT %s",
                plan["instrument_id"], PAST,
            )  # fmt: skip
            gain, price = Decimal(p["gain"]), Decimal(p["price"])
            share = Decimal(p["value"]) / price  # what one unit of its price is worth to us
            held.append(
                p
                | {
                    "name": plan["name"],
                    "sector": plan["sector"],
                    "cycle": plan["cycle_id"],
                    "planned_at": self._time(plan["created_at"]),
                    "approved_by": plan["approved_by"],
                    "most_sessions": plan["sessions"],
                    "second_look": looks.get(p["ticket"]),
                    "at_stop": f"{gain + (Decimal(p['stop']) - price) * share:.2f}",
                    "at_target": f"{gain + (Decimal(p['target']) - price) * share:.2f}",
                    "past": [{"day": b["trading_date"].isoformat(), "close": str(trim(b["close"]))}
                             for b in reversed(bars)],
                }
            )  # fmt: skip
        orders = self._all(
            "SELECT o.id, o.ticket_id, o.side, o.purpose, o.quantity, o.limit_price, o.status, o.problem, "
            "o.created_at, o.sent_at, i.symbol, i.currency, i.is_synthetic, f.price, f.charges, f.at "
            "FROM trade.orders o JOIN trade.tickets t ON t.id = o.ticket_id "
            "JOIN market.instruments i ON i.id = t.instrument_id "
            "LEFT JOIN LATERAL (SELECT sum(quantity * price) / sum(quantity) AS price, "
            "  sum(charges) AS charges, max(at) AS at FROM trade.fills WHERE order_id = o.id) f ON true "
            "ORDER BY o.id DESC LIMIT 60"
        )
        states = self._all("SELECT status, count(*) AS n FROM trade.tickets GROUP BY status")
        costs = self._all("SELECT COALESCE(sum(charges * rate), 0) AS n FROM trade.fills")[0]["n"]
        return {
            "positions": held,
            "closed": self._closed(),
            "plans": {s["status"].replace("_", " "): s["n"] for s in states},
            "costs": f"{costs:.2f}",
            "orders": [
                {
                    "id": o["id"],
                    "ticket": o["ticket_id"],
                    "symbol": o["symbol"],
                    "made_up": o["is_synthetic"],
                    "side": o["side"],
                    "purpose": o["purpose"],
                    "quantity": o["quantity"],
                    "limit": str(trim(o["limit_price"])),
                    "price": o["price"] and str(trim(round(o["price"], 2))),
                    "charges": o["charges"] and f"{o['charges']:.2f}",
                    "status": o["status"],
                    "problem": o["problem"],
                    "at": self._time(o["at"] or o["sent_at"] or o["created_at"]),
                }
                for o in orders
            ],
        }

    def day(self) -> dict[str, Any]:
        """Today at the home market, for the clock."""
        today = self.now.astimezone(self.home.tz).date()
        trading = self.home.is_trading_day(today)
        ends = {"regular": self.home.regular_close(today)} if trading else {}
        rest = self.home.holiday(today)
        return {
            "date": today.isoformat(),
            "trading": trading,
            "why_shut": None if trading else (rest.name if rest else "weekend"),
            "sessions": [
                {
                    "name": str(name).replace("_", " "),
                    "start": hours.start.isoformat("minutes"),
                    "end": ends.get(str(name), hours.end).isoformat("minutes"),
                }
                for name, hours in self.home.sessions.items()
            ],
        }

    # --- what waits for the person ----------------------------------------

    def approvals(self) -> dict[str, Any]:
        trades = self._all(
            "SELECT t.*, i.symbol, i.currency, i.is_synthetic, trade.rate(i.currency) AS rate "
            "FROM trade.tickets t "
            "JOIN market.instruments i ON i.id = t.instrument_id WHERE t.status = 'waiting_person' "
            "ORDER BY t.id"
        )
        changes = self._all("SELECT * FROM ops.changes WHERE status = 'waiting_person' ORDER BY id")
        return {
            "trades": [
                {
                    "ticket": t["id"],
                    "symbol": t["symbol"],
                    "currency": t["currency"],
                    "quantity": t["quantity"],
                    **{k: str(trim(t[k])) for k in ("entry", "stop", "target")},
                    "value": f"{t['quantity'] * t['entry'] * t['rate']:.2f}",
                    "why": t["problem"],
                    "until": self._time(t["expires_at"]),
                    "made_up": t["is_synthetic"],
                    "cycle": t["cycle_id"],
                }
                for t in trades
            ],
            "changes": [self._change(c) for c in changes],
            "posts": [
                {"id": p["id"], "kind": p["kind"], "text": posts.payload(p)["content"]}
                for p in posts.waiting(self.db)
            ],
        }

    # --- the agents' work -------------------------------------------------

    def runs(self) -> dict[str, Any]:
        cycles = self._all(
            "SELECT c.*, (SELECT count(*) FROM desk.tasks t WHERE t.cycle_id = c.id) AS runs "
            "FROM desk.cycles c ORDER BY c.started_at DESC LIMIT 40"
        )
        return {
            "cycles": [
                {
                    "id": c["id"],
                    "status": c["status"],
                    "run_on": c["run_on"],
                    "started_at": self._time(c["started_at"]),
                    "finished_at": self._time(c["finished_at"]),
                    "agent_runs": c["runs"],
                    "reason": (c["report"] or {}).get("reason"),
                    "outcomes": [
                        {"symbol": s, **{k: o[k] for k in ("result", "by", "why")}}
                        for s, o in ((c["report"] or {}).get("outcomes") or {}).items()
                    ],
                }
                for c in cycles
            ]
        }

    def run(self, cycle: str) -> dict[str, Any]:
        """Every step of one cycle, in order: what the agents answered and what the code decided."""
        tasks = self._all(
            "SELECT t.id, t.role, t.step, t.status, t.problem, t.began_at, t.finished_at, c.output, "
            "c.attempts FROM desk.tasks t LEFT JOIN desk.agent_calls c ON c.task_id = t.id "
            "WHERE t.cycle_id = %s ORDER BY t.created_at, t.id",
            cycle,
        )
        decisions = self._all("SELECT * FROM desk.decisions WHERE cycle_id = %s ORDER BY id", cycle)
        steps = []
        for t in tasks:
            view = t["output"] or {}
            said = next(
                (view[k] for k in ("thesis", "summary", "case", "explanation", "reason") if view.get(k)), None
            )
            steps.append(
                {
                    "at": self._time(t["began_at"] or t["finished_at"]),
                    "kind": "agent",
                    "name": t["role"],
                    "symbol": t["step"].split(":")[1] if t["step"] else None,
                    "status": t["status"],
                    "answer": next((view[k] for k in ("decision", "trend", "stance") if view.get(k)), None),
                    "text": t["problem"] or said,
                    "confidence": view.get("confidence"),
                    "tries": t["attempts"],
                    "seconds": (t["finished_at"] - t["began_at"]).total_seconds()
                    if t["began_at"] and t["finished_at"]
                    else None,
                }
            )
        for d in decisions:
            problems = d["output"].get("problems") or []
            steps.append(
                {
                    "at": self._time(d["at"]),
                    "kind": "code",
                    "name": d["step"],
                    "symbol": d["symbol"],
                    "status": "stopped" if problems else "passed",
                    "answer": None,
                    "text": "; ".join(problems) or d["output"].get("result") or "every check passed",
                    "confidence": None,
                    "tries": None,
                    "seconds": None,
                }
            )
        return {"id": cycle, "steps": sorted(steps, key=lambda s: s["at"] or "")}

    def agents(self) -> dict[str, Any]:
        """How each agent is doing over the last 30 days."""
        since = self.now - timedelta(days=30)
        rows = self._all(
            "SELECT t.role, count(*) AS runs, count(*) FILTER (WHERE t.status = 'blocked') AS blocked, "
            "count(*) FILTER (WHERE c.attempts = 1 AND t.status <> 'blocked') AS first_try, "
            "count(*) FILTER (WHERE t.status = 'running') AS running, "
            "percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM t.finished_at - t.began_at)) "
            "  AS seconds, sum(c.cost_usd) AS cost, max(t.created_at) AS last "
            "FROM desk.tasks t LEFT JOIN desk.agent_calls c ON c.task_id = t.id "
            "WHERE t.created_at >= %s GROUP BY t.role",
            since,
        )
        by_role, permissions = {r["role"]: r for r in rows}, load_permissions(self.config)
        today = self._all(
            "SELECT run_on, count(*) AS n FROM desk.tasks WHERE began_at >= %s GROUP BY run_on",
            ledger.start_of_day(self.home, self.now),
        )
        run_on = load_models(self.config).run_on
        agents = []
        for role in permissions.roles:
            row = by_role.get(role) or {}
            agents.append(
                {
                    "role": role,
                    "job": load_agent(role, AGENTS, self.config).description,
                    "hands_to": permissions.roles[role].hands_to,
                    "runs": row.get("runs", 0),
                    "blocked": row.get("blocked", 0),
                    "first_try": row.get("first_try", 0),
                    "running": row.get("running", 0),
                    "seconds": row.get("seconds"),
                    "cost_usd": str(row["cost"]) if row.get("cost") is not None else None,
                    "last": self._time(row.get("last")),
                }
            )
        return {
            "run_on": run_on,
            "runs_today": next((r["n"] for r in today if r["run_on"] == run_on), 0),
            "runs_limit": permissions.daily_runs[run_on],
            "lessons": [
                {k: x[k] for k in ("id", "text", "roles", "supports", "contradicts", "status")}
                for x in memory.lessons(self.db, self.now)
            ],
            "agents": agents,
        }

    # --- prediction models ------------------------------------------------

    def models(self) -> dict[str, Any]:
        """Every model there is or was, and every attempt, the failures above all."""
        rows = self._all(
            "SELECT v.*, e.made_up FROM models.versions v "
            "JOIN models.experiments e ON e.id = v.experiment_id ORDER BY v.id DESC LIMIT 40"
        )
        tried = self._all("SELECT * FROM models.experiments ORDER BY id DESC LIMIT 60")
        states = {"shadow": "on trial", "active": "in use", "retired": "retired"}
        collected = results.progress(self.db)
        return {
            "results": collected | {k: self._time(collected[k]) for k in ("last", "since")},
            "trial_days": registry.load_limits(self.config).shadow_days,
            "models": [
                {
                    "id": v["id"],
                    "asks": QUESTIONS[v["question"]].asks,
                    "kind": v["kind"],
                    "status": states[v["status"]],
                    "since": (v["retired_on"] or v["active_from"] or v["shadow_from"]).isoformat(),
                    "why": v["why"],
                    "made_up": v["made_up"],
                    "days": (record := registry.record_of(self.db, v))["days"],
                    "skill_pct": record.get("skill_pct"),
                }
                for v in rows
            ],
            "experiments": [
                registry.short(e)
                | {"asks": QUESTIONS[e["question"]].asks, "at": self._time(e["at"]), "made_up": e["made_up"]}
                for e in tried
            ],
        }

    # --- stocks to choose from --------------------------------------------

    def research(self) -> dict[str, Any]:
        """The last options of the research team, and what the market scan found."""
        rounds = self._all("SELECT * FROM research.rounds ORDER BY created_at DESC LIMIT 12")
        day, rows, listed = scan.latest(self.db)
        found = scan.shortlist(rows, load_research(self.config))
        chosen = {s["symbol"] for s in found["stocks"]}
        readable = [r for r in rows if r["figures"]]
        last = None
        if rounds:
            seen = presented(rounds[0])
            last = {
                "id": rounds[0]["id"],
                "at": self._time(rounds[0]["finished_at"] or rounds[0]["created_at"]),
                "struck_off": seen["struck_off_by_the_critic"],
            } | {k: seen[k] for k in ("status", "summary", "problem", "prices_until", "options", "caution")}
        return {
            "last": last,
            "rounds": [
                {
                    "id": r["id"],
                    "at": self._time(r["finished_at"] or r["created_at"]),
                    "status": r["status"],
                    "summary": r["summary"] or r["problem"],
                    "kept": [o["symbol"] for o in r["options"] or [] if o.get("kept")],
                }
                for r in rounds
            ],
            "all": [
                {k: r[k] for k in ("symbol", "name", "sector")}
                | {k: r["figures"][k] for k in SHOWN}
                | {
                    "rules": len(r["figures"]["rules_that_buy_now"]),
                    "stands_out": r["symbol"] in chosen,
                }
                for r in readable
            ],
            "sectors": self._sectors(readable),
            "funnel": self._funnel(listed, found, last),
            "scan": {
                "day": day and day.isoformat(),
                "listed": listed,
                "done": len(rows),
                "stocks": found["stocks"],
                "unusable": [{k: r[k] for k in ("symbol", "problem")} for r in rows if r["problem"]],
            },
        }

    def _sectors(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        by_sector: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            by_sector.setdefault(r["sector"], []).append(r["figures"])
        found = [
            {
                "sector": sector,
                "stocks": len(all_),
                "rising": sum(f["price"] > f["sma_50"] > f["sma_200"] for f in all_),
                "middle_6m_pct": round(median(f["change_6m_pct"] for f in all_), 2),
                "middle_1m_pct": round(median(f["change_1m_pct"] for f in all_), 2),
            }
            for sector, all_ in by_sector.items()
        ]
        return sorted(found, key=lambda s: (-s["middle_6m_pct"], s["sector"]))

    @staticmethod
    def _funnel(listed: int, found: dict[str, Any], last: dict[str, Any] | None) -> list[dict[str, Any]]:
        """How many stocks are left after each step, from the whole list to the ideas for you."""
        steps = [
            ("On the list", listed),
            ("Prices could be used", found["scanned"] - found["prices_could_not_be_used"]),
            ("Traded enough", found["traded_enough"]),
            ("Rising", found["rising"]),
            ("Stand out", len(found["stocks"])),
        ]
        if last and last["status"] == "done":
            steps.append(("Ideas for you", len(last["options"])))
        return [{"step": name, "stocks": n} for name, n in steps]

    # --- other traders ----------------------------------------------------

    def community(self) -> dict[str, Any]:
        """What the desk said in public, and what strangers said and did. Their words are data."""
        beat = self._all("SELECT at FROM ops.heartbeats WHERE name = 'community'")
        mine = self._all(
            "SELECT p.*, a.approved, s.result, s.detail, s.at AS sent_at FROM community.posts p "
            "LEFT JOIN community.answers a ON a.post_id = p.id LEFT JOIN LATERAL (SELECT * FROM "
            "  community.sendings l WHERE l.post_id = p.id ORDER BY l.id DESC LIMIT 1) s ON true "
            "ORDER BY p.id DESC LIMIT 40"
        )
        messages = self._all("SELECT * FROM community.inbox ORDER BY at DESC LIMIT 25")
        known = self._all(
            "SELECT * FROM community.leaders WHERE score IS NOT NULL ORDER BY watched DESC, "
            "(score->>'closed_trades')::int DESC, id LIMIT 25"
        )
        return {
            "read_at": self._time(beat[0]["at"]) if beat else None,
            "posts": [
                {
                    "id": p["id"],
                    "kind": p["kind"],
                    "text": posts.payload(p)["content"] if p["words"] else None,
                    "status": _post_status(p),
                    "note": p["detail"] or p["note"],
                    "at": self._time(p["sent_at"] or p["created_at"]),
                }
                for p in mine
            ],
            "inbox": [
                {
                    "id": m["id"],
                    "from": m["author"],
                    "at": self._time(m["at"]),
                    "topic": m["topic"],
                    "text": m["content"],
                }
                for m in messages
            ],
            "leaders": [
                {"id": k["id"], "name": k["name"], "watched": k["watched"], "opinion": k["opinion"]}
                | {n: k["score"][n] for n in SCORE}
                for k in known
            ],
            "purchases": [
                {
                    "signal": b["signal"],
                    "name": b["name"],
                    "symbol": b["symbol"],
                    "price": str(trim(b["price"])),
                    "at": self._time(b["at"]),
                    "not_now": b["not_now"],
                }
                for b in leaders.recent_buys(self.db, self.config, self.now)[:25]
            ],
        }

    # --- limits -----------------------------------------------------------

    def risk(self) -> dict[str, Any]:
        limits, mandate = load_limits(self.config), load_mandate(self.config)
        book = ledger.load_book(self.db, self.home, self.now)
        equity = book.equity
        peak = self._all("SELECT max(equity) AS n FROM trade.equity")[0]["n"] or limits.starting_cash
        before = self._all(
            "SELECT equity FROM trade.equity WHERE at < %s ORDER BY at DESC LIMIT 1",
            ledger.start_of_day(self.home, self.now),
        )
        morning = before[0]["equity"] if before else limits.starting_cash
        held = [
            (t["symbol"], t["held"] * t["price"] * t["rate"])
            for t in ledger.live_tickets(self.db)
            if t["held"]
        ]
        largest = max(held, key=lambda h: h[1], default=("none", Decimal(0)))
        sector = max(book.by_sector.items(), key=lambda s: s[1], default=("none", Decimal(0)))

        def meter(name: str, used: Decimal, limit: Decimal, unit: str, note: str = "") -> dict[str, Any]:
            return {"name": name, "used": f"{max(used, Decimal(0)):.2f}", "limit": str(trim(limit)),
                    "unit": unit, "note": note}  # fmt: skip

        def share(value: Decimal) -> Decimal:
            return value / equity * 100 if equity else Decimal(0)

        def fall(top: Decimal) -> Decimal:
            return (1 - equity / top) * 100 if top and ledger.is_open(self.db) else Decimal(0)

        trades = ledger.trades_today(self.db, self.home, self.now)
        return {
            "meters": [
                meter("Lost today", fall(morning), limits.daily_loss_halt_pct, "%", "New trades stop there"),
                meter("Down from the peak", fall(peak), limits.drawdown_halt_pct, "%", "You end this halt"),
                meter("Invested", share(book.invested), limits.exposure_pct, "%", "Of the equity"),
                meter("Largest position", share(largest[1]), limits.position_pct, "%", largest[0]),
                meter("Largest sector", share(sector[1]), limits.sector_pct, "%", str(sector[0])),
                meter("Orders today", Decimal(book.orders_today), Decimal(limits.orders_per_day), ""),
                meter("Trades today", Decimal(trades), Decimal(mandate.max_trades_per_day), "",
                      "Without asking you"),
            ],
            "rules": [
                {"name": "Loss at the stop", "value": f"up to {trim(limits.loss_at_stop_pct)}%"},
                {"name": "Gain at the target", "value": f"{trim(limits.gain_per_loss)}x the loss or more"},
                {"name": "Longest a stock is held", "value": f"{limits.max_sessions} sessions"},
                {"name": "Oldest price used for an order", "value": f"{limits.quote_age_seconds} seconds"},
                {"name": "An approval lasts", "value": f"{limits.approval_minutes} minutes of trading"},
                {"name": "Largest order without asking you", "amount": str(mandate.max_order_value)},
            ],
            "halts": [
                {
                    "kind": h["kind"].replace("_", " "),
                    "reason": h["reason"],
                    "began_at": self._time(h["began_at"]),
                    "ended_at": self._time(h["ends_at"]),
                    "active": h["ended_by"] is None and (h["ends_at"] is None or h["ends_at"] > self.now),
                }
                for h in self._all("SELECT * FROM risk.halts ORDER BY id DESC LIMIT 20")
            ],
        }  # fmt: skip

    # --- the security team --------------------------------------------------

    def security(self) -> dict[str, Any]:
        """The last audit, the audit trail, and everyone who came to the website's door."""
        trail = self._all(
            "SELECT count(*) AS n, max(at) AS last, audit.first_broken() AS broken FROM audit.events"
        )[0]
        door = self._all(
            "SELECT id, at, kind, payload FROM audit.events WHERE kind LIKE 'door.%%' "
            "ORDER BY id DESC LIMIT 40"
        )
        audits = self._all("SELECT id, status, created_at, findings FROM ops.audits "
                           "ORDER BY created_at DESC LIMIT 12")  # fmt: skip
        return {
            "audit": self.audit(),
            "audits": [
                {
                    "id": a["id"],
                    "status": a["status"],
                    "at": self._time(a["created_at"]),
                    "found": len(a["findings"] or []),
                }
                for a in audits
            ],
            "trail": {
                "events": trail["n"],
                "last": self._time(trail["last"]),
                "broken_at": trail["broken"],
            },
            "door": [
                {
                    "id": e["id"],
                    "at": self._time(e["at"]),
                    "what": e["kind"].removeprefix("door.").replace("_", " "),
                    "role": e["payload"].get("role"),
                    "about": e["payload"].get("about"),
                }
                for e in door
            ],
        }

    # --- the desk's own health --------------------------------------------

    def _change(self, c: dict[str, Any]) -> dict[str, Any]:
        files = self._all("SELECT path FROM ops.change_files WHERE change_id = %s ORDER BY path", c["id"])
        return {
            "id": c["id"],
            "request": c["request"],
            "status": WAITS.get(c["status"], c["status"].replace("_", " ")),
            "round": c["round"],
            "summary": c["summary"],
            "problem": c["problem"],
            "files": [f["path"] for f in files],
            "asked_at": self._time(c["created_at"]),
            "released_at": self._time(c["released_at"]),
            "released_by": c["released_by"],
        }

    def audit(self) -> dict[str, Any] | None:
        """The last audit by the security team that ended well."""
        rows = self._all("SELECT * FROM ops.audits WHERE status = 'done' ORDER BY created_at DESC LIMIT 1")
        if not rows:
            return None
        shown = presented_audit(rows[0])
        return {
            "id": rows[0]["id"],
            "at": self._time(rows[0]["finished_at"]),
            "summary": shown["summary"],
            "checks": rows[0]["checks"],
            "findings": [{k: f[k] for k in ("severity", "title", "file", "abuse", "fix")}
                         for f in shown["findings"]],
            "limits": shown["limits"],
        }  # fmt: skip

    def simulation(self) -> dict[str, Any]:
        """Pretend money on real prices. It has books of its own, and none of it is the desk's."""
        return simulation.page(self.db, self.now)

    def operations(self) -> dict[str, Any]:
        beats = self._all("SELECT name, at FROM ops.heartbeats ORDER BY name")
        audit = self._all("SELECT count(*) AS n, max(at) AS last, audit.first_broken() AS broken "
                          "FROM audit.events")[0]  # fmt: skip
        prices = self._all(
            "SELECT i.symbol, i.is_synthetic, max(b.trading_date) AS until, "
            "(SELECT q.at FROM market.quotes q WHERE q.instrument_id = i.id) AS quote_at "
            "FROM market.instruments i LEFT JOIN market.bars b ON b.instrument_id = i.id "
            "GROUP BY i.id ORDER BY i.symbol LIMIT 100"
        )
        events = self._all("SELECT id, at, actor, kind FROM audit.events ORDER BY id DESC LIMIT 25")
        return {
            "services": [{"name": b["name"], "last_seen": self._time(b["at"])} for b in beats],
            "audit": {"events": audit["n"], "last": self._time(audit["last"]), "broken_at": audit["broken"]},
            "prices": [
                {
                    "symbol": p["symbol"],
                    "until": p["until"] and p["until"].isoformat(),
                    "live_at": self._time(p["quote_at"]),
                    "made_up": p["is_synthetic"],
                }
                for p in prices
            ],
            "forward_test": forward.scorecard(self.db, self.config, self.now),
            "ready": ready.standing(self.db, self.config, self.now),
            "changes": [
                self._change(c)
                for c in self._all("SELECT * FROM ops.changes ORDER BY created_at DESC LIMIT 25")
            ],
            "incidents": [
                {
                    "id": i["id"],
                    "opened_at": self._time(i["opened_at"]),
                    "what": "; ".join(i["facts"]["differences"]),
                    "cause": i["cause"],
                    "explanation": i["explanation"],
                    "ended_at": self._time(i["ended_at"]),
                }
                for i in self._all(
                    "SELECT i.*, CASE WHEN h.ended_by IS NOT NULL THEN h.ends_at END AS ended_at "
                    "FROM ops.incidents i JOIN risk.halts h ON h.id = i.halt_id ORDER BY i.id DESC LIMIT 25"
                )
            ],
            "events": [
                {"id": e["id"], "at": self._time(e["at"]), "who": e["actor"], "what": e["kind"]}
                for e in events
            ],
        }
