"""What a foreign currency is worth in the desk's own. The watch fetches the rates, see feeds/macro.py.

Buying abroad needs a recent rate. Valuing and selling use the latest one known, because an old exchange rate
must never hold up a stop.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path

import psycopg

from qtrader.harness.settings import load_macro
from qtrader.markets import Market
from qtrader.tools.bars import DataProblem


def recent(
    connection: psycopg.Connection, currency: str, home: Market, now: datetime, config: Path
) -> Decimal:
    """The rate to plan and buy with. Raises DataProblem if it is missing or too old."""
    if currency == home.currency:
        return Decimal(1)
    series = f"{currency}_{home.currency}".lower()
    known, today = load_macro(config).series, now.astimezone(home.tz).date()
    if series not in known:
        raise DataProblem(f"config/macro.yaml has no exchange rate from {currency} to {home.currency}")
    row = connection.execute(
        "SELECT day, value FROM market.macro WHERE series = %s AND day <= %s ORDER BY day DESC LIMIT 1",
        (series, today),
    ).fetchone()
    if row is None:
        raise DataProblem(f"there is no exchange rate from {currency} to {home.currency} yet")
    if (today - row["day"]).days > known[series].most_days:
        raise DataProblem(f"the exchange rate from {currency} to {home.currency} is from {row['day']}")
    return row["value"]
