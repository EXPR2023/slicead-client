from types import SimpleNamespace

from slicead.application.knowledge.reading_models import (
    build_book_display_model,
    build_book_display_model_from_book,
    build_reading_position,
    format_book_reading_position,
    has_reading_progress,
)


class _EpubServiceStub:
    def __init__(self):
        self.calls = []

    def get_location_context(self, filepath: str, location: str, excerpt_chars: int = 120):
        self.calls.append((filepath, location, excerpt_chars))
        return {"chapter_index": 4, "display_page": "4/18"}


def test_reading_position_formats_pdf_and_epub_labels():
    epub_service = _EpubServiceStub()

    pdf_position = build_reading_position("pdf", 12)
    epub_position = build_reading_position(
        "epub",
        0,
        epub_service=epub_service,
        filepath="book.epub",
        last_location="chapter-4.xhtml#p1",
    )

    assert pdf_position.label_for("card") == "已读 12 页"
    assert pdf_position.label_for("list") == "第 12 页"
    assert epub_position.label_for("card") == "已读 4 页"
    assert epub_position.location == "chapter-4.xhtml#p1"
    assert epub_service.calls == [("book.epub", "chapter-4.xhtml#p1", 120)]


def test_book_display_model_centralizes_tile_text():
    model = build_book_display_model(
        filename="demo.epub",
        filepath="demo.epub",
        last_page=8,
        document_format="epub",
        last_location="chapter-8.xhtml#p1",
    )

    assert model.document_format == "epub"
    assert model.cover_placeholder_text == "EPUB"
    assert model.progress_text == "已读 8 页"
    assert model.list_progress_text == "第 8 页"


def test_book_display_model_from_book_and_progress_predicate():
    book = SimpleNamespace(
        filepath="demo.pdf",
        last_page=3,
        document_format="pdf",
        last_location="",
        custom_title="Custom",
    )

    model = build_book_display_model_from_book(book)

    assert model.title == "Custom"
    assert model.progress_text == "已读 3 页"
    assert has_reading_progress(book) is True


def test_format_book_reading_position_keeps_legacy_ui_contract():
    assert format_book_reading_position("pdf", 0, display_context="card") == "未阅读"
    assert format_book_reading_position("pdf", 5, display_context="list") == "第 5 页"
