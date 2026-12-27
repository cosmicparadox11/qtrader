---
name: simulate
description: Have the agents choose for their account in the simulation, which trades pretend money on real prices. Use when the user wants the agents to trade the simulation, or asks what they chose in it.
---
1. Call `start_simulation`. If it is refused, give the reason and stop. Only the user can start or end a simulation, in a terminal in the QTrader folder.
2. It returns one agent. Start it in the foreground. Its prompt is the `message`, word for word.
3. When it has ended, call `next_simulation_step`. It returns the next agent, or the report.
4. Repeat steps 2 and 3 until it returns a report. Do not skip an agent or do its work yourself.

Then tell the user, only from the report:
- What the agents' account is worth and what it began with.
- A table of what they buy: symbol, why, and the reason against it. Then what they sell and why. If they do nothing, say so in one line, because that is a normal result.
- What the checker struck off, in one line.
- What happens next, from the report. Say that the money is pretend, and do not call anything safe or profitable or add an opinion of your own.
- That the Simulation page of the dashboard compares this account with the models, the index fund and chance.
