from __future__ import annotations

import fitz
from PIL import Image
import io
from typing import cast

from slicead.infrastructure.mupdf_logging import configure_mupdf_logging

configure_mupdf_logging()


def _extract_dominant_from_pix(pix) -> tuple[int, int, int] | None:
    """从 fitz.Pixmap 提取主色调的共享逻辑。"""
    try:
        img = Image.open(io.BytesIO(pix.tobytes()))
        quantized = img.quantize(colors=16, method=Image.Quantize.MAXCOVERAGE)
        colors = quantized.getcolors()
        if not colors:
            return None
        dominant_color = sorted(colors, key=lambda x: x[0], reverse=True)[0][1]
        if not isinstance(dominant_color, int):
            return None
        palette = quantized.getpalette()
        if not palette:
            return None
        palette_values = cast(list[int], palette)
        start = dominant_color * 3
        if start + 2 >= len(palette_values):
            return None
        return (palette_values[start], palette_values[start + 1], palette_values[start + 2])
    except Exception:
        return None


class PageColorExtractor:
    """
    负责从 PDF 页面提取主色调，用于沉浸式背景。

    支持两种调用方式：
    1. get_dominant_color(pdf_path, page_index)          — 独立打开文档（兼容旧代码）
    2. get_dominant_color(pdf_path, page_index, doc=…)   — 复用已打开的 fitz.Document

    内置 LRU 缓存：最近 10 页的提取结果会被缓存，消除快速翻页时的重复渲染。
    """

    _color_cache: dict[tuple, tuple[int, int, int]] = {}
    _CACHE_MAX = 10

    @classmethod
    def _cache_key(cls, pdf_path: str, page_index: int) -> tuple:
        return (str(pdf_path), int(page_index))

    @classmethod
    def _cache_get(cls, pdf_path: str, page_index: int):
        key = cls._cache_key(pdf_path, page_index)
        if key in cls._color_cache:
            # LRU: move to end
            value = cls._color_cache.pop(key)
            cls._color_cache[key] = value
            return value
        return None

    @classmethod
    def _cache_put(cls, pdf_path: str, page_index: int, color: tuple[int, int, int]):
        key = cls._cache_key(pdf_path, page_index)
        if key in cls._color_cache:
            cls._color_cache.pop(key)
        cls._color_cache[key] = color
        # 淘汰最旧的条目
        while len(cls._color_cache) > cls._CACHE_MAX:
            oldest_key = next(iter(cls._color_cache))
            cls._color_cache.pop(oldest_key)

    @classmethod
    def clear_color_cache(cls):
        cls._color_cache.clear()

    @staticmethod
    def get_dominant_color(
        pdf_path: str,
        page_index: int,
        sample_dpi: int = 50,
        *,
        doc: fitz.Document | None = None,
    ) -> tuple[int, int, int] | None:
        """提取主色调。若提供 doc= 参数则复用已有文档，否则独立打开。结果会被缓存。"""
        # 查缓存
        cached = PageColorExtractor._cache_get(pdf_path, page_index)
        if cached is not None:
            return cached

        try:
            if doc is not None:
                # 复用已打开的文档 —— 无需 fitz.open()（消除重复 xref 解析）
                try:
                    page = doc.load_page(int(page_index))
                except Exception:
                    return None
                pix = page.get_pixmap(dpi=int(sample_dpi))
                result = _extract_dominant_from_pix(pix)
            else:
                # 回退：独立打开文档（兼容旧调用链）
                doc_local = fitz.open(str(pdf_path))
                try:
                    page = doc_local.load_page(int(page_index))
                    pix = page.get_pixmap(dpi=int(sample_dpi))
                finally:
                    doc_local.close()
                result = _extract_dominant_from_pix(pix)

            if result is not None:
                PageColorExtractor._cache_put(pdf_path, page_index, result)
            return result
        except Exception as e:
            print(f"Color extraction failed: {e}")
            return None
