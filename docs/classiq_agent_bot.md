# ClassiqAgentBot

An agent that writes, synthesizes and explains Classiq code inside one workspace folder. It wraps the Claude Agent SDK and loads the Classiq Claude plugin (`classiq-quantum-engineer`), so it has the same Classiq skills and docs server as Claude Code with that plugin.

Install with the `agent` extra:

```bash
pip install "fiat-lux-agents[agent] @ git+https://github.com/aabtzu/fiat-lux-agents"
```

## Requirements

- The Classiq Claude plugin on disk. The default path is the Claude Code marketplace install, `~/.claude/plugins/marketplaces/classiq/plugins/classiq-quantum-engineer`.
- Python with the `classiq` package. Pass `python_executable` to name it: the bot puts its folder first on the agent's `PATH` and tells the agent to use it. Use a real interpreter path, not a pyenv or asdf shim; shims write temp files outside the sandbox and fail.
- Claude authentication for the Agent SDK: `ANTHROPIC_API_KEY`, or a Claude login on the machine.
- A Classiq token file, `.classiq-credentials`, in `classiq_dir` (default `~/.config/classiq-ai-workspace`). It holds `classiqTokenAccount` and `classiqRefershTokenAccount`, the same format quantum_pente uses.

## Interface

```python
from fiat_lux_agents import ClassiqAgentBot

bot = ClassiqAgentBot(model="claude-sonnet-4-6", max_budget_usd=2.0)
session_id = None
async for event in bot.run("[Amit] Synthesize a 3-qubit GHZ state", "/data/ws/42", session_id):
    if event.kind == "result":
        session_id = event.data["session_id"]
```

`run()` yields `AgentEvent(kind, text, data)` objects:

| kind | text | data |
|---|---|---|
| `init` | empty | `session_id`, `skills`, `mcp_servers` |
| `text_delta` | a piece of agent prose as it is generated; only with `stream_text=True` | empty |
| `text` | a complete block of agent prose | empty |
| `tool_use` | short description, for example `Bash: python3 ghz.py` | `name`, `input` |
| `tool_result` | tool output, cut to 4,000 characters | `is_error` |
| `result` | final answer | `session_id`, `is_error`, `num_turns`, `cost_usd` |

Pass the last `session_id` as `resume_session_id` to continue the same conversation.

## Isolation

- `setting_sources=[]`: the agent ignores the host's `~/.claude` settings, hooks and plugins.
- Bash runs in the Agent SDK sandbox with no unsandboxed fallback.
- Writes are allowed only in the workspace folder and `classiq_dir`.
- Network access is allowed only to `DEFAULT_ALLOWED_DOMAINS`: `classiq.io`, its subdomains, and the two Classiq Amazon S3 bucket hosts that synthesis uses. Do not widen this to all of S3.
- The Classiq SDK is pointed at its token file with `PYTHON_KEYRING_BACKEND=keyring.backends.fail.Keyring`, so it never touches the macOS Keychain.

Tested end to end on December 14, 2026: the agent wrote, synthesized and saved a 3-qubit circuit.
