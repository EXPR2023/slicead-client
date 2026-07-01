import re
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


def _status_label(status: str) -> str:
    return {
        "draft": "草稿",
        "initializing": "初始化中",
        "needs_confirmation": "待确认",
        "active": "已启用",
        "stale": "需重新确认",
        "disabled": "已停用",
        "archived": "已归档",
    }.get(str(status or "").strip(), str(status or "未知"))


def _mastery_label(record) -> str:
    if record is None:
        return "未评估"
    status = {
        "unknown": "未评估",
        "weak": "薄弱",
        "normal": "一般",
        "strong": "熟练",
    }.get(str(getattr(record, "status", "") or ""), str(getattr(record, "status", "") or "未评估"))
    score = float(getattr(record, "score", 0.0) or 0.0)
    confidence = float(getattr(record, "confidence", 0.0) or 0.0)
    if str(getattr(record, "status", "") or "") == "unknown" and score <= 0:
        return status
    return f"{status} / {score * 100:.0f}% / 置信 {confidence * 100:.0f}%"


def _format_page_range(page_start, page_end) -> str:
    if page_start is None and page_end is None:
        return ""
    if page_end is None or page_end == page_start:
        return f"p.{page_start}"
    return f"p.{page_start}-{page_end}"


def _format_time(timestamp) -> str:
    try:
        value = float(timestamp or 0.0)
    except Exception:
        value = 0.0
    if value <= 0:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(value))


def _short_text(text, limit: int = 120) -> str:
    compact = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(compact) <= limit:
        return compact
    return compact[: max(0, limit - 3)] + "..."


def _table_item(text: str, data=None) -> QTableWidgetItem:
    item = QTableWidgetItem(str(text or ""))
    if data is not None:
        item.setData(Qt.ItemDataRole.UserRole, data)
    return item


class ExamModeDashboardDialog(QDialog):
    def __init__(self, view, filepath: str, parent=None):
        super().__init__(parent)
        self.view = view
        self.filepath = filepath
        self.service = view._exam_mode_service()
        self.book_id = view._book_id_for_path(filepath)
        self.book_title = view._book_title_for_path(filepath)
        self.profile_map = {}
        self.workbook_question_map = {}
        self._active_workbook_binding_count = 0
        self._last_anki_connectivity = None
        self._loading = False

        self.setWindowTitle("应试工作台")
        self.setMinimumSize(980, 640)
        self._build_ui()
        self.reload()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        header = QHBoxLayout()
        title_box = QVBoxLayout()
        self.title_label = QLabel(self.book_title)
        self.title_label.setStyleSheet("font-size: 15pt; font-weight: 700;")
        self.subtitle_label = QLabel("应试模式")
        self.subtitle_label.setStyleSheet("color: #6b7280;")
        title_box.addWidget(self.title_label)
        title_box.addWidget(self.subtitle_label)
        header.addLayout(title_box, 1)

        self.refresh_button = QPushButton("刷新")
        self.refresh_button.clicked.connect(self.reload)
        header.addWidget(self.refresh_button)
        root.addLayout(header)

        profile_row = QHBoxLayout()
        profile_row.addWidget(QLabel("考试档案"))
        self.profile_combo = QComboBox()
        self.profile_combo.currentIndexChanged.connect(self._on_profile_changed)
        profile_row.addWidget(self.profile_combo, 1)
        self.create_button = QPushButton("创建档案")
        self.create_button.clicked.connect(self._on_create_profile)
        self.create_button.hide()
        self.confirm_button = QPushButton("初始化/确认")
        self.confirm_button.clicked.connect(self._on_confirm_profile)
        self.confirm_button.hide()
        self.archive_button = QPushButton("归档档案")
        self.archive_button.clicked.connect(self._on_archive_profile)
        profile_row.addWidget(self.archive_button)
        self.bind_button = QPushButton("绑定习题分册")
        self.bind_button.clicked.connect(self._on_bind_workbook)
        self.bind_button.hide()
        root.addLayout(profile_row)

        self.summary_label = QLabel("")
        self.summary_label.setWordWrap(True)
        self.summary_label.setStyleSheet("padding: 8px; border: 1px solid #d1d5db; border-radius: 6px;")
        root.addWidget(self.summary_label)

        self.tabs = QTabWidget()
        self.chapter_table = QTableWidget(0, 6)
        self.chapter_table.setHorizontalHeaderLabels(["章节", "权重", "掌握度", "最近练习", "错题", "建议"])
        self.chapter_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.chapter_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.chapter_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.chapter_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.chapter_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.chapter_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.chapter_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.chapter_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.chapter_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.chapter_table.itemSelectionChanged.connect(self._update_action_state)
        self.tabs.addTab(self.chapter_table, "章节进度")

        tool_page = QFrame()
        tool_layout = QVBoxLayout(tool_page)
        self.tool_table = QTableWidget(0, 4)
        self.tool_table.setHorizontalHeaderLabels(["工具", "状态", "建议动作", "理由"])
        self.tool_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tool_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tool_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tool_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.tool_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tool_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tool_layout.addWidget(self.tool_table)
        self.binding_label = QLabel("")
        self.binding_label.setWordWrap(True)
        tool_layout.addWidget(self.binding_label)
        self.anki_connection_label = QLabel("Anki 连接状态：未验证。")
        self.anki_connection_label.setWordWrap(True)
        tool_layout.addWidget(self.anki_connection_label)
        self.tabs.addTab(tool_page, "反馈工具")

        history_page = QFrame()
        history_layout = QVBoxLayout(history_page)
        self.history_text = QTextEdit()
        self.history_text.setReadOnly(True)
        history_layout.addWidget(self.history_text)
        self.tabs.addTab(history_page, "近期记录")

        anki_page = QFrame()
        anki_layout = QVBoxLayout(anki_page)
        self.anki_run_table = QTableWidget(0, 7)
        self.anki_run_table.setHorizontalHeaderLabels(["状态", "章节", "目标", "已做", "正确率", "开始时间", "说明"])
        self.anki_run_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.anki_run_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.anki_run_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.anki_run_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.anki_run_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.anki_run_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.anki_run_table.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.anki_run_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.anki_run_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.anki_run_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.anki_run_table.itemSelectionChanged.connect(self._update_action_state)
        anki_layout.addWidget(self.anki_run_table)
        self.tabs.addTab(anki_page, "Anki 练习")

        workbook_page = QFrame()
        workbook_layout = QVBoxLayout(workbook_page)
        self.workbook_question_table = QTableWidget(0, 9)
        self.workbook_question_table.setHorizontalHeaderLabels(["章节", "题型", "类别", "题目", "答案", "评分点", "来源", "定位", "确认"])
        self.workbook_question_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.workbook_question_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.workbook_question_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.workbook_question_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.workbook_question_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.workbook_question_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.workbook_question_table.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self.workbook_question_table.horizontalHeader().setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        self.workbook_question_table.horizontalHeader().setSectionResizeMode(8, QHeaderView.ResizeMode.ResizeToContents)
        self.workbook_question_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.workbook_question_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.workbook_question_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.workbook_question_table.itemSelectionChanged.connect(self._update_action_state)
        workbook_layout.addWidget(self.workbook_question_table)
        self.tabs.addTab(workbook_page, "习题索引")

        strategy_page = QFrame()
        strategy_layout = QVBoxLayout(strategy_page)
        self.strategy_text = QTextEdit()
        self.strategy_text.setReadOnly(True)
        strategy_layout.addWidget(self.strategy_text)
        self.tabs.addTab(strategy_page, "应试策略")

        learning_page = QFrame()
        learning_layout = QVBoxLayout(learning_page)
        self.learning_path_text = QTextEdit()
        self.learning_path_text.setReadOnly(True)
        learning_layout.addWidget(self.learning_path_text)
        self.tabs.addTab(learning_page, "学习路径")

        sync_page = QFrame()
        sync_layout = QVBoxLayout(sync_page)
        self.sync_status_text = QTextEdit()
        self.sync_status_text.setReadOnly(True)
        sync_layout.addWidget(self.sync_status_text)
        self.tabs.addTab(sync_page, "同步迁移")

        body_row = QHBoxLayout()
        body_row.setSpacing(12)
        body_row.addWidget(self.tabs, 1)

        action_panel = QFrame()
        action_panel.setObjectName("ExamActionSidebar")
        action_panel.setMinimumWidth(168)
        action_panel.setMaximumWidth(220)
        action_panel.setStyleSheet(
            """
            QFrame#ExamActionSidebar {
                border: 1px solid #d1d5db;
                border-radius: 6px;
                background: rgba(0, 0, 0, 0.02);
            }
            QFrame#ExamActionSidebar QPushButton {
                text-align: left;
                padding: 7px 10px;
                min-height: 28px;
            }
            """
        )
        action_panel_layout = QVBoxLayout(action_panel)
        action_panel_layout.setContentsMargins(8, 8, 8, 8)
        action_panel_layout.setSpacing(8)

        action_title = QLabel("操作")
        action_title.setStyleSheet("font-weight: 700; color: #374151;")
        action_panel_layout.addWidget(action_title)

        action_scroll = QScrollArea()
        action_scroll.setWidgetResizable(True)
        action_scroll.setFrameShape(QFrame.Shape.NoFrame)
        action_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        action_scroll.setMinimumWidth(148)
        action_scroll_content = QWidget()
        action_column = QVBoxLayout(action_scroll_content)
        action_column.setContentsMargins(0, 0, 0, 0)
        action_column.setSpacing(7)

        self.practice_button = QPushButton("开始练习", action_scroll_content)
        self.practice_button.clicked.connect(self._on_start_practice)
        self.practice_button.hide()
        self.anki_button = QPushButton("导出 Anki", action_scroll_content)
        self.anki_button.clicked.connect(self._on_export_anki)
        self.anki_button.hide()
        self.start_anki_run_button = QPushButton("开始 Anki 练习")
        self.start_anki_run_button.clicked.connect(self._on_start_anki_run)
        action_column.addWidget(self.start_anki_run_button)
        self.refresh_anki_run_button = QPushButton("刷新 Anki")
        self.refresh_anki_run_button.clicked.connect(self._on_refresh_anki_run)
        action_column.addWidget(self.refresh_anki_run_button)
        self.finish_anki_run_button = QPushButton("结束 Anki")
        self.finish_anki_run_button.clicked.connect(self._on_finish_anki_run)
        action_column.addWidget(self.finish_anki_run_button)
        self.open_anki_button = QPushButton("打开 Anki")
        self.open_anki_button.clicked.connect(self._on_open_anki_run)
        action_column.addWidget(self.open_anki_button)
        self.check_anki_connection_button = QPushButton("验证 Anki 连接")
        self.check_anki_connection_button.clicked.connect(self._on_check_anki_connection)
        action_column.addWidget(self.check_anki_connection_button)
        self.build_workbook_index_button = QPushButton("生成习题索引")
        self.build_workbook_index_button.clicked.connect(self._on_build_workbook_index)
        action_column.addWidget(self.build_workbook_index_button)
        self.open_question_button = QPushButton("打开题目来源")
        self.open_question_button.clicked.connect(self._on_open_workbook_question)
        action_column.addWidget(self.open_question_button)
        self.build_strategy_button = QPushButton("重建策略")
        self.build_strategy_button.clicked.connect(self._on_build_strategy)
        action_column.addWidget(self.build_strategy_button)
        self.refresh_learning_path_button = QPushButton("刷新路径")
        self.refresh_learning_path_button.clicked.connect(self._on_refresh_learning_path)
        action_column.addWidget(self.refresh_learning_path_button)
        self.mistake_button = QPushButton("错题本", action_scroll_content)
        self.mistake_button.clicked.connect(self._on_open_mistakes)
        self.mistake_button.hide()
        self.source_button = QPushButton("打开章节来源")
        self.source_button.clicked.connect(self._on_open_source)
        action_column.addWidget(self.source_button)
        action_column.addStretch(1)
        action_scroll.setWidget(action_scroll_content)
        action_panel_layout.addWidget(action_scroll, 1)

        close_buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_buttons.rejected.connect(self.reject)
        close_buttons.setCenterButtons(False)
        action_panel_layout.addWidget(close_buttons)

        body_row.addWidget(action_panel)
        root.addLayout(body_row, 1)

    def reload(self):
        if self.service is None:
            self.summary_label.setText("应试模式服务未初始化。")
            return
        self._loading = True
        try:
            current_exam_id = self._current_exam_id()
            self.profile_combo.clear()
            self.profile_map = {}
            profiles = self._related_profiles()
            for profile in profiles:
                label = f"{getattr(profile, 'name', '') or '未命名档案'} - {_status_label(getattr(profile, 'status', ''))}"
                self.profile_combo.addItem(label, profile.exam_id)
                self.profile_map[profile.exam_id] = profile
            if current_exam_id:
                index = self.profile_combo.findData(current_exam_id)
                if index >= 0:
                    self.profile_combo.setCurrentIndex(index)
        finally:
            self._loading = False
        self._load_current_profile()

    def _related_profiles(self) -> list:
        if not self.book_id:
            return []
        rows = []
        seen = set()
        try:
            main_profiles = self.service.list_exam_profiles_for_book(self.book_id)
        except Exception:
            main_profiles = []
        for profile in main_profiles:
            rows.append(profile)
            seen.add(profile.exam_id)
        try:
            all_profiles = self.service.repository.list_exam_profiles(self.view._profile_id())
        except Exception:
            all_profiles = []
        for profile in all_profiles:
            if profile.exam_id in seen:
                continue
            try:
                bindings = self.service.list_book_bindings(profile.exam_id)
            except Exception:
                bindings = []
            for binding in bindings:
                if (
                    str(getattr(binding, "status", "") or "") == "active"
                    and str(getattr(binding, "workbook_book_id", "") or "") == self.book_id
                ):
                    rows.append(profile)
                    seen.add(profile.exam_id)
                    break
        rows.sort(key=lambda item: float(getattr(item, "updated_at", 0.0) or 0.0), reverse=True)
        return rows

    def _on_profile_changed(self, _index: int):
        if self._loading:
            return
        self._load_current_profile()

    def _current_exam_id(self) -> str:
        try:
            return str(self.profile_combo.currentData() or "").strip()
        except Exception:
            return ""

    def _current_profile(self):
        exam_id = self._current_exam_id()
        if not exam_id:
            return None
        profile = self.profile_map.get(exam_id)
        if profile is not None:
            return profile
        try:
            return self.service.repository.get_exam_profile(exam_id)
        except Exception:
            return None

    def _selected_chapter_id(self) -> str:
        row = self.chapter_table.currentRow()
        if row < 0:
            return ""
        item = self.chapter_table.item(row, 0)
        if item is None:
            return ""
        return str(item.data(Qt.ItemDataRole.UserRole) or "").strip()

    def _selected_plan(self):
        profile = self._current_profile()
        chapter_id = self._selected_chapter_id()
        if profile is None or not chapter_id:
            return None
        try:
            plans = self.service.list_chapter_plans(profile.exam_id)
        except Exception:
            plans = []
        for plan in plans:
            if plan.chapter_id == chapter_id:
                return plan
        return None

    def _active_workbook_bindings(self, profile) -> list:
        if profile is None or self.service is None:
            return []
        try:
            bindings = self.service.list_book_bindings(profile.exam_id)
        except Exception:
            return []
        return [
            item for item in bindings
            if str(getattr(item, "status", "") or "") == "active"
        ]

    def _load_current_profile(self):
        profile = self._current_profile()
        if profile is None:
            self._active_workbook_binding_count = 0
            self.summary_label.setText("当前书籍还没有关联的应试档案。请回到阅读页对话区“应试”标签完成主教材创建或习题分册绑定。")
            self.chapter_table.setRowCount(0)
            self.tool_table.setRowCount(0)
            self.anki_run_table.setRowCount(0)
            self.workbook_question_table.setRowCount(0)
            self.strategy_text.setPlainText("")
            self.learning_path_text.setPlainText("")
            self.sync_status_text.setPlainText("")
            self.binding_label.setText("")
            self.anki_connection_label.setText("Anki 连接状态：未验证。")
            self.history_text.setPlainText("")
            self._update_action_state()
            return

        status = _status_label(getattr(profile, "status", ""))
        main_title = self.view._book_title_for_id(getattr(profile, "main_book_id", ""))
        self.summary_label.setText(
            f"考试档案：{profile.name or '未命名'}\n"
            f"状态：{status}    主教材：{main_title}\n"
            f"考试说明：{_short_text(getattr(profile, 'exam_summary', ''), 220) or '未填写'}"
        )
        self.archive_button.setText("恢复档案" if str(getattr(profile, "status", "") or "") == "archived" else "归档档案")
        self._active_workbook_binding_count = len(self._active_workbook_bindings(profile))
        self._load_chapters(profile)
        self._load_tools(profile)
        self._load_history(profile)
        self._load_anki_runs(profile)
        self._load_workbook_questions(profile)
        self._load_strategy(profile)
        self._load_learning_path(profile)
        self._load_sync_status(profile)
        self._update_action_state()

    def _load_chapters(self, profile):
        try:
            plans = self.service.list_chapter_plans(profile.exam_id)
        except Exception as exc:
            QMessageBox.warning(self, "应试模式", f"读取章节计划失败:\n{exc}")
            plans = []
        mastery = {item.chapter_id: item for item in self.service.list_mastery_records(profile.exam_id)}
        mistakes = self.service.list_mistakes(profile.exam_id)
        mistake_count = {}
        for mistake in mistakes:
            if str(getattr(mistake, "status", "") or "") == "ignored":
                continue
            mistake_count[mistake.chapter_id] = mistake_count.get(mistake.chapter_id, 0) + 1
        sessions = self.service.list_practice_sessions(profile.exam_id)
        latest_session = {}
        for session in sessions:
            if session.chapter_id not in latest_session:
                latest_session[session.chapter_id] = session

        self.chapter_table.setRowCount(len(plans))
        for row, plan in enumerate(plans):
            record = mastery.get(plan.chapter_id)
            latest = latest_session.get(plan.chapter_id)
            practice_count = int(getattr(record, "practice_count", 0) or 0) if record else 0
            score = float(getattr(record, "score", 0.0) or 0.0) if record else 0.0
            errors = int(mistake_count.get(plan.chapter_id, 0) or 0)
            suggestion = self._chapter_suggestion(score, practice_count, errors)

            title = str(getattr(plan, "title", "") or plan.chapter_id)
            page_text = _format_page_range(getattr(plan, "page_start", None), getattr(plan, "page_end", None))
            if page_text:
                title = f"{title} ({page_text})"
            self.chapter_table.setItem(row, 0, _table_item(title, plan.chapter_id))
            self.chapter_table.setItem(row, 1, _table_item(f"{float(plan.weight_percent or 0.0):.1f}%"))
            self.chapter_table.setItem(row, 2, _table_item(_mastery_label(record)))
            self.chapter_table.setItem(row, 3, _table_item(_format_time(getattr(latest, "ended_at", None) or getattr(latest, "started_at", None))))
            self.chapter_table.setItem(row, 4, _table_item(str(errors)))
            self.chapter_table.setItem(row, 5, _table_item(suggestion))
        if plans and self.chapter_table.currentRow() < 0:
            self.chapter_table.selectRow(0)

    def _chapter_suggestion(self, score: float, practice_count: int, errors: int) -> str:
        if errors > 0:
            return "先处理错题，再练一轮"
        if practice_count <= 0:
            return "建议开始第一轮练习"
        if score < 0.45:
            return "薄弱章节，优先练习"
        if score < 0.75:
            return "继续巩固"
        return "可进入下一章节"

    def _load_tools(self, profile):
        try:
            recommendations = self.service.recommend_feedback_tools(profile.exam_id)
        except Exception:
            recommendations = []
        self.tool_table.setRowCount(len(recommendations))
        for row, rec in enumerate(recommendations):
            status = {
                "configured": "已配置",
                "recommended": "建议配置",
                "available": "可用",
                "pending": "待启用",
            }.get(str(getattr(rec, "status", "") or ""), str(getattr(rec, "status", "") or ""))
            self.tool_table.setItem(row, 0, _table_item(getattr(rec, "label", "")))
            self.tool_table.setItem(row, 1, _table_item(status))
            self.tool_table.setItem(row, 2, _table_item(getattr(rec, "action", "")))
            self.tool_table.setItem(row, 3, _table_item(getattr(rec, "reason", "")))

        self._update_anki_connection_label()
        bindings = self._active_workbook_bindings(profile)
        self._active_workbook_binding_count = len(bindings)
        if not bindings:
            self.binding_label.setText("当前没有绑定习题分册。")
            return
        lines = []
        for binding in bindings:
            title = self.view._book_title_for_id(binding.workbook_book_id)
            notes = str(getattr(binding, "notes", "") or "").strip()
            lines.append(f"已绑定：{title}" + (f"（{notes}）" if notes else ""))
        self.binding_label.setText("\n".join(lines))

    def _load_history(self, profile):
        lines = []
        try:
            sessions = self.service.list_practice_sessions(profile.exam_id)[:8]
        except Exception:
            sessions = []
        if sessions:
            lines.append("近期练习")
            for session in sessions:
                lines.append(
                    f"- {_format_time(getattr(session, 'ended_at', None) or getattr(session, 'started_at', None))} "
                    f"{session.status} {session.completed_question_count}/{session.target_question_count} "
                    f"得分 {session.score_obtained:g}/{session.score_total:g}"
                )
        try:
            batches = self.service.list_anki_export_batches(profile.exam_id)[:8]
        except Exception:
            batches = []
        if batches:
            if lines:
                lines.append("")
            lines.append("Anki 导出")
            for batch in batches:
                lines.append(
                    f"- {_format_time(getattr(batch, 'exported_at', None) or getattr(batch, 'created_at', None))} "
                    f"{batch.status} {batch.deck_name} 导出 {batch.card_count_exported}/{batch.card_count_drafted}"
                )
        try:
            runs = self.service.list_external_practice_runs(profile.exam_id)[:8]
        except Exception:
            runs = []
        if runs:
            if lines:
                lines.append("")
            lines.append("Anki 练习")
            for run in runs:
                lines.append(
                    f"- {_format_time(getattr(run, 'ended_at', None) or getattr(run, 'started_at', None))} "
                    f"{run.status} {run.completed_card_count}/{run.target_card_count} "
                    f"正确率 {float(getattr(run, 'accuracy_rate', 0.0) or 0.0) * 100:.1f}%"
                )
        self.history_text.setPlainText("\n".join(lines) if lines else "暂无练习或导出记录。")

    def _load_anki_runs(self, profile):
        try:
            runs = self.service.list_external_practice_runs(profile.exam_id)[:20]
        except Exception:
            runs = []
        try:
            plans = {plan.chapter_id: str(getattr(plan, "title", "") or plan.chapter_id) for plan in self.service.list_chapter_plans(profile.exam_id)}
        except Exception:
            plans = {}
        self.anki_run_table.setRowCount(len(runs))
        for row, run in enumerate(runs):
            status = {
                "running": "进行中",
                "completed": "已完成",
                "aborted": "已结束",
                "failed": "失败",
            }.get(str(getattr(run, "status", "") or ""), str(getattr(run, "status", "") or ""))
            chapter = plans.get(run.chapter_id, run.chapter_id)
            accuracy = f"{float(getattr(run, 'accuracy_rate', 0.0) or 0.0) * 100:.1f}%"
            self.anki_run_table.setItem(row, 0, _table_item(status, run.run_id))
            self.anki_run_table.setItem(row, 1, _table_item(str(chapter or "")))
            self.anki_run_table.setItem(row, 2, _table_item(str(getattr(run, "target_card_count", 0) or 0)))
            self.anki_run_table.setItem(row, 3, _table_item(str(getattr(run, "completed_card_count", 0) or 0)))
            self.anki_run_table.setItem(row, 4, _table_item(accuracy))
            self.anki_run_table.setItem(row, 5, _table_item(_format_time(getattr(run, "started_at", 0.0))))
            self.anki_run_table.setItem(row, 6, _table_item(_short_text(getattr(run, "message", "") or getattr(run, "error", ""), 180)))
        if runs and self.anki_run_table.currentRow() < 0:
            self.anki_run_table.selectRow(0)

    def _selected_anki_run_id(self) -> str:
        row = self.anki_run_table.currentRow()
        if row < 0:
            return ""
        item = self.anki_run_table.item(row, 0)
        if item is None:
            return ""
        return str(item.data(Qt.ItemDataRole.UserRole) or "").strip()

    def _selected_chapter_anki_connect_batches(self, profile=None, chapter_id: str | None = None) -> list:
        profile = profile or self._current_profile()
        clean_chapter_id = str(chapter_id or self._selected_chapter_id() or "").strip()
        if profile is None or not clean_chapter_id or self.service is None:
            return []
        try:
            batches = self.service.list_anki_export_batches(profile.exam_id, clean_chapter_id)
        except Exception:
            return []
        return [
            batch for batch in list(batches or [])
            if str(getattr(batch, "export_mode", "") or "") == "anki_connect"
            and str(getattr(batch, "status", "") or "") in {"exported", "partial_failed"}
        ]

    def _load_workbook_questions(self, profile):
        try:
            questions = self.service.list_workbook_questions(profile.exam_id)
        except Exception:
            questions = []
        try:
            plans = {plan.chapter_id: str(getattr(plan, "title", "") or plan.chapter_id) for plan in self.service.list_chapter_plans(profile.exam_id)}
        except Exception:
            plans = {}
        self.workbook_question_map = {item.question_id: item for item in questions}
        self.workbook_question_table.setRowCount(len(questions))
        type_labels = {
            "choice": "选择",
            "judgement": "判断",
            "blank": "填空",
            "calculation": "计算",
            "short_answer": "简答",
            "essay": "论述",
        }
        for row, question in enumerate(questions):
            source = self.view._book_title_for_id(question.workbook_book_id)
            if question.source_page is not None:
                source = f"{source} p.{question.source_page}"
            self.workbook_question_table.setItem(row, 0, _table_item(str(plans.get(question.chapter_id, question.chapter_id) or ""), question.question_id))
            self.workbook_question_table.setItem(row, 1, _table_item(str(type_labels.get(question.question_type, question.question_type) or "")))
            self.workbook_question_table.setItem(row, 2, _table_item("客观题" if question.objective else "主观题"))
            self.workbook_question_table.setItem(row, 3, _table_item(_short_text(question.question_text, 180)))
            self.workbook_question_table.setItem(row, 4, _table_item(_short_text(question.reference_answer, 120)))
            rubric_text = "；".join(
                str(point.get("point", "") or "").strip()
                for point in list(getattr(question, "rubric", []) or [])
                if isinstance(point, dict) and str(point.get("point", "") or "").strip()
            )
            locator_confidence = float(getattr(question, "locator_confidence", 0.0) or 0.0)
            self.workbook_question_table.setItem(row, 5, _table_item(_short_text(rubric_text, 120)))
            self.workbook_question_table.setItem(row, 6, _table_item(source))
            self.workbook_question_table.setItem(row, 7, _table_item(f"{locator_confidence * 100:.0f}%"))
            confirm_text = "需确认" if bool(getattr(question, "requires_confirmation", False)) else f"{float(question.confidence or 0.0) * 100:.0f}%"
            self.workbook_question_table.setItem(row, 8, _table_item(confirm_text))
        if questions and self.workbook_question_table.currentRow() < 0:
            self.workbook_question_table.selectRow(0)

    def _selected_workbook_question(self):
        row = self.workbook_question_table.currentRow()
        if row < 0:
            return None
        item = self.workbook_question_table.item(row, 0)
        if item is None:
            return None
        question_id = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
        return self.workbook_question_map.get(question_id)

    def _load_strategy(self, profile):
        try:
            difficulty = self.service.get_exam_difficulty_profile(profile.exam_id)
        except Exception:
            difficulty = None
        if difficulty is None:
            self.strategy_text.setPlainText("暂无应试策略画像。点击“重建策略”可根据考试资料和真题样本生成。")
            return
        try:
            plans = {plan.chapter_id: str(getattr(plan, "title", "") or plan.chapter_id) for plan in self.service.list_chapter_plans(profile.exam_id)}
        except Exception:
            plans = {}
        difficulty_label = {"easy": "基础", "normal": "常规", "hard": "偏难"}.get(difficulty.overall_difficulty, difficulty.overall_difficulty)
        lines = [
            f"整体难度：{difficulty_label}",
            f"置信度：{float(difficulty.confidence or 0.0) * 100:.0f}%",
            f"来源摘要：{difficulty.source_summary or '-'}",
            "",
            "题型分布：",
        ]
        distribution = dict(getattr(difficulty, "question_type_distribution", {}) or {})
        if distribution:
            for key, value in sorted(distribution.items(), key=lambda item: float(item[1] or 0.0), reverse=True):
                lines.append(f"- {key}: {float(value or 0.0):.1f}%")
        else:
            lines.append("- 暂无")
        lines.append("")
        lines.append("章节频率/难度/建议题量：")
        freq = dict(getattr(difficulty, "chapter_frequency", {}) or {})
        chapter_diff = dict(getattr(difficulty, "chapter_difficulty", {}) or {})
        counts = dict(getattr(difficulty, "recommended_question_count", {}) or {})
        if freq:
            for chapter_id, value in sorted(freq.items(), key=lambda item: float(item[1] or 0.0), reverse=True):
                diff_label = {"easy": "基础", "normal": "常规", "hard": "偏难"}.get(str(chapter_diff.get(chapter_id, "")), str(chapter_diff.get(chapter_id, "")))
                lines.append(f"- {plans.get(chapter_id, chapter_id)}: {float(value or 0.0):.1f}% / {diff_label or '-'} / 每轮 {int(counts.get(chapter_id, 5) or 5)} 题")
        else:
            lines.append("- 暂无")
        common_points = list(getattr(difficulty, "common_points", []) or [])
        if common_points:
            lines.append("")
            lines.append("常考点：")
            lines.append("、".join(common_points[:12]))
        notes = list(getattr(difficulty, "strategy_notes", []) or [])
        if notes:
            lines.append("")
            lines.append("策略建议：")
            lines.extend(f"- {item}" for item in notes)
        self.strategy_text.setPlainText("\n".join(lines))

    def _load_learning_path(self, profile):
        lines = []
        try:
            plan = self.service.build_learning_path_plan(profile.exam_id, horizon_days=14, daily_task_limit=3)
        except Exception as exc:
            self.learning_path_text.setPlainText(f"生成学习路径失败：{exc}")
            return
        lines.append(plan.summary or "已生成学习路径。")
        if plan.exam_date:
            lines.append(f"考试日期：{plan.exam_date}")
        if plan.days_until_exam is not None:
            lines.append(f"距离考试：{plan.days_until_exam} 天")
        if plan.warnings:
            lines.append("")
            lines.append("提示：")
            lines.extend(f"- {item}" for item in plan.warnings)
        try:
            sync = self.service.get_exam_sync_status(profile.exam_id)
        except Exception:
            sync = None
        if sync is not None:
            lines.append("")
            lines.append("同步/迁移状态：")
            lines.append("可迁移" if sync.ok else "需要处理缺失书籍")
            counts = dict(getattr(sync, "data_counts", {}) or {})
            if counts:
                lines.append(
                    "数据量："
                    + "，".join(
                        [
                            f"章节 {counts.get('chapter_plans', 0)}",
                            f"掌握度 {counts.get('mastery_records', 0)}",
                            f"错题 {counts.get('mistake_records', 0)}",
                            f"Anki批次 {counts.get('anki_export_batches', 0)}",
                            f"习题索引 {counts.get('workbook_questions', 0)}",
                        ]
                    )
                )
            for item in list(getattr(sync, "warnings", []) or []):
                lines.append(f"- {item}")
            for item in list(getattr(sync, "suggested_actions", []) or []):
                lines.append(f"- {item}")
        if plan.stage_goals:
            lines.append("")
            lines.append("阶段目标：")
            lines.extend(f"- {item}" for item in plan.stage_goals)
        lines.append("")
        lines.append("未来计划：")
        try:
            chapters = {item.chapter_id: str(getattr(item, "title", "") or item.chapter_id) for item in self.service.list_chapter_plans(profile.exam_id)}
        except Exception:
            chapters = {}
        task_labels = {
            "foundation": "基础练习",
            "chapter_practice": "章节练习",
            "mistake_review": "错题回炉",
            "past_paper": "真题冲刺",
            "anki_review": "Anki速记",
        }
        for day in list(getattr(plan, "days", []) or [])[:14]:
            lines.append("")
            lines.append(f"{day.date}｜{day.focus}")
            if not day.tasks:
                lines.append("- 暂无任务")
                continue
            for task in day.tasks:
                chapter = chapters.get(task.chapter_id, task.chapter_id)
                label = task_labels.get(task.task_type, task.task_type)
                qtypes = "、".join(list(getattr(task, "question_types", []) or []))
                qtype_text = f"，题型 {qtypes}" if qtypes else ""
                source_detail = str(getattr(task, "source_detail", "") or "").strip()
                source_text = f"来源 {task.source_mode}"
                if source_detail:
                    source_text = f"{source_text}（{source_detail}）"
                lines.append(
                    f"- {chapter}：{label}，{task.target_question_count} 题{qtype_text}，{source_text}。{task.reason}"
                )
        self.learning_path_text.setPlainText("\n".join(lines))

    def _load_sync_status(self, profile):
        try:
            sync = self.service.get_exam_sync_status(profile.exam_id)
        except Exception as exc:
            self.sync_status_text.setPlainText(f"读取同步迁移状态失败：{exc}")
            return
        if sync is None:
            self.sync_status_text.setPlainText("暂无同步迁移状态。")
            return
        lines = [
            "同步迁移状态",
            "可迁移" if sync.ok else "需要处理缺失书籍",
            "",
        ]
        counts = dict(getattr(sync, "data_counts", {}) or {})
        if counts:
            lines.append("数据量：")
            labels = {
                "chapter_plans": "章节计划",
                "mastery_records": "掌握度",
                "mistake_records": "错题",
                "anki_export_batches": "Anki 批次",
                "external_practice_runs": "Anki 练习",
                "workbook_questions": "习题索引",
                "reference_books": "参考书籍",
            }
            for key, label in labels.items():
                lines.append(f"- {label}: {counts.get(key, 0)}")
            lines.append("")
        if bool(getattr(sync, "missing_main_book", False)):
            lines.append("- 主教材缺失")
        for book_id in list(getattr(sync, "missing_workbook_book_ids", []) or []):
            lines.append(f"- 习题分册缺失: {book_id}")
        for book_id in list(getattr(sync, "missing_reference_book_ids", []) or []):
            lines.append(f"- 考纲/真题参考书缺失: {book_id}")
        warnings = list(getattr(sync, "warnings", []) or [])
        if warnings:
            lines.append("")
            lines.append("提示：")
            lines.extend(f"- {item}" for item in warnings)
        actions = list(getattr(sync, "suggested_actions", []) or [])
        if actions:
            lines.append("")
            lines.append("建议处理：")
            lines.extend(f"- {item}" for item in actions)
        self.sync_status_text.setPlainText("\n".join(lines).strip())

    def _update_action_state(self):
        profile = self._current_profile()
        has_profile = profile is not None
        active = bool(has_profile and getattr(profile, "status", "") == "active")
        chapter_id = self._selected_chapter_id()
        has_chapter = bool(chapter_id)
        has_anki_connect_batch = active and has_chapter and bool(self._selected_chapter_anki_connect_batches(profile, chapter_id))
        run_id = self._selected_anki_run_id()
        selected_run = None
        if run_id and self.service is not None:
            try:
                selected_run = self.service.repository.get_external_practice_run(run_id)
            except Exception:
                selected_run = None
        run_active = bool(selected_run and getattr(selected_run, "status", "") == "running")
        self.confirm_button.setEnabled(has_profile)
        self.archive_button.setEnabled(has_profile)
        self.practice_button.setEnabled(active and has_chapter)
        self.anki_button.setEnabled(active and has_chapter)
        self.start_anki_run_button.setEnabled(has_anki_connect_batch)
        if not active:
            self.start_anki_run_button.setToolTip("需先启用考试档案后再开始 Anki 练习。")
        elif not has_chapter:
            self.start_anki_run_button.setToolTip("请先选择一个章节。")
        elif not has_anki_connect_batch:
            self.start_anki_run_button.setToolTip("当前章节还没有可用于练习的 AnkiConnect 导出批次，请先导出 Anki 题卡。")
        else:
            self.start_anki_run_button.setToolTip("")
        self.refresh_anki_run_button.setEnabled(run_active)
        self.refresh_anki_run_button.setToolTip("" if run_id else "请先在 Anki 练习页选择一条练习记录。")
        self.finish_anki_run_button.setEnabled(run_active)
        self.finish_anki_run_button.setToolTip("" if run_active else "请先选择一条进行中的 Anki 练习记录。")
        self.open_anki_button.setEnabled(bool(selected_run))
        self.open_anki_button.setToolTip("" if selected_run else "请先在 Anki 练习页选择一条练习记录。")
        self.check_anki_connection_button.setEnabled(
            self.service is not None and callable(getattr(self.service, "check_anki_connectivity", None))
        )
        has_workbook_binding = active and self._active_workbook_binding_count > 0
        self.build_workbook_index_button.setEnabled(has_workbook_binding)
        if not active:
            self.build_workbook_index_button.setToolTip("需先启用考试档案后再生成习题索引。")
        elif not has_workbook_binding:
            self.build_workbook_index_button.setToolTip("请先绑定习题分册后再生成习题索引。")
        else:
            self.build_workbook_index_button.setToolTip("")
        self.open_question_button.setEnabled(self._selected_workbook_question() is not None)
        self.open_question_button.setToolTip("" if self._selected_workbook_question() is not None else "请先在习题索引页选择一道题。")
        self.build_strategy_button.setEnabled(has_profile)
        self.build_strategy_button.setToolTip("" if has_profile else "当前没有可用的考试档案。")
        self.refresh_learning_path_button.setEnabled(has_profile)
        self.refresh_learning_path_button.setToolTip("" if has_profile else "当前没有可用的考试档案。")
        self.mistake_button.setEnabled(has_profile)
        self.source_button.setEnabled(has_profile and has_chapter)
        self.source_button.setToolTip("" if has_profile and has_chapter else "请先选择一个章节。")

    def _on_create_profile(self):
        self.view._create_exam_profile_for_book(self.filepath)
        self.reload()

    def _on_confirm_profile(self):
        self.view._initialize_or_confirm_exam_for_book(self.filepath)
        self.reload()

    def _on_bind_workbook(self):
        self.view._bind_workbook_to_exam(self.filepath)
        self.reload()

    def _on_archive_profile(self):
        profile = self._current_profile()
        if profile is None:
            return
        archived = str(getattr(profile, "status", "") or "") == "archived"
        title = "恢复档案" if archived else "归档档案"
        message = "是否恢复该考试档案为已启用状态？" if archived else "是否归档该考试档案？归档后不会删除练习、错题或导出记录。"
        reply = QMessageBox.question(
            self,
            title,
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            self.service.archive_exam_profile(profile.exam_id, archived=not archived)
        except Exception as exc:
            QMessageBox.warning(self, title, f"{title}失败:\n{exc}")
            return
        self.reload()

    def _send_exam_intent(self, intent: str, *, label: str = "", **payload) -> bool:
        send_fn = getattr(self.view, "_send_exam_intent_to_conversation", None)
        if not callable(send_fn):
            QMessageBox.warning(self, "应试模式", "当前界面未提供应试对话入口。")
            return False
        ok = bool(send_fn(self.filepath, str(intent or ""), payload=payload, label=str(label or "")))
        if ok:
            self.accept()
        return ok

    def _on_start_practice(self):
        profile = self._current_profile()
        chapter_id = self._selected_chapter_id()
        if profile is None:
            QMessageBox.information(self, "章节练习", "当前没有可用的考试档案。")
            return
        if str(getattr(profile, "status", "") or "") != "active":
            QMessageBox.information(self, "章节练习", "请先确认并启用考试档案。")
            return
        if not chapter_id:
            QMessageBox.information(self, "章节练习", "请先选择一个章节。")
            return
        self._send_exam_intent(
            "start_chapter_practice",
            exam_id=profile.exam_id,
            chapter_id=chapter_id,
        )

    def _on_export_anki(self):
        profile = self._current_profile()
        chapter_id = self._selected_chapter_id()
        if profile is None:
            QMessageBox.information(self, "导出 Anki", "当前没有可用的考试档案。")
            return
        if str(getattr(profile, "status", "") or "") != "active":
            QMessageBox.information(self, "导出 Anki", "请先确认并启用考试档案。")
            return
        if not chapter_id:
            QMessageBox.information(self, "导出 Anki", "请先选择一个章节。")
            return
        self._send_exam_intent(
            "write_anki_practice_deck",
            exam_id=profile.exam_id,
            chapter_id=chapter_id,
        )

    def _on_start_anki_run(self):
        profile = self._current_profile()
        chapter_id = self._selected_chapter_id()
        if profile is None:
            QMessageBox.information(self, "Anki 练习", "当前没有可用的考试档案。")
            return
        if str(getattr(profile, "status", "") or "") != "active":
            QMessageBox.information(self, "Anki 练习", "请先确认并启用考试档案。")
            return
        if not chapter_id:
            QMessageBox.information(self, "Anki 练习", "请先选择一个章节。")
            return
        if not self._selected_chapter_anki_connect_batches(profile, chapter_id):
            self._update_action_state()
            QMessageBox.information(
                self,
                "Anki 练习",
                "当前章节还没有可用于练习的 AnkiConnect 导出批次。请先点击“导出 Anki”生成并导出题卡，再开始 Anki 练习。",
            )
            return
        try:
            run = self.service.start_anki_practice_run(profile.exam_id, chapter_id)
        except Exception as exc:
            QMessageBox.warning(self, "Anki 练习", f"启动 Anki 练习失败:\n{exc}\n\n请先为该章节导出 Anki 题卡，并确认 Anki 正在运行。")
            return
        open_result = self.service.open_external_practice_in_anki(run.run_id)
        if not bool(open_result.get("ok", True)):
            QMessageBox.warning(self, "Anki 练习", str(open_result.get("message") or open_result.get("error") or "打开 Anki 失败。"))
        else:
            QMessageBox.information(self, "Anki 练习", f"已启动本轮 Anki 练习，目标 {run.target_card_count} 张。完成后回到这里刷新或结束。")
        self.reload()

    def _on_refresh_anki_run(self):
        run_id = self._selected_anki_run_id()
        if not run_id:
            QMessageBox.information(self, "Anki 练习", "请先在 Anki 练习页选择一条练习记录。")
            return
        try:
            run = self.service.refresh_anki_practice_run(run_id, auto_complete=True)
        except Exception as exc:
            QMessageBox.warning(self, "Anki 练习", f"刷新 Anki 练习失败:\n{exc}")
            return
        if str(getattr(run, "connection_status", "") or "") == "disconnected":
            QMessageBox.warning(self, "Anki 练习", run.message or "Anki 暂时断连，可稍后再次刷新。")
        else:
            QMessageBox.information(self, "Anki 练习", run.message or "已刷新 Anki 练习状态。")
        self.reload()

    def _on_finish_anki_run(self):
        run_id = self._selected_anki_run_id()
        if not run_id:
            QMessageBox.information(self, "Anki 练习", "请先在 Anki 练习页选择一条练习记录。")
            return
        try:
            run = self.service.repository.get_external_practice_run(run_id)
        except Exception:
            run = None
        if run is None:
            QMessageBox.information(self, "Anki 练习", "选中的 Anki 练习记录已不可用，请刷新工作台。")
            return
        reason = "completed"
        if int(getattr(run, "completed_card_count", 0) or 0) < int(getattr(run, "target_card_count", 0) or 0):
            reply = QMessageBox.question(
                self,
                "结束 Anki 练习",
                "当前还未检测到完成全部目标题卡，是否按已完成部分结束并评价？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            reason = "aborted"
        try:
            finished = self.service.finish_anki_practice_run(run_id, reason=reason)
        except Exception as exc:
            QMessageBox.warning(self, "Anki 练习", f"结束 Anki 练习失败:\n{exc}")
            return
        QMessageBox.information(self, "Anki 练习", finished.message or "Anki 练习已结束。")
        self.reload()

    def _on_open_anki_run(self):
        run_id = self._selected_anki_run_id()
        if not run_id:
            QMessageBox.information(self, "Anki 练习", "请先在 Anki 练习页选择一条练习记录。")
            return
        try:
            result = self.service.open_external_practice_in_anki(run_id)
        except Exception as exc:
            QMessageBox.warning(self, "Anki 练习", f"打开 Anki 失败:\n{exc}")
            return
        if not bool(result.get("ok", True)):
            QMessageBox.warning(self, "Anki 练习", str(result.get("message") or result.get("error") or "打开 Anki 失败。"))

    def _on_check_anki_connection(self):
        profile = self._current_profile()
        self._send_exam_intent(
            "check_anki_connectivity",
            exam_id=str(getattr(profile, "exam_id", "") or "") if profile is not None else "",
        )

    def _format_anki_connectivity_message(self, result: dict) -> str:
        if not isinstance(result, dict):
            return "Anki 连接验证返回了无效结果。"
        if bool(result.get("ok", False)):
            deck_count = int(result.get("deck_count", 0) or 0)
            names = [str(item) for item in list(result.get("deck_names", []) or [])[:5] if str(item).strip()]
            suffix = f"\n示例牌组：{', '.join(names)}" if names else ""
            return f"AnkiConnect 已连接，可读取 {deck_count} 个牌组。{suffix}"
        detail = str(result.get("message") or result.get("error") or "AnkiConnect 不可用。")
        return f"{detail}\n\n请先启动 Anki，确认已安装并启用 AnkiConnect 插件，并检查默认地址 127.0.0.1:8765。"

    def _update_anki_connection_label(self, result: dict | None = None):
        if result is not None:
            self._last_anki_connectivity = dict(result) if isinstance(result, dict) else {"ok": False, "message": "无效结果"}
        label = getattr(self, "anki_connection_label", None)
        if label is None:
            return
        current = self._last_anki_connectivity
        if not isinstance(current, dict):
            label.setText("Anki 连接状态：未验证。点击“验证 Anki 连接”检查 AnkiConnect。")
            return
        if bool(current.get("ok", False)):
            deck_count = int(current.get("deck_count", 0) or 0)
            label.setText(f"Anki 连接状态：已连接，可读取 {deck_count} 个牌组。")
        else:
            detail = str(current.get("message") or current.get("error") or "AnkiConnect 不可用。")
            label.setText(f"Anki 连接状态：不可用。{detail}")

    def _on_build_workbook_index(self):
        profile = self._current_profile()
        if profile is None:
            return
        if not self._active_workbook_bindings(profile):
            self._active_workbook_binding_count = 0
            self._update_action_state()
            QMessageBox.information(self, "习题索引", "当前考试档案还没有绑定习题分册。请先绑定习题分册后再生成习题索引。")
            return
        chapter_id = self._selected_chapter_id() or None
        self._send_exam_intent(
            "build_workbook_question_index",
            exam_id=profile.exam_id,
            chapter_id=chapter_id or "",
        )

    def _on_open_workbook_question(self):
        question = self._selected_workbook_question()
        if question is None:
            QMessageBox.information(self, "习题索引", "请先在习题索引页选择一道题。")
            return
        profile = self._current_profile()
        self._send_exam_intent(
            "select_workbook_question",
            exam_id=str(getattr(profile, "exam_id", "") or "") if profile is not None else "",
            chapter_id=str(getattr(question, "chapter_id", "") or ""),
            question_id=str(getattr(question, "question_id", "") or ""),
            workbook_book_id=str(getattr(question, "workbook_book_id", "") or ""),
        )

    def _on_build_strategy(self):
        profile = self._current_profile()
        if profile is None:
            return
        try:
            difficulty = self.service.build_exam_difficulty_profile(profile.exam_id)
        except Exception as exc:
            QMessageBox.warning(self, "应试策略", f"重建应试策略失败:\n{exc}")
            return
        label = {"easy": "基础", "normal": "常规", "hard": "偏难"}.get(difficulty.overall_difficulty, difficulty.overall_difficulty)
        QMessageBox.information(self, "应试策略", f"已重建应试策略画像：整体难度 {label}，置信度 {float(difficulty.confidence or 0.0) * 100:.0f}%。")
        self.reload()

    def _on_refresh_learning_path(self):
        profile = self._current_profile()
        if profile is None:
            QMessageBox.information(self, "学习路径", "当前没有可用的考试档案。")
            return
        self._load_learning_path(profile)
        self._load_sync_status(profile)

    def _on_open_mistakes(self):
        profile = self._current_profile()
        if profile is None:
            QMessageBox.information(self, "错题本", "当前没有可用的考试档案。")
            return
        self._send_exam_intent(
            "review_mistakes",
            exam_id=profile.exam_id,
            chapter_id=self._selected_chapter_id(),
        )

    def _on_open_source(self):
        profile = self._current_profile()
        plan = self._selected_plan()
        if profile is None:
            QMessageBox.information(self, "章节来源", "当前没有可用的考试档案。")
            return
        if plan is None:
            QMessageBox.information(self, "章节来源", "请先选择一个章节。")
            return
        self.view._open_exam_source_page(profile.main_book_id, getattr(plan, "page_start", None))


class MistakeBookDialog(QDialog):
    def __init__(self, view, exam_id: str, chapter_id: str = "", parent=None):
        super().__init__(parent)
        self.view = view
        self.service = view._exam_mode_service()
        self.exam_id = str(exam_id or "").strip()
        self.initial_chapter_id = str(chapter_id or "").strip()
        self.chapter_map = {}
        self.mistake_map = {}

        self.setWindowTitle("错题本")
        self.setMinimumSize(900, 560)
        self._build_ui()
        self.reload()

    def _build_ui(self):
        root = QVBoxLayout(self)
        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("章节"))
        self.chapter_combo = QComboBox()
        self.chapter_combo.currentIndexChanged.connect(lambda _index: self.reload_mistakes())
        filter_row.addWidget(self.chapter_combo, 1)
        filter_row.addWidget(QLabel("状态"))
        self.status_combo = QComboBox()
        self.status_combo.addItem("全部", "")
        self.status_combo.addItem("待处理", "open")
        self.status_combo.addItem("复习中", "reviewing")
        self.status_combo.addItem("已解决", "resolved")
        self.status_combo.addItem("已忽略", "ignored")
        self.status_combo.currentIndexChanged.connect(lambda _index: self.reload_mistakes())
        filter_row.addWidget(self.status_combo)
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.clicked.connect(self.reload)
        filter_row.addWidget(self.refresh_button)
        root.addLayout(filter_row)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["状态", "章节", "题型", "题目", "错因", "来源"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        root.addWidget(self.table, 1)

        action_row = QHBoxLayout()
        self.open_button = QPushButton("跳转来源")
        self.open_button.clicked.connect(self._open_source)
        action_row.addWidget(self.open_button)
        self.reviewing_button = QPushButton("标记复习中")
        self.reviewing_button.clicked.connect(lambda: self._set_status("reviewing"))
        action_row.addWidget(self.reviewing_button)
        self.resolved_button = QPushButton("标记已解决")
        self.resolved_button.clicked.connect(lambda: self._set_status("resolved"))
        action_row.addWidget(self.resolved_button)
        self.reopen_button = QPushButton("重新打开")
        self.reopen_button.clicked.connect(lambda: self._set_status("open"))
        action_row.addWidget(self.reopen_button)
        self.ignore_button = QPushButton("忽略")
        self.ignore_button.clicked.connect(lambda: self._set_status("ignored"))
        action_row.addWidget(self.ignore_button)
        action_row.addStretch(1)
        close_buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_buttons.rejected.connect(self.reject)
        action_row.addWidget(close_buttons)
        root.addLayout(action_row)

    def reload(self):
        self._load_chapters()
        self.reload_mistakes()

    def _load_chapters(self):
        current = str(self.chapter_combo.currentData() or self.initial_chapter_id or "").strip()
        self.chapter_combo.blockSignals(True)
        self.chapter_combo.clear()
        self.chapter_combo.addItem("全部章节", "")
        self.chapter_map = {}
        try:
            plans = self.service.list_chapter_plans(self.exam_id)
        except Exception:
            plans = []
        for plan in plans:
            self.chapter_combo.addItem(str(getattr(plan, "title", "") or plan.chapter_id), plan.chapter_id)
            self.chapter_map[plan.chapter_id] = str(getattr(plan, "title", "") or plan.chapter_id)
        if current:
            index = self.chapter_combo.findData(current)
            if index >= 0:
                self.chapter_combo.setCurrentIndex(index)
        self.chapter_combo.blockSignals(False)

    def reload_mistakes(self):
        chapter_id = str(self.chapter_combo.currentData() or "").strip()
        status = str(self.status_combo.currentData() or "").strip()
        try:
            mistakes = self.service.list_mistakes(self.exam_id, chapter_id=chapter_id or None, status=status or None)
        except Exception as exc:
            QMessageBox.warning(self, "错题本", f"读取错题失败:\n{exc}")
            mistakes = []
        mistakes.sort(key=lambda item: float(getattr(item, "created_at", 0.0) or 0.0), reverse=True)
        self.mistake_map = {item.mistake_id: item for item in mistakes}
        self.table.setRowCount(len(mistakes))
        for row, mistake in enumerate(mistakes):
            source_page = getattr(mistake, "source_page", None)
            source = self.view._book_title_for_id(getattr(mistake, "source_book_id", "")) or "-"
            if source_page is not None:
                source = f"{source} p.{source_page}"
            chapter = self.chapter_map.get(mistake.chapter_id, mistake.chapter_id)
            status_label = {
                "open": "待处理",
                "reviewing": "复习中",
                "resolved": "已解决",
                "ignored": "已忽略",
            }.get(str(mistake.status or ""), str(mistake.status or ""))
            self.table.setItem(row, 0, _table_item(status_label, mistake.mistake_id))
            self.table.setItem(row, 1, _table_item(chapter))
            self.table.setItem(row, 2, _table_item(mistake.question_type))
            self.table.setItem(row, 3, _table_item(_short_text(mistake.question_text, 180)))
            self.table.setItem(row, 4, _table_item(_short_text(mistake.error_reason, 160)))
            self.table.setItem(row, 5, _table_item(source))
        if mistakes:
            self.table.selectRow(0)
        self._update_buttons()

    def _selected_mistake(self):
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        if item is None:
            return None
        mistake_id = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
        return self.mistake_map.get(mistake_id)

    def _update_buttons(self):
        has_item = self._selected_mistake() is not None
        self.open_button.setEnabled(has_item)
        self.reviewing_button.setEnabled(has_item)
        self.resolved_button.setEnabled(has_item)
        self.reopen_button.setEnabled(has_item)
        self.ignore_button.setEnabled(has_item)

    def _set_status(self, status: str):
        mistake = self._selected_mistake()
        if mistake is None:
            return
        try:
            self.service.update_mistake_status(mistake.mistake_id, status)
        except Exception as exc:
            QMessageBox.warning(self, "错题本", f"更新错题状态失败:\n{exc}")
            return
        self.reload_mistakes()

    def _open_source(self):
        mistake = self._selected_mistake()
        if mistake is None:
            return
        self.view._open_exam_source_page(
            getattr(mistake, "source_book_id", ""),
            getattr(mistake, "source_page", None),
            str(getattr(mistake, "question_text", "") or "").strip(),
        )
