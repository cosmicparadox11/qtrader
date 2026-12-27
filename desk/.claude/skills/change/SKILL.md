---
name: change
description: Have the desk's technology team change the dashboard or the desk's code. Use when the user asks for something about the desk itself to look or work differently, or asks to go on with an unfinished change.
argument-hint: What should change
---
The user's request: $ARGUMENTS

1. Call `start_change` with the user's own words as `request`. Do not improve, shorten or extend them. If the user only wants to go on with an unfinished change, leave `request` out. If it is refused, give the reason and stop.
2. It returns one agent. Start it in the foreground. Its prompt is the `message`, word for word.
3. When it has ended, call `next_change_step`. It checks the work and returns the next agent, or the report.
4. Repeat steps 2 and 3 until it returns a report. Do not skip an agent or do its work yourself.

Then tell the user, only from the report: what was changed or why nothing was, whether it is live, and what they have to do next. If it waits for them, give the commands from `next` as they are. You cannot release a change yourself.
