import builtins

from slicead.application.exam import exam_mode_planner as planner_module
from slicead.application.exam.exam_mode_planner import ExamModePlanner
from slicead.domain.models import ExamProfile


class _NoneIntCalled(BaseException):
    pass


def test_exam_analysis_does_not_cast_missing_next_page(monkeypatch):
    def guarded_int(value):
        if value is None:
            raise _NoneIntCalled
        return builtins.int(value)

    monkeypatch.setattr(planner_module, "int", guarded_int, raising=False)

    result = ExamModePlanner().analyze_exam_materials(
        ExamProfile(
            exam_id="exam-1",
            main_book_id="book-1",
            name="期末考试",
            question_type_text="简答题",
            past_paper_text="第一章 简答题 10 分",
        ),
        [{"title": "第一章", "page": 1, "level": 1}],
        "第一章内容摘录",
    )

    assert len(result.chapter_plans) == 1
    assert result.chapter_plans[0].page_start == 1
    assert result.chapter_plans[0].page_end is None


def test_exam_analysis_builds_evidence_backed_exam_units_from_toc_groups():
    result = ExamModePlanner().analyze_exam_materials(
        ExamProfile(
            exam_id="exam-1",
            main_book_id="book-1",
            name="期末考试",
            syllabus_text="第一章 绪论和第二章 深入都是考试范围。",
            score_distribution_text="分值分布 60/40。",
            question_type_text="简答题、选择题",
            past_paper_text="第一章 绪论常考简答题；第二章 深入常考选择题。",
        ),
        [
            [1, "第一章 绪论", 1],
            [2, "第一节 基础概念", 2],
            [1, "第二章 深入", 5],
        ],
        "第一章 绪论介绍基础概念。第二章 深入讨论综合应用。",
    )

    assert len(result.chapter_plans) == 2
    first = result.chapter_plans[0]
    second = result.chapter_plans[1]
    assert first.planning_mode == "llm_rag"
    assert first.low_confidence_reason == ""
    assert first.source_toc_nodes[0]["title"] == "第一章 绪论"
    assert first.source_toc_nodes[1]["title"] == "第一节 基础概念"
    assert first.syllabus_refs
    assert first.past_paper_refs
    assert first.textbook_refs
    assert first.weight_percent == 60.0
    assert second.weight_percent == 40.0


def test_exam_analysis_marks_low_confidence_rule_fallback_without_exam_evidence():
    result = ExamModePlanner().analyze_exam_materials(
        ExamProfile(
            exam_id="exam-1",
            main_book_id="book-1",
            name="期末考试",
        ),
        [[1, "第一章 绪论", 1]],
        "",
    )

    plan = result.chapter_plans[0]
    assert plan.planning_mode == "rule_fallback"
    assert plan.low_confidence_reason
    assert plan.syllabus_refs == []
    assert plan.past_paper_refs == []
    assert plan.textbook_refs == []
    assert any("缺少明确" in warning for warning in result.warnings)
