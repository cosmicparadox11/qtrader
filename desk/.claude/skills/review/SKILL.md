---
name: review
description: Have the desk take a second look at the trades it holds, and say keep or sell for each one on which something changed. Use when the user asks whether to keep or sell something the desk holds, or how the open trades look now.
---
1. Call `start_review`. If it is refused, give the reason and stop. Often the reason is that nothing has changed, which is good news and needs no agent.
2. It returns one agent. Start it in the foreground. Its prompt is the `message`, word for word.
3. When it has ended, call `next_review_step`. It returns the report. Do not do the agent's work yourself.

Then tell the user, only from the report:
- A table: symbol, gain or loss, how far it has gone towards the stop and the target, days used, and keep or sell.
- For each trade, in plain words: what changed, why to keep or sell it, and what would show that this is wrong. If news was missing, say so.
- In one line, the trades on which nothing changed. In another, any that could not be looked at, and why.
- What happens next, from the report. You cannot sell, and neither can any agent. Say that it is an opinion on simulated trades, and do not add one of your own.
