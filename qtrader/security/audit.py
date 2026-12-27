"""One security audit: code checks the desk, security-auditor looks for more, security-engineer tries to
disprove what was found. The person decides what to fix. Nothing here changes a file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from qtrader import db
from qtrader.changes.files import NotAllowed, Workcopy, read_live
from qtrader.changes.flow import code_readers
from qtrader.harness.desk import Desk, Task
from qtrader.harness.material import Material
from qtrader.harness.teamwork import TeamWork
from qtrader.paths import CODE
from qtrader.security import posture

MOST_FINDINGS = 5
LEAST_READ = 3  # files an auditor must open before it may say anything
LIMITS = (
    "An audit reads the code and the settings. It attacks nothing, cannot prove that the desk is safe, and "
    "does not check this computer, your accounts or your passwords."
)


class SecurityAudit(TeamWork):
    name, kind = "security audit", "security"
    table, column, numbers = "ops.audits", "audit_id", "ops.audit_number"
    prefix, lock, actor = "S", 7300011, "security-desk"
    working = ("looking", "proving")
    start_text = "Start this agent now with exactly its message. When it has ended, call next_security_step."
    report_text = "The audit has ended. Tell the user what it found, using only this report."

    def __init__(self, desk: Desk, code: Path = CODE, ask: posture.Ask = posture.ask_list):
        super().__init__(desk)
        self.code, self.known = code, ask
        self.folder = desk.agents.parent.parent

    def steps(self) -> dict[str, Any]:
        return {"looking": self._look, "proving": self._prove}

    # --- the steps ------------------------------------------------------------

    def _look(self, row: dict[str, Any]) -> Task | None:
        if row["checks"] is None:  # kept, so that an audit that was cut off goes on with the same results
            with db.connect() as connection:
                checks = posture.look(connection, self.code, self.folder, self.desk.config, self.known)
                connection.execute(
                    "UPDATE ops.audits SET checks = %s WHERE id = %s", (Jsonb(checks), row["id"])
                )
            row = self._row()
        view = self.ask(row, "security-auditor", lambda c: self._to_audit(c, row))
        if isinstance(view, Task) or view is None:
            return view
        findings = [f | {"point": n} for n, f in enumerate(view["findings"], start=1)]
        with db.connect() as connection:
            connection.execute(
                "UPDATE ops.audits SET findings = %s WHERE id = %s", (Jsonb(findings), row["id"])
            )
            self.set_status(connection, "proving" if findings else "done", view["summary"])
        return None

    def _to_audit(self, connection: psycopg.Connection, row: dict[str, Any]) -> Material:
        copy = Workcopy(row["id"], self.code)  # an audit changes nothing, so these are the real files
        names = copy.names(connection)
        earlier = connection.execute(
            "SELECT files_read, findings FROM ops.audits WHERE status = 'done' "
            "ORDER BY created_at DESC LIMIT 3"
        ).fetchall()
        changes = connection.execute(
            "SELECT id, summary FROM ops.changes WHERE status = 'released' ORDER BY released_at DESC LIMIT 5"
        ).fetchall()
        page = {
            "checked_by_code": row["checks"],
            "files": names,
            "read_in_the_last_audits": sorted({f for e in earlier for f in e["files_read"]}),
            "found_in_the_last_audits": [
                {k: f[k] for k in ("title", "file", "stands")}
                for e in earlier
                for f in e["findings"] or []
                if "stands" in f
            ],
            "latest_changes": [
                {"what": c["summary"], "files": list(Workcopy(c["id"], self.code).files(connection))}
                for c in changes
            ],
            "most_findings": MOST_FINDINGS,
        }
        helpers, opened = code_readers(copy), list(row["files_read"])

        def read_code(a: dict[str, Any], read: Any = helpers["read_code"]) -> dict[str, Any]:
            found = read(a)
            if a["path"] not in opened:
                opened.append(a["path"])
                with db.connect() as fresh:
                    fresh.execute(
                        "UPDATE ops.audits SET files_read = %s WHERE id = %s", (Jsonb(opened), row["id"])
                    )
            return found

        def check(answer: dict[str, Any]) -> list[str]:
            """The place of each finding must be real, and the auditor must have looked at it."""
            found = []
            if len(opened) < LEAST_READ:
                found.append(f"read at least {LEAST_READ} files with read_code first")
            for finding in answer["findings"]:
                path, line = finding["file"], finding["line"].strip()
                if path not in opened:
                    found.append(f"{path}: read the file with read_code before you report something in it")
                elif not line or line not in _text(self.code, path):
                    found.append(f"{path}: line must be one line of that file, copied exactly")
            return found

        material = Material(
            self.desk.home, "DESK", self.desk.clock(), "look for weaknesses in the desk's own code.",
            {"get_audit": page}, {"most_findings": MOST_FINDINGS}, helpers=helpers | {"read_code": read_code},
        )  # fmt: skip
        material.check = check
        return material

    def _prove(self, row: dict[str, Any]) -> Task | None:
        view = self.ask(row, "security-engineer", lambda c: self._to_prove(row))
        if isinstance(view, Task) or view is None:
            return view
        said = {j["point"]: j for j in view["judged"]}
        findings = [
            f | {"stands": said[f["point"]]["weakness"], "engineer": said[f["point"]]["why"]}
            for f in row["findings"]
        ]
        with db.connect() as connection:
            connection.execute(
                "UPDATE ops.audits SET findings = %s WHERE id = %s", (Jsonb(findings), row["id"])
            )
            self.set_status(connection, "done")
        return None

    def _to_prove(self, row: dict[str, Any]) -> Material:
        page = {"stage": "audit", "points": row["findings"], "checked_by_code": row["checks"]}
        facts = {"stage": "audit", "points": [f["point"] for f in row["findings"]], "code_problems": []}
        return Material(
            self.desk.home, "DESK", self.desk.clock(),
            f"try to disprove each of {len(row['findings'])} findings of audit {row['id']}.",
            {"get_change": page}, facts, helpers=code_readers(Workcopy(row["id"], self.code)),
            first=("stage", "points", "checked_by_code"),
        )  # fmt: skip

    def report(self, connection: psycopg.Connection, row: dict[str, Any]) -> dict[str, Any]:
        return presented(row)


def _text(code: Path, path: str) -> str:
    try:
        return read_live(code, path) or ""
    except NotAllowed:
        return ""


def presented(row: dict[str, Any]) -> dict[str, Any]:
    """An audit as the person sees it. What code found is in it whatever the agents say."""
    order = {"high": 0, "medium": 1, "low": 2}
    findings = (row["findings"] or []) if row["status"] == "done" else []
    checks = row["checks"] or []
    return {
        "status": row["status"],
        "problem": row["problem"],
        "summary": row["summary"],
        "failed_checks": [c for c in checks if c["passed"] is False],
        "could_not_be_checked": [c for c in checks if c["passed"] is None],
        "passed_checks": [c["check"] for c in checks if c["passed"]],
        "findings": sorted((f for f in findings if f["stands"]), key=lambda f: order[f["severity"]]),
        "disproved": [{k: f[k] for k in ("title", "engineer")} for f in findings if not f["stands"]],
        "files_read": len(row["files_read"]),
        "limits": LIMITS,
        "next": "Nothing was changed. To have a finding fixed, ask the tech team: /change and what to fix.",
    }
