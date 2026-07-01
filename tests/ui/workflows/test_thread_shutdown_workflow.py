import time
from threading import Event

from PySide6.QtCore import QThread

from slicead.application.llm.llm_service import LlmService
from slicead.data.library_repository import LibraryRepository
from slicead.ui.llm_explain_dialog import LlmExplainDialog
from slicead.ui.settings_dialog import LlmModelsFetchWorker, SettingsDialog


def _wait_until(predicate, qapp, timeout_s=3.0):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def _thread_running(thread_obj):
    if thread_obj is None:
        return False
    try:
        return bool(thread_obj.isRunning())
    except RuntimeError:
        return False


class _BlockingExplainService:
    def __init__(self):
        self.started = Event()
        self.release = Event()

    def build_system_prompt(self, selected_text, context_payload):
        return f"system:{selected_text}"

    def build_user_prompt(self, question=None):
        return question or "explain"

    def request_explanation(self, _messages):
        self.started.set()
        self.release.wait(10)
        return "ok", ["f1", "f2", "f3"]

    def record_user_question(self, _question):
        return None


def test_llm_explain_dialog_close_joins_worker(qapp):
    service = _BlockingExplainService()
    dialog = LlmExplainDialog(None, service, "term", {})
    dialog.show()

    started = _wait_until(lambda: service.started.is_set(), qapp)
    assert started is True

    worker = dialog._worker
    assert _thread_running(worker) is True

    dialog.close()
    dialog.deleteLater()
    qapp.processEvents()

    stopped = _wait_until(lambda: (worker is None) or (not _thread_running(worker)), qapp, timeout_s=2.5)
    service.release.set()
    assert stopped is True


def test_settings_dialog_close_joins_fetch_thread(isolated_library_home, monkeypatch, qapp):
    started = Event()
    release = Event()

    def _blocking_fetch(self, mode_key, force_refresh=False):
        _ = mode_key
        _ = force_refresh
        started.set()
        release.wait(10)
        return ["mock-model"]

    monkeypatch.setattr(LlmService, "fetch_available_models", _blocking_fetch)

    repository = LibraryRepository()
    dialog = SettingsDialog(None, repository)
    dialog.show()

    ready = _wait_until(lambda: started.is_set(), qapp)
    assert ready is True

    thread = dialog._llm_fetch_thread
    assert _thread_running(thread) is True

    dialog.close()
    dialog.deleteLater()
    qapp.processEvents()

    stopped = _wait_until(lambda: (thread is None) or (not _thread_running(thread)), qapp, timeout_s=3.0)
    release.set()
    assert stopped is True


def test_settings_dialog_stale_fetch_thread_finished_does_not_clear_active_refs(
    isolated_library_home,
    monkeypatch,
    qapp,
):
    def _sync_refresh(self, prefer_model=None, force_refresh=False):
        self._refresh_llm_models(prefer_model, models=["mock-model"])
        self._set_llm_fetching(False, "")

    monkeypatch.setattr(SettingsDialog, "_refresh_llm_models_async", _sync_refresh)

    repository = LibraryRepository()
    dialog = SettingsDialog(None, repository)
    dialog.show()
    qapp.processEvents()

    stale_thread = QThread(dialog)
    stale_worker = LlmModelsFetchWorker(dialog.llm_service, "copilot", request_id=1, force_refresh=False)
    active_thread = QThread(dialog)
    active_worker = LlmModelsFetchWorker(dialog.llm_service, "copilot", request_id=2, force_refresh=False)

    dialog._llm_fetch_thread = active_thread
    dialog._llm_fetch_worker = active_worker

    dialog._on_llm_fetch_thread_finished(stale_thread, stale_worker)
    qapp.processEvents()

    assert dialog._llm_fetch_thread is active_thread
    assert dialog._llm_fetch_worker is active_worker

    dialog._on_llm_fetch_thread_finished(active_thread, active_worker)
    qapp.processEvents()

    assert dialog._llm_fetch_thread is None
    assert dialog._llm_fetch_worker is None

    dialog.close()
