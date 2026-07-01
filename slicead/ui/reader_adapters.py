from __future__ import annotations

from typing import Any

from slicead.application.knowledge.reader_adapter import AnnotationRequest, SearchHit, SearchResult
from slicead.application.knowledge.reading_models import ReadingPosition, coerce_positive_page, extract_epub_page_from_context


def _position_page_index(position: ReadingPosition | None, default: int = 0) -> int:
    if position is None:
        return max(0, int(default or 0))
    if position.page_index is not None:
        try:
            return max(0, int(position.page_index))
        except Exception:
            return max(0, int(default or 0))
    display_page = coerce_positive_page(getattr(position, "display_page", 0))
    if display_page > 0:
        return max(0, display_page - 1)
    return max(0, int(default or 0))


class PdfViewerAdapter:
    document_format = "pdf"

    def __init__(self, viewer):
        self.viewer = viewer

    def open(self, filepath: str, position: ReadingPosition | None = None) -> bool:
        self.viewer.open_pdf(filepath, _position_page_index(position))
        return bool(getattr(self.viewer, "is_document_loaded", False))

    def current_position(self) -> ReadingPosition:
        page_index = 0
        try:
            page_index = int(self.viewer.pdf_view.pageNavigator().currentPage())
        except Exception:
            page_index = 0
        page_index = max(0, page_index)
        display_page = page_index + 1
        return ReadingPosition(
            document_format="pdf",
            display_page=display_page,
            page_index=page_index,
            page_label=f"第 {display_page} 页",
        )

    def jump_to(self, position: ReadingPosition) -> bool:
        target_page = _position_page_index(position)
        try:
            self.viewer.go_to_page(target_page, restore_scroll=True)
        except TypeError:
            self.viewer.go_to_page(target_page)
        return True

    def zoom_in(self) -> None:
        self.viewer.change_zoom(1.2)

    def zoom_out(self) -> None:
        self.viewer.change_zoom(0.8)

    def get_selection(self) -> dict[str, Any]:
        overlay = getattr(self.viewer, "text_selection_overlay", None)
        if overlay is None:
            return {}
        selected_text = ""
        for attr in ("selected_text", "_selected_text"):
            value = getattr(overlay, attr, "")
            if value:
                selected_text = str(value)
                break
        return {"document_format": "pdf", "selected_text": selected_text}

    def add_annotation_result(self, request: AnnotationRequest) -> dict[str, Any] | None:
        handler = getattr(self.viewer, "_apply_pdf_annotation_request", None)
        if not callable(handler):
            return None
        result = handler(request)
        return dict(result) if isinstance(result, dict) else None

    def add_annotation(self, request: AnnotationRequest) -> bool:
        return self.add_annotation_result(request) is not None

    def search_result(self, query: str) -> SearchResult:
        clean_query = str(query or "").strip()
        if not clean_query:
            return SearchResult(query="")
        if getattr(self.viewer, "needs_ocr", False):
            return SearchResult(query=clean_query, message="当前文档缺少文字层，建议先进行 OCR")
        filepath = str(getattr(self.viewer, "pdf_filepath", "") or "").strip()
        if not filepath:
            return SearchResult(query=clean_query, message="请先打开文档")

        result_pack = self.viewer.app.pdf_service.search_text(filepath, clean_query)
        raw_items = [dict(item) for item in result_pack.get("items", []) if isinstance(item, dict)]
        hits: list[SearchHit] = []
        for item in raw_items:
            try:
                page_index = max(0, int(item.get("page_index", 0) or 0))
            except Exception:
                page_index = 0
            display_page = page_index + 1
            hits.append(
                SearchHit(
                    title=f"第 {display_page} 页",
                    snippet=str(item.get("snippet", "") or ""),
                    position=ReadingPosition(
                        document_format="pdf",
                        display_page=display_page,
                        page_index=page_index,
                        page_label=f"第 {display_page} 页",
                    ),
                    highlight_rects=result_pack.get("highlights", {}).get(page_index),
                    raw=dict(item),
                )
            )
        return SearchResult(
            query=clean_query,
            hits=hits,
            raw_items=raw_items,
            total_matches=int(result_pack.get("total_matches", len(raw_items)) or 0),
            highlights=result_pack.get("highlights", {}) if isinstance(result_pack.get("highlights", {}), dict) else {},
        )

    def search(self, query: str) -> list[SearchHit]:
        return self.search_result(query).hits


class EpubViewerAdapter:
    document_format = "epub"

    def __init__(self, viewer):
        self.viewer = viewer

    def open(self, filepath: str, position: ReadingPosition | None = None) -> bool:
        location = str(getattr(position, "location", "") or "") if position is not None else ""
        self.viewer.open_epub(filepath, location or None)
        return bool(getattr(self.viewer, "is_document_loaded", False))

    def current_position(self) -> ReadingPosition:
        context = dict(getattr(self.viewer, "_epub_location_context", {}) or {})
        location = str(getattr(self.viewer, "_epub_current_location", "") or context.get("location", "") or "")
        display_page = extract_epub_page_from_context(context)
        return ReadingPosition(
            document_format="epub",
            display_page=display_page,
            page_index=(display_page - 1) if display_page > 0 else None,
            page_label=f"第 {display_page} 页" if display_page > 0 else "",
            chapter_index=(display_page - 1) if display_page > 0 else None,
            location=location,
        )

    def jump_to(self, position: ReadingPosition) -> bool:
        location = str(getattr(position, "location", "") or "")
        if not location:
            return False
        reader = getattr(self.viewer, "epub_reader", None)
        if reader is None or not hasattr(reader, "jump_to_location"):
            return False
        reader.jump_to_location(location, flash=True)
        return True

    def zoom_in(self) -> None:
        self.viewer.change_zoom(1.2)

    def zoom_out(self) -> None:
        self.viewer.change_zoom(0.8)

    def get_selection(self) -> dict[str, Any]:
        payload_fn = getattr(self.viewer, "_epub_selection_context_payload", None)
        if callable(payload_fn):
            payload = payload_fn()
            return dict(payload) if isinstance(payload, dict) else {}
        return {
            "document_format": "epub",
            "selected_text": str(getattr(self.viewer, "_epub_selected_text", "") or ""),
            "last_location": str(getattr(self.viewer, "_epub_current_location", "") or ""),
        }

    def add_annotation(self, request: AnnotationRequest) -> bool:
        reader = getattr(self.viewer, "epub_reader", None)
        if reader is None or not hasattr(reader, "apply_selection_annotation"):
            return False
        color = ""
        if request.color is not None:
            try:
                rgb = [max(0, min(255, int(float(c) * 255))) for c in request.color]
                color = f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"
            except Exception:
                color = ""
        if not color and isinstance(request.style, dict):
            color = str(request.style.get("color", "") or request.style.get("color_hex", "") or "")
        reader.apply_selection_annotation(str(request.type or "highlight"), color)
        return True

    def add_annotation_result(self, request: AnnotationRequest) -> dict[str, Any] | None:
        if not self.add_annotation(request):
            return None
        return {
            "filepath": str(getattr(self.viewer, "pdf_filepath", "") or ""),
            "ann_type": str(request.type or "highlight"),
            "text": str(request.text or ""),
            "location": str(getattr(request.position, "location", "") or ""),
        }

    def search_result(self, query: str) -> SearchResult:
        clean_query = str(query or "").strip()
        if not clean_query:
            return SearchResult(query="")
        filepath = str(getattr(self.viewer, "pdf_filepath", "") or "").strip()
        if not filepath:
            return SearchResult(query=clean_query, message="请先打开文档")

        result_pack = self.viewer.epub_service.search_text(filepath, clean_query)
        raw_items = [dict(item) for item in result_pack.get("items", []) if isinstance(item, dict)]
        hits: list[SearchHit] = []
        for item in raw_items:
            try:
                chapter_index = int(item.get("chapter_index", 0) or 0)
            except Exception:
                chapter_index = 0
            display_page = chapter_index + 1 if chapter_index >= 0 else 0
            location = str(item.get("location", "") or "")
            title = str(item.get("chapter_title", "") or "EPUB")
            hits.append(
                SearchHit(
                    title=title,
                    snippet=str(item.get("snippet", "") or ""),
                    position=ReadingPosition(
                        document_format="epub",
                        display_page=display_page,
                        page_index=chapter_index if chapter_index >= 0 else None,
                        page_label=f"第 {display_page} 页" if display_page > 0 else "",
                        chapter_index=chapter_index,
                        location=location,
                    ),
                    location=location,
                    raw=dict(item),
                )
            )
        return SearchResult(
            query=clean_query,
            hits=hits,
            raw_items=raw_items,
            total_matches=int(result_pack.get("total_matches", len(raw_items)) or 0),
        )

    def search(self, query: str) -> list[SearchHit]:
        return self.search_result(query).hits


def create_reader_adapter(viewer, document_format: str):
    clean_format = str(document_format or "pdf").strip().lower()
    if clean_format == "epub":
        return EpubViewerAdapter(viewer)
    return PdfViewerAdapter(viewer)
