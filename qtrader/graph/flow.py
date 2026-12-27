"""The path every idea takes. The order of work is fixed here in code, so no agent can skip a step.

An agent step pauses the graph and says which agent is needed. Whoever runs the agents (Claude Code on a plan,
or the runner for local models and the API) does that work and hands the checked answer back. The steps in
between are plain code, supplied as `services`. Nothing here touches a database, so a cycle can be replayed.
"""

from __future__ import annotations

from typing import Annotated, Any, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt

VERSION = 5  # raise it when the order of work changes. A cycle is only continued or walked again on its own
MOST_ROUNDS = 2  # times a proposal may go back to the portfolio manager
MOST_DEBATES = 2
ANALYSTS = ("technicals", "fundamentals", "news", "quant")
DEBATERS = ("bull", "bear")
DEBATE = (*DEBATERS, "research-head")
AFTER_PROPOSAL = ("portfolio-manager", "cro", "cio", "execution-trader")
RUNS_PER_IDEA = len(ANALYSTS) + len(DEBATE) + len(AFTER_PROPOSAL)
RUNS_PER_CYCLE = 3  # macro, ceo and performance-coach
NO = {
    "research-head": "stop",
    "portfolio-manager": "pass",
    "cro": "veto",
    "cio": "veto",
}  # the answer with which each of them ends an idea


def _merge(old: dict | None, new: dict | None) -> dict:
    return {**(old or {}), **(new or {})}


class Idea(TypedDict, total=False):
    cycle_id: str
    symbol: str
    round: int
    debate: int
    copied: dict[str, Any] | None  # someone else's trade that the person wants the desk to look at
    quiet: dict[str, str]  # analysts with nothing to read, and why
    answers: Annotated[dict[str, Any], _merge]  # by agent: task_id, status, problem, view
    feedback: list[str]  # why the last proposal was sent back
    code: dict[str, Any]  # what the last code step found
    ticket: int | None
    outcomes: Annotated[dict[str, Any], _merge]


class IdeaResult(TypedDict):
    outcomes: Annotated[dict[str, Any], _merge]


class Cycle(TypedDict, total=False):
    cycle_id: str
    opening: dict[str, Any]
    macro: dict[str, Any]
    incident: dict[str, Any]
    plan: dict[str, Any]
    review: dict[str, Any]
    coach: dict[str, Any]
    outcomes: Annotated[dict[str, Any], _merge]


class Services(Protocol):
    """The code steps. Each returns at least `problems`. `final` means a better proposal would not help."""

    def opening(self, state: Cycle) -> dict[str, Any]: ...
    def explain(self, state: Cycle) -> dict[str, Any]: ...
    def review(self, state: Cycle) -> dict[str, Any]: ...
    def learn(self, state: Cycle) -> dict[str, Any]: ...

    def screen(self, state: Idea) -> dict[str, Any]: ...
    def risk(self, state: Idea) -> dict[str, Any]: ...
    def approve(self, state: Idea) -> dict[str, Any]: ...
    def place(self, state: Idea) -> dict[str, Any]: ...
    def drop(self, state: Idea) -> dict[str, Any]: ...


def _agent(role: str):
    def step(state: Idea) -> dict[str, Any]:
        if role in state["quiet"]:
            return {"answers": {role: {"status": "none", "problem": state["quiet"][role]}}}
        known = {name: state.get(name) for name in ("answers", "feedback", "code", "ticket", "copied")}
        round_ = state["debate" if role in DEBATE else "round"]
        answer = interrupt({"role": role, "symbol": state["symbol"], "round": round_, "known": known})
        return {"answers": {role: answer}}

    return step


def _no(state: Idea) -> dict[str, Any] | None:
    """Who ended this idea and why, or None while it is alive."""
    for role, answer in (state.get("answers") or {}).items():
        if answer is None or answer["status"] == "none":
            continue
        if answer["status"] != "ready":
            asks = "; ".join(answer.get("view", {}).get("open_questions", []))
            result = "needs you" if answer["status"] == "needs_decision" else "stopped"
            return {"result": result, "by": role, "why": answer["problem"] or asks}
        view = answer["view"]
        if view.get("decision") == NO.get(role, ...):
            return {"result": "no trade", "by": role, "why": view.get("thesis") or view["reason"]}
    return None


def _code(name: str, services: Services):
    """A code step. If it finds a problem, the proposal goes back to the portfolio manager, twice at most."""

    def step(state: Idea) -> dict[str, Any]:
        found = getattr(services, name)(state)
        change: dict[str, Any] = {"code": found | {"step": name}}
        if "ticket" in found:
            change["ticket"] = found["ticket"]
        round_ = state.get("round", 0)
        if found["problems"] and not found.get("final") and round_ < MOST_ROUNDS:
            again = {role: None for role in AFTER_PROPOSAL}
            change |= {"round": round_ + 1, "feedback": found["problems"], "answers": again, "ticket": None}
        return change

    return step


def _finish(state: Idea) -> dict[str, Any]:
    code = state.get("code") or {}
    ended = _no(state)
    if ended is None and code.get("problems"):
        ended = {"result": "stopped", "by": code["step"], "why": "; ".join(code["problems"])}
    if ended is None:
        ended = {"result": code["result"], "by": code["step"], "why": code.get("why", "")}
    return {"outcomes": {state["symbol"]: ended | {"ticket": state.get("ticket")}}}


def build_idea(services: Services) -> StateGraph:
    graph = StateGraph(Idea, output_schema=IdeaResult)
    graph.add_node("screen", lambda s: _screen(services, s))
    for role in (*ANALYSTS, *DEBATE, *AFTER_PROPOSAL):
        graph.add_node(role, _agent(role))
    for name in ("risk", "approve", "place"):
        graph.add_node(name, _code(name, services))
    graph.add_node("gather", _gather)
    graph.add_node("argued", lambda s: {})
    graph.add_node("again", lambda s: {"debate": s["debate"] + 1})
    graph.add_node("drop", lambda s: {"code": services.drop(s) | {"step": "drop"}})
    graph.add_node("finish", _finish)

    graph.add_edge(START, "screen")

    def screened(state: Idea) -> list[str] | str:
        """A copied trade has no thesis of ours, so it starts at the proposal. Every later check applies."""
        if state["code"]["problems"]:
            return "finish"
        return "portfolio-manager" if state.get("copied") else list(ANALYSTS)

    graph.add_conditional_edges("screen", screened, [*ANALYSTS, "portfolio-manager", "finish"])
    graph.add_edge(list(ANALYSTS), "gather")

    def go_on(node: str, following: str, otherwise: str = "finish") -> None:
        options = [following, otherwise]
        graph.add_conditional_edges(node, lambda s: otherwise if _no(s) else following, options)

    def debate(state: Idea) -> list[str] | str:
        return "finish" if _no(state) or state["code"].get("result") else list(DEBATERS)

    graph.add_conditional_edges("gather", debate, [*DEBATERS, "finish"])
    graph.add_edge(list(DEBATERS), "argued")
    go_on("argued", "research-head")

    def decided(state: Idea) -> str:
        if _no(state):
            return "finish"
        return (
            "again"
            if state["answers"]["research-head"]["view"]["decision"] == "again"
            else "portfolio-manager"
        )

    graph.add_conditional_edges("research-head", decided, ["finish", "again", "portfolio-manager"])
    for role in DEBATERS:
        graph.add_edge("again", role)
    go_on("portfolio-manager", "risk")
    go_on("cro", "cio")
    go_on("cio", "approve")
    go_on("execution-trader", "place", otherwise="drop")
    graph.add_edge("drop", "finish")

    def checked(node: str, following: str) -> None:
        def route(state: Idea) -> str:
            if not state["code"]["problems"]:
                return "finish" if state["code"].get("result") else following
            return "portfolio-manager" if state["answers"]["portfolio-manager"] is None else "finish"

        options = list(dict.fromkeys([following, "portfolio-manager", "finish"]))
        graph.add_conditional_edges(node, route, options)

    checked("risk", "cro")
    checked("approve", "execution-trader")
    checked("place", "finish")
    graph.add_edge("finish", END)
    return graph


def _screen(services: Services, state: Idea) -> dict[str, Any]:
    found = services.screen(state)
    return {"code": found | {"step": "screen"}, "quiet": found["quiet"], "round": 0, "debate": 0}


def likes_it(view: dict[str, Any]) -> bool:
    return view.get("trend") == "up" or view.get("stance") == "positive"


def _gather(state: Idea) -> dict[str, Any]:
    """An idea that no analyst speaks for is not worth a debate."""
    answers = state["answers"]
    ready = [answers[r]["view"] for r in ANALYSTS if answers[r]["status"] == "ready"]
    if any(likes_it(view) for view in ready):
        return {"code": {"step": "analysts", "problems": []}}
    why = "none of the analysts found a reason to buy"
    return {"code": {"step": "analysts", "problems": [], "result": "no trade", "why": why}}


# --- the whole desk ---------------------------------------------------------


def _ask(role: str, **known: Any) -> dict[str, Any]:
    nothing = {"answers": {}, "feedback": None, "code": None, "ticket": None, "copied": None}
    return interrupt({"role": role, "symbol": "DESK", "round": 0, "known": nothing | known})


def _after_opening(state: Cycle) -> list[Send] | str:
    opening = state["opening"]
    if opening["incident"]:
        return "trade-ops"
    if opening["problems"]:
        return END
    return (_ideas(state, []) or "review") if opening["nothing_to_study"] else "macro"


def _macro(state: Cycle) -> dict[str, Any]:
    """Asked once a day. Without it the desk goes on, and everyone is told that it is missing."""
    opening = state["opening"]
    answer = opening["macro"] or (_ask("macro") if opening["ask_macro"] else None)
    if answer is None:
        return {"macro": {"status": "none", "problem": opening["no_macro"]}}
    if answer["status"] != "ready":
        return {"macro": {"status": "none", "problem": answer["problem"] or "macro could not decide"}}
    return {"macro": answer}


def _ideas(state: Cycle, picks: list[str]) -> list[Send]:
    """What the CEO picked, then what the person wants copied. A stock on both lists is studied in full."""
    first = {"cycle_id": state["cycle_id"], "answers": {"macro": state.get("macro")}, "copied": None}
    copies = {s: trade for s, trade in state["opening"]["copies"].items() if s not in picks}
    return [Send("idea", first | {"symbol": s, "copied": copies.get(s)}) for s in (*picks, *copies)]


def _chosen(state: Cycle) -> dict[str, Any]:
    """The person named the stock, so the CEO is not asked. Everyone after the CEO still is."""
    symbol = state["opening"]["wanted"]
    view = {"picks": [{"symbol": symbol, "why": "you chose it"}], "reason": f"You asked for {symbol}."}
    return {"plan": {"status": "ready", "problem": None, "view": view}}


def _start_ideas(state: Cycle) -> list[Send] | str:
    plan = state["plan"]
    picks = [p["symbol"] for p in plan["view"]["picks"]] if plan["status"] == "ready" else []
    return _ideas(state, picks) or "review"


def build(services: Services, checkpointer: Any) -> Any:
    graph = StateGraph(Cycle)
    graph.add_node("opening", lambda s: {"opening": services.opening(s)})
    graph.add_node("trade-ops", lambda s: {"incident": _ask("trade-ops", code=s["opening"])})
    graph.add_node("explain", lambda s: services.explain(s) and {})
    graph.add_node("macro", _macro)
    graph.add_node("ceo", lambda s: {"plan": _ask("ceo", answers={"macro": s["macro"]})})
    graph.add_node("chosen", _chosen)
    graph.add_node("idea", build_idea(services).compile())
    graph.add_node("review", lambda s: {"review": services.review(s)})
    graph.add_node("performance-coach", lambda s: {"coach": _ask("performance-coach", code=s["review"])})
    graph.add_node("learn", lambda s: services.learn(s) and {})
    graph.add_edge(START, "opening")
    graph.add_conditional_edges("opening", _after_opening, ["trade-ops", "macro", "idea", "review", END])
    graph.add_edge("trade-ops", "explain")
    graph.add_edge("explain", END)
    graph.add_conditional_edges(
        "macro", lambda s: "chosen" if s["opening"].get("wanted") else "ceo", ["chosen", "ceo"]
    )
    for node in ("ceo", "chosen"):
        graph.add_conditional_edges(node, _start_ideas, ["idea", "review"])
    graph.add_edge("idea", "review")
    graph.add_conditional_edges(
        "review", lambda s: "performance-coach" if s["review"]["tickets"] else END, ["performance-coach", END]
    )
    graph.add_edge("performance-coach", "learn")
    graph.add_edge("learn", END)
    return graph.compile(checkpointer=checkpointer)
