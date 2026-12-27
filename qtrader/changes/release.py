"""Puts a reviewed change into the real files, or takes it out again.

The team may release pages that only show. Everything else needs `by="person"`, which only the terminal and
the controls page pass. What a change touches is read from its files here, never from what an agent said.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import psycopg

from qtrader import db
from qtrader.changes.files import FOLDERS, TOP_FILES, Workcopy, needs_person, read_live
from qtrader.markets import Market
from qtrader.markets.rulebook import Session

By = Literal["team", "person"]
SHUT = (Session.CLOSED, Session.POST_CLOSE)
TEST_TIMEOUT = 1200
LEAVE_OUT = shutil.ignore_patterns("__pycache__", "*.local.json")
# The security tests read these. They are not in TOP_FILES, because agents may not read them.
TEST_FILES = ("uv.lock", ".gitignore", "docker-compose.yml")


class CannotRelease(RuntimeError):
    """The change stays out. The message says why."""


def is_shut(market: Market, now: datetime) -> bool:
    return market.session_at(now) in SHUT


def _load(connection: psycopg.Connection, change_id: str) -> dict[str, Any]:
    connection.execute("SELECT pg_advisory_xact_lock(7300008)")
    row = connection.execute("SELECT * FROM ops.changes WHERE id = %s FOR UPDATE", (change_id,)).fetchone()
    if row is None:
        raise LookupError(f"there is no change {change_id}")
    return row


def _put(code: Path, files: dict[str, dict[str, Any]], now: str, then: str) -> None:
    """Write the `then` text of every file, if each file still holds one of the two texts we know."""
    for path, row in files.items():
        if read_live(code, path) not in (row[now], row[then]):
            raise CannotRelease(f"{path} was changed by something else in the meantime")
    for path, row in files.items():
        target = code / path
        if row[then] is None:
            target.unlink(missing_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".new")
        temporary.write_bytes(row[then].encode())
        os.replace(temporary, target)


def release(connection: psycopg.Connection, change_id: str, code: Path, by: By, now: datetime) -> list[str]:
    """If the program stops halfway, releasing again finishes the job. Returns the files it changed."""
    change = _load(connection, change_id)
    if change["status"] not in ("waiting_close", "waiting_person"):
        raise CannotRelease(
            f"{change_id} is {change['status'].replace('_', ' ')}, so there is nothing to release"
        )
    files = Workcopy(change_id, code).files(connection)
    if by == "team" and (change["status"] != "waiting_close" or needs_person(list(files))):
        raise CannotRelease(f"only you can release {change_id}")
    _put(code, files, "before", "after")
    connection.execute(
        "UPDATE ops.changes SET status = 'released', released_by = %s, released_at = %s, finished_at = %s "
        "WHERE id = %s",
        (by, now, now, change_id),
    )
    db.record_event(connection, by, "change.released", {"change": change_id, "files": list(files)})
    return list(files)


def roll_back(connection: psycopg.Connection, change_id: str, code: Path, now: datetime) -> list[str]:
    change = _load(connection, change_id)
    if change["status"] != "released":
        raise CannotRelease(f"{change_id} is {change['status'].replace('_', ' ')}, not released")
    files = Workcopy(change_id, code).files(connection)
    _put(code, files, "after", "before")
    connection.execute(
        "UPDATE ops.changes SET status = 'rolled_back', finished_at = %s WHERE id = %s", (now, change_id)
    )
    db.record_event(connection, "person", "change.rolled_back", {"change": change_id, "files": list(files)})
    return list(files)


def refuse(connection: psycopg.Connection, change_id: str, now: datetime) -> None:
    """The person does not want it, whatever state it is in."""
    change = _load(connection, change_id)
    if change["finished_at"]:
        raise CannotRelease(f"{change_id} has already ended: {change['status'].replace('_', ' ')}")
    connection.execute(
        "UPDATE ops.changes SET status = 'refused', problem = 'you said no', finished_at = %s WHERE id = %s",
        (now, change_id),
    )
    db.record_event(connection, "person", "change.refused", {"change": change_id})


def release_due(code: Path, market: Market, now: datetime) -> list[str]:
    """Release what passed its reviews while the market was open. Returns what a person should know."""
    if not is_shut(market, now):
        return []
    with db.connect() as connection:
        rows = connection.execute(
            "SELECT id FROM ops.changes WHERE status = 'waiting_close' ORDER BY id"
        ).fetchall()
    notes = []
    for row in rows:
        try:
            with db.connect() as connection:
                release(connection, row["id"], code, "team", now)
        except CannotRelease as reason:
            with db.connect() as connection:
                connection.execute(
                    "UPDATE ops.changes SET status = 'stopped', problem = %s, finished_at = %s WHERE id = %s",
                    (str(reason), now, row["id"]),
                )
            notes.append(f"{row['id']} could not be released: {reason}")
    return notes


def run_tests(connection: psycopg.Connection, change_id: str, code: Path) -> tuple[bool, str]:
    """Run every test on a copy with the change in it. An agent wrote it, so only a person may ask."""
    files = Workcopy(change_id, code).files(connection)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as place:
        copy = Path(place)
        for name in (*FOLDERS, "desk"):
            if (code / name).is_dir():
                shutil.copytree(code / name, copy / name, ignore=LEAVE_OUT)
        for name in (*TOP_FILES, *TEST_FILES):
            if (code / name).is_file():
                shutil.copy2(code / name, copy / name)
        _put(copy, files, "before", "after")
        keep = "PATH SYSTEMROOT TEMP TMP HOME USERPROFILE LOCALAPPDATA PATHEXT COMSPEC".split()
        clean = {name: value for name, value in os.environ.items() if name.upper() in keep}
        clean |= {  # programs that the tests start use the changed code, and our Python as it is
            "PYTHONPATH": str(copy),
            "UV_PROJECT_ENVIRONMENT": sys.prefix,
            "UV_NO_SYNC": "1",
        }
        done = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "pytest", "-p", "no:cacheprovider"],
            cwd=copy, env=clean, stdin=subprocess.DEVNULL, capture_output=True, timeout=TEST_TIMEOUT,
        )  # fmt: skip
    return done.returncode == 0, done.stdout.decode("utf-8", "replace")[-3000:]
