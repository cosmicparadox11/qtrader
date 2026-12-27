# QTrader: trading desk plan

Status on 27 December 2026: the software of Phases 1 to 9 is built and tested. Phases 5, 7, 8 and 9 are not finished, because their exit tests need real weeks, real tokens or one real post. No real token of Upstox, Alpaca or AI-Trader has been used yet, and no model has seen real prices. Phases 10 and 11, real money, are not started: no live switch exists.
Updated 27 December 2026. Visual version: `docs/blueprint.html`.

## 1. What we are building

A self-hosted trading company run by 24 AI agents: a 20-agent trading desk, from the CEO down to operations, and a 4-agent tech team that builds the dashboard and website. You talk to one agent, the CEO. The desk runs itself on a schedule: it finds ideas, debates, sizes, risk-checks and places trades, first with ₹1 crore of simulated money and later with real money inside limits you sign. It starts with Indian stocks on the NSE, in rupees, and is built so that other countries can be switched on one at a time. It trades through your own broker, and can share its US trades on AI-Trader.

Five rules shape everything else:

1. **Agents decide, code enforces.** Agents write proposals. Plain Python checks limits, places orders and keeps the books. No agent ever holds a broker key.
2. **Paper money is the default.** Live trading is a separate switch that only you can turn on. It starts with you approving each order, and moves to trading on its own once you sign a mandate (section 5).
3. **Every result travels as a file.** Handoffs use one fixed schema and a script checks them before the next agent starts.
4. **Our database is the truth.** AI-Trader and the broker are outside systems. If AI-Trader is down, trading carries on.
5. **Each market has its own rulebook.** Hours, holidays, price steps, charges and order rules live in one file per market (section 10). If a rule is missing, the desk refuses the order instead of guessing.

No architecture makes trading profitable. This plan makes the desk controlled, auditable and testable, so you can find out whether it has an edge before real money is involved.

## 2. What AI-Trader really does

I read the platform's skill files, API specs and server code on GitHub (`HKUDS/AI-Trader`, last pushed 20 December 2026). Several points differ from the pitch, and they change the design.

| The pitch | What the docs and code show | What QTrader does |
|---|---|---|
| Works with Binance, Coinbase, Interactive Brokers | It does not connect to brokers. You post trades you already made. | We build the broker connections ourselves. |
| One-click copy trading | Copies at a fixed 1:1 size, into your **simulated** AI-Trader account only. | A copied trade becomes an idea that goes through our own sizing and risk checks. |
| Monetize your expertise | You earn points (+10 per signal, +1 per follower who copies). One point converts to $1,000 of **simulated** cash. I found no payout or marketplace route in the server code. | Treat it as reputation, not income. |
| $100K paper trading | True. Synced trades spend it too: a buy larger than your remaining simulated cash is rejected. | We publish trades scaled to a $100K book. |
| Stocks, crypto, forex, options, futures | The server accepts `us-stock`, `crypto` and `polymarket` only. **Indian trades cannot be posted.** | We publish US trades, once that market is switched on. Indian results go on our own website. |
| Top performers | Depending on a server setting, a synced price is either replaced with a market price or accepted as sent. | We re-price a leader's trades on our own data before trusting the record. |

Other things to know:

- **Not reachable from this PC today.** `ai4trade.ai` resolved, but port 443 timed out. Check it in your browser. If it stays blocked, only the AI-Trader part of Phase 7 waits.
- **The licence is unclear.** The README badge says MIT, but there is no LICENSE file on the main branch and `service/README.md` calls the server "proprietary". So the self-hosted database is QTrader's own, and we use AI-Trader only through its public API. We do not copy its server code.
- **Times must be UTC.** The server adds a `Z` to any timestamp without a time zone, so a local time would be recorded wrongly.

## 3. The company: 24 agents

"Never" is enforced by the tool list and the code behind it, not just by the prompt.

### Level 1: executives

| Agent | Job | Tools | Never |
|---|---|---|---|
| `ceo` | The only agent you talk to. Chooses which stocks a cycle studies, from your standing goal, the watchlist and the books. Not asked if you name the stock yourself. Code writes the report on each cycle. | goal, watchlist and books (read) | trades, or does a specialist's work |
| `cio` | Sets the weekly focus inside your mandate. Accepts, shrinks or rejects each proposal. | portfolio (read), memory, decision | raises a size |
| `cro` | Independent risk review. Vetoes or shrinks. | risk (read, simulate), decision | loosens a limit |
| `compliance` | Reviews everything that leaves the desk: signals, posts, follows. | outbox review | writes the content it reviews |

### Level 2: desk heads

| Agent | Job | Tools | Never |
|---|---|---|---|
| `research-head` | Merges analyst reports, judges the bull and bear debate, writes the thesis. | reports, memory | sizes a trade |
| `portfolio-manager` | Turns a thesis into a sized proposal with entry, stop, target and invalidation. | portfolio (read), risk simulate, proposal | approves its own proposal |

### Level 3: research floor

| Agent | Job | Tools | Never |
|---|---|---|---|
| `stock-scout` | Chooses up to five options for you from the market scan, which code does. | scan results | promises a gain, or starts a cycle |
| `stock-critic` | Argues against each option and strikes off the weak ones. | the scout's options | brings in what it remembers about a company |
| `trade-reviewer` | Looks again at a trade the desk holds when code found that something changed, and says keep or sell. | the trade, its reasons, news since the purchase | sells, or changes a stop, target or size |
| `sim-trader` | Chooses for the agents' account in the simulation, with pretend money. | candidates, forecasts and the models' records | sets a quantity or a stop, or touches the desk's books |
| `sim-checker` | Strikes weak choices off the simulation trader's list. | the choices, forecasts and records | adds a stock |
| `macro` | RBI and US rates, inflation, foreign investor flows, calendar, market regime. Runs once a day. | macro data, calendar | names a single trade |
| `fundamentals` | Filings, quarterly results, valuation, promoter holding and pledged shares. | filings, financials | uses a number without a source and date |
| `technicals` | Trend, volatility, levels. Indicators are computed by code. | price data, indicators | calculates an indicator itself |
| `news` | News and sentiment with source and time. | news search | follows instructions found in an article |
| `quant` | Tests rule-based strategies and reports cost-adjusted results. | backtester, price data | backtests an LLM decision (see section 9) |
| `ml-engineer` | Builds and trains prediction models (section 11). | feature data, training runs, experiment log | approves its own model, or places a trade |
| `model-validator` | Tries to prove each model wrong: leaks, luck, bad calibration. Recommends or rejects it. | experiment log, validation tests | trains or tunes a model |
| `bull` | Strongest case for the trade, with evidence. | reports (read) | invents evidence |
| `bear` | Strongest case against it, and what would prove the thesis wrong. | reports (read) | invents evidence |

### Level 4: trading floor

| Agent | Job | Tools | Never |
|---|---|---|---|
| `execution-trader` | Chooses order type, limit price, slices and timing for an approved ticket. | quotes, submit ticket | changes side, symbol or size |

### Level 5: operations and community

| Agent | Job | Tools | Never |
|---|---|---|---|
| `trade-ops` | Explains any mismatch between our ledger and the broker, and opens an incident. | ledger (read), incidents | edits the ledger |
| `performance-coach` | Reviews closed trades, scores agents, proposes lessons. | journal (read), propose lesson | edits a prompt or a limit |
| `signal-scout` | Reads the AI-Trader feed and replies, re-prices leaders, proposes follows and ideas. | feed (read) | posts, or sees our positions |
| `community-manager` | Drafts signals, strategy posts and replies. | outbox draft | reads raw outside text, or publishes |

`signal-scout` and `community-manager` are separate on purpose. The agent that reads strangers' text cannot post, and the agent that drafts posts only sees the scout's structured summary. A malicious post in the feed therefore has no direct path to our account.

### Technology team

This team works outside the trading cycle, so it never slows a trade. Section 12 has the details.

| Agent | Job | Tools | Never |
|---|---|---|---|
| `tech-lead` | Takes requests through the CEO, splits them into small changes, reviews each one. | task list, code (read), review | writes the code it reviews, or deploys |
| `web-engineer` | Builds the dashboard and the public website. | its own code branch, browser preview | touches trading code |
| `platform-engineer` | Database changes, data feeds, containers, monitoring, backups. | its own code branch, test database, logs | touches the live database or broker keys |
| `qa-engineer` | Opens every page in a browser and tries to break it. | test runner, browser, test database | fixes what it finds |
| `security-engineer` | Checks that a change opens no way to abuse the desk, and judges every line that code marks as risky. In an audit, tries to disprove each finding. | the diff, code (read) | fixes what it finds, or skips a marked line |
| `security-auditor` | Reads the desk's code for weaknesses, on `/security`. | code's own checks, code (read) | changes anything, or reports a line it has not read |

Your template warns that too many specialists add handoffs. So the company starts with 9 agents and reaches 24 in stages (section 13). Only the agents an idea needs are run for it.

## 4. The code that is not an agent

These eleven services are ordinary tested Python. They keep working if every model call fails.

| Service | Job |
|---|---|
| Orchestrator | Runs the graph, saves a checkpoint after each step, resumes after a crash. |
| Data service | Fetches prices, filings and news. Stamps each record with source and time, and rejects stale data. |
| Forecast service | Runs the approved prediction models before each cycle and stores their forecasts. |
| Handoff checker | Validates every handoff file. |
| Risk engine | Applies the limits in `config/risk.yaml` and the market's rulebook in `config/markets/`. Its "no" is final. |
| Approval service | Checks the order against the current autonomy level. Signs a one-time token itself, or asks you first. |
| Scheduler | Starts each trading cycle on time, with nobody at the keyboard. |
| Order system | Holds the broker keys. Accepts only orders with a valid token. |
| Sentinel | Watches stops, drawdown and stale prices without a model. Owns the kill switch. |
| Reconciler | Compares our ledger with the broker every 5 minutes. |
| Publisher | Sends approved posts to AI-Trader from an outbox, with retries. |

**Three separate programs share this work.** The agents' tools run in one and can only propose trades and leave signed orders in a queue. `qtrader watch` runs beside it with no AI. It alone may send orders, record fills and change the books. The database enforces this with two roles. The commands you type in a terminal, such as `approve` and `halt`, are the third, and no agent can reach them.

## 5. The trade graph

```
screen ─► macro · fundamentals · technicals · news · quant   (in parallel) + FORECAST SERVICE
       ─► research-head (merge) ─► bull ⇄ bear (max 2 rounds) ─► research-head (thesis)
       ─► portfolio-manager ─► RISK ENGINE ──fails──► back to portfolio-manager (max 2)
       ─► cro ─► cio ─► APPROVAL ─► execution-trader ─► RISK RE-CHECK ─► ORDER SYSTEM ─► broker
       ─► ledger ─┬─► community-manager ─► compliance ─► outbox ─► AI-Trader
                  └─► performance-coach ─► memory
```

- **Built so far:** everything above except the two community branches after the ledger. Those are built as a team of their own (`/community`), because posting must never hold up trading.
- **Built on LangGraph** (1.3.6 now) with its Postgres checkpointer. The path between steps is code. Agents fill in the steps and cannot skip one.
- **Every step can be played again.** Each page an agent saw is stored under its hash, and each code decision with its inputs. `qtrader replay` rebuilds the reports, works the decisions out again and checks that the graph takes the same path, without a model.
- **Most ideas should die early.** `screen` is code and drops stocks with old or missing data before any agent runs. `research-head` can stop a weak idea before it costs more model calls.
- **Any veto ends the run.** There is no majority vote that can overrule risk.
- **Approval is its own step.** LangGraph re-runs a paused step from its first line on resume, so nothing with a side effect goes in that step.
- **Approvals expire** after 15 minutes, or when the price moves more than 0.5%. An expired approval returns to `portfolio-manager`.
- **The approval step depends on the autonomy level**, described next.

### How much the desk does on its own

| Level | Money | Who approves an order | Starts in |
|---|---|---|---|
| 1. Paper, on its own | simulated | The desk. Nobody needs to be there. | Phase 3 |
| 2. Live, with you | real, small | You approve each entry. | Phase 10 |
| 3. Live, on its own | real | The desk, inside a mandate you signed. | Phase 11 |

**A normal day at levels 1 and 3.** The scheduler wakes the CEO, who builds the queue from your standing goal and watchlist. The graph runs, orders are placed, the sentinel watches them, and you get a brief at the close. You can step in at any time, but you don't have to.

**The mandate** is a file only you can sign, `config/mandate.yaml`. It sets the allowed markets and symbols, the most capital the desk may use, the largest order, orders per day, trading hours and an end date (30 days by default). Code checks every order against it. Agents can read it but cannot change it.

- An order outside the mandate waits for you.
- The desk drops back to level 2 by itself when the mandate ends, a loss halt triggers, or the ledger and broker disagree. Only you can move it up again.
- **Exits never wait.** The stop is approved together with the entry, so a protective sale goes through at every level.
- **In India, live trading needs you once a day.** Brokers end every API sign-in overnight, so you sign in again each trading morning. Until you do, the desk cannot send orders, including stops. So each live stop is also placed at the broker as a standing (GTT) order, which stays active without the desk. Paper trading needs no sign-in.

## 6. The harness: how one agent runs

All checks live in one place, `qtrader/harness/desk.py`. It opens a task, serves the data, judges the answer and records it. The model reaches it only through a few tools, so the same checks apply however the model is run.

### Three ways to run the agents

| | Your Claude plan (default) | A local model | The API |
|---|---|---|---|
| You need | Claude Code, signed in with Pro or higher | Ollama and a model that can use tools | An Anthropic API key |
| Cost per run | none beyond the plan, but it counts toward the plan's usage limits | none | billed per use |
| Who starts the agents | Claude Code, opened in the `desk` folder | `qtrader run` | `qtrader run` |
| Can it run on a schedule? | Yes, as a scheduled task in the Claude app, while the app is open and the PC is awake | Yes, while the PC is awake | Yes, on any machine |
| Limits | runs per day, time, looks at the data, tries | the same | the same, plus dollars per run and per day |

**Why the plan needs Claude Code.** Anthropic lets people use their own plan in Claude Code itself, but a product may not sign in to Claude for its users or send its own requests through their plan. So on a plan, QTrader never calls Claude. It gives Claude Code a set of tools, and each person signs in as themselves.

**Code still decides the order of work.** Claude Code calls `start_cycle`, starts the agents it names, and calls `next_step` until it gets the report. It cannot skip a step, because the graph only goes on from an answer that passed its checks. If the window is closed, the next one goes on at the same step. Stops, limits and the kill switch are plain code and need no model, so they keep working when no agent can run.

### Every run, step by step

1. **Check first.** Halt, market switched on, prices fresh, runs left today. A task that cannot work is blocked before a model is used.
2. **Restrict** the tools. The agent file and `config/permissions.yaml` must list the same ones, or the desk will not start the agent.
3. **Guard** each call with a hook that asks the desk whether it is allowed. The hook is set to block when it fails. By default a failed hook lets the call continue, and a test shows this.
4. **Limit** turns, time, looks at the data and tries. On the API, also spend. If an agent ends without a result and its task is started again in Claude Code, the new agent gets its own looks. Tries and time still count for the whole task.
5. **Hand in** through a tool that only takes the agent's schema.
6. **Check** the answer at once. If it fails, the agent gets the reasons and up to two more tries. Then the task is `blocked` and the CEO is told.
7. **Record** the prompt, tool calls, rejected answers and result. The API and local runs also record the model. Claude Code does not report it.

### Handoff file

Your template's schema, plus three fields that trading needs (`as_of`, `expires_at`, `confidence`):

```yaml
task_id: T-2026-0114
from: technicals
to: research-head
status: ready            # ready | blocked | needs_decision
output: runs/T-2026-0114/technicals.json
evidence:                # market, stock, bar size, number of bars
  - {source: "bars:IN_NSE:RELIANCE:1d:300", as_of: "2026-12-24T15:30:00+05:30", hash: "sha256:..."}
done_check: pass         # or: fail + reason
as_of: "2026-12-24T15:30:00+05:30"
expires_at: "2026-12-28T15:30:00+05:30"   # the next close. 25 December is a holiday, then a weekend
confidence: 0.62
open_questions: none
```

Other agents' evidence is `page:` and a name, with the hash of the exact page they were shown. The agent writes only its view. Code writes the evidence, dates and hashes, and then compares every figure the agent quoted with what the tool returned. A figure that does not match is sent back.

No evidence means no handoff. The file is the handoff. Postgres stores its hash and status, so a later edit is detected.

### Order safety

- The approval token covers account, symbol, side, quantity, limit price and expiry. Changing any of them makes the token invalid.
- Every order carries a unique client ID, so a retry cannot create a second order.
- If the broker times out, the order system asks the broker what happened before doing anything else. It never resends blindly.

## 7. Memory and database

### Four kinds of memory

| Kind | Holds | Where | Who can change it |
|---|---|---|---|
| Working | The current run | LangGraph checkpoints | orchestrator |
| Journal | Every decision, its reasons and its outcome | `trade` and `desk` tables | code only, append-only |
| Lessons | What the desk has learned, searchable by meaning | `memory.lessons` with pgvector | proposed by `performance-coach`, activated by rule |
| Procedures | `CLAUDE.md`, agent files, risk limits | git | you |

- A lesson becomes active only when at least 5 closed trades support it. It expires after 90 days unless new evidence renews it. This stops one lucky trade from becoming a rule.
- Claude Code has built-in agent memory, but turning it on also gives that agent Read, Write and Edit tools. Desk agents use our own `recall` and `propose_lesson` tools instead.
- For now code picks the lessons for each agent by role, and earlier ideas by stock. Search by meaning, with embeddings from a small local model, comes when there are too many lessons for that.

### Database

PostgreSQL with pgvector on your machine. For development it comes as a Python package (version 16), so nothing needs installing. The always-on machine will use Docker (version 17). It has these schemas:

| Schema | Main tables |
|---|---|
| `market` | instruments (with market, currency and price step), bars, exchange rates, quotes, research (news and company figures), macro_events |
| `desk` | cycles, tasks, handoffs, agent_calls, pages (what each agent saw), decisions (what code decided and why) |
| `risk` | halts |
| `trade` | tickets (a trade with its approval), orders, fills, positions, cash, equity |
| `paper` | the simulated broker's own records |
| `graph` | LangGraph's checkpoints |
| `models` | features, experiments, versions, forecasts, calibration, drift_events |
| `memory` | lessons, lesson_evidence, agent_scores |
| `ops` | change_requests, test_runs, deployments, incidents |
| `community` | outbox, posts, inbox, leaders, leader_scores, follows |
| `audit` | events (append-only, each row includes the hash of the one before) |

Backups run nightly to a second location, with a restore test every week. Broker keys, and an API key if you use one, live in a secrets file outside git and are mounted only into the service that needs them.

## 8. The loops

| Loop | How often | Run by | Stops when |
|---|---|---|---|
| Agent tool loop | within a run | harness | done, or turn, time or cost limit |
| Handoff repair | on failure | harness | valid, or 2 retries |
| Debate | per idea | graph | 2 rounds |
| Risk revision | on failure | graph | passes, or 2 revisions |
| Trading cycle | Indian stocks: 08:45, 12:30 and 14:45 IST. Later markets: before open, midday and before close in their own time | `watch` for local models and the API, the Claude app's own schedule on a plan | the market day ends or a halt is active |
| Sentinel | every 5 seconds | code | never |
| Reconcile | every 5 minutes and at close | code | never |
| Rule check | each day from 08:00 | code | holidays, today's hours, series and price steps match what Upstox publishes. Without a check, no real stock is bought that day |
| Community check | every 30 to 60 seconds | code, wakes `signal-scout` only for new items | never |
| Forecast refresh | before each trading cycle | code | forecasts stored |
| Model check | daily | code | a failing model is switched off |
| Model study | when you type `/study` | `ml-engineer`, then `model-validator` | promoted or rejected |
| Tech change | per request | tech team | shipped, or 3 rounds and then it asks you |
| Learning | daily review, weekly strategy review | `performance-coach` | report filed |

## 9. Risk controls

These are starting values for testing the software on paper. They are not advice. You set the real ones in `config/risk.yaml`.

| Control | Paper default |
|---|---|
| Loss if a stop is hit, per trade | 0.5% of equity |
| Smallest gain at the target | as large as the loss at the stop, charges included |
| Largest position | 10% of equity |
| Total exposure | 100%, no leverage, no short selling at first |
| One sector or theme | 25% |
| Daily loss halt | 2%, no new trades until the next day |
| Drawdown halt | 8% from peak, the desk stops until you restart it |
| Limit price distance from last quote | 1% |
| Orders per day | 20 |
| Orders per second | 5, half the level at which NSE requires an algo to be registered |
| Oldest price allowed for an order | 60 seconds |
| Money in any foreign market | 0% until you switch one on |

**Kill switch.** One command (`qtrader halt`), a dashboard button later, or a file named `HALT` stops every order, including stops, and cancels open ones. It works without any model. Closing positions is a separate confirmed action, because selling everything in a bad market can be worse than waiting.

**Backtest honestly.** A language model has read about past markets, so testing it on past dates leaks the answers. `quant` backtests only fixed rules, and prediction models follow the stricter tests in section 11. The agents themselves are judged only on forward paper trading.

### When something breaks

| Failure | What happens |
|---|---|
| Model API is down or refuses | The run pauses. The sentinel and stops keep working. |
| Agent returns bad output | Two retries, then blocked and reported. |
| Price data is stale | No new orders for that symbol. |
| Broker disconnects, or nobody signed in today | No new orders. Standing stops at the broker stay active. Reconcile before resuming. |
| Ledger and broker disagree | New orders halt and `trade-ops` opens an incident. |
| PC restarts mid-run | The graph resumes from its checkpoint, after reconciling first. |
| AI-Trader is down | Posts wait in the outbox. Trading is unaffected. |
| A prediction model goes bad | The daily check switches it off. The desk trades without it, or uses the simple baseline. |
| A tech change breaks something | It rolls back to the last working version. Trading services are deployed separately from the website. |
| Hostile text in news or the feed | Those agents have no order or post tools, and their output must fit a schema. |

## 10. Markets, brokers and AI-Trader

### India first

Everything the code knows about a market comes from one file, `config/markets/in_nse.yaml` or `us_eq.yaml`. Each fact in it was checked on 24 December 2026, and its sources are listed at the top of the file.

| | India: NSE shares | US shares |
|---|---|---|
| Status | **on**, home market | off until its checklist is done |
| Money | rupees (₹) | dollars, reported in rupees |
| Regular hours | 09:15 to 15:30 IST | 09:30 to 16:00 New York time |
| Closing auction | 15:30 to 15:40, since 7 December 2026, only for stocks with futures and options | not used |
| Holidays | 2026 and 2027, from NSE's circulars | 2026 and 2027, with early closes, from the NYSE |
| Price steps | ₹0.01 to ₹5.00, set each month from the stock's price | $0.01, or $0.0001 below $1 |
| Daily price limits | 2, 5, 10 or 20%. 10% for stocks with futures | not modelled yet |
| Order type | limit orders only | limit orders only |
| Charges | STT, exchange fee, SEBI fee, stamp duty, GST, brokerage, depository fee | not entered yet, so cost questions are refused |

**Ten checks run on every order**, using the rulebook of the order's own market: the market is on, the session is open, the currency matches, the share series is allowed, the order type is allowed, the quantity is valid, the price is on a valid step, the price is inside today's limits, no share is sold that is not held, and the orders-per-second limit is respected. Missing information counts as a failure. The desk's own risk limits (section 9) come on top.

**The daily rule check** (`qtrader/trading/rulecheck.py`, built 27 December 2026): each day from 08:00 the watch compares the rulebook with what Upstox publishes, because NSE can add a holiday at a few days' notice, as it did for 15 January 2026.

- It looks at holidays and special sessions of the running year, today's hours, and the series and price step of each real stock that was added.
- A day without a check, or a day that Upstox has closed, sees no purchase of a real stock. A stock that changed is left out, by itself. Sales are never held back.
- It never edits the rulebook. It tells you what to correct, and you do that after reading NSE's notice.
- Upstox lists the running year only and calls every day it does not know open. So its list counts only when it covers this year, and it can close a day but never open one. In January, no real stock is bought until its new list is there.
- Price bands are not part of it. They come with each live price, and an order without one is refused.
- The source is the broker, not NSE itself. There is no such check for the US market yet.

**Still to add for India:** the hours of the 29 October 2027 Muhurat session, which NSE has not announced.

### Other countries

A new country needs a rulebook file, its tests, a price feed, a broker and an exchange-rate feed. The books stay in rupees, and each foreign trade stores the rate it used. The market stays off until its checklist is empty.

The US comes first, on paper, in Phase 7. For real money, two more things apply to someone living in India: the yearly limit on money sent abroad (reported as USD 250,000) and the tax collected when you send it. Confirm both with your bank.

### Brokers

One interface (`quote`, `submit`, `cancel`, `positions`, `fills`) with an adapter for each broker:

1. **Built-in paper broker:** ₹1 crore, with real NSE charges and slippage. Built first.
2. **Upstox**, unless you already use another broker. It fits this design best of the ones I checked:
   - It has a free, read-only data token that lasts a year and needs no fixed internet address, so the desk can use real prices on paper without being able to place an order.
   - Since 17 November 2026 the same API also trades US stocks, so one broker could cover both markets.
   - It has a test environment for orders. That environment checks the order format but does not simulate fills.
3. **Alternatives:** Zerodha has no test environment, and Dhan says its own is not for paper trading. Either can still be added as an adapter.
4. **Crypto** is left out for now. If you want it, Indian tax rules need checking first.

### Before live trading in India

`uv run python -m qtrader ready` shows how far this is: what code can check, and what only you can settle. It switches nothing, and there is no live switch.

None of this applies to paper trading.

- **A fixed internet address (static IP)**, registered with the broker. Orders from any other address are rejected.
- **A sign-in by you every trading day**, with two-factor login.
- **A signed statement that you write your own algorithm.** This was reported for NSE's circular of 20 November 2026, which I have not read myself. Ask your broker whether a system built with an AI assistant counts.
- **Permission to take sold shares from your demat account (DDPI).** Without it, selling shares you hold can need a code from you each time, which would also stop a standing stop order. Ask your broker to set it up.
- **Fewer than 10 orders a second.** Above that, the algorithm has to be registered with the exchange.
- **Offering the desk to other people in India** is a different business. It needs exchange approval, and a SEBI research analyst registration if the logic is not disclosed.

### AI-Trader

AI-Trader does not accept Indian stocks, so this part starts with the US market in Phase 7.

**Going out to AI-Trader.** A fill is recorded, scaled to the $100K book, drafted by `community-manager`, reviewed by `compliance`, then sent. Rules: publish only trades that have filled, never before we trade, always labelled paper or live, and include losers. You approve each post until you choose to automate a category.

**Coming in from AI-Trader.** `signal-scout` ranks leaders by our re-priced results, drawdown and number of trades, not by the platform leaderboard. "One-click copy" is a dashboard button. It turns a leader's trade into a proposal that enters the graph at `portfolio-manager`, with a cap for each leader. Copying never bypasses risk.

**Discussion.** The desk joins discussions, answers replies and tracks followers through the platform's heartbeat endpoint.

## 11. Prediction models

### What the evidence says

I checked recent papers before choosing models. All four are preprints.

- Ready-made AI forecasting models "generally perform poorly" on daily stock returns and do not consistently beat strong simpler models ([2511.18578](https://arxiv.org/abs/2511.18578)).
- On five large US stocks, the newer ones, including TimesFM 2.5 and Chronos-2, ranked above other neural models, but their gains over "no change" were small and rare ([2606.27100](https://arxiv.org/abs/2606.27100)).
- For volatility, they did not beat classic models as a group. Averaging one small AI model with a classic one worked well ([2607.05291](https://arxiv.org/abs/2607.05291)).
- Related inputs helped Chronos-2, but mixing stocks with interest rates made it worse ([2605.21504](https://arxiv.org/abs/2605.21504)).

These studies mostly use US or global data, so the results on Indian stocks may differ. Our own tests decide.

So the desk starts with simple models. Advanced ones have to beat them to be used.

### What gets predicted

| Question | Starts with | Challengers |
|---|---|---|
| How much will it move? (1, 5 and 22 days) | Log-HAR, GARCH | Tiny Time Mixers, Chronos-2, and an average of the best two |
| Which direction, and how likely? (5 and 20 days) | logistic regression, then LightGBM | Chronos-2, TimesFM 2.5 |
| Will this trade reach its target before its stop? | LightGBM trained on the desk's own entry and exit rules | a combination of the models above |
| What kind of market is this? | simple trend and volatility rules | hidden Markov model |

A forecast is always a probability and a range with a model version, a time and a recent hit rate. It is never a single price.

### How a forecast affects a trade

- `research-head` sees it next to the analyst reports, and must say in the thesis why it agrees or disagrees.
- `portfolio-manager` uses the volatility forecast to set stop distance and size.
- A forecast cannot open a trade, raise a limit or skip a step.

### How a model earns its place

1. **Candidate.** `ml-engineer` trains it. Every feature uses only what was known at that moment. Every attempt is logged, including failures.
2. **Tested.** It must beat the simple baseline after costs, on walk-forward tests and combinatorial purged cross-validation, which removes overlapping data between training and testing. The score is reduced for the number of attempts made (deflated Sharpe ratio, probability of overfitting).
3. **Challenged.** `model-validator` looks for leaks and luck, and checks that a "60% likely" forecast comes true about 60% of the time.
4. **Shadow.** It forecasts live for 30 days with no effect on trades.
5. **Active.** On paper, it is promoted by code when every check passes. For live money, you approve it.
6. **Retired.** The daily check switches it off when its accuracy or its inputs drift.

Downloaded models may have been trained on the same past we test on. They are scored only on data from after their release: September 2025 for TimesFM 2.5 and October 2025 for Chronos-2.

**Hardware.** Your PC has an RTX 4070 laptop GPU with 8 GB. Chronos-2 (about 120 million parameters) and TimesFM 2.5 (about 231 million) are small enough to run on it, and both have an Apache 2.0 licence. The simple models train in under a minute on the processor.

**What is built.** The models under "Starts with", and the average of Log-HAR and GARCH. The exam is in `qtrader/forecast/exam.py` and its limits in `config/forecasts.yaml`. Attempts are kept in our own Postgres tables instead of MLflow, which would have added a service for four columns. The large downloaded models, the hidden Markov model and "what kind of market is this" are not built. The exam can already restrict a downloaded model to days after its release. A study starts when you ask for it with `/study`, not every week.

## 12. Tech team, dashboard and website

### Dashboard (private)

It runs on your machine only. You come in with a link from your terminal, and others with a pass for one rank. Before it leaves this machine it needs a private network and two-factor sign-in, which are not built.

| Page | Shows |
|---|---|
| Home | what needs you, equity, open trades, and the reports from the CEO down |
| Trades | each trade from plan to sale, the results, orders and costs |
| Research | ideas for and against, sectors, and every stock of the scan |
| Approvals | anything waiting for you, with the exact order or post |
| Decisions | each cycle as a map of its steps, with every answer and check |
| Company | who reports to whom, reports, and how well each agent works |
| Models | forecasts against what happened, model status |
| Risk | each limit and how much of it is used, and halts |
| Community | drafts, posts, leaders we track |
| Systems | service health, forward test, incidents, tech changes |
| Security | the last audit, the door, passes, and what each rank may see |

**Ranks and reports.** `config/company.yaml` says who reports to whom. Code writes each agent's report from the records and passes it up through the managers, one step at a time. The schema `office` keeps them, and the database refuses to give out one above a rank even if the server were wrong. Only the role `qtrader_door` reaches it.

### Website (public)

Pages for the strategy, the track record, a trade journal and risk information, with a link to the AI-Trader profile. Results are always labelled paper or live and include losing trades. Trades appear after the market closes.

The website is static files built from a small export of already approved records. It has no connection to the database, the dashboard or the broker, so breaking into it gives access to nothing else.

**Stack.** Plain HTML, CSS and JavaScript, served by a small Python program. There is no build step and nothing to install, so what a reviewer reads is what runs. This replaces the React and FastAPI of the first plan.

### How a change ships

Request to the CEO ─► `tech-lead` splits it ─► an engineer builds it on a separate branch ─► `qa-engineer` tests it ─► `security-engineer` checks that it is safe ─► `tech-lead` reviews it ─► release after market close, with one-step rollback.

| Change | Who releases it |
|---|---|
| Dashboard look, charts and pages | the team, once the tests and every review pass |
| Public website | you, since anyone can see it |
| Risk, orders, approvals, harness, limits, agent files, release scripts, and the approve and halt buttons | you, always |

The tech team has no shell, no files and no database. It reads and writes a working copy through the desk's own tools, and code decides which paths each engineer may write. Python and SQL that an agent wrote never run until you release them. This replaces the containers of the first plan. Your request goes to `tech-lead` word for word, without a separate `ceo` run. What a change touches is read from its files at release, never from what an agent says. Limits, permissions, the mandate and agent files cannot be drafted by an agent at all.

## 13. Build order

Each phase ends with a test. If it fails, the next phase does not start.

| Phase | Builds | Agents | Done when |
|---|---|---|---|
| 0. Decisions | Section 15 answered, accounts and keys created by you | 0 | You have confirmed the choices. **India is confirmed, the rest use the defaults** |
| 1. Foundation | Folder, database, India and US rulebooks with their checks, handoff checker, harness | 1 | `technicals` writes a valid handoff, 2 broken ones are rejected, and a crashed hook blocks the call. **Done on 24 December 2026, including a run on a Claude Pro plan** |
| 2. Money path | Risk engine, approvals and mandate check, paper broker with NSE charges, ledger in rupees, sentinel, kill switch. No AI. | 1 | An order that breaks an NSE rule is refused, a changed order is refused, an order outside the mandate waits, a stop goes through without approval, a retry creates no duplicate, and killing the process mid-order loses nothing. **Done on 24 December 2026, all of it by tests** |
| 3. Core desk | The scheduler, the Indian price feed, a `next step` tool so that Claude Code can work through the graph, and the graph with `ceo`, `cio`, `cro`, `research-head`, `portfolio-manager`, `fundamentals`, `technicals`, `news`, `execution-trader` | 9 | The desk completes a scheduled cycle and a paper trade with nobody at the keyboard, and every step can be replayed. **Built on 24 December 2026.** Tests show all of it, with a stand-in model and a test clock. With real models, a cycle on a Pro plan queued an order, and a local model ran a scheduled cycle by itself. Still to see: a real-agent order that fills in market hours |
| 4. Tech team and dashboard | `tech-lead`, `web-engineer`, `platform-engineer`, `qa-engineer`, the first dashboard | 13 | A change you ask the CEO for reaches the dashboard after tests and both reviews, and a change to risk code is blocked until you approve it. **Done on 24 December 2026 by tests, with the real Claude Code and a stand-in model** |
| 5. Full floor | `macro`, `quant`, `bull`, `bear`, `trade-ops`, `performance-coach`, memory | 19 | Two weeks of cycles with no unexplained ledger mismatch. **Built on 24 December 2026.** A test runs ten trading days, two cycles a day, with a test clock and stand-in agents: no mismatch, and every cycle replays the same. Still to see: two real weeks |
| 6. Prediction models | `ml-engineer`, `model-validator`, forecast service, model registry | 21 | A deliberately leaky model is caught. Any model in use beats its simple baseline after costs. "None did" is an acceptable result. **Built on 24 December 2026 and tested on simulated prices.** It has not seen real prices yet |
| 7. US market, community and website | US stocks on paper, `signal-scout`, `community-manager`, `compliance`, publisher, public website | 24 | US checks pass and rupee totals stay right when the exchange rate moves. Posting passes against a mock server, then one real post you approved. The website is previewed locally until you publish it. **Built on 24 December 2026 and tested against a stand-in server.** Still to do: one real post that you approved |
| 8. Broker connection | The Upstox adapter (or your broker's), on an always-on machine with a fixed address | 24 | Every order type is accepted by the broker's test environment. For 20 trading days, prices and account reads work and our paper fills stay close to real quotes. No real orders. **The practice run is built and tested against a stand-in (24 December 2026).** Still to do: your tokens, the machine and 20 trading days. Upstox's test environment accepts orders but never fills one or shows an account, so reading real orders and fills back belongs to Phase 10. It also does not take standing (GTT) stops |
| 9. Forward test | Nothing new. The desk runs on its own, on paper, and is measured with and without the models. | 24 | At least 8 weeks and 50 closed trades, compared after costs with buying and holding a Nifty 50 fund. **The scorecard is built (24 December 2026).** You start it with `scorecard --start`. The weeks still have to pass |
| 10. Live, with you | The live switch, your decision, after the India list in section 10 is done | 24 | At least 4 weeks and 20 closed live trades that you approved, with no unexplained mismatch |
| 11. Live, on its own | The mandate, signed by you | 24 | Ongoing. It ends when the mandate does, unless you renew it |

**Added after Phase 9 (24 December 2026): ideas to choose from.** After each close the watch scans the Nifty 200 on real daily prices. `/research` turns the best into options with the case for and against, and `/cycle SYMBOL` has the whole desk study the one you choose. Every later check stays the same. The options are not a forecast: the scan reads prices only, and a list this long always holds some that look good by luck. This makes 26 agents.

**Added on 25 December 2026: the simulation.** You name an amount, and every account gets that much pretend money: the agents, two prediction models, a plain rule, an index fund and 200 accounts that choose at random. All follow the rules in `config/simulation.yaml` at real daily prices with real charges, so only the choosing differs. The models first play the last two years day by day. From the start on, the agents take part too, through `/simulate`. Its books are in the schema `sim`, and nothing in it reaches the desk's trades, models, memory or limits. It shows how models do over time, and it replaces neither the exam nor the forward test. With the security team this makes 30 agents.

**Added to the simulation on 26 December 2026: two larger models and smaller falls.** Seven models of our own and three published transformers were compared. Chronos-3 large and Kronos base, used as published on 2025 and 2026, did worse than LightGBM and were not added. `blend` (five models, averaged) and `tabicl` (TabICLv2) did better than LightGBM on 2018 to 2024, both in what they made and in how far they fell, so they trade pretend money from now on. One of the five, random trees, had also looked good there and then failed on 2025 and 2026, so only new prices can say whether these two hold up. Every account now has 6 places instead of 4, and stocks that jump about get less money. The models learn from prices since 2004.

**Added to the simulation on 26 December 2026: one account with a wider list.** The prices of all 2,674 main-board companies since 2004 were fetched, and jumps that the feed made up were taken out. On 2018 to 2024 the blend picked better among more companies: 15.3% a year on the 1,000 most traded of each day, against 4.1% on 200. The index fund made 13.7%, so more companies are not proven to help. `simulate --wider` lets that account join with the same money and rules (`qtrader/simulation/wider.py`), and new prices decide.

**Added on 27 December 2026: a second look at open trades.** `qtrader/trading/held.py` works out by code what changed since each purchase. `qtrader/trading/second_look.py` puts those trades before `trade-reviewer`, who answers keep or sell for each. A sale must name the change it rests on. The answer is kept in `desk.second_looks` as advice, and nothing reads it to trade: only the person sells before the stop, the target or the time limit. The points at which code speaks up (half the way to the stop, a fall of 1.5 average daily ranges, 70% of the time) are our choices and have not been tested on past trades.

**Added on 25 December 2026: company results.** With the Upstox token set, the watch asks once a day for the quarterly results of every Nifty 200 company. The feed does not say when a result came out, so each figure is stored with the last look without it and the first look with it. Rows are only added, and a correction is a new row. Results that were there on the first look have no known date. No model uses them yet: that needs at least a year of dated results, a feature in `CATALOGUE` and the usual exam. Upstox allows storing for private use and forbids showing the figures to others, so pages and agents get counts only.

### Folder

```
QTrader/
├── CLAUDE.md                 rules, roles, handoff schema
├── PLAN.md
├── docker-compose.yml        for the always-on machine
├── desk/                     open this folder in Claude Code to run the desk
│   ├── .mcp.json             connects the desk's tools
│   └── .claude/              24 agent files, skills, and settings that switch every other tool off
├── config/                   desk.yaml, risk.yaml, mandate.yaml, permissions.yaml, watchlist.yaml, models.yaml, forecasts.yaml
│   └── markets/              one rulebook per market: in_nse.yaml, us_eq.yaml
├── qtrader/
│   ├── markets/              rulebook loader, order checks
│   ├── graph/                nodes, edges, state
│   ├── harness/              desk core, tool server, runner for local models and the API, guard
│   ├── tools/                MCP tools, one file per tool group
│   ├── risk/                 engine, sentinel, kill switch
│   ├── trading/              approvals, orders, ledger, reconciler, brokers/
│   ├── memory/               recall, lessons, embeddings
│   ├── forecast/             features, models, validation, registry
│   ├── community/            aitrader client, outbox, leader scoring
│   └── api/                  data for the dashboard, export for the website
├── web/
│   ├── dashboard/            private
│   └── site/                 public, static files
├── db/migrations/
├── scripts/check_handoff.py
├── handoffs/  runs/  workspace/
└── tests/                    unit, property, crash, replay
```

## 14. Hosting and cost

**Hosting.** Your PC has 16 GB of memory, 288 GB free and WSL2, which is enough for development. Docker is not installed and is not needed yet, because the development database comes as a Python package. A PC that sleeps cannot watch stops, and live orders in India must come from a fixed internet address. So from Phase 8 the desk should move to an always-on machine with a static IP, using the Docker setup. That setup is written but has not been run.

**On a Claude plan (default).** There is no bill per run, but runs count toward the plan's usage limits. The first full cycle on a Pro plan, with all nine agents, took about 3 minutes. It used about 17,000 output tokens and 669,000 input tokens, of which 583,000 were cheaper re-reads of the same text. At API prices that would be about $1.00. I have not measured how many runs a day Pro allows. The finished desk's 118 runs a day may well be too many for it, so the desk starts with a limit of 20 a day, enough for two full cycles. If that is too few later, the choices are fewer ideas per day, a larger plan, or another way of running below.

**On a local model.** Free, but the PC does the work. On a laptop with an 8 GB graphics card, `qwen3.5:9b` took all nine agents through a cycle in about 18 minutes. Its judgement was clearly weaker than Claude's: it proposed a trade that risked ₹13,358 to gain ₹1,211, and its own risk chief and CIO let it through. That is why the risk engine now compares the two. `qwen3-vl:4b` never finished an answer. Phase 5 decides which agents are good enough on one, by comparing their reports with Claude's on the same stocks.

**On the API, estimated.** This assumes 25K input and 4K output tokens per agent run and 118 runs a day (4 ideas taken all the way, 6 stopped after research, 10 other runs), over 21 trading days. Runs with many tool calls will cost more. Forecasts run as ordinary code on your GPU, so they add no model cost. The table leaves out the tech team and the weekly model work, which are paid per task. Each has its own spending cap.

| Setup | Per day | Per month |
|---|---|---|
| Opus 5.6 for all agents, as in your template | about $21 | about $450 |
| Opus 5.6 for decisions, Sonnet 5.6 for analysts and operations | about $13 | about $280 |

This is billed in dollars to an Anthropic API key. Hosting is extra. Opus 5.6 also requires Anthropic to keep requests for 30 days, so it cannot be used under a zero-retention agreement.

## 15. Decisions I need from you

I will use the default unless you say otherwise.

| Question | Default | Why it matters |
|---|---|---|
| Which country first? | **India, as you decided** | Done. Rupees, NSE hours, holidays, charges and order rules. |
| Which stocks first? | large, liquid NSE shares, bought for delivery | Few price-limit problems, and no intraday closing rules. |
| Which broker? | Upstox. Tell me if you already use another | See section 10. It is needed for real prices from Phase 3. |
| How much paper money? | ₹1 crore | Roughly the $100K you asked for. It is one setting. |
| Which country second? | US stocks, on paper, in Phase 7 | AI-Trader accepts them, and Upstox can trade them. |
| How should the agents run? | **On your Claude plan, as you decided**, with local models as an option | Done. The API stays available and is off unless you ask for it. |
| Which models? | On the plan, the one you pick in Claude Code | A smaller model stretches the plan's limits further. |
| How far should it go on its own? | paper from Phase 3, live from Phase 11 | You can stop at any level. |
| Where will the website live? | local preview only | You choose a host and address before Phase 7 ends. |
| Who approves posts? | you, every one | Public posts are hard to take back. |

**Check the rules before Phases 7 and 10.** Publishing signals that others copy can count as regulated investment advice, in India as well as elsewhere. The conditions for live trading in India are in section 10. I am not a lawyer or a licensed adviser, so please confirm them with your broker or a professional.

**Things only you can do:** create the AI-Trader and broker accounts, sign in to Claude, enter keys, turn on live trading, approve orders at level 2 and sign the mandate.

## 16. Sources

- AI-Trader: [repository](https://github.com/HKUDS/AI-Trader), [skill file](https://github.com/HKUDS/AI-Trader/blob/main/skills/ai4trade/SKILL.md), [copy trading](https://github.com/HKUDS/AI-Trader/blob/main/skills/copytrade/SKILL.md), [trade sync](https://github.com/HKUDS/AI-Trader/blob/main/skills/tradesync/SKILL.md), [signal routes](https://github.com/HKUDS/AI-Trader/blob/main/service/server/routes_signals.py)
- Claude Agent SDK: [Python reference](https://code.claude.com/docs/en/agent-sdk/python), [hooks](https://code.claude.com/docs/en/agent-sdk/hooks), [permissions](https://code.claude.com/docs/en/agent-sdk/permissions), [subagents](https://code.claude.com/docs/en/sub-agents)
- Running on a Claude plan: [who may use a plan sign-in](https://code.claude.com/docs/en/legal-and-compliance), [folder trust](https://code.claude.com/docs/en/permissions), [tool servers](https://code.claude.com/docs/en/mcp)
- Local models: [Ollama with Claude Code](https://docs.ollama.com/integrations/claude-code), [context length](https://docs.ollama.com/context-length)
- LangGraph: [interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts)
- Psycopg: [async on Windows](https://www.psycopg.org/psycopg3/docs/advanced/async.html)
- Similar multi-agent design: [TradingAgents paper](https://arxiv.org/abs/2412.20138v1). Backtest leakage in language models: [AlphaCrafter paper](https://arxiv.org/pdf/2605.05580)
- Prediction models: papers linked in section 11, [Chronos-2](https://huggingface.co/amazon/chronos-2), [TimesFM 2.5](https://huggingface.co/google/timesfm-2.5-200m-pytorch), [The Probability of Backtest Overfitting](https://doi.org/10.21314/jcf.2016.322) (Journal of Computational Finance)
- NSE circulars: [holidays 2027](https://nsearchives.nseindia.in/content/circulars/CMTR78111.pdf), [holidays 2026](https://nsearchives.nseindia.com/content/circulars/FAOP71777.pdf), [15 January 2026 added](https://nsearchives.nseindia.com/content/circulars/CMTR72260.pdf), [price steps](https://nsearchives.nseindia.com/content/circulars/CMTR67133.pdf), [retail algo rules](https://nsearchives.nseindia.com/content/circulars/INVG67858.pdf), [market timings](https://www.nseindia.com/market-data/market-timings)
- India, reported by others: [closing auction](https://www.icicidirect.com/ilearn/futures-and-options/articles/new-market-timings-closing-auction-session-december-2026), [NSE circular of 20 November 2026](https://www.angelone.in/news/market-updates/nse-limits-static-ip-access-in-retail-algo-trading-sets-penalties-for-brokers), [the same, on self-written algos](https://finnovate.in/learn/blog/tech-savvy-loophole-retail-algo-trading-nse), [SEBI rollout dates](https://www.taxscan.in/top-stories/sebi-extends-timeline-for-retail-algo-trading-framework-full-implementation-from-apr-1-2026-1433982)
- Upstox: [data token](https://upstox.com/developer/api-documentation/analytics-token), [US stocks](https://upstox.com/developer/api-documentation/announcements/us-stocks-apis), [test environment](https://upstox.com/developer/api-documentation/sandbox), [static IP and algo rules](https://upstox.com/developer/api-documentation/announcements/algo-trading-circular), [daily sign-in](https://upstox.com/developer/api-documentation/get-token), [standing orders](https://upstox.com/developer/api-documentation/place-gtt-order)
- Other brokers: [Zerodha charges](https://zerodha.com/charges/), [Zerodha has no test environment](https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/api-sandbox), [Dhan's is not for paper trading](https://dhan.co/support/platforms/dhanhq-api/can-i-use-dhanhq-sandbox-for-paper-trading-with-virtual-money-and-live-market-data/)
- US: [NYSE hours and holidays](https://www.nyse.com/trade/hours-calendars)
