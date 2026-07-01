import csv

import pytest

from slicead.infrastructure.anki_review_import_service import (
    AnkiReviewImportService,
    AnkiReviewImportServiceError,
)


def _write_rows(path, rows, header=("Source", "Result", "ReviewedAt")):
    with open(path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(header))
        writer.writeheader()
        writer.writerows(rows)


def test_parse_review_csv_returns_normalized_records(tmp_path):
    service = AnkiReviewImportService()
    csv_path = tmp_path / "review_results.csv"
    _write_rows(
        csv_path,
        [
            {
                "Source": "book:book-1:concept:concept-1",
                "Result": "hard",
                "ReviewedAt": "2026-05-08T10:30:00Z",
            },
            {
                "Source": "book:book-1:question:question-9",
                "Result": "good",
                "ReviewedAt": "2026-05-08 10:35:00+00:00",
            },
        ],
    )

    payload = service.parse_csv(str(csv_path))

    assert payload["ok"] is True
    assert payload["row_count"] == 2
    assert payload["duplicate_count"] == 0
    assert payload["records"][0]["event"] == "stuck"
    assert payload["records"][1]["event"] == "correct"
    assert payload["records"][0]["target_kind"] == "concept"
    assert payload["records"][1]["target_kind"] == "question"


def test_parse_review_csv_rejects_missing_required_headers(tmp_path):
    service = AnkiReviewImportService()
    csv_path = tmp_path / "review_results.csv"
    _write_rows(
        csv_path,
        [{"Source": "book:book-1:concept:concept-1", "Result": "wrong"}],
        header=("Source", "Result"),
    )

    with pytest.raises(AnkiReviewImportServiceError, match="缺少必要列"):
        service.parse_csv(str(csv_path))


def test_parse_review_csv_rejects_unknown_source(tmp_path):
    service = AnkiReviewImportService()
    csv_path = tmp_path / "review_results.csv"
    _write_rows(
        csv_path,
        [{"Source": "bad-source", "Result": "wrong", "ReviewedAt": "2026-05-08T10:30:00Z"}],
    )

    with pytest.raises(AnkiReviewImportServiceError, match="Source 无法识别"):
        service.parse_csv(str(csv_path))


def test_parse_review_csv_keeps_duplicate_records_and_reports_count(tmp_path):
    service = AnkiReviewImportService()
    csv_path = tmp_path / "review_results.csv"
    rows = [
        {
            "Source": "book:book-1:concept:concept-1",
            "Result": "wrong",
            "ReviewedAt": "2026-05-08T10:30:00Z",
        },
        {
            "Source": "book:book-1:concept:concept-1",
            "Result": "good",
            "ReviewedAt": "2026-05-08T10:45:00Z",
        },
    ]
    _write_rows(csv_path, rows)

    payload = service.parse_csv(str(csv_path))

    assert payload["row_count"] == 2
    assert payload["duplicate_count"] == 1
    assert [item["event"] for item in payload["records"]] == ["wrong", "correct"]