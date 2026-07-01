from collections import deque
from enum import StrEnum
import time
from typing import Optional

from PySide6.QtCore import QObject, QThread, Signal

from slicead.app.thread_lifecycle import log_thread_event, stop_qthread
from slicead.application.knowledge.vector_index_service import VectorIndexService
from slicead.data.library_repository import LibraryRepository


class RagTaskState(StrEnum):
    IDLE = "idle"
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    CANCELLING = "cancelling"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class RagIndexTask(QThread):
    progress = Signal(str, int, int)  # filepath, current, total
    status = Signal(str, str)  # filepath, message
    finished = Signal(bool, str, str, dict)  # success, message, filepath, payload

    def __init__(self, vector_service: VectorIndexService, filepath: str, mode: str):
        super().__init__()
        self.vector_service = vector_service
        self.filepath = str(filepath or "")
        self.mode = str(mode or "index")
        self._cancel_requested = False
        self._paused = False

    def cancel(self):
        self._cancel_requested = True

    def pause(self):
        self._paused = True

    def resume(self):
        self._paused = False

    def is_paused(self) -> bool:
        return bool(self._paused)

    def _is_cancelled(self) -> bool:
        return self._cancel_requested or self.isInterruptionRequested()

    def _wait_if_paused(self):
        while self._paused and (not self._is_cancelled()):
            time.sleep(0.1)
        if self._is_cancelled():
            raise RuntimeError("向量化任务已取消")

    def run(self):
        try:
            payload = self.vector_service.index_book(
                self.filepath,
                mode=self.mode,
                progress_callback=lambda c, t: self.progress.emit(self.filepath, c, t),
                status_callback=lambda msg: self.status.emit(self.filepath, msg),
                cancel_callback=self._is_cancelled,
                wait_callback=self._wait_if_paused,
            )
            self.finished.emit(True, "向量索引完成", self.filepath, dict(payload or {}))
        except Exception as exc:
            self.finished.emit(False, str(exc), self.filepath, {})


class RagService(QObject):
    progress = Signal(str, int, int)
    status = Signal(str, str)
    finished = Signal(bool, str, str, dict)
    queueChanged = Signal(int)
    stateChanged = Signal(str, str, str)  # state, filepath, mode

    def __init__(self, repository: LibraryRepository, *, indexing_enabled: bool = True):
        super().__init__()
        self.repository = repository
        self.vector_service = VectorIndexService(repository)
        self.indexing_enabled = bool(indexing_enabled)
        self._pending: deque[tuple[str, str]] = deque()
        self._current_task: Optional[RagIndexTask] = None
        self._state = RagTaskState.IDLE
        self._active_filepath = ""
        self._active_mode = ""

    def _set_state(self, state: RagTaskState, filepath: str = "", mode: str = ""):
        next_file = str(filepath or self._active_filepath or "")
        next_mode = str(mode or self._active_mode or "")
        if (
            self._state == state
            and self._active_filepath == next_file
            and self._active_mode == next_mode
        ):
            return
        self._state = state
        self._active_filepath = next_file
        self._active_mode = next_mode
        self.stateChanged.emit(str(state), self._active_filepath, self._active_mode)

    def get_state(self) -> str:
        return str(self._state)

    def is_running(self) -> bool:
        return self._current_task is not None and self._current_task.isRunning()

    def can_index(self) -> bool:
        return bool(self.indexing_enabled)

    def enqueue_index(self, filepath: str, mode: str = "index") -> bool:
        if not self.can_index():
            self.status.emit(str(filepath or ""), "褰撳墠鐗堟湰涓嶆敮鎸佹湰鏈哄垱寤哄悜閲忕储寮曪紝鍙鍏ュ凡鏈夊悜閲忓簱鐢ㄤ簬妫€绱€")
            return False

        clean_path = str(filepath or "").strip()
        if not clean_path:
            return False

        task_mode = str(mode or "index").strip().lower()
        if task_mode not in {"index", "rebuild"}:
            task_mode = "index"

        if self._current_task is not None and self._current_task.filepath == clean_path:
            return False

        self._pending.append((clean_path, task_mode))
        if not self.is_running():
            self._set_state(RagTaskState.QUEUED, clean_path, task_mode)
        else:
            self.status.emit(clean_path, "已加入向量化队列")
        self.queueChanged.emit(len(self._pending))
        if not self.is_running():
            self._start_next_task()
        return True

    def _start_next_task(self):
        if not self._pending:
            self._current_task = None
            self._set_state(RagTaskState.IDLE, "", "")
            self.queueChanged.emit(0)
            return

        filepath, mode = self._pending.popleft()
        self.queueChanged.emit(len(self._pending))

        task = RagIndexTask(self.vector_service, filepath, mode)
        task.setObjectName("rag-index-task")
        log_thread_event(self, "create", task, name="rag-index-task")

        task.progress.connect(self.progress.emit)
        task.status.connect(self.status.emit)
        task.finished.connect(self._on_task_finished)
        task.finished.connect(task.deleteLater)
        self._set_state(RagTaskState.RUNNING, filepath, mode)
        task.start()
        log_thread_event(self, "start", task, name="rag-index-task")
        self._current_task = task

    def _on_task_finished(self, success: bool, message: str, filepath: str, payload: dict):
        task = self._current_task
        mode = str(task.mode if task is not None else self._active_mode or "")
        if task is not None:
            log_thread_event(self, "finished", task, name="rag-index-task")

        message_text = str(message or "")
        if success:
            self._set_state(RagTaskState.SUCCEEDED, filepath, mode)
        else:
            lowered = message_text.lower()
            if "取消" in message_text or "cancel" in lowered:
                self._set_state(RagTaskState.CANCELLED, filepath, mode)
            else:
                self._set_state(RagTaskState.FAILED, filepath, mode)

        self._current_task = None
        self.finished.emit(bool(success), message_text, str(filepath or ""), dict(payload or {}))
        self._start_next_task()

    def stop_all(self):
        self._pending.clear()
        self.queueChanged.emit(0)

        task = self._current_task
        if task is None:
            self._set_state(RagTaskState.CANCELLED, self._active_filepath, self._active_mode)
            self._set_state(RagTaskState.IDLE, "", "")
            return

        self._set_state(RagTaskState.CANCELLING, task.filepath, task.mode)

        stop_qthread(
            self,
            task,
            name="rag-index-task",
            request_stop=task.cancel,
            wait_ms=8000,
            terminate_wait_ms=1200,
            allow_terminate=True,
        )
        try:
            task.deleteLater()
        except RuntimeError:
            pass
        self._current_task = None
        self._set_state(RagTaskState.CANCELLED, task.filepath, task.mode)
        self._set_state(RagTaskState.IDLE, "", "")

    def stop_task(self):
        self.stop_all()

    def pause_task(self):
        task = self._current_task
        if task is None or (not task.isRunning()):
            return
        task.pause()
        self._set_state(RagTaskState.PAUSED, task.filepath, task.mode)
        self.status.emit(task.filepath, "已暂停")

    def resume_task(self):
        task = self._current_task
        if task is None or (not task.isRunning()):
            return
        task.resume()
        self._set_state(RagTaskState.RUNNING, task.filepath, task.mode)
        self.status.emit(task.filepath, "继续执行中...")

    def is_paused(self) -> bool:
        task = self._current_task
        return bool(task is not None and task.isRunning() and task.is_paused())

    def delete_book_index(self, filepath: str) -> bool:
        return self.vector_service.delete_book_index(filepath)

    def get_book_vector_dir(self, filepath: str) -> str:
        return self.vector_service.get_book_vector_dir(filepath)

    def import_existing_vector_libraries(self, vector_dirs: list[str]) -> dict:
        return self.vector_service.import_existing_vector_libraries(vector_dirs)

    def export_book_index_archive(self, filepath: str, max_bytes: int = 64 * 1024 * 1024) -> dict | None:
        return self.vector_service.export_book_index_archive(filepath, max_bytes=max_bytes)

    def import_book_index_archive(self, filepath: str, archive: dict) -> bool:
        return self.vector_service.import_book_index_archive(filepath, archive)
