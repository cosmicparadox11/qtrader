"""Signs what was approved. An order that differs from its signature in any way is refused."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

ACCOUNT = "paper"
TICKET_TERMS = (
    "id", "market", "symbol", "quantity", "entry", "stop", "target", "sessions",
    "reference_price", "approved_by", "expires_at",
)  # fmt: skip
ORDER_TERMS = (
    "ticket_id", "client_id", "market", "symbol", "side", "purpose", "quantity",
    "limit_price", "send_after", "expires_at",
)  # fmt: skip


def _plain(value: Any) -> Any:
    """The same text for the same value, however the database happens to write it."""
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    return value


class Signer:
    """Holds the desk's approval key, a file only this computer has. No agent has a tool that can reach it."""

    def __init__(self, root: Path):
        self.path = root / ".data" / "approval.key"

    def _key(self) -> bytes:
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            draft = self.path.with_name(f"approval.{os.getpid()}.tmp")
            draft.write_bytes(secrets.token_bytes(32))
            try:
                os.link(draft, self.path)  # fails if another program has just made the key, so only one wins
            except FileExistsError:
                pass
            finally:
                draft.unlink()
            return self.path.read_bytes()

    def _sign(self, terms: tuple[str, ...], row: dict[str, Any]) -> str:
        content = {"account": ACCOUNT} | {name: _plain(row[name]) for name in terms}
        return hmac.new(self._key(), json.dumps(content, sort_keys=True).encode(), hashlib.sha256).hexdigest()

    def ticket(self, row: dict[str, Any]) -> str:
        return self._sign(TICKET_TERMS, row)

    def order(self, row: dict[str, Any]) -> str:
        return self._sign(ORDER_TERMS, row)

    def ticket_is_genuine(self, row: dict[str, Any]) -> bool:
        return hmac.compare_digest(self.ticket(row), row["signature"] or "")

    def order_is_genuine(self, row: dict[str, Any]) -> bool:
        return hmac.compare_digest(self.order(row), row["token"])
