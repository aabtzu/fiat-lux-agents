"""
ClassiqAgentBot - an agent that writes, synthesizes and explains Classiq code in a workspace folder.

Wraps the Claude Agent SDK and loads the Classiq Claude plugin (`classiq-quantum-engineer`), so
the agent has the same Classiq skills and docs server people use in Claude Code.

It does not extend LLMBase. The Agent SDK runs the Claude Code runtime, which brings its own file
and shell tools and its own authentication (an ANTHROPIC_API_KEY or the developer's Claude login),
so LLMBase's anthropic.Anthropic client, and its API key requirement, would go unused.

Bash commands run in the Agent SDK sandbox: writes are limited to the workspace folder and the
Classiq token folder, and network access to the Classiq hosts listed in DEFAULT_ALLOWED_DOMAINS.

Usage:
    bot = ClassiqAgentBot()
    async for event in bot.run("Synthesize a 3-qubit GHZ state", workspace_dir="/path/to/ws"):
        print(event.kind, event.text)
    # The last event has kind "result"; pass its data["session_id"] as resume_session_id
    # on the next call to continue the same conversation.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    StreamEvent,
    SystemMessage,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
    query,
)

from .base import DEFAULT_MODEL

DEFAULT_PLUGIN_PATH = (
    Path.home()
    / ".claude/plugins/marketplaces/classiq/plugins/classiq-quantum-engineer"
)
DEFAULT_CLASSIQ_DIR = Path.home() / ".config/classiq-ai-workspace"

# Synthesis uploads models to, and downloads results from, Classiq-owned S3 buckets.
# Exact hosts only: allowing all of S3 would give agent-run code a path to send data out.
DEFAULT_ALLOWED_DOMAINS = (
    "classiq.io",
    "*.classiq.io",
    "classiq-prod-us-east-1-worker-inputs.s3.amazonaws.com",
    "classiq-prod-us-east-1-worker-results.s3.amazonaws.com",
)

AGENT_TOOLS = ("Read", "Write", "Edit", "Glob", "Grep", "Bash", "mcp__*")

# Makes the Classiq SDK skip the macOS Keychain, which the sandbox blocks, and use the
# .classiq-credentials token file in CLASSIQ_DIR instead. Linux has no Keychain, so this is a no-op there.
_FILE_KEYRING_BACKEND = "keyring.backends.fail.Keyring"

DEFAULT_SYSTEM_APPEND = """You work in a shared Classiq workspace. Several Classiq staff can send \
messages; each message starts with the sender's name in square brackets.
- Keep every file you create in the current folder.
- Do not execute on quantum hardware or paid backends unless a message asks for it explicitly.
- When you finish, say which files you created or changed."""

_TOOL_RESULT_LIMIT = 4000


@dataclass
class AgentEvent:
    """One step of an agent turn, in a form an app can store and show.

    kind is one of: "init", "text_delta", "text", "tool_use", "tool_result", "result".
    "text_delta" events (only with stream_text=True) carry text as it is generated; the
    complete block then arrives as a "text" event.
    """

    kind: str
    text: str = ""
    data: dict[str, Any] = field(default_factory=dict)


class ClassiqAgentBot:
    """Runs one agent turn at a time in a given workspace folder."""

    def __init__(
        self,
        plugin_path: str | Path | None = None,
        classiq_dir: str | Path | None = None,
        allowed_domains: tuple[str, ...] | list[str] = DEFAULT_ALLOWED_DOMAINS,
        model: str = DEFAULT_MODEL,
        max_turns: int = 40,
        max_budget_usd: float = 2.0,
        system_append: str = DEFAULT_SYSTEM_APPEND,
        python_executable: str | Path | None = None,
        stream_text: bool = False,
    ):
        self.plugin_path = Path(plugin_path or DEFAULT_PLUGIN_PATH).expanduser()
        self.classiq_dir = Path(classiq_dir or DEFAULT_CLASSIQ_DIR).expanduser()
        self.allowed_domains = list(allowed_domains)
        self.model = model
        self.max_turns = max_turns
        self.max_budget_usd = max_budget_usd
        self.system_append = system_append
        self.stream_text = stream_text
        # A Python with the classiq package. Version-manager shims such as pyenv's fail inside
        # the sandbox (they write temp files outside it), so point at a real interpreter.
        self.python_executable = (
            Path(python_executable).expanduser() if python_executable else None
        )

    def _system_append(self) -> str:
        if not self.python_executable:
            return self.system_append
        return (
            f"{self.system_append}\n- Run Python with `{self.python_executable}`; "
            "it has the Classiq SDK installed."
        )

    def _env(self) -> dict[str, str]:
        env = {
            "CLASSIQ_DIR": str(self.classiq_dir),
            "PYTHON_KEYRING_BACKEND": _FILE_KEYRING_BACKEND,
        }
        if self.python_executable:
            path = os.environ.get("PATH", "")
            env["PATH"] = f"{self.python_executable.parent}{os.pathsep}{path}"
        return env

    def build_options(
        self, workspace_dir: str | Path, resume_session_id: str | None = None
    ) -> ClaudeAgentOptions:
        return ClaudeAgentOptions(
            cwd=str(Path(workspace_dir).resolve()),
            model=self.model,
            plugins=[{"type": "local", "path": str(self.plugin_path)}],
            # Ignore the host's ~/.claude settings, hooks and plugins: a server agent must not
            # inherit whatever the developer running it has installed.
            setting_sources=[],
            skills="all",
            system_prompt={
                "type": "preset",
                "preset": "claude_code",
                "append": self._system_append(),
            },
            allowed_tools=list(AGENT_TOOLS),
            permission_mode="dontAsk",
            max_turns=self.max_turns,
            max_budget_usd=self.max_budget_usd,
            resume=resume_session_id,
            include_partial_messages=self.stream_text,
            env=self._env(),
            sandbox={
                "enabled": True,
                "failIfUnavailable": True,
                "allowUnsandboxedCommands": False,
                "network": {"allowedDomains": self.allowed_domains},
                # The Classiq SDK rewrites its token file when it refreshes an expired token.
                "filesystem": {"allowWrite": [str(self.classiq_dir)]},
            },
        )

    async def run(
        self,
        prompt: str,
        workspace_dir: str | Path,
        resume_session_id: str | None = None,
    ) -> AsyncIterator[AgentEvent]:
        """Run one agent turn and yield its events. Raises if the Agent SDK fails to start."""
        Path(workspace_dir).mkdir(parents=True, exist_ok=True)
        options = self.build_options(workspace_dir, resume_session_id)
        async for message in query(prompt=prompt, options=options):
            for event in to_events(message):
                yield event


def to_events(message: Any) -> list[AgentEvent]:
    """Convert one Agent SDK message into zero or more AgentEvents."""
    if isinstance(message, StreamEvent):
        return _text_delta(message)
    if isinstance(message, SystemMessage):
        if message.subtype != "init":
            return []
        data = message.data
        return [
            AgentEvent(
                "init",
                data={
                    "session_id": data.get("session_id"),
                    "skills": data.get("skills", []),
                    "mcp_servers": data.get("mcp_servers", []),
                },
            )
        ]
    if isinstance(message, AssistantMessage):
        events = []
        for block in message.content:
            if isinstance(block, TextBlock) and block.text:
                events.append(AgentEvent("text", text=block.text))
            elif isinstance(block, ToolUseBlock):
                events.append(
                    AgentEvent(
                        "tool_use",
                        text=_describe_tool_use(block.name, block.input),
                        data={"name": block.name, "input": block.input},
                    )
                )
        return events
    if isinstance(message, UserMessage) and isinstance(message.content, list):
        return [
            AgentEvent(
                "tool_result",
                text=_stringify(block.content)[:_TOOL_RESULT_LIMIT],
                data={"is_error": bool(block.is_error)},
            )
            for block in message.content
            if isinstance(block, ToolResultBlock)
        ]
    if isinstance(message, ResultMessage):
        return [
            AgentEvent(
                "result",
                text=message.result or "",
                data={
                    "session_id": message.session_id,
                    "is_error": message.is_error,
                    "num_turns": message.num_turns,
                    "cost_usd": message.total_cost_usd,
                },
            )
        ]
    return []


def _text_delta(message: StreamEvent) -> list[AgentEvent]:
    # Subagent output (parent_tool_use_id set) is not part of the visible reply.
    if message.parent_tool_use_id:
        return []
    event = message.event
    delta = event.get("delta") or {}
    if event.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
        return [AgentEvent("text_delta", text=delta.get("text", ""))]
    return []


def _describe_tool_use(name: str, tool_input: dict[str, Any]) -> str:
    for key in ("command", "file_path", "skill", "pattern", "query"):
        if key in tool_input:
            return f"{name}: {tool_input[key]}"
    return name


def _stringify(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts = [item.get("text", "") for item in content if isinstance(item, dict)]
    return "\n".join(p for p in parts if p) or json.dumps(content, default=str)
