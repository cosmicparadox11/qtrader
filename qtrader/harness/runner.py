"""Runs agents without Claude Code: on a free local model, or on the Anthropic API.

On a Claude plan this file is not used. There, Claude Code runs the agents (see the desk folder).
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from claude_agent_sdk import (
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ClaudeSDKError,
    McpSdkServerConfig,
    ResultMessage,
)

from qtrader.harness.desk import Desk, Task
from qtrader.harness.guard import Guard
from qtrader.harness.server import agent_tools, build_server
from qtrader.harness.settings import LocalModel, load_models

LOCAL_REPLY = 4096  # small models can think in circles, so one reply may not go on for longer than this
LOCAL_CONTEXT = 16384  # one run needs its instructions, the prices and room to think


class NotReady(RuntimeError):
    """Something the user has to set up first. The message says what."""


@dataclass(frozen=True)
class Result:
    task_id: str
    status: str
    handoff: Path
    problem: str | None
    cost_usd: Decimal
    attempts: int


def _ollama(url: str, body: dict[str, Any] | None = None, timeout: float = 5) -> dict[str, Any]:
    request = urllib.request.Request(url, json.dumps(body).encode() if body else None)
    with urllib.request.urlopen(request, timeout=timeout) as reply:
        return json.load(reply)


def check_local(local: LocalModel) -> None:
    """Fail early, with the fix, if the local model cannot be used."""
    try:
        installed = [model["name"] for model in _ollama(f"{local.url}/api/tags")["models"]]
        names = ", ".join(installed) or "none yet"
        if not local.model:
            raise NotReady(f"put a model name under `local` in config/models.yaml. Installed: {names}")
        wanted = {local.model, f"{local.model}:latest"}
        if not wanted & set(installed):
            raise NotReady(
                f"{local.model} is not installed. Run: ollama pull {local.model}. Installed: {names}"
            )
        # Loading the model shows how much text it can hold at once. Past that, Ollama quietly drops the rest.
        _ollama(f"{local.url}/api/generate", {"model": local.model}, timeout=180)
        loaded = {model["name"]: model for model in _ollama(f"{local.url}/api/ps")["models"]}
    except (urllib.error.URLError, TimeoutError) as error:
        raise NotReady(
            f"Ollama does not answer at {local.url}. Install it from ollama.com and start it."
        ) from error
    except (KeyError, TypeError, ValueError) as error:
        raise NotReady(f"{local.url} answers, but not the way Ollama does") from error
    size = next((loaded[name]["context_length"] for name in wanted if name in loaded), 0)
    if size < LOCAL_CONTEXT:
        raise NotReady(
            f"{local.model} holds only {size} tokens at once, and the desk needs {LOCAL_CONTEXT}. "
            "Raise the context length in Ollama's settings, then try again."
        )


class Runner:
    def __init__(self, desk: Desk):
        self.desk = desk
        self.models = load_models(desk.config)

    async def run(
        self, role: str, market: str, symbol: str, instructions: str, run_on: Literal["local", "api"]
    ) -> Result:
        await self._ready(run_on)
        task = await asyncio.to_thread(self.desk.start_task, role, market, symbol, instructions, run_on)
        cost = Decimal(0)
        if task.status == "running":
            cost = await self._work(task)
        return Result(task.id, task.status, task.handoff, task.problem, cost, task.attempts)

    async def run_cycle(
        self,
        run_on: Literal["local", "api"],
        slot: str | None = None,
        say: Callable[[str], None] = print,
        symbol: str | None = None,
    ) -> dict[str, Any]:
        """A whole trading cycle, with nobody at the keyboard. Returns its report."""
        from qtrader.graph.conductor import Conductor

        await self._ready(run_on)
        conductor = Conductor(self.desk)
        step = await asyncio.to_thread(conductor.start, run_on, slot, symbol)
        return await self._through(step, conductor.next, run_on, say)

    async def run_change(
        self, request: str | None, run_on: Literal["local", "api"], say: Callable[[str], None] = print
    ) -> dict[str, Any]:
        """A whole change by the tech team. Returns its report."""
        from qtrader.changes.flow import ChangeDesk

        await self._ready(run_on)
        changes = ChangeDesk(self.desk)
        step = await asyncio.to_thread(changes.start, request, run_on)
        return await self._through(step, changes.next, run_on, say)

    async def run_study(
        self, run_on: Literal["local", "api"], say: Callable[[str], None] = print
    ) -> dict[str, Any]:
        """A whole study by the model team. Returns its report."""
        from qtrader.forecast.study import Studies

        await self._ready(run_on)
        studies = Studies(self.desk)
        step = await asyncio.to_thread(studies.start, run_on)
        return await self._through(step, studies.next, run_on, say)

    async def run_community(
        self, run_on: Literal["local", "api"], say: Callable[[str], None] = print
    ) -> dict[str, Any]:
        """A whole community round. Returns its report. It posts nothing."""
        from qtrader.community.round import Community

        await self._ready(run_on)
        community = Community(self.desk)
        step = await asyncio.to_thread(community.start, run_on)
        return await self._through(step, community.next, run_on, say)

    async def run_research(
        self, run_on: Literal["local", "api"], say: Callable[[str], None] = print
    ) -> dict[str, Any]:
        """A whole research round. Returns its report. It buys nothing."""
        from qtrader.research.round import ResearchRound

        await self._ready(run_on)
        research = ResearchRound(self.desk)
        step = await asyncio.to_thread(research.start, run_on)
        return await self._through(step, research.next, run_on, say)

    async def run_simulation(
        self, run_on: Literal["local", "api"], say: Callable[[str], None] = print
    ) -> dict[str, Any]:
        """The agents' turn in the simulation. Returns its report. It touches pretend money only."""
        from qtrader.simulation.round import SimulationRound

        await self._ready(run_on)
        simulated = SimulationRound(self.desk)
        step = await asyncio.to_thread(simulated.start, run_on)
        return await self._through(step, simulated.next, run_on, say)

    async def run_review(
        self, run_on: Literal["local", "api"], say: Callable[[str], None] = print
    ) -> dict[str, Any]:
        """A second look at the open trades. Returns its report. It sells nothing."""
        from qtrader.trading.second_look import SecondLook

        await self._ready(run_on)
        look = SecondLook(self.desk)
        step = await asyncio.to_thread(look.start, run_on)
        return await self._through(step, look.next, run_on, say)

    async def run_security(
        self, run_on: Literal["local", "api"], say: Callable[[str], None] = print
    ) -> dict[str, Any]:
        """A whole security audit. Returns its report. It changes nothing."""
        from qtrader.security.audit import SecurityAudit

        await self._ready(run_on)
        audit = SecurityAudit(self.desk)
        step = await asyncio.to_thread(audit.start, run_on)
        return await self._through(step, audit.next, run_on, say)

    async def _through(
        self, step: dict[str, Any], following: Callable[[], dict], run_on: str, say: Callable[[str], None]
    ) -> dict[str, Any]:
        """Run the agents of each step until there is a report."""
        while "agents" in step:
            tasks = [self.desk.tasks[order["task_id"]] for order in step["agents"]]
            # One computer runs one local model, so side by side would only make each of them time out.
            groups = [[task] for task in tasks] if run_on == "local" else [tasks]
            for group in groups:
                began = time.monotonic()
                await asyncio.gather(*(self._work(task) for task in group))
                for task in group:
                    took = f"{time.monotonic() - began:.0f} s"
                    say(f"{task.id} {task.agent.role} {task.symbol}: {task.problem or task.status}, {took}")
            step = await asyncio.to_thread(following)
        return step["report"]

    async def _ready(self, run_on: Literal["local", "api"]) -> None:
        if run_on == "api" and not os.environ.get("ANTHROPIC_API_KEY"):
            raise NotReady("set ANTHROPIC_API_KEY to use the API (see README.md)")
        if run_on == "local":
            await asyncio.to_thread(check_local, self.models.local)

    def _settings(self, task: Task) -> tuple[dict[str, Any], dict[str, str], float]:
        """The options, environment and time limit that depend on where the model runs."""
        limits = task.agent.limits
        if task.run_on == "local":
            local = self.models.local
            address = {
                "ANTHROPIC_BASE_URL": local.url,
                "ANTHROPIC_AUTH_TOKEN": "ollama",
                "ANTHROPIC_API_KEY": "",
                "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(LOCAL_REPLY),
            }
            options = {"model": local.model}
            if not local.thinking:
                options["thinking"] = {"type": "disabled"}
            return options, address, local.timeout_seconds
        choice = self.models.api.for_role(task.agent.role)
        options = {"model": choice.model, "effort": choice.effort, "max_budget_usd": float(limits.budget_usd)}
        return options, {}, limits.timeout_seconds

    def _options(
        self, task: Task, guard: Guard, extra: dict[str, Any], env: dict[str, str]
    ) -> ClaudeAgentOptions:
        workspace = self.desk.root / "workspace"
        workspace.mkdir(parents=True, exist_ok=True)
        wanted = {name.removeprefix("mcp__desk__") for name in task.agent.limits.tools}
        server = build_server([tool for tool in agent_tools(self.desk) if tool.name in wanted])
        return ClaudeAgentOptions(
            system_prompt=task.agent.system_prompt,
            tools=[],  # no built-in tools. Leaving this out would give the agent all of them
            allowed_tools=list(task.agent.limits.tools),
            permission_mode="dontAsk",
            hooks=guard.hooks(),
            mcp_servers={"desk": McpSdkServerConfig(type="sdk", name="desk", instance=server)},
            strict_mcp_config=True,
            setting_sources=[],
            skills=[],
            verbatim_prompts=True,
            max_turns=task.agent.limits.max_turns,
            cwd=workspace,
            env={
                # Kept apart from your own Claude Code, so this path never uses your sign-in or settings.
                "CLAUDE_CONFIG_DIR": str(self.desk.root / ".data" / "claude"),
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
                "QTRADER_DATABASE_URL": "",
            }
            | env,
            **extra,
        )

    async def _work(self, task: Task) -> Decimal:
        guard = Guard(task.agent.limits, self.desk.root / "HALT")
        extra, env, seconds = self._settings(task)
        seen: list[ResultMessage] = []
        problem = f"{task.agent.role} stopped without handing in a view"
        try:
            async with asyncio.timeout(seconds):
                async with ClaudeSDKClient(self._options(task, guard, extra, env)) as client:
                    prompt = task.brief
                    for _ in range(self.desk.permissions.max_repairs + 1):
                        await client.query(prompt)
                        async for message in client.receive_response():
                            if isinstance(message, ResultMessage):
                                seen.append(message)
                        if task.status != "running":
                            break
                        if seen and seen[-1].is_error:
                            last = seen[-1]
                            details = "; ".join(last.errors or [str(last.result or "")[:300]])
                            problem = f"{task.agent.role} stopped early ({last.subtype}): {details}"
                            break
                        prompt = (
                            "You stopped before your view was accepted. Hand it in with your submit tool."
                        )
        except TimeoutError:
            problem = f"{task.agent.role} took longer than {seconds:g} seconds"
        except ClaudeSDKError as error:
            problem = f"the agent software failed: {str(error)[:300]}"
        return await asyncio.shield(
            asyncio.to_thread(self._close, task, guard, seen, problem, extra["model"])
        )

    def _close(
        self, task: Task, guard: Guard, seen: list[ResultMessage], problem: str, model: str
    ) -> Decimal:
        for tool, reason in guard.refused:
            self.desk.note_call(task, tool, reason)
        if task.status == "running":
            self.desk.block(task, problem)
        last = seen[-1] if seen else None
        if task.run_on == "local":
            cost = Decimal(0)
        elif last is not None and last.total_cost_usd is not None:
            cost = Decimal(str(last.total_cost_usd))
        else:
            cost = task.agent.limits.budget_usd  # cut off, so the cost is unknown. Count all of its budget
        self.desk.record_run(
            task,
            last.subtype if last else "interrupted",
            model,
            cost,
            last.num_turns if last else None,
            last.session_id if last else None,
        )
        return cost
