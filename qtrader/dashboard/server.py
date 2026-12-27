"""Serves the company's website on this computer only: pages and data on one port, the buttons on the next.

Nothing is served to anybody who has not come in through the door (see office/door.py). What a visitor's rank
does not allow is taken out here, before it is sent, and never only hidden by a page.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import threading
import time
import webbrowser
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any

import psycopg
import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from qtrader import db
from qtrader.dashboard.controls import Controls
from qtrader.dashboard.data import Board
from qtrader.dashboard.html import h, join
from qtrader.dashboard.rules import page_headers
from qtrader.office import reports
from qtrader.office.company import YOU, Company, load_company
from qtrader.office.door import Door, Session, passes
from qtrader.paths import CODE, HOME, HOME_CONFIG

PORT = 8700
PAGES = (
    "overview", "trades", "research", "approvals", "runs", "agents", "models", "simulation", "community",
    "risk", "operations", "security",
)  # fmt: skip
COOKIE = "qtrader_site"
LONGEST_WAIT = 25  # seconds that a page's request may wait for something new
LOOK_EVERY = 1.0
MOST_WAITING = 60  # requests at once
HISTORY = 12  # earlier reports of one employee

# One line that changes whenever anything a page shows may have changed. Cheap enough to ask every second.
PULSE = """
SELECT concat_ws('|', (SELECT max(id) FROM audit.events), (SELECT max(at) FROM trade.equity),
  (SELECT max(at) FROM market.quotes), (SELECT max(at) FROM office.collected),
  (SELECT concat_ws(',', count(*), count(finished_at), count(began_at), max(finished_at)) FROM desk.tasks),
  (SELECT concat_ws(',', count(*), count(finished_at)) FROM desk.cycles),
  (SELECT string_agg(status || n, ',' ORDER BY status) FROM
     (SELECT status, count(*) AS n FROM trade.tickets GROUP BY status) t),
  (SELECT string_agg(status || n, ',' ORDER BY status) FROM
     (SELECT status, count(*) AS n FROM trade.orders GROUP BY status) o),
  (SELECT string_agg(status || n, ',' ORDER BY status) FROM
     (SELECT status, count(*) AS n FROM ops.changes GROUP BY status) c),
  (SELECT concat_ws(',', count(*), count(ends_at)) FROM risk.halts),
  (SELECT concat_ws(',', count(*), max(day)) FROM research.readings),
  (SELECT concat_ws(',', count(*), count(finished_at)) FROM research.rounds),
  (SELECT concat_ws(',', max(id), max(through), max(doing), count(stopped_at)) FROM sim.runs),
  (SELECT concat_ws(',', count(*), count(finished_at)) FROM sim.rounds),
  (SELECT concat_ws(',', count(*), count(note)) FROM community.posts),
  (SELECT count(*) FROM community.inbox)) AS line
"""


class Site:
    def __init__(self, root: Path, config: Path, code: Path, controls: str, clock: Callable[[], datetime]):
        self.root, self.config, self.code, self.controls, self.clock = root, config, code, controls, clock
        self.door = Door(config, clock)
        self._waiting = 0
        self._pulse: tuple[float, str] = (float("-inf"), "")
        self._kept: dict[tuple[str, ...], tuple[str, dict[str, Any]]] = {}
        self._lock = threading.Lock()

    def app(self) -> Starlette:
        return Starlette(
            routes=[
                Route("/enter", self.enter),
                Route("/api/{page}", self.data),
                Route("/api/{page}/{id}", self.data),
                Mount("/", Guarded(self)),
            ],
            middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])],
        )

    # --- the door -------------------------------------------------------------

    async def session(self, request: Request) -> Session | None:
        return await run_in_threadpool(self.door.who, request.cookies.get(COOKIE))

    async def enter(self, request: Request) -> Response:
        try:
            token = await run_in_threadpool(self.door.enter, request.query_params.get("key", "")[:200])
        except psycopg.Error:
            return locked("The database did not answer. Run: uv run python -m qtrader setup", 503)
        if token is None:
            return locked("This link does not work. It is old, or its pass has ended.")
        reply = RedirectResponse("/", 303, headers=page_headers())  # the key leaves the address bar
        hours = load_company(self.config).signed_in_hours
        reply.set_cookie(COOKIE, token, max_age=hours * 3600, httponly=True, samesite="strict")
        return reply

    # --- the data -------------------------------------------------------------

    async def data(self, request: Request) -> Response:
        # Another port on this computer is another site to us, although a browser would send it our cookie.
        if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
            return answer({"error": "only the website itself may ask"}, 403)
        page, one = request.path_params["page"], request.path_params.get("id")
        if page not in PAGES or (one is not None and page not in ("runs", "agents")):
            return answer({"error": "there is no such page"}, 404)
        seen = request.query_params.get("seen")
        until = time.monotonic() + LONGEST_WAIT
        if seen and self._waiting >= MOST_WAITING:
            return answer({"error": "too many open pages"}, 503)
        self._waiting += 1
        try:
            looked = None
            while True:
                session = await self.session(request)  # again each time, because a pass can end meanwhile
                if session is None:
                    return answer({"error": "Come in with the link from your terminal.", "locked": True}, 403)
                pulse = await run_in_threadpool(self.pulse)
                if pulse != looked:
                    status, found = await run_in_threadpool(
                        self._read, session, request.query_params.get("as"), page, one, pulse
                    )
                    if status != 200 or found["tag"] != seen:
                        return answer(found, status)
                    looked = pulse
                if not seen or time.monotonic() > until or await request.is_disconnected():
                    return answer({"same": True, "tag": seen})
                await asyncio.sleep(LOOK_EVERY)
        except psycopg.errors.UndefinedTable:
            return answer({"error": "the database is older than the code. Run: qtrader setup"}, 503)
        except psycopg.Error as error:
            return answer({"error": f"the database did not answer ({type(error).__name__})"}, 503)
        finally:
            self._waiting -= 1

    def pulse(self) -> str:
        """The line of the moment. Every open page shares it, so more pages do not mean more questions."""
        with self._lock:
            at, line = self._pulse
            if time.monotonic() - at < LOOK_EVERY * 0.9:
                return line
            with db.connect() as connection:
                connection.execute("SET TRANSACTION READ ONLY")
                line = connection.execute(PULSE).fetchone()["line"]
                board = Board(connection, self.root, self.config, self.clock())
                common = board.common()
            line += json.dumps([common[k] for k in ("session", "watch_running", "halts", "waiting")])
            self._pulse = (time.monotonic(), line)
            return line

    def _read(
        self, session: Session, wanted: str | None, page: str, one: str | None, pulse: str
    ) -> tuple[int, dict[str, Any]]:
        """One page for one visitor. `wanted` is the employee through whose eyes a boss wants to look."""
        company = load_company(self.config)
        viewer = wanted or session.role
        if viewer != session.role and viewer not in company.below(session.role):
            self.door.note("above_rank", {"role": session.role, "about": "somebody else's view"})
            return 403, {"error": "That is above your rank."}
        if not company.may_open(viewer, page) or (
            page == "agents" and one is not None and not company.may_read(viewer, one)
        ):
            if viewer == session.role:  # a boss who tries out a lower rank has done nothing wrong
                self.door.note("above_rank", {"role": viewer, "about": page})
            return 403, {"error": f"This page is not for the rank of {viewer}."}
        key = (session.role, viewer, page, one or "")
        with self._lock:
            kept = self._kept.get(key)
        if kept and kept[0] == pulse:
            return 200, kept[1]
        found = self._make(company, session, viewer, page, one)
        steady = {"page": found["page"], "desk": {k: v for k, v in found["desk"].items() if k != "now"}}
        found["tag"] = sha256(json.dumps(steady, sort_keys=True, default=str).encode()).hexdigest()[:24]
        with self._lock:
            if len(self._kept) > 100:
                self._kept.clear()
            self._kept[key] = (pulse, found)
        return 200, found

    def _make(
        self, company: Company, session: Session, viewer: str, page: str, one: str | None
    ) -> dict[str, Any]:
        with db.connect() as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            board = Board(
                connection, self.root, self.config, self.clock(), self.controls if viewer == YOU else ""
            )
            desk = board.common() | {"viewer": self._viewer(company, session, viewer)}
            if one is not None and page == "runs":
                return {"desk": desk, "page": board.run(one)}
            special = {"overview": self._overview, "agents": self._agents, "security": self._security}
            if page in special:
                found = special[page](board, company, viewer, one)
            else:
                found = getattr(board, page)()
        found = company.trimmed(viewer, page, found)
        # What only one employee may see stays closed to a boss who looks through that employee's eyes.
        return {"desk": desk, "page": company.trimmed(session.role, page, found)}

    @staticmethod
    def _viewer(company: Company, session: Session, viewer: str) -> dict[str, Any]:
        return {
            "role": viewer,
            "title": "The owner" if viewer == YOU else company.staff[viewer].title,
            "rank": company.rank(viewer),
            "signed_in_as": session.role,
            "pages": [p for p in PAGES if company.may_open(viewer, p)],
            "may_look_as": [r for r in company.staff if r in company.below(session.role)],
        }

    # --- pages that need the company as well ----------------------------------

    def _briefs(self, company: Company, viewer: str, tz: Any) -> dict[str, Any]:
        """The newest report of everyone this visitor may read. The database checks it a second time."""
        with db.connect(role=reports.DOOR) as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            reports.looking_as(connection, viewer)
            rows = reports.newest(connection, [r for r in company.staff if company.may_read(viewer, r)])
        return {role: shown(row, tz) for role, row in rows.items()}

    def _overview(self, board: Board, company: Company, viewer: str, _: str | None) -> dict[str, Any]:
        research = board.research() if company.may_see(viewer, "overview.funnel") else None
        at = board.db.execute("SELECT at FROM office.collected").fetchone()
        return {
            "money": board.overview() if company.may_see(viewer, "overview.money") else None,
            "funnel": research and research["funnel"],
            "day": board.day(),
            "company": chart(company, viewer),
            "briefs": self._briefs(company, viewer, board.home.tz),
            "collected_at": board._time(at and at["at"]),
        }

    def _agents(self, board: Board, company: Company, viewer: str, one: str | None) -> dict[str, Any]:
        if one is not None:
            with db.connect(role=reports.DOOR) as connection:
                connection.execute("SET TRANSACTION READ ONLY")
                reports.looking_as(connection, viewer)
                rows = connection.execute(
                    "SELECT * FROM office.briefs WHERE role = %s ORDER BY id DESC LIMIT %s", (one, HISTORY)
                ).fetchall()
            return {"role": one, "earlier": [shown(row, board.home.tz) for row in rows]}
        found = board.agents()
        mine = {role for role in company.staff if company.may_read(viewer, role)}
        return found | {
            "agents": [a for a in found["agents"] if a["role"] in mine],
            "lessons": [x for x in found["lessons"] if mine & set(x["roles"])],
            "company": chart(company, viewer),
            "briefs": self._briefs(company, viewer, board.home.tz),
        }

    def _security(self, board: Board, company: Company, viewer: str, _: str | None) -> dict[str, Any]:
        given = None
        if company.may_see(viewer, "security.passes"):
            with db.connect(role=reports.DOOR) as connection:
                connection.execute("SET TRANSACTION READ ONLY")
                given = [
                    p | {k: board._time(p[k]) for k in ("made_at", "expires_at")}
                    for p in passes(connection, board.now)
                ]
        ranks = [
            {
                "role": role,
                "rank": company.rank(role),
                "pages": [p for p in PAGES if company.may_open(role, p)],
            }
            for role in (YOU, *company.staff)
            if role != YOU or viewer == YOU
            if viewer == YOU or company.may_read(viewer, role)
        ]
        return board.security() | {"passes": given, "ranks": ranks}


def shown(row: dict[str, Any], tz: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "role": row["role"],
        "at": row["at"].astimezone(tz).isoformat(timespec="seconds"),
        "state": row["state"],
        "headline": row["headline"],
    } | row["content"]


def chart(company: Company, viewer: str) -> dict[str, Any]:
    """Who works here. Everybody may know that. Whether a report opens depends on the rank."""
    return {
        "departments": company.departments,
        "staff": [
            {
                "role": role,
                "title": e.title,
                "boss": e.boss,
                "department": e.department,
                "rank": company.rank(role),
                "readable": company.may_read(viewer, role),
            }
            for role, e in company.staff.items()
        ],
    }


def answer(body: dict[str, Any], status: int = 200) -> Response:
    text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    return Response(text, status, page_headers(), "application/json")


def locked(why: str, status: int = 403) -> HTMLResponse:
    nonce = secrets.token_urlsafe(12)
    look = (
        "body{font:16px/1.6 system-ui,sans-serif;max-width:34em;margin:18vh auto;padding:0 20px;"
        "color-scheme:light dark}code{font-size:15px}"
    )
    page = h(
        "html",
        h("head", h("meta", charset="utf-8"), h("title", "QTrader"),
          h("meta", name="viewport", content="width=device-width"), h("style", look, nonce=nonce)),
        h("body", join([
            h("h1", "Members only"),
            h("p", why),
            h("p", "The owner's link is printed in the terminal where the dashboard runs. Everybody else "
                   "needs a pass from the owner."),
        ])),
        lang="en",
    )  # fmt: skip
    policy = f"default-src 'none'; style-src 'nonce-{nonce}'; frame-ancestors 'none'; base-uri 'none'"
    headers = page_headers() | {"content-security-policy": policy}
    return HTMLResponse(f"<!doctype html>{page}", status, headers)


class Guarded(StaticFiles):
    """The pages as they are on disk right now, so that a released change shows after a reload. They are
    for people who have come in, like everything else."""

    def __init__(self, site: Site):
        super().__init__(directory=site.code / "web" / "dashboard", html=True)
        self.site = site

    async def get_response(self, path: str, scope: Any) -> Response:
        try:
            session = await self.site.session(Request(scope))
        except psycopg.Error:
            session = None
        if session is None:
            return locked("You are not signed in, or your time is up.")
        reply = await super().get_response(path, scope)
        reply.headers.update(page_headers())
        return reply


def build(
    port: int,
    root: Path = HOME,
    config: Path = HOME_CONFIG,
    code: Path = CODE,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> tuple[Site, Controls]:
    controls = Controls(root, config, code, port + 1, clock)
    return Site(root, config, code, controls.address, clock), controls


async def _collect(site: Site) -> None:
    """Collect everybody's reports now and every few minutes. A failure is said and never stops the site."""
    said = None
    while True:
        try:
            await run_in_threadpool(reports.collect, site.root, site.config, site.clock())
            said = None
        except Exception as error:  # any fault in a report must leave the website standing
            if (now := f"{type(error).__name__}: {error}") != said:
                print(f"reports could not be collected: {now}", flush=True)
                said = now
        every = timedelta(minutes=load_company(site.config).collect_every_minutes)
        await asyncio.sleep(every.total_seconds())


async def _serve(port: int, open_browser: bool) -> None:
    site, controls = build(port)
    servers = [
        uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=at, log_level="warning"))
        for app, at in ((site.app(), port), (controls.app(), port + 1))
    ]
    address = f"http://127.0.0.1:{port}/enter?key="
    print(f"the website:  {address}{site.door.key}")
    print(f"the controls: {controls.link}")
    print("Keep both links to yourself. The first shows everything, the second can approve trades.")
    print('For anybody else, make a pass: uv run python -m qtrader pass ROLE "their name"')
    print("Stop with Ctrl+C.", flush=True)
    collecting = asyncio.create_task(_collect(site))
    if open_browser:
        asyncio.get_running_loop().call_later(1.5, webbrowser.open, address + site.door.first_key())
    try:
        await asyncio.gather(*(server.serve() for server in servers))
    finally:
        collecting.cancel()


def run(port: int = PORT, open_browser: bool = True) -> None:
    asyncio.run(_serve(port, open_browser))
