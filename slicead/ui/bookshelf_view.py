import os
import datetime # [新增] 用于时间格式化
import re
import hashlib
from collections import OrderedDict
from typing import Callable
# import fitz # 已移除直接依赖
from PySide6.QtWidgets import (QLabel, QWidget, QHBoxLayout, QVBoxLayout, QPushButton, QSplitter,
                               QListWidget, QListWidgetItem, QFileDialog, QTreeWidget,
                               QTreeWidgetItem, QMenu, QInputDialog, QMessageBox, QStyle,
                               QLineEdit, QProgressBar, QScrollArea, QFrame, QGridLayout, QAbstractItemView, QScroller,
                               QComboBox, QToolButton, QSizePolicy, QDialog, QDialogButtonBox,
                               QFormLayout, QPlainTextEdit)
import subprocess
from PySide6.QtCore import Qt, QSize, QThreadPool, QRect, QRectF, QRunnable, QObject, Signal, QTimer, QEvent, QPoint, QMimeData
from PySide6.QtGui import QAction, QCursor, QColor, QPixmap, QImage, QKeySequence, QShortcut, QPainter, QPen, QBrush, QDrag, QIcon, QFontMetrics
from PySide6.QtSvg import QSvgRenderer
from slicead.resources.paths import get_resource_path

# 引入设置对话框
from .settings_dialog import SettingsDialog
try:
    from .sync_account_dialog import SyncAccountDialog
except ImportError:
    SyncAccountDialog = None  # type: ignore[assignment]  # 公开版：同步账户对话框已排除
from .sync_panel_dialog import SyncPanelDialog
from .about_dialog import AboutSliceadDialog
from .exam_mode_dialog import ExamModeDashboardDialog, MistakeBookDialog
# 引入扫描器 (已废弃 direct call, 使用 service)
# from slicead.core.pdf_scanner import PDFScannerWorker
# [新增] 引入 TOC 提取与编辑
from slicead.application.toc.toc_worker import TOCExtractionWorker
from slicead.application.utils.capability_messages import format_hint_message
from slicead.application.knowledge.reading_models import (
    build_book_display_model,
    coerce_positive_page as _shared_coerce_positive_page,
    extract_epub_page_from_context as _shared_extract_epub_page_from_context,
    format_book_reading_position as _shared_format_book_reading_position,
    has_reading_progress as _shared_has_reading_progress,
    resolve_epub_reading_page as _shared_resolve_epub_reading_page,
)
from slicead.ui.toc_editor_dialog import TOCEditorDialog
from slicead.ui.widgets.forced_arrow_combo_box import ForcedArrowComboBox
try:
    from slicead.infrastructure.sync_http_adapter import HttpSyncBackendAdapter
except ImportError:
    # 公开版 stub：同步 HTTP 适配器已排除
    class HttpSyncBackendAdapter:  # type: ignore[no-redef]
        """No-op HTTP adapter for public builds."""
        pass

try:
    from pypinyin import pinyin as _pypinyin, Style as _PinyinStyle
    HAS_PYPINYIN = True
except Exception:
    _pypinyin = None
    _PinyinStyle = None
    HAS_PYPINYIN = False


COLLECTION_NAME_ROLE = Qt.ItemDataRole.UserRole + 1

def _coerce_positive_page(value) -> int:
    return _shared_coerce_positive_page(value)


def _extract_epub_page_from_context(context: dict) -> int:
    return _shared_extract_epub_page_from_context(context)


def _resolve_epub_reading_page(epub_service, filepath: str, last_location: str, last_page: int = 0) -> int:
    return _shared_resolve_epub_reading_page(epub_service, filepath, last_location, last_page)


def _format_book_reading_position(
    document_format: str,
    last_page: int = 0,
    *,
    epub_service=None,
    filepath: str = "",
    last_location: str = "",
    display_context: str = "card",
    unread_text: str = "未阅读",
) -> str:
    return _shared_format_book_reading_position(
        document_format,
        last_page,
        epub_service=epub_service,
        filepath=filepath,
        last_location=last_location,
        display_context=display_context,
        unread_text=unread_text,
    )


def _format_epub_reading_position(epub_service, filepath: str, last_location: str, *, unread_text: str = "未阅读") -> str:
    """Compatibility wrapper for older bookshelf widgets still calling the EPUB-only helper."""
    return _format_book_reading_position(
        "epub",
        0,
        epub_service=epub_service,
        filepath=filepath,
        last_location=last_location,
        display_context="card",
        unread_text=unread_text,
    )

_SORT_ASC_ICON_SVG = """<svg t=\"1778400528151\" class=\"icon\" viewBox=\"0 0 1024 1024\" version=\"1.1\" xmlns=\"http://www.w3.org/2000/svg\" p-id=\"17238\" width=\"200\" height=\"200\"><path d=\"M259.364571 30.573714a35.181714 35.181714 0 0 0-49.737142 0L25.453714 214.747429a35.181714 35.181714 0 0 0 49.737143 49.737142l125.805714-125.805714v829.805714a35.108571 35.108571 0 1 0 70.217143 0v-826.514285l124.342857 124.342857a35.181714 35.181714 0 0 0 49.737143-49.737143z\" fill=\"#62C2FF\" p-id=\"17239\"></path><path d=\"M998.546286 759.442286a35.181714 35.181714 0 0 0-49.737143 0l-125.805714 125.805714V55.369143a35.108571 35.108571 0 0 0-70.217143 0v826.514286l-124.342857-124.342858a35.181714 35.181714 0 0 0-49.737143 49.737143l185.929143 185.929143a35.181714 35.181714 0 0 0 49.737142 0l184.246858-184.246857a35.181714 35.181714 0 0 0-0.073143-49.517714z\" fill=\"#DDDDDD\" p-id=\"17240\"></path></svg>"""
_SORT_DESC_ICON_SVG = """<svg t=\"1778400572437\" class=\"icon\" viewBox=\"0 0 1024 1024\" version=\"1.1\" xmlns=\"http://www.w3.org/2000/svg\" p-id=\"18243\" width=\"200\" height=\"200\"><path d=\"M259.364571 30.573714a35.181714 35.181714 0 0 0-49.737142 0L25.453714 214.747429a35.181714 35.181714 0 0 0 49.737143 49.737142l125.805714-125.805714v829.805714a35.108571 35.108571 0 1 0 70.217143 0v-826.514285l124.342857 124.342857a35.181714 35.181714 0 0 0 49.737143-49.737143z\" fill=\"#DDDDDD\" p-id=\"18244\"></path><path d=\"M998.546286 759.442286a35.181714 35.181714 0 0 0-49.737143 0l-125.805714 125.805714V55.369143a35.108571 35.108571 0 0 0-70.217143 0v826.514286l-124.342857-124.342858a35.181714 35.181714 0 0 0-49.737143 49.737143l185.929143 185.929143a35.181714 35.181714 0 0 0 49.737142 0l184.246858-184.246857a35.181714 35.181714 0 0 0-0.073143-49.517714z\" fill=\"#62C2FF\" p-id=\"18245\"></path></svg>"""

class CoverSignals(QObject):
    finished = Signal(object)

class CoverWorker(QRunnable):
    def __init__(self, pdf_service, filepath, target_width=300, document_format="pdf", epub_service=None):
        super().__init__()
        self.service = pdf_service
        self.epub_service = epub_service
        self.filepath = filepath
        self.target_width = target_width
        self.document_format = str(document_format or "pdf").strip().lower()
        self.signals = CoverSignals()

    def run(self):
        # 获取封面数据
        data = None
        try:
            if self.document_format == "epub":
                if self.epub_service is not None and hasattr(self.epub_service, "get_cover_image_bytes"):
                    data = self.epub_service.get_cover_image_bytes(self.filepath, width=self.target_width)
            elif self.service is not None:
                data = self.service.get_first_page_image_bytes(self.filepath, width=self.target_width)
        except Exception:
            data = None
        self.signals.finished.emit(data)


class SyncRunSignals(QObject):
    completed = Signal(int, str, bool, str)


class SyncRunWorker(QRunnable):
    def __init__(self, worker_id: int, trigger: str, run_sync: Callable[[str], bool]):
        super().__init__()
        self._worker_id = int(worker_id)
        self._trigger = str(trigger or "manual")
        self._run_sync = run_sync
        self.signals = SyncRunSignals()

    def run(self):
        try:
            ok = bool(self._run_sync(self._trigger))
            self.signals.completed.emit(self._worker_id, self._trigger, ok, "")
        except Exception as exc:
            self.signals.completed.emit(self._worker_id, self._trigger, False, str(exc))


class SyncActionSignals(QObject):
    completed = Signal(str, bool, str)


class SyncActionWorker(QRunnable):
    def __init__(self, action_name: str, run_action: Callable[[], tuple[bool, str]]):
        super().__init__()
        self._action_name = str(action_name or "")
        self._run_action = run_action
        self.signals = SyncActionSignals()

    def run(self):
        try:
            ok, message = self._run_action()
            self.signals.completed.emit(self._action_name, bool(ok), str(message or ""))
        except Exception as exc:
            self.signals.completed.emit(self._action_name, False, str(exc))


class CloudLibraryStateSignals(QObject):
    completed = Signal(int, dict)


class CloudLibraryStateWorker(QRunnable):
    def __init__(self, request_id: int, load_state: Callable[[], dict]):
        super().__init__()
        self._request_id = int(request_id)
        self._load_state = load_state
        self.signals = CloudLibraryStateSignals()

    def run(self):
        try:
            state = self._load_state()
            self.signals.completed.emit(self._request_id, state if isinstance(state, dict) else {})
        except Exception as exc:
            self.signals.completed.emit(
                self._request_id,
                {
                    "items": [],
                    "used_bytes": 0,
                    "quota_bytes": 100 * 1024 * 1024,
                    "message": f"读取云书库失败: {exc}",
                },
            )

class BookListItemWidget(QWidget):
    """
    专门用于列表项的自定义渲染组件，支持 OCR 状态显示和更丰富的信息布局。
    """
    def __init__(self, filename, last_page, status, filepath, parent_view, style_settings=None, extra_info="", rag_status="none", document_format="pdf", last_location=""):
        super().__init__(parent_view)
        self.filepath = filepath
        self.view_ref = parent_view # 引用 View 以获取线程池和 Service
        self.document_format = str(document_format or "pdf").lower()

        # Layout Setup
        self.setStyleSheet("background-color: transparent;") 
        layout = QHBoxLayout(self)
        layout.setContentsMargins(5, 5, 5, 5)

        # 1. 封面图 (左侧)
        self.icon_lbl = QLabel("EPUB" if self.document_format == "epub" else "PDF")
        self.icon_lbl.setFixedSize(36, 48)
        self.icon_lbl.setProperty("class", "bookIcon") 
        self.icon_lbl.setStyleSheet("background-color: rgba(60, 65, 79, 0.5); color: #8a919f; border-radius: 4px; qproperty-alignment: AlignCenter; font-size: 10px;")
        layout.addWidget(self.icon_lbl)

        # 2. 文本区域 (右侧)
        text_layout = QVBoxLayout()
        text_layout.setSpacing(2)
        
        name_lbl = QLabel(filename)
        # 移除硬编码文字颜色，让 QSS 控制
        name_lbl.setStyleSheet("font-size: 10pt; font-weight: bold; background-color: transparent;")
        text_layout.addWidget(name_lbl)
        
        # 状态行: ● [状态]  进度
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0,0,0,0)
        
        # 获取动态颜色 (用于状态点)
        pri = "#4f86f7"
        if style_settings: pri = style_settings.primary_color
        
        # 状态点颜色
        status_info = {
            "structured": (pri, "已完善: 可全文检索，含目录"), 
            "text_only": ("#8a919f", "纯文本: 可检索，缺目录"),
            "toc_only": ("#d4ac0d", "有目录: 可跳转，文本未识别"), 
            "image": ("#e81123", "纯图像: 需执行OCR")
        }
        if self.document_format == "epub":
            status_info = {
                "structured": (pri, "EPUB 阅读可用"),
                "text_only": (pri, "EPUB 阅读可用"),
                "none": (pri, "EPUB 阅读可用"),
            }
        status_color, status_tooltip = status_info.get(status, ("#8a919f", "未知状态"))
        
        dot = QLabel("●")
        # [Fix] 使用 pt 单位避免 "Point size <= 0" 警告 (10px -> 8pt)
        dot.setStyleSheet(f"color: {status_color}; font-size: 8pt;")
        status_row.addWidget(dot)

        progress_txt = _format_book_reading_position(
            self.document_format,
            last_page,
            epub_service=getattr(parent_view.app, "epub_service", None) if parent_view is not None and hasattr(parent_view, "app") else None,
            filepath=filepath,
            last_location=last_location,
            display_context="list",
        )
            
        meta_lbl = QLabel(progress_txt)
        meta_lbl.setProperty("class", "text-secondary")
        meta_lbl.setStyleSheet("font-size: 8pt; background-color: transparent;")
        status_row.addWidget(meta_lbl)

        rag_info = {
            "indexed": ("#16a34a", "向量已建"),
            "indexing": ("#0284c7", "向量构建中"),
            "stale": ("#f59e0b", "向量待重构"),
            "broken": ("#dc2626", "向量待修复"),
        }
        rag_color, rag_text = rag_info.get(str(rag_status or "none"), ("", ""))
        if rag_text:
            rag_dot = QLabel("●")
            rag_dot.setStyleSheet(f"color: {rag_color}; font-size: 8pt;")
            status_row.addWidget(rag_dot)

            rag_lbl = QLabel(rag_text)
            rag_lbl.setProperty("class", "text-secondary")
            rag_lbl.setStyleSheet("font-size: 8pt; background-color: transparent;")
            status_row.addWidget(rag_lbl)
        
        status_row.addStretch()
        text_layout.addLayout(status_row)
        layout.addLayout(text_layout)
        
        # [新增] 最右侧的信息展示 (Sort Info)
        if extra_info:
            layout.addStretch()
            extra_lbl = QLabel(extra_info)
            extra_lbl.setStyleSheet("color: #8a919f; font-size: 9pt; font-weight: 500; margin-right: 10px;")
            extra_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            layout.addWidget(extra_lbl)
        
        # 3. 设置 ToolTip (由父Item使用，或者这里设置也行，但 ListWidget Item 通常通过 data 设置)
        # 这里设置为 Widget 自身的 Tooltip
        rag_tooltip_map = {
            "indexed": "已向量化，可参与检索",
            "indexing": "向量化任务进行中",
            "stale": "向量需重构（模型或版本变化）",
            "broken": "向量索引损坏，需修复",
        }
        rag_tooltip = rag_tooltip_map.get(str(rag_status or "none"), "未向量化")
        tooltip = f"<b>{filename}</b><br>状态: <span style='color:{status_color}'>{status_tooltip}</span><br>向量: {rag_tooltip}<br>路径: {filepath}"
        self.setToolTip(tooltip)
        
        # 4. 异步加载封面
        self._trigger_cover_load()

    def _trigger_cover_load(self):
        document_format = str(getattr(self, "document_format", "pdf") or "pdf").lower()
        if self.view_ref and hasattr(self.view_ref, 'app'):
            if not self.filepath or not os.path.isfile(self.filepath):
                return
            if hasattr(self.view_ref, "get_cached_cover_bytes"):
                cached = self.view_ref.get_cached_cover_bytes(self.filepath, 100)
                if cached:
                    self._on_cover_loaded(cached)
                    return
            # List icon is small (36x48), request width=100 is enough
            worker = CoverWorker(
                getattr(self.view_ref.app, "pdf_service", None),
                self.filepath,
                target_width=100,
                document_format=document_format,
                epub_service=getattr(self.view_ref.app, "epub_service", None),
            )
            worker.signals.finished.connect(self._on_cover_loaded)
            # 使用 View 的线程池
            if hasattr(self.view_ref, 'scan_thread_pool'):
                self.view_ref.scan_thread_pool.start(worker)

    def _on_cover_loaded(self, data):
        if data:
            if self.view_ref and hasattr(self.view_ref, "cache_cover_bytes"):
                self.view_ref.cache_cover_bytes(self.filepath, 100, data)
            pix = QPixmap()
            if pix.loadFromData(data):
                self.icon_lbl.setPixmap(pix)
                self.icon_lbl.setScaledContents(True)
                self.icon_lbl.setText("")
                self.icon_lbl.setStyleSheet("background-color: transparent; border-radius: 4px;")


class DraggableBookListWidget(QListWidget):
    """自定义拖拽预览：仅展示单个封面，而不是整行列表项。"""

    MIME_BOOK_PATH = "application/x-slicead-bookpath"

    def __init__(self, parent_view, parent=None):
        super().__init__(parent)
        self._parent_view = parent_view

    def _build_placeholder_cover(self, title_char="PDF"):
        pix = QPixmap(96, 128)
        pix.fill(Qt.GlobalColor.transparent)

        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = pix.rect().adjusted(1, 1, -1, -1)
        painter.setBrush(QBrush(QColor("#1e1f22")))
        painter.setPen(QPen(QColor("#3c414f"), 1))
        painter.drawRoundedRect(rect, 8, 8)

        painter.setPen(QColor("#8a919f"))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, title_char)
        painter.end()
        return pix

    def _build_drag_cover_pixmap(self, item):
        item_widget = self.itemWidget(item)
        if isinstance(item_widget, BookListItemWidget) and hasattr(item_widget, "icon_lbl"):
            icon_widget = item_widget.icon_lbl
            cover_pix = icon_widget.grab()
            if not cover_pix.isNull():
                return cover_pix.scaled(96, 128, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)

        filepath = item.data(Qt.ItemDataRole.UserRole)
        title_char = "PDF"
        if filepath:
            filename = os.path.basename(filepath)
            if filename:
                title_char = filename[0].upper()
        return self._build_placeholder_cover(title_char)

    def startDrag(self, supportedActions):
        item = self.currentItem()
        if not item:
            return

        filepath = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
        if not filepath:
            return

        mime = QMimeData()
        mime.setText(filepath)
        mime.setData(self.MIME_BOOK_PATH, filepath.encode("utf-8"))

        drag = QDrag(self)
        drag.setMimeData(mime)

        cover_pix = self._build_drag_cover_pixmap(item)
        drag.setPixmap(cover_pix)
        drag.setHotSpot(QPoint(cover_pix.width() // 2, cover_pix.height() // 2))

        drag.exec(Qt.DropAction.CopyAction)


def _invert_secondary_icon_color(style_settings) -> QColor:
    secondary = QColor(str(getattr(style_settings, "secondary_color", "#2b2d31") or "#2b2d31"))
    if not secondary.isValid():
        secondary = QColor("#2b2d31")
    return QColor(255 - secondary.red(), 255 - secondary.green(), 255 - secondary.blue())


def _render_tinted_svg_icon(svg_markup: str, color: QColor, size: int = 18) -> QIcon:
    target_color = color.name(QColor.NameFormat.HexRgb) if color.isValid() else "#d4d2ce"
    normalized_svg = svg_markup.replace("fill=\"\"", f'fill=\"{target_color}\"')
    normalized_svg = re.sub(r'fill="[^"]*"', f'fill="{target_color}"', normalized_svg)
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


def _load_tinted_svg_icon(file_path: str, color: QColor, size: int = 18) -> QIcon:
    if not file_path or not os.path.exists(file_path):
        return QIcon()
    try:
        with open(file_path, "r", encoding="utf-8") as svg_file:
            svg_markup = svg_file.read()
    except Exception:
        return QIcon()
    return _render_tinted_svg_icon(svg_markup, color, size=size)


def _render_svg_icon(svg_markup: str, size: int = 18) -> QIcon:
    renderer = QSvgRenderer(bytearray(svg_markup, "utf-8"))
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

class BookTileWidget(QFrame):
    """Shared tile body for bookshelf cards and quick access slots."""

    def __init__(
        self,
        *,
        filename: str = "",
        last_page: int = 0,
        filepath: str = "",
        parent_view=None,
        style_settings=None,
        document_format: str = "pdf",
        last_location: str = "",
        object_name: str = "BookTile",
        empty: bool = False,
        slot_index: int | None = None,
    ):
        super().__init__(parent_view)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.view_ref = parent_view
        self.filepath = str(filepath or "")
        self.book_path = self.filepath
        self.last_page = last_page
        self.document_format = str(document_format or "pdf").strip().lower()
        self.last_location = str(last_location or "")
        self.slot_index = slot_index
        self.setFixedSize(120, 208)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self.show_context_menu)
        if object_name:
            self.setObjectName(object_name)

        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        if empty or not self.filepath:
            self._build_empty_tile(layout)
            return

        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(5)

        epub_service = None
        if parent_view is not None and hasattr(parent_view, "app"):
            epub_service = getattr(parent_view.app, "epub_service", None)
        self.display_model = build_book_display_model(
            filename=filename,
            filepath=self.filepath,
            last_page=last_page,
            document_format=self.document_format,
            last_location=self.last_location,
            epub_service=epub_service,
        )
        self.document_format = self.display_model.document_format

        pri = "#4f86f7"
        txt = "#d1d5db"
        if style_settings:
            pri = style_settings.primary_color
            txt = style_settings.text_color
        # [Fix] 夜间模式启用时对文字色做变暗处理，避免局部样式覆盖全局 QSS 夜间效果
        from slicead.ui.styles.theme_manager import ThemeEngine
        txt = ThemeEngine.night_dim(txt)

        self.cover_placeholder = QLabel()
        self.cover_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_placeholder.setStyleSheet(
            "background-color: #1e1f22; border-radius: 4px; color: #5c6370; "
            "font-size: 18pt; font-weight: bold;"
        )
        self.cover_placeholder.setText(self.display_model.cover_placeholder_text)
        self.cover_placeholder.setFixedHeight(136)
        layout.addWidget(self.cover_placeholder)

        display_name = self.display_model.title
        if len(display_name) > 18:
            display_name = display_name[:17] + "..."
        self.title_lbl = QLabel(display_name)
        self.title_lbl.setStyleSheet(f"color: {txt}; font-weight: bold; font-size: 8pt; padding-top: 2px;")
        self.title_lbl.setWordWrap(True)
        self.title_lbl.setFixedHeight(35)
        self.title_lbl.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        self.title_lbl.setToolTip(self.display_model.title)
        layout.addWidget(self.title_lbl)

        self.progress_lbl = QLabel(self.display_model.progress_text)
        self.progress_lbl.setStyleSheet(f"color: {pri}; font-size: 8pt;")
        self.progress_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.progress_lbl)
        layout.addStretch()

        self._trigger_cover_load()

    def _build_empty_tile(self, layout):
        self.setStyleSheet("""
            BookTileWidget, QuickAccessSlotWidget {
                background-color: rgba(255, 255, 255, 0.02);
                border: 2px dashed #3c414f;
                border-radius: 8px;
            }
            BookTileWidget:hover, QuickAccessSlotWidget:hover {
                background-color: rgba(255, 255, 255, 0.05);
                border-color: #5c6370;
            }
        """)
        lbl = QLabel("+")
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet("color: #4b515d; font-weight: bold; font-size: 18pt; background: transparent;")
        layout.addWidget(lbl)

    def _trigger_cover_load(self):
        if self.view_ref and hasattr(self.view_ref, "app"):
            if not self.filepath or not os.path.isfile(self.filepath):
                return
            if hasattr(self.view_ref, "get_cached_cover_bytes"):
                cached = self.view_ref.get_cached_cover_bytes(self.filepath, 300)
                if cached:
                    self._on_cover_loaded(cached)
                    return
            worker = CoverWorker(
                getattr(self.view_ref.app, "pdf_service", None),
                self.filepath,
                document_format=self.document_format,
                epub_service=getattr(self.view_ref.app, "epub_service", None),
            )
            worker.signals.finished.connect(self._on_cover_loaded)
            if hasattr(self.view_ref, "scan_thread_pool"):
                self.view_ref.scan_thread_pool.start(worker)

    def _on_cover_loaded(self, data):
        if data:
            if self.view_ref and hasattr(self.view_ref, "cache_cover_bytes"):
                self.view_ref.cache_cover_bytes(self.filepath, 300, data)
            pix = QPixmap()
            if pix.loadFromData(data):
                self.cover_placeholder.setPixmap(pix)
                self.cover_placeholder.setScaledContents(True)
                self.cover_placeholder.setText("")
                self.cover_placeholder.setStyleSheet("background-color: transparent; border-radius: 4px;")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.filepath:
            view = self.view_ref
            while view and not isinstance(view, BookshelfView):
                view = view.parent()
            if view:
                page_number = 0 if self.document_format == "epub" else self.last_page
                view.app.show_viewer(self.filepath, page_number)
        super().mousePressEvent(event)

    def show_context_menu(self, _position):
        if not self.view_ref or not self.filepath:
            return
        show_menu = getattr(self.view_ref, "_show_book_context_menu_for_path", None)
        if callable(show_menu):
            show_menu(self.filepath)


class BookCardWidget(BookTileWidget):
    """
    一个卡片风格的书籍展示组件，用于 '正在阅读' 区域。
    利用心理暗示：大封面 + 进度强调 -> 促使点击
    """
    def __init__(self, filename, last_page, filepath, parent=None, style_settings=None, document_format="pdf", last_location=""):
        super().__init__(
            filename=filename,
            last_page=last_page,
            filepath=filepath,
            parent_view=parent,
            style_settings=style_settings,
            document_format=document_format,
            last_location=last_location,
            object_name="BookCard",
        )
        return
        self.setObjectName("BookCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.filepath = filepath
        self.last_page = last_page # 存储进度以便正确恢复
        self.document_format = str(document_format or "pdf").strip().lower()
        self.last_location = str(last_location or "")
        self.view_ref = parent # 保存对 BookshelfView 的引用
        # [修改] 调整卡片尺寸 (120x208)
        self.setFixedSize(120, 208)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        
        # 启用右键菜单
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self.show_context_menu)

        
        # 默认样式 fallback
        pri = "#4f86f7"
        txt = "#d1d5db"
        
        if style_settings:
            pri = style_settings.primary_color
            txt = style_settings.text_color
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(5)

        # 1. 模拟封面 (视觉锚点)
        self.cover_placeholder = QLabel()
        self.cover_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_placeholder.setStyleSheet(f"background-color: #1e1f22; border-radius: 4px; color: #5c6370; font-size: 18pt; font-weight: bold;")
        # 取文件名的首字作为封面图
        first_char = "EPUB" if self.document_format == "epub" else (filename[0].upper() if filename else "?")
        self.cover_placeholder.setText(first_char)
        # [修改] 增加封面占位图高度 (136)，以适应新尺寸 (120x208)
        self.cover_placeholder.setFixedHeight(136)
        layout.addWidget(self.cover_placeholder)

        # 2. 书名 (截断显示)
        # [修改] 限制字数以防止布局侵入封面区域 (最大约18个汉字/字符)
        display_name = filename
        if len(display_name) > 18:
            display_name = display_name[:17] + "…"
            
        self.title_lbl = QLabel(display_name)
        self.title_lbl.setStyleSheet(f"color: {txt}; font-weight: bold; font-size: 8pt; padding-top: 2px;")
        self.title_lbl.setWordWrap(True)
        self.title_lbl.setFixedHeight(35) # 限制高度
        self.title_lbl.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter) # 顶部居中对齐
        self.title_lbl.setToolTip(filename) # 悬停显示完整书名
        layout.addWidget(self.title_lbl)

        # 3. 进度激励 (Goal Gradient)
        # 由于暂无 total_pages，我们用一种“成就感”文案
        page_info = _format_book_reading_position(
            self.document_format,
            last_page,
            epub_service=getattr(self.view_ref.app, "epub_service", None) if self.view_ref is not None and hasattr(self.view_ref, "app") else None,
            filepath=self.filepath,
            last_location=self.last_location,
            display_context="card",
        )

        self.progress_lbl = QLabel(page_info)
        self.progress_lbl.setStyleSheet(f"color: {pri}; font-size: 8pt;")
        self.progress_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.progress_lbl)

        # 4. 异步加载真实封面
        self._trigger_cover_load()

    def _trigger_cover_load(self):
        # 确保能访问到 Service
        if self.view_ref and hasattr(self.view_ref, 'app'):
            if not self.filepath or not os.path.isfile(self.filepath):
                return
            if hasattr(self.view_ref, "get_cached_cover_bytes"):
                cached = self.view_ref.get_cached_cover_bytes(self.filepath, 300)
                if cached:
                    self._on_cover_loaded(cached)
                    return
            worker = CoverWorker(
                getattr(self.view_ref.app, "pdf_service", None),
                self.filepath,
                document_format=self.document_format,
                epub_service=getattr(self.view_ref.app, "epub_service", None),
            )
            worker.signals.finished.connect(self._on_cover_loaded)
            # 使用 View 的线程池
            if hasattr(self.view_ref, 'scan_thread_pool'):
                self.view_ref.scan_thread_pool.start(worker)

    def _on_cover_loaded(self, data):
        if data:
            if self.view_ref and hasattr(self.view_ref, "cache_cover_bytes"):
                self.view_ref.cache_cover_bytes(self.filepath, 300, data)
            pix = QPixmap()
            if pix.loadFromData(data):
                self.cover_placeholder.setPixmap(pix)
                self.cover_placeholder.setScaledContents(True)
                self.cover_placeholder.setText("") # 清除文字
                # 调整样式以适应图片
                self.cover_placeholder.setStyleSheet("background-color: transparent; border-radius: 4px;")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            # 发送自定义事或直接调用父级逻辑
            # Find BookshelfView
            view = self.view_ref
            while view and not isinstance(view, BookshelfView):
                view = view.parent()
            if view:
                page_number = 0 if self.document_format == "epub" else self.last_page
                view.app.show_viewer(self.filepath, page_number) # 修复: 传递正确的页码
        super().mousePressEvent(event)

    def show_context_menu(self, position):
        if not self.view_ref: return
        view = self.view_ref
        show_menu = getattr(view, "_show_book_context_menu_for_path", None)
        if callable(show_menu):
            show_menu(self.filepath)

    def _request_remove(self):
        if self.view_ref and hasattr(self.view_ref, "remove_book_from_library_by_path"):
            self.view_ref.remove_book_from_library_by_path(self.filepath)


class QuickAccessSlotWidget(BookTileWidget):
    """
    快速访问插槽，逻辑完全复用 BookCardWidget 的封面加载流程以确保一致性。
    """
    def __init__(self, parent_view, slot_index, book_path=None):
        resolved_format = "pdf"
        resolved_location = ""
        resolved_page = 0
        style_settings = None
        if parent_view and hasattr(parent_view, "app") and hasattr(parent_view.app, "repository"):
            try:
                style_settings = parent_view.app.repository.get_style_settings()
            except Exception:
                style_settings = None
        if book_path and hasattr(parent_view, "app") and hasattr(parent_view.app, "repository"):
            book = parent_view.app.repository.get_book(book_path)
            if book:
                resolved_format = str(getattr(book, "document_format", "") or ("epub" if str(book_path).lower().endswith(".epub") else "pdf")).lower()
                resolved_location = str(getattr(book, "last_location", "") or "")
                try:
                    resolved_page = int(getattr(book, "last_page", 0) or 0)
                except Exception:
                    resolved_page = 0
            elif str(book_path).lower().endswith(".epub"):
                resolved_format = "epub"
        super().__init__(
            filename=os.path.basename(str(book_path or "")),
            last_page=resolved_page,
            filepath=str(book_path or ""),
            parent_view=parent_view,
            style_settings=style_settings,
            document_format=resolved_format,
            last_location=resolved_location,
            object_name="QuickAccessSlotFilled" if book_path and os.path.exists(str(book_path)) else "QuickAccessSlotEmpty",
            empty=not (book_path and os.path.exists(str(book_path))),
            slot_index=slot_index,
        )
        self.setAcceptDrops(True)
        self._quick_access_base_style_sheet = self.styleSheet()
        return
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.view_ref = parent_view
        self.slot_index = slot_index
        self.book_path = book_path
        self.document_format = "pdf"
        self.last_location = ""
        self.last_page = 0
        if self.book_path and hasattr(self.view_ref, "app") and hasattr(self.view_ref.app, "repository"):
            book = self.view_ref.app.repository.get_book(self.book_path)
            if book:
                self.document_format = str(getattr(book, "document_format", "") or ("epub" if str(self.book_path).lower().endswith(".epub") else "pdf")).lower()
                self.last_location = str(getattr(book, "last_location", "") or "")
                try:
                    self.last_page = int(getattr(book, "last_page", 0) or 0)
                except Exception:
                    self.last_page = 0
            elif str(self.book_path).lower().endswith(".epub"):
                self.document_format = "epub"
        # 尺寸与 BookCardWidget 保持一致
        self.setFixedSize(120, 208)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        
        # 启用右键菜单
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self.show_context_menu)
        
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        
        if self.book_path and os.path.exists(self.book_path):
            self.setObjectName("QuickAccessSlotFilled")
            layout.setContentsMargins(10, 10, 10, 10)
            layout.setSpacing(5)
            
            # --- 复用 BookCardWidget 的视觉结构 ---
            filename = os.path.basename(self.book_path or "")

            # 1. 模拟封面 (视觉锚点)
            self.cover_placeholder = QLabel()
            self.cover_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.cover_placeholder.setStyleSheet("background-color: #1e1f22; border-radius: 4px; color: #5c6370; font-size: 18pt; font-weight: bold;")
            first_char = "EPUB" if self.document_format == "epub" else (filename[0].upper() if filename else "?")
            self.cover_placeholder.setText(first_char)
            # 高度保持一致 (136)
            self.cover_placeholder.setFixedHeight(136)
            layout.addWidget(self.cover_placeholder)
            
            # 2. 书名
            # [修改] 限制字数以防止布局侵入封面区域
            display_name = filename
            if len(display_name) > 18:
                display_name = display_name[:17] + "…"
            
            title_lbl = QLabel(display_name)
            title_lbl.setStyleSheet("color: #d1d5db; font-weight: bold; font-size: 8pt; padding-top: 2px;")
            title_lbl.setWordWrap(True)
            # 限制文字高度，避免撑开
            title_lbl.setFixedHeight(35) 
            title_lbl.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
            title_lbl.setToolTip(filename) # 悬停显示完整书名
            layout.addWidget(title_lbl)

            # 3. 进度信息 (新增 - 保持一致性)
            pri = "#4f86f7"
            if hasattr(self.view_ref.app, 'repository'):
                 s = self.view_ref.app.repository.get_style_settings()
                 pri = s.primary_color
            
            page_info = _format_book_reading_position(
                self.document_format,
                self.last_page,
                epub_service=getattr(self.view_ref.app, "epub_service", None) if self.view_ref is not None and hasattr(self.view_ref, "app") else None,
                filepath=self.book_path,
                last_location=self.last_location,
                display_context="card",
            )

            self.progress_lbl = QLabel(page_info)
            self.progress_lbl.setStyleSheet(f"color: {pri}; font-size: 8pt;")
            self.progress_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(self.progress_lbl)
            
            layout.addStretch()

            # 4. 异步加载真实封面 (逻辑完全复用)
            self._trigger_cover_load()
            
        else:
            # 空槽位样式
            self.setStyleSheet("""
                QuickAccessSlotWidget {
                    background-color: rgba(255, 255, 255, 0.02);
                    border: 2px dashed #3c414f;
                    border-radius: 8px;
                }
                QuickAccessSlotWidget:hover {
                    background-color: rgba(255, 255, 255, 0.05);
                    border-color: #5c6370;
                }
            """)
            lbl = QLabel("＋")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet("color: #4b515d; font-weight: bold; font-size: 18pt; background: transparent;")
            layout.addWidget(lbl)
    
    def _trigger_cover_load(self):
        # 确保使用与 BookCardWidget 相同的 Service 和 ThreadPool
        if self.view_ref and hasattr(self.view_ref, 'app'):
            if not self.book_path or not os.path.isfile(self.book_path):
                return
            if hasattr(self.view_ref, "get_cached_cover_bytes"):
                cached = self.view_ref.get_cached_cover_bytes(self.book_path, 300)
                if cached:
                    self._on_cover_loaded(cached)
                    return
            worker = CoverWorker(
                getattr(self.view_ref.app, "pdf_service", None),
                self.book_path,
                document_format=self.document_format,
                epub_service=getattr(self.view_ref.app, "epub_service", None),
            )
            worker.signals.finished.connect(self._on_cover_loaded)
            # 使用 View 的线程池
            if hasattr(self.view_ref, 'scan_thread_pool'):
                self.view_ref.scan_thread_pool.start(worker)

    def _on_cover_loaded(self, data):
        # 逻辑与 BookCardWidget 保持一致
        if data:
            if self.view_ref and hasattr(self.view_ref, "cache_cover_bytes"):
                self.view_ref.cache_cover_bytes(self.book_path, 300, data)
            pix = QPixmap()
            if pix.loadFromData(data):
                self.cover_placeholder.setPixmap(pix)
                self.cover_placeholder.setScaledContents(True)
                self.cover_placeholder.setText("")
                self.cover_placeholder.setStyleSheet("background-color: transparent; border-radius: 4px;")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            view = self.view_ref
            if view is None:
                return
            if self.book_path:
                open_fn = getattr(view, "open_book_from_quick_access", None)
                if callable(open_fn):
                    open_fn(self.book_path)
            else:
                click_fn = getattr(view, "on_quick_access_slot_clicked", None)
                if callable(click_fn):
                    click_fn(self.slot_index)

    @staticmethod
    def _extract_book_path_from_mime(mime) -> str:
        if mime is None:
            return ""

        def _clean_path(raw_path) -> str:
            path = str(raw_path or "").strip()
            if not path or path.startswith("__missing_sync__:"):
                return ""
            return path if os.path.isfile(path) else ""

        try:
            if mime.hasFormat(DraggableBookListWidget.MIME_BOOK_PATH):
                path = bytes(mime.data(DraggableBookListWidget.MIME_BOOK_PATH)).decode("utf-8", errors="ignore")
                clean = _clean_path(path)
                if clean:
                    return clean
        except Exception:
            pass

        try:
            if mime.hasUrls():
                for url in mime.urls():
                    clean = _clean_path(url.toLocalFile())
                    if clean:
                        return clean
        except Exception:
            pass

        try:
            if mime.hasText():
                for line in str(mime.text() or "").splitlines():
                    clean = _clean_path(line)
                    if clean:
                        return clean
        except Exception:
            pass
        return ""

    def _set_quick_access_drop_highlight(self, active: bool):
        if active:
            color = "#4f86f7"
            try:
                color = self.view_ref.app.repository.get_style_settings().primary_color if self.view_ref is not None else color
            except Exception:
                pass
            self.setStyleSheet(
                f"""
                QuickAccessSlotWidget {{
                    background-color: rgba(79, 134, 247, 0.12);
                    border: 2px solid {color};
                    border-radius: 8px;
                }}
                """
            )
            return
        self.setStyleSheet(str(getattr(self, "_quick_access_base_style_sheet", "") or ""))

    def _save_dropped_book_path(self, filepath: str) -> bool:
        path = str(filepath or "").strip()
        if not path or not os.path.isfile(path) or self.slot_index is None:
            return False
        save_fn = getattr(self.view_ref, "save_quick_access_slot", None)
        if not callable(save_fn):
            return False
        repository = getattr(getattr(self.view_ref, "app", None), "repository", None)
        get_book = getattr(repository, "get_book", None)
        if callable(get_book):
            try:
                if get_book(path) is None:
                    return False
            except Exception:
                return False
        save_fn(int(self.slot_index), path)
        return True

    def dragEnterEvent(self, event):
        if self._extract_book_path_from_mime(event.mimeData()):
            self._set_quick_access_drop_highlight(True)
            event.acceptProposedAction()
            return
        event.ignore()

    def dragMoveEvent(self, event):
        if self._extract_book_path_from_mime(event.mimeData()):
            event.acceptProposedAction()
            return
        event.ignore()

    def dragLeaveEvent(self, event):
        self._set_quick_access_drop_highlight(False)
        event.accept()

    def dropEvent(self, event):
        filepath = self._extract_book_path_from_mime(event.mimeData())
        if not filepath:
            self._set_quick_access_drop_highlight(False)
            event.ignore()
            return
        self._set_quick_access_drop_highlight(False)
        if self._save_dropped_book_path(filepath):
            event.acceptProposedAction()
            return
        event.ignore()

    def show_context_menu(self, position):
        view = self.view_ref
        if view is None:
            return
        menu = QMenu()
        if self.book_path:
            action_replace = QAction("替换书籍", self)
            action_replace.triggered.connect(lambda: getattr(view, "on_quick_access_slot_clicked", lambda *_args: None)(self.slot_index))
            menu.addAction(action_replace)
            
            action_clear = QAction("清空槽位", self)
            action_clear.triggered.connect(lambda: getattr(view, "clear_quick_access_slot", lambda *_args: None)(self.slot_index))
            menu.addAction(action_clear)
        else:
            action_add = QAction("添加书籍", self)
            action_add.triggered.connect(lambda: getattr(view, "on_quick_access_slot_clicked", lambda *_args: None)(self.slot_index))
            menu.addAction(action_add)
        menu.exec(QCursor.pos())


class ExamBookImportPickerDialog(QDialog):
    def __init__(
        self,
        repository,
        *,
        current_book_id: str = "",
        selected_book_ids: list[str] | None = None,
        title: str = "导入资料书籍",
        parent=None,
    ):
        super().__init__(parent)
        self.repository = repository
        self.current_book_id = str(current_book_id or "").strip()
        self._initial_selected_ids = {
            str(book_id or "").strip()
            for book_id in list(selected_book_ids or [])
            if str(book_id or "").strip()
        }

        self.setWindowTitle(title)
        self.resize(560, 420)

        layout = QVBoxLayout(self)
        hint = QLabel("选择已有书籍作为资料来源；内容会进入关联书籍检索范围，不会立即填入表单。")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.book_list = QListWidget(self)
        self.book_list.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        layout.addWidget(self.book_list, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._populate_books()

    def _display_title(self, filepath: str, book) -> str:
        custom_title = str(getattr(book, "custom_title", "") or "").strip()
        if custom_title:
            return custom_title
        clean_path = str(filepath or "").strip()
        return os.path.basename(clean_path) if clean_path else str(getattr(book, "book_id", "") or "未命名书籍")

    def _populate_books(self):
        self.book_list.clear()
        get_books_map = getattr(self.repository, "get_books_map", None)
        books_map = get_books_map() if callable(get_books_map) else {}
        rows = []
        for filepath, book in (dict(books_map) if isinstance(books_map, dict) else {}).items():
            book_id = str(getattr(book, "book_id", "") or "").strip()
            if not book_id or book_id == self.current_book_id:
                continue
            title = self._display_title(str(filepath), book)
            rows.append((title, filepath, book_id))
        for title, filepath, book_id in sorted(rows, key=lambda item: item[0].lower()):
            row = QListWidgetItem(title)
            row.setToolTip(str(filepath or ""))
            row.setData(Qt.ItemDataRole.UserRole, book_id)
            self.book_list.addItem(row)
            if book_id in self._initial_selected_ids:
                row.setSelected(True)

    def selected_book_ids(self) -> list[str]:
        selected: list[str] = []
        seen: set[str] = set()
        for item in self.book_list.selectedItems():
            book_id = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
            if not book_id or book_id in seen:
                continue
            seen.add(book_id)
            selected.append(book_id)
        return selected


class ExamProfileDialog(QDialog):
    def __init__(self, book_title: str, parent=None, *, repository=None, current_book_id: str = "", profile=None):
        super().__init__(parent)
        self.repository = repository
        self.current_book_id = str(current_book_id or "").strip()
        self.syllabus_book_ids: list[str] = []
        self.past_paper_book_ids: list[str] = []
        self.profile = profile

        self.setWindowTitle("编辑应试档案" if profile is not None else "创建应试档案")
        self.setMinimumWidth(560)
        self.setSizeGripEnabled(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        form_widget = QWidget(self)
        form = QFormLayout(form_widget)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)

        profile_name = str(getattr(profile, "name", "") or "").strip() if profile is not None else ""
        default_name = profile_name or f"{str(book_title or '').strip() or '教材'} 应试档案"
        self.name_input = QLineEdit(default_name)
        self.summary_input = QPlainTextEdit()
        self.syllabus_input = QPlainTextEdit()
        self.paper_input = QPlainTextEdit()

        for editor in (
            self.summary_input,
            self.syllabus_input,
            self.paper_input,
        ):
            editor.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.summary_input.setFixedHeight(64)
        self.syllabus_input.setFixedHeight(92)
        self.paper_input.setFixedHeight(64)

        self.summary_input.setPlaceholderText("考试名称、考试时间、目标分数、复习侧重点等")
        self.syllabus_input.setPlaceholderText("题型、范围、分值分布可写在同一处；也可从已有书籍导入资料来源")
        self.paper_input.setPlaceholderText("历年真题、样题、老师强调内容或试卷信息；可留空")

        if profile is not None:
            self.summary_input.setPlainText(str(getattr(profile, "exam_summary", "") or "").strip())
            self.syllabus_input.setPlainText(self._combined_syllabus_text(profile))
            self.paper_input.setPlainText(str(getattr(profile, "past_paper_text", "") or "").strip())
            self.syllabus_book_ids = self._clean_book_ids(getattr(profile, "syllabus_book_ids", []) or [])
            self.past_paper_book_ids = self._clean_book_ids(getattr(profile, "past_paper_book_ids", []) or [])

        self.syllabus_import_label = QLabel()
        self.paper_import_label = QLabel()
        syllabus_import_row = self._build_import_row("syllabus")
        paper_import_row = self._build_import_row("paper")
        self._refresh_import_label("syllabus")
        self._refresh_import_label("paper")

        form.addRow("档案名称", self.name_input)
        form.addRow("考试说明", self.summary_input)
        form.addRow("考纲", self.syllabus_input)
        form.addRow("考纲资料", syllabus_import_row)
        form.addRow("真题信息（选填）", self.paper_input)
        form.addRow("真题资料", paper_import_row)
        self.form_scroll = QScrollArea(self)
        self.form_scroll.setWidgetResizable(True)
        self.form_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.form_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.form_scroll.setWidget(form_widget)
        layout.addWidget(self.form_scroll, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._apply_initial_dialog_size()

    def _combined_syllabus_text(self, profile) -> str:
        parts = [str(getattr(profile, "syllabus_text", "") or "").strip()]
        legacy_question = str(getattr(profile, "question_type_text", "") or "").strip()
        legacy_score = str(getattr(profile, "score_distribution_text", "") or "").strip()
        if legacy_question:
            parts.append(f"题型：{legacy_question}")
        if legacy_score:
            parts.append(f"分值分布：{legacy_score}")
        return "\n\n".join(part for part in parts if part)

    def _clean_book_ids(self, values) -> list[str]:
        result: list[str] = []
        seen: set[str] = set()
        for value in list(values or []):
            book_id = str(value or "").strip()
            if not book_id or book_id == self.current_book_id or book_id in seen:
                continue
            seen.add(book_id)
            result.append(book_id)
        return result

    def _apply_initial_dialog_size(self):
        available_heights: list[int] = []
        parent = self.parentWidget()
        if parent is not None:
            parent_height = int(parent.height() or 0)
            if parent_height > 0:
                available_heights.append(max(420, parent_height - 80))
        screen = self.screen()
        if screen is not None:
            available_heights.append(max(420, int(screen.availableGeometry().height() or 0) - 120))
        target_height = min([560, *available_heights]) if available_heights else 520
        target_height = max(420, min(560, int(target_height)))
        self.form_scroll.setMinimumHeight(280)
        self.form_scroll.setMaximumHeight(max(280, target_height - 92))
        self.resize(600, target_height)

    def _build_import_row(self, kind: str) -> QWidget:
        row = QWidget(self)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        label = self.syllabus_import_label if kind == "syllabus" else self.paper_import_label
        label.setWordWrap(True)
        label.setMaximumHeight(42)
        label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        button = QPushButton("从已有书籍导入")
        button.clicked.connect(lambda _checked=False, current_kind=kind: self._select_import_books(current_kind))
        layout.addWidget(label, 1)
        layout.addWidget(button)
        return row

    def _book_title_for_id(self, book_id: str) -> str:
        clean_book_id = str(book_id or "").strip()
        if not clean_book_id or self.repository is None:
            return clean_book_id
        get_books_map = getattr(self.repository, "get_books_map", None)
        books_map = get_books_map() if callable(get_books_map) else {}
        for filepath, book in (dict(books_map) if isinstance(books_map, dict) else {}).items():
            if str(getattr(book, "book_id", "") or "").strip() != clean_book_id:
                continue
            custom_title = str(getattr(book, "custom_title", "") or "").strip()
            return custom_title or os.path.basename(str(filepath or "")) or clean_book_id
        return clean_book_id

    def _refresh_import_label(self, kind: str):
        ids = self.syllabus_book_ids if kind == "syllabus" else self.past_paper_book_ids
        label = self.syllabus_import_label if kind == "syllabus" else self.paper_import_label
        if not ids:
            label.setText("未导入资料书")
            label.setToolTip("")
            return
        titles = [self._book_title_for_id(book_id) for book_id in ids]
        preview = "、".join(titles[:3])
        if len(titles) > 3:
            preview = f"{preview} 等"
        label.setText(f"已导入 {len(titles)} 本：{preview}")
        label.setToolTip("\n".join(titles))

    def _select_import_books(self, kind: str):
        if self.repository is None or not callable(getattr(self.repository, "get_books_map", None)):
            QMessageBox.information(self, "导入资料", "当前书库没有可导入的书籍。")
            return
        selected_ids = self.syllabus_book_ids if kind == "syllabus" else self.past_paper_book_ids
        title = "导入考纲资料" if kind == "syllabus" else "导入真题资料"
        dialog = ExamBookImportPickerDialog(
            self.repository,
            current_book_id=self.current_book_id,
            selected_book_ids=selected_ids,
            title=title,
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if kind == "syllabus":
            self.syllabus_book_ids = dialog.selected_book_ids()
        else:
            self.past_paper_book_ids = dialog.selected_book_ids()
        self._refresh_import_label(kind)

    def payload(self) -> dict:
        return {
            "name": self.name_input.text().strip(),
            "exam_summary": self.summary_input.toPlainText().strip(),
            "syllabus_text": self.syllabus_input.toPlainText().strip(),
            "score_distribution_text": "",
            "question_type_text": "",
            "past_paper_text": self.paper_input.toPlainText().strip(),
            "syllabus_book_ids": list(self.syllabus_book_ids),
            "past_paper_book_ids": list(self.past_paper_book_ids),
        }



class BookshelfView(QWidget):
    AUTO_SYNC_DEBOUNCE_MS = 90 * 1000
    AUTO_SYNC_FALLBACK_MS = 5 * 60 * 1000
    POST_OCR_VECTOR_LABEL = "已加入任务队列中等待 OCR 队列完成后向量化"

    def __init__(self, app_controller):
        super().__init__()
        self.app = app_controller
        self.current_collection_id = "default"

        # [新增] 扫描线程池
        self.scan_thread_pool = QThreadPool()
        self.scan_thread_pool.setMaxThreadCount(2)  # 限制并发数，避免瞬间占用太多IO
        # 防止切换到“全部书籍”时重复提交大量同一书籍扫描任务。
        self._pending_lazy_scans: set[str] = set()
        self._cover_cache: OrderedDict[str, bytes] = OrderedDict()
        self._cover_cache_limit = 400
        self._sync_worker_counter = 0
        self._active_sync_worker: SyncRunWorker | None = None
        self._active_sync_worker_id: int | None = None
        self._manual_sync_feedback_pending = False
        self._active_sync_action_worker: SyncActionWorker | None = None
        self._cloud_state_worker_counter = 0
        self._active_cloud_state_worker: CloudLibraryStateWorker | None = None
        self._active_cloud_state_request_id: int | None = None
        self._last_sync_success_at: datetime.datetime | None = None
        self._last_sync_error_text = ""
        self._last_sync_trigger = ""
        self._pending_auto_sync_reason = ""
        self._missing_sync_books: dict[str, dict] = {}
        self._post_ocr_vector_tasks: OrderedDict[str, tuple[str, str]] = OrderedDict()
        self._dashboard_splitter_slot_signature = None
        self._dashboard_splitter_sizes_initialized = False
        self._dashboard_content_signature = None

        # [新增] 自定义橡皮筋 (用于分割条拖拽视觉反馈)
        self.rubber_band = QFrame(self)
        self.rubber_band.setStyleSheet("background-color: #4f86f7; border: 1px solid rgba(255,255,255,0.2);")
        self.rubber_band.hide()
        # 确保它在最顶层
        self.rubber_band.raise_()

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0) # 确保整体无边距，对齐 Splitter
        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        # [修改] 设置把手宽度为 5px，配合 CSS 背景透明 1px 细线绘制
        # 即使样式层只画 1px，物理抓取区域依然是 5px
        self.splitter.setHandleWidth(5) 
        layout.addWidget(self.splitter)

        # --- 左侧面板: 收纳集树状图 ---
        self.collections_tree = QTreeWidget()
        self.collections_tree.setHeaderHidden(True)
        self.collections_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.collections_tree.customContextMenuRequested.connect(self.show_collection_context_menu)
        self.collections_tree.itemClicked.connect(self.on_collection_selected)
        self.collections_tree.setAcceptDrops(True)
        self.collections_tree.setIndentation(0) # 扁平化设计
        self.collections_tree.setRootIsDecorated(False) # 隐藏展开箭头
        # 侧边栏样式优化: 交给全局 ThemeEngine 处理
        
        self.collections_tree.dragEnterEvent = self.dragEnterEvent
        self.collections_tree.dragMoveEvent = self.dragMoveEvent
        self.collections_tree.dragLeaveEvent = self.dragLeaveEvent
        self.collections_tree.dropEvent = self.dropEvent
        self._current_drop_target_collection_id = None

        # [修改] 左侧容器：包含树状图 + 底部设置按钮
        self.left_panel = QWidget()
        left_layout = QVBoxLayout(self.left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(0)
        
        left_layout.addWidget(self.collections_tree)
        
        # 底部设置区
        self.settings_container = QWidget()
        self.settings_container.setStyleSheet("background-color: #1e1f22; border-top: 1px solid #2b2d31;")
        settings_layout = QHBoxLayout(self.settings_container)
        settings_layout.setContentsMargins(15, 10, 15, 10)
        
        self.btn_sidebar_login = QPushButton("登录")
        self.btn_sidebar_login.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sidebar_login.clicked.connect(self._on_sidebar_login_clicked)
        self.btn_sidebar_login.setToolTip("登录或注册云同步账号")
        self.btn_sidebar_login.setAccessibleName("书架侧边栏账号按钮")
        self.btn_sidebar_login.setMinimumHeight(36)

        self.btn_sidebar_sync = QPushButton("同步")
        self.btn_sidebar_sync.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sidebar_sync.clicked.connect(self.trigger_manual_sync)
        self.btn_sidebar_sync.setToolTip("打开手动同步面板")
        self.btn_sidebar_sync.setAccessibleName("书架侧边栏同步按钮")
        self.btn_sidebar_sync.setMinimumHeight(36)

        settings_layout.addWidget(self.btn_sidebar_login)
        settings_layout.addWidget(self.btn_sidebar_sync)
        left_layout.addWidget(self.settings_container)
        
        # [修复] 设置左侧栏最小宽度，防止切换视图时异常变窄
        self.left_panel.setMinimumWidth(220)

        self.splitter.addWidget(self.left_panel)

        # --- 右侧面板: 书籍列表与工具栏 ---
        self.right_panel = QWidget()
        right_layout = QVBoxLayout(self.right_panel)
        # [修改] 顶部边距减少，与左侧边栏顶部对齐
        right_layout.setContentsMargins(20, 0, 20, 10)
        right_layout.setSpacing(10)

        # =========================================================
        # [Dashboard Layout Optimization]
        # Resizable Split Layout (Active Reading | Quick Access)
        # =========================================================
        self.dashboard_container = QWidget()
        self.dashboard_container.setStyleSheet("background: transparent; margin: 0px; padding: 0px;")
        
        # 使用垂直布局包裹 Splitter，以便以后扩展
        dash_outer_layout = QVBoxLayout(self.dashboard_container)
        dash_outer_layout.setContentsMargins(0, 0, 0, 0)
        
        # [核心变动] 使用 QSplitter 替代 QHBoxLayout
        self.dash_splitter = QSplitter(Qt.Orientation.Horizontal)
        # 与全局样式对应，物理抓取宽度 7px，中心绘制 2px 线
        self.dash_splitter.setHandleWidth(7) 
        # [优化] 禁止实时重绘，仅显示拖拽线 (Rubber Band)
        self.dash_splitter.setOpaqueResize(False)
        # 监听移动以获取松手前的位置
        self.dash_splitter.splitterMoved.connect(self._on_splitter_rubber_band_moved)
        
        # 样式将在 apply_theme 中统一调整
        
        dash_outer_layout.addWidget(self.dash_splitter)

        # --- LEFT: Active Reading (正在阅读) ---
        left_dash_container = QWidget()
        # [重要] 确保左侧容器能响应 Resize
        left_dash_layout = QVBoxLayout(left_dash_container)
        left_dash_layout.setContentsMargins(0, 0, 0, 0)
        left_dash_layout.setSpacing(0)

        # 1. Header (Left)
        l_header = QWidget()
        l_header.setFixedHeight(50)
        l_header_layout = QHBoxLayout(l_header)
        l_header_layout.setContentsMargins(0, 0, 0, 0)
        l_header_layout.setSpacing(10)

        self.dash_accent = QFrame()
        self.dash_accent.setFixedSize(4, 24)
        self.dash_accent.setStyleSheet("background-color: #4f86f7; border-radius: 2px;")
        
        self.dash_label = QLabel("正在阅读 Continue Reading")
        self.dash_label.setStyleSheet("font-weight: 700; font-size: 14pt; color: #d1d5db; background: transparent; font-family: 'Segoe UI', 'Microsoft YaHei', sans-serif;")

        l_header_layout.addWidget(self.dash_accent)
        l_header_layout.addWidget(self.dash_label)
        l_header_layout.addStretch()

        left_dash_layout.addWidget(l_header, 0, Qt.AlignmentFlag.AlignTop)

        # 2. Divider (Left)
        l_divider = QFrame()
        l_divider.setFrameShape(QFrame.Shape.HLine)
        l_divider.setStyleSheet("color: #3c414f; border-top: 1px solid #3c414f;")
        left_dash_layout.addWidget(l_divider)
        left_dash_layout.addSpacing(10)

        # 3. Content (Left: Active Books Cards)
        # 移除 ScrollArea，直接布局
        self.active_content = QWidget()
        self.active_layout = QHBoxLayout(self.active_content)
        self.active_layout.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.active_layout.setContentsMargins(0, 0, 10, 0)
        self.active_layout.setSpacing(15)
        self.active_content.setFixedHeight(218)
        self.active_content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        
        left_dash_layout.addWidget(self.active_content)
        left_dash_layout.addStretch() # Push content up

        self.dash_splitter.addWidget(left_dash_container)

        # --- RIGHT: Quick Access (快速访问) ---
        right_dash_container = QWidget()
        right_dash_layout = QVBoxLayout(right_dash_container)
        right_dash_layout.setContentsMargins(10, 0, 0, 0) # 左侧留一点空隙给 Splitter Handle
        right_dash_layout.setSpacing(0)

        # 1. Header (Right)
        r_header = QWidget()
        r_header.setFixedHeight(50)
        r_header_layout = QHBoxLayout(r_header)
        r_header_layout.setContentsMargins(0, 0, 0, 0)
        r_header_layout.setSpacing(10)

        # Gray accent for standard feel
        self.dash_accent_right = QFrame()
        self.dash_accent_right.setFixedSize(4, 24)
        self.dash_accent_right.setStyleSheet("background-color: #6b7280; border-radius: 2px;") 
        
        self.dash_label_right = QLabel("快速访问 Quick Access")
        self.dash_label_right.setStyleSheet("font-weight: 700; font-size: 14pt; color: #d1d5db; background: transparent; font-family: 'Segoe UI', 'Microsoft YaHei', sans-serif;")

        r_header_layout.addWidget(self.dash_accent_right)
        r_header_layout.addWidget(self.dash_label_right)
        r_header_layout.addStretch()

        right_dash_layout.addWidget(r_header, 0, Qt.AlignmentFlag.AlignTop)

        # 2. Divider (Right)
        r_divider = QFrame()
        r_divider.setFrameShape(QFrame.Shape.HLine)
        r_divider.setStyleSheet("color: #3c414f; border-top: 1px solid #3c414f;")
        right_dash_layout.addWidget(r_divider)
        right_dash_layout.addSpacing(10)

        # 3. Content (Right: Slots)
        # 移除 ScrollArea
        self.quick_content = QWidget()
        self.quick_layout = QHBoxLayout(self.quick_content)
        self.quick_layout.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.quick_layout.setContentsMargins(0, 0, 10, 0)
        self.quick_layout.setSpacing(15)
        self.quick_content.setFixedHeight(218)
        self.quick_content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        right_dash_layout.addWidget(self.quick_content)
        right_dash_layout.addStretch()

        self.dash_splitter.addWidget(right_dash_container)
        
        # 初始比例: 1:1
        self.dash_splitter.setStretchFactor(0, 1)
        self.dash_splitter.setStretchFactor(1, 1)

        right_layout.addWidget(self.dashboard_container)
        # [修改] 减少间距 (15 -> 5)
        right_layout.addSpacing(5)

        # =========================================================
        # [区域 2 & 3] 整合工具栏与列表头 -> 书库控制区
        # =========================================================

        controls_layout = QHBoxLayout()
        controls_layout.setContentsMargins(0, 0, 0, 10) # 底部增加留白
        
        # 列表标题作为左侧锚点
        self.list_label = QLabel("书库列表 Library")
        # [优化] 增大字体，增加字重，使用更现代的 sans-serif 字体栈
        self.list_label.setStyleSheet("""
            font-size: 18px; 
            font-weight: 700; 
            font-family: 'Segoe UI', 'Microsoft YaHei', sans-serif;
            color: #d1d5db;
        """)
        controls_layout.addWidget(self.list_label)

        controls_layout.addSpacing(25)

        # 搜索框 (紧跟标题，作为属性)
        self.search_bar = QLineEdit()
        self.search_bar.setPlaceholderText("🔍 搜索...")
        self.search_bar.setFixedWidth(240) # 稍微加宽
        self.search_bar.textChanged.connect(self.filter_books)
        controls_layout.addWidget(self.search_bar)
        
        # [新增] 排序功能
        controls_layout.addSpacing(15)
        
        # [新增] 说明标签
        sort_label = QLabel("排序方式:")
        sort_label.setStyleSheet("color: #8a919f; font-size: 13px; font-weight: 500;")
        controls_layout.addWidget(sort_label)
        controls_layout.addSpacing(5)

        # 1. 排序字段选择
        self.sort_combo = ForcedArrowComboBox()
        self.sort_combo.addItems(["书籍名称", "导入时间", "最近访问", "打开次数", "OCR状态"])
        # Map Display Text -> Internal Key
        self._sort_map_rev = {
            "书籍名称": "filename", "导入时间": "import_time", 
            "最近访问": "last_accessed", "打开次数": "open_count", 
            "OCR状态": "ocr_status"
        }
        self.sort_combo.currentIndexChanged.connect(self.on_sort_changed)
        self.sort_combo.setEditable(False)
        self.sort_combo.setProperty("slicead.no_arrow_border", True)
        # [修改] 移除固定宽度，自适应内容
        self.sort_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        # [修改] 移除局部样式，恢复全局主题样式（带边框）
        
        # 将下拉框和排序按钮放入紧凑布局
        sort_layout = QHBoxLayout()
        sort_layout.setSpacing(2) # 紧靠
        sort_layout.setContentsMargins(0,0,0,0)
        
        sort_layout.addWidget(self.sort_combo)
        
        # 2. 升降序切换
        self.sort_order_btn = QToolButton()
        self.sort_order_btn.setToolTip("切换升序/降序")
        self.sort_order_btn.clicked.connect(self.toggle_sort_order)
        self.sort_order_btn.setFixedSize(30, 30)
        self.sort_order_btn.setIconSize(QSize(18, 18))
        self.sort_order_btn.setStyleSheet("QToolButton { border: none; background: transparent; } QToolButton:hover { background: rgba(255,255,255,0.06); border-radius: 6px; }")
        self._update_sort_order_icon(False)
        
        sort_layout.addWidget(self.sort_order_btn)
        controls_layout.addLayout(sort_layout)

        controls_layout.addStretch()

        # [变动] 移除图例说明 
        # (legend_layout codes removed)

        # 同步转圈指示（显示在导入按钮左侧）
        self._sync_spinner_frames = ["◐", "◓", "◑", "◒"]
        self._sync_spinner_index = 0
        self._sync_spinner_timer = QTimer(self)
        self._sync_spinner_timer.setInterval(120)
        self._sync_spinner_timer.timeout.connect(self._on_sync_spinner_tick)

        self._sync_hint_timer = QTimer(self)
        self._sync_hint_timer.setSingleShot(True)
        self._sync_hint_timer.timeout.connect(self._hide_toolbar_sync_hint)

        self.sync_toolbar_spinner = QLabel(self._sync_spinner_frames[0])
        self.sync_toolbar_spinner.setVisible(False)
        self.sync_toolbar_spinner.setStyleSheet("color: #4f86f7; font-size: 14px; font-weight: 700;")
        self.sync_toolbar_spinner.setFixedWidth(16)
        controls_layout.addWidget(self.sync_toolbar_spinner)

        self.sync_toolbar_hint = QLabel("")
        self.sync_toolbar_hint.setVisible(False)
        self.sync_toolbar_hint.setStyleSheet("color: #8a919f; font-size: 12px; font-weight: 600;")
        controls_layout.addWidget(self.sync_toolbar_hint)

        self.sync_toolbar_status = QLabel("")
        self.sync_toolbar_status.setMinimumWidth(132)
        self.sync_toolbar_status.setMaximumWidth(220)
        self.sync_toolbar_status.setStyleSheet("color: #8a919f; font-size: 12px; font-weight: 600;")
        controls_layout.addWidget(self.sync_toolbar_status)
        controls_layout.addSpacing(8)
        
        # 导入按钮 (图标化或更紧凑)
        self.btn_open_new = QPushButton("＋ 导入") 
        self.btn_open_new.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_new.clicked.connect(self.open_new_book)
        # 简约样式
        self.btn_open_new.setStyleSheet("""
            QPushButton {
                background-color: transparent; 
                color: #8a919f; 
                font-weight: bold; 
                font-size: 13px;
                border: 1px solid #3c414f;
                border-radius: 4px; 
                padding: 4px 12px;
            }
            QPushButton:hover { 
                background-color: rgba(255, 255, 255, 0.05); 
                color: #d1d5db;
                border-color: #5c6370;
            }
        """)
        
        controls_layout.addWidget(self.btn_open_new)

        self.lbl_sync_status = QLabel("同步状态: Idle")
        self.lbl_sync_status.setStyleSheet("color: #8a919f; font-size: 12px; font-weight: 600;")
        # 同步状态展示已迁移到同步窗口；保留该标签用于状态缓存与测试兼容。
        self.lbl_sync_status.hide()

        self.btn_header_settings = QToolButton()
        self.btn_header_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_header_settings.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_header_settings.setToolTip("设置")
        self.btn_header_settings.setAccessibleName("书架设置")
        self.btn_header_settings.setFixedSize(34, 34)
        settings_icon_path = get_resource_path("assets/setting.svg")
        if settings_icon_path and os.path.exists(settings_icon_path):
            style_settings = self.app.repository.get_style_settings()
            self.btn_header_settings.setIcon(_load_tinted_svg_icon(settings_icon_path, _invert_secondary_icon_color(style_settings), size=18))
            self.btn_header_settings.setIconSize(QSize(18, 18))
        self.btn_header_settings.clicked.connect(self.open_settings)
        self.btn_header_settings.setStyleSheet("""
            QToolButton {
                background-color: transparent;
                border: 1px solid #3c414f;
                border-radius: 4px;
                padding: 4px;
            }
            QToolButton:hover {
                background-color: rgba(255, 255, 255, 0.05);
                border-color: #5c6370;
            }
        """)
        controls_layout.addWidget(self.btn_header_settings)
        
        right_layout.addLayout(controls_layout)

        # [新增] 任务进度条区域 (默认隐藏)
        self.progress_container = QWidget()
        self.progress_container.setVisible(False)
        prog_layout = QHBoxLayout(self.progress_container)
        prog_layout.setContentsMargins(5, 0, 0, 5)
        
        # 简单使用一个文本标签，后续可加 Spinner
        self.ocr_label = QLabel("正在处理...")
        self.ocr_label.setStyleSheet("color: #4f86f7; font-weight: bold; font-size: 12px;")
        
        prog_layout.addWidget(QLabel("⏳")) # 简单的 Emoji Loading
        prog_layout.addWidget(self.ocr_label)
        prog_layout.addStretch()
        
        right_layout.addWidget(self.progress_container)

        # 书籍列表
        self.book_list = DraggableBookListWidget(self, self.right_panel)
        self.book_list.itemDoubleClicked.connect(self.on_book_double_clicked)
        self.book_list.setDragEnabled(True)
        self.book_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection) # 暂限单选拖拽
        self.book_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.book_list.customContextMenuRequested.connect(self.show_book_context_menu)
        self.book_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        
        right_layout.addWidget(self.book_list)

        self.splitter.addWidget(self.right_panel)
        
        # [修复] 优化 Splitter 行为：左侧固定最小宽度且不可折叠，右侧占据剩余空间
        self.splitter.setCollapsible(0, False)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([220, 580])

        # --- 绑定全局 OCR 信号 ---
        ocr_service = getattr(self.app, 'ocr_service', None)
        if ocr_service is not None:
            # 进度显示已移至 OcrStatusWidget (TitleBar)
            ocr_service.finished.connect(self.on_ocr_finished)
            # 新增：绑定警告信号
            ocr_service.warning.connect(self.on_ocr_warning)

        rag_service = getattr(self.app, 'rag_service', None)
        if rag_service is not None:
            rag_service.finished.connect(self.on_rag_finished)

        # 初始化样式
        self.apply_theme()
        
        # [新增] 应用已保存的排序设置
        self._apply_saved_sort_settings()

        # 应用快捷键（从设置读取）
        self.apply_shortcuts()
        self._init_sync_bindings()
        set_dirty_callback = getattr(self.app.repository, "set_sync_dirty_callback", None)
        if callable(set_dirty_callback):
            set_dirty_callback(self._on_repository_sync_dirty)

    def _init_sync_bindings(self):
        sync_service = getattr(self.app, "sync_service", None)
        if sync_service is None:
            if hasattr(self, "btn_sidebar_sync"):
                self.btn_sidebar_sync.setEnabled(False)
            if hasattr(self, "lbl_sync_status"):
                self.lbl_sync_status.setText("同步状态: 不可用")
            self._update_toolbar_sync_status("云同步不可用")
            return

        sync_service.syncStarted.connect(self._on_sync_started)
        sync_service.syncStatusChanged.connect(self._on_sync_status_changed)
        sync_service.syncFinished.connect(self._on_sync_finished)
        sync_service.syncConflict.connect(self._on_sync_conflict)
        sync_service.syncAuthFailed.connect(self._on_sync_auth_failed)

        self._auto_sync_timer = QTimer(self)
        self._auto_sync_timer.setInterval(self.AUTO_SYNC_FALLBACK_MS)
        self._auto_sync_timer.timeout.connect(lambda: self._trigger_auto_sync("auto_fallback"))
        self._auto_sync_timer.stop()

        self._auto_sync_debounce_timer = QTimer(self)
        self._auto_sync_debounce_timer.setSingleShot(True)
        self._auto_sync_debounce_timer.setInterval(self.AUTO_SYNC_DEBOUNCE_MS)
        self._auto_sync_debounce_timer.timeout.connect(lambda: self._trigger_auto_sync("auto_dirty"))
        self._auto_sync_debounce_timer.stop()
        self._update_sync_entry_buttons()
        self._refresh_auto_sync_runtime_state(trigger_now=True)

    def _is_remote_sync_enabled(self) -> bool:
        sync_service = getattr(self.app, "sync_service", None)
        adapter = getattr(sync_service, "adapter", None)
        if not isinstance(adapter, HttpSyncBackendAdapter):
            return False
        return self._is_sync_account_logged_in()

    def _is_sync_account_logged_in(self) -> bool:
        username = ""
        if hasattr(self.app, "get_sync_account_username"):
            username = str(self.app.get_sync_account_username() or "").strip()

        token = str(os.environ.get("SYNC_SERVER_TOKEN", "")).strip()
        if not token and hasattr(self.app, "repository"):
            persisted = self.app.repository.get_sync_account_settings()
            token = str(getattr(persisted, "session_token", "")).strip()

        return bool(username and token)

    def _has_pending_sync_changes(self) -> bool:
        sync_service = getattr(self.app, "sync_service", None)
        if sync_service is not None and hasattr(sync_service, "has_pending_changes"):
            try:
                return bool(sync_service.has_pending_changes())
            except Exception:
                pass
        try:
            return bool(self.app.repository.get_pending_sync_states())
        except Exception:
            return False

    def _get_auto_sync_enabled(self) -> bool:
        try:
            settings = self.app.repository.get_style_settings()
            return bool(getattr(settings, "auto_sync_enabled", False))
        except Exception:
            return False

    def _set_auto_sync_enabled(self, enabled: bool, trigger_now: bool = False):
        try:
            settings = self.app.repository.get_style_settings()
            settings.auto_sync_enabled = bool(enabled)
            self.app.repository.save_style_settings(settings)
        except Exception as exc:
            self._last_sync_error_text = str(exc)
            self._update_toolbar_sync_status("同步设置保存失败")
            return
        self._refresh_auto_sync_runtime_state(trigger_now=bool(trigger_now and enabled))

    def _refresh_auto_sync_runtime_state(self, trigger_now: bool = False):
        enabled = self._get_auto_sync_enabled()
        remote_enabled = self._is_remote_sync_enabled()
        timer = getattr(self, "_auto_sync_timer", None)
        if timer is not None:
            if enabled and remote_enabled:
                if not timer.isActive():
                    timer.start()
                if trigger_now:
                    QTimer.singleShot(0, lambda: self._trigger_auto_sync("auto_startup"))
                elif self._has_pending_sync_changes():
                    self.schedule_auto_sync_if_dirty("pending")
            elif timer.isActive():
                timer.stop()
        debounce_timer = getattr(self, "_auto_sync_debounce_timer", None)
        if debounce_timer is not None and (not (enabled and remote_enabled)) and debounce_timer.isActive():
            debounce_timer.stop()
        self._update_toolbar_sync_status()

    def schedule_auto_sync_if_dirty(self, reason: str = "dirty"):
        if not self._get_auto_sync_enabled() or not self._is_remote_sync_enabled():
            self._update_toolbar_sync_status()
            return
        if not self._has_pending_sync_changes():
            return
        self._pending_auto_sync_reason = str(reason or "dirty")
        timer = getattr(self, "_auto_sync_debounce_timer", None)
        if timer is not None:
            timer.start(self.AUTO_SYNC_DEBOUNCE_MS)
        self._update_toolbar_sync_status()

    def _on_repository_sync_dirty(self, _fields=None):
        QTimer.singleShot(0, lambda: self.schedule_auto_sync_if_dirty("local_change"))

    def flush_auto_sync_if_dirty(self, reason: str = "exit"):
        if not self._get_auto_sync_enabled() or not self._is_remote_sync_enabled():
            return False
        if not self._has_pending_sync_changes():
            return False
        timer = getattr(self, "_auto_sync_debounce_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        sync_service = getattr(self.app, "sync_service", None)
        flush_fn = getattr(sync_service, "flush_before_exit", None)
        if callable(flush_fn):
            return bool(flush_fn())
        try:
            self.app.repository.save()
        except Exception:
            return False
        return True

    def _trigger_auto_sync(self, trigger: str = "auto"):
        sync_service = getattr(self.app, "sync_service", None)
        if sync_service is None:
            self._update_toolbar_sync_status()
            return
        if not self._is_remote_sync_enabled():
            self._update_toolbar_sync_status()
            return
        if sync_service.is_sync_running():
            return
        if str(trigger or "") == "auto_dirty" and not self._has_pending_sync_changes():
            self._update_toolbar_sync_status()
            return
        self._start_sync_worker(trigger=str(trigger or "auto"), manual_feedback=False)

    def _start_sync_worker(self, trigger: str, manual_feedback: bool) -> bool:
        sync_service = getattr(self.app, "sync_service", None)
        if sync_service is None:
            return False
        if self._active_sync_worker is not None:
            return False
        if sync_service.is_sync_running():
            return False

        self._sync_worker_counter += 1
        worker_id = int(self._sync_worker_counter)
        worker = SyncRunWorker(worker_id=worker_id, trigger=trigger, run_sync=sync_service.sync_now)
        worker.setAutoDelete(False)
        worker.signals.completed.connect(self._on_sync_worker_completed)

        self._active_sync_worker = worker
        self._active_sync_worker_id = worker_id
        self._manual_sync_feedback_pending = bool(manual_feedback)
        self._last_sync_trigger = str(trigger or "")
        self._last_sync_error_text = ""

        if hasattr(self, "btn_sidebar_sync"):
            self.btn_sidebar_sync.setEnabled(False)
        self._update_toolbar_sync_status("正在同步...")

        self.scan_thread_pool.start(worker)
        return True

    def _on_sync_worker_completed(self, worker_id: int, trigger: str, success: bool, error_text: str):
        if self._active_sync_worker_id == int(worker_id):
            self._active_sync_worker = None
            self._active_sync_worker_id = None

        if error_text:
            if hasattr(self, "btn_sidebar_sync"):
                self.btn_sidebar_sync.setEnabled(True)
            if hasattr(self, "lbl_sync_status"):
                self.lbl_sync_status.setText(f"同步状态: 异常 - {error_text}")
            self._last_sync_error_text = str(error_text)
            self._update_toolbar_sync_status("同步失败，点击同步查看")
            if str(trigger or "") == "manual":
                self._manual_sync_feedback_pending = False
                QMessageBox.warning(self, "同步失败", f"同步流程异常: {error_text}")
        elif not success:
            self._last_sync_error_text = "同步失败"
            self._update_toolbar_sync_status("同步失败，点击同步查看")

    def _open_sync_account_dialog(self) -> bool:
        if SyncAccountDialog is None:
            return False  # 公开版不支持同步账户
        dlg = SyncAccountDialog(self.app, self)
        try:
            accepted = bool(dlg.exec())
        except Exception as exc:
            accepted = False
            if hasattr(self, "lbl_sync_status"):
                self.lbl_sync_status.setText(f"同步状态: 异常 - 登录流程中断: {exc}")

        if accepted and hasattr(self, "lbl_sync_status"):
            self.lbl_sync_status.setText("同步状态: 登录成功")

        if accepted and hasattr(self.app, "consume_post_login_profile_context"):
            try:
                context = self.app.consume_post_login_profile_context()
            except Exception:
                context = None
            if isinstance(context, dict):
                self._handle_post_login_profile_context(context)

        self._update_sync_entry_buttons()
        self._refresh_auto_sync_runtime_state(trigger_now=bool(accepted))
        return accepted

    def _handle_post_login_profile_context(self, context: dict):
        source_profile_id = str(context.get("source_profile_id", "") or "").strip() or "__guest__"
        source_summary = context.get("source_summary", {}) if isinstance(context, dict) else {}

        books_count = int(source_summary.get("books_count", 0) or 0) if isinstance(source_summary, dict) else 0
        bookmarks_count = int(source_summary.get("bookmarks_count", 0) or 0) if isinstance(source_summary, dict) else 0

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("检测到未登录本地数据")
        box.setText(
            (
                f"本地身份 {source_profile_id} 下存在未登录数据（书籍 {books_count} 本，书签 {bookmarks_count} 条）。\n"
                "请选择登录后的处理方式："
            )
        )

        btn_merge = box.addButton("合并到当前账号（冲突云端优先）", QMessageBox.ButtonRole.AcceptRole)
        btn_isolate = box.addButton("保持隔离（暂不处理）", QMessageBox.ButtonRole.RejectRole)
        btn_download = box.addButton("载入云端（覆盖当前本地）", QMessageBox.ButtonRole.DestructiveRole)
        box.exec()

        clicked = box.clickedButton()
        if clicked is btn_merge:
            if hasattr(self.app, "merge_profile_into_current_profile"):
                ok, message = self.app.merge_profile_into_current_profile(source_profile_id)
                if ok:
                    if hasattr(self, "lbl_sync_status"):
                        self.lbl_sync_status.setText(f"同步状态: {message}")
                    self.refresh()
                else:
                    QMessageBox.warning(self, "数据合并失败", message)
            return

        if clicked is btn_download:
            sync_service = getattr(self.app, "sync_service", None)
            if sync_service is not None:
                has_risk, risk_message = sync_service.check_preflight_risk("download", self._default_sync_scope())
                if has_risk:
                    QMessageBox.warning(
                        self,
                        "已阻止自动载入",
                        f"检测到本地未上传更改，已阻止自动载入云端。\n\n{risk_message}",
                    )
                    if hasattr(self, "lbl_sync_status"):
                        self.lbl_sync_status.setText("同步状态: 已阻止自动载入，请先处理本地未上传更改")
                    return
            self._start_sync_action_worker("download", self._default_sync_scope())
            return

        if clicked is btn_isolate and hasattr(self, "lbl_sync_status"):
            self.lbl_sync_status.setText("同步状态: 已保持本地身份隔离，未自动合并")

    def _on_sidebar_login_clicked(self):
        username = ""
        if hasattr(self.app, "get_sync_account_username"):
            username = str(self.app.get_sync_account_username() or "").strip()

        if not username:
            self._open_sync_account_dialog()
            return

        menu = QMenu(self)
        action_change_password = QAction("修改密码", self)
        action_change_password.triggered.connect(self._open_change_password_dialog)
        menu.addAction(action_change_password)

        action_subscription = QAction("订阅与会员", self)
        action_subscription.triggered.connect(self._open_subscription_page)
        menu.addAction(action_subscription)

        action_about = QAction("关于 Slicead", self)
        action_about.triggered.connect(self._open_about_dialog)
        menu.addAction(action_about)

        action_switch = QAction("切换账号", self)
        action_switch.triggered.connect(self._open_sync_account_dialog)
        menu.addAction(action_switch)

        action_logout = QAction("退出登录", self)
        action_logout.triggered.connect(self._logout_sync_account)
        menu.addAction(action_logout)

        menu_size = menu.sizeHint()
        popup_pos = self.btn_sidebar_login.mapToGlobal(
            self.btn_sidebar_login.rect().topLeft() - QPoint(0, menu_size.height())
        )
        menu.exec(popup_pos)

    def _open_about_dialog(self) -> bool:
        dlg = AboutSliceadDialog(self.app, self)
        dlg.exec()
        return True

    def _open_subscription_page(self) -> bool:
        opener = getattr(self.app, "open_subscription_page", None)
        if not callable(opener):
            QMessageBox.warning(self, "订阅与会员", "当前版本不支持打开订阅页面。")
            return False
        opened = bool(opener())
        if not opened:
            QMessageBox.warning(self, "订阅与会员", "无法打开订阅页面，请检查系统浏览器设置。")
        return opened

    def _open_change_password_dialog(self) -> bool:
        if SyncAccountDialog is None:
            return False  # 公开版不支持修改密码
        dlg = SyncAccountDialog(self.app, self, initial_mode="change_password")
        try:
            accepted = bool(dlg.exec())
        except Exception as exc:
            accepted = False
            if hasattr(self, "lbl_sync_status"):
                self.lbl_sync_status.setText(f"同步状态: 异常 - 修改密码流程中断: {exc}")

        if accepted and hasattr(self, "lbl_sync_status"):
            self.lbl_sync_status.setText("同步状态: 密码已更新")
        return accepted

    def _update_sync_entry_buttons(self):
        username = ""
        if hasattr(self.app, "get_sync_account_username"):
            username = str(self.app.get_sync_account_username() or "").strip()

        if hasattr(self, "btn_sidebar_login"):
            if username:
                status = {}
                if hasattr(self.app, "get_sync_account_membership_status"):
                    try:
                        status = self.app.get_sync_account_membership_status()
                    except Exception:
                        status = {}
                suffix = " · 会员" if bool(status.get("is_member", False)) else ""
                self.btn_sidebar_login.setText(f"账号: {username}{suffix}")
            else:
                self.btn_sidebar_login.setText("登录")
        self._update_toolbar_sync_status()

    def _logout_sync_account(self):
        if not hasattr(self.app, "logout_sync_account"):
            QMessageBox.warning(self, "账号退出", "当前版本不支持退出登录")
            return

        ok, message = self.app.logout_sync_account()
        if ok:
            if hasattr(self, "lbl_sync_status"):
                self.lbl_sync_status.setText(f"同步状态: {message}")
            if hasattr(self, "_auto_sync_timer") and self._auto_sync_timer.isActive():
                self._auto_sync_timer.stop()
            self.current_collection_id = "default"
            self._update_sync_entry_buttons()
            self._refresh_auto_sync_runtime_state(trigger_now=False)
            self.refresh()
            return
        QMessageBox.warning(self, "账号退出失败", message)

    def trigger_manual_sync(self):
        if not self._is_remote_sync_enabled():
            opened = self._open_sync_account_dialog()
            if not opened:
                return
            if not self._is_remote_sync_enabled():
                QMessageBox.warning(self, "同步不可用", "当前仍未登录到云同步服务。")
                return

        sync_service = getattr(self.app, "sync_service", None)
        if sync_service is None:
            QMessageBox.warning(self, "同步不可用", "当前运行环境未初始化同步服务。")
            return

        if self._active_sync_action_worker is not None:
            QMessageBox.information(self, "同步进行中", "已有同步任务在执行，请稍候。")
            return

        membership_status = {}
        if hasattr(self.app, "get_sync_account_membership_status"):
            try:
                membership_status = self.app.get_sync_account_membership_status()
            except Exception:
                membership_status = {}

        dlg = SyncPanelDialog(
            self,
            initial_status_text=self.lbl_sync_status.text() if hasattr(self, "lbl_sync_status") else "同步状态: Idle",
            existing_book_paths=list(self.app.repository.get_books_map().keys()),
            missing_book_entries=self.app.repository.get_missing_book_sync_entries(),
            initial_auto_sync_enabled=self._get_auto_sync_enabled(),
            cloud_local_books=self._build_cloud_local_book_items(),
            cloud_remote_books=[],
            cloud_used_bytes=0,
            cloud_quota_bytes=int(membership_status.get("cloud_quota_bytes", 100 * 1024 * 1024) or (100 * 1024 * 1024)),
            cloud_status_text="正在加载云书库...",
            cloud_membership_status=str(membership_status.get("membership_status", "free") or "free"),
            cloud_is_member=bool(membership_status.get("is_member", False)),
        )
        auto_sync_signal = getattr(dlg, "autoSyncToggled", None)
        if auto_sync_signal is not None:
            auto_sync_signal.connect(lambda enabled: self._set_auto_sync_enabled(bool(enabled), trigger_now=bool(enabled)))
        self._start_cloud_library_state_worker(dlg)
        if not dlg.exec():
            return

        if bool(getattr(dlg, "auto_sync_changed", False)):
            self._set_auto_sync_enabled(
                bool(getattr(dlg, "auto_sync_enabled", False)),
                trigger_now=bool(getattr(dlg, "auto_sync_enabled", False)),
            )

        selected_action = str(getattr(dlg, "selected_action", "")).strip().lower()
        if selected_action in {"import_local_missing", "import_local_all"}:
            payload = dlg.build_local_import_payload()
            only_missing = selected_action == "import_local_missing"
            self._import_local_scan_payload(payload, only_missing=only_missing)
            return
        if selected_action in {"cloud_upload", "cloud_download"}:
            payload = dlg.build_cloud_library_payload()
            self._start_cloud_library_worker(selected_action, payload)
            return

        if selected_action in {"sync", "incremental", "manual_sync"}:
            if not self._start_sync_worker(trigger="manual", manual_feedback=True):
                QMessageBox.information(self, "同步进行中", "已有同步任务在执行，请稍候。")
            return

        selected_scope = dlg.build_scope()
        if selected_action == "upload":
            self._start_sync_action_worker("upload", selected_scope)
            return
        if selected_action == "download":
            self._start_sync_action_worker("download", selected_scope)
            return

        QMessageBox.information(self, "同步取消", "未执行上传或载入操作。")

    def _build_cloud_local_book_items(self) -> list[dict]:
        items: list[dict] = []
        for filepath, book in self.app.repository.get_books_map().items():
            clean_path = str(filepath or "").strip()
            if not clean_path or not os.path.isfile(clean_path):
                continue
            try:
                byte_size = int(os.path.getsize(clean_path))
            except Exception:
                byte_size = int(getattr(book, "file_size", 0) or 0)
            custom_title = str(getattr(book, "custom_title", "") or "").strip()
            filename = os.path.basename(clean_path)
            items.append(
                {
                    "filepath": clean_path,
                    "book_id": str(self.app.repository.filepath_to_book_id(clean_path) or getattr(book, "book_id", "") or ""),
                    "filename": filename,
                    "title": custom_title or filename,
                    "document_format": str(getattr(book, "document_format", "") or self.app.repository.infer_document_format(clean_path)),
                    "byte_size": max(0, byte_size),
                }
            )
        items.sort(key=lambda item: str(item.get("title", "")).lower())
        return items

    def _start_cloud_library_state_worker(self, dialog):
        if dialog is None or not hasattr(dialog, "update_cloud_library_state"):
            return

        self._cloud_state_worker_counter += 1
        request_id = int(self._cloud_state_worker_counter)
        setattr(dialog, "_cloud_state_dialog_closed", False)
        finished_signal = getattr(dialog, "finished", None)
        if finished_signal is not None:
            finished_signal.connect(lambda *_args, _dialog=dialog: setattr(_dialog, "_cloud_state_dialog_closed", True))

        worker = CloudLibraryStateWorker(request_id=request_id, load_state=self._load_cloud_library_state)
        worker.setAutoDelete(False)
        worker.signals.completed.connect(
            lambda loaded_request_id, state, _dialog=dialog: self._on_cloud_library_state_loaded(
                loaded_request_id,
                _dialog,
                state,
            )
        )
        self._active_cloud_state_worker = worker
        self._active_cloud_state_request_id = request_id
        self.scan_thread_pool.start(worker)

    def _on_cloud_library_state_loaded(self, request_id: int, dialog, state: dict):
        if self._active_cloud_state_request_id == int(request_id):
            self._active_cloud_state_worker = None
            self._active_cloud_state_request_id = None

        if dialog is None or bool(getattr(dialog, "_cloud_state_dialog_closed", False)):
            return
        update = getattr(dialog, "update_cloud_library_state", None)
        if update is None:
            return
        cloud_state = state if isinstance(state, dict) else {}
        update(
            remote_books=list(cloud_state.get("items", []) or []),
            used_bytes=int(cloud_state.get("used_bytes", 0) or 0),
            quota_bytes=int(cloud_state.get("quota_bytes", 100 * 1024 * 1024) or (100 * 1024 * 1024)),
            status_text=str(cloud_state.get("message", "") or ""),
            membership_status=str(cloud_state.get("membership_status", "free") or "free"),
            is_member=bool(cloud_state.get("is_member", False)),
        )

    def _load_cloud_library_state(self) -> dict:
        sync_service = getattr(self.app, "sync_service", None)
        if sync_service is None or not hasattr(sync_service, "list_cloud_books"):
            return {
                "items": [],
                "used_bytes": 0,
                "quota_bytes": 100 * 1024 * 1024,
                "membership_status": "free",
                "is_member": False,
                "message": "当前同步服务不支持云书库",
            }
        try:
            data = sync_service.list_cloud_books()
            return data if isinstance(data, dict) else {}
        except Exception as exc:
            return {
                "items": [],
                "used_bytes": 0,
                "quota_bytes": 100 * 1024 * 1024,
                "membership_status": "free",
                "is_member": False,
                "message": f"读取云书库失败: {exc}",
            }

    def _import_local_scan_payload(self, payload: dict, only_missing: bool = False):
        missing_files = list(payload.get("missing_files", []) or [])
        new_files = list(payload.get("new_files", []) or [])
        vector_dirs = list(payload.get("vector_dirs", []) or [])
        target_paths = missing_files if only_missing else [*missing_files, *new_files]

        if not target_paths and not vector_dirs:
            QMessageBox.information(self, "无可导入文件", "扫描结果中没有可处理的书籍文件。")
            return

        added_count = 0
        duplicate_count = 0
        migrated_count = 0
        restored_cloud_vector_count = 0

        cloud_vector_by_filename: dict[str, dict] = {}
        for _book_id, missing_payload in self.app.repository.get_missing_book_sync_entries().items():
            if not isinstance(missing_payload, dict):
                continue
            archive = missing_payload.get("book.vector_archive")
            filename = str(missing_payload.get("book.filename", "") or "").strip().lower()
            if filename and isinstance(archive, dict):
                cloud_vector_by_filename.setdefault(filename, archive)

        def _restore_cloud_vector_if_available(filepath: str):
            nonlocal restored_cloud_vector_count
            filename = os.path.basename(str(filepath or "")).strip().lower()
            archive = cloud_vector_by_filename.get(filename)
            rag_service = getattr(self.app, "rag_service", None)
            if not archive or rag_service is None or not hasattr(rag_service, "import_book_index_archive"):
                return
            try:
                if rag_service.import_book_index_archive(filepath, archive):
                    restored_cloud_vector_count += 1
            except Exception as exc:
                QMessageBox.warning(self, "向量库恢复失败", f"恢复云端向量库时出错: {exc}")

        for raw_path in target_paths:
            filepath = str(raw_path or "").strip()
            if not filepath:
                continue

            if self.app.repository.migrate_book_path_for_import(filepath, save_immediately=False):
                migrated_count += 1
                _restore_cloud_vector_if_available(filepath)
                continue

            if self.app.repository.get_book(filepath):
                self.app.repository.bind_missing_book_sync_entry_for_filepath(filepath, save_immediately=False)
                duplicate_count += 1
                _restore_cloud_vector_if_available(filepath)
                continue

            document_format = "epub" if os.path.splitext(str(filepath))[1].lower() == ".epub" else "pdf"
            self.app.repository.upsert_book(filepath, last_page=0, document_format=document_format)
            added_count += 1
            _restore_cloud_vector_if_available(filepath)

        vector_imported = 0
        vector_skipped = 0
        if vector_dirs:
            rag_service = getattr(self.app, "rag_service", None)
            if rag_service is not None and hasattr(rag_service, "import_existing_vector_libraries"):
                try:
                    result = rag_service.import_existing_vector_libraries(vector_dirs)
                    if isinstance(result, dict):
                        vector_imported = len(result.get("imported", []) or [])
                        vector_skipped = len(result.get("skipped", []) or [])
                except Exception as exc:
                    QMessageBox.warning(self, "向量库导入失败", f"导入已有向量库时出错: {exc}")
            else:
                vector_skipped = len(vector_dirs)

        self.refresh()
        if vector_dirs and hasattr(self, "lbl_sync_status"):
            self.lbl_sync_status.setText(f"向量库导入 {vector_imported} 个，跳过 {vector_skipped} 个")
        elif restored_cloud_vector_count > 0 and hasattr(self, "lbl_sync_status"):
            self.lbl_sync_status.setText(f"云端向量库恢复 {restored_cloud_vector_count} 个")

        if only_missing:
            QMessageBox.information(
                self,
                "补齐完成",
                f"已自动迁移 {migrated_count} 本，新增导入 {added_count} 本，已存在 {duplicate_count} 本。",
            )
            return

        QMessageBox.information(
            self,
            "导入完成",
            f"已自动迁移 {migrated_count} 本，新增导入 {added_count} 本，已存在 {duplicate_count} 本。",
        )

    def trigger_full_sync(self):
        self._start_sync_action_worker("upload", self._default_sync_scope())

    def _default_sync_scope(self) -> dict:
        return {
            "reading": True,
            "settings": {
                "view": True,
                "general": True,
                "ocr": True,
                "llm": True,
                "style": True,
                "shortcuts": True,
            },
            "llm_data": {
                "conversations": True,
                "knowledge": True,
                "skills": True,
                "local_skill_packages": True,
            },
        }

    def _confirm_sync_action_risk(self, action_name: str, scope: dict) -> bool:
        sync_service = getattr(self.app, "sync_service", None)
        if sync_service is None:
            return False

        clean_action = str(action_name or "").strip().lower()
        if clean_action in {"upload", "download"}:
            if clean_action == "upload":
                title = "确认覆盖云端"
                text = (
                    "这会用当前本地同步范围内的数据覆盖云端数据。\n\n"
                    "后果：云端同范围内较新的字段也可能被本地旧数据替换，其他设备随后同步时会收到这些覆盖结果。\n\n"
                    "日常同步请使用“手动同步（增量）”。是否继续覆盖云端？"
                )
            else:
                title = "确认覆盖本地"
                text = (
                    "这会用云端同步范围内的数据覆盖当前本地数据。\n\n"
                    "后果：本地同范围内尚未上传的阅读进度、书签、设置或 LLM 数据可能丢失。\n\n"
                    "日常同步请使用“手动同步（增量）”。是否继续覆盖本地？"
                )
            reply = QMessageBox.warning(
                self,
                title,
                text,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return False

        has_risk, risk_message = sync_service.check_preflight_risk(action_name, scope)
        if has_risk:
            reply = QMessageBox.question(
                self,
                "高风险同步操作",
                f"{risk_message}\n\n是否仍继续？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return False

        if clean_action == "download" and hasattr(self.app, "repository"):
            local_books = len(self.app.repository.get_books_map())
            if local_books > 0:
                current_username = ""
                if hasattr(self.app, "get_sync_account_username"):
                    current_username = str(self.app.get_sync_account_username() or "").strip()

                last_logged_out_username = ""
                if hasattr(self.app, "get_last_logged_out_sync_username"):
                    last_logged_out_username = str(self.app.get_last_logged_out_sync_username() or "").strip()

                if current_username and last_logged_out_username and current_username != last_logged_out_username:
                    reply = QMessageBox.question(
                        self,
                        "账号切换风险提示",
                        (
                            f"检测到你刚退出账号 {last_logged_out_username} 并登录到账号 {current_username}。\n"
                            "当前本地仍有书籍数据，直接载入云端可能造成跨账号数据混杂。\n\n"
                            "建议先备份本地数据或先检查一致性后再操作。是否继续载入？"
                        ),
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No,
                    )
                    if reply != QMessageBox.StandardButton.Yes:
                        return False

        return True

    def _start_sync_action_worker(self, action_name: str, scope: dict):
        sync_service = getattr(self.app, "sync_service", None)
        if sync_service is None:
            QMessageBox.warning(self, "同步不可用", "当前运行环境未初始化同步服务。")
            return

        if self._active_sync_action_worker is not None:
            QMessageBox.information(self, "同步进行中", "已有同步任务在执行，请稍候。")
            return

        selected_scope = dict(scope or {})
        if not self._confirm_sync_action_risk(action_name, selected_scope):
            if hasattr(self, "lbl_sync_status"):
                self.lbl_sync_status.setText("同步状态: 已取消高风险操作")
            return

        def _run_action() -> tuple[bool, str]:
            if action_name == "upload":
                return sync_service.force_upload(selected_scope)
            return sync_service.force_download(selected_scope)

        worker = SyncActionWorker(action_name=str(action_name), run_action=_run_action)
        worker.setAutoDelete(False)
        worker.signals.completed.connect(self._on_sync_action_worker_completed)
        self._active_sync_action_worker = worker

        if hasattr(self, "btn_sidebar_sync"):
            self.btn_sidebar_sync.setEnabled(False)
        if hasattr(self, "lbl_sync_status"):
            if action_name == "upload":
                self.lbl_sync_status.setText("同步状态: 正在上传云端...")
            else:
                self.lbl_sync_status.setText("同步状态: 正在载入本地...")
        self._last_sync_trigger = str(action_name or "")
        self._last_sync_error_text = ""
        self._update_toolbar_sync_status("正在同步...")
        self._set_toolbar_sync_spinner_visible(True)
        self._flash_toolbar_sync_hint("正在同步...")

        self.scan_thread_pool.start(worker)

    def _start_cloud_library_worker(self, action_name: str, payload: dict):
        sync_service = getattr(self.app, "sync_service", None)
        if sync_service is None:
            QMessageBox.warning(self, "云书库不可用", "当前运行环境未初始化同步服务。")
            return

        if self._active_sync_action_worker is not None:
            QMessageBox.information(self, "同步进行中", "已有同步任务在执行，请稍候。")
            return

        clean_action = str(action_name or "").strip().lower()
        data = dict(payload or {})

        def _run_action() -> tuple[bool, str]:
            if clean_action == "cloud_upload":
                return sync_service.upload_cloud_books(list(data.get("upload_paths", []) or []))
            return sync_service.download_cloud_books(list(data.get("download_book_ids", []) or []))

        worker = SyncActionWorker(action_name=clean_action, run_action=_run_action)
        worker.setAutoDelete(False)
        worker.signals.completed.connect(self._on_sync_action_worker_completed)
        self._active_sync_action_worker = worker

        if hasattr(self, "btn_sidebar_sync"):
            self.btn_sidebar_sync.setEnabled(False)
        if hasattr(self, "lbl_sync_status"):
            if clean_action == "cloud_upload":
                self.lbl_sync_status.setText("同步状态: 正在上传云书库...")
            else:
                self.lbl_sync_status.setText("同步状态: 正在下载云书库...")
        self._last_sync_trigger = clean_action
        self._last_sync_error_text = ""
        self._update_toolbar_sync_status("正在同步...")
        self._set_toolbar_sync_spinner_visible(True)
        self._flash_toolbar_sync_hint("正在处理云书库...")

        self.scan_thread_pool.start(worker)

    def _on_sync_action_worker_completed(self, action_name: str, success: bool, message: str):
        self._active_sync_action_worker = None
        if hasattr(self, "btn_sidebar_sync"):
            self.btn_sidebar_sync.setEnabled(True)
        self._set_toolbar_sync_spinner_visible(False)
        self._flash_toolbar_sync_hint("同步完成" if success else "同步失败")
        if hasattr(self, "lbl_sync_status"):
            prefix = "成功" if success else "异常"
            self.lbl_sync_status.setText(f"同步状态: {prefix} - {message}")
        if success:
            self._last_sync_success_at = datetime.datetime.now()
            self._last_sync_error_text = ""
        else:
            self._last_sync_error_text = str(message or "同步失败")
        self._update_toolbar_sync_status()

        if not success:
            title_map = {
                "upload": "上传失败",
                "download": "载入失败",
                "cloud_upload": "云书库上传失败",
                "cloud_download": "云书库下载失败",
            }
            title = title_map.get(str(action_name), "同步失败")
            QMessageBox.warning(self, title, str(message or "同步失败"))
        self.refresh()

    def _on_sync_started(self, trigger: str):
        active_trigger = str(trigger or "")
        self._last_sync_trigger = active_trigger
        self._last_sync_error_text = ""
        if hasattr(self, "btn_sidebar_sync"):
            self.btn_sidebar_sync.setEnabled(False)
        self._set_toolbar_sync_spinner_visible(True)
        self._flash_toolbar_sync_hint("正在同步...")
        self._update_toolbar_sync_status("正在同步...")
        if hasattr(self, "lbl_sync_status"):
            if active_trigger in {"full_upload", "force_upload"}:
                self.lbl_sync_status.setText("同步状态: 全量上传进行中")
            elif active_trigger == "force_download":
                self.lbl_sync_status.setText("同步状态: 正在载入本地")
            else:
                self.lbl_sync_status.setText("同步状态: 进行中")

    def _on_sync_status_changed(self, status_text: str):
        if hasattr(self, "lbl_sync_status"):
            self.lbl_sync_status.setText(f"同步状态: {status_text}")
        self._update_toolbar_sync_status("正在同步...")

    def _on_sync_finished(self, success: bool, message: str):
        if hasattr(self, "btn_sidebar_sync"):
            self.btn_sidebar_sync.setEnabled(True)
        self._set_toolbar_sync_spinner_visible(False)
        self._flash_toolbar_sync_hint("同步完成" if success else "同步失败")
        if success:
            self._last_sync_success_at = datetime.datetime.now()
            self._last_sync_error_text = ""
        else:
            self._last_sync_error_text = str(message or "同步失败")
        if hasattr(self, "lbl_sync_status"):
            prefix = "成功" if success else "异常"
            self.lbl_sync_status.setText(f"同步状态: {prefix} - {message}")
        if self._manual_sync_feedback_pending and (not success):
            QMessageBox.warning(self, "同步失败", str(message or "同步失败"))
        self._manual_sync_feedback_pending = False
        self._update_sync_entry_buttons()
        self._update_toolbar_sync_status()
        if success and self._has_pending_sync_changes():
            self.schedule_auto_sync_if_dirty("remaining_pending")

    def _on_sync_auth_failed(self, reason: str):
        """Handle 401 authentication failure during sync operations."""
        # Stop auto-sync timers since the token is invalid
        if hasattr(self, "_auto_sync_timer") and self._auto_sync_timer.isActive():
            self._auto_sync_timer.stop()
        if hasattr(self, "_auto_sync_debounce_timer") and self._auto_sync_debounce_timer.isActive():
            self._auto_sync_debounce_timer.stop()

        # Clear the expired token from repository so user must re-login
        if hasattr(self.app, "repository"):
            try:
                from slicead.domain.models import SyncAccountSettings
                persisted = self.app.repository.get_sync_account_settings()
                cleaned = SyncAccountSettings(
                    username=str(getattr(persisted, "username", "")).strip(),
                    session_token="",  # clear expired token
                    server_url=str(getattr(persisted, "server_url", "")).strip(),
                    last_login_at=float(getattr(persisted, "last_login_at", 0.0) or 0.0),
                    active_profile_id=str(getattr(persisted, "active_profile_id", "")).strip() or "__guest__",
                    last_profile_id=str(getattr(persisted, "last_profile_id", "")).strip() or "__guest__",
                    membership_status=str(getattr(persisted, "membership_status", "free")).strip() or "free",
                    membership_expires_at=float(getattr(persisted, "membership_expires_at", 0.0) or 0.0),
                    cloud_quota_bytes=int(getattr(persisted, "cloud_quota_bytes", 100 * 1024 * 1024) or 100 * 1024 * 1024),
                )
                self.app.repository.save_sync_account_settings(cleaned)
            except Exception:
                pass

        self._last_sync_error_text = str(reason) if reason else "登录凭证已过期，请重新登录"
        self._update_toolbar_sync_status("登录已过期，点击同步重新登录")
        if hasattr(self, "lbl_sync_status"):
            self.lbl_sync_status.setText("同步状态: 登录已过期，请重新登录")
        self._update_sync_entry_buttons()
        self._refresh_auto_sync_runtime_state(trigger_now=False)

    def _set_toolbar_sync_status_text(self, text: str, error: bool = False):
        label = getattr(self, "sync_toolbar_status", None)
        if label is None:
            return
        full_text = str(text or "")
        label.setToolTip(full_text)
        width = int(label.maximumWidth() or 180)
        if width <= 0 or width > 1000:
            width = 180
        metrics = QFontMetrics(label.font())
        label.setText(metrics.elidedText(full_text, Qt.TextElideMode.ElideRight, width))
        color = "#d97706" if error else "#8a919f"
        label.setStyleSheet(f"color: {color}; font-size: 12px; font-weight: 600;")
        label.setVisible(bool(full_text))

    def _update_toolbar_sync_status(self, text: str | None = None):
        if text is not None:
            self._set_toolbar_sync_status_text(text, error="失败" in str(text) or "不可用" in str(text))
            return

        sync_service = getattr(self.app, "sync_service", None)
        if sync_service is None:
            self._set_toolbar_sync_status_text("云同步不可用", error=True)
            return

        try:
            is_running = bool(sync_service.is_sync_running())
        except Exception:
            is_running = False
        if self._active_sync_worker is not None or self._active_sync_action_worker is not None or is_running:
            self._set_toolbar_sync_status_text("正在同步...")
            return

        if not self._is_sync_account_logged_in():
            self._set_toolbar_sync_status_text("云同步未登录")
            return

        if self._last_sync_error_text:
            self._set_toolbar_sync_status_text("同步失败，点击同步查看", error=True)
            return

        if self._get_auto_sync_enabled():
            debounce_timer = getattr(self, "_auto_sync_debounce_timer", None)
            if debounce_timer is not None and debounce_timer.isActive():
                self._set_toolbar_sync_status_text("本地有变更，稍后自动同步")
                return
            if self._last_sync_success_at is not None:
                self._set_toolbar_sync_status_text(f"上次同步 {self._last_sync_success_at.strftime('%H:%M')}")
                return
            self._set_toolbar_sync_status_text("自动同步开启 · 有变更时同步")
        else:
            if self._last_sync_success_at is not None:
                self._set_toolbar_sync_status_text(f"上次同步 {self._last_sync_success_at.strftime('%H:%M')}")
                return
            self._set_toolbar_sync_status_text("自动同步关闭")

    def _on_sync_spinner_tick(self):
        spinner = getattr(self, "sync_toolbar_spinner", None)
        if spinner is None or (not spinner.isVisible()):
            return
        self._sync_spinner_index = (int(self._sync_spinner_index) + 1) % len(self._sync_spinner_frames)
        spinner.setText(self._sync_spinner_frames[self._sync_spinner_index])

    def _set_toolbar_sync_spinner_visible(self, visible: bool):
        spinner = getattr(self, "sync_toolbar_spinner", None)
        if spinner is None:
            return
        show = bool(visible)
        spinner.setVisible(show)
        if show:
            self._sync_spinner_index = 0
            spinner.setText(self._sync_spinner_frames[self._sync_spinner_index])
            self._sync_spinner_timer.start()
        else:
            self._sync_spinner_timer.stop()

    def _hide_toolbar_sync_hint(self):
        hint = getattr(self, "sync_toolbar_hint", None)
        if hint is None:
            return
        hint.setVisible(False)
        hint.setText("")
        self._update_toolbar_sync_status()

    def _flash_toolbar_sync_hint(self, text: str, duration_ms: int = 1800):
        hint = getattr(self, "sync_toolbar_hint", None)
        if hint is None:
            return
        clean_text = str(text or "").strip()
        if clean_text in {"正在同步", "正在同步..."}:
            self._sync_hint_timer.stop()
            hint.setVisible(False)
            hint.setText("")
            return
        hint.setText(clean_text)
        hint.setVisible(bool(clean_text))
        self._sync_hint_timer.start(max(200, int(duration_ms)))

    def _on_sync_conflict(self, key: str, fields: list):
        field_text = ", ".join([str(x) for x in fields])
        details = []
        if hasattr(self.app, "repository"):
            state = self.app.repository.get_sync_state(str(key))
            if state is not None:
                conflict_reasons = dict(getattr(state, "conflict_reasons", {}) or {})
                for field in fields:
                    reason = conflict_reasons.get(str(field))
                    if reason:
                        details.append(f"{field}: {reason}")

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("检测到同步冲突")
        box.setText(f"对象: {key}\n冲突字段: {field_text or '无'}")
        if details:
            box.setDetailedText("\n".join(details))

        keep_local_btn = box.addButton("保留本地并重试", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("稍后处理", QMessageBox.ButtonRole.RejectRole)
        box.exec()

        if box.clickedButton() is keep_local_btn and hasattr(self.app, "repository"):
            requeued = self.app.repository.requeue_conflict_fields(str(key), [str(x) for x in fields])
            if hasattr(self, "lbl_sync_status"):
                if requeued > 0:
                    self.lbl_sync_status.setText(f"同步状态: 已将 {requeued} 个冲突字段重新加入待同步")
                else:
                    self.lbl_sync_status.setText("同步状态: 冲突字段未重新加入，请检查数据状态")

    def _build_cover_cache_key(self, filepath: str, target_width: int) -> str:
        normalized = os.path.normcase(os.path.abspath(str(filepath or "")))
        width = int(target_width or 300)
        if not normalized or not os.path.isfile(normalized):
            return ""
        try:
            stat = os.stat(normalized)
        except Exception:
            return ""
        return f"{normalized}|{width}|{int(getattr(stat, 'st_mtime_ns', 0) or 0)}|{int(stat.st_size)}"

    def _cover_cache_file_path(self, key: str) -> str:
        clean_key = str(key or "").strip()
        if not clean_key:
            return ""
        try:
            cache_root = os.path.join(str(self.app.repository.data_path), "cover_cache")
        except Exception:
            return ""
        digest = hashlib.sha256(clean_key.encode("utf-8", errors="ignore")).hexdigest()
        return os.path.join(cache_root, f"{digest}.bin")

    def get_cached_cover_bytes(self, filepath: str, target_width: int = 300):
        key = self._build_cover_cache_key(filepath, target_width)
        if not key:
            return None
        data = self._cover_cache.get(key)
        if data is None:
            disk_path = self._cover_cache_file_path(key)
            if not disk_path or not os.path.isfile(disk_path):
                return None
            try:
                with open(disk_path, "rb") as cache_file:
                    data = cache_file.read()
            except Exception:
                return None
            if not data:
                return None
            self._cover_cache[key] = data
        self._cover_cache.move_to_end(key)
        return data

    def cache_cover_bytes(self, filepath: str, target_width: int, data):
        if not data:
            return
        key = self._build_cover_cache_key(filepath, target_width)
        if not key:
            return
        self._cover_cache[key] = data
        self._cover_cache.move_to_end(key)
        while len(self._cover_cache) > self._cover_cache_limit:
            self._cover_cache.popitem(last=False)
        disk_path = self._cover_cache_file_path(key)
        if not disk_path:
            return
        try:
            os.makedirs(os.path.dirname(disk_path), exist_ok=True)
            tmp_path = f"{disk_path}.tmp"
            with open(tmp_path, "wb") as cache_file:
                cache_file.write(data)
            os.replace(tmp_path, disk_path)
        except Exception:
            pass

    def _apply_saved_sort_settings(self):
        s = self.app.repository.get_style_settings()
        # Map Internal Key -> Display Text
        _sort_map = {
            "filename": "书籍名称", "import_time": "导入时间", 
            "last_accessed": "最近访问", "open_count": "打开次数", 
            "ocr_status": "OCR状态"
        }
        
        display_text = _sort_map.get(s.sort_by, "书籍名称")
        self.sort_combo.setCurrentText(display_text)

        self._update_sort_order_icon(s.sort_asc)

    def _update_sort_order_icon(self, sort_asc: bool):
        icon_svg = _SORT_ASC_ICON_SVG if sort_asc else _SORT_DESC_ICON_SVG
        self.sort_order_btn.setIcon(_render_svg_icon(icon_svg, size=18))

    def on_sort_changed(self, index):
        display_text = self.sort_combo.currentText()
        internal_key = self._sort_map_rev.get(display_text, "filename")
        
        s = self.app.repository.get_style_settings()
        if s.sort_by != internal_key:
            s.sort_by = internal_key
            self.app.repository.save_style_settings(s)
            self.refresh_book_list(self.current_collection_id)

    def toggle_sort_order(self):
        s = self.app.repository.get_style_settings()
        s.sort_asc = not s.sort_asc
        self.app.repository.save_style_settings(s)

        self._update_sort_order_icon(s.sort_asc)
        self.refresh_book_list(self.current_collection_id)

    def apply_theme(self):
        # 原 apply_theme 逻辑保留用于局部控件(High-specificity components like BookCard)
        # 但对于基础容器，应移除覆盖，让 ThemeEngine 生效
        pass # 或只更新特定自定义组件

        from slicead.ui.styles.theme_manager import ThemeEngine

        s = self.app.repository.get_style_settings()
        bg = s.background_color # Sidebar bg
        sec = s.secondary_color # Right Panel bg
        # [Fix] 夜间模式启用时对文字色做变暗处理，避免局部样式覆盖全局 QSS 夜间效果
        txt = ThemeEngine.night_dim(s.text_color)
        pri = s.primary_color

        if hasattr(self, 'btn_header_settings'):
            settings_icon_path = get_resource_path("assets/setting.svg")
            if settings_icon_path and os.path.exists(settings_icon_path):
                self.btn_header_settings.setIcon(_load_tinted_svg_icon(settings_icon_path, _invert_secondary_icon_color(s), size=18))

        # 仅对自定义程度较高的 BookCard 或者需要特定强调的区域设置样式
        # 其他区域如 TreeWidget, ListWidget 已经由 ThemeEngine 统一接管

        # 1. 按钮 (已移除旧版导入按钮样式)
        # self.btn_open_new.setStyleSheet(...)

        # 2. 更新 Dashboard 装饰条颜色 (保持 18px 大字体 -> 14pt)
        if hasattr(self, 'dash_accent'):
            self.dash_accent.setStyleSheet(f"background-color: {pri}; border-radius: 2px;")
            self.dash_label.setStyleSheet(f"font-weight: 700; font-size: 14pt; color: {txt}; background: transparent; font-family: 'Segoe UI', 'Microsoft YaHei', sans-serif;")

        if hasattr(self, 'dash_accent_right'):
            # 右侧保持灰色装饰条，但文字颜色跟随主题
            self.dash_accent_right.setStyleSheet("background-color: #6b7280; border-radius: 2px;")
            self.dash_label_right.setStyleSheet(f"font-weight: 700; font-size: 14pt; color: {txt}; background: transparent; font-family: 'Segoe UI', 'Microsoft YaHei', sans-serif;")

        # 3. 分割线样式：视觉隐藏 handle，但保留拖拽热区，避免全局 QSS 回灌
        invisible_splitter_style = """
            QSplitter::handle {
                background: transparent;
                border: none;
                margin: 0px;
                image: none;
            }
            QSplitter::handle:horizontal {
                background: transparent;
                border: none;
                margin: 0px;
            }
            QSplitter::handle:horizontal:hover {
                background: transparent;
                border: none;
            }
        """
        self.splitter.setStyleSheet(invisible_splitter_style)

        # Dashboard Splitter 样式 - 极简线条设计与自然过渡
        if hasattr(self, 'dash_splitter'):
            # 安装事件过滤器以捕捉松手时的吸附逻辑
            self.dash_splitter.handle(1).installEventFilter(self)
            # 视觉隐藏 handle，但保留可拖拽热区
            self.dash_splitter.setStyleSheet(invisible_splitter_style)

        # 4. 左下角账号/同步按钮
        sidebar_btn_style = f"""
            QPushButton {{
                text-align: center;
                padding: 8px 10px;
                border: 1px solid #3c414f;
                border-radius: 6px;
                background-color: transparent;
                color: {txt};
                font-weight: 600;
                font-size: 13px;
            }}
            QPushButton:hover {{
                background-color: rgba(255, 255, 255, 0.05);
                border-color: #5c6370;
            }}
            QPushButton:disabled {{
                color: #6b7280;
                border-color: #2b2d31;
            }}
        """
        if hasattr(self, "btn_sidebar_login"):
            self.btn_sidebar_login.setStyleSheet(sidebar_btn_style)
        if hasattr(self, "btn_sidebar_sync"):
            self.btn_sidebar_sync.setStyleSheet(sidebar_btn_style)
        
        # 移除大面积的 QWidget/QTreeWidget 覆盖，避免打架
        
        # 5. 搜索框 (交由全局 ThemeEngine 处理，移除这里会导致背景色冲突的局部样式)
        # self.search_bar.setStyleSheet(...)
        
        # 6. 列表 (微调交由全局处理)
        # self.book_list.setStyleSheet(...)

    def open_settings(self):
        dlg = SettingsDialog(self, self.app.repository)
        result = dlg.exec()
        saved = result or (hasattr(dlg, "_is_autosave_enabled") and dlg._is_autosave_enabled())
        if saved:
            if getattr(dlg, "language_changed_on_save", False) and hasattr(self.app, "apply_language"):
                self.app.apply_language()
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
            self.refresh()

            # 设置中可能修改了快捷键
            self.apply_shortcuts()
            if hasattr(self.app, "apply_shortcuts"):
                self.app.apply_shortcuts()

    # --- OCR 信号处理 ---

    def on_ocr_warning(self, title, msg):
        # OCR 警告不应阻塞主线程弹模态对话框。输出到控制台即可，
        # OCR 结束时如有错误会通过 finished 信号通知。
        print(f"[OCR] bookshelf_view warning: {title} | {msg}")

    def _task_path_key(self, filepath: str) -> str:
        clean_path = str(filepath or "").strip()
        if not clean_path:
            return ""
        try:
            return os.path.normcase(os.path.abspath(clean_path))
        except Exception:
            return clean_path

    def _normalize_vector_mode(self, mode: str) -> str:
        clean_mode = str(mode or "index").strip().lower()
        return clean_mode if clean_mode in {"index", "rebuild"} else "index"

    def _is_ocr_pipeline_active(self) -> bool:
        ocr_service = getattr(self.app, "ocr_service", None)
        if ocr_service is None:
            return False

        is_running = False
        running_fn = getattr(ocr_service, "is_running", None)
        if callable(running_fn):
            try:
                is_running = bool(running_fn())
            except Exception:
                is_running = False

        queued = 0
        queued_fn = getattr(ocr_service, "queued_count", None)
        if callable(queued_fn):
            try:
                queued = int(str(queued_fn() or 0))
            except Exception:
                queued = 0
        return bool(is_running or queued > 0)

    def _is_ocr_task_active_or_queued_for_path(self, filepath: str) -> bool:
        ocr_service = getattr(self.app, "ocr_service", None)
        if ocr_service is None:
            return False

        active_or_queued = getattr(ocr_service, "is_ocr_active_or_queued", None)
        if callable(active_or_queued):
            try:
                return bool(active_or_queued(filepath))
            except Exception:
                return False

        current_file = str(getattr(ocr_service, "current_file", "") or "")
        try:
            same_current = (
                bool(current_file)
                and os.path.normcase(os.path.abspath(current_file))
                == os.path.normcase(os.path.abspath(str(filepath or "")))
            )
        except Exception:
            same_current = current_file == str(filepath or "")

        running_fn = getattr(ocr_service, "is_running", None)
        try:
            is_running = bool(callable(running_fn) and running_fn())
        except Exception:
            is_running = False

        queued_fn = getattr(ocr_service, "is_queued", None)
        try:
            is_queued = bool(callable(queued_fn) and queued_fn(filepath))
        except Exception:
            is_queued = False

        return bool((same_current and is_running) or is_queued)

    def _is_deskew_task_active_or_queued_for_path(self, filepath: str) -> bool:
        ocr_service = getattr(self.app, "ocr_service", None)
        if ocr_service is None:
            return False

        active_or_queued = getattr(ocr_service, "is_deskew_active_or_queued", None)
        if callable(active_or_queued):
            try:
                return bool(active_or_queued(filepath))
            except Exception:
                return False
        return False

    def _is_deskew_menu_eligible(self, filepath: str, status: str, document_format: str) -> bool:
        if str(document_format or "pdf").lower() == "epub":
            return False
        if str(status or "") == "structured":
            return True
        return self._is_ocr_task_active_or_queued_for_path(filepath)

    def _deskew_menu_state(self, filepath: str, status: str, document_format: str) -> tuple[str, bool, str]:
        if self._is_deskew_task_active_or_queued_for_path(filepath):
            return "已加入倾斜校正队列", False, "该书已在倾斜校正处理中或队列中"
        if self._is_ocr_task_active_or_queued_for_path(filepath) and str(status or "") != "structured":
            return "OCR 后倾斜校正", True, "当前 OCR 完成后自动执行倾斜校正"
        if self._is_deskew_menu_eligible(filepath, status, document_format):
            return "倾斜校正", True, "对已 OCR 书籍执行倾斜校正"
        return "倾斜校正（需先 OCR）", False, "仅已 OCR 或处于 OCR 队列中的书籍可执行倾斜校正"

    def _remember_post_ocr_vector_task(self, filepath: str, mode: str = "index") -> bool:
        clean_path = str(filepath or "").strip()
        key = self._task_path_key(clean_path)
        if not key:
            return False

        clean_mode = self._normalize_vector_mode(mode)
        existing = self._post_ocr_vector_tasks.get(key)
        if existing is not None:
            _, existing_mode = existing
            if existing_mode == "rebuild":
                clean_mode = "rebuild"
        self._post_ocr_vector_tasks[key] = (clean_path, clean_mode)
        return True

    def _replace_post_ocr_vector_path(self, old_path: str, new_path: str):
        old_key = self._task_path_key(old_path)
        if not old_key or old_key not in self._post_ocr_vector_tasks:
            return

        _, mode = self._post_ocr_vector_tasks.pop(old_key)
        self._remember_post_ocr_vector_task(new_path, mode=mode)

    def _is_post_ocr_vector_candidate(self, filepath: str) -> bool:
        rag_service = getattr(self.app, "rag_service", None)
        if rag_service is None:
            return False

        settings = self.app.repository.get_llm_settings()
        if not bool(getattr(settings, "rag_enabled", False)):
            return False

        clean_path = str(filepath or "").strip()
        if not clean_path:
            return False

        book = self.app.repository.get_book(clean_path)
        if not book:
            return False

        rag_status = str(getattr(book, "rag_index_status", "none") or "none")
        return rag_status not in {"indexed", "indexing"}

    def _prompt_deferred_vector_tasks_if_ready(self):
        if self._is_ocr_pipeline_active() or not self._post_ocr_vector_tasks:
            return

        tasks = []
        for key, (filepath, mode) in list(self._post_ocr_vector_tasks.items()):
            if self._is_post_ocr_vector_candidate(filepath):
                tasks.append((filepath, mode))
            else:
                self._post_ocr_vector_tasks.pop(key, None)

        if not tasks:
            return

        if len(tasks) == 1:
            filename = os.path.basename(tasks[0][0])
            message = f"《{filename}》OCR 已完成，是否加入向量化队列？"
        else:
            preview = "\n".join(f"- {os.path.basename(path)}" for path, _mode in tasks[:8])
            if len(tasks) > 8:
                preview += f"\n- ... 还有 {len(tasks) - 8} 本"
            message = f"OCR 队列已完成，是否将以下 {len(tasks)} 本书全部加入向量化队列？\n\n{preview}"

        reply = QMessageBox.question(
            self,
            "OCR 已完成",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        self._post_ocr_vector_tasks.clear()
        if reply != QMessageBox.StandardButton.Yes:
            return

        accepted_count = 0
        for filepath, mode in tasks:
            if self._enqueue_vector_task_now(filepath, mode=mode, notify=False):
                accepted_count += 1

        if accepted_count:
            QMessageBox.information(self, "向量索引", f"已加入向量化队列：{accepted_count} 本")

    def on_ocr_finished(self, success, msg, old_path, new_path):
        self.progress_container.setVisible(False)
        finished_stage = str(getattr(self.app.ocr_service, "last_finished_stage", "ocr") or "ocr")
        if finished_stage == "deskew":
            self._on_deskew_finished(success, msg, old_path, new_path)
            return

        if success:
            self.app.repository.update_book_path(old_path, new_path)
            self.app.book_service.update_book_status(new_path, "structured")
            self.refresh()
            self._replace_post_ocr_vector_path(old_path, new_path)
            self._prompt_vectorize_after_ocr_if_needed(new_path)
        else:
            QMessageBox.warning(self, "处理失败", f"书籍 {os.path.basename(old_path)} 处理失败:\n{msg}")
            self._prompt_deferred_vector_tasks_if_ready()

    def _on_deskew_finished(self, success, msg, old_path, new_path):
        if success:
            target_path = str(new_path or old_path or "")
            if target_path and old_path and target_path != old_path:
                self.app.repository.update_book_path(old_path, target_path)
            if target_path:
                self.app.book_service.update_book_status(target_path, "structured")
            self.refresh()
            self._prompt_deferred_vector_tasks_if_ready()
            return

        QMessageBox.warning(
            self,
            "倾斜校正失败",
            f"书籍 {os.path.basename(str(old_path or ''))} 倾斜校正失败:\n{msg}",
        )
        self._prompt_deferred_vector_tasks_if_ready()

    def _prompt_vectorize_after_ocr_if_needed(self, filepath: str):
        if self._is_post_ocr_vector_candidate(filepath):
            self._remember_post_ocr_vector_task(filepath, mode="index")
        self._prompt_deferred_vector_tasks_if_ready()

    def on_rag_progress(self, filepath, current, total):
        pass

    def on_rag_status(self, filepath, message):
        pass

    def on_rag_finished(self, success, message, filepath, payload):
        self.progress_container.setVisible(False)
        if success:
            self.refresh_book_list(self.current_collection_id)
            vector_dir = str((payload or {}).get("vector_dir", "") or "")
            if vector_dir:
                QMessageBox.information(self, "向量索引", f"向量索引完成。\n目录: {vector_dir}")
            return
        QMessageBox.warning(self, "向量索引失败", str(message or "未知错误"))
        self.refresh_book_list(self.current_collection_id)

    def _enqueue_vector_task_now(self, filepath: str, mode: str = "index", notify: bool = True) -> bool:
        rag_service = getattr(self.app, "rag_service", None)
        if rag_service is None:
            if notify:
                QMessageBox.warning(self, "向量索引", "当前版本未启用向量服务。")
            return False
        can_index = getattr(rag_service, "can_index", None)
        if callable(can_index) and not can_index():
            if notify:
                QMessageBox.information(
                    self,
                    "向量索引",
                    "当前版本支持导入并检索已有向量库，但不内置本机创建/重构向量索引组件。请在完整版本中生成向量库后导入。",
                )
            return False

        clean_mode = self._normalize_vector_mode(mode)
        accepted = rag_service.enqueue_index(filepath, mode=clean_mode)
        if not accepted:
            if notify:
                QMessageBox.information(self, "向量索引", "任务已在队列中或正在执行。")
            return False

        filename = self._truncate_vector_filename(os.path.basename(str(filepath or "")))
        if notify:
            if clean_mode == "rebuild":
                QMessageBox.information(self, "向量索引", f"已加入重构队列: {filename}")
            else:
                QMessageBox.information(self, "向量索引", f"已加入向量化队列: {filename}")
        # 启动阶段不做全量列表刷新，避免“点击即卡顿”；状态由后台任务信号驱动更新。
        return True

    def trigger_vector_task(self, filepath: str, mode: str = "index"):
        rag_service = getattr(self.app, "rag_service", None)
        if rag_service is None:
            QMessageBox.warning(self, "向量索引", "当前版本未启用向量服务。")
            return
        can_index = getattr(rag_service, "can_index", None)
        if callable(can_index) and not can_index():
            QMessageBox.information(
                self,
                "向量索引",
                "当前版本支持导入并检索已有向量库，但不内置本机创建/重构向量索引组件。请在完整版本中生成向量库后导入。",
            )
            return

        if self._is_ocr_pipeline_active():
            if self._remember_post_ocr_vector_task(filepath, mode=mode):
                QMessageBox.information(self, "向量索引", self.POST_OCR_VECTOR_LABEL)
            return

        self._enqueue_vector_task_now(filepath, mode=mode, notify=True)

    def _truncate_vector_filename(self, filename: str, max_len: int = 30) -> str:
        text = str(filename or "").strip()
        if len(text) <= max_len:
            return text

        stem, ext = os.path.splitext(text)
        if not ext:
            return text[: max_len - 3] + "..."

        reserve_ext = min(len(ext), 8)
        head = max(6, max_len - reserve_ext - 3)
        return text[:head] + "..." + text[-reserve_ext:]

    def open_vector_store_dir(self, filepath: str):
        rag_service = getattr(self.app, "rag_service", None)
        if rag_service is None:
            QMessageBox.warning(self, "向量索引", "当前版本未启用向量服务。")
            return

        vector_dir = str(rag_service.get_book_vector_dir(filepath) or "").strip()
        if not vector_dir:
            QMessageBox.information(self, "向量索引", "当前书籍没有向量目录。")
            return
        if not os.path.isdir(vector_dir):
            QMessageBox.warning(self, "向量索引", f"向量目录不存在:\n{vector_dir}")
            return

        if os.name == 'nt':
            subprocess.Popen(f'explorer "{vector_dir}"')
        else:
            try:
                subprocess.call(['xdg-open', vector_dir])
            except Exception:
                pass

    # --- 列表刷新与扫描逻辑 ---

    # --- 列表刷新与扫描逻辑 ---
    




    def _on_splitter_rubber_band_moved(self, pos, index):
        # 原生 splitterMoved 在 opaque=False 模式下仅在释放时触发(部分平台)，或完全不触发过程值
        # 我们主要依赖 eventFilter 处理过程动画，这里仅作为保险
        pass

    def eventFilter(self, obj, event):
        # 监听 Splitter Handle 的事件以实现自定义橡皮筋
        if hasattr(self, 'dash_splitter') and obj == self.dash_splitter.handle(1):
            if event.type() == QEvent.Type.MouseButtonPress:
                if event.button() == Qt.MouseButton.LeftButton:
                    self._start_rubber_band_drag(obj, event)
                    return True # [关键] 消费事件，阻止 QSplitter 原生拖拽，避免出现"鬼影"橡皮筋
                    
            elif event.type() == QEvent.Type.MouseMove:
                if event.buttons() & Qt.MouseButton.LeftButton:
                    self._update_rubber_band_drag(obj, event) 
                    return True # 消费事件
                    
            elif event.type() == QEvent.Type.MouseButtonRelease:
                self._end_rubber_band_drag(obj)
                # 延迟执行吸附
                QTimer.singleShot(0, self._finalize_splitter_snap)
                return True # 消费事件
                
        return super().eventFilter(obj, event)

    def _start_rubber_band_drag(self, handle, event):
        # 初始位置：使用全局鼠标坐标映射到 View，避免 handle 内坐标/样式边距导致偏移
        rubber_w = 2
        self.rubber_band.setFixedSize(rubber_w, self.dash_splitter.height())

        splitter_in_view = self.dash_splitter.mapTo(self, QPoint(0, 0))
        min_x = splitter_in_view.x()
        max_x = min_x + self.dash_splitter.width()

        # 鼠标在 View 内的真实位置
        cursor_in_view = self.mapFromGlobal(QCursor.pos())
        boundary_x = max(min_x, min(max_x, cursor_in_view.x()))

        # 橡皮筋居中对齐到边界线
        self.rubber_band.move(boundary_x - (rubber_w // 2), splitter_in_view.y())
        self.rubber_band.show()
        self.rubber_band.raise_()

        # 记录相对于 Splitter 的位置(用于计算比率)
        self._last_splitter_drag_pos = boundary_x - min_x

    def _update_rubber_band_drag(self, handle, event):
        # 使用全局坐标，保证鼠标离开 handle 仍然跟随且不偏移
        splitter_in_view = self.dash_splitter.mapTo(self, QPoint(0, 0))
        min_x = splitter_in_view.x()
        max_x = min_x + self.dash_splitter.width()

        cursor_in_view = self.mapFromGlobal(QCursor.pos())
        boundary_x = max(min_x, min(max_x, cursor_in_view.x()))

        self.rubber_band.move(boundary_x - (self.rubber_band.width() // 2), splitter_in_view.y())

        # 记录相对于 Splitter 的位置(用于计算比率)
        self._last_splitter_drag_pos = boundary_x - min_x

    def _end_rubber_band_drag(self, handle):
        self.rubber_band.hide()

    def _finalize_splitter_snap(self):
        # 若未发生拖拽或位置无效，直接返回
        if not hasattr(self, '_last_splitter_drag_pos'):
            return
            
        pos = self._last_splitter_drag_pos
        total_width = self.dash_splitter.width()
        if total_width <= 0: return

        s = self.app.repository.get_style_settings()
        total_slots = getattr(s, 'dashboard_total_slots', 6)
        if total_slots == 0: return
        
        # [核心逻辑] 覆盖率判定 (Snap Logic)
        # 计算当前属于哪个槽位
        # 槽位宽度
        slot_width = total_width / total_slots
        # 当前所在的连续位置 (float index), 例如 2.8 表示在第3个槽位的80%处
        float_index = pos / slot_width
        
        # 之前的 active limit
        old_limit = getattr(s, 'active_book_limit', 3)
        
        # 规则: 
        # M向左(小)远离L: 覆盖 >50% Area of Prev Slot to switch.
        # M向右(大)远离L: 覆盖 >50% Area of Next Slot to switch.
        # 实际上这就是标准的 rounding (四舍五入) 到最近的整数边界
        
        new_active_limit = int(round(float_index))
        # [修改] 允许 0 到 total_slots (即可全部给A或全部给B)
        new_active_limit = max(0, min(total_slots, new_active_limit))
        
        # 清除临时状态
        del self._last_splitter_drag_pos
        
        # 应用
        if new_active_limit != old_limit:
            s.active_book_limit = new_active_limit
            self.app.repository.save_style_settings(s)
            
            # 刷新UI
            if hasattr(self, '_current_valid_books'):
                self._update_dashboard_only(self._current_valid_books, s)
            else:
                self.refresh_book_list(self.current_collection_id)
        
        # [关键] 强制将 Splitter 移动到对齐的像素位置 (Snap visual)
        # 无论 limit 是否改变，都应该 Snap (这就实现了"若未覆盖50%则回弹")
        target_px = int(new_active_limit * slot_width)
        # Check current to avoid loops (though singleShot helps)
        current_sizes = self.dash_splitter.sizes()
        if current_sizes[0] != target_px:
             self.dash_splitter.setSizes([target_px, total_width - target_px])

    def _trigger_debounced_save(self, settings):
        if not hasattr(self, '_save_timer'):
            self._save_timer = QTimer(self)
            self._save_timer.setSingleShot(True)
            self._save_timer.setInterval(1000) # 1秒后保存
            self._save_timer.timeout.connect(lambda: self.app.repository.save_style_settings(settings))
        
        self._save_timer.start()

    def _dashboard_slot_signature(self, style) -> tuple[int, int]:
        total_slots = max(1, int(getattr(style, "dashboard_total_slots", 6) or 6))
        active_limit = int(getattr(style, "active_book_limit", 3) or 0)
        active_limit = max(0, min(total_slots, active_limit))
        return total_slots, active_limit

    def _sync_dashboard_splitter_sizes(self, style, *, force: bool = False):
        if not hasattr(self, "dash_splitter"):
            return
        total_slots, active_limit = self._dashboard_slot_signature(style)
        signature = (total_slots, active_limit)
        previous_signature = getattr(self, "_dashboard_splitter_slot_signature", None)
        current_sizes = self.dash_splitter.sizes()
        has_valid_sizes = len(current_sizes) >= 2 and sum(max(0, int(size or 0)) for size in current_sizes[:2]) > 0
        should_apply = (
            force
            or (not bool(getattr(self, "_dashboard_splitter_sizes_initialized", False)))
            or (previous_signature is not None and previous_signature != signature)
            or (not has_valid_sizes)
        )
        self._dashboard_splitter_slot_signature = signature
        if not should_apply:
            return
        quick_limit = max(0, total_slots - active_limit)
        if active_limit == 0 and quick_limit == 0:
            active_limit, quick_limit = 1, 1
        w_factor = 100
        sz_active = active_limit * w_factor if active_limit > 0 else 0
        sz_quick = quick_limit * w_factor if quick_limit > 0 else 0
        self.dash_splitter.setSizes([sz_active, sz_quick])
        self._dashboard_splitter_sizes_initialized = True

    def _clear_dashboard_layouts(self):
        for layout in (getattr(self, "active_layout", None), getattr(self, "quick_layout", None)):
            if layout is None:
                continue
            while layout.count():
                child = layout.takeAt(0)
                child_widget = child.widget()
                if child_widget is not None:
                    child_widget.deleteLater()

    def _dashboard_content_signature_for(self, valid_books, style):
        total_slots, active_limit = self._dashboard_slot_signature(style)
        quick_limit = max(0, total_slots - active_limit)
        active_rows = []
        active_books = [book for book in valid_books if _shared_has_reading_progress(book)]
        active_books.sort(key=lambda book: book.last_accessed, reverse=True)
        for book in active_books[:active_limit]:
            active_rows.append((
                str(getattr(book, "filepath", "") or ""),
                int(getattr(book, "last_page", 0) or 0),
                str(getattr(book, "last_location", "") or ""),
                str(getattr(book, "document_format", "") or ""),
            ))
        saved_slots = list(getattr(style, "quick_access_slots", []) or [])
        quick_rows = tuple(str(saved_slots[index] if index < len(saved_slots) else "") for index in range(quick_limit))
        style_key = (
            str(getattr(style, "primary_color", "") or ""),
            str(getattr(style, "text_color", "") or ""),
        )
        return (total_slots, active_limit, style_key, tuple(active_rows), quick_rows)

    def _update_dashboard_only(self, valid_books, style):
        """轻量级更新 Dashboard (仅槽位变更时调用)"""
        self._clear_dashboard_layouts()
        self._dashboard_content_signature = self._dashboard_content_signature_for(valid_books, style)
        self._fill_dashboard_slots(valid_books, style)

    def _fill_dashboard_slots(self, valid_books, style):
        """核心填充逻辑，提取出来复用"""
        total_slots, active_limit = self._dashboard_slot_signature(style)
        quick_limit = max(0, total_slots - active_limit)
        self._sync_dashboard_splitter_sizes(style)

        # --- Active Reading ---
        def has_reading_progress(book):
            return _shared_has_reading_progress(book)

        active_books = [b for b in valid_books if has_reading_progress(b)]
        active_books.sort(key=lambda b: b.last_accessed, reverse=True)
        
        display_active = active_books[:active_limit]

        for book in display_active:
            filename = os.path.basename(book.filepath)
            card = BookCardWidget(
                filename,
                book.last_page,
                book.filepath,
                self,
                style_settings=style,
                document_format=getattr(book, "document_format", "pdf"),
                last_location=getattr(book, "last_location", ""),
            )
            self.active_layout.addWidget(card)
        self.active_layout.addStretch()

        # --- Quick Access ---
        saved_slots = style.quick_access_slots 
        current_len = len(saved_slots)
        
        display_slots = []
        for i in range(quick_limit):
            if i < current_len:
                display_slots.append(saved_slots[i])
            else:
                display_slots.append("") 
        
        for i, path in enumerate(display_slots):
            slot = QuickAccessSlotWidget(self, i, book_path=path)
            self.quick_layout.addWidget(slot)
        self.quick_layout.addStretch()

    def refresh_book_list(self, collection_id, refresh_stale_flags: bool = True):
        self.book_list.clear()

        if refresh_stale_flags and hasattr(self.app, "rag_service"):
            try:
                self.app.rag_service.vector_service.refresh_stale_flags()
            except Exception:
                pass
        # [修改] 支持虚拟集合 "inbox"
        target_paths = []
        is_default_view = (collection_id == 'default' or collection_id is None) # Is "All Books" view
        
        if collection_id == 'inbox':
            collections = self.app.repository.get_collections()
            default_coll = next((c for c in collections if c.id == 'default'), None)
            all_paths = set(default_coll.book_paths) if default_coll else set()
            
            user_paths = set()
            for c in collections:
                if c.id != 'default':
                    user_paths.update(c.book_paths)
            
            target_paths = list(all_paths - user_paths)
            is_default_view = False # Inbox clearly isn't default
            
        else:
            collection = self.app.repository.get_collection_by_id(collection_id)
            if not collection:
                return
            target_paths = collection.book_paths
            # is_default_view already set above based on ID

        style = self.app.repository.get_style_settings()
        
        # 预获取所有有效的书籍对象，避免多次查库
        valid_books = []
        for filepath in target_paths:
            book = self.app.repository.get_book(filepath)
            if book: valid_books.append(book)

        self._missing_sync_books = {}
        if is_default_view and hasattr(self.app, "repository"):
            self._missing_sync_books = self.app.repository.get_missing_book_sync_entries()
            
        # [Cache] 缓存用于 Dashboard 快速更新
        self._current_valid_books = valid_books

        # 1. 填充主列表 (应用排序)
        # 获取排序逻辑
        sort_key = style.sort_by
        sort_asc = style.sort_asc
        
        def get_sort_val(b):
            if sort_key == "filename": return os.path.basename(b.filepath).lower()
            if sort_key == "import_time": return b.created_at
            if sort_key == "last_accessed": return b.last_accessed
            if sort_key == "open_count": return b.interaction_stats.get("open_count", 0)
            if sort_key == "ocr_status": return b.structure_status.value
            return os.path.basename(b.filepath).lower() # Default

        sorted_books = sorted(valid_books, key=get_sort_val, reverse=not sort_asc)
        
        # 应用过滤 (如果搜索框有值)
        search_text = self.search_bar.text().lower()

        # 控制每次刷新提交到线程池的懒扫描任务上限，避免任务洪峰拖慢 UI。
        lazy_scan_budget = 12 if is_default_view else 6

        for book in sorted_books:
            filename = os.path.basename(book.filepath)
            if search_text and search_text not in filename.lower():
                continue # Skip if filtered out
                
            filepath = book.filepath
            last_page = book.last_page
            struct_status = book.structure_status.value
            
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, filepath)
            self.book_list.addItem(item)
            self._update_item_widget(
                item,
                filename,
                last_page,
                struct_status,
                style,
                book=book,
                sort_key=sort_key,
            )
            
            # [关键] 如果状态未知，触发后台扫描
            if struct_status == 'none' and lazy_scan_budget > 0:
                if self._trigger_lazy_scan(filepath):
                    lazy_scan_budget -= 1

        if is_default_view and self._missing_sync_books:
            for book_id, payload in sorted(self._missing_sync_books.items(), key=lambda kv: str(kv[1].get("book.filename", "")).lower()):
                fallback_name = f"缺失书籍-{str(book_id)[:8]}"
                filename = str(payload.get("book.filename", "")).strip() or fallback_name
                if search_text and search_text not in filename.lower():
                    continue

                try:
                    last_page = int(payload.get("book.last_page", 0) or 0)
                except Exception:
                    last_page = 0
                document_format = str(payload.get("book.document_format", "") or ("epub" if str(filename).lower().endswith(".epub") else "pdf")).lower()
                last_location = str(payload.get("book.last_location", "") or "")

                item = QListWidgetItem()
                item.setData(Qt.ItemDataRole.UserRole, f"__missing_sync__:{book_id}")
                self.book_list.addItem(item)
                self._update_item_widget(
                    item,
                    f"{filename} [缺失]",
                    last_page,
                    "missing_sync",
                    style,
                    sort_key=sort_key,
                    document_format=document_format,
                    last_location=last_location,
                )

        # 2. 填充 Dashboard (仅当已开始阅读且非首页)
        if is_default_view:
            self.dashboard_container.setVisible(True)
            dashboard_signature = self._dashboard_content_signature_for(valid_books, style)
            dashboard_is_empty = self.active_layout.count() == 0 and self.quick_layout.count() == 0
            if dashboard_is_empty or dashboard_signature != getattr(self, "_dashboard_content_signature", None):
                self._clear_dashboard_layouts()
                self._dashboard_content_signature = dashboard_signature
                self._fill_dashboard_slots(valid_books, style)
            else:
                self._sync_dashboard_splitter_sizes(style)

        else:
            self.dashboard_container.setVisible(False)
        # (has_active_books logic removed as visible is always true for default view)

    def _update_item_widget(
        self,
        item,
        filename,
        last_page,
        status,
        style_settings=None,
        book=None,
        sort_key=None,
        document_format=None,
        last_location=None,
    ):
        """辅助函数：更新列表项的显示内容（含标签颜色）"""

        # Modern List Style
        # 根据当前排序模式生成右侧信息
        extra_info = ""
        try:
            # 重新获取排序键 (如果没有传递 style_settings，尝试获取)
            s = style_settings or self.app.repository.get_style_settings()
            active_sort_key = sort_key or s.sort_by
            
            # 优先复用上游已拿到的 book，避免每个列表项重复查库。
            filepath = item.data(Qt.ItemDataRole.UserRole)
            current_book = book or self.app.repository.get_book(filepath)
            current_document_format = str(
                document_format
                or getattr(current_book, "document_format", "")
                or ("epub" if str(filepath).lower().endswith(".epub") else "pdf")
            ).lower()
            current_last_location = str(last_location if last_location is not None else getattr(current_book, "last_location", "") if current_book else "")
            
            if current_book:
                now = datetime.datetime.now()
                
                def get_duration_str(dt_obj):
                    diff = now - dt_obj
                    days = diff.days
                    seconds = diff.seconds
                    if days > 365: return f"{days//365}年前"
                    if days > 30: return f"{days//30}个月前"
                    if days > 0: return f"{days}天前"
                    if seconds > 3600: return f"{seconds//3600}小时前"
                    if seconds > 60: return f"{seconds//60}分钟前"
                    return "刚刚"

                if active_sort_key == "import_time":
                    # 显示 YYYY/MM/DD + (时长)
                    try:
                        ts = float(current_book.created_at)
                        dt = datetime.datetime.fromtimestamp(ts)
                        date_str = dt.strftime("%Y/%m/%d")
                        dur_str = get_duration_str(dt)
                        extra_info = f"{date_str} ({dur_str})"
                    except: extra_info = ""
                elif active_sort_key == "ocr_status":
                    # [修改] 中文状态映射
                    status_map = {
                        "structured": "资源完整",
                        "text_only": "仅文字",
                        "toc_only": "仅目录",
                        "image": "纯图片",
                        "error": "错误",
                        "none": "无信息"
                    }
                    extra_info = status_map.get(status, status.upper())
                elif active_sort_key == "last_accessed":
                    # [修改] 若未阅读(last_page=0)则显示无
                    if last_page == 0 and not (current_document_format == "epub" and current_last_location.strip()):
                        extra_info = "无"
                    else:
                        # 显示 时长 + (具体时间)
                        try:
                            ts = float(current_book.last_accessed)
                            dt = datetime.datetime.fromtimestamp(ts)
                            dur_str = get_duration_str(dt)
                            # 如果是今天，显示 (HH:MM)，否则显示短日期
                            if (now - dt).days < 1 and dt.day == now.day:
                                time_part = dt.strftime("%H:%M")
                                extra_info = f"{dur_str} ({time_part})"
                            else:
                                date_part = dt.strftime("%m/%d")
                                extra_info = f"{dur_str} ({date_part})"
                        except: extra_info = ""
                elif active_sort_key == "open_count":
                    count = current_book.interaction_stats.get("open_count", 0)
                    extra_info = f"{count} 次打开"
                elif active_sort_key == "filename":
                    # 书名首字母 (支持汉字拼音)
                    if filename: 
                        first_char = filename[0]
                        if HAS_PYPINYIN and _pypinyin is not None and _PinyinStyle is not None:
                            # 获取拼音首字母
                            py_list = _pypinyin(first_char, style=_PinyinStyle.FIRST_LETTER)
                            if py_list:
                                first_letter = py_list[0][0] if py_list[0] else ""
                                extra_info = str(first_letter).upper()
                            else:
                                extra_info = first_char.upper()
                        else:
                            extra_info = first_char.upper()
        except:
            current_book = book if book is not None else None
            filepath = item.data(Qt.ItemDataRole.UserRole)
            current_document_format = str(document_format or ("epub" if str(filepath).lower().endswith(".epub") else "pdf")).lower()
            current_last_location = str(last_location or "")

        # 使用自定义的 BookListItemWidget 替代手动布局
        container = BookListItemWidget(
            filename,
            last_page,
            status,
            item.data(Qt.ItemDataRole.UserRole),
            self,
            style_settings,
            str(extra_info or ""),
            str(getattr(current_book, "rag_index_status", "none") if current_book else "none"),
            current_document_format,
            current_last_location,
        )
        hint = container.sizeHint()
        viewport_width = max(240, int(self.book_list.viewport().width()) - 18)
        hint.setWidth(viewport_width)
        item.setSizeHint(hint)
        self.book_list.setItemWidget(item, container)

    def _trigger_lazy_scan(self, filepath):
        """启动后台扫描任务 (Refactored to use BookService)"""
        normalized = str(filepath or "")
        if not normalized:
            return False
        if os.path.splitext(normalized)[1].lower() == ".epub":
            book = self.app.repository.get_book(normalized)
            if book:
                book.structure_status = getattr(book, "structure_status", None) or book.structure_status
            return False

        if normalized in self._pending_lazy_scans:
            return False

        # 使用 BookService 创建符合 UI 接口的 Worker
        # app.book_service 必须在 MainWindow 初始化
        if hasattr(self.app, 'book_service'):
            worker = self.app.book_service.create_scan_worker(normalized)
            worker.signals.result.connect(self._on_scan_finished)
            self._pending_lazy_scans.add(normalized)
            self.scan_thread_pool.start(worker)
            return True
        else:
            print("Error: BookService not initialized")
            return False

    def _on_scan_finished(self, filepath, status):
        """扫描完成的回调"""
        normalized = str(filepath or "")
        if normalized:
            self._pending_lazy_scans.discard(normalized)

        if status == "error": return

        # 1. 更新数据库 (Delegate to Service)
        self.app.book_service.handle_scan_result(filepath, status)

        # 2. 实时更新界面 (无需刷新整个列表)
        for i in range(self.book_list.count()):
            item = self.book_list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == filepath:
                filename = os.path.basename(filepath)
                # 获取当前阅读进度
                book = self.app.repository.get_book(filepath)
                last_page = book.last_page if book else 0

                self._update_item_widget(item, filename, last_page, status, book=book)
                break

    def refresh_book_entry(self, filepath: str) -> bool:
        clean_path = str(filepath or "").strip()
        if not clean_path:
            return False

        book = self.app.repository.get_book(clean_path)
        if book is None:
            return False

        updated = False
        for i in range(self.book_list.count()):
            item = self.book_list.item(i)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == clean_path:
                filename = os.path.basename(clean_path)
                status = getattr(getattr(book, "structure_status", None), "value", "none")
                self._update_item_widget(
                    item,
                    filename,
                    int(getattr(book, "last_page", 0) or 0),
                    status,
                    style_settings=self.app.repository.get_style_settings(),
                    book=book,
                )
                updated = True
                break

        if hasattr(self, "_current_valid_books"):
            try:
                style = self.app.repository.get_style_settings()
                self._update_dashboard_only(self._current_valid_books, style)
            except Exception:
                pass

        return updated

    def filter_books(self):
        # 简单触发重绘，因为 filter 逻辑已经集成到 refresh_book_list 中了
        self.refresh_book_list(self.current_collection_id)

    def refresh(self):
        self.refresh_collections()
        self.refresh_book_list(self.current_collection_id)

    def apply_shortcuts(self):
        """从全局设置读取快捷键，并绑定到书架页动作上。"""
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

        if hasattr(self, "_shortcuts"):
            for sc in self._shortcuts:
                try:
                    sc.setEnabled(False)
                    sc.deleteLater()
                except Exception:
                    pass
        self._shortcuts = []

        def bind(key: str, fallback: list[str], handler):
            for seq in get_list(key, fallback):
                try:
                    sc = QShortcut(QKeySequence(seq), self)
                    sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
                    sc.activated.connect(handler)
                    self._shortcuts.append(sc)
                except Exception:
                    pass

        bind("bookshelf.open_selected", ["Return", "Enter"], self.open_selected_book)
        bind("bookshelf.delete_selected", ["Delete", "Backspace"], self.delete_selected_book)
        bind("bookshelf.refresh", ["F5"], self.refresh)
        bind("bookshelf.new_collection", ["Ctrl+Shift+N"], self.create_new_collection)
        bind("bookshelf.rename_collection", ["F2"], self.rename_selected_collection)

    def focus_search(self):
        if hasattr(self, "search_bar"):
            self.search_bar.setFocus()
            try:
                self.search_bar.selectAll()
            except Exception:
                pass

    def open_selected_book(self):
        item = self.book_list.currentItem() if hasattr(self, "book_list") else None
        if not item:
            return
        self.on_book_double_clicked(item)

    def delete_selected_book(self):
        item = self.book_list.currentItem() if hasattr(self, "book_list") else None
        if not item:
            return
        self.remove_book_from_library(item)

    def rename_selected_collection(self):
        if not hasattr(self, "collections_tree"):
            return
        selected_item = self.collections_tree.currentItem()
        if not selected_item:
            return
        coll_id = selected_item.data(0, Qt.ItemDataRole.UserRole)
        if not coll_id or coll_id == "default":
            return
        self.rename_collection_action(coll_id, self._get_collection_display_name(selected_item))

    def refresh_collections(self):
        self.collections_tree.clear()

        # [新增] 顶部留白，增加呼吸感
        top_spacer = QTreeWidgetItem(self.collections_tree)
        top_spacer.setFlags(Qt.ItemFlag.NoItemFlags)
        top_spacer.setSizeHint(0, QSize(0, 15))

        collections = self.app.repository.get_collections()
        
        # Calculate Inbox (Books in default but not in any user collection)
        default_coll = next((c for c in collections if c.id == 'default'), None)
        
        # [Fix] Consistency Check: Only count books that have metadata (exist in repository)
        # This resolves the discrepancy where sidebar shows '3' but list shows '2' due to ghost entries in collection.
        raw_all_paths = set(default_coll.book_paths) if default_coll else set()
        valid_all_paths = {p for p in raw_all_paths if self.app.repository.get_book(p)}
        missing_sync_count = len(self.app.repository.get_missing_book_sync_entries())
        
        user_colls = [c for c in collections if c.id != 'default']
        categorized_books = set()
        for c in user_colls:
            categorized_books.update(c.book_paths)
            
        # 安全地计算差集 (使用验证过的路径)
        # Inbox = Valid All Books - Categorized Books
        # Note: categorized books might also contain ghosts, but since we rely on set diff from 'valid_all_paths', 
        # ghosts in categorized_books won't affect the result (they aren't in valid_all_paths anyway).
        inbox_count = len(valid_all_paths - categorized_books)
        
        # 1. 智能库区 (Library)
        # 固定项: 全部书籍
        if default_coll:
            item = QTreeWidgetItem(self.collections_tree)
            item.setData(0, Qt.ItemDataRole.UserRole, 'default')
            item.setData(0, COLLECTION_NAME_ROLE, "全部书籍")
            item.setData(0, Qt.ItemDataRole.DisplayRole, "")
            total_default_count = len(valid_all_paths) + missing_sync_count
            self._set_sidebar_item_widget(item, "📚", "全部书籍", total_default_count)
            if self.current_collection_id == 'default':
                self.collections_tree.setCurrentItem(item)

        # 固定项: 待整理 (Inbox)
        if inbox_count > 0: # 只有当有待整理书籍时才显示，或者总是显示
            inbox_item = QTreeWidgetItem(self.collections_tree)
            inbox_item.setData(0, Qt.ItemDataRole.UserRole, 'inbox')
            inbox_item.setData(0, COLLECTION_NAME_ROLE, "待整理")
            inbox_item.setData(0, Qt.ItemDataRole.DisplayRole, "")
            self._set_sidebar_item_widget(inbox_item, "📥", "待整理", inbox_count)
            if self.current_collection_id == 'inbox':
                self.collections_tree.setCurrentItem(inbox_item)

        # 间隔行 (Spacer)
        spacer = QTreeWidgetItem(self.collections_tree)
        spacer.setFlags(Qt.ItemFlag.NoItemFlags)
        spacer.setSizeHint(0, QSize(0, 20)) # 20px 空隙

        # 2. 分区标题: MY SHELVES (带 + 按钮)
        header_item = QTreeWidgetItem(self.collections_tree)
        header_item.setFlags(Qt.ItemFlag.NoItemFlags) # 不可选中
        # 渲染标题头 (标题 + 加号)
        header_widget = QWidget()
        h_layout = QHBoxLayout(header_widget)
        h_layout.setContentsMargins(10, 0, 5, 0)
        lbl = QLabel("MY SHELVES")
        lbl.setStyleSheet("color: #5c6370; font-weight: bold; font-size: 11px; letter-spacing: 1px;")
        h_layout.addWidget(lbl)
        h_layout.addStretch()
        
        # 添加按钮 (可交互)
        add_btn = QPushButton("+")
        add_btn.setFixedSize(20, 20)
        add_btn.setToolTip("新建收纳集")
        add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_btn.setStyleSheet("""
            QPushButton { border: none; color: #5c6370; font-weight: bold; font-size: 16px; background: transparent; } 
            QPushButton:hover { color: #d1d5db; }
        """)
        add_btn.clicked.connect(self.create_new_collection)
        h_layout.addWidget(add_btn)
        
        self.collections_tree.setItemWidget(header_item, 0, header_widget)

        # 3. 用户收纳集
        user_colls = [c for c in collections if c.id != 'default']
        for coll in user_colls:
            item = QTreeWidgetItem(self.collections_tree)
            item.setData(0, Qt.ItemDataRole.UserRole, coll.id)
            item.setData(0, COLLECTION_NAME_ROLE, coll.name)
            item.setData(0, Qt.ItemDataRole.DisplayRole, "")
            # Filter valid for sub-collections too
            valid_coll_count = len([p for p in coll.book_paths if self.app.repository.get_book(p)])
            self._set_sidebar_item_widget(item, "#", coll.name, valid_coll_count)
            
            if self.current_collection_id == coll.id:
                self.collections_tree.setCurrentItem(item)

    def _set_sidebar_item_widget(self, item, icon_text, name, count):
        """渲染侧边栏的单行 (Icon - Name - Spacer - Count)"""
        widget = QWidget()
        # 移除 Widget 背景以透出 selection 状态
        widget.setStyleSheet("background-color: transparent;")
        
        layout = QHBoxLayout(widget)
        layout.setContentsMargins(5, 8, 5, 8) # 增加高度
        layout.setSpacing(10)
        
        # 左侧图标 (用文字模拟)
        icon_lbl = QLabel(icon_text)
        icon_lbl.setProperty("class", "text-secondary")
        icon_lbl.setStyleSheet("font-size: 14px; background-color: transparent;")
        icon_lbl.setFixedWidth(20)
        layout.addWidget(icon_lbl)
        
        # 名称
        name_lbl = QLabel(name)
        # 移除硬编码颜色
        name_lbl.setStyleSheet("background-color: transparent; font-size: 14px;")
        layout.addWidget(name_lbl)
        
        layout.addStretch()
        
        # 数量气泡
        count_lbl = QLabel(str(count))
        count_lbl.setProperty("class", "text-secondary")
        count_lbl.setStyleSheet("""
            font-size: 12px; 
            font-weight: bold;
            padding-right: 5px;
            background-color: transparent;
        """)
        layout.addWidget(count_lbl)
        
        # 必须设置 Item 的 sizeHint 否则 Widget 可能会被挤压或重叠
        item.setSizeHint(0, QSize(200, 40)) 
        self.collections_tree.setItemWidget(item, 0, widget)

    def _get_collection_display_name(self, item: QTreeWidgetItem) -> str:
        if not item:
            return ""
        stored = item.data(0, COLLECTION_NAME_ROLE)
        if isinstance(stored, str) and stored:
            return stored
        text = item.text(0)
        return text if text else ""

    def on_collection_selected(self, item, column):
        # 只有携带 UserRole 数据的才是有效项 (跳过标题和空隙)
        coll_id = item.data(0, Qt.ItemDataRole.UserRole)
        if coll_id:
            self.current_collection_id = coll_id
            self.refresh_book_list(self.current_collection_id)

    def on_book_double_clicked(self, item):
        filepath = item.data(Qt.ItemDataRole.UserRole)
        if str(filepath).startswith("__missing_sync__:"):
            book_id = str(filepath).split(":", 1)[1].strip()
            payload = self.app.repository.get_missing_book_sync_entry(book_id) if hasattr(self.app, "repository") else None
            if not payload:
                QMessageBox.information(self, "缺失书籍", "该缺失书籍占位信息已失效，请刷新。")
                return

            filename = str(payload.get("book.filename", "")).strip() or f"缺失书籍-{book_id[:8]}"
            bookmarks = payload.get("book.bookmarks", [])
            if not isinstance(bookmarks, list):
                bookmarks = []
            bookmark_lines = []
            for entry in bookmarks[:20]:
                if not isinstance(entry, dict):
                    continue
                page = entry.get("page", "?")
                title = str(entry.get("title", "")).strip() or f"第 {page} 页"
                bookmark_lines.append(f"- p{page}: {title}")

            detail_lines = [
                f"书名: {filename}",
                f"书籍ID: {book_id}",
                "本地未找到对应文件路径。请手动导入同名书籍，系统会自动绑定同步数据。",
                "",
                "同步书签:",
            ]
            if bookmark_lines:
                detail_lines.extend(bookmark_lines)
            else:
                detail_lines.append("- 无")

            QMessageBox.information(self, "缺失书籍占位", "\n".join(detail_lines))
            return

        if filepath:
            book = self.app.repository.get_book(filepath)
            page = book.last_page if book else 0
            self.app.show_viewer(filepath, page)

    def open_new_pdf(self):
        self.open_new_book()

    def open_new_book(self):
        filepaths, _ = QFileDialog.getOpenFileNames(
            self,
            "选择书籍文件 (可多选)",
            "",
            "Books (*.pdf *.epub);;PDF Files (*.pdf);;EPUB Files (*.epub)",
        )
        if not filepaths:
            return

        added_count = 0
        duplicate_count = 0
        for filepath in filepaths:
            if self.app.repository.migrate_book_path_for_import(filepath, save_immediately=False):
                added_count += 1
                if self.current_collection_id and self.current_collection_id not in ['default', 'inbox']:
                    self.app.repository.move_book_to_collection(filepath, self.current_collection_id)
                continue

            # 检查是否已存在
            if self.app.repository.get_book(filepath):
                self.app.repository.bind_missing_book_sync_entry_for_filepath(filepath, save_immediately=False)
                duplicate_count += 1
                continue

            document_format = "epub" if os.path.splitext(str(filepath))[1].lower() == ".epub" else "pdf"
            self.app.repository.upsert_book(filepath, last_page=0, document_format=document_format)
            added_count += 1

            # 如果当前选中了特定收纳集，也将书籍添加到该收纳集 (跳过 default 和 inbox)
            if self.current_collection_id and self.current_collection_id not in ['default', 'inbox']:
                self.app.repository.move_book_to_collection(filepath, self.current_collection_id)

        self.refresh()
        
        # 交互优化
        if duplicate_count > 0:
            if len(filepaths) == 1:
                QMessageBox.information(self, "提示", "书库中已存在该书籍。")
            else:
                QMessageBox.information(self, "导入完成", f"成功导入 {added_count} 本。\n({duplicate_count} 本已存在，已跳过)")
        elif added_count == 1:
             first_path = str(filepaths[0])
             first_book = self.app.repository.get_book(first_path)
             first_page = int(getattr(first_book, "last_page", 0) or 0) if first_book else 0
             self.app.show_viewer(first_path, first_page)
        elif added_count > 0:
            QMessageBox.information(self, "导入完成", f"已批量导入 {added_count} 本书籍。")

    # [新增] 快速访问槽位点击
    def open_book_from_quick_access(self, filepath: str):
        raw_path = str(filepath or "").strip()
        if not raw_path:
            return

        if raw_path.startswith("__missing_sync__:"):
            book_id = raw_path.split(":", 1)[1].strip()
            payload = self.app.repository.get_missing_book_sync_entry(book_id) if hasattr(self.app, "repository") else None
            if not payload:
                QMessageBox.information(self, "缺失书籍", "该缺失书籍占位信息已失效，请刷新。")
                return

            filename = str(payload.get("book.filename", "")).strip() or f"缺失书籍-{book_id[:8]}"
            QMessageBox.information(
                self,
                "缺失书籍占位",
                f"《{filename}》当前仅有同步占位信息，尚无本地文件。\n"
                "请先在书库导入对应书籍文件，再从快速访问打开。",
            )
            return

        if not os.path.isfile(raw_path):
            QMessageBox.warning(
                self,
                "文件不存在",
                "该快速访问书籍的本地文件已不存在，请替换槽位或重新导入该书籍。",
            )
            return

        last_page = 0
        if hasattr(self.app, 'repository'):
            book = self.app.repository.get_book(raw_path)
            if book:
                last_page = int(getattr(book, "last_page", 0) or 0)
        self.app.show_viewer(raw_path, last_page)

    def on_quick_access_slot_clicked(self, index):
        candidates = []
        for i in range(self.book_list.count()):
            raw = self.book_list.item(i).data(Qt.ItemDataRole.UserRole)
            path = str(raw or "").strip()
            if (not path) or path.startswith("__missing_sync__:"):
                continue
            if not os.path.isfile(path):
                continue
            candidates.append(path)

        if not candidates:
            QMessageBox.information(self, "书库为空", "请先导入书籍到书库。")
            return

        display_items = [os.path.basename(p) for p in candidates]
        item, ok = QInputDialog.getItem(self, "添加快速访问", "选择一本书籍:", display_items, 0, False)
        if ok and item:
            # 查找完整路径
            full_path = ""
            for p in candidates:
                if os.path.basename(p) == item:
                    full_path = p
                    break
            
            if full_path:
                self.save_quick_access_slot(index, full_path)

    def clear_quick_access_slot(self, index):
        self.save_quick_access_slot(index, "")

    def save_quick_access_slot(self, index, path):
        s = self.app.repository.get_style_settings()
        slots = list(s.quick_access_slots) # Copy to avoid reference issues
        while len(slots) <= index: slots.append("")
        
        slots[index] = path
        s.quick_access_slots = slots
        
        self.app.repository.save_style_settings(s)
        self.refresh() # Re-render widgets

    # --- 右键菜单逻辑 ---

    def show_collection_context_menu(self, position):
        menu = QMenu()
        action_new = QAction("新建收纳集", self)
        action_new.triggered.connect(self.create_new_collection)
        menu.addAction(action_new)

        selected_item = self.collections_tree.itemAt(position)
        if selected_item:
            coll_id = selected_item.data(0, Qt.ItemDataRole.UserRole)
            if coll_id != 'default':
                # 重命名
                action_rename = QAction("重命名", self)
                current_name = self._get_collection_display_name(selected_item)
                # QAction.triggered 会传入 checked(bool)，需要显式接收避免覆盖默认参数
                action_rename.triggered.connect(
                    lambda checked=False, cid=coll_id, name=current_name: self.rename_collection_action(cid, name)
                )
                menu.addAction(action_rename)
                
                action_delete = QAction("删除收纳集", self)
                action_delete.triggered.connect(lambda: self.delete_collection(coll_id))
                menu.addAction(action_delete)
        menu.exec(QCursor.pos())

    def create_new_collection(self):
        name, ok = QInputDialog.getText(self, "新建收纳集", "请输入名称:")
        if ok and name:
            if self.app.repository.create_collection(name):
                self.refresh_collections()
            else:
                QMessageBox.warning(self, "错误", "该名称已存在或无效。")

    def rename_collection_action(self, coll_id, current_name):
        # 通过位置参数传入默认文本，兼容 PySide6 对该静态方法的绑定差异
        name, ok = QInputDialog.getText(
            self, "重命名收纳集", "请输入新名称:", QLineEdit.EchoMode.Normal, str(current_name)
        )
        if ok and name and name != current_name:
            if self.app.repository.rename_collection(coll_id, name):
                self.refresh_collections()
            else:
                QMessageBox.warning(self, "错误", "重命名失败，名称可能已存在。")

    def delete_collection(self, collection_id):
        reply = QMessageBox.question(self, "确认删除", "确定要删除这个收纳集吗？\n（不会删除里面的书籍文件）")
        if reply == QMessageBox.StandardButton.Yes:
            if self.app.repository.delete_collection(collection_id):
                self.current_collection_id = 'default'
                self.refresh()

    def show_book_context_menu(self, position):
        item = self.book_list.itemAt(position)
        if not item:
            return
        filepath = item.data(Qt.ItemDataRole.UserRole)

        if str(filepath).startswith("__missing_sync__:"):
            menu = QMenu()
            book_id = str(filepath).split(":", 1)[1].strip()
            action_view = QAction("查看同步占位信息", self)
            action_view.triggered.connect(lambda: self.on_book_double_clicked(item))
            menu.addAction(action_view)

            action_delete_missing = QAction("删除缺失书籍占位", self)
            action_delete_missing.triggered.connect(
                lambda checked=False, bid=book_id: self.remove_missing_book_placeholder(bid)
            )
            menu.addAction(action_delete_missing)

            menu.exec(QCursor.pos())
            return

        self._show_book_context_menu_for_path(filepath, item)

    def _show_book_context_menu_for_path(self, filepath, item=None):
        menu = QMenu()
        book = self.app.repository.get_book(filepath)
        status = book.structure_status.value if book else 'none'
        document_format = str(getattr(book, "document_format", "pdf") or "pdf").lower() if book else "pdf"

        # 1. 全局 OCR 选项 (仅对非 structured 开放)
        if document_format != "epub" and status in ["text_only", "image", "structured", "toc_only"]:
            label_texta = "执行OCR处理"
            if status in ["structured", "text_only"]:
                label_texta = "重构OCR文本"
            ocr_service = getattr(self.app, "ocr_service", None)
            action_enabled = True
            if ocr_service is not None:
                current_file = str(getattr(ocr_service, "current_file", "") or "")
                try:
                    same_current = (
                        bool(current_file)
                        and os.path.normcase(os.path.abspath(current_file))
                        == os.path.normcase(os.path.abspath(str(filepath or "")))
                    )
                except Exception:
                    same_current = current_file == str(filepath or "")
                is_current_running = bool(same_current and ocr_service.is_running())
                is_queued = False
                queued_fn = getattr(ocr_service, "is_queued", None)
                if callable(queued_fn):
                    is_queued = bool(queued_fn(filepath))
                if is_current_running:
                    label_texta = "OCR 正在处理"
                    action_enabled = False
                elif is_queued:
                    label_texta = "已加入 OCR 队列"
                    action_enabled = False
                elif ocr_service.is_running():
                    label_texta = "添加到 OCR 队列"
            action_ocr = QAction(label_texta, self)
            action_ocr.setEnabled(action_enabled)
            action_ocr.triggered.connect(lambda: self.trigger_ocr_task(filepath))
            menu.addAction(action_ocr)

        if document_format != "epub":
            deskew_label, deskew_enabled, deskew_tip = self._deskew_menu_state(
                filepath,
                status,
                document_format,
            )
            action_deskew = QAction(deskew_label, self)
            action_deskew.setEnabled(deskew_enabled)
            action_deskew.setToolTip(deskew_tip)
            action_deskew.triggered.connect(lambda: self.trigger_deskew_task(filepath))
            menu.addAction(action_deskew)

        # [修改] 2. 构造/重构目录选项
        # 适用范围扩大：
        # - text_only: 构造目录
        # - image: 构造目录 (OCR辅助)
        # - structured: 重构目录 (修正原有目录)
        # - toc_only: 重构目录 (修正原有目录)
        if document_format != "epub" and status in ["text_only", "image", "structured", "toc_only"]:

            # 根据状态显示不同的文字，更人性化
            label_text = "构造目录结构 (手动辅助)"
            if status in ["structured", "toc_only"]:
                label_text = "重构目录结构 (覆盖原目录)"

            action_toc = QAction(label_text, self)
            action_toc.triggered.connect(lambda: self.open_toc_construction_flow(filepath, status))
            menu.addAction(action_toc)

        rag_status = str(getattr(book, "rag_index_status", "none") or "none") if book else "none"

        action_vector = None
        vector_mode = "rebuild" if rag_status in {"indexed", "stale", "broken"} else "index"
        ocr_pipeline_active = self._is_ocr_pipeline_active()
        vector_label = (
            self.POST_OCR_VECTOR_LABEL
            if ocr_pipeline_active
            else ("重构向量索引" if vector_mode == "rebuild" else "开始向量化")
        )
        action_vector = QAction(vector_label, self)
        action_vector.triggered.connect(lambda mode=vector_mode: self.trigger_vector_task(filepath, mode=mode))
        menu.addAction(action_vector)

        if rag_status == "indexing" or ocr_pipeline_active:
            if action_vector is not None:
                action_vector.setEnabled(False)

        menu.addSeparator()

        action_open = QAction("打开文件所在位置", self)
        action_open.triggered.connect(lambda: self.open_file_location(filepath))
        menu.addAction(action_open)

        collection_id = getattr(self, "current_collection_id", None)
        if collection_id and collection_id not in ["default", "inbox"]:
            collection = self.app.repository.get_collection_by_id(collection_id)
            if collection and filepath in collection.book_paths:
                action_remove_from_collection = QAction("移出该收纳集", self)
                action_remove_from_collection.triggered.connect(
                    lambda: self.remove_book_from_collection(filepath, collection_id)
                )
                menu.addAction(action_remove_from_collection)

        action_delete = QAction("从书库中移除", self)
        if item is not None:
            action_delete.triggered.connect(lambda: self.remove_book_from_library(item))
        else:
            action_delete.triggered.connect(lambda: self.remove_book_from_library_by_path(filepath))
        menu.addAction(action_delete)

        menu.exec(QCursor.pos())

    def _exam_mode_service(self):
        return getattr(self.app, "exam_mode_service", None)

    def _open_exam_mode_dashboard(self, filepath):
        dialog = ExamModeDashboardDialog(self, filepath, self)
        dialog.exec()

    def _send_exam_intent_to_conversation(
        self,
        filepath,
        intent: str,
        *,
        payload: dict | None = None,
        label: str = "",
    ) -> bool:
        clean_path = str(filepath or "").strip()
        if not clean_path:
            QMessageBox.information(self, "应试模式", "请先打开一本主教材或习题分册。")
            return False
        app = getattr(self, "app", None)
        if app is None:
            return False
        viewer = getattr(app, "viewer_window", None)
        current_path = str(getattr(viewer, "pdf_filepath", "") or "").strip() if viewer is not None else ""
        try:
            same_book = bool(
                current_path
                and os.path.normcase(os.path.normpath(current_path)) == os.path.normcase(os.path.normpath(clean_path))
            )
        except Exception:
            same_book = current_path == clean_path
        if not same_book:
            try:
                app.show_viewer(clean_path, 0)
            except Exception as exc:
                QMessageBox.warning(self, "应试模式", f"打开书籍失败:\n{exc}")
                return False
            viewer = getattr(app, "viewer_window", None)
        dispatch_fn = getattr(viewer, "dispatch_exam_intent_to_chat", None) if viewer is not None else None
        if not callable(dispatch_fn):
            QMessageBox.warning(self, "应试模式", "当前阅读器未提供应试对话入口。")
            return False
        return bool(dispatch_fn(clean_path, str(intent or ""), payload=dict(payload or {}), label=str(label or "")))

    def _book_id_for_path(self, filepath) -> str:
        repo = getattr(self.app, "repository", None)
        if repo is None:
            return ""
        lookup = getattr(repo, "filepath_to_book_id", None)
        if callable(lookup):
            try:
                return str(lookup(filepath) or "").strip()
            except Exception:
                pass
        try:
            book = repo.get_book(filepath)
        except Exception:
            book = None
        return str(getattr(book, "book_id", "") or "").strip()

    def _book_title_for_path(self, filepath) -> str:
        repo = getattr(self.app, "repository", None)
        book = None
        if repo is not None:
            try:
                book = repo.get_book(filepath)
            except Exception:
                book = None
        custom_title = str(getattr(book, "custom_title", "") or "").strip()
        return custom_title or os.path.basename(str(filepath or "")) or "教材"

    def _book_title_for_id(self, book_id: str) -> str:
        repo = getattr(self.app, "repository", None)
        if repo is None:
            return str(book_id or "")
        filepath = ""
        lookup = getattr(repo, "book_id_to_filepath", None)
        if callable(lookup):
            try:
                filepath = str(lookup(book_id) or "")
            except Exception:
                filepath = ""
        if filepath:
            return self._book_title_for_path(filepath)
        return str(book_id or "")

    def _profile_id(self) -> str:
        repo = getattr(self.app, "repository", None)
        get_profile_id = getattr(repo, "get_profile_id", None)
        if callable(get_profile_id):
            try:
                return str(get_profile_id() or "__guest__")
            except Exception:
                pass
        return "__guest__"

    def _status_label(self, status: str) -> str:
        return {
            "draft": "草稿",
            "initializing": "初始化中",
            "needs_confirmation": "待确认",
            "active": "已启用",
            "archived": "已归档",
        }.get(str(status or "").strip(), str(status or "未知"))

    def _select_exam_profile(self, title: str, profiles: list):
        rows = list(profiles or [])
        if not rows:
            return None
        if len(rows) == 1:
            return rows[0]
        labels = {}
        for index, profile in enumerate(rows, start=1):
            main_title = self._book_title_for_id(str(getattr(profile, "main_book_id", "") or ""))
            label = f"{index}. {getattr(profile, 'name', '') or '未命名档案'} - {main_title} - {self._status_label(getattr(profile, 'status', ''))}"
            labels[label] = profile
        item, ok = QInputDialog.getItem(self, title, "选择考试档案:", list(labels.keys()), 0, False)
        if not ok:
            return None
        return labels.get(item)

    def _archive_exam_profile_quietly(self, service, exam_id: str):
        archive_fn = getattr(service, "archive_exam_profile", None)
        if not callable(archive_fn):
            return
        try:
            archive_fn(exam_id, archived=True)
        except Exception:
            pass

    def _recover_empty_exam_profile(self, filepath, service, profile) -> bool:
        profile_name = str(getattr(profile, "name", "") or "当前考试档案").strip()
        reply = QMessageBox.question(
            self,
            "应试模式",
            f"《{profile_name}》没有可确认的章节计划，通常是初始化信息过少、空缺或上次初始化未完成。\n\n是否重新填写信息并创建新的考试档案？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return False

        self._archive_exam_profile_quietly(service, str(getattr(profile, "exam_id", "") or ""))
        return bool(self._create_exam_profile_for_book(filepath))

    def _select_exam_chapter_plan(self, service, exam_id: str, title: str):
        try:
            plans = [plan for plan in service.list_chapter_plans(exam_id) if getattr(plan, "user_confirmed", False)]
        except Exception as exc:
            QMessageBox.warning(self, "应试模式", f"读取章节计划失败:\n{exc}")
            return None
        if not plans:
            QMessageBox.information(self, "应试模式", "当前考试档案还没有已确认的章节计划。")
            return None
        labels = {}
        for index, plan in enumerate(plans, start=1):
            page_text = self._format_page_range(getattr(plan, "page_start", None), getattr(plan, "page_end", None))
            weight = float(getattr(plan, "weight_percent", 0.0) or 0.0)
            suffix = f" / {page_text}" if page_text else ""
            label = f"{index}. {getattr(plan, 'title', '') or getattr(plan, 'chapter_id', '')}{suffix} / {weight:.1f}%"
            labels[label] = plan
        item, ok = QInputDialog.getItem(self, title, "选择章节:", list(labels.keys()), 0, False)
        if not ok:
            return None
        return labels.get(item)

    def _active_exam_profiles_for_book(self, book_id: str) -> list:
        service = self._exam_mode_service()
        if service is None:
            return []
        clean_book_id = str(book_id or "").strip()
        result = []
        try:
            profiles = service.repository.list_exam_profiles(self._profile_id())
        except Exception:
            profiles = []
        for profile in profiles:
            if str(getattr(profile, "status", "") or "") != "active":
                continue
            if str(getattr(profile, "main_book_id", "") or "") == clean_book_id:
                result.append(profile)
                continue
            try:
                bindings = service.repository.list_book_bindings(profile.exam_id)
            except Exception:
                bindings = []
            for binding in bindings:
                if (
                    str(getattr(binding, "status", "") or "") == "active"
                    and str(getattr(binding, "workbook_book_id", "") or "") == clean_book_id
                ):
                    result.append(profile)
                    break
        return result

    def _create_exam_profile_for_book(self, filepath):
        service = self._exam_mode_service()
        if service is None:
            QMessageBox.warning(self, "应试模式", "应试模式服务未初始化。")
            return False
        book_id = self._book_id_for_path(filepath)
        if not book_id:
            QMessageBox.warning(self, "应试模式", "无法识别当前书籍。")
            return False

        dialog = ExamProfileDialog(
            self._book_title_for_path(filepath),
            self,
            repository=getattr(self.app, "repository", None),
            current_book_id=book_id,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        payload = dialog.payload()
        if not payload.get("name"):
            QMessageBox.warning(self, "应试模式", "档案名称不能为空。")
            return False

        try:
            profile = service.create_exam_profile(book_id, **payload)
            analysis = service.initialize_exam_profile(profile.exam_id)
        except Exception as exc:
            QMessageBox.warning(self, "应试模式", f"创建考试档案失败:\n{exc}")
            return False

        if not list(getattr(analysis, "chapter_plans", []) or []):
            self._archive_exam_profile_quietly(service, str(getattr(profile, "exam_id", "") or ""))
            QMessageBox.warning(
                self,
                "应试模式",
                "未生成可确认的章节计划。请补充考试范围、章节重点或题型说明后重新创建考试档案。",
            )
            return False

        preview = self._format_chapter_plan_preview(analysis.chapter_plans, analysis.warnings)
        reply = QMessageBox.question(
            self,
            "确认章节计划",
            f"已生成章节计划:\n\n{preview}\n\n是否确认并启用该考试档案？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            QMessageBox.information(self, "应试模式", "考试档案已保存为待确认状态。")
            return False

        try:
            service.confirm_chapter_plan(profile.exam_id, analysis.chapter_plans)
        except Exception as exc:
            QMessageBox.warning(self, "应试模式", f"确认章节计划失败:\n{exc}")
            return False
        QMessageBox.information(self, "应试模式", "考试档案已启用。")
        return True

    def _edit_exam_profile_for_book(self, filepath):
        service = self._exam_mode_service()
        if service is None:
            QMessageBox.warning(self, "应试模式", "应试模式服务未初始化。")
            return False
        book_id = self._book_id_for_path(filepath)
        if not book_id:
            QMessageBox.warning(self, "应试模式", "无法识别当前书籍。")
            return False
        try:
            profiles = [
                profile for profile in service.list_exam_profiles_for_book(book_id)
                if str(getattr(profile, "status", "") or "") != "archived"
            ]
        except Exception as exc:
            QMessageBox.warning(self, "应试模式", f"读取考试档案失败:\n{exc}")
            return False
        if not profiles:
            QMessageBox.information(self, "应试模式", "当前书籍还没有主教材档案；请通过创建应试会话完成初始化。")
            return False
        profile = self._select_exam_profile("编辑主档案", profiles)
        if profile is None:
            return False

        dialog = ExamProfileDialog(
            self._book_title_for_path(filepath),
            self,
            repository=getattr(self.app, "repository", None),
            current_book_id=book_id,
            profile=profile,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        payload = dialog.payload()
        if not payload.get("name"):
            QMessageBox.warning(self, "应试模式", "档案名称不能为空。")
            return False

        update_fn = getattr(service, "update_exam_profile", None)
        if not callable(update_fn):
            QMessageBox.warning(self, "应试模式", "当前版本不支持编辑考试档案。")
            return False
        try:
            update_fn(profile.exam_id, **payload)
        except Exception as exc:
            QMessageBox.warning(self, "应试模式", f"保存考试档案失败:\n{exc}")
            return False
        QMessageBox.information(self, "应试模式", "主档案信息已更新。")
        return True

    def _reset_exam_profile_for_book(self, filepath):
        service = self._exam_mode_service()
        if service is None:
            QMessageBox.warning(self, "应试模式", "应试模式服务未初始化。")
            return False
        book_id = self._book_id_for_path(filepath)
        if not book_id:
            QMessageBox.warning(self, "应试模式", "无法识别当前书籍。")
            return False
        reset_fn = getattr(service, "reset_exam_data_for_book", None)
        if not callable(reset_fn):
            QMessageBox.warning(self, "应试模式", "当前版本不支持重置考试档案。")
            return False
        title = self._book_title_for_path(filepath)
        reply = QMessageBox.question(
            self,
            "重置考试档案",
            (
                f"确定要重置《{title}》的应试模式数据吗？\n\n"
                "该操作会删除这本书关联的考试档案、章节计划、练习记录、错题、Anki 导出记录和应试对话状态。"
                "\n再次进入应试模式时，将重新进入初始化流程。"
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return False
        try:
            result = reset_fn(book_id)
        except Exception as exc:
            QMessageBox.warning(self, "重置考试档案", f"重置失败:\n{exc}")
            return False
        if not isinstance(result, dict) or not bool(result.get("reset", False)):
            QMessageBox.information(self, "重置考试档案", "当前书籍没有可重置的应试模式数据。")
            return False
        removed_count = int(result.get("removed_count", 0) or 0)
        QMessageBox.information(
            self,
            "重置考试档案",
            f"已重置当前书籍的应试模式数据，共清理 {removed_count} 条记录。\n再次进入应试模式时会重新初始化。",
        )
        return True

    def _initialize_or_confirm_exam_for_book(self, filepath):
        service = self._exam_mode_service()
        if service is None:
            QMessageBox.warning(self, "应试模式", "应试模式服务未初始化。")
            return False
        book_id = self._book_id_for_path(filepath)
        if not book_id:
            QMessageBox.warning(self, "应试模式", "无法识别当前书籍。")
            return False
        try:
            profiles = [
                profile for profile in service.list_exam_profiles_for_book(book_id)
                if str(getattr(profile, "status", "") or "") != "archived"
            ]
        except Exception as exc:
            QMessageBox.warning(self, "应试模式", f"读取考试档案失败:\n{exc}")
            return False
        if not profiles:
            return bool(self._create_exam_profile_for_book(filepath))

        profile = self._select_exam_profile("初始化/确认考试档案", profiles)
        if profile is None:
            return False

        try:
            if profile.status == "draft":
                analysis = service.initialize_exam_profile(profile.exam_id)
                plans = analysis.chapter_plans
                warnings = analysis.warnings
            else:
                plans = service.list_chapter_plans(profile.exam_id)
                warnings = []
        except Exception as exc:
            QMessageBox.warning(self, "应试模式", f"初始化考试档案失败:\n{exc}")
            return False

        if str(getattr(profile, "status", "") or "") == "active":
            preview = self._format_chapter_plan_preview(plans, warnings)
            QMessageBox.information(self, "应试模式", f"该考试档案已启用。\n\n{preview}")
            return True
        if not plans:
            return self._recover_empty_exam_profile(filepath, service, profile)

        preview = self._format_chapter_plan_preview(plans, warnings)
        reply = QMessageBox.question(
            self,
            "确认章节计划",
            f"准备启用该章节计划:\n\n{preview}\n\n是否确认？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return False
        try:
            service.confirm_chapter_plan(profile.exam_id, plans)
        except Exception as exc:
            QMessageBox.warning(self, "应试模式", f"确认章节计划失败:\n{exc}")
            return False
        QMessageBox.information(self, "应试模式", "考试档案已启用。")
        return True

    def _bind_workbook_to_exam(self, filepath):
        service = self._exam_mode_service()
        if service is None:
            QMessageBox.warning(self, "应试模式", "应试模式服务未初始化。")
            return False
        workbook_book_id = self._book_id_for_path(filepath)
        if not workbook_book_id:
            QMessageBox.warning(self, "应试模式", "无法识别当前书籍。")
            return False
        try:
            profiles = [
                profile
                for profile in service.repository.list_exam_profiles(self._profile_id())
                if str(getattr(profile, "status", "") or "") == "active"
                and str(getattr(profile, "main_book_id", "") or "") != workbook_book_id
            ]
        except Exception as exc:
            QMessageBox.warning(self, "应试模式", f"读取考试档案失败:\n{exc}")
            return False
        if not profiles:
            QMessageBox.information(self, "应试模式", "没有可绑定的已启用考试档案。")
            return False
        profile = self._select_exam_profile("绑定习题分册", profiles)
        if profile is None:
            return False
        notes, ok = QInputDialog.getText(self, "绑定习题分册", "备注:", text=self._book_title_for_path(filepath))
        if not ok:
            return False
        try:
            service.bind_workbook(profile.exam_id, workbook_book_id, notes=notes)
        except Exception as exc:
            QMessageBox.warning(self, "应试模式", f"绑定习题分册失败:\n{exc}")
            return False
        QMessageBox.information(self, "应试模式", "已绑定为该考试档案的习题分册。")
        return True

    def _open_exam_mistake_book(self, filepath, exam_id: str | None = None, chapter_id: str | None = None):
        service = self._exam_mode_service()
        if service is None:
            QMessageBox.warning(self, "应试模式", "应试模式服务未初始化。")
            return
        clean_exam_id = str(exam_id or "").strip()
        if not clean_exam_id:
            book_id = self._book_id_for_path(filepath)
            profiles = self._active_exam_profiles_for_book(book_id)
            if not profiles:
                QMessageBox.information(self, "应试模式", "当前书籍还没有关联的已启用考试档案。")
                return
            profile = self._select_exam_profile("错题本", profiles)
            if profile is None:
                return
            clean_exam_id = profile.exam_id
        dialog = MistakeBookDialog(self, clean_exam_id, str(chapter_id or "").strip(), self)
        dialog.exec()

    def _open_exam_source_page(self, book_id: str, page_number, focus_text: str = ""):
        clean_book_id = str(book_id or "").strip()
        if not clean_book_id:
            QMessageBox.information(self, "应试模式", "该记录没有可跳转的来源书籍。")
            return
        repo = getattr(self.app, "repository", None)
        filepath = ""
        lookup = getattr(repo, "book_id_to_filepath", None) if repo is not None else None
        if callable(lookup):
            try:
                filepath = str(lookup(clean_book_id) or "")
            except Exception:
                filepath = ""
        if not filepath:
            QMessageBox.information(self, "应试模式", "来源书籍不在当前书库中。")
            return
        try:
            page_index = max(0, int(page_number or 1) - 1)
        except Exception:
            page_index = 0
        self.app.show_viewer(filepath, page_index)
        clean_focus = str(focus_text or "").strip()
        if clean_focus:
            viewer = getattr(self.app, "viewer_window", None)
            focus_source = getattr(viewer, "focus_source_excerpt", None)
            if callable(focus_source):
                try:
                    focus_source(clean_focus, page_index=page_index)
                except Exception:
                    pass

    def _start_exam_chapter_practice(self, filepath, exam_id: str | None = None, chapter_id: str | None = None):
        service = self._exam_mode_service()
        if service is None:
            QMessageBox.warning(self, "应试模式", "应试模式服务未初始化。")
            return
        book_id = self._book_id_for_path(filepath)
        profile = None
        clean_exam_id = str(exam_id or "").strip()
        if clean_exam_id:
            try:
                profile = service.repository.get_exam_profile(clean_exam_id)
            except Exception:
                profile = None
        else:
            profiles = self._active_exam_profiles_for_book(book_id)
            if not profiles:
                QMessageBox.information(self, "应试模式", "当前书籍还没有关联的已启用考试档案。")
                return
            profile = self._select_exam_profile("章节练习", profiles)
        if profile is None:
            return
        if str(getattr(profile, "status", "") or "") != "active":
            QMessageBox.information(self, "应试模式", "请先确认并启用考试档案。")
            return
        plan = None
        clean_chapter_id = str(chapter_id or "").strip()
        if clean_chapter_id:
            for item in service.list_chapter_plans(profile.exam_id):
                if item.chapter_id == clean_chapter_id:
                    plan = item
                    break
        else:
            plan = self._select_exam_chapter_plan(service, profile.exam_id, "章节练习")
        if plan is None:
            return
        default_count = 5
        try:
            default_count = service.recommended_practice_count(profile.exam_id, plan.chapter_id, default=5)
        except Exception:
            default_count = 5
        count, ok = QInputDialog.getInt(self, "章节练习", "题目数量:", max(1, min(int(default_count or 5), 30)), 1, 30, 1)
        if not ok:
            return
        source_label, ok = QInputDialog.getItem(
            self,
            "章节练习",
            "题目来源:",
            ["自动", "生成题", "习题分册"],
            0,
            False,
        )
        if not ok:
            return
        source_map = {"自动": "auto", "生成题": "generated", "习题分册": "workbook"}
        try:
            session = service.start_practice_session(
                profile.exam_id,
                plan.chapter_id,
                source_mode=source_map.get(source_label, "auto"),
                target_question_count=count,
            )
            items = service.generate_or_select_practice_items(session.session_id)
        except Exception as exc:
            QMessageBox.warning(self, "应试模式", f"生成练习失败:\n{exc}")
            return
        if not items:
            QMessageBox.warning(self, "应试模式", "没有生成可练习的题目。")
            return

        answered = 0
        last_feedback = []
        for index, item in enumerate(items, start=1):
            question_text = str(getattr(item, "question_text", "") or "").strip()
            source_book_id = str(getattr(item, "source_book_id", "") or "").strip()
            source_page = getattr(item, "source_page", None)
            source_excerpt = str(getattr(item, "source_excerpt", "") or "").strip()
            if str(getattr(session, "source_mode", "") or "") == "workbook" and source_book_id and source_page:
                self._open_exam_source_page(source_book_id, source_page, source_excerpt or question_text)
            rubric_lines = []
            for point in list(getattr(item, "rubric", []) or []):
                if not isinstance(point, dict):
                    continue
                point_text = str(point.get("point", "") or "").strip()
                if point_text:
                    rubric_lines.append(f"- {point_text}")
            prompt_parts = [f"第 {index}/{len(items)} 题", "", question_text]
            if source_page:
                prompt_parts.extend(["", f"来源：p.{source_page}"])
            if rubric_lines:
                prompt_parts.extend(["", "评分点:", *rubric_lines[:6]])
            prompt_parts.extend(["", "输入答案:"])
            answer, ok = QInputDialog.getMultiLineText(
                self,
                "章节练习",
                "\n".join(prompt_parts),
                "",
            )
            if not ok:
                break
            try:
                graded = service.submit_practice_answer(session.session_id, item.item_id, answer)
            except Exception as exc:
                QMessageBox.warning(self, "应试模式", f"提交答案失败:\n{exc}")
                break
            answered += 1
            feedback = str(getattr(graded, "feedback", "") or "").strip()
            score = getattr(graded, "score_obtained", None)
            total = getattr(graded, "score_total", None)
            last_feedback.append(f"{index}. {score}/{total} {feedback}".strip())

        try:
            evaluation = service.finish_practice_session(
                session.session_id,
                reason="completed" if answered == len(items) else "aborted",
            )
        except Exception as exc:
            QMessageBox.warning(self, "应试模式", f"结束练习失败:\n{exc}")
            return
        score_rate = float(getattr(evaluation, "score_rate", 0.0) or 0.0) * 100
        detail = "\n".join(last_feedback[:8])
        QMessageBox.information(
            self,
            "章节练习",
            f"已完成 {answered}/{len(items)} 题，得分率 {score_rate:.1f}%。\n\n{detail}",
        )

    def _export_exam_chapter_anki(self, filepath, exam_id: str | None = None, chapter_id: str | None = None):
        service = self._exam_mode_service()
        if service is None:
            QMessageBox.warning(self, "应试模式", "应试模式服务未初始化。")
            return
        book_id = self._book_id_for_path(filepath)
        profile = None
        clean_exam_id = str(exam_id or "").strip()
        if clean_exam_id:
            try:
                profile = service.repository.get_exam_profile(clean_exam_id)
            except Exception:
                profile = None
        else:
            profiles = self._active_exam_profiles_for_book(book_id)
            if not profiles:
                QMessageBox.information(self, "应试模式", "当前书籍还没有关联的已启用考试档案。")
                return
            profile = self._select_exam_profile("导出 Anki 题卡", profiles)
        if profile is None:
            return
        if str(getattr(profile, "status", "") or "") != "active":
            QMessageBox.information(self, "应试模式", "请先确认并启用考试档案。")
            return
        plan = None
        clean_chapter_id = str(chapter_id or "").strip()
        if clean_chapter_id:
            for item in service.list_chapter_plans(profile.exam_id):
                if item.chapter_id == clean_chapter_id:
                    plan = item
                    break
        else:
            plan = self._select_exam_chapter_plan(service, profile.exam_id, "导出 Anki 题卡")
        if plan is None:
            return
        card_count, ok = QInputDialog.getInt(self, "导出 Anki 题卡", "题卡数量:", 20, 1, 100, 1)
        if not ok:
            return
        default_deck = f"Slicead::{getattr(profile, 'name', '') or '应试模式'}::{getattr(plan, 'title', '') or getattr(plan, 'chapter_id', '')}"
        deck_name, ok = QInputDialog.getText(self, "导出 Anki 题卡", "Anki 牌组:", text=default_deck)
        if not ok:
            return
        try:
            preview = service.preview_chapter_anki_export(
                profile.exam_id,
                plan.chapter_id,
                deck_name=deck_name,
                card_count=card_count,
            )
        except Exception as exc:
            QMessageBox.warning(self, "应试模式", f"生成 Anki 预览失败:\n{exc}")
            return
        if not preview.cards:
            QMessageBox.warning(self, "应试模式", "没有生成可导出的 Anki 题卡。")
            return

        preview_lines = []
        for index, card in enumerate(preview.cards[:6], start=1):
            preview_lines.append(f"{index}. {self._short_text(getattr(card, 'front', ''), 90)}")
        if len(preview.cards) > 6:
            preview_lines.append(f"... 还有 {len(preview.cards) - 6} 张")
        warning_text = "\n".join([str(item) for item in list(getattr(preview, "warnings", []) or [])])
        if warning_text:
            warning_text = f"\n\n提示:\n{warning_text}"
        reply = QMessageBox.question(
            self,
            "确认导出 Anki 题卡",
            f"将导出 {len(preview.cards)} 张题卡到:\n{preview.deck_name}\n\n"
            + "\n".join(preview_lines)
            + warning_text
            + "\n\n是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            result = service.confirm_chapter_anki_export(
                profile.exam_id,
                plan.chapter_id,
                preview.cards,
                preview.deck_name,
            )
        except Exception as exc:
            QMessageBox.warning(self, "应试模式", f"导出 Anki 题卡失败:\n{exc}")
            return

        batch = result.batch
        detail = str(result.message or "")
        if not result.ok:
            QMessageBox.warning(self, "应试模式", detail or "Anki 题卡导出失败。")
            return
        QMessageBox.information(self, "应试模式", detail or "Anki 题卡导出完成。")

        if getattr(batch, "export_mode", "") == "anki_connect" and getattr(batch, "note_ids", None):
            open_reply = QMessageBox.question(
                self,
                "打开 Anki",
                "是否在 Anki 浏览器中查看本批次题卡？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if open_reply == QMessageBox.StandardButton.Yes:
                open_result = service.anki_export_service.open_export_in_anki(batch)
                if not bool(open_result.get("ok", True)):
                    QMessageBox.warning(self, "应试模式", str(open_result.get("message") or open_result.get("error") or "打开 Anki 失败。"))

    def _format_page_range(self, page_start, page_end) -> str:
        if page_start is None and page_end is None:
            return ""
        if page_end is None or page_end == page_start:
            return f"p.{page_start}"
        return f"p.{page_start}-{page_end}"

    def _format_chapter_plan_preview(self, plans: list, warnings: list | None = None) -> str:
        rows = []
        for index, plan in enumerate(list(plans or [])[:10], start=1):
            title = str(getattr(plan, "title", "") or getattr(plan, "chapter_id", "") or f"章节 {index}")
            page_text = self._format_page_range(getattr(plan, "page_start", None), getattr(plan, "page_end", None))
            weight = float(getattr(plan, "weight_percent", 0.0) or 0.0)
            suffix = f" / {page_text}" if page_text else ""
            rows.append(f"{index}. {title}{suffix} / {weight:.1f}%")
        if len(list(plans or [])) > 10:
            rows.append(f"... 还有 {len(list(plans or [])) - 10} 个章节")
        if not rows:
            rows.append("未生成章节计划。")
        warning_rows = [str(item) for item in list(warnings or []) if str(item).strip()]
        if warning_rows:
            rows.append("")
            rows.append("提示:")
            rows.extend(warning_rows[:5])
        return "\n".join(rows)

    def _short_text(self, text, limit: int = 100) -> str:
        compact = re.sub(r"\s+", " ", str(text or "")).strip()
        if len(compact) <= limit:
            return compact
        return compact[: max(0, limit - 3)] + "..."

    # [新增] 打开文件所在位置
    def open_file_location(self, filepath):
        if not os.path.exists(filepath):
            QMessageBox.warning(self, "错误", f"文件不存在:\n{filepath}")
            return
        
        filepath = os.path.normpath(filepath)
        import platform
        system_name = platform.system()
        
        if system_name == 'Windows':
            subprocess.Popen(f'explorer /select,"{filepath}"')
        elif system_name == 'Darwin':
            subprocess.call(['open', '-R', filepath])
        else:
            # Linux (generic) check if xdg-open exists or just open folder
            try:
                subprocess.call(['xdg-open', os.path.dirname(filepath)])
            except:
                pass # Fail silently or helpful error

    # [新增] 构造目录的完整流程
    def open_toc_construction_flow(self, filepath, status):
        page_range = self.app.repository.get_toc_page_range(filepath, "1-10")
        existing_toc = []
        try:
            raw_toc = self.app.book_service.get_book_toc(filepath) or []
            for entry in raw_toc:
                try:
                    level, title, page = entry
                except Exception:
                    continue
                try:
                    page_int = int(page)
                except Exception:
                    continue
                if not title or page_int <= 0:
                    continue
                existing_toc.append({"level": int(level) if level else 1, "title": str(title), "page": page_int})
        except Exception:
            existing_toc = []

        dialog = TOCEditorDialog(
            self,
            existing_toc,
            filepath=filepath,
            page_range=page_range,
            llm_service=getattr(self.app, "llm_service", None),
            ocr_settings=self.app.repository.get_ocr_settings(),
            repository=self.app.repository,
            capability_service=getattr(self.app, "capability_service", None),
        )
        dialog.setWindowModality(Qt.WindowModality.NonModal)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

        self._toc_editor_dialog = dialog

        def on_accepted():
            final_toc = dialog.final_toc
            if final_toc:
                self.save_toc_to_pdf(filepath, final_toc)

        def on_finished(_result):
            if hasattr(self, "_toc_editor_dialog") and self._toc_editor_dialog is dialog:
                self._toc_editor_dialog = None

        dialog.accepted.connect(on_accepted)
        dialog.finished.connect(on_finished)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    # [新增] 写入 PDF
    def save_toc_to_pdf(self, filepath, toc_data):
        try:
            # 这一步现在委托给 BookService
            # 它会负责 IO 和状态更新
            self.app.book_service.apply_toc_to_book(filepath, toc_data)

            QMessageBox.information(self, "成功", "目录结构已成功写入！")

            self.refresh()

        except Exception as e:
            QMessageBox.critical(self, "保存失败", f"写入文件时出错:\n{e}")

    def trigger_ocr_task(self, filepath):
        ocr_service = getattr(self.app, "ocr_service", None)
        if ocr_service is None:
            QMessageBox.warning(self, "OCR", "当前版本未启用 OCR 服务。")
            return

        capability_service = getattr(self.app, "capability_service", None)
        if capability_service is not None:
            mode = getattr(self.app.repository.get_ocr_settings(), "mode", "cpu")
            issue = capability_service.validate_ocr_request(mode)
            if issue is not None:
                QMessageBox.warning(self, issue.title, format_hint_message(issue))
                return

        was_running = bool(ocr_service.is_running())
        success = ocr_service.start_task(filepath)

        if success:
            # OCR progress is shown by the shared title-bar OcrStatusWidget.
            # Keep this legacy bookshelf footer hidden so stale startup text
            # does not remain below the book list.
            self.progress_container.setVisible(False)
            if was_running:
                QMessageBox.information(
                    self,
                    "OCR 队列",
                    f"已加入 OCR 队列：{os.path.basename(str(filepath or ''))}",
                )
        else:
            queued_fn = getattr(ocr_service, "is_queued", None)
            already_queued = bool(callable(queued_fn) and queued_fn(filepath))
            current_file = str(getattr(ocr_service, "current_file", "") or "")
            try:
                same_current = (
                    bool(current_file)
                    and os.path.normcase(os.path.abspath(current_file))
                    == os.path.normcase(os.path.abspath(str(filepath or "")))
                )
            except Exception:
                same_current = current_file == str(filepath or "")
            already_running = bool(same_current and ocr_service.is_running())
            if already_queued or already_running:
                QMessageBox.information(self, "OCR 队列", "该书已在 OCR 处理中或队列中。")
            else:
                QMessageBox.warning(self, "错误", "无法启动任务。")

    def trigger_deskew_task(self, filepath):
        ocr_service = getattr(self.app, "ocr_service", None)
        if ocr_service is None:
            QMessageBox.warning(self, "倾斜校正", "当前版本未启用 OCR 服务。")
            return

        book = self.app.repository.get_book(filepath)
        status = book.structure_status.value if book else "none"
        document_format = str(getattr(book, "document_format", "pdf") or "pdf").lower() if book else "pdf"
        if not self._is_deskew_menu_eligible(filepath, status, document_format):
            QMessageBox.information(self, "倾斜校正", "请先完成 OCR，或先将该书加入 OCR 队列。")
            return

        capability_service = getattr(self.app, "capability_service", None)
        if capability_service is not None:
            mode = getattr(self.app.repository.get_ocr_settings(), "mode", "cpu")
            issue = capability_service.validate_ocr_request(mode)
            if issue is not None:
                QMessageBox.warning(self, issue.title, format_hint_message(issue))
                return

        was_running = bool(ocr_service.is_running())
        start_fn = getattr(ocr_service, "start_deskew_task", None)
        success = bool(callable(start_fn) and start_fn(filepath))

        if success:
            self.progress_container.setVisible(False)
            if was_running:
                QMessageBox.information(
                    self,
                    "倾斜校正队列",
                    f"已加入倾斜校正队列：{os.path.basename(str(filepath or ''))}",
                )
            return

        active_or_queued = getattr(ocr_service, "is_deskew_active_or_queued", None)
        already_active = bool(callable(active_or_queued) and active_or_queued(filepath))
        if already_active:
            QMessageBox.information(self, "倾斜校正队列", "该书已在倾斜校正处理中或队列中。")
        else:
            QMessageBox.warning(self, "倾斜校正", "无法启动倾斜校正任务。")

    def _toggle_book_cross_rag(self, filepath: str, enabled: bool):
        ok = self.app.repository.update_book_rag_state(
            filepath,
            rag_cross_book_enabled=bool(enabled),
            save_immediately=True,
        )
        if not ok:
            QMessageBox.warning(self, "向量索引", "更新跨书检索状态失败。")
            return
        self.refresh_book_list(self.current_collection_id)

    def remove_book_from_library_by_path(self, filepath: str):
        clean_path = str(filepath or "").strip()
        if not clean_path:
            return

        reply = QMessageBox.question(self, "确认移除", f"确定要从书库中彻底移除《{os.path.basename(clean_path)}》吗？")
        if reply != QMessageBox.StandardButton.Yes:
            return

        book = self.app.repository.get_book(clean_path)
        rag_status = str(getattr(book, "rag_index_status", "none") or "none") if book else "none"
        if rag_status in {"indexed", "stale", "broken", "indexing"}:
            clean_vector = QMessageBox.question(
                self,
                "清理向量数据",
                "该书已存在向量索引，是否同时清理向量数据？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if clean_vector == QMessageBox.StandardButton.Yes and hasattr(self.app, "rag_service"):
                try:
                    self.app.rag_service.delete_book_index(clean_path)
                except Exception as exc:
                    QMessageBox.warning(self, "向量索引", f"清理向量数据失败: {exc}")

        self.app.repository.remove_book(clean_path)
        self.refresh_book_list(self.current_collection_id)
        self.refresh_collections()

    def remove_book_from_library(self, item):
        filepath = item.data(Qt.ItemDataRole.UserRole)
        if filepath:
            self.remove_book_from_library_by_path(filepath)

    def remove_missing_book_placeholder(self, book_id: str):
        clean_book_id = str(book_id or "").strip()
        if not clean_book_id:
            return

        payload = self.app.repository.get_missing_book_sync_entry(clean_book_id)
        if not payload:
            QMessageBox.information(self, "缺失书籍", "该缺失书籍占位信息已不存在，请刷新。")
            self.refresh_book_list(self.current_collection_id)
            self.refresh_collections()
            return

        filename = str(payload.get("book.filename", "")).strip() or f"缺失书籍-{clean_book_id[:8]}"
        reply = QMessageBox.question(
            self,
            "确认删除",
            f"确定要删除缺失书籍占位《{filename}》吗？\n（仅删除本地占位与同步映射，不会删除任何书籍文件）",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self.app.repository.remove_missing_book_sync_entry(clean_book_id)
        self.refresh_book_list(self.current_collection_id)
        self.refresh_collections()

    def remove_book_from_collection(self, filepath: str, collection_id: str):
        if self.app.repository.remove_book_from_collection(filepath, collection_id):
            self.refresh_book_list(self.current_collection_id)
            self.refresh_collections()

    # --- 拖拽支持 ---

    def _set_collection_drop_highlight(self, item, highlighted):
        try:
            widget = self.collections_tree.itemWidget(item, 0) if item else None
        except RuntimeError:
            # Item may have been deleted by a refresh; ignore safely.
            return
        if not widget:
            return

        try:
            if highlighted:
                pri = self.app.repository.get_style_settings().primary_color
                widget.setStyleSheet(
                    f"background-color: transparent; border: 1px solid {pri}; border-radius: 8px;"
                )
            else:
                widget.setStyleSheet("background-color: transparent; border: none;")
        except RuntimeError:
            # Widget may have been deleted by a refresh; ignore safely.
            return

    def _find_collection_item_by_id(self, collection_id):
        if not collection_id:
            return None
        for i in range(self.collections_tree.topLevelItemCount()):
            item = self.collections_tree.topLevelItem(i)
            if item and item.data(0, Qt.ItemDataRole.UserRole) == collection_id:
                return item
        return None

    def _clear_drop_target_highlight(self):
        target_collection_id = self._current_drop_target_collection_id
        self._current_drop_target_collection_id = None
        if not target_collection_id:
            return

        target_item = self._find_collection_item_by_id(target_collection_id)
        if target_item:
            self._set_collection_drop_highlight(target_item, False)

    def _resolve_valid_drop_target(self, event):
        item = self.collections_tree.itemAt(event.position().toPoint())
        if not item:
            return None

        collection_id = item.data(0, Qt.ItemDataRole.UserRole)
        if not collection_id or collection_id in ["default", "inbox"]:
            return None
        return item

    def dragEnterEvent(self, event):
        if event.source() == self.book_list:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.source() != self.book_list:
            self._clear_drop_target_highlight()
            event.ignore()
            return

        target_item = self._resolve_valid_drop_target(event)
        target_collection_id = target_item.data(0, Qt.ItemDataRole.UserRole) if target_item else None

        if target_collection_id != self._current_drop_target_collection_id:
            self._clear_drop_target_highlight()
            if target_item:
                self._set_collection_drop_highlight(target_item, True)
                self._current_drop_target_collection_id = target_collection_id

        event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self._clear_drop_target_highlight()
        event.accept()

    def dropEvent(self, event):
        try:
            item = self._resolve_valid_drop_target(event)
            if not item:
                event.ignore()
                return

            collection_id = item.data(0, Qt.ItemDataRole.UserRole)
            mime = event.mimeData()
            filepath = ""

            if mime and mime.hasFormat(DraggableBookListWidget.MIME_BOOK_PATH):
                filepath = bytes(mime.data(DraggableBookListWidget.MIME_BOOK_PATH)).decode("utf-8", errors="ignore")
            elif mime and mime.hasText():
                filepath = mime.text().strip()
            else:
                source_item = self.book_list.currentItem()
                if source_item:
                    filepath = source_item.data(Qt.ItemDataRole.UserRole)

            if filepath:
                # 使用 repository 而非 data_manager (fix bug)
                self.app.repository.move_book_to_collection(filepath, collection_id)

                # 获取简短书名
                book_name = os.path.basename(filepath)
                short_name, _ = os.path.splitext(book_name)
                if len(short_name) > 15:
                    short_name = short_name[:15] + "..."

                collection_name = self._get_collection_display_name(item)
                QMessageBox.information(self, "成功", f"已将书籍《{short_name}》添加到《{collection_name}》")
                self.refresh_book_list(self.current_collection_id)
                self.refresh_collections() # 更新数量
                event.acceptProposedAction()
            else:
                event.ignore()
        finally:
            self._clear_drop_target_highlight()
