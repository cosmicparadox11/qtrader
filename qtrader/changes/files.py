"""The working copy of a change, and who may write where. The real files stay as they are until a release."""

from __future__ import annotations

import difflib
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psycopg

# Tech agents can read these and nothing else: no secrets, logs, runs or agent files.
FOLDERS = ("qtrader", "web", "config", "db", "tests", "docs")
TOP_FILES = ("README.md", "PLAN.md", "pyproject.toml")
WRITERS = {
    "web-engineer": ("web/dashboard/", "web/site/"),
    # Limits, permissions, the mandate and the agents' instructions are left out: only the person edits those.
    "platform-engineer": ("qtrader/", "db/migrations/", "config/markets/", "tests/", "docs/"),
}
TEAM_RELEASES = ("web/dashboard/",)  # pages that only show. Everything else waits for the person
DASHBOARD = "web/dashboard/"
SITE = "web/site/"  # the public website, so the person reads every change to it

PART = r"[A-Za-z0-9_][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*"  # nothing hidden, no "..", no Windows tricks
PATH = re.compile(rf"{PART}(?:/{PART})*")
DEVICES = re.compile(r"(?i)(?:^|/)(?:con|prn|aux|nul|com\d|lpt\d)(?:\.|/|$)")
KINDS = {".py", ".sql", ".yaml", ".md", ".toml", ".json", ".html", ".css", ".js", ".svg"}
WEB_KINDS = {".html", ".css", ".js", ".svg"}
MOST_TEXT = 100_000  # characters in one file
MOST_FILES = 20
MOST_DIFF = 40_000  # a reviewer has to be able to read all of it


class NotAllowed(ValueError):
    """This file may not be read or changed that way. The message is safe to show to the model."""


def readable(path: str) -> bool:
    if not PATH.fullmatch(path) or DEVICES.search(path) or Path(path).suffix not in KINDS:
        return False
    return path in TOP_FILES or path.split("/")[0] in FOLDERS


def needs_person(paths: list[str]) -> bool:
    return not paths or not all(path.startswith(TEAM_RELEASES) for path in paths)


def read_live(code: Path, path: str) -> str | None:
    """A real file as it is now, or None. The bytes are kept as they are, line endings too."""
    if not readable(path):
        raise NotAllowed(f"{path} is not a file this team can see")
    target = code / path
    if not target.resolve().is_relative_to(code.resolve()):
        raise NotAllowed(f"{path} leads outside the project")
    return target.read_bytes().decode("utf-8") if target.is_file() else None


def page_reader(code: Path, changed: dict[str, dict[str, Any]] | None = None) -> Callable[[str], str | None]:
    """Reads a file as a change has it, or the real one. None for anything this team cannot see."""

    def read(path: str) -> str | None:
        if changed and path in changed:
            return changed[path]["after"]
        try:
            return read_live(code, path)
        except NotAllowed:
            return None

    return read


def live_names(code: Path) -> list[str]:
    found = [name for name in TOP_FILES if (code / name).is_file()]
    for folder in FOLDERS:
        for path in sorted((code / folder).rglob("*")):
            name = path.relative_to(code).as_posix()
            if path.is_file() and readable(name):
                found.append(name)
    return found


class Workcopy:
    """The real files with one change laid over them."""

    def __init__(self, change_id: str, code: Path):
        self.change_id, self.code = change_id, code

    def files(self, connection: psycopg.Connection) -> dict[str, dict[str, Any]]:
        rows = connection.execute(
            "SELECT path, before, after FROM ops.change_files WHERE change_id = %s ORDER BY path",
            (self.change_id,),
        ).fetchall()
        return {row["path"]: row for row in rows}

    def names(self, connection: psycopg.Connection) -> list[str]:
        changed = self.files(connection)
        kept = [n for n in live_names(self.code) if n not in changed]
        return sorted(kept + [path for path, row in changed.items() if row["after"] is not None])

    def read(self, connection: psycopg.Connection, path: str) -> str | None:
        changed = self.files(connection).get(path)
        return changed["after"] if changed else read_live(self.code, path)

    def write(self, connection: psycopg.Connection, role: str, path: str, text: str | None) -> None:
        """Store a file's new text, or None to delete it. Only in the working copy."""
        if not readable(path) or not path.startswith(WRITERS[role]):
            raise NotAllowed(f"{role} may not change {path}. It may change: {', '.join(WRITERS[role])}")
        if path.startswith("web/") and Path(path).suffix not in WEB_KINDS:
            raise NotAllowed(f"pages are made of {', '.join(sorted(WEB_KINDS))} files only")
        changed = self.files(connection)
        same = [n for n in self.names(connection) if n.lower() == path.lower() and n != path]
        if same:
            raise NotAllowed(f"{path} differs from {same[0]} only in capital letters")
        before = changed[path]["before"] if path in changed else read_live(self.code, path)
        if path.startswith("db/migrations/"):
            if before is not None:
                raise NotAllowed("a migration that exists is never edited. Add a new one")
            if not re.fullmatch(r"db/migrations/\d{4}_[a-z0-9_]+\.sql", path):
                raise NotAllowed("a migration is named like 0012_what_it_adds.sql")
        if text is not None and len(text) > MOST_TEXT:
            raise NotAllowed(f"a file may have {MOST_TEXT:,} characters at most")
        if path not in changed and len(changed) >= MOST_FILES:
            raise NotAllowed(f"a change may touch {MOST_FILES} files at most")
        if text == before:  # back to how it was, so it is not part of the change any more
            connection.execute(
                "DELETE FROM ops.change_files WHERE change_id = %s AND path = %s", (self.change_id, path)
            )
            return
        connection.execute(
            "INSERT INTO ops.change_files VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (change_id, path) DO UPDATE SET after = excluded.after",
            (self.change_id, path, before, text),
        )

    def replace(self, connection: psycopg.Connection, role: str, path: str, old: str, new: str) -> None:
        text = self.read(connection, path)
        if text is None:
            raise NotAllowed(f"there is no file {path}")
        if not old or text.count(old) != 1:
            raise NotAllowed(
                f"the old text is in {path} {text.count(old) if old else 0} times. It must be there once"
            )
        self.write(connection, role, path, text.replace(old, new))

    def diff(self, connection: psycopg.Connection) -> str:
        found = []
        for path, row in self.files(connection).items():
            before, after = (row["before"] or "").splitlines(), (row["after"] or "").splitlines()
            names = (
                path if row["before"] is not None else "new file",
                path if row["after"] is not None else "deleted",
            )
            found += difflib.unified_diff(before, after, *names, lineterm="", n=3)
        return "\n".join(found)
