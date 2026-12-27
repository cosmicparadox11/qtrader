"""The desk's limits and the mandate, as the person set them."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from qtrader.paths import CONFIG
from qtrader.reading import read_yaml

Percent = Decimal


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RiskLimits(_Strict):
    starting_cash: Decimal = Field(gt=0)
    loss_at_stop_pct: Percent = Field(gt=0, le=100)
    gain_per_loss: Decimal = Field(gt=0)
    position_pct: Percent = Field(gt=0, le=100)
    exposure_pct: Percent = Field(gt=0, le=100)
    sector_pct: Percent = Field(gt=0, le=100)
    daily_loss_halt_pct: Percent = Field(gt=0, le=100)
    drawdown_halt_pct: Percent = Field(gt=0, le=100)
    limit_distance_pct: Percent = Field(gt=0, le=100)
    share_of_daily_value_pct: Percent = Field(gt=0, le=100)
    orders_per_day: int = Field(gt=0)
    max_sessions: int = Field(gt=0)
    quote_age_seconds: int = Field(gt=0)
    approval_minutes: int = Field(gt=0)
    approval_move_pct: Percent = Field(gt=0, le=100)
    paper_slippage_pct: Percent = Field(ge=0, le=100)


class Mandate(_Strict):
    mode: Literal["paper"]  # there is no other mode to choose: no code here can reach a real broker
    ask_me_first: bool
    markets: list[str]
    symbols: Literal["any"] | list[str]
    max_order_value: Decimal = Field(gt=0)
    max_capital: Decimal = Field(gt=0)
    max_trades_per_day: int = Field(ge=0)
    valid_until: date

    def outside(
        self, market: str, symbol: str, value: Decimal, invested: Decimal, trades_today: int, today: date
    ) -> list[str]:
        """Why this trade needs the person's own yes. Empty when the desk may go ahead."""
        reasons = []
        if self.ask_me_first:
            reasons.append("you asked to approve every trade")
        if today > self.valid_until:
            reasons.append(f"the mandate ended on {self.valid_until:%d %B %Y}")
        if market not in self.markets:
            reasons.append(f"{market} is not in the mandate")
        if self.symbols != "any" and symbol not in self.symbols:
            reasons.append(f"{symbol} is not in the mandate")
        if value > self.max_order_value:
            reasons.append(f"the order is worth {value:,.2f}, above {self.max_order_value:,.2f}")
        if invested + value > self.max_capital:
            reasons.append(f"it would bring the money invested above {self.max_capital:,.2f}")
        if trades_today >= self.max_trades_per_day:
            reasons.append(f"today's {self.max_trades_per_day} trades are used up")
        return reasons


def _read(path: Path) -> dict:
    return read_yaml(path)


def load_limits(config: Path = CONFIG) -> RiskLimits:
    return RiskLimits.model_validate(_read(config / "risk.yaml"))


def load_mandate(config: Path = CONFIG) -> Mandate:
    return Mandate.model_validate(_read(config / "mandate.yaml"))
