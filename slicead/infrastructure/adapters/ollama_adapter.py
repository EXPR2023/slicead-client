"""Ollama 协议适配器。

支持本地 Ollama 服务（默认端口 11434）。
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
    ToolCallCompleteEvent,
    ToolCallStartEvent,
    UsageEvent,
)


class OllamaAdapter(ProviderAdapter):

    @property
    def name(self) -> str:
        return "ollama"

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            supports_tools=True,
            supports_streaming=True,
            supports_vision=True,
            supports_thinking=False,
            supports_system_message=True,
            max_context_tokens=32_768,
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
            payload.setdefault("options", {})["num_predict"] = req.max_tokens
        if req.temperature is not None:
            payload.setdefault("options", {})["temperature"] = req.temperature

        url = self._base_url.rstrip("/") + "/api/chat"
        headers = {"Content-Type": "application/json"}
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
        message = data.get("message") or {}

        content = message.get("content") or ""
        if content:
            yield TextDeltaEvent(provider=self.name, text=content, raw=data)

        for i, tc in enumerate(message.get("tool_calls") or []):
            func = tc.get("function") or {}
            args = self._parse_arguments(func.get("arguments"))
            yield ToolCallStartEvent(
                provider=self.name,
                tool_name=func.get("name", ""),
                index=i,
                raw=tc,
            )
            yield ToolCallCompleteEvent(
                provider=self.name,
                tool_name=func.get("name", ""),
                arguments=args,
                index=i,
                raw=tc,
            )

        yield DoneEvent(
            provider=self.name,
            finish_reason="stop" if not message.get("tool_calls") else "tool_use",
            raw=data,
        )

    # ── 流式事件解析 ──

    def parse_stream_event(self, event_data: str) -> ProviderEvent | None:
        try:
            data = json.loads(event_data)
        except json.JSONDecodeError:
            return None

        message = data.get("message") or {}

        content = message.get("content")
        if content:
            return TextDeltaEvent(provider=self.name, text=content, raw=data)

        tool_calls = message.get("tool_calls") or []
        for tc in tool_calls:
            func = tc.get("function") or {}
            args = self._parse_arguments(func.get("arguments"))
            return ToolCallCompleteEvent(
                provider=self.name,
                tool_name=func.get("name", ""),
                arguments=args,
                raw=data,
            )

        if data.get("done"):
            return DoneEvent(provider=self.name, finish_reason="stop", raw=data)

        return None

    def get_stream_terminator(self) -> str:
        return "done"

    # ── 模型列表 ──

    def build_models_request(self, base_url: str, api_key: str) -> tuple[str, dict]:
        """Ollama 模型列表端点：GET /api/tags。"""
        _ = api_key  # Ollama 本地服务不需要认证
        url = base_url.rstrip("/") + "/api/tags"
        headers: dict[str, str] = {
            "Content-Type": "application/json",
        }
        return url, headers

    def parse_models_response(self, data: dict) -> list[dict[str, Any]]:
        """Ollama 模型列表响应：{"models": [{"name": ...}]}。"""
        items = data.get("models") if isinstance(data, dict) else []
        if not isinstance(items, list):
            return []
        result: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "") or "").strip()
            if not name:
                continue
            entry = dict(item)
            entry.setdefault("id", name)
            result.append(entry)
        return result

    # ── 内部方法 ──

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
