"""OpenAI 协议适配器。

支持 OpenAI 兼容 API（含 Azure、DeepSeek、通义千问等兼容服务）。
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


class OpenAIAdapter(ProviderAdapter):

    @property
    def name(self) -> str:
        return "openai"

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            supports_tools=True,
            supports_streaming=True,
            supports_vision=True,
            supports_thinking=False,
            supports_system_message=True,
            max_context_tokens=128_000,
            tool_result_in_user_message=False,
        )

    # ── 请求构建 ──

    def build_request(self, req: ChatRequest, model: str) -> tuple[str, dict, dict]:
        messages = self.format_messages_for_provider(req.messages, req.system_prompt)
        tools = self.format_tools_for_provider(req.tools) if req.tools else None

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": req.stream,
        }
        if tools:
            payload["tools"] = tools
        if req.max_tokens is not None:
            payload["max_tokens"] = max(1, int(req.max_tokens))
        if req.temperature is not None:
            payload["temperature"] = float(req.temperature)

        url = self._build_chat_url()
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._api_key}",
            "Connection": "close",
        }
        return url, payload, headers

    def format_messages_for_provider(self, messages: list[dict], system_prompt: str) -> list[dict]:
        result: list[dict] = []
        if system_prompt:
            result.append({"role": "system", "content": system_prompt})
        for m in messages:
            if m.get("role") == "system" and system_prompt:
                continue
            result.append(m)
        return result

    def format_tools_for_provider(self, tools: list[dict]) -> list[dict]:
        result: list[dict] = []
        for t in tools:
            # 已经是 OpenAI 格式 {"type": "function", "function": {...}} → 直接透传
            if isinstance(t, dict) and t.get("type") == "function" and isinstance(t.get("function"), dict):
                result.append(t)
            else:
                result.append({
                    "type": "function",
                    "function": {
                        "name": t.get("name", ""),
                        "description": t.get("description", ""),
                        "parameters": t.get("parameters", {}),
                    },
                })
        return result

    # ── 非流式响应解析 ──

    def parse_response(self, data: dict) -> Generator[ProviderEvent, None, None]:
        choices = data.get("choices") or []
        if not choices:
            yield ErrorEvent(
                provider=self.name,
                error_type="api_error",
                message="Empty response from API",
                raw=data,
            )
            return

        msg = choices[0].get("message", {})

        # 文本内容
        content = self._extract_content(msg)
        if content:
            yield TextDeltaEvent(provider=self.name, text=content, raw=data)

        # 工具调用
        for i, tc in enumerate(msg.get("tool_calls") or []):
            func = tc.get("function") or {}
            args = self._parse_arguments(func.get("arguments"))
            tc_id = tc.get("id", "")
            tc_name = func.get("name", "")
            yield ToolCallStartEvent(
                provider=self.name,
                tool_call_id=tc_id,
                tool_name=tc_name,
                index=i,
                raw=tc,
            )
            yield ToolCallCompleteEvent(
                provider=self.name,
                tool_call_id=tc_id,
                tool_name=tc_name,
                arguments=args,
                index=i,
                raw=tc,
            )

        # 用量
        usage = data.get("usage") or {}
        if usage:
            yield UsageEvent(
                provider=self.name,
                input_tokens=usage.get("prompt_tokens", 0),
                output_tokens=usage.get("completion_tokens", 0),
                raw=usage,
            )

        yield DoneEvent(
            provider=self.name,
            finish_reason=choices[0].get("finish_reason") or "stop",
            raw=data,
        )

    # ── 流式事件解析 ──

    def parse_stream_event(self, event_data: str) -> ProviderEvent | None:
        try:
            data = json.loads(event_data)
        except json.JSONDecodeError:
            return None

        choices = data.get("choices") or []

        # 无 choices 但有 usage（最终 chunk）
        if not choices:
            usage = data.get("usage")
            if usage:
                return UsageEvent(
                    provider=self.name,
                    input_tokens=usage.get("prompt_tokens", 0),
                    output_tokens=usage.get("completion_tokens", 0),
                    raw=data,
                )
            return None

        choice = choices[0]
        delta = choice.get("delta") or {}
        finish_reason = choice.get("finish_reason")

        # 文本增量
        content = delta.get("content")
        if content:
            return TextDeltaEvent(provider=self.name, text=content, raw=data)

        # 思考增量（reasoning_content）
        reasoning = delta.get("reasoning_content")
        if reasoning:
            return ThinkingDeltaEvent(provider=self.name, text=reasoning, raw=data)

        # 工具调用增量
        for tc in delta.get("tool_calls") or []:
            func = tc.get("function") or {}
            tc_id = tc.get("id", "")
            tc_index = tc.get("index", 0)

            if func.get("name"):
                return ToolCallStartEvent(
                    provider=self.name,
                    tool_call_id=tc_id,
                    tool_name=func["name"],
                    index=tc_index,
                    raw=data,
                )
            if func.get("arguments"):
                return ToolCallDeltaEvent(
                    provider=self.name,
                    tool_call_id=tc_id,
                    arguments_delta=func["arguments"],
                    index=tc_index,
                    raw=data,
                )

        # 完成
        if finish_reason:
            return DoneEvent(provider=self.name, finish_reason=finish_reason, raw=data)

        return None

    def get_stream_terminator(self) -> str:
        return "[DONE]"

    # ── 内部方法 ──

    def _build_chat_url(self) -> str:
        base = self._base_url.rstrip("/")
        if self._is_azure_inference(base):
            return base + "/chat/completions"
        if base.endswith("/v1"):
            return base + "/chat/completions"
        return base + "/v1/chat/completions"

    @staticmethod
    def _is_azure_inference(base_url: str) -> bool:
        import urllib.parse
        hostname = (urllib.parse.urlparse(base_url).hostname or "").lower()
        return hostname == "models.inference.ai.azure.com"

    @staticmethod
    def _extract_content(msg: dict) -> str:
        content_obj = msg.get("content")
        if isinstance(content_obj, list):
            parts = []
            for item in content_obj:
                if isinstance(item, dict):
                    text = str(item.get("text", "") or "").strip()
                    if text:
                        parts.append(text)
            return "\n".join(parts).strip()
        return str(content_obj or "").strip()

    @staticmethod
    def _parse_arguments(args_str: str | None) -> dict[str, Any]:
        if not args_str:
            return {}
        if isinstance(args_str, dict):
            return args_str
        try:
            return json.loads(args_str)
        except (json.JSONDecodeError, TypeError):
            return {}
