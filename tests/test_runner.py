"""Local models and the API: the real Claude Agent SDK against a stand-in on this computer."""

import asyncio
import json
import shutil
import time
from datetime import UTC, datetime
from decimal import Decimal

import pytest
import yaml
from claude_agent_sdk import HookMatcher
from conftest import NOW, add_demo
from fake_answers import LOOK, good_script, submit
from fake_api import FakeClaude, call, text
from fake_desk import agent_script, running_watch

from qtrader import db
from qtrader.graph.replay import replay
from qtrader.harness.desk import Desk
from qtrader.harness.guard import Guard
from qtrader.harness.runner import NotReady, Runner
from qtrader.harness.settings import load_agent
from qtrader.paths import CONFIG


@pytest.fixture
def run(demo, monkeypatch):
    """run(script) has technicals answer from that script. It returns the result and the stand-in model."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    config = demo / "config"
    shutil.copytree(CONFIG, config)

    def change(name, edit):
        path = config / name
        content = yaml.safe_load(path.read_text(encoding="utf-8"))
        edit(content)
        path.write_text(yaml.safe_dump(content), encoding="utf-8")

    def go(script, run_on="api", model="tiny", installed=("tiny:latest",), context=16384, **limits):
        change("permissions.yaml", lambda c: c["roles"]["technicals"].update(limits))
        with FakeClaude(script, installed, context) as fake:
            monkeypatch.setenv("ANTHROPIC_BASE_URL", fake.url)
            change("models.yaml", lambda c: c["local"].update(url=fake.url, model=model))
            runner = Runner(Desk(root=demo, config=config, clock=lambda: NOW))
            result = asyncio.run(runner.run("technicals", "IN_NSE", "DEMO", "Give your view.", run_on))
        return result, fake

    return go


def runs():
    with db.connect() as connection:
        return connection.execute("SELECT * FROM desk.agent_calls ORDER BY id").fetchall()


def test_the_api_path(run):
    result, fake = run(good_script)
    assert (result.status, result.attempts) == ("ready", 1)
    # The model was offered the agent's own tools and nothing that touches files, the shell or the web.
    offered = {tool["name"] for tool in fake.requests[0]["tools"]}
    assert offered - {"DeferredToolPlaceholder"} == set(load_agent("technicals").limits.tools)
    assert fake.requests[0]["model"] == "claude-opus-5-6"
    [row] = runs()
    assert row["cost_usd"] == result.cost_usd == Decimal("0.024")  # 3 calls at 1,000 in and 200 out
    assert row["model"] == "claude-opus-5-6"


def test_a_local_model_is_free_and_never_sees_your_sign_in(run, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a-key-that-must-stay-here")
    result, fake = run(good_script, "local")
    assert (result.status, result.cost_usd) == ("ready", 0)
    assert (fake.requests[0]["model"], fake.requests[0]["max_tokens"]) == ("tiny", 4096)
    assert fake.requests[0].get("thinking", {"type": "disabled"}) == {"type": "disabled"}
    assert fake.sign_ins == {"Bearer ollama"}
    [row] = runs()
    assert (row["model"], row["cost_usd"]) == ("tiny", 0)


def test_a_local_model_is_held_to_the_same_checks(run):
    result, _ = run(lambda b, n: good_script(b, n) if n == 1 else submit(b, confidence=7), "local")
    assert result.status == "blocked" and "rejected 3 times" in result.problem


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        (dict(model=""), "Installed: tiny:latest"),
        (dict(model="big"), "ollama pull big"),
        (dict(context=4096), "holds only 4096 tokens"),
    ],
)
def test_a_missing_local_model_is_explained(run, changes, message):
    with pytest.raises(NotReady, match=message):
        run(good_script, "local", **changes)


def test_no_key_no_api_run(run, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    with pytest.raises(NotReady, match="ANTHROPIC_API_KEY"):
        run(good_script)


def test_a_model_that_stops_early_is_reminded(run):
    def script(body, number):
        return [text("I think it goes up.")] if number == 1 else good_script(body, number - 1)

    result, fake = run(script)
    assert result.status == "ready"
    assert "Hand it in with your submit tool" in json.dumps(fake.requests[1]["messages"])


def test_an_agent_that_overspends_is_stopped(run):
    result, _ = run(good_script, budget_usd=0.005)
    assert result.status == "blocked" and "error_max_budget_usd" in result.problem
    assert runs()[0]["cost_usd"] > 0


def test_a_slow_model_is_cut_off_and_its_budget_counted(run):
    def script(body, number):
        time.sleep(8)
        return good_script(body, number)

    result, _ = run(script, timeout_seconds=4)
    assert "longer than 4 seconds" in result.problem
    assert runs()[0]["cost_usd"] == Decimal("0.75")


# --- whole cycles ------------------------------------------------------------


def test_the_watch_starts_a_cycle_by_itself(url, tmp_path):
    """The schedule starts a program of its own, which runs all nine agents on a local model."""
    add_demo(url, datetime.now(UTC))
    config = tmp_path / "config"
    shutil.copytree(CONFIG, config)
    slot = "2026-12-28 08:45"
    with FakeClaude(agent_script, ("tiny:latest",)) as fake, running_watch(tmp_path, config) as watch:
        models = yaml.safe_load((config / "models.yaml").read_text(encoding="utf-8"))
        models["run_on"] = "local"
        models["local"].update(url=fake.url, model="tiny")
        (config / "models.yaml").write_text(yaml.safe_dump(models), encoding="utf-8")
        program = watch.schedule._start(slot)
        code = program.wait(timeout=100)
    log = watch.schedule._log(slot).read_text(encoding="utf-8")
    assert code == 0, log
    with db.connect() as connection:
        [cycle] = connection.execute("SELECT * FROM desk.cycles").fetchall()
        orders = connection.execute("SELECT * FROM trade.orders").fetchall()
        models = connection.execute("SELECT DISTINCT model, cost_usd FROM desk.agent_calls").fetchall()
    assert (cycle["slot"], cycle["run_on"], cycle["status"]) == (slot, "local", "done")
    assert cycle["report"]["outcomes"]["DEMOUP"]["result"] == "order queued", log
    assert len(orders) == 1
    assert models == [{"model": "tiny", "cost_usd": 0}]
    assert {found for _, found in replay(cycle["id"], tmp_path)} == {"ok"}


# --- the guard -------------------------------------------------------------


@pytest.fixture
def looks(monkeypatch):
    """Counts how often our tool really ran, whatever anyone claims."""
    seen, real = [], Desk.look

    def look(self, task_id, *rest):
        seen.append(self.tasks[task_id].symbol)
        return real(self, task_id, *rest)

    monkeypatch.setattr(Desk, "look", look)
    return seen


def crash(self, tool):
    raise RuntimeError("guard crashed")


def test_a_crashed_guard_blocks_the_call(run, looks, monkeypatch):
    monkeypatch.setattr(Guard, "refuse", crash)
    result, _ = run(good_script)
    assert (looks, result.status) == ([], "blocked")


def test_without_our_setting_a_crashed_guard_would_let_the_call_through(run, looks, monkeypatch):
    """The control: it proves the test above passes because of on_failure, not by luck."""
    monkeypatch.setattr(Guard, "refuse", crash)
    monkeypatch.setattr(Guard, "hooks", lambda self: {"PreToolUse": [HookMatcher(hooks=[self], timeout=10)]})
    run(good_script)
    assert looks == ["DEMO"]


def test_a_guard_that_hangs_blocks_the_call(run, looks, monkeypatch):
    async def hang(self, data, tool_use_id, context):
        await asyncio.sleep(30)
        return {}

    monkeypatch.setattr(Guard, "__call__", hang)
    monkeypatch.setattr(Guard, "timeout", 1.0)
    result, _ = run(good_script, timeout_seconds=20)
    assert (looks, result.status) == ([], "blocked")


def test_the_guard_refuses_other_tools_and_a_halted_desk(run, tmp_path):
    guard = Guard(load_agent("technicals").limits, tmp_path / "HALT")
    assert "not on this agent's list" in guard.refuse("mcp__broker__place_order")
    assert guard.refuse(LOOK) is None
    (tmp_path / "HALT").touch()
    assert guard.refuse(LOOK) == "the desk is halted"

    (tmp_path / "HALT").unlink()
    result, _ = run(lambda b, n: [call("Bash", command="dir")] if n == 1 else good_script(b, n - 1))
    assert result.status == "ready"  # the shell was refused, and the agent went on with its own tools
