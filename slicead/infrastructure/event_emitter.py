"""事件发射器。

支持同步消费模式，作为 Provider Adapter 与 Agent Runtime 之间的桥梁。
使用队列实现真正的实时流式迭代：emit() 时事件立即可被 __iter__ 消费。
"""

from __future__ import annotations

import queue
from typing import Callable

from slicead.infrastructure.provider_events import (
    DoneEvent,
    ErrorEvent,
    EventType,
    ProviderEvent,
    TextDeltaEvent,
    ToolCallCompleteEvent,
    ThinkingDeltaEvent,
)

# 哨兵对象，表示事件流结束
_SENTINEL = object()


class EventEmitter:
    """事件发射器。队列驱动，支持监听器和实时流式迭代。"""

    # 背压上限：队列积压超过此值时 emit() 阻塞等待消费
    _MAX_QUEUE_SIZE = 512

    def __init__(self, *, max_queue_size: int | None = None) -> None:
        self._listeners: dict[EventType, list[Callable[[ProviderEvent], None]]] = {}
        self._max_queue = max_queue_size or self._MAX_QUEUE_SIZE
        self._queue: queue.Queue = queue.Queue(maxsize=self._max_queue)
        self._closed = False
        # 兼容旧代码：drain() 需要一次性取出所有已缓冲事件
        self._drain_buffer: list[ProviderEvent] = []

    # ── 监听器注册 ──

    def on(self, event_type: EventType, handler: Callable[[ProviderEvent], None]) -> None:
        """注册事件监听器。"""
        self._listeners.setdefault(event_type, []).append(handler)

    def off(self, event_type: EventType, handler: Callable[[ProviderEvent], None]) -> None:
        """移除事件监听器。"""
        handlers = self._listeners.get(event_type, [])
        if handler in handlers:
            handlers.remove(handler)

    # ── 发射 ──

    def emit(self, event: ProviderEvent) -> None:
        """发射事件。通知监听器，放入队列供实时消费。

        队列满时阻塞等待消费（背压），超时 5 分钟后丢弃事件防止死锁。
        """
        for handler in self._listeners.get(event.type, []):
            try:
                handler(event)
            except Exception:
                pass  # 监听器异常不阻塞事件流
        try:
            self._queue.put(event, timeout=300)
        except queue.Full:
            # 极端情况：消费者 5 分钟未消费，丢弃最旧事件腾出空间
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(event)
            except queue.Full:
                pass  # 二次失败则丢弃该事件
        self._drain_buffer.append(event)

    def close(self) -> None:
        """关闭发射器。放入哨兵通知迭代结束。"""
        self._closed = True
        self._queue.put(_SENTINEL)

    @property
    def is_closed(self) -> bool:
        return self._closed

    # ── 消费 ──

    def drain(self) -> list[ProviderEvent]:
        """取出并清空缓冲区（兼容旧代码）。"""
        events = list(self._drain_buffer)
        self._drain_buffer.clear()
        return events

    def __iter__(self):
        """实时迭代：阻塞等待 emit() 放入的事件，直到 close()。

        5 分钟超时防止 SSE 后台线程死亡后主线程永久阻塞。
        """
        while True:
            try:
                item = self._queue.get(timeout=300)
            except queue.Empty:
                break
            if item is _SENTINEL:
                break
            yield item

    def __bool__(self) -> bool:
        return not self._queue.empty() or not self._closed

    # ── 便捷收集 ──

    def collect_text(self) -> str:
        """收集所有 TextDeltaEvent 拼接为完整文本。"""
        return "".join(
            e.text for e in self._drain_buffer
            if isinstance(e, TextDeltaEvent)
        )

    def collect_thinking_text(self) -> str:
        """收集所有 ThinkingDeltaEvent 拼接为完整思考文本。"""
        return "".join(
            e.text for e in self._drain_buffer
            if isinstance(e, ThinkingDeltaEvent)
        )

    def collect_tool_calls(self) -> list[dict]:
        """收集所有 ToolCallCompleteEvent。"""
        return [
            {
                "id": e.tool_call_id,
                "name": e.tool_name,
                "arguments": e.arguments,
            }
            for e in self._drain_buffer
            if isinstance(e, ToolCallCompleteEvent)
        ]

    def has_error(self) -> bool:
        """缓冲区中是否有 ErrorEvent。"""
        return any(isinstance(e, ErrorEvent) for e in self._drain_buffer)

    def has_recoverable_error(self) -> bool:
        """缓冲区中是否有可恢复的 ErrorEvent。"""
        return any(
            isinstance(e, ErrorEvent) and e.recoverable
            for e in self._drain_buffer
        )

    def get_error(self) -> ErrorEvent | None:
        """获取第一个 ErrorEvent。"""
        for e in self._drain_buffer:
            if isinstance(e, ErrorEvent):
                return e
        return None

    def is_done(self) -> bool:
        """缓冲区中是否有 DoneEvent。"""
        return any(isinstance(e, DoneEvent) for e in self._drain_buffer)
