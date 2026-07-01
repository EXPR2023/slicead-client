"""
全链路时延 + UI 流畅度监测。

用法:
    # 在 LlmExplainDialog 构造时初始化
    from slicead.application.monitoring.latency_tracker import LatencyTracker
    self._latency = LatencyTracker.instance()

    # 在关键路径记录事件
    self._latency.event("ui.send_clicked")
    self._latency.event("ui.bubble_created")
    self._latency.event("llm.first_thinking_token")
    self._latency.event("llm.first_tool_call", tool="read_page_text")

    # 请求完成后输出报告
    self._latency.finish_request()

输出: logs/latency_trace.jsonl — 每行一个事件
      logs/latency_summary.jsonl — 每个请求一行汇总
"""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any

# ── 心跳间隔 (ms) ──
HEARTBEAT_INTERVAL_MS = 16       # ~60 fps
JANK_THRESHOLD_MS = 32           # 超过 2 帧视为卡顿
SEVERE_JANK_THRESHOLD_MS = 100   # 超过 100ms 视为严重卡顿


@dataclass
class LatencyEvent:
    """单次事件记录。"""
    ts: float                    # time.perf_counter() 时间戳
    category: str                # "ui" | "llm" | "agent" | "heartbeat"
    name: str                    # 事件名
    meta: dict[str, Any] = field(default_factory=dict)


class LatencyTracker:
    """全链路延迟追踪器 (singleton)。"""

    _instance: LatencyTracker | None = None
    _lock = threading.Lock()

    def __init__(self):
        self._events: list[LatencyEvent] = []
        self._t_start: float = 0.0
        self._request_id: str = ""
        self._active: bool = False

        # 心跳统计
        self._heartbeat_count: int = 0
        self._jank_count: int = 0
        self._severe_jank_count: int = 0
        self._max_frame_gap_ms: float = 0.0
        self._last_heartbeat_ts: float = 0.0

        # 输出路径
        self._log_dir: str = ""
        self._trace_path: str = ""
        self._summary_path: str = ""

    # ── 单例 ──

    @classmethod
    def instance(cls) -> LatencyTracker:
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    # ── 初始化 ──

    def init(self, log_dir: str | None = None) -> None:
        """初始化输出目录。"""
        if log_dir:
            self._log_dir = log_dir
        else:
            self._log_dir = os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(
                    os.path.dirname(os.path.abspath(__file__))
                ))),
                "logs",
            )
        os.makedirs(self._log_dir, exist_ok=True)
        self._trace_path = os.path.join(self._log_dir, "latency_trace.jsonl")
        self._summary_path = os.path.join(self._log_dir, "latency_summary.jsonl")

    # ── 请求生命周期 ──

    def start_request(self, request_id: str = "") -> None:
        """开始追踪一次请求。"""
        self._events.clear()
        self._t_start = time.perf_counter()
        self._request_id = request_id or f"req_{int(self._t_start * 1000)}"
        self._active = True

        # 重置心跳统计
        self._heartbeat_count = 0
        self._jank_count = 0
        self._severe_jank_count = 0
        self._max_frame_gap_ms = 0.0
        self._last_heartbeat_ts = 0.0

        self.event("tracker.request_start", request_id=self._request_id)

    def finish_request(self) -> dict[str, Any]:
        """结束追踪，写出 JSONL 并返回汇总。"""
        if not self._active:
            return {}
        self._active = False

        t_end = time.perf_counter()
        total_ms = (t_end - self._t_start) * 1000

        # 写入 trace 文件
        self._write_trace()

        # 计算汇总
        summary = self._compute_summary(total_ms)
        self._write_summary(total_ms)

        return summary

    def event(self, name: str, **meta) -> None:
        """记录一个事件。"""
        if not self._active:
            return
        category = name.split(".")[0] if "." in name else "general"
        evt = LatencyEvent(
            ts=time.perf_counter(),
            category=category,
            name=name,
            meta=dict(meta) if meta else {},
        )
        self._events.append(evt)

    # ── UI 心跳 (从主线程 QTimer 调用) ──

    def heartbeat_tick(self) -> None:
        """16ms QTimer 回调 — 检测主线程事件循环延迟。"""
        now = time.perf_counter()
        if self._last_heartbeat_ts > 0:
            gap_ms = (now - self._last_heartbeat_ts) * 1000
            self._heartbeat_count += 1
            if gap_ms > self._max_frame_gap_ms:
                self._max_frame_gap_ms = gap_ms
            if gap_ms > SEVERE_JANK_THRESHOLD_MS:
                self._severe_jank_count += 1
                self.event("heartbeat.severe_jank",
                           gap_ms=round(gap_ms, 2),
                           heartbeat_index=self._heartbeat_count)
            elif gap_ms > JANK_THRESHOLD_MS:
                self._jank_count += 1
                self.event("heartbeat.jank",
                           gap_ms=round(gap_ms, 2),
                           heartbeat_index=self._heartbeat_count)
        self._last_heartbeat_ts = now

    def heartbeat_frame_gaps(self) -> list[float]:
        """从已记录事件中提取所有心跳间隔。"""
        gaps: list[float] = []
        prev_ts: float | None = None
        for evt in self._events:
            if evt.category == "heartbeat":
                if prev_ts is not None:
                    gaps.append((evt.ts - prev_ts) * 1000)
                prev_ts = evt.ts
        return gaps

    # ── 内部 ──

    def _write_trace(self) -> None:
        """写出完整事件追踪到 JSONL。"""
        if not self._trace_path:
            return
        t0 = self._t_start
        try:
            with open(self._trace_path, "a", encoding="utf-8") as f:
                for evt in self._events:
                    elapsed_ms = (evt.ts - t0) * 1000
                    line = json.dumps({
                        "request_id": self._request_id,
                        "elapsed_ms": round(elapsed_ms, 3),
                        "category": evt.category,
                        "event": evt.name,
                        "meta": evt.meta,
                    }, ensure_ascii=False)
                    f.write(line + "\n")
        except Exception:
            pass

    def _write_summary(self, total_ms: float) -> None:
        """写出请求汇总到 JSONL。"""
        if not self._summary_path:
            return
        summary = self._compute_summary(total_ms)
        try:
            with open(self._summary_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(summary, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _compute_summary(self, total_ms: float) -> dict[str, Any]:
        """计算汇总指标。"""
        events = self._events
        t0 = self._t_start

        def _find(name: str) -> float | None:
            for e in events:
                if e.name == name:
                    return (e.ts - t0) * 1000
            return None

        def _find_first_after(name: str, after_ms: float) -> float | None:
            for e in events:
                if e.name == name and (e.ts - t0) * 1000 > after_ms:
                    return (e.ts - t0) * 1000
            return None

        # ── 阶段耗时 ──
        t_llm_req_sent = _find("llm.request_sent") or 0
        t_first_thinking = _find("llm.first_thinking_token")
        t_first_tool_call = _find("llm.first_tool_call")
        t_first_text = _find("llm.first_text_token")
        t_last_tool_done = _find("agent.last_tool_done")
        t_request_done = _find("ui.request_finished") or total_ms

        # 工具调用
        tool_starts = [e for e in events if e.name == "agent.tool_started"]
        tool_dones = [e for e in events if e.name == "agent.tool_done"]
        tool_durations: list[dict] = []
        for ts in tool_starts:
            tool_name = ts.meta.get("tool", "?")
            t_start_ms = (ts.ts - t0) * 1000
            # 找对应的 done 事件
            t_done_ms = None
            for td in tool_dones:
                if td.meta.get("tool") == tool_name and (td.ts - t0) * 1000 > t_start_ms:
                    t_done_ms = (td.ts - t0) * 1000
                    break
            if t_done_ms is not None:
                tool_durations.append({
                    "tool": tool_name,
                    "start_ms": round(t_start_ms, 1),
                    "done_ms": round(t_done_ms, 1),
                    "duration_ms": round(t_done_ms - t_start_ms, 1),
                })

        # ── UI 渲染延迟 ──
        ui_events = [e for e in events if e.category == "ui"]
        ui_render_lags: list[dict] = []
        for i in range(1, len(ui_events)):
            prev = ui_events[i - 1]
            curr = ui_events[i]
            if curr.name == "ui.bubble_updated" and prev.name == "ui.event_queued":
                lag_ms = (curr.ts - prev.ts) * 1000
                ui_render_lags.append({
                    "from": prev.meta.get("source", ""),
                    "lag_ms": round(lag_ms, 1),
                })

        # ── 心跳 / 流畅度 ──
        heartbeat_gaps = self.heartbeat_frame_gaps()
        jank_gaps = [g for g in heartbeat_gaps if g > JANK_THRESHOLD_MS]
        severe_gaps = [g for g in heartbeat_gaps if g > SEVERE_JANK_THRESHOLD_MS]

        frame_drop_pct = (
            round(len(jank_gaps) / max(len(heartbeat_gaps), 1) * 100, 1)
            if heartbeat_gaps else 0
        )

        return {
            "request_id": self._request_id,
            "total_ms": round(total_ms, 1),

            # 阶段耗时
            "phases": {
                "send_to_llm_request_ms": round(t_llm_req_sent, 1),
                "thinking_phase_ms": (
                    round((t_first_thinking or 0) - t_llm_req_sent, 1)
                    if t_first_thinking else None
                ),
                "first_thinking_at_ms": round(t_first_thinking, 1) if t_first_thinking else None,
                "first_tool_call_at_ms": round(t_first_tool_call, 1) if t_first_tool_call else None,
                "first_text_at_ms": round(t_first_text, 1) if t_first_text else None,
                "last_tool_done_at_ms": round(t_last_tool_done, 1) if t_last_tool_done else None,
                "total_request_ms": round(t_request_done, 1),
            },

            # 工具耗时
            "tools": tool_durations,
            "tool_count": len(tool_durations),

            # UI 渲染延迟
            "ui_render_lags": ui_render_lags[:20],

            # 流畅度
            "smoothness": {
                "heartbeat_ticks": len(heartbeat_gaps),
                "avg_frame_ms": round(sum(heartbeat_gaps) / max(len(heartbeat_gaps), 1), 2) if heartbeat_gaps else 0,
                "max_frame_ms": round(self._max_frame_gap_ms, 2),
                "jank_count": len(jank_gaps),            # >32ms
                "severe_jank_count": len(severe_gaps),   # >100ms
                "frame_drop_pct": frame_drop_pct,
                "top_janks_ms": sorted(jank_gaps, reverse=True)[:10],
            },
        }


# ── 全局快捷函数 ──

def tracker() -> LatencyTracker:
    """获取全局 LatencyTracker 实例。"""
    return LatencyTracker.instance()


def track_event(name: str, **meta) -> None:
    """便捷记录事件。"""
    tracker().event(name, **meta)


def heartbeat() -> None:
    """主线程心跳（由 QTimer 调用）。"""
    tracker().heartbeat_tick()
