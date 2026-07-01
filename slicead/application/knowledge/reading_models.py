from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any


def coerce_positive_page(value: Any) -> int:
    try:
        page = int(value or 0)
    except Exception:
        page = 0
    return page if page > 0 else 0


def extract_epub_page_from_context(context: dict[str, Any]) -> int:
    if not isinstance(context, dict):
        return 0
    page = coerce_positive_page(context.get("chapter_index"))
    if page > 0:
        return page
    display = str(context.get("display_page", "") or "").strip()
    match = re.search(r"\d+", display)
    if match:
        return coerce_positive_page(match.group(0))
    return 0


def resolve_epub_reading_page(
    epub_service,
    filepath: str,
    last_location: str,
    last_page: int = 0,
) -> int:
    saved_page = coerce_positive_page(last_page)
    if saved_page > 0:
        return saved_page
    location = str(last_location or "").strip()
    if not location:
        return 0
    context: dict[str, Any] = {}
    if epub_service is not None and hasattr(epub_service, "get_location_context"):
        try:
            context = epub_service.get_location_context(str(filepath or ""), location, excerpt_chars=120)
        except Exception:
            context = {}
    return extract_epub_page_from_context(context)


@dataclass(frozen=True)
class ReadingPosition:
    document_format: str = "pdf"
    display_page: int = 0
    page_index: int | None = None
    page_label: str = ""
    chapter_index: int | None = None
    location: str = ""
    progress_ratio: float | None = None

    @property
    def has_progress(self) -> bool:
        return self.display_page > 0 or bool(str(self.location or "").strip())

    def label_for(self, display_context: str = "card", unread_text: str = "未阅读") -> str:
        page = coerce_positive_page(self.display_page)
        if page <= 0:
            return str(self.page_label or "").strip() or unread_text
        clean_context = str(display_context or "card").strip().lower()
        if clean_context == "list":
            return f"第 {page} 页"
        return f"已读 {page} 页"


@dataclass(frozen=True)
class BookDisplayModel:
    filepath: str
    filename: str
    title: str
    document_format: str
    reading_position: ReadingPosition
    cover_placeholder_text: str
    progress_text: str
    list_progress_text: str
    tooltip_path: str


def build_reading_position(
    document_format: str,
    last_page: int = 0,
    *,
    epub_service=None,
    filepath: str = "",
    last_location: str = "",
) -> ReadingPosition:
    clean_format = str(document_format or "pdf").strip().lower()
    if clean_format not in {"pdf", "epub"}:
        clean_format = "epub" if str(filepath or "").lower().endswith(".epub") else "pdf"

    if clean_format == "epub":
        page = resolve_epub_reading_page(epub_service, filepath, last_location, last_page)
        location = str(last_location or "")
        return ReadingPosition(
            document_format="epub",
            display_page=page,
            page_index=(page - 1) if page > 0 else None,
            page_label=f"第 {page} 页" if page > 0 else "",
            chapter_index=(page - 1) if page > 0 else None,
            location=location,
        )

    page = coerce_positive_page(last_page)
    return ReadingPosition(
        document_format="pdf",
        display_page=page,
        page_index=(page - 1) if page > 0 else None,
        page_label=f"第 {page} 页" if page > 0 else "",
    )


def format_book_reading_position(
    document_format: str,
    last_page: int = 0,
    *,
    epub_service=None,
    filepath: str = "",
    last_location: str = "",
    display_context: str = "card",
    unread_text: str = "未阅读",
) -> str:
    position = build_reading_position(
        document_format,
        last_page,
        epub_service=epub_service,
        filepath=filepath,
        last_location=last_location,
    )
    return position.label_for(display_context=display_context, unread_text=unread_text)


def build_book_display_model(
    *,
    filename: str,
    filepath: str,
    last_page: int = 0,
    document_format: str = "pdf",
    last_location: str = "",
    epub_service=None,
    title: str = "",
) -> BookDisplayModel:
    clean_filename = str(filename or "").strip() or os.path.basename(str(filepath or ""))
    clean_format = str(document_format or "").strip().lower()
    if clean_format not in {"pdf", "epub"}:
        clean_format = "epub" if str(filepath or clean_filename).lower().endswith(".epub") else "pdf"

    position = build_reading_position(
        clean_format,
        last_page,
        epub_service=epub_service,
        filepath=filepath,
        last_location=last_location,
    )
    display_title = str(title or "").strip() or clean_filename
    cover_text = "EPUB" if clean_format == "epub" else (clean_filename[0].upper() if clean_filename else "?")
    return BookDisplayModel(
        filepath=str(filepath or ""),
        filename=clean_filename,
        title=display_title,
        document_format=clean_format,
        reading_position=position,
        cover_placeholder_text=cover_text,
        progress_text=position.label_for("card"),
        list_progress_text=position.label_for("list"),
        tooltip_path=str(filepath or ""),
    )


def build_book_display_model_from_book(book, *, epub_service=None) -> BookDisplayModel:
    filepath = str(getattr(book, "filepath", "") or "")
    return build_book_display_model(
        filename=os.path.basename(filepath),
        filepath=filepath,
        last_page=coerce_positive_page(getattr(book, "last_page", 0)),
        document_format=str(getattr(book, "document_format", "") or ""),
        last_location=str(getattr(book, "last_location", "") or ""),
        epub_service=epub_service,
        title=str(getattr(book, "custom_title", "") or ""),
    )


def has_reading_progress(book) -> bool:
    document_format = str(getattr(book, "document_format", "pdf") or "pdf").strip().lower()
    if document_format == "epub":
        return bool(str(getattr(book, "last_location", "") or "").strip()) or coerce_positive_page(getattr(book, "last_page", 0)) > 0
    return coerce_positive_page(getattr(book, "last_page", 0)) > 0
