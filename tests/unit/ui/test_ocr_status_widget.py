from PySide6.QtCore import QObject, Signal

from slicead.ui.widgets.ocr_status_widget import OcrStatusWidget


class _FakeTaskService(QObject):
    progress = Signal(str, int, int)
    estimate = Signal(str, str)
    finished = Signal(bool, str, str, str)
    status = Signal(str, str)
    stageChanged = Signal(str, str)

    def __init__(self):
        super().__init__()
        self._paused = False
        self._running = True
        self.pause_calls = 0
        self.resume_calls = 0

    def is_paused(self):
        return self._paused

    def is_running(self):
        return self._running

    def pause_task(self):
        self.pause_calls += 1
        self._paused = True

    def resume_task(self):
        self.resume_calls += 1
        self._paused = False

    def stop_task(self):
        self._running = False


class _FakeRagService(QObject):
    progress = Signal(str, int, int)
    status = Signal(str, str)
    finished = Signal(bool, str, str, dict)

    def __init__(self):
        super().__init__()
        self._paused = False
        self._running = True
        self.pause_calls = 0
        self.resume_calls = 0

    def is_paused(self):
        return self._paused

    def is_running(self):
        return self._running

    def pause_task(self):
        self.pause_calls += 1
        self._paused = True

    def resume_task(self):
        self.resume_calls += 1
        self._paused = False

    def stop_task(self):
        self._running = False


def test_ocr_pause_button_reflects_running_and_paused_states(qapp):
    service = _FakeTaskService()
    widget = OcrStatusWidget(service)

    widget.on_ocr_progress("D:/demo.pdf", 1, 10)

    assert widget.btn_pause.property("taskPaused") is False
    assert widget.btn_pause.accessibleName() == "暂停OCR"
    assert "暂停" in widget.btn_pause.toolTip()
    assert not widget._pause_icon.isNull()
    assert not widget._play_icon.isNull()

    service._paused = True
    widget.on_ocr_progress("D:/demo.pdf", 2, 10)

    assert widget.btn_pause.property("taskPaused") is True
    assert widget.btn_pause.accessibleName() == "继续OCR"
    assert "继续" in widget.btn_pause.toolTip()

    widget.close()


def test_ocr_pause_button_toggle_updates_icon_state(qapp):
    service = _FakeTaskService()
    widget = OcrStatusWidget(service)
    widget.on_ocr_progress("D:/demo.pdf", 1, 10)

    widget.toggle_pause()

    assert service.pause_calls == 1
    assert widget.btn_pause.property("taskPaused") is True
    assert widget.btn_pause.accessibleName() == "继续OCR"

    widget.toggle_pause()

    assert service.resume_calls == 1
    assert widget.btn_pause.property("taskPaused") is False
    assert widget.btn_pause.accessibleName() == "暂停OCR"

    widget.close()


def test_deskew_stage_reuses_status_controls(qapp):
    service = _FakeTaskService()
    widget = OcrStatusWidget(service)

    widget.on_ocr_stage_changed("D:/demo.pdf", "deskew")
    widget.on_ocr_progress("D:/demo.pdf", 1, 10)

    assert widget._active_task_type == "deskew"
    assert widget.btn_pause.property("taskPaused") is False
    assert widget.btn_pause.accessibleName() == "暂停倾斜校正"
    assert "倾斜校正" in widget.btn_pause.toolTip()
    assert "倾斜校正" in widget.lbl_status.text()

    service._paused = True
    widget.on_ocr_progress("D:/demo.pdf", 2, 10)

    assert widget.btn_pause.property("taskPaused") is True
    assert widget.btn_pause.accessibleName() == "继续倾斜校正"
    assert "继续" in widget.btn_pause.toolTip()

    widget.close()


def test_rag_pause_button_and_progress_do_not_show_complete_while_running(qapp):
    service = _FakeRagService()
    widget = OcrStatusWidget(None, service)

    widget.on_rag_progress("D:/demo.pdf", 100, 100)

    assert widget.btn_pause.property("taskPaused") is False
    assert widget.btn_pause.accessibleName() == "暂停向量化任务"
    assert "暂停" in widget.btn_pause.toolTip()
    assert widget.progress_bar.value() == 99
    assert "99%" in widget.lbl_status.text()

    service._paused = True
    widget.on_rag_progress("D:/demo.pdf", 100, 100)

    assert widget.btn_pause.property("taskPaused") is True
    assert widget.btn_pause.accessibleName() == "继续向量化任务"
    assert "继续" in widget.btn_pause.toolTip()

    service._running = False
    service._paused = False
    widget.on_rag_progress("D:/demo.pdf", 100, 100)

    assert widget.progress_bar.value() == 100
    assert "100%" in widget.lbl_status.text()

    widget.close()
