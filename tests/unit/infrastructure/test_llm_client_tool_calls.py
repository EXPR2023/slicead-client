import json
import urllib.request

import pytest

from slicead.infrastructure.llm_client import LlmClient


def test_extract_openai_text_and_tools_supports_legacy_function_call():
    client = LlmClient()
    payload = {
        "choices": [
            {
                "message": {
                    "content": "",
                    "function_call": {
                        "name": "read_page_text",
                        "arguments": '{"page_number": 22}',
                    },
                }
            }
        ]
    }

    content, tool_calls = client._extract_openai_text_and_tools(payload)

    assert content == ""
    assert len(tool_calls) == 1
    assert tool_calls[0]["function"]["name"] == "read_page_text"
    assert "page_number" in tool_calls[0]["function"]["arguments"]


def test_chat_openai_compatible_passes_tool_choice(monkeypatch):
    client = LlmClient()
    captured = {}

    def _fake_post_json(_url, payload, _headers):
        captured["payload"] = payload
        return {"choices": [{"message": {"content": "ok", "tool_calls": []}}]}

    monkeypatch.setattr(client, "_post_json", _fake_post_json)

    content, tool_calls = client.chat_openai_compatible(
        base_url="https://example.com/v1",
        api_key="k",
        model="m",
        messages=[{"role": "user", "content": "hi"}],
        tools=[{"type": "function", "function": {"name": "read_page_text", "parameters": {"type": "object"}}}],
        tool_choice="required",
    )

    assert content == "ok"
    assert tool_calls == []
    assert captured["payload"].get("tool_choice") == "required"


def test_chat_openai_compatible_emits_model_monitor_events(monkeypatch):
    events = []
    client = LlmClient(lambda event_type, payload: events.append((event_type, payload)))

    def _fake_post_json(_url, _payload, _headers):
        return {
            "choices": [
                {
                    "finish_reason": "tool_calls",
                    "message": {
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "tc_1",
                                "type": "function",
                                "function": {"name": "read_page_text", "arguments": "{}"},
                            }
                        ],
                    }
                }
            ]
        }

    monkeypatch.setattr(client, "_post_json", _fake_post_json)

    content, tool_calls = client.chat_openai_compatible(
        base_url="https://example.com/v1",
        api_key="secret-key",
        model="model-x",
        messages=[{"role": "user", "content": "private question"}],
        tools=[{"type": "function", "function": {"name": "read_page_text", "parameters": {"type": "object"}}}],
    )

    request_payload = next(payload for event_type, payload in events if event_type == "llm_chat_request")
    response_payload = next(payload for event_type, payload in events if event_type == "llm_chat_response")
    serialized = json.dumps(events, ensure_ascii=False)

    assert content == ""
    assert len(tool_calls) == 1
    assert request_payload["model"] == "model-x"
    assert request_payload["endpoint"] == "example.com"
    assert request_payload["tool_names"] == ["read_page_text"]
    assert response_payload["tool_call_count"] == 1
    assert response_payload["tool_call_names"] == ["read_page_text"]
    assert response_payload["finish_reason"] == "tool_calls"
    assert response_payload["has_reasoning_content"] is False
    assert "secret-key" not in serialized
    assert "private question" not in serialized


def test_chat_openai_compatible_records_last_assistant_reasoning_message(monkeypatch):
    client = LlmClient()

    def _fake_post_json(_url, _payload, _headers):
        return {
            "choices": [
                {
                    "message": {
                        "content": "",
                        "reasoning_content": "先检查目录锚点，再读取候选页",
                        "tool_calls": [
                            {
                                "id": "tc_1",
                                "type": "function",
                                "function": {
                                    "name": "read_page_text",
                                    "arguments": '{"page_number": 2}',
                                },
                            }
                        ],
                    }
                }
            ]
        }

    monkeypatch.setattr(client, "_post_json", _fake_post_json)

    _content, _tool_calls = client.chat_openai_compatible(
        base_url="https://example.com/v1",
        api_key="k",
        model="m",
        messages=[{"role": "user", "content": "hi"}],
    )

    msg = client.get_last_openai_assistant_message()

    assert isinstance(msg, dict)
    assert msg.get("role") == "assistant"
    assert msg.get("reasoning_content") == "先检查目录锚点，再读取候选页"
    assert isinstance(msg.get("tool_calls"), list)


def test_post_json_sanitizes_lone_surrogate_in_messages(monkeypatch):
    client = LlmClient()
    captured = {}

    def _fake_request_json(_url, headers, method, data=None):
        captured["headers"] = headers
        captured["method"] = method
        captured["raw"] = data
        return {"ok": True}

    monkeypatch.setattr(client, "_request_json", _fake_request_json)

    bad_content = "前缀" + chr(0xD800) + "后缀"
    payload = {
        "model": "demo",
        "messages": [
            {"role": "system", "content": "ok"},
            {"role": "user", "content": bad_content},
        ],
    }

    resp = client._post_json("https://example.invalid/v1/chat/completions", payload, {"Content-Type": "application/json"})

    assert resp == {"ok": True}
    assert captured["method"] == "POST"
    body = captured["raw"].decode("utf-8")
    assert "\\ud800" not in body

    parsed = json.loads(body)
    assert parsed["messages"][1]["content"] == "前缀后缀"


def test_request_json_reports_response_read_timeout(monkeypatch):
    client = LlmClient()

    class _Reader:
        def read(self):
            raise TimeoutError("The read operation timed out")

    class _Response:
        fp = _Reader()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def getheader(self, _name, default=None):
            return default

    monkeypatch.setattr(urllib.request, "urlopen", lambda _request, timeout=None: _Response())

    with pytest.raises(RuntimeError) as exc_info:
        client._request_json(
            "https://example.invalid/v1/chat/completions",
            headers={"Content-Type": "application/json"},
            method="POST",
            data=b"{}",
            timeout_seconds=1,
            max_attempts=1,
        )

    assert "Network timeout" in str(exc_info.value)
    assert "read" in str(exc_info.value).lower()
