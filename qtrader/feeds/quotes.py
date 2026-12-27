"""One live price, whichever feed it came from."""

from __future__ import annotations

from dataclasses import astuple, dataclass
from datetime import datetime
from decimal import Decimal

import psycopg


@dataclass(frozen=True)
class Quote:
    bid: Decimal
    ask: Decimal
    last: Decimal
    previous_close: Decimal
    band_low: Decimal | None  # today's price limits. None where the exchange sets none
    band_high: Decimal | None
    at: datetime
    source: str


def store_quote(connection: psycopg.Connection, instrument_id: int, quote: Quote) -> None:
    """Keep the latest price only. An older one never replaces a newer one."""
    connection.execute(
        "INSERT INTO market.quotes AS q (instrument_id, bid, ask, last, previous_close, band_low, band_high, "
        "at, source) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (instrument_id) DO UPDATE SET "
        "bid = excluded.bid, ask = excluded.ask, last = excluded.last, "
        "previous_close = excluded.previous_close, band_low = excluded.band_low, "
        "band_high = excluded.band_high, at = excluded.at, source = excluded.source WHERE q.at < excluded.at",
        (instrument_id, *astuple(quote)),
    )
