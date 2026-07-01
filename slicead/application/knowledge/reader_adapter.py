from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from slicead.application.knowledge.reading_models import ReadingPosition


@dataclass(frozen=True)
class SearchHit:
    title: str = ""
    snippet: str = ""
    position: ReadingPosition = field(default_factory=ReadingPosition)
    highlight_rects: list[Any] | None = None
    location: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SearchResult:
    query: str = ""
    hits: list[SearchHit] = field(default_factory=list)
    raw_items: list[dict[str, Any]] = field(default_factory=list)
    total_matches: int = 0
    highlights: dict[Any, Any] = field(default_factory=dict)
    message: str = ""


@dataclass(frozen=True)
class AnnotationRequest:
    type: str
    position: ReadingPosition
    text: str = ""
    color: tuple[float, float, float] | None = None
    style: dict[str, Any] | None = None


class ReaderAdapter(Protocol):
    document_format: str

    def open(self, filepath: str, position: ReadingPosition | None = None) -> bool:
        ...

    def current_position(self) -> ReadingPosition:
        ...

    def jump_to(self, position: ReadingPosition) -> bool:
        ...

    def zoom_in(self) -> None:
        ...

    def zoom_out(self) -> None:
        ...

    def get_selection(self) -> dict[str, Any]:
        ...

    def add_annotation(self, request: AnnotationRequest) -> bool:
        ...

    def add_annotation_result(self, request: AnnotationRequest) -> dict[str, Any] | None:
        ...

    def search_result(self, query: str) -> SearchResult:
        ...

    def search(self, query: str) -> list[SearchHit]:
        ...
