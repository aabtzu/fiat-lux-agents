import pytest

pytest.importorskip("claude_agent_sdk")

from claude_agent_sdk import (
    AssistantMessage,
    ResultMessage,
    StreamEvent,
    SystemMessage,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from fiat_lux_agents.classiq_agent_bot import (
    DEFAULT_ALLOWED_DOMAINS,
    ClassiqAgentBot,
    to_events,
)


def test_build_options_confines_agent_to_workspace(tmp_path):
    bot = ClassiqAgentBot(
        plugin_path=tmp_path / "plugin", classiq_dir=tmp_path / "creds"
    )
    options = bot.build_options(tmp_path / "ws", resume_session_id="abc")

    assert options.cwd == str((tmp_path / "ws").resolve())
    assert options.setting_sources == []
    assert options.resume == "abc"
    assert options.plugins == [{"type": "local", "path": str(tmp_path / "plugin")}]
    assert options.env["CLASSIQ_DIR"] == str(tmp_path / "creds")
    assert options.sandbox["enabled"] is True
    assert options.sandbox["allowUnsandboxedCommands"] is False
    assert options.sandbox["network"]["allowedDomains"] == list(DEFAULT_ALLOWED_DOMAINS)
    assert options.sandbox["filesystem"]["allowWrite"] == [str(tmp_path / "creds")]


def test_python_executable_goes_first_on_path_and_into_instructions(tmp_path):
    python = tmp_path / "py" / "bin" / "python3"
    bot = ClassiqAgentBot(python_executable=python)
    options = bot.build_options(tmp_path / "ws")

    assert options.env["PATH"].startswith(str(python.parent))
    assert str(python) in options.system_prompt["append"]


def test_no_python_executable_leaves_path_alone(tmp_path):
    options = ClassiqAgentBot().build_options(tmp_path / "ws")
    assert "PATH" not in options.env


def test_allowed_domains_never_include_all_of_s3():
    assert not any(d.endswith("*.s3.amazonaws.com") for d in DEFAULT_ALLOWED_DOMAINS)
    assert "*.amazonaws.com" not in DEFAULT_ALLOWED_DOMAINS


def test_to_events_converts_assistant_tool_and_result_messages():
    assistant = AssistantMessage(
        content=[
            TextBlock(text="Writing the circuit."),
            ToolUseBlock(id="t1", name="Bash", input={"command": "python3 ghz.py"}),
        ],
        model="m",
    )
    tool_result = UserMessage(
        content=[ToolResultBlock(tool_use_id="t1", content="Width: 3", is_error=False)]
    )
    result = ResultMessage(
        subtype="success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=False,
        num_turns=3,
        session_id="s1",
        total_cost_usd=0.1,
        result="Done.",
    )

    events = to_events(assistant) + to_events(tool_result) + to_events(result)

    assert [e.kind for e in events] == ["text", "tool_use", "tool_result", "result"]
    assert events[1].text == "Bash: python3 ghz.py"
    assert events[2].text == "Width: 3"
    assert events[3].data["session_id"] == "s1"
    assert events[3].data["cost_usd"] == 0.1


def test_to_events_keeps_only_init_system_messages():
    init = SystemMessage(subtype="init", data={"session_id": "s1", "skills": ["a"]})
    other = SystemMessage(subtype="status", data={})

    assert to_events(other) == []
    [event] = to_events(init)
    assert event.kind == "init"
    assert event.data["session_id"] == "s1"


def test_stream_text_turns_on_partial_messages(tmp_path):
    assert (
        ClassiqAgentBot(stream_text=True)
        .build_options(tmp_path)
        .include_partial_messages
    )
    assert not ClassiqAgentBot().build_options(tmp_path).include_partial_messages


def test_text_deltas_become_events_and_other_stream_events_are_dropped():
    def stream(event, parent=None):
        return StreamEvent(
            uuid="u", session_id="s", event=event, parent_tool_use_id=parent
        )

    text = {
        "type": "content_block_delta",
        "delta": {"type": "text_delta", "text": "Hel"},
    }
    tool_json = {"type": "content_block_delta", "delta": {"type": "input_json_delta"}}

    assert [(e.kind, e.text) for e in to_events(stream(text))] == [
        ("text_delta", "Hel")
    ]
    assert to_events(stream(tool_json)) == []
    assert to_events(stream({"type": "message_start"})) == []
    assert to_events(stream(text, parent="tool-1")) == []
