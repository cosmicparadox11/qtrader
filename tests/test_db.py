from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from qtrader import db


def test_migrating_twice_does_nothing(url):
    assert db.migrate(url) == []


def test_an_edited_migration_is_refused(url, tmp_path):
    (tmp_path / "0001_foundation.sql").write_text("SELECT 1;")
    with pytest.raises(db.MigrationChanged):
        db.migrate(url, tmp_path)


def test_a_failed_migration_leaves_nothing_behind(url, tmp_path):
    (tmp_path / "0002_bad.sql").write_text("CREATE TABLE desk.half (id int); SELECT 1/0;")
    with pytest.raises(psycopg.errors.DivisionByZero):
        db.migrate(url, tmp_path)
    with psycopg.connect(url) as c:
        assert c.execute("SELECT to_regclass('desk.half')").fetchone() == (None,)


def test_audit_chain_holds_with_many_writers(url):
    def write(n):
        with db.connect(url) as c:
            return db.record_event(c, "test", "count", {"n": n})

    with ThreadPoolExecutor(8) as pool:
        ids = list(pool.map(write, range(40)))
    assert sorted(ids) == list(range(1, 41))
    with db.connect(url) as c:
        assert c.execute("SELECT audit.first_broken() AS id").fetchone()["id"] is None


def test_tampering_with_the_audit_trail_is_detected(url):
    with db.connect(url) as c:
        for n in range(5):
            db.record_event(c, "test", "count", {"n": n})
    # Only the database owner can do this, by switching the trigger off first.
    with psycopg.connect(url) as owner:
        owner.execute("ALTER TABLE audit.events DISABLE TRIGGER append_only")
        owner.execute("""UPDATE audit.events SET payload = '{"n": 99}' WHERE id = 3""")
    with db.connect(url) as c:
        assert c.execute("SELECT audit.first_broken() AS id").fetchone()["id"] == 3


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE audit.events SET actor = 'x'",
        "DELETE FROM audit.events",
        "TRUNCATE audit.events",
        "ALTER TABLE audit.events DISABLE TRIGGER append_only",
        "INSERT INTO audit.events VALUES (99, now(), 'x', 'x', '{}', repeat('0',64), repeat('1',64))",
        "UPDATE desk.agent_calls SET cost_usd = 0",
        "DELETE FROM desk.handoffs",
        "DROP TABLE desk.tasks",
        "CREATE TABLE desk.extra (id int)",
    ],
)
def test_the_desk_role_cannot_rewrite_history(url, sql):
    with pytest.raises(psycopg.errors.InsufficientPrivilege), db.connect(url) as c:
        c.execute(sql)


def test_even_the_owner_cannot_edit_the_trail_by_accident(url):
    with db.connect(url) as c:
        db.record_event(c, "test", "x", {})
    with (
        pytest.raises(psycopg.errors.RaiseException, match="only be added to"),
        psycopg.connect(url) as owner,
    ):
        owner.execute("DELETE FROM audit.events")


def test_impossible_prices_are_refused(url):
    with db.connect(url) as c:
        stock = c.execute(
            "INSERT INTO market.instruments (market, symbol, name, currency) "
            "VALUES ('IN_NSE', 'M&M', 'Mahindra', 'INR') RETURNING id"
        ).fetchone()["id"]
    with pytest.raises(psycopg.errors.CheckViolation), db.connect(url) as c:
        c.execute(
            "INSERT INTO market.bars (instrument_id, interval, trading_date, closed_at, open, high, low,"
            " close, volume, source) VALUES (%s, '1d', '2026-12-24', now(), 100, 99, 98, 100, 1, 'test')",
            (stock,),
        )


def test_vector_search_is_available(url):
    with db.connect(url) as c:
        row = c.execute("SELECT '[1,0]'::vector <=> '[1,0]'::vector AS distance").fetchone()
    assert row["distance"] == 0


def test_a_connection_is_used_again_and_a_dead_one_is_replaced(url):
    def pid(role="qtrader_app"):
        with db.connect(url, role) as c:
            row = c.execute("SELECT pg_backend_pid() AS pid, current_user AS me").fetchone()
        assert row["me"] == role
        return row["pid"]

    first = pid()
    assert pid() == first
    assert pid("qtrader_money") != first  # the two roles never share one
    with pytest.raises(ZeroDivisionError), db.connect(url) as c:
        db.record_event(c, "test", "undone", {})
        raise ZeroDivisionError
    with db.connect(url) as c:
        assert c.execute("SELECT count(*) AS n FROM audit.events").fetchone()["n"] == 0
    with psycopg.connect(url, autocommit=True) as owner:
        owner.execute("SELECT pg_terminate_backend(%s)", (first,))
    assert pid() != first
