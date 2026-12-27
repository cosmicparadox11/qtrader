"""What code can check about the desk's safety by itself. An agent cannot skip or soften any of it.

A check that could not be made says so. It never counts as passed.
"""

from __future__ import annotations

import asyncio
import json
import re
import tomllib
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import psycopg

from qtrader.changes.checks import check_file
from qtrader.changes.files import live_names, read_live
from qtrader.harness.settings import load_agent, load_permissions
from qtrader.security.risky import secrets_in

# A free public list of known weaknesses, https://google.github.io/osv.dev/post-v1-querybatch/, read on
# 24 December 2026. It is sent the names and versions of the desk's public packages and nothing else.
KNOWN = "https://api.osv.dev/v1"
NAME = "trading-desk/1.0"
MOST_DETAILS = 15
BUILT_IN = set("Bash PowerShell Read Edit Write NotebookEdit Glob Grep WebFetch WebSearch".split())
# Tables that hold money, orders sent or stops. The agents' database role may read them and no more.
MONEY = (
    "trade.fills trade.cash trade.equity trade.books risk.halts paper.orders paper.fills practice.orders "
    "practice.fills forward.tests community.answers market.quotes market.rule_checks audit.events"
).split()

Ask = Callable[[str, dict[str, Any] | None], dict[str, Any]]


def ask_list(path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json", "User-Agent": NAME}
    with urllib.request.urlopen(urllib.request.Request(KNOWN + path, data, headers), timeout=15) as reply:
        return json.loads(reply.read())


def packages(code: Path) -> list[dict[str, Any]]:
    """The packages the desk installs, from its lock file, without the desk itself."""
    lock = tomllib.loads((code / "uv.lock").read_text("utf-8"))
    return [p for p in lock["package"] if "registry" in p["source"]]


def _known_weaknesses(code: Path, ask: Ask) -> tuple[bool | None, str]:
    wanted = packages(code)
    query = [{"package": {"name": p["name"], "ecosystem": "PyPI"}, "version": p["version"]} for p in wanted]
    try:
        results = ask("/querybatch", {"queries": query})["results"]
        if len(results) != len(wanted):
            raise ValueError("the answer has another length than the question")
        hits = [(p, v["id"]) for p, r in zip(wanted, results, strict=True) for v in r.get("vulns", [])]
        said = []
        for package, number in hits[:MOST_DETAILS]:
            more = ask(f"/vulns/{number}", None)
            fixed = [
                event["fixed"]
                for a in more.get("affected", [])
                if a.get("package", {}).get("name", "").lower() == package["name"].lower()
                for r in a.get("ranges", [])
                if r.get("type") == "ECOSYSTEM"
                for event in r.get("events", [])
                if "fixed" in event
            ]
            level = more.get("database_specific", {}).get("severity", "not rated")
            fix = f", fixed in {' or '.join(dict.fromkeys(fixed))}" if fixed else ", no fix named"
            title = " ".join(str(more.get("summary") or "no title").split())[:160]
            said.append(f"{package['name']} {package['version']}: {title} ({number}, {level.lower()}{fix})")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        return None, f"the public list did not give a usable answer: {type(error).__name__}"
    if not hits:
        return True, f"none for {len(wanted)} packages"
    left = f", and {len(hits) - len(said)} more" if len(hits) > len(said) else ""
    return False, "; ".join(said) + left


def _locked(code: Path) -> tuple[bool, str]:
    wanted = packages(code)
    loose = [
        p["name"]
        for p in wanted
        if not all(f.get("hash") for f in [*p.get("wheels", []), *([p["sdist"]] if "sdist" in p else [])])
    ]
    return not loose, f"without a fingerprint: {', '.join(loose)}" if loose else f"all {len(wanted)} are"


def _secrets(code: Path, desk: Path) -> tuple[bool, str]:
    found = [hit for name in live_names(code) for hit in secrets_in(name, read_live(code, name) or "")]
    for path in sorted(desk.rglob("*")):
        if path.is_file() and path.suffix in (".md", ".json"):
            found += secrets_in(path.relative_to(desk.parent).as_posix(), path.read_text("utf-8"))
    ignored = (code / ".gitignore").read_text("utf-8").split()
    found += [f".gitignore does not name {name}" for name in (".env", "secrets/") if name not in ignored]
    return not found, "; ".join(found[:10]) or "none found, and git ignores .env and secrets/"


def _guards(code: Path, desk: Path) -> tuple[bool, str]:
    settings = json.loads((desk / ".claude" / "settings.json").read_text("utf-8"))
    before = settings["hooks"]["PreToolUse"]
    faults = []
    if not any(
        group["matcher"] == "*"
        and any(h.get("tool") == "check_tool_use" and h.get("onFailure") == "block" for h in group["hooks"])
        for group in before
    ):
        faults.append("the desk folder's guard does not block when it fails")
    if 'on_failure="block"' not in (code / "qtrader/harness/guard.py").read_text("utf-8"):
        faults.append("guard.py does not block when it fails")
    if settings["permissions"].get("defaultMode") != "dontAsk":
        faults.append("the desk folder asks instead of refusing")
    if missing := BUILT_IN - set(settings["permissions"]["deny"]):
        faults.append(f"the desk folder does not forbid {', '.join(sorted(missing))}")
    return not faults, "; ".join(faults) or "both block when they fail, and files, shell and web are shut off"


def _agents(desk: Path, config: Path) -> tuple[bool, str]:
    files, faults = desk / ".claude" / "agents", []
    roles = load_permissions(config).roles
    for role in roles:
        try:
            load_agent(role, files, config)
        except (OSError, ValueError) as error:
            faults.append(str(error))
    faults += [f"{p.stem} has no entry" for p in sorted(files.glob("*.md")) if p.stem not in roles]
    return not faults, "; ".join(faults) or f"all {len(roles)} agents have exactly the tools on their list"


def _rights(connection: psycopg.Connection) -> tuple[bool, str]:
    # By number and not by name, because the role may not even look a name up in some of these places.
    tables = connection.execute(
        "SELECT c.oid, n.nspname || '.' || c.relname AS name FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname || '.' || c.relname = ANY(%s) "
        "ORDER BY name",
        (MONEY,),
    ).fetchall()
    if len(tables) != len(MONEY):
        raise ValueError(f"{len(tables)} of {len(MONEY)} tables are in the database")
    found = []
    for table in tables:
        for right in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            test = "has_any_column_privilege" if right in ("INSERT", "UPDATE") else "has_table_privilege"
            row = connection.execute(
                f"SELECT {test}('qtrader_app', %s::oid, %s) AS may", (table["oid"], right)
            ).fetchone()
            if row["may"]:
                found.append(f"{right} on {table['name']}")
    return not found, f"the agents' role has {', '.join(found)}" if found else f"{len(MONEY)} tables checked"


def _network(code: Path) -> tuple[bool, str]:
    found = []
    for name in live_names(code):
        if name.startswith("qtrader/") and name.endswith(".py") and not name.startswith("qtrader/security/"):
            text = read_live(code, name) or ""
            if re.search(r"""["'](?:0\.0\.0\.0|::)["']""", text):
                found.append(f"{name} listens to everyone")
    compose = code / "docker-compose.yml"
    if compose.is_file():
        for port in re.findall(r"""ports:\s*\[([^\]]*)\]""", compose.read_text("utf-8")):
            found += [
                f"docker-compose.yml opens {p.strip()}" for p in port.split(",") if "127.0.0.1:" not in p
            ]
    return not found, "; ".join(found) or "every server is set to answer this computer only"


def _audit_trail(connection: psycopg.Connection) -> tuple[bool, str]:
    broken = connection.execute("SELECT audit.first_broken() AS at").fetchone()["at"]
    return broken is None, "intact" if broken is None else f"broken from event {broken}"


def _pages(code: Path) -> tuple[bool, str]:
    names = [n for n in live_names(code) if n.startswith("web/")]
    found = [p for name in names for p in check_file(name, read_live(code, name) or "")]
    return not found, "; ".join(found[:10]) or f"{len(names)} files checked"


def _door(code: Path, config: Path) -> tuple[bool, str]:
    """Knock at every address of the website without a key, on a copy of it that is served to nobody."""
    from qtrader.dashboard.server import PAGES, build

    app = build(8700, code, config, code)[0].app()
    files = [f.name for f in sorted((code / "web" / "dashboard").iterdir())]
    asked = ["/", *(f"/{name}" for name in files), *(f"/api/{page}" for page in PAGES), "/api/agents/ceo"]
    opened = []

    async def knock(path: str) -> int:
        said, asked_once = [], False

        async def receive() -> dict[str, Any]:
            nonlocal asked_once
            if asked_once:  # a page that is being sent asks again and again whether we are still there
                await asyncio.Event().wait()
            asked_once = True
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            said.append(message)

        await app({"type": "http", "method": "GET", "path": path, "raw_path": path.encode(), "root_path": "",
                   "query_string": b"", "headers": [(b"host", b"127.0.0.1")], "scheme": "http",
                   "http_version": "1.1", "client": None, "server": None}, receive, send)  # fmt: skip
        return said[0]["status"]

    async def knock_everywhere() -> list[int]:
        return [await knock(path) for path in asked]

    with ThreadPoolExecutor(1) as aside:  # the desk's own server may have a loop running already
        for path, status in zip(asked, aside.submit(asyncio.run, knock_everywhere()).result(), strict=True):
            if status != 403:
                opened.append(f"{path} answers {status}")
    return not opened, "; ".join(opened) or f"{len(asked)} addresses, and none opens without a key"


def _visitors(connection: psycopg.Connection) -> tuple[bool, str]:
    rows = connection.execute(
        "SELECT kind, count(*) AS n FROM audit.events WHERE kind IN ('door.wrong_key', 'door.above_rank') "
        "AND at > now() - interval '7 days' GROUP BY kind ORDER BY kind"
    ).fetchall()
    names = {"door.wrong_key": "tried a wrong key", "door.above_rank": "asked for something above a rank"}
    return not rows, "; ".join(f"{r['n']} {names[r['kind']]}" for r in rows) or "nobody in 7 days"


def look(
    connection: psycopg.Connection, code: Path, desk: Path, config: Path, ask: Ask = ask_list
) -> list[dict[str, Any]]:
    """Every check, in words. `passed` is None where it could not be made."""
    checks = (
        ("No known weakness in the packages the desk uses", lambda: _known_weaknesses(code, ask)),
        ("Every package is pinned to an exact fingerprint", lambda: _locked(code)),
        ("No password, key or token in a file", lambda: _secrets(code, desk)),
        ("Both guards on the agents' tools", lambda: _guards(code, desk)),
        ("Agents have only the tools they are allowed", lambda: _agents(desk, config)),
        ("The agents' database role cannot change money, orders or halts", lambda: _rights(connection)),
        ("Nothing listens to the network", lambda: _network(code)),
        ("The audit trail is unbroken", lambda: _audit_trail(connection)),
        ("Pages load and send nothing outside", lambda: _pages(code)),
        ("The website opens to nobody without a key", lambda: _door(code, config)),
        ("Nobody was turned away at the website's door", lambda: _visitors(connection)),
    )
    found = []
    for name, check in checks:
        try:
            with connection.transaction():  # so that one that fails in the database spares the others
                passed, seen = check()
        except (OSError, ValueError, KeyError, psycopg.Error) as error:
            passed, seen = None, f"could not be checked: {error}"
        found.append({"check": name, "passed": passed, "seen": seen})
    return found
