"""What each agent hands over. The agent writes the `view`. Code writes everything else.

`problems` checks the view against the facts that code supplied, so an invented figure is caught.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from decimal import Decimal
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from qtrader.risk.engine import RiskInput, assess

NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
DECIMAL_NUMBER = re.compile(r"\d[\d,]*\.\d+")


def _numbers(value: Any) -> Iterator[float]:
    if isinstance(value, dict):
        for item in value.values():
            yield from _numbers(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _numbers(item)
    elif isinstance(value, bool) or value is None:
        return
    elif isinstance(value, int | float | Decimal):
        yield float(value)
    elif isinstance(value, str):
        yield from (float(n.replace(",", "")) for n in NUMBER.findall(value))


def invented(text: str, *sources: Any) -> list[str]:
    """Figures with a decimal point that appear in none of the sources."""
    known = {round(abs(n), 2) for source in sources for n in _numbers(source)}
    quoted = dict.fromkeys(DECIMAL_NUMBER.findall(text))
    return [
        f"the text quotes {n}, which the tool did not return"
        for n in quoted
        if round(float(n.replace(",", "")), 2) not in known
    ]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _View(_Strict):
    status: Literal["ready", "needs_decision"] = Field(
        description="needs_decision only if a person has to choose before anyone can go on"
    )


class _Closing(_Strict):
    confidence: float = Field(description="From 0 to 1")
    open_questions: list[str]


class _Report(_Strict):
    role: str
    task_id: str
    market: str
    symbol: str
    currency: str
    as_of: AwareDatetime

    def problems(self) -> list[str]:
        found, view = [], self.view
        if not 0 <= view.confidence <= 1:
            found.append(f"confidence {view.confidence} is not between 0 and 1")
        # The decisions that let an idea go on, and the one to give if a person has to choose first.
        instead = {"go": "stop", "again": "stop", "propose": "pass", "approve": "veto", "shrink": "veto",
                   "accept": "reject"}  # fmt: skip
        decision = getattr(view, "decision", None)
        if view.status == "needs_decision" and decision in instead:
            found.append(
                f"{decision} lets the idea go on, but needs_decision stops it for a person. "
                f"If a person has to choose first, the decision is {instead[decision]}. "
                "If not, the status is ready"
            )
        return found


class _FactsReport(_Report):
    facts: dict[str, Any]


# --- technicals -----------------------------------------------------------


class Reading(_Strict):
    name: str = Field(description="An indicator name exactly as the tool gave it")
    value: float = Field(description="Its value exactly as the tool gave it")
    meaning: str = Field(description="What it says about the price, in one short sentence")


class TechnicalsView(_Strict):
    status: Literal["ready", "needs_decision"]
    trend: Literal["up", "down", "sideways"]
    summary: str = Field(description="Two to four sentences. Quote no figure that is not in readings.")
    readings: list[Reading] = Field(description="At least 3 indicators that support or weaken the view")
    support: list[float] = Field(description="Levels below the close, chosen from the tool's levels")
    resistance: list[float] = Field(description="Levels above the close, chosen from the tool's levels")
    invalidation: str = Field(description="What would prove this view wrong")
    confidence: float = Field(description="From 0 to 1")
    open_questions: list[str]


class TechnicalsReport(_Report):
    role: Literal["technicals"] = "technicals"
    indicators: dict[str, float]
    levels: list[float]
    view: TechnicalsView

    @field_validator("indicators")
    @classmethod
    def _has_close(cls, value: dict[str, float]) -> dict[str, float]:
        if "close" not in value:
            raise ValueError("the closing price is missing")
        return value

    def problems(self) -> list[str]:
        found, view, close = super().problems(), self.view, self.indicators["close"]
        if len({r.name for r in view.readings}) < 3:
            found.append("cite at least 3 different indicators in readings")
        for reading in view.readings:
            actual = self.indicators.get(reading.name)
            if actual is None:
                found.append(f"{reading.name} is not an indicator the tool returned")
            elif round(reading.value, 2) != round(actual, 2):
                found.append(f"{reading.name} is {actual}, not {reading.value}")
        for side, levels in (("support", view.support), ("resistance", view.resistance)):
            for level in levels:
                if round(level, 2) not in self.levels:
                    found.append(f"{side} level {level} is not one of the tool's levels")
                elif (level >= close) if side == "support" else (level <= close):
                    found.append(f"{side} level {level} is on the wrong side of the close, {close}")
        return found + invented(f"{view.summary} {view.invalidation}", self.indicators, self.levels)


# --- fundamentals and news ------------------------------------------------


class Figure(_Strict):
    name: str = Field(description="The figure's name exactly as the tool gave it")
    period: str = Field(description="Its period exactly as the tool gave it")
    value: str = Field(description="Its value exactly as the tool gave it")
    meaning: str = Field(description="What it says about the company, in one short sentence")


class FundamentalsView(_View, _Closing):
    stance: Literal["positive", "neutral", "negative"]
    summary: str = Field(description="Two to four sentences. Quote only figures the tool gave.")
    figures: list[Figure] = Field(description="At least 3 figures that support or weaken the view")
    red_flags: list[str] = Field(description="Anything that should worry a buyer. Empty if nothing does")


class FundamentalsReport(_FactsReport):
    role: Literal["fundamentals"] = "fundamentals"
    view: FundamentalsView

    def problems(self) -> list[str]:
        found, view = super().problems(), self.view
        given = {(f["name"], f["period"]): f["value"] for f in self.facts["figures"]}
        if len({(f.name, f.period) for f in view.figures}) < 3:
            found.append("cite at least 3 different figures")
        for figure in view.figures:
            actual = given.get((figure.name, figure.period))
            if actual is None:
                found.append(f"there is no figure named {figure.name} for {figure.period}")
            elif list(_numbers(figure.value)) != list(_numbers(actual)):
                found.append(f"{figure.name} for {figure.period} is {actual}, not {figure.value}")
        return found + invented(" ".join([view.summary, *view.red_flags]), self.facts)


class NewsItem(_Strict):
    id: int = Field(description="The item's id from the tool")
    effect: Literal["positive", "neutral", "negative"]
    why: str = Field(description="One short sentence")


class NewsView(_View, _Closing):
    stance: Literal["positive", "neutral", "negative"]
    summary: str = Field(description="Two to four sentences, only from the items")
    items: list[NewsItem] = Field(description="The items that matter for the price")
    red_flags: list[str] = Field(description="Anything that should worry a buyer. Empty if nothing does")


class NewsReport(_FactsReport):
    role: Literal["news"] = "news"
    view: NewsView

    def problems(self) -> list[str]:
        found, view = super().problems(), self.view
        given = {item["id"] for item in self.facts["items"]}
        found += [f"there is no item {i.id}" for i in view.items if i.id not in given]
        if view.stance != "neutral" and not view.items:
            found.append(f"a {view.stance} stance needs at least one item")
        return found + invented(" ".join([view.summary, *view.red_flags]), self.facts)


# --- quant, macro and the debate -------------------------------------------


class TestCited(_Strict):
    test: str = Field(description="The test's name exactly as the tool gave it")
    meaning: str = Field(description="What it says about buying now, in one short sentence")


class QuantView(_View, _Closing):
    stance: Literal["positive", "neutral", "negative"] = Field(
        description="positive needs a test with the verdict worked that says buys_now"
    )
    summary: str = Field(description="Two to four sentences. Quote only figures the tool gave.")
    tests: list[TestCited] = Field(description="At least 2 tests that matter for the view")


class QuantReport(_FactsReport):
    role: Literal["quant"] = "quant"
    view: QuantView

    def problems(self) -> list[str]:
        found, view = super().problems(), self.view
        given = {t["test"]: t for t in self.facts["tests"]}
        cited = {t.test for t in view.tests}
        found += [f"there is no test named {name}" for name in sorted(cited - given.keys())]
        if len(cited) < 2:
            found.append("cite at least 2 different tests")
        speaks = [n for n in cited & given.keys() if given[n]["verdict"] == "worked" and given[n]["buys_now"]]
        if view.stance == "positive" and not speaks:
            found.append("no test you cite both worked and buys now, so the stance cannot be positive")
        return found + invented(view.summary, self.facts)


class MacroReading(_Strict):
    name: str = Field(description="The item's name exactly as the tool gave it")
    value: str = Field(description="Its value exactly as the tool gave it")
    meaning: str = Field(description="What it means for Indian shares, in one short sentence")


class MacroView(_View, _Closing):
    stance: Literal["positive", "neutral", "negative"] = Field(description="For buying shares now")
    summary: str = Field(description="Two to four sentences. Quote only figures the tool gave.")
    readings: list[MacroReading] = Field(description="At least 3 items that support or weaken the view")
    risks: list[str] = Field(description="Coming events and other dangers for the next 20 sessions")


class MacroReport(_FactsReport):
    role: Literal["macro"] = "macro"
    view: MacroView

    def problems(self) -> list[str]:
        found, view = super().problems(), self.view
        given = {item["name"]: item["value"] for item in self.facts["items"]}
        if len({r.name for r in view.readings}) < 3:
            found.append("cite at least 3 different items")
        for reading in view.readings:
            actual = given.get(reading.name)
            if actual is None:
                found.append(f"there is no item named {reading.name}")
            elif list(_numbers(reading.value)) != list(_numbers(actual)):
                found.append(f"{reading.name} is {actual}, not {reading.value}")
        return found + invented(" ".join([view.summary, *view.risks]), self.facts)


class Point(_Strict):
    role: str = Field(description="Whose report it comes from")
    point: str = Field(description="One short sentence")


class CaseView(_View, _Closing):
    case: str = Field(description="Your side's case in two to five sentences")
    points: list[Point] = Field(description="1 to 4 points from the reports that carry it, strongest first")
    answer_to_the_other_side: str | None = Field(
        description="In the second round, your answer to their best point. null in the first round"
    )
    weakest_point: str = Field(description="Where your own case is weakest. Be honest")


class _CaseReport(_FactsReport):
    view: CaseView

    def problems(self) -> list[str]:
        found, view = super().problems(), self.view
        found += [
            f"there is no report by {p.role}" for p in view.points if p.role not in self.facts["reports"]
        ]
        if not 1 <= len(view.points) <= 4:
            found.append("give 1 to 4 points")
        second = "other_side" in self.facts
        if second and not view.answer_to_the_other_side:
            found.append("this is the second round, so answer the other side")
        if not second and view.answer_to_the_other_side:
            found.append("this is the first round, so answer_to_the_other_side is null")
        texts = [view.case, view.weakest_point, view.answer_to_the_other_side or ""]
        return found + invented(" ".join([*texts, *(p.point for p in view.points)]), self.facts)


class BullReport(_CaseReport):
    role: Literal["bull"] = "bull"


class BearReport(_CaseReport):
    role: Literal["bear"] = "bear"


# --- trade operations and the coach ----------------------------------------


class IncidentView(_View, _Closing):
    cause: Literal[
        "fill we missed", "fill booked twice", "wrong amount", "order we did not send", "broker fault",
        "not found",
    ] = Field(description="not found if the facts do not settle it. A guess is worse")  # fmt: skip
    explanation: str = Field(description="What differs and why, in two to five sentences")
    orders: list[str] = Field(description="The client_id of every order involved. Empty if none is")
    next_step: str = Field(description="What the person should check or do before trading goes on")


class IncidentReport(_FactsReport):
    role: Literal["trade-ops"] = "trade-ops"
    view: IncidentView

    def problems(self) -> list[str]:
        found, view = super().problems(), self.view
        given = {order["client_id"] for order in self.facts["orders"]}
        found += [f"there is no order {name}" for name in view.orders if name not in given]
        return found + invented(f"{view.explanation} {view.next_step}", self.facts)


class TradeReview(_Strict):
    ticket: int
    summary: str = Field(description="What was expected, what happened, and why. Up to three sentences")


class NewLesson(_Strict):
    text: str = Field(
        description="One thing to do or check next time, in general words. Up to 300 characters"
    )
    roles: list[str] = Field(description="Which agents it is for")
    tickets: list[int] = Field(description="The trades on this page that support it")


class LessonEvidence(_Strict):
    lesson: int = Field(description="The id of an existing lesson")
    ticket: int
    effect: Literal["supports", "contradicts"]


class CoachView(_View, _Closing):
    reviews: list[TradeReview] = Field(description="Every trade on the page, exactly once")
    new_lessons: list[NewLesson] = Field(description="At most 2. None is a good answer")
    evidence: list[LessonEvidence] = Field(description="What these trades say about lessons that exist")


class CoachReport(_FactsReport):
    role: Literal["performance-coach"] = "performance-coach"
    view: CoachView

    def problems(self) -> list[str]:
        found, view, facts = super().problems(), self.view, self.facts
        trades, known = {t["ticket"] for t in facts["trades"]}, {x["id"] for x in facts["lessons"]}
        if sorted(r.ticket for r in view.reviews) != sorted(trades):
            found.append(f"review each of these tickets once: {', '.join(map(str, sorted(trades)))}")
        if len(view.new_lessons) > 2:
            found.append("give at most 2 new lessons")
        for lesson in view.new_lessons:
            if not 20 <= len(lesson.text) <= 300:
                found.append("a lesson has 20 to 300 characters")
            if not lesson.roles or not set(lesson.roles) <= set(facts["roles"]):
                found.append(f"a lesson is for one or more of {', '.join(facts['roles'])}")
            if not lesson.tickets or not set(lesson.tickets) <= trades:
                found.append("a new lesson needs at least one trade on this page that supports it")
        for item in view.evidence:
            if item.lesson not in known or item.ticket not in trades:
                found.append(f"there is no lesson {item.lesson} or no trade {item.ticket} on this page")
        pairs = [(e.lesson, e.ticket) for e in view.evidence]
        if len(set(pairs)) != len(pairs):
            found.append("a trade speaks once about a lesson")
        texts = [r.summary for r in view.reviews] + [x.text for x in view.new_lessons]
        return found + invented(" ".join(texts), facts)


# --- the desk heads -------------------------------------------------------


class Weighed(_Strict):
    role: str = Field(description="Whose report")
    effect: Literal["supports", "neutral", "opposes"]
    why: str = Field(description="One short sentence")


class ThesisView(_View, _Closing):
    decision: Literal["go", "stop", "again"] = Field(
        description="go means it is worth building a trade. again asks both sides for one more round"
    )
    question: str | None = Field(
        default=None, description="With again: what the bull and the bear have to answer. Otherwise null"
    )
    thesis: str = Field(description="Why the price should rise, or why this idea stops. Up to 5 sentences")
    weighed: list[Weighed] = Field(description="Every report you were given, exactly once")
    forecasts: str | None = Field(
        default=None,
        description="Why you agree or disagree with the model forecasts. null if the page has none",
    )
    wrong_if: str = Field(description="What would prove the thesis wrong")


class ThesisReport(_FactsReport):
    role: Literal["research-head"] = "research-head"
    view: ThesisView

    def problems(self) -> list[str]:
        found, view = super().problems(), self.view
        if sorted(w.role for w in view.weighed) != sorted(self.facts["reports"]):
            found.append(f"weigh each of these reports once: {', '.join(sorted(self.facts['reports']))}")
        if view.decision == "go" and view.confidence <= 0.5:
            found.append("go needs a confidence above 0.5. Otherwise the decision is stop")
        if view.decision == "again" and not self.facts.get("one_more_round_allowed"):
            found.append("there is no further round. Decide go or stop")
        if (view.decision == "again") != bool(view.question):
            found.append("a question goes with again, and only with again")
        if bool(self.facts.get("forecasts")) != bool(view.forecasts):
            found.append("forecasts is filled in when the page has forecasts, and only then")
        return found + invented(f"{view.thesis} {view.forecasts or ''} {view.wrong_if}", self.facts)


class ProposalView(_View, _Closing):
    decision: Literal["propose", "pass"]
    reason: str = Field(description="Why these prices and this size, or why there is no trade")
    quantity: int | None = Field(description="Shares to buy. null if you pass")
    entry: float | None = Field(description="The most to pay per share. null if you pass")
    stop: float | None = Field(description="Sell at a loss at this price. null if you pass")
    target: float | None = Field(description="Sell at a gain at this price. null if you pass")
    sessions: int | None = Field(description="Sell after this many sessions at the latest. null if you pass")
    wrong_if: str = Field(description="What would make this trade a mistake")


class ProposalReport(_FactsReport):
    role: Literal["portfolio-manager"] = "portfolio-manager"
    view: ProposalView

    def problems(self) -> list[str]:
        found, view = super().problems(), self.view
        numbers = {name: getattr(view, name) for name in ("quantity", "entry", "stop", "target", "sessions")}
        if view.decision == "pass":
            if any(value is not None for value in numbers.values()):
                found.append("a pass has no quantity, prices or sessions")
            return found + invented(f"{view.reason} {view.wrong_if}", self.facts)
        if any(value is None for value in numbers.values()):
            return [*found, "a proposal needs a quantity, an entry, a stop, a target and sessions"]
        plain = {name: str(value) for name, value in numbers.items()}
        data = RiskInput.model_validate(self.facts["risk_input"] | {"proposal": plain})
        verdict = assess(data)
        known = (self.facts, plain, verdict.model_dump(mode="json"))
        return found + verdict.problems + invented(f"{view.reason} {view.wrong_if}", *known)


class ReviewView(_View, _Closing):
    decision: Literal["approve", "shrink", "veto"]
    quantity: int = Field(description="The shares you allow: all of them, fewer, or 0 for a veto")
    reason: str = Field(description="Two to four sentences")
    concerns: list[str] = Field(description="What could go wrong, most important first")


class _ReviewReport(_FactsReport):
    view: ReviewView

    def problems(self) -> list[str]:
        found, view, asked = super().problems(), self.view, self.facts["quantity"]
        right = {
            "approve": view.quantity == asked,
            "shrink": 0 < view.quantity < asked and view.quantity % self.facts["lot_size"] == 0,
            "veto": view.quantity == 0,
        }
        if not right[view.decision]:
            found.append(
                f"{view.decision} does not fit a quantity of {view.quantity} when {asked} were asked"
            )
        return found + invented(" ".join([view.reason, *view.concerns]), self.facts)


class CroReport(_ReviewReport):
    role: Literal["cro"] = "cro"


class CioReport(_ReviewReport):
    role: Literal["cio"] = "cio"


# --- execution and the CEO ------------------------------------------------

MAX_SLICES, MAX_SPREAD_MINUTES = 3, 10  # every part has to go out before the approval runs out


class ExecutionView(_View, _Closing):
    limit_price: float = Field(description="The most to pay per share. Never above the approved entry")
    slices: int = Field(description=f"Split the order into 1 to {MAX_SLICES} parts")
    minutes_between: int = Field(description="Minutes between parts. 0 if there is one part")
    reason: str = Field(description="One or two sentences")


class ExecutionReport(_FactsReport):
    role: Literal["execution-trader"] = "execution-trader"
    view: ExecutionView

    def problems(self) -> list[str]:
        found, view, facts = super().problems(), self.view, self.facts
        limit, price = Decimal(str(view.limit_price)), Decimal(facts["price"])
        if limit > Decimal(facts["entry"]):
            found.append(f"the limit {limit} is above the approved entry of {facts['entry']}")
        if limit <= 0 or limit % Decimal(facts["price_step"]):
            found.append(f"the limit {limit} is not on the {facts['price_step']} price step")
        elif abs(limit / price - 1) * 100 > Decimal(facts["limit_distance_pct"]):
            found.append(f"the limit {limit} is more than {facts['limit_distance_pct']}% from {price}")
        if not 1 <= view.slices <= MAX_SLICES:
            found.append(f"use 1 to {MAX_SLICES} slices")
        if view.minutes_between < 0 or (view.slices - 1) * view.minutes_between > MAX_SPREAD_MINUTES:
            found.append(f"all parts must go out within {MAX_SPREAD_MINUTES} minutes")
        return found + invented(view.reason, facts, view.limit_price)


class Pick(_Strict):
    symbol: str
    why: str = Field(description="One or two sentences")


class PlanView(_View, _Closing):
    picks: list[Pick] = Field(description="The stocks to study now, best first. Empty is allowed")
    reason: str = Field(description="Why these, or why none. Two to four sentences")


class PlanReport(_FactsReport):
    role: Literal["ceo"] = "ceo"
    view: PlanView

    def problems(self) -> list[str]:
        found, view = super().problems(), self.view
        symbols, allowed = [p.symbol for p in view.picks], self.facts["picks_allowed"]
        candidates = [c["symbol"] for c in self.facts["candidates"]]
        if len(symbols) > allowed:
            found.append(f"pick at most {allowed}")
        if len(set(symbols)) != len(symbols):
            found.append("pick each stock once")
        found += [f"{s} is not a candidate" for s in symbols if s not in candidates]
        return found + invented(" ".join([view.reason, *(p.why for p in view.picks)]), self.facts)


# --- the tech team ---------------------------------------------------------


class Part(_Strict):
    engineer: Literal["web-engineer", "platform-engineer"]
    task: str = Field(description="What to build, exact enough that no question is left")
    files: list[str] = Field(description="The files you expect to change")


class Fault(_Strict):
    file: str = Field(description="The file it is in, with its whole path")
    problem: str = Field(description="What is wrong and how to see it")


class LeadView(_View, _Closing):
    decision: Literal["build", "refuse", "accept", "send_back"] = Field(
        description="build or refuse while planning. accept or send_back while reviewing"
    )
    reason: str = Field(description="For the user: what the change does, or why it is refused or sent back")
    parts: list[Part] = Field(description="Only with build. One part for each engineer who is needed")
    done_when: list[str] = Field(description="Only with build. 1 to 6 things a tester can see for themselves")
    problems: list[Fault] = Field(description="Only with send_back")


class LeadReport(_FactsReport):
    role: Literal["tech-lead"] = "tech-lead"
    view: LeadView

    def problems(self) -> list[str]:
        found, view = super().problems(), self.view
        allowed = {"plan": ("build", "refuse"), "review": ("accept", "send_back")}[self.facts["stage"]]
        if view.decision not in allowed:
            return [*found, f"the decision here is {' or '.join(allowed)}"]
        if view.decision == "build":
            team = [part.engineer for part in view.parts]
            if not team or len(set(team)) != len(team):
                found.append("give each engineer who is needed exactly one part")
            if not 1 <= len(view.done_when) <= 6:
                found.append("name 1 to 6 things under done_when")
        elif view.parts or view.done_when:
            found.append(f"{view.decision} has no parts and no done_when")
        return found + _faults(view.decision, view.problems, "send_back", "accept", self.facts)


def _faults(decision: str, faults: list[Fault], no: str, yes: str, facts: dict[str, Any]) -> list[str]:
    found = []
    if decision == no and not faults:
        found.append(f"{no} needs at least one problem")
    if decision != no and faults:
        found.append(f"problems belong only with {no}")
    if decision == yes and facts.get("code_problems"):
        found.append(f"{yes} is not possible while code finds: {'; '.join(facts['code_problems'])}")
    return found


class EngineerView(_View, _Closing):
    decision: Literal["done", "cannot"]
    summary: str = Field(description="What you changed, or what stops you")
    how_to_check: str = Field(description="How the tester can see that it works")


class _EngineerReport(_FactsReport):
    view: EngineerView

    def problems(self) -> list[str]:
        found = super().problems()
        if self.view.decision == "done" and not self.facts["changed"]:
            found.append("you have not changed any file")
        return found


class WebEngineerReport(_EngineerReport):
    role: Literal["web-engineer"] = "web-engineer"


class PlatformEngineerReport(_EngineerReport):
    role: Literal["platform-engineer"] = "platform-engineer"


class Tested(_Strict):
    what: str = Field(description="What you tried")
    passed: bool
    seen: str = Field(description="What happened")


class TestView(_View, _Closing):
    decision: Literal["pass", "fail"]
    summary: str = Field(description="Two or three sentences")
    tests: list[Tested] = Field(description="At least one for each point under done_when")
    problems: list[Fault] = Field(description="Only with fail")


class TestReport(_FactsReport):
    role: Literal["qa-engineer"] = "qa-engineer"
    view: TestView

    def problems(self) -> list[str]:
        found, view = super().problems(), self.view
        if len(view.tests) < len(self.facts["done_when"]):
            found.append(
                f"done_when has {len(self.facts['done_when'])} points, so give at least that many tests"
            )
        if view.decision == "pass" and not all(test.passed for test in view.tests):
            found.append("a test did not pass, so the decision is fail")
        return found + _faults(view.decision, view.problems, "fail", "pass", self.facts)


# --- the security team -----------------------------------------------------


class Judged(_Strict):
    point: int = Field(description="Its number on the page")
    weakness: bool = Field(description="True if someone could really abuse it")
    why: str = Field(description="How it could be abused, or what stops that, with the file and the code")


class SecurityView(_View, _Closing):
    decision: Literal["pass", "fail"] = Field(description="fail if anything here is a real weakness")
    summary: str = Field(description="Two or three sentences")
    judged: list[Judged] = Field(description="Every point on the page, once. Empty if there are none")
    problems: list[Fault] = Field(description="Only for a change you fail. What the engineer has to fix")


class SecurityReport(_FactsReport):
    role: Literal["security-engineer"] = "security-engineer"
    view: SecurityView

    def problems(self) -> list[str]:
        found, view = super().problems(), self.view
        found += _each_once([j.point for j in view.judged], self.facts["points"], "point")
        found += [f"say more about point {j.point}" for j in view.judged if len(j.why.strip()) < 15]
        real = any(j.weakness for j in view.judged)
        if real and view.decision == "pass":
            found.append("a point is a real weakness, so the decision is fail")
        if self.facts["stage"] == "audit":
            if view.problems:
                found.append("problems belong only with a change. Say it under judged")
            if view.decision == "fail" and not real:
                found.append("no point is a real weakness, so the decision is pass")
            return found
        return found + _faults(view.decision, view.problems, "fail", "pass", self.facts)


class Weakness(_Strict):
    title: str = Field(description="What is wrong, in under 12 words")
    file: str = Field(description="The file it is in, with its whole path")
    line: str = Field(description="The most telling line of that file, copied exactly")
    severity: Literal["high", "medium", "low"] = Field(
        description="high: money, limits, secrets or this computer. medium: a weaker guard. low: tidiness"
    )
    abuse: str = Field(description="Who could do what with it, step by step")
    fix: str = Field(description="What to change, in words the user can hand to the tech team")


class AuditorView(_View, _Closing):
    summary: str = Field(description="Which parts you looked at, and what you found. Two to four sentences")
    findings: list[Weakness] = Field(description="The worst first. Empty if you found nothing real")


class AuditorReport(_FactsReport):
    role: Literal["security-auditor"] = "security-auditor"
    view: AuditorView

    def problems(self) -> list[str]:
        found, given = super().problems(), len(self.view.findings)
        if given > self.facts["most_findings"]:
            found.append(f"at most {self.facts['most_findings']} findings, and you gave {given}")
        return found


# --- prediction models -----------------------------------------------------


class ModelView(_View, _Closing):
    decision: Literal["propose", "nothing"] = Field(
        description="propose needs an experiment that passed every check. Otherwise nothing"
    )
    experiment: int | None = Field(description="The number of the experiment you propose. null with nothing")
    summary: str = Field(description="What you tried, why, and what came of it. Two to five sentences")


class ModelReport(_FactsReport):
    role: Literal["ml-engineer"] = "ml-engineer"
    view: ModelView

    def problems(self) -> list[str]:
        found, view = super().problems(), self.view
        tried = {e["experiment"]: e for e in self.facts["experiments"]}
        if not tried:
            found.append("train at least one model with train_model first")
        if (view.decision == "propose") != (view.experiment is not None):
            found.append("an experiment goes with propose, and only with propose")
        elif view.experiment is not None and view.experiment not in tried:
            found.append(f"there is no experiment {view.experiment} in this study")
        elif view.experiment is not None and not tried[view.experiment]["passed"]:
            failed = "; ".join(tried[view.experiment]["failed"])
            found.append(f"experiment {view.experiment} did not pass, so it cannot be proposed: {failed}")
        return found + invented(view.summary, self.facts)


class ValidatorView(_View, _Closing):
    decision: Literal["accept", "reject"] = Field(description="accept only starts the trial without effect")
    reason: str = Field(description="What decided it. Two to five sentences, with figures from the page")
    weaknesses: list[str] = Field(description="At least one way in which this model could still be wrong")


class ValidatorReport(_FactsReport):
    role: Literal["model-validator"] = "model-validator"
    view: ValidatorView

    def problems(self) -> list[str]:
        found, view = super().problems(), self.view
        if not view.weaknesses:
            found.append("name at least one weakness. Every model has one")
        if view.decision == "accept" and not self.facts["exam"]["passed"]:
            found.append("the exam was not passed, so the decision is reject")
        if view.decision == "accept" and not self.facts["challenges"]["better_than_shuffled"]:
            found.append("it does no better than after shuffling its lessons, so the decision is reject")
        return found + invented(" ".join([view.reason, *view.weaknesses]), self.facts)


# --- the community ---------------------------------------------------------

LINK = re.compile(r"(?i)https?:|www\.|\b[a-z0-9-]+\.(?:com|ai|io|org|net|app|xyz|dev|gg)\b")
PROMISE = re.compile(r"(?i)\bguarantee|\brisk[- ]free|\b(?:can'?t|cannot) lose\b|\bsure (?:thing|bet|win)\b")
CLAIM = re.compile(r"[$₹€£]\s?(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s?%|(\d[\d,]*\.\d+)")
LONGEST = {"trade": 500, "reply": 500, "strategy": 1500}
DATE = re.compile(r"\d{4}-\d\d-\d\d(?:[ T]\d\d:\d\d)?")
ANSWERABLE = ("question", "opinion", "criticism")


def _unfit(text: str, name: str, most: int) -> list[str]:
    """Why this text may not leave the desk, or reach an agent that writes for it."""
    found = []
    if not text.strip():
        found.append(f"{name} is empty")
    if len(text) > most:
        found.append(f"{name} has {len(text)} characters, and {most} is the limit")
    if hit := LINK.search(text):
        found.append(f"{name} has a link or an address in it: {hit[0]}")
    if "@" in text:
        found.append(f"{name} names someone with @")
    if any(not c.isprintable() and c != "\n" for c in text):
        found.append(f"{name} has hidden characters")
    return found


def _unbacked(text: str, facts: dict[str, Any], name: str) -> list[str]:
    """Prices, percentages and amounts that are not in the facts. The parts of a date are no such figure."""
    known = {round(abs(n), 2) for n in _numbers(DATE.sub(" ", json.dumps(facts)))}
    quoted = [next(filter(None, groups)) for groups in CLAIM.findall(text)]
    return [
        f"{name} quotes {n}, which is not in its facts"
        for n in dict.fromkeys(quoted)
        if round(float(n.replace(",", "")), 2) not in known
    ]


def _copied(text: str, source: str, run: int = 8) -> bool:
    words, theirs = text.lower().split(), " ".join(source.lower().split())
    return any(" ".join(words[i : i + run]) in theirs for i in range(len(words) - run + 1))


def _each_once(given: list[Any], wanted: list[Any], what: str) -> list[str]:
    missing = [str(w) for w in wanted if given.count(w) != 1]
    unknown = [str(g) for g in given if g not in wanted]
    return ([f"give exactly one answer for {what} {', '.join(missing)}"] if missing else []) + (
        [f"there is no {what} {', '.join(unknown)}"] if unknown else []
    )


class MessageRead(_Strict):
    id: str
    topic: Literal[
        "question", "opinion", "criticism", "thanks", "platform news", "advertising", "orders to the desk"
    ]
    in_short: str = Field(description="What it says, in your own words, up to 200 characters")
    needs_reply: bool


class IdeaSeen(_Strict):
    signal: int
    why: str = Field(description="One sentence in your own words")


class LeaderSeen(_Strict):
    leader: int
    watch: bool
    why: str = Field(description="One sentence, from the record on the page")


class ScoutView(_View, _Closing):
    summary: str = Field(description="What is going on in the community. Two to four sentences")
    inbox: list[MessageRead] = Field(description="Every message in the inbox, once")
    ideas: list[IdeaSeen] = Field(description="Up to 3 purchases by others that can be copied. Often none")
    leaders: list[LeaderSeen] = Field(description="Only those whose state should change. Often none")


class ScoutReport(_FactsReport):
    role: Literal["signal-scout"] = "signal-scout"
    view: ScoutView

    def problems(self) -> list[str]:
        found, view = super().problems(), self.view
        inbox = {i["id"]: i for i in self.facts["inbox"]}
        found += _each_once([m.id for m in view.inbox], list(inbox), "message")
        for m in view.inbox:
            found += _unfit(m.in_short, f"in_short of {m.id}", 200)
            if m.id in inbox and _copied(m.in_short, inbox[m.id]["text"]):
                found.append(f"in_short of {m.id} copies their text. Use your own words")
            if m.needs_reply and (m.topic not in ANSWERABLE or inbox.get(m.id, {}).get("kind") != "reply"):
                found.append(f"{m.id} is {m.topic} or not a reply to a post, so it needs no reply")
        can = {p["signal"] for p in self.facts["purchases_by_others"] if p["can_be_copied"] == "yes"}
        if len(view.ideas) > 3:
            found.append("name up to 3 ideas")
        found += [f"signal {i.signal} cannot be copied" for i in view.ideas if i.signal not in can]
        records = {k["leader"]: k for k in self.facts["leaders"]}
        for one in view.leaders:
            if one.leader not in records:
                found.append(f"leader {one.leader} has no record on the page")
            elif one.watch and records[one.leader]["verdict"] == "its prices cannot be true":
                found.append(f"the prices of leader {one.leader} cannot be true, so it is not watched")
        for text in [view.summary, *(i.why for i in view.ideas), *(o.why for o in view.leaders)]:
            found += _unfit(text, "your text", 600)
        return list(dict.fromkeys(found))


class PostWritten(_Strict):
    post: int
    title: str | None = Field(description="Only for a strategy post, up to 100 characters. Otherwise null")
    words: str = Field(description="The text. Code adds the ending and, for a trade, its price and size")


class CommunityView(_View, _Closing):
    posts: list[PostWritten] = Field(description="Every post on the page, once")


class CommunityReport(_FactsReport):
    role: Literal["community-manager"] = "community-manager"
    view: CommunityView

    def problems(self) -> list[str]:
        found, wanted = super().problems(), {p["post"]: p for p in self.facts["posts"]}
        found += _each_once([p.post for p in self.view.posts], list(wanted), "post")
        for p in self.view.posts:
            if p.post not in wanted:
                continue
            kind, name = wanted[p.post]["kind"], f"post {p.post}"
            text = f"{p.title}\n{p.words}" if p.title else p.words
            if (kind == "strategy") != bool(p.title):
                found.append(f"{name}: a strategy post has a title, and no other post has one")
            found += _unfit(p.words, name, LONGEST[kind]) + _unfit(p.title or "x", f"{name}'s title", 100)
            found += _unbacked(text, wanted[p.post]["facts"], name)
            if hit := PROMISE.search(text):
                found.append(f"{name} makes a promise: {hit[0]}")
        return found


class PostReviewed(_Strict):
    post: int
    decision: Literal["approve", "refuse"]
    reason: str = Field(description="One or two sentences. With refuse, name the rule and what to change")


class ComplianceView(_View, _Closing):
    reviews: list[PostReviewed] = Field(description="Every post on the page, once")


class ComplianceReport(_FactsReport):
    role: Literal["compliance"] = "compliance"
    view: ComplianceView

    def problems(self) -> list[str]:
        found = super().problems()
        found += _each_once(
            [r.post for r in self.view.reviews], [p["post"] for p in self.facts["posts"]], "post"
        )
        return found + [f"say why for post {r.post}" for r in self.view.reviews if not r.reason.strip()]


# --- the research round ---------------------------------------------------


class StockOption(_Strict):
    symbol: str
    why: str = Field(description="Two or three sentences on why it stands out, from the figures")
    wait_for: str = Field(description="What would make the purchase better, or show that the idea is wrong")


class StockScoutView(_View, _Closing):
    summary: str = Field(description="Two or three sentences on the whole list and on what you passed over")
    options: list[StockOption] = Field(description="The best first. Empty if nothing is worth showing")


class StockScoutReport(_FactsReport):
    role: Literal["stock-scout"] = "stock-scout"
    view: StockScoutView

    def problems(self) -> list[str]:
        found, view = super().problems(), self.view
        known = {s["symbol"]: s for s in self.facts["stocks"]}
        named = [o.symbol for o in view.options]
        found += [f"{s} is not on the shortlist" for s in named if s not in known]
        if len(set(named)) != len(named):
            found.append("a stock is named twice")
        if len(named) > self.facts["most_options"]:
            found.append(f"at most {self.facts['most_options']} options, and you gave {len(named)}")
        for option in view.options:  # its own figures only, so that two stocks are not mixed up
            found += invented(f"{option.why} {option.wait_for}", known.get(option.symbol))
        return found + invented(view.summary, self.facts)


class OptionReviewed(_Strict):
    symbol: str
    decision: Literal["keep", "drop"]
    against: str = Field(description="The strongest reason not to buy it now, in one or two sentences")


class StockCriticView(_View, _Closing):
    reviews: list[OptionReviewed] = Field(description="Every option on the page, once")


class StockCriticReport(_FactsReport):
    role: Literal["stock-critic"] = "stock-critic"
    view: StockCriticView

    def problems(self) -> list[str]:
        found, known = super().problems(), {o["symbol"]: o for o in self.facts["options"]}
        found += _each_once([r.symbol for r in self.view.reviews], list(known), "option")
        for review in self.view.reviews:
            if len(review.against.strip()) < 15:
                found.append(f"give a real reason against {review.symbol}")
            found += invented(review.against, known.get(review.symbol))
        return found


# --- the simulation -------------------------------------------------------


class SimulatedTrade(_Strict):
    symbol: str
    why: str = Field(description="One or two sentences, from the figures")


class SimTraderView(_View, _Closing):
    summary: str = Field(description="Two or three sentences on what you do, and on what you leave alone")
    buys: list[SimulatedTrade] = Field(description="Candidates to buy, the best first. Empty to buy nothing")
    sells: list[SimulatedTrade] = Field(description="Holdings to sell early. Empty to leave it to the rules")


class SimTraderReport(_FactsReport):
    role: Literal["sim-trader"] = "sim-trader"
    view: SimTraderView

    def problems(self) -> list[str]:
        found, view = super().problems(), self.view
        candidates = {c["symbol"]: c for c in self.facts["candidates"]}
        held = {h["symbol"]: h for h in self.facts["holds"]}
        for trades, known, place in ((view.buys, candidates, "candidates"), (view.sells, held, "holdings")):
            named = [t.symbol for t in trades]
            found += [f"{s} is not among the {place}" for s in named if s not in known]
            if len(set(named)) != len(named):
                found.append(f"a stock is named twice among the {place}")
            for trade in trades:
                if len(trade.why.strip()) < 15:
                    found.append(f"say why for {trade.symbol}")
                found += invented(trade.why, known.get(trade.symbol), self.facts["account"])
        free = self.facts["account"]["free_places"] + len(view.sells)
        if len(view.buys) > free:
            found.append(f"only {free} places are free, and you want to buy {len(view.buys)}")
        return found + invented(view.summary, self.facts)


class SimCheckerView(_View, _Closing):
    reviews: list[OptionReviewed] = Field(description="Every purchase on the page, once")


class SimCheckerReport(_FactsReport):
    role: Literal["sim-checker"] = "sim-checker"
    view: SimCheckerView

    def problems(self) -> list[str]:
        found, known = super().problems(), {c["symbol"]: c for c in self.facts["choices"]}
        found += _each_once([r.symbol for r in self.view.reviews], list(known), "purchase")
        for review in self.view.reviews:
            if len(review.against.strip()) < 15:
                found.append(f"give a real reason against {review.symbol}")
            found += invented(review.against, known.get(review.symbol), self.facts["models_so_far"])
        return found


# --- the second look at open trades ---------------------------------------


class TradeReviewed(_Strict):
    symbol: str
    decision: Literal["keep", "sell"]
    rests_on: list[str] = Field(
        description="Ids from this trade's changed or news, such as c1 or n2. A sell needs at least one"
    )
    why: str = Field(description="Two or three sentences: does the reason for buying it still hold?")
    wrong_if: str = Field(description="What would show that this decision is wrong")


class TradeReviewerView(_View, _Closing):
    summary: str = Field(description="One or two sentences on all of them together")
    reviews: list[TradeReviewed] = Field(description="Every trade on the page, once")


class TradeReviewerReport(_FactsReport):
    role: Literal["trade-reviewer"] = "trade-reviewer"
    view: TradeReviewerView

    def problems(self) -> list[str]:
        found, known = super().problems(), {t["symbol"]: t for t in self.facts["trades"]}
        found += _each_once([r.symbol for r in self.view.reviews], list(known), "trade")
        for review in self.view.reviews:
            trade = known.get(review.symbol) or {"changed": [], "news": []}
            ids = {c["id"] for c in trade["changed"]} | {n["id"] for n in trade["news"]}
            wrong = [i for i in review.rests_on if i not in ids]
            found += [f"{i} is not a change or a news item of {review.symbol}" for i in wrong]
            if review.decision == "sell" and not review.rests_on:
                found.append(
                    f"a sale of {review.symbol} must rest on something that changed. If not, keep it"
                )
            if len(review.why.strip()) < 15:
                found.append(f"say why for {review.symbol}")
            found += invented(f"{review.why} {review.wrong_if}", trade)
        return found + invented(self.view.summary, self.facts)


REPORTS: dict[str, type[_Report]] = {
    "ceo": PlanReport,
    "cio": CioReport,
    "cro": CroReport,
    "research-head": ThesisReport,
    "portfolio-manager": ProposalReport,
    "fundamentals": FundamentalsReport,
    "technicals": TechnicalsReport,
    "news": NewsReport,
    "quant": QuantReport,
    "macro": MacroReport,
    "bull": BullReport,
    "bear": BearReport,
    "trade-ops": IncidentReport,
    "performance-coach": CoachReport,
    "execution-trader": ExecutionReport,
    "tech-lead": LeadReport,
    "web-engineer": WebEngineerReport,
    "platform-engineer": PlatformEngineerReport,
    "qa-engineer": TestReport,
    "security-engineer": SecurityReport,
    "security-auditor": AuditorReport,
    "ml-engineer": ModelReport,
    "model-validator": ValidatorReport,
    "signal-scout": ScoutReport,
    "community-manager": CommunityReport,
    "compliance": ComplianceReport,
    "stock-scout": StockScoutReport,
    "stock-critic": StockCriticReport,
    "sim-trader": SimTraderReport,
    "sim-checker": SimCheckerReport,
    "trade-reviewer": TradeReviewerReport,
}
VIEWS: dict[str, type[BaseModel]] = {
    role: report.model_fields["view"].annotation for role, report in REPORTS.items()
}


def view_schema(role: str) -> dict[str, Any]:
    """The answer form of an agent, with its reasoning first and its confidence last."""
    schema = VIEWS[role].model_json_schema()
    last = [name for name in ("confidence", "open_questions") if name in schema["properties"]]
    order = [name for name in schema["properties"] if name not in last] + last
    schema["properties"] = {name: schema["properties"][name] for name in order}
    schema["required"] = order  # a field with nothing to say is null, never left out
    return schema


def build_report(role: str, head: dict[str, Any], facts: dict[str, Any], view: BaseModel) -> _Report:
    """`head` holds what code knows about the task. A pure function, so a report can be made again later."""
    content = facts if role == "technicals" else {"facts": facts}
    return REPORTS[role](role=role, view=view, **head, **content)
