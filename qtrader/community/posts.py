"""Posts about the desk's own trades: one agent writes, one reviews, the person approves, code sends.

Code writes every price, share count and time. The agents write only the words. `qtrader watch` sends a post
only while its content is exactly what the person approved.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from qtrader import db
from qtrader.community.aitrader import AiTrader, NotSent, Refusal
from qtrader.community.record import record
from qtrader.feeds.upstox import FeedError
from qtrader.harness.material import page_hash
from qtrader.harness.settings import Community, load_community
from qtrader.markets import load_market
from qtrader.risk.engine import trim
from qtrader.trading.orders import money

MOST = 6  # posts written in one round
WAITS = [timedelta(minutes=m) for m in (2, 10, 60, 360)]  # before each new try
BECAUSE = {
    "stop": "the price fell to the stop set beforehand",
    "target": "the price reached the target set beforehand",
    "time": "the time limit set beforehand ran out",
    "person": "the owner of the desk asked for it",
}
WAITING = "p.status = 'waiting' AND NOT EXISTS (SELECT 1 FROM community.answers a WHERE a.post_id = p.id)"


def reference(post: dict[str, Any]) -> str:
    """In every post, so that the desk can tell whether one it is unsure about has arrived."""
    return f"[QT-{post['id']}]"


def ending(kind: str, book: Decimal) -> str:
    if kind == "trade":
        return f"Paper trade, posted after it was filled and scaled to a ${book:,.0f} book. Not advice."
    if kind == "strategy":
        return "All of this is paper trading by AI agents. Not advice."
    return "From QTrader, a paper trading desk run by AI agents. Not advice."


def payload(post: dict[str, Any]) -> dict[str, Any]:
    """Exactly what is sent, worked out from the stored post. The person approves its hash."""
    terms = dict(post["terms"])
    text = f"{(post['words'] or '').strip()}\n\n{terms.pop('ending')} {reference(post)}"
    if post["kind"] == "trade":  # their interface takes plain numbers
        terms |= {"price": float(terms["price"]), "quantity": int(terms["quantity"])}
    if post["kind"] == "strategy":
        terms["title"] = post["title"]
    return terms | {"content": text}


# --- what there is to write -----------------------------------------------------

ORDERS = """
SELECT o.id, o.side, o.purpose, o.ticket_id, i.market, i.symbol, i.name, i.currency, t.cycle_id,
       sum(f.quantity) AS quantity, sum(f.quantity * f.price) / sum(f.quantity) AS price, max(f.at) AS at,
       max(f.rate) AS rate, p.quantity AS left_now, p.result, p.average_cost,
       (SELECT sum(b.quantity) FROM trade.fills b JOIN trade.orders bo ON bo.id = b.order_id
        WHERE bo.ticket_id = o.ticket_id AND bo.side = 'buy') AS bought
FROM trade.orders o JOIN trade.fills f ON f.order_id = o.id JOIN trade.tickets t ON t.id = o.ticket_id
JOIN market.instruments i ON i.id = t.instrument_id JOIN trade.positions p ON p.ticket_id = t.id
WHERE i.market = ANY(%s) AND NOT i.is_synthetic AND o.status NOT IN ('ready', 'sending', 'open')
  AND NOT EXISTS (SELECT 1 FROM community.posts x WHERE x.about = 'order:' || o.id)
GROUP BY o.id, i.id, t.id, p.quantity, p.result, p.average_cost ORDER BY max(f.at), o.id LIMIT %s
"""


def unposted(connection: psycopg.Connection, settings: Community) -> list[dict[str, Any]]:
    """Orders that filled and have no post yet, winners and losers alike, oldest first."""
    return connection.execute(ORDERS, (list(settings.markets), MOST)).fetchall()


def unanswered(connection: psycopg.Connection) -> list[dict[str, Any]]:
    return connection.execute(
        "SELECT b.*, p.title, p.words FROM community.inbox b "
        "LEFT JOIN community.sendings s ON s.external_id = b.signal_id AND s.result = 'sent' "
        "LEFT JOIN community.posts p ON p.id = s.post_id WHERE b.needs_reply "
        "AND NOT EXISTS (SELECT 1 FROM community.posts x WHERE x.about = b.id) ORDER BY b.at LIMIT %s",
        (MOST,),
    ).fetchall()


def strategy_due(connection: psycopg.Connection, settings: Community, now: datetime) -> bool:
    """A post about the whole record, once there is one, and then every week."""
    last = connection.execute(
        "SELECT max(created_at) AS at FROM community.posts WHERE kind = 'strategy'"
    ).fetchone()["at"]
    closed = connection.execute(
        "SELECT 1 FROM trade.tickets t JOIN market.instruments i ON i.id = t.instrument_id "
        "WHERE t.status = 'closed' AND NOT i.is_synthetic LIMIT 1"
    ).fetchone()
    return bool(closed) and (not last or now - last >= timedelta(days=settings.days_between_strategy_posts))


def anything_to_write(connection: psycopg.Connection, config: Path, now: datetime) -> bool:
    settings = load_community(config)
    left = connection.execute("SELECT 1 FROM community.posts WHERE status = 'writing' LIMIT 1").fetchone()
    return bool(
        left
        or unposted(connection, settings)
        or unanswered(connection)
        or strategy_due(connection, settings, now)
    )


def _add(connection: psycopg.Connection, round_id: str, now: datetime, kind: str, about: str, **post: Any):
    connection.execute(
        "INSERT INTO community.posts (round_id, kind, about, facts, terms, status, note, created_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (about) DO NOTHING",
        (
            round_id, kind, about, Jsonb(post["facts"]), Jsonb(post.get("terms") or {}),
            "skipped" if post.get("note") else "writing", post.get("note"), now,
        ),
    )  # fmt: skip


def _posted_shares(connection: psycopg.Connection, ticket: int) -> tuple[Decimal | None, int, bool]:
    """How a trade's purchases were scaled, how many scaled shares are still held, and if any was left out."""
    rows = connection.execute(
        "SELECT p.terms, p.facts, p.status, a.approved FROM community.posts p "
        "JOIN trade.orders o ON p.about = 'order:' || o.id LEFT JOIN community.answers a ON a.post_id = p.id "
        "WHERE o.ticket_id = %s ORDER BY p.id",
        (ticket,),
    ).fetchall()
    scale, held, dropped = None, 0, False
    for row in rows:
        gone = row["status"] in ("skipped", "refused") or row["approved"] is False
        if row["facts"]["action"] == "buy":
            dropped = dropped or gone
        if gone:
            continue
        shares = int(row["terms"]["quantity"])
        held += shares if row["terms"]["action"] == "buy" else -shares
        scale = scale or Decimal(row["facts"]["scale"])
    return scale, held, dropped


def _trade(connection: psycopg.Connection, settings: Community, order: dict[str, Any]) -> dict[str, Any]:
    scale, held, dropped = _posted_shares(connection, order["ticket_id"])
    if scale is None:
        row = connection.execute(
            "(SELECT equity FROM trade.equity WHERE at <= %s ORDER BY at DESC LIMIT 1) "
            "UNION ALL (SELECT equity FROM trade.equity WHERE at > %s ORDER BY at LIMIT 1) LIMIT 1",
            (order["at"], order["at"]),
        ).fetchone()
        if row is None:
            raise LookupError("the desk has no equity on record, so its trades cannot be scaled")
        if order["currency"] != settings.currency:
            raise LookupError(f"posts are scaled in {settings.currency}, not in {order['currency']}")
        scale = settings.book * order["rate"] / row["equity"]
    shares = int((order["quantity"] * scale).to_integral_value(ROUND_DOWN))
    if order["side"] == "sell":
        shares = held if order["left_now"] == 0 else min(shares, held)
    facts = {
        "action": order["side"],
        "symbol": order["symbol"],
        "name": order["name"],
        "market": load_market(order["market"]).name,
        "price": f"{order['price']:.2f} {order['currency']}",
        "shares_in_the_post": shares,
        "filled_at_utc": f"{order['at'].astimezone(UTC):%Y-%m-%d %H:%M}",
        "scale": str(scale),
    }
    if order["side"] == "buy":
        thesis = connection.execute(
            "SELECT c.output->>'thesis' AS thesis FROM desk.tasks t "
            "JOIN desk.agent_calls c ON c.task_id = t.id "
            "WHERE t.cycle_id = %s AND t.role = 'research-head' AND t.status = 'ready' "
            "AND split_part(t.step, ':', 2) = %s ORDER BY t.created_at DESC LIMIT 1",
            (order["cycle_id"], order["symbol"]),
        ).fetchone()
        facts["why_the_desk_bought"] = thesis["thesis"] if thesis else "a trade copied from another trader"
    else:
        facts["why_the_desk_sold"] = BECAUSE[order["purpose"]]
        if order["left_now"] == 0:
            cost = order["average_cost"] * order["bought"]
            facts["result_pct_after_all_costs"] = f"{order['result'] / cost * 100:.2f}"
    terms = {
        "market": settings.markets[order["market"]],
        "action": order["side"],
        "symbol": order["symbol"],
        "price": str(trim(order["price"].quantize(Decimal("0.0001")))),
        "quantity": shares,
        "executed_at": f"{order['at'].astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}",
        "ending": ending("trade", settings.book),
    }
    note = None
    if order["side"] == "sell" and (dropped or not held):
        note = "its purchase was not posted"
    elif shares < 1:
        note = "it is less than one share at that scale"
    return {"facts": facts, "terms": terms, "note": note}


def gather(connection: psycopg.Connection, config: Path, round_id: str, now: datetime) -> None:
    """Open a draft for everything that should be posted. Safe to repeat."""
    settings = load_community(config)
    connection.execute(  # drafts of a round that was stopped
        "UPDATE community.posts SET round_id = %s WHERE status = 'writing'", (round_id,)
    )
    for order in unposted(connection, settings):
        _add(
            connection, round_id, now, "trade", f"order:{order['id']}", **_trade(connection, settings, order)
        )
    for item in unanswered(connection):
        facts = {
            "they_wrote_about": item["topic"],
            "in_short": item["summary"],
            "our_post": {"title": item["title"], "words": item["words"]},
        }
        terms = {"signal_id": item["signal_id"], "ending": ending("reply", settings.book)}
        _add(connection, round_id, now, "reply", item["id"], facts=facts, terms=terms)
    if strategy_due(connection, settings, now):
        whole = record(connection, config, now)
        facts = {
            name: whole[name]
            for name in ("since", "days", "gain_pct", "worst_fall_pct", "closed", "won", "lost", "rules")
        }
        facts["last_trades"] = [
            {k: t[k] for k in ("symbol", "market", "result_pct", "why_sold")} for t in whole["trades"][:5]
        ]
        terms = {
            "market": next(iter(settings.markets.values())),
            "tags": "paper trading,swing trading",
            "ending": ending("strategy", settings.book),
        }
        _add(connection, round_id, now, "strategy", f"strategy:{now:%Y-%m-%d}", facts=facts, terms=terms)


def of_round(connection: psycopg.Connection, round_id: str, *status: str) -> list[dict[str, Any]]:
    return connection.execute(
        "SELECT * FROM community.posts WHERE round_id = %s AND status = ANY(%s) ORDER BY id",
        (round_id, list(status)),
    ).fetchall()


def plain_words(post: dict[str, Any]) -> str:
    """What a trade's post says when the reviewer refused the writer twice. No trade is left out."""
    facts = post["facts"]
    if facts["action"] == "buy":
        return f"Bought {facts['symbol']} at {facts['price']}."
    result = facts.get("result_pct_after_all_costs")
    end = f" Result after all costs: {result}%." if result else ""
    return f"Sold {facts['symbol']} at {facts['price']}, because {facts['why_the_desk_sold']}.{end}"


# --- the person's answer --------------------------------------------------------


def waiting(connection: psycopg.Connection) -> list[dict[str, Any]]:
    return connection.execute(f"SELECT p.* FROM community.posts p WHERE {WAITING} ORDER BY p.id").fetchall()


def decide(post_id: int, approved: bool, seen: str, now: datetime) -> None:
    """Only the person's own buttons and commands call this. `seen` is the hash of what they were shown."""
    with money() as connection:
        post = connection.execute(
            f"SELECT p.* FROM community.posts p WHERE p.id = %s AND {WAITING}", (post_id,)
        ).fetchone()
        if post is None:
            raise LookupError(f"post {post_id} is not waiting for you")
        digest = page_hash(payload(post))
        if digest != seen:
            raise ValueError(f"post {post_id} has changed since you read it. Read it again")
        connection.execute(
            "INSERT INTO community.answers VALUES (%s, %s, %s, %s)", (post_id, approved, digest, now)
        )
        kind = "approved" if approved else "refused"
        db.record_event(connection, "person", f"post.{kind}", {"post": post_id, "payload_sha256": digest})


# --- sending --------------------------------------------------------------------

APPROVED = """
SELECT p.*, a.payload_sha256, s.id AS sending, s.result, s.at AS tried_at,
       (SELECT count(*) FROM community.sendings n WHERE n.post_id = p.id) AS tries
FROM community.posts p JOIN community.answers a ON a.post_id = p.id AND a.approved
LEFT JOIN LATERAL (SELECT * FROM community.sendings l
                   WHERE l.post_id = p.id ORDER BY l.id DESC LIMIT 1) s ON true
WHERE s.result IS NULL OR s.result IN ('sending', 'unknown', 'not_sent') ORDER BY p.id
"""


def _purchase_is_out(connection: psycopg.Connection, post: dict[str, Any]) -> bool:
    """AI-Trader refuses to sell what it never saw bought."""
    row = connection.execute(
        "SELECT count(*) FILTER (WHERE s.id IS NULL) AS missing FROM trade.orders mine "
        "JOIN trade.orders o ON o.ticket_id = mine.ticket_id AND o.side = 'buy' "
        "JOIN community.posts p ON p.about = 'order:' || o.id AND p.status = 'waiting' "
        "LEFT JOIN community.sendings s ON s.post_id = p.id AND s.result = 'sent' "
        "WHERE 'order:' || mine.id = %s",
        (post["about"],),
    ).fetchone()
    return row["missing"] == 0


def _note(sending: int, result: str, external: int | None = None, detail: str | None = None) -> None:
    with money() as connection:
        connection.execute(
            "UPDATE community.sendings SET result = %s, external_id = %s, detail = %s WHERE id = %s",
            (result, external, detail and detail[:400], sending),
        )


def send_due(client: AiTrader, now: datetime) -> list[str]:
    """Send what the person approved, in order. Returns what a person should know."""
    notes = []
    with money() as connection:
        due = connection.execute(APPROVED).fetchall()
    for post in due:
        body = payload(post)
        with money() as connection:
            if post["terms"].get("action") == "sell" and not _purchase_is_out(connection, post):
                continue
        if post["result"] and now - post["tried_at"] < WAITS[min(post["tries"], len(WAITS)) - 1]:
            continue
        if post["result"] in ("sending", "unknown"):  # it may have arrived, so look before sending again
            try:
                there, number = client.find(post["kind"], body, reference(post))
            except FeedError as error:
                notes.append(f"post {post['id']} may or may not be out: {error}")
                continue
            if there:
                _note(post["sending"], "sent", number, "found there after an unclear answer")
                continue
        if post["tries"] > len(WAITS):
            _note(post["sending"], "refused", detail="given up after several tries")
            notes.append(f"post {post['id']} could not be sent")
            continue
        with money() as connection:
            if page_hash(body) != post["payload_sha256"]:
                result, why = "refused", "its text is not what you approved"
                notes.append(f"post {post['id']} was held back: {why}")
            else:
                result, why = "sending", None
            sending = connection.execute(
                "INSERT INTO community.sendings (post_id, at, result, detail) VALUES (%s, %s, %s, %s) "
                "RETURNING id",
                (post["id"], now, result, why),
            ).fetchone()["id"]
        if result == "refused":
            continue
        try:
            _note(sending, "sent", client.send(post["kind"], body))
        except Refusal as error:
            _note(sending, "refused", detail=str(error))
            notes.append(f"post {post['id']}: {error}")
        except NotSent as error:
            _note(sending, "not_sent", detail=str(error))
            notes.append(str(error))
        except FeedError as error:
            _note(sending, "unknown", detail=str(error))
            notes.append(str(error))
    return notes
