from types import SimpleNamespace

from PySide6.QtCore import QMimeData
from PySide6.QtWidgets import QWidget

from slicead.ui.bookshelf_view import (
    BookCardWidget,
    DraggableBookListWidget,
    QuickAccessSlotWidget,
    _format_book_reading_position,
)


class _EpubServiceStub:
    def __init__(self):
        self.calls = []

    def get_location_context(self, filepath: str, location: str, excerpt_chars: int = 120):
        self.calls.append((filepath, location, excerpt_chars))
        return {
            "chapter_index": 7,
            "display_page": "7/20",
        }


def test_epub_card_position_uses_saved_page_without_service_call():
    service = _EpubServiceStub()

    text = _format_book_reading_position(
        "epub",
        5,
        epub_service=service,
        filepath="book.epub",
        last_location="chapters/ch5.xhtml#p1@0.1000",
        display_context="card",
    )

    assert text == "已读 5 页"
    assert service.calls == []


def test_epub_list_position_falls_back_to_location_context():
    service = _EpubServiceStub()

    text = _format_book_reading_position(
        "epub",
        0,
        epub_service=service,
        filepath="book.epub",
        last_location="chapters/ch7.xhtml#p1@0.2000",
        display_context="list",
    )

    assert text == "第 7 页"
    assert service.calls == [("book.epub", "chapters/ch7.xhtml#p1@0.2000", 120)]


def test_pdf_position_uses_same_formatter_for_card_and_list():
    assert _format_book_reading_position("pdf", 12, display_context="card") == "已读 12 页"
    assert _format_book_reading_position("pdf", 12, display_context="list") == "第 12 页"
    assert _format_book_reading_position("pdf", 0, display_context="list") == "未阅读"


def test_book_card_widget_uses_shared_tile_model(qapp):
    parent = QWidget()
    card = BookCardWidget("demo.pdf", 9, "demo.pdf", parent=parent, document_format="pdf")

    assert card.display_model.progress_text == "已读 9 页"
    assert card.progress_lbl.text() == "已读 9 页"


def test_quick_access_slot_widget_uses_shared_tile_model(qapp, tmp_path):
    path = tmp_path / "demo.epub"
    path.write_text("demo", encoding="utf-8")

    class _Repo:
        def get_style_settings(self):
            return SimpleNamespace(primary_color="#4f86f7", text_color="#d1d5db")

        def get_book(self, _path):
            return SimpleNamespace(
                filepath=str(path),
                last_page=6,
                document_format="epub",
                last_location="chapter-6.xhtml#p1",
            )

    parent = QWidget()
    parent.app = SimpleNamespace(repository=_Repo(), pdf_service=None, epub_service=None)
    slot = QuickAccessSlotWidget(parent, 0, book_path=str(path))

    assert slot.display_model.document_format == "epub"
    assert slot.progress_lbl.text() == "已读 6 页"


def test_quick_access_slot_accepts_book_list_drag_mime(qapp, tmp_path):
    path = tmp_path / "drag.pdf"
    path.write_text("demo", encoding="utf-8")

    class _Repo:
        def get_style_settings(self):
            return SimpleNamespace(primary_color="#4f86f7", text_color="#d1d5db")

        def get_book(self, raw_path):
            if str(raw_path) != str(path):
                return None
            return SimpleNamespace(
                filepath=str(path),
                last_page=3,
                document_format="pdf",
                last_location="",
            )

    class _Parent(QWidget):
        def __init__(self):
            super().__init__()
            self.saved_slots = []

        def save_quick_access_slot(self, index, raw_path):
            self.saved_slots.append((index, raw_path))

    parent = _Parent()
    parent.app = SimpleNamespace(repository=_Repo(), pdf_service=None, epub_service=None)
    slot = QuickAccessSlotWidget(parent, 1, book_path="")
    mime = QMimeData()
    mime.setData(DraggableBookListWidget.MIME_BOOK_PATH, str(path).encode("utf-8"))

    assert slot._extract_book_path_from_mime(mime) == str(path)
    assert slot._save_dropped_book_path(str(path)) is True
    assert parent.saved_slots == [(1, str(path))]
