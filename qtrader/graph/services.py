"""The code steps between the agents, and the pages the decision makers study.

Each decision is a pure function of its stored input (see `decide`). What follows from it, such as opening a
ticket, is stored together with the input and the decision.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from qtrader import db
from qtrader.community import leaders
from qtrader.forecast import registry
from qtrader.graph import memory
from qtrader.graph.flow import MOST_DEBATES
from qtrader.harness.desk import Desk
from qtrader.harness.material import Material
from qtrader.harness.settings import load_community
from qtrader.markets import Market, load_market
from qtrader.risk.engine import Copied, Proposal, RiskInput, Stock, assess, trim
from qtrader.risk.settings import Mandate, load_limits, load_mandate
from qtrader.tools import materials
from qtrader.tools.bars import DataProblem, find_instrument
from qtrader.trading import ledger, rates, rulecheck, tickets
from qtrader.trading.approvals import Signer

TERMS = ("quantity", "entry", "stop", "target", "sessions")
SHOWN = (
    "close",
    "change_1d_pct",
    "sma_20",
    "sma_50",
    "sma_200",
    "rsi_14",
    "atr_14_pct",
    "high_52w",
    "low_52w",
)


def _json(model: Any) -> dict[str, Any]:
    return model.model_dump(mode="json")


# --- decisions, each from its stored input only ---------------------------


def _decide_screen(data: dict[str, Any]) -> dict[str, Any]:
    return {"problems": [p for p in data["found"].values() if p], "quiet": data["quiet"]}


def _decide_opening(data: dict[str, Any]) -> dict[str, Any]:
    """A difference in the books comes first. Until the person resumes, nothing else is studied."""
    ask = data["incident"] if not data["explained"] else None
    stop = [f"trading is halted until you resume: {data['halt']}"] if data["incident"] and not ask else []
    return {
        "problems": stop,
        "incident": ask,
        "macro": data["macro"],
        "ask_macro": not data["macro"] and not data["no_macro"],
        "no_macro": data["no_macro"],
        "nothing_to_study": data["nothing_to_study"],
        "copies": data["copies"],
    } | ({"wanted": data["wanted"]} if data.get("wanted") else {})


def _decide_risk(data: dict[str, Any]) -> dict[str, Any]:
    return _json(assess(RiskInput.model_validate(data["risk_input"])))


def _decide_approve(data: dict[str, Any]) -> dict[str, Any]:
    asked = data["for_mandate"]
    reasons = Mandate.model_validate(data["mandate"]).outside(
        asked["market"],
        asked["symbol"],
        Decimal(asked["value"]),
        Decimal(asked["invested"]),
        asked["trades_today"],
        date.fromisoformat(asked["today"]),
    )
    return _decide_risk(data) | {"needs_person": reasons}


def _decide_place(data: dict[str, Any]) -> dict[str, Any]:
    verdict, problems = _decide_risk(data), list(data["ticket_problems"])
    then, now = Decimal(data["approved_at_price"]), Decimal(data["risk_input"]["stock"]["price"])
    moved, most = abs(now / then - 1) * 100, Decimal(data["risk_input"]["limits"]["approval_move_pct"])
    if moved > most:
        problems.append(f"the price moved {moved:.2f}% since the approval, and the limit is {most}%")
    return verdict | {"problems": problems + verdict["problems"]}


_DECIDE = {
    "opening": _decide_opening,
    "explain": lambda data: {"problems": []},
    "review": lambda data: {"problems": [], "tickets": data["tickets"]},
    "learn": lambda data: {"problems": []},
    "screen": _decide_screen,
    "risk": _decide_risk,
    "approve": _decide_approve,
    "place": _decide_place,
    "drop": lambda data: {"problems": []},
}


def decide(step: str, data: dict[str, Any]) -> dict[str, Any]:
    """What a code step decided, worked out from its stored input and nothing else."""
    if "unavailable" in data:
        return {"problems": [data["unavailable"]], "final": True}
    return _DECIDE[step](data)


def _or_stop(step: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """If the prices a step needs are missing, the idea ends there. A guess is never used instead."""

    @functools.wraps(step)
    def wrapped(self: LiveServices, state: dict) -> dict[str, Any]:
        try:
            return step(self, state)
        except DataProblem as problem:
            with db.connect() as connection:
                return self._record(connection, state, step.__name__, {"unavailable": str(problem)})

    return wrapped


class LiveServices:
    def __init__(self, desk: Desk, watchlist: dict[str, list[str]]):
        self.desk, self.watchlist = desk, watchlist
        self.limits, self.signer = load_limits(desk.config), Signer(desk.root)

    @property
    def now(self) -> datetime:
        return self.desk.clock()

    def market_of(self, symbol: str) -> Market:
        for code, symbols in self.watchlist.items():
            if symbol in symbols:
                return load_market(code)
        raise DataProblem(f"{symbol} is not on the watchlist")

    def _record(
        self, connection: psycopg.Connection, state: dict, step: str, data: dict[str, Any]
    ) -> dict[str, Any]:
        output = decide(step, data)
        connection.execute(
            "INSERT INTO desk.decisions (cycle_id, symbol, step, round, input, output, at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                state["cycle_id"], state["symbol"], step, state.get("round", 0), Jsonb(data), Jsonb(output),
                self.now,
            ),
        )  # fmt: skip
        return output

    # --- the state of the market and the books ----------------------------

    def price(self, connection: psycopg.Connection, stock: dict, market: Market) -> tuple[Decimal, str]:
        """The live price while the market is open, and otherwise the last close."""
        if tickets.is_open(market, self.now):
            quote = connection.execute(
                "SELECT last, at FROM market.quotes WHERE instrument_id = %s", (stock["id"],)
            ).fetchone()
            oldest = self.now - timedelta(seconds=self.limits.quote_age_seconds)
            if quote is None or quote["at"] < oldest:
                raise DataProblem(f"there is no live price for {stock['symbol']}")
            return trim(quote["last"]), "live"
        prices = materials.load_prices(connection, market, stock["symbol"], self.now)
        return Decimal(str(prices.indicators["close"])), "the last close"

    def risk_input(
        self,
        connection: psycopg.Connection,
        cycle_id: str,
        symbol: str,
        proposal: Proposal,
        leaving_out: int | None = None,
    ) -> RiskInput:
        market = self.market_of(symbol)
        stock = find_instrument(connection, market.code, symbol)
        bars = materials.load_prices(connection, market, symbol, self.now).bars[-20:]
        value = sum(Decimal(str(b.close)) * b.volume for b in bars) / len(bars)
        price, _ = self.price(connection, stock, market)
        home = self.desk.home
        rate = rates.recent(connection, stock["currency"], home, self.now, self.desk.config)
        changing = self.desk.settings.currency_conversion_pct
        return RiskInput(
            limits=self.limits,
            costs=market.costs,
            proposal=proposal,
            stock=Stock(
                symbol=symbol,
                sector=stock["sector"],
                tick_size=stock["tick_size"] and trim(stock["tick_size"]),
                lot_size=stock["lot_size"],
                average_daily_value=value.quantize(Decimal(1)),
                price=price,
                currency=stock["currency"],
                rate=rate,
                conversion_pct=Decimal(0) if stock["currency"] == home.currency else changing,
            ),
            book=ledger.load_book(connection, home, self.now, leaving_out),
            copied=self._copied(connection, cycle_id, symbol, leaving_out),
        )

    def _copied(
        self, connection: psycopg.Connection, cycle_id: str, symbol: str, leaving_out: int | None
    ) -> Copied | None:
        if (trade := leaders.of_cycle(connection, cycle_id).get(symbol)) is None:
            return None
        trader = trade["trader"]
        return Copied(
            trader=trader,
            invested=leaders.invested_with(connection, trader, leaving_out).quantize(Decimal("0.01")),
            most_pct=load_community(self.desk.config).copied_pct,
        )

    @staticmethod
    def proposal(answers: dict[str, Any]) -> Proposal:
        """The portfolio manager's trade, at the smallest size anyone has allowed since."""
        terms = {name: str(answers["portfolio-manager"]["view"][name]) for name in TERMS}
        sizes = [int(terms["quantity"])]
        sizes += [answers[r]["view"]["quantity"] for r in ("cro", "cio") if answers.get(r)]
        return Proposal.model_validate(terms | {"quantity": min(sizes)})

    # --- code steps for the whole desk ------------------------------------

    def opening(self, state: dict) -> dict[str, Any]:
        """Before anything else: are the books explained, and is today's view of the economy there?"""
        with db.connect() as connection:
            incident = connection.execute(
                "SELECT i.id, i.cause, h.reason FROM ops.incidents i JOIN risk.halts h ON h.id = i.halt_id "
                "WHERE h.ended_by IS NULL ORDER BY i.id LIMIT 1"
            ).fetchone()
            macro, reason = self._macro_today(connection)
            good, left_out = self.candidates(connection)
            data = {
                "incident": incident and incident["id"],
                "explained": bool(incident and incident["cause"]),
                "halt": incident and incident["reason"],
                "macro": macro,
                "no_macro": reason,
                "nothing_to_study": None if good else "; ".join(f"{s}: {why}" for s, why in left_out.items()),
                "copies": leaders.of_cycle(connection, state["cycle_id"]),
            }
            cycle = connection.execute(
                "SELECT wanted FROM desk.cycles WHERE id = %s", (state["cycle_id"],)
            ).fetchone()
            if wanted := cycle["wanted"]:
                data["wanted"] = wanted
                if wanted not in {c["symbol"] for c in good}:  # then no other stock is studied in its place
                    data["nothing_to_study"] = (
                        f"{wanted}: {left_out.get(wanted, 'it is not on the watchlist')}"
                    )
            return self._record(connection, state | {"symbol": "DESK"}, "opening", data)

    def back_office(self, connection: psycopg.Connection) -> bool:
        """Whether a cycle has work to do even when no stock can be studied."""
        open_incident = connection.execute(
            "SELECT 1 FROM ops.incidents i JOIN risk.halts h ON h.id = i.halt_id "
            "WHERE h.ended_by IS NULL AND i.cause IS NULL"
        ).fetchone()
        return bool(open_incident or memory.unreviewed(connection, self.desk.home.tz))

    def _macro_today(self, connection: psycopg.Connection) -> tuple[dict | None, str | None]:
        """Today's answer if there is one, or why nobody can be asked. Neither means: ask."""
        row = connection.execute(
            "SELECT t.id, t.status, c.output FROM desk.tasks t "
            "LEFT JOIN desk.agent_calls c ON c.task_id = t.id "
            "WHERE t.role = 'macro' AND t.created_at >= %s AND t.status IN ('ready', 'blocked') "
            "ORDER BY t.created_at DESC LIMIT 1",
            (self.desk.today(),),
        ).fetchone()
        if row and row["status"] == "ready":
            return {"task_id": row["id"], "status": "ready", "problem": None, "view": row["output"]}, None
        if row:
            return None, "the macro agent gave no usable answer today"
        try:
            materials.macro(connection, self.desk.home, self.now, self.desk.config)
        except DataProblem as problem:
            return None, str(problem)
        return None, None

    def explain(self, state: dict) -> dict[str, Any]:
        """Put what trade-ops found on the incident. Trading stays halted until the person ends the halt."""
        number, answer = state["opening"]["incident"], state["incident"]
        view = answer.get("view") or {}
        with db.connect() as connection:
            if view:
                connection.execute(
                    "UPDATE ops.incidents SET cause = %s, explanation = %s, task_id = %s, explained_at = %s "
                    "WHERE id = %s AND cause IS NULL",
                    (view["cause"], view["explanation"], answer["task_id"], self.now, number),
                )
            data = {"incident": number, "task": answer["task_id"]}
            return self._record(connection, state | {"symbol": "DESK"}, "explain", data)

    def review(self, state: dict) -> dict[str, Any]:
        with db.connect() as connection:
            trades = memory.unreviewed(connection, self.desk.home.tz)
            data = {"tickets": [t["ticket"] for t in trades]}
            return self._record(connection, state | {"symbol": "DESK"}, "review", data)

    def learn(self, state: dict) -> dict[str, Any]:
        answer = state["coach"]
        with db.connect() as connection:
            if answer["status"] == "ready":
                memory.learn(connection, answer["task_id"], answer["view"], self.now)
            data = {"task": answer["task_id"], "status": answer["status"]}
            return self._record(connection, state | {"symbol": "DESK"}, "learn", data)

    # --- code steps for one idea ------------------------------------------

    def screen(self, state: dict) -> dict[str, Any]:
        """Stop an idea before any agent runs if something it needs is missing."""
        symbol, found, quiet = state["symbol"], {}, {}
        with db.connect() as connection:
            try:
                stock = find_instrument(connection, self.market_of(symbol).code, symbol)
                if wrong := rulecheck.known_against(connection, stock):
                    found["rules"] = f"{symbol}: {wrong}"
            except DataProblem as problem:
                found["rules"] = str(problem)
            if state.get("copied"):  # nobody writes a report on it, so only its prices are needed
                try:
                    materials.load_prices(connection, self.market_of(symbol), symbol, self.now)
                except DataProblem as problem:
                    found["prices"] = str(problem)
                return self._record(connection, state, "screen", {"found": found, "quiet": quiet})
            for role, prepare in materials.ANALYSTS.items():
                try:
                    prepare(connection, self.market_of(symbol), symbol, self.now, self.desk.settings)
                    found[role] = None
                except materials.Nothing as nothing:
                    found[role], quiet[role] = None, str(nothing)
                except DataProblem as problem:
                    found[role] = str(problem)
            return self._record(connection, state, "screen", {"found": found, "quiet": quiet})

    @_or_stop
    def risk(self, state: dict) -> dict[str, Any]:
        with db.connect() as connection:
            proposal = self.proposal(state["answers"])
            data = self.risk_input(connection, state["cycle_id"], state["symbol"], proposal)
            return self._record(connection, state, "risk", {"risk_input": _json(data)})

    @_or_stop
    def approve(self, state: dict) -> dict[str, Any]:
        """Check the final size against today's books and the mandate, then open the ticket."""
        symbol, market = state["symbol"], self.market_of(state["symbol"])
        proposal, mandate = self.proposal(state["answers"]), load_mandate(self.desk.config)
        with db.connect() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(7300005)")  # one approval at a time
            stock = find_instrument(connection, market.code, symbol)
            earlier = self._ticket_of(connection, state, stock)
            data = self.risk_input(connection, state["cycle_id"], symbol, proposal, earlier and earlier["id"])
            trades, rate = ledger.trades_today(connection, self.desk.home, self.now), data.stock.rate
            asked = {
                "market": market.code,
                "symbol": symbol,
                "value": str(proposal.entry * proposal.quantity * rate),
                "invested": str(data.book.invested),
                "trades_today": trades,
                "today": self.now.astimezone(self.desk.home.tz).date().isoformat(),
            }
            decided = self._record(
                connection,
                state,
                "approve",
                {"risk_input": _json(data), "mandate": _json(mandate), "for_mandate": asked},
            )
            if decided["problems"]:
                return decided
            if earlier:  # the desk stopped right after opening it, and is now going on
                ticket, reasons = earlier["id"], decided["needs_person"]
            else:
                ticket, reasons = tickets.open_ticket(
                    connection, self.signer, mandate, self.limits, self.desk.home, market, rate, stock,
                    proposal, data.stock.price, self.now, state["cycle_id"],
                )  # fmt: skip
        if reasons:
            return decided | {"ticket": ticket, "result": "waits for you", "why": "; ".join(reasons)}
        return decided | {"ticket": ticket}

    @staticmethod
    def _ticket_of(connection: psycopg.Connection, state: dict, stock: dict) -> dict | None:
        return connection.execute(
            "SELECT * FROM trade.tickets WHERE cycle_id = %s AND instrument_id = %s "
            "AND status IN ('approved', 'waiting_person')",
            (state["cycle_id"], stock["id"]),
        ).fetchone()

    @_or_stop
    def place(self, state: dict) -> dict[str, Any]:
        """Check once more, then leave the signed orders in the queue for `qtrader watch`."""
        market, plan = self.market_of(state["symbol"]), state["answers"]["execution-trader"]["view"]
        with db.connect() as connection:
            ticket = tickets.get_ticket(connection, state["ticket"], lock=True)
            queued = connection.execute(
                "SELECT client_id, send_after FROM trade.orders WHERE ticket_id = %s ORDER BY id",
                (ticket["id"],),
            ).fetchall()
            late = ticket["status"] != "approved" and not queued or self.now >= ticket["expires_at"]
            problems = [f"the approval ran out ({ticket['status']})"] if late else []
            terms = Proposal(**{name: ticket[name] for name in TERMS})
            data = self.risk_input(connection, state["cycle_id"], state["symbol"], terms, ticket["id"])
            decided = self._record(
                connection,
                state,
                "place",
                {
                    "risk_input": _json(data),
                    "approved_at_price": str(ticket["reference_price"]),
                    "ticket_problems": problems,
                },
            )
            if decided["problems"]:
                if ticket["status"] == "approved" and not queued:
                    tickets.close_ticket(connection, ticket["id"], "expired", "; ".join(decided["problems"]))
                return decided
            if not queued:
                tickets.queue_entry(
                    connection, self.signer, market, ticket["id"], Decimal(str(plan["limit_price"])),
                    plan["slices"], plan["minutes_between"], self.now,
                )  # fmt: skip
        start = self.now if tickets.is_open(market, self.now) else market.next_open(self.now)
        when = f"{start.astimezone(self.desk.home.tz):%d %b %Y %H:%M}"
        return decided | {"result": "order queued", "why": f"it goes out from {when}"}

    def drop(self, state: dict) -> dict[str, Any]:
        """An approved ticket whose order nobody could plan is cancelled."""
        with db.connect() as connection:
            tickets.close_ticket(connection, state["ticket"], "cancelled", "no execution plan was accepted")
            return self._record(connection, state, "drop", {"ticket": state["ticket"]})

    # --- pages for the decision makers ------------------------------------

    def material(self, connection: psycopg.Connection, step: dict[str, Any]) -> Material:
        """What the agent of this step gets to see."""
        role = step["role"]
        if step["symbol"] == "DESK":
            return {
                "macro": lambda c, s: materials.macro(c, self.desk.home, self.now, self.desk.config),
                "ceo": self._for_ceo,
                "trade-ops": self._for_incident,
                "performance-coach": self._for_coach,
            }[role](connection, step)
        symbol, market = step["symbol"], self.market_of(step["symbol"])
        if role in materials.ANALYSTS:
            return materials.ANALYSTS[role](connection, market, symbol, self.now, self.desk.settings)
        prepare = {
            "bull": self._for_debate,
            "bear": self._for_debate,
            "research-head": self._for_head,
            "portfolio-manager": self._for_manager,
            "cro": self._for_review,
            "cio": self._for_review,
            "execution-trader": self._for_execution,
        }[role]
        stock = find_instrument(connection, market.code, symbol)
        price, kind = self.price(connection, stock, market)
        page = {
            "symbol": symbol,
            "name": stock["name"],
            "currency": market.currency,
            "price": str(price),
            "price_is": kind,
        }
        if stock["is_synthetic"]:
            page["note"] = "a made-up stock, for testing only"
        if role in memory.LEARNERS and (learned := memory.for_role(connection, role, self.now)):
            page["lessons_from_closed_trades"] = learned
        return prepare(connection, step, market, page)

    def _made(self, market: Market, symbol: str, brief: str, tool: str, page: dict, **more: Any) -> Material:
        facts = page | more.pop("facts", {})
        return Material(market, symbol, self.now, brief, {tool: page}, facts, **more)

    @staticmethod
    def _book(data: RiskInput) -> dict[str, Any]:
        book, stock = data.book, data.stock
        abroad = stock.currency != book.currency
        return {
            "currency": book.currency,
            **({f"one_{stock.currency}_is": str(trim(stock.rate))} if abroad else {}),
            "equity": str(book.equity),
            "cash_free": str(book.cash_free),
            "invested": str(book.invested),
            "live_trades": book.live_symbols,
        }

    def _limits(self) -> dict[str, Any]:
        return {
            "loss_at_stop_pct_of_equity": str(self.limits.loss_at_stop_pct),
            "least_gain_at_target_per_loss_at_stop": str(self.limits.gain_per_loss),
            "position_pct_of_equity": str(self.limits.position_pct),
            "sector_pct_of_equity": str(self.limits.sector_pct),
            "entry_pct_from_price": str(self.limits.limit_distance_pct),
            "most_sessions": self.limits.max_sessions,
        }

    @staticmethod
    def _reports(answers: dict[str, Any]) -> dict[str, Any]:
        """What the analysts said, and which of them had nothing to read."""
        said = {r: answers[r] for r in ("macro", *materials.ANALYSTS) if answers.get(r)}
        return {
            "reports": {r: a["view"] for r, a in said.items() if a["status"] == "ready"},
            "missing": {r: a["problem"] for r, a in said.items() if a["status"] == "none"},
        }

    @staticmethod
    def _add_forecasts(connection: psycopg.Connection, step: dict, market: Market, page: dict) -> None:
        """Only what models in use say. Most days there is none, and then the page does not mention it.

        A forward test hides them in half of the cycles, and the agents are not told.
        """
        if step["cycle"]["with_models"] is False:
            return
        stock = find_instrument(connection, market.code, page["symbol"])
        if found := registry.forecasts_for(connection, stock["id"]):
            page["forecasts"] = found

    def _for_debate(self, connection: Any, step: dict, market: Market, page: dict) -> Material:
        role, answers = step["role"], step["known"]["answers"]
        page |= self._reports(answers)
        if step["round"]:
            other = "bear" if role == "bull" else "bull"
            page["your_case_so_far"] = answers[role]["view"]
            page["other_side"] = answers[other]["view"]
            page["question_from_the_research_head"] = answers["research-head"]["view"]["question"]
        side = "for" if role == "bull" else "against"
        brief = f"argue {side} buying {page['symbol']} now, from the analysts' reports."
        return self._made(market, page["symbol"], brief, "get_arguments", page)

    def _for_head(self, connection: Any, step: dict, market: Market, page: dict) -> Material:
        answers = step["known"]["answers"]
        page |= self._reports(answers)
        page["debate"] = {side: answers[side]["view"] for side in ("bull", "bear")}
        self._add_forecasts(connection, step, market, page)
        page["one_more_round_allowed"] = step["round"] + 1 < MOST_DEBATES
        page["earlier_ideas"] = memory.earlier_ideas(connection, page["symbol"], step["cycle"]["id"])
        brief = f"decide whether {page['symbol']} is worth a trade, from the analysts' reports."
        return self._made(market, page["symbol"], brief, "get_reports", page)

    def _for_manager(self, connection: Any, step: dict, market: Market, page: dict) -> Material:
        symbol = page["symbol"]
        placeholder = Proposal(quantity=1, entry=1, stop=1, target=1, sessions=1)
        data = _json(self.risk_input(connection, step["cycle"]["id"], symbol, placeholder))
        del data["proposal"]
        prices = materials.load_prices(connection, market, symbol, self.now)
        page |= {
            "price_step": data["stock"]["tick_size"],
            "atr_14": prices.indicators["atr_14"],
            "levels": prices.levels,
            **self._idea(step["known"]),
            "limits": self._limits(),
            "book": self._book(RiskInput.model_validate(data | {"proposal": _json(placeholder)})),
        }
        self._add_forecasts(connection, step, market, page)
        if step["known"]["feedback"]:
            page["your_last_proposal_was_sent_back"] = step["known"]["feedback"]

        def try_proposal(asked: dict[str, Any]) -> dict[str, Any]:
            terms = {name: str(asked[name]) for name in TERMS}
            return _json(assess(RiskInput.model_validate(data | {"proposal": terms})))

        copied = step["known"].get("copied")
        source = f"what trader {copied['trader']} bought" if copied else "the thesis"
        brief = f"build a trade in {symbol} from {source}, or pass."
        return self._made(
            market, symbol, brief, "get_thesis", page,
            facts={"risk_input": data}, helpers={"try_proposal": try_proposal},
        )  # fmt: skip

    def _idea(self, known: dict[str, Any], whole: bool = False) -> dict[str, Any]:
        """What the trade rests on: the desk's own thesis, or somebody else's purchase."""
        if copied := known.get("copied"):
            return {"copied_trade": copied}
        answers = known["answers"]
        rest = (
            {"bear": answers["bear"]["view"], "reports": self._reports(answers)["reports"]} if whole else {}
        )
        return {"thesis": answers["research-head"]["view"]} | rest

    def _for_review(self, connection: Any, step: dict, market: Market, page: dict) -> Material:
        symbol, answers = page["symbol"], step["known"]["answers"]
        asked = self.proposal(answers)
        data = self.risk_input(connection, step["cycle"]["id"], symbol, asked)
        verdict = assess(data)
        page |= {
            "proposal": _json(asked) | {"reason": answers["portfolio-manager"]["view"]["reason"]},
            "wrong_if": answers["portfolio-manager"]["view"]["wrong_if"],
            "numbers": verdict.numbers(),
            **self._idea(step["known"], whole=True),
            "limits": self._limits(),
            "book": self._book(data),
        }
        if step["role"] == "cio":
            page["cro"] = answers["cro"]["view"]
        brief = f"review the proposed trade of {asked.quantity} shares of {symbol}."
        facts = {"quantity": asked.quantity, "lot_size": data.stock.lot_size}
        return self._made(market, symbol, brief, "get_proposal", page, facts=facts)

    def _for_execution(self, connection: Any, step: dict, market: Market, page: dict) -> Material:
        ticket = tickets.get_ticket(connection, step["known"]["ticket"])
        bars = materials.load_prices(connection, market, page["symbol"], self.now).bars[-20:]
        page |= {
            "side": "buy",
            "quantity": ticket["quantity"],
            "entry": str(trim(ticket["entry"])),
            "price_step": str(trim(ticket["tick_size"])),
            "limit_distance_pct": str(self.limits.limit_distance_pct),
            "average_daily_volume": sum(b.volume for b in bars) // len(bars),
        }
        if tickets.is_open(market, self.now):
            quote = connection.execute(
                "SELECT bid, ask FROM market.quotes WHERE instrument_id = %s", (ticket["instrument_id"],)
            ).fetchone()
            page |= {"market": "open", "bid": str(trim(quote["bid"])), "ask": str(trim(quote["ask"]))}
        else:
            opens = market.next_open(self.now).astimezone(market.tz)
            page["market"] = f"closed. The order goes out from {opens:%d %b %Y %H:%M}"
        brief = f"plan the order for ticket {ticket['id']}: buy {ticket['quantity']} {page['symbol']}."
        return self._made(market, page["symbol"], brief, "get_ticket", page)

    # --- pages for the back office ----------------------------------------

    def _for_incident(self, connection: psycopg.Connection, step: dict[str, Any]) -> Material:
        row = connection.execute(
            "SELECT * FROM ops.incidents WHERE id = %s", (step["known"]["code"]["incident"],)
        ).fetchone()
        opened = row["opened_at"].astimezone(self.desk.home.tz)
        page = {"incident": row["id"], "opened_at": opened.isoformat(timespec="seconds")} | row["facts"]
        brief = f"find out why our books and the broker's differ (incident {row['id']})."
        return self._made(self.desk.home, "DESK", brief, "get_incident", page)

    def _for_coach(self, connection: psycopg.Connection, step: dict[str, Any]) -> Material:
        trades = memory.unreviewed(connection, self.desk.home.tz)
        page = {
            "trades": [t for t in trades if t["ticket"] in step["known"]["code"]["tickets"]],
            "lessons": [
                {k: x[k] for k in ("id", "text", "roles", "supports", "contradicts", "status")}
                for x in memory.lessons(connection, self.now)
            ],
            "roles": list(memory.LEARNERS),
        }
        brief = f"look back on {len(page['trades'])} closed trades."
        return self._made(self.desk.home, "DESK", brief, "get_closed_trades", page)

    # --- the CEO's page ---------------------------------------------------

    def candidates(self, connection: psycopg.Connection) -> tuple[list[dict], dict[str, str]]:
        """The watchlist stocks that could be traded today, and why each of the others could not."""
        live = {t["symbol"] for t in ledger.live_tickets(connection)}
        good, left_out = [], {}
        for code, symbols in self.watchlist.items():
            market = load_market(code)
            for symbol in symbols:
                try:
                    if not market.enabled:
                        raise DataProblem(f"{market.name} is switched off")
                    if symbol in live:
                        raise DataProblem("the desk already has a live trade in it")
                    stock = find_instrument(connection, code, symbol)
                    if wrong := rulecheck.known_against(connection, stock):
                        raise DataProblem(wrong)
                    prices = materials.load_prices(connection, market, symbol, self.now)
                    materials.fundamentals(connection, market, symbol, self.now, self.desk.settings)
                except DataProblem as problem:
                    left_out[symbol] = str(problem)
                    continue
                known = prices.indicators
                good.append(
                    {"symbol": symbol, "name": stock["name"], "sector": stock["sector"]}
                    | ({} if code == self.desk.home.code else self._abroad(market))
                    | {name: known[name] for name in SHOWN if name in known}
                    | ({"note": "made up"} if stock["is_synthetic"] else {})
                )
        return good, left_out

    def _abroad(self, market: Market) -> dict[str, str]:
        opens = market.next_open(self.now).astimezone(self.desk.home.tz)
        open_now = tickets.is_open(market, self.now)
        when = "open now" if open_now else f"opens {opens:%d %b %H:%M}, your time"
        return {"market": market.name, "currency": market.currency, "hours": when}

    def _for_ceo(self, connection: psycopg.Connection, step: dict[str, Any]) -> Material:
        cycle, economy = step["cycle"], step["known"]["answers"]["macro"]
        home, good, left_out = self.desk.home, *self.candidates(connection)
        book = ledger.load_book(connection, home, self.now)
        recent = connection.execute(
            "SELECT started_at, report FROM desk.cycles WHERE report IS NOT NULL "
            "ORDER BY started_at DESC LIMIT 5"
        ).fetchall()
        page = {
            "goal": self.desk.settings.goal,
            "now": self.now.astimezone(home.tz).isoformat(timespec="minutes"),
            "market": str(home.session_at(self.now)).replace("_", " "),
            "picks_allowed": cycle["picks"],
            "candidates": good,
            "left_out": left_out,
            "equity": str(book.equity),
            "cash_free": str(book.cash_free),
            "live_trades": book.live_symbols,
            "halts": book.halts,
            "economy": economy.get("view") or {"missing": economy["problem"]},
            "recent_ideas": [
                {"day": f"{row['started_at']:%d %b %Y}", "symbol": s, "result": o["result"], "why": o["why"]}
                for row in recent
                for s, o in row["report"]["outcomes"].items()
            ],
        }
        if learned := memory.for_role(connection, "ceo", self.now):
            page["lessons_from_closed_trades"] = learned
        brief = "choose which stocks the desk studies in this cycle."
        return self._made(home, "DESK", brief, "get_desk_book", page)
