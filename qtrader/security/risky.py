"""What code looks for in a change: secrets, which stop it, and risky lines, which an agent must judge."""

from __future__ import annotations

import difflib
import re
from typing import Any

SECRETS = {
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----": "a private key",
    r"\bsk-ant-[A-Za-z0-9_-]{20,}": "an Anthropic key",
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b": "an AWS key",
    r"\bgh[pousr]_[A-Za-z0-9]{30,}": "a GitHub token",
    r"\beyJ[A-Za-z0-9_-]{15,}\.eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}": "an access token",
    r"""(?i)(?:password|passwd|secret|token|api_?key)["']?\s*[:=]\s*["'][A-Za-z0-9+/_.-]{24,}["']""": (
        "what looks like a password or a token"
    ),
}
RISKY = {  # pattern in Python or SQL: what to ask about it
    r"\b(?:subprocess|os\.system|os\.popen|os\.startfile|pty)\b": "starts another program",
    r"\b(?:eval|exec|compile|__import__)\s*\(": "runs text as code",
    r"\b(?:pickle|marshal|shelve|joblib)\b|\byaml\.(?:unsafe_)?load\(": "loads data that can run code",
    r"\b(?:urllib|requests|httpx|socket|smtplib|ftplib)\b": "talks to another computer",
    r"\bos\.environ\b|\bgetenv\b|\.env\b": "reads or passes on settings and secrets",
    r"\b0\.0\.0\.0\b|\bhost\s*=": "decides who can reach the desk over the network",
    r"\ballowed_hosts\b|\borigins\b|\bset_cookie\b|\bcompare_digest\b|(?i:\bcsrf\b)": "guards the controls",
    r"on_failure|onFailure|\brefusal\b|\bhalted\b": "decides whether an agent or an order is stopped",
    r"qtrader_money|\bGRANT\b|\bSET ROLE\b|\bSECURITY DEFINER\b|\bCREATE ROLE\b": "decides who may do what",
    r"""\bexecute\(\s*f["']""": "builds a database command out of text",
    r"\b(?:rmtree|unlink|os\.remove|DROP TABLE|TRUNCATE)\b": "deletes something",
    r"\bverify\s*=\s*False\b|\bCERT_NONE\b|_create_unverified_context": "turns off a check of who answers",
}


def secrets_in(path: str, text: str) -> list[str]:
    """Where a secret seems to be. The secret itself is never repeated."""
    return [
        f"{path} line {number} holds {what}"
        for number, line in enumerate(text.splitlines(), start=1)
        for pattern, what in SECRETS.items()
        if re.search(pattern, line)
    ]


def risky_lines(changed: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Every risky line that a change adds or takes away, by file and kind. The points are numbered, so that
    none can be passed over."""
    found: dict[tuple[str, str], list[str]] = {}
    for path, row in changed.items():
        if not path.endswith((".py", ".sql", ".yaml", ".toml")) or path.startswith("tests/"):
            continue
        lines = difflib.ndiff((row["before"] or "").splitlines(), (row["after"] or "").splitlines())
        for line in lines:
            if line[:2] not in ("+ ", "- "):
                continue
            for pattern, what in RISKY.items():
                if re.search(pattern, line[2:]):
                    found.setdefault((path, what), []).append(f"{line[0]} {line[2:].strip()[:200]}")
    return [
        {"point": n, "file": path, "it": what, "lines": lines}
        for n, ((path, what), lines) in enumerate(found.items(), start=1)
    ]
