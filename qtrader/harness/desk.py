"""The desk's own side of a task: check the data, serve it, judge the answer, record everything.

Nothing here calls a model. Claude Code on a person's own plan, a local model and the API all go through this
class, so the checks are the same whichever one is used. A task always ends with a registered handoff file.
"""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from psycopg.types.json import Jsonb
from pydantic import ValidationError

from qtrader import db
from qtrader.harness.handoff import Handoff, check_handoff, sha256
from qtrader.harness.material import Material, as_text, page_hash
from qtrader.harness.reports import REPORTS, VIEWS, build_report
from qtrader.harness.settings import Agent, RunOn, load_agent, load_permissions, load_settings
from qtrader.markets import Market, MarketDataMissing, load_market
from qtrader.paths import AGENTS, CONFIG, ROOT
from qtrader.tools.bars import DataProblem
from qtrader.tools.materials import ANALYSTS
from qtrader.trading.overview import overview

ABANDONED_AFTER = timedelta(hours=2)
TRIES = 2  # times a step is started again if the program running it was closed


def _was_cut_off(row: dict[str, Any]) -> bool:
    return row["status"] == "blocked" and "was cut off" in (row["problem"] or "")


class Blocked(RuntimeError):
    """The task cannot go on. The message says why."""


class Refused(RuntimeError):
    """This one request is not allowed. The message is safe to show to the model."""


class Preparing(Refused):
    """Not yet, but soon: another program is fetching what is needed."""


@dataclass
class Task:
    id: str
    agent: Agent
    market: Market
    symbol: str
    instructions: str
    run_on: RunOn
    cycle_id: str | None = None
    step: str | None = None
    change_id: str | None = None
    study_id: str | None = None
    round_id: str | None = None
    research_id: str | None = None
    audit_id: str | None = None
    sim_id: str | None = None
    look_id: str | None = None
    status: str = "queued"
    began: datetime | None = None
    material: Material | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)
    starts: int = 0  # times Claude Code started an agent on it
    fresh_from: int = 0  # the calls before this one were made by an agent that ended without a result
    answer: dict[str, Any] | None = None
    attempts: int = 0
    rejections: list[list[str]] = field(default_factory=list)
    problem: str | None = None
    handoff: Path | None = None

    @property
    def looks(self) -> list[dict[str, Any]]:
        """What the agent now at work has looked at."""
        return [call for call in self.calls[self.fresh_from :] if call["allowed"]]

    @property
    def brief(self) -> str:
        """What the agent is told, word for word."""
        return f"Task {self.id}: {self.material.brief}\n\n{self.instructions}".strip()


class Desk:
    def __init__(
        self,
        root: Path = ROOT,
        config: Path = CONFIG,
        agents: Path = AGENTS,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.root, self.config, self.agents, self.clock = root, config, agents, clock
        self.permissions = load_permissions(config)
        self.settings = load_settings(config)
        self.home = load_market(self.settings.home_market)
        self.tasks: dict[str, Task] = {}
        self._handed_out: set[str] = set()
        self._lock = threading.RLock()

    @property
    def halted(self) -> bool:
        return (self.root / "HALT").exists()

    def today(self) -> datetime:
        """When the current day began in the home market."""
        return self.clock().astimezone(self.home.tz).replace(hour=0, minute=0, second=0, microsecond=0)

    # --- opening a task ---------------------------------------------------

    def start_task(self, role: str, market_code: str, symbol: str, instructions: str, run_on: RunOn) -> Task:
        """Have one analyst study one stock, outside a trading cycle."""
        if role not in ANALYSTS:
            raise Refused(f"{role} works only inside a trading cycle. Use start_cycle.")
        market = load_market(market_code)

        def material(connection: Any) -> Material:
            return ANALYSTS[role](connection, market, symbol, self.clock(), self.settings)

        return self.open_task(role, market, symbol, instructions, run_on, material)

    def open_task(
        self,
        role: str,
        market: Market,
        symbol: str,
        instructions: str,
        run_on: RunOn,
        material: Callable[[Any], Material],
        cycle_id: str | None = None,
        step: str | None = None,
        change_id: str | None = None,
        study_id: str | None = None,
        round_id: str | None = None,
        research_id: str | None = None,
        audit_id: str | None = None,
        sim_id: str | None = None,
        look_id: str | None = None,
    ) -> Task:
        """Open a task and check everything that can be checked before a model is used."""
        agent = load_agent(role, self.agents, self.config)
        with self._lock:
            self._close_abandoned()
            task = self._open(
                Task(
                    "",
                    agent,
                    market,
                    symbol,
                    instructions,
                    run_on,
                    cycle_id,
                    step,
                    change_id,
                    study_id,
                    round_id,
                    research_id,
                    audit_id,
                    sim_id,
                    look_id,
                )  # fmt: skip
            )
            try:
                if self.halted:
                    raise Blocked("the desk is halted")
                if not market.enabled:
                    raise Blocked(f"{market.name} is switched off")
                with db.connect() as connection:
                    task.material = material(connection)
                self._reserve(task)
            except (Blocked, DataProblem, MarketDataMissing) as reason:
                self.block(task, str(reason))
            self.tasks[task.id] = task
            return task

    def _open(self, task: Task) -> Task:
        now, limits = self.clock(), task.agent.limits
        with db.connect() as connection:
            number = connection.execute("SELECT nextval('desk.task_number') AS n").fetchone()["n"]
            task.id = f"T-{now.astimezone(self.home.tz):%Y}-{number:04d}"
            connection.execute(
                "INSERT INTO desk.tasks (id, role, send_to, instrument_id, instructions, run_on, budget_usd, "
                "created_at, cycle_id, step, change_id, study_id, round_id, research_id, audit_id, sim_id, "
                "look_id) VALUES (%s, %s, %s, "
                "(SELECT id FROM market.instruments WHERE market = %s AND symbol = %s), "
                "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    task.id,
                    task.agent.role,
                    limits.hands_to,
                    task.market.code,
                    task.symbol,
                    task.instructions,
                    task.run_on,
                    limits.budget_usd if task.run_on == "api" else None,
                    now,
                    task.cycle_id,
                    task.step,
                    task.change_id,
                    task.study_id,
                    task.round_id,
                    task.research_id,
                    task.audit_id,
                    task.sim_id,
                    task.look_id,
                ),
            )
            opened = {"task": task.id, "role": task.agent.role, "symbol": task.symbol, "run_on": task.run_on}
            db.record_event(connection, "harness", "task.opened", opened)
        return task

    def _reserve(self, task: Task) -> None:
        """Count this run against today's limits, then mark it as running.

        Runs that have not finished count at their full budget, so a group cannot overshoot together.
        """
        with db.connect() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(7300002)")
            runs = self._runs_today(connection, task.run_on)
            limit = self.permissions.daily_runs[task.run_on]
            if runs >= limit:
                raise Blocked(f"today's limit of {limit} agent runs is used up")
            if task.run_on == "api":
                self._check_budget(connection, task.agent.limits.budget_usd)
            task.began = self.clock()
            connection.execute(
                "UPDATE desk.tasks SET status = 'running', began_at = %s WHERE id = %s", (task.began, task.id)
            )
            for name, page in task.material.pages.items():
                connection.execute(
                    "INSERT INTO desk.pages VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                    (page_hash(page), name, as_text(page), task.began),
                )
        task.status = "running"

    def _runs_today(self, connection: Any, run_on: RunOn) -> int:
        return connection.execute(
            "SELECT count(*) AS n FROM desk.tasks WHERE run_on = %s AND began_at >= %s",
            (run_on, self.today()),
        ).fetchone()["n"]

    def runs_left(self, run_on: RunOn) -> int:
        with db.connect() as connection:
            return max(self.permissions.daily_runs[run_on] - self._runs_today(connection, run_on), 0)

    def _check_budget(self, connection: Any, budget: Decimal) -> None:
        row = connection.execute(
            "SELECT (SELECT COALESCE(sum(cost_usd), 0) FROM desk.agent_calls "
            "        WHERE finished_at >= %s) AS spent, "
            "       (SELECT COALESCE(sum(budget_usd), 0) FROM desk.tasks "
            "        WHERE status = 'running') AS reserved",
            (self.today(),),
        ).fetchone()
        limit = self.permissions.daily_budget_usd
        if row["spent"] + row["reserved"] + budget > limit:
            raise Blocked(
                f"today's budget of ${limit:.2f} would be passed: ${row['spent']:.2f} spent, "
                f"${row['reserved']:.2f} in use, ${budget:.2f} needed"
            )

    # --- while the agent works --------------------------------------------

    def _find(self, task_id: str) -> Task:
        task = self.tasks.get(task_id)
        if task is None:
            raise Refused(f"{task_id} is not a task in this session. Ask for one with start_task.")
        self.close_if_late(task)
        if task.status != "running":
            raise Refused(f"{task_id} is closed: {task.problem or task.status}")
        return task

    def close_if_late(self, task: Task) -> None:
        limit = task.agent.limits.timeout_seconds
        if task.run_on == "plan" and task.status == "running":
            if self.clock() - task.began > timedelta(seconds=limit):
                self.block(task, f"{task.agent.role} took longer than {limit:g} seconds")

    def agent_started(self, role: str, message: str) -> None:
        """Claude Code starts an agent with this message. The hook says so, after it allowed the start.

        If a running task is started again, its agent ended without a result. The new one has seen nothing,
        so it gets its own looks and has to read its page itself. Tries, time and runs per day
        still count for the whole task.
        """
        named = re.match(r"\s*Task (T-\d{4}-\d+):", message)
        task = self.tasks.get(named[1]) if named else None
        if task is None or task.status != "running" or task.agent.role != role:
            return
        task.starts += 1
        if task.starts > 1:
            task.fresh_from = len(task.calls)
            again = {"task": task.id, "role": task.agent.role, "start": task.starts}
            with db.connect() as connection:
                db.record_event(connection, "harness", "task.started_again", again)

    def look(self, task_id: str, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Show one of the pages prepared for this task, or work something out for it."""
        with self._lock:
            task = self._find(task_id)
            limit, material, reason = task.agent.limits.max_tool_calls, task.material, None
            if self.halted:
                reason = "the desk is halted"
            elif tool not in material.pages and tool not in material.helpers:
                reason = f"{tool} has nothing for {task.id}"
            elif len(task.looks) >= limit:
                reason = f"the limit of {limit} looks at the data is used up. Submit your view."
            if reason:
                self.note_call(task, tool, reason)
                raise Refused(reason)
            if tool in material.pages:
                parts, number = material.parts(tool), (arguments or {}).get("page") or 1
                if number not in range(1, len(parts) + 1):
                    reason = f"{tool} has no page {number}. It has {len(parts)}, counted from 1"
                    self.note_call(task, tool, reason)
                    raise Refused(reason)
                self.note_call(task, tool, None, **({"page": number} if len(parts) > 1 else {}))
                return parts[number - 1]
            try:
                answer = material.helpers[tool](arguments or {})
            except Refused as refused:
                self.note_call(task, tool, str(refused), arguments=arguments)
                raise
            self.note_call(task, tool, None, arguments=arguments, answer=answer)
            return answer

    @staticmethod
    def note_call(task: Task, tool: str, refused: str | None, **details: Any) -> None:
        note = {"tool": tool, "allowed": refused is None} | details
        task.calls.append(note | ({"reason": refused} if refused else {}))

    def submit(self, task_id: str, role: str, answer: dict[str, Any]) -> str:
        """Judge an answer. The reply tells the agent whether it was accepted and, if not, why."""
        with self._lock:
            task = self._find(task_id)
            if task.agent.role != role:
                raise Refused(f"{task_id} belongs to {task.agent.role}")
            task.attempts += 1
            task.answer = answer
            problems = self._judge(task, answer)
            if not problems:
                return f"Accepted as {task.handoff.name}. The task is done."
            task.rejections.append(problems)
            left = self.permissions.max_repairs + 1 - task.attempts
            if left <= 0:
                self.block(task, f"rejected {task.attempts} times. Last problems: {'; '.join(problems)}")
                return f"Rejected for the last time, so the task is blocked: {'; '.join(problems)}"
            listed = "\n".join(f"- {problem}" for problem in problems)
            return f"Rejected:\n{listed}\nCorrect these points and submit again. Tries left: {left}."

    def _judge(self, task: Task, answer: dict[str, Any]) -> list[str]:
        role, material = task.agent.role, task.material
        read = {call.get("page", 1) for call in task.looks if call["tool"] == material.must_read}
        if not read:
            return [f"you answered without calling {material.must_read}, so there is no evidence"]
        unread = [n for n in range(1, len(material.parts(material.must_read)) + 1) if n not in read]
        if unread:
            return [f"you have not read page {', '.join(map(str, unread))} of {material.must_read} yet"]
        try:
            view = VIEWS[role].model_validate(answer)
        except ValidationError as error:
            return [f"{'.'.join(map(str, e['loc'])) or 'answer'}: {e['msg']}" for e in error.errors()]
        if material.check and (found := material.check(answer)):
            return found
        report = build_report(role, self.head(task), material.facts, view)
        output = self._write(f"runs/{task.id}/{role}.json", report.model_dump_json(indent=2))
        handoff = Handoff(
            task_id=task.id,
            from_role=role,
            to_role=task.agent.limits.hands_to,
            status=view.status,
            output=output.relative_to(self.root).as_posix(),
            evidence=material.evidence,
            done_check="pass",
            as_of=material.as_of,
            expires_at=task.market.next_close(material.as_of),
            confidence=min(max(view.confidence, 0), 1),
            open_questions=view.open_questions or "none",
        )
        draft = self._write(f"runs/{task.id}/{role}.handoff.yaml", handoff.to_yaml())
        with db.connect() as connection:
            problems = check_handoff(draft, self.root, self.clock(), connection)
        if not problems:
            self._publish(task, handoff, draft, output)
        return problems

    @staticmethod
    def head(task: Task) -> dict[str, Any]:
        """What code writes at the top of a report."""
        return {
            "task_id": task.id,
            "market": task.market.code,
            "symbol": task.symbol,
            "currency": task.market.currency,
            "as_of": task.material.as_of,
        }

    # --- closing a task ---------------------------------------------------

    def block(self, task: Task, reason: str) -> None:
        now = self.clock()
        handoff = Handoff(
            task_id=task.id,
            from_role=task.agent.role,
            to_role="ceo",
            status="blocked",
            output=None,
            evidence=[],
            done_check="fail: " + " ".join(reason.split()),
            as_of=now,
            expires_at=now + timedelta(days=1),
            confidence=None,
            open_questions=[reason],
        )
        draft = self._write(f"runs/{task.id}/{task.agent.role}.handoff.yaml", handoff.to_yaml())
        task.problem = reason
        self._publish(task, handoff, draft, None)

    def _publish(self, task: Task, handoff: Handoff, draft: Path, output: Path | None) -> None:
        """Only registered handoffs reach the handoffs folder."""
        final = self.root / "handoffs" / f"{task.id}.{handoff.from_role}.yaml"
        digest = sha256(draft.read_bytes())
        with db.connect() as connection:
            connection.execute(
                "INSERT INTO desk.handoffs (task_id, from_role, to_role, status, path, sha256, output_path, "
                "output_sha256, as_of, expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    task.id,
                    handoff.from_role,
                    handoff.to_role,
                    handoff.status,
                    final.relative_to(self.root).as_posix(),
                    digest,
                    handoff.output,
                    sha256(output.read_bytes()) if output else None,
                    handoff.as_of,
                    handoff.expires_at,
                ),
            )
            connection.execute(
                "UPDATE desk.tasks SET status = %s, problem = %s, finished_at = %s WHERE id = %s",
                (handoff.status, task.problem, self.clock(), task.id),
            )
            db.record_event(
                connection,
                task.agent.role,
                f"handoff.{handoff.status}",
                {"task": task.id, "sha256": digest, "problem": task.problem},
            )
            final.parent.mkdir(parents=True, exist_ok=True)
            os.replace(draft, final)
        task.status, task.handoff = handoff.status, final
        if task.run_on == "plan" and task.began:
            # Claude Code reports neither the model nor a price, so they stay empty.
            self.record_run(task, handoff.status)

    def _write(self, relative: str, text: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_bytes(text.encode())
        os.replace(temporary, path)
        return path

    def record_run(
        self,
        task: Task,
        outcome: str,
        model: str | None = None,
        cost: Decimal | None = None,
        turns: int | None = None,
        session: str | None = None,
    ) -> None:
        """Store what was asked, seen and answered, so that any decision can be replayed."""
        with db.connect() as connection:
            connection.execute(
                "INSERT INTO desk.agent_calls (task_id, role, attempts, model, system_sha256, system_prompt, "
                "prompt, tool_calls, output, outcome, problems, cost_usd, turns, session_id, started_at, "
                "finished_at, pages) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    task.id,
                    task.agent.role,
                    task.attempts,
                    model,
                    task.agent.system_sha256,
                    task.agent.system_prompt,
                    task.brief if task.material else task.instructions,
                    Jsonb(task.calls),
                    Jsonb(task.answer) if task.answer is not None else None,
                    outcome,
                    Jsonb(task.rejections),
                    cost,
                    turns,
                    session,
                    task.began,
                    self.clock(),
                    Jsonb({n: page_hash(p) for n, p in task.material.pages.items()} if task.material else {}),
                ),
            )

    def _close_abandoned(self) -> None:
        """Close runs whose window or computer was shut before they answered."""
        with db.connect() as connection:
            rows = connection.execute(
                "UPDATE desk.tasks SET status = 'blocked' WHERE status = 'running' AND began_at < %s "
                "RETURNING id, role, instructions, run_on, began_at, budget_usd",
                (self.clock() - ABANDONED_AFTER,),
            ).fetchall()
        for row in rows:
            self.close_lost(row)

    def close_lost(self, row: dict[str, Any]) -> None:
        """Close a run that no living program is working on any more."""
        agent = load_agent(row["role"], self.agents, self.config)
        task = Task(row["id"], agent, self.home, "", row["instructions"], row["run_on"], status="running")
        task.began = row["began_at"]
        self.block(task, "the run was cut off before it answered")
        if task.run_on != "plan" and task.began:  # its cost is unknown, so its whole budget is counted
            self.record_run(task, "abandoned", cost=row["budget_usd"])

    # --- steps of a cycle, a change, a study or a round ---------------------------------------

    def step_task(
        self,
        belongs_to: Literal[
            "cycle_id", "change_id", "study_id", "round_id", "research_id", "audit_id", "sim_id", "look_id"
        ],
        number: str,
        step: str,
        start: Callable[[], Task],
    ) -> Task | str:
        """The task of one step. A running one is returned as it is, and a finished one by its id.

        If the program that ran it was closed, the step starts again, but only `TRIES` times in all.
        """
        with db.connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM desk.tasks WHERE {belongs_to} = %s AND step = %s "
                "ORDER BY created_at DESC, id DESC",
                (number, step),
            ).fetchall()
        if rows:
            last = rows[0]
            mine = self.tasks.get(last["id"])
            if mine and mine.status == "running":
                self.close_if_late(mine)
                return mine
            if last["status"] in ("ready", "needs_decision", "blocked") and not _was_cut_off(last):
                return last["id"]
            if last["status"] in ("queued", "running"):  # its program was closed, because we hold the place
                self.close_lost(last)
            if len(rows) >= TRIES:
                return last["id"]
        return start()

    def order(self, task: Task) -> dict[str, Any]:
        """What whoever starts the agents is told about this one."""
        order = {"agent": task.agent.role, "task_id": task.id, "message": task.brief}
        if task.id in self._handed_out:
            order["note"] = "You were given this one before. Start it again only if it has ended."
        self._handed_out.add(task.id)
        return order

    def answer(self, task_id: str) -> dict[str, Any]:
        """What the next step may use: only an answer that still passes every check on its file."""
        found = self.result(task_id)
        if found["status"] not in ("ready", "needs_decision"):
            return {"task_id": task_id, "status": "blocked", "problem": found["problem"]}
        view = found["report"]["view"]
        return {"task_id": task_id, "status": found["status"], "problem": None, "view": view}

    # --- for the person or agent in charge --------------------------------

    def result(self, task_id: str) -> dict[str, Any]:
        with db.connect() as connection:
            row = connection.execute(
                "SELECT t.status, t.problem, h.path, h.output_path FROM desk.tasks t "
                "LEFT JOIN desk.handoffs h ON h.task_id = t.id WHERE t.id = %s",
                (task_id,),
            ).fetchone()
            if row is None:
                raise Refused(f"there is no task {task_id}")
            found = {"task_id": task_id, "status": row["status"], "problem": row["problem"]}
            if row["output_path"]:
                problems = check_handoff(self.root / row["path"], self.root, self.clock(), connection)
                if problems:
                    return found | {"status": "failed its check", "problem": "; ".join(problems)}
                role = row["path"].split(".")[-2]
                content = (self.root / row["output_path"]).read_text(encoding="utf-8")
                report = REPORTS[role].model_validate_json(content)
                found["report"] = report.model_dump(mode="json", exclude={"facts"})
        return found

    def status(self, run_on: RunOn) -> dict[str, Any]:
        now = self.clock()
        with db.connect() as connection:
            stocks = connection.execute(
                "SELECT i.symbol, i.market, i.is_synthetic, max(b.trading_date) AS prices_until "
                "FROM market.instruments i LEFT JOIN market.bars b ON b.instrument_id = i.id "
                "GROUP BY i.id ORDER BY i.symbol LIMIT 200"
            ).fetchall()
            books = overview(connection, self.home, now)
        return {
            "halted": self.halted,
            "agents": sorted(self.permissions.roles),
            "runs_left_today": self.runs_left(run_on),
            "market": f"{self.home.name}: {str(self.home.session_at(now)).replace('_', ' ')}",
            "last_close": self.home.last_close(now).isoformat(),
            "books": books,
            "stocks": [
                {
                    "symbol": s["symbol"],
                    "market": s["market"],
                    "prices_until": s["prices_until"] and s["prices_until"].isoformat(),
                    "made_up": s["is_synthetic"],
                }
                for s in stocks
            ],
        }
