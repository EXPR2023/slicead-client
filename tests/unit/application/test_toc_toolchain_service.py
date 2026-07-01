from slicead.application.toc.toc_toolchain_service import TocToolchainService
from slicead.application.toc.toc_worker import TocLlmPlannerWorker, TocToolchainWorker


class FakeTocCorrectionLlm:
    def correct_toc_draft(self, toc_json, *, page_range="", metadata=None):
        return {
            "corrected_toc": [
                {"title": "目录", "page": 1, "level": 1},
                {"title": "1 Introduction Revised", "page": 3, "level": 1},
                {"title": "1.1 Background", "page": 4, "level": 2},
            ],
            "changes": [
                {
                    "type": "title",
                    "before": {"title": "1 Introduction"},
                    "after": {"title": "1 Introduction Revised"},
                    "reason": "补全 OCR 缺失词",
                },
                {"type": "level", "before": {"level": 1}, "after": {"level": 2}, "reason": "编号显示为二级"},
            ],
            "review": {"summary": "已修正标题与层级", "changed_count": 2, "confidence": 0.9},
            "warnings": ["层级已校验"],
            "confidence": 0.9,
        }


class FakeTocPlannerLlm:
    _tool_result_store_lock = None

    def __init__(self, store_state=None):
        self._tool_result_store_states = {}
        if isinstance(store_state, dict):
            self._tool_result_store_states["book:demo"] = store_state

    def prepare_conversation_context(self, _messages, payload, pending_user_text=""):
        payload = dict(payload)
        payload["prepared"] = True
        payload["pending_user_text"] = pending_user_text
        return payload

    def build_system_prompt(self, _selected_text, _context_payload):
        return "system prompt"

    def _resolve_tool_result_store_key(self, _filepath=None, _context_payload=None):
        return "book:demo"


def test_toc_toolchain_infers_entries_with_single_space_page_suffix():
    service = TocToolchainService()

    result = service.infer_entries(
        [
            {"text": "1 Introduction 3", "source_page": 1, "x0": 72, "y0": 100},
            {"text": "1.1 Background 4", "source_page": 1, "x0": 96, "y0": 120},
            {"text": "Appendix A: Data 21", "source_page": 2, "x0": 72, "y0": 140},
        ]
    )

    entries = result["entries"]
    assert [item["title"] for item in entries] == [
        "1 Introduction",
        "1.1 Background",
        "Appendix A: Data",
    ]
    assert [item["printed_page"] for item in entries] == [3, 4, 21]
    assert entries[1]["level"] == 2


def test_toc_toolchain_build_draft_reads_single_space_toc_lines_from_pdf(pdf_factory):
    pdf_path = pdf_factory(
        "single-space-toc.pdf",
        [
            "Contents\n1 Introduction 1\n1.1 Background 2\n2 Methods 3",
            "",
            "1 Introduction\nBody",
            "1.1 Background\nBody",
            "2 Methods\nBody",
        ],
    )
    service = TocToolchainService()

    result = service.build_toc_draft(str(pdf_path), "1")

    titles = [item["title"] for item in result.get("entries", [])]
    assert result["ok"] is True
    assert titles[:3] == ["1 Introduction", "1.1 Background", "2 Methods"]
    converted = result.get("converted_toc")
    assert converted
    assert converted[0]["title"] == "目录"
    assert converted[0]["page"] == 1
    assert [item["page"] for item in converted[1:4]] == [3, 4, 5]


def test_toc_toolchain_infers_compound_parenthesized_chinese_toc_text():
    service = TocToolchainService()

    result = service.infer_entries(
        [
            {
                "text": "[第 5 页] DH49.1/ 目录 再版序言….（1) 自序.· (14 ). 第一篇论所谓官僚政治* （19) 第二篇官僚政治在世界各国*· （28)",
                "source_page": 5,
                "page": 5,
                "x0": 0,
                "y0": 0,
            }
        ]
    )

    entries = result["entries"]
    assert [item["title"] for item in entries[:4]] == [
        "再版序言",
        "自序",
        "第一篇论所谓官僚政治",
        "第二篇官僚政治在世界各国",
    ]
    assert [item["printed_page"] for item in entries[:4]] == [1, 14, 19, 28]


def test_toc_toolchain_postprocess_marks_first_content_inside_toc_range_low_confidence():
    service = TocToolchainService()

    result = service.postprocess_toc_draft_result(
        {
            "ok": True,
            "converted_toc": [
                {"title": "1 Introduction", "page": 3, "level": 1, "page_confidence": 0.8},
                {"title": "2 Methods", "page": 8, "level": 1, "page_confidence": 0.8},
            ],
            "confidence": 0.82,
            "page_count": 12,
            "warnings": [],
        },
        "1-5",
    )

    converted = result["converted_toc"]
    assert converted[0]["title"] == "目录"
    assert converted[0]["page"] == 1
    assert converted[1]["page_confidence"] <= 0.25
    assert result["confidence"] <= 0.35
    assert any("第一条章节页码仍落在目录页范围内" in item for item in result["warnings"])


def test_toc_toolchain_worker_applies_llm_full_json_correction_when_available():
    service = TocToolchainService()
    worker = TocToolchainWorker("demo.pdf", "1", llm_service=FakeTocCorrectionLlm())
    reviews = []
    worker.correction_review.connect(reviews.append)

    checked = worker._correct_candidates_with_llm(
        service,
        [
            {"title": "1 Introduction", "page": 3, "level": 1},
            {"title": "1.1 Background", "page": 4, "level": 1},
        ],
        {
            "converted_toc": [
                {"title": "1 Introduction", "page": 3, "level": 1},
                {"title": "1.1 Background", "page": 4, "level": 1},
            ],
            "page_count": 8,
        },
        lambda _message: None,
    )

    assert [item["title"] for item in checked[:3]] == ["目录", "1 Introduction Revised", "1.1 Background"]
    assert checked[2]["level"] == 2
    assert reviews
    assert reviews[0]["summary"] == "已修正标题与层级"
    assert reviews[0]["changed_count"] == 2


def test_toc_llm_planner_worker_marks_preview_only_context():
    worker = TocLlmPlannerWorker("demo.pdf", "1-3", llm_service=FakeTocPlannerLlm())

    payload = worker._build_context_payload("生成目录")

    assert payload["filepath"] == "demo.pdf"
    assert payload["toc_page_range"] == "1-3"
    assert payload["toc_editor_preview_only"] is True
    assert payload["_toc_editor_preview_only"] is True
    assert payload["prepared"] is True


def test_toc_llm_planner_worker_extracts_toc_candidates_from_json_and_actions():
    worker = TocLlmPlannerWorker("demo.pdf", "1-3", llm_service=FakeTocPlannerLlm())

    rows, review = worker._extract_candidates_from_text(
        '{"toc_candidates":[{"level":1,"title":"目录","page":1},'
        '{"level":2,"title":"第一节","page":"5"}],'
        '"review":{"summary":"ok","confidence":0.8}}'
    )

    assert [item["title"] for item in rows] == ["目录", "第一节"]
    assert rows[1]["level"] == 2
    assert rows[1]["page"] == 5
    assert review["summary"] == "ok"

    action_rows = worker._extract_candidates_from_actions(
        [
            {
                "type": "open_toc_editor_preview",
                "toc_candidates": [{"level": 1, "title": "第二章", "page": 9}],
            }
        ]
    )

    assert action_rows == [{"level": 1, "title": "第二章", "page": 9}]


def test_toc_llm_planner_worker_falls_back_to_recent_read_page_text():
    store_state = {
        "order": ["tool_result:1:read_page_text"],
        "cache": {
            "tool_result:1:read_page_text": {
                "tool": "read_page_text",
                "content": "[第 5 页] 目录 再版序言….（1) 自序.· (14 ). 第一篇论所谓官僚政治* （19)",
            }
        },
    }
    worker = TocLlmPlannerWorker("demo.pdf", "5-6", llm_service=FakeTocPlannerLlm(store_state))

    rows, review = worker._extract_candidates_from_recent_tool_results({"filepath": "demo.pdf"})

    content_titles = [item["title"] for item in rows if item.get("title") != "目录"]
    assert content_titles[:3] == ["再版序言", "自序", "第一篇论所谓官僚政治"]
    assert review["summary"]
