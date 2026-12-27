"""Stand-in agents. Each gives a sensible answer from the page its real counterpart would read."""

import json
import re
import threading
from contextlib import contextmanager
from decimal import Decimal

from fake_answers import task_id, tool_results
from fake_answers import view as chart_view
from fake_api import call, text

from qtrader.feeds.source import Prices
from qtrader.watch import Watch

ENDING = dict(status="ready", open_questions=[])


def tick(price, step):
    step = Decimal(step)
    return float((Decimal(str(price)) / step).to_integral_value() * step)


def ceo(page):
    picks = [{"symbol": c["symbol"], "why": "It is rising."} for c in page["candidates"][-1:]]
    return dict(picks=picks, reason="The trend is up.", confidence=0.6)


def fundamentals(page):
    figures = [{k: f[k] for k in ("name", "period", "value")} | {"meaning": "x"} for f in page["figures"][:3]]
    return dict(stance="positive", summary="Growing.", figures=figures, red_flags=[], confidence=0.6)


def news(page):
    items = [{"id": i["id"], "effect": "positive", "why": "x"} for i in page["items"]]
    return dict(stance="positive", summary="Good news.", items=items, red_flags=[], confidence=0.6)


def quant(page):
    tests = [{"test": t["test"], "meaning": "x"} for t in page["tests"][:2]]
    return dict(stance="neutral", summary="Little is known.", tests=tests, confidence=0.5)


def macro(page):
    readings = [{k: i[k] for k in ("name", "value")} | {"meaning": "x"} for i in page["items"][:3]]
    return dict(stance="neutral", summary="Rates rose.", readings=readings, risks=[], confidence=0.5)


def debater(page):
    points = [{"role": role, "point": "x"} for role in list(page["reports"])[:1]]
    answer = "They overlook it." if "other_side" in page else None
    return dict(
        case="The reports say so.",
        points=points,
        answer_to_the_other_side=answer,
        weakest_point="x",
        confidence=0.6,
    )


def trade_ops(page):
    return dict(
        cause="not found", explanation="Nothing explains it.", orders=[], next_step="Ask.", confidence=0.4
    )


def coach(page):
    trades = [t["ticket"] for t in page["trades"]]
    known = [x["id"] for x in page["lessons"]]
    new = [] if known else [{"text": "Check the trend before buying.", "roles": ["ceo"], "tickets": trades}]
    return dict(
        reviews=[{"ticket": t, "summary": "As expected."} for t in trades],
        new_lessons=new,
        evidence=[{"lesson": i, "ticket": t, "effect": "supports"} for i in known for t in trades],
        confidence=0.5,
    )


def research_head(page):
    weighed = [{"role": r, "effect": "supports", "why": "x"} for r in page["reports"]]
    return dict(
        decision="go", thesis="It keeps rising.", weighed=weighed, wrong_if="It falls.", confidence=0.6
    )


def portfolio_manager(page):
    price, step = float(page["price"]), page["price_step"]
    terms = dict(
        entry=tick(price * 1.004, step), stop=tick(price * 0.96, step), target=tick(price * 1.09, step)
    )
    return dict(
        decision="propose",
        reason="x",
        quantity=600,
        sessions=10,
        wrong_if="It falls.",
        confidence=0.6,
        **terms,
    )


def review(page):
    return dict(
        decision="approve",
        quantity=page["proposal"]["quantity"],
        reason="Sound.",
        concerns=[],
        confidence=0.6,
    )


def execution_trader(page):
    return dict(limit_price=float(page["entry"]), slices=1, minutes_between=0, reason="x", confidence=0.6)


def tech_lead(page):
    plan = page["stage"] == "plan"
    part = {"engineer": "web-engineer", "task": "Rename it.", "files": ["web/dashboard/overview.js"]}
    return dict(
        decision="build" if plan else "accept",
        reason="Renames the first figure on the overview.",
        parts=[part] if plan else [],
        done_when=["The overview says Worth now"] if plan else [],
        problems=[],
        confidence=0.8,
    )


def engineer(page):
    return dict(decision="done", summary="Renamed it.", how_to_check="Open the overview.", confidence=0.8)


def qa_engineer(page):
    tests = [{"what": point, "passed": True, "seen": "It does."} for point in page["done_when"]]
    return dict(decision="pass", summary="It works.", tests=tests, problems=[], confidence=0.8)


def security_engineer(page):
    judged = [
        {"point": p["point"], "weakness": False, "why": "The test found no way to abuse it."}
        for p in page["points"]
    ]
    return dict(decision="pass", summary="Nothing to abuse.", judged=judged, problems=[], confidence=0.7)


def security_auditor(page):
    return dict(summary="Read the money path. Nothing real.", findings=[], confidence=0.6)


def ml_engineer(page):
    return dict(decision="propose", experiment=1, summary="It foresees calm and wild days.", confidence=0.6)


def model_validator(page):
    return dict(
        decision="accept", reason="It holds in every year.", weaknesses=["Few stocks."], confidence=0.6
    )


def signal_scout(page):
    inbox = [
        {"id": m["id"], "topic": "question", "in_short": "Asks why.", "needs_reply": m["kind"] == "reply"}
        for m in page["inbox"]
    ]
    ideas = [
        {"signal": p["signal"], "why": "A fresh purchase."}
        for p in page["purchases_by_others"]
        if p["can_be_copied"] == "yes"
    ]
    watch = [
        {"leader": k["leader"], "watch": True, "why": "x"}
        for k in page["leaders"]
        if "cannot" not in k["verdict"]
    ]
    return dict(summary="Quiet.", inbox=inbox, ideas=ideas[:3], leaders=watch, confidence=0.6)


def community_manager(page):
    posts = [
        {
            "post": p["post"],
            "title": "How it went" if p["kind"] == "strategy" else None,
            "words": "The desk followed its plan.",
        }
        for p in page["posts"]
    ]
    return dict(posts=posts, confidence=0.6)


def compliance(page):
    reviews = [
        {"post": p["post"], "decision": "approve", "reason": "It says no more."} for p in page["posts"]
    ]
    return dict(reviews=reviews, confidence=0.6)


def stock_scout(page):
    options = [
        {"symbol": s["symbol"], "why": "It rises steadily.", "wait_for": "A fall to the 50-day average."}
        for s in page["stocks"][:3]
    ]
    return dict(summary="Many rise together.", options=options, confidence=0.5)


def stock_critic(page):
    reviews = [
        {
            "symbol": o["symbol"],
            "decision": "drop" if i == 1 else "keep",
            "against": "It has already risen a lot.",
        }
        for i, o in enumerate(page["options"])
    ]
    return dict(reviews=reviews, confidence=0.6)


def sim_trader(page):
    buys = [{"symbol": c["symbol"], "why": "It rises steadily."} for c in page["candidates"][:2]]
    sells = [{"symbol": h["symbol"], "why": "Its reason is gone."} for h in page["holds"][:1]]
    return dict(summary="Buys two that rise.", buys=buys, sells=sells, confidence=0.5)


def sim_checker(page):
    reviews = [
        {"symbol": c["symbol"], "decision": "drop" if i else "keep", "against": "It has already risen a lot."}
        for i, c in enumerate(page["choices"])
    ]
    return dict(reviews=reviews, confidence=0.6)


def trade_reviewer(page):
    reviews = [
        {
            "symbol": t["symbol"],
            "decision": "keep",
            "rests_on": [t["changed"][0]["id"]],
            "why": "The order that led to the purchase still stands.",
            "wrong_if": "It closes below its 50-day average.",
        }
        for t in page["trades"]
    ]
    return dict(summary="The reason for buying still holds.", reviews=reviews, confidence=0.6)


RENAME = dict(path="web/dashboard/overview.js", old='text: "Equity"', new='text: "Worth now"')
BUSY = {  # what an agent does between reading its page and handing in
    "web-engineer": ("replace_text", RENAME),
    "qa-engineer": ("open_page", dict(page="index.html", phone=False)),
}
TRADERS = (  # the order of a cycle in which the economy is not looked at and no trade has closed
    "ceo technicals fundamentals news quant bull bear research-head portfolio-manager cro cio "
    "execution-trader"
).split()
GOOD = {
    "tech-lead": tech_lead,
    "web-engineer": engineer,
    "platform-engineer": engineer,
    "qa-engineer": qa_engineer,
    "security-engineer": security_engineer,
    "security-auditor": security_auditor,
    "ceo": ceo,
    "technicals": lambda page: chart_view(page["indicators"]),
    "fundamentals": fundamentals,
    "news": news,
    "quant": quant,
    "macro": macro,
    "bull": debater,
    "bear": debater,
    "trade-ops": trade_ops,
    "performance-coach": coach,
    "research-head": research_head,
    "portfolio-manager": portfolio_manager,
    "cro": review,
    "cio": review,
    "execution-trader": execution_trader,
    "ml-engineer": ml_engineer,
    "model-validator": model_validator,
    "signal-scout": signal_scout,
    "community-manager": community_manager,
    "compliance": compliance,
    "stock-scout": stock_scout,
    "stock-critic": stock_critic,
    "sim-trader": sim_trader,
    "sim-checker": sim_checker,
    "trade-reviewer": trade_reviewer,
}


def answer(role, page, **changes):
    return ENDING | GOOD[role](page) | changes


def joined(parts):
    """A page that came in parts, as one. The same key in the next part goes on where the last one stopped."""
    page = {}
    for part in parts:
        for key, value in part.items():
            goes_on = key in page and key not in ("page", "of", "next") and "_goes_on_in" not in key
            page[key] = page[key] + value if goes_on else value
    return page


def read(desk, task):
    """Everything an agent has to read, one look for each part."""
    tool = desk.tasks[task].material.must_read
    parts = [desk.look(task, tool)]
    while parts[-1].get("page", 1) < parts[-1].get("of", 1):
        parts.append(desk.look(task, tool, {"page": len(parts) + 1}))
    return joined(parts)


def work(desk, order, **changes):
    """Do one agent's task the way an agent does it: read the page, then hand in an answer."""
    role, task = order["agent"], order["task_id"]
    assert re.match(rf"Task {task}: ", order["message"])
    page = read(desk, task)
    return desk.submit(task, role, answer(role, page, **changes))


def role_of(body):
    """Which agent this request is from, by the tool it was given to hand its work in. None: the manager."""
    names = {tool["name"].removeprefix("mcp__desk__") for tool in body["tools"]}
    return next((r for r in GOOD if f"submit_{r.replace('-', '_')}" in names and "Agent" not in names), None)


def agent_script(body, number=0):
    """What the stand-in model says as any of the agents: read the page, hand in an answer, stop."""
    role, seen = role_of(body), tool_results(body)
    if not seen:
        names = [t["name"] for t in body["tools"]]
        return [call(next(n for n in names if "__get_" in n and "recent" not in n), task_id=task_id(body))]
    parts = [json.loads(seen[0])]
    of = parts[0].get("of", 1)
    if len(seen) < of:
        return [call("mcp__desk__get_change", task_id=task_id(body), page=len(seen) + 1)]
    parts += [json.loads(more) for more in seen[1:of]]
    busy = (
        [call("mcp__desk__" + BUSY[role][0], task_id=task_id(body), **BUSY[role][1])] if role in BUSY else []
    )
    if len(seen) == of and busy:
        return busy
    if len(seen) > of + len(busy):
        return [text("Done.")]
    submit = f"mcp__desk__submit_{role.replace('-', '_')}"
    return [call(submit, task_id=task_id(body), **answer(role, joined(parts)))]


@contextmanager
def running_watch(root, config):
    """The real watch on the real clock, in a thread."""
    watch, stop = Watch(Prices({"IN_NSE": ["DEMO", "DEMOUP"]}), root, config), threading.Event()
    watch.study()
    watch.step()

    def go():
        while not stop.wait(2):
            watch.step()

    thread = threading.Thread(target=go)
    thread.start()
    try:
        yield watch
    finally:
        stop.set()
        thread.join()
