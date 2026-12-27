"""Opens the pages of the dashboard and the website in the computer's own browser and reports what went wrong.

The pages come from a working copy and get stored example data, never the real books. The browser has an empty
profile, and every address outside this computer is switched off.
"""

from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.parse
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from qtrader.changes.files import DASHBOARD
from qtrader.dashboard.rules import TYPES, page_headers
from qtrader.dashboard.site import RECORD, SHARED

SAMPLE = Path(__file__).resolve().parent.parent / "dashboard" / "sample.json"
WIDTHS = (1280, 390, 3440)  # a desktop, a phone and an ultrawide screen
TIMEOUT = 60

PROBE = """
window.__found = [];
const note = (text) => { if (!window.__found.includes(text)) window.__found.push(text); };
addEventListener("error", (e) => note(e.message || `${e.target.src || e.target.href} did not load`), true);
addEventListener("unhandledrejection", (e) => note(String(e.reason)));
addEventListener("securitypolicyviolation", (e) =>
  note(`the page's security rules blocked ${e.violatedDirective} ${e.blockedURI}`));
const error = console.error;
console.error = (...a) => { note(a.map(String).join(" ")); error(...a); };
window.__look = () => {
  const wide = document.documentElement.scrollWidth;
  // The menu is the same everywhere, so a tester reads only what is the page's own.
  const text = (document.querySelector("main") ?? document.body).innerText.trim();
  const found = [...window.__found];
  if (wide > innerWidth + 1) found.push(`it is ${wide} wide on a ${innerWidth} screen`);
  if (!text) found.push("it is empty");
  if (document.querySelector("[data-old]")) found.push("it could not read its data");
  for (const node of document.querySelectorAll("a, button, input, select")) {
    const name = node.innerText || node.getAttribute("aria-label") || node.labels?.[0]?.innerText;
    if (!name?.trim()) found.push(`a ${node.tagName.toLowerCase()} has no name for screen readers`);
  }
  return { problems: [...new Set(found)], text };
};
"""
FRAMES = """<!doctype html><meta charset="utf-8"><style>body{margin:0}iframe{border:0;display:block}</style>
%s<pre id="out" hidden></pre><script>
const look = () => { document.getElementById("out").textContent = JSON.stringify(
  [...document.querySelectorAll("iframe")].map((f) => ({ page: f.dataset.page, width: Number(f.width),
    ...(f.contentWindow.__look?.() ?? { problems: ["it did not open"], text: "" }) }))); };
setInterval(look, 200);
</script>"""


FRAME = '<iframe data-page="{page}" src="/{page}" width="{width}" height="900"></iframe>'


class NoBrowser(RuntimeError):
    """The computer has none that can be used, so pages cannot be tested."""


class NoAnswer(NoBrowser):
    """The browser was started but gave nothing. That can pass, so it is worth a second try."""


@dataclass(frozen=True)
class Seen:
    page: str
    width: int
    text: str
    problems: list[str]


@lru_cache
def find_browser() -> str:
    names = ("microsoft-edge", "msedge", "google-chrome", "chrome", "chromium", "chromium-browser")
    places = {
        "win32": [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        ],
        "darwin": [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ],
    }.get(sys.platform, [])
    found = next((p for p in places if Path(p).is_file()), None) or next(
        filter(None, map(shutil.which, names)), None
    )
    if not found:
        raise NoBrowser("pages cannot be tested: Microsoft Edge or Google Chrome is needed")
    return found


def _file(name: str) -> str:
    """Where a page's file is kept. The website borrows some of the dashboard's (see dashboard/site.py)."""
    if name.startswith("site/") and name.removeprefix("site/") not in SHARED:
        return f"web/{name}"
    return DASHBOARD + name.removeprefix("site/")


def sample_reply(path: str) -> dict | None:
    data = json.loads(SAMPLE.read_text(encoding="utf-8"))
    return data.get(path) or data.get(f"{path.split('/')[0]}/*")


class Server(ThreadingHTTPServer):
    """All pages open at once, and each asks for several files. Python's queue of 5 would turn some away."""

    request_queue_size = 512


@contextmanager
def preview(read: Callable[[str], str | None]) -> Iterator[str]:
    """Serve the pages that `read` returns, with example data, for as long as the block runs."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            address = urllib.parse.urlsplit(self.path)
            name = address.path.lstrip("/") or "index.html"
            headers = page_headers(frames="'self'")
            if name == "_frames":
                wanted = urllib.parse.parse_qs(address.query)["show"]
                frames = [show.split("@") for show in wanted]
                body, kind, headers = FRAMES % "".join(
                    FRAME.format(page=html.escape(p), width=int(w))
                    for p, w in frames
                ), "text/html", {}  # fmt: skip
            elif name == "_probe.js":
                body, kind = PROBE, "text/javascript"
            elif name.startswith("api/"):
                reply = sample_reply(name.removeprefix("api/"))
                body, kind = json.dumps(reply) if reply else None, "application/json"
            elif name == f"site/{RECORD}":
                body, kind = json.dumps(sample_reply("site")), "application/json"
            else:
                body, kind = read(_file(name)), TYPES.get(Path(name).suffix)
                if body and name.endswith(".html"):
                    body = re.sub(r"(<head[^>]*>)", r'\1<script src="/_probe.js"></script>', body, count=1)
            content = (body or "").encode()
            self.send_response(200 if body is not None and kind else 404)
            for key, value in (
                headers | {"content-type": f"{kind}; charset=utf-8", "content-length": str(len(content))}
            ).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(content)

    server = Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def _open(address: str, width: int, height: int, picture: Path | None = None, dark: bool = False) -> str:
    """The page's HTML after its scripts have run."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        command = [
            find_browser(), "--headless=new", "--disable-gpu", "--no-first-run", "--disable-extensions",
            "--disable-background-networking", "--disable-sync", "--hide-scrollbars",
            f"--user-data-dir={profile}", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
            "--virtual-time-budget=4000", f"--window-size={width},{height}",
            f"--blink-settings=preferredColorScheme={0 if dark else 1}",
            *([f"--screenshot={picture}"] if picture else []), "--dump-dom", address,
        ]  # fmt: skip
        try:
            done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT)
        except subprocess.TimeoutExpired as error:
            raise NoAnswer(f"the browser did not finish in {TIMEOUT} seconds") from error
    return done.stdout.decode("utf-8", "replace")


def _look(
    url: str, show: list[tuple[str, int]], picture: Path | None = None, dark: bool = False
) -> list[Seen]:
    """A busy computer can leave the browser without an answer or a page unopened, so that is tried once
    more. The second result stands. Any other problem is the page's own and is never tried again."""
    try:
        seen = _look_once(url, show, picture, dark)
        if not any("it did not open" in one.problems for one in seen):
            return seen
    except NoAnswer:
        pass
    return _look_once(url, show, picture, dark)


def _look_once(url: str, show: list[tuple[str, int]], picture: Path | None, dark: bool) -> list[Seen]:
    query = urllib.parse.urlencode([("show", f"{page}@{width}") for page, width in show])
    size = max(width for _, width in show), 900 if picture else 900 * len(show)
    found = re.search(
        r'<pre id="out"[^>]*>(.*?)</pre>', _open(f"{url}/_frames?{query}", *size, picture, dark), re.S
    )
    if not found or not found[1]:
        raise NoAnswer("the browser opened, but gave no answer")
    return [Seen(**one) for one in json.loads(html.unescape(found[1]))]


def open_all(read: Callable[[str], str | None], pages: list[str]) -> list[Seen]:
    """Every page, on every kind of screen."""
    with preview(read) as url:
        return _look(url, [(page, width) for page in pages for width in WIDTHS])


def open_one(read: Callable[[str], str | None], page: str, width: int, picture: Path) -> Seen:
    """One page, with a picture of it. A phone shows the dark colours, so that both sets are looked at."""
    picture.parent.mkdir(parents=True, exist_ok=True)
    with preview(read) as url:
        return _look(url, [(page, width)], picture, dark=width == WIDTHS[1])[0]
