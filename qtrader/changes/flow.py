"""Takes a request through the tech team: plan, build, test, secure, review, release. Code fixes the order.

The state of a change is its row in ops.changes, so any program can go on where the last one stopped.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from qtrader import db
from qtrader.changes import browser, checks, release
from qtrader.changes.files import DASHBOARD, SITE, WRITERS, NotAllowed, Workcopy, needs_person, page_reader
from qtrader.harness.desk import Blocked, Desk, Refused, Task
from qtrader.harness.material import Material
from qtrader.harness.settings import RunOn
from qtrader.paths import CODE
from qtrader.security.risky import risky_lines

Reader = Callable[[str], str | None]
MOST_ROUNDS = 3
WORKING = ("planning", "building", "testing", "securing", "reviewing")
START = "Start this agent now with exactly its message. When it has ended, call next_change_step."
REPORT = "The change has come to an end for now. Tell the user what happened, using only this report."
MOST_LINES = 400
READING_ORDER = (  # of get_change. What was asked for comes before how it was done
    *("request", "parts", "done_when", "stage", "round", "files", "needs_the_user_to_release"),
    *("code_checks", "points", "diff", "reports", "screens"),
)
MOST_HITS = 40

NEXT = {
    "released": "It is live. Reload the dashboard. To undo it: uv run python -m qtrader rollback {id}",
    "waiting_close": "It passed. It goes live by itself after the market closes, while the watch is running.",
    "waiting_person": (
        "It passed every review, but only the user can release it. They can read it with "
        "`uv run python -m qtrader change {id}` and release it with `uv run python -m qtrader release {id}`."
    ),
    "refused": "Nothing was changed.",
    "stopped": "Nothing was changed. The user can ask again with more detail.",
}


class ChangeDesk:
    def __init__(self, desk: Desk, code: Path = CODE):
        self.desk, self.code = desk, code
        self.change_id: str | None = None
        self._held: psycopg.Connection | None = None

    # --- starting and ending ----------------------------------------------

    def start(self, request: str | None, run_on: RunOn) -> dict[str, Any]:
        """Begin a change with the person's own words, or go on with one that was cut off."""
        if self.desk.halted:
            raise Refused("the desk is halted")
        self._hold()
        try:
            open_one = self._unfinished()
            if open_one and request and request.strip() != open_one["request"]:
                raise Refused(
                    f"{open_one['id']} is not finished: {open_one['request']!r}. Call start_change without a "
                    f"request to go on with it, or have the user drop it: uv run python -m qtrader refuse "
                    f"{open_one['id']}"
                )
            if not open_one and not (request and request.strip()):
                raise Refused("no change is under way. Give the user's request.")
            self.change_id = open_one["id"] if open_one else self._new(request.strip(), run_on)
            with db.connect() as connection:
                connection.execute(
                    "UPDATE ops.changes SET run_on = %s WHERE id = %s", (run_on, self.change_id)
                )
            return self.next()
        except BaseException:
            self._release_hold()
            raise

    def _hold(self) -> None:
        """Only one program may work on changes. The database frees the place if this program dies."""
        if self._held:
            return
        held = psycopg.connect(db.database_url(), autocommit=True, row_factory=dict_row)
        if not held.execute("SELECT pg_try_advisory_lock(7300007) AS mine").fetchone()["mine"]:
            held.close()
            raise Refused("another window is working on a change right now")
        self._held = held

    def _release_hold(self) -> None:
        if self._held:
            self._held.close()
        self._held = self.change_id = None

    @staticmethod
    def _unfinished() -> dict[str, Any] | None:
        with db.connect() as connection:
            return connection.execute(
                "SELECT * FROM ops.changes WHERE status = ANY(%s) ORDER BY created_at LIMIT 1",
                (list(WORKING),),
            ).fetchone()

    def _new(self, request: str, run_on: RunOn) -> str:
        now = self.desk.clock()
        with db.connect() as connection:
            number = connection.execute("SELECT nextval('ops.change_number') AS n").fetchone()["n"]
            change_id = f"CH-{now.astimezone(self.desk.home.tz):%Y}-{number:04d}"
            connection.execute(
                "INSERT INTO ops.changes (id, request, run_on, created_at) VALUES (%s, %s, %s, %s)",
                (change_id, request, run_on, now),
            )
            db.record_event(connection, "person", "change.asked", {"change": change_id, "request": request})
        return change_id

    # --- the steps --------------------------------------------------------

    def next(self) -> dict[str, Any]:
        """Take in the answer that is ready, then name the agent to start, or give the report."""
        if not self.change_id:
            raise Refused("no change is under way. Use start_change.")
        with self.desk._lock:
            while True:
                change = self._change()
                if change["status"] not in WORKING:
                    return self._finish(change)
                step = {
                    "planning": self._plan,
                    "building": self._build,
                    "testing": self._test,
                    "securing": self._secure,
                    "reviewing": self._review,
                }[change["status"]]
                if task := step(change):
                    return {"change": change["id"], "do": START, "agents": [self.desk.order(task)]}

    def _change(self) -> dict[str, Any]:
        with db.connect() as connection:
            return connection.execute("SELECT * FROM ops.changes WHERE id = %s", (self.change_id,)).fetchone()

    def _set(self, **values: Any) -> None:
        if values.get("status") in ("refused", "stopped"):
            values["finished_at"] = self.desk.clock()
        names = ", ".join(f"{name} = %s" for name in values)  # the names are ours, never an agent's
        plain = [Jsonb(v) if isinstance(v, dict | list) else v for v in values.values()]
        with db.connect() as connection:
            connection.execute(f"UPDATE ops.changes SET {names} WHERE id = %s", (*plain, self.change_id))
            if "status" in values:
                event = {"change": self.change_id, "problem": values.get("problem")}
                db.record_event(connection, "change-desk", f"change.{values['status']}", event)

    def _ask(self, change: dict[str, Any], role: str, material: Any) -> Task | dict[str, Any] | None:
        """A running task, a finished answer, or None if the change ended because the agent could not work."""
        key = f"{role}:{change['status']}:{change['round']}"

        def start() -> Task:
            return self.desk.open_task(
                role, self.desk.home, "DESK", "", change["run_on"], material, step=key, change_id=change["id"]
            )

        found = self.desk.step_task("change_id", change["id"], key, start)
        if isinstance(found, Task) and found.status == "running":
            return found
        answer = self.desk.answer(found if isinstance(found, str) else found.id)
        if answer["status"] == "ready":
            return answer["view"]
        asks = "; ".join(answer.get("view", {}).get("open_questions", []))
        self._set(status="stopped", problem=f"{role}: {answer['problem'] or asks}")
        return None

    def _plan(self, change: dict[str, Any]) -> Task | None:
        view = self._ask(change, "tech-lead", lambda c: self._lead_material(c, change, "plan"))
        if isinstance(view, Task) or view is None:
            return view
        if view["decision"] == "refuse":
            self._set(status="refused", problem=view["reason"])
        else:
            plan = {"parts": view["parts"], "done_when": view["done_when"]}
            self._set(status="building", plan=plan, summary=view["reason"])
        return None

    def _build(self, change: dict[str, Any]) -> Task | None:
        for part in change["plan"]["parts"]:
            role = part["engineer"]
            faults = [f for f in change["feedback"] if self._belongs(f["file"], role, change)]
            if change["round"] > 1 and not faults:
                continue  # nobody found anything wrong with this engineer's part
            view = self._ask(change, role, lambda c, p=part, f=faults: self._work_material(c, change, p, f))
            if isinstance(view, Task) or view is None:
                return view
            if view["decision"] == "cannot":
                self._set(status="stopped", problem=f"{role}: {view['summary']}")
                return None
        self._set(status="testing")
        return None

    @staticmethod
    def _belongs(file: str, role: str, change: dict[str, Any]) -> bool:
        """A fault goes to whoever may write that file, or to everyone if no engineer here can."""
        team = [part["engineer"] for part in change["plan"]["parts"]]
        owners = [r for r in team if file.startswith(WRITERS[r])]
        return role in (owners or team)

    def _test(self, change: dict[str, Any]) -> Task | None:
        view = self._ask(change, "qa-engineer", lambda c: self._review_material(c, change, "test"))
        if isinstance(view, Task) or view is None:
            return view
        if view["decision"] == "fail":
            self._send_back(change, "qa-engineer", view["problems"])
        else:
            self._set(status="securing")
        return None

    def _secure(self, change: dict[str, Any]) -> Task | None:
        view = self._ask(change, "security-engineer", lambda c: self._review_material(c, change, "security"))
        if isinstance(view, Task) or view is None:
            return view
        if view["decision"] == "fail":
            self._send_back(change, "security-engineer", view["problems"])
        else:
            self._set(status="reviewing")
        return None

    def _review(self, change: dict[str, Any]) -> Task | None:
        view = self._ask(change, "tech-lead", lambda c: self._lead_material(c, change, "review"))
        if isinstance(view, Task) or view is None:
            return view
        if view["decision"] == "send_back":
            self._send_back(change, "tech-lead", view["problems"])
            return None
        now = self.desk.clock()
        with db.connect() as connection:
            files = list(Workcopy(change["id"], self.code).files(connection))
        status = "waiting_person" if needs_person(files) else "waiting_close"
        self._set(status=status, summary=view["reason"], reviewed_at=now)
        if status == "waiting_close":
            release.release_due(self.code, self.desk.home, now)
        return None

    def _send_back(self, change: dict[str, Any], who: str, problems: list[dict[str, str]]) -> None:
        if change["round"] >= MOST_ROUNDS:
            listed = "; ".join(f"{p['file']}: {p['problem']}" for p in problems)
            why = f"after {MOST_ROUNDS} rounds {who} still finds: {listed}"
            self._set(status="stopped", problem=why)
        else:
            self._set(status="building", round=change["round"] + 1, feedback=problems)

    def _finish(self, change: dict[str, Any]) -> dict[str, Any]:
        with db.connect() as connection:
            files = list(Workcopy(change["id"], self.code).files(connection))
        report = {
            "change": change["id"],
            "request": change["request"],
            "status": change["status"].replace("_", " "),
            "what": change["summary"],
            "problem": change["problem"],
            "files": files,
            "rounds": change["round"],
            "next": NEXT[change["status"]].format(id=change["id"]),
        }
        self._release_hold()
        return {"change": report["change"], "do": REPORT, "report": report}

    # --- what each agent sees -----------------------------------------------

    def _material(
        self, page: str, brief: str, content: dict[str, Any], facts: dict[str, Any], helpers: Any
    ) -> Material:
        return Material(
            market=self.desk.home,
            symbol="DESK",
            as_of=self.desk.clock(),
            brief=brief,
            pages={page: content},
            facts=facts,
            helpers=helpers,
            first=READING_ORDER if page == "get_change" else (),
        )

    def _lead_material(self, connection: Any, change: dict[str, Any], stage: str) -> Material:
        if stage == "review":
            return self._review_material(connection, change, "review")
        names = Workcopy(change["id"], self.code).names(connection)
        page = {
            "stage": "plan",
            "request": change["request"],
            "engineers": {role: list(folders) for role, folders in WRITERS.items()},
            "released_by_the_team": ["web/dashboard/"],
            "files": names,
            "recent_changes": [
                {"request": r["request"], "status": r["status"], "problem": r["problem"]}
                for r in connection.execute(
                    "SELECT request, status, problem FROM ops.changes WHERE id <> %s "
                    "ORDER BY created_at DESC LIMIT 5",
                    (change["id"],),
                ).fetchall()
            ],
        }
        facts = {"stage": "plan", "request": change["request"]}
        brief = f"plan change {change['id']}, which the user asked for."
        return self._material(
            "get_change", brief, page, facts, code_readers(Workcopy(change["id"], self.code))
        )

    def _work_material(
        self, connection: Any, change: dict[str, Any], part: dict[str, Any], faults: list[dict[str, str]]
    ) -> Material:
        role, copy = part["engineer"], Workcopy(change["id"], self.code)
        page = {
            "request": change["request"],
            "your_part": part["task"],
            "likely_files": part["files"],
            "done_when": change["plan"]["done_when"],
            "you_may_change": list(WRITERS[role]),
            "files": [n for n in copy.names(connection) if n.startswith(WRITERS[role])],
            "changed_so_far": list(copy.files(connection)),
            "sent_back_because": faults,
        }

        def tell() -> None:
            with db.connect() as fresh:
                material.facts["changed"] = list(copy.files(fresh))

        def write_file(a: dict[str, Any]) -> dict[str, Any]:
            with db.connect() as fresh:
                _or_refuse(copy.write, fresh, role, a["path"], a["content"])
            tell()
            return {"written": a["path"], "changed_so_far": material.facts["changed"]}

        def replace_text(a: dict[str, Any]) -> dict[str, Any]:
            with db.connect() as fresh:
                _or_refuse(copy.replace, fresh, role, a["path"], a["old"], a["new"])
            tell()
            return {"changed": a["path"], "changed_so_far": material.facts["changed"]}

        def delete_file(a: dict[str, Any]) -> dict[str, Any]:
            with db.connect() as fresh:
                _or_refuse(copy.write, fresh, role, a["path"], None)
            tell()
            return {"deleted": a["path"], "changed_so_far": material.facts["changed"]}

        def check(answer: dict[str, Any]) -> list[str]:
            return [] if answer["decision"] == "cannot" else self._checked(change)[0]

        helpers = code_readers(Workcopy(change["id"], self.code)) | {
            "write_file": write_file,
            "replace_text": replace_text,
            "delete_file": delete_file,
        }
        facts = {"changed": list(copy.files(connection))}
        brief = f"build your part of change {change['id']}, round {change['round']}."
        material = self._material("get_work", brief, page, facts, helpers)
        material.check = check
        return material

    def _snapshot(self, change: dict[str, Any]) -> tuple[dict[str, Any], list[str], str, Reader]:
        """The changed files, every file name, the diff, and a way to read any file as the change has it."""
        copy = Workcopy(change["id"], self.code)
        with db.connect() as connection:
            changed, names, diff = copy.files(connection), copy.names(connection), copy.diff(connection)
        return changed, names, diff, page_reader(self.code, changed)

    def _checked(self, change: dict[str, Any]) -> tuple[list[str], list[browser.Seen]]:
        """Run code's own checks on the working copy."""
        changed, names, diff, read = self._snapshot(change)
        return checks.check(changed, names, read, diff)

    def _review_material(self, connection: Any, change: dict[str, Any], stage: str) -> Material:
        copy = Workcopy(change["id"], self.code)
        try:
            problems, seen = self._checked(change)
        except browser.NoBrowser as reason:
            raise Blocked(str(reason)) from reason
        files, answers = copy.files(connection), self._answers(connection, change)
        page = {
            "stage": stage,
            "request": change["request"],
            "parts": change["plan"]["parts"],
            "done_when": change["plan"]["done_when"],
            "round": change["round"],
            "files": list(files),
            "needs_the_user_to_release": needs_person(list(files)),
            "diff": copy.diff(connection),
            "code_checks": problems or ["all passed"],
            "screens": [asdict(s) for s in seen if s.width == browser.WIDTHS[0]],
            "reports": answers,
        }
        facts = {
            "stage": stage,
            "files": list(files),
            "done_when": change["plan"]["done_when"],
            "code_problems": problems,
        }
        helpers = code_readers(copy)
        if stage == "security":
            page["points"] = points = risky_lines(files)
            facts["points"] = [p["point"] for p in points]
            brief = f"check the safety of change {change['id']}."
            return self._material("get_change", brief, page, facts, helpers)
        if stage == "review":
            return self._material("get_change", f"review change {change['id']}.", page, facts, helpers)
        opened: set[str] = set()

        def open_page(a: dict[str, Any]) -> dict[str, Any]:
            seen = self._open_page(change, a)
            opened.add(seen["page"])
            return seen

        def check(answer: dict[str, Any]) -> list[str]:
            shown = any(path.startswith((DASHBOARD, SITE)) for path in files)
            return ["open the pages this change affects with open_page first"] if shown and not opened else []

        helpers["open_page"] = open_page
        material = self._material("get_change", f"test change {change['id']}.", page, facts, helpers)
        material.check = check
        return material

    @staticmethod
    def _answers(connection: Any, change: dict[str, Any]) -> dict[str, Any]:
        """The latest report of everyone who worked on this round."""
        rows = connection.execute(
            "SELECT t.role, c.output FROM desk.tasks t JOIN desk.agent_calls c ON c.task_id = t.id "
            "WHERE t.change_id = %s AND t.status = 'ready' AND t.step NOT LIKE '%%:planning:%%' "
            "ORDER BY t.id",
            (change["id"],),
        ).fetchall()
        return {r["role"]: r["output"] for r in rows}

    def _open_page(self, change: dict[str, Any], a: dict[str, Any]) -> dict[str, Any]:
        _, names, _, read = self._snapshot(change)
        name, width = (
            a["page"].removeprefix(DASHBOARD).replace(SITE, "site/"),
            browser.WIDTHS[bool(a.get("phone"))],
        )
        if name not in checks.pages(names):
            raise Refused(f"there is no page {name}. There are: {', '.join(checks.pages(names))}")
        picture = self.desk.root / "runs" / change["id"] / f"{Path(name).stem}-{width}-{change['round']}.png"
        try:
            seen = asdict(browser.open_one(read, name, width, picture))
        except browser.NoBrowser as reason:
            raise Refused(str(reason)) from reason
        if change["run_on"] == "local":  # most local models cannot look at a picture
            return seen
        return seen | {"picture": picture.relative_to(self.desk.root).as_posix()}


def code_readers(copy: Workcopy) -> dict[str, Any]:
    """The two ways an agent can look at the code: read a file, or search all of them."""

    def read_code(a: dict[str, Any]) -> dict[str, Any]:
        with db.connect() as connection:
            text = _or_refuse(copy.read, connection, a["path"])
        if text is None:
            raise Refused(f"there is no file {a['path']}")
        lines, first = text.splitlines(), max(int(a.get("from_line") or 1), 1)
        part = lines[first - 1 : first - 1 + MOST_LINES]
        return {"path": a["path"], "lines": len(lines), "from_line": first, "text": "\n".join(part)}

    def search_code(a: dict[str, Any]) -> dict[str, Any]:
        wanted, hits = a["text"].lower(), []
        with db.connect() as connection:
            changed = copy.files(connection)
            for name in copy.names(connection):
                text = changed[name]["after"] if name in changed else copy.read(connection, name)
                for number, line in enumerate(text.splitlines(), start=1):
                    if wanted in line.lower():
                        hits.append({"path": name, "line": number, "text": line.strip()[:200]})
        return {"found": len(hits), "hits": hits[:MOST_HITS]}

    return {"read_code": read_code, "search_code": search_code}


def _or_refuse(action: Any, *arguments: Any) -> Any:
    try:
        return action(*arguments)
    except NotAllowed as reason:
        raise Refused(str(reason)) from reason
