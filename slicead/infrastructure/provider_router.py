"""Provider Router — 路由 + 降级。

负责选择 adapter、处理降级、管理请求生命周期。
"""

from __future__ import annotations

import logging
import threading
from typing import Generator

from slicead.infrastructure.adapter_registry import AdapterRegistry
from slicead.infrastructure.event_emitter import EventEmitter
from slicead.infrastructure.provider_adapter import ChatRequest, ProviderAdapter
from slicead.infrastructure.provider_events import (
    DoneEvent,
    ErrorEvent,
    EventType,
    ProviderEvent,
    RequestStartedEvent,
)

logger = logging.getLogger(__name__)


class ProviderRouter:
    """Provider 路由器。"""

    def __init__(self, registry: AdapterRegistry) -> None:
        self.registry = registry
        self._fallback_chain: list[str] = []

    def set_fallback_chain(self, chain: list[str]) -> None:
        """设置降级链。例如 ["anthropic", "openai"]。"""
        self._fallback_chain = list(chain)

    def resolve_adapter(self, provider: str | None, base_url: str, model: str = "") -> ProviderAdapter:
        """解析 adapter。优先用 provider 名称，否则自动推断。"""
        if provider:
            adapter = self.registry.get(provider)
            if adapter:
                return adapter
        return self.registry.auto_detect(base_url, model)

    def execute(
        self,
        adapter: ProviderAdapter,
        req: ChatRequest,
        model: str,
        base_url: str,
        api_key: str,
        *,
        http_post_fn=None,
        http_stream_fn=None,
        timeout_seconds: int | None = None,
        max_attempts: int | None = None,
    ) -> EventEmitter:
        """执行请求，返回事件发射器。

        流式模式下，SSE 消费在后台线程运行，emitter 立即返回，
        调用方可通过 for event in emitter 实时消费事件。
        """
        emitter = EventEmitter()
        adapter._base_url = base_url
        adapter._api_key = api_key

        try:
            url, payload, headers = adapter.build_request(req, model)
            emitter.emit(RequestStartedEvent(provider=adapter.name, model=model))

            if req.stream and http_stream_fn is not None:
                # 后台线程消费 SSE，emitter 立即返回供调用方实时迭代
                def _stream_worker():
                    try:
                        self._execute_stream(adapter, url, payload, headers, emitter, http_stream_fn, timeout_seconds=timeout_seconds)
                    except Exception as exc:
                        error_type = self._classify_error(exc)
                        detail = str(exc)
                        # 附加上下文
                        model_name = payload.get("model", "?") if isinstance(payload, dict) else "?"
                        detail = f"{detail}\n  流式请求失败: provider={adapter.name}  model={model_name}  url={url}"
                        emitter.emit(ErrorEvent(
                            provider=adapter.name,
                            error_type=error_type,
                            message=detail,
                            recoverable=error_type in {"rate_limit", "timeout", "network_error"},
                        ))
                    finally:
                        emitter.close()

                thread = threading.Thread(target=_stream_worker, name="sse-stream", daemon=True)
                thread.start()
                return emitter  # 立即返回，不等线程结束

            elif http_post_fn is not None:
                self._execute_sync(adapter, url, payload, headers, emitter, http_post_fn, timeout_seconds=timeout_seconds, max_attempts=max_attempts)
            else:
                emitter.emit(ErrorEvent(
                    provider=adapter.name,
                    error_type="config_error",
                    message="No HTTP function provided",
                    recoverable=False,
                ))

        except Exception as exc:
            error_type = self._classify_error(exc)
            emitter.emit(ErrorEvent(
                provider=adapter.name,
                error_type=error_type,
                message=str(exc),
                recoverable=error_type in {"rate_limit", "timeout", "network_error"},
            ))

        emitter.close()
        return emitter

    def execute_with_fallback(
        self,
        primary_provider: str,
        req: ChatRequest,
        model: str,
        base_url: str,
        api_key: str,
        *,
        http_post_fn=None,
        http_stream_fn=None,
    ) -> EventEmitter:
        """带降级的执行。"""
        tried: set[str] = set()
        current_provider = primary_provider
        current_base_url = base_url
        current_api_key = api_key

        while True:
            adapter = self.resolve_adapter(current_provider, current_base_url, model)
            tried.add(adapter.name)

            emitter = self.execute(
                adapter, req, model, current_base_url, current_api_key,
                http_post_fn=http_post_fn,
                http_stream_fn=http_stream_fn,
            )

            events = emitter.drain()
            has_recoverable = any(
                isinstance(e, ErrorEvent) and e.recoverable for e in events
            )

            if not has_recoverable:
                for e in events:
                    emitter.emit(e)
                return emitter

            # 尝试降级
            fallback = self._next_fallback(tried)
            if fallback is None:
                for e in events:
                    emitter.emit(e)
                return emitter

            logger.info(f"Provider {adapter.name} failed, falling back to {fallback}")
            current_provider = fallback
            # 降级时 base_url 和 api_key 需要从设置中重新解析
            # 这里由调用方处理，Router 只负责选择 provider

    def _next_fallback(self, tried: set[str]) -> str | None:
        """从降级链中选择下一个未尝试的 provider。"""
        for name in self._fallback_chain:
            if name not in tried:
                return name
        return None

    def _execute_stream(
        self,
        adapter: ProviderAdapter,
        url: str,
        payload: dict,
        headers: dict,
        emitter: EventEmitter,
        http_stream_fn,
        *,
        timeout_seconds: int | None = None,
    ) -> None:
        """流式执行。HTTP 错误转为 ErrorEvent。

        流式工具调用的 Start/Delta 事件在此累积，流结束时组装为 CompleteEvent。
        """
        from slicead.infrastructure.provider_events import (
            DoneEvent,
            ErrorEvent,
            ToolCallCompleteEvent,
            ToolCallDeltaEvent,
            ToolCallStartEvent,
        )

        import json as _json

        # 累积中的工具调用：index → {id, name, arguments_buf}
        pending_tool_calls: dict[int, dict] = {}

        def _parse_tool_arguments(raw: str) -> dict:
            """尝试解析工具调用参数 JSON，带修复和降级策略。"""
            if not raw:
                return {}
            # 1) 直接解析
            try:
                parsed = _json.loads(raw)
                if isinstance(parsed, dict):
                    return parsed
                # 某些 provider 返回双层编码：先 loads 得到 str，再 loads 得到 dict
                if isinstance(parsed, str):
                    inner = _json.loads(parsed)
                    if isinstance(inner, dict):
                        return inner
            except (_json.JSONDecodeError, ValueError, TypeError, StopIteration):
                pass
            # 2) 去除首尾空白后重试
            stripped = raw.strip()
            if stripped != raw:
                try:
                    parsed = _json.loads(stripped)
                    if isinstance(parsed, dict):
                        return parsed
                except (_json.JSONDecodeError, ValueError, TypeError, StopIteration):
                    pass
            # 3) 降级：保留原始字符串供调试
            logger.warning(
                "工具调用参数 JSON 解析失败，降级为 _raw。前 200 字符: %s",
                raw[:200],
            )
            return {"_raw": raw}

        def _flush_pending_tool_calls() -> None:
            """将累积的工具调用组装为 ToolCallCompleteEvent 并发射。"""
            for index in sorted(pending_tool_calls.keys()):
                tc = pending_tool_calls[index]
                args_str = "".join(tc["arguments_buf"])
                arguments = _parse_tool_arguments(args_str)
                emitter.emit(ToolCallCompleteEvent(
                    provider=adapter.name,
                    tool_call_id=tc["id"],
                    tool_name=tc["name"],
                    arguments=arguments,
                    index=index,
                ))
            pending_tool_calls.clear()

        try:
            stream_kwargs: dict = {}
            if timeout_seconds is not None:
                stream_kwargs["timeout_seconds"] = timeout_seconds
            for event_data in http_stream_fn(url, payload, headers, **stream_kwargs):
                if not event_data or event_data.strip() == adapter.get_stream_terminator():
                    break
                event = adapter.parse_stream_event(event_data)
                if event is None:
                    continue

                # 累积工具调用增量
                if isinstance(event, ToolCallStartEvent):
                    _flush_pending_tool_calls()  # 先 flush 之前的
                    pending_tool_calls[event.index] = {
                        "id": event.tool_call_id,
                        "name": event.tool_name,
                        "arguments_buf": [],
                    }
                    continue  # 不发射 StartEvent，等 CompleteEvent

                if isinstance(event, ToolCallDeltaEvent):
                    tc = pending_tool_calls.get(event.index)
                    if tc:
                        tc["arguments_buf"].append(event.arguments_delta)
                    continue  # 不发射 DeltaEvent

                # DoneEvent 或其他事件 → 先 flush 累积的工具调用
                if pending_tool_calls:
                    _flush_pending_tool_calls()

                emitter.emit(event)

            # 流正常结束 → flush 剩余
            if pending_tool_calls:
                _flush_pending_tool_calls()

        except Exception as exc:
            error_type = self._classify_error(exc)
            detail = str(exc)
            # 如果流式请求失败，附加上下文信息方便排查
            if "HTTP" in detail or "400" in detail or "Bad Request" in detail:
                model_name = payload.get("model", "?") if isinstance(payload, dict) else "?"
                msg_list = payload.get("messages", []) if isinstance(payload, dict) else []
                msg_count = len(msg_list)
                tool_count = len(payload.get("tools", [])) if isinstance(payload, dict) else "?"
                # 估算 payload 大小（第三阶段：使用 TokenEstimator）
                try:
                    import json as _pj
                    from slicead.application.llm.token_estimator import TokenEstimator as _TE
                    payload_bytes = len(_pj.dumps(payload, ensure_ascii=False, default=str).encode("utf-8"))
                    payload_kb = round(payload_bytes / 1024, 1)
                    est_result = _TE.estimate_request_tokens(
                        messages=payload.get("messages", []),
                        tools=payload.get("tools", []),
                    )
                    est_tokens = est_result["total_tokens"]
                except Exception:
                    payload_kb = "?"
                    est_tokens = "?"
                # 上下文膨胀检测
                overflow_hint = ""
                if msg_count >= 10:
                    overflow_hint = (
                        f"\n  ⚠ 上下文已膨胀: {msg_count} 条消息 + {tool_count} 个工具, "
                        f"请求体约 {payload_kb}KB (≈{est_tokens} tokens)。"
                        f"可能是多轮工具循环中消息体不断增长导致超出 API 限制。"
                        f"建议减少工具数量、启用上下文压缩、或限制工具循环轮数。"
                    )
                detail = (
                    f"{detail}\n"
                    f"  请求上下文: provider={adapter.name}  model={model_name}  "
                    f"msgs={msg_count}  tools={tool_count}  body≈{payload_kb}KB  url={url}"
                    f"{overflow_hint}"
                )
            emitter.emit(ErrorEvent(
                provider=adapter.name,
                error_type=error_type,
                message=detail,
                recoverable=error_type in {"rate_limit", "timeout", "network_error"},
            ))

    def _execute_sync(
        self,
        adapter: ProviderAdapter,
        url: str,
        payload: dict,
        headers: dict,
        emitter: EventEmitter,
        http_post_fn,
        *,
        timeout_seconds: int | None = None,
        max_attempts: int | None = None,
    ) -> None:
        """非流式执行。"""
        post_kwargs: dict = {}
        if timeout_seconds is not None:
            post_kwargs["timeout_seconds"] = timeout_seconds
        if max_attempts is not None:
            post_kwargs["max_attempts"] = max_attempts
        data = http_post_fn(url, payload, headers, **post_kwargs)
        for event in adapter.parse_response(data):
            emitter.emit(event)

    def _classify_error(self, exc: Exception) -> str:
        """将异常分类为错误类型。"""
        detail = str(exc).lower()
        if "401" in detail or "unauthorized" in detail or "api key" in detail:
            return "auth_error"
        if "403" in detail or "forbidden" in detail:
            return "auth_error"
        if "400" in detail or "bad request" in detail:
            return "bad_request"
        if "404" in detail or "not found" in detail:
            return "not_found"
        if "429" in detail or "rate" in detail:
            return "rate_limit"
        if "timeout" in detail or "timed out" in detail:
            return "timeout"
        if "ssl" in detail or "connection" in detail or "network" in detail:
            return "network_error"
        return "api_error"
