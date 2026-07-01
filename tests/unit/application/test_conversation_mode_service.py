from slicead.application.conversation.conversation_mode_service import ConversationModeService
from slicead.domain.models import LlmSettings


class _RepoStub:
    def __init__(self, settings: LlmSettings | None = None):
        self._settings = settings or LlmSettings()

    def get_llm_settings(self) -> LlmSettings:
        return self._settings


def test_analyze_turn_detects_direct_stuck_in_socratic_mode():
    service = ConversationModeService(_RepoStub())

    state = service.analyze_turn(
        [{"role": "user", "content": "我不会，这里完全没思路"}],
        {"conversation_mode": "socratic"},
    )

    assert state["mode"] == "socratic"
    assert state["direct_stuck"] is True
    assert state["should_switch_to_local_explanation"] is True
    assert state["reason"] == "direct_stuck"


def test_analyze_turn_detects_repeated_failed_attempts():
    settings = LlmSettings(socratic_max_hint_rounds=2)
    service = ConversationModeService(_RepoStub(settings))

    state = service.analyze_turn(
        [
            {"role": "user", "content": "不知道"},
            {"role": "assistant", "content": "你先想想定义"},
            {"role": "user", "content": "还是不清楚"},
        ],
        {"conversation_mode": "socratic"},
    )

    assert state["repeated_failure_count"] == 2
    assert state["should_switch_to_local_explanation"] is True
    assert state["reason"] == "repeated_failed_attempts"


def test_postprocess_response_appends_validation_question_after_local_explanation():
    service = ConversationModeService(_RepoStub())
    prepared = service.prepare_context_payload(
        [{"role": "user", "content": "我不理解这一步"}],
        {"conversation_mode": "socratic", "selected_text": "压缩映射"},
    )

    explanation, followups, actions = service.postprocess_response(
        "这里先看映射关系的输入输出。",
        [],
        [],
        [{"role": "user", "content": "我不理解这一步"}],
        prepared,
    )

    assert "[理解检查]" in explanation
    assert any("压缩映射" in item or "关键点" in item for item in followups)
    assert actions == []


def test_derive_question_candidates_prefers_followups_and_exam_fallback():
    service = ConversationModeService(_RepoStub())

    candidates = service.derive_question_candidates(
        [{"role": "user", "content": "这里的 agent 是什么？"}],
        "这里的 agent 指代智能体执行单元。",
        ["现在你能用一句话解释 agent 在这里的含义吗？"],
        {"conversation_mode": "exam", "selected_text": "agent"},
    )

    assert len(candidates) >= 1
    assert candidates[0]["mode"] == "exam"
    assert candidates[0]["question"] == "现在你能用一句话解释 agent 在这里的含义吗？"
    assert candidates[0]["type"] == "review_prompt"


def test_review_mode_value_remains_legacy_alias_for_exam():
    service = ConversationModeService(_RepoStub())

    assert service.normalize_mode("review") == "exam"


def test_exam_mode_prompt_includes_llm_context_and_thread_rules():
    service = ConversationModeService(_RepoStub())

    prompt = service.format_mode_prompt(
        {
            "conversation_mode": "exam",
            "exam_mode": {
                "exam_profile": {"exam_id": "exam-1", "name": "期末考试", "status": "active"},
                "current_book": {"book_id": "book-main", "title": "主教材", "role": "main_textbook"},
                "main_textbook": {"book_id": "book-main", "title": "主教材"},
                "chapter_plans": [
                    {
                        "chapter_id": "chapter-1",
                        "title": "绪论",
                        "weight_percent": 25,
                        "confidence": 0.8,
                        "planning_mode": "exam_blueprint",
                    }
                ],
                "chapter_plan_migration": {
                    "needs_upgrade": True,
                    "low_confidence_count": 1,
                    "suggested_action": "根据考纲/真题重新生成考试章节计划。",
                },
                "mastery_snapshot": {
                    "summary": {"chapter_count": 1, "average_mastery": 0.4, "open_mistake_count": 2},
                    "high_weight_low_mastery": [{"chapter_id": "chapter-1", "title": "绪论"}],
                },
                "mistake_summary": {"total_count": 3, "open_count": 2},
                "anki": {"connection_status": "not_checked", "batch_count": 1},
                "workbook_status": {"binding_count": 1, "indexed_question_count": 12},
            },
        }
    )

    assert "[Exam LLM context]" in prompt
    assert '"chapter_plans"' in prompt
    assert '"chapter_plan_migration"' in prompt
    assert "考试章节计划" in prompt
    assert "同一条对话线程" in prompt
    assert "exam_write_anki_practice_deck" in prompt
