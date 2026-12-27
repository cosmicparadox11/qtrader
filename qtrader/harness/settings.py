"""Loads agent files and their limits, and refuses to start if the two disagree."""

from __future__ import annotations

import hashlib
import re
from datetime import date, time
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from qtrader.markets import Market, load_market
from qtrader.paths import AGENTS, CONFIG
from qtrader.reading import parsed, read_yaml

RunOn = Literal["plan", "local", "api"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Limits(_Strict):
    hands_to: str
    tools: list[str] = Field(min_length=1)
    max_turns: int = Field(gt=0)
    max_tool_calls: int = Field(gt=0)
    timeout_seconds: float = Field(gt=0)
    budget_usd: Decimal = Field(gt=0)


class Permissions(_Strict):
    daily_runs: dict[RunOn, int]
    daily_budget_usd: Decimal = Field(gt=0)
    max_repairs: int = Field(ge=0, le=5)
    roles: dict[str, Limits]


class Settings(_Strict):
    home_market: str
    goal: str
    cycles: list[time]
    ideas_per_cycle: int = Field(gt=0)
    news_max_age_hours: float = Field(gt=0)
    financials_max_age_days: float = Field(gt=0)
    backtest_slippage_pct: Decimal = Field(ge=0)
    currency_conversion_pct: Decimal = Field(ge=0, lt=100)


class Community(_Strict):
    address: str = Field(pattern=r"^https?://")
    markets: dict[str, str]
    book: Decimal = Field(gt=0)
    currency: str
    check_every_minutes: float = Field(gt=0)
    days_between_strategy_posts: int = Field(gt=0)
    least_trades: int = Field(gt=0)
    least_true_prices_pct: Decimal = Field(gt=0, le=100)
    copy_within_hours: int = Field(gt=0)
    copied_pct: Decimal = Field(gt=0, le=100)


class Practice(_Strict):
    trading_days: int = Field(ge=20)
    least_minutes_pct: Decimal = Field(gt=0, le=100)
    least_fills: int = Field(gt=0)
    least_true_fills_pct: Decimal = Field(gt=0, le=100)
    price_tolerance_pct: Decimal = Field(ge=0, le=1)
    most_of_volume_pct: Decimal = Field(gt=0, le=100)


class Research(_Strict):
    market: str
    stock_list: str = Field(pattern="^https?://")
    least_daily_value: Decimal = Field(gt=0)
    shortlist: int = Field(ge=1, le=20)
    per_sector: int = Field(ge=1)
    options: int = Field(ge=1, le=8)


class SimulatedModel(_Strict):
    question: str
    variant: dict[str, Any]
    trades: bool
    refit_sessions: int | None = Field(None, ge=5)  # its own, where it differs from the others


class Wider(_Strict):
    companies: int = Field(ge=21)
    sector_list: str = Field(pattern="^https?://")
    ask_every: int = Field(ge=1)
    learn_every: int = Field(ge=5)
    learn_from_every: int = Field(ge=2, multiple_of=2)
    kept_fresh: int = Field(ge=1)
    others_each_time: int = Field(ge=0)
    candidates: int = Field(ge=1)
    seconds_between_requests: Decimal = Field(ge=0)


class Simulation(_Strict):
    amount: Decimal = Field(gt=0)
    least_amount: Decimal = Field(gt=0)
    replay_sessions: int = Field(ge=60, le=1500)
    positions: int = Field(ge=1, le=20)
    per_sector: int = Field(ge=1)
    stop_ranges: Decimal = Field(gt=0)
    sessions: int = Field(ge=1)
    most_gap_pct: Decimal = Field(gt=0, le=20)
    calm_pct: Decimal | None = Field(gt=0, le=20)
    history_from: date | None
    refit_sessions: int = Field(ge=5)
    luck_runs: int = Field(ge=20, le=1000)
    fund: str
    candidates: int = Field(ge=1, le=20)
    models: dict[str, SimulatedModel]
    wider: Wider | None = None  # an account that joins only when the person says so


class ForwardTest(_Strict):
    weeks: int = Field(ge=8)
    closed_trades: int = Field(ge=50)
    fund: str
    least_in_each_group: int = Field(ge=10)


class MacroFact(_Strict):
    name: str
    value: Decimal
    previous: Decimal
    since: date
    good_until: date
    source: str = Field(pattern=r"^https://")
    read_on: date


class MacroEvent(_Strict):
    day: date
    what: str
    source: str = Field(pattern=r"^https://")


class MacroSeries(_Strict):
    name: str
    most_days: int = Field(gt=0)


class MacroFacts(_Strict):
    facts: list[MacroFact]
    events: list[MacroEvent]
    events_known_until: date
    series: dict[str, MacroSeries]


class ModelChoice(_Strict):
    model: str
    effort: Literal["low", "medium", "high", "xhigh", "max"]


class LocalModel(_Strict):
    url: str = Field(pattern=r"^https?://")
    model: str
    thinking: bool
    timeout_seconds: float = Field(gt=0)


class ApiModel(ModelChoice):
    roles: dict[str, ModelChoice]

    def for_role(self, role: str) -> ModelChoice:
        return self.roles.get(role, self)


class Models(_Strict):
    run_on: RunOn
    local: LocalModel
    api: ApiModel


class Agent(_Strict):
    role: str
    description: str
    system_prompt: str
    limits: Limits

    @property
    def system_sha256(self) -> str:
        return hashlib.sha256(self.system_prompt.encode()).hexdigest()


def _read(path: Path) -> dict:
    return read_yaml(path)


def load_settings(config: Path = CONFIG) -> Settings:
    return Settings.model_validate(_read(config / "desk.yaml"))


def load_community(config: Path = CONFIG) -> Community:
    return Community.model_validate(_read(config / "community.yaml"))


def load_practice(config: Path = CONFIG) -> Practice:
    return Practice.model_validate(_read(config / "practice.yaml"))


def load_research(config: Path = CONFIG) -> Research:
    return Research.model_validate(_read(config / "research.yaml"))


def load_simulation(config: Path = CONFIG) -> Simulation:
    return Simulation.model_validate(_read(config / "simulation.yaml"))


def load_forward_test(config: Path = CONFIG) -> ForwardTest:
    return ForwardTest.model_validate(_read(config / "forward_test.yaml"))


def load_macro(config: Path = CONFIG) -> MacroFacts:
    return MacroFacts.model_validate(_read(config / "macro.yaml"))


def load_watchlist(config: Path = CONFIG) -> dict[str, list[str]]:
    return {market: [str(s) for s in symbols] for market, symbols in _read(config / "watchlist.yaml").items()}


def add_to_watchlist(market: str, symbol: str, config: Path = CONFIG) -> None:
    """Add a stock to its market's line, and leave the rest of the file as the person wrote it."""
    path, listed = config / "watchlist.yaml", load_watchlist(config)
    if symbol in listed[market]:
        return
    text, found = re.subn(
        rf"^{market}: \[.*\]$",
        f"{market}: [{', '.join([*listed[market], symbol])}]",
        path.read_text(encoding="utf-8"),
        flags=re.MULTILINE,
    )
    if found != 1:
        raise ValueError(f"add {symbol} to {path.name} by hand. Its {market} line is not in the usual form")
    path.write_text(text, encoding="utf-8", newline="\n")


def home_market(config: Path = CONFIG) -> Market:
    return load_market(load_settings(config).home_market)


def load_permissions(config: Path = CONFIG) -> Permissions:
    return Permissions.model_validate(_read(config / "permissions.yaml"))


def load_models(config: Path = CONFIG) -> Models:
    return Models.model_validate(_read(config / "models.yaml"))


def load_agent(role: str, agents: Path = AGENTS, config: Path = CONFIG) -> Agent:
    permissions = load_permissions(config)
    if role not in permissions.roles:
        raise ValueError(f"{role} has no entry in permissions.yaml")
    limits = permissions.roles[role]

    _, header, body = (agents / f"{role}.md").read_text(encoding="utf-8").split("---\n", 2)
    front = parsed(header)
    if front.get("name") != role:
        raise ValueError(f"{role}.md is named {front.get('name')}")
    listed = {tool.strip() for tool in str(front.get("tools", "")).split(",") if tool.strip()}
    if listed != set(limits.tools):
        raise ValueError(f"{role}.md and permissions.yaml list different tools")
    if front.get("maxTurns") != limits.max_turns:
        raise ValueError(f"{role}.md and permissions.yaml have different turn limits")
    return Agent(role=role, description=front["description"], system_prompt=body.strip(), limits=limits)
