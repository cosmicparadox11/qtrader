"""What the stand-in model says in tests."""

import json
import re

from fake_api import call, text

LOOK = "mcp__desk__get_indicators"
SUBMIT = "mcp__desk__submit_technicals"


def tool_results(body):
    """What tools returned, as the model sees it, oldest first."""
    found = []
    for message in body["messages"]:
        for block in message["content"] if isinstance(message["content"], list) else []:
            if block["type"] == "tool_result":
                content = block["content"]
                found.append(
                    content if isinstance(content, str) else "".join(c.get("text", "") for c in content)
                )
    return found


def view(indicators, **changes):
    readings = [{"name": n, "value": indicators[n], "meaning": "x"} for n in ("close", "sma_20", "rsi_14")]
    answer = dict(
        status="ready",
        trend="sideways",
        summary="Price is inside its recent range.",
        readings=readings,
        support=[],
        resistance=[],
        invalidation="A close outside the range.",
        confidence=0.5,
        open_questions=[],
    )
    return answer | changes


def task_id(body):
    return re.search(r"T-\d{4}-\d+", json.dumps(body["messages"])).group(0)


def look(body):
    return [call(LOOK, task_id=task_id(body))]


def submit(body, **changes):
    looked = [json.loads(r) for r in tool_results(body) if '"indicators"' in r]
    indicators = looked[0]["indicators"] if looked else {"close": 1.0, "sma_20": 1.0, "rsi_14": 1.0}
    return [call(SUBMIT, task_id=task_id(body), **view(indicators, **changes))]


def good_script(body, number):
    return look(body) if number == 1 else submit(body) if number == 2 else [text("Done.")]
