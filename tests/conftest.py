import hashlib
import os
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import psutil
import psycopg
import pytest

from qtrader import db
from qtrader.feeds import demo as demo_feed
from qtrader.paths import CONFIG, MIGRATIONS, ROOT

# Unless a test sets up a database of its own, there is none. So no test can ever reach the real one.
os.environ["QTRADER_DATABASE_URL"] = "postgresql://nobody@127.0.0.1:1/none"

NOW = datetime(2026, 12, 24, 16, 0, tzinfo=ZoneInfo("Asia/Kolkata"))


@pytest.fixture(scope="session")
def server():
    """One Postgres server, kept in .data/test-pg because creating a new one takes 10 seconds or more.

    Every copy in it is thrown away after use. If the server ever fails to start, delete that folder.
    """
    instance = db.embedded_server(ROOT / ".data" / "test-pg")
    with psycopg.connect(instance.get_uri(), autocommit=True) as admin:
        # Waiting for the disk only protects data across a power cut, and test data is thrown away.
        for setting in ("fsync", "synchronous_commit", "full_page_writes"):
            admin.execute(f"ALTER SYSTEM SET {setting} = off")
        admin.execute("SELECT pg_reload_conf()")
        # A test run that was killed could not remove its databases, so remove them now.
        for (name,) in admin.execute(
            "SELECT datname FROM pg_database WHERE datname LIKE 'qt\\_%'"
        ).fetchall():
            if not psutil.pid_exists(int(name.split("_")[1])):
                admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    yield instance
    _empty_trash(instance)
    instance.cleanup()


def _name(label: str) -> str:
    return f"qt_{os.getpid()}_{label}"


TRASH: list[str] = []


def _empty_trash(server) -> None:
    with psycopg.connect(server.get_uri(), autocommit=True) as admin:
        while TRASH:
            admin.execute(f'DROP DATABASE "{TRASH.pop()}" WITH (FORCE)')


@contextmanager
def copy_of(server, template: str, name: str):
    with psycopg.connect(server.get_uri(), autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}" TEMPLATE "{template}"')
    yield server.get_uri(name)
    TRASH.append(name)  # the first drop makes Postgres write everything to disk, so do several together
    if len(TRASH) >= 10:
        _empty_trash(server)


def _kept(server, kind: str, base: str, files: list, fill) -> str:
    """A database that every test copies. It is made once, and made again when one of `files` changes."""
    print_ = hashlib.sha256()
    for path in files:
        print_.update(path.read_bytes())
    name = f"kept_{kind}_{print_.hexdigest()[:12]}"
    with psycopg.connect(server.get_uri(), autocommit=True) as admin:
        admin.execute("SELECT pg_advisory_lock(7300099)")  # other workers wait here until it is ready
        there = [n for (n,) in admin.execute("SELECT datname FROM pg_database").fetchall()]
        if name not in there:
            for old in (n for n in there if n.startswith((f"kept_{kind}_", f"half_{kind}"))):
                admin.execute(f'DROP DATABASE "{old}" WITH (FORCE)')
            admin.execute(f'CREATE DATABASE "half_{kind}" TEMPLATE "{base}"')
            fill(server.get_uri(f"half_{kind}"))
            db.close_idle()  # Postgres renames a database only when nobody is connected to it
            admin.execute(f'ALTER DATABASE "half_{kind}" RENAME TO "{name}"')
    return name


@pytest.fixture(scope="session")
def template(server):
    """A migrated database, because migrating takes much longer than copying."""
    files = [*sorted(MIGRATIONS.glob("*.sql")), ROOT / "uv.lock", ROOT / "qtrader" / "graph" / "conductor.py"]
    return _kept(server, "empty", "template1", files, db.migrate)


def add_demo(address: str, now: datetime) -> None:
    """300 daily bars for each made-up stock, up to the last close before `now`."""
    with db.connect(address) as connection:
        for symbol in demo_feed.SHAPES:
            demo_feed.store_history(connection, symbol, now)


@pytest.fixture(scope="session")
def demo_template(server, template):
    """The same, holding the made-up stocks."""
    code = [ROOT / "qtrader" / "feeds" / "demo.py", ROOT / "qtrader" / "tools" / "bars.py", Path(__file__)]
    files = [*code, *sorted(MIGRATIONS.glob("*.sql")), *sorted((CONFIG / "markets").glob("*.yaml"))]
    return _kept(server, "demo", template, files, lambda address: add_demo(address, NOW))


@pytest.fixture
def url(server, template, request, monkeypatch):
    """An empty, migrated database of its own for each test."""
    with copy_of(server, template, _name(f"{abs(hash(request.node.nodeid)):x}")) as address:
        monkeypatch.setenv("QTRADER_DATABASE_URL", address)
        yield address


@pytest.fixture(scope="session")
def shared_address(server, demo_template):
    with copy_of(server, demo_template, _name("shared")) as address:
        yield address


@pytest.fixture
def read_only_demo(shared_address, monkeypatch, tmp_path):
    """Like `demo`, but all tests share the database, so a test must not commit changes to it."""
    monkeypatch.setenv("QTRADER_DATABASE_URL", shared_address)
    return tmp_path


@pytest.fixture
def demo(server, demo_template, request, monkeypatch, tmp_path):
    """A project folder, and a database of its own that holds the DEMO prices."""
    with copy_of(server, demo_template, _name(f"{abs(hash(request.node.nodeid)):x}")) as address:
        monkeypatch.setenv("QTRADER_DATABASE_URL", address)
        yield tmp_path
