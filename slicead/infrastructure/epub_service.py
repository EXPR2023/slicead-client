import hashlib
import html
import io
import json
import os
import posixpath
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

try:
    import ebooklib as _ebooklib  # type: ignore[reportMissingImports]
    from ebooklib import epub as _epub  # type: ignore[reportMissingImports]

    ebooklib: Any = _ebooklib
    epub: Any = _epub
    HAS_EBOOKLIB = True
except Exception:
    ebooklib: Any = None
    epub: Any = None
    HAS_EBOOKLIB = False


_SCRIPT_RE = re.compile(r"<script\b[^>]*>.*?</script\s*>", re.IGNORECASE | re.DOTALL)
_EVENT_ATTR_RE = re.compile(r"\s+on[a-zA-Z0-9_-]+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.IGNORECASE)
_JAVASCRIPT_URL_ATTR_RE = re.compile(
    r"\s+(href|src)\s*=\s*([\"'])\s*javascript:[^\"']*\2",
    re.IGNORECASE | re.DOTALL,
)
_BODY_RE = re.compile(r"<body\b[^>]*>(?P<body>.*?)</body\s*>", re.IGNORECASE | re.DOTALL)
_TITLE_RE = re.compile(r"<title\b[^>]*>(?P<title>.*?)</title\s*>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_BLOCK_RE = re.compile(
    r"<(?P<tag>h[1-6]|p|li|blockquote|pre)\b(?P<attrs>[^>]*)>(?P<inner>.*?)</(?P=tag)\s*>",
    re.IGNORECASE | re.DOTALL,
)
_ID_RE = re.compile(r"\bid\s*=\s*([\"'])(?P<id>.*?)\1", re.IGNORECASE | re.DOTALL)
_DATA_ANCHOR_RE = re.compile(r"\bdata-slicead-anchor\s*=", re.IGNORECASE)
_A_HREF_RE = re.compile(r"<a\b(?P<before>[^>]*?)\bhref\s*=\s*([\"'])(?P<href>.*?)\2(?P<after>[^>]*)>", re.IGNORECASE | re.DOTALL)
_SRC_RE = re.compile(r"\b(?P<attr>src)\s*=\s*([\"'])(?P<url>.*?)\2", re.IGNORECASE)
_LINK_HREF_RE = re.compile(r"(<link\b[^>]*?)\bhref\s*=\s*([\"'])(?P<url>.*?)\2([^>]*>)", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class EpubChapter:
    index: int
    href: str
    title: str
    html: str
    text: str
    anchors: list[dict]


class EpubService:
    """Read EPUB files and build sanitized reader HTML for the native EPUB path."""

    SUPPORTED_EXTENSIONS = {".epub"}

    def __init__(self):
        self._metadata_cache: dict[str, dict] = {}
        self._chapters_cache: dict[str, list[EpubChapter]] = {}
        self._toc_cache: dict[str, list[dict]] = {}
        self._overview_cache: dict[str, dict] = {}
        self._cover_cache: dict[tuple[str, int], bytes | None] = {}

    def _file_cache_key(self, filepath: str) -> str:
        clean_path = os.path.abspath(str(filepath or ""))
        try:
            stat = os.stat(clean_path)
            return f"{clean_path}:{stat.st_mtime_ns}:{stat.st_size}"
        except Exception:
            return clean_path

    def is_available(self) -> bool:
        return HAS_EBOOKLIB

    def _ensure_available(self):
        if not HAS_EBOOKLIB:
            raise RuntimeError("EbookLib is not installed; EPUB import is unavailable.")

    def _read_book(self, filepath: str):
        self._ensure_available()
        clean_path = str(filepath or "").strip()
        if not clean_path or not os.path.isfile(clean_path):
            raise FileNotFoundError(clean_path)
        try:
            return epub.read_epub(clean_path)
        except Exception as exc:
            raise RuntimeError(f"Unable to parse EPUB: {exc}") from exc

    def _decode_item(self, item) -> str:
        raw = item.get_content() or b""
        if isinstance(raw, str):
            return raw
        for encoding in ("utf-8", "utf-16", "latin-1"):
            try:
                return raw.decode(encoding)
            except Exception:
                continue
        return raw.decode("utf-8", errors="ignore")

    def _clean_text(self, value: str) -> str:
        text = _TAG_RE.sub(" ", str(value or ""))
        text = html.unescape(text)
        return " ".join(text.split())

    def _chapter_title(self, fallback: str, xhtml: str) -> str:
        match = _TITLE_RE.search(xhtml or "")
        if match:
            title = self._clean_text(match.group("title"))
            if title:
                return title
        heading = re.search(r"<h[1-3]\b[^>]*>(.*?)</h[1-3]\s*>", xhtml or "", re.IGNORECASE | re.DOTALL)
        if heading:
            title = self._clean_text(heading.group(1))
            if title:
                return title
        return os.path.basename(str(fallback or "")) or "Chapter"

    def _body_html(self, xhtml: str) -> str:
        sanitized = _SCRIPT_RE.sub("", str(xhtml or ""))
        sanitized = _EVENT_ATTR_RE.sub("", sanitized)
        sanitized = _JAVASCRIPT_URL_ATTR_RE.sub("", sanitized)
        body_match = _BODY_RE.search(sanitized)
        if body_match:
            return body_match.group("body")
        return sanitized

    def _anchor_for(self, chapter_href: str, block_index: int, text_value: str) -> str:
        seed = f"{chapter_href}:{block_index}:{text_value[:160]}".encode("utf-8", errors="ignore")
        return "sa-" + hashlib.sha1(seed).hexdigest()[:16]

    def _normalize_href(self, href: str) -> str:
        clean = str(href or "").replace("\\", "/").strip()
        while clean.startswith("./"):
            clean = clean[2:]
        return clean

    def _split_href(self, href: str) -> tuple[str, str]:
        clean = self._normalize_href(href)
        if "#" in clean:
            chapter, anchor = clean.split("#", 1)
            return self._normalize_href(chapter), anchor
        return clean, ""

    def _parse_location(self, location: str) -> dict:
        raw = str(location or "").strip()
        main, _, ratio_text = raw.partition("@")
        chapter_href, anchor = self._split_href(main)
        try:
            scroll_ratio = float(ratio_text) if ratio_text else 0.0
        except Exception:
            scroll_ratio = 0.0
        return {
            "raw": raw,
            "chapter_href": chapter_href,
            "anchor": anchor,
            "scroll_ratio": max(0.0, min(1.0, scroll_ratio)),
        }

    def _is_external_url(self, url: str) -> bool:
        clean = str(url or "").strip().lower()
        return (
            not clean
            or clean.startswith("#")
            or clean.startswith("http:")
            or clean.startswith("https:")
            or clean.startswith("mailto:")
            or clean.startswith("data:")
            or clean.startswith("javascript:")
        )

    def _resolve_epub_href(self, chapter_href: str, url: str) -> str:
        clean_url = str(url or "").strip()
        if self._is_external_url(clean_url):
            return clean_url
        base = posixpath.dirname(self._normalize_href(chapter_href))
        return posixpath.normpath(posixpath.join(base, clean_url)).replace("\\", "/")

    def _resource_file_uri(self, cache_dir: str, epub_href: str) -> str:
        target = Path(cache_dir, *self._normalize_href(epub_href).split("/"))
        try:
            return target.resolve().as_uri()
        except Exception:
            return str(target)

    def _rewrite_resource_refs(self, html_value: str, chapter_href: str, cache_dir: str) -> str:
        def src_repl(match):
            url = match.group("url")
            if self._is_external_url(url):
                return match.group(0)
            resolved = self._resolve_epub_href(chapter_href, url)
            return f'{match.group("attr")}="{self._resource_file_uri(cache_dir, resolved)}"'

        rewritten = _SRC_RE.sub(src_repl, html_value)

        def link_repl(match):
            url = match.group("url")
            if self._is_external_url(url):
                return match.group(0)
            resolved = self._resolve_epub_href(chapter_href, url)
            return f'{match.group(1)}href="{self._resource_file_uri(cache_dir, resolved)}"{match.group(4)}'

        return _LINK_HREF_RE.sub(link_repl, rewritten)

    def _rewrite_epub_links(self, html_value: str, chapter_href: str) -> str:
        def repl(match):
            href = str(match.group("href") or "").strip()
            before = match.group("before") or ""
            after = match.group("after") or ""
            if href.lower().startswith("javascript:"):
                return f'<a{before}href="#"{after}>'
            if self._is_external_url(href) and not href.startswith("#"):
                return match.group(0)
            if href.startswith("#"):
                location = f"{self._normalize_href(chapter_href)}{href}"
            else:
                location = self._resolve_epub_href(chapter_href, href)
            escaped = html.escape(location, quote=True)
            return f'<a{before}href="#" data-slicead-location="{escaped}"{after}>'

        return _A_HREF_RE.sub(repl, html_value)

    def _inject_anchors(self, chapter_href: str, body: str) -> tuple[str, list[dict]]:
        anchors: list[dict] = []
        block_index = 0
        seen: set[str] = set()

        def repl(match):
            nonlocal block_index
            tag = match.group("tag")
            attrs = match.group("attrs") or ""
            inner = match.group("inner") or ""
            text_value = self._clean_text(inner)
            if not text_value and not _ID_RE.search(attrs):
                return match.group(0)
            block_index += 1

            id_match = _ID_RE.search(attrs)
            anchor = id_match.group("id").strip() if id_match else ""
            if not anchor:
                anchor = self._anchor_for(chapter_href, block_index, text_value)
                attrs = f'{attrs} id="{html.escape(anchor, quote=True)}"'
            if anchor in seen:
                anchor = self._anchor_for(chapter_href, block_index, text_value)
                attrs = _ID_RE.sub(f'id="{html.escape(anchor, quote=True)}"', attrs, count=1)
            seen.add(anchor)

            if not _DATA_ANCHOR_RE.search(attrs):
                attrs = (
                    f'{attrs} data-slicead-anchor="{html.escape(anchor, quote=True)}"'
                    f' data-slicead-chapter="{html.escape(chapter_href, quote=True)}"'
                    f' data-slicead-block-index="{block_index}"'
                )

            anchors.append(
                {
                    "anchor": anchor,
                    "chapter_href": chapter_href,
                    "block_index": block_index,
                    "text": text_value[:240],
                }
            )
            return f"<{tag}{attrs}>{inner}</{tag}>"

        rewritten = _BLOCK_RE.sub(repl, body)
        if not anchors:
            anchor = self._anchor_for(chapter_href, 0, self._clean_text(body))
            anchors.append({"anchor": anchor, "chapter_href": chapter_href, "block_index": 0, "text": ""})
            escaped_anchor = html.escape(anchor, quote=True)
            escaped_chapter = html.escape(chapter_href, quote=True)
            rewritten = (
                f'<div id="{escaped_anchor}" data-slicead-anchor="{escaped_anchor}" '
                f'data-slicead-chapter="{escaped_chapter}" data-slicead-block-index="0">'
                f"{rewritten}</div>"
            )
        return rewritten, anchors

    def _spine_documents(self, book) -> list:
        documents = []
        for spine_entry in getattr(book, "spine", []) or []:
            item_id = spine_entry[0] if isinstance(spine_entry, (list, tuple)) else spine_entry
            item = book.get_item_with_id(item_id)
            if item is not None:
                documents.append(item)
        if documents:
            return documents
        return list(book.get_items_of_type(ebooklib.ITEM_DOCUMENT))

    def _toc_rows_from_items(self, book, chapters: list[EpubChapter]) -> list[dict]:
        by_href = {self._split_href(chapter.href)[0]: chapter for chapter in chapters}
        rows: list[dict] = []

        def append_link(title: str, href: str, level: int):
            chapter_href, anchor = self._split_href(href)
            chapter = by_href.get(chapter_href)
            if not chapter:
                return
            if not anchor and chapter.anchors:
                anchor = str(chapter.anchors[0].get("anchor", "") or "")
            location = f"{chapter.href}#{anchor}" if anchor else chapter.href
            rows.append(
                {
                    "level": max(1, int(level or 1)),
                    "title": str(title or chapter.title or "Chapter"),
                    "chapter_href": chapter.href,
                    "anchor": anchor,
                    "location": location,
                }
            )

        def visit(nodes, level: int = 1):
            for node in nodes or []:
                href = ""
                title = ""
                children = []
                if hasattr(node, "href"):
                    href = str(getattr(node, "href", "") or "")
                    title = str(getattr(node, "title", "") or "")
                elif isinstance(node, tuple):
                    if node:
                        first = node[0]
                        if hasattr(first, "href"):
                            href = str(getattr(first, "href", "") or "")
                            title = str(getattr(first, "title", "") or "")
                        elif isinstance(first, str):
                            title = first
                    if len(node) > 1 and isinstance(node[1], (list, tuple)):
                        children = node[1]
                if href:
                    append_link(title, href, level)
                if children:
                    visit(children, level + 1)

        visit(getattr(book, "toc", []) or [], 1)
        if rows:
            return rows

        for chapter in chapters:
            anchor = str(chapter.anchors[0].get("anchor", "") or "") if chapter.anchors else ""
            rows.append(
                {
                    "level": 1,
                    "title": chapter.title,
                    "chapter_href": chapter.href,
                    "anchor": anchor,
                    "location": f"{chapter.href}#{anchor}" if anchor else chapter.href,
                }
            )
        return rows

    def _cache_dir_for(self, filepath: str) -> str:
        try:
            stat = os.stat(filepath)
            seed = f"{os.path.abspath(filepath)}:{stat.st_mtime_ns}:{stat.st_size}"
        except Exception:
            seed = os.path.abspath(str(filepath or ""))
        digest = hashlib.sha1(seed.encode("utf-8", errors="ignore")).hexdigest()[:16]
        return os.path.join(tempfile.gettempdir(), "slicead_epub_cache", digest)

    def extract_resources(self, filepath: str) -> str:
        book = self._read_book(filepath)
        cache_dir = self._cache_dir_for(filepath)
        os.makedirs(cache_dir, exist_ok=True)
        for item in book.get_items():
            if item.get_type() == ebooklib.ITEM_DOCUMENT:
                continue
            name = self._normalize_href(item.get_name())
            if not name:
                continue
            target = os.path.normpath(os.path.join(cache_dir, *name.split("/")))
            try:
                if os.path.commonpath([os.path.normpath(cache_dir), target]) != os.path.normpath(cache_dir):
                    continue
            except Exception:
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            try:
                with open(target, "wb") as fh:
                    fh.write(item.get_content() or b"")
            except Exception:
                continue
        return cache_dir

    def _find_cover_item(self, book):
        cover_ids: list[str] = []
        for namespace, key in (("OPF", "cover"), ("DC", "cover")):
            try:
                for row in book.get_metadata(namespace, key) or []:
                    if isinstance(row, (list, tuple)) and row:
                        value = str(row[0] or "").strip()
                    else:
                        value = str(row or "").strip()
                    if value:
                        cover_ids.append(value)
            except Exception:
                continue

        for cover_id in cover_ids:
            try:
                item = book.get_item_with_id(cover_id)
                if item is not None:
                    return item
            except Exception:
                pass

        image_candidates = []
        for item in book.get_items():
            try:
                item_type = item.get_type()
                name = self._normalize_href(item.get_name()).lower()
                item_id = str(getattr(item, "id", "") or getattr(item, "uid", "") or "").lower()
                properties = {str(p).lower() for p in (getattr(item, "properties", []) or [])}
            except Exception:
                continue

            if item_type == ebooklib.ITEM_COVER or "cover-image" in properties:
                return item
            if item_type == ebooklib.ITEM_IMAGE:
                image_candidates.append(item)
                if "cover" in name or "cover" in item_id:
                    return item

        return image_candidates[0] if image_candidates else None

    def get_cover_image_bytes(self, filepath: str, width: int = 300) -> bytes | None:
        try:
            target_width = int(width or 0)
        except Exception:
            target_width = 0
        cache_key = (self._file_cache_key(filepath), target_width)
        if cache_key in self._cover_cache:
            return self._cover_cache[cache_key]

        book = self._read_book(filepath)
        item = self._find_cover_item(book)
        if item is None:
            self._cover_cache[cache_key] = None
            return None
        raw = item.get_content() or b""
        if not raw:
            self._cover_cache[cache_key] = None
            return None
        if target_width <= 0:
            self._cover_cache[cache_key] = raw
            return raw

        try:
            from PIL import Image

            image = Image.open(io.BytesIO(raw))
            image.load()
            if image.width <= target_width:
                self._cover_cache[cache_key] = raw
                return raw
            ratio = target_width / float(max(1, image.width))
            target_height = max(1, int(image.height * ratio))
            resized = image.resize((target_width, target_height), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            if resized.mode not in {"RGB", "RGBA"}:
                resized = resized.convert("RGBA")
            resized.save(output, format="PNG")
            data = output.getvalue()
            self._cover_cache[cache_key] = data
            return data
        except Exception:
            self._cover_cache[cache_key] = raw
            return raw

    def get_metadata(self, filepath: str) -> dict:
        cache_key = self._file_cache_key(filepath)
        if cache_key in self._metadata_cache:
            return dict(self._metadata_cache[cache_key])
        book = self._read_book(filepath)

        def first(namespace: str, key: str) -> str:
            rows = book.get_metadata(namespace, key) or []
            if not rows:
                return ""
            value = rows[0][0] if isinstance(rows[0], (list, tuple)) else rows[0]
            return str(value or "").strip()

        metadata = {
            "title": first("DC", "title"),
            "creator": first("DC", "creator"),
            "language": first("DC", "language"),
            "identifier": first("DC", "identifier"),
        }
        self._metadata_cache[cache_key] = dict(metadata)
        return metadata

    def get_chapters(self, filepath: str, cache_dir: str | None = None) -> list[EpubChapter]:
        cache_key = self._file_cache_key(filepath)
        if cache_dir is None and cache_key in self._chapters_cache:
            return list(self._chapters_cache[cache_key])
        book = self._read_book(filepath)
        cache = cache_dir or self.extract_resources(filepath)
        chapters: list[EpubChapter] = []
        for idx, item in enumerate(self._spine_documents(book)):
            href = self._normalize_href(item.get_name())
            raw_html = self._decode_item(item)
            title = self._chapter_title(href, raw_html)
            body = self._body_html(raw_html)
            body = self._rewrite_resource_refs(body, href, cache)
            body = self._rewrite_epub_links(body, href)
            body, anchors = self._inject_anchors(href, body)
            text_value = self._clean_text(body)
            chapters.append(EpubChapter(index=idx, href=href, title=title, html=body, text=text_value, anchors=anchors))
        self._chapters_cache[cache_key] = list(chapters)
        return chapters

    def get_toc(self, filepath: str) -> list[dict]:
        cache_key = self._file_cache_key(filepath)
        if cache_key in self._toc_cache:
            return [dict(row) for row in self._toc_cache[cache_key]]
        book = self._read_book(filepath)
        chapters = self.get_chapters(filepath)
        rows = self._toc_rows_from_items(book, chapters)
        self._toc_cache[cache_key] = [dict(row) for row in rows]
        return rows

    def get_book_overview(self, filepath: str, toc_limit: int = 24) -> dict:
        cache_key = self._file_cache_key(filepath)
        overview_key = f"{cache_key}:{int(toc_limit or 24)}"
        if overview_key in self._overview_cache:
            return dict(self._overview_cache[overview_key])
        metadata = self.get_metadata(filepath)
        chapters = self.get_chapters(filepath)
        toc_rows = self.get_toc(filepath)
        overview = {
            "metadata": metadata,
            "total_chapters": len(chapters),
            "toc_preview": [
                {
                    "level": int(row.get("level", 1) or 1),
                    "title": str(row.get("title", "") or ""),
                    "chapter_href": str(row.get("chapter_href", "") or ""),
                    "location": str(row.get("location", "") or ""),
                }
                for row in toc_rows[: max(1, int(toc_limit or 24))]
                if isinstance(row, dict)
            ],
        }
        self._overview_cache[overview_key] = dict(overview)
        return overview

    def get_location_context(self, filepath: str, location: str, excerpt_chars: int = 900) -> dict:
        parsed = self._parse_location(location)
        chapters = self.get_chapters(filepath)
        metadata = self.get_metadata(filepath)
        chapter = None
        for item in chapters:
            if item.href == parsed["chapter_href"]:
                chapter = item
                break
        if chapter is None and parsed["anchor"]:
            for item in chapters:
                if any(str(anchor.get("anchor", "") or "") == parsed["anchor"] for anchor in item.anchors):
                    chapter = item
                    break
        if chapter is None and chapters:
            chapter = chapters[0]

        total_chapters = len(chapters)
        chapter_index = (chapter.index + 1) if chapter else 0
        scroll_ratio = float(parsed.get("scroll_ratio", 0.0) or 0.0)
        progress_percent = int(round(max(0.0, min(1.0, scroll_ratio)) * 100))
        if total_chapters > 0 and progress_percent <= 0 and chapter_index > 0:
            progress_percent = int(round((chapter_index - 1) / float(total_chapters) * 100))

        anchor_text = ""
        if chapter and parsed["anchor"]:
            for anchor in chapter.anchors:
                if str(anchor.get("anchor", "") or "") == parsed["anchor"]:
                    anchor_text = str(anchor.get("text", "") or "")
                    break
        excerpt_source = anchor_text or (chapter.text if chapter else "")
        try:
            limit = max(120, int(excerpt_chars or 900))
        except Exception:
            limit = 900
        excerpt = str(excerpt_source or "").strip()[:limit]

        display_page = f"{chapter_index}/{total_chapters}" if total_chapters else (str(chapter_index) if chapter_index else "")
        return {
            "ok": True,
            "document_format": "epub",
            "metadata": metadata,
            "location": str(location or ""),
            "chapter_href": chapter.href if chapter else parsed["chapter_href"],
            "anchor": parsed["anchor"],
            "chapter_index": chapter_index,
            "total_chapters": total_chapters,
            "chapter_title": chapter.title if chapter else "",
            "scroll_ratio": scroll_ratio,
            "progress_percent": progress_percent,
            "display_page": display_page,
            "anchor_text": anchor_text,
            "chapter_excerpt": excerpt,
        }

    def read_chapter_text(
        self,
        filepath: str,
        *,
        location: str = "",
        chapter_href: str = "",
        max_chars: int = 4000,
    ) -> dict:
        parsed = self._parse_location(location)
        target_href = self._normalize_href(chapter_href or parsed.get("chapter_href", ""))
        chapters = self.get_chapters(filepath)
        chapter = None
        for item in chapters:
            if item.href == target_href:
                chapter = item
                break
        if chapter is None and chapters:
            chapter = chapters[0]
        try:
            limit = max(200, int(max_chars or 4000))
        except Exception:
            limit = 4000
        text = str(chapter.text if chapter else "" or "").strip()
        return {
            "ok": bool(text),
            "document_format": "epub",
            "chapter_href": chapter.href if chapter else target_href,
            "chapter_title": chapter.title if chapter else "",
            "chapter_index": (chapter.index + 1) if chapter else 0,
            "total_chapters": len(chapters),
            "text": text[:limit],
            "truncated": len(text) > limit,
        }

    def build_reader_html(
        self,
        filepath: str,
        *,
        reader_mode: str = "continuous",
        initial_location: str = "",
        page_spacing: int = 10,
    ) -> tuple[str, str, list[dict]]:
        cache_dir = self.extract_resources(filepath)
        chapters = self.get_chapters(filepath, cache_dir=cache_dir)
        metadata = self.get_metadata(filepath)
        title = metadata.get("title") or os.path.basename(filepath)
        chapter_payload = []
        for chapter in chapters:
            chapter_payload.append(
                {
                    "index": int(chapter.index),
                    "href": str(chapter.href or ""),
                    "title": str(chapter.title or ""),
                    "html": str(chapter.html or ""),
                }
            )

        reader_js = self._reader_js()
        reader_css = self._reader_css()
        mode = "discrete" if str(reader_mode or "").strip().lower() == "discrete" else "continuous"
        try:
            spacing = max(0, min(160, int(page_spacing or 10)))
        except Exception:
            spacing = 10
        chapters_json = json.dumps(chapter_payload, ensure_ascii=False).replace("</", "<\\/")
        config_json = json.dumps(
            {
                "readerMode": mode,
                "initialLocation": str(initial_location or ""),
                "pageSpacing": spacing,
            },
            ensure_ascii=False,
        ).replace("</", "<\\/")
        full_html = f"""<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)}</title>
  <script src="qrc:///qtwebchannel/qwebchannel.js"></script>
  <style>{reader_css}</style>
</head>
<body>
  <main id="slicead-reader" aria-live="polite">
    <div class="slicead-reader-loading">正在载入章节...</div>
  </main>
  <div id="slicead-selection-toolbar" hidden>
    <button type="button" data-kind="highlight">Highlight</button>
    <button type="button" data-kind="underline">Underline</button>
  </div>
  <script>
    window.__SLICEAD_EPUB_CHAPTERS__ = {chapters_json};
    window.__SLICEAD_EPUB_CONFIG__ = {config_json};
  </script>
  <script>{reader_js}</script>
</body>
</html>"""
        toc = self._toc_rows_from_items(self._read_book(filepath), chapters)
        return full_html, cache_dir, toc

    def search_text(self, filepath: str, query: str, context_limit: int = 120) -> dict:
        clean_query = str(query or "").strip()
        if not clean_query:
            return {"items": [], "total_matches": 0}
        needle = clean_query.lower()
        chapters = self.get_chapters(filepath)
        results: list[dict] = []
        total = 0
        for chapter in chapters:
            haystack = chapter.text or ""
            lower = haystack.lower()
            start = 0
            chapter_matches = 0
            while True:
                pos = lower.find(needle, start)
                if pos < 0:
                    break
                total += 1
                chapter_matches += 1
                if chapter_matches <= 5:
                    left = max(0, pos - context_limit)
                    right = min(len(haystack), pos + len(clean_query) + context_limit)
                    snippet = haystack[left:right].strip()
                    anchor = self._anchor_for_position(chapter, pos)
                    results.append(
                        {
                            "chapter_index": chapter.index,
                            "chapter_href": chapter.href,
                            "chapter_title": chapter.title,
                            "anchor": anchor,
                            "location": f"{chapter.href}#{anchor}" if anchor else chapter.href,
                            "snippet": snippet,
                            "more_count": 0,
                        }
                    )
                start = pos + max(1, len(needle))
        return {"items": results[:80], "total_matches": total}

    def _anchor_for_position(self, chapter: EpubChapter, text_pos: int) -> str:
        if not chapter.anchors:
            return ""
        if len(chapter.anchors) == 1:
            return str(chapter.anchors[0].get("anchor", "") or "")
        text_len = max(1, len(chapter.text or ""))
        idx = min(len(chapter.anchors) - 1, int((max(0, text_pos) / text_len) * len(chapter.anchors)))
        return str(chapter.anchors[idx].get("anchor", "") or "")

    def iter_text_chunks(
        self,
        filepath: str,
        *,
        chunk_size: int,
        chunk_overlap: int,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        cancel_callback: Optional[Callable[[], bool]] = None,
        wait_callback: Optional[Callable[[], None]] = None,
    ) -> list[dict]:
        chapters = self.get_chapters(filepath)
        chunks: list[dict] = []
        chunk_index = 0
        for idx, chapter in enumerate(chapters):
            if callable(wait_callback):
                wait_callback()
            if callable(cancel_callback) and cancel_callback():
                raise RuntimeError("Vector indexing task was cancelled")

            parts = self._split_text(chapter.text, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
            anchor = str(chapter.anchors[0].get("anchor", "") or "") if chapter.anchors else ""
            for part in parts:
                chunks.append(
                    {
                        "text": part,
                        "page": 0,
                        "document_format": "epub",
                        "chunk_index": chunk_index,
                        "chapter_href": chapter.href,
                        "chapter_title": chapter.title,
                        "anchor": anchor,
                    }
                )
                chunk_index += 1
            if callable(progress_callback):
                progress_callback(idx + 1, len(chapters))
        return chunks

    def _split_text(self, text: str, chunk_size: int, chunk_overlap: int) -> list[str]:
        normalized = " ".join(str(text or "").split())
        if not normalized:
            return []
        size = max(200, int(chunk_size or 800))
        overlap = max(0, min(int(chunk_overlap or 120), size - 50))
        chunks: list[str] = []
        cursor = 0
        while cursor < len(normalized):
            end = min(len(normalized), cursor + size)
            part = normalized[cursor:end].strip()
            if part:
                chunks.append(part)
            if end >= len(normalized):
                break
            cursor = max(cursor + 1, end - overlap)
        return chunks

    def _reader_css(self) -> str:
        return """
:root { color-scheme: light dark; }
:root {
  --slicead-scrollbar-thumb: rgba(107, 114, 128, 0.86);
  --slicead-scrollbar-track: transparent;
  --slicead-chapter-gap: 56px;
}
::-webkit-scrollbar { width: 12px; height: 12px; background: var(--slicead-scrollbar-track); }
::-webkit-scrollbar:horizontal { height: 0; background: transparent; }
html.slicead-horizontal-scrollbar-visible::-webkit-scrollbar:horizontal,
body.slicead-horizontal-scrollbar-visible::-webkit-scrollbar:horizontal { height: 12px; }
::-webkit-scrollbar-thumb {
  background: var(--slicead-scrollbar-thumb);
  border-radius: 6px;
  min-height: 25px;
}
::-webkit-scrollbar-thumb:horizontal {
  min-width: 25px;
  background: transparent;
}
html.slicead-horizontal-scrollbar-visible::-webkit-scrollbar-thumb:horizontal,
body.slicead-horizontal-scrollbar-visible::-webkit-scrollbar-thumb:horizontal {
  background: var(--slicead-scrollbar-thumb);
}
::-webkit-scrollbar-track { background: var(--slicead-scrollbar-track); }
::-webkit-scrollbar-track:horizontal { background: transparent; }
body {
  margin: 0;
  background: #f7f3ea;
  color: #242424;
  font-family: "Segoe UI", "Noto Sans", "Helvetica Neue", Arial, sans-serif;
  line-height: 1.72;
}
#slicead-reader {
  box-sizing: border-box;
  max-width: 860px;
  min-height: 100vh;
  margin: 0 auto;
  padding: 56px 56px 120px;
  background: #fffaf0;
}
body.slicead-reader-discrete #slicead-reader {
  min-height: 100vh;
}
body.slicead-reader-continuous .slicead-chapter {
  margin-bottom: var(--slicead-chapter-gap);
}
body.slicead-reader-discrete .slicead-chapter {
  min-height: calc(100vh - 176px);
  margin-bottom: 0;
}
.slicead-reader-loading {
  padding: 36px 0;
  color: rgba(36,36,36,0.55);
  font-size: 0.95rem;
}
.slicead-chapter-title {
  margin: 0 0 24px;
  padding-bottom: 10px;
  border-bottom: 1px solid rgba(0,0,0,0.08);
  font-size: 1.6rem;
  line-height: 1.35;
}
p, li, blockquote, pre { font-size: 1.05rem; }
img, svg { max-width: 100%; height: auto; }
a { color: #2d67c4; text-decoration: none; }
a:hover { text-decoration: underline; }
.slicead-search-flash { outline: 3px solid rgba(79, 134, 247, 0.42); border-radius: 4px; }
.slicead-ann-highlight { background: var(--slicead-ann-color, rgba(255, 220, 80, 0.55)); border-radius: 2px; }
.slicead-ann-underline {
  text-decoration: underline;
  text-decoration-color: var(--slicead-ann-color, #f59e0b);
  text-decoration-thickness: 0.12em;
}
#slicead-selection-toolbar {
  position: absolute;
  z-index: 9999;
  display: flex;
  gap: 6px;
  padding: 6px;
  background: rgba(28, 31, 38, 0.94);
  border-radius: 8px;
  box-shadow: 0 8px 24px rgba(0,0,0,0.18);
}
#slicead-selection-toolbar[hidden] { display: none; }
#slicead-selection-toolbar button {
  border: 0;
  border-radius: 6px;
  padding: 5px 8px;
  background: rgba(255,255,255,0.12);
  color: #fff;
  cursor: pointer;
}
@media (max-width: 720px) {
  #slicead-reader { padding: 32px 22px 90px; }
}
@media (prefers-color-scheme: dark) {
  body { background: #202228; color: #e6e2d9; }
  #slicead-reader { background: #24262d; }
  .slicead-reader-loading { color: rgba(230,226,217,0.55); }
  .slicead-chapter-title { border-bottom-color: rgba(255,255,255,0.10); }
  a { color: #8bb9ff; }
}
"""

    def _reader_js(self) -> str:
        return r"""
(function () {
  let bridge = null;
  let lastLocation = "";
  let locationTimer = null;
  const reader = document.getElementById("slicead-reader");
  const toolbar = document.getElementById("slicead-selection-toolbar");
  const chapters = Array.isArray(window.__SLICEAD_EPUB_CHAPTERS__) ? window.__SLICEAD_EPUB_CHAPTERS__ : [];
  const readerConfig = window.__SLICEAD_EPUB_CONFIG__ || {};
  const defaultPrimary = [79, 134, 247, 220];
  const defaultNeutral = [107, 114, 128, 220];
  let scrollbarPrimary = defaultPrimary.slice();
  let scrollbarNeutral = defaultNeutral.slice();
  let horizontalScrollbarHideTimer = null;
  let readerMode = readerConfig.readerMode === "discrete" ? "discrete" : "continuous";
  let currentChapterIndex = 0;
  let loadedStart = 0;
  let loadedEnd = -1;
  let storedAnnotations = [];
  let initialized = false;
  const continuousBefore = 1;
  const continuousAfter = 2;

  function cssEscape(value) {
    if (window.CSS && CSS.escape) return CSS.escape(value);
    return String(value || "").replace(/["\\]/g, "\\$&");
  }

  function clampChapterIndex(index) {
    if (!chapters.length) return 0;
    const parsed = Number.parseInt(index, 10);
    if (Number.isNaN(parsed)) return 0;
    return Math.max(0, Math.min(chapters.length - 1, parsed));
  }

  function chapterIndexForHref(href) {
    const clean = String(href || "").split("#", 1)[0];
    if (!clean) return 0;
    const idx = chapters.findIndex(function (chapter) {
      return String(chapter.href || "") === clean;
    });
    return idx >= 0 ? idx : 0;
  }

  function setReaderModeClass() {
    document.body.classList.toggle("slicead-reader-discrete", readerMode === "discrete");
    document.body.classList.toggle("slicead-reader-continuous", readerMode !== "discrete");
    document.documentElement.style.setProperty(
      "--slicead-chapter-gap",
      Math.max(0, Number.parseInt(readerConfig.pageSpacing || 10, 10) || 0) + "px"
    );
  }

  function createChapterSection(index) {
    const chapter = chapters[clampChapterIndex(index)] || {};
    const section = document.createElement("section");
    section.className = "slicead-chapter";
    section.setAttribute("data-slicead-chapter", String(chapter.href || ""));
    section.setAttribute("data-slicead-chapter-index", String(clampChapterIndex(index)));
    const title = document.createElement("h1");
    title.className = "slicead-chapter-title";
    title.textContent = String(chapter.title || "Chapter");
    section.appendChild(title);
    const body = document.createElement("div");
    body.className = "slicead-chapter-body";
    body.innerHTML = String(chapter.html || "");
    section.appendChild(body);
    return section;
  }

  function applyStoredAnnotations() {
    if (!storedAnnotations.length) return;
    storedAnnotations.forEach(applyAnnotation);
  }

  function renderDiscrete(index, options) {
    if (!reader) return;
    const opts = options || {};
    currentChapterIndex = clampChapterIndex(index);
    reader.replaceChildren(createChapterSection(currentChapterIndex));
    loadedStart = currentChapterIndex;
    loadedEnd = currentChapterIndex;
    applyStoredAnnotations();
    if (opts.toBottom) window.scrollTo(0, Math.max(0, document.documentElement.scrollHeight - window.innerHeight));
    else window.scrollTo(0, 0);
    scheduleLocationReport();
  }

  function appendChapter(index, where) {
    if (!reader || index < 0 || index >= chapters.length) return false;
    if (document.querySelector('.slicead-chapter[data-slicead-chapter-index="' + index + '"]')) return false;
    const section = createChapterSection(index);
    if (where === "before" && reader.firstChild) reader.insertBefore(section, reader.firstChild);
    else reader.appendChild(section);
    return true;
  }

  function renderContinuousAround(index, options) {
    if (!reader) return;
    const opts = options || {};
    const target = clampChapterIndex(index);
    const start = Math.max(0, target - continuousBefore);
    const end = Math.min(chapters.length - 1, target + continuousAfter);
    reader.replaceChildren();
    for (let i = start; i <= end; i += 1) appendChapter(i, "after");
    loadedStart = start;
    loadedEnd = end;
    currentChapterIndex = target;
    applyStoredAnnotations();
    if (opts.keepTop) return;
    const targetSection = document.querySelector('.slicead-chapter[data-slicead-chapter-index="' + target + '"]');
    if (targetSection) targetSection.scrollIntoView({ block: "start", behavior: "auto" });
    scheduleLocationReport();
  }

  function ensureContinuousLoadedForIndex(index) {
    if (readerMode === "discrete") return;
    const target = clampChapterIndex(index);
    if (target >= loadedStart && target <= loadedEnd) return;
    renderContinuousAround(target);
  }

  function maybeExtendContinuousWindow() {
    if (readerMode !== "continuous" || !chapters.length) return;
    const doc = document.documentElement;
    const scrollBottom = window.scrollY + window.innerHeight;
    const nearBottom = scrollBottom >= doc.scrollHeight - Math.max(360, window.innerHeight * 0.7);
    const nearTop = window.scrollY <= Math.max(240, window.innerHeight * 0.35);
    if (nearBottom && loadedEnd < chapters.length - 1) {
      const nextEnd = Math.min(chapters.length - 1, loadedEnd + 2);
      for (let i = loadedEnd + 1; i <= nextEnd; i += 1) appendChapter(i, "after");
      loadedEnd = nextEnd;
      applyStoredAnnotations();
    }
    if (nearTop && loadedStart > 0) {
      const beforeHeight = doc.scrollHeight;
      const previousStart = Math.max(0, loadedStart - 2);
      for (let i = loadedStart - 1; i >= previousStart; i -= 1) appendChapter(i, "before");
      loadedStart = previousStart;
      applyStoredAnnotations();
      const delta = doc.scrollHeight - beforeHeight;
      if (delta > 0) window.scrollTo(0, window.scrollY + delta);
    }
  }

  function initializeReader() {
    if (initialized) return;
    initialized = true;
    setReaderModeClass();
    const parsed = parseLocation(readerConfig.initialLocation || "");
    const index = chapterIndexForHref(parsed.chapter);
    if (readerMode === "discrete") renderDiscrete(index);
    else renderContinuousAround(index);
    if (readerConfig.initialLocation) {
      window.setTimeout(function () { window.sliceadJumpToLocation(readerConfig.initialLocation, false); }, 30);
    }
  }

  function allAnchors() {
    return Array.from(document.querySelectorAll("[data-slicead-anchor]"));
  }

  function currentAnchorElement() {
    const y = window.scrollY + 24;
    let best = null;
    for (const el of allAnchors()) {
      const top = el.getBoundingClientRect().top + window.scrollY;
      if (top <= y) best = el;
      if (top > y) break;
    }
    return best || allAnchors()[0] || null;
  }

  function makeLocation(el) {
    if (!el) return "";
    const chapter = el.getAttribute("data-slicead-chapter") || "";
    const anchor = el.getAttribute("data-slicead-anchor") || el.id || "";
    const chapterIndexText = el.closest(".slicead-chapter") ? el.closest(".slicead-chapter").getAttribute("data-slicead-chapter-index") : "";
    if (chapterIndexText !== "") currentChapterIndex = clampChapterIndex(chapterIndexText);
    const maxScroll = Math.max(1, document.documentElement.scrollHeight - window.innerHeight);
    const ratio = Math.max(0, Math.min(1, window.scrollY / maxScroll)).toFixed(4);
    return chapter + (anchor ? "#" + anchor : "") + "@" + ratio;
  }

  function reportLocation() {
    const loc = makeLocation(currentAnchorElement());
    if (!loc || loc === lastLocation) return;
    lastLocation = loc;
    if (bridge && bridge.reportLocation) bridge.reportLocation(loc);
  }

  function setHorizontalScrollbarVisible(visible) {
    document.documentElement.classList.toggle("slicead-horizontal-scrollbar-visible", !!visible);
    if (document.body) {
      document.body.classList.toggle("slicead-horizontal-scrollbar-visible", !!visible);
    }
  }

  function scheduleHorizontalScrollbarHide() {
    if (horizontalScrollbarHideTimer) window.clearTimeout(horizontalScrollbarHideTimer);
    horizontalScrollbarHideTimer = window.setTimeout(function () {
      setHorizontalScrollbarVisible(false);
    }, 650);
  }

  function handleHorizontalScrollbarPointer(event) {
    const y = Number(event.clientY || 0);
    const distanceFromBottom = window.innerHeight - y;
    const showThreshold = 28;
    const hideThreshold = 52;
    const isVisible = document.documentElement.classList.contains("slicead-horizontal-scrollbar-visible");
    const hasHorizontalOverflow = Math.max(document.documentElement.scrollWidth, document.body ? document.body.scrollWidth : 0) >
      Math.min(document.documentElement.clientWidth || window.innerWidth, window.innerWidth) + 2;
    if (distanceFromBottom <= showThreshold && hasHorizontalOverflow) {
      setHorizontalScrollbarVisible(true);
      scheduleHorizontalScrollbarHide();
    } else if (isVisible && distanceFromBottom > hideThreshold) {
      setHorizontalScrollbarVisible(false);
    } else if (!isVisible) {
      setHorizontalScrollbarVisible(false);
    }
  }

  function scheduleLocationReport() {
    maybeExtendContinuousWindow();
    clearTimeout(locationTimer);
    locationTimer = setTimeout(reportLocation, 120);
    updateScrollbarColor();
  }

  function parseColor(value, fallback) {
    const text = String(value || "").trim();
    let match = text.match(/^#([0-9a-f]{6})$/i);
    if (match) {
      const raw = match[1];
      return [parseInt(raw.slice(0, 2), 16), parseInt(raw.slice(2, 4), 16), parseInt(raw.slice(4, 6), 16), 220];
    }
    match = text.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)/i);
    if (match) {
      const alpha = match[4] === undefined ? 220 : Math.max(0, Math.min(255, Math.round(parseFloat(match[4]) * 255)));
      return [parseInt(match[1], 10), parseInt(match[2], 10), parseInt(match[3], 10), alpha];
    }
    return fallback.slice();
  }

  function blend(base, target, t) {
    const strength = Math.max(0, Math.min(1, t));
    return base.map(function (value, index) {
      return Math.round(value + (target[index] - value) * strength);
    });
  }

  function updateScrollbarColor() {
    const maxScroll = Math.max(1, document.documentElement.scrollHeight - window.innerHeight);
    const ratio = Math.max(0, Math.min(1, window.scrollY / maxScroll));
    const edge = 0.10;
    let edgeStrength = 0;
    if (ratio <= edge) edgeStrength = (edge - ratio) / edge;
    else if (ratio >= 1 - edge) edgeStrength = (ratio - (1 - edge)) / edge;
    const fastStrength = edgeStrength > 0 ? Math.min(1, 0.5 + 0.5 * edgeStrength) : 0;
    const color = blend(scrollbarNeutral, scrollbarPrimary, fastStrength);
    document.documentElement.style.setProperty(
      "--slicead-scrollbar-thumb",
      "rgba(" + color[0] + ", " + color[1] + ", " + color[2] + ", " + (color[3] / 255).toFixed(3) + ")"
    );
  }

  function parseLocation(location) {
    const raw = String(location || "");
    const at = raw.split("@");
    const main = at[0] || "";
    const ratio = at.length > 1 ? parseFloat(at[1]) : NaN;
    const hash = main.indexOf("#");
    if (hash >= 0) {
      return { chapter: main.slice(0, hash), anchor: main.slice(hash + 1), ratio: ratio };
    }
    return { chapter: main, anchor: "", ratio: ratio };
  }

  function findLocationElement(location) {
    const parsed = parseLocation(location);
    const targetIndex = chapterIndexForHref(parsed.chapter);
    if (parsed.chapter) {
      if (readerMode === "discrete" && targetIndex !== currentChapterIndex) {
        renderDiscrete(targetIndex);
      } else if (readerMode === "continuous") {
        ensureContinuousLoadedForIndex(targetIndex);
      }
    }
    if (parsed.chapter && parsed.anchor) {
      return document.querySelector(
        '[data-slicead-chapter="' + cssEscape(parsed.chapter) + '"][data-slicead-anchor="' + cssEscape(parsed.anchor) + '"]'
      ) || document.getElementById(parsed.anchor);
    }
    if (parsed.anchor) {
      return document.querySelector('[data-slicead-anchor="' + cssEscape(parsed.anchor) + '"]') || document.getElementById(parsed.anchor);
    }
    if (parsed.chapter) {
      return document.querySelector('[data-slicead-chapter="' + cssEscape(parsed.chapter) + '"]');
    }
    return null;
  }

  window.sliceadJumpToLocation = function (location, flash) {
    const parsed = parseLocation(location);
    const target = findLocationElement(location);
    if (target) {
      target.scrollIntoView({ block: "start", behavior: "auto" });
      if (flash) {
        target.classList.add("slicead-search-flash");
        setTimeout(function () { target.classList.remove("slicead-search-flash"); }, 1400);
      }
      reportLocation();
      return true;
    }
    if (!Number.isNaN(parsed.ratio)) {
      const maxScroll = Math.max(1, document.documentElement.scrollHeight - window.innerHeight);
      window.scrollTo(0, Math.max(0, parsed.ratio * maxScroll));
      reportLocation();
      return true;
    }
    return false;
  };

  function closestAnchor(node) {
    let el = node && (node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement);
    while (el && el !== document.body) {
      if (el.hasAttribute && el.hasAttribute("data-slicead-anchor")) return el;
      el = el.parentElement;
    }
    return currentAnchorElement();
  }

  function selectionPayload() {
    const sel = window.getSelection();
    const quote = sel ? String(sel.toString() || "").trim() : "";
    if (!sel || sel.rangeCount === 0 || !quote) return { quote: "", payload: {} };
    const range = sel.getRangeAt(0);
    const startEl = closestAnchor(range.startContainer);
    const endEl = closestAnchor(range.endContainer);
    const startText = startEl ? (startEl.innerText || "") : "";
    const offset = startText.indexOf(quote);
    return {
      quote: quote,
      payload: {
        location: makeLocation(startEl),
        chapter_href: startEl ? (startEl.getAttribute("data-slicead-chapter") || "") : "",
        start_anchor: startEl ? (startEl.getAttribute("data-slicead-anchor") || startEl.id || "") : "",
        end_anchor: endEl ? (endEl.getAttribute("data-slicead-anchor") || endEl.id || "") : "",
        start_offset: Math.max(0, offset),
        end_offset: Math.max(0, offset) + quote.length,
        quote: quote
      }
    };
  }

  function reportSelection() {
    const info = selectionPayload();
    if (bridge && bridge.reportSelection) {
      bridge.reportSelection(info.quote || "", JSON.stringify(info.payload || {}));
    }
  }

  function selectionPayloadJson() {
    const info = selectionPayload();
    if (bridge && bridge.reportSelection) {
      bridge.reportSelection(info.quote || "", JSON.stringify(info.payload || {}));
    }
    return JSON.stringify(info || { quote: "", payload: {} });
  }

  function showSelectionToolbar() {
    const sel = window.getSelection();
    if (!toolbar || !sel || sel.rangeCount === 0 || !String(sel.toString() || "").trim()) {
      if (toolbar) toolbar.hidden = true;
      reportSelection();
      return;
    }
    const rect = sel.getRangeAt(0).getBoundingClientRect();
    toolbar.style.left = Math.max(8, rect.left + window.scrollX) + "px";
    toolbar.style.top = Math.max(8, rect.top + window.scrollY - 42) + "px";
    toolbar.hidden = false;
    reportSelection();
  }

  function annotationColor(value, fallback) {
    const text = String(value || "").trim();
    if (/^#[0-9a-f]{3,8}$/i.test(text)) return text;
    if (/^rgba?\(\s*\d+\s*,\s*\d+\s*,\s*\d+(?:\s*,\s*[\d.]+)?\s*\)$/i.test(text)) return text;
    return fallback;
  }

  function wrapSelection(kind, color) {
    const info = selectionPayload();
    if (!info.quote) return;
    const annId = "epub-ann-" + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
    const annType = kind === "underline" ? "underline" : "highlight";
    const annColor = annotationColor(color, annType === "underline" ? "#f59e0b" : "rgba(255, 220, 80, 0.55)");
    const sel = window.getSelection();
    if (sel && sel.rangeCount > 0) {
      try {
        const span = document.createElement("span");
        span.className = annType === "underline" ? "slicead-ann-underline" : "slicead-ann-highlight";
        span.style.setProperty("--slicead-ann-color", annColor);
        span.setAttribute("data-slicead-ann-id", annId);
        sel.getRangeAt(0).surroundContents(span);
        sel.removeAllRanges();
      } catch (err) {
        // Complex cross-node selections are still persisted and reapplied by quote lookup on reload.
      }
    }
    const payload = Object.assign({}, info.payload, {
      id: annId,
      type: annType,
      color: annColor
    });
    if (bridge && bridge.addAnnotation) bridge.addAnnotation(JSON.stringify(payload));
    if (toolbar) toolbar.hidden = true;
    if (bridge && bridge.reportSelection) bridge.reportSelection("", "{}");
  }

  function wrapTextNodeRange(textNode, start, end, className, annId, color) {
    const range = document.createRange();
    range.setStart(textNode, start);
    range.setEnd(textNode, end);
    const span = document.createElement("span");
    span.className = className;
    if (color) span.style.setProperty("--slicead-ann-color", color);
    span.setAttribute("data-slicead-ann-id", annId);
    range.surroundContents(span);
  }

  function applyAnnotation(ann) {
    if (!ann || !ann.quote || !ann.start_anchor) return;
    if (document.querySelector('[data-slicead-ann-id="' + cssEscape(ann.id || "") + '"]')) return;
    const block = document.querySelector('[data-slicead-anchor="' + cssEscape(ann.start_anchor) + '"]');
    if (!block) return;
    const quote = String(ann.quote || "");
    const walker = document.createTreeWalker(block, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
      const idx = String(node.nodeValue || "").indexOf(quote);
      if (idx >= 0) {
        try {
          wrapTextNodeRange(
            node,
            idx,
            idx + quote.length,
            ann.type === "underline" ? "slicead-ann-underline" : "slicead-ann-highlight",
            ann.id || ("epub-ann-loaded-" + Math.random().toString(36).slice(2)),
            annotationColor(ann.color, ann.type === "underline" ? "#f59e0b" : "rgba(255, 220, 80, 0.55)")
          );
        } catch (err) {}
        return;
      }
    }
  }

  window.sliceadApplyAnnotations = function (annotationsJson) {
    let annotations = [];
    try { annotations = JSON.parse(annotationsJson || "[]"); } catch (err) { annotations = []; }
    storedAnnotations = Array.isArray(annotations) ? annotations : [];
    applyStoredAnnotations();
  };

  window.sliceadGetSelectionForHost = function () {
    return selectionPayloadJson();
  };

  window.sliceadCopySelection = function () {
    const info = selectionPayload();
    if (bridge && bridge.reportSelection) {
      bridge.reportSelection(info.quote || "", JSON.stringify(info.payload || {}));
    }
    return info.quote || "";
  };

  window.sliceadAnnotateSelection = function (kind, color) {
    wrapSelection(kind === "underline" ? "underline" : "highlight", color || "");
    return true;
  };

  window.sliceadClearSelection = function () {
    const sel = window.getSelection();
    if (sel) sel.removeAllRanges();
    if (toolbar) toolbar.hidden = true;
    if (bridge && bridge.reportSelection) bridge.reportSelection("", "{}");
    return true;
  };

  window.sliceadSetScrollbarTheme = function (primary, neutral) {
    scrollbarPrimary = parseColor(primary, defaultPrimary);
    scrollbarNeutral = parseColor(neutral, defaultNeutral);
    updateScrollbarColor();
  };

  window.sliceadSetReaderMode = function (mode, pageSpacing) {
    const cleanMode = String(mode || "").toLowerCase() === "discrete" ? "discrete" : "continuous";
    const currentLoc = makeLocation(currentAnchorElement()) || readerConfig.initialLocation || "";
    const parsed = parseLocation(currentLoc);
    const targetIndex = chapterIndexForHref(parsed.chapter);
    readerMode = cleanMode;
    if (pageSpacing !== undefined && pageSpacing !== null) {
      const parsedSpacing = Number.parseInt(pageSpacing, 10);
      if (!Number.isNaN(parsedSpacing)) readerConfig.pageSpacing = Math.max(0, Math.min(160, parsedSpacing));
    }
    setReaderModeClass();
    if (readerMode === "discrete") renderDiscrete(targetIndex);
    else renderContinuousAround(targetIndex);
    if (currentLoc) window.setTimeout(function () { window.sliceadJumpToLocation(currentLoc, false); }, 20);
    return true;
  };

  window.sliceadStepPage = function (direction) {
    const dir = Number(direction || 0) < 0 ? -1 : 1;
    if (readerMode !== "discrete") {
      window.scrollBy(0, Math.round(window.innerHeight * 0.86) * dir);
      return true;
    }
    const doc = document.documentElement;
    const maxY = Math.max(0, doc.scrollHeight - window.innerHeight);
    if (dir > 0) {
      if (window.scrollY < maxY - 24) {
        window.scrollBy(0, Math.round(window.innerHeight * 0.86));
      } else if (currentChapterIndex < chapters.length - 1) {
        renderDiscrete(currentChapterIndex + 1);
      }
    } else {
      if (window.scrollY > 24) {
        window.scrollBy(0, -Math.round(window.innerHeight * 0.86));
      } else if (currentChapterIndex > 0) {
        renderDiscrete(currentChapterIndex - 1, { toBottom: true });
      }
    }
    return true;
  };

  document.addEventListener("scroll", scheduleLocationReport, { passive: true });
  document.addEventListener("mousemove", handleHorizontalScrollbarPointer, { passive: true });
  document.addEventListener("mouseleave", function () { setHorizontalScrollbarVisible(false); }, { passive: true });
  document.addEventListener("selectionchange", function () { setTimeout(showSelectionToolbar, 80); });
  document.addEventListener("click", function (event) {
    const link = event.target.closest && event.target.closest("a[data-slicead-location]");
    if (!link) return;
    event.preventDefault();
    const loc = link.getAttribute("data-slicead-location") || "";
    if (bridge && bridge.requestJump) bridge.requestJump(loc);
    window.sliceadJumpToLocation(loc, true);
  });
  if (toolbar) {
    toolbar.addEventListener("mousedown", function (event) { event.preventDefault(); });
    toolbar.addEventListener("click", function (event) {
      const btn = event.target.closest && event.target.closest("button[data-kind]");
      if (btn) wrapSelection(btn.getAttribute("data-kind"));
    });
  }

  initializeReader();

  if (window.qt && qt.webChannelTransport) {
    new QWebChannel(qt.webChannelTransport, function (channel) {
      bridge = channel.objects.sliceadBridge;
      reportLocation();
    });
  }
  window.addEventListener("load", function () { setTimeout(function () { updateScrollbarColor(); reportLocation(); }, 100); });
})();
"""
