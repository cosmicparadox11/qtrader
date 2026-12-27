"""Work that a few agents do one after the other, outside the trading cycle: a model study, a community round.

Its state is a row in a table, so any program can go on where the last one stopped. Code fixes the order.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, ClassVar

import psycopg
from psycopg.rows import dict_row

from qtrader import db
from qtrader.harness.desk import Desk, Refused, Task
from qtrader.harness.settings import RunOn


class TeamWork:
    name: ClassVar[str]  # what it is called in messages
    kind: ClassVar[str]  # what it is called in answers and in the audit trail
    table: ClassVar[str]
    column: ClassVar[str]  # of desk.tasks
    numbers: ClassVar[str]
    prefix: ClassVar[str]
    lock: ClassVar[int]
    actor: ClassVar[str]
    working: ClassVar[tuple[str, ...]]
    start_text: ClassVar[str]
    report_text: ClassVar[str]

    def __init__(self, desk: Desk):
        self.desk = desk
        self.id: str | None = None
        self._held: psycopg.Connection | None = None

    # --- what each kind of work fills in ------------------------------------

    def steps(self) -> dict[str, Callable[[dict[str, Any]], Task | None]]:
        """What to do in each state: hand out a task, or move on and return None."""
        raise NotImplementedError

    def ready(self, connection: psycopg.Connection) -> None:
        """Refuse here, before any agent runs, if there is nothing to work with."""

    def report(self, connection: psycopg.Connection, row: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    # --- the same for all of them -------------------------------------------

    def start(self, run_on: RunOn) -> dict[str, Any]:
        """Begin, or go on with work that was cut off."""
        if self.desk.halted:
            raise Refused("the desk is halted")
        self._hold()
        try:
            with db.connect() as connection:
                open_one = connection.execute(
                    f"SELECT id FROM {self.table} WHERE status = ANY(%s) ORDER BY created_at LIMIT 1",
                    (list(self.working),),
                ).fetchone()
                if not open_one:
                    self.ready(connection)
                self.id = open_one["id"] if open_one else self._new(connection, run_on)
                connection.execute(f"UPDATE {self.table} SET run_on = %s WHERE id = %s", (run_on, self.id))
            return self.next()
        except BaseException:
            self._let_go()
            raise

    def _hold(self) -> None:
        """Only one program may do this work. The database frees the place if that program dies."""
        if self._held:
            return
        held = psycopg.connect(db.database_url(), autocommit=True, row_factory=dict_row)
        if not held.execute("SELECT pg_try_advisory_lock(%s) AS mine", (self.lock,)).fetchone()["mine"]:
            held.close()
            raise Refused(f"another window is working on a {self.name} right now")
        self._held = held

    def _let_go(self) -> None:
        if self._held:
            self._held.close()
        self._held = self.id = None

    def _new(self, connection: psycopg.Connection, run_on: RunOn) -> str:
        now = self.desk.clock()
        number = connection.execute(f"SELECT nextval('{self.numbers}') AS n").fetchone()["n"]
        new = f"{self.prefix}-{now.astimezone(self.desk.home.tz):%Y}-{number:04d}"
        connection.execute(
            f"INSERT INTO {self.table} (id, run_on, created_at) VALUES (%s, %s, %s)", (new, run_on, now)
        )
        db.record_event(connection, "person", f"{self.kind}.asked", {self.kind: new})
        return new

    def next(self) -> dict[str, Any]:
        """Take in the answer that is ready, then name the agent to start, or give the report."""
        if not self.id:
            raise Refused(f"no {self.name} is under way. Use start_{self.kind}.")
        with self.desk._lock:
            while True:
                row = self._row()
                if row["status"] not in self.working:
                    with db.connect() as connection:
                        report = {self.kind: row["id"]} | self.report(connection, row)
                    self._let_go()
                    return {self.kind: row["id"], "do": self.report_text, "report": report}
                if task := self.steps()[row["status"]](row):
                    return {self.kind: row["id"], "do": self.start_text, "agents": [self.desk.order(task)]}

    def _row(self) -> dict[str, Any]:
        with db.connect() as connection:
            return connection.execute(f"SELECT * FROM {self.table} WHERE id = %s", (self.id,)).fetchone()

    def set_status(
        self,
        connection: psycopg.Connection,
        status: str,
        summary: str | None = None,
        problem: str | None = None,
    ) -> None:
        done = None if status in self.working else self.desk.clock()
        connection.execute(
            f"UPDATE {self.table} SET status = %s, summary = coalesce(%s, summary), problem = %s, "
            "finished_at = %s WHERE id = %s",
            (status, summary, problem, done, self.id),
        )
        db.record_event(connection, self.actor, f"{self.kind}.{status}", {self.kind: self.id, "why": problem})

    def ask(
        self, row: dict[str, Any], role: str, material: Any, needed: bool = True
    ) -> Task | dict[str, Any] | None:
        """A running task, a finished answer, or None if the agent could not do it. Then the work ends,
        unless the agent was not `needed`."""
        key = f"{role}:{row['status']}"

        def start() -> Task:
            return self.desk.open_task(
                role,
                self.desk.home,
                "DESK",
                "",
                row["run_on"],
                material,
                step=key,
                **{self.column: row["id"]},
            )

        found = self.desk.step_task(self.column, row["id"], key, start)
        if isinstance(found, Task) and found.status == "running":
            return found
        answer = self.desk.answer(found if isinstance(found, str) else found.id)
        if answer["status"] == "ready":
            return answer["view"]
        if not needed:
            return None
        asks = "; ".join(answer.get("view", {}).get("open_questions", []))
        with db.connect() as connection:
            self.set_status(connection, "stopped", None, f"{role}: {answer['problem'] or asks}")
        return None
