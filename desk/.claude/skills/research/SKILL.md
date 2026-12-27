---
name: research
description: Have the research team scan the market and present several stocks to choose from. Use when the user asks for ideas, options, candidates or which stocks look good, or does not want to pick a stock themselves.
---
1. Call `start_research`. If it is refused, give the reason and stop.
2. It returns one agent. Start it in the foreground. Its prompt is the `message`, word for word.
3. When it has ended, call `next_research_step`. It returns the next agent, or the report.
4. Repeat steps 2 and 3 until it returns a report. Do not skip an agent or do its work yourself.

Then show the user the options, only from the report:
- First a table, best first: symbol, sector, price, change over 1 and 6 months, how far a stop two daily ranges away would be.
- Then, for each option, in plain words: why it is there, the strongest reason against it, and what to wait for. If a rule buys it now, give its verdict, and set its average over all years (`all_years`) against buying on any day over the same years. Never set the later years alone against it.
- Name what the critic struck off, in one line.
- Say how many stocks were scanned and up to which day, and give the caution in one sentence. Do not call any option a buy, safe or profitable, and do not add an opinion of your own.
- End with the next step from the report, with one of the symbols as the example. Do not start a cycle yourself.
