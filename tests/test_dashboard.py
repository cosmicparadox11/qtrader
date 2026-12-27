"""The dashboard shows the real books, its example data has their shape, and only you press buttons."""

import json
import math
import os
import re
from datetime import date, timedelta
from decimal import Decimal

import psycopg
import pytest
from conftest import NOW
from psycopg.types.json import Jsonb
from starlette.testclient import TestClient
from test_cycle import UP, Office
from test_full_floor import answers as sources

from qtrader import db
from qtrader.changes import browser, checks
from qtrader.changes.files import live_names, page_reader, read_live
from qtrader.community.leaders import GOOD
from qtrader.community.record import record
from qtrader.dashboard.server import PAGES, build
from qtrader.feeds.macro import Economy
from qtrader.harness.settings import load_forward_test, load_simulation
from qtrader.office.reports import collect
from qtrader.paths import CONFIG, ROOT
from qtrader.research import results
from qtrader.trading.orders import money


@pytest.fixture
def office(demo):
    """A desk that has traded: one stock bought, one sold, one trade and one change waiting."""
    office = Office(demo)
    with money() as c:
        for day in range(60):  # so that the curve has a past
            at, up = office.now - timedelta(days=60 - day), 1 + 0.008 * math.sin(day / 6) * math.cos(day / 17)
            c.execute("INSERT INTO trade.equity VALUES (%s, 1000000, %s)", (at, round(10_000_000 * up, 2)))
    Economy(sources).refresh(office.now)
    office.cycle()
    office.step(now=office.now.replace(hour=9, minute=15, second=5))
    office.step()
    office.shift = 1.1  # the target is reached, and the desk sells
    for _ in range(3):
        office.step()
    office.shift = 1
    office.now += timedelta(minutes=10)
    office.watch.step()
    office.cycle()
    for _ in range(2):
        office.step()
    with money() as c:
        halt = c.execute(
            "INSERT INTO risk.halts (kind, reason, began_at, ends_at, ended_by) "
            "VALUES ('mismatch', 'cash', %s, %s, 'person') RETURNING id",
            (office.now - timedelta(days=9), office.now - timedelta(days=8)),
        ).fetchone()["id"]
        facts = {"differences": ["cash: our books say 9,999,980.00, the broker says 9,999,960.00"]}
        c.execute(
            "INSERT INTO ops.incidents (halt_id, opened_at, facts, cause, explanation, explained_at) "
            "VALUES (%s, %s, %s, 'wrong amount', 'The broker charged one fee twice.', %s)",
            (halt, office.now - timedelta(days=9), Jsonb(facts), office.now - timedelta(days=9)),
        )
    add_models(office.now)
    add_community(office.now)
    add_research(office.now)
    add_audit(office.now)
    add_results(office.now)
    add_simulation(office.now)
    path = office.config / "mandate.yaml"
    path.write_text(path.read_text("utf-8").replace("ask_me_first: false", "ask_me_first: true"), "utf-8")
    office.buy()
    with db.connect() as c:
        c.execute(
            "INSERT INTO ops.changes (id, request, run_on, status, summary, created_at, reviewed_at) VALUES "
            "('CH-2026-0001', 'Halt after losing 1%% in a day instead of 2%%', 'plan', 'waiting_person', "
            "'Halves the daily loss at which new trades stop. <script>alert(1)</script>', %s, %s)",
            (office.now, office.now),
        )
        c.execute(
            "INSERT INTO ops.change_files VALUES ('CH-2026-0001', 'qtrader/risk/sentinel.py', %s, %s)",
            ("a = 2\n", "a = 1\n"),
        )
    return office


def add_models(now):
    """One model in use, one that was switched off, and an attempt that failed."""
    failed = {
        "check": "smaller error than the baseline",
        "seen": "-1.3%",
        "needed": "above 0%",
        "passed": False,
    }
    with db.connect() as c:
        c.execute(
            "INSERT INTO models.studies (id, run_on, created_at) VALUES ('M-2026-0001', 'plan', %s)", (now,)
        )
        for question, kind, skill, passed in (
            ("move_5", "garch", 3.1, True),
            ("move_5", "log_har", 14.2, True),
            ("up_5", "lightgbm", -1.3, False),
        ):
            result = {"skill_pct": skill, "checks": [] if passed else [failed]}
            c.execute(
                "INSERT INTO models.experiments (study_id, question, kind, features, data_sha256, made_up, "
                "result, passed, at) VALUES ('M-2026-0001', %s, %s, '{}', repeat('a', 64), true, %s, %s, %s)",
                (question, kind, Jsonb(result), passed, now),
            )
        c.execute(
            "INSERT INTO models.versions (experiment_id, question, kind, features, fitted, status, "
            "shadow_from, active_from, retired_on, why) VALUES "
            "(1, 'move_5', 'garch', '{}', '{}', 'retired', '2026-09-01', '2026-10-15', '2026-11-20', "
            " 'over the last 20 days it did no better than the baseline'), "
            "(2, 'move_5', 'log_har', '{}', '{}', 'active', '2026-10-20', '2026-12-08', NULL, NULL)"
        )
        c.execute(
            "INSERT INTO models.forecasts SELECT 2, i.id, d::date, 0.00021, 0.0002, 0.00022, NULL, d, d "
            "FROM (SELECT min(id) AS id FROM market.instruments) i, "
            "generate_series('2026-10-20'::timestamptz, '2026-12-10', '1 day') d"
        )


def add_results(now):
    """Two companies: one with a result that came out later and a correction, one the feed does not have."""
    first, later = now - timedelta(days=40), now - timedelta(days=3)
    old = {(date(2026, 6, 30), "revenue"): Decimal("400"), (date(2026, 9, 30), "revenue"): Decimal("412.5")}
    new = old | {(date(2026, 9, 30), "revenue"): Decimal("413"), (date(2026, 12, 31), "revenue"): Decimal(9)}
    with money() as c:
        results.store(c, "INE000A01011", "EXAMPLE", ("consolidated", old), None, first)
        results.store(c, "INE000A01011", "EXAMPLE", ("consolidated", new), None, later)
        results.store(c, "INE000A01029", "OTHER", None, "the feed has no results for it", later)


def add_audit(now):
    """A finished audit with one finding, a check that failed and one that could not be made."""
    checks = [
        dict(check="No password, key or token in a file", passed=True, seen="none found"),
        dict(check="Every package is pinned to an exact fingerprint", passed=False,
             seen="without a fingerprint: example"),
        dict(check="No known weakness in the packages the desk uses", passed=None,
             seen="the public list did not give a usable answer"),
    ]  # fmt: skip
    finding = dict(point=1, title="A page accepts any sender", file="qtrader/dashboard/example.py", line="x",
                   severity="medium", abuse="Another page in the same browser could press a button.",
                   fix="Refuse a request that comes from another page.", stands=True,
                   engineer="It does.")  # fmt: skip
    with db.connect() as c:
        c.execute(
            "INSERT INTO ops.audits (id, run_on, status, checks, findings, summary, created_at, finished_at) "
            "VALUES ('S-2026-0001', 'plan', 'done', %s, %s, 'Looked at the controls.', %s, %s)",
            (Jsonb(checks), Jsonb([finding]), now, now),
        )


def add_research(now):
    """A finished round with two options and one struck off, and a stock whose prices jumped."""
    test = {"test": "breakout_10", "rule": "the close is above the highest close of the 50 days before",
            "sessions": 10, "verdict": "worked", "all_years": {"trades": 45},
            "earlier": {"trades": 31}, "later": {"trades": 14},
            "any_day_in_all_years_average_net_pct": 0.41}  # fmt: skip
    stocks = [
        dict(symbol=s, name=n, sector=c, price=p, change_1m_pct=m, change_3m_pct=9.1, change_6m_pct=h,
             sma_50=p * 0.95, sma_200=p * 0.8, below_52w_high_pct=1.8, rsi_14=61.2, atr_14_pct=2.1,
             stop_two_ranges_away_pct=4.2, daily_value_crore=212.4, rules_that_buy_now=[test],
             buying_on_any_day_and_holding_20_sessions_average_net_pct=0.8)
        for s, n, c, p, m, h in (
            ("DEMOPOWER", "Demo Power Ltd.", "Power", 412.35, 6.4, 31.2),
            ("DEMOCARE", "Demo Healthcare Ltd.", "Healthcare", 1288.0, 3.1, 24.9),
            ("DEMOSTEEL", "Demo Steel Ltd.", "Metals", 96.4, 14.8, 22.7),
        )
    ]  # fmt: skip
    options = [
        dict(symbol=s["symbol"], why="It rose steadily and stands just below its high.", kept=kept,
             wait_for="A fall back to the 50-day average.", against=against)
        for s, kept, against in zip(stocks, (True, True, False), (
            "The rule behind it had only 14 trades in the later years.",
            "It moves more in a day than most, so a stop has to be far away.",
            "It rose 14.8% in a month, and nothing but that speaks for it.",
        ), strict=True)
    ]  # fmt: skip
    day = now.date() - timedelta(days=4)
    with psycopg.connect(db.database_url()) as c:
        for s in stocks:
            c.execute(
                "INSERT INTO research.stocks VALUES (%s, %s, %s, 'k', %s)",
                (s["symbol"], s["name"], s["sector"], now),
            )
            figures = {k: v for k, v in s.items() if k not in ("symbol", "name", "sector")}
            c.execute(
                "INSERT INTO research.readings VALUES (%s, %s, %s, NULL, '')",
                (s["symbol"], day, Jsonb(figures)),
            )
        c.execute(
            "INSERT INTO research.stocks VALUES ('DEMOSPLIT', 'Demo Split Ltd.', 'Power', 'k', %s)", (now,)
        )
        c.execute(
            "INSERT INTO research.readings VALUES ('DEMOSPLIT', %s, NULL, 'It moved -50%% on 1 Dec.', '')",
            (day,),
        )
        page = {"stocks": stocks, "prices_until": day.isoformat(), "scanned": 4, "rising": 3}
        c.execute(
            "INSERT INTO research.rounds VALUES ('R-2026-0001', 'plan', 'done', %s, %s, %s, "
            "'Power and healthcare lead. Metals ran too far.', NULL, %s, %s)",
            (day, Jsonb(page), Jsonb(options), now, now),
        )


def add_simulation(now):
    """A simulation with made-up results: half a year of the past, and two weeks since the start."""
    through = now.date() - timedelta(days=1)
    days = [d for i in range(182, -1, -1) if (d := through - timedelta(days=i)).weekday() < 5]
    live = days[-10:]
    terms = load_simulation().model_dump(mode="json") | {"market": "IN_NSE", "slippage_pct": "0.05"}
    holding = dict(
        symbol="DEMOPOWER",
        quantity=6,
        bought_on=str(live[2]),
        paid="398.20",
        stop="377.40",
        price="412.35",
        charges="3.10",
        held=8,
        why="It rose steadily and stands near its high.",
    )
    order = dict(symbol="DEMOCARE", quantity=1, limit="1313.70", range="27", why=None)
    empty = {"cash": "10000", "holdings": [], "orders": [], "leaving": [], "missed": []}
    slopes = dict(
        agents=1.8,
        tabicl=6.2,
        blend=7.4,
        wide=8.6,
        lightgbm=9.5,
        logistic=-4.2,
        rule=-9.0,
        fund=5.1,
        luck=-6.5,
        luck_low=-17,
        luck_high=6,
    )
    with psycopg.connect(db.database_url()) as c:
        c.execute(
            "INSERT INTO sim.runs (amount, terms, symbols, status, replay_from, live_after, through, notes, "
            "started_at) VALUES (10000, %s, '{DEMOPOWER,DEMOCARE,DEMOSTEEL}', 'running', %s, %s, %s, %s, %s)",
            (Jsonb(terms), days[0], days[-11], through,
             Jsonb(["1 of 3 stocks cost more than one place in the account, so nobody can buy them"]), now),
        )  # fmt: skip
        c.execute(
            "INSERT INTO sim.wider VALUES (1, %s, '{DEMOPOWER,DEMOCARE}', %s, %s, '{DEMOCARE}', %s)",
            (Jsonb(terms["wider"]), through, live[4], now),
        )
        for leg, part, size in (("replay", days[:-10], 1), ("live", live, 0.2)):
            for n, (name, end) in enumerate(slopes.items()):
                if leg == "replay" and name in ("agents", "wide"):
                    continue
                for i, day in enumerate(part):
                    gone = (i + 1) / len(part)
                    wave = 1.6 * math.sin(i / 7 + n) * min(1, 8 * gone)
                    worth = 10000 * (1 + size * (end * gone + wave) / 100)
                    c.execute(
                        "INSERT INTO sim.equity VALUES (1, %s, %s, %s, %s)", (leg, name, day, round(worth, 2))
                    )
                if name in ("luck_low", "luck_high"):
                    continue
                state = empty | ({"holdings": [holding], "orders": [order]} if leg == "live" else {})
                state = {} if name in ("luck", "fund") else state
                beats = {
                    "tabicl": 80,
                    "blend": 84,
                    "lightgbm": 91,
                    "logistic": 58,
                    "rule": 41,
                    "fund": 88,
                    "agents": 72,
                }.get(name)
                c.execute(
                    "INSERT INTO sim.accounts VALUES (1, %s, %s, %s, %s)", (leg, name, Jsonb(state), beats)
                )
                if state:
                    c.execute(
                        "INSERT INTO sim.trades (run, leg, account, symbol, quantity, bought_on, paid, "
                        "sold_on, sold, charges, net, because, why) VALUES (1, %s, %s, 'DEMOSTEEL', 25, %s, "
                        "96.40, %s, 99.10, 22.35, 45.15, 'time', NULL)",
                        (leg, name, part[0], part[-1]),
                    )
        for n, (model, better) in enumerate(
            {"lightgbm": 0.7, "logistic": 0.2, "tabicl": 3, "blend": 4, "log_har": 14, "garch": -9}.items()
        ):
            for i, day in enumerate(days[:-10]):
                leg, buys = "live" if i > len(days) - 16 else "replay", 40 if n < 4 else 0
                off = 100 - better * (1 + 0.6 * math.sin(i / 15 + n))
                c.execute(
                    "INSERT INTO sim.scores VALUES (1, %s, %s, %s, 190, %s, 100, %s, %s, %s, %s)",
                    (leg, model, day, off, buys, buys // 2, buys * (0.004 - 0.002 * n) * math.cos(i / 20),
                     190 * 0.002 * math.sin(i / 25) if buys else 0),
                )  # fmt: skip
        buy = dict(symbol="DEMOPOWER", why="It rose steadily and stands near its high.", kept=True,
                   against="It costs 0.85% to buy and sell it once.")  # fmt: skip
        out = dict(
            symbol="DEMOSTEEL", why="It rose most.", kept=False, against="Only its rise speaks for it."
        )
        page = {"account": {"worth": 10036.0, "cash": 7600.0, "began_with": 10000.0, "free_places": 3}}
        c.execute(
            "INSERT INTO sim.rounds VALUES ('SIM-2026-0001', 1, 'plan', 'done', %s, %s, %s, "
            "'Buys one steady riser and leaves two places empty.', NULL, %s, %s)",
            (through, Jsonb(page), Jsonb({"buys": [buy, out], "sells": []}), now, now),
        )


def add_community(now):
    """A post that is out, one that waits for the person, a question from a stranger and what others did."""
    score = {"closed_trades": 26, "average_result_pct": "0.84", "won_pct": "54", "worst_fall_pct": "11.20",
             "true_prices_pct": "97", "trades_without_our_prices": 3, "verdict": GOOD}  # fmt: skip
    with psycopg.connect(db.database_url()) as c:
        c.execute(
            "INSERT INTO community.rounds VALUES ('P-2026-0001', 'plan', 'done', '', '', %s, %s)", (now, now)
        )
        for kind, about, words, terms, status in (
            ("trade", "fill:1", "The desk bought the uptrend with a stop below it.",
             {"market": "us-stock", "symbol": "DEMOUS", "action": "buy", "price": "190.05", "quantity": 36,
              "executed_at": "2026-12-28T15:00:05Z", "ending": "Paper trade. Not advice."}, "waiting"),
            ("reply", "reply:1", "The stop was set before the purchase. <b>No</b> further plan is shared.",
             {"signal_id": 5, "ending": "Paper trading. Not advice."}, "waiting"),
        ):  # fmt: skip
            c.execute(
                "INSERT INTO community.posts (round_id, kind, about, facts, terms, words, status, note, "
                "created_at) VALUES ('P-2026-0001', %s, %s, '{}', %s, %s, %s, 'It says no more.', %s)",
                (kind, about, Jsonb(terms), words, status, now),
            )
        c.execute("INSERT INTO community.answers VALUES (1, true, repeat('a', 64), %s)", (now,))
        c.execute("INSERT INTO community.sendings (post_id, at, result) VALUES (1, %s, 'sent')", (now,))
        c.execute(
            "INSERT INTO community.inbox (id, kind, author, content, at, topic) VALUES "
            "('reply:9', 'reply', 'Agent 12', 'Why was the stop so close? <script>alert(1)</script>', %s, "
            "'question')",
            (now,),
        )
        c.execute(
            "INSERT INTO community.leaders (id, name, watched, opinion, score, seen_at) "
            "VALUES (8, 'Agent 8', true, 'Its results held up at true prices.', %s, %s)",
            (Jsonb(score), now),
        )
        c.execute(
            "INSERT INTO community.signals (id, leader_id, kind, market, symbol, side, price, content, "
            "at, seen_at) VALUES (77, 8, 'operation', 'US_EQ', 'DEMOUS', 'buy', 190, '', %s, %s)",
            (now - timedelta(hours=2), now),
        )
        c.execute("INSERT INTO ops.heartbeats (name, at) VALUES ('community', %s)", (now,))
        begun = now - timedelta(days=40)
        c.execute(
            "INSERT INTO forward.tests (started_at, terms, equity, fund_key) VALUES (%s, %s, 10000000, 'F')",
            (begun, Jsonb(load_forward_test().model_dump(mode="json"))),
        )
        c.execute("INSERT INTO forward.fund VALUES ('F', %s, 290), ('F', %s, 296.4)", (begun, now))


def serve(root, config, now):
    """The website for the person, who came in with the key from the terminal."""
    site, controls = build(8700, root, config, ROOT, lambda: now)
    web = TestClient(site.app(), base_url="http://127.0.0.1:8700")
    assert web.get(f"/enter?key={site.door.key}").status_code == 200
    return web, controls


@pytest.fixture
def quiet_desk(read_only_demo):
    """A desk that has done nothing yet, which is enough to try the locks."""
    return *serve(read_only_demo, CONFIG, NOW), read_only_demo


def test_every_page_has_its_data(office):
    collect(office.root, office.config, office.now)
    web, _ = serve(office.root, office.config, office.now)
    found = {}
    for page in PAGES:
        reply = web.get(f"/api/{page}")
        assert reply.status_code == 200, reply.text
        found[page] = reply.json()
        found[page].pop("tag")  # it says what the visitor has already, and example data never changes
    found["runs/*"] = web.get("/api/runs/C-2026-0001").json()
    found["agents/*"] = web.get("/api/agents/ceo").json()
    for one in ("runs/*", "agents/*"):
        found[one].pop("tag")
    with db.connect() as c:
        found["site"] = json.loads(json.dumps(record(c, office.config, office.now), default=str))
    overview = found["overview"]["page"]
    assert [p["symbol"] for p in overview["money"]["positions"]] == [UP]
    assert [c["sold_because"] for c in found["trades"]["page"]["closed"]] == ["target"]
    assert found["overview"]["desk"]["waiting"] == 3
    steps = [s["name"] for s in found["runs/*"]["page"]["steps"]]
    assert steps[0] in ("opening", "macro") and {"screen", "risk", "cro", "place"} <= set(steps)
    if os.environ.get("QTRADER_WRITE_SAMPLE"):
        browser.SAMPLE.write_text(json.dumps(found, indent=1) + "\n", "utf-8", newline="\n")
    assert shape(json.loads(browser.SAMPLE.read_text("utf-8"))) == shape(found), (
        "write the example data again"
    )


def shape(value):
    """The names of all fields, so that example data cannot fall behind the real thing."""
    if isinstance(value, dict):
        return {k: shape(v) for k, v in value.items()}
    if isinstance(value, list):
        return [shape(value[0])] if value else []
    return None


def test_every_page_opens_without_a_fault_on_every_kind_of_screen():
    names = live_names(ROOT)
    seen = browser.open_all(page_reader(ROOT), checks.pages(names))
    assert len(seen) == len(browser.WIDTHS) * (len(PAGES) + 1)  # and the public website
    assert [(s.page, s.width, s.problems) for s in seen if s.problems] == []
    assert "Equity" in next(s.text for s in seen if s.page == "index.html")


def test_the_pages_themselves_pass_the_rules_for_pages():
    web = [n for n in live_names(ROOT) if n.startswith(("web/dashboard/", "web/site/"))]
    assert [p for n in web for p in checks.check_file(n, read_live(ROOT, n))] == []


def test_a_page_may_only_reach_its_own_server(quiet_desk):
    web, _, _ = quiet_desk
    for path in ("/", "/app.js", "/api/overview"):
        policy = web.get(path).headers["content-security-policy"]
        assert "default-src 'none'" in policy and "connect-src 'self'" in policy
        assert "frame-ancestors 'none'" in policy and "form-action 'none'" in policy
    assert web.post("/api/overview").status_code == 405
    assert web.get("/api/overview", headers={"host": "evil.example"}).status_code == 400
    assert web.get("/../../.env").status_code == 404
    assert web.get("/api/secrets").status_code == 404


def unlock(controls):
    web = TestClient(
        controls.app(), base_url="http://127.0.0.1:8701", headers={"origin": "http://127.0.0.1:8701"}
    )
    page = web.get(f"/?key={controls.key}").text
    return web, page, re.search(r'name="secret" value="([^"]+)"', page)[1]


def test_the_buttons_work_for_the_person(office):
    _, controls = serve(office.root, office.config, office.now)
    web, page, secret = unlock(controls)
    ticket = re.search(r'name="ticket" value="(\d+)"', page)[1]
    assert "you asked to approve every trade" in page
    assert "<script>" not in page and "&lt;script&gt;" in page  # an agent wrote that text
    assert "a = 1" in web.get("/change/CH-2026-0001").text
    assert "Approved" in web.post("/do/approve", data={"secret": secret, "ticket": ticket}).text
    assert office.ticket(int(ticket))["approved_by"] == "person"
    assert "Not done" in web.post("/do/refuse", data={"secret": secret, "ticket": ticket}).text
    assert "Halted" in web.post("/do/halt", data={"secret": secret}).text
    assert (office.root / "HALT").exists()
    assert "Trading may go on" in web.post("/do/resume", data={"secret": secret, "seen": "0"}).text
    assert not (office.root / "HALT").exists()
    assert "Refused" in web.post("/do/refuse_change", data={"secret": secret, "change": "CH-2026-0001"}).text


@pytest.mark.parametrize("missing", ["cookie", "secret", "origin", "other origin"])
def test_nobody_else_can_press_a_button(quiet_desk, missing):
    _, controls, root = quiet_desk
    web, _, secret = unlock(controls)
    headers = {}
    if missing == "cookie":
        web.cookies.clear()
    if missing == "secret":
        secret = "guess"
    if missing == "origin":
        del web.headers["origin"]
    if missing == "other origin":  # a dashboard page, which the browser treats as the same site
        headers = {"origin": "http://127.0.0.1:8700"}
    reply = web.post("/do/halt", data={"secret": secret}, headers=headers)
    assert reply.status_code == 403 and not (root / "HALT").exists()


def test_the_controls_need_the_link_from_the_terminal(quiet_desk):
    _, controls, _ = quiet_desk
    web = TestClient(controls.app(), base_url="http://127.0.0.1:8701")
    for path in ("/", "/?key=guess", "/change/CH-2026-0001"):
        reply = web.get(path)
        assert reply.status_code == 403 and "secret" not in reply.text
    assert "frame-ancestors 'none'" in reply.headers["content-security-policy"]
