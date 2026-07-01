from PySide6.QtCore import QObject, Signal

from slicead.application.toc.ocr_service import OcrService
from slicead.domain.models import OcrSettings


class FakeRepo:
    def get_ocr_settings(self):
        return OcrSettings(mode="cpu", quality="balanced")


class FakeEngine:
    def __init__(self):
        self._paused = False

    def is_paused(self):
        return self._paused


class FakeOcrTask(QObject):
    progress = Signal(int, int)
    status = Signal(str)
    finished = Signal(bool, str, str)
    estimate = Signal(str)
    warning = Signal(str, str)

    def __init__(self, filepath, settings, output_path=None):
        super().__init__()
        self.filepath = filepath
        self.settings = settings
        self.output_path = output_path
        self._running = False
        self.engine = FakeEngine()

    def isRunning(self):
        return self._running

    def start(self):
        self._running = True

    def wait(self, *_args):
        self._running = False
        return True

    def cancel(self):
        self._running = False

    def requestInterruption(self):
        pass

    def quit(self):
        self._running = False

    def terminate(self):
        self._running = False

    def pause(self):
        self.engine._paused = True

    def resume(self):
        self.engine._paused = False


class FakeDeskewTask(QObject):
    progress = Signal(int, int)
    status = Signal(str)
    finished = Signal(bool, str, str)

    def __init__(self, filepath, settings, output_path=None):
        super().__init__()
        self.filepath = filepath
        self.settings = settings
        self.output_path = output_path
        self._running = False
        self.engine = FakeEngine()

    def isRunning(self):
        return self._running

    def start(self):
        self._running = True

    def wait(self, *_args):
        self._running = False
        return True

    def cancel(self):
        self._running = False

    def requestInterruption(self):
        pass

    def quit(self):
        self._running = False

    def terminate(self):
        self._running = False

    def pause(self):
        self.engine._paused = True

    def resume(self):
        self.engine._paused = False


def test_ocr_service_signal_forwarding_and_lifecycle(monkeypatch):
    service_module = __import__("slicead.application.toc.ocr_service", fromlist=["OcrTask"])
    monkeypatch.setattr(service_module, "OcrTask", FakeOcrTask)

    service = OcrService(FakeRepo())

    events = {"progress": [], "status": [], "estimate": [], "warning": [], "finished": []}
    service.progress.connect(lambda f, c, t: events["progress"].append((f, c, t)))
    service.status.connect(lambda f, m: events["status"].append((f, m)))
    service.estimate.connect(lambda f, m: events["estimate"].append((f, m)))
    service.warning.connect(lambda t, m: events["warning"].append((t, m)))
    service.finished.connect(lambda ok, m, old, new: events["finished"].append((ok, m, old, new)))

    filepath = "D:/demo.pdf"
    assert service.start_task(filepath) is True
    assert service.is_running() is True

    task = service.current_task
    assert task is not None
    task.progress.emit(1, 3)
    task.status.emit("running")
    task.estimate.emit("剩余 00:10")
    task.warning.emit("warn", "detail")
    task.finished.emit(True, "done", "D:/demo_structural.pdf")

    assert events["progress"] == [(filepath, 1, 3)]
    assert events["status"] == [(filepath, "running")]
    assert events["estimate"] == [(filepath, "剩余 00:10")]
    assert events["warning"] == [("warn", "detail")]
    assert events["finished"] == [(True, "done", filepath, "D:/demo_structural.pdf")]
    assert service.current_task is None
    assert service.current_file is None


def test_ocr_service_queues_and_starts_next_task(monkeypatch):
    service_module = __import__("slicead.application.toc.ocr_service", fromlist=["OcrTask"])
    monkeypatch.setattr(service_module, "OcrTask", FakeOcrTask)

    service = OcrService(FakeRepo())

    events = {"queue": [], "finished": []}
    service.queueChanged.connect(lambda count: events["queue"].append(count))
    service.finished.connect(lambda ok, m, old, new: events["finished"].append((ok, m, old, new)))

    assert service.start_task("D:/one.pdf") is True
    first_task = service.current_task
    assert first_task is not None
    assert first_task.filepath == "D:/one.pdf"

    assert service.start_task("D:/two.pdf") is True
    assert service.queued_count() == 1
    assert service.is_queued("D:/two.pdf") is True
    assert service.start_task("D:/two.pdf") is False
    assert service.start_task("D:/one.pdf") is False

    first_task.finished.emit(True, "done", "D:/one_structural.pdf")

    assert events["finished"] == [(True, "done", "D:/one.pdf", "D:/one_structural.pdf")]
    assert service.current_task is not None
    assert service.current_task.filepath == "D:/two.pdf"
    assert service.queued_count() == 0
    assert events["queue"] == [1, 0]


def test_ocr_service_stop_clears_queue(monkeypatch):
    service_module = __import__("slicead.application.toc.ocr_service", fromlist=["OcrTask"])
    monkeypatch.setattr(service_module, "OcrTask", FakeOcrTask)

    service = OcrService(FakeRepo())
    queue_events = []
    service.queueChanged.connect(queue_events.append)

    assert service.start_task("D:/one.pdf") is True
    assert service.start_task("D:/two.pdf") is True

    service.stop_task()

    assert service.current_task is None
    assert service.current_file is None
    assert service.queued_count() == 0
    assert queue_events == [1, 0]


def test_ocr_service_queues_manual_deskew_after_matching_ocr(monkeypatch):
    service_module = __import__("slicead.application.toc.ocr_service", fromlist=["DeskewTask", "OcrTask"])
    monkeypatch.setattr(service_module, "DeskewTask", FakeDeskewTask)
    monkeypatch.setattr(service_module, "OcrTask", FakeOcrTask)

    service = OcrService(FakeRepo())

    events = {"stage": [], "queue": [], "finished": []}
    service.stageChanged.connect(lambda filepath, stage: events["stage"].append((filepath, stage)))
    service.queueChanged.connect(lambda count: events["queue"].append(count))
    service.finished.connect(lambda ok, m, old, new: events["finished"].append((ok, m, old, new)))

    assert service.start_task("D:/one.pdf") is True
    first_ocr = service.current_task
    assert isinstance(first_ocr, FakeOcrTask)
    assert first_ocr.filepath == "D:/one.pdf"

    assert service.start_task("D:/two.pdf") is True
    assert service.queued_count() == 1

    assert service.start_deskew_task("D:/one.pdf") is True
    assert service.queued_count() == 2
    assert service.is_deskew_queued("D:/one.pdf") is True

    first_ocr.finished.emit(True, "done", "D:/one_structural.pdf")

    first_deskew = service.current_task
    assert isinstance(first_deskew, FakeDeskewTask)
    assert first_deskew.filepath == "D:/one_structural.pdf"
    assert service.queued_count() == 1

    first_deskew.finished.emit(True, "deskewed", "D:/one_structural_deskewed.pdf")

    second_ocr = service.current_task
    assert isinstance(second_ocr, FakeOcrTask)
    assert second_ocr.filepath == "D:/two.pdf"
    assert service.current_file == "D:/two.pdf"
    assert service.queued_count() == 0
    assert events["finished"] == [
        (True, "done", "D:/one.pdf", "D:/one_structural.pdf"),
        (True, "deskewed", "D:/one_structural.pdf", "D:/one_structural_deskewed.pdf"),
    ]
    assert events["stage"] == [
        ("D:/one.pdf", "ocr"),
        ("D:/one_structural.pdf", "deskew"),
        ("D:/two.pdf", "ocr"),
    ]
    assert events["queue"] == [1, 2, 1, 0]
