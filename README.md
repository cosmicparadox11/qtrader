<p align="center"><img src="docs/images/banner.svg" alt="QTrader: a trading company where every employee is an AI agent. Pretend money only." width="100%"></p>

<p align="center">
<a href="#start-in-five-steps">Start</a> ·
<a href="#what-to-do-and-when">What to do and when</a> ·
<a href="#how-a-trade-is-made">How it works</a> ·
<a href="#your-companys-website">Website</a> ·
<a href="#your-controls">Controls</a> ·
<a href="#when-something-does-not-work">Help</a> ·
<a href="#disclaimer">Disclaimer</a>
</p>

> [!WARNING]
> **This is an experiment with pretend money. It is not investment advice.** QTrader cannot place a real order: no such switch is built. AI agents make mistakes, simulated results do not show what real money would have done, and nothing here promises a profit. Read the [full disclaimer](#disclaimer) before you use it.

QTrader is a small trading company that runs on your computer. Its 31 employees are AI agents: analysts who study a stock, a bull and a bear who argue about it, a risk officer who may say no, and a CEO. Program code holds the money and the rules. You own the company.

It starts with Indian stocks on the NSE, in rupees, with ₹1 crore of simulated money. You can run it with your own Claude plan or with a free model on your own computer.

| You want to | Type this in the desk window |
|---|---|
| 💡 Get stock ideas, with the case for and against each | `/research` |
| 🔬 Have the whole desk study a stock, and perhaps buy it on paper | `/cycle ABB` |
| 📈 Have only a chart explained | `/analyse DEMO` |
| 🤔 Hear whether to keep or sell what the desk holds | `/review` |
| 🎮 Let the agents trade a simulation against an index fund and luck | `/simulate` |
| 🧠 Look for a better prediction model | `/study` |
| 🛠️ Change the website or the desk itself | `/change` and what you want |
| 🔒 Have its security checked | `/security` |
| 💬 Read AI-Trader and draft posts | `/community` |

## Start in five steps

**You need** a Claude plan that includes Claude Code (Pro or higher). You need no API key and no Console account. To use a free local model instead, see [Other ways to run it](#other-ways-to-run-it). QTrader has been built and tried on Windows 11 only.

### 1. Install two things

- [uv](https://docs.astral.sh/uv/getting-started/installation/), which brings Python and the database
- [Claude Code](https://code.claude.com/docs/en/quickstart), version 2.1.295 or newer. Older versions ignore one of the desk's safety settings

### 2. Set up the desk

Download this folder, open a terminal in it, and run these one after the other:

```
uv sync
```

```
uv run python -m qtrader setup
```

This creates the database, adds the made-up stocks `DEMO`, `DEMOUP` and `DEMOUS`, and checks that the tools start. The first time takes a minute or two.

### 3. Start the watch, and leave its window open

```
uv run python -m qtrader watch
```

This program has no AI in it. It fetches prices, sends paper orders and sells at the stop or target. **Without it no cycle starts, and nothing guards an open trade.**

### 4. Open the `desk` folder in Claude Code

Not this folder, but the one named `desk` inside it. In the desktop app, choose it as the project folder in the Code tab. In a second terminal:

```
cd desk
```

```
claude
```

The first time, Claude Code asks you to sign in, to trust the folder and to approve the tools named `desk`. Say yes to all three, or every desk tool is refused.

### 5. Ask for ideas, then choose

```
/research
```

The first scan of 200 stocks starts with the watch and takes a few minutes. You then get up to five options, each with the case for and against. Nothing is bought.

Try a whole cycle with a made-up stock first. It needs no token:

```
/cycle DEMOUP
```

For a real one, such as `/cycle ABB`, set up the free token under [Real stocks](#real-stocks).

**To see it all as a website**, open another terminal in this folder:

```
uv run python -m qtrader dashboard
```

## What to do and when

| When | What you do | Why |
|---|---|---|
| ☀️ **Trading days, before 09:15 IST** | Check that the watch is running. Type `/research` or `/cycle` | The watch checks the market's rules from 08:00. Without that check no real stock is bought that day |
| 👀 **While the market is open** | Look at **Needs you** on the Home page | A trade outside your mandate waits for your yes or no |
| 🤔 **When a trade says "nobody has looked at this yet"** | Type `/review`, then decide yourself | The advice sells nothing. Only you can sell early |
| 🌙 **In the evening** | Type `/simulate`, if you started a simulation | A choice counts only if it is made before the next opening |
| 📅 **Once a week** | Read the Risk and Decisions pages, and run `uv run python -m qtrader audit` | It shows whether any past record was changed |
| 🗓️ **Once a month** | Type `/security` | It looks for weak spots in the desk itself |
| 🛑 **When something looks wrong** | Run `uv run python -m qtrader halt` | It stops everything, stops included. `resume` ends it |

**Good to know:** a full cycle takes 14 to 17 agent runs and counts towards your plan's normal limits. The desk stops at 40 runs a day.

## How a trade is made

<p align="center"><img src="docs/images/one-idea.svg" alt="Eight steps: you ask, four analysts study, bull and bear argue, the research head decides, the portfolio manager plans the trade, code checks every limit, risk officer and CIO review, and the watch buys on paper. The idea can end at five of them." width="100%"></p>

Expect most cycles to end without a trade. That is a normal result and not a fault.

<p align="center"><img src="docs/images/who-decides.svg" alt="Agents propose: they read, argue and advise, and have no broker key. Code enforces: it checks limits, sends paper orders and sells at the stop. You decide: limits, early sales, posts and code changes." width="100%"></p>

**The limits in code:**

| Limit | Value |
|---|---|
| Most that one trade may lose at its stop | 0.5% of the money |
| Most in one stock | 10% |
| Lost in one day, then no new trades until the next | 2% |
| Below the peak, then stopped until you resume | 8% |

They are in `config/risk.yaml`, and no agent can change them. A price can jump past its stop overnight, so a real loss can be larger than planned.

<details>
<summary><b>Every step of a cycle, and who does it</b></summary>

1. If the books and the broker's differ, `trade-ops` finds out why. The cycle ends there, and trading stays halted until you run `resume`.
2. `macro` judges the economy, once a day. `ceo` picks a stock.
3. `technicals`, `fundamentals`, `news` and `quant` study it. If none of them sees a reason to buy, the idea ends.
4. `bull` and `bear` argue for and against. `research-head` decides, and may ask them for one more round.
5. `portfolio-manager` builds a trade, code checks it against every limit, `cro` and `cio` review it, and `execution-trader` plans the order.
6. `performance-coach` looks back on trades that have closed. A lesson reaches the other agents only after 5 closed trades support it. Code counts them.

One cycle uses 14 agent runs, or up to 17 with a second round. `config/permissions.yaml` allows 40 a day on a plan, which is two cycles.

The watch fetches interest rates and the dollar rate from the New York Fed, the US Treasury and the European Central Bank. India's repo rate and inflation are in `config/macro.yaml`, with their sources. They run out on the day a newer figure is due (inflation on 12 January 2027, the repo rate on 4 February 2027). Then `macro` is told that they are missing until you put in the new ones.

</details>

<details>
<summary><b>Keep or sell: the second look at an open trade</b></summary>

The watch sells at the stop, the target or the time limit by itself. In between, code notices when something changes on a trade you hold: the price has gone half the way to the stop, closed below its 50-day average or fallen unusually far in a day, the time is running out, or there is news. The Trades page then says so. Type `/review`, and one agent reads why the desk bought it and what changed, and says keep or sell. It is advice: only you can sell early, with the button on the controls page or `uv run python -m qtrader close SYMBOL`. If nothing has changed, no agent runs.

</details>

## Your company's website

<p align="center"><img src="docs/images/page-home.png" alt="The Home page with the money, what needs you, open trades and the market's day" width="100%"></p>
<p align="center"><sub>Home. All pictures show example data and made-up stocks. They are not results.</sub></p>

<table>
<tr>
<td width="50%"><img src="docs/images/page-research.png" alt="The Research page with three stocks, each with the case for and against"></td>
<td width="50%"><img src="docs/images/page-company.png" alt="The Company page with the agents as robots, sorted by who reports to whom"></td>
</tr>
<tr>
<td align="center"><sub>Research: every idea comes with the case against it</sub></td>
<td align="center"><sub>Company: who reports to whom, and how each is doing</sub></td>
</tr>
</table>

```
uv run python -m qtrader dashboard
```

It opens the website of your company in your browser, prints two links and keeps running until you press Ctrl+C. The first link works for you alone, so keep it to yourself.

- **Website:** the money, trades, research, decisions, reports, limits, health and security of the desk. It only shows, and it stays up to date by itself.
- **Controls:** approve or refuse a trade or a post, copy a trade, sell, halt, resume, and release or undo a change. Keep this link to yourself.

Both work on this computer only.

**Ranks.** You are rank 1, the CEO is rank 2, and so on down. Everyone sees the pages of their job and the reports of the people below them. At the top right you can look at the site as any of them. The order is in `config/company.yaml`, which only you edit.

**Reports.** While the dashboard runs, code collects a report from every agent every 5 minutes, from the bottom up. Each manager gets those of the people directly below. This uses no agent run.

**Passes.** To let somebody look with the rank of one employee, on this computer:

```
uv run python -m qtrader pass ceo "their name" --days 7
uv run python -m qtrader passes
uv run python -m qtrader passes --end 1
```

A pass cannot press a button. The Security page shows who came in and who was turned away.

## Try it with pretend money

```
uv run python -m qtrader simulate --amount 10000
```

This gives ₹10,000 of pretend money each to the agents, four prediction models, a plain rule, an index fund and 200 accounts that choose at random. All trade real prices by the same rules, so you can see who does better than luck. It needs no token. The first time takes about a quarter of an hour.

<details>
<summary><b>How the simulation works, and its larger models</b></summary>

This gives ₹10,000 of pretend money to each of these, and lets them trade real prices of the Nifty 200 by the same rules: the agents, four prediction models, a plain rule, an index fund, and 200 accounts that choose at random. It needs no token and takes about a quarter of an hour the first time, because it fetches prices since 2004. The models first trade the last two years day by day, knowing only what was known then. After that everybody begins again, and the agents take part. Type `/simulate` in the desk window in the evening to have them choose. The watch takes in each new close by itself.

Each account has 6 places, and a stock that jumps about gets less than a whole place.

One of the models, TabICLv2, is a transformer for tables that others trained. It needs PyTorch (about 5 GB on disk), so it lives in a folder beside this one, and without that folder it is left out. To add it, run these in the QTrader folder before you start a simulation:

```
uv venv --python 3.11 ../qtrader-models/.venv
uv pip install --python ../qtrader-models/.venv torch==2.16.0+cu132 --index-url https://download.pytorch.org/whl/cu132
uv pip install --python ../qtrader-models/.venv tabicl==2.2.1
uvx hf download jingang/TabICL tabicl-regressor-v2-20260212.ckpt --local-dir ../qtrader-models/weights/tabicl
```

The second line is for an NVIDIA graphics card. Without one, install plain `torch==2.16.0`, which is slower. QTrader uses the file only if it is exactly the one that was checked.

One more account can choose from a wider list: the same blend, among the 1,000 most traded of all main-board companies. It has to join before the first opening after the start:

```
uv run python -m qtrader simulate --wider
```

The first time this fetches the prices of about 2,700 companies since 2004, which takes about two hours and 1 GB on disk. After that the watch keeps it up to date with the others. Every fifth trading day this takes about half an hour, because the prices of 1,650 companies are fetched. On 2018 to 2024 this account made 15.3% a year and the index fund 13.7%, so do not expect it to win.

The Simulation page shows who does best, and how good each model's forecasts are over time. Compare every result with the index fund and with luck. The list holds only companies that are large today, so the past looks better than it was. Nothing in the simulation reaches the desk's own trades.

</details>

## Real stocks

Real prices, news and company figures come from Upstox, through a free token that can only read. It cannot place orders. You need your own Upstox account.

1. Create an [Analytics Token](https://upstox.com/developer/api-documentation/analytics-token) on Upstox's Developer Apps page. It lasts a year.
2. Copy `.env.example` to `.env` and put the token after `UPSTOX_ANALYTICS_TOKEN=`. Do not share it or paste it into a chat.
3. Restart the watch. `/cycle SYMBOL` now adds any stock of the Nifty 200 by itself. Add another stock like this:

```
uv run python -m qtrader add-stock RELIANCE
```

   With the token set, the watch also collects the quarterly results of all Nifty 200 companies once a day. It keeps each figure with the day it was first seen, because Upstox does not say when a result came out. The Models page shows how far this is. No model uses the results yet. Upstox allows you to store them for your own use only, so do not pass your database on.
4. Take `DEMO` and `DEMOUP` out of `config/watchlist.yaml`, then restart the watch and the desk window.

The market scan runs on Upstox's real daily prices. Live prices, news and figures have been tested against a stand-in built from Upstox's documentation, not yet with a real token.

If a stock's price jumped by more than 25% in a day, the scan and the rule tests use only the days after it, because it may be a split that nobody adjusted for. A stock with a jump in the last year is left out. The settings of the scan are in `config/research.yaml`.

You can also import daily prices from a CSV file with `import-bars`, but that is enough for `/analyse` only. A cycle also needs news, company figures and live prices.

<details>
<summary><b>US stocks, on paper</b></summary>

They trade on paper only, and the books stay in rupees. Each fill keeps the dollar rate it used, with 0.5% taken off for changing the money. That 0.5% is my assumption, in `config/desk.yaml`.

1. Make a free [Alpaca](https://alpaca.markets) paper account and put its key pair into `.env`. It is used for prices and news only.
2. Put a name and an email address after `SEC_CONTACT=`. The SEC asks for one from programs that read its company figures.
3. Run `uv run python -m qtrader add-stock AAPL --market US_EQ`.
4. Add `US_EQ` to `markets` in `config/mandate.yaml`. Without that, every US trade waits for you.

</details>

## Other ways to run it

<details>
<summary><b>A free local model on your own computer</b></summary>

The model runs on your own computer, with no account and no cost per run. Expect weaker analysis and slower runs.

1. Install [Ollama](https://ollama.com/download) and a model that [can use tools](https://ollama.com/search?c=tools).
2. In Ollama's settings, set the context length to 16k or more. On graphics cards with less than 24 GB it starts at 4k. That is too little, so the desk refuses to run.
3. Put the model's name under `local` in `config/models.yaml`. `ollama list` shows it. For example, `model: qwen3.5:9b`.

```
uv run python -m qtrader cycle --on local
```

Tested on a laptop with an 8 GB graphics card:

| Model | Result |
|---|---|
| `qwen3.5:9b` | Took the nine agents of an earlier version through a cycle in about 18 minutes. A Pro plan took 3. Its judgement was clearly weaker: it proposed a trade that risked ₹13,358 to gain ₹1,211, and none of its reviewers noticed. A limit in `config/risk.yaml` now refuses such trades. |
| `qwen3-vl:4b` | Never finished an answer. |

A run that fails ends as `blocked` and is never passed on as a result.

To make this the default, set `run_on: local` in the same file. The watch then starts the cycles on time.

</details>

<details>
<summary><b>An API key, billed per use</b></summary>

This is billed per use, up to $1.50 a run and $5 a day. Copy `.env.example` to `.env`, put your key in it, and run:

```
uv run --env-file .env python -m qtrader cycle --on api
```

The default API model, Claude Opus 5.6, requires Anthropic to keep requests for 30 days.

</details>

<details>
<summary><b>Cycles that start by themselves</b></summary>

- **On a Claude plan**, make a scheduled task in the Claude app that opens the `desk` folder and says `/cycle`, for example on weekdays at 08:45. The app must be open, the PC awake and the watch running.
- **On a local model or the API**, the watch starts the cycles by itself, at the times in `config/desk.yaml`.

Every trade needs your approval if it falls outside `config/mandate.yaml`. The mandate ends on 23 January 2027. After that, every trade waits for you until you set a new date.

</details>

## Go further

<details>
<summary><b>Prediction models: /study</b></summary>

In the desk window, type `/study`. `ml-engineer` trains up to 4 models and `model-validator` tries to prove the best one wrong. Code runs the tests and keeps every attempt, because each one makes a lucky result likelier.

- It needs at least 750 days of prices for 2 or more stocks, so it does not work with the made-up stocks. Add real ones first.
- A model that passes forecasts for 30 trading days without anyone on the desk seeing it. If it still beats the simple baseline, code switches it on. If it stops doing so, code switches it off.
- A forecast can inform a trade. It cannot open one, raise a limit or skip a check.
- Finding no model is a normal result. The direction of a price is very hard to predict. How much it will move is easier.

</details>

<details>
<summary><b>Have the desk change itself: /change</b></summary>

In the desk window, type `/change` and say what you want, for example `/change show the cash as a share of the equity`. The tech team plans it, builds it, tests it, checks that it is safe and reviews it, in 5 or more agent runs.

- **A change to the dashboard** goes live by itself, once it has passed and the market is closed. The watch must be running for that.
- **Anything else** waits for you. Read it with `change CH-2026-0001` and put it live with `release CH-2026-0001`. If it changes code, every test runs first, and it is released only if all pass.

The tester, the security engineer and the tech lead get a long change in pages, and the desk takes no verdict from one who has not read them all.

The team cannot touch the risk limits, the mandate, the permissions or the agents' instructions. It tests pages in Microsoft Edge or Google Chrome, so one of them must be installed.

</details>

<details>
<summary><b>Have its security checked: /security</b></summary>

In the desk window, type `/security`. Code makes eleven checks first, such as whether the guards still block, whether a password sits in a file, and whether the packages the desk uses have known weaknesses. `security-auditor` then reads the code for more, and `security-engineer` tries to disprove each finding. It takes 1 or 2 agent runs, changes nothing, and the result is also on the Security page.

- For the package check it sends the names and versions of the desk's public packages to [osv.dev](https://osv.dev), and nothing else. If that does not answer, the report says so.
- Every `/change` also passes `security-engineer`, who has to judge each line that code marks as risky.
- An audit cannot prove that the desk is safe, and it does not look at the rest of your computer.

</details>

<details>
<summary><b>Share trades on AI-Trader: /community</b></summary>

The desk can post its US trades on [AI-Trader](https://ai4trade.ai), answer replies, and look at what others buy. The site does not take Indian stocks.

1. Create an account there yourself, and put its token after `AI_TRADER_TOKEN=` in `.env`. Restart the watch.
2. Type `/community` in the desk window. The team reads what is new and writes drafts.
3. Read each draft with `uv run python -m qtrader posts` or on the controls page. Nothing goes out unless you approve that exact text.

Every trade in a real US stock gets a draft, losers included. If you refuse the post about a purchase, its sale is not posted either.

To have the desk look at someone else's trade, run `uv run python -m qtrader copy` to see the list, then again with a number. The next cycle builds its own trade from it or passes, under all the usual limits, and at most 5% of the equity goes into trades copied from one trader.

</details>

<details>
<summary><b>Make a public page of closed trades</b></summary>

`uv run python -m qtrader website` makes a public page from the closed trades, in percentages, and shows it on this computer. The files are in `.data/site`. Nothing is published. If you want it online, upload that folder to a web host yourself.

</details>

<details>
<summary><b>Practise with Upstox's test environment</b></summary>

The desk keeps trading on paper. Beside that, the watch sends the same orders to Upstox's test environment, compares each paper fill with the prices the market really traded at, and tries to read your account once a day.

1. Make a [sandbox app](https://upstox.com/developer/api-documentation/sandbox/) in your Upstox account and put its token after `UPSTOX_SANDBOX_TOKEN=` in `.env`. It lasts 30 days.
2. Run `uv run python -m qtrader practice --orders` to try every kind of order.
3. Reading the account needs a fixed internet address. [docs/always-on.md](docs/always-on.md) describes the machine for that.

`uv run python -m qtrader practice` shows how far it is. The test environment never fills an order, so it cannot show how a real one would go.

</details>

<details>
<summary><b>The forward test: is the desk better than an index fund?</b></summary>

Start it once the watchlist holds only real stocks:

```
uv run python -m qtrader scorecard --start
```

It compares the desk with holding a Nifty 50 fund for at least 8 weeks and 50 closed trades. If a prediction model is in use, about half of the cycles do not get to see its forecasts, so that you can tell whether they help. `scorecard` shows the numbers at any time. The fund's own buying costs are left out, which makes it slightly harder to beat.

</details>

## Your controls

These work in a terminal in this folder. No agent can use them.

| Command | What it does |
|---|---|
| `uv run python -m qtrader book` | Shows the money, the trades and what waits for you |
| `uv run python -m qtrader approve 12` | Approves ticket 12, after showing it and asking you |
| `uv run python -m qtrader close DEMOUP` | Sells a stock as soon as the market is open |
| `uv run python -m qtrader change CH-2026-0001` | Shows a change by the tech team, line by line |
| `uv run python -m qtrader release CH-2026-0001` | Puts it live. `refuse` drops it, and `rollback` takes it out again |
| `uv run python -m qtrader posts` | Shows each post that waits for you, and asks about it |
| `uv run python -m qtrader copy 123` | Has the next cycle look at someone else's trade |
| `uv run python -m qtrader ready` | Lists what still stands between the desk and real money. It switches nothing |
| `uv run python -m qtrader practice` | Shows how the practice run with Upstox is going |
| `uv run python -m qtrader scorecard` | Compares the desk with holding the market |
| `uv run python -m qtrader security` | The same as `/security`, on a local model or the API |
| `uv run python -m qtrader research` | The same as `/research`, on a local model or the API |
| `uv run python -m qtrader review` | The same as `/review`, on a local model or the API |
| `uv run python -m qtrader simulate --amount 10000` | Starts a simulation with that much pretend money. Without an amount it takes in the newest prices and shows the result. `--wider` adds an account that chooses among 1,000 companies. `--stop` ends it |
| `uv run python -m qtrader halt` | Stops everything: no agents, no orders, and no stops either |
| `uv run python -m qtrader resume` | Ends a halt, whether you or the desk started it |
| `uv run python -m qtrader replay C-2026-0001` | Plays a finished cycle again from its records and compares every step |
| `uv run python -m qtrader audit` | Checks that no past record was changed |
| `uv run python -m qtrader markets` | Shows whether each market is open, and what a switched-off market still needs |
| `uv run pytest` | Runs the tests, against a stand-in model on this computer. They need no sign-in and cost nothing |

The limits are in `config/risk.yaml`. The desk stops new trades by itself after losing 2% in a day or 8% from its peak, or when its books and the broker's differ.

## When something does not work

| What you see | What to do |
|---|---|
| Every desk tool is refused | Open the folder named `desk`, not this one, and trust it when Claude Code asks |
| No cycle starts | Start the watch and leave its window open |
| "address already in use" on port 8700 or 8701 | The dashboard is already running in another terminal. Use that one, or press Ctrl+C there first |
| "No environment file found at: .env" | You need `.env` only for tokens and the API. Copy `.env.example` to `.env`, or leave `--env-file .env` out |
| "the desk is halted" | Read why on the Home page, then run `uv run python -m qtrader resume` |
| No real stock is bought | Look at the Systems page. The daily rule check may not have been made, or your mandate may have ended |
| `/review` is refused | Nothing changed on what you hold, or you hold nothing. That is fine |
| A local model is refused | Set Ollama's context length to 16k or more |
| After an update something is missing | Run `uv run python -m qtrader migrate`, then restart the watch, the dashboard and the desk window |

## What is built, and what is not proven

The software for Phases 1 to 9 of 11 is built. **It has not shown that it can make money.** `uv run python -m qtrader ready` shows where each point stands on your computer.

| Phase | Built | What it still needs |
|---|---|---|
| 5. Full floor | yes | Two weeks of real cycles without an unexplained difference in the books |
| 6. Models | yes | Real prices. No model has seen any yet |
| 7. Community | yes | One real post that you approved |
| 8. Practice with Upstox | yes | Your tokens, a fixed address and 20 good trading days |
| 9. Forward test | yes | 8 weeks and 50 closed trades |
| 10 and 11. Real money | no | Your decision, after the list in section 10 of the plan |

## Disclaimer

**Please read this before you use QTrader or rely on anything it says.**

- **Not advice.** QTrader is an experiment for learning about AI agents and software. Its ideas, opinions, forecasts and "keep" or "sell" are output of a computer program. They are not investment, legal or tax advice, and not an offer or a request to buy or sell anything. The software is not a SEBI-registered investment adviser or research analyst, nor registered with any other regulator.
- **No real money.** All trades are simulated. If you act on something you read here with real money, you do so on your own decision and at your own risk. You can lose some or all of it. Talk to a registered adviser first.
- **Simulated results have limits.** Real orders can fill at worse prices or not at all. Tests on the past look better than they were, because the lists hold companies that are large today. A good stretch can be luck. Past results, simulated or real, do not tell you what comes next.
- **AI agents make mistakes.** They can misread figures, miss news and sound sure while being wrong. Code catches some of this, not all. Check what matters at its source.
- **Data can be wrong or late.** Prices, news, company figures and market rules come from others or from files that somebody has to keep up to date.
- **The rules where you live apply.** In India, offering trading software to others for live orders needs approvals from the exchange. Share QTrader for paper trading only.
- **Other people's terms apply.** You use your own accounts and keep to the terms of each service. Upstox lets you store company results for your own use only, so do not pass your database on. Do not share a sign-in, and do not run the desk for others through your plan.
- **Keep your keys to yourself.** Never share `.env`, `.data` or the private links the dashboard prints. The database has no password, so do not use it on a shared computer. A security check cannot prove that the desk is safe.
- **Not connected.** This project is independent. It is not made, checked or supported by Anthropic, NSE, SEBI, Upstox, Alpaca, AI-Trader or any company named here. Names and marks belong to their owners.
- **No warranty.** The software comes as it is, without any promise that it works, is free of faults or fits a purpose. As far as the law allows, its authors are not liable for any loss or damage from using it.

## Licence

No licence has been chosen yet. Until there is one, the usual copyright rules apply.

## For developers

[PLAN.md](PLAN.md) is the full design. Two pages open in your browser once you have the folder: `docs/how-it-works.html` shows the desk in pictures, and `docs/blueprint.html` shows its design. `CLAUDE.md` holds the rules for changing the code.

<details>
<summary><b>Where things are</b></summary>

| Folder | What it holds |
|---|---|
| `desk/` | What you open to run the desk: the agents, the `research`, `review`, `simulate`, `cycle`, `analyse`, `change`, `security`, `study` and `community` skills, and settings that switch off every other tool |
| `config/markets/` | One rulebook per market: hours, holidays, price steps, charges, order rules |
| `config/` | The goal, watchlist, risk limits, mandate, models and what each agent may do |
| `qtrader/markets/` | Reads the rulebooks and checks orders against them |
| `qtrader/tools/` | Prices, indicators and what each analyst is shown |
| `qtrader/graph/` | The order of work in a cycle, the checks between agents, and the replay |
| `qtrader/risk/`, `qtrader/trading/` | Limits, stops, approvals, orders, the simulated broker and the books |
| `qtrader/feeds/` | Upstox, Alpaca and the SEC, interest and exchange rates, and the made-up stocks |
| `qtrader/harness/` | Checks every task and answer, and connects the desk to Claude Code, local models and the API |
| `qtrader/security/` | The desk's own security checks and the security team's audit |
| `qtrader/research/` | The market scan and the research team's round |
| `qtrader/simulation/`, `config/simulation.yaml` | The simulation: its accounts, its models over time, and the agents' turn |
| `qtrader/forecast/` | The prediction models, their exam and the daily check |
| `qtrader/community/` | AI-Trader: posts, messages, and how other traders really did |
| `qtrader/changes/` | Takes a change from request to release |
| `qtrader/dashboard/`, `web/dashboard/` | The dashboard's data and controls, and its pages |
| `qtrader/office/`, `config/company.yaml` | Who reports to whom, the reports, the passes and who may see what |
| `web/site/` | The public website |
| `db/migrations/` | The database, as SQL |
| `runs/`, `handoffs/`, `briefs/` | Agent output and a short report on each cycle (not in git) |

The database lives in `.data/pg`. It accepts connections from this computer only and has no password, so do not use it on a shared machine. `docker-compose.yml` is for the always-on machine later. It has not been run yet.

</details>

<details>
<summary><b>Passing the folder on</b></summary>

Leave out `.data`, `.venv`, `.env`, `runs`, `handoffs` and `briefs` when you copy it. Git already does. Everybody signs in with their own plan and keeps their own database.

</details>

<p align="center"><sub>Pretend money. Real arguments. Your decision.</sub></p>
