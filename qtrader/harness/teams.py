"""The teams, and how one is started in the person's own terminal: `qtrader team NAME`.

On a Claude plan this only opens Claude Code in the desk folder. It signs in with the person's own plan, so
no key, token or address of Anthropic is passed on. Every permission it asks for stays with the person.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from subprocess import Popen

import psycopg

from qtrader.paths import DESK


@dataclass(frozen=True)
class Team:
    name: str
    title: str
    what: str
    command: str  # what a person types in Claude Code
    lock: int  # the advisory lock this team holds while it works


TEAMS = {
    team.name: team
    for team in (
        Team("trading", "Trading desk", "Studies a stock and may propose a paper trade.", "/cycle", 7300006),
        Team("review", "Second look", "Says keep or sell for trades the desk holds.", "/review", 7300013),
        Team("ideas", "Stock ideas", "Presents stocks from the market scan.", "/research", 7300010),
        Team("tech", "Tech team", "Builds and tests a change you ask for.", "/change", 7300007),
        Team("security", "Security team", "Audits the whole desk for weaknesses.", "/security", 7300011),
        Team("models", "Model team", "Looks for a better prediction model.", "/study", 7300008),
        Team("simulation", "Simulation team", "Trades pretend money on real prices.", "/simulate", 7300012),
        Team("community", "Community team", "Reads AI-Trader and drafts posts.", "/community", 7300009),
    )
}

# Where the person's own sign-in is, and which shell Claude Code uses on Windows. Neither holds a key.
KEPT = ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_GIT_BASH_PATH")


def is_working(connection: psycopg.Connection, team: Team) -> bool:
    """Whether any program holds this team's lock. It only looks, and never takes the lock itself."""
    row = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted "
        "AND database = (SELECT oid FROM pg_database WHERE datname = current_database()) "
        "AND classid = 0 AND objid = %s::oid AND objsubid = 1) AS working",
        (team.lock,),
    ).fetchone()
    return row["working"]


def clean_env(environ: Mapping[str, str]) -> dict[str, str]:
    """The environment without anything that could make Claude Code use a key or another address."""
    return {
        name: value
        for name, value in environ.items()
        if name.upper() in KEPT or not name.upper().startswith(("ANTHROPIC", "CLAUDE"))
    }


def run_claude(program: str, prompt: str) -> int:
    """Open Claude Code in this terminal and wait until it has ended, however often Ctrl+C is pressed.

    It gets the same Ctrl+C and decides itself what to do. Returning earlier would free the team's place
    while the team still works.
    """
    child = Popen([program, prompt], cwd=DESK, env=clean_env(os.environ))
    interrupted = False
    while True:
        try:
            code = child.wait()
            break
        except KeyboardInterrupt:
            interrupted = True
    if code == 0:
        return 0
    return 130 if interrupted else 1
