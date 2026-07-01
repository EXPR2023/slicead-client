"""Unified Event Model — LLM 交互事件类型定义。

覆盖 LLM 交互全生命周期：请求 → 流式响应 → 终止。
是 async generator 的 yield 单位，是 StreamingToolExecutor 的输入，是 UI 层流式渲染的数据源。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class EventType(str, Enum):
    """LLM 交互事件类型。"""
    # ── 请求阶段 ──
    REQUEST_STARTED = "request_started"
    # ── 流式响应阶段 ──
    TEXT_DELTA = "text_delta"
    THINKING_DELTA = "thinking_delta"
    TOOL_CALL_START = "tool_call_start"
    TOOL_CALL_DELTA = "tool_call_delta"
    TOOL_CALL_COMPLETE = "tool_call_complete"
    # ── 终止阶段 ──
    USAGE = "usage"
    DONE = "done"
    ERROR = "error"
    # ── 工具执行阶段（Runtime 发射，非 Adapter）──
    TOOL_RESULT = "tool_result"
    TOOL_PROGRESS = "tool_progress"     # 05.5: 工具执行进度
    # ── 子代理阶段（AgentManager 发射）──
    AGENT_SPAWN = "agent_spawn"
    AGENT_COMPLETE = "agent_complete"
    AGENT_PROGRESS = "agent_progress"


@dataclass(frozen=True)
class ProviderEvent:
    """事件基类。所有事件不可变。"""
    type: EventType
    provider: str = ""
    raw: dict = field(default_factory=dict)


@dataclass(frozen=True)
class RequestStartedEvent(ProviderEvent):
    """请求已发出。"""
    type: EventType = field(default=EventType.REQUEST_STARTED, init=False)
    request_id: str = ""
    model: str = ""


@dataclass(frozen=True)
class TextDeltaEvent(ProviderEvent):
    """文本增量。"""
    type: EventType = field(default=EventType.TEXT_DELTA, init=False)
    text: str = ""


@dataclass(frozen=True)
class ThinkingDeltaEvent(ProviderEvent):
    """思考增量（Extended Thinking / reasoning_content）。"""
    type: EventType = field(default=EventType.THINKING_DELTA, init=False)
    text: str = ""


@dataclass(frozen=True)
class ToolCallStartEvent(ProviderEvent):
    """工具调用开始。name 和 id 已确定，arguments 尚未完整。"""
    type: EventType = field(default=EventType.TOOL_CALL_START, init=False)
    tool_call_id: str = ""
    tool_name: str = ""
    index: int = 0


@dataclass(frozen=True)
class ToolCallDeltaEvent(ProviderEvent):
    """工具参数增量 JSON 片段。"""
    type: EventType = field(default=EventType.TOOL_CALL_DELTA, init=False)
    tool_call_id: str = ""
    arguments_delta: str = ""
    index: int = 0


@dataclass(frozen=True)
class ToolCallCompleteEvent(ProviderEvent):
    """工具调用 JSON 完整。可立即提交给 StreamingToolExecutor 执行。"""
    type: EventType = field(default=EventType.TOOL_CALL_COMPLETE, init=False)
    tool_call_id: str = ""
    tool_name: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)
    index: int = 0


@dataclass(frozen=True)
class UsageEvent(ProviderEvent):
    """token 用量统计。"""
    type: EventType = field(default=EventType.USAGE, init=False)
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0


@dataclass(frozen=True)
class DoneEvent(ProviderEvent):
    """正常结束。"""
    type: EventType = field(default=EventType.DONE, init=False)
    finish_reason: str = ""


@dataclass(frozen=True)
class ErrorEvent(ProviderEvent):
    """错误。"""
    type: EventType = field(default=EventType.ERROR, init=False)
    error_type: str = ""        # "api_error" / "rate_limit" / "timeout" / "auth_error" / "network_error"
    message: str = ""
    recoverable: bool = False


@dataclass(frozen=True)
class ToolResultEvent(ProviderEvent):
    """工具执行结果（Runtime 发射，非 Adapter）。"""
    type: EventType = field(default=EventType.TOOL_RESULT, init=False)
    tool_call_id: str = ""
    tool_name: str = ""
    observation: str = ""
    is_error: bool = False
    result_ref: str = ""


@dataclass(frozen=True)
class ToolProgressEvent(ProviderEvent):
    """05.5: 工具执行进度。每个工具独立发射。"""
    type: EventType = field(default=EventType.TOOL_PROGRESS, init=False)
    tool_call_id: str = ""
    tool_name: str = ""
    status: str = ""            # "started" / "executing" / "completed" / "failed" / "skipped"
    message: str = ""           # 人类可读的进度描述
    elapsed_ms: int = 0         # 已耗时
    args_preview: str = ""      # 参数预览（截断）


@dataclass(frozen=True)
class AgentSpawnEvent(ProviderEvent):
    """11: 子代理创建事件。AgentManager.spawn() 时发射。"""
    type: EventType = field(default=EventType.AGENT_SPAWN, init=False)
    agent_id: str = ""
    description: str = ""
    subagent_type: str = ""     # "general-purpose" / "book-analyzer" / "exam-prep" / "fork" / "fresh"


@dataclass(frozen=True)
class AgentCompleteEvent(ProviderEvent):
    """11: 子代理完成事件。子代理 LLM 循环结束时发射。"""
    type: EventType = field(default=EventType.AGENT_COMPLETE, init=False)
    agent_id: str = ""
    description: str = ""
    status: str = ""            # "completed" / "failed" / "killed"
    result_preview: str = ""    # 结果前 200 字符
    elapsed_seconds: float = 0.0
    tool_calls_used: int = 0


@dataclass(frozen=True)
class AgentProgressEvent(ProviderEvent):
    """11: 子代理进度事件。LLM 循环每轮 / 工具调用时发射。"""
    type: EventType = field(default=EventType.AGENT_PROGRESS, init=False)
    agent_id: str = ""
    description: str = ""
    round: int = 0
    message: str = ""
