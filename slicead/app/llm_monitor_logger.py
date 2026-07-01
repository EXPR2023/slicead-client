import json
import os
import threading
import time
from typing import Any


class LlmMonitorLogger:
    """Append-only JSONL logger for LLM thinking and tool-call monitoring."""

    MAX_TEXT_CHARS = 4000
    MAX_LIST_ITEMS = 100
    MAX_DICT_ITEMS = 120
    MAX_DEPTH = 6

    def __init__(self, log_path: str = ""):
        self._lock = threading.Lock()
        self._disabled = False
        self._log_path = self._resolve_log_path(log_path)

    @property
    def log_path(self) -> str:
        return self._log_path

    def get_log_path(self) -> str:
        return self._log_path

    def _resolve_log_path(self, explicit_path: str) -> str:
        env_path = str(os.environ.get("SLICEAD_LLM_MONITOR_LOG", "") or "").strip()
        raw_path = str(explicit_path or env_path or "").strip()
        if not raw_path:
            project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
            raw_path = os.path.join(project_root, "logs", "llm_monitor.jsonl")

        expanded = os.path.expanduser(raw_path)
        if not os.path.isabs(expanded):
            project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
            expanded = os.path.join(project_root, expanded)
        return os.path.normpath(expanded)

    def write_event(self, event_type: str, payload: dict[str, Any] | None = None):
        if self._disabled:
            return

        safe_payload = self._sanitize_value(payload if isinstance(payload, dict) else {})
        event = {
            "ts": float(time.time()),
            "event": self._sanitize_text(str(event_type or "unknown")),
            "payload": safe_payload,
        }

        try:
            line = json.dumps(event, ensure_ascii=False)
        except Exception:
            line = json.dumps(
                {
                    "ts": float(time.time()),
                    "event": "serialize_error",
                    "payload": {"fallback_event": str(event_type or "unknown")},
                },
                ensure_ascii=False,
            )

        try:
            log_dir = os.path.dirname(self._log_path)
            if log_dir:
                os.makedirs(log_dir, exist_ok=True)
            with self._lock:
                with open(self._log_path, "a", encoding="utf-8") as handle:
                    if event_type == "request_started":
                        handle.write("\n")
                    handle.write(line + "\n")
        except Exception:
            # Disable further writes to avoid repeated IO exceptions on hot paths.
            self._disabled = True

    def write_metric(self, metric_name: str, payload: dict[str, Any] | None = None):
        safe_payload = dict(payload) if isinstance(payload, dict) else {}
        safe_payload["metric"] = self._sanitize_text(str(metric_name or "unknown"))
        self.write_event("llm_metric", safe_payload)

    def _sanitize_text(self, text: str) -> str:
        # Replace surrogate or non-UTF-8-compatible chars to keep JSONL append robust.
        return str(text or "").encode("utf-8", errors="replace").decode("utf-8", errors="replace")

    def _sanitize_value(self, value: Any, depth: int = 0):
        if depth > self.MAX_DEPTH:
            return "[truncated]"
        if isinstance(value, dict):
            normalized: dict[str, Any] = {}
            for key, item in list(value.items())[: self.MAX_DICT_ITEMS]:
                normalized[self._sanitize_text(str(key))] = self._sanitize_value(item, depth + 1)
            omitted = max(0, len(value) - len(normalized))
            if omitted:
                normalized["_fields_omitted"] = omitted
            return normalized
        if isinstance(value, list):
            items = [self._sanitize_value(item, depth + 1) for item in value[: self.MAX_LIST_ITEMS]]
            omitted = max(0, len(value) - len(items))
            if omitted:
                items.append({"_items_omitted": omitted})
            return items
        if isinstance(value, tuple):
            items = [self._sanitize_value(item, depth + 1) for item in list(value)[: self.MAX_LIST_ITEMS]]
            omitted = max(0, len(value) - len(items))
            if omitted:
                items.append({"_items_omitted": omitted})
            return items
        if isinstance(value, str):
            text = self._sanitize_text(value)
            if len(text) > self.MAX_TEXT_CHARS:
                return text[: max(0, self.MAX_TEXT_CHARS - 3)].rstrip() + "..."
            return text
        return value
