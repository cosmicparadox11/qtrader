"""One research round: stock-scout picks options from the scan, stock-critic argues against each of them.

The person gets the options and decides. Nothing here starts a cycle or buys anything.
"""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from qtrader import db
from qtrader.harness.desk import Refused, Task
from qtrader.harness.material import Material
from qtrader.harness.settings import load_research
from qtrader.harness.teamwork import TeamWork
from qtrader.markets import load_market
from qtrader.research import scan

CAUTION = (
    "The scan looks at prices only. It has read no news and no company figures. With this many stocks and "
    "rules, some look good by luck. None of this is a forecast or advice."
)
NOT_YET = "The watch does this: `uv run python -m qtrader watch` in a terminal in the QTrader folder"


class ResearchRound(TeamWork):
    name, kind = "research round", "research"
    table, column, numbers = "research.rounds", "research_id", "research.round_number"
    prefix, lock, actor = "R", 7300010, "research-desk"
    working = ("scouting", "doubting")
    start_text = "Start this agent now with exactly its message. When it has ended, call next_research_step."
    report_text = "The research has ended. Show the user the options, using only this report."

    def steps(self) -> dict[str, Any]:
        return {"scouting": self._scout, "doubting": self._doubt}

    def ready(self, connection: psycopg.Connection) -> None:
        self._page(connection)

    def _page(self, connection: psycopg.Connection) -> dict[str, Any]:
        """What the scan found, or why there is nothing to show."""
        research, now = load_research(self.desk.config), self.desk.clock()
        market = load_market(research.market)
        day, rows, listed = scan.latest(connection)
        if not listed or day is None:
            raise Refused(f"the market has not been scanned yet, which takes a few minutes. {NOT_YET}")
        if len(rows) < listed:
            raise Refused(
                f"the scan is under way: {len(rows)} of {listed} stocks. Ask again in a few minutes"
            )
        if day < scan.oldest_good_day(market, now):
            raise Refused(f"the last scan is of {day:%d %b %Y}, which is too old. {NOT_YET}")
        found = scan.shortlist(rows, research)
        if not found["stocks"]:
            raise Refused("no stock on the list is rising and traded enough, so there is nothing to present")
        return {
            "market": market.name,
            "currency": market.currency,
            "prices_until": day.isoformat(),
            "most_options": research.options,
            "caution": CAUTION,
            "how_they_were_chosen": "price above its 50-day average and that above the 200-day average, "
            "traded enough, then ordered by the change over 6 months. A rule that worked and buys now "
            "moves a stock up",
        } | found

    def _hold(self) -> None:
        """A round from an earlier day rests on old prices, so it is closed and not gone on with."""
        super()._hold()
        with db.connect() as connection:
            connection.execute(
                "UPDATE research.rounds SET status = 'stopped', finished_at = %s, problem = 'it was cut off' "
                "WHERE status = ANY(%s) AND created_at < %s",
                (self.desk.clock(), list(self.working), self.desk.today()),
            )

    # --- the steps ------------------------------------------------------------

    def _scout(self, row: dict[str, Any]) -> Task | None:
        if row["page"] is None:  # kept, so that a round that was cut off goes on with the same prices
            with db.connect() as connection:
                page = self._page(connection)
                connection.execute(
                    "UPDATE research.rounds SET page = %s, day = %s WHERE id = %s",
                    (Jsonb(page), page["prices_until"], row["id"]),
                )
            row = self._row()
        page = row["page"]
        brief = f"choose the options worth showing from {len(page['stocks'])} stocks that stand out."
        view = self.ask(row, "stock-scout", lambda c: self._made("get_shortlist", brief, page))
        if isinstance(view, Task) or view is None:
            return view
        with db.connect() as connection:
            connection.execute(
                "UPDATE research.rounds SET options = %s WHERE id = %s", (Jsonb(view["options"]), row["id"])
            )
            self.set_status(connection, "doubting" if view["options"] else "done", view["summary"])
        return None

    def _doubt(self, row: dict[str, Any]) -> Task | None:
        known = {s["symbol"]: s for s in row["page"]["stocks"]}
        page = {
            "caution": CAUTION,
            "prices_until": row["page"]["prices_until"],
            "options": [
                known[o["symbol"]] | {"the_scout_says": {k: o[k] for k in ("why", "wait_for")}}
                for o in row["options"]
            ],
        }
        brief = f"argue against each of {len(page['options'])} options before the person sees them."
        view = self.ask(row, "stock-critic", lambda c: self._made("get_options", brief, page))
        if isinstance(view, Task) or view is None:
            return view
        said = {r["symbol"]: r for r in view["reviews"]}
        options = [
            o | {"kept": said[o["symbol"]]["decision"] == "keep", "against": said[o["symbol"]]["against"]}
            for o in row["options"]
        ]
        with db.connect() as connection:
            connection.execute(
                "UPDATE research.rounds SET options = %s WHERE id = %s", (Jsonb(options), row["id"])
            )
            self.set_status(connection, "done")
        return None

    def _made(self, tool: str, brief: str, page: dict[str, Any]) -> Material:
        return Material(self.desk.home, "DESK", self.desk.clock(), brief, {tool: page}, page)

    def report(self, connection: psycopg.Connection, row: dict[str, Any]) -> dict[str, Any]:
        return presented(row)


def presented(row: dict[str, Any]) -> dict[str, Any]:
    """A round as the person sees it. Every figure comes from the scan and none from an agent."""
    page = row["page"] or {"stocks": []}
    known = {s["symbol"]: s for s in page["stocks"]}
    options = [known[o["symbol"]] | o for o in row["options"] or []] if row["status"] == "done" else []
    kept = [o for o in options if o.get("kept")]
    return {
        "status": row["status"],
        "problem": row["problem"],
        "summary": row["summary"],
        "prices_until": page.get("prices_until"),
        "scanned": page.get("scanned"),
        "rising": page.get("rising"),
        "options": kept,
        "struck_off_by_the_critic": [o for o in options if not o.get("kept")],
        "caution": CAUTION,
        "next": "To have the whole desk study one of them: /cycle SYMBOL. It reads the news and the "
        "company's figures first, and may still say no. That needs the free Upstox token, see README.md."
        if kept
        else "Doing nothing is a normal result.",
    }
