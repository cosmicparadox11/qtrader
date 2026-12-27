---
name: study
description: Have the desk's model team look for a prediction model that beats the simple baseline. Use when the user asks to train, improve or check prediction models, or to go on with an unfinished study.
---
1. Call `start_study`. If it is refused, give the reason and stop.
2. It returns one agent. Start it in the foreground. Its prompt is the `message`, word for word.
3. When it has ended, call `next_study_step`. It returns the next agent, or the report.
4. Repeat steps 2 and 3 until it returns a report. Do not skip an agent or do its work yourself.

Then tell the user, only from the report: what was tried, which checks failed, whether a model is on trial, and what happens next. Finding no model is a normal and honest result. Never suggest that a model on trial already guides trades.
