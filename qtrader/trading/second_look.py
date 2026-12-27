"""A second look at the trades the desk holds: trade-reviewer says keep or sell, and why.

It is advice. Nothing here can sell, and nothing here moves a stop. Only the person sells before the stop, the
target or the time limit is reached. The agent runs only if code found that something has changed.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from qtrader import db
from qtrader.harness.desk import Refused, Task
from qtrader.harness.material import Material
from qtrader.harness.teamwork import TeamWork
from qtrader.trading import held, ledger

CAUTION = (
    "This is an opinion on simulated trades, not advice. The stop, the target and the time limit go on being "
    "guarded by the watch whatever it says."
)
GUARDED = "The watch goes on guarding the stop, the target and the time limit."


class SecondLook(TeamWork):
    name, kind = "second look", "review"
    table, column, numbers = "desk.second_looks", "look_id", "desk.look_number"
    prefix, lock, actor = "L", 7300013, "review-desk"
    working = ("looking",)
    start_text = "Start this agent now with exactly its message. When it has ended, call next_review_step."
    report_text = "The second look has ended. Tell the user what it says, using only this report."

    def steps(self) -> dict[str, Any]:
        return {"looking": self._look}

    def ready(self, connection: psycopg.Connection) -> None:
        self._page(connection)

    def _page(self, connection: psycopg.Connection) -> dict[str, Any]:
        """The trades on which something changed, or why no agent is needed."""
        trades = held.look_over(connection, self.desk.clock(), self.desk.settings)
        if not trades:
            raise Refused(
                "the desk holds no shares that it is not selling already, so there is nothing to do"
            )
        unknown = [{"symbol": t["symbol"], "why": t["problem"]} for t in trades if t["problem"]]
        changed = [t for t in trades if t["changed"]]
        quiet = [t["symbol"] for t in trades if not t["changed"] and not t["problem"]]
        if not changed:
            said = f"nothing has changed on {', '.join(quiet)} since the purchase. " if quiet else ""
            said += "".join(f"{u['symbol']} could not be looked at: {u['why']}. " for u in unknown)
            raise Refused(said + GUARDED)
        return {"trades": changed, "nothing_changed": quiet, "could_not_be_looked_at": unknown}

    def _hold(self) -> None:
        """A look from an earlier day rests on old prices, so it is closed and not gone on with."""
        super()._hold()
        with db.connect() as connection:
            connection.execute(
                "UPDATE desk.second_looks SET status = 'stopped', finished_at = %s, "
                "problem = 'it was cut off' WHERE status = ANY(%s) AND created_at < %s",
                (self.desk.clock(), list(self.working), self.desk.today()),
            )

    def _look(self, row: dict[str, Any]) -> Task | None:
        if row["page"] is None:  # kept, so that a look that was cut off goes on with the same figures
            with db.connect() as connection:
                connection.execute(
                    "UPDATE desk.second_looks SET page = %s WHERE id = %s",
                    (Jsonb(self._page(connection)), row["id"]),
                )
            row = self._row()
        page = {"trades": row["page"]["trades"]}
        n = len(page["trades"])
        brief = f"look again at {n} open trade{'' if n == 1 else 's'} on which something changed."

        def material(connection: psycopg.Connection) -> Material:
            return Material(self.desk.home, "DESK", self.desk.clock(), brief, {"get_open_trades": page}, page)

        view = self.ask(row, "trade-reviewer", material)
        if isinstance(view, Task) or view is None:
            return view
        with db.connect() as connection:
            connection.execute(
                "UPDATE desk.second_looks SET advice = %s WHERE id = %s", (Jsonb(view["reviews"]), row["id"])
            )
            self.set_status(connection, "done", view["summary"])
        return None

    def report(self, connection: psycopg.Connection, row: dict[str, Any]) -> dict[str, Any]:
        return presented(row)


FIGURES = (
    "symbol", "currency", "made_up", "paid", "price", "price_at", "gain_pct", "stop", "target",
    "way_to_the_stop_pct", "way_to_the_target_pct", "sessions_held", "most_sessions",
)  # fmt: skip


def presented(row: dict[str, Any]) -> dict[str, Any]:
    """A second look as the person sees it. Every figure comes from code and none from the agent."""
    page = row["page"] or {"trades": [], "nothing_changed": [], "could_not_be_looked_at": []}
    advice = {a["symbol"]: a for a in row["advice"] or []}
    trades = [
        {k: t[k] for k in FIGURES}
        | {"changed": [c["what"] for c in t["changed"]], "news_missing": t["news_missing"]}
        | {k: advice[t["symbol"]][k] for k in ("decision", "why", "wrong_if")}
        for t in page["trades"]
        if t["symbol"] in advice
    ]
    sell = [t["symbol"] for t in trades if t["decision"] == "sell"]
    return {
        "status": row["status"],
        "problem": row["problem"],
        "summary": row["summary"],
        "trades": trades,
        "nothing_changed": page["nothing_changed"],
        "could_not_be_looked_at": page["could_not_be_looked_at"],
        "caution": CAUTION,
        "next": "Nothing was sold. Only you can sell early: the Sell button on the controls page, or "
        f"`uv run python -m qtrader close {sell[0]}` in a terminal in the QTrader folder."
        if sell
        else f"Nothing to do. {GUARDED}",
    }


def latest(connection: psycopg.Connection) -> dict[str, Any] | None:
    return connection.execute(
        "SELECT * FROM desk.second_looks WHERE status = 'done' ORDER BY finished_at DESC, id DESC LIMIT 1"
    ).fetchone()


def standing(connection: psycopg.Connection, now: datetime, settings: Any) -> dict[int, dict[str, Any]]:
    """By ticket: what changed, which of it nobody has looked at yet, and the last advice on that trade."""
    if not ledger.is_open(connection):
        return {}
    last = latest(connection)
    seen = held.seen_in(last and last["page"])
    advice = {}
    if last:
        said = {a["symbol"]: a for a in last["advice"]}
        advice = {t["ticket"]: said[t["symbol"]] for t in last["page"]["trades"]}
    found = {}
    for trade in held.look_over(connection, now, settings):
        one = advice.get(trade["ticket"])
        found[trade["ticket"]] = {
            "symbol": trade["symbol"],
            "changed": [c["what"] for c in trade["changed"]],
            "not_looked_at": [c["what"] for c in held.not_seen(trade, seen)],
            "problem": trade["problem"],
            "advice": one
            and {k: one[k] for k in ("decision", "why", "wrong_if")}
            | {"at": last["finished_at"].isoformat()},
        }
    return found
