"""Provider Adapter 注册表。

管理所有 Provider Adapter 实例，支持按名称查找和自动推断。
"""

from __future__ import annotations

from slicead.infrastructure.provider_adapter import ProviderAdapter


class AdapterRegistry:
    """Provider Adapter 注册表。"""

    def __init__(self) -> None:
        self._adapters: dict[str, ProviderAdapter] = {}

    def register(self, adapter: ProviderAdapter) -> None:
        """注册 adapter。"""
        self._adapters[adapter.name] = adapter

    def get(self, name: str) -> ProviderAdapter | None:
        """按名称获取 adapter。"""
        return self._adapters.get(name.lower().strip())

    def list_providers(self) -> list[str]:
        """列出所有已注册的 provider 名称。"""
        return list(self._adapters.keys())

    def auto_detect(self, base_url: str, model: str = "") -> ProviderAdapter:
        """根据 base_url 和 model 名自动推断 provider。

        推断规则：
        1. URL 包含 "anthropic" → anthropic
        2. URL 包含 "generativelanguage.googleapis" → gemini
        3. URL 包含 ":11434" 或 "ollama" → ollama
        4. 其他 → openai（OpenAI 兼容）
        """
        url_lower = base_url.lower()

        if "anthropic" in url_lower:
            adapter = self._adapters.get("anthropic")
            if adapter:
                return adapter

        if "generativelanguage.googleapis" in url_lower:
            adapter = self._adapters.get("gemini")
            if adapter:
                return adapter

        if ":11434" in url_lower or "ollama" in url_lower:
            adapter = self._adapters.get("ollama")
            if adapter:
                return adapter

        # 默认 OpenAI 兼容
        return self._adapters.get("openai") or list(self._adapters.values())[0]


# ── 全局注册表 ──

_registry: AdapterRegistry | None = None


def get_adapter_registry() -> AdapterRegistry:
    """获取全局注册表。"""
    global _registry
    if _registry is None:
        _registry = AdapterRegistry()
    return _registry


def init_adapters() -> AdapterRegistry:
    """应用启动时调用，注册所有 adapter 并返回注册表。"""
    from slicead.infrastructure.adapters.openai_adapter import OpenAIAdapter
    from slicead.infrastructure.adapters.anthropic_adapter import AnthropicAdapter
    from slicead.infrastructure.adapters.ollama_adapter import OllamaAdapter
    from slicead.infrastructure.adapters.gemini_adapter import GeminiAdapter

    registry = get_adapter_registry()
    registry.register(OpenAIAdapter())
    registry.register(AnthropicAdapter())
    registry.register(OllamaAdapter())
    registry.register(GeminiAdapter())
    return registry
