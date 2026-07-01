import os

from PySide6.QtWidgets import (QWidget, QVBoxLayout, QTabWidget, QTabBar, QTreeWidget,
                               QTreeWidgetItem,
                               QMenu, QInputDialog, QMessageBox, QLineEdit,
                               QHBoxLayout, QLabel, QPushButton, QToolButton, QAbstractItemView,
                               QSizePolicy)
from PySide6.QtCore import Qt, Signal, QSize
from PySide6.QtGui import QAction, QIcon
import fitz
from slicead.infrastructure.mupdf_logging import configure_mupdf_logging
from slicead.resources.paths import get_resource_path
from slicead.ui.i18n import apply_i18n_to_widget

configure_mupdf_logging()


BOOKMARK_ROLE_KIND = Qt.ItemDataRole.UserRole + 10
BOOKMARK_ROLE_TITLE = Qt.ItemDataRole.UserRole + 11
BOOKMARK_KIND_COLLECTION = "collection"
BOOKMARK_KIND_ITEM = "bookmark"
DEFAULT_BOOKMARK_COLLECTION = "未分类"


class FullWidthTabBar(QTabBar):
    def sizeHint(self):
        size = super().sizeHint()
        parent = self.parentWidget()
        if parent:
            size.setWidth(max(size.width(), parent.width()))
        return size

    def tabSizeHint(self, index):
        size = super().tabSizeHint(index)
        toggle_width = 26
        parent = self.parentWidget()
        toggle_index = -1
        if parent:
            if hasattr(parent, "_toggle_tab_index"):
                toggle_index = int(getattr(parent, "_toggle_tab_index", -1))
            else:
                grand_parent = parent.parentWidget()
                if grand_parent and hasattr(grand_parent, "_toggle_tab_index"):
                    toggle_index = int(getattr(grand_parent, "_toggle_tab_index", -1))

        # 收展专用 tab 固定窄宽
        if index == toggle_index:
            size.setWidth(toggle_width)
            return size

        total_count = self.count()
        normal_count = total_count - (1 if 0 <= toggle_index < total_count else 0)
        if normal_count <= 0:
            return size

        available = max(0, self.width() - toggle_width)
        base_width = available // normal_count
        remainder = available % normal_count

        # 按索引顺序给前 remainder 个普通 tab 分配 1px 余数，确保总宽度填满
        normal_order = 0
        for i in range(total_count):
            if i == toggle_index:
                continue
            if i == index:
                extra = 1 if normal_order < remainder else 0
                size.setWidth(base_width + extra)
                break
            normal_order += 1
        return size


class BookmarkTreeWidget(QTreeWidget):
    def __init__(self, parent=None, drop_callback=None):
        super().__init__(parent)
        self._drop_callback = drop_callback

    def dropEvent(self, event):
        dragged_item = self.currentItem()
        if not dragged_item or dragged_item.data(0, BOOKMARK_ROLE_KIND) != BOOKMARK_KIND_ITEM:
            event.ignore()
            return

        target_item = self.itemAt(event.position().toPoint())
        if target_item and target_item.data(0, BOOKMARK_ROLE_KIND) == BOOKMARK_KIND_ITEM:
            target_item = target_item.parent()

        if not target_item or target_item.data(0, BOOKMARK_ROLE_KIND) != BOOKMARK_KIND_COLLECTION:
            event.ignore()
            return

        source_parent = dragged_item.parent()
        if not source_parent:
            event.ignore()
            return

        if source_parent is target_item:
            event.acceptProposedAction()
            return

        source_parent.removeChild(dragged_item)
        target_item.addChild(dragged_item)
        target_item.setExpanded(True)
        self.setCurrentItem(dragged_item)

        if callable(self._drop_callback):
            self._drop_callback()
        event.acceptProposedAction()

    def minimumSizeHint(self):
        size = super().minimumSizeHint()
        parent = self.parentWidget()
        if parent:
            size.setWidth(max(size.width(), parent.width()))
        return size

class ViewerSidebar(QWidget):
    """
    阅读器侧边栏：管理目录 (TOC) 和书签 (Bookmarks)。
    """
    # 信号：请求跳转页面 (page_index)
    jump_requested = Signal(int)
    anchor_jump_requested = Signal(str)
    # 信号：请求打开设置
    settings_requested = Signal()
    # 信号：请求执行检索 (query)
    search_requested = Signal(str)
    # 信号：请求切换侧边栏收展
    toggle_requested = Signal()
    
    def __init__(self, parent=None, repository=None):
        super().__init__(parent)
        self.repository = repository
        self.current_pdf_path = None
        self.current_document_format = "pdf"
        self._epub_bookmarks = []
        self._is_toc_connected = False
        self._is_bookmark_connected = False
        self._toc_level1_ranges = []
        self._toc_action_mode = "collapse"
        self._suspend_toc_expand_persist = False
        self._toc_collapse_icon = QIcon(self._asset_path("listshousuo.svg"))
        self._toc_expand_icon = QIcon(self._asset_path("listzhankai.svg"))
        
        self.setup_ui()
        
    def setup_ui(self):
        self.setObjectName("SidebarContainer")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        
        # 使用 QTabWidget 但进行深度样式定制，使其看起来更像 Segment Control
        self.tabs = QTabWidget(self)
        self.tabs.setObjectName("SidebarTabs")
        tab_bar = FullWidthTabBar(self.tabs)
        tab_bar.setObjectName("SidebarTabBar")
        self.tabs.setTabBar(tab_bar)
        self._tab_bar = tab_bar
        tab_bar.setExpanding(False)
        tab_bar.setUsesScrollButtons(True)
        tab_bar.setElideMode(Qt.TextElideMode.ElideNone)
        tab_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        
        # 配合全局 Theme，这里先设置一个基础样式，防止完全无样式时的丑陋
        # 注意：这里我们使用 QSS 把 TabBar 下移或者改变样式
        # 对于现代感，我们可以移除 TabBar 的边框，并让选中的标签有底边框
        style_settings = None
        if self.repository:
            style_settings = self.repository.get_style_settings()
        
        bg_col = style_settings.background_color if style_settings else "#1e2127"
        pri_col = style_settings.primary_color if style_settings else "#4f86f7"
        txt_col = style_settings.text_color if style_settings else "#d1d5db"
        sec_col = style_settings.secondary_color if style_settings else "#2b2d31"

        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            QWidget#SidebarContainer {{
                background: {bg_col};
                border: none;
                margin: 0px;
                padding: 0px;
            }}
        """)
        
        self.tabs.setStyleSheet(f"""
            QTabWidget#SidebarTabs {{ background: {bg_col}; border: none; margin: 0px; padding: 0px; font-size: 10pt; }}
            QTabWidget::pane {{ border: none; background: {bg_col}; padding: 0px; margin: 0px; }}
            QTabWidget::tab-bar {{ alignment: left; }}
            QTabBar {{ background: {bg_col}; }}
            QTabBar#SidebarTabBar {{ border-radius: 0px; padding: 0px 6px; margin: 0px; }}
            QTabBar::tab {{ 
                background: transparent;
                color: #8a919f;
                padding: 7px 14px;
                margin: 0px 6px 0px 0px;
                border: none;
                border-bottom: 2px solid transparent;
                font-size: 12px; font-weight: 600;
                border-radius: 6px;
            }}
            QTabBar::tab:hover {{
                color: {txt_col};
                background: rgba(255,255,255,0.06);
            }}
            QTabBar::tab:selected {{ 
                color: {txt_col};
                background: rgba(255,255,255,0.08);
                border-bottom: 2px solid {pri_col};
            }}
            QTabBar::tab:last {{
                padding: 2px 4px;
                margin: 0px;
            }}
            QTabBar::tab:last:selected {{
            }}
            
            QTreeWidget, QListWidget {{ background: {bg_col}; border: none; outline: none; font-size: 10pt; margin: 0px; }}
            QTreeWidget::item, QListWidget::item {{ padding: 6px; border-radius: 4px; }}
            QTreeWidget::item:selected, QListWidget::item:selected {{ background: rgba(255,255,255,0.08); color: {pri_col}; }}
            QTreeWidget::item:hover, QListWidget::item:hover {{ background: rgba(255,255,255,0.06); }}

            #SidebarTocTree::item {{
                padding: 6px 10px 6px 10px;
                border-left: none;
            }}
            #SidebarTocTree::item:selected {{
                padding: 6px 10px 6px 10px;
                border-left: none;
            }}
            #SidebarTocTree::item:hover {{
                padding: 6px 10px 6px 10px;
                border-left: none;
            }}
        """)

        layout.addWidget(self.tabs)

        # 向后兼容旧属性名，避免其他调用点失效（不再作为实际点击入口）。
        self.btn_toc_toggle_all = None

        # --- 目录 ---
        self.toc_tree = QTreeWidget()
        self.toc_tree.setObjectName("SidebarTocTree")
        self.toc_tree.setContentsMargins(0, 0, 0, 0)
        self.toc_tree.setHeaderHidden(True)
        toc_container = QWidget()
        toc_layout = QVBoxLayout(toc_container)
        toc_layout.setContentsMargins(0, 0, 0, 0)
        toc_layout.setSpacing(6)
        toc_layout.addWidget(self.toc_tree)
        self.toc_tab = toc_container
        self.tabs.addTab(self.toc_tab, "目录")
        
        # --- 书签 ---
        self.bookmark_list = BookmarkTreeWidget(drop_callback=self._on_bookmark_tree_drop_completed)
        self.bookmark_list.setObjectName("SidebarBookmarkList")
        self.bookmark_list.setHeaderHidden(True)
        self.bookmark_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.bookmark_list.customContextMenuRequested.connect(self.show_bookmark_context_menu)
        self.bookmark_list.setDragEnabled(True)
        self.bookmark_list.setAcceptDrops(True)
        self.bookmark_list.setDropIndicatorShown(True)
        self.bookmark_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        bookmark_container = QWidget()
        bookmark_layout = QVBoxLayout(bookmark_container)
        bookmark_layout.setContentsMargins(0, 0, 0, 0)
        bookmark_layout.setSpacing(0)
        bookmark_layout.addWidget(self.bookmark_list)
        self.bookmark_tab = bookmark_container
        self.tabs.addTab(self.bookmark_tab, "书签")

        # --- 检索 ---
        self.search_tab = QWidget()
        self.search_tab.setObjectName("SidebarSearchTab")
        search_layout = QVBoxLayout(self.search_tab)
        search_layout.setContentsMargins(12, 10, 12, 10)
        search_layout.setSpacing(8)

        search_row = QHBoxLayout()
        search_row.setSpacing(6)

        self.search_input = QLineEdit()
        self.search_input.setObjectName("SidebarSearchInput")
        self.search_input.setPlaceholderText("输入关键词，回车搜索")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.returnPressed.connect(self._emit_search_request)

        self.search_reset_button = QToolButton()
        self.search_reset_button.setObjectName("SidebarSearchResetButton")
        self.search_reset_button.setText("↺")
        self.search_reset_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.search_reset_button.clicked.connect(self._reset_search_request)

        self.search_button = QPushButton("搜索")
        self.search_button.setObjectName("SidebarSearchButton")
        self.search_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.search_button.clicked.connect(self._emit_search_request)

        search_row.addWidget(self.search_input, 1)
        search_row.addWidget(self.search_reset_button, 0)
        search_row.addWidget(self.search_button, 0)

        self.search_status = QLabel("输入关键词开始检索")
        self.search_status.setObjectName("SidebarSearchStatus")
        self.search_status.setProperty("class", "text-secondary")

        self.search_results = QTreeWidget()
        self.search_results.setObjectName("SidebarSearchResults")
        self.search_results.setHeaderHidden(True)
        self.search_results.itemClicked.connect(self._on_search_item_clicked)

        search_layout.addLayout(search_row)
        search_layout.addWidget(self.search_status)
        search_layout.addWidget(self.search_results, 1)

        self.tabs.addTab(self.search_tab, "检索")
        self._toggle_tab = QWidget()
        self._toggle_tab_index = self.tabs.addTab(self._toggle_tab, "")
        self._toggle_restore_in_progress = False
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.tabs.tabBar().tabBarClicked.connect(self._on_tab_bar_clicked)

        self.toc_tree.itemExpanded.connect(self._on_toc_item_expand_changed)
        self.toc_tree.itemCollapsed.connect(self._on_toc_item_expand_changed)
        
        # --- 底部区域：默认放设置按钮，支持被阅读页替换为翻页/缩放组件 ---
        self.bottom_container = QWidget(self)
        self.bottom_container.setObjectName("SidebarBottomContainer")
        self.bottom_layout = QHBoxLayout(self.bottom_container)
        self.bottom_layout.setContentsMargins(8, 8, 8, 8)
        self.bottom_layout.setSpacing(0)

        self.btn_settings = QPushButton("⚙ 设置")
        self.btn_settings.setObjectName("SidebarSettingsButton")
        self.btn_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        # 仿照书架页样式或保持简洁
        self.btn_settings.setStyleSheet(f"""
            QPushButton {{
                text-align: left;
                padding: 12px 20px;
                background-color: transparent;
                color: {txt_col};
                border: none;
                border-top: 1px solid #2c313a;
                font-weight: bold;
                font-size: 10pt;
            }}
            QPushButton:hover {{
                background-color: #2c313a;
                color: #ffffff;
            }}
        """)
        self.btn_settings.clicked.connect(self.settings_requested.emit)
        self.bottom_layout.addWidget(self.btn_settings)
        self._bottom_custom_widget = None

        layout.addWidget(self.bottom_container)

        # 初始状态
        self._collapsed = False
        self._last_active_tab = self.tabs.currentIndex()
        self._set_toc_toggle_mode("collapse")
        self._apply_collapsed_state()
        self.clear_search_results()
        self._sync_tab_toggle_mode_with_view()

    def set_collapsed(self, collapsed: bool):
        self._collapsed = bool(collapsed)
        self._apply_collapsed_state()

    def _apply_collapsed_state(self):
        if self._collapsed:
            self.tabs.setVisible(False)
            self.bottom_container.setVisible(False)
            min_w = 32
            if hasattr(self, "_tab_bar"):
                try:
                    min_w = max(min_w, int(self._tab_bar.sizeHint().width()))
                except Exception:
                    pass
            self.setMinimumWidth(min_w)
            self.setMaximumWidth(min_w)
        else:
            self.tabs.setVisible(True)
            self.bottom_container.setVisible(True)
            if hasattr(self, "_last_active_tab"):
                try:
                    self.tabs.setCurrentIndex(self._last_active_tab)
                except Exception:
                    pass
            min_w = 180
            if hasattr(self, "_tab_bar"):
                try:
                    min_w = max(min_w, int(self._tab_bar.sizeHint().width()))
                except Exception:
                    pass
            self.setMinimumWidth(min_w)
            self.setMaximumWidth(16777215)

    def set_bottom_widget(self, widget: QWidget | None):
        current_widget = getattr(self, "_bottom_custom_widget", None)
        if current_widget is not None:
            self.bottom_layout.removeWidget(current_widget)
            current_widget.setParent(None)
            self._bottom_custom_widget = None

        if widget is None:
            self.btn_settings.setVisible(True)
            return

        self.btn_settings.setVisible(False)
        widget.setParent(self.bottom_container)
        self.bottom_layout.addWidget(widget)
        self._bottom_custom_widget = widget

    def resizeEvent(self, event):
        super().resizeEvent(event)

    def _update_edge_toggle_button_position(self):
        return

    def _asset_path(self, filename: str) -> str:
        return get_resource_path(f"assets/{filename}")

    def _set_toc_toggle_mode(self, mode: str):
        if mode not in {"collapse", "expand"}:
            raise ValueError(f"Unsupported TOC toggle mode: {mode}")
        self._toc_action_mode = mode
        if not hasattr(self, "tabs") or not hasattr(self, "_toggle_tab_index"):
            return
        tab_bar = self.tabs.tabBar()
        if mode == "collapse":
            tab_bar.setTabIcon(self._toggle_tab_index, self._toc_collapse_icon)
            tab_bar.setTabToolTip(self._toggle_tab_index, "收起当前页")
        else:
            tab_bar.setTabIcon(self._toggle_tab_index, self._toc_expand_icon)
            tab_bar.setTabToolTip(self._toggle_tab_index, "展开当前页")
        tab_bar.updateGeometry()
        tab_bar.update()

    def _current_tab_widget(self):
        if not hasattr(self, "tabs"):
            return None
        current_index = self.tabs.currentIndex()
        if hasattr(self, "_toggle_tab_index") and current_index == self._toggle_tab_index:
            if hasattr(self, "_last_active_tab") and self._last_active_tab >= 0:
                return self.tabs.widget(self._last_active_tab)
        return self.tabs.currentWidget()

    def _restore_last_active_tab(self):
        if not hasattr(self, "tabs") or not hasattr(self, "_last_active_tab"):
            return
        target_index = self._last_active_tab
        if target_index < 0 or target_index == getattr(self, "_toggle_tab_index", -1):
            target_index = self.tabs.indexOf(self.toc_tab) if hasattr(self, "toc_tab") else 0
        if target_index < 0:
            return
        if self.tabs.currentIndex() == target_index:
            return
        self._toggle_restore_in_progress = True
        try:
            self.tabs.setCurrentIndex(target_index)
        finally:
            self._toggle_restore_in_progress = False

    def _on_tab_bar_clicked(self, index: int):
        if not hasattr(self, "_toggle_tab_index") or index != self._toggle_tab_index:
            return
        self.on_tab_toggle_all_clicked()
        self._restore_last_active_tab()

    def on_tab_toggle_all_clicked(self):
        current_tab = self._current_tab_widget()
        if current_tab is self.toc_tab:
            self.on_toc_toggle_all_clicked()
            return

        if current_tab is self.bookmark_tab:
            if self._toc_action_mode == "collapse":
                self.bookmark_list.collapseAll()
            else:
                self.bookmark_list.expandAll()
            self._sync_tab_toggle_mode_with_view()
            return

        if current_tab is self.search_tab:
            if self._toc_action_mode == "collapse":
                self.search_results.collapseAll()
            else:
                self.search_results.expandAll()
            self._sync_tab_toggle_mode_with_view()

    def load_document(self, filepath, doc: "fitz.Document | None" = None):
        self._save_current_toc_expanded_state()
        self.current_pdf_path = filepath
        self.current_document_format = "pdf"
        self.load_toc(doc=doc)
        self.load_bookmarks()
        self.clear_search_results()
        self.bookmark_list.collapseAll()
        self.search_results.collapseAll()
        self._sync_tab_toggle_mode_with_view()

    def load_epub_document(self, filepath: str, toc_rows: list[dict], bookmarks: list[dict] | None = None):
        self._save_current_toc_expanded_state()
        self.current_pdf_path = filepath
        self.current_document_format = "epub"
        self._epub_bookmarks = list(bookmarks or [])
        self.toc_tree.clear()
        self.bookmark_list.clear()
        self.clear_search_results()
        self._toc_level1_ranges = []

        if self._is_toc_connected:
            try:
                self.toc_tree.itemClicked.disconnect(self.on_toc_item_clicked)
            except Exception:
                pass
            self._is_toc_connected = False
        if self._is_bookmark_connected:
            try:
                self.bookmark_list.itemClicked.disconnect(self.on_bookmark_clicked)
            except Exception:
                pass
            self._is_bookmark_connected = False

        parent_map = {0: self.toc_tree.invisibleRootItem()}
        for row in toc_rows or []:
            if not isinstance(row, dict):
                continue
            try:
                level = max(1, int(row.get("level", 1) or 1))
            except Exception:
                level = 1
            title = str(row.get("title", "") or "Chapter")
            chapter_href = str(row.get("chapter_href", "") or "")
            anchor = str(row.get("anchor", "") or "")
            location = str(row.get("location", "") or "")
            if not location:
                location = f"{chapter_href}#{anchor}" if anchor else chapter_href
            while level - 1 not in parent_map and level > 1:
                level -= 1
            parent = parent_map.get(level - 1, self.toc_tree.invisibleRootItem())
            tree_item = QTreeWidgetItem(parent, [title])
            tree_item.setData(0, Qt.ItemDataRole.UserRole, location)
            parent_map[level] = tree_item

        self.toc_tree.itemClicked.connect(self.on_toc_item_clicked)
        self._is_toc_connected = True
        self._load_epub_bookmarks()
        self.bookmark_list.itemClicked.connect(self.on_bookmark_clicked)
        self._is_bookmark_connected = True
        self.toc_tree.expandToDepth(0)
        self.bookmark_list.collapseAll()
        self.search_results.collapseAll()
        self._sync_tab_toggle_mode_with_view()

    def clear(self):
        self.toc_tree.clear()
        self.bookmark_list.clear()
        self.current_pdf_path = None
        self.current_document_format = "pdf"
        self.clear_search_results()
        self._toc_level1_ranges = []
        self._sync_tab_toggle_mode_with_view()

    # --- Search Logic ---

    def focus_search(self):
        if hasattr(self, "tabs"):
            idx = self.tabs.indexOf(self.search_tab)
            if idx >= 0:
                self.tabs.setCurrentIndex(idx)
        if hasattr(self, "search_input"):
            self.search_input.setFocus()
            self.search_input.selectAll()

    def _emit_search_request(self):
        if not hasattr(self, "search_input"):
            return
        query = self.search_input.text().strip()
        self.search_requested.emit(query)

    def _reset_search_request(self):
        if not hasattr(self, "search_input"):
            return
        self.search_input.clear()
        self.clear_search_results()
        self.search_requested.emit("")

    def _on_tab_changed(self, index: int):
        if not hasattr(self, "tabs") or not hasattr(self, "search_tab"):
            self._last_active_tab = index
            return

        if getattr(self, "_toggle_restore_in_progress", False):
            return

        if hasattr(self, "_toggle_tab_index") and index == self._toggle_tab_index:
            self._restore_last_active_tab()
            return

        search_index = self.tabs.indexOf(self.search_tab)
        if self._last_active_tab == search_index and index != search_index:
            self._reset_search_request()

        self._last_active_tab = index
        self._sync_tab_toggle_mode_with_view()

    def set_search_results(self, query: str, results: list[dict], total_matches: int = 0):
        self.search_results.clear()
        if not query:
            self._set_search_status("请输入检索关键词")
            return

        if not results:
            self._set_search_status("未找到匹配内容")
            return

        if getattr(self, "current_document_format", "pdf") == "epub":
            if total_matches > 0:
                self._set_search_status(f"找到 {total_matches} 条匹配，显示 {len(results)} 条")
            else:
                self._set_search_status(f"找到 {len(results)} 条结果")
            grouped = {}
            for entry in results:
                if not isinstance(entry, dict):
                    continue
                title = str(entry.get("chapter_title", "") or "EPUB")
                grouped.setdefault(title, []).append(entry)
            for title, items in grouped.items():
                parent = QTreeWidgetItem([f"{title} ({len(items)})"])
                parent.setData(0, Qt.ItemDataRole.UserRole, None)
                self.search_results.addTopLevelItem(parent)
                for entry in items:
                    snippet = str(entry.get("snippet", "") or "")
                    display = snippet or str(entry.get("location", "") or "结果")
                    child = QTreeWidgetItem([display])
                    child.setData(0, Qt.ItemDataRole.UserRole, str(entry.get("location", "") or ""))
                    parent.addChild(child)
            self.search_results.expandAll()
            self._apply_search_results_i18n()
            return

        if total_matches > 0:
            self._set_search_status(f"找到 {total_matches} 条匹配，涉及 {len(results)} 页")
        else:
            self._set_search_status(f"找到 {len(results)} 条结果")

        if self._toc_level1_ranges:
            grouped = {}
            for item in results:
                page_index = item.get("page_index", 0)
                page_num = page_index + 1
                title = self._find_level1_title(page_num) or "其他"
                grouped.setdefault(title, []).append(item)

            for title, items in grouped.items():
                parent = QTreeWidgetItem([f"{title} ({len(items)}页)"])
                parent.setData(0, Qt.ItemDataRole.UserRole, None)
                self.search_results.addTopLevelItem(parent)
                for entry in items:
                    page_index = entry.get("page_index", 0)
                    snippet = entry.get("snippet", "")
                    more_count = entry.get("more_count", 0)
                    page_total = more_count + 1
                    count_text = f"（{page_total}条）" if page_total > 1 else ""
                    display = f"第 {page_index + 1} 页 {count_text} · {snippet}" if snippet else f"第 {page_index + 1} 页 {count_text}".strip()
                    child = QTreeWidgetItem([display])
                    child.setData(0, Qt.ItemDataRole.UserRole, page_index)
                    parent.addChild(child)
            if total_matches > 20:
                self.search_results.collapseAll()
            else:
                self.search_results.expandAll()
        else:
            for item in results:
                page_index = item.get("page_index", 0)
                snippet = item.get("snippet", "")
                more_count = item.get("more_count", 0)
                page_total = more_count + 1
                count_text = f"（{page_total}条）" if page_total > 1 else ""
                display = f"第 {page_index + 1} 页 {count_text} · {snippet}" if snippet else f"第 {page_index + 1} 页 {count_text}".strip()
                list_item = QTreeWidgetItem([display])
                list_item.setData(0, Qt.ItemDataRole.UserRole, page_index)
                self.search_results.addTopLevelItem(list_item)
        self._apply_search_results_i18n()

    def show_search_message(self, message: str):
        self.search_results.clear()
        self._set_search_status(message)

    def clear_search_results(self):
        if hasattr(self, "search_results"):
            self.search_results.clear()
        if hasattr(self, "search_status"):
            self._set_search_status("输入关键词开始检索")

    def _set_search_status(self, message: str) -> None:
        self.search_status.setText(str(message or ""))
        apply_i18n_to_widget(self.search_status, self.repository)

    def _apply_search_results_i18n(self) -> None:
        apply_i18n_to_widget(self.search_results, self.repository)

    def _find_level1_title(self, page_num: int) -> str | None:
        for item in self._toc_level1_ranges:
            if item["start"] <= page_num <= item["end"]:
                return item["title"]
        return None

    def _on_search_item_clicked(self, item, column):
        page_num = item.data(0, Qt.ItemDataRole.UserRole)
        if page_num is not None:
            if isinstance(page_num, str):
                self.anchor_jump_requested.emit(page_num)
                return
            self.jump_requested.emit(page_num)

    def _iter_toc_items(self):
        stack = [self.toc_tree.topLevelItem(i) for i in range(self.toc_tree.topLevelItemCount())]
        while stack:
            item = stack.pop()
            if not item:
                continue
            yield item
            for i in range(item.childCount() - 1, -1, -1):
                stack.append(item.child(i))

    def count_expanded_children_under_root(self) -> int:
        expanded_count = 0
        for i in range(self.toc_tree.topLevelItemCount()):
            root_item = self.toc_tree.topLevelItem(i)
            if not root_item:
                continue
            for j in range(root_item.childCount()):
                child_item = root_item.child(j)
                if child_item and child_item.childCount() > 0 and child_item.isExpanded():
                    expanded_count += 1
        return expanded_count

    def on_toc_toggle_all_clicked(self):
        previous_suspend = self._suspend_toc_expand_persist
        self._suspend_toc_expand_persist = True
        try:
            if self._toc_action_mode == "collapse":
                self.toc_tree.collapseAll()
            else:
                self.toc_tree.expandAll()
        finally:
            self._suspend_toc_expand_persist = previous_suspend

        self._save_current_toc_expanded_state()
        self._sync_tab_toggle_mode_with_view()

    def _toc_item_key(self, item: QTreeWidgetItem) -> tuple[str, int] | None:
        if getattr(self, "current_document_format", "pdf") == "epub":
            return None
        title = (item.text(0) or "").strip()
        page_num = item.data(0, Qt.ItemDataRole.UserRole)
        if not title or page_num is None:
            return None
        try:
            return title, int(page_num)
        except Exception:
            return None

    def _snapshot_toc_expanded_state(self) -> set[tuple[str, int]]:
        expanded: set[tuple[str, int]] = set()
        for item in self._iter_toc_items():
            if item.childCount() <= 0 or not item.isExpanded():
                continue
            key = self._toc_item_key(item)
            if key:
                expanded.add(key)
        return expanded

    def _save_current_toc_expanded_state(self):
        if getattr(self, "current_document_format", "pdf") == "epub":
            return
        if not self.current_pdf_path or not self.repository:
            return
        snapshot = self._snapshot_toc_expanded_state()
        self.repository.save_toc_expanded_state(self.current_pdf_path, list(snapshot))

    def _restore_current_toc_expanded_state(self):
        if getattr(self, "current_document_format", "pdf") == "epub":
            return
        if not self.current_pdf_path or not self.repository:
            return
        target_state = set(self.repository.get_toc_expanded_state(self.current_pdf_path))
        previous_suspend = self._suspend_toc_expand_persist
        self._suspend_toc_expand_persist = True
        try:
            for item in self._iter_toc_items():
                if item.childCount() <= 0:
                    continue
                key = self._toc_item_key(item)
                item.setExpanded(bool(key and key in target_state))
        finally:
            self._suspend_toc_expand_persist = previous_suspend

    def _sync_toc_toggle_mode_with_view(self):
        self._sync_tab_toggle_mode_with_view()

    def _has_expanded_nodes(self, tree: QTreeWidget) -> tuple[bool, bool]:
        has_expandable = False
        has_expanded = False
        stack = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
        while stack:
            item = stack.pop()
            if not item:
                continue
            if item.childCount() > 0:
                has_expandable = True
                if item.isExpanded():
                    has_expanded = True
                    break
                for i in range(item.childCount() - 1, -1, -1):
                    stack.append(item.child(i))
        return has_expandable, has_expanded

    def _sync_tab_toggle_mode_with_view(self):
        current_tab = self._current_tab_widget()
        if current_tab is self.toc_tab:
            has_expandable, has_expanded = self._has_expanded_nodes(self.toc_tree)
        elif current_tab is self.bookmark_tab:
            has_expandable, has_expanded = self._has_expanded_nodes(self.bookmark_list)
        else:
            has_expandable, has_expanded = self._has_expanded_nodes(self.search_results)

        if has_expandable and has_expanded:
            self._set_toc_toggle_mode("collapse")
        else:
            self._set_toc_toggle_mode("expand")

    def _on_toc_item_expand_changed(self, _item: QTreeWidgetItem):
        if self._suspend_toc_expand_persist:
            return
        self._save_current_toc_expanded_state()
        self._sync_tab_toggle_mode_with_view()

    def _find_best_toc_item_for_page(self, page_num_1based: int):
        best_item = None
        best_page = -1
        for item in self._iter_toc_items():
            item_page = item.data(0, Qt.ItemDataRole.UserRole)
            if item_page is None:
                continue
            try:
                item_page = int(item_page)
            except Exception:
                continue
            if item_page <= page_num_1based and item_page >= best_page:
                best_page = item_page
                best_item = item
        return best_item

    def highlight_toc_for_page(self, page_index: int):
        if not hasattr(self, "toc_tree"):
            return
        if self.toc_tree.topLevelItemCount() == 0:
            return
        page_num_1based = int(page_index) + 1
        best_item = self._find_best_toc_item_for_page(page_num_1based)
        if best_item is None:
            return
        self.toc_tree.setCurrentItem(best_item)
        self.toc_tree.scrollToItem(best_item, QAbstractItemView.ScrollHint.PositionAtCenter)

    # --- TOC Logic ---

    def load_toc(self, doc: "fitz.Document | None" = None):
        if getattr(self, "current_document_format", "pdf") == "epub":
            return
        self.toc_tree.clear()
        if self._is_toc_connected:
            try:
                self.toc_tree.itemClicked.disconnect(self.on_toc_item_clicked)
            except: pass
            self._is_toc_connected = False
        self._toc_level1_ranges = []

        own_doc = None
        try:
            if doc is not None:
                _doc = doc
            else:
                own_doc = fitz.open(self.current_pdf_path)
                _doc = own_doc
            toc = _doc.get_toc()
            page_count = _doc.page_count

            if toc:
                parent_map = {0: self.toc_tree.invisibleRootItem()}
                for level, title, page_num in toc:
                    self.add_toc_item(parent_map, level, title, page_num)

                self.toc_tree.itemClicked.connect(self.on_toc_item_clicked)
                self._is_toc_connected = True
                self._toc_level1_ranges = self._build_level1_ranges(toc, page_count)
                self._restore_current_toc_expanded_state()
                self._sync_tab_toggle_mode_with_view()
            else:
                self._sync_tab_toggle_mode_with_view()
        except Exception as e:
            print(f"无法加载目录: {e}")
        finally:
            if own_doc is not None:
                own_doc.close()

    def add_toc_item(self, parent_map, level, title, page_num):
        # 容错处理：如果 level 跳级（例如直接从 1 跳到 3），回退到上一级
        if level - 1 not in parent_map:
            # 寻找最近的父级
            search_level = level - 1
            while search_level > 0 and search_level not in parent_map:
                search_level -= 1
            parent_item = parent_map.get(search_level, self.toc_tree.invisibleRootItem())
        else:
            parent_item = parent_map[level - 1]
            
        tree_item = QTreeWidgetItem(parent_item, [title])
        tree_item.setData(0, Qt.ItemDataRole.UserRole, page_num)
        parent_map[level] = tree_item

    def _build_level1_ranges(self, toc, page_count: int):
        level1 = []
        for level, title, page_num in toc:
            if level == 1:
                level1.append({"title": title, "start": page_num})

        if not level1:
            return []

        for idx, item in enumerate(level1):
            start = item["start"]
            if idx + 1 < len(level1):
                end = max(start, level1[idx + 1]["start"] - 1)
            else:
                end = max(start, page_count)
            item["end"] = end

        return level1

    def on_toc_item_clicked(self, item, column):
        page_num = item.data(0, Qt.ItemDataRole.UserRole)
        if getattr(self, "current_document_format", "pdf") == "epub":
            if page_num:
                self.anchor_jump_requested.emit(str(page_num))
            return
        # fitz 的 page_num 也就是 1-based 用于显示，但这里通常返回也是 1-based?
        # 需确认 fitz.get_toc 返回的是 1-based page number.
        # Viewer 跳转通常是 0-based.
        if page_num is not None:
             # PyMuPDF get_toc returns 1-based page numbers
             self.jump_requested.emit(page_num - 1)

    # --- Bookmark Logic ---

    def _create_collection_item(self, collection_name: str) -> QTreeWidgetItem:
        item = QTreeWidgetItem([collection_name])
        item.setData(0, BOOKMARK_ROLE_KIND, BOOKMARK_KIND_COLLECTION)
        item.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsDropEnabled
        )
        return item

    def _create_bookmark_item(self, page: int, title: str, pinned: bool) -> QTreeWidgetItem:
        display_title = f"[置顶] {title}" if pinned else title
        item = QTreeWidgetItem([display_title])
        item.setData(0, BOOKMARK_ROLE_KIND, BOOKMARK_KIND_ITEM)
        item.setData(0, Qt.ItemDataRole.UserRole, int(page))
        item.setData(0, Qt.ItemDataRole.UserRole + 1, bool(pinned))
        item.setData(0, BOOKMARK_ROLE_TITLE, str(title))
        item.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsDragEnabled
        )
        return item

    def _create_epub_bookmark_item(self, bookmark: dict) -> QTreeWidgetItem:
        title = str(bookmark.get("title", "") or "Bookmark")
        pinned = bool(bookmark.get("pinned", False))
        display_title = f"[置顶] {title}" if pinned else title
        item = QTreeWidgetItem([display_title])
        item.setData(0, BOOKMARK_ROLE_KIND, BOOKMARK_KIND_ITEM)
        item.setData(0, Qt.ItemDataRole.UserRole, str(bookmark.get("location", "") or ""))
        item.setData(0, Qt.ItemDataRole.UserRole + 1, pinned)
        item.setData(0, BOOKMARK_ROLE_TITLE, title)
        item.setData(0, BOOKMARK_ROLE_TITLE + 1, str(bookmark.get("id", "") or ""))
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDragEnabled)
        return item

    def _load_epub_bookmarks(self):
        self.bookmark_list.clear()
        root = self._create_collection_item(DEFAULT_BOOKMARK_COLLECTION)
        self.bookmark_list.addTopLevelItem(root)
        for bookmark in self._epub_bookmarks:
            if isinstance(bookmark, dict):
                root.addChild(self._create_epub_bookmark_item(bookmark))

    def _get_or_create_collection_item(self, collection_name: str) -> QTreeWidgetItem:
        for i in range(self.bookmark_list.topLevelItemCount()):
            root = self.bookmark_list.topLevelItem(i)
            if root and root.text(0) == collection_name:
                return root
        root = self._create_collection_item(collection_name)
        self.bookmark_list.addTopLevelItem(root)
        return root

    def _collect_bookmark_collections_from_tree(self) -> dict[str, list[dict]]:
        collections: dict[str, list[dict]] = {}
        for i in range(self.bookmark_list.topLevelItemCount()):
            collection_item = self.bookmark_list.topLevelItem(i)
            if not collection_item:
                continue
            if collection_item.data(0, BOOKMARK_ROLE_KIND) != BOOKMARK_KIND_COLLECTION:
                continue
            collection_name = (collection_item.text(0) or "").strip() or DEFAULT_BOOKMARK_COLLECTION
            items: list[dict] = []
            for j in range(collection_item.childCount()):
                bm_item = collection_item.child(j)
                if not bm_item or bm_item.data(0, BOOKMARK_ROLE_KIND) != BOOKMARK_KIND_ITEM:
                    continue
                page = bm_item.data(0, Qt.ItemDataRole.UserRole)
                title = (bm_item.data(0, BOOKMARK_ROLE_TITLE) or "").strip()
                pinned = bool(bm_item.data(0, Qt.ItemDataRole.UserRole + 1))
                if page is None or not title:
                    continue
                items.append({"page": int(page), "title": title, "pinned": pinned})
            collections[collection_name] = items

        collections.setdefault(DEFAULT_BOOKMARK_COLLECTION, [])
        return collections

    def _persist_bookmark_collections(self):
        if not self.repository or not self.current_pdf_path:
            return
        self.repository.save_bookmark_collections(
            self.current_pdf_path,
            self._collect_bookmark_collections_from_tree(),
        )

    def _on_bookmark_tree_drop_completed(self):
        self._persist_bookmark_collections()
        self._sync_tab_toggle_mode_with_view()

    def _build_bookmark_context_menu(self, item: QTreeWidgetItem | None):
        menu = QMenu(self)
        actions: dict[str, QAction | None] = {
            "add": menu.addAction("添加书签"),
            "create_collection": None,
            "rename_collection": None,
            "delete_collection": None,
            "rename_bookmark": None,
            "delete_bookmark": None,
            "pin": None,
            "unpin": None,
        }

        if not item:
            actions["create_collection"] = menu.addAction("创建收纳集")
            return menu, actions

        item_kind = item.data(0, BOOKMARK_ROLE_KIND)
        if item_kind == BOOKMARK_KIND_COLLECTION:
            if item.text(0) != DEFAULT_BOOKMARK_COLLECTION:
                actions["rename_collection"] = menu.addAction("重命名收纳集")
                actions["delete_collection"] = menu.addAction("删除收纳集")
            return menu, actions

        if item_kind == BOOKMARK_KIND_ITEM:
            is_pinned = bool(item.data(0, Qt.ItemDataRole.UserRole + 1))
            if is_pinned:
                actions["unpin"] = menu.addAction("取消置顶")
            else:
                actions["pin"] = menu.addAction("置顶")
            actions["rename_bookmark"] = menu.addAction("重命名书签")
            actions["delete_bookmark"] = menu.addAction("删除书签")
        return menu, actions

    def _create_bookmark_collection(self):
        name, ok = QInputDialog.getText(self, "创建收纳集", "收纳集名称:", QLineEdit.EchoMode.Normal, "")
        name = str(name).strip()
        if not ok or not name:
            return
        if any(
            (item is not None and item.text(0) == name)
            for i in range(self.bookmark_list.topLevelItemCount())
            for item in [self.bookmark_list.topLevelItem(i)]
        ):
            QMessageBox.information(self, "提示", "收纳集名称已存在")
            return
        self.bookmark_list.addTopLevelItem(self._create_collection_item(name))
        self._persist_bookmark_collections()

    def _rename_bookmark_collection(self, item: QTreeWidgetItem):
        old_name = (item.text(0) or "").strip()
        if not old_name or old_name == DEFAULT_BOOKMARK_COLLECTION:
            return
        new_name, ok = QInputDialog.getText(self, "重命名收纳集", "新名称:", QLineEdit.EchoMode.Normal, old_name)
        new_name = str(new_name).strip()
        if not ok or not new_name or new_name == old_name:
            return
        if any(
            (bookmark_item is not None and bookmark_item.text(0) == new_name)
            for i in range(self.bookmark_list.topLevelItemCount())
            for bookmark_item in [self.bookmark_list.topLevelItem(i)]
        ):
            QMessageBox.information(self, "提示", "收纳集名称已存在")
            return
        item.setText(0, new_name)
        self._persist_bookmark_collections()

    def _delete_bookmark_collection(self, item: QTreeWidgetItem):
        collection_name = (item.text(0) or "").strip()
        if collection_name == DEFAULT_BOOKMARK_COLLECTION:
            return
        default_item = self._get_or_create_collection_item(DEFAULT_BOOKMARK_COLLECTION)
        while item.childCount() > 0:
            moved = item.takeChild(0)
            default_item.addChild(moved)
        index = self.bookmark_list.indexOfTopLevelItem(item)
        if index >= 0:
            self.bookmark_list.takeTopLevelItem(index)
        self._persist_bookmark_collections()

    def load_bookmarks(self):
        self.bookmark_list.clear()
        if self._is_bookmark_connected:
            try:
                self.bookmark_list.itemClicked.disconnect(self.on_bookmark_clicked)
            except: pass
            self._is_bookmark_connected = False
            
        if not self.repository or not self.current_pdf_path:
            self._get_or_create_collection_item(DEFAULT_BOOKMARK_COLLECTION)
            self.bookmark_list.collapseAll()
            self._sync_tab_toggle_mode_with_view()
            return

        bookmarks = self.repository.get_bookmarks(self.current_pdf_path)
        bookmark_map = {
            int(bm.page): {
                "page": int(bm.page),
                "title": str(bm.title),
                "pinned": bool(getattr(bm, "pinned", False)),
            }
            for bm in bookmarks
        }

        saved_collections = self.repository.get_bookmark_collections(self.current_pdf_path)
        assigned_pages: set[int] = set()

        for collection_name, items in saved_collections.items():
            root = self._create_collection_item(collection_name)
            self.bookmark_list.addTopLevelItem(root)
            for raw_item in items:
                if not isinstance(raw_item, dict):
                    continue
                page = raw_item.get("page")
                if page is None:
                    continue
                try:
                    page = int(page)
                except Exception:
                    continue
                if page not in bookmark_map or page in assigned_pages:
                    continue
                data = bookmark_map[page]
                root.addChild(self._create_bookmark_item(data["page"], data["title"], data["pinned"]))
                assigned_pages.add(page)

        default_root = self._get_or_create_collection_item(DEFAULT_BOOKMARK_COLLECTION)
        for page, data in bookmark_map.items():
            if page in assigned_pages:
                continue
            default_root.addChild(self._create_bookmark_item(data["page"], data["title"], data["pinned"]))

        self.bookmark_list.itemClicked.connect(self.on_bookmark_clicked)
        self._is_bookmark_connected = True
        self.bookmark_list.collapseAll()
        self._persist_bookmark_collections()
        self._sync_tab_toggle_mode_with_view()

    def on_bookmark_clicked(self, item, _column):
        if item.data(0, BOOKMARK_ROLE_KIND) != BOOKMARK_KIND_ITEM:
            return
        page_num = item.data(0, Qt.ItemDataRole.UserRole)
        if page_num is not None:
            if isinstance(page_num, str):
                self.anchor_jump_requested.emit(page_num)
                return
            self.jump_requested.emit(page_num)

    def show_bookmark_context_menu(self, pos):
        item = self.bookmark_list.itemAt(pos)
        if getattr(self, "current_document_format", "pdf") == "epub":
            parent = self.parent()
            if item and item.data(0, BOOKMARK_ROLE_KIND) == BOOKMARK_KIND_ITEM and hasattr(parent, "delete_epub_bookmark"):
                menu = QMenu(self)
                action_delete = menu.addAction("删除书签")
                action = menu.exec(self.bookmark_list.mapToGlobal(pos))
                if action == action_delete:
                    delete_fn = getattr(parent, "delete_epub_bookmark", None)
                    if callable(delete_fn):
                        delete_fn(str(item.data(0, BOOKMARK_ROLE_TITLE + 1) or ""))
            return
        menu, actions = self._build_bookmark_context_menu(item)
        action = menu.exec(self.bookmark_list.mapToGlobal(pos))

        if action == actions["add"]:
            # Callback to parent to add simple bookmark at current page
            # Or emit signal. Let's signal for simplicity.
            # 但添加通常需要当前阅读进度，Widget 不知道。
            # 所以这里最好只抛出 "request_add_bookmark" 信号。
            # 为了简化，我们留给主窗口的 Action 处理添加，这里只处理管理。
            pass
        elif action == actions["create_collection"]:
            self._create_bookmark_collection()
        elif item and action == actions["rename_collection"]:
            self._rename_bookmark_collection(item)
        elif item and action == actions["delete_collection"]:
            self._delete_bookmark_collection(item)
        elif item and action == actions["rename_bookmark"]:
            self.rename_bookmark(item)
        elif item and action == actions["delete_bookmark"]:
            self.delete_bookmark(item)
        elif item and action == actions["pin"]:
            self.pin_bookmark(item)
        elif item and action == actions["unpin"]:
            self.unpin_bookmark(item)

    def rename_bookmark(self, item):
        if not self.repository or not self.current_pdf_path:
            return
        old_title = item.data(0, BOOKMARK_ROLE_TITLE) or item.text(0)
        page_num = item.data(0, Qt.ItemDataRole.UserRole)
        new_title, ok = QInputDialog.getText(self, "重命名书签", "新名称:", QLineEdit.EchoMode.Normal, old_title)
        if ok and new_title and new_title != old_title:
            self.repository.rename_bookmark(self.current_pdf_path, page_num, new_title)
            self.load_bookmarks()

    def delete_bookmark(self, item):
        if not self.repository or not self.current_pdf_path:
            return
        reply = QMessageBox.question(
            self,
            "删除书签",
            f"确定要删除书签 '{item.data(0, BOOKMARK_ROLE_TITLE) or item.text(0)}' 吗?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            page_to_delete = item.data(0, Qt.ItemDataRole.UserRole)
            self.repository.remove_bookmark(self.current_pdf_path, page_to_delete)
            self.load_bookmarks()

    def pin_bookmark(self, item):
        if not self.repository or not self.current_pdf_path:
            return
        page_num = item.data(0, Qt.ItemDataRole.UserRole)
        self.repository.pin_bookmark(self.current_pdf_path, page_num)
        self.load_bookmarks()

    def unpin_bookmark(self, item):
        if not self.repository or not self.current_pdf_path:
            return
        page_num = item.data(0, Qt.ItemDataRole.UserRole)
        self.repository.unpin_bookmark(self.current_pdf_path, page_num)
        self.load_bookmarks()
