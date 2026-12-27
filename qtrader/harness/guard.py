"""Decides which agent may use which tool. Runs before every tool call, and a crash blocks the call.

Claude Code asks `refusal` through the hook in desk/.claude/settings.json. The runner for local models and the
API asks `Guard`. Both read the same lists from permissions.yaml.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from qtrader.harness.settings import Limits, Permissions

PREFIX = "mcp__desk__"
MANAGER_TOOLS = {
    # What the main conversation in the desk folder may use. It hands work out and reports results.
    *(PREFIX + name for name in ("start_task", "get_result", "desk_status", "start_cycle", "next_step")),
    *(PREFIX + name for name in ("start_change", "next_change_step", "start_study", "next_study_step")),
    *(PREFIX + name for name in ("start_community", "next_community_step")),
    *(PREFIX + name for name in ("start_research", "next_research_step")),
    *(PREFIX + name for name in ("start_security", "next_security_step")),
    *(PREFIX + name for name in ("start_simulation", "next_simulation_step")),
    *(PREFIX + name for name in ("start_review", "next_review_step")),
    "Skill",
    "ToolSearch",
    "AskUserQuestion",
    "mcp__ccd_turn__update_plan",  # the task list in the Claude app
}


def refusal(permissions: Permissions, halted: bool, tool: str, agent: str, starts: str) -> str | None:
    """Why this call is not allowed, or None. `agent` is empty for the main conversation."""
    if agent:
        if agent not in permissions.roles:
            return f"{agent} is not an agent of this desk"
        if tool != "ToolSearch" and tool not in permissions.roles[agent].tools:
            return f"{tool} is not on the list of {agent}"
        return None
    if tool in ("Agent", "Task"):
        if starts not in permissions.roles:
            return f"only the desk's own agents can be started here: {', '.join(permissions.roles)}"
        return "the desk is halted" if halted else None
    return None if tool in MANAGER_TOOLS else f"{tool} is not available in the desk folder"


def deny(reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


class Guard:
    """The same check for one agent that this program runs itself."""

    timeout = 10.0

    def __init__(self, limits: Limits, halt_file: Path):
        self.limits = limits
        self.halt_file = halt_file
        self.refused: list[tuple[str, str]] = []

    def refuse(self, tool: str) -> str | None:
        if tool not in self.limits.tools:
            return f"{tool} is not on this agent's list"
        return "the desk is halted" if self.halt_file.exists() else None

    async def __call__(self, data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
        reason = self.refuse(data["tool_name"])
        if reason is None:
            return {}
        self.refused.append((data["tool_name"], reason))
        return deny(reason)

    def hooks(self) -> dict[str, list[Any]]:
        from claude_agent_sdk import HookMatcher  # here, so that the desk's tool server starts faster

        # Without on_failure="block", a guard that crashes would let the call through.
        return {"PreToolUse": [HookMatcher(hooks=[self], timeout=self.timeout, on_failure="block")]}
