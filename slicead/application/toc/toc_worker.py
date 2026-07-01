import json
from typing import Any, cast

import fitz
import re
from PySide6.QtCore import QThread, Signal
from slicead.application.toc.toc_toolchain_service import ProgressCallback, TocToolchainService
from slicead.domain.models import OcrSettings
from slicead.infrastructure.ocr_engine import OcrEngine
from slicead.infrastructure import ocr_engine as ocr_backend


def _get_numpy():
    # 延迟导入，避免应用启动阶段在 C 版触发不必要的 MKL 依赖加载。
    import numpy as np
    return np


def _build_ocr_runtime(engine: OcrEngine, doc: fitz.Document, status_cb=None):
    # 通过 _load_rapidocr() 触发线程安全的环境变量设置和 native DLL 加载
    # 避免在 QThread 中首次初始化 ONNX Runtime / CUDA 导致崩溃
    rapid_cls_factory = ocr_backend._load_rapidocr()
    if rapid_cls_factory is None:
        raise RuntimeError("未安装 rapidocr_onnxruntime，无法执行目录识别。")

    use_cuda = engine.mode == "gpu"
    actual_device = "CPU"
    if use_cuda and ocr_backend.HAS_ORT:
        providers = getattr(ocr_backend, "ort", None)
        try:
            if providers and hasattr(providers, "get_available_providers"):
                if "CUDAExecutionProvider" not in providers.get_available_providers():
                    use_cuda = False
                    actual_device = "CPU (缺少 GPU 执行环境)"
                else:
                    actual_device = "GPU (CUDA)"
        except Exception:
            use_cuda = False
            actual_device = "CPU (检测失败)"
    else:
        use_cuda = False
        actual_device = "CPU"

    det_db_thresh, det_db_box_thresh, det_db_unclip_ratio = engine._analyze_image_quality(doc)
    num_threads = engine._get_optimal_thread_count(use_cuda)

    ocr = rapid_cls_factory(
        det_use_cuda=use_cuda,
        cls_use_cuda=use_cuda,
        rec_use_cuda=use_cuda,
        num_threads=num_threads,
        det_db_thresh=det_db_thresh,
        det_db_box_thresh=det_db_box_thresh,
        det_db_unclip_ratio=det_db_unclip_ratio,
    )

    if status_cb:
        status_cb(f"目录OCR引擎: {actual_device} | 线程: {num_threads} | DPI: {engine.processing_dpi}")

    return ocr, actual_device


def _pixmap_to_array(engine: OcrEngine, pix: fitz.Pixmap):
    np = _get_numpy()

    if engine.quality in ["accuracy", "ultra"]:
        try:
            return engine._enhance_image(pix)
        except Exception:
            pass
    img_arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, pix.n)
    if pix.n > 3:
        img_arr = img_arr[..., :3]
    return img_arr


def _merge_positioned_text_blocks(blocks: list[dict[str, Any]], physical_page: int, y_threshold: float = 8.0):
    if not blocks:
        return []
    blocks = [dict(item) for item in blocks if isinstance(item, dict) and str(item.get("text", "")).strip()]
    if not blocks:
        return []

    blocks.sort(key=lambda item: (float(item.get("y0", 0.0) or 0.0), float(item.get("x0", 0.0) or 0.0)))
    grouped = []
    current = []
    for block in blocks:
        if not current:
            current.append(block)
            continue
        ref = current[0]
        ref_y = (float(ref.get("y0", 0.0) or 0.0) + float(ref.get("y1", 0.0) or 0.0)) / 2.0
        cur_y = (float(block.get("y0", 0.0) or 0.0) + float(block.get("y1", 0.0) or 0.0)) / 2.0
        if abs(ref_y - cur_y) <= y_threshold:
            current.append(block)
        else:
            grouped.append(current)
            current = [block]
    if current:
        grouped.append(current)

    lines = []
    for group in grouped:
        group.sort(key=lambda item: float(item.get("x0", 0.0) or 0.0))
        parts = []
        previous_x1 = None
        for block in group:
            text = str(block.get("text", "") or "").strip()
            if not text:
                continue
            x0 = float(block.get("x0", 0.0) or 0.0)
            if previous_x1 is not None and x0 - previous_x1 > 3:
                parts.append(" ")
            parts.append(text)
            previous_x1 = float(block.get("x1", x0) or x0)
        merged_text = "".join(parts).strip()
        if not merged_text:
            continue
        lines.append(
            {
                "text": merged_text,
                "page": int(physical_page),
                "source_page": int(physical_page),
                "x0": min(float(item.get("x0", 0.0) or 0.0) for item in group),
                "y0": min(float(item.get("y0", 0.0) or 0.0) for item in group),
                "x1": max(float(item.get("x1", 0.0) or 0.0) for item in group),
                "y1": max(float(item.get("y1", 0.0) or 0.0) for item in group),
            }
        )
    return lines


class TocLlmPlannerWorker(QThread):
    finished = Signal(list)
    error = Signal(str)
    progress = Signal(str)
    correction_review = Signal(dict)

    def __init__(
        self,
        filepath,
        page_range_str,
        llm_service,
        ocr_settings: OcrSettings | None = None,
    ):
        super().__init__()
        self.filepath = filepath
        self.page_range_str = page_range_str
        self.llm_service = llm_service
        base_settings = ocr_settings or OcrSettings()
        self.ocr_settings = OcrSettings(mode=base_settings.mode, quality="ultra")
        self._cancel_requested = False

    def cancel(self):
        self._cancel_requested = True
        try:
            self.requestInterruption()
        except Exception:
            pass

    def run(self):
        try:
            if self._cancel_requested:
                return
            if self.llm_service is None:
                self.error.emit("当前未配置语言模型服务，无法执行智能目录识别。")
                return

            question = self._build_user_prompt()
            payload = self._build_context_payload(question)
            system_prompt = self._build_system_prompt(payload)
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": question},
            ]

            self.progress.emit("正在让 LLM 自主规划目录识别工具调用...")
            request = getattr(self.llm_service, "request_explanation_with_actions", None)
            if not callable(request):
                request = getattr(self.llm_service, "request_explanation", None)
            if not callable(request):
                self.error.emit("当前语言模型服务不支持工具调用式目录识别。")
                return

            result = request(
                messages,
                filepath=self.filepath,
                progress_callback=self._emit_progress,
                context_payload=payload,
            )
            if self._cancel_requested:
                return

            explanation, _followups, actions = self._normalize_service_result(result)
            candidates = self._extract_candidates_from_actions(actions)
            review = self._extract_review_from_actions(actions)
            if not candidates:
                candidates, review_from_text = self._extract_candidates_from_text(explanation)
                if not review:
                    review = review_from_text
            if not candidates:
                self._emit_progress("LLM 未返回目录草稿，正在从本次工具结果兜底解析...")
                candidates, review_from_tools = self._extract_candidates_from_recent_tool_results(payload)
                if not review:
                    review = review_from_tools

            candidates = self._postprocess_candidates(candidates)
            if review:
                self.correction_review.emit(review)
            self.finished.emit(candidates)
        except Exception as exc:
            if not self._cancel_requested:
                self.error.emit(str(exc))

    def _emit_progress(self, message: str):
        if self._cancel_requested:
            return
        self.progress.emit(str(message or ""))

    def _build_context_payload(self, question: str) -> dict[str, Any]:
        payload = {
            "filepath": str(self.filepath or ""),
            "document_format": "pdf",
            "conversation_mode": "default",
            "pending_user_text": str(question or ""),
            "toc_page_range": str(self.page_range_str or ""),
            "toc_action_mode": "toc_editor",
            "toc_editor_preview_only": True,
            "_toc_editor_preview_only": True,
            "defer_skill_use_recording": True,
        }
        prepare_context = getattr(self.llm_service, "prepare_conversation_context", None)
        if callable(prepare_context):
            try:
                prepared = prepare_context(
                    [{"role": "user", "content": question}],
                    dict(payload),
                    pending_user_text=question,
                )
                if isinstance(prepared, dict):
                    payload = prepared
                    payload["toc_editor_preview_only"] = True
                    payload["_toc_editor_preview_only"] = True
            except Exception:
                pass
        return payload

    def _build_system_prompt(self, payload: dict[str, Any]) -> str:
        build_prompt = getattr(self.llm_service, "build_system_prompt", None)
        if callable(build_prompt):
            try:
                prompt = str(build_prompt("", payload) or "")
                if prompt.strip():
                    return prompt
            except Exception:
                pass
        return "你是一个 PDF 阅读助手，可以按需调用工具读取文档并生成目录草稿。"

    def _build_user_prompt(self) -> str:
        return (
            "请为当前 PDF 构造目录草稿。放弃固定工具链流程，像对话窗口一样自主规划并调用可用工具，"
            "可按需要定位目录页、读取页面文本或坐标、搜索章节标题、分析目录页图像并校准页码。\n"
            f"目录页范围参考：{self.page_range_str}\n"
            "要求：\n"
            "1. 只生成供目录构造窗口预览的草稿，不要调用 edit_toc，不要直接写入 PDF。\n"
            "2. page 必须使用书籍实际页码（1-based）。\n"
            "3. 如果信息不足，可以返回空列表并在 warnings 中说明原因，不要编造章节。\n"
            "4. 最终必须返回严格 JSON，并在顶层提供 toc_candidates："
            "{\"toc_candidates\":[{\"level\":1,\"title\":\"目录\",\"page\":1}],"
            "\"review\":{\"summary\":\"\",\"changed_count\":0,\"issues\":[],\"confidence\":0.0},"
            "\"warnings\":[]}。也可以返回 open_toc_editor_preview action，toc_candidates 字段格式相同。"
            "如果返回 action，也必须同时保留顶层 toc_candidates。"
        )

    def _normalize_service_result(self, result) -> tuple[str, list[str], list[dict]]:
        if isinstance(result, tuple):
            explanation = str(result[0] or "") if len(result) >= 1 else ""
            followups = result[1] if len(result) >= 2 and isinstance(result[1], list) else []
            actions = result[2] if len(result) >= 3 and isinstance(result[2], list) else []
            return explanation, followups, [dict(item) for item in actions if isinstance(item, dict)]
        return str(result or ""), [], []

    def _extract_candidates_from_actions(self, actions: list[dict]) -> list[dict]:
        for action in actions or []:
            if not isinstance(action, dict):
                continue
            action_type = str(action.get("type", "") or "").strip().lower()
            if action_type not in {"continue_toc_draft_in_chat", "open_toc_editor_preview"}:
                continue
            rows = self._normalize_toc_items(action.get("toc_candidates", []))
            if rows:
                return rows
        return []

    def _extract_review_from_actions(self, actions: list[dict]) -> dict:
        for action in actions or []:
            if not isinstance(action, dict):
                continue
            review = action.get("review")
            if isinstance(review, dict):
                return self._normalize_review(review, action.get("toc_candidates", []))
        return {}

    def _extract_candidates_from_text(self, text: str) -> tuple[list[dict], dict]:
        for data in self._json_object_candidates(text):
            rows = self._rows_from_mapping(data)
            if rows:
                review = self._normalize_review(data.get("review", {}), rows)
                warnings = data.get("warnings", [])
                if isinstance(warnings, list) and warnings:
                    review.setdefault("warnings", [str(item) for item in warnings if str(item).strip()])
                return rows, review
            actions = data.get("actions", [])
            if isinstance(actions, list):
                rows = self._extract_candidates_from_actions([item for item in actions if isinstance(item, dict)])
                if rows:
                    return rows, self._normalize_review(data.get("review", {}), rows)

        for data in self._json_array_candidates(text):
            rows = self._normalize_toc_items(data)
            if rows:
                return rows, self._normalize_review({}, rows)
        return [], {}

    def _rows_from_mapping(self, data: dict) -> list[dict]:
        for key in ("toc_candidates", "converted_toc", "corrected_toc", "toc", "items", "toc_draft"):
            rows = self._normalize_toc_items(data.get(key))
            if rows:
                return rows
        return []

    def _normalize_toc_items(self, raw_items) -> list[dict]:
        if isinstance(raw_items, dict):
            return self._rows_from_mapping(raw_items)
        if not isinstance(raw_items, list):
            return []
        rows: list[dict] = []
        for item in raw_items:
            if isinstance(item, (list, tuple)) and len(item) >= 3:
                item = {"level": item[0], "title": item[1], "page": item[2]}
            if not isinstance(item, dict):
                continue
            title = str(item.get("title", "") or "").strip()
            if not title:
                continue
            try:
                page = int(item.get("page", 0) or 0)
            except Exception:
                continue
            if page <= 0:
                continue
            try:
                level = max(1, int(item.get("level", 1) or 1))
            except Exception:
                level = 1
            row = dict(item)
            row["title"] = title
            row["page"] = page
            row["level"] = level
            rows.append(row)
        return rows

    def _postprocess_candidates(self, candidates: list[dict]) -> list[dict]:
        candidates = self._normalize_toc_items(candidates)
        if not candidates:
            return []
        try:
            service = TocToolchainService()
            postprocessed = service.postprocess_toc_draft_result(
                {
                    "ok": True,
                    "converted_toc": candidates,
                    "confidence": 0.75,
                    "method": "llm_planner",
                },
                self.page_range_str,
            )
            checked = postprocessed.get("converted_toc", []) if isinstance(postprocessed, dict) else []
            if isinstance(checked, list) and checked:
                return self._normalize_toc_items(checked)
        except Exception:
            pass
        return candidates

    def _extract_candidates_from_recent_tool_results(self, payload: dict[str, Any]) -> tuple[list[dict], dict]:
        records = self._recent_tool_result_records(payload)
        if not records:
            return [], {}

        text_sources: list[tuple[str, str]] = []
        for record in records:
            tool = str(record.get("tool", "") or "")
            content = str(record.get("content", "") or "")
            if not content.strip():
                continue
            rows = self._extract_candidates_from_tool_json(content)
            if rows:
                return rows, self._normalize_review(
                    {"summary": f"LLM 最终未返回目录草稿，已从工具结果 {tool} 兜底恢复。"},
                    rows,
                )
            if tool in {"toc_toolchain_build_draft", "toc_toolchain_extract_lines"}:
                line_text = self._extract_line_text_from_tool_json(content)
                if line_text:
                    text_sources.append((tool, line_text))
            elif tool in {"read_page_text", "read_page_word_boxes", "search_book_text"}:
                text_sources.append((tool, content))

        for tool, text in text_sources:
            rows = self._parse_candidates_from_tool_text(text)
            if rows:
                return rows, self._normalize_review(
                    {"summary": f"LLM 最终未返回目录草稿，已从工具结果 {tool} 的 OCR/文本内容兜底解析。"},
                    rows,
                )
        return [], {}

    def _recent_tool_result_records(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        resolve_key = getattr(self.llm_service, "_resolve_tool_result_store_key", None)
        states = getattr(self.llm_service, "_tool_result_store_states", None)
        if not callable(resolve_key) or not isinstance(states, dict):
            return []
        try:
            key = str(resolve_key(self.filepath, payload) or "")
        except Exception:
            key = ""
        if not key:
            return []

        lock = getattr(self.llm_service, "_tool_result_store_lock", None)

        def _read_state():
            state = states.get(key)
            if not isinstance(state, dict):
                return []
            order = state.get("order", [])
            cache = state.get("cache", {})
            if not isinstance(order, list) or not isinstance(cache, dict):
                return []
            rows = []
            for result_id in reversed(order[-12:]):
                record = cache.get(str(result_id))
                if isinstance(record, dict):
                    rows.append(dict(record))
            return rows

        if lock is not None:
            try:
                with lock:
                    return _read_state()
            except Exception:
                return []
        return _read_state()

    def _extract_candidates_from_tool_json(self, text: str) -> list[dict]:
        for data in self._json_object_candidates(text):
            rows = self._rows_from_mapping(data)
            if rows:
                return rows
        return []

    def _extract_line_text_from_tool_json(self, text: str) -> str:
        for data in self._json_object_candidates(text):
            lines = data.get("lines")
            if not isinstance(lines, list):
                continue
            parts = []
            for item in lines:
                if not isinstance(item, dict):
                    continue
                value = str(item.get("text", "") or "").strip()
                if value:
                    parts.append(value)
            if parts:
                return " ".join(parts)
        return ""

    def _parse_candidates_from_tool_text(self, text: str) -> list[dict]:
        source_page = 0
        page_match = re.search(r"\[\s*第\s*(\d+)\s*页\s*\]", str(text or ""))
        if page_match:
            try:
                source_page = int(page_match.group(1))
            except Exception:
                source_page = 0
        service = TocToolchainService()
        inferred = service.infer_entries(
            [
                {
                    "text": str(text or ""),
                    "page": int(source_page or 0),
                    "source_page": int(source_page or 0),
                    "x0": 0.0,
                    "y0": 0.0,
                }
            ]
        )
        entries = inferred.get("entries", []) if isinstance(inferred, dict) else []
        if not isinstance(entries, list) or not entries:
            return []
        try:
            calibrated = service.calibrate_pages(
                self.filepath,
                entries,
                toc_page_range=self.page_range_str,
                progress_callback=self._emit_progress,
            )
            postprocessed = service.postprocess_toc_draft_result(calibrated, self.page_range_str)
            rows = postprocessed.get("converted_toc", []) if isinstance(postprocessed, dict) else []
            if isinstance(rows, list) and rows:
                return self._normalize_toc_items(rows)
        except Exception:
            pass
        return self._normalize_toc_items(entries)

    def _normalize_review(self, review: Any, rows: Any) -> dict:
        payload = dict(review) if isinstance(review, dict) else {}
        if "summary" not in payload or not str(payload.get("summary", "") or "").strip():
            count = len(rows) if isinstance(rows, list) else 0
            payload["summary"] = f"LLM 自主规划生成目录草稿，共 {count} 项。"
        if "changed_count" not in payload:
            payload["changed_count"] = 0
        return payload

    def _json_object_candidates(self, text: str) -> list[dict[str, Any]]:
        extract = getattr(self.llm_service, "_extract_json_object_candidates", None)
        if callable(extract):
            try:
                return [item for item in cast(list, extract(text)) if isinstance(item, dict)]
            except Exception:
                pass
        results: list[dict[str, Any]] = []
        decoder = json.JSONDecoder()
        raw = str(text or "")
        for index, char in enumerate(raw):
            if char != "{":
                continue
            try:
                value, _end = decoder.raw_decode(raw[index:])
            except Exception:
                continue
            if isinstance(value, dict):
                results.append(value)
        return results[:24]

    def _json_array_candidates(self, text: str) -> list[list[Any]]:
        extract = getattr(self.llm_service, "_extract_json_array_candidates", None)
        if callable(extract):
            try:
                return [item for item in cast(list, extract(text)) if isinstance(item, list)]
            except Exception:
                pass
        results: list[list[Any]] = []
        decoder = json.JSONDecoder()
        raw = str(text or "")
        for index, char in enumerate(raw):
            if char != "[":
                continue
            try:
                value, _end = decoder.raw_decode(raw[index:])
            except Exception:
                continue
            if isinstance(value, list):
                results.append(value)
        return results[:12]


class TocToolchainWorker(QThread):
    finished = Signal(list)
    error = Signal(str)
    progress = Signal(str)
    correction_review = Signal(dict)

    def __init__(
        self,
        filepath,
        page_range_str,
        ocr_settings: OcrSettings | None = None,
        enable_ocr_fallback: bool = True,
        llm_service=None,
    ):
        super().__init__()
        self.filepath = filepath
        self.page_range_str = page_range_str
        base_settings = ocr_settings or OcrSettings()
        self.ocr_settings = OcrSettings(mode=base_settings.mode, quality="ultra")
        self.enable_ocr_fallback = bool(enable_ocr_fallback)
        self.llm_service = llm_service
        self._cancel_requested = False

    def cancel(self):
        self._cancel_requested = True

    def run(self):
        try:
            if self._cancel_requested:
                return
            service = TocToolchainService()

            def _progress(message: str):
                if not self._cancel_requested:
                    self.progress.emit(str(message or ""))

            result = service.build_toc_draft(
                self.filepath,
                self.page_range_str,
                progress_callback=_progress,
            )
            if self._cancel_requested:
                return
            if not bool(result.get("ok", False)):
                self.error.emit(str(result.get("message", "") or "目录工具链提取失败"))
                return
            candidates = result.get("converted_toc", [])
            if not isinstance(candidates, list):
                candidates = []
            active_result = result
            if not candidates and self.enable_ocr_fallback and not self._cancel_requested:
                try:
                    _progress("文字层未解析到目录，正在尝试本地 OCR 回退...")
                    ocr_result = self._build_toc_draft_from_local_ocr(service, _progress)
                    if bool(ocr_result.get("ok", False)):
                        ocr_candidates = ocr_result.get("converted_toc", [])
                        if isinstance(ocr_candidates, list) and ocr_candidates:
                            candidates = ocr_candidates
                            active_result = ocr_result
                except Exception as fallback_exc:
                    _progress(f"OCR 回退未能完成: {fallback_exc}")
            if candidates and not self._cancel_requested:
                candidates = self._correct_candidates_with_llm(service, candidates, active_result, _progress)
            self.finished.emit(candidates)
        except Exception as exc:
            if not self._cancel_requested:
                self.error.emit(str(exc))

    def _correct_candidates_with_llm(self, service: TocToolchainService, candidates: list, result: dict, progress_callback: ProgressCallback | None = None) -> list:
        correct = getattr(self.llm_service, "correct_toc_draft", None)
        if not callable(correct):
            correct = getattr(self.llm_service, "validate_toc_draft", None)
        if not callable(correct):
            return candidates

        draft_payload = self._build_llm_toc_payload(candidates, result)
        try:
            if callable(progress_callback):
                progress_callback("正在让 LLM 校正完整目录 JSON...")
            try:
                correction = correct(
                    draft_payload,
                    page_range=self.page_range_str,
                    metadata={
                        "page_count": result.get("page_count") if isinstance(result, dict) else None,
                        "warnings": result.get("warnings", []) if isinstance(result, dict) else [],
                    },
                )
            except TypeError:
                correction = correct(draft_payload, self.page_range_str)
        except Exception as exc:
            if callable(progress_callback):
                progress_callback(f"LLM 目录校正失败，已保留工具链结果: {exc}")
            return candidates

        normalized = self._normalize_llm_corrected_toc(correction)
        if not normalized:
            return candidates

        base = dict(result) if isinstance(result, dict) else {}
        base["converted_toc"] = normalized
        if isinstance(correction, dict):
            warnings = base.get("warnings", [])
            if not isinstance(warnings, list):
                warnings = []
            llm_warnings = correction.get("warnings", [])
            if isinstance(llm_warnings, list):
                base["warnings"] = [*warnings, *[str(item) for item in llm_warnings if str(item).strip()]]
            if "confidence" in correction:
                base["confidence"] = correction.get("confidence")
        postprocessed = service.postprocess_toc_draft_result(base, self.page_range_str)
        checked = postprocessed.get("converted_toc", []) if isinstance(postprocessed, dict) else []
        if not isinstance(checked, list) or not checked:
            return candidates

        review = self._extract_llm_correction_review(correction, candidates, checked)
        if review:
            try:
                self.correction_review.emit(review)
            except Exception:
                pass
        return checked

    def _build_llm_toc_payload(self, candidates: list, result: dict) -> dict:
        payload = {
            "page_range": str(self.page_range_str or ""),
            "converted_toc": [dict(item) for item in candidates if isinstance(item, dict)],
        }
        if isinstance(result, dict):
            for key in (
                "anchors",
                "segments",
                "warnings",
                "default_offset",
                "confidence",
                "page_count",
                "toc_pages",
                "method",
                "page_range",
            ):
                if key in result:
                    payload[key] = result.get(key)
        return payload

    def _normalize_llm_corrected_toc(self, correction) -> list[dict]:
        if isinstance(correction, dict):
            raw_items = correction.get("corrected_toc")
            if not isinstance(raw_items, list):
                raw_items = correction.get("toc")
            if not isinstance(raw_items, list):
                raw_items = correction.get("converted_toc")
            if not isinstance(raw_items, list):
                raw_items = correction.get("items")
        elif isinstance(correction, list):
            raw_items = correction
        else:
            raw_items = []

        rows: list[dict] = []
        for item in raw_items or []:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title", "") or "").strip()
            if not title:
                continue
            try:
                page = int(item.get("page", 0) or 0)
            except Exception:
                page = 0
            if page <= 0:
                continue
            try:
                level = max(1, int(item.get("level", 1) or 1))
            except Exception:
                level = 1
            row = dict(item)
            row["title"] = title
            row["page"] = page
            row["level"] = level
            rows.append(row)
        return rows

    def _extract_llm_correction_review(self, correction, before: list, after: list) -> dict:
        if not isinstance(correction, dict):
            correction = {}
        review = correction.get("review", {})
        if not isinstance(review, dict):
            review = {}
        changes = correction.get("changes", [])
        if not isinstance(changes, list):
            changes = []
        warnings = correction.get("warnings", [])
        if not isinstance(warnings, list):
            warnings = []
        summary = str(review.get("summary", "") or "").strip()
        if not summary:
            summary = f"LLM 已校正目录 JSON，返回 {len(after)} 项，原始 {len(before)} 项。"
        try:
            changed_count = int(review.get("changed_count", len(changes)) or 0)
        except Exception:
            changed_count = len(changes)
        parsed: dict = {
            "summary": summary,
            "before_count": len(before),
            "after_count": len(after),
            "changed_count": changed_count,
            "changes": [item for item in changes if isinstance(item, dict)][:50],
            "warnings": [str(item).strip() for item in warnings if str(item).strip()][:20],
        }
        if "confidence" in correction:
            parsed["confidence"] = correction.get("confidence")
        elif "confidence" in review:
            parsed["confidence"] = review.get("confidence")
        issues = review.get("issues", [])
        if isinstance(issues, list):
            parsed["issues"] = [str(item).strip() for item in issues if str(item).strip()][:20]
        return parsed

    def _build_toc_draft_from_local_ocr(self, service: TocToolchainService, progress_callback: ProgressCallback | None = None):
        doc = fitz.open(self.filepath)
        try:
            pages = service.parse_page_range(self.page_range_str, int(doc.page_count or 0))
            if not pages:
                return {"ok": False, "message": "page_range is empty or out of range", "converted_toc": []}

            engine = OcrEngine(self.ocr_settings)
            if callable(progress_callback):
                progress_callback("初始化目录 OCR 引擎...")
            ocr_runner, _ = _build_ocr_runtime(engine, doc, progress_callback)
            lines = []
            for physical_page in pages:
                if self._cancel_requested:
                    return {"ok": False, "message": "cancelled", "converted_toc": []}
                if callable(progress_callback):
                    progress_callback(f"正在 OCR 目录候选页 {physical_page}...")
                page = doc[physical_page - 1]
                pix = page.get_pixmap(dpi=engine.processing_dpi, alpha=False)
                img_arr = _pixmap_to_array(engine, pix)
                result, _ = ocr_runner(img_arr)
                blocks = []
                if result:
                    scale = page.rect.width / pix.width if pix.width else 1.0
                    for raw_line in result:
                        try:
                            box, text, _score = raw_line
                        except Exception:
                            continue
                        if not str(text or "").strip():
                            continue
                        xs = [float(point[0]) for point in box]
                        ys = [float(point[1]) for point in box]
                        blocks.append(
                            {
                                "text": str(text or ""),
                                "x0": min(xs) * scale,
                                "y0": min(ys) * scale,
                                "x1": max(xs) * scale,
                                "y1": max(ys) * scale,
                            }
                        )
                lines.extend(_merge_positioned_text_blocks(blocks, physical_page))

            inferred = service.infer_entries(lines)
            entries = inferred.get("entries", []) if isinstance(inferred, dict) else []
            if not entries:
                return {
                    "ok": True,
                    "converted_toc": [],
                    "entries": [],
                    "lines": lines,
                    "warnings": ["未从 OCR 文本中识别到目录行。"],
                    "confidence": 0.0,
                }
            calibrated = service.calibrate_pages(
                self.filepath,
                entries,
                toc_page_range=self.page_range_str,
                progress_callback=progress_callback,
            )
            calibrated["lines"] = lines
            calibrated["entries"] = entries
            calibrated["page_range"] = str(self.page_range_str or "")
            calibrated["method"] = "local_ocr_text"
            return service.postprocess_toc_draft_result(calibrated, self.page_range_str)
        finally:
            doc.close()


class TOCExtractionWorker(QThread):
    finished = Signal(list)  # 返回 candidates 列表
    error = Signal(str)
    progress = Signal(str)

    def __init__(self, filepath, page_range_str, ocr_settings: OcrSettings | None = None):
        super().__init__()
        self.filepath = filepath
        self.page_range_str = page_range_str
        base_settings = ocr_settings or OcrSettings()
        # 目录识别强制走最高精度，复用全文 OCR 的硬件配置
        self.ocr_engine = OcrEngine(
            OcrSettings(mode=base_settings.mode, quality="ultra")
        )
        self._cancel_requested = False

    def cancel(self):
        self._cancel_requested = True

    def run(self):
        try:
            doc = fitz.open(self.filepath)
            pages = self._parse_page_range(self.page_range_str, len(doc))
            if not pages:
                self.error.emit("页码范围无效。")
                doc.close()
                return

            self.progress.emit("初始化目录OCR引擎...")
            ocr_runner, _ = _build_ocr_runtime(self.ocr_engine, doc, self.progress.emit)

            raw_candidates = []
            for _, page_idx in enumerate(pages):
                if self._cancel_requested:
                    doc.close()
                    return
                self.progress.emit(f"正在分析第 {page_idx + 1} 页...")
                page = doc[page_idx]

                pix = page.get_pixmap(dpi=self.ocr_engine.processing_dpi, alpha=False)
                img_arr = _pixmap_to_array(self.ocr_engine, pix)
                result, _ = ocr_runner(img_arr)

                blocks = []
                if result:
                    scale = page.rect.width / pix.width if pix.width else 1
                    for line in result:
                        box, text, _ = line
                        xs = [p[0] for p in box]
                        ys = [p[1] for p in box]
                        rect = [min(xs) * scale, min(ys) * scale, max(xs) * scale, max(ys) * scale]
                        blocks.append({'text': text, 'rect': rect})

                merged_lines = self._visual_line_merging(blocks)

                for line_text, min_x in merged_lines:
                    match = re.search(r'^(.*?)[\. …\-_—\s]+(\d+)$', line_text.strip())
                    if match:
                        try:
                            title = match.group(1).strip()
                            page_num = int(match.group(2))

                            if len(title) > 1 and page_num > 0:
                                raw_candidates.append({
                                    'title': title,
                                    'page': page_num,
                                    'x0': min_x
                                })
                        except Exception:
                            pass

            doc.close()
            candidates = self._assign_levels(raw_candidates)
            self.finished.emit(candidates)

        except Exception as e:
            self.error.emit(str(e))

    def _assign_levels(self, raw_items):
        if not raw_items:
            return []

        # 粗略按 20pt 档位量化缩进，并排序映射层级
        bins = []
        for it in raw_items:
            bins.append(int(it.get('x0', 0) // 20))

        unique_bins = sorted(set(bins))
        level_map = {b: idx + 1 for idx, b in enumerate(unique_bins)}

        result = []
        for it in raw_items:
            bin_key = int(it.get('x0', 0) // 20)
            level = level_map.get(bin_key, 1)
            result.append({
                'title': it['title'],
                'page': it['page'],
                'level': level
            })
        return result

    def _parse_page_range(self, range_str, total_pages):
        # 解析 "1-3, 5" 这种格式
        pages = set()
        parts = range_str.split(',')
        for part in parts:
            part = part.strip()
            if '-' in part:
                try:
                    start, end = map(int, part.split('-'))
                    for p in range(start, end + 1):
                        if 1 <= p <= total_pages:
                            pages.add(p - 1)  # 0-based index
                except:
                    pass
            else:
                try:
                    p = int(part)
                    if 1 <= p <= total_pages:
                        pages.add(p - 1)
                except:
                    pass
        return sorted(list(pages))

    def _visual_line_merging(self, blocks: list[dict[str, Any]], y_threshold: int = 8):
        """
        核心算法：基于 Y 坐标合并碎片文本，返回 (text, min_x)
        """
        if not blocks:
            return []

        blocks.sort(key=lambda b: b['rect'][1])

        lines = []
        current_line = []

        for block in blocks:
            if not current_line:
                current_line.append(block)
                continue

            ref_block = current_line[0]

            cy1 = (ref_block['rect'][1] + ref_block['rect'][3]) / 2
            cy2 = (block['rect'][1] + block['rect'][3]) / 2

            if abs(cy1 - cy2) < y_threshold:
                current_line.append(block)
            else:
                lines.append(current_line)
                current_line = [block]

        if current_line:
            lines.append(current_line)

        merged = []
        for line in lines:
            line.sort(key=lambda b: b['rect'][0])
            text = "".join([b['text'] for b in line])
            min_x = min(b['rect'][0] for b in line)
            merged.append((text, min_x))

        return merged


class AiTocOcrWorker(QThread):
    finished = Signal(list)
    error = Signal(str)
    progress = Signal(str)

    def __init__(self, filepath, page_range_str, llm_service, ocr_settings: OcrSettings | None = None, strategies=None):
        super().__init__()
        self.filepath = filepath
        self.page_range_str = page_range_str
        self.llm_service = llm_service
        base_settings = ocr_settings or OcrSettings()
        self.ocr_settings = OcrSettings(mode=base_settings.mode, quality="ultra")
        self.strategies = list(strategies or ["native", "vision", "local_ocr"])
        self._cancel_requested = False

    def cancel(self):
        self._cancel_requested = True

    def run(self):
        try:
            doc = fitz.open(self.filepath)
            pages = self._parse_page_range(self.page_range_str, len(doc))
            if not pages:
                self.error.emit("页码范围无效。")
                doc.close()
                return

            use_vision = True if self.llm_service else False
            vision_supported = use_vision
            last_vision_error = ""

            ocr_runner = None
            engine = OcrEngine(self.ocr_settings)

            def get_ocr_runner():
                nonlocal ocr_runner
                if ocr_runner is None:
                    self.progress.emit("初始化目录OCR引擎...")
                    ocr_runner, _ = _build_ocr_runtime(engine, doc, self.progress.emit)
                return ocr_runner

            candidates = []
            ocr_pages = []
            MAX_PAGE_CHARS = 2000
            for idx, page_idx in enumerate(pages):
                if self._cancel_requested:
                    doc.close()
                    return
                self.progress.emit(f"AI 识别第 {page_idx + 1} 页...")
                page = doc[page_idx]

                page_processed = False

                # Tier 1: 原生文本直通 AI
                if (not page_processed) and ("native" in self.strategies):
                    native_text = page.get_text("text").strip()
                    if len(native_text) > 50:
                        clipped = native_text[:MAX_PAGE_CHARS]
                        ocr_pages.append({"page": page_idx + 1, "text": clipped})
                        page_result = self.llm_service.request_toc_from_text([ocr_pages[-1]]) if self.llm_service else []
                        if page_result:
                            candidates.extend(page_result)
                        page_processed = True

                # Tier 2 / Tier 3 需要位图
                pix = None
                if not page_processed and (("vision" in self.strategies) or ("local_ocr" in self.strategies)):
                    pix = page.get_pixmap(dpi=engine.processing_dpi, alpha=False)

                # Tier 2: 图片图传
                if (not page_processed) and ("vision" in self.strategies) and vision_supported and pix is not None:
                    img_bytes = pix.tobytes("png")
                    try:
                        batch_result = self.llm_service.request_toc_from_images([{ "page": page_idx + 1, "image": img_bytes }]) if self.llm_service else None
                        if batch_result:
                            candidates.extend(batch_result)
                        page_processed = True
                        # 一旦成功，我们就认为确切支持视觉
                    except Exception as e:
                        vision_supported = False
                        last_vision_error = str(e)
                        self.progress.emit(f"视觉API调用失败({str(e)})，尝试回退本地OCR...")

                # Tier 3: 本地 OCR
                if (not page_processed) and ("local_ocr" in self.strategies) and pix is not None:
                    try:
                        runner = get_ocr_runner()
                    except Exception as fallback_e:
                        if not vision_supported and last_vision_error:
                            import urllib.error
                            # 细分错误类型，避免将超时等网络错误误报为"不支持图片分析"
                            if "time" in last_vision_error.lower() or "network" in last_vision_error.lower() or "read operation" in last_vision_error.lower():
                                raise RuntimeError(f"视觉API调用失败(网络超时或异常: {last_vision_error})，且环境无法回退到本地OCR({str(fallback_e)})")
                            else:
                                raise RuntimeError(f"视觉API处理失败(可能模型不支持图片分析: {last_vision_error})，且环境无法回退到本地OCR({str(fallback_e)})")
                        else:
                            raise fallback_e

                    img_arr = _pixmap_to_array(engine, pix)
                    result, _ = runner(img_arr)
                    raw_lines = []
                    if result:
                        for line in result:
                            _, text, _ = line
                            raw_lines.append(str(text))
                    raw_text = "\n".join(raw_lines)
                    if raw_text:
                        clipped = raw_text[:MAX_PAGE_CHARS]
                        ocr_pages.append({"page": page_idx + 1, "text": clipped})
                        page_result = self.llm_service.request_toc_from_text([ocr_pages[-1]]) if self.llm_service else []
                        if page_result:
                            candidates.extend(page_result)

            if ocr_pages and (self._should_fallback_to_regex(candidates, pages)):
                regex_candidates = self._parse_toc_by_regex(ocr_pages)
                if regex_candidates:
                    candidates = regex_candidates

            candidates = self._assign_levels_from_candidates(candidates)
            candidates = self._normalize_order_and_levels(candidates)
            if candidates:
                service = TocToolchainService()
                postprocessed = service.postprocess_toc_draft_result(
                    {
                        "ok": True,
                        "converted_toc": candidates,
                        "page_count": len(doc),
                        "confidence": 0.75,
                    },
                    self.page_range_str,
                )
                checked_candidates = postprocessed.get("converted_toc", [])
                if isinstance(checked_candidates, list) and checked_candidates:
                    candidates = checked_candidates

            doc.close()
            self.finished.emit(candidates)
        except Exception as exc:
            self.error.emit(str(exc))

    def _parse_page_range(self, range_str, total_pages):
        pages = set()
        parts = range_str.split(',')
        for part in parts:
            part = part.strip()
            if '-' in part:
                try:
                    start, end = map(int, part.split('-'))
                    for p in range(start, end + 1):
                        if 1 <= p <= total_pages:
                            pages.add(p - 1)
                except Exception:
                    pass
            else:
                try:
                    p = int(part)
                    if 1 <= p <= total_pages:
                        pages.add(p - 1)
                except Exception:
                    pass
        return sorted(list(pages))

    def _assign_levels_from_candidates(self, candidates):
        if not candidates:
            return []

        # 如果已有 level 字段则清洗并返回
        has_level = any('level' in c for c in candidates)
        cleaned = []
        if has_level:
            for c in candidates:
                level_val = c.get('level', 1)
                try:
                    level_int = max(1, int(level_val))
                except Exception:
                    level_int = 1
                cleaned.append({
                    'title': c.get('title', ''),
                    'page': int(c.get('page', 1) or 1),
                    'level': level_int
                })
            return cleaned

        # 基于编号格式的简易层级推断，如 1.2.3 -> level 3
        for c in candidates:
            title = str(c.get('title', '')).strip()
            page_val = c.get('page', 1)
            try:
                page_int = int(page_val)
            except Exception:
                page_int = 1

            level = 1
            import re
            m = re.match(r'^(\d+(?:\.\d+)+)', title)
            if m:
                level = max(1, len(m.group(1).split('.')))
            cleaned.append({
                'title': title,
                'page': page_int,
                'level': level
            })

        return cleaned

    def _normalize_order_and_levels(self, candidates):
        if not candidates:
            return []

        # 1) 去重
        uniq = []
        seen = set()
        for c in candidates:
            key = (c.get('title', '').strip(), int(c.get('page', 0) or 0))
            if key in seen:
                continue
            seen.add(key)
            uniq.append(c)

        # 2) 检测页码是否升序；如存在乱序则按页码升序重新排列
        is_monotone = True
        last_page = -1
        for c in uniq:
            try:
                page_val = int(c.get('page', 0) or 0)
            except Exception:
                page_val = 0
            if page_val < last_page:
                is_monotone = False
                break
            last_page = page_val

        ordered = uniq if is_monotone else sorted(uniq, key=lambda x: int(x.get('page', 0) or 0))

        # 3) 修正层级：若数字前缀与父级不匹配，则降为一级；并保证层级不跳级
        cleaned = []
        stack = []  # 元素: (level, prefix)
        num_pattern = re.compile(r"(\d+(?:\.\d+)*)")

        for c in ordered:
            title = str(c.get('title', '')).strip()
            try:
                page_val = int(c.get('page', 1) or 1)
            except Exception:
                page_val = 1
            level = max(1, int(c.get('level', 1) or 1))

            # 保证层级不跳级（最多比当前栈顶高1）
            if stack:
                level = min(level, stack[-1][0] + 1)
            else:
                level = 1

            m = num_pattern.search(title)
            prefix = m.group(1) if m else ""

            # 校验父子编号匹配
            if level > 1 and stack:
                parent_prefix = stack[-1][1]
                if parent_prefix and prefix and not prefix.startswith(parent_prefix + "."):
                    level = 1  # 文不对题，重置为一级

            # 更新层级栈
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, prefix))

            cleaned.append({
                'title': title,
                'page': page_val,
                'level': level
            })

        return cleaned

    def _should_fallback_to_regex(self, candidates, page_indices):
        if not candidates:
            return True
        try:
            max_dir_page = max([p + 1 for p in page_indices]) if page_indices else 0
        except Exception:
            max_dir_page = 0
        try:
            max_candidate_page = max([int(c.get('page', 0) or 0) for c in candidates])
        except Exception:
            max_candidate_page = 0
        # 若全部页码都在目录页范围内，认为被限制了
        return max_dir_page > 0 and max_candidate_page <= max_dir_page

    def _parse_toc_by_regex(self, ocr_pages):
        candidates = []
        for item in ocr_pages:
            text = str(item.get('text', ''))
            for line in text.splitlines():
                m = re.search(r'^(.*?)[\. …\-_—\s]+(\d+)$', line.strip())
                if m:
                    title = m.group(1).strip()
                    try:
                        page_num = int(m.group(2))
                    except Exception:
                        continue
                    if title and page_num > 0:
                        candidates.append({'title': title, 'page': page_num})
        return candidates
