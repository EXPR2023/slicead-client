from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QMessageBox

from slicead.application.utils.capability_messages import OCR_NOT_BUNDLED, MODEL_VISION_REQUIRED
from slicead.ui import bookshelf_view as bookshelf_module
from slicead.ui.main_window import MainWindow
from slicead.ui.toc_editor_dialog import TOCEditorDialog


@pytest.fixture
def main_window(isolated_library_home, monkeypatch, qapp):
    monkeypatch.setattr(bookshelf_module.BookListItemWidget, "_trigger_cover_load", lambda self: None)

    window = MainWindow()
    window.show()
    qapp.processEvents()
    yield window
    window.close()


def test_trigger_ocr_task_is_blocked_when_ocr_not_available(main_window, monkeypatch):
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, title, msg: warnings.append((title, msg)))

    monkeypatch.setattr(
        main_window.capability_service,
        "validate_ocr_request",
        lambda _mode: OCR_NOT_BUNDLED,
    )

    start_calls = []
    monkeypatch.setattr(
        main_window.ocr_service,
        "start_task",
        lambda filepath: start_calls.append(filepath) or True,
    )

    main_window.bookshelf_view.trigger_ocr_task("D:/demo.pdf")

    assert start_calls == []
    assert len(warnings) == 1
    assert "OCR_NOT_BUNDLED" in warnings[0][1]


def test_trigger_ocr_task_keeps_legacy_bookshelf_footer_hidden(main_window, monkeypatch):
    monkeypatch.setattr(
        main_window.capability_service,
        "validate_ocr_request",
        lambda _mode: None,
    )

    start_calls = []
    monkeypatch.setattr(
        main_window.ocr_service,
        "start_task",
        lambda filepath: start_calls.append(filepath) or True,
    )

    main_window.bookshelf_view.progress_container.setVisible(True)
    main_window.bookshelf_view.ocr_label.setText("正在启动...")

    main_window.bookshelf_view.trigger_ocr_task("D:/demo.pdf")

    assert start_calls == ["D:/demo.pdf"]
    assert main_window.bookshelf_view.progress_container.isVisible() is False


def test_trigger_ocr_task_adds_to_queue_when_busy(main_window, monkeypatch):
    infos = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, title, msg: infos.append((title, msg)))
    monkeypatch.setattr(
        main_window.capability_service,
        "validate_ocr_request",
        lambda _mode: None,
    )

    start_calls = []
    monkeypatch.setattr(main_window.ocr_service, "is_running", lambda: True)
    monkeypatch.setattr(
        main_window.ocr_service,
        "start_task",
        lambda filepath: start_calls.append(filepath) or True,
    )

    main_window.bookshelf_view.trigger_ocr_task("D:/next.pdf")

    assert start_calls == ["D:/next.pdf"]
    assert infos == [("OCR 队列", "已加入 OCR 队列：next.pdf")]


class _FakeStructureStatus:
    value = "structured"


class _FakeBookForVector:
    structure_status = _FakeStructureStatus()
    document_format = "pdf"
    rag_index_status = "none"


class _FakeLlmSettings:
    rag_enabled = True


def test_vector_menu_waits_for_ocr_queue(main_window, monkeypatch):
    action_texts = []

    class _FakeMenu:
        def __init__(self):
            self._actions = []

        def addAction(self, action):
            self._actions.append(action)

        def addSeparator(self):
            pass

        def exec(self, *_args):
            action_texts.extend(action.text() for action in self._actions)

    monkeypatch.setattr(QMessageBox, "information", lambda *_args: None)
    monkeypatch.setattr(bookshelf_module, "QMenu", _FakeMenu)
    monkeypatch.setattr(main_window.repository, "get_book", lambda _path: _FakeBookForVector())
    monkeypatch.setattr(main_window.ocr_service, "is_running", lambda: True)
    monkeypatch.setattr(main_window.ocr_service, "queued_count", lambda: 0)

    main_window.bookshelf_view._show_book_context_menu_for_path("D:/demo.pdf")

    assert main_window.bookshelf_view.POST_OCR_VECTOR_LABEL in action_texts


class _FakeActionCaptureMenu:
    captured = []

    def __init__(self):
        self._actions = []

    def addAction(self, action):
        self._actions.append(action)

    def addSeparator(self):
        pass

    def exec(self, *_args):
        type(self).captured = [(action.text(), action.isEnabled()) for action in self._actions]


class _FakeImageStatus:
    value = "image"


class _FakeImageBook:
    structure_status = _FakeImageStatus()
    document_format = "pdf"
    rag_index_status = "none"


def test_deskew_menu_enabled_for_structured_book(main_window, monkeypatch):
    _FakeActionCaptureMenu.captured = []
    monkeypatch.setattr(bookshelf_module, "QMenu", _FakeActionCaptureMenu)
    monkeypatch.setattr(main_window.repository, "get_book", lambda _path: _FakeBookForVector())
    monkeypatch.setattr(main_window.ocr_service, "is_running", lambda: False)
    monkeypatch.setattr(main_window.ocr_service, "queued_count", lambda: 0)

    main_window.bookshelf_view._show_book_context_menu_for_path("D:/demo_structural.pdf")

    assert ("倾斜校正", True) in _FakeActionCaptureMenu.captured


def test_deskew_menu_disabled_until_ocr_or_queue(main_window, monkeypatch):
    _FakeActionCaptureMenu.captured = []
    monkeypatch.setattr(bookshelf_module, "QMenu", _FakeActionCaptureMenu)
    monkeypatch.setattr(main_window.repository, "get_book", lambda _path: _FakeImageBook())
    monkeypatch.setattr(main_window.ocr_service, "is_running", lambda: False)
    monkeypatch.setattr(main_window.ocr_service, "queued_count", lambda: 0)

    main_window.bookshelf_view._show_book_context_menu_for_path("D:/image.pdf")

    assert ("倾斜校正（需先 OCR）", False) in _FakeActionCaptureMenu.captured


def test_deskew_menu_enabled_for_book_in_ocr_queue(main_window, monkeypatch):
    _FakeActionCaptureMenu.captured = []
    monkeypatch.setattr(bookshelf_module, "QMenu", _FakeActionCaptureMenu)
    monkeypatch.setattr(main_window.repository, "get_book", lambda _path: _FakeImageBook())
    monkeypatch.setattr(main_window.ocr_service, "is_running", lambda: True)
    monkeypatch.setattr(main_window.ocr_service, "queued_count", lambda: 1)
    monkeypatch.setattr(main_window.ocr_service, "is_ocr_active_or_queued", lambda _path: True)

    main_window.bookshelf_view._show_book_context_menu_for_path("D:/image.pdf")

    assert ("OCR 后倾斜校正", True) in _FakeActionCaptureMenu.captured


def test_trigger_vector_task_is_deferred_while_ocr_queue_active(main_window, monkeypatch):
    infos = []
    enqueue_calls = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, title, msg: infos.append((title, msg)))
    monkeypatch.setattr(main_window.rag_service, "can_index", lambda: True)
    monkeypatch.setattr(
        main_window.rag_service,
        "enqueue_index",
        lambda filepath, mode="index": enqueue_calls.append((filepath, mode)) or True,
    )
    monkeypatch.setattr(main_window.ocr_service, "is_running", lambda: True)
    monkeypatch.setattr(main_window.ocr_service, "queued_count", lambda: 0)

    main_window.bookshelf_view.trigger_vector_task("D:/demo.pdf", mode="index")

    assert enqueue_calls == []
    assert infos == [("向量索引", main_window.bookshelf_view.POST_OCR_VECTOR_LABEL)]


def test_ocr_vector_prompt_waits_until_queue_is_empty(main_window, monkeypatch):
    questions = []
    infos = []
    enqueue_calls = []
    queued_count = {"value": 1}

    monkeypatch.setattr(QMessageBox, "question", lambda _p, title, msg, *_args: questions.append((title, msg)) or QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "information", lambda _p, title, msg: infos.append((title, msg)))
    monkeypatch.setattr(main_window.repository, "get_llm_settings", lambda: _FakeLlmSettings())
    monkeypatch.setattr(main_window.repository, "get_book", lambda _path: _FakeBookForVector())
    monkeypatch.setattr(main_window.rag_service, "can_index", lambda: True)
    monkeypatch.setattr(
        main_window.rag_service,
        "enqueue_index",
        lambda filepath, mode="index": enqueue_calls.append((filepath, mode)) or True,
    )
    monkeypatch.setattr(main_window.ocr_service, "is_running", lambda: False)
    monkeypatch.setattr(main_window.ocr_service, "queued_count", lambda: queued_count["value"])

    main_window.bookshelf_view._prompt_vectorize_after_ocr_if_needed("D:/one_structural.pdf")

    assert questions == []
    assert enqueue_calls == []

    queued_count["value"] = 0
    main_window.bookshelf_view._prompt_vectorize_after_ocr_if_needed("D:/two_structural.pdf")

    assert len(questions) == 1
    assert "以下 2 本书全部加入向量化队列" in questions[0][1]
    assert enqueue_calls == [
        ("D:/one_structural.pdf", "index"),
        ("D:/two_structural.pdf", "index"),
    ]
    assert infos == [("向量索引", "已加入向量化队列：2 本")]


def test_empty_exam_plan_reopens_profile_creation(main_window, monkeypatch):
    archived_calls = []
    created = []

    empty_profile = SimpleNamespace(
        exam_id="exam-empty",
        name="空档案",
        status="needs_confirmation",
    )

    class _FakeExamService:
        def list_exam_profiles_for_book(self, _book_id):
            return [empty_profile]

        def list_chapter_plans(self, _exam_id):
            return []

        def archive_exam_profile(self, exam_id, *, archived=True):
            archived_calls.append((exam_id, archived))

    monkeypatch.setattr(main_window, "exam_mode_service", _FakeExamService())
    monkeypatch.setattr(main_window.bookshelf_view, "_book_id_for_path", lambda _path: "book-main")
    monkeypatch.setattr(
        main_window.bookshelf_view,
        "_create_exam_profile_for_book",
        lambda filepath: created.append(filepath) or True,
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: QMessageBox.StandardButton.Yes,
    )

    result = main_window.bookshelf_view._initialize_or_confirm_exam_for_book("D:/demo.pdf")

    assert result is True
    assert archived_calls == [("exam-empty", True)]
    assert created == ["D:/demo.pdf"]


class _FakeLlmService:
    def is_vision_capable(self):
        return False


def test_toc_ai_ocr_requires_vision_when_no_ocr_fallback(isolated_library_home, monkeypatch, qapp):
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, title, msg: warnings.append((title, msg)))

    class _FakeCapabilityService:
        def validate_ai_toc_request(self, _mode, _vision_capable):
            return MODEL_VISION_REQUIRED

        def validate_ocr_request(self, _mode):
            return None

    dialog = TOCEditorDialog(
        None,
        [],
        filepath="D:/demo.pdf",
        page_range="1-3",
        llm_service=_FakeLlmService(),
        capability_service=_FakeCapabilityService(),
    )

    dialog.on_ai_ocr()

    assert dialog._ai_worker is None
    assert len(warnings) == 1
    assert "MODEL_VISION_REQUIRED" in warnings[0][1]

    dialog.close()
