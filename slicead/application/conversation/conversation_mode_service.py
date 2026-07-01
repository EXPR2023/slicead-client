import json
from typing import Any

from slicead.domain.models import LlmSettings


class ConversationModeService:
    DIRECT_STUCK_MARKERS = (
        "不会",
        "不理解",
        "没思路",
        "不懂",
        "看不懂",
        "不会做",
        "卡住",
        "没想法",
        "不知道怎么",
        "想不出来",
    )
    BRIEF_FAILURE_MARKERS = (
        "不会",
        "不懂",
        "不理解",
        "没思路",
        "不知道",
        "不清楚",
        "没想法",
        "想不出来",
        "答不上来",
        "忘了",
        "不记得",
        "卡住了",
        "不会了",
    )
    DIRECT_EXPLAIN_MARKERS = (
        "直接解释",
        "直接讲",
        "直接告诉我",
        "直接说",
        "直接给我答案",
        "你直接讲",
        "先讲解",
        "先解释",
        "别问我",
        "不要提问",
    )
    QUESTION_MARKERS = ("?", "？", "为什么", "如何", "怎么", "是否", "哪", "什么")

    def __init__(self, repository):
        self.repository = repository

    def normalize_mode(self, mode: str) -> str:
        clean_mode = str(mode or "default").strip().lower()
        if clean_mode == "review":
            clean_mode = "exam"
        if clean_mode not in {"default", "socratic", "exam"}:
            clean_mode = "default"
        return clean_mode

    def prepare_context_payload(
        self,
        messages: list[dict[str, Any]] | None,
        context_payload: dict[str, Any] | None,
        *,
        pending_user_text: str = "",
    ) -> dict[str, Any]:
        payload = dict(context_payload) if isinstance(context_payload, dict) else {}
        payload["conversation_mode"] = self.normalize_mode(payload.get("conversation_mode", "default"))
        payload["conversation_mode_state"] = self.analyze_turn(
            messages,
            payload,
            pending_user_text=pending_user_text,
        )
        return payload

    def analyze_turn(
        self,
        messages: list[dict[str, Any]] | None,
        context_payload: dict[str, Any] | None,
        *,
        pending_user_text: str = "",
    ) -> dict[str, Any]:
        payload = dict(context_payload) if isinstance(context_payload, dict) else {}
        mode = self.normalize_mode(payload.get("conversation_mode", "default"))
        settings = self._get_llm_settings()
        user_turns = self._extract_user_turns(messages, pending_user_text=pending_user_text)
        latest_user = user_turns[-1] if user_turns else ""
        repeated_failure_count = 0
        for text in reversed(user_turns):
            if self._is_brief_failure_text(text):
                repeated_failure_count += 1
                continue
            break

        direct_stuck = any(marker in latest_user for marker in self.DIRECT_STUCK_MARKERS)
        direct_explain_requested = any(marker in latest_user for marker in self.DIRECT_EXPLAIN_MARKERS)
        max_hint_rounds = self._coerce_int(getattr(settings, "socratic_max_hint_rounds", 2), fallback=2, minimum=1, maximum=4)
        allow_direct_explain = bool(getattr(settings, "socratic_allow_direct_explain_on_request", True)) and direct_explain_requested
        should_switch_to_local_explanation = mode == "socratic" and (
            direct_stuck or repeated_failure_count >= max_hint_rounds or allow_direct_explain
        )

        reason = ""
        if allow_direct_explain:
            reason = "direct_explain_requested"
        elif direct_stuck:
            reason = "direct_stuck"
        elif repeated_failure_count >= max_hint_rounds:
            reason = "repeated_failed_attempts"

        return {
            "mode": mode,
            "latest_user": latest_user,
            "recent_user_turns": list(user_turns[-4:]),
            "repeated_failure_count": repeated_failure_count,
            "max_hint_rounds": max_hint_rounds,
            "direct_stuck": direct_stuck,
            "direct_explain_requested": direct_explain_requested,
            "allow_direct_explain": allow_direct_explain,
            "should_switch_to_local_explanation": should_switch_to_local_explanation,
            "reason": reason,
        }

    def format_mode_prompt(self, context_payload: dict[str, Any] | None) -> str:
        payload = dict(context_payload) if isinstance(context_payload, dict) else {}
        state = payload.get("conversation_mode_state")
        if not isinstance(state, dict):
            state = self.analyze_turn([], payload)
        mode = self.normalize_mode(state.get("mode", payload.get("conversation_mode", "default")))
        guided_learning_hint = self._format_guided_learning_hint(payload)

        if mode == "socratic":
            if bool(state.get("should_switch_to_local_explanation", False)):
                status_line = "- 当前状态：用户已受阻，先讲解当前卡住的最小关键点，再立刻追加 1 个验证理解的问题。"
                if str(state.get("reason", "") or "") == "direct_explain_requested":
                    status_line = "- 当前状态：用户明确要求直接讲解，先只讲解当前卡点，再立刻追加 1 个验证理解的问题。"
                elif str(state.get("reason", "") or "") == "repeated_failed_attempts":
                    status_line = "- 当前状态：用户已连续多轮受阻，停止继续追问，改为短讲解并追加验证理解的问题。"
                return (
                    "[当前对话模式]\n"
                    "- 模式：苏格拉底引导\n"
                    f"{status_line}\n"
                    f"{guided_learning_hint}"
                    "- 引导学习焦点：每次开始讲解或切换到新的知识点前，必须先调用 set_guided_focus_mark，传入知识点所在页和精确原文语段；该临时 overlay 下划线会替换上一个引导焦点，并把阅读器聚焦到被标记的行。\n"
                    "- 讲解必须短、聚焦、只覆盖当前卡点，不要扩展成整章说明。\n"
                    "- 不要靠摘取原文句子做复述或挖空填词；要主动判断真正值得切入的关键点。\n"
                    "- 切入时主动降低抽象层次，先把问题压到用户眼前这一步能处理的具体概念、关系或判断。\n"
                    "- 验证问题必须具体、可回答，并紧扣刚才讲解的关键点。"
                )
            return (
                "[当前对话模式]\n"
                "- 模式：苏格拉底引导\n"
                f"{guided_learning_hint}"
                "- 引导学习焦点：每次开始讲解或切换到新的知识点前，必须先调用 set_guided_focus_mark，传入知识点所在页和精确原文语段；该临时 overlay 下划线会替换上一个引导焦点，并把阅读器聚焦到被标记的行。\n"
                "- 优先先问一个能推进理解的关键问题，不要先整段讲解。\n"
                "- 不要靠摘取原文句子做复述或挖空填词；要主动判断哪些重点才是真正的切入点。\n"
                "- 提问时主动降低抽象层次，先把问题压到当前这一步能回答的具体对象、关系或判断。\n"
                "- 如果用户回答含糊、受阻或明确要求直接讲解，再切到局部讲解。"
            )

        if mode == "exam":
            review_item_hint = self._format_active_review_item_hint(payload)
            exam_intent_hint = self._format_exam_intent_hint(payload)
            exam_context_hint = self._format_exam_context_hint(payload)
            return (
                "[当前对话模式]\n"
                "- 模式：应试模式\n"
                f"{review_item_hint}"
                f"{exam_intent_hint}"
                f"{exam_context_hint}"
                "- If the latest user message or context contains slicead:exam_intent, treat it as a UI button intent, stay in this same conversation thread, and use exam_* tools when needed.\n"
                "- 章节选择、权重、题型和复习优先级必须以 exam_chapter_plans / mastery_snapshot 的考试章节计划为准，不要直接照搬原书目录。\n"
                "- 所有练习流程必须留在同一条对话线程中推进；工作台和功能区按钮只代表 intent，不代表已经完成业务动作。\n"
                "- 客观题或记忆型内容优先走 AnkiConnect 直连写卡与外部练习路线；需要写卡时调用 exam_write_anki_practice_deck，不要只给 CSV 建议。\n"
                "- 习题分册主观题练习必须在同一边栏定位、作答、评分、讲解和推进下一题；不要引导用户打开独立练习窗口。\n"
                "- 每次练习结束、Anki 结果刷新或错题状态变化后，都要更新掌握度并在对话中输出章节掌握度列表。\n"
                "- 当前模式的第一身份是闭卷回忆训练，不是普通解释、资料整理或 Anki 管理。\n"
                "- 每轮只围绕当前应试题处理用户回答：先判断覆盖了什么，再指出漏点或错点。\n"
                "- 用户作答前不要展示完整答案；用户卡住时只给一层最小提示，不要整段重讲。\n"
                "- 反馈必须短，优先使用“覆盖点 / 漏点 / 下一步怎么记”的结构。\n"
                "- 回答末尾必须给出一个应试标记建议：建议标记为答对、答错或卡住。\n"
                "- Anki、CSV 和外部资料只作为辅助反馈来源，不要把当前轮变成牌组管理或数据导入说明。"
            )

        return (
            "[当前对话模式]\n"
            "- 模式：默认模式\n"
            "- 优先直接解释当前问题，再补充背景和引用。"
        )

    def _format_guided_learning_hint(self, context_payload: dict[str, Any]) -> str:
        if not isinstance(context_payload, dict):
            return ""
        unit = str(context_payload.get("guided_learning_unit", "") or "").strip()
        if not unit:
            return ""

        rhythm_map = {
            "page": "按页推进。围绕当前页内容设置引导问题，用户回答通过后调用工具翻到下一页继续。",
            "section": "按小节推进。围绕当前小节内容设置引导问题，用户回答通过后推进到下一小节。",
            "paragraph": "按段推进。围绕当前段落内容设置引导问题，用户回答通过后推进到下一段。",
            "chapter": "按章推进。围绕当前章内容设置引导问题，用户回答通过后推进到下一章。",
        }
        rhythm_desc = rhythm_map.get(unit, rhythm_map["page"])
        return (
            f"- 学习节奏：{rhythm_desc}\n"
            "- 每轮引导必须先调用 set_guided_focus_mark 标记当前讲解位置。\n"
        )

    def _format_exam_context_hint(self, context_payload: dict[str, Any]) -> str:
        if not isinstance(context_payload, dict):
            return ""

        exam_context = context_payload.get("exam_mode", {})
        exam_context = exam_context if isinstance(exam_context, dict) else {}

        def _dict_value(*keys: str) -> dict[str, Any]:
            for key in keys:
                value = context_payload.get(key)
                if isinstance(value, dict) and value:
                    return dict(value)
                value = exam_context.get(key)
                if isinstance(value, dict) and value:
                    return dict(value)
            return {}

        def _list_value(*keys: str) -> list[Any]:
            for key in keys:
                value = context_payload.get(key)
                if isinstance(value, list) and value:
                    return list(value)
                value = exam_context.get(key)
                if isinstance(value, list) and value:
                    return list(value)
            return []

        def _pick(source: dict[str, Any], keys: tuple[str, ...], *, text_limit: int = 180) -> dict[str, Any]:
            if not isinstance(source, dict):
                return {}
            result: dict[str, Any] = {}
            for key in keys:
                value = source.get(key)
                if value is None or value == "" or value == [] or value == {}:
                    continue
                if isinstance(value, str):
                    result[key] = self._truncate_text(value, text_limit)
                else:
                    result[key] = value
            return result

        def _pick_list(rows: list[Any], keys: tuple[str, ...], *, limit: int, text_limit: int = 160) -> list[dict[str, Any]]:
            picked: list[dict[str, Any]] = []
            for row in rows[: max(0, limit)]:
                if isinstance(row, dict):
                    item = _pick(row, keys, text_limit=text_limit)
                    if item:
                        picked.append(item)
            return picked

        mastery_snapshot = _dict_value("mastery_snapshot")
        summary = _pick(
            mastery_snapshot.get("summary", {}) if isinstance(mastery_snapshot.get("summary"), dict) else {},
            (
                "chapter_count",
                "average_mastery",
                "weak_count",
                "high_weight_low_mastery_count",
                "mistake_focus_count",
                "anki_suitable_count",
                "workbook_subjective_suitable_count",
                "open_mistake_count",
            ),
        )

        safe: dict[str, Any] = {}
        for key, value in (
            ("exam_profile", _pick(_dict_value("exam_profile"), ("exam_id", "name", "status", "exam_summary", "has_syllabus_text", "has_past_paper_text"))),
            ("current_book", _pick(_dict_value("current_book"), ("book_id", "title", "role"))),
            ("main_textbook", _pick(_dict_value("main_textbook"), ("book_id", "title"))),
            ("workbook_status", _pick(_dict_value("exam_workbook_status", "workbook_status"), ("binding_count", "indexed_question_count", "objective_question_count", "subjective_question_count"))),
            ("reference_materials", _pick(_dict_value("exam_reference_materials", "reference_materials"), ("has_syllabus_text", "has_past_paper_text", "syllabus_book_ids", "past_paper_book_ids"))),
            ("chapter_plan_migration", _pick(_dict_value("exam_chapter_plan_migration", "chapter_plan_migration"), ("needs_upgrade", "low_confidence_count", "legacy_count", "toc_fallback_count", "looks_even_split", "suggested_action"))),
            ("mastery_summary", summary),
            ("mistake_summary", _pick(_dict_value("exam_mistake_summary", "mistake_summary"), ("total_count", "open_count"))),
            ("anki", _pick(_dict_value("exam_anki_status", "anki"), ("connection_status", "message", "batch_count", "running_run_count"))),
            ("conversation_state", _pick(_dict_value("exam_conversation_state", "conversation_state"), ("status", "session_id", "run_id", "chapter_id", "active_item_id", "current_book_role"))),
        ):
            if value:
                safe[key] = value

        list_specs = (
            ("workbooks", _list_value("exam_workbooks", "workbooks"), ("book_id", "title", "is_current", "question_count", "objective_count", "subjective_count"), 4),
            ("references", _list_value("exam_references", "references"), ("book_id", "title", "role"), 6),
            ("chapter_plans", _list_value("exam_chapter_plans", "chapter_plans"), ("chapter_id", "title", "page_start", "page_end", "weight_percent", "question_types", "confidence", "planning_mode", "low_confidence_reason"), 10),
            ("chapter_mastery", _list_value("exam_chapter_mastery", "chapter_mastery"), ("chapter_id", "title", "weight_percent", "mastery_score", "mastery_status", "open_mistake_count", "suggested_action"), 8),
            ("high_weight_low_mastery", list(mastery_snapshot.get("high_weight_low_mastery", []) or []), ("chapter_id", "title", "weight_percent", "mastery_score", "reason"), 5),
            ("mistake_focus", list(mastery_snapshot.get("mistake_focus", []) or []), ("chapter_id", "title", "open_mistake_count", "mastery_score", "reason"), 5),
            ("anki_suitable", list(mastery_snapshot.get("anki_suitable", []) or []), ("chapter_id", "title", "weight_percent", "mastery_score"), 5),
            ("workbook_subjective_suitable", list(mastery_snapshot.get("workbook_subjective_suitable", []) or []), ("chapter_id", "title", "weight_percent", "mastery_score"), 5),
            ("feedback_tools", _list_value("exam_feedback_tools", "feedback_tools"), ("tool_id", "label", "status", "reason", "action"), 6),
        )
        for name, rows, keys, limit in list_specs:
            compact = _pick_list(rows, keys, limit=limit)
            if compact:
                safe[name] = compact

        mistake_summary = _dict_value("exam_mistake_summary", "mistake_summary")
        recent_mistakes = _pick_list(
            list(mistake_summary.get("recent", []) or []) if isinstance(mistake_summary, dict) else [],
            ("mistake_id", "chapter_id", "question_type", "question_text", "error_reason", "source_book_id", "source_page", "status"),
            limit=5,
        )
        if recent_mistakes:
            safe["recent_mistakes"] = recent_mistakes

        recent_practice = _dict_value("exam_recent_practice", "recent_practice")
        if recent_practice:
            sessions = _pick_list(
                list(recent_practice.get("recent_sessions", []) or []),
                ("session_id", "chapter_id", "source_mode", "status", "completed_question_count", "score_rate", "summary"),
                limit=5,
            )
            runs = _pick_list(
                list(recent_practice.get("recent_anki_runs", []) or []),
                ("run_id", "chapter_id", "status", "reviewed_card_count", "incorrect_count", "accuracy_rate", "deck_name", "connection_status"),
                limit=5,
            )
            if sessions or runs:
                safe["recent_practice"] = {}
                if sessions:
                    safe["recent_practice"]["sessions"] = sessions
                if runs:
                    safe["recent_practice"]["anki_runs"] = runs

        if not safe:
            return ""
        try:
            encoded = json.dumps(safe, ensure_ascii=False, sort_keys=True)
        except Exception:
            encoded = str(safe)
        return f"[Exam LLM context]\n{encoded}\n"

    def _format_exam_intent_hint(self, context_payload: dict[str, Any]) -> str:
        if not isinstance(context_payload, dict):
            return ""
        intent = context_payload.get("exam_intent")
        if not isinstance(intent, dict) or not intent:
            intent = context_payload.get("latest_exam_intent")
        if not isinstance(intent, dict) or not intent:
            return ""
        safe_intent = {}
        for key in (
            "type",
            "intent",
            "exam_id",
            "chapter_id",
            "question_id",
            "workbook_book_id",
            "run_id",
            "source_mode",
            "target_question_count",
        ):
            value = intent.get(key)
            if value is None or value == "":
                continue
            safe_intent[key] = value
        if not safe_intent:
            return ""
        try:
            encoded = json.dumps(safe_intent, ensure_ascii=False, sort_keys=True)
        except Exception:
            encoded = str(safe_intent)
        return f"[Exam UI intent]\n{encoded}\n"

    def _format_active_review_item_hint(self, context_payload: dict[str, Any]) -> str:
        if not isinstance(context_payload, dict):
            return ""
        item = context_payload.get("active_review_item", {})
        if not isinstance(item, dict) or not item:
            return ""
        question = self._truncate_text(str(item.get("question", "") or "").strip(), 160)
        concept = self._truncate_text(str(item.get("concept_text", "") or item.get("selected_text", "") or "").strip(), 80)
        answer_hint = self._truncate_text(str(item.get("answer_hint", "") or "").strip(), 180)
        parts = []
        if question:
            parts.append(f"- 当前应试题：{question}")
        if concept:
            parts.append(f"- 当前应试概念：{concept}")
        if answer_hint:
            parts.append(f"- 内部参考答案要点：{answer_hint}")
        if not parts:
            return ""
        return "\n".join(parts) + "\n"

    def postprocess_response(
        self,
        explanation: str,
        followups: list[str] | None,
        actions: list[dict[str, Any]] | None,
        messages: list[dict[str, Any]] | None,
        context_payload: dict[str, Any] | None,
    ) -> tuple[str, list[str], list[dict[str, Any]]]:
        explanation_text = str(explanation or "").strip()
        normalized_followups = [str(item).strip() for item in list(followups or []) if str(item).strip()]
        normalized_actions = [dict(item) for item in list(actions or []) if isinstance(item, dict)]
        payload = dict(context_payload) if isinstance(context_payload, dict) else {}
        state = payload.get("conversation_mode_state")
        if not isinstance(state, dict):
            state = self.analyze_turn(messages, payload)

        mode = self.normalize_mode(state.get("mode", payload.get("conversation_mode", "default")))
        if mode == "socratic" and bool(state.get("should_switch_to_local_explanation", False)):
            validation_question = self._pick_validation_question(normalized_followups, state, payload)
            if validation_question:
                if validation_question not in normalized_followups:
                    normalized_followups = [validation_question, *normalized_followups]
                explanation_text = self._append_validation_question(explanation_text, validation_question)

        return explanation_text, normalized_followups[:3], normalized_actions

    def derive_question_candidates(
        self,
        messages: list[dict[str, Any]] | None,
        explanation: str,
        followups: list[str] | None,
        context_payload: dict[str, Any] | None,
    ) -> list[dict[str, Any]]:
        payload = dict(context_payload) if isinstance(context_payload, dict) else {}
        state = payload.get("conversation_mode_state")
        if not isinstance(state, dict):
            state = self.analyze_turn(messages, payload)

        mode = self.normalize_mode(state.get("mode", payload.get("conversation_mode", "default")))
        answer_hint = self._truncate_text(str(explanation or "").strip(), 240)
        selected_text = self._truncate_text(str(payload.get("selected_text", "") or "").strip(), 120)
        source_excerpt = self._truncate_text(str(payload.get("source_excerpt", "") or selected_text), 120)
        page = self._coerce_optional_positive_int(payload.get("current_page"))
        candidates: list[dict[str, Any]] = []
        seen_keys: set[str] = set()

        def _append_candidate(question: str, candidate_type: str, confidence: float):
            clean_question = str(question or "").strip()
            dedup_key = self._normalize_text(clean_question)
            if not clean_question or len(dedup_key) < 4 or dedup_key in seen_keys:
                return
            if dedup_key in {"继续", "继续解释", "再说一遍", "现在在哪页"}:
                return
            seen_keys.add(dedup_key)
            candidates.append(
                {
                    "question": clean_question,
                    "type": candidate_type,
                    "mode": mode,
                    "confidence": max(0.0, min(1.0, float(confidence or 0.0))),
                    "answer_hint": answer_hint,
                    "source_excerpt": source_excerpt,
                    "selected_text": selected_text,
                    "page": page,
                }
            )

        for item in list(followups or []):
            question_text = str(item or "").strip()
            if not question_text:
                continue
            candidate_type = "follow_up"
            if mode == "exam":
                candidate_type = "review_prompt"
            elif mode == "socratic" and bool(state.get("should_switch_to_local_explanation", False)):
                candidate_type = "validation"
            _append_candidate(question_text, candidate_type, 0.82)

        latest_user = str(state.get("latest_user", "") or "").strip()
        if latest_user and self._looks_like_substantive_question(latest_user):
            question_type = "user_question"
            confidence = 0.68
            if mode == "exam":
                question_type = "review_recall"
                confidence = 0.74
            elif mode == "socratic":
                question_type = "guided_question"
                confidence = 0.72
            _append_candidate(latest_user, question_type, confidence)

        if mode == "exam" and not candidates:
            fallback = self._build_review_recall_question(payload)
            if fallback:
                _append_candidate(fallback, "review_recall", 0.74)

        return candidates[:3]

    def _get_llm_settings(self) -> LlmSettings:
        get_settings = getattr(self.repository, "get_llm_settings", None)
        if callable(get_settings):
            try:
                settings = get_settings()
            except Exception:
                settings = None
            if isinstance(settings, LlmSettings):
                return settings
        return LlmSettings()

    def _extract_user_turns(self, messages: list[dict[str, Any]] | None, *, pending_user_text: str = "") -> list[str]:
        user_turns: list[str] = []
        for item in list(messages or []):
            if not isinstance(item, dict):
                continue
            if str(item.get("role", "") or "").strip() != "user":
                continue
            content = self._sanitize_user_text(item.get("content", ""))
            if content:
                user_turns.append(content)
        pending_text = self._sanitize_user_text(pending_user_text)
        if pending_text:
            user_turns.append(pending_text)
        return user_turns

    def _sanitize_user_text(self, text: Any) -> str:
        clean_text = str(text or "").strip()
        if clean_text.startswith("用户问题："):
            clean_text = clean_text.split("用户问题：", 1)[1].strip()
        return clean_text

    def _is_brief_failure_text(self, text: str) -> bool:
        clean_text = self._sanitize_user_text(text)
        if not clean_text:
            return False
        if any(marker in clean_text for marker in self.DIRECT_STUCK_MARKERS):
            return True
        if len(clean_text) > 16:
            return False
        return any(marker in clean_text for marker in self.BRIEF_FAILURE_MARKERS)

    def _pick_validation_question(self, followups: list[str], state: dict[str, Any], context_payload: dict[str, Any]) -> str:
        for item in followups:
            question_text = str(item or "").strip()
            if self._looks_like_question(question_text):
                return question_text
        selected_text = self._truncate_text(str(context_payload.get("selected_text", "") or "").strip(), 24)
        if selected_text:
            return f"现在你能用一句话说明“{selected_text}”在这里是什么意思吗？"
        latest_user = str(state.get("latest_user", "") or "").strip()
        if latest_user:
            return "现在你能用一句话复述刚才卡住的关键点吗？"
        return "现在你能用一句话说出刚才讲解的关键点吗？"

    def _append_validation_question(self, explanation: str, validation_question: str) -> str:
        clean_explanation = str(explanation or "").strip()
        clean_question = str(validation_question or "").strip()
        if not clean_question:
            return clean_explanation
        if clean_question in clean_explanation:
            return clean_explanation
        if not clean_explanation:
            return f"[理解检查]\n{clean_question}"
        return f"{clean_explanation}\n\n[理解检查]\n{clean_question}"

    def _looks_like_question(self, text: str) -> bool:
        clean_text = str(text or "").strip()
        if not clean_text:
            return False
        if clean_text.endswith(("?", "？")):
            return True
        return any(marker in clean_text for marker in self.QUESTION_MARKERS)

    def _looks_like_substantive_question(self, text: str) -> bool:
        clean_text = self._sanitize_user_text(text)
        if not clean_text:
            return False
        if len(self._normalize_text(clean_text)) < 6:
            return False
        return self._looks_like_question(clean_text) or len(clean_text) >= 8

    def _build_review_recall_question(self, context_payload: dict[str, Any]) -> str:
        selected_text = self._truncate_text(str(context_payload.get("selected_text", "") or "").strip(), 24)
        if not selected_text:
            return "不看原文，你现在能复述这一段的核心意思吗？"
        return f"不看原文，你现在能解释“{selected_text}”在这里的作用吗？"

    def _truncate_text(self, text: str, max_chars: int) -> str:
        clean_text = str(text or "").strip()
        if max_chars <= 0 or len(clean_text) <= max_chars:
            return clean_text
        return clean_text[: max_chars - 1].rstrip() + "..."

    def _normalize_text(self, text: str) -> str:
        return " ".join(str(text or "").strip().lower().split())

    def _coerce_int(self, value: Any, *, fallback: int, minimum: int, maximum: int) -> int:
        try:
            coerced = int(value or fallback)
        except Exception:
            coerced = fallback
        return max(minimum, min(maximum, coerced))

    def _coerce_optional_positive_int(self, value: Any) -> int | None:
        try:
            coerced = int(value or 0)
        except Exception:
            return None
        return coerced if coerced > 0 else None
