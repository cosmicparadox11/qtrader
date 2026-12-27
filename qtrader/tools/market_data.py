"""One task's prices, ready to be shown to an analyst."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from qtrader.markets import Market
from qtrader.tools.bars import fingerprint
from qtrader.tools.indicators import Bar, compute, swing_levels

LEVEL_INDICATORS = ("sma_50", "sma_200", "high_20d", "low_20d", "high_52w", "low_52w")


@dataclass
class PriceDesk:
    market: Market
    symbol: str
    bars: list[Bar]
    synthetic: bool = False
    indicators: dict[str, float] = field(init=False)
    levels: list[float] = field(init=False)

    def __post_init__(self) -> None:
        self.indicators = compute(self.bars)
        named = {self.indicators[name] for name in LEVEL_INDICATORS if name in self.indicators}
        self.levels = sorted(named | set(swing_levels(self.bars)))

    @property
    def as_of(self) -> datetime:
        return self.bars[-1].closed_at

    @property
    def evidence(self) -> dict[str, Any]:
        source = f"bars:{self.market.code}:{self.symbol}:1d:{len(self.bars)}"
        return {"source": source, "as_of": self.as_of, "hash": fingerprint(self.bars)}

    def _header(self) -> dict[str, Any]:
        header = {
            "symbol": self.symbol,
            "market": self.market.name,
            "currency": self.market.currency,
            "as_of": self.as_of.isoformat(),
        }
        return header | ({"note": "made-up prices, for testing only"} if self.synthetic else {})

    def get_indicators(self) -> dict[str, Any]:
        return self._header() | {"indicators": self.indicators, "levels": self.levels}

    def get_recent_bars(self) -> dict[str, Any]:
        rows = [[b.day.isoformat(), b.open, b.high, b.low, b.close, b.volume] for b in self.bars[-20:]]
        columns = ["date", "open", "high", "low", "close", "volume"]
        return self._header() | {"columns": columns, "bars": rows}
