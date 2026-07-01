from types import SimpleNamespace

from slicead.application.exam.anki_export_service import AnkiExportService
from slicead.application.exam.exam_mode_service import ExamModeService
from slicead.data.exam_mode_repository import ExamModeRepository
from slicead.domain.models import ExamAnalysisResult, ExamChapterPlan, PracticeItem, QuestionTypeSpec


class FakeLibraryRepository:
    def __init__(self, data_path):
        self.data_path = str(data_path)
        self.profile_id = "profile-1"
        self._book_paths = {
            "book-main": "main.pdf",
            "book-workbook": "workbook.pdf",
            "book-syllabus": "syllabus.pdf",
            "book-paper": "paper.pdf",
        }
        self._books = {
            path: SimpleNamespace(book_id=book_id, custom_title="", related_book_ids=[])
            for book_id, path in self._book_paths.items()
            if path
        }

    def get_profile_id(self):
        return self.profile_id

    def book_id_to_filepath(self, book_id: str):
        return self._book_paths.get(book_id, "")

    def get_book(self, filepath: str):
        return self._books.get(filepath)

    def update_book_related_books(self, filepath: str, related_book_ids, save_immediately: bool = True):
        book = self._books.get(filepath)
        if book is None:
            return False
        book.related_book_ids = list(related_book_ids or [])
        return True

    def get_llm_settings(self):
        return SimpleNamespace(model="test-model")


class FakePdfService:
    def get_toc(self, filepath: str):
        assert filepath == "main.pdf"
        return [[1, "第一章 绪论", 1], [1, "第二章 深入", 4]]

    def get_page_count(self, filepath: str):
        if filepath == "workbook.pdf":
            return 6
        if filepath in {"syllabus.pdf", "paper.pdf"}:
            return 3
        return 5

    def get_page_text(self, filepath: str, page_number: int, max_length: int = 4000):
        if filepath == "main.pdf":
            return "细胞膜的基本骨架是磷脂双分子层。物质跨膜运输包括主动运输和被动运输。"
        if filepath == "syllabus.pdf":
            return "exam syllabus: choice short_answer; scope chapter one and chapter two; score distribution 40/60."
        if filepath == "paper.pdf":
            return "past paper information: essay case analysis appears in chapter one."
        if filepath == "workbook.pdf":
            return "\n".join(
                [
                    "1. 细胞膜的基本骨架是（ ）。答案：磷脂双分子层",
                    "2. 下列属于主动运输特点的是？A. 不耗能 B. 逆浓度梯度 C. 自由扩散 答案：B",
                    "3. 请解释细胞膜的基本骨架？参考答案：磷脂双分子层构成细胞膜的基本骨架。",
                    "4. 判断：主动运输不需要能量。答案：错",
                ]
            )
        return ""


class FakeAnkiGateway:
    def __init__(self):
        self.card_states = {}
        self.fail_cards_info = False

    def fetch_review_snapshot(self, max_items: int = 20):
        return {"ok": True}

    def create_deck(self, deck_name: str):
        return {"ok": True, "deck": deck_name}

    def rename_deck(self, old_name: str, new_name: str):
        return {"ok": True}

    def move_cards(self, card_ids: list[int], target_deck: str):
        return {"ok": True}

    def deck_names(self):
        return ["Default"]

    def model_names(self):
        return ["Basic"]

    def add_notes(self, notes):
        return {"ok": True, "note_ids": [101 + i for i in range(len(notes))], "raw_result": [101 + i for i in range(len(notes))]}

    def find_notes(self, query: str):
        return []

    def notes_info(self, note_ids: list[int]):
        rows = []
        for note_id in note_ids:
            card_id = note_id + 1000
            self.card_states.setdefault(card_id, {"cardId": card_id, "reps": 0, "lapses": 0, "queue": 2, "due": 0, "interval": 0})
            rows.append({"noteId": note_id, "cards": [card_id]})
        return rows

    def cards_info(self, card_ids: list[int]):
        if self.fail_cards_info:
            raise RuntimeError("AnkiConnect unavailable")
        rows = []
        for card_id in card_ids:
            rows.append(dict(self.card_states.setdefault(card_id, {"cardId": card_id, "reps": 0, "lapses": 0, "queue": 2, "due": 0, "interval": 0})))
        return rows

    def open_browser(self, query: str):
        return {"ok": True, "query": query}

    def mark_reviewed(self, card_id: int, *, incorrect: bool = False):
        state = self.card_states.setdefault(card_id, {"cardId": card_id, "reps": 0, "lapses": 0, "queue": 2, "due": 0, "interval": 0})
        state["reps"] = int(state.get("reps", 0) or 0) + 1
        if incorrect:
            state["lapses"] = int(state.get("lapses", 0) or 0) + 1


class FakeExamInitializationLlm:
    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.calls = []

    def analyze_exam_materials_for_initialization(self, profile, book_toc, book_excerpt):
        self.calls.append(
            {
                "exam_id": profile.exam_id,
                "toc_count": len(book_toc),
                "excerpt": book_excerpt,
            }
        )
        if self.fail:
            raise RuntimeError("llm unavailable")
        return ExamAnalysisResult(
            summary="LLM 生成的应试章节计划",
            chapter_plans=[
                ExamChapterPlan(
                    chapter_id="llm_chapter_001",
                    exam_id=profile.exam_id,
                    book_id=profile.main_book_id,
                    title="LLM 第一章",
                    page_start=1,
                    page_end=3,
                    weight_percent=55.0,
                    question_types=["choice", "short_answer"],
                    confidence=0.9,
                    evidence=[{"source_type": "syllabus", "text": "LLM evidence"}],
                    syllabus_refs=[{"source_type": "syllabus", "text": "LLM evidence"}],
                    planning_mode="llm_initialization",
                )
            ],
            question_types=[
                QuestionTypeSpec(type="choice", label="选择题", score_percent=40.0, grading_mode="objective_auto", objective=True),
                QuestionTypeSpec(type="short_answer", label="简答题", score_percent=60.0, grading_mode="llm_rubric", objective=False),
            ],
            warnings=[],
            confidence=0.9,
        )


def _service(tmp_path, *, llm_service=None):
    library = FakeLibraryRepository(tmp_path)
    exam_repo = ExamModeRepository(library)
    gateway = FakeAnkiGateway()
    anki_export = AnkiExportService(gateway=gateway, profile_id=library.profile_id)
    service = ExamModeService(
        library,
        exam_repository=exam_repo,
        anki_export_service=anki_export,
        pdf_service=FakePdfService(),
        llm_service=llm_service,
    )
    service.fake_anki_gateway = gateway
    return service


def _initialized_anki_export(service, *, card_count: int = 2):
    profile = service.create_exam_profile(
        "book-main",
        "期末考试",
        "覆盖第一章和第二章",
        syllabus_text="第一章 绪论为重点；题型包含填空题和简答题",
    )
    analysis = service.initialize_exam_profile(profile.exam_id)
    profile = service.confirm_chapter_plan(profile.exam_id, analysis.chapter_plans)
    chapter_id = analysis.chapter_plans[0].chapter_id
    preview = service.preview_chapter_anki_export(profile.exam_id, chapter_id, card_count=card_count)
    export_result = service.confirm_chapter_anki_export(
        profile.exam_id,
        chapter_id,
        preview.cards,
        preview.deck_name,
    )
    return profile, analysis, export_result


def test_initialize_exam_profile_uses_llm_when_available(tmp_path):
    llm = FakeExamInitializationLlm()
    service = _service(tmp_path, llm_service=llm)

    profile = service.create_exam_profile(
        "book-main",
        "期末考试",
        "覆盖第一章和第二章",
        syllabus_text="选择题和简答题",
    )
    analysis = service.initialize_exam_profile(profile.exam_id)

    assert len(llm.calls) == 1
    assert analysis.summary == "LLM 生成的应试章节计划"
    assert analysis.chapter_plans[0].title == "LLM 第一章"
    assert analysis.chapter_plans[0].planning_mode == "llm_initialization"
    assert service.list_chapter_plans(profile.exam_id)[0].planning_mode == "llm_initialization"


def test_initialize_exam_profile_falls_back_when_llm_fails(tmp_path):
    llm = FakeExamInitializationLlm(fail=True)
    service = _service(tmp_path, llm_service=llm)

    profile = service.create_exam_profile(
        "book-main",
        "期末考试",
        "覆盖第一章和第二章",
        syllabus_text="第一章和第二章都是范围",
    )
    analysis = service.initialize_exam_profile(profile.exam_id)

    assert len(llm.calls) == 1
    assert analysis.chapter_plans
    assert analysis.chapter_plans[0].planning_mode != "llm_initialization"
    assert any("LLM 初始化失败" in warning for warning in analysis.warnings)


def test_exam_mode_mvp_flow_creates_practice_and_anki_export(tmp_path):
    service = _service(tmp_path)

    profile = service.create_exam_profile(
        "book-main",
        "期末考试",
        "覆盖全书",
        syllabus_text="第一章 绪论为重点",
        question_type_text="填空题、选择题、简答题和论述题",
        past_paper_text="第一章 绪论 综合论述题 20分；选择题 10分；请分析细胞膜的基本骨架和主动运输。",
    )
    analysis = service.initialize_exam_profile(profile.exam_id)

    assert len(analysis.chapter_plans) == 2
    active_profile = service.confirm_chapter_plan(profile.exam_id, analysis.chapter_plans)
    assert active_profile.status == "active"
    assert service.list_mastery_records(profile.exam_id)[0].status == "unknown"
    difficulty = service.get_exam_difficulty_profile(profile.exam_id)
    assert difficulty is not None
    assert difficulty.overall_difficulty in {"normal", "hard"}
    assert service.recommended_practice_count(profile.exam_id, analysis.chapter_plans[0].chapter_id, default=5) >= 5

    binding = service.bind_workbook(profile.exam_id, "book-workbook")
    assert binding.workbook_book_id == "book-workbook"
    recommendations = service.recommend_feedback_tools(profile.exam_id)
    assert {item.tool_id for item in recommendations} >= {"anki", "workbook", "internal_practice"}
    assert next(item for item in recommendations if item.tool_id == "workbook").status == "configured"
    indexed_questions = service.build_workbook_question_index(profile.exam_id, workbook_book_id="book-workbook", chapter_id=analysis.chapter_plans[0].chapter_id)
    assert indexed_questions
    assert any(item.objective for item in indexed_questions)
    assert {item.question_type for item in indexed_questions} >= {"choice", "blank"}
    assert all(item.source_page and item.source_excerpt for item in indexed_questions)
    assert all(item.rubric for item in indexed_questions)
    assert all(item.locator_text for item in indexed_questions)
    assert any(not item.requires_confirmation for item in indexed_questions)

    session = service.start_practice_session(profile.exam_id, analysis.chapter_plans[0].chapter_id, target_question_count=2)
    assert session.source_mode == "workbook"
    items = service.generate_or_select_practice_items(session.session_id)
    assert len(items) == 2
    assert items[0].source_book_id == "book-workbook"
    assert any(item.question_type in {"choice", "blank", "judgement"} for item in items)
    assert all(item.rubric for item in items)
    assert all(item.source_excerpt for item in items)

    graded = service.submit_practice_answer(session.session_id, items[0].item_id, "")
    assert graded.status == "mistake"
    assert service.list_mistakes(profile.exam_id, analysis.chapter_plans[0].chapter_id)

    evaluation = service.finish_practice_session(session.session_id)
    assert evaluation.suggested_mastery_status == "weak"
    mastery = next(
        item for item in service.list_mastery_records(profile.exam_id)
        if item.chapter_id == analysis.chapter_plans[0].chapter_id
    )
    assert mastery.practice_count == 1
    sessions = service.list_practice_sessions(profile.exam_id, analysis.chapter_plans[0].chapter_id)
    assert sessions[0].session_id == session.session_id

    preview = service.preview_chapter_anki_export(profile.exam_id, analysis.chapter_plans[0].chapter_id, card_count=2)
    assert len(preview.cards) == 2
    assert preview.deck_name.startswith("Slicead::")
    assert preview.cards[0].difficulty in {"normal", "hard"}

    export_result = service.confirm_chapter_anki_export(
        profile.exam_id,
        analysis.chapter_plans[0].chapter_id,
        preview.cards,
        preview.deck_name,
    )
    assert export_result.ok is True
    assert export_result.batch.card_count_exported == 2
    assert service.list_anki_export_batches(profile.exam_id, analysis.chapter_plans[0].chapter_id)

    run = service.start_anki_practice_run(profile.exam_id, analysis.chapter_plans[0].chapter_id)
    assert run.status == "running"
    assert run.target_card_count == 2
    service.fake_anki_gateway.mark_reviewed(export_result.batch.card_ids[0])
    refreshed = service.refresh_anki_practice_run(run.run_id)
    assert refreshed.reviewed_card_count == 1
    assert refreshed.correct_count == 1
    assert refreshed.accuracy_rate == 1.0

    service.fake_anki_gateway.mark_reviewed(export_result.batch.card_ids[1], incorrect=True)
    finished = service.finish_anki_practice_run(run.run_id)
    assert finished.status == "completed"
    assert finished.reviewed_card_count == 2
    assert finished.correct_count == 1
    assert finished.incorrect_count == 1
    anki_mistakes = [
        item for item in service.list_mistakes(profile.exam_id, analysis.chapter_plans[0].chapter_id)
        if item.session_id == finished.session_id and item.question_type == "anki"
    ]
    assert len(anki_mistakes) == 1
    assert anki_mistakes[0].item_id.endswith(str(export_result.batch.card_ids[1]))
    assert anki_mistakes[0].reference_answer

    external_runs = service.list_external_practice_runs(profile.exam_id, analysis.chapter_plans[0].chapter_id)
    assert external_runs[0].run_id == run.run_id
    anki_sessions = [
        item for item in service.list_practice_sessions(profile.exam_id, analysis.chapter_plans[0].chapter_id)
        if item.source_mode == "anki_export"
    ]
    assert anki_sessions

    path_plan = service.build_learning_path_plan(profile.exam_id, horizon_days=5, daily_task_limit=2)
    assert path_plan.days
    assert path_plan.days[0].tasks
    assert path_plan.days[0].tasks[0].chapter_id in {item.chapter_id for item in analysis.chapter_plans}
    assert path_plan.days[0].tasks[0].target_question_count >= 1
    assert path_plan.days[0].tasks[0].question_types
    assert "推荐题型" in path_plan.days[0].tasks[0].reason
    assert path_plan.days[0].tasks[0].source_detail

    sync_status = service.get_exam_sync_status(profile.exam_id)
    assert sync_status.ok is True
    assert sync_status.data_counts["mistake_records"] >= 1
    service.library_repository._book_paths["book-workbook"] = ""
    missing_status = service.get_exam_sync_status(profile.exam_id)
    assert missing_status.ok is False
    assert missing_status.missing_workbook_book_ids == ["book-workbook"]
    service.library_repository._book_paths["book-workbook"] = "workbook.pdf"

    bundle = service.export_exam_sync_bundle(profile.exam_id)
    assert bundle["migration"]["required_book_ids"]
    assert bundle["migration"]["data_counts"]["anki_export_batches"] >= 1
    imported_library = FakeLibraryRepository(tmp_path / "imported")
    imported_library.profile_id = "profile-2"
    imported_repo = ExamModeRepository(imported_library)
    imported_service = ExamModeService(
        imported_library,
        exam_repository=imported_repo,
        anki_export_service=AnkiExportService(gateway=FakeAnkiGateway(), profile_id=imported_library.profile_id),
        pdf_service=FakePdfService(),
    )
    imported_exam_id = imported_service.import_exam_sync_bundle(bundle)
    imported_profile = imported_service.repository.get_exam_profile(imported_exam_id)
    assert imported_profile.profile_id == "profile-2"
    assert imported_service.list_mistakes(imported_exam_id)
    assert imported_service.list_anki_export_batches(imported_exam_id, analysis.chapter_plans[0].chapter_id)


def test_anki_refresh_auto_completes_and_records_external_mistakes(tmp_path):
    service = _service(tmp_path)
    profile, analysis, export_result = _initialized_anki_export(service, card_count=2)
    chapter_id = analysis.chapter_plans[0].chapter_id

    run = service.start_anki_practice_run(profile.exam_id, chapter_id)
    service.fake_anki_gateway.mark_reviewed(export_result.batch.card_ids[0])
    service.fake_anki_gateway.mark_reviewed(export_result.batch.card_ids[1], incorrect=True)

    refreshed = service.refresh_anki_practice_run(run.run_id, auto_complete=True)

    assert refreshed.status == "completed"
    assert refreshed.session_id
    assert refreshed.reviewed_card_count == 2
    assert refreshed.incorrect_count == 1
    mistakes = [
        item for item in service.list_mistakes(profile.exam_id, chapter_id)
        if item.session_id == refreshed.session_id and item.question_type == "anki"
    ]
    assert len(mistakes) == 1
    assert mistakes[0].question_text
    assert mistakes[0].reference_answer
    mastery = next(item for item in service.list_mastery_records(profile.exam_id) if item.chapter_id == chapter_id)
    assert mastery.practice_count == 1
    assert mastery.mistake_count == 1


def test_anki_refresh_preserves_run_on_disconnect_and_recovers(tmp_path):
    service = _service(tmp_path)
    profile, analysis, export_result = _initialized_anki_export(service, card_count=1)
    chapter_id = analysis.chapter_plans[0].chapter_id

    run = service.start_anki_practice_run(profile.exam_id, chapter_id)
    service.fake_anki_gateway.fail_cards_info = True
    disconnected = service.refresh_anki_practice_run(run.run_id, auto_complete=True)

    assert disconnected.status == "running"
    assert disconnected.connection_status == "disconnected"
    assert "稍后刷新恢复同步" in disconnected.message

    service.fake_anki_gateway.fail_cards_info = False
    service.fake_anki_gateway.mark_reviewed(export_result.batch.card_ids[0])
    recovered = service.refresh_anki_practice_run(run.run_id, auto_complete=True)

    assert recovered.status == "completed"
    assert recovered.connection_status == "connected"
    assert recovered.session_id


def test_exam_mode_service_formats_initialization_message_and_checks_anki(tmp_path):
    service = _service(tmp_path)
    profile = service.create_exam_profile(
        "book-main",
        "期末考试",
        "覆盖全书",
        syllabus_text="第一章 绪论为重点；题型包含填空题和简答题",
        past_paper_text="第一章 绪论常考",
    )
    analysis = service.initialize_exam_profile(profile.exam_id)

    message = service.build_initialization_assistant_message(
        profile.exam_id,
        analysis.chapter_plans,
        analysis.warnings,
    )
    connectivity = service.check_anki_connectivity()

    assert "已完成应试档案初始化" in message
    assert "| 章节 | 分值权重 | 掌握度 | 置信度 | 依据 |" in message
    assert "章节掌握度快照" in message
    assert "第一章 绪论" in message
    assert "建议启用的反馈工具" in message
    assert connectivity["ok"] is True
    assert connectivity["deck_count"] == 1

    archived = service.archive_exam_profile(profile.exam_id)
    assert archived.status == "archived"
    restored = service.archive_exam_profile(profile.exam_id, archived=False)
    assert restored.status == "active"


def test_exam_session_overview_resolves_active_main_and_bound_workbook(tmp_path):
    service = _service(tmp_path)
    profile = service.create_exam_profile(
        "book-main",
        "期末考试",
        "覆盖全书",
        syllabus_text="第一章 绪论为重点",
        past_paper_text="第一章 绪论常考",
        syllabus_book_ids=["book-syllabus"],
        past_paper_book_ids=["book-paper"],
    )
    analysis = service.initialize_exam_profile(profile.exam_id)
    active_profile = service.confirm_chapter_plan(profile.exam_id, analysis.chapter_plans)
    service.bind_workbook(active_profile.exam_id, "book-workbook", notes="同步练习")

    main_overview = service.build_exam_session_overview("book-main", conversation_id="conv-1")
    workbook_overview = service.build_exam_session_overview("book-workbook", conversation_id="conv-2")

    assert main_overview["ok"] is True
    assert main_overview["exam_id"] == active_profile.exam_id
    assert main_overview["context"]["current_book"]["role"] == "main_textbook"
    assert main_overview["context"]["conversation_id"] == "conv-1"
    assert main_overview["context"]["chapter_plans"]
    assert main_overview["context"]["chapter_plans"][0]["planning_mode"]
    assert main_overview["context"]["workbook_status"]["binding_count"] == 1
    assert main_overview["context"]["mistake_summary"]["total_count"] == 0
    assert main_overview["context"]["recent_practice"]["recent_sessions"] == []
    assert main_overview["context"]["reference_materials"]["syllabus_book_ids"] == ["book-syllabus"]
    assert "latest_run" in main_overview["context"]["anki"]
    assert "应试会话状态" in main_overview["message"]
    assert "绑定习题分册" in main_overview["message"]
    assert "Anki" in main_overview["message"]
    assert workbook_overview["ok"] is True
    assert workbook_overview["exam_id"] == active_profile.exam_id
    assert workbook_overview["context"]["current_book"]["role"] == "workbook"
    assert workbook_overview["context"]["main_textbook"]["book_id"] == "book-main"


def test_reset_exam_data_for_main_book_removes_profile_and_restarts_initialization(tmp_path):
    service = _service(tmp_path)
    profile = service.create_exam_profile(
        "book-main",
        "Final Exam",
        "full book",
        syllabus_text="chapter one",
    )
    analysis = service.initialize_exam_profile(profile.exam_id)
    service.confirm_chapter_plan(profile.exam_id, analysis.chapter_plans)
    service.bind_workbook(profile.exam_id, "book-workbook")
    chapter_id = analysis.chapter_plans[0].chapter_id
    session = service.start_practice_session(profile.exam_id, chapter_id, source_mode="generated", target_question_count=1)
    service.repository.save_practice_items(session.session_id, [PracticeItem(session_id=session.session_id, question_text="Q")])

    result = service.reset_exam_data_for_book("book-main")

    assert result["ok"] is True
    assert result["reset"] is True
    assert result["main_exam_ids"] == [profile.exam_id]
    assert result["counts"]["exam_profiles"] == 1
    assert result["counts"]["practice_sessions"] == 1
    assert result["counts"]["practice_items"] == 1
    assert service.list_exam_profiles_for_book("book-main") == []
    assert service.repository.list_chapter_plans(profile.exam_id) == []
    assert service.repository.list_book_bindings(profile.exam_id) == []
    assert service.build_exam_session_overview("book-main")["ok"] is False


def test_reset_exam_data_for_workbook_keeps_main_profile_but_removes_binding(tmp_path):
    service = _service(tmp_path)
    profile = service.create_exam_profile(
        "book-main",
        "Final Exam",
        "full book",
        syllabus_text="chapter one",
    )
    analysis = service.initialize_exam_profile(profile.exam_id)
    service.confirm_chapter_plan(profile.exam_id, analysis.chapter_plans)
    service.bind_workbook(profile.exam_id, "book-workbook")
    chapter_id = analysis.chapter_plans[0].chapter_id
    service.build_workbook_question_index(profile.exam_id, workbook_book_id="book-workbook", chapter_id=chapter_id)

    result = service.reset_exam_data_for_book("book-workbook")

    assert result["ok"] is True
    assert result["reset"] is True
    assert result["main_exam_ids"] == []
    assert result["workbook_exam_ids"] == [profile.exam_id]
    assert service.repository.get_exam_profile(profile.exam_id) is not None
    assert service.repository.list_book_bindings(profile.exam_id) == []
    assert service.repository.list_workbook_question_index(profile.exam_id, workbook_book_id="book-workbook", status=None) == []
    assert service.build_exam_session_overview("book-main")["ok"] is True
    assert service.build_exam_session_overview("book-workbook")["ok"] is False


def test_legacy_chapter_plan_is_marked_for_upgrade_in_overview_and_bundle(tmp_path):
    service = _service(tmp_path)
    profile = service.create_exam_profile(
        "book-main",
        "旧版考试",
        "旧档案兼容",
    )
    legacy_plan = ExamChapterPlan(
        chapter_id="legacy-1",
        exam_id=profile.exam_id,
        book_id=profile.main_book_id,
        title="目录第一章",
        page_start=1,
        page_end=20,
        weight_percent=100.0,
        confidence=0.85,
        planning_mode="legacy",
        source_toc_nodes=[{"title": "目录第一章", "page": 1}],
    )
    service.confirm_chapter_plan(profile.exam_id, [legacy_plan])

    overview = service.build_exam_session_overview("book-main", conversation_id="conv-legacy")
    migration = overview["context"]["chapter_plan_migration"]
    reloaded_plan = service.list_chapter_plans(profile.exam_id)[0]
    sync_status = service.get_exam_sync_status(profile.exam_id)
    bundle = service.export_exam_sync_bundle(profile.exam_id)

    assert migration["needs_upgrade"] is True
    assert migration["legacy_count"] == 1
    assert migration["low_confidence_count"] == 1
    assert reloaded_plan.low_confidence_reason
    assert reloaded_plan.confidence < 0.6
    assert "重新生成考试章节计划" in overview["message"]
    assert any("考试章节计划" in item for item in sync_status.warnings)
    assert bundle["migration"]["chapter_plan_migration"]["needs_upgrade"] is True


def test_mastery_snapshot_includes_recent_practice_and_dialog_actions(tmp_path):
    service = _service(tmp_path)
    profile = service.create_exam_profile(
        "book-main",
        "期末考试",
        "覆盖全书",
        syllabus_text="第一章为重点，题型包含填空题和简答题",
        question_type_text="blank choice short_answer essay",
    )
    analysis = service.initialize_exam_profile(profile.exam_id)
    service.confirm_chapter_plan(profile.exam_id, analysis.chapter_plans)
    service.bind_workbook(profile.exam_id, "book-workbook")
    service.build_workbook_question_index(
        profile.exam_id,
        workbook_book_id="book-workbook",
        chapter_id=analysis.chapter_plans[0].chapter_id,
    )

    chapter_id = analysis.chapter_plans[0].chapter_id
    session = service.start_practice_session(profile.exam_id, chapter_id, source_mode="generated", target_question_count=1)
    item = PracticeItem(
        session_id=session.session_id,
        question_type="short_answer",
        question_text="请说明细胞膜的基本骨架。",
        reference_answer="磷脂双分子层。",
        rubric=[{"point": "磷脂双分子层", "score": 1.0}],
        source_book_id="book-main",
        source_page=1,
        source_excerpt="细胞膜的基本骨架是磷脂双分子层。",
        score_total=1.0,
    )
    service.repository.save_practice_items(session.session_id, [item])
    service.submit_practice_answer(session.session_id, item.item_id, "")
    service.finish_practice_session(session.session_id)

    snapshot = service.build_mastery_snapshot(profile.exam_id)
    chapter = next(item for item in snapshot["chapters"] if item["chapter_id"] == chapter_id)

    assert snapshot["summary"]["chapter_count"] == len(analysis.chapter_plans)
    assert snapshot["summary"]["open_mistake_count"] == 1
    assert chapter["recent_practice"]["session_id"] == session.session_id
    assert chapter["open_mistake_count"] == 1
    assert chapter["suggested_action"]["intent"] in {"review_mistakes", "start_chapter_practice"}
    assert {item["intent"] for item in chapter["available_actions"]} >= {
        "start_chapter_practice",
        "open_workbook_question",
        "review_mistakes",
    }
    assert snapshot["pending_actions"]
    assert {item["tool_id"] for item in snapshot["feedback_tools"]} >= {"anki", "workbook", "internal_practice"}

    message = service.build_mastery_snapshot_message(profile.exam_id)
    overview = service.build_exam_session_overview("book-main", conversation_id="conv-1")

    assert "章节掌握度快照" in message
    assert "建议动作" in message
    assert overview["context"]["mastery_snapshot"]["summary"]["chapter_count"] == len(analysis.chapter_plans)
    assert "章节掌握度快照" in overview["message"]


def test_conversation_workbook_practice_records_state_events_and_mastery(tmp_path):
    service = _service(tmp_path)
    profile = service.create_exam_profile(
        "book-main",
        "期末考试",
        "覆盖全书",
        syllabus_text="第一章为重点，题型包含简答题和论述题",
        question_type_text="short_answer essay",
    )
    analysis = service.initialize_exam_profile(profile.exam_id)
    service.confirm_chapter_plan(profile.exam_id, analysis.chapter_plans)
    service.bind_workbook(profile.exam_id, "book-workbook")
    chapter_id = analysis.chapter_plans[0].chapter_id

    opened = service.select_workbook_question_in_conversation(
        profile.exam_id,
        chapter_id,
        conversation_id="conv-practice",
    )

    assert opened["ok"] is True
    assert opened["conversation_state"]["status"] == "waiting_answer"
    assert opened["conversation_state"]["conversation_id"] == "conv-practice"
    assert opened["open_action"]["type"] == "open_exam_source_page"
    assert opened["question"]["workbook_book_id"] == "book-workbook"

    graded = service.submit_conversation_practice_answer(
        exam_id=profile.exam_id,
        conversation_id="conv-practice",
        user_answer="",
    )

    assert graded["ok"] is True
    assert graded["graded_item"]["status"] == "mistake"
    assert graded["conversation_state"]["status"] == "summarizing"

    finished = service.finish_conversation_practice_session(
        exam_id=profile.exam_id,
        conversation_id="conv-practice",
    )

    assert finished["ok"] is True
    assert "章节掌握度快照" in finished["mastery_snapshot_message"]
    assert finished["conversation_state"]["status"] == "idle"
    assert service.list_mistakes(profile.exam_id, chapter_id, status="open")
    event_types = [
        item.event_type
        for item in service.list_exam_conversation_events(profile.exam_id, "conv-practice")
    ]
    assert event_types == [
        "workbook_question_opened",
        "answer_submitted",
        "item_graded",
        "session_finished",
        "mastery_updated",
    ]


def test_conversation_anki_tool_writes_deck_and_creates_run(tmp_path):
    service = _service(tmp_path)
    profile = service.create_exam_profile(
        "book-main",
        "期末考试",
        "覆盖全书",
        syllabus_text="第一章为重点，题型包含填空题和选择题",
        question_type_text="blank choice",
    )
    analysis = service.initialize_exam_profile(profile.exam_id)
    service.confirm_chapter_plan(profile.exam_id, analysis.chapter_plans)
    chapter_id = analysis.chapter_plans[0].chapter_id

    result = service.write_anki_practice_deck_in_conversation(
        profile.exam_id,
        chapter_id,
        conversation_id="conv-anki",
        card_count=2,
    )

    assert result["ok"] is True
    assert result["batch"]["card_count_exported"] == 2
    assert result["run"]["run_id"]
    assert result["conversation_state"]["status"] == "waiting_anki"
    assert result["open_action"]["type"] == "open_anki_deck"
    assert result["pending_actions"]
    assert service.list_exam_conversation_events(profile.exam_id, "conv-anki")[-1].event_type == "anki_deck_written"


def test_exam_sync_status_tracks_reference_books_and_rebinds_missing_sources(tmp_path):
    service = _service(tmp_path)
    profile = service.create_exam_profile(
        "book-main",
        "期末考试",
        "考试日期：2099-06-01",
        syllabus_book_ids=["book-syllabus"],
        past_paper_book_ids=["book-paper"],
    )
    analysis = service.initialize_exam_profile(profile.exam_id)
    service.confirm_chapter_plan(profile.exam_id, analysis.chapter_plans)
    service.bind_workbook(profile.exam_id, "book-workbook")

    service.library_repository._book_paths["book-syllabus"] = ""
    service.library_repository._book_paths["book-workbook"] = ""
    status = service.get_exam_sync_status(profile.exam_id)

    assert status.ok is False
    assert status.missing_reference_book_ids == ["book-syllabus"]
    assert status.missing_workbook_book_ids == ["book-workbook"]
    assert any("参考书籍" in item for item in status.warnings)

    service.library_repository._book_paths["book-syllabus-new"] = "syllabus-new.pdf"
    service.library_repository._book_paths["book-workbook-new"] = "workbook-new.pdf"
    service.library_repository._books["syllabus-new.pdf"] = SimpleNamespace(book_id="book-syllabus-new", custom_title="", related_book_ids=[])
    service.library_repository._books["workbook-new.pdf"] = SimpleNamespace(book_id="book-workbook-new", custom_title="", related_book_ids=[])

    service.rebind_exam_book_reference(profile.exam_id, "book-syllabus", "book-syllabus-new")
    rebound_status = service.rebind_exam_book_reference(profile.exam_id, "book-workbook", "book-workbook-new")

    rebound_profile = service.repository.get_exam_profile(profile.exam_id)
    bindings = service.repository.list_book_bindings(profile.exam_id)
    assert rebound_profile.syllabus_book_ids == ["book-syllabus-new"]
    assert bindings[0].workbook_book_id == "book-workbook-new"
    assert rebound_status.missing_reference_book_ids == []
    assert rebound_status.missing_workbook_book_ids == []


def test_subjective_practice_answer_uses_rubric_feedback(tmp_path):
    service = _service(tmp_path)
    profile = service.create_exam_profile(
        "book-main",
        "期末考试",
        "覆盖全书",
        syllabus_text="简答题和论述题为主",
    )
    analysis = service.initialize_exam_profile(profile.exam_id)
    service.confirm_chapter_plan(profile.exam_id, analysis.chapter_plans)
    chapter_id = analysis.chapter_plans[0].chapter_id
    session = service.start_practice_session(profile.exam_id, chapter_id, source_mode="generated", target_question_count=1)
    item = PracticeItem(
        session_id=session.session_id,
        question_type="short_answer",
        question_text="请说明细胞膜的基本骨架和主动运输特点。",
        reference_answer="磷脂双分子层；主动运输需要能量",
        rubric=[
            {"point": "磷脂双分子层", "score": 1.0},
            {"point": "主动运输需要能量", "score": 1.0},
        ],
        source_book_id="book-main",
        source_page=1,
        source_excerpt="细胞膜的基本骨架是磷脂双分子层。物质跨膜运输包括主动运输。",
        score_total=2.0,
    )
    service.repository.save_practice_items(session.session_id, [item])

    graded = service.submit_practice_answer(session.session_id, item.item_id, "细胞膜的基本骨架是磷脂双分子层。")

    assert graded.score_obtained == 1.0
    assert graded.score_total == 2.0
    assert graded.status == "mistake"
    assert "命中评分点" in graded.feedback
    assert "缺失评分点" in graded.feedback
    mistakes = service.list_mistakes(profile.exam_id, chapter_id)
    assert mistakes
    assert "主动运输需要能量" in mistakes[0].error_reason


def test_exam_profile_imported_books_join_related_rag_scope_and_runtime_context(tmp_path):
    service = _service(tmp_path)

    profile = service.create_exam_profile(
        "book-main",
        "Final Exam",
        "Use imported material when planning.",
        syllabus_book_ids=["book-syllabus", "book-main", "book-syllabus"],
        past_paper_book_ids=["book-paper"],
    )

    assert profile.syllabus_book_ids == ["book-syllabus"]
    assert profile.past_paper_book_ids == ["book-paper"]
    assert service.library_repository.get_book("main.pdf").related_book_ids == ["book-syllabus", "book-paper"]

    analysis = service.initialize_exam_profile(profile.exam_id)

    detected_types = {item.type for item in analysis.question_types}
    assert {"choice", "short_answer"} <= detected_types
    assert all("past paper" not in warning.lower() for warning in analysis.warnings)


def test_update_exam_profile_edits_info_and_reference_books(tmp_path):
    service = _service(tmp_path)
    profile = service.create_exam_profile(
        "book-main",
        "Draft Exam",
        "old summary",
        syllabus_book_ids=["book-syllabus"],
    )

    updated = service.update_exam_profile(
        profile.exam_id,
        name="Updated Exam",
        exam_summary="new summary",
        syllabus_text="choice questions, chapter one",
        past_paper_text="optional paper notes",
        syllabus_book_ids=["book-paper", "book-main", "book-paper"],
        past_paper_book_ids=["book-syllabus"],
    )

    assert updated.name == "Updated Exam"
    assert updated.exam_summary == "new summary"
    assert updated.syllabus_text == "choice questions, chapter one"
    assert updated.past_paper_text == "optional paper notes"
    assert updated.syllabus_book_ids == ["book-paper"]
    assert updated.past_paper_book_ids == ["book-syllabus"]
    assert service.library_repository.get_book("main.pdf").related_book_ids == ["book-syllabus", "book-paper"]
