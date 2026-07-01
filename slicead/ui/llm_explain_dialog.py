import inspect
import uuid
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
from collections import deque
from typing import TYPE_CHECKING, Any, Callable, cast

from slicead.application.monitoring.latency_tracker import LatencyTracker, track_event, heartbeat as _latency_heartbeat

from PySide6.QtCore import QEvent, QPoint, QTimer, Qt, QThread, Signal, QUrl, QSize, QRectF
from PySide6.QtGui import (
    QCloseEvent,
    QDesktopServices,
    QMouseEvent,
    QShowEvent,
    QTextOption,
    QWheelEvent,
    QColor,
    QIcon,
    QPainter,
    QPalette,
    QPixmap,
    QImage,
)
from PySide6.QtWidgets import (
        QAbstractScrollArea,
        QApplication,
    QCheckBox,
    QComboBox,
        QDialog,
        QDialogButtonBox,
        QVBoxLayout,
    QFrame,
        QHBoxLayout,
        QWidget,
        QLabel,
        QPushButton,
        QScrollArea,
        QLineEdit,
        QListWidget,
        QListWidgetItem,
        QTreeWidget,
        QTreeWidgetItem,
        QMessageBox,
        QFileDialog,
        QSizePolicy,
        QSplitter,
        QTabWidget,
        QGroupBox,
        QTextBrowser,
        QTextEdit,
        QPlainTextEdit,
        QInputDialog,
        QMenu,
        QSpinBox,
        QStyleOptionComboBox,
)

if TYPE_CHECKING:
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
    from shiboken6 import isValid as _shiboken_isValid
else:
    try:
        from PySide6.QtWebEngineWidgets import QWebEngineView
    except Exception:
        QWebEngineView = None  # type: ignore[assignment]
    try:
        from PySide6.QtWebEngineCore import QWebEnginePage
    except Exception:
        QWebEnginePage = None  # type: ignore[assignment]
    try:
        from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEngineSettings
    except Exception:
        QWebEngineProfile = None  # type: ignore[assignment]
        QWebEngineSettings = None  # type: ignore[assignment]
    try:
        from shiboken6 import isValid as _shiboken_isValid
    except Exception:
        _shiboken_isValid = None  # type: ignore[assignment]

from slicead.app.thread_lifecycle import log_thread_event, stop_qthread
from slicead.domain.models import normalize_tool_capability_mode
from slicead.resources.paths import get_resource_path
from slicead.ui.llm_chat_state import LlmChatState
from slicead.ui.styles.theme_manager import ThemeEngine
from PySide6.QtSvg import QSvgRenderer


def _clear_layout(layout) -> None:
    """安全清空 layout 中的所有子 widget。"""
    if layout is None:
        return
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.deleteLater()
        else:
            sub_layout = item.layout()
            if sub_layout is not None:
                _clear_layout(sub_layout)


MERMAID_BLOCK_RE = re.compile(r"```mermaid[ \t]*\r?\n(.*?)```", re.IGNORECASE | re.DOTALL)
FENCED_CODE_BLOCK_RE = re.compile(r"(^|\n)(```|~~~)[^\n]*\n.*?(?:\n\2[ \t]*(?=\n|$)|$)", re.DOTALL)
INLINE_CODE_SPAN_RE = re.compile(r"`+[^`\n]*`+")
LATEX_COMMAND_BLOCK_RE = re.compile(r"(?<!\\)\\(?:\(|\[).*?(?<!\\)\\(?:\)|\])", re.DOTALL)
LATEX_ENV_NAMES = (
        "equation",
        "equation*",
        "align",
        "align*",
        "alignat",
        "alignat*",
        "gather",
        "gather*",
        "multline",
        "multline*",
        "split",
        "cases",
        "matrix",
        "pmatrix",
        "bmatrix",
        "vmatrix",
        "Vmatrix",
        "array",
        "CD",
)
LATEX_ENV_PATTERN = "|".join(re.escape(name) for name in LATEX_ENV_NAMES)
LATEX_ENV_RE = re.compile(r"\\begin\{(?:" + LATEX_ENV_PATTERN + r")\}", re.IGNORECASE)
LATEX_ENV_BEGIN_RE = re.compile(r"\\begin\{(" + LATEX_ENV_PATTERN + r")\}", re.IGNORECASE)
LATEX_MARKDOWN_PLACEHOLDER_PREFIX = "SLICEAD_LATEX_MATH_PLACEHOLDER_"
MERMAID_PREVIEW_HEIGHT = 220
LATEX_PREVIEW_MIN_HEIGHT = 28
MERMAID_SCROLL_RETRY_MS = (0, 50, 140)
LATEX_HEIGHT_REFRESH_RETRY_MS = (0, 50, 160, 320)
CHAT_WIDTH_REFRESH_RETRY_MS = (0, 140, 480)
SIDEBAR_WIDTH_JITTER_TOLERANCE = 8
MERMAID_ZOOM_MIN = 0.5
MERMAID_ZOOM_MAX = 2.4
MERMAID_ZOOM_STEP = 0.12
SESSION_HISTORY_TITLE_MAX_CHARS = 10
CHAT_INITIAL_RESTORE_ROWS = 20
CHAT_OLDER_RESTORE_BATCH_ROWS = 20
CONVERSATION_MODE_VALUES = {"default", "socratic", "exam"}
TRACE_PROCESS_CARD_REFRESH_INTERVAL_MS = 80
TRACE_CHAT_LAYOUT_REFRESH_INTERVAL_MS = 100
EXAM_OVERVIEW_LOADING_TEXT = "正在获悉目前的掌握程度与应试进度..."
TOOL_DISPLAY_NAMES_ZH = {
    "get_current_page": "读取当前位置",
    "read_cached_tool_result": "读取证据片段",
    "get_book_marks": "读取书籍标记",
    "check_anki_connectivity": "检查 Anki 连接",
    "read_anki_deck_cards": "读取 Anki 牌组卡片",
    "search_anki_cards": "搜索 Anki 卡片",
    "get_anki_deck_stats": "读取 Anki 牌组统计",
    "get_toc": "读取目录",
    "read_page_text": "阅读页面文本",
    "extract_vocabulary_cards_from_text": "解析词汇卡片",
    "read_page_word_boxes": "读取文字坐标",
    "search_book_text": "全文检索",
    "vector_search": "向量检索",
    "locate_toc_pages_by_text": "定位目录页",
    "toc_toolchain_extract_lines": "抽取目录文本行",
    "toc_toolchain_infer_entries": "推断目录条目",
    "toc_toolchain_calibrate_pages": "校准目录页码",
    "toc_toolchain_build_draft": "生成目录草稿",
    "analyze_toc_page_image": "分析目录页图片",
    "edit_toc": "写入目录",
    "save_knowledge_note": "保存知识笔记",
    "rewrite_knowledge_graph": "重写知识图谱",
    "jump_to_page": "跳转页面",
    "jump_to_chapter": "跳转章节",
    "add_bookmark": "添加书签",
    "add_highlight_mark": "添加高亮",
    "add_underline_mark": "添加下划线",
    "set_guided_focus_mark": "设置引导焦点",
    "add_text_note": "添加文本笔记",
    "insert_textbox": "插入文本框",
    "update_mark_style": "更新标记样式",
    "update_textbox_style": "更新文本框样式",
    "toggle_textbox_hidden": "切换文本框显示",
    "update_text_note": "更新文本笔记",
    "import_vocabulary_words_to_anki": "导入词汇卡片到 Anki",
    "delete_anki_decks": "删除 Anki 牌组",
    "delete_anki_notes": "删除 Anki 笔记",
    "delete_mark": "删除标记",
    "delete_textbox": "删除文本框",
    "exam_get_session_overview": "读取应试会话概览",
    "exam_get_mastery_snapshot": "读取掌握度快照",
    "exam_check_anki_connectivity": "检查应试 Anki 连接",
    "exam_start_practice_session": "开始应试练习",
    "exam_write_anki_practice_deck": "写入应试 Anki 练习牌组",
    "exam_refresh_anki_practice": "刷新应试 Anki 练习",
    "exam_open_anki_deck": "打开 Anki 牌组",
    "exam_finish_anki_practice": "完成 Anki 练习",
    "exam_select_workbook_question": "选择练习册题目",
    "exam_build_workbook_question_index": "构建练习册题目索引",
    "exam_submit_workbook_answer": "提交练习册答案",
    "exam_next_practice_item": "获取下一道练习题",
    "exam_finish_practice_session": "结束应试练习",
}


def _clone_trace_events(items: Any) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        return []
    allowed = {
        "request_id",
        "type",
        "title",
        "status",
        "detail",
        "tool",
        "arguments_preview",
        "result_preview",
        "duration_ms",
        "ts",
    }
    result: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_item = cast(dict[str, Any], item)
        event: dict[str, Any] = {}
        for key in allowed:
            if key not in raw_item:
                continue
            value = raw_item.get(key)
            if key == "duration_ms":
                try:
                    event[key] = int(value or 0)
                except Exception:
                    event[key] = 0
            elif key == "ts":
                try:
                    event[key] = float(value or 0.0)
                except Exception:
                    event[key] = 0.0
            else:
                event[key] = str(value or "")
        if event:
            result.append(event)
    return result[-240:]


def _clone_chat_messages(items: Any) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        return []

    result: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_item = cast(dict[str, Any], item)
        role = str(raw_item.get("role", "") or "").strip()
        content = str(raw_item.get("content", "") or "")
        if not role:
            continue
        row: dict[str, Any] = {"role": role, "content": content}
        if role == "process":
            row["trace_events"] = _clone_trace_events(raw_item.get("trace_events", []))
            row["collapsed"] = bool(raw_item.get("collapsed", True))
        turn_id = str(raw_item.get("llm_turn_id", "") or "").strip()
        if turn_id:
            row["llm_turn_id"] = turn_id
        raw_actions = raw_item.get("llm_actions", [])
        if isinstance(raw_actions, list):
            actions = [dict(action) for action in raw_actions if isinstance(action, dict)]
            if actions:
                row["llm_actions"] = actions
        result.append(row)
    return result


def _normalize_conversation_mode_value(mode: Any) -> str:
    clean_mode = str(mode or "default").strip().lower()
    if clean_mode == "review":
        clean_mode = "exam"
    if clean_mode not in CONVERSATION_MODE_VALUES:
        clean_mode = "default"
    return clean_mode


def _clean_session_title_source(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    text = re.sub(r"https?://\S+", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"[\r\n\t]+", " ", text)
    text = re.sub(r"[#*_`~>\[\]{}<>《》【】""\"']+", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip(" -_：:，,。.!！?？、;；")


def _trim_session_title(text: str) -> str:
    clean_text = _clean_session_title_source(text)
    if not clean_text:
        return ""
    if re.search(r"[\u4e00-\u9fff]", clean_text):
        clean_text = re.sub(r"\s+", "", clean_text)
    if len(clean_text) <= SESSION_HISTORY_TITLE_MAX_CHARS:
        return clean_text
    return clean_text[:SESSION_HISTORY_TITLE_MAX_CHARS].strip()


def _extract_session_topic_title(value: Any, fallback: Any = "") -> str:
    text = _clean_session_title_source(value)
    if text:
        text = re.split(r"[。！？!?；;]", text, maxsplit=1)[0].strip()
        prefix_patterns = (
            r"^(?:请|麻烦|帮我|帮忙|能不能|能否|可以)?(?:简单|详细)?"
            r"(?:解释|说明|讲解|分析|介绍|总结|概括|梳理|回答|说说|聊聊)(?:一下|下)?"
            r"(?:这个|这段|这句话|以下|下列|当前页|这页|关于)?",
            r"^(?:什么是|何为|啥是|如何理解|怎么理解|为什么|为何|请问)",
        )
        for pattern in prefix_patterns:
            text = re.sub(pattern, "", text, count=1).strip()
        suffix_patterns = (
            r"(?:是什么|是啥|什么意思|有何含义|的含义|的定义|的概念|的关系|的区别)$",
            r"(?:吗|呢|吧)$",
        )
        for pattern in suffix_patterns:
            text = re.sub(pattern, "", text, count=1).strip()
        generic_text = re.sub(r"[\s\W_]+", "", text, flags=re.UNICODE)
        if generic_text in {"这个", "这里", "这段", "这段话", "这句话", "当前页", "本页"}:
            text = ""

    title = _trim_session_title(text)
    if title:
        return title
    fallback_title = _trim_session_title(fallback)
    return fallback_title or "未命名会话"


def _strip_surrogate_codepoints(text: str) -> str:
        return re.sub(r"[\ud800-\udfff]", "", str(text or ""))


def _trim_markdown_segment(text: str) -> str:
        segment = str(text or "").strip("\n")
        return segment if segment.strip() else ""


def _strip_markdown_code_regions(text: str) -> str:
        raw = str(text or "")
        if not raw:
                return ""
        without_blocks = FENCED_CODE_BLOCK_RE.sub(lambda match: "\n" + (" " * max(0, len(match.group(0)) - 1)), raw)
        return INLINE_CODE_SPAN_RE.sub(lambda match: " " * len(match.group(0)), without_blocks)


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
        if not ranges:
                return []
        result: list[tuple[int, int]] = []
        for start, end in sorted(ranges):
                clean_start = max(0, int(start))
                clean_end = max(clean_start, int(end))
                if not result or clean_start >= result[-1][1]:
                        result.append((clean_start, clean_end))
                        continue
                result[-1] = (result[-1][0], max(result[-1][1], clean_end))
        return result


def _range_overlaps(target: tuple[int, int], ranges: list[tuple[int, int]]) -> bool:
        start, end = target
        return any(start < range_end and end > range_start for range_start, range_end in ranges)


def _markdown_code_region_ranges(text: str) -> list[tuple[int, int]]:
        raw = str(text or "")
        if not raw:
                return []
        fenced_ranges = [(match.start(), match.end()) for match in FENCED_CODE_BLOCK_RE.finditer(raw)]
        inline_ranges = [
                (match.start(), match.end())
                for match in INLINE_CODE_SPAN_RE.finditer(raw)
                if not _range_overlaps((match.start(), match.end()), fenced_ranges)
        ]
        return _merge_ranges(fenced_ranges + inline_ranges)


def _plain_text_ranges_outside_markdown_code(text: str) -> list[tuple[int, int]]:
        raw = str(text or "")
        if not raw:
                return []
        ranges: list[tuple[int, int]] = []
        cursor = 0
        for start, end in _markdown_code_region_ranges(raw):
                if cursor < start:
                        ranges.append((cursor, start))
                cursor = max(cursor, end)
        if cursor < len(raw):
                ranges.append((cursor, len(raw)))
        return ranges


def _is_unescaped_at(text: str, index: int) -> bool:
        raw = str(text or "")
        slash_count = 0
        cursor = int(index) - 1
        while cursor >= 0 and raw[cursor] == "\\":
                slash_count += 1
                cursor -= 1
        return slash_count % 2 == 0


def _find_unescaped(text: str, needle: str, start: int = 0) -> int:
        raw = str(text or "")
        clean_needle = str(needle or "")
        if not clean_needle:
                return -1
        index = raw.find(clean_needle, max(0, int(start)))
        while index >= 0:
                if _is_unescaped_at(raw, index):
                        return index
                index = raw.find(clean_needle, index + 1)
        return -1


def _find_latex_math_spans_in_plain_text(text: str) -> list[tuple[int, int]]:
        raw = str(text or "")
        spans: list[tuple[int, int]] = []
        index = 0
        while index < len(raw):
                if raw.startswith("$$", index) and _is_unescaped_at(raw, index):
                        close_index = _find_unescaped(raw, "$$", index + 2)
                        if close_index >= 0:
                                content = raw[index + 2 : close_index]
                                if content.strip():
                                        spans.append((index, close_index + 2))
                                        index = close_index + 2
                                        continue
                        index += 2
                        continue

                if raw.startswith("\\(", index) and _is_unescaped_at(raw, index):
                        close_index = _find_unescaped(raw, "\\)", index + 2)
                        if close_index >= 0:
                                content = raw[index + 2 : close_index]
                                if content.strip():
                                        spans.append((index, close_index + 2))
                                        index = close_index + 2
                                        continue
                        index += 2
                        continue

                if raw.startswith("\\[", index) and _is_unescaped_at(raw, index):
                        close_index = _find_unescaped(raw, "\\]", index + 2)
                        if close_index >= 0:
                                content = raw[index + 2 : close_index]
                                if content.strip():
                                        spans.append((index, close_index + 2))
                                        index = close_index + 2
                                        continue
                        index += 2
                        continue

                env_match = LATEX_ENV_BEGIN_RE.match(raw, index)
                if env_match and _is_unescaped_at(raw, index):
                        env_name = env_match.group(1)
                        close_token = f"\\end{{{env_name}}}"
                        close_index = _find_unescaped(raw, close_token, env_match.end())
                        if close_index >= 0:
                                content = raw[env_match.end() : close_index]
                                if content.strip():
                                        spans.append((index, close_index + len(close_token)))
                                        index = close_index + len(close_token)
                                        continue
                        index = env_match.end()
                        continue

                if raw[index] == "$" and _is_unescaped_at(raw, index):
                        next_char = raw[index + 1 : index + 2]
                        if next_char in {"", "$", " ", "\t", "\r", "\n"} or next_char.isdigit():
                                index += 1
                                continue
                        close_index = _find_unescaped(raw, "$", index + 1)
                        if close_index >= 0:
                                content = raw[index + 1 : close_index]
                                after = raw[close_index + 1 : close_index + 2]
                                if (
                                        content.strip()
                                        and content == content.strip()
                                        and "\n\n" not in content
                                        and len(content) <= 300
                                        and not after.isdigit()
                                ):
                                        spans.append((index, close_index + 1))
                                        index = close_index + 1
                                        continue
                                index = close_index + 1
                                continue

                index += 1
        return spans


def _find_latex_math_spans(text: str) -> list[tuple[int, int]]:
        raw = str(text or "")
        if not raw:
                return []
        spans: list[tuple[int, int]] = []
        for start, end in _plain_text_ranges_outside_markdown_code(raw):
                segment = raw[start:end]
                spans.extend((start + span_start, start + span_end) for span_start, span_end in _find_latex_math_spans_in_plain_text(segment))
        return _merge_ranges(spans)


def _has_inline_dollar_math(text: str) -> bool:
        raw = str(text or "")
        start = 0
        while True:
                open_index = raw.find("$", start)
                if open_index < 0:
                        return False
                if open_index > 0 and raw[open_index - 1] == "\\":
                        start = open_index + 1
                        continue
                next_char = raw[open_index + 1 : open_index + 2]
                if next_char in {"", "$", " ", "\t", "\r", "\n"} or next_char.isdigit():
                        start = open_index + 1
                        continue
                close_index = open_index + 1
                while True:
                        close_index = raw.find("$", close_index + 1)
                        if close_index < 0:
                                return False
                        if close_index > 0 and raw[close_index - 1] == "\\":
                                continue
                        break
                content = raw[open_index + 1 : close_index]
                after = raw[close_index + 1 : close_index + 2]
                if (
                        content.strip()
                        and content == content.strip()
                        and "\n\n" not in content
                        and len(content) <= 300
                        and not after.isdigit()
                ):
                        return True
                start = close_index + 1


def _contains_latex_math(text: str) -> bool:
        return bool(_find_latex_math_spans(text))


def _get_local_katex_dir_path() -> str:
        return get_resource_path("assets/katex")


def _get_local_katex_asset_paths() -> dict[str, str]:
        base_dir = _get_local_katex_dir_path()
        return {
                "css": os.path.join(base_dir, "katex.min.css"),
                "katex_js": os.path.join(base_dir, "katex.min.js"),
                "auto_render_js": os.path.join(base_dir, "contrib", "auto-render.min.js"),
        }


def _get_local_katex_asset_urls() -> dict[str, str]:
        return {key: QUrl.fromLocalFile(path).toString() for key, path in _get_local_katex_asset_paths().items()}


def _has_local_katex_assets() -> bool:
        paths = _get_local_katex_asset_paths()
        return all(os.path.exists(path) for path in paths.values())


def _can_render_latex_markdown() -> bool:
        return QWebEngineView is not None and QWebEnginePage is not None and _has_local_katex_assets()


def _escape_html_attr(value: Any) -> str:
        return (
                str(value or "")
                .replace("&", "&amp;")
                .replace('"', "&quot;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
        )


def _escape_html_text(value: Any) -> str:
        return (
                str(value or "")
                .replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
        )


def _protect_latex_math_for_markdown(text: str) -> tuple[str, list[tuple[str, str]]]:
        raw = str(text or "")
        spans = _find_latex_math_spans(raw)
        if not spans:
                return raw, []
        parts: list[str] = []
        replacements: list[tuple[str, str]] = []
        cursor = 0
        for index, (start, end) in enumerate(spans):
                token = f"{LATEX_MARKDOWN_PLACEHOLDER_PREFIX}{index:04d}"
                parts.append(raw[cursor:start])
                parts.append(token)
                replacements.append((token, raw[start:end]))
                cursor = end
        parts.append(raw[cursor:])
        return "".join(parts), replacements


def _restore_latex_math_placeholders(markdown_html: str, replacements: list[tuple[str, str]]) -> str:
        html = str(markdown_html or "")
        for token, math_text in replacements:
                html = html.replace(token, _escape_html_text(math_text))
        return html


_INLINE_BG_RE = re.compile(r"background(?:-color)?\s*:\s*[^;\"'}\s]+;?\s*")

def _extract_html_body(markdown_html: str) -> str:
        raw = str(markdown_html or "")
        match = re.search(r"<body[^>]*>(.*?)</body>", raw, flags=re.IGNORECASE | re.DOTALL)
        body = match.group(1) if match else raw
        # 移除 Qt markdown 转换产生的 inline background 样式（如 <pre style="background-color: #f6f8fa">）
        body = _INLINE_BG_RE.sub("", body)
        return body


def _build_katex_markdown_html(markdown_html: str, asset_urls: dict[str, str], theme: dict[str, str] | None = None) -> str:
        from slicead.ui.styles.theme_manager import ThemeEngine
        theme = dict(theme or {})
        default_text = ThemeEngine.night_dim("#e5e7eb")
        default_link = ThemeEngine.night_dim("#93c5fd")
        text_color = _escape_html_attr(theme.get("text_color", default_text))
        link_color = _escape_html_attr(theme.get("link_color", default_link))
        code_bg = _escape_html_attr(theme.get("code_bg", "rgba(15, 23, 42, 0.72)"))
        border_color = _escape_html_attr(theme.get("border_color", "#334155"))
        blockquote_color = ThemeEngine.night_dim("#cbd5e1")
        css_url = _escape_html_attr(asset_urls.get("css", ""))
        katex_js_url = _escape_html_attr(asset_urls.get("katex_js", ""))
        auto_render_js_url = _escape_html_attr(asset_urls.get("auto_render_js", ""))
        body_html = _extract_html_body(markdown_html)
        return f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8" />
    <link rel="stylesheet" href="{css_url}" />
    <style>
        html, body {{
            margin: 0;
            padding: 0;
            background: transparent;
            color: {text_color};
            font-family: "Segoe UI", "Microsoft YaHei", sans-serif;
            font-size: 13px;
            line-height: 1.55;
            overflow: hidden;
        }}
        body {{
            box-sizing: border-box;
            width: 100%;
            padding: 0 1px 2px 0;
        }}
        * {{ color: {text_color} !important; }}
        p {{ margin: 0 0 0.7em 0; }}
        p:last-child {{ margin-bottom: 0; }}
        a {{ color: {link_color}; text-decoration: underline; }}
        ul, ol {{ margin-top: 0.35em; margin-bottom: 0.7em; padding-left: 1.5em; }}
        blockquote {{
            border-left: 3px solid {border_color};
            margin: 0.55em 0;
            padding: 0.1em 0 0.1em 0.85em;
            color: {blockquote_color};
        }}
        code {{
            background: {code_bg};
            border: 1px solid {border_color};
            border-radius: 4px;
            padding: 1px 4px;
            font-family: Consolas, "Courier New", monospace;
        }}
        pre {{
            background: {code_bg};
            border: 1px solid {border_color};
            border-radius: 8px;
            padding: 8px;
            overflow-x: auto;
            white-space: pre-wrap;
        }}
        pre code {{ border: none; padding: 0; background: transparent; }}
        table {{ border-collapse: collapse; max-width: 100%; }}
        th, td {{ border: 1px solid {border_color}; padding: 4px 6px; }}
        img {{ max-width: 100%; }}
        .katex-display {{
            margin: 0.55em 0;
            overflow-x: auto;
            overflow-y: hidden;
        }}
        .katex {{ color: {text_color}; }}
    </style>
    <script src="{katex_js_url}"></script>
    <script src="{auto_render_js_url}"></script>
</head>
<body>
{body_html}
<script>
    function sliceadMeasureHeight() {{
        const body = document.body;
        const root = document.documentElement;
        return Math.ceil(Math.max(
            body ? body.scrollHeight : 0,
            body ? body.offsetHeight : 0,
            root ? root.scrollHeight : 0,
            root ? root.offsetHeight : 0,
            {LATEX_PREVIEW_MIN_HEIGHT}
        ));
    }}

    function sliceadRenderMath() {{
        if (typeof renderMathInElement === "undefined") {{
            return;
        }}
        try {{
            renderMathInElement(document.body, {{
                delimiters: [
                    {{left: "$$", right: "$$", display: true}},
                    {{left: "\\\\[", right: "\\\\]", display: true}},
                    {{left: "$", right: "$", display: false}},
                    {{left: "\\\\(", right: "\\\\)", display: false}},
                    {{left: "\\\\begin{{equation}}", right: "\\\\end{{equation}}", display: true}},
                    {{left: "\\\\begin{{equation*}}", right: "\\\\end{{equation*}}", display: true}},
                    {{left: "\\\\begin{{align}}", right: "\\\\end{{align}}", display: true}},
                    {{left: "\\\\begin{{align*}}", right: "\\\\end{{align*}}", display: true}},
                    {{left: "\\\\begin{{alignat}}", right: "\\\\end{{alignat}}", display: true}},
                    {{left: "\\\\begin{{alignat*}}", right: "\\\\end{{alignat*}}", display: true}},
                    {{left: "\\\\begin{{gather}}", right: "\\\\end{{gather}}", display: true}},
                    {{left: "\\\\begin{{gather*}}", right: "\\\\end{{gather*}}", display: true}},
                    {{left: "\\\\begin{{multline}}", right: "\\\\end{{multline}}", display: true}},
                    {{left: "\\\\begin{{multline*}}", right: "\\\\end{{multline*}}", display: true}},
                    {{left: "\\\\begin{{split}}", right: "\\\\end{{split}}", display: true}},
                    {{left: "\\\\begin{{cases}}", right: "\\\\end{{cases}}", display: true}},
                    {{left: "\\\\begin{{matrix}}", right: "\\\\end{{matrix}}", display: true}},
                    {{left: "\\\\begin{{pmatrix}}", right: "\\\\end{{pmatrix}}", display: true}},
                    {{left: "\\\\begin{{bmatrix}}", right: "\\\\end{{bmatrix}}", display: true}},
                    {{left: "\\\\begin{{vmatrix}}", right: "\\\\end{{vmatrix}}", display: true}},
                    {{left: "\\\\begin{{Vmatrix}}", right: "\\\\end{{Vmatrix}}", display: true}},
                    {{left: "\\\\begin{{array}}", right: "\\\\end{{array}}", display: true}},
                    {{left: "\\\\begin{{CD}}", right: "\\\\end{{CD}}", display: true}}
                ],
                throwOnError: false,
                strict: "ignore",
                trust: false
            }});
        }} catch (_error) {{
        }}
    }}

    if (document.readyState === "loading") {{
        document.addEventListener("DOMContentLoaded", sliceadRenderMath, {{once: true}});
    }} else {{
        sliceadRenderMath();
    }}
</script>
</body>
</html>"""


def _render_markdown_html_for_katex(text: str) -> str:
        renderer = QTextBrowser()
        renderer.document().setDocumentMargin(0)
        renderer.document().setDefaultStyleSheet(
                "body { background-color: transparent; margin: 0; padding: 0; }"
                "p { margin-top: 0; margin-bottom: 0; }"
                "a { color: #93c5fd; text-decoration: underline; }"
        )
        markdown_text, latex_replacements = _protect_latex_math_for_markdown(str(text or ""))
        renderer.setMarkdown(markdown_text)
        html = renderer.toHtml()
        if "white-space: pre-wrap;" in html:
                html = html.replace("white-space: pre-wrap;", "white-space: normal;")
        if latex_replacements:
                html = _restore_latex_math_placeholders(html, latex_replacements)
        renderer.deleteLater()
        return html


class AutoGrowChatInput(QPlainTextEdit):
    returnPressed = Signal()
    focusGained = Signal()

    _MAX_VISIBLE_LINES = 5
    _EXTRA_HEIGHT = 14

    def __init__(
        self,
        parent=None,
        *,
        read_only: bool = False,
        submit_on_return: bool = True,
        extra_height: int | None = None,
    ):
        super().__init__(parent)
        self._submit_on_return = bool(submit_on_return)
        self._extra_height = int(self._EXTRA_HEIGHT if extra_height is None else extra_height)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setTabChangesFocus(True)
        self.setReadOnly(bool(read_only))
        if read_only:
            self.setTabChangesFocus(False)
            self.setCursorWidth(0)
        self.textChanged.connect(self._sync_height_to_document)
        QTimer.singleShot(0, self._sync_height_to_document)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.focusGained.emit()

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        self.focusGained.emit()

    def text(self) -> str:
        return self.toPlainText()

    def setText(self, text: str):
        self.setPlainText(str(text or ""))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_height_to_document()

    def keyPressEvent(self, event):
        if self._submit_on_return and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if bool(self.property("slicead.ime_composing")):
                super().keyPressEvent(event)
                return
            if bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                super().keyPressEvent(event)
                return
            self.returnPressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def sync_height_to_document(self, wrap_width: int | None = None):
        if wrap_width is not None:
            self.setProperty("chat_forced_wrap_width", max(1, int(wrap_width or 1)))
        self._sync_height_to_document()

    def natural_content_width(self) -> int:
        lines = str(self.toPlainText() or "").splitlines() or [""]
        metrics = self.fontMetrics()
        text_width = max(metrics.horizontalAdvance(line or " ") for line in lines)
        chrome_width = int(self.frameWidth() * 2 + self.document().documentMargin() * 2 + 4)
        return max(1, int(text_width + chrome_width))

    def _sync_height_to_document(self):
        forced_width = self.property("chat_forced_wrap_width")
        try:
            viewport_width = int(forced_width) if forced_width not in (None, "") else 0
        except Exception:
            viewport_width = 0
        if viewport_width <= 0:
            viewport_width = max(1, int(self.viewport().width() or self.width() or 1))
        self.document().setTextWidth(viewport_width)
        visual_lines = 0
        block = self.document().firstBlock()
        while block.isValid():
            layout = block.layout()
            visual_lines += max(1, int(layout.lineCount() or 1))
            block = block.next()
        visual_lines = max(1, visual_lines)
        line_height = max(1, int(self.fontMetrics().lineSpacing() or 1))
        chrome_height = int(self.frameWidth() * 2 + self.document().documentMargin() * 2 + self._extra_height)
        min_height = line_height + chrome_height
        max_height = line_height * self._MAX_VISIBLE_LINES + chrome_height
        target_height = min(max(visual_lines * line_height + chrome_height, min_height), max_height)
        if self.height() != target_height:
            self.setFixedHeight(target_height)
            self.updateGeometry()
        policy = (
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if visual_lines > self._MAX_VISIBLE_LINES
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        if self.verticalScrollBarPolicy() != policy:
            self.setVerticalScrollBarPolicy(policy)


def _split_markdown_mermaid_blocks(text: str) -> list[dict[str, str]]:
        raw = str(text or "")
        if not raw:
                return []

        segments: list[dict[str, str]] = []
        last_end = 0
        for match in MERMAID_BLOCK_RE.finditer(raw):
                prefix = _trim_markdown_segment(raw[last_end:match.start()])
                if prefix:
                        segments.append({"kind": "markdown", "content": prefix})

                markup = _strip_surrogate_codepoints(match.group(1)).strip()
                if markup:
                        segments.append({"kind": "mermaid", "content": markup})
                last_end = match.end()

        suffix = _trim_markdown_segment(raw[last_end:])
        if suffix:
                segments.append({"kind": "markdown", "content": suffix})

        if segments:
                return segments

        normalized = _trim_markdown_segment(raw)
        return [{"kind": "markdown", "content": normalized}] if normalized else []


def _strip_mermaid_code_blocks(text: str) -> str:
        raw = str(text or "")
        if not raw:
                return ""
        cleaned = MERMAID_BLOCK_RE.sub("\n", raw)
        normalized_lines = [line.rstrip() for line in cleaned.splitlines()]
        collapsed = re.sub(r"\n{3,}", "\n\n", "\n".join(normalized_lines))
        return collapsed.strip()


def _get_local_mermaid_script_path() -> str:
        return get_resource_path("assets/mermaid/mermaid.min.js")


def _get_local_mermaid_script_url() -> str:
        return QUrl.fromLocalFile(_get_local_mermaid_script_path()).toString()


def _build_mermaid_html(markup: str, script_url: str, *, container_height: str = "220px") -> str:
        encoded_markup = json.dumps(_strip_surrogate_codepoints(markup), ensure_ascii=False)
        encoded_script_url = str(script_url or "").replace("&", "&amp;").replace('"', "&quot;")
        return f"""<!DOCTYPE html>
<html>
<head>
    <meta charset=\"utf-8\" />
    <style>
        html, body {{
            margin: 0;
            padding: 0;
            background: #0f172a;
            color: #cbd5e1;
            font-family: 'Segoe UI', sans-serif;
            overflow: hidden;
            height: 100%;
        }}
        #wrap {{
            box-sizing: border-box;
            width: 100%;
            height: {container_height};
            padding: 12px;
            overflow: auto;
            cursor: default;
        }}
        #status {{
            font-size: 12px;
            color: #93c5fd;
            margin-bottom: 8px;
        }}
        #fallback {{
            white-space: pre-wrap;
            font-family: Consolas, monospace;
            font-size: 12px;
            color: #cbd5e1;
            background: rgba(15, 23, 42, 0.65);
            border: 1px solid #334155;
            border-radius: 8px;
            padding: 10px;
        }}
        .mermaid {{
            display: flex;
            justify-content: center;
            min-height: 140px;
        }}
    </style>
    <script src=\"{encoded_script_url}\"></script>
</head>
<body>
    <div id=\"wrap\">
        <div id=\"status\">正在渲染关系图...</div>
        <div id=\"graph\" class=\"mermaid\"></div>
        <pre id=\"fallback\" hidden></pre>
    </div>
    <script>
        const source = {encoded_markup};
        const graph = document.getElementById('graph');
        const statusEl = document.getElementById('status');
        const fallbackEl = document.getElementById('fallback');

        function showFallback(message) {{
            if (statusEl) {{
                statusEl.textContent = message;
            }}
            fallbackEl.hidden = false;
            fallbackEl.textContent = source;
            graph.hidden = true;
        }}

        function renderGraph() {{
            graph.textContent = source;
            if (typeof mermaid === 'undefined') {{
                showFallback('关系图组件未加载，显示 Mermaid 源码');
                return;
            }}
            try {{
                mermaid.initialize({{
                    startOnLoad: false,
                    securityLevel: 'strict',
                    theme: 'neutral',
                    flowchart: {{ useMaxWidth: false, htmlLabels: true }},
                }});
                Promise.resolve(mermaid.run({{ nodes: [graph] }})).then(() => {{
                    if (statusEl && statusEl.parentNode) {{
                        statusEl.parentNode.removeChild(statusEl);
                    }}
                }}).catch(() => {{
                    showFallback('关系图渲染失败，显示 Mermaid 源码');
                }});
            }} catch (_error) {{
                showFallback('关系图渲染失败，显示 Mermaid 源码');
            }}
        }}

        window.setTimeout(() => {{
            if (statusEl && statusEl.isConnected) {{
                showFallback('关系图资源未就绪，显示 Mermaid 源码');
            }}
        }}, 3000);

        if (document.readyState === 'loading') {{
            document.addEventListener('DOMContentLoaded', renderGraph, {{ once: true }});
        }} else {{
            renderGraph();
        }}
    </script>
</body>
</html>"""


def _write_standalone_mermaid_html(markup: str, script_url: str) -> str:
        temp_dir = os.path.join(tempfile.gettempdir(), "slicead_mermaid")
        os.makedirs(temp_dir, exist_ok=True)
        digest = hashlib.sha1(markup.encode("utf-8", errors="ignore")).hexdigest()[:16]
        target_path = os.path.join(temp_dir, f"mermaid_{digest}.html")
        html = _build_mermaid_html(markup, script_url, container_height="calc(100vh - 24px)")
        with open(target_path, "w", encoding="utf-8") as handle:
                handle.write(html)
        return target_path


if QWebEngineView is not None:
    class MermaidCanvasView(QWebEngineView):
        def __init__(self, parent: QWidget | None = None):
            super().__init__(parent)
            self._drag_active = False
            self._last_drag_pos: tuple[int, int] | None = None
            self.setMouseTracking(True)
            self.setCursor(Qt.CursorShape.OpenHandCursor)

        def wheelEvent(self, event: QWheelEvent):
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                delta_steps = event.angleDelta().y() / 120.0
                if delta_steps:
                    next_zoom = self.zoomFactor() + (delta_steps * MERMAID_ZOOM_STEP)
                    next_zoom = max(MERMAID_ZOOM_MIN, min(MERMAID_ZOOM_MAX, next_zoom))
                    self.setZoomFactor(next_zoom)
                event.accept()
                return
            super().wheelEvent(event)

        def mousePressEvent(self, event: QMouseEvent):
            if event.button() == Qt.MouseButton.LeftButton:
                pos = event.position().toPoint()
                self._drag_active = True
                self._last_drag_pos = (pos.x(), pos.y())
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                event.accept()
                return
            super().mousePressEvent(event)

        def mouseMoveEvent(self, event: QMouseEvent):
            if self._drag_active and self._last_drag_pos is not None:
                pos = event.position().toPoint()
                dx = pos.x() - self._last_drag_pos[0]
                dy = pos.y() - self._last_drag_pos[1]
                self._last_drag_pos = (pos.x(), pos.y())
                if dx or dy:
                    self.page().runJavaScript(
                        "const wrap = document.getElementById('wrap') || document.scrollingElement || document.documentElement;"
                        f"if (wrap) {{ wrap.scrollLeft -= {int(dx)}; wrap.scrollTop -= {int(dy)}; }}"
                    )
                event.accept()
                return
            super().mouseMoveEvent(event)

        def mouseReleaseEvent(self, event: QMouseEvent):
            if event.button() == Qt.MouseButton.LeftButton:
                self._drag_active = False
                self._last_drag_pos = None
                self.setCursor(Qt.CursorShape.OpenHandCursor)
                event.accept()
                return
            super().mouseReleaseEvent(event)


    if QWebEnginePage is not None:
        class LatexMarkdownPage(QWebEnginePage):
            linkClicked = Signal(QUrl)

            def acceptNavigationRequest(self, url, navigation_type: Any, is_main_frame: bool):
                if "LinkClicked" in str(navigation_type):
                    self.linkClicked.emit(url)
                    return False
                return super().acceptNavigationRequest(url, navigation_type, is_main_frame)


    class LatexMarkdownView(QWebEngineView):
        def __init__(self, link_handler=None, parent: QWidget | None = None):
            super().__init__(parent)
            if QWebEnginePage is not None:
                page = LatexMarkdownPage(self)
                if callable(link_handler):
                    page.linkClicked.connect(link_handler)
                self.setPage(page)
            self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.setStyleSheet("background: transparent; border: none;")
            try:
                self.page().setBackgroundColor(QColor(0, 0, 0, 0))
            except Exception:
                pass


class MermaidPreviewCard(QWidget):
    def __init__(self, markup: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._markup = _strip_surrogate_codepoints(markup).strip()
        self._mermaid_script_path = _get_local_mermaid_script_path()
        self._mermaid_script_url = _get_local_mermaid_script_url()
        self.setProperty("chat_mermaid_card", True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 2)
        layout.setSpacing(6)

        header = QWidget(self)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(8)

        title = QLabel("关系图", header)
        title.setStyleSheet("color: #93c5fd; font-size: 9pt; font-weight: 600; padding-left: 2px;")
        header_layout.addWidget(title)
        header_layout.addStretch(1)

        self.btn_open_external = QPushButton("浏览器打开", header)
        self.btn_open_external.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_external.setMinimumHeight(24)
        self.btn_open_external.setStyleSheet(
            "QPushButton { background: #172554; color: #dbeafe; border: 1px solid #1d4ed8; border-radius: 6px; padding: 3px 8px; font-size: 9pt; }"
            "QPushButton:hover { background: #1e3a8a; }"
        )
        self.btn_open_external.clicked.connect(self._open_in_browser)
        header_layout.addWidget(self.btn_open_external)
        layout.addWidget(header)

        if QWebEngineView is None or not os.path.exists(self._mermaid_script_path):
            fallback = QTextBrowser(self)
            fallback.setReadOnly(True)
            fallback.setPlainText(self._markup or "关系图为空")
            fallback.setFixedHeight(MERMAID_PREVIEW_HEIGHT)
            fallback.setStyleSheet(
                "QTextBrowser { background: #0f172a; color: #cbd5e1; border: 1px solid #334155;"
                "border-radius: 10px; padding: 8px; font-family: Consolas; }"
                "QTextBrowser::viewport { background: transparent; border: none; }"
            )
            layout.addWidget(fallback)
            self._preview = fallback
            return

        preview = MermaidCanvasView(self)
        preview.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        preview.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        preview.setMinimumHeight(MERMAID_PREVIEW_HEIGHT)
        preview.setMaximumHeight(MERMAID_PREVIEW_HEIGHT)
        preview.setStyleSheet("background: #0f172a; border: 1px solid #334155; border-radius: 10px;")
        preview.setHtml(
            _build_mermaid_html(self._markup, self._mermaid_script_url, container_height=f"{MERMAID_PREVIEW_HEIGHT}px"),
            QUrl.fromLocalFile(os.path.dirname(self._mermaid_script_path) + os.sep),
        )
        layout.addWidget(preview)
        self._preview = preview

    def set_preview_width(self, width: int):
        target_width = max(240, int(width or 240))
        self.setMinimumWidth(target_width)
        self.setMaximumWidth(target_width)

    def _open_in_browser(self):
        try:
            target_path = _write_standalone_mermaid_html(self._markup, self._mermaid_script_url)
        except Exception as exc:
            QMessageBox.warning(self, "打开失败", f"生成关系图页面失败: {exc}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(target_path))


class LatexMarkdownCard(QWidget):
    def __init__(self, markdown_text: str, parent: QWidget | None = None, link_handler=None, role_key: str = "assistant"):
        super().__init__(parent)
        self._markdown_text = str(markdown_text or "")
        self._katex_asset_urls = _get_local_katex_asset_urls()
        self._katex_dir_path = _get_local_katex_dir_path()
        self.setProperty("chat_latex_card", True)
        self.setProperty("chat_role", role_key or "assistant")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        if not _can_render_latex_markdown():
            fallback = QTextBrowser(self)
            fallback.setReadOnly(True)
            fallback.setFrameShape(QFrame.Shape.NoFrame)
            fallback.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            fallback.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            fallback.setMarkdown(self._markdown_text)
            fallback.setStyleSheet(
                "QTextBrowser { background-color: transparent; color: #e5e7eb; border: none; padding: 0; font-size: 13px; }"
                "QTextBrowser::viewport { background-color: transparent; border: none; }"
            )
            layout.addWidget(fallback)
            self._preview = fallback
            return

        preview = LatexMarkdownView(link_handler=link_handler, parent=self)
        preview.setMinimumHeight(LATEX_PREVIEW_MIN_HEIGHT)
        preview.setMaximumHeight(LATEX_PREVIEW_MIN_HEIGHT)
        preview.loadFinished.connect(lambda _ok: self._queue_height_refresh())
        markdown_html = _render_markdown_html_for_katex(self._markdown_text)
        preview.setHtml(
            _build_katex_markdown_html(markdown_html, self._katex_asset_urls),
            QUrl.fromLocalFile(self._katex_dir_path + os.sep),
        )
        layout.addWidget(preview)
        self._preview = preview

    def set_preview_width(self, width: int):
        target_width = max(140, int(width or 140))
        self.setMinimumWidth(target_width)
        self.setMaximumWidth(target_width)
        preview = getattr(self, "_preview", None)
        if isinstance(preview, QWidget):
            preview.setMinimumWidth(target_width)
            preview.setMaximumWidth(target_width)
        self._queue_height_refresh()

    def _queue_height_refresh(self):
        for delay_ms in LATEX_HEIGHT_REFRESH_RETRY_MS:
            QTimer.singleShot(delay_ms, self._sync_content_height)

    def _sync_content_height(self):
        preview = getattr(self, "_preview", None)
        if QWebEngineView is not None and isinstance(preview, QWebEngineView):
            preview.page().runJavaScript(
                "typeof sliceadMeasureHeight === 'function' ? sliceadMeasureHeight() : "
                "Math.ceil(Math.max(document.body ? document.body.scrollHeight : 0, "
                "document.documentElement ? document.documentElement.scrollHeight : 0, 28));",
                self._apply_measured_height,
            )
            return
        if isinstance(preview, QTextBrowser):
            preview.document().adjustSize()
            self._apply_measured_height(int(preview.document().size().height()) + 6)

    def _apply_measured_height(self, value):
        try:
            target_height = int(float(value or 0)) + 4
        except Exception:
            target_height = LATEX_PREVIEW_MIN_HEIGHT
        target_height = max(LATEX_PREVIEW_MIN_HEIGHT, min(10000, target_height))
        preview = getattr(self, "_preview", None)
        if isinstance(preview, QWidget):
            preview.setMinimumHeight(target_height)
            preview.setMaximumHeight(target_height)
            preview.setFixedHeight(target_height)
        self.setMinimumHeight(target_height)
        self.setMaximumHeight(target_height)
        self.updateGeometry()


_WEBENGINE_POOL_MAX = 4


class WebEnginePool:
    """共享 QWebEngineView 实例池，避免每条消息都创建 Chromium 进程。"""

    def __init__(self, parent: QWidget, max_size: int = _WEBENGINE_POOL_MAX):
        self._parent = parent
        self._max_size = max(1, int(max_size or _WEBENGINE_POOL_MAX))
        self._available: deque[QWebEngineView] = deque()
        self._active: dict[int, QWebEngineView] = {}

    def acquire(self) -> QWebEngineView | None:
        while self._available:
            view = self._available.popleft()
            if _is_qobject_alive(view):
                self._active[id(view)] = view
                return view
        if len(self._active) >= self._max_size:
            return None
        view = QWebEngineView(self._parent)
        if not _is_qobject_alive(view):
            return None
        settings_obj = view.settings()
        if hasattr(settings_obj, "setAttribute"):
            try:
                settings_obj.setAttribute(
                    QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False
                )
            except Exception:
                pass
        view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        view.setStyleSheet("background: transparent; border: none;")
        try:
            view.page().setBackgroundColor(QColor(0, 0, 0, 0))
        except Exception:
            pass
        try:
            view.page().profile().setHttpCacheType(
                QWebEngineProfile.HttpCacheType.MemoryHttpCache
            )
        except Exception:
            pass
        self._active[id(view)] = view
        return view

    def _capture_snapshot(self, view: QWebEngineView) -> QPixmap | None:
        if not _is_qobject_alive(view):
            return None
        try:
            dpr = view.devicePixelRatioF() if hasattr(view, "devicePixelRatioF") else 1.0
            w = max(1, view.width())
            h = max(1, view.height())
            pixmap = QPixmap(int(w * dpr), int(h * dpr))
            pixmap.setDevicePixelRatio(dpr)
            pixmap.fill(Qt.GlobalColor.transparent)
            view.render(pixmap)
            if pixmap.isNull():
                return None
            if pixmap.width() < 4 or pixmap.height() < 4:
                return None
            # 跳过空白快照
            img = pixmap.toImage()
            if img.isNull():
                return None
            sample_points = [(img.width() // 4, img.height() // 4),
                             (img.width() // 2, img.height() // 2),
                             (3 * img.width() // 4, 3 * img.height() // 4)]
            non_white = sum(
                1 for x, y in sample_points
                if 0 <= x < img.width() and 0 <= y < img.height()
                and img.pixelColor(x, y).alpha() > 10
            )
            if non_white < 1:
                return None
            return pixmap
        except Exception:
            return None

    def release(self, view: QWebEngineView) -> QPixmap | None:
        if not _is_qobject_alive(view):
            self._active.pop(id(view), None)
            return None
        snapshot = self._capture_snapshot(view)
        self._active.pop(id(view), None)
        if _is_qobject_alive(view) and view.parent() is self._parent:
            if len(self._available) < self._max_size:
                self._available.append(view)
            else:
                view.deleteLater()
        return snapshot

    def return_all(self) -> None:
        for view in list(self._active.values()):
            if _is_qobject_alive(view):
                self._active.pop(id(view), None)
                if view.parent() is self._parent:
                    if len(self._available) < self._max_size:
                        self._available.append(view)
                    else:
                        view.deleteLater()

    def clear(self) -> None:
        for view in list(self._active.values()):
            if _is_qobject_alive(view):
                view.deleteLater()
        self._active.clear()
        while self._available:
            view = self._available.popleft()
            if _is_qobject_alive(view):
                view.deleteLater()


def _is_qobject_alive(obj: Any) -> bool:
    try:
        if obj is None:
            return False
        if _shiboken_isValid is not None and not _shiboken_isValid(obj):
            return False
        obj.objectName()
        return True
    except RuntimeError:
        return False


class LazyWebView(QWidget):
    """
    轻量占位 → 可见时从池中获取 WebEngine → 滑出视野后降级为静态快照。

    生命周期:
        placeholder (QLabel) → activated (WebEngineView from pool) → snapshot (QLabel)
                                                                 ↕
                                                           pool (reuse)
    """

    def __init__(
        self,
        title: str,
        content_type: str,
        raw_content: str,
        pool: WebEnginePool,
        parent: QWidget | None = None,
        link_handler=None,
    ):
        super().__init__(parent)
        self._title = str(title or "")
        self._content_type = str(content_type or "latex")
        self._raw_content = str(raw_content or "")
        self._pool = pool
        self._link_handler = link_handler
        self._state = "placeholder"
        self._preview: QWebEngineView | None = None
        self._snapshot: QPixmap | None = None
        self._snapshot_label: QLabel | None = None
        self._katex_asset_urls = _get_local_katex_asset_urls()
        self._katex_dir_path = _get_local_katex_dir_path()
        self._mermaid_script_path = _get_local_mermaid_script_path()
        self._mermaid_script_url = _get_local_mermaid_script_url()
        self.setProperty("chat_content", True)
        self.setProperty("chat_role", "assistant")
        self.setProperty("lazy_web_view", True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)

        self._placeholder = QLabel(self)
        self._placeholder.setTextFormat(Qt.TextFormat.RichText)
        self._placeholder.setWordWrap(True)
        self._placeholder.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self._placeholder.setMinimumHeight(48)
        self._placeholder.setStyleSheet(
            "QLabel { background: #1e293b; color: #94a3b8; border: 1px solid #334155;"
            "border-radius: 8px; padding: 10px 12px; font-size: 12px; }"
        )
        self._placeholder.setText(
            f'<div style="color:#60a5fa;font-weight:600;margin-bottom:4px;">📊 {self._title}</div>'
            f'<div style="color:#94a3b8;font-size:11px;">内容加载中…</div>'
        )
        self._layout.addWidget(self._placeholder)

        self._visibility_timer = QTimer(self)
        self._visibility_timer.setSingleShot(True)
        self._visibility_timer.setInterval(120)
        self._visibility_timer.timeout.connect(self._check_visibility_and_activate)

    def activate(self) -> None:
        if self._state != "placeholder":
            return
        if not _can_render_latex_markdown() and self._content_type == "latex":
            self._create_fallback_browser()
            return
        if QWebEngineView is None and self._content_type == "mermaid":
            self._create_fallback_browser()
            return
        self._state = "active"
        view = self._pool.acquire()
        if view is None:
            self._create_fallback_browser()
            return
        self._preview = view
        view.setStyleSheet("background: transparent; border: none;")
        try:
            view.page().setBackgroundColor(QColor(0, 0, 0, 0))
        except Exception:
            pass
        old_parent = view.parent()
        view.setParent(self)
        if old_parent is not self:
            view.hide()
        self._layout.removeWidget(self._placeholder)
        self._placeholder.hide()
        self._layout.addWidget(view)
        view.setMinimumWidth(self.width())
        view.setMaximumWidth(self.width())
        view.show()
        if self._content_type == "mermaid":
            view.setHtml(
                _build_mermaid_html(
                    self._raw_content,
                    self._mermaid_script_url,
                    container_height=f"{MERMAID_PREVIEW_HEIGHT}px",
                ),
                QUrl.fromLocalFile(
                    os.path.dirname(self._mermaid_script_path) + os.sep
                ),
            )
            view.setMinimumHeight(MERMAID_PREVIEW_HEIGHT)
            view.setMaximumHeight(MERMAID_PREVIEW_HEIGHT)
        else:
            markdown_html = _render_markdown_html_for_katex(self._raw_content)
            view.setHtml(
                _build_katex_markdown_html(markdown_html, self._katex_asset_urls),
                QUrl.fromLocalFile(self._katex_dir_path + os.sep),
            )
            view.setMinimumHeight(LATEX_PREVIEW_MIN_HEIGHT)
            view.setMaximumHeight(LATEX_PREVIEW_MIN_HEIGHT)
        view.loadFinished.connect(lambda _ok: self._queue_height_refresh())

    def _create_fallback_browser(self) -> None:
        self._state = "fallback"
        fallback = QTextBrowser(self)
        fallback.setReadOnly(True)
        fallback.setFrameShape(QFrame.Shape.NoFrame)
        fallback.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        fallback.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        if self._content_type == "mermaid":
            fallback.setPlainText(self._raw_content or "关系图为空")
            fallback.setFixedHeight(MERMAID_PREVIEW_HEIGHT)
        else:
            fallback.setMarkdown(self._raw_content)
        self._layout.removeWidget(self._placeholder)
        self._placeholder.hide()
        self._layout.addWidget(fallback)
        fallback.show()

    def apply_snapshot(self, snapshot: QPixmap) -> None:
        if snapshot.isNull() or self._state == "snapshot":
            return
        if self._state == "active" and self._preview is not None:
            self._layout.removeWidget(self._preview)
            self._preview.hide()
            self._preview = None
        self._state = "snapshot"
        self._snapshot = snapshot
        if self._snapshot_label is None:
            self._snapshot_label = QLabel(self)
            self._snapshot_label.setScaledContents(False)
            self._snapshot_label.setAlignment(
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
            )
            self._snapshot_label.setStyleSheet(
                "QLabel { background: transparent; border: none; }"
            )
            self._layout.insertWidget(0, self._snapshot_label)
        dpr = snapshot.devicePixelRatioF() if hasattr(snapshot, "devicePixelRatioF") else 1.0
        target_w = max(100, self.width())
        scaled = snapshot.scaledToWidth(
            target_w, Qt.TransformationMode.SmoothTransformation
        )
        self._snapshot_label.setPixmap(scaled)
        self._snapshot_label.setMinimumHeight(max(48, int(scaled.height() / max(dpr, 1.0))))
        self._snapshot_label.setMaximumHeight(int(scaled.height() / max(dpr, 1.0)) + 2)
        self._snapshot_label.show()
        if self._placeholder.isVisible():
            self._placeholder.hide()
        total_h = int(scaled.height() / max(dpr, 1.0)) + 2
        self.setMinimumHeight(total_h)
        self.setMaximumHeight(total_h)

    def deactivate_to_snapshot(self) -> None:
        if self._state != "active" or self._preview is None:
            return
        view = self._preview
        self._preview = None
        snapshot = self._pool.release(view)
        if snapshot is not None and not snapshot.isNull():
            self.apply_snapshot(snapshot)
        else:
            self._state = "placeholder"
            self._layout.addWidget(self._placeholder)
            self._placeholder.show()

    def set_content_width(self, width: int) -> None:
        target_w = max(100, int(width or 100))
        self.setMinimumWidth(target_w)
        self.setMaximumWidth(target_w)
        if self._preview is not None and _is_qobject_alive(self._preview):
            self._preview.setMinimumWidth(target_w)
            self._preview.setMaximumWidth(target_w)
        if self._snapshot_label is not None:
            self._snapshot_label.setMinimumWidth(target_w)
            self._snapshot_label.setMaximumWidth(target_w)

    def _queue_height_refresh(self) -> None:
        for delay_ms in LATEX_HEIGHT_REFRESH_RETRY_MS:
            QTimer.singleShot(delay_ms, self._sync_content_height)

    def _sync_content_height(self) -> None:
        if self._preview is None or not _is_qobject_alive(self._preview):
            return
        self._preview.page().runJavaScript(
            "typeof sliceadMeasureHeight === 'function' ? sliceadMeasureHeight() : "
            "Math.ceil(Math.max(document.body ? document.body.scrollHeight : 0, "
            "document.documentElement ? document.documentElement.scrollHeight : 0, 28));",
            self._apply_measured_height,
        )

    def _apply_measured_height(self, value: Any) -> None:
        if self._preview is None or not _is_qobject_alive(self._preview):
            return
        try:
            target_height = int(float(value or 0)) + 4
        except Exception:
            target_height = LATEX_PREVIEW_MIN_HEIGHT
        min_h = (
            MERMAID_PREVIEW_HEIGHT
            if self._content_type == "mermaid"
            else LATEX_PREVIEW_MIN_HEIGHT
        )
        target_height = max(min_h, min(10000, target_height))
        self._preview.setMinimumHeight(target_height)
        self._preview.setMaximumHeight(target_height)
        self._preview.setFixedHeight(target_height)
        self.setMinimumHeight(target_height)
        self.setMaximumHeight(target_height)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._state == "placeholder" and not self._visibility_timer.isActive():
            QTimer.singleShot(80, self._check_visibility_and_activate)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._visibility_timer.stop()

    def _is_in_viewport(self) -> bool:
        scroll = self._find_parent_scroll_area()
        if scroll is None:
            return False
        viewport = scroll.viewport()
        if viewport is None:
            return False
        try:
            top_left = self.mapTo(viewport, QPoint(0, 0))
            bottom_right = self.mapTo(
                viewport, QPoint(self.width(), self.height())
            )
        except Exception:
            return False
        vr = viewport.rect()
        return not (
            bottom_right.y() < vr.top() or top_left.y() > vr.bottom()
        )

    def _find_parent_scroll_area(self) -> QAbstractScrollArea | None:
        p = self.parent()
        while p is not None:
            if isinstance(p, QAbstractScrollArea):
                return p
            p = p.parent()
        return None

    def _check_visibility_and_activate(self) -> None:
        if self._state != "placeholder":
            return
        if not self.isVisible():
            return
        if self._is_in_viewport():
            self.activate()


class LlmRequestWorker(QThread):
    resultReady = Signal(bool, str, list, list, str)
    thinkingProgress = Signal(str)
    traceEvent = Signal(dict)
    continuationRequired = Signal(int, str)
    # Phase 3a: 流式输出信号
    streamingToken = Signal(str)       # 每收到一个文本 token 就发射
    streamingDone = Signal(str)        # 流式完成时发射完整文本

    def __init__(
        self,
        service,
        messages,
        filepath=None,
        context_payload: dict | None = None,
        selected_text: str = "",
        pending_user_text: str = "",
    ):
        super().__init__()
        self.service = service
        self.messages = _clone_chat_messages(messages)
        self.filepath = filepath
        self.context_payload = dict(context_payload) if isinstance(context_payload, dict) else {}
        self.selected_text = str(selected_text or "")
        self.pending_user_text = str(pending_user_text or "")
        self._continue_event = threading.Event()
        self._continue_decision = False
        self._stop_requested = threading.Event()

    def request_stop(self):
        self._stop_requested.set()
        self._continue_decision = False
        self._continue_event.set()

    def resolve_continuation(self, should_continue: bool):
        self._continue_decision = bool(should_continue)
        self._continue_event.set()

    def _wait_user_continuation(self, loop_count: int, reason: str = "interval_checkpoint") -> bool:
        try:
            if self._stop_requested.is_set() or self.isInterruptionRequested():
                return False
        except RuntimeError:
            return False
        self._continue_decision = False
        self._continue_event.clear()
        self.continuationRequired.emit(int(loop_count), str(reason or "interval_checkpoint"))
        while not self._continue_event.wait(0.05):
            try:
                if self._stop_requested.is_set() or self.isInterruptionRequested():
                    return False
            except RuntimeError:
                return False
        return bool(self._continue_decision) and (not self._stop_requested.is_set())

    def _emit_progress(self, message: str):
        try:
            if self._stop_requested.is_set() or self.isInterruptionRequested():
                return
            self.thinkingProgress.emit(str(message or ""))  # type: ignore[reportAttributeAccessIssue]
        except RuntimeError:
            pass

    def _emit_trace_event(self, event: dict):
        try:
            if self._stop_requested.is_set() or self.isInterruptionRequested():
                return
            if isinstance(event, dict):
                self.traceEvent.emit(dict(event))
        except RuntimeError:
            pass

    def run(self):
        result_holder: dict[str, Any] = {}
        done_event = threading.Event()

        def _invoke_service_request():
            try:
                self._prepare_request_context_and_system_prompt()

                # Phase 3a: 流式回调 — 每收到 token 就发射信号
                # 注意：子代理可能在与 worker 不同步的生命周期中回调到此闭包，
                # 此时 self（QThread）的 C++ 对象可能已被删除，须捕获 RuntimeError。
                def _on_streaming_token(token: str):
                    try:
                        if self._stop_requested.is_set() or self.isInterruptionRequested():
                            return
                        self.streamingToken.emit(str(token or ""))
                    except RuntimeError:
                        pass

                def _on_streaming_done(full_text: str):
                    try:
                        if self._stop_requested.is_set() or self.isInterruptionRequested():
                            return
                        self.streamingDone.emit(str(full_text or ""))
                    except RuntimeError:
                        pass

                try:
                    result = self.service.request_explanation_with_actions(
                        self.messages,
                        filepath=self.filepath,
                        progress_callback=self._emit_progress,
                        continuation_callback=self._wait_user_continuation,
                        context_payload=self.context_payload,
                        trace_callback=self._emit_trace_event,
                        streaming_callback=_on_streaming_token,
                        streaming_done_callback=_on_streaming_done,
                    )
                except (TypeError, AttributeError):
                    try:
                        result = self.service.request_explanation(
                            self.messages,
                            filepath=self.filepath,
                            progress_callback=self._emit_progress,
                            continuation_callback=self._wait_user_continuation,
                            context_payload=self.context_payload,
                            trace_callback=self._emit_trace_event,
                        )
                    except TypeError:
                        result = self.service.request_explanation(self.messages)
                result_holder["result"] = result
            except Exception as exc:
                result_holder["error"] = exc
            finally:
                done_event.set()

        request_thread = threading.Thread(
            target=_invoke_service_request,
            name="llm-explain-service-request",
            daemon=True,
        )
        request_thread.start()

        while not done_event.wait(0.05):
            if self._stop_requested.is_set() or self.isInterruptionRequested():
                return

        if self._stop_requested.is_set() or self.isInterruptionRequested():
            return

        error = result_holder.get("error")
        if isinstance(error, Exception):
            self.resultReady.emit(False, "", [], [], str(error))
            return

        result = result_holder.get("result")
        explanation = ""
        followups = []
        actions = []
        if isinstance(result, tuple):
            if len(result) >= 1:
                explanation = str(result[0] or "")
            if len(result) >= 2 and isinstance(result[1], list):
                followups = result[1]
            if len(result) >= 3 and isinstance(result[2], list):
                actions = result[2]
        else:
            explanation = str(result or "")

        self.resultReady.emit(True, explanation, followups, actions, "")

    def _prepare_request_context_and_system_prompt(self):
        t0 = time.perf_counter()
        payload = dict(self.context_payload) if isinstance(self.context_payload, dict) else {}
        prepare_context = getattr(self.service, "prepare_conversation_context", None)
        if callable(prepare_context):
            try:
                prepared = prepare_context(
                    self.messages,
                    payload,
                    pending_user_text=self.pending_user_text,
                )
                if isinstance(prepared, dict):
                    payload = prepared
            except Exception:
                pass
        track_event("prep.prepare_context", ms=round((time.perf_counter() - t0) * 1000, 2))
        payload.pop("defer_skill_use_recording", None)
        user_question_recorded = bool(payload.pop("_user_question_recorded", False))
        self.context_payload = payload
        if self.pending_user_text and not user_question_recorded:
            record_fn = getattr(self.service, "record_user_question", None)
            if callable(record_fn):
                try:
                    record_fn(self.pending_user_text)
                except Exception:
                    pass
        if not self.messages:
            return
        first = self.messages[0] if isinstance(self.messages[0], dict) else None
        if not isinstance(first, dict):
            return
        if str(first.get("role", "") or "").strip() != "system":
            return
        t1 = time.perf_counter()
        build_prompt = getattr(self.service, "build_system_prompt", None)
        if not callable(build_prompt):
            return
        try:
            first["content"] = str(build_prompt(self.selected_text, self.context_payload) or "")
        except Exception:
            return
        track_event("prep.build_system_prompt", ms=round((time.perf_counter() - t1) * 1000, 2))
        t2 = time.perf_counter()
        prepare_messages = getattr(self.service, "prepare_request_messages_with_session_memory", None)
        if callable(prepare_messages):
            try:
                # 异步摘要模式：跳过同步 LLM 摘要，使用已有摘要
                if isinstance(self.context_payload, dict):
                    async_payload: dict[str, Any] = self.context_payload.copy()
                else:
                    async_payload: dict[str, Any] = {}
                async_payload["_skip_session_summarize"] = True
                result = prepare_messages(
                    self.messages,
                    async_payload,
                    filepath=self.filepath,
                    pending_user_text=self.pending_user_text,
                )
                if isinstance(result, (list, tuple)) and len(result) >= 2:
                    packed_messages = result[0]
                    packed_payload = result[1]
                else:
                    packed_messages = None
                    packed_payload = None
                if isinstance(packed_messages, list) and packed_messages:
                    self.messages = _clone_chat_messages(packed_messages)
                if isinstance(packed_payload, dict):
                    self.context_payload = dict(packed_payload)
            except Exception:
                pass
        track_event("prep.session_memory", ms=round((time.perf_counter() - t2) * 1000, 2))
        track_event("prep.total", ms=round((time.perf_counter() - t0) * 1000, 2))


class ReviewAnkiSnapshotWorker(QThread):
    resultReady = Signal(bool, str, dict)

    def __init__(self, service, context_payload: dict | None = None, max_items: int = 20):
        super().__init__()
        self.service = service
        self.context_payload = dict(context_payload) if isinstance(context_payload, dict) else {}
        self.max_items = max(1, int(max_items or 20))

    def run(self):
        fetch_fn = getattr(self.service, "fetch_anki_review_snapshot", None)
        if not callable(fetch_fn):
            self.resultReady.emit(
                False,
                "当前服务未提供 Anki 快照能力",
                {"ok": False, "source": "none", "summary": {}, "deck_meta": []},
            )
            return
        try:
            result = fetch_fn(self.context_payload, max_items=self.max_items)
            if isinstance(result, tuple) and len(result) >= 3:
                ok = bool(result[0])
                message = str(result[1] or "")
                payload = result[2] if isinstance(result[2], dict) else {}
            else:
                ok = False
                message = "读取应试快照返回了无效结果"
                payload = {}
        except Exception as exc:
            ok = False
            message = str(exc or "读取应试快照失败")
            payload = {}
        if self.isInterruptionRequested():
            return
        self.resultReady.emit(bool(ok), str(message or ""), dict(payload))


class ExamOverviewWorker(QThread):
    resultReady = Signal(int, str, object, str)

    def __init__(
        self,
        build_overview,
        generation: int,
        book_id: str,
        conversation_id: str,
        filepath: str = "",
    ):
        super().__init__()
        self.build_overview = build_overview
        self.generation = int(generation or 0)
        self.book_id = str(book_id or "")
        self.conversation_id = str(conversation_id or "")
        self.filepath = str(filepath or "")

    def run(self):
        overview: dict[str, Any] = {}
        error = ""
        try:
            if not callable(self.build_overview):
                error = "service has no exam overview builder"
            else:
                result = self.build_overview(self.book_id, conversation_id=self.conversation_id)
                overview = dict(result) if isinstance(result, dict) else {}
        except Exception as exc:
            error = str(exc or "load exam overview failed")
        if self.isInterruptionRequested():
            return
        self.resultReady.emit(self.generation, self.filepath, overview, error)


class ChatSessionLoadWorker(QThread):
    resultReady = Signal(int, str, object, object, str)

    def __init__(self, service, filepath: str, generation: int):
        super().__init__()
        self.service = service
        self.filepath = str(filepath or "")
        self.generation = int(generation or 0)

    def run(self):
        payload: dict[str, Any] = {"messages": [], "display_messages": []}
        history_items: list[dict[str, Any]] = []
        error = ""
        try:
            load_fn = getattr(self.service, "load_book_chat_session", None)
            if callable(load_fn) and self.filepath:
                loaded = load_fn(self.filepath)
                if isinstance(loaded, dict):
                    payload = dict(loaded)
            if self.isInterruptionRequested():
                return
            list_history_fn = getattr(self.service, "list_book_chat_session_history", None)
            if callable(list_history_fn) and self.filepath:
                loaded_items = list_history_fn(self.filepath)
                if isinstance(loaded_items, list):
                    history_items = [dict(item) for item in loaded_items if isinstance(item, dict)]
        except Exception as exc:
            error = str(exc or "load chat session failed")
        if self.isInterruptionRequested():
            return
        self.resultReady.emit(self.generation, self.filepath, payload, history_items, error)


class ChatHistoryRestoreWorker(QThread):
    resultReady = Signal(int, str, str, object, str)

    def __init__(self, service, filepath: str, session_id: str, generation: int):
        super().__init__()
        self.service = service
        self.filepath = str(filepath or "")
        self.session_id = str(session_id or "")
        self.generation = int(generation or 0)

    def run(self):
        restored: dict[str, Any] = {}
        error = ""
        try:
            restore_fn = getattr(self.service, "restore_book_chat_session_from_history", None)
            if callable(restore_fn) and self.filepath and self.session_id:
                loaded = restore_fn(self.filepath, self.session_id)
                if isinstance(loaded, dict):
                    restored = dict(loaded)
        except Exception as exc:
            error = str(exc or "restore chat history failed")
        if self.isInterruptionRequested():
            return
        self.resultReady.emit(self.generation, self.filepath, self.session_id, restored, error)


class ChatHistoryDeleteWorker(QThread):
    resultReady = Signal(int, str, str, bool, str)

    def __init__(self, service, filepath: str, session_id: str, generation: int):
        super().__init__()
        self.service = service
        self.filepath = str(filepath or "")
        self.session_id = str(session_id or "")
        self.generation = int(generation or 0)

    def run(self):
        ok = False
        error = ""
        try:
            delete_fn = getattr(self.service, "delete_book_chat_session_history_item", None)
            if callable(delete_fn) and self.filepath and self.session_id:
                ok = bool(delete_fn(self.filepath, self.session_id))
        except Exception as exc:
            error = str(exc or "delete chat history failed")
        if self.isInterruptionRequested():
            return
        self.resultReady.emit(self.generation, self.filepath, self.session_id, ok, error)


class SystemPromptRefreshWorker(QThread):
    resultReady = Signal(int, str, object, str)

    def __init__(
        self,
        service,
        generation: int,
        selected_text: str,
        messages: list[dict[str, Any]],
        context_payload: dict[str, Any],
        pending_user_text: str = "",
    ):
        super().__init__()
        self.service = service
        self.generation = int(generation or 0)
        self.selected_text = str(selected_text or "")
        self.messages = _clone_chat_messages(messages)
        self.context_payload = dict(context_payload) if isinstance(context_payload, dict) else {}
        self.pending_user_text = str(pending_user_text or "")

    def run(self):
        try:
            payload = dict(self.context_payload)
            prepare_context = getattr(self.service, "prepare_conversation_context", None)
            if callable(prepare_context):
                prepared = prepare_context(
                    self.messages,
                    payload,
                    pending_user_text=self.pending_user_text,
                )
                if isinstance(prepared, dict):
                    payload = prepared
            if self.isInterruptionRequested():
                return
            build_prompt = getattr(self.service, "build_system_prompt", None)
            if not callable(build_prompt):
                self.resultReady.emit(self.generation, "", payload, "service has no build_system_prompt")
                return
            prompt = str(build_prompt(self.selected_text, payload) or "")
            if self.isInterruptionRequested():
                return
            self.resultReady.emit(self.generation, prompt, payload, "")
        except Exception as exc:
            self.resultReady.emit(self.generation, "", {}, str(exc or "refresh system prompt failed"))


class SkillEditDialog(QDialog):
    STATUS_ITEMS = (
        ("启用", "active"),
        ("候选", "candidate"),
        ("已禁用", "disabled"),
    )

    def __init__(self, parent, title: str, kind_labels: dict[str, Any], skill: dict[str, Any] | None = None):
        super().__init__(parent)
        self.kind_labels = dict(kind_labels)
        self.skill = dict(skill) if isinstance(skill, dict) else {}
        self.setWindowTitle(title)
        self.resize(560, 620)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        summary_label = QLabel("核心指令（必填，一句话行为规则）")
        layout.addWidget(summary_label)
        self.summary_edit = QPlainTextEdit(self)
        self.summary_edit.setPlainText(str(self.skill.get("summary", "") or ""))
        self.summary_edit.setPlaceholderText(
            "一句话规则，始终注入系统提示。例如：回答术语时先给简短定义，再给例句。"
        )
        self.summary_edit.setMinimumHeight(80)
        layout.addWidget(self.summary_edit)

        # 09.1: prompt_body — 展开步骤（可选，追加在核心指令之后）
        prompt_body_label = QLabel("展开步骤（可选，追加在核心指令之后）")
        layout.addWidget(prompt_body_label)
        self.prompt_body_edit = QPlainTextEdit(self)
        self.prompt_body_edit.setPlainText(str(self.skill.get("prompt_body", "") or ""))
        self.prompt_body_edit.setPlaceholderText(
            "可选。如果核心指令需要更详细的执行步骤，在此展开。两者是叠加关系：核心指令始终生效，展开步骤在有值时追加注入。"
        )
        self.prompt_body_edit.setMinimumHeight(60)
        layout.addWidget(self.prompt_body_edit)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(8)
        layout.addLayout(meta_row)

        self.kind_combo = QComboBox(self)
        for key, label in self.kind_labels.items():
            self.kind_combo.addItem(label, key)
        kind = str(self.skill.get("kind", "") or "").strip().lower()
        kind_index = self.kind_combo.findData(kind)
        if kind_index >= 0:
            self.kind_combo.setCurrentIndex(kind_index)
        meta_row.addWidget(QLabel("类型"))
        meta_row.addWidget(self.kind_combo, 1)

        self.status_combo = QComboBox(self)
        for label, key in self.STATUS_ITEMS:
            self.status_combo.addItem(label, key)
        status = str(self.skill.get("status", "active") or "active").strip().lower()
        status_index = self.status_combo.findData(status)
        if status_index >= 0:
            self.status_combo.setCurrentIndex(status_index)
        meta_row.addWidget(QLabel("状态"))
        meta_row.addWidget(self.status_combo, 1)

        priority_row = QHBoxLayout()
        priority_row.setSpacing(8)
        layout.addLayout(priority_row)
        self.priority_spin = QSpinBox(self)
        self.priority_spin.setRange(0, 100)
        self.priority_spin.setSingleStep(5)
        self.priority_spin.setValue(int(self.skill.get("priority", 50) or 50))
        self.priority_spin.setToolTip("值越高越优先注入提示词。默认 50。")
        priority_row.addWidget(QLabel("优先级"))
        priority_row.addWidget(self.priority_spin)
        priority_row.addStretch(1)

        # 09.1: when_to_use — 激活条件描述
        when_to_use_label = QLabel("激活条件（可选，供 LLM 判断何时使用此技能）")
        layout.addWidget(when_to_use_label)
        self.when_to_use_edit = QLineEdit(self)
        self.when_to_use_edit.setText(str(self.skill.get("when_to_use", "") or ""))
        self.when_to_use_edit.setPlaceholderText("例如：用户询问术语定义时")
        layout.addWidget(self.when_to_use_edit)

        # 09.1: allowed_tools — 工具白名单
        allowed_tools_label = QLabel("允许的工具（可选，逗号分隔；留空表示不限制）")
        layout.addWidget(allowed_tools_label)
        self.allowed_tools_edit = QLineEdit(self)
        raw_tools = self.skill.get("allowed_tools", [])
        if isinstance(raw_tools, list):
            self.allowed_tools_edit.setText(", ".join(str(t) for t in raw_tools if str(t).strip()))
        self.allowed_tools_edit.setPlaceholderText("例如：search_book_text, vector_search, read_page_text")
        layout.addWidget(self.allowed_tools_edit)

        evidence_label = QLabel("备注 / 证据")
        layout.addWidget(evidence_label)
        self.evidence_edit = QPlainTextEdit(self)
        self.evidence_edit.setPlainText(str(self.skill.get("evidence", "") or "手动写入"))
        self.evidence_edit.setPlaceholderText("可选，用来记录为什么写入这条 skill。")
        self.evidence_edit.setMinimumHeight(60)
        layout.addWidget(self.evidence_edit)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def payload(self) -> dict[str, Any]:
        payload = dict(self.skill)
        # 09.1: 解析 allowed_tools（逗号分隔 → 列表）
        raw_tools_text = self.allowed_tools_edit.text().strip()
        allowed_tools = [t.strip() for t in raw_tools_text.split(",") if t.strip()] if raw_tools_text else []

        payload.update(
            {
                "summary": self.summary_edit.toPlainText().strip(),
                "kind": str(self.kind_combo.currentData() or "").strip(),
                "status": str(self.status_combo.currentData() or "active").strip(),
                "evidence": self.evidence_edit.toPlainText().strip() or "手动写入",
                "priority": int(self.priority_spin.value()),
                "prompt_body": self.prompt_body_edit.toPlainText().strip(),
                "when_to_use": self.when_to_use_edit.text().strip(),
                "allowed_tools": allowed_tools,
                "execution_mode": "inline",  # fork 仅通过 skill.json 高级配置
            }
        )
        payload["tags"] = payload.get("tags", []) if isinstance(payload.get("tags", []), list) else []
        payload["applies_to"] = payload.get("applies_to", {}) if isinstance(payload.get("applies_to", {}), dict) else {}
        return payload

    def _on_accept(self):
        if not self.summary_edit.toPlainText().strip():
            QMessageBox.information(self, "保存 skill", "核心指令不能为空。")
            return
        self.accept()


class SkillManagerDialog(QDialog):
    STATUS_LABELS = {
        "active": "启用",
        "candidate": "候选",
        "disabled": "已禁用",
    }
    BOOK_KIND_LABELS = {
        "term": "术语",
        "convention": "本书约定",
        "structure": "结构规律",
        "workflow": "阅读策略",
        "constraint": "限制",
    }
    GLOBAL_KIND_LABELS = {
        "preference": "偏好",
        "style": "表达风格",
        "workflow": "工作方式",
        "constraint": "限制",
    }

    def __init__(self, parent, service, scope: str, filepath: str = ""):
        super().__init__(parent)
        self.service = service
        self.scope = "global" if str(scope or "").strip().lower() == "global" else "book"
        self.filepath = str(filepath or "").strip()
        self.changed = False

        title = "全局 skill 管理" if self.scope == "global" else f"单书 skill 管理 - {os.path.basename(self.filepath) or '当前书籍'}"
        self.setWindowTitle(title)
        self.resize(820, 520)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        self.summary_label = QLabel("")
        self.summary_label.setStyleSheet("color: #e5e7eb; font-weight: 600;")
        layout.addWidget(self.summary_label)

        self.feedback_label = QLabel("")
        self.feedback_label.setStyleSheet("color: #9ca3af; font-size: 9pt;")
        self.feedback_label.setWordWrap(True)
        layout.addWidget(self.feedback_label)

        body = QHBoxLayout()
        body.setSpacing(8)
        layout.addLayout(body, 1)

        self.tree_widget = QTreeWidget(self)
        self.tree_widget.setHeaderHidden(True)
        self.tree_widget.setAnimated(True)
        self.tree_widget.currentItemChanged.connect(self._on_current_item_changed)
        body.addWidget(self.tree_widget, 5)

        self.detail_view = QTextBrowser(self)
        self.detail_view.setReadOnly(True)
        self.detail_view.setOpenExternalLinks(False)
        self.detail_view.setStyleSheet(
            "QTextBrowser { background: #11151b; color: #e5e7eb; border: 1px solid #2b3240; border-radius: 8px; padding: 8px; }"
        )
        body.addWidget(self.detail_view, 4)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        layout.addLayout(actions)

        self.btn_new = QPushButton("新建")
        self.btn_new.clicked.connect(self._on_new_clicked)
        self.btn_edit = QPushButton("编辑选中")
        self.btn_edit.clicked.connect(self._on_edit_clicked)
        self.btn_toggle = QPushButton("禁用选中")
        self.btn_toggle.clicked.connect(self._on_toggle_status_clicked)
        self.btn_delete = QPushButton("删除选中")
        self.btn_delete.clicked.connect(self._on_delete_clicked)
        self.btn_import_local_package = QPushButton("导入本地 skill 包")
        self.btn_import_local_package.clicked.connect(self._on_import_local_package_clicked)
        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.clicked.connect(self.reload_skills)
        self.btn_close = QPushButton("关闭")
        self.btn_close.clicked.connect(self.accept)

        actions.addWidget(self.btn_new)
        actions.addWidget(self.btn_edit)
        actions.addWidget(self.btn_toggle)
        actions.addWidget(self.btn_delete)
        actions.addWidget(self.btn_import_local_package)
        actions.addWidget(self.btn_refresh)
        actions.addStretch(1)
        actions.addWidget(self.btn_close)

        self.reload_skills()

    def _kind_labels(self) -> dict[str, str]:
        return self.GLOBAL_KIND_LABELS if self.scope == "global" else self.BOOK_KIND_LABELS

    def _scope_label(self) -> str:
        return "全局 skill" if self.scope == "global" else "单书 skill"

    def _get_memory_payload(self) -> dict[str, Any]:
        if self.scope == "global":
            get_memory_fn = getattr(self.service, "get_global_skill_memory", None)
            if not callable(get_memory_fn):
                return {"skills": []}
            payload = get_memory_fn()
            return payload if isinstance(payload, dict) else {"skills": []}

        get_memory_fn = getattr(self.service, "get_book_skill_memory", None)
        if not callable(get_memory_fn):
            return {"skills": []}
        payload = get_memory_fn(self.filepath)
        return payload if isinstance(payload, dict) else {"skills": []}

    def _get_local_package_payload(self) -> dict[str, Any]:
        get_rules_fn = getattr(self.service, "get_local_skill_package_rules", None)
        if not callable(get_rules_fn):
            return {"skills": [], "diagnostics": []}
        payload = get_rules_fn()
        return payload if isinstance(payload, dict) else {"skills": [], "diagnostics": []}

    def _save_skill(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.scope == "global":
            save_fn = getattr(self.service, "save_global_skill", None)
            if not callable(save_fn):
                return {}
            result = save_fn(payload)
            return result if isinstance(result, dict) else {}

        save_fn = getattr(self.service, "save_book_skill", None)
        if not callable(save_fn):
            return {}
        result = save_fn(self.filepath, payload)
        return result if isinstance(result, dict) else {}

    def _set_skill_status(self, skill_id: str, status: str) -> bool:
        if self.scope == "global":
            set_fn = getattr(self.service, "set_global_skill_status", None)
            return bool(callable(set_fn) and set_fn(skill_id, status))
        set_fn = getattr(self.service, "set_book_skill_status", None)
        return bool(callable(set_fn) and set_fn(self.filepath, skill_id, status))

    def _delete_skill(self, skill_id: str) -> bool:
        if self.scope == "global":
            delete_fn = getattr(self.service, "delete_global_skill", None)
            return bool(callable(delete_fn) and delete_fn(skill_id))
        delete_fn = getattr(self.service, "delete_book_skill", None)
        return bool(callable(delete_fn) and delete_fn(self.filepath, skill_id))

    def _update_local_skill(self, rule_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        update_fn = getattr(self.service, "update_local_skill_rule", None)
        if not callable(update_fn):
            return {}
        # 只传允许更新的字段，保留 id/source 等不变
        updates = {k: v for k, v in payload.items() if k in {
            "summary", "kind", "priority", "status", "tags", "applies_to",
            "evidence", "prompt_body", "when_to_use", "allowed_tools", "execution_mode",
        }}
        result = update_fn(rule_id, updates)
        return result if isinstance(result, dict) and result.get("ok") else {}

    def _set_local_skill_status(self, rule_id: str, status: str) -> bool:
        set_fn = getattr(self.service, "set_local_skill_rule_status", None)
        if not callable(set_fn):
            return False
        result = set_fn(rule_id, status)
        return isinstance(result, dict) and bool(result.get("ok"))

    def _delete_local_skill(self, rule_id: str) -> dict[str, Any]:
        delete_fn = getattr(self.service, "delete_local_skill_rule", None)
        if not callable(delete_fn):
            return {"ok": False}
        result = delete_fn(rule_id)
        return result if isinstance(result, dict) else {"ok": False}

    def _make_rule_item(self, item: dict[str, Any], kind_labels: dict[str, str]) -> QTreeWidgetItem:
        """创建一条规则的树节点。"""
        status = str(item.get("status", "candidate") or "candidate")
        summary = str(item.get("summary", "") or "").strip()
        call_count = int(item.get("call_count", 0) or 0)
        priority = int(item.get("priority", 50) or 50)
        kind_key = str(item.get("kind", "convention") or "convention")
        status_label = self.STATUS_LABELS.get(status, "候选")
        kind_label = kind_labels.get(kind_key, "规则")
        node = QTreeWidgetItem()
        node.setText(0, f"[{status_label}] {summary}")
        node.setToolTip(0, f"{kind_label} / 调用 {call_count} / priority {priority}")
        node.setData(0, Qt.ItemDataRole.UserRole, dict(item))
        # 禁用状态灰显
        if status == "disabled":
            node.setForeground(0, node.foreground(0).color().darker(160))
        return node

    def reload_skills(self, preferred_skill_id: str = ""):
        # ── 收集手动 & 自动生成的 skill ──
        payload = self._get_memory_payload()
        raw_skills = payload.get("skills", []) if isinstance(payload, dict) else []
        memory_skills: list[dict[str, Any]] = []
        if isinstance(raw_skills, list):
            for item in raw_skills:
                if isinstance(item, dict):
                    memory_skills.append(dict(cast(dict[str, Any], item)))

        # ── 收集本地 skill 包的规则 ──
        local_payload = self._get_local_package_payload()
        local_raw_skills = local_payload.get("skills", []) if isinstance(local_payload, dict) else []
        local_skills: list[dict[str, Any]] = []
        if isinstance(local_raw_skills, list):
            for item in local_raw_skills:
                if not isinstance(item, dict):
                    continue
                local_item = dict(cast(dict[str, Any], item))
                local_scope = str(local_item.get("scope", "local") or "local").strip().lower()
                if self.scope == "book" and local_scope == "global":
                    continue
                if self.scope == "global" and local_scope == "book":
                    continue
                local_skills.append(local_item)

        all_skills = memory_skills + local_skills
        counts = {"active": 0, "candidate": 0, "disabled": 0}
        for item in all_skills:
            status = str(item.get("status", "candidate") or "candidate")
            counts[status] = counts.get(status, 0) + 1
        self.summary_label.setText(
            f"共 {len(all_skills)} 条，启用 {counts.get('active', 0)} 条，候选 {counts.get('candidate', 0)} 条，已禁用 {counts.get('disabled', 0)} 条"
        )
        self.feedback_label.setText(
            f"{self._scope_label()} 仅手动维护；新建或编辑后会影响后续提示词。"
        )

        self.tree_widget.clear()
        selected_item = None
        kind_labels = self._kind_labels()

        # ── 分组 1: 手动 & 自动生成 ──
        if memory_skills:
            mem_group = QTreeWidgetItem(self.tree_widget)
            mem_group.setText(0, f"📝 手动 & 自动生成（{len(memory_skills)}）")
            mem_group.setFlags(mem_group.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            for item in memory_skills:
                node = self._make_rule_item(item, kind_labels)
                mem_group.addChild(node)
                if preferred_skill_id and str(item.get("id", "") or "").strip() == preferred_skill_id:
                    selected_item = node
            mem_group.setExpanded(True)

        # ── 分组 2: 按包名分组本地 skill 包 ──
        packages: dict[str, list[dict[str, Any]]] = {}
        for item in local_skills:
            rule_id = str(item.get("id", "") or "")
            pkg_name = rule_id.split(":", 1)[0] if ":" in rule_id else "unknown"
            packages.setdefault(pkg_name, []).append(item)

        for pkg_name, pkg_rules in sorted(packages.items()):
            active_count = sum(1 for r in pkg_rules if str(r.get("status", "") or "") == "active")
            pkg_group = QTreeWidgetItem(self.tree_widget)
            pkg_group.setText(0, f"📦 {pkg_name}（{len(pkg_rules)} 条，{active_count} 启用）")
            pkg_group.setFlags(pkg_group.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            for item in pkg_rules:
                node = self._make_rule_item(item, kind_labels)
                pkg_group.addChild(node)
                if preferred_skill_id and str(item.get("id", "") or "").strip() == preferred_skill_id:
                    selected_item = node
            pkg_group.setExpanded(True)

        if selected_item is not None:
            self.tree_widget.setCurrentItem(selected_item)
        elif self.tree_widget.topLevelItemCount() > 0:
            # 选中第一个可选的子节点
            first_group = self.tree_widget.topLevelItem(0)
            if first_group and first_group.childCount() > 0:
                self.tree_widget.setCurrentItem(first_group.child(0))
        else:
            self.detail_view.setMarkdown(f'当前还没有可管理的{self._scope_label()}。\n\n点击"新建"手动写入第一条规则。')
            self._update_action_buttons(None)

    def _format_timestamp(self, value: float) -> str:
        ts = float(value or 0.0)
        if ts <= 0.0:
            return "未记录"
        try:
            return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
        except Exception:
            return "未记录"

    def _format_applies_to(self, value: Any) -> str:
        if not isinstance(value, dict) or not value:
            return "all"
        parts: list[str] = []
        for key in ("modes", "book_ids", "filepaths"):
            items = [str(item).strip() for item in value.get(key, []) if str(item).strip()] if isinstance(value.get(key, []), list) else []
            if items:
                parts.append(f"{key}={', '.join(items)}")
        return "; ".join(parts) if parts else "all"

    def _update_action_buttons(self, skill: dict | None):
        if not isinstance(skill, dict):
            self.btn_edit.setEnabled(False)
            self.btn_toggle.setEnabled(False)
            self.btn_delete.setEnabled(False)
            return
        self.btn_edit.setEnabled(True)
        status = str(skill.get("status", "candidate") or "candidate")
        self.btn_toggle.setEnabled(True)
        self.btn_toggle.setText("禁用选中" if status == "active" else "启用选中")
        self.btn_delete.setEnabled(True)

    def _on_current_item_changed(self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None = None):
        skill = current.data(0, Qt.ItemDataRole.UserRole) if isinstance(current, QTreeWidgetItem) else None
        if not isinstance(skill, dict):
            self.detail_view.clear()
            self._update_action_buttons(None)
            return

        summary = str(skill.get("summary", "") or "").strip()
        status = self.STATUS_LABELS.get(str(skill.get("status", "candidate") or "candidate"), "候选")
        kind = self._kind_labels().get(str(skill.get("kind", "convention") or "convention"), "规则")
        confidence = float(skill.get("confidence", 0.0) or 0.0)
        call_count = int(skill.get("call_count", 0) or 0)
        evidence = str(skill.get("evidence", "") or "").strip() or "无"
        source = str(skill.get("source", "auto") or "auto").strip() or "auto"
        source_ref = str(skill.get("source_ref", "") or "").strip()
        priority = int(skill.get("priority", 50) or 50)
        tags = [str(tag).strip() for tag in skill.get("tags", []) if str(tag).strip()] if isinstance(skill.get("tags", []), list) else []
        applies_to = self._format_applies_to(skill.get("applies_to", {}))
        detail_lines = [
            f"## {summary}",
            f"- 状态：{status}",
            f"- 类型：{kind}",
            f"- 来源：{'手动写入' if source == 'manual' else source}",
        ]
        if source == "local_package":
            rule_id_raw = str(skill.get("id", "") or "")
            pkg_name = rule_id_raw.split(":", 1)[0] if ":" in rule_id_raw else ""
            if pkg_name:
                detail_lines.append(f"- 所属 skill 包：{pkg_name}")
        detail_lines.extend([
            f"- 置信度：{confidence:.0%}",
            f"- 调用次数：{call_count}",
            f"- 最近出现：{self._format_timestamp(skill.get('last_seen_at', 0.0))}",
            f"- 最近使用：{self._format_timestamp(skill.get('last_used_at', 0.0))}",
            f"- 证据：{evidence}",
        ])
        detail_markdown = "\n".join(detail_lines)
        # 09.1/09.2: 显示新字段
        prompt_body = str(skill.get("prompt_body", "") or "").strip()
        when_to_use = str(skill.get("when_to_use", "") or "").strip()
        allowed_tools_raw = skill.get("allowed_tools", [])
        allowed_tools = [str(t).strip() for t in allowed_tools_raw if str(t).strip()] if isinstance(allowed_tools_raw, list) else []
        execution_mode = str(skill.get("execution_mode", "inline") or "inline").strip()
        exec_mode_label = "隔离子代理（fork）" if execution_mode == "fork" else "内联"

        detail_markdown = "\n".join(
            [
                detail_markdown,
                f"- source_ref: {source_ref or 'none'}",
                f"- priority: {priority}",
                f"- 执行模式：{exec_mode_label}",
                f"- tags: {', '.join(tags) if tags else 'none'}",
                f"- applies_to: {applies_to}",
                f"- 激活条件：{when_to_use or '无'}",
                f"- 允许工具：{', '.join(allowed_tools) if allowed_tools else '不限'}",
            ]
        )
        if prompt_body:
            detail_markdown += f"\n\n### 展开步骤\n```\n{prompt_body}\n```"
        self.detail_view.setMarkdown(detail_markdown)
        self._update_action_buttons(skill)

    def _current_skill(self) -> dict | None:
        item = self.tree_widget.currentItem()
        if not isinstance(item, QTreeWidgetItem):
            return None
        payload = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(payload, dict):
            return None
        return dict(payload)

    def _open_edit_dialog(self, skill: dict[str, Any] | None = None) -> dict[str, Any]:
        title = "编辑 skill" if isinstance(skill, dict) else "新建 skill"
        dlg = SkillEditDialog(self, title, self._kind_labels(), skill)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return {}
        payload = dlg.payload()
        is_local: bool = False
        if isinstance(skill, dict):
            is_local = str(skill.get("source", "") or "") == "local_package"
        if is_local:
            assert isinstance(skill, dict)
            rule_id = str(skill.get("id", "") or "").strip()
            result = self._update_local_skill(rule_id, payload)
            if not result:
                self.feedback_label.setText("本地 skill 包更新失败。")
                return {}
            self.changed = True
            self.feedback_label.setText("本地 skill 已更新。")
            self.reload_skills(preferred_skill_id=rule_id)
            return result
        saved = self._save_skill(payload)
        if not saved:
            self.feedback_label.setText("保存失败，请确认内容不为空且服务接口可用。")
            return {}
        self.changed = True
        self.feedback_label.setText("skill 已保存。")
        self.reload_skills(preferred_skill_id=str(saved.get("id", "") or ""))
        return saved

    def _on_new_clicked(self):
        self._open_edit_dialog(None)

    def _on_edit_clicked(self):
        skill = self._current_skill()
        if not isinstance(skill, dict):
            return
        self._open_edit_dialog(skill)

    def _on_toggle_status_clicked(self):
        skill = self._current_skill()
        if not isinstance(skill, dict):
            return
        skill_id = str(skill.get("id", "") or "").strip()
        if not skill_id:
            return
        current_status = str(skill.get("status", "candidate") or "candidate")
        next_status = "disabled" if current_status == "active" else "active"
        is_local = str(skill.get("source", "") or "") == "local_package"
        if is_local:
            result = self._set_local_skill_status(skill_id, next_status)
        else:
            result = self._set_skill_status(skill_id, next_status)
        if not result:
            self.feedback_label.setText("状态更新失败，可能该条目已不存在。")
            return
        self.changed = True
        self.feedback_label.setText("skill 状态已更新。")
        self.reload_skills(preferred_skill_id=skill_id)

    def _on_delete_clicked(self):
        skill = self._current_skill()
        if not isinstance(skill, dict):
            return
        summary = str(skill.get("summary", "") or "").strip() or "该条 skill"
        reply = QMessageBox.question(
            self,
            f"删除{self._scope_label()}",
            f"确定要删除这条{self._scope_label()}吗？\n\n{summary}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        skill_id = str(skill.get("id", "") or "").strip()
        is_local = str(skill.get("source", "") or "") == "local_package"
        if is_local:
            result = self._delete_local_skill(skill_id)
            if not result.get("ok"):
                self.feedback_label.setText("删除失败，可能该条目已不存在。")
                return
            self.changed = True
            if result.get("package_deleted"):
                self.feedback_label.setText("已删除最后一条规则，整个 skill 包目录已清理。")
            else:
                self.feedback_label.setText("已从本地 skill 包中删除该规则。")
        else:
            if not self._delete_skill(skill_id):
                self.feedback_label.setText("删除失败，可能该条目已不存在。")
                return
            self.changed = True
            self.feedback_label.setText(f"已删除选中的{self._scope_label()}。")
        self.reload_skills()

    def _import_local_package(self, source_dir: str, *, overwrite: bool = False) -> dict[str, Any]:
        import_fn = getattr(self.service, "import_local_skill_package", None)
        if not callable(import_fn):
            return {"ok": False, "error": "local skill package import is unavailable"}
        result = import_fn(source_dir, overwrite=overwrite)
        return result if isinstance(result, dict) else {"ok": False, "error": "invalid import result"}

    def _import_visibility_note(self, result: dict[str, Any]) -> str:
        raw_scopes = result.get("scopes", [])
        if not isinstance(raw_scopes, list):
            return ""
        scopes = {str(item or "").strip().lower() for item in raw_scopes if str(item or "").strip()}
        if not scopes:
            return ""
        visible_scopes = scopes - ({"global"} if self.scope == "book" else {"book"})
        if visible_scopes:
            return ""
        if self.scope == "book":
            return "；导入成功，但这些规则属于全局 skill，请在全局 skill 管理窗口查看。"
        return "；导入成功，但这些规则属于单书 skill，请在单书 skill 管理窗口查看。"

    def _on_import_local_package_clicked(self):
        selected_dir = QFileDialog.getExistingDirectory(
            self,
            "选择本地 skill 包文件夹",
            "",
        )
        if not selected_dir:
            return

        result = self._import_local_package(selected_dir, overwrite=False)
        if bool(result.get("exists", False)):
            package_id = str(result.get("package_id", "") or os.path.basename(selected_dir) or "skill package")
            reply = QMessageBox.question(
                self,
                "覆盖本地 skill 包",
                f'本地 skill 包"{package_id}"已存在，是否覆盖它的 skill.json？',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self.feedback_label.setText("已取消导入本地 skill 包。")
                return
            result = self._import_local_package(selected_dir, overwrite=True)

        if not bool(result.get("ok", False)):
            message = str(result.get("error", "") or "导入本地 skill 包失败。")
            self.feedback_label.setText(message)
            QMessageBox.warning(self, "导入本地 skill 包", message)
            return

        self.changed = True
        self.reload_skills()
        package_id = str(result.get("package_id", "") or os.path.basename(selected_dir) or "skill package")
        rule_count = int(result.get("rule_count", 0) or 0)
        diagnostics = result.get("diagnostics", [])
        diagnostic_count = len(diagnostics) if isinstance(diagnostics, list) else 0
        message = f'已导入本地 skill 包"{package_id}"，有效规则 {rule_count} 条'
        if diagnostic_count:
            message = f"{message}，另有 {diagnostic_count} 条诊断信息"
        message = f"{message}{self._import_visibility_note(result)}"
        self.feedback_label.setText(message)


class BookSkillManagerDialog(SkillManagerDialog):
    def __init__(self, parent, service, filepath: str):
        super().__init__(parent, service, "book", filepath=filepath)


class GlobalSkillManagerDialog(SkillManagerDialog):
    def __init__(self, parent, service):
        super().__init__(parent, service, "global")


class KnowledgeBaseEditDialog(QDialog):
    """新建 / 编辑知识库：名称 + 书籍选择。"""

    def __init__(self, parent, repository, kb: dict | None = None):
        super().__init__(parent)
        self.repository = repository
        self.kb = dict(kb) if isinstance(kb, dict) else {}
        self._selected_book_ids: set[str] = set(self.kb.get("book_ids", []))

        is_edit = bool(self.kb.get("id"))
        self.setWindowTitle("编辑知识库" if is_edit else "新建知识库")
        self.resize(700, 480)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_row.addWidget(QLabel("知识库名称"))
        self.name_edit = QLineEdit(self)
        self.name_edit.setText(str(self.kb.get("name", "") or ""))
        self.name_edit.setPlaceholderText("输入知识库名称")
        name_row.addWidget(self.name_edit, 1)
        layout.addLayout(name_row)

        layout.addWidget(QLabel("选择纳入知识库的书籍"))

        books_map = self.repository.get_books_map() if hasattr(self.repository, "get_books_map") else {}
        self._books_map = dict(books_map)

        row = QHBoxLayout()
        row.setSpacing(10)
        layout.addLayout(row, 1)

        selected_wrap = QWidget(self)
        sel_layout = QVBoxLayout(selected_wrap)
        sel_layout.setContentsMargins(0, 0, 0, 0)
        sel_layout.setSpacing(6)
        sel_layout.addWidget(QLabel("已选书籍"))
        self.selected_list = QListWidget(self)
        sel_layout.addWidget(self.selected_list, 1)
        self.btn_remove = QPushButton("移除选中")
        self.btn_remove.clicked.connect(self._remove_selected)
        sel_layout.addWidget(self.btn_remove)
        row.addWidget(selected_wrap, 1)

        candidate_wrap = QWidget(self)
        cand_layout = QVBoxLayout(candidate_wrap)
        cand_layout.setContentsMargins(0, 0, 0, 0)
        cand_layout.setSpacing(6)
        cand_layout.addWidget(QLabel("候选书籍"))
        self.search_edit = QLineEdit(self)
        self.search_edit.setPlaceholderText("搜索书名或文件名")
        self.search_edit.textChanged.connect(self._refresh_candidates)
        cand_layout.addWidget(self.search_edit)
        self.candidate_list = QListWidget(self)
        cand_layout.addWidget(self.candidate_list, 1)
        self.btn_add = QPushButton("添加选中")
        self.btn_add.clicked.connect(self._add_selected)
        cand_layout.addWidget(self.btn_add)
        row.addWidget(candidate_wrap, 1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._refresh_selected_list()
        self._refresh_candidates()

    def _display_title(self, filepath: str, book) -> str:
        custom_title = str(getattr(book, "custom_title", "") or "").strip() if book else ""
        if custom_title:
            return custom_title
        return os.path.basename(filepath) if filepath else "未命名书籍"

    def _refresh_selected_list(self):
        self.selected_list.clear()
        id_to_info: dict[str, tuple[str, object]] = {}
        for fp, book in self._books_map.items():
            bid = str(getattr(book, "book_id", "") or "").strip()
            if bid:
                id_to_info[bid] = (fp, book)
        for bid in sorted(self._selected_book_ids):
            fp, book = id_to_info.get(bid, ("", None))
            item = QListWidgetItem(self._display_title(fp, book))
            item.setData(Qt.ItemDataRole.UserRole, bid)
            self.selected_list.addItem(item)
        self.btn_remove.setEnabled(self.selected_list.count() > 0)

    def _refresh_candidates(self):
        self.candidate_list.clear()
        search = self.search_edit.text().strip().lower()
        items = []
        for fp, book in self._books_map.items():
            bid = str(getattr(book, "book_id", "") or "").strip()
            if not bid or bid in self._selected_book_ids:
                continue
            title = self._display_title(fp, book)
            if search and search not in f"{title} {fp}".lower():
                continue
            items.append((bid, title))
        for bid, title in sorted(items, key=lambda x: x[1].lower()):
            item = QListWidgetItem(title)
            item.setData(Qt.ItemDataRole.UserRole, bid)
            self.candidate_list.addItem(item)
        self.btn_add.setEnabled(self.candidate_list.count() > 0)

    def _add_selected(self):
        item = self.candidate_list.currentItem()
        if not isinstance(item, QListWidgetItem):
            return
        bid = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
        if bid:
            self._selected_book_ids.add(bid)
            self._refresh_selected_list()
            self._refresh_candidates()

    def _remove_selected(self):
        item = self.selected_list.currentItem()
        if not isinstance(item, QListWidgetItem):
            return
        bid = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
        if bid:
            self._selected_book_ids.discard(bid)
            self._refresh_selected_list()
            self._refresh_candidates()

    def _on_accept(self):
        if not self.name_edit.text().strip():
            QMessageBox.warning(self, "保存知识库", "知识库名称不能为空。")
            return
        self.accept()

    def result_name(self) -> str:
        return self.name_edit.text().strip()

    def result_book_ids(self) -> list[str]:
        return list(self._selected_book_ids)


class KnowledgeBaseManagerDialog(QDialog):
    """知识库管理：新建 / 编辑 / 删除知识库。"""

    def __init__(self, parent, service):
        super().__init__(parent)
        self.service = service
        self.changed = False
        self._mcp_copy_timer: QTimer | None = None

        self.setWindowTitle("知识库管理")
        self.resize(880, 640)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        self.summary_label = QLabel("")
        self.summary_label.setStyleSheet("color: #e5e7eb; font-weight: 600;")
        layout.addWidget(self.summary_label)

        self.feedback_label = QLabel("")
        self.feedback_label.setStyleSheet("color: #9ca3af; font-size: 9pt;")
        self.feedback_label.setWordWrap(True)
        layout.addWidget(self.feedback_label)

        body = QHBoxLayout()
        body.setSpacing(8)
        layout.addLayout(body, 1)

        self.list_widget = QListWidget(self)
        self.list_widget.currentItemChanged.connect(self._on_current_item_changed)
        body.addWidget(self.list_widget, 5)

        # ── 右侧面板：详情 + MCP 外部链接 ──
        right_panel = QVBoxLayout()
        right_panel.setSpacing(8)

        self.detail_view = QTextBrowser(self)
        self.detail_view.setReadOnly(True)
        self.detail_view.setOpenExternalLinks(False)
        self.detail_view.setStyleSheet(
            "QTextBrowser { background: #11151b; color: #e5e7eb; border: 1px solid #2b3240; border-radius: 8px; padding: 8px; }"
        )
        right_panel.addWidget(self.detail_view, 3)

        self._build_mcp_section(right_panel)

        body.addLayout(right_panel, 5)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        layout.addLayout(actions)

        self.btn_new = QPushButton("新建")
        self.btn_new.clicked.connect(self._on_new_clicked)
        self.btn_edit = QPushButton("编辑选中")
        self.btn_edit.clicked.connect(self._on_edit_clicked)
        self.btn_delete = QPushButton("删除选中")
        self.btn_delete.clicked.connect(self._on_delete_clicked)
        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.clicked.connect(self.reload_knowledge_bases)
        self.btn_close = QPushButton("关闭")
        self.btn_close.clicked.connect(self.accept)

        actions.addWidget(self.btn_new)
        actions.addWidget(self.btn_edit)
        actions.addWidget(self.btn_delete)
        actions.addWidget(self.btn_refresh)
        actions.addStretch(1)
        actions.addWidget(self.btn_close)

        self.reload_knowledge_bases()

    # ──────────────────────────────────────────────────────────────────
    # MCP 外部链接
    # ──────────────────────────────────────────────────────────────────

    def _build_mcp_section(self, parent_layout: QVBoxLayout) -> None:
        """构建 MCP JSON 配置展示区（含一键复制按钮）。"""
        group = QGroupBox("🔗 MCP 外部链接")
        group.setStyleSheet(
            "QGroupBox {"
            "  color: #e5e7eb; font-weight: 600;"
            "  border: 1px solid #2b3240; border-radius: 8px;"
            "  margin-top: 4px; padding-top: 18px;"
            "}"
            "QGroupBox::title {"
            "  subcontrol-origin: margin;"
            "  left: 12px;"
            "  padding: 0 4px;"
            "}"
        )

        vbox = QVBoxLayout(group)
        vbox.setContentsMargins(10, 14, 10, 10)
        vbox.setSpacing(8)

        desc = QLabel(
            "将下方 JSON 添加到 Claude Code（<code>.mcp.json</code>）或 "
            "Claude Desktop（<code>claude_desktop_config.json</code>）的 "
            "<code>mcpServers</code> 中，即可让外部 LLM 直接检索 Slicead 知识库。"
        )
        desc.setWordWrap(True)
        desc.setStyleSheet("color: #9ca3af; font-size: 9pt; font-weight: normal;")
        vbox.addWidget(desc)

        self.mcp_config_text = QTextEdit(self)
        self.mcp_config_text.setReadOnly(True)
        self.mcp_config_text.setStyleSheet(
            "QTextEdit {"
            "  background: #0a0d12; color: #e5e7eb;"
            "  border: 1px solid #374151; border-radius: 4px;"
            "  font-family: 'Consolas', 'Courier New', monospace;"
            "  font-size: 9pt;"
            "}"
        )
        self.mcp_config_text.setMaximumHeight(140)
        self.mcp_config_text.setTabStopDistance(16)
        vbox.addWidget(self.mcp_config_text)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.btn_copy_mcp = QPushButton("📋 一键复制")
        self.btn_copy_mcp.setToolTip("将 MCP JSON 配置复制到剪贴板")
        self.btn_copy_mcp.clicked.connect(self._on_copy_mcp_config)
        self.btn_copy_mcp.setStyleSheet(
            "QPushButton {"
            "  background-color: #2563eb; color: white;"
            "  border-radius: 4px; padding: 6px 16px;"
            "  font-weight: 600;"
            "}"
            "QPushButton:hover { background-color: #1d4ed8; }"
            "QPushButton:pressed { background-color: #1e40af; }"
        )
        btn_row.addWidget(self.btn_copy_mcp)

        self.mcp_copy_feedback = QLabel("")
        self.mcp_copy_feedback.setStyleSheet("color: #34d399; font-size: 9pt;")
        btn_row.addWidget(self.mcp_copy_feedback)
        btn_row.addStretch()

        vbox.addLayout(btn_row)
        parent_layout.addWidget(group)
        self._refresh_mcp_config()

    def _mcp_config_json(self) -> str:
        """生成 Claude Code / Claude Desktop 可用的 MCP JSON 配置。

        可移植性说明：
        - JSON 在运行时动态生成，始终反映当前设备上实际可用的 Python 路径
        - 用户在「同一台机器」上复制粘贴到 Claude Desktop 即可直接使用
        - 若要在其他机器使用，需由那台机器上的 Slicead 重新生成
        """
        import json as _json

        project_root = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "..")
        )
        python_exe = self._resolve_python_for_mcp(project_root)

        config = {
            "mcpServers": {
                "slicead": {
                    "command": python_exe,
                    "args": ["tools/mcp/server.py"],
                    "env": {
                        "PYTHONPATH": project_root,
                    },
                }
            }
        }
        return _json.dumps(config, indent=2, ensure_ascii=False)

    @staticmethod
    def _resolve_python_for_mcp(project_root: str) -> str:
        """解析用于 MCP 的 Python 解释器路径。

        优先级:
        1. 开发模式 — sys.executable（当前 conda env 的 python.exe）
        2. PyInstaller 打包 — 在项目目录查找 .conda/python.exe
        3. 兜底 — "python"（依赖 PATH 环境变量）
        """
        # 开发模式：直接使用当前 Python（保证依赖一致）
        if not getattr(sys, "frozen", False):
            return sys.executable

        # PyInstaller 打包：尝试在同目录查找 conda env 中的 Python
        candidate = os.path.join(project_root, ".conda", "python.exe")
        if os.path.isfile(candidate):
            return candidate

        # 最终兜底
        return "python"

    def _refresh_mcp_config(self) -> None:
        """刷新 MCP 配置文本。"""
        self.mcp_config_text.setPlainText(self._mcp_config_json())

    def _on_copy_mcp_config(self) -> None:
        """将 MCP JSON 配置复制到剪贴板，并显示反馈。"""
        json_text = self._mcp_config_json()
        clipboard = QApplication.clipboard()
        clipboard.setText(json_text)

        self.mcp_copy_feedback.setText("✅ 已复制到剪贴板！")
        self.mcp_copy_feedback.setStyleSheet("color: #34d399; font-size: 9pt;")
        self.btn_copy_mcp.setText("✅ 已复制")

        # 2 秒后恢复按钮文字
        if self._mcp_copy_timer is not None:
            self._mcp_copy_timer.stop()
        self._mcp_copy_timer = QTimer(self)
        self._mcp_copy_timer.setSingleShot(True)
        self._mcp_copy_timer.timeout.connect(self._reset_copy_button)
        self._mcp_copy_timer.start(2000)

    def _reset_copy_button(self) -> None:
        """恢复复制按钮的原始状态。"""
        self.btn_copy_mcp.setText("📋 一键复制")
        self.mcp_copy_feedback.setText("")

    def _get_repository(self):
        return getattr(self.service, "repository", None)

    def _get_knowledge_bases(self) -> list:
        repo = self._get_repository()
        if repo is None:
            return []
        get_fn = getattr(repo, "get_book_agents", None)
        if not callable(get_fn):
            return []
        result = get_fn()
        return list(result) if isinstance(result, (list, tuple, set)) else list(result) if hasattr(result, '__iter__') else []  # type: ignore[reportArgumentType]

    def _books_map(self) -> dict:
        repo = self._get_repository()
        if repo is None:
            return {}
        get_fn = getattr(repo, "get_books_map", None)
        if not callable(get_fn):
            return {}
        result = get_fn()
        return dict(result) if isinstance(result, (dict,)) else dict(result) if hasattr(result, '__iter__') else {}  # type: ignore[reportArgumentType]

    def _display_title(self, filepath: str, book) -> str:
        custom_title = str(getattr(book, "custom_title", "") or "").strip() if book else ""
        if custom_title:
            return custom_title
        return os.path.basename(filepath) if filepath else "未命名书籍"

    def _book_id_to_info(self) -> dict[str, tuple[str, object]]:
        result: dict[str, tuple[str, object]] = {}
        for fp, book in self._books_map().items():
            bid = str(getattr(book, "book_id", "") or "").strip()
            if bid:
                result[bid] = (fp, book)
        return result

    def reload_knowledge_bases(self):
        current_id = self._selected_kb_id()
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        kbs = self._get_knowledge_bases()
        for kb in kbs:
            item = QListWidgetItem(str(getattr(kb, "name", "") or "未命名"))
            item.setData(Qt.ItemDataRole.UserRole, str(getattr(kb, "id", "") or ""))
            self.list_widget.addItem(item)
        # restore selection
        if current_id:
            for i in range(self.list_widget.count()):
                if self.list_widget.item(i).data(Qt.ItemDataRole.UserRole) == current_id:
                    self.list_widget.setCurrentRow(i)
                    break
        self.list_widget.blockSignals(False)
        self._update_detail()
        self._update_buttons()
        self._update_summary()

    def _selected_kb_id(self) -> str:
        item = self.list_widget.currentItem()
        if not isinstance(item, QListWidgetItem):
            return ""
        return str(item.data(Qt.ItemDataRole.UserRole) or "").strip()

    def _selected_knowledge_base(self):
        kb_id = self._selected_kb_id()
        if not kb_id:
            return None
        repo = self._get_repository()
        if repo is None:
            return None
        get_fn = getattr(repo, "get_book_agent_by_id", None)
        return get_fn(kb_id) if callable(get_fn) else None

    def _update_summary(self):
        kbs = self._get_knowledge_bases()
        self.summary_label.setText(f"共 {len(kbs)} 个知识库")

    def _update_buttons(self):
        has_selection = bool(self._selected_kb_id())
        self.btn_edit.setEnabled(has_selection)
        self.btn_delete.setEnabled(has_selection)

    def _update_detail(self):
        kb = self._selected_knowledge_base()
        if kb is None:
            self.detail_view.setMarkdown("请选择一个知识库查看详情。")
            self._update_buttons()
            return
        name = str(getattr(kb, "name", "") or "未命名")
        book_ids = list(getattr(kb, "book_ids", []) or [])
        id_map = self._book_id_to_info()
        book_names = []
        for bid in book_ids:
            fp, book = id_map.get(bid, ("", None))
            book_names.append(self._display_title(fp, book))
        lines = [
            f"## {name}",
            f"- 书籍数量：{len(book_ids)}",
            f"- ID：`{getattr(kb, 'id', '')}`",
        ]
        if book_names:
            lines.append("")
            lines.append("### 包含书籍")
            for bn in book_names:
                lines.append(f"- {bn}")
        else:
            lines.append("")
            lines.append("（未包含任何书籍）")
        self.detail_view.setMarkdown("\n".join(lines))
        self._update_buttons()

    def _on_current_item_changed(self):
        self._update_detail()

    def _on_new_clicked(self):
        repo = self._get_repository()
        if repo is None:
            self.feedback_label.setText("无法访问书库。")
            return
        dlg = KnowledgeBaseEditDialog(self, repo, kb=None)
        if dlg.exec() != int(QDialog.DialogCode.Accepted):
            return
        import uuid
        kb_id = str(uuid.uuid4())
        upsert_fn = getattr(repo, "upsert_book_agent", None)
        if callable(upsert_fn):
            upsert_fn(kb_id, dlg.result_name(), dlg.result_book_ids())
        self.changed = True
        self.feedback_label.setText(f'知识库"{dlg.result_name()}"已创建。')
        self.reload_knowledge_bases()

    def _on_edit_clicked(self):
        kb = self._selected_knowledge_base()
        if kb is None:
            return
        repo = self._get_repository()
        if repo is None:
            return
        kb_dict = {
            "id": str(getattr(kb, "id", "") or ""),
            "name": str(getattr(kb, "name", "") or ""),
            "book_ids": list(getattr(kb, "book_ids", []) or []),
        }
        dlg = KnowledgeBaseEditDialog(self, repo, kb=kb_dict)
        if dlg.exec() != int(QDialog.DialogCode.Accepted):
            return
        upsert_fn = getattr(repo, "upsert_book_agent", None)
        if callable(upsert_fn):
            upsert_fn(kb_dict["id"], dlg.result_name(), dlg.result_book_ids())
        self.changed = True
        self.feedback_label.setText(f'知识库"{dlg.result_name()}"已更新。')
        self.reload_knowledge_bases()

    def _on_delete_clicked(self):
        kb = self._selected_knowledge_base()
        if kb is None:
            return
        name = str(getattr(kb, "name", "") or "未命名")
        reply = QMessageBox.question(
            self,
            "删除知识库",
            f'确定要删除知识库"{name}"吗？',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        repo = self._get_repository()
        delete_fn = getattr(repo, "delete_book_agent", None) if repo else None
        ok = bool(callable(delete_fn) and delete_fn(str(getattr(kb, "id", "") or "")))
        if not ok:
            self.feedback_label.setText("删除失败，可能该知识库已不存在。")
            return
        self.changed = True
        self.feedback_label.setText(f'已删除知识库"{name}"。')
        self.reload_knowledge_bases()


class ReviewQuestionPickerDialog(QDialog):
    TYPE_LABELS = {
        "follow_up": "追问",
        "validation": "理解检查",
        "review_prompt": "应试提示",
        "review_recall": "回忆题",
        "guided_question": "引导题",
        "user_question": "原始问题",
        "term_recall": "术语回忆",
    }

    def __init__(self, parent, service, filepath: str, candidates: list[dict[str, Any]] | None = None, jump_to_page_handler=None):
        super().__init__(parent)
        self.service = service
        self.filepath = str(filepath or "").strip()
        self._jump_to_page_handler = jump_to_page_handler
        self.selected_candidate: dict[str, Any] | None = None
        self.selected_queue: list[dict[str, Any]] = []
        self.selected_index = 0
        self._candidates = [dict(item) for item in list(candidates or []) if isinstance(item, dict)]
        self._filtered_candidates: list[dict[str, Any]] = []
        self._filters_updating = False

        self.setWindowTitle(f"应试入口 - {os.path.basename(self.filepath) or '当前书籍'}")
        self.resize(760, 480)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        self.summary_label = QLabel("")
        self.summary_label.setStyleSheet("color: #e5e7eb; font-weight: 600;")
        layout.addWidget(self.summary_label)

        self.feedback_label = QLabel("")
        self.feedback_label.setStyleSheet("color: #9ca3af; font-size: 9pt;")
        self.feedback_label.setWordWrap(True)
        layout.addWidget(self.feedback_label)

        filters = QHBoxLayout()
        filters.setSpacing(8)
        self.type_filter_combo = QComboBox(self)
        self.type_filter_combo.currentIndexChanged.connect(self._on_filter_changed)
        self.page_filter_combo = QComboBox(self)
        self.page_filter_combo.currentIndexChanged.connect(self._on_filter_changed)
        filters.addWidget(QLabel("题型"))
        filters.addWidget(self.type_filter_combo, 1)
        filters.addWidget(QLabel("页码"))
        filters.addWidget(self.page_filter_combo, 1)
        layout.addLayout(filters)

        body = QHBoxLayout()
        body.setSpacing(8)
        layout.addLayout(body, 1)

        self.list_widget = QListWidget(self)
        self.list_widget.setWordWrap(True)
        self.list_widget.currentItemChanged.connect(self._on_current_item_changed)
        body.addWidget(self.list_widget, 5)

        self.detail_view = QTextBrowser(self)
        self.detail_view.setReadOnly(True)
        self.detail_view.setOpenExternalLinks(False)
        self.detail_view.setStyleSheet(
            "QTextBrowser { background: #11151b; color: #e5e7eb; border: 1px solid #2b3240; border-radius: 8px; padding: 8px; }"
        )
        body.addWidget(self.detail_view, 4)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        layout.addLayout(actions)

        self.btn_start = QPushButton("从这题开始")
        self.btn_start.clicked.connect(self._on_start_clicked)
        self.btn_jump_page = QPushButton("跳到该页")
        self.btn_jump_page.setProperty("llm_btn_role", "secondary")
        self.btn_jump_page.clicked.connect(self._on_jump_to_page_clicked)
        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.clicked.connect(self.reload_candidates)
        self.btn_close = QPushButton("关闭")
        self.btn_close.clicked.connect(self.reject)

        actions.addWidget(self.btn_start)
        actions.addWidget(self.btn_jump_page)
        actions.addWidget(self.btn_refresh)
        actions.addStretch(1)
        actions.addWidget(self.btn_close)

        self.reload_candidates()

    def reload_candidates(self, preferred_candidate_id: str = ""):
        get_review_state_fn = getattr(self.service, "get_review_state", None)
        get_candidates_fn = getattr(self.service, "get_question_candidates", None)
        candidates = self._candidates
        if callable(get_review_state_fn):
            try:
                review_state = get_review_state_fn(self.filepath, max_queue_items=16, rebuild_if_empty=True)
            except Exception:
                review_state = {}
            if isinstance(review_state, dict):
                queue_items = review_state.get("queue", [])
                if isinstance(queue_items, list) and queue_items:
                    candidates = [dict(item) for item in queue_items if isinstance(item, dict)]
                    self._candidates = candidates
        if callable(get_candidates_fn):
            try:
                loaded = get_candidates_fn(self.filepath, max_items=12)
            except Exception:
                loaded = []
            if isinstance(loaded, list) and loaded and not candidates:
                candidates = [dict(item) for item in loaded if isinstance(item, dict)]
                self._candidates = candidates

        self.feedback_label.setText("可按题型筛选，并在开始连续应试回忆前先跳到对应页确认上下文。")
        self._populate_filter_options()
        self._apply_filters(preferred_candidate_id=preferred_candidate_id)

    def _populate_filter_options(self):
        self._filters_updating = True
        try:
            current_type = str(self.type_filter_combo.currentData() or "")
            current_page = str(self.page_filter_combo.currentData() or "")

            self.type_filter_combo.clear()
            self.type_filter_combo.addItem("全部题型", "")
            seen_types: set[str] = set()
            for item in self._candidates:
                candidate_type = str(item.get("type", "review_prompt") or "review_prompt").strip().lower()
                if not candidate_type or candidate_type in seen_types:
                    continue
                seen_types.add(candidate_type)
                self.type_filter_combo.addItem(self.TYPE_LABELS.get(candidate_type, candidate_type), candidate_type)

            self.page_filter_combo.clear()
            self.page_filter_combo.addItem("全部页码", "")
            pages = sorted(
                {
                    page_value
                    for item in self._candidates
                    for page_value in [item.get("page") if isinstance(item, dict) else None]
                    if isinstance(page_value, int) and page_value > 0
                }
            )
            for page in pages:
                self.page_filter_combo.addItem(f"第{page}页", str(page))

            type_index = self.type_filter_combo.findData(current_type)
            self.type_filter_combo.setCurrentIndex(type_index if type_index >= 0 else 0)
            page_index = self.page_filter_combo.findData(current_page)
            self.page_filter_combo.setCurrentIndex(page_index if page_index >= 0 else 0)
        finally:
            self._filters_updating = False

    def _on_filter_changed(self, _index: int):
        if self._filters_updating:
            return
        self._apply_filters()

    def _apply_filters(self, preferred_candidate_id: str = ""):
        type_filter = str(self.type_filter_combo.currentData() or "").strip().lower()
        page_filter = str(self.page_filter_combo.currentData() or "").strip()

        filtered_candidates: list[dict[str, Any]] = []
        for item in self._candidates:
            if not isinstance(item, dict):
                continue
            candidate_type = str(item.get("type", "review_prompt") or "review_prompt").strip().lower()
            if type_filter and candidate_type != type_filter:
                continue
            candidate_page = item.get("page")
            if page_filter:
                if not isinstance(candidate_page, int) or str(candidate_page) != page_filter:
                    continue
            filtered_candidates.append(dict(item))

        self._filtered_candidates = filtered_candidates
        summary = f"当前书可应试回忆 {len(self._candidates)} 条队列项"
        if filtered_candidates and len(filtered_candidates) != len(self._candidates):
            summary = f"{summary}，当前筛出 {len(filtered_candidates)} 条"
        elif not filtered_candidates and self._candidates:
            summary = f"{summary}，当前筛选无匹配"
        self.summary_label.setText(summary)

        self.list_widget.clear()
        selected_item = None
        for item in filtered_candidates:
            question = str(item.get("question", "") or "").strip()
            if not question:
                continue
            confidence = float(item.get("confidence", 0.0) or 0.0)
            candidate_type = self.TYPE_LABELS.get(str(item.get("type", "follow_up") or "follow_up"), "候选题")
            page = item.get("page")
            suffix = f" / 第{page}页" if isinstance(page, int) and page > 0 else ""
            row = QListWidgetItem(f"[{candidate_type}] {question}\n置信度 {confidence:.0%}{suffix}")
            row.setData(Qt.ItemDataRole.UserRole, dict(item))
            self.list_widget.addItem(row)
            if preferred_candidate_id and str(item.get("id", "") or "").strip() == preferred_candidate_id:
                selected_item = row

        self.btn_jump_page.setEnabled(False)
        if selected_item is not None:
            self.list_widget.setCurrentItem(selected_item)
        elif self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)
        else:
            if self._candidates:
                self.detail_view.setMarkdown("当前筛选条件下没有可进入应试回忆的题目。\n\n可以切换题型或页码筛选后重试。")
            else:
                self.detail_view.setMarkdown("当前书还没有可直接进入应试回忆的候选题。\n\n继续对话后，应试模式和苏格拉底追问会逐步沉淀高价值问题。")
            self.btn_start.setEnabled(False)
            self.btn_jump_page.setEnabled(False)

    def _current_candidate(self) -> dict[str, Any] | None:
        item = self.list_widget.currentItem()
        if not isinstance(item, QListWidgetItem):
            return None
        payload = item.data(Qt.ItemDataRole.UserRole)
        return dict(payload) if isinstance(payload, dict) else None

    def _on_current_item_changed(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None = None):
        candidate = current.data(Qt.ItemDataRole.UserRole) if isinstance(current, QListWidgetItem) else None
        if not isinstance(candidate, dict):
            self.detail_view.clear()
            self.btn_start.setEnabled(False)
            return

        question = str(candidate.get("question", "") or "").strip()
        candidate_type = self.TYPE_LABELS.get(str(candidate.get("type", "follow_up") or "follow_up"), "候选题")
        confidence = float(candidate.get("confidence", 0.0) or 0.0)
        page = candidate.get("page")
        answer_hint = str(candidate.get("answer_hint", "") or "").strip() or "无"
        selected_text = str(candidate.get("selected_text", "") or "").strip() or "无"
        source_excerpt = str(candidate.get("source_excerpt", "") or "").strip() or "无"
        detail_markdown = "\n".join(
            [
                f"## {question}",
                f"- 类型：{candidate_type}",
                f"- 置信度：{confidence:.0%}",
                f"- 页码：{page if isinstance(page, int) and page > 0 else '未记录'}",
                f"- 关联片段：{selected_text}",
                f"- 来源摘要：{source_excerpt}",
                f"- 答案提示：{answer_hint}",
            ]
        )
        self.detail_view.setMarkdown(detail_markdown)
        self.btn_start.setEnabled(True)
        self.btn_jump_page.setEnabled(callable(self._jump_to_page_handler) and isinstance(page, int) and page > 0)

    def _on_start_clicked(self):
        candidate = self._current_candidate()
        if not isinstance(candidate, dict):
            return
        self.selected_candidate = candidate
        current_row = max(0, self.list_widget.currentRow())
        filtered_candidates = [dict(item) for item in self._filtered_candidates if isinstance(item, dict)]
        self.selected_queue = filtered_candidates[current_row:] if filtered_candidates else [dict(candidate)]
        self.selected_index = 0
        self.accept()

    def _on_jump_to_page_clicked(self):
        candidate = self._current_candidate()
        if not isinstance(candidate, dict):
            return
        page = candidate.get("page")
        if not callable(self._jump_to_page_handler) or not isinstance(page, int) or page <= 0:
            return
        try:
            self._jump_to_page_handler(int(page))
        except Exception:
            return


class GuidedLearningSetupDialog(QDialog):
    _UNIT_DESCRIPTIONS = {
        "page": "每完成一页的引导问答后，推进到下一页",
        "section": "每完成一小节的引导问答后，推进到下一小节",
        "paragraph": "每完成一段的引导问答后，推进到下一段",
        "chapter": "每完成一章的引导问答后，推进到下一章",
    }

    def __init__(self, parent: QWidget | None = None, default_unit: str = "page"):
        super().__init__(parent)
        self.setWindowTitle("引导学习节奏设置")
        self.resize(380, 180)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        hint = QLabel("选择 LLM 引导讲解的推进节奏：回答完当前单元的问题后，自动推进到下一单元。")
        hint.setWordWrap(True)
        hint.setProperty("llm_hint", True)
        layout.addWidget(hint)

        self.unit_combo = QComboBox(self)
        self.unit_combo.addItem("按页推进", "page")
        self.unit_combo.addItem("按小节推进", "section")
        self.unit_combo.addItem("按段推进", "paragraph")
        self.unit_combo.addItem("按章推进", "chapter")
        default_idx = self.unit_combo.findData(default_unit)
        self.unit_combo.setCurrentIndex(default_idx if default_idx >= 0 else 0)
        self.unit_combo.currentIndexChanged.connect(self._on_unit_changed)
        layout.addWidget(self.unit_combo)

        self.desc_label = QLabel()
        self.desc_label.setWordWrap(True)
        self.desc_label.setStyleSheet("color: #9ca3af; font-size: 11px;")
        layout.addWidget(self.desc_label)
        self._on_unit_changed()

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _on_unit_changed(self) -> None:
        unit = self.selected_unit()
        self.desc_label.setText(self._UNIT_DESCRIPTIONS.get(unit, ""))

    def selected_unit(self) -> str:
        value = self.unit_combo.currentData()
        return str(value or "page").strip()


class ExamActivationDialog(QDialog):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("应试模式激活")
        self.resize(440, 190)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        hint = QLabel("开始应试模式前，请先选择当前书籍在考试档案中的身份。")
        hint.setWordWrap(True)
        hint.setProperty("llm_hint", True)
        layout.addWidget(hint)

        role_label = QLabel("当前书籍身份")
        layout.addWidget(role_label)
        self.role_combo = QComboBox(self)
        self.role_combo.addItem("作为主教材创建或确认考试档案", "main")
        self.role_combo.addItem("作为习题分册绑定到已激活主教材", "workbook")
        layout.addWidget(self.role_combo)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def selected_identity(self) -> str:
        identity = str(self.role_combo.currentData() or "main").strip().lower()
        return identity if identity in {"main", "workbook"} else "main"


class _SelectionAwareTextBrowser(QTextBrowser):
    """点击或获得焦点时发射 focusGained 信号，用于跨 widget 选区互斥。"""
    focusGained = Signal()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.focusGained.emit()

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        self.focusGained.emit()


class ChatScrollArea(QScrollArea):
    def minimumSizeHint(self):
        return QSize(0, 0)


class TraceProcessCard(QFrame):
    autoFollowInterrupted = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("llmTraceProcessCard")
        self.setProperty("trace_process_card", True)
        self._events: list[dict[str, Any]] = []
        self._collapsed = False
        self._final_status = "running"
        self._body_auto_follow_enabled = True
        self._body_preserved_scroll_value: int | None = None
        self._body_refresh_generation = 0
        self._body_refreshing_content_depth = 0
        self._body_refresh_pending = False
        self._body_last_refresh_monotonic = 0.0
        self._body_refresh_timer = QTimer(self)
        self._body_refresh_timer.setSingleShot(True)
        self._body_refresh_timer.timeout.connect(self._flush_pending_body_refresh)
        self._started_at = time.monotonic()
        self._finished_at: float | None = None
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._refresh_header)
        self._elapsed_timer.start()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 10)
        layout.setSpacing(6)

        header = QWidget(self)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(8)

        self.toggle_button = QPushButton(self)
        self.toggle_button.setFlat(True)
        self.toggle_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_button.setProperty("llm_trace_toggle", True)
        self.toggle_button.clicked.connect(self.toggle_collapsed)
        header_layout.addWidget(self.toggle_button, 1)

        self.status_label = QLabel("运行中", self)
        self.status_label.setProperty("llm_hint", True)
        header_layout.addWidget(self.status_label, 0, Qt.AlignmentFlag.AlignRight)
        layout.addWidget(header)

        self.body = _SelectionAwareTextBrowser(self)
        self.body.setReadOnly(True)
        self.body.setOpenLinks(False)
        self.body.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.body.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.body.document().setDocumentMargin(4)
        self.body.setMinimumHeight(84)
        self.body.setMaximumHeight(360)
        self.body.installEventFilter(self)
        self.body.viewport().installEventFilter(self)
        self.body.verticalScrollBar().installEventFilter(self)
        self.body.verticalScrollBar().valueChanged.connect(self._on_body_scroll_value_changed)
        layout.addWidget(self.body)

        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._apply_style()
        self._refresh()

    def eventFilter(self, watched, event):
        if watched in {self.body, self.body.viewport(), self.body.verticalScrollBar()}:
            if event.type() in {
                QEvent.Type.Wheel,
                QEvent.Type.MouseButtonPress,
                QEvent.Type.MouseButtonDblClick,
                QEvent.Type.KeyPress,
                QEvent.Type.TouchBegin,
                QEvent.Type.TouchUpdate,
            }:
                self._mark_body_user_interaction()
        return super().eventFilter(watched, event)

    def _apply_style(self):
        self.setStyleSheet(
            "QFrame#llmTraceProcessCard { background: rgba(31, 36, 48, 0.78); border: 1px solid #3c4658; border-radius: 10px; }"
            "QPushButton[llm_trace_toggle='true'] { background: transparent; color: #dbeafe; border: none; padding: 0; text-align: left; font-weight: 600; }"
            "QPushButton[llm_trace_toggle='true']:hover { color: #ffffff; }"
            "QTextBrowser { background: #0f141c; color: #cbd5e1; border: 1px solid #263142; border-radius: 8px; padding: 6px; font-size: 12px; }"
            "QTextBrowser::viewport { background: transparent; border: none; }"
        )

    def set_events(self, events: list[dict[str, Any]]):
        self._events = _clone_trace_events(events)
        self._body_refresh_pending = False
        if self._body_refresh_timer.isActive():
            self._body_refresh_timer.stop()
        self._refresh()

    def append_event(self, event: dict[str, Any]):
        cloned = _clone_trace_events([event])
        if not cloned:
            return
        previous_count = len(self._events)
        self._events.append(cloned[0])
        self._events = self._events[-240:]
        if previous_count <= 0:
            self._refresh()
            return
        self._schedule_body_refresh()

    def _schedule_body_refresh(self):
        if self._body_refresh_pending:
            return
        elapsed_ms = int((time.monotonic() - float(self._body_last_refresh_monotonic or 0.0)) * 1000)
        if elapsed_ms >= TRACE_PROCESS_CARD_REFRESH_INTERVAL_MS:
            self._refresh()
            return
        self._body_refresh_pending = True
        delay_ms = max(1, TRACE_PROCESS_CARD_REFRESH_INTERVAL_MS - elapsed_ms)
        self._body_refresh_timer.start(delay_ms)

    def _flush_pending_body_refresh(self):
        if not self._body_refresh_pending:
            return
        self._body_refresh_pending = False
        self._refresh()

    def flush_pending_refresh(self):
        if self._body_refresh_timer.isActive():
            self._body_refresh_timer.stop()
        if self._body_refresh_pending:
            self._body_refresh_pending = False
            self._refresh()
        elif self._events and not self.body.toPlainText().strip():
            self._refresh()

    def events(self) -> list[dict[str, Any]]:
        return _clone_trace_events(self._events)

    def _mark_body_user_interaction(self):
        was_enabled = bool(self._body_auto_follow_enabled)
        self._body_auto_follow_enabled = False
        self._body_preserved_scroll_value = int(self.body.verticalScrollBar().value() or 0)
        if was_enabled:
            self.autoFollowInterrupted.emit()

    def allows_auto_follow(self) -> bool:
        return bool(self._body_auto_follow_enabled)

    def _on_body_scroll_value_changed(self, value: int):
        if int(getattr(self, "_body_refreshing_content_depth", 0) or 0) > 0:
            return
        if not self.allows_auto_follow():
            self._body_preserved_scroll_value = int(value or 0)

    def _apply_body_scroll_after_refresh(self, should_follow: bool, previous_value: int, generation: int):
        if int(generation or 0) != int(self._body_refresh_generation or 0):
            return
        bar = self.body.verticalScrollBar()
        if should_follow:
            bar.setValue(bar.maximum())
            self._body_preserved_scroll_value = None
        else:
            restored_value = min(max(0, int(previous_value or 0)), bar.maximum())
            bar.setValue(restored_value)
            self._body_preserved_scroll_value = restored_value

    @staticmethod
    def _format_elapsed_seconds(seconds: float | int) -> str:
        try:
            total_seconds = max(0, int(seconds or 0))
        except Exception:
            total_seconds = 0
        hours, remainder = divmod(total_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        if hours > 0:
            return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
        return f"{minutes:02d}:{seconds:02d}"

    def _elapsed_seconds(self) -> int:
        end_time = self._finished_at if self._finished_at is not None else time.monotonic()
        return max(0, int(end_time - self._started_at))

    def set_final_status(self, status: str):
        self.flush_pending_refresh()
        clean = str(status or "done").strip().lower()
        self._final_status = clean or "done"
        if self._final_status == "running":
            self._finished_at = None
            if not self._elapsed_timer.isActive():
                self._elapsed_timer.start()
        else:
            if self._finished_at is None:
                self._finished_at = time.monotonic()
            if self._elapsed_timer.isActive():
                self._elapsed_timer.stop()
        self._refresh()

    def set_time_info(self, started_at: float, elapsed_seconds: float):
        """恢复时间信息（用于重启后恢复）。"""
        self._started_at = started_at
        if elapsed_seconds > 0:
            self._finished_at = started_at + elapsed_seconds
        self._refresh()

    def set_collapsed(self, collapsed: bool):
        self.flush_pending_refresh()
        self._collapsed = bool(collapsed)
        self.body.setVisible(not self._collapsed)
        self._refresh_header()

    def is_collapsed(self) -> bool:
        return bool(self._collapsed)

    def toggle_collapsed(self):
        self.set_collapsed(not self._collapsed)

    def _refresh_header(self):
        arrow = "展开" if self._collapsed else "收起"
        count = len(self._events)
        self.toggle_button.setText(f"思考与工具调用 · {count} 条记录 · {arrow}")
        status_labels = {
            "running": "运行中",
            "done": "已完成",
            "error": "失败",
            "aborted": "已停止",
        }
        status_text = status_labels.get(self._final_status, self._final_status or "运行中")
        elapsed_text = self._format_elapsed_seconds(self._elapsed_seconds())
        if self._final_status == "running":
            self.status_label.setText(f"{status_text} · {elapsed_text}")
        else:
            self.status_label.setText(f"{status_text} · 用时 {elapsed_text}")

    def _event_lines(self, event: dict[str, Any], index: int) -> list[str]:
        title = str(event.get("title", "") or event.get("type", "") or "事件").strip()
        status = str(event.get("status", "") or "").strip()
        ts = ""
        try:
            raw_ts = float(event.get("ts", 0.0) or 0.0)
            if raw_ts > 0:
                ts = time.strftime("%H:%M:%S", time.localtime(raw_ts))
        except Exception:
            ts = ""
        head = f"{index}. "
        if ts:
            head += f"[{ts}] "
        head += title
        if status:
            head += f" ({status})"
        lines = [head]
        detail = str(event.get("detail", "") or "").strip()
        if detail:
            lines.append(f"   {detail}")
        tool = str(event.get("tool", "") or "").strip()
        if tool:
            lines.append(f"   tool: {tool}")
        args = str(event.get("arguments_preview", "") or "").strip()
        if args:
            lines.append(f"   args: {args}")
        result = str(event.get("result_preview", "") or "").strip()
        if result:
            lines.append(f"   result: {result}")
        try:
            duration = int(event.get("duration_ms", 0) or 0)
        except Exception:
            duration = 0
        if duration > 0:
            lines.append(f"   duration: {duration} ms")
        return lines

    def _refresh(self):
        if self._body_refresh_timer.isActive():
            self._body_refresh_timer.stop()
        self._body_refresh_pending = False
        bar = self.body.verticalScrollBar()
        should_follow = self.allows_auto_follow()
        if should_follow:
            previous_value = int(bar.value() or 0)
        elif self._body_preserved_scroll_value is not None:
            previous_value = int(self._body_preserved_scroll_value or 0)
        else:
            previous_value = int(bar.value() or 0)
        self._body_refresh_generation += 1
        generation = int(self._body_refresh_generation)
        lines: list[str] = []
        if not self._events:
            lines.append("等待 LLM 开始规划与工具调用。")
        else:
            for index, event in enumerate(self._events, start=1):
                if lines:
                    lines.append("")
                lines.extend(self._event_lines(event, index))
        self._body_refreshing_content_depth += 1
        try:
            self.body.setPlainText("\n".join(lines))
        finally:
            self._body_refreshing_content_depth = max(0, self._body_refreshing_content_depth - 1)
        QTimer.singleShot(
            0,
            lambda follow=should_follow, value=previous_value, gen=generation: self._apply_body_scroll_after_refresh(follow, value, gen),
        )
        self._body_last_refresh_monotonic = time.monotonic()
        self._refresh_header()


class SeparatorLine(QFrame):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("llmSeparatorLine")
        self.setProperty("llm_separator", True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFrameShadow(QFrame.Shadow.Plain)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(12)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)


class ExpandableTextRow(QWidget):
    def __init__(
        self,
        label: str = "",
        text: str = "",
        parent: QWidget | None = None,
        *,
        dialog_title: str | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("llmExpandableTextRow")
        self.setProperty("llm_path_row", True)
        self._label = str(label or "").strip()
        self._dialog_title = str(dialog_title or self._label or "完整内容")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.line_edit = QLineEdit(self)
        self.line_edit.setObjectName("llmExpandableTextLine")
        self.line_edit.setReadOnly(True)
        self.line_edit.setMinimumWidth(0)
        self.line_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.line_edit.setCursorPosition(0)
        layout.addWidget(self.line_edit, 1)

        self.expand_button = QPushButton("…", self)
        self.expand_button.setObjectName("llmExpandableTextButton")
        self.expand_button.setProperty("llm_btn_role", "icon_toggle")
        self.expand_button.setProperty("llm_expand_text_button", True)
        self.expand_button.setFixedSize(28, 28)
        self.expand_button.setToolTip("展开查看完整内容")
        self.expand_button.clicked.connect(self._show_full_text_dialog)
        layout.addWidget(self.expand_button)

        self._full_text = ""
        self.setText(text)

    def setText(self, text: str):
        clean_text = str(text or "")
        self._full_text = clean_text
        display_text = re.sub(r"[\r\n]+", "  ", clean_text)
        self.line_edit.setText(display_text)
        self.line_edit.setCursorPosition(0)
        self.line_edit.setToolTip(clean_text)
        self.setToolTip(clean_text)

    def text(self) -> str:
        return self._full_text

    def setDialogTitle(self, title: str):
        clean_title = str(title or "").strip()
        if clean_title:
            self._dialog_title = clean_title

    def _show_full_text_dialog(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(self._dialog_title)
        dialog.resize(560, 320)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        viewer = QPlainTextEdit(dialog)
        viewer.setReadOnly(True)
        viewer.setPlainText(self.text())
        viewer.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(viewer, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dialog)
        buttons.rejected.connect(dialog.reject)
        buttons.accepted.connect(dialog.accept)
        layout.addWidget(buttons)
        dialog.exec()


# ── MCP 连通性检测工作线程 ──────────────────────────────────────

class _McpTestWorker(QThread):
    """后台线程：执行 MCP 连通性检测，完成后通过信号返回主线程。"""
    finished = Signal(str, bool, str)  # name, ok, message

    def __init__(self, name: str, server_cfg) -> None:
        super().__init__()
        self._name = name
        self._cfg = server_cfg

    def run(self) -> None:
        from tools.mcp.client.manager import MCPClientManager
        try:
            ok, msg = MCPClientManager.test_connect(
                self._name, self._cfg, timeout=10.0
            )
        except Exception as exc:
            ok, msg = False, str(exc)
        self.finished.emit(self._name, ok, msg)


# ── MCP 添加对话框 ──────────────────────────────────────────────

class McpAddDialog(QDialog):
    """添加新 MCP 服务器的独立对话框。

    与 McpConfigDialog 左栏字段一致：名称 / 备注 / 启用 / JSON 配置。
    保存后通过 on_added 回调将配置传回父窗口。
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        on_added: Any = None,
    ) -> None:
        super().__init__(parent)
        self._on_added = on_added

        self.setWindowTitle("添加 MCP 服务器")
        self.setMinimumSize(520, 420)
        self.resize(560, 460)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)

        # 名称
        row1 = QHBoxLayout()
        row1.addWidget(QLabel("名称"))
        self.edit_name = QLineEdit()
        self.edit_name.setPlaceholderText("服务器名称（作为 mcpServers 的 key）")
        row1.addWidget(self.edit_name, 1)
        layout.addLayout(row1)

        # 备注
        row2 = QHBoxLayout()
        row2.addWidget(QLabel("备注"))
        self.edit_notes = QLineEdit()
        self.edit_notes.setPlaceholderText("可选备注说明")
        row2.addWidget(self.edit_notes, 1)
        layout.addLayout(row2)

        # 启用
        self.chk_enabled = QCheckBox("启用")
        self.chk_enabled.setChecked(True)
        layout.addWidget(self.chk_enabled)

        # JSON 配置
        layout.addWidget(QLabel("JSON 配置:"))
        self.edit_json = QTextEdit()
        self.edit_json.setStyleSheet(
            "font-family: 'Consolas', 'Courier New', monospace; font-size: 10pt;"
        )
        self.edit_json.setPlaceholderText(
            '{\n  "command": "npx",\n  "args": ["-y", "@mcp/server-name"],\n  "env": {}\n}'
        )
        layout.addWidget(self.edit_json, 1)

        # 按钮
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_save = QPushButton("保存")
        btn_save.setToolTip("保存配置并添加到服务器列表")
        btn_save.clicked.connect(self._on_save)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btn_row.addStretch(1)
        btn_row.addWidget(btn_save)
        btn_row.addWidget(btn_cancel)
        layout.addLayout(btn_row)

    def _on_save(self) -> None:
        name = self.edit_name.text().strip()
        if not name:
            QMessageBox.warning(self, "保存失败", "名称不能为空。")
            return

        json_text = self.edit_json.toPlainText().strip()
        if not json_text:
            QMessageBox.warning(self, "保存失败", "JSON 配置不能为空。")
            return
        try:
            cfg = json.loads(json_text)
        except json.JSONDecodeError as e:
            QMessageBox.warning(self, "保存失败", f"JSON 格式错误: {e}")
            return
        if not isinstance(cfg, dict):
            QMessageBox.warning(self, "保存失败", "JSON 配置必须是一个对象。")
            return

        cfg["_enabled"] = self.chk_enabled.isChecked()
        cfg["_notes"] = self.edit_notes.text().strip()

        if self._on_added is not None:
            self._on_added(name, cfg)

        self.accept()


# ── MCP 配置对话框（编辑）──────────────────────────────────────

class McpConfigDialog(QDialog):
    """MCP 服务器配置对话框（非模态，双栏布局 6:4）。

    宽栏（左 60%）：服务器详情 — 名称/备注/启用/状态/JSON 编辑器/保存/删除
    窄栏（右 40%）：导入按钮 + 已配置服务器列表
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        mcp_client: Any = None,
        on_saved: Any = None,
    ) -> None:
        super().__init__(parent)
        self._mcp_client = mcp_client
        self._on_saved = on_saved
        self._servers: dict[str, dict] = {}       # name → raw config dict
        self._current_server: str = ""
        self._rebuilding: bool = False             # 列表重建中，阻止信号处理

        self.setWindowTitle("MCP 服务器配置")
        self.setMinimumSize(720, 480)
        self.resize(800, 540)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

        self._load_config()
        self._build_ui()
        self._populate_server_list()

    # ── 配置读写 ──────────────────────────────────────────

    def _config_path(self) -> str:
        from pathlib import Path
        # 使用与 load_client_configs() 一致的确定性路径：
        # 优先 parents[3]（llm_service 基准），回退到 parents[2]（项目根）
        p3 = Path(__file__).resolve().parents[3] / ".mcp.json"
        if p3.exists():
            return str(p3)
        p2 = Path(__file__).resolve().parents[2] / ".mcp.json"
        if p2.exists():
            return str(p2)
        # 都不存在时默认返回项目根路径（保存时会创建）
        return str(p2)

    def _load_config(self) -> None:
        """从 .mcp.json 加载服务器列表（排除 slicead 自身）。

        对所有条目做校验：跳过无 command 且无 url 的无效配置，
        并展平可能被写坏的嵌套结构。
        """
        import os, logging
        path = self._config_path()
        if not os.path.isfile(path):
            self._servers = {}
            return
        try:
            raw = json.loads(open(path, "r", encoding="utf-8").read())
            servers = raw.get("mcpServers", {})
            valid: dict[str, dict] = {}
            for k, v in servers.items():
                if k == "slicead" or not isinstance(v, dict):
                    continue
                # 展平嵌套
                cfg = dict(v)
                while "mcpServers" in cfg:
                    inner = cfg["mcpServers"]
                    nested = inner.get("slicead") if isinstance(inner, dict) else None
                    if isinstance(nested, dict):
                        cfg = dict(nested)
                    else:
                        break
                # 剥离仅用于展平检测的临时字段（mcpServers），
                # 保留 _enabled / _notes 等持久化字段
                cfg.pop("mcpServers", None)
                # 校验：至少需要 command 或 url
                has_cmd = bool((cfg.get("command") or "").strip())
                has_url = bool((cfg.get("url") or "").strip())
                if has_cmd or has_url:
                    valid[k] = cfg
                else:
                    logging.getLogger(__name__).warning(
                        "MCP: 跳过无效配置 '%s'（缺少 command 和 url）", k
                    )
            self._servers = valid
            logging.getLogger(__name__).debug(
                "MCP config loaded from %s: %d valid servers", path, len(self._servers)
            )
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "MCP config load failed (%s): %s", path, exc
            )
            self._servers = {}

    def _save_config(self) -> None:
        """写回 .mcp.json（保留 slicead 条目）。

        防御嵌套：如果 slicead 的值本身包含 mcpServers 子对象
        （此前版本的保存 bug 导致），自动展平为正确的格式。
        剥离 _enabled / _notes 等内部字段，不污染 slicead 配置。
        """
        import os, logging
        path = self._config_path()
        slicead_cfg = {}
        if os.path.isfile(path):
            try:
                old = json.loads(open(path, "r", encoding="utf-8").read())
                sd = old.get("mcpServers", {}).get("slicead")
                if isinstance(sd, dict):
                    # 检测嵌套：如果 slicead 的值本身包含 mcpServers →
                    # 说明文件已被此前版本的 bug 写坏，向内展平
                    while "mcpServers" in sd:
                        inner = sd["mcpServers"]
                        nested = inner.get("slicead") if isinstance(inner, dict) else None
                        if isinstance(nested, dict):
                            sd = nested
                        else:
                            break
                    # 剥离 _ 前缀的内部字段
                    slicead_cfg = {
                        k: v for k, v in sd.items()
                        if not k.startswith("_")
                    }
            except Exception:
                pass
        payload = {"mcpServers": {"slicead": slicead_cfg, **self._servers}}
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        logging.getLogger(__name__).debug(
            "MCP config saved to %s: %d external servers", path, len(self._servers)
        )

    # ── UI 构建 ───────────────────────────────────────────

    def _build_ui(self) -> None:
        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 宽栏（左 60%）
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(16, 16, 12, 16)
        left_layout.setSpacing(8)

        # 名称
        row1 = QHBoxLayout()
        lbl_name = QLabel("名称")
        row1.addWidget(lbl_name)
        self.edit_name = QLineEdit()
        self.edit_name.setPlaceholderText("从 JSON 配置的 key 自动推断")
        self.edit_name.textChanged.connect(self._on_name_edited)
        row1.addWidget(self.edit_name, 1)
        left_layout.addLayout(row1)

        # 备注
        row2 = QHBoxLayout()
        lbl_notes = QLabel("备注")
        row2.addWidget(lbl_notes)
        self.edit_notes = QLineEdit()
        self.edit_notes.setPlaceholderText("可选备注说明")
        row2.addWidget(self.edit_notes, 1)
        left_layout.addLayout(row2)

        # 启用 + 状态
        row3 = QHBoxLayout()
        self.chk_enabled = QCheckBox("启用")
        self.chk_enabled.toggled.connect(self._on_enabled_toggled)
        row3.addWidget(self.chk_enabled)
        row3.addSpacing(16)
        lbl_status_title = QLabel("状态:")
        row3.addWidget(lbl_status_title)
        self.lbl_status = QLabel("—")
        row3.addWidget(self.lbl_status, 1)
        left_layout.addLayout(row3)

        # JSON 配置编辑器
        lbl_json = QLabel("JSON 配置:")
        left_layout.addWidget(lbl_json)

        # 收集需要在空状态时隐藏的标签
        self._detail_labels = [lbl_name, lbl_notes, lbl_status_title, lbl_json]
        self.edit_json = QTextEdit()
        self.edit_json.setStyleSheet(
            "font-family: 'Consolas', 'Courier New', monospace; font-size: 10pt;"
        )
        self.edit_json.setPlaceholderText(
            '{\n  "command": "npx",\n  "args": ["-y", "@mcp/server-name"],\n  "env": {}\n}'
        )
        self.edit_json.setMinimumHeight(180)
        self.edit_json.textChanged.connect(self._on_json_edited)
        left_layout.addWidget(self.edit_json, 1)

        # 底部按钮
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.btn_test = QPushButton("连通性检测")
        self.btn_test.setToolTip("测试当前服务器配置的连通性（不保存）")
        self.btn_test.clicked.connect(self._on_test_connect)

        self.btn_save = QPushButton("保存并重连")
        self.btn_save.setToolTip("保存配置到 .mcp.json 并触发重连")
        self.btn_save.clicked.connect(self._on_save)

        self.btn_delete = QPushButton("删除")
        self.btn_delete.setToolTip("从配置中删除此服务器")
        self.btn_delete.clicked.connect(self._on_delete)

        btn_row.addWidget(self.btn_test)
        btn_row.addWidget(self.btn_save)
        btn_row.addWidget(self.btn_delete)
        btn_row.addStretch(1)
        left_layout.addLayout(btn_row)

        main_layout.addWidget(left, 6)

        # 分隔线
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.VLine)
        sep.setFrameShadow(QFrame.Shadow.Sunken)
        main_layout.addWidget(sep)

        # 窄栏（右 40%）
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(12, 16, 16, 16)
        right_layout.setSpacing(8)

        # 添加按钮
        self.btn_add = QPushButton("添加")
        self.btn_add.setToolTip("添加一个新的 MCP 服务器配置")
        self.btn_add.clicked.connect(self._on_open_add_dialog)
        right_layout.addWidget(self.btn_add)

        # 服务器列表
        self.server_list = QListWidget()
        self.server_list.currentRowChanged.connect(self._on_server_selected)
        self.server_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.server_list.customContextMenuRequested.connect(self._on_server_list_context_menu)
        right_layout.addWidget(self.server_list, 1)

        main_layout.addWidget(right, 4)

        # 空状态占位
        self._empty_hint = QLabel(
            "未选择任何服务器。\n\n"
            "点击右侧「添加」按钮新建一个 MCP 服务器配置，"
            "或从右侧列表中选择已有服务器进行编辑。"
        )
        self._empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_hint.setWordWrap(True)
        self._empty_hint.setStyleSheet("color: #888; padding: 32px;")
        left_layout.addWidget(self._empty_hint)

        # 初始状态：左栏为空
        self._set_editing_enabled(False)

    # ── 列表操作 ──────────────────────────────────────────

    def _populate_server_list(self, select_name: str = "") -> None:
        """仅在初始化时调用一次。后续增删改用直接 item 操作。"""
        self._rebuilding = True
        self.server_list.blockSignals(True)
        self.server_list.clear()
        for name in self._servers:
            self.server_list.addItem(QListWidgetItem(name))
        self.server_list.blockSignals(False)
        self._rebuilding = False

        if select_name and select_name in self._servers:
            for i in range(self.server_list.count()):
                if self.server_list.item(i).text() == select_name:
                    self.server_list.setCurrentRow(i)
                    return

        if not self.server_list.selectedItems():
            self._current_server = ""
            self._set_editing_enabled(False)

    def _select_in_list(self, name: str) -> None:
        """在列表中选中指定名称的项并刷新左栏。"""
        for i in range(self.server_list.count()):
            if self.server_list.item(i).text() == name:
                self.server_list.setCurrentRow(i)
                return
        self.server_list.setCurrentRow(-1)

    def _on_server_selected(self, _index: int) -> None:
        """选中列表中的服务器 → 在宽栏显示详情。

        直接使用 _index 参数获取 item，不依赖 selectedItems()
        （Qt 在 currentRowChanged 信号发射时，selectedItems() 可能
        尚未同步更新，导致"滞后一拍"显示上一项的配置）。
        """
        if getattr(self, '_rebuilding', False):
            return

        if _index < 0 or _index >= self.server_list.count():
            self._current_server = ""
            self._set_editing_enabled(False)
            return

        item = self.server_list.item(_index)
        if item is None:
            self._current_server = ""
            self._set_editing_enabled(False)
            return

        name = item.text()
        if name not in self._servers:
            self._current_server = ""
            self._set_editing_enabled(False)
            return

        self._current_server = name
        cfg = self._servers[name]

        self._set_editing_enabled(True)

        self.edit_name.blockSignals(True)
        self.edit_name.setText(name)
        self.edit_name.blockSignals(False)

        self.edit_notes.blockSignals(True)
        self.edit_notes.setText(cfg.get("_notes", ""))
        self.edit_notes.blockSignals(False)

        self.chk_enabled.blockSignals(True)
        self.chk_enabled.setChecked(cfg.get("_enabled", True))
        self.chk_enabled.blockSignals(False)

        clean_cfg = {k: v for k, v in cfg.items() if not k.startswith("_")}
        self.edit_json.blockSignals(True)
        self.edit_json.setPlainText(json.dumps(clean_cfg, indent=2, ensure_ascii=False))
        self.edit_json.blockSignals(False)

        self._update_status_label()

    def _update_status_label(self) -> None:
        """根据 MCPClientThread 更新连接状态。"""
        if self._mcp_client is None or not self._mcp_client.is_running:
            self.lbl_status.setText("未连接")
            self.lbl_status.setStyleSheet("color: #888;")
            return
        servers = self._mcp_client.get_connected_servers()
        if self._current_server in servers:
            tools = [t for t in self._mcp_client.get_all_tools()
                     if getattr(t, 'server_name', '') == self._current_server]
            self.lbl_status.setText(f"已连接 · {len(tools)} 个工具")
            self.lbl_status.setStyleSheet("color: #34d399; font-weight: 600;")
        else:
            self.lbl_status.setText("未连接")
            self.lbl_status.setStyleSheet("color: #f87171;")

    def _set_editing_enabled(self, enabled: bool) -> None:
        """启用/禁用宽栏编辑控件。未启用时显示空状态提示。"""
        self.edit_name.setVisible(enabled)
        self.edit_notes.setVisible(enabled)
        self.chk_enabled.setVisible(enabled)
        self.edit_json.setVisible(enabled)
        self.btn_test.setVisible(enabled)
        self.btn_save.setVisible(enabled)
        self.btn_delete.setVisible(enabled)
        # 名称/备注/JSON/状态的标签行也跟随显隐
        for w in self._detail_labels:
            w.setVisible(enabled)
        self._empty_hint.setVisible(not enabled)

        if not enabled:
            self.edit_name.clear()
            self.edit_notes.clear()
            self.chk_enabled.setChecked(False)
            self.edit_json.clear()
            self.lbl_status.setText("—")

    # ── 字段编辑回调 ──────────────────────────────────────

    def _on_name_edited(self) -> None:
        """名称修改 → 更新 dict key + 直接重命名列表项。"""
        if not self._current_server:
            return
        new_name = self.edit_name.text().strip()
        if not new_name or new_name == self._current_server:
            return
        cfg = self._servers.pop(self._current_server, {})
        self._servers[new_name] = cfg

        # 直接重命名列表项
        for i in range(self.server_list.count()):
            if self.server_list.item(i).text() == self._current_server:
                self.server_list.item(i).setText(new_name)
                break

        self._current_server = new_name

    def _on_server_list_context_menu(self, pos) -> None:
        """右键菜单：删除服务器。"""
        item = self.server_list.itemAt(pos)
        if item is None:
            return
        name = item.text()
        menu = QMenu(self)
        action = menu.addAction(f"删除「{name}」")
        action.triggered.connect(lambda: self._delete_server(name))
        menu.exec(self.server_list.mapToGlobal(pos))

    def _delete_server(self, name: str) -> None:
        """删除指定名称的服务器（从右键菜单或宽栏删除按钮调用）。"""
        if name not in self._servers:
            return
        reply = QMessageBox.question(
            self, "确认删除",
            f"确定要从配置中删除服务器「{name}」吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._servers.pop(name, None)
        self._save_config()

        for i in range(self.server_list.count()):
            if self.server_list.item(i).text() == name:
                self.server_list.takeItem(i)
                break

        if name == self._current_server:
            self._current_server = ""
            self._set_editing_enabled(False)

        if self._on_saved is not None:
            self._on_saved()

    def _on_json_edited(self) -> None:
        """JSON 编辑 → 不做自动保存，等待用户点击「保存并重连」。"""
        pass

    def _on_enabled_toggled(self, checked: bool) -> None:
        """启用/停用切换 → 立即持久化并触发重连。"""
        if not self._current_server or self._current_server not in self._servers:
            return
        self._servers[self._current_server]["_enabled"] = checked
        self._save_config()
        self.lbl_status.setText("已停用，断开中..." if not checked else "启用中，重连中...")
        self.lbl_status.setStyleSheet("color: #f59e0b;")
        if self._on_saved is not None:
            self._on_saved()

    # ── 操作回调 ──────────────────────────────────────────

    def _on_open_add_dialog(self) -> None:
        """打开添加 MCP 服务器的独立对话框。"""
        def _handle_added(name: str, cfg: dict) -> None:
            if name in self._servers:
                reply = QMessageBox.question(
                    self, "名称冲突",
                    f"服务器「{name}」已存在，是否覆盖？",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
            self._servers[name] = cfg
            self._save_config()
            found = False
            for i in range(self.server_list.count()):
                if self.server_list.item(i).text() == name:
                    found = True
                    break
            if not found:
                self.server_list.addItem(QListWidgetItem(name))
            self._select_in_list(name)
            if self._on_saved is not None:
                self._on_saved()

        dialog = McpAddDialog(parent=self, on_added=_handle_added)
        dialog.show()

    def _on_save(self) -> None:
        """保存当前服务器配置到 .mcp.json 并触发重连。"""
        if not self._current_server:
            QMessageBox.warning(self, "提示", "请先在右侧列表中选择一个服务器。")
            return

        old_name = self._current_server

        name = self.edit_name.text().strip()
        if not name:
            QMessageBox.warning(self, "保存失败", "名称不能为空。")
            return

        json_text = self.edit_json.toPlainText().strip()
        try:
            cfg = json.loads(json_text)
        except json.JSONDecodeError as e:
            QMessageBox.warning(self, "保存失败", f"JSON 格式错误: {e}")
            return

        if not isinstance(cfg, dict):
            QMessageBox.warning(self, "保存失败", "JSON 配置必须是一个对象。")
            return

        cfg["_enabled"] = self.chk_enabled.isChecked()
        cfg["_notes"] = self.edit_notes.text().strip()

        # 更新 dict
        if name != old_name:
            self._servers.pop(old_name, None)
        self._servers[name] = cfg
        self._current_server = name
        self._save_config()

        # 直接重命名列表项（如果名称变了）
        if name != old_name:
            for i in range(self.server_list.count()):
                if self.server_list.item(i).text() == old_name:
                    self.server_list.item(i).setText(name)
                    break

        if self._on_saved is not None:
            self._on_saved()

        self._update_status_label()

    def _on_test_connect(self) -> None:
        """连通性检测 — 读取当前表单内容进行测试，不保存。"""
        name = self.edit_name.text().strip()
        if not name:
            QMessageBox.warning(self, "提示", "名称不能为空。")
            return

        json_text = self.edit_json.toPlainText().strip()
        if not json_text:
            QMessageBox.warning(self, "提示", "JSON 配置不能为空。")
            return

        try:
            cfg = json.loads(json_text)
        except json.JSONDecodeError as e:
            QMessageBox.warning(self, "提示", f"JSON 格式错误: {e}")
            return

        if not isinstance(cfg, dict):
            QMessageBox.warning(self, "提示", "JSON 配置必须是一个对象。")
            return

        self._test_and_report(name, cfg)

    def _on_delete(self) -> None:
        """从配置中删除当前服务器（宽栏删除按钮）。"""
        if self._current_server:
            self._delete_server(self._current_server)

    def _test_and_report(self, name: str, cfg: dict) -> None:
        """测试单个服务器的连通性并通过信号报告结果。

        如果 JSON 配置中缺少 command 和 url，弹窗提示用户补充。
        连通性检测在后台线程执行，通过 Qt 信号返回主线程。
        """
        from tools.mcp.client.manager import MCPClientManager
        from tools.mcp.client.types import MCPServerConfig

        clean_cfg = {k: v for k, v in cfg.items() if not k.startswith("_")}
        has_command = bool((clean_cfg.get("command") or "").strip())
        has_url = bool((clean_cfg.get("url") or "").strip())

        if not has_command and not has_url:
            QMessageBox.information(
                self, "配置已保存",
                f"「{name}」已保存。\n\n"
                "请在 JSON 配置中填写 command（stdio传输）或 url（HTTP传输）后重试。"
            )
            return

        server_cfg = MCPServerConfig(
            name=name,
            command=clean_cfg.get("command") if has_command else None,
            args=list(clean_cfg.get("args", []) or []),
            env=dict(clean_cfg.get("env", {}) or {}),
            url=clean_cfg.get("url") if has_url else None,
            headers=dict(clean_cfg.get("headers", {}) or {}),
        )

        # 使用 QThread + Signal 确保线程安全的 UI 回调
        self._test_worker = _McpTestWorker(name, server_cfg)
        self._test_worker.finished.connect(self._show_test_result)
        self._test_worker.start()

    def _show_test_result(self, name: str, ok: bool, msg: str) -> None:
        """在主线程中显示连通性检测结果。"""
        if ok:
            QMessageBox.information(self, "连接成功", f"「{name}」— {msg}")
            # 刷新状态显示
            self.lbl_status.setText(f"已连接 · {msg}")
            self.lbl_status.setStyleSheet("color: #34d399; font-weight: 600;")
        else:
            QMessageBox.warning(
                self, "连接失败",
                f"「{name}」无法连接，请检查 JSON 配置。\n\n{msg}"
            )
            self.lbl_status.setText("连接失败")
            self.lbl_status.setStyleSheet("color: #f87171;")


class LlmChatPanel(QWidget):
    presentationChangeRequested = Signal(str)
    dialogGeometryChanged = Signal(dict)
    conversationModeChanged = Signal(str)
    sidebarDockWidthHintChanged = Signal(int)
    workspacePanelExpandedChanged = Signal(bool)
    _async_summarize_done_signal = Signal(dict)
    _mcp_reconnect_done_signal = Signal(bool, str)  # (success, error_message)
    MAX_VISIBLE_RECENT_SESSIONS = 3

    REVIEW_RESULT_LABELS = {
        "correct": "答对",
        "wrong": "答错",
        "stuck": "卡住",
    }
    _WORKSPACE_TOGGLE_ICON_SVG = (
        "<svg viewBox=\"0 0 1024 1024\" xmlns=\"http://www.w3.org/2000/svg\">"
        "<path d=\"M740.395 188c88.365 0 160 71.635 160 160v329.347c-0.001 88.365-71.635 159.999-160 160H280c-88.366 0-160-71.635-160-160V348c0-88.365 71.634-160 160-160h460.395zM280 252c-53.019 0-96 42.981-96 96v329.347c0 53.019 42.981 96 96 96h134.051V252H280z m198.051 521.347h262.344c53.019-0.001 95.999-42.981 96-96V348c0-53.019-42.981-96-96-96H478.051v521.347zM337.367 456.266c17.673 0 32 14.326 32 32 0 17.673-14.327 32-32 32H264.33c-17.673-0.001-32-14.327-32-32 0-17.673 14.327-32 32-32h73.037z m0-122.86c17.673 0 32 14.327 32 32 0 17.673-14.327 32-32 32H264.33c-17.673 0-32-14.327-32-32 0-17.673 14.327-32 32-32h73.037z\" fill=\"#000000\"></path>"
        "</svg>"
    )

    def __init__(
        self,
        parent,
        service,
        selected_text: str = "",
        context_payload: dict | None = None,
        action_handler=None,
        knowledge_note_handler=None,
        chat_state: LlmChatState | None = None,
        host_window: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("llmChatPanel")
        self.service = service
        self.chat_state = chat_state or LlmChatState()
        self._host_window = host_window if isinstance(host_window, QWidget) else parent
        self._presentation_mode = "dialog"
        self._conversation_mode_updating = False
        initial_context_payload = dict(self.chat_state.context_payload) if isinstance(self.chat_state.context_payload, dict) else {}
        if not initial_context_payload and isinstance(context_payload, dict):
            initial_context_payload = dict(context_payload)
        if isinstance(getattr(self.chat_state, "session_memory", None), dict) and self.chat_state.session_memory:
            initial_context_payload.setdefault("session_memory", dict(self.chat_state.session_memory))
        self.selected_text = str(self.chat_state.selected_text or selected_text or "").strip()
        self.context_payload = initial_context_payload
        self.messages: list[dict[str, Any]] = _clone_chat_messages(self.chat_state.messages)
        self._action_handler = action_handler
        self._knowledge_note_handler = knowledge_note_handler
        self._latest_explanation = str(self.chat_state.latest_explanation or "")
        self._is_loading = False
        self._worker: LlmRequestWorker | None = None
        # 异步会话摘要信号：后台线程完成后回到主线程更新 context_payload
        self._async_summarize_done_signal.connect(self._on_async_session_summarize_done)
        # MCP 重连完成信号：后台线程完成后回到主线程更新状态
        self._mcp_reconnect_done_signal.connect(self._on_mcp_reconnect_done)
        self._ime_composing = False
        self._suppress_next_return = False
        self._app = QApplication.instance()
        self._thinking_dot_count = 0
        self._awaiting_continue = False
        self._source_references: list[dict] = [dict(item) for item in self.chat_state.source_references if isinstance(item, dict)]
        self._session_filepath = str(self.chat_state.session_filepath or "")
        self._session_key = str(self.chat_state.session_key or "")
        # 从 repository 恢复聊天草稿和滚动位置
        self._restore_chat_draft()
        self._display_messages: list[dict[str, Any]] = _clone_chat_messages(self.chat_state.display_messages)
        self._app_event_filter_installed = False
        self._drag_move_active = False
        self._drag_offset = (0, 0)
        self._review_results_csv_path = str(getattr(self.chat_state, "review_results_csv_path", "") or "")
        initial_reference_materials = getattr(self.chat_state, "reference_material_paths", [])
        if (not initial_reference_materials) and isinstance(initial_context_payload, dict):
            initial_reference_materials = initial_context_payload.get("reference_material_paths", [])
        self._reference_material_paths = self._normalize_reference_material_paths(initial_reference_materials)
        self._review_question_candidates: list[dict[str, Any]] = []
        self._active_review_queue: list[dict[str, Any]] = [
            dict(item) for item in getattr(self.chat_state, "review_queue", []) if isinstance(item, dict)
        ]
        try:
            self._active_review_queue_index = int(getattr(self.chat_state, "review_queue_index", 0) or 0)
        except Exception:
            self._active_review_queue_index = 0
        self._active_review_queue_book = str(getattr(self.chat_state, "review_queue_book", "") or "")
        self._review_item_results: dict[str, str] = {
            str(key): str(value)
            for key, value in getattr(self.chat_state, "review_item_results", {}).items()
            if str(key).strip() and str(value).strip()
        }
        snapshot_from_state = getattr(self.chat_state, "review_anki_snapshot", {})
        self._review_anki_snapshot: dict[str, Any] = dict(snapshot_from_state) if isinstance(snapshot_from_state, dict) else {}
        self._review_snapshot_worker: ReviewAnkiSnapshotWorker | None = None
        self._review_snapshot_callbacks: list[Any] = []
        self._exam_overview_worker: ExamOverviewWorker | None = None
        self._exam_overview_generation = 0
        self._history_item_by_id: dict[str, dict[str, Any]] = {}
        self._workspace_panel_expanded = self._load_settings_panel_open_state()
        self._workspace_panel_visible = False
        self._persisted_workspace_panel_expanded = bool(self._workspace_panel_expanded)
        self._pending_workspace_panel_open_state = bool(self._workspace_panel_expanded)
        self._workspace_panel_open_state_save_pending = False
        self._session_history_render_signature: tuple[Any, ...] | None = None
        self._session_history_expanded = False
        self._launcher_history_expanded = False
        self._sidebar_chat_width_hint = 440
        self._external_workspace_toggle_button: QPushButton | None = None
        self._workspace_external_host: QWidget | None = None
        self._continue_prompt_row: QWidget | None = None
        self._toc_draft_continue_prompt_row: QWidget | None = None
        self._toc_draft_continue_action: dict[str, Any] | None = None
        self._recoverable_request_row: QWidget | None = None
        self._recoverable_request_messages: list[dict[str, Any]] = []
        self._recoverable_request_context_payload: dict[str, Any] = {}
        self._recoverable_request_pending_user_text = ""
        self._pending_runtime_context_payload: dict[str, Any] | None = None
        self._active_trace_card: TraceProcessCard | None = None
        self._active_trace_row: QWidget | None = None
        self._active_trace_display_index: int | None = None
        self._active_trace_events: list[dict[str, Any]] = []
        self._message_tool_buttons: list[QPushButton] = []
        self._chat_layout_refresh_pending = False
        self._trace_layout_refresh_timer = QTimer(self)
        self._trace_layout_refresh_timer.setSingleShot(True)
        self._trace_layout_refresh_timer.timeout.connect(self._flush_pending_trace_layout_refresh)
        self._pending_trace_layout_row: QWidget | None = None
        self._pending_trace_layout_auto_scroll = False
        self._chat_width_refresh_generation = 0
        self._fast_visibility_transition_until = 0.0
        self._pending_scroll_target: tuple[QWidget, bool] | None = None
        self._pending_width_refresh_row: QWidget | None = None
        self._programmatic_chat_scroll_depth = 0
        self._runtime_auto_scroll_enabled = True
        self._session_load_worker: ChatSessionLoadWorker | None = None
        self._session_load_generation = 0
        self._history_restore_worker: ChatHistoryRestoreWorker | None = None
        self._history_restore_generation = 0
        self._history_delete_worker: ChatHistoryDeleteWorker | None = None
        self._history_delete_generation = 0
        self._pending_history_delete_items: dict[str, dict[str, Any]] = {}
        self._system_prompt_refresh_worker: SystemPromptRefreshWorker | None = None
        self._system_prompt_refresh_generation = 0
        self._session_restore_in_progress = False
        self._session_restore_filepath = ""
        self._draft_save_timer = QTimer(self)
        self._draft_save_timer.setSingleShot(True)
        self._draft_save_timer.setInterval(2000)
        self._draft_save_timer.timeout.connect(self._persist_chat_draft)
        self._rendered_display_start_index = 0
        self._older_messages_row: QWidget | None = None
        self._theme_signature: tuple[Any, ...] | None = None
        self._workspace_deferred_refresh_pending = False
        self._pending_request_user_text = ""
        self._session_entry_unlocked = bool(self.messages or self._display_messages)
        self._active_history_session_id = ""
        self._active_history_session_title = ""
        self._socratic_learning_unit = "page"
        self._auto_include_page_text = False
        self._web_pool: WebEnginePool | None = None
        if QWebEngineView is not None:
            self._web_pool = WebEnginePool(self, max_size=_WEBENGINE_POOL_MAX)
        self._lazy_view_activation_pending: set[int] = set()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        self.header_container = QWidget(self)
        header_row = QHBoxLayout(self.header_container)
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(10)
        layout.addWidget(self.header_container)

        header_text_layout = QVBoxLayout()
        header_text_layout.setContentsMargins(0, 0, 0, 0)
        header_text_layout.setSpacing(2)
        self.title_label = QLabel("对话区")
        self.title_label.setProperty("llm_section_title", True)
        self.title_label.setCursor(Qt.CursorShape.SizeAllCursor)
        self.title_meta_label = QLabel("窗口与边栏共享同一轮会话")
        self.title_meta_label.setProperty("llm_hint", True)
        self.title_meta_label.setWordWrap(True)
        header_text_layout.addWidget(self.title_label)
        header_text_layout.addWidget(self.title_meta_label)
        header_row.addLayout(header_text_layout, 1)

        self.mode_combo = QComboBox(self)
        self.mode_combo.setObjectName("llmConversationModeCombo")
        self.mode_combo.addItem("默认模式", "default")
        self.mode_combo.addItem("引导学习模式", "socratic")
        self.mode_combo.addItem("应试模式", "exam")
        self.mode_combo.setProperty("slicead.no_arrow_border", True)
        self.mode_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.mode_combo.setFixedHeight(24)
        self.mode_combo.setStyleSheet(
            "QComboBox::drop-down { width: 0px; border: none; background: transparent; }"
            "QComboBox::down-arrow { image: none; width: 0px; height: 0px; }"
        )
        self.mode_combo.currentIndexChanged.connect(self._on_conversation_mode_changed)
        self.mode_combo.hide()

        self.content_splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.content_splitter.setChildrenCollapsible(True)
        # Visual separator uses zero width; hit area is extended via stylesheet margins.
        self.content_splitter.setHandleWidth(0)
        layout.addWidget(self.content_splitter, 1)

        conversation_panel = QWidget(self.content_splitter)
        conversation_panel.setObjectName("llmConversationPane")
        conversation_panel.setStyleSheet("background: transparent;")
        conversation_panel.setMinimumHeight(180)
        conversation_panel.setMinimumWidth(200)
        self.conversation_panel = conversation_panel
        conversation_layout = QVBoxLayout(conversation_panel)
        conversation_layout.setContentsMargins(0, 0, 0, 0)
        conversation_layout.setSpacing(8)

        self.chat_scroll = ChatScrollArea(self)
        self.chat_scroll.setObjectName("llmChatScroll")
        self.chat_scroll.setWidgetResizable(True)
        self.chat_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.chat_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.chat_scroll.setMinimumWidth(100)
        self.chat_scroll.setStyleSheet(
            "QScrollArea#llmChatScroll { background: transparent; border: none; border-radius: 0px; }"
            "QScrollArea#llmChatScroll > QWidget > QWidget { background: transparent; }"
            "QWidget#llmChatContainer { background: transparent; }"
        )
        self.chat_scroll.viewport().setStyleSheet("background: transparent; border: none;")
        self.chat_scroll.viewport().installEventFilter(self)
        self.chat_scroll.verticalScrollBar().installEventFilter(self)
        self.chat_scroll.verticalScrollBar().valueChanged.connect(
            lambda _val: self._update_lazy_view_visibility()
        )
        self._install_chat_click_deselection()
        self.chat_container = QWidget(self.chat_scroll)
        self.chat_container.setObjectName("llmChatContainer")
        self.chat_container.setStyleSheet("background: transparent;")
        self.chat_layout = QVBoxLayout(self.chat_container)
        self.chat_layout.setContentsMargins(8, 8, 8, 8)
        self.chat_layout.setSpacing(6)
        self.chat_layout.addStretch(1)
        self.chat_scroll.setWidget(self.chat_container)
        self.chat_scroll.installEventFilter(self)
        conversation_layout.addWidget(self.chat_scroll, 1)

        self.session_launcher_card = QFrame(self)
        self.session_launcher_card.setObjectName("llmSessionLauncherCard")
        launcher_layout = QVBoxLayout(self.session_launcher_card)
        launcher_layout.setContentsMargins(12, 12, 12, 12)
        launcher_layout.setSpacing(10)
        self.session_launcher_title = QLabel("选择会话以开始")
        self.session_launcher_title.setProperty("llm_section_title", True)
        self.session_launcher_summary = QLabel("首次打开本书右侧栏时，请先创建新对话。")
        self.session_launcher_summary.setProperty("llm_hint", True)
        self.session_launcher_summary.setWordWrap(True)
        self.btn_launcher_new_round = QPushButton("创建新对话")
        self.session_launcher_title.setToolTip(self.session_launcher_summary.text())
        self.btn_launcher_new_round.setToolTip(self.session_launcher_summary.text())
        self.session_launcher_summary.hide()
        self.btn_launcher_new_round.setProperty("llm_btn_role", "secondary")
        self.btn_launcher_new_round.clicked.connect(self._on_new_round_clicked)
        self.launcher_history_list = QListWidget(self.session_launcher_card)
        self.launcher_history_list.setObjectName("llmSessionLauncherHistoryList")
        self.launcher_history_list.setUniformItemSizes(True)
        self.launcher_history_list.setLayoutMode(QListWidget.LayoutMode.Batched)
        self.launcher_history_list.setBatchSize(80)
        self.launcher_history_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.launcher_history_list.itemSelectionChanged.connect(self._on_launcher_history_selection_changed)
        self.launcher_history_list.itemDoubleClicked.connect(self._on_launcher_history_item_activated)
        self.launcher_history_list.customContextMenuRequested.connect(self._on_launcher_history_context_menu)
        self.btn_launcher_toggle_history = QPushButton("展开更多会话")
        self.btn_launcher_toggle_history.setProperty("llm_btn_role", "secondary")
        self.btn_launcher_toggle_history.clicked.connect(self._on_toggle_launcher_history_expand)
        self.btn_launcher_toggle_history.hide()
        self.btn_launcher_restore_history = QPushButton("打开已选历史会话")
        self.btn_launcher_restore_history.setProperty("llm_btn_role", "secondary")
        self.btn_launcher_restore_history.setEnabled(False)
        self.btn_launcher_restore_history.clicked.connect(self._on_launcher_restore_history_session_clicked)
        launcher_layout.addWidget(self.session_launcher_title)
        launcher_layout.addWidget(self.session_launcher_summary)
        launcher_layout.addWidget(self.btn_launcher_new_round)
        launcher_layout.addWidget(self.launcher_history_list, 1)
        launcher_layout.addWidget(self.btn_launcher_toggle_history)
        launcher_layout.addWidget(self.btn_launcher_restore_history)
        self.session_launcher_card.setVisible(False)
        conversation_layout.addWidget(self.session_launcher_card, 1)

        self.loading_dots_timer = QTimer(self)
        self.loading_dots_timer.setInterval(420)
        self.loading_dots_timer.timeout.connect(self._tick_loading_hint)

        # ── 全链路时延监测：UI 流畅度心跳 (16ms ≈ 60fps) ──
        LatencyTracker.instance().init()
        self._latency_heartbeat_timer = QTimer(self)
        self._latency_heartbeat_timer.setInterval(16)
        self._latency_heartbeat_timer.timeout.connect(_latency_heartbeat)
        self._latency_heartbeat_timer.start()

        self.workspace_panel = QWidget(self.content_splitter)
        self.workspace_panel.setObjectName("llmWorkspacePane")
        self.workspace_panel.setStyleSheet("background: transparent;")
        self.workspace_panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.workspace_panel.setMinimumWidth(280)
        self.content_splitter.insertWidget(0, self.workspace_panel)
        self.content_splitter.setStretchFactor(0, 2)
        self.content_splitter.setStretchFactor(1, 3)
        workspace_layout = QVBoxLayout(self.workspace_panel)
        workspace_layout.setContentsMargins(0, 0, 0, 0)
        workspace_layout.setSpacing(8)

        self.workspace_scroll = ChatScrollArea(self.workspace_panel)
        self.workspace_scroll.setObjectName("llmWorkspaceScroll")
        self.workspace_scroll.setWidgetResizable(True)
        self.workspace_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.workspace_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.workspace_scroll.setMinimumWidth(0)
        self.workspace_scroll.viewport().setStyleSheet("background: transparent; border: none;")
        workspace_layout.addWidget(self.workspace_scroll, 1)

        self.workspace_content = QWidget(self.workspace_scroll)
        self.workspace_content.setObjectName("llmWorkspaceContent")
        self.workspace_content.setStyleSheet("background: transparent;")
        self.workspace_content.setMinimumWidth(0)
        self.workspace_content.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.workspace_scroll.setWidget(self.workspace_content)

        workspace_content_layout = QVBoxLayout(self.workspace_content)
        workspace_content_layout.setContentsMargins(0, 0, 0, 0)
        workspace_content_layout.setSpacing(8)

        self.workspace_header_widget = QWidget(self.workspace_content)
        self.workspace_header_widget.setObjectName("llmWorkspaceHeader")
        workspace_header = QHBoxLayout(self.workspace_header_widget)
        workspace_header.setContentsMargins(0, 0, 0, 0)
        workspace_header.setSpacing(8)
        self.workspace_title_label = QLabel("功能区", self.workspace_header_widget)
        self.workspace_title_label.setProperty("llm_section_title", True)
        self.workspace_title_label.setWordWrap(True)
        workspace_header.addWidget(self.workspace_title_label)
        workspace_header.addStretch(1)
        self.btn_collapse_workspace = QPushButton("收起", self.workspace_header_widget)
        self.btn_collapse_workspace.setProperty("llm_btn_role", "ghost")
        self.btn_collapse_workspace.setToolTip("收起功能区")
        self.btn_collapse_workspace.clicked.connect(self._on_collapse_workspace_panel_clicked)
        workspace_header.addWidget(self.btn_collapse_workspace)
        workspace_content_layout.addWidget(self.workspace_header_widget)

        self.workspace_tabs_frame = QFrame(self.workspace_content)
        self.workspace_tabs_frame.setObjectName("llmWorkspaceTabsFrame")
        self.workspace_tabs_frame.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        workspace_tabs_frame_layout = QVBoxLayout(self.workspace_tabs_frame)
        workspace_tabs_frame_layout.setContentsMargins(1, 1, 1, 1)
        workspace_tabs_frame_layout.setSpacing(0)

        self.workspace_tabs = QTabWidget(self.workspace_tabs_frame)
        self.workspace_tabs.setObjectName("llmWorkspaceTabs")
        self.workspace_tabs.setMinimumWidth(0)
        self.workspace_tabs.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        workspace_tab_bar = self.workspace_tabs.tabBar()
        workspace_tab_bar.setExpanding(True)
        workspace_tab_bar.setUsesScrollButtons(False)
        workspace_tab_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        workspace_tab_bar.setElideMode(Qt.TextElideMode.ElideNone)
        workspace_tabs_frame_layout.addWidget(self.workspace_tabs, 1)
        workspace_content_layout.addWidget(self.workspace_tabs_frame, 1)

        self.session_tab = QWidget(self.workspace_tabs)
        session_layout = QVBoxLayout(self.session_tab)
        session_layout.setContentsMargins(12, 12, 12, 12)
        session_layout.setSpacing(8)

        # --- 动作确认气泡（内嵌在聊天流中）---
        self._action_confirm_row = None

        self.review_entry_label = QLabel("今日应试回忆")
        self.review_entry_label.setProperty("llm_section_title", True)
        self.lbl_review_entry_summary = QLabel("当前书还没有可直接进入闭卷回忆的候选题")
        self.lbl_review_entry_summary.setWordWrap(True)
        self.lbl_review_entry_summary.setProperty("llm_hint", True)
        self.btn_open_review_entry = QPushButton("开始应试回忆")
        self.btn_open_review_entry.setProperty("llm_btn_role", "workspace_action")
        self.btn_open_review_entry.clicked.connect(self._on_open_review_entry_clicked)
        self.lbl_review_queue_status = QLabel("当前未开始闭卷回忆")
        self.lbl_review_queue_status.setWordWrap(True)
        self.lbl_review_queue_status.setProperty("llm_hint", True)
        self.lbl_review_result_status = QLabel("本题标记：未标记")
        self.lbl_review_result_status.setWordWrap(True)
        self.lbl_review_result_status.setProperty("llm_hint", True)

        # --- review tab: 延迟构建，__init__ 只建最小占位 ---
        self.review_tab = QWidget(self.workspace_tabs)
        self._review_tab_built = False
        self._review_tab_layout = QVBoxLayout(self.review_tab)
        self._review_tab_layout.setContentsMargins(12, 12, 12, 12)
        self._review_tab_layout.setSpacing(8)
        self.review_summary_label = QLabel("应试模式主线是闭卷回忆、作答反馈和掌握度记录；外部数据与 Anki 只作为辅助联动。")
        self.review_summary_label.setProperty("llm_hint", True)
        self.review_summary_label.setWordWrap(True)
        self._review_tab_layout.addWidget(self.review_summary_label)
        self.review_tab.setToolTip(self.review_summary_label.text())
        self.review_summary_label.hide()
        # 始终需要的考纲入口（引用频繁，不可延迟）
        self.exam_entry_label = QLabel("应试档案")
        self.exam_entry_label.setProperty("llm_section_title", True)
        self.btn_open_exam_dashboard = QPushButton("打开应试工作台")
        self.btn_open_exam_dashboard.setProperty("llm_btn_role", "accent")
        self.btn_open_exam_dashboard.clicked.connect(self._on_open_exam_dashboard_clicked)
        self._review_tab_layout.addWidget(self.exam_entry_label)
        self._review_tab_layout.addWidget(self.btn_open_exam_dashboard)
        # 延迟构建的 widget 先设为 None，首次访问 review tab 时批量创建
        self.btn_edit_exam_profile = None
        self.btn_reset_exam_profile = None
        self.btn_bind_exam_workbook = None
        self.exam_quick_action_label = None
        self.btn_start_exam_practice = None
        self.btn_open_exam_mistakes = None
        self.btn_export_exam_anki = None
        self.btn_check_exam_anki = None
        self.lbl_exam_entry_status = None
        self.btn_review_result_correct = None
        self.btn_review_result_wrong = None
        self.btn_review_result_stuck = None
        self.btn_next_review_question = None
        self.review_import_label = None
        self.btn_select_review_results_csv = None
        self.lbl_review_results_csv_path = None
        self.btn_import_review_results = None
        self.lbl_review_import_status = None
        self.review_snapshot_label = None
        self.btn_refresh_review_snapshot = None
        self.lbl_review_snapshot_status = None
        self.deck_edit_label = None
        self.btn_create_anki_deck = None
        self.btn_rename_anki_deck = None
        self.btn_move_anki_cards = None
        self.lbl_deck_edit_status = None
        self.reference_materials_label = None
        self.btn_import_reference_materials = None
        self.lbl_reference_materials_status = None
        self._review_tab_layout.addStretch(1)

        self.library_tab = QWidget(self.workspace_tabs)
        library_layout = QVBoxLayout(self.library_tab)
        library_layout.setContentsMargins(12, 12, 12, 12)
        library_layout.setSpacing(8)
        self.library_summary_label = QLabel("单书规则、Anki 路径和后续扩展入口统一放在资料区。")
        self.library_summary_label.setProperty("llm_hint", True)
        self.library_summary_label.setWordWrap(True)
        library_layout.addWidget(self.library_summary_label)
        self.library_tab.setToolTip(self.library_summary_label.text())
        self.library_summary_label.hide()

        input_row = QHBoxLayout()
        input_row.setContentsMargins(0, 0, 0, 0)
        input_row.setSpacing(8)
        self.input_edit = AutoGrowChatInput()
        self.input_edit.setObjectName("llmChatInput")
        self.input_edit.setPlaceholderText("手动输入追问内容")
        self.input_edit.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.input_edit.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, True)
        self.input_edit.installEventFilter(self)
        self.input_edit.textChanged.connect(lambda: self._on_draft_text_changed(self.input_edit.text()))
        self.input_edit.returnPressed.connect(self._on_manual_question)
        self.input_edit.selectionChanged.connect(self._on_chat_selectionable_changed)
        self.input_edit.focusGained.connect(self._on_input_focus_clears_selections)

        composer_combo_style = (
            "QComboBox { padding-right: 8px; }"
            "QComboBox::drop-down { width: 0px; border: none; background: transparent; }"
            "QComboBox::down-arrow { image: none; width: 0px; height: 0px; }"
        )

        # 弹性弹出宽度的 QComboBox 基类
        from PySide6.QtGui import QFontMetrics as _FM

        class _ElasticPopupCombo(QComboBox):
            """弹出菜单按内容自适应宽度，与按钮宽度独立。"""
            def showPopup(self) -> None:
                view = self.view()
                view.setMinimumWidth(0)
                view.setMaximumWidth(16777215)
                fm = _FM(self.font())
                max_w = 0
                for i in range(self.count()):
                    w = fm.horizontalAdvance(self.itemText(i))
                    if w > max_w:
                        max_w = w
                view.setMinimumWidth(max_w + 24)
                super().showPopup()

            def hidePopup(self) -> None:
                super().hidePopup()
                self.view().setMinimumWidth(0)

        self.combo_chat_model = _ElasticPopupCombo()
        self.combo_chat_model.setProperty("llm_btn_role", "normal")
        self.combo_chat_model.setProperty("slicead.no_arrow_border", True)
        self.combo_chat_model.setProperty("slicead.no_arrow", True)
        self.combo_chat_model.setToolTip("选择对话模型")
        self.combo_chat_model.setStyleSheet(composer_combo_style)
        # 弹性文本布局：按钮宽度随内容自适应
        self.combo_chat_model.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.combo_chat_model.currentIndexChanged.connect(self._on_chat_model_changed)

        self.btn_send = QPushButton("发送")
        self.btn_send.setProperty("llm_btn_role", "send")
        self.btn_send.clicked.connect(self._on_send_primary_clicked)
        self.btn_send.setMinimumWidth(64)
        self.btn_send.setMaximumWidth(88)
        self.btn_toggle_workspace = None
        input_row.addWidget(self.input_edit, 1)

        # Agent 选择按钮（保留但隐藏，避免破坏现有引用）
        self.combo_book_agent = QComboBox()
        self.combo_book_agent.setVisible(False)
        icon_path = get_resource_path("assets/no_agent.svg")
        self.combo_book_agent.setIconSize(QSize(12, 12))
        self.combo_book_agent.addItem(QIcon(icon_path), "", "")

        self._tool_capability_mode_updating = False

        # 自定义 QComboBox：按钮只显示前2字，弹出菜单弹性宽度
        from PySide6.QtWidgets import QStyleOptionComboBox, QStylePainter, QStyle

        class _ShortCombo(_ElasticPopupCombo):
            def paintEvent(self, event: Any) -> None:
                from PySide6.QtCore import Qt as _Qt
                painter = QStylePainter(self)
                opt = QStyleOptionComboBox()
                self.initStyleOption(opt)
                opt.currentText = opt.currentText[:2]  # type: ignore[reportAttributeAccessIssue]  # 截断为2字
                opt.textAlignment = _Qt.AlignmentFlag.AlignCenter  # type: ignore[reportAttributeAccessIssue]  # 居中
                painter.drawComplexControl(QStyle.CC_ComboBox, opt)  # type: ignore[reportAttributeAccessIssue]
                painter.drawControl(QStyle.CE_ComboBoxLabel, opt)  # type: ignore[reportAttributeAccessIssue]

        self.combo_tool_capability_mode = _ShortCombo()
        self.combo_tool_capability_mode.setProperty("llm_btn_role", "normal")
        self.combo_tool_capability_mode.setProperty("slicead.no_arrow_border", True)
        self.combo_tool_capability_mode.setProperty("slicead.no_arrow", True)
        self.combo_tool_capability_mode.addItem("人工审批", "manual")
        self.combo_tool_capability_mode.addItem("只读权限", "readonly")
        self.combo_tool_capability_mode.addItem("完整权限", "full")
        self.combo_tool_capability_mode.addItem("专家模式", "expert")
        self.combo_tool_capability_mode.setToolTip(
            "控制本轮对话可见和可调用的工具范围。\n"
            "人工审批：每次写操作弹窗确认，超出预算也需确认（默认）。\n"
            "只读权限：可见写工具但禁止调用，LLM 会建议切换模式。\n"
            "完整权限：不受预算上限限制。\n"
            "专家模式：完整权限 + 强制任务拆解规划。"
        )
        # 按钮固定宽度（2个中文字）
        self.combo_tool_capability_mode.setFixedWidth(44)
        self.combo_tool_capability_mode.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.combo_tool_capability_mode.setStyleSheet(
            composer_combo_style
            + "QComboBox { padding-left: 2px; padding-right: 2px; }"
        )
        composer_combo_height = max(1, int(self.combo_chat_model.sizeHint().height() or 0))
        self.combo_chat_model.setFixedHeight(composer_combo_height)
        self.combo_tool_capability_mode.setFixedHeight(composer_combo_height)
        self._refresh_tool_capability_mode_combo()
        self.combo_tool_capability_mode.currentIndexChanged.connect(self._on_tool_capability_mode_changed)

        composer_footer = QHBoxLayout()
        composer_footer.setContentsMargins(2, 0, 2, 0)
        composer_footer.setSpacing(6)
        composer_footer.addWidget(self.combo_tool_capability_mode, 0, Qt.AlignmentFlag.AlignLeft)

        self.btn_auto_page_text = QPushButton("附页")
        self.btn_auto_page_text.setCheckable(True)
        self.btn_auto_page_text.setChecked(False)
        self.btn_auto_page_text.setProperty("llm_btn_role", "toggle")
        self.btn_auto_page_text.setFixedWidth(44)
        self.btn_auto_page_text.setToolTip("开启后，每次提问自动附带当前页面文本，无需 LLM 再调用读取工具")
        self.btn_auto_page_text.toggled.connect(self._on_auto_page_text_toggled)
        composer_footer.addWidget(self.btn_auto_page_text, 0, Qt.AlignmentFlag.AlignLeft)

        composer_footer.addStretch(1)
        composer_footer.addWidget(self.combo_chat_model, 0, Qt.AlignmentFlag.AlignRight)
        composer_footer.addWidget(self.btn_send, 0, Qt.AlignmentFlag.AlignRight)

        self.composer_card = QFrame(self)
        self.composer_card.setObjectName("llmComposerCard")
        composer_layout = QVBoxLayout(self.composer_card)
        composer_layout.setContentsMargins(10, 10, 10, 10)
        composer_layout.setSpacing(8)
        self.loading_hint = QLabel("正在思考，请稍后.")
        self.loading_hint.setProperty("llm_hint", True)
        self.loading_hint.setStyleSheet("padding: 0;")
        self.loading_hint.setVisible(False)
        composer_layout.addWidget(self.loading_hint)
        composer_layout.addLayout(input_row)
        composer_layout.addLayout(composer_footer)
        conversation_layout.addWidget(self.composer_card)

        self.btn_save_note = QPushButton("保存到知识")
        self.btn_save_note.setProperty("llm_btn_role", "accent")
        self.btn_save_note.clicked.connect(self._on_save_note_clicked)
        self.btn_show_sources = QPushButton("查看来源")
        self.btn_show_sources.setProperty("llm_btn_role", "secondary")
        self.btn_show_sources.clicked.connect(self._on_show_sources_clicked)
        self.btn_show_sources.setEnabled(False)
        self.btn_manage_book_skills = QPushButton("单书 skill")
        self.btn_manage_book_skills.setToolTip("管理单书 skill")
        self.btn_manage_book_skills.setProperty("llm_btn_role", "secondary")
        self.btn_manage_book_skills.clicked.connect(self._on_manage_book_skills_clicked)
        self.btn_manage_global_skills = QPushButton("全局 skill")
        self.btn_manage_global_skills.setToolTip("管理全局 skill")
        self.btn_manage_global_skills.setProperty("llm_btn_role", "secondary")
        self.btn_manage_global_skills.clicked.connect(self._on_manage_global_skills_clicked)
        self.btn_undo_action = QPushButton("撤回一步AI操作")
        self.btn_undo_action.setProperty("llm_btn_role", "warn")
        self.btn_undo_action.clicked.connect(self._on_undo_action_clicked)
        self.btn_end_session = QPushButton("结束会话")
        self.btn_end_session.setProperty("llm_btn_role", "ghost")
        self.btn_end_session.clicked.connect(self._on_end_session_clicked)
        self.btn_continue = QPushButton("继续思考")
        self.btn_continue.setProperty("llm_btn_role", "warn")
        self.btn_continue.clicked.connect(self._on_continue_clicked)
        self.btn_continue.setEnabled(False)
        self.btn_new_round = QPushButton("创建新对话")
        self.btn_new_round.setProperty("llm_btn_role", "workspace_action")
        self.btn_new_round.clicked.connect(self._on_new_round_clicked)

        # 会话页只保留"创建新对话 + 历史列表"，其余入口从会话页移除。
        self.btn_save_note.hide()
        self.btn_show_sources.hide()
        self.btn_end_session.hide()
        self.btn_continue.hide()
        self.btn_undo_action.hide()
        session_layout.addWidget(self.btn_new_round)
        session_layout.addWidget(SeparatorLine(self.session_tab))

        self.session_history_label = QLabel("会话历史")
        self.session_history_label.setProperty("llm_section_title", True)
        self.lbl_session_history_summary = QLabel("创建新对话后，会自动归档当前会话。")
        self.lbl_session_history_summary.setWordWrap(True)
        self.lbl_session_history_summary.setProperty("llm_hint", True)
        self.session_history_label.setToolTip(self.lbl_session_history_summary.text())
        self.btn_new_round.setToolTip(self.lbl_session_history_summary.text())
        self.lbl_session_history_summary.hide()
        self.session_history_list = QListWidget(self.session_tab)
        self.session_history_list.setObjectName("llmSessionHistoryList")
        self.session_history_list.setUniformItemSizes(True)
        self.session_history_list.setLayoutMode(QListWidget.LayoutMode.Batched)
        self.session_history_list.setBatchSize(80)
        self.session_history_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.session_history_list.itemSelectionChanged.connect(self._on_session_history_selection_changed)
        self.session_history_list.itemDoubleClicked.connect(self._on_session_history_item_activated)
        self.session_history_list.customContextMenuRequested.connect(self._on_session_history_context_menu)
        self.btn_toggle_session_history = QPushButton("展开更多会话")
        self.btn_toggle_session_history.setProperty("llm_btn_role", "secondary")
        self.btn_toggle_session_history.clicked.connect(self._on_toggle_session_history_expand)
        self.btn_toggle_session_history.hide()
        self.btn_restore_history_session = QPushButton("打开会话")
        self.btn_restore_history_session.setProperty("llm_btn_role", "workspace_action")
        self.btn_restore_history_session.clicked.connect(self._on_restore_history_session_clicked)
        self.btn_delete_history_session = QPushButton("删除会话")
        self.btn_delete_history_session.setProperty("llm_btn_role", "danger")
        self.btn_delete_history_session.clicked.connect(self._on_delete_history_session_clicked)
        history_actions = QHBoxLayout()
        history_actions.setContentsMargins(0, 0, 0, 0)
        history_actions.setSpacing(8)
        history_actions.addWidget(self.btn_restore_history_session)
        history_actions.addWidget(self.btn_delete_history_session)
        session_layout.addWidget(self.session_history_label)
        session_layout.addWidget(self.lbl_session_history_summary)
        session_layout.addWidget(self.session_history_list, 1)
        session_layout.addWidget(self.btn_toggle_session_history)
        self.btn_restore_history_session.hide()
        self.btn_delete_history_session.hide()
        session_layout.addLayout(history_actions)

        # --- library tab: 延迟构建 ---
        self._library_tab_built = False
        self._library_tab_layout = library_layout
        self.library_tools_label = None
        self.vector_binding_label = None
        self.btn_bind_vector_library = None
        self.lbl_vector_binding_status = None
        self.related_books_label = None
        self.lbl_related_books_summary = None
        self.btn_manage_related_books = None
        self.agent_label = None
        self.btn_manage_knowledge_bases = None
        library_layout.addStretch(1)

        # === MCP 客户端标签页（延迟构建，精简版）===
        self.mcp_tab = QWidget(self.workspace_tabs)
        self._mcp_tab_built = False
        self._mcp_dialog: Any = None
        self._mcp_reconnecting: bool = False    # 防止并发重连
        self._mcp_tab_layout = QVBoxLayout(self.mcp_tab)
        self._mcp_tab_layout.setContentsMargins(12, 12, 12, 12)
        self._mcp_tab_layout.setSpacing(10)
        self._mcp_tab_layout.addStretch(1)

        self.workspace_tabs.addTab(self.session_tab, "会话")
        self.workspace_tabs.addTab(self.library_tab, "资料")
        self.workspace_tabs.addTab(self.review_tab, "应试")
        self.workspace_tabs.addTab(self.mcp_tab, "MCP")
        self.workspace_tabs.setCurrentWidget(self.session_tab)
        self.workspace_tabs.currentChanged.connect(self._on_workspace_tab_changed)
        self._sync_panel_header_heights()
        self._configure_workspace_overflow_guards()

        self.chat_scroll.verticalScrollBar().valueChanged.connect(self._on_chat_scroll_changed)

        self._update_reference_materials_status_label()
        self._initialize_conversation_mode()
        self._apply_conversation_mode_to_ui()
        self._normalize_active_review_queue_state()
        self._update_review_snapshot_status_label()
        self._load_persisted_review_results_csv_path()
        self._refresh_review_entry_state()
        self._refresh_exam_entry_state()
        self.combo_chat_model.addItem("Loading...", str(getattr(self.chat_state, "selected_chat_model", "") or "main"))
        self.combo_book_agent.addItem("Loading...", "")
        self._sync_chat_state()

        self._apply_runtime_theme_styles()
        self._apply_presentation_layout()
        self._apply_workspace_panel_visibility(initial=True)
        self._apply_session_entry_gate(sync_workspace=True)
        self._refresh_send_button_state()
        self._refresh_related_books_state()
        
        self._request_deferred_state_refresh()

    def _request_deferred_state_refresh(self):
        self._workspace_deferred_refresh_pending = True
        if not hasattr(self, "_state_refresh_timer"):
            self._state_refresh_timer = QTimer(self)
            self._state_refresh_timer.setSingleShot(True)
            self._state_refresh_timer.setInterval(10)
            self._state_refresh_timer.timeout.connect(self._deferred_state_refresh)
        self._state_refresh_timer.start()

    def _deferred_state_refresh(self):
        self._workspace_deferred_refresh_pending = False
        self._load_persisted_review_results_csv_path()
        QTimer.singleShot(0, self._refresh_chat_models)
        QTimer.singleShot(0, self._refresh_agents)
        QTimer.singleShot(20, self._deferred_workspace_state_refresh)

    def _deferred_workspace_state_refresh(self):
        self._refresh_review_entry_state()
        self._refresh_exam_entry_state()
        if not self._session_restore_in_progress:
            self._request_session_history_refresh_async()
        self._refresh_vector_binding_state()
        self._refresh_related_books_state()
        self._sync_chat_state()
        self._apply_session_entry_gate(sync_workspace=False)

    def _sync_panel_header_heights(self):
        headers = [
            getattr(self, "header_container", None),
            getattr(self, "workspace_header_widget", None),
        ]
        valid_headers = [widget for widget in headers if isinstance(widget, QWidget)]
        if len(valid_headers) < 2:
            return
        target_height = max(42, *(int(widget.sizeHint().height() or 0) for widget in valid_headers))
        for widget in valid_headers:
            widget.setFixedHeight(target_height)
            widget.updateGeometry()

    def _configure_workspace_overflow_guards(self):
        for label in self.workspace_panel.findChildren(QLabel):
            label.setMinimumWidth(0)
            label.setWordWrap(True)
            label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        for button in self.workspace_panel.findChildren(QPushButton):
            button.setMinimumWidth(0)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            if button is getattr(self, "btn_collapse_workspace", None):
                button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            else:
                button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for combo in self.workspace_panel.findChildren(QComboBox):
            combo.setMinimumWidth(0)
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for line_edit in self.workspace_panel.findChildren(QLineEdit):
            line_edit.setMinimumWidth(0)
            line_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for list_widget in self.workspace_panel.findChildren(QListWidget):
            list_widget.setMinimumWidth(0)
            list_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)

    def _workspace_panel_is_in_splitter(self) -> bool:
        splitter = getattr(self, "content_splitter", None)
        workspace_panel = getattr(self, "workspace_panel", None)
        return isinstance(splitter, QSplitter) and isinstance(workspace_panel, QWidget) and splitter.indexOf(workspace_panel) >= 0

    def _remove_workspace_from_parent_layout(self):
        parent = self.workspace_panel.parentWidget()
        if parent is None:
            return
        parent_layout = parent.layout()
        if parent_layout is not None:
            try:
                parent_layout.removeWidget(self.workspace_panel)
            except Exception:
                pass

    def mount_workspace_panel(self, host: QWidget | None):
        if not isinstance(host, QWidget):
            return
        if self.workspace_panel.parentWidget() is host:
            self._workspace_external_host = host
            self.workspace_panel.setVisible(bool(self._workspace_panel_expanded and self._session_entry_unlocked))
            return
        self._remove_workspace_from_parent_layout()
        self.workspace_panel.hide()
        self.workspace_panel.setParent(host)
        host_layout = host.layout()
        if host_layout is not None and host_layout.indexOf(self.workspace_panel) < 0:
            host_layout.addWidget(self.workspace_panel)
        self._workspace_external_host = host
        self.content_splitter.setSizes(self._splitter_default_sizes())
        self.workspace_panel.setVisible(bool(self._workspace_panel_expanded and self._session_entry_unlocked))

    def restore_workspace_panel_to_splitter(self):
        if self._workspace_panel_is_in_splitter():
            self._workspace_external_host = None
            self.workspace_panel.setVisible(bool(self._workspace_panel_expanded and self._session_entry_unlocked))
            return
        self._remove_workspace_from_parent_layout()
        self.workspace_panel.hide()
        self.workspace_panel.setParent(self.content_splitter)
        self.content_splitter.insertWidget(0, self.workspace_panel)
        self.content_splitter.setStretchFactor(0, 2)
        self.content_splitter.setStretchFactor(1, 3)
        self._workspace_external_host = None
        self.content_splitter.setSizes(self._splitter_default_sizes())
        self.workspace_panel.setVisible(bool(self._workspace_panel_expanded and self._session_entry_unlocked))

    def _apply_presentation_layout(self):
        is_sidebar_mode = self._presentation_mode == "sidebar"
        self.content_splitter.setOrientation(Qt.Orientation.Horizontal)
        self.header_container.setVisible(not is_sidebar_mode)
        workspace_header = getattr(self, "workspace_header_widget", None)
        if isinstance(workspace_header, QWidget):
            workspace_header.setVisible(not is_sidebar_mode)
        if is_sidebar_mode:
            self.title_label.setText("边栏会话")
            self.title_meta_label.setText("功能区会从左侧独立展开，且不会压缩输入区。")
            self.content_splitter.setSizes(self._splitter_default_sizes())
        else:
            self.title_label.setText("对话区")
            self.title_meta_label.setText("窗口与边栏共享同一轮会话")
            self.content_splitter.setSizes(self._splitter_default_sizes())
        self._sync_panel_header_heights()
        QTimer.singleShot(0, self._refresh_chat_bubble_widths)

    def _splitter_default_sizes(self) -> list[int]:
        if self._presentation_mode == "sidebar":
            chat_width = max(360, int(getattr(self, "_sidebar_chat_width_hint", 440) or 440))
            if not self._workspace_panel_is_in_splitter():
                return [chat_width]
            workspace_width = 340
            if not self._workspace_panel_expanded:
                return [0, chat_width]
            return [workspace_width, chat_width]
        return [360, 760]

    def _apply_sidebar_chat_width_lock(self, expanded: bool):
        _ = expanded
        if self._presentation_mode != "sidebar":
            self.conversation_panel.setMinimumWidth(200)
            self.conversation_panel.setMaximumWidth(16777215)
            return

        self.conversation_panel.setMinimumWidth(200)
        self.conversation_panel.setMaximumWidth(16777215)

    def _reapply_sidebar_splitter_sizes(self):
        if self._presentation_mode != "sidebar":
            return
        if not self._workspace_panel_is_in_splitter():
            return
        try:
            self.content_splitter.setSizes(self._splitter_default_sizes())
        except Exception:
            return

    def _capture_sidebar_chat_width_hint(self):
        if self._presentation_mode != "sidebar":
            return
        if self._workspace_panel_expanded:
            return
        chat_width = int(getattr(self.conversation_panel, "width", lambda: 0)() or 0)
        if chat_width > 0:
            previous_width = int(getattr(self, "_sidebar_chat_width_hint", 0) or 0)
            next_width = max(360, chat_width)
            if previous_width > 0 and abs(next_width - previous_width) <= SIDEBAR_WIDTH_JITTER_TOLERANCE:
                return
            self._sidebar_chat_width_hint = next_width

    def _current_sidebar_dock_width_hint(self) -> int:
        base_chat_width = max(360, int(getattr(self, "_sidebar_chat_width_hint", 440) or 440))
        return base_chat_width

    def _emit_sidebar_dock_width_hint(self):
        if self._presentation_mode != "sidebar":
            return
        self.sidebarDockWidthHintChanged.emit(int(self._current_sidebar_dock_width_hint()))

    def _load_settings_panel_open_state(self) -> bool:
        repository = getattr(self.service, "repository", None)
        get_style_settings = getattr(repository, "get_style_settings", None)
        if not callable(get_style_settings):
            return False
        try:
            style_settings = get_style_settings()
        except Exception:
            return False
        return bool(getattr(style_settings, "ai_chat_settings_panel_open", False))

    def _persist_settings_panel_open_state(self):
        target = bool(self._workspace_panel_expanded)
        self._pending_workspace_panel_open_state = target
        if target == bool(getattr(self, "_persisted_workspace_panel_expanded", False)):
            return
        if bool(getattr(self, "_workspace_panel_open_state_save_pending", False)):
            return
        self._workspace_panel_open_state_save_pending = True
        QTimer.singleShot(200, self._flush_settings_panel_open_state)

    def _flush_settings_panel_open_state(self):
        self._workspace_panel_open_state_save_pending = False
        target = bool(getattr(self, "_pending_workspace_panel_open_state", self._workspace_panel_expanded))
        if target == bool(getattr(self, "_persisted_workspace_panel_expanded", False)):
            return
        repository = getattr(self.service, "repository", None)
        get_style_settings = getattr(repository, "get_style_settings", None)
        save_style_settings = getattr(repository, "save_style_settings", None)
        if (not callable(get_style_settings)) or (not callable(save_style_settings)):
            return
        try:
            style_settings = get_style_settings()
            if bool(getattr(style_settings, "ai_chat_settings_panel_open", False)) == target:
                self._persisted_workspace_panel_expanded = target
                return
            setattr(style_settings, "ai_chat_settings_panel_open", target)
            save_style_settings(style_settings)
        except Exception:
            return
        self._persisted_workspace_panel_expanded = target

    def _apply_workspace_panel_visibility(self, *, initial: bool = False):
        started_at = time.perf_counter()
        visible = bool(self._workspace_panel_expanded and self._session_entry_unlocked)
        previous_visible = bool(getattr(self, "_workspace_panel_visible", False))
        visibility_changed = visible != previous_visible
        if visibility_changed:
            # 关键：先 setSizes 预设目标尺寸，再 setVisible。
            # 若反过来，setVisible 触发 splitter 自动重分配（用默认比例），setSizes 再纠正，
            # 两次布局导致一帧跳变（抖动）。
            self.setUpdatesEnabled(False)
            self._apply_sidebar_chat_width_lock(visible)
            self._reapply_sidebar_splitter_sizes()
            self.workspace_panel.setVisible(visible)
            self._workspace_panel_visible = visible
            self.content_splitter.updateGeometry()
            self.updateGeometry()
            self.setUpdatesEnabled(True)
        elif bool(self.workspace_panel.isVisible()) != visible:
            self.workspace_panel.setVisible(visible)
            self._workspace_panel_visible = visible
        self._update_workspace_toggle_button()
        collapse_btn = getattr(self, "btn_collapse_workspace", None)
        if isinstance(collapse_btn, QPushButton):
            collapse_btn.setVisible(bool(visible and self._presentation_mode != "sidebar"))
            collapse_btn.setEnabled(bool(self._session_entry_unlocked))
        if not initial:
            self._persist_settings_panel_open_state()
        if visibility_changed:
            self.workspacePanelExpandedChanged.emit(bool(visible))
            self._emit_sidebar_dock_width_hint()
        # review tab 未构建时 _refresh_exam_entry_state 会白跑（getattr 全部 None），跳过
        if (visibility_changed or not initial) and self._review_tab_built:
            self._refresh_exam_entry_state()
        self._log_chat_ui_operation_if_slow(
            "apply_workspace_panel_visibility",
            started_at,
            threshold_ms=50,
            extra={
                "visible": bool(visible),
                "visibility_changed": bool(visibility_changed),
                "initial": bool(initial),
            },
        )

    def bind_external_workspace_toggle_button(self, button: QPushButton | None):
        self._external_workspace_toggle_button = button if isinstance(button, QPushButton) else None
        self._update_workspace_toggle_button()

    def _render_toggle_svg_icon(self, svg_markup: str, color_hex: str, size: int = 16) -> QIcon:
        color = str(color_hex or "#d1d5db").strip() or "#d1d5db"
        normalized_svg = re.sub(r'fill="[^"]*"', f'fill="{color}"', svg_markup)
        normalized_svg = re.sub(r'stroke="[^"]*"', f'stroke="{color}"', normalized_svg)
        if "fill=" not in normalized_svg:
            normalized_svg = normalized_svg.replace("<path ", f'<path fill="{color}" ', 1)

        renderer = QSvgRenderer(bytearray(normalized_svg, "utf-8"))
        scale = 3
        image = QImage(size * scale, size * scale, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)

        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.scale(scale, scale)
        renderer.render(painter, QRectF(0.0, 0.0, float(size), float(size)))
        painter.end()
        pix = QPixmap.fromImage(image)
        pix.setDevicePixelRatio(scale)
        return QIcon(pix)

    def _workspace_toggle_icon_color(self, expanded: bool) -> str:
        tokens = getattr(self, "_dialog_theme_tokens", {}) or {}
        if expanded:
            return str(tokens.get("accent", "#4f86f7") or "#4f86f7")
        return "#9ca3af"

    def _apply_workspace_toggle_button_state(self, button: QPushButton | None, *, expanded: bool, enabled: bool):
        if not isinstance(button, QPushButton):
            return
        button.setText("")
        button.setIcon(self._render_toggle_svg_icon(self._WORKSPACE_TOGGLE_ICON_SVG, self._workspace_toggle_icon_color(expanded)))
        button.setIconSize(QSize(16, 16))
        button.setProperty("llm_btn_role", "icon_toggle")
        button.setToolTip("收起功能区" if expanded else "展开功能区")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setMinimumSize(28, 24)
        button.setMaximumHeight(24)
        button.setEnabled(bool(enabled))
        if expanded:
            accent = ThemeEngine.sanitize_user_color(ThemeEngine.get_runtime_accent_color(self), "#4f86f7")
            accent_soft = ThemeEngine._rgba(accent, 0.14)
            accent_border = ThemeEngine._rgba(accent, 0.45)
            button.setStyleSheet(
                f"QPushButton {{ background: {accent_soft}; border: 1px solid {accent_border}; border-radius: 8px; padding: 0; }}"
                f"QPushButton:hover {{ border: 1px solid {accent_border}; }}"
            )
        else:
            button.setStyleSheet("")
        button.update()

    def _update_workspace_toggle_button(self):
        expanded = bool(self._workspace_panel_expanded and self._session_entry_unlocked)
        enabled = bool(self._session_entry_unlocked)
        self._apply_workspace_toggle_button_state(getattr(self, "btn_toggle_workspace", None), expanded=expanded, enabled=enabled)
        self._apply_workspace_toggle_button_state(getattr(self, "_external_workspace_toggle_button", None), expanded=expanded, enabled=enabled)

    def _on_toggle_workspace_panel_clicked(self):
        if not self._session_entry_unlocked:
            return
        if not self._workspace_panel_expanded:
            self._capture_sidebar_chat_width_hint()
        self._workspace_panel_expanded = not self._workspace_panel_expanded
        if self._workspace_panel_expanded and isinstance(getattr(self, "workspace_tabs", None), QTabWidget):
            self.workspace_tabs.setCurrentWidget(self.session_tab)
        self._apply_workspace_panel_visibility()

    def _on_workspace_tab_changed(self, index: int) -> None:
        tab_widget = self.workspace_tabs.widget(index) if hasattr(self, "workspace_tabs") else None
        if tab_widget is self.library_tab:
            self._ensure_library_tab_built()
        elif tab_widget is self.review_tab:
            self._ensure_review_tab_built()
        elif tab_widget is self.mcp_tab:
            self._ensure_mcp_tab_built()

    # ── MCP 客户端标签页（精简版）─────────────────────────────

    def _ensure_mcp_tab_built(self) -> None:
        """首次切换到 MCP 标签页时构建 UI。"""
        if self._mcp_tab_built:
            return
        self._mcp_tab_built = True

        _clear_layout(self._mcp_tab_layout)
        layout = self._mcp_tab_layout

        title = QLabel("MCP 客户端")
        title.setProperty("llm_section_title", True)
        layout.addWidget(title)

        self.btn_mcp_config = QPushButton("配置 MCP")
        self.btn_mcp_config.setToolTip("打开 MCP 服务器配置窗口")
        self.btn_mcp_config.clicked.connect(self._on_open_mcp_dialog)
        layout.addWidget(self.btn_mcp_config)

        layout.addStretch(1)

    def _resolve_mcp_client(self):
        """从 LlmService 获取 MCPClientThread 实例。"""
        try:
            llm_service = getattr(self, 'service', None)
            if llm_service is not None:
                return getattr(llm_service, 'mcp_client', None)
        except Exception:
            pass
        return None

    def _on_open_mcp_dialog(self) -> None:
        """打开 MCP 配置对话框（非模态）。"""
        if self._mcp_dialog is not None:
            try:
                self._mcp_dialog.raise_()
                self._mcp_dialog.activateWindow()
            except Exception:
                self._mcp_dialog = None
            else:
                return

        # 如果 MCP 尚未初始化，先触发懒加载（确保对话框能看到连接状态）
        self._ensure_mcp_running()
        mcp = self._resolve_mcp_client()
        self._mcp_dialog = McpConfigDialog(
            parent=self,
            mcp_client=mcp,
            on_saved=lambda: self._on_mcp_config_saved(),
        )
        self._mcp_dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._mcp_dialog.destroyed.connect(lambda: setattr(self, '_mcp_dialog', None))
        self._mcp_dialog.show()

    def _on_mcp_config_saved(self) -> None:
        """配置保存后的回调：异步触发重连，完成后通过信号刷新状态。

        使用 _mcp_reconnecting 标志防止并发重连（快速连续切换启用/停用时）。
        """
        if self._mcp_reconnecting:
            return  # 上一次重连仍在进行中
        self._mcp_reconnecting = True

        self._ensure_mcp_running()
        mcp = self._resolve_mcp_client()
        if mcp is None:
            self._mcp_reconnecting = False
            return

        import threading
        _mcp_reconnect_done = self._mcp_reconnect_done_signal

        def _reconnect():
            ok, err = False, ""
            try:
                mcp.stop()
            except Exception as exc:
                import logging
                logging.getLogger(__name__).warning(
                    "MCP 停止失败（将继续尝试启动）: %s", exc
                )
            try:
                mcp.start()
                ok = True
            except Exception as exc:
                err = str(exc)
                import logging
                logging.getLogger(__name__).warning(
                    "MCP 重连失败: %s", exc
                )
            try:
                _mcp_reconnect_done.emit(ok, err)
            except Exception:
                pass

        t = threading.Thread(target=_reconnect, daemon=True, name="mcp-reconnect")
        t.start()
        # 不阻塞主线程 — 完成后由 _on_mcp_reconnect_done 处理结果

    def _on_mcp_reconnect_done(self, success: bool, error_message: str) -> None:
        """MCP 重连完成（在主线程中执行）。更新配置窗口状态。"""
        self._mcp_reconnecting = False

        if success:
            mcp = self._resolve_mcp_client()
            if mcp is not None:
                servers = mcp.get_connected_servers()
                import logging
                logging.getLogger(__name__).info(
                    "MCP 重连完成: %d 个服务器已连接", len(servers)
                )
        else:
            import logging
            logging.getLogger(__name__).warning(
                "MCP 重连失败: %s", error_message
            )

        # 刷新已打开的配置对话框的状态
        dlg = getattr(self, '_mcp_dialog', None)
        if dlg is not None:
            try:
                dlg._update_status_label()
            except Exception:
                pass
    def _ensure_mcp_running(self) -> None:
        """确保 MCP 客户端已初始化（触发懒加载）。"""
        try:
            llm_service = getattr(self, 'service', None)
            if llm_service is not None:
                init_fn = getattr(llm_service, '_ensure_mcp_initialized', None)
                if init_fn is not None:
                    init_fn()
        except Exception:
            pass

    # ──

    def _on_collapse_workspace_panel_clicked(self):
        if not self._workspace_panel_expanded:
            return
        self._workspace_panel_expanded = False
        self._apply_workspace_panel_visibility()

    def _ensure_app_event_filter_installed(self):
        if self._app is None or self._app_event_filter_installed:
            return
        try:
            self._app.installEventFilter(self)
            self._app_event_filter_installed = True
        except Exception:
            self._app_event_filter_installed = False

    def _remove_app_event_filter(self):
        if self._app is None or not self._app_event_filter_installed:
            return
        try:
            self._app.removeEventFilter(self)
        except Exception:
            pass
        self._app_event_filter_installed = False

    def set_host_window(self, host_window: QWidget | None):
        self._host_window = host_window if isinstance(host_window, QWidget) else self.parentWidget()

    def set_presentation_mode(self, mode: str):
        clean_mode = str(mode or "dialog").strip().lower()
        if clean_mode not in {"dialog", "sidebar"}:
            clean_mode = "dialog"
        self._presentation_mode = clean_mode
        self._apply_presentation_layout()
        self._apply_workspace_panel_visibility(initial=True)
        self._apply_session_entry_gate(sync_workspace=True)
        self._apply_runtime_theme_styles()
        try:
            self.title_label.setCursor(
                Qt.CursorShape.SizeAllCursor if clean_mode == "dialog" else Qt.CursorShape.ArrowCursor
            )
        except Exception:
            pass

    def current_presentation_mode(self) -> str:
        return self._presentation_mode

    def _has_active_conversation_content(self) -> bool:
        if any(isinstance(item, dict) for item in self._display_messages):
            return True
        for item in self.messages:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role", "") or "").strip().lower()
            if role != "system":
                return True
        return False

    def _selected_launcher_history_session_id(self) -> str:
        current_item = self.launcher_history_list.currentItem()
        if current_item is None:
            return ""
        return str(current_item.data(Qt.ItemDataRole.UserRole) or "").strip()

    def _on_launcher_history_selection_changed(self):
        selected_id = self._selected_launcher_history_session_id()
        delete_running = self._history_delete_worker is not None
        self.btn_launcher_restore_history.setEnabled(bool(selected_id) and (not self._is_loading) and (not delete_running))

    def _on_launcher_history_item_activated(self, _item: QListWidgetItem):
        self._on_launcher_restore_history_session_clicked()

    def _on_launcher_history_context_menu(self, pos):
        self._show_history_context_menu(self.launcher_history_list, pos)

    def _on_launcher_restore_history_session_clicked(self):
        self._restore_history_session_by_id(self._selected_launcher_history_session_id())

    def _on_toggle_session_history_expand(self):
        """展开/收起会话页的历史会话列表。"""
        self._session_history_expanded = not self._session_history_expanded
        self._session_history_render_signature = None
        self._apply_session_history_items(self._session_history_items_snapshot())

    def _on_toggle_launcher_history_expand(self):
        """展开/收起启动器的历史会话列表。"""
        self._launcher_history_expanded = not self._launcher_history_expanded
        self._session_history_render_signature = None
        self._apply_session_history_items(self._session_history_items_snapshot())

    def _lock_session_entry(self):
        self.begin_fast_visibility_transition()
        self._session_entry_unlocked = False
        self._workspace_panel_expanded = False
        self._apply_session_entry_gate(sync_workspace=True)

    def _unlock_session_entry(self):
        self.begin_fast_visibility_transition()
        self._session_entry_unlocked = True
        self._workspace_panel_expanded = False
        self._apply_session_entry_gate(sync_workspace=True)

    def _apply_session_entry_gate(self, *, sync_workspace: bool = False):
        started_at = time.perf_counter()
        is_sidebar = self._presentation_mode == "sidebar"
        show_launcher = is_sidebar and (not self._session_entry_unlocked)

        launcher_explicit_visible = not bool(self.session_launcher_card.isHidden())
        chat_explicit_visible = not bool(self.chat_scroll.isHidden())
        composer_explicit_visible = not bool(self.composer_card.isHidden())
        if launcher_explicit_visible != show_launcher:
            self.session_launcher_card.setVisible(show_launcher)
        if chat_explicit_visible == show_launcher:
            self.chat_scroll.setVisible(not show_launcher)
        if composer_explicit_visible == show_launcher:
            self.composer_card.setVisible(not show_launcher)

        if show_launcher:
            self._workspace_panel_expanded = False
        if sync_workspace:
            self._apply_workspace_panel_visibility(initial=True)

        if show_launcher:
            if self._history_item_by_id:
                self.session_launcher_summary.setText("请选择历史会话，或创建新对话后再进入输入区。")
            else:
                self.session_launcher_summary.setText("首次打开本书右侧栏时，请先创建新对话。")
            self.session_launcher_title.setToolTip(self.session_launcher_summary.text())
            self.btn_launcher_new_round.setToolTip(self.session_launcher_summary.text())

        self._on_launcher_history_selection_changed()
        self._queue_chat_width_refresh()
        self._log_chat_ui_operation_if_slow(
            "apply_session_entry_gate",
            started_at,
            threshold_ms=50,
            extra={
                "show_launcher": bool(show_launcher),
                "sync_workspace": bool(sync_workspace),
                "sidebar": bool(is_sidebar),
            },
        )

    def is_workspace_panel_expanded(self) -> bool:
        return bool(self._workspace_panel_expanded)

    def sidebar_dock_width_hint(self) -> int:
        return int(self._current_sidebar_dock_width_hint())

    def current_conversation_mode(self) -> str:
        return _normalize_conversation_mode_value(getattr(self.chat_state, "conversation_mode", "default"))

    def _set_context_conversation_mode(self, mode: str):
        clean_mode = _normalize_conversation_mode_value(mode)
        if not isinstance(self.context_payload, dict):
            self.context_payload = {}
        self.context_payload["conversation_mode"] = clean_mode

    def _initialize_conversation_mode(self):
        current_mode = self.current_conversation_mode()
        if current_mode != "default":
            self._set_context_conversation_mode(current_mode)
            return
        if isinstance(self.context_payload, dict):
            payload_mode = str(self.context_payload.get("conversation_mode", "") or "").strip()
            if payload_mode:
                clean_payload_mode = _normalize_conversation_mode_value(payload_mode)
                if clean_payload_mode != "default":
                    self.chat_state.conversation_mode = clean_payload_mode
                    self._set_context_conversation_mode(clean_payload_mode)
                    return
        repository = getattr(self.service, "repository", None)
        get_settings = getattr(repository, "get_llm_settings", None)
        if not callable(get_settings):
            return
        try:
            llm_settings = get_settings()
        except Exception:
            return
        preferred_mode = str(getattr(llm_settings, "conversation_default_mode", "default") or "default").strip().lower()
        preferred_mode = _normalize_conversation_mode_value(preferred_mode)
        if preferred_mode not in {"default", "socratic", "exam"}:
            preferred_mode = "default"
        self.chat_state.conversation_mode = preferred_mode
        self._set_context_conversation_mode(preferred_mode)

    def _apply_conversation_mode_to_ui(self):
        target_mode = self.current_conversation_mode()
        self._conversation_mode_updating = True
        try:
            index = self.mode_combo.findData(target_mode)
            self.mode_combo.setCurrentIndex(index if index >= 0 else 0)
        finally:
            self._conversation_mode_updating = False

    def _persist_conversation_mode_preference(self, mode: str):
        repository = getattr(self.service, "repository", None)
        get_settings = getattr(repository, "get_llm_settings", None)
        save_settings = getattr(repository, "save_llm_settings", None)
        if (not callable(get_settings)) or (not callable(save_settings)):
            return
        try:
            llm_settings = get_settings()
            setattr(llm_settings, "conversation_default_mode", str(mode or "default"))
            save_settings(llm_settings)
        except Exception:
            return

    def _set_conversation_mode(self, mode: str, *, persist_default: bool = False, rebuild_prompt: bool = False):
        clean_mode = _normalize_conversation_mode_value(mode)
        if clean_mode == self.current_conversation_mode():
            if clean_mode != "exam":
                self._stop_exam_overview_worker()
                self._clear_exam_runtime_artifacts(sync_state=False)
            self._set_context_conversation_mode(clean_mode)
            self._apply_conversation_mode_to_ui()
            self._sync_chat_state()
            return
        if clean_mode != "exam":
            self._stop_exam_overview_worker()
            self._clear_exam_runtime_artifacts(sync_state=False)
        self.chat_state.conversation_mode = clean_mode
        self._set_context_conversation_mode(clean_mode)
        self._apply_conversation_mode_to_ui()
        if clean_mode == "exam":
            QTimer.singleShot(0, lambda: self._refresh_review_entry_state(rebuild_if_empty=False))
        else:
            self._update_review_queue_controls()
        if persist_default:
            self._persist_conversation_mode_preference(clean_mode)
        self._sync_chat_state()
        self.conversationModeChanged.emit(clean_mode)
        if rebuild_prompt and self.messages:
            pending_text = str(self.input_edit.text().strip())
            self._refresh_current_page_context(sync_state=False)
            self.context_payload = self._build_light_runtime_context_payload(pending_user_text=pending_text)
            self._sync_chat_state()
            self._request_system_prompt_refresh_from_context(pending_user_text=pending_text)

    def _conversation_mode_display_name(self, mode: str) -> str:
        clean_mode = _normalize_conversation_mode_value(mode)
        labels = {
            "default": "默认模式",
            "socratic": "引导学习模式",
            "exam": "应试模式",
        }
        return labels.get(clean_mode, "默认模式")

    def _confirm_history_mode_switch(self, target_mode: str, has_active_content: bool) -> bool:
        if not has_active_content:
            return True
        target_label = self._conversation_mode_display_name(target_mode)
        if self._active_history_session_id:
            prompt = f"当前会话来自历史记录。切换到{target_label}后将自动新建会话并归档当前内容，是否继续？"
        else:
            prompt = f"当前处于会话中。切换到{target_label}后将自动新建会话并归档当前内容，是否继续？"
        reply = QMessageBox.question(
            self,
            "切换模式",
            prompt,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _select_exam_workspace_tab(self):
        tabs = getattr(self, "workspace_tabs", None)
        review_tab = getattr(self, "review_tab", None)
        if isinstance(tabs, QTabWidget) and isinstance(review_tab, QWidget):
            tabs.setCurrentWidget(review_tab)
        if bool(getattr(self, "_session_entry_unlocked", False)):
            self._workspace_panel_expanded = True
            self._apply_workspace_panel_visibility()

    def _select_default_workspace_tab(self):
        tabs = getattr(self, "workspace_tabs", None)
        session_tab = getattr(self, "session_tab", None)
        review_tab = getattr(self, "review_tab", None)
        if not (isinstance(tabs, QTabWidget) and isinstance(session_tab, QWidget)):
            return
        if isinstance(review_tab, QWidget) and tabs.currentWidget() is review_tab:
            tabs.setCurrentWidget(session_tab)

    @staticmethod
    def _is_exam_status_message(item: dict[str, Any]) -> bool:
        if not isinstance(item, dict):
            return False
        content = str(item.get("content", "") or "")
        return "slicead:exam_session_overview" in content

    def _refresh_latest_explanation_from_messages(self):
        self._latest_explanation = ""
        for item in reversed(self.messages):
            if not isinstance(item, dict):
                continue
            if str(item.get("role", "") or "").strip() == "assistant":
                self._latest_explanation = _strip_mermaid_code_blocks(str(item.get("content", "") or ""))
                break

    def _rerender_current_display_messages(self, *, initial_rows: int | None = CHAT_INITIAL_RESTORE_ROWS):
        started_at = time.perf_counter()
        self._clear_chat_messages()
        rows = list(self._display_messages)
        if initial_rows is None or initial_rows <= 0:
            start_index = 0
        else:
            start_index = max(0, len(rows) - int(initial_rows))
        self._rendered_display_start_index = start_index
        self._ensure_older_messages_button()
        linked_question = ""
        for item in rows[start_index:]:
            linked_question = self._append_display_message_row(item, linked_question=linked_question, insert_at=None)
        self._queue_chat_width_refresh()
        self._log_chat_ui_operation_if_slow(
            "rerender_current_display_messages",
            started_at,
            threshold_ms=120,
            extra={"rendered_count": max(0, len(rows) - start_index), "total_display_count": len(rows)},
        )

    def _clear_exam_runtime_artifacts(self, *, sync_state: bool = True, rerender: bool = True):
        self._clear_exam_session_context(sync_state=False)
        self._reset_review_anki_snapshot(sync_state=False)
        self._active_review_queue = []
        self._active_review_queue_index = 0
        self._active_review_queue_book = ""
        self._review_item_results = {}
        self._review_question_candidates = []
        before_messages = len(self.messages)
        before_display_messages = len(self._display_messages)
        self.messages = [
            dict(item)
            for item in self.messages
            if isinstance(item, dict) and not self._is_exam_status_message(item)
        ]
        self._display_messages = [
            dict(item)
            for item in self._display_messages
            if isinstance(item, dict) and not self._is_exam_status_message(item)
        ]
        removed_messages = before_messages != len(self.messages) or before_display_messages != len(self._display_messages)
        if removed_messages:
            self._refresh_latest_explanation_from_messages()
            if rerender:
                self._rerender_current_display_messages()
        self._select_default_workspace_tab()
        if hasattr(self, "lbl_review_entry_summary"):
            self._update_review_queue_controls()
            self._active_review_queue_book = ""
        if sync_state:
            self._sync_chat_state()

    def _exam_mode_app(self):
        host = self._host_window if isinstance(self._host_window, QWidget) else self.parent()
        app = getattr(host, "app", None)
        if app is None:
            window_fn = getattr(host, "window", None)
            window = window_fn() if callable(window_fn) else None
            app = getattr(window, "app", None)
        return app

    def _exam_mode_book_id(self, filepath: str, bridge=None) -> str:
        clean_path = str(filepath or "").strip()
        if not clean_path:
            return ""
        book_id_fn = getattr(bridge, "_book_id_for_path", None)
        if callable(book_id_fn):
            try:
                return str(book_id_fn(clean_path) or "").strip()
            except Exception:
                return ""
        app = self._exam_mode_app()
        repo = getattr(app, "repository", None)
        lookup = getattr(repo, "filepath_to_book_id", None)
        if callable(lookup):
            try:
                return str(lookup(clean_path) or "").strip()
            except Exception:
                pass
        try:
            book = repo.get_book(clean_path) if repo is not None else None
        except Exception:
            book = None
        return str(getattr(book, "book_id", "") or "").strip()

    def _exam_profiles_for_current_book(self, filepath: str, bridge=None) -> list:
        book_id = self._exam_mode_book_id(filepath, bridge)
        if not book_id:
            return []
        app = self._exam_mode_app()
        service = getattr(app, "exam_mode_service", None)
        list_fn = getattr(service, "list_exam_profiles_for_book", None)
        if callable(list_fn):
            try:
                rows = list_fn(book_id)
            except Exception:
                rows = []
            rows_iter = rows if isinstance(rows, (list, tuple)) else list(rows) if hasattr(rows, '__iter__') else []  # type: ignore[reportArgumentType]
            return [
                item for item in rows_iter
                if item is not None and str(getattr(item, "status", "") or "") != "archived"
            ]
        return []

    def _refresh_exam_entry_state(self):
        edit_button = getattr(self, "btn_edit_exam_profile", None)
        reset_button = getattr(self, "btn_reset_exam_profile", None)
        anki_check_button = getattr(self, "btn_check_exam_anki", None)
        status_label = getattr(self, "lbl_exam_entry_status", None)
        if not isinstance(edit_button, QPushButton):
            return
        filepath = self._resolve_active_filepath()
        bridge = self._exam_mode_bookshelf_bridge()
        app = self._exam_mode_app()
        exam_service = getattr(app, "exam_mode_service", None)
        profiles = self._exam_profiles_for_current_book(filepath, bridge) if filepath else []
        has_main_profile = bool(profiles)
        has_active_exam = bool(filepath and self._current_book_has_active_exam_activation(filepath, bridge))
        has_resettable_main_profile = has_main_profile
        if filepath and not has_resettable_main_profile:
            book_id = self._exam_mode_book_id(filepath, bridge)
            list_fn = getattr(exam_service, "list_exam_profiles_for_book", None)
            if book_id and callable(list_fn):
                try:
                    has_resettable_main_profile = bool(list_fn(book_id))
                except Exception:
                    has_resettable_main_profile = False
        edit_button.setVisible(has_main_profile)
        edit_button.setEnabled(has_main_profile and not bool(getattr(self, "_is_loading", False)))
        if isinstance(reset_button, QPushButton):
            has_resettable_exam_data = bool(has_resettable_main_profile or has_active_exam)
            reset_button.setVisible(has_resettable_exam_data)
            reset_button.setEnabled(has_resettable_exam_data and not bool(getattr(self, "_is_loading", False)))
        if isinstance(anki_check_button, QPushButton):
            anki_check_button.setVisible(True)
            anki_check_button.setEnabled(
                callable(getattr(exam_service, "check_anki_connectivity", None))
                and not bool(getattr(self, "_is_loading", False))
            )
        for widget in (
            getattr(self, "exam_quick_action_label", None),
            getattr(self, "btn_start_exam_practice", None),
            getattr(self, "btn_open_exam_mistakes", None),
            getattr(self, "btn_export_exam_anki", None),
        ):
            if isinstance(widget, QWidget):
                widget.setVisible(has_active_exam)
                if isinstance(widget, QPushButton):
                    widget.setEnabled(has_active_exam and not bool(getattr(self, "_is_loading", False)))
        if not isinstance(status_label, QLabel):
            return
        if has_active_exam:
            status_label.setText("当前书已关联启用的应试档案；可直接开始练习、查看错题或导出 Anki。")
        elif has_main_profile:
            active_count = sum(1 for profile in profiles if str(getattr(profile, "status", "") or "") == "active")
            if active_count:
                status_label.setText("当前主教材已有启用档案；可编辑主档案信息，练习和导出从应试工作台进入。")
            else:
                status_label.setText("当前主教材已有档案但尚未启用；初始化确认仍由进入应试会话触发。")
        else:
            status_label.setText("主档案创建和初始化由创建应试会话触发；当前书尚未创建主档案。")

    def _current_book_has_active_exam_activation(self, filepath: str, bridge=None) -> bool:
        book_id = self._exam_mode_book_id(filepath, bridge)
        if not book_id:
            return False
        active_fn = getattr(bridge, "_active_exam_profiles_for_book", None)
        if callable(active_fn):
            try:
                return bool(active_fn(book_id))
            except Exception:
                return False
        profiles = self._exam_profiles_for_current_book(filepath, bridge)
        return any(str(getattr(profile, "status", "") or "") == "active" for profile in profiles)

    def _activate_exam_mode_if_needed(self) -> bool:
        filepath = self._resolve_active_filepath()
        if not filepath:
            QMessageBox.information(self, "应试模式", "请先打开一本主教材或习题分册。")
            return False
        app = self._exam_mode_app()
        if getattr(app, "exam_mode_service", None) is None:
            QMessageBox.warning(self, "应试模式", "应试模式服务未初始化。")
            return False
        bridge = self._exam_mode_bookshelf_bridge()
        if bridge is None:
            QMessageBox.warning(self, "应试模式", "当前界面未提供应试模式入口，请先从书架打开书籍后再进入应试模式。")
            return False
        if self._current_book_has_active_exam_activation(filepath, bridge):
            return True

        dialog = ExamActivationDialog(self)
        if dialog.exec() != int(QDialog.DialogCode.Accepted):
            return False

        identity = dialog.selected_identity()
        if identity == "workbook":
            result = self._run_exam_mode_view_action("_bind_workbook_to_exam", "绑定习题分册")
        else:
            profiles = self._exam_profiles_for_current_book(filepath, bridge)
            method_name = "_initialize_or_confirm_exam_for_book" if profiles else "_create_exam_profile_for_book"
            label = "初始化/确认档案" if profiles else "创建主教材档案"
            result = self._run_exam_mode_view_action(method_name, label)
        if not result:
            return False
        if self._current_book_has_active_exam_activation(filepath, bridge):
            return True
        if isinstance(self.lbl_exam_entry_status, QLabel):
            self.lbl_exam_entry_status.setText("应试档案尚未启用，请先完成创建、确认或绑定。")
        return False

    def _on_conversation_mode_changed(self, _index: int):
        if self._conversation_mode_updating:
            return
        target_mode = str(self.mode_combo.currentData() or "default")
        current_mode = self.current_conversation_mode()
        if target_mode == current_mode:
            return

        if self._is_loading:
            self._apply_conversation_mode_to_ui()
            return

        has_active_content = self._has_active_conversation_content()
        if has_active_content and (not self._confirm_history_mode_switch(target_mode, has_active_content)):
            self._apply_conversation_mode_to_ui()
            return

        pending_socratic_unit = "page"
        pending_socratic_unit = "page"
        if target_mode == "socratic":
            dialog = GuidedLearningSetupDialog(
                self,
                default_unit=self._socratic_learning_unit or "page",
            )
            if dialog.exec() != int(QDialog.DialogCode.Accepted):
                self._apply_conversation_mode_to_ui()
                return
            pending_socratic_unit = dialog.selected_unit()

        if target_mode == "exam" and not self._activate_exam_mode_if_needed():
            self._apply_conversation_mode_to_ui()
            return

        if has_active_content:
            self._on_end_session_clicked(lock_entry=False, flush_timeout_ms=0, clear_persisted=False)
            self._unlock_session_entry()

        if target_mode == "socratic":
            self._socratic_learning_unit = pending_socratic_unit
        else:
            self._socratic_learning_unit = "page"

        self._active_history_session_id = ""
        self._set_conversation_mode(target_mode, persist_default=True, rebuild_prompt=True)
        if target_mode == "socratic":
            QTimer.singleShot(0, self._auto_start_socratic_new_round)
        if target_mode == "exam":
            self._select_exam_workspace_tab()
            self._append_exam_session_overview_if_available()

    def _resolve_active_filepath(self) -> str:
        filepath = str(self._session_filepath or "").strip()
        if filepath:
            return filepath
        if isinstance(self.context_payload, dict):
            return str(self.context_payload.get("filepath", "") or "").strip()
        return ""

    def _exam_mode_bookshelf_bridge(self):
        host = self._host_window if isinstance(self._host_window, QWidget) else self.parent()
        app = getattr(host, "app", None)
        if app is None:
            app = getattr(host, "window", lambda: None)()
            app = getattr(app, "app", None)
        bookshelf = getattr(app, "bookshelf_view", None)
        return bookshelf

    def _append_exam_session_overview_if_available(self, *, force: bool = False) -> bool:
        return self._start_exam_overview_worker(force=force)

    def _start_exam_overview_worker(self, *, force: bool = False) -> bool:
        if self.current_conversation_mode() != "exam":
            return False
        filepath = self._resolve_active_filepath()
        if not filepath:
            return False
        existing_exam_id = self._exam_id_from_payload(self.context_payload)
        if existing_exam_id and (not force) and self._has_exam_session_overview_message(existing_exam_id):
            return False
        app = self._exam_mode_app()
        exam_service = getattr(app, "exam_mode_service", None)
        build_overview = getattr(exam_service, "build_exam_session_overview", None)
        if not callable(build_overview):
            return False
        bridge = self._exam_mode_bookshelf_bridge()
        book_id = self._exam_mode_book_id(filepath, bridge)
        if not book_id:
            return False
        if isinstance(self._exam_overview_worker, ExamOverviewWorker):
            if not force:
                return True
            self._stop_exam_overview_worker()
        if not getattr(self, "_active_history_session_id", ""):
            self._active_history_session_id = str(uuid.uuid4())
        conversation_id = str(getattr(self, "_active_history_session_id", "") or "")
        self._exam_overview_generation += 1
        generation = int(self._exam_overview_generation or 0)
        if isinstance(self.lbl_exam_entry_status, QLabel):
            self.lbl_exam_entry_status.setText(EXAM_OVERVIEW_LOADING_TEXT)
        worker = ExamOverviewWorker(
            build_overview,
            generation,
            book_id,
            conversation_id,
            filepath=filepath,
        )
        self._exam_overview_worker = worker
        worker.resultReady.connect(self._on_exam_overview_worker_result)
        worker.finished.connect(lambda worker_obj=worker: self._release_exam_overview_worker(worker_obj))
        log_thread_event(self, "start", worker, name="exam-overview-worker")
        worker.start()
        return True

    def _on_exam_overview_worker_result(self, generation: int, filepath: str, overview_obj, error: str):
        if int(generation or 0) != int(self._exam_overview_generation or 0):
            return
        if self.current_conversation_mode() != "exam":
            return
        active_filepath = self._resolve_active_filepath()
        if filepath and active_filepath:
            try:
                if os.path.normcase(os.path.normpath(filepath)) != os.path.normcase(os.path.normpath(active_filepath)):
                    return
            except Exception:
                if str(filepath or "") != str(active_filepath or ""):
                    return
        if error:
            message = f"恢复应试状态失败：{error}"
            if isinstance(self.lbl_exam_entry_status, QLabel):
                self.lbl_exam_entry_status.setText(message)
            self._append_message("system", message, persist=False)
            return
        overview = dict(overview_obj) if isinstance(overview_obj, dict) else {}
        if not bool(overview.get("ok", False)):
            fallback = str(overview.get("message", "") or "").strip()
            if fallback and isinstance(self.lbl_exam_entry_status, QLabel):
                self.lbl_exam_entry_status.setText(fallback)
            else:
                self._clear_exam_overview_loading_status()
            return
        context = overview.get("context", {})
        if isinstance(context, dict):
            self._merge_exam_session_context(context)
        exam_id = str(overview.get("exam_id", "") or "").strip()
        if exam_id and self._has_exam_session_overview_message(exam_id):
            self._clear_exam_overview_loading_status()
            return
        message = str(overview.get("message", "") or "").strip()
        if not message:
            self._clear_exam_overview_loading_status()
            return
        self._ensure_system_message_placeholder()
        self.messages.append({"role": "assistant", "content": message})
        self._append_message("assistant", message)
        if isinstance(self.lbl_exam_entry_status, QLabel):
            self.lbl_exam_entry_status.setText("已恢复应试档案，并写入当前对话历史。")
        self._request_system_prompt_refresh_from_context()

    def _clear_exam_overview_loading_status(self):
        status_label = getattr(self, "lbl_exam_entry_status", None)
        if not isinstance(status_label, QLabel):
            return
        if str(status_label.text() or "") == EXAM_OVERVIEW_LOADING_TEXT:
            self._refresh_exam_entry_state()

    def _exam_id_from_payload(self, payload: dict[str, Any] | None) -> str:
        if not isinstance(payload, dict):
            return ""
        exam_mode = payload.get("exam_mode", {})
        exam_mode = exam_mode if isinstance(exam_mode, dict) else {}
        return str(
            payload.get("active_exam_id", "")
            or payload.get("exam_id", "")
            or exam_mode.get("exam_id", "")
            or ""
        ).strip()

    def _has_exam_context_payload(self, payload: dict[str, Any] | None) -> bool:
        if not isinstance(payload, dict):
            return False
        if self._exam_id_from_payload(payload):
            return True
        exam_mode = payload.get("exam_mode")
        if isinstance(exam_mode, dict) and exam_mode:
            return True
        return any(
            key in payload
            for key in (
                "exam_profile",
                "exam_chapter_plans",
                "mastery_snapshot",
                "exam_conversation_state",
            )
        )

    def _clear_exam_intent_context(self):
        if not isinstance(self.context_payload, dict):
            return
        changed = False
        for key in ("exam_intent", "latest_exam_intent"):
            if key in self.context_payload:
                self.context_payload.pop(key, None)
                changed = True
        if changed:
            self._sync_chat_state()

    def _clear_exam_session_context(self, *, sync_state: bool = True):
        if not isinstance(self.context_payload, dict):
            return
        changed = False
        for key in (
            "active_exam_id",
            "exam_id",
            "exam_mode",
            "exam_profile",
            "exam_chapter_plans",
            "exam_chapter_mastery",
            "exam_workbooks",
            "exam_workbook_status",
            "exam_references",
            "exam_reference_materials",
            "exam_chapter_plan_migration",
            "exam_mistake_summary",
            "exam_recent_practice",
            "exam_conversation_state",
            "exam_anki_status",
            "exam_feedback_tools",
            "mastery_snapshot",
            "current_book_role",
            "main_book_id",
            "exam_intent",
            "latest_exam_intent",
            "active_review_item",
            "review_session_stats",
        ):
            if key in self.context_payload:
                self.context_payload.pop(key, None)
                changed = True
        if changed and sync_state:
            self._sync_chat_state()

    def _apply_exam_session_context_to_payload(self, payload: dict[str, Any], exam_context: dict[str, Any]) -> dict[str, Any]:
        next_payload = dict(payload) if isinstance(payload, dict) else {}
        if not isinstance(exam_context, dict):
            return next_payload
        exam_id = str(exam_context.get("exam_id", "") or "").strip()
        current_book = dict(exam_context.get("current_book", {}) or {})
        main_textbook = dict(exam_context.get("main_textbook", {}) or {})
        next_payload["exam_mode"] = dict(exam_context)
        for source_key, payload_key, fallback in (
            ("exam_profile", "exam_profile", {}),
            ("chapter_plans", "exam_chapter_plans", []),
            ("chapter_mastery", "exam_chapter_mastery", []),
            ("workbooks", "exam_workbooks", []),
            ("workbook_status", "exam_workbook_status", {}),
            ("references", "exam_references", []),
            ("reference_materials", "exam_reference_materials", {}),
            ("chapter_plan_migration", "exam_chapter_plan_migration", {}),
            ("mistake_summary", "exam_mistake_summary", {}),
            ("recent_practice", "exam_recent_practice", {}),
            ("conversation_state", "exam_conversation_state", {}),
            ("anki", "exam_anki_status", {}),
        ):
            value = exam_context.get(source_key, fallback)
            if isinstance(value, dict):
                next_payload[payload_key] = dict(value)
            elif isinstance(value, list):
                next_payload[payload_key] = [dict(item) if isinstance(item, dict) else item for item in value]
            elif value not in (None, ""):
                next_payload[payload_key] = value
        mastery_snapshot = exam_context.get("mastery_snapshot", {})
        if isinstance(mastery_snapshot, dict) and mastery_snapshot:
            next_payload["mastery_snapshot"] = dict(mastery_snapshot)
        feedback_tools = exam_context.get("feedback_tools", [])
        if isinstance(feedback_tools, list):
            next_payload["exam_feedback_tools"] = list(feedback_tools)
        if exam_id:
            next_payload["exam_id"] = exam_id
            next_payload["active_exam_id"] = exam_id
        conversation_id = str(exam_context.get("conversation_id", "") or "").strip()
        if conversation_id:
            next_payload["conversation_id"] = conversation_id
        if current_book:
            next_payload["current_book_role"] = str(current_book.get("role", "") or "")
            next_payload["current_book_id"] = str(current_book.get("book_id", "") or "")
        if main_textbook:
            next_payload["main_book_id"] = str(main_textbook.get("book_id", "") or "")
        next_payload["conversation_mode"] = "exam"
        return next_payload

    def _merge_exam_session_context(self, exam_context: dict[str, Any]) -> None:
        payload = self._apply_exam_session_context_to_payload(
            dict(self.context_payload) if isinstance(self.context_payload, dict) else {},
            exam_context,
        )
        self.context_payload = payload
        self._sync_chat_state()

    def _has_exam_session_overview_message(self, exam_id: str) -> bool:
        marker = f"slicead:exam_session_overview exam_id={str(exam_id or '').strip()}"
        if not marker.strip():
            return False
        for rows in (self.messages, self._display_messages):
            for item in list(rows or []):
                if not isinstance(item, dict):
                    continue
                if marker in str(item.get("content", "") or ""):
                    return True
        return False

    def _ensure_system_message_placeholder(self) -> None:
        first = self.messages[0] if self.messages and isinstance(self.messages[0], dict) else None
        if isinstance(first, dict) and str(first.get("role", "") or "").strip() == "system":
            return
        self.messages.insert(0, {"role": "system", "content": ""})

    def _ensure_system_message_for_current_context(self) -> None:
        first = self.messages[0] if self.messages and isinstance(self.messages[0], dict) else None
        if isinstance(first, dict) and str(first.get("role", "") or "").strip() == "system":
            build_prompt = getattr(self.service, "build_system_prompt", None)
            if callable(build_prompt):
                try:
                    first["content"] = str(build_prompt(self.selected_text, self.context_payload) or "")
                except Exception:
                    pass
            return
        build_prompt = getattr(self.service, "build_system_prompt", None)
        system_prompt = ""
        if callable(build_prompt):
            try:
                system_prompt = str(build_prompt(self.selected_text, self.context_payload) or "")
            except Exception:
                system_prompt = ""
        self.messages.insert(0, {"role": "system", "content": system_prompt})

    def _normalize_exam_intent_payload(self, intent: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        intent_payload = dict(payload or {}) if isinstance(payload, dict) else {}
        clean_intent = str(intent or intent_payload.get("intent", "") or "").strip()
        context = self.context_payload if isinstance(self.context_payload, dict) else {}
        exam_mode = context.get("exam_mode", {})
        exam_mode = exam_mode if isinstance(exam_mode, dict) else {}
        current_book = exam_mode.get("current_book", {})
        current_book = current_book if isinstance(current_book, dict) else {}
        main_textbook = exam_mode.get("main_textbook", {})
        main_textbook = main_textbook if isinstance(main_textbook, dict) else {}

        intent_payload["type"] = "exam_intent"
        intent_payload["intent"] = clean_intent
        intent_payload.setdefault(
            "exam_id",
            str(context.get("active_exam_id", "") or context.get("exam_id", "") or exam_mode.get("exam_id", "") or ""),
        )
        intent_payload.setdefault(
            "conversation_id",
            str(context.get("conversation_id", "") or exam_mode.get("conversation_id", "") or getattr(self, "_active_history_session_id", "") or ""),
        )
        intent_payload.setdefault(
            "current_book_id",
            str(context.get("current_book_id", "") or current_book.get("book_id", "") or ""),
        )
        intent_payload.setdefault(
            "main_book_id",
            str(context.get("main_book_id", "") or main_textbook.get("book_id", "") or ""),
        )
        intent_payload.setdefault("filepath", self._resolve_active_filepath())
        return {key: value for key, value in intent_payload.items() if value not in (None, "")}

    def _format_exam_intent_user_message(self, intent_payload: dict[str, Any], *, label: str = "") -> str:
        intent = str(intent_payload.get("intent", "") or "").strip()
        labels = {
            "start_chapter_practice": "开始章节练习",
            "write_anki_practice_deck": "生成 Anki 练习牌组",
            "check_anki_connectivity": "验证 Anki 连接",
            "review_mistakes": "打开错题复盘",
            "select_workbook_question": "进入习题分册题目",
            "build_workbook_question_index": "生成习题分册索引",
            "refresh_anki_practice": "刷新 Anki 练习",
            "finish_anki_practice": "结束 Anki 练习",
            "open_anki_deck": "打开 Anki 练习",
        }
        title = str(label or labels.get(intent, intent) or "应试操作").strip()
        encoded = json.dumps(intent_payload, ensure_ascii=False, sort_keys=True, default=str)
        return f"{title}\n\n<!-- slicead:exam_intent {encoded} -->"

    def send_exam_intent_to_conversation(
        self,
        intent: str,
        payload: dict[str, Any] | None = None,
        *,
        label: str = "",
    ) -> bool:
        clean_intent = str(intent or "").strip()
        if not clean_intent:
            return False
        if bool(getattr(self, "_is_loading", False)):
            self._append_message("system", "当前回答仍在进行中，请稍后再发送新的应试操作。")
            return False

        if self.current_conversation_mode() != "exam":
            if not self._activate_exam_mode_if_needed():
                return False
            self._set_conversation_mode("exam", persist_default=True, rebuild_prompt=False)

        self._session_entry_unlocked = True
        self._apply_session_entry_gate(sync_workspace=True)
        self._select_exam_workspace_tab()
        self._append_exam_session_overview_if_available()

        intent_payload = self._normalize_exam_intent_payload(clean_intent, payload)
        if not intent_payload.get("conversation_id") and getattr(self, "_active_history_session_id", ""):
            intent_payload["conversation_id"] = str(getattr(self, "_active_history_session_id", "") or "")
        if not isinstance(self.context_payload, dict):
            self.context_payload = {}
        self.context_payload["conversation_mode"] = "exam"
        self.context_payload["exam_intent"] = dict(intent_payload)
        self.context_payload["latest_exam_intent"] = dict(intent_payload)
        self._sync_chat_state()

        self._submit_manual_question(self._format_exam_intent_user_message(intent_payload, label=label))
        intro_label = self.lbl_exam_entry_status
        if isinstance(intro_label, QLabel):
            intro_label.setText("已发送到当前应试对话。")
        self._focus_input_edit()
        return True

    def _run_exam_mode_view_action(self, method_name: str, fallback_label: str):
        filepath = self._resolve_active_filepath()
        status_label = self.lbl_exam_entry_status
        if not filepath:
            if isinstance(status_label, QLabel):
                status_label.setText("当前未定位到书籍，无法进入应试模式。")
            return False
        bridge = self._exam_mode_bookshelf_bridge()
        method = getattr(bridge, method_name, None)
        if not callable(method):
            if isinstance(status_label, QLabel):
                status_label.setText("当前界面未提供应试模式入口，请先从书架打开书籍后再进入应试模式。")
            return False
        try:
            result = method(filepath)
        except Exception as exc:
            if isinstance(status_label, QLabel):
                status_label.setText(f"{fallback_label}失败：{exc}")
            return False
        if result is False:
            if isinstance(status_label, QLabel):
                status_label.setText(f"{fallback_label}未完成。")
            self._refresh_exam_entry_state()
            return False
        if isinstance(status_label, QLabel):
            status_label.setText(f"{fallback_label}已执行。")
        self._refresh_exam_entry_state()
        return True

    def _on_open_exam_dashboard_clicked(self):
        self._run_exam_mode_view_action("_open_exam_mode_dashboard", "打开应试工作台")

    def _on_edit_exam_profile_clicked(self):
        self._run_exam_mode_view_action("_edit_exam_profile_for_book", "编辑主档案")

    def _on_reset_exam_profile_clicked(self):
        if self._run_exam_mode_view_action("_reset_exam_profile_for_book", "重置考试档案"):
            self._clear_exam_runtime_artifacts(sync_state=False)
            if self.current_conversation_mode() == "exam":
                self._set_conversation_mode("default", persist_default=False, rebuild_prompt=True)
            else:
                self._sync_chat_state()
            self._refresh_exam_entry_state()

    def _on_bind_exam_workbook_clicked(self):
        self._run_exam_mode_view_action("_bind_workbook_to_exam", "绑定习题分册")

    def _on_start_exam_practice_clicked(self):
        self.send_exam_intent_to_conversation("start_chapter_practice")

    def _on_open_exam_mistakes_clicked(self):
        self.send_exam_intent_to_conversation("review_mistakes")

    def _on_export_exam_anki_clicked(self):
        self.send_exam_intent_to_conversation("write_anki_practice_deck")

    def _on_check_exam_anki_clicked(self):
        self.send_exam_intent_to_conversation("check_anki_connectivity")

    def _format_exam_anki_connectivity_message(self, result: dict) -> str:
        if not isinstance(result, dict):
            return "Anki 连接验证返回了无效结果。"
        if bool(result.get("ok", False)):
            deck_count = int(result.get("deck_count", 0) or 0)
            deck_names = [str(item) for item in list(result.get("deck_names", []) or [])[:5] if str(item).strip()]
            suffix = f"\n示例牌组：{', '.join(deck_names)}" if deck_names else ""
            return f"AnkiConnect 已连接，可读取 {deck_count} 个牌组。{suffix}"
        detail = str(result.get("message") or result.get("error") or "AnkiConnect 不可用。")
        return f"{detail}\n\n请先启动 Anki，确认已安装并启用 AnkiConnect 插件，并检查默认地址 127.0.0.1:8765。"

    def _build_session_history_title(self) -> str:
        if getattr(self, "_active_history_session_title", ""):
            return self._active_history_session_title

        first_question = self._first_user_question()
        if first_question:
            return _extract_session_topic_title(first_question, fallback=self.selected_text)
        latest_question = self._latest_user_question()
        if latest_question:
            return _extract_session_topic_title(latest_question, fallback=self.selected_text)
        return _extract_session_topic_title(self.selected_text)

    def _first_user_question(self) -> str:
        for rows in (self._display_messages, self.messages):
            for item in rows:
                if not isinstance(item, dict):
                    continue
                if str(item.get("role", "") or "").strip().lower() != "user":
                    continue
                content = str(item.get("content", "") or "").strip()
                if content:
                    return content
        return ""

    def _set_current_session_messages(self, messages: list[dict[str, str]], display_messages: list[dict[str, str]]):
        self._apply_loaded_session_payload(
            {
                "messages": messages,
                "display_messages": display_messages,
                "conversation_mode": self.current_conversation_mode(),
            },
            source="direct",
            initial_rows=None,
        )
        self._update_actions([])
        self._sync_chat_state()

    def _conversation_mode_from_loaded_payload(self, payload: dict[str, Any]) -> str:
        if not isinstance(payload, dict):
            return ""

        raw_mode = str(payload.get("conversation_mode", "") or payload.get("mode", "") or "").strip()
        if raw_mode:
            return _normalize_conversation_mode_value(raw_mode)

        context_payload = payload.get("context_payload")
        if isinstance(context_payload, dict):
            context_mode = str(context_payload.get("conversation_mode", "") or "").strip()
            if context_mode:
                clean_context_mode = _normalize_conversation_mode_value(context_mode)
                if clean_context_mode != "default":
                    return clean_context_mode
            if str(context_payload.get("active_exam_id", "") or context_payload.get("exam_id", "") or "").strip():
                return "exam"
            exam_mode_payload = context_payload.get("exam_mode")
            if isinstance(exam_mode_payload, dict) and str(exam_mode_payload.get("exam_id", "") or "").strip():
                return "exam"

        messages = payload.get("messages", [])
        if not isinstance(messages, list):
            return ""
        for item in messages[:3]:
            if not isinstance(item, dict):
                continue
            if str(item.get("role", "") or "").strip().lower() != "system":
                continue
            content = str(item.get("content", "") or "")
            if any(
                marker in content
                for marker in (
                    "模式：应试模式",
                    "应试模式",
                    "[Exam LLM context]",
                    "slicead:exam_intent",
                    "exam_chapter_plans",
                    "exam_write_anki_practice_deck",
                )
            ):
                return "exam"
            if any(
                marker in content
                for marker in (
                    "模式：苏格拉底引导",
                    "set_guided_focus_mark",
                )
            ):
                return "socratic"
        if raw_mode:
            return _normalize_conversation_mode_value(raw_mode)
        return ""

    def _apply_loaded_conversation_mode(self, mode: str):
        raw_mode = str(mode or "").strip()
        if not raw_mode:
            return
        clean_mode = _normalize_conversation_mode_value(raw_mode)
        self._set_conversation_mode(clean_mode, persist_default=False, rebuild_prompt=False)

    def _apply_loaded_session_payload(
        self,
        payload: dict[str, Any],
        *,
        source: str = "direct",
        initial_rows: int | None = CHAT_INITIAL_RESTORE_ROWS,
    ):
        started_at = time.perf_counter()
        messages = payload.get("messages", []) if isinstance(payload, dict) else []
        display_messages = payload.get("display_messages", []) if isinstance(payload, dict) else []
        self.messages = _clone_chat_messages(messages)
        self._display_messages = _clone_chat_messages(display_messages)
        session_memory = payload.get("session_memory", {}) if isinstance(payload, dict) else {}
        if isinstance(session_memory, dict):
            if not isinstance(self.context_payload, dict):
                self.context_payload = {}
            self.context_payload["session_memory"] = dict(session_memory)
        self._apply_loaded_conversation_mode(self._conversation_mode_from_loaded_payload(payload))
        self._repair_display_messages_from_full_history()
        self._latest_explanation = ""
        for item in reversed(self.messages):
            if not isinstance(item, dict):
                continue
            if str(item.get("role", "") or "").strip() == "assistant":
                self._latest_explanation = _strip_mermaid_code_blocks(str(item.get("content", "") or ""))
                break
        self._source_references = []
        self._refresh_sources_button()
        self._clear_continue_prompt_bubble()
        self._clear_chat_messages()
        self._session_entry_unlocked = self._has_active_conversation_content() or bool(
            str(self.selected_text or "").strip() or str(self.input_edit.text() or "").strip()
        )
        linked_question = ""
        if not self._display_messages and self.messages:
            for item in self.messages:
                role = str(item.get("role", "") or "").strip()
                if role == "system":
                    continue
                content = str(item.get("content", "") or "")
                if role:
                    row: dict[str, Any] = {"role": role, "content": content}
                    turn_id = str(item.get("llm_turn_id", "") or "").strip()
                    if turn_id:
                        row["llm_turn_id"] = turn_id
                    actions = item.get("llm_actions", [])
                    if isinstance(actions, list):
                        clean_actions = [dict(action) for action in actions if isinstance(action, dict)]
                        if clean_actions:
                            row["llm_actions"] = clean_actions
                    self._display_messages.append(row)
        rows = list(self._display_messages)
        if initial_rows is None or initial_rows <= 0:
            start_index = 0
        else:
            start_index = max(0, len(rows) - int(initial_rows))
        self._rendered_display_start_index = start_index
        self._ensure_older_messages_button()
        for item in rows[start_index:]:
            linked_question = self._append_display_message_row(item, linked_question=linked_question, insert_at=None)
        self._update_actions([])
        self._queue_chat_width_refresh()
        QTimer.singleShot(0, self._restore_scroll_anchor)
        self._apply_session_entry_gate(sync_workspace=True)
        if self.current_conversation_mode() == "exam":
            self._select_exam_workspace_tab()
            self._refresh_exam_entry_state()
        self._sync_chat_state()
        self._log_chat_ui_operation_if_slow(
            "apply_loaded_session_payload",
            started_at,
            threshold_ms=120,
            extra={"source": str(source or ""), "initial_rows": int(initial_rows or 0) if initial_rows else 0},
        )

    def _repair_display_messages_from_full_history(self):
        message_user_count = sum(
            1
            for item in self.messages
            if isinstance(item, dict) and str(item.get("role", "") or "").strip().lower() == "user"
        )
        if message_user_count <= 0:
            return
        display_user_count = sum(
            1
            for item in self._display_messages
            if isinstance(item, dict) and str(item.get("role", "") or "").strip().lower() == "user"
        )
        if display_user_count >= message_user_count:
            return
        repaired: list[dict[str, str]] = []
        for item in self.messages:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role", "") or "").strip().lower()
            if role == "system":
                continue
            content = str(item.get("content", "") or "")
            if role:
                row: dict[str, Any] = {"role": role, "content": content}
                turn_id = str(item.get("llm_turn_id", "") or "").strip()
                if turn_id:
                    row["llm_turn_id"] = turn_id
                actions = item.get("llm_actions", [])
                if isinstance(actions, list):
                    clean_actions = [dict(action) for action in actions if isinstance(action, dict)]
                    if clean_actions:
                        row["llm_actions"] = clean_actions
                repaired.append(row)
        if repaired:
            self._display_messages = repaired

    def _append_display_message_row(
        self,
        item: dict[str, Any],
        *,
        linked_question: str = "",
        insert_at: int | None = None,
    ) -> str:
        role_key = str(item.get("role", "") or "").strip().lower()
        content = str(item.get("content", "") or "")
        if role_key == "process":
            # 恢复时间：优先用墙钟时间，兼容旧格式的单调时钟
            started_at_wall = item.get("started_at_wall")
            elapsed_seconds = item.get("elapsed_seconds", 0)
            self._append_process_message(
                _clone_trace_events(item.get("trace_events", [])),
                collapsed=True,
                persist=False,
                auto_scroll=False,
                insert_at=insert_at,
                started_at_wall=started_at_wall,
                elapsed_seconds=elapsed_seconds,
            )
            return linked_question
        if role_key == "separator":
            self._append_turn_separator(persist=False, auto_scroll=False, insert_at=insert_at)
            return linked_question
        question_for_row = linked_question if role_key == "assistant" else None
        metadata: dict[str, Any] = {}
        turn_id = str(item.get("llm_turn_id", "") or "").strip()
        if turn_id:
            metadata["llm_turn_id"] = turn_id
        actions = item.get("llm_actions", [])
        if isinstance(actions, list):
            clean_actions = [dict(action) for action in actions if isinstance(action, dict)]
            if clean_actions:
                metadata["llm_actions"] = clean_actions
        self._append_message(
            role_key,
            content,
            persist=False,
            auto_scroll=False,
            linked_question=question_for_row,
            message_metadata=metadata,
            insert_at=insert_at,
        )
        if role_key == "user":
            return content
        return linked_question

    def _ensure_older_messages_button(self):
        if self._older_messages_row is not None:
            try:
                self.chat_layout.removeWidget(self._older_messages_row)
                self._older_messages_row.deleteLater()
            except Exception:
                pass
            self._older_messages_row = None
        if self._rendered_display_start_index <= 0:
            return
        row = QWidget(self.chat_container)
        row.setProperty("chat_row", True)
        row.setProperty("chat_role", "load_older")
        row.setStyleSheet("background: transparent;")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addStretch(1)
        btn = QPushButton("加载更早记录", row)
        btn.setProperty("llm_btn_role", "ghost")
        btn.clicked.connect(self._load_older_display_messages)
        layout.addWidget(btn)
        layout.addStretch(1)
        self.chat_layout.insertWidget(0, row)
        self._older_messages_row = row

    def _load_older_display_messages(self):
        if self._rendered_display_start_index <= 0:
            return
        old_start = self._rendered_display_start_index
        new_start = max(0, old_start - CHAT_OLDER_RESTORE_BATCH_ROWS)
        if self._older_messages_row is not None:
            try:
                self.chat_layout.removeWidget(self._older_messages_row)
                self._older_messages_row.deleteLater()
            except Exception:
                pass
            self._older_messages_row = None
        linked_question = ""
        for item in self._display_messages[:new_start]:
            if str(item.get("role", "") or "").strip().lower() == "user":
                linked_question = str(item.get("content", "") or "")
        insert_at = 0
        for item in self._display_messages[new_start:old_start]:
            linked_question = self._append_display_message_row(item, linked_question=linked_question, insert_at=insert_at)
            insert_at += 1
        self._rendered_display_start_index = new_start
        self._ensure_older_messages_button()
        self._request_chat_layout_refresh(None, auto_scroll=False)

    def _clear_active_session_state(self, *, preserve_input: bool = False):
        self._stop_worker()
        self._stop_session_load_worker()
        self._stop_history_restore_worker()
        self._stop_history_delete_worker()
        self._stop_system_prompt_refresh_worker()
        self._stop_exam_overview_worker()
        self._session_restore_in_progress = False
        self.messages.clear()
        self._display_messages.clear()
        self._latest_explanation = ""
        self._source_references = []
        self._active_trace_card = None
        self._active_trace_row = None
        self._active_trace_display_index = None
        self._active_trace_events = []
        self._active_review_queue = []
        self._active_review_queue_index = 0
        self._active_review_queue_book = ""
        self._review_item_results = {}
        self._active_history_session_title = ""
        if isinstance(self.context_payload, dict):
            self.context_payload.pop("session_memory", None)
            self.context_payload.pop("_session_messages_prepared", None)
        self._reset_review_anki_snapshot(sync_state=False)
        self._refresh_sources_button()
        self._clear_continue_prompt_bubble()
        self._clear_chat_messages()
        self._update_actions([])
        self._update_review_queue_controls()
        if not preserve_input:
            self.input_edit.clear()
        self._sync_chat_state()

    def _refresh_session_history_state(self):
        filepath = self._resolve_active_filepath()
        list_history_fn = getattr(self.service, "list_book_chat_session_history", None)
        history_items: list[dict[str, Any]] = []
        if filepath and callable(list_history_fn):
            try:
                loaded_items = list_history_fn(filepath)
            except Exception:
                loaded_items = []
            if isinstance(loaded_items, list):
                history_items = [dict(item) for item in loaded_items if isinstance(item, dict)]
        self._apply_session_history_items(history_items)

    def _apply_session_history_items(self, history_items: list[dict[str, Any]]):
        started_at = time.perf_counter()
        history_items = [dict(item) for item in history_items if isinstance(item, dict)]
        # 将展开状态纳入签名，以便展开/收起时触发重新渲染
        render_signature = (
            self._session_history_expanded,
            self._launcher_history_expanded,
            self._session_history_signature(history_items),
        )
        if render_signature == getattr(self, "_session_history_render_signature", None):
            self._on_session_history_selection_changed()
            self._on_launcher_history_selection_changed()
            return
        self._session_history_render_signature = render_signature
        self._history_item_by_id = {
            str(item.get("session_id", "") or "").strip(): dict(item)
            for item in history_items
            if str(item.get("session_id", "") or "").strip()
        }
        selected_history_id = self._selected_history_session_id()
        selected_launcher_id = self._selected_launcher_history_session_id()

        max_recent = self.MAX_VISIBLE_RECENT_SESSIONS
        total_count = len(history_items)
        visible_for_session = history_items if self._session_history_expanded else history_items[:max_recent]
        visible_for_launcher = history_items if self._launcher_history_expanded else history_items[:max_recent]

        self.session_history_list.setUpdatesEnabled(False)
        self.launcher_history_list.setUpdatesEnabled(False)
        self.session_history_list.blockSignals(True)
        self.launcher_history_list.blockSignals(True)
        try:
            self.session_history_list.clear()
            self.launcher_history_list.clear()
            selected_history_item: QListWidgetItem | None = None
            selected_launcher_item: QListWidgetItem | None = None
            for item in visible_for_session:
                session_id = str(item.get("session_id", "") or "").strip()
                if not session_id:
                    continue
                item_text = self._format_session_history_item_text(item)
                list_item = QListWidgetItem(item_text)
                list_item.setData(Qt.ItemDataRole.UserRole, session_id)
                self.session_history_list.addItem(list_item)
                if session_id == selected_history_id:
                    selected_history_item = list_item
            for item in visible_for_launcher:
                session_id = str(item.get("session_id", "") or "").strip()
                if not session_id:
                    continue
                item_text = self._format_session_history_item_text(item)
                launcher_item = QListWidgetItem(item_text)
                launcher_item.setData(Qt.ItemDataRole.UserRole, session_id)
                self.launcher_history_list.addItem(launcher_item)
                if session_id == selected_launcher_id:
                    selected_launcher_item = launcher_item
            if selected_history_item is not None:
                self.session_history_list.setCurrentItem(selected_history_item)
            if selected_launcher_item is not None:
                self.launcher_history_list.setCurrentItem(selected_launcher_item)
        finally:
            self.session_history_list.blockSignals(False)
            self.launcher_history_list.blockSignals(False)
            self.session_history_list.setUpdatesEnabled(True)
            self.launcher_history_list.setUpdatesEnabled(True)

        # 展开/收起按钮状态
        hidden_count = total_count - max_recent
        if total_count > max_recent and not self._session_history_expanded:
            self.btn_toggle_session_history.setText(f"展开更多会话 ({hidden_count})")
            self.btn_toggle_session_history.setVisible(True)
        elif self._session_history_expanded and total_count > max_recent:
            self.btn_toggle_session_history.setText("收起会话列表")
            self.btn_toggle_session_history.setVisible(True)
        else:
            self.btn_toggle_session_history.setVisible(False)

        if total_count > max_recent and not self._launcher_history_expanded:
            self.btn_launcher_toggle_history.setText(f"展开更多会话 ({hidden_count})")
            self.btn_launcher_toggle_history.setVisible(True)
        elif self._launcher_history_expanded and total_count > max_recent:
            self.btn_launcher_toggle_history.setText("收起会话列表")
            self.btn_launcher_toggle_history.setVisible(True)
        else:
            self.btn_launcher_toggle_history.setVisible(False)

        if history_items:
            self.lbl_session_history_summary.setText(f"当前书已归档 {len(history_items)} 个历史会话。")
        else:
            self.lbl_session_history_summary.setText("创建新对话后，会自动归档到当前书的历史列表。")
        self.session_history_label.setToolTip(self.lbl_session_history_summary.text())
        self.btn_new_round.setToolTip(self.lbl_session_history_summary.text())
        self._on_session_history_selection_changed()
        self._on_launcher_history_selection_changed()
        if self._presentation_mode == "sidebar" and not self._session_entry_unlocked:
            if history_items:
                self.session_launcher_summary.setText("请选择历史会话，或创建新对话后再进入输入区。")
            else:
                self.session_launcher_summary.setText("首次打开本书右侧栏时，请先创建新对话。")
            self.session_launcher_title.setToolTip(self.session_launcher_summary.text())
            self.btn_launcher_new_round.setToolTip(self.session_launcher_summary.text())
        self._log_chat_ui_operation_if_slow(
            "apply_session_history_items",
            started_at,
            threshold_ms=60,
            extra={"history_items": len(history_items)},
        )

    def _session_history_signature(self, history_items: list[dict[str, Any]]) -> tuple[Any, ...]:
        signature: list[tuple[Any, ...]] = []
        for item in history_items:
            if not isinstance(item, dict):
                continue
            session_id = str(item.get("session_id", "") or "").strip()
            if not session_id:
                continue
            display_messages = item.get("display_messages", [])
            display_count = len(display_messages) if isinstance(display_messages, list) else 0
            try:
                updated_at = float(item.get("updated_at", 0.0) or 0.0)
            except Exception:
                updated_at = 0.0
            try:
                question_count = int(item.get("question_count", 0) or 0)
            except Exception:
                question_count = 0
            signature.append(
                (
                    session_id,
                    str(item.get("title", "") or ""),
                    str(item.get("conversation_mode", "default") or "default"),
                    updated_at,
                    display_count,
                    question_count,
                )
            )
        return tuple(signature)

    def _format_session_history_item_text(self, item: dict[str, Any]) -> str:
        title = _trim_session_title(item.get("title", "")) or "未命名会话"
        mode_label = self._conversation_mode_display_name(item.get("conversation_mode", "default"))
        try:
            updated_at = float(item.get("updated_at", 0.0) or 0.0)
        except Exception:
            updated_at = 0.0
        updated_label = time.strftime("%m-%d %H:%M", time.localtime(updated_at)) if updated_at > 0 else "时间未知"
        try:
            question_count = int(item.get("question_count", 0) or 0)
        except Exception:
            question_count = 0
        if question_count <= 0:
            for row in item.get("display_messages", []):
                if isinstance(row, dict) and str(row.get("role", "") or "").strip() == "user":
                    question_count += 1
        return f"{title}  ·  {mode_label}\n{updated_label}  ·  {max(1, question_count)} 轮问答"

    def _session_history_items_snapshot(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._history_item_by_id.values() if isinstance(item, dict)]

    def _apply_archived_history_item_to_history_lists(self, archived: dict[str, Any]) -> bool:
        if not isinstance(archived, dict):
            return False
        session_id = str(archived.get("session_id", "") or "").strip()
        if not session_id:
            return False
        history_items = [dict(archived)]
        history_items.extend(
            item
            for item in self._session_history_items_snapshot()
            if str(item.get("session_id", "") or "").strip() != session_id
        )
        self._apply_session_history_items(history_items)
        return True

    def _apply_restored_history_items_or_defer_refresh(self, restored: dict[str, Any]):
        history_items = restored.get("history") if isinstance(restored, dict) else None
        if isinstance(history_items, list):
            merged_items = [dict(item) for item in history_items if isinstance(item, dict)]
            seen_ids = {
                str(item.get("session_id", "") or "").strip()
                for item in merged_items
                if str(item.get("session_id", "") or "").strip()
            }
            merged_items.extend(
                item
                for item in self._session_history_items_snapshot()
                if str(item.get("session_id", "") or "").strip()
                and str(item.get("session_id", "") or "").strip() not in seen_ids
            )
            self._apply_session_history_items(merged_items)
            return
        QTimer.singleShot(0, self._request_session_history_refresh_async)

    def _request_session_history_refresh_async(self):
        filepath = self._resolve_active_filepath()
        if not filepath:
            self._apply_session_history_items([])
            return
        self._start_session_load_worker(filepath, restore_session=False)

    def _selected_history_session_id(self) -> str:
        current_item = self.session_history_list.currentItem()
        if current_item is None:
            return ""
        return str(current_item.data(Qt.ItemDataRole.UserRole) or "").strip()

    def _on_session_history_selection_changed(self):
        has_selection = bool(self._selected_history_session_id())
        delete_running = self._history_delete_worker is not None
        self.btn_restore_history_session.setEnabled(has_selection and (not self._is_loading) and (not delete_running))
        self.btn_delete_history_session.setEnabled(has_selection and (not self._is_loading) and (not delete_running))

    def _on_session_history_item_activated(self, _item: QListWidgetItem):
        self._on_restore_history_session_clicked()

    def _on_session_history_context_menu(self, pos):
        self._show_history_context_menu(self.session_history_list, pos)

    def _show_history_context_menu(self, list_widget: QListWidget, pos):
        if self._is_loading:
            return
        if not isinstance(list_widget, QListWidget):
            return
        item = list_widget.itemAt(pos)
        if item is None:
            return
        list_widget.setCurrentItem(item)
        session_id = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
        if not session_id:
            return

        menu = QMenu(list_widget)
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        menu.setWindowOpacity(1.0)
        menu.setStyleSheet(
            "QMenu {"
            " background-color: #1f2430;"
            " border: 1px solid #3c414f;"
            " padding: 4px;"
            " color: #d1d5db;"
            " }"
            "QMenu::item {"
            " background-color: #1f2430;"
            " padding: 6px 14px;"
            " border-radius: 4px;"
            " }"
            "QMenu::item:selected {"
            " background-color: #334155;"
            " color: #f8fafc;"
            " }"
        )
        action_open = menu.addAction("打开会话")
        action_delete = menu.addAction("删除会话")
        selected = menu.exec(list_widget.mapToGlobal(pos))
        if selected == action_open:
            self._restore_history_session_by_id(session_id)
            return
        if selected == action_delete:
            self._delete_history_session_by_id(session_id)

    def _archive_current_session(self, filepath: str, archive_fn) -> dict[str, Any]:
        if (not filepath) or (not callable(archive_fn)) or (not (self.messages or self._display_messages)):
            return {}
        archive_kwargs = {
            "messages": self.messages,
            "display_messages": self._display_messages,
            "title": self._build_session_history_title(),
            "session_id": str(self._active_history_session_id or "").strip(),
            "conversation_mode": self.current_conversation_mode(),
            "session_memory": self.context_payload.get("session_memory", {}) if isinstance(self.context_payload, dict) else {},
        }
        try:
            signature = inspect.signature(archive_fn)
            accepts_kwargs = any(
                param.kind == inspect.Parameter.VAR_KEYWORD
                for param in signature.parameters.values()
            )
            if not accepts_kwargs:
                archive_kwargs = {
                    key: value for key, value in archive_kwargs.items() if key in signature.parameters
                }
        except (TypeError, ValueError):
            pass
        try:
            archived = archive_fn(filepath, **archive_kwargs)
        except Exception:
            return {}
        return dict(archived) if isinstance(archived, dict) else {}

    def _archive_active_session_before_history_restore(self, target_session_id: str) -> bool:
        _ = target_session_id
        if not self._has_active_conversation_content():
            return True
        filepath = self._resolve_active_filepath()
        archive_fn = getattr(self.service, "archive_book_chat_session", None)
        archived = self._archive_current_session(filepath, archive_fn)
        if not archived:
            self._append_message("system", "当前会话未能归档，已取消打开历史会话。", persist=False)
            return False
        self._clear_active_session_state()
        self._active_history_session_id = ""
        self._apply_archived_history_item_to_history_lists(archived)
        return True

    def _restore_history_session_by_id(self, session_id: str) -> bool:
        started_at = time.perf_counter()
        filepath = self._resolve_active_filepath()
        clean_id = str(session_id or "").strip()
        restore_fn = getattr(self.service, "restore_book_chat_session_from_history", None)
        if not filepath or not clean_id or not callable(restore_fn):
            return False
        if not self._archive_active_session_before_history_restore(clean_id):
            return False
        self._reset_review_anki_snapshot(sync_state=False)
        self.loading_hint.setText("正在恢复历史会话...")
        self.loading_hint.setVisible(True)
        self._unlock_session_entry()
        if not self._start_history_restore_worker(filepath, clean_id):
            self.loading_hint.setVisible(False)
            return False
        self._log_chat_ui_operation_if_slow(
            "start_history_restore",
            started_at,
            threshold_ms=80,
            extra={"session_id": clean_id},
        )
        return True

    def _on_restore_history_session_clicked(self):
        self._restore_history_session_by_id(self._selected_history_session_id())

    def _delete_history_session_by_id(self, session_id: str) -> bool:
        filepath = self._resolve_active_filepath()
        clean_id = str(session_id or "").strip()
        delete_fn = getattr(self.service, "delete_book_chat_session_history_item", None)
        if not filepath or not clean_id or not callable(delete_fn):
            return False
        if self._history_delete_worker is not None:
            return False
        history_item = dict(self._history_item_by_id.get(clean_id, {}))
        history_items = [
            item
            for item in self._session_history_items_snapshot()
            if str(item.get("session_id", "") or "").strip() != clean_id
        ]
        if history_item:
            self._pending_history_delete_items[clean_id] = history_item
        if clean_id == self._active_history_session_id:
            self._active_history_session_id = ""
        self._apply_session_history_items(history_items)
        if not self._start_history_delete_worker(filepath, clean_id):
            if history_item:
                self._pending_history_delete_items.pop(clean_id, None)
                self._apply_archived_history_item_to_history_lists(history_item)
            return False
        return True

    def _on_delete_history_session_clicked(self):
        self._delete_history_session_by_id(self._selected_history_session_id())

    def _on_end_session_clicked(self, *, lock_entry: bool = True, flush_timeout_ms: int = 1500, clear_persisted: bool = True):
        started_at = time.perf_counter()
        clean_flush_timeout_ms = max(0, int(flush_timeout_ms or 0))
        if clean_flush_timeout_ms > 0:
            self._flush_pending_session_save(timeout_ms=clean_flush_timeout_ms)
        filepath = self._resolve_active_filepath()
        archive_fn = getattr(self.service, "archive_book_chat_session", None)
        archived: dict[str, Any] = {}
        if filepath and callable(archive_fn) and (self.messages or self._display_messages):
            archived = self._archive_current_session(filepath, archive_fn)
        clear_book_session = getattr(self.service, "clear_book_chat_session", None)
        archive_already_cleared_persisted = bool(archived)
        if clear_persisted and filepath and callable(clear_book_session) and not archive_already_cleared_persisted:
            clear_book_session(filepath)
        self._clear_active_session_state()
        self._active_history_session_id = ""
        self._socratic_learning_unit = "page"
        self._reset_review_anki_snapshot(sync_state=False)
        if lock_entry:
            self._lock_session_entry()
        if not self._apply_archived_history_item_to_history_lists(archived):
            QTimer.singleShot(0, self._request_session_history_refresh_async)
        self._log_chat_ui_operation_if_slow(
            "end_session_clicked",
            started_at,
            threshold_ms=100,
            extra={
                "lock_entry": bool(lock_entry),
                "flush_timeout_ms": clean_flush_timeout_ms,
                "archived": bool(archived),
                "clear_persisted": bool(clear_persisted),
            },
        )

    def _ensure_review_tab_built(self) -> None:
        """首次访问 review tab 时延迟构建全部子 widget，避免 __init__ 时创建 25+ 个隐藏 widget。"""
        if self._review_tab_built:
            return
        self._review_tab_built = True
        self._build_review_tab_content()

    def _build_review_tab_content(self) -> None:
        layout = self._review_tab_layout
        # 移除末尾 stretch，插入 widget 后再加回
        if layout.count() > 0:
            last = layout.itemAt(layout.count() - 1)
            if last is not None and last.spacerItem() is not None:
                layout.takeAt(layout.count() - 1)

        self.btn_edit_exam_profile = QPushButton("编辑主档案")
        self.btn_edit_exam_profile.setProperty("llm_btn_role", "secondary")
        self.btn_edit_exam_profile.clicked.connect(self._on_edit_exam_profile_clicked)
        self.btn_edit_exam_profile.hide()
        self.btn_reset_exam_profile = QPushButton("重置考试档案")
        self.btn_reset_exam_profile.setProperty("llm_btn_role", "danger")
        self.btn_reset_exam_profile.clicked.connect(self._on_reset_exam_profile_clicked)
        self.btn_reset_exam_profile.hide()
        self.btn_bind_exam_workbook = QPushButton("绑定为习题分册")
        self.btn_bind_exam_workbook.setProperty("llm_btn_role", "secondary")
        self.btn_bind_exam_workbook.clicked.connect(self._on_bind_exam_workbook_clicked)
        self.exam_quick_action_label = QLabel("快捷操作")
        self.exam_quick_action_label.setProperty("llm_section_title", True)
        self.exam_quick_action_label.hide()
        self.btn_start_exam_practice = QPushButton("开始章节练习")
        self.btn_start_exam_practice.setProperty("llm_btn_role", "secondary")
        self.btn_start_exam_practice.clicked.connect(self._on_start_exam_practice_clicked)
        self.btn_start_exam_practice.hide()
        self.btn_open_exam_mistakes = QPushButton("错题本")
        self.btn_open_exam_mistakes.setProperty("llm_btn_role", "secondary")
        self.btn_open_exam_mistakes.clicked.connect(self._on_open_exam_mistakes_clicked)
        self.btn_open_exam_mistakes.hide()
        self.btn_export_exam_anki = QPushButton("导出 Anki")
        self.btn_export_exam_anki.setProperty("llm_btn_role", "secondary")
        self.btn_export_exam_anki.clicked.connect(self._on_export_exam_anki_clicked)
        self.btn_export_exam_anki.hide()
        self.btn_check_exam_anki = QPushButton("验证 Anki 连接")
        self.btn_check_exam_anki.setProperty("llm_btn_role", "secondary")
        self.btn_check_exam_anki.clicked.connect(self._on_check_exam_anki_clicked)
        self.lbl_exam_entry_status = QLabel("主档案创建和初始化由创建应试会话触发；已有主档案可在这里编辑信息。")
        self.lbl_exam_entry_status.setWordWrap(True)
        self.lbl_exam_entry_status.setProperty("llm_hint", True)

        review_result_row = QHBoxLayout()
        review_result_row.setSpacing(6)
        self.btn_review_result_correct = QPushButton("答对", self.review_tab)
        self.btn_review_result_correct.setProperty("llm_btn_role", "accent")
        self.btn_review_result_correct.setProperty("review_result", "correct")
        self.btn_review_result_correct.clicked.connect(self._on_review_result_clicked)
        self.btn_review_result_wrong = QPushButton("答错", self.review_tab)
        self.btn_review_result_wrong.setProperty("llm_btn_role", "danger")
        self.btn_review_result_wrong.setProperty("review_result", "wrong")
        self.btn_review_result_wrong.clicked.connect(self._on_review_result_clicked)
        self.btn_review_result_stuck = QPushButton("卡住", self.review_tab)
        self.btn_review_result_stuck.setProperty("llm_btn_role", "warn")
        self.btn_review_result_stuck.setProperty("review_result", "stuck")
        self.btn_review_result_stuck.clicked.connect(self._on_review_result_clicked)
        review_result_row.addWidget(self.btn_review_result_correct)
        review_result_row.addWidget(self.btn_review_result_wrong)
        review_result_row.addWidget(self.btn_review_result_stuck)
        self.btn_next_review_question = QPushButton("下一题", self.review_tab)
        self.btn_next_review_question.setProperty("llm_btn_role", "secondary")
        self.btn_next_review_question.clicked.connect(self._on_next_review_question_clicked)
        self.review_import_label = QLabel("外部数据与 Anki 联动")
        self.review_import_label.setProperty("llm_section_title", True)
        self.btn_select_review_results_csv = QPushButton("选择应试结果 CSV")
        self.btn_select_review_results_csv.setProperty("llm_btn_role", "secondary")
        self.btn_select_review_results_csv.clicked.connect(self._on_select_review_results_csv_clicked)
        self.lbl_review_results_csv_path = ExpandableTextRow(
            "应试结果 CSV", "应试结果 CSV: 未选择", self.review_tab, dialog_title="应试结果 CSV",
        )
        self.btn_import_review_results = QPushButton("导入应试结果 CSV")
        self.btn_import_review_results.setProperty("llm_btn_role", "accent")
        self.btn_import_review_results.clicked.connect(self._on_import_review_results_clicked)
        self.lbl_review_import_status = QLabel("尚未导入应试结果")
        self.lbl_review_import_status.setWordWrap(True)
        self.lbl_review_import_status.setProperty("llm_hint", True)
        self.review_snapshot_label = QLabel("Anki 联动快照")
        self.review_snapshot_label.setProperty("llm_section_title", True)
        self.btn_refresh_review_snapshot = QPushButton("读取 Anki 快照")
        self.btn_refresh_review_snapshot.setToolTip("手动读取 Anki 快照；不会阻塞闭卷回忆主流程")
        self.btn_refresh_review_snapshot.setProperty("llm_btn_role", "secondary")
        self.btn_refresh_review_snapshot.clicked.connect(self._on_refresh_review_snapshot_clicked)
        self.lbl_review_snapshot_status = QLabel("尚未读取 Anki 快照")
        self.lbl_review_snapshot_status.setWordWrap(True)
        self.lbl_review_snapshot_status.setProperty("llm_hint", True)
        self.deck_edit_label = QLabel("Anki 牌组工具")
        self.deck_edit_label.setProperty("llm_section_title", True)
        self.btn_create_anki_deck = QPushButton("创建牌组")
        self.btn_create_anki_deck.setProperty("llm_btn_role", "secondary")
        self.btn_create_anki_deck.clicked.connect(self._on_create_anki_deck_clicked)
        self.btn_rename_anki_deck = QPushButton("重命名")
        self.btn_rename_anki_deck.setToolTip("重命名牌组")
        self.btn_rename_anki_deck.setProperty("llm_btn_role", "secondary")
        self.btn_rename_anki_deck.clicked.connect(self._on_rename_anki_deck_clicked)
        self.btn_move_anki_cards = QPushButton("移动卡片")
        self.btn_move_anki_cards.setProperty("llm_btn_role", "secondary")
        self.btn_move_anki_cards.clicked.connect(self._on_move_anki_cards_clicked)
        self.lbl_deck_edit_status = QLabel("尚未执行牌组编辑")
        self.lbl_deck_edit_status.setWordWrap(True)
        self.lbl_deck_edit_status.setProperty("llm_hint", True)
        self.reference_materials_label = QLabel("参考资料导入")
        self.reference_materials_label.setProperty("llm_section_title", True)
        self.btn_import_reference_materials = QPushButton("导入参考资料")
        self.btn_import_reference_materials.setProperty("llm_btn_role", "secondary")
        self.btn_import_reference_materials.clicked.connect(self._on_import_reference_materials_clicked)
        self.lbl_reference_materials_status = ExpandableTextRow(
            "参考资料", "参考资料: 未导入", self.review_tab, dialog_title="参考资料",
        )

        for w in (
            self.btn_edit_exam_profile, self.btn_reset_exam_profile,
            self.exam_quick_action_label, self.btn_start_exam_practice,
            self.btn_open_exam_mistakes, self.btn_export_exam_anki,
            self.btn_review_result_correct, self.btn_review_result_wrong,
            self.btn_review_result_stuck, self.btn_next_review_question,
            self.review_import_label, self.btn_select_review_results_csv,
            self.lbl_review_results_csv_path, self.btn_import_review_results,
            self.lbl_review_import_status, self.review_snapshot_label,
            self.btn_refresh_review_snapshot, self.lbl_review_snapshot_status,
            self.deck_edit_label, self.btn_create_anki_deck,
            self.btn_rename_anki_deck, self.btn_move_anki_cards,
            self.lbl_deck_edit_status, self.reference_materials_label,
            self.btn_import_reference_materials, self.lbl_reference_materials_status,
        ):
            w.hide()

        layout.addWidget(self.btn_edit_exam_profile)
        layout.addWidget(self.btn_reset_exam_profile)
        layout.addWidget(self.btn_bind_exam_workbook)
        layout.addWidget(self.exam_quick_action_label)
        layout.addWidget(self.btn_start_exam_practice)
        layout.addWidget(self.btn_open_exam_mistakes)
        layout.addWidget(self.btn_export_exam_anki)
        layout.addWidget(self.btn_check_exam_anki)
        layout.addWidget(self.lbl_exam_entry_status)
        self.review_import_label.setToolTip(self.review_summary_label.text())
        layout.addStretch(1)

        self._refresh_exam_entry_state()

    def _ensure_library_tab_built(self) -> None:
        if self._library_tab_built:
            return
        self._library_tab_built = True
        self._build_library_tab_content()

    def _build_library_tab_content(self) -> None:
        layout = self._library_tab_layout
        if layout.count() > 0:
            last = layout.itemAt(layout.count() - 1)
            if last is not None and last.spacerItem() is not None:
                layout.takeAt(layout.count() - 1)

        self.library_tools_label = QLabel("资料与规则")
        self.library_tools_label.setProperty("llm_section_title", True)
        self.library_tools_label.setToolTip(self.library_summary_label.text())
        layout.addWidget(self.library_tools_label)
        layout.addWidget(self.btn_manage_global_skills)
        layout.addWidget(self.btn_manage_book_skills)
        layout.addWidget(SeparatorLine(self.library_tab))
        self.vector_binding_label = QLabel("向量库绑定")
        self.vector_binding_label.setProperty("llm_section_title", True)
        self.btn_bind_vector_library = QPushButton("绑定向量库")
        self.btn_bind_vector_library.setToolTip("绑定本地向量库")
        self.btn_bind_vector_library.setProperty("llm_btn_role", "secondary")
        self.btn_bind_vector_library.clicked.connect(self._on_bind_vector_library_clicked)
        self.lbl_vector_binding_status = ExpandableTextRow(
            "向量库", "向量库: 未绑定", self.library_tab, dialog_title="向量库绑定",
        )
        layout.addWidget(self.vector_binding_label)
        layout.addWidget(self.btn_bind_vector_library)
        layout.addWidget(self.lbl_vector_binding_status)
        layout.addWidget(SeparatorLine(self.library_tab))
        self.related_books_label = QLabel("关联书籍")
        self.related_books_label.setProperty("llm_section_title", True)
        self.lbl_related_books_summary = QLabel("当前未定位到书籍，无法管理关联书籍")
        self.lbl_related_books_summary.setWordWrap(True)
        self.lbl_related_books_summary.setProperty("llm_hint", True)
        self.btn_manage_related_books = QPushButton("关联书籍")
        self.btn_manage_related_books.setToolTip("管理关联书籍")
        self.btn_manage_related_books.setProperty("llm_btn_role", "secondary")
        self.btn_manage_related_books.clicked.connect(self._on_manage_related_books_clicked)
        layout.addWidget(self.related_books_label)
        layout.addWidget(self.lbl_related_books_summary)
        layout.addWidget(self.btn_manage_related_books)
        layout.addWidget(SeparatorLine(self.library_tab))
        self.agent_label = QLabel("知识库")
        self.agent_label.setProperty("llm_section_title", True)
        self.btn_manage_knowledge_bases = QPushButton("知识库管理")
        self.btn_manage_knowledge_bases.setToolTip("管理知识库")
        self.btn_manage_knowledge_bases.setProperty("llm_btn_role", "secondary")
        self.btn_manage_knowledge_bases.clicked.connect(self._on_manage_knowledge_bases_clicked)
        layout.addWidget(self.agent_label)
        layout.addWidget(self.btn_manage_knowledge_bases)
        layout.addWidget(SeparatorLine(self.library_tab))

        # ── 资源目录（每本书隔离的 LLM 可读写目录） ──
        self.resource_dir_label = QLabel("资源目录")
        self.resource_dir_label.setProperty("llm_section_title", True)
        layout.addWidget(self.resource_dir_label)

        self._resource_dir_hint = QLabel("指定一个目录，LLM 可读写其中的 markdown 文件。每本书独立配置。")
        self._resource_dir_hint.setProperty("llm_hint", True)
        self._resource_dir_hint.setWordWrap(True)
        layout.addWidget(self._resource_dir_hint)

        resource_path_row = QHBoxLayout()
        resource_path_row.setContentsMargins(0, 0, 0, 0)
        resource_path_row.setSpacing(8)
        self._resource_dir_input = QLineEdit()
        self._resource_dir_input.setPlaceholderText("未配置 — 点击「浏览」选择目录...")
        self._resource_dir_input.setReadOnly(True)
        self._resource_dir_input.setProperty("llm_btn_role", "normal")
        self.btn_browse_resource_dir = QPushButton("浏览")
        self.btn_browse_resource_dir.setProperty("llm_btn_role", "secondary")
        self.btn_browse_resource_dir.setFixedWidth(64)
        self.btn_browse_resource_dir.clicked.connect(self._on_browse_resource_dir)
        resource_path_row.addWidget(self._resource_dir_input, 1)
        resource_path_row.addWidget(self.btn_browse_resource_dir)
        layout.addLayout(resource_path_row)

        self._resource_dir_status = QLabel("")
        self._resource_dir_status.setProperty("llm_hint", True)
        self._resource_dir_status.setWordWrap(True)
        layout.addWidget(self._resource_dir_status)

        self._resource_dir_toggle = QCheckBox("启用")
        self._resource_dir_toggle.setStyleSheet("color: #d1d5db; font-size: 11px;")
        self._resource_dir_toggle.stateChanged.connect(self._on_resource_dir_toggle_changed)
        layout.addWidget(self._resource_dir_toggle)

        layout.addStretch(1)

        self._refresh_vector_binding_state()
        self._refresh_related_books_state()
        self._load_resource_dir_state()

    def _refresh_review_entry_state(self, *, rebuild_if_empty: bool = False):

        self._normalize_active_review_queue_state()
        filepath = self._resolve_active_filepath()
        get_review_state_fn = getattr(self.service, "get_review_state", None)
        get_candidates_fn = getattr(self.service, "get_question_candidates", None)
        candidates: list[dict[str, Any]] = []
        if filepath and callable(get_review_state_fn):
            try:
                review_state = get_review_state_fn(
                    filepath,
                    max_queue_items=12,
                    rebuild_if_empty=bool(rebuild_if_empty),
                )
            except Exception:
                review_state = {}
            if isinstance(review_state, dict):
                queue_items = review_state.get("queue", [])
                if isinstance(queue_items, list):
                    candidates = [dict(item) for item in queue_items if isinstance(item, dict)]
        if filepath and callable(get_candidates_fn) and not candidates:
            try:
                loaded = get_candidates_fn(filepath, max_items=6)
            except Exception:
                loaded = []
            if isinstance(loaded, list):
                candidates = [dict(item) for item in loaded if isinstance(item, dict)]
        self._review_question_candidates = candidates

        if not filepath:
            self.lbl_review_entry_summary.setText("当前未定位到书籍，无法加载应试候选题")
            self.btn_open_review_entry.setEnabled(False)
            self._update_review_queue_controls()
            return

        if not candidates:
            if self.current_conversation_mode() == "exam":
                self.lbl_review_entry_summary.setText("当前书还没有可闭卷回忆的候选题，继续对话后会逐步沉淀")
            else:
                self.lbl_review_entry_summary.setText("切到应试模式后，可从当前书的候选题进入闭卷回忆")
            self.btn_open_review_entry.setEnabled(False)
            self._update_review_queue_controls()
            return

        first_question = str(candidates[0].get("question", "") or "").strip()
        summary = f"当前书可应试回忆 {len(candidates)} 条队列项"
        if first_question:
            summary = f"{summary}\n例如：{first_question}"
        self.lbl_review_entry_summary.setText(summary)
        self.btn_open_review_entry.setEnabled(True)
        self._update_review_queue_controls()

    def _reset_review_anki_snapshot(self, *, sync_state: bool = True):
        self._review_anki_snapshot = {}
        if isinstance(self.context_payload, dict):
            self.context_payload.pop("review_anki_snapshot", None)
        self._update_review_snapshot_status_label()
        if sync_state:
            self._sync_chat_state()

    def _update_review_snapshot_status_label(self):
        label = getattr(self, "lbl_review_snapshot_status", None)
        if label is None:
            return
        snapshot = self._review_anki_snapshot if isinstance(self._review_anki_snapshot, dict) else {}
        if not snapshot:
            label.setText("尚未读取 Anki 快照")
            return
        ok = bool(snapshot.get("ok", False))
        source = str(snapshot.get("source", "") or "unknown")
        message = str(snapshot.get("message", "") or "")
        summary = snapshot.get("summary", {}) if isinstance(snapshot.get("summary"), dict) else {}
        deck_count = int(summary.get("deck_count", 0) or 0)
        reviewed_today = int(summary.get("reviewed_today", 0) or 0)
        prefix = "已读取" if ok else "读取失败"
        text = f"{prefix} Anki 快照（source={source}，deck={deck_count}，today={reviewed_today}）"
        if message:
            text = f"{text}\n{message}"
        label.setText(text)

    def _ensure_review_anki_snapshot_loaded(self, *, force_refresh: bool = False):
        if self.current_conversation_mode() != "exam":
            return
        if (not force_refresh) and bool(self._review_anki_snapshot.get("loaded_once", False)):
            return

        fetch_fn = getattr(self.service, "fetch_anki_review_snapshot", None)
        if not callable(fetch_fn):
            self._review_anki_snapshot = {
                "ok": False,
                "loaded_once": True,
                "source": "none",
                "summary": {},
                "deck_meta": [],
                "message": "当前服务未提供 Anki 快照能力",
            }
            self._update_review_snapshot_status_label()
            self._sync_chat_state()
            return

        runtime_payload = self._build_runtime_context_payload()
        try:
            result = fetch_fn(runtime_payload, max_items=20)
            if isinstance(result, tuple) and len(result) >= 3:
                ok = bool(result[0])
                message = str(result[1] or "")
                payload = result[2] if isinstance(result[2], dict) else {}
            else:
                ok = False
                message = "读取应试快照返回了无效结果"
                payload = {}
        except Exception as exc:
            ok = False
            message = self._format_anki_error_message(exc, action="读取应试快照")
            payload = {}

        snapshot = dict(payload) if isinstance(payload, dict) else {}
        snapshot["ok"] = bool(ok)
        snapshot["message"] = str(message or snapshot.get("message", ""))
        snapshot["loaded_once"] = True
        if "summary" not in snapshot or not isinstance(snapshot.get("summary"), dict):
            snapshot["summary"] = {}
        if "deck_meta" not in snapshot or not isinstance(snapshot.get("deck_meta"), list):
            snapshot["deck_meta"] = []
        self._review_anki_snapshot = snapshot
        self._update_review_snapshot_status_label()
        self._sync_chat_state()

    def _review_anki_snapshot_needs_load(self, *, force_refresh: bool = False) -> bool:
        if self.current_conversation_mode() != "exam":
            return False
        return bool(force_refresh)

    def _normalize_review_anki_snapshot_result(self, ok: bool, message: str, payload: dict | None) -> dict[str, Any]:
        snapshot = dict(payload) if isinstance(payload, dict) else {}
        snapshot["ok"] = bool(ok)
        snapshot["message"] = str(message or snapshot.get("message", ""))
        snapshot["loaded_once"] = True
        if "summary" not in snapshot or not isinstance(snapshot.get("summary"), dict):
            snapshot["summary"] = {}
        if "deck_meta" not in snapshot or not isinstance(snapshot.get("deck_meta"), list):
            snapshot["deck_meta"] = []
        return snapshot

    def _start_review_anki_snapshot_worker(self, *, callback=None, force_refresh: bool = False) -> bool:
        if not self._review_anki_snapshot_needs_load(force_refresh=force_refresh):
            if callable(callback):
                callback()
            return False
        if callable(callback):
            self._review_snapshot_callbacks.append(callback)
        worker = self._review_snapshot_worker
        if isinstance(worker, ReviewAnkiSnapshotWorker) and worker.isRunning():
            return True

        runtime_payload = self._build_runtime_context_payload()
        worker = ReviewAnkiSnapshotWorker(self.service, runtime_payload, max_items=20)
        worker.setObjectName("review-anki-snapshot")
        worker.resultReady.connect(self._on_review_anki_snapshot_worker_result)
        worker.finished.connect(self._on_review_anki_snapshot_worker_finished)
        self._review_snapshot_worker = worker
        worker.start()
        return True

    def _on_review_anki_snapshot_worker_result(self, ok: bool, message: str, payload: dict):
        self._review_anki_snapshot = self._normalize_review_anki_snapshot_result(ok, message, payload)
        self._update_review_snapshot_status_label()
        self._sync_chat_state()
        callbacks = list(self._review_snapshot_callbacks)
        self._review_snapshot_callbacks = []
        for callback in callbacks:
            if not callable(callback):
                continue
            try:
                callback()
            except Exception:
                pass

    def _on_review_anki_snapshot_worker_finished(self):
        worker = self.sender()
        if isinstance(worker, ReviewAnkiSnapshotWorker):
            try:
                worker.deleteLater()
            except RuntimeError:
                pass
        if worker is self._review_snapshot_worker:
            self._review_snapshot_worker = None

    def _parse_service_tuple_result(self, result, *, fallback_message: str) -> tuple[bool, str, dict]:
        if isinstance(result, tuple) and len(result) >= 3:
            ok = bool(result[0])
            message = str(result[1] or fallback_message)
            payload = result[2] if isinstance(result[2], dict) else {}
            return ok, message, payload
        return False, fallback_message, {}

    def _format_anki_error_message(self, exc: Exception, *, action: str) -> str:
        raw = str(exc or "").strip()
        lower_raw = raw.lower()
        if (
            "10061" in raw
            or "connection refused" in lower_raw
            or "积极拒绝" in raw
            or "无法连接" in raw
        ):
            return f"{action}失败：无法连接 AnkiConnect（127.0.0.1:8765）。请先启动 Anki 并启用 AnkiConnect 插件。"
        if raw:
            return f"{action}失败：{raw}"
        return f"{action}失败：未知错误"

    def _on_refresh_review_snapshot_clicked_sync_legacy(self):
        snapshot_label = self.lbl_review_snapshot_status
        if not isinstance(snapshot_label, QLabel):
            return
        if self.current_conversation_mode() != "exam":
            snapshot_label.setText("请先切换到应试模式再读取 Anki 快照")
            return
        try:
            self._ensure_review_anki_snapshot_loaded(force_refresh=True)
        except Exception as exc:
            message = self._format_anki_error_message(exc, action="读取应试快照")
            snapshot_label.setText(message)
            self._append_message("system", message)
            return
        self._update_review_snapshot_status_label()
        message = str((self._review_anki_snapshot or {}).get("message", "") or "已手动刷新 Anki 快照")
        self._append_message("system", message)

    def _on_refresh_review_snapshot_clicked(self):
        snapshot_label = self.lbl_review_snapshot_status
        if not isinstance(snapshot_label, QLabel):
            return
        if self.current_conversation_mode() != "exam":
            snapshot_label.setText("请先切换到应试模式再读取 Anki 快照")
            return
        snapshot_label.setText("正在读取 Anki 快照...")

        def _append_refresh_result():
            self._update_review_snapshot_status_label()
            message = str((self._review_anki_snapshot or {}).get("message", "") or "已手动刷新 Anki 快照")
            self._append_message("system", message)

        self._start_review_anki_snapshot_worker(callback=_append_refresh_result, force_refresh=True)

    def _on_create_anki_deck_clicked(self):
        deck_label = self.lbl_deck_edit_status
        if not isinstance(deck_label, QLabel):
            return
        create_fn = getattr(self.service, "create_anki_deck", None)
        if not callable(create_fn):
            deck_label.setText("当前服务未提供创建牌组能力")
            return
        deck_name, accepted = QInputDialog.getText(self, "创建牌组", "请输入新牌组名称：")
        if not accepted:
            return
        try:
            service_result = create_fn(str(deck_name or "").strip())
        except Exception as exc:
            message = self._format_anki_error_message(exc, action="创建牌组")
            deck_label.setText(message)
            self._append_message("system", message)
            return
        ok, message, _payload = self._parse_service_tuple_result(
            service_result,
            fallback_message="创建牌组返回了无效结果",
        )
        deck_label.setText(message)
        self._append_message("system", message)
        if ok:
            try:
                self._ensure_review_anki_snapshot_loaded(force_refresh=True)
            except Exception:
                pass

    def _on_rename_anki_deck_clicked(self):
        deck_label = self.lbl_deck_edit_status
        if not isinstance(deck_label, QLabel):
            return
        rename_fn = getattr(self.service, "rename_anki_deck", None)
        if not callable(rename_fn):
            deck_label.setText("当前服务未提供重命名牌组能力")
            return
        old_name, accepted_old = QInputDialog.getText(self, "重命名牌组", "请输入原牌组名称：")
        if not accepted_old:
            return
        new_name, accepted_new = QInputDialog.getText(self, "重命名牌组", "请输入新牌组名称：")
        if not accepted_new:
            return
        try:
            service_result = rename_fn(str(old_name or "").strip(), str(new_name or "").strip())
        except Exception as exc:
            message = self._format_anki_error_message(exc, action="重命名牌组")
            deck_label.setText(message)
            self._append_message("system", message)
            return
        ok, message, _payload = self._parse_service_tuple_result(
            service_result,
            fallback_message="重命名牌组返回了无效结果",
        )
        deck_label.setText(message)
        self._append_message("system", message)
        if ok:
            try:
                self._ensure_review_anki_snapshot_loaded(force_refresh=True)
            except Exception:
                pass

    def _on_move_anki_cards_clicked(self):
        deck_label = self.lbl_deck_edit_status
        if not isinstance(deck_label, QLabel):
            return
        move_fn = getattr(self.service, "move_anki_cards_to_deck", None)
        if not callable(move_fn):
            deck_label.setText("当前服务未提供移动卡片能力")
            return
        card_ids_text, accepted_ids = QInputDialog.getText(self, "移动卡片", "请输入 card id（逗号分隔）：")
        if not accepted_ids:
            return
        target_deck, accepted_deck = QInputDialog.getText(self, "移动卡片", "请输入目标牌组名称：")
        if not accepted_deck:
            return
        normalized_ids: list[int] = []
        for token in re.split(r"[\s,]+", str(card_ids_text or "").strip()):
            if not token:
                continue
            try:
                card_id = int(token)
            except Exception:
                continue
            if card_id > 0:
                normalized_ids.append(card_id)
        try:
            service_result = move_fn(normalized_ids, str(target_deck or "").strip())
        except Exception as exc:
            message = self._format_anki_error_message(exc, action="移动卡片")
            deck_label.setText(message)
            self._append_message("system", message)
            return
        ok, message, _payload = self._parse_service_tuple_result(
            service_result,
            fallback_message="移动卡片返回了无效结果",
        )
        deck_label.setText(message)
        self._append_message("system", message)
        if ok:
            try:
                self._ensure_review_anki_snapshot_loaded(force_refresh=True)
            except Exception:
                pass

    def _on_open_review_entry_clicked(self):
        filepath = self._resolve_active_filepath()
        if not filepath:
            self._append_message("system", "当前未打开书籍，无法进入应试入口")
            return

        self._refresh_review_entry_state(rebuild_if_empty=True)
        dlg = ReviewQuestionPickerDialog(
            self,
            self.service,
            filepath,
            candidates=self._review_question_candidates,
            jump_to_page_handler=self._jump_to_review_page,
        )
        if dlg.exec() != int(QDialog.DialogCode.Accepted):
            return
        if not isinstance(dlg.selected_candidate, dict):
            return
        if dlg.selected_queue:
            self._start_review_queue(dlg.selected_queue)
            return
        self._start_review_question(dlg.selected_candidate)

    def _normalize_active_review_queue_state(self):
        current_filepath = self._resolve_active_filepath()
        if current_filepath and self._active_review_queue_book and self._active_review_queue_book != current_filepath:
            self._active_review_queue = []
            self._active_review_queue_index = 0
            self._review_item_results = {}

        normalized_queue: list[dict[str, Any]] = []
        for item in self._active_review_queue:
            if not isinstance(item, dict):
                continue
            question = str(item.get("question", "") or "").strip()
            if not question:
                continue
            normalized_queue.append(dict(item))
        self._active_review_queue = normalized_queue
        valid_item_ids = {
            str(item.get("id", "") or "").strip()
            for item in self._active_review_queue
            if isinstance(item, dict) and str(item.get("id", "") or "").strip()
        }
        self._review_item_results = {
            item_id: result
            for item_id, result in self._review_item_results.items()
            if item_id in valid_item_ids and result in self.REVIEW_RESULT_LABELS
        }
        if self._active_review_queue:
            self._active_review_queue_index = max(0, min(self._active_review_queue_index, len(self._active_review_queue) - 1))
            if current_filepath:
                self._active_review_queue_book = current_filepath
        else:
            self._active_review_queue_index = 0
            self._active_review_queue_book = ""

    def _current_review_queue_item(self) -> dict[str, Any] | None:
        self._normalize_active_review_queue_state()
        if not self._active_review_queue:
            return None
        return dict(self._active_review_queue[self._active_review_queue_index])

    def _build_review_state_snapshot(self, last_started_at: float = 0.0) -> dict[str, Any]:
        self._normalize_active_review_queue_state()
        active_item_id = ""
        if self._active_review_queue:
            active_item_id = str(self._active_review_queue[self._active_review_queue_index].get("id", "") or "").strip()
        completed_item_ids = [
            str(item.get("id", "") or "").strip()
            for item in self._active_review_queue[: self._active_review_queue_index]
            if isinstance(item, dict) and str(item.get("id", "") or "").strip()
        ]
        session_stats = self._build_review_session_stats()
        return {
            "queue": [dict(item) for item in self._active_review_queue if isinstance(item, dict)],
            "current_index": int(self._active_review_queue_index or 0),
            "active_item_id": active_item_id,
            "last_started_at": float(last_started_at or 0.0),
            "completed_item_ids": completed_item_ids,
            "session_started_at": float(last_started_at or 0.0),
            "session_stats": session_stats,
        }

    def _build_review_session_stats(self) -> dict[str, int]:
        stats = {"correct": 0, "wrong": 0, "stuck": 0}
        valid_item_ids = {
            str(item.get("id", "") or "").strip()
            for item in self._active_review_queue
            if isinstance(item, dict) and str(item.get("id", "") or "").strip()
        }
        for item_id, result in self._review_item_results.items():
            clean_item_id = str(item_id or "").strip()
            clean_result = str(result or "").strip().lower()
            if clean_item_id in valid_item_ids and clean_result in stats:
                stats[clean_result] += 1
        return stats

    def _persist_review_queue_state(self, *, record_history: bool = False):
        filepath = self._resolve_active_filepath()
        save_review_state_fn = getattr(self.service, "save_review_state", None)
        if not filepath or not callable(save_review_state_fn):
            self._sync_chat_state()
            return

        now_ts = time.time() if record_history else 0.0
        review_state = self._build_review_state_snapshot(last_started_at=now_ts)
        history_item = None
        if record_history and self._active_review_queue:
            current_item = self._active_review_queue[self._active_review_queue_index]
            history_item = {
                "item_id": str(current_item.get("id", "") or "").strip(),
                "event": "asked",
                "concept_id": str(current_item.get("concept_id", "") or "").strip(),
                "concept_text": str(current_item.get("concept_text", "") or current_item.get("selected_text", "") or "").strip(),
                "question": str(current_item.get("question", "") or "").strip(),
                "type": str(current_item.get("type", "review_prompt") or "review_prompt").strip().lower(),
                "page": current_item.get("page"),
                "ts": now_ts,
            }
        try:
            saved_state = save_review_state_fn(filepath, review_state, history_item=history_item)
        except Exception:
            saved_state = {}
        if isinstance(saved_state, dict):
            queue_items = saved_state.get("queue", [])
            if isinstance(queue_items, list):
                self._active_review_queue = [dict(item) for item in queue_items if isinstance(item, dict)]
            try:
                self._active_review_queue_index = int(saved_state.get("current_index", 0) or 0)
            except Exception:
                self._active_review_queue_index = 0
        self._normalize_active_review_queue_state()
        self._sync_chat_state()

    def _on_review_result_clicked(self):
        sender = self.sender()
        outcome = str(sender.property("review_result") or "").strip().lower() if isinstance(sender, QPushButton) else ""
        self._record_review_result(outcome)

    def _record_review_result(self, outcome: str):
        if outcome not in self.REVIEW_RESULT_LABELS:
            return
        if self._is_loading:
            return
        current_item = self._current_review_queue_item()
        if not isinstance(current_item, dict):
            return

        item_id = str(current_item.get("id", "") or "").strip()
        if item_id and self._review_item_results.get(item_id):
            self._update_review_queue_controls()
            return

        filepath = self._resolve_active_filepath()
        save_review_state_fn = getattr(self.service, "save_review_state", None)
        if not filepath or not callable(save_review_state_fn):
            return

        now_ts = time.time()
        review_state = self._build_review_state_snapshot(last_started_at=0.0)
        history_item = {
            "item_id": item_id,
            "event": outcome,
            "concept_id": str(current_item.get("concept_id", "") or "").strip(),
            "concept_text": str(current_item.get("concept_text", "") or current_item.get("selected_text", "") or "").strip(),
            "question": str(current_item.get("question", "") or "").strip(),
            "type": str(current_item.get("type", "review_prompt") or "review_prompt").strip().lower(),
            "page": current_item.get("page"),
            "ts": now_ts,
        }
        try:
            saved_state = save_review_state_fn(filepath, review_state, history_item=history_item)
        except Exception:
            saved_state = {}
        if isinstance(saved_state, dict):
            queue_items = saved_state.get("queue", [])
            if isinstance(queue_items, list):
                self._active_review_queue = [dict(item) for item in queue_items if isinstance(item, dict)]
            try:
                self._active_review_queue_index = int(saved_state.get("current_index", 0) or 0)
            except Exception:
                self._active_review_queue_index = 0
        if item_id:
            self._review_item_results[item_id] = outcome
        self._normalize_active_review_queue_state()
        self._update_review_queue_controls()
        self._sync_chat_state()

    def _update_review_queue_controls(self):
        self._ensure_review_tab_built()
        self._normalize_active_review_queue_state()
        # snapshot buttons that may still be None if the tab was never built
        btn_next = self.btn_next_review_question
        btn_correct = self.btn_review_result_correct
        btn_wrong = self.btn_review_result_wrong
        btn_stuck = self.btn_review_result_stuck
        if not self._active_review_queue:
            self.lbl_review_queue_status.setText("当前未开始闭卷回忆")
            self.lbl_review_result_status.setText("本题标记：未标记")
            if isinstance(btn_next, QPushButton):
                btn_next.setEnabled(False)
            if isinstance(btn_correct, QPushButton):
                btn_correct.setEnabled(False)
            if isinstance(btn_wrong, QPushButton):
                btn_wrong.setEnabled(False)
            if isinstance(btn_stuck, QPushButton):
                btn_stuck.setEnabled(False)
            return

        total = len(self._active_review_queue)
        current = min(self._active_review_queue_index + 1, total)
        current_item = self._active_review_queue[self._active_review_queue_index]
        current_item_id = str(current_item.get("id", "") or "").strip()
        current_result = self._review_item_results.get(current_item_id, "")
        current_question = str(current_item.get("question", "") or "").strip()
        suffix = "（已到最后一题）" if self._active_review_queue_index >= total - 1 else ""
        stats = self._build_review_session_stats()
        summary = (
            f"闭卷回忆 {current}/{total}{suffix}\n"
            f"本轮：答对 {stats['correct']}，答错 {stats['wrong']}，卡住 {stats['stuck']}"
        )
        if current_question:
            summary = f"{summary}\n当前：{current_question}"
        self.lbl_review_queue_status.setText(summary)
        if current_result in self.REVIEW_RESULT_LABELS:
            self.lbl_review_result_status.setText(f"本题标记：已标记为{self.REVIEW_RESULT_LABELS[current_result]}")
        else:
            self.lbl_review_result_status.setText("本题标记：未标记")
        can_advance = (not self._is_loading) and self.current_conversation_mode() == "exam" and self._active_review_queue_index < total - 1
        if isinstance(btn_next, QPushButton):
            btn_next.setEnabled(can_advance)
        can_mark = (not self._is_loading) and self.current_conversation_mode() == "exam" and bool(current_item_id) and not current_result
        if isinstance(btn_correct, QPushButton):
            btn_correct.setEnabled(can_mark)
        if isinstance(btn_wrong, QPushButton):
            btn_wrong.setEnabled(can_mark)
        if isinstance(btn_stuck, QPushButton):
            btn_stuck.setEnabled(can_mark)

    def _start_review_queue(self, queue_items: list[dict[str, Any]]):
        normalized_queue = [
            dict(item)
            for item in list(queue_items or [])
            if isinstance(item, dict) and str(item.get("question", "") or "").strip()
        ]
        if not normalized_queue:
            self._append_message("system", "当前筛选结果为空，无法开始闭卷回忆")
            return

        self._active_review_queue = normalized_queue
        self._active_review_queue_index = 0
        self._active_review_queue_book = self._resolve_active_filepath()
        self._review_item_results = {}
        self._normalize_active_review_queue_state()
        self._update_review_queue_controls()
        self._ask_current_review_queue_item()

    def _ask_current_review_queue_item(self):
        self._normalize_active_review_queue_state()
        if not self._active_review_queue:
            self._append_message("system", "当前没有可继续的应试队列")
            return
        current_item = self._active_review_queue[self._active_review_queue_index]
        question = str(current_item.get("question", "") or "").strip()
        if not question:
            self._append_message("system", "当前应试题为空，无法继续")
            return

        selected_text = str(current_item.get("selected_text", "") or "").strip()
        source_excerpt = str(current_item.get("source_excerpt", "") or "").strip()
        if selected_text:
            self.selected_text = selected_text
        elif source_excerpt:
            self.selected_text = source_excerpt

        if self.current_conversation_mode() != "exam" and self._has_active_conversation_content():
            self._on_end_session_clicked(lock_entry=False)
            self._unlock_session_entry()

        self._active_history_session_id = ""
        self._set_conversation_mode("exam", persist_default=False, rebuild_prompt=False)
        self._persist_review_queue_state(record_history=True)
        self._update_review_queue_controls()
        self._show_current_review_question(question)

    def _show_current_review_question(self, question: str):
        clean_question = str(question or "").strip()
        if not clean_question:
            return
        self._refresh_current_page_context()
        self.context_payload = self._build_runtime_context_payload()
        if not self.messages:
            system_prompt = self.service.build_system_prompt(self.selected_text, self.context_payload)
            self.messages = [{"role": "system", "content": system_prompt}]
        elif isinstance(self.messages[0], dict) and str(self.messages[0].get("role", "") or "").strip() == "system":
            try:
                self.messages[0]["content"] = self.service.build_system_prompt(self.selected_text, self.context_payload)
            except Exception:
                pass
        self.messages.append({"role": "assistant", "content": clean_question})
        self._append_message("assistant", clean_question, persist=True)
        self.input_edit.clear()
        self.input_edit.setPlaceholderText("输入你的闭卷回答，发送后我会指出覆盖点和漏点")

    def _jump_to_review_page(self, page: int):
        if not callable(self._action_handler):
            return
        try:
            display_page = int(page)
        except Exception:
            return
        if display_page <= 0:
            return
        self._action_handler({"type": "jump_page", "page": display_page})

    def _on_next_review_question_clicked(self):
        self._normalize_active_review_queue_state()
        if self._is_loading:
            return
        if not self._active_review_queue:
            self._append_message("system", "当前没有活跃的应试队列")
            return
        if self._active_review_queue_index >= len(self._active_review_queue) - 1:
            self._append_message("system", "当前应试队列已到最后一题")
            self._update_review_queue_controls()
            return
        self._active_review_queue_index += 1
        self._ask_current_review_queue_item()

    def _start_review_question(self, candidate: dict[str, Any]):
        self._start_review_queue([dict(candidate)])

    def _on_draft_text_changed(self, text: str):
        self.chat_state.draft_input = str(text or "")
        # 防抖保存草稿（2秒无输入后持久化）
        if hasattr(self, "_draft_save_timer"):
            self._draft_save_timer.start()

    def _on_chat_scroll_changed(self, value: int):
        self.chat_state.scroll_anchor = int(value or 0)
        # 用户滚动到底部附近时，恢复自动滚动（流式输出期间）
        if not getattr(self, "_is_loading", False):
            return
        bar = self.chat_scroll.verticalScrollBar()
        distance_from_bottom = bar.maximum() - int(value or 0)
        # 距离底部 200px 以内视为"已到底部"，恢复自动滚动
        if distance_from_bottom <= 200:
            self._runtime_auto_scroll_enabled = True

    def _mark_chat_user_scroll_interaction(self):
        if int(getattr(self, "_programmatic_chat_scroll_depth", 0) or 0) > 0:
            return
        if getattr(self, "_pending_scroll_target", None) is not None:
            self._pending_scroll_target = None
        # 只有在回复文本已开始显示后，用户滚动才打断自动滚动
        has_streaming_content = (
            hasattr(self, '_streaming_buffer')
            and self._streaming_buffer
        )
        if getattr(self, "_is_loading", False) and has_streaming_content:
            self._runtime_auto_scroll_enabled = False

    def _refresh_agents(self):
        if not hasattr(self.service, "repository"):
            return
            
        current_agent_id = self.combo_book_agent.currentData()
        self.combo_book_agent.blockSignals(True)
        self.combo_book_agent.clear()
        
        icon_path = get_resource_path("assets/no_agent.svg")
        self.combo_book_agent.addItem(QIcon(icon_path), "", "")
        
        agents = self.service.repository.get_book_agents()
        for a in agents:
            self.combo_book_agent.addItem(a.name, a.id)
            
        idx = self.combo_book_agent.findData(current_agent_id)
        if idx >= 0:
            self.combo_book_agent.setCurrentIndex(idx)
        else:
            self.combo_book_agent.setCurrentIndex(0)
            
        self.combo_book_agent.blockSignals(False)
        self._update_book_agent_combo_visual_state()

    def _on_book_agent_changed(self, index: int):
        self._update_book_agent_combo_visual_state()

    def _update_book_agent_combo_visual_state(self):
        if not hasattr(self, "combo_book_agent"):
            return
        combo = self.combo_book_agent
        selected = bool(str(combo.currentData() or "").strip())
        combo.setProperty("book_agent_selected", selected)
        combo.style().unpolish(combo)
        combo.style().polish(combo)
        combo.update()

    def _resolve_chat_preference_book(self):
        repository = getattr(self.service, "repository", None)
        if repository is None:
            return None

        book_id = ""
        if isinstance(self.context_payload, dict):
            book_id = str(self.context_payload.get("book_id", "") or "").strip()
        if book_id:
            get_by_id = getattr(repository, "get_book_by_id", None)
            if callable(get_by_id):
                try:
                    book = get_by_id(book_id)
                    if book:
                        return book
                except Exception:
                    pass

        filepath = ""
        if isinstance(self.context_payload, dict):
            filepath = str(self.context_payload.get("filepath", "") or "").strip()
        if not filepath:
            filepath = str(self._resolve_active_filepath() or "").strip()
        if filepath:
            get_book = getattr(repository, "get_book", None)
            if callable(get_book):
                try:
                    return get_book(filepath)
                except Exception:
                    return None
        return None

    def _on_manage_knowledge_bases_clicked(self):
        dlg = KnowledgeBaseManagerDialog(self, self.service)
        dlg.exec()
        if dlg.changed:
            self._refresh_agents()

    def _refresh_chat_models(self):
        self.combo_chat_model.blockSignals(True)
        self.combo_chat_model.clear()
        
        settings = self.service.repository.get_llm_settings()
        book = self._resolve_chat_preference_book()
        if book is not None:
            preferred_model = str(getattr(book, "selected_chat_model", "") or "").strip()
        else:
            preferred_model = str(getattr(self.chat_state, "selected_chat_model", "") or "").strip()

        main_model = ""
        resolve_primary = getattr(self.service, "_resolve_primary_channel", None)
        if callable(resolve_primary):
            try:
                primary_channel = resolve_primary()
                main_model = str(getattr(primary_channel, "model", "") or "").strip()
            except Exception:
                main_model = ""
        if not main_model:
            main_model = (
                str(getattr(settings, "byok_model", "") or "").strip()
                or str(getattr(settings, "model", "") or "").strip()
                or "gpt-4o-mini"
            )
        self.combo_chat_model.addItem(main_model, "main")
        
        if getattr(settings, "differential_enabled", False):
            diff_func = getattr(settings, "differential_function", "")
            if diff_func == "chat_candidate":
                diff_model = getattr(settings, "differential_model", "")
                if diff_model:
                    self.combo_chat_model.addItem(diff_model, "differential")
            for diff in getattr(settings, "differential_models", []):
                if not isinstance(diff, dict):
                    continue
                model_id = str(diff.get("model", "") or "").strip()
                func = str(diff.get("function", "") or "").strip()
                if func == "chat_candidate" and model_id:
                    model_key = f"differential_{model_id}"
                    if self.combo_chat_model.findData(model_key) < 0 and self.combo_chat_model.findText(model_id) < 0:
                        self.combo_chat_model.addItem(model_id, model_key)

        target_index = self.combo_chat_model.findData(preferred_model) if preferred_model else -1
        if target_index < 0:
            target_index = 0 if self.combo_chat_model.count() > 0 else -1
        if target_index >= 0:
            self.combo_chat_model.setCurrentIndex(target_index)
            current_model_key = str(self.combo_chat_model.itemData(target_index) or "main").strip() or "main"
            self.chat_state.selected_chat_model = current_model_key

        self.combo_chat_model.blockSignals(False)

    def _get_tool_capability_mode_from_settings(self) -> str:
        repository = getattr(self.service, "repository", None)
        settings = None
        get_settings = getattr(repository, "get_llm_settings", None) if repository is not None else None
        if callable(get_settings):
            try:
                settings = get_settings()
            except Exception:
                settings = None
        return normalize_tool_capability_mode(getattr(settings, "tool_capability_mode", "manual"))

    def _refresh_tool_capability_mode_combo(self):
        if not hasattr(self, "combo_tool_capability_mode"):
            return
        mode = self._get_tool_capability_mode_from_settings()
        # 如果 context_payload 标记了专家模式，UI 显示"专家模式"
        ctx = getattr(self, "context_payload", None)
        if isinstance(ctx, dict) and ctx.get("_expert_mode"):
            mode = "expert"
        index = self.combo_tool_capability_mode.findData(mode)
        self._tool_capability_mode_updating = True
        try:
            self.combo_tool_capability_mode.setCurrentIndex(max(0, index))
        finally:
            self._tool_capability_mode_updating = False

    def _on_auto_page_text_toggled(self, checked: bool) -> None:
        self._auto_include_page_text = bool(checked)
        if checked:
            accent = ThemeEngine.sanitize_user_color(ThemeEngine.get_runtime_accent_color(self), "#4f86f7")
            accent_soft = ThemeEngine._rgba(accent, 0.14)
            self.btn_auto_page_text.setStyleSheet(
                f"QPushButton {{ background: {accent_soft}; color: {accent}; border: 1px solid {accent}; font-weight: 600; font-size: 12px; }}"
                f"QPushButton:hover {{ border: 1px solid {accent}; }}"
            )
        else:
            self.btn_auto_page_text.setStyleSheet(
                "QPushButton { background: #2d3748; color: #9ca3af; border: 1px solid #4b5563; font-size: 12px; }"
                "QPushButton:hover { background: #374151; border: 1px solid #6b7280; color: #d1d5db; }"
            )

    def _on_tool_capability_mode_changed(self, index: int):
        if bool(getattr(self, "_tool_capability_mode_updating", False)) or index < 0:
            return
        raw_mode = str(self.combo_tool_capability_mode.itemData(index) or "manual").strip()
        # "expert" 不经过 normalize（它会变成 manual），直接保留
        mode = raw_mode if raw_mode == "expert" else normalize_tool_capability_mode(raw_mode)

        repository = getattr(self.service, "repository", None)
        get_settings = getattr(repository, "get_llm_settings", None) if repository is not None else None
        save_settings = getattr(repository, "save_llm_settings", None) if repository is not None else None
        if not callable(get_settings) or not callable(save_settings):
            return
        try:
            settings = get_settings()
            if settings is None:
                return
            # 专家模式在 settings 中存为 "full"，planner 标记走 context_payload
            setattr(settings, "tool_capability_mode", "full" if mode == "expert" else mode)
            save_settings(settings)
        except Exception:
            return
        # context_payload 记录 planner 模式、专家模式标记和工具权限
        if not hasattr(self, 'context_payload') or not isinstance(self.context_payload, dict):
            self.context_payload = {}
        self.context_payload["_planner_mode"] = "deep" if mode == "expert" else "fast"
        self.context_payload["_expert_mode"] = (mode == "expert")
        self.context_payload["_tool_capability_mode"] = "full" if mode == "expert" else mode
        self._sync_chat_state()

    def _on_chat_model_changed(self, index: int):
        if index < 0:
            return
        model_data = str(self.combo_chat_model.itemData(index) or "main").strip() or "main"

        # 弹性宽度：根据当前文本计算并设置按钮宽度
        fm = self.combo_chat_model.fontMetrics()
        text = self.combo_chat_model.currentText()
        text_width = fm.horizontalAdvance(text) + 24  # 24px for padding
        self.combo_chat_model.setMinimumWidth(text_width)
        self.combo_chat_model.setMaximumWidth(text_width)

        self.chat_state.selected_chat_model = model_data
        repository = getattr(self.service, "repository", None)
        book = self._resolve_chat_preference_book()
        if repository is not None and book is not None:
            save_model = getattr(repository, "save_book_selected_chat_model", None)
            book_ref = str(getattr(book, "book_id", "") or getattr(book, "filepath", "") or "").strip()
            try:
                if callable(save_model):
                    save_model(book_ref, model_data)
                elif str(getattr(book, "selected_chat_model", "") or "") != model_data:
                    setattr(book, "selected_chat_model", model_data)
                    save = getattr(repository, "save", None)
                    if callable(save):
                        save()
            except Exception:
                pass
        self._sync_chat_state()

    def _emit_dialog_geometry_changed(self):
        if self._presentation_mode != "dialog":
            return
        geometry = self.geometry()
        self.dialogGeometryChanged.emit(
            {
                "x": int(geometry.x()),
                "y": int(geometry.y()),
                "width": int(geometry.width()),
                "height": int(geometry.height()),
            }
        )

    def _sync_chat_state(self):
        started_at = time.perf_counter()
        self.chat_state.selected_text = str(self.selected_text or "")
        self.chat_state.context_payload = dict(self.context_payload) if isinstance(self.context_payload, dict) else {}
        session_memory = self.chat_state.context_payload.get("session_memory", {}) if isinstance(self.chat_state.context_payload, dict) else {}
        self.chat_state.session_memory = dict(session_memory) if isinstance(session_memory, dict) else {}
        self.chat_state.messages = _clone_chat_messages(self.messages)
        self.chat_state.display_messages = _clone_chat_messages(self._display_messages)
        if hasattr(self, "combo_chat_model") and self.combo_chat_model.count() > 0:
            current_model_key = str(self.combo_chat_model.currentData() or "").strip()
            if current_model_key:
                self.chat_state.selected_chat_model = current_model_key
        else:
            self.chat_state.selected_chat_model = str(getattr(self.chat_state, "selected_chat_model", "") or "")
        self.chat_state.latest_explanation = str(self._latest_explanation or "")
        self.chat_state.source_references = [dict(item) for item in self._source_references if isinstance(item, dict)]
        self.chat_state.session_filepath = str(self._session_filepath or "")
        self.chat_state.session_key = str(self._session_key or "")
        self.chat_state.review_results_csv_path = str(self._review_results_csv_path or "")
        self.chat_state.reference_material_paths = list(self._reference_material_paths)
        self.chat_state.review_queue = [dict(item) for item in self._active_review_queue if isinstance(item, dict)]
        self.chat_state.review_queue_index = int(self._active_review_queue_index or 0)
        self.chat_state.review_queue_book = str(self._active_review_queue_book or "")
        self.chat_state.review_item_results = dict(self._review_item_results)
        self.chat_state.review_anki_snapshot = dict(self._review_anki_snapshot)
        self._log_chat_ui_operation_if_slow("sync_chat_state", started_at, threshold_ms=60)

    def _release_session_load_worker(self, worker_obj):
        if hasattr(self, "_zombie_workers") and worker_obj in self._zombie_workers:
            try:
                self._zombie_workers.remove(worker_obj)
            except ValueError:
                pass
        if isinstance(worker_obj, QThread):
            try:
                if worker_obj.isRunning():
                    return
            except RuntimeError:
                pass
            try:
                worker_obj.deleteLater()
            except RuntimeError:
                pass
        if worker_obj is self._session_load_worker:
            self._session_load_worker = None

    def _stop_session_load_worker(self):
        worker = self._session_load_worker
        if worker is None:
            return
        self._session_load_worker = None
        try:
            worker.resultReady.disconnect(self._on_session_load_finished)
        except Exception:
            pass
        try:
            worker.requestInterruption()
        except Exception:
            pass
        if not hasattr(self, "_zombie_workers"):
            self._zombie_workers = []
        self._zombie_workers.append(worker)
        if not worker.wait(1):
            worker.finished.connect(lambda worker_obj=worker: self._release_session_load_worker(worker_obj))
        else:
            self._release_session_load_worker(worker)

    def _start_session_load_worker(self, filepath: str, *, restore_session: bool):
        clean_filepath = str(filepath or "").strip()
        self._session_load_generation += 1
        generation = self._session_load_generation
        self._session_restore_in_progress = bool(restore_session)
        self._session_restore_filepath = clean_filepath if restore_session else ""
        self._stop_session_load_worker()
        if not clean_filepath:
            if restore_session:
                self._apply_loaded_session_payload({}, source="empty")
            self._apply_session_history_items([])
            return
        worker = ChatSessionLoadWorker(self.service, clean_filepath, generation)
        self._session_load_worker = worker
        worker.resultReady.connect(self._on_session_load_finished)
        worker.finished.connect(lambda worker_obj=worker: self._release_session_load_worker(worker_obj))
        log_thread_event(self, "start", worker, name="chat-session-load-worker")
        worker.start()

    def _release_history_restore_worker(self, worker_obj):
        if hasattr(self, "_zombie_workers") and worker_obj in self._zombie_workers:
            try:
                self._zombie_workers.remove(worker_obj)
            except ValueError:
                pass
        if isinstance(worker_obj, QThread):
            try:
                if worker_obj.isRunning():
                    return
            except RuntimeError:
                pass
            try:
                worker_obj.deleteLater()
            except RuntimeError:
                pass
        if worker_obj is self._history_restore_worker:
            self._history_restore_worker = None

    def _stop_history_restore_worker(self):
        worker = self._history_restore_worker
        if worker is None:
            return
        self._history_restore_worker = None
        try:
            worker.resultReady.disconnect(self._on_history_restore_finished)
        except Exception:
            pass
        try:
            worker.requestInterruption()
        except Exception:
            pass
        if not hasattr(self, "_zombie_workers"):
            self._zombie_workers = []
        self._zombie_workers.append(worker)
        if not worker.wait(1):
            worker.finished.connect(lambda worker_obj=worker: self._release_history_restore_worker(worker_obj))
        else:
            self._release_history_restore_worker(worker)

    def _start_history_restore_worker(self, filepath: str, session_id: str):
        clean_filepath = str(filepath or "").strip()
        clean_id = str(session_id or "").strip()
        self._history_restore_generation += 1
        generation = self._history_restore_generation
        self._session_restore_in_progress = True
        self._session_restore_filepath = clean_filepath
        self._stop_history_restore_worker()
        if not clean_filepath or not clean_id:
            self._session_restore_in_progress = False
            self._session_restore_filepath = ""
            return False
        worker = ChatHistoryRestoreWorker(self.service, clean_filepath, clean_id, generation)
        self._history_restore_worker = worker
        worker.resultReady.connect(self._on_history_restore_finished)
        worker.finished.connect(lambda worker_obj=worker: self._release_history_restore_worker(worker_obj))
        log_thread_event(self, "start", worker, name="chat-history-restore-worker")
        worker.start()
        return True

    def _release_history_delete_worker(self, worker_obj):
        if hasattr(self, "_zombie_workers") and worker_obj in self._zombie_workers:
            try:
                self._zombie_workers.remove(worker_obj)
            except ValueError:
                pass
        if isinstance(worker_obj, QThread):
            try:
                if worker_obj.isRunning():
                    return
            except RuntimeError:
                pass
            try:
                worker_obj.deleteLater()
            except RuntimeError:
                pass
        if worker_obj is self._history_delete_worker:
            self._history_delete_worker = None
            QTimer.singleShot(0, self._on_session_history_selection_changed)
            QTimer.singleShot(0, self._on_launcher_history_selection_changed)

    def _stop_history_delete_worker(self):
        worker = self._history_delete_worker
        if worker is None:
            return
        self._history_delete_worker = None
        try:
            worker.resultReady.disconnect(self._on_history_delete_finished)
        except Exception:
            pass
        try:
            worker.requestInterruption()
        except Exception:
            pass
        if not hasattr(self, "_zombie_workers"):
            self._zombie_workers = []
        self._zombie_workers.append(worker)
        if not worker.wait(1):
            worker.finished.connect(lambda worker_obj=worker: self._release_history_delete_worker(worker_obj))
        else:
            self._release_history_delete_worker(worker)

    def _start_history_delete_worker(self, filepath: str, session_id: str):
        clean_filepath = str(filepath or "").strip()
        clean_id = str(session_id or "").strip()
        self._history_delete_generation += 1
        generation = self._history_delete_generation
        self._stop_history_delete_worker()
        if not clean_filepath or not clean_id:
            return False
        worker = ChatHistoryDeleteWorker(self.service, clean_filepath, clean_id, generation)
        self._history_delete_worker = worker
        worker.resultReady.connect(self._on_history_delete_finished)
        worker.finished.connect(lambda worker_obj=worker: self._release_history_delete_worker(worker_obj))
        log_thread_event(self, "start", worker, name="chat-history-delete-worker")
        worker.start()
        return True

    def _release_system_prompt_refresh_worker(self, worker_obj):
        if hasattr(self, "_zombie_workers") and worker_obj in self._zombie_workers:
            try:
                self._zombie_workers.remove(worker_obj)
            except ValueError:
                pass
        if isinstance(worker_obj, QThread):
            try:
                if worker_obj.isRunning():
                    return
            except RuntimeError:
                pass
            try:
                worker_obj.deleteLater()
            except RuntimeError:
                pass
        if worker_obj is self._system_prompt_refresh_worker:
            self._system_prompt_refresh_worker = None

    def _stop_system_prompt_refresh_worker(self):
        worker = self._system_prompt_refresh_worker
        if worker is None:
            return
        self._system_prompt_refresh_worker = None
        try:
            worker.resultReady.disconnect(self._on_system_prompt_refresh_finished)
        except Exception:
            pass
        try:
            worker.requestInterruption()
        except Exception:
            pass
        if not hasattr(self, "_zombie_workers"):
            self._zombie_workers = []
        self._zombie_workers.append(worker)
        if not worker.wait(1):
            worker.finished.connect(lambda worker_obj=worker: self._release_system_prompt_refresh_worker(worker_obj))
        else:
            self._release_system_prompt_refresh_worker(worker)

    def _release_exam_overview_worker(self, worker_obj):
        if hasattr(self, "_zombie_workers") and worker_obj in self._zombie_workers:
            try:
                self._zombie_workers.remove(worker_obj)
            except ValueError:
                pass
        if isinstance(worker_obj, QThread):
            try:
                if worker_obj.isRunning():
                    return
            except RuntimeError:
                pass
            try:
                worker_obj.deleteLater()
            except RuntimeError:
                pass
        if worker_obj is self._exam_overview_worker:
            self._exam_overview_worker = None

    def _stop_exam_overview_worker(self):
        worker = self._exam_overview_worker
        if worker is None:
            return
        self._exam_overview_worker = None
        try:
            worker.resultReady.disconnect(self._on_exam_overview_worker_result)
        except Exception:
            pass
        try:
            worker.requestInterruption()
        except Exception:
            pass
        if not hasattr(self, "_zombie_workers"):
            self._zombie_workers = []
        self._zombie_workers.append(worker)
        if not worker.wait(1):
            worker.finished.connect(lambda worker_obj=worker: self._release_exam_overview_worker(worker_obj))
        else:
            self._release_exam_overview_worker(worker)

    def _read_current_page_text_for_context(self) -> str:
        host = cast(Any, self._host_window)
        if not host:
            return ""
        filepath = str(getattr(host, "pdf_filepath", "") or "")
        if not filepath:
            return ""
        doc_format = str(getattr(host, "document_format", "") or "").strip().lower()
        try:
            if doc_format == "epub":
                epub_service = getattr(host, "app", None)
                epub_svc = getattr(epub_service, "epub_service", None) if epub_service else None
                if not epub_svc:
                    return ""
                payload = epub_svc.read_chapter_text(filepath, max_chars=4000)
                if isinstance(payload, dict):
                    return str(payload.get("text", "") or "")[:4000]
                return str(payload or "")[:4000]
            else:
                pdf_service = getattr(getattr(host, "app", None), "pdf_service", None)
                if not pdf_service:
                    return ""
                page_ctx = host.get_page_number_standard_context() if hasattr(host, "get_page_number_standard_context") else {}
                page_num = 0
                if isinstance(page_ctx, dict):
                    raw = page_ctx.get("current_page_physical")
                    if raw is not None:
                        page_num = int(raw) - 1 if int(raw) > 0 else 0
                text = pdf_service.get_page_text(filepath, page_num, max_length=4000)
                if not text:
                    return ""
                clean = str(text).strip()
                return clean[:4000]
        except Exception:
            return ""

    def _build_light_runtime_context_payload(self, pending_user_text: str = "") -> dict[str, Any]:
        payload = dict(self.context_payload) if isinstance(self.context_payload, dict) else {}
        pending_text = str(pending_user_text or "")
        if "slicead:exam_intent" not in pending_text:
            payload.pop("exam_intent", None)
            payload.pop("latest_exam_intent", None)
        selected_cm = ""
        if hasattr(self, "combo_chat_model") and self.combo_chat_model.count() > 0:
            selected_cm = str(self.combo_chat_model.currentData() or "").strip()
        if not selected_cm:
            selected_cm = str(getattr(self.chat_state, "selected_chat_model", "") or "").strip()
        if selected_cm:
            self.chat_state.selected_chat_model = str(selected_cm)
            payload["selected_chat_model"] = str(selected_cm)
        if hasattr(self, "combo_book_agent"):
            a_id = getattr(self.combo_book_agent, "currentData", lambda: "")()
            if a_id:
                payload["book_agent_id"] = str(a_id)
        if self._reference_material_paths:
            payload["reference_material_paths"] = list(self._reference_material_paths)
        else:
            payload.pop("reference_material_paths", None)
        payload["conversation_mode"] = self.current_conversation_mode()
        if payload["conversation_mode"] == "socratic":
            payload["guided_learning_unit"] = str(self._socratic_learning_unit or "page")
        else:
            payload.pop("guided_learning_unit", None)
        if self._review_anki_snapshot:
            payload["review_anki_snapshot"] = dict(self._review_anki_snapshot)
        else:
            payload.pop("review_anki_snapshot", None)
        if payload.get("conversation_mode") == "exam":
            current_review_item = self._current_review_queue_item()
            if isinstance(current_review_item, dict):
                payload["active_review_item"] = dict(current_review_item)
                payload["review_session_stats"] = self._build_review_session_stats()
            else:
                payload.pop("active_review_item", None)
                payload.pop("review_session_stats", None)
        else:
            payload.pop("active_review_item", None)
            payload.pop("review_session_stats", None)
        if payload.get("conversation_mode") == "exam" and not self._has_exam_context_payload(payload):
            payload = self._refresh_exam_context_payload_for_runtime(payload)
        payload["defer_skill_use_recording"] = True
        if self._auto_include_page_text:
            page_text = self._read_current_page_text_for_context()
            if page_text:
                payload["current_page_text"] = page_text
        else:
            payload.pop("current_page_text", None)
        # 06.2: 注入权限确认回调（ASK 行为时由 UI 弹窗确认）
        payload["_permission_ask_callback"] = self._ask_permission_on_main_thread
        return payload

    def _ask_permission_on_main_thread(self, tool_name: str, args: dict, message: str) -> bool:
        """06.2: 权限确认回调（线程安全）。

        从 worker 线程调用，通过 QTimer 切换到主线程显示弹窗。
        返回 True 表示用户允许，False 表示拒绝。
        """
        import threading
        result_holder = [False]
        event = threading.Event()

        def _show_dialog():
            try:
                args_preview = json.dumps(args, ensure_ascii=False)[:200] if args else ""
                reply = QMessageBox.question(
                    self, "工具权限确认",
                    f"{message}\n\n工具：{tool_name}\n参数：{args_preview}",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                result_holder[0] = (reply == QMessageBox.StandardButton.Yes)
            except Exception:
                result_holder[0] = False
            finally:
                event.set()

        QTimer.singleShot(0, _show_dialog)
        event.wait(timeout=60)  # 最多等待 60 秒
        return result_holder[0]

    def _request_system_prompt_refresh_from_context(self, pending_user_text: str = ""):
        if not self.messages:
            return
        first = self.messages[0] if isinstance(self.messages[0], dict) else None
        if not isinstance(first, dict):
            return
        if str(first.get("role", "") or "").strip() != "system":
            return
        self._system_prompt_refresh_generation += 1
        generation = self._system_prompt_refresh_generation
        self._stop_system_prompt_refresh_worker()
        payload = self._build_light_runtime_context_payload(pending_user_text=pending_user_text)
        worker = SystemPromptRefreshWorker(
            self.service,
            generation,
            self.selected_text,
            _clone_chat_messages(self.messages),
            payload,
            pending_user_text=pending_user_text,
        )
        self._system_prompt_refresh_worker = worker
        worker.resultReady.connect(self._on_system_prompt_refresh_finished)
        worker.finished.connect(lambda worker_obj=worker: self._release_system_prompt_refresh_worker(worker_obj))
        log_thread_event(self, "start", worker, name="system-prompt-refresh-worker")
        worker.start()

    def _on_system_prompt_refresh_finished(self, generation: int, prompt: str, payload_obj, error: str):
        if int(generation or 0) != int(self._system_prompt_refresh_generation or 0):
            return
        if error:
            self._append_message("system", f"skill 已更新，但刷新系统提示词失败: {error}", persist=False)
            return
        if not prompt:
            return
        if not self.messages:
            return
        first = self.messages[0] if isinstance(self.messages[0], dict) else None
        if not isinstance(first, dict):
            return
        if str(first.get("role", "") or "").strip() != "system":
            return
        # 若刷新期间用户已切换模式，丢弃旧 worker 结果，避免 socratic/default 标记交叉污染
        if isinstance(payload_obj, dict):
            worker_mode = _normalize_conversation_mode_value(
                payload_obj.get("conversation_mode", "default")
            )
            if worker_mode != self.current_conversation_mode():
                return
            self.context_payload = dict(payload_obj)
        self.messages[0] = {"role": "system", "content": str(prompt or "")}
        self._persist_current_session()
        self._sync_chat_state()

    def _on_session_load_finished(self, generation: int, filepath: str, payload_obj, history_obj, error: str):
        if int(generation or 0) != int(self._session_load_generation or 0):
            return
        active_filepath = self._resolve_active_filepath()
        if filepath and active_filepath:
            try:
                if os.path.normcase(os.path.normpath(filepath)) != os.path.normcase(os.path.normpath(active_filepath)):
                    return
            except Exception:
                if str(filepath or "") != str(active_filepath or ""):
                    return
        history_items = history_obj if isinstance(history_obj, list) else []
        self._apply_session_history_items([dict(item) for item in history_items if isinstance(item, dict)])
        if self._session_restore_in_progress:
            should_apply_session = not self._has_active_conversation_content()
            if should_apply_session:
                payload = payload_obj if isinstance(payload_obj, dict) else {}
                self._apply_loaded_session_payload(payload, source="async")
            self._session_restore_in_progress = False
            self._session_restore_filepath = ""
            if not self._is_loading:
                self.loading_hint.setVisible(False)
        if self.current_conversation_mode() == "exam" and not self._has_active_conversation_content():
            self._append_exam_session_overview_if_available()
        if error:
            self._log_chat_open_timing_if_slow({"session_load_error": error}, severity="warn")

    def _on_history_restore_finished(self, generation: int, filepath: str, session_id: str, restored_obj, error: str):
        started_at = time.perf_counter()
        if int(generation or 0) != int(self._history_restore_generation or 0):
            return
        active_filepath = self._resolve_active_filepath()
        if filepath and active_filepath:
            try:
                if os.path.normcase(os.path.normpath(filepath)) != os.path.normcase(os.path.normpath(active_filepath)):
                    return
            except Exception:
                if str(filepath or "") != str(active_filepath or ""):
                    return
        clean_id = str(session_id or "").strip()
        restored = dict(restored_obj) if isinstance(restored_obj, dict) else {}
        if not restored:
            self._session_restore_in_progress = False
            self._session_restore_filepath = ""
            if not self._is_loading:
                self.loading_hint.setVisible(False)
            if error:
                self._append_message("system", f"恢复历史会话失败: {error}", persist=False)
            return
        history_item = dict(self._history_item_by_id.get(clean_id, {}))
        restored_mode = _normalize_conversation_mode_value(
            restored.get("conversation_mode", history_item.get("conversation_mode", "default"))
        )
        self._apply_loaded_session_payload(
            {
                "messages": _clone_chat_messages(restored.get("messages", [])),
                "display_messages": _clone_chat_messages(restored.get("display_messages", [])),
                "conversation_mode": restored_mode,
                "session_memory": dict(restored.get("session_memory", {})) if isinstance(restored.get("session_memory", {}), dict) else {},
            },
            source="history_async",
            initial_rows=CHAT_INITIAL_RESTORE_ROWS,
        )
        self._active_history_session_id = clean_id
        self._session_restore_in_progress = False
        self._session_restore_filepath = ""
        self._unlock_session_entry()
        self._apply_restored_history_items_or_defer_refresh(restored)
        self._append_message("system", "已恢复历史会话", persist=False)
        if not self._is_loading:
            self.loading_hint.setVisible(False)
        if error:
            self._log_chat_open_timing_if_slow({"history_restore_error": error}, severity="warn")
        self._log_chat_ui_operation_if_slow(
            "history_restore_finished",
            started_at,
            threshold_ms=120,
            extra={"session_id": clean_id},
        )

    def _on_history_delete_finished(self, generation: int, filepath: str, session_id: str, ok: bool, error: str):
        started_at = time.perf_counter()
        if int(generation or 0) != int(self._history_delete_generation or 0):
            return
        active_filepath = self._resolve_active_filepath()
        if filepath and active_filepath:
            try:
                if os.path.normcase(os.path.normpath(filepath)) != os.path.normcase(os.path.normpath(active_filepath)):
                    return
            except Exception:
                if str(filepath or "") != str(active_filepath or ""):
                    return
        clean_id = str(session_id or "").strip()
        pending_item = self._pending_history_delete_items.pop(clean_id, {})
        if not ok:
            if pending_item:
                self._apply_archived_history_item_to_history_lists(pending_item)
            detail = str(error or "").strip() or "删除历史会话失败"
            if not self._is_loading:
                self._append_message("system", detail, persist=False)
        self._on_session_history_selection_changed()
        self._on_launcher_history_selection_changed()
        self._log_chat_ui_operation_if_slow(
            "history_delete_finished",
            started_at,
            threshold_ms=80,
            extra={"session_id": clean_id, "ok": bool(ok)},
        )

    def _request_session_restore_for_filepath(self, filepath: str):
        self._stop_session_load_worker()
        self.messages = []
        self._display_messages = []
        self._latest_explanation = ""
        self._source_references = []
        self._active_trace_card = None
        self._active_trace_row = None
        self._active_trace_display_index = None
        self._active_trace_events = []
        self._active_history_session_id = ""
        self._rendered_display_start_index = 0
        self._reset_review_anki_snapshot(sync_state=False)
        self._refresh_sources_button()
        self._clear_continue_prompt_bubble()
        self._clear_chat_messages()
        self._update_actions([])
        self._session_entry_unlocked = True
        self._apply_session_entry_gate(sync_workspace=True)
        self.loading_hint.setText("正在恢复会话...")
        self.loading_hint.setVisible(True)
        self._sync_chat_state()
        self._start_session_load_worker(filepath, restore_session=True)

    def set_context(self, selected_text: str, context_payload: dict):
        new_text = (selected_text or "").strip()
        next_context = dict(context_payload) if isinstance(context_payload, dict) else {}
        next_filepath = str(next_context.get("filepath", "") or "").strip()
        if not next_filepath:
            host_filepath = str(getattr(self._host_window, "pdf_filepath", "") or "").strip()
            current_filepath = ""
            if isinstance(self.context_payload, dict):
                current_filepath = str(self.context_payload.get("filepath", "") or "").strip()
            next_filepath = host_filepath or str(self._session_filepath or "").strip() or current_filepath
            if next_filepath:
                next_context["filepath"] = next_filepath
        next_reference_paths = self._normalize_reference_material_paths(next_context.get("reference_material_paths", []))
        resolve_key = getattr(self.service, "get_chat_session_key", None)
        if callable(resolve_key):
            next_key = str(resolve_key(next_filepath) or "")
        else:
            next_key = next_filepath

        if self._session_key and self._session_key != next_key:
            self._persist_current_session()
            self._flush_pending_session_save(timeout_ms=1500)

        if self._session_key != next_key:
            self._stop_worker()
            self._session_filepath = next_filepath
            self._session_key = next_key
            self.selected_text = new_text
            self.context_payload = next_context
            self._reference_material_paths = list(next_reference_paths)
            self._latest_explanation = ""
            self._active_history_session_id = ""
            self._socratic_learning_unit = "page"
            self._reset_review_anki_snapshot(sync_state=False)
            self._update_actions([])
            self._request_session_restore_for_filepath(next_filepath)
            if self.selected_text and not self.messages:
                self.input_edit.setText(self.selected_text)
                self.input_edit.selectAll()
        else:
            self.selected_text = new_text
            self.context_payload = next_context
            if next_reference_paths:
                self._reference_material_paths = list(next_reference_paths)
            if self.selected_text and not self.messages and not (self.input_edit.text() or self._is_loading):
                self.input_edit.setText(self.selected_text)
                self.input_edit.selectAll()

        if not self.messages and not (self.input_edit.text() or self._is_loading):
            # If no history and empty input, set text again
            if self.selected_text:
                self.input_edit.setText(self.selected_text)
                self.input_edit.selectAll()

        self._sync_sources_from_context()
        self._update_reference_materials_status_label()
        
        self._apply_session_entry_gate(sync_workspace=True)
        self._request_deferred_state_refresh()

        if self.isVisible():
            self._focus_input_edit()
            self._start_first_request_if_needed()

    def _refresh_current_page_context(self, *, sync_state: bool = True):
        current_context = dict(self.context_payload) if isinstance(self.context_payload, dict) else {}
        host = cast(Any, self._host_window)
        previous_page = current_context.get("current_page")
        if not host or not hasattr(host, "get_page_number_standard_context"):
            self.context_payload = current_context
            if sync_state:
                self._sync_chat_state()
            return

        try:
            standard_ctx = host.get_page_number_standard_context()
        except Exception:
            self.context_payload = current_context
            if sync_state:
                self._sync_chat_state()
            return

        if not isinstance(standard_ctx, dict):
            self.context_payload = current_context
            if sync_state:
                self._sync_chat_state()
            return

        current_context["page_number_standard"] = "physical"
        current_context["logical_start_physical"] = 1
        current_context["logical_start_source"] = "actual_page"

        current_page_physical = standard_ctx.get("current_page_physical")
        if current_page_physical is not None:
            try:
                current_context["current_page_physical"] = int(current_page_physical)
            except Exception:
                pass

        current_page_display = standard_ctx.get("current_page_display")
        if current_page_display is not None:
            try:
                current_context["current_page"] = int(current_page_display)
            except Exception:
                pass
        elif current_page_physical is not None:
            try:
                current_context["current_page"] = int(current_page_physical)
            except Exception:
                pass

        total_pages_physical = standard_ctx.get("total_pages_physical")
        if total_pages_physical is not None:
            try:
                current_context["page_count"] = int(total_pages_physical)
            except Exception:
                pass

        total_pages_display = standard_ctx.get("total_pages_display")
        if total_pages_display is not None:
            try:
                current_context["total_pages_display"] = int(total_pages_display)
            except Exception:
                pass

        overlay = getattr(host, "text_selection_overlay", None)
        extract_fn = getattr(overlay, "_extract_selection_context", None)
        if callable(extract_fn):
            try:
                live_context = extract_fn(include_current_page_text_when_unselected=False)
            except TypeError:
                try:
                    live_context = extract_fn()
                except Exception:
                    live_context = None
            except Exception:
                live_context = None
            if isinstance(live_context, dict):
                live_candidates = live_context.get("candidates")
                if isinstance(live_candidates, list):
                    current_context["candidates"] = [dict(item) for item in live_candidates if isinstance(item, dict)]
                live_filepath = str(live_context.get("filepath", "") or "").strip()
                if live_filepath:
                    current_context["filepath"] = live_filepath

            clean_text_fn = getattr(overlay, "_clean_text", None)
            raw_selected_text = getattr(overlay, "_selected_text", "")
            live_selected_text = ""
            if callable(clean_text_fn):
                try:
                    live_selected_text = str(clean_text_fn(raw_selected_text or "") or "").strip()
                except Exception:
                    live_selected_text = str(raw_selected_text or "").strip()
            else:
                live_selected_text = str(raw_selected_text or "").strip()

            page_changed = current_context.get("current_page") != previous_page
            if live_selected_text:
                self.selected_text = live_selected_text
            elif page_changed:
                self.selected_text = ""

        self.context_payload = current_context
        if sync_state:
            self._sync_chat_state()

    def _persist_current_session(self):
        queue_fn = getattr(self.service, "queue_book_chat_session_save", None)
        save_fn = getattr(self.service, "save_book_chat_session", None)
        if not callable(queue_fn) and not callable(save_fn):
            return
        filepath = self._session_filepath
        if not filepath and isinstance(self.context_payload, dict):
            filepath = str(self.context_payload.get("filepath", "") or "").strip()
        messages = list(self.messages)
        display_messages = list(self._display_messages)
        conversation_mode = self.current_conversation_mode()
        session_memory = self.context_payload.get("session_memory", {}) if isinstance(self.context_payload, dict) else {}
        if callable(queue_fn):
            self._call_book_chat_session_save(queue_fn, filepath, messages, display_messages, conversation_mode, session_memory)
        elif callable(save_fn):
            self._call_book_chat_session_save(save_fn, filepath, messages, display_messages, conversation_mode, session_memory)
        self._sync_chat_state()
        # 持久化聊天草稿和滚动位置到 repository（仅写内存，由防抖定时器延迟落盘）
        self._persist_chat_draft(save_immediately=False)
        self._draft_save_timer.start()

    def _call_book_chat_session_save(
        self,
        save_fn,
        filepath: str,
        messages: list[dict[str, Any]],
        display_messages: list[dict[str, Any]],
        conversation_mode: str,
        session_memory: dict[str, Any] | None = None,
    ):
        accepts_mode = True
        try:
            signature = inspect.signature(save_fn)
            accepts_mode = "conversation_mode" in signature.parameters or any(
                param.kind == inspect.Parameter.VAR_KEYWORD
                for param in signature.parameters.values()
            )
            accepts_memory = "session_memory" in signature.parameters or any(
                param.kind == inspect.Parameter.VAR_KEYWORD
                for param in signature.parameters.values()
            )
        except (TypeError, ValueError):
            accepts_mode = True
            accepts_memory = True

        if accepts_mode or accepts_memory:
            kwargs = {}
            if accepts_mode:
                kwargs["conversation_mode"] = conversation_mode
            if accepts_memory:
                kwargs["session_memory"] = dict(session_memory) if isinstance(session_memory, dict) else {}
            try:
                return save_fn(filepath, messages, display_messages, **kwargs)
            except TypeError:
                if accepts_mode:
                    return save_fn(filepath, messages, display_messages, conversation_mode=conversation_mode)
                return save_fn(filepath, messages, display_messages)
        return save_fn(filepath, messages, display_messages)

    def _flush_pending_session_save(self, timeout_ms: int = 1500) -> bool:
        flush_fn = getattr(self.service, "flush_queued_book_chat_session_saves", None)
        if not callable(flush_fn):
            return True
        try:
            return bool(flush_fn(timeout_ms=timeout_ms))
        except TypeError:
            try:
                return bool(flush_fn(timeout_ms))
            except Exception:
                return False
        except Exception:
            return False

    def _persist_chat_draft(self, save_immediately: bool = True) -> None:
        """将当前聊天草稿和滚动位置持久化到 repository。

        save_immediately=False 时仅写入内存，由调用方负责后续 flush（如启动防抖定时器）。
        """
        try:
            repo = getattr(self.service, "repository", None)
            if repo is None:
                return
            filepath = self._session_filepath
            if not filepath and isinstance(self.context_payload, dict):
                filepath = str(self.context_payload.get("filepath", "") or "").strip()
            if not filepath:
                return
            draft = str(getattr(self.chat_state, "draft_input", "") or "").strip()
            scroll = int(getattr(self.chat_state, "scroll_anchor", 0) or 0)
            mode = str(getattr(self.chat_state, "conversation_mode", "") or "").strip()
            repo.save_chat_draft(
                filepath,
                draft_input=draft,
                scroll_anchor=scroll,
                conversation_mode=mode,
                save_immediately=save_immediately,
            )
        except Exception:
            pass

    def _restore_chat_draft(self) -> None:
        """从 repository 恢复聊天草稿和滚动位置。"""
        try:
            repo = getattr(self.service, "repository", None)
            if repo is None:
                return
            filepath = self._session_filepath
            if not filepath and isinstance(self.context_payload, dict):
                filepath = str(self.context_payload.get("filepath", "") or "").strip()
            if not filepath:
                return
            saved = repo.get_chat_draft(filepath)
            if not saved:
                return
            if not self.chat_state.draft_input and saved.get("draft_input"):
                self.chat_state.draft_input = str(saved["draft_input"])
            if not self.chat_state.scroll_anchor and saved.get("scroll_anchor"):
                self.chat_state.scroll_anchor = int(saved["scroll_anchor"])
            if not self.chat_state.conversation_mode and saved.get("conversation_mode"):
                self.chat_state.conversation_mode = str(saved["conversation_mode"])
        except Exception:
            pass

    def _log_chat_open_timing_if_slow(self, payload: dict[str, Any], *, severity: str = "info"):
        log_fn = getattr(self.service, "_log_monitor_event", None)
        if not callable(log_fn):
            return
        clean_payload = dict(payload or {})
        clean_payload["severity"] = str(severity or "info")
        clean_payload["filepath"] = self._resolve_active_filepath()
        try:
            log_fn("ui_chat_open_path_slow", clean_payload)
        except Exception:
            return

    def _chat_ui_size_payload(self) -> dict[str, Any]:
        try:
            rendered_rows = max(0, int(self.chat_layout.count() or 0) - 1)
        except Exception:
            rendered_rows = 0
        return {
            "message_count": len(self.messages) if isinstance(self.messages, list) else 0,
            "display_message_count": len(self._display_messages) if isinstance(self._display_messages, list) else 0,
            "rendered_rows": rendered_rows,
            "history_count": len(self._history_item_by_id) if isinstance(self._history_item_by_id, dict) else 0,
            "filepath": self._resolve_active_filepath(),
        }

    def _log_chat_ui_operation_if_slow(
        self,
        operation: str,
        started_at: float,
        *,
        threshold_ms: int = 80,
        extra: dict[str, Any] | None = None,
    ):
        duration_ms = int((time.perf_counter() - float(started_at or time.perf_counter())) * 1000)
        if duration_ms < int(threshold_ms or 80):
            return
        log_fn = getattr(self.service, "_log_monitor_event", None)
        if not callable(log_fn):
            return
        payload = self._chat_ui_size_payload()
        payload["operation"] = str(operation or "")
        payload["duration_ms"] = duration_ms
        if isinstance(extra, dict):
            payload.update(extra)
        try:
            log_fn("ui_chat_operation_slow", payload)
        except Exception:
            return

    def _restore_session_for_filepath(self, filepath: str):
        load_fn = getattr(self.service, "load_book_chat_session", None)
        if not callable(load_fn):
            self.messages = []
            self._display_messages = []
            self._reset_review_anki_snapshot(sync_state=False)
            self._clear_chat_messages()
            self._session_entry_unlocked = False
            self._apply_session_entry_gate(sync_workspace=True)
            return

        payload = load_fn(filepath)
        self._active_history_session_id = ""
        # 04.1: 激活会话
        try:
            sm = self.service.session_manager
            book_key = self.service.get_chat_session_key(filepath)
            info = sm.find_session_by_book(book_key)
            if info:
                sm.activate_session(info.session_id)
                self.chat_state.session_id = info.session_id
            else:
                info = sm.create_session(filepath, book_key)
                sm.activate_session(info.session_id)
                self.chat_state.session_id = info.session_id
        except Exception:
            pass
        self._apply_loaded_session_payload(dict(payload) if isinstance(payload, dict) else {}, source="sync")
        if self.chat_state.draft_input and not self.input_edit.text():
            self.input_edit.setText(self.chat_state.draft_input)
        self._refresh_session_history_state()

    def accept(self):
        # Prevent QDialog from closing on Enter key
        pass

    def reject(self):
        self._persist_current_session()
        self._flush_pending_session_save(timeout_ms=1500)
        self._stop_session_load_worker()
        self._stop_history_restore_worker()
        self._stop_history_delete_worker()
        self._stop_system_prompt_refresh_worker()
        self._stop_exam_overview_worker()
        self.hide()

    def showEvent(self, event: QShowEvent):
        super().showEvent(event)
        self._apply_runtime_theme_styles()
        # Delay focus until the window is visible to improve IME attachment on Windows.
        QTimer.singleShot(0, self._focus_input_edit)
        self._queue_chat_width_refresh()
        QTimer.singleShot(0, self._start_first_request_if_needed)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._capture_sidebar_chat_width_hint()
        self._reapply_sidebar_splitter_sizes()

    def _queue_chat_width_refresh(self):
        fast_transition = time.monotonic() < float(getattr(self, "_fast_visibility_transition_until", 0.0) or 0.0)
        retry_delays = (0, 140) if fast_transition else CHAT_WIDTH_REFRESH_RETRY_MS
        self._chat_width_refresh_generation += 1
        generation = int(self._chat_width_refresh_generation or 0)
        for delay_ms in retry_delays:
            QTimer.singleShot(delay_ms, lambda current_generation=generation: self._refresh_chat_bubble_widths_for_generation(current_generation))

    def begin_fast_visibility_transition(self, duration_ms: int = 260):
        try:
            duration = max(40, int(duration_ms or 260))
        except Exception:
            duration = 260
        self._fast_visibility_transition_until = time.monotonic() + (duration / 1000.0)
        QTimer.singleShot(duration, self._queue_chat_width_refresh)

    def _refresh_chat_bubble_widths_for_generation(self, generation: int):
        if int(generation or 0) != int(getattr(self, "_chat_width_refresh_generation", 0) or 0):
            return
        self._refresh_chat_bubble_widths()

    def _request_chat_layout_refresh(
        self,
        row_widget: QWidget | None = None,
        *,
        auto_scroll: bool = False,
        align_top: bool = True,
    ):
        if auto_scroll and row_widget is not None and self._should_auto_scroll_chat():
            self._pending_scroll_target = (row_widget, bool(align_top))
        # P3: 增量刷新 —— 只对新插入的行重算宽度，避免全量遍历
        if row_widget is not None:
            self._pending_width_refresh_row = row_widget
        self._chat_width_refresh_generation += 1
        if self._chat_layout_refresh_pending:
            return
        self._chat_layout_refresh_pending = True
        # 使用 30ms 延迟确保布局计算完成后再刷新
        QTimer.singleShot(30, self._flush_chat_layout_refresh)

    def _schedule_trace_layout_refresh(
        self,
        row_widget: QWidget | None,
        *,
        auto_scroll: bool = False,
    ):
        if row_widget is not None:
            self._pending_trace_layout_row = row_widget
        self._pending_trace_layout_auto_scroll = bool(self._pending_trace_layout_auto_scroll or auto_scroll)
        if self._trace_layout_refresh_timer.isActive():
            return
        self._trace_layout_refresh_timer.start(TRACE_CHAT_LAYOUT_REFRESH_INTERVAL_MS)

    def _flush_pending_trace_layout_refresh(self):
        row_widget = self._pending_trace_layout_row
        auto_scroll = bool(self._pending_trace_layout_auto_scroll)
        self._pending_trace_layout_row = None
        self._pending_trace_layout_auto_scroll = False
        if row_widget is None:
            return
        self._request_chat_layout_refresh(row_widget, auto_scroll=auto_scroll, align_top=False)

    def _should_auto_scroll_chat(self) -> bool:
        return bool(getattr(self, "_runtime_auto_scroll_enabled", True))

    def _flush_chat_layout_refresh(self):
        self._chat_layout_refresh_pending = False
        pending_width_row = self._pending_width_refresh_row
        self._pending_width_refresh_row = None
        self._refresh_chat_bubble_widths(new_row=pending_width_row)
        pending_target = self._pending_scroll_target
        self._pending_scroll_target = None
        if pending_target is not None and self._should_auto_scroll_chat():
            row_widget, align_top = pending_target
            # 分帧执行后，pending_target 可能引用已被 _cleanup_streaming_bubble
            # 删除的流式气泡 widget，需做存活检查防止访问已删除的 C++ 对象。
            if _is_qobject_alive(row_widget):
                self._scroll_message_to_visible(row_widget, align_top=align_top)
            else:
                self._scroll_chat_to_bottom()

    def _start_first_request_if_needed(self):
        if self._is_loading:
            return
        if self._presentation_mode == "sidebar" and not self._session_entry_unlocked:
            return
        if self.current_conversation_mode() == "socratic":
            return
        if self.messages:
            return
        if not self.selected_text:
            return

        if self._review_anki_snapshot_needs_load():
            self._set_loading(True)

            def _continue_first_request_after_snapshot():
                self._set_loading(False)
                self._start_first_request_if_needed()

            self._start_review_anki_snapshot_worker(callback=_continue_first_request_after_snapshot)
            return

        self._refresh_current_page_context()
        self.context_payload = self._build_runtime_context_payload()
        system_prompt = self.service.build_system_prompt(self.selected_text, self.context_payload)
        self._sync_sources_from_context()
        user_prompt = self.service.build_user_prompt()
        self.messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        self._runtime_auto_scroll_enabled = True
        self._append_message("user", user_prompt)
        self._run_request()

    def eventFilter(self, watched, event):
        chat_scroll = getattr(self, "chat_scroll", None)
        if watched is chat_scroll and event.type() == QEvent.Type.Resize:
            self._refresh_chat_bubble_widths()

        if chat_scroll is not None and watched in {
            chat_scroll,
            chat_scroll.viewport(),
            chat_scroll.verticalScrollBar(),
        }:
            if event.type() in {
                QEvent.Type.Wheel,
                QEvent.Type.MouseButtonPress,
                QEvent.Type.MouseButtonDblClick,
                QEvent.Type.KeyPress,
                QEvent.Type.TouchBegin,
                QEvent.Type.TouchUpdate,
            }:
                self._mark_chat_user_scroll_interaction()
            # 点击 viewport 空白处（非子 widget）时清除所有选区
            if (
                watched is chat_scroll.viewport()
                and event.type() == QEvent.Type.MouseButtonPress
                and not self._clearing_chat_selections
            ):
                try:
                    btn = event.button() if hasattr(event, "button") else Qt.MouseButton.NoButton
                    if btn == Qt.MouseButton.LeftButton:
                        self._clear_chat_text_selections()
                except Exception:
                    pass
            # 滚动或缩放时检测 LazyWebView 可见性，激活/降级 WebEngine 实例
            if event.type() in {
                QEvent.Type.Wheel,
                QEvent.Type.Resize,
            }:
                self._update_lazy_view_visibility()

        input_edit = getattr(self, "input_edit", None)
        if input_edit is not None and watched is input_edit:
            if event.type() == QEvent.Type.InputMethod:
                self._ime_composing = bool(event.preeditString())
                try:
                    input_edit.setProperty("slicead.ime_composing", self._ime_composing)
                except Exception:
                    pass
            elif event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                # Candidate confirmation may emit Return; suppress one send while IME is active.
                if self._ime_composing:
                    self._suppress_next_return = True

        return super().eventFilter(watched, event)

    def _clear_chat_text_selections(self) -> None:
        """清除对话区及输入框中所有可选中文本 widget 的选中状态。"""
        from PySide6.QtGui import QTextCursor
        for browser in cast(list[QTextBrowser], self.chat_container.findChildren(QTextBrowser)):
            cursor = browser.textCursor()
            if cursor.hasSelection():
                cursor.clearSelection()
                browser.setTextCursor(cursor)
        for editor in cast(list[AutoGrowChatInput], self.chat_container.findChildren(AutoGrowChatInput)):
            cursor = editor.textCursor()
            if cursor.hasSelection():
                cursor.clearSelection()
                editor.setTextCursor(cursor)
        input_edit = getattr(self, "input_edit", None)
        if input_edit is not None:
            cursor = cast(QPlainTextEdit, input_edit).textCursor()
            if cursor.hasSelection():
                cursor.clearSelection()
                cast(QPlainTextEdit, input_edit).setTextCursor(cursor)

    def _install_chat_click_deselection(self) -> None:
        """初始化选区互斥机制。"""
        self._clearing_chat_selections = False
        # 焦点转移到面板外 widget 时清除选区（覆盖点击、翻页、快捷键等所有场景）
        app = QApplication.instance()
        if app is not None:
            app.focusChanged.connect(self._on_app_focus_changed)  # type: ignore[reportAttributeAccessIssue]

    def _on_app_focus_changed(self, _old: QWidget | None, new: QWidget | None) -> None:
        """焦点变化时，若新焦点不在面板内，清除所有选区。"""
        if new is None:
            return
        if self._clearing_chat_selections:
            return
        # 新焦点在面板内则不清除（由 widget 自己的 focusGained 处理）
        if self.isAncestorOf(new):
            return
        self._clear_chat_text_selections()

    def _on_chat_text_browser_created(self, browser: QTextBrowser) -> None:
        """QTextBrowser 创建后连接信号，实现统一选区感知。"""
        browser.selectionChanged.connect(self._on_chat_selectionable_changed)
        if isinstance(browser, _SelectionAwareTextBrowser):
            browser.focusGained.connect(self._on_chat_widget_focus_gained)

    def _on_chat_input_bubble_created(self, editor: "AutoGrowChatInput") -> None:
        """用户消息输入框创建后连接信号，实现统一选区感知。"""
        editor.selectionChanged.connect(self._on_chat_selectionable_changed)
        editor.focusGained.connect(self._on_chat_widget_focus_gained)

    def _on_chat_widget_focus_gained(self) -> None:
        """任意消息 widget 获得焦点时，清除其余所有可选中 widget 的选区。"""
        if self._clearing_chat_selections:
            return
        self._clear_chat_text_selections()

    def _on_chat_selectionable_changed(self) -> None:
        """任意可选中文本 widget 选区变化时，清除其余所有可选中 widget 的选区。"""
        if self._clearing_chat_selections:
            return
        sender_obj = self.sender()
        if sender_obj is None:
            return
        # 检查 sender 是否有选区
        sender = cast(Any, sender_obj)
        cursor = sender.textCursor()
        if not cursor.hasSelection():
            return
        self._clearing_chat_selections = True
        try:
            from PySide6.QtGui import QTextCursor
            # 清除 chat_container 中所有 QTextBrowser 的选区
            for browser in self.chat_container.findChildren(QTextBrowser):
                if browser is sender:
                    continue
                c = browser.textCursor()
                if c.hasSelection():
                    c.clearSelection()
                    browser.setTextCursor(c)
            # 清除 chat_container 中所有 AutoGrowChatInput（用户消息）的选区
            for editor in self.chat_container.findChildren(AutoGrowChatInput):
                if editor is sender:
                    continue
                c = editor.textCursor()
                if c.hasSelection():
                    c.clearSelection()
                    editor.setTextCursor(c)
            # 清除输入框的选区
            input_edit = getattr(self, "input_edit", None)
            if input_edit is not None and input_edit is not sender:
                c = input_edit.textCursor()
                if c.hasSelection():
                    c.clearSelection()
                    input_edit.setTextCursor(c)
        finally:
            self._clearing_chat_selections = False

    def _on_input_focus_clears_selections(self) -> None:
        """输入框获得焦点或被点击时，清除消息区所有选区。独立方法绕过 _clearing_chat_selections 守卫。"""
        for browser in self.chat_container.findChildren(QTextBrowser):
            c = browser.textCursor()
            if c.hasSelection():
                c.clearSelection()
                browser.setTextCursor(c)
        for editor in self.chat_container.findChildren(AutoGrowChatInput):
            c = editor.textCursor()
            if c.hasSelection():
                c.clearSelection()
                editor.setTextCursor(c)

    def _focus_input_edit(self):
        if not self.isVisible():
            return
        if not self.composer_card.isVisible():
            return
        self.input_edit.setFocus(Qt.FocusReason.ActiveWindowFocusReason)

    def _run_request(self):
        if self._is_loading:
            self._pending_runtime_context_payload = None
            return
        self._runtime_auto_scroll_enabled = True
        prepared_payload = getattr(self, "_pending_runtime_context_payload", None)
        self._pending_runtime_context_payload = None
        self._set_loading(True)
        # 递增 finish generation，使前一次请求的残留分帧回调（Frame 1/2/3）过期
        self._request_finish_generation = getattr(self, '_request_finish_generation', 0) + 1
        # 不再提前创建 TraceProcessCard，流式期间静默累积事件
        self._active_trace_card = None
        self._active_trace_row = None
        self._active_trace_display_index = None
        self._active_trace_events = []
        self._trace_started_at = time.time()  # 记录请求开始时间
        # 全链路时延监测：开始追踪
        LatencyTracker.instance().start_request()
        track_event("ui.request_started")
        # 立即在对话区创建流式气泡，用户发送消息后即刻看到反馈
        self._streaming_buffer = "⏳ *正在准备...*"
        self._streaming_bubble_widget = None
        self._update_streaming_bubble(self._streaming_buffer)
        track_event("ui.bubble_created")
        pending_user_text = str(getattr(self, "_pending_request_user_text", "") or "").strip() or self._latest_user_question()
        self._pending_request_user_text = ""
        if isinstance(prepared_payload, dict):
            runtime_context_payload = dict(prepared_payload)
        else:
            runtime_context_payload = self._build_light_runtime_context_payload(pending_user_text=pending_user_text)
        filepath = runtime_context_payload.get("filepath") if runtime_context_payload else None
        worker = LlmRequestWorker(
            self.service,
            list(self.messages),
            filepath=filepath,
            context_payload=runtime_context_payload,
            selected_text=self.selected_text,
            pending_user_text=pending_user_text,
        )
        worker.setObjectName("llm-explain-request")
        worker_ident = hex(id(worker))
        worker.destroyed.connect(
            lambda ident=worker_ident: print(f"[Thread] llm-explain-worker destroyed @{ident}")
        )
        worker.resultReady.connect(self._on_request_finished)
        worker.thinkingProgress.connect(self._on_thinking_progress)
        worker.traceEvent.connect(self._on_trace_event)
        worker.continuationRequired.connect(self._on_continuation_required)
        worker.finished.connect(self._on_worker_thread_finished)
        # Phase 3a: 流式输出信号连接
        worker.streamingToken.connect(self._on_streaming_token)
        worker.streamingDone.connect(self._on_streaming_done)
        self._worker = worker
        log_thread_event(self, "create", worker, name="llm-explain-worker")
        track_event("ui.worker_launched")
        worker.start()
        log_thread_event(self, "start", worker, name="llm-explain-worker")

    def _on_thinking_progress(self, msg: str):
        # 进度提示使用独立状态条展示，避免污染对话气泡。
        self._current_progress_msg = msg
        self._tick_loading_hint()

    # --- Phase 3a: 流式输出处理 ---

    def _on_streaming_token(self, token: str):
        """收到流式 token 时调用，逐步追加到流式缓冲区（节流刷新）。"""
        if not token:
            return
        # 05.5+: 解析结构化工具进度 / 思考事件
        # 格式: [tool_name|status] message  或  [💭|thinking] message
        if token.startswith("[") and "] " in token[:80]:
            bracket_end = token.index("] ")
            bracket_content = token[1:bracket_end]
            message = token[bracket_end + 2:]

            # 分离 tool_name 和 status
            if "|" in bracket_content:
                parts = bracket_content.split("|", 1)
                tool_name = parts[0].strip()
                status = parts[1].strip() if len(parts) > 1 else ""
            else:
                tool_name = bracket_content.strip()
                status = ""

            # ── 思考指示 ──
            if tool_name == "💭" and status == "thinking":
                if not hasattr(self, '_streaming_buffer'):
                    self._streaming_buffer = ""
                self._streaming_buffer += "\n\n💭 *正在深度思考...*"
                self._schedule_streaming_flush()
                track_event("ui.thinking_rendered")
                return

            # ── 工具调用记录 → 对话区逐条显示 ──
            if status == "started":
                inline_text = f"\n\n🔧 **{tool_name}**..."
            elif status == "executing":
                # executing 状态只更新状态栏（started 已在气泡中显示"🔧..."）
                self._handle_tool_progress(tool_name, message)
                return
            elif status == "completed":
                inline_text = f"\n\n✅ **{tool_name}**"
            elif status == "failed":
                inline_text = f"\n\n❌ **{tool_name}**"
            else:
                # 其他状态（如 "pending"）：保守处理
                inline_text = f"\n\n📌 **{tool_name}**: {message}"

            if not hasattr(self, '_streaming_buffer'):
                self._streaming_buffer = ""
            self._streaming_buffer += inline_text
            self._schedule_streaming_flush()
            track_event("ui.tool_rendered", tool=tool_name, status=status)

            # 同时更新状态栏
            self._handle_tool_progress(tool_name, message)
            return

        # 追加到缓冲区（节流刷新）
        if not hasattr(self, '_streaming_buffer'):
            self._streaming_buffer = ""
        self._streaming_buffer += token
        self._schedule_streaming_flush()

    def _schedule_streaming_flush(self):
        """启动或重启节流定时器，80ms 内累积多次更新只做一次 setMarkdown。"""
        if not hasattr(self, '_streaming_flush_timer'):
            from PySide6.QtCore import QTimer
            self._streaming_flush_timer = QTimer(self)
            self._streaming_flush_timer.setSingleShot(True)
            self._streaming_flush_timer.setInterval(80)
            self._streaming_flush_timer.timeout.connect(self._flush_streaming_buffer)
        if not self._streaming_flush_timer.isActive():
            self._streaming_flush_timer.start()

    def _handle_tool_progress(self, tool_name: str, message: str):
        """05.5: 处理结构化工具进度。在状态栏或进度区域展示。"""
        # 发射到 UI 进度区域
        thinking_progress = getattr(self, 'thinkingProgress', None)
        if thinking_progress is not None:
            thinking_progress.emit(f"🔧 {tool_name}: {message}")

    def _flush_streaming_buffer(self):
        """节流回调：将缓冲区中的文本刷新到气泡（跳过昂贵的 HTML 后处理）。"""
        text = getattr(self, '_streaming_buffer', "")
        if text:
            t0 = time.perf_counter()
            self._update_streaming_bubble(text, _streaming=True)
            flush_ms = (time.perf_counter() - t0) * 1000
            if self._should_auto_scroll_chat():
                QTimer.singleShot(50, self._force_scroll_to_bottom)
            track_event("ui.bubble_flushed", chars=len(text), flush_ms=round(flush_ms, 2))

    def _on_streaming_done(self, full_text: str):
        """流式完成时调用，仅停止节流定时器并清理缓冲区。

        不再执行 _update_streaming_bubble(text, _streaming=False) 的昂贵最终渲染
        （toHtml/setHtml），因为紧接着 _on_request_finished 会删除流式气泡并用正
        式消息 widget 替换，流式气泡的最终渲染是完全浪费的。
        """
        # 停止节流定时器
        if hasattr(self, '_streaming_flush_timer') and self._streaming_flush_timer.isActive():
            self._streaming_flush_timer.stop()
        if hasattr(self, '_streaming_buffer'):
            self._streaming_buffer = ""

    def _update_streaming_bubble(self, text: str, *, _streaming: bool = False):
        """更新流式输出的气泡文本。"""
        # 查找或创建正在生成的助手气泡
        if not hasattr(self, '_streaming_bubble_widget'):
            self._streaming_bubble_widget = None
        # widget 已被销毁 → 清空引用
        if self._streaming_bubble_widget is not None and not _is_qobject_alive(self._streaming_bubble_widget):
            self._streaming_bubble_widget = None
        # 如果气泡不存在，创建一个临时的"正在输入"气泡
        if self._streaming_bubble_widget is None:
            try:
                self._streaming_bubble_widget = self._create_streaming_bubble()
            except Exception as e:
                return
        # 更新气泡文本
        try:
            self._set_bubble_text(self._streaming_bubble_widget, text, _streaming=_streaming)
        except Exception:
            pass

    def _create_streaming_bubble(self):
        """创建流式输出的临时气泡。复用正常助手消息的 QTextBrowser 结构。"""
        from PySide6.QtWidgets import QWidget, QHBoxLayout, QSizePolicy, QFrame
        from PySide6.QtCore import Qt, QTimer
        from PySide6.QtGui import QTextOption

        chat_layout = getattr(self, 'chat_layout', None)
        chat_container = getattr(self, 'chat_container', None)
        if chat_layout is None or chat_container is None:
            return None

        # row 容器 — 与 _append_message 一致
        row = QWidget(chat_container)
        row.setProperty("chat_row", True)
        row.setStyleSheet("background: transparent;")
        row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(0)

        # 使用 QTextBrowser — 与 _create_text_message_bubble 一致
        bubble = QTextBrowser(row)
        bubble.setObjectName("llmChatBubble")
        bubble.setProperty("chat_bubble", True)
        bubble.setReadOnly(True)
        bubble.setFrameShape(QFrame.Shape.NoFrame)
        bubble.setOpenLinks(False)
        bubble.setOpenExternalLinks(False)
        bubble.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        bubble.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        bubble.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        bubble.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.LinksAccessibleByMouse
        )
        bubble.setLineWrapMode(QTextBrowser.LineWrapMode.WidgetWidth)
        bubble.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        bubble.document().setDocumentMargin(0)
        text_option = bubble.document().defaultTextOption()
        text_option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        bubble.document().setDefaultTextOption(text_option)
        bubble.document().setDefaultStyleSheet(
            "body { background-color: transparent; margin: 0; padding: 0; }"
            "p { margin-top: 0; margin-bottom: 0; }"
            "a { color: #93c5fd; text-decoration: underline; }"
        )
        bubble.setProperty("chat_role", "assistant")
        bubble.setProperty("chat_markdown", True)
        bubble.setProperty("chat_wrap_width", -1)
        bubble.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        # 透明背景 + 浅色文字 — 与助手消息样式一致
        bubble.setStyleSheet(
            "QTextBrowser { background-color: transparent; color: #e5e7eb; border: 1px solid transparent;"
            "border-radius: 0px; padding: 0px; font-size: 13px; }"
            "QTextBrowser::viewport { background-color: transparent; border: none; }"
        )
        self._make_text_browser_viewport_transparent(bubble)

        bubble.setMarkdown("正在生成...")
        row_layout.addWidget(bubble, 1)

        # 插入到布局末尾（在 stretch 之前）
        insert_at = max(0, chat_layout.count() - 1)
        chat_layout.insertWidget(insert_at, row)
        row.show()

        self._streaming_bubble_row = row

        # 触发布局刷新并滚动到底部
        self._request_chat_layout_refresh(row, auto_scroll=True, align_top=False)

        return bubble

    def _set_bubble_text(self, widget, text: str, *, _streaming: bool = False):
        """设置气泡文本（Markdown 渲染）。

        _streaming=True 时跳过昂贵的 _fix_bubble_html_background（双重渲染），
        仅在流式结束后的最终渲染中执行修复。
        """
        if not _is_qobject_alive(widget):
            return
        if isinstance(widget, QTextBrowser):
            widget.setMarkdown(text)
            if not _streaming:
                self._fix_bubble_html_background(widget)
            # 延迟滚动：等布局重新计算后再滚动（不调用 processEvents 避免重入）
            row = self._streaming_bubble_row if hasattr(self, '_streaming_bubble_row') else None
            if _is_qobject_alive(row):
                self._request_chat_layout_refresh(row, auto_scroll=True, align_top=False)

    def _streaming_bubble_style(self) -> str:
        """流式气泡样式（保留兼容，实际样式在 _create_streaming_bubble 中设置）。"""
        return ""

    def _cleanup_streaming_bubble(self):
        """清理流式气泡。"""
        # 停止节流定时器，防止 widget 销毁后定时器触发
        if hasattr(self, '_streaming_flush_timer') and self._streaming_flush_timer.isActive():
            self._streaming_flush_timer.stop()
        # 清理 row 容器（包含 bubble）
        if hasattr(self, '_streaming_bubble_row') and self._streaming_bubble_row:
            try:
                self._streaming_bubble_row.setParent(None)
                self._streaming_bubble_row.deleteLater()
            except Exception:
                pass
            self._streaming_bubble_row = None
        # 兼容旧引用
        if hasattr(self, '_streaming_bubble_widget') and self._streaming_bubble_widget:
            try:
                self._streaming_bubble_widget.setParent(None)
                self._streaming_bubble_widget.deleteLater()
            except Exception:
                pass
            self._streaming_bubble_widget = None
        if hasattr(self, '_streaming_buffer'):
            self._streaming_buffer = ""

    def _sync_sources_from_worker_context(self):
        worker = self._worker
        worker_payload = getattr(worker, "context_payload", None)
        if not isinstance(worker_payload, dict):
            return
        self.context_payload = dict(worker_payload)
        for transient_key in (
            "_session_messages_prepared",
            "_session_messages_original_count",
            "_session_messages_packed_count",
            "_session_messages_covered_until",
        ):
            self.context_payload.pop(transient_key, None)
        self._sync_sources_from_context()

    def _sync_system_prompt_from_worker(self):
        worker = self._worker
        worker_messages = getattr(worker, "messages", None)
        if not isinstance(worker_messages, list) or not worker_messages:
            return
        worker_first = worker_messages[0] if isinstance(worker_messages[0], dict) else None
        if not isinstance(worker_first, dict):
            return
        if str(worker_first.get("role", "") or "").strip() != "system":
            return
        if not self.messages:
            return
        first = self.messages[0] if isinstance(self.messages[0], dict) else None
        if not isinstance(first, dict):
            return
        if str(first.get("role", "") or "").strip() != "system":
            return
        # 若请求期间用户已切换模式，丢弃旧 worker 的 system prompt，防止标记交叉污染
        worker_ctx = getattr(worker, "context_payload", None)
        if isinstance(worker_ctx, dict):
            worker_mode = _normalize_conversation_mode_value(
                worker_ctx.get("conversation_mode", "default")
            )
            if worker_mode != self.current_conversation_mode():
                return
        first["content"] = str(worker_first.get("content", "") or "")

    def _is_current_finish_generation(self, generation: int) -> bool:
        """检测当前 finish generation 是否仍然有效。

        如果用户在分帧过程中发起了新请求，generation 会递增，
        旧帧的回调应丢弃结果，避免状态污染。
        """
        return int(generation) == int(getattr(self, '_request_finish_generation', 0))

    def _on_request_finished(self, ok, explanation, followups, actions, error):
        track_event("ui.request_finished", ok=ok, error=str(error or "")[:120])
        # ═══════════════════════════════════════════════════════════
        # Frame 0: 立即执行的轻量操作 —— 不阻塞事件循环
        # ═══════════════════════════════════════════════════════════
        self._set_loading(False)
        self._cleanup_streaming_bubble()
        self._sync_sources_from_worker_context()
        self._sync_system_prompt_from_worker()
        self._clear_exam_intent_context()

        # 全链路时延监测：输出汇总
        LatencyTracker.instance().finish_request()

        # 递增请求完成代数，后续分帧回调用此值检测是否过期
        self._request_finish_generation = getattr(self, '_request_finish_generation', 0) + 1
        finish_gen = self._request_finish_generation

        if not ok:
            self._finish_active_trace_card("error", collapse=True, persist=True)
            if self._is_anki_connectivity_error(error):
                self._clear_recoverable_request_state()
                message = self._format_anki_error_message(Exception(str(error or "")), action="Anki 操作")
                self._append_message("system", message)
            elif self._is_recoverable_llm_network_error(error):
                self._show_recoverable_request_prompt(str(error or ""))
            else:
                self._clear_recoverable_request_state()
                self._append_message("system", f"请求失败：{error}")
            return

        self._clear_recoverable_request_state()
        explanation_text = str(explanation or "").strip() or "（无内容）"
        self._latest_explanation = _strip_mermaid_code_blocks(explanation_text)
        source_snapshot = [dict(item) for item in self._source_references if isinstance(item, dict)]
        llm_turn_id = str(uuid.uuid4())
        action_snapshot = [dict(item) for item in (actions or []) if isinstance(item, dict)]
        assistant_metadata = {
            "llm_turn_id": llm_turn_id,
            "llm_actions": action_snapshot,
        }

        # ── 闭包捕获数据，传递给后续帧。每帧入口均检测 generation 防过期 ──
        def _frame_1_finish_trace_card():
            """Frame 1: 创建 TraceProcessCard（思考与工具调用卡片）。

            单独分帧：TraceProcessCard._refresh() 内的 setPlainText 对于大量
            trace events（≤240 条）可能消耗 10-50ms，分帧让出事件循环使卡片出
            现前 UI 可处理输入。
            """
            if not self._is_current_finish_generation(finish_gen):
                return
            # 先结束 trace card（process 消息），再加 assistant 消息
            # 确保 _display_messages 中顺序正确：user → process → assistant
            self._finish_active_trace_card("done", collapse=True, persist=True)
            QTimer.singleShot(0, _frame_2_append_assistant)

        def _frame_2_append_assistant():
            """Frame 2: 创建 assistant 消息气泡 + 分隔符 + 持久化。

            _append_message 内的 _build_message_content_widgets 对每个文本段
            调用 setMarkdown + _fix_bubble_html_background（toHtml/setHtml），
            是收尾流程中开销最大的单步（50-300ms）。单独分帧确保 trace card 先
            渲染完成，用户能立刻看到折叠的"思考与工具调用"卡片。
            """
            if not self._is_current_finish_generation(finish_gen):
                return
            self.messages.append({"role": "assistant", "content": explanation_text, **assistant_metadata})
            self._append_message(
                "assistant",
                explanation_text,
                source_references=source_snapshot,
                message_metadata=assistant_metadata,
                sync_state=False,
                skip_persist=True,
            )
            self._append_turn_separator(persist=True, auto_scroll=False, sync_state=False, skip_persist=True)
            # 合并 _persist_current_session：trace card 内部 + 本次 → 共两次持久化
            self._persist_current_session()
            QTimer.singleShot(0, _frame_3_post_actions)

        def _frame_3_post_actions():
            """Frame 3: 应用动作 + 展开笔记 + 同步状态 + 异步摘要。

            这些操作不直接影响对话气泡的显示，放在最后一帧执行，让用户先看到
            完整的对话内容。
            """
            if not self._is_current_finish_generation(finish_gen):
                return
            self._auto_apply_actions(actions, llm_turn_id=llm_turn_id)
            self._update_actions(actions, llm_turn_id=llm_turn_id)
            self._auto_expand_after_answer()
            self._refresh_review_entry_state()
            self._sync_chat_state()
            # 异步会话摘要：响应完成后在后台执行，不阻塞用户
            self._maybe_trigger_async_session_summarize()

        # ── 启动 Frame 1（下一帧执行 trace card 创建） ──
        QTimer.singleShot(0, _frame_1_finish_trace_card)

    def _maybe_trigger_async_session_summarize(self):
        """在后台线程执行异步会话摘要，不阻塞 UI。"""
        should_fn = getattr(self.service, "should_async_summarize_session", None)
        if not callable(should_fn):
            return
        try:
            if not should_fn(self.messages, self.context_payload):
                return
        except Exception:
            return

        # 保存当前上下文快照供后台使用
        ctx_snapshot = dict(self.context_payload) if isinstance(self.context_payload, dict) else {}
        messages_snapshot = list(self.messages)

        def _worker():
            summarize_fn = getattr(self.service, "async_summarize_session_messages", None)
            if not callable(summarize_fn):
                return
            try:
                result = summarize_fn(messages_snapshot, ctx_snapshot)
                if isinstance(result, dict) and result:
                    # 通过信号回到主线程更新 context_payload
                    self._async_summarize_done_signal.emit(result)
            except Exception:
                pass

        import threading
        t = threading.Thread(target=_worker, name="async-session-summarize", daemon=True)
        t.start()

    def _on_async_session_summarize_done(self, memory: dict):
        """主线程回调：将异步摘要结果写入 context_payload。"""
        if not isinstance(memory, dict):
            return
        if not isinstance(self.context_payload, dict):
            self.context_payload = {}
        self.context_payload["session_memory"] = dict(memory)
        self.context_payload.pop("_needs_async_summarize", None)

    def _is_anki_connectivity_error(self, error: object) -> bool:
        raw = str(error or "").strip()
        if not raw:
            return False
        lower_raw = raw.lower()
        direct_markers = (
            "ankiconnect",
            "127.0.0.1:8765",
            "localhost:8765",
            "port 8765",
        )
        if any(marker in lower_raw for marker in direct_markers) or "端口 8765" in raw:
            return True

        refused_markers = (
            "10061",
            "connectionrefusederror",
            "connection refused",
            "积极拒绝",
            "连接被拒绝",
            "无法连接",
        )
        if not any(marker in raw or marker in lower_raw for marker in refused_markers):
            return False
        return self._recent_request_mentions_anki()

    def _recent_request_mentions_anki(self) -> bool:
        markers = (
            "anki",
            "ankiconnect",
            "牌组",
            "卡片",
            "制卡",
            "导入",
            "导出",
            "deck",
            "card",
            "check_anki_connectivity",
            "import_vocabulary_words_to_anki",
        )
        snippets: list[str] = []
        worker = self._worker
        pending = str(getattr(worker, "pending_user_text", "") or "").strip()
        if pending:
            snippets.append(pending)
        for message in list(self.messages or [])[-8:]:
            if not isinstance(message, dict):
                continue
            snippets.append(str(message.get("content", "") or ""))
        context_payload = getattr(worker, "context_payload", None)
        if not isinstance(context_payload, dict):
            context_payload = self.context_payload if isinstance(self.context_payload, dict) else {}
        exam_intent = context_payload.get("exam_intent") if isinstance(context_payload, dict) else None
        if isinstance(exam_intent, dict):
            snippets.append(str(exam_intent.get("intent", "") or ""))
        haystack = "\n".join(snippets).lower()
        return any(marker in haystack for marker in markers)

    def _is_recoverable_llm_network_error(self, error: object) -> bool:
        text = str(error or "").strip().lower()
        if not text:
            return False
        recoverable_markers = [
            "remote closed connection",
            "remote end closed connection",
            "network request failed after",
            "network timeout",
            "incomplete read",
            "empty response body",
            "bad status line",
            "invalid chunk length",
            "malformed response stream",
            "connection reset",
            "connection aborted",
            "temporarily unavailable",
            "http 429",
            "http 502",
            "http 503",
            "http 504",
        ]
        return any(marker in text for marker in recoverable_markers)

    def _show_recoverable_request_prompt(self, error_text: str):
        self._capture_recoverable_request_state()
        self._append_message(
            "system",
            '模型服务连接中断，自动重试仍未恢复。当前任务上下文已保留，可以点击"继续任务"从中断处重新请求；'
            '如果网络或代理暂时不稳定，也可以稍后再点。',
        )
        self._show_recoverable_request_bubble(error_text)

    def _capture_recoverable_request_state(self):
        worker = self._worker
        worker_messages = getattr(worker, "messages", None)
        if isinstance(worker_messages, list) and worker_messages:
            self._recoverable_request_messages = _clone_chat_messages(worker_messages)
        else:
            self._recoverable_request_messages = _clone_chat_messages(self.messages)

        worker_payload = getattr(worker, "context_payload", None)
        if isinstance(worker_payload, dict) and worker_payload:
            self._recoverable_request_context_payload = dict(worker_payload)
        else:
            self._recoverable_request_context_payload = dict(self.context_payload) if isinstance(self.context_payload, dict) else {}

        pending = str(getattr(worker, "pending_user_text", "") or "").strip()
        self._recoverable_request_pending_user_text = pending or self._latest_user_question()

    def _show_recoverable_request_bubble(self, error_text: str):
        self._clear_recoverable_request_bubble()

        row = QWidget(self.chat_container)
        row.setProperty("chat_row", True)
        row.setStyleSheet("background: transparent;")
        row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(0)

        content_host = QWidget(row)
        content_host.setProperty("chat_content", True)
        content_host.setProperty("chat_role", "system")
        content_host.setStyleSheet("background: transparent;")
        content_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        content_layout = QVBoxLayout(content_host)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(6)

        clean_error = str(error_text or "").strip()
        if len(clean_error) > 320:
            clean_error = clean_error[:320] + "..."
        prompt_text = (
            "连接被远端中断，任务没有收到最终回答。\n"
            "可以继续使用已保留的上下文重新请求模型。"
        )
        if clean_error:
            prompt_text += f"\n\n错误摘要：{clean_error}"
        bubble = self._create_text_message_bubble("system", prompt_text, content_host)
        content_layout.addWidget(bubble)

        action_row = QWidget(content_host)
        action_layout = QHBoxLayout(action_row)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.setSpacing(8)
        btn_continue = QPushButton("继续任务", action_row)
        btn_continue.setProperty("llm_btn_role", "secondary")
        btn_continue.clicked.connect(self._continue_recoverable_request)
        btn_dismiss = QPushButton("稍后处理", action_row)
        btn_dismiss.setProperty("llm_btn_role", "ghost")
        btn_dismiss.clicked.connect(self._clear_recoverable_request_bubble)
        action_layout.addWidget(btn_continue)
        action_layout.addWidget(btn_dismiss)
        action_layout.addStretch(1)
        content_layout.addWidget(action_row)

        row_layout.addWidget(content_host, 1)

        insert_at = max(0, self.chat_layout.count() - 1)
        self.chat_layout.insertWidget(insert_at, row)
        self._recoverable_request_row = row
        self._refresh_chat_bubble_widths()
        self._queue_message_visibility(row, align_top=False)

    def _clear_recoverable_request_bubble(self):
        row = getattr(self, "_recoverable_request_row", None)
        self._recoverable_request_row = None
        if row is not None:
            row.deleteLater()

    def _clear_recoverable_request_state(self):
        self._clear_recoverable_request_bubble()
        self._recoverable_request_messages = []
        self._recoverable_request_context_payload = {}
        self._recoverable_request_pending_user_text = ""

    def _continue_recoverable_request(self):
        if self._is_loading:
            return
        if not self._recoverable_request_messages:
            self._append_message("system", "当前没有可继续的中断任务。")
            self._clear_recoverable_request_state()
            return

        self._clear_recoverable_request_bubble()
        self.messages = _clone_chat_messages(self._recoverable_request_messages)
        self.context_payload = dict(self._recoverable_request_context_payload)
        continuation_note = (
            "上一轮模型请求因网络连接中断，没有返回最终回答。"
            "请基于当前已有对话上下文和工具结果继续完成用户任务；"
            "避免重复已经完成的工具调用，除非必须重新验证。"
        )
        last_content = ""
        if self.messages and isinstance(self.messages[-1], dict):
            last_content = str(self.messages[-1].get("content", "") or "")
        if continuation_note not in last_content:
            self.messages.append({"role": "system", "content": continuation_note})
        self._pending_request_user_text = str(self._recoverable_request_pending_user_text or "").strip() or self._latest_user_question()
        self._append_message("system", "正在继续上次中断的任务...", persist=False)
        self._run_request()

    def _auto_expand_after_answer(self):
        if not callable(self._knowledge_note_handler):
            return
        if not str(self._latest_explanation or "").strip():
            return
        payload = {
            "selected_text": self.selected_text,
            "explanation": self._latest_explanation,
            "context_payload": dict(self.context_payload),
            "latest_question": self._latest_user_question(),
            "auto_expand_only": True,
        }
        try:
            self._knowledge_note_handler(payload)
        except Exception:
            return

    def _on_continuation_required(self, loop_count: int, reason: str = "interval_checkpoint"):
        self._awaiting_continue = True
        prompt_text = self._format_continue_prompt_text(int(loop_count), reason, question=False)
        self._current_progress_msg = prompt_text
        self.loading_hint.setText(prompt_text)
        self.loading_hint.setVisible(True)
        if self.loading_dots_timer.isActive():
            self.loading_dots_timer.stop()
        self._show_continue_prompt_bubble(int(loop_count), reason)

    def _format_continue_prompt_text(self, loop_count: int, reason: str = "interval_checkpoint", *, question: bool = True) -> str:
        clean_reason = str(reason or "interval_checkpoint").strip()
        suffix = "？" if question else ""
        if clean_reason == "max_total_ms_exceeded":
            return f"已达到思考时间上限，是否继续思考{suffix}"
        if clean_reason == "max_tool_calls_exceeded":
            return f"已达到工具调用上限，是否继续思考{suffix}"
        if clean_reason == "max_rounds_exceeded":
            return f"已完成 {int(loop_count)} 轮工具调用，达到当前轮数上限，是否继续思考{suffix}"
        return f"已完成 {int(loop_count)} 轮工具调用，是否继续思考{suffix}"

    def _show_continue_prompt_bubble(self, loop_count: int, reason: str = "interval_checkpoint"):
        self._clear_continue_prompt_bubble()

        row = QWidget(self.chat_container)
        row.setProperty("chat_row", True)
        row.setStyleSheet("background: transparent;")
        row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(0)

        content_host = QWidget(row)
        content_host.setProperty("chat_content", True)
        content_host.setProperty("chat_role", "user")
        content_host.setStyleSheet("background: transparent;")
        content_host.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

        content_layout = QVBoxLayout(content_host)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(6)

        prompt_text = self._format_continue_prompt_text(int(loop_count), reason, question=True)
        bubble_frame = self._create_user_message_bubble_frame(prompt_text, content_host)
        content_layout.addWidget(bubble_frame)

        action_row = QWidget(content_host)
        action_layout = QHBoxLayout(action_row)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.setSpacing(8)
        btn_continue = QPushButton("继续思考", action_row)
        btn_continue.setProperty("llm_btn_role", "secondary")
        btn_continue.clicked.connect(lambda _checked=False: self._on_continue_prompt_decision(True))
        btn_stop = QPushButton("到此为止", action_row)
        btn_stop.setProperty("llm_btn_role", "ghost")
        btn_stop.clicked.connect(lambda _checked=False: self._on_continue_prompt_decision(False))
        action_layout.addWidget(btn_continue)
        action_layout.addWidget(btn_stop)
        action_layout.addStretch(1)
        content_layout.addWidget(action_row)

        row_layout.addWidget(content_host)
        row_layout.addStretch(1)

        insert_at = max(0, self.chat_layout.count() - 1)
        self.chat_layout.insertWidget(insert_at, row)
        self._continue_prompt_row = row
        self._refresh_chat_bubble_widths()
        self._queue_message_visibility(row, align_top=False)

    def _clear_continue_prompt_bubble(self):
        row = self._continue_prompt_row
        self._continue_prompt_row = None
        if row is not None:
            row.deleteLater()

    def _show_toc_draft_continue_prompt_bubble(self, action: dict):
        self._clear_toc_draft_continue_prompt_bubble()
        self._toc_draft_continue_action = dict(action) if isinstance(action, dict) else {}

        row = QWidget(self.chat_container)
        row.setProperty("chat_row", True)
        row.setStyleSheet("background: transparent;")
        row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(0)

        content_host = QWidget(row)
        content_host.setProperty("chat_content", True)
        content_host.setProperty("chat_role", "user")
        content_host.setStyleSheet("background: transparent;")
        content_host.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

        content_layout = QVBoxLayout(content_host)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(6)

        candidates = action.get("toc_candidates", []) if isinstance(action, dict) else []
        count = len(candidates) if isinstance(candidates, list) else 0
        prompt_text = f"目录修改草稿已生成（{count} 项）。是否在对话区继续检查并确认？"
        bubble_frame = self._create_user_message_bubble_frame(prompt_text, content_host)
        content_layout.addWidget(bubble_frame)

        action_row = QWidget(content_host)
        action_layout = QHBoxLayout(action_row)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.setSpacing(8)
        btn_continue = QPushButton("继续处理", action_row)
        btn_continue.setProperty("llm_btn_role", "secondary")
        btn_continue.clicked.connect(lambda _checked=False: self._on_toc_draft_continue_prompt_decision(True))
        btn_stop = QPushButton("到此为止", action_row)
        btn_stop.setProperty("llm_btn_role", "ghost")
        btn_stop.clicked.connect(lambda _checked=False: self._on_toc_draft_continue_prompt_decision(False))
        action_layout.addWidget(btn_continue)
        action_layout.addWidget(btn_stop)
        action_layout.addStretch(1)
        content_layout.addWidget(action_row)

        row_layout.addWidget(content_host)
        row_layout.addStretch(1)

        insert_at = max(0, self.chat_layout.count() - 1)
        self.chat_layout.insertWidget(insert_at, row)
        self._toc_draft_continue_prompt_row = row
        self._refresh_chat_bubble_widths()
        self._queue_message_visibility(row, align_top=False)

    def _clear_toc_draft_continue_prompt_bubble(self):
        row = self._toc_draft_continue_prompt_row
        self._toc_draft_continue_prompt_row = None
        if row is not None:
            row.deleteLater()

    def _on_toc_draft_continue_prompt_decision(self, should_continue: bool):
        action = dict(self._toc_draft_continue_action or {})
        self._toc_draft_continue_action = None
        self._clear_toc_draft_continue_prompt_bubble()
        if should_continue:
            self._continue_toc_draft_action_in_chat(action)

    def _continue_toc_draft_action_in_chat(self, action: dict):
        if self._is_loading:
            self._append_message("system", "当前请求仍在处理中，稍后再继续目录修改草稿。", persist=False)
            return

        candidates = []
        raw_candidates = action.get("toc_candidates", []) if isinstance(action, dict) else []
        if isinstance(raw_candidates, list):
            for item in raw_candidates:
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title", "") or "").strip()
                if not title:
                    continue
                try:
                    level = max(1, int(item.get("level", 1) or 1))
                    page = int(item.get("page", 0) or 0)
                except Exception:
                    continue
                if page <= 0:
                    continue
                candidates.append({"level": level, "title": title, "page": page})
        if not candidates:
            self._append_message("system", "目录修改草稿为空，无法继续处理。", persist=False)
            return

        filepath = str(action.get("filepath", "") or "").strip() or self._resolve_active_filepath()
        question = "继续处理目录修改草稿"
        system_note = (
            "当前已有一份由工具生成的目录修改草稿。请在对话区继续处理，不要打开目录编辑器、"
            "不要返回 open_toc_editor_preview 或 continue_toc_draft_in_chat action。"
            "先用简洁清单说明主要修改点和风险；只有当用户明确确认应用时，才调用 edit_toc，并把下方目录草稿 JSON 作为 toc 参数直接写入。"
            f"\n目录草稿 JSON：{json.dumps(candidates, ensure_ascii=False)}"
        )

        if filepath:
            if not isinstance(self.context_payload, dict):
                self.context_payload = {}
            self.context_payload["filepath"] = filepath
        runtime_payload = self._build_light_runtime_context_payload(pending_user_text=question)
        runtime_payload["toc_preview_candidates"] = candidates
        runtime_payload["toc_action_mode"] = "chat"
        if filepath:
            runtime_payload["filepath"] = filepath

        self.messages.append({"role": "system", "content": system_note})
        self.messages.append({"role": "user", "content": question})
        self._append_message("user", question, persist=False, sync_state=False)
        self._display_messages.append({"role": "user", "content": question})
        self._pending_request_user_text = question
        self._pending_runtime_context_payload = dict(runtime_payload)
        self._run_request()
        QTimer.singleShot(80, self._persist_current_session)

    def _on_continue_prompt_decision(self, should_continue: bool):
        worker = self._worker
        self._clear_continue_prompt_bubble()
        if worker is None:
            self._awaiting_continue = False
            return
        try:
            worker.resolve_continuation(bool(should_continue))
        except Exception:
            return

        self._awaiting_continue = False
        if should_continue:
            self._current_progress_msg = "正在继续思考"
            self.loading_hint.setVisible(True)
            if not self.loading_dots_timer.isActive():
                self.loading_dots_timer.start()
        else:
            self._current_progress_msg = "已停止继续思考"
            self.loading_hint.setText("已停止继续思考")
            self.loading_hint.setVisible(True)

    def _on_worker_thread_finished(self):
        worker = self.sender()
        if isinstance(worker, QThread):
            log_thread_event(self, "finished", worker, name="llm-explain-worker")
        self._release_worker(worker)

    def _apply_runtime_theme_styles(self):
        started_at = time.perf_counter()
        accent = ThemeEngine.sanitize_user_color(ThemeEngine.get_runtime_accent_color(self), "#4f86f7")
        accent_hover = ThemeEngine._adjust_toward(accent, "#ffffff", 0.14)
        accent_pressed = ThemeEngine._adjust_toward(accent, "#0f1115", 0.22)
        accent_soft = ThemeEngine._rgba(accent, 0.14)
        accent_border = ThemeEngine._adjust_toward(accent, "#ffffff", 0.10)
        accent_line = ThemeEngine._rgba(accent, 0.62)
        accent_line_soft = ThemeEngine._rgba(accent, 0.38)
        button_text = ThemeEngine.pick_contrast_text(accent, preferred="#f8fafc")
        repository = getattr(self.service, "repository", None)
        get_style_settings = getattr(repository, "get_style_settings", None)
        style_settings = None
        if callable(get_style_settings):
            try:
                style_settings = get_style_settings()
            except Exception:
                style_settings = None
        sidebar_bg = getattr(style_settings, "background_color", "#1e2127") or "#1e2127"
        sidebar_text_raw = getattr(style_settings, "text_color", "#d1d5db") or "#d1d5db"
        sidebar_text = ThemeEngine.night_dim(sidebar_text_raw)
        sidebar_border = getattr(style_settings, "secondary_color", "#2b2d31") or "#2b2d31"
        is_sidebar_mode = self._presentation_mode == "sidebar"
        night_opacity = ThemeEngine.get_night_mode_opacity()
        theme_signature = (
            accent,
            sidebar_bg,
            sidebar_text,
            sidebar_border,
            bool(is_sidebar_mode),
            f"night:{night_opacity:.2f}",
        )
        if self._theme_signature == theme_signature and getattr(self, "_dialog_theme_tokens", None):
            self._update_workspace_toggle_button()
            return
        self._theme_signature = theme_signature
        panel_bg = sidebar_bg if is_sidebar_mode else "#1b1f27"
        panel_border = "none" if is_sidebar_mode else "1px solid #2b3240"
        panel_radius = "0px" if is_sidebar_mode else "10px"
        secondary_bg = "#1f2937"
        secondary_hover = "#273244"
        secondary_pressed = ThemeEngine._adjust_toward(secondary_bg, "#0f1115", 0.22)
        secondary_border = "#374151"
        ghost_bg = "transparent"
        ghost_hover = "rgba(255,255,255,0.06)"
        ghost_pressed = "rgba(255,255,255,0.10)"
        warn_bg = "#8a6a18"
        warn_hover = "#9b7820"
        warn_pressed = ThemeEngine._adjust_toward(warn_bg, "#0f1115", 0.18)
        danger_bg = "#8b2e35"
        danger_hover = "#9b3740"
        danger_pressed = ThemeEngine._adjust_toward(danger_bg, "#0f1115", 0.18)
        disabled_bg = "#374151"
        disabled_text = "#9ca3af"
        disabled_border = "#4b5563"

        # 夜间模式文字变暗
        dimmed_text = ThemeEngine.night_dim("#e5e7eb")
        dimmed_hint = ThemeEngine.night_dim("#9ca3af")
        dimmed_f8 = ThemeEngine.night_dim("#f8fafc")

        self.setStyleSheet(
            f"QWidget#llmChatPanel {{ background: {panel_bg}; border: {panel_border}; border-radius: {panel_radius}; }}"
            f"QWidget#llmChatPanel QLabel {{ color: {sidebar_text}; background: transparent; }}"
            f"QWidget#llmChatPanel QLabel[llm_section_title='true'] {{ color: {dimmed_f8}; font-weight: 700; font-size: 10pt; padding: 3px 0 3px 8px; border-left: 3px solid {accent}; }}"
            "QWidget#llmChatPanel QLabel[llm_hint='true'] { color: #9ca3af; font-size: 9pt; }"
            "QWidget#llmChatPanel QWidget#llmConversationPane { background: transparent; }"
            "QWidget#llmChatPanel QWidget#llmWorkspacePane { background: transparent; }"
            f"QWidget#llmChatPanel QFrame#llmSeparatorLine {{ background: transparent; border: none; border-top: 1px solid {accent_line}; margin: 7px 0 4px 0; }}"
            f"QWidget#llmChatPanel QFrame#llmComposerCard {{ background: #11151b; border: 1px solid {sidebar_border}; border-radius: 12px; }}"
            f"QWidget#llmChatPanel QPlainTextEdit#llmChatInput {{ background: #0f141c; color: {dimmed_text}; border: 1px solid {accent_border}; border-radius: 12px; padding: 8px 10px; }}"
            f"QWidget#llmChatPanel QPlainTextEdit#llmChatInput:focus {{ border: 1px solid {accent}; }}"
            f"QWidget#llmChatPanel QWidget#llmExpandableTextRow {{ background: transparent; }}"
            f"QWidget#llmChatPanel QLineEdit#llmExpandableTextLine {{ background: #0f141c; color: #cbd5e1; border: 1px solid {accent_line_soft}; border-radius: 8px; padding: 6px 8px; }}"
            f"QWidget#llmChatPanel QLineEdit#llmExpandableTextLine:hover {{ border: 1px solid {accent_line}; }}"
            f"QWidget#llmChatPanel QPushButton {{ background: {accent}; color: {button_text}; border: 1px solid {accent_border}; border-radius: 10px; padding: 6px 10px; }}"
            f"QWidget#llmChatPanel QPushButton:hover {{ background: {accent_hover}; }}"
            f"QWidget#llmChatPanel QPushButton:pressed {{ background: {accent_pressed}; }}"
            f"QWidget#llmChatPanel QPushButton:focus {{ border: 1px solid {accent_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='send'], QWidget#llmChatPanel QPushButton[llm_btn_role='accent'] {{ background: {accent}; color: {button_text}; border: 1px solid {accent_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='send']:hover, QWidget#llmChatPanel QPushButton[llm_btn_role='accent']:hover {{ background: {accent_hover}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='send']:pressed, QWidget#llmChatPanel QPushButton[llm_btn_role='accent']:pressed {{ background: {accent_pressed}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='send']:focus, QWidget#llmChatPanel QPushButton[llm_btn_role='accent']:focus {{ border: 1px solid {accent_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='send']:disabled, QWidget#llmChatPanel QPushButton[llm_btn_role='accent']:disabled {{ background: {disabled_bg}; color: {disabled_text}; border: 1px solid {disabled_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='secondary'] {{ background: {secondary_bg}; color: {dimmed_text}; border: 1px solid {accent_line}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='secondary']:hover {{ background: {secondary_hover}; border: 1px solid {accent_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='secondary']:pressed {{ background: {secondary_pressed}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='secondary']:focus {{ border: 1px solid {accent_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='secondary']:disabled {{ background: {disabled_bg}; color: {disabled_text}; border: 1px solid {disabled_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='toggle'] {{ background: {secondary_bg}; color: {dimmed_hint}; border: 1px solid #4b5563; font-size: 12px; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='toggle']:hover {{ background: {secondary_hover}; border: 1px solid #6b7280; color: #d1d5db; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='toggle']:pressed {{ background: {secondary_pressed}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='toggle']:focus {{ border: 1px solid {accent_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='toggle'][llm_toggle_active='true'] {{ background: {accent_soft}; color: {accent}; border: 1px solid {accent}; font-weight: 600; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='toggle'][llm_toggle_active='true']:hover {{ background: {accent_soft}; border: 1px solid {accent_hover}; }}"

            f"QWidget#llmChatPanel QPushButton[llm_btn_role='icon_toggle'] {{ background: {secondary_bg}; color: {dimmed_text}; border: 1px solid {accent_line}; border-radius: 8px; padding: 0; min-width: 28px; max-width: 28px; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='icon_toggle']:hover {{ background: {secondary_hover}; border: 1px solid {accent_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='icon_toggle']:pressed {{ background: {secondary_pressed}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='icon_toggle']:focus {{ border: 1px solid {accent_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='icon_toggle']:disabled {{ background: {disabled_bg}; border: 1px solid {disabled_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='icon_toggle'][llm_toggle_active='true'] {{ background: {accent_soft}; border: 1px solid {accent_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='icon_toggle'][llm_toggle_active='true']:pressed {{ background: {accent_pressed}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='ghost'] {{ background: {ghost_bg}; color: #cbd5e1; border: 1px solid {accent_line}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='ghost']:hover {{ background: {ghost_hover}; border: 1px solid {accent_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='ghost']:pressed {{ background: {ghost_pressed}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='ghost']:focus {{ border: 1px solid {accent_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='ghost']:disabled {{ background: transparent; color: {disabled_text}; border: 1px solid {disabled_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='warn'] {{ background: {warn_bg}; color: #fef3c7; border: 1px solid {accent_line}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='warn']:hover {{ background: {warn_hover}; border: 1px solid {accent_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='warn']:pressed {{ background: {warn_pressed}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='warn']:focus {{ border: 1px solid {accent_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='warn']:disabled {{ background: {disabled_bg}; color: {disabled_text}; border: 1px solid {disabled_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='danger'] {{ background: {danger_bg}; color: #fee2e2; border: 1px solid {accent_line}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='danger']:hover {{ background: {danger_hover}; border: 1px solid {accent_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='danger']:pressed {{ background: {danger_pressed}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='danger']:focus {{ border: 1px solid {accent_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_btn_role='danger']:disabled {{ background: {disabled_bg}; color: {disabled_text}; border: 1px solid {disabled_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_message_tool='true'] {{ background: transparent; color: #9fb7dc; border: 1px solid {accent_line}; padding: 2px 6px; border-radius: 6px; }}"
            f"QWidget#llmChatPanel QPushButton[llm_message_tool='true']:hover {{ background: rgba(255,255,255,0.05); color: #dbeafe; border: 1px solid {accent_border}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_message_tool='true']:pressed {{ background: rgba(255,255,255,0.09); color: {dimmed_f8}; }}"
            f"QWidget#llmChatPanel QPushButton[llm_message_tool='true']:focus {{ border: 1px solid {accent_border}; }}"
            f"QWidget#llmChatPanel QPushButton:disabled {{ background: {disabled_bg}; color: {disabled_text}; border: 1px solid {disabled_border}; }}"
            "QWidget#llmChatPanel QSplitter::handle { background: transparent; }"
            "QWidget#llmChatPanel QSplitter::handle:horizontal { margin-left: -4px; margin-right: -4px; }"
            f"QWidget#llmChatPanel QSplitter::handle:hover {{ background: {accent_soft}; border-radius: 4px; }}"
            f"QWidget#llmChatPanel QFrame#llmWorkspaceTabsFrame {{ background: #11151b; border: 1px solid {accent_line_soft}; border-radius: 12px; }}"
            "QWidget#llmChatPanel QTabWidget#llmWorkspaceTabs { background: transparent; border: none; }"
            "QWidget#llmChatPanel QTabWidget#llmWorkspaceTabs::pane { border: none; background: transparent; top: 0px; }"
            "QWidget#llmChatPanel QTabWidget#llmWorkspaceTabs::tab-bar { alignment: center; left: 0px; right: 0px; }"
            f"QWidget#llmChatPanel QTabWidget#llmWorkspaceTabs QTabBar {{ background: transparent; qproperty-expanding: true; }}"
            "QWidget#llmChatPanel QTabWidget#llmWorkspaceTabs QTabBar::tab { background: transparent; color: #9ca3af; padding: 8px 12px; margin: 5px 0 3px 0; border: none; text-align: center; }"
            "QWidget#llmChatPanel QTabWidget#llmWorkspaceTabs QTabBar::tab:hover { color: #e5e7eb; }"
            f"QWidget#llmChatPanel QTabWidget#llmWorkspaceTabs QTabBar::tab:selected {{ color: {dimmed_f8}; border-bottom: 2px solid {accent}; font-weight: 600; }}"
            f"QWidget#llmChatPanel QListWidget#llmSessionHistoryList {{ background: #0f141c; border: 1px solid {sidebar_border}; border-radius: 10px; padding: 4px; }}"
            "QWidget#llmChatPanel QListWidget#llmSessionHistoryList::item { padding: 8px 10px; border-radius: 8px; margin: 2px 0; }"
            f"QWidget#llmChatPanel QListWidget#llmSessionHistoryList::item:selected {{ background: {accent_soft}; color: {dimmed_f8}; }}"
            "QWidget#llmChatPanel QWidget#llmChatContainer { background: transparent; }"
            "QWidget#llmChatPanel QWidget[chat_row='true'] { background: transparent; }"
            "QWidget#llmChatPanel QWidget[chat_content='true'] { background: transparent; }"
        )

        workspace_stylesheet = (
            "QWidget#llmWorkspacePane { background: transparent; }"
            "QWidget#llmWorkspaceContent { background: transparent; }"
            f"QWidget#llmWorkspacePane QLabel {{ color: {sidebar_text}; background: transparent; }}"
            f"QWidget#llmWorkspacePane QLabel[llm_section_title='true'] {{ color: #f8fafc; font-weight: 700; font-size: 10pt; padding: 3px 0 3px 8px; border-left: 3px solid {accent}; }}"
            "QWidget#llmWorkspacePane QLabel[llm_hint='true'] { color: #9ca3af; font-size: 9pt; }"
            f"QWidget#llmWorkspacePane QFrame#llmSeparatorLine {{ background: transparent; border: none; border-top: 1px solid {accent_line}; margin: 7px 0 4px 0; }}"
            f"QWidget#llmWorkspacePane QLineEdit#llmExpandableTextLine {{ background: #0f141c; color: #cbd5e1; border: 1px solid {accent_line_soft}; border-radius: 8px; padding: 6px 8px; }}"
            f"QWidget#llmWorkspacePane QLineEdit#llmExpandableTextLine:hover {{ border: 1px solid {accent_line}; }}"
            # 功能区按钮基础样式：更大圆角、更舒适的内边距、微弱的背景层次
            f"QWidget#llmWorkspacePane QPushButton {{ background: {secondary_bg}; color: #e5e7eb; border: 1px solid {accent_line}; border-radius: 10px; padding: 7px 14px; font-size: 9.5pt; }}"
            f"QWidget#llmWorkspacePane QPushButton:hover {{ background: {secondary_hover}; border: 1px solid {accent_border}; }}"
            f"QWidget#llmWorkspacePane QPushButton:pressed {{ background: {secondary_pressed}; }}"
            f"QWidget#llmWorkspacePane QPushButton:focus {{ border: 1px solid {accent_border}; }}"
            f"QWidget#llmWorkspacePane QPushButton:disabled {{ background: {disabled_bg}; color: {disabled_text}; border: 1px solid {disabled_border}; }}"
            # accent：主操作按钮（打开应试工作台、答对等），更醒目
            f"QWidget#llmWorkspacePane QPushButton[llm_btn_role='send'], QWidget#llmWorkspacePane QPushButton[llm_btn_role='accent'] {{ background: {accent}; color: {button_text}; border: 1px solid {accent_border}; font-weight: 600; }}"
            f"QWidget#llmWorkspacePane QPushButton[llm_btn_role='send']:hover, QWidget#llmWorkspacePane QPushButton[llm_btn_role='accent']:hover {{ background: {accent_hover}; border: 1px solid {accent_border}; }}"
            # warn / danger / ghost 保持与对话区一致
            f"QWidget#llmWorkspacePane QPushButton[llm_btn_role='warn'] {{ background: {warn_bg}; color: #fef3c7; border: 1px solid {accent_line}; }}"
            f"QWidget#llmWorkspacePane QPushButton[llm_btn_role='warn']:hover {{ background: {warn_hover}; border: 1px solid {accent_border}; }}"
            f"QWidget#llmWorkspacePane QPushButton[llm_btn_role='danger'] {{ background: {danger_bg}; color: #fee2e2; border: 1px solid {accent_line}; }}"
            f"QWidget#llmWorkspacePane QPushButton[llm_btn_role='danger']:hover {{ background: {danger_hover}; border: 1px solid {accent_border}; }}"
            f"QWidget#llmWorkspacePane QPushButton[llm_btn_role='ghost'] {{ background: {ghost_bg}; color: #cbd5e1; border: 1px solid {accent_line}; }}"
            f"QWidget#llmWorkspacePane QPushButton[llm_btn_role='ghost']:hover {{ background: {ghost_hover}; border: 1px solid {accent_border}; }}"
            # icon_toggle：收起按钮等图标按钮
            f"QWidget#llmWorkspacePane QPushButton[llm_btn_role='icon_toggle'] {{ background: {secondary_bg}; color: #e5e7eb; border: 1px solid {accent_line}; border-radius: 8px; padding: 0; min-width: 28px; max-width: 28px; }}"
            f"QWidget#llmWorkspacePane QPushButton[llm_btn_role='icon_toggle']:hover {{ background: {secondary_hover}; border: 1px solid {accent_border}; }}"
            f"QWidget#llmWorkspacePane QPushButton[llm_btn_role='icon_toggle'][llm_toggle_active='true'] {{ background: {accent_soft}; border: 1px solid {accent_border}; }}"
            # workspace_action：功能区专属主操作按钮（创建新对话、开始应试回忆等）
            f"QWidget#llmWorkspacePane QPushButton[llm_btn_role='workspace_action'] {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {accent_soft}, stop:1 {secondary_bg}); color: #f1f5f9; border: 1px solid {accent_border}; border-radius: 10px; padding: 8px 16px; font-weight: 600; font-size: 9.5pt; }}"
            f"QWidget#llmWorkspacePane QPushButton[llm_btn_role='workspace_action']:hover {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {accent}, stop:1 {accent_soft}); border: 1px solid {accent}; }}"
            f"QWidget#llmWorkspacePane QPushButton[llm_btn_role='workspace_action']:pressed {{ background: {accent_pressed}; }}"
            f"QWidget#llmWorkspacePane QPushButton[llm_btn_role='workspace_action']:disabled {{ background: {disabled_bg}; color: {disabled_text}; border: 1px solid {disabled_border}; }}"
            f"QWidget#llmWorkspacePane QFrame#llmWorkspaceTabsFrame {{ background: #11151b; border: 1px solid {accent_line_soft}; border-radius: 12px; }}"
            "QWidget#llmWorkspacePane QTabWidget#llmWorkspaceTabs { background: transparent; border: none; }"
            "QWidget#llmWorkspacePane QTabWidget#llmWorkspaceTabs::pane { border: none; background: transparent; top: 0px; }"
            "QWidget#llmWorkspacePane QTabWidget#llmWorkspaceTabs::tab-bar { alignment: center; left: 0px; right: 0px; }"
            f"QWidget#llmWorkspacePane QTabWidget#llmWorkspaceTabs QTabBar {{ background: transparent; qproperty-expanding: true; }}"
            "QWidget#llmWorkspacePane QTabWidget#llmWorkspaceTabs QTabBar::tab { background: transparent; color: #9ca3af; padding: 8px 12px; margin: 5px 0 3px 0; border: none; text-align: center; }"
            "QWidget#llmWorkspacePane QTabWidget#llmWorkspaceTabs QTabBar::tab:hover { color: #e5e7eb; }"
            f"QWidget#llmWorkspacePane QTabWidget#llmWorkspaceTabs QTabBar::tab:selected {{ color: #f8fafc; border-bottom: 2px solid {accent}; font-weight: 600; }}"
        )
        workspace_panel = getattr(self, "workspace_panel", None)
        if isinstance(workspace_panel, QWidget):
            workspace_panel.setStyleSheet(workspace_stylesheet)

        self._dialog_theme_tokens = {
            "accent": accent,
            "accent_hover": accent_hover,
            "accent_pressed": accent_pressed,
            "accent_soft": accent_soft,
            "accent_border": accent_border,
            "button_text": button_text,
        }
        chat_container = getattr(self, "chat_container", None)
        text_bubble_count = 0
        input_bubble_count = 0
        frame_bubble_count = 0
        if isinstance(chat_container, QWidget):
            text_bubbles = chat_container.findChildren(QTextBrowser)
            text_bubble_count = len(text_bubbles)
            for bubble in text_bubbles:
                if bool(bubble.property("chat_bubble")):
                    self._apply_message_bubble_style(bubble, str(bubble.property("chat_role") or "assistant"))
            input_bubbles = chat_container.findChildren(AutoGrowChatInput)
            input_bubble_count = len(input_bubbles)
            for editor in input_bubbles:
                if bool(editor.property("chat_bubble")):
                    self._apply_user_message_input_style(editor)
            frame_bubbles = chat_container.findChildren(QFrame)
            frame_bubble_count = len(frame_bubbles)
            for frame in frame_bubbles:
                if bool(frame.property("chat_bubble_frame")):
                    self._apply_user_message_bubble_frame_style(frame)
        self._update_workspace_toggle_button()
        self._log_chat_ui_operation_if_slow(
            "apply_runtime_theme_styles",
            started_at,
            threshold_ms=120,
            extra={
                "text_bubble_count": text_bubble_count,
                "input_bubble_count": input_bubble_count,
                "frame_bubble_count": frame_bubble_count,
                "sidebar_mode": bool(is_sidebar_mode),
            },
        )

    def _apply_user_message_bubble_frame_style(self, frame: QFrame):
        tokens = getattr(self, "_dialog_theme_tokens", {}) or {}
        accent = str(tokens.get("accent", ThemeEngine.get_runtime_accent_color(self)) or "#4f86f7")
        accent_soft = str(tokens.get("accent_soft", ThemeEngine._rgba(accent, 0.14)) or ThemeEngine._rgba(accent, 0.14))
        accent_border = str(tokens.get("accent_border", ThemeEngine._adjust_toward(accent, "#ffffff", 0.10)) or accent)
        frame.setStyleSheet(
            f"QFrame#llmUserChatBubbleFrame {{ background-color: {accent_soft};"
            f" border: 1px solid {accent_border}; border-radius: 16px; }}"
        )

    def _apply_message_bubble_style(self, bubble: QTextBrowser, role_key: str):
        if role_key == "user":
            color = ThemeEngine.night_dim("#f3f4f6")
        elif role_key == "assistant":
            color = ThemeEngine.night_dim("#e5e7eb")
        else:
            color = ThemeEngine.night_dim("#cbd5e1")
        bubble.setStyleSheet(
            f"QTextBrowser {{ background: transparent; background-color: transparent;"
            f" color: {color}; border: none; border-radius: 0px;"
            f" padding: 0px; font-size: 13px; }}"
            "QTextBrowser::viewport { background: transparent; background-color: transparent; border: none; }"
        )
        self._make_text_browser_viewport_transparent(bubble)

    def _apply_user_message_input_style(self, editor: AutoGrowChatInput):
        dimmed = ThemeEngine.night_dim("#f3f4f6")
        editor.setStyleSheet(
            f"QPlainTextEdit {{ background: transparent; background-color: transparent; color: {dimmed};"
            " border: none; border-radius: 0px; padding: 0px; font-size: 13px; }"
            "QPlainTextEdit::viewport { background: transparent; background-color: transparent; border: none; }"
        )
        editor.setFrameShape(QFrame.Shape.NoFrame)
        editor.setAutoFillBackground(False)
        editor.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
        transparent_palette = editor.palette()
        transparent_palette.setColor(QPalette.ColorRole.Base, Qt.GlobalColor.transparent)
        transparent_palette.setColor(QPalette.ColorRole.Window, Qt.GlobalColor.transparent)
        editor.setPalette(transparent_palette)
        viewport = editor.viewport()
        viewport.setAutoFillBackground(False)
        viewport.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        viewport.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
        viewport.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        viewport.setPalette(transparent_palette)
        viewport.setStyleSheet("background: transparent; background-color: transparent; border: none;")

    def _create_text_message_bubble(self, role_key: str, text_value: str, parent: QWidget) -> QTextBrowser:
        bubble = _SelectionAwareTextBrowser(parent)
        bubble.setObjectName("llmChatBubble")
        bubble.setProperty("chat_bubble", True)
        bubble.setReadOnly(True)
        bubble.setFrameShape(QFrame.Shape.NoFrame)
        bubble.setOpenLinks(False)
        bubble.setOpenExternalLinks(False)
        bubble.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        bubble.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        bubble.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._make_text_browser_viewport_transparent(bubble)
        bubble.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.LinksAccessibleByMouse
        )
        bubble.setLineWrapMode(QTextBrowser.LineWrapMode.WidgetWidth)
        bubble.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        bubble.document().setDocumentMargin(0)
        text_option = bubble.document().defaultTextOption()
        text_option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        bubble.document().setDefaultTextOption(text_option)
        bubble.document().setDefaultStyleSheet(
            "body { background-color: transparent; margin: 0; padding: 0; }"
            "p { margin-top: 0; margin-bottom: 0; }"
            "a { color: #93c5fd; text-decoration: underline; }"
        )
        bubble.setProperty("chat_role", role_key or "assistant")
        bubble.setProperty("chat_raw_text", str(text_value or ""))
        bubble.setProperty("chat_markdown", role_key in {"assistant", "system"})
        bubble.setProperty("chat_wrap_width", -1)
        bubble.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        bubble.anchorClicked.connect(self._on_message_link_clicked)
        self._apply_message_bubble_style(bubble, role_key)
        if role_key in {"assistant", "system"}:
            self._set_markdown_bubble_content(bubble, str(text_value or ""))
        else:
            bubble.setPlainText(text_value)
        self._on_chat_text_browser_created(bubble)
        return bubble

    def _create_user_message_bubble_frame(self, text_value: str, parent: QWidget) -> QFrame:
        frame = QFrame(parent)
        frame.setObjectName("llmUserChatBubbleFrame")
        frame.setProperty("chat_bubble_frame", True)
        frame.setProperty("chat_role", "user")
        frame.setFrameShape(QFrame.Shape.NoFrame)
        frame.setAutoFillBackground(False)
        frame.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        frame.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._apply_user_message_bubble_frame_style(frame)

        layout = QVBoxLayout(frame)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(0)

        bubble = self._create_user_message_input_bubble(text_value, frame)
        layout.addWidget(bubble)
        return frame

    def _create_user_message_input_bubble(self, text_value: str, parent: QWidget) -> AutoGrowChatInput:
        editor = AutoGrowChatInput(parent, read_only=True, submit_on_return=False, extra_height=2)
        editor.setObjectName("llmUserChatInputBubble")
        editor.setProperty("chat_bubble", True)
        editor.setProperty("chat_role", "user")
        editor.setProperty("chat_raw_text", str(text_value or ""))
        editor.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        editor.setPlainText(str(text_value or ""))
        self._apply_user_message_input_style(editor)
        editor.sync_height_to_document()
        self._on_chat_input_bubble_created(editor)
        return editor

    def _make_text_browser_viewport_transparent(self, bubble: QTextBrowser):
        bubble.setAutoFillBackground(False)
        bubble.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)

        transparent_palette = bubble.palette()
        transparent_palette.setColor(QPalette.ColorRole.Base, Qt.GlobalColor.transparent)
        transparent_palette.setColor(QPalette.ColorRole.Window, Qt.GlobalColor.transparent)
        bubble.setPalette(transparent_palette)

        viewport = bubble.viewport()
        viewport.setAutoFillBackground(False)
        viewport.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        viewport.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
        viewport.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        viewport.setPalette(transparent_palette)
        viewport.setStyleSheet("background: transparent; background-color: transparent; border: none;")

    def _fix_bubble_html_background(self, bubble: QTextBrowser):
        """修复 Qt6 setMarkdown 生成的 white-space: pre-wrap，并覆盖内联颜色。

        优化：避免逐 fragment 遍历；用 QTextCursor.Document 一次性覆盖前景色（O(1)）。
        """
        from PySide6.QtGui import QTextCursor, QTextCharFormat
        doc = bubble.document()
        # 修复 white-space: pre-wrap — 仅在确实存在时才做 toHtml/setHtml
        html = bubble.toHtml()
        if "white-space: pre-wrap;" in html:
            html = html.replace("white-space: pre-wrap;", "white-space: normal;")
            bubble.setHtml(html)
            doc = bubble.document()
        # 夜间模式：一次性选择整个文档 mergeCharFormat，O(1) 替代逐 fragment 迭代
        if ThemeEngine.get_night_mode_opacity() > 0:
            dimmed = ThemeEngine.night_dim("#e5e7eb")
            cursor = QTextCursor(doc)
            cursor.select(QTextCursor.SelectionType.Document)
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(dimmed))
            cursor.mergeCharFormat(fmt)

    def _set_markdown_bubble_content(self, bubble: QTextBrowser, text_value: str):
        bubble.setMarkdown(self._normalize_markdown_text(text_value))
        self._fix_bubble_html_background(bubble)

    def _apply_text_wrap_width(self, bubble: QTextBrowser, wrap_width: int):
        target_wrap_width = max(20, int(wrap_width or 0))
        try:
            previous_width = int(bubble.property("chat_wrap_width") or -1)
        except Exception:
            previous_width = -1
        width_unchanged = (previous_width == target_wrap_width)
        if width_unchanged and bool(bubble.property("chat_content_wrapped")):
            return
        bubble.setLineWrapMode(QTextBrowser.LineWrapMode.FixedPixelWidth)
        bubble.setLineWrapColumnOrWidth(target_wrap_width)
        bubble.setProperty("chat_wrap_width", target_wrap_width)
        # 仅在宽度真正变化时才重新渲染内容，避免 _refresh_chat_bubble_widths
        # 触发不必要的 setMarkdown 重渲染（会导致白色背景闪现）。
        if not width_unchanged:
            raw_text = str(bubble.property("chat_raw_text") or "")
            use_markdown = bool(bubble.property("chat_markdown"))
            if use_markdown:
                self._set_markdown_bubble_content(bubble, raw_text)
            else:
                bubble.setPlainText(raw_text)
            bubble.setLineWrapMode(QTextBrowser.LineWrapMode.FixedPixelWidth)
            bubble.setLineWrapColumnOrWidth(target_wrap_width)
        bubble.setProperty("chat_content_wrapped", True)

    def _build_message_content_widgets(self, role_key: str, text_value: str, parent: QWidget) -> list[QWidget]:
        if role_key not in {"assistant", "system"}:
            if role_key == "user":
                return [self._create_user_message_bubble_frame(text_value, parent)]
            return [self._create_text_message_bubble(role_key, text_value, parent)]

        pool = getattr(self, "_web_pool", None)
        widgets: list[QWidget] = []
        for segment in _split_markdown_mermaid_blocks(text_value):
            kind = str(segment.get("kind", "") or "").strip().lower()
            content = str(segment.get("content", "") or "")
            if not content.strip():
                continue
            if kind == "mermaid":
                if role_key == "assistant" and pool is not None:
                    widgets.append(
                        LazyWebView("关系图", "mermaid", content, pool, parent)
                    )
                elif role_key == "assistant":
                    widgets.append(MermaidPreviewCard(content, parent))
                else:
                    widgets.append(self._create_text_message_bubble(role_key, f"```mermaid\n{content}\n```", parent))
            elif _can_render_latex_markdown() and _contains_latex_math(content):
                if pool is not None:
                    widgets.append(
                        LazyWebView("LaTeX", "latex", self._normalize_markdown_text(content), pool, parent)
                    )
                else:
                    widgets.append(
                        LatexMarkdownCard(
                            self._normalize_markdown_text(content),
                            parent,
                            link_handler=self._on_message_link_clicked,
                            role_key=role_key,
                        )
                    )
            else:
                widgets.append(self._create_text_message_bubble(role_key, content, parent))

        return widgets or [self._create_text_message_bubble(role_key, text_value, parent)]

    def _create_message_tools_row(
        self,
        role_key: str,
        text_value: str,
        parent: QWidget,
        linked_question: str | None = None,
        source_references: list[dict] | None = None,
        llm_turn_id: str = "",
    ) -> QWidget | None:
        if role_key != "assistant":
            return None
        tools_row = QWidget(parent)
        tools_row.setStyleSheet("background: transparent;")
        tools_layout = QHBoxLayout(tools_row)
        tools_layout.setContentsMargins(0, 0, 0, 0)
        tools_layout.setSpacing(10)

        latest_question = str(linked_question or self._latest_user_question() or "").strip()
        buttons = [
            ("复制", "copy", text_value, latest_question),
            ("刷新", "refresh", text_value, latest_question),
            ("撤回", "undo", text_value, latest_question),
        ]
        refs_payload = [dict(item) for item in (source_references or []) if isinstance(item, dict)]
        if refs_payload:
            buttons.append(("来源", "sources", text_value, latest_question))
        for label, action_name, raw_text, question in buttons:
            btn = QPushButton(label, tools_row)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setProperty("llm_message_tool", True)
            btn.setProperty("message_tool_action", action_name)
            btn.setProperty("message_tool_text", str(raw_text or ""))
            btn.setProperty("message_tool_question", str(question or ""))
            if llm_turn_id:
                btn.setProperty("message_tool_turn_id", str(llm_turn_id))
            if action_name == "sources":
                btn.setProperty("message_tool_sources", refs_payload)
            btn.clicked.connect(self._on_message_tool_clicked)
            tools_layout.addWidget(btn)
            self._message_tool_buttons.append(btn)
        tools_layout.addStretch(1)
        return tools_row

    def _on_message_tool_clicked(self):
        btn = self.sender()
        if not isinstance(btn, QPushButton):
            return
        action_name = str(btn.property("message_tool_action") or "").strip().lower()
        question = str(btn.property("message_tool_question") or "").strip()
        answer_text = str(btn.property("message_tool_text") or "")
        turn_id = str(btn.property("message_tool_turn_id") or "").strip()
        if action_name == "copy":
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(answer_text)
            return
        if action_name == "sources":
            refs_value = btn.property("message_tool_sources")
            refs_payload = refs_value if isinstance(refs_value, list) else []
            self._show_sources_dialog(refs_payload)
            return
        if action_name == "refresh":
            if self._is_loading:
                return
            if not question:
                return
            reply = QMessageBox.question(
                self,
                "重新回答",
                "将删除这一轮问答，并基于同一个问题重新生成回答。是否继续？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            if not self._remove_conversation_turn(question, answer_text):
                return
            self.input_edit.setText(question)
            self.input_edit.selectAll()
            self._on_manual_question()
            return
        if action_name == "undo":
            if self._is_loading:
                return
            if not question:
                return
            reply = QMessageBox.question(
                self,
                "撤回问答",
                "将删除这一轮问答，把问题放回输入框，并撤回该回答已执行的 AI 工具操作。是否继续？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            if not self._undo_llm_turn_actions(turn_id):
                return
            if not self._remove_conversation_turn(question, answer_text):
                return
            self.input_edit.setText(question)
            self.input_edit.setFocus()
            self.input_edit.selectAll()

    def _refresh_message_tool_states(self):
        started_at = time.perf_counter()
        alive_buttons: list[QPushButton] = []
        for btn in list(getattr(self, "_message_tool_buttons", [])):
            try:
                if not isinstance(btn, QPushButton) or not bool(btn.property("llm_message_tool")):
                    continue
                action_name = str(btn.property("message_tool_action") or "").strip().lower()
                if action_name in {"copy", "sources"}:
                    btn.setEnabled(True)
                else:
                    btn.setEnabled(not self._is_loading)
                alive_buttons.append(btn)
            except RuntimeError:
                continue
        self._message_tool_buttons = alive_buttons
        self._log_chat_ui_operation_if_slow(
            "refresh_message_tool_states",
            started_at,
            threshold_ms=40,
            extra={"tool_button_count": len(alive_buttons)},
        )

    def _build_process_display_row(self, events: list[dict[str, Any]], collapsed: bool, card: TraceProcessCard | None = None) -> dict[str, Any]:
        clean_events = _clone_trace_events(events)
        row = {
            "role": "process",
            "content": f"思考与工具调用（{len(clean_events)} 条记录）",
            "trace_events": clean_events,
            "collapsed": bool(collapsed),
        }
        # 持久化时间信息（使用墙钟时间，确保重启后可恢复）
        if card is not None:
            row["started_at_wall"] = float(time.time())  # 墙钟时间用于持久化
            row["elapsed_seconds"] = float(card._elapsed_seconds())
        return row

    def _append_process_message(
        self,
        trace_events: list[dict[str, Any]] | None = None,
        *,
        collapsed: bool = True,
        persist: bool = True,
        auto_scroll: bool = True,
        active: bool = False,
        insert_at: int | None = None,
        sync_state: bool = True,
        final_status: str = "done",
        started_at_wall: float | None = None,
        elapsed_seconds: float | None = None,
    ) -> TraceProcessCard:
        events = _clone_trace_events(trace_events or [])

        row = QWidget(self.chat_container)
        row.setProperty("chat_row", True)
        row.setStyleSheet("background: transparent;")
        row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(0)

        content_host = QWidget(row)
        content_host.setProperty("chat_content", True)
        content_host.setProperty("chat_role", "process")
        content_host.setStyleSheet("background: transparent;")
        content_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        content_layout = QVBoxLayout(content_host)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(6)

        card = TraceProcessCard(content_host)
        # 先设置时间信息，再 set_final_status 会触发 _refresh_header
        if started_at_wall is not None and elapsed_seconds is not None and elapsed_seconds > 0:
            card._started_at = time.monotonic() - elapsed_seconds
            card._finished_at = time.monotonic()
        card.set_events(events)
        card.set_collapsed(collapsed)
        card.set_final_status(final_status)
        card.autoFollowInterrupted.connect(lambda row=row: self._cancel_pending_trace_scroll(row))
        # 思考/工具调用窗口参与统一选区管理
        card.body.selectionChanged.connect(self._on_chat_selectionable_changed)
        card.body.focusGained.connect(self._on_chat_widget_focus_gained)
        content_layout.addWidget(card)

        row_layout.addWidget(content_host, 1)
        target_insert_at = max(0, self.chat_layout.count() - 1) if insert_at is None else max(0, int(insert_at))
        self.chat_layout.insertWidget(target_insert_at, row)

        display_index: int | None = None
        if persist:
            self._display_messages.append(self._build_process_display_row(events, collapsed, card=card))
            display_index = len(self._display_messages) - 1
            self._persist_current_session()

        if active:
            self._active_trace_card = card
            self._active_trace_row = row
            self._active_trace_display_index = display_index
            self._active_trace_events = list(events)

        if sync_state:
            self._sync_chat_state()
        self._request_chat_layout_refresh(row, auto_scroll=auto_scroll, align_top=False)
        return card

    def _cancel_pending_trace_scroll(self, row_widget: QWidget | None):
        pending_target = self._pending_scroll_target
        if pending_target is None:
            return
        pending_row, _align_top = pending_target
        if pending_row is row_widget:
            self._pending_scroll_target = None

    def _start_process_trace_card(self):
        self._active_trace_card = None
        self._active_trace_row = None
        self._active_trace_display_index = None
        self._active_trace_events = []
        self._append_process_message(
            [],
            collapsed=False,
            persist=False,
            auto_scroll=True,
            active=True,
            sync_state=False,
            final_status="running",
        )

    def _sync_active_trace_display_message(self, *, collapsed: bool | None = None, sync_state: bool = False):
        index = self._active_trace_display_index
        if index is None:
            return
        if index < 0 or index >= len(self._display_messages):
            return
        card = self._active_trace_card
        is_collapsed = bool(card.is_collapsed()) if isinstance(card, TraceProcessCard) else False
        if collapsed is not None:
            is_collapsed = bool(collapsed)
        self._display_messages[index] = self._build_process_display_row(self._active_trace_events, is_collapsed, card=card if isinstance(card, TraceProcessCard) else None)
        if sync_state:
            self._sync_chat_state()

    def _on_trace_event(self, event: dict):
        if not isinstance(event, dict):
            return
        cloned = _clone_trace_events([event])
        if not cloned:
            return
        clean_event = cloned[0]
        # 静默累积事件，回复完毕后统一创建折叠卡片
        self._active_trace_events.append(clean_event)
        self._active_trace_events = self._active_trace_events[-240:]

        event_type = str(clean_event.get("type", "") or "").strip()

        # 流式期间：内联到流式气泡（不创建 TraceProcessCard）
        if getattr(self, "_is_loading", False):
            inline_text = self._format_trace_event_inline(clean_event)
            if inline_text:
                if not hasattr(self, '_streaming_buffer'):
                    self._streaming_buffer = ""
                self._streaming_buffer += inline_text
                # 使用节流刷新，避免多个 trace 事件在短时间内触发大量 setMarkdown
                self._schedule_streaming_flush()
                # 工具调用/思考信息显示时延迟滚动到底部，确保布局完成
                if self._should_auto_scroll_chat():
                    QTimer.singleShot(50, self._force_scroll_to_bottom)

        # 工具状态更新到状态栏
        if event_type == "tool_started":
            self._show_runtime_tool_status(clean_event.get("tool"))
        elif event_type == "state_changed" and self._is_final_answer_stage_event(clean_event):
            self._hide_runtime_tool_status()
        if event_type == "context_compressed" and not self._is_tool_context_compression_event(clean_event):
            self._show_context_compression_notice(clean_event)

    def _format_trace_event_inline(self, event: dict) -> str:
        """将 trace 事件格式化为内联 Markdown 文本，用于流式气泡。"""
        event_type = str(event.get("type", "") or "").strip()
        title = str(event.get("title", "") or "").strip()
        detail = str(event.get("detail", "") or "").strip()
        status = str(event.get("status", "") or "").strip()
        tool_name = str(event.get("tool", "") or "").strip()

        if event_type == "thinking_started":
            # 思考指示已由 streaming_callback ([💭|thinking]) 通道在 _on_streaming_token 中实时渲染
            # 此 trace 事件仅累积到 _active_trace_events 供跟踪卡片使用，不内联到气泡
            return ""

        if event_type == "thinking_summary":
            emoji = "⏳" if status == "running" else "✅"
            text = detail or title
            if text:
                return f"\n\n{emoji} *{text}*"
            return ""

        if event_type == "tool_started":
            # 工具开始已由 streaming_callback ([tool_name|started]) 通道在 _on_streaming_token 中实时渲染
            # 此 trace 事件仅累积到 _active_trace_events 供跟踪卡片使用，不内联到气泡
            return ""

        if event_type == "tool_finished":
            # 工具完成已由 streaming_callback ([tool_name|completed]) 通道在 _on_streaming_token 中实时渲染
            # 此 trace 事件仅累积到 _active_trace_events 供跟踪卡片使用，不内联到气泡
            return ""

        if event_type == "state_changed":
            if self._is_final_answer_stage_event(event):
                return "\n\n✍️ *正在生成回答...*"
            text = detail or title
            if text:
                return f"\n\n📋 *{text}*"
            return ""

        if event_type == "context_compressed":
            return "\n\n📦 *上下文已压缩*"

        text = detail or title
        if text and len(text) < 200:
            return f"\n\n💡 *{text}*"
        return ""

    def _tool_display_name_zh(self, tool_name: Any) -> str:
        raw_name = str(tool_name or "").strip()
        if not raw_name:
            return ""
        return TOOL_DISPLAY_NAMES_ZH.get(raw_name, raw_name)

    def _show_runtime_tool_status(self, tool_name: Any):
        display_name = self._tool_display_name_zh(tool_name)
        if not display_name:
            return
        self._current_progress_msg = f"正在调用工具：{display_name}"
        self._thinking_dot_count = 0
        self.loading_hint.setText(self._current_progress_msg)
        self.loading_hint.setVisible(True)
        if not self._awaiting_continue and not self.loading_dots_timer.isActive():
            self.loading_dots_timer.start()

    def _hide_runtime_tool_status(self):
        current_msg = str(getattr(self, "_current_progress_msg", "") or "")
        if current_msg.startswith("正在调用工具："):
            self._current_progress_msg = ""
        current_text = str(self.loading_hint.text() or "")
        if current_text.startswith("正在调用工具："):
            self.loading_hint.setText("")
            self.loading_hint.setVisible(False)

    def _is_final_answer_stage_event(self, event: dict[str, Any]) -> bool:
        if not isinstance(event, dict):
            return False
        fields = (
            event.get("title"),
            event.get("detail"),
            event.get("status"),
            event.get("state"),
        )
        text = " ".join(str(item or "") for item in fields).strip()
        if not text:
            return False
        lowered = text.lower()
        explicit_states = {"summarizing", "summary", "finalizing", "generating_answer"}
        state = str(event.get("state", "") or "").strip().lower()
        status = str(event.get("status", "") or "").strip().lower()
        if state in explicit_states or status in explicit_states:
            return True
        return any(
            marker in text
            for marker in ("整理最终结论", "整理最终", "最终结论", "生成回答", "整理回答")
        ) or "final answer" in lowered or "summariz" in lowered

    def _is_tool_context_compression_event(self, event: dict[str, Any]) -> bool:
        if not isinstance(event, dict):
            return False
        result = event.get("result")
        source = ""
        if isinstance(result, dict):
            source = str(result.get("source", "") or "").strip().lower()
        if source in {"tool_result", "tool_context_budget", "tool_observation", "tool_result_context"}:
            return True
        if str(event.get("tool", "") or "").strip():
            return True
        return False

    def _show_context_compression_notice(self, event: dict[str, Any]):
        detail = str(event.get("detail", "") or "").strip()
        tool = str(event.get("tool", "") or "").strip()
        if detail:
            notice = f"上下文已压缩：{detail}"
        elif tool:
            notice = f"上下文已压缩：工具 {tool} 的返回内容较长，已压缩后写入模型上下文。"
        else:
            notice = "上下文已压缩：较长内容已压缩后写入模型上下文。"
        self._append_message("system", notice, persist=False, auto_scroll=True, sync_state=False)

    def _finish_active_trace_card(self, status: str = "done", *, collapse: bool = True, persist: bool = True):
        card = self._active_trace_card

        # 流式期间未创建卡片 → 用累积事件创建折叠卡片
        if not isinstance(card, TraceProcessCard):
            if self._active_trace_events:
                # 计算已用时间
                started_at_wall = getattr(self, '_trace_started_at', None)
                elapsed_seconds = 0.0
                if started_at_wall is not None:
                    elapsed_seconds = max(0.0, time.time() - started_at_wall)
                self._append_process_message(
                    self._active_trace_events,
                    collapsed=True,
                    persist=persist,
                    auto_scroll=False,
                    active=False,
                    sync_state=True,
                    final_status=status,
                    started_at_wall=started_at_wall,
                    elapsed_seconds=elapsed_seconds,
                )
            self._active_trace_card = None
            self._active_trace_row = None
            self._active_trace_display_index = None
            self._active_trace_events = []
            return

        # 已有卡片 → 正常结束流程
        self._flush_pending_trace_layout_refresh()
        card.flush_pending_refresh()
        card.set_final_status(status)
        if collapse:
            card.set_collapsed(True)
        if self._active_trace_display_index is None:
            self._display_messages.append(
                self._build_process_display_row(self._active_trace_events, bool(card.is_collapsed()), card=card)
            )
            self._active_trace_display_index = len(self._display_messages) - 1
        self._sync_active_trace_display_message(collapsed=card.is_collapsed(), sync_state=True)
        if persist:
            self._persist_current_session()
        self._active_trace_card = None
        self._active_trace_row = None
        self._active_trace_display_index = None
        self._active_trace_events = []

    def _append_turn_separator(self, *, persist: bool = True, auto_scroll: bool = False, insert_at: int | None = None, sync_state: bool = True, skip_persist: bool = False):
        row = QWidget(self.chat_container)
        row.setProperty("chat_row", True)
        row.setProperty("chat_role", "separator")
        row.setStyleSheet("background: transparent;")
        row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 2, 0, 2)
        row_layout.setSpacing(0)
        row_layout.addWidget(SeparatorLine(row), 1)

        target_insert_at = max(0, self.chat_layout.count() - 1) if insert_at is None else max(0, int(insert_at))
        self.chat_layout.insertWidget(target_insert_at, row)

        if persist:
            self._display_messages.append({"role": "separator", "content": ""})
            if not skip_persist:
                self._persist_current_session()

        if sync_state:
            self._sync_chat_state()
        if auto_scroll:
            self._queue_message_visibility(row, align_top=False)

    def _append_message(
        self,
        role,
        text,
        persist: bool = True,
        auto_scroll: bool = True,
        linked_question: str | None = None,
        source_references: list[dict] | None = None,
        message_metadata: dict[str, Any] | None = None,
        insert_at: int | None = None,
        sync_state: bool = True,
        skip_persist: bool = False,
    ):
        started_at = time.perf_counter()
        role_key = str(role or "").strip().lower()
        is_user = role_key == "user"
        is_system = role_key == "system"

        if self._continue_prompt_row is not None:
            self._clear_continue_prompt_bubble()

        row = QWidget(self.chat_container)
        row.setProperty("chat_row", True)
        row.setStyleSheet("background: transparent;")
        row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(0)
        text_value = str(text or "")
        metadata = dict(message_metadata) if isinstance(message_metadata, dict) else {}
        llm_turn_id = str(metadata.get("llm_turn_id", "") or "").strip()

        content_host = QWidget(row)
        content_host.setProperty("chat_content", True)
        content_host.setProperty("chat_role", role_key or "assistant")
        content_host.setStyleSheet("background: transparent;")
        content_host.setSizePolicy(
            QSizePolicy.Policy.Preferred if is_user else QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        content_layout = QVBoxLayout(content_host)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(6)
        for widget in self._build_message_content_widgets(role_key, text_value, content_host):
            content_layout.addWidget(widget)
        effective_question = linked_question
        if role_key == "assistant" and not effective_question:
            effective_question = self._latest_user_question()
        tools_row = self._create_message_tools_row(
            role_key,
            text_value,
            content_host,
            effective_question,
            source_references=source_references,
            llm_turn_id=llm_turn_id,
        )
        if tools_row is not None:
            content_layout.addWidget(tools_row)

        if is_user:
            row_layout.addStretch(1)
            row_layout.addWidget(content_host)
        else:
            row_layout.addWidget(content_host, 1)
            if is_system:
                row_layout.addStretch(0)

        target_insert_at = max(0, self.chat_layout.count() - 1) if insert_at is None else max(0, int(insert_at))
        self.chat_layout.insertWidget(target_insert_at, row)

        if persist:
            row_payload: dict[str, Any] = {"role": role_key or "assistant", "content": text_value}
            if llm_turn_id:
                row_payload["llm_turn_id"] = llm_turn_id
            raw_actions = metadata.get("llm_actions", [])
            if isinstance(raw_actions, list):
                actions = [dict(item) for item in raw_actions if isinstance(item, dict)]
                if actions:
                    row_payload["llm_actions"] = actions
            self._display_messages.append(row_payload)
            if not skip_persist:
                self._persist_current_session()

        if sync_state:
            self._sync_chat_state()
        if not is_user:
            self._refresh_message_tool_states()

        self._request_chat_layout_refresh(row, auto_scroll=auto_scroll, align_top=False)
        self._log_chat_ui_operation_if_slow(
            "append_message",
            started_at,
            threshold_ms=120,
            extra={
                "role": role_key or "assistant",
                "content_length": len(text_value),
                "persist": bool(persist),
                "auto_scroll": bool(auto_scroll),
                "sync_state": bool(sync_state),
            },
        )

    def _queue_message_visibility(self, row_widget: QWidget, align_top: bool = True):
        if row_widget is None:
            return
        self._request_chat_layout_refresh(row_widget, auto_scroll=True, align_top=align_top)

    def _normalize_markdown_text(self, text: str) -> str:
        raw = str(text or "")
        if not raw.strip():
            return ""
        # Convert bare URLs to markdown autolinks for clickable interaction.
        return re.sub(r"(?P<url>https?://[^\s<]+)", r"<\g<url>>", raw)

    def _on_message_link_clicked(self, url: QUrl):
        if not isinstance(url, QUrl):
            return
        if not url.isValid():
            return
        scheme = str(url.scheme() or "").strip().lower()
        if scheme and scheme not in {"http", "https", "mailto", "file"}:
            self._append_message("system", f"不支持的链接协议: {scheme}")
            return
        QDesktopServices.openUrl(url)

    def _clear_chat_messages(self):
        started_at = time.perf_counter()
        self._older_messages_row = None
        self._lazy_view_activation_pending.clear()
        if self._web_pool is not None:
            self._web_pool.clear()
        while self.chat_layout.count() > 1:
            item = self.chat_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._message_tool_buttons = []
        self._continue_prompt_row = None
        self._toc_draft_continue_prompt_row = None
        self._toc_draft_continue_action = None
        self._active_trace_card = None
        self._active_trace_row = None
        self._active_trace_display_index = None
        self._active_trace_events = []
        self._log_chat_ui_operation_if_slow("clear_chat_messages", started_at, threshold_ms=60)

    def _scroll_chat_to_bottom(self):
        bar = self.chat_scroll.verticalScrollBar()
        self._set_chat_scroll_value(bar.maximum())

    def _force_scroll_to_bottom(self):
        """强制滚动到底部，用于流式输出时确保最新内容可见。"""
        scroll = getattr(self, 'chat_scroll', None)
        if scroll is None:
            return
        # 强制处理待处理的布局事件，确保滚动条范围已更新
        QApplication.processEvents()
        bar = scroll.verticalScrollBar()
        # 使用 ensureWidgetVisible 确保最后一个 widget 可见
        count = self.chat_layout.count()
        if count > 0:
            last_item = self.chat_layout.itemAt(count - 1)
            if last_item and last_item.widget():
                scroll.ensureWidgetVisible(last_item.widget(), 0, 0)
        # 再次强制设置到最底部，确保完全到底
        QApplication.processEvents()
        bar.setValue(bar.maximum())

    def _scroll_message_to_visible(self, row_widget: QWidget | None = None, align_top: bool = False):
        if row_widget is not None:
            self._programmatic_chat_scroll_depth += 1
            try:
                self.chat_scroll.ensureWidgetVisible(row_widget, 0, 12)
            finally:
                self._programmatic_chat_scroll_depth = max(0, self._programmatic_chat_scroll_depth - 1)
            if align_top:
                bar = self.chat_scroll.verticalScrollBar()
                self._set_chat_scroll_value(max(0, row_widget.y() - 8))
                return
        self._scroll_chat_to_bottom()

    def _set_chat_scroll_value(self, value: int):
        bar = self.chat_scroll.verticalScrollBar()
        self._programmatic_chat_scroll_depth += 1
        try:
            bar.setValue(int(value or 0))
        finally:
            self._programmatic_chat_scroll_depth = max(0, self._programmatic_chat_scroll_depth - 1)

    def _user_message_bubble_frame_for_widget(self, widget: QWidget) -> QFrame | None:
        parent = widget.parentWidget()
        while parent is not None and parent is not self.chat_container:
            if isinstance(parent, QFrame) and bool(parent.property("chat_bubble_frame")):
                return parent
            parent = parent.parentWidget()
        return None

    def _refresh_user_message_input_bubble_width(self, bubble: AutoGrowChatInput, max_width: int):
        frame = self._user_message_bubble_frame_for_widget(bubble)
        bubble.setMinimumWidth(0)
        bubble.setMaximumWidth(16777215)
        if frame is not None:
            frame.setMinimumWidth(0)
            frame.setMaximumWidth(16777215)
            frame.setMinimumHeight(0)
            frame.setMaximumHeight(16777215)

        frame_horizontal_padding = 26 if frame is not None else 0
        frame_vertical_padding = 18 if frame is not None else 0
        natural_content_width = max(20, int(bubble.natural_content_width()) + 2)
        target_frame_width = min(max(40, int(max_width or 0)), natural_content_width + frame_horizontal_padding)
        target_content_width = max(20, target_frame_width - frame_horizontal_padding)

        bubble.setFixedWidth(target_content_width)
        bubble.sync_height_to_document(target_content_width)
        content_height = max(20, int(bubble.height() or bubble.sizeHint().height()))
        if frame is not None:
            frame.setFixedWidth(target_content_width + frame_horizontal_padding)
            frame.setFixedHeight(max(36, content_height + frame_vertical_padding))

    def _update_lazy_view_visibility(self) -> None:
        """滚动时检测 LazyWebView 可见性：可见的激活，不可见的降级为快照。"""
        scroll = getattr(self, "chat_scroll", None)
        if scroll is None:
            return
        viewport = scroll.viewport()
        if viewport is None:
            return
        vr = viewport.rect()
        pending_activate: list[LazyWebView] = []
        for i in range(self.chat_layout.count()):
            item = self.chat_layout.itemAt(i)
            if item is None:
                continue
            row = item.widget()
            if row is None:
                continue
            for lazy in row.findChildren(LazyWebView):
                try:
                    top_left = lazy.mapTo(viewport, QPoint(0, 0))
                    bottom_right = lazy.mapTo(
                        viewport, QPoint(lazy.width(), lazy.height())
                    )
                except Exception:
                    continue
                is_visible = not (
                    bottom_right.y() < vr.top() or top_left.y() > vr.bottom()
                )
                if is_visible:
                    if lazy._state == "placeholder":
                        pending_activate.append(lazy)
                else:
                    if lazy._state == "active":
                        lazy.deactivate_to_snapshot()
        # 延迟激活，合并同一帧内的多次滚动事件
        for lazy in pending_activate:
            lazy_id = id(lazy)
            if lazy_id not in self._lazy_view_activation_pending:
                self._lazy_view_activation_pending.add(lazy_id)
                QTimer.singleShot(
                    60,
                    lambda lv=lazy, lid=lazy_id: self._deferred_activate_lazy_view(lv, lid),
                )

    def _deferred_activate_lazy_view(self, lazy: LazyWebView, lazy_id: int) -> None:
        self._lazy_view_activation_pending.discard(lazy_id)
        if lazy._state == "placeholder" and lazy._is_in_viewport():
            lazy.activate()

    def _refresh_chat_bubble_widths(self, new_row: QWidget | None = None):
        started_at = time.perf_counter()
        if not self.isVisible():
            return
        viewport = self.chat_scroll.viewport()
        if viewport is None:
            return

        # Use chat_scroll width exclusively, not viewport, to avoid V-scrollbar oscillation bugs.
        # We proactively subtract 18px to account for a potential vertical scrollbar.
        # This guarantees that bubbles won't suddenly overflow when the scrollbar appears,
        # which doesn't trigger a panel resizeEvent.
        base_width = self.chat_scroll.width() - 18
        available_width = max(160, base_width - 24)
        assistant_bubble_width = max(140, available_width - 18)

        user_host_max_width = max(140, int(available_width * 0.85))
        # P3: new_row 非空时只遍历新行的直接子控件；全量刷新（resize 等）仍遍历全部
        search_root: QWidget = new_row if new_row is not None and _is_qobject_alive(new_row) else self.chat_container
        content_hosts = search_root.findChildren(QWidget)
        for host in content_hosts:
            if not bool(host.property("chat_content")):
                continue
            role_key = str(host.property("chat_role") or "assistant").strip().lower()
            if role_key == "assistant":
                host.setMinimumWidth(0)
                host.setMaximumWidth(assistant_bubble_width)
            elif role_key == "user":
                host.setMinimumWidth(0)
                host.setMaximumWidth(user_host_max_width)
            else:
                host.setMinimumWidth(0)
                host.setMaximumWidth(available_width)
            if isinstance(host, LazyWebView):
                host.set_content_width(assistant_bubble_width)

        container_layout = self.chat_container.layout()
        if container_layout is not None:
            container_layout.activate()

        input_bubbles = search_root.findChildren(AutoGrowChatInput)
        for bubble in input_bubbles:
            if not bool(bubble.property("chat_bubble")):
                continue
            role_key = str(bubble.property("chat_role") or "assistant").strip().lower()
            if role_key == "user":
                self._refresh_user_message_input_bubble_width(bubble, user_host_max_width)

        text_bubbles = search_root.findChildren(QTextBrowser)
        for bubble in text_bubbles:
            if not bool(bubble.property("chat_bubble")):
                continue
            
            # Reset constraints to clear any deadlock before recalculating
            bubble.setMinimumWidth(0)
            bubble.setMaximumWidth(16777215)
            
            role_key = str(bubble.property("chat_role") or "assistant").strip().lower()
            if role_key == "user":
                frame = self._user_message_bubble_frame_for_widget(bubble)
                if frame is not None:
                    frame.setMinimumWidth(0)
                    frame.setMaximumWidth(16777215)
                    frame.setMinimumHeight(0)
                    frame.setMaximumHeight(16777215)
                max_width = user_host_max_width
                bubble.setLineWrapMode(QTextBrowser.LineWrapMode.NoWrap)
                bubble.document().setTextWidth(-1)
                bubble.document().adjustSize()
                frame_horizontal_padding = 26 if frame is not None else 0
                frame_vertical_padding = 18 if frame is not None else 0
                natural_content_width = max(20, int(bubble.document().idealWidth()))
                target_frame_width = min(max_width, natural_content_width + frame_horizontal_padding)
                target_content_width = max(20, target_frame_width - frame_horizontal_padding)
                self._apply_text_wrap_width(bubble, target_content_width)
                bubble.document().adjustSize()
                bubble.setFixedWidth(target_content_width)
                content_height = max(20, int(bubble.document().size().height()) + 2)
                bubble.setFixedHeight(content_height)
                if frame is not None:
                    frame.setFixedWidth(target_content_width + frame_horizontal_padding)
                    frame.setFixedHeight(max(36, content_height + frame_vertical_padding))
                    continue
                vertical_padding = 18
            elif role_key == "assistant":
                max_width = assistant_bubble_width
                target_width = max_width
                self._apply_text_wrap_width(bubble, target_width - 6)
                bubble.setFixedWidth(target_width)
                vertical_padding = 6
            else:
                max_width = available_width
                target_width = max_width
                self._apply_text_wrap_width(bubble, target_width - 24)
                bubble.setFixedWidth(target_width)
                vertical_padding = 22
            target_h = max(24 if role_key == "assistant" else 36, int(bubble.document().size().height()) + vertical_padding)
            bubble.setFixedHeight(target_h)
        mermaid_cards = search_root.findChildren(MermaidPreviewCard)
        for card in mermaid_cards:
            if not bool(card.property("chat_mermaid_card")):
                continue
            card.set_preview_width(available_width)
        latex_cards = search_root.findChildren(LatexMarkdownCard)
        for card in latex_cards:
            if not bool(card.property("chat_latex_card")):
                continue
            role_key = str(card.property("chat_role") or "assistant").strip().lower()
            target_width = assistant_bubble_width if role_key == "assistant" else available_width
            card.set_preview_width(target_width)
        self._log_chat_ui_operation_if_slow(
            "refresh_chat_bubble_widths",
            started_at,
            threshold_ms=80,
            extra={
                "content_host_count": len(content_hosts),
                "input_bubble_count": len(input_bubbles),
                "text_bubble_count": len(text_bubbles),
                "mermaid_card_count": len(mermaid_cards),
                "latex_card_count": len(latex_cards),
            },
        )

    # ── 动作确认内嵌气泡（替代顶层 actions_wrap 窗口）──

    def _show_action_confirm_bubble(self, visible_actions: list[dict]):
        self._clear_action_confirm_bubble()

        if not visible_actions:
            return

        row = QWidget(self.chat_container)
        row.setProperty("chat_row", True)
        row.setStyleSheet("background: transparent;")
        row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(0)

        content_host = QWidget(row)
        content_host.setProperty("chat_content", True)
        content_host.setProperty("chat_role", "assistant")
        content_host.setStyleSheet("background: transparent;")
        content_host.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

        content_layout = QVBoxLayout(content_host)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(8)

        # 摘要文字
        count = len(visible_actions)
        labels = [str(a.get("label", "") or "").strip() for a in visible_actions]
        labels = [l for l in labels if l]
        summary = f"🤖 以下 {count} 个操作需要确认后执行："
        if labels:
            summary += "\n" + "\n".join(f"  • {l}" for l in labels)

        bubble_frame = self._create_user_message_bubble_frame(summary, content_host)
        content_layout.addWidget(bubble_frame)

        # 按钮行
        action_row = QWidget(content_host)
        action_bar = QHBoxLayout(action_row)
        action_bar.setContentsMargins(0, 0, 0, 0)
        action_bar.setSpacing(8)

        # “全部执行”按钮
        btn_all = QPushButton(f"全部执行 ({count})", action_row)
        btn_all.setProperty("llm_btn_role", "secondary")
        btn_all.clicked.connect(lambda _checked=False: self._on_action_confirm_execute_all(visible_actions))
        action_bar.addWidget(btn_all)

        # 每个操作一个独立按钮
        for i, action in enumerate(visible_actions):
            if i >= 8:  # 最多显示 8 个独立按钮
                break
            label = str(action.get("label", "") or "").strip()
            if not label:
                label = action.get("type", f"操作{i+1}")
            if len(label) > 24:
                label = label[:22] + "…"
            btn = QPushButton(label, action_row)
            btn.setProperty("llm_btn_role", "ghost")
            btn.setProperty("ai_action_item", action)  # 存储完整 action 供 _maybe_clear 检测
            btn.clicked.connect(lambda _checked=False, a=action: self._on_action_confirm_execute_one(a))
            action_bar.addWidget(btn)

        # “忽略”按钮
        btn_ignore = QPushButton("忽略", action_row)
        btn_ignore.setProperty("llm_btn_role", "ghost")
        btn_ignore.clicked.connect(lambda _checked=False: self._clear_action_confirm_bubble())
        action_bar.addWidget(btn_ignore)

        action_bar.addStretch(1)
        content_layout.addWidget(action_row)

        row_layout.addWidget(content_host)
        row_layout.addStretch(1)

        insert_at = max(0, self.chat_layout.count() - 1)
        self.chat_layout.insertWidget(insert_at, row)
        self._action_confirm_row = row
        self._refresh_chat_bubble_widths()
        self._queue_message_visibility(row, align_top=False)

    def _clear_action_confirm_bubble(self):
        row = getattr(self, "_action_confirm_row", None)
        self._action_confirm_row = None
        if row is not None:
            try:
                row.deleteLater()
            except RuntimeError:
                pass

    def _on_action_confirm_execute_all(self, visible_actions: list[dict]):
        if not callable(self._action_handler):
            self._append_message("system", "未配置 AI 操作处理器")
            self._clear_action_confirm_bubble()
            return
        count = 0
        for action in visible_actions:
            if not isinstance(action, dict):
                continue
            try:
                self._action_handler(action)
                count += 1
            except Exception as exc:
                self._append_message("system", f"执行「{action.get('label', action.get('type', '?'))}」失败: {exc}")
        self._append_message("system", f"已执行 {count}/{len(visible_actions)} 个操作", persist=False)
        self._clear_action_confirm_bubble()

    def _on_action_confirm_execute_one(self, action: dict):
        if not callable(self._action_handler):
            self._append_message("system", "未配置 AI 操作处理器")
            return
        action_type = str(action.get("type", "") or "").strip().lower()
        if action_type in {"continue_toc_draft_in_chat", "open_toc_editor_preview"}:
            self._show_toc_draft_continue_prompt_bubble(action)
            return
        try:
            self._action_handler(action)
        except Exception as exc:
            self._append_message("system", f"执行「{action.get('label', action.get('type', '?'))}」失败: {exc}")
            return
        # 禁用已点击的按钮
        btn = self.sender()
        if isinstance(btn, QPushButton):
            btn.setEnabled(False)
            btn.setText(btn.text() + " ✓")
        # 检查是否所有操作按钮都已禁用 → 自动清除气泡
        self._maybe_clear_action_confirm_bubble()

    def _update_actions(self, actions, llm_turn_id: str = ""):
        cap_mode = self._get_tool_capability_mode_from_settings()

        visible_actions = []
        toc_continue_action = None
        clean_turn_id = str(llm_turn_id or "").strip()
        for item in actions or []:
            if not isinstance(item, dict):
                continue
            action_type = str(item.get("type", "") or "").strip().lower()
            if action_type in {"jump_page", "jump_anchor", "add_highlight", "add_underline", "insert_textbox", "set_guided_focus_mark", "refresh_toc"}:
                continue
            action_payload = dict(item)
            if clean_turn_id:
                action_payload["llm_turn_id"] = clean_turn_id
            if action_type in {"continue_toc_draft_in_chat", "open_toc_editor_preview"}:
                if toc_continue_action is None:
                    toc_continue_action = action_payload
                continue
            visible_actions.append(action_payload)

        if toc_continue_action is not None:
            self._show_toc_draft_continue_prompt_bubble(toc_continue_action)
        else:
            self._clear_toc_draft_continue_prompt_bubble()

        # full / expert 模式：动作已在 _auto_apply_actions 中全部执行，无需确认气泡
        if cap_mode in {"full", "expert"}:
            self._clear_action_confirm_bubble()
            return

        # manual 模式：显示内嵌气泡确认
        if visible_actions:
            self._show_action_confirm_bubble(visible_actions)
        else:
            self._clear_action_confirm_bubble()

    def _on_clear_context(self):
        self._on_end_session_clicked()

    def _on_save_note_clicked(self):
        if not callable(self._knowledge_note_handler):
            self._append_message("system", "未配置单书知识服务")
            return
        payload = {
            "selected_text": self.selected_text,
            "explanation": self._latest_explanation,
            "context_payload": self._build_runtime_context_payload(),
            "latest_question": self._latest_user_question(),
        }
        result = self._knowledge_note_handler(payload)
        if isinstance(result, tuple) and len(result) >= 2:
            self._append_message("system", str(result[1]))
        elif isinstance(result, str):
            self._append_message("system", result)

    def _sync_sources_from_context(self):
        refs = []
        if isinstance(self.context_payload, dict):
            raw_refs = self.context_payload.get("rag_references", [])
            if isinstance(raw_refs, list):
                for item in raw_refs:
                    if isinstance(item, dict):
                        refs.append(dict(item))
            if not refs:
                retrieval_context = self.context_payload.get("retrieval_context", {})
                if isinstance(retrieval_context, dict):
                    raw_refs = retrieval_context.get("references", [])
                    if isinstance(raw_refs, list):
                        for item in raw_refs:
                            if isinstance(item, dict):
                                refs.append(dict(item))
        self._source_references = refs
        self._refresh_sources_button()
        self._sync_chat_state()

    def _refresh_sources_button(self):
        if getattr(self, "btn_show_sources", None) is not None:
            self.btn_show_sources.setEnabled(bool(self._source_references))

    def _refresh_system_prompt_from_context(self, pending_user_text: str = ""):
        self._refresh_current_page_context()
        self.context_payload = self._build_runtime_context_payload(pending_user_text=pending_user_text)
        if not self.messages:
            return
        first = self.messages[0] if isinstance(self.messages[0], dict) else None
        if not isinstance(first, dict):
            return
        if str(first.get("role", "") or "").strip() != "system":
            return
        self.messages[0] = {
            "role": "system",
            "content": self.service.build_system_prompt(self.selected_text, self.context_payload),
        }
        self._persist_current_session()
        self._sync_chat_state()

    def _refresh_vector_binding_state(self):
        label = getattr(self, "lbl_vector_binding_status", None)
        button = getattr(self, "btn_bind_vector_library", None)
        if not callable(getattr(label, "setText", None)) or not isinstance(button, QPushButton):
            return
        label = cast(Any, label)

        filepath = self._resolve_active_filepath()
        vector_service = getattr(self.service, "vector_index_service", None)
        repository = getattr(self.service, "repository", None)
        if not filepath:
            label.setText("向量库: 当前未定位到书籍")
            button.setEnabled(False)
            return
        if vector_service is None or repository is None:
            label.setText("向量库: 当前版本未启用向量服务")
            button.setEnabled(False)
            return

        button.setEnabled(True)
        try:
            book = repository.get_book(filepath)
        except Exception:
            book = None
        if book is None:
            label.setText("向量库: 当前书籍不在书库中")
            return

        status = str(getattr(book, "rag_index_status", "none") or "none")
        chunks = int(getattr(book, "rag_chunks_count", 0) or 0)
        model = str(getattr(book, "rag_embedding_model", "") or "").strip()
        try:
            vector_dir = str(vector_service.get_book_vector_dir(filepath) or "").strip()
        except Exception:
            vector_dir = ""

        status_text = {
            "indexed": "已向量化",
            "indexing": "向量构建中",
            "stale": "向量待重构",
            "broken": "向量待修复",
        }.get(status, "未绑定")
        detail = f"向量库: {status_text}"
        if chunks > 0:
            detail = f"{detail}，{chunks} 段"
        if model:
            detail = f"{detail}\n模型: {model}"
        if vector_dir:
            detail = f"{detail}\n路径: {vector_dir}"
        label.setText(detail)

    def _on_bind_vector_library_clicked(self):
        filepath = self._resolve_active_filepath()
        if not filepath:
            QMessageBox.information(self, "绑定向量库", "当前未定位到书籍，无法绑定向量库。")
            return

        bind_fn = getattr(self.service, "bind_vector_library_to_book", None)
        vector_service = getattr(self.service, "vector_index_service", None)
        if not callable(bind_fn) or vector_service is None:
            QMessageBox.warning(self, "绑定向量库", "当前版本未启用向量服务。")
            return

        initial_dir = ""
        try:
            initial_dir = str(vector_service.get_book_vector_dir(filepath) or "").strip()
        except Exception:
            initial_dir = ""
        if not initial_dir:
            initial_dir = os.path.dirname(filepath)

        selected_dir = QFileDialog.getExistingDirectory(
            self,
            "选择要绑定的本地向量库目录",
            initial_dir,
        )
        if not selected_dir:
            return

        overwrite = False
        try:
            target_dir = str(vector_service.get_book_vector_dir(filepath) or "").strip()
        except Exception:
            target_dir = ""
        source_abs = os.path.abspath(os.path.normpath(str(selected_dir or "")))
        target_abs = os.path.abspath(os.path.normpath(str(target_dir or ""))) if target_dir else ""
        has_existing = bool(target_dir and os.path.isdir(target_dir))
        same_dir = bool(target_abs and os.path.normcase(source_abs) == os.path.normcase(target_abs))
        if has_existing and not same_dir:
            answer = QMessageBox.question(
                self,
                "覆写向量库",
                "该书已有向量库。是否用选择的向量库覆写当前绑定？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                if isinstance(self.lbl_vector_binding_status, ExpandableTextRow):
                    self.lbl_vector_binding_status.setText("向量库: 已取消绑定")
                return
            overwrite = True

        try:
            result = bind_fn(filepath, selected_dir, overwrite=overwrite)
        except Exception as exc:
            QMessageBox.warning(self, "绑定向量库失败", str(exc))
            if isinstance(self.lbl_vector_binding_status, ExpandableTextRow):
                self.lbl_vector_binding_status.setText(f"向量库: 绑定失败\n{exc}")
            return

        self._refresh_vector_binding_state()
        target = str(result.get("target_dir", "") or "") if isinstance(result, dict) else ""
        self._append_message("system", f"已绑定本地向量库，并将当前书标识为已向量化。\n{target}")
        app = getattr(getattr(self, "_host_window", None), "app", None)
        bookshelf = getattr(app, "bookshelf_view", None)
        refresh = getattr(bookshelf, "refresh", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:
                pass

    def _normalize_reference_material_paths(self, values: Any) -> list[str]:
        if not isinstance(values, list):
            return []
        normalized: list[str] = []
        seen: set[str] = set()
        for item in values:
            clean_path = os.path.normpath(str(item or "").strip())
            if not clean_path:
                continue
            if clean_path in seen:
                continue
            seen.add(clean_path)
            normalized.append(clean_path)
        return normalized[:20]

    def _update_reference_materials_status_label(self):
        ref_label = self.lbl_reference_materials_status
        if not isinstance(ref_label, QLabel):
            return
        if not self._reference_material_paths:
            ref_label.setText("参考资料: 未导入")
            return
        sample_titles = [os.path.basename(path) or path for path in self._reference_material_paths[:2]]
        extra = len(self._reference_material_paths) - len(sample_titles)
        summary = f"参考资料: 已导入 {len(self._reference_material_paths)} 份"
        if sample_titles:
            summary = f"{summary}\n示例: {'、'.join(sample_titles)}"
        if extra > 0:
            summary = f"{summary} 等"
        ref_label.setText(summary)

    def _update_review_results_csv_path_label(self):
        label = getattr(self, "lbl_review_results_csv_path", None)
        if label is None:
            return
        clean_path = str(self._review_results_csv_path or "").strip()
        if clean_path:
            label.setText(f"应试结果 CSV: {clean_path}")
        else:
            label.setText("应试结果 CSV: 未选择")

    def _load_persisted_review_results_csv_path(self):
        repository = getattr(self.service, "repository", None)
        get_settings = getattr(repository, "get_llm_settings", None)
        if not callable(get_settings):
            self._update_review_results_csv_path_label()
            return
        try:
            llm_settings = get_settings()
        except Exception:
            self._update_review_results_csv_path_label()
            return
        persisted_path = str(getattr(llm_settings, "review_results_csv_path", "") or "").strip()
        if persisted_path:
            self._review_results_csv_path = persisted_path
        self._update_review_results_csv_path_label()

    def _persist_review_results_csv_path(self):
        repository = getattr(self.service, "repository", None)
        get_settings = getattr(repository, "get_llm_settings", None)
        save_settings = getattr(repository, "save_llm_settings", None)
        if (not callable(get_settings)) or (not callable(save_settings)):
            return
        try:
            llm_settings = get_settings()
            setattr(llm_settings, "review_results_csv_path", str(self._review_results_csv_path or "").strip())
            save_settings(llm_settings)
        except Exception:
            return

    def get_selected_review_results_csv_path(self) -> str:
        return str(self._review_results_csv_path or "").strip()

    def _refresh_exam_context_payload_for_runtime(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict) or str(payload.get("conversation_mode", "") or "") != "exam":
            return payload
        filepath = str(payload.get("filepath", "") or "").strip() or self._resolve_active_filepath()
        if not filepath:
            return payload
        app = self._exam_mode_app()
        exam_service = getattr(app, "exam_mode_service", None)
        resolve_context = getattr(exam_service, "resolve_active_exam_context_for_book", None)
        if not callable(resolve_context):
            return payload
        bridge = self._exam_mode_bookshelf_bridge()
        book_id = self._exam_mode_book_id(filepath, bridge)
        if not book_id:
            return payload
        conversation_id = str(
            payload.get("conversation_id", "")
            or getattr(self, "_active_history_session_id", "")
            or ""
        ).strip()
        try:
            exam_context = resolve_context(book_id, conversation_id=conversation_id)
        except Exception:
            return payload
        if not isinstance(exam_context, dict) or not exam_context:
            return payload
        return self._apply_exam_session_context_to_payload(payload, exam_context)

    def _build_runtime_context_payload(self, pending_user_text: str = "") -> dict:
        payload = self._build_light_runtime_context_payload(pending_user_text=pending_user_text)
        prepare_context = getattr(self.service, "prepare_conversation_context", None)
        if callable(prepare_context):
            try:
                prepared_payload = prepare_context(self.messages, payload, pending_user_text=str(pending_user_text or ""))
                if isinstance(prepared_payload, dict):
                    payload = prepared_payload
            except Exception:
                pass
        return payload

    def _ensure_socratic_learning_plan(self) -> bool:
        if self.current_conversation_mode() != "socratic":
            return True
        if self._socratic_learning_unit:
            return True

        dialog = GuidedLearningSetupDialog(
            self,
            default_unit=self._socratic_learning_unit or "page",
        )
        if dialog.exec() != int(QDialog.DialogCode.Accepted):
            return False

        self._socratic_learning_unit = dialog.selected_unit()
        self.context_payload = self._build_runtime_context_payload()
        self._sync_chat_state()
        return True

    def _on_select_review_results_csv_clicked(self):
        initial_dir = self._review_results_csv_path
        if not initial_dir:
            initial_dir = str((self.context_payload or {}).get("filepath", "") or "")
        selected, _filter = QFileDialog.getOpenFileName(
            self,
            "选择应试结果 CSV 文件",
            initial_dir,
            "CSV Files (*.csv)",
        )
        if not selected:
            return
        if not str(selected).lower().endswith(".csv"):
            QMessageBox.warning(self, "应试结果 CSV", "请选择 .csv 文件。")
            return
        self._review_results_csv_path = str(selected)
        self._update_review_results_csv_path_label()
        self._persist_review_results_csv_path()
        self._sync_chat_state()

    def _on_import_reference_materials_clicked(self):
        initial_dir = ""
        if self._reference_material_paths:
            initial_dir = self._reference_material_paths[0]
        elif self._review_results_csv_path:
            initial_dir = self._review_results_csv_path
        if not initial_dir:
            initial_dir = str((self.context_payload or {}).get("filepath", "") or "")

        selected_paths, _filter = QFileDialog.getOpenFileNames(
            self,
            "导入参考资料",
            initial_dir,
            "支持文件 (*.pdf *.txt *.md *.doc *.docx *.csv);;所有文件 (*)",
        )
        if not selected_paths:
            return
        self._reference_material_paths = self._normalize_reference_material_paths(selected_paths)
        self._update_reference_materials_status_label()
        self.context_payload = self._build_runtime_context_payload()
        self._refresh_system_prompt_from_context()
        self._sync_chat_state()

    def _reload_review_state_from_service(self):
        filepath = self._resolve_active_filepath()
        get_review_state_fn = getattr(self.service, "get_review_state", None)
        if not filepath or not callable(get_review_state_fn):
            return
        try:
            saved_state = get_review_state_fn(filepath, max_queue_items=12, rebuild_if_empty=True)
        except Exception:
            return
        if not isinstance(saved_state, dict):
            return
        queue_items = saved_state.get("queue", [])
        if isinstance(queue_items, list):
            self._active_review_queue = [dict(item) for item in queue_items if isinstance(item, dict)]
        try:
            self._active_review_queue_index = int(saved_state.get("current_index", 0) or 0)
        except Exception:
            self._active_review_queue_index = 0
        self._normalize_active_review_queue_state()
        self._update_review_queue_controls()
        self._sync_chat_state()

    def _on_import_review_results_clicked(self):
        import_label = self.lbl_review_import_status
        if not isinstance(import_label, QLabel):
            return
        csv_path = self.get_selected_review_results_csv_path()
        if not csv_path:
            import_label.setText("尚未选择应试结果 CSV")
            return
        import_fn = getattr(self.service, "import_review_results_from_csv", None)
        if not callable(import_fn):
            import_label.setText("当前服务未提供应试结果导入能力")
            return
        result = import_fn(csv_path)
        if not isinstance(result, tuple) or len(result) < 3:
            import_label.setText("应试结果导入返回了无效响应")
            return
        ok = bool(result[0])
        message = str(result[1] or "已导入应试结果")
        payload = result[2] if isinstance(result[2], dict) else {}
        status_text = str(message or "已导入应试结果")
        if isinstance(payload, dict):
            import_result = payload.get("import_result", {})
            if isinstance(import_result, dict):
                unresolved = import_result.get("unresolved_sources", [])
                if isinstance(unresolved, list) and unresolved:
                    status_text = f"{status_text}\n未匹配 {len(unresolved)} 条来源"
        import_label.setText(status_text)
        self._append_message("system", status_text)
        if ok:
            self._reload_review_state_from_service()
            self._refresh_review_entry_state()

    def _refresh_related_books_state(self):
        summary_label = getattr(self, "lbl_related_books_summary", None)
        manage_btn = getattr(self, "btn_manage_related_books", None)
        if summary_label is None or manage_btn is None:
            return
        filepath = self._resolve_active_filepath()
        repository = getattr(self.service, "repository", None)
        get_book = getattr(repository, "get_book", None)
        get_books_map = getattr(repository, "get_books_map", None)
        if not filepath or not callable(get_book):
            summary_label.setText("当前未定位到书籍，无法管理关联书籍")
            manage_btn.setEnabled(False)
            return
        try:
            current_book = get_book(filepath)
        except Exception:
            current_book = None
        if current_book is None:
            summary_label.setText("当前书籍不存在于书库中，无法管理关联书籍")
            manage_btn.setEnabled(False)
            return

        current_title = str(getattr(current_book, "custom_title", "") or "").strip() or os.path.basename(filepath)
        related_ids = [
            str(book_id or "").strip()
            for book_id in getattr(current_book, "related_book_ids", [])
            if str(book_id or "").strip()
        ]
        related_titles: list[str] = []
        if callable(get_books_map):
            try:
                books_map = get_books_map()
            except Exception:
                books_map = {}
            for path, book in books_map.items() if isinstance(books_map, dict) else []:
                book_id = str(getattr(book, "book_id", "") or "").strip()
                if book_id not in related_ids:
                    continue
                display_title = str(getattr(book, "custom_title", "") or "").strip() or os.path.basename(str(path or ""))
                related_titles.append(display_title)
        related_titles = related_titles[:3]
        if related_ids:
            summary = f"主书：{current_title}\n已关联 {len(related_ids)} 本书"
            if related_titles:
                summary = f"{summary}\n例如：{'、'.join(related_titles)}"
        else:
            summary = f"主书：{current_title}\n当前未配置关联书籍，跨书检索将只使用当前书"
        summary_label.setText(summary)
        manage_btn.setEnabled(True)

    def _on_manage_related_books_clicked(self):
        filepath = self._resolve_active_filepath()
        repository = getattr(self.service, "repository", None)
        if not filepath or repository is None:
            self._append_message("system", "当前未定位到书籍，无法管理关联书籍")
            return
        from slicead.ui.related_books_dialog import RelatedBooksDialog

        dlg = RelatedBooksDialog(self, repository, filepath)
        if dlg.exec() == int(QDialog.DialogCode.Accepted) and dlg.changed:
            self._refresh_related_books_state()
            self._append_message("system", "关联书籍已更新，后续跨书检索将使用新的关联范围。")

    # ── 资源目录（每本书隔离） ──

    def _load_resource_dir_state(self):
        """从 repository 加载当前书籍的资源目录配置到 UI。"""
        filepath = self._resolve_active_filepath()
        repository = getattr(self.service, "repository", None)
        if not filepath or repository is None:
            self._resource_dir_toggle.setEnabled(False)
            self.btn_browse_resource_dir.setEnabled(False)
            self._resource_dir_status.setText("当前未打开书籍，无法配置资源目录。")
            return
        get_resource_dir = getattr(repository, "get_resource_directory", None)
        if not callable(get_resource_dir):
            return
        raw = get_resource_dir(filepath)
        if isinstance(raw, tuple) and len(raw) == 2:
            directory, enabled = str(raw[0] or ""), bool(raw[1])
        else:
            directory, enabled = str(raw or ""), False  # type: ignore[reportArgumentType]
        self._resource_dir_input.blockSignals(True)
        self._resource_dir_toggle.blockSignals(True)
        self._resource_dir_input.setText(directory)
        self._resource_dir_toggle.setChecked(enabled)
        self._resource_dir_input.blockSignals(False)
        self._resource_dir_toggle.blockSignals(False)
        self._refresh_resource_dir_status()

    def _on_browse_resource_dir(self):
        """浏览选择资源目录。"""
        from PySide6.QtWidgets import QFileDialog as _QFD
        current = self._resource_dir_input.text().strip()
        start_dir = current if current and os.path.isdir(current) else ""
        directory = _QFD.getExistingDirectory(self, "选择资源目录", start_dir)
        if not directory:
            return
        self._resource_dir_input.setText(directory)
        self._resource_dir_toggle.setChecked(True)
        self._save_resource_dir_to_repository()

    def _on_resource_dir_toggle_changed(self, _state: int):
        """启用/禁用开关变化。"""
        self._save_resource_dir_to_repository()

    def _save_resource_dir_to_repository(self):
        """将当前 UI 状态持久化到 repository。"""
        filepath = self._resolve_active_filepath()
        repository = getattr(self.service, "repository", None)
        if not filepath or repository is None:
            return
        directory = self._resource_dir_input.text().strip()
        enabled = self._resource_dir_toggle.isChecked() and bool(directory)
        set_fn = getattr(repository, "set_resource_directory", None)
        if callable(set_fn):
            set_fn(filepath, directory, enabled)
        self._refresh_resource_dir_status()

    def _refresh_resource_dir_status(self):
        """更新资源目录状态提示。"""
        directory = self._resource_dir_input.text().strip()
        enabled = self._resource_dir_toggle.isChecked()
        if not directory:
            self._resource_dir_status.setText("未配置。LLM 将无法使用资源读写工具。")
            self._resource_dir_status.setStyleSheet("color: #8a919f; font-size: 10px;")
            return
        if not os.path.isdir(directory):
            self._resource_dir_status.setText(f"⚠️ 目录不存在: {directory}")
            self._resource_dir_status.setStyleSheet("color: #e06c75; font-size: 10px;")
            return
        if not enabled:
            self._resource_dir_status.setText(f"已配置但未启用: {directory}")
            self._resource_dir_status.setStyleSheet("color: #e5c07b; font-size: 10px;")
            return
        md_count = 0
        try:
            for _root, dirs, filenames in os.walk(directory):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for name in filenames:
                    if name.lower().endswith(".md"):
                        md_count += 1
                        if md_count >= 999:
                            break
                if md_count >= 999:
                    break
        except Exception:
            pass
        self._resource_dir_status.setText(f"✅ 已启用 — {directory}（{md_count} 个 .md 文件）")
        self._resource_dir_status.setStyleSheet("color: #98c379; font-size: 10px;")

    def _on_show_sources_clicked(self):
        self._show_sources_dialog(self._source_references)

    def _show_sources_dialog(self, source_refs: list[dict] | None = None):
        references = [dict(item) for item in (source_refs or []) if isinstance(item, dict)]
        if not references:
            self._append_message("system", "当前回答未注入来源片段")
            return

        dlg = QDialog(self)
        dlg.setWindowTitle("本次回答来源")
        dlg.resize(560, 380)

        layout = QVBoxLayout(dlg)
        list_widget = QListWidget(dlg)

        for item in references:
            title = str(item.get("book_title", "") or "未知书籍")
            try:
                page = int(item.get("page", 0) or 0)
            except Exception:
                page = 0
            summary = str(item.get("summary", "") or "").strip()
            if not summary:
                summary = "未提供关键句"
            embedding_model = str(item.get("embedding_model", "") or "")
            page_text = f"第{page}页" if page > 0 else "页码未知"
            text = f"《{title}》 {page_text}\n关键句：{summary}\n模型: {embedding_model}"
            row = QListWidgetItem(text)
            row.setData(Qt.ItemDataRole.UserRole, dict(item))
            list_widget.addItem(row)

        def _jump_to_source(row_item: QListWidgetItem):
            payload = row_item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(payload, dict):
                return
            if not callable(self._action_handler):
                return
            self._action_handler(
                {
                    "type": "open_reference",
                    "filepath": str(payload.get("filepath", "") or ""),
                    "page": int(payload.get("page", 1) or 1),
                }
            )

        list_widget.itemDoubleClicked.connect(_jump_to_source)
        layout.addWidget(list_widget)

        tip = QLabel("双击条目可跳转到对应书籍页")
        tip.setStyleSheet("color: #9ca3af; font-size: 9pt;")
        layout.addWidget(tip)

        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=dlg)
        box.rejected.connect(dlg.reject)
        box.accepted.connect(dlg.accept)
        layout.addWidget(box)

        dlg.exec()

    def _on_manage_book_skills_clicked(self):
        filepath = self._session_filepath
        if not filepath and isinstance(self.context_payload, dict):
            filepath = str(self.context_payload.get("filepath", "") or "").strip()
        if not filepath:
            self._append_message("system", "当前未打开书籍，无法管理单书 skill")
            return

        dlg = BookSkillManagerDialog(self, self.service, filepath)
        dlg.exec()
        if dlg.changed:
            self._request_system_prompt_refresh_from_context()
            self._append_message("system", "单书 skill 已更新，后续解释会使用最新规则。")

    def _on_manage_global_skills_clicked(self):
        dlg = GlobalSkillManagerDialog(self, self.service)
        dlg.exec()
        if dlg.changed:
            self._request_system_prompt_refresh_from_context()
            self._append_message("system", "全局 skill 已更新，后续解释会使用最新规则。")

    def _undo_llm_turn_actions(self, llm_turn_id: str) -> bool:
        clean_turn_id = str(llm_turn_id or "").strip()
        if not clean_turn_id:
            return True
        if not callable(self._action_handler):
            self._append_message("system", "未配置 AI 操作处理器，无法撤回该回答执行过的工具操作。")
            return False
        try:
            result = self._action_handler(
                {"type": "undo_ai_actions_for_turn", "llm_turn_id": clean_turn_id}
            )
        except Exception as exc:
            self._append_message("system", f"撤回该回答的 AI 工具操作失败: {exc}")
            return False

        if isinstance(result, tuple) and result:
            ok = bool(result[0])
            message = str(result[1] if len(result) >= 2 and result[1] is not None else "")
            if not ok:
                self._append_message("system", message or "撤回该回答的 AI 工具操作失败。")
                return False
        return True

    def _auto_apply_actions(self, actions, llm_turn_id: str = ""):
        if not callable(self._action_handler):
            return
        clean_turn_id = str(llm_turn_id or "").strip()

        cap_mode = self._get_tool_capability_mode_from_settings()

        # full / expert 模式：全部自动执行，无需确认
        if cap_mode in {"full", "expert"}:
            for item in actions or []:
                if not isinstance(item, dict):
                    continue
                action_type = str(item.get("type", "") or "").strip().lower()
                # TOC 草稿等特殊类型仍走气泡交互
                if action_type in {"continue_toc_draft_in_chat", "open_toc_editor_preview"}:
                    continue
                action_payload = dict(item)
                if clean_turn_id:
                    action_payload["llm_turn_id"] = clean_turn_id
                try:
                    self._action_handler(action_payload)
                except Exception as exc:
                    self._append_message("system", f"自动执行动作失败: {exc}")
            return

        # manual 模式：仅自动执行白名单
        for item in actions or []:
            if not isinstance(item, dict):
                continue
            action_type = str(item.get("type", "") or "").strip().lower()
            if action_type not in {"jump_page", "jump_anchor", "add_highlight", "add_underline", "insert_textbox", "set_guided_focus_mark", "refresh_toc"}:
                continue
            action_payload = dict(item)
            if clean_turn_id:
                action_payload["llm_turn_id"] = clean_turn_id
            try:
                self._action_handler(action_payload)
            except Exception as exc:
                self._append_message("system", f"自动执行动作失败: {exc}")

    def _latest_user_question(self) -> str:
        for item in reversed(self.messages):
            if not isinstance(item, dict):
                continue
            if str(item.get("role", "")).strip() != "user":
                continue
            return str(item.get("content", "") or "").strip()
        return ""

    def _find_turn_indexes(
        self,
        rows: list[dict[str, str]],
        question: str,
        answer_text: str,
    ) -> tuple[int, int] | None:
        clean_question = str(question or "").strip()
        clean_answer = str(answer_text or "")
        for assistant_index in range(len(rows) - 1, -1, -1):
            item = rows[assistant_index] if assistant_index < len(rows) else {}
            if str(item.get("role", "") or "").strip().lower() != "assistant":
                continue
            if str(item.get("content", "") or "") != clean_answer:
                continue
            fallback_user_index = -1
            for user_index in range(assistant_index - 1, -1, -1):
                previous = rows[user_index] if user_index < len(rows) else {}
                previous_role = str(previous.get("role", "") or "").strip().lower()
                if previous_role == "assistant":
                    break
                if previous_role != "user":
                    continue
                fallback_user_index = user_index
                previous_question = str(previous.get("content", "") or "").strip()
                if not clean_question or previous_question == clean_question:
                    return user_index, assistant_index
                break
            if fallback_user_index >= 0:
                return fallback_user_index, assistant_index
        return None

    def _remove_conversation_turn(self, question: str, answer_text: str) -> bool:
        display_indexes = self._find_turn_indexes(self._display_messages, question, answer_text)
        message_indexes = self._find_turn_indexes(self.messages, question, answer_text)
        if display_indexes is None or message_indexes is None:
            self._append_message("system", "未找到对应的问答，无法执行该操作。")
            return False

        display_remove_indexes = set(display_indexes)
        for index in range(display_indexes[0] + 1, display_indexes[1]):
            row = self._display_messages[index] if 0 <= index < len(self._display_messages) else {}
            if str(row.get("role", "") or "").strip().lower() == "process":
                display_remove_indexes.add(index)
        separator_index = display_indexes[1] + 1
        if separator_index < len(self._display_messages):
            row = self._display_messages[separator_index]
            if str(row.get("role", "") or "").strip().lower() == "separator":
                display_remove_indexes.add(separator_index)

        for index in sorted(display_remove_indexes, reverse=True):
            self._display_messages.pop(index)
        for index in sorted(message_indexes, reverse=True):
            self.messages.pop(index)

        self._source_references = []
        self._refresh_sources_button()
        self._set_current_session_messages(self.messages, self._display_messages)
        self._persist_current_session()
        return True

    def _maybe_clear_action_confirm_bubble(self):
        """检查气泡中是否所有操作按钮都已禁用，若是则自动清除。"""
        row = getattr(self, "_action_confirm_row", None)
        if row is None:
            return
        action_buttons = [
            btn for btn in row.findChildren(QPushButton)
            if btn.property("ai_action_item") is not None
        ]
        if not action_buttons:
            return
        if all(not btn.isEnabled() for btn in action_buttons):
            self._clear_action_confirm_bubble()

    def _on_undo_action_clicked(self):
        if not callable(self._action_handler):
            self._append_message("system", "未配置 AI 操作处理器")
            return
        self._action_handler({"type": "undo_ai_action"})

    def _on_send_primary_clicked(self):
        if self._is_loading:
            self._on_stop_clicked()
            return
        self._on_manual_question()

    def _refresh_send_button_state(self):
        if getattr(self, "btn_send", None) is None:
            return
        self.btn_send.setText("停止" if self._is_loading else "发送")
        self.btn_send.setProperty("llm_btn_role", "danger" if self._is_loading else "send")
        self.btn_send.style().unpolish(self.btn_send)
        self.btn_send.style().polish(self.btn_send)
        self.btn_send.update()

    def _on_manual_question(self):
        if self._suppress_next_return:
            self._suppress_next_return = False
            return
        if self._ime_composing:
            return
        question = self.input_edit.text().strip()
        if not question:
            return

        if (not self.messages) and self.current_conversation_mode() == "socratic":
            if not self._ensure_socratic_learning_plan():
                return

        if self._review_anki_snapshot_needs_load():
            self.input_edit.clear()
            self._set_loading(True)
            self._current_progress_msg = "正在读取应试快照"
            self.loading_hint.setText("正在读取应试快照...")
            self.loading_hint.setVisible(True)

            def _continue_after_snapshot():
                self._set_loading(False)
                self._submit_manual_question(question)

            self._start_review_anki_snapshot_worker(callback=_continue_after_snapshot)
            return

        self._submit_manual_question(question)

    def _submit_manual_question(self, question: str):
        question = str(question or "").strip()
        if not question:
            return
        self._clear_recoverable_request_state()
        started_at = time.perf_counter()
        stage_ms: dict[str, int] = {}

        def _mark_stage(name: str):
            stage_ms[str(name)] = int((time.perf_counter() - started_at) * 1000)

        self.input_edit.clear()

        self._refresh_current_page_context(sync_state=False)
        _mark_stage("context")

        if not self.messages:
            self.context_payload = self._build_light_runtime_context_payload(pending_user_text=question)
            system_prompt = ""
            _mark_stage("prompt")
            # If unchanged, we could treat it as the default "explain this" prompt,
            # but user can also type a new question. We pass it explicitly.
            user_prompt = self.service.build_user_prompt(question if question != self.selected_text else None)
            self.messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ]
            self._append_message("user", question, persist=False, sync_state=False)
            self._display_messages.append({"role": "user", "content": question})
            _mark_stage("persist_layout")
            self._pending_request_user_text = question
            self._pending_runtime_context_payload = dict(self.context_payload)
            self._run_request()
            QTimer.singleShot(80, self._persist_current_session)
            _mark_stage("worker_start")
            self._log_send_ui_timing_if_slow(stage_ms)
            
            if not self._active_history_session_id:
                import uuid
                self._active_history_session_id = str(uuid.uuid4())
            QTimer.singleShot(50, lambda q=question: self._generate_and_archive_session_title_async(q))
            return

        self.context_payload = self._build_light_runtime_context_payload(pending_user_text=question)
        _mark_stage("prompt")
        self.messages.append({"role": "user", "content": question})
        self._append_message("user", question, persist=False, sync_state=False)
        self._display_messages.append({"role": "user", "content": question})
        _mark_stage("persist_layout")
        self._pending_request_user_text = question
        self._pending_runtime_context_payload = dict(self.context_payload)
        self._run_request()
        QTimer.singleShot(80, self._persist_current_session)
        _mark_stage("worker_start")
        self._log_send_ui_timing_if_slow(stage_ms)

    def _record_user_question_before_request(self, question: str):
        clean_question = str(question or "").strip()
        if not clean_question:
            return
        record_fn = getattr(self.service, "record_user_question", None)
        if callable(record_fn):
            try:
                record_fn(clean_question)
            except Exception:
                pass
        if not isinstance(self.context_payload, dict):
            self.context_payload = {}
        self.context_payload["_user_question_recorded"] = True

    def _generate_and_archive_session_title_async(self, question: str):
        filepath = self._resolve_active_filepath()
        if not filepath:
            return

        def _worker_fn():
            if not getattr(self, "messages", None):
                return
            prompt = f"简明总结以下问题作为一个会话标题(陈述句)，直接输出标题，限制在10个字以内，不要输出其他标点或废话：\n\n{question}"
            try:
                result, _, _ = self.service.request_explanation_with_actions([
                    {"role": "user", "content": prompt}
                ])
                if not result:
                    return
                title = str(result or "").strip()
                for ch in ["'", "\"", """, """, "《", "》", "：", "，", "\n", "\r", ".", "。"]:
                    title = title.replace(ch, "")
                title = title.strip()[:10]
                if title:
                    QTimer.singleShot(0, lambda t=title: self._apply_generated_session_title(filepath, t))
            except Exception:
                pass

        import threading
        threading.Thread(target=_worker_fn, name="llm-session-title-worker", daemon=True).start()

    def _apply_generated_session_title(self, filepath: str, title: str):
        self._active_history_session_title = title
        if not getattr(self, "_active_history_session_id", ""):
            import uuid
            self._active_history_session_id = str(uuid.uuid4())
        
        archive_fn = getattr(self.service, "archive_book_chat_session", None)
        if callable(archive_fn):
            archive_fn(
                filepath,
                messages=list(self.messages),
                display_messages=list(self._display_messages),
                title=title,
                session_id=self._active_history_session_id,
                conversation_mode=self.current_conversation_mode()
            )
            self._refresh_session_history_state()
            if hasattr(self, "_lock_session_entry"):
                self._lock_session_entry()

    def _log_send_ui_timing_if_slow(self, stage_ms: dict[str, int]):
        if not isinstance(stage_ms, dict) or not stage_ms:
            return
        total_ms = max(int(value or 0) for value in stage_ms.values())
        if total_ms < 80:
            return
        logger = getattr(self.service, "monitor_logger", None)
        write_event = getattr(logger, "write_event", None)
        if not callable(write_event):
            return
        try:
            write_event(
                "ui_send_path_slow",
                {
                    "total_ms": total_ms,
                    "stages_ms": dict(stage_ms),
                    "message_count": len(self.messages),
                    "display_message_count": len(self._display_messages),
                },
            )
        except Exception:
            pass

    def _on_stop_clicked(self):
        if not self._is_loading:
            return
        self._clear_continue_prompt_bubble()
        self._review_snapshot_callbacks = []
        review_worker = self._review_snapshot_worker
        if isinstance(review_worker, ReviewAnkiSnapshotWorker):
            try:
                review_worker.requestInterruption()
            except RuntimeError:
                pass
        self._stop_worker()
        self._clear_exam_intent_context()
        self._append_message("system", "已停止当前回答。")

        self._finish_active_trace_card("aborted", collapse=True, persist=True)

    def _on_continue_clicked(self):
        self._on_continue_prompt_decision(True)

    def _on_new_round_clicked(self):
        started_at = time.perf_counter()
        had_active_content = self._has_active_conversation_content()
        if had_active_content:
            self._on_end_session_clicked(lock_entry=False, flush_timeout_ms=0)
        self._active_history_session_id = ""
        self._reset_review_anki_snapshot(sync_state=False)
        self._unlock_session_entry()
        if self.selected_text:
            self.input_edit.setText(self.selected_text)
            self.input_edit.selectAll()
        else:
            self.input_edit.clear()
        self._focus_input_edit()
        if self.current_conversation_mode() == "socratic":
            QTimer.singleShot(0, self._auto_start_socratic_new_round)
        elif self.current_conversation_mode() == "exam":
            QTimer.singleShot(0, lambda: self._append_exam_session_overview_if_available(force=True))
        self._log_chat_ui_operation_if_slow(
            "new_round_clicked",
            started_at,
            threshold_ms=80,
            extra={"had_active_content": bool(had_active_content)},
        )

    def _auto_start_socratic_new_round(self):
        if self._is_loading:
            return
        if self.current_conversation_mode() != "socratic":
            return
        if self.messages:
            return
        if not self._ensure_socratic_learning_plan():
            return

        opening_text = "请开始本轮引导学习：先给出简短学习路径，并先提出第一个引导问题。"

        self._refresh_current_page_context(sync_state=False)
        self.context_payload = self._build_light_runtime_context_payload(pending_user_text=opening_text)
        user_prompt = self.service.build_user_prompt(opening_text)
        self.messages = [
            {"role": "system", "content": ""},
            {"role": "user", "content": user_prompt},
        ]
        self._pending_request_user_text = opening_text
        self._pending_runtime_context_payload = dict(self.context_payload)
        self._append_message("system", "已开启引导学习，正在生成首个引导问题。", persist=False)
        self._run_request()

    def _set_loading(self, loading):
        self._is_loading = loading
        # 加载期间禁用动作确认气泡中的所有按钮
        row = getattr(self, "_action_confirm_row", None)
        if row is not None:
            for btn in row.findChildren(QPushButton):
                if btn.property("ai_action_item") is not None:
                    btn.setEnabled(not loading)
        self.btn_send.setEnabled(True)
        toggle_btn = getattr(self, "btn_toggle_workspace", None)
        if isinstance(toggle_btn, QPushButton):
            toggle_btn.setEnabled(bool(self._session_entry_unlocked))
        external_toggle_btn = getattr(self, "_external_workspace_toggle_button", None)
        if isinstance(external_toggle_btn, QPushButton):
            external_toggle_btn.setEnabled(bool(self._session_entry_unlocked))
        collapse_btn = getattr(self, "btn_collapse_workspace", None)
        if isinstance(collapse_btn, QPushButton):
            collapse_btn.setEnabled(bool(self._session_entry_unlocked))
        if isinstance(getattr(self, "btn_save_note", None), QPushButton):
            self.btn_save_note.setEnabled(not loading)
        if isinstance(self.btn_manage_global_skills, QPushButton):
            self.btn_manage_global_skills.setEnabled(not loading)
        if isinstance(self.btn_manage_book_skills, QPushButton):
            self.btn_manage_book_skills.setEnabled(not loading)
        if (btn := getattr(self, "btn_select_review_results_csv", None)) is not None:
            btn.setEnabled(not loading)
        if (btn := getattr(self, "btn_import_review_results", None)) is not None:
            btn.setEnabled(not loading)
        if (btn := getattr(self, "btn_refresh_review_snapshot", None)) is not None:
            btn.setEnabled(not loading)
        if (btn := getattr(self, "btn_create_anki_deck", None)) is not None:
            btn.setEnabled(not loading)
        if (btn := getattr(self, "btn_rename_anki_deck", None)) is not None:
            btn.setEnabled(not loading)
        if (btn := getattr(self, "btn_move_anki_cards", None)) is not None:
            btn.setEnabled(not loading)
        if (btn := getattr(self, "btn_import_reference_materials", None)) is not None:
            btn.setEnabled(not loading)
        self._refresh_exam_entry_state()
        self._update_workspace_toggle_button()
        if getattr(self, "btn_end_session", None) is not None:
            self.btn_end_session.setEnabled(not loading)
        if getattr(self, "btn_continue", None) is not None:
            self.btn_continue.setEnabled(False)
        if isinstance(self.btn_new_round, QPushButton):
            self.btn_new_round.setEnabled(not loading)
        if getattr(self, "btn_launcher_new_round", None) is not None:
            self.btn_launcher_new_round.setEnabled(not loading)
        if getattr(self, "btn_launcher_restore_history", None) is not None:
            self.btn_launcher_restore_history.setEnabled((not loading) and bool(self._selected_launcher_history_session_id()))
        if getattr(self, "btn_undo_action", None) is not None:
            self.btn_undo_action.setEnabled(not loading)
        if loading:
            QTimer.singleShot(50, self._refresh_message_tool_states)
        else:
            self._refresh_message_tool_states()
        self._update_review_queue_controls()
        if loading:
            self._thinking_dot_count = 1
            if not self._awaiting_continue:
                self._current_progress_msg = "正在思考，请稍后"
                self.loading_hint.setText("正在思考，请稍后.")
            self.loading_hint.setVisible(True)
            if not self._awaiting_continue and not self.loading_dots_timer.isActive():
                self.loading_dots_timer.start()
        else:
            self._awaiting_continue = False
            if self.loading_dots_timer.isActive():
                self.loading_dots_timer.stop()
            self._clear_continue_prompt_bubble()
            if getattr(self, "btn_continue", None) is not None:
                self.btn_continue.setEnabled(False)
            self.loading_hint.setVisible(False)
        self._refresh_send_button_state()
        self._on_session_history_selection_changed()
        if not loading:
            self._sync_chat_state()

    def _restore_scroll_anchor(self):
        bar = self.chat_scroll.verticalScrollBar()
        target_value = int(getattr(self.chat_state, "scroll_anchor", 0) or 0)
        if target_value > 0:
            bar.setValue(min(bar.maximum(), target_value))
            return
        self._scroll_chat_to_bottom()

    def _tick_loading_hint(self):
        self._thinking_dot_count = (self._thinking_dot_count % 3) + 1
        dots = "." * self._thinking_dot_count
        msg = getattr(self, "_current_progress_msg", "正在思考，请稍后")
        self.loading_hint.setText(f"{msg}{dots}")

    def _release_worker(self, worker_obj):
        if hasattr(self, "_zombie_workers") and worker_obj in self._zombie_workers:
            try:
                self._zombie_workers.remove(worker_obj)
            except ValueError:
                pass

        if isinstance(worker_obj, QThread):
            try:
                if worker_obj.isRunning():
                    return
            except RuntimeError:
                pass
            try:
                worker_obj.deleteLater()
            except RuntimeError:
                pass
        if worker_obj is self._worker:
            self._worker = None

    def _stop_worker(self, *, allow_terminate: bool = False, wait_ms: int = 50, terminate_wait_ms: int = 10):
        worker = self._worker
        if worker is None:
            return

        self._worker = None

        if not hasattr(self, "_zombie_workers"):
            self._zombie_workers = []
        self._zombie_workers.append(worker)

        try:
            worker.resultReady.disconnect(self._on_request_finished)
            worker.thinkingProgress.disconnect(self._on_thinking_progress)
            worker.traceEvent.disconnect(self._on_trace_event)
            worker.continuationRequired.disconnect(self._on_continuation_required)
            # Phase 3a: 断开流式信号，避免子代理回调触及已删除的 C++ 对象
            worker.streamingToken.disconnect(self._on_streaming_token)
            worker.streamingDone.disconnect(self._on_streaming_done)
        except Exception:
            pass

        try:
            worker.resolve_continuation(False)
        except Exception:
            pass

        # 只发送停止信号并等待极短的时间，让它在后台慢慢结束
        stopped = stop_qthread(
            self,
            worker,
            name="llm-explain-worker",
            request_stop=worker.request_stop,
            wait_ms=int(wait_ms),
            terminate_wait_ms=int(terminate_wait_ms),
            allow_terminate=bool(allow_terminate),
        )
        self._set_loading(False)
        if stopped:
            self._release_worker(worker)
        else:
            log_thread_event(self, "stop-pending", worker, name="llm-explain-worker")


    def closeEvent(self, event: QCloseEvent):
        self._stop_worker()
        self._stop_session_load_worker()
        self._stop_system_prompt_refresh_worker()
        self._stop_exam_overview_worker()
        self._persist_current_session()
        super().closeEvent(event)


class LlmExplainDialog(QDialog):
    presentationChangeRequested = Signal(str)
    dialogGeometryChanged = Signal(dict)

    # 历史会话列表默认只显示最近的 N 个，避免 UI 卡顿
    MAX_VISIBLE_RECENT_SESSIONS = 3

    _LOCAL_ATTR_NAMES = {
        "_app",
        "_app_event_filter_installed",
        "_drag_move_active",
        "_drag_offset",
        "_panel",
        "_layout",
    }

    def __init__(
        self,
        parent,
        service,
        selected_text: str = "",
        context_payload: dict | None = None,
        action_handler=None,
        knowledge_note_handler=None,
        chat_state: LlmChatState | None = None,
        host_window: QWidget | None = None,
        chat_panel: LlmChatPanel | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("llmExplainDialog")
        self.setWindowTitle("词语解释")
        self.setMinimumSize(880, 520)
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)

        self._app = QApplication.instance()
        self._app_event_filter_installed = False
        self._drag_move_active = False
        self._drag_offset = (0, 0)
        self._panel = chat_panel or LlmChatPanel(
            self,
            service,
            selected_text=selected_text,
            context_payload=context_payload,
            action_handler=action_handler,
            knowledge_note_handler=knowledge_note_handler,
            chat_state=chat_state,
            host_window=host_window if isinstance(host_window, QWidget) else parent,
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._layout = layout
        self.attach_chat_panel()
        self._panel.presentationChangeRequested.connect(self.presentationChangeRequested.emit)
        self._sync_host_stylesheet()
        self._ensure_app_event_filter_installed()

    def __getattr__(self, name: str):
        panel = self.__dict__.get("_panel")
        if panel is not None and hasattr(panel, name):
            return getattr(panel, name)
        raise AttributeError(f"{type(self).__name__!s} object has no attribute {name!r}")

    def __setattr__(self, name, value):
        panel = self.__dict__.get("_panel")
        if panel is not None and name not in type(self)._LOCAL_ATTR_NAMES and hasattr(panel, name):
            setattr(panel, name, value)
            return
        super().__setattr__(name, value)

    @property
    def chat_panel(self) -> LlmChatPanel:
        return self._panel

    def _sync_host_stylesheet(self):
        self.setStyleSheet(self._panel.styleSheet())

    def attach_chat_panel(self):
        panel = self._panel
        if panel.parentWidget() is not self:
            panel.setParent(self, Qt.WindowType.Widget)
        try:
            panel.title_label.removeEventFilter(self)
        except Exception:
            pass
        panel.title_label.installEventFilter(self)
        if self._layout.indexOf(panel) < 0:
            self._layout.addWidget(panel)
        panel.show()
        self._sync_host_stylesheet()
        return panel

    def detach_chat_panel(self):
        panel = self._panel
        try:
            panel.title_label.removeEventFilter(self)
        except Exception:
            pass
        self._layout.removeWidget(panel)
        panel.hide()
        panel.setParent(None)
        return panel

    def _ensure_app_event_filter_installed(self):
        if self._app is None or self._app_event_filter_installed:
            return
        try:
            self._app.installEventFilter(self)
            self._app_event_filter_installed = True
        except Exception:
            self._app_event_filter_installed = False

    def _remove_app_event_filter(self):
        if self._app is None or not self._app_event_filter_installed:
            return
        try:
            self._app.removeEventFilter(self)
        except Exception:
            pass
        self._app_event_filter_installed = False

    def _emit_dialog_geometry_changed(self):
        if self._panel.current_presentation_mode() != "dialog":
            return
        geometry = self.geometry()
        self.dialogGeometryChanged.emit(
            {
                "x": int(geometry.x()),
                "y": int(geometry.y()),
                "width": int(geometry.width()),
                "height": int(geometry.height()),
            }
        )

    def reject(self):
        self._panel._persist_current_session()
        self._panel._stop_session_load_worker()
        self._panel._stop_system_prompt_refresh_worker()
        self._panel._stop_exam_overview_worker()
        self.hide()

    def showEvent(self, event: QShowEvent):
        super().showEvent(event)
        self._ensure_app_event_filter_installed()
        self._sync_host_stylesheet()
        QTimer.singleShot(0, self._panel._focus_input_edit)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._panel._refresh_chat_bubble_widths()
        self._emit_dialog_geometry_changed()

    def moveEvent(self, event):
        super().moveEvent(event)
        self._emit_dialog_geometry_changed()

    def eventFilter(self, watched, event):
        if self._panel.current_presentation_mode() == "dialog" and watched is self._panel.title_label:
            if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                try:
                    pos = event.globalPosition().toPoint()
                    self._drag_offset = (int(pos.x() - self.x()), int(pos.y() - self.y()))
                    self._drag_move_active = True
                    event.accept()
                    return True
                except Exception:
                    self._drag_move_active = False
            elif event.type() == QEvent.Type.MouseMove and self._drag_move_active:
                if event.buttons() & Qt.MouseButton.LeftButton:
                    try:
                        pos = event.globalPosition().toPoint()
                        self.move(int(pos.x() - self._drag_offset[0]), int(pos.y() - self._drag_offset[1]))
                        event.accept()
                        return True
                    except Exception:
                        self._drag_move_active = False
            elif event.type() == QEvent.Type.MouseButtonRelease and self._drag_move_active:
                self._drag_move_active = False
                event.accept()
                return True

        if event.type() == QEvent.Type.MouseButtonRelease and self._drag_move_active:
            self._drag_move_active = False

        if self._panel.current_presentation_mode() == "dialog" and self.isVisible() and event.type() == QEvent.Type.MouseButtonPress:
            try:
                pos = event.globalPosition().toPoint()
            except Exception:
                return super().eventFilter(watched, event)

            watched_widget = watched if isinstance(watched, QWidget) else None
            if watched_widget is not None and (watched_widget is self or self.isAncestorOf(watched_widget)):
                return super().eventFilter(watched, event)

            if not self.frameGeometry().contains(pos):
                popup = QApplication.activePopupWidget()
                if popup is not None and (popup is self or self.isAncestorOf(popup)):
                    return super().eventFilter(watched, event)
                self._panel._persist_current_session()
                self.hide()
        return super().eventFilter(watched, event)

    def closeEvent(self, event: QCloseEvent):
        self._panel._stop_worker()
        self._panel._stop_session_load_worker()
        self._panel._stop_system_prompt_refresh_worker()
        self._panel._stop_exam_overview_worker()
        self._panel._persist_current_session()
        # 04.1: 挂起当前会话
        try:
            if hasattr(self._panel, 'service') and hasattr(self._panel.service, 'session_manager'):
                sm = self._panel.service.session_manager
                filepath = getattr(self._panel, 'filepath', None)
                if filepath:
                    book_key = self._panel.service.get_chat_session_key(filepath)
                    info = sm.find_session_by_book(book_key)
                    if info:
                        sm.suspend_session(info.session_id)
        except Exception:
            pass
        self._remove_app_event_filter()
        super().closeEvent(event)
