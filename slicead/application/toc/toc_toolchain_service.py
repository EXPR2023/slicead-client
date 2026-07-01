import re
from collections import Counter
from typing import Any, Callable

import fitz

from slicead.infrastructure.pdf_service import PdfService


ProgressCallback = Callable[[str], None]


class TocToolchainService:
    """Deterministic TOC extraction and page calibration helpers.

    The service intentionally avoids LLM image recognition. It works from the
    PDF text layer and exact title search first; callers can combine the
    returned low-confidence results with RAG/vector tools at the LLM layer.
    """

    _PAGE_SUFFIX_RE = re.compile(
        r"^(?P<title>.+?)(?P<sep>\.{2,}|…+|·{2,}|-{2,}|_{2,}|[:：]|\s+)\s*(?P<page>\d{1,4})\s*$"
    )
    _COMPACT_PAGE_SUFFIX_RE = re.compile(r"^(?P<title>.+\D)(?P<page>\d{1,4})\s*$")
    _PAREN_PAGE_RE = re.compile(r"[（(]\s*(\d{1,4})\s*[）)]")
    _CHINESE_HEADING_START_RE = re.compile(r"第[一二三四五六七八九十百千万零〇两\d]+[篇章部编卷节]")
    _DOTTED_NUMBER_RE = re.compile(r"^\s*(\d+(?:\.\d+)+)")
    _SIMPLE_NUMBER_RE = re.compile(r"^\s*(\d+)[\s.、．)]")
    _CHINESE_PART_RE = re.compile(r"^\s*第[一二三四五六七八九十百千万零〇两\d]+[篇部卷编]")
    _CHINESE_CHAPTER_RE = re.compile(r"^\s*第[一二三四五六七八九十百千万零〇两\d]+章")
    _CHINESE_SECTION_RE = re.compile(r"^\s*第[一二三四五六七八九十百千万零〇两\d]+节")
    _CHINESE_LIST_RE = re.compile(r"^\s*[（(]?[一二三四五六七八九十]+[、.)）]")

    def __init__(self, pdf_service: PdfService | None = None):
        self.pdf_service = pdf_service or PdfService()

    def parse_page_range(self, page_range: Any, total_pages: int) -> list[int]:
        text = str(page_range or "").strip()
        if not text:
            text = "1-10"
        pages: set[int] = set()
        for part in re.split(r"[,，;；]\s*", text):
            part = part.strip()
            if not part:
                continue
            if re.search(r"[-~至]", part):
                bits = [item for item in re.split(r"[-~至]", part, maxsplit=1) if item.strip()]
                if len(bits) != 2:
                    continue
                try:
                    start = int(bits[0])
                    end = int(bits[1])
                except Exception:
                    continue
                if end < start:
                    start, end = end, start
                for page in range(start, end + 1):
                    if 1 <= page <= total_pages:
                        pages.add(page)
                continue
            try:
                page = int(part)
            except Exception:
                continue
            if 1 <= page <= total_pages:
                pages.add(page)
        return sorted(pages)

    def extract_lines(
        self,
        filepath: str,
        page_range: Any = "1-10",
        *,
        max_lines: int = 800,
        progress_callback: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        clean_path = str(filepath or "").strip()
        if not clean_path:
            return {"ok": False, "message": "filepath is required", "lines": []}

        doc = fitz.open(clean_path)
        try:
            total_pages = int(doc.page_count or 0)
            pages = self.parse_page_range(page_range, total_pages)
            if not pages:
                return {"ok": False, "message": "page_range is empty or out of range", "lines": []}

            lines: list[dict[str, Any]] = []
            for physical_page in pages:
                if callable(progress_callback):
                    progress_callback(f"正在解析目录候选页 {physical_page}...")
                page = doc[physical_page - 1]
                lines.extend(self._extract_page_lines(page, physical_page))
                if len(lines) >= max_lines:
                    lines = lines[:max_lines]
                    break

            return {
                "ok": True,
                "page_range": str(page_range or ""),
                "pages": pages,
                "total_pages": total_pages,
                "method": "pdf_text_words",
                "lines": lines,
                "count": len(lines),
            }
        finally:
            doc.close()

    def infer_entries(self, lines: Any) -> dict[str, Any]:
        raw_lines = [dict(item) for item in list(lines or []) if isinstance(item, dict)]
        entries: list[dict[str, Any]] = []
        for line in raw_lines:
            parsed = self._parse_toc_line(line)
            if parsed is not None:
                entries.append(parsed)
        compound_entries = self._parse_compound_toc_entries(raw_lines)
        if len(compound_entries) > len(entries):
            entries = compound_entries
        else:
            entries.extend(compound_entries)

        entries = self._dedupe_entries(entries)
        entries = self._assign_levels(entries)
        return {
            "ok": True,
            "entries": entries,
            "count": len(entries),
            "method": "line_suffix_page_and_layout_levels",
        }

    def _parse_compound_toc_entries(self, lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
        grouped: dict[int, list[dict[str, Any]]] = {}
        for line in lines:
            text = str(line.get("text", "") or "").strip()
            if not text:
                continue
            try:
                page = int(line.get("source_page", line.get("page", 0)) or 0)
            except Exception:
                page = 0
            grouped.setdefault(page, []).append(line)

        entries: list[dict[str, Any]] = []
        for page, page_lines in grouped.items():
            page_lines.sort(key=lambda item: (float(item.get("y0", 0.0) or 0.0), float(item.get("x0", 0.0) or 0.0)))
            combined = " ".join(
                str(item.get("text", "") or "").strip()
                for item in page_lines
                if str(item.get("text", "") or "").strip()
            )
            entries.extend(self._parse_compound_toc_text(combined, source_page=page))
        return entries

    def _parse_compound_toc_text(self, text: str, *, source_page: int = 0) -> list[dict[str, Any]]:
        normalized = self._normalize_toc_line_text(text)
        matches = list(self._PAREN_PAGE_RE.finditer(normalized))
        if len(matches) < 2:
            return []

        entries: list[dict[str, Any]] = []
        cursor = 0
        for index, match in enumerate(matches):
            raw_title = normalized[cursor:match.start()]
            cursor = match.end()
            title = self._normalize_compound_toc_title(raw_title)
            page = self._safe_int(match.group(1))
            if not title or page is None or page <= 0 or not self._looks_like_toc_title(title):
                continue
            entries.append(
                {
                    "title": title,
                    "printed_page": page,
                    "page": page,
                    "level": 1,
                    "level_confidence": 0.45,
                    "source_toc_page": int(source_page or 0),
                    "x0": 0.0,
                    "y0": float(index),
                    "raw_text": raw_title.strip(),
                    "parse_method": "compound_parenthesized_page",
                }
            )
        return entries

    def _normalize_compound_toc_title(self, title: str) -> str:
        text = str(title or "").strip()
        text = re.sub(r"\[[^\]]*第\s*\d+\s*页\]", " ", text)
        text = re.sub(r"^\s*\[[^\]]+\]\s*", " ", text)
        text = re.sub(r"^第\s*\d+\s*页", " ", text)
        text = re.sub(r"^[A-Za-z]{1,6}\s*\d+(?:\.\d+)?\s*/?\s*", " ", text)
        marker = re.search(r"(?:^|\s)(目录|contents)\s*", text, flags=re.IGNORECASE)
        if marker and marker.start() <= 40:
            text = text[marker.end():]
        text = re.sub(r"^(?:目录|contents)\s*", " ", text, flags=re.IGNORECASE)
        text = text.replace("\u3000", " ").replace("\xa0", " ")
        text = re.sub(r"\s+", " ", text).strip(" .·•…*_-—-")
        heading_matches = list(self._CHINESE_HEADING_START_RE.finditer(text))
        if len(heading_matches) > 1:
            text = text[heading_matches[-1].start():].strip()
        return self._normalize_toc_title(text)

    def calibrate_pages(
        self,
        filepath: str,
        entries: Any,
        *,
        max_anchors: int = 24,
        toc_page_range: Any = None,
        exclude_pages: Any = None,
        progress_callback: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        clean_entries = [dict(item) for item in list(entries or []) if isinstance(item, dict)]
        page_count = int(self.pdf_service.get_page_count(filepath) or 0)
        excluded_pages = self._coerce_page_set(exclude_pages)
        if toc_page_range is not None:
            excluded_pages.update(self.parse_page_range(toc_page_range, page_count))
        anchors: list[dict[str, Any]] = []

        for entry in clean_entries[: max(1, int(max_anchors or 24))]:
            title = str(entry.get("title", "") or "").strip()
            printed_page = self._safe_int(entry.get("printed_page", entry.get("page")))
            if not title or printed_page is None:
                continue
            if callable(progress_callback):
                progress_callback(f"正在用正文标题校准：{title[:24]}")
            hit_page = self._find_title_physical_page(filepath, title, exclude_pages=excluded_pages)
            if hit_page is None:
                continue
            anchors.append(
                {
                    "title": title,
                    "printed_page": printed_page,
                    "physical_page": hit_page,
                    "offset": hit_page - printed_page,
                    "source": "exact_title_search",
                }
            )

        default_offset = self._choose_default_offset(anchors)
        converted: list[dict[str, Any]] = []
        for entry in clean_entries:
            printed_page = self._safe_int(entry.get("printed_page", entry.get("page"))) or 1
            offset = self._offset_for_printed_page(printed_page, anchors, default_offset)
            physical_page = printed_page + offset
            if page_count > 0:
                physical_page = max(1, min(page_count, physical_page))
            converted_entry = dict(entry)
            converted_entry["printed_page"] = printed_page
            converted_entry["page"] = int(physical_page)
            converted_entry["page_confidence"] = 0.9 if anchors else 0.45
            converted.append(converted_entry)

        segments = self._build_offset_segments(anchors)
        warnings = self._detect_mapping_warnings(anchors)
        confidence = 0.9 if anchors and len({item["offset"] for item in anchors}) == 1 else (0.72 if anchors else 0.4)
        return {
            "ok": True,
            "converted_toc": converted,
            "anchors": anchors,
            "segments": segments,
            "warnings": warnings,
            "default_offset": default_offset,
            "confidence": confidence,
            "page_count": page_count,
        }

    def build_toc_draft(
        self,
        filepath: str,
        page_range: Any = "1-10",
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        extracted = self.extract_lines(filepath, page_range, progress_callback=progress_callback)
        if not extracted.get("ok"):
            return extracted
        inferred = self.infer_entries(extracted.get("lines", []))
        entries = inferred.get("entries", [])
        if not entries:
            return {
                "ok": True,
                "converted_toc": [],
                "entries": [],
                "lines": extracted.get("lines", []),
                "warnings": ["未从所选页码范围中识别到目录行。"],
                "confidence": 0.0,
            }
        calibrated = self.calibrate_pages(
            filepath,
            entries,
            toc_page_range=page_range,
            progress_callback=progress_callback,
        )
        calibrated["lines"] = extracted.get("lines", [])
        calibrated["entries"] = entries
        calibrated["page_range"] = str(page_range or "")
        return self.postprocess_toc_draft_result(calibrated, page_range)

    def postprocess_toc_draft_result(self, result: dict[str, Any], page_range: Any = "1-10") -> dict[str, Any]:
        payload = dict(result) if isinstance(result, dict) else {}
        converted = [dict(item) for item in list(payload.get("converted_toc", []) or []) if isinstance(item, dict)]
        warnings = [str(item) for item in list(payload.get("warnings", []) or []) if str(item).strip()]
        page_count = self._safe_int(payload.get("page_count")) or 0
        if page_count <= 0:
            page_count = self._infer_page_count_from_range_and_toc(page_range, converted)
        toc_pages = self.parse_page_range(page_range, page_count) if page_count > 0 else []
        toc_page_set = set(toc_pages)

        if converted and toc_page_set:
            first_content = self._first_content_toc_entry(converted)
            first_page = self._safe_int(first_content.get("page")) if first_content else None
            if first_content is not None and first_page in toc_page_set:
                warning = "第一条章节页码仍落在目录页范围内，页码映射可能未校准。"
                if warning not in warnings:
                    warnings.append(warning)
                current_conf = self._safe_float(payload.get("confidence"))
                payload["confidence"] = min(current_conf if current_conf is not None else 0.35, 0.35)
                page_conf = self._safe_float(first_content.get("page_confidence"))
                first_content["page_confidence"] = min(page_conf if page_conf is not None else 0.25, 0.25)
                first_content["page_warning"] = warning

            converted = self._prepend_directory_entry(converted, toc_pages)

        payload["converted_toc"] = converted
        payload["warnings"] = warnings
        if toc_pages:
            payload["toc_pages"] = toc_pages
        return payload

    def _extract_page_lines(self, page: fitz.Page, physical_page: int) -> list[dict[str, Any]]:
        words = page.get_text("words") or []
        grouped: dict[tuple[int, int], list] = {}
        for word in words:
            if not isinstance(word, (list, tuple)) or len(word) < 7:
                continue
            key = (int(word[5]), int(word[6]))
            grouped.setdefault(key, []).append(word)

        lines: list[dict[str, Any]] = []
        for (_block, _line), items in grouped.items():
            items.sort(key=lambda item: (float(item[0]), float(item[1])))
            text = self._join_words(items)
            if not text.strip():
                continue
            x0 = min(float(item[0]) for item in items)
            y0 = min(float(item[1]) for item in items)
            x1 = max(float(item[2]) for item in items)
            y1 = max(float(item[3]) for item in items)
            lines.append(
                {
                    "text": text.strip(),
                    "page": int(physical_page),
                    "source_page": int(physical_page),
                    "x0": x0,
                    "y0": y0,
                    "x1": x1,
                    "y1": y1,
                }
            )
        lines.sort(key=lambda item: (int(item["page"]), float(item["y0"]), float(item["x0"])))
        return lines

    def _join_words(self, words: list[tuple]) -> str:
        parts: list[str] = []
        previous_x1: float | None = None
        for word in words:
            text = str(word[4] or "")
            if not text:
                continue
            x0 = float(word[0])
            if previous_x1 is not None and x0 - previous_x1 > 7:
                parts.append(" ")
            parts.append(text)
            previous_x1 = float(word[2])
        return "".join(parts)

    def _parse_toc_line(self, line: dict[str, Any]) -> dict[str, Any] | None:
        text = str(line.get("text", "") or "").strip()
        if not text:
            return None
        text = self._normalize_toc_line_text(text)
        match = self._PAGE_SUFFIX_RE.match(text)
        if not match:
            match = self._COMPACT_PAGE_SUFFIX_RE.match(text)
            if not match:
                return None
        title = self._normalize_toc_title(match.group("title"))
        page = self._safe_int(match.group("page"))
        if not title or page is None or page <= 0 or not self._looks_like_toc_title(title):
            return None
        entry = {
            "title": title,
            "printed_page": page,
            "page": page,
            "level": 1,
            "level_confidence": 0.5,
            "source_toc_page": int(line.get("source_page", line.get("page", 0)) or 0),
            "x0": float(line.get("x0", 0.0) or 0.0),
            "y0": float(line.get("y0", 0.0) or 0.0),
            "raw_text": text,
        }
        return entry

    def _normalize_toc_title(self, title: str) -> str:
        normalized = re.sub(r"\s+", " ", str(title or "")).strip(" .·…\t")
        normalized = re.sub(r"^(\d+(?:\.\d+)*)(?=[A-Za-z\u4e00-\u9fff])", r"\1 ", normalized)
        return normalized

    def _normalize_toc_line_text(self, text: str) -> str:
        normalized = str(text or "").strip()
        normalized = normalized.replace("\u3000", " ").replace("\xa0", " ")
        normalized = normalized.replace("…", "...").replace("⋯", "...")
        normalized = re.sub(r"\s+", " ", normalized)
        return normalized

    def _looks_like_toc_title(self, title: str) -> bool:
        text = str(title or "").strip()
        if len(text) < 2:
            return False
        if text in {"自序", "序言", "前言", "绪言", "凡例", "后记", "跋"} or text.endswith("序言"):
            return True
        if re.fullmatch(r"[\d\s.、．:：()（）-]+", text):
            return False
        if any(
            pattern.match(text)
            for pattern in (
                self._DOTTED_NUMBER_RE,
                self._SIMPLE_NUMBER_RE,
                self._CHINESE_PART_RE,
                self._CHINESE_CHAPTER_RE,
                self._CHINESE_SECTION_RE,
                self._CHINESE_LIST_RE,
            )
        ):
            return True
        if re.match(r"^\s*\d+[A-Za-z\u4e00-\u9fff]", text):
            return True
        toc_words = (
            "chapter",
            "section",
            "part",
            "appendix",
            "appendices",
            "preface",
            "introduction",
            "contents",
            "目录",
            "绪论",
            "导论",
            "前言",
            "附录",
            "参考",
            "索引",
        )
        lowered = text.lower()
        if any(word in lowered for word in toc_words):
            return True
        return len(text) >= 4

    def _dedupe_entries(self, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        seen: set[tuple[str, int]] = set()
        for entry in entries:
            key = (self._normalize_title(entry.get("title")), int(entry.get("printed_page", 0) or 0))
            if key in seen:
                continue
            seen.add(key)
            result.append(entry)
        return result

    def _assign_levels(self, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not entries:
            return []
        clusters = self._indent_clusters([float(item.get("x0", 0.0) or 0.0) for item in entries])
        previous_level = 1
        for entry in entries:
            title = str(entry.get("title", "") or "")
            syntax_level, syntax_confidence = self._numbering_level(title)
            indent_level = self._indent_level(float(entry.get("x0", 0.0) or 0.0), clusters)
            if syntax_level is None:
                level = indent_level
                confidence = 0.65
                evidence = [f"indent_cluster:{indent_level}"]
            elif abs(int(syntax_level) - int(indent_level)) <= 1:
                level = syntax_level
                confidence = max(0.72, syntax_confidence)
                evidence = [f"numbering:{syntax_level}", f"indent_cluster:{indent_level}"]
            else:
                level = syntax_level
                confidence = 0.58
                evidence = [f"numbering:{syntax_level}", f"indent_conflict:{indent_level}"]
            if level > previous_level + 1:
                level = previous_level + 1
                evidence.append("level_jump_clamped")
                confidence = min(confidence, 0.62)
            entry["level"] = max(1, int(level))
            entry["level_confidence"] = round(float(confidence), 3)
            entry["level_evidence"] = evidence
            previous_level = int(entry["level"])
        return entries

    def _indent_clusters(self, values: list[float]) -> list[float]:
        clusters: list[float] = []
        for value in sorted(values):
            if not clusters or abs(value - clusters[-1]) > 18:
                clusters.append(value)
        return clusters or [0.0]

    def _indent_level(self, value: float, clusters: list[float]) -> int:
        distances = [(abs(value - cluster), index + 1) for index, cluster in enumerate(clusters)]
        distances.sort(key=lambda item: (item[0], item[1]))
        return int(distances[0][1]) if distances else 1

    def _numbering_level(self, title: str) -> tuple[int | None, float]:
        text = str(title or "").strip()
        dotted = self._DOTTED_NUMBER_RE.match(text)
        if dotted:
            return max(1, len(dotted.group(1).split("."))), 0.9
        if self._CHINESE_PART_RE.match(text):
            return 1, 0.86
        if self._CHINESE_CHAPTER_RE.match(text):
            return 1, 0.84
        if self._CHINESE_SECTION_RE.match(text):
            return 2, 0.78
        if self._CHINESE_LIST_RE.match(text):
            return 2, 0.72
        if self._SIMPLE_NUMBER_RE.match(text):
            return 1, 0.7
        return None, 0.0

    def _find_title_physical_page(self, filepath: str, title: str, *, exclude_pages: set[int] | None = None) -> int | None:
        excluded = {int(page) for page in (exclude_pages or set()) if self._safe_int(page)}
        candidates = self._title_queries(title)
        for query in candidates:
            try:
                result = self.pdf_service.search_text(filepath, query, context_limit=160)
            except Exception:
                result = {}
            items = result.get("items", []) if isinstance(result, dict) else []
            if not items:
                continue
            for item in items:
                try:
                    physical_page = int(item.get("page_index", 0) or 0) + 1
                except Exception:
                    continue
                if physical_page in excluded:
                    continue
                return physical_page
        return None

    def _title_queries(self, title: str) -> list[str]:
        clean = re.sub(r"\s+", " ", str(title or "").strip())
        stripped = re.sub(r"^\s*(?:\d+(?:\.\d+)*|第[一二三四五六七八九十百千万零〇两\d]+[章节篇部卷编])[\s.、．:：-]*", "", clean).strip()
        queries = [clean, stripped]
        return [item for index, item in enumerate(queries) if item and item not in queries[:index] and len(item) >= 2]

    def _choose_default_offset(self, anchors: list[dict[str, Any]]) -> int:
        if not anchors:
            return 0
        counts = Counter(int(item.get("offset", 0) or 0) for item in anchors)
        return int(counts.most_common(1)[0][0])

    def _offset_for_printed_page(self, printed_page: int, anchors: list[dict[str, Any]], default_offset: int) -> int:
        if not anchors:
            return int(default_offset)
        sorted_anchors = sorted(anchors, key=lambda item: int(item.get("printed_page", 0) or 0))
        previous = None
        for anchor in sorted_anchors:
            if int(anchor.get("printed_page", 0) or 0) <= printed_page:
                previous = anchor
                continue
            break
        if previous is not None:
            return int(previous.get("offset", default_offset) or default_offset)
        return int(sorted_anchors[0].get("offset", default_offset) or default_offset)

    def _build_offset_segments(self, anchors: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not anchors:
            return []
        ordered = sorted(anchors, key=lambda item: int(item.get("printed_page", 0) or 0))
        segments: list[dict[str, Any]] = []
        current = {
            "printed_start": int(ordered[0].get("printed_page", 0) or 0),
            "printed_end": int(ordered[0].get("printed_page", 0) or 0),
            "offset": int(ordered[0].get("offset", 0) or 0),
        }
        for anchor in ordered[1:]:
            printed = int(anchor.get("printed_page", 0) or 0)
            offset = int(anchor.get("offset", 0) or 0)
            if offset == current["offset"]:
                current["printed_end"] = printed
                continue
            segments.append(dict(current))
            current = {"printed_start": printed, "printed_end": printed, "offset": offset}
        segments.append(dict(current))
        return segments

    def _detect_mapping_warnings(self, anchors: list[dict[str, Any]]) -> list[str]:
        warnings: list[str] = []
        ordered = sorted(anchors, key=lambda item: int(item.get("printed_page", 0) or 0))
        for before, after in zip(ordered, ordered[1:]):
            printed_delta = int(after.get("printed_page", 0) or 0) - int(before.get("printed_page", 0) or 0)
            physical_delta = int(after.get("physical_page", 0) or 0) - int(before.get("physical_page", 0) or 0)
            if printed_delta <= 0 or physical_delta <= 0:
                continue
            if physical_delta < printed_delta:
                warnings.append(
                    f"印刷页 {before.get('printed_page')} 到 {after.get('printed_page')} 之间可能存在 PDF 缺页。"
                )
            elif physical_delta > printed_delta:
                warnings.append(
                    f"印刷页 {before.get('printed_page')} 到 {after.get('printed_page')} 之间可能存在插页或未编号页。"
                )
        return warnings

    def _normalize_title(self, title: Any) -> str:
        return re.sub(r"\s+", "", str(title or "").strip().lower())

    def _coerce_page_set(self, value: Any) -> set[int]:
        if value is None:
            return set()
        if isinstance(value, str):
            pages: set[int] = set()
            for part in re.split(r"[,，;；\s]+", value):
                page = self._safe_int(part)
                if page is not None and page > 0:
                    pages.add(page)
            return pages
        if isinstance(value, (int, float)):
            page = self._safe_int(value)
            return {page} if page is not None and page > 0 else set()
        pages: set[int] = set()
        try:
            iterable = list(value)
        except Exception:
            return set()
        for item in iterable:
            page = self._safe_int(item)
            if page is not None and page > 0:
                pages.add(page)
        return pages

    def _infer_page_count_from_range_and_toc(self, page_range: Any, converted: list[dict[str, Any]]) -> int:
        max_page = 0
        for match in re.finditer(r"\d+", str(page_range or "")):
            max_page = max(max_page, int(match.group(0)))
        for item in converted:
            page = self._safe_int(item.get("page"))
            if page is not None:
                max_page = max(max_page, page)
        return max_page

    def _first_content_toc_entry(self, converted: list[dict[str, Any]]) -> dict[str, Any] | None:
        for item in converted:
            title = self._normalize_title(item.get("title"))
            if title in {"目录", "contents", "tableofcontents"}:
                continue
            return item
        return None

    def _prepend_directory_entry(self, converted: list[dict[str, Any]], toc_pages: list[int]) -> list[dict[str, Any]]:
        if not toc_pages:
            return converted
        for item in converted:
            if self._normalize_title(item.get("title")) == "目录":
                return converted
        entry = {
            "title": "目录",
            "page": int(toc_pages[0]),
            "printed_page": int(toc_pages[0]),
            "level": 1,
            "level_confidence": 1.0,
            "page_confidence": 1.0,
            "source": "manual_toc_page_range",
        }
        return [entry, *converted]

    def _safe_int(self, value: Any) -> int | None:
        try:
            if value is None or str(value).strip() == "":
                return None
            return int(value)
        except Exception:
            return None

    def _safe_float(self, value: Any) -> float | None:
        try:
            if value is None or str(value).strip() == "":
                return None
            return float(value)
        except Exception:
            return None
