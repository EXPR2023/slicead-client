import os
import time
from typing import Any

from slicead.application.monitoring.latency_tracker import track_event
from slicead.domain.models import normalize_tool_capability_mode
from slicead.application.knowledge.reference_service import ReferenceService
from slicead.domain.models import TerminalResult
from slicead.infrastructure.epub_service import EpubService
from slicead.infrastructure.pdf_service import PdfService


class ConversationOrchestrator:
    def __init__(self, service):
        self.service = service

    def _emit_progress(self, message: str, progress_callback, trace: dict[str, Any] | None, trace_callback=None):
        text = str(message or "")
        service = self.service
        service._log_monitor_event(
            "thinking_progress",
            {
                "request_id": str(trace.get("request_id", "")) if isinstance(trace, dict) else "",
                "state": str(trace.get("state", "")) if isinstance(trace, dict) else "",
                "message": service._format_monitor_preview(text, max_chars=500),
            },
        )
        service._emit_trace_event(
            trace=trace,
            trace_callback=trace_callback,
            event_type="thinking_summary",
            title="思考进度",
            status=str(trace.get("state", "")) if isinstance(trace, dict) else "",
            detail=text,
        )
        if callable(progress_callback):
            progress_callback(text)

    def _run_optional_postprocess(self, label: str, callback, trace: dict[str, Any] | None):
        if not callable(callback):
            return
        try:
            callback()
        except Exception as exc:
            if isinstance(trace, dict):
                errors = trace.get("postprocess_errors")
                if not isinstance(errors, list):
                    errors = []
                    trace["postprocess_errors"] = errors
                errors.append({"step": str(label or "postprocess"), "error": str(exc)})

    def _maybe_trigger_auto_compact_summary(
        self,
        service,
        messages: list[dict],
        context_snapshot: dict[str, Any],
        filepath: str | None,
    ) -> None:
        """第四阶段：如果 auto-compact 被触发，异步执行 LLM 会话摘要。

        检查 context_snapshot 中的 _needs_async_session_summary 标记，
        如果为 True，在后台执行 _build_session_summary_memory()。
        """
        payload = context_snapshot if isinstance(context_snapshot, dict) else {}
        if not payload.get("_needs_async_session_summary", False):
            return

        summary_fn = getattr(service, "async_summarize_session_messages", None)
        if not callable(summary_fn):
            return

        try:
            # 同步执行摘要（post-process 阶段，不影响用户响应）
            updated_memory = summary_fn(
                messages,
                context_payload=payload,
            )
            if updated_memory is not None:
                payload["session_memory"] = updated_memory
                payload["_needs_async_session_summary"] = False
                try:
                    service._log_monitor_event(
                        "autocompact_summary_done",
                        {
                            "filepath": str(filepath or ""),
                            "summary_chars": int(
                                updated_memory.get("summary_chars", 0)
                                if isinstance(updated_memory, dict)
                                else 0
                            ),
                        },
                    )
                except Exception:
                    pass
        except Exception as exc:
            try:
                service._log_monitor_event(
                    "autocompact_summary_failed",
                    {
                        "filepath": str(filepath or ""),
                        "error": str(exc or "")[:500],
                    },
                )
            except Exception:
                pass

    def _run_result_postprocess(
        self,
        filepath: str | None,
        messages,
        finalized_result: tuple[str, list[str], list[dict[str, Any]]],
        context_snapshot: dict[str, Any],
        trace: dict[str, Any] | None,
        terminal_result: TerminalResult | None = None,
    ):
        service = self.service
        explanation = finalized_result[0]
        followups = finalized_result[1]

        # 04.1: 将 TerminalResult 元数据写入 trace
        if terminal_result is not None and isinstance(trace, dict):
            trace["terminal_reason"] = terminal_result.reason
            trace["terminal_ok"] = terminal_result.ok
            if terminal_result.tool_calls_used:
                trace["tool_calls"] = terminal_result.tool_calls_used
            if terminal_result.input_tokens:
                trace["input_tokens"] = terminal_result.input_tokens
            if terminal_result.output_tokens:
                trace["output_tokens"] = terminal_result.output_tokens
            if terminal_result.total_ms:
                trace["tool_loop_ms"] = terminal_result.total_ms
            if terminal_result.error_message:
                trace["terminal_error"] = terminal_result.error_message[:500]
        self._run_optional_postprocess(
            "global_skills",
            lambda: service._maybe_update_global_skills(messages, explanation),
            trace,
        )
        self._run_optional_postprocess(
            "book_skills",
            lambda: service._maybe_update_book_skills(filepath, messages, explanation),
            trace,
        )
        self._run_optional_postprocess(
            "question_candidates",
            lambda: service._maybe_update_question_candidates(
                filepath,
                messages,
                explanation,
                followups,
                context_snapshot,
            ),
            trace,
        )
        # 08.3: 会话结束后提取记忆
        self._run_optional_postprocess(
            "memory_extraction",
            lambda: service.extract_memory_from_conversation(messages, explanation, filepath),
            trace,
        )
        # 第四阶段：异步等待会话摘要（如果 auto-compact 触发了）
        self._run_optional_postprocess(
            "auto_compact_summary",
            lambda: self._maybe_trigger_auto_compact_summary(service, messages, context_snapshot, filepath),
            trace,
        )

    def orchestrate(self, messages, filepath: str | None = None, progress_callback=None, continuation_callback=None, context_payload: dict[str, Any] | None = None, trace_callback=None, streaming_callback=None, streaming_done_callback=None):
        import time as _time
        _t_orch_start = _time.perf_counter()
        _orch_timing: dict[str, float] = {}

        service = self.service
        messages = service._clone_messages(messages)

        # 04.1: 会话生命周期 — 激活或创建会话
        session_manager = getattr(service, 'session_manager', None)
        _active_session_id = None
        if session_manager and filepath:
            try:
                book_key = f"path:{os.path.normpath(filepath)}"
                existing = session_manager.find_session_by_book(book_key)
                if existing:
                    session_manager.activate_session(existing.session_id)
                    _active_session_id = existing.session_id
                else:
                    session = session_manager.create_session(filepath, book_key)
                    session_manager.activate_session(session.session_id)
                    _active_session_id = session.session_id
            except Exception:
                pass  # 会话管理失败不阻塞对话

        pdf_status = "none"
        pdf_page_count = 0
        document_format = "pdf"
        reference_service = ReferenceService(service.repository)
        pdf_service: PdfService | None = None
        epub_service: EpubService | None = None
        context_snapshot = dict(context_payload) if isinstance(context_payload, dict) else {}
        if _active_session_id:
            context_snapshot["_session_id"] = _active_session_id
        if filepath and not str(context_snapshot.get("filepath", "") or "").strip():
            context_snapshot["filepath"] = str(filepath)
        if filepath:
            try:
                book = service.repository.get_book(filepath)
            except Exception:
                book = None
            document_format = str(getattr(book, "document_format", "") or context_snapshot.get("document_format", "") or "").strip().lower()
            if not document_format:
                document_format = "epub" if str(filepath).lower().endswith(".epub") else "pdf"
            context_snapshot["document_format"] = document_format
        _t = _time.perf_counter()
        context_snapshot = service.prepare_conversation_context(messages, context_snapshot)
        _orch_timing["prepare_context"] = (_time.perf_counter() - _t) * 1000
        track_event("orch.prepare_context", ms=round(_orch_timing["prepare_context"], 2))

        if filepath and document_format == "epub":
            epub_service = EpubService()
            pdf_status = "epub"
            pdf_page_count = 0
        elif filepath:
            pdf_service = PdfService()
            _t = _time.perf_counter()
            pdf_status = pdf_service.scan_structure_status(filepath)
            _orch_timing["pdf_scan"] = (_time.perf_counter() - _t) * 1000
            try:
                pdf_page_count = int(pdf_service.get_page_count(filepath) or 0)
            except Exception:
                pdf_page_count = 0

        _t = _time.perf_counter()
        tool_system, tools, parallel_safe_tools = service.prompt_builder.build_tooling(
            messages,
            has_file=bool(filepath),
            context_payload=context_snapshot,
        )
        _orch_timing["build_tooling"] = (_time.perf_counter() - _t) * 1000
        track_event("orch.build_tooling", ms=round(_orch_timing["build_tooling"], 2), tool_count=len(tools))
        policy = service._get_orchestration_policy()
        # UI 层的 planner 模式覆盖设置中的默认值（仅 fast/deep）
        ui_planner_mode = str(context_snapshot.get("_planner_mode", "") or "").strip().lower()
        if ui_planner_mode in {"fast", "deep"}:
            policy["mode"] = ui_planner_mode
        trace = service._create_request_trace(messages, filepath, policy)
        context_monitor_payload = service._context_monitor_payload(
            context_snapshot,
            messages,
            tool_system=tool_system,
            tools=tools,
        )
        model_monitor_payload = service._resolve_chat_model_monitor_payload({"context_payload": context_snapshot})
        trace["context"] = dict(context_monitor_payload)
        trace["model"] = dict(model_monitor_payload)
        preselected_skills = context_snapshot.get("_selected_skills_trace")
        preselected_diagnostics = context_snapshot.get("_skill_diagnostics")
        if isinstance(preselected_skills, list):
            trace["selected_skills"] = [dict(item) for item in preselected_skills if isinstance(item, dict)]
        if isinstance(preselected_diagnostics, list):
            trace["skill_diagnostics"] = [
                dict(item) for item in preselected_diagnostics if isinstance(item, dict)
            ][:20]
        emit_progress = lambda msg: self._emit_progress(msg, progress_callback, trace, trace_callback=trace_callback)

        service._log_monitor_event(
            "request_started",
            {
                "request_id": str(trace.get("request_id", "")),
                "filepath": str(filepath or ""),
                "message_count": int(trace.get("message_count", 0) or 0),
                "latest_user_preview": str(trace.get("latest_user_preview", "") or ""),
                "planner_enabled": bool(trace.get("planner_enabled", False)),
                "monitor_log_path": str(service.get_monitor_log_path() or ""),
                "model": model_monitor_payload,
                "context": context_monitor_payload,
            },
        )
        service._log_monitor_event(
            "context_prepared",
            {
                "request_id": str(trace.get("request_id", "")),
                "context": context_monitor_payload,
                "model": model_monitor_payload,
                "tooling": {
                    "tool_count": len(tools) if isinstance(tools, list) else 0,
                    "tool_names": sorted(str(name) for name in tool_system.keys())[:120] if isinstance(tool_system, dict) else [],
                    "parallel_safe_tools": sorted(str(name) for name in parallel_safe_tools)[:120],
                },
            },
        )
        service._emit_trace_event(
            trace=trace,
            trace_callback=trace_callback,
            event_type="request_started",
            title="开始处理问题",
            status="running",
            detail=str(trace.get("latest_user_preview", "") or ""),
        )
        selected_trace = trace.get("selected_skills", [])
        diagnostics = trace.get("skill_diagnostics", [])
        skill_recording = context_snapshot.get("_skill_recording_trace")
        if (
            (isinstance(selected_trace, list) and selected_trace)
            or (isinstance(diagnostics, list) and diagnostics)
        ):
            service._log_monitor_event(
                "skills_selected",
                service._skill_trace_monitor_payload(
                    selected_trace if isinstance(selected_trace, list) else [],
                    diagnostics if isinstance(diagnostics, list) else [],
                    request_id=str(trace.get("request_id", "")),
                    recording=skill_recording if isinstance(skill_recording, dict) else {},
                ),
            )

        initial_toc_draft_rows = None
        raw_toc_draft_rows = context_snapshot.get("toc_draft_rows")
        if not isinstance(raw_toc_draft_rows, list):
            raw_toc_draft_rows = context_snapshot.get("toc_preview_candidates")
        if isinstance(raw_toc_draft_rows, list):
            normalize_toc_rows = getattr(service, "_normalize_toc_rows", None)
            try:
                initial_toc_draft_rows = normalize_toc_rows(raw_toc_draft_rows) if callable(normalize_toc_rows) else None
            except Exception:
                initial_toc_draft_rows = None
            if not initial_toc_draft_rows:
                initial_toc_draft_rows = None

        try:
            from slicead.application.agent.tool_use_context import ToolUseContext
        except ImportError:
            service._emit_trace_event(
                trace=trace,
                trace_callback=trace_callback,
                event_type="error",
                payload={"message": "Agent 模块不可用，无法创建工具执行上下文"},
            )
            return TerminalResult.aborted("agent_unavailable", "Agent 模块未安装")
        execution_context = ToolUseContext(
            filepath=filepath,
            pdf_service=pdf_service,
            epub_service=epub_service,
            reference_service=reference_service,
            document_format=document_format,
            pdf_status=pdf_status,
            pdf_page_count=pdf_page_count,
            context_payload=context_snapshot,
            toc_draft_rows=initial_toc_draft_rows,
            tool_system=tool_system,
            parallel_safe_tools=parallel_safe_tools,
            pending_actions=[],
            orchestration_policy=policy,
            request_trace=trace,
            trace_callback=trace_callback,
        )
        # 8.2: 传递 streaming_callback 供 AgentManager 事件发射使用
        if callable(streaming_callback):
            execution_context._raw["_streaming_callback"] = streaming_callback
        store_stats = service._bind_tool_result_store(execution_context)
        if isinstance(store_stats, dict):
            trace["tool_result_store"] = {
                "store_key": str(execution_context._tool_result_store_key or ""),
                "result_count": int(store_stats.get("result_count", 0) or 0),
                "total_stored_chars": int(store_stats.get("total_stored_chars", 0) or 0),
            }

        service._set_active_request_trace(trace)
        try:
            fast_result = service._try_fastpath_exam_intent_tool(
                messages,
                execution_context,
                progress_callback=emit_progress,
            )
            if fast_result is not None:
                trace["route"] = "fast_path"
                trace["state"] = "Done"
                service._emit_trace_event(
                    execution_context,
                    event_type="state_changed",
                    title="命中快速路径",
                    status="done",
                    detail="无需进入完整工具循环，已直接生成可执行结果。",
                )
                service._log_monitor_event(
                    "route_selected",
                    {
                        "request_id": str(trace.get("request_id", "")),
                        "route": "fast_path",
                    },
                )
                return service.finalize_conversation_result(messages, fast_result, context_snapshot)

            restricted_notice = service.tool_runtime._build_restricted_tool_notice(execution_context)
            if restricted_notice and isinstance(messages, list):
                messages.append({"role": "system", "content": restricted_notice})
                execution_context["_restricted_tool_notice_added"] = True

            # 06.2: 权限模式通知（首次初始化或模式变更时注入）
            if isinstance(context_snapshot, dict):
                _mode_change = context_snapshot.pop("_capability_mode_just_changed", None)
                if isinstance(_mode_change, dict) and isinstance(messages, list):
                    _mode_labels = {"readonly": "只读权限", "manual": "人工审批", "full": "完整权限"}
                    _old = str(_mode_change.get("old", "") or "").strip()
                    _new_label = _mode_labels.get(_mode_change.get("new", ""), _mode_change.get("new", ""))
                    if _old:
                        _old_label = _mode_labels.get(_old, _old)
                        _notice = f"[权限模式变更] 用户已将工具权限从「{_old_label}」切换为「{_new_label}」。当前可用工具已更新，请根据新模式调整操作策略。"
                    else:
                        _notice = f"[当前权限模式] 工具权限为「{_new_label}」。请在回复中简要告知用户当前权限范围。"
                    messages.append({"role": "system", "content": _notice})

            # 权限模式约束：仅专家模式（deep）可走 planner
            _policy_mode = str(policy.get("mode", "fast") or "fast").strip().lower()
            use_planner = _policy_mode == "deep" and service._should_use_planner(messages, tools, execution_context)
            trace["planner_enabled"] = bool(use_planner)

            if use_planner and tools:
                try:
                    planned_result = service._request_explanation_with_planner(
                        messages,
                        tools,
                        execution_context,
                        progress_callback=emit_progress,
                        continuation_callback=continuation_callback,
                        streaming_callback=streaming_callback,
                        streaming_done_callback=streaming_done_callback,
                    )
                except Exception as exc:
                    detail = str(exc or "").strip()
                    trace["state"] = "PlannerFailed"
                    trace["planner_error"] = detail[:800]
                    trace["planner_terminal_reason"] = "planner_request_failed"
                    service._emit_trace_event(
                        execution_context,
                        event_type="state_changed",
                        title="规划失败",
                        status="failed",
                        detail=detail or "planner request failed",
                    )
                    service._log_monitor_event(
                        "planner_request_failed",
                        {
                            "request_id": str(trace.get("request_id", "")),
                            "error": detail[:800],
                        },
                    )
                    message = "Planner request failed. Tool-loop fallback is disabled."
                    if detail:
                        message = f"{message}\n\n{detail}"
                    planned_result = (message, [], [])
                if planned_result is None:
                    planned_result = ("Planner returned no result. Tool-loop fallback is disabled.", [], [])
                    trace["state"] = "PlannerNoResult"
                    trace["planner_terminal_reason"] = "planner_returned_none"
                trace["route"] = "planner"
                trace["planner_used"] = True
                service._log_monitor_event(
                    "route_selected",
                    {
                        "request_id": str(trace.get("request_id", "")),
                        "route": "planner",
                    },
                )
                finalized_result = service.finalize_conversation_result(messages, planned_result, context_snapshot)
                _terminal = planned_result if isinstance(planned_result, TerminalResult) else None
                self._run_result_postprocess(filepath, messages, finalized_result, context_snapshot, trace, terminal_result=_terminal)
                return finalized_result

            trace["route"] = "tool_loop"
            _orch_timing["total"] = (_time.perf_counter() - _t_orch_start) * 1000
            service._log_monitor_event("orchestrate_timing", dict(_orch_timing))
            service._emit_trace_event(
                execution_context,
                event_type="state_changed",
                title="进入工具循环",
                status="running",
                detail="根据模型请求逐步执行工具，并基于结果生成回答。",
            )
            track_event("orch.enter_tool_loop",
                        ms=round((_time.perf_counter() - _t_orch_start) * 1000, 2))
            result = service.tool_runtime.request_with_tool_loop_via_events(
                messages,
                tools,
                execution_context,
                progress_callback=emit_progress,
                streaming_callback=streaming_callback,
                streaming_done_callback=streaming_done_callback,
                continuation_callback=continuation_callback,
            )
            service._log_monitor_event(
                "route_selected",
                {
                    "request_id": str(trace.get("request_id", "")),
                    "route": "tool_loop",
                },
            )
            finalized_result = service.finalize_conversation_result(messages, result, context_snapshot)
            _terminal = result if isinstance(result, TerminalResult) else None
            self._run_result_postprocess(filepath, messages, finalized_result, context_snapshot, trace, terminal_result=_terminal)
            return finalized_result
        finally:
            # 04.1: 会话生命周期 — 更新消息计数、挂起会话
            if session_manager and _active_session_id:
                try:
                    session_manager.update_message_count(_active_session_id, len(messages))
                    session_manager.suspend_session(_active_session_id)
                except Exception:
                    pass

            # 04.3: JSONL 会话持久化 — 将本次对话写入 JSONL 文件
            jsonl_writer = getattr(service, '_jsonl_writer', None)
            if jsonl_writer and _active_session_id:
                try:
                    _session_id_short = _active_session_id[:8]
                    for msg in messages:
                        if not isinstance(msg, dict):
                            continue
                        role = str(msg.get("role", "") or "").strip()
                        if role in ("user", "assistant", "system"):
                            content = str(msg.get("content", "") or "").strip()
                            if content:
                                jsonl_writer.append_line(_session_id_short, {
                                    "role": role,
                                    "content": content[:4000],
                                    "session_id": _active_session_id,
                                    "filepath": str(filepath or ""),
                                })
                except Exception:
                    pass  # JSONL 写入失败不阻塞主流程

            trace["total_ms"] = int((time.perf_counter() - float(trace.get("started_at", time.perf_counter()))) * 1000)
            trace["finished_at"] = time.time()
            tool_store_payload = service._tool_result_store_monitor_payload(execution_context)
            if isinstance(tool_store_payload, dict) and tool_store_payload:
                trace["tool_result_store"] = dict(tool_store_payload)
            service._last_request_trace = dict(trace)
            service._log_monitor_event(
                "request_finished",
                {
                    "request_id": str(trace.get("request_id", "")),
                    "state": str(trace.get("state", "")),
                    "aborted_reason": str(trace.get("aborted_reason", "")),
                    "route": str(trace.get("route", "")),
                    "tool_calls": int(trace.get("tool_calls", 0) or 0),
                    "replan_rounds": int(trace.get("replan_rounds", 0) or 0),
                    "fallback_count": int(trace.get("fallback_count", 0) or 0),
                    "total_ms": int(trace.get("total_ms", 0) or 0),
                    "model": trace.get("model", {}),
                    "last_model": str(trace.get("last_model", "") or ""),
                    "llm_model_calls": trace.get("llm_model_calls", []),
                    "context": trace.get("context", {}),
                    "context_compression": {
                        "tool_result_trim_hits": int(trace.get("tool_result_trim_hits", 0) or 0),
                        "tool_context_digest_updates": int(trace.get("tool_context_digest_updates", 0) or 0),
                        "tool_context_rolled_messages": int(trace.get("tool_context_rolled_messages", 0) or 0),
                        "tool_context_chars": int(trace.get("tool_context_chars", 0) or 0),
                        "tool_context_budget": int(trace.get("tool_context_budget", 0) or 0),
                    },
                    "tool_result_store": tool_store_payload if isinstance(tool_store_payload, dict) else {},
                },
            )
            service._emit_trace_event(
                trace=trace,
                trace_callback=trace_callback,
                event_type="request_finished",
                title="处理完成",
                status=str(trace.get("state", "unknown") or "unknown").lower(),
                detail=(
                    f"route={trace.get('route', 'unknown')}; "
                    f"tool_calls={int(trace.get('tool_calls', 0) or 0)}; "
                    f"total_ms={int(trace.get('total_ms', 0) or 0)}"
                ),
                duration_ms=int(trace.get("total_ms", 0) or 0),
            )
            if bool(policy.get("llm_trace_enabled", True)) and callable(progress_callback):
                emit_progress(
                    (
                        "LLM链路统计："
                        f"request_id={trace.get('request_id', '')}，"
                        f"state={trace.get('state', 'unknown')}，"
                        f"route={trace.get('route', 'unknown')}，"
                        f"planner_ms={int(trace.get('planner_ms', 0))}，"
                        f"tool_loop_ms={int(trace.get('tool_loop_ms', 0))}，"
                        f"summary_ms={int(trace.get('summary_ms', 0))}，"
                        f"tool_calls={int(trace.get('tool_calls', 0))}，"
                        f"replans={int(trace.get('replan_rounds', 0))}，"
                        f"fallbacks={int(trace.get('fallback_count', 0))}"
                    )
                )
            service._clear_active_request_trace()
