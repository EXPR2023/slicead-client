import os
import re
import shutil
import json
import sqlite3
from typing import Any, cast

import fitz

from slicead.infrastructure.mupdf_logging import configure_mupdf_logging

configure_mupdf_logging()

class PdfService:
    """
    基础设施层服务：封装所有 PyMuPDF (fitz) 相关的底层 I/O 操作。
    UI 层和 Application 层不应直接 import fitz，而应通过此服务操作。
    """

    DEFAULT_TEXTBOX_OPACITY = 1.0

    def scan_structure_status(self, filepath: str, *, doc: "fitz.Document | None" = None) -> str:
        """
        扫描 PDF 结构状态。
        doc= 参数允许复用已打开的 fitz.Document，避免重复 xref 解析。
        返回: 'structured' | 'text_only' | 'toc_only' | 'image' | 'error'
        """
        status = "none"
        own_doc = None
        try:
            if doc is not None:
                _doc = doc
            else:
                own_doc = fitz.open(filepath)
                _doc = own_doc

            # 尝试验证空密码
            try:
                _doc.authenticate('')
            except:
                pass

            # 1. 检测目录
            has_toc = False
            try:
                toc = _doc.get_toc(simple=True)
                if len(toc) > 0:
                    has_toc = True
            except Exception:
                pass

            # 2. 检测文字层 (简单采样)
            has_text = False
            total_pages = len(_doc)

            # 采样点：首页、中间、末尾
            check_indices = [0]
            if total_pages > 1:
                check_indices.append(total_pages // 2)
            if total_pages > 2:
                check_indices.append(total_pages - 1)

            text_count = 0
            for idx in check_indices:
                try:
                    text = str(_doc[idx].get_text("text") or "")
                    if len(text.strip()) > 5:
                        text_count += 1
                except:
                    pass

            if text_count > 0:
                has_text = True

            # 3. 判定分类
            if has_text and has_toc:
                status = "structured"
            elif has_text and not has_toc:
                status = "text_only"
            elif not has_text and has_toc:
                status = "toc_only"
            else:
                status = "image"

        except Exception as e:
            print(f"PDF Scan Error: {e}")
            status = "error"
        finally:
            if own_doc is not None:
                own_doc.close()

        return status

    def write_toc(self, filepath: str, toc_data: list) -> bool:
        """
        将目录数据写入 PDF。
        采用原子替换策略（先写临时文件，再移动）。
        """
        temp_path = ""
        try:
            doc = fitz.open(filepath)
            doc.set_toc(toc_data or [])

            base, ext = os.path.splitext(filepath)
            temp_path = f"{base}_temp_{os.getpid()}{ext}"
            
            # 增量保存有些风险，全量保存
            doc.save(temp_path)
            doc.close()

            # 原子替换
            shutil.move(temp_path, filepath)
            return True
        except Exception as e:
            print(f"Write TOC Error: {e}")
            # 如果失败且临时文件存在，清理之
            if temp_path and os.path.exists(temp_path):
                os.remove(temp_path)
            raise e

    def export_page(self, filepath: str, page_index: int, output_path: str) -> bool:
        """
        导出单页为新的 PDF。
        """
        try:
            doc = fitz.open(filepath)
            new_doc = fitz.open()
            new_doc.insert_pdf(doc, from_page=page_index, to_page=page_index)
            new_doc.save(output_path)
            new_doc.close()
            doc.close()
            return True
        except Exception as e:
            print(f"Export Page Error: {e}")
            raise e
            
    def get_page_count(self, filepath: str) -> int:
        """获取页数"""
        try:
            doc = fitz.open(filepath)
            count = doc.page_count
            doc.close()
            return count
        except:
            return 0

    def get_toc(self, filepath: str):
        """读取 PDF 目录，返回 [[level, title, page], ...]，若无则空列表。"""
        try:
            doc = fitz.open(filepath)
            toc = doc.get_toc(simple=True) or []
            doc.close()
            return toc
        except Exception:
            return []

    def infer_logical_page_anchor(self, filepath: str) -> tuple[int, str]:
        """
        历史兼容：推断正文起始物理页（1-based），不再作为显示页码标准。
        返回: (anchor_page, source)
        source: toc_chapter | toc_first | default
        """
        total_pages = int(self.get_page_count(filepath) or 0)
        if total_pages <= 0:
            return 1, "default"

        toc_rows = self.get_toc(filepath) or []
        if not toc_rows:
            return 1, "default"

        chapter_pattern = re.compile(r"^\s*(第?[0-9一二三四五六七八九十百千零〇]+[章节回卷部篇]|chapter\s*\d+|ch\.?\s*\d+)", re.IGNORECASE)
        front_matter_pattern = re.compile(r"\b(contents?|preface|foreword|acknowledg(e)?ments?|copyright)\b|^\s*(目录|目\s*次|序|前言|引言|扉页|版权|致谢)", re.IGNORECASE)
        chapter_page = None
        first_positive_page = None
        first_body_page = None

        for row in toc_rows:
            if not isinstance(row, (list, tuple)) or len(row) < 3:
                continue
            try:
                page_num = int(row[2] or 0)
            except Exception:
                continue
            if page_num <= 0:
                continue

            if first_positive_page is None or page_num < first_positive_page:
                first_positive_page = page_num

            title = str(row[1] or "").strip()
            if title and chapter_pattern.search(title):
                if chapter_page is None or page_num < chapter_page:
                    chapter_page = page_num
            elif title and not front_matter_pattern.search(title):
                if first_body_page is None or page_num < first_body_page:
                    first_body_page = page_num

        if chapter_page is not None:
            anchor = max(1, min(total_pages, int(chapter_page)))
            return anchor, "toc_chapter"
        if first_body_page is not None:
            anchor = max(1, min(total_pages, int(first_body_page)))
            return anchor, "toc_body_first"
        if first_positive_page is not None:
            anchor = max(1, min(total_pages, int(first_positive_page)))
            return anchor, "toc_first"
        return 1, "default"

    def get_first_page_image_bytes(self, filepath: str, width: int = 200) -> bytes | None:
        """获取首页图片数据 (PNG格式)"""
        try:
            doc = fitz.open(filepath)
            if doc.page_count < 1:
                return None
            page = doc[0]
            
            # 计算缩放矩阵
            rect = page.rect
            if rect.width > 0:
                scale = width / rect.width
            else:
                scale = 1.0
            mat = fitz.Matrix(scale, scale)
            
            pix = page.get_pixmap(matrix=mat, alpha=False)
            data = pix.tobytes("png")
            doc.close()
            return data
        except Exception:
            return None

    def get_page_image_bytes(self, filepath: str, page_number: int, width: int = 1800) -> bytes | None:
        """获取指定页图片数据 (PNG格式, 0-based 页码)。"""
        try:
            doc = fitz.open(filepath)
            if page_number < 0 or page_number >= doc.page_count:
                doc.close()
                return None

            page = doc[page_number]
            rect = page.rect
            if rect.width > 0:
                scale = width / rect.width
            else:
                scale = 1.0
            mat = fitz.Matrix(scale, scale)

            pix = page.get_pixmap(matrix=mat, alpha=False)
            data = pix.tobytes("png")
            doc.close()
            return data
        except Exception:
            return None

    def get_page_text(self, filepath: str, page_number: int, max_length: int = 4000) -> str:
        """读取指定页面的文本内容 (0-based)"""
        try:
            doc = fitz.open(filepath)
            if page_number < 0 or page_number >= len(doc):
                doc.close()
                return ""
            raw_text = doc[page_number].get_text("text")
            doc.close()
            text = raw_text if isinstance(raw_text, str) else str(raw_text or "")
            if max_length > 0 and len(text) > max_length:
                return text[:max_length] + "..."
            return text
        except Exception:
            return ""

    def get_page_word_boxes(
        self,
        filepath: str,
        page_number: int,
        *,
        query: str = "",
        max_items: int = 500,
    ) -> dict:
        """Return page words with PDF-coordinate bounding boxes."""
        clean_query = str(query or "").strip().lower()
        try:
            limit = max(1, min(int(max_items or 500), 2000))
        except Exception:
            limit = 500

        try:
            doc = fitz.open(filepath)
            if page_number < 0 or page_number >= len(doc):
                doc.close()
                return {"ok": False, "message": "page out of range", "items": []}

            page = doc[page_number]
            rect = page.rect
            raw_words = page.get_text("words") or []
            items = []
            for raw in raw_words:
                if not isinstance(raw, (list, tuple)) or len(raw) < 5:
                    continue
                text = str(raw[4] or "").strip()
                if not text:
                    continue
                if clean_query and clean_query not in text.lower():
                    continue
                try:
                    item = {
                        "text": text,
                        "x0": float(raw[0]),
                        "y0": float(raw[1]),
                        "x1": float(raw[2]),
                        "y1": float(raw[3]),
                        "block": int(raw[5]) if len(raw) > 5 else 0,
                        "line": int(raw[6]) if len(raw) > 6 else 0,
                        "word": int(raw[7]) if len(raw) > 7 else 0,
                    }
                except Exception:
                    continue
                items.append(item)
                if len(items) >= limit:
                    break

            doc.close()
            return {
                "ok": True,
                "page": int(page_number) + 1,
                "page_index": int(page_number),
                "width": float(rect.width),
                "height": float(rect.height),
                "query": str(query or ""),
                "count": len(items),
                "truncated": len(items) >= limit,
                "items": items,
            }
        except Exception as exc:
            return {"ok": False, "message": str(exc), "items": []}

    def search_text(self, filepath: str, query: str, context_limit: int = 120):
        """
        文本检索：返回每页首条摘要 + 全部命中区域。
        返回结构:
        {
            "items": [{"page_index": int, "snippet": str, "more_count": int}],
            "highlights": {page_index: [fitz.Rect, ...]},
            "total_matches": int,
        }
        """
        if not query:
            return {"items": [], "highlights": {}, "total_matches": 0}

        results = []
        highlights = {}
        total_matches = 0
        normalized_query = query.strip()
        if not normalized_query:
            return {"items": [], "highlights": {}, "total_matches": 0}

        try:
            doc = fitz.open(filepath)
            lower_query = normalized_query.lower()

            for page_index in range(len(doc)):
                try:
                    page = doc[page_index]
                except Exception:
                    continue

                try:
                    rects = page.search_for(normalized_query)
                except Exception:
                    rects = []

                if not rects:
                    continue

                highlights[page_index] = rects
                match_count = len(rects)
                total_matches += match_count

                try:
                    text = str(page.get_text("text") or "")
                except Exception:
                    text = ""

                snippet = ""
                if text:
                    lines = [line.strip() for line in text.splitlines() if line.strip()]
                    for line in lines:
                        if lower_query in line.lower():
                            snippet = line
                            break

                if context_limit and len(snippet) > context_limit:
                    snippet = snippet[: context_limit - 1].rstrip() + "…"

                results.append({
                    "page_index": page_index,
                    "snippet": snippet,
                    "more_count": max(0, match_count - 1),
                })

            doc.close()
        except Exception:
            return {"items": [], "highlights": {}, "total_matches": 0}

        return {
            "items": results,
            "highlights": highlights,
            "total_matches": total_matches,
        }

    def _save_document_with_fallback(self, doc, filepath: str):
        """优先增量保存，失败后回退到临时文件原子替换。"""
        try:
            doc.saveIncr()
            return
        except Exception:
            pass

        base, ext = os.path.splitext(filepath)
        temp_path = f"{base}_temp_{os.getpid()}{ext}"
        try:
            doc.save(temp_path)
            doc.close()
            shutil.move(temp_path, filepath)
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)

    def _normalize_pdf_color(self, raw, fallback=(0.0, 0.0, 0.0)):
        if raw is None:
            return fallback
        if isinstance(raw, (list, tuple)) and len(raw) >= 3:
            values = []
            for item in raw[:3]:
                try:
                    values.append(float(item))
                except Exception:
                    return fallback
            if any((value < 0.0 or value > 1.0) for value in values):
                return fallback
            return (values[0], values[1], values[2])
        return fallback

    def _normalize_opacity(self, raw, fallback=None):
        if raw is None:
            return fallback
        try:
            value = float(raw)
        except Exception:
            return fallback
        if value > 1.0 and value <= 100.0:
            value = value / 100.0
        return min(1.0, max(0.0, value))

    def _normalize_border_width(self, raw, fallback=None):
        if raw is None:
            return fallback
        try:
            value = float(raw)
        except Exception:
            return fallback
        return min(12.0, max(0.0, value))

    def _safe_apply_annot_style(
        self,
        annot,
        *,
        stroke_color=None,
        fill_color=None,
        opacity=None,
        border_width=None,
    ):
        if annot is None:
            return
        try:
            annot_type = annot.type[1] if isinstance(annot.type, tuple) and len(annot.type) > 1 else ""
        except Exception:
            annot_type = ""
        is_freetext = str(annot_type or "").strip().lower() == "freetext"
        if is_freetext:
            try:
                if border_width is not None:
                    annot.set_border(width=float(border_width))
            except Exception:
                pass
            try:
                update_kwargs = {}
                if fill_color is not None:
                    update_kwargs["fill_color"] = fill_color
                if opacity is not None:
                    update_kwargs["opacity"] = float(opacity)
                if update_kwargs:
                    annot.update(**update_kwargs)
                elif border_width is not None:
                    annot.update()
            except Exception:
                pass
            return
        try:
            colors_kwargs = {}
            if stroke_color is not None:
                colors_kwargs["stroke"] = stroke_color
            if fill_color is not None:
                colors_kwargs["fill"] = fill_color
            if colors_kwargs:
                annot.set_colors(**colors_kwargs)
        except Exception:
            pass
        try:
            if border_width is not None:
                annot.set_border(width=float(border_width))
        except Exception:
            pass
        try:
            if opacity is not None:
                annot.set_opacity(float(opacity))
        except Exception:
            pass
        try:
            annot.update()
        except Exception:
            pass

    @staticmethod
    def _annot_flags_value(annot) -> int:
        if annot is None:
            return 0
        try:
            return int(getattr(annot, "flags", 0) or 0)
        except Exception:
            return 0

    @staticmethod
    def _annot_hidden_value(annot) -> bool:
        flags = PdfService._annot_flags_value(annot)
        hidden_flag = int(getattr(fitz, "PDF_ANNOT_IS_HIDDEN", 2) or 2)
        no_view_flag = int(getattr(fitz, "PDF_ANNOT_IS_NO_VIEW", 32) or 32)
        return bool(flags & hidden_flag or flags & no_view_flag)

    @staticmethod
    def _set_annot_hidden_flag(annot, hidden: bool):
        if annot is None:
            return
        flags = PdfService._annot_flags_value(annot)
        hidden_flag = int(getattr(fitz, "PDF_ANNOT_IS_HIDDEN", 2) or 2)
        no_view_flag = int(getattr(fitz, "PDF_ANNOT_IS_NO_VIEW", 32) or 32)
        if hidden:
            flags |= hidden_flag | no_view_flag
        else:
            flags &= ~hidden_flag
            flags &= ~no_view_flag
        annot.set_flags(flags)
        try:
            annot.update()
        except Exception:
            pass

    def insert_textbox(
        self,
        filepath: str,
        page_index: int,
        text: str,
        *,
        x: float = 72.0,
        y: float = 72.0,
        width: float = 220.0,
        height: float = 64.0,
        font_size: float = 12.0,
        text_color=None,
        fill_color=None,
        border_color=None,
        opacity=None,
        border_width=None,
    ):
        """
        在 PDF 指定页面插入文本框（FreeText 注释）。
        page_index 为 0-based。
        返回: (ok, annot_xref, message)
        """
        clean_text = str(text or "").strip()
        if not clean_text:
            return False, 0, "文本不能为空"

        try:
            doc = fitz.open(filepath)
        except Exception as exc:
            return False, 0, f"打开 PDF 失败: {exc}"

        try:
            page_count = len(doc)
            if page_index < 0 or page_index >= page_count:
                return False, 0, "页码超出范围"

            page = doc[page_index]
            page_rect = page.rect

            box_width = max(80.0, float(width or 220.0))
            box_height = max(24.0, float(height or 64.0))
            left = float(x or 72.0)
            top = float(y or 72.0)

            max_left = max(0.0, float(page_rect.width) - box_width)
            max_top = max(0.0, float(page_rect.height) - box_height)
            left = min(max(0.0, left), max_left)
            top = min(max(0.0, top), max_top)
            rect = fitz.Rect(left, top, left + box_width, top + box_height)

            safe_font_size = min(max(6.0, float(font_size or 12.0)), 72.0)
            safe_text_color = self._normalize_pdf_color(text_color, fallback=(0.0, 0.0, 0.0))
            safe_fill_color = self._normalize_pdf_color(fill_color, fallback=(1.0, 1.0, 0.88)) if fill_color is not None else None
            safe_border_color = self._normalize_pdf_color(border_color, fallback=(0.2, 0.2, 0.2)) if border_color is not None else None
            safe_opacity = self._normalize_opacity(opacity, fallback=self.DEFAULT_TEXTBOX_OPACITY)
            safe_border_width = self._normalize_border_width(border_width, fallback=None)

            annot = page.add_freetext_annot(
                rect,
                clean_text,
                fontsize=safe_font_size,
                fontname="Helv",
                text_color=safe_text_color,
                fill_color=safe_fill_color,
                align=fitz.TEXT_ALIGN_LEFT,
            )
            self._safe_apply_annot_style(
                annot,
                stroke_color=safe_border_color,
                fill_color=safe_fill_color,
                opacity=safe_opacity,
                border_width=safe_border_width,
            )
            annot_xref = int(annot.xref)

            self._save_document_with_fallback(doc, filepath)
            if not doc.is_closed:
                doc.close()
            return True, annot_xref, "文本框已插入"
        except Exception as exc:
            if not doc.is_closed:
                doc.close()
            return False, 0, f"插入文本框失败: {exc}"

    def _find_freetext_annot(self, page, annot_xref: int = 0, text: str = ""):
        target = None
        fallback_text = str(text or "").strip()
        annot = page.first_annot
        while annot is not None:
            annot_type = annot.type[1] if isinstance(annot.type, tuple) and len(annot.type) > 1 else ""
            if str(annot_type).lower() == "freetext":
                if int(annot_xref or 0) > 0 and int(annot.xref) == int(annot_xref):
                    return annot
                if (target is None) and fallback_text:
                    content = str(annot.info.get("content", "") or "").strip()
                    if content == fallback_text:
                        target = annot
            annot = annot.next
        return target

    def update_freetext_annot(
        self,
        filepath: str,
        page_index: int,
        annot_xref: int = 0,
        text: str = "",
        *,
        new_text: str | None = None,
        x: float | None = None,
        y: float | None = None,
        width: float | None = None,
        height: float | None = None,
        font_size: float | None = None,
        text_color=None,
        fill_color=None,
        border_color=None,
        opacity=None,
        border_width=None,
    ):
        """
        更新指定页面上的 FreeText 注释。
        允许修改文本内容、位置和尺寸；必要时回退为删除后重建。
        返回: (ok, new_annot_xref, message)
        """
        try:
            doc = fitz.open(filepath)
        except Exception as exc:
            return False, 0, f"打开 PDF 失败: {exc}"

        try:
            page_count = len(doc)
            if page_index < 0 or page_index >= page_count:
                return False, 0, "页码超出范围"

            page = doc[page_index]
            target = self._find_freetext_annot(page, annot_xref=annot_xref, text=text)
            if target is None:
                return False, 0, "未找到可更新的文本框"

            page_rect = page.rect
            info = target.info or {}
            current_text = str(info.get("content", "") or "").strip()
            current_rect = fitz.Rect(target.rect)
            target_colors = getattr(target, "colors", {}) or {}
            current_flags = self._annot_flags_value(target)

            final_text = str(new_text if new_text is not None else current_text or text or "").strip()
            if not final_text:
                return False, 0, "文本不能为空"

            box_width = max(80.0, float(width if width is not None else current_rect.width))
            box_height = max(24.0, float(height if height is not None else current_rect.height))
            left = float(x if x is not None else current_rect.x0)
            top = float(y if y is not None else current_rect.y0)
            max_left = max(0.0, float(page_rect.width) - box_width)
            max_top = max(0.0, float(page_rect.height) - box_height)
            left = min(max(0.0, left), max_left)
            top = min(max(0.0, top), max_top)
            final_rect = fitz.Rect(left, top, left + box_width, top + box_height)

            safe_font_size = min(max(6.0, float(font_size or 12.0)), 72.0)
            safe_text_color = self._normalize_pdf_color(text_color, fallback=(0.0, 0.0, 0.0))
            safe_fill_color = self._normalize_pdf_color(
                fill_color if fill_color is not None else target_colors.get("fill"),
                fallback=(1.0, 1.0, 0.88),
            )
            safe_border_color = self._normalize_pdf_color(
                border_color if border_color is not None else target_colors.get("stroke"),
                fallback=(0.2, 0.2, 0.2),
            )
            safe_opacity = self._normalize_opacity(opacity, fallback=None)
            safe_border_width = self._normalize_border_width(border_width, fallback=None)

            updated_xref = int(target.xref)
            requires_recreate = any(
                value is not None
                for value in (font_size, text_color)
            )
            visual_style_changed = any(
                value is not None
                for value in (fill_color, border_color, opacity, border_width)
            )
            try:
                text_changed = final_text != current_text
                rect_changed = any(
                    abs(a - b) > 0.01
                    for a, b in (
                        (float(final_rect.x0), float(current_rect.x0)),
                        (float(final_rect.y0), float(current_rect.y0)),
                        (float(final_rect.x1), float(current_rect.x1)),
                        (float(final_rect.y1), float(current_rect.y1)),
                    )
                )
                if requires_recreate:
                    raise RuntimeError("recreate freetext annotation for style update")
                if text_changed:
                    target.set_info(content=final_text)
                if rect_changed:
                    target.set_rect(final_rect)
                if visual_style_changed:
                    self._safe_apply_annot_style(
                        target,
                        stroke_color=safe_border_color if border_color is not None else None,
                        fill_color=safe_fill_color if fill_color is not None else None,
                        opacity=safe_opacity,
                        border_width=safe_border_width,
                    )
                target.update()
            except Exception:
                page.delete_annot(target)
                recreated = page.add_freetext_annot(
                    final_rect,
                    final_text,
                    fontsize=safe_font_size,
                    fontname="Helv",
                    text_color=safe_text_color,
                    fill_color=safe_fill_color,
                    align=fitz.TEXT_ALIGN_LEFT,
                )
                try:
                    recreated.set_flags(current_flags)
                except Exception:
                    pass
                self._safe_apply_annot_style(
                    recreated,
                    stroke_color=safe_border_color,
                    fill_color=safe_fill_color,
                    opacity=safe_opacity,
                    border_width=safe_border_width,
                )
                updated_xref = int(recreated.xref)

            self._save_document_with_fallback(doc, filepath)
            if not doc.is_closed:
                doc.close()
            return True, updated_xref, "文本框已更新"
        except Exception as exc:
            if not doc.is_closed:
                doc.close()
            return False, 0, f"更新文本框失败: {exc}"

    def set_freetext_hidden(
        self,
        filepath: str,
        page_index: int,
        annot_xref: int = 0,
        text: str = "",
        *,
        hidden: bool,
    ):
        try:
            doc = fitz.open(filepath)
        except Exception as exc:
            return False, f"鎵撳紑 PDF 澶辫触: {exc}"

        try:
            page_count = len(doc)
            if page_index < 0 or page_index >= page_count:
                if not doc.is_closed:
                    doc.close()
                return False, "椤电爜瓒呭嚭鑼冨洿"

            page = doc[page_index]
            target = self._find_freetext_annot(page, annot_xref=annot_xref, text=text)
            if target is None:
                if not doc.is_closed:
                    doc.close()
                return False, "鏈壘鍒板彲鍒囨崲鐨勬枃鏈"

            self._set_annot_hidden_flag(target, bool(hidden))
            self._save_document_with_fallback(doc, filepath)
            if not doc.is_closed:
                doc.close()
            return True, "鏂囨湰妗嗗凡闅愯棌" if hidden else "鏂囨湰妗嗗凡鏄剧ず"
        except Exception as exc:
            if not doc.is_closed:
                doc.close()
            return False, f"鍒囨崲鏂囨湰妗嗛殣钘忕姸鎬佸け璐? {exc}"

    def remove_freetext_annot(self, filepath: str, page_index: int, annot_xref: int = 0, text: str = ""):
        """
        删除指定页面上的 FreeText 注释。
        优先按 annot_xref 删除；若未命中则按文本内容兜底。
        返回: (ok, message)
        """
        try:
            doc = fitz.open(filepath)
        except Exception as exc:
            return False, f"打开 PDF 失败: {exc}"

        try:
            page_count = len(doc)
            if page_index < 0 or page_index >= page_count:
                return False, "页码超出范围"

            page = doc[page_index]
            target = self._find_freetext_annot(page, annot_xref=annot_xref, text=text)

            if target is None:
                return False, "未找到可删除的文本框"

            page.delete_annot(target)
            self._save_document_with_fallback(doc, filepath)
            if not doc.is_closed:
                doc.close()
            return True, "文本框已删除"
        except Exception as exc:
            if not doc.is_closed:
                doc.close()
            return False, f"删除文本框失败: {exc}"

    def list_book_marks(
        self,
        filepath: str,
        page_start: int | None = None,
        page_end: int | None = None,
        mark_types: list[str] | tuple[str, ...] | None = None,
        limit: int = 200,
        max_results: int | None = None,
    ) -> dict:
        """
        汇总读取书籍标记：
        - 高亮/下划线：来自本地 annotations.db
        - 文本框：来自 PDF FreeText 注释
        """
        if max_results is not None:
            try:
                limit = int(max_results)
            except Exception:
                pass
        try:
            limit = int(limit)
        except Exception:
            limit = 200
        limit = max(1, min(limit, 1000))

        normalized_types = self._normalize_mark_types(mark_types)
        start_page = int(page_start) if page_start is not None else None
        end_page = int(page_end) if page_end is not None else None
        if start_page is not None and start_page <= 0:
            start_page = 1
        if end_page is not None and end_page <= 0:
            end_page = 1
        if start_page is not None and end_page is not None and start_page > end_page:
            start_page, end_page = end_page, start_page

        start_idx = (start_page - 1) if start_page is not None else 0
        end_idx = (end_page - 1) if end_page is not None else None

        items: list[dict] = []
        errors: list[str] = []

        if "highlight" in normalized_types or "underline" in normalized_types or "note" in normalized_types:
            overlay_items = self._read_overlay_marks(
                filepath=filepath,
                start_idx=start_idx,
                end_idx=end_idx,
                mark_types=normalized_types,
            )
            items.extend(overlay_items)
            native_items, native_error = self._read_pdf_native_marks(
                filepath=filepath,
                start_idx=start_idx,
                end_idx=end_idx,
                mark_types=normalized_types,
            )
            items.extend(native_items)
            if native_error:
                errors.append(native_error)

        if "textbox" in normalized_types:
            textbox_items, textbox_error = self._read_pdf_textbox_marks(
                filepath=filepath,
                start_idx=start_idx,
                end_idx=end_idx,
            )
            items.extend(textbox_items)
            if textbox_error:
                errors.append(textbox_error)

        def _sort_key(item: dict):
            page_index = int(item.get("page_index", 0) or 0)
            pos = item.get("position", {}) if isinstance(item.get("position"), dict) else {}
            bbox = pos.get("bbox") if isinstance(pos.get("bbox"), list) else None
            rect = pos.get("rect") if isinstance(pos.get("rect"), list) else None
            y = float((bbox[1] if bbox and len(bbox) >= 2 else (rect[1] if rect and len(rect) >= 2 else 0.0)) or 0.0)
            x = float((bbox[0] if bbox and len(bbox) >= 1 else (rect[0] if rect and len(rect) >= 1 else 0.0)) or 0.0)
            return (page_index, y, x)

        items.sort(key=_sort_key)
        total = len(items)
        truncated = total > limit
        if truncated:
            items = items[:limit]

        counts = {
            "highlight": 0,
            "underline": 0,
            "note": 0,
            "textbox": 0,
            "overlay_db": 0,
            "pdf_annotation": 0,
            "pdf_freetext": 0,
        }
        for item in items:
            mark_type = str(item.get("type", "") or "").strip().lower()
            source = str(item.get("source", "") or "").strip().lower()
            if mark_type in counts:
                counts[mark_type] += 1
            if source in counts:
                counts[source] += 1

        result = {
            "items": items,
            "total": total,
            "truncated": truncated,
            "filters": {
                "page_start": start_page,
                "page_end": end_page,
                "mark_types": normalized_types,
                "limit": limit,
            },
            "counts": counts,
        }
        if errors:
            result["warnings"] = errors
        return result

    def _normalize_mark_types(self, raw_mark_types) -> list[str]:
        allowed = {"highlight", "underline", "textbox", "note"}
        if not isinstance(raw_mark_types, (list, tuple, set)):
            return ["highlight", "underline", "textbox", "note"]

        parsed: list[str] = []
        for item in raw_mark_types:
            value = str(item or "").strip().lower()
            if value in {"freetext", "insert_textbox", "text_box"}:
                value = "textbox"
            if value in {"comment", "text_note", "annotation_note"}:
                value = "note"
            if value in allowed and value not in parsed:
                parsed.append(value)
        return parsed or ["highlight", "underline", "textbox", "note"]

    def update_overlay_mark_style(
        self,
        filepath: str,
        mark_id: int,
        *,
        mark_type: str = "",
        color=None,
    ) -> tuple[bool, dict, str]:
        try:
            clean_id = int(mark_id)
        except Exception:
            clean_id = 0
        if clean_id <= 0:
            return False, {}, "mark_id 必须为正整数"

        safe_color = self._normalize_pdf_color(color, fallback=None)
        if safe_color is None:
            return False, {}, "颜色无效"

        db_path = ""
        for candidate in self._annotation_db_candidates():
            if os.path.exists(candidate):
                db_path = candidate
                break
        if not db_path:
            return False, {}, "未找到本地标记数据库"

        file_aliases = self._build_filepath_aliases(filepath)
        conditions = ["id = ?"]
        params: list = [clean_id]
        if mark_type:
            conditions.append("ann_type = ?")
            params.append(str(mark_type or "").strip().lower())
        if file_aliases:
            conditions.append(f"file_path IN ({','.join(['?'] * len(file_aliases))})")
            params.extend(file_aliases)

        query = (
            "SELECT id, file_path, page_num, ann_type, color_r, color_g, color_b, rects, text, created_at "
            "FROM annotations "
            f"WHERE {' AND '.join(conditions)} "
            "LIMIT 1"
        )
        conn = sqlite3.connect(db_path)
        try:
            cursor = conn.cursor()
            cursor.execute(query, tuple(params))
            row = cursor.fetchone()
            if not row:
                return False, {}, "未找到可更新的标记"
            before = {
                "id": int(row[0] or 0),
                "filepath": str(row[1] or ""),
                "page_index": int(row[2] or 0),
                "mark_type": str(row[3] or ""),
                "color": [float(row[4] or 0.0), float(row[5] or 0.0), float(row[6] or 0.0)],
                "rects": json.loads(str(row[7] or "[]")),
                "text": str(row[8] or ""),
                "created_at": str(row[9] or ""),
            }
            cursor.execute(
                "UPDATE annotations SET color_r = ?, color_g = ?, color_b = ? WHERE id = ?",
                (safe_color[0], safe_color[1], safe_color[2], clean_id),
            )
            conn.commit()
        except Exception as exc:
            return False, {}, f"更新标记颜色失败: {exc}"
        finally:
            conn.close()

        after = dict(before)
        after["color"] = [safe_color[0], safe_color[1], safe_color[2]]
        return True, {"before": before, "after": after}, "标记颜色已更新"

    def update_pdf_mark_style(
        self,
        filepath: str,
        page_index: int,
        annot_xref: int,
        *,
        color=None,
        opacity=None,
    ) -> tuple[bool, dict, str]:
        try:
            clean_page = int(page_index)
            clean_xref = int(annot_xref)
        except Exception:
            return False, {}, "页码或 annot_xref 无效"
        if clean_page < 0 or clean_xref <= 0:
            return False, {}, "页码或 annot_xref 无效"

        safe_color = self._normalize_pdf_color(color, fallback=None)
        if safe_color is None:
            return False, {}, "颜色无效"
        safe_opacity = self._normalize_opacity(opacity, fallback=None)

        try:
            doc = fitz.open(filepath)
        except Exception as exc:
            return False, {}, f"打开 PDF 失败: {exc}"

        try:
            if clean_page >= len(doc):
                if not doc.is_closed:
                    doc.close()
                return False, {}, "页码超出范围"
            page = doc[clean_page]
            target = None
            annot = page.first_annot
            while annot is not None:
                if int(annot.xref or 0) == clean_xref:
                    target = annot
                    break
                annot = annot.next
            if target is None:
                if not doc.is_closed:
                    doc.close()
                return False, {}, "未找到可更新的 PDF 标记"

            annot_type = target.type[1] if isinstance(target.type, tuple) and len(target.type) > 1 else ""
            annot_type = str(annot_type or "").strip().lower()
            if annot_type not in {"highlight", "underline"}:
                if not doc.is_closed:
                    doc.close()
                return False, {}, "该 PDF 注释不是高亮或下划线标记"

            colors = getattr(target, "colors", {}) or {}
            opacity_value = getattr(target, "opacity", None)
            if callable(opacity_value):
                try:
                    opacity_value = opacity_value()
                except Exception:
                    opacity_value = None
            before = {
                "page_index": clean_page,
                "annot_xref": clean_xref,
                "type": annot_type,
                "color": self._coerce_rgb01(colors.get("stroke") or colors.get("fill")),
                "opacity": opacity_value,
            }
            self._safe_apply_annot_style(
                target,
                stroke_color=safe_color,
                fill_color=safe_color if annot_type == "highlight" else None,
                opacity=safe_opacity,
            )
            self._save_document_with_fallback(doc, filepath)
            if not doc.is_closed:
                doc.close()
            after = dict(before)
            after["color"] = [safe_color[0], safe_color[1], safe_color[2]]
            if safe_opacity is not None:
                after["opacity"] = safe_opacity
            return True, {"before": before, "after": after}, "PDF 标记样式已更新"
        except Exception as exc:
            if not doc.is_closed:
                doc.close()
            return False, {}, f"更新 PDF 标记样式失败: {exc}"

    def _annotation_db_candidates(self) -> list[str]:
        home = os.path.expanduser("~")
        candidates = [
            os.path.join(home, ". slicead", "annotations.db"),
            os.path.join(home, ".slicead", "annotations.db"),
        ]
        unique: list[str] = []
        for path in candidates:
            if path not in unique:
                unique.append(path)
        return unique

    def _build_filepath_aliases(self, filepath: str) -> list[str]:
        aliases = {
            str(filepath or "").strip(),
            os.path.abspath(str(filepath or "").strip()),
            os.path.normpath(str(filepath or "").strip()),
            os.path.normcase(os.path.normpath(os.path.abspath(str(filepath or "").strip()))),
        }
        return [item for item in aliases if item]

    def _read_overlay_marks(self, filepath: str, start_idx: int, end_idx: int | None, mark_types: list[str]) -> list[dict]:
        target_types = [item for item in mark_types if item in {"highlight", "underline", "note"}]
        if not target_types:
            return []

        db_path = ""
        for candidate in self._annotation_db_candidates():
            if os.path.exists(candidate):
                db_path = candidate
                break
        if not db_path:
            return []

        file_aliases = self._build_filepath_aliases(filepath)
        if not file_aliases:
            return []

        file_placeholders = ",".join(["?"] * len(file_aliases))
        type_placeholders = ",".join(["?"] * len(target_types))
        conditions = [f"file_path IN ({file_placeholders})", f"ann_type IN ({type_placeholders})"]
        params: list = []
        params.extend(file_aliases)
        params.extend(target_types)

        if start_idx is not None:
            conditions.append("page_num >= ?")
            params.append(int(start_idx))
        if end_idx is not None:
            conditions.append("page_num <= ?")
            params.append(int(end_idx))

        query = (
            "SELECT id, page_num, ann_type, color_r, color_g, color_b, rects, text, created_at "
            "FROM annotations "
            f"WHERE {' AND '.join(conditions)} "
            "ORDER BY page_num, created_at"
        )

        conn = sqlite3.connect(db_path)
        try:
            cursor = conn.cursor()
            cursor.execute("PRAGMA table_info(annotations)")
            columns = {str(row[1]) for row in cursor.fetchall()}
            note_expr = "COALESCE(note, '')" if "note" in columns else "''"
            query = (
                f"SELECT id, page_num, ann_type, color_r, color_g, color_b, rects, text, created_at, {note_expr} "
                "FROM annotations "
                f"WHERE {' AND '.join(conditions)} "
                "ORDER BY page_num, created_at"
            )
            cursor.execute(query, tuple(params))
            rows = cursor.fetchall()
        except Exception:
            rows = []
        finally:
            conn.close()

        results: list[dict] = []
        for row in rows:
            page_index = int(row[1] or 0)
            mark_type = str(row[2] or "").strip().lower()
            color = self._coerce_rgb01((row[3], row[4], row[5]))
            rects = []
            try:
                raw_rects = json.loads(str(row[6] or "[]"))
                if isinstance(raw_rects, list):
                    for item in raw_rects:
                        if isinstance(item, (list, tuple)) and len(item) >= 4:
                            rects.append([float(item[0]), float(item[1]), float(item[2]), float(item[3])])
            except Exception:
                rects = []

            bbox = None
            if rects:
                x0 = min(rect[0] for rect in rects)
                y0 = min(rect[1] for rect in rects)
                x1 = max(rect[2] for rect in rects)
                y1 = max(rect[3] for rect in rects)
                bbox = [x0, y0, x1, y1]

            results.append(
                {
                    "id": int(row[0] or 0),
                    "type": mark_type,
                    "source": "overlay_db",
                    "page_index": page_index,
                    "page": page_index + 1,
                    "text": str(row[7] or ""),
                    "note": str(row[9] or ""),
                    "created_at": str(row[8] or ""),
                    "color": {
                        "rgb": color,
                        "hex": self._rgb_to_hex(color),
                    },
                    "position": {
                        "rects": rects,
                        "bbox": bbox,
                    },
                }
            )
        return results

    def _read_pdf_native_marks(self, filepath: str, start_idx: int, end_idx: int | None, mark_types: list[str]) -> tuple[list[dict], str]:
        target_types = {item for item in mark_types if item in {"highlight", "underline"}}
        if not target_types:
            return [], ""

        try:
            doc = fitz.open(filepath)
        except Exception as exc:
            return [], f"读取 PDF 原生标记失败: {exc}"

        try:
            page_count = len(doc)
            if page_count <= 0:
                return [], ""
            from_index = max(0, int(start_idx or 0))
            to_index = int(end_idx) if end_idx is not None else (page_count - 1)
            to_index = min(page_count - 1, max(from_index, to_index))

            results: list[dict] = []
            for page_index in range(from_index, to_index + 1):
                page = doc[page_index]
                annot = cast(Any, page.first_annot)
                while annot is not None:
                    annot_type = annot.type[1] if isinstance(annot.type, tuple) and len(annot.type) > 1 else ""
                    mark_type = str(annot_type or "").strip().lower()
                    if mark_type in target_types:
                        info = annot.info or {}
                        rect = annot.rect
                        colors = getattr(annot, "colors", {}) or {}
                        stroke = self._coerce_rgb01(colors.get("stroke"))
                        fill = self._coerce_rgb01(colors.get("fill"))
                        vertices = []
                        raw_vertices = getattr(annot, "vertices", None)
                        if isinstance(raw_vertices, (list, tuple)):
                            for point in raw_vertices:
                                try:
                                    vertices.append([float(point.x), float(point.y)])
                                except Exception:
                                    if isinstance(point, (list, tuple)) and len(point) >= 2:
                                        vertices.append([float(point[0]), float(point[1])])
                        text = str(info.get("content", "") or "").strip()
                        if not text:
                            try:
                                text = str(page.get_textbox(rect) or "").strip()
                            except Exception:
                                text = ""
                        color = stroke or fill
                        opacity_value = getattr(annot, "opacity", None)
                        if callable(opacity_value):
                            try:
                                opacity_value = opacity_value()
                            except Exception:
                                opacity_value = None
                        results.append(
                            {
                                "annot_xref": int(annot.xref or 0),
                                "type": mark_type,
                                "source": "pdf_annotation",
                                "page_index": page_index,
                                "page": page_index + 1,
                                "text": text,
                                "created_at": str(info.get("creationDate", "") or ""),
                                "updated_at": str(info.get("modDate", "") or ""),
                                "color": {
                                    "rgb": color,
                                    "hex": self._rgb_to_hex(color),
                                    "stroke": stroke,
                                    "stroke_hex": self._rgb_to_hex(stroke),
                                    "fill": fill,
                                    "fill_hex": self._rgb_to_hex(fill),
                                },
                                "opacity": opacity_value,
                                "position": {
                                    "rect": [float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)],
                                    "bbox": [float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)],
                                    "vertices": vertices,
                                },
                            }
                        )
                    annot = cast(Any, annot.next)
            return results, ""
        finally:
            if not doc.is_closed:
                doc.close()

    def _read_pdf_textbox_marks(self, filepath: str, start_idx: int, end_idx: int | None) -> tuple[list[dict], str]:
        try:
            doc = fitz.open(filepath)
        except Exception as exc:
            return [], f"读取文本框注释失败: {exc}"

        try:
            page_count = len(doc)
            if page_count <= 0:
                return [], ""

            from_index = max(0, int(start_idx or 0))
            to_index = int(end_idx) if end_idx is not None else (page_count - 1)
            to_index = min(page_count - 1, max(from_index, to_index))

            results: list[dict] = []
            for page_index in range(from_index, to_index + 1):
                page = doc[page_index]
                annot = cast(Any, page.first_annot)
                while annot is not None:
                    annot_type = annot.type[1] if isinstance(annot.type, tuple) and len(annot.type) > 1 else ""
                    if str(annot_type).strip().lower() == "freetext":
                        info = annot.info or {}
                        rect = annot.rect
                        colors = getattr(annot, "colors", {}) or {}
                        border = getattr(annot, "border", {}) or {}
                        stroke = self._coerce_rgb01(colors.get("stroke"))
                        fill = self._coerce_rgb01(colors.get("fill"))
                        opacity_value = getattr(annot, "opacity", None)
                        if callable(opacity_value):
                            try:
                                opacity_value = opacity_value()
                            except Exception:
                                opacity_value = None
                        try:
                            opacity_value = float(str(opacity_value))
                            if opacity_value < 0:
                                opacity_value = 1.0
                        except Exception:
                            opacity_value = 1.0
                        try:
                            border_width = float(str(border.get("width"))) if isinstance(border, dict) and border.get("width") is not None else None
                        except Exception:
                            border_width = None
                        hidden = self._annot_hidden_value(annot)
                        results.append(
                            {
                                "annot_xref": int(annot.xref or 0),
                                "type": "textbox",
                                "source": "pdf_freetext",
                                "page_index": page_index,
                                "page": page_index + 1,
                                "text": str(info.get("content", "") or ""),
                                "created_at": str(info.get("creationDate", "") or ""),
                                "updated_at": str(info.get("modDate", "") or ""),
                                "hidden": hidden,
                                "color": {
                                    "stroke": stroke,
                                    "stroke_hex": self._rgb_to_hex(stroke),
                                    "fill": fill,
                                    "fill_hex": self._rgb_to_hex(fill),
                                },
                                "style": {
                                    "text_color": None,
                                    "fill_color": fill,
                                    "border_color": stroke,
                                    "opacity": opacity_value,
                                    "border_width": border_width,
                                    "hidden": hidden,
                                },
                                "position": {
                                    "rect": [float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)],
                                    "bbox": [float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)],
                                },
                            }
                        )
                    annot = cast(Any, annot.next)

            return results, ""
        finally:
            if not doc.is_closed:
                doc.close()

    def _coerce_rgb01(self, raw):
        if not isinstance(raw, (list, tuple)) or len(raw) < 3:
            return None
        values = []
        for item in raw[:3]:
            try:
                values.append(float(item))
            except Exception:
                return None
        if any(value < 0.0 for value in values):
            return None
        if all(value <= 1.0 for value in values):
            return [values[0], values[1], values[2]]
        if all(value <= 255.0 for value in values):
            return [values[0] / 255.0, values[1] / 255.0, values[2] / 255.0]
        return None

    def _rgb_to_hex(self, rgb):
        if not isinstance(rgb, (list, tuple)) or len(rgb) < 3:
            return None
        try:
            r = min(255, max(0, int(round(float(rgb[0]) * 255.0))))
            g = min(255, max(0, int(round(float(rgb[1]) * 255.0))))
            b = min(255, max(0, int(round(float(rgb[2]) * 255.0))))
        except Exception:
            return None
        return f"#{r:02X}{g:02X}{b:02X}"
