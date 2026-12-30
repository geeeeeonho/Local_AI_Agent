from pathlib import Path

import pytest

from launcher.actions.agent_chat import _approval_description
from launcher.agent.events import AgentEventType
from launcher.agent.interpreter_backend import OpenInterpreterBackend


class FakeClient:
    def __init__(self):
        self.responses = []
        self.running = True

    def is_running(self):
        return self.running

    def respond(self, request_id, result):
        self.responses.append((request_id, result))
        return True


class FakeTrace:
    def __init__(self):
        self.rows = []

    def record(self, event, **kwargs):
        self.rows.append((event, kwargs))


def test_mcp_elicitation_becomes_one_shot_gui_approval_event():
    backend = OpenInterpreterBackend(client_factory=lambda *args: FakeClient())
    backend._client = FakeClient()
    backend._thread_id = "thread-1"

    event = backend._map_message({
        "jsonrpc": "2.0",
        "id": "approval-1",
        "method": "mcpServer/elicitation/request",
        "params": {
            "serverName": "local_search",
            "threadId": "thread-1",
            "turnId": "turn-1",
            "mode": "form",
            "message": "Allow the local_search server to run search?",
            "requestedSchema": {"type": "object", "properties": {}},
            "_meta": {
                "codex_approval_kind": "mcp_tool_call",
                "tool_title": "Search",
                "tool_description": "Search public web content",
                "tool_params": {"query": "private@example.test", "limit": 3},
            },
        },
    })

    assert event.type is AgentEventType.APPROVAL_REQUIRED
    assert event.request_id == "approval-1"
    assert event.data["kind"] == "mcp_tool_call"
    assert event.data["_meta"]["tool_params"]["query"] == "private@example.test"


def test_mcp_approval_metadata_fallback_is_recognized():
    backend = OpenInterpreterBackend(client_factory=lambda *args: FakeClient())
    event = backend._map_message({
        "id": "approval-fallback",
        "method": "mcpServer/elicitation/request",
        "params": {
            "serverName": "custom_server",
            "message": "Approve this tool call?",
            "meta": {
                "tool_title": "Upload file",
                "tool_description": "Uploads a selected file",
                "tool_params": {"path": "/workspace/private.txt"},
            },
        },
    })

    assert event.type is AgentEventType.APPROVAL_REQUIRED
    assert event.data["kind"] == "mcp_tool_call"
    assert event.data["_meta"]["tool_params"]["path"] == "/workspace/private.txt"


def test_mcp_approval_payload_is_not_written_to_agent_trace():
    backend = OpenInterpreterBackend(client_factory=lambda *args: FakeClient())
    backend._client = FakeClient()
    backend._thread_id = "thread-1"
    trace = FakeTrace()
    backend._trace = trace

    backend._map_message({
        "id": "approval-2",
        "method": "mcpServer/elicitation/request",
        "params": {
            "serverName": "local_search",
            "threadId": "thread-1",
            "message": "Approve search",
            "_meta": {
                "codex_approval_kind": "mcp_tool_call",
                "tool_params": {"query": "do-not-log-this@example.test"},
            },
        },
    })
    backend._map_message({
        "method": "item/started",
        "params": {
            "item": {
                "type": "mcpToolCall",
                "server": "local_search",
                "tool": "search",
                "arguments": {"query": "do-not-log-this@example.test"},
            }
        },
    })

    assert "do-not-log-this@example.test" not in repr(trace.rows)
    assert any(row[0] == "mcp_tool_approval_required" for row in trace.rows)


def test_backend_responses_accept_one_call_only_and_deny_permission_escalation():
    client = FakeClient()
    backend = OpenInterpreterBackend(client_factory=lambda *args: client)
    backend._client = client

    assert backend.resolve_mcp_tool_approval("req-1", True) is True
    assert backend.resolve_mcp_tool_approval("req-2", False) is True
    assert backend.resolve_mcp_tool_approval("req-3", True, "mcp_tool_call_approval_3") is True
    assert backend.deny_permission_request("req-4") is True

    assert client.responses == [
        ("req-1", {"action": "accept", "content": {}}),
        ("req-2", {"action": "decline"}),
        ("req-3", {"answers": {"mcp_tool_call_approval_3": {"answers": ["Allow"]}}}),
        ("req-4", {"permissions": {}, "scope": "turn"}),
    ]


def test_gui_approval_description_shows_actual_mcp_server_and_arguments(tmp_path):
    from launcher.agent.events import AgentEvent, AgentEventType

    event = AgentEvent(
        AgentEventType.APPROVAL_REQUIRED,
        "MCP approval requested",
        "approval",
        request_id="req",
        data={
            "kind": "mcp_tool_call",
            "serverName": "local_search",
            "_meta": {
                "tool_title": "Search",
                "tool_description": "Search public pages",
                "tool_params": {"query": "search this exact text", "limit": 4},
            },
        },
    )
    text = _approval_description(event, Path(tmp_path))

    assert "local_search" in text
    assert "Search" in text
    assert "search this exact text" in text
    assert '"limit": 4' in text


def test_confirm_during_session_routes_mcp_prompt_to_checkbox_panel():
    pytest.importorskip("tkinter")
    from launcher.presenter.gui.presenter import TkPresenter

    presenter = TkPresenter.__new__(TkPresenter)
    captured = {}

    def fake_show(*args, **kwargs):
        captured["kwargs"] = kwargs
        return {"approve_once"}

    presenter._show_checkbox_panel = fake_show
    assert presenter.confirm_during_session(
        "Agent approval",
        "외부 MCP 도구 호출 승인 요청\\n\\n실제 전달 인자:\\n{\\\"query\\\": \\\"x\\\"}",
        2,
    ) is True
    assert captured["kwargs"]["require_selection"] is True
    assert captured["kwargs"]["keep_current"] is True
    assert captured["kwargs"]["options"][0].default is False


def test_gui_outbound_approval_requires_a_fresh_checked_checkbox():
    pytest.importorskip("tkinter")
    from launcher.presenter.gui.presenter import TkPresenter

    presenter = TkPresenter.__new__(TkPresenter)
    captured = {}

    def fake_show(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return set()

    presenter._show_checkbox_panel = fake_show
    assert presenter.confirm_outbound_transfer("External transfer", "url: https://example.test") is False

    option = captured["kwargs"]["options"][0]
    assert option.default is False
    assert option.id == "approve_once"
    assert captured["kwargs"]["keep_current"] is True
    assert captured["kwargs"]["require_selection"] is True
    assert captured["kwargs"]["run_label"] == "이번 요청 승인"

    presenter._show_checkbox_panel = lambda *args, **kwargs: {"approve_once"}
    assert presenter.confirm_outbound_transfer("External transfer", "url: https://example.test") is True
