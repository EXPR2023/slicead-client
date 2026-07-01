from __future__ import annotations

import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDockWidget,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)


def _ensure_project_root_on_sys_path() -> None:
    current_file = Path(__file__).resolve()
    for parent in current_file.parents:
        if (parent / "slicead").is_dir():
            parent_str = str(parent)
            if parent_str not in sys.path:
                sys.path.insert(0, parent_str)
            return


_ensure_project_root_on_sys_path()


from slicead.ui.llm_explain_dialog import LlmChatPanel


DEMO_FILEPATH = "D:/demo/sidebar-overflow-demo.pdf"


def _build_demo_session() -> dict[str, list[dict[str, str]]]:
    system_prompt = (
        "你是演示模型。请解释用户问题并尽量给出可执行步骤。"
        "当前仅用于 UI 宽度与换行复现，不连接真实模型。"
    )
    long_assistant = (
        "这是用于复现右边栏溢出的长段落。它刻意包含较长的连续句子、编号步骤、"
        "以及在窄宽度下容易形成行宽压力的说明文本。"
        "当面板首次展开、功能区切换、或停靠区宽度变化时，如果气泡宽度没有同步刷新，"
        "就会出现历史 assistant 文本保持旧宽度而显示拥挤或溢出的现象。\n\n"
        "1. 先展开右栏观察历史消息。\n"
        "2. 手动拖拽右栏宽度，观察是否立刻恢复换行。\n"
        "3. 再切换功能区展开/收起，确认是否再次出现不匹配。\n"
        "4. 收起再展开右栏，检查历史消息是否重新锁到旧宽度。\n\n"
        "附加长链接示例: https://example.com/this/is/a/very/long/path/for/layout/reflow/check"
    )
    long_assistant_2 = (
        "继续补充一段超长内容用于稳定复现。"
        "如果你看到某条消息在未拉伸时行宽明显偏窄，而拉伸后恢复正常，"
        "通常表示首帧宽度采样点与后续布局稳定点不一致。\n\n"
        "- 现象A: 首次展开即拥挤。\n"
        "- 现象B: 拉伸后恢复。\n"
        "- 现象C: 功能区切换后再次拥挤。\n"
        "- 现象D: 重新展开后重复出现。"
    )

    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    display_messages: list[dict[str, str]] = []
    for idx in range(1, 7):
        user_text = f"第{idx}轮问题：请解释右侧栏文本为什么会溢出？"
        assistant_text = long_assistant if idx % 2 else long_assistant_2
        messages.append({"role": "user", "content": user_text})
        messages.append({"role": "assistant", "content": assistant_text})
        display_messages.append({"role": "user", "content": user_text})
        display_messages.append({"role": "assistant", "content": assistant_text})
    return {"messages": messages, "display_messages": display_messages}


class _HarnessRepository:
    def __init__(self):
        self._style_settings = SimpleNamespace(
            ai_chat_settings_panel_open=True,
            background_color="#1e2127",
            text_color="#d1d5db",
            secondary_color="#2b2d31",
        )
        self._llm_settings = SimpleNamespace(
            review_results_csv_path="",
            conversation_default_mode="default",
        )
        self._books = {
            DEMO_FILEPATH: SimpleNamespace(
                book_id="demo-book",
                custom_title="右栏溢出复现样本",
                related_book_ids=[],
            )
        }

    def get_style_settings(self):
        return self._style_settings

    def save_style_settings(self, settings):
        self._style_settings = settings

    def get_llm_settings(self):
        return self._llm_settings

    def save_llm_settings(self, settings):
        self._llm_settings = settings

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


class _HarnessService:
    def __init__(self):
        self.repository = _HarnessRepository()
        self._sessions: dict[str, dict[str, list[dict[str, str]]]] = {DEMO_FILEPATH: _build_demo_session()}
        self._history: dict[str, list[dict[str, Any]]] = {}

    def get_chat_session_key(self, filepath: str) -> str:
        return str(filepath or "")

    def build_system_prompt(self, selected_text: str, context_payload: dict[str, Any]) -> str:
        _ = selected_text
        page = context_payload.get("current_page", "?")
        return f"system-page={page}"

    def build_user_prompt(self, question: str | None = None) -> str:
        return str(question or "解释当前文本")

    def record_user_question(self, _question: str):
        return

    def request_explanation(self, _messages, filepath=None, progress_callback=None, continuation_callback=None, context_payload=None):
        _ = filepath
        _ = progress_callback
        _ = continuation_callback
        _ = context_payload
        return True, "演示环境不发起真实请求。", [], [], ""

    def prepare_conversation_context(self, _messages, payload: dict[str, Any], pending_user_text: str = "") -> dict[str, Any]:
        _ = pending_user_text
        return dict(payload or {})

    def load_book_chat_session(self, filepath: str | None):
        clean = str(filepath or "")
        session = self._sessions.get(clean, {"messages": [], "display_messages": []})
        return {
            "history": [dict(item) for item in self._history.get(clean, [])],
            "messages": [dict(item) for item in session.get("messages", [])],
            "display_messages": [dict(item) for item in session.get("display_messages", [])],
        }

    def save_book_chat_session(self, filepath: str | None, messages, display_messages):
        clean = str(filepath or "")
        self._sessions[clean] = {
            "messages": [dict(item) for item in messages if isinstance(item, dict)],
            "display_messages": [dict(item) for item in display_messages if isinstance(item, dict)],
        }

    def clear_book_chat_session(self, filepath: str | None):
        self._sessions[str(filepath or "")] = {"messages": [], "display_messages": []}

    def list_book_chat_session_history(self, filepath: str | None):
        return [dict(item) for item in self._history.get(str(filepath or ""), [])]

    def archive_book_chat_session(
        self,
        filepath: str | None,
        messages=None,
        display_messages=None,
        title: str = "",
        session_id: str = "",
        conversation_mode: str = "default",
    ):
        clean = str(filepath or "")
        source_messages = [dict(item) for item in (messages or []) if isinstance(item, dict)]
        source_display_messages = [dict(item) for item in (display_messages or []) if isinstance(item, dict)]
        if not source_messages and not source_display_messages:
            return {}
        history_list = self._history.setdefault(clean, [])
        payload = {
            "session_id": str(session_id or "").strip() or f"session-{len(history_list) + 1}",
            "title": str(title or "未命名会话"),
            "conversation_mode": str(conversation_mode or "default"),
            "updated_at": float(time.time()),
            "messages": source_messages,
            "display_messages": source_display_messages,
        }
        history_list.insert(0, payload)
        self.clear_book_chat_session(clean)
        return dict(payload)

    def restore_book_chat_session_from_history(self, filepath: str | None, session_id: str):
        clean = str(filepath or "")
        for item in self._history.get(clean, []):
            if str(item.get("session_id", "")) != str(session_id):
                continue
            restored_messages = [dict(row) for row in item.get("messages", []) if isinstance(row, dict)]
            restored_display = [dict(row) for row in item.get("display_messages", []) if isinstance(row, dict)]
            self._sessions[clean] = {
                "messages": restored_messages,
                "display_messages": restored_display,
            }
            return {
                "history": [dict(entry) for entry in self._history.get(clean, [])],
                "messages": restored_messages,
                "display_messages": restored_display,
            }
        return {"history": [dict(entry) for entry in self._history.get(clean, [])], "messages": [], "display_messages": []}

    def delete_book_chat_session_history_item(self, filepath: str | None, session_id: str):
        clean = str(filepath or "")
        items = self._history.get(clean, [])
        before = len(items)
        self._history[clean] = [item for item in items if str(item.get("session_id", "")) != str(session_id)]
        return len(self._history[clean]) != before

    def get_review_state(self, filepath: str, max_queue_items: int = 12, rebuild_if_empty: bool = True):
        _ = filepath
        _ = max_queue_items
        _ = rebuild_if_empty
        return {"queue": [], "current_index": 0, "active_item_id": "", "completed_item_ids": []}

    def get_question_candidates(self, filepath: str, max_items: int = 8):
        _ = filepath
        _ = max_items
        return []

    def save_review_state(self, filepath: str, review_state: dict, history_item: dict | None = None):
        _ = filepath
        _ = history_item
        return dict(review_state or {})


class SidebarOverflowHarness(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("LLM 右栏溢出复现器")
        self.resize(1580, 920)

        self.pdf_filepath = DEMO_FILEPATH
        self._current_page = 12
        self.service = _HarnessService()

        root = QWidget(self)
        self.setCentralWidget(root)
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(12, 12, 12, 12)
        root_layout.setSpacing(10)

        tip = QLabel(
            "启动默认收起右栏，按 Ctrl+E 可展开。可点击按钮执行 自动复现序列。"
            "日志会输出每一步的聊天容器宽度与 assistant 气泡疑似溢出统计。"
        )
        tip.setWordWrap(True)
        root_layout.addWidget(tip)

        control_row = QHBoxLayout()
        control_row.setSpacing(8)
        root_layout.addLayout(control_row)

        self.btn_toggle_dock = QPushButton("切换右栏 (Ctrl+E)")
        self.btn_toggle_dock.clicked.connect(self.toggle_dock)
        control_row.addWidget(self.btn_toggle_dock)

        self.btn_toggle_workspace = QPushButton("切换功能区")
        self.btn_toggle_workspace.clicked.connect(self.toggle_workspace_panel)
        control_row.addWidget(self.btn_toggle_workspace)

        self.btn_widen = QPushButton("侧栏+120")
        self.btn_widen.clicked.connect(lambda: self.resize_right_dock(120))
        control_row.addWidget(self.btn_widen)

        self.btn_narrow = QPushButton("侧栏-120")
        self.btn_narrow.clicked.connect(lambda: self.resize_right_dock(-120))
        control_row.addWidget(self.btn_narrow)

        self.btn_reload = QPushButton("重载历史消息")
        self.btn_reload.clicked.connect(self.reload_history_messages)
        control_row.addWidget(self.btn_reload)

        self.btn_metrics = QPushButton("记录当前指标")
        self.btn_metrics.clicked.connect(lambda: self.log_metrics("manual"))
        control_row.addWidget(self.btn_metrics)

        self.btn_repro = QPushButton("自动复现序列")
        self.btn_repro.clicked.connect(self.run_repro_sequence)
        control_row.addWidget(self.btn_repro)

        control_row.addStretch(1)

        self.logs = QPlainTextEdit(self)
        self.logs.setReadOnly(True)
        root_layout.addWidget(self.logs, 1)

        self._ai_chat_dock = QDockWidget("AI 右边栏", self)
        self._ai_chat_dock.setObjectName("HarnessAiChatDock")
        self._ai_chat_dock.setAllowedAreas(Qt.DockWidgetArea.RightDockWidgetArea)
        self._ai_chat_dock.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetMovable
            | QDockWidget.DockWidgetFeature.DockWidgetFloatable
        )
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self._ai_chat_dock)

        self.chat_panel = LlmChatPanel(
            self,
            self.service,
            selected_text="",
            context_payload={"filepath": DEMO_FILEPATH, "current_page": self._current_page, "page_count": 180},
            host_window=self,
        )
        self.chat_panel.set_presentation_mode("sidebar")
        self._ai_chat_dock.setWidget(self.chat_panel)
        self._ai_chat_dock.visibilityChanged.connect(self._on_dock_visibility_changed)

        self._shortcut_toggle = QShortcut(QKeySequence("Ctrl+E"), self)
        self._shortcut_toggle.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self._shortcut_toggle.activated.connect(self.toggle_dock)

        self._initial_dock_width = 260
        self.reload_history_messages()
        self._ai_chat_dock.hide()
        QTimer.singleShot(200, lambda: self.log_metrics("startup-collapsed"))

    def get_page_number_standard_context(self):
        return {
            "page_number_standard": "physical",
            "logical_start_physical": 1,
            "logical_start_source": "default",
            "current_page_physical": int(self._current_page),
            "current_page_display": int(self._current_page),
            "total_pages_physical": 180,
            "total_pages_display": 180,
        }

    def _append_log(self, text: str):
        timestamp = time.strftime("%H:%M:%S")
        self.logs.appendPlainText(f"[{timestamp}] {text}")

    def _on_dock_visibility_changed(self, visible: bool):
        state = "展开" if visible else "收起"
        self._append_log(f"右栏{state}")
        if visible:
            self.chat_panel._queue_chat_width_refresh()
            QTimer.singleShot(180, lambda: self.log_metrics("dock-visible"))

    def toggle_dock(self):
        if self._ai_chat_dock.isVisible():
            self._ai_chat_dock.hide()
        else:
            self._ai_chat_dock.show()
            QTimer.singleShot(
                0,
                lambda: self.resizeDocks(
                    [self._ai_chat_dock],
                    [int(self._initial_dock_width)],
                    Qt.Orientation.Horizontal,
                ),
            )
            self.chat_panel._queue_chat_width_refresh()

    def toggle_workspace_panel(self):
        self.chat_panel._on_toggle_workspace_panel_clicked()
        self.chat_panel._queue_chat_width_refresh()
        QTimer.singleShot(180, lambda: self.log_metrics("toggle-workspace"))

    def resize_right_dock(self, delta: int):
        target = max(280, self._ai_chat_dock.width() + int(delta))
        self.resizeDocks([self._ai_chat_dock], [target], Qt.Orientation.Horizontal)
        self.chat_panel._queue_chat_width_refresh()
        QTimer.singleShot(200, lambda: self.log_metrics(f"resize-dock:{target}"))

    def reload_history_messages(self):
        self.chat_panel.set_context(
            "",
            {
                "filepath": DEMO_FILEPATH,
                "current_page": int(self._current_page),
                "current_page_physical": int(self._current_page),
                "page_count": 180,
                "page_number_standard": "physical",
            },
        )
        self.chat_panel._queue_chat_width_refresh()
        QTimer.singleShot(220, lambda: self.log_metrics("reload-history"))

    def _collect_overflow_stats(self) -> dict[str, Any]:
        assistant_total = 0
        assistant_overflow = 0
        max_over = 0.0
        for bubble in self.chat_panel.chat_container.findChildren(QTextBrowser):
            if str(bubble.property("chat_role") or "").strip().lower() != "assistant":
                continue
            assistant_total += 1
            viewport_width = float(max(1, bubble.viewport().width()))
            doc_width = float(bubble.document().size().width())
            overflow_delta = max(0.0, doc_width - viewport_width)
            if overflow_delta > 1.0:
                assistant_overflow += 1
                max_over = max(max_over, overflow_delta)

        sizes = self.chat_panel.content_splitter.sizes()
        return {
            "panel_w": int(self.chat_panel.width()),
            "scroll_w": int(self.chat_panel.chat_scroll.width()),
            "viewport_w": int(self.chat_panel.chat_scroll.viewport().width()),
            "split": [int(v) for v in sizes],
            "workspace_visible": bool(self.chat_panel.workspace_panel.isVisible()),
            "assistant_total": int(assistant_total),
            "assistant_overflow": int(assistant_overflow),
            "max_overflow_px": round(max_over, 2),
        }

    def log_metrics(self, tag: str):
        stats = self._collect_overflow_stats()
        self._append_log(
            (
                f"{tag} | panel={stats['panel_w']} scroll={stats['scroll_w']} viewport={stats['viewport_w']} "
                f"split={stats['split']} workspace={stats['workspace_visible']} "
                f"assistant_overflow={stats['assistant_overflow']}/{stats['assistant_total']} "
                f"max_overflow_px={stats['max_overflow_px']}"
            )
        )

    def run_repro_sequence(self):
        steps: list[tuple[str, Any]] = [
            ("确保右栏展开", lambda: self._ai_chat_dock.show()),
            ("收起功能区", self.toggle_workspace_panel),
            ("拉窄右栏", lambda: self.resize_right_dock(-180)),
            ("展开功能区", self.toggle_workspace_panel),
            ("拉宽右栏", lambda: self.resize_right_dock(220)),
            ("收起右栏", lambda: self._ai_chat_dock.hide()),
            ("再次展开右栏", lambda: self._ai_chat_dock.show()),
            ("重载历史消息", self.reload_history_messages),
            ("记录最终指标", lambda: self.log_metrics("repro-final")),
        ]

        def _run(index: int):
            if index >= len(steps):
                self._append_log("自动复现序列完成")
                return
            title, action = steps[index]
            self._append_log(f"执行: {title}")
            action()
            QTimer.singleShot(340, lambda: _run(index + 1))

        _run(0)


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    win = SidebarOverflowHarness()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
