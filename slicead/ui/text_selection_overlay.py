"""
Text Selection Overlay for PDF Reader - v4

修复：
1. 选中框合并，去除竖线和重叠
2. 复制时去除多余的点号
3. 右键点击已有标注可清除
"""

import fitz
import math
import json
import sqlite3
import os
import bisect
from typing import Any, cast
from slicead.app import debug
from slicead.infrastructure.mupdf_logging import configure_mupdf_logging

configure_mupdf_logging()
from PySide6.QtWidgets import QWidget, QMenu, QApplication, QColorDialog, QMessageBox, QInputDialog, QToolTip
from PySide6.QtCore import Qt, QTimer, QRectF, QPointF, Signal, QEvent
from PySide6.QtGui import QPainter, QColor, QPen, QBrush, QAction


class AnnotationDB:
    """标注数据库管理"""

    def __init__(self, db_path=None):
        if db_path is None:
            app_data = os.path.join(os.path. expanduser("~"), ". slicead")
            os.makedirs(app_data, exist_ok=True)
            db_path = os. path.join(app_data, "annotations.db")

        self.db_path = db_path
        self._init_db()

    def _init_db(self):
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS annotations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_path TEXT NOT NULL,
                page_num INTEGER NOT NULL,
                ann_type TEXT NOT NULL,
                color_r REAL,
                color_g REAL,
                color_b REAL,
                rects TEXT NOT NULL,
                text TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        try:
            cursor.execute("PRAGMA table_info(annotations)")
            columns = {str(row[1]) for row in cursor.fetchall()}
            if "note" not in columns:
                cursor.execute("ALTER TABLE annotations ADD COLUMN note TEXT DEFAULT ''")
        except Exception:
            pass
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_file_page ON annotations(file_path, page_num)")
        conn.commit()
        conn.close()

    def add_annotation(self, file_path, page_num, ann_type, color, rects, text="", note=""):
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        rects_json = json.dumps([[r.x0, r.y0, r.x1, r.y1] for r in rects])
        cursor.execute("""
            INSERT INTO annotations (file_path, page_num, ann_type, color_r, color_g, color_b, rects, text, note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (file_path, page_num, ann_type, color[0], color[1], color[2], rects_json, text, note))
        conn.commit()
        ann_id = cursor. lastrowid
        conn.close()
        return ann_id

    def get_annotations(self, file_path, page_num):
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, ann_type, color_r, color_g, color_b, rects, text, COALESCE(note, '')
            FROM annotations
            WHERE file_path = ? AND page_num = ?
        """, (file_path, page_num))

        results = []
        for row in cursor.fetchall():
            rects_data = json.loads(row[5])
            rects = [fitz.Rect(r) for r in rects_data]
            results.append({
                'id': row[0],
                'type': row[1],
                'color': (row[2], row[3], row[4]),
                'rects': rects,
                'text': row[6],
                'note': row[7],
            })
        conn.close()
        return results

    def update_annotation_note(self, ann_id, note):
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        cursor.execute("UPDATE annotations SET note = ? WHERE id = ?", (str(note or ""), int(ann_id)))
        conn.commit()
        changed = cursor.rowcount
        conn.close()
        return changed > 0

    def delete_annotation(self, ann_id):
        conn = sqlite3.connect(self. db_path)
        cursor = conn. cursor()
        cursor.execute("DELETE FROM annotations WHERE id = ? ", (ann_id,))
        conn.commit()
        conn.close()

    def get_all_annotations(self, file_path):
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        cursor.execute("""
            SELECT page_num, ann_type, color_r, color_g, color_b, rects, text, created_at, COALESCE(note, '')
            FROM annotations
            WHERE file_path = ?  
            ORDER BY page_num, created_at
        """, (file_path,))

        results = []
        for row in cursor.fetchall():
            results.append({
                'page': row[0],
                'type': row[1],
                'color': (row[2], row[3], row[4]),
                'rects': json.loads(row[5]),
                'text': row[6],
                'created_at': row[7],
                'note': row[8],
            })
        conn.close()
        return results


class TextSelectionOverlay(QWidget):
    """文字选择覆盖层 - v4"""

    text_selected = Signal(str)
    DOCUMENT_MARGIN = 6
    TEXT_HIT_X_TOLERANCE_PT = 10.0
    TEXT_HIT_Y_TOLERANCE_PT = 7.0
    DEBUG_MODE = debug.text_selection_enabled()  # True 仅用于开发调试绘制（性能影响较大）
    SENTENCE_PUNCTUATIONS = {"。", "？", ".", "?", "．"}

    def __init__(self, pdf_view, parent=None):
        super().__init__(parent)

        self.pdf_view = pdf_view
        self.pdf_filepath = None
        self.fitz_doc = None
        self._owns_fitz_doc: bool = True  # 若从外部传入 doc 则 False，不负责关闭

        # 标注数据库
        self.annotation_db = AnnotationDB()
        self._page_annotations = []
        self._temporary_focus_mark = None
        self._hover_note_ann_id = 0
        self._pdf_textbox_annotations = []
        self._active_pdf_textbox_xref = 0
        self._active_pdf_textbox_page = -1
        self._pdf_textbox_drag_mode = ""
        self._pdf_textbox_drag_start_point = None
        self._pdf_textbox_drag_start_rect = None
        self._pdf_textbox_drag_changed = False
        self._pdf_textbox_drag_hidden_button = False
        self._pdf_textbox_toggle_button_press = None
        self._expanded_pdf_textbox_key = None
        self._pdf_textbox_edit_handler = None
        self._pdf_textbox_delete_handler = None
        self._pdf_textbox_update_handler = None
        self._pdf_textbox_toggle_hidden_handler = None

        # Selection state
        self._is_selecting = False
        self._selection_start = None
        self._selection_end = None
        self._selection_start_page = None
        self._selection_end_page = None
        self._selected_text = ""
        # 合并后的矩形: list[fitz.Rect] 或 list[(page_index:int, fitz.Rect)]
        self._selected_rects = []
        self._explain_handler = None

        # 文本选择自动纳入句尾符号
        self._auto_include_sentence_punct = True

        # 注意力聚焦线（按住延展）
        self._focus_line_enabled = False
        self._focus_line_anchor = None  # (page_index, x, y) in PDF coords
        self._focus_line_line_index = 0
        self._focus_line_completed_lines = []
        self._focus_line_length = 0.0
        self._focus_line_min_length = 0.0
        self._focus_line_color = QColor(79, 134, 247, 200)
        self._focus_line_current_color = QColor(79, 134, 247, 220)
        self._focus_line_non_current_color = QColor(159, 188, 251, 190)
        self._focus_line_non_current_max_lines = 3
        self._focus_line_scroll_ahead_lines = 3
        self._focus_line_algorithm = "extend_hold"
        self._focus_line_auto_flip_guard_page = None
        self._focus_line_auto_flip_ready_marker = None
        self._focus_line_hold_active = False

        self._focus_line_k_ms = 320
        self._focus_line_cwnd = 2.0
        self._focus_line_cwnd_min = 1.0
        self._focus_line_cwnd_max = 90.0
        self._focus_line_cwnd_initial = 2.0
        self._focus_line_speed_boost = 1.6
        self._focus_line_hold_ms = 0
        self._focus_line_release_ms = 0
        self._focus_line_last_cwnd_for_shrink = 2.0
        self._focus_line_shrink_ramp_ms = 500
        self._focus_line_logistic_a = 8.0
        self._focus_line_shrink_min_speed = 1.0
        self._focus_line_shrink_max_speed = 80.0
        self._focus_line_shrink_speed = 0.0
        self._focus_line_shrink_elapsed_ms = 0
        self._focus_line_threshold_p = 10
        self._focus_line_phase = 1
        self._focus_line_v = 0.0
        self._focus_line_phase2_linear = False
        self._focus_line_phase2_catchup = False
        self._focus_line_cs = 0
        self._focus_line_cs_decay_ms = 2000
        self._focus_line_cs_timer = QTimer(self)
        self._focus_line_cs_timer.setInterval(self._focus_line_cs_decay_ms)
        self._focus_line_cs_timer.timeout.connect(self._decay_focus_line_cs)
        self._focus_line_shrink_delay_ms = 5000
        self._focus_line_shrink_delay_timer = QTimer(self)
        self._focus_line_shrink_delay_timer.setSingleShot(True)
        self._focus_line_shrink_delay_timer.timeout.connect(self._start_focus_line_shrink)

        self._focus_line_extend_timer = QTimer(self)
        self._focus_line_extend_timer.setInterval(30)
        self._focus_line_extend_timer.timeout.connect(self._extend_focus_line)
        self._focus_line_shrink_timer = QTimer(self)
        self._focus_line_shrink_timer.setInterval(30)
        self._focus_line_shrink_timer.timeout.connect(self._shrink_focus_line)

        # 拥塞控制风格的增长参数
        self._focus_line_growth_cwnd = 6.0
        self._focus_line_ssthresh = 140.0
        self._focus_line_linear_step = 2.0

        # Long press detection
        self._long_press_timer = QTimer(self)
        self._long_press_timer.setSingleShot(True)
        self._long_press_timer.timeout.connect(self._on_long_press)
        self._long_press_pos = None
        self._long_press_triggered = False
        self. LONG_PRESS_DURATION = 80
        self._pdf_textbox_toggle_drag_delay_ms = 220
        self._pdf_textbox_toggle_drag_timer = QTimer(self)
        self._pdf_textbox_toggle_drag_timer.setSingleShot(True)
        self._pdf_textbox_toggle_drag_timer.timeout.connect(self._begin_pdf_textbox_toggle_button_drag)

        # Text cache
        self._text_blocks_cache = {}
        self._chars_cache = {}
        self._current_page = -1
        self._page_sizes_cache = None  # list[(w_pt, h_pt)]
        self._multipage_layout_cache = None

        # 拖拽选区节流（提升连续滚动下的流畅度）
        self._selection_update_timer = QTimer(self)
        self._selection_update_timer.setSingleShot(True)
        self._selection_update_timer.timeout.connect(self._apply_pending_selection_update)
        self._last_applied_selection_key = None

        # 连续模式：滚动时防抖加载多页标注
        self._scroll_annotation_timer = QTimer(self)
        self._scroll_annotation_timer.setSingleShot(True)
        self._scroll_annotation_timer.setInterval(100)
        self._scroll_annotation_timer.timeout.connect(self._reload_visible_annotations)
        self._cached_visible_pages: list[int] = []

        # Widget setup
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        # Colors
        self._selection_color = QColor(79, 134, 247, 80)
        self._selection_border_color = QColor(79, 134, 247, 200)

        # Search highlights (transient)
        self._search_highlights = {}
        self._search_highlight_color = QColor(79, 134, 247, 80)

        # Install overlay
        self._install_on_viewport()

        # Connect signals
        self. pdf_view.pageNavigator(). currentPageChanged.connect(self._on_page_changed)
        try:
            self. pdf_view.zoomFactorChanged.connect(self._on_zoom_changed)
        except:
            pass
        self.pdf_view.horizontalScrollBar().valueChanged.connect(self. update)
        self.pdf_view.verticalScrollBar().valueChanged.connect(self. update)
        self.pdf_view.horizontalScrollBar().valueChanged.connect(self._on_view_scrolled)
        self.pdf_view.verticalScrollBar().valueChanged.connect(self._on_view_scrolled)

        self._focus_line_scroll_check_timer = QTimer(self)
        self._focus_line_scroll_check_timer.setSingleShot(True)
        self._focus_line_scroll_check_timer.timeout.connect(self._handle_focus_line_scroll_check)
        self._focus_line_last_scroll_direction = 1
        self._focus_line_last_vscroll_value = None

    def set_explain_handler(self, handler):
        """设置解释回调，形如 handler(text:str, context:dict)."""
        self._explain_handler = handler

    def set_pdf_textbox_handlers(self, edit_handler=None, delete_handler=None, update_handler=None, toggle_hidden_handler=None):
        self._pdf_textbox_edit_handler = edit_handler
        self._pdf_textbox_delete_handler = delete_handler
        self._pdf_textbox_update_handler = update_handler
        self._pdf_textbox_toggle_hidden_handler = toggle_hidden_handler

    def _install_on_viewport(self):
        viewport = self.pdf_view.viewport()
        self.setParent(viewport)
        self.setGeometry(viewport.rect())
        self.raise_()
        self.show()
        viewport.installEventFilter(self)

    def eventFilter(self, watched, event):
        if watched != self.pdf_view.viewport():
            return super().eventFilter(watched, event)

        try:
            host = self.parent()
            if host is not None and bool(getattr(host, "_is_textbox_insert_mode", False)):
                return False
        except Exception:
            pass

        event_type = event. type()

        if event_type == QEvent.Type.Resize:
            self. setGeometry(self. pdf_view.viewport().rect())
            self. update()
            return False

        if event_type == QEvent.Type.Wheel:
            self._on_view_scrolled()

        if event_type == QEvent.Type.MouseButtonDblClick:
            pos = QPointF(event.position())
            textbox = self._get_pdf_textbox_at_screen_position(pos)
            if event.button() == Qt.MouseButton.LeftButton and textbox and not self._is_pdf_textbox_hidden(textbox):
                self._set_active_pdf_textbox(textbox)
                self._edit_pdf_textbox(textbox)
                return True

        # 鼠标按下
        if event_type == QEvent.Type.MouseButtonPress:
            pos = QPointF(event. position())
            loc = self._screen_to_pdf_with_page(pos)
            textbox, control_name = self._get_pdf_textbox_control_at_position(pos)
            if textbox is None:
                textbox = self._get_pdf_textbox_at_screen_position(pos)

            if event.button() == Qt.MouseButton.LeftButton:
                if textbox and control_name == "toggle_hidden":
                    self._set_active_pdf_textbox(textbox)
                    self._begin_pdf_textbox_toggle_button_press(textbox, loc)
                    self.setFocus()
                    self.update()
                    return True

                if textbox and control_name == "expand":
                    self._set_active_pdf_textbox(textbox)
                    key = self._pdf_textbox_key(textbox)
                    if key is not None and key == getattr(self, "_expanded_pdf_textbox_key", None):
                        self._expanded_pdf_textbox_key = None
                    else:
                        self._expanded_pdf_textbox_key = key
                    self.setFocus()
                    self.update()
                    return True

                if textbox:
                    self._set_active_pdf_textbox(textbox)
                    drag_mode = self._get_pdf_textbox_drag_mode(textbox, pos)
                    if drag_mode:
                        self._start_pdf_textbox_drag(textbox, drag_mode, loc)
                    self.setFocus()
                    self.update()
                    return True

                if self._get_active_pdf_textbox() is not None:
                    self._clear_active_pdf_textbox()
                    self.update()
                if self._collapse_expanded_pdf_textbox():
                    self.update()

                # 已有选中，点击取消
                if self._selected_text:
                    self._clear_selection()
                    return True

                if self._is_over_text(pos):
                    self._long_press_pos = pos
                    self._long_press_timer.start(self. LONG_PRESS_DURATION)
                    self._long_press_triggered = False
                    self. setFocus()
                    return True

            elif event.button() == Qt.MouseButton.RightButton:
                if textbox:
                    self._set_active_pdf_textbox(textbox)
                    self._show_pdf_textbox_menu(event.globalPosition().toPoint(), textbox)
                    self.update()
                    return True

                # 检查是否点击了已有标注
                pdf_pos = self._screen_to_pdf(pos)
                if pdf_pos:
                    clicked_ann = self._get_annotation_at_point(pdf_pos)
                    if clicked_ann:
                        # 点击了已有标注，显示标注菜单
                        self._show_annotation_menu(event.globalPosition(). toPoint(), clicked_ann)
                        return True

                if self._selected_text:
                    self._show_context_menu(event.globalPosition().toPoint())
                else:
                    self._show_empty_context_menu(event.globalPosition().toPoint())
                return True

        # 鼠标移动
        elif event_type == QEvent.Type.MouseMove:
            pos = QPointF(event.position())
            loc = self._screen_to_pdf_with_page(pos)

            if self._pdf_textbox_drag_mode:
                if self._update_pdf_textbox_drag(loc):
                    self.update()
                watched.setCursor(self._cursor_for_pdf_textbox_drag_mode(self._pdf_textbox_drag_mode))
                return True

            if getattr(self, "_pdf_textbox_toggle_button_press", None):
                watched.setCursor(Qt.CursorShape.SizeAllCursor)
                return True

            if self._is_selecting and self._long_press_triggered:
                loc = self._screen_to_pdf_with_page(pos)
                if loc:
                    page_index, pdf_pos = loc
                    self._selection_end_page = page_index
                    self._selection_end = pdf_pos
                    self._schedule_selection_update()
                return True

            elif self._long_press_timer.isActive() and self._long_press_pos:
                delta = pos - self._long_press_pos
                if delta.manhattanLength() > 3:
                    self._long_press_timer.stop()
                    if self._begin_text_selection_from_pos(self._long_press_pos):
                        loc = self._screen_to_pdf_with_page(pos)
                        if loc:
                            page_index, pdf_pos = loc
                            self._selection_end_page = page_index
                            self._selection_end = pdf_pos
                            self._schedule_selection_update()
                        return True

            textbox, control_name = self._get_pdf_textbox_control_at_position(pos)
            if textbox is None:
                textbox = self._get_pdf_textbox_at_screen_position(pos)
            if textbox:
                if control_name:
                    if control_name == "toggle_hidden" and self._is_pdf_textbox_hidden(textbox):
                        watched.setCursor(Qt.CursorShape.SizeAllCursor)
                    else:
                        watched.setCursor(Qt.CursorShape.PointingHandCursor)
                else:
                    watched.setCursor(self._cursor_for_pdf_textbox_drag_mode(self._get_pdf_textbox_drag_mode(textbox, pos)))
                return True

            # 检查是否在标注上，更改光标
            pdf_pos = self._screen_to_pdf(pos)
            self._update_note_hover(pdf_pos, event.globalPosition().toPoint())
            if pdf_pos and self._get_annotation_at_point(pdf_pos):
                watched. setCursor(Qt.CursorShape.PointingHandCursor)
            elif self._is_over_text(pos) or self._selected_text:
                watched.setCursor(Qt.CursorShape.IBeamCursor)
            else:
                watched.setCursor(Qt.CursorShape.ArrowCursor)

        # 鼠标释放
        elif event_type == QEvent.Type.MouseButtonRelease:
            if event.button() == Qt.MouseButton.LeftButton:
                if self._pdf_textbox_drag_mode:
                    self._finish_pdf_textbox_drag()
                    self._clear_pdf_textbox_toggle_button_press()
                    return True

                if getattr(self, "_pdf_textbox_toggle_button_press", None):
                    self._finish_pdf_textbox_toggle_button_press(QPointF(event.position()))
                    return True

                self._long_press_timer.stop()
                if self._is_selecting:
                    if self._selection_update_timer.isActive():
                        self._selection_update_timer.stop()
                    self._apply_pending_selection_update()
                    self._is_selecting = False
                    if self._selected_text:
                        self. text_selected.emit(self._selected_text)
                    return True

        return super().eventFilter(watched, event)

    def _on_view_scrolled(self):
        # 连续模式：防抖加载可见页标注
        if self._is_multipage_mode():
            self._scroll_annotation_timer.start()
        if not self._focus_line_enabled or not self._focus_line_hold_active:
            return
        try:
            vbar = self.pdf_view.verticalScrollBar()
            current_v = int(vbar.value())
            last_v = self._focus_line_last_vscroll_value
            if last_v is not None:
                if current_v > last_v:
                    self._focus_line_last_scroll_direction = 1
                elif current_v < last_v:
                    self._focus_line_last_scroll_direction = -1
            self._focus_line_last_vscroll_value = current_v
        except Exception:
            self._focus_line_last_scroll_direction = 1
        try:
            self._focus_line_scroll_check_timer.start(60)
        except Exception:
            self._handle_focus_line_scroll_check()

    def _handle_focus_line_scroll_check(self):
        if not self._focus_line_enabled or not self._focus_line_hold_active:
            return
        self.ensure_focus_line_visible_on_scroll(direction=self._focus_line_last_scroll_direction)

    def _get_annotation_at_point(self, pdf_point):
        """获取指定点所在的标注"""
        ordered_annotations = sorted(
            self._page_annotations,
            key=lambda item: 0 if str(item.get("type", "")).lower() == "note" else 1,
        )
        for ann in ordered_annotations:
            for rect in ann.get("rects", []):
                if rect.contains(pdf_point):
                    return ann
        return None

    def _get_note_annotation_at_point(self, pdf_point):
        for ann in self._page_annotations:
            if str(ann.get("type", "") or "").strip().lower() != "note":
                continue
            for rect in ann.get("rects", []):
                try:
                    if rect.contains(pdf_point):
                        return ann
                except Exception:
                    continue
        return None

    def _update_note_hover(self, pdf_pos, global_pos=None):
        note_ann = self._get_note_annotation_at_point(pdf_pos) if pdf_pos else None
        if not isinstance(note_ann, dict):
            note_ann = {}
        note_id = int(note_ann.get("id", 0) or 0)
        if note_id <= 0:
            if self._hover_note_ann_id:
                self._hover_note_ann_id = 0
                QToolTip.hideText()
            return
        note_text = str(note_ann.get("note", "") or "").strip()
        if not note_text:
            return
        self._hover_note_ann_id = note_id
        if global_pos is not None:
            QToolTip.showText(global_pos, note_text, self.pdf_view.viewport())

    def _set_active_pdf_textbox(self, textbox):
        if not isinstance(textbox, dict):
            self._active_pdf_textbox_xref = 0
            self._active_pdf_textbox_page = -1
            return
        self._active_pdf_textbox_xref = int(textbox.get("annot_xref", 0) or 0)
        self._active_pdf_textbox_page = int(textbox.get("page_index", self._current_page) or self._current_page)

    def _clear_active_pdf_textbox(self):
        self._active_pdf_textbox_xref = 0
        self._active_pdf_textbox_page = -1
        self._pdf_textbox_drag_mode = ""
        self._pdf_textbox_drag_start_point = None
        self._pdf_textbox_drag_start_rect = None
        self._pdf_textbox_drag_changed = False
        self._pdf_textbox_drag_hidden_button = False
        self._clear_pdf_textbox_toggle_button_press()

    def _clear_pdf_textbox_toggle_button_press(self):
        timer = getattr(self, "_pdf_textbox_toggle_drag_timer", None)
        if isinstance(timer, QTimer) and timer.isActive():
            timer.stop()
        self._pdf_textbox_toggle_button_press = None

    def _begin_pdf_textbox_toggle_button_press(self, textbox, loc):
        self._clear_pdf_textbox_toggle_button_press()
        if not isinstance(textbox, dict):
            return
        self._pdf_textbox_toggle_button_press = {
            "textbox": textbox,
            "key": self._pdf_textbox_key(textbox),
            "loc": loc,
        }
        if self._is_pdf_textbox_hidden(textbox):
            timer = getattr(self, "_pdf_textbox_toggle_drag_timer", None)
            if isinstance(timer, QTimer):
                timer.start(int(getattr(self, "_pdf_textbox_toggle_drag_delay_ms", 220) or 220))

    def _begin_pdf_textbox_toggle_button_drag(self):
        press = getattr(self, "_pdf_textbox_toggle_button_press", None)
        if not isinstance(press, dict):
            return
        textbox = press.get("textbox")
        if not isinstance(textbox, dict) or not self._is_pdf_textbox_hidden(textbox):
            self._clear_pdf_textbox_toggle_button_press()
            return
        if press.get("key") != self._pdf_textbox_key(textbox):
            self._clear_pdf_textbox_toggle_button_press()
            return
        loc = press.get("loc")
        if not loc:
            self._clear_pdf_textbox_toggle_button_press()
            return
        self._set_active_pdf_textbox(textbox)
        self._start_pdf_textbox_drag(textbox, "move", loc, hidden_button=True)
        self.update()

    def _finish_pdf_textbox_toggle_button_press(self, screen_pos: QPointF) -> bool:
        press = getattr(self, "_pdf_textbox_toggle_button_press", None)
        self._clear_pdf_textbox_toggle_button_press()
        if not isinstance(press, dict):
            return False
        textbox = press.get("textbox")
        if not isinstance(textbox, dict):
            return False
        if press.get("key") != self._pdf_textbox_key(textbox):
            return False
        released_textbox, control_name = self._get_pdf_textbox_control_at_position(screen_pos)
        if released_textbox is not textbox or control_name != "toggle_hidden":
            return False
        self._toggle_pdf_textbox_hidden(textbox)
        return True

    def _get_active_pdf_textbox(self):
        target_xref = int(getattr(self, "_active_pdf_textbox_xref", 0) or 0)
        target_page = int(getattr(self, "_active_pdf_textbox_page", -1) or -1)
        if target_xref <= 0:
            return None
        for textbox in self._pdf_textbox_annotations:
            if int(textbox.get("annot_xref", 0) or 0) == target_xref and int(textbox.get("page_index", -1) or -1) == target_page:
                return textbox
        return None

    def _pdf_textbox_key(self, textbox) -> tuple[int, int] | None:
        if not isinstance(textbox, dict):
            return None
        try:
            return (
                int(textbox.get("page_index", self._current_page) or self._current_page),
                int(textbox.get("annot_xref", 0) or 0),
            )
        except Exception:
            return None

    def _is_pdf_textbox_hidden(self, textbox) -> bool:
        return bool(isinstance(textbox, dict) and textbox.get("hidden"))

    def _is_pdf_textbox_expanded(self, textbox) -> bool:
        key = self._pdf_textbox_key(textbox)
        return bool(key is not None and key == getattr(self, "_expanded_pdf_textbox_key", None))

    def _collapse_expanded_pdf_textbox(self) -> bool:
        if getattr(self, "_expanded_pdf_textbox_key", None) is None:
            return False
        self._expanded_pdf_textbox_key = None
        return True

    def _expanded_pdf_textbox_screen_rect(self, screen_rect: QRectF) -> QRectF:
        viewport = self.pdf_view.viewport()
        margin = 8.0
        max_width = max(120.0, float(viewport.width()) - margin * 2.0)
        max_height = max(80.0, float(viewport.height()) - margin * 2.0)
        desired_width = max(float(screen_rect.width()), min(max_width, max(320.0, float(screen_rect.width()) * 2.2)))
        desired_height = max(float(screen_rect.height()), min(max_height, max(180.0, float(screen_rect.height()) * 2.4)))
        left = min(max(margin, float(screen_rect.left())), max(margin, max_width + margin - desired_width))
        top = min(max(margin, float(screen_rect.top())), max(margin, max_height + margin - desired_height))
        return QRectF(left, top, desired_width, desired_height)

    def _pdf_textbox_draw_rect(self, textbox, screen_rect: QRectF | None = None) -> QRectF | None:
        if not isinstance(textbox, dict):
            return None
        if screen_rect is None:
            rect = textbox.get("rect")
            if not isinstance(rect, fitz.Rect):
                return None
            page_index = int(textbox.get("page_index", self._current_page) or self._current_page)
            screen_rect = self._pdf_to_screen_for_page(page_index, rect)
        if not screen_rect:
            return None
        if self._is_pdf_textbox_expanded(textbox) and not self._is_pdf_textbox_hidden(textbox):
            return self._expanded_pdf_textbox_screen_rect(screen_rect)
        return QRectF(screen_rect)

    def _pdf_textbox_control_rects(self, textbox, screen_rect: QRectF | None = None) -> dict[str, QRectF]:
        draw_rect = self._pdf_textbox_draw_rect(textbox, screen_rect)
        if not draw_rect:
            return {}
        pad = 3.0
        gap = 2.0
        hidden = self._is_pdf_textbox_hidden(textbox)
        max_size = 24.0 if hidden else 22.0
        if hidden:
            size = max(18.0, min(max_size, min(float(draw_rect.width()), float(draw_rect.height())) * 0.38))
        else:
            available_height = max(12.0, float(draw_rect.height()) - pad * 2.0 - gap)
            size = max(12.0, min(max_size, available_height / 2.0, float(draw_rect.width()) * 0.24))
        right = float(draw_rect.right()) - pad
        top = float(draw_rect.top()) + pad
        control_left = max(float(draw_rect.left()) + pad, right - size)
        toggle_rect = QRectF(control_left, top, size, size)
        controls = {"toggle_hidden": toggle_rect}
        if not hidden:
            controls["expand"] = QRectF(control_left, top + size + gap, size, size)
        return controls

    def _pdf_textbox_text_rect(self, draw_rect: QRectF, controls: dict[str, QRectF]) -> QRectF:
        right_padding = 8.0
        if controls:
            leftmost_control = min(float(rect.left()) for rect in controls.values())
            right_padding = max(right_padding, float(draw_rect.right()) - leftmost_control + 8.0)
        max_right_padding = max(8.0, float(draw_rect.width()) - 28.0)
        right_padding = min(right_padding, max_right_padding)
        return draw_rect.adjusted(8.0, 8.0, -right_padding, -6.0)

    def _get_pdf_textbox_control_at_position(self, screen_pos: QPointF):
        for textbox in reversed(self._pdf_textbox_annotations):
            rect = textbox.get("rect") if isinstance(textbox, dict) else None
            if not isinstance(rect, fitz.Rect):
                continue
            page_index = int(textbox.get("page_index", self._current_page) or self._current_page)
            screen_rect = self._pdf_to_screen_for_page(page_index, rect)
            if not screen_rect:
                continue
            for name, control_rect in self._pdf_textbox_control_rects(textbox, screen_rect).items():
                if control_rect.contains(screen_pos):
                    return textbox, name
        return None, ""

    def _get_pdf_textbox_at_screen_position(self, screen_pos: QPointF):
        textbox, control_name = self._get_pdf_textbox_control_at_position(screen_pos)
        if textbox and control_name:
            return textbox
        for textbox in reversed(self._pdf_textbox_annotations):
            rect = textbox.get("rect") if isinstance(textbox, dict) else None
            if not isinstance(rect, fitz.Rect):
                continue
            page_index = int(textbox.get("page_index", self._current_page) or self._current_page)
            screen_rect = self._pdf_to_screen_for_page(page_index, rect)
            if not screen_rect:
                continue
            if self._is_pdf_textbox_hidden(textbox):
                continue
            draw_rect = self._pdf_textbox_draw_rect(textbox, screen_rect)
            if draw_rect and draw_rect.contains(screen_pos):
                return textbox
        return None

    def _get_pdf_textbox_at_location(self, loc):
        if not loc or len(loc) != 2:
            return None
        try:
            page_index = int(loc[0])
            pdf_pos = loc[1]
        except Exception:
            return None
        for textbox in reversed(self._pdf_textbox_annotations):
            rect = textbox.get("rect")
            if not isinstance(rect, fitz.Rect):
                continue
            if int(textbox.get("page_index", -1) or -1) != page_index:
                continue
            if self._is_pdf_textbox_hidden(textbox):
                continue
            if rect.contains(pdf_pos):
                return textbox
        return None

    def _get_pdf_textbox_drag_mode(self, textbox, screen_pos: QPointF) -> str:
        if not isinstance(textbox, dict):
            return ""
        if self._is_pdf_textbox_hidden(textbox):
            _control_textbox, control_name = self._get_pdf_textbox_control_at_position(screen_pos)
            if _control_textbox is textbox and control_name == "toggle_hidden":
                return "move"
            return ""
        if self._is_pdf_textbox_expanded(textbox):
            return ""
        rect = textbox.get("rect")
        if not isinstance(rect, fitz.Rect):
            return ""
        page_index = int(textbox.get("page_index", self._current_page) or self._current_page)
        screen_rect = self._pdf_to_screen_for_page(page_index, rect)
        if not screen_rect:
            return ""
        handle_half = 7.0
        handles = {
            "nw": QPointF(screen_rect.left(), screen_rect.top()),
            "ne": QPointF(screen_rect.right(), screen_rect.top()),
            "sw": QPointF(screen_rect.left(), screen_rect.bottom()),
            "se": QPointF(screen_rect.right(), screen_rect.bottom()),
        }
        for handle_name, center in handles.items():
            if abs(screen_pos.x() - center.x()) <= handle_half and abs(screen_pos.y() - center.y()) <= handle_half:
                return handle_name
        if screen_rect.contains(screen_pos):
            return "move"
        return ""

    def _cursor_for_pdf_textbox_drag_mode(self, drag_mode: str):
        mode = str(drag_mode or "")
        if mode in {"nw", "se"}:
            return Qt.CursorShape.SizeFDiagCursor
        if mode in {"ne", "sw"}:
            return Qt.CursorShape.SizeBDiagCursor
        if mode == "move":
            return Qt.CursorShape.SizeAllCursor
        return Qt.CursorShape.ArrowCursor

    def _start_pdf_textbox_drag(self, textbox, drag_mode: str, loc, *, hidden_button: bool = False):
        if not textbox or not loc or len(loc) != 2:
            return
        try:
            self._pdf_textbox_drag_mode = str(drag_mode or "move")
            self._pdf_textbox_drag_start_point = fitz.Point(float(loc[1].x), float(loc[1].y))
            self._pdf_textbox_drag_start_rect = fitz.Rect(textbox.get("rect"))
            self._pdf_textbox_drag_changed = False
            self._pdf_textbox_drag_hidden_button = bool(hidden_button)
        except Exception:
            self._clear_active_pdf_textbox()

    def _get_page_pdf_rect(self, page_index: int):
        if not self.fitz_doc:
            return None
        try:
            return fitz.Rect(self.fitz_doc[int(page_index)].rect)
        except Exception:
            return None

    def _clamp_pdf_textbox_rect(self, page_index: int, rect):
        if not isinstance(rect, fitz.Rect):
            return None
        page_rect = self._get_page_pdf_rect(page_index)
        if page_rect is None:
            return fitz.Rect(rect)

        min_width = 80.0
        min_height = 24.0
        width = max(min_width, float(rect.width))
        height = max(min_height, float(rect.height))
        left = min(max(0.0, float(rect.x0)), max(0.0, float(page_rect.width) - width))
        top = min(max(0.0, float(rect.y0)), max(0.0, float(page_rect.height) - height))
        return fitz.Rect(left, top, left + width, top + height)

    def _build_pdf_textbox_drag_rect(self, textbox, loc):
        if not textbox or not loc or len(loc) != 2:
            return None
        try:
            page_index = int(loc[0])
            current_pos = loc[1]
        except Exception:
            return None
        start_page = int(textbox.get("page_index", self._current_page) or self._current_page)
        if page_index != start_page:
            return None
        if not self._pdf_textbox_drag_start_point or not self._pdf_textbox_drag_start_rect:
            return None

        start_point = self._pdf_textbox_drag_start_point
        start_rect = fitz.Rect(self._pdf_textbox_drag_start_rect)
        dx = float(current_pos.x) - float(start_point.x)
        dy = float(current_pos.y) - float(start_point.y)
        mode = str(self._pdf_textbox_drag_mode or "")

        if mode == "move":
            rect = fitz.Rect(start_rect.x0 + dx, start_rect.y0 + dy, start_rect.x1 + dx, start_rect.y1 + dy)
            return self._clamp_pdf_textbox_rect(start_page, rect)

        min_width = 80.0
        min_height = 24.0
        x0, y0, x1, y1 = float(start_rect.x0), float(start_rect.y0), float(start_rect.x1), float(start_rect.y1)
        if mode == "nw":
            x0 = min(x1 - min_width, x0 + dx)
            y0 = min(y1 - min_height, y0 + dy)
        elif mode == "ne":
            x1 = max(x0 + min_width, x1 + dx)
            y0 = min(y1 - min_height, y0 + dy)
        elif mode == "sw":
            x0 = min(x1 - min_width, x0 + dx)
            y1 = max(y0 + min_height, y1 + dy)
        elif mode == "se":
            x1 = max(x0 + min_width, x1 + dx)
            y1 = max(y0 + min_height, y1 + dy)
        else:
            return None
        return self._clamp_pdf_textbox_rect(start_page, fitz.Rect(x0, y0, x1, y1))

    def _update_pdf_textbox_drag(self, loc):
        textbox = self._get_active_pdf_textbox()
        if textbox is None:
            return False
        new_rect = self._build_pdf_textbox_drag_rect(textbox, loc)
        if not isinstance(new_rect, fitz.Rect):
            return False
        textbox["rect"] = new_rect
        self._pdf_textbox_drag_changed = True
        return True

    def _finish_pdf_textbox_drag(self):
        textbox = self._get_active_pdf_textbox()
        handler = self._pdf_textbox_update_handler
        start_rect = fitz.Rect(self._pdf_textbox_drag_start_rect) if self._pdf_textbox_drag_start_rect else None
        mode = str(self._pdf_textbox_drag_mode or "")
        hidden_button_drag = bool(getattr(self, "_pdf_textbox_drag_hidden_button", False))
        self._pdf_textbox_drag_mode = ""
        self._pdf_textbox_drag_start_point = None
        self._pdf_textbox_drag_start_rect = None
        self._pdf_textbox_drag_hidden_button = False

        if textbox is None or not self._pdf_textbox_drag_changed or not callable(handler):
            self._pdf_textbox_drag_changed = False
            return

        self._pdf_textbox_drag_changed = False
        try:
            result = handler(textbox, new_rect=fitz.Rect(textbox.get("rect")), reload_pdf=not hidden_button_drag)
        except TypeError:
            result = handler(textbox, new_rect=fitz.Rect(textbox.get("rect")))
        ok = True
        message = ""
        payload = None
        if isinstance(result, tuple):
            if len(result) >= 1:
                ok = bool(result[0])
            if len(result) >= 2:
                message = str(result[1] or "")
            if len(result) >= 3:
                payload = result[2]
        elif isinstance(result, bool):
            ok = result

        if not ok:
            if start_rect is not None:
                textbox["rect"] = start_rect
            if message:
                QMessageBox.information(self, "文本框", message)
        elif isinstance(payload, dict):
            if int(payload.get("annot_xref", 0) or 0) > 0:
                self._active_pdf_textbox_xref = int(payload.get("annot_xref", 0) or 0)
            if int(payload.get("page_index", -1) or -1) >= 0:
                self._active_pdf_textbox_page = int(payload.get("page_index", -1) or -1)
        self.update()

    def _toggle_pdf_textbox_hidden(self, textbox, hidden: bool | None = None):
        if not isinstance(textbox, dict):
            return
        target_hidden = (not self._is_pdf_textbox_hidden(textbox)) if hidden is None else bool(hidden)
        previous_hidden = self._is_pdf_textbox_hidden(textbox)
        textbox["hidden"] = target_hidden
        if target_hidden:
            self._expanded_pdf_textbox_key = None
        handler = self._pdf_textbox_toggle_hidden_handler
        if callable(handler):
            try:
                result = handler(textbox, hidden=target_hidden, reload_pdf=False)
            except TypeError:
                result = handler(textbox, hidden=target_hidden)
            ok = True
            message = ""
            payload = None
            if isinstance(result, tuple):
                if len(result) >= 1:
                    ok = bool(result[0])
                if len(result) >= 2:
                    message = str(result[1] or "")
                if len(result) >= 3:
                    payload = result[2]
            elif isinstance(result, bool):
                ok = result
            if not ok:
                textbox["hidden"] = previous_hidden
                if message:
                    QMessageBox.information(self, "文本框", message)
            elif isinstance(payload, dict):
                textbox["hidden"] = bool(payload.get("hidden", target_hidden))
                if int(payload.get("annot_xref", 0) or 0) > 0:
                    self._active_pdf_textbox_xref = int(payload.get("annot_xref", 0) or 0)
                if int(payload.get("page_index", -1) or -1) >= 0:
                    self._active_pdf_textbox_page = int(payload.get("page_index", -1) or -1)
        self.update()

    def _show_pdf_textbox_menu(self, pos, textbox):
        menu = QMenu(self.pdf_view)
        self._apply_context_menu_style(menu)

        hidden = self._is_pdf_textbox_hidden(textbox)
        toggle_action = menu.addAction("显示文本框" if hidden else "隐藏文本框")
        toggle_action.triggered.connect(lambda: self._toggle_pdf_textbox_hidden(textbox, hidden=not hidden))
        menu.addSeparator()

        if textbox.get("text"):
            copy_action = menu.addAction("复制文本框文字")
            copy_action.triggered.connect(lambda: QApplication.clipboard().setText(str(textbox.get("text", "") or "")))

        edit_action = menu.addAction("编辑文本框")
        edit_action.triggered.connect(lambda: self._edit_pdf_textbox(textbox))

        delete_action = menu.addAction("删除文本框")
        delete_action.triggered.connect(lambda: self._delete_pdf_textbox(textbox))

        menu.exec(pos)

    def _edit_pdf_textbox(self, textbox):
        handler = self._pdf_textbox_edit_handler
        if callable(handler):
            result = handler(textbox)
            if isinstance(result, tuple) and result and (not bool(result[0])) and len(result) > 1:
                QMessageBox.information(self, "文本框", str(result[1] or "编辑文本框失败"))

    def _delete_pdf_textbox(self, textbox):
        handler = self._pdf_textbox_delete_handler
        if not callable(handler):
            return
        result = handler(textbox)
        ok = True
        message = ""
        if isinstance(result, tuple):
            if len(result) >= 1:
                ok = bool(result[0])
            if len(result) >= 2:
                message = str(result[1] or "")
        elif isinstance(result, bool):
            ok = result
        if ok:
            self._clear_active_pdf_textbox()
            self.update()
        elif message:
            QMessageBox.information(self, "文本框", message)

    def _show_annotation_menu(self, pos, annotation):
        """显示标注右键菜单"""
        menu = QMenu(self. pdf_view)
        self._apply_context_menu_style(menu)

        if str(annotation.get("type", "") or "").strip().lower() == "note":
            edit_note_action = menu.addAction("编辑文本注释")
            edit_note_action.triggered.connect(lambda: self._edit_text_note(annotation))
            delete_note_action = menu.addAction("删除文本注释")
            delete_note_action.triggered.connect(lambda: self._delete_annotation(annotation))
            menu.exec(pos)
            return

        # 复制标注文本
        if annotation. get('text'):
            copy_action = menu.addAction("📋 复制标注文本")
            copy_action. triggered.connect(lambda: QApplication.clipboard().setText(annotation['text']))
            menu.addSeparator()

        # 清除标记
        delete_action = menu. addAction("🗑️ 清除此标记")
        delete_action.triggered.connect(lambda: self._delete_annotation(annotation))

        menu.exec(pos)

    def _delete_annotation(self, annotation):
        """删除标注"""
        self.annotation_db. delete_annotation(annotation['id'])
        self._load_page_annotations()
        self.update()
        print(f"[标记已清除] {annotation. get('text', '')[:30]}...")

    def _edit_text_note(self, annotation):
        if not isinstance(annotation, dict):
            return
        current_note = str(annotation.get("note", "") or "")
        note, ok = QInputDialog.getMultiLineText(self, "编辑文本注释", "注释内容：", current_note)
        if not ok:
            return
        clean_note = str(note or "").strip()
        if not clean_note:
            QMessageBox.information(self, "文本注释", "注释内容不能为空。")
            return
        if self.annotation_db.update_annotation_note(annotation.get("id", 0), clean_note):
            self._load_page_annotations()
            self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Delete:
            textbox = self._get_active_pdf_textbox()
            if textbox is not None:
                self._delete_pdf_textbox(textbox)
                event.accept()
                return
            event.ignore()
            return
        if event.key() == Qt.Key.Key_Escape:
            if self._get_active_pdf_textbox() is not None:
                self._clear_active_pdf_textbox()
                self.update()
                event.accept()
                return
            self._clear_selection()
            event.accept()
        elif event.key() == Qt.Key.Key_C and (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            if self._selected_text:
                QApplication.clipboard().setText(self._selected_text)
                print(f"[复制] {self._selected_text[:50]}...")
                event.accept()
            else:
                event.ignore()
        else:
            event.ignore()

    def set_document(self, filepath, doc=None):
        # 关闭旧文档（仅当自有，防御已关闭的文档）
        if self.fitz_doc and self._owns_fitz_doc:
            try:
                self.fitz_doc.close()
            except ValueError:
                pass  # 文档已被外部关闭（如 viewer_window 释放共享文档）
        self.fitz_doc = None
        self._owns_fitz_doc = True

        self.pdf_filepath = filepath
        self._text_blocks_cache. clear()
        self._chars_cache. clear()
        self._page_sizes_cache = None
        self._multipage_layout_cache = None
        self._clear_selection()

        if filepath:
            if not os.path.isfile(str(filepath)):
                print(f"TextSelectionOverlay: document not found: {filepath}")
                self.fitz_doc = None
                self._current_page = -1
                return False
            try:
                if doc is not None:
                    # 复用外部传入的文档
                    self.fitz_doc = doc
                    self._owns_fitz_doc = False
                else:
                    self. fitz_doc = fitz.open(filepath)
                    self._owns_fitz_doc = True
                total_pages = len(self.fitz_doc)
                if total_pages <= 0:
                    if self._owns_fitz_doc:
                        self.fitz_doc.close()
                    self.fitz_doc = None
                    self._current_page = -1
                    self._owns_fitz_doc = True
                    return False
                nav_page = int(self.pdf_view.pageNavigator().currentPage())
                self._current_page = max(0, min(nav_page, total_pages - 1))
                self._load_page_annotations()
                if self._focus_line_enabled:
                    self._position_focus_line_to_first_char(reset_length=True)
                return True
            except Exception as e:
                print(f"TextSelectionOverlay: Failed to open document: {e}")
                self.fitz_doc = None
                self._current_page = -1
                self._owns_fitz_doc = True
                return False
        else:
            self._current_page = -1
            return False

    def close_document(self):
        if self. fitz_doc:
            if self._owns_fitz_doc:
                self.fitz_doc.close()
        self. fitz_doc = None
        self._owns_fitz_doc = True
        self.pdf_filepath = None
        self._text_blocks_cache.clear()
        self._chars_cache.clear()
        self._page_sizes_cache = None
        self._multipage_layout_cache = None
        self._cached_visible_pages = []
        self._page_annotations = []
        self._temporary_focus_mark = None
        self._pdf_textbox_annotations = []
        self._current_page = -1
        self._clear_selection()
        self._focus_line_anchor = None
        self._focus_line_line_index = 0
        self._focus_line_completed_lines = []
        self._focus_line_length = 0.0
        self._focus_line_auto_flip_guard_page = None
        self._focus_line_auto_flip_ready_marker = None
        self._focus_line_hold_active = False
        self._focus_line_extend_timer.stop()
        self._focus_line_shrink_timer.stop()

    def _get_page_sizes_pt(self):
        """Return cached page sizes in points (pt) as a list of (w, h)."""
        if self._page_sizes_cache is not None:
            return self._page_sizes_cache

        if not self.fitz_doc:
            self._page_sizes_cache = []
            return self._page_sizes_cache

        sizes = []
        try:
            for i in range(len(self.fitz_doc)):
                r = self.fitz_doc[i].rect
                sizes.append((float(r.width), float(r.height)))
        except Exception:
            sizes = []

        self._page_sizes_cache = sizes
        return sizes

    def _get_view_document_margins(self) -> tuple[int, int]:
        """读取 QPdfView 实际的 documentMargins()，返回 (top, left)。
        离散模式下 bottom_margin 可能被扩展（如 80px），overlay 仅需 top/left。"""
        try:
            m = self.pdf_view.documentMargins()
            return int(m.top()), int(m.left())
        except Exception:
            return self.DOCUMENT_MARGIN, self.DOCUMENT_MARGIN

    def _get_multipage_layout(self):
        """Return cached layout info for QPdfView.MultiPage mode."""
        try:
            from PySide6.QtPdfWidgets import QPdfView
            if self.pdf_view.pageMode() != QPdfView.PageMode.MultiPage:
                self._multipage_layout_cache = None
                return None
        except Exception:
            self._multipage_layout_cache = None
            return None

        if not self.fitz_doc:
            self._multipage_layout_cache = None
            return None

        zoom = self.pdf_view.zoomFactor()
        dpi_scale = self._get_dpi_scale()
        scale = zoom * dpi_scale

        try:
            spacing = int(self.pdf_view.pageSpacing())
        except Exception:
            spacing = 0

        margin_top, margin_left = self._get_view_document_margins()

        cache = self._multipage_layout_cache
        if (cache and cache.get("scale") == scale and cache.get("spacing") == spacing
                and cache.get("margin_top") == margin_top and cache.get("margin_left") == margin_left):
            return cache

        sizes = self._get_page_sizes_pt()
        if not sizes:
            self._multipage_layout_cache = None
            return None

        max_w_pt = max(w for w, _ in sizes)
        doc_w_px = max_w_pt * scale

        # 每页顶部（相对文档流起点，px，不含 margin）
        page_tops_px = [0.0]
        acc = 0.0
        for i in range(1, len(sizes)):
            acc += sizes[i - 1][1] * scale + spacing
            page_tops_px.append(acc)

        self._multipage_layout_cache = {
            "scale": scale,
            "spacing": spacing,
            "sizes": sizes,
            "doc_w_px": doc_w_px,
            "page_tops_px": page_tops_px,
            "margin_top": margin_top,
            "margin_left": margin_left,
        }
        return self._multipage_layout_cache

    def _is_multipage_mode(self) -> bool:
        try:
            from PySide6.QtPdfWidgets import QPdfView
            return self.pdf_view.pageMode() == QPdfView.PageMode.MultiPage
        except Exception:
            return False

    def _is_singlepage_mode(self) -> bool:
        try:
            from PySide6.QtPdfWidgets import QPdfView
            return self.pdf_view.pageMode() == QPdfView.PageMode.SinglePage
        except Exception:
            return False

    def _get_visible_page_range(self, buffer_pages: int = 1) -> list[int]:
        """返回当前视口可见的页码范围（含上下缓冲页），仅连续模式有效。"""
        if not self._is_multipage_mode():
            return [self._current_page] if self._current_page >= 0 else []

        layout = self._get_multipage_layout()
        if not layout:
            return [self._current_page] if self._current_page >= 0 else []

        sizes = layout["sizes"]
        if not sizes:
            return []

        v_scroll = self.pdf_view.verticalScrollBar().value()
        view_height = self.pdf_view.viewport().height()
        tops = layout["page_tops_px"]
        scale = layout["scale"]

        visible: list[int] = []
        for i, top_px in enumerate(tops):
            page_h = sizes[i][1] * scale
            # 页底在视口顶之上 且 页顶在视口底之下（含缓冲）
            buffer_px = page_h * buffer_pages
            if top_px + page_h >= v_scroll - buffer_px and top_px <= v_scroll + view_height + buffer_px:
                visible.append(i)

        return visible if visible else [self._current_page]

    def _reload_visible_annotations(self):
        """防抖回调：连续模式下重新加载可见页的标注。"""
        if not self._is_multipage_mode():
            return
        visible_pages = self._get_visible_page_range()
        if visible_pages == self._cached_visible_pages:
            return
        self._cached_visible_pages = visible_pages
        self._load_annotations_for_pages(visible_pages)
        self.update()

    def _get_discrete_page_extend_px(self) -> int:
        if not self._is_singlepage_mode():
            return 0

        # 优先读取 QPdfView 实际 documentMargins，避免与设置缓存偏差。
        try:
            margins = self.pdf_view.documentMargins()
            bottom_margin = int(margins.bottom())
            return max(0, bottom_margin - int(self.DOCUMENT_MARGIN))
        except Exception:
            pass

        # 回退：从窗口侧缓存读取（兼容测试桩/极端平台差异）。
        try:
            host = self.window()
            return max(0, int(getattr(host, "_discrete_page_extend_margin", 0)))
        except Exception:
            return 0

    def _get_focus_line_bottom_threshold_margin(self) -> int:
        base_margin = 100
        extend_px = self._get_discrete_page_extend_px()
        if extend_px <= 0:
            return base_margin
        # 离散模式下：滚动触发阈值改为页底补偿下边距的加权值（权重=2）。
        return max(base_margin, int(extend_px * 2))

    def _schedule_selection_update(self):
        # 仅在连续滚动（MultiPage）启用节流，避免影响离散模式拖拽手感
        if not self._is_multipage_mode():
            if self._selection_update_timer.isActive():
                self._selection_update_timer.stop()
            self._apply_pending_selection_update()
            return

        try:
            self._selection_update_timer.start(16)
        except Exception:
            self._apply_pending_selection_update()

    def _apply_pending_selection_update(self):
        # 连续模式下做一次轻量去抖：选区没变化就不重算
        try:
            if self._is_multipage_mode() and self._selection_start and self._selection_end:
                sp = self._selection_start_page
                ep = self._selection_end_page
                key = (
                    int(sp) if sp is not None else -1,
                    int(ep) if ep is not None else -1,
                    int(self._selection_start.x * 2),
                    int(self._selection_start.y * 2),
                    int(self._selection_end.x * 2),
                    int(self._selection_end.y * 2),
                )
                if key == self._last_applied_selection_key:
                    return
                self._last_applied_selection_key = key
        except Exception:
            pass

        self._update_selection_by_chars()

    def _pdf_to_screen_for_page(self, page_index: int, pdf_rect):
        info = self._get_page_info_for_page(page_index)
        if not info:
            return None
        s = info['scale']
        return QRectF(
            info['page_x'] + pdf_rect.x0 * s,
            info['page_y'] + pdf_rect.y0 * s,
            (pdf_rect.x1 - pdf_rect.x0) * s,
            (pdf_rect.y1 - pdf_rect.y0) * s
        )

    def _pdf_rects_to_screen(self, page_info: dict, pdf_rects: list) -> list[QRectF]:
        """批量坐标变换：复用已计算的 page_info，避免每 rect 重复查表。"""
        if not page_info:
            return []
        s = page_info['scale']
        px = page_info['page_x']
        py = page_info['page_y']
        result = []
        for pdf_rect in pdf_rects:
            try:
                result.append(QRectF(
                    px + pdf_rect.x0 * s,
                    py + pdf_rect.y0 * s,
                    (pdf_rect.x1 - pdf_rect.x0) * s,
                    (pdf_rect.y1 - pdf_rect.y0) * s
                ))
            except Exception:
                continue
        return result

    def _screen_to_pdf_with_page(self, pos):
        """Map viewport position to (page_index, pdf_point)."""
        layout = self._get_multipage_layout()
        if layout:
            scale = layout["scale"]
            sizes = layout["sizes"]
            total_pages = len(sizes)
            if total_pages <= 0:
                return None

            viewport = self.pdf_view.viewport()
            vw, vh = viewport.width(), viewport.height()

            h_scroll = self.pdf_view.horizontalScrollBar().value()
            v_scroll = self.pdf_view.verticalScrollBar().value()

            doc_w_px = layout["doc_w_px"]
            margin_top = layout.get("margin_top", self.DOCUMENT_MARGIN)
            margin_left = layout.get("margin_left", self.DOCUMENT_MARGIN)

            content_w = doc_w_px + margin_left * 2
            doc_offset_x = (vw - content_w) / 2 if content_w < vw else 0
            # MultiPage 模式：QPdfView 不做垂直居中
            doc_offset_y = 0

            doc_x = pos.x() - doc_offset_x - margin_left + h_scroll
            doc_y = pos.y() - doc_offset_y - margin_top + v_scroll
            if doc_y < 0:
                return None

            tops = layout["page_tops_px"]
            i = bisect.bisect_right(tops, float(doc_y)) - 1
            i = max(0, min(i, total_pages - 1))

            page_top = tops[i]
            page_h_px = sizes[i][1] * scale
            # 落在页间距区域时，吸附到下一页
            if doc_y > page_top + page_h_px:
                if i + 1 < total_pages:
                    i += 1
                    page_top = tops[i]
                else:
                    return None

            page_w_px = sizes[i][0] * scale
            page_x = (
                doc_offset_x
                + margin_left
                - h_scroll
                + (doc_w_px - page_w_px) / 2
            )
            page_y = (
                doc_offset_y
                + margin_top
                - v_scroll
                + page_top
            )

            return i, fitz.Point(
                (pos.x() - page_x) / scale,
                (pos.y() - page_y) / scale,
            )

        pdf_pos = self._screen_to_pdf(pos)
        if not pdf_pos:
            return None
        return (self._current_page if self._current_page >= 0 else self.pdf_view.pageNavigator().currentPage()), pdf_pos

    def _get_page_info_for_page(self, page_index: int):
        """Page info for a specific page (used for multi-page selection drawing)."""
        if not self.fitz_doc:
            return None

        try:
            page = self.fitz_doc[int(page_index)]
            pdf_rect = page.rect

            zoom = self.pdf_view.zoomFactor()
            dpi_scale = self._get_dpi_scale()
            scale = zoom * dpi_scale

            viewport = self.pdf_view.viewport()
            vw, vh = viewport.width(), viewport.height()

            h_scroll = self.pdf_view.horizontalScrollBar().value()
            v_scroll = self.pdf_view.verticalScrollBar().value()

            rendered_width = pdf_rect.width * scale
            rendered_height = pdf_rect.height * scale

            layout = self._get_multipage_layout()
            if layout:
                sizes = layout["sizes"]
                doc_w_px = layout["doc_w_px"]
                margin_top = layout.get("margin_top", self.DOCUMENT_MARGIN)
                margin_left = layout.get("margin_left", self.DOCUMENT_MARGIN)

                content_w = doc_w_px + margin_left * 2
                doc_offset_x = (vw - content_w) / 2 if content_w < vw else 0
                # MultiPage 模式：QPdfView 不做垂直居中，页面从顶部 margin 开始堆叠
                doc_offset_y = 0

                page_w_px = sizes[int(page_index)][0] * scale
                page_top = layout["page_tops_px"][int(page_index)]

                page_x = (
                    doc_offset_x
                    + margin_left
                    - h_scroll
                    + (doc_w_px - page_w_px) / 2
                )
                page_y = (
                    doc_offset_y
                    + margin_top
                    - v_scroll
                    + page_top
                )

                return {"page_x": page_x, "page_y": page_y, "scale": scale}

            # SinglePage
            content_w = rendered_width + self.DOCUMENT_MARGIN * 2
            content_h = rendered_height + self.DOCUMENT_MARGIN * 2
            page_x = (vw - rendered_width) / 2 if content_w < vw else self.DOCUMENT_MARGIN - h_scroll
            page_y = (vh - rendered_height) / 2 if content_h < vh else self.DOCUMENT_MARGIN - v_scroll
            return {"page_x": page_x, "page_y": page_y, "scale": scale}
        except Exception:
            return None

    def _on_page_changed(self, page_index):
        self._current_page = page_index
        self._focus_line_auto_flip_guard_page = None
        self._focus_line_auto_flip_ready_marker = None
        mark = self._temporary_focus_mark if isinstance(self._temporary_focus_mark, dict) else None
        if mark is not None:
            try:
                mark_page = int(mark.get("page_index", -1))
            except Exception:
                mark_page = -1
            if mark_page != int(page_index):
                self._temporary_focus_mark = None
        self._clear_selection()
        self._load_page_annotations()
        if self._focus_line_enabled:
            self._position_focus_line_to_first_char(reset_length=True)
        self.update()

    def _on_zoom_changed(self, factor=None):
        self._clear_selection()
        self._multipage_layout_cache = None
        self._cached_visible_pages = []
        self. update()

    def _load_page_annotations(self):
        """加载标注：连续模式下加载所有可见页，单页模式下仅加载当前页。"""
        if not self.pdf_filepath or self._current_page < 0:
            self._page_annotations = []
            self._pdf_textbox_annotations = []
            self._clear_active_pdf_textbox()
            self._expanded_pdf_textbox_key = None
            self._cached_visible_pages = []
            return

        if self._is_multipage_mode():
            pages = self._get_visible_page_range()
            self._cached_visible_pages = pages
        else:
            pages = [self._current_page]
            self._cached_visible_pages = pages
        self._load_annotations_for_pages(pages)

    def _load_annotations_for_pages(self, pages: list[int]):
        """为指定页列表加载标注和文本框注释。"""
        if not self.pdf_filepath or not pages:
            self._page_annotations = []
            self._pdf_textbox_annotations = []
            self._clear_active_pdf_textbox()
            self._expanded_pdf_textbox_key = None
            return

        all_annotations: list = []
        all_textboxes: list = []
        for page_idx in pages:
            try:
                for ann in self.annotation_db.get_annotations(self.pdf_filepath, page_idx):
                    ann['page_num'] = page_idx
                    all_annotations.append(ann)
            except Exception:
                pass
            try:
                all_textboxes.extend(self._load_pdf_textbox_annotations(page_idx))
            except Exception:
                pass

        self._page_annotations = all_annotations
        self._pdf_textbox_annotations = all_textboxes
        if self._get_active_pdf_textbox() is None:
            self._clear_active_pdf_textbox()
        expanded_key = getattr(self, "_expanded_pdf_textbox_key", None)
        if expanded_key is not None and all(self._pdf_textbox_key(item) != expanded_key for item in self._pdf_textbox_annotations):
            self._expanded_pdf_textbox_key = None

    def _load_pdf_textbox_annotations(self, page_index: int):
        if not self.fitz_doc:
            return []
        try:
            page = self.fitz_doc[int(page_index)]
        except Exception:
            return []

        items = []
        annot = cast(Any, page.first_annot)
        while annot is not None:
            annot_type = annot.type[1] if isinstance(annot.type, tuple) and len(annot.type) > 1 else ""
            if str(annot_type).lower() == "freetext":
                try:
                    content = str((annot.info or {}).get("content", "") or "").strip()
                except Exception:
                    content = ""
                if content:
                    try:
                        rect = fitz.Rect(annot.rect)
                    except Exception:
                        rect = None
                    if rect is not None:
                        colors = getattr(annot, "colors", {}) or {}
                        border_color = colors.get("stroke") or (1.0, 0.42, 0.0)
                        fill_color = colors.get("fill") or (1.0, 0.98, 0.88)
                        opacity_value = getattr(annot, "opacity", None)
                        if callable(opacity_value):
                            try:
                                opacity_value = opacity_value()
                            except Exception:
                                opacity_value = None
                        try:
                            opacity_value = float(str(opacity_value))
                            if opacity_value < 0:
                                opacity_value = 1.0
                        except Exception:
                            opacity_value = 1.0
                        try:
                            annot_flags = int(getattr(annot, "flags", 0) or 0)
                        except Exception:
                            annot_flags = 0
                        hidden_flag = int(getattr(fitz, "PDF_ANNOT_IS_HIDDEN", 2) or 2)
                        no_view_flag = int(getattr(fitz, "PDF_ANNOT_IS_NO_VIEW", 32) or 32)
                        items.append(
                            {
                                "page_index": int(page_index),
                                "annot_xref": int(annot.xref),
                                "rect": rect,
                                "text": content,
                                "border_color": border_color,
                                "fill_color": fill_color,
                                "text_color": (0.0, 0.0, 0.0),
                                "font_size": 12.0,
                                "opacity": opacity_value,
                                "hidden": bool(annot_flags & hidden_flag or annot_flags & no_view_flag),
                            }
                        )
            try:
                annot = cast(Any, annot.next)
            except Exception:
                annot = None
        return items

    def _pdf_color_to_qcolor(self, raw, fallback: QColor, alpha: int | None = None) -> QColor:
        if not isinstance(fallback, QColor):
            fallback = QColor(0, 0, 0)
        color = QColor(fallback)
        if isinstance(raw, (list, tuple)) and len(raw) >= 3:
            try:
                r = max(0.0, min(1.0, float(raw[0])))
                g = max(0.0, min(1.0, float(raw[1])))
                b = max(0.0, min(1.0, float(raw[2])))
                color = QColor(int(r * 255), int(g * 255), int(b * 255))
            except Exception:
                color = QColor(fallback)
        if alpha is not None:
            color.setAlpha(int(max(0, min(255, alpha))))
        return color

    def set_search_highlights(self, highlights: dict, color: QColor | None = None):
        """设置搜索高亮（不落库）。highlights: {page_index: [fitz.Rect, ...]}"""
        self._search_highlights = highlights or {}
        if color:
            self._search_highlight_color = color
        self.update()

    def clear_search_highlights(self):
        self._search_highlights = {}
        self.update()

    def clear_temporary_focus_mark(self):
        self._temporary_focus_mark = None
        self.update()

    def set_temporary_focus_mark(self, page_index: int, rects, text: str = "", color=None):
        clean_rects = []
        for item in rects or []:
            try:
                rect = fitz.Rect(item)
            except Exception:
                continue
            if rect.is_empty or rect.is_infinite:
                continue
            clean_rects.append(rect)
        if not clean_rects:
            self.clear_temporary_focus_mark()
            return False

        q_color = QColor(0, 188, 212, 230)
        if isinstance(color, QColor):
            q_color = QColor(color)
        elif isinstance(color, (list, tuple)) and len(color) >= 3:
            try:
                values = [float(color[0]), float(color[1]), float(color[2])]
                if all(0.0 <= value <= 1.0 for value in values):
                    q_color = QColor(int(values[0] * 255), int(values[1] * 255), int(values[2] * 255), 230)
                elif all(0.0 <= value <= 255.0 for value in values):
                    q_color = QColor(int(values[0]), int(values[1]), int(values[2]), 230)
            except Exception:
                q_color = QColor(0, 188, 212, 230)

        self._temporary_focus_mark = {
            "page_index": int(page_index),
            "rects": clean_rects,
            "text": str(text or ""),
            "color": q_color,
        }
        self.update()
        return True

    def focus_temporary_focus_mark_line(self) -> bool:
        mark = self._temporary_focus_mark if isinstance(self._temporary_focus_mark, dict) else None
        if not mark:
            return False
        try:
            page_index = int(mark.get("page_index", -1))
        except Exception:
            return False
        rects = [rect for rect in mark.get("rects", []) if isinstance(rect, fitz.Rect)]
        if page_index < 0 or not rects:
            return False

        first_rect = sorted(rects, key=lambda rect: (float(rect.y0), float(rect.x0)))[0]
        screen_rect = self._pdf_to_screen_for_page(page_index, first_rect)
        if not screen_rect:
            return False

        try:
            vbar = self.pdf_view.verticalScrollBar()
            target_y = float(self.height()) * 0.35
            delta = int(float(screen_rect.center().y()) - target_y)
            new_value = int(vbar.value()) + delta
            new_value = max(int(vbar.minimum()), min(int(vbar.maximum()), new_value))
            vbar.setValue(new_value)
        except Exception:
            return False

        self.update()
        return True

    def _get_dpi_scale(self):
        screen = QApplication.primaryScreen()
        if screen:
            return screen.logicalDotsPerInch() / 72.0
        return 1.333

    def _get_page_info(self):
        if not self.fitz_doc:
            return None

        page_index = self._current_page
        if page_index < 0:
            page_index = self.pdf_view. pageNavigator().currentPage()
            if page_index < 0:
                return None
            self._current_page = page_index

        try:
            page = self.fitz_doc[page_index]
            pdf_rect = page. rect

            zoom = self. pdf_view.zoomFactor()
            dpi_scale = self._get_dpi_scale()
            scale = zoom * dpi_scale

            viewport = self.pdf_view.viewport()
            vw, vh = viewport.width(), viewport.height()

            h_scroll = self.pdf_view. horizontalScrollBar(). value()
            v_scroll = self. pdf_view.verticalScrollBar().value()

            rendered_width = pdf_rect. width * scale
            rendered_height = pdf_rect.height * scale

            # MultiPage 模式：需要把“当前页在整个文档流里的累计高度”算进去
            try:
                from PySide6.QtPdfWidgets import QPdfView
                is_multi = (self.pdf_view.pageMode() == QPdfView.PageMode.MultiPage)
            except Exception:
                is_multi = False

            if is_multi:
                layout = self._get_multipage_layout()
                if not layout:
                    return None

                sizes = layout["sizes"]
                doc_w_px = layout["doc_w_px"]
                margin_top = layout.get("margin_top", self.DOCUMENT_MARGIN)
                margin_left = layout.get("margin_left", self.DOCUMENT_MARGIN)

                content_w = doc_w_px + margin_left * 2
                doc_offset_x = (vw - content_w) / 2 if content_w < vw else 0
                # MultiPage 模式：QPdfView 不做垂直居中，页面从顶部 margin 开始堆叠
                doc_offset_y = 0

                # 当前页在文档宽度中居中
                cur_w_px = rendered_width
                page_x = (
                    doc_offset_x
                    + margin_left
                    - h_scroll
                    + (doc_w_px - cur_w_px) / 2
                )

                # 计算当前页顶部在文档坐标中的累计偏移
                prefix_h_px = layout["page_tops_px"][page_index]

                page_y = (
                    doc_offset_y
                    + margin_top
                    - v_scroll
                    + prefix_h_px
                )

                return {'page_x': page_x, 'page_y': page_y, 'scale': scale}

            # SinglePage/默认：单页居中 + 滚动条
            content_w = rendered_width + self.DOCUMENT_MARGIN * 2
            content_h = rendered_height + self.DOCUMENT_MARGIN * 2

            page_x = (vw - rendered_width) / 2 if content_w < vw else self.DOCUMENT_MARGIN - h_scroll
            page_y = (vh - rendered_height) / 2 if content_h < vh else self.DOCUMENT_MARGIN - v_scroll

            return {'page_x': page_x, 'page_y': page_y, 'scale': scale}

        except:
            return None

    def _pdf_to_screen(self, pdf_rect):
        info = self._get_page_info()
        if not info:
            return None
        s = info['scale']
        return QRectF(
            info['page_x'] + pdf_rect.x0 * s,
            info['page_y'] + pdf_rect.y0 * s,
            (pdf_rect.x1 - pdf_rect.x0) * s,
            (pdf_rect. y1 - pdf_rect.y0) * s
        )

    def _screen_to_pdf(self, pos):
        info = self._get_page_info()
        if not info:
            return None
        s = info['scale']
        return fitz.Point(
            (pos.x() - info['page_x']) / s,
            (pos.y() - info['page_y']) / s
        )

    def _get_text_blocks(self, page_index=None):
        if not self.fitz_doc:
            return []

        page_i = self._current_page if page_index is None else int(page_index)
        total_pages = len(self.fitz_doc)
        if total_pages <= 0 or page_i < 0 or page_i >= total_pages:
            return []

        if page_i in self._text_blocks_cache:
            return self._text_blocks_cache[page_i]

        try:
            page = self.fitz_doc[page_i]
            page_dict = cast(dict[str, Any], page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE))
            blocks = cast(list[dict[str, Any]], page_dict.get("blocks", []))

            text_blocks = []
            for block in blocks:
                if block["type"] == 0:
                    for line in block. get("lines", []):
                        for span in line.get("spans", []):
                            if span["text"].strip():
                                text_blocks. append({
                                    "rect": fitz.Rect(span["bbox"]),
                                    "text": span["text"]
                                })

            self._text_blocks_cache[page_i] = text_blocks
            return text_blocks
        except:
            return []

    def _get_chars(self, page_index=None):
        """获取字符级别信息"""
        if not self.fitz_doc:
            return []

        page_i = self._current_page if page_index is None else int(page_index)
        total_pages = len(self.fitz_doc)
        if total_pages <= 0 or page_i < 0 or page_i >= total_pages:
            return []

        if page_i in self._chars_cache:
            return self._chars_cache[page_i]

        try:
            page = self.fitz_doc[page_i]
            page_dict = cast(dict[str, Any], page.get_text("rawdict", flags=fitz.TEXT_PRESERVE_WHITESPACE))
            blocks = cast(list[dict[str, Any]], page_dict.get("blocks", []))

            chars = []
            for block in blocks:
                if block["type"] != 0:
                    continue
                for line in block.get("lines", []):
                    line_chars = []
                    for span in line.get("spans", []):
                        for char in span.get("chars", []):
                            c = char["c"]
                            # 修改处：使用 isspace() 过滤所有类型的空白字符，并确保字符本身非空
                            # 这样可以过滤掉 NBSP(\xa0) 等特殊空白
                            if c and c.strip() and not c.isspace():
                                line_chars.append({
                                    "char": c,
                                    "rect": fitz.Rect(char["bbox"]),
                                })
                    if line_chars:
                        chars.append({
                            "line_rect": fitz. Rect(line["bbox"]),
                            "chars": line_chars
                        })

            self._chars_cache[page_i] = chars
            return chars
        except Exception as e:
            print(f"获取字符信息失败: {e}")
            return []

    def _expanded_rect_contains(self, rect, point, x_margin: float = 0.0, y_margin: float = 0.0) -> bool:
        try:
            expanded = fitz.Rect(rect)
            expanded.x0 -= float(x_margin)
            expanded.x1 += float(x_margin)
            expanded.y0 -= float(y_margin)
            expanded.y1 += float(y_margin)
            return expanded.contains(point)
        except Exception:
            return False

    def _line_rect_from_char_data(self, line_data):
        try:
            line_rect = fitz.Rect(line_data.get("line_rect"))
        except Exception:
            line_rect = None

        chars = line_data.get("chars") if isinstance(line_data, dict) else None
        if not chars:
            return line_rect

        x0 = line_rect.x0 if isinstance(line_rect, fitz.Rect) else None
        y0 = line_rect.y0 if isinstance(line_rect, fitz.Rect) else None
        x1 = line_rect.x1 if isinstance(line_rect, fitz.Rect) else None
        y1 = line_rect.y1 if isinstance(line_rect, fitz.Rect) else None

        for char_data in chars:
            try:
                rect = fitz.Rect(char_data.get("rect"))
            except Exception:
                continue
            x0 = rect.x0 if x0 is None else min(float(x0), float(rect.x0))
            y0 = rect.y0 if y0 is None else min(float(y0), float(rect.y0))
            x1 = rect.x1 if x1 is None else max(float(x1), float(rect.x1))
            y1 = rect.y1 if y1 is None else max(float(y1), float(rect.y1))

        if x0 is None or y0 is None or x1 is None or y1 is None:
            return line_rect
        return fitz.Rect(float(x0), float(y0), float(x1), float(y1))

    def _is_near_char_text(self, page_index: int, pdf_pos) -> bool:
        raw_chars_data = self._get_chars(page_index)
        if not raw_chars_data:
            return False
        chars_data = self._filter_shadow_lines(raw_chars_data) or raw_chars_data
        for line_data in chars_data:
            line_rect = self._line_rect_from_char_data(line_data)
            if not isinstance(line_rect, fitz.Rect):
                continue
            line_height = max(1.0, float(line_rect.height))
            x_margin = max(self.TEXT_HIT_X_TOLERANCE_PT, line_height * 0.55)
            y_margin = max(self.TEXT_HIT_Y_TOLERANCE_PT, line_height * 0.8)
            if self._expanded_rect_contains(line_rect, pdf_pos, x_margin, y_margin):
                return True
        return False

    def _is_near_word_text(self, page_index: int, pdf_pos) -> bool:
        if not self.fitz_doc:
            return False
        try:
            page = self.fitz_doc[int(page_index)]
            words = page.get_text("words") or []
        except Exception:
            return False

        line_rects = {}
        for word in words:
            if not isinstance(word, (list, tuple)) or len(word) < 5:
                continue
            try:
                word_rect = fitz.Rect(word[:4])
            except Exception:
                continue
            if word_rect.is_empty:
                continue
            try:
                key = (int(word[5]), int(word[6])) if len(word) > 6 else round((word_rect.y0 + word_rect.y1) / 2.0)
            except Exception:
                key = round((word_rect.y0 + word_rect.y1) / 2.0)
            if key not in line_rects:
                line_rects[key] = fitz.Rect(word_rect)
                continue
            line_rect = line_rects[key]
            line_rect.x0 = min(line_rect.x0, word_rect.x0)
            line_rect.y0 = min(line_rect.y0, word_rect.y0)
            line_rect.x1 = max(line_rect.x1, word_rect.x1)
            line_rect.y1 = max(line_rect.y1, word_rect.y1)

        for line_rect in line_rects.values():
            line_height = max(1.0, float(line_rect.height))
            x_margin = max(self.TEXT_HIT_X_TOLERANCE_PT, line_height * 0.55)
            y_margin = max(self.TEXT_HIT_Y_TOLERANCE_PT, line_height * 0.8)
            if self._expanded_rect_contains(line_rect, pdf_pos, x_margin, y_margin):
                return True
        return False

    def _is_over_text(self, screen_pos):
        loc = self._screen_to_pdf_with_page(screen_pos)
        if not loc:
            return False
        page_index, pdf_pos = loc
        for block in self._get_text_blocks(page_index):
            if self._expanded_rect_contains(
                block.get("rect"),
                pdf_pos,
                self.TEXT_HIT_X_TOLERANCE_PT,
                self.TEXT_HIT_Y_TOLERANCE_PT,
            ):
                return True
        if self._is_near_char_text(page_index, pdf_pos):
            return True
        if self._is_near_word_text(page_index, pdf_pos):
            return True
        return False

    def _update_selection_by_chars(self):
        if not self._selection_start or not self._selection_end:
            return

        start_page = self._selection_start_page
        end_page = self._selection_end_page
        if start_page is None:
            start_page = self._current_page
        if end_page is None:
            end_page = self._current_page

        try:
            start_page = int(start_page)
            end_page = int(end_page)
        except Exception:
            start_page = self._current_page
            end_page = self._current_page

        # 单页：沿用原逻辑（保持 _selected_rects 为 list[fitz.Rect]，兼容标注保存）
        if start_page == end_page:
            raw_chars_data = self._get_chars(start_page)
            if not raw_chars_data:
                self._update_selection_by_words()
                return

            chars_data = self._filter_shadow_lines(raw_chars_data) or raw_chars_data

            start = self._selection_start
            end = self._selection_end
            if start.y > end.y or (abs(start.y - end.y) < 5 and start.x > end.x):
                start, end = end, start

            selected_chars = []
            selected_char_rects = []

            for line_data in chars_data:
                line_rect = line_data["line_rect"]
                line_chars = line_data["chars"]

                if not line_chars:
                    continue

                line_y_center = (line_rect.y0 + line_rect.y1) / 2
                line_height = line_rect.y1 - line_rect.y0

                y_tolerance = max(self.TEXT_HIT_Y_TOLERANCE_PT, line_height * 0.8)

                if line_y_center < start.y - y_tolerance:
                    continue
                if line_y_center > end.y + y_tolerance:
                    continue

                is_single_line = abs(start.y - end.y) < line_height + y_tolerance
                line_selected_indices = []

                for idx, char_data in enumerate(line_chars):
                    char_rect = char_data["rect"]
                    char_x_center = (char_rect.x0 + char_rect.x1) / 2
                    char_y_center = (char_rect.y0 + char_rect.y1) / 2

                    if abs(char_y_center - line_y_center) > line_height * 0.6:
                        continue

                    should_select = False

                    if is_single_line:
                        min_x = min(start.x, end.x)
                        max_x = max(start.x, end.x)
                        if char_x_center >= min_x and char_x_center <= max_x:
                            should_select = True
                    else:
                        if line_y_center < start.y + line_height / 2:
                            if char_x_center >= start.x:
                                should_select = True
                        elif line_y_center > end.y - line_height / 2:
                            if char_x_center <= end.x:
                                should_select = True
                        else:
                            should_select = True

                    if should_select:
                        line_selected_indices.append(idx)

                if line_selected_indices:
                    expanded_indices = self._expand_selection_indices_with_punctuation(
                        line_chars, line_selected_indices
                    )
                    line_selected_chars = [line_chars[i]["char"] for i in expanded_indices]
                    line_selected_rects = [line_chars[i]["rect"] for i in expanded_indices]
                    selected_chars.append("".join(line_selected_chars))
                    if line_selected_rects:
                        merged = self._merge_rects_in_line(line_selected_rects)
                        selected_char_rects.extend(merged)

            selected_text = "\n".join(selected_chars)
            if not selected_text.strip():
                self._update_selection_by_words()
                return

            self._selected_text = selected_text
            self._selected_rects = selected_char_rects
            self.update()
            return

        # 跨页：按页分别选取并合并（_selected_rects 使用 (page_index, fitz.Rect)）
        if start_page > end_page:
            start_page, end_page = end_page, start_page
            self._selection_start, self._selection_end = self._selection_end, self._selection_start
            self._selection_start_page, self._selection_end_page = self._selection_end_page, self._selection_start_page

        if not self.fitz_doc:
            return

        total_pages = len(self.fitz_doc)
        start_page = max(0, min(start_page, total_pages - 1))
        end_page = max(0, min(end_page, total_pages - 1))

        start_pt = self._selection_start
        end_pt = self._selection_end

        selected_lines_all = []
        selected_rects_all = []

        # 用于“中间页全选”的哨兵值
        sentinel_start = fitz.Point(-1e9, -1e9)
        sentinel_end = fitz.Point(1e9, 1e9)

        for page_i in range(start_page, end_page + 1):
            raw_chars_data = self._get_chars(page_i)
            if not raw_chars_data:
                # 若跨页中某页无法获取 chars，则直接回退到词级（单页回退无法跨页，避免错误）
                self._update_selection_by_words()
                return

            chars_data = self._filter_shadow_lines(raw_chars_data) or raw_chars_data
            if not chars_data:
                continue

            if page_i == start_page:
                page_start = start_pt
            else:
                page_start = sentinel_start

            if page_i == end_page:
                page_end = end_pt
            else:
                page_end = sentinel_end

            # 同页内确保 start 在 end 前面
            if page_start.y > page_end.y or (abs(page_start.y - page_end.y) < 5 and page_start.x > page_end.x):
                page_start, page_end = page_end, page_start

            selected_lines = []
            selected_page_rects = []

            for line_data in chars_data:
                line_rect = line_data["line_rect"]
                line_chars = line_data["chars"]
                if not line_chars:
                    continue

                line_y_center = (line_rect.y0 + line_rect.y1) / 2
                line_height = line_rect.y1 - line_rect.y0

                y_tolerance = max(self.TEXT_HIT_Y_TOLERANCE_PT, line_height * 0.8)

                if line_y_center < page_start.y - y_tolerance:
                    continue
                if line_y_center > page_end.y + y_tolerance:
                    continue

                is_single_line = abs(page_start.y - page_end.y) < line_height + y_tolerance
                line_selected_indices = []

                for idx, char_data in enumerate(line_chars):
                    char_rect = char_data["rect"]
                    char_x_center = (char_rect.x0 + char_rect.x1) / 2
                    char_y_center = (char_rect.y0 + char_rect.y1) / 2

                    if abs(char_y_center - line_y_center) > line_height * 0.6:
                        continue

                    should_select = False

                    if is_single_line:
                        min_x = min(page_start.x, page_end.x)
                        max_x = max(page_start.x, page_end.x)
                        if char_x_center >= min_x and char_x_center <= max_x:
                            should_select = True
                    else:
                        if line_y_center < page_start.y + line_height / 2:
                            if char_x_center >= page_start.x:
                                should_select = True
                        elif line_y_center > page_end.y - line_height / 2:
                            if char_x_center <= page_end.x:
                                should_select = True
                        else:
                            should_select = True

                    if should_select:
                        line_selected_indices.append(idx)

                if line_selected_indices:
                    expanded_indices = self._expand_selection_indices_with_punctuation(
                        line_chars, line_selected_indices
                    )
                    line_selected_chars = [line_chars[i]["char"] for i in expanded_indices]
                    line_selected_rects = [line_chars[i]["rect"] for i in expanded_indices]
                    selected_lines.append("".join(line_selected_chars))
                    if line_selected_rects:
                        merged = self._merge_rects_in_line(line_selected_rects)
                        selected_page_rects.extend(merged)

            if selected_lines:
                selected_lines_all.extend(selected_lines)
            for r in selected_page_rects:
                selected_rects_all.append((page_i, r))

        selected_text = "\n".join(selected_lines_all)
        if not selected_text.strip():
            self._update_selection_by_words()
            return

        self._selected_text = selected_text
        self._selected_rects = selected_rects_all
        self.update()
        return

    def _merge_rects_in_line(self, rects):
        """合并同一行的矩形，消除间隙，并收紧垂直范围以贴合实际字形高度。"""
        if not rects:
            return []

        # 按 x0 排序
        sorted_rects = sorted(rects, key=lambda r: r.x0)

        # 统计所有输入矩形的中位高度，用于约束合并后的垂直膨胀
        heights = [float(r.y1 - r.y0) for r in sorted_rects if float(r.y1 - r.y0) > 0]
        median_h = sorted(heights)[len(heights) // 2] if heights else 0.0
        max_h = median_h * 1.5 if median_h > 0 else 0.0  # 合并后最大允许高度

        merged = []
        current = None

        def _cap_height(r):
            """将合并矩形的高度限制在中位字形高度的 1.5 倍以内。"""
            if max_h <= 0:
                return
            h = float(r.y1 - r.y0)
            if h > max_h:
                cy = (r.y0 + r.y1) / 2.0
                r.y0 = cy - max_h / 2.0
                r.y1 = cy + max_h / 2.0

        for rect in sorted_rects:
            if current is None:
                current = fitz.Rect(rect)
            else:
                # 检查是否相邻或重叠（允许小间隙）
                gap = rect.x0 - current.x1
                if gap < 2:  # 2pt 以内的间隙视为连续
                    # 扩展当前矩形
                    current.x1 = max(current.x1, rect.x1)
                    current.y0 = min(current.y0, rect.y0)
                    current.y1 = max(current.y1, rect.y1)
                else:
                    _cap_height(current)
                    merged.append(current)
                    current = fitz.Rect(rect)

        if current:
            _cap_height(current)
            merged.append(current)

        return merged

    def _expand_selection_indices_with_punctuation(self, line_chars, selected_indices):
        if not self._auto_include_sentence_punct:
            return sorted(set(selected_indices)) if selected_indices else []
        if not selected_indices:
            return []

        selected_set = set(selected_indices)
        min_i = min(selected_set)
        max_i = max(selected_set)

        if min_i - 1 >= 0:
            prev_char = line_chars[min_i - 1].get("char", "")
            if prev_char in self.SENTENCE_PUNCTUATIONS:
                selected_set.add(min_i - 1)

        if max_i + 1 < len(line_chars):
            next_char = line_chars[max_i + 1].get("char", "")
            if next_char in self.SENTENCE_PUNCTUATIONS:
                selected_set.add(max_i + 1)

        return sorted(selected_set)

    def _toggle_focus_line_mode(self, checked: bool):
        self._focus_line_enabled = bool(checked)
        self._focus_line_last_scroll_direction = 1
        try:
            self._focus_line_last_vscroll_value = int(self.pdf_view.verticalScrollBar().value())
        except Exception:
            self._focus_line_last_vscroll_value = None
        if not self._focus_line_enabled:
            self._focus_line_anchor = None
            self._focus_line_line_index = 0
            self._focus_line_completed_lines = []
            self._focus_line_length = 0.0
            self._focus_line_hold_active = False
            self._focus_line_auto_flip_guard_page = None
            self._focus_line_auto_flip_ready_marker = None
            self._focus_line_extend_timer.stop()
            self._focus_line_shrink_timer.stop()
        else:
            if not self._position_focus_line_to_first_visible_line(reset_length=True):
                self._position_focus_line_to_first_char(reset_length=True)
            self._reset_focus_line_growth()
            self._focus_line_auto_flip_guard_page = None
            self._focus_line_auto_flip_ready_marker = None
        self.update()

    def set_focus_line_enabled(self, enabled: bool):
        self._toggle_focus_line_mode(enabled)

    def set_focus_line_settings(
        self,
        k_ms: int,
        cwnd_initial: float,
        cwnd_min: float,
        cwnd_max: float,
        speed_boost: float,
        shrink_ramp_ms: int,
        logistic_a: float,
        shrink_min_speed: float,
        shrink_max_speed: float,
        threshold_p: int,
        cs_decay_ms: int,
        shrink_delay_ms: int,
        algorithm: str = "extend_hold",
    ):
        try:
            k_ms = int(k_ms)
        except Exception:
            k_ms = 320
        k_ms = max(80, min(3000, k_ms))

        def _clamp(val, lo, hi, fallback):
            try:
                v = float(val)
            except Exception:
                v = fallback
            return max(lo, min(hi, v))

        cwnd_min = _clamp(cwnd_min, 0.5, 80.0, 1.0)
        cwnd_max = _clamp(cwnd_max, 1.0, 240.0, 90.0)
        if cwnd_max < cwnd_min:
            cwnd_max = cwnd_min
        cwnd_initial = _clamp(cwnd_initial, cwnd_min, cwnd_max, 2.0)
        speed_boost = _clamp(speed_boost, 1.0, 3.5, 1.6)
        shrink_ramp_ms = max(200, min(5000, int(shrink_ramp_ms)))
        logistic_a = _clamp(logistic_a, 5.0, 10.0, 8.0)
        shrink_min_speed = _clamp(shrink_min_speed, 0.5, 40.0, 1.0)
        shrink_max_speed = _clamp(shrink_max_speed, 1.0, 80.0, 80.0)
        if shrink_max_speed < shrink_min_speed:
            shrink_max_speed = shrink_min_speed
        threshold_p = max(5, min(200, int(threshold_p)))
        cs_decay_ms = max(500, min(5000, int(cs_decay_ms)))
        shrink_delay_ms = max(1000, min(15000, int(shrink_delay_ms)))

        self._focus_line_k_ms = k_ms
        self._focus_line_cwnd_min = cwnd_min
        self._focus_line_cwnd_max = cwnd_max
        self._focus_line_cwnd_initial = cwnd_initial
        self._focus_line_cwnd = cwnd_initial
        self._focus_line_speed_boost = speed_boost
        self._focus_line_shrink_ramp_ms = shrink_ramp_ms
        self._focus_line_logistic_a = logistic_a
        self._focus_line_shrink_min_speed = shrink_min_speed
        self._focus_line_shrink_max_speed = shrink_max_speed
        self._focus_line_threshold_p = threshold_p
        self._focus_line_cs_decay_ms = cs_decay_ms
        if self._focus_line_cs_timer:
            self._focus_line_cs_timer.setInterval(self._focus_line_cs_decay_ms)
        self._focus_line_shrink_delay_ms = shrink_delay_ms
        self._focus_line_last_cwnd_for_shrink = max(1.0, self._focus_line_cwnd)
        self.set_focus_line_algorithm(algorithm)

    def set_focus_line_algorithm(self, algorithm: str):
        value = str(algorithm or "extend_hold").strip().lower()
        if value not in {"extend_hold", "line_by_line"}:
            value = "extend_hold"
        self._focus_line_algorithm = value

    def get_focus_line_algorithm(self) -> str:
        value = str(getattr(self, "_focus_line_algorithm", "extend_hold") or "extend_hold").strip().lower()
        if value not in {"extend_hold", "line_by_line"}:
            return "extend_hold"
        return value

    def set_focus_line_visual_settings(
        self,
        current_color: QColor,
        non_current_color: QColor,
        max_non_current_lines: int = 3,
        scroll_ahead_lines: int = 3,
    ):
        if isinstance(current_color, QColor) and current_color.isValid():
            self._focus_line_current_color = QColor(current_color)
        if isinstance(non_current_color, QColor) and non_current_color.isValid():
            self._focus_line_non_current_color = QColor(non_current_color)
        self._focus_line_non_current_max_lines = max(1, int(max_non_current_lines))
        self._focus_line_scroll_ahead_lines = max(1, int(scroll_ahead_lines))
        self.update()

    def set_auto_include_sentence_punct(self, enabled: bool):
        self._auto_include_sentence_punct = bool(enabled)

    def _move_focus_line(self, pos: QPointF):
        loc = self._screen_to_pdf_with_page(pos)
        if not loc:
            return
        page_i, pdf_pos = loc
        self._focus_line_anchor = (int(page_i), float(pdf_pos.x), float(pdf_pos.y))
        self._focus_line_length = max(self._focus_line_min_length, self._focus_line_length)
        self._reset_focus_line_growth()
        self.update()

    def _reset_focus_line_growth(self):
        self._focus_line_cwnd = max(self._focus_line_cwnd_min, min(self._focus_line_cwnd_initial, self._focus_line_cwnd_max))
        self._focus_line_hold_ms = 0
        self._focus_line_release_ms = 0
        self._focus_line_v = float(self._focus_line_cwnd)
        self._focus_line_phase = 1
        self._focus_line_phase2_linear = False
        self._focus_line_phase2_catchup = False
        self._focus_line_cs = 0
        self._focus_line_cs_timer.stop()
        self._focus_line_shrink_elapsed_ms = 0
        self._focus_line_shrink_speed = 0.0
        self._focus_line_shrink_timer.stop()
        if hasattr(self, "_focus_line_shrink_delay_timer"):
            self._focus_line_shrink_delay_timer.stop()

    def set_focus_line_hold_pressed(self, pressed: bool):
        if not self._focus_line_enabled:
            return
        if self.get_focus_line_algorithm() == "line_by_line":
            self._focus_line_hold_active = False
            self._focus_line_extend_timer.stop()
            self._focus_line_shrink_timer.stop()
            if hasattr(self, "_focus_line_shrink_delay_timer"):
                self._focus_line_shrink_delay_timer.stop()
            return
        if pressed:
            self._focus_line_hold_active = True
            self._focus_line_hold_ms = 0
            self._focus_line_shrink_elapsed_ms = 0
            self._focus_line_shrink_speed = 0.0
            self._focus_line_shrink_timer.stop()
            if hasattr(self, "_focus_line_shrink_delay_timer"):
                self._focus_line_shrink_delay_timer.stop()
            if not self._focus_line_extend_timer.isActive():
                self._focus_line_extend_timer.start()
        else:
            self._focus_line_hold_active = False
            self._focus_line_release_ms = 0
            self._focus_line_shrink_elapsed_ms = 0
            self._focus_line_shrink_speed = 0.0
            if self._focus_line_phase == 1:
                if self._focus_line_cwnd > self._focus_line_threshold_p * 2:
                    self._focus_line_phase = 2
                    self._focus_line_v = self._focus_line_cwnd / 2.0
                    self._focus_line_cwnd = 1.0
                    self._focus_line_phase2_catchup = True
                    self._focus_line_phase2_linear = False
            elif self._focus_line_phase == 2:
                can_count = (not self._focus_line_phase2_catchup) or (self._focus_line_cwnd >= self._focus_line_v)
                if can_count:
                    self._focus_line_cs += 1
                    if self._focus_line_cs_timer and not self._focus_line_cs_timer.isActive():
                        self._focus_line_cs_timer.start()
                    if self._focus_line_cs >= 3:
                        self._focus_line_cwnd = max(self._focus_line_cwnd_min, self._focus_line_cwnd / 2)
                        self._focus_line_v = self._focus_line_cwnd
                        self._focus_line_cs = 0
                    if self._focus_line_cwnd < self._focus_line_threshold_p:
                        self._focus_line_phase = 1
                        self._focus_line_phase2_linear = False
                        self._focus_line_phase2_catchup = False
            self._focus_line_extend_timer.stop()
            if hasattr(self, "_focus_line_shrink_delay_timer"):
                try:
                    self._focus_line_shrink_delay_timer.stop()
                except Exception:
                    pass
                self._focus_line_shrink_delay_timer.start(self._focus_line_shrink_delay_ms)

    def _extend_focus_line(self):
        if self.get_focus_line_algorithm() == "line_by_line":
            self._focus_line_extend_timer.stop()
            return
        if not self._focus_line_enabled or not self._focus_line_hold_active:
            self._focus_line_extend_timer.stop()
            return
        step_ms = max(1, self._focus_line_extend_timer.interval())
        self._focus_line_hold_ms += step_ms
        if self._focus_line_phase == 1:
            if self._focus_line_hold_ms >= self._focus_line_k_ms:
                self._focus_line_hold_ms = 0
                self._focus_line_cwnd = min(self._focus_line_cwnd * 2, self._focus_line_cwnd_max)
            self._focus_line_v = self._focus_line_cwnd
        else:
            if self._focus_line_phase2_catchup:
                if self._focus_line_hold_ms >= self._focus_line_k_ms:
                    self._focus_line_hold_ms = 0
                    self._focus_line_cwnd = min(self._focus_line_cwnd * 2, self._focus_line_cwnd_max)
                if self._focus_line_cwnd >= self._focus_line_v:
                    self._focus_line_phase2_catchup = False
                    self._focus_line_phase2_linear = True
                    self._focus_line_hold_ms = 0
            if self._focus_line_phase2_linear:
                if self._focus_line_hold_ms >= self._focus_line_k_ms:
                    self._focus_line_hold_ms = 0
                    self._focus_line_cwnd = min(self._focus_line_cwnd + 1.0, self._focus_line_cwnd_max)
                    self._focus_line_v = self._focus_line_cwnd
                if self._focus_line_cwnd < self._focus_line_threshold_p:
                    self._focus_line_phase = 1
                    self._focus_line_phase2_linear = False
                    self._focus_line_phase2_catchup = False

        delta = float(self._focus_line_v)
        if self._is_focus_line_above_empty():
            delta *= self._focus_line_speed_boost

        self._advance_focus_line_by(delta)

        # 兜底：即使当前帧不再触发滚动推进，只要已到末行末尾也应自动翻页。
        if self._focus_line_anchor:
            page_i = int(self._focus_line_anchor[0])
            lines = self._get_focus_line_lines(page_i)
            idx = min(max(0, int(self._focus_line_line_index)), len(lines) - 1) if lines else -1
            if lines and self._try_focus_line_auto_flip_next_page(page_i, lines, idx):
                self.update()
                return

        self._apply_focus_line_scroll_ahead(direction=1)
        self._focus_line_last_cwnd_for_shrink = max(1.0, self._focus_line_cwnd)
        self.update()

    def _shrink_focus_line(self):
        if not self._focus_line_enabled:
            self._focus_line_shrink_timer.stop()
            return
        if self._focus_line_hold_active:
            self._focus_line_shrink_timer.stop()
            return

        step_ms = max(1, self._focus_line_shrink_timer.interval())
        self._focus_line_shrink_elapsed_ms += step_ms
        ramp = max(200, self._focus_line_shrink_ramp_ms)
        progress = min(1.0, self._focus_line_shrink_elapsed_ms / ramp)
        logistic = 1.0 / (1.0 + math.exp(-self._focus_line_logistic_a * (progress - 0.75)))
        shrink_speed = self._focus_line_shrink_min_speed + (
            self._focus_line_shrink_max_speed - self._focus_line_shrink_min_speed
        ) * logistic
        shrink_speed = max(0.0, float(shrink_speed))
        self._focus_line_shrink_speed = shrink_speed
        remaining = shrink_speed

        if self._focus_line_anchor:
            page_i, _, _ = self._focus_line_anchor
            lines = self._get_focus_line_lines(int(page_i))
        else:
            lines = []

        while remaining > 0 and lines:
            idx = min(max(0, int(self._focus_line_line_index)), len(lines) - 1)
            ln = lines[idx]
            line_len = max(0.0, float(ln["x1"] - ln["x0"]))
            cur_len = float(self._focus_line_length)

            if cur_len > remaining:
                self._focus_line_length = cur_len - remaining
                remaining = 0
                break

            remaining -= cur_len
            self._focus_line_length = 0.0

            if self._focus_line_completed_lines:
                prev_idx = self._focus_line_completed_lines.pop()
                self._focus_line_line_index = prev_idx
                prev_ln = lines[prev_idx]
                self._focus_line_length = max(0.0, float(prev_ln["x1"] - prev_ln["x0"]))
            else:
                self._focus_line_line_index = 0
                self._focus_line_length = 0.0
                self._focus_line_shrink_timer.stop()
                break

        if lines:
            idx = min(max(0, int(self._focus_line_line_index)), len(lines) - 1)
            ln = lines[idx]
            page_i = self._focus_line_anchor[0] if self._focus_line_anchor else self._current_page
            if page_i is not None and page_i >= 0:
                self._focus_line_anchor = (int(page_i), float(ln["x0"]), float(ln["y1"]))

        self._apply_focus_line_scroll_ahead(direction=-1)

        self.update()

    def _start_focus_line_shrink(self):
        if self.get_focus_line_algorithm() == "line_by_line":
            return
        if not self._focus_line_enabled or self._focus_line_hold_active:
            return
        self._focus_line_shrink_elapsed_ms = 0
        self._focus_line_shrink_speed = 0.0
        if not self._focus_line_shrink_timer.isActive():
            self._focus_line_shrink_timer.start()

    def _decay_focus_line_cs(self):
        if self._focus_line_cs > 0:
            self._focus_line_cs -= 1
        if self._focus_line_cs <= 0:
            self._focus_line_cs_timer.stop()

        self.update()

    def _position_focus_line_to_first_char(self, reset_length: bool = False):
        """将聚焦线定位到当前页第一行行首下方。"""
        if not self.fitz_doc:
            return
        total_pages = len(self.fitz_doc)
        if total_pages <= 0:
            return
        page_i = self._current_page if self._current_page >= 0 else self.pdf_view.pageNavigator().currentPage()
        if page_i < 0:
            return
        if page_i >= total_pages:
            page_i = total_pages - 1
            self._current_page = page_i

        lines = self._get_focus_line_lines(int(page_i))
        if not lines:
            try:
                page_rect = self.fitz_doc[page_i].rect
                self._focus_line_anchor = (int(page_i), float(page_rect.x0 + 8), float(page_rect.y0 + 10))
            except Exception:
                return
        else:
            first_line = lines[0]
            anchor_y = float(first_line["y1"])
            self._focus_line_anchor = (int(page_i), float(first_line["x0"]), anchor_y)
            self._focus_line_line_index = 0
            self._focus_line_completed_lines = []

        if reset_length:
            self._focus_line_length = self._focus_line_min_length
        self.update()

    def _position_focus_line_to_first_visible_line(self, reset_length: bool = False) -> bool:
        """将聚焦线定位到当前视口可见区域的第一行。"""
        if not self.fitz_doc:
            return False

        loc = self._screen_to_pdf_with_page(QPointF(self.width() * 0.5, 8))
        if not loc:
            return False

        page_i, pdf_pos = loc
        try:
            page_i = int(page_i)
        except Exception:
            return False

        lines = self._get_focus_line_lines(page_i)
        if not lines:
            return False

        target_idx = len(lines) - 1
        for i, ln in enumerate(lines):
            if float(ln["y1"]) >= float(pdf_pos.y):
                target_idx = i
                break

        target_ln = lines[target_idx]
        self._focus_line_anchor = (page_i, float(target_ln["x0"]), float(target_ln["y1"]))
        self._focus_line_line_index = target_idx
        self._focus_line_completed_lines = []
        if reset_length:
            self._focus_line_length = self._focus_line_min_length
        self.update()
        return True

    def _get_focus_line_anchor_screen(self):
        if not self._focus_line_anchor:
            return None
        page_i, x, y = self._focus_line_anchor
        rect = fitz.Rect(x, y, x + 1, y + 1)
        screen_rect = self._pdf_to_screen_for_page(int(page_i), rect)
        if not screen_rect:
            return None
        return QPointF(screen_rect.x(), screen_rect.y())

    def _pdf_point_to_screen(self, page_index: int, x: float, y: float):
        rect = fitz.Rect(x, y, x + 1, y + 1)
        screen_rect = self._pdf_to_screen_for_page(int(page_index), rect)
        if not screen_rect:
            return None
        return QPointF(screen_rect.x(), screen_rect.y())

    def _get_focus_line_max_length(self) -> float:
        if not self._focus_line_anchor:
            return 0.0
        page_i, _, _ = self._focus_line_anchor
        lines = self._get_focus_line_lines(int(page_i))
        if not lines:
            return 0.0
        idx = min(max(0, int(self._focus_line_line_index)), len(lines) - 1)
        ln = lines[idx]
        return max(0.0, float(ln["x1"] - ln["x0"]))

    def _get_focus_line_lines(self, page_index: int):
        raw_lines = []
        for line in self._get_chars(page_index):
            chars = line.get("chars", [])
            if not chars:
                continue
            xs = [c["rect"].x0 for c in chars if c.get("rect")]
            xe = [c["rect"].x1 for c in chars if c.get("rect")]
            if not xs or not xe:
                continue
            line_rect = line.get("line_rect")
            if not line_rect:
                continue
            raw_lines.append({
                "y0": float(line_rect.y0),
                "y1": float(line_rect.y1),
                "x0": float(min(xs)),
                "x1": float(max(xe)),
                "h": float(line_rect.y1 - line_rect.y0),
            })

        raw_lines.sort(key=lambda it: (it["y0"], it["x0"]))
        if not raw_lines:
            return []

        merged = []
        for ln in raw_lines:
            if not merged:
                merged.append(ln)
                continue
            last = merged[-1]
            last_center = (last["y0"] + last["y1"]) / 2
            cur_center = (ln["y0"] + ln["y1"]) / 2
            tol = max(1.0, min(last["h"], ln["h"]) * 0.6)

            if abs(cur_center - last_center) <= tol:
                last["x0"] = min(last["x0"], ln["x0"])
                last["x1"] = max(last["x1"], ln["x1"])
                last["y0"] = min(last["y0"], ln["y0"])
                last["y1"] = max(last["y1"], ln["y1"])
                last["h"] = max(last["h"], ln["h"])
            else:
                merged.append(ln)

        return merged

    def _get_single_line_height_pt(self, page_index: int) -> float:
        heights = [ln["h"] for ln in self._get_focus_line_lines(page_index) if ln.get("h")]
        if not heights:
            return 12.0
        return max(8.0, float(sum(heights) / len(heights)))

    def _is_focus_line_above_empty(self) -> bool:
        if not self._focus_line_anchor:
            return False
        page_i, _, anchor_y = self._focus_line_anchor
        line_h = self._get_single_line_height_pt(int(page_i))
        if line_h <= 0:
            return False
        top = float(anchor_y - line_h)
        bottom = float(anchor_y)
        for line in self._get_chars(int(page_i)):
            for ch in line.get("chars", []):
                rect = ch.get("rect")
                if not rect:
                    continue
                if rect.y1 <= bottom and rect.y1 >= top:
                    return False
        return True

    def _advance_focus_line_by(self, delta: float):
        if not self._focus_line_anchor or delta <= 0:
            return
        page_i, _, _ = self._focus_line_anchor
        page_i = int(page_i)
        lines = self._get_focus_line_lines(page_i)
        if not lines:
            return

        idx = min(max(0, int(self._focus_line_line_index)), len(lines) - 1)
        remaining = float(delta)

        while remaining > 0 and idx < len(lines):
            ln = lines[idx]
            line_len = max(0.0, float(ln["x1"] - ln["x0"]))
            cur_len = float(self._focus_line_length) if idx == self._focus_line_line_index else 0.0

            if line_len <= 0:
                idx += 1
                continue

            if cur_len >= line_len - 0.5:
                if idx not in self._focus_line_completed_lines:
                    self._focus_line_completed_lines.append(idx)
                idx += 1
                if idx >= len(lines):
                    break
                self._focus_line_line_index = idx
                self._focus_line_length = 0.0
                continue

            add = min(remaining, line_len - cur_len)
            self._focus_line_length = cur_len + add
            remaining -= add

            if self._focus_line_length >= line_len - 0.5:
                if idx not in self._focus_line_completed_lines:
                    self._focus_line_completed_lines.append(idx)
                idx += 1
                if idx >= len(lines):
                    break
                self._focus_line_line_index = idx
                self._focus_line_length = 0.0

        idx = min(max(0, int(self._focus_line_line_index)), len(lines) - 1)
        ln = lines[idx]
        self._focus_line_anchor = (page_i, float(ln["x0"]), float(ln["y1"]))

    def step_focus_line_by_direction(self, direction: int) -> bool:
        if not self._focus_line_enabled:
            return False
        if direction == 0:
            return False

        if not self._focus_line_anchor:
            if not self._position_focus_line_to_first_visible_line(reset_length=True):
                self._position_focus_line_to_first_char(reset_length=True)

        if not self._focus_line_anchor:
            return False

        page_i, _, _ = self._focus_line_anchor
        page_i = int(page_i)
        lines = self._get_focus_line_lines(page_i)
        if not lines:
            return False

        idx = min(max(0, int(self._focus_line_line_index)), len(lines) - 1)

        if direction > 0:
            if idx >= len(lines) - 1:
                line_len = max(0.0, float(lines[idx]["x1"] - lines[idx]["x0"]))
                self._focus_line_length = line_len
                if self._try_focus_line_auto_flip_next_page(page_i, lines, idx):
                    self._focus_line_auto_flip_guard_page = None
                    if not self._position_focus_line_to_first_visible_line(reset_length=True):
                        self._position_focus_line_to_first_char(reset_length=True)
                    self.update()
                    return True
                self.update()
                return False

            if idx not in self._focus_line_completed_lines:
                self._focus_line_completed_lines.append(idx)
            idx += 1
            self._focus_line_line_index = idx
            ln = lines[idx]
            self._focus_line_length = max(0.0, float(ln["x1"] - ln["x0"]))
            self._focus_line_anchor = (page_i, float(ln["x0"]), float(ln["y1"]))
            self._apply_focus_line_scroll_ahead(direction=1)
            self.update()
            return True

        # direction < 0
        if idx <= 0 and not self._focus_line_completed_lines:
            self._focus_line_line_index = 0
            ln = lines[0]
            self._focus_line_length = max(0.0, float(ln["x1"] - ln["x0"]))
            self._focus_line_anchor = (page_i, float(ln["x0"]), float(ln["y1"]))
            self._apply_focus_line_scroll_ahead(direction=-1)
            self.update()
            return False

        if idx > 0:
            idx -= 1
            while self._focus_line_completed_lines and self._focus_line_completed_lines[-1] >= idx:
                self._focus_line_completed_lines.pop()
            self._focus_line_line_index = idx
            ln = lines[idx]
            self._focus_line_length = max(0.0, float(ln["x1"] - ln["x0"]))
            self._focus_line_anchor = (page_i, float(ln["x0"]), float(ln["y1"]))
            self._apply_focus_line_scroll_ahead(direction=-1)
            self.update()
            return True

        return False

    def _get_visible_non_current_line_indices(self, lines_count: int, current_idx: int, completed_indices: list[int]):
        if lines_count <= 0:
            return []
        max_visible = max(1, int(self._focus_line_non_current_max_lines))
        normalized = []
        seen = set()
        for idx in completed_indices:
            if idx == current_idx:
                continue
            if idx < 0 or idx >= lines_count:
                continue
            if idx in seen:
                continue
            seen.add(idx)
            normalized.append(int(idx))
        if len(normalized) <= max_visible:
            return normalized
        return normalized[-max_visible:]

    def _try_focus_line_auto_flip_next_page(self, page_i: int, lines: list[dict], idx: int) -> bool:
        if self._is_multipage_mode() or not self.fitz_doc:
            return False
        if idx < 0 or idx >= len(lines):
            self._focus_line_auto_flip_ready_marker = None
            return False
        if idx != len(lines) - 1:
            self._focus_line_auto_flip_ready_marker = None
            return False

        current_line_len = max(0.0, float(lines[idx]["x1"] - lines[idx]["x0"]))
        if self._focus_line_length < current_line_len - 0.5:
            self._focus_line_auto_flip_ready_marker = None
            return False

        marker = (int(page_i), int(idx))
        if getattr(self, "_focus_line_auto_flip_ready_marker", None) != marker:
            # 首次到达末行末尾仅进入预备态，避免从倒数第二行跨入末行时同帧直接翻页。
            self._focus_line_auto_flip_ready_marker = marker
            return False

        if self._focus_line_auto_flip_guard_page == int(page_i):
            return False

        next_page = int(page_i) + 1
        if next_page >= len(self.fitz_doc):
            return False

        self._focus_line_auto_flip_guard_page = int(page_i)
        self._focus_line_auto_flip_ready_marker = None
        try:
            self.pdf_view.pageNavigator().jump(next_page, QPointF(0, 0), self.pdf_view.zoomFactor())
            return True
        except Exception:
            return False

    def _apply_focus_line_scroll_ahead(self, direction: int):
        if not self._focus_line_enabled or not self._focus_line_anchor:
            return

        page_i, _, _ = self._focus_line_anchor
        lines = self._get_focus_line_lines(int(page_i))
        if not lines:
            return

        idx = min(max(0, int(self._focus_line_line_index)), len(lines) - 1)
        ahead_lines = max(1, int(self._focus_line_scroll_ahead_lines))
        target_idx = min(len(lines) - 1, idx + ahead_lines) if direction >= 0 else max(0, idx - ahead_lines)

        target = self._pdf_point_to_screen(int(page_i), float(lines[target_idx]["x0"]), float(lines[target_idx]["y1"]))
        if target is None:
            return

        vbar = self.pdf_view.verticalScrollBar()
        top_margin = 12
        bottom_margin = self._get_focus_line_bottom_threshold_margin()

        if direction >= 0:
            threshold = self.height() - bottom_margin
            if target.y() <= threshold:
                return

            delta = int(target.y() - threshold)
            if delta <= 0:
                return

            if vbar.value() < vbar.maximum():
                vbar.setValue(min(vbar.maximum(), vbar.value() + delta))
                return

            # 到底部后不再强制滚动；仅当当前页延展到末行末尾才自动翻页。
            self._try_focus_line_auto_flip_next_page(int(page_i), lines, idx)
            return

        threshold = top_margin
        if target.y() >= threshold:
            return

        delta = int(threshold - target.y())
        if delta <= 0:
            return
        if vbar.value() > vbar.minimum():
            vbar.setValue(max(vbar.minimum(), vbar.value() - delta))

    def _update_selection_by_words(self):
        """词级别选择（回退方案）"""
        if not self. fitz_doc:
            return
        if not self._selection_start or not self._selection_end:
            return

        start_page = self._selection_start_page
        end_page = self._selection_end_page
        if start_page is None:
            start_page = self._current_page
        if end_page is None:
            end_page = self._current_page

        try:
            start_page = int(start_page)
            end_page = int(end_page)
        except Exception:
            start_page = self._current_page
            end_page = self._current_page

        if start_page < 0:
            start_page = 0
        if end_page < 0:
            end_page = 0

        try:
            total_pages = len(self.fitz_doc)
            if total_pages <= 0:
                return
            start_page = max(0, min(start_page, total_pages - 1))
            end_page = max(0, min(end_page, total_pages - 1))

            start_pt = self._selection_start
            end_pt = self._selection_end

            # 单页：保持原行为（rects 仍为 fitz.Rect）
            if start_page == end_page:
                page = self.fitz_doc[start_page]
                words = page.get_text("words")

                start = start_pt
                end = end_pt
                if start.y > end.y or (abs(start.y - end.y) < 10 and start.x > end.x):
                    start, end = end, start

                lines = {}
                for word in words:
                    word_rect = fitz.Rect(word[:4])
                    word_text = word[4]
                    word_y_center = (word_rect.y0 + word_rect.y1) / 2
                    word_x_center = (word_rect.x0 + word_rect.x1) / 2
                    line_height = word_rect.y1 - word_rect.y0
                    y_tolerance = max(self.TEXT_HIT_Y_TOLERANCE_PT, line_height * 1.0)

                    if word_y_center < start.y - y_tolerance:
                        continue
                    if word_y_center > end.y + y_tolerance:
                        continue

                    is_single_line = abs(start.y - end.y) < line_height * 1.5 + y_tolerance
                    should_select = False

                    if is_single_line:
                        min_x = min(start.x, end.x)
                        max_x = max(start.x, end.x)
                        if word_x_center >= min_x and word_x_center <= max_x:
                            should_select = True
                    else:
                        if word_y_center < start.y + line_height:
                            if word_x_center >= start.x:
                                should_select = True
                        elif word_y_center > end.y - line_height:
                            if word_x_center <= end.x:
                                should_select = True
                        else:
                            should_select = True

                    if should_select:
                        line_key = round(word_y_center, 0)
                        if line_key not in lines:
                            lines[line_key] = {'words': [], 'rects': []}
                        lines[line_key]['words'].append((word[7], word_text))
                        lines[line_key]['rects'].append(word_rect)

                result_lines = []
                rects = []
                for line_key in sorted(lines.keys()):
                    line_data = lines[line_key]
                    sorted_words = sorted(line_data['words'], key=lambda x: x[0])
                    result_lines.append(" ".join(w[1] for w in sorted_words))
                    merged = self._merge_rects_in_line(line_data['rects'])
                    rects.extend(merged)

                self._selected_text = "\n".join(result_lines)
                self._selected_rects = rects
                self.update()
                return

            # 跨页：输出 rects 为 (page_index, fitz.Rect)
            if start_page > end_page:
                start_page, end_page = end_page, start_page
                self._selection_start, self._selection_end = self._selection_end, self._selection_start
                self._selection_start_page, self._selection_end_page = self._selection_end_page, self._selection_start_page
                start_pt, end_pt = end_pt, start_pt

            sentinel_start = fitz.Point(-1e9, -1e9)
            sentinel_end = fitz.Point(1e9, 1e9)

            result_lines_all = []
            rects_all = []

            for page_i in range(start_page, end_page + 1):
                page = self.fitz_doc[page_i]
                words = page.get_text("words")

                if page_i == start_page:
                    page_start = start_pt
                else:
                    page_start = sentinel_start

                if page_i == end_page:
                    page_end = end_pt
                else:
                    page_end = sentinel_end

                if page_start.y > page_end.y or (abs(page_start.y - page_end.y) < 10 and page_start.x > page_end.x):
                    page_start, page_end = page_end, page_start

                lines = {}
                for word in words:
                    word_rect = fitz.Rect(word[:4])
                    word_text = word[4]
                    word_y_center = (word_rect.y0 + word_rect.y1) / 2
                    word_x_center = (word_rect.x0 + word_rect.x1) / 2
                    line_height = word_rect.y1 - word_rect.y0
                    y_tolerance = max(self.TEXT_HIT_Y_TOLERANCE_PT, line_height * 1.0)

                    if word_y_center < page_start.y - y_tolerance:
                        continue
                    if word_y_center > page_end.y + y_tolerance:
                        continue

                    is_single_line = abs(page_start.y - page_end.y) < line_height * 1.5 + y_tolerance
                    should_select = False

                    if is_single_line:
                        min_x = min(page_start.x, page_end.x)
                        max_x = max(page_start.x, page_end.x)
                        if word_x_center >= min_x and word_x_center <= max_x:
                            should_select = True
                    else:
                        if word_y_center < page_start.y + line_height:
                            if word_x_center >= page_start.x:
                                should_select = True
                        elif word_y_center > page_end.y - line_height:
                            if word_x_center <= page_end.x:
                                should_select = True
                        else:
                            should_select = True

                    if should_select:
                        line_key = round(word_y_center, 0)
                        if line_key not in lines:
                            lines[line_key] = {'words': [], 'rects': []}
                        lines[line_key]['words'].append((word[7], word_text))
                        lines[line_key]['rects'].append(word_rect)

                for line_key in sorted(lines.keys()):
                    line_data = lines[line_key]
                    sorted_words = sorted(line_data['words'], key=lambda x: x[0])
                    result_lines_all.append(" ".join(w[1] for w in sorted_words))
                    merged = self._merge_rects_in_line(line_data['rects'])
                    for r in merged:
                        rects_all.append((page_i, r))

            self._selected_text = "\n".join(result_lines_all)
            self._selected_rects = rects_all
            self.update()
            return

        except Exception as e:
            print(f"Selection error: {e}")

    def _clear_selection(self):
        self._is_selecting = False
        self._selection_start = None
        self._selection_end = None
        self._selection_start_page = None
        self._selection_end_page = None
        self._selected_text = ""
        self._selected_rects = []
        self._long_press_triggered = False
        self._last_applied_selection_key = None
        self.update()

    def _begin_text_selection_from_pos(self, screen_pos) -> bool:
        loc = self._screen_to_pdf_with_page(screen_pos)
        if not loc:
            return False
        self._long_press_triggered = True
        self._is_selecting = True
        page_index, pdf_pos = loc
        self._selection_start_page = page_index
        self._selection_end_page = page_index
        self._selection_start = pdf_pos
        self._selection_end = pdf_pos
        self._schedule_selection_update()
        return True

    def _on_long_press(self):
        self._begin_text_selection_from_pos(self._long_press_pos)

    def _show_context_menu(self, pos):
        menu = QMenu(self.pdf_view)
        self._apply_context_menu_style(menu)

        copy_action = menu. addAction("📋 复制")
        copy_action.setEnabled(bool(self._selected_text))
        copy_action.triggered.connect(self._copy_selection)

        explain_action = menu.addAction("💡 解释")
        explain_action.setEnabled(bool(self._selected_text) and bool(self._explain_handler))
        explain_action.triggered.connect(self._trigger_explain)

        note_action = menu.addAction("添加文本注释")
        note_action.setEnabled(bool(self._selected_text) and bool(self._selected_rects))
        note_action.triggered.connect(self._apply_text_note)

        menu.addSeparator()

        # 高亮
        highlight_menu = menu.addMenu("🖍️ 高亮")
        highlight_menu.setEnabled(bool(self._selected_rects))
        highlight_colors = [
            ("黄色", (1, 1, 0)),
            ("绿色", (0.6, 1, 0.6)),
            ("蓝色", (0.6, 0.8, 1)),
            ("粉色", (1, 0.8, 0.9)),
            ("橙色", (1, 0.8, 0.4)),
        ]
        for name, color in highlight_colors:
            action = highlight_menu. addAction(name)
            action.triggered.connect(lambda checked, c=color: self._apply_highlight(c))
        highlight_menu.addSeparator()
        highlight_menu.addAction("自定义... ").triggered.connect(self._apply_custom_highlight)

        # 下划线
        underline_menu = menu. addMenu("📏 下划线")
        underline_menu.setEnabled(bool(self._selected_rects))
        underline_colors = [
            ("红色", (1, 0, 0)),
            ("蓝色", (0, 0, 1)),
            ("绿色", (0, 0.6, 0)),
        ]
        for name, color in underline_colors:
            action = underline_menu.addAction(name)
            action.triggered.connect(lambda checked, c=color: self._apply_underline(c))

        menu.exec(pos)

    def _trigger_explain(self):
        if not self._selected_text or not self._explain_handler:
            return
        clean_text = self._clean_text(self._selected_text)
        if not clean_text:
            return
        context_payload = self._extract_selection_context()
        try:
            self._explain_handler(clean_text, context_payload)
        except Exception:
            pass

    def _show_empty_context_menu(self, pos):
        menu = QMenu(self.pdf_view)
        self._apply_context_menu_style(menu)

        window = cast(Any, self.window())
        immersive_action_added = False
        if window and hasattr(window, "action_immersive"):
            try:
                # 复用主窗口动作以保持状态一致
                if hasattr(window, "_update_immersive_action_text"):
                    window._update_immersive_action_text()
                menu.addAction(window.action_immersive)
                immersive_action_added = True
            except Exception:
                immersive_action_added = False

        if not immersive_action_added and window and hasattr(window, "toggle_immersive_mode"):
            # 兜底：无法复用 Action 时创建一次性动作
            is_immersive = False
            try:
                is_immersive = bool(getattr(window, "is_immersive_mode", False))
            except Exception:
                is_immersive = False
            text = "退出沉浸模式" if is_immersive else "进入沉浸模式"
            action = menu.addAction(text)
            action.triggered.connect(window.toggle_immersive_mode)

        if self._focus_line_enabled:
            action_focus_exit = menu.addAction("退出聚焦辅助模式")
            action_focus_exit.triggered.connect(lambda: self.set_focus_line_enabled(False))

        menu.exec(pos)

    def _extract_selection_context(
        self,
        max_chars: int = 900,
        *,
        include_current_page_text_when_unselected: bool = True,
    ) -> dict:
        current_page = None
        current_page_physical = None
        page_count = None
        page_number_standard = "physical"

        host = cast(Any, self.window())
        try:
            if self._current_page is not None and int(self._current_page) >= 0:
                current_page_physical = int(self._current_page) + 1
                current_page = current_page_physical
        except Exception:
            current_page_physical = None
            current_page = None
        try:
            if self.fitz_doc is not None:
                page_count = int(len(self.fitz_doc))
        except Exception:
            page_count = None

        if host and hasattr(host, "get_page_number_standard_context"):
            try:
                standard_ctx = host.get_page_number_standard_context()
                if isinstance(standard_ctx, dict):
                    page_number_standard = "physical"
                    current_page_physical_raw = standard_ctx.get("current_page_physical")
                    if current_page_physical_raw is not None:
                        current_page_physical = int(current_page_physical_raw)
                    current_page_display_raw = standard_ctx.get("current_page_display")
                    if current_page_display_raw is not None:
                        current_page = int(current_page_display_raw)
            except Exception:
                pass

        if not self.fitz_doc:
            return {
                "candidates": [],
                "filepath": self.pdf_filepath,
                "current_page": current_page,
                "current_page_physical": current_page_physical,
                "page_count": page_count,
                "page_number_standard": page_number_standard,
                "logical_start_physical": 1,
            }

        pages = []
        if self._selected_rects and isinstance(self._selected_rects[0], tuple):
            pages = sorted({int(item[0]) for item in self._selected_rects})
        elif include_current_page_text_when_unselected and self._current_page is not None and self._current_page >= 0:
            pages = [int(self._current_page)]

        candidates = []
        for page_idx in pages:
            try:
                page = self.fitz_doc[page_idx]
                raw_text = page.get_text("text")
                text = raw_text if isinstance(raw_text, str) else str(raw_text or "")
                normalized = " ".join(seg.strip() for seg in text.splitlines() if seg.strip())
                if max_chars and len(normalized) > max_chars:
                    normalized = normalized[: max_chars - 1].rstrip() + "..."
                if normalized:
                    display_page = page_idx + 1
                    if host and hasattr(host, "convert_page_index_to_display_page"):
                        try:
                            display_page = int(host.convert_page_index_to_display_page(page_idx))
                        except Exception:
                            display_page = page_idx + 1
                    candidates.append({"id": f"p{display_page}", "text": normalized})
            except Exception:
                continue

        return {
            "candidates": candidates,
            "filepath": self.pdf_filepath,
            "current_page": current_page,
            "current_page_physical": current_page_physical,
            "page_count": page_count,
            "page_number_standard": page_number_standard,
            "logical_start_physical": 1,
        }

    def _apply_context_menu_style(self, menu: QMenu):
        menu.setStyleSheet(
            "QMenu { background-color: #1c1f26; color: #f1f5f9; border: 1px solid #3b4252; }"
            "QMenu::item { padding: 6px 18px; }"
            "QMenu::item:selected { background-color: #3a4254; color: #ffffff; }"
            "QMenu::separator { height: 1px; background: #2c3340; margin: 4px 8px; }"
        )

    def is_focus_line_hold_active(self) -> bool:
        return bool(self._focus_line_hold_active)

    def ensure_focus_line_visible_on_scroll(self, direction: int | None = None):
        if not self._focus_line_enabled:
            return
        scroll_direction = 1 if self._focus_line_hold_active else -1
        if direction is not None:
            scroll_direction = 1 if int(direction) >= 0 else -1
        self._apply_focus_line_scroll_ahead(direction=scroll_direction)
        anchor = self._get_focus_line_anchor_screen()
        if anchor and 0 <= anchor.y() <= self.height():
            return

        loc = self._screen_to_pdf_with_page(QPointF(self.width() * 0.5, 8))
        if not loc:
            return
        page_i, pdf_pos = loc
        lines = self._get_focus_line_lines(int(page_i))
        if not lines:
            return

        target_idx = 0
        for i, ln in enumerate(lines):
            if ln["y1"] >= pdf_pos.y:
                target_idx = i
                break

        target_ln = lines[target_idx]
        self._focus_line_anchor = (int(page_i), float(target_ln["x0"]), float(target_ln["y1"]))
        self._focus_line_line_index = target_idx
        self._focus_line_completed_lines = []
        self._focus_line_length = self._focus_line_min_length
        self.update()

    def _copy_selection(self):
        if self._selected_text:
            # 清理文本：去除多余的点号和空白
            clean_text = self._clean_text(self._selected_text)
            QApplication.clipboard().setText(clean_text)
            self._clear_selection()

    def _clean_text(self, text):
        """清理文本，去除多余的点号和特殊字符"""
        if not text:
            return ""

        import re
        lines = text.split('\n')
        cleaned_lines = []

        for line in lines:
            # 1. 去除行尾的连续点号（无论是否有点号间空格）
            # 匹配模式：(点号+空格?)+ 且出现在行尾
            line = re.sub(r'(\.\s*){2,}$', '', line.rstrip())

            # 2. 去除行内的长串点号（目录虚线等）
            line = re.sub(r'\.{3,}', '', line)

            # 3. 去除 Unicode 省略号
            line = line.replace('…', '')

            # 4. 去除行首行尾的点号和空白
            line = line.strip('. \t')

            # 5. 规范化内部空白（将多个空格合并为一个）
            line = ' '.join(line.split())

            if line:
                cleaned_lines.append(line)

        return '\n'.join(cleaned_lines)

    def _apply_highlight(self, color):
        if not self._selected_rects or not self. pdf_filepath:
            return

        clean_text = self._clean_text(self._selected_text)

        # 跨页选区：按页拆分保存，保持 DB 结构不变
        if self._selected_rects and isinstance(self._selected_rects[0], tuple):
            rects_by_page = {}
            for page_i, r in self._selected_rects:
                rects_by_page.setdefault(int(page_i), []).append(r)
            for page_i, rects in rects_by_page.items():
                self.annotation_db.add_annotation(
                    file_path=self.pdf_filepath,
                    page_num=page_i,
                    ann_type="highlight",
                    color=color,
                    rects=rects,
                    text=clean_text
                )
        else:
            self.annotation_db.add_annotation(
                file_path=self.pdf_filepath,
                page_num=self._current_page,
                ann_type="highlight",
                color=color,
                rects=self._selected_rects,
                text=clean_text
            )

        self._load_page_annotations()
        print(f"[高亮已保存] {clean_text[:30]}...")
        self._clear_selection()

    def _apply_custom_highlight(self):
        color = QColorDialog. getColor(QColor(255, 255, 0), self. pdf_view, "选择高亮颜色")
        if color.isValid():
            self._apply_highlight((color.redF(), color.greenF(), color.blueF()))

    def _apply_underline(self, color):
        if not self._selected_rects or not self. pdf_filepath:
            return

        clean_text = self._clean_text(self._selected_text)

        if self._selected_rects and isinstance(self._selected_rects[0], tuple):
            rects_by_page = {}
            for page_i, r in self._selected_rects:
                rects_by_page.setdefault(int(page_i), []).append(r)
            for page_i, rects in rects_by_page.items():
                self.annotation_db.add_annotation(
                    file_path=self. pdf_filepath,
                    page_num=page_i,
                    ann_type="underline",
                    color=color,
                    rects=rects,
                    text=clean_text
                )
        else:
            self.annotation_db.add_annotation(
                file_path=self. pdf_filepath,
                page_num=self._current_page,
                ann_type="underline",
                color=color,
                rects=self._selected_rects,
                text=clean_text
            )

        self._load_page_annotations()
        print(f"[下划线已保存] {clean_text[:30]}...")
        self._clear_selection()

    def _apply_text_note(self):
        if not self._selected_rects or not self.pdf_filepath:
            return
        clean_text = self._clean_text(self._selected_text)
        if not clean_text:
            return
        note, ok = QInputDialog.getMultiLineText(self, "添加文本注释", "注释内容：", "")
        if not ok:
            return
        clean_note = str(note or "").strip()
        if not clean_note:
            QMessageBox.information(self, "文本注释", "注释内容不能为空。")
            return
        note_color = (0.35, 0.7, 1.0)
        if self._selected_rects and isinstance(self._selected_rects[0], tuple):
            rects_by_page = {}
            for page_i, rect in self._selected_rects:
                rects_by_page.setdefault(int(page_i), []).append(rect)
            for page_i, rects in rects_by_page.items():
                self.annotation_db.add_annotation(
                    file_path=self.pdf_filepath,
                    page_num=page_i,
                    ann_type="note",
                    color=note_color,
                    rects=rects,
                    text=clean_text,
                    note=clean_note,
                )
        else:
            self.annotation_db.add_annotation(
                file_path=self.pdf_filepath,
                page_num=self._current_page,
                ann_type="note",
                color=note_color,
                rects=self._selected_rects,
                text=clean_text,
                note=clean_note,
            )
        self._load_page_annotations()
        self._clear_selection()

    def _get_page_info_cached(self, page_index: int, cache: dict) -> dict | None:
        """paintEvent 内页面信息缓存，避免同页重复计算。"""
        if page_index in cache:
            return cache[page_index]
        info = self._get_page_info_for_page(page_index)
        cache[page_index] = info
        return info

    def _group_annotations_by_page(self) -> dict[int, list]:
        """将标注按页码分组，返回 {page_num: [ann, ...]}。"""
        groups: dict[int, list] = {}
        for ann in self._page_annotations:
            p = ann.get('page_num', self._current_page)
            groups.setdefault(p, []).append(ann)
        return groups

    def _draw_annotations_for_page(self, painter, page_anns: list, page_info: dict, viewport_rect):
        """绘制单页的全部标注（复用 page_info 批量变换坐标）。"""
        # 按类型分组，减少 setBrush/setPen 切换次数
        highlights = []
        notes = []
        underlines = []
        for ann in page_anns:
            ann_type = str(ann.get('type', '') or '').strip().lower()
            if ann_type == 'highlight':
                highlights.append(ann)
            elif ann_type == 'note':
                notes.append(ann)
            else:
                underlines.append(ann)

        # 高亮（填充）
        if highlights:
            painter.setPen(Qt.PenStyle.NoPen)
            for ann in highlights:
                color = ann['color']
                q_color = QColor(int(color[0]*255), int(color[1]*255), int(color[2]*255), 100)
                painter.setBrush(QBrush(q_color))
                for sr in self._pdf_rects_to_screen(page_info, ann.get('rects', [])):
                    if viewport_rect.intersects(sr.toRect()):
                        painter.drawRect(sr)

        # 文本注释（虚线边框）
        if notes:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(96, 165, 250, 210), 1.5, Qt.PenStyle.DashLine))
            for ann in notes:
                for sr in self._pdf_rects_to_screen(page_info, ann.get('rects', [])):
                    if viewport_rect.intersects(sr.toRect()):
                        y = int(sr.bottom()) + 4
                        painter.drawLine(int(sr.left()), y, int(sr.right()), y)

        # 下划线
        if underlines:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for ann in underlines:
                color = ann['color']
                q_color = QColor(int(color[0]*255), int(color[1]*255), int(color[2]*255), 200)
                painter.setPen(QPen(q_color, 2))
                for sr in self._pdf_rects_to_screen(page_info, ann.get('rects', [])):
                    if viewport_rect.intersects(sr.toRect()):
                        painter.drawLine(int(sr.left()), int(sr.bottom()), int(sr.right()), int(sr.bottom()))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        viewport_rect = self.rect()
        is_multipage = self._is_multipage_mode()

        # 页面信息缓存（本次 paintEvent 内复用）
        pi_cache: dict[int, dict | None] = {}

        # ── 1. 绘制已保存的标注（按页分组 + 批量坐标变换） ──
        if self._page_annotations:
            if is_multipage:
                # 连续模式：按页分组，跳过不可见页
                visible_set = set(self._cached_visible_pages)
                grouped = self._group_annotations_by_page()
                for page_num in sorted(grouped.keys()):
                    if page_num not in visible_set:
                        continue
                    page_info = self._get_page_info_cached(page_num, pi_cache)
                    if not page_info:
                        continue
                    self._draw_annotations_for_page(painter, grouped[page_num], page_info, viewport_rect)
            else:
                # 单页模式：直接用当前页 page_info 批量绘制
                page_info = self._get_page_info_cached(self._current_page, pi_cache)
                if page_info:
                    self._draw_annotations_for_page(painter, self._page_annotations, page_info, viewport_rect)

        # ── 2. 调试模式 ──
        if self.DEBUG_MODE:
            painter.setPen(QPen(QColor(255, 0, 0, 100), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for block in self._get_text_blocks():
                rect = self._pdf_to_screen(block["rect"])
                if rect and viewport_rect.intersects(rect.toRect()):
                    painter.drawRect(rect)

        # ── 3. 临时引导学习标记 ──
        temp_mark = self._temporary_focus_mark if isinstance(self._temporary_focus_mark, dict) else None
        if temp_mark is not None:
            try:
                temp_page = int(temp_mark.get("page_index", -1))
            except Exception:
                temp_page = -1
            temp_visible = temp_page in set(self._cached_visible_pages) if is_multipage else temp_page == self._current_page
            if temp_visible:
                temp_color = temp_mark.get("color")
                if not isinstance(temp_color, QColor):
                    temp_color = QColor(0, 188, 212, 230)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(temp_color, 3))
                page_info = self._get_page_info_cached(temp_page, pi_cache)
                if page_info:
                    for sr in self._pdf_rects_to_screen(page_info, [r for r in (temp_mark.get("rects") or []) if isinstance(r, fitz.Rect)]):
                        y = int(sr.bottom()) + 1
                        painter.drawLine(int(sr.left()), y, int(sr.right()), y)

        # ── 4. 选中区域 ──
        if self._selected_rects:
            painter.setBrush(QBrush(self._selection_color))
            painter.setPen(Qt.PenStyle.NoPen)
            for item in self._selected_rects:
                if isinstance(item, tuple) and len(item) == 2:
                    page_i, pdf_rect = item
                    page_info = self._get_page_info_cached(int(page_i), pi_cache)
                    if page_info:
                        sr = self._pdf_rects_to_screen(page_info, [pdf_rect])
                        if sr:
                            painter.drawRect(sr[0])
                else:
                    screen_rect = self._pdf_to_screen(item)
                    if screen_rect:
                        painter.drawRect(screen_rect)

        # ── 5. PDF FreeText 文本框 ──
        for textbox in self._pdf_textbox_annotations:
            pdf_rect = textbox.get("rect")
            if not isinstance(pdf_rect, fitz.Rect):
                continue
            try:
                textbox_page = int(textbox.get("page_index", self._current_page) or self._current_page)
            except Exception:
                textbox_page = self._current_page
            page_info = self._get_page_info_cached(textbox_page, pi_cache)
            sr_list = self._pdf_rects_to_screen(page_info, [pdf_rect]) if page_info else []
            screen_rect = sr_list[0] if sr_list else None
            if not screen_rect:
                continue
            if not viewport_rect.intersects(screen_rect.toRect()):
                continue
            draw_rect = self._pdf_textbox_draw_rect(textbox, screen_rect)
            if not draw_rect:
                continue
            controls = self._pdf_textbox_control_rects(textbox, screen_rect)
            hidden = self._is_pdf_textbox_hidden(textbox)
            expanded = self._is_pdf_textbox_expanded(textbox)

            if hidden:
                icon_rect = controls.get("toggle_hidden")
                if not icon_rect:
                    icon_rect = QRectF(float(screen_rect.left()) + 3, float(screen_rect.top()) + 3, 22, 22)
                is_active = (
                    int(textbox.get("annot_xref", 0) or 0) == int(self._active_pdf_textbox_xref or 0)
                    and textbox_page == int(self._active_pdf_textbox_page or -1)
                )
                accent = QColor(37, 99, 235, 245) if is_active else QColor(255, 107, 0, 245)
                painter.setBrush(QBrush(QColor(255, 255, 255, 232)))
                painter.setPen(QPen(accent, 1.4))
                painter.drawRoundedRect(icon_rect, 6, 6)
                font = painter.font()
                font.setBold(True)
                font.setPointSizeF(11.0)
                painter.setFont(font)
                painter.setPen(QPen(accent, 1))
                painter.drawText(icon_rect, int(Qt.AlignmentFlag.AlignCenter), "↕")
                continue

            try:
                textbox_opacity = float(textbox.get("opacity", 1.0))
            except Exception:
                textbox_opacity = 1.0
            if textbox_opacity < 0:
                textbox_opacity = 1.0
            textbox_alpha = int(max(0.0, min(1.0, textbox_opacity)) * 255)
            fill_qcolor = self._pdf_color_to_qcolor(
                textbox.get("fill_color"), QColor(255, 252, 224), alpha=textbox_alpha
            )
            border_qcolor = self._pdf_color_to_qcolor(
                textbox.get("border_color"), QColor(255, 107, 0), alpha=245
            )
            text_qcolor = self._pdf_color_to_qcolor(
                textbox.get("text_color"), QColor(17, 24, 39), alpha=255
            )

            painter.setBrush(QBrush(fill_qcolor))
            painter.setPen(QPen(border_qcolor, 2))
            painter.drawRoundedRect(draw_rect, 6, 6)

            control_font = painter.font()
            control_font.setPointSizeF(10.0)
            control_font.setBold(True)
            painter.setFont(control_font)
            for name, control_rect in controls.items():
                fg = QColor(37, 99, 235, 245) if name == "expand" and expanded else QColor(31, 41, 55, 245)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setPen(QPen(fg, 1))
                painter.drawText(
                    control_rect,
                    int(Qt.AlignmentFlag.AlignCenter),
                    "⇋" if name == "toggle_hidden" else "+",
                )

            font = painter.font()
            font.setBold(False)
            try:
                font.setPointSizeF(max(9.0, float(textbox.get("font_size", 12.0))))
            except Exception:
                font.setPointSizeF(12.0)
            painter.setFont(font)
            painter.setPen(QPen(text_qcolor, 1))
            text_rect = self._pdf_textbox_text_rect(draw_rect, controls)
            flags = int(Qt.AlignmentFlag.AlignLeft) | int(Qt.AlignmentFlag.AlignTop) | int(Qt.TextFlag.TextWordWrap)
            painter.drawText(text_rect, flags, str(textbox.get("text", "") or ""))

        # ── 6. 活动文本框选中框 ──
        active_textbox = self._get_active_pdf_textbox()
        if active_textbox is not None:
            pdf_rect = active_textbox.get("rect")
            if isinstance(pdf_rect, fitz.Rect):
                try:
                    active_page = int(active_textbox.get("page_index", self._current_page) or self._current_page)
                except Exception:
                    active_page = self._current_page
                page_info = self._get_page_info_cached(active_page, pi_cache)
                sr_list = self._pdf_rects_to_screen(page_info, [pdf_rect]) if page_info else []
                screen_rect = sr_list[0] if sr_list else None
                if screen_rect:
                    draw_rect = self._pdf_textbox_draw_rect(active_textbox, screen_rect) or QRectF(screen_rect)
                    if self._is_pdf_textbox_hidden(active_textbox):
                        draw_rect = (self._pdf_textbox_control_rects(active_textbox, screen_rect).get("toggle_hidden") or draw_rect)
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.setPen(QPen(QColor(37, 99, 235, 220), 2, Qt.PenStyle.DashLine))
                    painter.drawRoundedRect(draw_rect, 6, 6)
                    if not self._is_pdf_textbox_hidden(active_textbox) and not self._is_pdf_textbox_expanded(active_textbox):
                        painter.setBrush(QBrush(QColor(37, 99, 235, 235)))
                        painter.setPen(Qt.PenStyle.NoPen)
                        for handle_center in (
                            QPointF(screen_rect.left(), screen_rect.top()),
                            QPointF(screen_rect.right(), screen_rect.top()),
                            QPointF(screen_rect.left(), screen_rect.bottom()),
                            QPointF(screen_rect.right(), screen_rect.bottom()),
                        ):
                            painter.drawRect(
                                QRectF(handle_center.x() - 4, handle_center.y() - 4, 8, 8)
                            )

        # ── 7. 搜索高亮（连续模式：所有可见页；单页模式：当前页） ──
        if self._search_highlights:
            pages_to_draw = self._cached_visible_pages if is_multipage else [self._current_page]
            painter.setBrush(QBrush(self._search_highlight_color))
            painter.setPen(Qt.PenStyle.NoPen)
            for hl_page in pages_to_draw:
                if hl_page not in self._search_highlights:
                    continue
                page_info = self._get_page_info_cached(hl_page, pi_cache)
                if not page_info:
                    continue
                for sr in self._pdf_rects_to_screen(page_info, self._search_highlights.get(hl_page, [])):
                    if viewport_rect.intersects(sr.toRect()):
                        painter.drawRect(sr)

        # ── 8. 注意力聚焦线 ──
        if self._focus_line_enabled and self._focus_line_anchor is not None:
            page_i, _, _ = self._focus_line_anchor
            lines = self._get_focus_line_lines(int(page_i))
            if lines:
                idx = min(max(0, int(self._focus_line_line_index)), len(lines) - 1)
                is_line_by_line = self.get_focus_line_algorithm() == "line_by_line"

                # 非所在行：限制最多显示 N 条，超过隐藏。
                if not is_line_by_line:
                    painter.setPen(QPen(self._focus_line_non_current_color, 2))
                    for idx_done in self._get_visible_non_current_line_indices(
                        len(lines), idx, self._focus_line_completed_lines
                    ):
                        if idx_done < 0 or idx_done >= len(lines):
                            continue
                        ln = lines[idx_done]
                        p0 = self._pdf_point_to_screen(int(page_i), float(ln["x0"]), float(ln["y1"]))
                        p1 = self._pdf_point_to_screen(int(page_i), float(ln["x1"]), float(ln["y1"]))
                        if p0 and p1:
                            painter.drawLine(int(p0.x()), int(p0.y()), int(p1.x()), int(p1.y()))

                # 当前所在行：始终使用当前行颜色绘制。
                painter.setPen(QPen(self._focus_line_current_color, 2))
                if 0 <= idx < len(lines):
                    ln = lines[idx]
                    line_len = max(0.0, float(ln["x1"] - ln["x0"]))
                    cur_len = min(line_len, max(self._focus_line_min_length, self._focus_line_length))
                    if cur_len > 0.1:
                        x0 = float(ln["x0"])
                        x1 = float(ln["x0"] + cur_len)
                        p0 = self._pdf_point_to_screen(int(page_i), x0, float(ln["y1"]))
                        p1 = self._pdf_point_to_screen(int(page_i), x1, float(ln["y1"]))
                        if p0 and p1:
                            painter.drawLine(int(p0.x()), int(p0.y()), int(p1.x()), int(p1.y()))

        painter.end()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self. update()

    def _filter_shadow_lines(self, chars_data):
        """
        清洗重叠的幽灵行/阴影行/装饰行。
        针对案例：Line #0(正文) 和 Line #1(点号装饰) 高度重叠。
        """
        if not chars_data:
            return []

        # 标记需要删除的行索引
        indices_to_remove = set()
        n = len(chars_data)

        import re
        # 定义"垃圾内容"正则：全是由点、中点、空格、横线组成的行
        junk_pattern = re.compile(r'^[\s\.\·\…\-\_]+$')

        for i in range(n):
            if i in indices_to_remove: continue

            line_a = chars_data[i]
            rect_a = line_a["line_rect"]
            # 获取行A的文本内容和平均字号
            text_a = "".join([c["char"] for c in line_a["chars"]])
            if not line_a["chars"]: continue
            size_a = sum([c["rect"].height for c in line_a["chars"]]) / len(line_a["chars"])

            for j in range(i + 1, n):
                if j in indices_to_remove: continue

                line_b = chars_data[j]
                rect_b = line_b["line_rect"]

                # === 1. 检查几何重叠 ===
                # 计算垂直方向的交集 (Intersection over Union - Vertical)
                inter_top = max(rect_a.y0, rect_b.y0)
                inter_bottom = min(rect_a.y1, rect_b.y1)

                if inter_top >= inter_bottom:
                    continue  # 无垂直重叠

                overlap_h = inter_bottom - inter_top
                height_a = rect_a.height
                height_b = rect_b.height

                # 如果重叠高度超过较小行的 70%，视为物理行冲突
                if overlap_h < min(height_a, height_b) * 0.7:
                    continue

                # === 2. 内容 PK 环节 ===
                text_b = "".join([c["char"] for c in line_b["chars"]])
                if not line_b["chars"]: continue
                size_b = sum([c["rect"].height for c in line_b["chars"]]) / len(line_b["chars"])

                # 判据 A: 垃圾内容检测 (直接判死刑)
                is_junk_a = bool(junk_pattern.match(text_a))
                is_junk_b = bool(junk_pattern.match(text_b))

                loser = None

                if is_junk_a and not is_junk_b:
                    loser = i
                elif is_junk_b and not is_junk_a:
                    loser = j
                elif is_junk_a and is_junk_b:
                    # 都是垃圾，谁字号小谁死（通常小的是装饰）
                    loser = i if size_a < size_b else j
                else:
                    # 都是正文，比字号 (字号大的通常是标题/正文，小的可能是注音或重影)
                    # 只有当字号差异明显时(>20%)才剔除，防止剔除同字号的紧凑排版
                    if size_a > size_b * 1.2:
                        loser = j
                    elif size_b > size_a * 1.2:
                        loser = i
                    # 如果包含关系明显 (一行完全包含另一行)，剔除被包含的短行
                    elif rect_a.contains(rect_b):
                        loser = j
                    elif rect_b.contains(rect_a):
                        loser = i

                if loser is not None:
                    indices_to_remove.add(loser)
                    # 如果 i 被删了，就不用拿 i 去和其他人比了
                    if loser == i: break

                    # 返回清洗后的列表
        return [line for k, line in enumerate(chars_data) if k not in indices_to_remove]

    def export_annotations_for_training(self):
        """导出标注数据用于模型训练"""
        if not self. pdf_filepath:
            return None
        return self.annotation_db.get_all_annotations(self. pdf_filepath)
