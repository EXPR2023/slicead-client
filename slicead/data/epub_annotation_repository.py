import json
import os
import re
import time
import uuid
from typing import Any


class EpubAnnotationRepository:
    """Local JSON storage for EPUB annotations and anchor bookmarks."""

    def __init__(self, data_path: str):
        self.root = os.path.join(str(data_path or ""), "epub_annotations")
        os.makedirs(self.root, exist_ok=True)

    def _safe_book_id(self, book_id: str) -> str:
        clean = str(book_id or "").strip()
        clean = re.sub(r"[^A-Za-z0-9_.-]+", "_", clean)
        return clean or "unknown"

    def _path(self, book_id: str) -> str:
        return os.path.join(self.root, f"{self._safe_book_id(book_id)}.json")

    def load(self, book_id: str) -> dict[str, Any]:
        path = self._path(book_id)
        if not os.path.isfile(path):
            return {"annotations": [], "bookmarks": []}
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            return {"annotations": [], "bookmarks": []}
        if not isinstance(data, dict):
            return {"annotations": [], "bookmarks": []}
        annotations = data.get("annotations")
        bookmarks = data.get("bookmarks")
        return {
            "annotations": annotations if isinstance(annotations, list) else [],
            "bookmarks": bookmarks if isinstance(bookmarks, list) else [],
        }

    def save(self, book_id: str, data: dict[str, Any]):
        os.makedirs(self.root, exist_ok=True)
        normalized = {
            "annotations": list(data.get("annotations", []) or []) if isinstance(data, dict) else [],
            "bookmarks": list(data.get("bookmarks", []) or []) if isinstance(data, dict) else [],
        }
        with open(self._path(book_id), "w", encoding="utf-8") as fh:
            json.dump(normalized, fh, ensure_ascii=False, indent=2)

    def list_annotations(self, book_id: str) -> list[dict[str, Any]]:
        return [dict(item) for item in self.load(book_id).get("annotations", []) if isinstance(item, dict)]

    def add_annotation(self, book_id: str, annotation: dict[str, Any]) -> dict[str, Any]:
        data = self.load(book_id)
        item = dict(annotation or {})
        item["id"] = str(item.get("id") or uuid.uuid4())
        item["type"] = str(item.get("type") or "highlight")
        item["chapter_href"] = str(item.get("chapter_href") or "")
        item["start_anchor"] = str(item.get("start_anchor") or "")
        item["end_anchor"] = str(item.get("end_anchor") or item.get("start_anchor") or "")
        item["quote"] = str(item.get("quote") or "")
        item["color"] = str(item.get("color") or "#ffdc50")
        item["created_at"] = float(item.get("created_at") or time.time())
        for key in ("start_offset", "end_offset"):
            try:
                item[key] = int(item.get(key, 0) or 0)
            except Exception:
                item[key] = 0
        data["annotations"] = [entry for entry in data.get("annotations", []) if not (isinstance(entry, dict) and entry.get("id") == item["id"])]
        data["annotations"].append(item)
        self.save(book_id, data)
        return item

    def remove_annotation(self, book_id: str, annotation_id: str) -> bool:
        data = self.load(book_id)
        before = len(data.get("annotations", []))
        data["annotations"] = [
            item
            for item in data.get("annotations", [])
            if not (isinstance(item, dict) and str(item.get("id", "")) == str(annotation_id))
        ]
        changed = len(data["annotations"]) != before
        if changed:
            self.save(book_id, data)
        return changed

    def list_bookmarks(self, book_id: str) -> list[dict[str, Any]]:
        rows = [dict(item) for item in self.load(book_id).get("bookmarks", []) if isinstance(item, dict)]
        rows.sort(key=lambda item: (0 if bool(item.get("pinned", False)) else 1, float(item.get("created_at", 0.0) or 0.0)))
        return rows

    def add_bookmark(
        self,
        book_id: str,
        *,
        title: str,
        location: str,
        chapter_href: str = "",
        anchor: str = "",
        pinned: bool = False,
    ) -> dict[str, Any]:
        data = self.load(book_id)
        clean_location = str(location or "").strip()
        item = {
            "id": str(uuid.uuid4()),
            "title": str(title or "").strip() or "Bookmark",
            "location": clean_location,
            "chapter_href": str(chapter_href or ""),
            "anchor": str(anchor or ""),
            "pinned": bool(pinned),
            "created_at": time.time(),
        }
        data["bookmarks"] = [
            row
            for row in data.get("bookmarks", [])
            if not (isinstance(row, dict) and str(row.get("location", "")) == clean_location)
        ]
        data["bookmarks"].append(item)
        self.save(book_id, data)
        return item

    def remove_bookmark(self, book_id: str, bookmark_id: str) -> bool:
        data = self.load(book_id)
        before = len(data.get("bookmarks", []))
        data["bookmarks"] = [
            item
            for item in data.get("bookmarks", [])
            if not (isinstance(item, dict) and str(item.get("id", "")) == str(bookmark_id))
        ]
        changed = len(data["bookmarks"]) != before
        if changed:
            self.save(book_id, data)
        return changed
