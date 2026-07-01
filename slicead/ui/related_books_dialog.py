import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from slicead.ui.i18n import apply_i18n_to_widget


class RelatedBooksDialog(QDialog):
    def __init__(self, parent, repository, current_filepath: str):
        super().__init__(parent)
        self.repository = repository
        self.current_filepath = str(current_filepath or "").strip()
        self.changed = False

        self.setWindowTitle("管理关联书籍")
        self.resize(760, 480)

        self._books_map = self.repository.get_books_map() if hasattr(self.repository, "get_books_map") else {}
        self._current_book = self.repository.get_book(self.current_filepath) if hasattr(self.repository, "get_book") else None
        self._selected_related_ids = {
            str(book_id or "").strip()
            for book_id in getattr(self._current_book, "related_book_ids", [])
            if str(book_id or "").strip()
        }

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        current_title = self._display_title(self.current_filepath, self._current_book)
        title = QLabel(f"主书：{current_title}")
        title.setStyleSheet("font-weight: 600; font-size: 11pt;")
        layout.addWidget(title)

        desc = QLabel("搜索候选书籍并建立关联。跨书检索只会在当前书与这些关联书之间展开。")
        desc.setWordWrap(True)
        desc.setStyleSheet("color: #9ca3af; font-size: 9pt;")
        layout.addWidget(desc)

        self.search_edit = QLineEdit(self)
        self.search_edit.setPlaceholderText("搜索书名或文件名")
        self.search_edit.textChanged.connect(self._refresh_candidate_list)
        layout.addWidget(self.search_edit)

        row = QHBoxLayout()
        row.setSpacing(10)
        layout.addLayout(row, 1)

        related_wrap = QWidget(self)
        related_layout = QVBoxLayout(related_wrap)
        related_layout.setContentsMargins(0, 0, 0, 0)
        related_layout.setSpacing(6)
        related_layout.addWidget(QLabel("已关联书籍"))
        self.related_list = QListWidget(self)
        related_layout.addWidget(self.related_list, 1)
        self.btn_remove_related = QPushButton("移除选中")
        self.btn_remove_related.clicked.connect(self._remove_selected_related)
        related_layout.addWidget(self.btn_remove_related)
        row.addWidget(related_wrap, 1)

        candidate_wrap = QWidget(self)
        candidate_layout = QVBoxLayout(candidate_wrap)
        candidate_layout.setContentsMargins(0, 0, 0, 0)
        candidate_layout.setSpacing(6)
        candidate_layout.addWidget(QLabel("候选书籍"))
        self.candidate_list = QListWidget(self)
        candidate_layout.addWidget(self.candidate_list, 1)
        self.btn_add_related = QPushButton("添加选中")
        self.btn_add_related.clicked.connect(self._add_selected_candidate)
        candidate_layout.addWidget(self.btn_add_related)
        row.addWidget(candidate_wrap, 1)

        box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        box.accepted.connect(self._on_accept)
        box.rejected.connect(self.reject)
        layout.addWidget(box)

        self._refresh_related_list()
        self._refresh_candidate_list()
        parent_app = getattr(parent, "app", None)
        apply_i18n_to_widget(self, getattr(parent_app, "repository", self.repository))

    def _display_title(self, filepath: str, book) -> str:
        custom_title = str(getattr(book, "custom_title", "") or "").strip() if book else ""
        if custom_title:
            return custom_title
        clean_path = str(filepath or "").strip()
        return os.path.basename(clean_path) if clean_path else "未命名书籍"

    def _refresh_related_list(self):
        self.related_list.clear()
        id_to_item = {
            str(getattr(book, "book_id", "") or "").strip(): (filepath, book)
            for filepath, book in self._books_map.items()
        }
        for book_id in sorted(self._selected_related_ids):
            filepath, book = id_to_item.get(book_id, ("", None))
            row = QListWidgetItem(self._display_title(filepath, book))
            row.setData(Qt.ItemDataRole.UserRole, book_id)
            self.related_list.addItem(row)
        self.btn_remove_related.setEnabled(self.related_list.count() > 0)

    def _refresh_candidate_list(self):
        self.candidate_list.clear()
        search_text = str(self.search_edit.text() or "").strip().lower()
        current_book_id = str(getattr(self._current_book, "book_id", "") or "").strip()
        items = []
        for filepath, book in self._books_map.items():
            book_id = str(getattr(book, "book_id", "") or "").strip()
            if not book_id or book_id == current_book_id or book_id in self._selected_related_ids:
                continue
            title = self._display_title(filepath, book)
            haystack = f"{title} {filepath}".lower()
            if search_text and search_text not in haystack:
                continue
            items.append((book_id, title))
        for book_id, title in sorted(items, key=lambda item: item[1].lower()):
            row = QListWidgetItem(title)
            row.setData(Qt.ItemDataRole.UserRole, book_id)
            self.candidate_list.addItem(row)
        self.btn_add_related.setEnabled(self.candidate_list.count() > 0)

    def _add_selected_candidate(self):
        item = self.candidate_list.currentItem()
        if not isinstance(item, QListWidgetItem):
            return
        book_id = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
        if not book_id:
            return
        self._selected_related_ids.add(book_id)
        self._refresh_related_list()
        self._refresh_candidate_list()

    def _remove_selected_related(self):
        item = self.related_list.currentItem()
        if not isinstance(item, QListWidgetItem):
            return
        book_id = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
        if not book_id:
            return
        self._selected_related_ids.discard(book_id)
        self._refresh_related_list()
        self._refresh_candidate_list()

    def _on_accept(self):
        if not self.current_filepath:
            QMessageBox.warning(self, "关联书籍", "当前未定位到书籍，无法保存关联关系。")
            return
        ok = self.repository.update_book_related_books(
            self.current_filepath,
            list(self._selected_related_ids),
            save_immediately=True,
        )
        if not ok:
            QMessageBox.warning(self, "关联书籍", "保存关联书籍失败。")
            return
        self.changed = True
        self.accept()
