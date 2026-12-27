"""Orders in the form Upstox wants, sent to its test environment and nowhere else.

The address of its real order desk is not in this program, and the test token cannot place real orders. The
test environment checks the form of an order. It never fills one and has no account to read.
Formats are from https://upstox.com/developer/api-documentation/v3/place-order, read on 24 December 2026.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal
from typing import Any

from qtrader.feeds.upstox import FeedError

TEST = "https://api-sandbox.upstox.com"
LOCAL = "http://127.0.0.1:"  # a stand-in on this computer, for tests


class Refusal(FeedError):
    """The test environment read the order and said no."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any) -> None:
        return None  # a redirect would carry the order to another address


def order_form(
    key: str, side: str, quantity: int, limit: Decimal, tag: str, trigger: Decimal | None = None
) -> dict[str, Any]:
    """A delivery order for the day. With a trigger it waits at the exchange as a stop."""
    return {
        "instrument_token": key,
        "transaction_type": side.upper(),
        "quantity": quantity,
        "product": "D",
        "validity": "DAY",
        "order_type": "LIMIT" if trigger is None else "SL",
        "price": float(limit),
        "trigger_price": float(trigger or 0),
        "disclosed_quantity": 0,
        "is_amo": False,
        "slice": False,
        "tag": tag,
    }


class TestDesk:
    __test__ = False  # not a test, whatever pytest makes of the name

    def __init__(self, token: str, address: str = TEST):
        if address != TEST and not address.startswith(LOCAL):
            raise ValueError("orders may only go to the broker's test environment")
        self._token, self.address = token, address
        self._open = urllib.request.build_opener(_NoRedirect).open

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._token}",
        }
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(f"{self.address}/v3/order{path}", data, headers, method=method)
        try:
            with self._open(request, timeout=10) as reply:
                found = json.loads(reply.read())
        except urllib.error.HTTPError as error:
            if error.code == 401:
                raise FeedError(
                    "Upstox does not accept UPSTOX_SANDBOX_TOKEN. It lasts 30 days, so make a new one"
                ) from error
            if error.code == 429 or error.code >= 500:
                raise FeedError(f"Upstox's test environment could not answer now ({error.code})") from error
            raise Refusal(f"refused ({error.code}): {_reason(error)}") from error
        except (OSError, ValueError) as error:
            raise FeedError(f"Upstox's test environment did not answer: {error}") from error
        if not isinstance(found, dict) or found.get("status") != "success":
            raise Refusal(f"refused: {str(found)[:200]}")
        return found["data"]

    def place(self, form: dict[str, Any]) -> str:
        return str(self._call("POST", "/place", form)["order_ids"][0])

    def change(self, order_id: str, form: dict[str, Any]) -> str:
        names = ("quantity", "validity", "price", "order_type", "disclosed_quantity", "trigger_price")
        return str(
            self._call("PUT", "/modify", {"order_id": order_id} | {n: form[n] for n in names})["order_id"]
        )

    def cancel(self, order_id: str) -> str:
        return str(
            self._call("DELETE", f"/cancel?{urllib.parse.urlencode({'order_id': order_id})}")["order_id"]
        )


def _reason(error: urllib.error.HTTPError) -> str:
    try:
        return str(json.loads(error.read(5000))["errors"][0]["message"])[:200]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return "no reason given"
