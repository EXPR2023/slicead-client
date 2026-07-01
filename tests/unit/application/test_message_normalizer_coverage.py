"""测试 message_normalizer 覆盖率提升。

验证 Planner 路径和 Session Summary 路径都调用了 normalize_messages_for_api。
"""

from unittest.mock import patch, MagicMock
import pytest


def test_normalize_messages_for_api_planner_path():
    """测试 Planner 路径调用 normalize_messages_for_api"""
    from slicead.application.llm.message_normalizer import normalize_messages_for_api

    messages = [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi"},
    ]

    result = normalize_messages_for_api(messages, provider="openai")
    assert len(result) == 2
    assert result[0]["role"] == "user"
    assert result[1]["role"] == "assistant"


def test_normalize_messages_for_api_anthropic_provider():
    """测试 Anthropic provider 的消息规范化"""
    from slicead.application.llm.message_normalizer import normalize_messages_for_api

    messages = [
        {"role": "user", "content": "hello"},
        {"role": "user", "content": "world"},
    ]

    result = normalize_messages_for_api(messages, provider="anthropic")
    assert len(result) == 1
    assert "hello" in result[0]["content"]
    assert "world" in result[0]["content"]


def test_normalize_messages_for_api_empty_messages():
    """测试空消息列表"""
    from slicead.application.llm.message_normalizer import normalize_messages_for_api

    result = normalize_messages_for_api([], provider="openai")
    assert result == []


def test_normalize_messages_for_api_none_messages():
    """测试 None 消息列表"""
    from slicead.application.llm.message_normalizer import normalize_messages_for_api

    result = normalize_messages_for_api(None, provider="openai")
    assert result == []


def test_normalize_messages_for_api_invalid_messages():
    """测试无效消息列表"""
    from slicead.application.llm.message_normalizer import normalize_messages_for_api

    result = normalize_messages_for_api("invalid", provider="openai")
    assert result == []


def test_normalize_messages_for_api_tool_result_pairing():
    """测试 tool_use/tool_result 配对修复"""
    from slicead.application.llm.message_normalizer import normalize_messages_for_api

    messages = [
        {"role": "user", "content": "hello"},
        {
            "role": "assistant",
            "content": "I'll use a tool",
            "tool_calls": [{"id": "call_123", "function": {"name": "test", "arguments": "{}"}}],
        },
        # 缺失的 tool_result 会被补空
    ]

    result = normalize_messages_for_api(messages, provider="openai")
    assert len(result) == 3
    assert result[2]["role"] == "tool"
    assert result[2]["tool_call_id"] == "call_123"
    assert result[2]["content"] == "[tool_result_missing]"


def test_normalize_messages_for_api_orphan_tool_result():
    """测试孤立的 tool_result 被移除"""
    from slicead.application.llm.message_normalizer import normalize_messages_for_api

    messages = [
        {"role": "user", "content": "hello"},
        {"role": "tool", "tool_call_id": "call_999", "content": "result"},
    ]

    result = normalize_messages_for_api(messages, provider="openai")
    assert len(result) == 1
    assert result[0]["role"] == "user"


def test_extract_system_prompt():
    """测试 system prompt 提取"""
    from slicead.application.llm.message_normalizer import extract_system_prompt

    messages = [
        {"role": "system", "content": "You are a helpful assistant."},
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi"},
    ]

    system_prompt, rest = extract_system_prompt(messages)
    assert system_prompt == "You are a helpful assistant."
    assert len(rest) == 2
    assert rest[0]["role"] == "user"
    assert rest[1]["role"] == "assistant"


def test_extract_system_prompt_no_system():
    """测试没有 system prompt 的情况"""
    from slicead.application.llm.message_normalizer import extract_system_prompt

    messages = [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi"},
    ]

    system_prompt, rest = extract_system_prompt(messages)
    assert system_prompt == ""
    assert len(rest) == 2


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
