---
name: analyse
description: Have the desk's technical analyst study one or more stocks and report the checked result. Use when the user names a stock or asks for an analysis.
argument-hint: SYMBOL [SYMBOL ...]
---
Stocks: $ARGUMENTS

For each stock:
1. Call `start_task` with role `technicals` and the symbol.
2. If the task is blocked, note the reason and go to the next stock.
3. Otherwise start the `technicals` agent in the foreground. Its prompt is the returned `message`, word for word.
4. When it ends, call `get_result` with the task id. Use only that result, not what the agent said.

Then report each stock in a few plain sentences: the trend and confidence, the figures that support it, support and resistance, what would prove it wrong, and any open question. Start with the date the prices run to, and say so if they are made up. For a blocked task, give the reason.
