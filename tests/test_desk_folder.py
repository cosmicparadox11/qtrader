"""The desk folder as people use it: the real Claude Code, its real settings, and a stand-in model."""

import json
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import claude_agent_sdk
import pytest
import yaml
from conftest import add_demo
from fake_answers import good_script, task_id, tool_results
from fake_api import FakeClaude, call, text
from fake_desk import RENAME, TRADERS, agent_script, answer, joined, role_of, running_watch

from qtrader import db
from qtrader.changes.release import release_due
from qtrader.graph.replay import replay
from qtrader.harness.desk import Desk
from qtrader.harness.guard import refusal
from qtrader.harness.server import manager_tools
from qtrader.harness.settings import load_permissions
from qtrader.markets import load_market
from qtrader.paths import CONFIG, DESK, ROOT

CLAUDE = shutil.which("claude", path=Path(claude_agent_sdk.__file__).parent / "_bundled")


def ask(folder, script, tmp_path, prompt="Study DEMO", **env):
    """Ask Claude Code something in `folder`, with settings of its own so that yours are not touched."""
    home = tmp_path / "claude"
    home.mkdir()
    trusted = {path.as_posix(): {"hasTrustDialogAccepted": True} for path in (ROOT, folder)}
    (home / ".claude.json").write_text(
        json.dumps({"hasCompletedOnboarding": True, "projects": trusted}), encoding="utf-8"
    )
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC"))}
    with FakeClaude(script) as fake:
        fake.wanted = lambda body: bool(body.get("tools"))
        clean |= {
            "ANTHROPIC_API_KEY": "not-a-real-key",
            "ANTHROPIC_BASE_URL": fake.url,
            "CLAUDE_CONFIG_DIR": str(home),
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        }
        command = [CLAUDE, "-p", prompt]
        subprocess.run(
            command, cwd=folder, env=clean | env, stdin=subprocess.DEVNULL, capture_output=True, timeout=150
        )
    return fake.requests


def test_a_whole_analysis_in_claude_code(url, tmp_path):
    add_demo(url, datetime.now(UTC))  # the desk uses the real clock here
    analyst, manager = [], []

    def script(body, number):
        if "You are the technical analyst" in json.dumps(body["system"]):
            analyst.append(body)
            return good_script(body, len(analyst))
        manager.append(body)
        results = tool_results(body)
        started = json.loads(results[1]) if len(results) > 1 and results[1].startswith("{") else {}
        if len(results) > 1 and not started:
            return [text("Stop.")]  # the task did not start, and the asserts below show why
        steps = [
            # Waits for the desk's tools if they are still starting, as Claude does.
            lambda: call("ToolSearch", query="select:mcp__desk__start_task", max_results=1),
            lambda: call("mcp__desk__start_task", role="technicals", symbol="demo"),
            lambda: call(
                "Agent",
                subagent_type="technicals",
                description="Study DEMO",
                prompt=started["message"],
                run_in_background=False,
            ),
            lambda: call("Bash", command="dir", description="x"),
            lambda: call("mcp__desk__get_indicators", task_id=started["task_id"]),
            lambda: call("Agent", subagent_type="general-purpose", description="x", prompt="x"),
            lambda: call("mcp__desk__get_result", task_id=started["task_id"]),
        ]
        return [steps[len(results)]()] if len(results) < len(steps) else [text("Done.")]

    ask(DESK, script, tmp_path, QTRADER_HOME=str(tmp_path))
    results = tool_results(manager[-1])
    assert len(results) == 7, results
    shell, look, stranger, result = results[3:]
    assert "Bash is disabled" in shell
    assert "not available in the desk folder" in look
    assert "only the desk's own agents" in stranger
    result = json.loads(result)
    assert (result["status"], result["report"]["view"]["trend"]) == ("ready", "sideways")

    agent = {tool["name"] for tool in analyst[0]["tools"]} - {"DeferredToolPlaceholder"}
    assert agent == set(load_permissions().roles["technicals"].tools)
    with db.connect() as connection:
        [task] = connection.execute("SELECT status, run_on FROM desk.tasks").fetchall()
    assert task == {"status": "ready", "run_on": "plan"}


def test_a_whole_cycle_in_claude_code(url, tmp_path):
    """/cycle, with every agent a real Claude Code agent and three of them side by side."""
    add_demo(url, datetime.now(UTC))
    manager, agents = [], []

    def script(body, number):
        if role := role_of(body):
            agents.append(role)
            return agent_script(body)
        manager.append(body)
        results = tool_results(body)
        if not results:
            return [call("ToolSearch", query="select:mcp__desk__start_cycle", max_results=1)]
        if len(results) == 1:
            return [call("mcp__desk__start_cycle")]
        if '"agents"' in results[-1]:
            return [
                call(
                    "Agent",
                    subagent_type=order["agent"],
                    description=order["agent"],
                    prompt=order["message"],
                    run_in_background=False,
                )
                for order in json.loads(results[-1])["agents"]
            ]
        if '"report"' in results[-1] or len(results) > 30:
            return [text("The cycle is over.")]
        return [call("mcp__desk__next_step")]

    with running_watch(tmp_path, CONFIG):
        ask(DESK, script, tmp_path, "/cycle", QTRADER_HOME=str(tmp_path))
    assert "Call `start_cycle`" in json.dumps(manager[0]["messages"])  # the skill was loaded
    last = tool_results(manager[-1])[-1]
    report = json.loads(last)["report"]
    assert report["outcomes"]["DEMOUP"]["result"] == "order queued", last
    assert set(agents) == set(TRADERS)
    with db.connect() as connection:
        rows = connection.execute("SELECT role, status, run_on FROM desk.tasks").fetchall()
        orders = connection.execute("SELECT purpose FROM trade.orders").fetchall()
    assert len(rows) == len(TRADERS) and {(r["status"], r["run_on"]) for r in rows} == {("ready", "plan")}
    assert orders == [{"purpose": "entry"}]
    assert {found for _, found in replay(report["cycle"], tmp_path)} == {"ok"}


def change_manager(body):
    """What the main conversation says while the tech team works on a change."""
    results = tool_results(body)
    if not results:
        return [call("ToolSearch", query="select:mcp__desk__start_change", max_results=1)]
    if len(results) == 1:
        return [call("mcp__desk__start_change", request="Call the equity what it is worth now")]
    if '"agents"' in results[-1]:
        [order] = json.loads(results[-1])["agents"]
        return [
            call(
                "Agent",
                subagent_type=order["agent"],
                description=order["agent"],
                prompt=order["message"],
                run_in_background=False,
            )
        ]
    if '"report"' in results[-1] or len(results) > 16:
        return [text("The change is live.")]
    return [call("mcp__desk__next_change_step")]


def test_a_change_to_the_dashboard_in_claude_code(url, tmp_path):
    """/change, with the whole tech team as real Claude Code agents, on a copy of the code."""
    add_demo(url, datetime.now(UTC))
    for folder in ("qtrader", "web", "config"):
        shutil.copytree(ROOT / folder, tmp_path / folder, ignore=shutil.ignore_patterns("__pycache__"))
    page = tmp_path / "web" / "dashboard" / "overview.js"
    before, manager, agents = page.read_text("utf-8"), [], []

    def script(body, number):
        if role := role_of(body):
            agents.append((role, body))
            return agent_script(body)
        manager.append(body)
        return change_manager(body)

    ask(DESK, script, tmp_path, "/change Call the equity what it is worth now", QTRADER_HOME=str(tmp_path))
    last = tool_results(manager[-1])[-1]
    report = json.loads(last)["report"]
    assert report["status"] in ("released", "waiting close"), last
    order = [role for role, body in agents if not tool_results(body)]
    assert order == ["tech-lead", "web-engineer", "qa-engineer", "security-engineer", "tech-lead"]
    tester = next(body for role, body in reversed(agents) if role == "qa-engineer")
    assert '"image"' in json.dumps(tester["messages"])  # the tester is shown the page itself
    release_due(tmp_path, load_market("IN_NSE"), datetime(2026, 12, 27, 12, tzinfo=UTC))  # a Sunday
    assert page.read_text("utf-8") == before.replace(RENAME["old"], RENAME["new"]) != before
    assert (ROOT / "web" / "dashboard" / "overview.js").read_text("utf-8") == before


def test_a_long_change_whose_tester_gave_up_is_tested_again_in_claude_code(url, tmp_path):
    """The real Claude Code passes every page on whole, and tells the desk that an agent was started again."""
    add_demo(url, datetime.now(UTC))
    for folder in ("qtrader", "web", "config"):
        shutil.copytree(ROOT / folder, tmp_path / folder, ignore=shutil.ignore_patterns("__pycache__"))
    limits = tmp_path / "config" / "permissions.yaml"
    rules = yaml.safe_load(limits.read_text("utf-8"))
    rules["roles"]["qa-engineer"]["max_tool_calls"] = 6  # enough for one tester, not for two
    limits.write_text(yaml.safe_dump(rules), "utf-8")
    long = "".join(f'// {n:04d} a note that nobody needs, "quoted" and long enough\n' for n in range(560))
    manager, testers, replies = [], [], []

    def script(body, number):
        role, seen = role_of(body), tool_results(body)
        if role == "web-engineer" and len(seen) == 1:
            extra = dict(path="web/dashboard/extra.js", content=long)
            return [*agent_script(body), call("mcp__desk__write_file", task_id=task_id(body), **extra)]
        if role == "web-engineer" and len(seen) == 3:
            done = answer(role, json.loads(seen[0]))
            return [call("mcp__desk__submit_web_engineer", task_id=task_id(body), **done)]
        if role == "qa-engineer":
            testers.append(len(seen))
            replies[:] = seen if len(seen) > len(replies) else replies
            step = agent_script(body)
            gives_up = testers.count(0) == 1 and "submit" in json.dumps(step)
            return [text("I could not test it.")] if gives_up else step
        if role:
            return agent_script(body)
        manager.append(body)
        return change_manager(body)

    ask(DESK, script, tmp_path, "/change Call the equity what it is worth now", QTRADER_HOME=str(tmp_path))
    last = tool_results(manager[-1])[-1]
    assert json.loads(last)["report"]["status"] in ("released", "waiting close"), last
    assert testers.count(0) == 2
    parts = [json.loads(r) for r in replies if re.match(r'\{"page": \d', r)]
    assert len(parts) == parts[0]["of"] > 1
    assert all(f"+{line}" in joined(parts)["diff"] for line in long.splitlines())


@pytest.mark.parametrize(("on_failure", "blocked"), [("block", True), ("continue", False)])
def test_if_the_desk_cannot_check_a_tool_it_is_blocked(tmp_path, on_failure, blocked):
    """With the desk's server down, nothing may run. The second case is the control."""
    folder = tmp_path / "desk"
    shutil.copytree(DESK, folder)
    servers = {"mcpServers": {"desk": {"command": "no-such-program", "args": []}}}
    (folder / ".mcp.json").write_text(json.dumps(servers), encoding="utf-8")
    settings = folder / ".claude" / "settings.json"
    content = settings.read_text(encoding="utf-8").replace(
        '"onFailure": "block"', f'"onFailure": "{on_failure}"'
    )
    settings.write_text(content, encoding="utf-8")

    def script(body, number):
        return [text("Done.")] if tool_results(body) else [call("ToolSearch", query="desk", max_results=1)]

    [reply] = tool_results(ask(folder, script, tmp_path)[-1])
    assert ("hook error" in reply) == blocked


@pytest.mark.parametrize(
    ("tool", "agent", "starts", "allowed"),
    [
        ("mcp__desk__start_task", "", "", True),
        ("mcp__desk__next_step", "", "", True),
        ("mcp__desk__next_step", "ceo", "", False),
        ("mcp__desk__next_change_step", "", "", True),
        ("mcp__desk__next_change_step", "tech-lead", "", False),
        ("mcp__desk__next_community_step", "", "", True),
        ("mcp__desk__next_study_step", "", "", True),
        ("mcp__desk__get_feed", "community-manager", "", False),
        ("mcp__desk__get_posts_to_write", "signal-scout", "", False),
        ("mcp__desk__write_file", "qa-engineer", "", False),
        ("mcp__desk__write_file", "ceo", "", False),
        ("mcp__desk__write_file", "", "", False),
        ("mcp__desk__write_file", "web-engineer", "", True),
        ("mcp__desk__submit_cro", "portfolio-manager", "", False),
        ("mcp__desk__try_proposal", "portfolio-manager", "", True),
        ("Agent", "", "technicals", True),
        ("Agent", "", "", False),
        ("Agent", "", "Explore", False),
        ("Bash", "", "", False),
        ("mcp__desk__submit_technicals", "", "", False),
        ("mcp__broker__place_order", "", "", False),
        ("mcp__desk__submit_technicals", "technicals", "", True),
        ("mcp__desk__start_task", "technicals", "", False),
        ("Agent", "technicals", "technicals", False),
        ("WebFetch", "technicals", "", False),
        ("mcp__desk__get_indicators", "stranger", "", False),
    ],
)
def test_who_may_use_what(tool, agent, starts, allowed):
    assert (refusal(load_permissions(), False, tool, agent, starts) is None) == allowed


def test_the_main_conversation_may_use_every_tool_made_for_it():
    named = {f"mcp__desk__{tool.name}" for tool in manager_tools(Desk(), "plan")} - {
        "mcp__desk__check_tool_use"
    }
    assert [t for t in sorted(named) if refusal(load_permissions(), False, t, "", "")] == []


def test_a_halted_desk_starts_no_agents():
    assert refusal(load_permissions(), True, "Agent", "", "technicals") == "the desk is halted"


def test_the_folder_lists_the_same_agents_as_the_permissions():
    roles = set(load_permissions().roles)
    settings = json.loads((DESK / ".claude" / "settings.json").read_text(encoding="utf-8"))
    allowed = " ".join(settings["permissions"]["allow"])
    assert set(re.findall(r"Agent\(([^)]+)\)", allowed)) == roles
    assert {path.stem for path in (DESK / ".claude" / "agents").glob("*.md")} == roles
    for name in ("analyse", "cycle", "change", "study", "community"):
        skill = (DESK / ".claude" / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
        assert yaml.safe_load(skill.split("---\n")[1])["name"] == name
        assert f"Skill({name})" in allowed
