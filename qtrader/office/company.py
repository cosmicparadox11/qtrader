"""The company's chart and what each rank may see. Both come from config/company.yaml, which only you edit."""

from __future__ import annotations

from functools import cached_property
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from qtrader.harness.settings import load_permissions
from qtrader.paths import CONFIG
from qtrader.reading import read_yaml

YOU = "you"
EVERYONE = "everyone"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Employee(_Strict):
    boss: str
    department: str
    title: str


class Company(_Strict):
    collect_every_minutes: int = Field(gt=0)
    pass_days: int = Field(gt=0, le=90)
    signed_in_hours: int = Field(gt=0, le=168)
    audit_after_days: int = Field(gt=0)
    departments: dict[str, str]
    staff: dict[str, Employee]
    pages: dict[str, list[str]]
    parts: dict[str, list[str]]
    only: dict[str, list[str]]

    @model_validator(mode="after")
    def _sound(self) -> Company:
        for role, employee in self.staff.items():
            if employee.department not in self.departments:
                raise ValueError(f"{role} is in {employee.department}, which is no department")
            seen, at = {role}, employee.boss
            while at != YOU:
                if at not in self.staff or at in seen:
                    raise ValueError(f"{role} does not report to you through anybody: {at}")
                seen.add(at)
                at = self.staff[at].boss
        if [r for r, e in self.staff.items() if e.boss == YOU] != ["ceo"]:
            raise ValueError("the CEO, and nobody else, reports to you")
        for place, who in (self.pages | self.parts | self.only).items():
            for name in who:
                if name != EVERYONE and name.removesuffix("/*") not in self.staff:
                    raise ValueError(f"{place} names {name}, who does not work here")
        for part in (*self.parts, *self.only):
            if part.split(".")[0] not in self.pages:
                raise ValueError(f"{part} is not on a page")
        return self

    # --- the chart --------------------------------------------------------

    def reports(self, role: str) -> list[str]:
        """Who reports to them directly."""
        return [r for r, e in self.staff.items() if e.boss == role]

    @cached_property
    def _below(self) -> dict[str, frozenset[str]]:
        def under(role: str) -> frozenset[str]:
            direct = self.reports(role)
            return frozenset(direct).union(*(under(r) for r in direct))

        return {role: under(role) for role in (YOU, *self.staff)}

    def below(self, role: str) -> frozenset[str]:
        """Everyone under them, however far down. Empty for a name that is not known."""
        return self._below.get(role, frozenset())

    def rank(self, role: str) -> int:
        if role == YOU:
            return 1
        if self.staff[role].boss == YOU:
            return 2
        if self.staff[role].boss == "ceo":
            return 3
        return 4 if self.reports(role) else 5

    def from_the_bottom(self) -> list[str]:
        """Everyone, each after all who report to them."""
        order: list[str] = []

        def visit(role: str) -> None:
            for one in self.reports(role):
                visit(one)
            order.append(role)

        visit("ceo")
        return order

    # --- what they may see ------------------------------------------------

    def _named(self, role: str, who: list[str]) -> bool:
        return any(
            name in (EVERYONE, role) or (name.endswith("/*") and self._within(role, name[:-2]))
            for name in who
        )

    def _within(self, role: str, top: str) -> bool:
        return role == top or role in self.below(top)

    def _reaches(self, role: str, who: list[str]) -> bool:
        """They are named, or somebody below them is."""
        return any(self._named(one, who) for one in (role, *self.below(role)))

    def may_open(self, role: str, page: str) -> bool:
        if page not in self.pages:
            return False
        if role == YOU:
            return True
        return role in self.staff and self._reaches(role, self.pages[page])

    def may_see(self, role: str, part: str) -> bool:
        """A part that has no rule of its own follows its page."""
        page = part.split(".")[0]
        if not self.may_open(role, page):
            return False
        if role == YOU:
            return True
        if part in self.only:
            return self._named(role, self.only[part])
        return part not in self.parts or self._reaches(role, self.parts[part])

    def may_read(self, role: str, other: str) -> bool:
        """Whether they may read somebody's reports: their own and those of everyone below."""
        return other in self.staff and (role == YOU or other == role or other in self.below(role))

    def trimmed(self, role: str, page: str, data: dict[str, Any]) -> dict[str, Any]:
        """A page's data without the parts they may not see. The names stay, so that the page can say so."""
        return {name: v if self.may_see(role, f"{page}.{name}") else None for name, v in data.items()}


def load_company(config: Path = CONFIG) -> Company:
    company = Company.model_validate(read_yaml(config / "company.yaml"))
    hired = set(load_permissions(config).roles)
    if hired != set(company.staff):
        wrong = ", ".join(sorted(hired ^ set(company.staff)))
        raise ValueError(f"company.yaml and permissions.yaml name different agents: {wrong}")
    return company
