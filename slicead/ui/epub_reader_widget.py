import json
import os
from typing import Any

from PySide6.QtCore import QObject, QTimer, Qt, QUrl, Signal, Slot
from PySide6.QtWidgets import QApplication, QLabel, QStackedLayout, QVBoxLayout, QWidget

try:
    from PySide6.QtWebChannel import QWebChannel
    from PySide6.QtWebEngineWidgets import QWebEngineView

    HAS_WEBENGINE = True
except Exception:
    QWebChannel = None
    QWebEngineView = None
    HAS_WEBENGINE = False

from slicead.data.epub_annotation_repository import EpubAnnotationRepository
from slicead.infrastructure.epub_service import EpubService


class EpubBridge(QObject):
    locationChanged = Signal(str)
    selectionChanged = Signal(str, dict)
    annotationAdded = Signal(dict)
    jumpRequested = Signal(str)

    @Slot(str)
    def reportLocation(self, location: str):
        self.locationChanged.emit(str(location or ""))

    @Slot(str, str)
    def reportSelection(self, text: str, payload_json: str):
        payload: dict[str, Any] = {}
        try:
            parsed = json.loads(str(payload_json or "{}"))
            if isinstance(parsed, dict):
                payload = parsed
        except Exception:
            payload = {}
        self.selectionChanged.emit(str(text or ""), payload)

    @Slot(str)
    def addAnnotation(self, payload_json: str):
        payload: dict[str, Any] = {}
        try:
            parsed = json.loads(str(payload_json or "{}"))
            if isinstance(parsed, dict):
                payload = parsed
        except Exception:
            payload = {}
        self.annotationAdded.emit(payload)

    @Slot(str)
    def requestJump(self, location: str):
        self.jumpRequested.emit(str(location or ""))


class EpubReaderWidget(QWidget):
    locationChanged = Signal(str)
    selectionChanged = Signal(str, dict)
    annotationAdded = Signal(dict)
    jumpRequested = Signal(str)
    contextMenuRequested = Signal(object)

    def __init__(self, parent=None, epub_service: EpubService | None = None, annotation_repository: EpubAnnotationRepository | None = None):
        super().__init__(parent)
        self.epub_service = epub_service or EpubService()
        self.annotation_repository = annotation_repository
        self.book_id = ""
        self.filepath = ""
        self.current_location = ""
        self.selected_text = ""
        self.selected_payload: dict[str, Any] = {}
        self._pending_location = ""
        self._pending_annotations: list[dict[str, Any]] = []
        self._pending_scrollbar_theme: tuple[str, str] = ("#4f86f7", "#6b7280")
        self._pending_reading_style: dict[str, Any] = {}
        self._reader_mode = "continuous"
        self._page_spacing = 10

        self._layout = QStackedLayout(self)
        self._unavailable_label = QLabel(
            "EPUB 阅读模式需要 QtWebEngine。当前运行环境未加载 QtWebEngine，无法打开 EPUB。"
        )
        self._unavailable_label.setWordWrap(True)
        self._unavailable_label.setStyleSheet("padding: 32px; color: #d1d5db; background: #202228;")
        self._layout.addWidget(self._unavailable_label)

        self.view = None
        self.channel = None
        self.bridge = EpubBridge(self)
        self.bridge.locationChanged.connect(self._on_location_changed)
        self.bridge.selectionChanged.connect(self._on_selection_changed)
        self.bridge.annotationAdded.connect(self._on_annotation_added)
        self.bridge.jumpRequested.connect(self.jumpRequested.emit)

        if HAS_WEBENGINE and QWebEngineView is not None and QWebChannel is not None:
            container = QWidget(self)
            container_layout = QVBoxLayout(container)
            container_layout.setContentsMargins(0, 0, 0, 0)
            self.view = QWebEngineView(container)
            self.channel = QWebChannel(self.view.page())
            self.channel.registerObject("sliceadBridge", self.bridge)
            self.view.page().setWebChannel(self.channel)
            self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            self.view.customContextMenuRequested.connect(self._on_context_menu_requested)
            container_layout.addWidget(self.view)
            self._layout.addWidget(container)
            self._layout.setCurrentWidget(container)
            self.view.loadFinished.connect(self._on_load_finished)
        else:
            self._layout.setCurrentWidget(self._unavailable_label)

    def is_available(self) -> bool:
        return bool(HAS_WEBENGINE and self.view is not None and self.epub_service.is_available())

    def load_epub(
        self,
        filepath: str,
        book_id: str,
        location: str = "",
        *,
        reader_mode: str = "continuous",
        page_spacing: int = 10,
    ):
        self.filepath = str(filepath or "")
        self.book_id = str(book_id or "")
        self.current_location = str(location or "")
        self._pending_location = self.current_location
        self.selected_text = ""
        self.selected_payload = {}
        self._reader_mode = "discrete" if str(reader_mode or "").strip().lower() == "discrete" else "continuous"
        try:
            self._page_spacing = max(0, min(160, int(page_spacing or 10)))
        except Exception:
            self._page_spacing = 10

        if not self.is_available():
            self._layout.setCurrentWidget(self._unavailable_label)
            return

        html_value, cache_dir, _toc = self.epub_service.build_reader_html(
            self.filepath,
            reader_mode=self._reader_mode,
            initial_location=self.current_location,
            page_spacing=self._page_spacing,
        )
        self._pending_annotations = []
        if self.annotation_repository is not None and self.book_id:
            try:
                self._pending_annotations = self.annotation_repository.list_annotations(self.book_id)
            except Exception:
                self._pending_annotations = []

        reader_path = os.path.join(cache_dir, "slicead_reader.html")
        view = self.view
        if view is None:
            return
        try:
            with open(reader_path, "w", encoding="utf-8") as fh:
                fh.write(html_value)
            view.load(QUrl.fromLocalFile(reader_path))
        except Exception:
            base_url = QUrl.fromLocalFile(cache_dir.rstrip("/\\") + "/")
            view.setHtml(html_value, base_url)

    def _on_load_finished(self, ok: bool):
        if not ok or self.view is None:
            return
        if self._pending_annotations:
            payload = json.dumps(self._pending_annotations, ensure_ascii=False)
            self.view.page().runJavaScript(f"window.sliceadApplyAnnotations({json.dumps(payload)});")
        if self._pending_location:
            QTimer.singleShot(60, lambda: self.jump_to_location(self._pending_location))
        self.apply_reader_theme(*self._pending_scrollbar_theme)
        # 延迟注入阅读样式，确保 DOM 渲染完成
        QTimer.singleShot(100, self._apply_pending_reading_style)

    def _on_location_changed(self, location: str):
        clean = str(location or "")
        self.current_location = clean
        self.locationChanged.emit(clean)

    def _on_selection_changed(self, text: str, payload: dict):
        self.selected_text = str(text or "")
        self.selected_payload = dict(payload or {})
        self.selectionChanged.emit(self.selected_text, self.selected_payload)

    def _on_annotation_added(self, payload: dict):
        item = dict(payload or {})
        if self.annotation_repository is not None and self.book_id:
            try:
                item = self.annotation_repository.add_annotation(self.book_id, item)
            except Exception:
                pass
        self.annotationAdded.emit(item)

    def _on_context_menu_requested(self, pos):
        if self.view is None:
            self.contextMenuRequested.emit(pos)
            return
        try:
            self.view.page().runJavaScript(
                "window.sliceadGetSelectionForHost ? window.sliceadGetSelectionForHost() : '';",
                lambda result, menu_pos=pos: self._finish_context_menu_request(menu_pos, result),
            )
        except Exception:
            self.contextMenuRequested.emit(pos)

    def _finish_context_menu_request(self, pos, result):
        try:
            parsed = json.loads(str(result or "{}"))
            if isinstance(parsed, dict):
                text = str(parsed.get("quote", "") or "")
                payload = parsed.get("payload", {})
                if not isinstance(payload, dict):
                    payload = {}
                self.selected_text = text
                self.selected_payload = dict(payload)
                self.selectionChanged.emit(self.selected_text, self.selected_payload)
        except Exception:
            pass
        self.contextMenuRequested.emit(pos)

    def jump_to_location(self, location: str, flash: bool = True):
        clean = str(location or "").strip()
        if not clean:
            return
        self._pending_location = clean
        if self.view is None:
            return
        self.view.page().runJavaScript(f"window.sliceadJumpToLocation({json.dumps(clean)}, {str(bool(flash)).lower()});")

    def highlight_search_result(self, location: str):
        self.jump_to_location(location, flash=True)

    def apply_reader_theme(self, primary_color: str = "#4f86f7", neutral_color: str = "#6b7280"):
        self._pending_scrollbar_theme = (str(primary_color or "#4f86f7"), str(neutral_color or "#6b7280"))
        if self.view is None:
            return
        script = (
            "window.sliceadSetScrollbarTheme && "
            f"window.sliceadSetScrollbarTheme({json.dumps(self._pending_scrollbar_theme[0])}, "
            f"{json.dumps(self._pending_scrollbar_theme[1])});"
        )
        try:
            self.view.page().runJavaScript(script)
        except Exception:
            pass

    def apply_reading_style(
        self,
        *,
        night_mode: bool = False,
        line_height: float = 1.6,
        letter_spacing: float = 0.0,
        font_size: int = 18,
    ):
        """通过 JS 注入 CSS 实现 EPUB 夜间模式及排版设置。"""
        # 始终保存最新参数，以便页面重新加载后也能应用
        self._pending_reading_style = {
            "night_mode": bool(night_mode),
            "line_height": float(line_height),
            "letter_spacing": float(letter_spacing),
            "font_size": int(font_size),
        }
        self._inject_reading_css(self._pending_reading_style)

    def _apply_pending_reading_style(self):
        """页面加载完成后，重新注入已保存的阅读样式。"""
        if self._pending_reading_style:
            self._inject_reading_css(self._pending_reading_style)

    def _inject_reading_css(self, params: dict):
        """执行实际的 CSS 注入。"""
        if self.view is None:
            return
        night_mode = bool(params.get("night_mode", False))
        line_height = float(params.get("line_height", 1.6))
        letter_spacing = float(params.get("letter_spacing", 0.0))
        font_size = int(params.get("font_size", 18))

        # 构建 CSS —— 选择器覆盖 epub 章节内容
        css_parts: list[str] = []
        if night_mode:
            css_parts.append("html, body { background-color: #000000 !important; color: #999999 !important; }")
            css_parts.append(
                "#slicead-reader, #slicead-reader *, .slicead-chapter, .slicead-chapter * {"
                "  color: #999999 !important;"
                "  background-color: transparent !important;"
                "}"
            )
            css_parts.append(
                "a, a * { color: #8bb9ff !important; }"
            )
        css_parts.append(
            f"#slicead-reader, #slicead-reader *, .slicead-chapter, .slicead-chapter * "
            f"{{ line-height: {line_height:.1f} !important; }}"
        )
        css_parts.append(
            f"#slicead-reader, #slicead-reader *, .slicead-chapter, .slicead-chapter * "
            f"{{ letter-spacing: {letter_spacing:.1f}px !important; }}"
        )
        css_parts.append(
            f"#slicead-reader, #slicead-reader *, .slicead-chapter, .slicead-chapter * "
            f"{{ font-size: {int(font_size)}px !important; }}"
        )

        css_text = " ".join(css_parts)
        css_json = json.dumps(css_text)
        script = (
            "(function(){"
            "  var s = document.getElementById('slicead-reading-style');"
            "  if (!s) { s = document.createElement('style'); s.id = 'slicead-reading-style'; document.head.appendChild(s); }"
            "  s.textContent = " + css_json + ";"
            "})();"
        )
        try:
            self.view.page().runJavaScript(script)
        except Exception:
            pass

    def set_reader_mode(self, reader_mode: str = "continuous", page_spacing: int = 10):
        self._reader_mode = "discrete" if str(reader_mode or "").strip().lower() == "discrete" else "continuous"
        try:
            self._page_spacing = max(0, min(160, int(page_spacing or 10)))
        except Exception:
            self._page_spacing = 10
        if self.view is None:
            return
        script = (
            "window.sliceadSetReaderMode && "
            f"window.sliceadSetReaderMode({json.dumps(self._reader_mode)}, {int(self._page_spacing)});"
        )
        try:
            self.view.page().runJavaScript(script)
        except Exception:
            pass

    def clear_selection_state(self):
        self.selected_text = ""
        self.selected_payload = {}

    def copy_selection_to_clipboard(self):
        text = " ".join(str(self.selected_text or "").split())
        if text:
            QApplication.clipboard().setText(text)
        if self.view is None:
            return
        try:
            self.view.page().runJavaScript(
                "window.sliceadCopySelection ? window.sliceadCopySelection() : '';",
                self._copy_selection_js_result,
            )
        except Exception:
            pass

    def _copy_selection_js_result(self, result):
        text = " ".join(str(result or "").split())
        if text:
            self.selected_text = text
            QApplication.clipboard().setText(text)

    def apply_selection_annotation(self, kind: str, color: str = ""):
        if self.view is None:
            return
        annotation_kind = "underline" if str(kind or "").strip().lower() == "underline" else "highlight"
        script = (
            "window.sliceadAnnotateSelection && "
            f"window.sliceadAnnotateSelection({json.dumps(annotation_kind)}, {json.dumps(str(color or ''))});"
        )
        try:
            self.view.page().runJavaScript(script)
        except Exception:
            return
        self.clear_selection_state()

    def clear_web_selection(self):
        self.clear_selection_state()
        if self.view is None:
            return
        try:
            self.view.page().runJavaScript("window.sliceadClearSelection && window.sliceadClearSelection();")
        except Exception:
            pass

    def scroll_by(self, dx: int = 0, dy: int = 0):
        if self.view is None:
            return
        self.view.page().runJavaScript(f"window.scrollBy({int(dx)}, {int(dy)});")

    def step_page(self, direction: int = 1):
        if self.view is None:
            return
        step = -1 if int(direction or 0) < 0 else 1
        self.view.page().runJavaScript(f"window.sliceadStepPage && window.sliceadStepPage({step});")

    def set_reader_zoom(self, factor: float):
        if self.view is None:
            return
        try:
            self.view.setZoomFactor(max(0.4, min(3.0, float(factor))))
        except Exception:
            pass

    def reader_zoom(self) -> float:
        if self.view is None:
            return 1.0
        try:
            return float(self.view.zoomFactor())
        except Exception:
            return 1.0
