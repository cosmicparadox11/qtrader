"""What still stands between the desk and real money, as far as code can tell. It only looks.

Nothing here switches anything, and there is no live switch to switch. Even with every line done, real money
stays the person's decision. A point that code cannot see is the person's to settle, and never counts as done.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg

from qtrader.harness.settings import load_settings
from qtrader.markets import load_market
from qtrader.trading import forward, practice, rulecheck

CYCLE_DAYS = 10  # two weeks of trading days, the exit test of Phase 5
AUDIT_AGE = timedelta(days=30)
YOURS = (
    (
        "A fixed internet address, registered at the broker",
        "Orders from any other address are rejected",
    ),
    (
        "The broker's answer on a system built with an AI assistant",
        "NSE is reported to ask for a signed statement about who wrote the algorithm",
    ),
    (
        "Permission to take sold shares from your demat account (DDPI)",
        "Without it, selling can need a code from you each time",
    ),
    (
        "Your own limits in config/risk.yaml",
        "The ones there now are for testing on paper, and are not advice",
    ),
)


def _cycles(connection: psycopg.Connection, config: Path) -> dict[str, Any]:
    home = load_market(load_settings(config).home_market)
    # A day counts if a cycle ended by itself and studied a real stock.
    days = connection.execute(
        "SELECT count(DISTINCT (c.started_at AT TIME ZONE %s)::date) AS n FROM desk.cycles c "
        "WHERE c.status = 'done' AND EXISTS (SELECT 1 FROM jsonb_object_keys(c.report->'outcomes') s "
        "  JOIN market.instruments i ON i.symbol = s WHERE NOT i.is_synthetic)",
        (home.timezone,),
    ).fetchone()["n"]
    open_ones = connection.execute(
        "SELECT count(*) AS n FROM ops.incidents WHERE cause IS NULL OR cause = 'not found'"
    ).fetchone()["n"]
    return {
        "what": "Days with a finished cycle on real stocks",
        "seen": f"{days} of {CYCLE_DAYS}",
        "done": days >= CYCLE_DAYS and not open_ones,
        "note": f"{open_ones} differences in the books without a known cause" if open_ones else "",
    }


def _models(connection: psycopg.Connection) -> dict[str, Any]:
    row = connection.execute(
        "SELECT count(*) AS n, count(*) FILTER (WHERE passed) AS passed FROM models.experiments "
        "WHERE NOT made_up"
    ).fetchone()
    return {
        "what": "The desk's prediction models were examined on real prices",
        "seen": f"{row['n']} exams, {row['passed']} passed",
        "done": row["n"] > 0,
        "note": "None passing is a fair result. The desk then trades without them",
    }


def _forward(connection: psycopg.Connection, config: Path, now: datetime) -> dict[str, Any]:
    test = forward.scorecard(connection, config, now)
    if test is None:
        seen, done = "not started", False
    else:
        seen = f"{test['weeks']} of {test['weeks_needed']} weeks, {test['groups'][0]['trades']} of "
        seen += f"{test['closed_needed']} closed trades. {test['verdict'].capitalize()}"
        done = test["finished"] and float(test["desk_pct"]) > float(test["fund_pct"])
    return {
        "what": "The forward test is over, and the desk did better than the index fund",
        "seen": seen,
        "done": done,
        "note": "" if test else "You start it: uv run python -m qtrader scorecard --start",
    }


def _rules(connection: psycopg.Connection, now: datetime) -> dict[str, Any]:
    row = rulecheck.today(connection, now)
    if row is None:
        seen, done = "not checked today", False
    else:
        against = rulecheck.against(row)
        seen, done = "; ".join(against) or "they agree", not against
    return {
        "what": "Today's market rules agree with what the broker publishes",
        "seen": seen,
        "done": done,
        "note": "" if row else "The watch checks them each day from 08:00",
    }


def _security(connection: psycopg.Connection, now: datetime) -> dict[str, Any]:
    row = connection.execute(
        "SELECT * FROM ops.audits WHERE status = 'done' ORDER BY finished_at DESC LIMIT 1"
    ).fetchone()
    note = "Run it with /security in the desk folder"
    if row is None:
        seen, done = "no audit yet", False
    else:
        checks = row["checks"] or []
        passed = sum(c["passed"] is True for c in checks)
        seen = f"{passed} of {len(checks)} checks passed on {row['finished_at']:%d %b %Y}"
        done = bool(checks) and passed == len(checks) and now - row["finished_at"] <= AUDIT_AGE
    return {
        "what": f"A security audit in the last {AUDIT_AGE.days} days, with every check passed",
        "seen": seen,
        "done": done,
        "note": "" if done else note,
    }


def _trail(connection: psycopg.Connection) -> dict[str, Any]:
    broken = connection.execute("SELECT audit.first_broken() AS at").fetchone()["at"]
    return {
        "what": "The audit trail is unbroken",
        "seen": "intact" if broken is None else f"broken from event {broken}",
        "done": broken is None,
        "note": "",
    }


def standing(connection: psycopg.Connection, config: Path, now: datetime) -> dict[str, Any]:
    parts = [
        _cycles(connection, config),
        _models(connection),
        *practice.progress(connection, config)["parts"],
        _forward(connection, config, now),
        _rules(connection, now),
        _security(connection, now),
        _trail(connection),
    ]
    return {
        "done": sum(p["done"] for p in parts),
        "parts": parts,
        "yours": [{"what": what, "note": note} for what, note in YOURS],
    }
