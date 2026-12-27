"""What one task may see, prepared by code before the agent starts. An agent cannot ask for anything else."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from qtrader.harness.sheets import sheets
from qtrader.markets import Market


def as_text(content: Any) -> str:
    """One fixed way to write a page, so that the same content always has the same hash."""
    return json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def page_hash(content: Any) -> str:
    return hashlib.sha256(as_text(content).encode()).hexdigest()


@dataclass
class Material:
    market: Market
    symbol: str  # "DESK" when the task is about the whole desk
    as_of: datetime
    brief: str
    pages: dict[str, dict[str, Any]]  # tool name to what it returns. The first one must be read
    facts: dict[str, Any]  # what the answer is checked against, and what the report keeps
    evidence: list[dict[str, Any]] = field(default_factory=list)  # empty means: the pages themselves
    helpers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = field(default_factory=dict)
    check: Callable[[dict[str, Any]], list[str]] | None = None  # what code finds wrong with the work itself
    first: tuple[str, ...] = ()  # if set, the first page is served in this order, and in parts if it is long

    def __post_init__(self) -> None:
        # What an agent sees, what is stored and what is checked must be the same text.
        self.pages = {name: json.loads(as_text(page)) for name, page in self.pages.items()}
        self.facts = json.loads(as_text(self.facts))
        if not self.evidence:
            self.evidence = [
                {"source": f"page:{name}", "as_of": self.as_of, "hash": f"sha256:{page_hash(page)}"}
                for name, page in self.pages.items()
            ]

    def parts(self, name: str) -> list[dict[str, Any]]:
        """What the tool returns, call by call. One part for nearly every page."""
        page = self.pages[name]
        return sheets(page, self.first) if self.first and name == self.must_read else [page]

    @property
    def must_read(self) -> str:
        return next(iter(self.pages))
