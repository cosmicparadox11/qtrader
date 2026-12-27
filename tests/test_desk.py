"""The desk's own checks, without any model."""

import shutil
from datetime import timedelta
from decimal import Decimal

import pytest
import yaml
from conftest import NOW
from fake_answers import view

from qtrader import db
from qtrader.harness.desk import ABANDONED_AFTER, Desk, Refused
from qtrader.harness.handoff import check_handoff
from qtrader.harness.server import manager_tools
from qtrader.harness.settings import load_agent, load_permissions
from qtrader.paths import CONFIG


@pytest.fixture
def desk(demo):
    config = demo / "config"
    shutil.copytree(CONFIG, config)

    def build(**changes):
        path = config / "permissions.yaml"
        permissions = yaml.safe_load(path.read_text(encoding="utf-8"))
        permissions["roles"]["technicals"] |= changes.pop("role", {})
        path.write_text(yaml.safe_dump(permissions | changes), encoding="utf-8")
        built = Desk(root=demo, config=config, clock=lambda: built.now)
        built.now = NOW
        return built

    return build


def start(desk, symbol="DEMO", market="IN_NSE", run_on="plan"):
    return desk.start_task("technicals", market, symbol, "Give your view.", run_on)


def finish(desk, task, **changes):
    indicators = desk.look(task.id, "get_indicators")["indicators"]
    return desk.submit(task.id, "technicals", view(indicators, **changes))


def rows(table):
    with db.connect() as connection:
        return connection.execute(f"SELECT * FROM desk.{table} ORDER BY id").fetchall()


def problems(desk, path):
    with db.connect() as connection:
        return check_handoff(path, desk.root, desk.now, connection)


def test_a_good_view_becomes_a_registered_handoff(desk):
    desk = desk()
    task = start(desk)
    assert "The data runs to the close on 24 December 2026" in task.brief
    assert finish(desk, task).startswith("Accepted")
    handoff = yaml.safe_load(task.handoff.read_text(encoding="utf-8"))
    assert (handoff["from"], handoff["to"], handoff["status"]) == ("technicals", "research-head", "ready")
    assert problems(desk, task.handoff) == []
    assert desk.result(task.id)["report"]["view"]["trend"] == "sideways"

    [run] = rows("agent_calls")
    assert (run["model"], run["cost_usd"], run["attempts"], run["outcome"]) == (None, None, 1, "ready")
    assert run["tool_calls"] == [{"tool": "get_indicators", "allowed": True}]
    assert run["prompt"] == task.brief and run["system_prompt"].startswith("You are the technical analyst")

    with pytest.raises(Refused, match="closed"):
        desk.submit(task.id, "technicals", {})


def test_editing_a_registered_file_is_noticed(desk):
    desk = desk()
    task = start(desk)
    finish(desk, task)
    original = task.handoff.read_text(encoding="utf-8")
    task.handoff.write_text(original.replace("research-head", "ceo"), encoding="utf-8")
    assert problems(desk, task.handoff) == ["the handoff file was changed after it was registered"]
    assert desk.result(task.id)["status"] == "failed its check"
    task.handoff.write_text(original, encoding="utf-8", newline="\n")
    output = desk.root / f"runs/{task.id}/technicals.json"
    changed = output.read_text(encoding="utf-8").replace("sideways", "up")
    output.write_text(changed, encoding="utf-8", newline="\n")
    assert problems(desk, task.handoff) == ["the output file was changed after it was registered"]
    stranger = task.handoff.with_name("T-2026-0999.technicals.yaml")
    stranger.write_text(original.replace(task.id, "T-2026-0999"), encoding="utf-8")
    assert "the harness never registered this handoff" in problems(desk, stranger)


def test_a_rejected_view_can_be_corrected(desk):
    desk = desk()
    task = start(desk)
    reply = finish(desk, task, summary="It will reach 9,999.99.")
    assert "quotes 9,999.99" in reply and "Tries left: 2" in reply
    assert finish(desk, task).startswith("Accepted")
    [run] = rows("agent_calls")
    assert run["attempts"] == 2
    assert run["problems"] == [["the text quotes 9,999.99, which the tool did not return"]]


def test_three_rejections_block_the_task(desk):
    desk = desk()
    task = start(desk)
    replies = [finish(desk, task, confidence=7) for _ in range(3)]
    assert "for the last time" in replies[-1]
    handoff = yaml.safe_load(task.handoff.read_text(encoding="utf-8"))
    assert (handoff["status"], handoff["to"], handoff["output"]) == ("blocked", "ceo", None)
    assert problems(desk, task.handoff) == []
    with pytest.raises(Refused, match="rejected 3 times"):
        finish(desk, task)


def test_an_answer_without_looking_at_the_indicators_is_rejected(desk):
    desk = desk()
    task = start(desk)
    desk.look(task.id, "get_recent_bars")
    answer = view({"close": 1.0, "sma_20": 1.0, "rsi_14": 1.0})
    assert "without calling get_indicators" in desk.submit(task.id, "technicals", answer)


@pytest.mark.parametrize(
    ("request_", "message"),
    [
        (dict(symbol="NOPE"), "not in the IN_NSE instrument list"),
        (dict(market="US_EQ"), "not in the US_EQ instrument list"),
    ],
)
def test_a_request_that_cannot_work_is_blocked_at_once(desk, request_, message):
    desk = desk()
    task = start(desk, **request_)
    assert task.status == "blocked" and message in task.problem
    assert desk.runs_left("plan") == load_permissions().daily_runs["plan"]  # nothing was used up
    assert rows("agent_calls") == []


def test_old_prices_and_the_halt_file_stop_new_work(desk):
    desk = desk()
    running = start(desk)
    (desk.root / "HALT").touch()
    assert start(desk).problem == "the desk is halted"
    with pytest.raises(Refused, match="halted"):
        desk.look(running.id, "get_indicators")
    (desk.root / "HALT").unlink()
    desk.now = NOW.replace(year=2027, month=1, day=4)
    assert "prices end on 24 Dec 2026" in start(desk).problem


def test_looks_at_the_data_are_limited(desk):
    desk = desk(role={"max_tool_calls": 2})
    task = start(desk)
    desk.look(task.id, "get_indicators")
    desk.look(task.id, "get_recent_bars")
    with pytest.raises(Refused, match="limit of 2 looks"):
        desk.look(task.id, "get_indicators")
    assert [call["allowed"] for call in task.calls] == [True, True, False]


def test_an_agent_started_again_gets_its_own_looks_and_nothing_else(desk):
    desk = desk(role={"max_tool_calls": 2})
    hook = next(t for t in manager_tools(desk, "plan") if t.name == "check_tool_use").run
    task, other = start(desk), start(desk, "DEMOUP")

    def begin(message=task.brief, starts="technicals", agent=""):
        return hook(dict(tool="Agent", agent=agent, starts=starts, message=message))

    seen = task.material.pages["get_indicators"]

    def use_up():
        for page in ("get_indicators", "get_recent_bars"):
            desk.look(task.id, page)
        with pytest.raises(Refused, match="limit of 2 looks"):
            desk.look(task.id, "get_indicators")

    assert begin() == {}
    use_up()
    # None of these starts this task again.
    begin(other.brief)
    begin("Study DEMO")
    begin("${tool_input.prompt}")
    assert begin(starts="ceo") == {}
    assert begin(agent="technicals") != {} and begin(starts="Explore") != {}
    (desk.root / "HALT").touch()
    assert begin() != {}
    (desk.root / "HALT").unlink()
    with pytest.raises(Refused, match="limit of 2 looks"):
        desk.look(task.id, "get_indicators")

    task.attempts = 1  # the first agent was rejected once
    assert begin() == {}
    assert "without calling get_indicators" in desk.submit(task.id, "technicals", view(seen["indicators"]))
    assert task.attempts == 2 and task.status == "running"
    use_up()
    assert len(task.calls) == 7  # nothing is forgotten
    with db.connect() as c:
        [event] = c.execute("SELECT payload FROM audit.events WHERE kind = 'task.started_again'").fetchall()
    assert event["payload"] == {"task": task.id, "role": "technicals", "start": 2}

    began = task.began
    desk.now += timedelta(seconds=task.agent.limits.timeout_seconds + 1)
    begin()
    with pytest.raises(Refused, match="took longer than"):
        desk.look(task.id, "get_indicators")
    assert task.began == began


def test_a_task_belongs_to_one_session_and_one_role(desk):
    desk = desk()
    task = start(desk)
    with pytest.raises(Refused, match="not a task in this session"):
        desk.look("T-2026-0999", "get_indicators")
    with pytest.raises(Refused, match="belongs to technicals"):
        desk.submit(task.id, "risk", {})


def test_runs_per_day_are_limited_and_start_again_the_next_day(desk):
    desk = desk(daily_runs={"plan": 2, "local": 5, "api": 5})
    assert [start(desk).status for _ in range(3)] == ["running", "running", "blocked"]
    assert "limit of 2 agent runs" in start(desk).problem
    assert start(desk, run_on="local").status == "running"  # counted on its own
    desk.now = NOW + timedelta(hours=9)  # 1 am the next day, and the 25th is a holiday
    assert start(desk).status == "running"


def test_the_api_budget_counts_runs_that_are_still_going(desk):
    desk = desk(daily_budget_usd=1.0)
    assert start(desk, run_on="api").status == "running"
    assert "$0.75 in use" in start(desk, run_on="api").problem
    assert start(desk, run_on="plan").status == "running"  # a plan has no price per run


def test_a_slow_run_on_a_plan_is_closed(desk):
    desk = desk()
    task = start(desk)
    desk.now = NOW + timedelta(seconds=601)
    with pytest.raises(Refused, match="longer than 600 seconds"):
        desk.look(task.id, "get_indicators")
    assert task.status == "blocked"


def test_runs_that_were_cut_off_are_closed_later(desk):
    first = desk()
    plan, api = start(first), start(first, run_on="api")
    second = desk()  # as if the computer had been restarted
    second.now = NOW + ABANDONED_AFTER + timedelta(minutes=1)
    start(second)
    for task in (plan, api):
        assert second.result(task.id)["problem"] == "the run was cut off before it answered"
    costs = {row["task_id"]: row["cost_usd"] for row in rows("agent_calls")}
    assert costs == {plan.id: None, api.id: Decimal("0.75")}


def test_agent_file_and_permissions_must_agree(tmp_path):
    shutil.copytree(CONFIG, tmp_path / "config")
    path = tmp_path / "config" / "permissions.yaml"
    original = path.read_text(encoding="utf-8")
    path.write_text(original.replace("mcp__desk__get_recent_bars", "Bash"), encoding="utf-8")
    with pytest.raises(ValueError, match="different tools"):
        load_agent("technicals", config=tmp_path / "config")
    path.write_text(original.replace("max_turns: 12", "max_turns: 50"), encoding="utf-8")
    with pytest.raises(ValueError, match="different turn limits"):
        load_agent("technicals", config=tmp_path / "config")
