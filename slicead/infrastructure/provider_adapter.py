"""Provider Adapter 抽象基类。

定义 Provider Adapter 接口和统一请求格式。
Runtime 只通过 EventEmitter 消费事件，不直接调用 Adapter 方法。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Generator

from slicead.infrastructure.provider_events import ProviderEvent


@dataclass
class ChatRequest:
    """Adapter 接收的统一请求格式。由 Runtime 构建。"""
    messages: list[dict[str, Any]]
    system_prompt: str = ""
    tools: list[dict[str, Any]] = field(default_factory=list)
    max_tokens: int | None = None
    temperature: float | None = None
    stream: bool = True
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ProviderCapabilities:
    """Provider 能力声明。"""
    supports_tools: bool = True
    supports_streaming: bool = True
    supports_vision: bool = True
    supports_thinking: bool = False
    supports_system_message: bool = True
    max_context_tokens: int = 200_000
    tool_result_in_user_message: bool = False


class ProviderAdapter(ABC):
    """Provider 适配器抽象基类。

    职责：
    - 将 ChatRequest 转为 provider 特定的 HTTP 请求
    - 将 provider 响应/SSE 事件转为统一的 ProviderEvent
    - 将工具结果格式化为 provider 消息格式
    """

    # 运行时由 Router 注入
    _base_url: str = ""
    _api_key: str = ""

    @property
    @abstractmethod
    def name(self) -> str:
        """Provider 名称。"""
        ...

    @property
    @abstractmethod
    def capabilities(self) -> ProviderCapabilities:
        """Provider 能力声明。"""
        ...

    @abstractmethod
    def build_request(self, req: ChatRequest, model: str) -> tuple[str, dict, dict]:
        """将统一请求转为 (url, payload, headers)。"""
        ...

    @abstractmethod
    def parse_response(self, data: dict) -> Generator[ProviderEvent, None, None]:
        """将非流式响应转为事件流。"""
        ...

    @abstractmethod
    def parse_stream_event(self, event_data: str) -> ProviderEvent | None:
        """将一个 SSE data 行转为事件。返回 None 表示跳过。"""
        ...

    @abstractmethod
    def get_stream_terminator(self) -> str:
        """SSE 流终止标记。"""
        ...

    def format_messages_for_provider(self, messages: list[dict], system_prompt: str) -> list[dict]:
        """将内部消息格式转为 provider 格式。默认透传（OpenAI 兼容）。"""
        return messages

    def format_tools_for_provider(self, tools: list[dict]) -> list[dict]:
        """将工具定义转为 provider 格式。默认透传（OpenAI 兼容）。"""
        return tools

    def format_tool_result(self, tool_call_id: str, tool_name: str, observation: str) -> dict:
        """将工具结果转为 provider 消息格式。"""
        return {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "content": observation,
        }

    def build_models_request(self, base_url: str, api_key: str) -> tuple[str, dict]:
        """构建模型列表 HTTP 请求。返回 (url, headers)。

        默认实现：OpenAI 兼容的 GET /v1/models。
        子类可覆盖以适配不同的端点和认证方式。
        """
        base = base_url.rstrip("/")
        import urllib.parse
        if self._is_azure_inference(base):
            url = base + "/models"
        elif base.endswith("/v1"):
            url = base + "/models"
        else:
            url = base + "/v1/models"
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Connection": "close",
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return url, headers

    def parse_models_response(self, data: dict) -> list[dict[str, Any]]:
        """从模型列表 API 响应中提取模型信息。

        返回 [{"id": "model-name", ...}, ...] 列表。
        默认实现：OpenAI 兼容的 {"data": [{"id": ...}]} 格式。
        子类可覆盖以适配不同的响应结构。
        """
        items = data.get("data") if isinstance(data, dict) else []
        if not isinstance(items, list):
            return []
        result: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            model_id = ""
            for key in ("id", "name", "model"):
                value = str(item.get(key, "") or "").strip()
                if value:
                    model_id = value
                    break
            if not model_id:
                continue
            result.append(dict(item))
        return result

    @staticmethod
    def _is_azure_inference(base_url: str) -> bool:
        import urllib.parse
        hostname = (urllib.parse.urlparse(base_url).hostname or "").lower()
        return hostname == "models.inference.ai.azure.com"
