"""
VirtualizedPdfView — 虚拟化 PDF 渲染视图

替代 QPdfView.MultiPage，仅渲染可见页 ± 缓冲页，解决大文档连续滚动卡顿。

架构：
  QScrollArea
    └─ _ContentWidget (高度 = 所有页总高)
         ├─ QLabel[page 0]  ← fitz pixmap
         ├─ QLabel[page 1]
         ├─ ...
         └─ QLabel[page N]

关键特性：
  - 虚拟化：仅渲染可见页 ± buffer_pages
  - LRU 缓存：已渲染页的 pixmap 缓存，超出 max_cached_pages 时淘汰最远页
  - 后台渲染：QRunnable 在线程池中渲染 pixmap，通过信号回传
  - 平滑缩放：缩放时先显示缓存的低分辨率 pixmap，后台渲染高分辨率版本后替换
  - 兼容 QPdfView 接口：pageNavigator / zoomFactor / pageMode / viewport 等
"""

from __future__ import annotations

import dataclasses
import math
import weakref
from typing import Any

import fitz

from PySide6.QtCore import (
    Qt, QObject, QTimer, Signal, Slot, QSize, QPointF, QRectF,
    QRunnable, QThreadPool, QMutex, QMutexLocker,
)
from PySide6.QtGui import QPixmap, QImage, QPainter, QColor, QPen, QBrush, QResizeEvent
from PySide6.QtWidgets import (
    QWidget, QScrollArea, QVBoxLayout, QLabel, QSizePolicy, QFrame,
)

from slicead.infrastructure.mupdf_logging import configure_mupdf_logging

configure_mupdf_logging()


# ───────────────────── Page Navigator (兼容 QPdfView 接口) ─────────────────────

class _PageNavigator(QObject):
    """模拟 QPdfView.pageNavigator() 的接口。"""

    currentPageChanged = Signal(int)
    backAvailableChanged = Signal(bool)
    forwardAvailableChanged = Signal(bool)

    def __init__(self, parent: "VirtualizedPdfView"):
        super().__init__(parent)
        self._view = parent
        self._current = 0
        self._history: list[int] = []
        self._forward_stack: list[int] = []

    def currentPage(self) -> int:
        return self._current

    def setCurrentPage(self, page: int):
        page = max(0, min(page, self._view.pageCount() - 1))
        if page == self._current:
            return
        self._history.append(self._current)
        self._forward_stack.clear()
        self._current = page
        self.currentPageChanged.emit(page)
        self.backAvailableChanged.emit(bool(self._history))
        self.forwardAvailableChanged.emit(False)

    def jump(self, page: int, _pos: QPointF | None = None, _zoom: float | None = None):
        self.setCurrentPage(page)
        self._view.scroll_to_page(page)

    def back(self) -> bool:
        if not self._history:
            return False
        self._forward_stack.append(self._current)
        self._current = self._history.pop()
        self.currentPageChanged.emit(self._current)
        self.backAvailableChanged.emit(bool(self._history))
        self.forwardAvailableChanged.emit(True)
        self._view.scroll_to_page(self._current)
        return True

    def forward(self) -> bool:
        if not self._forward_stack:
            return False
        self._history.append(self._current)
        self._current = self._forward_stack.pop()
        self.currentPageChanged.emit(self._current)
        self.backAvailableChanged.emit(True)
        self.forwardAvailableChanged.emit(bool(self._forward_stack))
        self._view.scroll_to_page(self._current)
        return True

    def updateCurrentFromScroll(self, page: int):
        """滚动时更新当前页（不记录历史）。"""
        if page == self._current:
            return
        self._current = page
        self.currentPageChanged.emit(page)


# ───────────────────── 后台渲染任务 ─────────────────────

@dataclasses.dataclass
class _RenderTask:
    page_index: int
    zoom: float
    width_pt: float
    height_pt: float
    cancelled: bool = False


# ───────────────────── 低分辨率占位符常量 ─────────────────────

# 占位符渲染相对于全分辨率渲染的比例（值越小越快，占位符越模糊）
PLACEHOLDER_SCALE_RATIO = 0.25
# 占位符使用的最大 DPI 缩放（防止超大页面时占位符渲染也慢）
PLACEHOLDER_MAX_EFFECTIVE_DPI = 18.0


class _RenderWorkerSignals(QObject):
    placeholder_ready = Signal(int, float, QPixmap)  # page_index, zoom, placeholder
    finished = Signal(int, float, QPixmap)  # page_index, zoom, full-res pixmap


class _RenderWorker(QRunnable):
    """在线程池中渲染单页 pixmap（两阶段：先低分辨率占位，再全分辨率替换）。"""

    def __init__(self, shared_doc: fitz.Document, mutex: QMutex,
                 task: _RenderTask, dpi_scale: float):
        super().__init__()
        self.shared_doc = shared_doc
        self.mutex = mutex
        self.task = task
        self.dpi_scale = dpi_scale
        self.signals = _RenderWorkerSignals()
        self.setAutoDelete(True)

    @staticmethod
    def _pix_to_qpixmap(pix) -> QPixmap:
        """fitz.Pixmap → QImage → QPixmap（深拷贝，独立于 MuPDF 生命周期）。"""
        qimg = QImage(
            pix.samples, pix.width, pix.height,
            pix.stride, QImage.Format.Format_RGB888,
        )
        qimg = qimg.copy()  # 脱离 pix.samples 内存
        return QPixmap.fromImage(qimg)

    def run(self):
        if self.task.cancelled:
            return
        try:
            # ── 阶段 0：从共享文档获取 Page 对象（加锁保护） ──
            with QMutexLocker(self.mutex):
                if self.task.cancelled:
                    return
                page = self.shared_doc[self.task.page_index]

            # ── 阶段 1：低分辨率占位符（消除白屏） ──
            if not self.task.cancelled:
                placeholder_zoom = self.task.zoom * self.dpi_scale * PLACEHOLDER_SCALE_RATIO
                # 限制占位符最大有效 DPI，防止超大页面时也慢
                effective_dpi = self.task.zoom * 72.0
                if effective_dpi * PLACEHOLDER_SCALE_RATIO > PLACEHOLDER_MAX_EFFECTIVE_DPI:
                    placeholder_zoom = PLACEHOLDER_MAX_EFFECTIVE_DPI / 72.0
                placeholder_mat = fitz.Matrix(placeholder_zoom, placeholder_zoom)
                placeholder_pix = page.get_pixmap(matrix=placeholder_mat, alpha=False)

                if not self.task.cancelled:
                    qpixmap = self._pix_to_qpixmap(placeholder_pix)
                    self.signals.placeholder_ready.emit(
                        self.task.page_index, self.task.zoom, qpixmap)

            # ── 阶段 2：全分辨率渲染 ──
            if self.task.cancelled:
                return
            full_mat = fitz.Matrix(
                self.task.zoom * self.dpi_scale,
                self.task.zoom * self.dpi_scale,
            )
            full_pix = page.get_pixmap(matrix=full_mat, alpha=False)

            if self.task.cancelled:
                return

            qpixmap = self._pix_to_qpixmap(full_pix)
            self.signals.finished.emit(self.task.page_index, self.task.zoom, qpixmap)
        except Exception:
            pass  # 页面渲染失败，静默跳过


# ───────────────────── 内容容器 ─────────────────────

class _ContentWidget(QWidget):
    """滚动区域的内容容器，高度 = 所有页总高，页面标签绝对定位。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._page_labels: dict[int, QLabel] = {}

    def get_or_create_label(self, page_index: int) -> QLabel:
        if page_index not in self._page_labels:
            label = QLabel(self)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setStyleSheet("background: transparent;")
            self._page_labels[page_index] = label
        return self._page_labels[page_index]

    def clear_labels(self):
        for label in self._page_labels.values():
            label.deleteLater()
        self._page_labels.clear()

    def hide_distant_labels(self, visible_pages: set[int], keep_range: range):
        """隐藏超出保留范围的标签以释放 QPixmap 内存。"""
        for idx, label in list(self._page_labels.items()):
            if idx not in keep_range:
                label.clear()  # 释放 pixmap
                label.hide()


# ───────────────────── QPdfDocument 代理 ─────────────────────

class _DocumentProxy(QObject):
    """模拟 QPdfDocument 接口，供 viewer_window 透明使用。"""

    def __init__(self, view: "VirtualizedPdfView"):
        super().__init__(view)
        self._view = view
        self._virtualized_filepath: str | None = None

    def load(self, filepath: str):
        self._virtualized_filepath = filepath
        self._view.loadDocument(filepath)

    def close(self):
        self._view.closeDocument()
        self._virtualized_filepath = None

    def pageCount(self) -> int:
        return self._view.pageCount()

    def fileName(self) -> str | None:
        return self._virtualized_filepath


# ───────────────────── 主视图 ─────────────────────

class VirtualizedPdfView(QWidget):
    """
    虚拟化 PDF 渲染视图，替代 QPdfView 实现连续滚动模式下的按需渲染。

    信号：
      zoomFactorChanged(float) — 缩放倍率变化
    """

    zoomFactorChanged = Signal(float)

    # 渲染参数
    DEFAULT_DPI = 72.0
    DEFAULT_ZOOM = 1.5
    ZOOM_MIN = 0.25
    ZOOM_MAX = 5.0
    ZOOM_STEP = 0.15
    PAGE_SPACING = 12
    DOCUMENT_MARGIN = 6
    BUFFER_PAGES = 2  # 上下各预渲染页数
    LEGACY_BUFFER_PAGES = 5  # 旧版 PDF 额外缓冲页（资源分散时提前渲染更多页）
    LEGACY_MAX_CACHED = 50   # 旧版 PDF 更大的 LRU 缓存上限

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)

        # 状态
        self._filepath: str | None = None
        self._doc: fitz.Document | None = None
        self._doc_mutex = QMutex()  # 保护跨线程共享的 fitz.Document 访问
        self._page_count: int = 0
        self._page_sizes: list[tuple[float, float]] = []  # (w_pt, h_pt)
        self._zoom: float = self.DEFAULT_ZOOM
        self._page_spacing: int = self.PAGE_SPACING
        self._dpi_scale: float = 1.0
        self._mode: str = "continuous"  # "continuous" | "discrete"
        self._legacy_pdf: bool = False  # 旧版 PDF 标记（影响缓冲策略）

        # 页面 Y 偏移缓存（doc 坐标系，px）
        self._page_tops: list[float] = []
        self._total_content_height: float = 0.0
        self._max_page_width: float = 0.0

        # pixmap 缓存 {page_index: QPixmap}
        self._pixmap_cache: dict[int, QPixmap] = {}
        self._placeholder_cache: dict[int, QPixmap] = {}  # 低分辨率占位符
        self._max_cached_pages: int = 30

        # 后台渲染
        self._thread_pool = QThreadPool.globalInstance()
        self._pending_tasks: dict[int, _RenderTask] = {}  # page_index → task
        self._render_debounce = QTimer(self)
        self._render_debounce.setSingleShot(True)
        self._render_debounce.setInterval(50)
        self._render_debounce.timeout.connect(self._do_render_visible)

        # UI
        self._scroll_area = QScrollArea(self)
        self._scroll_area.setWidgetResizable(True)
        self._scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        self._content = _ContentWidget()
        self._scroll_area.setWidget(self._content)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._scroll_area)

        # 滚动监听
        vbar = self._scroll_area.verticalScrollBar()
        vbar.valueChanged.connect(self._on_scroll_changed)

        # Navigator
        self._navigator = _PageNavigator(self)

        # 缩放防抖
        self._zoom_debounce = QTimer(self)
        self._zoom_debounce.setSingleShot(True)
        self._zoom_debounce.setInterval(150)
        self._zoom_debounce.timeout.connect(self._apply_zoom_change)

        # 初始 DPI 缩放
        try:
            self._dpi_scale = self.devicePixelRatioF()
        except Exception:
            self._dpi_scale = 1.0

    # ──────── 兼容 QPdfView 的属性/方法（供 TextSelectionOverlay 使用） ────────

    def pageNavigator(self) -> _PageNavigator:
        return self._navigator

    def zoomFactor(self) -> float:
        return self._zoom

    def pageMode(self):
        """返回兼容 QPdfView.PageMode 的值。"""
        try:
            from PySide6.QtPdfWidgets import QPdfView
            if self._mode == "continuous":
                return QPdfView.PageMode.MultiPage
            return QPdfView.PageMode.SinglePage
        except Exception:
            return None

    def setPageMode(self, mode):
        try:
            from PySide6.QtPdfWidgets import QPdfView
            if mode == QPdfView.PageMode.MultiPage:
                self._mode = "continuous"
            else:
                self._mode = "discrete"
        except Exception:
            pass

    def pageSpacing(self) -> int:
        return self._page_spacing

    def setPageSpacing(self, spacing: int):
        self._page_spacing = max(0, int(spacing))

    def setDocumentMargins(self, margins):
        """兼容 QMargins。"""
        try:
            self.DOCUMENT_MARGIN = max(0, int(margins.bottom()))
        except Exception:
            pass

    def setZoomFactor(self, factor: float):
        factor = max(self.ZOOM_MIN, min(self.ZOOM_MAX, float(factor)))
        if abs(factor - self._zoom) < 0.001:
            return
        self._zoom = factor
        self._zoom_debounce.start()
        self.zoomFactorChanged.emit(factor)

    def setFrameShape(self, shape):
        self._scroll_area.setFrameShape(shape)

    def setLineWidth(self, width: int):
        self._scroll_area.setLineWidth(width)

    def viewport(self) -> QWidget:
        return self._scroll_area.viewport()

    def horizontalScrollBar(self):
        return self._scroll_area.horizontalScrollBar()

    def verticalScrollBar(self):
        return self._scroll_area.verticalScrollBar()

    def setStyleSheet(self, style: str):
        super().setStyleSheet(style)
        self._scroll_area.setStyleSheet(style)

    def setMouseTracking(self, enabled: bool):
        super().setMouseTracking(enabled)
        self._scroll_area.setMouseTracking(enabled)
        self._scroll_area.viewport().setMouseTracking(enabled)

    # ──────── 文档管理 ────────

    def setDocument(self, doc_or_proxy):
        """兼容 QPdfView.setDocument(QPdfDocument) 调用。
        接受 QPdfDocument 或 _DocumentProxy，提取 filepath 后加载。"""
        filepath = None
        if hasattr(doc_or_proxy, '_virtualized_filepath'):
            filepath = doc_or_proxy._virtualized_filepath
        elif hasattr(doc_or_proxy, 'fileName'):
            try:
                filepath = doc_or_proxy.fileName()
            except Exception:
                pass
        if filepath:
            self.loadDocument(filepath)

    def createDocumentProxy(self) -> "_DocumentProxy":
        """创建兼容 QPdfDocument 接口的代理对象。"""
        return _DocumentProxy(self)

    def loadDocument(self, filepath: str) -> bool:
        """加载 PDF 文档。旧版 PDF（线性化差、对象流多）自动扩大缓冲。"""
        self.closeDocument()
        if not filepath:
            return False
        try:
            doc = fitz.open(filepath)
            self._doc = doc
            self._page_count = len(doc)
            if self._page_count <= 0:
                doc.close()
                self._doc = None
                return False
            self._filepath = filepath
            self._page_sizes = [
                (float(doc[i].rect.width), float(doc[i].rect.height))
                for i in range(self._page_count)
            ]
            self._max_page_width = max(w for w, _ in self._page_sizes) if self._page_sizes else 0
            self._detect_legacy_pdf(doc)
            self._recalculate_layout()
            self._rebuild_content()
            return True
        except Exception as e:
            print(f"VirtualizedPdfView: load failed: {e}")
            self._doc = None
            return False

    def _detect_legacy_pdf(self, doc: fitz.Document):
        """检测旧版 PDF 特征，自动放大缓冲区和缓存以缓解白屏延迟。"""
        try:
            md = doc.metadata or {}
            pdf_version_str = str(md.get("format", "") or "")
            # 示例格式: "PDF 1.4", "PDF-1.7"
            version_match = __import__("re").search(r"(\d+\.\d+)", pdf_version_str)
            pdf_version = float(version_match.group(1)) if version_match else 1.7

            # 启发式：PDF 1.4 及以下通常是「旧版」线性化较差的文件
            is_legacy = pdf_version < 1.5

            if is_legacy:
                self._legacy_pdf = True
                self._max_cached_pages = self.LEGACY_MAX_CACHED
        except Exception:
            self._legacy_pdf = False

    def closeDocument(self):
        self._cancel_pending_tasks()
        # 等待线程池中正在运行的 worker 退出（最长 3 秒），防止 doc.close() 时 worker 还在访问
        self._thread_pool.waitForDone(3000)
        self._pixmap_cache.clear()
        self._placeholder_cache.clear()
        self._content.clear_labels()
        if self._doc:
            self._doc.close()
            self._doc = None
        self._filepath = None
        self._page_count = 0
        self._page_sizes = []
        self._page_tops = []
        self._total_content_height = 0
        self._max_page_width = 0
        self._legacy_pdf = False
        self._max_cached_pages = 30

    def pageCount(self) -> int:
        return self._page_count

    # ──────── 缩放 ────────

    def zoomIn(self):
        self.setZoomFactor(self._zoom + self.ZOOM_STEP)

    def zoomOut(self):
        self.setZoomFactor(self._zoom - self.ZOOM_STEP)

    def _apply_zoom_change(self):
        """缩放防抖回调：清空所有缓存，重新布局并重新渲染。"""
        self._pixmap_cache.clear()
        self._placeholder_cache.clear()
        self._recalculate_layout()
        self._rebuild_content()
        self._schedule_render()

    # ──────── 布局计算 ────────

    def _recalculate_layout(self):
        """重新计算所有页的 Y 偏移和内容总高度。"""
        scale = self._zoom * self._dpi_scale
        tops = [0.0]
        for i in range(1, self._page_count):
            prev_h = self._page_sizes[i - 1][1] * scale
            tops.append(tops[-1] + prev_h + self._page_spacing)
        self._page_tops = tops

        if self._page_count > 0:
            last_h = self._page_sizes[-1][1] * scale
            self._total_content_height = tops[-1] + last_h + self.DOCUMENT_MARGIN * 2
        else:
            self._total_content_height = 0

    def _rebuild_content(self):
        """重建内容容器的尺寸和标签位置。"""
        scale = self._zoom * self._dpi_scale
        doc_w = self._max_page_width * scale + self.DOCUMENT_MARGIN * 2
        self._content.setMinimumSize(int(doc_w), int(self._total_content_height))
        self._content.setMaximumSize(int(doc_w), int(self._total_content_height))

        # 更新已有标签的位置
        for idx, label in self._content._page_labels.items():
            if 0 <= idx < self._page_count:
                w, h = self._page_sizes[idx]
                px_w = int(w * scale)
                px_h = int(h * scale)
                x = max(0, int((doc_w - px_w) / 2))
                y = int(self._page_tops[idx]) + self.DOCUMENT_MARGIN
                label.setGeometry(x, y, px_w, px_h)

    # ──────── 虚拟化渲染 ────────

    def _get_visible_page_range(self, buffer: int | None = None) -> range:
        """返回当前视口可见的页码范围（含缓冲）。旧版 PDF 自动扩大缓冲。"""
        if buffer is None:
            buffer = self.LEGACY_BUFFER_PAGES if self._legacy_pdf else self.BUFFER_PAGES
        if self._page_count <= 0:
            return range(0)

        vbar = self._scroll_area.verticalScrollBar()
        scroll_top = vbar.value()
        scroll_bottom = scroll_top + self._scroll_area.viewport().height()

        first_visible = 0
        for i, top in enumerate(self._page_tops):
            page_bottom = top + self._page_sizes[i][1] * self._zoom * self._dpi_scale
            if page_bottom >= scroll_top:
                first_visible = i
                break

        last_visible = self._page_count - 1
        for i in range(first_visible, self._page_count):
            top = self._page_tops[i]
            if top > scroll_bottom:
                last_visible = max(first_visible, i - 1)
                break

        start = max(0, first_visible - buffer)
        end = min(self._page_count, last_visible + buffer + 1)
        return range(start, end)

    def _on_scroll_changed(self, _value: int):
        """滚动时触发渲染 + 更新当前页。"""
        self._update_current_page_from_scroll()
        self._schedule_render()

    def _update_current_page_from_scroll(self):
        """根据滚动位置更新当前页码。"""
        if self._page_count <= 0:
            return
        vbar = self._scroll_area.verticalScrollBar()
        scroll_center = vbar.value() + self._scroll_area.viewport().height() / 2

        # 二分查找最近的页
        import bisect
        idx = bisect.bisect_right(self._page_tops, scroll_center) - 1
        idx = max(0, min(idx, self._page_count - 1))
        self._navigator.updateCurrentFromScroll(idx)

    def _schedule_render(self):
        """防抖触发渲染。"""
        self._render_debounce.start()

    def _do_render_visible(self):
        """渲染可见页：优先显示占位符（消除白屏），后台渲染全分辨率版本替换。"""
        if not self._doc or self._page_count <= 0 or not self._filepath:
            return

        visible = self._get_visible_page_range()
        visible_set = set(visible)

        # 取消超出可见范围的待处理任务
        for idx, task in list(self._pending_tasks.items()):
            if idx not in visible_set:
                task.cancelled = True
                del self._pending_tasks[idx]

        # 渲染可见页
        for page_idx in visible:
            if page_idx in self._pixmap_cache:
                # 已有全分辨率缓存，直接显示
                self._show_pixmap(page_idx, self._pixmap_cache[page_idx])
                continue
            if page_idx in self._pending_tasks:
                # 已在渲染中
                continue
            if page_idx in self._placeholder_cache:
                # 有占位符但全分辨率未就绪，先显示占位符
                self._show_pixmap(page_idx, self._placeholder_cache[page_idx])

            # 提交后台渲染（共享文档，不再每次 fitz.open）
            w, h = self._page_sizes[page_idx]
            task = _RenderTask(
                page_index=page_idx,
                zoom=self._zoom,
                width_pt=w,
                height_pt=h,
            )
            self._pending_tasks[page_idx] = task
            worker = _RenderWorker(self._doc, self._doc_mutex, task, self._dpi_scale)
            worker.signals.placeholder_ready.connect(self._on_placeholder_ready)
            worker.signals.finished.connect(self._on_page_rendered)
            self._thread_pool.start(worker)

        # 清理远离可见范围的缓存
        self._evict_distant_cache(visible)

    def _on_placeholder_ready(self, page_index: int, zoom: float, pixmap: QPixmap):
        """低分辨率占位符就绪 — 立即显示，消除白屏。"""
        # 检查 zoom 是否仍然匹配（渲染期间可能缩放了）
        if abs(zoom - self._zoom) > 0.001:
            return
        # 全分辨率已就绪则跳过占位符
        if page_index in self._pixmap_cache:
            return
        # 任务已被取消则跳过
        if page_index not in self._pending_tasks:
            return

        self._placeholder_cache[page_index] = pixmap
        self._show_pixmap(page_index, pixmap)

    def _on_page_rendered(self, page_index: int, zoom: float, pixmap: QPixmap):
        """后台全分辨率渲染完成回调。替换占位符并更新缓存。"""
        self._pending_tasks.pop(page_index, None)

        # 检查 zoom 是否仍然匹配（可能在渲染期间缩放了）
        if abs(zoom - self._zoom) > 0.001:
            return  # 丢弃过时的渲染结果

        # 写入全分辨率缓存，清理对应占位符
        self._pixmap_cache[page_index] = pixmap
        self._placeholder_cache.pop(page_index, None)
        self._show_pixmap(page_index, pixmap)

    def _show_pixmap(self, page_index: int, pixmap: QPixmap):
        """将 pixmap（占位符或全分辨率）显示到对应标签。"""
        label = self._content.get_or_create_label(page_index)
        label.setPixmap(pixmap)

        scale = self._zoom * self._dpi_scale
        w_scaled = int(self._page_sizes[page_index][0] * scale)
        h_scaled = int(self._page_sizes[page_index][1] * scale)

        # 若 pixmap 尺寸与目标尺寸不一致（占位符场景），使用 scaledContents 拉伸
        if pixmap.width() != w_scaled or pixmap.height() != h_scaled:
            label.setScaledContents(True)

        doc_w = self._max_page_width * scale + self.DOCUMENT_MARGIN * 2
        x = max(0, int((doc_w - w_scaled) / 2))
        y = int(self._page_tops[page_index]) + self.DOCUMENT_MARGIN
        label.setGeometry(x, y, w_scaled, h_scaled)
        label.show()

    def _evict_distant_cache(self, visible: range):
        """淘汰远离可见范围的 pixmap 及占位符缓存。"""
        keep_start = visible.start
        keep_end = visible.stop

        # 清理全分辨率缓存
        if len(self._pixmap_cache) > self._max_cached_pages:
            distances = [
                (abs(idx - (keep_start + keep_end) // 2), idx)
                for idx in self._pixmap_cache
            ]
            distances.sort(reverse=True)
            while len(self._pixmap_cache) > self._max_cached_pages and distances:
                _, idx = distances.pop(0)
                self._pixmap_cache.pop(idx, None)
                if idx in self._content._page_labels:
                    self._content._page_labels[idx].clear()

        # 清理占位符缓存（更激进：远离可见范围 3 倍缓冲即丢弃）
        placeholder_keep = max(1, (keep_end - keep_start) * 3)
        stale_placeholders = [
            idx for idx in self._placeholder_cache
            if abs(idx - (keep_start + keep_end) // 2) > placeholder_keep
        ]
        for idx in stale_placeholders:
            self._placeholder_cache.pop(idx, None)

    def _cancel_pending_tasks(self):
        """取消所有待处理的渲染任务。"""
        for task in self._pending_tasks.values():
            task.cancelled = True
        self._pending_tasks.clear()

    # ──────── 导航 ────────

    def scroll_to_page(self, page_index: int):
        """滚动到指定页。"""
        if not self._page_tops or page_index < 0 or page_index >= self._page_count:
            return
        target_y = int(self._page_tops[page_index]) + self.DOCUMENT_MARGIN
        self._scroll_area.verticalScrollBar().setValue(target_y)

    def go_to_next_page(self):
        current = self._navigator.currentPage()
        if current < self._page_count - 1:
            self._navigator.setCurrentPage(current + 1)
            self.scroll_to_page(current + 1)

    def go_to_prev_page(self):
        current = self._navigator.currentPage()
        if current > 0:
            self._navigator.setCurrentPage(current - 1)
            self.scroll_to_page(current - 1)

    # ──────── 事件 ────────

    def resizeEvent(self, event: QResizeEvent):
        super().resizeEvent(event)
        self._rebuild_content()
        self._schedule_render()

    def showEvent(self, event):
        super().showEvent(event)
        self._schedule_render()

    # ──────── 坐标转换（供 TextSelectionOverlay 使用） ────────

    def page_rect_to_viewport(self, page_index: int, pdf_rect: fitz.Rect) -> QRectF | None:
        """将 PDF 页面坐标转换为视口坐标。"""
        if page_index < 0 or page_index >= self._page_count:
            return None
        scale = self._zoom * self._dpi_scale
        doc_w = self._max_page_width * scale + self.DOCUMENT_MARGIN * 2
        page_w = self._page_sizes[page_index][0] * scale

        x_offset = max(0, (doc_w - page_w) / 2) + self.DOCUMENT_MARGIN
        y_offset = self._page_tops[page_index] + self.DOCUMENT_MARGIN

        vbar = self._scroll_area.verticalScrollBar()
        hbar = self._scroll_area.horizontalScrollBar()

        screen_x = x_offset + pdf_rect.x0 * scale - hbar.value()
        screen_y = y_offset + pdf_rect.y0 * scale - vbar.value()
        screen_w = (pdf_rect.x1 - pdf_rect.x0) * scale
        screen_h = (pdf_rect.y1 - pdf_rect.y0) * scale

        return QRectF(screen_x, screen_y, screen_w, screen_h)

    def viewport_to_page_point(self, pos: QPointF) -> tuple[int, QPointF] | None:
        """将视口坐标转换为 (page_index, pdf_point)。"""
        if not self._page_tops:
            return None

        scale = self._zoom * self._dpi_scale
        doc_w = self._max_page_width * scale + self.DOCUMENT_MARGIN * 2

        vbar = self._scroll_area.verticalScrollBar()
        hbar = self._scroll_area.horizontalScrollBar()

        doc_x = pos.x() + hbar.value()
        doc_y = pos.y() + vbar.value()

        import bisect
        idx = bisect.bisect_right(self._page_tops, doc_y - self.DOCUMENT_MARGIN) - 1
        idx = max(0, min(idx, self._page_count - 1))

        page_w = self._page_sizes[idx][0] * scale
        x_offset = max(0, (doc_w - page_w) / 2) + self.DOCUMENT_MARGIN
        y_offset = self._page_tops[idx] + self.DOCUMENT_MARGIN

        pdf_x = (doc_x - x_offset) / scale
        pdf_y = (doc_y - y_offset) / scale

        return idx, QPointF(pdf_x, pdf_y)

    def get_page_info_for_page(self, page_index: int) -> dict | None:
        """返回页面布局信息（供 TextSelectionOverlay 的 _get_page_info_for_page 使用）。"""
        if page_index < 0 or page_index >= self._page_count:
            return None
        scale = self._zoom * self._dpi_scale
        doc_w = self._max_page_width * scale + self.DOCUMENT_MARGIN * 2
        page_w = self._page_sizes[page_index][0] * scale

        page_x = max(0, (doc_w - page_w) / 2) + self.DOCUMENT_MARGIN
        page_y = self._page_tops[page_index] + self.DOCUMENT_MARGIN

        vbar = self._scroll_area.verticalScrollBar()
        hbar = self._scroll_area.horizontalScrollBar()

        return {
            "page_x": page_x - hbar.value(),
            "page_y": page_y - vbar.value(),
            "scale": scale,
        }
