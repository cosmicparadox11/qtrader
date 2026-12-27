"""Database access.

QTRADER_DATABASE_URL points at the Docker database. Without it, a Postgres bundled as a Python package
runs from .data/pg, which needs no install. It listens on this computer only and is for development.
"""

from __future__ import annotations

import hashlib
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from qtrader.paths import MIGRATIONS, ROOT

MOST_IDLE = 6
_idle: list[tuple[tuple[str, str], psycopg.Connection]] = []
_lock = threading.Lock()


class MigrationChanged(RuntimeError):
    """A migration file was edited after it was applied. Add a new one instead."""


@lru_cache
def embedded_server(folder: Path):
    import pixeltable_pgserver

    folder.mkdir(parents=True, exist_ok=True)
    return pixeltable_pgserver.get_server(folder)


def database_url() -> str:
    return os.environ.get("QTRADER_DATABASE_URL") or embedded_server(ROOT / ".data" / "pg").get_uri()


@contextmanager
def connect(url: str | None = None, role: str = "qtrader_app") -> Iterator[psycopg.Connection]:
    """One transaction as a restricted role. Commits on success, rolls back on an error.

    Only the code behind `qtrader watch` asks for "qtrader_money", which may send orders and record fills.
    """
    key = (url or database_url(), role)
    connection = _take(key)
    try:
        yield connection
        connection.commit()
    except BaseException:
        if not connection.closed:
            connection.rollback()
        raise
    finally:
        with _lock:
            _idle.append((key, connection))
            dropped = [_idle.pop(0)[1] for _ in range(len(_idle) - MOST_IDLE)]
        for old in dropped:
            old.close()


def close_idle() -> None:
    """Close the connections that nobody uses, for whoever needs a database to itself."""
    with _lock:
        found = [_idle.pop()[1] for _ in range(len(_idle))]
    for connection in found:
        connection.close()


def _take(key: tuple[str, str]) -> psycopg.Connection:
    """An open connection that nobody uses, or a new one. Opening one takes far longer than most queries."""
    url, role = key
    become = sql.SQL("SET ROLE {}").format(sql.Identifier(role))
    while True:
        with _lock:
            place = next((i for i in reversed(range(len(_idle))) if _idle[i][0] == key), None)
            connection = _idle.pop(place)[1] if place is not None else None
        if connection is None:
            connection = psycopg.connect(url, row_factory=dict_row, prepare_threshold=None)
            connection.execute(become)
            return connection
        try:
            connection.execute(become)
            return connection
        except psycopg.Error:  # it was cut off while it lay idle
            connection.close()


@contextmanager
def only_one(name: str) -> Iterator[bool]:
    """True while no other running program holds this name. The database frees it if the program dies."""
    with psycopg.connect(database_url(), autocommit=True) as connection:
        row = connection.execute("SELECT pg_try_advisory_lock(7300003, hashtext(%s))", (name,)).fetchone()
        yield row[0]


def record_event(connection: psycopg.Connection, actor: str, kind: str, payload: dict) -> int:
    row = connection.execute(
        "SELECT audit.record(%s, %s, %s) AS id", (actor, kind, Jsonb(payload))
    ).fetchone()
    return row["id"]


def migrate(url: str | None = None, folder: Path = MIGRATIONS) -> list[str]:
    """Apply new migrations in order, each in its own transaction. Returns the names applied."""
    applied = []
    with psycopg.connect(url or database_url(), autocommit=True) as connection:
        connection.execute("SELECT pg_advisory_lock(7300000)")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS public.schema_migrations "
            "(name text PRIMARY KEY, sha256 char(64) NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = dict(connection.execute("SELECT name, sha256 FROM public.schema_migrations").fetchall())
        for path in sorted(folder.glob("*.sql")):
            # Git can change line endings between computers, so they do not count as a change.
            script = path.read_bytes().replace(b"\r\n", b"\n")
            digest = hashlib.sha256(script).hexdigest()
            if path.name in done:
                if done[path.name] != digest:
                    raise MigrationChanged(f"{path.name} was edited after it was applied")
                continue
            with connection.transaction():
                connection.execute(script)
                connection.execute(
                    "INSERT INTO public.schema_migrations (name, sha256) VALUES (%s, %s)", (path.name, digest)
                )
            applied.append(path.name)
    if applied:
        from qtrader.graph.conductor import prepare_checkpoints  # slow to load, so only when needed

        prepare_checkpoints(url or database_url())
    return applied
