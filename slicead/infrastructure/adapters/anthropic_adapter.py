"""Anthropic 协议适配器。

支持 Anthropic Messages API（Claude 系列模型）。
关键差异：system prompt 为顶层参数、tool_result 在 user 消息中、严格 user/assistant 交替。
"""

from __future__ import annotations

import json
from typing import Any, Generator

from slicead.infrastructure.provider_adapter import (
    ChatRequest,
    ProviderAdapter,
    ProviderCapabilities,
)
from slicead.infrastructure.provider_events import (
    DoneEvent,
    ErrorEvent,
    ProviderEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    ToolCallCompleteEvent,
    ToolCallDeltaEvent,
    ToolCallStartEvent,
    UsageEvent,
)


class AnthropicAdapter(ProviderAdapter):

    @property
    def name(self) -> str:
        return "anthropic"

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            supports_tools=True,
            supports_streaming=True,
            supports_vision=True,
            supports_thinking=True,
            supports_system_message=False,  # system 是顶层参数
            max_context_tokens=200_000,
            tool_result_in_user_message=True,
        )

    # ── 请求构建 ──

    def build_request(self, req: ChatRequest, model: str) -> tuple[str, dict, dict]:
        messages = self.format_messages_for_provider(req.messages, req.system_prompt)
        tools = self.format_tools_for_provider(req.tools) if req.tools else None

        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": req.max_tokens or 8192,
            "messages": messages,
        }
        if req.system_prompt:
            payload["system"] = req.system_prompt
        if tools:
            payload["tools"] = tools
        if req.temperature is not None:
            payload["temperature"] = float(req.temperature)
        if req.stream:
            payload["stream"] = True

        url = self._anthropic_messages_url(self._base_url)
        headers = {
            "Content-Type": "application/json",
            "x-api-key": self._api_key,
            "anthropic-version": "2023-06-01",
            "Connection": "close",
        }
        return url, payload, headers

    def format_messages_for_provider(self, messages: list[dict], system_prompt: str) -> list[dict]:
        result: list[dict] = []
        for m in messages:
            role = m.get("role", "user")
            content = m.get("content", "")

            # system 消息由顶层参数处理
            if role == "system":
                continue

            # tool role → user 消息中的 tool_result block
            if role == "tool":
                tool_call_id = m.get("tool_call_id", "")
                result.append({
                    "role": "user",
                    "content": [{
                        "type": "tool_result",
                        "tool_use_id": tool_call_id,
                        "content": content,
                    }],
                })
                continue

            # assistant 消息带 tool_calls → content block 数组
            if role == "assistant" and m.get("tool_calls"):
                blocks: list[dict[str, Any]] = []
                if content:
                    blocks.append({"type": "text", "text": content})
                for tc in m["tool_calls"]:
                    func = tc.get("function") or {}
                    args = self._parse_arguments(func.get("arguments"))
                    blocks.append({
                        "type": "tool_use",
                        "id": tc.get("id", ""),
                        "name": func.get("name", ""),
                        "input": args,
                    })
                result.append({"role": "assistant", "content": blocks})
                continue

            # 普通 user/assistant 消息
            result.append({"role": role, "content": content})

        return result

    def format_tools_for_provider(self, tools: list[dict]) -> list[dict]:
        result: list[dict] = []
        for t in tools:
            # OpenAI 格式 {"type": "function", "function": {"name": ..., ...}} → 提取内部字段
            if isinstance(t, dict) and t.get("type") == "function" and isinstance(t.get("function"), dict):
                func = t["function"]
                result.append({
                    "name": func.get("name", ""),
                    "description": func.get("description", ""),
                    "input_schema": func.get("parameters", {}),
                })
            else:
                result.append({
                    "name": t.get("name", ""),
                    "description": t.get("description", ""),
                    "input_schema": t.get("parameters", {}),
                })
        return result

    def format_tool_result(self, tool_call_id: str, tool_name: str, observation: str) -> dict:
        return {
            "role": "user",
            "content": [{
                "type": "tool_result",
                "tool_use_id": tool_call_id,
                "content": observation,
            }],
        }

    # ── 非流式响应解析 ──

    def parse_response(self, data: dict) -> Generator[ProviderEvent, None, None]:
        for block in data.get("content") or []:
            block_type = block.get("type", "")
            if block_type == "text":
                text = block.get("text", "")
                if text:
                    yield TextDeltaEvent(provider=self.name, text=text, raw=block)
            elif block_type == "thinking":
                thinking = block.get("thinking", "")
                if thinking:
                    yield ThinkingDeltaEvent(provider=self.name, text=thinking, raw=block)
            elif block_type == "tool_use":
                tc_id = block.get("id", "")
                tc_name = block.get("name", "")
                tc_input = block.get("input") or {}
                yield ToolCallStartEvent(
                    provider=self.name,
                    tool_call_id=tc_id,
                    tool_name=tc_name,
                    raw=block,
                )
                yield ToolCallCompleteEvent(
                    provider=self.name,
                    tool_call_id=tc_id,
                    tool_name=tc_name,
                    arguments=tc_input,
                    raw=block,
                )

        usage = data.get("usage") or {}
        if usage:
            yield UsageEvent(
                provider=self.name,
                input_tokens=usage.get("input_tokens", 0),
                output_tokens=usage.get("output_tokens", 0),
                cache_creation_input_tokens=usage.get("cache_creation_input_tokens", 0),
                cache_read_input_tokens=usage.get("cache_read_input_tokens", 0),
                raw=usage,
            )

        yield DoneEvent(
            provider=self.name,
            finish_reason=data.get("stop_reason") or "end_turn",
            raw=data,
        )

    # ── 流式事件解析 ──

    def parse_stream_event(self, event_data: str) -> ProviderEvent | None:
        """Anthropic SSE 事件格式：
        event: message_start / content_block_start / content_block_delta / content_block_stop / message_delta / message_stop
        data: {...}
        """
        try:
            data = json.loads(event_data)
        except json.JSONDecodeError:
            return None

        event_type = data.get("type") or ""

        if event_type == "message_start":
            message = data.get("message") or {}
            usage = message.get("usage") or {}
            if usage:
                return UsageEvent(
                    provider=self.name,
                    input_tokens=usage.get("input_tokens", 0),
                    output_tokens=usage.get("output_tokens", 0),
                    raw=data,
                )
            return None

        if event_type == "content_block_start":
            block = data.get("content_block") or {}
            block_type = block.get("type", "")
            if block_type == "tool_use":
                return ToolCallStartEvent(
                    provider=self.name,
                    tool_call_id=block.get("id", ""),
                    tool_name=block.get("name", ""),
                    index=data.get("index", 0),
                    raw=data,
                )
            if block_type == "thinking":
                return ThinkingDeltaEvent(provider=self.name, text="", raw=data)
            return None

        if event_type == "content_block_delta":
            delta = data.get("delta") or {}
            delta_type = delta.get("type", "")
            index = data.get("index", 0)

            if delta_type == "text_delta":
                text = delta.get("text", "")
                if text:
                    return TextDeltaEvent(provider=self.name, text=text, raw=data)
            elif delta_type == "thinking_delta":
                thinking = delta.get("thinking", "")
                if thinking:
                    return ThinkingDeltaEvent(provider=self.name, text=thinking, raw=data)
            elif delta_type == "input_json_delta":
                partial = delta.get("partial_json", "")
                if partial:
                    return ToolCallDeltaEvent(
                        provider=self.name,
                        arguments_delta=partial,
                        index=index,
                        raw=data,
                    )
            return None

        if event_type == "message_delta":
            delta = data.get("delta") or {}
            stop_reason = delta.get("stop_reason")
            usage = data.get("usage") or {}
            if stop_reason:
                return DoneEvent(provider=self.name, finish_reason=stop_reason, raw=data)
            if usage:
                return UsageEvent(
                    provider=self.name,
                    output_tokens=usage.get("output_tokens", 0),
                    raw=data,
                )
            return None

        return None

    def get_stream_terminator(self) -> str:
        return "message_stop"

    # ── 模型列表 ──

    def build_models_request(self, base_url: str, api_key: str) -> tuple[str, dict]:
        """Anthropic 模型列表端点：GET /v1/models，使用 x-api-key 认证。"""
        base = base_url.rstrip("/")
        if base.endswith("/v1"):
            url = base + "/models"
        elif base.endswith("/v1/models"):
            url = base
        else:
            url = base + "/v1/models"
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Connection": "close",
            "anthropic-version": "2023-06-01",
        }
        if api_key:
            headers["x-api-key"] = api_key
        return url, headers

    def parse_models_response(self, data: dict) -> list[dict[str, Any]]:
        """Anthropic 模型列表响应：{"data": [{"id": ...}]}。"""
        items = data.get("data") if isinstance(data, dict) else []
        if not isinstance(items, list):
            return []
        result: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            model_id = str(item.get("id", "") or "").strip()
            if not model_id:
                continue
            result.append(dict(item))
        return result

    # ── 内部方法 ──

    @staticmethod
    def _anthropic_messages_url(base_url: str) -> str:
        """拼接 Anthropic Messages 端点。

        自动补全 /v1，避免用户填写 https://api.anthropic.com 时请求到错误路径。
        """
        base = base_url.rstrip("/")
        if base.endswith("/v1"):
            return base + "/messages"
        if base.endswith("/v1/messages"):
            return base
        return base + "/v1/messages"

    @staticmethod
    def _parse_arguments(args: Any) -> dict[str, Any]:
        if isinstance(args, dict):
            return args
        if isinstance(args, str):
            try:
                return json.loads(args)
            except (json.JSONDecodeError, TypeError):
                return {}
        return {}
