import csv
import os
from datetime import datetime, timezone
from typing import Any


class AnkiReviewImportServiceError(RuntimeError):
    pass


class AnkiReviewImportService:
    REQUIRED_HEADERS = ("Source", "Result", "ReviewedAt")
    RESULT_EVENT_ALIASES = {
        "wrong": "wrong",
        "again": "wrong",
        "fail": "wrong",
        "forgot": "wrong",
        "0": "wrong",
        "stuck": "stuck",
        "hard": "stuck",
        "difficult": "stuck",
        "1": "stuck",
        "correct": "correct",
        "good": "correct",
        "easy": "correct",
        "pass": "correct",
        "2": "correct",
        "3": "correct",
    }

    def _normalize_path(self, csv_path: str) -> str:
        clean = os.path.normpath(os.path.expanduser(str(csv_path or "").strip()))
        if not clean:
            raise AnkiReviewImportServiceError("复习结果 CSV 路径为空")
        if not clean.lower().endswith(".csv"):
            raise AnkiReviewImportServiceError("复习结果导入路径必须是 .csv 文件")
        return clean

    def _parse_source(self, raw_source: Any, row_number: int) -> dict[str, str]:
        source = str(raw_source or "").strip()
        if not source:
            raise AnkiReviewImportServiceError(f"第 {row_number} 行缺少 Source")

        parts = source.split(":")
        if len(parts) != 4 or parts[0] != "book":
            raise AnkiReviewImportServiceError(
                f"第 {row_number} 行 Source 无法识别，需为 book:<book_id>:concept:<concept_id> 或 book:<book_id>:question:<question_id>"
            )

        _, book_id, target_kind, target_id = parts
        clean_book_id = str(book_id or "").strip()
        clean_target_kind = str(target_kind or "").strip().lower()
        clean_target_id = str(target_id or "").strip()
        if not clean_book_id or clean_target_kind not in {"concept", "question"} or not clean_target_id:
            raise AnkiReviewImportServiceError(
                f"第 {row_number} 行 Source 无法识别，需为 book:<book_id>:concept:<concept_id> 或 book:<book_id>:question:<question_id>"
            )
        return {
            "source": source,
            "book_id": clean_book_id,
            "target_kind": clean_target_kind,
            "target_id": clean_target_id,
        }

    def _normalize_result(self, raw_result: Any, row_number: int) -> tuple[str, str]:
        result_text = str(raw_result or "").strip()
        result_key = result_text.lower()
        event = self.RESULT_EVENT_ALIASES.get(result_key)
        if not event:
            raise AnkiReviewImportServiceError(
                f"第 {row_number} 行 Result 无法识别: {result_text or '<empty>'}"
            )
        return event, result_text

    def _parse_reviewed_at(self, raw_value: Any, row_number: int) -> float:
        text = str(raw_value or "").strip()
        if not text:
            raise AnkiReviewImportServiceError(f"第 {row_number} 行缺少 ReviewedAt")

        try:
            return float(text)
        except Exception:
            pass

        normalized = text.replace("Z", "+00:00") if text.endswith("Z") else text
        dt: datetime | None = None
        for candidate in (normalized, normalized.replace(" ", "T", 1)):
            try:
                dt = datetime.fromisoformat(candidate)
                break
            except ValueError:
                continue
        if dt is None:
            raise AnkiReviewImportServiceError(f"第 {row_number} 行 ReviewedAt 无法解析: {text}")
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()

    def _normalize_row(self, row: dict[str, Any], row_number: int) -> dict[str, Any]:
        source_payload = self._parse_source(row.get("Source", ""), row_number)
        event, raw_result = self._normalize_result(row.get("Result", ""), row_number)
        reviewed_at = self._parse_reviewed_at(row.get("ReviewedAt", ""), row_number)
        return {
            **source_payload,
            "event": event,
            "result": raw_result,
            "reviewed_at": reviewed_at,
            "row_number": row_number,
        }

    def parse_csv(self, csv_path: str) -> dict[str, Any]:
        path = self._normalize_path(csv_path)
        if not os.path.exists(path):
            raise AnkiReviewImportServiceError("复习结果 CSV 不存在")

        try:
            with open(path, "r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                fieldnames = list(reader.fieldnames or [])
                missing_headers = [header for header in self.REQUIRED_HEADERS if header not in fieldnames]
                if missing_headers:
                    raise AnkiReviewImportServiceError(
                        f"复习结果 CSV 缺少必要列: {', '.join(missing_headers)}"
                    )

                records: list[dict[str, Any]] = []
                source_counts: dict[str, int] = {}
                for row_number, row in enumerate(reader, start=2):
                    if not isinstance(row, dict):
                        continue
                    record = self._normalize_row(row, row_number)
                    records.append(record)
                    source_key = str(record.get("source", "") or "")
                    source_counts[source_key] = source_counts.get(source_key, 0) + 1
        except AnkiReviewImportServiceError:
            raise
        except Exception as exc:
            raise AnkiReviewImportServiceError(f"读取复习结果 CSV 失败: {exc}")

        duplicate_count = sum(max(0, count - 1) for count in source_counts.values())
        return {
            "ok": True,
            "path": path,
            "row_count": len(records),
            "duplicate_count": duplicate_count,
            "records": records,
            "message": f"已解析 {len(records)} 条复习结果",
        }