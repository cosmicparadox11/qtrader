"""What code checks in a change before a reviewer sees it. Nothing here runs a changed Python or SQL file."""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from qtrader.changes import browser
from qtrader.changes.files import DASHBOARD, MOST_DIFF, SITE
from qtrader.security.risky import secrets_in

# The browser already blocks most of this (see dashboard/rules.py). Naming it here tells the engineer why.
FORBIDDEN = {
    r"(?i)\b(?:https?|wss?|ftp):(?!//www\.w3\.org/)": "names an address outside this dashboard",
    r"""(?i)["'(=]\s*//[a-z0-9]""": "names an address outside this dashboard",
    r"\b(?:innerHTML|outerHTML|insertAdjacentHTML|document\.write\w*|srcdoc)\b": "puts text in as HTML",
    r"\b(?:eval|Function|importScripts|Worker|sendBeacon|WebSocket|EventSource)\s*\(": "is not allowed",
    r"\bwindow\.open\b|\blocation\s*=|\blocation\.(?:href|assign|replace)\b": "leaves the page",
    r"\bdocument\.cookie\b|\b(?:local|session)Storage\b|\bindexedDB\b": "stores something in the browser",
}
FORBIDDEN_HTML = {
    r"(?i)<(?:iframe|object|embed|form|base|frame)\b": "is not allowed on a page",
    r"(?i)<meta[^>]+http-equiv": "is not allowed on a page",
    r"(?i)<script(?![^>]*\bsrc=)": "is a script inside the page. Put it in its own .js file",
    r"(?i)<[^>]+\son\w+\s*=": "is a script inside the page. Put it in its own .js file",
    r"(?i)<[^>]+\sstyle\s*=|<style\b": "is a style inside the page. Put it in style.css",
}


def _find(path: str, text: str, rules: dict[str, str]) -> list[str]:
    found = []
    for pattern, why in rules.items():
        if hit := re.search(pattern, text):
            line = text.count("\n", 0, hit.start()) + 1
            found.append(f"{path} line {line}: {hit[0].strip()!r} {why}")
    return found


def check_file(path: str, text: str) -> list[str]:
    kind = Path(path).suffix
    if path.startswith("web/"):
        rules = FORBIDDEN | (FORBIDDEN_HTML if kind in (".html", ".svg") else {})
        return _find(path, text, rules)
    try:
        if kind == ".py":
            ast.parse(text)
        elif kind == ".yaml":
            yaml.safe_load(text)
    except SyntaxError as error:
        return [f"{path} line {error.lineno}: {error.msg}"]
    except yaml.YAMLError as error:
        return [f"{path} is not valid YAML: {str(error).splitlines()[0]}"]
    return []


def pages(names: list[str]) -> list[str]:
    """The dashboard's pages by name, and the website's as site/name."""
    html = [n for n in names if n.endswith(".html")]
    return [n.removeprefix(DASHBOARD) for n in html if n.startswith(DASHBOARD)] + [
        n.removeprefix("web/") for n in html if n.startswith(SITE)
    ]


def check(
    changed: dict[str, dict[str, Any]], names: list[str], read: Callable[[str], str | None], diff: str
) -> tuple[list[str], list[browser.Seen]]:
    """What is wrong with a working copy, and what each page shows if one changed."""
    problems = [p for path, row in changed.items() if row["after"] for p in check_file(path, row["after"])]
    problems += [p for path, row in changed.items() for p in secrets_in(path, row["after"] or "")]
    if len(diff) > MOST_DIFF:
        problems.append(f"the change is too large to review: {len(diff):,} of {MOST_DIFF:,} characters")
    seen: list[browser.Seen] = []
    if not problems and any(path.startswith((DASHBOARD, SITE)) for path in changed):
        seen = browser.open_all(read, pages(names))
        problems = [f"{s.page} at {s.width} wide: {p}" for s in seen for p in s.problems]
    return problems, seen
