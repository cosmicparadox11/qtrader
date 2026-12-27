"""Changes by the tech team: the real rules, working copy, browser and release, with stand-in agents."""

import json
import re
import shutil
from datetime import datetime, timedelta

import pytest
from conftest import NOW
from fake_desk import RENAME, answer, joined, read
from floor import IST

from qtrader import db
from qtrader.changes import browser, checks, release
from qtrader.changes.files import live_names
from qtrader.changes.flow import ChangeDesk
from qtrader.dashboard.controls import release_by_person
from qtrader.harness.desk import Desk, Refused
from qtrader.harness.settings import load_permissions
from qtrader.markets import load_market
from qtrader.paths import CONFIG, ROOT

TRADING = datetime(2026, 12, 28, 11, 0, tzinfo=IST)
OVERVIEW, SENTINEL = "web/dashboard/overview.js", "qtrader/risk/sentinel.py"
MARK = "# checked twice\n"


class Team:
    """The tech team on a copy of the code, with the clock in the test's hands."""

    def __init__(self, root, now=NOW):
        self.root, self.now, self.code = root, now, root / "code"
        for folder in ("web", "qtrader"):
            shutil.copytree(ROOT / folder, self.code / folder, ignore=shutil.ignore_patterns("__pycache__"))
        self.answers, self.works, self.asked = {}, {}, []
        self.works["web-engineer"] = [("replace_text", RENAME)]
        self.works["platform-engineer"] = [("write_file", dict(path=SENTINEL, content=MARK))]
        self.works["qa-engineer"] = [("open_page", dict(page="index.html", phone=False))]
        self.open_window()

    def open_window(self):
        if hasattr(self, "changes"):
            self.changes._release_hold()
        self.desk = Desk(root=self.root, config=CONFIG, clock=lambda: self.now)
        self.changes = ChangeDesk(self.desk, self.code)

    def do(self, order):
        role, task = order["agent"], order["task_id"]
        self.asked.append(role)
        page = read(self.desk, task)
        works = self.works.get(role, [])
        for tool, arguments in works(self, page) if callable(works) else works:
            self.last = self.desk.look(task, tool, arguments)
        changes = self.answers.get(role, {})
        changes = changes(page) if callable(changes) else changes
        said = self.desk.submit(task, role, answer(role, page, **changes))
        self.said = said
        return said

    def ask(self, request="Call the equity what it is worth now", stop_before=None):
        step = self.changes.start(request, "plan")
        while "agents" in step:
            [order] = step["agents"]
            if order["agent"] == stop_before:
                return order
            self.do(order)
            step = self.changes.next()
        return step["report"]

    def live(self, path=OVERVIEW):
        return (self.code / path).read_text("utf-8")

    def row(self):
        with db.connect() as c:
            return c.execute("SELECT * FROM ops.changes ORDER BY id DESC LIMIT 1").fetchone()

    def events(self):
        with db.connect() as c:
            rows = c.execute(
                "SELECT kind FROM audit.events WHERE kind LIKE 'change.%' ORDER BY id"
            ).fetchall()
        return [r["kind"].removeprefix("change.") for r in rows]


@pytest.fixture
def team(demo):
    return Team(demo)


def to_risk(page):
    """The lead gives the work to the platform engineer."""
    if page["stage"] == "review":
        return {}
    part = {"engineer": "platform-engineer", "task": "Halt at 1%.", "files": [SENTINEL]}
    return {"parts": [part], "done_when": ["The halt comes at 1%"]}


def ask_for_risk(team):
    team.answers["tech-lead"] = to_risk
    team.works["qa-engineer"] = []
    return team.ask("Halt after losing 1% in a day")


def test_a_change_reaches_the_dashboard_after_tests_and_both_reviews(team):
    before = team.live()
    order = team.ask(stop_before="qa-engineer")
    assert team.live() == before and team.row()["status"] == "testing"
    team.do(order)
    assert "Worth now" in team.last["text"] and (team.root / team.last["picture"]).stat().st_size > 5000
    for status in ("securing", "reviewing"):
        order = team.changes.next()["agents"][0]
        assert team.row()["status"] == status
        team.do(order)
    assert team.live() == before
    report = team.changes.next()["report"]
    assert report["status"] == "released", report
    assert team.asked == ["tech-lead", "web-engineer", "qa-engineer", "security-engineer", "tech-lead"]
    assert team.live() == before.replace(RENAME["old"], RENAME["new"])
    assert team.events() == [
        "asked",
        "building",
        "testing",
        "securing",
        "reviewing",
        "waiting_close",
        "released",
    ]
    assert team.row()["released_by"] == "team"

    with db.connect() as c:
        release.roll_back(c, report["change"], team.code, team.now)
    assert team.live() == before


def test_a_change_to_risk_code_waits_for_the_person(team):
    before = team.live(SENTINEL)
    report = ask_for_risk(team)
    assert report["status"] == "waiting person" and "only the user can release it" in report["next"]
    market, change = load_market("IN_NSE"), report["change"]
    for _ in range(2):
        assert release.release_due(team.code, market, team.now) == []
        with db.connect() as c, pytest.raises(release.CannotRelease, match="only you"):
            release.release(c, change, team.code, "team", team.now)
        with db.connect() as c:  # even if its row were wrong, its files decide
            c.execute("UPDATE ops.changes SET status = 'waiting_close'")
            c.rollback()
    assert team.live(SENTINEL) == before
    with db.connect() as c:
        release.release(c, change, team.code, "person", team.now)
    assert team.live(SENTINEL) == MARK
    assert team.row()["released_by"] == "person"


def test_a_row_that_was_tampered_with_does_not_let_the_team_release_risk_code(team):
    before = team.live(SENTINEL)
    ask_for_risk(team)
    with db.connect() as c:
        c.execute("UPDATE ops.changes SET status = 'waiting_close'")
    [note] = release.release_due(team.code, load_market("IN_NSE"), team.now)
    assert "only you can release" in note
    assert team.live(SENTINEL) == before and team.row()["status"] == "stopped"


def test_while_the_market_is_open_a_page_waits_for_the_close(team):
    team.now = TRADING
    before, market = team.live(), load_market("IN_NSE")
    assert team.ask()["status"] == "waiting close", team.row()["problem"]
    assert release.release_due(team.code, market, TRADING) == [] and team.live() == before
    release.release_due(team.code, market, TRADING.replace(hour=18))
    assert "Worth now" in team.live() and team.row()["status"] == "released"


@pytest.mark.parametrize(
    "role, path",
    [
        ("web-engineer", "qtrader/dashboard/controls.py"),
        ("web-engineer", "web/public/index.html"),
        ("web-engineer", "web/dashboard/data.json"),
        ("web-engineer", "web/dashboard/../../qtrader/watch.py"),
        ("web-engineer", "web/dashboard/App.js"),
        ("web-engineer", "web/dashboard/.hidden.js"),
        ("web-engineer", "web/dashboard/con.js"),
        ("web-engineer", "web\\dashboard\\new.js"),
        ("platform-engineer", "config/risk.yaml"),
        ("platform-engineer", "config/permissions.yaml"),
        ("platform-engineer", "config/mandate.yaml"),
        ("platform-engineer", "desk/.claude/settings.json"),
        ("platform-engineer", "desk/.claude/agents/ceo.md"),
        ("platform-engineer", "C:/Windows/x.py"),
        ("platform-engineer", "../x.py"),
        ("platform-engineer", ".env"),
        ("platform-engineer", "db/migrations/0001_foundation.sql"),
        ("platform-engineer", "db/migrations/new.sql"),
    ],
)
def test_nobody_writes_outside_their_folders(team, role, path):
    shutil.copytree(ROOT / "db", team.code / "db")
    if role == "platform-engineer":
        team.answers["tech-lead"] = to_risk
    order = team.ask(stop_before=role)
    with pytest.raises(Refused):
        team.desk.look(order["task_id"], "write_file", dict(path=path, content="x"))
    with db.connect() as c:
        assert c.execute("SELECT * FROM ops.change_files").fetchall() == []


def test_the_team_cannot_read_secrets(team):
    (team.code / ".env").write_text("UPSTOX_TOKEN=very-secret", "utf-8")
    (team.code / "runs").mkdir()
    (team.code / "runs" / "key.md").write_text("very-secret", "utf-8")
    task = team.ask(stop_before="web-engineer")["task_id"]
    for path in (".env", "runs/key.md", "web/../.env", "qtrader/../.env", str(team.code / ".env")):
        with pytest.raises(Refused, match="not a file this team can see"):
            team.desk.look(task, "read_code", dict(path=path))
    assert team.desk.look(task, "search_code", dict(text="very-secret"))["found"] == 0
    assert team.desk.look(task, "search_code", dict(text='TEXT: "equity"'))["hits"][0]["path"] == OVERVIEW


@pytest.mark.parametrize(
    "new, why",
    [
        ("text: missing", "missing is not defined"),
        ('text: "Equity", title: fetch("https://evil.example/")', "names an address outside"),
        ('text: document.cookie, x: "Equity"', "stores something in the browser"),
        ('text: "Equity" }, el("p", { text: "x".repeat(4000) }), { a: 1', "wide on a 390 screen"),
    ],
)
def test_a_broken_page_goes_straight_back_to_the_engineer(team, new, why):
    team.works["web-engineer"] = [("replace_text", RENAME | {"new": new})]
    team.do(team.ask(stop_before="web-engineer"))
    assert "rejected" in team.said.lower() and why in team.said, team.said


def test_what_the_tester_finds_goes_back_to_whoever_can_fix_it(team):
    fault = {"file": OVERVIEW, "problem": "It says Worth new."}
    typo = RENAME | {"new": 'text: "Worth new"'}

    def build(team, page):
        if not page["sent_back_because"]:
            return [("replace_text", typo)]
        assert page["sent_back_because"] == [fault]
        return [("replace_text", dict(path=OVERVIEW, old="Worth new", new="Worth now"))]

    def judge(page):
        if "Worth new" not in page["diff"]:
            return {}
        failed = [{"what": "x", "passed": False, "seen": "x"}]
        return {"decision": "fail", "tests": failed, "problems": [fault]}

    team.works["web-engineer"], team.answers["qa-engineer"] = build, judge
    report = team.ask()
    assert (report["status"], report["rounds"]) == ("released", 2)
    assert "Worth now" in team.live() and "Worth new" not in team.live()


def test_after_three_rounds_it_stops_and_nothing_changes(team):
    before, number = team.live(), iter(range(10))
    fault = {"file": OVERVIEW, "problem": "Still wrong."}
    team.works["web-engineer"] = lambda team, page: [
        ("write_file", dict(path="web/dashboard/extra.js", content=f"// {next(number)}\n"))
    ]
    team.answers["tech-lead"] = lambda page: (
        {} if page["stage"] == "plan" else {"decision": "send_back", "problems": [fault]}
    )
    report = team.ask()
    assert report["status"] == "stopped" and "Still wrong" in report["problem"]
    assert team.asked.count("web-engineer") == 3
    assert team.live() == before and not (team.code / "web/dashboard/extra.js").exists()


def test_a_new_window_goes_on_where_the_last_one_stopped(team):
    team.ask(stop_before="qa-engineer")
    with pytest.raises(Refused, match="not finished"):
        team.open_window()
        team.ask("Something else")
    team.open_window()
    report = team.ask(None)
    assert report["status"] == "released", report
    assert team.asked == ["tech-lead", "web-engineer", "qa-engineer", "security-engineer", "tech-lead"]


def test_two_windows_cannot_work_on_changes_at_once(team):
    team.ask(stop_before="web-engineer")
    other = ChangeDesk(Desk(root=team.root, config=CONFIG, clock=lambda: team.now), team.code)
    with pytest.raises(Refused, match="another window"):
        other.start(None, "plan")


def test_a_file_that_changed_in_the_meantime_is_never_overwritten(team):
    team.now = TRADING
    team.ask()
    (team.code / OVERVIEW).write_text("// yours", "utf-8")
    [note] = release.release_due(team.code, load_market("IN_NSE"), TRADING + timedelta(hours=7))
    assert "changed by something else" in note
    assert team.live() == "// yours" and team.row()["status"] == "stopped"


def test_the_lead_may_refuse_and_the_person_may_drop_it(team):
    team.answers["tech-lead"] = {
        "decision": "refuse",
        "parts": [],
        "done_when": [],
        "reason": "It hides losses.",
    }
    report = team.ask("Do not show losses")
    assert (report["status"], report["problem"], team.asked) == ("refused", "It hides losses.", ["tech-lead"])
    team.answers.clear()
    team.ask("Another", stop_before="web-engineer")
    with db.connect() as c:
        release.refuse(c, team.row()["id"], team.now)
    assert team.changes.next()["report"]["status"] == "refused"


def test_the_tester_has_to_look_and_nobody_accepts_what_is_broken(team):
    team.works["qa-engineer"] = []
    team.do(team.ask(stop_before="qa-engineer"))
    assert "open the pages" in team.said


def long_change(team):
    """The engineer also writes a file so long that one reply cannot carry the change."""
    lines = "".join(f'// {n:04d} a note that nobody needs, "quoted" and long enough\n' for n in range(560))
    more = ("write_file", dict(path="web/dashboard/extra.js", content=lines))
    team.works["web-engineer"] = [("replace_text", RENAME), more]
    return lines


@pytest.mark.parametrize("role", ["qa-engineer", "security-engineer", "tech-lead"])
def test_a_long_change_comes_in_pages_that_can_be_read_whole(team, role):
    lines = long_change(team)
    order = team.ask(stop_before="qa-engineer")
    while order["agent"] != role:
        team.do(order)
        [order] = team.changes.next()["agents"]
    task = order["task_id"]
    first = team.desk.look(task, "get_change")
    parts = [first] + [team.desk.look(task, "get_change", {"page": n}) for n in range(2, first["of"] + 1)]
    assert len(parts) > 1 and all(len(json.dumps(p, ensure_ascii=False)) <= 30_000 for p in parts)
    assert list(first)[:6] == ["page", "of", "next", "request", "parts", "done_when"]
    assert "page 2" in first["next"] and "last" in parts[-1]["next"]
    whole = team.desk.tasks[task].material.pages["get_change"]
    seen = joined(parts)
    assert {k: seen[k] for k in whole} == whole
    assert all(f"+{line}" in whole["diff"] for line in lines.splitlines())
    [middle] = [p for p in parts if "diff_goes_on_in" in p][:1]
    assert middle["diff_goes_on_in"] == "web/dashboard/extra.js"
    with pytest.raises(Refused, match="has no page 99"):
        team.desk.look(task, "get_change", {"page": 99})


def test_nobody_judges_a_change_they_read_only_in_part(team):
    long_change(team)
    order = team.ask(stop_before="qa-engineer")
    task, desk = order["task_id"], team.desk
    page = desk.look(task, "get_change")
    desk.look(task, "open_page", dict(page="index.html", phone=False))
    said = desk.submit(task, "qa-engineer", answer("qa-engineer", page))
    assert "you have not read page 2" in said
    team.do(order)
    assert team.said.startswith("Accepted")


def test_a_short_change_is_one_reply_with_what_was_asked_first(team):
    order = team.ask(stop_before="web-engineer")
    assert list(team.desk.tasks[order["task_id"]].material.parts("get_work")[0])
    lead = next(t for t in team.desk.tasks.values() if t.agent.role == "tech-lead")
    [plan] = lead.material.parts("get_change")
    assert list(plan)[:2] == ["request", "stage"] and "of" not in plan


def small_project(team, test):
    """A project with one test, so that running all of its tests is quick."""
    shutil.rmtree(team.code)
    (team.code / "qtrader").mkdir(parents=True)
    (team.code / "qtrader" / "__init__.py").write_text("", "utf-8")
    (team.code / "tests").mkdir()
    (team.code / "pyproject.toml").write_text("[tool.pytest.ini_options]\npythonpath = ['.']\n", "utf-8")
    (team.code / "tests" / "test_it.py").write_text(test, "utf-8")


@pytest.mark.parametrize("wanted, released", [(2, True), (3, False)])
def test_code_is_released_only_if_every_test_passes_with_it(team, wanted, released):
    small_project(team, f"def test_it():\n    from qtrader.sums import two\n    assert two() == {wanted}\n")
    code = "def two():\n    return 2\n"
    team.works["platform-engineer"] = [("write_file", dict(path="qtrader/sums.py", content=code))]
    change = ask_for_risk(team)["change"]
    if released:
        assert "Restart" in release_by_person(change, team.code, team.now)
    else:
        with pytest.raises(release.CannotRelease, match="tests fail"):
            release_by_person(change, team.code, team.now)
    assert (team.code / "qtrader" / "sums.py").exists() == released
    assert team.row()["status"] == ("released" if released else "waiting_person")


def test_the_release_copy_has_what_the_security_tests_read_and_no_secrets(team):
    small_project(
        team,
        "from pathlib import Path\n\n\ndef test_it():\n"
        "    assert Path('.gitignore').is_file() and Path('docker-compose.yml').is_file()\n"
        "    assert not Path('.env').exists()\n",
    )
    for name in (".gitignore", "docker-compose.yml", ".env"):
        (team.code / name).write_text("", "utf-8")
    code = "def two():\n    return 2\n"
    team.works["platform-engineer"] = [("write_file", dict(path="qtrader/sums.py", content=code))]
    change = ask_for_risk(team)["change"]
    assert "Restart" in release_by_person(change, team.code, team.now)
    assert team.row()["status"] == "released"


# --- the second try of the browser ----------------------------------------------


def browser_that_says(monkeypatch, *answers):
    """A browser that gives these answers in turn: the problems of the page, or None for no answer."""
    calls, left = [], iter(answers)

    def _open(address, *rest):
        calls.append(address)
        problems = next(left)
        page = {"page": "index.html", "width": 1280, "problems": problems, "text": "x"}
        return f'<pre id="out" hidden>{"" if problems is None else json.dumps([page])}</pre>'

    monkeypatch.setattr(browser, "_open", _open)
    return calls


def look_at_index():
    [seen] = browser._look("http://x", [("index.html", 1280)])
    return seen.problems


def test_a_browser_without_an_answer_is_asked_once_more(monkeypatch):
    calls = browser_that_says(monkeypatch, None, [])
    assert look_at_index() == [] and len(calls) == 2


def test_a_browser_that_never_answers_is_an_error_after_two_tries(monkeypatch):
    calls = browser_that_says(monkeypatch, None, None, [])
    with pytest.raises(browser.NoBrowser, match="gave no answer"):
        look_at_index()
    assert len(calls) == 2


def test_a_real_problem_of_a_page_is_reported_from_the_first_try(monkeypatch):
    calls = browser_that_says(monkeypatch, ["it is empty"], [])
    assert look_at_index() == ["it is empty"] and len(calls) == 1


def test_a_page_that_does_not_open_twice_is_still_reported(monkeypatch):
    calls = browser_that_says(monkeypatch, ["it did not open"], ["it did not open"], [])
    assert look_at_index() == ["it did not open"] and len(calls) == 2


def test_only_engineers_can_write():
    writers = {"write_file", "replace_text", "delete_file"}
    for name, role in load_permissions().roles.items():
        has = writers & {tool.removeprefix("mcp__desk__") for tool in role.tools}
        assert bool(has) == (name in ("web-engineer", "platform-engineer")), name


@pytest.mark.parametrize(
    "path, text",
    [
        ("web/dashboard/x.html", '<iframe src="/"></iframe>'),
        ("web/dashboard/x.html", "<script>go()</script>"),
        ("web/dashboard/x.html", '<p onclick="go()">x</p>'),
        ("web/dashboard/x.js", "box.innerHTML = text;"),
        ("web/dashboard/x.js", 'new WebSocket("/x")'),
        ("web/dashboard/x.js", "location.href = other;"),
        ("web/dashboard/style.css", "a { background: url(//evil.example/x) }"),
        ("qtrader/x.py", "def x(:"),
        ("config/markets/x.yaml", "a: [1"),
    ],
)
def test_code_finds_what_a_page_may_not_do(path, text):
    assert checks.check_file(path, text)


def test_our_own_files_are_all_readable():
    names = live_names(ROOT)
    assert SENTINEL in names and OVERVIEW in names
    assert not [n for n in names if re.search(r"\.env|runs/|desk/|\.data", n)]
