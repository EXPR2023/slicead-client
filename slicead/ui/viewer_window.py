import fitz  # 重新引入 fitz 依赖
from PIL import Image
import io
import json
import os
import re
import sqlite3
import time
from dataclasses import dataclass
from typing import Any

from slicead.app import debug
from slicead.infrastructure.mupdf_logging import configure_mupdf_logging

configure_mupdf_logging()

from PySide6.QtWidgets import (QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
                               QPushButton, QLabel, QSplitter, QTabWidget, QToolBar,
                               QListWidget, QListWidgetItem, QTreeWidget, QTreeWidgetItem, QStyle,
                               QToolButton,
                               QInputDialog, QMessageBox, QMenu, QLineEdit, QProgressBar, QFileDialog,
                               QDockWidget, QComboBox,
                               QSizePolicy, QDialog, QFrame, QTextEdit, QColorDialog, QRubberBand)
from PySide6.QtPdf import QPdfDocument
from PySide6.QtPdfWidgets import QPdfView
from PySide6.QtCore import Qt, QUrl, Slot, QPointF, QTimer, QEvent, QSize, QPoint, Signal, QRect, QRectF
from PySide6.QtGui import (
    QAction,
    QImage,
    QKeyEvent,
    QWheelEvent,
    QCursor,
    QColor,
    QKeySequence,
    QShortcut,
    QIcon,
    QPainter,
    QPixmap,
    QPen,
    QBrush,
    QPolygonF,
    QGuiApplication,
    QDesktopServices,
)
from PySide6.QtSvg import QSvgRenderer

# 引入设置对话框
from .settings_dialog import SettingsDialog
# 引入文字选择覆盖层
from .text_selection_overlay import TextSelectionOverlay
from .toc_editor_dialog import TOCEditorDialog
from .reader_adapters import create_reader_adapter
# 引入工具与组件
from .utils.color_extractor import PageColorExtractor
from .widgets.viewer_sidebar import ViewerSidebar
from slicead.application.utils.action_journal import ActionJournal
from slicead.application.knowledge.reader_adapter import AnnotationRequest
from slicead.application.knowledge.reading_models import ReadingPosition
from slicead.data.epub_annotation_repository import EpubAnnotationRepository
from slicead.infrastructure.epub_service import EpubService
from slicead.resources.paths import get_resource_path
from slicead.ui.i18n import apply_i18n_to_widget


@dataclass(frozen=True)
class ActiveQuickSwitchAnchor:
    page_index: int
    h_scroll: int
    v_scroll: int


class LlmChatDockWidget(QDockWidget):
    widthChanged = Signal(int)
    WIDTH_JITTER_TOLERANCE = 8

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._stable_width = 0
        self._stable_width_restore_pending = False
        self._stable_width_restore_active = False

    def set_stable_width(self, width: int):
        try:
            width_value = int(width or 0)
        except Exception:
            return False
        if width_value >= 200:
            self._stable_width = width_value

    def stable_width(self) -> int:
        try:
            return int(self._stable_width or 0)
        except Exception:
            return 0

    def _is_minor_width_jitter(self, width: int) -> bool:
        stable_width = self.stable_width()
        if stable_width < 200:
            return False
        if width <= 0 or width == stable_width:
            return False
        return abs(int(width) - stable_width) <= self.WIDTH_JITTER_TOLERANCE

    def _queue_stable_width_restore(self):
        if bool(getattr(self, "_stable_width_restore_pending", False)):
            return False
        self._stable_width_restore_pending = True
        QTimer.singleShot(0, self._restore_stable_width)

    def _restore_stable_width(self):
        self._stable_width_restore_pending = False
        stable_width = self.stable_width()
        if not self._is_minor_width_jitter(int(self.width() or 0)):
            return False
        self._stable_width_restore_active = True
        try:
            self.resize(stable_width, self.height())
        finally:
            self._stable_width_restore_active = False

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width_value = int(self.width())
        if self._is_minor_width_jitter(width_value):
            if not bool(getattr(self, "_stable_width_restore_active", False)):
                self._queue_stable_width_restore()
            self.widthChanged.emit(self.stable_width())
            return
        self.widthChanged.emit(width_value)


LLM_DOCK_TITLEBAR_HEIGHT = 34
LLM_DOCK_TITLEBAR_MARGINS = (10, 4, 6, 4)


class LlmChatDockTitleBar(QWidget):
    workspaceToggleRequested = Signal()
    modeChanged = Signal(str)
    _CONTROL_HEIGHT = 24
    _MODE_COMBO_WIDTH = 104
    _WORKSPACE_BUTTON_WIDTH = 28

    def __init__(self, parent=None):
        super().__init__(parent)
        self._syncing_mode = False
        self.setFixedHeight(LLM_DOCK_TITLEBAR_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(*LLM_DOCK_TITLEBAR_MARGINS)
        layout.setSpacing(8)

        self.title_label = QLabel("对话", self)
        layout.addWidget(self.title_label)
        layout.addStretch(1)

        self.mode_combo = QComboBox(self)
        self.mode_combo.addItem("默认模式", "default")
        self.mode_combo.addItem("引导学习", "socratic")
        self.mode_combo.addItem("应试模式", "exam")
        self.mode_combo.setProperty("slicead.no_arrow_border", True)
        self.mode_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.mode_combo.setFixedHeight(self._CONTROL_HEIGHT)
        self.mode_combo.setMinimumWidth(64)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_combo_changed)
        self.mode_combo.currentIndexChanged.connect(lambda: self.mode_combo.adjustSize())
        layout.addWidget(self.mode_combo)

        self.btn_workspace = QPushButton("", self)
        self.btn_workspace.setProperty("llm_btn_role", "icon_toggle")
        self.btn_workspace.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_workspace.setFixedSize(self._WORKSPACE_BUTTON_WIDTH, self._CONTROL_HEIGHT)
        self.btn_workspace.clicked.connect(self.workspaceToggleRequested.emit)
        layout.addWidget(self.btn_workspace)
        self.apply_sidebar_theme()

    def sizeHint(self):
        hint = super().sizeHint()
        return QSize(max(1, int(hint.width() or 1)), LLM_DOCK_TITLEBAR_HEIGHT)

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        return QSize(max(1, int(hint.width() or 1)), LLM_DOCK_TITLEBAR_HEIGHT)

    def apply_sidebar_theme(self, style_settings=None):
        bg_col = getattr(style_settings, "background_color", "#1e2127") or "#1e2127"
        pri_col = getattr(style_settings, "primary_color", "#4f86f7") or "#4f86f7"
        txt_col = getattr(style_settings, "text_color", "#d1d5db") or "#d1d5db"
        sec_col = getattr(style_settings, "secondary_color", "#2b2d31") or "#2b2d31"

        self.title_label.setStyleSheet(f"color: {txt_col}; background: transparent; font-weight: 600; font-size: 10pt;")
        self.mode_combo.setStyleSheet(
            f"QComboBox {{ background: rgba(255,255,255,0.03); color: {txt_col}; border: 1px solid {sec_col};"
            " border-radius: 7px; padding: 0 8px; }"
            f"QComboBox:hover {{ background: rgba(255,255,255,0.08); border: 1px solid {pri_col}; }}"
            "QComboBox::drop-down { width: 0px; border: none; background: transparent; }"
            "QComboBox::down-arrow { image: none; width: 0px; height: 0px; }"
        )
        self.btn_workspace.setStyleSheet(
            f"QPushButton {{ background: rgba(255,255,255,0.03); border: 1px solid {sec_col}; border-radius: 7px; padding: 0; }}"
            f"QPushButton:hover {{ background: rgba(255,255,255,0.08); border: 1px solid {pri_col}; }}"
            f"QPushButton:pressed {{ background: rgba(255,255,255,0.12); border: 1px solid {pri_col}; }}"
            f"QPushButton:focus {{ border: 1px solid {pri_col}; }}"
            f"QPushButton:disabled {{ background: rgba(255,255,255,0.02); border: 1px solid {sec_col}; }}"
            f"QPushButton[llm_toggle_active='true'] {{ background: rgba(79,134,247,0.16); border: 1px solid {pri_col}; }}"
        )
        self.setStyleSheet(f"background: {bg_col}; border-bottom: 1px solid {sec_col};")
        self.setFixedHeight(LLM_DOCK_TITLEBAR_HEIGHT)
        self.updateGeometry()

    def _on_mode_combo_changed(self, _index: int):
        if self._syncing_mode:
            return
        mode = str(self.mode_combo.currentData() or "default")
        self.modeChanged.emit(mode)

    def set_mode(self, mode: str):
        clean_mode = str(mode or "default").strip().lower()
        if clean_mode == "review":
            clean_mode = "exam"
        if clean_mode not in {"default", "socratic", "exam"}:
            clean_mode = "default"
        index = self.mode_combo.findData(clean_mode)
        if index < 0:
            index = 0
        self._syncing_mode = True
        try:
            self.mode_combo.setCurrentIndex(index)
        finally:
            self._syncing_mode = False

    def set_mode_enabled(self, enabled: bool):
        self.mode_combo.setEnabled(bool(enabled))

    def set_mode_widget(self, combo: QComboBox | None):
        if combo is None:
            return
        self.set_mode(str(combo.currentData() or "default"))


class LlmWorkspaceDockTitleBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(LLM_DOCK_TITLEBAR_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(*LLM_DOCK_TITLEBAR_MARGINS)
        layout.setSpacing(8)

        self.title_label = QLabel("功能区", self)
        layout.addWidget(self.title_label)
        layout.addStretch(1)
        self.apply_sidebar_theme()

    def sizeHint(self):
        hint = super().sizeHint()
        return QSize(max(1, int(hint.width() or 1)), LLM_DOCK_TITLEBAR_HEIGHT)

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        return QSize(max(1, int(hint.width() or 1)), LLM_DOCK_TITLEBAR_HEIGHT)

    def apply_sidebar_theme(self, style_settings=None):
        bg_col = getattr(style_settings, "background_color", "#1e2127") or "#1e2127"
        txt_col = getattr(style_settings, "text_color", "#d1d5db") or "#d1d5db"
        sec_col = getattr(style_settings, "secondary_color", "#2b2d31") or "#2b2d31"

        self.title_label.setStyleSheet(f"color: {txt_col}; background: transparent; font-weight: 600; font-size: 10pt;")
        self.setStyleSheet(f"background: {bg_col}; border-bottom: 1px solid {sec_col};")
        self.setFixedHeight(LLM_DOCK_TITLEBAR_HEIGHT)
        self.updateGeometry()


class PageJumpLabel(QLabel):
    clicked = Signal()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class ViewerWindow(QMainWindow):
    _HOME_ICON_SVG = """<svg viewBox=\"0 0 1024 1024\" xmlns=\"http://www.w3.org/2000/svg\"><path d=\"M998.656 503.104a22.912 22.912 0 0 1-16.384-6.72L543.808 58.944a47.36 47.36 0 0 0-65.536 0L41.92 496.384a23.296 23.296 0 0 1-32.768 0.064 23.04 23.04 0 0 1 0-32.832L445.504 26.24c34.944-35.008 96.064-34.944 130.944 0l438.464 437.376a23.232 23.232 0 0 1 0.064 32.832 23.36 23.36 0 0 1-16.32 6.656z\" fill=\"#4D4D4D\"></path><path d=\"M755.328 966.528H268.8c-40.832 0-88.064-20.8-120.448-53.184-32.384-32.576-53.312-79.872-53.312-120.576V410.432a23.168 23.168 0 0 1 46.336 0v382.336c0 28.608 16 63.872 39.744 87.68 23.36 23.36 59.456 39.68 87.68 39.68h486.528c24.96 0 49.088-12.544 76.032-39.68 23.36-23.36 28.096-60.608 28.096-87.68V410.432c0-12.736 10.304-23.104 23.168-23.104 12.8 0 23.168 10.304 23.168 23.104v382.336c0 35.968-7.104 85.952-41.6 120.576-36.288 36.16-70.912 53.184-108.864 53.184z\" fill=\"#4D4D4D\"></path><path d=\"M674.24 966.528H349.888v-312.832A162.432 162.432 0 0 1 512.064 491.52a162.432 162.432 0 0 1 162.176 162.176v312.832z m-278.08-46.4h231.744v-266.432c0-63.872-51.968-115.904-115.84-115.904s-115.904 52.032-115.904 115.904v266.432z\" fill=\"#4D4D4D\"></path></svg>"""
    _FOCUS_LINE_ICON_SVG = """<svg viewBox=\"0 0 1024 1024\" xmlns=\"http://www.w3.org/2000/svg\"><path d=\"M515.12 930.87c-56.53 0-111.39-11.08-163.05-32.93-49.88-21.1-94.67-51.29-133.13-89.75-38.46-38.46-68.65-83.25-89.75-133.13C107.34 623.39 96.26 568.53 96.26 512s11.08-111.39 32.93-163.05c21.1-49.88 51.29-94.67 89.75-133.13s83.25-68.65 133.13-89.75c51.66-21.85 106.52-32.93 163.05-32.93 56.53 0 111.39 11.08 163.05 32.93 49.88 21.1 94.67 51.3 133.13 89.75 38.46 38.46 68.65 83.25 89.75 133.13 21.85 51.66 32.93 106.52 32.93 163.05 0 56.53-11.08 111.39-32.93 163.05-21.1 49.88-51.29 94.67-89.75 133.13-38.46 38.46-83.25 68.65-133.13 89.75-51.66 21.86-106.52 32.94-163.05 32.94z m0-761.74c-189.06 0-342.87 153.81-342.87 342.87s153.81 342.87 342.87 342.87S857.99 701.06 857.99 512 704.18 169.13 515.12 169.13z\" fill=\"#2A2A2A\"></path><path d=\"M512 383.16c-20.99 0-38-17.01-38-38V47.92c0-20.99 17.01-38 38-38s38 17.01 38 38v297.24c0 20.98-17.01 38-38 38zM512 1014.08c-20.99 0-38-17.01-38-38V678.84c0-20.99 17.01-38 38-38s38 17.01 38 38v297.24c0 20.99-17.01 38-38 38zM976.08 550H678.84c-20.99 0-38-17.01-38-38s17.01-38 38-38h297.24c20.99 0 38 17.01 38 38s-17.01 38-38 38zM345.16 550H47.92c-20.99 0-38-17.01-38-38s17.01-38 38-38h297.24c20.99 0 38 17.01 38 38s-17.02 38-38 38z\" fill=\"#2A2A2A\"></path></svg>"""
    _IMMERSIVE_ICON_SVG = """<svg viewBox=\"0 0 1024 1024\" xmlns=\"http://www.w3.org/2000/svg\"><path d=\"M622.933333 622.933333a30.293333 30.293333 0 0 1 42.666667 0l151.68 151.68V681.173333a30.506667 30.506667 0 0 1 60.8 4.053334v177.066666a21.333333 21.333333 0 0 1-20.053333 16.64h-176.853334a30.72 30.72 0 0 1-26.453333-30.293333v-4.266667a30.72 30.72 0 0 1 30.293333-26.453333h89.386667l-151.466667-151.893333-2.986666-3.413334a30.506667 30.506667 0 0 1 2.986666-39.68z m-221.866666 0a30.506667 30.506667 0 0 1 2.986666 39.68l-2.986666 3.413334-151.68 151.68h89.386666a30.72 30.72 0 0 1 30.293334 26.453333v4.266667a30.72 30.72 0 0 1-26.453334 30.293333H165.333333a21.333333 21.333333 0 0 1-20.053333-16.64v-177.066667a30.506667 30.506667 0 0 1 60.8-4.053333V774.4l151.68-151.68a30.293333 30.293333 0 0 1 42.666667 0zM858.666667 145.066667a21.333333 21.333333 0 0 1 20.053333 16.64v177.066666a30.506667 30.506667 0 0 1-60.8 4.053334V249.386667l-151.893333 151.68a30.506667 30.506667 0 0 1-46.08-39.68l2.986666-3.413334 151.68-151.68h-89.386666a30.72 30.72 0 0 1-30.293334-26.453333v-4.266667a30.72 30.72 0 0 1 26.453334-30.293333h177.493333z m-519.893334 0h4.053334a30.72 30.72 0 0 1 26.453333 30.293333v4.266667a30.72 30.72 0 0 1-30.293333 26.453333h-89.6l151.68 151.68 2.986666 3.413333a30.506667 30.506667 0 0 1-46.08 39.68l-151.68-151.466666V342.826667a30.506667 30.506667 0 0 1-60.8-4.053334v-177.066666a21.333333 21.333333 0 0 1 20.053334-16.64z m0 0\" fill=\"#BFBFBF\"></path></svg>"""
    _QUICK_SWITCH_ICON_SVG = """<svg viewBox=\"0 0 1024 1024\" xmlns=\"http://www.w3.org/2000/svg\"><path d=\"M428.1856 960.00512a40.96512 40.96512 0 0 1-40.6784-45.74208l39.13728-333.30176H310.02112a40.97024 40.97024 0 0 1-40.25344-48.5376l81.92-435.0464a40.96 40.96 0 0 1 40.25344-33.3824h307.2a40.96 40.96 0 0 1 34.7904 62.58176l-145.42336 233.98912h125.47584a40.96 40.96 0 0 1 35.85536 60.76416l-285.7984 517.50912a40.96 40.96 0 0 1-35.85536 21.16608zM359.41376 499.0464h113.28a40.98048 40.98048 0 0 1 40.68352 45.73696l-20.1728 171.8016 151.36768-274.09408h-129.75104a40.96 40.96 0 0 1-34.7904-62.58176L625.45408 145.92H425.91232L359.41376 499.0464z\"></path></svg>"""
    _AI_CHAT_TOGGLE_ICON_SVG = """<svg viewBox=\"0 0 1024 1024\" xmlns=\"http://www.w3.org/2000/svg\"><path d=\"M100.96 763.45V173.1c0-41.29 33.6-74.88 74.88-74.88h495.73c41.28 0 74.88 33.59 74.88 74.88v354.82c0 41.29-33.6 74.88-74.88 74.88H262.89L100.96 763.45z m74.88-614.68c-13.43 0-24.33 10.92-24.33 24.33v469.01l90.55-89.86h429.51c13.43 0 24.33-10.92 24.33-24.33V173.1c0-13.42-10.91-24.33-24.33-24.33H175.84z\" fill=\"#262626\"></path><path d=\"M926.49 895.64L783.02 756.27h-348.2c-37.31 0-67.69-30.37-67.69-67.69v-51.16h50.54v51.16c0 9.46 7.68 17.15 17.14 17.15h368.7l72.42 70.35V385.11c0-9.46-7.68-17.15-17.14-17.15h-82.34v-50.54h82.34c37.31 0 67.69 30.37 67.69 67.69v510.53zM282.8 311.38h69.26v69.26H282.8zM396.14 311.38h69.26v69.26h-69.26zM509.48 311.38h69.26v69.26h-69.26z\" fill=\"#262626\"></path></svg>"""

    def __init__(self, app_controller):
        super().__init__()
        self.app = app_controller
        self.setWindowTitle("Slicead")

        # --- 关键修复：初始化变量，防止启动时 OCR 信号导致崩溃 ---
        self.pdf_filepath = None
        self.document_format = "pdf"
        self.reader_adapter = create_reader_adapter(self, "pdf")
        self._epub_current_location = ""
        self._epub_location_context = {}
        self._epub_selected_text = ""
        self._epub_selected_payload = {}
        self.epub_service = getattr(self.app, "epub_service", None) or EpubService()
        self.epub_annotation_repository = EpubAnnotationRepository(self.app.repository.data_path)

        self.pdf_document = QPdfDocument(self)
        self.pdf_view = QPdfView(self)
        # 阅读区去掉 QPdfView 外框，避免与 splitter 线条叠加造成“粗线”观感。
        self.pdf_view.setFrameShape(QFrame.Shape.NoFrame)
        self.pdf_view.setLineWidth(0)
        self._init_scrollbar_signals()

        self.main_toolbar = QToolBar("主工具栏")

        # --- OCR 相关 UI ---
        self.needs_ocr = False

        # 嵌入式进度条 (默认隐藏)
        self.ocr_progress_widget = QWidget()
        self.ocr_progress_layout = QHBoxLayout(self.ocr_progress_widget)
        self.ocr_progress_layout.setContentsMargins(0, 0, 0, 0)

        self.ocr_label = QLabel("后台处理中...")
        self.ocr_label.setProperty("class", "text-secondary") # 使用全局样式类
        self.ocr_label.setStyleSheet("font-size: 9pt;") # 只保留尺寸设置 (12px -> 9pt)
        
        self.ocr_bar = QProgressBar()
        self.ocr_bar.setFixedWidth(150)
        # 移除硬编码颜色，保留结构样式，颜色在 apply_theme 中动态设置或依赖全局QProgressBar样式
        # 但 QProgressBar 比较特殊，chunk 颜色通常需要指定
        
        # 暂停/继续按钮
        self.btn_ocr_pause = QPushButton("⏸")
        self.btn_ocr_pause.setFixedSize(24, 24)
        self.btn_ocr_pause.setToolTip("暂停/继续")
        # 移除硬编码，使用 class="icon-btn" 或类似逻辑 (ThemeEngine需支持)
        self.btn_ocr_pause.setStyleSheet("QPushButton { border: none; background: transparent; }")
        self.btn_ocr_pause.clicked.connect(self.toggle_ocr_pause)
        
        # 取消按钮
        self.btn_ocr_cancel = QPushButton("✖")
        self.btn_ocr_cancel.setFixedSize(24, 24)
        self.btn_ocr_cancel.setToolTip("取消任务")
        self.btn_ocr_cancel.clicked.connect(self.cancel_ocr_task)

        # 添加组件到布局
        self.ocr_progress_layout.addWidget(self.ocr_label)
        self.ocr_progress_layout.addWidget(self.ocr_bar)
        self.ocr_progress_layout.addWidget(self.btn_ocr_pause)
        self.ocr_progress_layout.addWidget(self.btn_ocr_cancel)
        self.ocr_progress_layout.addSpacing(10)
        
        self.ocr_progress_widget.setVisible(False)

        # --- 状态变量初始化 (防止 AttributeError) ---
        self.quick_switch_origin = -1
        self.quick_switch_destination = -1
        self.is_quick_switch_active = False
        self._is_internal_switch = False
        self._page_mode_switching = False  # 模式切换期间忽略 setPageMode 触发的页码重置
        self._mode_switch_target_page = -1  # 模式切换的目标页码

        # 主动快切锚点（会话内，仅内存态）
        self.active_anchor_start: ActiveQuickSwitchAnchor | None = None
        self.active_anchor_end: ActiveQuickSwitchAnchor | None = None
        self.active_anchor_cycle_state = 0  # 0:未设置, 1:已设置起点, 2:已设置终点
        self.active_anchor_toggle_target = 0  # 0->start, 1->end
        self._active_anchor_invalid_notified = False
        self._focus_line_algorithm = "extend_hold"
        self._action_journal = ActionJournal(name="viewer-ai", max_entries=80)
        self._is_textbox_insert_mode = False
        self._manual_textbox_default_text = "新建文本框"
        self._textbox_editor_widget = None
        self._textbox_editor_page_index = -1
        self._textbox_editor_pdf_x = 0.0
        self._textbox_editor_pdf_y = 0.0
        self._textbox_editor_width = 260.0
        self._textbox_editor_height = 88.0
        self._textbox_editor_target = None
        self._textbox_editor_mode = ""
        self._textbox_editor_event_hosts = []
        self._textbox_draw_origin = None
        self._textbox_draw_band = None
        self._textbox_draw_min_screen_size = 24

        self.is_immersive_mode = False
        self.is_document_loaded = False
        self._shared_fitz_doc: "fitz.Document | None" = None  # 首次加载时共享的文档引用
        self._page_number_standard = "physical"
        self._logical_page_start_physical = 1
        self._logical_page_start_source = "default"

        # 当前阅读页发起的 OCR 任务跟踪（避免处理中途切换/重命名导致 UI 信号匹配失败）
        self._active_ocr_filepath: str | None = None

        # OCR 生成新版本但用户选择“不立即刷新”时：
        # - 仍把库数据迁移到 new_path
        # - 但当前 Viewer 可能还在读 old_path
        # 为避免 close_document 把进度写回 old_path 产生 ghost 记录，这里缓存一个替代路径。
        self._ocr_replacement_for_current: str | None = None
        
        # 记录横向翻页状态 (用于回翻聚焦逻辑)
        # 结构: { page_idx: was_at_bottom (bool) }
        # 当我们从 Page N 翻到 N+1 时，记录 N 的状态。
        # 如果 was_at_bottom=True，说明是从页尾翻过去的。回翻时应聚焦页尾。
        self.horizontal_flip_history = {}

        # 记录每页的滚动位置，用于快切回到历史聚焦
        self._page_scroll_history = {}
        self._pdf_background_color = QColor("#2b2d31")
        self._immersive_cursor_hide_timer = QTimer(self)
        self._immersive_cursor_hide_timer.setSingleShot(True)
        self._immersive_cursor_hide_timer.setInterval(1800)
        self._immersive_cursor_hide_timer.timeout.connect(self._hide_cursor_if_idle)
        self._is_cursor_hidden_in_immersive = False
        self._focus_hint_timer = QTimer(self)
        self._focus_hint_timer.setSingleShot(True)
        self._focus_hint_timer.setInterval(1500)
        self._focus_hint_timer.timeout.connect(self._hide_focus_line_hint)
        self._epub_progress_timer = QTimer(self)
        self._epub_progress_timer.setSingleShot(True)
        self._epub_progress_timer.setInterval(650)
        self._epub_progress_timer.timeout.connect(self._save_epub_progress)

        # TOC 同步去抖定时器（连续滚动时延迟高亮，减少树遍历开销）
        self._toc_sync_debounce = QTimer(self)
        self._toc_sync_debounce.setSingleShot(True)
        self._toc_sync_debounce.setInterval(150)
        self._toc_sync_debounce.timeout.connect(self._do_toc_sync_debounced)

        # 初始化样式
        self.apply_theme()

        # --- 初始化 UI 布局与连接 ---
        self.setup_layout()
        self.setup_toolbar()
        self.setup_connections()
        
        # 初始化视图设置 (滚动模式、间距等)
        self.update_view_settings()

        # --- 绑定全局 OCR 信号 ---
        if hasattr(self.app, 'ocr_service'):
            self.app.ocr_service.progress.connect(self.on_global_ocr_progress)
            self.app.ocr_service.status.connect(self.on_global_ocr_status)
            self.app.ocr_service.finished.connect(self.on_global_ocr_finished)
            self.app.ocr_service.estimate.connect(self.on_global_ocr_estimate)
            self.app.ocr_service.warning.connect(self.on_global_ocr_warning)

    def _init_scrollbar_signals(self):
        try:
            vbar = self.pdf_view.verticalScrollBar()
            vbar.valueChanged.connect(self._refresh_scrollbar_color)
            vbar.rangeChanged.connect(lambda _min, _max: self._refresh_scrollbar_color())
            # 连续模式：滚动时逐帧同步页码标签和目录高亮
            vbar.valueChanged.connect(self._sync_page_label_on_scroll)
        except Exception:
            pass

    _last_synced_page: int = -1

    def _sync_page_label_on_scroll(self, _value: int):
        """滚动时逐帧同步页码标签和目录高亮（仅连续模式，页码变化时才更新，TOC 高亮去抖）。"""
        try:
            from PySide6.QtPdfWidgets import QPdfView
            if self.pdf_view.pageMode() != QPdfView.PageMode.MultiPage:
                return
        except Exception:
            return
        if not getattr(self, "is_document_loaded", False):
            return
        try:
            page = self.pdf_view.pageNavigator().currentPage()
            if page == self._last_synced_page:
                return
            self._last_synced_page = page
            self.update_page_label(page)
            # 滚动模式下 TOC 高亮去抖，避免每帧都遍历 QTreeWidget
            self._sync_toc_selection_to_current_page(page, debounce=True)
        except Exception:
            pass

    def _get_primary_color(self) -> str:
        try:
            settings = self.app.repository.get_style_settings()
            color = getattr(settings, "primary_color", "#4f86f7") or "#4f86f7"
            return color
        except Exception:
            return "#4f86f7"

    def _get_neutral_scrollbar_color(self) -> str:
        # Keep the idle scrollbar color neutral so edge highlights are more obvious.
        return "#6b7280"

    def _get_toolbar_icon_color(self) -> QColor:
        try:
            settings = self.app.repository.get_style_settings()
            secondary = QColor(str(getattr(settings, "secondary_color", "#2b2d31") or "#2b2d31"))
        except Exception:
            secondary = QColor("#2b2d31")

        if not secondary.isValid():
            secondary = QColor("#2b2d31")

        inverted = QColor(255 - secondary.red(), 255 - secondary.green(), 255 - secondary.blue())
        if not inverted.isValid():
            return QColor("#d4d2ce")
        return inverted

    def _render_svg_icon(self, svg_markup: str, color: QColor, size: int = 16) -> QIcon:
        target_color = color.name(QColor.NameFormat.HexRgb) if color.isValid() else "#d4d2ce"
        normalized_svg = re.sub(r'fill="[^"]*"', f'fill="{target_color}"', svg_markup)
        normalized_svg = re.sub(r'stroke="[^"]*"', f'stroke="{target_color}"', normalized_svg)
        if "fill=" not in normalized_svg:
            normalized_svg = normalized_svg.replace("<path ", f'<path fill="{target_color}" ', 1)

        renderer = QSvgRenderer(bytearray(normalized_svg, "utf-8"))
        scale = 3
        image = QImage(size * scale, size * scale, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)

        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.scale(scale, scale)
        renderer.render(painter, QRectF(0.0, 0.0, float(size), float(size)))
        painter.end()
        pix = QPixmap.fromImage(image)
        pix.setDevicePixelRatio(scale)
        return QIcon(pix)

    def _load_tinted_svg_icon(self, file_path: str, color: QColor, size: int = 16) -> QIcon:
        if not file_path or not os.path.exists(file_path):
            return QIcon()
        try:
            with open(file_path, "r", encoding="utf-8") as svg_file:
                svg_markup = svg_file.read()
        except Exception:
            return QIcon()
        return self._render_svg_icon(svg_markup, color, size=size)

    def _update_back_action_icon(self):
        self.action_back.setIcon(self._render_svg_icon(self._HOME_ICON_SVG, self._get_toolbar_icon_color()))

    def _update_focus_line_action_icon(self):
        try:
            settings = self.app.repository.get_style_settings()
            active_color = QColor(str(getattr(settings, "primary_color", "#4f86f7") or "#4f86f7"))
        except Exception:
            active_color = QColor("#4f86f7")
        if not active_color.isValid():
            active_color = QColor("#4f86f7")

        checked = bool(getattr(self, "action_focus_line", None) and self.action_focus_line.isChecked())
        icon_color = active_color if checked else self._get_toolbar_icon_color()
        self.action_focus_line.setIcon(self._render_svg_icon(self._FOCUS_LINE_ICON_SVG, icon_color))

    def _update_settings_action_icon(self):
        settings_icon_path = get_resource_path("assets/setting.svg")
        if settings_icon_path and os.path.exists(settings_icon_path):
            self.action_settings.setIcon(self._load_tinted_svg_icon(settings_icon_path, self._get_toolbar_icon_color()))

    def _apply_pdf_night_mode(self):
        """根据 StyleSettings 应用或移除 PDF 夜间模式蒙版（viewport 子控件方案）。"""
        overlay = getattr(self, "_pdf_night_overlay", None)
        if overlay is None:
            return
        from slicead.ui.styles.theme_manager import ThemeEngine
        settings = self.app.repository.get_style_settings()
        enabled = bool(getattr(settings, "reader_night_mode_enabled", False))
        opacity = float(getattr(settings, "pdf_night_mode_opacity", 0.45))
        # 同步到 QApplication property，供 ThemeEngine.night_dim() 读取
        ThemeEngine.set_night_mode_opacity(opacity if enabled else 0.0)
        if not enabled:
            overlay.hide()
            return
        color_hex = str(getattr(settings, "pdf_night_mode_color", "#808080"))
        c = QColor(color_hex)
        c.setAlphaF(max(0.05, min(opacity, 0.95)))
        overlay.setStyleSheet(
            f"background-color: rgba({c.red()}, {c.green()}, {c.blue()}, {c.alpha()});"
        )
        overlay.resize(overlay.parentWidget().size())
        overlay.show()
        overlay.raise_()

    def _set_pdf_view_background(self, color: str):
        bg = str(color or "").strip() or "#2b2d31"
        self._pdf_background_color = QColor(bg)
        self.pdf_view.setStyleSheet(f"background-color: {bg};")
        try:
            viewport_style = f"background-color: {bg};"
            self.pdf_view.viewport().setStyleSheet(viewport_style)
        except Exception:
            pass

    def _apply_splitter_chrome_theme(self, settings=None):
        splitter = getattr(self, "splitter", None)
        if splitter is None:
            return
        if settings is None:
            try:
                settings = self.app.repository.get_style_settings()
            except Exception:
                settings = None
        bg = str(getattr(settings, "background_color", "#1e2127") or "#1e2127")
        splitter.setStyleSheet(f"""
            QSplitter#ViewerMainSplitter {{
                background: {bg};
                border: none;
                margin: 0px;
                padding: 0px;
            }}
            QSplitter#ViewerMainSplitter::handle {{
                background: {bg};
                border: none;
                margin: 0px;
                padding: 0px;
                image: none;
            }}
            QSplitter#ViewerMainSplitter::handle:horizontal {{
                background: {bg};
                border: none;
                margin: 0px;
                padding: 0px;
            }}
            QSplitter#ViewerMainSplitter::handle:horizontal:hover {{
                background: {bg};
                border: none;
            }}
        """)

    def _apply_discrete_page_extend_margin(self, settings=None):
        if settings is None:
            try:
                settings = self.app.repository.get_style_settings()
            except Exception:
                settings = None

        is_single_page = self.pdf_view.pageMode() == QPdfView.PageMode.SinglePage
        extend_enabled = bool(getattr(settings, "view_discrete_page_extend", False)) if settings else False

        bottom_margin = 6
        if is_single_page and extend_enabled:
            extend_px = int(getattr(settings, "view_discrete_page_extend_px", 74)) if settings else 74
            bottom_margin = 6 + max(0, extend_px)

        self._discrete_page_extend_margin = int(bottom_margin - 6)
        from PySide6.QtCore import QMargins
        self.pdf_view.setDocumentMargins(QMargins(6, 6, 6, bottom_margin))

    def _blend_qcolor(self, base: QColor, target: QColor, t: float) -> QColor:
        t = max(0.0, min(1.0, t))
        r = int(base.red() + (target.red() - base.red()) * t)
        g = int(base.green() + (target.green() - base.green()) * t)
        b = int(base.blue() + (target.blue() - base.blue()) * t)
        a = int(base.alpha() + (target.alpha() - base.alpha()) * t)
        return QColor(r, g, b, a)

    def _resolve_focus_line_colors(self, settings) -> tuple[QColor, QColor, int, int]:
        primary = QColor(str(getattr(settings, "primary_color", "#4f86f7") or "#4f86f7"))
        if not primary.isValid():
            primary = QColor("#4f86f7")

        custom_enabled = bool(getattr(settings, "focus_line_custom_colors_enabled", False))
        if custom_enabled:
            current = QColor(str(getattr(settings, "focus_line_current_line_color", primary.name()) or primary.name()))
            other = QColor(str(getattr(settings, "focus_line_other_line_color", "#9fbcfb") or "#9fbcfb"))
            if not current.isValid():
                current = QColor(primary)
            if not other.isValid():
                other = self._blend_qcolor(primary, QColor("#ffffff"), 0.55)
        else:
            current = QColor(primary)
            other = self._blend_qcolor(primary, QColor("#ffffff"), 0.55)

        max_non_current = max(1, int(getattr(settings, "focus_line_non_current_max_lines", 3)))
        scroll_ahead = max(1, int(getattr(settings, "focus_line_scroll_ahead_lines", 3)))
        return current, other, max_non_current, scroll_ahead

    def _refresh_scrollbar_color(self):
        try:
            bar = self.pdf_view.verticalScrollBar()
        except Exception:
            return

        if not bar:
            return

        val = bar.value()
        min_v = bar.minimum()
        max_v = bar.maximum()

        # 统一几何样式，仅按滚动位置调整颜色。
        if max_v > min_v:
            ratio = (val - min_v) / float(max_v - min_v)
        else:
            ratio = 0.0
        ratio = max(0.0, min(1.0, ratio))

        primary = QColor(self._get_primary_color())
        if not primary.isValid():
            primary = QColor("#4f86f7")
        primary.setAlpha(220)

        neutral = QColor(self._get_neutral_scrollbar_color())
        if not neutral.isValid():
            neutral = QColor("#6b7280")
        neutral.setAlpha(220)

        # 仅在顶部/底部窄区间触发颜色过渡，中间区域保持副色。
        edge_zone_ratio = 0.10
        if ratio <= edge_zone_ratio:
            edge_strength = (edge_zone_ratio - ratio) / edge_zone_ratio
        elif ratio >= (1.0 - edge_zone_ratio):
            edge_strength = (ratio - (1.0 - edge_zone_ratio)) / edge_zone_ratio
        else:
            edge_strength = 0.0

        # 入区即给出明显颜色变化，再快速向主色收敛。
        if edge_strength > 0.0:
            fast_strength = min(1.0, 0.50 + 0.50 * edge_strength)
        else:
            fast_strength = 0.0
        final = self._blend_qcolor(neutral, primary, fast_strength)
        final_rgba = f"rgba({final.red()}, {final.green()}, {final.blue()}, {final.alpha()})"

        style = f"""
            QScrollBar:vertical {{ background: transparent; width: 12px; }}
            QScrollBar::handle:vertical {{
                border-radius: 6px;
                min-height: 25px;
                background: {final_rgba};
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}
        """

        if getattr(self, "_last_vscroll_style", None) == style:
            return
        self._last_vscroll_style = style
        bar.setStyleSheet(style)
        self._apply_epub_reader_scrollbar_theme()

    def _apply_epub_reader_scrollbar_theme(self):
        reader = getattr(self, "epub_reader", None)
        if reader is None or not hasattr(reader, "apply_reader_theme"):
            return
        try:
            reader.apply_reader_theme(self._get_primary_color(), self._get_neutral_scrollbar_color())
        except Exception:
            pass

    def _apply_epub_reading_style(self):
        """根据 StyleSettings 向 EPUB 阅读器注入夜间模式与排版样式。"""
        reader = getattr(self, "epub_reader", None)
        if reader is None or not hasattr(reader, "apply_reading_style"):
            return
        settings = self.app.repository.get_style_settings()
        try:
            reader.apply_reading_style(
                night_mode=bool(getattr(settings, "reader_night_mode_enabled", False)),
                line_height=float(getattr(settings, "epub_line_height", 1.6)),
                letter_spacing=float(getattr(settings, "epub_letter_spacing", 0.0)),
                font_size=int(getattr(settings, "epub_font_size", 18)),
            )
        except Exception:
            pass

    def _debounce_reload_theme(self):
        """防抖后调用 reload_theme（避免频繁重建 QSS）。"""
        timer = getattr(self, "_reload_theme_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(400)
            timer.timeout.connect(self._do_reload_theme)
            self._reload_theme_timer = timer
        timer.start()

    def _do_reload_theme(self):
        if hasattr(self.app, "reload_theme"):
            try:
                self.app.reload_theme()
            except Exception:
                pass

    def _refresh_chat_panel_theme(self):
        """夜间模式参数变更时，仅在夜间模式开启时防抖刷新。"""
        from slicead.ui.styles.theme_manager import ThemeEngine
        settings = self.app.repository.get_style_settings()
        enabled = bool(getattr(settings, "reader_night_mode_enabled", False))
        opacity = float(getattr(settings, "pdf_night_mode_opacity", 0.45)) if enabled else 0.0

        # 仅当夜间模式开启且透明度实际变化时才触发刷新
        last = getattr(self, "_last_night_opacity", None)
        if not enabled:
            if last is not None and last > 0:
                # 从开启切换到关闭，需要刷新一次
                self._last_night_opacity = 0.0
                self._do_refresh_night_theme()
            return
        if last is not None and abs(last - opacity) < 0.01:
            return  # 透明度未实质变化，跳过
        self._last_night_opacity = opacity

        timer = getattr(self, "_night_theme_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(300)
            timer.timeout.connect(self._do_refresh_night_theme)
            self._night_theme_timer = timer
        timer.start()

    def _do_refresh_night_theme(self):
        """刷新对话面板文字色（QSS 已由 reload_theme 更新）。"""
        dlg = getattr(self, "_explain_dialog", None)
        if dlg is not None and hasattr(dlg, "_apply_runtime_theme_styles"):
            try:
                dlg._apply_runtime_theme_styles()
            except Exception:
                pass

    def apply_theme(self):
        # 1. 基础重置
        self.setStyleSheet("") 
        
        # 2. 获取当前主题配置
        settings = self.app.repository.get_style_settings()
        bg_secondary = settings.background_color # 假设这是深色背景
        accent = settings.primary_color
        text_sec = "#9ca3af" # Fallback
        
        # 3. 动态配置 OCR 进度条颜色 (需要特定颜色)
        # [Fix] 显式设置 font-size: 8pt (approx 10.6px) 以防止 "Point size <= 0" 警告
        self.ocr_bar.setStyleSheet(f"""
            QProgressBar {{ border: 1px solid {text_sec}; border-radius: 3px; text-align: center; color: transparent; font-size: 8pt; }}
            QProgressBar::chunk {{ background-color: {accent}; border-radius: 3px; }}
        """)
        
        # 4. 设置 PDF 视图默认背景 (非沉浸模式下)
        if not self.is_immersive_mode:
                        # 使用次级背景色作为 PDF 浏览区的底色，使之与 Sidebar 融为一体或略有区分
                        # 这里我们选择使用 secondary_color 只要它足够深
                        self._set_pdf_view_background(settings.secondary_color)

        # 4.5 应用 PDF 夜间模式蒙版
        self._apply_pdf_night_mode()

        # 4.6 应用 EPUB 阅读样式 (夜间模式 + 排版)
        self._apply_epub_reading_style()

        # 5. 更新工具栏样式 (匹配主题)
        # 这里给 Toolbar 按钮设置统一的样式，去掉边框，增加 Padding
        toolbar_bg = settings.background_color # darker
        icon_hover = settings.primary_color
        btn_hover_bg = "rgba(255, 255, 255, 0.08)"
        
        # [Mod] 减少纵向高度: padding 5px -> 2px
        self.main_toolbar.setStyleSheet(f"""
            QToolBar {{
                background: {toolbar_bg};
                border-bottom: 1px solid {toolbar_bg};
                spacing: 4px;
                padding: 0px 6px;
            }}

            QToolBar QWidget#toolbarStretch {{
                background: transparent;
            }}

            QToolBar QWidget#toolbarRightGroup {{
                background: transparent;
            }}

            QToolBar QToolButton#toolbarIconBtn {{
                background: transparent;
                border: none;
                border-radius: 6px;
                padding: 1px;
                min-width: 22px;
                min-height: 20px;
            }}

            QToolBar QToolButton#toolbarIconBtn:hover {{
                background: rgba(255,255,255,0.08);
            }}

            QToolBar QToolButton#toolbarIconBtn:checked {{
                background: rgba(79,134,247,0.25);
                border: 1px solid rgba(79,134,247,0.8);
            }}

            /* 右侧堆叠块：两行(页码/缩放)三列(按钮-标签-按钮) */
            QToolBar QWidget#navZoomBlock {{
                background-color: rgba(255,255,255,0.06);
                border: 1px solid rgba(255,255,255,0.10);
                border-radius: 9px;
                padding: 0px;
            }}

            /* 统一标签样式：颜色对齐按钮，字体一致 */
            QToolBar QLabel#navZoomLabel {{
                color: rgba(234,234,235,0.92);
                background: transparent;
                border: none;
                font-family: 'Segoe UI', sans-serif;
                font-size: 9pt;
                font-weight: 700;
                padding: 0;
            }}

            /* 普通按钮 (Page Prev/Next arrows) */
            QToolBar QToolButton#navZoomBtn {{
                color: rgba(234,234,235,0.92);
                background: transparent;
                border: none;
                border-radius: 7px;
                padding: 0px 2px;
                font-size: 9pt;
                font-weight: 700;
                min-width: 20px;
                min-height: 10px;
            }}

            /* 放大版按钮 (Zoom +/-) - 字体更大，尺寸略大 */
            QToolBar QToolButton#navZoomBtnLarge {{
                color: rgba(234,234,235,0.92);
                background: transparent;
                border: none;
                border-radius: 7px;
                padding: -1px 2px 0px 2px;
                font-size: 12pt;
                font-weight: 400;
                min-width: 22px;
                min-height: 12px;
            }}

            QToolBar QToolButton#navZoomBtn:hover, QToolBar QToolButton#navZoomBtnLarge:hover {{
                background: rgba(255,255,255,0.10);
            }}

            QToolBar QToolButton#navZoomBtn:pressed, QToolBar QToolButton#navZoomBtnLarge:pressed {{
                background: rgba(255,255,255,0.12);
            }}

            /* 分隔符淡化，避免形成“黑块”观感 */
            QToolBar::separator {{
                background: transparent;
                width: 1px;
                margin: 0 6px;
            }}
            
            QToolButton {{ 
                color: {text_sec}; 
                background: transparent; 
                border: none; 
                border-radius: 4px; 
                padding: 2px 7px;
                font-size: 9pt;
                font-weight: 600;
            }}
            
            /* 悬停状态：背景微亮 + 底部线条动效暗示 */
            QToolButton:hover {{ 
                background: {btn_hover_bg}; 
                color: #ffffff; 
                border-bottom: 1px solid {icon_hover};
                padding-bottom: 2px; /* 补偿 border 宽度保持文字不跳动 */
            }}
            
            /* 选中/按下状态 */
            QToolButton:checked, QToolButton:pressed {{ 
                background: {settings.secondary_color}; 
                color: {icon_hover}; 
                border-bottom: 1px solid {icon_hover};
                padding-bottom: 3px; 
            }}
            
            /* 禁用状态 */
            QToolButton:disabled {{ color: rgba(255,255,255,0.2); }}
        """)

        # 图标需要随主题色刷新
        if hasattr(self, "action_back"):
            self._update_back_action_icon()
        if hasattr(self, "action_quick_switch"):
            self._update_quick_switch_action_style()
        if hasattr(self, "action_focus_line"):
            self._update_focus_line_action_icon()
        if hasattr(self, "action_immersive"):
            self._update_immersive_action_icon()
        if hasattr(self, "action_settings"):
            self._update_settings_action_icon()
        if hasattr(self, "action_sidebar_toggle"):
            self._update_sidebar_toggle_action_state()
        if hasattr(self, "action_ai_chat_toggle"):
            self._update_ai_chat_toggle_action_state()
        self._apply_splitter_chrome_theme(settings)
        self._apply_ai_chat_dock_theme(settings)

        self._refresh_scrollbar_color()

    def setup_toolbar(self):
        # 使用图标替代文字，提升简洁度
        self.main_toolbar.setMovable(False)
        self.main_toolbar.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        self.main_toolbar.setIconSize(QSize(15, 15))
        
        self.addToolBar(self.main_toolbar)
        
        # 定义 Action 和图标 (图标+文字模式)
        self.action_back = QAction("返回书架", self) 
        self.action_back.setToolTip("书架 (Back)")
        self._update_back_action_icon()

        self.action_export_page = QAction("导出此页", self)
        self.action_export_page.setToolTip("导出当前页 (Export Page)")
        self.action_export_page.triggered.connect(self.export_current_page)
        
        # 翻页 Action (用于按钮/快捷键)
        self.action_prev = QAction("▲", self)
        self.action_prev.setToolTip("上一页 (PgUp)")
        self.action_next = QAction("▼", self)
        self.action_next.setToolTip("下一页 (PgDn)")
        
        self.page_label = PageJumpLabel(" 0 / 0 ")
        self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_label.setFixedWidth(80)
        self.page_label.setFixedHeight(14)
        self.page_label.setAccessibleName("页码跳转")
        self.page_label.setToolTip("点击输入页码跳转")
        self.page_label.clicked.connect(self._prompt_jump_to_page)
        # 设置页码样式 (使其像个小胶囊)
        # [Fix] 必须同时设置 font-size (12px -> 9pt)，防止 Qt 把 point size 重置为 -1
        self.page_label.setStyleSheet(
            "QLabel { color: rgba(234,234,235,0.92); font-size: 9pt; font-weight: 700; "
            "background: transparent; border: none; margin: 0; }"
        )
        
        # Zoom Label
        self.zoom_label = QLabel("100%")
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom_label.setFixedWidth(80)
        self.zoom_label.setFixedHeight(14)
        self.zoom_label.setStyleSheet(
            "QLabel { color: rgba(234,234,235,0.72); font-size: 9pt; font-weight: 700; "
            "background: transparent; border: none; margin: 0; }"
        )


        # 右侧工具 (图标+文字)
        self.action_add_bookmark = QAction("添加书签", self)
        self.action_add_bookmark.setToolTip("添加书签 (Add Bookmark)")

        self.action_insert_textbox = QAction("插入文本框", self)
        self.action_insert_textbox.setToolTip("插入文本框 (Insert Text Box)")

        self.action_quick_switch = QAction("", self)
        self.action_quick_switch.setToolTip("快速跳转(往返) (Jump) - Shortcut: D")
        self.action_quick_switch.setEnabled(True)
        self._update_quick_switch_action_style()

        self.action_mark_quick_switch_anchor = QAction("主动快切标记", self)
        self.action_mark_quick_switch_anchor.setToolTip("主动快切标记（第3次清空重开）")

        self.action_focus_line = QAction("", self)
        self.action_focus_line.setToolTip("注意力聚焦线 (Focus Line)")
        self.action_focus_line.setCheckable(True)
        self._update_focus_line_action_icon()

        self.action_view_continuous = QAction("连续", self) # Removed emoji
        self.action_view_continuous.setCheckable(True)
        self.action_view_continuous.setToolTip("连续滚动 (Continuous Scroll Mode)")
        self.action_view_continuous.triggered.connect(self.toggle_view_continuous)

        # 滚动控制 Action (不显示在工具栏，仅用于绑定快捷键)
        self.action_scroll_up = QAction("向上滚动", self)
        self.action_scroll_up.triggered.connect(lambda: self.scroll_view(dy=-50))
        
        self.action_scroll_down = QAction("向下滚动", self)
        self.action_scroll_down.triggered.connect(lambda: self.scroll_view(dy=50))
        
        self.action_scroll_left = QAction("向左滚动", self)
        self.action_scroll_left.triggered.connect(lambda: self.scroll_view(dx=-50))
        
        self.action_scroll_right = QAction("向右滚动", self)
        self.action_scroll_right.triggered.connect(lambda: self.scroll_view(dx=50))
        
        # 将这些 Action 添加到主窗口以启用快捷键
        self.addAction(self.action_scroll_up)
        self.addAction(self.action_scroll_down)
        self.addAction(self.action_scroll_left)
        self.addAction(self.action_scroll_right)

        self.action_zoom_in = QAction("+", self)
        self.action_zoom_in.setToolTip("放大 (Zoom In)")
        self.action_zoom_out = QAction("-", self)
        self.action_zoom_out.setToolTip("缩小 (Zoom Out)")
        
        self.action_immersive = QAction(QIcon(), "", self)
        self.action_immersive.setToolTip("沉浸模式 (Immersive Mode) - Shortcut: F")
        # 在菜单中不显示图标/快捷键，保持简洁文本
        try:
            self.action_immersive.setIconVisibleInMenu(False)
            self.action_immersive.setShortcutVisibleInContextMenu(False)
        except Exception:
            pass

        # [Fix] 沉浸模式下 Toolbar 隐藏会导致 Action 失效，因此需要将关键 Action 添加到主窗口
        self.addAction(self.action_prev)
        self.addAction(self.action_next)
        self.addAction(self.action_back)
        self.addAction(self.action_quick_switch)
        self.addAction(self.action_mark_quick_switch_anchor)
        self.addAction(self.action_insert_textbox)
        # 沉浸模式下工具栏隐藏时仍需响应聚焦辅助快捷键
        self.addAction(self.action_focus_line)
        self.addAction(self.action_immersive)
        self.addAction(self.action_zoom_in)
        self.addAction(self.action_zoom_out)

        self.action_settings = QAction("设置", self)
        self.action_settings.setToolTip("设置 (Settings)")
        self._update_settings_action_icon()
        self.action_settings.triggered.connect(self.open_settings)

        self.action_ai_chat_toggle = QAction("展开AI边栏", self)
        self.action_ai_chat_toggle.setToolTip("展开AI边栏")
        self.action_ai_chat_toggle.triggered.connect(self._toggle_ai_chat_sidebar_from_toolbar)
        self._update_ai_chat_toggle_action_state()

        self.action_sidebar_toggle = QAction("收起侧边栏", self)
        self.action_sidebar_toggle.setToolTip("收起侧边栏")
        self.action_sidebar_toggle.triggered.connect(self.toggle_sidebar)
        
        # ---------------- 布局组装 ----------------
        
        # 1. 左侧功能区
        self.main_toolbar.addAction(self.action_back)

        btn_sidebar_toggle = QToolButton(self.main_toolbar)
        btn_sidebar_toggle.setObjectName("toolbarIconBtn")
        btn_sidebar_toggle.setDefaultAction(self.action_sidebar_toggle)
        btn_sidebar_toggle.setAutoRaise(True)
        btn_sidebar_toggle.setIconSize(QSize(16, 16))
        btn_sidebar_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        btn_sidebar_toggle.setAccessibleName("切换侧边栏")
        self.main_toolbar.addWidget(btn_sidebar_toggle)

        # [Mod] 移除了导出按钮 self.main_toolbar.addAction(self.action_export_page)
        
        # 2. OCR 状态 (偏左显示)
        self.main_toolbar.addWidget(self.ocr_progress_widget)

        # 3. 伸缩：把后续控件整体推到右侧 (透明，避免黑块)
        stretch = QWidget(self)
        stretch.setObjectName("toolbarStretch")
        stretch.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        stretch.setStyleSheet("background: transparent;")
        self.main_toolbar.addWidget(stretch)

        # 4. 右侧组：沉浸、快切、连续/离散、堆叠块 全部右对齐
        right_group = QWidget(self)
        right_group.setObjectName("toolbarRightGroup")
        right_layout = QHBoxLayout(right_group)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(6)
        right_layout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        btn_quick = QToolButton(right_group)
        btn_quick.setObjectName("toolbarIconBtn")
        btn_quick.setDefaultAction(self.action_quick_switch)
        btn_quick.setAutoRaise(True)
        btn_quick.setIconSize(QSize(16, 16))

        btn_focus = QToolButton(right_group)
        btn_focus.setObjectName("toolbarIconBtn")
        btn_focus.setDefaultAction(self.action_focus_line)
        btn_focus.setAutoRaise(True)
        btn_focus.setIconSize(QSize(16, 16))
        btn_focus.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)

        btn_ai_chat_toggle = QToolButton(right_group)
        btn_ai_chat_toggle.setObjectName("toolbarIconBtn")
        btn_ai_chat_toggle.setDefaultAction(self.action_ai_chat_toggle)
        btn_ai_chat_toggle.setAutoRaise(True)
        btn_ai_chat_toggle.setIconSize(QSize(16, 16))
        btn_ai_chat_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)

        # [Mod] 移除了 btn_mode (连续/单页切换)，改在设置对话框中控制

        btn_immersive = QToolButton(right_group)
        btn_immersive.setObjectName("toolbarIconBtn")
        btn_immersive.setDefaultAction(self.action_immersive)
        btn_immersive.setAutoRaise(True)
        btn_immersive.setIconSize(QSize(16, 16))

        btn_settings = QToolButton(right_group)
        btn_settings.setObjectName("toolbarIconBtn")
        btn_settings.setDefaultAction(self.action_settings)
        btn_settings.setAutoRaise(True)
        btn_settings.setIconSize(QSize(16, 16))
        btn_settings.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        btn_settings.setToolTip("设置")
        btn_settings.setAccessibleName("阅读页设置")

        nav_zoom = QWidget(right_group)
        nav_zoom.setObjectName("navZoomBlock")
        nav_zoom_layout = QVBoxLayout(nav_zoom)
        nav_zoom_layout.setContentsMargins(0, 0, 0, 0)
        nav_zoom_layout.setSpacing(0)

        # 2行3列: [prev][page][next] / [zoom-][zoom%][zoom+]
        block = QWidget(nav_zoom)
        block.setStyleSheet("background: transparent;") # 确保透明，避免黑块
        from PySide6.QtWidgets import QGridLayout
        block_layout = QGridLayout(block)
        block_layout.setContentsMargins(0, 0, 0, 0)
        block_layout.setHorizontalSpacing(1) # 极度紧凑
        block_layout.setVerticalSpacing(0)   # 极度紧凑

        btn_prev = QToolButton(block)
        btn_prev.setObjectName("navZoomBtn")
        btn_prev.setDefaultAction(self.action_prev)
        btn_prev.setAutoRaise(True)

        btn_next = QToolButton(block)
        btn_next.setObjectName("navZoomBtn")
        btn_next.setDefaultAction(self.action_next)
        btn_next.setAutoRaise(True)

        btn_zoom_out = QToolButton(block)
        btn_zoom_out.setObjectName("navZoomBtnLarge") # Use large style
        btn_zoom_out.setDefaultAction(self.action_zoom_out)
        btn_zoom_out.setAutoRaise(True)

        btn_zoom_in = QToolButton(block)
        btn_zoom_in.setObjectName("navZoomBtnLarge") # Use large style
        btn_zoom_in.setDefaultAction(self.action_zoom_in)
        btn_zoom_in.setAutoRaise(True)

        # 标签也走统一风格，且强制等宽
        self.page_label.setObjectName("navZoomLabel")
        self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_label.setFixedWidth(80)
        
        self.zoom_label.setObjectName("navZoomLabel")
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom_label.setFixedWidth(80)

        block_layout.addWidget(btn_prev, 0, 0, Qt.AlignmentFlag.AlignCenter)
        block_layout.addWidget(self.page_label, 0, 1, Qt.AlignmentFlag.AlignCenter)
        block_layout.addWidget(btn_next, 0, 2, Qt.AlignmentFlag.AlignCenter)
        block_layout.addWidget(btn_zoom_out, 1, 0, Qt.AlignmentFlag.AlignCenter)
        block_layout.addWidget(self.zoom_label, 1, 1, Qt.AlignmentFlag.AlignCenter)
        block_layout.addWidget(btn_zoom_in, 1, 2, Qt.AlignmentFlag.AlignCenter)

        nav_zoom_layout.addWidget(block)
        nav_zoom.setStyleSheet("""
            QWidget#navZoomBlock {
                background-color: rgba(255,255,255,0.06);
                border: 1px solid rgba(255,255,255,0.10);
                border-radius: 10px;
                padding: 0px;
            }
            QLabel#navZoomLabel {
                color: rgba(234,234,235,0.92);
                background: transparent;
                border: none;
                font-family: 'Segoe UI', sans-serif;
                font-size: 9pt;
                font-weight: 700;
                padding: 0;
            }
            QToolButton#navZoomBtn {
                color: rgba(234,234,235,0.92);
                background: transparent;
                border: none;
                border-radius: 8px;
                min-width: 22px;
                min-height: 10px;
                padding: 0;
                font-family: 'Segoe UI', sans-serif;
                font-size: 10pt;
                font-weight: 700;
            }
            QToolButton#navZoomBtnLarge {
                color: rgba(234,234,235,0.92);
                background: transparent;
                border: none;
                border-radius: 8px;
                min-width: 22px;
                min-height: 12px;
                padding: 0;
                font-family: 'Segoe UI', sans-serif;
                font-size: 11pt;
                font-weight: 700;
            }
            QToolButton#navZoomBtn:hover, QToolButton#navZoomBtnLarge:hover {
                background: rgba(255,255,255,0.08);
            }
            QToolButton#navZoomBtn:pressed, QToolButton#navZoomBtnLarge:pressed {
                background: rgba(255,255,255,0.12);
            }
        """)

        right_layout.addWidget(btn_quick)
        right_layout.addWidget(btn_focus)
        right_layout.addWidget(btn_ai_chat_toggle)
        # right_layout.addWidget(btn_mode)
        right_layout.addWidget(btn_immersive)
        right_layout.addWidget(btn_settings)

        self.nav_zoom_block = nav_zoom
        if hasattr(self, "sidebar_widget") and hasattr(self.sidebar_widget, "set_bottom_widget"):
            self.sidebar_widget.set_bottom_widget(self.nav_zoom_block)

        self.main_toolbar.addWidget(right_group)
        # [Mod] 移除了设置按钮 self.main_toolbar.addAction(self.action_settings) (已移至侧边栏底部)

        # Connections
        self.action_zoom_in.triggered.connect(self.zoom_in)
        self.action_zoom_out.triggered.connect(self.zoom_out)

        # 应用快捷键（从设置读取）
        self.apply_shortcuts()

        # 初始化图标
        self._update_immersive_action_icon()
        self._update_immersive_action_text()
        self._update_sidebar_toggle_action_state()
        self._update_ai_chat_toggle_action_state()

    def _update_quick_switch_action_style(self):
        try:
            settings = self.app.repository.get_style_settings()
            active_color = QColor(str(getattr(settings, "primary_color", "#4f86f7") or "#4f86f7"))
        except Exception:
            active_color = QColor("#4f86f7")
        if not active_color.isValid():
            active_color = QColor("#4f86f7")

        icon_color = active_color if getattr(self, "is_quick_switch_active", False) else self._get_toolbar_icon_color()
        if getattr(self, "is_quick_switch_active", False):
            self.action_quick_switch.setIcon(self._render_svg_icon(self._QUICK_SWITCH_ICON_SVG, icon_color))
        else:
            self.action_quick_switch.setIcon(self._render_svg_icon(self._QUICK_SWITCH_ICON_SVG, icon_color))

    def _update_immersive_action_icon(self):
        icon_color = self._get_toolbar_icon_color()
        self.action_immersive.setIcon(self._render_svg_icon(self._IMMERSIVE_ICON_SVG, icon_color))

    def _update_immersive_action_text(self):
        text = "退出沉浸模式" if self.is_immersive_mode else "进入沉浸模式"
        if hasattr(self, "action_immersive"):
            self.action_immersive.setText(text)
            apply_i18n_to_widget(self, getattr(self.app, "repository", None))

    def _update_ai_chat_toggle_action_state(self):
        if not hasattr(self, "action_ai_chat_toggle"):
            return
        dock = getattr(self, "_ai_chat_dock", None)
        visible = bool(dock is not None and dock.isVisible())
        icon_color = self._get_toolbar_icon_color()
        if visible:
            try:
                settings = self.app.repository.get_style_settings()
                active_color = QColor(str(getattr(settings, "primary_color", "#4f86f7") or "#4f86f7"))
                if active_color.isValid():
                    icon_color = active_color
            except Exception:
                icon_color = QColor("#4f86f7")
        action_text = "收起AI边栏" if visible else "展开AI边栏"
        self.action_ai_chat_toggle.setText(action_text)
        self.action_ai_chat_toggle.setToolTip(action_text)
        self.action_ai_chat_toggle.setIcon(self._render_svg_icon(self._AI_CHAT_TOGGLE_ICON_SVG, icon_color))
        apply_i18n_to_widget(self, getattr(self.app, "repository", None))

    def _toggle_ai_chat_sidebar_from_toolbar(self):
        dock = getattr(self, "_ai_chat_dock", None)
        if dock is not None and dock.isVisible():
            dialog = getattr(self, "_explain_dialog", None)
            panel = getattr(dialog, "chat_panel", None)
            self._begin_ai_chat_fast_transition(panel)
            self._collapse_ai_chat_workspace_for_sidebar_hide()
            # 断开 visibilityChanged 避免 dock.hide() 触发二次 collapse
            try:
                dock.visibilityChanged.disconnect(self._on_ai_chat_dock_visibility_changed)
            except (RuntimeError, TypeError):
                pass
            dock.hide()
            # 延迟重连信号
            QTimer.singleShot(0, lambda: self._reconnect_dock_visibility_signal(dock))
            self._update_ai_chat_toggle_action_state()
            return

        self._handle_explain_request("", {"candidates": [], "filepath": getattr(self, "pdf_filepath", "")})
        self._update_ai_chat_toggle_action_state()

    def _reconnect_dock_visibility_signal(self, dock):
        try:
            dock.visibilityChanged.connect(self._on_ai_chat_dock_visibility_changed)
        except (RuntimeError, TypeError):
            pass

    def _on_ai_chat_dock_visibility_changed(self, visible: bool):
        if visible:
            return
        if not isinstance(getattr(self, "_ai_chat_dock", None), QDockWidget):
            return
        self._collapse_ai_chat_workspace_for_sidebar_hide()

    def _on_ai_chat_title_workspace_toggle_requested(self):
        dialog = getattr(self, "_explain_dialog", None)
        panel = getattr(dialog, "chat_panel", None)
        toggle_fn = getattr(panel, "_on_toggle_workspace_panel_clicked", None)
        if callable(toggle_fn):
            toggle_fn()

    def _on_ai_chat_title_mode_changed(self, mode: str):
        dialog = getattr(self, "_explain_dialog", None)
        panel = getattr(dialog, "chat_panel", None)
        title_bar = getattr(self, "_ai_chat_dock_title_bar", None)
        combo = getattr(panel, "mode_combo", None)
        if panel is None or not isinstance(combo, QComboBox):
            return
        index = combo.findData(str(mode or "default"))
        if index >= 0 and combo.currentIndex() != index:
            combo.setCurrentIndex(index)
        if isinstance(title_bar, LlmChatDockTitleBar):
            try:
                title_bar.set_mode(panel.current_conversation_mode())
            except Exception:
                title_bar.set_mode(str(combo.currentData() or "default"))

    def _on_ai_chat_panel_mode_changed(self, mode: str):
        title_bar = getattr(self, "_ai_chat_dock_title_bar", None)
        if isinstance(title_bar, LlmChatDockTitleBar):
            title_bar.set_mode(mode)

    def _read_ai_chat_sidebar_width(self, fallback: int = 320) -> int:
        try:
            width_value = int(fallback or 320)
        except Exception:
            width_value = 320
        try:
            settings = self.app.repository.get_style_settings()
            saved_width = int(getattr(settings, "ai_chat_sidebar_width", 0) or 0)
            if saved_width > 0:
                width_value = saved_width
        except Exception:
            pass
        return max(200, width_value)

    def _write_ai_chat_sidebar_width(self, width: int):
        try:
            width_value = int(width or 0)
        except Exception:
            return
        if width_value <= 0:
            return

        try:
            settings = self.app.repository.get_style_settings()
            settings.ai_chat_sidebar_width = width_value
            self.app.repository.save_style_settings(settings)
        except Exception:
            return

    def _queue_ai_chat_sidebar_width_save(self, width: int, delay_ms: int = 240):
        try:
            width_value = int(width or 0)
        except Exception:
            return
        if width_value < 200:
            return
        self._pending_ai_chat_sidebar_width = width_value
        if bool(getattr(self, "_ai_chat_sidebar_width_save_pending", False)):
            return
        self._ai_chat_sidebar_width_save_pending = True
        QTimer.singleShot(max(40, int(delay_ms or 240)), self._flush_ai_chat_sidebar_width_save)

    def _flush_ai_chat_sidebar_width_save(self):
        self._ai_chat_sidebar_width_save_pending = False
        try:
            width_value = int(getattr(self, "_pending_ai_chat_sidebar_width", 0) or 0)
        except Exception:
            width_value = 0
        if width_value < 200:
            return
        self._write_ai_chat_sidebar_width(width_value)

    def _activate_ai_chat_dock_layout(self, panel=None):
        # dock 不可见时跳过全部布局计算
        ai_dock = getattr(self, "_ai_chat_dock", None)
        if isinstance(ai_dock, QDockWidget) and not ai_dock.isVisible():
            return
        fast_transition = bool(getattr(self, "_ai_chat_fast_transition_active", False))
        widgets = [
            ai_dock,
            getattr(self, "_ai_chat_dock_container", None),
            getattr(self, "_ai_chat_workspace_dock", None),
            getattr(self, "_ai_chat_workspace_container", None),
            panel,
        ]
        for widget in widgets:
            if isinstance(widget, QWidget):
                widget.updateGeometry()
                if fast_transition:
                    continue
                layout = widget.layout()
                if layout is not None:
                    try:
                        layout.activate()
                    except Exception:
                        pass
        refresh_fn = getattr(panel, "_queue_chat_width_refresh", None)
        if callable(refresh_fn):
            try:
                refresh_fn()
            except Exception:
                pass

    def _resize_ai_chat_dock_to_sidebar_width(self, target_width: int, panel=None):
        ai_dock = getattr(self, "_ai_chat_dock", None)
        if not isinstance(ai_dock, QDockWidget):
            return
        try:
            width_value = max(200, int(target_width or 0))
        except Exception:
            width_value = self._read_ai_chat_sidebar_width()

        ai_dock.setMinimumWidth(200)
        stable_setter = getattr(ai_dock, "set_stable_width", None)
        if callable(stable_setter):
            try:
                stable_setter(width_value)
            except Exception:
                pass
        # dock 不可见时只记录宽度，跳过 resizeDocks 和布局计算
        if not ai_dock.isVisible():
            ai_dock.resize(width_value, ai_dock.height())
            return
        ai_dock.resize(width_value, ai_dock.height())
        workspace_dock = getattr(self, "_ai_chat_workspace_dock", None)
        try:
            if isinstance(workspace_dock, QDockWidget) and workspace_dock.isVisible():
                workspace_width = max(280, int(workspace_dock.width() or 340))
                self.resizeDocks([workspace_dock, ai_dock], [workspace_width, width_value], Qt.Orientation.Horizontal)
            else:
                self.resizeDocks([ai_dock], [width_value], Qt.Orientation.Horizontal)
        except Exception:
            pass
        self._activate_ai_chat_dock_layout(panel)
        self._schedule_sidebar_button_position_update()

    def _queue_ai_chat_sidebar_width_restore(self, target_width: int, panel=None):
        # 仅延迟一次执行，避免 3 次 resizeDocks + updateGeometry 风暴
        QTimer.singleShot(
            0,
            lambda width=target_width, chat_panel=panel: self._resize_ai_chat_dock_to_sidebar_width(width, chat_panel),
        )

    def _begin_ai_chat_fast_transition(self, panel=None, duration_ms: int = 280):
        setattr(self, "_ai_chat_fast_transition_active", True)
        begin_panel_transition = getattr(panel, "begin_fast_visibility_transition", None)
        if callable(begin_panel_transition):
            try:
                begin_panel_transition(duration_ms)
            except Exception:
                pass
        QTimer.singleShot(max(40, int(duration_ms or 280)), lambda: setattr(self, "_ai_chat_fast_transition_active", False))

    def _resolve_ai_chat_sidebar_collapse_width(self, panel=None) -> int:
        ai_dock = getattr(self, "_ai_chat_dock", None)
        target_width = self._read_ai_chat_sidebar_width(320)

        hint_fn = getattr(panel, "sidebar_dock_width_hint", None)
        try:
            raw_hint = hint_fn() if callable(hint_fn) else None
            hinted_width = int(str(raw_hint).strip()) if raw_hint is not None and str(raw_hint).strip() else 0
        except Exception:
            hinted_width = 0
        if hinted_width >= 200:
            target_width = hinted_width

        workspace_dock = getattr(self, "_ai_chat_workspace_dock", None)
        workspace_visible = bool(isinstance(workspace_dock, QDockWidget) and workspace_dock.isVisible())
        panel_expanded = False
        expanded_fn = getattr(panel, "is_workspace_panel_expanded", None)
        try:
            panel_expanded = bool(expanded_fn()) if callable(expanded_fn) else False
        except Exception:
            panel_expanded = False

        if isinstance(ai_dock, QDockWidget):
            try:
                current_width = int(ai_dock.width() or 0)
            except Exception:
                current_width = 0
            if current_width >= 200:
                if workspace_visible or panel_expanded:
                    target_width = min(max(200, int(target_width or 0)), current_width)
                else:
                    target_width = current_width

        return max(200, int(target_width or 320))

    def _collapse_ai_chat_workspace_for_sidebar_hide(self):
        if bool(getattr(self, "_ai_chat_workspace_hide_syncing", False)):
            return
        setattr(self, "_ai_chat_workspace_hide_syncing", True)

        dialog = getattr(self, "_explain_dialog", None)
        panel = getattr(dialog, "chat_panel", None)
        workspace_dock = getattr(self, "_ai_chat_workspace_dock", None)
        target_width = self._resolve_ai_chat_sidebar_collapse_width(panel)
        # _begin_ai_chat_fast_transition 已由调用方执行，不再重复

        # 批量暂停绘制更新，避免收起过程中多次触发重绘
        ai_dock = getattr(self, "_ai_chat_dock", None)
        if isinstance(ai_dock, QDockWidget):
            ai_dock.setUpdatesEnabled(False)
        if isinstance(workspace_dock, QDockWidget):
            workspace_dock.setUpdatesEnabled(False)

        setattr(self, "_ai_chat_width_store_suspended", True)
        try:
            expanded_fn = getattr(panel, "is_workspace_panel_expanded", None)
            try:
                panel_expanded = bool(expanded_fn()) if callable(expanded_fn) else False
            except Exception:
                panel_expanded = False
            if panel_expanded:
                collapse_fn = getattr(panel, "_on_collapse_workspace_panel_clicked", None)
                if callable(collapse_fn):
                    collapse_fn()
                else:
                    setattr(panel, "_workspace_panel_expanded", False)

            # 只执行一次 workspace_dock 操作（之前重复了两遍）
            if isinstance(workspace_dock, QDockWidget):
                workspace_dock.setMinimumWidth(0)
                workspace_dock.resize(0, workspace_dock.height())
                workspace_dock.hide()

            self._queue_ai_chat_sidebar_width_save(target_width)
            self._queue_ai_chat_sidebar_width_restore(target_width, panel)
        finally:
            setattr(self, "_ai_chat_workspace_hide_syncing", False)
            QTimer.singleShot(420, lambda: setattr(self, "_ai_chat_width_store_suspended", False))
            # 恢复绘制更新，一次性刷新
            if isinstance(workspace_dock, QDockWidget):
                workspace_dock.setUpdatesEnabled(True)
            if isinstance(ai_dock, QDockWidget):
                ai_dock.setUpdatesEnabled(True)

    def _on_ai_chat_workspace_expanded_changed(self, _expanded: bool):
        dialog = getattr(self, "_explain_dialog", None)
        panel = getattr(dialog, "chat_panel", None)
        title_bar = getattr(self, "_ai_chat_dock_title_bar", None)
        if panel is None or not isinstance(title_bar, LlmChatDockTitleBar):
            return
        bind_fn = getattr(panel, "bind_external_workspace_toggle_button", None)
        if callable(bind_fn):
            bind_fn(title_bar.btn_workspace)
        try:
            is_sidebar = panel.current_presentation_mode() == "sidebar"
        except Exception:
            is_sidebar = False
        if not is_sidebar:
            workspace_dock = getattr(self, "_ai_chat_workspace_dock", None)
            if isinstance(workspace_dock, QDockWidget):
                workspace_dock.hide()
            return
        expanded = bool(_expanded)
        self._begin_ai_chat_fast_transition(panel)
        if expanded:
            self._ensure_ai_chat_workspace_dock()
            workspace_dock = getattr(self, "_ai_chat_workspace_dock", None)
            workspace_container = getattr(self, "_ai_chat_workspace_container", None)
            mount_fn = getattr(panel, "mount_workspace_panel", None)
            if isinstance(workspace_container, QWidget) and callable(mount_fn):
                mount_fn(workspace_container)
            if isinstance(workspace_dock, QDockWidget):
                workspace_dock.setMinimumWidth(280)
                workspace_dock.resize(340, workspace_dock.height())
                workspace_dock.show()
                ai_dock = getattr(self, "_ai_chat_dock", None)
                if isinstance(ai_dock, QDockWidget):
                    chat_width = self._read_ai_chat_sidebar_width(int(ai_dock.width() or 320))
                    self._resize_ai_chat_dock_to_sidebar_width(chat_width, panel)
        else:
            workspace_dock = getattr(self, "_ai_chat_workspace_dock", None)
            target_width = self._resolve_ai_chat_sidebar_collapse_width(panel)
            self._queue_ai_chat_sidebar_width_save(target_width)
            setattr(self, "_ai_chat_width_store_suspended", True)
            if isinstance(workspace_dock, QDockWidget):
                workspace_dock.setMinimumWidth(0)
                workspace_dock.resize(0, workspace_dock.height())
                workspace_dock.hide()
            self._queue_ai_chat_sidebar_width_restore(target_width, panel)
            QTimer.singleShot(360, lambda: setattr(self, "_ai_chat_width_store_suspended", False))
        self._schedule_sidebar_button_position_update()

    def _make_sidebar_toggle_icon(self, color: QColor, collapsed: bool) -> QIcon:
        size = 16
        scale = 3
        image = QImage(size * scale, size * scale, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)

        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.scale(scale, scale)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)

        def chevron_points(origin_x: float, origin_y: float, width: float, height: float, *, points_right: bool):
            mid_y = origin_y + height / 2.0
            if points_right:
                return [
                    QPointF(origin_x, origin_y),
                    QPointF(origin_x + width, mid_y),
                    QPointF(origin_x, origin_y + height),
                    QPointF(origin_x + width * 0.28, origin_y + height),
                    QPointF(origin_x + width * 1.28, mid_y),
                    QPointF(origin_x + width * 0.28, origin_y),
                ]
            return [
                QPointF(origin_x + width, origin_y),
                QPointF(origin_x, mid_y),
                QPointF(origin_x + width, origin_y + height),
                QPointF(origin_x + width * 0.72, origin_y + height),
                QPointF(origin_x - width * 0.28, mid_y),
                QPointF(origin_x + width * 0.72, origin_y),
            ]

        points_right = bool(collapsed)
        for idx in range(3):
            start_x = 1.4 + idx * 4.2
            polygon = QPolygonF(chevron_points(start_x, 2.2, 3.3, 11.6, points_right=points_right))
            painter.drawPolygon(polygon)

        painter.end()
        pix = QPixmap.fromImage(image)
        pix.setDevicePixelRatio(scale)
        return QIcon(pix)

    def _update_sidebar_toggle_action_state(self):
        if not hasattr(self, "action_sidebar_toggle"):
            return
        icon_color = self._get_toolbar_icon_color()

        collapsed = bool(getattr(self, "_sidebar_collapsed", False))
        action_text = "展开侧边栏" if collapsed else "收起侧边栏"
        self.action_sidebar_toggle.setText(action_text)
        self.action_sidebar_toggle.setToolTip(action_text)
        self.action_sidebar_toggle.setIcon(self._make_sidebar_toggle_icon(icon_color, collapsed))
        apply_i18n_to_widget(self, getattr(self.app, "repository", None))

    def export_current_page(self):
        if not self.is_document_loaded or not self.pdf_filepath:
            return

        current_page_idx = self.pdf_view.pageNavigator().currentPage()

        # 生成默认文件名
        base_name = os.path.splitext(os.path.basename(self.pdf_filepath))[0]
        default_filename = f"{base_name}_page{current_page_idx + 1}.pdf"

        # 弹出保存对话框
        save_path, _ = QFileDialog.getSaveFileName(self, "导出单页", default_filename, "PDF Files (*.pdf)")

        if save_path:
            try:
                # 委托给 BookService 处理导出
                self.app.book_service.export_single_page(self.pdf_filepath, current_page_idx, save_path)

                QMessageBox.information(self, "成功", f"已成功导出第 {current_page_idx + 1} 页！")
            except Exception as e:
                QMessageBox.critical(self, "导出失败", f"导出过程中出错:\n{str(e)}")

    def setup_connections(self):
        self.action_back.triggered.connect(self.close_document)
        self.action_add_bookmark.triggered.connect(self.add_bookmark)
        self.action_insert_textbox.triggered.connect(self.insert_textbox_manually)
        self.action_prev.triggered.connect(lambda: self.go_to_previous_page(focus_on_bottom=True))
        self.action_next.triggered.connect(self.go_to_next_page)
        self.action_immersive.triggered.connect(self.toggle_immersive_mode)
        self.action_quick_switch.triggered.connect(self.quick_switch_page)
        self.action_mark_quick_switch_anchor.triggered.connect(self.mark_active_quick_switch_anchor)
        if hasattr(self, "action_focus_line"):
            self.action_focus_line.toggled.connect(self._on_focus_line_toggled)
        self.pdf_view.pageNavigator().currentPageChanged.connect(self.on_page_changed)
        self.pdf_view.pageNavigator().backAvailableChanged.connect(self.update_nav_buttons)
        self.pdf_view.pageNavigator().forwardAvailableChanged.connect(self.update_nav_buttons)
        self.pdf_view.zoomFactorChanged.connect(self.update_zoom_label)
        self.pdf_view.viewport().installEventFilter(self)

    def update_zoom_label(self, zoom_factor):
        percentage = int(zoom_factor * 100)
        self.zoom_label.setText(f"{percentage}%")
        self._persist_zoom_factor(zoom_factor)

    def _on_focus_line_toggled(self, checked: bool):
        if hasattr(self, "text_selection_overlay"):
            self.text_selection_overlay.set_focus_line_enabled(checked)
        self._update_focus_line_action_icon()
        self._show_focus_line_hint(checked)

    def _ensure_focus_line_hint_widget(self):
        if hasattr(self, "_focus_line_hint_label") and self._focus_line_hint_label is not None:
            return
        self._focus_line_hint_label = QLabel(self)
        self._focus_line_hint_label.setObjectName("focusLineHintLabel")
        self._focus_line_hint_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._focus_line_hint_label.setStyleSheet(
            "QLabel#focusLineHintLabel {"
            "background: rgba(15, 17, 21, 0.74);"
            "color: #f3f4f6;"
            "border: 1px solid rgba(255, 255, 255, 0.18);"
            "border-radius: 10px;"
            "padding: 6px 12px;"
            "font-size: 9pt;"
            "font-weight: 600;"
            "}"
        )
        self._focus_line_hint_label.hide()

    def _active_reading_area_widget(self) -> QWidget:
        if getattr(self, "document_format", "pdf") == "epub":
            reader = getattr(self, "epub_reader", None)
            view = getattr(reader, "view", None)
            if isinstance(view, QWidget) and view.isVisible():
                return view
            if isinstance(reader, QWidget):
                return reader
        viewport = self.pdf_view.viewport()
        if isinstance(viewport, QWidget) and viewport.isVisible():
            return viewport
        return self.pdf_view

    def _position_focus_line_hint_widget(self):
        label = getattr(self, "_focus_line_hint_label", None)
        if label is None:
            return
        label.adjustSize()
        area = self._active_reading_area_widget()
        top_left = area.mapTo(self, QPoint(0, 0))
        area_width = max(1, int(area.width() or 1))
        area_height = max(1, int(area.height() or 1))
        x = int(top_left.x() + max(8, (area_width - label.width()) // 2))
        y = int(top_left.y() + max(8, area_height - label.height() - 28))
        x = min(max(int(top_left.x()) + 8, x), int(top_left.x() + area_width - label.width() - 8))
        y = min(max(int(top_left.y()) + 8, y), int(top_left.y() + area_height - label.height() - 8))
        label.move(x, y)

    def _show_reading_area_hint(self, text: str, duration_ms: int = 1500):
        clean_text = str(text or "").strip()
        if not clean_text:
            self._hide_focus_line_hint()
            return
        self._ensure_focus_line_hint_widget()
        label = getattr(self, "_focus_line_hint_label", None)
        if label is None:
            return
        label.setText(clean_text)
        self._position_focus_line_hint_widget()
        label.show()
        label.raise_()
        self._focus_hint_timer.start(max(300, int(duration_ms or 1500)))

    def _show_focus_line_hint(self, enabled: bool):
        self._show_reading_area_hint("聚焦模式已开启" if enabled else "聚焦模式已关闭", 1500)

    def _hide_focus_line_hint(self):
        label = getattr(self, "_focus_line_hint_label", None)
        if label is not None:
            label.hide()

    def _notify_user_activity(self):
        if getattr(self, "_is_textbox_insert_mode", False):
            return
        if not self.is_immersive_mode:
            return
        if not getattr(self, "_immersive_auto_hide_cursor", True):
            return
        if self._is_cursor_hidden_in_immersive:
            self._set_immersive_cursor_visible(True)
        self._immersive_cursor_hide_timer.start()

    def _set_immersive_cursor_visible(self, visible: bool):
        target_cursor = Qt.CursorShape.ArrowCursor if visible else Qt.CursorShape.BlankCursor
        for w in (self, self.pdf_view, self.pdf_view.viewport()):
            try:
                w.setCursor(target_cursor)
            except Exception:
                pass
        self._is_cursor_hidden_in_immersive = not visible

    def _is_cursor_over_visible_panel(self, panel: QWidget | None) -> bool:
        if panel is None or not panel.isVisible():
            return False
        try:
            global_pos = QCursor.pos()
            local_pos = panel.mapFromGlobal(global_pos)
            return panel.rect().contains(local_pos)
        except Exception:
            return False

    def _is_cursor_over_sidebar_panel(self) -> bool:
        sidebar = getattr(self, "sidebar_widget", None)
        if self._is_cursor_over_visible_panel(sidebar):
            return True

        ai_chat_dock = getattr(self, "_ai_chat_dock", None)
        if self._is_cursor_over_visible_panel(ai_chat_dock):
            return True

        workspace_dock = getattr(self, "_ai_chat_workspace_dock", None)
        if self._is_cursor_over_visible_panel(workspace_dock):
            return True

        return False

    def _hide_cursor_if_idle(self):
        if not self.is_immersive_mode:
            return
        if not getattr(self, "_immersive_auto_hide_cursor", True):
            return
        if self._is_cursor_over_sidebar_panel():
            self._set_immersive_cursor_visible(True)
            self._immersive_cursor_hide_timer.start()
            return
        self._set_immersive_cursor_visible(False)

    def _restore_cursor_visibility(self):
        self._immersive_cursor_hide_timer.stop()
        for w in (self, self.pdf_view, self.pdf_view.viewport()):
            try:
                w.unsetCursor()
            except Exception:
                pass
        self._is_cursor_hidden_in_immersive = False

    def _persist_zoom_factor(self, zoom_factor):
        try:
            if not self.is_document_loaded:
                return False
            if getattr(self, "document_format", "pdf") == "epub":
                return False
            effective_path = self._ocr_replacement_for_current or self.pdf_filepath
            if not effective_path:
                return
            self.app.repository.upsert_book(effective_path, zoom_factor=zoom_factor)
        except Exception:
            pass

    def _set_reader_adapter(self, document_format: str):
        self.reader_adapter = create_reader_adapter(self, document_format)
        return self.reader_adapter

    def _reader_adapter_for_current_format(self):
        adapter = getattr(self, "reader_adapter", None)
        document_format = str(getattr(self, "document_format", "pdf") or "pdf").strip().lower()
        if adapter is None or str(getattr(adapter, "document_format", "") or "") != document_format:
            adapter = self._set_reader_adapter(document_format)
        return adapter

    def current_reading_position(self) -> ReadingPosition:
        return self._reader_adapter_for_current_format().current_position()

    def jump_to_reading_position(self, position: ReadingPosition) -> bool:
        document_format = str(getattr(position, "document_format", "") or getattr(self, "document_format", "pdf") or "pdf").strip().lower()
        adapter = self._reader_adapter_for_current_format()
        if str(getattr(adapter, "document_format", "") or "") != document_format:
            adapter = self._set_reader_adapter(document_format)
        return bool(adapter.jump_to(position))

    def zoom_in(self):
        self._reader_adapter_for_current_format().zoom_in()

    def zoom_out(self):
        self._reader_adapter_for_current_format().zoom_out()

    def open_document(self, filepath, page_number=0):
        book = None
        try:
            book = self.app.repository.get_book(filepath)
        except Exception:
            book = None
        document_format = str(getattr(book, "document_format", "") or "").strip().lower()
        if not document_format:
            document_format = "epub" if os.path.splitext(str(filepath or ""))[1].lower() == ".epub" else "pdf"
        adapter = self._set_reader_adapter(document_format)
        if document_format == "epub":
            location = str(page_number or "").strip() if isinstance(page_number, str) else ""
            if not location and book is not None:
                location = str(getattr(book, "last_location", "") or "")
            adapter.open(filepath, ReadingPosition(document_format="epub", location=location))
        else:
            try:
                page_index = int(page_number or 0)
            except Exception:
                page_index = 0
            adapter.open(
                filepath,
                ReadingPosition(
                    document_format="pdf",
                    display_page=max(0, page_index) + 1,
                    page_index=max(0, page_index),
                    page_label=f"第 {max(0, page_index) + 1} 页",
                ),
            )

    def _parse_epub_location(self, location: str) -> tuple[str, str]:
        clean = str(location or "").strip()
        clean = clean.split("@", 1)[0]
        if "#" in clean:
            chapter, anchor = clean.split("#", 1)
            return chapter, anchor
        return clean, ""

    def _ensure_epub_reader(self):
        reader = getattr(self, "epub_reader", None)
        if reader is not None:
            return reader
        try:
            from .epub_reader_widget import EpubReaderWidget
        except Exception:
            return None
        reader = EpubReaderWidget(
            self,
            epub_service=self.epub_service,
            annotation_repository=self.epub_annotation_repository,
        )
        reader.locationChanged.connect(self._on_epub_location_changed)
        reader.selectionChanged.connect(self._on_epub_selection_changed)
        reader.annotationAdded.connect(self._on_epub_annotation_added)
        reader.jumpRequested.connect(self.on_sidebar_anchor_jump_requested)
        reader.contextMenuRequested.connect(self._show_epub_context_menu)
        reader.hide()
        self.epub_reader = reader
        if hasattr(self, "splitter"):
            self.splitter.addWidget(reader)
        return reader

    def open_epub(self, filepath, location: str | None = None):
        self.pdf_filepath = filepath
        self.document_format = "epub"
        self._set_reader_adapter("epub")
        self._ocr_replacement_for_current = None
        self.needs_ocr = False

        if (not filepath) or (not os.path.isfile(str(filepath))):
            QMessageBox.warning(self, "文件不存在", f"无法打开文件，文件可能已被移动或删除:\n{filepath}")
            self.is_document_loaded = False
            return True

        if not self.epub_service.is_available():
            QMessageBox.warning(self, "EPUB 不可用", "EPUB 阅读需要 EbookLib，请先安装 EbookLib==0.20。")
            self.is_document_loaded = False
            return True

        epub_reader = self._ensure_epub_reader()
        if epub_reader is None or not epub_reader.is_available():
            QMessageBox.warning(self, "EPUB 不可用", "EPUB 阅读模式需要 QtWebEngine。当前运行环境未加载 QtWebEngine。")
            self.is_document_loaded = False
            return

        try:
            self.app.repository.upsert_book(filepath, document_format="epub")
            book = self.app.repository.get_book(filepath)
            book_id = self.app.repository.filepath_to_book_id(filepath) or str(getattr(book, "book_id", "") or "")
            start_location = str(location or getattr(book, "last_location", "") or "")

            if hasattr(self, "text_selection_overlay"):
                self.text_selection_overlay.close_document()
                self.text_selection_overlay.clear_search_highlights()
                self.text_selection_overlay.hide()
            self.pdf_document.close()
            self.pdf_view.hide()
            epub_reader.show()
            if hasattr(self, "splitter"):
                sidebar_width = 0 if getattr(self, "_sidebar_collapsed", False) else max(getattr(self, "_sidebar_last_width", 250), 200)
                self.splitter.setSizes([sidebar_width, 0, 950])
            try:
                style_settings = self.app.repository.get_style_settings()
            except Exception:
                style_settings = None
            epub_mode = str(getattr(style_settings, "view_mode", "continuous") if style_settings else "continuous")
            epub_spacing = int(getattr(style_settings, "view_page_spacing", 10) if style_settings else 10)
            if hasattr(self, "action_view_continuous"):
                self.action_view_continuous.blockSignals(True)
                self.action_view_continuous.setChecked(epub_mode == "continuous")
                self.action_view_continuous.blockSignals(False)
            epub_reader.load_epub(
                filepath,
                book_id,
                start_location,
                reader_mode=epub_mode,
                page_spacing=epub_spacing,
            )
            self.is_document_loaded = True
            self._epub_current_location = start_location
            self._epub_location_context = self._get_epub_location_context(start_location)
            self._epub_selected_text = ""
            self._epub_selected_payload = {}

            toc_rows = self.epub_service.get_toc(filepath)
            bookmarks = self.epub_annotation_repository.list_bookmarks(book_id)
            self.sidebar_widget.load_epub_document(filepath, toc_rows, bookmarks)
            self.page_label.setFixedWidth(96)
            self._update_epub_page_label(start_location)
            self.update_zoom_label(epub_reader.reader_zoom())
            self._set_pdf_only_features_enabled(False)
            self._apply_epub_reader_scrollbar_theme()
            self._apply_epub_reading_style()
            self._sync_ai_chat_context_to_current_file()
        except Exception as exc:
            QMessageBox.critical(self, "EPUB 打开失败", f"无法打开 EPUB 文件:\n{exc}")
            self.is_document_loaded = False


    def open_pdf(self, filepath, page_number):
        self.document_format = "pdf"
        self._set_reader_adapter("pdf")
        self.pdf_filepath = filepath
        self._ocr_replacement_for_current = None
        self._last_synced_page = -1

        # 先释放 TextSelectionOverlay 对旧共享文档的引用，再关闭旧文档
        if hasattr(self, 'text_selection_overlay'):
            self.text_selection_overlay.close_document()
        if self._shared_fitz_doc:
            try:
                self._shared_fitz_doc.close()
            except Exception:
                pass
            self._shared_fitz_doc = None

        debug.ocr(f"open_pdf filepath='{filepath}' page={page_number}")

        if (not filepath) or (not os.path.isfile(str(filepath))):
            QMessageBox.warning(self, "文件不存在", f"无法打开文件，文件可能已被移动或删除:\n{filepath}")
            self.is_document_loaded = False
            return

        # ── 打开一份共享 fitz.Document，消除重复 xref 解析 ──
        shared_fitz_doc = None
        try:
            shared_fitz_doc = fitz.open(filepath)
        except Exception as e:
            print(f"viewer_window: fitz.open failed: {e}")
            # 非致命：回退到无共享文档模式
            shared_fitz_doc = None

        try:
            self.pdf_document.load(self.pdf_filepath)
            self.is_document_loaded = True

            # 使用新的 Layout: 只有在第一次加载文档时才可能需要 setup_layout
            # 但实际上我们在 __init__ 就做好了。
            # 如果 sidebar_widget 是 None (崩溃场景)，我们这里可以恢复
            if not hasattr(self, 'sidebar_widget'):
                 self.setup_layout()
            if hasattr(self, "epub_reader"):
                self.epub_reader.hide()
            self._epub_location_context = {}
            self.pdf_view.show()
            if hasattr(self, "splitter"):
                sidebar_width = 0 if getattr(self, "_sidebar_collapsed", False) else max(getattr(self, "_sidebar_last_width", 250), 200)
                if getattr(self, "epub_reader", None) is not None:
                    self.splitter.setSizes([sidebar_width, 950, 0])
                else:
                    self.splitter.setSizes([sidebar_width, 950])
            if hasattr(self, "text_selection_overlay"):
                self.text_selection_overlay.show()
            self.page_label.setFixedWidth(80)
            self.page_label.setCursor(Qt.CursorShape.PointingHandCursor)
            self.page_label.setToolTip("点击输入页码跳转")
            self._set_pdf_only_features_enabled(True)
            try:
                self.app.repository.upsert_book(filepath, document_format="pdf")
            except Exception:
                pass

            # 设置文字选择覆盖层的文档（复用共享 fitz.Document，消除第2次 xref 解析）
            if hasattr(self, 'text_selection_overlay'):
                overlay_loaded = self.text_selection_overlay.set_document(
                    filepath, doc=shared_fitz_doc)
                if overlay_loaded is False:
                    QMessageBox.warning(self, "文档加载失败", f"无法初始化文本选择层:\n{filepath}")
                    self.is_document_loaded = False
                    if shared_fitz_doc:
                        shared_fitz_doc.close()
                    return
                self.text_selection_overlay.clear_search_highlights()

            # 还原缩放倍率
            try:
                book = self.app.repository.get_book(filepath)
                zoom_factor = getattr(book, "zoom_factor", 1.0) if book else 1.0
                if zoom_factor and zoom_factor > 0:
                    self.pdf_view.setZoomFactor(float(zoom_factor))
                    self.update_zoom_label(float(zoom_factor))
            except Exception:
                pass

            self._refresh_page_number_profile()

            self.go_to_page(page_number)

            # 加载侧边栏内容（复用共享 fitz.Document，消除第3次 xref 解析）
            self.sidebar_widget.load_document(filepath, doc=shared_fitz_doc)
            self._sync_toc_selection_to_current_page(page_number)
            QTimer.singleShot(0, self._sync_toc_selection_to_current_page)
            QTimer.singleShot(80, self._sync_toc_selection_to_current_page)

            # 切换书籍后，强制同步 AI 对话上下文到当前文件，避免沿用上一本书会话。
            self._sync_ai_chat_context_to_current_file()

            # 检查结构化状态（复用共享 fitz.Document，消除第4次 xref 解析）
            self.check_structure_status(doc=shared_fitz_doc)

            self._refresh_scrollbar_color()

            # 保存共享文档引用，供其他操作复用（text_selection_overlay 持有引用，viewer 不应重复关闭）
            self._shared_fitz_doc = shared_fitz_doc

        except Exception as e:
            QMessageBox.critical(self, "错误", f"无法打开文件: {str(e)}")
            self.is_document_loaded = False
            if shared_fitz_doc:
                shared_fitz_doc.close()

    def _sync_ai_chat_context_to_current_file(self):
        dialog = getattr(self, "_explain_dialog", None)
        panel = getattr(dialog, "chat_panel", None)
        if panel is None:
            return
        filepath = str(getattr(self, "pdf_filepath", "") or "").strip()
        if not filepath:
            return
        payload = {"candidates": [], "filepath": filepath, "document_format": str(getattr(self, "document_format", "pdf") or "pdf")}
        try:
            position = self.current_reading_position()
            payload["reading_position"] = {
                "document_format": position.document_format,
                "display_page": position.display_page,
                "page_index": position.page_index,
                "page_label": position.page_label,
                "chapter_index": position.chapter_index,
                "location": position.location,
            }
        except Exception:
            pass
        if payload["document_format"] == "epub":
            payload["last_location"] = str(getattr(self, "_epub_current_location", "") or "")
            payload["selected_text"] = str(getattr(self, "_epub_selected_text", "") or "")
            payload["epub_location_context"] = dict(getattr(self, "_epub_location_context", {}) or {})
            payload["current_page"] = payload["epub_location_context"].get("chapter_index")
            payload["current_page_display"] = str(payload["epub_location_context"].get("display_page", "") or "")
            payload["page_number_standard"] = "epub_chapter_progress"
        try:
            panel.set_context("", payload)
        except Exception:
            pass

    def _set_pdf_only_features_enabled(self, enabled: bool):
        tooltip = "EPUB 阅读模式不支持此 PDF 功能"
        pdf_actions = [
            "action_insert_textbox",
            "action_focus_line",
            "action_quick_switch",
            "action_mark_quick_switch_anchor",
            "action_export_page",
        ]
        for name in pdf_actions:
            action = getattr(self, name, None)
            if action is None:
                continue
            action.setEnabled(bool(enabled))
            if not enabled:
                action.setToolTip(tooltip)
        if enabled:
            if hasattr(self, "action_insert_textbox"):
                self.action_insert_textbox.setToolTip("插入文本框 (Insert Text Box)")
            if hasattr(self, "action_focus_line"):
                self.action_focus_line.setToolTip("注意力聚焦线 (Focus Line)")
            if hasattr(self, "action_quick_switch"):
                self.action_quick_switch.setToolTip("快速跳转(往返) (Jump) - Shortcut: D")
            if hasattr(self, "action_mark_quick_switch_anchor"):
                self.action_mark_quick_switch_anchor.setToolTip("主动快切标记（第3次清空重开）")
            if hasattr(self, "action_export_page"):
                self.action_export_page.setToolTip("导出当前页 (Export Page)")
        apply_i18n_to_widget(self, getattr(self.app, "repository", None))

    def _on_epub_location_changed(self, location: str):
        self._epub_current_location = str(location or "")
        self._epub_location_context = self._get_epub_location_context(self._epub_current_location)
        self._update_epub_page_label(self._epub_current_location)
        self._sync_ai_chat_context_to_current_file()
        if self.is_document_loaded and getattr(self, "document_format", "pdf") == "epub":
            self._epub_progress_timer.start()

    def _get_epub_location_context(self, location: str) -> dict:
        if getattr(self, "document_format", "pdf") != "epub":
            return {}
        filepath = str(getattr(self, "pdf_filepath", "") or "")
        if not filepath:
            return {}
        try:
            return self.epub_service.get_location_context(filepath, location)
        except Exception:
            return {"document_format": "epub", "location": str(location or "")}

    def _format_epub_page_label(self, context: dict | None = None) -> str:
        payload = dict(context or getattr(self, "_epub_location_context", {}) or {})
        display = str(payload.get("display_page", "") or "").strip()
        if display:
            return f" {display} "
        chapter_index = payload.get("chapter_index")
        try:
            chapter_index_int = int(str(chapter_index).strip()) if chapter_index is not None and str(chapter_index).strip() else 0
            if chapter_index_int > 0:
                return f" {chapter_index_int} "
        except Exception:
            pass
        return " EPUB "

    def _update_epub_page_label(self, location: str = ""):
        if getattr(self, "document_format", "pdf") != "epub":
            return
        context = dict(getattr(self, "_epub_location_context", {}) or {})
        if location and str(context.get("location", "") or "") != str(location or ""):
            context = self._get_epub_location_context(location)
            self._epub_location_context = context
        label = self._format_epub_page_label(context)
        self.page_label.setText(label)
        self.page_label.setCursor(Qt.CursorShape.ArrowCursor)
        chapter = str(context.get("chapter_title", "") or "").strip()
        if chapter:
            self.page_label.setToolTip(f"EPUB 章节：{label.strip()}\n当前章节：{chapter}")
        else:
            self.page_label.setToolTip("EPUB 章节位置")

    def _on_epub_selection_changed(self, text: str, payload: dict):
        self._epub_selected_text = str(text or "")
        self._epub_selected_payload = dict(payload or {})
        self._sync_ai_chat_context_to_current_file()

    def _clean_epub_selected_text(self, text: str) -> str:
        overlay = getattr(self, "text_selection_overlay", None)
        if overlay is not None and hasattr(overlay, "_clean_text"):
            try:
                return str(overlay._clean_text(str(text or "")) or "").strip()
            except Exception:
                pass
        return " ".join(str(text or "").split())

    def _epub_selection_context_payload(self, selected_text: str = "") -> dict:
        location_context = dict(getattr(self, "_epub_location_context", {}) or {})
        text_value = self._clean_epub_selected_text(selected_text or getattr(self, "_epub_selected_text", "") or "")
        return {
            "candidates": [],
            "filepath": self.pdf_filepath,
            "document_format": "epub",
            "last_location": str(getattr(self, "_epub_current_location", "") or ""),
            "selected_text": text_value,
            "selection": dict(getattr(self, "_epub_selected_payload", {}) or {}),
            "epub_location_context": location_context,
            "current_page": location_context.get("chapter_index"),
            "current_page_display": str(location_context.get("display_page", "") or ""),
            "page_number_standard": "epub_chapter_progress",
        }

    def _apply_reader_context_menu_style(self, menu: QMenu):
        overlay = getattr(self, "text_selection_overlay", None)
        if overlay is not None and hasattr(overlay, "_apply_context_menu_style"):
            try:
                overlay._apply_context_menu_style(menu)
                return
            except Exception:
                pass
        menu.setStyleSheet(
            "QMenu { background-color: #1c1f26; color: #f1f5f9; border: 1px solid #3b4252; }"
            "QMenu::item { padding: 6px 18px; }"
            "QMenu::item:selected { background-color: #3a4254; color: #ffffff; }"
            "QMenu::separator { height: 1px; background: #2c3340; margin: 4px 8px; }"
        )

    def _apply_epub_annotation_from_menu(self, kind: str, color: str):
        reader = getattr(self, "epub_reader", None)
        if reader is None:
            return
        reader.apply_selection_annotation(kind, color)

    def _apply_epub_custom_highlight(self):
        color = QColorDialog.getColor(QColor("#ffdc50"), self, "选择高亮颜色")
        if color.isValid():
            self._apply_epub_annotation_from_menu("highlight", color.name())

    def _show_epub_context_menu(self, pos):
        if getattr(self, "document_format", "pdf") != "epub":
            return
        reader = getattr(self, "epub_reader", None)
        if reader is None:
            return

        selected_text = self._clean_epub_selected_text(getattr(self, "_epub_selected_text", "") or "")
        menu = QMenu(reader)
        self._apply_reader_context_menu_style(menu)

        if selected_text:
            copy_action = menu.addAction("复制")
            copy_action.triggered.connect(reader.copy_selection_to_clipboard)

            explain_action = menu.addAction("解释")
            explain_action.triggered.connect(
                lambda _checked=False, text=selected_text: self._handle_explain_request(
                    text,
                    self._epub_selection_context_payload(text),
                )
            )

            menu.addSeparator()

            highlight_menu = menu.addMenu("高亮")
            highlight_colors = [
                ("黄色", "#ffdc50"),
                ("绿色", "#99ff99"),
                ("蓝色", "#99ccff"),
                ("粉色", "#ffccdd"),
                ("橙色", "#ffcc66"),
            ]
            for name, color in highlight_colors:
                action = highlight_menu.addAction(name)
                action.triggered.connect(
                    lambda _checked=False, color_value=color: self._apply_epub_annotation_from_menu("highlight", color_value)
                )
            highlight_menu.addSeparator()
            highlight_menu.addAction("自定义...").triggered.connect(self._apply_epub_custom_highlight)

            underline_menu = menu.addMenu("下划线")
            underline_colors = [
                ("红色", "#ff0000"),
                ("蓝色", "#2563eb"),
                ("绿色", "#009933"),
            ]
            for name, color in underline_colors:
                action = underline_menu.addAction(name)
                action.triggered.connect(
                    lambda _checked=False, color_value=color: self._apply_epub_annotation_from_menu("underline", color_value)
                )
        else:
            menu.addAction(self.action_add_bookmark)
            menu.addSeparator()
            self._update_immersive_action_text()
            menu.addAction(self.action_immersive)

        global_pos = QCursor.pos()
        view = getattr(reader, "view", None)
        if view is not None:
            try:
                global_pos = view.mapToGlobal(pos)
            except Exception:
                global_pos = QCursor.pos()
        menu.exec(global_pos)

    def _on_epub_annotation_added(self, _annotation: dict):
        try:
            self._show_reading_area_hint("EPUB 标注已保存到本地", 1800)
        except Exception:
            pass

    def _save_epub_progress(self):
        if getattr(self, "document_format", "pdf") != "epub":
            return
        filepath = str(getattr(self, "pdf_filepath", "") or "")
        location = str(getattr(self, "_epub_current_location", "") or "")
        if not filepath:
            return
        try:
            chapter_index = 0
            context = dict(getattr(self, "_epub_location_context", {}) or {})
            try:
                chapter_index = int(context.get("chapter_index", 0) or 0)
            except Exception:
                chapter_index = 0
            if chapter_index > 0:
                self.app.repository.upsert_book(filepath, document_format="epub", last_location=location, last_page=chapter_index)
            else:
                self.app.repository.upsert_book(filepath, document_format="epub", last_location=location)
        except Exception:
            pass

    def on_sidebar_anchor_jump_requested(self, location: str):
        if getattr(self, "document_format", "pdf") != "epub":
            return
        self.jump_to_reading_position(
            ReadingPosition(document_format="epub", location=str(location or ""))
        )

    def delete_epub_bookmark(self, bookmark_id: str):
        filepath = str(self.pdf_filepath or "").strip()
        book_id = self.app.repository.filepath_to_book_id(filepath)
        if not book_id:
            return
        if self.epub_annotation_repository.remove_bookmark(book_id, bookmark_id):
            bookmarks = self.epub_annotation_repository.list_bookmarks(book_id)
            toc_rows = self.epub_service.get_toc(filepath)
            self.sidebar_widget.load_epub_document(filepath, toc_rows, bookmarks)

    def open_settings(self):
        dlg = SettingsDialog(self, self.app.repository)
        # 自动保存模式下，每次设置持久化后实时刷新
        dlg.styleSettingsPersisted.connect(self._apply_pdf_night_mode)
        dlg.styleSettingsPersisted.connect(self._apply_epub_reading_style)
        # 文字色在下次启动时生效，不实时刷新（避免卡顿）
        try:
            result = dlg.exec()
            saved = result or (hasattr(dlg, "_is_autosave_enabled") and dlg._is_autosave_enabled())
            if saved:
                if getattr(dlg, "theme_changed_on_save", False):
                    reply = QMessageBox.question(
                        self,
                        "主题已保存",
                        "主题更改将在重启应用后生效。是否立即重启？",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.Yes,
                    )
                    if reply == QMessageBox.StandardButton.Yes:
                        restarted = False
                        if hasattr(self.app, "restart_application"):
                            restarted = bool(self.app.restart_application())
                        if not restarted:
                            QMessageBox.warning(self, "重启失败", "未能自动重启，请手动重启应用以应用主题。")

                # 刷新视图设置 (如页间距)
                self.update_view_settings()

                # 应用阅读区样式 (PDF 夜间模式蒙版 / EPUB 夜间模式 + 排版)
                self._apply_pdf_night_mode()
                self._apply_epub_reading_style()

                # 设置中可能修改了快捷键
                self.apply_shortcuts()
                if hasattr(self.app, "apply_shortcuts"):
                    self.app.apply_shortcuts()
        finally:
            # 返回阅读区焦点，避免空格触发设置按钮
            try:
                if hasattr(self, "pdf_view"):
                    self.pdf_view.setFocus()
                    self.pdf_view.viewport().setFocus()
                if hasattr(self, "text_selection_overlay"):
                    self.text_selection_overlay.setFocus()
            except Exception:
                pass

    def update_view_settings(self):
        """重新读取并应用视图相关的配置"""
        settings = self.app.repository.get_style_settings()
        
        # 应用视图模式
        mode_str = getattr(settings, "view_mode", "continuous")
        is_continuous = (mode_str == "continuous")
        
        # 如果当前 action 状态不一致，手动触发切换
        # (因为 action_view_continuous.triggered 已连接 toggle_view_continuous)
        if self.action_view_continuous.isChecked() != is_continuous:
            self.action_view_continuous.setChecked(is_continuous)
            self.toggle_view_continuous(is_continuous)

        if getattr(self, "document_format", "pdf") == "epub":
            if hasattr(self, "epub_reader"):
                self.epub_reader.set_reader_mode(
                    "continuous" if is_continuous else "discrete",
                    int(getattr(settings, "view_page_spacing", 10) or 10),
                )
            self._hide_expand_button_in_immersive = getattr(settings, "hide_expand_button_in_immersive", False)
            self._immersive_auto_hide_cursor = getattr(settings, "immersive_auto_hide_cursor", True)
            if not self._immersive_auto_hide_cursor and self._is_cursor_hidden_in_immersive:
                self._restore_cursor_visibility()
            self._update_sidebar_toggle_action_state()
            if self.is_document_loaded:
                self._update_epub_page_label(getattr(self, "_epub_current_location", ""))
            return
        
        # 再次确保间距正确应用 (toggle 里面可能只设置了 mode)
        if is_continuous:
            spacing = getattr(settings, "view_page_spacing", 10)
            self.pdf_view.setPageSpacing(spacing)

        # 其他阅读设置
        if hasattr(self, "text_selection_overlay"):
            self.text_selection_overlay.set_auto_include_sentence_punct(
                getattr(settings, "auto_select_sentence_punct", True)
            )
            focus_current, focus_other, max_non_current, scroll_ahead = self._resolve_focus_line_colors(settings)
            self.text_selection_overlay.set_focus_line_visual_settings(
                focus_current,
                focus_other,
                max_non_current,
                scroll_ahead,
            )
            self.text_selection_overlay.set_focus_line_settings(
                getattr(settings, "focus_line_k_ms", 320),
                getattr(settings, "focus_line_cwnd_initial", 2.0),
                getattr(settings, "focus_line_cwnd_min", 1.0),
                getattr(settings, "focus_line_cwnd_max", 90.0),
                getattr(settings, "focus_line_speed_boost", 1.6),
                getattr(settings, "focus_line_shrink_ramp_ms", 500),
                getattr(settings, "focus_line_logistic_a", 8.0),
                getattr(settings, "focus_line_shrink_min_speed", 1.0),
                getattr(settings, "focus_line_shrink_max_speed", 80.0),
                getattr(settings, "focus_line_threshold_p", 10),
                getattr(settings, "focus_line_cs_decay_ms", 2000),
                getattr(settings, "focus_line_shrink_delay_ms", 5000),
                getattr(settings, "focus_line_algorithm", "extend_hold"),
            )
            self._focus_line_algorithm = str(getattr(settings, "focus_line_algorithm", "extend_hold") or "extend_hold")
        self._hide_expand_button_in_immersive = getattr(settings, "hide_expand_button_in_immersive", False)
        self._immersive_auto_hide_cursor = getattr(settings, "immersive_auto_hide_cursor", True)
        # 若关闭了自动隐藏光标，恢复光标可见
        if not self._immersive_auto_hide_cursor and self._is_cursor_hidden_in_immersive:
            self._restore_cursor_visibility()
        self._apply_discrete_page_extend_margin(settings)
        self._update_sidebar_toggle_action_state()
        self._refresh_page_number_profile()
        if self.is_document_loaded:
            self.update_page_label(self.pdf_view.pageNavigator().currentPage())


    # --- 结构化检测与 OCR ---

    def check_structure_status(self, doc: "fitz.Document | None" = None):
        # 1. 先查数据库（已有任何状态记录即视为已检测，避免每次打开都重复扫描）
        book = self.app.repository.get_book(self.pdf_filepath)
        db_status = book.structure_status.value if book else "none"

        # 数据库中已有确定的状态记录 → 跳过扫描
        if db_status in ("structured", "text_only", "toc_only", "image"):
            self.needs_ocr = (db_status not in ("structured",))
            return

        # 2. 数据库无记录 → 首次严格检测（复用共享 fitz.Document）
        final_status = self._perform_strict_check(doc=doc)

        # 更新数据库 (via Service to Repository)
        self.app.book_service.update_book_status(self.pdf_filepath, final_status)

        if final_status != "structured":
            self.needs_ocr = True
        else:
            self.needs_ocr = False

    def _perform_strict_check(self, doc: "fitz.Document | None" = None):
        """
        判定逻辑 (Using PdfService)。若提供 doc= 参数则复用已打开文档。
        """
        try:
            # 委托 PdfService 进行检测，传递共享文档避免重复 xref 解析
            return self.app.pdf_service.scan_structure_status(self.pdf_filepath, doc=doc)
        except Exception as e:
            print(f"Error checking structure: {e}")
            return "image"

    def prompt_for_ocr(self, current_status):
        # 如果后台已有任务在运行，则不再弹窗
        if self.app.ocr_service.is_running():
            return

        title = "发现纯图片文档" if current_status == "image" else "发现未结构化文档"
        hint = "该文档缺少文字层" if current_status == "image" else "该文档缺少目录结构"

        msg = QMessageBox(self)
        msg.setWindowTitle("增强建议")
        msg.setText(f"{title} ({hint})。")
        msg.setInformativeText(
            "是否在后台进行智能结构化处理？\n(生成双层PDF、智能目录)\n\n您可以在设置(⚙)中调整性能策略。")
        msg.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        msg.setDefaultButton(QMessageBox.StandardButton.Yes)

        if msg.exec() == QMessageBox.StandardButton.Yes:
            self.start_ocr_process()

    def start_ocr_process(self):
        if self.app.ocr_service.is_running():
            QMessageBox.warning(self, "忙碌", "后台已有任务正在运行。")
            return

        # 启动任务
        success = self.app.ocr_service.start_task(self.pdf_filepath)
        if success:
            self._active_ocr_filepath = self.pdf_filepath
            self.ocr_progress_widget.setVisible(True)
            self.ocr_label.setText("正在启动...")

    @Slot(str, str)
    def on_global_ocr_warning(self, title, msg):
        # OCR 警告不应阻塞主线程弹模态对话框。输出到控制台即可，
        # OCR 结束时如有错误会通过 finished 信号通知。
        print(f"[OCR] viewer_window warning: {title} | {msg}")
        
    @Slot(str, str, str)
    def on_global_ocr_confirmation(self, filepath, title, message):
        pass

    # --- 全局 OCR 信号回调 ---

    def on_global_ocr_estimate(self, filepath, time_str):
        if self._active_ocr_filepath and filepath == self._active_ocr_filepath:
            self.ocr_label.setText(time_str)

    def on_global_ocr_progress(self, filepath, current, total):
        if self._active_ocr_filepath and filepath == self._active_ocr_filepath:
            self.ocr_progress_widget.setVisible(True)
            self.ocr_bar.setMaximum(total)
            self.ocr_bar.setValue(current)

    def toggle_ocr_pause(self):
        if self.app.ocr_service.is_paused():
            self.app.ocr_service.resume_task()
            self.btn_ocr_pause.setText("⏸")
            self.btn_ocr_pause.setToolTip("暂停")
        else:
            self.app.ocr_service.pause_task()
            self.btn_ocr_pause.setText("▶")
            self.btn_ocr_pause.setToolTip("继续")

    def cancel_ocr_task(self):
        reply = QMessageBox.question(
            self, 
            "取消任务", 
            "确定要取消当前的 OCR 增强任务吗？\n已处理的进度将丢失。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.app.ocr_service.stop_task()

    def on_global_ocr_status(self, filepath, text):
        if self._active_ocr_filepath and filepath == self._active_ocr_filepath:
            self.ocr_label.setText(text)

    # [新增] 处理 OCR 确认请求（例如目录质量低）
    # def on_global_ocr_confirmation(self, filepath, title, message):
    #     if self.pdf_filepath and filepath == self.pdf_filepath:
    #         reply = QMessageBox.question(
    #             self,
    #             title,
    #             message,
    #             QMessageBox.Yes | QMessageBox.No,
    #             QMessageBox.No
    #         )
    #
    #         decision = 'apply' if reply == QMessageBox.Yes else 'discard'
    #         # 将决定回传给 Manager，由 Manager 转发给 Worker
    #         # self.app.ocr_service.set_user_decision(decision)

    def on_global_ocr_finished(self, success, msg, old_path, new_path):
        # 无论当前 Viewer 是否已切换到 new_path，都要把本次任务的 UI 状态收口
        debug.ocr(
            "finished "
            f"success={success} old='{old_path}' new='{new_path}' "
            f"active='{self._active_ocr_filepath}' current='{self.pdf_filepath}'"
        )
        # 1) UI 收口：只有阅读页发起的任务才显示进度条，因此按 active 匹配收口
        if self._active_ocr_filepath and old_path == self._active_ocr_filepath:
            self.ocr_progress_widget.setVisible(False)
            self._active_ocr_filepath = None

        def _norm(p: str) -> str:
            try:
                return os.path.normcase(os.path.normpath(p))
            except Exception:
                return str(p)

        # 2) 数据更新：无论从书架还是阅读页发起，finished 都应迁移库数据
        if not success or not new_path:
            return

        is_viewer_active = False
        try:
            is_viewer_active = self.app.stacked_widget.currentWidget() is self
        except Exception:
            is_viewer_active = False

        is_same_current_doc = bool(self.pdf_filepath) and _norm(self.pdf_filepath) == _norm(old_path)
        finished_stage = str(getattr(self.app.ocr_service, "last_finished_stage", "ocr") or "ocr")

        # 先迁移数据与状态（两种界面都需要）
        current_page = 0
        try:
            current_page = self.pdf_view.pageNavigator().currentPage()
        except Exception:
            current_page = 0

        self.app.repository.update_book_path(old_path, new_path)
        self.app.book_service.update_book_status(new_path, "structured")
        self.app.repository.upsert_book(new_path, last_page=current_page)

        if finished_stage == "deskew":
            if hasattr(self.app, "bookshelf_view"):
                self.app.bookshelf_view.refresh()
            if not (is_viewer_active and is_same_current_doc and _norm(new_path) != _norm(old_path)):
                return
            self._ocr_replacement_for_current = new_path
            reply = QMessageBox.question(
                self,
                "倾斜校正完成",
                "当前文档已完成倾斜校正。\n是否立即打开校正后的新版本并跳回当前页？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._ocr_replacement_for_current = None
                try:
                    self.open_pdf(new_path, current_page)
                except Exception:
                    pass
            return

        # 书架页：自动刷新列表
        if not is_viewer_active:
            if hasattr(self.app, "bookshelf_view"):
                self.app.bookshelf_view.refresh()
            return

        # 阅读页：只在“当前正在读的就是该任务对应文档”时弹窗
        if not is_same_current_doc:
            return

        # 若当前仍在读 old_path，记录替代路径，避免 close_document 写回旧路径
        self._ocr_replacement_for_current = new_path

        reply = QMessageBox.question(
            self,
            "处理完成",
            "当前文档已完成结构化增强！\n是否立即打开新版本并跳回当前页？\n(阅读进度将保留)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )

        if reply == QMessageBox.StandardButton.Yes:
            # 直接打开新版本并跳回同一页（不返回书架）
            self._ocr_replacement_for_current = None
            try:
                self.open_pdf(new_path, current_page)
            except Exception:
                pass
            try:
                if hasattr(self.app, "bookshelf_view"):
                    self.app.bookshelf_view.refresh()
            except Exception:
                pass
            return

        # 选择“不刷新”：保持当前阅读界面不跳转
        return

    def switch_to_new_version(self, old_path, new_path):
        """
        切换到 OCR 处理后的新文件
        """
        # 1. 保存旧文件的当前页码
        current_page = self.pdf_view.pageNavigator().currentPage()

        # 2. 显式更新数据库，确保状态被锁定为 'structured'
        self.app.repository.update_book_path(old_path, new_path)
        self.app.book_service.update_book_status(new_path, "structured")

        # 3. 重新加载 (打开新路径)
        self.open_pdf(new_path, current_page)

        # 4. 刷新书架 (显示新的 [已结构化] 标签)
        self.app.bookshelf_view.refresh()

    def search_in_document(self):
        if hasattr(self, "sidebar_widget"):
            self.sidebar_widget.focus_search()

    # --- End OCR ---

    def _store_scroll_state(self, page_index: int | None = None):
        if not self.is_document_loaded:
            return
        if page_index is None:
            page_index = self.pdf_view.pageNavigator().currentPage()
        try:
            h_val = int(self.pdf_view.horizontalScrollBar().value())
            v_val = int(self.pdf_view.verticalScrollBar().value())
            self._page_scroll_history[int(page_index)] = (h_val, v_val)
        except Exception:
            pass

    def _restore_scroll_state(self, page_index: int):
        if not self.is_document_loaded:
            return
        state = self._page_scroll_history.get(int(page_index))
        if not state:
            return
        h_val, v_val = state

        def apply_state():
            try:
                self.pdf_view.horizontalScrollBar().setValue(h_val)
                self.pdf_view.verticalScrollBar().setValue(v_val)
            except Exception:
                pass

        QTimer.singleShot(0, apply_state)

    def _normalize_page_number_standard(self, raw_mode: str) -> str:
        _ = raw_mode
        return "physical"

    def _get_total_pages_for_file(self, filepath: str | None = None) -> int:
        target = str(filepath or self.pdf_filepath or "").strip()
        if not target:
            return 0
        if self.is_document_loaded and target == str(self.pdf_filepath or ""):
            return int(self.pdf_document.pageCount() or 0)
        try:
            return int(self.app.pdf_service.get_page_count(target) or 0)
        except Exception:
            return 0

    def _infer_logical_page_start_for_file(self, filepath: str, total_pages: int) -> tuple[int, str]:
        if total_pages <= 0:
            return 1, "default"

        infer_fn = getattr(self.app.pdf_service, "infer_logical_page_anchor", None)
        if callable(infer_fn):
            try:
                result = infer_fn(filepath)
                if isinstance(result, (list, tuple)) and len(result) >= 2:
                    anchor = max(1, min(total_pages, int(result[0])))
                    source = str(result[1] or "default")
                    return anchor, source
                if isinstance(result, (int, float, str)):
                    anchor = max(1, min(total_pages, int(result)))
                    return anchor, "default"
                return 1, "default"
            except Exception:
                return 1, "default"

        try:
            toc_rows = self.app.pdf_service.get_toc(filepath) or []
        except Exception:
            toc_rows = []
        for row in toc_rows:
            if not isinstance(row, (list, tuple)) or len(row) < 3:
                continue
            try:
                page_num = int(row[2] or 0)
            except Exception:
                continue
            if page_num > 0:
                return max(1, min(total_pages, page_num)), "toc_first"
        return 1, "default"

    def _refresh_page_number_profile(self):
        self._page_number_standard = "physical"
        self._logical_page_start_physical = 1
        self._logical_page_start_source = "default"

    def _page_index_to_display_page(self, page_index: int) -> int:
        return int(page_index) + 1

    def convert_page_index_to_display_page(self, page_index: int) -> int:
        try:
            return self._page_index_to_display_page(int(page_index))
        except Exception:
            return int(page_index) + 1

    def _display_page_to_page_index(self, display_page: int, filepath: str | None = None) -> int | None:
        try:
            display_value = int(display_page)
        except Exception:
            return None

        target = str(filepath or self.pdf_filepath or "").strip()
        total_pages = self._get_total_pages_for_file(target)
        if total_pages <= 0:
            return None

        physical_page = display_value

        page_index = int(physical_page) - 1
        if page_index < 0 or page_index >= total_pages:
            return None
        return page_index

    def get_page_number_standard_context(self) -> dict:
        total_pages = self._get_total_pages_for_file(self.pdf_filepath)
        current_page_physical = None
        current_page_display = None
        if self.is_document_loaded:
            try:
                current_index = int(self.pdf_view.pageNavigator().currentPage())
                current_page_physical = current_index + 1
                current_page_display = self._page_index_to_display_page(current_index)
            except Exception:
                current_page_physical = None
                current_page_display = None

        return {
            "page_number_standard": "physical",
            "logical_start_physical": 1,
            "logical_start_source": "actual_page",
            "current_page_physical": current_page_physical,
            "current_page_display": current_page_display,
            "total_pages_physical": total_pages,
            "total_pages_display": total_pages,
        }

    def go_to_page(self, page_number, focus_on_bottom=False, restore_scroll=False):
        if self.is_document_loaded:
            current_page = self.pdf_view.pageNavigator().currentPage()
            if current_page != page_number:
                self._store_scroll_state(current_page)
        if self.is_quick_switch_active and not self._is_internal_switch:
            current_page = self.pdf_view.pageNavigator().currentPage()
            if page_number not in (self.quick_switch_origin, self.quick_switch_destination):
                if current_page == self.quick_switch_origin:
                    self.quick_switch_origin = page_number
                elif current_page == self.quick_switch_destination:
                    self.quick_switch_destination = page_number

        self.pdf_view.pageNavigator().jump(page_number, QPointF(0, 0), self.pdf_view.zoomFactor())
        if restore_scroll:
            self._restore_scroll_state(page_number)
        elif focus_on_bottom:
            QTimer.singleShot(0, self._scroll_to_bottom)

    def on_sidebar_jump_requested(self, page_after_jump):
        page_before_jump = self.pdf_view.pageNavigator().currentPage()
        try:
            target_page_index = max(0, int(page_after_jump))
        except Exception:
            return
        target_position = ReadingPosition(
            document_format="pdf",
            display_page=target_page_index + 1,
            page_index=target_page_index,
            page_label=f"第 {target_page_index + 1} 页",
        )

        # 主动快切仅设置起点时，普通快切激活逻辑失效（仅执行跳转）
        if self.active_anchor_cycle_state == 1:
            self.jump_to_reading_position(target_position)
            return

        self.quick_switch_origin = page_before_jump
        self.quick_switch_destination = target_page_index
        self.is_quick_switch_active = True
        # 普通快切一旦被激活，主动快切立即失效
        self.clear_active_quick_switch_anchors(show_invalid=True)
        self._update_quick_switch_action_style()
        self._is_internal_switch = True
        self.jump_to_reading_position(target_position)
        self._is_internal_switch = False

    def keyPressEvent(self, event: QKeyEvent):
        self._notify_user_activity()
        key = event.key()

        if getattr(self, "_is_textbox_insert_mode", False) and key == Qt.Key.Key_Escape:
            self._set_textbox_insert_mode(False)
            event.accept()
            return

        if getattr(self, "document_format", "pdf") == "epub":
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Up, Qt.Key.Key_PageUp):
                self.scroll_view(dy=-520)
                event.accept()
                return
            if key in (Qt.Key.Key_Right, Qt.Key.Key_Down, Qt.Key.Key_PageDown, Qt.Key.Key_Space):
                self.scroll_view(dy=520)
                event.accept()
                return

        focus_algorithm = str(getattr(self, "_focus_line_algorithm", "extend_hold") or "extend_hold")
        is_line_by_line = focus_algorithm == "line_by_line"

        if self._match_focus_line_hold_event(event):
            if not event.isAutoRepeat() and hasattr(self, "text_selection_overlay"):
                if is_line_by_line:
                    self.text_selection_overlay.step_focus_line_by_direction(1)
                else:
                    self.text_selection_overlay.set_focus_line_hold_pressed(True)
            event.accept()
            return

        if is_line_by_line and self._match_focus_line_step_up_event(event):
            if not event.isAutoRepeat() and hasattr(self, "text_selection_overlay"):
                self.text_selection_overlay.step_focus_line_by_direction(-1)
            event.accept()
            return

        if key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            if hasattr(self, "action_focus_line") and self.action_focus_line.isChecked():
                if hasattr(self, "text_selection_overlay"):
                    try:
                        if self.text_selection_overlay.is_focus_line_hold_active():
                            self.text_selection_overlay.ensure_focus_line_visible_on_scroll()
                    except Exception:
                        pass
        
        # 连续滚动模式下，方向键应保留给 QPdfView 处理原生滚动，不应劫持为翻页
        if self.pdf_view.pageMode() == QPdfView.PageMode.MultiPage:
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Up, Qt.Key.Key_Right, Qt.Key.Key_Down):
                super().keyPressEvent(event)
                return

        if key in (Qt.Key.Key_Left, Qt.Key.Key_Up): self.go_to_previous_page(
            focus_on_bottom=True); event.accept(); return
        if key in (Qt.Key.Key_Right, Qt.Key.Key_Down): self.go_to_next_page(); event.accept(); return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent):
        focus_algorithm = str(getattr(self, "_focus_line_algorithm", "extend_hold") or "extend_hold")
        is_line_by_line = focus_algorithm == "line_by_line"

        if self._match_focus_line_hold_event(event):
            if not event.isAutoRepeat() and hasattr(self, "text_selection_overlay"):
                if not is_line_by_line:
                    self.text_selection_overlay.set_focus_line_hold_pressed(False)
            event.accept()
            return
        if is_line_by_line and self._match_focus_line_step_up_event(event):
            event.accept()
            return
        super().keyReleaseEvent(event)

    def apply_shortcuts(self):
        """从全局设置读取快捷键，并绑定到阅读页动作上。"""
        try:
            settings = self.app.repository.get_style_settings()
        except Exception:
            settings = None

        shortcuts = {}
        if settings and hasattr(settings, "shortcuts") and isinstance(settings.shortcuts, dict):
            shortcuts = settings.shortcuts

        def get_list(key: str, fallback: list[str]):
            v = shortcuts.get(key, fallback)
            if isinstance(v, str):
                v = [v]
            if not isinstance(v, list):
                return fallback
            return [str(x).strip() for x in v if str(x).strip()]

        def set_action_shortcuts(action: QAction, key: str, fallback: list[str]):
            seqs = get_list(key, fallback)
            try:
                action.setShortcuts([QKeySequence(s) for s in seqs])
            except Exception:
                # 某些非法序列不应导致崩溃
                action.setShortcuts([])

        # 1) QAction 绑定
        if hasattr(self, "action_back"):
            set_action_shortcuts(self.action_back, "viewer.back_to_shelf", ["Alt+Left"])
        if hasattr(self, "action_prev"):
            set_action_shortcuts(self.action_prev, "viewer.prev_page", ["PgUp"])
        if hasattr(self, "action_next"):
            set_action_shortcuts(self.action_next, "viewer.next_page", ["PgDn"])
        if hasattr(self, "action_quick_switch"):
            set_action_shortcuts(self.action_quick_switch, "viewer.quick_switch", ["D"])
        if hasattr(self, "action_mark_quick_switch_anchor"):
            set_action_shortcuts(
                self.action_mark_quick_switch_anchor,
                "viewer.mark_quick_switch_anchor",
                ["Shift+D"],
            )
        if hasattr(self, "action_insert_textbox"):
            set_action_shortcuts(
                self.action_insert_textbox,
                "viewer.insert_textbox",
                ["Ctrl+Shift+T"],
            )
        if hasattr(self, "action_immersive"):
            set_action_shortcuts(self.action_immersive, "viewer.toggle_immersive", ["F"])
        if hasattr(self, "action_focus_line"):
            set_action_shortcuts(self.action_focus_line, "viewer.toggle_focus_line", ["H"])
        if hasattr(self, "action_zoom_in"):
            set_action_shortcuts(self.action_zoom_in, "viewer.zoom_in", ["Ctrl++"])
        if hasattr(self, "action_zoom_out"):
            set_action_shortcuts(self.action_zoom_out, "viewer.zoom_out", ["Ctrl+-"])

        # 聚焦线按住延展快捷键 (非 QAction，需要按住/松开)
        focus_hold_list = get_list("viewer.focus_line_hold", ["Space"])
        try:
            self._focus_line_hold_sequences = [QKeySequence(s) for s in focus_hold_list]
        except Exception:
            self._focus_line_hold_sequences = []

        focus_step_up_list = get_list("viewer.focus_line_step_up", ["Shift+Space"])
        try:
            self._focus_line_step_up_sequences = [QKeySequence(s) for s in focus_step_up_list]
        except Exception:
            self._focus_line_step_up_sequences = []

        # 滚动控制
        if hasattr(self, "action_scroll_up"):
            set_action_shortcuts(self.action_scroll_up, "viewer.scroll_up", ["Up"])
        if hasattr(self, "action_scroll_down"):
            set_action_shortcuts(self.action_scroll_down, "viewer.scroll_down", ["Down"])
        if hasattr(self, "action_scroll_left"):
            set_action_shortcuts(self.action_scroll_left, "viewer.scroll_left", ["Left"])
        if hasattr(self, "action_scroll_right"):
            set_action_shortcuts(self.action_scroll_right, "viewer.scroll_right", ["Right"])

        if hasattr(self, "action_settings"):
            set_action_shortcuts(self.action_settings, "viewer.open_settings", [])

        # 侧边栏收展快捷键
        if hasattr(self, "_toggle_sidebar_shortcuts"):
            for sc in self._toggle_sidebar_shortcuts:
                try:
                    sc.setEnabled(False)
                    sc.deleteLater()
                except Exception:
                    pass
        self._toggle_sidebar_shortcuts = []

        for seq in get_list("viewer.toggle_sidebar", ["Tab"]):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(self.toggle_sidebar)
            self._toggle_sidebar_shortcuts.append(sc)

        # AI 解释快捷键
        if hasattr(self, "_ai_explain_shortcuts"):
            for sc in self._ai_explain_shortcuts:
                try:
                    sc.setEnabled(False)
                    sc.deleteLater()
                except Exception:
                    pass
        self._ai_explain_shortcuts = []

        for seq in get_list("viewer.ai_explain", ["Ctrl+E"]):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.ShortcutContext.ApplicationShortcut)
            sc.activated.connect(self._handle_shortcut_ai_explain)
            self._ai_explain_shortcuts.append(sc)

        # 2) 退出沉浸：已并入切换沉浸的同一快捷键

    def _handle_shortcut_ai_explain(self):
        """通过快捷键呼出/隐藏 AI 解释对话框"""
        dock_visible = hasattr(self, "_ai_chat_dock") and self._ai_chat_dock is not None and self._ai_chat_dock.isVisible()
        cursor_over = self._is_cursor_over_sidebar_panel() if hasattr(self, "_is_cursor_over_sidebar_panel") else False
        
        if dock_visible or cursor_over:
            if hasattr(self, "_ai_chat_dock") and self._ai_chat_dock is not None:
                self._ai_chat_dock.hide()
            self._update_ai_chat_toggle_action_state()
            return

        if getattr(self, "document_format", "pdf") == "epub":
            selected_text = str(getattr(self, "_epub_selected_text", "") or "")
            context = {
                "candidates": [],
                "filepath": self.pdf_filepath,
                "document_format": "epub",
                "last_location": str(getattr(self, "_epub_current_location", "") or ""),
                "selection": dict(getattr(self, "_epub_selected_payload", {}) or {}),
            }
            self._handle_explain_request(selected_text, context)
            self._update_ai_chat_toggle_action_state()
            return

        if not hasattr(self, "text_selection_overlay"):
            self._handle_explain_request("", {"candidates": [], "filepath": getattr(self, "pdf_filepath", "")})
            return

        overlay = self.text_selection_overlay
        selected_text = ""
        try:
            selected_text = overlay._clean_text(getattr(overlay, "_selected_text", "") or "")
        except Exception:
            selected_text = ""

        try:
            context = overlay._extract_selection_context()
        except Exception:
            context = {"candidates": [], "filepath": self.pdf_filepath}

        self._handle_explain_request(selected_text, context)
        self._update_ai_chat_toggle_action_state()

    def _match_focus_line_hold_event(self, event: QKeyEvent) -> bool:
        if not hasattr(self, "action_focus_line"):
            return False
        if not self.action_focus_line.isChecked():
            return False
        seqs = getattr(self, "_focus_line_hold_sequences", [])
        if not seqs:
            return False
        try:
            mods = event.modifiers()
            mod_val = int(mods) if isinstance(mods, int) else int(getattr(mods, "value", 0))
            combo = QKeySequence(int(event.key()) | mod_val)
        except Exception:
            return False
        for s in seqs:
            if s.matches(combo) == QKeySequence.SequenceMatch.ExactMatch:
                return True
        return False

    def _match_focus_line_step_up_event(self, event: QKeyEvent) -> bool:
        if not hasattr(self, "action_focus_line"):
            return False
        if not self.action_focus_line.isChecked():
            return False
        seqs = getattr(self, "_focus_line_step_up_sequences", [])
        if not seqs:
            return False
        try:
            mods = event.modifiers()
            mod_val = int(mods) if isinstance(mods, int) else int(getattr(mods, "value", 0))
            combo = QKeySequence(int(event.key()) | mod_val)
        except Exception:
            return False
        for s in seqs:
            if s.matches(combo) == QKeySequence.SequenceMatch.ExactMatch:
                return True
        return False

    def add_bookmark(self):
        if not self.is_document_loaded: return
        if getattr(self, "document_format", "pdf") == "epub":
            location = str(getattr(self, "_epub_current_location", "") or "")
            if not location:
                QMessageBox.information(self, "添加书签", "当前 EPUB 阅读位置尚未就绪。")
                return
            chapter_href, anchor = self._parse_epub_location(location)
            default_name = "EPUB 书签"
            text, ok = QInputDialog.getText(self, "添加书签", "书签名称:", QLineEdit.EchoMode.Normal, default_name)
            if ok and text:
                book_id = self.app.repository.filepath_to_book_id(self.pdf_filepath)
                if book_id:
                    self.epub_annotation_repository.add_bookmark(
                        book_id,
                        title=text,
                        location=location,
                        chapter_href=chapter_href,
                        anchor=anchor,
                    )
                    bookmarks = self.epub_annotation_repository.list_bookmarks(book_id)
                    filepath = str(self.pdf_filepath or "").strip()
                    toc_rows = self.epub_service.get_toc(filepath)
                    self.sidebar_widget.load_epub_document(filepath, toc_rows, bookmarks)
            return
        current_page = self.pdf_view.pageNavigator().currentPage()
        default_name = f"书签 - 第 {self._page_index_to_display_page(current_page)} 页"
        text, ok = QInputDialog.getText(self, "添加书签", "书签名称:", QLineEdit.EchoMode.Normal, default_name)
        if ok and text:
            self._add_bookmark_for_page(current_page, text)

    def insert_textbox_manually(self):
        if not self.is_document_loaded or not self.pdf_filepath:
            QMessageBox.information(self, "插入文本框", "当前未打开文档。")
            return

        # 二次触发用于快速取消放置模式。
        self._set_textbox_insert_mode(not self._is_textbox_insert_mode)

    def _set_textbox_insert_mode(self, enabled: bool):
        enabled = bool(enabled) and bool(self.is_document_loaded and self.pdf_filepath)

        if not enabled:
            self._cancel_textbox_draw()
            self._dispose_textbox_editor()
        self._is_textbox_insert_mode = enabled

        if enabled:
            self._immersive_cursor_hide_timer.stop()

        target_cursor = Qt.CursorShape.CrossCursor if enabled else None
        for w in (self, self.pdf_view, self.pdf_view.viewport(), getattr(self, "text_selection_overlay", None)):
            if w is None:
                continue
            try:
                if target_cursor is None:
                    w.unsetCursor()
                else:
                    w.setCursor(target_cursor)
            except Exception:
                pass

        if enabled:
            self._show_reading_area_hint("文本框插入模式：移动到目标位置后左键点击，右键或 Esc 取消", 2600)
        else:
            self._hide_focus_line_hint()
            if self.is_immersive_mode:
                self._notify_user_activity()

        if enabled:
            self._show_reading_area_hint("文本框插入模式：按住左键拖出文本框大小，松开后输入文字；右键或 Esc 取消", 3200)

    def _cancel_textbox_draw(self):
        band = getattr(self, "_textbox_draw_band", None)
        if band is not None:
            try:
                band.hide()
                band.deleteLater()
            except Exception:
                pass
        self._textbox_draw_band = None
        self._textbox_draw_origin = None
        try:
            self.pdf_view.viewport().releaseMouse()
        except Exception:
            pass

    def _ensure_textbox_draw_band(self):
        band = getattr(self, "_textbox_draw_band", None)
        if band is None:
            band = QRubberBand(QRubberBand.Shape.Rectangle, self.pdf_view.viewport())
            self._textbox_draw_band = band
        return band

    def _begin_textbox_draw(self, pos: QPointF):
        origin = QPoint(int(pos.x()), int(pos.y()))
        self._textbox_draw_origin = origin
        band = self._ensure_textbox_draw_band()
        band.setGeometry(QRect(origin, QSize(1, 1)))
        band.show()
        try:
            self.pdf_view.viewport().grabMouse(Qt.CursorShape.CrossCursor)
        except Exception:
            pass

    def _update_textbox_draw(self, pos: QPointF):
        origin = getattr(self, "_textbox_draw_origin", None)
        if origin is None:
            return
        current = QPoint(int(pos.x()), int(pos.y()))
        band = self._ensure_textbox_draw_band()
        band.setGeometry(QRect(origin, current).normalized())
        band.show()

    def _textbox_draw_rect_to_pdf_box(self, rect: QRect) -> tuple[int, float, float, float, float] | None:
        if rect.isNull() or rect.width() <= 0 or rect.height() <= 0:
            return None
        start = self._resolve_textbox_insert_location(QPointF(float(rect.left()), float(rect.top())))
        end = self._resolve_textbox_insert_location(QPointF(float(rect.right()), float(rect.bottom())))
        if not start or not end:
            return None
        if int(start[0]) != int(end[0]):
            return None
        page_index = int(start[0])
        x1, y1 = float(start[1]), float(start[2])
        x2, y2 = float(end[1]), float(end[2])
        return page_index, min(x1, x2), min(y1, y2), max(24.0, abs(x2 - x1)), max(18.0, abs(y2 - y1))

    def _finish_textbox_draw(self, pos: QPointF):
        origin = getattr(self, "_textbox_draw_origin", None)
        if origin is None:
            return
        rect = QRect(origin, QPoint(int(pos.x()), int(pos.y()))).normalized()
        self._cancel_textbox_draw()

        min_size = int(getattr(self, "_textbox_draw_min_screen_size", 24) or 24)
        if rect.width() < min_size or rect.height() < min_size:
            self._show_reading_area_hint("请按住左键拖出文本框大小，松开后再输入文字", 2400)
            return

        resolved = self._textbox_draw_rect_to_pdf_box(rect)
        if not resolved:
            QMessageBox.information(self, "插入文本框", "未定位到同一页内的有效区域，请在页面内容区内拖拽绘制。")
            return

        page_index, x, y, width, height = resolved
        self._create_textbox_editor(
            QPointF(float(rect.left()), float(rect.top())),
            page_index,
            x,
            y,
            width=width,
            height=height,
            screen_rect=rect,
        )

    def _dispose_textbox_editor(self):
        editor = getattr(self, "_textbox_editor_widget", None)
        for host in list(getattr(self, "_textbox_editor_event_hosts", []) or []):
            try:
                host.removeEventFilter(self)
            except Exception:
                pass
        self._textbox_editor_event_hosts = []
        if editor is not None:
            try:
                editor.removeEventFilter(self)
            except Exception:
                pass
            try:
                editor.deleteLater()
            except Exception:
                pass
        self._textbox_editor_widget = None
        self._textbox_editor_page_index = -1
        self._textbox_editor_pdf_x = 0.0
        self._textbox_editor_pdf_y = 0.0
        self._textbox_editor_width = 260.0
        self._textbox_editor_height = 88.0
        self._textbox_editor_target = None
        self._textbox_editor_mode = ""

    def _create_textbox_editor(
        self,
        pos: QPointF,
        page_index: int,
        x: float,
        y: float,
        *,
        initial_text: str = "",
        width: float = 260.0,
        height: float = 88.0,
        target: dict | None = None,
        screen_rect=None,
        mode: str = "create",
    ):
        self._dispose_textbox_editor()

        overlay = getattr(self, "text_selection_overlay", None)
        viewport = self.pdf_view.viewport()
        host = overlay if overlay is not None else viewport
        draft = QTextEdit(host)
        draft.setObjectName("textboxDraftEditor")
        draft.setAcceptRichText(False)
        draft.setPlaceholderText("请输入文本，Ctrl+Enter 确认，Esc 取消")
        draft.setPlainText(str(initial_text or ""))
        draft.setStyleSheet(
            "QTextEdit#textboxDraftEditor {"
            "background: rgba(255, 252, 224, 0.97);"
            "border: 3px solid #ff6b00;"
            "border-radius: 8px;"
            "padding: 8px;"
            "color: #111827;"
            "font-size: 10pt;"
            "selection-background-color: rgba(79, 134, 247, 0.35);"
            "}"
        )

        box_w = max(220, int(float(width or 260.0) * 1.2))
        box_h = max(96, int(float(height or 88.0) * 1.4))
        margin = 8
        if screen_rect is not None:
            left = int(screen_rect.left())
            top = int(screen_rect.top())
            box_w = max(box_w, int(screen_rect.width()))
            box_h = max(box_h, int(screen_rect.height()))
        else:
            left = int(pos.x())
            top = int(pos.y())
        max_left = max(margin, viewport.width() - box_w - margin)
        max_top = max(margin, viewport.height() - box_h - margin)
        left = min(max(margin, left), max_left)
        top = min(max(margin, top), max_top)

        draft.setGeometry(left, top, box_w, box_h)
        draft.installEventFilter(self)
        event_hosts = []
        for event_host in (host,):
            if event_host is not None and event_host is not viewport:
                try:
                    event_host.installEventFilter(self)
                    event_hosts.append(event_host)
                except Exception:
                    pass
        if overlay is not None:
            try:
                overlay.raise_()
            except Exception:
                pass
        draft.show()
        draft.raise_()
        try:
            draft.activateWindow()
        except Exception:
            pass
        draft.setFocus()

        self._textbox_editor_widget = draft
        self._textbox_editor_page_index = int(page_index)
        self._textbox_editor_pdf_x = float(x)
        self._textbox_editor_pdf_y = float(y)
        self._textbox_editor_width = max(80.0, float(width or 260.0))
        self._textbox_editor_height = max(24.0, float(height or 88.0))
        self._textbox_editor_target = dict(target) if isinstance(target, dict) else None
        self._textbox_editor_mode = str(mode or "create")
        self._textbox_editor_event_hosts = event_hosts
        if self._textbox_editor_mode == "edit":
            self._show_reading_area_hint("编辑文本框：修改内容后按 Ctrl+Enter 提交，Esc 取消", 2600)
        else:
            self._show_reading_area_hint("请输入文本内容后按 Ctrl+Enter 提交，或按 Esc 取消", 2600)

    def _textbox_editor_contains_global_pos(self, global_pos: QPoint) -> bool:
        editor = getattr(self, "_textbox_editor_widget", None)
        if editor is None:
            return False
        try:
            local_pos = editor.mapFromGlobal(global_pos)
            return bool(editor.rect().contains(local_pos))
        except Exception:
            return False

    def _confirm_textbox_editor_from_outside_click(self, event) -> bool:
        editor = getattr(self, "_textbox_editor_widget", None)
        if editor is None or event.type() != QEvent.Type.MouseButtonPress:
            return False
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        try:
            global_pos = event.globalPosition().toPoint()
        except Exception:
            global_pos = QCursor.pos()
        if self._textbox_editor_contains_global_pos(global_pos):
            return False
        self._confirm_textbox_editor()
        return True

    def _confirm_textbox_editor(self):
        editor = getattr(self, "_textbox_editor_widget", None)
        if editor is None:
            return False

        clean_text = str(editor.toPlainText() or "").strip()
        if not clean_text:
            QMessageBox.information(self, "插入文本框", "请先输入文本内容。")
            try:
                editor.setFocus()
            except Exception:
                pass
            return False

        page_index = int(getattr(self, "_textbox_editor_page_index", -1))
        x = float(getattr(self, "_textbox_editor_pdf_x", 72.0))
        y = float(getattr(self, "_textbox_editor_pdf_y", 72.0))
        width = float(getattr(self, "_textbox_editor_width", 260.0))
        height = float(getattr(self, "_textbox_editor_height", 88.0))
        target = getattr(self, "_textbox_editor_target", None)
        mode = str(getattr(self, "_textbox_editor_mode", "create") or "create")
        display_page = self._page_index_to_display_page(page_index)

        if isinstance(target, dict) and mode == "edit":
            ok, message, _payload = self._update_existing_pdf_textbox(
                target,
                new_text=clean_text,
                new_rect=fitz.Rect(x, y, x + width, y + height),
            )
            if not ok:
                QMessageBox.information(self, "文本框", str(message or "更新文本框失败"))
                try:
                    editor.setFocus()
                except Exception:
                    pass
                return False
            self._dispose_textbox_editor()
            self._show_reading_area_hint("文本框已更新", 1500)
            return True

        self._dispose_textbox_editor()
        action = {
            "type": "insert_textbox",
            "page": int(display_page),
            "text": clean_text,
            "x": float(x),
            "y": float(y),
            "width": float(width),
            "height": float(height),
            "font_size": 12,
            "text_color": [0.0, 0.0, 0.0],
            "fill_color": [1.0, 1.0, 0.88],
            "border_color": [0.2, 0.2, 0.2],
            "opacity": 1.0,
            "label": f"在第 {display_page} 页插入文本框",
        }
        self._handle_ai_action(action)
        self._set_textbox_insert_mode(False)
        return True

    def _edit_existing_pdf_textbox(self, textbox: dict):
        if not isinstance(textbox, dict):
            return False, "未找到文本框"
        overlay = getattr(self, "text_selection_overlay", None)
        if overlay is None:
            return False, "文本框覆盖层未初始化"
        pdf_rect = textbox.get("rect")
        if not isinstance(pdf_rect, fitz.Rect):
            return False, "文本框区域无效"
        try:
            page_index = int(textbox.get("page_index", self.pdf_view.pageNavigator().currentPage()) or 0)
        except Exception:
            page_index = int(self.pdf_view.pageNavigator().currentPage())
        try:
            screen_rect = overlay._pdf_to_screen_for_page(page_index, pdf_rect)
        except Exception:
            screen_rect = None
        if screen_rect is None:
            return False, "当前无法定位文本框屏幕位置"
        self._create_textbox_editor(
            QPointF(screen_rect.left(), screen_rect.top()),
            page_index,
            float(pdf_rect.x0),
            float(pdf_rect.y0),
            initial_text=str(textbox.get("text", "") or ""),
            width=float(pdf_rect.width),
            height=float(pdf_rect.height),
            target=textbox,
            screen_rect=screen_rect,
            mode="edit",
        )
        return True, "已进入文本框编辑模式"

    def _update_existing_pdf_textbox(
        self,
        textbox: dict,
        *,
        new_text: str | None = None,
        new_rect=None,
        reload_pdf: bool = True,
    ):
        if not self.pdf_filepath:
            return False, "当前未打开文档", None
        if not isinstance(textbox, dict):
            return False, "未找到文本框", None
        try:
            page_index = int(textbox.get("page_index", 0) or 0)
        except Exception:
            page_index = 0
        annot_xref = int(textbox.get("annot_xref", 0) or 0)
        fallback_text = str(textbox.get("text", "") or "")
        rect = new_rect if isinstance(new_rect, fitz.Rect) else textbox.get("rect")
        if not isinstance(rect, fitz.Rect):
            return False, "文本框区域无效", None

        ok, updated_xref, message = self.app.pdf_service.update_freetext_annot(
            self.pdf_filepath,
            page_index,
            annot_xref=annot_xref,
            text=fallback_text,
            new_text=new_text,
            x=float(rect.x0),
            y=float(rect.y0),
            width=float(rect.width),
            height=float(rect.height),
        )
        if not ok:
            return False, str(message or "更新文本框失败"), None

        if bool(reload_pdf):
            self._reload_pdf_after_external_write(target_page_index=page_index)
        payload = {
            "page_index": int(page_index),
            "annot_xref": int(updated_xref or annot_xref or 0),
            "text": str(new_text if new_text is not None else fallback_text or ""),
            "rect": fitz.Rect(rect),
        }
        return True, "文本框已更新", payload

    def _delete_existing_pdf_textbox(self, textbox: dict):
        if not self.pdf_filepath:
            return False, "当前未打开文档"
        if not isinstance(textbox, dict):
            return False, "未找到文本框"
        try:
            page_index = int(textbox.get("page_index", 0) or 0)
        except Exception:
            page_index = 0
        annot_xref = int(textbox.get("annot_xref", 0) or 0)
        fallback_text = str(textbox.get("text", "") or "")
        ok, message = self.app.pdf_service.remove_freetext_annot(
            self.pdf_filepath,
            page_index,
            annot_xref=annot_xref,
            text=fallback_text,
        )
        if not ok:
            return False, str(message or "删除文本框失败")
        self._reload_pdf_after_external_write(target_page_index=page_index)
        return True, "文本框已删除"

    def _toggle_existing_pdf_textbox_hidden(self, textbox: dict, *, hidden: bool, reload_pdf: bool = True):
        if not self.pdf_filepath:
            return False, "当前未打开文档", None
        if not isinstance(textbox, dict):
            return False, "未找到文本框", None
        try:
            page_index = int(textbox.get("page_index", 0) or 0)
        except Exception:
            page_index = 0
        annot_xref = int(textbox.get("annot_xref", 0) or 0)
        fallback_text = str(textbox.get("text", "") or "")
        ok, message = self.app.pdf_service.set_freetext_hidden(
            self.pdf_filepath,
            page_index,
            annot_xref=annot_xref,
            text=fallback_text,
            hidden=bool(hidden),
        )
        if not ok:
            return False, str(message or "切换文本框隐藏状态失败"), None
        if bool(reload_pdf):
            self._reload_pdf_after_external_write(target_page_index=page_index)
        return True, str(message or ("文本框已隐藏" if hidden else "文本框已显示")), {
            "page_index": int(page_index),
            "annot_xref": int(annot_xref),
            "text": fallback_text,
            "hidden": bool(hidden),
        }

    def _resolve_textbox_insert_location(self, pos: QPointF) -> tuple[int, float, float] | None:
        overlay = getattr(self, "text_selection_overlay", None)
        if overlay is None or not hasattr(overlay, "_screen_to_pdf_with_page"):
            return None
        try:
            loc = overlay._screen_to_pdf_with_page(pos)
        except Exception:
            return None
        if not loc or len(loc) != 2:
            return None

        try:
            page_index = int(loc[0])
            pdf_point = loc[1]
            x = max(0.0, float(getattr(pdf_point, "x", 0.0)))
            y = max(0.0, float(getattr(pdf_point, "y", 0.0)))
        except Exception:
            return None

        total_pages = int(self.app.pdf_service.get_page_count(self.pdf_filepath) or 0)
        if total_pages > 0 and (page_index < 0 or page_index >= total_pages):
            return None
        return page_index, x, y

    def _insert_textbox_at_position(self, pos: QPointF):
        resolved = self._resolve_textbox_insert_location(pos)
        if not resolved:
            QMessageBox.information(self, "插入文本框", "未定位到有效页面区域，请在页面内容区域点击。")
            return

        page_index, x, y = resolved
        self._create_textbox_editor(pos, page_index, x, y)

    def _add_bookmark_for_page(self, page_zero_based: int, title: str) -> bool:
        if not self.is_document_loaded or not self.pdf_filepath:
            return False
        try:
            page_index = int(page_zero_based)
        except Exception:
            return False
        if page_index < 0:
            return False

        total_pages = int(self.app.pdf_service.get_page_count(self.pdf_filepath) or 0)
        if total_pages > 0 and page_index >= total_pages:
            return False

        clean_title = str(title or "").strip() or f"书签 - 第 {self._page_index_to_display_page(page_index)} 页"
        self.app.repository.add_bookmark(self.pdf_filepath, page_index, clean_title)
        if hasattr(self, "sidebar_widget") and self.sidebar_widget is not None:
            self.sidebar_widget.load_bookmarks()
        return True

    def _apply_ai_add_bookmark(self, action: dict) -> dict | None:
        page_raw = action.get("page", action.get("page_number"))
        try:
            display_page = int(str(page_raw).strip())
        except Exception:
            return None
        page_index = self._display_page_to_page_index(display_page)
        if page_index is None:
            return None
        title = str(action.get("title", "") or "").strip() or f"AI 书签 - 第 {display_page} 页"
        if not self._add_bookmark_for_page(page_index, title):
            return None
        return {
            "filepath": str(self.pdf_filepath or ""),
            "page_index": int(page_index),
            "title": title,
        }

    def _apply_ai_epub_add_bookmark(self, action: dict) -> dict | None:
        location = str(getattr(self, "_epub_current_location", "") or "").strip()
        if not location:
            return None
        book_id = self.app.repository.filepath_to_book_id(self.pdf_filepath)
        if not book_id:
            return None
        chapter_href, anchor = self._parse_epub_location(location)
        title = str(action.get("title", "") or "").strip() or "AI EPUB bookmark"
        try:
            item = self.epub_annotation_repository.add_bookmark(
                book_id,
                title=title,
                location=location,
                chapter_href=chapter_href,
                anchor=anchor,
            )
            bookmarks = self.epub_annotation_repository.list_bookmarks(book_id)
            filepath = str(self.pdf_filepath or "").strip()
            toc_rows = self.epub_service.get_toc(filepath)
            self.sidebar_widget.load_epub_document(filepath, toc_rows, bookmarks)
        except Exception:
            return None
        return {
            "filepath": str(self.pdf_filepath or ""),
            "bookmark_id": str(item.get("id", "") if isinstance(item, dict) else ""),
            "book_id": str(book_id or ""),
            "title": title,
            "location": location,
        }

    def _normalize_epub_ai_mark_color(self, raw, default_name: str) -> str:
        palette = {
            "yellow": "#ffdc50",
            "green": "#99ff99",
            "blue": "#99ccff",
            "pink": "#ffccdd",
            "orange": "#ffcc66",
            "red": "#ff0000",
            "purple": "#8b5cf6",
            "cyan": "#22d3ee",
        }
        fallback = palette.get(str(default_name or "yellow").strip().lower(), "#ffdc50")
        if isinstance(raw, str):
            text = raw.strip()
            if text.startswith("#") and len(text) in {4, 7, 9}:
                return text
            return palette.get(text.lower(), fallback)
        if isinstance(raw, (list, tuple)) and len(raw) >= 3:
            try:
                values = [float(raw[0]), float(raw[1]), float(raw[2])]
            except Exception:
                return fallback
            if all(0.0 <= value <= 1.0 for value in values):
                values = [round(value * 255.0) for value in values]
            if all(0 <= value <= 255 for value in values):
                return "#{:02x}{:02x}{:02x}".format(*(int(value) for value in values))
        return fallback

    def _apply_ai_epub_mark_action(self, action_type: str, action: dict) -> dict | None:
        reader = getattr(self, "epub_reader", None)
        if reader is None:
            return None
        selected_text = self._clean_epub_selected_text(getattr(self, "_epub_selected_text", "") or "")
        if not selected_text:
            return None

        requested_text = self._clean_epub_selected_text(str(action.get("text", "") or ""))
        if requested_text and requested_text not in selected_text and selected_text not in requested_text:
            return None

        kind = "underline" if action_type == "add_underline" else "highlight"
        default_color = "cyan" if kind == "underline" else "yellow"
        color = self._normalize_epub_ai_mark_color(action.get("color"), default_color)
        try:
            request = AnnotationRequest(
                type=kind,
                position=self.current_reading_position(),
                text=selected_text,
                style={"color": color},
            )
            if not self._reader_adapter_for_current_format().add_annotation(request):
                return None
        except Exception:
            return None
        return {
            "filepath": str(self.pdf_filepath or ""),
            "ann_type": kind,
            "text": selected_text,
        }

    def _normalize_ai_mark_color(self, raw, default_name: str) -> tuple[float, float, float]:
        palette = {
            "yellow": (1.0, 1.0, 0.0),
            "green": (0.0, 1.0, 0.0),
            "blue": (0.0, 0.0, 1.0),
            "pink": (1.0, 0.4, 0.7),
            "orange": (1.0, 0.65, 0.0),
            "red": (1.0, 0.0, 0.0),
            "purple": (0.55, 0.2, 0.85),
            "cyan": (0.0, 1.0, 1.0),
        }
        fallback = palette.get(str(default_name or "yellow").strip().lower(), (1.0, 1.0, 0.0))

        if isinstance(raw, str):
            return palette.get(raw.strip().lower(), fallback)
        if isinstance(raw, (list, tuple)) and len(raw) >= 3:
            values = []
            for item in raw[:3]:
                try:
                    values.append(float(item))
                except Exception:
                    return fallback
            if any((val < 0.0 or val > 1.0) for val in values):
                return fallback
            return (values[0], values[1], values[2])
        return fallback

    def _normalize_ai_mark_text(self, text: str) -> str:
        raw = str(text or "").strip()
        if not raw:
            return ""
        cleaned = raw.replace("`", "")
        cleaned = re.sub(r"^[\"'“”‘’《》\[\]{}()\s]+", "", cleaned)
        cleaned = re.sub(r"[\"'“”‘’《》\[\]{}()\s]+$", "", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned)
        return cleaned.strip()

    def _build_ai_mark_search_candidates(self, text: str) -> list[str]:
        base = self._normalize_ai_mark_text(text)
        if not base:
            return []

        candidates: list[str] = []

        def _push(value: str):
            normalized = self._normalize_ai_mark_text(value)
            if len(normalized) < 2:
                return
            if normalized in candidates:
                return
            candidates.append(normalized)

        _push(base)

        for line in str(base).splitlines():
            _push(line)

        for part in re.split(r"[，,。！？!?；;、\n]+", base):
            _push(part)

        compact = re.sub(r"\s+", "", base)
        if len(compact) >= 4:
            _push(compact)
            if len(compact) > 36:
                _push(compact[:36])
                _push(compact[-36:])
                mid = len(compact) // 2
                _push(compact[max(0, mid - 18): mid + 18])

        candidates.sort(key=len, reverse=True)
        return candidates[:12]

    def _search_page_rects_for_ai_mark(self, page, text: str) -> tuple[list, str]:
        candidates = self._build_ai_mark_search_candidates(text)
        for candidate in candidates:
            try:
                rects = page.search_for(candidate)
            except Exception:
                rects = []
            if rects:
                return rects, candidate
        return [], ""

    def _resolve_ai_mark_target(self, doc, expected_page_index: int, text: str) -> tuple[int, list, str] | None:
        page_count = len(doc)
        if page_count <= 0:
            return None

        search_order: list[int] = []
        for delta in (0, -1, 1, -2, 2):
            index = expected_page_index + delta
            if 0 <= index < page_count and index not in search_order:
                search_order.append(index)

        for page_index in search_order:
            try:
                page = doc[page_index]
            except Exception:
                continue
            rects, matched_text = self._search_page_rects_for_ai_mark(page, text)
            if rects:
                return page_index, rects, matched_text
        return None

    def _apply_pdf_annotation_request(self, request: AnnotationRequest) -> dict | None:
        if not self.pdf_filepath or not hasattr(self, "text_selection_overlay"):
            return None

        position = getattr(request, "position", None)
        if not isinstance(position, ReadingPosition):
            return None
        if position.page_index is not None:
            try:
                page_index = max(0, int(position.page_index))
            except Exception:
                return None
        else:
            try:
                display_page = int(position.display_page or 0)
            except Exception:
                return None
            page_index = self._display_page_to_page_index(display_page)
            if page_index is None:
                return None

        text = str(getattr(request, "text", "") or "").strip()
        if not text:
            return None

        total_pages = int(self.app.pdf_service.get_page_count(self.pdf_filepath) or 0)
        if total_pages > 0 and page_index >= total_pages:
            return None

        try:
            doc = fitz.open(self.pdf_filepath)
            resolved = self._resolve_ai_mark_target(doc, page_index, text)
            doc.close()
        except Exception:
            return None
        if resolved is None:
            return None

        target_page_index, rects, matched_text = resolved

        ann_type = "underline" if str(getattr(request, "type", "") or "").strip().lower() == "underline" else "highlight"
        color = getattr(request, "color", None)
        if not (isinstance(color, tuple) and len(color) >= 3):
            color = (1.0, 1.0, 0.0) if ann_type == "highlight" else (0.0, 1.0, 1.0)

        try:
            ann_id = self.text_selection_overlay.annotation_db.add_annotation(
                self.pdf_filepath,
                target_page_index,
                ann_type,
                color,
                rects,
                text=matched_text or text,
            )
            current_page = int(self.pdf_view.pageNavigator().currentPage())
            if current_page == target_page_index:
                self.text_selection_overlay._load_page_annotations()
                self.text_selection_overlay.update()
        except Exception:
            return None
        try:
            ann_id_val = int(ann_id) if ann_id is not None else -1
        except Exception:
            ann_id_val = -1
        if ann_id_val <= 0:
            return None
        return {
            "filepath": str(self.pdf_filepath or ""),
            "page_index": int(target_page_index),
            "ann_id": ann_id_val,
            "ann_type": ann_type,
            "text": matched_text or text,
        }

    def _apply_ai_mark_action(self, action_type: str, action: dict) -> dict | None:
        page_raw = action.get("page", action.get("page_number"))
        try:
            display_page = int(str(page_raw).strip())
        except Exception:
            return None
        page_index = self._display_page_to_page_index(display_page)
        if page_index is None:
            return None

        text = str(action.get("text", "") or "").strip()
        if not text:
            return None

        ann_type = "highlight" if action_type == "add_highlight" else "underline"
        color_name = "yellow" if ann_type == "highlight" else "cyan"
        request = AnnotationRequest(
            type=ann_type,
            position=ReadingPosition(
                document_format="pdf",
                display_page=display_page,
                page_index=page_index,
                page_label=f"第 {display_page} 页",
            ),
            text=text,
            color=self._normalize_ai_mark_color(action.get("color"), color_name),
        )
        add_result = getattr(self._reader_adapter_for_current_format(), "add_annotation_result", None)
        if callable(add_result):
            result = add_result(request)
            return dict(result) if isinstance(result, dict) else None
        if self._reader_adapter_for_current_format().add_annotation(request):
            return {
                "filepath": str(self.pdf_filepath or ""),
                "page_index": int(page_index),
                "ann_id": -1,
                "ann_type": ann_type,
                "text": text,
            }
        return None

    def _apply_guided_focus_overlay(self, page_index: int, rects, text: str, color) -> bool:
        overlay = getattr(self, "text_selection_overlay", None)
        if overlay is None:
            return False
        try:
            if not overlay.set_temporary_focus_mark(page_index, rects, text=text, color=color):
                return False
            overlay.focus_temporary_focus_mark_line()
        except Exception:
            return False
        return True

    def _apply_ai_guided_focus_mark_action(self, action: dict) -> tuple[bool, str, dict | None]:
        if not self.pdf_filepath or not hasattr(self, "text_selection_overlay"):
            return False, "当前未打开 PDF 文档。", None
        if getattr(self, "document_format", "pdf") == "epub":
            return False, "EPUB 暂不支持引导学习临时焦点标记。", None

        page_raw = action.get("page", action.get("page_number"))
        try:
            display_page = int(str(page_raw).strip())
        except Exception:
            return False, "无法识别目标页码。", None
        page_index = self._display_page_to_page_index(display_page)
        if page_index is None:
            return False, "目标页码超出范围。", None

        text = str(action.get("text", "") or "").strip()
        if not text:
            return False, "缺少要聚焦的原文语段。", None

        try:
            doc = fitz.open(self.pdf_filepath)
            resolved = self._resolve_ai_mark_target(doc, page_index, text)
            doc.close()
        except Exception:
            resolved = None
        if resolved is None:
            return False, "未找到可聚焦的原文语段。", None

        target_page_index, rects, matched_text = resolved
        color = self._normalize_ai_mark_color(action.get("color"), "cyan")

        nav_snapshot = self._capture_ai_navigation_snapshot()
        self.go_to_page(int(target_page_index), restore_scroll=False)
        self._apply_guided_focus_overlay(int(target_page_index), rects, matched_text or text, color)
        QTimer.singleShot(
            0,
            lambda page=int(target_page_index), mark_rects=list(rects), mark_text=str(matched_text or text), mark_color=color: self._apply_guided_focus_overlay(
                page,
                mark_rects,
                mark_text,
                mark_color,
            ),
        )

        payload = {
            "filepath": str(self.pdf_filepath or ""),
            "page_index": int(target_page_index),
            "display_page": int(display_page),
            "text": matched_text or text,
        }
        if nav_snapshot:
            payload["navigation_snapshot"] = nav_snapshot
        return True, "已聚焦到引导学习语段。", payload

    def _apply_ai_add_text_note_action(self, action: dict) -> tuple[bool, str, dict | None]:
        if not self.pdf_filepath or not hasattr(self, "text_selection_overlay"):
            return False, "当前未打开文档", None

        # 批量模式：notes 列表
        notes = action.get("notes")
        if isinstance(notes, list):
            results = []
            failures = []
            for note_item in notes:
                ok, msg, payload = self._apply_single_text_note(note_item)
                if ok:
                    results.append(payload)
                else:
                    failures.append(msg)
            ok = len(results) > 0
            message = f"已添加 {len(results)} 条文本注释"
            if failures:
                message += f"（{len(failures)} 条失败）"
            return ok, message, {"results": results, "failures": failures} if results else None

        # 单条模式（向后兼容）
        return self._apply_single_text_note(action)

    def _apply_single_text_note(self, action: dict) -> tuple[bool, str, dict | None]:
        page_raw = action.get("page", action.get("page_number"))
        try:
            display_page = int(str(page_raw).strip())
        except Exception:
            return False, "无法识别页码", None
        page_index = self._display_page_to_page_index(display_page)
        if page_index is None:
            return False, "目标页码超出范围", None

        text = str(action.get("text", "") or "").strip()
        note = str(action.get("note", action.get("comment", "")) or "").strip()
        if not text or not note:
            return False, "文本和注释内容不能为空", None

        try:
            doc = fitz.open(self.pdf_filepath)
            resolved = self._resolve_ai_mark_target(doc, page_index, text)
            doc.close()
        except Exception:
            resolved = None
        if resolved is None:
            return False, "未找到可注释的文本", None

        target_page_index, rects, matched_text = resolved
        try:
            ann_id = self.text_selection_overlay.annotation_db.add_annotation(
                self.pdf_filepath,
                target_page_index,
                "note",
                (0.35, 0.7, 1.0),
                rects,
                text=matched_text or text,
                note=note,
            )
            current_page = int(self.pdf_view.pageNavigator().currentPage())
            if current_page == target_page_index:
                self.text_selection_overlay._load_page_annotations()
                self.text_selection_overlay.update()
        except Exception as exc:
            return False, f"添加文本注释失败: {exc}", None

        return True, "文本注释已添加", {
            "filepath": str(self.pdf_filepath or ""),
            "page_index": int(target_page_index),
            "ann_id": int(ann_id or 0),
            "ann_type": "note",
            "text": matched_text or text,
            "note": note,
        }

    def _apply_ai_update_text_note_action(self, action: dict) -> tuple[bool, str, dict | None]:
        overlay = getattr(self, "text_selection_overlay", None)
        annotation_db = getattr(overlay, "annotation_db", None)
        if overlay is None or annotation_db is None:
            return False, "标记覆盖层未初始化", None
        try:
            mark_id = int(action.get("mark_id", 0) or 0)
        except Exception:
            mark_id = 0
        note = str(action.get("note", action.get("comment", "")) or "").strip()
        if mark_id <= 0 or not note:
            return False, "mark_id 和注释内容不能为空", None
        snapshot = self._capture_annotation_snapshot_by_id(mark_id)
        if not isinstance(snapshot, dict):
            return False, "未找到可编辑的文本注释", None
        if str(snapshot.get("ann_type", "") or "").strip().lower() != "note":
            return False, "目标标记不是文本注释", None
        if not annotation_db.update_annotation_note(mark_id, note):
            return False, "更新文本注释失败", None
        try:
            overlay._load_page_annotations()
            overlay.update()
        except Exception:
            pass
        return True, "文本注释已更新", {"snapshot": snapshot, "mark_id": mark_id, "note": note}

    def _normalize_pdf_annot_color(self, raw, fallback=(0.0, 0.0, 0.0)) -> tuple[float, float, float]:
        if isinstance(raw, (list, tuple)) and len(raw) >= 3:
            values = []
            for item in raw[:3]:
                try:
                    values.append(float(item))
                except Exception:
                    return fallback
            if any((value < 0.0 or value > 1.0) for value in values):
                return fallback
            return (values[0], values[1], values[2])
        return fallback

    def _reload_pdf_after_external_write(self, target_page_index: int | None = None):
        if not self.pdf_filepath:
            return
        if target_page_index is None:
            try:
                target_page_index = int(self.pdf_view.pageNavigator().currentPage())
            except Exception:
                target_page_index = 0
        self.open_pdf(self.pdf_filepath, int(max(0, target_page_index)))

    def _apply_ai_insert_textbox_action(self, action: dict) -> tuple[bool, str, dict | None]:
        if not self.pdf_filepath:
            return False, "当前未打开文档", None

        page_raw = action.get("page", action.get("page_number"))
        try:
            display_page = int(str(page_raw).strip())
        except Exception:
            return False, "无法识别页码", None

        page_index = self._display_page_to_page_index(display_page)
        if page_index is None:
            return False, "目标页码超出范围", None

        text = str(action.get("text", "") or "").strip()
        if not text:
            return False, "文本框内容不能为空", None

        def _float_or(value, default):
            try:
                return float(value)
            except Exception:
                return float(default)

        x = _float_or(action.get("x", 72), 72)
        y = _float_or(action.get("y", 72), 72)
        width = _float_or(action.get("width", 220), 220)
        height = _float_or(action.get("height", 64), 64)
        font_size = _float_or(action.get("font_size", 12), 12)

        text_color = self._normalize_pdf_annot_color(action.get("text_color"), fallback=(0.0, 0.0, 0.0))
        fill_color = self._normalize_pdf_annot_color(action.get("fill_color"), fallback=(1.0, 1.0, 0.88))
        border_color = self._normalize_pdf_annot_color(action.get("border_color"), fallback=(0.2, 0.2, 0.2))

        ok, annot_xref, message = self.app.pdf_service.insert_textbox(
            self.pdf_filepath,
            page_index,
            text,
            x=x,
            y=y,
            width=width,
            height=height,
            font_size=font_size,
            text_color=text_color,
            fill_color=fill_color,
            border_color=border_color,
            opacity=action.get("opacity"),
            border_width=action.get("border_width"),
        )
        if not ok:
            return False, str(message or "插入文本框失败"), None

        self._reload_pdf_after_external_write(target_page_index=page_index)
        return True, "文本框已插入", {
            "filepath": str(self.pdf_filepath or ""),
            "page_index": int(page_index),
            "annot_xref": int(annot_xref or 0),
            "text": text,
            "x": float(x),
            "y": float(y),
            "width": float(width),
            "height": float(height),
            "font_size": float(font_size),
            "text_color": list(text_color),
            "fill_color": list(fill_color),
            "border_color": list(border_color),
            "opacity": action.get("opacity"),
            "border_width": action.get("border_width"),
        }

    def _capture_annotation_snapshot_by_id(self, ann_id: int) -> dict | None:
        overlay = getattr(self, "text_selection_overlay", None)
        annotation_db = getattr(overlay, "annotation_db", None)
        db_path = str(getattr(annotation_db, "db_path", "") or "").strip()
        if not db_path or not os.path.exists(db_path):
            return None

        conn = sqlite3.connect(db_path)
        try:
            cursor = conn.cursor()
            cursor.execute(
                (
                    "SELECT file_path, page_num, ann_type, color_r, color_g, color_b, rects, text, COALESCE(note, '') "
                    "FROM annotations WHERE id = ?"
                ),
                (int(ann_id),),
            )
            row = cursor.fetchone()
        except Exception:
            row = None
        finally:
            conn.close()

        if not row:
            return None

        rects_payload = []
        try:
            rects_raw = json.loads(str(row[6] or "[]"))
            if isinstance(rects_raw, list):
                for item in rects_raw:
                    if isinstance(item, (list, tuple)) and len(item) >= 4:
                        rects_payload.append([float(item[0]), float(item[1]), float(item[2]), float(item[3])])
        except Exception:
            rects_payload = []

        return {
            "id": int(ann_id),
            "filepath": str(row[0] or ""),
            "page_index": int(row[1] or 0),
            "ann_type": str(row[2] or ""),
            "color": [float(row[3] or 0.0), float(row[4] or 0.0), float(row[5] or 0.0)],
            "rects": rects_payload,
            "text": str(row[7] or ""),
            "note": str(row[8] or ""),
        }

    def _apply_ai_delete_mark_action(self, action: dict) -> tuple[bool, str, dict | None]:
        overlay = getattr(self, "text_selection_overlay", None)
        annotation_db = getattr(overlay, "annotation_db", None)
        if overlay is None or annotation_db is None:
            return False, "标记覆盖层未初始化", None

        try:
            mark_id = int(action.get("mark_id", 0) or 0)
        except Exception:
            mark_id = 0
        if mark_id <= 0:
            return False, "mark_id 无效", None

        snapshot = self._capture_annotation_snapshot_by_id(mark_id)
        if not isinstance(snapshot, dict):
            return False, "未找到可删除的标记", None

        try:
            annotation_db.delete_annotation(mark_id)
        except Exception as exc:
            return False, f"删除标记失败: {exc}", None

        target_path = str(snapshot.get("filepath", "") or "")
        if target_path == str(self.pdf_filepath or ""):
            try:
                overlay._load_page_annotations()
                overlay.update()
            except Exception:
                pass

        return True, "标记已删除", {"snapshot": snapshot}

    def _capture_pdf_textbox_snapshot(self, page_index: int, annot_xref: int, text: str) -> dict | None:
        if not self.pdf_filepath:
            return None
        try:
            payload = self.app.pdf_service.list_book_marks(
                filepath=self.pdf_filepath,
                page_start=int(page_index) + 1,
                page_end=int(page_index) + 1,
                mark_types=["textbox"],
                limit=200,
            )
        except Exception:
            payload = {}

        items = payload.get("items", []) if isinstance(payload, dict) else []
        if not isinstance(items, list):
            return None

        for item in items:
            if not isinstance(item, dict):
                continue
            if int(item.get("page_index", -1) or -1) != int(page_index):
                continue
            item_xref = int(item.get("annot_xref", 0) or 0)
            item_text = str(item.get("text", "") or "")
            if annot_xref > 0 and item_xref != annot_xref:
                continue
            if annot_xref <= 0 and text and item_text.strip() != text.strip():
                continue

            rect = item.get("position", {}).get("rect") if isinstance(item.get("position"), dict) else None
            if not isinstance(rect, list) or len(rect) < 4:
                continue

            colors = item.get("color", {}) if isinstance(item.get("color"), dict) else {}
            style = item.get("style", {}) if isinstance(item.get("style"), dict) else {}
            return {
                "filepath": str(self.pdf_filepath),
                "page_index": int(page_index),
                "annot_xref": int(item_xref),
                "text": item_text,
                "x": float(rect[0]),
                "y": float(rect[1]),
                "width": max(24.0, float(rect[2]) - float(rect[0])),
                "height": max(24.0, float(rect[3]) - float(rect[1])),
                "text_color": [0.0, 0.0, 0.0],
                "fill_color": colors.get("fill") if isinstance(colors.get("fill"), list) else [1.0, 1.0, 0.88],
                "border_color": colors.get("stroke") if isinstance(colors.get("stroke"), list) else [0.2, 0.2, 0.2],
                "opacity": style.get("opacity"),
                "border_width": style.get("border_width"),
                "hidden": bool(item.get("hidden", style.get("hidden", False))),
            }
        return None

    def _apply_ai_delete_textbox_action(self, action: dict) -> tuple[bool, str, dict | None]:
        if not self.pdf_filepath:
            return False, "当前未打开文档", None

        page_raw = action.get("page", action.get("page_number"))
        try:
            display_page = int(str(page_raw).strip())
        except Exception:
            return False, "无法识别页码", None

        page_index = self._display_page_to_page_index(display_page)
        if page_index is None:
            return False, "目标页码超出范围", None

        try:
            annot_xref = int(action.get("annot_xref", 0) or 0)
        except Exception:
            annot_xref = 0
        text = str(action.get("text", "") or "").strip()
        if annot_xref <= 0 and not text:
            return False, "请提供 annot_xref 或文本内容", None

        snapshot = self._capture_pdf_textbox_snapshot(page_index, annot_xref, text)

        ok, message = self.app.pdf_service.remove_freetext_annot(
            self.pdf_filepath,
            int(page_index),
            annot_xref=int(annot_xref),
            text=text,
        )
        if not ok:
            return False, str(message or "删除文本框失败"), None

        self._reload_pdf_after_external_write(target_page_index=page_index)
        return True, "文本框已删除", {"snapshot": snapshot or {}}

    def _apply_ai_update_mark_style_action(self, action: dict) -> tuple[bool, str, dict | None]:
        if not self.pdf_filepath:
            return False, "当前未打开文档", None

        color = self._normalize_pdf_annot_color(action.get("color"), fallback=(-1.0, -1.0, -1.0))
        if any(value < 0.0 for value in color):
            return False, "颜色参数无效", None

        try:
            mark_id = int(action.get("mark_id", 0) or 0)
        except Exception:
            mark_id = 0
        try:
            annot_xref = int(action.get("annot_xref", 0) or 0)
        except Exception:
            annot_xref = 0
        try:
            display_page = int(action.get("page", 0) or 0)
        except Exception:
            display_page = 0

        source = str(action.get("source", "") or "").strip().lower()
        if source == "pdf_annotation" or (annot_xref > 0 and display_page > 0 and mark_id <= 0):
            page_index = self._display_page_to_page_index(display_page)
            if page_index is None:
                return False, "目标页码超出范围", None
            ok, payload, message = self.app.pdf_service.update_pdf_mark_style(
                self.pdf_filepath,
                int(page_index),
                int(annot_xref),
                color=color,
                opacity=action.get("opacity"),
            )
            if not ok:
                return False, str(message or "更新 PDF 标记样式失败"), None
            self._reload_pdf_after_external_write(target_page_index=int(page_index))
            return True, str(message or "PDF 标记样式已更新"), payload if isinstance(payload, dict) else {}

        if mark_id <= 0:
            return False, "mark_id 无效", None
        mark_type = str(action.get("mark_type", "") or "").strip().lower()
        snapshot = self._capture_annotation_snapshot_by_id(mark_id)
        ok, payload, message = self.app.pdf_service.update_overlay_mark_style(
            self.pdf_filepath,
            int(mark_id),
            mark_type=mark_type,
            color=color,
        )
        if not ok:
            return False, str(message or "更新标记样式失败"), None
        overlay = getattr(self, "text_selection_overlay", None)
        if overlay is not None:
            try:
                overlay._load_page_annotations()
                overlay.update()
            except Exception:
                pass
        payload = payload if isinstance(payload, dict) else {}
        if snapshot and "before" not in payload:
            payload["before"] = snapshot
        return True, str(message or "标记样式已更新"), payload

    def _apply_ai_update_textbox_style_action(self, action: dict) -> tuple[bool, str, dict | None]:
        if not self.pdf_filepath:
            return False, "当前未打开文档", None

        page_raw = action.get("page", action.get("page_number"))
        try:
            display_page = int(str(page_raw).strip())
        except Exception:
            return False, "无法识别页码", None

        page_index = self._display_page_to_page_index(display_page)
        if page_index is None:
            return False, "目标页码超出范围", None

        try:
            annot_xref = int(action.get("annot_xref", 0) or 0)
        except Exception:
            annot_xref = 0
        text = str(action.get("text", "") or "").strip()
        if annot_xref <= 0 and not text:
            return False, "请提供 annot_xref 或文本内容", None

        snapshot = self._capture_pdf_textbox_snapshot(page_index, annot_xref, text)

        def _float_arg(name: str):
            if name not in action:
                return None
            try:
                raw_value = action.get(name)
                return float(str(raw_value).strip()) if raw_value is not None and str(raw_value).strip() else None
            except Exception:
                return None

        def _color_arg(name: str, fallback):
            if name not in action:
                return None
            return self._normalize_pdf_annot_color(action.get(name), fallback=fallback)

        ok, updated_xref, message = self.app.pdf_service.update_freetext_annot(
            self.pdf_filepath,
            int(page_index),
            annot_xref=int(annot_xref),
            text=text,
            new_text=str(action.get("new_text")) if action.get("new_text") is not None else None,
            x=_float_arg("x"),
            y=_float_arg("y"),
            width=_float_arg("width"),
            height=_float_arg("height"),
            font_size=_float_arg("font_size"),
            text_color=_color_arg("text_color", (0.0, 0.0, 0.0)),
            fill_color=_color_arg("fill_color", (1.0, 1.0, 0.88)),
            border_color=_color_arg("border_color", (0.2, 0.2, 0.2)),
            opacity=_float_arg("opacity"),
            border_width=_float_arg("border_width"),
        )
        if not ok:
            return False, str(message or "更新文本框样式失败"), None

        self._reload_pdf_after_external_write(target_page_index=int(page_index))
        return True, "文本框样式已更新", {
            "snapshot": snapshot or {},
            "page_index": int(page_index),
            "annot_xref": int(annot_xref),
            "updated_xref": int(updated_xref or annot_xref or 0),
            "text": text,
        }

    def _apply_ai_toggle_textbox_hidden_action(self, action: dict) -> tuple[bool, str, dict | None]:
        if not self.pdf_filepath:
            return False, "当前未打开文档", None

        page_raw = action.get("page", action.get("page_number"))
        try:
            display_page = int(str(page_raw).strip())
        except Exception:
            return False, "无法识别页码", None

        page_index = self._display_page_to_page_index(display_page)
        if page_index is None:
            return False, "目标页码超出范围", None

        try:
            annot_xref = int(action.get("annot_xref", 0) or 0)
        except Exception:
            annot_xref = 0
        text = str(action.get("text", "") or "").strip()
        if annot_xref <= 0 and not text:
            return False, "请提供 annot_xref 或文本框内容", None

        hidden_raw = action.get("hidden", True)
        if isinstance(hidden_raw, bool):
            hidden = hidden_raw
        elif isinstance(hidden_raw, (int, float)):
            hidden = bool(hidden_raw)
        else:
            hidden_text = str(hidden_raw).strip().lower()
            hidden = hidden_text not in {"false", "0", "no", "n", "off", "show", "visible", "显示"}
        snapshot = self._capture_pdf_textbox_snapshot(page_index, annot_xref, text)
        ok, message = self.app.pdf_service.set_freetext_hidden(
            self.pdf_filepath,
            int(page_index),
            annot_xref=int(annot_xref),
            text=text,
            hidden=hidden,
        )
        if not ok:
            return False, str(message or "切换文本框隐藏状态失败"), None

        self._reload_pdf_after_external_write(target_page_index=int(page_index))
        return True, str(message or ("文本框已隐藏" if hidden else "文本框已显示")), {
            "snapshot": snapshot or {},
            "page_index": int(page_index),
            "annot_xref": int(annot_xref),
            "text": text,
            "hidden": hidden,
        }

    def _capture_ai_navigation_snapshot(self) -> dict | None:
        if not self.pdf_filepath:
            return None
        try:
            current_page = int(self.pdf_view.pageNavigator().currentPage())
        except Exception:
            current_page = 0
        return {
            "kind": "nav",
            "filepath": str(self.pdf_filepath),
            "page_index": max(0, current_page),
        }

    def _push_ai_undo_step(self, step: dict):
        if not isinstance(step, dict):
            return
        kind = str(step.get("kind", "") or "").strip().lower()
        if not kind:
            return
        payload = dict(step)
        payload.pop("kind", None)
        turn_id = str(payload.get("llm_turn_id", "") or getattr(self, "_current_ai_action_turn_id", "") or "").strip()
        if turn_id:
            payload["llm_turn_id"] = turn_id
        self._action_journal.commit(kind, payload)

    def _undo_last_ai_action(self, llm_turn_id: str | None = None) -> tuple[bool, str]:
        clean_turn_id = str(llm_turn_id or "").strip()
        while True:
            if clean_turn_id:
                entry = self._action_journal.pop_last_committed_matching(
                    lambda item: str((item.payload or {}).get("llm_turn_id", "") or "").strip() == clean_turn_id
                )
            else:
                entry = self._action_journal.pop_last_committed()
            if entry is None:
                return False, "没有可撤回的 AI 操作"
            step = {"kind": entry.kind}
            if isinstance(entry.payload, dict):
                step.update(entry.payload)
            kind = str(step.get("kind", "") or "").strip().lower()

            if kind == "nav":
                target_path = str(step.get("filepath", "") or "").strip()
                if not target_path:
                    continue
                try:
                    target_page = int(step.get("page_index", 0) or 0)
                except Exception:
                    target_page = 0
                target_page = max(0, target_page)

                if target_path != str(self.pdf_filepath or ""):
                    if not os.path.exists(target_path):
                        return False, f"无法撤回：原书籍不存在\n{target_path}"
                    self.app.show_viewer(target_path, target_page)
                    return True, "已撤回上一步 AI 跳转"

                self.go_to_page(target_page, restore_scroll=True)
                return True, "已撤回上一步 AI 跳转"

            if kind == "bookmark_add":
                target_path = str(step.get("filepath", "") or "").strip()
                try:
                    target_page = int(step.get("page_index", 0) or 0)
                except Exception:
                    target_page = 0
                if not target_path:
                    continue
                self.app.repository.remove_bookmark(target_path, target_page)
                if (
                    target_path == str(self.pdf_filepath or "")
                    and hasattr(self, "sidebar_widget")
                    and self.sidebar_widget is not None
                ):
                    self.sidebar_widget.load_bookmarks()
                return True, "已撤回上一步 AI 书签"

            if kind == "annotation_add":
                target_path = str(step.get("filepath", "") or "").strip()
                try:
                    ann_id = int(step.get("ann_id", 0) or 0)
                except Exception:
                    ann_id = 0
                if ann_id <= 0:
                    continue

                try:
                    if hasattr(self, "text_selection_overlay"):
                        self.text_selection_overlay.annotation_db.delete_annotation(ann_id)
                        if target_path == str(self.pdf_filepath or ""):
                            self.text_selection_overlay._load_page_annotations()
                            self.text_selection_overlay.update()
                    return True, "已撤回上一步 AI 标注"
                except Exception as exc:
                    return False, f"撤回标注失败: {exc}"

            if kind == "annotation_delete":
                snapshot = step.get("snapshot")
                if not isinstance(snapshot, dict):
                    continue
                target_path = str(snapshot.get("filepath", "") or "").strip()
                try:
                    page_index = int(snapshot.get("page_index", 0) or 0)
                except Exception:
                    page_index = 0
                ann_type = str(snapshot.get("ann_type", "") or "").strip().lower()
                if ann_type not in {"highlight", "underline", "note"}:
                    ann_type = "highlight"
                color_raw = snapshot.get("color", [1.0, 1.0, 0.0])
                rects_raw = snapshot.get("rects", [])
                text = str(snapshot.get("text", "") or "")
                note = str(snapshot.get("note", "") or "")
                if not target_path:
                    continue

                try:
                    rects = []
                    if isinstance(rects_raw, list):
                        for item in rects_raw:
                            if isinstance(item, (list, tuple)) and len(item) >= 4:
                                rects.append(fitz.Rect(float(item[0]), float(item[1]), float(item[2]), float(item[3])))
                    color = [1.0, 1.0, 0.0]
                    if isinstance(color_raw, (list, tuple)) and len(color_raw) >= 3:
                        color = [float(color_raw[0]), float(color_raw[1]), float(color_raw[2])]
                    if not rects:
                        continue
                    if hasattr(self, "text_selection_overlay"):
                        self.text_selection_overlay.annotation_db.add_annotation(
                            target_path,
                            page_index,
                            ann_type,
                            color,
                            rects,
                            text=text,
                            note=note,
                        )
                        if target_path == str(self.pdf_filepath or ""):
                            self.text_selection_overlay._load_page_annotations()
                            self.text_selection_overlay.update()
                    return True, "已撤回上一步 AI 删除标记"
                except Exception as exc:
                    return False, f"撤回删除标记失败: {exc}"

            if kind == "annotation_note_update":
                snapshot = step.get("snapshot")
                if not isinstance(snapshot, dict):
                    continue
                target_path = str(snapshot.get("filepath", self.pdf_filepath or "") or "")
                try:
                    mark_id = int(snapshot.get("id", 0) or 0)
                except Exception:
                    mark_id = 0
                if mark_id <= 0:
                    continue
                overlay = getattr(self, "text_selection_overlay", None)
                annotation_db = getattr(overlay, "annotation_db", None)
                if annotation_db is None:
                    continue
                if not annotation_db.update_annotation_note(mark_id, str(snapshot.get("note", "") or "")):
                    continue
                if target_path == str(self.pdf_filepath or "") and overlay is not None:
                    try:
                        overlay._load_page_annotations()
                        overlay.update()
                    except Exception:
                        pass
                return True, "已撤回上一步 AI 文本注释更新"

            if kind == "annotation_style_update":
                snapshot = step.get("before")
                if not isinstance(snapshot, dict):
                    continue
                source = str(step.get("source", "") or "").strip().lower()
                target_path = str(snapshot.get("filepath", self.pdf_filepath or "") or "")
                if not target_path:
                    continue
                color = snapshot.get("color", [1.0, 1.0, 0.0])
                if source == "pdf_annotation":
                    try:
                        page_index = int(snapshot.get("page_index", 0) or 0)
                        annot_xref = int(snapshot.get("annot_xref", 0) or 0)
                    except Exception:
                        continue
                    ok, _payload, message = self.app.pdf_service.update_pdf_mark_style(
                        target_path,
                        page_index,
                        annot_xref,
                        color=color,
                        opacity=snapshot.get("opacity"),
                    )
                    if not ok:
                        return False, str(message or "撤回 PDF 标记样式失败")
                    if target_path == str(self.pdf_filepath or ""):
                        self._reload_pdf_after_external_write(target_page_index=page_index)
                    return True, "已撤回上一步 AI 标记样式更新"

                try:
                    mark_id = int(snapshot.get("id", 0) or 0)
                except Exception:
                    mark_id = 0
                if mark_id <= 0:
                    continue
                ok, _payload, message = self.app.pdf_service.update_overlay_mark_style(
                    target_path,
                    mark_id,
                    mark_type=str(snapshot.get("mark_type", "") or ""),
                    color=color,
                )
                if not ok:
                    return False, str(message or "撤回标记样式失败")
                if target_path == str(self.pdf_filepath or "") and hasattr(self, "text_selection_overlay"):
                    try:
                        self.text_selection_overlay._load_page_annotations()
                        self.text_selection_overlay.update()
                    except Exception:
                        pass
                return True, "已撤回上一步 AI 标记样式更新"

            if kind == "pdf_textbox_hidden_toggle":
                snapshot = step.get("snapshot")
                if isinstance(snapshot, dict) and snapshot:
                    target_path = str(snapshot.get("filepath", "") or "").strip()
                    target_page = int(snapshot.get("page_index", step.get("page_index", 0)) or 0)
                    annot_xref = int(snapshot.get("annot_xref", step.get("annot_xref", 0)) or 0)
                    text = str(snapshot.get("text", step.get("text", "")) or "")
                    restore_hidden = bool(snapshot.get("hidden", False))
                else:
                    target_path = str(self.pdf_filepath or "")
                    target_page = int(step.get("page_index", 0) or 0)
                    annot_xref = int(step.get("annot_xref", 0) or 0)
                    text = str(step.get("text", "") or "")
                    restore_hidden = not bool(step.get("hidden", False))
                if not target_path:
                    continue
                ok, message = self.app.pdf_service.set_freetext_hidden(
                    target_path,
                    target_page,
                    annot_xref=annot_xref,
                    text=text,
                    hidden=restore_hidden,
                )
                if not ok:
                    return False, str(message or "撤回文本框隐藏状态失败")
                if target_path == str(self.pdf_filepath or ""):
                    self._reload_pdf_after_external_write(target_page_index=target_page)
                else:
                    self.app.show_viewer(target_path, target_page)
                return True, "已撤回上一步 AI 文本框隐藏状态"

            if kind == "pdf_textbox_update":
                snapshot = step.get("snapshot")
                if not isinstance(snapshot, dict):
                    continue
                target_path = str(snapshot.get("filepath", "") or "").strip()
                if not target_path:
                    continue
                try:
                    target_page = int(snapshot.get("page_index", 0) or 0)
                    current_xref = int(step.get("updated_xref", snapshot.get("annot_xref", 0)) or 0)
                except Exception:
                    continue
                ok, _xref, message = self.app.pdf_service.update_freetext_annot(
                    target_path,
                    target_page,
                    annot_xref=current_xref,
                    text=str(step.get("text", "") or snapshot.get("text", "") or ""),
                    new_text=str(snapshot.get("text", "") or ""),
                    x=float(snapshot.get("x", 72.0) or 72.0),
                    y=float(snapshot.get("y", 72.0) or 72.0),
                    width=float(snapshot.get("width", 220.0) or 220.0),
                    height=float(snapshot.get("height", 64.0) or 64.0),
                    text_color=tuple(snapshot.get("text_color", [0.0, 0.0, 0.0]) or [0.0, 0.0, 0.0]),
                    fill_color=tuple(snapshot.get("fill_color", [1.0, 1.0, 0.88]) or [1.0, 1.0, 0.88]),
                    border_color=tuple(snapshot.get("border_color", [0.2, 0.2, 0.2]) or [0.2, 0.2, 0.2]),
                    opacity=snapshot.get("opacity"),
                    border_width=snapshot.get("border_width"),
                )
                if not ok:
                    return False, str(message or "撤回文本框更新失败")
                if target_path == str(self.pdf_filepath or ""):
                    self._reload_pdf_after_external_write(target_page_index=target_page)
                else:
                    self.app.show_viewer(target_path, target_page)
                return True, "已撤回上一步 AI 文本框更新"

            if kind == "pdf_textbox_add":
                target_path = str(step.get("filepath", "") or "").strip()
                try:
                    target_page = int(step.get("page_index", 0) or 0)
                except Exception:
                    target_page = 0
                try:
                    annot_xref = int(step.get("annot_xref", 0) or 0)
                except Exception:
                    annot_xref = 0
                text = str(step.get("text", "") or "")

                if not target_path:
                    continue

                ok, message = self.app.pdf_service.remove_freetext_annot(
                    target_path,
                    target_page,
                    annot_xref=annot_xref,
                    text=text,
                )
                if not ok:
                    return False, str(message or "撤回文本框失败")

                if target_path == str(self.pdf_filepath or ""):
                    self._reload_pdf_after_external_write(target_page_index=target_page)
                else:
                    self.app.show_viewer(target_path, target_page)
                return True, "已撤回上一步 AI 文本框"

            if kind == "pdf_textbox_delete":
                snapshot = step.get("snapshot")
                if not isinstance(snapshot, dict):
                    continue
                target_path = str(snapshot.get("filepath", "") or "").strip()
                if not target_path:
                    continue
                try:
                    target_page = int(snapshot.get("page_index", 0) or 0)
                except Exception:
                    target_page = 0
                text = str(snapshot.get("text", "") or "").strip()
                if not text:
                    continue

                ok, restored_xref, message = self.app.pdf_service.insert_textbox(
                    target_path,
                    target_page,
                    text,
                    x=float(snapshot.get("x", 72.0) or 72.0),
                    y=float(snapshot.get("y", 72.0) or 72.0),
                    width=float(snapshot.get("width", 220.0) or 220.0),
                    height=float(snapshot.get("height", 64.0) or 64.0),
                    text_color=tuple(snapshot.get("text_color", [0.0, 0.0, 0.0]) or [0.0, 0.0, 0.0]),
                    fill_color=tuple(snapshot.get("fill_color", [1.0, 1.0, 0.88]) or [1.0, 1.0, 0.88]),
                    border_color=tuple(snapshot.get("border_color", [0.2, 0.2, 0.2]) or [0.2, 0.2, 0.2]),
                )
                if not ok:
                    return False, str(message or "撤回文本框删除失败")
                if bool(snapshot.get("hidden", False)):
                    self.app.pdf_service.set_freetext_hidden(
                        target_path,
                        target_page,
                        annot_xref=int(restored_xref or 0),
                        text=text,
                        hidden=True,
                    )
                if target_path == str(self.pdf_filepath or ""):
                    self._reload_pdf_after_external_write(target_page_index=target_page)
                else:
                    self.app.show_viewer(target_path, target_page)
                return True, "已撤回上一步 AI 删除文本框"

            # ── 批量撤销处理 ──

            if kind == "annotation_batch_add":
                annotations = step.get("annotations")
                if not isinstance(annotations, list):
                    continue
                for ann in annotations:
                    if not isinstance(ann, dict):
                        continue
                    ann_id = int(ann.get("ann_id", 0) or 0)
                    if ann_id <= 0:
                        continue
                    try:
                        if hasattr(self, "text_selection_overlay"):
                            self.text_selection_overlay.annotation_db.delete_annotation(ann_id)
                    except Exception:
                        pass
                if hasattr(self, "text_selection_overlay"):
                    try:
                        self.text_selection_overlay._load_page_annotations()
                        self.text_selection_overlay.update()
                    except Exception:
                        pass
                return True, f"已撤回上一步 AI 批量标注（{len(annotations)} 条）"

            if kind == "bookmark_batch_add":
                bookmarks = step.get("bookmarks")
                if not isinstance(bookmarks, list):
                    continue
                for bm in bookmarks:
                    if not isinstance(bm, dict):
                        continue
                    try:
                        target_page = int(bm.get("page_index", 0) or 0)
                    except Exception:
                        target_page = 0
                    self.app.repository.remove_bookmark(str(bm.get("filepath", "") or ""), target_page)
                if hasattr(self, "sidebar_widget") and self.sidebar_widget is not None:
                    self.sidebar_widget.load_bookmarks()
                return True, f"已撤回上一步 AI 批量书签（{len(bookmarks)} 个）"

            if kind == "annotation_note_batch_update":
                snapshots = step.get("snapshots")
                if not isinstance(snapshots, list):
                    continue
                overlay = getattr(self, "text_selection_overlay", None)
                annotation_db = getattr(overlay, "annotation_db", None)
                if annotation_db is not None:
                    for snap in snapshots:
                        if isinstance(snap, dict):
                            try:
                                annotation_db.update_annotation_note(
                                    int(snap.get("id", 0) or 0),
                                    str(snap.get("note", "") or ""),
                                )
                            except Exception:
                                pass
                if overlay is not None:
                    try:
                        overlay._load_page_annotations()
                        overlay.update()
                    except Exception:
                        pass
                return True, f"已撤回上一步 AI 批量注释更新（{len(snapshots)} 条）"

            if kind == "annotation_style_batch_update":
                items = step.get("items")
                if not isinstance(items, list):
                    continue
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    snapshot = item.get("before")
                    if not isinstance(snapshot, dict):
                        continue
                    source = str(item.get("source", "") or "").strip().lower()
                    self._undo_single_style_update(snapshot, source)
                return True, f"已撤回上一步 AI 批量样式更新（{len(items)} 处）"

            if kind == "pdf_textbox_hidden_batch_toggle":
                items = step.get("items")
                if not isinstance(items, list):
                    continue
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    snapshot = item.get("snapshot")
                    target_path = str((snapshot or {}).get("filepath", self.pdf_filepath or "") or "")
                    target_page = int(item.get("page_index", 0) or 0)
                    annot_xref = int(item.get("annot_xref", 0) or 0)
                    text = str(item.get("text", "") or "")
                    restore_hidden = bool(item.get("hidden", False))
                    if not target_path:
                        continue
                    self.app.pdf_service.set_freetext_hidden(
                        target_path, target_page,
                        annot_xref=annot_xref, text=text, hidden=restore_hidden,
                    )
                if self.pdf_filepath:
                    self._reload_pdf_after_external_write()
                return True, f"已撤回上一步 AI 批量文本框切换（{len(items)} 个）"

            if kind == "pdf_textbox_batch_update":
                snapshots = step.get("snapshots")
                if not isinstance(snapshots, list):
                    continue
                for snap in snapshots:
                    if not isinstance(snap, dict):
                        continue
                    self._undo_single_textbox_update(snap)
                return True, f"已撤回上一步 AI 批量文本框更新（{len(snapshots)} 个）"

            if kind == "annotation_batch_delete":
                snapshots = step.get("snapshots")
                if not isinstance(snapshots, list):
                    continue
                for snap in snapshots:
                    if not isinstance(snap, dict):
                        continue
                    self._undo_single_mark_restore(snap)
                return True, f"已撤回上一步 AI 批量删除标记（{len(snapshots)} 个）"

            if kind == "pdf_textbox_batch_delete":
                snapshots = step.get("snapshots")
                if not isinstance(snapshots, list):
                    continue
                for snap in snapshots:
                    if not isinstance(snap, dict):
                        continue
                    self._undo_single_textbox_restore(snap)
                return True, f"已撤回上一步 AI 批量删除文本框（{len(snapshots)} 个）"

        return False, "没有可撤回的 AI 操作"

    def _undo_single_style_update(self, snapshot: dict, source: str):
        """撤回单个样式更新。"""
        target_path = str(snapshot.get("filepath", self.pdf_filepath or "") or "")
        if not target_path:
            return
        color = snapshot.get("color", [1.0, 1.0, 0.0])
        if source == "pdf_annotation":
            try:
                page_index = int(snapshot.get("page_index", 0) or 0)
                annot_xref = int(snapshot.get("annot_xref", 0) or 0)
            except Exception:
                return
            self.app.pdf_service.update_pdf_mark_style(
                target_path, page_index, annot_xref,
                color=color, opacity=snapshot.get("opacity"),
            )
        else:
            try:
                mark_id = int(snapshot.get("id", 0) or 0)
            except Exception:
                mark_id = 0
            if mark_id <= 0:
                return
            self.app.pdf_service.update_overlay_mark_style(
                target_path, mark_id,
                mark_type=str(snapshot.get("mark_type", "") or ""),
                color=color,
            )

    def _undo_single_textbox_update(self, snapshot: dict):
        """撤回单个文本框更新。"""
        target_path = str(snapshot.get("filepath", "") or "").strip()
        if not target_path:
            return
        try:
            target_page = int(snapshot.get("page_index", 0) or 0)
            current_xref = int(snapshot.get("annot_xref", 0) or 0)
        except Exception:
            return
        self.app.pdf_service.update_freetext_annot(
            target_path, target_page,
            annot_xref=current_xref,
            text=str(snapshot.get("text", "") or ""),
            new_text=str(snapshot.get("text", "") or ""),
            x=float(snapshot.get("x", 72.0) or 72.0),
            y=float(snapshot.get("y", 72.0) or 72.0),
            width=float(snapshot.get("width", 220.0) or 220.0),
            height=float(snapshot.get("height", 64.0) or 64.0),
            text_color=tuple(snapshot.get("text_color", [0.0, 0.0, 0.0]) or [0.0, 0.0, 0.0]),
            fill_color=tuple(snapshot.get("fill_color", [1.0, 1.0, 0.88]) or [1.0, 1.0, 0.88]),
            border_color=tuple(snapshot.get("border_color", [0.2, 0.2, 0.2]) or [0.2, 0.2, 0.2]),
            opacity=snapshot.get("opacity"),
            border_width=snapshot.get("border_width"),
        )

    def _undo_single_mark_restore(self, snapshot: dict):
        """撤回单个标记删除。"""
        target_path = str(snapshot.get("filepath", "") or "").strip()
        try:
            page_index = int(snapshot.get("page_index", 0) or 0)
        except Exception:
            page_index = 0
        ann_type = str(snapshot.get("ann_type", "") or "").strip().lower()
        if ann_type not in {"highlight", "underline", "note"}:
            ann_type = "highlight"
        color_raw = snapshot.get("color", [1.0, 1.0, 0.0])
        rects_raw = snapshot.get("rects", [])
        text = str(snapshot.get("text", "") or "")
        note = str(snapshot.get("note", "") or "")
        if not target_path:
            return
        rects = []
        if isinstance(rects_raw, list):
            for item in rects_raw:
                if isinstance(item, (list, tuple)) and len(item) >= 4:
                    rects.append(fitz.Rect(float(item[0]), float(item[1]), float(item[2]), float(item[3])))
        color = [1.0, 1.0, 0.0]
        if isinstance(color_raw, (list, tuple)) and len(color_raw) >= 3:
            color = [float(color_raw[0]), float(color_raw[1]), float(color_raw[2])]
        if not rects:
            return
        if hasattr(self, "text_selection_overlay"):
            self.text_selection_overlay.annotation_db.add_annotation(
                target_path, page_index, ann_type, color, rects, text=text, note=note,
            )

    def _undo_single_textbox_restore(self, snapshot: dict):
        """撤回单个文本框删除。"""
        target_path = str(snapshot.get("filepath", "") or "").strip()
        if not target_path:
            return
        try:
            target_page = int(snapshot.get("page_index", 0) or 0)
        except Exception:
            target_page = 0
        text = str(snapshot.get("text", "") or "").strip()
        if not text:
            return
        ok, restored_xref, _message = self.app.pdf_service.insert_textbox(
            target_path, target_page, text,
            x=float(snapshot.get("x", 72.0) or 72.0),
            y=float(snapshot.get("y", 72.0) or 72.0),
            width=float(snapshot.get("width", 220.0) or 220.0),
            height=float(snapshot.get("height", 64.0) or 64.0),
            text_color=tuple(snapshot.get("text_color", [0.0, 0.0, 0.0]) or [0.0, 0.0, 0.0]),
            fill_color=tuple(snapshot.get("fill_color", [1.0, 1.0, 0.88]) or [1.0, 1.0, 0.88]),
            border_color=tuple(snapshot.get("border_color", [0.2, 0.2, 0.2]) or [0.2, 0.2, 0.2]),
        )
        if ok and bool(snapshot.get("hidden", False)):
            self.app.pdf_service.set_freetext_hidden(
                target_path, target_page,
                annot_xref=int(restored_xref or 0), text=text, hidden=True,
            )

    def _undo_ai_actions_for_turn(self, llm_turn_id: str) -> tuple[bool, str]:
        clean_turn_id = str(llm_turn_id or "").strip()
        if not clean_turn_id:
            return True, "该回答没有可关联的 AI 操作"

        undone = 0
        while True:
            ok, message = self._undo_last_ai_action(llm_turn_id=clean_turn_id)
            if ok:
                undone += 1
                continue
            if undone > 0:
                if "没有可撤回" in str(message or ""):
                    return True, f"已撤回该回答的 {undone} 个 AI 操作"
                return False, f"已撤回该回答的 {undone} 个 AI 操作，但后续撤回失败：{message}"
            if "没有可撤回" in str(message or ""):
                return True, "该回答没有已执行的 AI 操作"
            return False, str(message or "撤回该回答的 AI 操作失败")

    def quick_switch_page(self):
        # 主动快切已设置两点时，普通快切键优先在两点之间切换。
        if self.active_anchor_cycle_state == 2:
            if self.active_anchor_start is None or self.active_anchor_end is None:
                self.clear_active_quick_switch_anchors(show_invalid=True)
                return
            current_page = self.pdf_view.pageNavigator().currentPage()
            target = (
                self.active_anchor_end
                if current_page == self.active_anchor_start.page_index
                else self.active_anchor_start
            )
            self._jump_to_active_anchor(target)
            return

        # 仅设置起点时，普通快切完全禁用。
        if self.active_anchor_cycle_state == 1:
            self._show_active_anchor_status("仅设置起点，普通快切已禁用")
            return

        if not self.is_quick_switch_active:
            return
        current_page = self.pdf_view.pageNavigator().currentPage()
        self._store_scroll_state(current_page)
        self._is_internal_switch = True
        if current_page == self.quick_switch_origin:
            self.go_to_page(self.quick_switch_destination, restore_scroll=True)
        elif current_page == self.quick_switch_destination:
            self.go_to_page(self.quick_switch_origin, restore_scroll=True)
        else:
            self.quick_switch_origin = current_page
            self.go_to_page(self.quick_switch_destination, restore_scroll=True)
        self._is_internal_switch = False

    def _snapshot_active_anchor(self) -> ActiveQuickSwitchAnchor:
        page = int(self.pdf_view.pageNavigator().currentPage())
        h_scroll = int(self.pdf_view.horizontalScrollBar().value())
        v_scroll = int(self.pdf_view.verticalScrollBar().value())
        return ActiveQuickSwitchAnchor(page_index=page, h_scroll=h_scroll, v_scroll=v_scroll)

    def _jump_to_active_anchor(self, anchor: ActiveQuickSwitchAnchor):
        self._is_internal_switch = True
        self.go_to_page(anchor.page_index)

        def apply_anchor_scroll():
            try:
                self.pdf_view.horizontalScrollBar().setValue(int(anchor.h_scroll))
                self.pdf_view.verticalScrollBar().setValue(int(anchor.v_scroll))
            except Exception:
                pass

        QTimer.singleShot(0, apply_anchor_scroll)
        self._is_internal_switch = False

    def _ensure_active_anchor_status_label(self):
        self._ensure_focus_line_hint_widget()
        self._active_anchor_status_label = getattr(self, "_focus_line_hint_label", None)

    def _position_active_anchor_status_label(self):
        self._position_focus_line_hint_widget()

    def _show_active_anchor_status(self, text: str):
        self._ensure_active_anchor_status_label()
        self._show_reading_area_hint(text, 1500)
        self._active_anchor_status_label = getattr(self, "_focus_line_hint_label", None)

    def _hide_active_anchor_status(self):
        self._hide_focus_line_hint()

    def clear_active_quick_switch_anchors(self, show_invalid: bool = False):
        had_anchor = bool(
            self.active_anchor_cycle_state > 0
            or self.active_anchor_start is not None
            or self.active_anchor_end is not None
        )
        self.active_anchor_start = None
        self.active_anchor_end = None
        self.active_anchor_cycle_state = 0
        self.active_anchor_toggle_target = 0
        if show_invalid and had_anchor and not self._active_anchor_invalid_notified:
            self._active_anchor_invalid_notified = True
            self._show_active_anchor_status("主动快切已失效")
        if not show_invalid:
            self._active_anchor_invalid_notified = False

    def mark_active_quick_switch_anchor(self):
        if not self.is_document_loaded:
            return

        if self.active_anchor_cycle_state == 0:
            self.active_anchor_start = self._snapshot_active_anchor()
            self.active_anchor_end = None
            self.active_anchor_cycle_state = 1
            self.active_anchor_toggle_target = 1
            self._active_anchor_invalid_notified = False
            self._show_active_anchor_status("主动快切起始点设置")
            return

        if self.active_anchor_cycle_state == 1:
            self.active_anchor_end = self._snapshot_active_anchor()
            self.active_anchor_cycle_state = 2
            self.active_anchor_toggle_target = 0
            self._show_active_anchor_status("主动快切终点设置")
            return

        if self.active_anchor_cycle_state == 2:
            self.clear_active_quick_switch_anchors(show_invalid=False)
            self._show_active_anchor_status("主动快切锚点已清空")

    def close_document(self):
        self._set_textbox_insert_mode(False)

        # 隐藏进度条，但如果后台还在跑，manager 会保持任务
        if hasattr(self, 'ocr_progress_widget'):
            self.ocr_progress_widget.setVisible(False)

        if not self.is_document_loaded: return
        if getattr(self, "document_format", "pdf") == "epub":
            closed_filepath = self.pdf_filepath
            self._save_epub_progress()
            if hasattr(self, 'sidebar_widget'):
                self.sidebar_widget.clear()
            self.is_document_loaded = False
            self.document_format = "pdf"
            if hasattr(self, "epub_reader"):
                self.epub_reader.hide()
            self.pdf_view.show()
            if hasattr(self, "splitter"):
                sidebar_width = 0 if getattr(self, "_sidebar_collapsed", False) else max(getattr(self, "_sidebar_last_width", 250), 200)
                self.splitter.setSizes([sidebar_width, 950, 0])
            if hasattr(self, "text_selection_overlay"):
                self.text_selection_overlay.show()
            self._set_pdf_only_features_enabled(True)
            self.app.show_bookshelf(changed_filepath=closed_filepath)
            return
        current_page = self.pdf_view.pageNavigator().currentPage()

        # Update via Repository
        effective_path = self._ocr_replacement_for_current or self.pdf_filepath
        current_zoom = self.pdf_view.zoomFactor()
        self.app.repository.upsert_book(effective_path, last_page=current_page, zoom_factor=current_zoom)
        self._ocr_replacement_for_current = None
        
        # 兼容性修复：检查 sidebar_widget 是否存在
        if hasattr(self, 'sidebar_widget'):
            self.sidebar_widget.clear()
        
        # 关闭文字选择覆盖层的文档
        # 兼容性修复: 检查 text_selection_overlay 是否存在
        if hasattr(self, 'text_selection_overlay'):
                        self.text_selection_overlay.close_document()
                        self.text_selection_overlay.clear_search_highlights()

        self.pdf_document.close();
        self.is_document_loaded = False;

        # 清理共享 fitz.Document（text_selection_overlay 不再持有引用后，由 viewer 负责关闭）
        if self._shared_fitz_doc:
            self._shared_fitz_doc.close()
            self._shared_fitz_doc = None

        # 重置快切状态与图标
        self.is_quick_switch_active = False
        self.quick_switch_origin = -1
        self.quick_switch_destination = -1
        self.clear_active_quick_switch_anchors(show_invalid=False)
        if hasattr(self, "action_quick_switch"):
            self._update_quick_switch_action_style()

        self.app.show_bookshelf(changed_filepath=effective_path)

    def setup_layout(self):
        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.setObjectName("ViewerMainSplitter")
        # 视觉隐藏分隔条，但保留 5px 热区以保证拖拽易用性。
        self.splitter.setHandleWidth(5)
        self._apply_splitter_chrome_theme()
        self.setCentralWidget(self.splitter)

        # 使用新的 Sidebar 组件
        self.sidebar_widget = ViewerSidebar(self, self.app.repository)
        # 保持 self.sidebar 名称以兼容旧的隐藏/显示逻辑
        self.sidebar = self.sidebar_widget 
        
        self.sidebar.jump_requested.connect(self.on_sidebar_jump_requested)
        self.sidebar.anchor_jump_requested.connect(self.on_sidebar_anchor_jump_requested)
        self.sidebar.search_requested.connect(self.on_sidebar_search_requested)
        # [Mod] 连接侧边栏设置按钮信号
        self.sidebar.settings_requested.connect(self.open_settings)
        self.sidebar.toggle_requested.connect(self.toggle_sidebar)
        
        self.splitter.addWidget(self.sidebar)
        self.pdf_view.setDocument(self.pdf_document)
        self.setMouseTracking(True)
        self.pdf_view.setMouseTracking(True)
        self.pdf_view.viewport().setMouseTracking(True)
        self.splitter.addWidget(self.pdf_view)
        self.splitter.setSizes([250, 950])

        # PDF 夜间模式蒙版：viewport 子控件方案
        self._pdf_night_overlay = QWidget(self.pdf_view.viewport())
        self._pdf_night_overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._pdf_night_overlay.setStyleSheet("background-color: rgba(128, 128, 128, 115);")
        self._pdf_night_overlay.hide()
        self.pdf_view.viewport().installEventFilter(self)

        self._sidebar_collapsed = False
        self._sidebar_last_width = 250
        self._update_sidebar_toggle_action_state()

        # 初始化文字选择覆盖层
        self.text_selection_overlay = TextSelectionOverlay(self.pdf_view, self)
        if hasattr(self.text_selection_overlay, "set_explain_handler"):
            self.text_selection_overlay.set_explain_handler(self._handle_explain_request)
        if hasattr(self.text_selection_overlay, "set_pdf_textbox_handlers"):
            self.text_selection_overlay.set_pdf_textbox_handlers(
                edit_handler=self._edit_existing_pdf_textbox,
                delete_handler=self._delete_existing_pdf_textbox,
                update_handler=self._update_existing_pdf_textbox,
                toggle_hidden_handler=self._toggle_existing_pdf_textbox_hidden,
            )

    def focus_search(self):
        if hasattr(self, "sidebar_widget"):
            if getattr(self, "_sidebar_collapsed", False):
                self.toggle_sidebar()
            self.sidebar_widget.focus_search()

    def on_sidebar_search_requested(self, query: str):
        if not hasattr(self, "sidebar_widget"):
            return

        if not query:
            if hasattr(self, "text_selection_overlay"):
                self.text_selection_overlay.clear_search_highlights()
            if hasattr(self, "sidebar_widget"):
                self.sidebar_widget.clear_search_results()
            return

        if not self.is_document_loaded or not self.pdf_filepath:
            self.sidebar_widget.show_search_message("请先打开文档")
            return

        adapter = self._reader_adapter_for_current_format()
        search_fn = getattr(adapter, "search_result", None)
        if not callable(search_fn):
            self.sidebar_widget.show_search_message("当前阅读器不支持检索")
            return
        try:
            result_pack = search_fn(query)
        except Exception as exc:
            label = "EPUB" if getattr(self, "document_format", "pdf") == "epub" else "PDF"
            self.sidebar_widget.show_search_message(f"{label} 检索失败: {exc}")
            return

        if str(getattr(result_pack, "message", "") or ""):
            self.sidebar_widget.show_search_message(str(getattr(result_pack, "message", "")))
            if hasattr(self, "text_selection_overlay"):
                self.text_selection_overlay.clear_search_highlights()
            return

        results = list(getattr(result_pack, "raw_items", []) or [])
        highlights = getattr(result_pack, "highlights", {}) or {}
        total_matches = int(getattr(result_pack, "total_matches", len(results)) or 0)

        if getattr(self, "document_format", "pdf") != "epub" and hasattr(self, "text_selection_overlay"):
            try:
                settings = self.app.repository.get_style_settings()
                color = QColor(settings.primary_color)
                color.setAlpha(80)
            except Exception:
                color = QColor(79, 134, 247, 80)
            self.text_selection_overlay.set_search_highlights(highlights, color)

        self.sidebar_widget.set_search_results(query, results, total_matches=total_matches)

    def focus_source_excerpt(self, text: str, page_index: int | None = None) -> bool:
        clean_text = str(text or "").strip()
        if not clean_text or not self.is_document_loaded:
            return False
        try:
            expected_page = None if page_index is None else max(0, int(page_index))
        except Exception:
            expected_page = None
        candidates = self._build_ai_mark_search_candidates(clean_text)
        if not candidates:
            candidates = [clean_text[:120]]
        adapter = self._reader_adapter_for_current_format()
        search_fn = getattr(adapter, "search_result", None)
        if not callable(search_fn):
            return False

        for candidate in candidates:
            try:
                result_pack = search_fn(candidate)
            except Exception:
                continue
            if str(getattr(result_pack, "message", "") or ""):
                continue
            raw_items = [dict(item) for item in list(getattr(result_pack, "raw_items", []) or []) if isinstance(item, dict)]
            highlights = getattr(result_pack, "highlights", {}) or {}
            if expected_page is not None:
                page_items = []
                for item in raw_items:
                    try:
                        item_page = max(0, int(item.get("page_index", 0) or 0))
                    except Exception:
                        item_page = 0
                    if item_page == expected_page:
                        page_items.append(item)
                if page_items:
                    raw_items = page_items + [item for item in raw_items if item not in page_items]
                    if isinstance(highlights, dict) and expected_page in highlights:
                        highlights = {expected_page: highlights.get(expected_page)}
                elif isinstance(highlights, dict) and expected_page in highlights:
                    highlights = {expected_page: highlights.get(expected_page)}
                elif raw_items:
                    continue
            if not raw_items and not highlights:
                continue
            if expected_page is not None and getattr(self, "document_format", "pdf") != "epub":
                try:
                    self.go_to_page(expected_page, restore_scroll=True)
                except Exception:
                    pass
            if getattr(self, "document_format", "pdf") != "epub" and hasattr(self, "text_selection_overlay"):
                self.text_selection_overlay.set_search_highlights(highlights, QColor(245, 158, 11, 90))
            if hasattr(self, "sidebar_widget"):
                total_matches = int(getattr(result_pack, "total_matches", len(raw_items)) or len(raw_items))
                self.sidebar_widget.set_search_results(candidate, raw_items, total_matches=total_matches)
            return True
        return False

    def eventFilter(self, watched, event):
        # viewport 尺寸变化时同步蒙版大小
        if watched is self.pdf_view.viewport() and event.type() == QEvent.Type.Resize:
            overlay = getattr(self, "_pdf_night_overlay", None)
            if overlay is not None and overlay.isVisible():
                overlay.resize(watched.size())
                overlay.raise_()

        editor_widget = getattr(self, "_textbox_editor_widget", None)
        if editor_widget is not None and event.type() == QEvent.Type.MouseButtonPress:
            editor_hosts = (
                self.pdf_view.viewport(),
                getattr(self, "text_selection_overlay", None),
            )
            if watched in editor_hosts:
                if self._confirm_textbox_editor_from_outside_click(event):
                    return True
                try:
                    global_pos = event.globalPosition().toPoint()
                except Exception:
                    global_pos = QCursor.pos()
                if (
                    event.button() == Qt.MouseButton.RightButton
                    and not self._textbox_editor_contains_global_pos(global_pos)
                    and getattr(self, "_textbox_editor_mode", "") != "edit"
                ):
                    self._set_textbox_insert_mode(False)
                    return True

        if watched == getattr(self, "_textbox_editor_widget", None):
            if event.type() == QEvent.Type.KeyPress:
                key = event.key()
                has_ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and has_ctrl:
                    self._confirm_textbox_editor()
                    return True
                if key == Qt.Key.Key_Escape:
                    if getattr(self, "_textbox_editor_mode", "") == "edit":
                        self._dispose_textbox_editor()
                        self._hide_focus_line_hint()
                    else:
                        self._set_textbox_insert_mode(False)
                    return True

        if watched == self.pdf_view.viewport() and getattr(self, "_is_textbox_insert_mode", False):
            if event.type() == QEvent.Type.MouseMove:
                try:
                    if watched is not None:
                        watched.setCursor(Qt.CursorShape.CrossCursor)
                except Exception:
                    pass
                if getattr(self, "_textbox_draw_origin", None) is not None:
                    self._update_textbox_draw(QPointF(event.position()))
                return True

            if event.type() == QEvent.Type.MouseButtonPress:
                button = event.button()
                if self._textbox_editor_widget is not None:
                    if button == Qt.MouseButton.RightButton:
                        self._set_textbox_insert_mode(False)
                    return True
                if button == Qt.MouseButton.LeftButton:
                    self._begin_textbox_draw(QPointF(event.position()))
                    return True
                if button == Qt.MouseButton.RightButton:
                    self._set_textbox_insert_mode(False)
                    return True

            if event.type() == QEvent.Type.MouseButtonRelease:
                if event.button() == Qt.MouseButton.LeftButton and getattr(self, "_textbox_draw_origin", None) is not None:
                    self._finish_textbox_draw(QPointF(event.position()))
                    return True

            if event.type() == QEvent.Type.Leave:
                if getattr(self, "_textbox_draw_origin", None) is not None:
                    return True

            if event.type() == QEvent.Type.ContextMenu:
                self._set_textbox_insert_mode(False)
                return True

        if watched == self.pdf_view.viewport() and event.type() in (
            QEvent.Type.MouseMove,
            QEvent.Type.Wheel,
            QEvent.Type.MouseButtonPress,
        ):
            self._notify_user_activity()

        # [Mod] 右键菜单 (当无文字选中时)
        if watched == self.pdf_view.viewport() and event.type() == QEvent.Type.ContextMenu:
            # 简单判断: 假定如果用户触发了 ContextMenu，且不是在 TextSelectionOverlay 上(被它拦截了)，
            # 那么就是点击了图片/空白区域。
            menu = QMenu(self)
            
            # 复用已定义的 Actions
            menu.addAction(self.action_add_bookmark)
            menu.addAction(self.action_insert_textbox)
            menu.addAction(self.action_export_page)
            
            menu.addSeparator()

            # 使用同一 Action，动态刷新文本并隐藏图标/快捷键
            self._update_immersive_action_text()
            menu.addAction(self.action_immersive)
            
            menu.exec(QCursor.pos())
            return True

        if watched == self.pdf_view.viewport() and event.type() == QEvent.Type.Wheel:
            if event.modifiers() == Qt.KeyboardModifier.ControlModifier:
                angle = event.angleDelta().y();
                factor = 1.1 if angle > 0 else 1 / 1.1;
                self.change_zoom(factor);
                return True
                
            if self.pdf_view.pageMode() == QPdfView.PageMode.SinglePage:
                try:
                    settings = self.app.repository.get_style_settings()
                    flip_h = getattr(settings, 'view_discrete_auto_flip_h', True)
                    flip_v = getattr(settings, 'view_discrete_auto_flip_v', True)
                except:
                    flip_h, flip_v = True, True

                delta_y = event.angleDelta().y()
                delta_x = event.angleDelta().x()

                # 垂直滚动翻页检测
                if flip_v and delta_y != 0:
                    v_bar = self.pdf_view.verticalScrollBar()
                    # 如果内容比视图高 (有滚动条)
                    if v_bar.maximum() > v_bar.minimum():
                        # 向上滚且已到顶 -> 上一页
                        if delta_y > 0 and v_bar.value() == v_bar.minimum():
                            self.go_to_previous_page(focus_on_bottom=True)
                            return True
                        # 向下滚且已到底 -> 下一页
                        elif delta_y < 0 and v_bar.value() == v_bar.maximum():
                            self.go_to_next_page()
                            return True
                    else:
                        # 页面完全显示，直接响应翻页
                        if delta_y > 0:
                            self.go_to_previous_page(focus_on_bottom=True)
                        else:
                            self.go_to_next_page()
                        return True

                # 水平滚动翻页检测
                if flip_h and delta_x != 0:
                    h_bar = self.pdf_view.horizontalScrollBar()
                    if h_bar.maximum() > h_bar.minimum():
                        if delta_x > 0 and h_bar.value() == h_bar.minimum():
                             self.go_to_previous_page(focus_on_bottom=True)
                             return True
                        elif delta_x < 0 and h_bar.value() == h_bar.maximum():
                             self.go_to_next_page()
                             return True

        if watched is None:
            return False
        return super().eventFilter(watched, event)

    def _handle_explain_request(self, selected_text: str, context_payload: dict):
        service = getattr(self.app, "llm_service", None)
        if not service:
            QMessageBox.warning(self, "AI 解释", "请先在设置中配置 LLM 服务。")
            return

        if self._try_fast_show_existing_ai_sidebar(selected_text, context_payload):
            return

        if not hasattr(self, "_explain_dialog") or self._explain_dialog is None:
            self._ensure_ai_chat_dock()
            self._show_ai_chat_loading_placeholder()
            # 设置侧边栏宽度，避免 dock 以零宽度出现导致占位符不可见
            dock_width = self._read_ai_chat_sidebar_width(320)
            self._resize_ai_chat_dock_to_sidebar_width(dock_width)
            self._ai_chat_dock.show()
            # 立即处理待处理事件，确保加载占位符和旋转动画渲染出来
            QGuiApplication.processEvents()
            # 延长延迟至 150ms，让旋转动画至少展示 1–2 帧后再开始重初始化
            QTimer.singleShot(
                150,
                lambda selected_text=selected_text, context_payload=dict(context_payload or {}), service=service: (
                    self._finish_deferred_ai_chat_open(selected_text, context_payload, service)
                ),
            )
            self._update_ai_chat_toggle_action_state()
            return

        self._ensure_ai_chat_widget(service)
        self._explain_dialog.set_context(selected_text or "", context_payload or {})
        self._show_ai_chat_for_current_presentation()

    def _show_ai_chat_loading_placeholder(self):
        self._ensure_ai_chat_dock()
        container = getattr(self, "_ai_chat_dock_container", None)
        layout = getattr(self, "_ai_chat_dock_layout", None)
        if container is None or layout is None:
            return
        existing = getattr(self, "_ai_chat_loading_placeholder", None)
        if isinstance(existing, QWidget):
            # 确保占位符仍在布局中（之前 hide 时可能被 removeWidget 移除）
            if layout.indexOf(existing) < 0:
                layout.addWidget(existing)
            existing.show()
            # 重新启动动画计时器（若之前被停止）
            spinner_timer = existing.property("_spinner_timer")
            if isinstance(spinner_timer, QTimer) and not spinner_timer.isActive():
                spinner_timer.start()
            return
        placeholder = QWidget(container)
        placeholder.setObjectName("llmChatLoadingPlaceholder")
        placeholder.setStyleSheet(
            "#llmChatLoadingPlaceholder { background: transparent; }"
        )
        placeholder_layout = QVBoxLayout(placeholder)
        placeholder_layout.setContentsMargins(14, 14, 14, 14)
        placeholder_layout.setSpacing(14)

        # 顶部撑开，垂直居中
        placeholder_layout.addStretch(1)

        # 旋转动画指示器 — 使用 Unicode 半圆字符模拟旋转，指定跨平台字体确保渲染
        spinner_frames = ["◐", "◓", "◑", "◒"]
        spinner_index = [0]  # 用 list 包装，方便在闭包中修改
        spinner_label = QLabel(spinner_frames[0], placeholder)
        spinner_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        spinner_label.setMinimumSize(48, 48)
        spinner_label.setStyleSheet(
            "color: #4f86f7; font-size: 32px; font-weight: 700;"
            ' font-family: "Segoe UI Symbol", "Segoe UI", "Arial Unicode MS", sans-serif;'
        )
        placeholder_layout.addWidget(spinner_label)

        # 提示文字
        text_label = QLabel("正在打开对话区...", placeholder)
        text_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        text_label.setWordWrap(True)
        text_label.setStyleSheet("color: #888; font-size: 13px;")
        placeholder_layout.addWidget(text_label)

        # 底部撑开，与顶部 stretch 配合实现垂直居中
        placeholder_layout.addStretch(1)

        # 动画计时器
        spinner_timer = QTimer(placeholder)
        spinner_timer.setInterval(120)

        def _tick():
            spinner_index[0] = (spinner_index[0] + 1) % len(spinner_frames)
            spinner_label.setText(spinner_frames[spinner_index[0]])

        spinner_timer.timeout.connect(_tick)
        spinner_timer.start()
        placeholder.setProperty("_spinner_timer", spinner_timer)

        layout.addWidget(placeholder)
        self._ai_chat_loading_placeholder = placeholder

    def _hide_ai_chat_loading_placeholder(self):
        placeholder = getattr(self, "_ai_chat_loading_placeholder", None)
        if isinstance(placeholder, QWidget):
            # 停止旋转动画计时器（保留 timer 对象以便后续重启）
            spinner_timer = placeholder.property("_spinner_timer")
            if isinstance(spinner_timer, QTimer):
                spinner_timer.stop()
            placeholder.hide()
        # 不 delete/removeFromLayout，保持占位符可复用

    def _finish_deferred_ai_chat_open(self, selected_text: str, context_payload: dict, service):
        # 先刷新待处理事件，让旋转动画有机会更新一帧
        QGuiApplication.processEvents()
        self._ensure_ai_chat_widget(service)
        # 重控件创建完成后再次刷新，让动画保持转动
        QGuiApplication.processEvents()
        self._explain_dialog.set_context(selected_text or "", context_payload or {})
        # 用 QTimer.singleShot(0) 将最终展示推迟到下一轮事件循环，
        # 让旋转动画在面板替换前还能再跑一帧
        QTimer.singleShot(
            0,
            lambda: self._show_ai_chat_for_current_presentation(),
        )

    def _try_fast_show_existing_ai_sidebar(self, selected_text: str, context_payload: dict) -> bool:
        if str(selected_text or "").strip():
            return False

        dialog = getattr(self, "_explain_dialog", None)
        dock = getattr(self, "_ai_chat_dock", None)
        dock_container = getattr(self, "_ai_chat_dock_container", None)
        if dialog is None or dock is None or dock_container is None:
            return False

        panel = getattr(dialog, "chat_panel", None)
        if panel is None or panel.parentWidget() is not dock_container:
            return False

        payload = context_payload if isinstance(context_payload, dict) else {}
        target_filepath = str(payload.get("filepath", "") or getattr(self, "pdf_filepath", "") or "").strip()
        panel_filepath = str(getattr(panel, "_session_filepath", "") or "").strip()
        if not target_filepath or not panel_filepath:
            return False

        if os.path.normcase(os.path.normpath(target_filepath)) != os.path.normcase(os.path.normpath(panel_filepath)):
            return False

        self._show_ai_chat_for_current_presentation()
        self._update_ai_chat_toggle_action_state()
        return True

    def _ensure_ai_chat_widget(self, service):
        if not hasattr(self, "_explain_dialog") or self._explain_dialog is None:
            from .llm_explain_dialog import LlmExplainDialog

            self._explain_dialog = LlmExplainDialog(
                self,
                service,
                action_handler=self._handle_ai_action,
                knowledge_note_handler=self._handle_save_knowledge_note,
                host_window=self,
            )
        else:
            self._explain_dialog.service = service
            self._explain_dialog._action_handler = self._handle_ai_action
            self._explain_dialog._knowledge_note_handler = self._handle_save_knowledge_note
            self._explain_dialog.set_host_window(self)

    def _ensure_ai_chat_dock(self):
        if hasattr(self, "_ai_chat_dock") and self._ai_chat_dock is not None:
            return
        dock = LlmChatDockWidget("AI 对话", self)
        dock.setObjectName("llmExplainDock")
        dock.setAllowedAreas(Qt.DockWidgetArea.RightDockWidgetArea)
        dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetClosable)
        container = QWidget(dock)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        dock.setWidget(container)
        title_bar = LlmChatDockTitleBar(dock)
        title_bar.workspaceToggleRequested.connect(self._on_ai_chat_title_workspace_toggle_requested)
        title_bar.modeChanged.connect(self._on_ai_chat_title_mode_changed)
        dock.setTitleBarWidget(title_bar)
        dock.widthChanged.connect(self._store_ai_chat_sidebar_width)
        dock.widthChanged.connect(lambda _width: self._schedule_sidebar_button_position_update())
        dock.visibilityChanged.connect(lambda _visible: self._schedule_sidebar_button_position_update())
        dock.visibilityChanged.connect(lambda _visible: self._update_ai_chat_toggle_action_state())
        dock.visibilityChanged.connect(self._on_ai_chat_dock_visibility_changed)
        dock.dockLocationChanged.connect(lambda _area: self._schedule_sidebar_button_position_update())
        dock.topLevelChanged.connect(lambda _floating: self._schedule_sidebar_button_position_update())
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
        dock.hide()
        self._ai_chat_dock = dock
        self._ai_chat_dock_container = container
        self._ai_chat_dock_layout = layout
        self._ai_chat_dock_title_bar = title_bar
        self._apply_ai_chat_dock_theme()
        self._update_ai_chat_toggle_action_state()

    def _ensure_ai_chat_workspace_dock(self):
        if hasattr(self, "_ai_chat_workspace_dock") and self._ai_chat_workspace_dock is not None:
            return
        self._ensure_ai_chat_dock()
        dock = QDockWidget("功能区", self)
        dock.setObjectName("llmWorkspaceDock")
        dock.setAllowedAreas(Qt.DockWidgetArea.RightDockWidgetArea)
        dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        container = QWidget(dock)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        dock.setWidget(container)
        title_bar = LlmWorkspaceDockTitleBar(dock)
        dock.setTitleBarWidget(title_bar)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
        ai_dock = getattr(self, "_ai_chat_dock", None)
        if ai_dock is not None:
            try:
                self.splitDockWidget(dock, ai_dock, Qt.Orientation.Horizontal)
            except Exception:
                pass
        dock.hide()
        self._ai_chat_workspace_dock = dock
        self._ai_chat_workspace_container = container
        self._ai_chat_workspace_layout = layout
        self._ai_chat_workspace_title_bar = title_bar
        self._apply_ai_chat_dock_theme()

    def _apply_ai_chat_dock_theme(self, settings=None):
        dock = getattr(self, "_ai_chat_dock", None)
        container = getattr(self, "_ai_chat_dock_container", None)
        title_bar = getattr(self, "_ai_chat_dock_title_bar", None)
        workspace_dock = getattr(self, "_ai_chat_workspace_dock", None)
        workspace_container = getattr(self, "_ai_chat_workspace_container", None)
        workspace_title_bar = getattr(self, "_ai_chat_workspace_title_bar", None)
        if dock is None:
            return

        style_settings = settings
        if style_settings is None:
            try:
                style_settings = self.app.repository.get_style_settings()
            except Exception:
                style_settings = None

        bg_col = getattr(style_settings, "background_color", "#1e2127") or "#1e2127"
        sec_col = getattr(style_settings, "secondary_color", "#2b2d31") or "#2b2d31"

        dock.setStyleSheet(
            f"QDockWidget#llmExplainDock {{ background: {bg_col}; border-left: 1px solid {sec_col}; border-top: none; border-right: none; border-bottom: none; }}"
            f"QDockWidget#llmExplainDock::title {{ height: {LLM_DOCK_TITLEBAR_HEIGHT}px; }}"
            f"QDockWidget#llmExplainDock > QWidget {{ background: {bg_col}; }}"
        )
        if isinstance(container, QWidget):
            container.setStyleSheet(f"background: {bg_col};")
        if isinstance(workspace_dock, QDockWidget):
            workspace_dock.setStyleSheet(
                f"QDockWidget#llmWorkspaceDock {{ background: {bg_col}; border-left: 1px solid {sec_col}; border-top: none; border-right: none; border-bottom: none; }}"
                f"QDockWidget#llmWorkspaceDock::title {{ height: {LLM_DOCK_TITLEBAR_HEIGHT}px; }}"
                f"QDockWidget#llmWorkspaceDock > QWidget {{ background: {bg_col}; }}"
            )
        if isinstance(workspace_container, QWidget):
            workspace_container.setStyleSheet(f"background: {bg_col};")
        if isinstance(title_bar, LlmChatDockTitleBar):
            title_bar.apply_sidebar_theme(style_settings)
        if isinstance(workspace_title_bar, LlmWorkspaceDockTitleBar):
            workspace_title_bar.apply_sidebar_theme(style_settings)

    def _get_ai_chat_presentation(self) -> str:
        return "sidebar"

    def _store_ai_chat_presentation(self, mode: str):
        clean_mode = "sidebar"
        try:
            settings = self.app.repository.get_style_settings()
            if str(getattr(settings, "ai_chat_presentation", "") or "").strip().lower() == clean_mode:
                return
            settings.ai_chat_presentation = clean_mode
            self.app.repository.save_style_settings(settings)
        except Exception:
            return

    def _store_ai_chat_dialog_geometry(self, geometry: dict):
        if not isinstance(geometry, dict):
            return
        try:
            settings = self.app.repository.get_style_settings()
            settings.ai_chat_dialog_geometry = {
                "x": int(geometry.get("x", 0) or 0),
                "y": int(geometry.get("y", 0) or 0),
                "width": int(geometry.get("width", 0) or 0),
                "height": int(geometry.get("height", 0) or 0),
            }
            self.app.repository.save_style_settings(settings)
        except Exception:
            return

    def _store_ai_chat_sidebar_width(self, width: int):
        if bool(getattr(self, "_ai_chat_width_store_suspended", False)):
            return
        dialog = getattr(self, "_explain_dialog", None)
        panel = getattr(dialog, "chat_panel", None)
        expanded_fn = getattr(panel, "is_workspace_panel_expanded", None)
        try:
            if callable(expanded_fn) and expanded_fn():
                return
        except Exception:
            return
        workspace_dock = getattr(self, "_ai_chat_workspace_dock", None)
        if isinstance(workspace_dock, QDockWidget) and workspace_dock.isVisible():
            return
        try:
            width_value = int(width or 0)
        except Exception:
            return
        if width_value < 200:
            return
        dock = getattr(self, "_ai_chat_dock", None)
        stable_width = 0
        stable_getter = getattr(dock, "stable_width", None)
        if callable(stable_getter):
            try:
                raw_stable_width = stable_getter()
                stable_width = int(str(raw_stable_width).strip()) if raw_stable_width is not None and str(raw_stable_width).strip() else 0
            except Exception:
                stable_width = 0
        raw_tolerance = getattr(dock, "WIDTH_JITTER_TOLERANCE", 8)
        tolerance = int(str(raw_tolerance).strip()) if raw_tolerance is not None and str(raw_tolerance).strip() else 8
        if stable_width >= 200 and abs(width_value - stable_width) <= tolerance:
            return
        stable_setter = getattr(dock, "set_stable_width", None)
        if callable(stable_setter):
            try:
                stable_setter(width_value)
            except Exception:
                pass
        self._queue_ai_chat_sidebar_width_save(width_value)

    def _on_ai_chat_sidebar_width_hint_changed(self, width_hint: int):
        dock = getattr(self, "_ai_chat_dock", None)
        dialog = getattr(self, "_explain_dialog", None)
        panel = getattr(dialog, "chat_panel", None)
        if dock is None or panel is None:
            return

        target_width = self._read_ai_chat_sidebar_width()
        try:
            hint_value = int(width_hint or 0)
        except Exception:
            hint_value = 0
        if hint_value >= 200:
            stable_width = 0
            stable_getter = getattr(dock, "stable_width", None)
            if callable(stable_getter):
                try:
                    raw_stable_width = stable_getter()
                    stable_width = int(str(raw_stable_width).strip()) if raw_stable_width is not None and str(raw_stable_width).strip() else 0
                except Exception:
                    stable_width = 0
            raw_tolerance = getattr(dock, "WIDTH_JITTER_TOLERANCE", 8)
            tolerance = int(str(raw_tolerance).strip()) if raw_tolerance is not None and str(raw_tolerance).strip() else 8
            if stable_width >= 200 and abs(hint_value - stable_width) <= tolerance:
                target_width = stable_width
            else:
                target_width = max(target_width, hint_value)

        self._resize_ai_chat_dock_to_sidebar_width(target_width, panel)
        reapply_splitter = getattr(panel, "_reapply_sidebar_splitter_sizes", None)
        if callable(reapply_splitter):
            try:
                reapply_splitter()
            except Exception:
                pass

    def _apply_ai_chat_dialog_geometry(self) -> bool:
        dialog = getattr(self, "_explain_dialog", None)
        if dialog is None:
            return False
        try:
            settings = self.app.repository.get_style_settings()
        except Exception:
            return False
        geometry = getattr(settings, "ai_chat_dialog_geometry", {}) or {}
        if not isinstance(geometry, dict):
            return False
        try:
            x = int(geometry.get("x", 0) or 0)
            y = int(geometry.get("y", 0) or 0)
            width = int(geometry.get("width", 0) or 0)
            height = int(geometry.get("height", 0) or 0)
        except Exception:
            return False
        if width <= 0 or height <= 0:
            return False
        dialog.resize(QSize(width, height))
        dialog.move(QPoint(x, y))
        return True

    def _detach_ai_chat_from_dock(self):
        dock_layout = getattr(self, "_ai_chat_dock_layout", None)
        dialog = getattr(self, "_explain_dialog", None)
        panel = getattr(dialog, "chat_panel", None)
        if dock_layout is None or panel is None:
            return
        dock_layout.removeWidget(panel)

    def _show_ai_chat_dialog(self):
        dialog = getattr(self, "_explain_dialog", None)
        if dialog is None:
            return
        dock = getattr(self, "_ai_chat_dock", None)
        panel = getattr(dialog, "chat_panel", None)
        bind_fn = getattr(panel, "bind_external_workspace_toggle_button", None)
        if callable(bind_fn):
            bind_fn(None)
        workspace_dock = getattr(self, "_ai_chat_workspace_dock", None)
        if isinstance(workspace_dock, QDockWidget):
            workspace_dock.hide()
        restore_workspace = getattr(panel, "restore_workspace_panel_to_splitter", None)
        if callable(restore_workspace):
            restore_workspace()
        if dock is not None:
            dock.hide()
            self._detach_ai_chat_from_dock()
        dialog.hide()
        dialog.attach_chat_panel()
        dialog.setParent(self, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        dialog.set_presentation_mode("dialog")
        dialog.adjustSize()
        if not self._apply_ai_chat_dialog_geometry():
            self._place_dialog_centered(dialog)
        dialog.show()

    def _show_ai_chat_sidebar(self):
        opened_at = time.perf_counter()
        stage_ms: dict[str, int] = {}

        def _mark(stage: str, start: float):
            elapsed = int((time.perf_counter() - start) * 1000)
            stage_ms[stage] = elapsed
            return time.perf_counter()

        dialog = getattr(self, "_explain_dialog", None)
        if dialog is None:
            return
        stage_started = time.perf_counter()
        self._ensure_ai_chat_dock()
        stage_started = _mark("ensure_dock", stage_started)
        dialog.hide()
        stage_started = _mark("hide_dialog", stage_started)

        panel = getattr(dialog, "chat_panel", None)
        if panel is None:
            return

        if panel.parentWidget() is not self._ai_chat_dock_container:
            self._hide_ai_chat_loading_placeholder()
            panel = dialog.detach_chat_panel()
            panel.setParent(self._ai_chat_dock_container, Qt.WindowType.Widget)
            if self._ai_chat_dock_layout.indexOf(panel) < 0:
                self._ai_chat_dock_layout.addWidget(panel)
        else:
            self._hide_ai_chat_loading_placeholder()
        stage_started = _mark("attach_panel", stage_started)

        panel.set_presentation_mode("sidebar")
        stage_started = _mark("presentation", stage_started)

        if not bool(getattr(panel, "_ai_sidebar_signals_bound", False)):
            panel.sidebarDockWidthHintChanged.connect(self._on_ai_chat_sidebar_width_hint_changed)
            panel.workspacePanelExpandedChanged.connect(self._on_ai_chat_workspace_expanded_changed)
            panel.conversationModeChanged.connect(self._on_ai_chat_panel_mode_changed)
            setattr(panel, "_ai_sidebar_signals_bound", True)

        title_bar = getattr(self, "_ai_chat_dock_title_bar", None)
        if isinstance(title_bar, LlmChatDockTitleBar):
            title_bar.set_mode(panel.current_conversation_mode())
            bind_fn = getattr(panel, "bind_external_workspace_toggle_button", None)
            if callable(bind_fn):
                bind_fn(title_bar.btn_workspace)
        stage_started = _mark("bind_titlebar", stage_started)

        self._begin_ai_chat_fast_transition(panel)
        # 批量暂停绘制，避免 panel.show + dock.show 触发多次重绘
        dock = self._ai_chat_dock
        dock.setUpdatesEnabled(False)
        panel.show()
        width = self._read_ai_chat_sidebar_width(320)
        self._resize_ai_chat_dock_to_sidebar_width(width, panel)
        dock.show()
        dock.setUpdatesEnabled(True)
        stage_started = _mark("show_dock", stage_started)
        self._update_ai_chat_toggle_action_state()
        QTimer.singleShot(0, lambda chat_panel=panel: self._finish_ai_chat_sidebar_post_show(chat_panel))
        stage_started = _mark("post_show", stage_started)
        total_ms = int((time.perf_counter() - opened_at) * 1000)
        if total_ms > 80:
            log_fn = getattr(panel, "_log_chat_open_timing_if_slow", None)
            if callable(log_fn):
                log_fn({"total_ms": total_ms, "stages": stage_ms}, severity="warn" if total_ms < 200 else "slow")

    def _finish_ai_chat_sidebar_post_show(self, panel):
        width_hint_fn = getattr(panel, "sidebar_dock_width_hint", None)
        if callable(width_hint_fn):
            try:
                width_hint_raw = width_hint_fn()
                width_hint = int(width_hint_raw) if isinstance(width_hint_raw, (int, float, str)) else 0
                self._on_ai_chat_sidebar_width_hint_changed(width_hint)
            except Exception:
                pass
        expanded_fn = getattr(panel, "is_workspace_panel_expanded", None)
        try:
            expanded = bool(expanded_fn()) if callable(expanded_fn) else False
        except Exception:
            expanded = False
        self._on_ai_chat_workspace_expanded_changed(expanded)
        self._schedule_sidebar_button_position_update()
        self._update_ai_chat_toggle_action_state()

    def _show_ai_chat_for_current_presentation(self):
        self._store_ai_chat_presentation("sidebar")
        self._show_ai_chat_sidebar()

    def dispatch_exam_intent_to_chat(
        self,
        filepath: str,
        intent: str,
        *,
        payload: dict | None = None,
        label: str = "",
    ) -> bool:
        service = getattr(self.app, "llm_service", None)
        if not service:
            QMessageBox.warning(self, "AI 对话", "请先在设置中配置 LLM 服务。")
            return False
        clean_path = str(filepath or getattr(self, "pdf_filepath", "") or "").strip()
        context_payload = {"candidates": [], "filepath": clean_path}
        self._ensure_ai_chat_widget(service)
        self._explain_dialog.set_context("", context_payload)
        self._show_ai_chat_for_current_presentation()
        send_fn = getattr(self._explain_dialog, "send_exam_intent_to_conversation", None)
        if not callable(send_fn):
            return False
        return bool(send_fn(str(intent or ""), dict(payload or {}), label=str(label or "")))

    def _on_ai_chat_presentation_requested(self, mode: str):
        _ = mode
        self._show_ai_chat_for_current_presentation()

    def _handle_ai_action(self, action: dict):
        if not isinstance(action, dict):
            return
        action_type = str(action.get("type", "") or "").strip().lower()
        self._current_ai_action_turn_id = str(
            action.get("llm_turn_id", "") or action.get("turn_id", "") or ""
        ).strip()
        if action_type in {"undo_ai_actions_for_turn", "undo_ai_action_group"}:
            ok, msg = self._undo_ai_actions_for_turn(self._current_ai_action_turn_id)
            if not ok:
                QMessageBox.information(self, "AI 撤回", msg)
            return ok, msg
        if getattr(self, "document_format", "pdf") == "epub" and action_type in {
            "open_toc_editor_preview",
            "insert_textbox",
            "delete_mark",
            "delete_textbox",
            "jump_page",
            "set_guided_focus_mark",
            "update_mark_style",
            "update_textbox_style",
            "toggle_textbox_hidden",
            "add_text_note",
            "update_text_note",
        }:
            QMessageBox.information(self, "EPUB 阅读模式", "EPUB 阅读模式不支持此 PDF 功能。")
            return
        if action_type == "undo_ai_action":
            ok, msg = self._undo_last_ai_action()
            if not ok:
                QMessageBox.information(self, "AI 撤回", msg)
            return ok, msg
        if action_type in {"open_toc_editor_preview", "continue_toc_draft_in_chat"}:
            return False, "目录修改预览已改为在对话区继续处理。"
        if action_type == "refresh_toc":
            return self._refresh_toc_after_ai_edit(action)
        if action_type == "set_guided_focus_mark":
            ok, message, payload = self._apply_ai_guided_focus_mark_action(action)
            if not ok:
                QMessageBox.information(self, "AI 操作", str(message or "引导学习焦点标记失败"))
                return
            payload = payload if isinstance(payload, dict) else {}
            nav_snapshot = payload.get("navigation_snapshot")
            if isinstance(nav_snapshot, dict):
                self._push_ai_undo_step(nav_snapshot)
            return
        if action_type == "add_bookmark":
            bookmarks = action.get("bookmarks")
            if isinstance(bookmarks, list):
                # 批量模式
                results = []
                for bm in bookmarks:
                    single_action = dict(bm)
                    single_action["type"] = "add_bookmark"
                    result = self._apply_ai_add_bookmark(single_action)
                    if result:
                        results.append(result)
                if results:
                    self._push_ai_undo_step(
                        {
                            "kind": "bookmark_batch_add",
                            "bookmarks": [
                                {
                                    "filepath": str(r.get("filepath", "") or ""),
                                    "page_index": int(r.get("page_index", 0) or 0),
                                    "title": str(r.get("title", "") or ""),
                                }
                                for r in results if isinstance(r, dict)
                            ],
                        }
                    )
                elif not results and bookmarks:
                    QMessageBox.information(self, "AI 操作", f"添加 {len(bookmarks)} 个书签全部失败，请检查页码参数。")
                return
            if getattr(self, "document_format", "pdf") == "epub":
                bookmark_result = self._apply_ai_epub_add_bookmark(action)
                if not bookmark_result:
                    QMessageBox.information(self, "AI 操作", "添加 EPUB 书签失败，请确认当前 EPUB 位置已加载。")
                return
            bookmark_result = self._apply_ai_add_bookmark(action)
            if not bookmark_result:
                QMessageBox.information(self, "AI 操作", "添加书签失败，请检查页码参数。")
            else:
                self._push_ai_undo_step(
                    {
                        "kind": "bookmark_add",
                        "filepath": str(bookmark_result.get("filepath", "") or ""),
                        "page_index": int(bookmark_result.get("page_index", 0) or 0),
                        "title": str(bookmark_result.get("title", "") or ""),
                    }
                )
            return
        if action_type in {"add_highlight", "add_underline"}:
            if getattr(self, "document_format", "pdf") == "epub":
                mark_result = self._apply_ai_epub_mark_action(action_type, action)
                if not mark_result:
                    QMessageBox.information(self, "AI 操作", "EPUB 标记需要先选中文本，且标记内容需与当前选区一致。")
                return
            mark_result = self._apply_ai_mark_action(action_type, action)
            if not mark_result:
                QMessageBox.information(self, "AI 操作", "标注失败，未找到对应页码文本。")
            else:
                self._push_ai_undo_step(
                    {
                        "kind": "annotation_add",
                        "filepath": str(mark_result.get("filepath", "") or ""),
                        "page_index": int(mark_result.get("page_index", 0) or 0),
                        "ann_id": int(mark_result.get("ann_id", 0) or 0),
                        "ann_type": str(mark_result.get("ann_type", "") or ""),
                    }
                )
            return
        if action_type == "add_text_note":
            ok, message, payload = self._apply_ai_add_text_note_action(action)
            if not ok:
                QMessageBox.information(self, "AI 操作", str(message or "添加文本注释失败"))
                return
            payload = payload if isinstance(payload, dict) else {}
            # 批量模式：持久化所有子结果的撤销信息
            results = payload.get("results")
            if isinstance(results, list):
                self._push_ai_undo_step(
                    {
                        "kind": "annotation_batch_add",
                        "annotations": [
                            {
                                "filepath": str(r.get("filepath", "") or ""),
                                "page_index": int(r.get("page_index", 0) or 0),
                                "ann_id": int(r.get("ann_id", 0) or 0),
                                "ann_type": "note",
                            }
                            for r in results if isinstance(r, dict)
                        ],
                    }
                )
            else:
                self._push_ai_undo_step(
                    {
                        "kind": "annotation_add",
                        "filepath": str(payload.get("filepath", "") or ""),
                        "page_index": int(payload.get("page_index", 0) or 0),
                        "ann_id": int(payload.get("ann_id", 0) or 0),
                        "ann_type": "note",
                    }
                )
            return
        if action_type == "update_text_note":
            note_updates = action.get("note_updates")
            if isinstance(note_updates, list):
                # 批量模式
                snapshots = []
                for nu in note_updates:
                    single_action = dict(nu)
                    single_action["type"] = "update_text_note"
                    ok, msg, payload = self._apply_ai_update_text_note_action(single_action)
                    if ok and isinstance(payload, dict) and payload.get("snapshot"):
                        snapshots.append(payload["snapshot"])
                if not snapshots:
                    QMessageBox.information(self, "AI 操作", f"更新 {len(note_updates)} 条文本注释全部失败")
                else:
                    self._push_ai_undo_step(
                        {
                            "kind": "annotation_note_batch_update",
                            "snapshots": snapshots,
                        }
                    )
                return
            ok, message, payload = self._apply_ai_update_text_note_action(action)
            if not ok:
                QMessageBox.information(self, "AI 操作", str(message or "更新文本注释失败"))
                return
            payload = payload if isinstance(payload, dict) else {}
            self._push_ai_undo_step(
                {
                    "kind": "annotation_note_update",
                    "snapshot": payload.get("snapshot") if isinstance(payload.get("snapshot"), dict) else {},
                }
            )
            return
        if action_type == "insert_textbox":
            ok, message, payload = self._apply_ai_insert_textbox_action(action)
            if not ok:
                QMessageBox.information(self, "AI 操作", str(message or "插入文本框失败"))
            else:
                payload = payload if isinstance(payload, dict) else {}
                self._push_ai_undo_step(
                    {
                        "kind": "pdf_textbox_add",
                        "filepath": str(payload.get("filepath", "") or ""),
                        "page_index": int(payload.get("page_index", 0) or 0),
                        "annot_xref": int(payload.get("annot_xref", 0) or 0),
                        "text": str(payload.get("text", "") or ""),
                    }
                )
            return
        if action_type == "update_mark_style":
            style_updates = action.get("style_updates")
            if isinstance(style_updates, list):
                # 批量模式
                befores = []
                for su in style_updates:
                    single_action = dict(su)
                    single_action["type"] = "update_mark_style"
                    ok, msg, payload = self._apply_ai_update_mark_style_action(single_action)
                    if ok and isinstance(payload, dict):
                        before = payload.get("before") if isinstance(payload.get("before"), dict) else {}
                        source = str(su.get("source", "") or "").strip().lower()
                        if not source:
                            source = "pdf_annotation" if int(su.get("annot_xref", 0) or 0) > 0 and int(su.get("mark_id", 0) or 0) <= 0 else "overlay_db"
                        befores.append({"source": source, "before": before})
                if befores:
                    self._push_ai_undo_step(
                        {
                            "kind": "annotation_style_batch_update",
                            "items": befores,
                        }
                    )
                elif style_updates:
                    QMessageBox.information(self, "AI 操作", f"更新 {len(style_updates)} 处标记样式全部失败")
                return
            ok, message, payload = self._apply_ai_update_mark_style_action(action)
            if not ok:
                QMessageBox.information(self, "AI 操作", str(message or "更新标记样式失败"))
                return
            payload = payload if isinstance(payload, dict) else {}
            before = payload.get("before") if isinstance(payload.get("before"), dict) else {}
            source = str(action.get("source", "") or "").strip().lower()
            if not source:
                source = "pdf_annotation" if int(action.get("annot_xref", 0) or 0) > 0 and int(action.get("mark_id", 0) or 0) <= 0 else "overlay_db"
            self._push_ai_undo_step(
                {
                    "kind": "annotation_style_update",
                    "source": source,
                    "before": before,
                }
            )
            return
        if action_type == "update_textbox_style":
            textbox_style_updates = action.get("textbox_style_updates")
            if isinstance(textbox_style_updates, list):
                # 批量模式
                snapshots = []
                for tsu in textbox_style_updates:
                    single_action = dict(tsu)
                    single_action["type"] = "update_textbox_style"
                    ok, msg, payload = self._apply_ai_update_textbox_style_action(single_action)
                    if ok and isinstance(payload, dict) and payload.get("snapshot"):
                        snapshots.append(payload["snapshot"])
                if snapshots:
                    self._push_ai_undo_step(
                        {
                            "kind": "pdf_textbox_batch_update",
                            "snapshots": snapshots,
                        }
                    )
                elif textbox_style_updates:
                    QMessageBox.information(self, "AI 操作", f"更新 {len(textbox_style_updates)} 个文本框样式全部失败")
                return
            ok, message, payload = self._apply_ai_update_textbox_style_action(action)
            if not ok:
                QMessageBox.information(self, "AI 操作", str(message or "更新文本框样式失败"))
                return
            payload = payload if isinstance(payload, dict) else {}
            self._push_ai_undo_step(
                {
                    "kind": "pdf_textbox_update",
                    "snapshot": payload.get("snapshot") if isinstance(payload.get("snapshot"), dict) else {},
                    "updated_xref": int(payload.get("updated_xref", 0) or 0),
                    "text": str(action.get("new_text", action.get("text", "")) or ""),
                }
            )
            return
        if action_type == "toggle_textbox_hidden":
            textbox_toggles = action.get("textbox_toggles")
            if isinstance(textbox_toggles, list):
                # 批量模式
                results = []
                for tt in textbox_toggles:
                    single_action = dict(tt)
                    single_action["type"] = "toggle_textbox_hidden"
                    ok, msg, payload = self._apply_ai_toggle_textbox_hidden_action(single_action)
                    if ok and isinstance(payload, dict):
                        results.append(payload)
                if results:
                    self._push_ai_undo_step(
                        {
                            "kind": "pdf_textbox_hidden_batch_toggle",
                            "items": [
                                {
                                    "snapshot": r.get("snapshot") if isinstance(r.get("snapshot"), dict) else {},
                                    "page_index": int(r.get("page_index", 0) or 0),
                                    "annot_xref": int(r.get("annot_xref", 0) or 0),
                                    "text": str(r.get("text", "") or ""),
                                    "hidden": bool(r.get("hidden", False)),
                                }
                                for r in results
                            ],
                        }
                    )
                elif textbox_toggles:
                    QMessageBox.information(self, "AI 操作", f"切换 {len(textbox_toggles)} 个文本框状态全部失败")
                return
            ok, message, payload = self._apply_ai_toggle_textbox_hidden_action(action)
            if not ok:
                QMessageBox.information(self, "AI 操作", str(message or "切换文本框隐藏状态失败"))
                return
            payload = payload if isinstance(payload, dict) else {}
            before = payload.get("snapshot") if isinstance(payload.get("snapshot"), dict) else {}
            self._push_ai_undo_step(
                {
                    "kind": "pdf_textbox_hidden_toggle",
                    "snapshot": before,
                    "page_index": int(payload.get("page_index", 0) or 0),
                    "annot_xref": int(payload.get("annot_xref", 0) or 0),
                    "text": str(payload.get("text", "") or ""),
                    "hidden": bool(payload.get("hidden", False)),
                }
            )
            return
        if action_type == "delete_mark":
            mark_deletes = action.get("mark_deletes")
            if isinstance(mark_deletes, list):
                # 批量模式
                snapshots = []
                for md in mark_deletes:
                    single_action = dict(md)
                    single_action["type"] = "delete_mark"
                    ok, msg, payload = self._apply_ai_delete_mark_action(single_action)
                    if ok and isinstance(payload, dict) and payload.get("snapshot"):
                        snapshots.append(payload["snapshot"])
                if snapshots:
                    self._push_ai_undo_step(
                        {
                            "kind": "annotation_batch_delete",
                            "snapshots": snapshots,
                        }
                    )
                elif mark_deletes:
                    QMessageBox.information(self, "AI 操作", f"删除 {len(mark_deletes)} 个标记全部失败")
                return
            ok, message, payload = self._apply_ai_delete_mark_action(action)
            if not ok:
                QMessageBox.information(self, "AI 操作", str(message or "删除标记失败"))
                return
            payload = payload if isinstance(payload, dict) else {}
            self._push_ai_undo_step(
                {
                    "kind": "annotation_delete",
                    "snapshot": payload.get("snapshot") if isinstance(payload.get("snapshot"), dict) else {},
                }
            )
            return
        if action_type == "delete_textbox":
            textbox_deletes = action.get("textbox_deletes")
            if isinstance(textbox_deletes, list):
                # 批量模式
                snapshots = []
                for td in textbox_deletes:
                    single_action = dict(td)
                    single_action["type"] = "delete_textbox"
                    ok, msg, payload = self._apply_ai_delete_textbox_action(single_action)
                    if ok and isinstance(payload, dict) and payload.get("snapshot"):
                        snapshots.append(payload["snapshot"])
                if snapshots:
                    self._push_ai_undo_step(
                        {
                            "kind": "pdf_textbox_batch_delete",
                            "snapshots": snapshots,
                        }
                    )
                elif textbox_deletes:
                    QMessageBox.information(self, "AI 操作", f"删除 {len(textbox_deletes)} 个文本框全部失败")
                return
            ok, message, payload = self._apply_ai_delete_textbox_action(action)
            if not ok:
                QMessageBox.information(self, "AI 操作", str(message or "删除文本框失败"))
                return
            payload = payload if isinstance(payload, dict) else {}
            self._push_ai_undo_step(
                {
                    "kind": "pdf_textbox_delete",
                    "snapshot": payload.get("snapshot") if isinstance(payload.get("snapshot"), dict) else {},
                }
            )
            return
        if action_type == "open_reference":
            target_path = str(action.get("filepath", "") or "").strip()
            page_raw = action.get("page", action.get("page_number", 1))
            try:
                display_page = int(str(page_raw).strip())
            except Exception:
                display_page = 1

            if not target_path:
                QMessageBox.information(self, "来源跳转", "来源文件路径无效。")
                return

            if target_path != str(self.pdf_filepath or ""):
                if not os.path.exists(target_path):
                    QMessageBox.warning(self, "来源跳转", f"来源文件不存在:\n{target_path}")
                    return
                target_index = self._display_page_to_page_index(display_page, filepath=target_path)
                if target_index is None:
                    QMessageBox.information(self, "来源跳转", "目标页码超出范围。")
                    return
                nav_snapshot = self._capture_ai_navigation_snapshot()
                self.app.show_viewer(target_path, target_index)
                if nav_snapshot:
                    self._push_ai_undo_step(nav_snapshot)
                return

            target_index = self._display_page_to_page_index(display_page)
            if target_index is None:
                QMessageBox.information(self, "来源跳转", "目标页码超出范围。")
                return
            nav_snapshot = self._capture_ai_navigation_snapshot()
            # LLM 来源跳转：激活快切（同 on_sidebar_jump_requested 逻辑）
            if self.active_anchor_cycle_state != 1:
                current_page = self.pdf_view.pageNavigator().currentPage()
                self.quick_switch_origin = current_page
                self.quick_switch_destination = target_index
                self.is_quick_switch_active = True
                self.clear_active_quick_switch_anchors(show_invalid=True)
                self._update_quick_switch_action_style()
            self._is_internal_switch = True
            self.go_to_page(target_index, restore_scroll=True)
            self._is_internal_switch = False
            if nav_snapshot:
                self._push_ai_undo_step(nav_snapshot)
            return
        if action_type == "jump_anchor":
            location = str(action.get("location", "") or "").strip()
            if not location:
                QMessageBox.information(self, "AI 操作", "无法识别 EPUB 跳转锚点。")
                return
            if getattr(self, "document_format", "pdf") != "epub":
                QMessageBox.information(self, "AI 操作", "当前不是 EPUB 阅读模式，无法跳转锚点。")
                return
            self.on_sidebar_anchor_jump_requested(location)
            return
        if action_type != "jump_page":
            return

        page_raw = action.get("page", action.get("page_number"))
        try:
            display_page = int(str(page_raw).strip())
        except Exception:
            QMessageBox.information(self, "AI 操作", "无法识别目标页码。")
            return

        if not self.pdf_filepath:
            QMessageBox.information(self, "AI 操作", "当前未打开文档。")
            return

        target_index = self._display_page_to_page_index(display_page)
        if target_index is None:
            QMessageBox.information(self, "AI 操作", "目标实际页码超出范围。")
            return

        nav_snapshot = self._capture_ai_navigation_snapshot()
        # LLM 跳页：激活快切（同 on_sidebar_jump_requested 逻辑）
        if self.active_anchor_cycle_state != 1:
            current_page = self.pdf_view.pageNavigator().currentPage()
            self.quick_switch_origin = current_page
            self.quick_switch_destination = target_index
            self.is_quick_switch_active = True
            self.clear_active_quick_switch_anchors(show_invalid=True)
            self._update_quick_switch_action_style()
        self._is_internal_switch = True
        self.go_to_page(target_index, restore_scroll=True)
        self._is_internal_switch = False
        if nav_snapshot:
            self._push_ai_undo_step(nav_snapshot)

    def _refresh_toc_after_ai_edit(self, action: dict):
        if getattr(self, "document_format", "pdf") == "epub":
            return False, "EPUB 阅读模式不需要刷新 PDF 目录。"
        current_path = str(getattr(self, "pdf_filepath", "") or getattr(self, "current_pdf_path", "") or "").strip()
        action_path = str(action.get("filepath", "") or "").strip() if isinstance(action, dict) else ""
        if action_path and current_path:
            try:
                same_file = os.path.normcase(os.path.abspath(action_path)) == os.path.normcase(os.path.abspath(current_path))
            except Exception:
                same_file = action_path == current_path
            if not same_file:
                return False, "目录已写入其他文档，当前阅读区未刷新。"
        if not current_path:
            return False, "当前未打开文档，无法刷新目录。"

        sidebar = getattr(self, "sidebar_widget", None)
        if sidebar is None or not hasattr(sidebar, "load_toc"):
            return False, "阅读区目录控件不可用。"

        try:
            self.statusBar().showMessage("正在刷新目录...", 0)
        except Exception:
            pass
        try:
            sidebar.load_toc()
            current_page = int(getattr(self.view_controller, "current_page", 0) or 0)  # type: ignore[reportAttributeAccessIssue]
            if hasattr(sidebar, "highlight_toc_for_page"):
                sidebar.highlight_toc_for_page(current_page)
            try:
                self.statusBar().showMessage("目录已刷新", 2500)
            except Exception:
                pass
            return True, "目录已刷新"
        except Exception as exc:
            try:
                self.statusBar().showMessage("目录刷新失败", 3500)
            except Exception:
                pass
            return False, f"目录刷新失败: {exc}"

    def _open_toc_editor_preview_from_ai(self, action: dict):
        filepath = str(action.get("filepath", "") or "").strip() or str(self.pdf_filepath or "")
        if not filepath:
            QMessageBox.information(self, "AI 操作", "当前未打开文档，无法预览目录修改。")
            return

        raw_candidates = action.get("toc_candidates", [])
        toc_candidates = []
        if isinstance(raw_candidates, list):
            for item in raw_candidates:
                if not isinstance(item, dict):
                    continue
                try:
                    level = max(1, int(item.get("level", 1) or 1))
                    display_page = int(item.get("page", 0) or 0)
                except Exception:
                    continue
                title = str(item.get("title", "") or "").strip()
                if not title:
                    continue
                page_index = self._display_page_to_page_index(display_page, filepath)
                if page_index is None:
                    continue
                toc_candidates.append({"level": level, "title": title, "page": int(page_index) + 1})

        if not toc_candidates:
            try:
                existing = self.app.book_service.get_book_toc(filepath) or []
            except Exception:
                existing = []
            for row in existing:
                if not isinstance(row, (list, tuple)) or len(row) < 3:
                    continue
                try:
                    toc_candidates.append(
                        {
                            "level": max(1, int(row[0])),
                            "title": str(row[1]),
                            "page": int(row[2]),
                        }
                    )
                except Exception:
                    continue

        page_range = "1-10"
        try:
            page_range = self.app.repository.get_toc_page_range(filepath, "1-10")
        except Exception:
            pass

        dialog = TOCEditorDialog(
            self,
            toc_candidates,
            filepath=filepath,
            page_range=page_range,
            llm_service=getattr(self.app, "llm_service", None),
            ocr_settings=self.app.repository.get_ocr_settings(),
            repository=self.app.repository,
            capability_service=getattr(self.app, "capability_service", None),
        )
        dialog.setWindowModality(Qt.WindowModality.NonModal)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

        def on_accepted():
            final_toc = dialog.final_toc
            if not final_toc:
                return
            try:
                self.app.book_service.apply_toc_to_book(filepath, final_toc)
                QMessageBox.information(self, "AI 操作", "目录修改已应用到文档。")
            except Exception as exc:
                QMessageBox.warning(self, "AI 操作", f"目录写入失败: {exc}")

        dialog.accepted.connect(on_accepted)
        dialog.show()

    def _handle_save_knowledge_note(self, payload: dict) -> tuple[bool, str]:
        ref_service = getattr(self.app, "reference_service", None)
        if ref_service is None:
            return False, "单书知识服务未初始化"
        if not self.pdf_filepath:
            return False, "当前未打开书籍，无法保存知识"

        auto_expand_only = bool(payload.get("auto_expand_only", False))
        selected_text = str(payload.get("selected_text", "") or "").strip()
        explanation = str(payload.get("explanation", "") or "").strip()
        if not explanation:
            return False, "暂无可保存的解释内容"

        context_payload = payload.get("context_payload", {})
        rag_references = []
        if isinstance(context_payload, dict):
            raw_refs = context_payload.get("rag_references", [])
            if isinstance(raw_refs, list):
                rag_references = [item for item in raw_refs if isinstance(item, dict)]

        current_page = None
        try:
            current_page = int(self.pdf_view.pageNavigator().currentPage()) + 1
        except Exception:
            current_page = None

        latest_question = str(payload.get("latest_question", "") or "").strip()

        ok = True
        msg = ""
        if not auto_expand_only:
            note_lines = []
            if selected_text:
                note_lines.append(f"选中: {selected_text}")
            note_lines.append(f"解释: {explanation}")
            note_text = "\n".join(note_lines)

            ok, msg = ref_service.append_note(
                self.pdf_filepath,
                note_text,
                page=current_page,
                trigger_question=latest_question,
                source_text=selected_text,
                mode="manual",
            )

            if selected_text and len(selected_text) <= 30:
                ref_service.merge_terms(
                    self.pdf_filepath,
                    [{
                        "term": selected_text,
                        "definition": explanation,
                        "page": current_page,
                        "sources": ["manual_note"],
                    }],
                    mode="manual",
                )

        question_for_expand = latest_question or selected_text
        parent_node_id = ref_service.pick_expand_parent_node_id(
            self.pdf_filepath,
            selected_text=selected_text,
            question=question_for_expand,
        )
        expand_result = ref_service.expand_node_by_question(
            self.pdf_filepath,
            parent_node_id=parent_node_id,
            question=question_for_expand,
            explanation=explanation,
            rag_references=rag_references,
        )

        if auto_expand_only:
            expand_ok = bool(expand_result.get("ok", False)) if isinstance(expand_result, dict) else False
            expand_msg = str(expand_result.get("message", "") or "") if isinstance(expand_result, dict) else ""
            return expand_ok, (expand_msg or "自动扩展未命中")

        if isinstance(expand_result, dict) and bool(expand_result.get("ok", False)):
            expand_msg = str(expand_result.get("message", "") or "").strip()
            if expand_msg:
                msg = f"{msg}；{expand_msg}".strip("；")

        return ok, msg

    def _place_dialog_near_cursor(self, dialog: QDialog, offset: QPoint | None = None):
        pad = 8
        margin = QPoint(14, 14)
        offset = offset or margin
        cursor_pos = QCursor.pos()
        target = cursor_pos + offset

        screen = QGuiApplication.screenAt(cursor_pos) or QGuiApplication.primaryScreen()
        if not screen:
            dialog.move(target)
            return

        geo = screen.availableGeometry()
        size = dialog.sizeHint()

        # 如右侧/下方空间不足，则改为向左/上展开
        if target.x() + size.width() + pad > geo.right():
            target.setX(cursor_pos.x() - offset.x() - size.width())
        if target.y() + size.height() + pad > geo.bottom():
            target.setY(cursor_pos.y() - offset.y() - size.height())

        max_x = geo.right() - size.width() - pad
        max_y = geo.bottom() - size.height() - pad
        min_x = geo.left() + pad
        min_y = geo.top() + pad

        x = min(max(target.x(), min_x), max_x)
        y = min(max(target.y(), min_y), max_y)
        dialog.move(QPoint(x, y))

    def _place_dialog_centered(self, dialog: QDialog):
        screen = QGuiApplication.screenAt(self.frameGeometry().center()) or QGuiApplication.primaryScreen()
        if not screen:
            dialog.move(QCursor.pos())
            return
        geo = screen.availableGeometry()
        size = dialog.sizeHint()
        x = geo.left() + (geo.width() - size.width()) // 2
        y = geo.top() + (geo.height() - size.height()) // 2
        dialog.move(QPoint(x, y))

    def toggle_immersive_mode(self):
        # 防御：避免外部异常导致状态不同步
        try:
            self.is_immersive_mode = not self.is_immersive_mode
            title_bar = getattr(self.app, "title_bar", None)

            if self.is_immersive_mode:
                self.main_toolbar.hide()
                self.sidebar.hide()
                if title_bar:
                    title_bar.hide()

                # 修复：自动最大化 (针对嵌入在 MainWindow 的情况确保主窗体放大)
                host_window = self.app if isinstance(self.app, QMainWindow) else self.window()
                if isinstance(host_window, QMainWindow):
                    if not host_window.isMaximized():
                        host_window.showMaximized()
                elif not self.isMaximized():
                    self.showMaximized()

                self.update_immersive_background()
                self._notify_user_activity()
            else:
                self.main_toolbar.show()
                if title_bar:
                    title_bar.show()

                self.sidebar.show()
                if hasattr(self, "sidebar_widget"):
                    self.sidebar_widget.set_collapsed(getattr(self, "_sidebar_collapsed", False))
                self._update_sidebar_toggle_action_state()

                # 恢复默认主题背景
                self.apply_theme()
                self._restore_cursor_visibility()
        finally:
            # 更新动作文案和图标，以便上下文菜单与工具栏同步
            self._update_immersive_action_text()
            self._update_immersive_action_icon()

    def change_zoom(self, factor_mult):
        """智能缩放：连续模式下锚定屏幕中心聚焦位置，缩放后立即恢复"""
        if getattr(self, "document_format", "pdf") == "epub" and hasattr(self, "epub_reader"):
            old_zoom = self.epub_reader.reader_zoom()
            self.epub_reader.set_reader_zoom(old_zoom * float(factor_mult))
            self.update_zoom_label(self.epub_reader.reader_zoom())
            return

        old_zoom = self.pdf_view.zoomFactor()
        new_zoom = old_zoom * factor_mult

        if self.pdf_view.pageMode() == QPdfView.PageMode.MultiPage:
            vbar = self.pdf_view.verticalScrollBar()
            viewport_h = self.pdf_view.viewport().height()

            # ① 记录缩放前屏幕中心聚焦位置
            focus_y = vbar.value() + viewport_h / 2.0

            # 备份快切状态
            qs_backup = {
                "origin": self.quick_switch_origin,
                "destination": self.quick_switch_destination,
                "active": self.is_quick_switch_active,
            }
            active_anchor_backup = {
                "start": self.active_anchor_start,
                "end": self.active_anchor_end,
                "cycle": self.active_anchor_cycle_state,
                "toggle": getattr(self, "active_anchor_toggle_target", 0),
            }

            # ② 执行缩放（zoomFactorChanged → update_zoom_label 自动更新缩放比例标签）
            self.pdf_view.setZoomFactor(new_zoom)

            # ③ 按比例恢复聚焦位置（vbar.valueChanged → _sync_page_label_on_scroll 自动同步页码）
            self._last_synced_page = -1  # 强制下次滚动触发页码刷新
            if old_zoom > 0:
                new_focus_y = focus_y * (new_zoom / old_zoom)
                new_val = int(new_focus_y - viewport_h / 2.0)
                vbar.setValue(max(0, new_val))

            # ④ 恢复快切状态
            self.quick_switch_origin = qs_backup["origin"]
            self.quick_switch_destination = qs_backup["destination"]
            self.is_quick_switch_active = qs_backup["active"]
            self.active_anchor_start = active_anchor_backup["start"]
            self.active_anchor_end = active_anchor_backup["end"]
            self.active_anchor_cycle_state = active_anchor_backup["cycle"]
            if hasattr(self, "active_anchor_toggle_target"):
                self.active_anchor_toggle_target = active_anchor_backup["toggle"]
            if hasattr(self, "_update_quick_switch_action_style"):
                self._update_quick_switch_action_style()
        else:
            self.pdf_view.setZoomFactor(new_zoom)

    def scroll_view(self, dx=0, dy=0):
        if getattr(self, "document_format", "pdf") == "epub" and hasattr(self, "epub_reader"):
            self.epub_reader.scroll_by(dx=dx, dy=dy)
            return
        # 获取设置
        try:
            settings = self.app.repository.get_style_settings()
            flip_h = getattr(settings, 'view_discrete_auto_flip_h', True)
            flip_v = getattr(settings, 'view_discrete_auto_flip_v', True)
        except:
            flip_h, flip_v = True, True

        # 仅在单页模式下执行翻页逻辑检查
        if self.pdf_view.pageMode() == QPdfView.PageMode.SinglePage:
            current_page = self.pdf_view.pageNavigator().currentPage()

            if dx and flip_h:
                h_bar = self.pdf_view.horizontalScrollBar()
                v_bar_for_check = self.pdf_view.verticalScrollBar()
                
                # 向左滚 (dx < 0) -> 上一页 (回翻)
                if dx < 0 and h_bar.value() == h_bar.minimum():
                    if h_bar.maximum() > h_bar.minimum() or True: 
                        # 检查上一页状态
                        prev_page = current_page - 1
                        focus_bottom = False
                        
                        # 如果有历史记录且是从底部翻过来的
                        if self.horizontal_flip_history.get(prev_page, False):
                            # 横向回翻机制不能连续执行两次聚焦到页尾
                            # 我们消费掉这个记录 (pop) 或者标记它？
                            # 需求: "此时若再回翻一次,聚焦到页首"
                            # 这意味着我们需要在 history 中移除它，这样下次就是 False (页首)
                            focus_bottom = True
                            self.horizontal_flip_history[prev_page] = False # 为下一次回翻重置为页首
                        
                        self.go_to_previous_page(focus_on_bottom=focus_bottom)
                        return

                # 向右滚 (dx > 0) -> 下一页 (前进)
                elif dx > 0 and h_bar.value() == h_bar.maximum():
                     if h_bar.maximum() > h_bar.minimum() or True:
                        # 记录当前页状态：是否读到了“页尾” (有容错空间, 接近页尾视为页尾)
                        # 简单判定：如果垂直滚动条到底部或接近底部
                        is_at_bottom = False
                        if v_bar_for_check.maximum() > 0:
                            # 允许 50px 的容错
                            if v_bar_for_check.value() >= v_bar_for_check.maximum() - 50:
                                is_at_bottom = True
                        else:
                            # 没有滚动条视为“已读完/单屏显示”，视为到页尾
                            is_at_bottom = True
                            
                        self.horizontal_flip_history[current_page] = is_at_bottom
                        self.go_to_next_page()
                        return
            
            if dy and flip_v:
                bar = self.pdf_view.verticalScrollBar()
                # 向上滚 (dy < 0) 且到顶 -> 上一页
                # 注意：scroll_view 参数习惯可能是 -50 表示向上滚
                if dy < 0 and bar.value() == bar.minimum():
                    if bar.maximum() > bar.minimum() or True:
                        # 竖向回翻始终聚焦到底部 (保持不变)，并清除该页的横向历史(防止逻辑混淆)
                        self.go_to_previous_page(focus_on_bottom=True)
                        return
                # 向下滚 (dy > 0) 且到底 -> 下一页
                elif dy > 0 and bar.value() == bar.maximum():
                    if bar.maximum() > bar.minimum() or True:
                        # 竖向前进无需特殊记录，或可视情况记录
                        self.go_to_next_page()
                        return

        # 执行常规滚动
        if dx:
            bar = self.pdf_view.horizontalScrollBar()
            bar.setValue(bar.value() + dx)
        if dy:
            bar = self.pdf_view.verticalScrollBar()
            bar.setValue(bar.value() + dy)

    def toggle_view_continuous(self, checked):
        settings = self.app.repository.get_style_settings()
        if getattr(self, "document_format", "pdf") == "epub" and hasattr(self, "epub_reader"):
            mode = "continuous" if checked else "discrete"
            self.epub_reader.set_reader_mode(mode, int(getattr(settings, "view_page_spacing", 10) or 10))
            self._update_epub_page_label(getattr(self, "_epub_current_location", ""))
            return

        saved_page = self.pdf_view.pageNavigator().currentPage()

        # 计算屏幕中心在当前页内的偏移比例 (0.0=页顶, 1.0=页底)
        vbar = self.pdf_view.verticalScrollBar()
        viewport_h = self.pdf_view.viewport().height()
        screen_center_y = vbar.value() + viewport_h / 2.0
        saved_offset_ratio = 0.5  # 默认页中间
        try:
            overlay = getattr(self, "text_selection_overlay", None)
            layout = overlay._get_multipage_layout() if overlay else None
            if layout and saved_page < len(layout["page_tops_px"]):
                margin_top = layout.get("margin_top", 6)
                page_top = layout["page_tops_px"][saved_page] + margin_top
                page_h = layout["sizes"][saved_page][1] * layout["scale"]
                if page_h > 0:
                    saved_offset_ratio = (screen_center_y - page_top) / page_h
                    saved_offset_ratio = max(0.0, min(1.0, saved_offset_ratio))
        except Exception:
            pass

        # 标记正在切换模式，让 on_page_changed 忽略重置事件
        self._page_mode_switching = True
        self._mode_switch_target_page = saved_page

        nav = self.pdf_view.pageNavigator()
        nav.blockSignals(True)
        try:
            if checked:
                self.pdf_view.setPageMode(QPdfView.PageMode.MultiPage)
                spacing = getattr(settings, "view_page_spacing", 10)
                self.pdf_view.setPageSpacing(spacing)
            else:
                self.pdf_view.setPageMode(QPdfView.PageMode.SinglePage)
            self._apply_discrete_page_extend_margin(settings)
        finally:
            nav.blockSignals(False)

        # 延迟恢复：先跳到目标页，再按偏移比例恢复聚焦位置
        self._last_synced_page = -1
        QTimer.singleShot(100, lambda: self._finish_mode_switch_restore(saved_page, saved_offset_ratio))

    def _finish_mode_switch_restore(self, target_page: int, offset_ratio: float = 0.5, _retry: int = 0):
        """模式切换后的聚焦位置+页码恢复（带重试机制，应对 Qt 异步布局竞态）。"""
        # ① 先跳到目标页
        current = self.pdf_view.pageNavigator().currentPage()
        if current != target_page:
            self.pdf_view.pageNavigator().jump(
                target_page, QPointF(0, 0), self.pdf_view.zoomFactor()
            )

        # ② 按偏移比例恢复聚焦位置
        vbar = self.pdf_view.verticalScrollBar()
        viewport_h = self.pdf_view.viewport().height()
        try:
            overlay = getattr(self, "text_selection_overlay", None)
            layout = overlay._get_multipage_layout() if overlay else None
            if layout and target_page < len(layout["page_tops_px"]):
                margin_top = layout.get("margin_top", 6)
                page_top = layout["page_tops_px"][target_page] + margin_top
                page_h = layout["sizes"][target_page][1] * layout["scale"]
                target_center = page_top + offset_ratio * page_h
                vbar.setValue(max(0, int(target_center - viewport_h / 2.0)))
        except Exception:
            pass

        # ③ 同步页码和目录
        self._last_synced_page = target_page
        self._sync_toc_selection_to_current_page(target_page)
        self.update_page_label(target_page)

        # 检查页码是否真正"粘住"了
        MAX_RETRIES = 3
        if _retry < MAX_RETRIES:
            actual = self.pdf_view.pageNavigator().currentPage()
            if actual != target_page:
                delays = [200, 300, 400]
                delay = delays[min(_retry, len(delays) - 1)]
                QTimer.singleShot(
                    delay,
                    lambda: self._finish_mode_switch_restore(target_page, offset_ratio, _retry + 1),
                )
                return

        self._page_mode_switching = False
        self._mode_switch_target_page = -1

    @Slot(int)
    def on_page_changed(self, page_index):
        if self._page_mode_switching:
            # 模式切换期间页码被重置 → 立即跳回目标页
            target = getattr(self, "_mode_switch_target_page", -1)
            if target >= 0 and page_index != target:
                self.pdf_view.pageNavigator().jump(
                    target, QPointF(0, 0), self.pdf_view.zoomFactor()
                )
            return
        self.update_page_label(page_index)
        self._last_synced_page = page_index
        if self.is_immersive_mode:
            self.update_immersive_background()
        self._sync_toc_selection_to_current_page(page_index)

    def _sync_toc_selection_to_current_page(self, page_index: int | None = None, *,
                                            debounce: bool = False):
        """同步侧边栏 TOC 高亮。滚动模式下 debounce=True 时延迟执行以减少树遍历开销。"""
        if not hasattr(self, "sidebar_widget"):
            return
        if getattr(self, "document_format", "pdf") != "pdf":
            return
        try:
            if page_index is None:
                page_index = int(self.pdf_view.pageNavigator().currentPage())
            else:
                page_index = int(page_index)
        except Exception:
            return

        if debounce:
            self._pending_toc_page = max(0, page_index)
            self._toc_sync_debounce.start()
            return

        try:
            self.sidebar_widget.highlight_toc_for_page(max(0, page_index))
        except Exception:
            pass

    def _do_toc_sync_debounced(self):
        """去抖后的 TOC 同步执行。"""
        page_idx = getattr(self, "_pending_toc_page", 0)
        try:
            self.sidebar_widget.highlight_toc_for_page(max(0, int(page_idx)))
        except Exception:
            pass

    def update_immersive_background(self):
        if not self.is_document_loaded: return
        # 优先复用 TextSelectionOverlay 已打开的 fitz.Document，避免重复 xref 解析
        overlay = getattr(self, "text_selection_overlay", None)
        shared_doc = getattr(overlay, "fitz_doc", None) if overlay is not None else None
        color = PageColorExtractor.get_dominant_color(
            self.pdf_filepath,
            self.pdf_view.pageNavigator().currentPage(),
            doc=shared_doc,
        )
        
        if color:
             self._set_pdf_view_background(f"rgb({color[0]},{color[1]},{color[2]})")
        else:
             # Fallback: recover theme background
             self.apply_theme()

    def toggle_sidebar(self):
        if not hasattr(self, "splitter") or not hasattr(self, "sidebar_widget"):
            return

        # 沉浸模式下若未允许调用侧边栏，则忽略收展请求（含快捷键）。
        if self.is_immersive_mode and bool(getattr(self, "_hide_expand_button_in_immersive", False)):
            return

        sizes = self.splitter.sizes()
        total = sum(sizes) if sizes else 0
        if not self._sidebar_collapsed:
            if sizes and sizes[0] > 0:
                self._sidebar_last_width = sizes[0]
            self._sidebar_collapsed = True
            self.sidebar_widget.set_collapsed(True)
            self.sidebar_widget.setVisible(False)
            collapsed_width = 0
            if total > 0:
                if len(sizes) >= 3:
                    if getattr(self, "document_format", "pdf") == "epub":
                        self.splitter.setSizes([collapsed_width, 0, max(0, total - collapsed_width)])
                    else:
                        self.splitter.setSizes([collapsed_width, max(0, total - collapsed_width), 0])
                else:
                    self.splitter.setSizes([collapsed_width, max(0, total - collapsed_width)])
            self._update_sidebar_toggle_action_state()
        else:
            self._sidebar_collapsed = False
            self.sidebar_widget.set_collapsed(False)
            self.sidebar_widget.setVisible(True)
            expanded = max(self._sidebar_last_width, 200)
            if total > 0:
                if len(sizes) >= 3:
                    if getattr(self, "document_format", "pdf") == "epub":
                        self.splitter.setSizes([expanded, 0, max(0, total - expanded)])
                    else:
                        self.splitter.setSizes([expanded, max(0, total - expanded), 0])
                else:
                    self.splitter.setSizes([expanded, max(0, total - expanded)])
            self._update_sidebar_toggle_action_state()

    def _update_sidebar_expand_button_position(self):
        self._update_sidebar_toggle_action_state()

    def _schedule_sidebar_button_position_update(self):
        for delay_ms in (0, 50, 140, 260):
            QTimer.singleShot(delay_ms, self._update_sidebar_expand_button_position)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_discrete_page_extend_margin()
        self._update_sidebar_expand_button_position()
        self._position_focus_line_hint_widget()
        self._position_active_anchor_status_label()

    def changeEvent(self, event):
        super().changeEvent(event)
        dock = getattr(self, "_ai_chat_dock", None)
        if (
            event.type() == QEvent.Type.WindowStateChange
            and self.isMinimized()
            and isinstance(dock, QDockWidget)
            and not dock.isHidden()
        ):
            self._collapse_ai_chat_workspace_for_sidebar_hide()

    def showEvent(self, event):
        super().showEvent(event)
        self._update_sidebar_expand_button_position()

    def _scroll_to_bottom(self):
        scroll_bar = self.pdf_view.verticalScrollBar();
        target = scroll_bar.maximum()
        if getattr(self, "_discrete_page_extend_margin", 0) > 0:
            target = max(scroll_bar.minimum(), target - int(self._discrete_page_extend_margin))
        scroll_bar.setValue(target)

    def go_to_previous_page(self, focus_on_bottom=False):
        if getattr(self, "document_format", "pdf") == "epub" and hasattr(self, "epub_reader"):
            self.epub_reader.step_page(direction=-1)
            return
        current_page = self.pdf_view.pageNavigator().currentPage()
        if current_page > 0:
            # 兼容性修复：连续滚动模式下不需要跳转到底部锚点，否则会跳到全书末尾
            if self.pdf_view.pageMode() == QPdfView.PageMode.MultiPage:
                focus_on_bottom = False
            self.go_to_page(current_page - 1, focus_on_bottom)

    def go_to_next_page(self):
        if getattr(self, "document_format", "pdf") == "epub" and hasattr(self, "epub_reader"):
            self.epub_reader.step_page(direction=1)
            return
        current_page = self.pdf_view.pageNavigator().currentPage()
        if current_page < self.pdf_document.pageCount() - 1:
            self.go_to_page(current_page + 1)

    def _prompt_jump_to_page(self):
        if getattr(self, "document_format", "pdf") == "epub":
            return
        if not self.is_document_loaded:
            return
        try:
            total_pages = int(self.pdf_document.pageCount() or 0)
        except Exception:
            total_pages = 0
        if total_pages <= 0:
            return

        try:
            current_index = int(self.pdf_view.pageNavigator().currentPage())
        except Exception:
            current_index = 0
        current_index = max(0, min(total_pages - 1, current_index))
        current_display = self._page_index_to_display_page(current_index)
        current_display = max(1, min(total_pages, int(current_display)))

        display_page, accepted = QInputDialog.getInt(
            self,
            "跳转页码",
            f"输入页码（1-{total_pages}）：",
            current_display,
            1,
            total_pages,
            1,
        )
        if not accepted:
            return

        target_index = self._display_page_to_page_index(display_page)
        if target_index is None:
            QMessageBox.warning(self, "无法跳转", f"页码 {display_page} 不在当前文档范围内。")
            return
        self.go_to_page(target_index, restore_scroll=True)

    @Slot(int)
    def update_page_label(self, page_index):
        if getattr(self, "document_format", "pdf") == "epub":
            self._update_epub_page_label(getattr(self, "_epub_current_location", ""))
            return
        if self.is_document_loaded:
            total_pages = int(self.pdf_document.pageCount() or 0)
            current_display = self._page_index_to_display_page(page_index)
            total_display = total_pages
            self.page_label.setText(f" {current_display} / {total_display} ")
            self.page_label.setCursor(Qt.CursorShape.PointingHandCursor)
            self.page_label.setToolTip(f"点击输入页码跳转（1-{total_display}）")

    @Slot(bool)
    def update_nav_buttons(self, available):
        if getattr(self, "document_format", "pdf") == "epub":
            self.action_prev.setEnabled(True)
            self.action_next.setEnabled(True)
            return
        if self.is_document_loaded:
            nav = self.pdf_view.pageNavigator()
            self.action_prev.setEnabled(nav.currentPage() > 0)
            self.action_next.setEnabled(nav.currentPage() < self.pdf_document.pageCount() - 1)

