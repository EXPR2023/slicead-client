from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QScrollArea, QTableWidgetItem

from slicead.ui.exam_mode_dialog import ExamModeDashboardDialog


class _FakeView:
    def __init__(self, service=None):
        self._service = service
        self.exam_intents = []

    def _exam_mode_service(self):
        return self._service or _FakeService()

    def _book_id_for_path(self, _path):
        return "book-1"

    def _book_title_for_path(self, _path):
        return "Demo Book"

    def _book_title_for_id(self, _book_id):
        return "Demo Book"

    def _open_exam_source_page(self, *_args):
        pass

    def _send_exam_intent_to_conversation(self, filepath, intent: str, *, payload=None, label: str = ""):
        self.exam_intents.append((filepath, intent, dict(payload or {}), label))
        return True


class _FakeRepo:
    def get_exam_profile(self, _exam_id):
        return None


class _FakeService:
    repository = _FakeRepo()

    def list_exam_profiles_for_book(self, _book_id):
        return []

    def list_chapter_plans(self, _exam_id):
        return []

    def list_mastery_records(self, _exam_id):
        return []

    def list_practice_sessions(self, _exam_id, chapter_id=None):
        return []

    def list_mistakes(self, _exam_id, chapter_id=None, status=None):
        return []

    def list_anki_export_batches(self, _exam_id, chapter_id=None):
        return []

    def list_external_practice_runs(self, _exam_id, chapter_id=None):
        return []

    def recommend_feedback_tools(self, _exam_id):
        return []

    def get_exam_sync_status(self, _exam_id):
        return None

    def check_anki_connectivity(self):
        return {"ok": True, "deck_count": 2, "deck_names": ["Default", "Slicead"], "message": "ok"}


class _NoBindingIndexService(_FakeService):
    def __init__(self):
        self.build_called = False

    def list_book_bindings(self, _exam_id):
        return []

    def build_workbook_question_index(self, *_args, **_kwargs):
        self.build_called = True
        raise AssertionError("build_workbook_question_index should not be called without bindings")


class _NoAnkiBatchService(_FakeService):
    def __init__(self):
        self.start_called = False

    def list_anki_export_batches(self, _exam_id, chapter_id=None):
        return [SimpleNamespace(export_mode="csv_fallback", status="exported")]

    def start_anki_practice_run(self, *_args, **_kwargs):
        self.start_called = True
        raise AssertionError("start_anki_practice_run should not be called without AnkiConnect batches")


class _RefreshAnkiRunService(_FakeService):
    def __init__(self, run):
        self.run = run
        self.refresh_args = None

    def refresh_anki_practice_run(self, run_id, *, auto_complete=False):
        self.refresh_args = (run_id, auto_complete)
        return self.run


def test_exam_dashboard_actions_are_in_vertical_sidebar(qapp):
    dialog = ExamModeDashboardDialog(_FakeView(), "demo.pdf")

    sidebar = dialog.findChild(QFrame, "ExamActionSidebar")
    assert sidebar is not None
    assert sidebar.findChild(QScrollArea) is not None
    assert dialog.practice_button.parentWidget().__class__.__name__ == "QWidget"
    assert dialog.practice_button.isHidden() is True
    assert dialog.anki_button.isHidden() is True
    assert dialog.mistake_button.isHidden() is True
    assert dialog.source_button.parentWidget() is dialog.practice_button.parentWidget()
    assert dialog.check_anki_connection_button.parentWidget() is dialog.practice_button.parentWidget()

    dialog.close()


def test_exam_dashboard_checks_anki_connectivity(qapp):
    service = _FakeService()
    view = _FakeView(service)
    dialog = ExamModeDashboardDialog(view, "demo.pdf")

    dialog._on_check_anki_connection()

    assert view.exam_intents == [("demo.pdf", "check_anki_connectivity", {"exam_id": ""}, "")]
    dialog.close()


def test_exam_dashboard_chapter_actions_show_precondition_hints(qapp, monkeypatch):
    service = _FakeService()
    dialog = ExamModeDashboardDialog(_FakeView(service), "demo.pdf")
    profile = SimpleNamespace(exam_id="exam-1", status="active")
    messages = []
    monkeypatch.setattr(dialog, "_current_profile", lambda: profile)
    monkeypatch.setattr(dialog, "_selected_chapter_id", lambda: "")
    monkeypatch.setattr(
        "slicead.ui.exam_mode_dialog.QMessageBox.information",
        lambda *_args: messages.append(_args),
    )

    dialog._on_start_practice()
    dialog._on_export_anki()
    dialog._on_start_anki_run()
    dialog._on_open_source()

    texts = [item[2] for item in messages]
    assert texts.count("请先选择一个章节。") >= 3

    dialog.close()


def test_exam_dashboard_selection_actions_show_precondition_hints(qapp, monkeypatch):
    service = _FakeService()
    dialog = ExamModeDashboardDialog(_FakeView(service), "demo.pdf")
    messages = []
    monkeypatch.setattr(
        "slicead.ui.exam_mode_dialog.QMessageBox.information",
        lambda *_args: messages.append(_args),
    )

    dialog._on_refresh_anki_run()
    dialog._on_finish_anki_run()
    dialog._on_open_anki_run()
    dialog._on_open_workbook_question()

    texts = [item[2] for item in messages]
    assert texts.count("请先在 Anki 练习页选择一条练习记录。") == 3
    assert "请先在习题索引页选择一道题。" in texts

    dialog.close()


def test_open_workbook_question_passes_locator_text(qapp):
    view = _FakeView(_FakeService())
    opened = []
    view._open_exam_source_page = lambda *args: opened.append(args)
    dialog = ExamModeDashboardDialog(view, "demo.pdf")
    question = SimpleNamespace(
        question_id="q-1",
        workbook_book_id="workbook-1",
        source_page=3,
        locator_text="定位题干",
        source_excerpt="来源片段",
        question_text="完整题干",
    )
    dialog.workbook_question_map = {"q-1": question}
    dialog.workbook_question_table.setRowCount(1)
    item = QTableWidgetItem("章节")
    item.setData(Qt.ItemDataRole.UserRole, "q-1")
    dialog.workbook_question_table.setItem(0, 0, item)
    dialog.workbook_question_table.selectRow(0)

    dialog._on_open_workbook_question()

    assert opened == []
    assert view.exam_intents == [
        (
            "demo.pdf",
            "select_workbook_question",
            {
                "exam_id": "",
                "chapter_id": "",
                "question_id": "q-1",
                "workbook_book_id": "workbook-1",
            },
            "",
        )
    ]

    dialog.close()


def test_refresh_anki_run_auto_completes_and_warns_on_disconnect(qapp, monkeypatch):
    service = _RefreshAnkiRunService(
        SimpleNamespace(
            status="running",
            connection_status="disconnected",
            message="Anki 断连，稍后刷新恢复同步。",
        )
    )
    dialog = ExamModeDashboardDialog(_FakeView(service), "demo.pdf")
    warnings = []
    monkeypatch.setattr(dialog, "_selected_anki_run_id", lambda: "run-1")
    monkeypatch.setattr(
        "slicead.ui.exam_mode_dialog.QMessageBox.warning",
        lambda *_args: warnings.append(_args),
    )

    dialog._on_refresh_anki_run()

    assert service.refresh_args == ("run-1", True)
    assert warnings
    assert "稍后刷新恢复同步" in warnings[0][2]

    dialog.close()


def test_start_anki_run_without_connect_batch_is_intercepted(qapp, monkeypatch):
    service = _NoAnkiBatchService()
    dialog = ExamModeDashboardDialog(_FakeView(service), "demo.pdf")
    profile = SimpleNamespace(exam_id="exam-1", status="active")
    messages = []
    monkeypatch.setattr(dialog, "_current_profile", lambda: profile)
    monkeypatch.setattr(dialog, "_selected_chapter_id", lambda: "chapter-1")
    monkeypatch.setattr(
        "slicead.ui.exam_mode_dialog.QMessageBox.information",
        lambda *_args: messages.append(_args),
    )

    dialog._update_action_state()
    dialog._on_start_anki_run()

    assert service.start_called is False
    assert not dialog.start_anki_run_button.isEnabled()
    assert "导出 Anki" in dialog.start_anki_run_button.toolTip()
    assert messages
    assert "AnkiConnect 导出批次" in messages[0][2]

    dialog.close()


def test_build_workbook_index_without_binding_shows_hint(qapp, monkeypatch):
    service = _NoBindingIndexService()
    dialog = ExamModeDashboardDialog(_FakeView(service), "demo.pdf")
    profile = SimpleNamespace(exam_id="exam-1", status="active")
    messages = []
    monkeypatch.setattr(dialog, "_current_profile", lambda: profile)
    monkeypatch.setattr(
        "slicead.ui.exam_mode_dialog.QMessageBox.information",
        lambda *_args: messages.append(_args),
    )

    dialog._on_build_workbook_index()

    assert service.build_called is False
    assert messages
    assert "还没有绑定习题分册" in messages[0][2]
    assert not dialog.build_workbook_index_button.isEnabled()
    assert "绑定习题分册" in dialog.build_workbook_index_button.toolTip()

    dialog.close()
