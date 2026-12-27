"""`qtrader team NAME`. A stand-in takes the place of Claude Code, so no test ever starts the real one."""

import io
import sys
import time
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from unittest.mock import patch

import psycopg
import pytest

from qtrader import __main__ as main
from qtrader import db
from qtrader.changes.flow import ChangeDesk
from qtrader.community.round import Community
from qtrader.forecast.study import Studies
from qtrader.graph.conductor import Conductor
from qtrader.harness import teams
from qtrader.harness.desk import Desk
from qtrader.harness.teams import TEAMS, clean_env, is_working, run_claude
from qtrader.paths import CONFIG, DESK
from qtrader.research.round import ResearchRound
from qtrader.security.audit import SecurityAudit
from qtrader.trading import person
from qtrader.trading.orders import money

COMMANDS = {
    "trading": "/cycle",
    "review": "/review",
    "ideas": "/research",
    "tech": "/change",
    "security": "/security",
    "models": "/study",
    "simulation": "/simulate",
    "community": "/community",
}
FUNCTIONS = {
    "trading": "cycle",
    "review": "review",
    "ideas": "research",
    "tech": "change",
    "security": "security",
    "models": "study",
    "simulation": "simulation_team",
    "community": "community",
}
SECRETS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN")
real_terminal_check = main._has_terminal


class Seat:
    """A person at a terminal with Claude Code installed. It notes what would have been started."""

    def __init__(self):
        self.program = "claude-stand-in.exe"
        self.opened = []  # what was given to Popen
        self.ran_here = []  # (function, options) of each run without Claude Code
        self.waits = [0]  # what each wait() of the child does: a number is returned, an error raised
        self.while_waiting = lambda: None

    def open(self, arguments, **options):
        self.opened.append((arguments, options))
        return self

    def wait(self):
        self.while_waiting()
        found = self.waits.pop(0)
        if isinstance(found, int):
            return found
        raise found

    def run_here(self, function, options):
        self.ran_here.append((function, options))
        return 0

    def run(self, *words):
        with patch.object(sys, "argv", ["qtrader", "team", *words]):
            return main.main()

    @property
    def nothing_started(self):
        return self.opened == self.ran_here == []


@pytest.fixture
def seat(monkeypatch, tmp_path):
    seat = Seat()
    monkeypatch.setattr(main, "HOME", tmp_path)
    monkeypatch.setattr(main, "_has_terminal", lambda: True)
    monkeypatch.setattr(main, "shutil", SimpleNamespace(which=lambda name: seat.program))
    monkeypatch.setattr(teams, "Popen", seat.open)
    for function in FUNCTIONS.values():
        monkeypatch.setattr(main, function, partial(seat.run_here, function))
    return seat


def add_halt(ends_at=None, ended_by=None):
    with money() as connection:
        connection.execute(
            "INSERT INTO risk.halts (kind, reason, began_at, ends_at, ended_by) "
            "VALUES ('drawdown', 'a long fall', %s, %s, %s)",
            (datetime.now(UTC) - timedelta(hours=2), ends_at, ended_by),
        )


def becomes_free(name):
    """Postgres frees a place a moment after its connection was closed."""
    for _ in range(50):
        with db.only_one(f"team {name}") as mine:
            if mine:
                return True
        time.sleep(0.1)
    return False


# --- starting ----------------------------------------------------------------


@pytest.mark.parametrize("name", COMMANDS)
def test_each_team_opens_claude_code_with_its_command(url, seat, name):
    assert seat.run(name, "--on", "plan") == 0
    [(arguments, options)] = seat.opened
    assert arguments == [seat.program, COMMANDS[name]]
    assert set(options) == {"cwd", "env"}  # no shell, and the terminal itself is passed on
    assert options["cwd"] == DESK
    assert seat.ran_here == []


def test_the_tech_team_gets_the_request_as_one_argument(url, seat):
    assert seat.run("tech", "Make it blue & bold", "--on", "plan") == 0
    assert seat.opened[0][0] == [seat.program, "/change Make it blue & bold"]


@pytest.mark.parametrize("run_on", ["local", "api"])
@pytest.mark.parametrize("name", COMMANDS)
def test_without_a_plan_the_existing_command_runs(url, seat, name, run_on):
    assert seat.run(name, "--on", run_on) == 0
    [(function, options)] = seat.ran_here
    assert function == FUNCTIONS[name]
    assert vars(options) == {"on": run_on, "slot": None, "symbol": None, "request": None}
    assert seat.opened == []


def test_the_help_describes_every_team(seat, capsys):
    with pytest.raises(SystemExit) as ended:
        seat.run("--help")
    shown = capsys.readouterr().out
    assert ended.value.code == 0
    assert list(TEAMS) == list(COMMANDS)
    for team in TEAMS.values():
        assert f"{team.name:10} {team.title}. {team.what}" in shown


# --- halts -------------------------------------------------------------------


@pytest.mark.parametrize("run_on", ["plan", "local", "api"])
@pytest.mark.parametrize("kind", ["file", "database", "database, for today"])
def test_any_halt_blocks_it(url, seat, tmp_path, capsys, kind, run_on):
    if kind == "file":
        (tmp_path / "HALT").touch()
    else:
        add_halt(None if kind == "database" else datetime.now(UTC) + timedelta(hours=2))
    assert seat.run("trading", "--on", run_on) == 2
    assert seat.nothing_started
    said = capsys.readouterr().err
    assert ("the kill switch is on" if kind == "file" else "a long fall") in said
    assert "uv run python -m qtrader resume" in said


def test_a_halt_that_has_ended_does_not_block(url, seat):
    add_halt(ended_by="person")
    add_halt(ends_at=datetime.now(UTC) - timedelta(hours=1))
    assert seat.run("trading", "--on", "plan") == 0
    assert len(seat.opened) == 1


@pytest.mark.parametrize("run_on", ["plan", "local", "api"])
def test_a_database_that_cannot_be_reached_blocks_it(seat, capsys, run_on):
    assert seat.run("trading", "--on", run_on) == 2  # conftest.py sets an address where nothing answers
    assert seat.nothing_started
    assert "halts cannot be checked" in capsys.readouterr().err


def test_a_database_lost_during_the_check_blocks_it(url, seat, monkeypatch, capsys):
    def lost(*_):
        raise psycopg.OperationalError("the connection is lost")

    monkeypatch.setattr(person, "halted_because", lost)
    assert seat.run("trading", "--on", "plan") == 2
    assert seat.nothing_started
    assert "halts cannot be checked" in capsys.readouterr().err


# --- the environment -----------------------------------------------------------


def test_clean_env_drops_keys_tokens_and_addresses_in_any_case():
    kept = {"PATH": "p", "QTRADER_HOME": "h", "CLAUDE_CONFIG_DIR": "c", "CLAUDE_CODE_GIT_BASH_PATH": "b"}
    secret = dict.fromkeys([*SECRETS, *map(str.lower, SECRETS), "CLAUDECODE", "Anthropic_Model"], "x")
    assert clean_env(kept | secret) == kept


def test_claude_code_gets_the_clean_environment(url, seat, monkeypatch):
    for name in SECRETS:
        monkeypatch.setenv(name, "x")
        monkeypatch.setenv(name.lower(), "x")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "my-own-sign-in")
    assert seat.run("trading", "--on", "plan") == 0
    given = {name.upper(): value for name, value in seat.opened[0][1]["env"].items()}
    assert not set(SECRETS) & set(given)
    assert given["CLAUDE_CONFIG_DIR"] == "my-own-sign-in"
    assert given["PATH"]


# --- a team that is already running ----------------------------------------------


def test_a_second_window_of_the_same_team_is_refused(url, seat, capsys):
    with db.only_one("team trading") as mine:
        assert mine
        assert seat.run("trading", "--on", "plan") == 2
        assert seat.nothing_started
        assert "already running" in capsys.readouterr().err
        assert seat.run("ideas", "--on", "plan") == 0


@pytest.mark.parametrize("name", COMMANDS)
def test_a_team_at_work_elsewhere_is_refused(url, seat, capsys, name):
    with psycopg.connect(url, autocommit=True) as other:
        other.execute("SELECT pg_advisory_lock(%s)", (TEAMS[name].lock,))
        assert seat.run(name, "--on", "plan") == 2
        assert seat.nothing_started
        assert "already working" in capsys.readouterr().err


def test_the_locks_are_the_ones_the_teams_hold(url, tmp_path):
    assert TEAMS["ideas"].lock == ResearchRound.lock
    assert TEAMS["models"].lock == Studies.lock
    assert TEAMS["community"].lock == Community.lock
    assert TEAMS["security"].lock == SecurityAudit.lock
    desk = Desk(root=tmp_path, config=CONFIG)
    conductor, changes = Conductor(desk), ChangeDesk(desk)
    try:
        for name, work in (("trading", conductor), ("tech", changes)):
            with db.connect() as connection:
                assert not is_working(connection, TEAMS[name])
            work._hold()
            with db.connect() as connection:
                assert is_working(connection, TEAMS[name])
    finally:
        conductor._release()
        changes._release_hold()


# --- Ctrl+C ------------------------------------------------------------------------


def test_ctrl_c_keeps_the_place_until_claude_code_has_ended(url, seat):
    places = []

    def look():
        with db.only_one("team trading") as mine:
            places.append(mine)

    seat.while_waiting, seat.waits = look, [KeyboardInterrupt(), 0]
    assert seat.run("trading", "--on", "plan") == 0
    assert places == [False, False]  # it was waited for again, and nobody else could have the place
    assert becomes_free("trading")


@pytest.mark.parametrize(
    "waits, code", [([0], 0), ([7], 1), ([KeyboardInterrupt(), 0], 0), ([KeyboardInterrupt(), 7], 130)]
)
def test_the_exit_code(seat, waits, code):
    seat.waits = list(waits)
    assert run_claude(seat.program, "/cycle") == code
    assert seat.waits == []


def test_ctrl_c_in_a_local_run_ends_it_with_one_line(url, seat, monkeypatch, capsys):
    def interrupted(options):
        raise KeyboardInterrupt

    monkeypatch.setattr(main, "cycle", interrupted)
    assert seat.run("trading", "--on", "local") == 130
    shown = capsys.readouterr()
    assert shown.out == "stopped. Start the team again to go on with unfinished work.\n"
    assert "Traceback" not in shown.err
    assert becomes_free("trading")


# --- when it cannot start ------------------------------------------------------------


def test_no_claude_command(url, seat, capsys):
    seat.program = None
    assert seat.run("ideas", "--on", "plan") == 2
    shown = capsys.readouterr()
    assert "claude command was not found" in shown.err
    assert "/research" in shown.out
    assert seat.nothing_started


def test_no_terminal(url, seat, monkeypatch, capsys):
    monkeypatch.setattr(main, "_has_terminal", real_terminal_check)
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    assert seat.run("trading", "--on", "plan") == 2
    assert "needs a person at the keyboard" in capsys.readouterr().err
    assert seat.nothing_started


@pytest.mark.parametrize("run_on", ["plan", "local"])
def test_only_the_tech_team_takes_a_request(url, seat, run_on):
    assert seat.run("trading", "buy something", "--on", run_on) == 2
    assert seat.nothing_started


@pytest.mark.parametrize("program", ["C:\\npm\\claude.cmd", "C:\\npm\\claude.CMD", "C:\\npm\\claude.bat"])
def test_a_request_never_goes_through_a_batch_file(url, seat, capsys, program):
    seat.program = program
    assert seat.run("tech", "a & b", "--on", "plan") == 2
    assert "type the request in the window" in capsys.readouterr().err
    assert seat.nothing_started
    assert seat.run("tech", "--on", "plan") == 0  # without a request there is nothing to misread
    assert seat.opened[0][0] == [program, "/change"]
