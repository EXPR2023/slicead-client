from types import SimpleNamespace

import json
import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QWidget,
    QMessageBox,
    QTextBrowser,
    QPushButton,
    QVBoxLayout,
    QInputDialog,
    QFileDialog,
    QLineEdit,
    QDialog,
    QPlainTextEdit,
    QSizePolicy,
    QDockWidget,
)

from slicead.ui.llm_explain_dialog import (
    AutoGrowChatInput,
    ExamActivationDialog,
    LatexMarkdownCard,
    LlmExplainDialog,
    ReviewQuestionPickerDialog,
    SkillEditDialog,
    SkillManagerDialog,
    TraceProcessCard,
    _can_render_latex_markdown,
)
from slicead.ui.styles.theme_manager import ThemeEngine
from slicead.ui.viewer_window import (
    LlmChatDockTitleBar,
    LlmChatDockWidget,
    LlmWorkspaceDockTitleBar,
    ViewerWindow,
)
from slicead.ui.exam_mode_dialog import ExamModeDashboardDialog


class _FakeService:
    def __init__(self):
        self.questions = []
        self.prompt_contexts = []
        self.review_candidates = []
        self.saved_review_states = []
        self.review_snapshot_calls = []
        self.deck_edit_calls = []
        self.review_snapshot_response = (
            True,
            "已读取 Anki 快照",
            {
                "ok": True,
                "source": "anki_connect",
                "fetched_at": 1700000000.0,
                "summary": {"deck_count": 2, "reviewed_today": 5, "total_cards": 120},
                "deck_meta": [{"name": "Default"}, {"name": "Math"}],
                "message": "已读取 Anki 快照",
            },
        )
        self.repository: object | None = SimpleNamespace(
            get_llm_settings=lambda: SimpleNamespace(
                byok_model="",
                model="gpt-4o-mini",
                differential_enabled=False,
                differential_function="",
                differential_model="",
                differential_models=[],
            ),
            get_book=lambda _filepath: None,
            get_books_map=lambda: {},
            get_book_agents=lambda: [],
        )
        self.current_session = {"messages": [], "display_messages": [], "conversation_mode": "default"}
        self.session_history = []
        self._history_counter = 0

    def build_system_prompt(self, selected_text, context_payload):
        snapshot = dict(context_payload or {})
        self.prompt_contexts.append(snapshot)
        first_candidate = ""
        candidates = snapshot.get("candidates", [])
        if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict):
            first_candidate = str(candidates[0].get("id", "") or "")
        return f"system-page={snapshot.get('current_page')} candidate={first_candidate} selected={selected_text}"

    def build_user_prompt(self, question=None):
        return question or "解释当前内容"

    def record_user_question(self, question: str):
        self.questions.append(question)

    def load_book_chat_session(self, filepath: str | None):
        _ = filepath
        return {
            "history": [dict(item) for item in self.session_history],
            "messages": [dict(item) for item in self.current_session["messages"]],
            "display_messages": [dict(item) for item in self.current_session["display_messages"]],
            "conversation_mode": str(self.current_session.get("conversation_mode", "default") or "default"),
        }

    def save_book_chat_session(self, filepath: str | None, messages, display_messages, conversation_mode: str = "default"):
        _ = filepath
        self.current_session = {
            "messages": [dict(item) for item in messages if isinstance(item, dict)],
            "display_messages": [dict(item) for item in display_messages if isinstance(item, dict)],
            "conversation_mode": str(conversation_mode or "default"),
        }

    def clear_book_chat_session(self, filepath: str | None):
        _ = filepath
        self.current_session = {"messages": [], "display_messages": [], "conversation_mode": "default"}

    def list_book_chat_session_history(self, filepath: str | None):
        _ = filepath
        return [dict(item) for item in self.session_history]

    def archive_book_chat_session(
        self,
        filepath: str | None,
        messages=None,
        display_messages=None,
        title: str = "",
        session_id: str = "",
        conversation_mode: str = "default",
    ):
        _ = filepath
        source_messages = messages if messages is not None else self.current_session["messages"]
        source_display_messages = display_messages if display_messages is not None else self.current_session["display_messages"]
        if not source_messages and not source_display_messages:
            return {}
        self._history_counter += 1
        item = {
            "session_id": str(session_id or "").strip() or f"session-{self._history_counter}",
            "title": title or "未命名会话",
            "conversation_mode": str(conversation_mode or "default"),
            "updated_at": float(self._history_counter),
            "messages": [dict(row) for row in source_messages if isinstance(row, dict)],
            "display_messages": [dict(row) for row in source_display_messages if isinstance(row, dict)],
        }
        self.session_history.insert(0, item)
        self.current_session = {"messages": [], "display_messages": [], "conversation_mode": "default"}
        return dict(item)

    def restore_book_chat_session_from_history(self, filepath: str | None, session_id: str):
        _ = filepath
        for item in self.session_history:
            if item["session_id"] != session_id:
                continue
            self.current_session = {
                "messages": [dict(row) for row in item["messages"]],
                "display_messages": [dict(row) for row in item["display_messages"]],
                "conversation_mode": str(item.get("conversation_mode", "default") or "default"),
            }
            return {
                "history": [dict(entry) for entry in self.session_history],
                "messages": [dict(row) for row in item["messages"]],
                "display_messages": [dict(row) for row in item["display_messages"]],
                "conversation_mode": str(item.get("conversation_mode", "default") or "default"),
            }
        return {
            "history": [dict(entry) for entry in self.session_history],
            "messages": [],
            "display_messages": [],
            "conversation_mode": "default",
        }

    def delete_book_chat_session_history_item(self, filepath: str | None, session_id: str):
        _ = filepath
        before = len(self.session_history)
        self.session_history = [item for item in self.session_history if item["session_id"] != session_id]
        return len(self.session_history) != before

    def get_question_candidates(self, filepath: str, max_items: int = 8):
        _ = filepath
        return [dict(item) for item in self.review_candidates[: max(1, int(max_items or 8))]]

    def get_review_state(self, filepath: str, max_queue_items: int = 12, rebuild_if_empty: bool = True):
        _ = filepath
        _ = rebuild_if_empty
        queue = [dict(item) for item in self.review_candidates[: max(1, int(max_queue_items or 12))]]
        active_item_id = str(queue[0].get("id", "") or "").strip() if queue else ""
        return {
            "queue": queue,
            "current_index": 0,
            "active_item_id": active_item_id,
            "completed_item_ids": [],
        }

    def save_review_state(self, filepath: str, review_state: dict, history_item: dict | None = None):
        snapshot = {
            "filepath": filepath,
            "review_state": dict(review_state or {}),
            "history_item": dict(history_item) if isinstance(history_item, dict) else None,
        }
        self.saved_review_states.append(snapshot)
        return dict(review_state or {})

    def fetch_anki_review_snapshot(self, context_payload: dict, max_items: int = 20):
        _ = max_items
        self.review_snapshot_calls.append(dict(context_payload or {}))
        return self.review_snapshot_response

    def create_anki_deck(self, deck_name: str):
        clean_name = str(deck_name or "").strip()
        self.deck_edit_calls.append(("create", clean_name))
        return True, f"已创建牌组：{clean_name}", {"deck_name": clean_name}

    def rename_anki_deck(self, old_name: str, new_name: str):
        clean_old_name = str(old_name or "").strip()
        clean_new_name = str(new_name or "").strip()
        self.deck_edit_calls.append(("rename", clean_old_name, clean_new_name))
        return True, f"已重命名牌组：{clean_old_name} -> {clean_new_name}", {"old_name": clean_old_name, "new_name": clean_new_name}

    def move_anki_cards_to_deck(self, card_ids: list[int], target_deck: str):
        normalized_ids = [int(item) for item in card_ids]
        clean_target_deck = str(target_deck or "").strip()
        self.deck_edit_calls.append(("move", normalized_ids, clean_target_deck))
        return True, f"已移动 {len(normalized_ids)} 张卡片到牌组 {clean_target_deck}", {"card_ids": normalized_ids, "target_deck": clean_target_deck}


class _FakeRepository:
    def __init__(self):
        self._settings = SimpleNamespace(review_results_csv_path="")
        self._books = {}

    def get_llm_settings(self):
        return self._settings

    def save_llm_settings(self, settings):
        self._settings = settings

    def get_book_agents(self):
        return []

    def get_book(self, filepath: str):
        return self._books.get(filepath)

    def get_books_map(self):
        return dict(self._books)

    def update_book_related_books(self, filepath: str, related_book_ids, save_immediately: bool = True):
        _ = save_immediately
        book = self._books.get(filepath)
        if book is None:
            return False
        book.related_book_ids = list(related_book_ids or [])
        return True


class _FakeHost(QWidget):
    def __init__(self):
        super().__init__()
        self.page = 1
        self.pdf_filepath = ""
        self.text_selection_overlay: object | None = None

    def get_page_number_standard_context(self):
        return {
            "page_number_standard": "physical",
            "logical_start_physical": 1,
            "logical_start_source": "default",
            "current_page_physical": self.page,
            "current_page_display": self.page,
            "total_pages_physical": 120,
            "total_pages_display": 120,
        }


class _FakeExamBridge:
    def __init__(self, *, active: bool = False, has_profile: bool = False):
        self.active = bool(active)
        self.has_profile = bool(has_profile or active)
        self.calls = []

    def _book_id_for_path(self, filepath: str):
        _ = filepath
        return "book-current"

    def _active_exam_profiles_for_book(self, book_id: str):
        _ = book_id
        if not self.active:
            return []
        return [SimpleNamespace(exam_id="exam-1", status="active", main_book_id="book-current")]

    def _create_exam_profile_for_book(self, filepath: str):
        self.calls.append(("create", filepath))
        self.has_profile = True
        self.active = True
        return True

    def _initialize_or_confirm_exam_for_book(self, filepath: str):
        self.calls.append(("confirm", filepath))
        self.has_profile = True
        self.active = True
        return True

    def _bind_workbook_to_exam(self, filepath: str):
        self.calls.append(("bind", filepath))
        self.active = True
        return True

    def _open_exam_mode_dashboard(self, filepath: str):
        self.calls.append(("dashboard", filepath))
        return True

    def _edit_exam_profile_for_book(self, filepath: str):
        self.calls.append(("edit", filepath))
        return True

    def _reset_exam_profile_for_book(self, filepath: str):
        self.calls.append(("reset", filepath))
        self.active = False
        self.has_profile = False
        return True

    def _start_exam_chapter_practice(self, filepath: str):
        self.calls.append(("practice", filepath))
        return True

    def _open_exam_mistake_book(self, filepath: str):
        self.calls.append(("mistakes", filepath))
        return True

    def _export_exam_chapter_anki(self, filepath: str):
        self.calls.append(("anki", filepath))
        return True


class _FakeExamService:
    def __init__(self, bridge: _FakeExamBridge):
        self.bridge = bridge

    def list_exam_profiles_for_book(self, book_id: str):
        _ = book_id
        if not self.bridge.has_profile:
            return []
        status = "active" if self.bridge.active else "draft"
        return [SimpleNamespace(exam_id="exam-1", status=status, main_book_id="book-current")]

    def check_anki_connectivity(self):
        return {"ok": True, "deck_count": 1, "deck_names": ["Default"], "message": "ok"}

    def resolve_active_exam_context_for_book(self, book_id: str, *, conversation_id: str = ""):
        overview = self.build_exam_session_overview(book_id, conversation_id=conversation_id)
        return dict(overview.get("context", {}) or {}) if isinstance(overview, dict) else {}

    def build_exam_session_overview(self, book_id: str, *, conversation_id: str = ""):
        _ = book_id
        if not self.bridge.active:
            return {"ok": False, "message": "", "context": {}}
        return {
            "ok": True,
            "exam_id": "exam-1",
            "message": (
                "## 应试会话状态\n\n"
                "已恢复考试档案：**期末考试**。\n\n"
                "<!-- slicead:exam_session_overview exam_id=exam-1 -->"
            ),
            "context": {
                "exam_id": "exam-1",
                "conversation_id": conversation_id,
                "current_book": {"book_id": "book-current", "role": "main_textbook"},
                "main_textbook": {"book_id": "book-current"},
                "exam_profile": {"exam_id": "exam-1", "name": "期末考试", "status": "active"},
                "chapter_plans": [
                    {
                        "chapter_id": "chapter-1",
                        "title": "第一章",
                        "weight_percent": 30,
                        "confidence": 0.8,
                        "planning_mode": "exam_blueprint",
                    }
                ],
                "workbooks": [{"book_id": "book-workbook", "title": "同步练习", "question_count": 12}],
                "workbook_status": {"binding_count": 1, "indexed_question_count": 12},
                "references": [{"book_id": "book-syllabus", "title": "考纲", "role": "syllabus"}],
                "reference_materials": {"has_syllabus_text": True, "has_past_paper_text": False},
                "chapter_plan_migration": {"needs_upgrade": False, "low_confidence_count": 0},
                "mistake_summary": {"total_count": 2, "open_count": 1, "recent": []},
                "recent_practice": {"recent_sessions": [], "recent_anki_runs": []},
                "conversation_state": {"status": "showing_overview", "chapter_id": "chapter-1"},
                "anki": {"connection_status": "not_checked", "batch_count": 0, "latest_run": {}},
                "chapter_mastery": [],
                "mastery_snapshot": {
                    "summary": {"chapter_count": 1, "average_mastery": 0.4},
                    "chapters": [
                        {
                            "chapter_id": "chapter-1",
                            "title": "第一章",
                            "mastery_score": 0.4,
                            "suggested_action": {"intent": "start_chapter_practice", "label": "开始练习"},
                        }
                    ],
                    "pending_actions": [
                        {
                            "type": "exam_intent",
                            "intent": "start_chapter_practice",
                            "exam_id": "exam-1",
                            "chapter_id": "chapter-1",
                        }
                    ],
                },
                "feedback_tools": [{"tool_id": "internal_practice", "status": "available"}],
            },
        }


def _attach_exam_app(host: _FakeHost, bridge: _FakeExamBridge):
    host.app = SimpleNamespace(bookshelf_view=bridge, exam_mode_service=_FakeExamService(bridge))


def _pump_until(qapp, predicate, *, timeout_ms: int = 1000, step_ms: int = 10):
    elapsed = 0
    while elapsed <= timeout_ms:
        qapp.processEvents()
        if predicate():
            return True
        QTest.qWait(step_ms)
        elapsed += step_ms
    qapp.processEvents()
    return bool(predicate())


class _FakeOverlay:
    def __init__(self, host: _FakeHost):
        self._host = host
        self._selected_text = ""

    def _clean_text(self, text):
        return str(text or "").strip()

    def _extract_selection_context(self, max_chars: int = 900, *, include_current_page_text_when_unselected: bool = True):
        _ = max_chars
        page = int(self._host.page)
        candidates = []
        if include_current_page_text_when_unselected or self._selected_text:
            candidates = [{"id": f"p{page}", "text": f"page-{page} body text"}]
        return {
            "candidates": candidates,
            "filepath": "demo.pdf",
            "current_page": page,
            "current_page_physical": page,
            "page_count": 120,
            "page_number_standard": "physical",
            "logical_start_physical": 1,
        }


class _SkillImportService:
    def __init__(self, import_results=None):
        self.import_results = list(import_results or [])
        self.import_calls = []
        self.local_payload = {"skills": [], "diagnostics": []}

    def get_global_skill_memory(self):
        return {"skills": []}

    def get_book_skill_memory(self, filepath: str):
        _ = filepath
        return {"skills": []}

    def get_local_skill_package_rules(self):
        return {
            "skills": [dict(item) for item in self.local_payload.get("skills", [])],
            "diagnostics": [dict(item) for item in self.local_payload.get("diagnostics", [])],
        }

    def import_local_skill_package(self, source_dir: str, overwrite: bool = False):
        self.import_calls.append((source_dir, overwrite))
        if self.import_results:
            result = dict(self.import_results.pop(0))
        else:
            result = {
                "ok": True,
                "package_id": "pkg",
                "rule_count": 1,
                "scopes": ["local"],
                "diagnostics": [],
            }
        if result.get("ok"):
            scope = str((result.get("scopes") or ["local"])[0] or "local")
            self.local_payload = {
                "skills": [
                    {
                        "id": f"{result.get('package_id', 'pkg')}:rule",
                        "scope": scope,
                        "summary": "Imported UI rule.",
                        "kind": "workflow",
                        "status": "active",
                        "confidence": 1.0,
                        "hit_count": 1,
                        "evidence": "",
                        "source": "local_package",
                        "source_ref": f"{result.get('package_id', 'pkg')}:rule",
                        "priority": 50,
                        "tags": [],
                        "applies_to": {},
                        "_readonly": True,
                    }
                ],
                "diagnostics": list(result.get("diagnostics", [])),
            }
        return result


def test_skill_manager_has_import_local_package_button(qapp):
    dialog = SkillManagerDialog(None, _SkillImportService(), "global")

    button_texts = {button.text() for button in dialog.findChildren(QPushButton)}
    assert "导入本地 skill 包" in button_texts

    dialog.close()


def test_skill_manager_import_button_imports_and_refreshes(qapp, monkeypatch, tmp_path):
    source_dir = str(tmp_path / "skill-source")
    service = _SkillImportService()
    dialog = SkillManagerDialog(None, service, "global")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_args, **_kwargs: source_dir)

    dialog.btn_import_local_package.click()
    qapp.processEvents()

    assert service.import_calls == [(source_dir, False)]
    assert dialog.changed is True
    assert dialog.list_widget.count() == 1
    assert "Imported UI rule." in dialog.list_widget.item(0).text()
    feedback_text = dialog.feedback_label.text()
    assert "有效规则 1" in feedback_text
    assert ("条" in feedback_text) or ("matches" in feedback_text)

    dialog.close()


def test_skill_manager_import_conflict_can_overwrite(qapp, monkeypatch, tmp_path):
    source_dir = str(tmp_path / "skill-source")
    service = _SkillImportService(
        import_results=[
            {
                "ok": False,
                "exists": True,
                "package_id": "pkg",
                "rule_count": 1,
                "scopes": ["local"],
                "diagnostics": [],
            },
            {
                "ok": True,
                "package_id": "pkg",
                "rule_count": 1,
                "scopes": ["local"],
                "diagnostics": [],
            },
        ]
    )
    dialog = SkillManagerDialog(None, service, "global")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_args, **_kwargs: source_dir)
    monkeypatch.setattr(QMessageBox, "question", lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes)

    dialog.btn_import_local_package.click()
    qapp.processEvents()

    assert service.import_calls == [(source_dir, False), (source_dir, True)]
    assert dialog.changed is True
    assert dialog.list_widget.count() == 1

    dialog.close()


def test_skill_edit_dialog_allows_priority_edit(qapp):
    dialog = SkillEditDialog(
        None,
        "编辑 skill",
        {"workflow": "工作流"},
        {"summary": "Existing rule.", "kind": "workflow", "status": "active", "priority": 70},
    )

    assert dialog.priority_spin.value() == 70
    dialog.priority_spin.setValue(85)

    assert dialog.payload()["priority"] == 85

    dialog.close()


def test_skill_edit_dialog_defaults_priority_to_50(qapp):
    dialog = SkillEditDialog(None, "新建 skill", {"workflow": "工作流"}, None)

    assert dialog.priority_spin.value() == 50
    dialog.summary_edit.setPlainText("New rule.")

    assert dialog.payload()["priority"] == 50

    dialog.close()


def test_tool_capability_mode_combo_persists_from_chat_input_footer(qapp):
    host = _FakeHost()
    service = _FakeService()
    repository = _FakeRepository()
    repository._settings = SimpleNamespace(
        byok_model="",
        model="gpt-4o-mini",
        differential_enabled=False,
        differential_function="",
        differential_model="",
        differential_models=[],
        review_results_csv_path="",
        tool_capability_mode="safe",
    )
    service.repository = repository

    dialog = LlmExplainDialog(host, service, selected_text="", context_payload={"filepath": "demo.pdf"})
    dialog.show()
    qapp.processEvents()

    assert dialog.combo_tool_capability_mode.currentData() == "readonly"
    assert dialog.combo_tool_capability_mode.parentWidget() is dialog.composer_card
    assert dialog.combo_tool_capability_mode.itemText(dialog.combo_tool_capability_mode.currentIndex()) == "只读权限"

    full_index = dialog.combo_tool_capability_mode.findData("full")
    assert full_index >= 0
    dialog.combo_tool_capability_mode.setCurrentIndex(full_index)
    qapp.processEvents()

    assert repository.get_llm_settings().tool_capability_mode == "full"

    dialog.close()


def test_skill_manager_close_queues_prompt_refresh_without_sync_rebuild(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, selected_text="", context_payload={"filepath": "demo.pdf"})
    dialog.messages = [{"role": "system", "content": "old"}, {"role": "user", "content": "q"}]

    class _ChangedSkillDialog:
        changed = True

        def __init__(self, *_args, **_kwargs):
            pass

        def exec(self):
            return int(QDialog.DialogCode.Accepted)

    queued = []
    monkeypatch.setattr("slicead.ui.llm_explain_dialog.BookSkillManagerDialog", _ChangedSkillDialog)
    monkeypatch.setattr(
        dialog.chat_panel,
        "_refresh_system_prompt_from_context",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("sync prompt refresh should not run")),
    )
    monkeypatch.setattr(
        dialog.chat_panel,
        "_request_system_prompt_refresh_from_context",
        lambda *_args, **_kwargs: queued.append(True),
    )

    dialog._on_manage_book_skills_clicked()

    assert queued == [True]
    dialog.close()


def test_manual_question_refreshes_current_page_context_before_send(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        selected_text="",
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )

    monkeypatch.setattr(dialog, "_append_message", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(dialog, "_run_request", lambda: None)

    dialog.messages = [
        {"role": "system", "content": "system-page=1"},
        {"role": "assistant", "content": "上一轮回答"},
    ]
    host.page = 7
    dialog.input_edit.setText("继续解释")

    dialog._on_manual_question()

    assert dialog.context_payload["current_page"] == 7
    assert dialog.context_payload["current_page_physical"] == 7
    assert dialog.context_payload["page_count"] == 120
    assert dialog._pending_runtime_context_payload["current_page"] == 7
    assert dialog.messages[0]["content"] == "system-page=1"
    assert dialog.messages[-1] == {"role": "user", "content": "继续解释"}
    assert service.prompt_contexts == []
    assert service.questions == []
    assert dialog._pending_request_user_text == "继续解释"

    dialog.close()
    host.close()


def test_manual_question_refreshes_live_page_candidates_after_page_change(qapp, monkeypatch):
    host = _FakeHost()
    host.text_selection_overlay = _FakeOverlay(host)
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        selected_text="旧页面选中文字",
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
            "candidates": [{"id": "p1", "text": "page-1 body text"}],
        },
    )

    monkeypatch.setattr(dialog, "_append_message", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(dialog, "_run_request", lambda: None)

    dialog.messages = [
        {"role": "system", "content": "system-page=1 candidate=p1 selected=旧页面选中文字"},
        {"role": "assistant", "content": "上一轮回答"},
    ]

    host.page = 7
    dialog.input_edit.setText("现在在哪页")

    dialog._on_manual_question()

    assert dialog.context_payload["current_page"] == 7
    assert dialog.context_payload["candidates"] == []
    assert dialog.selected_text == ""
    assert dialog._pending_runtime_context_payload["candidates"] == []
    assert dialog.messages[0]["content"] == "system-page=1 candidate=p1 selected=旧页面选中文字"

    dialog.close()
    host.close()


def test_manual_question_uses_queued_session_save(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    queue_calls = []
    save_calls = []
    service.queue_book_chat_session_save = lambda filepath, messages, display_messages: queue_calls.append(
        (filepath, [dict(item) for item in messages], [dict(item) for item in display_messages])
    )
    service.save_book_chat_session = lambda filepath, messages, display_messages: save_calls.append((filepath, messages, display_messages))
    dialog = LlmExplainDialog(host, service, selected_text="", context_payload={"filepath": "demo.pdf"})

    monkeypatch.setattr(dialog, "_run_request", lambda: None)
    dialog.input_edit.setText("quick question")

    dialog._on_manual_question()

    QTest.qWait(120)
    qapp.processEvents()

    assert queue_calls
    assert save_calls == []
    assert queue_calls[-1][0] == "demo.pdf"
    assert queue_calls[-1][2][-1] == {"role": "user", "content": "quick question"}
    assert dialog._display_messages[-1] == {"role": "user", "content": "quick question"}

    dialog.close()
    host.close()


def test_loaded_session_repairs_missing_user_display_messages(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, selected_text="", context_payload={"filepath": "demo.pdf"})

    dialog._apply_loaded_session_payload(
        {
            "messages": [
                {"role": "system", "content": "system"},
                {"role": "user", "content": "where is BAC?"},
                {"role": "assistant", "content": "BAC is the budget at completion."},
            ],
            "display_messages": [
                {"role": "assistant", "content": "BAC is the budget at completion."},
            ],
        },
        initial_rows=None,
    )

    assert dialog._display_messages == [
        {"role": "user", "content": "where is BAC?"},
        {"role": "assistant", "content": "BAC is the budget at completion."},
    ]

    dialog.close()
    host.close()


def test_loaded_exam_session_restores_mode_combo(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, selected_text="", context_payload={"filepath": "demo.pdf"})

    dialog._apply_loaded_session_payload(
        {
            "conversation_mode": "exam",
            "messages": [
                {"role": "system", "content": "system prompt"},
                {"role": "user", "content": "开始应试练习"},
                {"role": "assistant", "content": "进入应试问答"},
            ],
            "display_messages": [
                {"role": "user", "content": "开始应试练习"},
                {"role": "assistant", "content": "进入应试问答"},
            ],
        },
        initial_rows=None,
    )

    assert dialog.current_conversation_mode() == "exam"
    assert dialog.mode_combo.currentData() == "exam"
    assert dialog.context_payload["conversation_mode"] == "exam"

    dialog.close()
    host.close()


def test_legacy_loaded_exam_session_infers_mode_from_system_prompt(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, selected_text="", context_payload={"filepath": "demo.pdf"})

    dialog._apply_loaded_session_payload(
        {
            "messages": [
                {"role": "system", "content": "[当前对话模式]\n- 模式：应试模式\n[Exam LLM context]"},
                {"role": "assistant", "content": "进入应试问答"},
            ],
            "display_messages": [
                {"role": "assistant", "content": "进入应试问答"},
            ],
        },
        initial_rows=None,
    )

    assert dialog.current_conversation_mode() == "exam"
    assert dialog.mode_combo.currentData() == "exam"

    dialog.close()
    host.close()


def test_loaded_default_session_does_not_infer_exam_from_stale_system_prompt(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        selected_text="",
        context_payload={"filepath": "demo.pdf", "conversation_mode": "exam", "exam_id": "old-exam"},
    )

    dialog._apply_loaded_session_payload(
        {
            "conversation_mode": "default",
            "messages": [
                {"role": "system", "content": "[当前对话模式]\n- 模式：应试模式\n[Exam LLM context]"},
                {"role": "assistant", "content": "退出前已经切回默认模式"},
            ],
            "display_messages": [
                {"role": "assistant", "content": "退出前已经切回默认模式"},
            ],
        },
        initial_rows=None,
    )

    assert dialog.current_conversation_mode() == "default"
    assert dialog.mode_combo.currentData() == "default"
    assert dialog.context_payload["conversation_mode"] == "default"
    assert "exam_id" not in dialog.context_payload
    assert "exam_mode" not in dialog.context_payload

    dialog.close()
    host.close()


def test_persist_current_session_saves_conversation_mode(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, selected_text="", context_payload={"filepath": "demo.pdf"})
    dialog._set_conversation_mode("exam", persist_default=False, rebuild_prompt=False)
    dialog.messages = [{"role": "assistant", "content": "进入应试问答"}]
    dialog._display_messages = [{"role": "assistant", "content": "进入应试问答"}]

    dialog._persist_current_session()

    assert service.current_session["conversation_mode"] == "exam"
    assert service.load_book_chat_session("demo.pdf")["conversation_mode"] == "exam"

    dialog.close()
    host.close()


def test_manual_question_does_not_extract_current_page_text_without_selection(qapp, monkeypatch):
    class _NoPageTextOverlay(_FakeOverlay):
        def __init__(self, host):
            super().__init__(host)
            self.include_flags = []

        def _extract_selection_context(self, max_chars: int = 900, *, include_current_page_text_when_unselected: bool = True):
            self.include_flags.append(bool(include_current_page_text_when_unselected))
            if include_current_page_text_when_unselected:
                raise AssertionError("current page text should not be extracted on the UI thread")
            return super()._extract_selection_context(
                max_chars=max_chars,
                include_current_page_text_when_unselected=include_current_page_text_when_unselected,
            )

    host = _FakeHost()
    overlay = _NoPageTextOverlay(host)
    host.text_selection_overlay = overlay
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, selected_text="", context_payload={"filepath": "demo.pdf"})

    monkeypatch.setattr(dialog, "_run_request", lambda: None)
    dialog.input_edit.setText("where am I")

    dialog._on_manual_question()

    assert overlay.include_flags
    assert all(flag is False for flag in overlay.include_flags)
    assert dialog.context_payload["candidates"] == []

    dialog.close()
    host.close()


def test_chat_layout_refresh_is_coalesced(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, selected_text="", context_payload={"filepath": "demo.pdf"})
    qapp.processEvents()
    refresh_calls = []
    monkeypatch.setattr(dialog, "_refresh_chat_bubble_widths", lambda: refresh_calls.append("refresh"))

    dialog._append_message("user", "first", persist=False, auto_scroll=False)
    dialog._append_message("assistant", "second", persist=False, auto_scroll=False)
    qapp.processEvents()

    assert refresh_calls == ["refresh"]

    dialog.close()
    host.close()


def test_appending_assistant_message_scrolls_to_bottom(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, selected_text="", context_payload={"filepath": "demo.pdf"})
    qapp.processEvents()
    scroll_calls = []

    monkeypatch.setattr(dialog, "_refresh_chat_bubble_widths", lambda: None)
    monkeypatch.setattr(
        dialog,
        "_scroll_message_to_visible",
        lambda row_widget, align_top=False: scroll_calls.append((row_widget, align_top)),
    )

    dialog._append_message("assistant", "second", persist=False, auto_scroll=True)
    qapp.processEvents()

    assert len(scroll_calls) == 1
    assert scroll_calls[0][1] is False

    dialog.close()
    host.close()


def test_user_chat_scroll_disables_runtime_auto_scroll(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, selected_text="", context_payload={"filepath": "demo.pdf"})
    qapp.processEvents()
    scroll_calls = []

    monkeypatch.setattr(dialog, "_refresh_chat_bubble_widths", lambda: None)
    monkeypatch.setattr(
        dialog,
        "_scroll_message_to_visible",
        lambda row_widget, align_top=False: scroll_calls.append((row_widget, align_top)),
    )

    dialog._set_loading(True)
    dialog._mark_chat_user_scroll_interaction()
    dialog._append_message("assistant", "runtime update", persist=False, auto_scroll=True)
    qapp.processEvents()

    assert dialog._runtime_auto_scroll_enabled is False
    assert scroll_calls == []

    dialog._set_loading(False)
    dialog._append_message("system", "runtime finished", persist=False, auto_scroll=True)
    qapp.processEvents()

    assert scroll_calls == []

    dialog.close()
    host.close()


def test_programmatic_chat_scroll_keeps_runtime_auto_scroll(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, selected_text="", context_payload={"filepath": "demo.pdf"})

    dialog._set_loading(True)
    dialog._programmatic_chat_scroll_depth = 1
    dialog._mark_chat_user_scroll_interaction()
    dialog._programmatic_chat_scroll_depth = 0

    assert dialog._runtime_auto_scroll_enabled is True

    dialog.close()
    host.close()


def test_apply_text_wrap_width_skips_unchanged_markdown(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, selected_text="", context_payload={"filepath": "demo.pdf"})
    bubble = dialog._create_text_message_bubble("assistant", "hello **world**", dialog.chat_container)

    dialog._apply_text_wrap_width(bubble, 160)
    markdown_calls = []
    monkeypatch.setattr(dialog, "_set_markdown_bubble_content", lambda *_args, **_kwargs: markdown_calls.append("markdown"))
    dialog._apply_text_wrap_width(bubble, 160)

    assert markdown_calls == []

    bubble.deleteLater()
    dialog.close()
    host.close()


def test_assistant_latex_message_uses_latex_card(qapp):
    if not _can_render_latex_markdown():
        pytest.skip("QtWebEngine or local KaTeX assets are unavailable")
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, selected_text="", context_payload={"filepath": "demo.pdf"})

    dialog._append_message("assistant", "Formula $$E=mc^2$$", persist=False, auto_scroll=False)
    qapp.processEvents()

    assert dialog.chat_container.findChildren(LatexMarkdownCard)
    assert not [
        item
        for item in dialog.chat_container.findChildren(QTextBrowser)
        if item.property("chat_role") == "assistant"
    ]

    dialog.close()
    host.close()


def test_plain_assistant_message_still_uses_text_browser(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, selected_text="", context_payload={"filepath": "demo.pdf"})

    dialog._append_message("assistant", "plain **markdown** response", persist=False, auto_scroll=False)
    qapp.processEvents()

    assert not dialog.chat_container.findChildren(LatexMarkdownCard)
    assert [
        item
        for item in dialog.chat_container.findChildren(QTextBrowser)
        if item.property("chat_role") == "assistant"
    ]

    dialog.close()
    host.close()


def test_user_message_with_dollar_markers_stays_plain_text(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, selected_text="", context_payload={"filepath": "demo.pdf"})

    dialog._append_message("user", "Please keep $inline$ as my typed text.", persist=False, auto_scroll=False)
    qapp.processEvents()

    assert not dialog.chat_container.findChildren(LatexMarkdownCard)
    user_bubbles = [
        item
        for item in dialog.chat_container.findChildren(AutoGrowChatInput)
        if item.property("chat_role") == "user"
    ]
    assert user_bubbles
    assert "$inline$" in user_bubbles[0].toPlainText()

    dialog.close()
    host.close()


def test_latex_card_width_refresh_tracks_dialog_width(qapp):
    if not _can_render_latex_markdown():
        pytest.skip("QtWebEngine or local KaTeX assets are unavailable")
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.resize(620, 640)
    dialog.show()
    qapp.processEvents()

    dialog._append_message("assistant", "Formula $$E=mc^2$$", persist=False, auto_scroll=False)
    qapp.processEvents()
    dialog._refresh_chat_bubble_widths()
    qapp.processEvents()
    card = dialog.chat_container.findChildren(LatexMarkdownCard)[0]
    first_width = card.maximumWidth()

    dialog.resize(980, 720)
    qapp.processEvents()
    dialog._refresh_chat_bubble_widths()
    qapp.processEvents()

    assert card.maximumWidth() > first_width

    dialog.close()
    host.close()


def test_review_mode_does_not_block_send_on_anki_snapshot(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, selected_text="", context_payload={"filepath": "demo.pdf"})
    dialog._set_conversation_mode("exam", persist_default=False, rebuild_prompt=False)
    dialog._review_anki_snapshot = {}
    run_calls = []
    callbacks = []
    monkeypatch.setattr(dialog, "_run_request", lambda: (run_calls.append("run"), dialog._set_loading(True)))

    def _fake_start_snapshot_worker(*, callback=None, force_refresh=False):
        callbacks.append(callback)
        return True

    monkeypatch.setattr(dialog, "_start_review_anki_snapshot_worker", _fake_start_snapshot_worker)
    dialog.input_edit.setText("review this")

    dialog._on_manual_question()

    assert dialog._is_loading is True
    assert run_calls == ["run"]
    assert callbacks == []

    dialog.close()
    host.close()


def test_mode_switch_refreshes_system_prompt_with_latest_page_context(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        selected_text="旧选中文本",
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )

    monkeypatch.setattr(dialog, "_append_message", lambda *_args, **_kwargs: None)

    dialog.messages = [
        {"role": "system", "content": "system-page=1"},
        {"role": "assistant", "content": "上一轮回答"},
    ]
    host.page = 9

    dialog._set_conversation_mode("socratic", persist_default=False, rebuild_prompt=True)

    assert _pump_until(qapp, lambda: "system-page=9" in dialog.messages[0]["content"])
    assert dialog.context_payload["current_page"] == 9
    assert "system-page=9" in dialog.messages[0]["content"]
    assert service.prompt_contexts[-1]["current_page"] == 9
    assert service.prompt_contexts[-1]["conversation_mode"] == "socratic"
    assert dialog.current_conversation_mode() == "socratic"

    dialog.close()
    host.close()


def test_review_entry_summary_reflects_question_candidates(qapp):
    host = _FakeHost()
    service = _FakeService()
    service.review_candidates = [
        {
            "id": "review-1",
            "question": "不看原文，你现在能解释压缩映射的作用吗？",
            "type": "review_prompt",
            "mode": "exam",
            "confidence": 0.82,
            "selected_text": "压缩映射",
            "page": 6,
        }
    ]
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )

    assert dialog.btn_open_review_entry.isEnabled() is True
    assert "当前书可应试回忆 1 条队列项" in dialog.lbl_review_entry_summary.text()
    assert "压缩映射" in dialog.lbl_review_entry_summary.text()

    dialog.close()
    host.close()


def test_review_results_csv_path_loads_from_repository_settings(qapp):
    host = _FakeHost()
    service = _FakeService()
    repository = _FakeRepository()
    repository._settings.review_results_csv_path = "D:/reviews/results.csv"
    service.repository = repository
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )

    assert dialog.get_selected_review_results_csv_path() == "D:/reviews/results.csv"
    assert "D:/reviews/results.csv" in dialog.lbl_review_results_csv_path.text()

    dialog.close()
    host.close()


def test_switching_to_exam_mode_cancel_keeps_previous_mode(qapp, monkeypatch):
    host = _FakeHost()
    bridge = _FakeExamBridge(active=False)
    _attach_exam_app(host, bridge)
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, context_payload={"filepath": "demo.pdf"})

    monkeypatch.setattr(ExamActivationDialog, "exec", lambda self: int(QDialog.DialogCode.Rejected))

    dialog.mode_combo.setCurrentIndex(dialog.mode_combo.findData("exam"))
    qapp.processEvents()

    assert dialog.current_conversation_mode() == "default"
    assert dialog.mode_combo.currentData() == "default"
    assert bridge.calls == []

    dialog.close()
    host.close()


def test_switching_to_exam_mode_creates_main_profile_and_selects_exam_tab(qapp, monkeypatch):
    host = _FakeHost()
    bridge = _FakeExamBridge(active=False, has_profile=False)
    _attach_exam_app(host, bridge)
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, context_payload={"filepath": "demo.pdf"})

    monkeypatch.setattr(ExamActivationDialog, "exec", lambda self: int(QDialog.DialogCode.Accepted))
    monkeypatch.setattr(ExamActivationDialog, "selected_identity", lambda self: "main")

    dialog.mode_combo.setCurrentIndex(dialog.mode_combo.findData("exam"))
    qapp.processEvents()

    assert dialog.current_conversation_mode() == "exam"
    assert bridge.calls == [("create", "demo.pdf")]
    assert dialog.workspace_tabs.currentWidget() is dialog.review_tab

    dialog.close()
    host.close()


def test_switching_to_exam_mode_binds_workbook(qapp, monkeypatch):
    host = _FakeHost()
    bridge = _FakeExamBridge(active=False)
    _attach_exam_app(host, bridge)
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, context_payload={"filepath": "demo.pdf"})

    monkeypatch.setattr(ExamActivationDialog, "exec", lambda self: int(QDialog.DialogCode.Accepted))
    monkeypatch.setattr(ExamActivationDialog, "selected_identity", lambda self: "workbook")

    dialog.mode_combo.setCurrentIndex(dialog.mode_combo.findData("exam"))
    qapp.processEvents()

    assert dialog.current_conversation_mode() == "exam"
    assert bridge.calls == [("bind", "demo.pdf")]

    dialog.close()
    host.close()


def test_switching_to_exam_mode_skips_activation_when_book_already_active(qapp, monkeypatch):
    host = _FakeHost()
    bridge = _FakeExamBridge(active=True)
    _attach_exam_app(host, bridge)
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, context_payload={"filepath": "demo.pdf"})

    def _unexpected_exec(self):
        raise AssertionError("activation dialog should not open for an active exam book")

    monkeypatch.setattr(ExamActivationDialog, "exec", _unexpected_exec)

    dialog.mode_combo.setCurrentIndex(dialog.mode_combo.findData("exam"))
    qapp.processEvents()

    assert dialog.current_conversation_mode() == "exam"
    assert bridge.calls == []

    dialog.close()
    host.close()


def test_switching_to_exam_mode_appends_exam_status_to_history(qapp, monkeypatch):
    host = _FakeHost()
    bridge = _FakeExamBridge(active=True)
    _attach_exam_app(host, bridge)
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, context_payload={"filepath": "demo.pdf"})

    def _unexpected_exec(self):
        raise AssertionError("activation dialog should not open for an active exam book")

    monkeypatch.setattr(ExamActivationDialog, "exec", _unexpected_exec)

    dialog.mode_combo.setCurrentIndex(dialog.mode_combo.findData("exam"))
    loading_text = "\u6b63\u5728\u83b7\u6089\u76ee\u524d\u7684\u638c\u63e1\u7a0b\u5ea6\u4e0e\u5e94\u8bd5\u8fdb\u5ea6"
    assert loading_text in dialog.lbl_exam_entry_status.text()
    qapp.processEvents()

    assert dialog.current_conversation_mode() == "exam"
    assert _pump_until(qapp, lambda: dialog.context_payload.get("active_exam_id") == "exam-1")
    assert loading_text not in dialog.lbl_exam_entry_status.text()
    assert dialog.context_payload["active_exam_id"] == "exam-1"
    assert dialog.context_payload["current_book_role"] == "main_textbook"
    assert dialog.context_payload["mastery_snapshot"]["summary"]["chapter_count"] == 1
    assert dialog.context_payload["exam_feedback_tools"][0]["tool_id"] == "internal_practice"
    assert dialog.context_payload["exam_profile"]["name"] == "期末考试"
    assert dialog.context_payload["exam_chapter_plans"][0]["planning_mode"] == "exam_blueprint"
    assert dialog.context_payload["exam_chapter_plan_migration"]["needs_upgrade"] is False
    assert dialog.context_payload["exam_workbook_status"]["indexed_question_count"] == 12
    assert dialog.context_payload["exam_mistake_summary"]["open_count"] == 1
    assert dialog.context_payload["exam_anki_status"]["connection_status"] == "not_checked"
    assert service.current_session["messages"][-1]["role"] == "assistant"
    assert "应试会话状态" in service.current_session["messages"][-1]["content"]
    assert service.current_session["display_messages"][-1]["role"] == "assistant"
    assert not any(loading_text in str(row.get("content", "") or "") for row in dialog._display_messages)
    assert not any(loading_text in str(row.get("content", "") or "") for row in service.current_session["display_messages"])
    assert not any(loading_text in bubble.toPlainText() for bubble in dialog.chat_container.findChildren(QTextBrowser))

    dialog.close()
    host.close()


def test_exam_workspace_tab_hides_profile_creation_buttons(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, context_payload={"filepath": "demo.pdf"})

    assert dialog.exam_entry_label.isHidden() is False
    assert dialog.btn_open_exam_dashboard.isHidden() is False
    assert not hasattr(dialog, "btn_create_exam_profile")
    assert not hasattr(dialog, "btn_confirm_exam_profile")
    assert dialog.btn_edit_exam_profile.isHidden() is True
    assert dialog.exam_quick_action_label.isHidden() is True
    assert dialog.btn_start_exam_practice.isHidden() is True
    assert dialog.btn_open_exam_mistakes.isHidden() is True
    assert dialog.btn_export_exam_anki.isHidden() is True
    assert dialog.btn_check_exam_anki.isHidden() is False
    assert dialog.btn_bind_exam_workbook.isHidden() is False
    assert dialog.btn_open_review_entry.isHidden() is True
    assert dialog.btn_review_result_correct.isHidden() is True
    assert dialog.btn_select_review_results_csv.isHidden() is True
    assert dialog.btn_refresh_review_snapshot.isHidden() is True
    assert dialog.btn_create_anki_deck.isHidden() is True
    assert dialog.btn_import_reference_materials.isHidden() is True

    dialog.close()
    host.close()


def test_exam_workspace_check_anki_connection_appends_status(qapp, monkeypatch):
    host = _FakeHost()
    bridge = _FakeExamBridge(active=True)
    _attach_exam_app(host, bridge)
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, context_payload={"filepath": "demo.pdf"})
    monkeypatch.setattr(dialog, "_run_request", lambda: service.record_user_question(dialog._pending_request_user_text))

    dialog.btn_check_exam_anki.click()
    qapp.processEvents()

    assert service.questions
    assert "slicead:exam_intent" in service.questions[-1]
    assert dialog.context_payload["exam_intent"]["intent"] == "check_anki_connectivity"
    dialog.close()
    host.close()


def test_normal_question_after_exam_intent_clears_stale_intent(qapp, monkeypatch):
    host = _FakeHost()
    bridge = _FakeExamBridge(active=True)
    _attach_exam_app(host, bridge)
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, context_payload={"filepath": "demo.pdf"})
    run_contexts = []
    monkeypatch.setattr(
        dialog,
        "_run_request",
        lambda: (run_contexts.append(dict(dialog.context_payload)), service.record_user_question(dialog._pending_request_user_text)),
    )

    dialog.btn_check_exam_anki.click()
    qapp.processEvents()
    assert dialog.context_payload["exam_intent"]["intent"] == "check_anki_connectivity"

    dialog.input_edit.setText("继续讲当前知识点")
    dialog._on_manual_question()

    assert "exam_intent" not in dialog.context_payload
    assert "latest_exam_intent" not in dialog.context_payload
    assert "exam_intent" not in run_contexts[-1]
    assert "latest_exam_intent" not in run_contexts[-1]
    assert service.questions[-1] == "继续讲当前知识点"

    dialog.close()
    host.close()


def test_exam_workspace_quick_actions_show_for_active_exam(qapp, monkeypatch):
    host = _FakeHost()
    bridge = _FakeExamBridge(active=True)
    _attach_exam_app(host, bridge)
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, context_payload={"filepath": "demo.pdf"})
    monkeypatch.setattr(dialog, "_run_request", lambda: service.record_user_question(dialog._pending_request_user_text))

    assert dialog.exam_quick_action_label.isHidden() is False
    assert dialog.btn_start_exam_practice.isHidden() is False
    assert dialog.btn_open_exam_mistakes.isHidden() is False
    assert dialog.btn_export_exam_anki.isHidden() is False

    dialog.btn_start_exam_practice.click()
    dialog.btn_open_exam_mistakes.click()
    dialog.btn_export_exam_anki.click()
    qapp.processEvents()

    assert bridge.calls == []
    assert [item.splitlines()[0] for item in service.questions[-3:]] == [
        "开始章节练习",
        "打开错题复盘",
        "生成 Anki 练习牌组",
    ]
    assert dialog.context_payload["latest_exam_intent"]["intent"] == "write_anki_practice_deck"
    dialog.close()
    host.close()


def test_exam_workspace_buttons_reenable_after_loading_while_hidden(qapp):
    host = _FakeHost()
    bridge = _FakeExamBridge(active=True)
    _attach_exam_app(host, bridge)
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, context_payload={"filepath": "demo.pdf"})

    dialog._workspace_panel_expanded = False
    dialog._apply_workspace_panel_visibility()
    dialog._set_loading(True)
    assert dialog.btn_start_exam_practice.isEnabled() is False
    assert dialog.btn_check_exam_anki.isEnabled() is False

    dialog._set_loading(False)

    assert dialog.btn_start_exam_practice.isEnabled() is True
    assert dialog.btn_open_exam_mistakes.isEnabled() is True
    assert dialog.btn_export_exam_anki.isEnabled() is True
    assert dialog.btn_check_exam_anki.isEnabled() is True

    dialog.close()
    host.close()


def test_loaded_exam_session_selects_exam_workspace_and_keeps_buttons_enabled(qapp):
    host = _FakeHost()
    bridge = _FakeExamBridge(active=True)
    _attach_exam_app(host, bridge)
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, selected_text="", context_payload={"filepath": "demo.pdf"})

    dialog._apply_loaded_session_payload(
        {
            "conversation_mode": "exam",
            "messages": [
                {"role": "system", "content": "system prompt"},
                {"role": "user", "content": "\u5f00\u59cb\u5e94\u8bd5\u7ec3\u4e60"},
                {"role": "assistant", "content": "\u8fdb\u5165\u5e94\u8bd5\u95ee\u7b54"},
            ],
            "display_messages": [
                {"role": "user", "content": "\u5f00\u59cb\u5e94\u8bd5\u7ec3\u4e60"},
                {"role": "assistant", "content": "\u8fdb\u5165\u5e94\u8bd5\u95ee\u7b54"},
            ],
        },
        initial_rows=None,
    )

    assert dialog.current_conversation_mode() == "exam"
    assert dialog.workspace_tabs.currentWidget() is dialog.review_tab
    assert dialog.btn_start_exam_practice.isEnabled() is True
    assert dialog.btn_open_exam_mistakes.isEnabled() is True
    assert dialog.btn_export_exam_anki.isEnabled() is True
    assert dialog.btn_check_exam_anki.isEnabled() is True

    dialog.close()
    host.close()


def test_exam_workspace_shows_edit_button_after_main_profile_exists(qapp):
    host = _FakeHost()
    bridge = _FakeExamBridge(active=False, has_profile=True)
    _attach_exam_app(host, bridge)
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, context_payload={"filepath": "demo.pdf"})

    assert dialog.btn_edit_exam_profile.isHidden() is False

    dialog.btn_edit_exam_profile.click()
    qapp.processEvents()

    assert bridge.calls == [("edit", "demo.pdf")]

    dialog.close()
    host.close()


def test_exam_workspace_reset_button_clears_exam_context(qapp):
    host = _FakeHost()
    bridge = _FakeExamBridge(active=True)
    _attach_exam_app(host, bridge)
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "conversation_mode": "exam",
            "active_exam_id": "exam-1",
            "exam_profile": {"exam_id": "exam-1", "status": "active"},
            "exam_mode": {"exam_id": "exam-1"},
        },
    )

    assert dialog.btn_reset_exam_profile.isHidden() is False
    exam_status_message = "Exam session status\n\n<!-- slicead:exam_session_overview exam_id=exam-1 -->"
    dialog._apply_loaded_session_payload(
        {
            "conversation_mode": "exam",
            "messages": [
                {"role": "system", "content": "exam system prompt"},
                {"role": "user", "content": "ordinary question"},
                {"role": "assistant", "content": "ordinary answer"},
                {"role": "assistant", "content": exam_status_message},
            ],
            "display_messages": [
                {"role": "user", "content": "ordinary question"},
                {"role": "assistant", "content": "ordinary answer"},
                {"role": "assistant", "content": exam_status_message},
            ],
        },
        initial_rows=None,
    )
    dialog._active_review_queue = [{"id": "q1", "question": "exam question"}]
    dialog._active_review_queue_book = "demo.pdf"
    dialog._update_review_queue_controls()

    assert dialog.workspace_tabs.currentWidget() is dialog.review_tab
    assert any("slicead:exam_session_overview" in row["content"] for row in dialog._display_messages)

    dialog.btn_reset_exam_profile.click()
    qapp.processEvents()

    assert bridge.calls == [("reset", "demo.pdf")]
    assert dialog.btn_reset_exam_profile.isHidden() is True
    assert dialog.btn_edit_exam_profile.isHidden() is True
    assert "active_exam_id" not in dialog.context_payload
    assert "exam_profile" not in dialog.context_payload
    assert "exam_mode" not in dialog.context_payload
    assert dialog.current_conversation_mode() == "default"
    assert dialog.workspace_tabs.currentWidget() is dialog.session_tab
    assert dialog._active_review_queue == []
    assert dialog._active_review_queue_book == ""
    assert not any("slicead:exam_session_overview" in row["content"] for row in dialog.messages)
    assert not any("slicead:exam_session_overview" in row["content"] for row in dialog._display_messages)
    assert any(row["content"] == "ordinary answer" for row in dialog._display_messages)

    dialog.close()
    host.close()


def test_exam_dashboard_hides_activation_buttons(qapp):
    bridge = _FakeExamBridge(active=False)

    class _DashboardService:
        repository = SimpleNamespace(list_exam_profiles=lambda _profile_id: [])

        def list_exam_profiles_for_book(self, _book_id):
            return []

    class _DashboardView(QWidget):
        def _exam_mode_service(self):
            return _DashboardService()

        def _book_id_for_path(self, filepath):
            return bridge._book_id_for_path(filepath)

        def _book_title_for_path(self, filepath):
            _ = filepath
            return "Demo Book"

        def _profile_id(self):
            return "__guest__"

    view = _DashboardView()
    dialog = ExamModeDashboardDialog(view, "demo.pdf", view)

    assert dialog.create_button.isHidden() is True
    assert dialog.confirm_button.isHidden() is True
    assert dialog.bind_button.isHidden() is True
    assert dialog.archive_button.isHidden() is False
    assert "对话区" in dialog.summary_label.text()

    dialog.close()
    view.close()


def test_related_books_summary_reflects_repository_links(qapp):
    host = _FakeHost()
    service = _FakeService()
    repository = _FakeRepository()
    repository._books = {
        "demo.pdf": SimpleNamespace(book_id="book-current", custom_title="当前书", related_book_ids=["book-a", "book-b"]),
        "a.pdf": SimpleNamespace(book_id="book-a", custom_title="关联书 A", related_book_ids=[]),
        "b.pdf": SimpleNamespace(book_id="book-b", custom_title="关联书 B", related_book_ids=[]),
    }
    service.repository = repository
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )

    assert "已关联 2 本书" in dialog.lbl_related_books_summary.text()
    assert "关联书 A" in dialog.lbl_related_books_summary.text()
    assert dialog.btn_manage_related_books.isEnabled() is True

    dialog.close()
    host.close()


def test_start_review_question_switches_to_review_and_queues_candidate(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )

    monkeypatch.setattr(dialog, "_append_message", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(dialog, "_run_request", lambda: None)

    dialog._start_review_question(
        {
            "id": "review-1",
            "question": "不看原文，你现在能解释压缩映射的作用吗？",
            "type": "review_prompt",
            "mode": "exam",
            "confidence": 0.82,
            "selected_text": "压缩映射",
        }
    )

    assert dialog.current_conversation_mode() == "exam"
    assert dialog.selected_text == "压缩映射"
    assert dialog.messages[-1] == {"role": "assistant", "content": "不看原文，你现在能解释压缩映射的作用吗？"}
    assert "selected=压缩映射" in dialog.messages[0]["content"]
    assert service.prompt_contexts[-1]["conversation_mode"] == "exam"
    assert service.questions == []
    assert dialog.chat_state.review_queue[0]["question"] == "不看原文，你现在能解释压缩映射的作用吗？"
    assert dialog.chat_state.review_queue_index == 0
    assert service.saved_review_states[-1]["review_state"]["active_item_id"] == "review-1"

    dialog.close()
    host.close()


def test_start_review_queue_and_advance_to_next_question(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )

    monkeypatch.setattr(dialog, "_append_message", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(dialog, "_run_request", lambda: None)

    dialog._start_review_queue(
        [
            {
                "id": "review-1",
                "question": "先说压缩映射的定义。",
                "type": "review_prompt",
                "selected_text": "压缩映射",
                "page": 6,
            },
            {
                "id": "review-2",
                "question": "再说它为什么能保证收敛。",
                "type": "validation",
                "selected_text": "收敛性",
                "page": 7,
            },
        ]
    )

    assert dialog.current_conversation_mode() == "exam"
    assert dialog.messages[-1] == {"role": "assistant", "content": "先说压缩映射的定义。"}
    assert "1/2" in dialog.lbl_review_queue_status.text()
    assert dialog.btn_next_review_question.isEnabled() is True
    assert dialog.chat_state.review_queue_index == 0

    dialog._on_next_review_question_clicked()

    assert dialog.messages[-1] == {"role": "assistant", "content": "再说它为什么能保证收敛。"}
    assert service.questions == []
    assert "2/2" in dialog.lbl_review_queue_status.text()
    assert dialog.chat_state.review_queue_index == 1
    assert dialog.btn_next_review_question.isEnabled() is False

    dialog.close()
    host.close()


def test_review_mode_does_not_auto_load_anki_snapshot(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )

    monkeypatch.setattr(dialog, "_append_message", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(dialog, "_run_request", lambda: None)

    dialog._start_review_queue(
        [
            {
                "id": "review-1",
                "question": "先说压缩映射的定义。",
                "type": "review_prompt",
                "selected_text": "压缩映射",
                "page": 6,
            },
            {
                "id": "review-2",
                "question": "再说它为什么能保证收敛。",
                "type": "validation",
                "selected_text": "收敛性",
                "page": 7,
            },
        ]
    )

    assert len(service.review_snapshot_calls) == 0
    assert dialog.chat_state.review_anki_snapshot == {}
    assert "review_anki_snapshot" not in service.prompt_contexts[-1]

    dialog._on_next_review_question_clicked()

    assert len(service.review_snapshot_calls) == 0

    dialog.close()
    host.close()


def test_review_mode_new_session_still_keeps_anki_snapshot_manual(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )

    monkeypatch.setattr(dialog, "_append_message", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(dialog, "_run_request", lambda: None)

    candidate = {
        "id": "review-1",
        "question": "先说压缩映射的定义。",
        "type": "review_prompt",
        "selected_text": "压缩映射",
        "page": 6,
    }
    dialog._start_review_question(candidate)
    assert len(service.review_snapshot_calls) == 0

    dialog._on_new_round_clicked()
    dialog._start_review_question(candidate)

    assert len(service.review_snapshot_calls) == 0

    dialog.close()
    host.close()


def test_review_mode_manual_refresh_reloads_anki_snapshot(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )

    monkeypatch.setattr(dialog, "_append_message", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(dialog, "_run_request", lambda: None)
    refresh_calls = []

    def _fake_start_snapshot_worker(*, callback=None, force_refresh=False):
        refresh_calls.append(bool(force_refresh))
        dialog._review_anki_snapshot = {
            "loaded_once": True,
            "ok": True,
            "source": "anki_connect",
            "summary": {"deck_count": 2, "reviewed_today": 5},
        }
        dialog._update_review_snapshot_status_label()
        if callable(callback):
            callback()
        return True

    monkeypatch.setattr(dialog, "_start_review_anki_snapshot_worker", _fake_start_snapshot_worker)

    dialog._start_review_question(
        {
            "id": "review-1",
            "question": "先说压缩映射的定义。",
            "type": "review_prompt",
            "selected_text": "压缩映射",
            "page": 6,
        }
    )
    assert len(service.review_snapshot_calls) == 0

    dialog._on_refresh_review_snapshot_clicked()

    assert refresh_calls == [True]
    assert "source=anki_connect" in dialog.lbl_review_snapshot_status.text()

    dialog.close()
    host.close()


def test_deck_edit_actions_call_service_methods(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )

    monkeypatch.setattr(dialog, "_append_message", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(dialog, "_run_request", lambda: None)

    responses = iter(
        [
            ("Deck-1", True),
            ("Deck-1", True),
            ("Deck-2", True),
            ("101, 202, x", True),
            ("Deck-2", True),
        ]
    )

    monkeypatch.setattr(QInputDialog, "getText", lambda *_args, **_kwargs: next(responses))

    dialog._start_review_question(
        {
            "id": "review-1",
            "question": "先说压缩映射的定义。",
            "type": "review_prompt",
            "selected_text": "压缩映射",
            "page": 6,
        }
    )

    dialog._on_create_anki_deck_clicked()
    dialog._on_rename_anki_deck_clicked()
    dialog._on_move_anki_cards_clicked()

    assert service.deck_edit_calls[0] == ("create", "Deck-1")
    assert service.deck_edit_calls[1] == ("rename", "Deck-1", "Deck-2")
    assert service.deck_edit_calls[2] == ("move", [101, 202], "Deck-2")
    assert "已移动 2 张卡片" in dialog.lbl_deck_edit_status.text()

    dialog.close()
    host.close()


def test_mark_review_result_sends_history_event_and_locks_current_item(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )

    monkeypatch.setattr(dialog, "_append_message", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(dialog, "_run_request", lambda: None)

    dialog._start_review_queue(
        [
            {
                "id": "review-1",
                "concept_id": "concept-1",
                "concept_text": "压缩映射",
                "question": "先说压缩映射的定义。",
                "type": "review_prompt",
                "selected_text": "压缩映射",
                "page": 6,
            }
        ]
    )

    dialog.btn_review_result_correct.click()

    assert service.saved_review_states[-1]["history_item"]["event"] == "correct"
    assert service.saved_review_states[-1]["history_item"]["concept_id"] == "concept-1"
    assert service.saved_review_states[-1]["history_item"]["concept_text"] == "压缩映射"
    assert dialog.chat_state.review_item_results["review-1"] == "correct"
    assert "已标记为答对" in dialog.lbl_review_result_status.text()
    assert dialog.btn_review_result_correct.isEnabled() is False
    assert dialog.btn_review_result_wrong.isEnabled() is False
    assert dialog.btn_review_result_stuck.isEnabled() is False

    dialog.close()
    host.close()


def test_review_picker_filters_by_type_and_can_jump_to_page(qapp):
    service = _FakeService()
    jumped_pages = []
    dialog = ReviewQuestionPickerDialog(
        None,
        service,
        "demo.pdf",
        candidates=[
            {
                "id": "review-1",
                "question": "先说压缩映射的定义。",
                "type": "review_prompt",
                "page": 6,
                "confidence": 0.8,
            },
            {
                "id": "review-2",
                "question": "解释什么是巴拿赫不动点。",
                "type": "term_recall",
                "page": 7,
                "confidence": 0.7,
            },
        ],
        jump_to_page_handler=jumped_pages.append,
    )

    type_index = dialog.type_filter_combo.findData("term_recall")
    dialog.type_filter_combo.setCurrentIndex(type_index)

    assert dialog.list_widget.count() == 1
    assert "巴拿赫" in dialog.list_widget.item(0).text()

    dialog.list_widget.setCurrentRow(0)
    assert dialog.btn_jump_page.isEnabled() is True

    dialog._on_jump_to_page_clicked()

    assert jumped_pages == [7]

    dialog.close()


def test_user_bubble_keeps_chat_bubble_style_visible(qapp):
    original_accent = ThemeEngine.get_runtime_accent_color()
    ThemeEngine.set_runtime_accent_color(qapp, "#7fa67a")
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)

    frame = dialog._create_user_message_bubble_frame("你好", dialog)
    bubble = frame.findChild(AutoGrowChatInput)
    assert bubble is not None

    frame_style = frame.styleSheet()
    style = bubble.styleSheet()
    accent_soft = ThemeEngine._rgba("#7fa67a", 0.14)
    accent_border = ThemeEngine._adjust_toward("#7fa67a", "#ffffff", 0.10)
    assert f"background-color: {accent_soft}" in frame_style
    assert f"border: 1px solid {accent_border}" in frame_style
    assert "border-radius: 16px" in frame_style
    assert "background-color: #2563eb" not in style
    assert f"background-color: {accent_soft}" not in style
    assert f"border: 1px solid {accent_border}" not in style
    assert "border: none" in style
    assert "QPlainTextEdit::viewport { background: transparent; background-color: transparent; border: none; }" in style
    assert bubble.frameShape() == bubble.Shape.NoFrame
    assert bubble.isReadOnly()
    assert bubble.autoFillBackground() is False
    assert not bubble.testAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
    assert bubble.palette().color(QPalette.ColorRole.Base).alpha() == 0
    assert bubble.viewport().autoFillBackground() is False
    assert bubble.viewport().testAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    assert not bubble.viewport().testAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
    assert bubble.viewport().testAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
    assert "background: transparent" in bubble.viewport().styleSheet()
    assert bubble.viewport().palette().color(QPalette.ColorRole.Base).alpha() == 0

    dialog_style = dialog.styleSheet()
    assert "background: #7fa67a" in dialog_style
    assert dialog.btn_send.property("llm_btn_role") == "send"

    frame.deleteLater()
    dialog.close()
    host.close()
    ThemeEngine.set_runtime_accent_color(qapp, original_accent)


def test_workspace_tabs_and_buttons_keep_visible_borders(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)

    style = dialog.styleSheet()

    assert "QTabBar::tab" in style
    assert "QTabWidget#llmWorkspaceTabs QTabBar::tab:hover { color: #e5e7eb; }" in style
    assert "QTabBar::tab:selected" in style
    assert "QFrame#llmWorkspaceTabsFrame" in style
    assert "QTabWidget#llmWorkspaceTabs::pane { border: none" in style
    assert "QPushButton[llm_btn_role='send']" in style
    assert "QPushButton[llm_message_tool='true']" in style
    assert "border-left: 3px solid" in style
    assert "QFrame#llmSeparatorLine" in style
    assert "border-top: 1px solid" in style
    assert "QWidget#llmWorkspacePane QPushButton" in dialog.workspace_panel.styleSheet()
    assert "border: 1px solid" in dialog.workspace_panel.styleSheet()
    assert "QTabWidget#llmWorkspaceTabs QTabBar::tab:hover { color: #e5e7eb; }" in dialog.workspace_panel.styleSheet()
    assert "QFrame#llmWorkspaceTabsFrame" in dialog.workspace_panel.styleSheet()
    assert dialog.workspace_tabs.tabBar().expanding()
    assert dialog.workspace_tabs.tabBar().sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Expanding
    assert "background: transparent" in dialog.chat_scroll.styleSheet()

    dialog.close()
    host.close()


def test_path_fields_are_readonly_expandable_single_line_rows(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.lbl_review_results_csv_path.setText("应试结果 CSV: D:/very/long/path/results.csv\n第二行详情")

    line_edit = dialog.lbl_review_results_csv_path.findChild(QLineEdit, "llmExpandableTextLine")
    expand_button = dialog.lbl_review_results_csv_path.findChild(QPushButton, "llmExpandableTextButton")
    captured_texts: list[str] = []

    def fake_exec(self):
        viewer = self.findChild(QPlainTextEdit)
        if viewer is not None:
            captured_texts.append(viewer.toPlainText())
        return int(QDialog.DialogCode.Accepted)

    monkeypatch.setattr(QDialog, "exec", fake_exec)

    assert line_edit is not None
    assert line_edit.isReadOnly()
    assert "\n" not in line_edit.text()
    assert expand_button is not None

    expand_button.click()
    qapp.processEvents()

    assert captured_texts == ["应试结果 CSV: D:/very/long/path/results.csv\n第二行详情"]

    dialog.close()
    host.close()


def test_description_copy_is_hidden_in_tooltips(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)

    assert dialog.library_summary_label.isHidden()
    assert dialog.review_summary_label.isHidden()
    assert dialog.lbl_session_history_summary.isHidden()
    assert "单书规则" in dialog.library_tools_label.toolTip()
    assert "外部数据" in dialog.review_import_label.toolTip()
    assert "归档" in dialog.session_history_label.toolTip()

    dialog.close()
    host.close()


def test_assistant_bubble_width_refresh_tracks_dialog_width(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.resize(900, 640)
    dialog.show()
    qapp.processEvents()

    dialog._append_message("assistant", "Wide Text " * 200, persist=False, auto_scroll=False)
    qapp.processEvents()
    dialog._refresh_chat_bubble_widths()
    qapp.processEvents()

    bubble = dialog.findChildren(QTextBrowser)[0]
    first_width = bubble.width()
    first_max_width = bubble.maximumWidth()

    dialog.resize(1260, 720)
    qapp.processEvents()
    # Force widget width to allow idealWidth to expand if widget layout hasn't updated
    bubble.setFixedWidth(16777215)
    dialog._refresh_chat_bubble_widths()
    qapp.processEvents()

    assert bubble.width() > first_width
    assert bubble.maximumWidth() > first_max_width

    dialog.close()
    host.close()


def test_user_bubble_width_can_shrink_to_text_without_minimum_floor(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.resize(900, 640)
    dialog.show()
    qapp.processEvents()

    dialog._append_message("user", "短句", persist=False, auto_scroll=False)
    qapp.processEvents()
    dialog._refresh_chat_bubble_widths()
    qapp.processEvents()

    bubble = next(
        item
        for item in dialog.findChildren(AutoGrowChatInput)
        if item.property("chat_role") == "user"
    )

    assert bubble.minimumWidth() > 0
    assert bubble.minimumWidth() == bubble.maximumWidth()
    assert bubble.width() < 120

    dialog.close()
    host.close()


def test_assistant_bubble_has_no_horizontal_scroll_after_refresh(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.resize(320, 700)
    dialog.show()
    qapp.processEvents()

    dialog._append_message(
        "assistant",
        "这是一个用于验证窄侧栏换行的中文段落。" * 20,
        persist=False,
        auto_scroll=False,
    )
    qapp.processEvents()
    dialog._refresh_chat_bubble_widths()
    qapp.processEvents()

    bubble = next(
        item
        for item in dialog.findChildren(QTextBrowser)
        if item.property("chat_role") == "assistant"
    )
    assert bubble.horizontalScrollBar().maximum() == 0

    dialog.close()
    host.close()


def test_dialog_window_flags_use_frameless_tool_window(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)

    flags = dialog.windowFlags()
    assert bool(flags & Qt.WindowType.Tool)
    assert bool(flags & Qt.WindowType.FramelessWindowHint)
    assert not bool(flags & Qt.WindowType.WindowMinimizeButtonHint)
    assert not bool(flags & Qt.WindowType.WindowMaximizeButtonHint)
    assert not bool(flags & Qt.WindowType.WindowTitleHint)
    assert not bool(flags & Qt.WindowType.WindowCloseButtonHint)

    dialog.close()
    host.close()


def test_dialog_hides_when_clicking_outside(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.resize(420, 280)
    dialog.move(200, 160)
    dialog.show()
    qapp.processEvents()

    outside = QWidget()
    outside.resize(120, 80)
    outside.move(dialog.frameGeometry().right() + 40, dialog.frameGeometry().bottom() + 40)
    outside.show()
    qapp.processEvents()

    outside_global = outside.mapToGlobal(outside.rect().center())
    event = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(4, 4),
        QPointF(float(outside_global.x()), float(outside_global.y())),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    dialog.eventFilter(outside, event)
    qapp.processEvents()

    assert not dialog.isVisible()

    outside.close()
    dialog.close()
    host.close()


def test_dialog_can_drag_move_by_title_label(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.resize(420, 280)
    dialog.move(200, 160)
    dialog.show()
    qapp.processEvents()

    start_global = dialog.title_label.mapToGlobal(dialog.title_label.rect().center())

    press_event = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(4, 4),
        QPointF(float(start_global.x()), float(start_global.y())),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    dialog.eventFilter(dialog.title_label, press_event)

    moved_global = QPointF(float(start_global.x() + 60), float(start_global.y() + 40))
    move_event = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(64, 44),
        moved_global,
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    dialog.eventFilter(dialog.title_label, move_event)

    release_event = QMouseEvent(
        QEvent.Type.MouseButtonRelease,
        QPointF(64, 44),
        moved_global,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    dialog.eventFilter(dialog.title_label, release_event)
    qapp.processEvents()

    assert dialog.pos().x() == 260
    assert dialog.pos().y() == 200

    dialog.close()
    host.close()


def test_end_session_archives_current_conversation_into_history_list(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )
    dialog.messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "什么是压缩映射"},
        {"role": "assistant", "content": "压缩映射是一类收缩映射。"},
    ]
    dialog._display_messages = [
        {"role": "user", "content": "什么是压缩映射"},
        {"role": "assistant", "content": "压缩映射是一类收缩映射。"},
    ]

    dialog._on_end_session_clicked()

    assert dialog.messages == []
    assert dialog._display_messages == []
    assert dialog.session_history_list.count() == 1
    assert service.session_history[0]["title"] == "压缩映射"
    assert service.session_history[0]["conversation_mode"] == "default"
    assert "默认模式" in dialog.session_history_list.item(0).text()

    dialog.close()
    host.close()


def test_session_history_refresh_skips_unchanged_list_rebuild(qapp):
    host = _FakeHost()
    service = _FakeService()
    service.session_history = [
        {
            "session_id": f"session-{index}",
            "title": f"历史会话 {index}",
            "updated_at": float(index + 1),
            "conversation_mode": "default",
            "display_messages": [{"role": "user", "content": "问题"} for _ in range(8)],
        }
        for index in range(30)
    ]
    dialog = LlmExplainDialog(host, service, context_payload={"filepath": "demo.pdf"})

    dialog._refresh_session_history_state()
    assert dialog.session_history_list.count() == 30

    def _fail_if_rebuilt(_item):
        raise AssertionError("unchanged history should not rebuild list items")

    dialog._format_session_history_item_text = _fail_if_rebuilt
    dialog._refresh_session_history_state()

    assert dialog.session_history_list.count() == 30

    dialog.close()
    host.close()


def test_assistant_message_has_copy_refresh_and_undo_tools(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.messages = [{"role": "user", "content": "继续解释"}]

    dialog._append_message("assistant", "这里是新的回答", persist=False, auto_scroll=False)

    labels = {
        button.text()
        for button in dialog.chat_container.findChildren(QPushButton)
        if bool(button.property("llm_message_tool"))
    }
    assert {"复制", "刷新", "撤回"}.issubset(labels)

    dialog.close()
    host.close()


def test_assistant_message_tools_include_sources_when_refs_present(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.messages = [{"role": "user", "content": "继续解释"}]

    dialog._append_message(
        "assistant",
        "这里是新的回答",
        persist=False,
        auto_scroll=False,
        source_references=[
            {
                "book_title": "示例书",
                "filepath": "demo.pdf",
                "page": 12,
                "summary": "这是关键句",
            }
        ],
    )

    source_button = next(
        button
        for button in dialog.chat_container.findChildren(QPushButton)
        if button.property("message_tool_action") == "sources"
    )
    assert source_button.text() == "来源"

    dialog.close()
    host.close()


def test_assistant_request_finish_appends_persistent_separator(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "解释一下"},
    ]

    dialog._on_request_finished(True, "回答完成", [], [], "")
    qapp.processEvents()

    assert [row["role"] for row in dialog._display_messages[-2:]] == ["assistant", "separator"]
    separator_rows = [
        row
        for row in dialog.chat_container.findChildren(QWidget)
        if row.property("chat_role") == "separator"
    ]
    assert separator_rows

    dialog.close()
    host.close()


def test_request_finish_formats_ankiconnect_connection_refused_at_ui_layer(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "导入全书所有单词到一个新建 Anki 牌组"},
    ]
    appended: list[tuple[str, str]] = []
    monkeypatch.setattr(dialog, "_append_message", lambda role, text, **_kwargs: appended.append((role, str(text))))
    monkeypatch.setattr(dialog, "_finish_active_trace_card", lambda *_args, **_kwargs: None)

    dialog._on_request_finished(
        False,
        "",
        [],
        [],
        "URLError: <urlopen error [WinError 10061] 由于目标计算机积极拒绝，无法连接。>",
    )
    qapp.processEvents()

    assert appended
    assert appended[-1][0] == "system"
    assert "AnkiConnect" in appended[-1][1]
    assert "启动 Anki" in appended[-1][1]
    assert "请求失败" not in appended[-1][1]

    dialog.close()
    host.close()


def test_request_finish_tags_auto_applied_actions_with_turn_id(qapp):
    host = _FakeHost()
    service = _FakeService()
    action_calls: list[dict] = []
    dialog = LlmExplainDialog(host, service, action_handler=lambda action: action_calls.append(dict(action)))
    dialog.messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "跳到第一页"},
    ]

    dialog._on_request_finished(True, "已跳转", [], [{"type": "jump_page", "page": 1}], "")
    qapp.processEvents()

    assistant = dialog.messages[-1]
    turn_id = str(assistant.get("llm_turn_id", "") or "")
    assert turn_id
    assert action_calls == [{"type": "jump_page", "page": 1, "llm_turn_id": turn_id}]
    assert dialog._display_messages[-2]["llm_turn_id"] == turn_id

    dialog.close()
    host.close()


def test_display_message_separator_restores_as_chat_divider(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)

    dialog._set_current_session_messages(
        [],
        [
            {"role": "assistant", "content": "历史回答"},
            {"role": "separator", "content": ""},
        ],
    )
    qapp.processEvents()

    separator_rows = [
        row
        for row in dialog.chat_container.findChildren(QWidget)
        if row.property("chat_role") == "separator"
    ]
    assert len(separator_rows) == 1
    assert dialog.chat_state.display_messages[-1]["role"] == "separator"

    dialog.close()
    host.close()


def test_sidebar_mode_hides_header_and_places_loading_hint_in_composer(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)

    dialog.set_presentation_mode("sidebar")

    assert dialog.header_container.isHidden()
    assert dialog.loading_hint.parentWidget() is dialog.composer_card

    dialog.close()
    host.close()


def test_message_tool_undo_removes_turn_and_restores_input(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog._set_current_session_messages(
        [
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "为什么要压缩映射"},
            {"role": "assistant", "content": "因为它能保证唯一不动点。"},
        ],
        [
            {"role": "user", "content": "为什么要压缩映射"},
            {"role": "assistant", "content": "因为它能保证唯一不动点。"},
        ],
    )
    monkeypatch.setattr(QMessageBox, "question", lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes)

    undo_button = next(
        button
        for button in dialog.chat_container.findChildren(QPushButton)
        if button.property("message_tool_action") == "undo"
    )

    undo_button.click()
    qapp.processEvents()

    assert dialog.input_edit.text() == "为什么要压缩映射"
    assert dialog._display_messages == []
    assert dialog.messages == [{"role": "system", "content": "system prompt"}]

    dialog.close()
    host.close()


def test_message_tool_undo_reverts_llm_turn_actions(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    action_calls: list[dict] = []
    dialog = LlmExplainDialog(host, service, action_handler=lambda action: action_calls.append(dict(action)) or (True, "ok"))
    dialog._set_current_session_messages(
        [
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "给当前页加高亮"},
            {
                "role": "assistant",
                "content": "已处理",
                "llm_turn_id": "turn-1",
                "llm_actions": [{"type": "add_highlight", "page": 1, "text": "RAG"}],
            },
        ],
        [
            {"role": "user", "content": "给当前页加高亮"},
            {
                "role": "assistant",
                "content": "已处理",
                "llm_turn_id": "turn-1",
                "llm_actions": [{"type": "add_highlight", "page": 1, "text": "RAG"}],
            },
        ],
    )
    monkeypatch.setattr(QMessageBox, "question", lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes)

    undo_button = next(
        button
        for button in dialog.chat_container.findChildren(QPushButton)
        if button.property("message_tool_action") == "undo"
    )

    undo_button.click()
    qapp.processEvents()

    assert action_calls == [{"type": "undo_ai_actions_for_turn", "llm_turn_id": "turn-1"}]
    assert dialog.input_edit.text() == "给当前页加高亮"
    assert dialog._display_messages == []
    assert dialog.messages == [{"role": "system", "content": "system prompt"}]

    dialog.close()
    host.close()


def test_message_tool_refresh_removes_turn_and_reasks_question(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog._set_current_session_messages(
        [
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "重新解释压缩映射"},
            {"role": "assistant", "content": "旧回答"},
        ],
        [
            {"role": "user", "content": "重新解释压缩映射"},
            {"role": "assistant", "content": "旧回答"},
        ],
    )
    monkeypatch.setattr(QMessageBox, "question", lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes)
    run_calls: list[str] = []
    monkeypatch.setattr(dialog, "_run_request", lambda: run_calls.append(dialog._latest_user_question()))

    refresh_button = next(
        button
        for button in dialog.chat_container.findChildren(QPushButton)
        if button.property("message_tool_action") == "refresh"
    )

    refresh_button.click()
    qapp.processEvents()

    assert run_calls == ["重新解释压缩映射"]
    assert dialog.input_edit.text() == ""
    assert dialog._display_messages == [{"role": "user", "content": "重新解释压缩映射"}]
    assert dialog.messages[-1] == {"role": "user", "content": "重新解释压缩映射"}

    dialog.close()
    host.close()


def test_send_button_switches_to_stop_while_loading(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)

    dialog._set_loading(True)
    assert dialog.btn_send.text() == "停止"
    assert dialog.btn_send.property("llm_btn_role") == "danger"

    dialog._set_loading(False)
    assert dialog.btn_send.text() == "发送"
    assert dialog.btn_send.property("llm_btn_role") == "send"

    dialog.close()
    host.close()


def test_continuation_required_hint_uses_loop_count_instead_of_hard_limit_copy(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)

    dialog._on_continuation_required(10)

    assert dialog.loading_hint.text() == "已完成 10 轮工具调用，是否继续思考"
    assert dialog._continue_prompt_row is not None
    prompt_buttons = [
        button
        for button in dialog.chat_container.findChildren(QPushButton)
        if button.text() in {"继续思考", "到此为止"}
    ]
    assert len(prompt_buttons) == 2

    dialog.close()
    host.close()


def test_continuation_required_hint_uses_specific_budget_reason(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)

    dialog._on_continuation_required(10, "max_total_ms_exceeded")

    assert dialog.loading_hint.text() == "已达到思考时间上限，是否继续思考"
    assert dialog._continue_prompt_row is not None
    assert dialog._format_continue_prompt_text(0, "max_tool_calls_exceeded") == "已达到工具调用上限，是否继续思考？"

    dialog.close()
    host.close()


def test_toc_preview_action_continues_inside_chat_instead_of_action_window(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    started = {"count": 0}
    monkeypatch.setattr(dialog, "_run_request", lambda: started.__setitem__("count", started["count"] + 1))

    dialog._update_actions(
        [
            {
                "type": "open_toc_editor_preview",
                "label": "预览目录修改",
                "filepath": "demo.pdf",
                "toc_candidates": [{"level": 1, "title": "第一章", "page": 3}],
            }
        ]
    )

    assert not dialog.actions_wrap.isVisible()
    assert dialog._toc_draft_continue_prompt_row is not None
    assert any(button.text() == "继续处理" for button in dialog.chat_container.findChildren(QPushButton))

    dialog._on_toc_draft_continue_prompt_decision(True)

    assert started["count"] == 1
    assert "toc_draft_rows" not in dialog._pending_runtime_context_payload
    assert dialog._pending_runtime_context_payload["toc_preview_candidates"] == [{"level": 1, "title": "第一章", "page": 3}]
    assert dialog.messages[-2]["role"] == "system"
    assert "目录草稿 JSON" in dialog.messages[-2]["content"]
    assert "edit_toc" in dialog.messages[-2]["content"]
    assert dialog.messages[-1] == {"role": "user", "content": "继续处理目录修改草稿"}

    dialog.close()
    host.close()


def test_user_bubble_short_chinese_text_stays_single_line(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.resize(900, 640)
    dialog.show()
    qapp.processEvents()

    dialog._append_message("user", "五个字文本", persist=False, auto_scroll=False)
    qapp.processEvents()
    dialog._refresh_chat_bubble_widths()
    qapp.processEvents()

    bubble = next(
        item
        for item in dialog.findChildren(AutoGrowChatInput)
        if item.property("chat_role") == "user"
    )

    assert bubble.height() <= bubble.fontMetrics().lineSpacing() * 2
    assert bubble.width() >= bubble.fontMetrics().horizontalAdvance("五个字文本")

    dialog.close()
    host.close()


def test_user_bubble_grows_to_five_lines_then_scrolls(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.resize(900, 640)
    dialog.show()
    qapp.processEvents()

    dialog._append_message(
        "user",
        "\n".join(f"第 {index} 行" for index in range(1, 9)),
        persist=False,
        auto_scroll=False,
    )
    qapp.processEvents()
    dialog._refresh_chat_bubble_widths()
    qapp.processEvents()

    bubble = next(
        item
        for item in dialog.findChildren(AutoGrowChatInput)
        if item.property("chat_role") == "user"
    )

    assert bubble.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded
    assert bubble.height() < bubble.fontMetrics().lineSpacing() * 8

    dialog.close()
    host.close()


def test_recoverable_network_error_offers_continue_task(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.messages = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "解释当前页"},
    ]
    dialog._worker = SimpleNamespace(
        messages=[
            {"role": "system", "content": "system"},
            {"role": "user", "content": "解释当前页"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "call-1", "type": "function", "function": {"name": "read_page", "arguments": "{}"}}],
            },
            {"role": "tool", "tool_call_id": "call-1", "content": "page text"},
        ],
        context_payload={"filepath": "demo.pdf", "current_page": 3},
        pending_user_text="解释当前页",
    )
    started = {"count": 0}
    monkeypatch.setattr(dialog, "_run_request", lambda: started.__setitem__("count", started["count"] + 1))

    dialog._on_request_finished(
        False,
        "",
        [],
        [],
        "Network request failed after 4 attempts; last error=Network error: remote closed connection",
    )

    assert dialog._recoverable_request_row is not None
    assert any(button.text() == "继续任务" for button in dialog.chat_container.findChildren(QPushButton))
    assert dialog._recoverable_request_context_payload["current_page"] == 3

    dialog._continue_recoverable_request()

    assert started["count"] == 1
    assert dialog.messages[-1]["role"] == "system"
    assert "上一轮模型请求因网络连接中断" in dialog.messages[-1]["content"]
    assert dialog._pending_request_user_text == "解释当前页"
    assert any(item.get("role") == "tool" and item.get("content") == "page text" for item in dialog.messages)

    dialog._worker = None
    dialog.close()
    host.close()


def test_trace_process_card_updates_and_collapses(qapp):
    host = _FakeHost()
    service = _FakeService()
    service.repository = _FakeRepository()
    dialog = LlmExplainDialog(host, service)

    dialog._start_process_trace_card()
    dialog._on_trace_event(
        {
            "request_id": "req-ui",
            "type": "tool_started",
            "title": "调用工具 read_page_text",
            "status": "running",
            "tool": "read_page_text",
            "result": {"source": "tool_result"},
            "arguments_preview": "{\"page\": 1}",
            "ts": 1700000000.0,
        }
    )

    cards = dialog.chat_container.findChildren(TraceProcessCard)
    assert cards
    card = cards[-1]
    assert card.is_collapsed() is False
    assert "read_page_text" in card.body.toPlainText()

    dialog._finish_active_trace_card("done", collapse=True, persist=False)

    assert card.is_collapsed() is True
    assert dialog._display_messages[-1]["role"] == "process"
    assert dialog._display_messages[-1]["collapsed"] is True
    assert dialog._display_messages[-1]["trace_events"][0]["tool"] == "read_page_text"

    dialog.close()
    host.close()


def test_tool_started_trace_updates_runtime_status_without_context(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.show()
    qapp.processEvents()
    before_messages = list(dialog.messages)
    before_display_messages = list(dialog._display_messages)

    dialog._set_loading(True)
    dialog._on_trace_event(
        {
            "request_id": "req-runtime-tool",
            "type": "tool_started",
            "title": "calling tool",
            "status": "running",
            "tool": "read_page_text",
            "ts": 1700000000.0,
        }
    )
    qapp.processEvents()

    assert dialog.loading_hint.isVisible() is True
    assert "\u6b63\u5728\u8c03\u7528\u5de5\u5177" in dialog.loading_hint.text()
    assert "\u9605\u8bfb\u9875\u9762\u6587\u672c" in dialog.loading_hint.text()
    assert dialog.messages == before_messages
    assert dialog._display_messages == before_display_messages
    state_text = json.dumps(dialog.chat_state.display_messages, ensure_ascii=False)
    assert "\u6b63\u5728\u8c03\u7528\u5de5\u5177" not in state_text
    assert "\u9605\u8bfb\u9875\u9762\u6587\u672c" not in state_text

    dialog._set_loading(False)
    dialog.close()
    host.close()


def test_final_summary_trace_hides_runtime_tool_status(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.show()
    qapp.processEvents()

    dialog._set_loading(True)
    dialog._on_trace_event(
        {
            "request_id": "req-runtime-tool",
            "type": "tool_started",
            "title": "calling tool",
            "status": "running",
            "tool": "read_page_text",
            "ts": 1700000000.0,
        }
    )
    assert dialog.loading_hint.isVisible() is True

    dialog._on_trace_event(
        {
            "request_id": "req-runtime-tool",
            "type": "state_changed",
            "title": "\u6574\u7406\u6700\u7ec8\u7ed3\u8bba",
            "status": "summarizing",
            "ts": 1700000001.0,
        }
    )
    qapp.processEvents()

    assert dialog.loading_hint.isVisible() is False
    assert "\u9605\u8bfb\u9875\u9762\u6587\u672c" not in dialog.loading_hint.text()

    dialog._set_loading(False)
    dialog.close()
    host.close()


def test_tool_started_trace_uses_raw_name_for_unknown_tool(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.show()
    qapp.processEvents()

    dialog._set_loading(True)
    dialog._on_trace_event(
        {
            "request_id": "req-runtime-tool",
            "type": "tool_started",
            "title": "calling tool",
            "status": "running",
            "tool": "custom_tool_x",
            "ts": 1700000000.0,
        }
    )
    qapp.processEvents()

    assert dialog.loading_hint.isVisible() is True
    assert "custom_tool_x" in dialog.loading_hint.text()

    dialog._set_loading(False)
    dialog.close()
    host.close()


def test_trace_process_card_shows_elapsed_runtime(qapp):
    card = TraceProcessCard()

    assert TraceProcessCard._format_elapsed_seconds(5) == "00:05"
    assert TraceProcessCard._format_elapsed_seconds(65) == "01:05"
    assert TraceProcessCard._format_elapsed_seconds(3665) == "01:01:05"

    card._started_at = 100.0
    card._finished_at = 165.0
    card._final_status = "done"
    card._refresh_header()

    assert "01:05" in card.status_label.text()
    assert "用时" in card.status_label.text()

    card.close()


def test_trace_process_card_stops_elapsed_timer_when_finished(qapp):
    card = TraceProcessCard()

    assert card._elapsed_timer.isActive()

    card.set_final_status("done")

    assert not card._elapsed_timer.isActive()
    assert "用时" in card.status_label.text()

    card.close()


def _trace_process_event(index: int) -> dict:
    return {
        "request_id": f"req-scroll-{index}",
        "type": "tool_finished",
        "title": f"tool event {index}",
        "status": "done",
        "tool": "read_page_text",
        "arguments_preview": "{\"page\": 1}",
        "result_preview": "result line " * 8,
        "duration_ms": index,
        "ts": 1700000000.0 + index,
    }


def test_trace_process_card_auto_scrolls_until_user_interacts(qapp):
    card = TraceProcessCard()
    card.body.setFixedHeight(96)
    card.resize(520, 180)
    card.show()

    for index in range(48):
        card.append_event(_trace_process_event(index))
    QTest.qWait(100)
    qapp.processEvents()
    qapp.processEvents()

    bar = card.body.verticalScrollBar()
    assert bar.maximum() > 0
    assert bar.value() == bar.maximum()

    card.close()


def test_trace_process_card_preserves_scroll_after_user_interaction(qapp):
    card = TraceProcessCard()
    card.body.setFixedHeight(96)
    card.resize(520, 180)
    card.show()

    for index in range(48):
        card.append_event(_trace_process_event(index))
    QTest.qWait(100)
    qapp.processEvents()
    qapp.processEvents()

    bar = card.body.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(0)
    card._mark_body_user_interaction()

    card.append_event(_trace_process_event(99))
    QTest.qWait(100)
    qapp.processEvents()
    qapp.processEvents()

    assert card.allows_auto_follow() is False
    assert bar.value() == 0

    card.close()


def test_trace_process_card_preserves_scroll_during_rapid_runtime_updates(qapp):
    card = TraceProcessCard()
    card.body.setFixedHeight(96)
    card.resize(520, 180)
    card.show()

    for index in range(48):
        card.append_event(_trace_process_event(index))
    QTest.qWait(100)
    qapp.processEvents()
    qapp.processEvents()

    bar = card.body.verticalScrollBar()
    assert bar.maximum() > 0
    preserved_value = max(1, bar.maximum() // 2)
    bar.setValue(preserved_value)
    card._mark_body_user_interaction()

    card.append_event(_trace_process_event(99))
    card.append_event(_trace_process_event(100))
    QTest.qWait(100)
    qapp.processEvents()
    qapp.processEvents()

    assert card.allows_auto_follow() is False
    assert bar.value() == preserved_value

    card.close()


def test_trace_process_card_coalesces_rapid_body_refreshes(qapp, monkeypatch):
    card = TraceProcessCard()
    calls = {"count": 0}
    original_refresh = card._refresh

    def _counting_refresh():
        calls["count"] += 1
        original_refresh()

    monkeypatch.setattr(card, "_refresh", _counting_refresh)

    for index in range(8):
        card.append_event(_trace_process_event(index))

    assert calls["count"] <= 2

    QTest.qWait(100)
    qapp.processEvents()

    assert "tool event 7" in card.body.toPlainText()
    assert calls["count"] <= 3

    card.close()


def test_trace_process_user_interaction_cancels_pending_outer_scroll(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)

    dialog._start_process_trace_card()
    cards = dialog.chat_container.findChildren(TraceProcessCard)
    assert cards
    assert dialog._pending_scroll_target is not None

    cards[-1]._mark_body_user_interaction()

    assert dialog._pending_scroll_target is None

    dialog.close()
    host.close()


def test_trace_events_coalesce_outer_layout_refresh(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)

    dialog._start_process_trace_card()
    calls = {"count": 0}
    original_refresh = dialog._request_chat_layout_refresh

    def _counting_refresh(*args, **kwargs):
        calls["count"] += 1
        return original_refresh(*args, **kwargs)

    monkeypatch.setattr(dialog, "_request_chat_layout_refresh", _counting_refresh)

    for index in range(8):
        dialog._on_trace_event(_trace_process_event(index))

    assert calls["count"] == 0

    QTest.qWait(130)
    qapp.processEvents()

    assert calls["count"] == 1

    dialog.close()
    host.close()


def test_tool_context_compression_trace_stays_inside_process_card(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)

    dialog._on_trace_event(
        {
            "request_id": "req-compress",
            "type": "context_compressed",
            "title": "上下文已压缩",
            "status": "done",
            "detail": "工具 read_page_text 返回内容较长，已压缩后写入模型上下文。",
            "tool": "read_page_text",
            "ts": 1700000000.0,
        }
    )
    qapp.processEvents()

    system_hosts = [
        widget
        for widget in dialog.chat_container.findChildren(QWidget)
        if bool(widget.property("chat_content"))
        and str(widget.property("chat_role") or "") == "system"
    ]
    assert not any(
        "上下文已压缩" in bubble.toPlainText()
        for host_widget in system_hosts
        for bubble in host_widget.findChildren(QTextBrowser)
    )
    assert not any("上下文已压缩" in str(row.get("content", "") or "") for row in dialog._display_messages)

    cards = dialog.chat_container.findChildren(TraceProcessCard)
    assert cards
    cards[0].flush_pending_refresh()
    assert "read_page_text" in cards[0].body.toPlainText()

    dialog.close()
    host.close()


def test_session_context_compression_trace_adds_chat_notice(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)

    dialog._on_trace_event(
        {
            "request_id": "req-session-compress",
            "type": "context_compressed",
            "title": "上下文已压缩",
            "status": "done",
            "detail": "当前会话上下文已摘要后写入模型上下文。",
            "result": {"source": "session_context"},
            "ts": 1700000000.0,
        }
    )
    qapp.processEvents()

    system_hosts = [
        widget
        for widget in dialog.chat_container.findChildren(QWidget)
        if bool(widget.property("chat_content"))
        and str(widget.property("chat_role") or "") == "system"
    ]
    assert system_hosts
    assert any(
        "上下文已压缩" in bubble.toPlainText() or "涓婁笅鏂囧凡鍘嬬缉" in bubble.toPlainText()
        for host_widget in system_hosts
        for bubble in host_widget.findChildren(QTextBrowser)
    )
    assert not any("上下文已压缩" in str(row.get("content", "") or "") for row in dialog._display_messages)

    dialog.close()
    host.close()


def test_trace_process_card_restores_from_display_messages(qapp):
    host = _FakeHost()
    service = _FakeService()
    service.repository = _FakeRepository()
    dialog = LlmExplainDialog(host, service)

    dialog._set_current_session_messages(
        [],
        [
            {
                "role": "process",
                "content": "思考与工具调用",
                "collapsed": True,
                "trace_events": [
                    {
                        "request_id": "req-restore",
                        "type": "tool_finished",
                        "title": "工具 read_page_text 完成",
                        "status": "done",
                        "tool": "read_page_text",
                        "result_preview": "{\"ok\": true}",
                        "duration_ms": 12,
                        "ts": 1700000001.0,
                    }
                ],
            },
            {"role": "assistant", "content": "answer"},
        ],
    )

    cards = dialog.chat_container.findChildren(TraceProcessCard)
    assert len(cards) == 1
    assert cards[0].is_collapsed() is True
    assert not cards[0]._elapsed_timer.isActive()
    assert "read_page_text" in cards[0].body.toPlainText()
    assert dialog.chat_state.display_messages[0]["role"] == "process"
    assert dialog.chat_state.display_messages[0]["trace_events"][0]["duration_ms"] == 12

    dialog.close()
    host.close()


def test_set_context_without_filepath_preserves_current_session(qapp):
    host = _FakeHost()
    host.pdf_filepath = "demo.pdf"
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )
    dialog.set_context("压缩映射", {"filepath": "demo.pdf", "current_page": 1})
    dialog.messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "压缩映射是什么"},
        {"role": "assistant", "content": "这是当前会话回答"},
    ]
    dialog._display_messages = [
        {"role": "user", "content": "压缩映射是什么"},
        {"role": "assistant", "content": "这是当前会话回答"},
    ]
    dialog._persist_current_session()

    dialog.set_context("", {"candidates": []})

    assert dialog._session_filepath == "demo.pdf"
    assert dialog.messages[-1]["content"] == "这是当前会话回答"
    assert dialog._display_messages[-1]["content"] == "这是当前会话回答"
    assert service.current_session["display_messages"][-1]["content"] == "这是当前会话回答"

    dialog.close()
    host.close()


def test_sidebar_workspace_toggle_keeps_composer_accessible_and_can_close(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.set_presentation_mode("sidebar")
    dialog.resize(420, 640)
    dialog.show()
    qapp.processEvents()

    dialog._on_new_round_clicked()
    qapp.processEvents()

    composer_card = dialog.findChild(QWidget, "llmComposerCard")
    assert composer_card is not None

    dialog._on_toggle_workspace_panel_clicked()
    qapp.processEvents()

    assert dialog.workspace_panel.isVisible()
    assert dialog.composer_card.parentWidget() is dialog.conversation_panel
    assert dialog.composer_card.width() <= dialog.conversation_panel.width()
    assert dialog.workspace_header_widget.isHidden()
    assert not dialog.btn_collapse_workspace.isVisible()
    assert dialog.workspace_tabs.tabBar().expanding()
    for button in dialog.workspace_panel.findChildren(QPushButton):
        assert button.cursor().shape() == Qt.CursorShape.PointingHandCursor
    assert dialog.workspace_tabs.currentWidget() is dialog.session_tab

    dialog._on_collapse_workspace_panel_clicked()
    qapp.processEvents()

    assert not dialog.workspace_panel.isVisible()

    dialog.close()
    host.close()


def test_workspace_toggle_defers_settings_save(qapp):
    host = _FakeHost()
    service = _FakeService()
    style_settings = SimpleNamespace(ai_chat_settings_panel_open=False)
    saved_states: list[bool] = []

    service.repository = SimpleNamespace(
        get_style_settings=lambda: style_settings,
        save_style_settings=lambda settings: saved_states.append(bool(settings.ai_chat_settings_panel_open)),
        get_llm_settings=lambda: SimpleNamespace(
            byok_model="",
            model="gpt-4o-mini",
            differential_enabled=False,
            differential_function="",
            differential_model="",
            differential_models=[],
        ),
        get_book=lambda _filepath: None,
        get_books_map=lambda: {},
        get_book_agents=lambda: [],
    )
    dialog = LlmExplainDialog(host, service)

    dialog._on_new_round_clicked()
    dialog._on_toggle_workspace_panel_clicked()

    assert saved_states == []
    dialog._flush_settings_panel_open_state()
    assert saved_states == [True]

    dialog.close()
    host.close()


def test_sidebar_workspace_toggle_remains_enabled_while_llm_runs(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.set_presentation_mode("sidebar")
    dialog.resize(420, 640)
    dialog.show()
    qapp.processEvents()

    dialog._on_new_round_clicked()
    external_toggle = QPushButton()
    external_toggle.clicked.connect(dialog._on_toggle_workspace_panel_clicked)
    dialog.bind_external_workspace_toggle_button(external_toggle)
    dialog._set_loading(True)
    qapp.processEvents()

    assert external_toggle.isEnabled()

    external_toggle.click()
    qapp.processEvents()

    assert dialog.is_workspace_panel_expanded()

    external_toggle.click()
    qapp.processEvents()

    assert not dialog.is_workspace_panel_expanded()

    dialog._set_loading(False)
    external_toggle.close()
    dialog.close()
    host.close()


def test_dialog_workspace_collapse_button_remains_enabled_while_llm_runs(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.resize(720, 640)
    dialog.show()
    qapp.processEvents()

    dialog._on_new_round_clicked()
    dialog._on_toggle_workspace_panel_clicked()
    dialog._set_loading(True)
    qapp.processEvents()

    assert dialog.workspace_panel.isVisible()
    assert dialog.btn_collapse_workspace.isVisible()
    assert dialog.btn_collapse_workspace.isEnabled()

    dialog.btn_collapse_workspace.click()
    qapp.processEvents()

    assert not dialog.is_workspace_panel_expanded()
    assert not dialog.workspace_panel.isVisible()

    dialog._set_loading(False)
    dialog.close()
    host.close()


def test_embedded_sidebar_panel_keeps_input_visible_after_workspace_collapse(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    panel = dialog.detach_chat_panel()

    container = QWidget()
    layout = QVBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    panel.setParent(container)
    layout.addWidget(panel)
    panel.set_presentation_mode("sidebar")

    container.resize(420, 640)
    container.show()
    panel.show()
    qapp.processEvents()

    workspace_shell = QWidget()
    workspace_layout = QVBoxLayout(workspace_shell)
    workspace_layout.setContentsMargins(0, 0, 0, 0)
    panel.mount_workspace_panel(workspace_shell)
    workspace_shell.resize(320, 640)
    workspace_shell.show()
    qapp.processEvents()

    panel._on_new_round_clicked()
    qapp.processEvents()
    composer_width_before = panel.composer_card.width()

    panel._on_toggle_workspace_panel_clicked()
    qapp.processEvents()

    assert container.height() == 640
    assert panel.content_splitter.indexOf(panel.workspace_panel) == -1
    assert panel.workspace_panel.parentWidget() is workspace_shell
    assert panel.workspace_panel.isVisible()
    assert abs(panel.composer_card.width() - composer_width_before) <= 2

    panel._on_collapse_workspace_panel_clicked()
    qapp.processEvents()

    assert not panel.workspace_panel.isVisible()
    assert panel.input_edit.isVisible()
    assert panel.input_edit.height() > 0

    workspace_shell.close()
    container.close()
    dialog.close()
    host.close()


def test_sidebar_width_store_ignores_workspace_expanded_state(qapp):
    viewer = ViewerWindow.__new__(ViewerWindow)
    writes = []
    workspace_dock = QDockWidget()
    panel = SimpleNamespace(is_workspace_panel_expanded=lambda: True)
    viewer._explain_dialog = SimpleNamespace(chat_panel=panel)
    viewer._ai_chat_workspace_dock = workspace_dock
    viewer._ai_chat_width_store_suspended = False
    viewer._write_ai_chat_sidebar_width = writes.append

    viewer._store_ai_chat_sidebar_width(720)

    assert writes == []

    panel.is_workspace_panel_expanded = lambda: False
    viewer._store_ai_chat_sidebar_width(420)

    assert writes == []
    viewer._flush_ai_chat_sidebar_width_save()
    assert writes == [420]

    workspace_dock.close()


def test_sidebar_width_store_ignores_minor_dock_jitter(qapp):
    viewer = ViewerWindow.__new__(ViewerWindow)
    writes = []
    dock = LlmChatDockWidget()
    dock.set_stable_width(420)
    workspace_dock = QDockWidget()
    panel = SimpleNamespace(is_workspace_panel_expanded=lambda: False)
    viewer._explain_dialog = SimpleNamespace(chat_panel=panel)
    viewer._ai_chat_dock = dock
    viewer._ai_chat_workspace_dock = workspace_dock
    viewer._ai_chat_width_store_suspended = False
    viewer._write_ai_chat_sidebar_width = writes.append

    viewer._store_ai_chat_sidebar_width(416)

    assert writes == []

    viewer._store_ai_chat_sidebar_width(438)

    assert writes == []
    viewer._flush_ai_chat_sidebar_width_save()
    assert writes == [438]
    assert dock.stable_width() == 438

    dock.close()
    workspace_dock.close()


def test_sidebar_width_hint_ignores_minor_dock_jitter(qapp):
    viewer = ViewerWindow.__new__(ViewerWindow)
    resize_calls = []
    reapply_calls = []
    dock = LlmChatDockWidget()
    dock.set_stable_width(420)
    panel = SimpleNamespace(
        _reapply_sidebar_splitter_sizes=lambda: reapply_calls.append(True),
    )
    viewer._ai_chat_dock = dock
    viewer._explain_dialog = SimpleNamespace(chat_panel=panel)
    viewer._read_ai_chat_sidebar_width = lambda fallback=320: 420
    viewer._resize_ai_chat_dock_to_sidebar_width = (
        lambda width, chat_panel=None: resize_calls.append((width, chat_panel))
    )

    viewer._on_ai_chat_sidebar_width_hint_changed(425)

    assert resize_calls[-1] == (420, panel)

    viewer._on_ai_chat_sidebar_width_hint_changed(442)

    assert resize_calls[-1] == (442, panel)
    assert reapply_calls

    dock.close()


def test_sidebar_hide_collapses_workspace_and_restores_chat_width(qapp):
    viewer = ViewerWindow.__new__(ViewerWindow)
    writes = []
    restores = []
    ai_dock = QDockWidget()
    ai_dock.resize(420, 640)
    workspace_dock = QDockWidget()
    panel = SimpleNamespace()
    panel.expanded = True
    panel.is_workspace_panel_expanded = lambda: panel.expanded
    panel.sidebar_dock_width_hint = lambda: 420
    panel._on_collapse_workspace_panel_clicked = lambda: setattr(panel, "expanded", False)
    viewer._explain_dialog = SimpleNamespace(chat_panel=panel)
    viewer._ai_chat_dock = ai_dock
    viewer._ai_chat_workspace_dock = workspace_dock
    viewer._ai_chat_width_store_suspended = False
    viewer._read_ai_chat_sidebar_width = lambda fallback=320: 880
    viewer._write_ai_chat_sidebar_width = writes.append
    viewer._queue_ai_chat_sidebar_width_restore = lambda width, chat_panel=None: restores.append((width, chat_panel))

    viewer._collapse_ai_chat_workspace_for_sidebar_hide()

    assert panel.expanded is False
    assert writes == []
    viewer._flush_ai_chat_sidebar_width_save()
    assert writes[-1] == 420
    assert restores[-1] == (420, panel)

    ai_dock.close()
    workspace_dock.close()


def test_sidebar_title_bar_uses_independent_mode_combo_and_syncs(qapp):
    host = _FakeHost()
    _attach_exam_app(host, _FakeExamBridge(active=True))
    service = _FakeService()
    dialog = LlmExplainDialog(host, service, context_payload={"filepath": "demo.pdf"})
    dialog.set_presentation_mode("sidebar")
    title_bar = LlmChatDockTitleBar()

    def apply_title_mode(mode: str):
        index = dialog.mode_combo.findData(mode)
        if index >= 0:
            dialog.mode_combo.setCurrentIndex(index)

    title_bar.modeChanged.connect(apply_title_mode)
    dialog.conversationModeChanged.connect(title_bar.set_mode)
    title_bar.set_mode(dialog.current_conversation_mode())

    assert title_bar.mode_combo is not dialog.mode_combo
    assert dialog.mode_combo.isHidden()

    title_bar.mode_combo.setCurrentIndex(title_bar.mode_combo.findData("exam"))
    qapp.processEvents()
    assert dialog.current_conversation_mode() == "exam"

    dialog._set_conversation_mode("socratic", persist_default=False, rebuild_prompt=False)
    qapp.processEvents()
    assert title_bar.mode_combo.currentData() == "socratic"

    title_bar.close()
    dialog.close()
    host.close()


def test_sidebar_title_bars_share_fixed_height(qapp):
    chat_title = LlmChatDockTitleBar()
    workspace_title = LlmWorkspaceDockTitleBar()

    assert chat_title.minimumHeight() == workspace_title.minimumHeight()
    assert chat_title.maximumHeight() == workspace_title.maximumHeight()
    assert chat_title.height() == workspace_title.height()
    assert chat_title.sizeHint().height() == workspace_title.sizeHint().height()
    assert chat_title.minimumSizeHint().height() == workspace_title.minimumSizeHint().height()

    chat_title.close()
    workspace_title.close()


def test_external_workspace_stays_within_narrow_width(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    panel = dialog.detach_chat_panel()

    chat_shell = QWidget()
    chat_layout = QVBoxLayout(chat_shell)
    chat_layout.setContentsMargins(0, 0, 0, 0)
    panel.setParent(chat_shell)
    chat_layout.addWidget(panel)
    panel.set_presentation_mode("sidebar")

    workspace_shell = QWidget()
    workspace_layout = QVBoxLayout(workspace_shell)
    workspace_layout.setContentsMargins(0, 0, 0, 0)
    panel.mount_workspace_panel(workspace_shell)

    chat_shell.resize(420, 640)
    workspace_shell.resize(280, 640)
    chat_shell.show()
    workspace_shell.show()
    panel.show()
    qapp.processEvents()

    panel._on_new_round_clicked()
    panel._on_toggle_workspace_panel_clicked()
    qapp.processEvents()

    for width in (280, 320):
        workspace_shell.resize(width, 640)
        panel.workspace_panel.resize(width, 640)
        qapp.processEvents()
        viewport_width = panel.workspace_scroll.viewport().width()
        assert panel.workspace_content.width() <= max(1, viewport_width)
        assert panel.workspace_content.minimumWidth() == 0

    workspace_shell.close()
    chat_shell.close()
    dialog.close()
    host.close()


def test_sidebar_first_open_shows_session_launcher_and_hides_input(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.set_presentation_mode("sidebar")
    dialog.show()
    qapp.processEvents()

    assert dialog.session_launcher_card.isVisible() is True
    assert dialog.composer_card.isVisible() is False
    assert dialog.chat_scroll.isVisible() is False

    dialog.close()
    host.close()


def test_sidebar_new_round_unlocks_input_and_hides_launcher(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(host, service)
    dialog.set_presentation_mode("sidebar")
    dialog.show()
    qapp.processEvents()

    dialog._on_new_round_clicked()
    qapp.processEvents()

    assert dialog.session_launcher_card.isVisible() is False
    assert dialog.composer_card.isVisible() is True
    assert dialog.chat_scroll.isVisible() is True

    dialog.close()
    host.close()


def test_mode_switch_archives_current_session_and_starts_new_one(qapp, monkeypatch):
    host = _FakeHost()
    _attach_exam_app(host, _FakeExamBridge(active=True))
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )
    dialog.set_context("", {"filepath": "demo.pdf", "current_page": 1, "current_page_physical": 1, "page_count": 120, "page_number_standard": "physical"})
    dialog._on_new_round_clicked()

    dialog.messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "原问题"},
        {"role": "assistant", "content": "原回答"},
    ]
    dialog._display_messages = [
        {"role": "user", "content": "原问题"},
        {"role": "assistant", "content": "原回答"},
    ]

    monkeypatch.setattr(QMessageBox, "question", lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes)
    target_index = dialog.mode_combo.findData("exam")
    dialog.mode_combo.setCurrentIndex(target_index)
    qapp.processEvents()

    assert _pump_until(
        qapp,
        lambda: len(dialog.messages) >= 2
        and dialog.context_payload.get("active_exam_id") == "exam-1"
        and dialog.messages[-1].get("role") == "assistant",
    )
    assert [item["role"] for item in dialog.messages] == ["system", "assistant"]
    assert "应试会话状态" in dialog.messages[-1]["content"]
    assert dialog._display_messages[-1]["role"] == "assistant"
    assert "应试会话状态" in dialog._display_messages[-1]["content"]
    assert len(service.session_history) == 1
    assert service.session_history[0]["conversation_mode"] == "default"
    assert dialog.current_conversation_mode() == "exam"

    dialog.close()
    host.close()


def test_switching_from_exam_to_default_clears_exam_context_without_blocking_flush(qapp, monkeypatch):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "conversation_mode": "exam",
            "exam_id": "exam-1",
            "exam_mode": {"exam_id": "exam-1"},
        },
    )
    dialog._set_conversation_mode("exam", persist_default=False, rebuild_prompt=False)
    dialog.messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "exam question"},
        {"role": "assistant", "content": "exam answer"},
    ]
    dialog._display_messages = [
        {"role": "user", "content": "exam question"},
        {"role": "assistant", "content": "exam answer"},
    ]
    flush_timeouts: list[int] = []
    monkeypatch.setattr(dialog, "_flush_pending_session_save", lambda timeout_ms=1500: flush_timeouts.append(int(timeout_ms)) or True)
    monkeypatch.setattr(QMessageBox, "question", lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes)

    dialog.mode_combo.setCurrentIndex(dialog.mode_combo.findData("default"))
    qapp.processEvents()

    assert flush_timeouts == []
    assert dialog.current_conversation_mode() == "default"
    assert dialog.mode_combo.currentData() == "default"
    assert dialog.context_payload["conversation_mode"] == "default"
    assert "exam_id" not in dialog.context_payload
    assert "exam_mode" not in dialog.context_payload

    dialog.close()
    host.close()


def test_switch_mode_from_restored_history_requires_confirmation(qapp, monkeypatch):
    host = _FakeHost()
    _attach_exam_app(host, _FakeExamBridge(active=True))
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )
    dialog._set_current_session_messages(
        [
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "历史问题"},
            {"role": "assistant", "content": "历史回答"},
        ],
        [
            {"role": "user", "content": "历史问题"},
            {"role": "assistant", "content": "历史回答"},
        ],
    )
    archived = service.archive_book_chat_session(
        "demo.pdf",
        dialog.messages,
        dialog._display_messages,
        title="历史会话",
        conversation_mode="socratic",
    )
    dialog._set_current_session_messages([], [])
    dialog._refresh_session_history_state()

    target_id = str(archived.get("session_id", "") or "")
    assert target_id
    dialog._restore_history_session_by_id(target_id)
    assert dialog.current_conversation_mode() == "socratic"

    monkeypatch.setattr(QMessageBox, "question", lambda *_args, **_kwargs: QMessageBox.StandardButton.No)
    target_index = dialog.mode_combo.findData("exam")
    dialog.mode_combo.setCurrentIndex(target_index)

    assert dialog.current_conversation_mode() == "socratic"

    dialog.close()
    host.close()


def test_sidebar_launcher_history_restore_starts_async_without_blocking(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )
    target = service.archive_book_chat_session(
        "demo.pdf",
        messages=[
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "old question"},
            {"role": "assistant", "content": "old answer"},
        ],
        display_messages=[
            {"role": "user", "content": "old question"},
            {"role": "assistant", "content": "old answer"},
        ],
        title="old session",
        conversation_mode="default",
    )
    dialog.set_presentation_mode("sidebar")
    dialog._session_entry_unlocked = False
    dialog._apply_session_entry_gate(sync_workspace=True)
    dialog._refresh_session_history_state()

    def _fail_sync_restore(_filepath, _session_id):
        raise AssertionError("sidebar launcher restore should not run on the UI thread")

    started: list[tuple[str, str]] = []
    service.restore_book_chat_session_from_history = _fail_sync_restore
    dialog._start_history_restore_worker = lambda filepath, session_id: started.append((filepath, session_id)) or True

    assert dialog._restore_history_session_by_id(str(target["session_id"])) is True

    assert started == [("demo.pdf", str(target["session_id"]))]
    assert dialog._session_entry_unlocked is True
    assert not dialog.loading_hint.isHidden()

    dialog.close()
    host.close()


def test_opening_history_session_archives_current_new_session_first(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )
    target = service.archive_book_chat_session(
        "demo.pdf",
        messages=[
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "旧会话问题"},
            {"role": "assistant", "content": "旧会话回答"},
        ],
        display_messages=[
            {"role": "user", "content": "旧会话问题"},
            {"role": "assistant", "content": "旧会话回答"},
        ],
        title="旧会话",
        conversation_mode="exam",
    )
    dialog._refresh_session_history_state()
    dialog.messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "什么是迁移学习"},
        {"role": "assistant", "content": "迁移学习是复用已有知识。"},
    ]
    dialog._display_messages = [
        {"role": "user", "content": "什么是迁移学习"},
        {"role": "assistant", "content": "迁移学习是复用已有知识。"},
    ]

    assert dialog._restore_history_session_by_id(str(target["session_id"])) is True

    assert len(service.session_history) == 2
    assert service.session_history[0]["title"] == "迁移学习"
    assert service.session_history[1]["session_id"] == target["session_id"]
    assert dialog.messages[1]["content"] == "旧会话问题"
    assert dialog._display_messages[1]["content"] == "旧会话回答"
    assert dialog.current_conversation_mode() == "exam"

    dialog.close()
    host.close()


def test_opening_history_session_uses_restore_payload_without_sync_history_list(qapp):
    host = _FakeHost()
    service = _FakeService()
    dialog = LlmExplainDialog(
        host,
        service,
        context_payload={
            "filepath": "demo.pdf",
            "current_page": 1,
            "current_page_physical": 1,
            "page_count": 120,
            "page_number_standard": "physical",
        },
    )
    target = service.archive_book_chat_session(
        "demo.pdf",
        messages=[
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "旧会话问题"},
            {"role": "assistant", "content": "旧会话回答"},
        ],
        display_messages=[
            {"role": "user", "content": "旧会话问题"},
            {"role": "assistant", "content": "旧会话回答"},
        ],
        title="旧会话",
        conversation_mode="default",
    )
    dialog._refresh_session_history_state()
    dialog.messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "当前问题"},
        {"role": "assistant", "content": "当前回答"},
    ]
    dialog._display_messages = [
        {"role": "user", "content": "当前问题"},
        {"role": "assistant", "content": "当前回答"},
    ]

    def _fail_sync_history_list(_filepath):
        raise AssertionError("history restore should not synchronously relist history")

    service.list_book_chat_session_history = _fail_sync_history_list

    assert dialog._restore_history_session_by_id(str(target["session_id"])) is True

    assert dialog.messages[1]["content"] == "旧会话问题"
    assert dialog.session_history_list.count() == 2

    dialog.close()
    host.close()
