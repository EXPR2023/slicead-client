from __future__ import annotations

import os
import datetime
from typing import Dict, List

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QTabWidget,
    QWidget,
)


CLOUD_LIBRARY_FREE_QUOTA_BYTES = 100 * 1024 * 1024
CLOUD_LIBRARY_MEMBER_QUOTA_BYTES = 200 * 1024 * 1024
CLOUD_LIBRARY_QUOTA_BYTES = CLOUD_LIBRARY_FREE_QUOTA_BYTES


def _clamp_dialog_rect_to_available(
    size: QSize,
    available_geometry: QRect,
    preferred_center: QPoint,
    margin: int = 24,
) -> QRect:
    margin = max(0, int(margin))
    if not available_geometry.isValid():
        return QRect(QPoint(0, 0), QSize(max(1, size.width()), max(1, size.height())))

    width = min(max(1, size.width()), max(1, available_geometry.width() - margin * 2))
    height = min(max(1, size.height()), max(1, available_geometry.height() - margin * 2))

    min_x = available_geometry.left() + margin
    min_y = available_geometry.top() + margin
    max_x = available_geometry.left() + available_geometry.width() - width - margin
    max_y = available_geometry.top() + available_geometry.height() - height - margin
    if max_x < min_x:
        max_x = min_x
    if max_y < min_y:
        max_y = min_y

    x = preferred_center.x() - width // 2
    y = preferred_center.y() - height // 2
    x = min(max(x, min_x), max_x)
    y = min(max(y, min_y), max_y)
    return QRect(x, y, width, height)


class SyncPanelDialog(QDialog):
    autoSyncToggled = Signal(bool)

    def __init__(
        self,
        parent=None,
        initial_status_text: str = "同步状态: 未开始",
        existing_book_paths: List[str] | None = None,
        missing_book_entries: Dict[str, Dict[str, object]] | None = None,
        initial_auto_sync_enabled: bool = False,
        cloud_local_books: List[Dict[str, object]] | None = None,
        cloud_remote_books: List[Dict[str, object]] | None = None,
        cloud_used_bytes: int = 0,
        cloud_quota_bytes: int = CLOUD_LIBRARY_QUOTA_BYTES,
        cloud_status_text: str = "",
        cloud_membership_status: str = "free",
        cloud_is_member: bool = False,
    ):
        super().__init__(parent)
        self.setWindowTitle("同步中心")
        self.resize(760, 560)
        self.setMinimumSize(700, 520)

        self.selected_action: str = ""
        self.auto_sync_enabled: bool = bool(initial_auto_sync_enabled)
        self.auto_sync_changed: bool = False
        self.local_scan_folder: str = ""
        self.local_scan_total_files: int = 0
        self.local_scan_existing_files: List[str] = []
        self.local_scan_missing_files: List[str] = []
        self.local_scan_new_files: List[str] = []
        self.local_scan_vector_dirs: List[str] = []
        self.cloud_selected_upload_paths: List[str] = []
        self.cloud_selected_download_ids: List[str] = []
        self.cloud_quota_bytes = max(1, int(cloud_quota_bytes or CLOUD_LIBRARY_QUOTA_BYTES))
        self.cloud_used_bytes = max(0, int(cloud_used_bytes or 0))
        self._cloud_local_books = [dict(item) for item in (cloud_local_books or []) if isinstance(item, dict)]
        self._cloud_remote_books = [dict(item) for item in (cloud_remote_books or []) if isinstance(item, dict)]
        self._cloud_status_text = str(cloud_status_text or "").strip()
        self.cloud_membership_status = str(cloud_membership_status or "free").strip().lower()
        self.cloud_is_member = bool(cloud_is_member or self.cloud_membership_status in {"member", "premium", "pro", "cloud_pro", "cloud"})

        self._known_book_paths = {
            self._norm_local_path(path)
            for path in (existing_book_paths or [])
            if str(path).strip()
        }
        self._broken_local_filenames: set[str] = {
            os.path.basename(str(path or "")).strip().lower()
            for path in (existing_book_paths or [])
            if str(path).strip() and (not os.path.exists(str(path)))
        }
        self._missing_name_to_ids: Dict[str, List[str]] = {}
        self._missing_id_to_format: Dict[str, str] = {}
        for book_id, payload in (missing_book_entries or {}).items():
            if not isinstance(payload, dict):
                continue
            filename = str(payload.get("book.filename", "")).strip().lower()
            if not filename:
                continue
            clean_id = str(book_id).strip()
            document_format = str(payload.get("book.document_format", "") or "").strip().lower()
            if document_format not in {"pdf", "epub"}:
                document_format = "epub" if filename.endswith(".epub") else "pdf"
            self._missing_name_to_ids.setdefault(filename, []).append(clean_id)
            self._missing_id_to_format[clean_id] = document_format

        self.setStyleSheet(
            """
            QDialog {
                background: #171a1f;
                color: #d8dee9;
            }
            QWidget {
                background: #171a1f;
                color: #d8dee9;
            }
            QLabel#syncTitle {
                font-size: 22px;
                font-weight: 700;
                color: #f2f4f8;
                background: transparent;
            }
            QLabel#syncSubtitle {
                font-size: 13px;
                color: #9ba3b3;
                background: transparent;
            }
            QLabel#localScanResult {
                font-size: 12px;
                color: #c7d0df;
                background: transparent;
            }
            QLineEdit#localPathInput {
                border: 1px solid #343d4a;
                border-radius: 8px;
                background: #12151b;
                color: #d8dee9;
                padding: 8px 10px;
            }
            QFrame#syncStatusCard {
                background: #171a1f;
                border: 1px solid #2f3743;
                border-radius: 10px;
            }
            QLabel#syncStatusText {
                font-size: 13px;
                color: #dbe2ef;
                background: transparent;
            }
            QGroupBox {
                font-size: 14px;
                font-weight: 700;
                color: #e9eef7;
                background: #171a1f;
                border: 1px solid #2f3743;
                border-radius: 10px;
                margin-top: 10px;
                padding-top: 12px;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 12px;
                padding: 0 6px;
                color: #c7d0df;
            }
            QTreeWidget {
                border: 1px solid #343d4a;
                border-radius: 8px;
                background: #171a1f;
                alternate-background-color: #171a1f;
                padding: 6px;
            }
            QTreeWidget::item {
                background: transparent;
                border: none;
                padding: 4px 2px;
            }
            QTreeWidget::item:selected {
                background: #222933;
                color: #f2f4f8;
            }
            QPushButton#secondaryAction {
                background: #252d39;
                border: 1px solid #3b4658;
                border-radius: 8px;
                padding: 8px 12px;
                color: #d5deec;
            }
            QPushButton#secondaryAction:hover {
                background: #2b3543;
                border-color: #51607a;
            }
            QPushButton#primarySyncAction {
                background: #2f80ed;
                border: 1px solid #2f80ed;
                border-radius: 8px;
                padding: 10px 18px;
                color: #ffffff;
                font-weight: 700;
            }
            QPushButton#primarySyncAction:hover {
                background: #3c8ff2;
            }
            QPushButton#dangerSubtleAction {
                background: transparent;
                border: 1px solid #4a3440;
                border-radius: 8px;
                padding: 7px 10px;
                color: #c29aa8;
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton#dangerSubtleAction:hover {
                background: #241920;
                border-color: #735064;
                color: #e1b9c7;
            }
            QPushButton#uploadAction {
                background: #2f80ed;
                border: 1px solid #2f80ed;
                border-radius: 8px;
                padding: 10px 16px;
                color: #ffffff;
                font-weight: 700;
            }
            QPushButton#uploadAction:hover {
                background: #3c8ff2;
            }
            QPushButton#downloadAction {
                background: #00a878;
                border: 1px solid #00a878;
                border-radius: 8px;
                padding: 10px 16px;
                color: #ffffff;
                font-weight: 700;
            }
            QPushButton#downloadAction:hover {
                background: #11bb89;
            }
            QPushButton#cancelAction {
                background: transparent;
                border: 1px solid #445064;
                border-radius: 8px;
                padding: 10px 16px;
                color: #c5cedd;
            }
            QPushButton#cancelAction:hover {
                background: #252d39;
            }
            QTabWidget::pane {
                border: 1px solid #343d4a;
                border-radius: 8px;
                background: #171a1f;
                top: -1px;
            }
            QTabBar::tab {
                background: #171a1f;
                color: #9ba3b3;
                border: 1px solid transparent;
                border-bottom: 2px solid transparent;
                padding: 8px 16px;
                font-size: 14px;
                font-weight: 600;
            }
            QTabBar::tab:selected {
                color: #f2f4f8;
                border-bottom: 2px solid #2f80ed;
            }
            QTabBar::tab:hover {
                color: #dbe2ef;
            }
            """
        )

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(22, 20, 22, 20)
        root_layout.setSpacing(12)

        self.tab_widget = QTabWidget()
        root_layout.addWidget(self.tab_widget, 1)

        # Tab: 云端同步
        tab_sync = QWidget()
        sync_layout = QVBoxLayout(tab_sync)
        sync_layout.setContentsMargins(12, 16, 12, 12)
        sync_layout.setSpacing(10)

        subtitle = QLabel("选择同步范围并决定上传或载入策略，高风险操作会触发保护校验")
        subtitle.setObjectName("syncSubtitle")
        subtitle.setWordWrap(True)
        sync_layout.addWidget(subtitle)

        status_card = QFrame()
        status_card.setObjectName("syncStatusCard")
        status_layout = QVBoxLayout(status_card)
        status_layout.setContentsMargins(12, 10, 12, 10)
        status_layout.setSpacing(6)

        self.lbl_status = QLabel(str(initial_status_text or "同步状态: 未开始"))
        self.lbl_status.setObjectName("syncStatusText")
        self.lbl_status.setWordWrap(True)
        status_layout.addWidget(self.lbl_status)

        auto_sync_row = QHBoxLayout()
        auto_sync_label = QLabel("自动同步")
        auto_sync_label.setObjectName("syncSubtitle")
        self.btn_auto_sync_toggle = QPushButton()
        self.btn_auto_sync_toggle.setObjectName("secondaryAction")
        self.btn_auto_sync_toggle.setCheckable(True)
        self.btn_auto_sync_toggle.setChecked(bool(self.auto_sync_enabled))
        self._update_auto_sync_toggle_text()
        self.btn_auto_sync_toggle.clicked.connect(self._on_auto_sync_toggle_clicked)
        auto_sync_row.addWidget(auto_sync_label)
        auto_sync_row.addWidget(self.btn_auto_sync_toggle)
        auto_sync_row.addStretch(1)
        status_layout.addLayout(auto_sync_row)

        sync_layout.addWidget(status_card)

        incremental_card = QFrame()
        incremental_card.setObjectName("syncStatusCard")
        incremental_layout = QHBoxLayout(incremental_card)
        incremental_layout.setContentsMargins(12, 10, 12, 10)
        incremental_layout.setSpacing(12)
        incremental_text = QLabel("手动同步会先拉取云端差异，再只上传本地较新的字段；不会整端覆盖。")
        incremental_text.setObjectName("syncSubtitle")
        incremental_text.setWordWrap(True)
        self.btn_incremental_sync = QPushButton("手动同步（增量）")
        self.btn_incremental_sync.setObjectName("primarySyncAction")
        self.btn_incremental_sync.setToolTip("执行一次增量同步：合并云端较新字段并上传本地较新字段")
        self.btn_incremental_sync.clicked.connect(self._on_incremental_sync_clicked)
        incremental_layout.addWidget(incremental_text, 1)
        incremental_layout.addWidget(self.btn_incremental_sync, 0, Qt.AlignmentFlag.AlignRight)
        sync_layout.addWidget(incremental_card)

        scope_group = QGroupBox("高级覆盖范围")
        scope_layout = QVBoxLayout(scope_group)
        scope_layout.setContentsMargins(12, 10, 12, 12)
        scope_layout.setSpacing(8)

        tips = QLabel("以下范围仅用于高级覆盖操作；日常请使用上方“手动同步（增量）”。")
        tips.setWordWrap(True)
        tips.setObjectName("syncSubtitle")
        scope_layout.addWidget(tips)

        self.scope_tree = QTreeWidget()
        self.scope_tree.setHeaderHidden(True)
        self.scope_tree.setRootIsDecorated(True)

        self.item_reading = QTreeWidgetItem(["阅读数据（进度、书签、目录状态）"])
        self.item_reading.setFlags(self.item_reading.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        self.item_reading.setCheckState(0, Qt.CheckState.Checked)

        self.item_settings = QTreeWidgetItem(["设置数据（可展开选择 Tab）"])
        self.item_settings.setFlags(self.item_settings.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        self.item_settings.setCheckState(0, Qt.CheckState.Checked)

        self.item_settings_view = QTreeWidgetItem(["视图设置 Tab"])
        self.item_settings_view.setFlags(self.item_settings_view.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        self.item_settings_view.setCheckState(0, Qt.CheckState.Checked)

        self.item_settings_general = QTreeWidgetItem(["通用设置 Tab"])
        self.item_settings_general.setFlags(self.item_settings_general.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        self.item_settings_general.setCheckState(0, Qt.CheckState.Checked)

        self.item_settings_ocr = QTreeWidgetItem(["OCR 设置"])
        self.item_settings_ocr.setFlags(self.item_settings_ocr.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        self.item_settings_ocr.setCheckState(0, Qt.CheckState.Checked)

        self.item_settings_llm = QTreeWidgetItem(["LLM 设置"])
        self.item_settings_llm.setFlags(self.item_settings_llm.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        self.item_settings_llm.setCheckState(0, Qt.CheckState.Checked)

        self.item_settings_style = QTreeWidgetItem(["样式设置"])
        self.item_settings_style.setFlags(self.item_settings_style.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        self.item_settings_style.setCheckState(0, Qt.CheckState.Checked)

        self.item_settings_shortcuts = QTreeWidgetItem(["快捷键 Tab"])
        self.item_settings_shortcuts.setFlags(self.item_settings_shortcuts.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        self.item_settings_shortcuts.setCheckState(0, Qt.CheckState.Checked)

        self.item_settings.addChild(self.item_settings_view)
        self.item_settings.addChild(self.item_settings_general)
        self.item_settings.addChild(self.item_settings_ocr)
        self.item_settings.addChild(self.item_settings_llm)
        self.item_settings.addChild(self.item_settings_style)
        self.item_settings.addChild(self.item_settings_shortcuts)

        self.item_llm_data = QTreeWidgetItem(["LLM 数据（对话记录、skill、知识记忆）"])
        self.item_llm_data.setFlags(self.item_llm_data.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        self.item_llm_data.setCheckState(0, Qt.CheckState.Checked)

        self.item_llm_conversations = QTreeWidgetItem(["对话记录（当前会话、历史会话、提问历史）"])
        self.item_llm_conversations.setFlags(self.item_llm_conversations.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        self.item_llm_conversations.setCheckState(0, Qt.CheckState.Checked)

        self.item_llm_knowledge = QTreeWidgetItem(["知识记忆（笔记、术语、复习与知识树）"])
        self.item_llm_knowledge.setFlags(self.item_llm_knowledge.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        self.item_llm_knowledge.setCheckState(0, Qt.CheckState.Checked)

        self.item_llm_skills = QTreeWidgetItem(["Skill 记忆（单书 skill、全局 skill）"])
        self.item_llm_skills.setFlags(self.item_llm_skills.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        self.item_llm_skills.setCheckState(0, Qt.CheckState.Checked)

        self.item_llm_local_skill_packages = QTreeWidgetItem(["本地 Skill 包（skills 文件夹中的 skill.json）"])
        self.item_llm_local_skill_packages.setFlags(self.item_llm_local_skill_packages.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        self.item_llm_local_skill_packages.setCheckState(0, Qt.CheckState.Checked)

        self.item_llm_data.addChild(self.item_llm_conversations)
        self.item_llm_data.addChild(self.item_llm_knowledge)
        self.item_llm_data.addChild(self.item_llm_skills)
        self.item_llm_data.addChild(self.item_llm_local_skill_packages)

        self.item_exam_data = QTreeWidgetItem(["考试数据（考试档案、章节计划、练习记录、错题、掌握度等）"])
        self.item_exam_data.setFlags(self.item_exam_data.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        self.item_exam_data.setCheckState(0, Qt.CheckState.Checked)

        self.scope_tree.addTopLevelItem(self.item_reading)
        self.scope_tree.addTopLevelItem(self.item_settings)
        self.scope_tree.addTopLevelItem(self.item_llm_data)
        self.scope_tree.addTopLevelItem(self.item_exam_data)
        self.scope_tree.expandItem(self.item_settings)
        self.scope_tree.expandItem(self.item_llm_data)
        self.scope_tree.itemChanged.connect(self._on_scope_tree_changed)
        scope_layout.addWidget(self.scope_tree, 1)

        preset_row = QHBoxLayout()
        btn_all = QPushButton("全选")
        btn_all.setObjectName("secondaryAction")
        btn_all.clicked.connect(self._select_all_scope)
        btn_reading_only = QPushButton("仅读书数据")
        btn_reading_only.setObjectName("secondaryAction")
        btn_reading_only.clicked.connect(self._select_reading_only)
        btn_settings_only = QPushButton("仅设置数据")
        btn_settings_only.setObjectName("secondaryAction")
        btn_settings_only.clicked.connect(self._select_settings_only)
        btn_llm_data_only = QPushButton("仅 LLM 数据")
        btn_llm_data_only.setObjectName("secondaryAction")
        btn_llm_data_only.clicked.connect(self._select_llm_data_only)
        preset_row.addWidget(btn_all)
        preset_row.addWidget(btn_reading_only)
        preset_row.addWidget(btn_settings_only)
        preset_row.addWidget(btn_llm_data_only)
        preset_row.addStretch(1)
        scope_layout.addLayout(preset_row)

        sync_layout.addWidget(scope_group, 1)

        danger_group = QGroupBox("高级覆盖操作")
        danger_layout = QVBoxLayout(danger_group)
        danger_layout.setContentsMargins(12, 10, 12, 12)
        danger_layout.setSpacing(8)
        danger_tips = QLabel("仅在迁移或排障时使用。覆盖会用一端的整份数据替换另一端，可能丢失另一端较新的更改。")
        danger_tips.setObjectName("syncSubtitle")
        danger_tips.setWordWrap(True)
        danger_layout.addWidget(danger_tips)
        action_row = QHBoxLayout()
        btn_upload = QPushButton("覆盖云端...")
        btn_upload.setObjectName("dangerSubtleAction")
        btn_upload.setToolTip("用本地数据覆盖云端数据，执行前会再次确认")
        btn_upload.clicked.connect(self._on_upload_clicked)
        btn_download = QPushButton("覆盖本地...")
        btn_download.setObjectName("dangerSubtleAction")
        btn_download.setToolTip("用云端数据覆盖本地数据，执行前会再次确认")
        btn_download.clicked.connect(self._on_download_clicked)

        action_row.addStretch(1)
        action_row.addWidget(btn_upload)
        action_row.addWidget(btn_download)
        danger_layout.addLayout(action_row)
        sync_layout.addWidget(danger_group)

        tab_local = QWidget()
        local_layout = QVBoxLayout(tab_local)
        local_layout.setContentsMargins(12, 16, 12, 12)
        local_layout.setSpacing(10)

        local_tips = QLabel(
            "从本地文件夹扫描书籍文件：识别“可补齐缺失同步书籍”的文件，以及“书架中全新书籍”的文件。"
        )
        local_tips.setWordWrap(True)
        local_tips.setObjectName("syncSubtitle")
        local_layout.addWidget(local_tips)

        local_path_row = QHBoxLayout()
        self.edit_local_folder = QLineEdit()
        self.edit_local_folder.setObjectName("localPathInput")
        self.edit_local_folder.setPlaceholderText("请选择需要扫描的文件夹")
        self.edit_local_folder.setReadOnly(True)
        btn_pick_local = QPushButton("选择文件夹")
        btn_pick_local.setObjectName("secondaryAction")
        btn_pick_local.clicked.connect(self._pick_local_folder)
        btn_scan_local = QPushButton("扫描书籍")
        btn_scan_local.setObjectName("secondaryAction")
        btn_scan_local.clicked.connect(self._scan_local_folder)
        local_path_row.addWidget(self.edit_local_folder, 1)
        local_path_row.addWidget(btn_pick_local)
        local_path_row.addWidget(btn_scan_local)
        local_layout.addLayout(local_path_row)

        self.lbl_local_scan_result = QLabel("扫描结果: 未开始")
        self.lbl_local_scan_result.setObjectName("localScanResult")
        self.lbl_local_scan_result.setWordWrap(True)
        local_layout.addWidget(self.lbl_local_scan_result)

        local_action_row = QHBoxLayout()
        btn_import_missing = QPushButton("导入缺失书籍")
        btn_import_missing.setObjectName("downloadAction")
        btn_import_missing.clicked.connect(self._on_import_missing_clicked)
        btn_import_all = QPushButton("导入全部扫描结果")
        btn_import_all.setObjectName("uploadAction")
        btn_import_all.clicked.connect(self._on_import_all_clicked)
        local_action_row.addWidget(btn_import_missing)
        local_action_row.addWidget(btn_import_all)
        local_action_row.addStretch(1)
        local_layout.addLayout(local_action_row)
        local_layout.addStretch(1)

        tab_cloud = QWidget()
        cloud_layout = QVBoxLayout(tab_cloud)
        cloud_layout.setContentsMargins(12, 16, 12, 12)
        cloud_layout.setSpacing(10)

        cloud_tips = QLabel("云书库只允许上传当前书架中已有的本地书籍；免费账号容量 100 MB，会员账号容量 200 MB。")
        cloud_tips.setObjectName("syncSubtitle")
        cloud_tips.setWordWrap(True)
        cloud_layout.addWidget(cloud_tips)

        self.lbl_cloud_quota = QLabel("")
        self.lbl_cloud_quota.setObjectName("localScanResult")
        self.lbl_cloud_quota.setWordWrap(True)
        cloud_layout.addWidget(self.lbl_cloud_quota)

        cloud_lists_row = QHBoxLayout()
        cloud_lists_row.setSpacing(12)

        local_cloud_group = QGroupBox("本地书架")
        local_cloud_layout = QVBoxLayout(local_cloud_group)
        local_cloud_layout.setContentsMargins(12, 10, 12, 12)
        local_cloud_layout.setSpacing(8)
        self.cloud_local_tree = QTreeWidget()
        self.cloud_local_tree.setColumnCount(3)
        self.cloud_local_tree.setHeaderLabels(["书籍", "大小", "状态"])
        self.cloud_local_tree.setRootIsDecorated(False)
        local_cloud_layout.addWidget(self.cloud_local_tree, 1)
        btn_cloud_upload = QPushButton("上传选中书籍")
        btn_cloud_upload.setObjectName("uploadAction")
        btn_cloud_upload.clicked.connect(self._on_cloud_upload_clicked)
        local_cloud_layout.addWidget(btn_cloud_upload)

        remote_cloud_group = QGroupBox("云端书库")
        remote_cloud_layout = QVBoxLayout(remote_cloud_group)
        remote_cloud_layout.setContentsMargins(12, 10, 12, 12)
        remote_cloud_layout.setSpacing(8)
        self.cloud_remote_tree = QTreeWidget()
        self.cloud_remote_tree.setColumnCount(3)
        self.cloud_remote_tree.setHeaderLabels(["书籍", "大小", "上传时间"])
        self.cloud_remote_tree.setRootIsDecorated(False)
        remote_cloud_layout.addWidget(self.cloud_remote_tree, 1)
        btn_cloud_download = QPushButton("下载选中书籍")
        btn_cloud_download.setObjectName("downloadAction")
        btn_cloud_download.clicked.connect(self._on_cloud_download_clicked)
        remote_cloud_layout.addWidget(btn_cloud_download)

        cloud_lists_row.addWidget(local_cloud_group, 1)
        cloud_lists_row.addWidget(remote_cloud_group, 1)
        cloud_layout.addLayout(cloud_lists_row, 1)

        self._populate_cloud_library_tab()

        self.tab_widget.addTab(tab_sync, "云端同步")
        self.tab_widget.addTab(tab_local, "本地书籍导入")
        self.tab_widget.addTab(tab_cloud, "云书库")

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self._ensure_visible_on_screen)

    def _ensure_visible_on_screen(self):
        screen = None
        parent_widget = self.parentWidget()
        if parent_widget is not None:
            try:
                parent_handle = parent_widget.window().windowHandle()
                if parent_handle is not None:
                    screen = parent_handle.screen()
            except RuntimeError:
                screen = None

        if screen is None and self.windowHandle() is not None:
            screen = self.windowHandle().screen()
        if screen is None:
            screen = QGuiApplication.screenAt(self.frameGeometry().center())
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        if screen is None:
            return

        available = screen.availableGeometry()
        if parent_widget is not None:
            preferred_center = parent_widget.window().frameGeometry().center()
        else:
            preferred_center = available.center()
        target_rect = _clamp_dialog_rect_to_available(self.size(), available, preferred_center)

        if self.minimumWidth() > target_rect.width() or self.minimumHeight() > target_rect.height():
            self.setMinimumSize(
                min(self.minimumWidth(), target_rect.width()),
                min(self.minimumHeight(), target_rect.height()),
            )
        if self.size() != target_rect.size():
            self.resize(target_rect.size())
        self.move(target_rect.topLeft())

    @staticmethod
    def _format_bytes(value: object) -> str:
        try:
            size = max(0, int(str(value).strip()) if value is not None and str(value).strip() else 0)
        except Exception:
            size = 0
        if size >= 1024 * 1024:
            return f"{size / 1024 / 1024:.1f} MB"
        if size >= 1024:
            return f"{size / 1024:.1f} KB"
        return f"{size} B"

    @staticmethod
    def _format_timestamp(value: object) -> str:
        try:
            ts = float(str(value).strip()) if value is not None and str(value).strip() else 0.0
        except Exception:
            ts = 0.0
        if ts <= 0:
            return "-"
        try:
            return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
        except Exception:
            return "-"

    def _cloud_membership_label(self) -> str:
        return "会员账号" if bool(self.cloud_is_member) else "免费账号"

    def _populate_cloud_library_tab(self):
        if not hasattr(self, "cloud_local_tree") or not hasattr(self, "cloud_remote_tree"):
            return

        self.cloud_local_tree.clear()
        self.cloud_remote_tree.clear()

        remote_ids = {
            str(item.get("book_id", "") or "").strip()
            for item in self._cloud_remote_books
            if str(item.get("book_id", "") or "").strip()
        }

        for payload in self._cloud_local_books:
            title = str(payload.get("title", "") or payload.get("filename", "") or "未命名书籍")
            byte_size = int(str(payload.get("byte_size", "")).strip()) if str(payload.get("byte_size", "")).strip() else 0
            book_id = str(payload.get("book_id", "") or "").strip()
            status = "已在云端" if book_id and book_id in remote_ids else "可上传"
            item = QTreeWidgetItem([title, self._format_bytes(byte_size), status])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Unchecked)
            item.setData(0, Qt.ItemDataRole.UserRole, str(payload.get("filepath", "") or ""))
            item.setData(1, Qt.ItemDataRole.UserRole, byte_size)
            item.setData(2, Qt.ItemDataRole.UserRole, book_id)
            self.cloud_local_tree.addTopLevelItem(item)

        for payload in self._cloud_remote_books:
            title = str(payload.get("filename", "") or payload.get("title", "") or "未命名书籍")
            byte_size = int(str(payload.get("byte_size", "")).strip()) if str(payload.get("byte_size", "")).strip() else 0
            uploaded_at = payload.get("uploaded_at", payload.get("updated_at", 0.0))
            item = QTreeWidgetItem([title, self._format_bytes(byte_size), self._format_timestamp(uploaded_at)])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Unchecked)
            item.setData(0, Qt.ItemDataRole.UserRole, str(payload.get("book_id", "") or ""))
            item.setData(1, Qt.ItemDataRole.UserRole, byte_size)
            self.cloud_remote_tree.addTopLevelItem(item)

        used_text = self._format_bytes(self.cloud_used_bytes)
        quota_text = self._format_bytes(self.cloud_quota_bytes)
        status_suffix = f"；{self._cloud_status_text}" if self._cloud_status_text else ""
        self.lbl_cloud_quota.setText(
            f"云书库容量: 已用 {used_text} / {quota_text}，"
            f"本地可上传 {len(self._cloud_local_books)} 本，云端已有 {len(self._cloud_remote_books)} 本{status_suffix}"
        )

        self.lbl_cloud_quota.setText(f"{self._cloud_membership_label()} · {self.lbl_cloud_quota.text()}")

        for tree in (self.cloud_local_tree, self.cloud_remote_tree):
            for column in range(tree.columnCount()):
                tree.resizeColumnToContents(column)

    def update_cloud_library_state(
        self,
        remote_books: List[Dict[str, object]] | None = None,
        used_bytes: int = 0,
        quota_bytes: int = CLOUD_LIBRARY_QUOTA_BYTES,
        status_text: str = "",
        membership_status: str = "free",
        is_member: bool = False,
    ):
        self._cloud_remote_books = [dict(item) for item in (remote_books or []) if isinstance(item, dict)]
        self.cloud_used_bytes = max(0, int(used_bytes or 0))
        self.cloud_quota_bytes = max(1, int(quota_bytes or CLOUD_LIBRARY_QUOTA_BYTES))
        self._cloud_status_text = str(status_text or "").strip()
        self.cloud_membership_status = str(membership_status or "free").strip().lower()
        self.cloud_is_member = bool(is_member or self.cloud_membership_status in {"member", "premium", "pro", "cloud_pro", "cloud"})
        self.cloud_selected_download_ids = []
        self._populate_cloud_library_tab()

    def _checked_cloud_upload_paths(self) -> List[str]:
        paths: List[str] = []
        total = self.cloud_local_tree.topLevelItemCount() if hasattr(self, "cloud_local_tree") else 0
        for index in range(total):
            item = self.cloud_local_tree.topLevelItem(index)
            if item is None:
                continue
            if item.checkState(0) != Qt.CheckState.Checked:
                continue
            path = str(item.data(0, Qt.ItemDataRole.UserRole) or "").strip()
            if path:
                paths.append(path)
        return paths

    def _checked_cloud_download_ids(self) -> List[str]:
        book_ids: List[str] = []
        total = self.cloud_remote_tree.topLevelItemCount() if hasattr(self, "cloud_remote_tree") else 0
        for index in range(total):
            item = self.cloud_remote_tree.topLevelItem(index)
            if item is None:
                continue
            if item.checkState(0) != Qt.CheckState.Checked:
                continue
            book_id = str(item.data(0, Qt.ItemDataRole.UserRole) or "").strip()
            if book_id:
                book_ids.append(book_id)
        return book_ids

    def build_cloud_library_payload(self) -> Dict[str, object]:
        return {
            "upload_paths": list(self.cloud_selected_upload_paths),
            "download_book_ids": list(self.cloud_selected_download_ids),
        }

    def _on_cloud_upload_clicked(self):
        paths = self._checked_cloud_upload_paths()
        if not paths:
            QMessageBox.information(self, "未选择书籍", "请先在本地书架列表中勾选要上传的书籍。")
            return

        selected_bytes = 0
        remote_sizes = {
            str(item.get("book_id", "") or "").strip(): int(str(item.get("byte_size", "")).strip()) if str(item.get("byte_size", "")).strip() else 0
            for item in self._cloud_remote_books
            if isinstance(item, dict)
        }
        replacing_bytes = 0
        for index in range(self.cloud_local_tree.topLevelItemCount()):
            item = self.cloud_local_tree.topLevelItem(index)
            if item is None:
                continue
            if item.checkState(0) != Qt.CheckState.Checked:
                continue
            raw_item_size = item.data(1, Qt.ItemDataRole.UserRole)
            selected_bytes += int(str(raw_item_size).strip()) if raw_item_size is not None and str(raw_item_size).strip() else 0
            book_id = str(item.data(2, Qt.ItemDataRole.UserRole) or "").strip()
            replacing_bytes += remote_sizes.get(book_id, 0)

        if self.cloud_used_bytes - replacing_bytes + selected_bytes > self.cloud_quota_bytes:
            QMessageBox.warning(
                self,
                "云书库空间不足",
                (
                    f"云端最多保存 {self._format_bytes(self.cloud_quota_bytes)} 书籍；"
                    f"当前已用 {self._format_bytes(self.cloud_used_bytes)}，"
                    f"本次选择 {self._format_bytes(selected_bytes)}。"
                ),
            )
            return

        self.cloud_selected_upload_paths = paths
        self.cloud_selected_download_ids = []
        self.selected_action = "cloud_upload"
        self.accept()

    def _on_cloud_download_clicked(self):
        book_ids = self._checked_cloud_download_ids()
        if not book_ids:
            QMessageBox.information(self, "未选择书籍", "请先在云端书库列表中勾选要下载的书籍。")
            return

        self.cloud_selected_upload_paths = []
        self.cloud_selected_download_ids = book_ids
        self.selected_action = "cloud_download"
        self.accept()

    def _all_settings_children(self) -> tuple[QTreeWidgetItem, ...]:
        return (
            self.item_settings_view,
            self.item_settings_general,
            self.item_settings_ocr,
            self.item_settings_llm,
            self.item_settings_style,
            self.item_settings_shortcuts,
        )

    def _all_llm_data_children(self) -> tuple[QTreeWidgetItem, ...]:
        return (
            self.item_llm_conversations,
            self.item_llm_knowledge,
            self.item_llm_skills,
            self.item_llm_local_skill_packages,
        )

    def _set_settings_children_enabled(self, enabled: bool):
        disabled_flag = Qt.ItemFlag.NoItemFlags
        enabled_flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable
        for item in self._all_settings_children():
            if enabled:
                item.setFlags(enabled_flags)
            else:
                item.setFlags(disabled_flag)

    def _set_llm_data_children_enabled(self, enabled: bool):
        disabled_flag = Qt.ItemFlag.NoItemFlags
        enabled_flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable
        for item in self._all_llm_data_children():
            if enabled:
                item.setFlags(enabled_flags)
            else:
                item.setFlags(disabled_flag)

    def _select_all_scope(self):
        self.item_reading.setCheckState(0, Qt.CheckState.Checked)
        self.item_settings.setCheckState(0, Qt.CheckState.Checked)
        self._set_settings_children_enabled(True)
        for item in self._all_settings_children():
            item.setCheckState(0, Qt.CheckState.Checked)
        self.item_llm_data.setCheckState(0, Qt.CheckState.Checked)
        self._set_llm_data_children_enabled(True)
        for item in self._all_llm_data_children():
            item.setCheckState(0, Qt.CheckState.Checked)
        self.item_exam_data.setCheckState(0, Qt.CheckState.Checked)

    def _select_reading_only(self):
        self.item_reading.setCheckState(0, Qt.CheckState.Checked)
        self.item_settings.setCheckState(0, Qt.CheckState.Unchecked)
        self._set_settings_children_enabled(False)
        for item in self._all_settings_children():
            item.setCheckState(0, Qt.CheckState.Unchecked)
        self.item_llm_data.setCheckState(0, Qt.CheckState.Unchecked)
        self._set_llm_data_children_enabled(False)
        for item in self._all_llm_data_children():
            item.setCheckState(0, Qt.CheckState.Unchecked)
        self.item_exam_data.setCheckState(0, Qt.CheckState.Unchecked)

    def _select_settings_only(self):
        self.item_reading.setCheckState(0, Qt.CheckState.Unchecked)
        self.item_settings.setCheckState(0, Qt.CheckState.Checked)
        self._set_settings_children_enabled(True)
        for item in self._all_settings_children():
            item.setCheckState(0, Qt.CheckState.Checked)
        self.item_llm_data.setCheckState(0, Qt.CheckState.Unchecked)
        self._set_llm_data_children_enabled(False)
        for item in self._all_llm_data_children():
            item.setCheckState(0, Qt.CheckState.Unchecked)
        self.item_exam_data.setCheckState(0, Qt.CheckState.Unchecked)

    def _select_llm_data_only(self):
        self.item_reading.setCheckState(0, Qt.CheckState.Unchecked)
        self.item_settings.setCheckState(0, Qt.CheckState.Unchecked)
        self._set_settings_children_enabled(False)
        for item in self._all_settings_children():
            item.setCheckState(0, Qt.CheckState.Unchecked)
        self.item_llm_data.setCheckState(0, Qt.CheckState.Checked)
        self._set_llm_data_children_enabled(True)
        for item in self._all_llm_data_children():
            item.setCheckState(0, Qt.CheckState.Checked)
        self.item_exam_data.setCheckState(0, Qt.CheckState.Unchecked)

    def _on_scope_tree_changed(self, item: QTreeWidgetItem, _column: int):
        if item is self.item_settings:
            enabled = self.item_settings.checkState(0) == Qt.CheckState.Checked
            self._set_settings_children_enabled(enabled)
            if not enabled:
                for child in self._all_settings_children():
                    child.setCheckState(0, Qt.CheckState.Unchecked)
        if item is self.item_llm_data:
            enabled = self.item_llm_data.checkState(0) == Qt.CheckState.Checked
            self._set_llm_data_children_enabled(enabled)
            if not enabled:
                for child in self._all_llm_data_children():
                    child.setCheckState(0, Qt.CheckState.Unchecked)

    def build_scope(self) -> Dict[str, object]:
        settings_enabled = self.item_settings.checkState(0) == Qt.CheckState.Checked
        llm_data_enabled = self.item_llm_data.checkState(0) == Qt.CheckState.Checked
        return {
            "reading": self.item_reading.checkState(0) == Qt.CheckState.Checked,
            "settings": {
                "view": settings_enabled and self.item_settings_view.checkState(0) == Qt.CheckState.Checked,
                "general": settings_enabled and self.item_settings_general.checkState(0) == Qt.CheckState.Checked,
                "ocr": settings_enabled and self.item_settings_ocr.checkState(0) == Qt.CheckState.Checked,
                "llm": settings_enabled and self.item_settings_llm.checkState(0) == Qt.CheckState.Checked,
                "style": settings_enabled and self.item_settings_style.checkState(0) == Qt.CheckState.Checked,
                "shortcuts": settings_enabled and self.item_settings_shortcuts.checkState(0) == Qt.CheckState.Checked,
            },
            "llm_data": {
                "conversations": llm_data_enabled and self.item_llm_conversations.checkState(0) == Qt.CheckState.Checked,
                "knowledge": llm_data_enabled and self.item_llm_knowledge.checkState(0) == Qt.CheckState.Checked,
                "skills": llm_data_enabled and self.item_llm_skills.checkState(0) == Qt.CheckState.Checked,
                "local_skill_packages": llm_data_enabled and self.item_llm_local_skill_packages.checkState(0) == Qt.CheckState.Checked,
            },
            "exam_data": self.item_exam_data.checkState(0) == Qt.CheckState.Checked,
        }

    def _validate_scope(self) -> bool:
        scope = self.build_scope()
        if bool(scope.get("reading", False)):
            return True
        settings = scope.get("settings", {}) if isinstance(scope, dict) else {}
        if isinstance(settings, dict) and any(bool(v) for v in settings.values()):
            return True
        llm_data = scope.get("llm_data", {}) if isinstance(scope, dict) else {}
        if isinstance(llm_data, dict) and any(bool(v) for v in llm_data.values()):
            return True
        if bool(scope.get("exam_data", False)):
            return True

        QMessageBox.warning(self, "未选择数据", "请至少选择一项要同步的数据。")
        return False

    def _on_upload_clicked(self):
        if not self._validate_scope():
            return
        self.selected_action = "upload"
        self.accept()

    def _on_download_clicked(self):
        if not self._validate_scope():
            return
        self.selected_action = "download"
        self.accept()

    def _on_incremental_sync_clicked(self):
        self.selected_action = "sync"
        self.accept()

    @staticmethod
    def _norm_local_path(path: str) -> str:
        raw = str(path or "").strip()
        if not raw:
            return ""
        try:
            norm = os.path.normpath(raw)
        except Exception:
            norm = raw
        if os.name == "nt":
            norm = norm.lower()
        return norm

    @staticmethod
    def _collect_pdf_files(folder: str) -> List[str]:
        root = str(folder or "").strip()
        if not root or (not os.path.isdir(root)):
            return []

        results: List[str] = []
        for current_root, _, files in os.walk(root):
            for name in files:
                if not str(name).lower().endswith((".pdf", ".epub")):
                    continue
                results.append(os.path.join(current_root, name))
        return results

    @staticmethod
    def _collect_vector_library_dirs(folder: str) -> List[str]:
        root = str(folder or "").strip()
        if not root or (not os.path.isdir(root)):
            return []

        results: List[str] = []
        seen_norm_paths: set[str] = set()
        for current_root, dirs, files in os.walk(root):
            if "chroma.sqlite3" not in {str(name).lower() for name in files}:
                continue
            try:
                clean_path = os.path.normpath(current_root)
            except Exception:
                clean_path = current_root
            norm_path = SyncPanelDialog._norm_local_path(clean_path)
            if norm_path and norm_path not in seen_norm_paths:
                seen_norm_paths.add(norm_path)
                results.append(clean_path)
            dirs[:] = []
        return results

    def _pick_local_folder(self):
        selected = QFileDialog.getExistingDirectory(self, "选择包含书籍文件的文件夹", self.local_scan_folder or "")
        clean = str(selected or "").strip()
        if not clean:
            return
        self.local_scan_folder = clean
        self.edit_local_folder.setText(clean)

    def _scan_local_folder(self):
        folder = str(self.edit_local_folder.text() or "").strip() or self.local_scan_folder
        if not folder:
            QMessageBox.information(self, "未选择文件夹", "请先选择一个本地文件夹。")
            return
        if not os.path.isdir(folder):
            QMessageBox.warning(self, "文件夹不存在", "所选文件夹不存在或不可访问。")
            return

        self.local_scan_folder = folder
        all_pdf_paths = self._collect_pdf_files(folder)
        vector_dirs = self._collect_vector_library_dirs(folder)
        existing_files, missing_files, new_files = self._classify_pdf_paths(all_pdf_paths)

        self.local_scan_total_files = len(all_pdf_paths)
        self.local_scan_existing_files = existing_files
        self.local_scan_missing_files = missing_files
        self.local_scan_new_files = new_files
        self.local_scan_vector_dirs = vector_dirs
        self.lbl_local_scan_result.setText(
            f"扫描结果: 共有 {len(all_pdf_paths)} 本，"
            f"已有 {len(existing_files)} 本，"
            f"新书 {len(new_files)} 本，"
            f"缺失 {len(missing_files)} 本。"
        )

        self.lbl_local_scan_result.setText(
            f"{self.lbl_local_scan_result.text()} 向量库 {len(vector_dirs)} 个。"
        )

    def _classify_pdf_paths(self, pdf_paths: List[str]) -> tuple[List[str], List[str], List[str]]:
        existing_files: List[str] = []
        missing_files: List[str] = []
        new_files: List[str] = []
        seen_norm_paths: set[str] = set()
        used_missing_ids: set[str] = set()

        for path in pdf_paths:
            clean_path = str(path or "").strip()
            if not clean_path:
                continue
            norm_path = self._norm_local_path(clean_path)
            if not norm_path or norm_path in seen_norm_paths:
                continue
            seen_norm_paths.add(norm_path)

            if norm_path in self._known_book_paths:
                existing_files.append(clean_path)
                continue

            filename = os.path.basename(clean_path).strip().lower()
            local_format = "epub" if filename.endswith(".epub") else "pdf"
            matched_missing = False
            if filename:
                for missing_id in self._missing_name_to_ids.get(filename, []):
                    if missing_id in used_missing_ids:
                        continue
                    missing_format = self._missing_id_to_format.get(missing_id, local_format)
                    if missing_format != local_format:
                        continue
                    used_missing_ids.add(missing_id)
                    matched_missing = True
                    break

                # 本地已有书籍若仅发生路径变化（旧路径失效），按缺失类处理以便后续迁移。
                if (not matched_missing) and filename in self._broken_local_filenames:
                    matched_missing = True

            if matched_missing:
                missing_files.append(clean_path)
            else:
                new_files.append(clean_path)

        return existing_files, missing_files, new_files

    def _ensure_local_scan_ready(self, require_missing: bool = False) -> bool:
        if not self.local_scan_folder:
            QMessageBox.information(self, "未扫描", "请先选择文件夹并执行扫描。")
            return False

        total_classified = (
            len(self.local_scan_missing_files)
            + len(self.local_scan_new_files)
            + len(self.local_scan_vector_dirs)
        )
        if total_classified <= 0:
            QMessageBox.information(self, "无可导入文件", "扫描结果为空，请确认文件夹中包含 PDF 或 EPUB。")
            return False

        if require_missing and (not self.local_scan_missing_files):
            QMessageBox.information(self, "无缺失书籍", "未找到可补齐缺失书籍的文件。")
            return False

        return True

    def build_local_import_payload(self) -> Dict[str, object]:
        return {
            "folder": str(self.local_scan_folder or ""),
            "total": int(self.local_scan_total_files),
            "missing_files": list(self.local_scan_missing_files),
            "new_files": list(self.local_scan_new_files),
            "vector_dirs": list(self.local_scan_vector_dirs),
        }

    def _on_import_missing_clicked(self):
        if not self._ensure_local_scan_ready(require_missing=True):
            return
        self.selected_action = "import_local_missing"
        self.accept()

    def _on_import_all_clicked(self):
        if not self._ensure_local_scan_ready(require_missing=False):
            return
        self.selected_action = "import_local_all"
        self.accept()

    def _update_auto_sync_toggle_text(self):
        if not hasattr(self, "btn_auto_sync_toggle"):
            return
        self.btn_auto_sync_toggle.setText("已开启" if bool(self.auto_sync_enabled) else "已关闭")

    def _on_auto_sync_toggle_clicked(self, checked: bool):
        new_value = bool(checked)
        if new_value != bool(self.auto_sync_enabled):
            self.auto_sync_changed = True
        self.auto_sync_enabled = new_value
        self._update_auto_sync_toggle_text()
        self.autoSyncToggled.emit(new_value)
