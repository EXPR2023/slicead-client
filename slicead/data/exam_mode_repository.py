import json
import os
import tempfile
import time
from dataclasses import asdict, fields, is_dataclass
from collections.abc import Callable
from typing import Any, TypeVar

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
    LearningPathDay,
    LearningPathPlan,
    LearningPathTask,
    MasteryRecord,
    MistakeRecord,
    PracticeEvaluation,
    PracticeItem,
    PracticeSession,
    WorkbookQuestionIndex,
)


T = TypeVar("T")


class ExamModeRepository:
    """JSON-backed repository for exam-mode data, isolated under the active profile."""

    def __init__(self, repository_or_data_path: Any):
        if hasattr(repository_or_data_path, "data_path"):
            self.data_path = str(getattr(repository_or_data_path, "data_path") or "")
            get_profile_id = getattr(repository_or_data_path, "get_profile_id", None)
            self.profile_id = str(get_profile_id() if callable(get_profile_id) else getattr(repository_or_data_path, "profile_id", "__guest__") or "__guest__")
        else:
            self.data_path = str(repository_or_data_path or "")
            self.profile_id = "__guest__"
        if not self.data_path:
            self.data_path = os.path.join(os.path.expanduser("~"), ".slicead_reader", "profiles", self.profile_id)
        self.root = os.path.join(self.data_path, "exam_mode")
        os.makedirs(self.root, exist_ok=True)

        self.exam_profiles_file = os.path.join(self.root, "exam_profiles.json")
        self.chapter_plans_file = os.path.join(self.root, "chapter_plans.json")
        self.book_bindings_file = os.path.join(self.root, "book_bindings.json")
        self.practice_sessions_file = os.path.join(self.root, "practice_sessions.json")
        self.practice_items_file = os.path.join(self.root, "practice_items.json")
        self.mastery_records_file = os.path.join(self.root, "mastery_records.json")
        self.mistake_records_file = os.path.join(self.root, "mistake_records.json")
        self.anki_card_drafts_file = os.path.join(self.root, "anki_card_drafts.json")
        self.anki_export_batches_file = os.path.join(self.root, "anki_export_batches.json")
        self.external_practice_runs_file = os.path.join(self.root, "external_practice_runs.json")
        self.workbook_question_index_file = os.path.join(self.root, "workbook_question_index.json")
        self.exam_difficulty_profiles_file = os.path.join(self.root, "exam_difficulty_profiles.json")
        self.exam_conversation_states_file = os.path.join(self.root, "exam_conversation_states.json")
        self.exam_conversation_events_file = os.path.join(self.root, "exam_conversation_events.json")
        self.learning_path_plans_file = os.path.join(self.root, "learning_path_plans.json")
        self.learning_path_tasks_file = os.path.join(self.root, "learning_path_tasks.json")
        self.practice_evaluations_file = os.path.join(self.root, "practice_evaluations.json")

    def _read_list(self, path: str) -> list[dict[str, Any]]:
        if not os.path.exists(path):
            return []
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except Exception:
            return []
        if isinstance(data, list):
            return [dict(item) for item in data if isinstance(item, dict)]
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return [dict(item) for item in data.get("items", []) if isinstance(item, dict)]
        return []

    def _write_list(self, path: str, rows: list[dict[str, Any]]) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        fd = -1
        temp_path = ""
        try:
            fd, temp_path = tempfile.mkstemp(prefix="exam_mode_", suffix=".tmp", dir=os.path.dirname(path) or None)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                fd = -1
                json.dump(list(rows or []), handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, path)
        except Exception:
            if fd >= 0:
                try:
                    os.close(fd)
                except Exception:
                    pass
            if temp_path and os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except Exception:
                    pass
            raise

    def _to_dict(self, item: Any) -> dict[str, Any]:
        if is_dataclass(item) and not isinstance(item, type):
            return asdict(item)
        if isinstance(item, dict):
            return dict(item)
        return {}

    def _from_dict(self, cls: type[T], payload: dict[str, Any]) -> T:
        allowed = {field.name for field in fields(cls)}  # type: ignore[reportArgumentType]
        clean = {key: value for key, value in dict(payload or {}).items() if key in allowed}
        return cls(**clean)

    def _upsert_one(self, path: str, item: Any, key_name: str) -> None:
        payload = self._to_dict(item)
        key = str(payload.get(key_name, "") or "").strip()
        if not key:
            raise ValueError(f"Missing key: {key_name}")
        rows = self._read_list(path)
        replaced = False
        for index, row in enumerate(rows):
            if str(row.get(key_name, "") or "").strip() == key:
                rows[index] = payload
                replaced = True
                break
        if not replaced:
            rows.append(payload)
        self._write_list(path, rows)

    def _replace_many(self, path: str, items: list[Any], match_key: str, match_value: str) -> None:
        clean_match = str(match_value or "").strip()
        rows = [
            row for row in self._read_list(path)
            if str(row.get(match_key, "") or "").strip() != clean_match
        ]
        rows.extend(self._to_dict(item) for item in list(items or []))
        self._write_list(path, rows)

    def _list(self, path: str, cls: type[T]) -> list[T]:
        return [self._from_dict(cls, row) for row in self._read_list(path)]

    def _delete_rows(self, path: str, predicate: Callable[[dict[str, Any]], Any]) -> int:
        rows = self._read_list(path)
        kept: list[dict[str, Any]] = []
        deleted = 0
        for row in rows:
            try:
                should_delete = bool(predicate(row))
            except Exception:
                should_delete = False
            if should_delete:
                deleted += 1
            else:
                kept.append(row)
        if deleted:
            self._write_list(path, kept)
        return deleted

    def save_exam_profile(self, profile: ExamProfile) -> None:
        now = time.time()
        if not float(getattr(profile, "created_at", 0.0) or 0.0):
            profile.created_at = now
        profile.updated_at = now
        if not str(getattr(profile, "profile_id", "") or "").strip():
            profile.profile_id = str(self.profile_id)
        self._upsert_one(self.exam_profiles_file, profile, "exam_id")

    def get_exam_profile(self, exam_id: str) -> ExamProfile | None:
        clean_id = str(exam_id or "").strip()
        for item in self.list_exam_profiles():
            if item.exam_id == clean_id:
                return item
        return None

    def list_exam_profiles(self, profile_id: str | None = None) -> list[ExamProfile]:
        clean_profile = str(profile_id or "").strip()
        rows = self._list(self.exam_profiles_file, ExamProfile)
        if clean_profile:
            rows = [row for row in rows if row.profile_id == clean_profile]
        return rows

    # --- LearningPathPlan / LearningPathTask ---

    def save_learning_path_plan(self, plan: LearningPathPlan) -> None:
        """保存学习路径计划（按 exam_id 唯一，覆盖旧计划）。"""
        now = time.time()
        if not float(getattr(plan, "generated_at", 0.0) or 0.0):
            plan.generated_at = now
        if not str(getattr(plan, "profile_id", "") or "").strip():
            plan.profile_id = str(self.profile_id)
        # 先保存关联的 tasks
        self.save_learning_path_tasks(plan.exam_id, [
            task for day in (plan.days or []) for task in (day.tasks or [])
        ])
        # 保存 plan 本身（不含嵌套 tasks，避免冗余）
        plan_copy = LearningPathPlan(
            exam_id=plan.exam_id,
            profile_id=plan.profile_id,
            generated_at=plan.generated_at,
            exam_date=plan.exam_date,
            days_until_exam=plan.days_until_exam,
            horizon_days=plan.horizon_days,
            stage_goals=list(plan.stage_goals or []),
            days=[],  # tasks 已单独存储
            summary=plan.summary,
            warnings=list(plan.warnings or []),
        )
        rows = [
            row for row in self._read_list(self.learning_path_plans_file)
            if str(row.get("exam_id", "") or "").strip() != str(plan.exam_id or "").strip()
        ]
        rows.append(self._to_dict(plan_copy))
        self._write_list(self.learning_path_plans_file, rows)

    def get_learning_path_plan(self, exam_id: str) -> LearningPathPlan | None:
        clean_exam_id = str(exam_id or "").strip()
        for item in self._list(self.learning_path_plans_file, LearningPathPlan):
            if item.exam_id == clean_exam_id:
                # 从 tasks 文件重建 days
                tasks = self.list_learning_path_tasks(clean_exam_id)
                task_map: dict[int, list[LearningPathTask]] = {}
                for task in tasks:
                    task_map.setdefault(task.day_index, []).append(task)
                days = []
                for day in (item.days or []):
                    day.tasks = task_map.get(day.day_index, [])
                    days.append(day)
                if not item.days and task_map:
                    # 从 tasks 按 day_index 重建 days
                    for day_idx in sorted(task_map.keys()):
                        day_tasks = task_map[day_idx]
                        days.append(LearningPathDay(
                            day_index=day_idx,
                            tasks=day_tasks,
                            phase=day_tasks[0].phase if day_tasks else "foundation",
                        ))
                item.days = days
                return item
        return None

    def list_learning_path_plans(self, profile_id: str | None = None) -> list[LearningPathPlan]:
        clean_profile = str(profile_id or "").strip()
        rows = self._list(self.learning_path_plans_file, LearningPathPlan)
        if clean_profile:
            rows = [item for item in rows if item.profile_id == clean_profile]
        return rows

    def save_learning_path_tasks(self, exam_id: str, tasks: list[LearningPathTask]) -> None:
        clean_exam_id = str(exam_id or "").strip()
        now = time.time()
        for task in tasks:
            task.exam_id = clean_exam_id
            if not float(getattr(task, "created_at", 0.0) or 0.0):
                task.created_at = now
            task.updated_at = now
            if not str(getattr(task, "profile_id", "") or "").strip():
                task.profile_id = str(self.profile_id)
        self._replace_many(self.learning_path_tasks_file, tasks, "exam_id", clean_exam_id)

    def list_learning_path_tasks(self, exam_id: str) -> list[LearningPathTask]:
        clean_exam_id = str(exam_id or "").strip()
        return [item for item in self._list(self.learning_path_tasks_file, LearningPathTask) if item.exam_id == clean_exam_id]

    # --- PracticeEvaluation ---

    def save_practice_evaluation(self, evaluation: PracticeEvaluation) -> None:
        now = time.time()
        if not float(getattr(evaluation, "created_at", 0.0) or 0.0):
            evaluation.created_at = now
        # 按 session_id+chapter_id 唯一
        rows = [
            row for row in self._read_list(self.practice_evaluations_file)
            if not (
                str(row.get("session_id", "") or "").strip() == str(evaluation.session_id or "").strip()
                and str(row.get("chapter_id", "") or "").strip() == str(evaluation.chapter_id or "").strip()
            )
        ]
        rows.append(self._to_dict(evaluation))
        self._write_list(self.practice_evaluations_file, rows)

    def list_practice_evaluations(self, exam_id: str | None = None) -> list[PracticeEvaluation]:
        clean_exam_id = str(exam_id or "").strip()
        rows = self._list(self.practice_evaluations_file, PracticeEvaluation)
        # PracticeEvaluation 没有 exam_id 字段，通过 session_id 关联
        if clean_exam_id:
            session_ids = {
                item.session_id for item in self.list_practice_sessions(clean_exam_id)
            }
            rows = [item for item in rows if item.session_id in session_ids]
        return rows

    def delete_exam_data(self, exam_id: str) -> dict[str, int]:
        clean_exam_id = str(exam_id or "").strip()
        if not clean_exam_id:
            return {}
        session_ids = {
            str(row.get("session_id", "") or "").strip()
            for row in self._read_list(self.practice_sessions_file)
            if str(row.get("exam_id", "") or "").strip() == clean_exam_id
        }
        counts = {
            "exam_profiles": self._delete_rows(
                self.exam_profiles_file,
                lambda row: str(row.get("exam_id", "") or "").strip() == clean_exam_id,
            ),
            "chapter_plans": self._delete_rows(
                self.chapter_plans_file,
                lambda row: str(row.get("exam_id", "") or "").strip() == clean_exam_id,
            ),
            "book_bindings": self._delete_rows(
                self.book_bindings_file,
                lambda row: str(row.get("exam_id", "") or "").strip() == clean_exam_id,
            ),
            "practice_sessions": self._delete_rows(
                self.practice_sessions_file,
                lambda row: str(row.get("exam_id", "") or "").strip() == clean_exam_id,
            ),
            "practice_items": self._delete_rows(
                self.practice_items_file,
                lambda row: str(row.get("session_id", "") or "").strip() in session_ids,
            ),
            "mastery_records": self._delete_rows(
                self.mastery_records_file,
                lambda row: str(row.get("exam_id", "") or "").strip() == clean_exam_id,
            ),
            "mistake_records": self._delete_rows(
                self.mistake_records_file,
                lambda row: str(row.get("exam_id", "") or "").strip() == clean_exam_id,
            ),
            "anki_card_drafts": self._delete_rows(
                self.anki_card_drafts_file,
                lambda row: str(row.get("exam_id", "") or "").strip() == clean_exam_id,
            ),
            "anki_export_batches": self._delete_rows(
                self.anki_export_batches_file,
                lambda row: str(row.get("exam_id", "") or "").strip() == clean_exam_id,
            ),
            "external_practice_runs": self._delete_rows(
                self.external_practice_runs_file,
                lambda row: str(row.get("exam_id", "") or "").strip() == clean_exam_id,
            ),
            "workbook_question_index": self._delete_rows(
                self.workbook_question_index_file,
                lambda row: str(row.get("exam_id", "") or "").strip() == clean_exam_id,
            ),
            "exam_difficulty_profiles": self._delete_rows(
                self.exam_difficulty_profiles_file,
                lambda row: str(row.get("exam_id", "") or "").strip() == clean_exam_id,
            ),
            "exam_conversation_states": self._delete_rows(
                self.exam_conversation_states_file,
                lambda row: str(row.get("exam_id", "") or "").strip() == clean_exam_id,
            ),
            "exam_conversation_events": self._delete_rows(
                self.exam_conversation_events_file,
                lambda row: str(row.get("exam_id", "") or "").strip() == clean_exam_id,
            ),
            "learning_path_plans": self._delete_rows(
                self.learning_path_plans_file,
                lambda row: str(row.get("exam_id", "") or "").strip() == clean_exam_id,
            ),
            "learning_path_tasks": self._delete_rows(
                self.learning_path_tasks_file,
                lambda row: str(row.get("exam_id", "") or "").strip() == clean_exam_id,
            ),
            "practice_evaluations": self._delete_rows(
                self.practice_evaluations_file,
                lambda row: str(row.get("session_id", "") or "").strip() in session_ids,
            ),
        }
        return {key: value for key, value in counts.items() if int(value or 0) > 0}

    def delete_workbook_data_for_book(
        self,
        workbook_book_id: str,
        *,
        exam_ids: set[str] | None = None,
    ) -> dict[str, int]:
        clean_book_id = str(workbook_book_id or "").strip()
        if not clean_book_id:
            return {}
        allowed_exam_ids = {str(item or "").strip() for item in set(exam_ids or set()) if str(item or "").strip()}

        def _matches_exam(row: dict[str, Any]) -> bool:
            if not allowed_exam_ids:
                return True
            return str(row.get("exam_id", "") or "").strip() in allowed_exam_ids

        counts = {
            "book_bindings": self._delete_rows(
                self.book_bindings_file,
                lambda row: _matches_exam(row)
                and str(row.get("workbook_book_id", "") or "").strip() == clean_book_id,
            ),
            "workbook_question_index": self._delete_rows(
                self.workbook_question_index_file,
                lambda row: _matches_exam(row)
                and str(row.get("workbook_book_id", "") or "").strip() == clean_book_id,
            ),
        }
        return {key: value for key, value in counts.items() if int(value or 0) > 0}

    def save_chapter_plans(self, exam_id: str, plans: list[ExamChapterPlan]) -> None:
        clean_exam_id = str(exam_id or "").strip()
        for plan in plans:
            plan.exam_id = clean_exam_id
        self._replace_many(self.chapter_plans_file, plans, "exam_id", clean_exam_id)

    def list_chapter_plans(self, exam_id: str) -> list[ExamChapterPlan]:
        clean_exam_id = str(exam_id or "").strip()
        return [item for item in self._list(self.chapter_plans_file, ExamChapterPlan) if item.exam_id == clean_exam_id]

    def save_book_binding(self, binding: BookExamBinding) -> None:
        self._upsert_one(self.book_bindings_file, binding, "binding_id")

    def list_book_bindings(self, exam_id: str) -> list[BookExamBinding]:
        clean_exam_id = str(exam_id or "").strip()
        return [item for item in self._list(self.book_bindings_file, BookExamBinding) if item.exam_id == clean_exam_id]

    def save_practice_session(self, session: PracticeSession) -> None:
        self._upsert_one(self.practice_sessions_file, session, "session_id")

    def get_practice_session(self, session_id: str) -> PracticeSession | None:
        clean_id = str(session_id or "").strip()
        for item in self._list(self.practice_sessions_file, PracticeSession):
            if item.session_id == clean_id:
                return item
        return None

    def list_practice_sessions(self, exam_id: str | None = None) -> list[PracticeSession]:
        clean_exam_id = str(exam_id or "").strip()
        rows = self._list(self.practice_sessions_file, PracticeSession)
        if clean_exam_id:
            rows = [item for item in rows if item.exam_id == clean_exam_id]
        return rows

    def save_practice_items(self, session_id: str, items: list[PracticeItem]) -> None:
        clean_session_id = str(session_id or "").strip()
        for item in items:
            item.session_id = clean_session_id
        self._replace_many(self.practice_items_file, items, "session_id", clean_session_id)

    def list_practice_items(self, session_id: str) -> list[PracticeItem]:
        clean_session_id = str(session_id or "").strip()
        return [item for item in self._list(self.practice_items_file, PracticeItem) if item.session_id == clean_session_id]

    def save_exam_conversation_state(self, state: ExamConversationState) -> None:
        clean_exam_id = str(getattr(state, "exam_id", "") or "").strip()
        clean_conversation_id = str(getattr(state, "conversation_id", "") or "").strip()
        if not clean_exam_id:
            raise ValueError("exam_id is required")
        if not str(getattr(state, "state_id", "") or "").strip():
            state.state_id = f"{clean_exam_id}:{clean_conversation_id or '__default__'}"
        if not str(getattr(state, "profile_id", "") or "").strip():
            state.profile_id = str(self.profile_id)
        now = time.time()
        if not float(getattr(state, "created_at", 0.0) or 0.0):
            state.created_at = now
        state.updated_at = now
        rows = [
            row for row in self._read_list(self.exam_conversation_states_file)
            if not (
                str(row.get("exam_id", "") or "").strip() == clean_exam_id
                and str(row.get("conversation_id", "") or "").strip() == clean_conversation_id
            )
        ]
        rows.append(self._to_dict(state))
        self._write_list(self.exam_conversation_states_file, rows)

    def get_exam_conversation_state(
        self,
        exam_id: str,
        conversation_id: str | None = None,
    ) -> ExamConversationState | None:
        clean_exam_id = str(exam_id or "").strip()
        clean_conversation_id = str(conversation_id or "").strip()
        candidates = [
            item for item in self._list(self.exam_conversation_states_file, ExamConversationState)
            if item.exam_id == clean_exam_id
        ]
        if clean_conversation_id:
            for item in candidates:
                if item.conversation_id == clean_conversation_id:
                    return item
            return None
        if not candidates:
            return None
        return max(candidates, key=lambda item: float(item.updated_at or item.created_at or 0.0))

    def list_exam_conversation_states(self, exam_id: str | None = None) -> list[ExamConversationState]:
        clean_exam_id = str(exam_id or "").strip()
        rows = self._list(self.exam_conversation_states_file, ExamConversationState)
        if clean_exam_id:
            rows = [item for item in rows if item.exam_id == clean_exam_id]
        return rows

    def append_exam_conversation_event(self, event: ExamConversationEvent) -> None:
        if not str(getattr(event, "event_id", "") or "").strip():
            event.event_id = str(time.time_ns())
        if not str(getattr(event, "profile_id", "") or "").strip():
            event.profile_id = str(self.profile_id)
        if not float(getattr(event, "created_at", 0.0) or 0.0):
            event.created_at = time.time()
        rows = self._read_list(self.exam_conversation_events_file)
        rows.append(self._to_dict(event))
        self._write_list(self.exam_conversation_events_file, rows)

    def list_exam_conversation_events(
        self,
        exam_id: str | None = None,
        conversation_id: str | None = None,
        event_type: str | None = None,
    ) -> list[ExamConversationEvent]:
        clean_exam_id = str(exam_id or "").strip()
        clean_conversation_id = str(conversation_id or "").strip()
        clean_type = str(event_type or "").strip()
        rows = self._list(self.exam_conversation_events_file, ExamConversationEvent)
        if clean_exam_id:
            rows = [item for item in rows if item.exam_id == clean_exam_id]
        if clean_conversation_id:
            rows = [item for item in rows if item.conversation_id == clean_conversation_id]
        if clean_type:
            rows = [item for item in rows if item.event_type == clean_type]
        return sorted(rows, key=lambda item: float(item.created_at or 0.0))

    def save_mastery_record(self, record: MasteryRecord) -> None:
        rows = [
            row for row in self._read_list(self.mastery_records_file)
            if not (
                str(row.get("exam_id", "") or "").strip() == str(record.exam_id or "").strip()
                and str(row.get("chapter_id", "") or "").strip() == str(record.chapter_id or "").strip()
            )
        ]
        rows.append(self._to_dict(record))
        self._write_list(self.mastery_records_file, rows)

    def list_mastery_records(self, exam_id: str) -> list[MasteryRecord]:
        clean_exam_id = str(exam_id or "").strip()
        return [item for item in self._list(self.mastery_records_file, MasteryRecord) if item.exam_id == clean_exam_id]

    def save_mistake_record(self, record: MistakeRecord) -> None:
        self._upsert_one(self.mistake_records_file, record, "mistake_id")

    def list_mistake_records(self, exam_id: str) -> list[MistakeRecord]:
        clean_exam_id = str(exam_id or "").strip()
        return [item for item in self._list(self.mistake_records_file, MistakeRecord) if item.exam_id == clean_exam_id]

    def save_anki_card_drafts(self, exam_id: str, chapter_id: str, drafts: list[AnkiCardDraft]) -> None:
        clean_exam_id = str(exam_id or "").strip()
        clean_chapter_id = str(chapter_id or "").strip()
        rows = [
            row for row in self._read_list(self.anki_card_drafts_file)
            if not (
                str(row.get("exam_id", "") or "").strip() == clean_exam_id
                and str(row.get("chapter_id", "") or "").strip() == clean_chapter_id
            )
        ]
        for draft in drafts:
            draft.exam_id = clean_exam_id
            draft.chapter_id = clean_chapter_id
            rows.append(self._to_dict(draft))
        self._write_list(self.anki_card_drafts_file, rows)

    def list_anki_card_drafts(self, exam_id: str, chapter_id: str) -> list[AnkiCardDraft]:
        clean_exam_id = str(exam_id or "").strip()
        clean_chapter_id = str(chapter_id or "").strip()
        return [
            item for item in self._list(self.anki_card_drafts_file, AnkiCardDraft)
            if item.exam_id == clean_exam_id and item.chapter_id == clean_chapter_id
        ]

    def save_anki_export_batch(self, batch: AnkiExportBatch) -> None:
        self._upsert_one(self.anki_export_batches_file, batch, "batch_id")

    def list_anki_export_batches(self, exam_id: str, chapter_id: str | None = None) -> list[AnkiExportBatch]:
        clean_exam_id = str(exam_id or "").strip()
        clean_chapter_id = str(chapter_id or "").strip()
        rows = [item for item in self._list(self.anki_export_batches_file, AnkiExportBatch) if item.exam_id == clean_exam_id]
        if clean_chapter_id:
            rows = [item for item in rows if item.chapter_id == clean_chapter_id]
        return rows

    def save_external_practice_run(self, run: ExternalPracticeRun) -> None:
        now = time.time()
        if not float(getattr(run, "created_at", 0.0) or 0.0):
            run.created_at = now
        run.updated_at = now
        if not str(getattr(run, "profile_id", "") or "").strip():
            run.profile_id = str(self.profile_id)
        self._upsert_one(self.external_practice_runs_file, run, "run_id")

    def get_external_practice_run(self, run_id: str) -> ExternalPracticeRun | None:
        clean_id = str(run_id or "").strip()
        for item in self._list(self.external_practice_runs_file, ExternalPracticeRun):
            if item.run_id == clean_id:
                return item
        return None

    def list_external_practice_runs(
        self,
        exam_id: str | None = None,
        chapter_id: str | None = None,
    ) -> list[ExternalPracticeRun]:
        clean_exam_id = str(exam_id or "").strip()
        clean_chapter_id = str(chapter_id or "").strip()
        rows = self._list(self.external_practice_runs_file, ExternalPracticeRun)
        if clean_exam_id:
            rows = [item for item in rows if item.exam_id == clean_exam_id]
        if clean_chapter_id:
            rows = [item for item in rows if item.chapter_id == clean_chapter_id]
        return rows

    def save_workbook_question_index(
        self,
        exam_id: str,
        chapter_id: str,
        workbook_book_id: str,
        questions: list[WorkbookQuestionIndex],
    ) -> None:
        clean_exam_id = str(exam_id or "").strip()
        clean_chapter_id = str(chapter_id or "").strip()
        clean_workbook_id = str(workbook_book_id or "").strip()
        rows = [
            row for row in self._read_list(self.workbook_question_index_file)
            if not (
                str(row.get("exam_id", "") or "").strip() == clean_exam_id
                and str(row.get("chapter_id", "") or "").strip() == clean_chapter_id
                and str(row.get("workbook_book_id", "") or "").strip() == clean_workbook_id
            )
        ]
        now = time.time()
        for question in list(questions or []):
            question.exam_id = clean_exam_id
            question.chapter_id = clean_chapter_id
            question.workbook_book_id = clean_workbook_id
            if not float(getattr(question, "created_at", 0.0) or 0.0):
                question.created_at = now
            question.updated_at = now
            if not str(getattr(question, "profile_id", "") or "").strip():
                question.profile_id = str(self.profile_id)
            rows.append(self._to_dict(question))
        self._write_list(self.workbook_question_index_file, rows)

    def list_workbook_question_index(
        self,
        exam_id: str,
        chapter_id: str | None = None,
        workbook_book_id: str | None = None,
        *,
        status: str | None = "active",
    ) -> list[WorkbookQuestionIndex]:
        clean_exam_id = str(exam_id or "").strip()
        clean_chapter_id = str(chapter_id or "").strip()
        clean_workbook_id = str(workbook_book_id or "").strip()
        clean_status = str(status or "").strip()
        rows = [item for item in self._list(self.workbook_question_index_file, WorkbookQuestionIndex) if item.exam_id == clean_exam_id]
        if clean_chapter_id:
            rows = [item for item in rows if item.chapter_id == clean_chapter_id]
        if clean_workbook_id:
            rows = [item for item in rows if item.workbook_book_id == clean_workbook_id]
        if clean_status:
            rows = [item for item in rows if item.status == clean_status]
        return rows

    def save_exam_difficulty_profile(self, profile: ExamDifficultyProfile) -> None:
        now = time.time()
        if not float(getattr(profile, "created_at", 0.0) or 0.0):
            profile.created_at = now
        profile.updated_at = now
        if not str(getattr(profile, "profile_id", "") or "").strip():
            profile.profile_id = str(self.profile_id)
        rows = [
            row for row in self._read_list(self.exam_difficulty_profiles_file)
            if str(row.get("exam_id", "") or "").strip() != str(profile.exam_id or "").strip()
        ]
        rows.append(self._to_dict(profile))
        self._write_list(self.exam_difficulty_profiles_file, rows)

    def get_exam_difficulty_profile(self, exam_id: str) -> ExamDifficultyProfile | None:
        clean_exam_id = str(exam_id or "").strip()
        for item in self._list(self.exam_difficulty_profiles_file, ExamDifficultyProfile):
            if item.exam_id == clean_exam_id:
                return item
        return None

    def export_exam_bundle(self, exam_id: str) -> dict[str, Any]:
        clean_exam_id = str(exam_id or "").strip()
        if not clean_exam_id:
            raise ValueError("exam_id is required")
        sessions = self.list_practice_sessions(clean_exam_id)
        session_ids = {item.session_id for item in sessions}
        items = {
            "exam_profiles": [self._to_dict(item) for item in self.list_exam_profiles() if item.exam_id == clean_exam_id],
            "chapter_plans": [self._to_dict(item) for item in self.list_chapter_plans(clean_exam_id)],
            "book_bindings": [self._to_dict(item) for item in self.list_book_bindings(clean_exam_id)],
            "practice_sessions": [self._to_dict(item) for item in sessions],
            "practice_items": [
                self._to_dict(item)
                for item in self._list(self.practice_items_file, PracticeItem)
                if item.session_id in session_ids
            ],
            "mastery_records": [self._to_dict(item) for item in self.list_mastery_records(clean_exam_id)],
            "mistake_records": [self._to_dict(item) for item in self.list_mistake_records(clean_exam_id)],
            "anki_card_drafts": [
                self._to_dict(item)
                for item in self._list(self.anki_card_drafts_file, AnkiCardDraft)
                if item.exam_id == clean_exam_id
            ],
            "anki_export_batches": [self._to_dict(item) for item in self.list_anki_export_batches(clean_exam_id)],
            "external_practice_runs": [self._to_dict(item) for item in self.list_external_practice_runs(clean_exam_id)],
            "workbook_question_index": [self._to_dict(item) for item in self.list_workbook_question_index(clean_exam_id, status=None)],
            "exam_difficulty_profiles": [
                self._to_dict(item)
                for item in self._list(self.exam_difficulty_profiles_file, ExamDifficultyProfile)
                if item.exam_id == clean_exam_id
            ],
            "exam_conversation_states": [self._to_dict(item) for item in self.list_exam_conversation_states(clean_exam_id)],
            "exam_conversation_events": [self._to_dict(item) for item in self.list_exam_conversation_events(clean_exam_id)],
            "learning_path_plans": [self._to_dict(item) for item in self.list_learning_path_plans()],
            "learning_path_tasks": [self._to_dict(item) for item in self.list_learning_path_tasks(clean_exam_id)],
            "practice_evaluations": [self._to_dict(item) for item in self.list_practice_evaluations(clean_exam_id)],
        }
        return {
            "schema_version": 1,
            "exported_at": time.time(),
            "profile_id": self.profile_id,
            "exam_id": clean_exam_id,
            "items": items,
        }

    def import_exam_bundle(self, bundle: dict[str, Any], *, profile_id: str | None = None) -> str:
        payload = dict(bundle or {})
        items = payload.get("items")
        if not isinstance(items, dict):
            raise ValueError("invalid exam bundle")
        clean_exam_id = str(payload.get("exam_id", "") or "").strip()
        target_profile = str(profile_id or self.profile_id or "__guest__")

        def rows(name: str) -> list[dict[str, Any]]:
            raw = items.get(name, [])
            if not isinstance(raw, list):
                return []
            result = []
            for item in raw:
                if not isinstance(item, dict):
                    continue
                row = dict(item)
                if "profile_id" in row:
                    row["profile_id"] = target_profile
                result.append(row)
            return result

        for row in rows("exam_profiles"):
            clean_exam_id = clean_exam_id or str(row.get("exam_id", "") or "").strip()
            profile = self._from_dict(ExamProfile, row)
            if not profile.profile_id:
                profile.profile_id = target_profile
            self.save_exam_profile(profile)
        if not clean_exam_id:
            raise ValueError("exam bundle does not contain an exam_id")

        for row in rows("chapter_plans"):
            self._upsert_one(self.chapter_plans_file, self._from_dict(ExamChapterPlan, row), "chapter_id")
        for row in rows("book_bindings"):
            self._upsert_one(self.book_bindings_file, self._from_dict(BookExamBinding, row), "binding_id")
        for row in rows("practice_sessions"):
            self.save_practice_session(self._from_dict(PracticeSession, row))
        for row in rows("practice_items"):
            self._upsert_one(self.practice_items_file, self._from_dict(PracticeItem, row), "item_id")
        for row in rows("mastery_records"):
            self.save_mastery_record(self._from_dict(MasteryRecord, row))
        for row in rows("mistake_records"):
            self.save_mistake_record(self._from_dict(MistakeRecord, row))
        for row in rows("anki_card_drafts"):
            self._upsert_one(self.anki_card_drafts_file, self._from_dict(AnkiCardDraft, row), "draft_id")
        for row in rows("anki_export_batches"):
            self.save_anki_export_batch(self._from_dict(AnkiExportBatch, row))
        for row in rows("external_practice_runs"):
            self.save_external_practice_run(self._from_dict(ExternalPracticeRun, row))
        for row in rows("workbook_question_index"):
            self._upsert_one(self.workbook_question_index_file, self._from_dict(WorkbookQuestionIndex, row), "question_id")
        for row in rows("exam_difficulty_profiles"):
            self.save_exam_difficulty_profile(self._from_dict(ExamDifficultyProfile, row))
        for row in rows("exam_conversation_states"):
            self.save_exam_conversation_state(self._from_dict(ExamConversationState, row))
        for row in rows("exam_conversation_events"):
            self.append_exam_conversation_event(self._from_dict(ExamConversationEvent, row))
        for row in rows("learning_path_plans"):
            self.save_learning_path_plan(self._from_dict(LearningPathPlan, row))
        for row in rows("learning_path_tasks"):
            self._upsert_one(self.learning_path_tasks_file, self._from_dict(LearningPathTask, row), "task_id")
        for row in rows("practice_evaluations"):
            self.save_practice_evaluation(self._from_dict(PracticeEvaluation, row))
        return clean_exam_id

    def replace_exam_book_id(self, exam_id: str, old_book_id: str, new_book_id: str) -> dict[str, int]:
        clean_exam_id = str(exam_id or "").strip()
        old_id = str(old_book_id or "").strip()
        new_id = str(new_book_id or "").strip()
        if not clean_exam_id:
            raise ValueError("exam_id is required")
        if not old_id or not new_id:
            raise ValueError("old_book_id and new_book_id are required")
        if old_id == new_id:
            return {}
        counts: dict[str, int] = {}

        def _replace(value: str) -> str:
            return new_id if str(value or "").strip() == old_id else str(value or "")

        def _replace_list(values: list[str]) -> tuple[list[str], bool]:
            changed = False
            result: list[str] = []
            seen: set[str] = set()
            for value in list(values or []):
                item = _replace(str(value or "").strip())
                if item != str(value or "").strip():
                    changed = True
                if item and item not in seen:
                    seen.add(item)
                    result.append(item)
            return result, changed

        profile = self.get_exam_profile(clean_exam_id)
        if profile is not None:
            changed = False
            if profile.main_book_id == old_id:
                profile.main_book_id = new_id
                changed = True
            profile.syllabus_book_ids, syllabus_changed = _replace_list(profile.syllabus_book_ids)
            profile.past_paper_book_ids, paper_changed = _replace_list(profile.past_paper_book_ids)
            changed = changed or syllabus_changed or paper_changed
            if changed:
                self.save_exam_profile(profile)
                counts["exam_profiles"] = 1

        plans = self.list_chapter_plans(clean_exam_id)
        plan_changed = 0
        for plan in plans:
            if str(plan.book_id or "").strip() == old_id:
                plan.book_id = new_id
                plan_changed += 1
        if plan_changed:
            self.save_chapter_plans(clean_exam_id, plans)
            counts["chapter_plans"] = plan_changed

        binding_changed = 0
        for binding in self.list_book_bindings(clean_exam_id):
            changed = False
            if str(binding.main_book_id or "").strip() == old_id:
                binding.main_book_id = new_id
                changed = True
            if str(binding.workbook_book_id or "").strip() == old_id:
                binding.workbook_book_id = new_id
                changed = True
            if changed:
                self.save_book_binding(binding)
                binding_changed += 1
        if binding_changed:
            counts["book_bindings"] = binding_changed

        session_changed = 0
        item_changed = 0
        for session in self.list_practice_sessions(clean_exam_id):
            if str(session.current_book_id or "").strip() == old_id:
                session.current_book_id = new_id
                self.save_practice_session(session)
                session_changed += 1
            items = self.list_practice_items(session.session_id)
            changed_items = 0
            for item in items:
                if str(item.source_book_id or "").strip() == old_id:
                    item.source_book_id = new_id
                    changed_items += 1
            if changed_items:
                self.save_practice_items(session.session_id, items)
                item_changed += changed_items
        if session_changed:
            counts["practice_sessions"] = session_changed
        if item_changed:
            counts["practice_items"] = item_changed

        mistake_changed = 0
        for mistake in self.list_mistake_records(clean_exam_id):
            if str(mistake.source_book_id or "").strip() == old_id:
                mistake.source_book_id = new_id
                self.save_mistake_record(mistake)
                mistake_changed += 1
        if mistake_changed:
            counts["mistake_records"] = mistake_changed

        drafts = self._list(self.anki_card_drafts_file, AnkiCardDraft)
        draft_changed = 0
        for draft in drafts:
            if draft.exam_id == clean_exam_id and str(draft.source_book_id or "").strip() == old_id:
                draft.source_book_id = new_id
                draft_changed += 1
        if draft_changed:
            self._write_list(self.anki_card_drafts_file, [self._to_dict(item) for item in drafts])
            counts["anki_card_drafts"] = draft_changed

        questions = self._list(self.workbook_question_index_file, WorkbookQuestionIndex)
        question_changed = 0
        for question in questions:
            if question.exam_id != clean_exam_id:
                continue
            changed = False
            if str(question.main_book_id or "").strip() == old_id:
                question.main_book_id = new_id
                changed = True
            if str(question.workbook_book_id or "").strip() == old_id:
                question.workbook_book_id = new_id
                changed = True
            if changed:
                question_changed += 1
        if question_changed:
            self._write_list(self.workbook_question_index_file, [self._to_dict(item) for item in questions])
            counts["workbook_question_index"] = question_changed

        state_changed = 0
        for state in self.list_exam_conversation_states(clean_exam_id):
            if str(state.current_book_id or "").strip() == old_id:
                state.current_book_id = new_id
                self.save_exam_conversation_state(state)
                state_changed += 1
        if state_changed:
            counts["exam_conversation_states"] = state_changed
        return counts
