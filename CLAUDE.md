# QTrader

Trading desk run by AI agents. India (NSE, rupees) first, other markets later. `PLAN.md` is the design. Build one phase at a time and stop at its exit test.

## Rules
- Agents propose, code enforces. No agent gets a broker key, an order tool, or write access to limits.
- Never place a real order or turn on live trading. Only the user does that.
- Market facts (hours, holidays, price steps, charges, order rules) belong in `config/markets/*.yaml`, and facts about the economy in `config/macro.yaml`, with a source and a date. Do not hard-code them or fill one in from memory.
- The daily rule check (`qtrader/trading/rulecheck.py`) may close a day or leave out a stock, never open one, and never edits a rulebook. No check today means no purchase of a real stock. It never holds back a sale.
- A missing rule, price or date raises an error. Do not add a default to get past it.
- Money is `Decimal` in code and `NUMERIC` in the database. Times carry a time zone.
- An agent never supplies its own evidence, hashes or dates. The harness writes them.
- Both guards must keep blocking when they fail: `on_failure="block"` in `guard.py` and `"onFailure": "block"` in `desk/.claude/settings.json`. `tests/test_runner.py` and `tests/test_desk_folder.py` have controls that show why.
- Do not edit a migration that has been applied. Add a new one.
- Only `qtrader watch` (role `qtrader_money`) may send orders, record fills or change the books. Nothing an agent can reach may use that role.
- A step between agents in `qtrader/graph/services.py` stores its input and decides from that input alone, or `replay` breaks. No side effect goes into a graph node before an `interrupt`.
- A prediction model reaches the desk only through `qtrader/forecast/registry.py`: exam, then a live trial, then in use. Never loosen `config/forecasts.yaml` to let a model through. A new feature goes into `CATALOGUE` and must pass `looks_ahead`.
- The market scan (`qtrader/research/scan.py`) is code. The research agents may only choose from its shortlist, and every figure the person sees comes from it. Only the person starts a cycle from an option.
- The second look at open trades (`qtrader/trading/second_look.py`) only advises. Nothing may read `desk.second_looks` to sell, or to move a stop, target or size. Only the person closes a trade early.
- Company results (`qtrader/research/results.py`) are only ever added, never changed. A model may use one only from `seen_at` on, and one marked `there` not at all as a dated event. The figures never go on a page or into a file that is shared.
- The simulation (`qtrader/simulation/`) has books of its own in the schema `sim`. Nothing in it may feed the desk's agents, books, models, memory, limits or forward test. Every account follows the same rules, and a choice counts only if it was made before the next opening. The agents never take part in the replay of the past. The account with the wider list (`wider.py`) joins only through `simulate --wider`, before the first opening, and trouble with it must never hold up the others. Its two larger models (`ranking.py`) stay in the simulation: never add them to `kinds.py` or `QUESTIONS`. The transformer runs in `../qtrader-models` as a program of its own that gets numbers only, and its file must match the hash in `config/simulation.yaml`.
- When the order of work in `qtrader/graph/flow.py` changes, raise `VERSION` there. Older cycles are then not walked again.
- Who may see what is decided by `config/company.yaml`, the server (`qtrader/office/`) and the database, never by a page. A part under `only` stays closed to a boss who looks through that agent's eyes. Reports are written by code and never repeat strangers' words.
- Every check on an answer belongs in `qtrader/harness/desk.py`, so that it holds on a Claude plan, a local model and the API alike.
- On a Claude plan, QTrader must never call Claude or touch a sign-in. Claude Code calls the desk's tools.
- Orders may go only to the paper broker and to Upstox's test environment (`qtrader/trading/upstox.py`). The address of its real order desk stays out of the code. No live switch is built.
- Words by strangers (AI-Trader) reach only `signal-scout`. Nothing is posted without the person's answer to the hash of that exact text.
- A running forward test keeps the terms it started with. Never soften `config/forward_test.yaml` or `config/practice.yaml` to make a phase pass.
- `desk/` is the folder people open to run the desk. Its settings lock everything else out. Develop from this folder.
- After any change to what the desk does or shows (agents, teams, commands, order of work, limits, dashboard pages, how a change is released), update `docs/how-it-works.html` and its date in the same piece of work. `tests/test_guide.py` catches part of this, not all.
- The checks in `qtrader/security/posture.py` are code. One that could not be made counts as not checked, never as passed. Never remove a pattern from `qtrader/security/risky.py` to let a change through.
- Agent files in `desk/.claude/agents/` and `config/permissions.yaml` must list the same tools.

## Commands
- Tests: `uv run pytest`. They are free and need no key. Run one session at a time, because all tests share one Postgres.
- Lint: `uv run ruff check .` and `uv run ruff format .`
- `uv run python -m qtrader --help`
