from dataclasses import asdict
import time
from typing import Any

from slicead.domain.models import normalize_tool_capability_mode


class PlanEngine:
    def __init__(self, service):
        self.service = service

    def request_with_planner(self, messages, tools: list[dict], execution_context: dict[str, Any], progress_callback=None, continuation_callback=None, streaming_callback=None, streaming_done_callback=None):
        service = self.service
        policy = execution_context.get("orchestration_policy")
        if not isinstance(policy, dict):
            policy = service._get_orchestration_policy()
        trace = execution_context.get("request_trace") if isinstance(execution_context.get("request_trace"), dict) else service._get_active_request_trace()

        planner_started = time.perf_counter()
        paused_budget_seconds = 0.0
        capability_mode = normalize_tool_capability_mode(policy.get("tool_capability_mode", "manual"))
        context_payload = execution_context.get("context_payload")
        if isinstance(context_payload, dict):
            capability_mode = normalize_tool_capability_mode(context_payload.get("_tool_capability_mode", capability_mode))
        capability_mode = normalize_tool_capability_mode(execution_context.get("_tool_capability_mode", capability_mode))
        budget_limited = capability_mode not in {"full", "expert"}
        max_rounds = int(policy.get("max_tool_loop_rounds", 40) or 40)
        max_tool_calls = int(policy.get("max_tool_calls_per_request", 120) or 120)
        max_total_ms = int(policy.get("max_request_duration_ms", 120000) or 120000)
        round_budget_extensions = 0
        tool_call_budget_extensions = 0
        time_budget_extensions = 0
        global_incomplete_retries = 0
        max_global_incomplete_retries = 2

        def _elapsed_ms() -> int:
            return max(0, int((time.perf_counter() - planner_started - paused_budget_seconds) * 1000))

        def _required_time_extensions(elapsed_ms: int) -> int:
            clean_elapsed = max(0, int(elapsed_ms or 0))
            clean_budget = max(1, int(max_total_ms or 1))
            return max(0, ((clean_elapsed + clean_budget - 1) // clean_budget) - 1)

        def _ask_user_to_continue(completed_rounds: int, reason: str, progress_message: str) -> bool:
            nonlocal paused_budget_seconds
            if not callable(continuation_callback):
                return False
            wait_started = time.perf_counter()
            try:
                if callable(progress_callback):
                    progress_callback(progress_message)
                try:
                    return bool(continuation_callback(completed_rounds, reason))
                except TypeError:
                    try:
                        return bool(continuation_callback(completed_rounds))
                    except Exception:
                        return False
                except Exception:
                    return False
            finally:
                paused_budget_seconds += max(0.0, time.perf_counter() - wait_started)

        def _abort(reason: str, message: str):
            if isinstance(trace, dict):
                trace["state"] = "Aborted"
                trace["aborted_reason"] = reason
                trace["planner_ms"] = _elapsed_ms()
            service._emit_trace_event(
                execution_context,
                event_type="state_changed",
                title="规划链路已停止",
                status="failed",
                detail=message,
                duration_ms=_elapsed_ms(),
            )
            request_id = str(trace.get("request_id", "")) if isinstance(trace, dict) else ""
            if request_id:
                return f"{message}\n\nrequest_id: {request_id}", [], []
            return message, [], []

        def _record_stage_failure(stage: str, exc: Exception, *, state: str, terminal_reason: str):
            detail = str(exc or "").strip()
            if isinstance(trace, dict):
                trace["state"] = state
                trace["planner_error"] = detail[:800]
                trace["planner_terminal_reason"] = terminal_reason
            service._emit_trace_event(
                execution_context,
                event_type="state_changed",
                title=stage,
                status="failed",
                detail=detail or terminal_reason,
                duration_ms=_elapsed_ms(),
            )
            log_event = getattr(service, "_log_monitor_event", None)
            if callable(log_event):
                try:
                    log_event(
                        terminal_reason,
                        {
                            "request_id": str(trace.get("request_id", "")) if isinstance(trace, dict) else "",
                            "error": detail[:800],
                        },
                    )
                except Exception:
                    pass
            return detail

        def _check_budget(completed_rounds: int, *, check_rounds: bool = True):
            nonlocal round_budget_extensions, tool_call_budget_extensions, time_budget_extensions
            if not budget_limited:
                return None
            elapsed_ms = _elapsed_ms()
            tool_calls_used = int(trace.get("tool_calls", 0) or 0) if isinstance(trace, dict) else 0
            effective_max_rounds = max_rounds * (round_budget_extensions + 1)
            effective_max_tool_calls = max_tool_calls * (tool_call_budget_extensions + 1)
            effective_max_total_ms = max_total_ms * (time_budget_extensions + 1)

            if elapsed_ms > effective_max_total_ms:
                if _ask_user_to_continue(
                    completed_rounds,
                    "max_total_ms_exceeded",
                    f"已耗时 {elapsed_ms // 1000} 秒，超过当前耗时预算，等待是否继续",
                ):
                    elapsed_after_wait = _elapsed_ms()
                    required_extensions = _required_time_extensions(elapsed_after_wait)
                    time_budget_extensions = max(time_budget_extensions + 1, required_extensions)
                    if isinstance(trace, dict):
                        trace["time_budget_extensions"] = int(time_budget_extensions)
                else:
                    return _abort("max_total_ms_exceeded", "已停止处理：超过最大耗时预算")

            if check_rounds and completed_rounds >= effective_max_rounds:
                if _ask_user_to_continue(
                    completed_rounds,
                    "max_rounds_exceeded",
                    f"已完成 {completed_rounds} 轮工具调用，达到当前轮数预算，等待是否继续",
                ):
                    round_budget_extensions += 1
                    if isinstance(trace, dict):
                        trace["round_budget_extensions"] = int(round_budget_extensions)
                else:
                    return _abort("max_rounds_exceeded", "已停止处理：超过最大轮数预算")

            if tool_calls_used >= effective_max_tool_calls:
                if _ask_user_to_continue(
                    completed_rounds,
                    "max_tool_calls_exceeded",
                    f"已执行 {tool_calls_used} 次工具调用，达到当前工具调用预算，等待是否继续",
                ):
                    tool_call_budget_extensions += 1
                    if isinstance(trace, dict):
                        trace["tool_call_budget_extensions"] = int(tool_call_budget_extensions)
                else:
                    return _abort("max_tool_calls_exceeded", "已停止处理：超过最大工具调用预算")
            return None

        if isinstance(trace, dict):
            trace["state"] = "Planning"
        service._emit_trace_event(
            execution_context,
            event_type="state_changed",
            title="规划任务",
            status="running",
            detail="正在判断是否需要拆解任务并选择工具。",
        )
        try:
            if progress_callback:
                progress_callback("正在规划任务拆解...")
            plan = service._request_execution_plan(messages, tools, execution_context, streaming_callback=streaming_callback)
        except Exception as exc:
            detail = str(exc or "").strip()
            terminal_reason = "planner_response_read_timeout" if isinstance(trace, dict) and trace.get("planner_response_read_timeout") else "planner_request_failed"
            if isinstance(trace, dict):
                trace["planner_ms"] = int((time.perf_counter() - planner_started) * 1000)
                trace["state"] = "PlannerFailed"
                trace["planner_error"] = detail[:800]
                trace["planner_terminal_reason"] = terminal_reason
            service._emit_trace_event(
                execution_context,
                event_type="state_changed",
                title="规划失败",
                status="failed",
                detail=detail or "planner request failed",
                duration_ms=int((time.perf_counter() - planner_started) * 1000),
            )
            log_event = getattr(service, "_log_monitor_event", None)
            if callable(log_event):
                try:
                    log_event(
                        terminal_reason,
                        {
                            "request_id": str(trace.get("request_id", "")) if isinstance(trace, dict) else "",
                            "error": detail[:800],
                        },
                    )
                except Exception:
                    pass
            message = "Planner request failed. Tool-loop fallback is disabled."
            if detail:
                message = f"{message}\n\n{detail}"
            return message, [], []
        if isinstance(trace, dict):
            trace["planner_ms"] = int((time.perf_counter() - planner_started) * 1000)

        if not plan or not plan.needs_tools or not plan.steps:
            terminal_reason = str(trace.get("planner_terminal_reason", "") or "") if isinstance(trace, dict) else ""
            planner_error = str(trace.get("planner_error", "") or "") if isinstance(trace, dict) else ""
            if isinstance(trace, dict):
                trace["state"] = "PlannerFailed" if terminal_reason == "planner_empty_response" else "PlannerNoExecutablePlan"
                if not terminal_reason:
                    trace["planner_terminal_reason"] = "planner_no_executable_plan"
            service._emit_trace_event(
                execution_context,
                event_type="state_changed",
                title="规划失败" if terminal_reason == "planner_empty_response" else "无需规划工具",
                status="failed" if terminal_reason == "planner_empty_response" else "skipped",
                detail=planner_error if terminal_reason == "planner_empty_response" else "规划器未返回需要执行的工具步骤。",
                duration_ms=int((time.perf_counter() - planner_started) * 1000),
            )
            if terminal_reason == "planner_empty_response":
                return (
                    "Planner returned empty response from model; no executable JSON plan was available. "
                    "Tool-loop fallback is disabled.",
                    [],
                    [],
                )
            return "Planner did not return executable tool steps. Tool-loop fallback is disabled.", [], []

        missing_required_tool = service._find_missing_required_plan_tool(
            messages,
            tools,
            execution_context,
            plan,
        )
        if missing_required_tool:
            if isinstance(trace, dict):
                trace["state"] = "PlannerIncomplete"
                trace["planner_incomplete_required_tool"] = missing_required_tool
                trace["planner_terminal_reason"] = "planner_missing_required_tool"
            service._emit_trace_event(
                execution_context,
                event_type="state_changed",
                title="Planner incomplete",
                status="failed",
                detail=f"Plan omitted required tool: {missing_required_tool}. Tool-loop fallback is disabled.",
                duration_ms=int((time.perf_counter() - planner_started) * 1000),
            )
            service._log_monitor_event(
                "planner_incomplete_required_tool",
                {
                    "request_id": str(trace.get("request_id", "")) if isinstance(trace, dict) else "",
                    "tool": missing_required_tool,
                },
            )
            return f"Planner did not include required tool `{missing_required_tool}`. Tool-loop fallback is disabled.", [], []

        service._emit_trace_event(
            execution_context,
            event_type="thinking_summary",
            title="规划完成",
            status="done",
            detail=f"已生成 {len(plan.steps)} 个执行步骤。",
            duration_ms=int((time.perf_counter() - planner_started) * 1000),
        )

        execution_records = []
        partial_failure: dict[str, Any] | None = None
        completed_steps = 0

        for step_index, step in enumerate(plan.steps, start=1):
            budget_abort = _check_budget(completed_steps)
            if budget_abort is not None:
                return budget_abort
            if progress_callback:
                progress_callback(f"正在执行步骤 {step_index}/{len(plan.steps)}：{step.title}")
            if isinstance(trace, dict):
                trace["state"] = "Executing"
            service._emit_trace_event(
                execution_context,
                event_type="state_changed",
                title=f"执行步骤 {step_index}/{len(plan.steps)}",
                status="running",
                detail=str(step.title or ""),
            )

            current_step = step
            step_records = service._execute_plan_step(
                current_step,
                execution_context,
                progress_callback=progress_callback,
            )
            execution_records.extend(step_records)
            failures = [item for item in step_records if not item.ok]
            completed_steps = step_index

            replan_round = 0
            max_local_replan_rounds = int(policy.get("max_local_replan_rounds", service.MAX_LOCAL_REPLAN_ROUNDS) or service.MAX_LOCAL_REPLAN_ROUNDS)
            while failures and replan_round < max_local_replan_rounds:
                replan_round += 1
                if isinstance(trace, dict):
                    trace["state"] = "Replanning"
                    trace["replan_rounds"] = int(trace.get("replan_rounds", 0) or 0) + 1
                service._emit_trace_event(
                    execution_context,
                    event_type="state_changed",
                    title="局部重规划",
                    status="running",
                    detail=str(current_step.title or ""),
                )
                if progress_callback:
                    progress_callback(f"步骤失败，正在局部重规划：{current_step.title}")
                try:
                    replacement_step = service._request_local_replan(
                        messages,
                        plan,
                        current_step,
                        failures,
                        execution_records,
                        tools,
                        execution_context,
                    )
                except Exception as exc:
                    _record_stage_failure(
                        "Local replan failed",
                        exc,
                        state="PlannerReplanFailed",
                        terminal_reason="planner_replan_failed",
                    )
                    break
                if replacement_step is None:
                    break
                current_step = replacement_step
                if isinstance(trace, dict):
                    trace["state"] = "Executing"
                step_records = service._execute_plan_step(
                    current_step,
                    execution_context,
                    progress_callback=progress_callback,
                )
                execution_records.extend(step_records)
                failures = [item for item in step_records if not item.ok]

            if failures:
                partial_failure = {
                    "step": asdict(current_step),
                    "failures": service._serialize_execution_records(failures),
                }
                break

        budget_abort = _check_budget(completed_steps, check_rounds=False)
        if budget_abort is not None:
            return budget_abort
        if progress_callback:
            progress_callback("正在整理最终结论...")
        if isinstance(trace, dict):
            trace["state"] = "Summarizing"
        service._emit_trace_event(
            execution_context,
            event_type="state_changed",
            title="整理最终结论",
            status="running",
            detail="基于已执行的工具结果生成回答。",
        )

        summary_started = time.perf_counter()
        try:
            raw = service._request_planned_summary(
                messages,
                plan,
                execution_records,
                execution_context,
                partial_failure=partial_failure,
                streaming_callback=streaming_callback,
            )
        except Exception as exc:
            detail = _record_stage_failure(
                "Planner summary failed",
                exc,
                state="PlannerSummaryFailed",
                terminal_reason="planner_summary_failed",
            )
            message = "Planner execution finished, but summary generation failed. Tool-loop fallback is disabled."
            if detail:
                message = f"{message}\n\n{detail}"
            return message, [], []
        if isinstance(trace, dict):
            trace["summary_ms"] = int(trace.get("summary_ms", 0) or 0) + int((time.perf_counter() - summary_started) * 1000)

        # ── summary 流式完成通知 ──
        if callable(streaming_done_callback) and raw:
            try:
                streaming_done_callback(str(raw))
            except Exception:
                pass

        if not raw:
            if isinstance(trace, dict):
                trace["state"] = "PlannerSummaryEmpty"
                trace["planner_terminal_reason"] = "planner_summary_empty"
            return "Planner execution finished, but summary generation returned no result. Tool-loop fallback is disabled.", [], []

        completion_state = service._parse_planned_summary_completion(raw)
        if isinstance(completion_state, dict) and completion_state.get("known") and completion_state.get("task_complete") is False:
            if isinstance(trace, dict):
                trace["state"] = "PlannerIncomplete"
                trace["planner_completion_status"] = str(completion_state.get("completion_status", "") or "")
                trace["planner_completion_blockers"] = list(completion_state.get("completion_blockers", []) or [])
                trace["planner_terminal_reason"] = "planner_summary_incomplete"
            service._emit_trace_event(
                execution_context,
                event_type="state_changed",
                title="规划链路未完成任务",
                status="failed",
                detail="总结器确认原始任务尚未完成。",
                duration_ms=int((time.perf_counter() - summary_started) * 1000),
            )
            log_event = getattr(service, "_log_monitor_event", None)
            if callable(log_event):
                try:
                    log_event(
                        "planner_summary_incomplete",
                        {
                            "request_id": str(trace.get("request_id", "")) if isinstance(trace, dict) else "",
                            "completion_status": str(completion_state.get("completion_status", "") or ""),
                            "completion_blockers": list(completion_state.get("completion_blockers", []) or []),
                        },
                    )
                except Exception:
                    pass

            # ── 全局重试：检测到未完成，尝试重新规划并执行 ──
            if global_incomplete_retries < max_global_incomplete_retries:
                global_incomplete_retries += 1
                blockers = list(completion_state.get("completion_blockers", []) or [])
                blocker_text = "；".join(str(b or "").strip() for b in blockers if str(b or "").strip()) or "未知阻塞项"
                retry_notice = (
                    f"[全局重规划 第 {global_incomplete_retries} 次] 上一轮计划未完成任务。"
                    f"阻塞项：{blocker_text}。"
                    f"请基于当前已取得的进展，规划剩余工作的执行步骤。"
                )
                if isinstance(messages, list):
                    messages.append({"role": "system", "content": retry_notice})
                if isinstance(trace, dict):
                    trace["global_incomplete_retries"] = int(global_incomplete_retries)
                service._emit_trace_event(
                    execution_context,
                    event_type="state_changed",
                    title=f"全局重规划 (第 {global_incomplete_retries} 次)",
                    status="running",
                    detail=f"检测到任务未完成，阻塞项：{blocker_text}，重新规划中。",
                )
                if progress_callback:
                    progress_callback(f"任务未完成，正在全局重规划（第 {global_incomplete_retries} 次）...")

                # 重新规划
                retry_plan_started = time.perf_counter()
                try:
                    retry_plan = service._request_execution_plan(messages, tools, execution_context, streaming_callback=streaming_callback)
                except Exception as retry_exc:
                    if isinstance(trace, dict):
                        trace["global_retry_plan_error"] = str(retry_exc or "")[:400]
                    retry_plan = None

                if retry_plan and retry_plan.needs_tools and retry_plan.steps:
                    # 执行重试计划的步骤
                    retry_records: list[Any] = []
                    for retry_step in retry_plan.steps:
                        budget_abort = _check_budget(completed_steps, check_rounds=False)
                        if budget_abort is not None:
                            return budget_abort
                        if progress_callback:
                            progress_callback(f"重试执行：{retry_step.title}")
                        step_records = service._execute_plan_step(
                            retry_step, execution_context,
                            progress_callback=progress_callback,
                        )
                        retry_records.extend(step_records)
                        # 局部重规划（重试步骤内）
                        retry_failures = [r for r in step_records if not r.ok]
                        retry_replan_round = 0
                        retry_max_local = int(policy.get("max_local_replan_rounds", service.MAX_LOCAL_REPLAN_ROUNDS) or service.MAX_LOCAL_REPLAN_ROUNDS)
                        while retry_failures and retry_replan_round < retry_max_local:
                            retry_replan_round += 1
                            try:
                                replacement = service._request_local_replan(
                                    messages, retry_plan, retry_step,
                                    retry_failures, retry_records,
                                    tools, execution_context,
                                )
                            except Exception:
                                break
                            if replacement is None:
                                break
                            retry_step = replacement
                            step_records = service._execute_plan_step(
                                retry_step, execution_context,
                                progress_callback=progress_callback,
                            )
                            retry_records.extend(step_records)
                            retry_failures = [r for r in step_records if not r.ok]

                    # 合并执行记录
                    execution_records.extend(retry_records)

                    # 重新总结
                    if progress_callback:
                        progress_callback("正在整理重试结果...")
                    try:
                        retry_raw = service._request_planned_summary(
                            messages, retry_plan, execution_records,
                            execution_context,
                            partial_failure=partial_failure,
                            streaming_callback=streaming_callback,
                        )
                    except Exception:
                        retry_raw = ""
                    if retry_raw:
                        if isinstance(trace, dict):
                            trace["summary_ms"] = int(trace.get("summary_ms", 0) or 0) + int((time.perf_counter() - retry_plan_started) * 1000)
                        retry_completion = service._parse_planned_summary_completion(retry_raw)
                        if not (isinstance(retry_completion, dict) and retry_completion.get("known") and retry_completion.get("task_complete") is False):
                            # 重试成功！
                            if isinstance(trace, dict):
                                trace["state"] = "Done"
                                trace["global_retry_succeeded"] = True
                            # ── 重试 summary 流式完成通知 ──
                            if callable(streaming_done_callback) and retry_raw:
                                try:
                                    streaming_done_callback(str(retry_raw))
                                except Exception:
                                    pass
                            explanation, followups, actions = service._finalize_explanation_result(retry_raw, messages, execution_context)
                            return explanation, followups, actions

            # 重试次数耗尽或重试失败，返回不完整结果
            explanation, followups, actions = service._finalize_explanation_result(raw, messages, execution_context)
            if not str(explanation or "").strip():
                blockers = list(completion_state.get("completion_blockers", []) or [])
                suffix = "\n".join(f"- {item}" for item in blockers if str(item or "").strip())
                explanation = "Planner reported that the original task is incomplete after retries."
                if suffix:
                    explanation = f"{explanation}\n{suffix}"
            return explanation, followups, actions

        explanation, followups, actions = service._finalize_explanation_result(raw, messages, execution_context)
        if service._looks_like_intermediate_plan(explanation or raw, followups, actions):
            summary_retry_started = time.perf_counter()
            try:
                retry_raw = service._request_planned_summary(
                    messages,
                    plan,
                    execution_records,
                    execution_context,
                    partial_failure=partial_failure,
                    force_final=True,
                    streaming_callback=streaming_callback,
                )
            except Exception as exc:
                _record_stage_failure(
                    "Planner summary retry failed",
                    exc,
                    state="PlannerSummaryRetryFailed",
                    terminal_reason="planner_summary_retry_failed",
                )
                retry_raw = ""
            if isinstance(trace, dict):
                trace["summary_ms"] = int(trace.get("summary_ms", 0) or 0) + int((time.perf_counter() - summary_retry_started) * 1000)
            if retry_raw:
                # ── intermediate-plan retry summary 流式完成通知 ──
                if callable(streaming_done_callback):
                    try:
                        streaming_done_callback(str(retry_raw))
                    except Exception:
                        pass
                explanation, followups, actions = service._finalize_explanation_result(retry_raw, messages, execution_context)

        if isinstance(trace, dict):
            trace["state"] = "Done"
        service._emit_trace_event(
            execution_context,
            event_type="state_changed",
            title="规划链路完成",
            status="done",
            detail=f"工具记录 {len(execution_records)} 条。",
        )
        return explanation, followups, actions
