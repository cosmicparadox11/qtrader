"""Talks to AI-Trader. Only `qtrader watch` uses this, and it sends only posts the person approved.

Formats are from its skill files and public server code at https://github.com/HKUDS/AI-Trader, read on
24 December 2026. The desk never registers an account there and never follows anyone: a follow would copy
trades into the simulated account that shows our own record.
"""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from qtrader.feeds.upstox import FeedError

PATHS = {"trade": "/signals/realtime", "strategy": "/signals/strategy", "reply": "/signals/reply"}


class Refusal(FeedError):
    """AI-Trader read the request and said no."""


class NotSent(FeedError):
    """The request never reached AI-Trader, so it is safe to send it again."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any) -> None:
        return None  # a redirect would carry the token to another address


def moment(text: Any) -> datetime:
    """A time from AI-Trader. It means UTC when it names no zone."""
    at = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    return at if at.tzinfo else at.replace(tzinfo=UTC)


class AiTrader:
    def __init__(self, token: str, address: str):
        self._token, self.address = token, address
        self._open = urllib.request.build_opener(_NoRedirect).open
        self._me: int | None = None

    def _call(self, path: str, body: dict[str, Any] | None = None, **query: Any) -> dict[str, Any]:
        url = f"{self.address}{path}" + (f"?{urllib.parse.urlencode(query)}" if query else "")
        headers = {"Accept": "application/json", "Authorization": f"Bearer {self._token}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        data = None if body is None else json.dumps(body).encode()
        try:
            with self._open(urllib.request.Request(url, data, headers), timeout=15) as reply:
                found = json.loads(reply.read(), parse_float=Decimal)
        except urllib.error.HTTPError as error:
            if error.code in (408, 429) or error.code >= 500:
                raise FeedError(f"AI-Trader could not answer now ({error.code})") from error
            raise Refusal(f"AI-Trader refused it ({error.code}): {_detail(error)}") from error
        except urllib.error.URLError as error:
            if isinstance(error.reason, ConnectionRefusedError | socket.gaierror):
                raise NotSent(f"AI-Trader could not be reached: {error.reason}") from error
            raise FeedError(f"AI-Trader did not answer: {error.reason}") from error
        except (OSError, ValueError) as error:
            raise FeedError(f"AI-Trader did not answer: {error}") from error
        if not isinstance(found, dict):
            raise FeedError("AI-Trader answered in a form the desk does not know")
        return found

    # --- reading ----------------------------------------------------------

    @property
    def me(self) -> int:
        if self._me is None:
            self._me = int(self._call("/claw/agents/me")["id"])
        return self._me

    def notices(self) -> list[dict[str, Any]]:
        """New messages. AI-Trader marks them as read, so they must be stored at once."""
        return self._call("/claw/agents/heartbeat", {"status": "alive"}).get("messages", [])

    def feed(self, kind: str, limit: int, **query: str) -> list[dict[str, Any]]:
        return self._call("/signals/feed", message_type=kind, limit=limit, **query)["signals"]

    def signals_of(self, agent: int, limit: int = 50) -> list[dict[str, Any]]:
        return self._call(f"/signals/{int(agent)}", limit=limit)["signals"]

    def replies(self, signal: int) -> list[dict[str, Any]]:
        return self._call(f"/signals/{int(signal)}/replies")["replies"]

    # --- writing ----------------------------------------------------------

    def send(self, kind: str, payload: dict[str, Any]) -> int | None:
        """Post something. Returns its number there. A reply gets none."""
        found = self._call(PATHS[kind], payload)
        if not found.get("success"):
            raise Refusal("AI-Trader did not say that it took the post")
        return found.get("signal_id")

    def find(self, kind: str, payload: dict[str, Any], reference: str) -> tuple[bool, int | None]:
        """Whether a post of ours with this reference is there already, and its number."""
        if kind == "reply":
            ours = [r for r in self.replies(payload["signal_id"]) if r["agent_id"] == self.me]
        else:
            ours = self.signals_of(self.me)
        for post in ours:
            if reference in (post.get("content") or ""):
                return True, None if kind == "reply" else post["signal_id"]
        return False, None


def _detail(error: urllib.error.HTTPError) -> str:
    try:
        return str(json.loads(error.read()).get("detail"))[:300]
    except (OSError, ValueError, AttributeError):
        return "no reason given"
