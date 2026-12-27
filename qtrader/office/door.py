"""The website's door: who may come in, and with which rank.

You come in with the link that the dashboard prints, which is new each time it starts. Anybody else needs a
pass that you made. A pass carries the rank of one employee and can be ended at any moment. Only hashes of
keys are kept, and everything that happens here goes into the audit trail, for the security team to watch.
"""

from __future__ import annotations

import hmac
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any

import psycopg

from qtrader import db
from qtrader.office.company import YOU, Company, load_company
from qtrader.office.reports import DOOR, hire

MOST_NOTES = 20  # a minute, so that nobody can flood the audit trail
MOST_SESSIONS = 200
OPENING = 60  # seconds in which the browser that the dashboard opens may use its own key


def hashed(key: str) -> str:
    return sha256(key.encode()).hexdigest()


@dataclass(frozen=True)
class Session:
    role: str
    until: datetime
    pass_id: int | None = None


class Door:
    def __init__(self, config: Path, clock: Callable[[], datetime]):
        self.config, self.clock = config, clock
        self.key = secrets.token_urlsafe(24)
        self._first: tuple[str, float] | None = None
        self._sessions: dict[str, Session] = {}
        self._notes: list[float] = []
        self._lock = threading.Lock()

    def first_key(self) -> str:
        """A key that works once and only for a minute, for opening the browser."""
        key = secrets.token_urlsafe(24)
        self._first = (key, time.monotonic() + OPENING)
        return key

    def _yours(self, key: str) -> bool:
        if hmac.compare_digest(key.encode(), self.key.encode()):
            return True
        with self._lock:
            first = self._first
            if first and hmac.compare_digest(key.encode(), first[0].encode()):
                self._first = None
                return time.monotonic() < first[1]
        return False

    def enter(self, key: str) -> str | None:
        """Exchange a key for a session. None if the key opens nothing."""
        now, company = self.clock(), load_company(self.config)
        if self._yours(key):
            session = Session(YOU, now + timedelta(hours=company.signed_in_hours))
        else:
            row = self._pass(hashed(key), now)
            if row is None:
                self.note("wrong_key", {})
                return None
            until = min(now + timedelta(hours=company.signed_in_hours), row["expires_at"])
            session = Session(row["role"], until, row["id"])
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions = {k: s for k, s in self._sessions.items() if s.until > now}
            while len(self._sessions) >= MOST_SESSIONS:
                self._sessions.pop(next(iter(self._sessions)))
            self._sessions[hashed(token)] = session
        self.note("signed_in", {"role": session.role, "pass": session.pass_id})
        return token

    @staticmethod
    def _pass(digest: str, now: datetime) -> dict[str, Any] | None:
        with db.connect(role=DOOR) as connection:
            return connection.execute(
                "SELECT p.id, p.role, p.expires_at FROM office.passes p JOIN office.staff s USING (role) "
                "WHERE p.key_sha256 = %s AND p.ended_at IS NULL AND p.expires_at > %s AND s.left_at IS NULL",
                (digest, now),
            ).fetchone()

    def who(self, token: str | None) -> Session | None:
        """Whose session this is, or None. A pass that you ended stops working at once."""
        now = self.clock()
        with self._lock:
            session = self._sessions.get(hashed(token)) if token else None
        if session is None or session.until <= now:
            return None
        if session.pass_id is not None:
            with db.connect(role=DOOR) as connection:
                alive = connection.execute(
                    "SELECT 1 FROM office.passes p JOIN office.staff s USING (role) WHERE p.id = %s "
                    "AND p.role = %s AND p.ended_at IS NULL AND p.expires_at > %s AND s.left_at IS NULL",
                    (session.pass_id, session.role, now),
                ).fetchone()
            if not alive:
                return None
        return session

    def leave(self, token: str | None) -> None:
        with self._lock:
            self._sessions.pop(hashed(token or ""), None)

    def note(self, what: str, payload: dict[str, Any]) -> None:
        """Into the audit trail, at most a few times a minute."""
        at = time.monotonic()
        with self._lock:
            self._notes = [n for n in self._notes if at - n < 60]
            if len(self._notes) >= MOST_NOTES:
                return
            self._notes.append(at)
        with db.connect(role=DOOR) as connection:
            db.record_event(connection, "door", f"door.{what}", payload)


# --- passes, which only the terminal makes and ends ---------------------------


def make_pass(config: Path, role: str, given_to: str, days: int, now: datetime) -> tuple[int, str]:
    """A new pass and its key. The key is shown once and kept nowhere."""
    company: Company = load_company(config)
    if role not in company.staff:
        raise ValueError(f"nobody here is called {role}. Choose one of: {', '.join(company.staff)}")
    if not 1 <= days <= company.pass_days:
        raise ValueError(f"a pass lasts 1 to {company.pass_days} days")
    name = given_to.strip()
    if not 1 <= len(name) <= 60 or not name.isprintable():
        raise ValueError("say who gets it, in up to 60 characters")
    key = secrets.token_urlsafe(32)
    with db.connect(role=DOOR) as connection:
        hire(connection, company, now)
        row = connection.execute(
            "INSERT INTO office.passes (role, given_to, key_sha256, made_at, expires_at) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (role, name, hashed(key), now, now + timedelta(days=days)),
        ).fetchone()
        db.record_event(connection, "person", "door.pass_made", {"pass": row["id"], "role": role})
    return row["id"], key


def end_pass(number: int, now: datetime) -> None:
    with db.connect(role=DOOR) as connection:
        row = connection.execute(
            "UPDATE office.passes SET ended_at = %s WHERE id = %s AND ended_at IS NULL RETURNING role",
            (now, number),
        ).fetchone()
        if row is None:
            raise LookupError(f"there is no pass {number} that still works")
        db.record_event(connection, "person", "door.pass_ended", {"pass": number, "role": row["role"]})


def passes(connection: psycopg.Connection, now: datetime) -> list[dict[str, Any]]:
    rows = connection.execute("SELECT * FROM office.passes ORDER BY id DESC LIMIT 50").fetchall()
    return [
        {k: r[k] for k in ("id", "role", "given_to", "made_at", "expires_at")}
        | {"works": r["ended_at"] is None and r["expires_at"] > now}
        for r in rows
    ]
