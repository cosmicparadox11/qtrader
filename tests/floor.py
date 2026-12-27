"""A trading floor for tests: the real order system and books, with a clock and prices the test controls."""

import shutil
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import yaml
from psycopg.types.json import Jsonb

from qtrader import db
from qtrader.feeds.quotes import Quote, store_quote
from qtrader.markets import load_market
from qtrader.paths import CONFIG
from qtrader.risk.engine import Proposal
from qtrader.risk.settings import load_limits, load_mandate
from qtrader.tools.bars import find_instrument
from qtrader.trading import tickets
from qtrader.trading.approvals import Signer
from qtrader.trading.orders import money
from qtrader.watch import Watch

IST = ZoneInfo("Asia/Kolkata")
MONDAY = datetime(2026, 12, 28, 10, 0, tzinfo=IST)  # the first trading day after the DEMO prices end
D = Decimal


class Floor:
    feeds: dict = {}  # no real feed

    def __init__(self, root, now=MONDAY, price="1400", **config):
        self.root, self.now, self.price, self.fresh = root, now, D(price), True
        self.config = root / "config"
        if not self.config.exists():
            shutil.copytree(CONFIG, self.config)
        for name, changes in config.items():
            path = self.config / f"{name}.yaml"
            path.write_text(yaml.safe_dump(yaml.safe_load(path.read_text("utf-8")) | changes), "utf-8")
        self.market = load_market("IN_NSE")
        self.limits, self.signer = load_limits(self.config), Signer(root)
        self.band = (D(1260), D(1540))
        self.restart()

    def restart(self):
        self.watch = Watch(self, self.root, self.config, lambda: self.now, code=self.root / "code")

    def refresh_quotes(self, now):
        """Stands in for the price feed."""
        if self.fresh and tickets.is_open(self.market, now):
            p, half = self.price, D("0.1")
            quote = Quote(p - half, p + half, p, D(1400), *self.band, now, "test")
            with money() as connection:
                store_quote(connection, find_instrument(connection, "IN_NSE", "DEMO")["id"], quote)
        return []

    def step(self, price=None, now=None):
        """One round of the watch, 5 seconds after the last one unless a time is given."""
        self.price, self.now = D(price) if price else self.price, now or self.now + timedelta(seconds=5)
        self.watch.step()

    def buy(self, quantity=100, entry="1402", stop="1360", target="1480", sessions=10, limit=None, slices=1):
        """A trade that passed its checks: a ticket, and its orders if it needs nobody's approval."""
        proposal = Proposal(
            quantity=quantity, entry=D(entry), stop=D(stop), target=D(target), sessions=sessions
        )
        with db.connect() as connection:
            stock = find_instrument(connection, "IN_NSE", "DEMO")
            ticket, waits = tickets.open_ticket(
                connection, self.signer, load_mandate(self.config), self.limits, self.market, self.market,
                D(1), stock, proposal, self.price, self.now,
            )  # fmt: skip
            if not waits:
                self.queue(connection, ticket, limit or entry, slices)
        return ticket

    def queue(self, connection, ticket, limit, slices=1):
        tickets.queue_entry(connection, self.signer, self.market, ticket, D(limit), slices, 2, self.now)

    def rules_checked(self, today=None, **stocks):
        """As if the watch had compared the market's rules at 08:05 on this day."""
        at = self.now.astimezone(IST).replace(hour=8, minute=5)
        with money() as connection:
            connection.execute(
                "INSERT INTO market.rule_checks (market, checked_at, source, today, stocks) "
                "VALUES ('IN_NSE', %s, 'test', %s, %s)",
                (at, today, Jsonb({"DEMO": None} | stocks)),
            )

    @staticmethod
    def rows(query, *values):
        with money() as connection:
            return connection.execute(query, values).fetchall()

    def ticket(self, number):
        return self.rows("SELECT * FROM trade.tickets WHERE id = %s", number)[0]

    def orders(self):
        return self.rows("SELECT * FROM trade.orders ORDER BY id")

    def held(self):
        return sum(r["quantity"] for r in self.rows("SELECT quantity FROM trade.positions"))

    def cash(self):
        return self.rows("SELECT sum(amount) AS n FROM trade.cash")[0]["n"]
