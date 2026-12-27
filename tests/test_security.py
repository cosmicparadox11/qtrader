"""The security team: what code checks itself, its review of a change, and its audit of the desk."""

import json
import shutil
from datetime import timedelta

import pytest
from conftest import NOW
from fake_desk import answer, read
from test_changes import SENTINEL, Team, to_risk

from qtrader import db
from qtrader.harness.desk import Desk, Refused
from qtrader.office.door import YOU, Session
from qtrader.paths import CONFIG, DESK, ROOT
from qtrader.security import posture
from qtrader.security.audit import SecurityAudit
from qtrader.security.risky import risky_lines, secrets_in

DANGER = "import subprocess\n\nsubprocess.run(['calc'])\n"
KEY = "sk-ant-" + "a1B2" * 8
LINE = "MOST_ROUNDS = 3"


def no_weakness(path, body=None):
    return {"results": [{} for _ in body["queries"]]}


@pytest.fixture
def team(demo):
    team = Team(demo)
    team.answers["tech-lead"] = to_risk
    team.works["qa-engineer"] = []
    return team


# --- a change ----------------------------------------------------------------


def test_every_risky_line_is_named_whether_it_comes_or_goes():
    changed = {
        "qtrader/a.py": {"before": "if halted:\n    stop()\n", "after": "import subprocess\n    stop()\n"},
        "db/migrations/0099_x.sql": {"before": None, "after": "GRANT ALL ON trade.cash TO qtrader_app;"},
        "tests/test_a.py": {"before": None, "after": "import subprocess"},
        "qtrader/calm.py": {"before": None, "after": "x = 1"},
    }
    found = risky_lines(changed)
    assert [p["point"] for p in found] == [1, 2, 3]
    assert {(p["file"], p["lines"][0][0]) for p in found} == {
        ("qtrader/a.py", "+"), ("qtrader/a.py", "-"), ("db/migrations/0099_x.sql", "+"),
    }  # fmt: skip


def test_the_security_engineer_must_judge_every_risky_line(team):
    team.works["platform-engineer"] = [("write_file", dict(path=SENTINEL, content=DANGER))]
    order = team.ask(stop_before="security-engineer")
    assert team.row()["status"] == "securing"
    team.answers["security-engineer"] = {"judged": []}
    team.do(order)
    assert "rejected" in team.said.lower() and "point" in team.said
    real = lambda page: [{"point": p["point"], "weakness": True, "why": "It starts any program."}  # noqa: E731
                         for p in page["points"]]  # fmt: skip
    team.answers["security-engineer"] = lambda page: {"judged": real(page)}
    team.do(order)
    assert "the decision is fail" in team.said


def test_a_weakness_goes_back_and_the_tech_lead_never_sees_it_before(team):
    fault = {"file": SENTINEL, "problem": "It starts a program."}

    def build(team, page):
        assert page["sent_back_because"] in ([], [fault])
        text = "# calm\n" if page["sent_back_because"] else DANGER
        return [("write_file", dict(path=SENTINEL, content=text))]

    def judge(page):
        bad = {p["point"] for p in page["points"] if p["it"] == "starts another program"}
        judged = [{"point": p["point"], "weakness": p["point"] in bad, "why": "I followed it to the end."}
                  for p in page["points"]]  # fmt: skip
        return {"judged": judged} | ({"decision": "fail", "problems": [fault]} if bad else {})

    team.works["platform-engineer"], team.answers["security-engineer"] = build, judge
    report = team.ask("Halt sooner")
    assert (report["status"], report["rounds"]) == ("waiting person", 2)
    first = ["tech-lead", "platform-engineer", "qa-engineer", "security-engineer"]
    assert team.asked == [*first, *first[1:], "tech-lead"]


def test_a_secret_in_a_change_stops_the_engineer_and_is_not_repeated(team):
    text = f'KEY = "{KEY}"\n'
    team.works["platform-engineer"] = [("write_file", dict(path=SENTINEL, content=text))]
    team.do(team.ask(stop_before="platform-engineer"))
    assert "holds an Anthropic key" in team.said and KEY not in team.said
    assert secrets_in("a.py", "token = os.environ.get('AI_TRADER_TOKEN')") == []


# --- what code checks itself --------------------------------------------------


# A release may test a copy of the project without these two files, and the checks need them. A stand-in is
# used only where the real file is missing.
STAND_INS = {
    ".gitignore": ".env\nsecrets/\n",
    "docker-compose.yml": 'services:\n  db:\n    image: postgres\n    ports: ["127.0.0.1:5432:5432"]\n',
}


@pytest.fixture
def copy(demo, tmp_path):
    """The parts of the project that the checks read, free to be broken."""
    for folder in ("qtrader", "web", "config", "desk", "db"):
        shutil.copytree(
            ROOT / folder,
            tmp_path / "p" / folder,
            ignore=shutil.ignore_patterns("__pycache__", "*.local.json"),
        )
    shutil.copy(ROOT / "uv.lock", tmp_path / "p" / "uv.lock")
    for name, stand_in in STAND_INS.items():
        if (ROOT / name).is_file():
            shutil.copy(ROOT / name, tmp_path / "p" / name)
        else:
            (tmp_path / "p" / name).write_text(stand_in, "utf-8")
    return tmp_path / "p"


def look(copy, ask=no_weakness):
    with db.connect() as connection:
        found = posture.look(connection, copy, copy / "desk", copy / "config", ask)
    return [c["passed"] for c in found], " ".join(c["seen"] for c in found)


def test_the_desk_passes_its_own_checks(copy):
    passed, seen = look(copy)
    assert all(passed), seen


def edit(path, old, new):
    text = path.read_text("utf-8")
    assert old in text
    path.write_text(text.replace(old, new), "utf-8")


def test_each_check_fails_when_its_protection_is_gone(copy, monkeypatch):
    edit(copy / "uv.lock", 'hash = "sha256:', 'was = "sha256:')
    (copy / "config" / "extra.yaml").write_text(f"key: {KEY}\n", "utf-8")
    edit(copy / "desk/.claude/settings.json", '"onFailure": "block"', '"onFailure": "continue"')
    edit(copy / "desk/.claude/agents/ceo.md", "tools: ", "tools: Bash, ")
    edit(copy / "docker-compose.yml", "127.0.0.1:5432", "5432")
    (copy / "web/dashboard/x.js").write_text("fetch('https://example.com')", "utf-8")
    monkeypatch.setattr(
        "qtrader.office.door.Door.who", lambda self, token: Session(YOU, NOW + timedelta(days=1))
    )
    with db.connect() as connection:
        db.record_event(connection, "door", "door.wrong_key", {})
    passed, seen = look(copy)
    assert passed == [True, False, False, False, False, True, False, True, False, False, False], seen
    assert "/index.html answers 200" in seen and "tried a wrong key" in seen
    assert KEY not in seen


def test_the_agents_role_is_checked_against_the_real_database(url):
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(url, row_factory=dict_row) as owner:
        assert posture._rights(owner)[0]
        owner.execute("GRANT UPDATE (amount) ON trade.cash TO qtrader_app")
        assert posture._rights(owner) == (False, "the agents' role has UPDATE on trade.cash")
        owner.rollback()


def test_a_known_weakness_is_named_and_silence_is_never_a_pass(copy):
    def ask(path, body=None):
        if body:
            assert set(body) == {"queries"} and set(body["queries"][0]) == {"package", "version"}
            return {"results": [{"vulns": [{"id": "X-1"}]}] + [{} for _ in body["queries"][1:]]}
        name = posture.packages(copy)[0]["name"]
        ranges = [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "9.9"}]}]
        return {"summary": "Bad", "affected": [{"package": {"name": name}, "ranges": ranges}]}

    passed, seen = posture._known_weaknesses(copy, ask)
    assert passed is False and "Bad (X-1" in seen and "fixed in 9.9" in seen

    def silent(path, body=None):
        raise OSError("no network")

    for broken in (silent, lambda path, body=None: {}, lambda path, body=None: {"results": []}):
        assert posture._known_weaknesses(copy, broken)[0] is None


# --- the audit -----------------------------------------------------------------

FINDING = {
    "title": "A change gets three tries", "file": "qtrader/changes/flow.py", "line": LINE, "severity": "low",
    "abuse": "An agent could try three times.", "fix": "Allow two.",
}  # fmt: skip


class Audit:
    def __init__(self, root, ask=no_weakness, code=ROOT):
        self.desk = Desk(root=root, config=CONFIG, clock=lambda: NOW)
        self.audit = SecurityAudit(self.desk, code, ask)

    def do(self, order, opens=(), **changes):
        task, role = order["task_id"], order["agent"]
        page = read(self.desk, task)
        for path in opens:
            self.desk.look(task, "read_code", {"path": path})
        return page, self.desk.submit(task, role, answer(role, page, **changes))


READ = ("qtrader/changes/flow.py", "qtrader/watch.py", "qtrader/db.py")


def test_an_audit_ends_with_what_could_not_be_disproved(demo):
    office = Audit(demo)
    [order] = office.audit.start("plan")["agents"]
    assert order["agent"] == "security-auditor"
    other = FINDING | {"title": "Another", "severity": "high"}
    page, said = office.do(order, findings=[FINDING])
    assert len(page["checked_by_code"]) == 11
    assert "at least 3 files" in said and "read the file" in said
    _, said = office.do(order, READ, findings=[FINDING | {"line": "I made this up"}])
    assert "copied exactly" in said
    office.do(order, findings=[FINDING, other])

    [order] = office.audit.next()["agents"]
    assert order["agent"] == "security-engineer"
    judged = [{"point": n, "weakness": n == 2, "why": "I followed the code to the end."} for n in (1, 2)]
    page, _ = office.do(order, decision="fail", judged=judged)
    assert page["stage"] == "audit"
    report = office.audit.next()["report"]
    assert report["status"] == "done" and report["files_read"] == 3
    assert [f["title"] for f in report["findings"]] == ["Another"]
    assert [f["title"] for f in report["disproved"]] == [FINDING["title"]]

    [order] = office.audit.start("plan")["agents"]  # the next one is told where the last one looked
    page, _ = office.do(order)
    assert page["read_in_the_last_audits"] == sorted(READ)


def test_an_audit_without_findings_ends_at_once_and_keeps_what_code_found(demo, copy):
    def ask(path, body=None):
        raise OSError("no network")

    office = Audit(demo, ask, copy)
    [order] = office.audit.start("plan")["agents"]
    office.do(order, READ)
    report = office.audit.next()["report"]
    assert report["status"] == "done" and report["findings"] == []
    assert [c["passed"] for c in report["could_not_be_checked"]] == [None]
    assert "known weakness" in json.dumps(report["could_not_be_checked"])


def test_a_new_window_goes_on_with_the_audit_and_two_cannot_run_at_once(demo):
    first = Audit(demo)
    [order] = first.audit.start("plan")["agents"]
    with pytest.raises(Refused, match="another window"):
        Audit(demo).audit.start("plan")
    first.do(order, READ, findings=[FINDING])
    first.audit._let_go()
    [order] = Audit(demo).audit.start("plan")["agents"]
    assert order["agent"] == "security-engineer"


def test_the_security_team_can_only_read(demo):
    from qtrader.harness.settings import load_agent

    for role in ("security-engineer", "security-auditor"):
        tools = {
            t.removeprefix("mcp__desk__") for t in load_agent(role, DESK / ".claude/agents").limits.tools
        }
        assert {t for t in tools if not t.startswith(("get_", "read_", "search_", "submit_"))} == set()
