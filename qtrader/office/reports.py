"""Everybody's report, written by code from the desk's own tables. No agent runs for it, so it costs nothing.

It works like a company. First each employee's own figures are read. Then, from the bottom up, each manager
gets the stored reports of the people directly below and nothing else. What is passed on gets less on the way:
a note stays with the direct manager, a warning goes up to the CEO, and only what needs you reaches you.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from qtrader import db
from qtrader.dashboard.data import Board
from qtrader.office.company import YOU, Company, load_company
from qtrader.risk.settings import load_mandate
from qtrader.trading import ledger

DOOR = "qtrader_door"
WEEK = timedelta(days=7)
MOST_CONCERNS = 8  # in one report. The rest are counted
SOON = 7  # days before the mandate ends
LEVELS = ("note", "warning", "you")  # how far up it goes
SAYS = ("thesis", "summary", "case", "explanation", "reason")
# They read words by strangers. Their own words never leave their desk through a report.
SILENT = ("signal-scout", "community-manager")

Own = dict[str, Any]


def figure(name: str, value: Any, kind: str = "count") -> dict[str, Any]:
    """kind: count, money, percent, time or text. Money and percent are strings, as everywhere else."""
    return {"name": name, "value": value, "kind": kind}


def concern(level: str, text: str, page: str) -> dict[str, str]:
    assert level in LEVELS
    return {"level": level, "text": text, "page": page}


def many(n: int, one: str, more: str | None = None) -> str:
    return f"{n} {one if n == 1 else more or one + 's'}"


class Facts:
    """What each employee can say about their own work, at one moment."""

    def __init__(self, connection: psycopg.Connection, root: Path, config: Path, now: datetime):
        self.db, self.config, self.now = connection, config, now
        self.board = Board(connection, root, config, now)
        self.company = load_company(config)
        self.week = now - WEEK
        self.opened = ledger.is_open(connection)
        self.runs = {
            r["role"]: r
            for r in self._all(
                "SELECT t.role, count(*) AS runs, count(*) FILTER (WHERE t.status = 'blocked') AS failed, "
                "count(*) FILTER (WHERE c.attempts = 1 AND t.status <> 'blocked') AS first_try, "
                "count(*) FILTER (WHERE t.status = 'running') AS working, max(t.created_at) AS last "
                "FROM desk.tasks t LEFT JOIN desk.agent_calls c ON c.task_id = t.id "
                "WHERE t.created_at >= %s GROUP BY t.role",
                self.week,
            )
        }
        self.answers = {
            r["role"]: r
            for r in self._all(
                "SELECT DISTINCT ON (t.role) t.role, t.status, t.problem, t.step, t.finished_at, c.output "
                "FROM desk.tasks t LEFT JOIN desk.agent_calls c ON c.task_id = t.id "
                "WHERE t.finished_at IS NOT NULL ORDER BY t.role, t.finished_at DESC"
            )
        }

    def _all(self, query: str, *values: Any) -> list[dict[str, Any]]:
        return self.db.execute(query, values).fetchall()

    def _one(self, query: str, *values: Any) -> dict[str, Any]:
        return self._all(query, *values)[0]

    def of(self, role: str) -> Own:
        """Their own part of the report. `headline` is one sentence."""
        run = self.runs.get(role) or {"runs": 0, "failed": 0, "first_try": 0, "working": 0}
        headline, figures, concerns = self._own(role)
        last = self.answers.get(role)
        if last and last["status"] == "blocked":
            concerns.append(concern("note", f"The last run failed: {last['problem']}"[:300], "agents"))
        if run["failed"] >= 3:
            concerns.append(concern("warning", f"{run['failed']} runs failed in 7 days", "agents"))
        return {
            "headline": headline,
            "figures": figures,
            "concerns": concerns,
            "runs": {k: run[k] for k in ("runs", "failed", "first_try", "working")},
            "said": self._said(role, last),
        }

    def _said(self, role: str, last: dict[str, Any] | None) -> dict[str, Any] | None:
        view = (last or {}).get("output") or {}
        words = next((view[k] for k in SAYS if isinstance(view.get(k), str) and view[k]), None)
        if role in SILENT or not words:
            return None
        step = (last["step"] or "").split(":")
        about = step[1] if len(step) > 1 and step[1] != "DESK" else None
        answer = next((view[k] for k in ("decision", "trend", "stance") if view.get(k)), None)
        return {
            "text": words[:600],
            "answer": answer,
            "about": about,
            "sure": view.get("confidence"),
            "at": self.board._time(last["finished_at"]),
        }

    def _own(self, role: str) -> tuple[str, list[dict[str, Any]], list[dict[str, str]]]:
        special: Callable[[], tuple[str, list, list]] | None = getattr(
            self, "_" + role.replace("-", "_"), None
        )
        if special:
            return special()
        last = self.answers.get(role)
        if not last:
            return "Has not worked yet", [], []
        n = (self.runs.get(role) or {"runs": 0})["runs"]
        return (f"Did {many(n, 'job')} in the last 7 days" if n else "Had nothing to do in 7 days"), [], []

    # --- the top ----------------------------------------------------------

    def _ceo(self):
        page = self.board.overview()
        cycles = self._one("SELECT count(*) AS n FROM desk.cycles WHERE started_at >= %s", self.week)["n"]
        if not self.opened:
            return "The desk has not started trading yet", [figure("Cycles in 7 days", cycles)], []
        gain = Decimal(page["gain_pct"])
        how = "up" if gain > 0 else "down" if gain < 0 else "level"
        headline = "The money is where it began" if how == "level" else f"The money is {how} {abs(gain)}%"
        return (
            f"{headline}, with {many(len(page['positions']), 'open trade')}",
            [
                figure("Worth now", page["equity"], "money"),
                figure("Since the start", page["gain_pct"], "percent"),
                figure("Today", page["today_pct"], "percent"),
                figure("Cycles in 7 days", cycles),
            ],
            [],
        )

    # --- investment -------------------------------------------------------

    def _cio(self):
        rows = self._all("SELECT status, report FROM desk.cycles WHERE started_at >= %s", self.week)
        results = [o["result"] for r in rows for o in ((r["report"] or {}).get("outcomes") or {}).values()]
        bought = sum(r == "order queued" for r in results)
        if not rows:
            return "No trading cycle in the last 7 days", [], []
        return (
            f"{many(len(rows), 'cycle')} in 7 days, {many(len(results), 'stock')} studied, "
            f"{bought} led to an order",
            [figure("Cycles", len(rows)), figure("Studied", len(results)), figure("Orders", bought)],
            [],
        )

    def _research_head(self):
        found = self.board.research()
        scan, last = found["scan"], found["last"]
        figures = [figure("Stocks read", scan["done"]), figure("Stand out", len(scan["stocks"]))]
        concerns = []
        if last:
            figures.append(figure("Ideas for you", len(last["options"])))
            if last["status"] == "stopped":
                concerns.append(concern("warning", f"The last round of ideas stopped: {last['problem']}",
                                        "research"))  # fmt: skip
        if not scan["day"]:
            return "The market has not been scanned yet", figures, concerns
        return (
            f"{scan['done']} of {scan['listed']} stocks read, {len(scan['stocks'])} stand out",
            figures,
            concerns,
        )

    def _stock_scout(self):
        last = self.board.research()["last"]
        if not last or last["status"] != "done":
            return "No round of ideas has finished yet", [], []
        n = len(last["options"]) + len(last["struck_off"])
        return f"Put forward {many(n, 'stock')} in the last round", [figure("Put forward", n)], []

    def _stock_critic(self):
        last = self.board.research()["last"]
        if not last or last["status"] != "done":
            return "No round of ideas to judge yet", [], []
        out, kept = len(last["struck_off"]), len(last["options"])
        return (
            f"Struck off {out} and kept {kept} in the last round",
            [figure("Struck off", out), figure("Kept", kept)],
            [],
        )

    def _sim_trader(self):
        rows = self._all(
            "SELECT r.amount, e.worth, a.state FROM sim.runs r JOIN sim.accounts a ON a.run = r.id "
            "AND a.leg = 'live' AND a.account = 'agents' LEFT JOIN LATERAL (SELECT worth FROM sim.equity "
            "WHERE run = r.id AND leg = 'live' AND account = 'agents' ORDER BY day DESC LIMIT 1) e ON true "
            "WHERE r.status = 'running'"
        )
        if not rows:
            return "No simulation is running", [], []
        row = rows[0]
        worth = row["worth"] if row["worth"] is not None else row["amount"]
        gain = f"{(worth / row['amount'] - 1) * 100:.2f}"
        return (
            f"The agents' pretend account stands at {gain}% since the start",
            [
                figure("Pretend money", str(worth), "money"),
                figure("Since the start", gain, "percent"),
                figure("Stocks held", len(row["state"]["holdings"])),
            ],
            [],
        )

    def _sim_checker(self):
        rows = self._all(
            "SELECT choice FROM sim.rounds WHERE status = 'done' ORDER BY finished_at DESC LIMIT 1"
        )
        if not rows:
            return "No choice in the simulation to check yet", [], []
        buys = rows[0]["choice"]["buys"]
        kept = sum(1 for b in buys if b.get("kept"))
        return (
            f"Struck off {len(buys) - kept} of {many(len(buys), 'purchase')} in the simulation",
            [figure("Struck off", len(buys) - kept), figure("Kept", kept)],
            [],
        )

    def _ml_engineer(self):
        row = self._one(
            "SELECT count(*) AS n, count(*) FILTER (WHERE passed) AS good FROM models.experiments"
        )
        if not row["n"]:
            return "No prediction model has been tried yet", [], []
        return (
            f"{row['good']} of {row['n']} models passed the exam",
            [figure("Tried", row["n"]), figure("Passed", row["good"])],
            [],
        )

    def _portfolio_manager(self):
        page = self.board.overview()
        held = sum((Decimal(p["value"]) for p in page["positions"]), Decimal(0))
        waits = self._one("SELECT count(*) AS n FROM trade.tickets WHERE status = 'waiting_person'")["n"]
        concerns = [concern("you", f"{many(waits, 'trade')} waiting for your yes or no", "approvals")]
        n = len(page["positions"])
        return (
            f"{many(n, 'open trade')} in the books" if n else "Holds no shares",
            [figure("Open trades", n), figure("In shares", f"{held:.2f}", "money"),
             figure("In cash", page["cash"] if self.opened else page["start"], "money")],
            concerns if waits else [],
        )  # fmt: skip

    def _trade_reviewer(self):
        looks, concerns = self.board.second_looks().values(), []
        for look in looks:
            advice = look["advice"]
            if new := look["not_looked_at"]:
                said = f"{look['symbol']}: {'; '.join(new)}. Ask for a second look with /review"
                concerns.append(concern("warning", said, "trades"))
            elif advice and advice["decision"] == "sell":
                said = f"The second look advises selling {look['symbol']}. Only you can do that"
                concerns.append(concern("you", said, "trades"))
            if look["problem"]:
                said = f"{look['symbol']} could not be looked at: {look['problem']}"
                concerns.append(concern("warning", said, "trades"))
        if not looks:
            return "No open trade to look at again", [], []
        changed = sum(bool(look["changed"]) for look in looks)
        return (
            f"Something changed on {changed} of {many(len(looks), 'open trade')}",
            [figure("Open trades", len(looks)), figure("Changed", changed)],
            concerns,
        )

    def _execution_trader(self):
        row = self._one(
            "SELECT count(*) AS n, count(*) FILTER (WHERE status = 'filled') AS filled, "
            "count(*) FILTER (WHERE status = 'refused') AS refused FROM trade.orders WHERE created_at >= %s",
            self.week,
        )
        concerns = []
        if row["refused"]:
            said = f"The broker refused {many(row['refused'], 'order')} in 7 days"
            concerns.append(concern("warning", said, "trades"))
        if not row["n"]:
            return "No order in the last 7 days", [], concerns
        return (
            f"{row['filled']} of {many(row['n'], 'order')} filled in 7 days",
            [figure("Orders", row["n"]), figure("Filled", row["filled"])],
            concerns,
        )

    # --- risk -------------------------------------------------------------

    def _cro(self):
        page, concerns = self.board.risk(), []
        used = [(Decimal(m["used"]) / Decimal(m["limit"]) if Decimal(m["limit"]) else Decimal(0), m)
                for m in page["meters"]]  # fmt: skip
        for share, m in used:
            if share >= 1:
                concerns.append(concern("you", f"{m['name']} is at its limit", "risk"))
            elif share >= Decimal("0.75"):
                concerns.append(concern("warning", f"{m['name']} is close to its limit", "risk"))
        for reason in self.board.common()["halts"]:
            concerns.append(concern("you", f"Trading is halted: {reason}", "risk"))
        ends = load_mandate(self.config).valid_until
        left = (ends - self.now.astimezone(self.board.home.tz).date()).days
        if left < 0:
            concerns.append(concern("you", f"Your mandate ended on {ends:%d %B %Y}", "risk"))
        elif left <= SOON:
            concerns.append(concern("you", f"Your mandate ends on {ends:%d %B %Y}", "risk"))
        most, name = max((round(s * 100), m["name"]) for s, m in used)
        return (
            f"Closest limit: {name.lower()}, {most}% used" if most else "No limit is in use",
            [figure("Closest limit used", str(most), "percent"),
             figure("Halts now", len(self.board.common()["halts"]))],
            concerns,
        )  # fmt: skip

    def _model_validator(self):
        rows = {r["status"]: r["n"] for r in self._all(
            "SELECT status, count(*) AS n FROM models.versions GROUP BY status")}  # fmt: skip
        in_use, trial = rows.get("active", 0), rows.get("shadow", 0)
        if not rows:
            return "No model has got past the exam yet", [], []
        return (
            f"{in_use} in use, {trial} on trial",
            [figure("In use", in_use), figure("On trial", trial)],
            [],
        )

    # --- compliance -------------------------------------------------------

    def _compliance(self):
        waits = len(self.board.approvals()["posts"])
        refused = self._one("SELECT count(*) AS n FROM community.posts WHERE status = 'refused'")["n"]
        concerns = [concern("you", f"{many(waits, 'post')} waiting for your yes or no", "approvals")]
        return (
            f"{many(waits, 'post')} checked and waiting for you" if waits else "No post waits for you",
            [figure("Waiting", waits), figure("Refused so far", refused)],
            concerns if waits else [],
        )

    def _signal_scout(self):
        row = self._one(
            "SELECT (SELECT count(*) FROM community.leaders) AS known, "
            "(SELECT count(*) FROM community.leaders WHERE watched) AS watched, "
            "(SELECT count(*) FROM community.inbox) AS messages"
        )
        if not any(row.values()):
            return "AI-Trader is not connected", [], []
        return (
            f"Watches {row['watched']} of {row['known']} traders",
            [figure("Traders known", row["known"]), figure("Messages read", row["messages"])],
            [],
        )

    def _community_manager(self):
        row = self._one(
            "SELECT count(*) AS n, count(*) FILTER (WHERE created_at >= %s) AS week FROM community.posts",
            self.week,
        )
        if not row["n"]:
            return "Has not drafted a post yet", [], []
        return f"{many(row['week'], 'draft')} in 7 days", [figure("Drafts so far", row["n"])], []

    # --- technology -------------------------------------------------------

    def _tech_lead(self):
        row = self._one(
            "SELECT count(*) FILTER (WHERE status = 'released') AS live, "
            "count(*) FILTER (WHERE status = 'waiting_person') AS waits, "
            "count(*) FILTER (WHERE status IN ('planning','building','testing','securing','reviewing',"
            "  'waiting_close')) AS under_way, "
            "count(*) FILTER (WHERE status = 'stopped' AND created_at >= %s) AS stopped FROM ops.changes",
            self.week,
        )
        concerns = []
        if row["waits"]:
            said = f"{many(row['waits'], 'change')} waiting for your yes or no"
            concerns.append(concern("you", said, "approvals"))
        if row["stopped"]:
            said = f"{many(row['stopped'], 'change')} stopped without going live in 7 days"
            concerns.append(concern("note", said, "operations"))
        return (
            f"{many(row['live'], 'change')} live, {row['under_way']} under way",
            [figure("Live", row["live"]), figure("Under way", row["under_way"])],
            concerns,
        )

    def _security_auditor(self):
        audit = self.board.audit()
        if audit is None:
            said = "The desk has never had a security audit. Ask for one with /security"
            return "No audit yet", [], [concern("warning", said, "security")]
        failed = [c for c in audit["checks"] if c["passed"] is False]
        unseen = [c for c in audit["checks"] if c["passed"] is None]
        good = len(audit["checks"]) - len(failed) - len(unseen)
        concerns = [concern("warning", f"Check failed: {c['check']}", "security") for c in failed]
        concerns += [concern("note", f"Could not be checked: {c['check']}", "security") for c in unseen]
        for f in audit["findings"]:
            level = {"high": "you", "medium": "warning"}.get(f["severity"], "note")
            concerns.append(concern(level, f"Weak spot, {f['severity']}: {f['title']}", "security"))
        age = (self.now - datetime.fromisoformat(audit["at"])).days
        if age > self.company.audit_after_days:
            concerns.append(concern("warning", f"The last audit is {age} days old", "security"))
        return (
            f"{good} of {len(audit['checks'])} checks passed in the last audit",
            [figure("Checks passed", f"{good} of {len(audit['checks'])}", "text"),
             figure("Weak spots", len(audit["findings"]))],
            concerns,
        )  # fmt: skip

    def _security_engineer(self):
        rows = {r["kind"]: r["n"] for r in self._all(
            "SELECT kind, count(*) AS n FROM audit.events WHERE kind LIKE 'door.%%' AND at >= %s "
            "GROUP BY kind", self.now - timedelta(days=1))}  # fmt: skip
        wrong, above = rows.get("door.wrong_key", 0), rows.get("door.above_rank", 0)
        concerns = []
        if wrong:
            level = "you" if wrong >= 5 else "warning"
            said = f"Somebody tried the website with a wrong key, {many(wrong, 'time')} in a day"
            concerns.append(concern(level, said, "security"))
        if above:
            said = f"A pass was used {many(above, 'time')} in a day for something above its rank"
            concerns.append(concern("warning", said, "security"))
        broken = self._one("SELECT audit.first_broken() AS id")["id"]
        if broken is not None:
            concerns.append(concern("you", f"The audit trail is broken from event {broken}", "security"))
        return (
            f"{many(wrong + above, 'visitor')} turned away in a day" if wrong + above
            else "Nobody was turned away at the door in a day",
            [figure("Signed in", rows.get("door.signed_in", 0)), figure("Turned away", wrong + above)],
            concerns,
        )  # fmt: skip

    # --- operations and learning ------------------------------------------

    def _trade_ops(self):
        common, concerns = self.board.common(), []
        held = len(self.board.overview()["positions"])
        if not common["watch_running"]:
            said = "The watch is not running, so no order goes out"
            said += f" and {many(held, 'open trade')} has no guarded stop" if held else ""
            concerns.append(concern("you" if held else "warning", said, "operations"))
        unexplained = self._one("SELECT count(*) AS n FROM ops.incidents WHERE cause IS NULL")["n"]
        if unexplained:
            said = f"{many(unexplained, 'difference')} between our books and the broker's not explained yet"
            concerns.append(concern("warning", said, "operations"))
        incidents = self._one("SELECT count(*) AS n FROM ops.incidents")["n"]
        return (
            "The watch is running" if common["watch_running"] else "The watch is not running",
            [
                figure("Market", "open" if common["session"] == "regular" else common["session"], "text"),
                figure("Differences ever", incidents),
            ],
            concerns,
        )

    def _performance_coach(self):
        row = self._one(
            "SELECT (SELECT count(*) FROM memory.reviews) AS reviews, "
            "(SELECT count(*) FROM memory.lessons) AS lessons"
        )
        if not row["reviews"]:
            return "No closed trade to learn from yet", [], []
        return (
            f"{many(row['lessons'], 'lesson')} from {many(row['reviews'], 'closed trade')}",
            [figure("Trades looked at", row["reviews"]), figure("Lessons", row["lessons"])],
            [],
        )


def _state(own: Own, concerns: list[dict[str, Any]], working: int) -> str:
    levels = {c["level"] for c in concerns}
    if "you" in levels:
        return "needs_you"
    if "warning" in levels:
        return "look"
    if working:
        return "working"
    return "fine" if own["runs"]["runs"] or own["figures"] else "idle"


def _passes(c: dict[str, Any], owner_is_direct: bool) -> bool:
    """Whether a concern in somebody's report goes on to their manager."""
    return c["level"] != "note" or owner_is_direct


def together(role: str, own: Own, below: list[dict[str, Any]]) -> dict[str, Any]:
    """A report from somebody's own figures and the stored reports of the people directly below."""
    concerns = [c | {"from": role} for c in own["concerns"]]
    kept = 0
    team = {"people": 0, "runs": 0, "failed": 0, "first_try": 0, "working": 0}
    for brief in below:
        content = brief["content"]
        for c in content["concerns"]:
            if _passes(c, c["from"] == brief["role"]):
                concerns.append(c)
            else:
                kept += 1
        kept += content["kept_below"]
        for k in team:
            team[k] += content["team"][k]
    team["people"] += 1
    for k in ("runs", "failed", "first_try", "working"):
        team[k] += own["runs"][k]
    concerns.sort(key=lambda c: -LEVELS.index(c["level"]))
    return {
        "state": _state(own, concerns, team["working"]),
        "headline": own["headline"],
        "content": {
            "figures": own["figures"],
            "runs": own["runs"],
            "said": own["said"],
            "team": team,
            "concerns": concerns[:MOST_CONCERNS],
            "more_concerns": max(0, len(concerns) - MOST_CONCERNS),
            "kept_below": kept,  # notes that stayed with a manager further down
            "reports": [
                {"role": b["role"], "brief": b["id"], "state": b["state"], "headline": b["headline"]}
                for b in below
            ],
        },
    }


def looking_as(connection: psycopg.Connection, viewer: str) -> None:
    """The database hands out reports by this name, for the rest of the transaction."""
    connection.execute("SELECT set_config('qtrader.viewer', %s, true)", (viewer,))


def newest(connection: psycopg.Connection, roles: list[str]) -> dict[str, dict[str, Any]]:
    """The last report of each, as far as whoever is looking may read it."""
    rows = connection.execute(
        "SELECT DISTINCT ON (role) * FROM office.briefs WHERE role = ANY(%s) ORDER BY role, id DESC",
        (roles,),
    ).fetchall()
    return {r["role"]: r for r in rows}


def hire(connection: psycopg.Connection, company: Company, now: datetime) -> None:
    for role, e in company.staff.items():
        connection.execute(
            "INSERT INTO office.staff (role, title, boss, department, rank, joined_at) "
            "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (role) DO UPDATE SET title = excluded.title, "
            "boss = excluded.boss, department = excluded.department, rank = excluded.rank, left_at = NULL",
            (role, e.title, None if e.boss == YOU else e.boss, e.department, company.rank(role), now),
        )
    connection.execute(
        "UPDATE office.staff SET left_at = %s WHERE left_at IS NULL AND NOT role = ANY(%s)",
        (now, list(company.staff)),
    )


def collect(root: Path, config: Path, now: datetime) -> int:
    """One round through the company, from the bottom up. Returns how many reports are new.

    A report that says the same as the last one is not stored again.
    """
    company = load_company(config)
    with db.connect() as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        facts = Facts(connection, root, config, now)
        own = {role: facts.of(role) for role in company.staff}
    changed = 0
    with db.connect(role=DOOR) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(7300014)")
        looking_as(connection, YOU)
        hire(connection, company, now)
        before = newest(connection, list(company.staff))
        for role in company.from_the_bottom():
            direct = company.reports(role)
            stored = newest(connection, direct)
            below = [stored[r] for r in direct]  # one that is missing is an error, never left out quietly
            report = together(role, own[role], below)
            text = json.dumps(report, sort_keys=True, ensure_ascii=False)
            digest = sha256(text.encode()).hexdigest()
            if role in before and before[role]["sha256"] == digest:
                continue
            connection.execute(
                "INSERT INTO office.briefs (role, at, state, headline, content, made_from, sha256) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (role, now, report["state"], report["headline"], Jsonb(report["content"]),
                 [b["id"] for b in below], digest),
            )  # fmt: skip
            changed += 1
        connection.execute(
            "INSERT INTO office.collected (at) VALUES (%s) ON CONFLICT (only_one) "
            "DO UPDATE SET at = excluded.at",
            (now,),
        )
    return changed
