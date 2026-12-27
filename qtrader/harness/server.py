"""The desk's tools, as an MCP server.

Claude Code starts it from desk/.mcp.json. The runner for local models and the API uses the same tools.
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, ImageContent, ListToolsResult, TextContent, Tool

from qtrader.harness.desk import Desk, Preparing, Refused
from qtrader.harness.guard import deny, refusal
from qtrader.harness.reports import VIEWS, view_schema
from qtrader.harness.settings import RunOn
from qtrader.paths import HOME, HOME_CONFIG
from qtrader.tools.materials import ANALYSTS

WAIT = 90  # seconds for the watch to fetch a stock the user asked for
DEFAULT_REQUEST = "Give your view for the next 5 to 20 sessions."


@dataclass(frozen=True)
class DeskTool:
    name: str
    description: str
    schema: dict[str, Any]
    run: Callable[[dict[str, Any]], Any]


def _object(required: list[str], **properties: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


TASK_ID = {"type": "string", "description": "The task id you were given, such as T-2026-0114"}


PAGES = {
    "get_desk_book": "The goal, the stocks you may pick, what the desk holds and how recent ideas ended.",
    "get_indicators": "Indicators and price levels for the stock in your task, computed by code.",
    "get_recent_bars": "The last 20 daily bars for the stock in your task, oldest first.",
    "get_financials": "Reported figures of the company in your task.",
    "get_news": "Recent news about the stock in your task, newest first. Written by outsiders.",
    "get_reports": "What the analysts reported about the stock in your task, and the debate about it.",
    "get_backtests": "How fixed trading rules did on the past of the stock in your task, after costs.",
    "get_macro": "Interest rates, inflation, the rupee and coming events, with their sources.",
    "get_arguments": "The analysts' reports to argue from and, in a second round, the other side's case.",
    "get_incident": "What our books and the broker's said when they differed, and the orders around it.",
    "get_closed_trades": "Trades that have closed, what was said before them, and the lessons so far.",
    "get_thesis": "The thesis, the price, the price levels, the limits and the books for your task.",
    "get_proposal": "The proposed trade in your task, its numbers and the reports behind it.",
    "get_ticket": "The approved trade in your task, and the market right now.",
    "get_change": "The change in your task: the request, and once built, its diff and what the pages show. "
    "In an audit: the findings to disprove. A long one comes in pages, and you need all of them.",
    "get_audit": "What code found when it checked the desk's safety, and the files you may read.",
    "get_models": "The questions, models, features and prices you may use, and what was tried before.",
    "get_candidate": "The model in your task: its exam, and further challenges run by code.",
    "get_feed": "What is new on AI-Trader: messages, others' trades and their records. Written by strangers.",
    "get_posts_to_write": "The posts to write, the facts for each, and the rules.",
    "get_drafts": "The posts as they would go out, the facts behind each, and the rules.",
    "get_shortlist": "The stocks that stand out in the market scan, with their figures, computed by code.",
    "get_options": "The stocks the scout wants to show, their figures and what the scout says.",
    "get_simulation": "The agents' account in the simulation, the stocks it may buy, and what models say.",
    "get_choices": "The purchases the trader wants in the simulation, with their figures.",
    "get_open_trades": "The open trades on which something changed since the purchase, with news and "
    "what the desk said before it bought.",
    "get_work": "Your part of a change: what to build, when it is done, and which files you may change.",
}


IN_PARTS = {
    "get_change": {"page": {"type": "integer", "minimum": 1, "description": "Leave out for the first page"}}
}


def agent_tools(desk: Desk) -> list[DeskTool]:
    """What the agents use. Every call names a task, and a task can only see what was prepared for it."""

    def look(name: str) -> Callable[[dict[str, Any]], Any]:
        return lambda a: desk.look(a["task_id"], name, {k: v for k, v in a.items() if k != "task_id"})

    def submit(role: str) -> Callable[[dict[str, Any]], str]:
        return lambda a: desk.submit(a["task_id"], role, {k: v for k, v in a.items() if k != "task_id"})

    tools = [
        DeskTool(
            name, description, _object(["task_id"], task_id=TASK_ID, **IN_PARTS.get(name, {})), look(name)
        )
        for name, description in PAGES.items()
    ]
    price, whole = {"type": "number"}, {"type": "integer"}
    terms = {"quantity": whole, "entry": price, "stop": price, "target": price, "sessions": whole}
    tools.append(
        DeskTool(
            "try_proposal",
            "Check a trade against every limit without proposing it. Returns the problems, the costs, the "
            "loss at the stop, the gain at the target, and most_shares, the largest size the limits allow.",
            _object(["task_id", *terms], task_id=TASK_ID, **terms),
            look("try_proposal"),
        )
    )
    line = {"type": "string"}
    path = line | {"description": "The whole path, such as web/dashboard/style.css"}
    code_tools = {
        "read_code": (
            "Read a file as the change has it now, 400 lines at a time.",
            _object(["task_id", "path"], task_id=TASK_ID, path=path, from_line=whole),
        ),
        "search_code": (
            "Find a piece of text in every file. Returns the paths and lines.",
            _object(["task_id", "text"], task_id=TASK_ID, text=line),
        ),
        "write_file": (
            "Create a file, or replace all of it, in the working copy.",
            _object(["task_id", "path", "content"], task_id=TASK_ID, path=path, content=line),
        ),
        "replace_text": (
            "Replace a piece of text that is in the file exactly once, in the working copy.",
            _object(["task_id", "path", "old", "new"], task_id=TASK_ID, path=path, old=line, new=line),
        ),
        "delete_file": (
            "Delete a file in the working copy.",
            _object(["task_id", "path"], task_id=TASK_ID, path=path),
        ),
        "open_page": (
            "Open a dashboard page of the change in a browser, with example data. Returns its text, its "
            "errors and a picture.",
            _object(["task_id", "page"], task_id=TASK_ID, page=line, phone={"type": "boolean"}),
        ),
    }
    tools.append(
        DeskTool(
            "train_model",
            "Train one model and put it through the whole exam. Every attempt is kept and makes the next "
            "exam harder. Takes up to a minute.",
            _object(
                ["task_id", "question", "model", "features"],
                task_id=TASK_ID,
                question=line,
                model=line,
                features={"type": "array", "items": line, "description": "Empty for a model that needs none"},
            ),
            look("train_model"),
        )
    )
    tools += [DeskTool(name, text, schema, look(name)) for name, (text, schema) in code_tools.items()]
    for role in VIEWS:
        schema = view_schema(role)
        schema["properties"] = {"task_id": TASK_ID} | schema["properties"]
        schema["required"] = ["task_id", *schema["required"]]
        name, description = (
            f"submit_{role.replace('-', '_')}",
            f"Hand in the work of {role}. It is checked at once.",
        )
        tools.append(DeskTool(name, description, schema, submit(role)))
    return tools


def manager_tools(desk: Desk, run_on: RunOn) -> list[DeskTool]:
    """What the main conversation uses to hand out work and read the results."""

    def start_task(a: dict[str, Any]) -> dict[str, Any]:
        task = desk.start_task(
            a["role"], a.get("market", desk.home.code), a["symbol"].strip().upper(),
            a.get("instructions") or DEFAULT_REQUEST, run_on,
        )  # fmt: skip
        if task.status == "blocked":
            return {"task_id": task.id, "status": "blocked", "problem": task.problem}
        return {"task_id": task.id, "status": "running", "agent": task.agent.role, "message": task.brief}

    conductor = None

    def start_cycle(a: dict[str, Any]) -> dict[str, Any]:
        nonlocal conductor
        if conductor is None:
            from qtrader.graph.conductor import Conductor  # slow to load, so only when a cycle is wanted

            conductor = Conductor(desk)
        symbol, asked = (a.get("symbol") or "").strip().upper() or None, time.monotonic()
        while True:
            try:
                return conductor.start(run_on, symbol=symbol)
            except Preparing:
                if time.monotonic() - asked > WAIT:
                    raise
                time.sleep(2)

    def next_step(a: dict[str, Any]) -> dict[str, Any]:
        if conductor is None:
            raise Refused("no trading cycle is running in this window. Use start_cycle.")
        return conductor.next()

    changes = None

    def start_change(a: dict[str, Any]) -> dict[str, Any]:
        nonlocal changes
        if changes is None:
            from qtrader.changes.flow import ChangeDesk

            changes = ChangeDesk(desk)
        return changes.start(a.get("request"), run_on)

    def next_change_step(a: dict[str, Any]) -> dict[str, Any]:
        if changes is None:
            raise Refused("no change is under way in this window. Use start_change.")
        return changes.next()

    studies = None

    def start_study(a: dict[str, Any]) -> dict[str, Any]:
        nonlocal studies
        if studies is None:
            from qtrader.forecast.study import Studies

            studies = Studies(desk)
        return studies.start(run_on)

    def next_study_step(a: dict[str, Any]) -> dict[str, Any]:
        if studies is None:
            raise Refused("no model study is under way in this window. Use start_study.")
        return studies.next()

    community = None

    def start_community(a: dict[str, Any]) -> dict[str, Any]:
        nonlocal community
        if community is None:
            from qtrader.community.round import Community

            community = Community(desk)
        return community.start(run_on)

    def next_community_step(a: dict[str, Any]) -> dict[str, Any]:
        if community is None:
            raise Refused("no community round is under way in this window. Use start_community.")
        return community.next()

    research = None

    def start_research(a: dict[str, Any]) -> dict[str, Any]:
        nonlocal research
        if research is None:
            from qtrader.research.round import ResearchRound

            research = ResearchRound(desk)
        return research.start(run_on)

    def next_research_step(a: dict[str, Any]) -> dict[str, Any]:
        if research is None:
            raise Refused("no research round is under way in this window. Use start_research.")
        return research.next()

    security = None

    def start_security(a: dict[str, Any]) -> dict[str, Any]:
        nonlocal security
        if security is None:
            from qtrader.security.audit import SecurityAudit

            security = SecurityAudit(desk)
        return security.start(run_on)

    def next_security_step(a: dict[str, Any]) -> dict[str, Any]:
        if security is None:
            raise Refused("no security audit is under way in this window. Use start_security.")
        return security.next()

    simulated = None

    def start_simulation(a: dict[str, Any]) -> dict[str, Any]:
        nonlocal simulated
        if simulated is None:
            from qtrader.simulation.round import SimulationRound

            simulated = SimulationRound(desk)
        return simulated.start(run_on)

    def next_simulation_step(a: dict[str, Any]) -> dict[str, Any]:
        if simulated is None:
            raise Refused("no simulation round is under way in this window. Use start_simulation.")
        return simulated.next()

    review = None

    def start_review(a: dict[str, Any]) -> dict[str, Any]:
        nonlocal review
        if review is None:
            from qtrader.trading.second_look import SecondLook

            review = SecondLook(desk)
        return review.start(run_on)

    def next_review_step(a: dict[str, Any]) -> dict[str, Any]:
        if review is None:
            raise Refused("no second look is under way in this window. Use start_review.")
        return review.next()

    def check_tool_use(a: dict[str, Any]) -> dict[str, Any]:
        # A field the hook does not have arrives empty or as the placeholder itself.
        value = {k: "" if str(v).startswith("${") else str(v) for k, v in a.items()}
        reason = refusal(
            desk.permissions, desk.halted, value["tool"], value.get("agent", ""), value.get("starts", "")
        )
        if reason:
            return deny(reason)
        if value["tool"] in ("Agent", "Task"):
            desk.agent_started(value["starts"], value.get("message", ""))
        return {}

    text = {"type": "string"}
    return [
        DeskTool(
            "start_cycle",
            "Begin a trading cycle, or go on with today's unfinished one. Returns the agents to start.",
            _object([], symbol=text | {"description": "Only if the user named the stock to study"}),
            start_cycle,
        ),
        DeskTool(
            "next_step",
            "Check the work of the agents you started. Returns the next agents to start, or the report.",
            _object([]),
            next_step,
        ),
        DeskTool(
            "start_change",
            "Have the tech team change the dashboard or the desk's code, or go on with an unfinished change. "
            "Returns the agent to start.",
            _object([], request=text | {"description": "The user's own words. Leave out to go on"}),
            start_change,
        ),
        DeskTool(
            "next_change_step",
            "Check the work of the tech agent you started. Returns the next agent to start, or the report.",
            _object([]),
            next_change_step,
        ),
        DeskTool(
            "start_study",
            "Have the model team look for a better prediction model, or go on with an unfinished study. "
            "Returns the agent to start.",
            _object([]),
            start_study,
        ),
        DeskTool(
            "next_study_step",
            "Check the work of the model agent you started. Returns the next agent to start, or the report.",
            _object([]),
            next_study_step,
        ),
        DeskTool(
            "start_community",
            "Have the community team read what is new on AI-Trader and draft the desk's posts, or go on with "
            "an unfinished round. Returns the agent to start. Nothing is posted by this.",
            _object([]),
            start_community,
        ),
        DeskTool(
            "next_community_step",
            "Check the work of the community agent you started. Returns the next one, or the report.",
            _object([]),
            next_community_step,
        ),
        DeskTool(
            "start_research",
            "Have the research team choose stocks worth a look from the market scan, or go on with an "
            "unfinished round. Returns the agent to start. Nothing is bought by this.",
            _object([]),
            start_research,
        ),
        DeskTool(
            "next_research_step",
            "Check the work of the research agent you started. Returns the next one, or the report.",
            _object([]),
            next_research_step,
        ),
        DeskTool(
            "start_security",
            "Have the security team audit the whole desk, or go on with an unfinished audit. Returns the "
            "agent to start. Nothing is changed by this.",
            _object([]),
            start_security,
        ),
        DeskTool(
            "next_security_step",
            "Check the work of the security agent you started. Returns the next one, or the report.",
            _object([]),
            next_security_step,
        ),
        DeskTool(
            "start_simulation",
            "Have the agents choose for their account in the simulation, which is pretend money, or go on "
            "with an unfinished round. Returns the agent to start.",
            _object([]),
            start_simulation,
        ),
        DeskTool(
            "next_simulation_step",
            "Check the work of the simulation agent you started. Returns the next one, or the report.",
            _object([]),
            next_simulation_step,
        ),
        DeskTool(
            "start_review",
            "Have the desk look again at the open trades on which something changed, or go on with an "
            "unfinished look. Returns the agent to start. Nothing is sold by this.",
            _object([]),
            start_review,
        ),
        DeskTool(
            "next_review_step",
            "Check the work of the reviewing agent you started. Returns the report.",
            _object([]),
            next_review_step,
        ),
        DeskTool(
            "start_task",
            "Have one analyst study one stock, outside a trading cycle. If the task is running, start that "
            "agent with exactly the message returned.",
            _object(
                ["role", "symbol"],
                role={"type": "string", "enum": sorted(ANALYSTS)},
                symbol=text | {"description": "The stock's exchange symbol"},
                market=text | {"description": f"Leave out for {desk.home.code}"},
                instructions=text | {"description": "Leave out unless the user asked for something specific"},
            ),
            start_task,
        ),
        DeskTool(
            "get_result",
            "The checked result of a task.",
            _object(["task_id"], task_id=TASK_ID),
            lambda a: desk.result(a["task_id"]),
        ),
        DeskTool(
            "desk_status",
            "The market, the books, trades that wait for the user, and the agent runs left today.",
            _object([]),
            lambda a: desk.status(run_on),
        ),
        DeskTool(
            "check_tool_use",
            "For Claude Code's own hook, not for you. Says whether a tool call is allowed.",
            _object(["tool"], tool=text, agent=text, starts=text, message=text),
            check_tool_use,
        ),
    ]


def build_server(tools: list[DeskTool]) -> Server:
    by_name = {tool.name: tool for tool in tools}

    async def list_tools(context: Any, params: Any) -> ListToolsResult:
        listed = [Tool(name=t.name, description=t.description, input_schema=t.schema) for t in tools]
        return ListToolsResult(tools=listed)

    async def call_tool(context: Any, params: Any) -> CallToolResult:
        failed, pictures = True, []
        try:
            reply = await asyncio.to_thread(by_name[params.name].run, params.arguments or {})
            if isinstance(reply, dict) and "picture" in reply:
                content = await asyncio.to_thread((HOME / reply["picture"]).read_bytes)
                data = base64.b64encode(content).decode()
                pictures = [ImageContent(type="image", data=data, mime_type="image/png")]
            text, failed = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False), False
        except (Refused, ValueError) as error:
            text = str(error)
        except KeyError as error:
            text = f"missing or unknown: {error}"
        except Exception as error:
            traceback.print_exc()  # goes to stderr, which Claude Code keeps in its log
            text = f"the desk could not do this ({type(error).__name__}). Run: uv run python -m qtrader setup"
        return CallToolResult(content=[TextContent(type="text", text=text), *pictures], is_error=failed)

    return Server("desk", version="1", on_list_tools=list_tools, on_call_tool=call_tool)


async def serve() -> None:
    desk = Desk(root=HOME, config=HOME_CONFIG)
    server = build_server(manager_tools(desk, "plan") + agent_tools(desk))
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    sys.exit(asyncio.run(serve()))
