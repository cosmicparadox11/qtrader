"""The page with the buttons: approve, refuse, sell, halt, resume, release a change and roll one back.

It has a port of its own, and no agent may release a change to it (see changes/files.py). The dashboard's
pages are partly written by agents, so three things keep them from pressing a button here:
- another port is another origin, so a page there cannot read this one;
- every button sends a secret that only this page has;
- the browser's own Origin header must name this page.
It opens only through the link printed in the terminal.
"""

from __future__ import annotations

import hmac
import secrets
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from qtrader import db
from qtrader.changes import release
from qtrader.changes.files import Workcopy, needs_person
from qtrader.community import leaders, posts
from qtrader.dashboard.data import Board
from qtrader.dashboard.html import Html, h, join
from qtrader.harness.material import page_hash
from qtrader.harness.settings import home_market
from qtrader.risk.engine import trim
from qtrader.trading import person

COOKIE = "qtrader_controls"
STYLE = Path(__file__).with_name("controls.css")
CODE_WARNING = (
    "This changes code that runs on your computer. If you release it, every test runs first, which takes a "
    "few minutes. It is released only if all of them pass."
)


def _item(*text: Any, buttons: tuple[Any, ...] = ()) -> Html:
    return h("div", *text, h("div", *buttons, class_="row") if buttons else None, class_="item")


def _list(title: str, items: list[Html]) -> Html:
    return join([h("h2", title), *(items or [h("p", "None.", class_="quiet")])])


def _quiet(text: Any) -> Html:
    return h("p", text or "", class_="quiet")


class Controls:
    def __init__(self, root: Path, config: Path, code: Path, port: int, clock: Callable[[], datetime]):
        self.root, self.config, self.code, self.clock = root, config, code, clock
        self.origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
        self.address = f"http://127.0.0.1:{port}/"
        self.key, self.session, self.secret = (secrets.token_urlsafe(24) for _ in range(3))

    @property
    def link(self) -> str:
        """Printed in the terminal. Whoever has it can press the buttons."""
        return f"{self.address}?key={self.key}"

    def app(self) -> Starlette:
        hosts = Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
        routes = [
            Route("/", self.home),
            Route("/change/{id}", self.change),
            Route("/do/{action}", self.do, methods=["POST"]),
        ]
        return Starlette(routes=routes, middleware=[hosts])

    # --- who is asking ----------------------------------------------------

    def _known(self, request: Request) -> bool:
        return hmac.compare_digest(request.cookies.get(COOKIE, ""), self.session)

    def _page(self, title: str, body: Html, status: int = 200) -> HTMLResponse:
        nonce = secrets.token_urlsafe(12)
        policy = {
            "default-src": "'none'",
            "style-src": f"'nonce-{nonce}'",
            "form-action": "'self'",
            "base-uri": "'none'",
            "frame-ancestors": "'none'",
        }
        headers = {
            "content-security-policy": "; ".join(f"{name} {value}" for name, value in policy.items()),
            "x-frame-options": "DENY",
            "x-content-type-options": "nosniff",
            "referrer-policy": "same-origin",  # keeps the Origin header on our own buttons
            "cross-origin-opener-policy": "same-origin",
            "cache-control": "no-store",
        }
        head = [
            h("meta", charset="utf-8"),
            h("meta", name="viewport", content="width=device-width, initial-scale=1"),
            h("title", f"{title}, QTrader"),
            h("style", Html(STYLE.read_text(encoding="utf-8")), nonce=nonce),
        ]
        page = h("html", h("head", *head), h("body", body), lang="en")
        return HTMLResponse(f"<!doctype html>{page}", status, headers)

    def _locked(self) -> HTMLResponse:
        text = "Open this page with the link that the dashboard printed in your terminal."
        return self._page("Locked", join([h("h1", "Locked"), h("p", text)]), 403)

    def _button(self, action: str, label: str, kind: str = "", **values: Any) -> Html:
        hidden = [
            h("input", type="hidden", name=name, value=value)
            for name, value in ({"secret": self.secret} | values).items()
        ]
        return h("form", *hidden, h("button", label, class_=kind), method="post", action=f"/do/{action}")

    # --- the pages --------------------------------------------------------

    async def home(self, request: Request) -> Response:
        given = request.query_params.get("key")
        if given is not None:
            if not hmac.compare_digest(given.encode(), self.key.encode()):
                return self._locked()
            reply = RedirectResponse("/", 303)  # so that the key does not stay in the address bar
            reply.set_cookie(COOKIE, self.session, httponly=True, samesite="strict")
            return reply
        if not self._known(request):
            return self._locked()
        body = await run_in_threadpool(self._home, request.query_params.get("said"))
        return self._page("Controls", body)

    def _home(self, said: str | None) -> Html:
        now = self.clock()
        with db.connect() as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            board = Board(connection, self.root, self.config, now)
            waiting, positions = board.approvals(), board.overview()["positions"]
            halts = person.halted_because(connection, self.root, now)
            drafts = posts.waiting(connection)
            buys = [b for b in leaders.recent_buys(connection, self.config, now) if not b["not_now"]]
            released = connection.execute(
                "SELECT id, summary FROM ops.changes WHERE status = 'released' "
                "ORDER BY released_at DESC LIMIT 5"
            ).fetchall()
        return join(
            [
                h("h1", "Controls"),
                _quiet("Only you can press these. All money is simulated."),
                h("p", said, class_="said") if said else "",
                _list("Trading", self._trading(halts)),
                _list("Trades that wait for you", [self._trade(t) for t in waiting["trades"]]),
                _list("Changes that wait for you", [self._waiting(c) for c in waiting["changes"]]),
                _list("Posts that wait for you", [self._post(p) for p in drafts]),
                _list("Trades of others you can have looked at", [self._copy(b) for b in buys]),
                _list("Open positions", [self._position(p) for p in positions]),
                _list("Released changes", [self._released(c) for c in released]),
            ]
        )

    def _trading(self, halts: list[dict[str, Any]]) -> list[Html]:
        found = []
        if halts:
            seen = ",".join(str(halt["id"] or 0) for halt in halts)
            again = self._button("resume", "Start trading again", "main", seen=seen)
            found.append(_item(*(h("p", f"Halted: {halt['reason']}") for halt in halts), buttons=(again,)))
        if all(halt["id"] is not None for halt in halts):
            text = "Stops every agent and every order, the stops on open trades too."
            found.append(_item(h("p", text), buttons=(self._button("halt", "Halt everything", "stop"),)))
        return found

    def _trade(self, t: dict[str, Any]) -> Html:
        value = f"{Decimal(t['value']):,.2f} {home_market(self.config).currency}, simulated"
        return _item(
            h("p", h("b", f"Buy {t['quantity']} {t['symbol']}"), " (made up)" if t["made_up"] else ""),
            h("p", f"At up to {t['entry']} {t['currency']}, worth {value}"),
            h("p", f"Sells at {t['stop']} (stop) or {t['target']} (target)"),
            _quiet(f"It waits because {t['why']}. Until {t['until'][:16].replace('T', ' ')}"),
            buttons=(
                self._button("approve", "Approve", "main", ticket=t["ticket"]),
                self._button("refuse", "Refuse", ticket=t["ticket"]),
            ),
        )

    def _post(self, post: dict[str, Any]) -> Html:
        """Exactly what would go out. The button approves this text and no other."""
        body = posts.payload(post)
        lines = [f"{name}: {value}" for name, value in body.items()]
        return _item(
            h("p", h("b", f"Post {post['id']}"), f", a {post['kind']}, for everyone on AI-Trader to read"),
            h("pre", *(h("span", line) for line in "\n".join(lines).splitlines())),
            _quiet(f"Reviewed: {post['note']}"),
            buttons=(
                self._button("post", "Post it", "main", post=post["id"], seen=page_hash(body)),
                self._button("drop_post", "Refuse", post=post["id"], seen=page_hash(body)),
            ),
        )

    def _copy(self, b: dict[str, Any]) -> Html:
        verdict = (b["score"] or {}).get("verdict", "not judged yet")
        return _item(
            h("p", h("b", b["symbol"]), f", bought at {trim(b['price'])} by {b['name']}"),
            _quiet(f"Their record at our prices: {verdict}"),
            _quiet("The next cycle builds its own trade from this or passes. All limits apply."),
            buttons=(self._button("copy", "Have the desk look at it", signal=b["signal"]),),
        )

    def _waiting(self, c: dict[str, Any]) -> Html:
        read = h("a", "Read every line before you release it", href=f"/change/{c['id']}")
        return _item(h("p", h("b", c["id"]), f": {c['request']}"), _quiet(c["summary"]), h("p", read))

    def _position(self, p: dict[str, Any]) -> Html:
        text = f": {p['held']} shares, now at {p['price']}, gain {Decimal(p['gain']):,.2f}"
        sell = self._button("close", "Sell as soon as the market is open", symbol=p["symbol"])
        return _item(h("p", h("b", p["symbol"]), text), buttons=(sell,))

    def _released(self, c: dict[str, Any]) -> Html:
        undo = self._button("rollback", "Roll back", change=c["id"])
        return _item(h("p", h("b", c["id"]), f": {c['summary'] or ''}"), buttons=(undo,))

    async def change(self, request: Request) -> Response:
        if not self._known(request):
            return self._locked()
        body = await run_in_threadpool(self._change, request.path_params["id"])
        return self._page("Change", body) if body else self._page("None", h("h1", "No such change"), 404)

    def _change(self, change_id: str) -> Html | None:
        with db.connect() as connection:
            row = connection.execute("SELECT * FROM ops.changes WHERE id = %s", (change_id,)).fetchone()
            if row is None:
                return None
            copy = Workcopy(change_id, self.code)
            files, diff = list(copy.files(connection)), copy.diff(connection)
        colour = {"+": "add", "-": "cut"}
        parts = [
            h("p", h("a", "Back", href="/")),
            h("h1", change_id),
            h("p", f"You asked: {row['request']}"),
            _quiet(row["summary"]),
            h("p", f"State: {row['status'].replace('_', ' ')}"),
            h("pre", *(h("span", line, class_=colour.get(line[:1])) for line in diff.splitlines())),
        ]
        if row["status"] == "waiting_person" and needs_person(files):
            parts.append(h("p", CODE_WARNING) if runs_code(files) else "")
            yes = self._button("release", "Release it", "main", change=change_id)
            no = self._button("refuse_change", "Refuse it", change=change_id)
            parts.append(h("div", yes, no, class_="row"))
        return join(parts)

    # --- the buttons ------------------------------------------------------

    async def do(self, request: Request) -> Response:
        body = (await request.body()).decode("utf-8", "replace")
        form = {name: values[0] for name, values in parse_qs(body).items()}
        genuine = hmac.compare_digest(form.get("secret", "").encode(), self.secret.encode())
        if not (self._known(request) and genuine and request.headers.get("origin") in self.origins):
            return self._locked()
        try:
            said = await run_in_threadpool(self._do, request.path_params["action"], form)
        except (LookupError, ValueError, release.CannotRelease) as reason:
            said = f"Not done: {reason}"
        return RedirectResponse(f"/?{urlencode({'said': said[:1500]})}", 303)

    def _do(self, action: str, form: dict[str, str]) -> str:
        now = self.clock()
        if action == "halt":
            person.halt(self.root)
            return "Halted. No agent starts and no order goes out."
        if action == "close":
            found = person.close(form["symbol"])
            return "The watch sells it as soon as the market is open." if found else "There is no open trade."
        if action in ("post", "drop_post"):
            posts.decide(int(form["post"]), action == "post", form["seen"], now)
            return "Approved. The watch posts it." if action == "post" else "Refused. It will not be posted."
        if action == "copy":
            buy = leaders.ask_for_copy(self.config, int(form["signal"]), now)
            return f"The next cycle looks at {buy['symbol']}."
        if action == "release":
            return release_by_person(form["change"], self.code, now)
        with db.connect() as connection:
            if action == "resume":
                halts = person.halted_because(connection, self.root, now)
                seen = form["seen"].split(",")
                person.resume(self.root, [halt for halt in halts if str(halt["id"] or 0) in seen], now)
                return "Trading may go on."
            if action == "approve":
                person.approve(connection, self.root, self.config, int(form["ticket"]), now)
                return "Approved. The watch checks it once more and sends it."
            if action == "refuse":
                person.refuse(connection, int(form["ticket"]))
                return "Refused."
            if action == "refuse_change":
                release.refuse(connection, form["change"], now)
                return "Refused. Nothing was changed."
            if action == "rollback":
                files = release.roll_back(connection, form["change"], self.code, now)
                return f"Rolled back: {', '.join(files)}."
        raise LookupError(f"there is no button called {action}")


def runs_code(files: list[str]) -> bool:
    return any(not name.startswith("web/") for name in files)


def release_by_person(change_id: str, code: Path, now: datetime) -> str:
    """Run the tests if the change has code in it, then release. The terminal uses this too."""
    with db.connect() as connection:
        files = list(Workcopy(change_id, code).files(connection))
    if runs_code(files):
        with db.connect() as connection:
            passed, report = release.run_tests(connection, change_id, code)
        if not passed:
            raise release.CannotRelease(f"its tests fail, so it stays out.\n{report}")
    with db.connect() as connection:
        release.release(connection, change_id, code, "person", now)
    after = ""
    if runs_code(files):
        first = "Run `uv run python -m qtrader setup`, then restart"
        migrates = any(name.startswith("db/migrations/") for name in files)
        after = f" {first if migrates else 'Restart'} the watch and the desk window to use it."
    return f"Released: {', '.join(files)}.{after}"
