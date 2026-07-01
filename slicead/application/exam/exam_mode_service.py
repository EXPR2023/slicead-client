import os
import time
from typing import Any

from slicead.application.exam.anki_export_service import AnkiExportService
from slicead.application.exam.exam_mode_planner import ExamModePlanner
from slicead.data.exam_mode_repository import ExamModeRepository
from slicead.domain.models import (
    AnkiCardDraft,
    AnkiExportBatch,
    AnkiExportPreview,
    AnkiExportResult,
    BookExamBinding,
    ExamAnalysisResult,
    ExamChapterPlan,
    ExamConversationEvent,
    ExamConversationState,
    ExamDifficultyProfile,
    ExamProfile,
    ExternalPracticeRun,
    ExamSyncStatus,
    FeedbackToolRecommendation,
    LearningPathPlan,
    MasteryRecord,
    MistakeRecord,
    PracticeEvaluation,
    PracticeItem,
    PracticeSession,
    WorkbookQuestionIndex,
)

_OBJECTIVE_QUESTION_TYPES = {"blank", "choice", "judgement", "objective", "cloze"}
_SUBJECTIVE_QUESTION_TYPES = {"short_answer", "essay", "calculation", "subjective", "case_analysis", "proof"}


class ExamModeService:
    """Application service for the exam-mode MVP."""

    def __init__(
        self,
        library_repository,
        *,
        exam_repository: ExamModeRepository | None = None,
        planner: ExamModePlanner | None = None,
        anki_export_service: AnkiExportService | None = None,
        pdf_service=None,
        llm_service=None,
    ):
        self.library_repository = library_repository
        self.repository = exam_repository or ExamModeRepository(library_repository)
        self.planner = planner or ExamModePlanner()
        self.pdf_service = pdf_service
        self.llm_service = llm_service
        profile_id = self._profile_id()
        self.anki_export_service = anki_export_service or AnkiExportService(profile_id=profile_id)

    def create_exam_profile(
        self,
        main_book_id: str,
        name: str,
        exam_summary: str,
        syllabus_text: str = "",
        score_distribution_text: str = "",
        question_type_text: str = "",
        past_paper_text: str = "",
        syllabus_book_ids: list[str] | None = None,
        past_paper_book_ids: list[str] | None = None,
    ) -> ExamProfile:
        clean_book_id = str(main_book_id or "").strip()
        clean_name = str(name or "").strip()
        if not clean_book_id:
            raise ValueError("main_book_id is required")
        if not clean_name:
            raise ValueError("exam name is required")
        now = time.time()
        profile = ExamProfile(
            profile_id=self._profile_id(),
            main_book_id=clean_book_id,
            name=clean_name,
            status="draft",
            exam_summary=str(exam_summary or "").strip(),
            syllabus_text=str(syllabus_text or "").strip(),
            score_distribution_text=str(score_distribution_text or "").strip(),
            question_type_text=str(question_type_text or "").strip(),
            past_paper_text=str(past_paper_text or "").strip(),
            syllabus_book_ids=self._normalize_book_id_list(syllabus_book_ids, excluded={clean_book_id}),
            past_paper_book_ids=self._normalize_book_id_list(past_paper_book_ids, excluded={clean_book_id}),
            created_at=now,
            updated_at=now,
            llm_model=self._active_llm_model(),
        )
        self.repository.save_exam_profile(profile)
        self._sync_profile_reference_books_to_related_scope(profile)
        return profile

    def initialize_exam_profile(self, exam_id: str) -> ExamAnalysisResult:
        profile = self._require_profile(exam_id)
        profile.status = "initializing"
        self.repository.save_exam_profile(profile)
        toc = self._get_book_toc(profile.main_book_id)
        excerpt = self._get_book_context(profile.main_book_id, page_start=1, page_end=3, max_chars=6000)
        reference_excerpt = self._get_exam_reference_context(profile, max_chars=4000)
        if reference_excerpt.strip():
            excerpt = "\n\n".join(item for item in [excerpt.strip(), reference_excerpt.strip()] if item)
        result = self._analyze_exam_materials_for_initialization(profile, toc, excerpt)
        self.repository.save_chapter_plans(profile.exam_id, result.chapter_plans)
        profile.status = "needs_confirmation"
        profile.analysis_version = int(profile.analysis_version or 1)
        profile.llm_model = self._active_llm_model()
        self.repository.save_exam_profile(profile)
        return result

    def _analyze_exam_materials_for_initialization(
        self,
        profile: ExamProfile,
        toc: list[dict],
        excerpt: str,
    ) -> ExamAnalysisResult:
        llm_analyzer = getattr(self.llm_service, "analyze_exam_materials_for_initialization", None)
        if callable(llm_analyzer):
            try:
                result = llm_analyzer(profile, toc, excerpt)
                if isinstance(result, ExamAnalysisResult) and list(result.chapter_plans or []):
                    return result
                fallback = self.planner.analyze_exam_materials(profile, toc, excerpt)
                fallback.warnings = [
                    "LLM 初始化未返回可用章节计划，已使用本地规则兜底。",
                    *list(fallback.warnings or []),
                ]
                return fallback
            except Exception as exc:
                fallback = self.planner.analyze_exam_materials(profile, toc, excerpt)
                fallback.warnings = [
                    f"LLM 初始化失败，已使用本地规则兜底：{str(exc or '')[:240]}",
                    *list(fallback.warnings or []),
                ]
                return fallback
        fallback = self.planner.analyze_exam_materials(profile, toc, excerpt)
        fallback.warnings = [
            "未连接 LLM 初始化服务，已使用本地规则兜底。",
            *list(fallback.warnings or []),
        ]
        return fallback

    def build_initialization_assistant_message(
        self,
        exam_id: str,
        chapter_plans: list[ExamChapterPlan] | None = None,
        warnings: list[str] | None = None,
    ) -> str:
        profile = self._require_profile(exam_id)
        plans = list(chapter_plans) if chapter_plans is not None else self.repository.list_chapter_plans(profile.exam_id)
        mastery_rows = {
            row.chapter_id: row for row in self.repository.list_mastery_records(profile.exam_id)
        }
        lines = [
            "已完成应试档案初始化。",
            "",
            "| 章节 | 分值权重 | 掌握度 | 置信度 | 依据 |",
            "| --- | ---: | ---: | ---: | --- |",
        ]
        if not plans:
            lines.append("| 未生成章节计划 | - | - | - | 请补充考纲、考试范围或主教材目录后重新初始化 |")
        for plan in plans[:12]:
            record = mastery_rows.get(plan.chapter_id)
            mastery = float(getattr(record, "score", 0.0) or 0.0) * 100.0 if record else 0.0
            evidence = self._chapter_plan_evidence_summary(plan)
            lines.append(
                "| "
                + " | ".join(
                    [
                        self._markdown_cell(getattr(plan, "title", "") or getattr(plan, "chapter_id", "") or "未命名章节"),
                        f"{float(getattr(plan, 'weight_percent', 0.0) or 0.0):.1f}%",
                        f"{mastery:.0f}%",
                        f"{float(getattr(plan, 'confidence', 0.0) or 0.0) * 100:.0f}%",
                        self._markdown_cell(evidence),
                    ]
                )
                + " |"
            )
        if len(plans) > 12:
            lines.append(f"| 其余章节 | 还有 {len(plans) - 12} 个章节 | - | - | 请在应试工作台查看完整列表 |")

        try:
            mastery_snapshot = self.build_mastery_snapshot(profile.exam_id)
        except Exception:
            mastery_snapshot = {}
        if isinstance(mastery_snapshot, dict) and mastery_snapshot.get("chapters"):
            lines.extend(["", self._format_mastery_snapshot_message(mastery_snapshot)])

        recommendations = self.recommend_feedback_tools(profile.exam_id)
        if recommendations:
            lines.extend(["", "建议启用的反馈工具："])
            for item in recommendations:
                status = str(getattr(item, "status", "") or "")
                action = str(getattr(item, "action", "") or "")
                reason = str(getattr(item, "reason", "") or "")
                suffix = "；".join(part for part in [action, reason] if part)
                lines.append(f"- {getattr(item, 'label', '') or getattr(item, 'tool_id', '')}（{status or '待确认'}）：{suffix}")

        warning_rows = [str(item).strip() for item in list(warnings or []) if str(item).strip()]
        if warning_rows:
            lines.extend(["", "需要注意："])
            lines.extend(f"- {item}" for item in warning_rows[:6])

        lines.extend(["", "请确认章节计划，或在应试工作台中编辑权重后重新确认。"])
        return "\n".join(lines)

    def check_anki_connectivity(self) -> dict[str, Any]:
        return self.anki_export_service.check_connectivity()

    def update_exam_profile(
        self,
        exam_id: str,
        *,
        name: str | None = None,
        exam_summary: str | None = None,
        syllabus_text: str | None = None,
        score_distribution_text: str | None = None,
        question_type_text: str | None = None,
        past_paper_text: str | None = None,
        syllabus_book_ids: list[str] | None = None,
        past_paper_book_ids: list[str] | None = None,
    ) -> ExamProfile:
        profile = self._require_profile(exam_id)
        main_book_id = str(getattr(profile, "main_book_id", "") or "").strip()
        if name is not None:
            clean_name = str(name or "").strip()
            if not clean_name:
                raise ValueError("exam name is required")
            profile.name = clean_name
        if exam_summary is not None:
            profile.exam_summary = str(exam_summary or "").strip()
        if syllabus_text is not None:
            profile.syllabus_text = str(syllabus_text or "").strip()
        if score_distribution_text is not None:
            profile.score_distribution_text = str(score_distribution_text or "").strip()
        if question_type_text is not None:
            profile.question_type_text = str(question_type_text or "").strip()
        if past_paper_text is not None:
            profile.past_paper_text = str(past_paper_text or "").strip()
        if syllabus_book_ids is not None:
            profile.syllabus_book_ids = self._normalize_book_id_list(syllabus_book_ids, excluded={main_book_id})
        if past_paper_book_ids is not None:
            profile.past_paper_book_ids = self._normalize_book_id_list(past_paper_book_ids, excluded={main_book_id})
        profile.llm_model = self._active_llm_model()
        self.repository.save_exam_profile(profile)
        self._sync_profile_reference_books_to_related_scope(profile)
        return profile

    def confirm_chapter_plan(
        self,
        exam_id: str,
        chapter_plans: list[ExamChapterPlan],
    ) -> ExamProfile:
        profile = self._require_profile(exam_id)
        plans = list(chapter_plans or [])
        if not plans:
            raise ValueError("chapter_plans cannot be empty")
        for plan in plans:
            plan.exam_id = profile.exam_id
            plan.book_id = profile.main_book_id
            plan.user_confirmed = True
        self.repository.save_chapter_plans(profile.exam_id, plans)
        now = time.time()
        profile.status = "active"
        profile.confirmed_at = now
        profile.updated_at = now
        self.repository.save_exam_profile(profile)
        existing = {item.chapter_id: item for item in self.repository.list_mastery_records(profile.exam_id)}
        for plan in plans:
            if plan.chapter_id in existing:
                continue
            self.repository.save_mastery_record(
                MasteryRecord(
                    exam_id=profile.exam_id,
                    chapter_id=plan.chapter_id,
                    status="unknown",
                    score=0.0,
                    confidence=0.0,
                    updated_at=now,
                )
            )
        self.build_exam_difficulty_profile(profile.exam_id)
        return profile

    def bind_workbook(
        self,
        exam_id: str,
        workbook_book_id: str,
        notes: str = "",
    ) -> BookExamBinding:
        profile = self._require_profile(exam_id)
        clean_workbook_id = str(workbook_book_id or "").strip()
        if not clean_workbook_id:
            raise ValueError("workbook_book_id is required")
        if clean_workbook_id == profile.main_book_id:
            raise ValueError("workbook cannot be the same as main book")
        binding = BookExamBinding(
            exam_id=profile.exam_id,
            main_book_id=profile.main_book_id,
            workbook_book_id=clean_workbook_id,
            status="active",
            created_at=time.time(),
            notes=str(notes or "").strip(),
        )
        self.repository.save_book_binding(binding)
        return binding

    def list_exam_profiles_for_book(self, book_id: str) -> list[ExamProfile]:
        clean_book_id = str(book_id or "").strip()
        return [item for item in self.repository.list_exam_profiles(self._profile_id()) if item.main_book_id == clean_book_id]

    def get_active_exam_for_book(self, book_id: str) -> ExamProfile | None:
        for profile in self.list_exam_profiles_for_book(book_id):
            if profile.status == "active":
                return profile
        return None

    def reset_exam_data_for_book(self, book_id: str) -> dict[str, Any]:
        clean_book_id = str(book_id or "").strip()
        if not clean_book_id:
            raise ValueError("book_id is required")
        profile_id = self._profile_id()
        try:
            profiles = list(self.repository.list_exam_profiles(profile_id))
        except Exception:
            profiles = []
        profile_by_exam_id = {str(profile.exam_id or "").strip(): profile for profile in profiles if str(profile.exam_id or "").strip()}
        main_profiles = [
            profile for profile in profiles
            if str(getattr(profile, "main_book_id", "") or "").strip() == clean_book_id
        ]
        main_exam_ids = {str(getattr(profile, "exam_id", "") or "").strip() for profile in main_profiles if str(getattr(profile, "exam_id", "") or "").strip()}

        workbook_exam_ids: set[str] = set()
        for profile in profiles:
            exam_id = str(getattr(profile, "exam_id", "") or "").strip()
            if not exam_id:
                continue
            try:
                bindings = self.repository.list_book_bindings(exam_id)
            except Exception:
                bindings = []
            for binding in bindings:
                if str(getattr(binding, "workbook_book_id", "") or "").strip() == clean_book_id:
                    workbook_exam_ids.add(exam_id)

        counts: dict[str, int] = {}

        def _merge_counts(rows: dict[str, int]) -> None:
            for key, value in dict(rows or {}).items():
                clean_value = int(value or 0)
                if clean_value > 0:
                    counts[key] = int(counts.get(key, 0) or 0) + clean_value

        for exam_id in sorted(main_exam_ids):
            _merge_counts(self.repository.delete_exam_data(exam_id))

        workbook_only_exam_ids = {
            exam_id for exam_id in workbook_exam_ids
            if exam_id and exam_id not in main_exam_ids and exam_id in profile_by_exam_id
        }
        if workbook_only_exam_ids:
            _merge_counts(
                self.repository.delete_workbook_data_for_book(
                    clean_book_id,
                    exam_ids=workbook_only_exam_ids,
                )
            )

        removed_total = sum(int(value or 0) for value in counts.values())
        return {
            "ok": True,
            "book_id": clean_book_id,
            "reset": removed_total > 0,
            "removed_count": removed_total,
            "exam_ids": sorted(main_exam_ids | workbook_only_exam_ids),
            "main_exam_ids": sorted(main_exam_ids),
            "workbook_exam_ids": sorted(workbook_only_exam_ids),
            "profile_names": [
                str(getattr(profile, "name", "") or "").strip()
                for profile in main_profiles
                if str(getattr(profile, "name", "") or "").strip()
            ],
            "counts": counts,
        }

    def list_chapter_plans(self, exam_id: str) -> list[ExamChapterPlan]:
        profile = self._require_profile(exam_id)
        return self._prepare_chapter_plans_for_context(profile, self.repository.list_chapter_plans(profile.exam_id))

    def list_mastery_records(self, exam_id: str) -> list[MasteryRecord]:
        return self.repository.list_mastery_records(exam_id)

    def list_book_bindings(self, exam_id: str) -> list[BookExamBinding]:
        return self.repository.list_book_bindings(exam_id)

    def build_exam_session_overview(
        self,
        book_id: str,
        *,
        conversation_id: str = "",
    ) -> dict[str, Any]:
        """Build the persisted assistant entry shown when entering exam mode."""
        context = self.resolve_active_exam_context_for_book(book_id, conversation_id=conversation_id)
        if not context:
            return {
                "ok": False,
                "exam_id": "",
                "message": "当前书籍还没有可恢复的已启用应试档案。",
                "context": {},
            }
        message = self._format_exam_session_overview_message(context)
        clean_book_id = str(book_id or "").strip()
        self._save_exam_conversation_state(
            str(context.get("exam_id", "") or ""),
            str(conversation_id or "").strip(),
            status="showing_overview",
            current_book_id=clean_book_id,
            current_book_role=str((context.get("current_book", {}) or {}).get("role", "") or ""),
            pending_actions=list((context.get("mastery_snapshot", {}) or {}).get("pending_actions", []) or []),
        )
        self._record_exam_conversation_event(
            str(context.get("exam_id", "") or ""),
            str(conversation_id or "").strip(),
            "overview_message_sent",
            payload={"book_id": clean_book_id, "role": str((context.get("current_book", {}) or {}).get("role", "") or "")},
        )
        return {
            "ok": True,
            "exam_id": str(context.get("exam_id", "") or ""),
            "message": message,
            "context": context,
        }

    def resolve_active_exam_context_for_book(
        self,
        book_id: str,
        *,
        conversation_id: str = "",
    ) -> dict[str, Any] | None:
        clean_book_id = str(book_id or "").strip()
        if not clean_book_id:
            return None
        matched_profile: ExamProfile | None = None
        current_role = ""
        matched_binding: BookExamBinding | None = None
        try:
            profiles = self.repository.list_exam_profiles(self._profile_id())
        except Exception:
            profiles = []
        active_profiles = [
            profile for profile in profiles
            if str(getattr(profile, "status", "") or "") == "active"
        ]
        for profile in active_profiles:
            if str(getattr(profile, "main_book_id", "") or "").strip() == clean_book_id:
                matched_profile = profile
                current_role = "main_textbook"
                break
        if matched_profile is None:
            for profile in active_profiles:
                try:
                    bindings = self.repository.list_book_bindings(profile.exam_id)
                except Exception:
                    bindings = []
                for binding in bindings:
                    if str(getattr(binding, "status", "") or "") != "active":
                        continue
                    if str(getattr(binding, "workbook_book_id", "") or "").strip() != clean_book_id:
                        continue
                    matched_profile = profile
                    matched_binding = binding
                    current_role = "workbook"
                    break
                if matched_profile is not None:
                    break
        if matched_profile is None:
            return None

        profile = matched_profile
        try:
            bindings = [
                binding for binding in self.repository.list_book_bindings(profile.exam_id)
                if str(getattr(binding, "status", "") or "") == "active"
            ]
        except Exception:
            bindings = []
        try:
            plans = self.repository.list_chapter_plans(profile.exam_id)
        except Exception:
            plans = []
        plans = self._prepare_chapter_plans_for_context(profile, plans)
        try:
            mastery_rows = self.repository.list_mastery_records(profile.exam_id)
        except Exception:
            mastery_rows = []
        try:
            mistakes = self.repository.list_mistake_records(profile.exam_id)
        except Exception:
            mistakes = []
        try:
            batches = self.repository.list_anki_export_batches(profile.exam_id)
        except Exception:
            batches = []
        try:
            sessions = self.repository.list_practice_sessions(profile.exam_id)
        except Exception:
            sessions = []
        try:
            external_runs = self.repository.list_external_practice_runs(profile.exam_id)
        except Exception:
            external_runs = []
        try:
            workbook_questions = self.repository.list_workbook_question_index(profile.exam_id, status=None)
        except Exception:
            workbook_questions = []
        mastery_by_chapter = {str(item.chapter_id or ""): item for item in mastery_rows}
        mistake_counts: dict[str, int] = {}
        for item in mistakes:
            chapter_id = str(getattr(item, "chapter_id", "") or "")
            if chapter_id:
                mistake_counts[chapter_id] = mistake_counts.get(chapter_id, 0) + 1

        chapter_plans = [self._chapter_plan_context(plan) for plan in plans]
        chapter_mastery: list[dict[str, Any]] = []
        for plan in plans:
            chapter_id = str(getattr(plan, "chapter_id", "") or "")
            record = mastery_by_chapter.get(chapter_id)
            chapter_mastery.append(
                {
                    "chapter_id": chapter_id,
                    "title": str(getattr(plan, "title", "") or chapter_id or "未命名章节"),
                    "weight_percent": float(getattr(plan, "weight_percent", 0.0) or 0.0),
                    "mastery_score": float(getattr(record, "score", 0.0) or 0.0) if record else 0.0,
                    "mastery_status": str(getattr(record, "status", "") or "unknown") if record else "unknown",
                    "mistake_count": int(mistake_counts.get(chapter_id, 0)),
                    "confidence": float(getattr(plan, "confidence", 0.0) or 0.0),
                }
            )

        workbook_stats: dict[str, dict[str, int]] = {}
        for question in workbook_questions:
            workbook_id = str(getattr(question, "workbook_book_id", "") or "").strip()
            if not workbook_id:
                continue
            stats = workbook_stats.setdefault(workbook_id, {"question_count": 0, "objective_count": 0, "subjective_count": 0})
            stats["question_count"] += 1
            if bool(getattr(question, "objective", False)):
                stats["objective_count"] += 1
            else:
                stats["subjective_count"] += 1

        workbook_rows = [
            {
                "book_id": str(getattr(binding, "workbook_book_id", "") or ""),
                "title": self._book_title(str(getattr(binding, "workbook_book_id", "") or "")),
                "binding_id": str(getattr(binding, "binding_id", "") or ""),
                "is_current": bool(binding is matched_binding),
                **workbook_stats.get(
                    str(getattr(binding, "workbook_book_id", "") or "").strip(),
                    {"question_count": 0, "objective_count": 0, "subjective_count": 0},
                ),
            }
            for binding in bindings
            if str(getattr(binding, "workbook_book_id", "") or "").strip()
        ]
        reference_rows = [
            {
                "book_id": book_id,
                "title": self._book_title(book_id),
                "role": role,
            }
            for role, ids in (
                ("syllabus", list(getattr(profile, "syllabus_book_ids", []) or [])),
                ("past_paper", list(getattr(profile, "past_paper_book_ids", []) or [])),
            )
            for book_id in ids
            if str(book_id or "").strip()
        ]
        latest_batch = self._latest_anki_export_batch(batches)
        try:
            mastery_snapshot = self.build_mastery_snapshot(profile.exam_id)
        except Exception:
            mastery_snapshot = {}
        if isinstance(mastery_snapshot, dict) and mastery_snapshot.get("chapters"):
            chapter_mastery = [dict(item) for item in list(mastery_snapshot.get("chapters", []) or []) if isinstance(item, dict)]
        recent_sessions = sorted(
            list(sessions or []),
            key=self._practice_session_sort_key,
            reverse=True,
        )[:5]
        recent_runs = sorted(
            list(external_runs or []),
            key=lambda run: float(getattr(run, "updated_at", 0.0) or getattr(run, "started_at", 0.0) or 0.0),
            reverse=True,
        )[:5]
        open_mistakes = [item for item in list(mistakes or []) if str(getattr(item, "status", "") or "") == "open"]
        recent_mistakes = sorted(
            list(mistakes or []),
            key=lambda item: float(getattr(item, "created_at", 0.0) or 0.0),
            reverse=True,
        )[:5]
        latest_run = recent_runs[0] if recent_runs else None
        try:
            conversation_state = self.repository.get_exam_conversation_state(profile.exam_id, conversation_id)
        except Exception:
            conversation_state = None
        chapter_plan_migration = self._chapter_plan_migration_context(plans)
        return {
            "exam_id": profile.exam_id,
            "profile_id": profile.profile_id,
            "conversation_id": str(conversation_id or "").strip(),
            "exam_profile": {
                "exam_id": profile.exam_id,
                "name": str(getattr(profile, "name", "") or "未命名考试档案"),
                "status": str(getattr(profile, "status", "") or ""),
                "exam_summary": str(getattr(profile, "exam_summary", "") or ""),
                "has_syllabus_text": bool(str(getattr(profile, "syllabus_text", "") or "").strip()),
                "has_past_paper_text": bool(str(getattr(profile, "past_paper_text", "") or "").strip()),
            },
            "current_book": {
                "book_id": clean_book_id,
                "title": self._book_title(clean_book_id),
                "role": current_role or "unknown",
            },
            "main_textbook": {
                "book_id": str(getattr(profile, "main_book_id", "") or ""),
                "title": self._book_title(str(getattr(profile, "main_book_id", "") or "")),
            },
            "workbooks": workbook_rows,
            "workbook_status": {
                "binding_count": len(workbook_rows),
                "indexed_question_count": len(workbook_questions),
                "objective_question_count": sum(int(item.get("objective_count", 0) or 0) for item in workbook_rows),
                "subjective_question_count": sum(int(item.get("subjective_count", 0) or 0) for item in workbook_rows),
            },
            "references": reference_rows,
            "reference_materials": {
                "has_syllabus_text": bool(str(getattr(profile, "syllabus_text", "") or "").strip()),
                "has_past_paper_text": bool(str(getattr(profile, "past_paper_text", "") or "").strip()),
                "syllabus_book_ids": list(getattr(profile, "syllabus_book_ids", []) or []),
                "past_paper_book_ids": list(getattr(profile, "past_paper_book_ids", []) or []),
            },
            "chapter_plan_migration": chapter_plan_migration,
            "chapter_plans": chapter_plans,
            "chapter_mastery": chapter_mastery,
            "mastery_snapshot": mastery_snapshot if isinstance(mastery_snapshot, dict) else {},
            "feedback_tools": list(mastery_snapshot.get("feedback_tools", []) or []) if isinstance(mastery_snapshot, dict) else [],
            "mistake_count": len(mistakes),
            "mistake_summary": {
                "total_count": len(mistakes),
                "open_count": len(open_mistakes),
                "recent": [self._mistake_record_context(item) for item in recent_mistakes],
            },
            "recent_practice": {
                "recent_sessions": [self._practice_session_context(item) for item in recent_sessions],
                "recent_anki_runs": [self._external_practice_run_context(item) for item in recent_runs],
            },
            "conversation_state": self._conversation_state_context(conversation_state),
            "anki": {
                "connection_status": "not_checked",
                "message": "本次进入尚未自动验证；可点击“验证 Anki 连接”刷新状态。",
                "latest_batch": self._anki_batch_context(latest_batch) if latest_batch is not None else {},
                "batch_count": len(batches),
                "latest_run": self._external_practice_run_context(latest_run),
                "running_run_count": sum(1 for item in external_runs if str(getattr(item, "status", "") or "") == "running"),
            },
        }

    def build_workbook_question_index(
        self,
        exam_id: str,
        workbook_book_id: str | None = None,
        chapter_id: str | None = None,
    ) -> list[WorkbookQuestionIndex]:
        profile = self._require_active_profile(exam_id)
        bindings = [
            binding for binding in self.repository.list_book_bindings(profile.exam_id)
            if binding.status == "active"
        ]
        clean_workbook_id = str(workbook_book_id or "").strip()
        if clean_workbook_id:
            bindings = [binding for binding in bindings if binding.workbook_book_id == clean_workbook_id]
        if not bindings:
            raise ValueError("no active workbook binding is available")
        clean_chapter_id = str(chapter_id or "").strip()
        plans = self.repository.list_chapter_plans(profile.exam_id)
        if clean_chapter_id:
            plans = [plan for plan in plans if plan.chapter_id == clean_chapter_id]
        if not plans:
            raise ValueError("no chapter plan is available for workbook indexing")

        indexed: list[WorkbookQuestionIndex] = []
        for binding in bindings:
            for plan in plans:
                page_texts = self._get_workbook_page_texts(binding.workbook_book_id, plan, max_pages=10)
                questions = self.planner.index_workbook_questions(profile, plan, binding.workbook_book_id, page_texts)
                for question in questions:
                    question.profile_id = self._profile_id()
                    question.main_book_id = profile.main_book_id
                self.repository.save_workbook_question_index(
                    profile.exam_id,
                    plan.chapter_id,
                    binding.workbook_book_id,
                    questions,
                )
                indexed.extend(questions)
        return indexed

    def list_workbook_questions(
        self,
        exam_id: str,
        chapter_id: str | None = None,
        workbook_book_id: str | None = None,
        *,
        objective: bool | None = None,
    ) -> list[WorkbookQuestionIndex]:
        rows = self.repository.list_workbook_question_index(
            exam_id,
            chapter_id=chapter_id,
            workbook_book_id=workbook_book_id,
            status="active",
        )
        if objective is not None:
            rows = [row for row in rows if bool(row.objective) is bool(objective)]
        return sorted(rows, key=lambda row: (str(row.chapter_id), int(row.source_page or 0), str(row.question_text)))

    def build_exam_difficulty_profile(self, exam_id: str) -> ExamDifficultyProfile:
        profile = self._require_profile(exam_id)
        plans = self.repository.list_chapter_plans(profile.exam_id)
        difficulty = self.planner.analyze_exam_difficulty(profile, plans)
        difficulty.profile_id = self._profile_id()
        self.repository.save_exam_difficulty_profile(difficulty)
        return difficulty

    def get_exam_difficulty_profile(self, exam_id: str) -> ExamDifficultyProfile | None:
        return self.repository.get_exam_difficulty_profile(exam_id)

    def recommended_practice_count(self, exam_id: str, chapter_id: str, default: int = 5) -> int:
        difficulty = self.get_exam_difficulty_profile(exam_id)
        if difficulty is None:
            return int(default or 5)
        try:
            return int((difficulty.recommended_question_count or {}).get(str(chapter_id or ""), default) or default)
        except Exception:
            return int(default or 5)

    def build_learning_path_plan(
        self,
        exam_id: str,
        *,
        horizon_days: int = 14,
        daily_task_limit: int = 3,
    ) -> LearningPathPlan:
        profile = self._require_profile(exam_id)
        plans = self.repository.list_chapter_plans(profile.exam_id)
        mastery = self.repository.list_mastery_records(profile.exam_id)
        mistakes = self.repository.list_mistake_records(profile.exam_id)
        sessions = self.repository.list_practice_sessions(profile.exam_id)
        difficulty = self.get_exam_difficulty_profile(profile.exam_id)
        has_workbook = bool([item for item in self.repository.list_book_bindings(profile.exam_id) if item.status == "active"])
        has_anki = bool([
            item for item in self.repository.list_anki_export_batches(profile.exam_id)
            if str(getattr(item, "export_mode", "") or "") == "anki_connect"
            and str(getattr(item, "status", "") or "") in {"exported", "partial_failed"}
        ])
        return self.planner.plan_learning_path(
            profile,
            plans,
            mastery,
            mistakes,
            sessions,
            difficulty,
            horizon_days=horizon_days,
            daily_task_limit=daily_task_limit,
            has_workbook=has_workbook,
            has_anki=has_anki,
        )

    def get_exam_sync_status(self, exam_id: str) -> ExamSyncStatus:
        profile = self._require_profile(exam_id)
        bindings = self.repository.list_book_bindings(profile.exam_id)
        missing_workbooks: list[str] = []
        missing_references: list[str] = []
        warnings: list[str] = []
        actions: list[str] = []
        missing_main = not self._book_available(profile.main_book_id)
        if missing_main:
            warnings.append("主教材在当前设备上不可用。")
            actions.append("在当前书库重新导入主教材，或使用重新绑定流程把缺失 book_id 指向本机书籍。")
        for reference_id in self._exam_reference_book_ids(profile):
            if reference_id and not self._book_available(reference_id):
                missing_references.append(reference_id)
        if missing_references:
            warnings.append(f"有 {len(missing_references)} 本考纲/真题参考书籍在当前设备上不可用。")
            actions.append("重新导入缺失参考书，或将对应 book_id 重新绑定到当前设备中的考纲/真题资料。")
        for binding in bindings:
            if str(getattr(binding, "status", "") or "") != "active":
                continue
            workbook_id = str(getattr(binding, "workbook_book_id", "") or "").strip()
            if workbook_id and not self._book_available(workbook_id):
                missing_workbooks.append(workbook_id)
        if missing_workbooks:
            warnings.append(f"有 {len(missing_workbooks)} 本习题分册在当前设备上不可用。")
            actions.append("在当前设备导入缺失的习题分册，或重新绑定到新的习题分册后重建习题索引。")
        counts = {
            "chapter_plans": len(self.repository.list_chapter_plans(profile.exam_id)),
            "mastery_records": len(self.repository.list_mastery_records(profile.exam_id)),
            "mistake_records": len(self.repository.list_mistake_records(profile.exam_id)),
            "anki_export_batches": len(self.repository.list_anki_export_batches(profile.exam_id)),
            "external_practice_runs": len(self.repository.list_external_practice_runs(profile.exam_id)),
            "workbook_questions": len(self.repository.list_workbook_question_index(profile.exam_id, status=None)),
            "reference_books": len(self._exam_reference_book_ids(profile)),
        }
        chapter_plan_migration = self._chapter_plan_migration_context(self.list_chapter_plans(profile.exam_id))
        if bool(chapter_plan_migration.get("needs_upgrade", False)):
            warnings.append("当前考试章节计划可能来自旧版目录、均分兜底或低置信度计划。")
            actions.append("根据考纲/真题和正文 RAG 证据重新生成考试章节计划。")
        if not warnings:
            actions.append("应试数据可随用户资料同步；当前设备能识别主教材和已绑定习题分册。")
        return ExamSyncStatus(
            exam_id=profile.exam_id,
            profile_id=self._profile_id(),
            checked_at=time.time(),
            ok=not missing_main and not missing_workbooks and not missing_references,
            missing_main_book=missing_main,
            missing_workbook_book_ids=missing_workbooks,
            missing_reference_book_ids=missing_references,
            data_counts=counts,
            warnings=warnings,
            suggested_actions=actions,
        )

    def export_exam_sync_bundle(self, exam_id: str) -> dict[str, Any]:
        self._require_profile(exam_id)
        bundle = self.repository.export_exam_bundle(exam_id)
        status = self.get_exam_sync_status(exam_id)
        profile = self._require_profile(exam_id)
        required_book_ids = self._exam_required_book_ids(profile)
        chapter_plan_migration = self._chapter_plan_migration_context(self.list_chapter_plans(profile.exam_id))
        bundle["migration"] = {
            "required_book_ids": required_book_ids,
            "missing_main_book": bool(status.missing_main_book),
            "missing_workbook_book_ids": list(status.missing_workbook_book_ids or []),
            "missing_reference_book_ids": list(status.missing_reference_book_ids or []),
            "data_counts": dict(status.data_counts or {}),
            "chapter_plan_migration": chapter_plan_migration,
            "warnings": list(status.warnings or []),
            "suggested_actions": list(status.suggested_actions or []),
        }
        return bundle

    def import_exam_sync_bundle(self, bundle: dict[str, Any]) -> str:
        exam_id = self.repository.import_exam_bundle(bundle, profile_id=self._profile_id())
        try:
            self._sync_profile_reference_books_to_related_scope(self._require_profile(exam_id))
        except Exception:
            pass
        return exam_id

    def rebind_exam_book_reference(
        self,
        exam_id: str,
        old_book_id: str,
        new_book_id: str,
    ) -> ExamSyncStatus:
        self._require_profile(exam_id)
        counts = self.repository.replace_exam_book_id(exam_id, old_book_id, new_book_id)
        if counts:
            profile = self._require_profile(exam_id)
            self._sync_profile_reference_books_to_related_scope(profile)
        return self.get_exam_sync_status(exam_id)

    def archive_exam_profile(self, exam_id: str, *, archived: bool = True) -> ExamProfile:
        profile = self._require_profile(exam_id)
        profile.status = "archived" if archived else "active"
        profile.updated_at = time.time()
        self.repository.save_exam_profile(profile)
        return profile

    def list_practice_sessions(
        self,
        exam_id: str,
        chapter_id: str | None = None,
    ) -> list[PracticeSession]:
        rows = self.repository.list_practice_sessions(exam_id)
        clean_chapter_id = str(chapter_id or "").strip()
        if clean_chapter_id:
            rows = [row for row in rows if row.chapter_id == clean_chapter_id]
        return sorted(rows, key=lambda row: float(row.started_at or 0.0), reverse=True)

    def build_mastery_snapshot(self, exam_id: str) -> dict[str, Any]:
        """Return the conversation-facing chapter mastery snapshot."""
        profile = self._require_profile(exam_id)
        plans = self.repository.list_chapter_plans(profile.exam_id)
        mastery_rows = self.repository.list_mastery_records(profile.exam_id)
        mistakes = self.repository.list_mistake_records(profile.exam_id)
        sessions = self.repository.list_practice_sessions(profile.exam_id)
        batches = self.repository.list_anki_export_batches(profile.exam_id)
        bindings = [item for item in self.repository.list_book_bindings(profile.exam_id) if item.status == "active"]
        try:
            workbook_questions = self.repository.list_workbook_question_index(profile.exam_id, status="active")
        except Exception:
            workbook_questions = []

        mastery_by_chapter = {str(item.chapter_id or ""): item for item in mastery_rows}
        mistakes_by_chapter: dict[str, list[MistakeRecord]] = {}
        open_mistakes_by_chapter: dict[str, list[MistakeRecord]] = {}
        for mistake in mistakes:
            chapter_id = str(getattr(mistake, "chapter_id", "") or "")
            if not chapter_id:
                continue
            mistakes_by_chapter.setdefault(chapter_id, []).append(mistake)
            if str(getattr(mistake, "status", "") or "") == "open":
                open_mistakes_by_chapter.setdefault(chapter_id, []).append(mistake)

        sessions_by_chapter: dict[str, list[PracticeSession]] = {}
        for session in sessions:
            chapter_id = str(getattr(session, "chapter_id", "") or "")
            if chapter_id:
                sessions_by_chapter.setdefault(chapter_id, []).append(session)
        for chapter_sessions in sessions_by_chapter.values():
            chapter_sessions.sort(key=self._practice_session_sort_key, reverse=True)

        batches_by_chapter: dict[str, list[AnkiExportBatch]] = {}
        for batch in batches:
            chapter_id = str(getattr(batch, "chapter_id", "") or "")
            if chapter_id:
                batches_by_chapter.setdefault(chapter_id, []).append(batch)
        for chapter_batches in batches_by_chapter.values():
            chapter_batches.sort(
                key=lambda batch: float(getattr(batch, "exported_at", 0.0) or getattr(batch, "created_at", 0.0) or 0.0),
                reverse=True,
            )

        workbook_stats_by_chapter = self._workbook_question_stats_by_chapter(workbook_questions)
        total_weight = sum(float(getattr(plan, "weight_percent", 0.0) or 0.0) for plan in plans)
        average_weight = total_weight / max(1, len(plans)) if plans else 0.0
        high_weight_threshold = max(15.0, average_weight)

        chapters: list[dict[str, Any]] = []
        for plan in plans:
            chapter_id = str(getattr(plan, "chapter_id", "") or "")
            record = mastery_by_chapter.get(chapter_id)
            chapter_mistakes = mistakes_by_chapter.get(chapter_id, [])
            open_mistakes = open_mistakes_by_chapter.get(chapter_id, [])
            recent_session = sessions_by_chapter.get(chapter_id, [None])[0]
            recent_batch = batches_by_chapter.get(chapter_id, [None])[0]
            workbook_stats = workbook_stats_by_chapter.get(chapter_id, {})
            question_types = [str(item or "").strip() for item in list(getattr(plan, "question_types", []) or []) if str(item or "").strip()]
            objective = self._chapter_has_objective_signal(question_types, workbook_stats)
            subjective = self._chapter_has_subjective_signal(question_types, workbook_stats)
            mastery_score = float(getattr(record, "score", 0.0) or 0.0) if record else 0.0
            weight_percent = float(getattr(plan, "weight_percent", 0.0) or 0.0)
            action = self._suggest_mastery_action(
                chapter_id=chapter_id,
                score=mastery_score,
                weight_percent=weight_percent,
                high_weight_threshold=high_weight_threshold,
                open_mistake_count=len(open_mistakes),
                objective=objective,
                subjective=subjective,
                has_workbook=bool(bindings),
                workbook_question_count=int(workbook_stats.get("total_count", 0) or 0),
                anki_batch=recent_batch,
            )
            chapter = {
                "chapter_id": chapter_id,
                "title": str(getattr(plan, "title", "") or chapter_id or "未命名章节"),
                "weight_percent": weight_percent,
                "mastery_score": round(mastery_score, 4),
                "mastery_status": str(getattr(record, "status", "") or "unknown") if record else "unknown",
                "mastery_confidence": round(float(getattr(record, "confidence", 0.0) or 0.0), 4) if record else 0.0,
                "practice_count": int(getattr(record, "practice_count", 0) or 0) if record else 0,
                "mistake_count": len(chapter_mistakes),
                "open_mistake_count": len(open_mistakes),
                "recent_practice": self._practice_session_context(recent_session),
                "question_types": question_types,
                "objective_question_count": int(workbook_stats.get("objective_count", 0) or 0),
                "subjective_question_count": int(workbook_stats.get("subjective_count", 0) or 0),
                "workbook_question_count": int(workbook_stats.get("total_count", 0) or 0),
                "anki_suitable": bool(objective),
                "workbook_subjective_suitable": bool(subjective and bindings),
                "suggested_action": action,
                "available_actions": self._chapter_action_candidates(
                    profile.exam_id,
                    chapter_id,
                    objective=objective,
                    subjective=subjective,
                    has_workbook=bool(bindings),
                    has_open_mistakes=bool(open_mistakes),
                    workbook_question_count=int(workbook_stats.get("total_count", 0) or 0),
                ),
            }
            chapter["risk_score"] = self._chapter_mastery_risk(chapter)
            chapter["attention_reasons"] = self._chapter_attention_reasons(chapter, high_weight_threshold)
            chapters.append(chapter)

        chapters.sort(
            key=lambda item: (
                -float(item.get("risk_score", 0.0) or 0.0),
                -float(item.get("weight_percent", 0.0) or 0.0),
                float(item.get("mastery_score", 0.0) or 0.0),
                str(item.get("title", "") or ""),
            )
        )
        scores = [float(item.get("mastery_score", 0.0) or 0.0) for item in chapters]
        average_mastery = sum(scores) / max(1, len(scores)) if scores else 0.0
        high_weight_low_mastery = [
            item for item in chapters
            if float(item.get("weight_percent", 0.0) or 0.0) >= high_weight_threshold
            and float(item.get("mastery_score", 0.0) or 0.0) < 0.6
        ]
        mistake_focus = [
            item for item in chapters
            if int(item.get("open_mistake_count", 0) or 0) >= 2
            or (int(item.get("open_mistake_count", 0) or 0) > 0 and float(item.get("mastery_score", 0.0) or 0.0) < 0.6)
        ]
        pending_actions: list[dict[str, Any]] = []
        for chapter in chapters[:5]:
            action = dict(chapter.get("suggested_action", {}) or {})
            intent = str(action.get("intent", "") or "").strip()
            if not intent:
                continue
            pending_actions.append(
                {
                    "type": "exam_intent",
                    "intent": intent,
                    "exam_id": profile.exam_id,
                    "chapter_id": chapter.get("chapter_id", ""),
                    "label": action.get("label", ""),
                    "payload": action.get("payload", {}),
                }
            )

        feedback_tools = [self._feedback_tool_context(item) for item in self.recommend_feedback_tools(profile.exam_id)]
        return {
            "exam_id": profile.exam_id,
            "profile_id": profile.profile_id,
            "exam_name": str(getattr(profile, "name", "") or "未命名考试档案"),
            "generated_at": time.time(),
            "high_weight_threshold": round(high_weight_threshold, 4),
            "chapters": chapters,
            "summary": {
                "chapter_count": len(chapters),
                "average_mastery": round(average_mastery, 4),
                "weak_count": sum(1 for score in scores if score < 0.6),
                "high_weight_low_mastery_count": len(high_weight_low_mastery),
                "mistake_focus_count": len(mistake_focus),
                "anki_suitable_count": sum(1 for item in chapters if bool(item.get("anki_suitable", False))),
                "workbook_subjective_suitable_count": sum(1 for item in chapters if bool(item.get("workbook_subjective_suitable", False))),
                "open_mistake_count": sum(int(item.get("open_mistake_count", 0) or 0) for item in chapters),
            },
            "high_weight_low_mastery": self._chapter_refs_for_snapshot(high_weight_low_mastery),
            "mistake_focus": self._chapter_refs_for_snapshot(mistake_focus),
            "anki_suitable": self._chapter_refs_for_snapshot([item for item in chapters if bool(item.get("anki_suitable", False))]),
            "workbook_subjective_suitable": self._chapter_refs_for_snapshot(
                [item for item in chapters if bool(item.get("workbook_subjective_suitable", False))]
            ),
            "feedback_tools": feedback_tools,
            "pending_actions": pending_actions,
        }

    def build_mastery_snapshot_message(self, exam_id: str) -> str:
        return self._format_mastery_snapshot_message(self.build_mastery_snapshot(exam_id))

    def get_exam_conversation_state(
        self,
        exam_id: str,
        conversation_id: str | None = None,
    ) -> ExamConversationState | None:
        return self.repository.get_exam_conversation_state(exam_id, conversation_id)

    def list_exam_conversation_events(
        self,
        exam_id: str,
        conversation_id: str | None = None,
        event_type: str | None = None,
    ) -> list[ExamConversationEvent]:
        return self.repository.list_exam_conversation_events(exam_id, conversation_id, event_type)

    def start_conversation_practice_session(
        self,
        exam_id: str,
        chapter_id: str,
        *,
        conversation_id: str = "",
        source_mode: str = "auto",
        target_question_count: int | None = None,
    ) -> dict[str, Any]:
        profile = self._require_active_profile(exam_id)
        plan = self._require_chapter_plan(profile.exam_id, chapter_id)
        count = int(target_question_count or self.recommended_practice_count(profile.exam_id, plan.chapter_id, default=5) or 5)
        self._record_exam_conversation_event(
            profile.exam_id,
            conversation_id,
            "intent_received",
            chapter_id=plan.chapter_id,
            payload={"intent": "start_chapter_practice", "source_mode": source_mode, "target_question_count": count},
        )
        session = self.start_practice_session(
            profile.exam_id,
            plan.chapter_id,
            source_mode=source_mode,
            target_question_count=count,
        )
        items = self.generate_or_select_practice_items(session.session_id)
        session = self._require_session(session.session_id)
        active_item = self._first_pending_practice_item(items)
        pending_actions = self._practice_pending_actions(profile.exam_id, session, active_item)
        state = self._save_exam_conversation_state(
            profile.exam_id,
            conversation_id,
            status="waiting_answer" if active_item is not None else "planning_practice",
            session_id=session.session_id,
            chapter_id=plan.chapter_id,
            active_item_id=str(getattr(active_item, "item_id", "") or "") if active_item is not None else "",
            current_book_id=str(getattr(active_item, "source_book_id", "") or session.current_book_id or profile.main_book_id) if active_item is not None else session.current_book_id,
            current_book_role="workbook" if session.source_mode == "workbook" else "main_textbook",
            pending_actions=pending_actions,
        )
        self._record_exam_conversation_event(
            profile.exam_id,
            conversation_id,
            "practice_session_started",
            session_id=session.session_id,
            chapter_id=plan.chapter_id,
            item_id=str(getattr(active_item, "item_id", "") or "") if active_item is not None else "",
            payload={
                "source_mode": session.source_mode,
                "target_question_count": session.target_question_count,
                "item_count": len(items),
            },
        )
        return {
            "ok": True,
            "exam_id": profile.exam_id,
            "chapter": self._chapter_plan_context(plan),
            "session": self._practice_session_context(session),
            "active_item": self._practice_item_context(active_item),
            "items": [self._practice_item_context(item) for item in items],
            "open_action": self._practice_item_open_action(active_item),
            "pending_actions": pending_actions,
            "conversation_state": self._conversation_state_context(state),
            "message": self._format_conversation_practice_message(session, plan, active_item, len(items)),
        }

    def write_anki_practice_deck_in_conversation(
        self,
        exam_id: str,
        chapter_id: str,
        *,
        conversation_id: str = "",
        deck_name: str = "",
        card_count: int = 20,
    ) -> dict[str, Any]:
        profile = self._require_active_profile(exam_id)
        plan = self._require_chapter_plan(profile.exam_id, chapter_id)
        self._record_exam_conversation_event(
            profile.exam_id,
            conversation_id,
            "intent_received",
            chapter_id=plan.chapter_id,
            payload={"intent": "write_anki_practice_deck", "card_count": int(card_count or 20)},
        )
        preview = self.preview_chapter_anki_export(
            profile.exam_id,
            plan.chapter_id,
            deck_name=deck_name or None,
            card_count=max(1, min(int(card_count or 20), 60)),
        )
        result = self.confirm_chapter_anki_export(
            profile.exam_id,
            plan.chapter_id,
            preview.cards,
            preview.deck_name,
        )
        run: ExternalPracticeRun | None = None
        run_error = ""
        if bool(getattr(result, "ok", False)) and self._card_ids_for_batch(result.batch):
            try:
                run = self.start_anki_practice_run(profile.exam_id, plan.chapter_id, result.batch.batch_id)
            except Exception as exc:
                run_error = str(exc)
        state = self._save_exam_conversation_state(
            profile.exam_id,
            conversation_id,
            status="waiting_anki" if run is not None else "idle",
            run_id=str(getattr(run, "run_id", "") or ""),
            chapter_id=plan.chapter_id,
            current_book_id=profile.main_book_id,
            current_book_role="main_textbook",
            pending_actions=self._anki_pending_actions(profile.exam_id, plan.chapter_id, run, result.batch),
        )
        self._record_exam_conversation_event(
            profile.exam_id,
            conversation_id,
            "anki_deck_written",
            run_id=str(getattr(run, "run_id", "") or ""),
            chapter_id=plan.chapter_id,
            payload={
                "ok": bool(getattr(result, "ok", False)),
                "batch": self._anki_batch_context(result.batch),
                "run_error": run_error,
            },
        )
        return {
            "ok": bool(getattr(result, "ok", False)),
            "exam_id": profile.exam_id,
            "chapter": self._chapter_plan_context(plan),
            "deck_name": str(getattr(result.batch, "deck_name", "") or preview.deck_name),
            "preview": self._anki_preview_context(preview),
            "batch": self._anki_batch_context(result.batch),
            "run": self._external_practice_run_context(run),
            "open_action": self._anki_open_action(run, result.batch),
            "pending_actions": self._anki_pending_actions(profile.exam_id, plan.chapter_id, run, result.batch),
            "conversation_state": self._conversation_state_context(state),
            "message": str(getattr(result, "message", "") or ""),
            "run_error": run_error,
        }

    def refresh_anki_practice_in_conversation(
        self,
        run_id: str,
        *,
        conversation_id: str = "",
        auto_complete: bool = False,
    ) -> dict[str, Any]:
        run = self.refresh_anki_practice_run(run_id, auto_complete=auto_complete)
        state = self._save_exam_conversation_state(
            run.exam_id,
            conversation_id,
            status="idle" if run.status in {"completed", "aborted"} else "waiting_anki",
            run_id=run.run_id,
            session_id=run.session_id,
            chapter_id=run.chapter_id,
            pending_actions=self._anki_pending_actions(run.exam_id, run.chapter_id, run, self._batch_for_run(run)),
        )
        self._record_exam_conversation_event(
            run.exam_id,
            conversation_id,
            "anki_practice_refreshed",
            run_id=run.run_id,
            session_id=run.session_id,
            chapter_id=run.chapter_id,
            payload={"status": run.status, "message": run.message},
        )
        return {
            "ok": run.status != "failed",
            "run": self._external_practice_run_context(run),
            "conversation_state": self._conversation_state_context(state),
            "message": run.message,
        }

    def finish_anki_practice_in_conversation(
        self,
        run_id: str,
        *,
        conversation_id: str = "",
        reason: str = "completed",
    ) -> dict[str, Any]:
        run = self.finish_anki_practice_run(run_id, reason=reason)
        snapshot = self.build_mastery_snapshot(run.exam_id)
        snapshot_message = self._format_mastery_snapshot_message(snapshot)
        state = self._save_exam_conversation_state(
            run.exam_id,
            conversation_id,
            status="idle",
            run_id=run.run_id,
            session_id=run.session_id,
            chapter_id=run.chapter_id,
            pending_actions=list(snapshot.get("pending_actions", []) or []),
        )
        self._record_exam_conversation_event(
            run.exam_id,
            conversation_id,
            "session_finished",
            run_id=run.run_id,
            session_id=run.session_id,
            chapter_id=run.chapter_id,
            payload={"source_mode": "anki_export", "status": run.status},
        )
        self._record_exam_conversation_event(
            run.exam_id,
            conversation_id,
            "mastery_updated",
            run_id=run.run_id,
            session_id=run.session_id,
            chapter_id=run.chapter_id,
            payload={"snapshot_summary": dict(snapshot.get("summary", {}) or {})},
        )
        return {
            "ok": run.status in {"completed", "aborted"},
            "run": self._external_practice_run_context(run),
            "mastery_snapshot": snapshot,
            "mastery_snapshot_message": snapshot_message,
            "conversation_state": self._conversation_state_context(state),
            "message": run.message,
        }

    def select_workbook_question_in_conversation(
        self,
        exam_id: str,
        chapter_id: str,
        *,
        conversation_id: str = "",
        question_id: str = "",
        workbook_book_id: str = "",
    ) -> dict[str, Any]:
        profile = self._require_active_profile(exam_id)
        plan = self._require_chapter_plan(profile.exam_id, chapter_id)
        question = self._select_workbook_question_for_conversation(
            profile.exam_id,
            plan.chapter_id,
            question_id=question_id,
            workbook_book_id=workbook_book_id,
        )
        now = time.time()
        session = PracticeSession(
            exam_id=profile.exam_id,
            chapter_id=plan.chapter_id,
            source_mode="workbook",
            status="running",
            started_at=now,
            target_question_count=1,
            current_book_id=question.workbook_book_id,
            current_page=question.source_page,
            llm_model=self._active_llm_model(),
        )
        item = self._practice_item_from_workbook_question(question)
        item.session_id = session.session_id
        self.repository.save_practice_session(session)
        self.repository.save_practice_items(session.session_id, [item])
        pending_actions = self._practice_pending_actions(profile.exam_id, session, item)
        state = self._save_exam_conversation_state(
            profile.exam_id,
            conversation_id,
            status="waiting_answer",
            session_id=session.session_id,
            chapter_id=plan.chapter_id,
            active_item_id=item.item_id,
            current_book_id=question.workbook_book_id,
            current_book_role="workbook",
            pending_actions=pending_actions,
        )
        self._record_exam_conversation_event(
            profile.exam_id,
            conversation_id,
            "workbook_question_opened",
            session_id=session.session_id,
            chapter_id=plan.chapter_id,
            item_id=item.item_id,
            payload={"question_id": question.question_id, "workbook_book_id": question.workbook_book_id, "source_page": question.source_page},
        )
        return {
            "ok": True,
            "exam_id": profile.exam_id,
            "chapter": self._chapter_plan_context(plan),
            "session": self._practice_session_context(session),
            "question": self._workbook_question_context(question),
            "active_item": self._practice_item_context(item),
            "open_action": self._practice_item_open_action(item),
            "pending_actions": pending_actions,
            "conversation_state": self._conversation_state_context(state),
            "message": self._format_workbook_question_message(question, plan),
        }

    def submit_conversation_practice_answer(
        self,
        *,
        conversation_id: str = "",
        exam_id: str = "",
        session_id: str = "",
        item_id: str = "",
        user_answer: str = "",
    ) -> dict[str, Any]:
        state = self._resolve_exam_conversation_state(exam_id, conversation_id)
        clean_session_id = str(session_id or getattr(state, "session_id", "") or "").strip()
        clean_item_id = str(item_id or getattr(state, "active_item_id", "") or "").strip()
        if not clean_session_id:
            raise ValueError("session_id is required")
        if not clean_item_id:
            raise ValueError("item_id is required")
        item = self.submit_practice_answer(clean_session_id, clean_item_id, user_answer)
        session = self._require_session(clean_session_id)
        items = self.repository.list_practice_items(clean_session_id)
        next_item = self._first_pending_practice_item(items, exclude_item_id=item.item_id)
        next_status = "waiting_answer" if next_item is not None else "summarizing"
        pending_actions = self._practice_pending_actions(session.exam_id, session, next_item)
        state = self._save_exam_conversation_state(
            session.exam_id,
            conversation_id or getattr(state, "conversation_id", ""),
            status=next_status,
            session_id=session.session_id,
            chapter_id=session.chapter_id,
            active_item_id=str(getattr(next_item, "item_id", "") or ""),
            current_book_id=str(getattr(next_item, "source_book_id", "") or session.current_book_id or ""),
            current_book_role="workbook" if session.source_mode == "workbook" else "main_textbook",
            pending_actions=pending_actions,
        )
        self._record_exam_conversation_event(
            session.exam_id,
            conversation_id or getattr(state, "conversation_id", ""),
            "answer_submitted",
            session_id=session.session_id,
            chapter_id=session.chapter_id,
            item_id=item.item_id,
            payload={"status": item.status, "score_obtained": item.score_obtained, "score_total": item.score_total},
        )
        self._record_exam_conversation_event(
            session.exam_id,
            conversation_id or getattr(state, "conversation_id", ""),
            "item_graded",
            session_id=session.session_id,
            chapter_id=session.chapter_id,
            item_id=item.item_id,
            payload={"feedback": item.feedback, "next_item_id": str(getattr(next_item, "item_id", "") or "")},
        )
        return {
            "ok": True,
            "session": self._practice_session_context(session),
            "graded_item": self._practice_item_context(item),
            "next_item": self._practice_item_context(next_item),
            "open_action": self._practice_item_open_action(next_item),
            "pending_actions": pending_actions,
            "conversation_state": self._conversation_state_context(state),
            "message": self._format_practice_grade_message(item, next_item),
        }

    def next_conversation_practice_item(
        self,
        *,
        conversation_id: str = "",
        exam_id: str = "",
        session_id: str = "",
    ) -> dict[str, Any]:
        state = self._resolve_exam_conversation_state(exam_id, conversation_id)
        clean_session_id = str(session_id or getattr(state, "session_id", "") or "").strip()
        if not clean_session_id:
            raise ValueError("session_id is required")
        session = self._require_session(clean_session_id)
        items = self.repository.list_practice_items(clean_session_id)
        active_item = self._first_pending_practice_item(items)
        pending_actions = self._practice_pending_actions(session.exam_id, session, active_item)
        state = self._save_exam_conversation_state(
            session.exam_id,
            conversation_id or getattr(state, "conversation_id", ""),
            status="waiting_answer" if active_item is not None else "summarizing",
            session_id=session.session_id,
            chapter_id=session.chapter_id,
            active_item_id=str(getattr(active_item, "item_id", "") or ""),
            current_book_id=str(getattr(active_item, "source_book_id", "") or session.current_book_id or ""),
            current_book_role="workbook" if session.source_mode == "workbook" else "main_textbook",
            pending_actions=pending_actions,
        )
        return {
            "ok": active_item is not None,
            "session": self._practice_session_context(session),
            "active_item": self._practice_item_context(active_item),
            "open_action": self._practice_item_open_action(active_item),
            "pending_actions": pending_actions,
            "conversation_state": self._conversation_state_context(state),
        }

    def finish_conversation_practice_session(
        self,
        *,
        conversation_id: str = "",
        exam_id: str = "",
        session_id: str = "",
        reason: str = "completed",
    ) -> dict[str, Any]:
        state = self._resolve_exam_conversation_state(exam_id, conversation_id)
        clean_session_id = str(session_id or getattr(state, "session_id", "") or "").strip()
        if not clean_session_id:
            raise ValueError("session_id is required")
        evaluation = self.finish_practice_session(clean_session_id, reason=reason)
        session = self._require_session(clean_session_id)
        snapshot = self.build_mastery_snapshot(session.exam_id)
        snapshot_message = self._format_mastery_snapshot_message(snapshot)
        state = self._save_exam_conversation_state(
            session.exam_id,
            conversation_id or getattr(state, "conversation_id", ""),
            status="idle",
            session_id=session.session_id,
            chapter_id=session.chapter_id,
            active_item_id="",
            current_book_id=session.current_book_id,
            current_book_role="workbook" if session.source_mode == "workbook" else "main_textbook",
            pending_actions=list(snapshot.get("pending_actions", []) or []),
        )
        self._record_exam_conversation_event(
            session.exam_id,
            conversation_id or getattr(state, "conversation_id", ""),
            "session_finished",
            session_id=session.session_id,
            chapter_id=session.chapter_id,
            payload={"source_mode": session.source_mode, "reason": reason, "evaluation": self._practice_evaluation_context(evaluation)},
        )
        self._record_exam_conversation_event(
            session.exam_id,
            conversation_id or getattr(state, "conversation_id", ""),
            "mastery_updated",
            session_id=session.session_id,
            chapter_id=session.chapter_id,
            payload={"snapshot_summary": dict(snapshot.get("summary", {}) or {})},
        )
        return {
            "ok": True,
            "session": self._practice_session_context(session),
            "evaluation": self._practice_evaluation_context(evaluation),
            "mastery_snapshot": snapshot,
            "mastery_snapshot_message": snapshot_message,
            "conversation_state": self._conversation_state_context(state),
            "message": evaluation.next_action,
        }

    def recommend_feedback_tools(self, exam_id: str) -> list[FeedbackToolRecommendation]:
        profile = self._require_profile(exam_id)
        plans = self.repository.list_chapter_plans(profile.exam_id)
        text = " ".join(
            [
                profile.syllabus_text,
                profile.question_type_text,
                profile.score_distribution_text,
                profile.past_paper_text,
                " ".join(" ".join(plan.question_types or []) for plan in plans),
            ]
        ).lower()
        has_objective = any(
            token in text
            for token in [
                "blank",
                "choice",
                "judgement",
                "objective",
                "填空",
                "选择",
                "判断",
                "客观",
            ]
        )
        has_subjective = any(
            token in text
            for token in [
                "calculation",
                "short_answer",
                "essay",
                "subjective",
                "计算",
                "简答",
                "论述",
                "主观",
            ]
        )
        if not has_objective and not has_subjective:
            has_objective = True
            has_subjective = True

        bindings = [binding for binding in self.repository.list_book_bindings(profile.exam_id) if binding.status == "active"]
        batches = self.repository.list_anki_export_batches(profile.exam_id)
        recommendations: list[FeedbackToolRecommendation] = []
        if has_objective:
            recommendations.append(
                FeedbackToolRecommendation(
                    tool_id="anki",
                    label="Anki 题卡",
                    reason="题型中包含客观题、填空题或概念回忆，适合用间隔重复巩固。",
                    status="configured" if batches else "recommended",
                    action="导出章节 Anki 题卡" if not batches else "继续导出或查看历史批次",
                )
            )
        if has_subjective:
            recommendations.append(
                FeedbackToolRecommendation(
                    tool_id="workbook",
                    label="习题分册",
                    reason="题型中包含简答、计算、论述或其他主观题，建议绑定真实习题来源。",
                    status="configured" if bindings else "recommended",
                    action="绑定习题分册" if not bindings else "从习题分册开始练习",
                )
            )
        recommendations.append(
            FeedbackToolRecommendation(
                tool_id="internal_practice",
                label="章节练习",
                reason="可直接基于章节内容生成或抽取题目，用于快速更新掌握度。",
                status="available" if profile.status == "active" else "pending",
                action="开始章节练习" if profile.status == "active" else "先确认章节计划",
            )
        )
        return recommendations

    def start_practice_session(
        self,
        exam_id: str,
        chapter_id: str,
        source_mode: str = "auto",
        target_question_count: int = 5,
    ) -> PracticeSession:
        profile = self._require_active_profile(exam_id)
        plan = self._require_chapter_plan(profile.exam_id, chapter_id)
        clean_source = str(source_mode or "auto").strip().lower()
        binding = self._active_workbook_binding(profile.exam_id)
        if clean_source == "auto":
            clean_source = "workbook" if binding else "generated"
        if clean_source not in {"generated", "workbook", "anki_export", "manual"}:
            clean_source = "generated"
        current_book_id = binding.workbook_book_id if clean_source == "workbook" and binding else profile.main_book_id
        session = PracticeSession(
            exam_id=profile.exam_id,
            chapter_id=plan.chapter_id,
            source_mode=clean_source,
            status="running",
            started_at=time.time(),
            target_question_count=max(1, min(int(target_question_count or self.recommended_practice_count(profile.exam_id, plan.chapter_id, 5)), 30)),
            current_book_id=current_book_id,
            current_page=plan.page_start,
            llm_model=self._active_llm_model(),
        )
        self.repository.save_practice_session(session)
        return session

    def generate_or_select_practice_items(self, session_id: str) -> list[PracticeItem]:
        session = self._require_session(session_id)
        profile = self._require_profile(session.exam_id)
        plan = self._require_chapter_plan(profile.exam_id, session.chapter_id)
        context_book_id = session.current_book_id or profile.main_book_id
        difficulty = self.get_exam_difficulty_profile(profile.exam_id)
        context = ""
        if session.source_mode == "workbook":
            indexed_questions = self.repository.list_workbook_question_index(
                profile.exam_id,
                chapter_id=plan.chapter_id,
                workbook_book_id=context_book_id,
                status="active",
            )
            if not indexed_questions:
                try:
                    self.build_workbook_question_index(profile.exam_id, workbook_book_id=context_book_id, chapter_id=plan.chapter_id)
                except Exception:
                    pass
                indexed_questions = self.repository.list_workbook_question_index(
                    profile.exam_id,
                    chapter_id=plan.chapter_id,
                    workbook_book_id=context_book_id,
                    status="active",
                )
            if indexed_questions:
                result = self.planner.plan_practice_items_from_workbook_index(
                    profile,
                    plan,
                    indexed_questions,
                    session.target_question_count,
                    difficulty_profile=difficulty,
                )
                items = list(result.items or [])
                for item in items:
                    item.session_id = session.session_id
                    item.source_book_id = item.source_book_id or context_book_id
                session.source_mode = "workbook"
                session.status = "running"
                session.completed_question_count = 0
                if items:
                    session.current_book_id = items[0].source_book_id
                    session.current_page = items[0].source_page
                self.repository.save_practice_session(session)
                self.repository.save_practice_items(session.session_id, items)
                return items
            context = self._get_book_context(context_book_id, page_start=plan.page_start, page_end=plan.page_end, max_chars=6000)
        result = self.planner.plan_practice_items(profile, plan, context, session.target_question_count, difficulty_profile=difficulty)
        items = list(result.items or [])
        for item in items:
            item.session_id = session.session_id
            if session.source_mode == "workbook":
                item.source_book_id = context_book_id
        session.source_mode = result.source_mode if result.source_mode in {"generated", "workbook"} else session.source_mode
        session.status = "running"
        session.completed_question_count = 0
        self.repository.save_practice_session(session)
        self.repository.save_practice_items(session.session_id, items)
        return items

    def submit_practice_answer(
        self,
        session_id: str,
        item_id: str,
        user_answer: str,
    ) -> PracticeItem:
        session = self._require_session(session_id)
        items = self.repository.list_practice_items(session.session_id)
        target = None
        for item in items:
            if item.item_id == str(item_id or "").strip():
                target = item
                break
        if target is None:
            raise ValueError("practice item not found")
        grade = self.planner.grade_answer(target, user_answer)
        target.user_answer = str(user_answer or "").strip()
        target.score_obtained = grade.score_obtained
        target.score_total = grade.score_total
        target.feedback = grade.feedback
        target.status = "mistake" if grade.should_mark_mistake else "graded"
        self.repository.save_practice_items(session.session_id, items)
        session.completed_question_count = len([item for item in items if item.status in {"graded", "mistake", "skipped"}])
        session.score_total = sum(float(item.score_total or 0.0) for item in items if item.score_obtained is not None)
        session.score_obtained = sum(float(item.score_obtained or 0.0) for item in items if item.score_obtained is not None)
        self.repository.save_practice_session(session)
        if grade.should_mark_mistake:
            self.repository.save_mistake_record(
                MistakeRecord(
                    exam_id=session.exam_id,
                    chapter_id=session.chapter_id,
                    session_id=session.session_id,
                    item_id=target.item_id,
                    question_type=target.question_type,
                    question_text=target.question_text,
                    user_answer=target.user_answer,
                    reference_answer=target.reference_answer,
                    error_reason=grade.error_reason,
                    source_book_id=target.source_book_id,
                    source_page=target.source_page,
                    status="open",
                    created_at=time.time(),
                )
            )
        return target

    def finish_practice_session(
        self,
        session_id: str,
        reason: str = "completed",
    ) -> PracticeEvaluation:
        session = self._require_session(session_id)
        session.ended_at = time.time()
        session.status = "completed" if str(reason or "completed").strip() == "completed" else "aborted"
        items = self.repository.list_practice_items(session.session_id)
        evaluation = self.planner.summarize_session(session, items)
        session.summary = evaluation.next_action
        session.score_total = sum(float(item.score_total or 0.0) for item in items if item.score_obtained is not None)
        session.score_obtained = sum(float(item.score_obtained or 0.0) for item in items if item.score_obtained is not None)
        self.repository.save_practice_session(session)
        self._update_mastery_from_evaluation(session, evaluation)
        return evaluation

    def list_mistakes(
        self,
        exam_id: str,
        chapter_id: str | None = None,
        status: str | None = None,
    ) -> list[MistakeRecord]:
        rows = self.repository.list_mistake_records(exam_id)
        clean_chapter_id = str(chapter_id or "").strip()
        clean_status = str(status or "").strip()
        if clean_chapter_id:
            rows = [row for row in rows if row.chapter_id == clean_chapter_id]
        if clean_status:
            rows = [row for row in rows if row.status == clean_status]
        return rows

    def update_mistake_status(self, mistake_id: str, status: str) -> MistakeRecord:
        clean_id = str(mistake_id or "").strip()
        clean_status = str(status or "").strip()
        if clean_status not in {"open", "reviewing", "resolved", "ignored"}:
            raise ValueError("invalid mistake status")
        for profile in self.repository.list_exam_profiles():
            for mistake in self.repository.list_mistake_records(profile.exam_id):
                if mistake.mistake_id != clean_id:
                    continue
                mistake.status = clean_status
                mistake.resolved_at = time.time() if clean_status == "resolved" else mistake.resolved_at
                self.repository.save_mistake_record(mistake)
                return mistake
        raise ValueError("mistake not found")

    def preview_chapter_anki_export(
        self,
        exam_id: str,
        chapter_id: str,
        deck_name: str | None = None,
        card_count: int = 20,
        card_types: list[str] | None = None,
    ) -> AnkiExportPreview:
        profile = self._require_active_profile(exam_id)
        plan = self._require_chapter_plan(profile.exam_id, chapter_id)
        context = self._get_book_context(profile.main_book_id, page_start=plan.page_start, page_end=plan.page_end, max_chars=10000)
        mistakes = self.list_mistakes(profile.exam_id, plan.chapter_id, status="open")
        difficulty = self.get_exam_difficulty_profile(profile.exam_id)
        effective_card_types = card_types or self._anki_card_types_from_difficulty(difficulty, plan)
        card_plan = self.planner.plan_anki_cards(
            profile,
            plan,
            context,
            card_count=card_count,
            card_types=effective_card_types,
            mistakes=mistakes,
            difficulty_profile=difficulty,
        )
        final_deck_name = str(deck_name or card_plan.deck_name or "").strip()
        cards = self.anki_export_service.normalize_cards(card_plan.cards, deck_name=final_deck_name)
        warnings = list(card_plan.warnings or [])
        self.repository.save_anki_card_drafts(profile.exam_id, plan.chapter_id, cards)
        return AnkiExportPreview(
            exam_id=profile.exam_id,
            chapter_id=plan.chapter_id,
            deck_name=final_deck_name,
            cards=cards,
            warnings=warnings,
            can_export_to_anki=True,
            can_fallback_to_csv=False,
        )

    def confirm_chapter_anki_export(
        self,
        exam_id: str,
        chapter_id: str,
        cards: list[AnkiCardDraft],
        deck_name: str,
    ) -> AnkiExportResult:
        profile = self._require_active_profile(exam_id)
        plan = self._require_chapter_plan(profile.exam_id, chapter_id)
        normalized_cards = self.anki_export_service.normalize_cards(cards, deck_name=deck_name)
        for card in normalized_cards:
            card.exam_id = profile.exam_id
            card.chapter_id = plan.chapter_id
            card.user_confirmed = True
        result = self.anki_export_service.export_cards(
            normalized_cards,
            deck_name=deck_name,
        )
        result.batch.profile_id = self._profile_id()
        result.batch.exam_id = profile.exam_id
        result.batch.chapter_id = plan.chapter_id
        if not result.batch.deck_name:
            result.batch.deck_name = str(deck_name or "").strip()
        self.repository.save_anki_export_batch(result.batch)
        self.repository.save_anki_card_drafts(profile.exam_id, plan.chapter_id, normalized_cards)
        return result

    def list_anki_export_batches(
        self,
        exam_id: str,
        chapter_id: str | None = None,
    ) -> list[AnkiExportBatch]:
        rows = self.repository.list_anki_export_batches(exam_id, chapter_id)
        return sorted(rows, key=lambda row: float(row.exported_at or row.created_at or 0.0), reverse=True)

    def start_anki_practice_run(
        self,
        exam_id: str,
        chapter_id: str,
        batch_id: str | None = None,
    ) -> ExternalPracticeRun:
        profile = self._require_active_profile(exam_id)
        plan = self._require_chapter_plan(profile.exam_id, chapter_id)
        batch = self._select_anki_batch(profile.exam_id, plan.chapter_id, batch_id)
        card_ids = self._card_ids_for_batch(batch)
        if not card_ids:
            raise ValueError("selected Anki export batch has no card ids")
        snapshot = self._collect_anki_card_snapshot(card_ids)
        snapshot["card_metadata"] = self._anki_card_metadata_for_batch(
            profile.exam_id,
            plan.chapter_id,
            batch,
            card_ids,
        )
        now = time.time()
        run = ExternalPracticeRun(
            profile_id=self._profile_id(),
            exam_id=profile.exam_id,
            chapter_id=plan.chapter_id,
            batch_id=batch.batch_id,
            tool_id="anki",
            status="running",
            started_at=now,
            target_card_count=len(card_ids),
            card_ids=card_ids,
            note_ids=list(batch.note_ids or []),
            deck_name=batch.deck_name,
            connection_status="connected",
            start_snapshot=snapshot,
            last_snapshot=snapshot,
            message=f"Anki practice started with {len(card_ids)} cards.",
            created_at=now,
            updated_at=now,
        )
        self.repository.save_external_practice_run(run)
        return run

    def refresh_anki_practice_run(
        self,
        run_id: str,
        *,
        auto_complete: bool = False,
    ) -> ExternalPracticeRun:
        run = self._require_external_practice_run(run_id)
        if run.tool_id != "anki":
            raise ValueError("only Anki external practice runs can be refreshed")
        if run.status in {"completed", "aborted"} and str(run.session_id or "").strip():
            return run
        if not run.card_ids:
            run.status = "failed"
            run.connection_status = "disconnected"
            run.error = "external practice run has no card ids"
            run.message = run.error
            self.repository.save_external_practice_run(run)
            return run
        try:
            snapshot = self._collect_anki_card_snapshot(run.card_ids)
        except Exception as exc:
            run.connection_status = "disconnected"
            run.error = self.anki_export_service._format_connect_error(exc)
            run.message = (
                f"{run.error} 已保留本轮 Anki 练习，可稍后刷新恢复同步，"
                "或手动结束已同步部分。"
            )
            self.repository.save_external_practice_run(run)
            return run
        snapshot["card_metadata"] = self._anki_card_metadata_for_run(run)
        self._apply_anki_snapshot_to_run(run, snapshot)
        if auto_complete and run.target_card_count > 0 and run.completed_card_count >= run.target_card_count:
            self._finalize_external_run(run, reason="completed")
        self.repository.save_external_practice_run(run)
        return run

    def finish_anki_practice_run(
        self,
        run_id: str,
        reason: str = "completed",
    ) -> ExternalPracticeRun:
        run = self.refresh_anki_practice_run(run_id, auto_complete=False)
        clean_reason = str(reason or "completed").strip().lower()
        if clean_reason not in {"completed", "aborted"}:
            clean_reason = "completed"
        self._finalize_external_run(run, reason=clean_reason)
        self.repository.save_external_practice_run(run)
        return run

    def list_external_practice_runs(
        self,
        exam_id: str,
        chapter_id: str | None = None,
    ) -> list[ExternalPracticeRun]:
        rows = self.repository.list_external_practice_runs(exam_id, chapter_id)
        return sorted(rows, key=lambda row: float(row.started_at or 0.0), reverse=True)

    def open_external_practice_in_anki(self, run_id: str) -> dict[str, Any]:
        run = self._require_external_practice_run(run_id)
        batch = self._batch_for_run(run)
        if batch is None:
            return {"ok": False, "message": "Anki export batch not found.", "error": "batch not found"}
        return self.anki_export_service.open_export_in_anki(batch)

    def _update_mastery_from_evaluation(self, session: PracticeSession, evaluation: PracticeEvaluation) -> None:
        records = {item.chapter_id: item for item in self.repository.list_mastery_records(session.exam_id)}
        record = records.get(session.chapter_id) or MasteryRecord(exam_id=session.exam_id, chapter_id=session.chapter_id)
        old_score = float(record.score or 0.0)
        new_score = max(0.0, min(1.0, old_score + float(evaluation.mastery_delta or 0.0)))
        if record.status == "unknown":
            new_score = max(new_score, float(evaluation.score_rate or 0.0))
        record.score = round(new_score, 4)
        record.status = evaluation.suggested_mastery_status
        record.confidence = min(1.0, float(record.confidence or 0.0) + 0.2)
        record.practice_count = int(record.practice_count or 0) + 1
        record.mistake_count = len(self.list_mistakes(session.exam_id, session.chapter_id, status="open"))
        record.last_session_id = session.session_id
        record.last_practiced_at = float(session.ended_at or time.time())
        record.updated_at = time.time()
        self.repository.save_mastery_record(record)

    def _save_exam_conversation_state(
        self,
        exam_id: str,
        conversation_id: str = "",
        *,
        status: str = "idle",
        session_id: str = "",
        run_id: str = "",
        chapter_id: str = "",
        active_item_id: str = "",
        current_book_id: str = "",
        current_book_role: str = "",
        pending_actions: list[dict[str, Any]] | None = None,
    ) -> ExamConversationState:
        clean_exam_id = str(exam_id or "").strip()
        clean_conversation_id = str(conversation_id or "").strip()
        existing = self.repository.get_exam_conversation_state(clean_exam_id, clean_conversation_id)
        state = existing or ExamConversationState(
            profile_id=self._profile_id(),
            exam_id=clean_exam_id,
            conversation_id=clean_conversation_id,
        )
        if status:
            state.status = str(status or "idle")
        for attr, value in {
            "session_id": session_id,
            "run_id": run_id,
            "chapter_id": chapter_id,
            "active_item_id": active_item_id,
            "current_book_id": current_book_id,
            "current_book_role": current_book_role,
        }.items():
            setattr(state, attr, str(value or "").strip())
        if pending_actions is not None:
            state.pending_actions = [dict(item) for item in list(pending_actions or []) if isinstance(item, dict)]
        self.repository.save_exam_conversation_state(state)
        return state

    def _record_exam_conversation_event(
        self,
        exam_id: str,
        conversation_id: str = "",
        event_type: str = "",
        *,
        session_id: str = "",
        run_id: str = "",
        chapter_id: str = "",
        item_id: str = "",
        payload: dict[str, Any] | None = None,
    ) -> ExamConversationEvent:
        event = ExamConversationEvent(
            profile_id=self._profile_id(),
            exam_id=str(exam_id or "").strip(),
            conversation_id=str(conversation_id or "").strip(),
            event_type=str(event_type or "").strip(),
            session_id=str(session_id or "").strip(),
            run_id=str(run_id or "").strip(),
            chapter_id=str(chapter_id or "").strip(),
            item_id=str(item_id or "").strip(),
            payload=dict(payload or {}),
            created_at=time.time(),
        )
        self.repository.append_exam_conversation_event(event)
        return event

    def _resolve_exam_conversation_state(self, exam_id: str = "", conversation_id: str = "") -> ExamConversationState | None:
        clean_exam_id = str(exam_id or "").strip()
        clean_conversation_id = str(conversation_id or "").strip()
        if clean_exam_id:
            return self.repository.get_exam_conversation_state(clean_exam_id, clean_conversation_id)
        if clean_conversation_id:
            for profile in self.repository.list_exam_profiles(self._profile_id()):
                state = self.repository.get_exam_conversation_state(profile.exam_id, clean_conversation_id)
                if state is not None:
                    return state
        return None

    def _conversation_state_context(self, state: ExamConversationState | None) -> dict[str, Any]:
        if state is None:
            return {}
        return {
            "state_id": str(getattr(state, "state_id", "") or ""),
            "exam_id": str(getattr(state, "exam_id", "") or ""),
            "conversation_id": str(getattr(state, "conversation_id", "") or ""),
            "current_book_id": str(getattr(state, "current_book_id", "") or ""),
            "current_book_role": str(getattr(state, "current_book_role", "") or ""),
            "status": str(getattr(state, "status", "") or ""),
            "session_id": str(getattr(state, "session_id", "") or ""),
            "run_id": str(getattr(state, "run_id", "") or ""),
            "chapter_id": str(getattr(state, "chapter_id", "") or ""),
            "active_item_id": str(getattr(state, "active_item_id", "") or ""),
            "pending_actions": [dict(item) for item in list(getattr(state, "pending_actions", []) or []) if isinstance(item, dict)],
            "updated_at": float(getattr(state, "updated_at", 0.0) or 0.0),
        }

    def _chapter_plan_context(self, plan: ExamChapterPlan | None) -> dict[str, Any]:
        if plan is None:
            return {}
        evidence = [dict(row) for row in list(getattr(plan, "evidence", []) or []) if isinstance(row, dict)]
        syllabus_refs = [dict(row) for row in list(getattr(plan, "syllabus_refs", []) or []) if isinstance(row, dict)]
        past_paper_refs = [dict(row) for row in list(getattr(plan, "past_paper_refs", []) or []) if isinstance(row, dict)]
        textbook_refs = [dict(row) for row in list(getattr(plan, "textbook_refs", []) or []) if isinstance(row, dict)]
        return {
            "chapter_id": str(getattr(plan, "chapter_id", "") or ""),
            "title": str(getattr(plan, "title", "") or ""),
            "page_start": getattr(plan, "page_start", None),
            "page_end": getattr(plan, "page_end", None),
            "weight_percent": float(getattr(plan, "weight_percent", 0.0) or 0.0),
            "question_types": list(getattr(plan, "question_types", []) or []),
            "confidence": float(getattr(plan, "confidence", 0.0) or 0.0),
            "planning_mode": str(getattr(plan, "planning_mode", "") or "legacy"),
            "low_confidence_reason": str(getattr(plan, "low_confidence_reason", "") or ""),
            "user_confirmed": bool(getattr(plan, "user_confirmed", False)),
            "evidence": evidence[:5],
            "syllabus_refs": syllabus_refs[:5],
            "past_paper_refs": past_paper_refs[:5],
            "textbook_refs": textbook_refs[:5],
        }

    def _mistake_record_context(self, mistake: MistakeRecord | None) -> dict[str, Any]:
        if mistake is None:
            return {}

        def _short(value: Any, max_chars: int = 180) -> str:
            text = str(value or "").strip()
            if len(text) <= max_chars:
                return text
            return text[: max(0, max_chars - 3)].rstrip() + "..."

        return {
            "mistake_id": str(getattr(mistake, "mistake_id", "") or ""),
            "chapter_id": str(getattr(mistake, "chapter_id", "") or ""),
            "session_id": str(getattr(mistake, "session_id", "") or ""),
            "item_id": str(getattr(mistake, "item_id", "") or ""),
            "question_type": str(getattr(mistake, "question_type", "") or ""),
            "question_text": _short(getattr(mistake, "question_text", "")),
            "error_reason": _short(getattr(mistake, "error_reason", ""), 140),
            "source_book_id": str(getattr(mistake, "source_book_id", "") or ""),
            "source_page": getattr(mistake, "source_page", None),
            "status": str(getattr(mistake, "status", "") or ""),
            "created_at": float(getattr(mistake, "created_at", 0.0) or 0.0),
        }

    def _practice_item_context(self, item: PracticeItem | None) -> dict[str, Any]:
        if item is None:
            return {}
        return {
            "item_id": str(getattr(item, "item_id", "") or ""),
            "session_id": str(getattr(item, "session_id", "") or ""),
            "question_type": str(getattr(item, "question_type", "") or ""),
            "question_text": str(getattr(item, "question_text", "") or ""),
            "reference_answer": str(getattr(item, "reference_answer", "") or ""),
            "rubric": [dict(row) for row in list(getattr(item, "rubric", []) or []) if isinstance(row, dict)],
            "source_book_id": str(getattr(item, "source_book_id", "") or ""),
            "source_page": getattr(item, "source_page", None),
            "source_excerpt": str(getattr(item, "source_excerpt", "") or ""),
            "user_answer": str(getattr(item, "user_answer", "") or ""),
            "score_obtained": getattr(item, "score_obtained", None),
            "score_total": float(getattr(item, "score_total", 0.0) or 0.0),
            "feedback": str(getattr(item, "feedback", "") or ""),
            "status": str(getattr(item, "status", "") or ""),
        }

    def _workbook_question_context(self, question: WorkbookQuestionIndex | None) -> dict[str, Any]:
        if question is None:
            return {}
        return {
            "question_id": str(getattr(question, "question_id", "") or ""),
            "exam_id": str(getattr(question, "exam_id", "") or ""),
            "chapter_id": str(getattr(question, "chapter_id", "") or ""),
            "workbook_book_id": str(getattr(question, "workbook_book_id", "") or ""),
            "workbook_title": self._book_title(str(getattr(question, "workbook_book_id", "") or "")),
            "question_type": str(getattr(question, "question_type", "") or ""),
            "objective": bool(getattr(question, "objective", False)),
            "question_text": str(getattr(question, "question_text", "") or ""),
            "reference_answer": str(getattr(question, "reference_answer", "") or ""),
            "source_page": getattr(question, "source_page", None),
            "source_excerpt": str(getattr(question, "source_excerpt", "") or ""),
            "locator_text": str(getattr(question, "locator_text", "") or ""),
        }

    def _practice_evaluation_context(self, evaluation: PracticeEvaluation | None) -> dict[str, Any]:
        if evaluation is None:
            return {}
        return {
            "evaluation_id": str(getattr(evaluation, "evaluation_id", "") or ""),
            "session_id": str(getattr(evaluation, "session_id", "") or ""),
            "chapter_id": str(getattr(evaluation, "chapter_id", "") or ""),
            "score_rate": float(getattr(evaluation, "score_rate", 0.0) or 0.0),
            "accuracy_rate": float(getattr(evaluation, "accuracy_rate", 0.0) or 0.0),
            "mastery_delta": float(getattr(evaluation, "mastery_delta", 0.0) or 0.0),
            "suggested_mastery_status": str(getattr(evaluation, "suggested_mastery_status", "") or ""),
            "strengths": list(getattr(evaluation, "strengths", []) or []),
            "weaknesses": list(getattr(evaluation, "weaknesses", []) or []),
            "next_action": str(getattr(evaluation, "next_action", "") or ""),
        }

    def _external_practice_run_context(self, run: ExternalPracticeRun | None) -> dict[str, Any]:
        if run is None:
            return {}
        return {
            "run_id": str(getattr(run, "run_id", "") or ""),
            "exam_id": str(getattr(run, "exam_id", "") or ""),
            "chapter_id": str(getattr(run, "chapter_id", "") or ""),
            "batch_id": str(getattr(run, "batch_id", "") or ""),
            "tool_id": str(getattr(run, "tool_id", "") or ""),
            "status": str(getattr(run, "status", "") or ""),
            "started_at": float(getattr(run, "started_at", 0.0) or 0.0),
            "ended_at": float(getattr(run, "ended_at", 0.0) or 0.0),
            "target_card_count": int(getattr(run, "target_card_count", 0) or 0),
            "reviewed_card_count": int(getattr(run, "reviewed_card_count", 0) or 0),
            "correct_count": int(getattr(run, "correct_count", 0) or 0),
            "incorrect_count": int(getattr(run, "incorrect_count", 0) or 0),
            "accuracy_rate": float(getattr(run, "accuracy_rate", 0.0) or 0.0),
            "deck_name": str(getattr(run, "deck_name", "") or ""),
            "connection_status": str(getattr(run, "connection_status", "") or ""),
            "session_id": str(getattr(run, "session_id", "") or ""),
            "message": str(getattr(run, "message", "") or ""),
            "error": str(getattr(run, "error", "") or ""),
        }

    def _anki_preview_context(self, preview: AnkiExportPreview | None) -> dict[str, Any]:
        if preview is None:
            return {}
        return {
            "exam_id": str(getattr(preview, "exam_id", "") or ""),
            "chapter_id": str(getattr(preview, "chapter_id", "") or ""),
            "deck_name": str(getattr(preview, "deck_name", "") or ""),
            "warnings": list(getattr(preview, "warnings", []) or []),
            "cards": [
                {
                    "draft_id": str(getattr(card, "draft_id", "") or ""),
                    "card_type": str(getattr(card, "card_type", "") or ""),
                    "front": str(getattr(card, "front", "") or ""),
                    "back": str(getattr(card, "back", "") or ""),
                    "source_page": getattr(card, "source_page", None),
                }
                for card in list(getattr(preview, "cards", []) or [])[:12]
            ],
        }

    def _first_pending_practice_item(
        self,
        items: list[PracticeItem],
        *,
        exclude_item_id: str = "",
    ) -> PracticeItem | None:
        blocked = str(exclude_item_id or "").strip()
        for item in list(items or []):
            if blocked and str(getattr(item, "item_id", "") or "") == blocked:
                continue
            if str(getattr(item, "status", "") or "") in {"unanswered", "created", ""}:
                return item
        return None

    def _practice_item_open_action(self, item: PracticeItem | None) -> dict[str, Any]:
        if item is None:
            return {}
        book_id = str(getattr(item, "source_book_id", "") or "").strip()
        source_page = getattr(item, "source_page", None)
        if not book_id or source_page is None:
            return {}
        return {
            "type": "open_exam_source_page",
            "book_id": book_id,
            "page": source_page,
            "focus_text": str(getattr(item, "source_excerpt", "") or getattr(item, "question_text", "") or ""),
            "label": "打开题源页",
        }

    def _practice_pending_actions(
        self,
        exam_id: str,
        session: PracticeSession,
        active_item: PracticeItem | None,
    ) -> list[dict[str, Any]]:
        base = {
            "type": "exam_intent",
            "exam_id": exam_id,
            "session_id": session.session_id,
            "chapter_id": session.chapter_id,
        }
        actions: list[dict[str, Any]] = []
        if active_item is not None:
            actions.append({**base, "intent": "submit_practice_answer", "item_id": active_item.item_id, "label": "提交答案"})
            if self._practice_item_open_action(active_item):
                actions.append({**base, "intent": "open_workbook_question", "item_id": active_item.item_id, "label": "打开题源页"})
        actions.append({**base, "intent": "finish_practice_session", "label": "结束本轮练习"})
        return actions

    def _anki_pending_actions(
        self,
        exam_id: str,
        chapter_id: str,
        run: ExternalPracticeRun | None,
        batch: AnkiExportBatch | None,
    ) -> list[dict[str, Any]]:
        base = {"type": "exam_intent", "exam_id": exam_id, "chapter_id": chapter_id}
        actions: list[dict[str, Any]] = []
        if batch is not None:
            actions.append({**base, "intent": "open_anki_deck", "batch_id": batch.batch_id, "deck_name": batch.deck_name, "label": "打开 Anki 牌组"})
        if run is not None:
            actions.append({**base, "intent": "refresh_anki_run", "run_id": run.run_id, "label": "刷新 Anki 结果"})
            actions.append({**base, "intent": "finish_anki_run", "run_id": run.run_id, "label": "结束 Anki 练习"})
        return actions

    def _anki_open_action(self, run: ExternalPracticeRun | None, batch: AnkiExportBatch | None) -> dict[str, Any]:
        if batch is None:
            return {}
        return {
            "type": "open_anki_deck",
            "deck_name": str(getattr(batch, "deck_name", "") or ""),
            "batch_id": str(getattr(batch, "batch_id", "") or ""),
            "run_id": str(getattr(run, "run_id", "") or "") if run is not None else "",
            "label": "打开 Anki 牌组",
        }

    def _select_workbook_question_for_conversation(
        self,
        exam_id: str,
        chapter_id: str,
        *,
        question_id: str = "",
        workbook_book_id: str = "",
    ) -> WorkbookQuestionIndex:
        clean_question_id = str(question_id or "").strip()
        clean_workbook_id = str(workbook_book_id or "").strip()
        questions = self.repository.list_workbook_question_index(
            exam_id,
            chapter_id=chapter_id,
            workbook_book_id=clean_workbook_id or None,
            status="active",
        )
        if not questions:
            binding = self._active_workbook_binding(exam_id)
            target_workbook = clean_workbook_id or str(getattr(binding, "workbook_book_id", "") or "")
            if target_workbook:
                self.build_workbook_question_index(exam_id, workbook_book_id=target_workbook, chapter_id=chapter_id)
                questions = self.repository.list_workbook_question_index(
                    exam_id,
                    chapter_id=chapter_id,
                    workbook_book_id=target_workbook,
                    status="active",
                )
        if clean_question_id:
            for question in questions:
                if question.question_id == clean_question_id:
                    return question
            raise ValueError("workbook question not found")
        if not questions:
            raise ValueError("no workbook question is available")
        return sorted(
            questions,
            key=lambda item: (
                0 if not bool(getattr(item, "objective", False)) else 1,
                int(getattr(item, "source_page", 0) or 0),
                str(getattr(item, "question_text", "") or ""),
            ),
        )[0]

    def _practice_item_from_workbook_question(self, question: WorkbookQuestionIndex) -> PracticeItem:
        return PracticeItem(
            item_id=str(getattr(question, "question_id", "") or "") or str(time.time_ns()),
            question_type=str(getattr(question, "question_type", "") or "short_answer"),
            question_text=str(getattr(question, "question_text", "") or ""),
            reference_answer=str(getattr(question, "reference_answer", "") or ""),
            rubric=[dict(row) for row in list(getattr(question, "rubric", []) or []) if isinstance(row, dict)],
            source_book_id=str(getattr(question, "workbook_book_id", "") or ""),
            source_page=getattr(question, "source_page", None),
            source_excerpt=str(getattr(question, "source_excerpt", "") or ""),
            score_total=1.0,
            status="unanswered",
        )

    def _format_conversation_practice_message(
        self,
        session: PracticeSession,
        plan: ExamChapterPlan,
        active_item: PracticeItem | None,
        item_count: int,
    ) -> str:
        title = str(getattr(plan, "title", "") or getattr(plan, "chapter_id", "") or "当前章节")
        if active_item is None:
            return f"已进入 {title} 的对话内练习，但暂时没有可用题目。"
        source = "习题分册" if session.source_mode == "workbook" else "章节内容"
        return f"已开始 {title} 的对话内练习，本轮来自{source}，共 {item_count} 题。请直接在当前对话中回答第一题。"

    def _format_workbook_question_message(self, question: WorkbookQuestionIndex, plan: ExamChapterPlan) -> str:
        title = str(getattr(plan, "title", "") or getattr(plan, "chapter_id", "") or "当前章节")
        workbook_title = self._book_title(str(getattr(question, "workbook_book_id", "") or "")) or str(getattr(question, "workbook_book_id", "") or "习题分册")
        page = getattr(question, "source_page", None)
        page_text = f"第 {page} 页" if page is not None else "未定位页码"
        return f"已为 {title} 选中习题分册题目：{workbook_title} / {page_text}。题源页可跳转，答案请继续写在当前对话里。"

    def _format_practice_grade_message(self, item: PracticeItem, next_item: PracticeItem | None) -> str:
        score = item.score_obtained
        total = float(getattr(item, "score_total", 0.0) or 0.0)
        prefix = f"本题得分 {float(score or 0.0):.1f}/{total:.1f}。" if score is not None else "本题已评分。"
        if next_item is not None:
            return f"{prefix} 已准备下一题，请继续在当前对话作答。"
        return f"{prefix} 本轮题目已完成，可以调用结束练习生成总结和掌握度列表。"

    def _practice_session_sort_key(self, session: PracticeSession) -> float:
        return max(float(getattr(session, "ended_at", 0.0) or 0.0), float(getattr(session, "started_at", 0.0) or 0.0))

    def _workbook_question_stats_by_chapter(self, questions: list[WorkbookQuestionIndex]) -> dict[str, dict[str, int]]:
        stats: dict[str, dict[str, int]] = {}
        for question in list(questions or []):
            chapter_id = str(getattr(question, "chapter_id", "") or "")
            if not chapter_id:
                continue
            bucket = stats.setdefault(chapter_id, {"total_count": 0, "objective_count": 0, "subjective_count": 0})
            bucket["total_count"] += 1
            if bool(getattr(question, "objective", False)):
                bucket["objective_count"] += 1
            else:
                bucket["subjective_count"] += 1
        return stats

    def _chapter_has_objective_signal(self, question_types: list[str], workbook_stats: dict[str, Any]) -> bool:
        normalized = {str(item or "").strip().lower() for item in list(question_types or []) if str(item or "").strip()}
        return bool(normalized.intersection(_OBJECTIVE_QUESTION_TYPES)) or int(workbook_stats.get("objective_count", 0) or 0) > 0

    def _chapter_has_subjective_signal(self, question_types: list[str], workbook_stats: dict[str, Any]) -> bool:
        normalized = {str(item or "").strip().lower() for item in list(question_types or []) if str(item or "").strip()}
        return bool(normalized.intersection(_SUBJECTIVE_QUESTION_TYPES)) or int(workbook_stats.get("subjective_count", 0) or 0) > 0

    def _practice_session_context(self, session: PracticeSession | None) -> dict[str, Any]:
        if session is None:
            return {}
        score_total = float(getattr(session, "score_total", 0.0) or 0.0)
        score_obtained = float(getattr(session, "score_obtained", 0.0) or 0.0)
        score_rate = score_obtained / score_total if score_total > 0 else 0.0
        practiced_at = max(float(getattr(session, "ended_at", 0.0) or 0.0), float(getattr(session, "started_at", 0.0) or 0.0))
        return {
            "session_id": str(getattr(session, "session_id", "") or ""),
            "source_mode": str(getattr(session, "source_mode", "") or ""),
            "status": str(getattr(session, "status", "") or ""),
            "started_at": float(getattr(session, "started_at", 0.0) or 0.0),
            "ended_at": float(getattr(session, "ended_at", 0.0) or 0.0),
            "practiced_at": practiced_at,
            "target_question_count": int(getattr(session, "target_question_count", 0) or 0),
            "completed_question_count": int(getattr(session, "completed_question_count", 0) or 0),
            "score_rate": round(score_rate, 4),
            "summary": str(getattr(session, "summary", "") or ""),
        }

    def _suggest_mastery_action(
        self,
        *,
        chapter_id: str,
        score: float,
        weight_percent: float,
        high_weight_threshold: float,
        open_mistake_count: int,
        objective: bool,
        subjective: bool,
        has_workbook: bool,
        workbook_question_count: int,
        anki_batch: AnkiExportBatch | None,
    ) -> dict[str, Any]:
        payload = {"chapter_id": chapter_id}
        if weight_percent >= high_weight_threshold and score < 0.6:
            return {
                "intent": "start_chapter_practice",
                "label": "开始章节练习",
                "reason": "高权重且掌握度偏低，优先用一轮练习拉升。",
                "priority": 100,
                "payload": payload,
            }
        if open_mistake_count > 0:
            return {
                "intent": "review_mistakes",
                "label": "先处理错题",
                "reason": f"仍有 {open_mistake_count} 道未关闭错题，适合先复盘错误原因。",
                "priority": 90,
                "payload": payload,
            }
        if objective and anki_batch is None:
            return {
                "intent": "write_anki_practice_deck",
                "label": "生成 Anki 卡片",
                "reason": "题型偏客观或记忆型，适合用间隔重复巩固。",
                "priority": 80,
                "payload": payload,
            }
        if subjective and has_workbook and workbook_question_count > 0:
            return {
                "intent": "open_workbook_question",
                "label": "进入习题分册题目",
                "reason": "主观题更适合回到真实题源训练作答和评分。",
                "priority": 70,
                "payload": payload,
            }
        if score < 0.75:
            return {
                "intent": "start_chapter_practice",
                "label": "补一轮练习",
                "reason": "掌握度仍未稳定，建议继续小步练习。",
                "priority": 60,
                "payload": payload,
            }
        if objective and anki_batch is not None:
            return {
                "intent": "start_anki_practice_run",
                "label": "继续 Anki 复习",
                "reason": "已有卡片批次，可继续用 Anki 做召回巩固。",
                "priority": 50,
                "payload": payload,
            }
        return {
            "intent": "show_mastery_snapshot",
            "label": "保持复习节奏",
            "reason": "当前章节风险较低，可按计划轮换到下一章节。",
            "priority": 30,
            "payload": payload,
        }

    def _chapter_action_candidates(
        self,
        exam_id: str,
        chapter_id: str,
        *,
        objective: bool,
        subjective: bool,
        has_workbook: bool,
        has_open_mistakes: bool,
        workbook_question_count: int,
    ) -> list[dict[str, Any]]:
        base = {"exam_id": exam_id, "chapter_id": chapter_id}
        actions = [
            {
                "type": "exam_intent",
                "intent": "start_chapter_practice",
                "label": "开始练习",
                "payload": dict(base),
            }
        ]
        if objective:
            actions.append(
                {
                    "type": "exam_intent",
                    "intent": "write_anki_practice_deck",
                    "label": "生成 Anki",
                    "payload": dict(base),
                }
            )
        if has_workbook and (subjective or workbook_question_count > 0):
            actions.append(
                {
                    "type": "exam_intent",
                    "intent": "open_workbook_question",
                    "label": "习题分册题目",
                    "payload": dict(base),
                }
            )
        if has_open_mistakes:
            actions.append(
                {
                    "type": "exam_intent",
                    "intent": "review_mistakes",
                    "label": "复盘错题",
                    "payload": dict(base),
                }
            )
        return actions

    def _chapter_mastery_risk(self, chapter: dict[str, Any]) -> float:
        mastery_gap = 1.0 - max(0.0, min(1.0, float(chapter.get("mastery_score", 0.0) or 0.0)))
        weight_factor = min(1.0, max(0.0, float(chapter.get("weight_percent", 0.0) or 0.0)) / 25.0)
        mistake_factor = min(1.0, max(0, int(chapter.get("open_mistake_count", 0) or 0)) / 3.0)
        return round(mastery_gap * 0.5 + weight_factor * 0.3 + mistake_factor * 0.2, 4)

    def _chapter_attention_reasons(self, chapter: dict[str, Any], high_weight_threshold: float) -> list[str]:
        reasons: list[str] = []
        if (
            float(chapter.get("weight_percent", 0.0) or 0.0) >= high_weight_threshold
            and float(chapter.get("mastery_score", 0.0) or 0.0) < 0.6
        ):
            reasons.append("high_weight_low_mastery")
        if int(chapter.get("open_mistake_count", 0) or 0) > 0:
            reasons.append("mistake_focus")
        if bool(chapter.get("anki_suitable", False)):
            reasons.append("anki_suitable")
        if bool(chapter.get("workbook_subjective_suitable", False)):
            reasons.append("workbook_subjective_suitable")
        if not dict(chapter.get("recent_practice", {}) or {}):
            reasons.append("no_recent_practice")
        return reasons

    def _chapter_refs_for_snapshot(self, chapters: list[dict[str, Any]], limit: int = 6) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for chapter in list(chapters or [])[:limit]:
            rows.append(
                {
                    "chapter_id": str(chapter.get("chapter_id", "") or ""),
                    "title": str(chapter.get("title", "") or ""),
                    "weight_percent": float(chapter.get("weight_percent", 0.0) or 0.0),
                    "mastery_score": float(chapter.get("mastery_score", 0.0) or 0.0),
                    "open_mistake_count": int(chapter.get("open_mistake_count", 0) or 0),
                    "suggested_action": dict(chapter.get("suggested_action", {}) or {}),
                }
            )
        return rows

    def _feedback_tool_context(self, recommendation: FeedbackToolRecommendation) -> dict[str, Any]:
        return {
            "tool_id": str(getattr(recommendation, "tool_id", "") or ""),
            "label": str(getattr(recommendation, "label", "") or ""),
            "reason": str(getattr(recommendation, "reason", "") or ""),
            "status": str(getattr(recommendation, "status", "") or ""),
            "action": str(getattr(recommendation, "action", "") or ""),
        }

    def _format_mastery_snapshot_message(self, snapshot: dict[str, Any]) -> str:
        chapters = [dict(item) for item in list(snapshot.get("chapters", []) or []) if isinstance(item, dict)]
        if not chapters:
            return "## 章节掌握度快照\n\n当前还没有可展示的章节计划或掌握度记录。"
        summary = dict(snapshot.get("summary", {}) or {})
        lines = [
            "## 章节掌握度快照",
            "",
            (
                f"共 {int(summary.get('chapter_count', len(chapters)) or 0)} 个章节，"
                f"平均掌握度 {float(summary.get('average_mastery', 0.0) or 0.0) * 100:.0f}%，"
                f"{int(summary.get('weak_count', 0) or 0)} 个低于 60%。"
            ),
            "",
            "| 章节 | 权重 | 掌握度 | 错题 | 最近练习 | 建议动作 |",
            "| --- | ---: | ---: | ---: | --- | --- |",
        ]
        for chapter in chapters[:8]:
            recent = self._format_recent_practice_label(dict(chapter.get("recent_practice", {}) or {}))
            action = dict(chapter.get("suggested_action", {}) or {})
            lines.append(
                "| "
                + " | ".join(
                    [
                        self._markdown_cell(str(chapter.get("title", "") or chapter.get("chapter_id", "") or "未命名章节")),
                        f"{float(chapter.get('weight_percent', 0.0) or 0.0):.1f}%",
                        f"{float(chapter.get('mastery_score', 0.0) or 0.0) * 100:.0f}%",
                        str(int(chapter.get("open_mistake_count", chapter.get("mistake_count", 0)) or 0)),
                        self._markdown_cell(recent),
                        self._markdown_cell(str(action.get("label", "") or "继续复习")),
                    ]
                )
                + " |"
            )
        if len(chapters) > 8:
            lines.append(f"| 其余章节 | 还有 {len(chapters) - 8} 个 | - | - | - | - |")

        lines.extend(["", self._format_snapshot_focus_line("高权重低掌握", snapshot.get("high_weight_low_mastery", []))])
        lines.append(self._format_snapshot_focus_line("错题集中", snapshot.get("mistake_focus", [])))
        lines.append(self._format_snapshot_focus_line("适合 Anki", snapshot.get("anki_suitable", [])))
        lines.append(self._format_snapshot_focus_line("适合习题分册主观题训练", snapshot.get("workbook_subjective_suitable", [])))

        tools = [dict(item) for item in list(snapshot.get("feedback_tools", []) or []) if isinstance(item, dict)]
        if tools:
            lines.append("")
            lines.append("反馈工具建议：")
            for tool in tools[:4]:
                label = str(tool.get("label", "") or tool.get("tool_id", "") or "工具")
                status = str(tool.get("status", "") or "recommended")
                action = str(tool.get("action", "") or "")
                reason = str(tool.get("reason", "") or "")
                detail = action or reason
                lines.append(f"- {label}（{status}）：{detail}")

        actions = [dict(item) for item in list(snapshot.get("pending_actions", []) or []) if isinstance(item, dict)]
        if actions:
            lines.append("")
            lines.append("可继续的对话动作：")
            for action in actions[:5]:
                label = str(action.get("label", "") or action.get("intent", "") or "继续")
                intent = str(action.get("intent", "") or "")
                chapter_id = str(action.get("chapter_id", "") or "")
                lines.append(f"- {label}：`{intent}` / `{chapter_id}`")
        return "\n".join(lines).strip()

    def _format_recent_practice_label(self, recent: dict[str, Any]) -> str:
        if not recent:
            return "暂无"
        source = str(recent.get("source_mode", "") or "practice")
        completed = int(recent.get("completed_question_count", 0) or 0)
        score_rate = float(recent.get("score_rate", 0.0) or 0.0)
        practiced_at = float(recent.get("practiced_at", 0.0) or 0.0)
        date_text = self._format_local_time(practiced_at) if practiced_at else ""
        prefix = f"{date_text} " if date_text else ""
        return f"{prefix}{source} {completed} 题，{score_rate * 100:.0f}%"

    def _format_local_time(self, value: float) -> str:
        try:
            return time.strftime("%Y-%m-%d", time.localtime(float(value or 0.0)))
        except Exception:
            return ""

    def _format_snapshot_focus_line(self, label: str, rows: Any) -> str:
        chapters = [dict(item) for item in list(rows or []) if isinstance(item, dict)]
        if not chapters:
            return f"{label}：暂无。"
        names = [
            str(item.get("title", "") or item.get("chapter_id", "") or "未命名章节")
            for item in chapters[:4]
        ]
        suffix = f" 等 {len(chapters)} 个" if len(chapters) > 4 else ""
        return f"{label}：{'、'.join(names)}{suffix}。"

    def _require_profile(self, exam_id: str) -> ExamProfile:
        profile = self.repository.get_exam_profile(exam_id)
        if profile is None:
            raise ValueError("exam profile not found")
        return profile

    def _require_active_profile(self, exam_id: str) -> ExamProfile:
        profile = self._require_profile(exam_id)
        if profile.status != "active":
            raise ValueError("exam profile is not active")
        return profile

    def _require_chapter_plan(self, exam_id: str, chapter_id: str) -> ExamChapterPlan:
        clean_id = str(chapter_id or "").strip()
        for plan in self.repository.list_chapter_plans(exam_id):
            if plan.chapter_id == clean_id:
                return plan
        raise ValueError("chapter plan not found")

    def _require_session(self, session_id: str) -> PracticeSession:
        session = self.repository.get_practice_session(session_id)
        if session is None:
            raise ValueError("practice session not found")
        return session

    def _require_external_practice_run(self, run_id: str) -> ExternalPracticeRun:
        run = self.repository.get_external_practice_run(run_id)
        if run is None:
            raise ValueError("external practice run not found")
        return run

    def _anki_card_types_from_difficulty(
        self,
        difficulty: ExamDifficultyProfile | None,
        plan: ExamChapterPlan,
    ) -> list[str]:
        if difficulty is None:
            return ["basic"]
        distribution = dict(getattr(difficulty, "question_type_distribution", {}) or {})
        ordered = [key for key, _value in sorted(distribution.items(), key=lambda item: float(item[1] or 0.0), reverse=True)]
        result: list[str] = []
        for item in ordered or list(plan.question_types or []):
            if item in {"blank", "choice", "judgement"} and "cloze" not in result:
                result.append("cloze")
            elif item and "basic" not in result:
                result.append("basic")
        return result or ["basic"]

    def _active_workbook_binding(self, exam_id: str) -> BookExamBinding | None:
        for binding in self.repository.list_book_bindings(exam_id):
            if binding.status == "active":
                return binding
        return None

    def _prepare_chapter_plans_for_context(
        self,
        profile: ExamProfile,
        plans: list[ExamChapterPlan],
    ) -> list[ExamChapterPlan]:
        normalized = list(plans or [])
        changed = False
        for plan in normalized:
            if not str(getattr(plan, "exam_id", "") or "").strip():
                plan.exam_id = profile.exam_id
                changed = True
            if not str(getattr(plan, "book_id", "") or "").strip():
                plan.book_id = profile.main_book_id
                changed = True
            if not str(getattr(plan, "planning_mode", "") or "").strip():
                plan.planning_mode = "legacy"
                changed = True
            if self._chapter_plan_needs_upgrade(plan):
                reason = self._chapter_plan_upgrade_reason(plan)
                if not str(getattr(plan, "low_confidence_reason", "") or "").strip():
                    plan.low_confidence_reason = reason
                    changed = True
                if float(getattr(plan, "confidence", 0.0) or 0.0) >= 0.6:
                    plan.confidence = 0.45
                    changed = True
        if changed and normalized:
            try:
                self.repository.save_chapter_plans(profile.exam_id, normalized)
            except Exception:
                pass
        return normalized

    def _chapter_plan_has_exam_evidence(self, plan: ExamChapterPlan) -> bool:
        for attr_name in ("syllabus_refs", "past_paper_refs", "textbook_refs"):
            if list(getattr(plan, attr_name, []) or []):
                return True
        for item in list(getattr(plan, "evidence", []) or []):
            if not isinstance(item, dict):
                continue
            source_type = str(item.get("source_type", "") or "").strip().lower()
            if source_type in {"syllabus", "past_paper", "textbook"}:
                return True
        return False

    def _chapter_plan_needs_upgrade(self, plan: ExamChapterPlan) -> bool:
        mode = str(getattr(plan, "planning_mode", "") or "").strip().lower()
        confidence = float(getattr(plan, "confidence", 0.0) or 0.0)
        if str(getattr(plan, "low_confidence_reason", "") or "").strip():
            return True
        if mode in {"", "legacy", "rule_fallback", "toc_fallback", "toc"}:
            return True
        if confidence < 0.6:
            return True
        if not self._chapter_plan_has_exam_evidence(plan):
            return True
        return False

    def _chapter_plan_upgrade_reason(self, plan: ExamChapterPlan) -> str:
        low_reason = str(getattr(plan, "low_confidence_reason", "") or "").strip()
        if low_reason:
            return low_reason
        mode = str(getattr(plan, "planning_mode", "") or "").strip().lower()
        if mode in {"", "legacy"}:
            return "旧版章节计划缺少考纲/真题/RAG 证据，可能只是教材目录结构，建议重新生成考试章节计划。"
        if mode in {"rule_fallback", "toc_fallback", "toc"}:
            return "当前章节计划主要按目录或页码兜底生成，建议补充考纲/真题后重新生成考试章节计划。"
        if float(getattr(plan, "confidence", 0.0) or 0.0) < 0.6:
            return "章节计划置信度偏低，建议根据考纲、真题和正文证据重新生成。"
        return "章节计划缺少可追溯的考纲、真题或正文证据，建议重新生成考试章节计划。"

    def _chapter_plan_migration_context(self, plans: list[ExamChapterPlan]) -> dict[str, Any]:
        rows = list(plans or [])
        flagged = [plan for plan in rows if self._chapter_plan_needs_upgrade(plan)]
        weights = [round(float(getattr(plan, "weight_percent", 0.0) or 0.0), 2) for plan in rows]
        looks_even_split = len(weights) > 1 and (max(weights) - min(weights) <= 0.05)
        return {
            "needs_upgrade": bool(flagged),
            "chapter_count": len(rows),
            "low_confidence_count": len(flagged),
            "legacy_count": sum(1 for plan in rows if str(getattr(plan, "planning_mode", "") or "").strip().lower() in {"", "legacy"}),
            "toc_fallback_count": sum(1 for plan in rows if str(getattr(plan, "planning_mode", "") or "").strip().lower() in {"rule_fallback", "toc_fallback", "toc"}),
            "looks_even_split": bool(looks_even_split),
            "suggested_action": (
                "根据考纲/真题和正文 RAG 证据重新生成考试章节计划。"
                if flagged
                else ""
            ),
            "chapters": [
                {
                    "chapter_id": str(getattr(plan, "chapter_id", "") or ""),
                    "title": str(getattr(plan, "title", "") or ""),
                    "planning_mode": str(getattr(plan, "planning_mode", "") or "legacy"),
                    "confidence": float(getattr(plan, "confidence", 0.0) or 0.0),
                    "low_confidence_reason": self._chapter_plan_upgrade_reason(plan),
                }
                for plan in flagged[:8]
            ],
        }

    def _chapter_plan_evidence_summary(self, plan: ExamChapterPlan) -> str:
        low_reason = str(getattr(plan, "low_confidence_reason", "") or "").strip()
        if low_reason:
            return low_reason
        structured_refs: list[str] = []
        ref_groups = [
            ("考纲", list(getattr(plan, "syllabus_refs", []) or [])),
            ("真题", list(getattr(plan, "past_paper_refs", []) or [])),
            ("正文", list(getattr(plan, "textbook_refs", []) or [])),
        ]
        for label, refs in ref_groups:
            if not refs:
                continue
            first = refs[0] if isinstance(refs[0], dict) else {}
            text = str(first.get("text", "") if isinstance(first, dict) else "").strip()
            structured_refs.append(f"{label}: {text[:48]}" if text else label)
            if len(structured_refs) >= 2:
                break
        if structured_refs:
            return "；".join(structured_refs)
        evidence_rows = list(getattr(plan, "evidence", []) or [])
        fragments: list[str] = []
        for item in evidence_rows:
            if not isinstance(item, dict):
                continue
            source_type = str(item.get("source_type", "") or "").strip()
            text = str(item.get("text", "") or "").strip()
            if source_type and text:
                fragments.append(f"{source_type}: {text}")
            elif text:
                fragments.append(text)
            elif source_type:
                fragments.append(source_type)
            if len(fragments) >= 2:
                break
        if fragments:
            return "；".join(fragments)
        if float(getattr(plan, "confidence", 0.0) or 0.0) < 0.6:
            return "低置信度，建议人工确认"
        return "章节目录与考试资料综合判断"

    def _format_exam_session_overview_message(self, context: dict[str, Any]) -> str:
        profile = dict(context.get("exam_profile", {}) or {})
        current_book = dict(context.get("current_book", {}) or {})
        main_textbook = dict(context.get("main_textbook", {}) or {})
        workbooks = [dict(item) for item in list(context.get("workbooks", []) or []) if isinstance(item, dict)]
        references = [dict(item) for item in list(context.get("references", []) or []) if isinstance(item, dict)]
        chapters = [dict(item) for item in list(context.get("chapter_mastery", []) or []) if isinstance(item, dict)]
        mastery_snapshot = dict(context.get("mastery_snapshot", {}) or {})
        migration = dict(context.get("chapter_plan_migration", {}) or {})
        anki = dict(context.get("anki", {}) or {})
        role_label = {
            "main_textbook": "主教材",
            "workbook": "绑定习题分册",
            "reference": "参考资料",
        }.get(str(current_book.get("role", "") or ""), str(current_book.get("role", "") or "未知"))
        title = str(profile.get("name", "") or "未命名考试档案")

        workbook_text = "未绑定"
        if workbooks:
            workbook_text = "、".join(
                str(item.get("title", "") or item.get("book_id", "") or "习题分册")
                for item in workbooks[:4]
            )
            if len(workbooks) > 4:
                workbook_text += f" 等 {len(workbooks)} 本"

        reference_parts: list[str] = []
        if bool(profile.get("has_syllabus_text", False)):
            reference_parts.append("已填写考纲文字")
        if bool(profile.get("has_past_paper_text", False)):
            reference_parts.append("已填写真题/样题文字")
        if references:
            names = [
                str(item.get("title", "") or item.get("book_id", "") or "参考资料")
                for item in references[:4]
            ]
            suffix = f" 等 {len(references)} 本" if len(references) > 4 else ""
            reference_parts.append(f"资料书：{'、'.join(names)}{suffix}")
        reference_text = "；".join(reference_parts) if reference_parts else "未绑定考纲/真题资料"

        anki_text = str(anki.get("message", "") or "Anki 状态尚未验证。")
        latest_batch = anki.get("latest_batch", {})
        if isinstance(latest_batch, dict) and latest_batch:
            exported = int(latest_batch.get("card_count_exported", 0) or 0)
            requested = int(latest_batch.get("card_count_requested", 0) or 0)
            status = str(latest_batch.get("status", "") or "unknown")
            deck_name = str(latest_batch.get("deck_name", "") or "")
            anki_text = f"{anki_text} 最近写卡批次：{status}，{exported}/{requested} 张"
            if deck_name:
                anki_text += f"，牌组 {deck_name}"
            anki_text += "。"

        chapter_summary = (
            self._format_mastery_snapshot_message(mastery_snapshot)
            if mastery_snapshot.get("chapters")
            else self._format_exam_mastery_overview(chapters)
        )
        migration_lines: list[str] = []
        if bool(migration.get("needs_upgrade", False)):
            count = int(migration.get("low_confidence_count", 0) or 0)
            action = str(migration.get("suggested_action", "") or "建议根据考纲/真题重新生成考试章节计划。")
            migration_lines = [
                "",
                f"章节计划提示：当前有 {count} 个章节可能来自旧版目录、均分兜底或低置信度计划。{action}",
            ]
        marker = f"<!-- slicead:exam_session_overview exam_id={context.get('exam_id', '')} -->"
        lines = [
            "## 应试会话状态",
            "",
            f"已恢复考试档案：**{title}**。",
            f"- 当前书籍身份：{role_label}（{current_book.get('title') or current_book.get('book_id') or '当前书籍'}）",
            f"- 主教材：{main_textbook.get('title') or main_textbook.get('book_id') or '未识别'}",
            f"- 绑定习题分册：{workbook_text}",
            f"- 考纲/真题参考：{reference_text}",
            f"- Anki：{anki_text}",
            *migration_lines,
            "",
            chapter_summary,
            "",
            "你可以直接让我开始章节练习、查看薄弱章节、生成 Anki 卡片，或切到习题分册题目继续同一条应试线索。",
            "",
            marker,
        ]
        return "\n".join(line for line in lines if line is not None).strip()

    def _format_exam_mastery_overview(self, chapters: list[dict[str, Any]]) -> str:
        if not chapters:
            return "当前章节掌握度摘要：暂无已确认章节计划。"
        scores = [float(item.get("mastery_score", 0.0) or 0.0) for item in chapters]
        avg = sum(scores) / max(1, len(scores))
        weak_count = sum(1 for score in scores if score < 0.6)
        ordered = sorted(
            chapters,
            key=lambda item: (
                float(item.get("mastery_score", 0.0) or 0.0),
                -float(item.get("weight_percent", 0.0) or 0.0),
                str(item.get("title", "") or ""),
            ),
        )
        lines = [
            f"当前章节掌握度摘要：共 {len(chapters)} 个章节，平均掌握度 {avg * 100:.0f}%，"
            f"{weak_count} 个章节低于 60%。",
            "",
            "| 章节 | 权重 | 掌握度 | 错题 |",
            "| --- | ---: | ---: | ---: |",
        ]
        for item in ordered[:6]:
            lines.append(
                "| "
                + " | ".join(
                    [
                        self._markdown_cell(str(item.get("title", "") or item.get("chapter_id", "") or "未命名章节")),
                        f"{float(item.get('weight_percent', 0.0) or 0.0):.1f}%",
                        f"{float(item.get('mastery_score', 0.0) or 0.0) * 100:.0f}%",
                        str(int(item.get("mistake_count", 0) or 0)),
                    ]
                )
                + " |"
            )
        if len(chapters) > 6:
            lines.append(f"| 其余章节 | 还有 {len(chapters) - 6} 个 | - | - |")
        return "\n".join(lines)

    def _latest_anki_export_batch(self, batches: list[AnkiExportBatch]) -> AnkiExportBatch | None:
        candidates = [batch for batch in list(batches or []) if batch is not None]
        if not candidates:
            return None
        return max(
            candidates,
            key=lambda batch: float(getattr(batch, "exported_at", 0.0) or getattr(batch, "created_at", 0.0) or 0.0),
        )

    def _anki_batch_context(self, batch: AnkiExportBatch) -> dict[str, Any]:
        return {
            "batch_id": str(getattr(batch, "batch_id", "") or ""),
            "chapter_id": str(getattr(batch, "chapter_id", "") or ""),
            "deck_name": str(getattr(batch, "deck_name", "") or ""),
            "export_mode": str(getattr(batch, "export_mode", "") or ""),
            "status": str(getattr(batch, "status", "") or ""),
            "card_count_requested": int(getattr(batch, "card_count_requested", 0) or 0),
            "card_count_drafted": int(getattr(batch, "card_count_drafted", 0) or 0),
            "card_count_exported": int(getattr(batch, "card_count_exported", 0) or 0),
            "card_count_failed": int(getattr(batch, "card_count_failed", 0) or 0),
            "created_at": float(getattr(batch, "created_at", 0.0) or 0.0),
            "exported_at": float(getattr(batch, "exported_at", 0.0) or 0.0),
        }

    def _markdown_cell(self, value: Any) -> str:
        return str(value or "").replace("|", "\\|").replace("\n", " ").strip()

    def _select_anki_batch(
        self,
        exam_id: str,
        chapter_id: str,
        batch_id: str | None = None,
    ) -> AnkiExportBatch:
        clean_batch_id = str(batch_id or "").strip()
        batches = [
            batch for batch in self.repository.list_anki_export_batches(exam_id, chapter_id)
            if batch.export_mode == "anki_connect" and batch.status in {"exported", "partial_failed"}
        ]
        if clean_batch_id:
            for batch in batches:
                if batch.batch_id == clean_batch_id:
                    return batch
            raise ValueError("Anki export batch not found")
        batches.sort(key=lambda row: float(row.exported_at or row.created_at or 0.0), reverse=True)
        if not batches:
            raise ValueError("no AnkiConnect export batch is available for this chapter")
        return batches[0]

    def _batch_for_run(self, run: ExternalPracticeRun) -> AnkiExportBatch | None:
        clean_batch_id = str(run.batch_id or "").strip()
        for batch in self.repository.list_anki_export_batches(run.exam_id, run.chapter_id):
            if batch.batch_id == clean_batch_id:
                return batch
        return None

    def _card_ids_for_batch(self, batch: AnkiExportBatch) -> list[int]:
        card_ids = self._positive_ints(list(batch.card_ids or []))
        if card_ids:
            return card_ids
        note_ids = self._positive_ints(list(batch.note_ids or []))
        if not note_ids:
            return []
        try:
            infos = self.anki_export_service.gateway.notes_info(note_ids)
        except Exception:
            return []
        for info in infos:
            raw_cards = info.get("cards") if isinstance(info, dict) else []
            card_ids.extend(self._positive_ints(raw_cards if isinstance(raw_cards, list) else []))
        if card_ids:
            batch.card_ids = card_ids
            self.repository.save_anki_export_batch(batch)
        return card_ids

    def _collect_anki_card_snapshot(self, card_ids: list[int]) -> dict[str, Any]:
        normalized = self._positive_ints(list(card_ids or []))
        infos = self.anki_export_service.gateway.cards_info(normalized)
        cards: dict[str, dict[str, Any]] = {}
        for info in infos:
            if not isinstance(info, dict):
                continue
            card_id = self._coerce_int(
                info.get("cardId", info.get("card_id", info.get("id", 0))),
                default=0,
            )
            if card_id <= 0:
                continue
            cards[str(card_id)] = {
                "card_id": card_id,
                "reps": self._coerce_int(info.get("reps", 0), default=0),
                "lapses": self._coerce_int(info.get("lapses", 0), default=0),
                "queue": self._coerce_int(info.get("queue", 0), default=0),
                "due": self._coerce_int(info.get("due", 0), default=0),
                "interval": self._coerce_int(info.get("interval", info.get("ivl", 0)), default=0),
                "raw": info,
            }
        return {
            "fetched_at": time.time(),
            "cards": cards,
            "card_count": len(cards),
        }

    def _apply_anki_snapshot_to_run(self, run: ExternalPracticeRun, snapshot: dict[str, Any]) -> None:
        baseline = (run.start_snapshot or {}).get("cards", {})
        current = (snapshot or {}).get("cards", {})
        reviewed = 0
        incorrect = 0
        reviewed_card_ids: list[int] = []
        incorrect_card_ids: list[int] = []
        correct_card_ids: list[int] = []
        for card_id, state in current.items():
            base = baseline.get(str(card_id), {}) if isinstance(baseline, dict) else {}
            reps_delta = max(0, self._coerce_int(state.get("reps", 0)) - self._coerce_int(base.get("reps", 0)))
            lapses_delta = max(0, self._coerce_int(state.get("lapses", 0)) - self._coerce_int(base.get("lapses", 0)))
            if reps_delta > 0:
                clean_card_id = self._coerce_int(card_id, default=0)
                if clean_card_id > 0:
                    reviewed_card_ids.append(clean_card_id)
                reviewed += 1
                if lapses_delta > 0:
                    incorrect += 1
                    if clean_card_id > 0:
                        incorrect_card_ids.append(clean_card_id)
                elif clean_card_id > 0:
                    correct_card_ids.append(clean_card_id)
        correct = max(0, reviewed - incorrect)
        snapshot["review_delta"] = {
            "reviewed_card_ids": reviewed_card_ids,
            "correct_card_ids": correct_card_ids,
            "incorrect_card_ids": incorrect_card_ids,
        }
        run.last_snapshot = snapshot
        run.reviewed_card_count = reviewed
        run.completed_card_count = reviewed
        run.incorrect_count = incorrect
        run.correct_count = correct
        run.accuracy_rate = round(correct / reviewed, 4) if reviewed > 0 else 0.0
        run.time_seconds = max(0, int(time.time() - float(run.started_at or time.time())))
        run.connection_status = "connected"
        run.error = ""
        run.message = (
            f"已复习 {reviewed}/{run.target_card_count} 张，正确率 {run.accuracy_rate * 100:.1f}%"
            if reviewed
            else f"尚未检测到本轮 Anki 复习记录（目标 {run.target_card_count} 张）。"
        )

    def _finalize_external_run(self, run: ExternalPracticeRun, *, reason: str) -> None:
        if run.status in {"completed", "aborted"} and str(run.session_id or "").strip():
            return
        now = time.time()
        run.ended_at = now
        run.status = "completed" if str(reason or "completed") == "completed" else "aborted"
        run.time_seconds = max(0, int(now - float(run.started_at or now)))
        score_total = float(max(1, int(run.reviewed_card_count or run.target_card_count or 1)))
        score_obtained = float(max(0, int(run.correct_count or 0)))
        score_rate = score_obtained / score_total if score_total > 0 else 0.0
        status = "strong" if score_rate >= 0.85 else "normal" if score_rate >= 0.6 else "weak"
        session = PracticeSession(
            exam_id=run.exam_id,
            chapter_id=run.chapter_id,
            source_mode="anki_export",
            status=run.status,
            started_at=run.started_at,
            ended_at=run.ended_at,
            target_question_count=int(run.target_card_count or 0),
            completed_question_count=int(run.reviewed_card_count or 0),
            score_total=score_total,
            score_obtained=score_obtained,
            current_book_id="",
            current_page=None,
            llm_model=self._active_llm_model(),
            summary=run.message,
        )
        if run.session_id:
            session.session_id = run.session_id
        self.repository.save_practice_session(session)
        run.session_id = session.session_id
        saved_mistakes = self._save_anki_mistakes_for_run(run, session)
        evaluation = PracticeEvaluation(
            session_id=session.session_id,
            chapter_id=run.chapter_id,
            score_rate=round(score_rate, 4),
            accuracy_rate=round(run.accuracy_rate or score_rate, 4),
            time_seconds=run.time_seconds,
            strengths=["Anki recall is stable"] if score_rate >= 0.6 else [],
            weaknesses=(
                [f"Anki 错卡 {saved_mistakes or run.incorrect_count} 张"]
                if int(saved_mistakes or run.incorrect_count or 0) > 0
                else (["Review missed cards"] if score_rate < 0.6 else [])
            ),
            mastery_delta=round((score_rate - 0.5) * 0.2, 4),
            suggested_mastery_status=status,
            next_action="继续处理 Anki 错卡和错题。" if score_rate < 0.85 else "可以进入下一章节。",
            created_at=now,
        )
        self._update_mastery_from_evaluation(session, evaluation)
        run.message = (
            f"Anki 练习已{('完成' if run.status == 'completed' else '结束')}："
            f"{run.reviewed_card_count}/{run.target_card_count} 张，正确率 {score_rate * 100:.1f}%"
        )

    def _save_anki_mistakes_for_run(self, run: ExternalPracticeRun, session: PracticeSession) -> int:
        review_delta = (run.last_snapshot or {}).get("review_delta", {})
        raw_incorrect_ids = review_delta.get("incorrect_card_ids", []) if isinstance(review_delta, dict) else []
        if not isinstance(raw_incorrect_ids, list):
            raw_incorrect_ids = [raw_incorrect_ids]
        incorrect_card_ids = self._positive_ints(raw_incorrect_ids)
        if not incorrect_card_ids:
            return 0
        metadata = self._anki_card_metadata_for_run(run)
        existing_item_ids = {
            str(item.item_id or "")
            for item in self.repository.list_mistake_records(run.exam_id)
            if item.session_id == session.session_id
        }
        now = time.time()
        saved = 0
        for card_id in incorrect_card_ids:
            item_id = f"anki:{run.run_id}:{card_id}"
            if item_id in existing_item_ids:
                continue
            card_meta = metadata.get(str(card_id), {}) if isinstance(metadata, dict) else {}
            question_text = str(card_meta.get("front") or f"Anki 题卡 {card_id}").strip()
            reference_answer = str(card_meta.get("back") or "").strip()
            source_page = card_meta.get("source_page")
            if source_page is not None:
                source_page = self._coerce_int(source_page, default=0) or None
            self.repository.save_mistake_record(
                MistakeRecord(
                    exam_id=run.exam_id,
                    chapter_id=run.chapter_id,
                    session_id=session.session_id,
                    item_id=item_id,
                    question_type="anki",
                    question_text=question_text,
                    user_answer="Anki 复习中标记为错误或进入重学。",
                    reference_answer=reference_answer,
                    error_reason="Anki 外部练习同步到答错/重学记录。",
                    source_book_id=str(card_meta.get("source_book_id") or ""),
                    source_page=source_page,
                    status="open",
                    created_at=now,
                )
            )
            saved += 1
        return saved

    def _anki_card_metadata_for_run(self, run: ExternalPracticeRun) -> dict[str, dict[str, Any]]:
        for snapshot in (run.last_snapshot, run.start_snapshot):
            metadata = (snapshot or {}).get("card_metadata", {})
            if isinstance(metadata, dict) and metadata:
                return {
                    str(card_id): dict(value)
                    for card_id, value in metadata.items()
                    if isinstance(value, dict)
                }
        batch = self._batch_for_run(run)
        card_ids = self._positive_ints(list(run.card_ids or []))
        return self._anki_card_metadata_for_batch(run.exam_id, run.chapter_id, batch, card_ids)

    def _anki_card_metadata_for_batch(
        self,
        exam_id: str,
        chapter_id: str,
        batch: AnkiExportBatch | None,
        card_ids: list[int],
    ) -> dict[str, dict[str, Any]]:
        clean_card_ids = self._positive_ints(list(card_ids or []))
        if not clean_card_ids and batch is not None:
            clean_card_ids = self._positive_ints(list(batch.card_ids or []))
        note_ids = self._positive_ints(list(getattr(batch, "note_ids", []) or [])) if batch is not None else []
        drafts = self.repository.list_anki_card_drafts(exam_id, chapter_id)
        metadata: dict[str, dict[str, Any]] = {}
        for index, card_id in enumerate(clean_card_ids):
            draft = drafts[index] if index < len(drafts) else None
            metadata[str(card_id)] = {
                "card_id": card_id,
                "note_id": note_ids[index] if index < len(note_ids) else 0,
                "draft_id": str(getattr(draft, "draft_id", "") or "") if draft is not None else "",
                "front": str(getattr(draft, "front", "") or "") if draft is not None else "",
                "back": str(getattr(draft, "back", "") or "") if draft is not None else "",
                "card_type": str(getattr(draft, "card_type", "") or "") if draft is not None else "",
                "source_book_id": str(getattr(draft, "source_book_id", "") or "") if draft is not None else "",
                "source_page": getattr(draft, "source_page", None) if draft is not None else None,
                "source_excerpt": str(getattr(draft, "source_excerpt", "") or "") if draft is not None else "",
            }
        return metadata

    @staticmethod
    def _positive_ints(values: list[Any]) -> list[int]:
        result: list[int] = []
        for value in values if isinstance(values, list) else []:
            try:
                item = int(value)
            except Exception:
                continue
            if item > 0:
                result.append(item)
        return result

    @staticmethod
    def _normalize_book_id_list(values: list[str] | tuple[str, ...] | set[str] | None, *, excluded: set[str] | None = None) -> list[str]:
        blocked = {str(item or "").strip() for item in (excluded or set()) if str(item or "").strip()}
        if not isinstance(values, (list, tuple, set)):
            return []
        result: list[str] = []
        seen: set[str] = set()
        for value in values:
            book_id = str(value or "").strip()
            if not book_id or book_id in blocked or book_id in seen:
                continue
            seen.add(book_id)
            result.append(book_id)
        return result

    @staticmethod
    def _coerce_int(value: Any, default: int = 0) -> int:
        try:
            return int(value)
        except Exception:
            return int(default)

    def _profile_id(self) -> str:
        get_profile_id = getattr(self.library_repository, "get_profile_id", None)
        if callable(get_profile_id):
            try:
                return str(get_profile_id() or "__guest__")
            except Exception:
                pass
        return str(getattr(self.library_repository, "profile_id", "__guest__") or "__guest__")

    def _exam_reference_book_ids(self, profile: ExamProfile) -> list[str]:
        main_book_id = str(getattr(profile, "main_book_id", "") or "").strip()
        raw_ids: list[str] = []
        raw_ids.extend(list(getattr(profile, "syllabus_book_ids", []) or []))
        raw_ids.extend(list(getattr(profile, "past_paper_book_ids", []) or []))
        return self._normalize_book_id_list(raw_ids, excluded={main_book_id})

    def _exam_required_book_ids(self, profile: ExamProfile) -> list[str]:
        main_book_id = str(getattr(profile, "main_book_id", "") or "").strip()
        raw_ids: list[str] = []
        if main_book_id:
            raw_ids.append(main_book_id)
        raw_ids.extend(self._exam_reference_book_ids(profile))
        try:
            bindings = self.repository.list_book_bindings(profile.exam_id)
        except Exception:
            bindings = []
        for binding in bindings:
            if str(getattr(binding, "status", "") or "") != "active":
                continue
            raw_ids.append(str(getattr(binding, "workbook_book_id", "") or "").strip())
        return self._normalize_book_id_list(raw_ids)

    def _sync_profile_reference_books_to_related_scope(self, profile: ExamProfile) -> None:
        reference_ids = self._exam_reference_book_ids(profile)
        if not reference_ids:
            return
        main_book_id = str(getattr(profile, "main_book_id", "") or "").strip()
        main_filepath = self._book_filepath(main_book_id)
        if not main_filepath:
            return

        existing_ids: list[str] = []
        get_book = getattr(self.library_repository, "get_book", None)
        if callable(get_book):
            try:
                book = get_book(main_filepath)
            except Exception:
                book = None
            existing_ids = list(getattr(book, "related_book_ids", []) or [])

        merged_ids = self._normalize_book_id_list(existing_ids + reference_ids, excluded={main_book_id})
        update_related = getattr(self.library_repository, "update_book_related_books", None)
        if not callable(update_related):
            return
        try:
            update_related(main_filepath, merged_ids, save_immediately=True)
        except Exception:
            return

    def _get_exam_reference_context(self, profile: ExamProfile, *, max_chars: int = 4000) -> str:
        reference_ids = self._exam_reference_book_ids(profile)
        if not reference_ids:
            return ""
        per_book_limit = max(600, int(max_chars / max(1, len(reference_ids))))
        sections: list[str] = []
        for book_id in reference_ids:
            text = self._get_book_context(book_id, page_start=1, page_end=3, max_chars=per_book_limit)
            if text.strip():
                sections.append(f"[exam-reference:{book_id}]\n{text.strip()}")
        return "\n\n".join(sections)[:max_chars]

    def _active_llm_model(self) -> str:
        get_settings = getattr(self.library_repository, "get_llm_settings", None)
        if callable(get_settings):
            try:
                settings = get_settings()
                model = str(getattr(settings, "selected_chat_model", "") or getattr(settings, "model", "") or "")
                return model.strip()
            except Exception:
                return ""
        return ""

    def _book_filepath(self, book_id: str) -> str:
        lookup = getattr(self.library_repository, "book_id_to_filepath", None)
        if callable(lookup):
            try:
                return str(lookup(book_id) or "")
            except Exception:
                return ""
        return ""

    def _book_title(self, book_id: str) -> str:
        clean_book_id = str(book_id or "").strip()
        if not clean_book_id:
            return ""
        filepath = self._book_filepath(clean_book_id)
        book = None
        if filepath:
            get_book = getattr(self.library_repository, "get_book", None)
            if callable(get_book):
                try:
                    book = get_book(filepath)
                except Exception:
                    book = None
        custom_title = str(getattr(book, "custom_title", "") or "").strip()
        if custom_title:
            return custom_title
        if filepath:
            filename = os.path.basename(str(filepath or ""))
            if filename:
                return filename
        return clean_book_id

    def _book_available(self, book_id: str) -> bool:
        clean_book_id = str(book_id or "").strip()
        if not clean_book_id:
            return False
        return bool(self._book_filepath(clean_book_id))

    def _get_book_toc(self, book_id: str) -> list[Any]:
        filepath = self._book_filepath(book_id)
        if not filepath or self.pdf_service is None:
            return []
        get_toc = getattr(self.pdf_service, "get_toc", None)
        if not callable(get_toc):
            return []
        try:
            toc = get_toc(filepath)
            return list(toc) if isinstance(toc, list) else []
        except Exception:
            return []

    def _get_book_context(self, book_id: str, *, page_start: int | None, page_end: int | None, max_chars: int) -> str:
        filepath = self._book_filepath(book_id)
        if not filepath or self.pdf_service is None:
            return ""
        get_page_text = getattr(self.pdf_service, "get_page_text", None)
        if not callable(get_page_text):
            return ""
        start = max(1, int(page_start or 1))
        end = max(start, int(page_end or min(start + 2, start + 2)))
        chunks: list[str] = []
        remaining = max(200, int(max_chars or 4000))
        for page in range(start, min(end, start + 8) + 1):
            if remaining <= 0:
                break
            try:
                text = str(get_page_text(filepath, page - 1, max_length=min(remaining, 4000)) or "")
            except Exception:
                text = ""
            if text.strip():
                chunks.append(text.strip())
                remaining -= len(text)
        return "\n".join(chunks)[:max_chars]

    def _get_workbook_page_texts(
        self,
        workbook_book_id: str,
        plan: ExamChapterPlan,
        *,
        max_pages: int = 10,
    ) -> list[dict[str, Any]]:
        filepath = self._book_filepath(workbook_book_id)
        if not filepath or self.pdf_service is None:
            return []
        get_page_text = getattr(self.pdf_service, "get_page_text", None)
        if not callable(get_page_text):
            return []
        page_count = 0
        get_page_count = getattr(self.pdf_service, "get_page_count", None)
        if callable(get_page_count):
            try:
                page_count = int(get_page_count(filepath) or 0)  # type: ignore[arg-type]
            except Exception:
                page_count = 0
        start = max(1, int(plan.page_start or 1))
        if page_count > 0 and start > page_count:
            start = 1
        end = int(plan.page_end or (start + max(1, int(max_pages or 10)) - 1))
        if page_count > 0:
            end = min(page_count, max(start, end))
        end = min(max(start, end), start + max(1, int(max_pages or 10)) - 1)
        rows: list[dict[str, Any]] = []
        for page in range(start, end + 1):
            try:
                text = str(get_page_text(filepath, page - 1, max_length=8000) or "")
            except Exception:
                text = ""
            if text.strip():
                rows.append({"page": page, "text": text.strip()})
        if rows:
            return rows
        # Workbook pagination often differs from the main textbook. If mapped pages
        # yielded no text, scan the first few pages as a conservative fallback.
        fallback_end = min(page_count if page_count > 0 else max_pages, max(1, int(max_pages or 10)))
        for page in range(1, fallback_end + 1):
            try:
                text = str(get_page_text(filepath, page - 1, max_length=8000) or "")
            except Exception:
                text = ""
            if text.strip():
                rows.append({"page": page, "text": text.strip()})
        return rows
