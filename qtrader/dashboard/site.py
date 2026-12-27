"""The public website: a few files with the desk's record, made here and shown on this computer only.

Nothing in this program uploads it. The person copies the folder to a web host if they want it public.
"""

from __future__ import annotations

import functools
import json
import shutil
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import psycopg

from qtrader.changes.files import SITE, page_reader
from qtrader.community.record import record
from qtrader.dashboard.rules import page_headers

SHARED = ("charts.js", "style.css", "icon.svg")  # the website uses the dashboard's own
RECORD = "record.json"


def build(
    connection: psycopg.Connection, home: Path, config: Path, code: Path, now: datetime
) -> tuple[Path, dict[str, Any]]:
    """Write the whole website into `.data/site/`, from nothing each time."""
    folder, whole = home / ".data" / "site", record(connection, config, now)
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    read = page_reader(code)
    names = [path.name for path in sorted((code / SITE).iterdir())]
    for name, source in [(n, f"{SITE}{n}") for n in names] + [(n, f"web/dashboard/{n}") for n in SHARED]:
        text = read(source)
        if text is None:
            raise FileNotFoundError(f"the website needs {source}")
        (folder / name).write_text(text, encoding="utf-8", newline="\n")
    (folder / RECORD).write_text(json.dumps(whole, indent=1) + "\n", encoding="utf-8", newline="\n")
    return folder, whole


class _Handler(SimpleHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def end_headers(self) -> None:
        for name, value in page_headers().items():
            self.send_header(name, value)
        super().end_headers()


def serve(folder: Path, port: int) -> None:
    handler = functools.partial(_Handler, directory=str(folder))
    with ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
        server.serve_forever()
