from collections import deque
from dataclasses import dataclass
import os
import traceback

from PySide6.QtCore import QObject, Signal, QThread

from slicead.app.thread_lifecycle import log_thread_event, stop_qthread
from slicead.data.library_repository import LibraryRepository
from slicead.domain.models import OcrSettings
from slicead.infrastructure.deskew_engine import DeskewEngine
from slicead.infrastructure.ocr_engine import OcrEngine


@dataclass(frozen=True)
class _QueuedTask:
    filepath: str
    kind: str = "ocr"


class DeskewTask(QThread):
    progress = Signal(int, int)
    status = Signal(str)
    finished = Signal(bool, str, str)  # success, msg, output_path

    def __init__(self, filepath: str, settings: OcrSettings, output_path: str | None = None):
        super().__init__()
        self.filepath = filepath
        self.engine = DeskewEngine(settings)
        self.requested_output_path = str(output_path or "").strip() or None

    def cancel(self):
        self.engine.cancel()

    def pause(self):
        self.engine.pause()

    def resume(self):
        self.engine.resume()

    def run(self):
        try:
            success, msg, out_path = self.engine.execute(
                self.filepath,
                on_progress=lambda c, t: self.progress.emit(c, t),
                on_status=lambda s: self.status.emit(s),
                output_path=self.requested_output_path,
            )
        except Exception as exc:
            traceback.print_exc()
            success, msg, out_path = False, f"倾斜校正线程异常: {exc}", ""
        self.finished.emit(success, msg, out_path)


class OcrTask(QThread):
    progress = Signal(int, int)
    status = Signal(str)
    finished = Signal(bool, str, str)  # success, msg, output_path
    estimate = Signal(str)
    warning = Signal(str, str)

    def __init__(self, filepath: str, settings: OcrSettings, output_path: str | None = None):
        super().__init__()
        self.filepath = filepath
        self.engine = OcrEngine(settings)
        self.output_path = None
        self.requested_output_path = str(output_path or "").strip() or None

    def cancel(self):
        self.engine.cancel()

    def pause(self):
        self.engine.pause()

    def resume(self):
        self.engine.resume()

    def run(self):
        try:
            success, msg, out_path = self.engine.execute(
                self.filepath,
                on_progress=lambda c, t: self.progress.emit(c, t),
                on_status=lambda s: self.status.emit(s),
                on_estimate=lambda e: self.estimate.emit(e),
                on_warning=lambda t, m: self.warning.emit(t, m),
                output_path=self.requested_output_path,
            )
        except Exception as exc:
            traceback.print_exc()
            success, msg, out_path = False, f"OCR 线程异常: {exc}", ""
        self.finished.emit(success, msg, out_path)


class OcrService(QObject):
    """
    应用层服务：管理 OCR 与手动倾斜校正任务。

    两类任务共享一个串行队列。倾斜校正不再由 OCR 设置自动触发，
    需要 UI 显式调用 start_deskew_task。
    """

    progress = Signal(str, int, int)  # file, curr, total
    status = Signal(str, str)  # file, msg
    finished = Signal(bool, str, str, str)  # success, msg, old, new
    estimate = Signal(str, str)  # file, msg
    warning = Signal(str, str)  # title, msg
    queueChanged = Signal(int)
    stageChanged = Signal(str, str)  # file, stage: deskew | ocr
    ocr_confirmation_signal = Signal(str, str, str)  # Stub for compatibility

    def __init__(self, repository: LibraryRepository):
        super().__init__()
        self.repository = repository
        self.current_task: DeskewTask | OcrTask | None = None
        self.current_file: str | None = None
        self.current_stage = ""
        self.last_finished_stage = ""
        self._current_settings: OcrSettings | None = None
        self._ocr_input_file = ""
        self._intermediate_file = ""
        self._pending: deque[_QueuedTask] = deque()

    def is_running(self):
        return self.current_task is not None and self.current_task.isRunning()

    def queued_count(self):
        return len(self._pending)

    def is_queued(self, filepath):
        return self.is_ocr_queued(filepath)

    def is_ocr_queued(self, filepath):
        return self._has_pending_task(filepath, "ocr")

    def is_deskew_queued(self, filepath):
        return self._has_pending_task(filepath, "deskew")

    def is_ocr_active_or_queued(self, filepath):
        return self._is_current_task(filepath, "ocr") or self.is_ocr_queued(filepath)

    def is_deskew_active_or_queued(self, filepath):
        return self._is_current_task(filepath, "deskew") or self.is_deskew_queued(filepath)

    def start_task(self, filepath):
        clean_path = str(filepath or "").strip()
        if not clean_path:
            return False

        if self._is_current_task(clean_path, "ocr") or self.is_ocr_queued(clean_path):
            return False

        item = _QueuedTask(clean_path, "ocr")
        if self.current_task is not None:
            self._pending.append(item)
            self.queueChanged.emit(len(self._pending))
            return True

        self._start_task_now(item)
        return True

    def start_deskew_task(self, filepath):
        clean_path = str(filepath or "").strip()
        if not clean_path:
            return False

        if self._is_current_task(clean_path, "deskew") or self.is_deskew_queued(clean_path):
            return False

        item = _QueuedTask(clean_path, "deskew")
        if self.current_task is None:
            self._start_task_now(item)
            return True

        if self._is_current_task(clean_path, "ocr"):
            self._pending.appendleft(item)
            self.queueChanged.emit(len(self._pending))
            return True

        for index, pending in enumerate(self._pending):
            if pending.kind == "ocr" and self._same_path(pending.filepath, clean_path):
                self._pending.insert(index + 1, item)
                self.queueChanged.emit(len(self._pending))
                return True

        self._pending.append(item)
        self.queueChanged.emit(len(self._pending))
        return True

    def stop_task(self):
        if self._pending:
            self._pending.clear()
            self.queueChanged.emit(0)

        task = self.current_task
        if task is None:
            return

        thread_name = f"{self.current_stage or 'ocr'}-task-thread"
        stop_qthread(
            self,
            task,
            name=thread_name,
            request_stop=task.cancel,
            wait_ms=8000,
            terminate_wait_ms=1500,
            allow_terminate=True,
        )
        try:
            task.deleteLater()
        except RuntimeError:
            pass

        self.current_task = None
        self.current_file = None
        self.current_stage = ""
        self._current_settings = None
        self._ocr_input_file = ""
        self._cleanup_intermediate_file()

    def pause_task(self):
        task = self.current_task
        if task is not None and task.isRunning():
            task.pause()

    def resume_task(self):
        task = self.current_task
        if task is not None and task.isRunning():
            task.resume()

    def is_paused(self):
        task = self.current_task
        engine = getattr(task, "engine", None)
        is_paused = getattr(engine, "is_paused", None)
        return bool(task is not None and callable(is_paused) and is_paused())

    def set_user_decision(self, decision):
        # Stub: Current engine does not pause for decisions.
        pass

    def _same_path(self, left: str, right: str) -> bool:
        left = str(left or "").strip()
        right = str(right or "").strip()
        if not left or not right:
            return False
        try:
            return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right))
        except Exception:
            return left == right

    def _is_current_task(self, filepath: str, kind: str) -> bool:
        return bool(
            self.current_task is not None
            and self.current_stage == str(kind or "")
            and self._same_path(self.current_file or "", filepath)
        )

    def _has_pending_task(self, filepath: str, kind: str) -> bool:
        clean_path = str(filepath or "").strip()
        clean_kind = str(kind or "").strip()
        if not clean_path or not clean_kind:
            return False
        return any(
            item.kind == clean_kind and self._same_path(item.filepath, clean_path)
            for item in self._pending
        )

    def _start_task_now(self, item):
        if not isinstance(item, _QueuedTask):
            item = _QueuedTask(str(item or ""), "ocr")

        filepath = item.filepath
        self.current_file = filepath
        settings = self.repository.get_ocr_settings()
        self._current_settings = settings
        self._ocr_input_file = filepath
        self._intermediate_file = ""

        if item.kind == "deskew":
            self._start_deskew_task(filepath, settings)
            return

        self._start_ocr_task(filepath, settings, output_path=self._structural_output_path(filepath))

    def _structural_output_path(self, filepath: str) -> str:
        base, ext = os.path.splitext(str(filepath or ""))
        if not base:
            return ""
        return f"{base}_structural{ext}"

    def _set_stage(self, stage: str):
        self.current_stage = str(stage or "")
        if self.current_file:
            self.stageChanged.emit(self.current_file, self.current_stage)

    def _start_deskew_task(self, filepath: str, settings: OcrSettings):
        self._set_stage("deskew")

        self.current_task = DeskewTask(filepath, settings)
        self.current_task.setObjectName("deskew-task")
        deskew_task_ident = hex(id(self.current_task))
        self.current_task.destroyed.connect(
            lambda ident=deskew_task_ident: print(f"[Thread] deskew-task-thread destroyed @{ident}")
        )
        log_thread_event(self, "create", self.current_task, name="deskew-task-thread")
        self.current_task.progress.connect(self._on_worker_progress)
        self.current_task.status.connect(self._on_worker_status)
        self.current_task.finished.connect(self._on_deskew_finished)
        self.current_task.start()
        log_thread_event(self, "start", self.current_task, name="deskew-task-thread")

    def _start_ocr_task(self, filepath: str, settings: OcrSettings, output_path: str | None = None):
        self._ocr_input_file = filepath
        self._set_stage("ocr")

        self.current_task = OcrTask(filepath, settings, output_path=output_path)
        self.current_task.setObjectName("ocr-task")
        ocr_task_ident = hex(id(self.current_task))
        self.current_task.destroyed.connect(
            lambda ident=ocr_task_ident: print(f"[Thread] ocr-task-thread destroyed @{ident}")
        )
        log_thread_event(self, "create", self.current_task, name="ocr-task-thread")
        self.current_task.progress.connect(self._on_worker_progress)
        self.current_task.status.connect(self._on_worker_status)
        self.current_task.finished.connect(self._on_worker_finished)
        self.current_task.estimate.connect(self._on_worker_estimate)
        self.current_task.warning.connect(self._on_worker_warning)

        self.current_task.start()
        log_thread_event(self, "start", self.current_task, name="ocr-task-thread")

    def _start_next_pending(self):
        if not self._pending:
            return
        next_item = self._pending.popleft()
        self.queueChanged.emit(len(self._pending))
        self._start_task_now(next_item)

    def _replace_pending_deskew_path(self, old_path: str, new_path: str):
        if not old_path or not new_path:
            return
        updated = deque()
        replaced = False
        for item in self._pending:
            if item.kind == "deskew" and self._same_path(item.filepath, old_path):
                updated.append(_QueuedTask(str(new_path), "deskew"))
                replaced = True
            else:
                updated.append(item)
        if replaced:
            self._pending = updated

    def _drop_pending_deskew_for_path(self, filepath: str):
        before = len(self._pending)
        self._pending = deque(
            item
            for item in self._pending
            if not (item.kind == "deskew" and self._same_path(item.filepath, filepath))
        )
        if len(self._pending) != before:
            self.queueChanged.emit(len(self._pending))

    # --- Internal Slots ---

    def _on_worker_progress(self, current, total):
        if self.current_file:
            self.progress.emit(self.current_file, current, total)

    def _on_worker_status(self, text):
        if self.current_file:
            self.status.emit(self.current_file, text)

    def _on_worker_estimate(self, time_str):
        if self.current_file:
            self.estimate.emit(self.current_file, time_str)

    def _on_worker_warning(self, title, msg):
        self.warning.emit(title, msg)

    def _cleanup_intermediate_file(self):
        path = str(self._intermediate_file or "").strip()
        self._intermediate_file = ""
        if not path:
            return
        try:
            original = os.path.normcase(os.path.abspath(str(self.current_file or "")))
            candidate = os.path.normcase(os.path.abspath(path))
            ocr_input = os.path.normcase(os.path.abspath(str(self._ocr_input_file or "")))
        except Exception:
            original = str(self.current_file or "")
            candidate = path
            ocr_input = str(self._ocr_input_file or "")
        if not candidate or candidate == original:
            return
        if ocr_input and candidate != ocr_input:
            return
        try:
            if os.path.isfile(path):
                os.remove(path)
        except Exception:
            pass

    def _on_deskew_finished(self, success, msg, output_path):
        if self.current_task is not None:
            log_thread_event(self, "finished", self.current_task, name="deskew-task-thread")
            try:
                self.current_task.deleteLater()
            except RuntimeError:
                pass

        old_path = str(self.current_file or "")
        self.current_task = None
        self.current_file = None
        self.current_stage = ""
        self._current_settings = None
        self._ocr_input_file = ""
        self.last_finished_stage = "deskew"
        self.finished.emit(bool(success), msg, old_path, str(output_path or "") if success else "")
        self._start_next_pending()

    def _on_worker_finished(self, success, msg, output_path):
        if self.current_task is not None:
            log_thread_event(self, "finished", self.current_task, name="ocr-task-thread")
            try:
                self.current_task.deleteLater()
            except RuntimeError:
                pass

        old_path = str(self.current_file or "")
        self._cleanup_intermediate_file()
        self.current_task = None
        self.current_file = None
        self.current_stage = ""
        self._current_settings = None
        self._ocr_input_file = ""
        if success and output_path:
            self._replace_pending_deskew_path(old_path, output_path)
        else:
            self._drop_pending_deskew_for_path(old_path)
        self.last_finished_stage = "ocr"
        self.finished.emit(success, msg, old_path, output_path)
        self._start_next_pending()
