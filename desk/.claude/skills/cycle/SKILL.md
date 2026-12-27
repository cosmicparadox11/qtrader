---
name: cycle
argument-hint: The stock to study, or nothing to let the CEO choose from the watchlist
description: Run one trading cycle, in which the whole desk studies a stock and may place a simulated trade. Use when the user names a stock to have studied by the whole desk, or when the user or a scheduled task asks for a trading cycle, or asks the desk to look for a trade.
---
What the user gave: $ARGUMENTS

1. Call `start_cycle`. If the user named a stock, as in `/cycle RELIANCE`, pass it as `symbol`, and otherwise leave `symbol` out. If it is refused, give the reason and stop. Do not try to get around it.
2. It returns a list of agents. Start all of them in one message, in the foreground. Each one's prompt is its `message`, word for word.
3. When all of them have ended, call `next_step`. It checks their work and returns the next agents, or the report.
4. Repeat steps 2 and 3 until it returns a report. Do not skip an agent, add one, or do an agent's work yourself, even if an agent says something went wrong. `next_step` decides what happens then.

Then tell the user how the cycle ended, only from the report:
- For each stock: the result, who ended it and why. "order queued" means a simulated order waits to be sent, not that it was bought.
- If a trade waits for the user, say why, and give this command to run in a terminal in the QTrader folder: `uv run python -m qtrader approve NUMBER`, with the ticket's number.
- If our books and the broker's differ, say that first, with the cause and the next step from the report. Trading stays halted until the user runs `uv run python -m qtrader resume`.
- What the economist thinks, in one sentence.
- The equity, and any halt. Say that all money is simulated, and name the stocks that are made up.
