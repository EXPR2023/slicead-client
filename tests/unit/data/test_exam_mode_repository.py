from types import SimpleNamespace

from slicead.data.exam_mode_repository import ExamModeRepository
from slicead.domain.models import (
    AnkiCardDraft,
    AnkiExportBatch,
    BookExamBinding,
    ExamChapterPlan,
    ExamConversationEvent,
    ExamConversationState,
    ExamDifficultyProfile,
    ExamProfile,
    ExternalPracticeRun,
    MasteryRecord,
    MistakeRecord,
    PracticeItem,
    PracticeSession,
    WorkbookQuestionIndex,
)


def test_exam_mode_repository_persists_exam_data(tmp_path):
    base_repo = SimpleNamespace(data_path=str(tmp_path), profile_id="profile-1", get_profile_id=lambda: "profile-1")
    repo = ExamModeRepository(base_repo)

    profile = ExamProfile(exam_id="exam-1", profile_id="profile-1", main_book_id="book-1", name="Exam")
    repo.save_exam_profile(profile)
    repo.save_chapter_plans(
        "exam-1",
        [
            ExamChapterPlan(
                chapter_id="chapter-1",
                exam_id="exam-1",
                title="Chapter 1",
                weight_percent=100.0,
                source_toc_nodes=[{"title": "Chapter 1", "page": 1, "level": 1}],
                syllabus_refs=[{"source_type": "syllabus", "text": "Chapter 1 is in scope."}],
                past_paper_refs=[{"source_type": "past_paper", "text": "Chapter 1 appeared in a sample paper."}],
                textbook_refs=[{"source_type": "textbook", "text": "Chapter 1 excerpt.", "page": 1}],
                planning_mode="llm_rag",
            )
        ],
    )
    repo.save_anki_card_drafts(
        "exam-1",
        "chapter-1",
        [AnkiCardDraft(draft_id="draft-1", exam_id="exam-1", chapter_id="chapter-1", front="Q", back="A")],
    )
    repo.save_anki_export_batch(
        AnkiExportBatch(batch_id="batch-1", profile_id="profile-1", exam_id="exam-1", chapter_id="chapter-1", card_count_exported=1)
    )
    repo.save_external_practice_run(
        ExternalPracticeRun(run_id="run-1", profile_id="profile-1", exam_id="exam-1", chapter_id="chapter-1", batch_id="batch-1")
    )
    repo.save_workbook_question_index(
        "exam-1",
        "chapter-1",
        "workbook-1",
        [
            WorkbookQuestionIndex(
                question_id="question-1",
                profile_id="profile-1",
                exam_id="exam-1",
                chapter_id="chapter-1",
                workbook_book_id="workbook-1",
                question_type="choice",
                objective=True,
                question_text="1. 选择题 A. 甲 B. 乙 答案: A",
                reference_answer="A",
            )
        ],
    )
    repo.save_exam_difficulty_profile(
        ExamDifficultyProfile(
            difficulty_id="difficulty-1",
            profile_id="profile-1",
            exam_id="exam-1",
            overall_difficulty="hard",
            question_type_distribution={"choice": 50.0, "essay": 50.0},
            recommended_question_count={"chapter-1": 8},
        )
    )
    repo.save_exam_conversation_state(
        ExamConversationState(
            state_id="state-1",
            profile_id="profile-1",
            exam_id="exam-1",
            conversation_id="conv-1",
            status="waiting_answer",
            session_id="session-1",
            chapter_id="chapter-1",
            active_item_id="question-1",
            pending_actions=[{"intent": "submit_practice_answer"}],
        )
    )
    repo.append_exam_conversation_event(
        ExamConversationEvent(
            event_id="event-1",
            profile_id="profile-1",
            exam_id="exam-1",
            conversation_id="conv-1",
            event_type="intent_received",
            payload={"intent": "start_chapter_practice"},
        )
    )

    reloaded = ExamModeRepository(base_repo)

    assert reloaded.get_exam_profile("exam-1").name == "Exam"
    assert reloaded.list_chapter_plans("exam-1")[0].chapter_id == "chapter-1"
    assert reloaded.list_chapter_plans("exam-1")[0].planning_mode == "llm_rag"
    assert reloaded.list_chapter_plans("exam-1")[0].source_toc_nodes[0]["title"] == "Chapter 1"
    assert reloaded.list_chapter_plans("exam-1")[0].syllabus_refs
    assert reloaded.list_anki_card_drafts("exam-1", "chapter-1")[0].front == "Q"
    assert reloaded.list_anki_export_batches("exam-1", "chapter-1")[0].card_count_exported == 1
    assert reloaded.list_external_practice_runs("exam-1", "chapter-1")[0].run_id == "run-1"
    assert reloaded.list_workbook_question_index("exam-1", "chapter-1", "workbook-1")[0].objective is True
    assert reloaded.get_exam_difficulty_profile("exam-1").overall_difficulty == "hard"
    assert reloaded.get_exam_conversation_state("exam-1", "conv-1").status == "waiting_answer"
    assert reloaded.list_exam_conversation_events("exam-1", "conv-1")[0].event_type == "intent_received"

    bundle = reloaded.export_exam_bundle("exam-1")
    target_base = SimpleNamespace(data_path=str(tmp_path / "target"), profile_id="profile-2", get_profile_id=lambda: "profile-2")
    target = ExamModeRepository(target_base)
    imported_exam_id = target.import_exam_bundle(bundle)

    assert imported_exam_id == "exam-1"
    assert target.get_exam_profile("exam-1").profile_id == "profile-2"
    assert target.list_chapter_plans("exam-1")[0].chapter_id == "chapter-1"
    assert target.list_chapter_plans("exam-1")[0].planning_mode == "llm_rag"
    assert target.list_external_practice_runs("exam-1", "chapter-1")[0].profile_id == "profile-2"
    assert target.get_exam_difficulty_profile("exam-1").profile_id == "profile-2"
    assert target.get_exam_conversation_state("exam-1", "conv-1").profile_id == "profile-2"
    assert target.list_exam_conversation_events("exam-1", "conv-1")[0].profile_id == "profile-2"


def test_exam_mode_repository_delete_exam_data_removes_related_rows(tmp_path):
    base_repo = SimpleNamespace(data_path=str(tmp_path), profile_id="profile-1", get_profile_id=lambda: "profile-1")
    repo = ExamModeRepository(base_repo)

    repo.save_exam_profile(ExamProfile(exam_id="exam-1", profile_id="profile-1", main_book_id="book-1", name="Exam"))
    repo.save_chapter_plans("exam-1", [ExamChapterPlan(chapter_id="chapter-1", exam_id="exam-1", title="Chapter 1")])
    repo.save_book_binding(BookExamBinding(binding_id="binding-1", exam_id="exam-1", main_book_id="book-1", workbook_book_id="workbook-1"))
    repo.save_practice_session(PracticeSession(session_id="session-1", exam_id="exam-1", chapter_id="chapter-1"))
    repo.save_practice_items("session-1", [PracticeItem(item_id="item-1", session_id="session-1", question_text="Q")])
    repo.save_mastery_record(MasteryRecord(exam_id="exam-1", chapter_id="chapter-1", status="weak"))
    repo.save_mistake_record(MistakeRecord(mistake_id="mistake-1", exam_id="exam-1", chapter_id="chapter-1", session_id="session-1"))
    repo.save_anki_card_drafts("exam-1", "chapter-1", [AnkiCardDraft(draft_id="draft-1", exam_id="exam-1", chapter_id="chapter-1", front="Q", back="A")])
    repo.save_anki_export_batch(AnkiExportBatch(batch_id="batch-1", profile_id="profile-1", exam_id="exam-1", chapter_id="chapter-1"))
    repo.save_external_practice_run(ExternalPracticeRun(run_id="run-1", profile_id="profile-1", exam_id="exam-1", chapter_id="chapter-1"))
    repo.save_workbook_question_index("exam-1", "chapter-1", "workbook-1", [WorkbookQuestionIndex(question_id="question-1", exam_id="exam-1", chapter_id="chapter-1", workbook_book_id="workbook-1")])
    repo.save_exam_difficulty_profile(ExamDifficultyProfile(difficulty_id="difficulty-1", profile_id="profile-1", exam_id="exam-1"))
    repo.save_exam_conversation_state(ExamConversationState(state_id="state-1", profile_id="profile-1", exam_id="exam-1", conversation_id="conv-1"))
    repo.append_exam_conversation_event(ExamConversationEvent(event_id="event-1", profile_id="profile-1", exam_id="exam-1", conversation_id="conv-1"))

    counts = repo.delete_exam_data("exam-1")

    assert counts["exam_profiles"] == 1
    assert counts["chapter_plans"] == 1
    assert counts["book_bindings"] == 1
    assert counts["practice_sessions"] == 1
    assert counts["practice_items"] == 1
    assert counts["mastery_records"] == 1
    assert counts["mistake_records"] == 1
    assert counts["anki_card_drafts"] == 1
    assert counts["anki_export_batches"] == 1
    assert counts["external_practice_runs"] == 1
    assert counts["workbook_question_index"] == 1
    assert counts["exam_difficulty_profiles"] == 1
    assert counts["exam_conversation_states"] == 1
    assert counts["exam_conversation_events"] == 1
    assert repo.get_exam_profile("exam-1") is None
    assert repo.list_chapter_plans("exam-1") == []
    assert repo.list_practice_sessions("exam-1") == []
    assert repo.list_practice_items("session-1") == []


def test_exam_mode_repository_delete_workbook_data_for_book_keeps_profile(tmp_path):
    base_repo = SimpleNamespace(data_path=str(tmp_path), profile_id="profile-1", get_profile_id=lambda: "profile-1")
    repo = ExamModeRepository(base_repo)

    repo.save_exam_profile(ExamProfile(exam_id="exam-1", profile_id="profile-1", main_book_id="book-1", name="Exam"))
    repo.save_book_binding(BookExamBinding(binding_id="binding-1", exam_id="exam-1", main_book_id="book-1", workbook_book_id="workbook-1"))
    repo.save_workbook_question_index("exam-1", "chapter-1", "workbook-1", [WorkbookQuestionIndex(question_id="question-1", exam_id="exam-1", chapter_id="chapter-1", workbook_book_id="workbook-1")])

    counts = repo.delete_workbook_data_for_book("workbook-1", exam_ids={"exam-1"})

    assert counts == {"book_bindings": 1, "workbook_question_index": 1}
    assert repo.get_exam_profile("exam-1") is not None
    assert repo.list_book_bindings("exam-1") == []
    assert repo.list_workbook_question_index("exam-1", workbook_book_id="workbook-1", status=None) == []
