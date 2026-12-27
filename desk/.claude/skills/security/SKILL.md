---
name: security
description: Have the security team audit the whole desk for weaknesses. Use when the user asks whether the desk is safe or secure, asks for a security check or audit, or wants to go on with an unfinished one.
---
1. Call `start_security`. If it is refused, give the reason and stop.
2. It returns one agent. Start it in the foreground. Its prompt is the `message`, word for word.
3. When it has ended, call `next_security_step`. It returns the next agent, or the report.
4. Repeat steps 2 and 3 until it returns a report. Do not skip an agent or do its work yourself.

Then tell the user, only from the report:
- First whether anything needs fixing: every failed check and every finding, the worst first. For each: what is wrong, who could do what with it, and what to change.
- Then what could not be checked, and why. Never count it as passed.
- One line on how many checks passed and how many findings were disproved.
- The limits, in one sentence. Do not say that the desk is safe or secure.
- If something needs fixing, end with one `/change` request for the worst of it, written out so the user can send it. Do not start it yourself.
