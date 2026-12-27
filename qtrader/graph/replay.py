"""Plays a finished cycle again from what was stored, and compares every step with what happened then.

It uses no model, no prices and no clock. It rebuilds each agent's report from the pages it was shown and the
answer it gave, works out each code decision again, and runs the graph again to see that it takes the same
path.
"""

from __future__ import annotations

import json
from typing import Any

import psycopg
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from qtrader import db
from qtrader.graph import flow
from qtrader.graph.conductor import step_key
from qtrader.graph.services import decide
from qtrader.harness.handoff import sha256
from qtrader.harness.material import page_hash
from qtrader.harness.reports import REPORTS


class Recorded:
    """Stands in for the code steps and gives the decisions that were stored."""

    def __init__(self, decisions: list[dict[str, Any]]):
        self.found = {(d["symbol"], d["step"], d["round"]): d["output"] for d in decisions}

    def _step(self, name: str, state: dict) -> dict[str, Any]:
        return dict(self.found[(state["symbol"], name, state.get("round", 0))])

    def _desk_step(self, name: str) -> dict[str, Any]:
        return dict(self.found[("DESK", name, 0)])

    def opening(self, state: dict) -> dict[str, Any]:
        return self._desk_step("opening")

    def explain(self, state: dict) -> dict[str, Any]:
        return self._desk_step("explain")

    def review(self, state: dict) -> dict[str, Any]:
        return self._desk_step("review")

    def learn(self, state: dict) -> dict[str, Any]:
        return self._desk_step("learn")

    def screen(self, state: dict) -> dict[str, Any]:
        return self._step("screen", state)

    def risk(self, state: dict) -> dict[str, Any]:
        return self._step("risk", state)

    def approve(self, state: dict) -> dict[str, Any]:
        found = self._step("approve", state)
        if found["problems"]:
            return found
        waits = {"result": "waits for you", "why": "; ".join(found["needs_person"])}
        return found | {"ticket": -1} | (waits if found["needs_person"] else {})

    def place(self, state: dict) -> dict[str, Any]:
        found = self._step("place", state)
        return found if found["problems"] else found | {"result": "order queued", "why": ""}

    def drop(self, state: dict) -> dict[str, Any]:
        return self._step("drop", state)


def _load(connection: psycopg.Connection, cycle_id: str) -> tuple[dict, list[dict], list[dict]]:
    cycle = connection.execute("SELECT * FROM desk.cycles WHERE id = %s", (cycle_id,)).fetchone()
    if cycle is None:
        raise LookupError(f"there is no cycle {cycle_id}")
    if cycle["status"] == "running":
        raise LookupError(f"{cycle_id} has not ended yet")
    tasks = connection.execute(
        "SELECT t.id, t.role, t.step, t.status, t.problem, c.output, c.pages, c.tool_calls, h.output_path, "
        "h.output_sha256 FROM desk.tasks t LEFT JOIN desk.agent_calls c ON c.task_id = t.id "
        "LEFT JOIN desk.handoffs h ON h.task_id = t.id WHERE t.cycle_id = %s ORDER BY t.created_at, t.id",
        (cycle_id,),
    ).fetchall()
    decisions = connection.execute(
        "SELECT * FROM desk.decisions WHERE cycle_id = %s ORDER BY id", (cycle_id,)
    ).fetchall()
    return cycle, tasks, decisions


def _check_agent(connection: psycopg.Connection, task: dict, root: Any) -> str:
    """Judge the stored answer again, against the stored pages."""
    if task["status"] == "blocked":
        return "ok" if task["problem"] else "blocked without a reason"
    for name, digest in task["pages"].items():
        page = connection.execute("SELECT content FROM desk.pages WHERE sha256 = %s", (digest,)).fetchone()
        if page is None or page_hash(json.loads(page["content"])) != digest:
            return f"the page {name} is missing or was changed"
    content = (root / task["output_path"]).read_bytes()
    if sha256(content) != task["output_sha256"]:
        return "the report was changed"
    report = REPORTS[task["role"]].model_validate_json(content)
    if report.view.model_dump(mode="json") != type(report.view).model_validate(task["output"]).model_dump(
        mode="json"
    ):
        return "the report does not hold the answer the agent gave"
    problems = report.problems()
    return "ok" if not problems else f"it would be rejected now: {'; '.join(problems)}"


def replay(cycle_id: str, root: Any) -> list[tuple[str, str]]:
    """Each step and "ok", or what differs. The last line is the path through the graph."""
    lines: list[tuple[str, str]] = []
    with db.connect() as connection:
        cycle, tasks, decisions = _load(connection, cycle_id)
        for task in tasks:
            lines.append((task["step"], _check_agent(connection, task, root)))
    for decision in decisions:
        same = decide(decision["step"], decision["input"]) == decision["output"]
        name = f"{decision['step']}:{decision['symbol']}:{decision['round']}"
        lines.append((name, "ok" if same else "the same input now gives another decision"))

    if cycle["flow"] != flow.VERSION:
        return [*lines, ("path", f"not walked, because this cycle followed version {cycle['flow']}")]

    last = {task["step"]: task for task in tasks}  # a step that was started again counts once
    graph = flow.build(Recorded(decisions), InMemorySaver())
    config = {"configurable": {"thread_id": cycle_id}}
    graph.invoke({"cycle_id": cycle_id}, config)
    walked = set()
    while pending := graph.get_state(config).interrupts:
        answers = {}
        for item in pending:
            key = step_key(item.value)
            if key not in last:
                return [*lines, ("path", f"it now asks for {key}, which never ran")]
            walked.add(key)
            task = last[key]
            answers[item.id] = {
                "task_id": task["id"],
                "status": task["status"],
                "problem": task["problem"],
            } | ({"view": task["output"]} if task["status"] != "blocked" else {})
        graph.invoke(Command(resume=answers), config)
    ended = graph.get_state(config).values.get("outcomes") or {}
    now = {s: (o["result"], o["by"]) for s, o in ended.items()}
    then = {s: (o["result"], o["by"]) for s, o in cycle["report"]["outcomes"].items()}
    if walked != set(last) or now != then:
        return [*lines, ("path", f"it now ends as {now}, and then it ended as {then}")]
    return [*lines, ("path", "ok")]
