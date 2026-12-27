"""The company behind the website: reports climb it from the bottom, and nobody sees above their rank."""

import json
import re
from datetime import timedelta

import psycopg
import pytest
import yaml
from conftest import NOW
from starlette.testclient import TestClient

from qtrader import db
from qtrader.dashboard.server import COOKIE, PAGES, build
from qtrader.harness.settings import load_permissions
from qtrader.office import reports
from qtrader.office.company import YOU, Company, load_company
from qtrader.office.door import MOST_NOTES, end_pass, hashed, make_pass
from qtrader.paths import CONFIG, ROOT
from qtrader.security import posture

COMPANY = load_company()


class Building:
    """The website of a quiet desk, with the clock in the test's hands."""

    def __init__(self, root):
        self.root, self.now = root, NOW
        self.site, _ = build(8700, root, CONFIG, ROOT, lambda: self.now)
        self.site_app = self.site.app()

    def visitor(self, key=None):
        web = TestClient(self.site_app, base_url="http://127.0.0.1:8700")
        if key is not None:
            web.get(f"/enter?key={key}", follow_redirects=False)
        return web

    def you(self):
        return self.visitor(self.site.door.key)

    def guest(self, role, days=7):
        number, key = make_pass(CONFIG, role, "A friend", days, self.now)
        return number, self.visitor(key)

    def collect(self):
        return reports.collect(self.root, CONFIG, self.now)


@pytest.fixture
def building(demo):
    return Building(demo)


def briefs(viewer):
    with db.connect(role=reports.DOOR) as c:
        if viewer is not None:
            reports.looking_as(c, viewer)
        return {r["role"] for r in c.execute("SELECT role FROM office.briefs").fetchall()}


def events(kind):
    with db.connect() as c:
        return c.execute("SELECT payload FROM audit.events WHERE kind = %s ORDER BY id", (kind,)).fetchall()


# --- the chart ----------------------------------------------------------------


def test_everybody_has_a_place_and_the_ranks_follow_from_it():
    assert set(COMPANY.staff) == set(load_permissions().roles)
    assert COMPANY.below(YOU) == set(COMPANY.staff)
    ranks = {
        r: COMPANY.rank(r) for r in (YOU, "ceo", "cio", "research-head", "technicals", "model-validator")
    }
    assert list(ranks.values()) == [1, 2, 3, 4, 5, 5]
    order = COMPANY.from_the_bottom()
    assert sorted(order) == sorted(COMPANY.staff)
    assert all(order.index(r) < order.index(e.boss) for r, e in COMPANY.staff.items() if e.boss != YOU)
    assert set(COMPANY.pages) == set(PAGES)


def test_a_boss_may_open_whatever_somebody_below_may_open():
    for role in COMPANY.staff:
        for page in PAGES:
            if COMPANY.may_open(role, page):
                boss = COMPANY.staff[role].boss
                assert boss == YOU or COMPANY.may_open(boss, page), (role, page)


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda c: c["staff"]["cio"].update(boss="technicals"), "does not report to you"),
        (lambda c: c["staff"]["cio"].update(boss="nobody"), "does not report to you"),
        (lambda c: c["staff"]["cio"].update(boss="you"), "nobody else, reports to you"),
        (lambda c: c["pages"].update(risk=["the-intern"]), "does not work here"),
        (lambda c: c["parts"].update({"vault.keys": ["ceo"]}), "is not on a page"),
        (lambda c: c.update(pass_days=400), "less than or equal to 90"),
    ],
)
def test_a_chart_that_makes_no_sense_is_refused(change, why):
    chart = yaml.safe_load((CONFIG / "company.yaml").read_text("utf-8"))
    change(chart)
    with pytest.raises(ValueError, match=why):
        Company.model_validate(chart)


def test_an_agent_without_a_place_stops_the_website(tmp_path):
    for name in ("company.yaml", "permissions.yaml"):
        (tmp_path / name).write_bytes((CONFIG / name).read_bytes())
    chart = yaml.safe_load((tmp_path / "company.yaml").read_text("utf-8"))
    del chart["staff"]["quant"]
    chart["pages"]["models"].remove("quant")
    (tmp_path / "company.yaml").write_text(yaml.safe_dump(chart), "utf-8")
    with pytest.raises(ValueError, match="quant"):
        load_company(tmp_path)


# --- reports ------------------------------------------------------------------


def own(*concerns, runs=0):
    return {
        "headline": "Did it",
        "figures": [],
        "concerns": [reports.concern(level, level, "agents") for level in concerns],
        "runs": {"runs": runs, "failed": 0, "first_try": runs, "working": 0},
        "said": None,
    }


def stored(role, report):
    return {"id": 1, "role": role} | report


def test_less_is_passed_on_at_every_step():
    worker = reports.together("technicals", own("note", "warning", "you", runs=3), [])
    head = reports.together("research-head", own("note", runs=2), [stored("technicals", worker)])
    cio = reports.together("cio", own(), [stored("research-head", head)])
    ceo = reports.together("ceo", own(), [stored("cio", cio)])

    def told(report):
        return [(c["from"], c["level"]) for c in report["content"]["concerns"]]

    assert set(told(head)) == {
        ("technicals", "note"), ("technicals", "warning"), ("technicals", "you"), ("research-head", "note"),
    }  # fmt: skip
    assert set(told(cio)) == {("technicals", "warning"), ("technicals", "you"), ("research-head", "note")}
    assert set(told(ceo)) == {("technicals", "warning"), ("technicals", "you")}
    assert ceo["content"]["kept_below"] == 2 and ceo["state"] == "needs_you"
    assert ceo["content"]["team"]["people"] == 4 and ceo["content"]["team"]["runs"] == 5


def test_reports_are_stored_once_and_name_what_they_were_made_from(building):
    assert building.collect() == len(COMPANY.staff)
    assert building.collect() == 0  # nothing happened, so nothing is said twice
    with db.connect(role=reports.DOOR) as c:
        reports.looking_as(c, YOU)
        rows = {r["role"]: r for r in c.execute("SELECT * FROM office.briefs").fetchall()}
    for role, row in rows.items():
        assert row["made_from"] == [rows[r]["id"] for r in COMPANY.reports(role)]
        assert row["at"] == NOW
    ops = rows["trade-ops"]["content"]["concerns"][0]
    assert ops["level"] == "warning" and "watch is not running" in ops["text"]
    assert ops in rows["ceo"]["content"]["concerns"]


def test_words_by_strangers_never_leave_through_a_report(building):
    facts_of = {"output": {"summary": "a stranger wrote this"}, "step": None, "finished_at": NOW}
    with db.connect() as c:
        facts = reports.Facts(c, building.root, CONFIG, NOW)
        for role in ("signal-scout", "community-manager"):
            assert facts._said(role, facts_of) is None
        assert facts._said("news", facts_of)["text"] == "a stranger wrote this"


def test_a_report_can_only_be_added(building):
    building.collect()
    with pytest.raises(psycopg.Error, match="can only be added to"), psycopg.connect(db.database_url()) as c:
        c.execute("UPDATE office.briefs SET headline = 'all is well'")


# --- the database checks the rank as well ---------------------------------------


def test_the_database_hands_out_reports_by_rank(building):
    building.collect()
    assert briefs(YOU) == set(COMPANY.staff)
    for role in COMPANY.staff:
        assert briefs(role) == {role} | COMPANY.below(role)
    for nobody in (None, "", "stranger", "You", "ceo "):
        assert briefs(nobody) == set()


@pytest.mark.parametrize("table", ["briefs", "passes", "staff"])
def test_the_agents_role_cannot_read_the_office(building, table):
    with pytest.raises(psycopg.errors.InsufficientPrivilege), db.connect() as c:
        c.execute(f"SELECT * FROM office.{table}")


@pytest.mark.parametrize(
    "command",
    [
        "INSERT INTO trade.cash (at, kind, amount) VALUES (now(), 'start', 1)",
        "UPDATE trade.tickets SET status = 'approved'",
        "SELECT * FROM trade.equity",
        "UPDATE office.passes SET role = 'ceo'",
        "UPDATE office.passes SET expires_at = now() + interval '9 years'",
        "DELETE FROM office.briefs",
        "INSERT INTO audit.events VALUES (1, now(), 'x', 'x', '{}', '', '')",
    ],
)
def test_the_door_can_touch_nothing_else(building, command):
    with pytest.raises(psycopg.errors.InsufficientPrivilege), db.connect(role=reports.DOOR) as c:
        c.execute(command)


# --- the door -------------------------------------------------------------------


def every_address():
    files = [f"/{p.name}" for p in (ROOT / "web" / "dashboard").iterdir()]
    return ["/", *files, *(f"/api/{p}" for p in PAGES), "/api/agents/ceo", "/api/runs/C-2026-0001"]


def test_nothing_opens_without_a_key(building):
    for web in (building.visitor(), building.visitor("guess"), building.visitor("")):
        for path in every_address():
            reply = web.get(path)
            assert reply.status_code == 403, path
            said = re.sub(r'nonce="[^"]*"', "", reply.text)  # random letters can spell anything
            assert "ceo" not in said.lower()
    forged = building.visitor()
    forged.cookies.set(COOKIE, building.site.door.key)  # the key itself is no session
    assert forged.get("/api/overview").status_code == 403


def test_the_link_from_the_terminal_shows_you_everything(building):
    building.collect()
    web = building.you()
    for page in PAGES:
        reply = web.get(f"/api/{page}")
        assert reply.status_code == 200, reply.text
        assert reply.json()["desk"]["viewer"]["rank"] == 1
        assert None not in [reply.json()["page"].get(k, 0) for k in ("money", "funnel", "passes", "inbox")]
    assert web.get("/api/overview").json()["desk"]["controls"].endswith(":8701/")
    cookie = building.visitor().get(f"/enter?key={building.site.door.key}", follow_redirects=False)
    said = cookie.headers["set-cookie"].lower()
    assert "httponly" in said and "samesite=strict" in said and "key" not in cookie.headers["location"]


def test_the_browsers_own_key_works_once_and_not_for_long(building, monkeypatch):
    key = building.site.door.first_key()
    assert building.visitor(key).get("/api/overview").status_code == 200
    assert building.visitor(key).get("/api/overview").status_code == 403
    late = building.site.door.first_key()
    from qtrader.office import door

    real = door.time.monotonic
    monkeypatch.setattr(door.time, "monotonic", lambda: real() + 61)
    assert building.visitor(late).get("/api/overview").status_code == 403


@pytest.mark.parametrize("role", list(COMPANY.staff))
def test_every_rank_gets_its_own_pages_and_nothing_above(building, role):
    building.collect()
    _, web = building.guest(role)
    allowed = {role} | COMPANY.below(role)
    for page in PAGES:
        reply = web.get(f"/api/{page}")
        assert reply.status_code == (200 if COMPANY.may_open(role, page) else 403), page
        if reply.status_code == 200:
            assert reply.json()["desk"]["controls"] == ""  # the buttons are yours alone
            assert page in reply.json()["desk"]["viewer"]["pages"]
    home = web.get("/api/overview").json()["page"]
    assert set(home["briefs"]) == allowed
    assert (home["money"] is not None) == COMPANY.may_see(role, "overview.money")
    team = web.get("/api/agents").json()["page"]
    assert {a["role"] for a in team["agents"]} == allowed
    for other in COMPANY.staff:
        assert web.get(f"/api/agents/{other}").status_code == (200 if other in allowed else 403), other
        seen = web.get(f"/api/overview?as={other}").status_code
        assert seen == (200 if other in allowed else 403), other
    assert web.get("/api/overview?as=you").status_code == 403


def test_some_things_are_for_you_and_one_agent_alone(building):
    ceo, scout = building.guest("ceo")[1], building.guest("signal-scout")[1]
    assert ceo.get("/api/community").json()["page"]["inbox"] is None
    assert scout.get("/api/community").json()["page"]["inbox"] == []
    assert ceo.get("/api/community?as=signal-scout").json()["page"]["inbox"] is None
    assert ceo.get("/api/security").json()["page"]["passes"] is None
    assert len(building.you().get("/api/security").json()["page"]["passes"]) == 2


def test_looking_through_somebody_elses_eyes_shows_exactly_what_they_see(building):
    building.collect()
    _, web = building.guest("research-head")
    theirs, yours = (
        web.get("/api/overview").json(),
        building.you().get("/api/overview?as=research-head").json(),
    )
    assert theirs["page"] == yours["page"]
    assert yours["desk"]["viewer"]["role"] == "research-head"
    assert yours["desk"]["viewer"]["signed_in_as"] == YOU
    assert building.you().get("/api/approvals?as=research-head").status_code == 403


def test_a_pass_can_be_ended_and_runs_out(building):
    number, web = building.guest("ceo", days=2)
    assert web.get("/api/risk").status_code == 200
    end_pass(number, NOW)
    assert web.get("/api/risk").status_code == 403 and web.get("/").status_code == 403
    _, other = building.guest("ceo", days=1)
    building.now += timedelta(days=1, seconds=1)
    assert other.get("/api/risk").status_code == 403
    you = building.you()
    building.now += timedelta(hours=COMPANY.signed_in_hours, seconds=1)
    assert you.get("/api/risk").status_code == 403
    with pytest.raises(LookupError):
        end_pass(number, NOW)


def test_a_pass_keeps_no_key_and_has_limits(building):
    _, key = make_pass(CONFIG, "ceo", "A friend", 7, NOW)
    with db.connect(role=reports.DOOR) as c:
        row = c.execute("SELECT * FROM office.passes").fetchone()
    assert key not in json.dumps(row, default=str) and row["key_sha256"] == hashed(key)
    assert key not in json.dumps(events("door.pass_made"))
    for role, name, days in (
        ("you", "x", 1),
        ("boss", "x", 1),
        ("ceo", " ", 1),
        ("ceo", "x", 0),
        ("ceo", "x", 31),
    ):
        with pytest.raises(ValueError):
            make_pass(CONFIG, role, name, days, NOW)


def test_the_security_team_hears_of_every_visitor(building):
    building.visitor("guess")
    _, web = building.guest("news")
    web.get("/api/risk")
    assert events("door.wrong_key") == [{"payload": {}}]
    assert events("door.above_rank") == [{"payload": {"role": "news", "about": "risk"}}]
    with db.connect() as c:
        assert not posture._visitors(c)[0]
        now = c.execute("SELECT now() AS n").fetchone()["n"]
    building.now = now
    building.collect()
    with db.connect(role=reports.DOOR) as c:
        reports.looking_as(c, YOU)
        guard = reports.newest(c, ["security-engineer", "ceo"])
    texts = [x["text"] for x in guard["security-engineer"]["content"]["concerns"]]
    assert any("wrong key" in t for t in texts) and any("above its rank" in t for t in texts)
    assert any("wrong key" in x["text"] for x in guard["ceo"]["content"]["concerns"])


def test_nobody_can_flood_the_audit_trail(building):
    for _ in range(MOST_NOTES + 15):
        building.visitor("guess")
    assert len(events("door.wrong_key")) == MOST_NOTES


def test_another_site_on_this_computer_gets_nothing(building):
    web = building.you()
    for site in ("same-site", "cross-site"):
        assert web.get("/api/overview", headers={"sec-fetch-site": site}).status_code == 403
    assert web.get("/api/overview", headers={"sec-fetch-site": "same-origin"}).status_code == 200


# --- live -----------------------------------------------------------------------


def test_a_page_waits_for_news_and_gets_it_at_once(building, monkeypatch):
    from qtrader.dashboard import server

    monkeypatch.setattr(server, "LOOK_EVERY", 0.05)
    monkeypatch.setattr(server, "LONGEST_WAIT", 0.4)
    building.collect()
    web = building.you()
    first = web.get("/api/risk").json()
    assert web.get(f"/api/risk?seen={first['tag']}").json() == {"same": True, "tag": first["tag"]}
    (building.root / "HALT").touch()
    news = web.get(f"/api/risk?seen={first['tag']}").json()
    assert news["tag"] != first["tag"] and news["desk"]["halts"] == ["the kill switch is on"]


def test_a_pass_that_ends_while_a_page_waits_gets_no_more(building, monkeypatch):
    from qtrader.dashboard import server

    monkeypatch.setattr(server, "LOOK_EVERY", 0.02)
    number, web = building.guest("cro")
    tag = web.get("/api/risk").json()["tag"]
    real, calls = building.site.door.who, []

    def who(token):
        calls.append(1)
        if len(calls) == 3:
            end_pass(number, NOW)
        return real(token)

    monkeypatch.setattr(building.site.door, "who", who)
    assert web.get(f"/api/risk?seen={tag}").status_code == 403


def test_the_safety_check_notices_a_door_that_stands_open(monkeypatch):
    assert posture._door(ROOT, CONFIG)[0]
    from qtrader.office.door import Door, Session

    monkeypatch.setattr(Door, "who", lambda self, token: Session("news", NOW + timedelta(days=1)))
    passed, seen = posture._door(ROOT, CONFIG)
    assert not passed and "answers 200" in seen
