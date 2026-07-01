"""Gemini 协议适配器。

支持 Google Generative AI API（Gemini 系列模型）。
关键差异：system prompt 为 systemInstruction 顶层参数、tool 结果用 functionResponse。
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


class GeminiAdapter(ProviderAdapter):

    @property
    def name(self) -> str:
        return "gemini"

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            supports_tools=True,
            supports_streaming=True,
            supports_vision=True,
            supports_thinking=False,
            supports_system_message=False,  # systemInstruction 顶层参数
            max_context_tokens=1_000_000,
            tool_result_in_user_message=False,
        )

    # ── 请求构建 ──

    def build_request(self, req: ChatRequest, model: str) -> tuple[str, dict, dict]:
        contents = self.format_messages_for_provider(req.messages, req.system_prompt)
        tools = self.format_tools_for_provider(req.tools) if req.tools else None

        payload: dict[str, Any] = {"contents": contents}
        if req.system_prompt:
            payload["systemInstruction"] = {"parts": [{"text": req.system_prompt}]}
        if tools:
            payload["tools"] = tools
        if req.max_tokens or req.temperature is not None:
            gen_config: dict[str, Any] = {}
            if req.max_tokens:
                gen_config["maxOutputTokens"] = req.max_tokens
            if req.temperature is not None:
                gen_config["temperature"] = req.temperature
            payload["generationConfig"] = gen_config

        endpoint = "streamGenerateContent" if req.stream else "generateContent"
        url = self._base_url.rstrip("/") + f"/models/{model}:{endpoint}"
        if self._api_key:
            import urllib.parse
            url += f"?key={urllib.parse.quote(self._api_key)}"

        headers = {"Content-Type": "application/json"}
        return url, payload, headers

    def format_messages_for_provider(self, messages: list[dict], system_prompt: str) -> list[dict]:
        contents: list[dict] = []
        for m in messages:
            role = m.get("role", "user")
            content = m.get("content", "")

            if role == "system":
                continue

            gemini_role = "model" if role == "assistant" else "user"

            # tool role → functionResponse
            if role == "tool":
                contents.append({
                    "role": "user",
                    "parts": [{
                        "functionResponse": {
                            "name": m.get("name", ""),
                            "response": {"result": content},
                        },
                    }],
                })
                continue

            # assistant 消息带 tool_calls
            if role == "assistant" and m.get("tool_calls"):
                parts: list[dict[str, Any]] = []
                if content:
                    parts.append({"text": content})
                for tc in m["tool_calls"]:
                    func = tc.get("function") or {}
                    args = self._parse_arguments(func.get("arguments"))
                    parts.append({
                        "functionCall": {
                            "name": func.get("name", ""),
                            "args": args,
                        },
                    })
                contents.append({"role": gemini_role, "parts": parts})
                continue

            contents.append({"role": gemini_role, "parts": [{"text": content}]})

        return contents

    def format_tools_for_provider(self, tools: list[dict]) -> list[dict]:
        declarations: list[dict] = []
        for t in tools:
            # OpenAI 格式 {"type": "function", "function": {"name": ..., ...}} → 提取内部字段
            if isinstance(t, dict) and t.get("type") == "function" and isinstance(t.get("function"), dict):
                func = t["function"]
                declarations.append({
                    "name": func.get("name", ""),
                    "description": func.get("description", ""),
                    "parameters": func.get("parameters", {}),
                })
            else:
                declarations.append({
                    "name": t.get("name", ""),
                    "description": t.get("description", ""),
                    "parameters": t.get("parameters", {}),
                })
        return [{"functionDeclarations": declarations}]

    def format_tool_result(self, tool_call_id: str, tool_name: str, observation: str) -> dict:
        return {
            "role": "user",
            "parts": [{
                "functionResponse": {
                    "name": tool_name,
                    "response": {"result": observation},
                },
            }],
        }

    # ── 非流式响应解析 ──

    def parse_response(self, data: dict) -> Generator[ProviderEvent, None, None]:
        candidates = data.get("candidates") or []
        if not candidates:
            yield ErrorEvent(
                provider=self.name,
                error_type="api_error",
                message="Empty response from Gemini API",
                raw=data,
            )
            return

        parts = candidates[0].get("content", {}).get("parts", [])
        for i, part in enumerate(parts):
            if "text" in part:
                yield TextDeltaEvent(provider=self.name, text=part["text"], raw=part)
            elif "functionCall" in part:
                fc = part["functionCall"]
                yield ToolCallStartEvent(
                    provider=self.name,
                    tool_name=fc.get("name", ""),
                    index=i,
                    raw=part,
                )
                yield ToolCallCompleteEvent(
                    provider=self.name,
                    tool_name=fc.get("name", ""),
                    arguments=fc.get("args") or {},
                    index=i,
                    raw=part,
                )

        usage = data.get("usageMetadata") or {}
        if usage:
            yield UsageEvent(
                provider=self.name,
                input_tokens=usage.get("promptTokenCount", 0),
                output_tokens=usage.get("candidatesTokenCount", 0),
                raw=usage,
            )

        yield DoneEvent(
            provider=self.name,
            finish_reason=candidates[0].get("finishReason") or "STOP",
            raw=data,
        )

    # ── 流式事件解析 ──

    def parse_stream_event(self, event_data: str) -> ProviderEvent | None:
        """Gemini 流式响应是 JSON 数组的增量，每个 data 行是一个完整 JSON。"""
        try:
            data = json.loads(event_data)
        except json.JSONDecodeError:
            return None

        candidates = data.get("candidates") or []
        if not candidates:
            return None

        parts = candidates[0].get("content", {}).get("parts", [])
        for part in parts:
            if "text" in part:
                return TextDeltaEvent(provider=self.name, text=part["text"], raw=data)
            elif "functionCall" in part:
                fc = part["functionCall"]
                return ToolCallCompleteEvent(
                    provider=self.name,
                    tool_name=fc.get("name", ""),
                    arguments=fc.get("args") or {},
                    raw=data,
                )

        finish = candidates[0].get("finishReason")
        if finish:
            return DoneEvent(provider=self.name, finish_reason=finish, raw=data)

        return None

    def get_stream_terminator(self) -> str:
        return ""  # Gemini 流式通过连接关闭终止

    # ── 模型列表 ──

    def build_models_request(self, base_url: str, api_key: str) -> tuple[str, dict]:
        """Gemini 模型列表端点：GET /models?key=...。"""
        import urllib.parse
        url = base_url.rstrip("/") + "/models"
        if api_key:
            url = f"{url}?key={urllib.parse.quote(api_key)}"
        headers: dict[str, str] = {
            "Content-Type": "application/json",
        }
        return url, headers

    def parse_models_response(self, data: dict) -> list[dict[str, Any]]:
        """Gemini 模型列表响应：{"models": [{"name": "models/gemini-pro", ...}]}。"""
        items = data.get("models") if isinstance(data, dict) else []
        if not isinstance(items, list):
            return []
        result: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "") or "").strip()
            if name.startswith("models/"):
                name = name[len("models/"):]
            if not name:
                continue
            entry = dict(item)
            entry["id"] = name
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
