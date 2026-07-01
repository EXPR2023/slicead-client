import json
import os
import threading
import time
from typing import Any, cast

import pytest

from slicead.app.llm_monitor_logger import LlmMonitorLogger
import slicead.application.llm.llm_service as llm_service_module
from slicead.application.llm.llm_service import LlmExecutionRecord, LlmModelsCache, LlmPlanStep, LlmPlanSubtask, LlmService, LlmTaskPlan, ResolvedLlmChannel
from slicead.application.agent.tool_runtime import ToolResultStore
from slicead.data.library_repository import LibraryRepository
from slicead.domain.models import ExamProfile, LlmSettings
from slicead.infrastructure.pdf_service import PdfService


def _as_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return default
        try:
            return int(text)
        except ValueError:
            return default
    return default


class FakeRepository:
    def __init__(self, data_path: str, llm_settings: LlmSettings | None = None, history: list[str] | None = None):
        self.data_path = data_path
        self._llm_settings = llm_settings or LlmSettings()
        self._history = list(history or [])
        self._active_global_skills: list[dict] = []
        self.recorded_global_skill_use: list[str] = []
        self.saved_global_skill_candidates: list[dict] = []
        self._book_id_by_path: dict[str, str] = {}
        self._path_by_book_id: dict[str, str] = {}

    def get_llm_settings(self) -> LlmSettings:
        return self._llm_settings

    def get_llm_question_history(self):
        return list(self._history)

    def append_llm_question_history(self, question: str, max_items: int = 50):
        self._history.append(str(question))
        if len(self._history) > int(max_items):
            self._history = self._history[-int(max_items):]

    def clear_llm_question_history(self):
        self._history = []

    def get_active_global_skills(self, max_items: int = 5):
        return [dict(item) for item in self._active_global_skills[: max(1, int(max_items or 5))]]

    def record_global_skill_use(self, skill_ids: list[str]):
        self.recorded_global_skill_use.extend(str(item) for item in skill_ids if str(item).strip())

    def upsert_global_skill_candidates(self, candidates: list[dict]):
        self.saved_global_skill_candidates.extend(dict(item) for item in candidates if isinstance(item, dict))
        return [dict(item) for item in candidates if isinstance(item, dict)]

    def filepath_to_book_id(self, filepath: str):
        clean_path = str(filepath or "").strip()
        if not clean_path:
            return None
        book_id = self._book_id_by_path.get(clean_path)
        if book_id:
            return book_id
        book_id = f"book-{len(self._book_id_by_path) + 1}"
        self._book_id_by_path[clean_path] = book_id
        self._path_by_book_id[book_id] = clean_path
        return book_id

    def book_id_to_filepath(self, book_id: str):
        return self._path_by_book_id.get(str(book_id or "").strip())

    def save(self):
        return None


class FakeVectorIndexService:
    def __init__(self):
        self.calls = []

    def retrieve_candidates(self, query: str, current_filepath: str, top_k=None, agent_id=None, **kwargs):
        self.calls.append(
            {
                "query": query,
                "current_filepath": current_filepath,
                "top_k": top_k,
                "agent_id": agent_id,
                **dict(kwargs),
            }
        )
        rows = [
            {
                "candidate_id": "rag-book-1-3",
                "text": "vector passage",
                "book_id": "book-1",
                "filepath": current_filepath,
                "book_title": "demo.pdf",
                "page": 7,
                "chunk_index": 3,
                "embedding_model": "embed-demo",
                "distance": 0.12,
                "source_type": "rag",
            }
        ]
        if kwargs.get("return_status"):
            return {"ok": True, "status": "ok", "query": query, "scope": kwargs.get("scope", "related_books"), "count": len(rows), "candidates": rows, "errors": []}
        return rows


class FakeFailingVectorIndexService:
    def __init__(self):
        self.calls = []

    def retrieve_candidates(self, query: str, current_filepath: str, top_k=None, agent_id=None, **kwargs):
        self.calls.append(
            {
                "query": query,
                "current_filepath": current_filepath,
                "top_k": top_k,
                "agent_id": agent_id,
                **dict(kwargs),
            }
        )
        if kwargs.get("return_status"):
            return {
                "ok": False,
                "status": "embedding_error",
                "message": "embedding request failed: Network request failed after 4 attempt(s)",
                "query": query,
                "scope": kwargs.get("scope", "related_books"),
                "count": 0,
                "candidates": [],
                "errors": [{"reason": "network"}],
            }
        return []


class FakeVocabularyAnkiGateway:
    def __init__(self):
        self.created_decks = []
        self.added_notes = []
        self.added_fields = []
        self.models = {"Basic": ["Front", "Back"]}
        self.find_card_queries = []

    def fetch_review_snapshot(self, max_items: int = 20):
        return {"ok": True, "summary": {}}

    def create_deck(self, deck_name: str):
        self.created_decks.append(deck_name)
        return {"ok": True, "deck": deck_name}

    def rename_deck(self, old_name: str, new_name: str):
        return {"ok": True}

    def move_cards(self, card_ids: list[int], target_deck: str):
        return {"ok": True}

    def deck_names(self):
        return ["Default"]

    def model_names(self):
        return list(self.models.keys())

    def model_field_names(self, model_name: str):
        return list(self.models.get(model_name, []))

    def add_model_field(self, model_name: str, field_name: str, index: int | None = None):
        self.added_fields.append((model_name, field_name, index))
        self.models.setdefault(model_name, []).append(field_name)
        return {"ok": True, "model": model_name, "field": field_name, "index": index}

    def create_model(self, model_name: str, fields: list[str], card_templates: list[dict[str, str]], *, css: str = ""):
        _ = card_templates
        _ = css
        self.models[model_name] = list(fields)
        return {"ok": True, "model": model_name}

    def add_notes(self, notes):
        self.added_notes.extend(notes)
        return {"ok": True, "note_ids": [1000 + i for i in range(len(notes))], "raw_result": [1000 + i for i in range(len(notes))]}

    def find_notes(self, query: str):
        _ = query
        return []

    def find_cards(self, query: str):
        self.find_card_queries.append(query)
        return [201, 202, 203]

    def notes_info(self, note_ids: list[int]):
        return [{"noteId": note_id, "cards": [note_id + 10000]} for note_id in note_ids]

    def cards_info(self, card_ids: list[int]):
        rows = []
        for index, card_id in enumerate(card_ids):
            rows.append(
                {
                    "cardId": card_id,
                    "note": card_id + 1000,
                    "deckName": "Default",
                    "modelName": "Basic",
                    "card": "Card 1",
                    "fields": {
                        "Front": {"value": f"<b>Question {card_id}</b>", "order": 0},
                        "Back": {"value": f"Answer {card_id}<br>Line 2", "order": 1},
                    },
                    "question": f"<div>Question {card_id}</div>",
                    "answer": f"<div>Answer {card_id}</div>",
                    "tags": ["slicead"],
                    "queue": [0, 1, 2][index % 3],
                    "reps": index + 1,
                    "lapses": index,
                    "interval": 7 + index,
                }
            )
        return rows

    def deck_stats(self, deck_names: list[str]):
        return {
            str(index): {
                "deck_id": index,
                "name": deck_name,
                "new_count": 1,
                "learn_count": 1,
                "review_count": 1,
                "total_in_deck": 3,
            }
            for index, deck_name in enumerate(deck_names, start=1)
        }

    def open_browser(self, query: str):
        return {"ok": True, "query": query}


class FakeMonitorLogger:
    def __init__(self):
        self.events = []

    def write_event(self, event_type: str, payload: dict | None = None):
        self.events.append((str(event_type), dict(payload or {})))


def test_llm_models_cache_set_get_and_invalidate(tmp_path):
    cache = LlmModelsCache(str(tmp_path))

    cache.set("openai", ["gpt-4.1", "gpt-4.1", "", "gpt-4.1-mini"], ttl_seconds=3600)

    assert cache.get("openai") == ["gpt-4.1", "gpt-4.1-mini"]

    cache.invalidate("openai")
    assert cache.get("openai") is None


def test_import_vocabulary_words_to_anki_creates_target_deck(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))
    gateway = FakeVocabularyAnkiGateway()
    service.anki_gateway = gateway
    execution_context = {
        "filepath": "demo.pdf",
        "context_payload": {"current_book_id": "book-1"},
    }

    raw = service._handle_tool_import_vocabulary_words_to_anki(
        {
            "deck_name": "Slicead::Vocabulary",
            "cards": [
                {"word": "alpha", "term": "alpha", "page": 1, "pages": [1], "context": "alpha beta"},
                {"word": "beta", "term": "beta", "page": 1, "pages": [1], "context": "alpha beta"},
            ],
        },
        execution_context,
        emit_progress=False,
    )
    payload = json.loads(raw)

    assert payload["ok"] is True
    assert payload["deck_name"] == "Slicead::Vocabulary"
    assert payload["exported_count"] == 2
    assert gateway.created_decks == ["Slicead::Vocabulary"]
    assert gateway.added_notes[0]["deckName"] == "Slicead::Vocabulary"
    assert gateway.added_notes[0]["fields"]["Front"] == "alpha"
    assert "Context: alpha beta" in gateway.added_notes[0]["fields"]["Back"]


def test_extract_vocabulary_cards_from_text_returns_structured_cards(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))

    raw = service._handle_tool_extract_vocabulary_cards_from_text(
        {
            "text": "[第 38 页]\n1 immune 免疫的；免除的\n2 filter 过滤器；过滤\n3 avoid 避免，预防",
            "max_cards": 10,
        },
        {"filepath": "demo.pdf"},
        emit_progress=False,
    )
    payload = json.loads(raw)

    assert payload["ok"] is True
    assert payload["card_count"] == 3
    assert [item["word"] for item in payload["cards"]] == ["immune", "filter", "avoid"]
    assert payload["cards"][0]["translation"] == "免疫的；免除的"
    assert payload["cards"][0]["page"] == 38


def test_extract_vocabulary_cards_from_text_does_not_parse_page_header_as_json(tmp_path, monkeypatch):
    service = LlmService(FakeRepository(str(tmp_path)))
    original_loads = json.loads

    def _fail_json_loads(_text):
        raise AssertionError("plain page text should not be passed to json.loads")

    monkeypatch.setattr(llm_service_module.json, "loads", _fail_json_loads)

    raw = service._handle_tool_extract_vocabulary_cards_from_text(
        {
            "text": "[第 38 页]\n1 immune 免疫的；免除的",
            "max_cards": 10,
        },
        {"filepath": "demo.pdf"},
        emit_progress=False,
    )
    payload = original_loads(raw)

    assert payload["ok"] is True
    assert payload["cards"][0]["word"] == "immune"


def test_extract_vocabulary_cards_from_text_reads_cached_source_ref(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))
    execution_context = {"filepath": "demo.pdf"}
    result_ref = service.tool_runtime._store_raw_tool_result(
        execution_context,
        "read_page_text",
        {"page_number": "38"},
        "[第 38 页]\n1 robust 强壮的；稳固的",
        source="test",
    )

    raw = service._handle_tool_extract_vocabulary_cards_from_text(
        {"source_ref": result_ref},
        execution_context,
        emit_progress=False,
    )
    payload = json.loads(raw)

    assert payload["ok"] is True
    assert payload["cards"][0]["word"] == "robust"
    assert payload["cards"][0]["source_ref"] == result_ref


def test_extract_vocabulary_cards_from_text_rereads_page_range_source_ref(tmp_path, monkeypatch):
    service = LlmService(FakeRepository(str(tmp_path)))

    class _PdfServiceStub:
        @staticmethod
        def get_page_text(_self, _filepath, page_number, max_length=16000):
            _ = max_length
            display_page = int(page_number) + 1
            letters = "abcdefghijklmnopqrstuvwxyz"
            lines = []
            for index in range(1, 4):
                term_index = (display_page - 5) * 3 + index - 1
                suffix = letters[term_index // len(letters)] + letters[term_index % len(letters)]
                lines.append(f"{index} word{suffix} 词义")
            return "\n".join(lines)

    monkeypatch.setattr(PdfService, "get_page_text", _PdfServiceStub.get_page_text)
    execution_context = {"filepath": "demo.pdf"}
    result_ref = service.tool_runtime._store_raw_tool_result(
        execution_context,
        "read_page_text",
        {"page_number": "5-16"},
        "[第 5 页]\n1 preview 预览",
        source="test",
    )

    raw = service._handle_tool_extract_vocabulary_cards_from_text(
        {"source_ref": result_ref, "max_cards": 100},
        execution_context,
        emit_progress=False,
    )
    payload = json.loads(raw)

    assert payload["ok"] is True
    assert payload["text_chars"] > 200
    assert payload["card_count"] == 36
    assert payload["cards"][0]["word"] == "wordaa"
    assert payload["cards"][-1]["word"] == "wordbj"


def test_planner_chain_extracts_then_imports_vocabulary_cards_with_result_refs(tmp_path, monkeypatch):
    service = LlmService(FakeRepository(str(tmp_path)))
    gateway = FakeVocabularyAnkiGateway()
    service.anki_gateway = gateway

    monkeypatch.setattr(
        PdfService,
        "get_page_text",
        lambda self, filepath, page_number, max_length=4000: "[第 1 页]\n1 immune 免疫的\n2 filter 过滤器",
    )

    execution_context = {
        "filepath": "demo.pdf",
        "context_payload": {"current_book_id": "book-1"},
        "tool_system": service._build_explain_tool_system(has_file=True),
    }
    step = LlmPlanStep(
        id="import_vocab",
        title="extract and import vocabulary",
        subtasks=[
            LlmPlanSubtask(id="read_pages", tool="read_page_text", arguments={"page_number": 1}),
            LlmPlanSubtask(
                id="extract_cards",
                tool="extract_vocabulary_cards_from_text",
                arguments={"source_ref": "$read_pages.result_id", "max_cards": 20},
            ),
            LlmPlanSubtask(
                id="import_cards",
                tool="import_vocabulary_words_to_anki",
                arguments={
                    "deck_name": "Slicead::Vocabulary",
                    "source_ref": "$extract_cards.result_id",
                },
            ),
        ],
    )

    records = service._execute_plan_step(step, execution_context)

    assert [record.tool for record in records] == [
        "read_page_text",
        "extract_vocabulary_cards_from_text",
        "import_vocabulary_words_to_anki",
    ]
    assert all(record.ok for record in records)
    assert records[1].arguments["source_ref"] == records[0].result_ref
    assert records[2].arguments["source_ref"] == records[1].result_ref
    assert len(gateway.added_notes) == 2
    assert gateway.added_notes[0]["fields"]["Front"] == "immune"


def test_read_anki_deck_cards_returns_sanitized_card_content(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))
    gateway = FakeVocabularyAnkiGateway()
    service.anki_gateway = gateway

    raw = service._handle_tool_read_anki_deck_cards(
        {"deck_name": "Default", "query": "tag:slicead", "max_cards": 2},
        {"filepath": "demo.pdf"},
        emit_progress=False,
    )
    payload = json.loads(raw)

    assert payload["ok"] is True
    assert payload["matched_card_count"] == 3
    assert payload["returned_card_count"] == 2
    assert gateway.find_card_queries == ['deck:"Default" tag:slicead']
    assert payload["cards"][0]["card_id"] == 201
    assert payload["cards"][0]["fields"]["Front"] == "Question 201"
    assert payload["cards"][0]["fields"]["Back"] == "Answer 201\nLine 2"
    assert "<" not in payload["cards"][0]["question"]


def test_search_anki_cards_uses_native_anki_query(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))
    gateway = FakeVocabularyAnkiGateway()
    service.anki_gateway = gateway

    raw = service._handle_tool_search_anki_cards(
        {"query": 'deck:"Default" tag:slicead "benefit"', "max_cards": 2},
        {"filepath": "demo.pdf"},
        emit_progress=False,
    )
    payload = json.loads(raw)

    assert payload["ok"] is True
    assert payload["query"] == 'deck:"Default" tag:slicead "benefit"'
    assert payload["matched_card_count"] == 3
    assert payload["returned_card_count"] == 2
    assert gateway.find_card_queries == ['deck:"Default" tag:slicead "benefit"']
    assert payload["cards"][0]["card_id"] == 201
    assert payload["cards"][0]["fields"]["Back"] == "Answer 201\nLine 2"
    assert payload["note_ids"] == [1201, 1202]


def test_get_anki_deck_stats_returns_queue_and_builtin_stats(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))
    gateway = FakeVocabularyAnkiGateway()
    service.anki_gateway = gateway

    raw = service._handle_tool_get_anki_deck_stats(
        {"deck_name": "Default", "max_sample_cards": 3},
        {"filepath": "demo.pdf"},
        emit_progress=False,
    )
    payload = json.loads(raw)

    assert payload["ok"] is True
    assert payload["deck_count"] == 1
    stats = payload["deck_stats"][0]
    assert stats["name"] == "Default"
    assert stats["card_count"] == 3
    assert stats["queue_counts"]["new"] == 1
    assert stats["queue_counts"]["learning"] == 1
    assert stats["queue_counts"]["review"] == 1
    assert stats["review_totals"]["reps"] == 6
    assert stats["builtin_stats"]["total_in_deck"] == 3


def test_tool_runtime_compacts_long_anki_card_results_for_model(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))
    long_back = "definition " * 120
    raw = json.dumps(
        {
            "ok": True,
            "deck_name": "Default",
            "query": 'deck:"Default"',
            "matched_card_count": 45,
            "returned_card_count": 45,
            "max_cards": 100,
            "cards": [
                {
                    "card_id": 1000 + index,
                    "note_id": 2000 + index,
                    "deck_name": "Default",
                    "model_name": "Basic",
                    "fields": {"Front": f"word-{index}", "Back": long_back},
                    "question": f"<div>word-{index}</div>",
                    "answer": long_back,
                    "tags": ["slicead", "vocabulary", "tag-a", "tag-b"],
                    "queue": 0,
                    "due": index,
                    "interval": 0,
                    "reps": 0,
                    "lapses": 0,
                }
                for index in range(45)
            ],
            "message": "ok",
        },
        ensure_ascii=False,
    )

    compacted = service.tool_runtime._compact_tool_result_for_model(service, "read_anki_deck_cards", raw)
    payload = json.loads(compacted)

    assert payload["result_compacted"] is True
    assert payload["cards_returned_to_model"] == 8
    assert payload["cards_omitted_from_model"] == 37
    assert len(payload["cards"][0]["fields"]["Back"]) <= 82
    assert len(payload["cards"][0]["answer"]) <= 82
    assert len(compacted) < len(raw)


def test_tool_runtime_does_not_parse_plain_text_results_as_json(tmp_path, monkeypatch):
    from slicead.application.agent import tool_runtime as tool_runtime_module

    service = LlmService(FakeRepository(str(tmp_path)))
    plain_text = "plain page text " * 700

    def _fail_json_loads(*_args, **_kwargs):
        raise AssertionError("plain text tool results should not be parsed as JSON")

    monkeypatch.setattr(tool_runtime_module.json, "loads", _fail_json_loads)

    compacted = service.tool_runtime._compact_tool_result_for_model(service, "read_page_text", plain_text)

    assert compacted.startswith("plain page text")
    assert "tool_result_truncated" in compacted


def test_tool_runtime_attach_result_ref_recovers_json_with_control_chars(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))
    raw = '{"ok":true,"text":"first line\nsecond line\tindented"}'

    compacted = service.tool_runtime._attach_result_ref_to_model_observation(
        raw,
        "tool_result:1:search_book_text",
        limit=1000,
    )
    payload = json.loads(compacted)

    assert payload["ok"] is True
    assert payload["text"] == "first line\nsecond line\tindented"
    assert payload["result_ref"] == "tool_result:1:search_book_text"
    assert payload["raw_result_available"] is True


def test_tool_runtime_attach_result_ref_falls_back_for_broken_truncated_json(tmp_path):
    from slicead.application.agent import tool_runtime as tool_runtime_module

    service = LlmService(FakeRepository(str(tmp_path)))
    broken = '{"ok":true,"text":"first line\nsecond line'

    original_loads = tool_runtime_module.json.loads

    def _loads_only_complete_json(*args, **kwargs):
        raw = str(args[0] if args else "")
        if raw == broken:
            raise AssertionError("truncated JSON should not be parsed")
        return original_loads(*args, **kwargs)

    tool_runtime_module.json.loads = _loads_only_complete_json
    try:
        compacted = service.tool_runtime._attach_result_ref_to_model_observation(
            broken,
            "tool_result:2:search_book_text",
            limit=120,
        )
    finally:
        tool_runtime_module.json.loads = original_loads

    assert compacted.startswith('{"ok":true')
    assert "[tool_result_ref:tool_result:2:search_book_text]" in compacted


def test_tool_runtime_attach_result_ref_falls_back_for_truncated_json_marker(tmp_path, monkeypatch):
    from slicead.application.agent import tool_runtime as tool_runtime_module

    service = LlmService(FakeRepository(str(tmp_path)))
    broken = '{"ok":true,"items":[{"title":"one"}'
    observation = f"{broken}\n\n[tool_result_truncated: original_chars=4000, kept_chars=1600]"

    def _fail_json_loads(*_args, **_kwargs):
        raise AssertionError("marked truncated JSON should not be parsed")

    monkeypatch.setattr(tool_runtime_module.json, "loads", _fail_json_loads)

    compacted = service.tool_runtime._attach_result_ref_to_model_observation(
        observation,
        "tool_result:3:search_book_text",
        limit=220,
    )

    assert compacted.startswith('{"ok":true')
    assert "tool_result_truncated" in compacted
    assert "[tool_result_ref:tool_result:3:search_book_text]" in compacted


def test_tool_runtime_digest_index_ignores_empty_or_invalid_context_index(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))
    messages = [
        {"role": "system", "content": "normal system prompt"},
        {"role": "tool", "content": "older tool output"},
    ]

    ctx = {"_tool_rolling_digest_message_index": None}
    assert service.tool_runtime._tool_digest_message_index(messages, ctx) is None
    assert "_tool_rolling_digest_message_index" not in ctx

    ctx = {"_tool_rolling_digest_message_index": ""}
    assert service.tool_runtime._tool_digest_message_index(messages, ctx) is None
    assert "_tool_rolling_digest_message_index" not in ctx

    ctx = {"_tool_rolling_digest_message_index": 0}
    assert service.tool_runtime._tool_digest_message_index(messages, ctx) is None
    assert "_tool_rolling_digest_message_index" not in ctx


def test_tool_runtime_digest_index_scans_existing_digest_when_context_index_is_stale(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))
    messages = [
        {"role": "system", "content": "normal system prompt"},
        {"role": "system", "content": "[rolling_tool_digest]\nolder observations"},
    ]
    ctx = {"_tool_rolling_digest_message_index": None}

    assert service.tool_runtime._tool_digest_message_index(messages, ctx) == 1
    assert ctx["_tool_rolling_digest_message_index"] == 1


def test_tool_context_budget_accepts_none_digest_index(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))
    messages = [
        {"role": "system", "content": "normal system prompt"},
        {"role": "tool", "name": "read_page_text", "content": "a" * 1600},
        {"role": "tool", "name": "read_page_text", "content": "b" * 1600},
    ]
    ctx = {"_tool_rolling_digest_message_index": None}
    service.tool_runtime._register_tool_observation_message(
        ctx,
        message_index=1,
        tool="read_page_text",
        result_ref="tool_result:1:read_page_text",
        content=messages[1]["content"],
    )
    service.tool_runtime._register_tool_observation_message(
        ctx,
        message_index=2,
        tool="read_page_text",
        result_ref="tool_result:2:read_page_text",
        content=messages[2]["content"],
    )

    service.tool_runtime._enforce_tool_context_budget(
        service,
        messages,
        ctx,
        {},
        max_tool_context_chars=2000,
        recent_keep=1,
        digest_max_chars=800,
    )

    digest_index = ctx.get("_tool_rolling_digest_message_index")
    assert isinstance(digest_index, int)
    assert messages[digest_index]["content"].startswith("[rolling_tool_digest]")


def test_tool_context_budget_writes_budgeted_rolling_digest_without_cache(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))
    messages = [
        {"role": "system", "content": "normal system prompt"},
        {"role": "tool", "name": "read_page_text", "content": "a" * 1700},
        {"role": "tool", "name": "read_page_text", "content": "b" * 1700},
    ]
    ctx: dict[str, Any] = {"_tool_result_store": {}}
    for index in (1, 2):
        service.tool_runtime._register_tool_observation_message(
            ctx,
            message_index=index,
            tool="read_page_text",
            result_ref=f"tool_result:{index}:read_page_text",
            content=messages[index]["content"],
        )

    service.tool_runtime._enforce_tool_context_budget(
        service,
        messages,
        ctx,
        {},
        max_tool_context_chars=3000,
        recent_keep=1,
        digest_max_chars=1200,
    )

    digest_index = ctx.get("_tool_rolling_digest_message_index")

    assert isinstance(digest_index, int)
    digest_content = str(messages[digest_index]["content"] or "")
    assert digest_content.startswith("[rolling_tool_digest]")
    assert "tool_result:1:read_page_text" in digest_content
    assert "digest_ref=" not in digest_content
    assert "_tool_rolling_digest_cached_ref" not in ctx
    assert len(digest_content) <= 1200


def test_tool_result_store_keeps_aliases_and_prunes_old_entries(tmp_path, monkeypatch):
    service = LlmService(FakeRepository(str(tmp_path)))
    ctx: dict[str, Any] = {}
    monkeypatch.setattr(ToolResultStore, "MAX_REFS", 2)

    first = service.tool_runtime._store_raw_tool_result(ctx, "read_page_text", {"page_number": 1}, "first page", source="test")
    second = service.tool_runtime._store_raw_tool_result(ctx, "read_page_text", {"page_number": 2}, "second page", source="test")
    third = service.tool_runtime._store_raw_tool_result(ctx, "read_page_text", {"page_number": 3}, "third page", source="test")

    assert first != second != third
    assert service.tool_runtime._get_raw_tool_result(ctx, first) == ""
    second_evidence = json.loads(service.tool_runtime._get_raw_tool_result(ctx, second))
    latest_evidence = json.loads(service.tool_runtime._get_raw_tool_result(ctx, "read_page_text:latest"))
    assert second_evidence["text_preview"] == "second page"
    assert latest_evidence["text_preview"] == "third page"
    store = ToolResultStore.for_context(ctx)
    assert store is not None
    assert store.get(second)["raw_content_cached"] is False
    assert ctx["_latest_tool_result_id"] == third
    assert len(ctx["_tool_raw_result_order"]) == 2


def test_tool_result_store_ignores_empty_persistent_path(monkeypatch):
    removed_paths: list[str] = []

    monkeypatch.setattr(os.path, "exists", lambda path: True)
    monkeypatch.setattr(os, "remove", lambda path: removed_paths.append(str(path)))

    assert ToolResultStore.remove_persistent_file({"persist_path": ""}) is False
    assert ToolResultStore.remove_persistent_file({"persist_path": "   "}) is False
    assert ToolResultStore.remove_persistent_file(None) is False
    assert removed_paths == []


def test_tool_result_store_removes_real_persistent_file(tmp_path):
    persist_path = tmp_path / "tool-results.json"
    persist_path.write_text("{}", encoding="utf-8")

    assert ToolResultStore.remove_persistent_file({"persist_path": str(persist_path)}) is True
    assert not persist_path.exists()


def test_tool_result_store_persists_across_turns_by_conversation_key(tmp_path):
    repo = FakeRepository(str(tmp_path))
    service = LlmService(repo)
    filepath = str(tmp_path / "book.pdf")
    repo.filepath_to_book_id(filepath)
    context_payload = {"conversation_id": "conv-1"}
    ctx1: dict[str, Any] = {"filepath": filepath, "context_payload": dict(context_payload)}
    ctx2: dict[str, Any] = {"filepath": filepath, "context_payload": dict(context_payload)}
    ctx_other: dict[str, Any] = {"filepath": filepath, "context_payload": {"conversation_id": "conv-2"}}

    service._bind_tool_result_store(ctx1)
    result_id = service.tool_runtime._store_raw_tool_result(ctx1, "read_page_text", {"page_number": 1}, "cross turn text", source="test")
    service._bind_tool_result_store(ctx2)
    service._bind_tool_result_store(ctx_other)

    restored_evidence = json.loads(service.tool_runtime._get_raw_tool_result(ctx2, result_id))
    assert restored_evidence["text_preview"] == "cross turn text"
    assert service.tool_runtime._get_raw_tool_result(ctx_other, result_id) == ""
    assert ctx1["_tool_result_store_key"] == ctx2["_tool_result_store_key"]
    assert ctx_other["_tool_result_store_key"] != ctx1["_tool_result_store_key"]


def test_read_cached_tool_result_supports_manifest_range_blocks_query_and_items(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))
    ctx: dict[str, Any] = {}
    page_text = "Chapter Title\n\nFirst paragraph line one\nline two has benefit\n\nSecond paragraph"
    page_ref = service.tool_runtime._store_raw_tool_result(
        ctx,
        "read_page_text",
        {"page_number": 1},
        page_text,
        source="test",
    )

    manifest = service.tool_runtime.read_cached_tool_result(ctx, {"result_id": page_ref, "mode": "manifest", "max_chars": 6000})
    assert manifest["ok"] is True
    assert "blocks" in manifest["available_views"]
    assert manifest["blocks_count"] >= 3
    assert manifest["blocks"][0]["block_id"] == "p1.b1"
    assert manifest["blocks"][0]["block_ref"] == f"{page_ref}#block:p1.b1"

    line_range = service.tool_runtime.read_cached_tool_result(
        ctx,
        {"result_id": page_ref, "mode": "range", "line_start": 3, "line_end": 4, "max_chars": 1200},
    )
    assert line_range["range_type"] == "lines"
    assert "benefit" in line_range["text"]

    block = service.tool_runtime.read_cached_tool_result(
        ctx,
        {"block_refs": [f"{page_ref}#block:p1.b2"], "max_chars": 1200},
    )
    assert block["blocks_returned"] == 1
    assert "First paragraph" in block["blocks"][0]["text"]
    assert block["blocks"][0]["block_ref"] == f"{page_ref}#block:p1.b2"

    query = service.tool_runtime.read_cached_tool_result(
        ctx,
        {"result_id": page_ref, "mode": "query", "query": "benefit", "max_chars": 1200},
    )
    assert query["snippet_count"] == 1
    assert "benefit" in query["snippets"][0]["preview"]

    cards_raw = json.dumps(
        {
            "ok": True,
            "cards": [
                {"card_id": 11, "note_id": 21, "fields": {"Front": "alpha", "Back": "full alpha definition"}},
                {"card_id": 12, "note_id": 22, "fields": {"Front": "beta", "Back": "full beta definition"}},
            ],
        },
        ensure_ascii=False,
    )
    card_ref = service.tool_runtime._store_raw_tool_result(ctx, "read_anki_deck_cards", {}, cards_raw, source="test")
    items = service.tool_runtime.read_cached_tool_result(
        ctx,
        {"result_id": card_ref, "mode": "items", "terms": ["beta"], "max_chars": 2000},
    )
    assert items["items_returned"] == 1
    assert items["items"][0]["fields"]["Back"] == "full beta definition"
    assert items["items"][0]["item_ref"] == f"{card_ref}#item:12"
    item_by_ref = service.tool_runtime.read_cached_tool_result(
        ctx,
        {"item_refs": [items["items"][0]["item_ref"]], "max_chars": 2000},
    )
    assert item_by_ref["items_returned"] == 1
    assert item_by_ref["items"][0]["fields"]["Front"] == "beta"


def test_read_cached_tool_result_semantic_query_matches_cached_blocks(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))
    ctx: dict[str, Any] = {}
    page_text = (
        "Science Notes\n\n"
        "Photosynthesis uses light to make sugar inside plant cells.\n\n"
        "Mitochondria release stored energy for cells."
    )
    page_ref = service.tool_runtime._store_raw_tool_result(
        ctx,
        "read_page_text",
        {"page_number": 5},
        page_text,
        source="test",
    )

    manifest = service.tool_runtime.read_cached_tool_result(ctx, {"result_id": page_ref, "mode": "manifest", "max_chars": 6000})
    assert manifest["semantic_available"] is True
    assert manifest["semantic_engine"] == "local_sparse_embedding"
    assert manifest["semantic_index_count"] >= 1

    payload = service.tool_runtime.read_cached_tool_result(
        ctx,
        {
            "result_id": page_ref,
            "mode": "query",
            "query": "plant sugar light",
            "semantic": True,
            "max_chars": 3000,
        },
    )

    assert payload["snippet_count"] == 0
    assert payload["semantic"] is True
    assert payload["semantic_match_count"] >= 1
    assert payload["semantic_matches"][0]["kind"] == "block"
    assert payload["semantic_matches"][0]["block_ref"].startswith(page_ref)
    assert "Photosynthesis" in payload["semantic_matches"][0]["preview"]


def test_tool_result_store_optional_persistence_restores_cached_results(tmp_path):
    repo = FakeRepository(str(tmp_path))
    context_payload = {
        "tool_result_store_key": "persist-demo",
        "tool_result_store_persist_enabled": True,
    }
    service1 = LlmService(repo)
    ctx1: dict[str, Any] = {"context_payload": dict(context_payload)}
    service1._bind_tool_result_store(ctx1)
    result_id = service1.tool_runtime._store_raw_tool_result(
        ctx1,
        "read_page_text",
        {"page_number": 1},
        "persistent cached text",
        source="test",
    )
    persist_path = str(ctx1["_tool_result_store"].get("persist_path", "") or "")

    assert persist_path
    assert os.path.exists(persist_path)

    service2 = LlmService(repo)
    ctx2: dict[str, Any] = {"context_payload": dict(context_payload)}
    service2._bind_tool_result_store(ctx2)

    assert ctx2["_tool_result_store_key"] == "explicit:persist-demo"
    restored_evidence = json.loads(service2.tool_runtime._get_raw_tool_result(ctx2, result_id))
    assert restored_evidence["text_preview"] == "persistent cached text"
    assert service2._tool_result_store_monitor_payload(ctx2)["persist_enabled"] is True

    assert service2.clear_tool_result_store(ctx2["_tool_result_store_key"]) is True
    assert not os.path.exists(persist_path)


def test_tool_result_store_monitor_events_are_summary_only(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))
    monitor = FakeMonitorLogger()
    service.monitor_logger = cast(Any, monitor)
    ctx: dict[str, Any] = {"request_trace": {"request_id": "req-1"}}

    result_id = service.tool_runtime._store_raw_tool_result(
        ctx,
        "read_page_text",
        {"page_number": 1},
        "sensitive full cached text",
        source="test",
    )
    payload = service.tool_runtime.read_cached_tool_result(ctx, {"result_id": result_id, "mode": "manifest"})

    event_types = [event_type for event_type, _payload in monitor.events]
    assert "tool_result_store_written" in event_types
    assert "tool_result_store_read" in event_types
    assert payload["ok"] is True
    assert all("sensitive full cached text" not in json.dumps(event_payload, ensure_ascii=False) for _event_type, event_payload in monitor.events)


def test_context_compression_trace_is_written_to_monitor(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))
    monitor = FakeMonitorLogger()
    service.monitor_logger = cast(Any, monitor)
    trace = {"request_id": "req-compress", "events": []}

    service._emit_trace_event(
        trace=trace,
        event_type="context_compressed",
        title="compressed",
        status="done",
        tool="read_page_text",
        detail="compressed a long tool result",
        result={
            "source": "tool_result",
            "result_ref": "tool_result:1:read_page_text",
            "original_chars": 9000,
            "kept_chars": 1200,
        },
    )

    payload = next(event_payload for event_type, event_payload in monitor.events if event_type == "context_compressed")
    assert payload["request_id"] == "req-compress"
    assert payload["tool"] == "read_page_text"
    assert payload["source"] == "tool_result"
    assert payload["original_chars"] == 9000
    assert payload["kept_chars"] == 1200


def test_cached_context_segment_read_monitor_includes_request_and_source_summary(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))
    monitor = FakeMonitorLogger()
    service.monitor_logger = cast(Any, monitor)
    ctx: dict[str, Any] = {"request_trace": {"request_id": "req-segment"}}
    raw_text = "\n".join(f"line {index} private-value" for index in range(1, 20))
    result_id = service.tool_runtime._store_raw_tool_result(
        ctx,
        "read_page_text",
        {"page_number": 3},
        raw_text,
        source="test",
    )

    payload = service.tool_runtime.read_cached_tool_result(
        ctx,
        {"result_id": result_id, "mode": "range", "line_start": 2, "line_end": 4, "max_chars": 900},
    )

    event_payload = next(event_payload for event_type, event_payload in monitor.events if event_type == "context_segment_read")
    serialized = json.dumps(event_payload, ensure_ascii=False)
    assert payload["ok"] is True
    assert event_payload["request_id"] == "req-segment"
    assert event_payload["mode"] == "range"
    assert event_payload["read_request"]["line_start"] == 2
    assert event_payload["read_request"]["line_end"] == 4
    assert event_payload["source_result"]["tool"] == "read_page_text"
    assert event_payload["source_result"]["line_count"] == 19
    assert event_payload["response"]["response_chars"] > 0
    assert "private-value" not in serialized


def test_skill_selection_monitor_includes_details_and_recording(tmp_path, monkeypatch):
    repo = FakeRepository(str(tmp_path))
    repo._active_global_skills = [
        {
            "id": "global-1",
            "summary": "Answer with a short conclusion first.",
            "kind": "preference",
            "status": "active",
            "confidence": 0.95,
            "priority": 80,
        }
    ]
    service = LlmService(repo)
    monitor = FakeMonitorLogger()
    service.monitor_logger = cast(Any, monitor)
    service._set_active_request_trace({"request_id": "req-skill", "events": []})

    book_recorded = []

    monkeypatch.setattr(
        service.reference_cache_repository,
        "get_active_book_skills",
        lambda _path, max_items=5: [
            {
                "id": "book-1",
                "summary": "Use the book-specific term mapping.",
                "kind": "term",
                "status": "active",
                "confidence": 0.9,
                "priority": 90,
            }
        ],
    )

    def _record_book_use(_path, skill_ids):
        book_recorded.extend(skill_ids)
        return True

    monkeypatch.setattr(service.reference_cache_repository, "record_book_skill_use", _record_book_use)

    book_block, global_block = service._select_skill_prompt_blocks(
        "demo.pdf",
        {"filepath": "demo.pdf", "conversation_mode": "default"},
    )

    payload = next(event_payload for event_type, event_payload in monitor.events if event_type == "skills_selected")
    assert "book-specific term" in book_block
    assert "short conclusion" in global_block
    assert payload["request_id"] == "req-skill"
    assert payload["count"] == 2
    assert {item["id"] for item in payload["skills"]} == {"book-1", "global-1"}
    assert payload["recording"]["book_recorded"] is True
    assert payload["recording"]["global_recorded"] is True
    assert payload["recording"]["book_skill_ids"] == ["book-1"]
    assert book_recorded == ["book-1"]
    service._clear_active_request_trace()


def test_llm_monitor_logger_writes_bounded_metric_payload(tmp_path):
    log_path = tmp_path / "monitor.jsonl"
    logger = LlmMonitorLogger(str(log_path))

    logger.write_metric(
        "tool_result_store",
        {
            "long": "x" * (LlmMonitorLogger.MAX_TEXT_CHARS + 100),
            "items": list(range(LlmMonitorLogger.MAX_LIST_ITEMS + 5)),
        },
    )

    row = json.loads(log_path.read_text(encoding="utf-8").splitlines()[0])
    assert row["event"] == "llm_metric"
    assert row["payload"]["metric"] == "tool_result_store"
    assert len(row["payload"]["long"]) <= LlmMonitorLogger.MAX_TEXT_CHARS
    assert row["payload"]["items"][-1]["_items_omitted"] == 5


def test_cached_result_miss_returns_recent_results(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))
    ctx: dict[str, Any] = {}
    ref = service.tool_runtime._store_raw_tool_result(ctx, "read_page_text", {"page_number": 9}, "cached text", source="test")

    payload = service.tool_runtime.read_cached_tool_result(ctx, {"result_id": "missing", "mode": "manifest"})

    assert payload["ok"] is False
    assert payload["error"] == "cached_result_not_found"
    assert payload["recent_results"][0]["result_id"] == ref


def test_execute_tool_request_allows_cached_result_reader_without_file(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))
    tool_system = service._build_explain_tool_system(has_file=False)
    ctx: dict[str, Any] = {"tool_system": tool_system}
    result_id = service.tool_runtime._store_raw_tool_result(ctx, "read_page_text", {"page_number": 1}, "cached text", source="test")

    raw = service._execute_tool_request(
        "read_cached_tool_result",
        {"result_id": result_id, "mode": "manifest", "max_chars": 2000},
        ctx,
    )
    payload = json.loads(raw)

    assert "read_cached_tool_result" in tool_system
    assert payload["ok"] is True
    assert payload["result_id"] == result_id


def test_vocabulary_anki_request_exposes_import_tools_without_unmarked_extractor(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path), LlmSettings(tool_capability_mode="auto")))
    text = "\u63d0\u53d6\u7b2c1\u52302\u9875\u6240\u6709\u672a\u88ab\u6807\u8bb0\u7684\u5355\u8bcd\u5e76\u5bfc\u5165 Anki \u65b0\u724c\u7ec4"

    tool_system, tools, _parallel = service.prompt_builder.build_tooling(
        [{"role": "user", "content": text}],
        has_file=True,
        context_payload={"page_count": 2, "document_format": "pdf"},
    )

    assert "check_anki_connectivity" in tool_system
    assert "read_anki_deck_cards" in tool_system
    assert "search_anki_cards" in tool_system
    assert "get_anki_deck_stats" in tool_system
    assert "extract_unmarked_words_from_pages" not in tool_system
    assert "import_vocabulary_words_to_anki" in tool_system
    names = {item["function"]["name"] for item in tools}
    assert "extract_unmarked_words_from_pages" not in names
    assert {"read_anki_deck_cards", "search_anki_cards", "get_anki_deck_stats", "import_vocabulary_words_to_anki"} <= names


def test_exam_context_exposes_conversation_practice_tools(tmp_path):
    repository = FakeRepository(str(tmp_path))
    service = LlmService(repository)
    context_payload = {"conversation_mode": "exam", "active_exam_id": "exam-1"}

    tool_system, tools, _parallel = service.prompt_builder.build_tooling(
        [{"role": "user", "content": "开始章节练习"}],
        has_file=True,
        context_payload=context_payload,
    )

    assert "exam_start_practice_session" in tool_system
    assert "exam_write_anki_practice_deck" in tool_system
    assert "exam_check_anki_connectivity" in tool_system
    assert "exam_build_workbook_question_index" in tool_system
    assert "exam_submit_workbook_answer" in tool_system
    # 第五阶段：级联过滤始终生效，ANKI 级联工具需通过 gateway 激活
    assert "check_anki_connectivity" in tool_system  # gateway always visible
    assert "import_vocabulary_words_to_anki" not in tool_system  # cascaded, not yet activated
    assert "import_vocabulary_words_to_anki" not in context_payload["_restricted_tool_names"]
    assert any(item["function"]["name"] == "exam_finish_practice_session" for item in tools)


def test_active_exam_id_without_exam_mode_does_not_expose_exam_write_tool(tmp_path):
    repository = FakeRepository(str(tmp_path))
    service = LlmService(repository)

    tool_system, _tools, _parallel = service.prompt_builder.build_tooling(
        [{"role": "user", "content": "导入单词到 Anki"}],
        has_file=True,
        context_payload={"active_exam_id": "exam-1"},
    )

    assert "exam_write_anki_practice_deck" not in tool_system
    assert "import_vocabulary_words_to_anki" in tool_system


def test_import_vocabulary_tool_is_allowed_in_exam_mode_even_if_called(tmp_path):
    repository = FakeRepository(str(tmp_path))
    service = LlmService(repository)
    gateway = FakeVocabularyAnkiGateway()
    service.anki_gateway = gateway

    raw = service._execute_tool_request(
        "import_vocabulary_words_to_anki",
        {"deck_name": "Default", "cards": [{"word": "alpha", "back": "A"}]},
        {
            "filepath": "demo.pdf",
            "tool_system": {},
            "context_payload": {"conversation_mode": "exam", "active_exam_id": "exam-1"},
            "request_trace": {"request_id": "test"},
        },
        emit_progress=False,
    )
    payload = json.loads(raw)

    assert payload["ok"] is True
    assert payload["exported_count"] == 1
    assert gateway.added_notes[0]["fields"]["Front"] == "alpha"


def test_exam_write_tool_is_blocked_outside_exam_mode_even_if_called(tmp_path):
    repository = FakeRepository(str(tmp_path))
    service = LlmService(repository)

    raw = service._execute_tool_request(
        "exam_write_anki_practice_deck",
        {"chapter_id": "chapter-1", "deck_name": "Default"},
        {
            "filepath": "demo.pdf",
            "tool_system": {},
            "context_payload": {"conversation_mode": "default"},
            "request_trace": {"request_id": "test"},
        },
        emit_progress=False,
    )
    payload = json.loads(raw)

    assert payload["ok"] is False
    assert payload["error"] == "tool_restricted_by_mode"


def test_exam_mastery_tool_uses_context_exam_id_without_filepath(tmp_path):
    repository = FakeRepository(str(tmp_path))
    service = LlmService(repository)

    class _FakeExamService:
        def build_mastery_snapshot(self, exam_id: str):
            return {"exam_id": exam_id, "summary": {"chapter_count": 1}, "chapters": []}

        def build_mastery_snapshot_message(self, exam_id: str):
            return f"snapshot:{exam_id}"

    service.exam_mode_service = _FakeExamService()
    tool_system = service._build_exam_tool_system()
    raw = service._execute_tool_request(
        "exam_get_mastery_snapshot",
        {},
        {
            "context_payload": {"conversation_mode": "exam", "active_exam_id": "exam-1"},
            "tool_system": tool_system,
            "request_trace": {},
        },
    )
    payload = json.loads(raw)

    assert payload["ok"] is True
    assert payload["snapshot"]["exam_id"] == "exam-1"
    assert payload["message"] == "snapshot:exam-1"


def test_exam_check_anki_intent_uses_fastpath_without_remote_planner(tmp_path, monkeypatch):
    repository = FakeRepository(str(tmp_path))
    service = LlmService(repository)

    class _FakeExamService:
        def check_anki_connectivity(self):
            return {"ok": True, "deck_count": 2, "deck_names": ["Default", "Exam"], "message": "ok"}

    service.exam_mode_service = _FakeExamService()
    monkeypatch.setattr(
        service,
        "_request_explanation_with_planner",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("planner should not be called")),
    )
    monkeypatch.setattr(
        service.tool_runtime,
        "request_with_tool_loop_via_events",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("tool loop should not be called")),
    )

    explanation, followups, actions = service.request_explanation_with_actions(
        [{"role": "user", "content": "验证 Anki 连接\n\n<!-- slicead:exam_intent {\"type\":\"exam_intent\",\"intent\":\"check_anki_connectivity\",\"exam_id\":\"exam-1\"} -->"}],
        context_payload={
            "conversation_mode": "exam",
            "active_exam_id": "exam-1",
            "exam_intent": {"type": "exam_intent", "intent": "check_anki_connectivity", "exam_id": "exam-1"},
        },
    )
    trace = service.get_last_request_trace()

    assert "Anki 连接验证成功" in explanation
    assert "Default" in explanation
    assert followups == []
    assert actions == []
    assert trace.get("route") == "fast_path"
    assert trace.get("planner_skipped_reason") == "exam_intent:check_anki_connectivity"


def test_exam_intent_fastpath_ignores_stale_context_without_marker(tmp_path):
    repository = FakeRepository(str(tmp_path))
    service = LlmService(repository)
    calls = []

    class _FakeExamService:
        def check_anki_connectivity(self):
            calls.append("check")
            return {"ok": True, "deck_count": 2, "deck_names": ["Default"], "message": "ok"}

    service.exam_mode_service = _FakeExamService()
    result = service._try_fastpath_exam_intent_tool(
        [{"role": "user", "content": "今天继续讲这段内容"}],
        {
            "context_payload": {
                "conversation_mode": "exam",
                "exam_intent": {"type": "exam_intent", "intent": "check_anki_connectivity", "exam_id": "exam-1"},
                "latest_exam_intent": {"type": "exam_intent", "intent": "check_anki_connectivity", "exam_id": "exam-1"},
            },
            "tool_system": service._build_exam_tool_system(),
            "request_trace": {},
        },
    )

    assert result is None
    assert calls == []


def test_fetch_available_models_copilot_mode_remote_and_failure_returns_empty(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="copilot-token")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    remote_calls = []

    def _get_json(url, headers):
        remote_calls.append(url)
        return {"data": [{"id": "gpt-4.1"}, {"id": "gpt-4.1-mini"}]}

    monkeypatch.setattr(service.client, "get_json", _get_json)

    models = service.fetch_available_models("copilot", force_refresh=True)

    assert models == ["gpt-4.1", "gpt-4.1-mini"]
    assert any("models" in u for u in remote_calls)
    assert service.get_last_models_fetch_error() == ""

    def _get_json_error(_url, _headers):
        raise RuntimeError("network down")

    monkeypatch.setattr(service.client, "get_json", _get_json_error)

    failed_models = service.fetch_available_models("copilot", force_refresh=True)

    assert failed_models == []
    assert "network down" in service.get_last_models_fetch_error()


def test_build_system_prompt_includes_active_global_skills(tmp_path):
    fake_repository = FakeRepository(str(tmp_path))
    fake_repository._active_global_skills = [
        {
            "id": "skill-1",
            "summary": "回答先给结论，再补充细节。",
            "kind": "style",
            "status": "active",
        }
    ]
    repository = cast(LibraryRepository, fake_repository)
    service = LlmService(repository)

    prompt = service.build_system_prompt("什么是 RAPTOR", {"candidates": [{"text": "候选片段"}]})

    assert "[Global active skill rules]" in prompt
    assert "style: 回答先给结论，再补充细节。" in prompt
    assert fake_repository.recorded_global_skill_use == ["skill-1"]


def test_build_system_prompt_includes_mermaid_output_rules(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    prompt = service.build_system_prompt("请帮我梳理关系", {"candidates": [{"text": "候选片段"}]})

    assert "默认只输出普通 Markdown 文本" in prompt
    assert "仅当用户明确要求使用关系图" in prompt
    assert "rewrite_knowledge_graph" in prompt


def test_maybe_update_global_skills_is_disabled(tmp_path, monkeypatch):
    fake_repository = FakeRepository(str(tmp_path))
    repository = cast(LibraryRepository, fake_repository)
    service = LlmService(repository)

    call_count = {"n": 0}

    def _fake_execute(*args, **kwargs):
        _ = args
        _ = kwargs
        call_count["n"] += 1
        return json.dumps({"skills": [{"summary": "dummy", "kind": "workflow"}]}, ensure_ascii=False), []

    monkeypatch.setattr(service, "_execute_with_feature_fallback", _fake_execute)

    service._maybe_update_global_skills(
        [
            {"role": "user", "content": "先说它和上一章概念的关系"},
            {"role": "assistant", "content": "先看它和上一章的依赖关系。"},
            {"role": "user", "content": "以后也优先按关系来解释"},
        ],
        "它与上一章概念构成递进关系。",
    )

    assert call_count["n"] == 0
    assert fake_repository.saved_global_skill_candidates == []


def test_should_use_planner_returns_false_for_direct_jump_page_intent(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    should_use = service._should_use_planner(
        [{"role": "user", "content": "跳转到第120页"}],
        [{"type": "function", "function": {"name": "jump_to_page"}}],
        {
            "filepath": "demo.pdf",
            "orchestration_policy": {
                "mode": "fast",
                "planner_force_for_toc": True,
                "planner_user_chars_threshold": 220,
            },
        },
    )

    assert should_use is False


def test_should_use_planner_returns_false_for_short_chinese_page_question_intent(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    should_use = service._should_use_planner(
        [{"role": "user", "content": "第120页讲了什么"}],
        [{"type": "function", "function": {"name": "read_page_text"}}],
        {
            "filepath": "demo.pdf",
            "orchestration_policy": {
                "mode": "fast",
                "planner_force_for_toc": True,
                "planner_user_chars_threshold": 220,
            },
        },
    )

    assert should_use is False


def test_should_use_planner_returns_false_for_short_chinese_planning_connector_intent(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    should_use = service._should_use_planner(
        [{"role": "user", "content": "先解释这一页再总结重点"}],
        [{"type": "function", "function": {"name": "read_page_text"}}],
        {
            "filepath": "demo.pdf",
            "orchestration_policy": {
                "mode": "fast",
                "planner_force_for_toc": True,
                "planner_user_chars_threshold": 220,
            },
        },
    )

    assert should_use is False


def test_should_use_planner_returns_false_for_mixed_jump_and_qa_intent(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    should_use = service._should_use_planner(
        [{"role": "user", "content": "先跳转到第120页，再总结这一页讲了什么"}],
        [{"type": "function", "function": {"name": "jump_to_page"}}],
        {
            "filepath": "demo.pdf",
            "orchestration_policy": {
                "mode": "fast",
                "planner_force_for_toc": True,
                "planner_user_chars_threshold": 220,
            },
        },
    )

    assert should_use is False


def test_should_use_planner_returns_true_for_short_toc_construction_intent(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    should_use = service._should_use_planner(
        [{"role": "user", "content": "\u6784\u9020\u76ee\u5f55\uff0c\u5bf9\u5e94\u5230\u6bcf\u4e2a group \u5c31\u884c"}],
        [{"type": "function", "function": {"name": "toc_toolchain_build_draft"}}],
        {
            "filepath": "demo.pdf",
            "orchestration_policy": {
                "mode": "deep",
                "planner_force_for_toc": True,
                "planner_user_chars_threshold": 220,
            },
        },
    )

    assert should_use is True


def test_should_use_planner_returns_true_for_short_batch_page_read_intent(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    should_use = service._should_use_planner(
        [{"role": "user", "content": "\u5206\u522b\u603b\u7ed3\u7b2c1\u5230\u7b2c5\u9875"}],
        [{"type": "function", "function": {"name": "read_page_text"}}],
        {
            "filepath": "demo.pdf",
            "orchestration_policy": {
                "mode": "deep",
                "planner_force_for_toc": True,
                "planner_user_chars_threshold": 220,
            },
        },
    )

    assert should_use is True


def test_should_use_planner_returns_true_for_short_anki_import_intent(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    should_use = service._should_use_planner(
        [{"role": "user", "content": "\u628a\u8fd9\u4e2a group \u7684\u5355\u8bcd\u5168\u90e8\u5bfc\u5165 Anki"}],
        [{"type": "function", "function": {"name": "import_vocabulary_words_to_anki"}}],
        {
            "filepath": "demo.pdf",
            "orchestration_policy": {
                "mode": "deep",
                "planner_force_for_toc": True,
                "planner_user_chars_threshold": 220,
            },
        },
    )

    assert should_use is True


def test_should_use_planner_returns_true_for_short_anki_group_deck_write_intent(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    should_use = service._should_use_planner(
        [{"role": "user", "content": "为group6-10分别建一个牌组,带释义"}],
        [{"type": "function", "function": {"name": "import_vocabulary_words_to_anki"}}],
        {
            "filepath": "demo.pdf",
            "orchestration_policy": {
                "mode": "deep",
                "planner_force_for_toc": True,
                "planner_user_chars_threshold": 220,
            },
        },
    )

    assert should_use is True


def test_should_use_planner_returns_true_for_short_anki_delete_intent(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    should_use = service._should_use_planner(
        [{"role": "user", "content": "删除 Anki 牌组 六级高频_structural::Group6"}],
        [{"type": "function", "function": {"name": "delete_anki_decks"}}],
        {
            "filepath": "demo.pdf",
            "orchestration_policy": {
                "mode": "deep",
                "planner_force_for_toc": True,
                "planner_user_chars_threshold": 220,
            },
        },
    )

    assert should_use is True


def test_should_use_planner_returns_true_for_short_anki_field_add_intent(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    should_use = service._should_use_planner(
        [{"role": "user", "content": "给 Anki 牌组 Default 添加 Source 字段"}],
        [{"type": "function", "function": {"name": "add_anki_deck_field"}}],
        {
            "filepath": "demo.pdf",
            "orchestration_policy": {
                "mode": "deep",
                "planner_force_for_toc": True,
                "planner_user_chars_threshold": 220,
            },
        },
    )

    assert should_use is True


def test_should_use_planner_returns_false_for_anki_howto_question(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    should_use = service._should_use_planner(
        [{"role": "user", "content": "如何创建 Anki 牌组"}],
        [{"type": "function", "function": {"name": "import_vocabulary_words_to_anki"}}],
        {
            "filepath": "demo.pdf",
            "orchestration_policy": {
                "mode": "fast",
                "planner_force_for_toc": True,
                "planner_user_chars_threshold": 220,
            },
        },
    )

    assert should_use is False


def test_should_use_planner_uses_route_classifier_for_ambiguous_short_task(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="token")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)
    calls: list[dict] = []

    def _fake_chat(*args, **kwargs):
        _ = args
        calls.append(dict(kwargs))
        return '{"route":"planner","confidence":0.84,"reason":"ambiguous_continuation"}', []

    monkeypatch.setattr(service.client, "chat_openai_compatible", _fake_chat)

    should_use = service._should_use_planner(
        [{"role": "user", "content": "继续处理剩余部分，按刚才方案完成"}],
        [{"type": "function", "function": {"name": "read_page_text"}}],
        {
            "filepath": "demo.pdf",
            "orchestration_policy": {
                "mode": "deep",
                "planner_force_for_toc": True,
                "planner_user_chars_threshold": 220,
            },
            "context_payload": {"page_count": 46, "current_page": 7},
        },
    )

    assert should_use is True


def test_should_use_planner_route_classifier_tool_loop_can_avoid_length_threshold(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="token")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    monkeypatch.setattr(
        service.client,
        "chat_openai_compatible",
        lambda *args, **kwargs: ('{"route":"tool_loop","confidence":0.92,"reason":"simple_readonly_question"}', []),
    )
    long_question = "这段话是什么意思？" * 40

    should_use = service._should_use_planner(
        [{"role": "user", "content": long_question}],
        [{"type": "function", "function": {"name": "read_page_text"}}],
        {
            "filepath": "demo.pdf",
            "orchestration_policy": {
                "mode": "auto",
                "planner_force_for_toc": True,
                "planner_user_chars_threshold": 220,
            },
            "context_payload": {"page_count": 12, "current_page": 3},
        },
    )

    assert should_use is False


def test_should_use_planner_local_write_guard_overrides_route_classifier_tool_loop(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="token")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    monkeypatch.setattr(
        service.client,
        "chat_openai_compatible",
        lambda *args, **kwargs: ('{"route":"tool_loop","confidence":0.95,"reason":"misclassified"}', []),
    )

    should_use = service._should_use_planner(
        [{"role": "user", "content": "为group6-10分别建一个牌组,带释义"}],
        [{"type": "function", "function": {"name": "import_vocabulary_words_to_anki"}}],
        {
            "filepath": "demo.pdf",
            "orchestration_policy": {
                "mode": "deep",
                "planner_force_for_toc": True,
                "planner_user_chars_threshold": 220,
            },
            "context_payload": {"page_count": 46, "current_page": 7},
        },
    )

    assert should_use is True


def test_maybe_update_global_skills_skips_for_direct_jump_page_intent(tmp_path, monkeypatch):
    fake_repository = FakeRepository(str(tmp_path))
    repository = cast(LibraryRepository, fake_repository)
    service = LlmService(repository)

    call_count = {"n": 0}

    def _fake_execute(*args, **kwargs):
        _ = args
        _ = kwargs
        call_count["n"] += 1
        return json.dumps({"skills": [{"summary": "dummy", "kind": "style", "confidence": 0.9}]}, ensure_ascii=False), []

    monkeypatch.setattr(service, "_execute_with_feature_fallback", _fake_execute)

    service._maybe_update_global_skills(
        [
            {"role": "user", "content": "跳转到第120页"},
            {"role": "assistant", "content": "已为你跳转。"},
        ],
        "已为你跳转。",
    )

    assert call_count["n"] == 0
    assert fake_repository.saved_global_skill_candidates == []


def test_maybe_update_global_skills_skips_for_mixed_jump_and_qa_intent(tmp_path, monkeypatch):
    fake_repository = FakeRepository(str(tmp_path))
    repository = cast(LibraryRepository, fake_repository)
    service = LlmService(repository)

    call_count = {"n": 0}

    def _fake_execute(*args, **kwargs):
        _ = args
        _ = kwargs
        call_count["n"] += 1
        return json.dumps({"skills": [{"summary": "dummy", "kind": "style", "confidence": 0.9}]}, ensure_ascii=False), []

    monkeypatch.setattr(service, "_execute_with_feature_fallback", _fake_execute)

    service._maybe_update_global_skills(
        [
            {"role": "user", "content": "先跳转到第120页，再解释这一页重点"},
            {"role": "assistant", "content": "已跳转并说明。"},
        ],
        "已跳转并说明。",
    )

    assert call_count["n"] == 0
    assert fake_repository.saved_global_skill_candidates == []


def test_build_system_prompt_includes_active_book_skills(tmp_path):
    fake_repository = FakeRepository(str(tmp_path))
    repository = cast(LibraryRepository, fake_repository)
    service = LlmService(repository)
    filepath = str(tmp_path / "single-book.pdf")

    service.reference_cache_repository.upsert_book_skill_candidates(
        filepath,
        [
            {
                "summary": "本书中的 agent 默认指代智能体执行单元。",
                "kind": "term",
                "confidence": 0.72,
                "evidence": "第一章术语说明",
            }
        ],
    )
    service.reference_cache_repository.upsert_book_skill_candidates(
        filepath,
        [
            {
                "summary": "本书中的 agent 默认指代智能体执行单元。",
                "kind": "term",
                "confidence": 0.72,
                "evidence": "第一章术语说明",
            }
        ],
    )

    prompt = service.build_system_prompt(
        "这里的 agent 是什么",
        {"filepath": filepath, "candidates": [{"text": "候选片段"}]},
    )

    assert "[Current book active skill rules: single-book.pdf]" in prompt
    assert "term: 本书中的 agent 默认指代智能体执行单元。" in prompt
    payload = service.reference_cache_repository.load_book_cache(filepath)
    assert payload["book_skills"][0]["last_used_at"] > 0
    assert payload["book_skills"][0]["call_count"] == 1


def test_build_system_prompt_includes_local_skill_package_and_trace(tmp_path):
    fake_repository = FakeRepository(str(tmp_path))
    repository = cast(LibraryRepository, fake_repository)
    service = LlmService(repository)
    filepath = str(tmp_path / "local-book.pdf")
    book_id = fake_repository.filepath_to_book_id(filepath)

    package_dir = tmp_path / "skills" / "pkg"
    package_dir.mkdir(parents=True, exist_ok=True)
    (package_dir / "skill.json").write_text(
        json.dumps(
            {
                "id": "pkg",
                "name": "Local package",
                "version": "1",
                "description": "",
                "enabled": True,
                "rules": [
                    {
                        "id": "book",
                        "summary": "Local package rule for this book.",
                        "kind": "workflow",
                        "scope": "local",
                        "priority": 90,
                        "applies_to": {"book_ids": [book_id]},
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    trace = service._create_request_trace([], filepath, service._get_orchestration_policy())
    service._set_active_request_trace(trace)
    try:
        prompt = service.build_system_prompt(
            "Explain",
            {
                "filepath": filepath,
                "book_id": book_id,
                "candidates": [{"text": "candidate"}],
            },
        )
    finally:
        service._clear_active_request_trace()

    assert "Local package rule for this book." in prompt
    local_payload = service.get_local_skill_package_rules()
    assert local_payload["skills"][0]["_readonly"] is True
    assert local_payload["skills"][0]["source"] == "local_package"
    assert local_payload["skills"][0]["call_count"] == 1
    assert trace["selected_skills"] == [
        {
            "id": "pkg:book",
            "source": "local_package",
            "source_ref": "pkg:book",
            "scope": "local",
            "kind": "workflow",
            "priority": 90,
            "call_count": 0,
            "reason": "local_matched",
        }
    ]
    assert fake_repository.recorded_global_skill_use == []


def test_build_system_prompt_defers_local_skill_call_count_when_requested(tmp_path):
    fake_repository = FakeRepository(str(tmp_path))
    repository = cast(LibraryRepository, fake_repository)
    service = LlmService(repository)
    package_dir = tmp_path / "skills" / "pkg"
    package_dir.mkdir(parents=True, exist_ok=True)
    package_path = package_dir / "skill.json"
    package_path.write_text(
        json.dumps(
            {
                "id": "pkg",
                "name": "Local package",
                "enabled": True,
                "rules": [
                    {
                        "id": "general",
                        "summary": "Deferred local package rule.",
                        "kind": "workflow",
                        "scope": "local",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    prompt = service.build_system_prompt(
        "Explain",
        {
            "filepath": str(tmp_path / "book.pdf"),
            "candidates": [{"text": "candidate"}],
            "defer_skill_use_recording": True,
        },
    )

    assert "Deferred local package rule." in prompt
    payload = json.loads(package_path.read_text(encoding="utf-8"))
    assert payload["rules"][0].get("call_count", 0) == 0


def test_import_local_skill_package_exposes_readonly_rules(tmp_path):
    fake_repository = FakeRepository(str(tmp_path / "data"))
    repository = cast(LibraryRepository, fake_repository)
    service = LlmService(repository)
    source_dir = tmp_path / "incoming"
    source_dir.mkdir()
    (source_dir / "skill.json").write_text(
        json.dumps(
            {
                "id": "pkg",
                "rules": [
                    {
                        "id": "rule",
                        "summary": "Imported through service.",
                        "kind": "workflow",
                        "scope": "local",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = service.import_local_skill_package(str(source_dir))

    assert result["ok"] is True
    payload = service.get_local_skill_package_rules()
    assert payload["skills"][0]["id"] == "pkg:rule"
    assert payload["skills"][0]["summary"] == "Imported through service."
    assert payload["skills"][0]["_readonly"] is True


def test_build_system_prompt_includes_conversation_mode_hint(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    prompt = service.build_system_prompt(
        "帮我继续分析这一段",
        {"conversation_mode": "socratic", "candidates": [{"text": "候选片段"}]},
    )

    assert "[当前对话模式]" in prompt
    assert "模式：苏格拉底引导" in prompt
    assert "优先先问一个能推进理解的关键问题" in prompt
    assert "不要靠摘取原文句子做复述或挖空填词" in prompt
    assert "主动降低抽象层次" in prompt


def test_build_system_prompt_includes_socratic_focus_tool_hint(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    prompt = service.build_system_prompt(
        "continue",
        {"conversation_mode": "socratic", "candidates": [{"text": "source"}]},
    )

    assert "set_guided_focus_mark" in prompt


def test_build_system_prompt_includes_socratic_recovery_hint_when_user_is_stuck(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    prepared_context = service.prepare_conversation_context(
        [{"role": "user", "content": "我不会，这一步怎么想"}],
        {"conversation_mode": "socratic", "selected_text": "压缩映射", "candidates": [{"text": "候选片段"}]},
    )
    prompt = service.build_system_prompt("帮我继续分析这一段", prepared_context)

    assert "先讲解当前卡住的最小关键点" in prompt
    assert "不要靠摘取原文句子做复述或挖空填词" in prompt
    assert "验证理解的问题" in prompt


def test_maybe_update_book_skills_is_disabled(tmp_path, monkeypatch):
    fake_repository = FakeRepository(str(tmp_path))
    repository = cast(LibraryRepository, fake_repository)
    service = LlmService(repository)
    filepath = str(tmp_path / "single-book-2.pdf")

    call_count = {"n": 0}

    def _fake_execute(*args, **kwargs):
        _ = args
        _ = kwargs
        call_count["n"] += 1
        return json.dumps({"skills": [{"summary": "dummy", "kind": "convention"}]}, ensure_ascii=False), []

    monkeypatch.setattr(service, "_execute_with_feature_fallback", _fake_execute)

    service._maybe_update_book_skills(
        filepath,
        [
            {"role": "user", "content": "本书这里的第 3 页是正文页还是 PDF 物理页"},
            {"role": "assistant", "content": "这里默认按正文逻辑页解释。"},
            {"role": "user", "content": "后面也按这个规则理解"},
        ],
        "这里默认按正文逻辑页解释。",
    )

    assert call_count["n"] == 0
    payload = service.reference_cache_repository.load_book_cache(filepath)
    assert payload["book_skills"] == []


def test_maybe_update_book_skills_skips_for_direct_jump_page_intent(tmp_path, monkeypatch):
    fake_repository = FakeRepository(str(tmp_path))
    repository = cast(LibraryRepository, fake_repository)
    service = LlmService(repository)
    filepath = str(tmp_path / "single-book-jump.pdf")

    call_count = {"n": 0}

    def _fake_execute(*args, **kwargs):
        _ = args
        _ = kwargs
        call_count["n"] += 1
        return json.dumps({"skills": [{"summary": "dummy", "kind": "term", "confidence": 0.9}]}, ensure_ascii=False), []

    monkeypatch.setattr(service, "_execute_with_feature_fallback", _fake_execute)

    service._maybe_update_book_skills(
        filepath,
        [
            {"role": "user", "content": "请跳转到第120页"},
            {"role": "assistant", "content": "已跳到第120页。"},
        ],
        "已跳到第120页。",
    )

    assert call_count["n"] == 0
    payload = service.reference_cache_repository.load_book_cache(filepath)
    assert payload["book_skills"] == []


def test_book_chat_session_persists_across_service_recreation(tmp_path):
    filepath = str(tmp_path / "chat-book.pdf")

    first_repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    first_service = LlmService(first_repository)
    first_service.save_book_chat_session(
        filepath,
        [
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "这段话什么意思"},
            {"role": "assistant", "content": "这是解释结果"},
        ],
        [
            {"role": "user", "content": "这段话什么意思"},
            {"role": "assistant", "content": "这是解释结果"},
        ],
        conversation_mode="exam",
    )

    second_repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    second_service = LlmService(second_repository)
    restored = second_service.load_book_chat_session(filepath)

    assert restored["messages"][0]["role"] == "system"
    assert restored["messages"][2]["content"] == "这是解释结果"
    assert restored["display_messages"] == [
        {"role": "user", "content": "这段话什么意思"},
        {"role": "assistant", "content": "这是解释结果"},
    ]
    assert restored["conversation_mode"] == "exam"


def test_book_chat_session_queue_save_flushes_latest_payload(tmp_path, monkeypatch):
    filepath = str(tmp_path / "queued-chat-book.pdf")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    persisted = []

    def _fake_persist(path, messages, display_messages, conversation_mode="default"):
        persisted.append(
            (
                path,
                [dict(item) for item in messages],
                [dict(item) for item in display_messages],
                str(conversation_mode or "default"),
            )
        )

    monkeypatch.setattr(service, "_persist_book_chat_session_to_disk", _fake_persist)

    service.queue_book_chat_session_save(
        filepath,
        [{"role": "user", "content": "old"}],
        [{"role": "user", "content": "old"}],
        conversation_mode="default",
    )
    service.queue_book_chat_session_save(
        filepath,
        [{"role": "user", "content": "latest"}],
        [{"role": "user", "content": "latest"}],
        conversation_mode="exam",
    )

    assert service.flush_queued_book_chat_session_saves(timeout_ms=2000) is True
    assert persisted
    assert persisted[-1][0] == filepath
    assert persisted[-1][1] == [{"role": "user", "content": "latest"}]
    assert persisted[-1][3] == "exam"
    restored = service.load_book_chat_session(filepath)
    assert restored["messages"] == [{"role": "user", "content": "latest"}]
    assert restored["conversation_mode"] == "exam"


def test_book_chat_session_flush_zero_timeout_is_nonblocking(tmp_path, monkeypatch):
    filepath = str(tmp_path / "queued-chat-book.pdf")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    def _slow_persist(_path, _messages, _display_messages, conversation_mode="default"):
        _ = conversation_mode
        time.sleep(0.15)

    monkeypatch.setattr(service, "_persist_book_chat_session_to_disk", _slow_persist)
    service.queue_book_chat_session_save(
        filepath,
        [{"role": "user", "content": "queued"}],
        [{"role": "user", "content": "queued"}],
        conversation_mode="default",
    )

    started = time.perf_counter()
    assert service.flush_queued_book_chat_session_saves(timeout_ms=0) is False
    assert time.perf_counter() - started < 0.05
    assert service.flush_queued_book_chat_session_saves(timeout_ms=1000) is True


def test_book_chat_session_sync_save_still_persists_immediately(tmp_path, monkeypatch):
    filepath = str(tmp_path / "sync-chat-book.pdf")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    persisted = []

    monkeypatch.setattr(
        service,
        "_persist_book_chat_session_to_disk",
        lambda path, messages, display_messages, conversation_mode="default": persisted.append(
            (path, list(messages), list(display_messages), str(conversation_mode or "default"))
        ),
    )

    service.save_book_chat_session(
        filepath,
        [{"role": "user", "content": "sync"}],
        [{"role": "user", "content": "sync"}],
        conversation_mode="socratic",
    )

    assert persisted and persisted[-1][0] == filepath
    assert persisted[-1][3] == "socratic"
    assert service.load_book_chat_session(filepath)["messages"] == [{"role": "user", "content": "sync"}]
    assert service.load_book_chat_session(filepath)["conversation_mode"] == "socratic"


def test_book_chat_session_history_round_trip(tmp_path):
    filepath = str(tmp_path / "chat-history.pdf")

    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    service.save_book_chat_session(
        filepath,
        [
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "第一问"},
            {"role": "assistant", "content": "第一答"},
        ],
        [
            {"role": "user", "content": "第一问"},
            {"role": "assistant", "content": "第一答"},
        ],
    )

    archived = service.archive_book_chat_session(filepath, title="第一轮", conversation_mode="review")

    assert archived["title"] == "第一轮"
    assert archived["conversation_mode"] == "review"
    history = service.list_book_chat_session_history(filepath)
    assert len(history) == 1
    assert history[0]["session_id"] == archived["session_id"]
    assert history[0]["conversation_mode"] == "review"

    restored = service.restore_book_chat_session_from_history(filepath, archived["session_id"])
    assert restored["messages"][1]["content"] == "第一问"
    assert restored["display_messages"][1]["content"] == "第一答"

    assert service.delete_book_chat_session_history_item(filepath, archived["session_id"]) is True
    assert service.list_book_chat_session_history(filepath) == []


def test_fetch_available_models_success_clears_previous_error(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="copilot-token")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    def _get_json_error(_url, _headers):
        raise RuntimeError("temporary failure")

    monkeypatch.setattr(service.client, "get_json", _get_json_error)
    assert service.fetch_available_models("copilot", force_refresh=True) == []
    assert "temporary failure" in service.get_last_models_fetch_error()

    def _get_json_ok(_url, _headers):
        return {"data": [{"id": "gpt-4.1"}]}

    monkeypatch.setattr(service.client, "get_json", _get_json_ok)
    assert service.fetch_available_models("copilot", force_refresh=True) == ["gpt-4.1"]
    assert service.get_last_models_fetch_error() == ""


def test_orchestration_policy_prefers_api_model_context_window(tmp_path, monkeypatch):
    settings = LlmSettings(
        provider="copilot",
        model="model-a",
        copilot_token="copilot-token",
        model_context_window_tokens=32000,
    )
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    monkeypatch.setattr(
        service,
        "get_last_models_metadata",
        lambda: {"model-a": {"context_window": 128000}},
    )

    policy = service._get_orchestration_policy()

    assert policy["model_context_window_tokens"] == 128000
    assert policy["model_context_window_source"] == "api"
    assert policy["max_tool_context_chars_total"] > 18000


def test_orchestration_policy_uses_user_model_context_window_when_api_missing(tmp_path):
    settings = LlmSettings(
        provider="copilot",
        model="model-a",
        copilot_token="copilot-token",
        model_context_window_tokens=32000,
    )
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    policy = service._get_orchestration_policy()

    assert policy["model_context_window_tokens"] == 32000
    assert policy["model_context_window_source"] == "user"


def test_orchestration_policy_ignores_empty_api_model_context_window(tmp_path, monkeypatch):
    settings = LlmSettings(
        provider="copilot",
        model="model-a",
        copilot_token="copilot-token",
        model_context_window_tokens=32000,
    )
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    monkeypatch.setattr(
        service,
        "get_last_models_metadata",
        lambda: {"model-a": {"context_window": None}},
    )

    policy = service._get_orchestration_policy()

    assert policy["model_context_window_tokens"] == 32000
    assert policy["model_context_window_source"] == "user"


def test_orchestration_policy_handles_missing_user_model_context_window(tmp_path, monkeypatch):
    settings = LlmSettings(
        provider="copilot",
        model="model-a",
        copilot_token="copilot-token",
        model_context_window_tokens=0,
    )
    monkeypatch.setattr(settings, "model_context_window_tokens", None)
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    policy = service._get_orchestration_policy()

    assert policy["model_context_window_tokens"] == 0
    assert policy["model_context_window_source"] == "default"
    assert policy["max_tool_context_chars_total"] == 18000


def test_coerce_positive_int_accepts_context_window_units(tmp_path):
    service = LlmService(FakeRepository(str(tmp_path)))

    assert service._coerce_positive_int(None) == 0
    assert service._coerce_positive_int("128k") == 128000
    assert service._coerce_positive_int("1m") == 1000000


def test_fetch_available_models_byok_mode_uses_byok_endpoint(tmp_path, monkeypatch):
    settings = LlmSettings(
        provider="copilot",
        model="gpt-4.1-mini",
        copilot_token="copilot-token",
        byok_enabled=True,
        byok_api_key="byok-key",
        byok_base_url="https://byok.example.com",
        byok_model="custom-model",
    )
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    remote_calls = []

    def _get_json(url, headers):
        remote_calls.append(url)
        return {"data": [{"id": "custom-model"}, {"id": "custom-model-lite"}]}

    monkeypatch.setattr(service.client, "get_json", _get_json)

    models = service.fetch_available_models("copilot", force_refresh=True)

    assert models == ["custom-model", "custom-model-lite"]
    assert any("byok.example.com" in u for u in remote_calls)


def test_byok_enabled_but_invalid_keeps_copilot_channel(tmp_path, monkeypatch):
    settings = LlmSettings(
        provider="copilot",
        model="gpt-4.1-mini",
        copilot_token="copilot-token",
        byok_enabled=True,
        byok_api_key="",
        byok_base_url="https://byok.example.com",
        byok_model="custom-model",
    )
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    chat_calls = []

    def _fake_execute(adapter, req, model, base_url, api_key, **kwargs):
        from slicead.infrastructure.event_emitter import EventEmitter
        from slicead.infrastructure.provider_events import TextDeltaEvent, DoneEvent
        chat_calls.append((base_url, api_key, model))
        emitter = EventEmitter()
        emitter.emit(TextDeltaEvent(provider="openai", text=json.dumps({"explanation": "ok", "follow_ups": []}, ensure_ascii=False)))
        emitter.emit(DoneEvent(provider="openai", finish_reason="stop"))
        emitter.close()
        return emitter

    monkeypatch.setattr(service.provider_router, "execute", _fake_execute)

    explanation, follow_ups = service.request_explanation([
        {"role": "user", "content": "hello"}
    ])

    assert explanation == "ok"
    assert follow_ups == []
    assert chat_calls
    assert chat_calls[0][0] == "https://models.inference.ai.azure.com"
    assert chat_calls[0][1] == "copilot-token"
    assert chat_calls[0][2] == "gpt-4.1-mini"


def test_byok_valid_overrides_copilot_for_requests(tmp_path, monkeypatch):
    settings = LlmSettings(
        provider="copilot",
        model="gpt-4.1-mini",
        copilot_token="copilot-token",
        byok_enabled=True,
        byok_api_key="byok-key",
        byok_base_url="https://byok.example.com",
        byok_model="custom-model",
    )
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    chat_calls = []

    def _fake_execute(adapter, req, model, base_url, api_key, **kwargs):
        from slicead.infrastructure.event_emitter import EventEmitter
        from slicead.infrastructure.provider_events import TextDeltaEvent, DoneEvent
        chat_calls.append((base_url, api_key, model))
        emitter = EventEmitter()
        emitter.emit(TextDeltaEvent(provider="openai", text=json.dumps({"explanation": "ok", "follow_ups": []}, ensure_ascii=False)))
        emitter.emit(DoneEvent(provider="openai", finish_reason="stop"))
        emitter.close()
        return emitter

    monkeypatch.setattr(service.provider_router, "execute", _fake_execute)

    explanation, follow_ups = service.request_explanation([
        {"role": "user", "content": "hello"}
    ])

    assert explanation == "ok"
    assert follow_ups == []
    assert chat_calls
    assert chat_calls[0][0] == "https://byok.example.com"
    assert chat_calls[0][1] == "byok-key"
    assert chat_calls[0][2] == "custom-model"


def test_build_system_prompt_respects_context_controls(tmp_path):
    settings = LlmSettings(
        history_turns=2,
        context_max_chars=260,
    )
    repository = cast(
        LibraryRepository,
        FakeRepository(
            str(tmp_path),
            llm_settings=settings,
            history=["q1", "q2", "q3", "q4"],
        ),
    )
    service = LlmService(repository)

    long_context = "A" * 1000
    prompt = service.build_system_prompt(
        "选中文本",
        {"candidates": [{"id": "p1", "text": long_context}]},
    )

    assert "q1" not in prompt and "q2" not in prompt
    assert "q3" not in prompt and "q4" not in prompt
    assert "..." in prompt


def test_normalize_ocr_text_smooths_soft_line_breaks(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    raw_text = "第一行\n继续说明\n已结束。\n下一段"
    normalized = service._normalize_ocr_text(raw_text, max_chars=200)

    assert "第一行 继续说明" in normalized
    assert "已结束。\n下一段" in normalized


def test_clear_user_question_history(tmp_path):
    repository = cast(
        LibraryRepository,
        FakeRepository(str(tmp_path), history=["a", "b"]),
    )
    service = LlmService(repository)

    service.clear_user_question_history()

    assert repository.get_llm_question_history() == []


def test_extract_actions_from_text_page_entity(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    actions = service._extract_actions_from_text(["请跳到第 12 页并查看定义。"], max_page=200)

    assert len(actions) == 1
    assert actions[0]["type"] == "jump_page"
    assert actions[0]["page"] == 12


def test_request_explanation_include_actions(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="copilot-token")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    def _fake_chat(_base_url, _api_key, _model, _messages, tools=None, tool_choice=None):
        _ = tools
        _ = tool_choice
        return (
            json.dumps(
                {
                    "explanation": "请看相关页",
                    "follow_ups": ["为什么这样定义"],
                    "actions": [{"type": "jump_page", "page": 8, "label": "跳转到第 8 页"}],
                },
                ensure_ascii=False,
            ),
            [],
        )

    monkeypatch.setattr(service.client, "chat_openai_compatible", _fake_chat)

    explanation, followups, actions = service.request_explanation_with_actions(
        [{"role": "user", "content": "解释并跳到第8页"}],
    )

    assert explanation == "请看相关页"
    assert followups == ["为什么这样定义"]
    assert actions == [{"type": "jump_page", "page": 8, "label": "跳转到第 8 页"}]


def test_normalize_actions_supports_toc_preview_action(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    actions = service._normalize_actions(
        [
            {
                "type": "open_toc_editor_preview",
                "label": "预览目录",
                "filepath": "demo.pdf",
                "toc_candidates": [{"level": 1, "title": "第一章", "page": 1}],
            }
        ],
        max_page=100,
    )

    assert len(actions) == 1
    assert actions[0]["type"] == "continue_toc_draft_in_chat"
    assert actions[0]["filepath"] == "demo.pdf"
    assert actions[0]["toc_candidates"][0]["title"] == "第一章"


def test_edit_toc_is_blocked_in_toc_editor_preview_context(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    tool_system = service._build_explain_tool_system(has_file=True)

    result = service._execute_tool_request(
        "edit_toc",
        {"toc": [{"level": 1, "title": "目录", "page": 1}]},
        {
            "filepath": "demo.pdf",
            "tool_system": tool_system,
            "context_payload": {"toc_editor_preview_only": True},
        },
        emit_progress=False,
    )

    payload = json.loads(result)
    assert payload["ok"] is False
    assert payload["error"] == "tool_restricted_by_mode"
    assert "edit_toc" in payload["message"]
    assert "toc_candidates" in payload["message"]


def test_normalize_actions_supports_delete_actions(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    actions = service._normalize_actions(
        [
            {"type": "delete_mark", "mark_id": 13, "mark_type": "highlight"},
            {"type": "delete_textbox", "page": 4, "annot_xref": 22},
        ],
        max_page=200,
    )

    assert len(actions) == 2
    assert actions[0]["type"] == "delete_mark"
    assert actions[0]["mark_id"] == 13
    assert actions[1]["type"] == "delete_textbox"
    assert actions[1]["page"] == 4


def test_normalize_actions_keeps_epub_jump_anchor(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    actions = service._normalize_actions(
        [
            {"type": "jump_anchor", "location": "chapter-1.xhtml#part-a", "label": "跳到第一章"},
            {"type": "jump_anchor", "location": "chapter-1.xhtml#part-a", "label": "重复"},
        ],
        max_page=0,
    )

    assert actions == [
        {
            "type": "jump_anchor",
            "location": "chapter-1.xhtml#part-a",
            "label": "跳到第一章",
        }
    ]


def test_assess_toc_edit_risk_uses_threshold_and_danger_flags(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    low_risk = service._assess_toc_edit_risk({"changed": 2, "deleted": 0, "level_changed": 0})
    high_risk = service._assess_toc_edit_risk({"changed": 7, "deleted": 0, "level_changed": 0})
    delete_risk = service._assess_toc_edit_risk({"changed": 1, "deleted": 1, "level_changed": 0})

    assert low_risk["requires_confirmation"] is False
    assert high_risk["over_threshold"] is True
    assert high_risk["requires_confirmation"] is True
    assert delete_risk["requires_confirmation"] is True


def test_intermediate_plan_detection_matches_short_planning_text(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    assert service._looks_like_intermediate_plan("现在让我查看第24页的内容：", [], []) is True


def test_intermediate_plan_detection_ignores_normal_final_answer(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    text = "第24页不是目录页，目录偏移约为+21页，建议批量平移目录页码后再校验。"
    assert service._looks_like_intermediate_plan(text, [], []) is False


def test_parse_llm_json_supports_multiple_json_blocks(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    mixed = (
        "前置说明\n"
        "```json\n"
        "{\"explanation\": \"已完成联动调整\", \"follow_ups\": [], \"actions\": [{\"type\": \"jump_page\", \"page\": 150, \"label\": \"跳到第4章\"}]}\n"
        "```\n"
        "{\"toc_draft\": [{\"title\": \"第1章\", \"level\": 1, \"page\": 15}]}"
    )

    explanation, followups, actions = service._parse_llm_json(mixed)

    assert explanation == "已完成联动调整"
    assert followups == []
    assert actions[0]["type"] == "jump_page"
    assert actions[0]["page"] == 150


def test_extract_toc_draft_rows_from_text(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    mixed = (
        "说明文字\n"
        "{\"toc_draft\": ["
        "{\"title\": \"第1章 信息化发展\", \"level\": 1, \"page\": 15},"
        "{\"title\": \"1.1 信息与信息化\", \"level\": 2, \"page\": 15}"
        "]}"
    )

    rows = service._extract_toc_draft_rows_from_text(mixed)

    assert rows == [[1, "第1章 信息化发展", 15], [2, "1.1 信息与信息化", 15]]


def test_edit_toc_tool_writes_operations_directly(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    class FakePdfService:
        def __init__(self):
            self.written = None

        def get_toc(self, filepath):
            assert filepath == "demo.pdf"
            return [[1, "Intro", 1], [1, "Old", 5]]

        def write_toc(self, filepath, rows):
            assert filepath == "demo.pdf"
            self.written = [list(row) for row in rows]
            return True

    pdf_service = FakePdfService()
    execution_context = {
        "filepath": "demo.pdf",
        "pdf_service": pdf_service,
        "toc_draft_rows": [[1, "Draft", 9]],
    }

    result = json.loads(
        service._handle_tool_edit_toc(
            {
                "operations": [
                    {"op": "update", "index": 2, "level": 2, "title": "New", "page": 6}
                ]
            },
            execution_context,
        )
    )

    assert result["ok"] is True
    assert result["applied"] is True
    assert pdf_service.written == [[1, "Intro", 1], [2, "New", 6]]
    assert "toc_draft_rows" not in execution_context
    assert execution_context["pending_actions"][0]["type"] == "refresh_toc"
    assert execution_context["pending_actions"][0]["filepath"] == "demo.pdf"


def test_edit_toc_tool_writes_preview_candidates_when_toc_arg_is_unresolved(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    class FakePdfService:
        def __init__(self):
            self.written = None

        def get_toc(self, filepath):
            assert filepath == "demo.pdf"
            return []

        def write_toc(self, filepath, rows):
            assert filepath == "demo.pdf"
            self.written = [list(row) for row in rows]
            return True

    pdf_service = FakePdfService()
    execution_context = {
        "filepath": "demo.pdf",
        "pdf_service": pdf_service,
        "context_payload": {
            "toc_preview_candidates": [
                {"level": 1, "title": "Chapter 1", "page": 3},
                {"level": 2, "title": "Section 1.1", "page": 4},
            ]
        },
    }

    result = json.loads(service._handle_tool_edit_toc({"toc": "$step2_3.result"}, execution_context))

    assert result["ok"] is True
    assert pdf_service.written == [[1, "Chapter 1", 3], [2, "Section 1.1", 4]]
    assert execution_context["pending_actions"][0]["type"] == "refresh_toc"


def test_edit_toc_tool_writes_toc_from_result_ref(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    class FakePdfService:
        def __init__(self):
            self.written = None

        def get_toc(self, filepath):
            return []

        def write_toc(self, filepath, rows):
            self.written = [list(row) for row in rows]
            return True

    execution_context = {
        "filepath": "demo.pdf",
        "pdf_service": FakePdfService(),
        "_tool_result_store": {},
    }
    store = ToolResultStore.for_context(execution_context)
    result_ref = store.store(
        "toc_toolchain_build_draft",
        {},
        json.dumps(
            {
                "converted_toc": [
                    {"level": 1, "title": "Intro", "page": 2},
                    {"level": 1, "title": "Body", "page": 8},
                ]
            },
            ensure_ascii=False,
        ),
    )
    execution_context["_planner_subtask_result_refs"] = {"step2_3": result_ref}

    result = json.loads(service._handle_tool_edit_toc({"toc": "$step2_3.result"}, execution_context))

    assert result["ok"] is True
    assert execution_context["pdf_service"].written == [[1, "Intro", 2], [1, "Body", 8]]


def test_edit_toc_tool_chases_cached_empty_range_to_toc_draft_lines(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    class FakePdfService:
        def __init__(self):
            self.written = None

        def get_toc(self, filepath):
            return []

        def write_toc(self, filepath, rows):
            self.written = [list(row) for row in rows]
            return True

        def get_page_count(self, filepath):
            return 120

        def search_text(self, filepath, query, context_limit=160):
            pages = {
                "Preface": 8,
                "Introduction": 21,
                "Part One": 26,
            }
            page = pages.get(str(query or "").strip())
            if not page:
                return {"items": []}
            return {"items": [{"page_index": page - 1}]}

    execution_context = {
        "filepath": "demo.pdf",
        "pdf_service": FakePdfService(),
        "_tool_result_store": {},
    }
    store = ToolResultStore.for_context(execution_context)
    original_ref = store.store(
        "toc_toolchain_build_draft",
        {},
        json.dumps(
            {
                "page_range": "5-6",
                "lines": [
                    {
                        "text": "Contents Preface (1) Introduction (14) Part One (19)",
                        "source_page": 5,
                        "page": 5,
                        "x0": 0,
                        "y0": 0,
                    }
                ],
                "converted_toc": [],
            },
            ensure_ascii=False,
        ),
    )
    wrapper_ref = store.store(
        "read_cached_tool_result",
        {},
        json.dumps(
            {
                "ok": True,
                "mode": "range",
                "text": "",
                "result_id": original_ref,
                "result_ref": original_ref,
                "tool": "toc_toolchain_build_draft",
            },
            ensure_ascii=False,
        ),
    )

    result = json.loads(service._handle_tool_edit_toc({"toc": wrapper_ref}, execution_context))

    assert result["ok"] is True
    assert execution_context["pdf_service"].written[-3:] == [
        [1, "Preface", 8],
        [1, "Introduction", 21],
        [1, "Part One", 26],
    ]
    assert execution_context["toc_toolchain_converted_toc"]


def test_parse_execution_plan_supports_task_decomposition_and_parallel(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    raw_plan = json.dumps(
        {
            "needs_tools": True,
            "task": "确认目录页并读取内容",
            "steps": [
                {
                    "id": "scan_pages",
                    "title": "并行扫描候选页",
                    "execution": "parallel",
                    "subtasks": [
                        {"id": "scan_1", "tool": "read_page_text", "arguments": {"page_number": 1}, "goal": "扫描第1页"},
                        {"id": "scan_2", "tool": "read_page_text", "arguments": {"page_number": 2}, "goal": "扫描第2页"},
                    ],
                },
                {
                    "id": "read_toc",
                    "title": "读取目录草案",
                    "execution": "sequential",
                    "subtasks": [
                        {"id": "toc_1", "tool": "get_toc", "arguments": {}, "goal": "读取已有目录"}
                    ],
                },
            ],
            "final_response_hint": "输出目录判断结论",
        },
        ensure_ascii=False,
    )

    plan = service._parse_execution_plan(raw_plan, {"read_page_text", "get_toc"})

    assert plan is not None
    assert plan.needs_tools is True
    assert plan.task == "确认目录页并读取内容"
    assert len(plan.steps) == 2
    assert plan.steps[0].execution == "parallel"
    assert [item.tool for item in plan.steps[0].subtasks] == ["read_page_text", "read_page_text"]
    assert plan.steps[1].subtasks[0].tool == "get_toc"


def test_parse_execution_plan_skips_malformed_json_candidate(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    raw_plan = (
        'planner draft: {"needs_tools": true "steps": [{"subtasks": []}]}\n'
        + json.dumps(
            {
                "needs_tools": False,
                "task": "直接回答",
                "steps": [],
                "final_response_hint": "无需工具",
            },
            ensure_ascii=False,
        )
    )

    plan = service._parse_execution_plan(raw_plan, {"read_page_text"})

    assert plan is not None
    assert plan.needs_tools is False
    assert plan.task == "直接回答"
    assert plan.final_response_hint == "无需工具"


def test_request_execution_plan_repairs_markdown_planner_response(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    responses = iter(
        [
            "## Task plan\n\n1. Read the current page\n2. Summarize the page",
            json.dumps(
                {
                    "needs_tools": True,
                    "task": "read current page",
                    "steps": [
                        {
                            "id": "read_page",
                            "title": "Read page",
                            "execution": "sequential",
                            "done_when": "Page text is available",
                            "subtasks": [
                                {
                                    "id": "read_1",
                                    "tool": "read_page_text",
                                    "arguments": {"page_number": 1},
                                    "goal": "Read page text",
                                }
                            ],
                        }
                    ],
                    "final_response_hint": "Summarize the page",
                },
                ensure_ascii=False,
            ),
        ]
    )
    captured_message_counts: list[int] = []

    monkeypatch.setattr(
        service,
        "_resolve_chat_channel",
        lambda _execution_context: ResolvedLlmChannel(mode="primary", model="m", api_key="k", base_url="u"),
    )

    def _fake_chat(_channel, planner_messages, **_options):
        captured_message_counts.append(len(planner_messages))
        return next(responses), []

    def _fake_execute(adapter, req, model, base_url, api_key, **kwargs):
        from slicead.infrastructure.event_emitter import EventEmitter
        from slicead.infrastructure.provider_events import TextDeltaEvent, DoneEvent
        text, _tool_calls = _fake_chat(None, req.messages)
        emitter = EventEmitter()
        emitter.emit(TextDeltaEvent(provider="openai", text=text))
        emitter.emit(DoneEvent(provider="openai", finish_reason="stop"))
        emitter.close()
        return emitter

    monkeypatch.setattr(service.provider_router, "execute", _fake_execute)
    execution_context = {
        "tool_system": service._build_explain_tool_system(has_file=True),
        "request_trace": {"request_id": "req-repair"},
    }

    plan = service._request_execution_plan(
        [{"role": "user", "content": "read and summarize current page"}],
        [],
        execution_context,
    )

    assert plan is not None
    assert plan.needs_tools is True
    assert plan.steps[0].subtasks[0].tool == "read_page_text"
    assert captured_message_counts == [2, 3]
    assert execution_context["request_trace"]["planner_repair_attempted"] is True
    assert execution_context["request_trace"]["planner_repair_raw_chars"] > 0


def test_request_execution_plan_empty_responses_return_no_plan_with_trace(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    responses = iter(["", ""])

    monkeypatch.setattr(
        service,
        "_resolve_chat_channel",
        lambda _execution_context: ResolvedLlmChannel(mode="primary", model="m", api_key="k", base_url="u"),
    )

    def _fake_execute(adapter, req, model, base_url, api_key, **kwargs):
        from slicead.infrastructure.event_emitter import EventEmitter
        from slicead.infrastructure.provider_events import TextDeltaEvent, DoneEvent
        emitter = EventEmitter()
        emitter.emit(TextDeltaEvent(provider="openai", text=next(responses)))
        emitter.emit(DoneEvent(provider="openai", finish_reason="stop"))
        emitter.close()
        return emitter

    monkeypatch.setattr(service.provider_router, "execute", _fake_execute)
    execution_context = {
        "tool_system": service._build_explain_tool_system(has_file=True),
        "request_trace": {"request_id": "req-empty-planner"},
    }

    plan = service._request_execution_plan(
        [{"role": "user", "content": "build toc"}],
        [],
        execution_context,
    )

    assert plan is None
    assert execution_context["request_trace"]["planner_repair_attempted"] is True
    assert execution_context["request_trace"]["planner_raw_chars"] == 0
    assert execution_context["request_trace"]["planner_repair_raw_chars"] == 0
    assert execution_context["request_trace"]["planner_terminal_reason"] == "planner_empty_response"
    assert "empty response" in execution_context["request_trace"]["planner_error"]


def test_plan_engine_reports_empty_planner_response_without_bubbling(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    def _fake_empty_plan(_messages, _tools, execution_context):
        trace = execution_context["request_trace"]
        trace["planner_terminal_reason"] = "planner_empty_response"
        trace["planner_error"] = "Planner returned empty response from model; no executable JSON plan was available."
        return None

    monkeypatch.setattr(service, "_request_execution_plan", _fake_empty_plan)
    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
        "orchestration_policy": service._get_orchestration_policy(),
        "request_trace": {"request_id": "req-empty-planner-engine", "tool_calls": 0},
    }

    explanation, followups, actions = service.plan_engine.request_with_planner(
        [{"role": "user", "content": "build toc"}],
        [],
        execution_context,
    )

    assert "Planner returned empty response" in explanation
    assert "Tool-loop fallback is disabled" in explanation
    assert followups == []
    assert actions == []
    assert execution_context["request_trace"]["state"] == "PlannerFailed"
    assert execution_context["request_trace"]["planner_terminal_reason"] == "planner_empty_response"


def test_request_execution_plan_raw_records_response_read_timeout(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    channel = ResolvedLlmChannel(mode="primary", model="m", api_key="k", base_url="https://example.test")
    execution_context = {"request_trace": {"request_id": "req-planner-read-timeout"}}
    error_text = (
        "Network request failed after 4 attempt(s); retried=yes; endpoint=example.test; "
        "last_error=Network timeout after 45s: The read operation timed out"
    )

    def _raise_read_timeout(*_args, **_kwargs):
        raise RuntimeError(error_text)

    monkeypatch.setattr(service.provider_router, "execute", _raise_read_timeout)

    with pytest.raises(RuntimeError) as exc_info:
        service._request_execution_plan_raw(
            channel,
            [{"role": "user", "content": "plan"}],
            execution_context=execution_context,
        )

    trace = execution_context["request_trace"]
    assert not isinstance(exc_info.value, TimeoutError)
    assert str(exc_info.value) == error_text
    assert trace["planner_response_read_timeout"] is True
    assert trace["planner_terminal_reason"] == "planner_response_read_timeout"
    assert trace["planner_response_read_timeout_endpoint"] == "example.test"
    assert trace["planner_response_read_timeout_path"] == "/v1/chat/completions"
    assert trace["planner_response_read_timeout_seconds"] == service.PLANNER_TIMEOUT_SECONDS
    assert trace["planner_response_read_timeout_attempt"] == service.PLANNER_NETWORK_MAX_ATTEMPTS
    assert trace["planner_response_read_timeout_max_attempts"] == service.PLANNER_NETWORK_MAX_ATTEMPTS


def test_plan_engine_preserves_planner_response_read_timeout_reason(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    def _raise_read_timeout(_messages, _tools, execution_context):
        trace = execution_context["request_trace"]
        trace["planner_response_read_timeout"] = True
        trace["planner_terminal_reason"] = "planner_response_read_timeout"
        raise RuntimeError("Network timeout after 45s: The read operation timed out")

    monkeypatch.setattr(service, "_request_execution_plan", _raise_read_timeout)
    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
        "orchestration_policy": service._get_orchestration_policy(),
        "request_trace": {"request_id": "req-planner-read-timeout-engine", "tool_calls": 0},
    }

    explanation, followups, actions = service.plan_engine.request_with_planner(
        [{"role": "user", "content": "build toc"}],
        [],
        execution_context,
    )

    assert "Planner request failed" in explanation
    assert "read operation timed out" in explanation
    assert followups == []
    assert actions == []
    assert execution_context["request_trace"]["state"] == "PlannerFailed"
    assert execution_context["request_trace"]["planner_terminal_reason"] == "planner_response_read_timeout"


def test_plan_result_ref_resolution_supports_step_number_alias(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    execution_context: dict[str, Any] = {}

    service._remember_plan_subtask_result(
        execution_context,
        LlmPlanSubtask(id="1.1", tool="locate_toc_pages_by_text", arguments={}),
        "tool_result:1:locate_toc_pages_by_text",
        ok=True,
        step_id="step_1",
    )

    resolved = service._resolve_plan_subtask_arguments(
        {
            "page_range": "$step1.1.result_id",
            "nested": ["${step_1.1.result_ref}"],
        },
        execution_context,
    )

    assert resolved["page_range"] == "tool_result:1:locate_toc_pages_by_text"
    assert resolved["nested"] == ["tool_result:1:locate_toc_pages_by_text"]


def test_toc_toolchain_page_range_uses_cached_locator_pages_and_fallback(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    execution_context: dict[str, Any] = {"context_payload": {"toc_page_range": "2-4"}}
    store = ToolResultStore.for_context(execution_context)
    assert store is not None
    result_ref = store.store(
        "locate_toc_pages_by_text",
        {},
        json.dumps({"pages": [3, 4, 7]}, ensure_ascii=False),
    )

    assert service._toc_toolchain_page_range({"page_range": result_ref}, execution_context) == "3,4,7"
    assert service._toc_toolchain_page_range({"page_range": "$missing.result_id"}, execution_context) == "2-4"
    assert service._toc_toolchain_page_range({"page_range": "$missing.result_id"}, {}) == "1-10"


def test_build_execution_plan_messages_isolates_planner_from_chat_history(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    tool_catalog = [
        {
            "name": "read_page_text",
            "description": "read",
            "parameters": {"type": "object"},
            "policy": {"readonly": True, "parallel_safe": True, "retryable": True},
        }
    ]

    planner_messages = service._build_execution_plan_messages(
        [
            {"role": "system", "content": "普通对话系统提示"},
            {"role": "user", "content": "导入11-20"},
            {"role": "assistant", "content": "开始执行——第一步：并行读取页面"},
        ],
        tool_catalog,
        {
            "filepath": "demo.pdf",
            "document_format": "pdf",
            "pdf_page_count": 46,
            "context_payload": {"current_page": 16, "page_count": 46},
        },
    )

    assert [item["role"] for item in planner_messages] == ["system", "user"]
    assert "只输出严格 JSON" in planner_messages[0]["content"]
    assert "Return strict JSON only" in planner_messages[1]["content"]
    assert "普通对话系统提示" not in planner_messages[0]["content"]
    assert "普通对话系统提示" not in planner_messages[1]["content"]


def test_build_execution_plan_messages_compacts_tool_catalog_for_planner(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    tool_catalog = service._build_tool_catalog(tool_system=service._build_explain_tool_system(has_file=True))
    full_catalog_chars = len(json.dumps(tool_catalog, ensure_ascii=False, default=str, separators=(",", ":")))
    execution_context = {
        "filepath": "demo.pdf",
        "document_format": "pdf",
        "pdf_page_count": 46,
        "context_payload": {"current_page": 16, "page_count": 46},
        "request_trace": {"request_id": "req-planner-size"},
    }

    planner_messages = service._build_execution_plan_messages(
        [{"role": "user", "content": "总结第 11-20 页"}],
        tool_catalog,
        execution_context,
    )

    trace = execution_context["request_trace"]
    assert trace["planner_tool_catalog_compacted"] is True
    assert trace["planner_tool_catalog_original_chars"] == full_catalog_chars
    assert trace["planner_tool_catalog_chars"] < full_catalog_chars
    assert trace["planner_prompt_chars"] == len(planner_messages[0]["content"])
    assert "read_cached_tool_result" in planner_messages[0]["content"]
    assert '"parameters"' not in planner_messages[0]["content"]


def test_filter_execution_plan_tool_catalog_keeps_toc_tools_for_toc_intent(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    tool_catalog = service._build_tool_catalog(tool_system=service._build_explain_tool_system(has_file=True))
    execution_context = {"request_trace": {"request_id": "req-toc-filter"}}

    filtered = service._filter_execution_plan_tool_catalog(
        tool_catalog,
        [{"role": "user", "content": "帮我生成目录并校准页码"}],
        execution_context,
    )

    names = {str(item.get("name", "") or "") for item in filtered}
    assert execution_context["request_trace"]["planner_tool_catalog_filter"] == "toc"
    assert len(filtered) < len(tool_catalog)
    assert "toc_toolchain_build_draft" in names
    assert "edit_toc" in names
    assert "import_vocabulary_words_to_anki" not in names


def test_request_explanation_supports_parallel_subtasks(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="copilot-token", orchestration_mode="deep")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    monkeypatch.setattr(PdfService, "scan_structure_status", lambda self, filepath: "structured")
    monkeypatch.setattr(PdfService, "get_page_count", lambda self, filepath: 20)

    plan = LlmTaskPlan(
        task="并行读取两个候选页",
        needs_tools=True,
        steps=[
            LlmPlanStep(
                id="parallel_read",
                title="并行读取候选页",
                execution="parallel",
                subtasks=[
                    LlmPlanSubtask(id="page_1", tool="read_page_text", arguments={"page_number": 1}, goal="读取第1页"),
                    LlmPlanSubtask(id="page_2", tool="read_page_text", arguments={"page_number": 2}, goal="读取第2页"),
                ],
            )
        ],
        final_response_hint="总结候选页",
    )
    monkeypatch.setattr(service, "_request_execution_plan", lambda *args, **kwargs: plan)
    monkeypatch.setattr(
        service,
        "_request_planned_summary",
        lambda *args, **kwargs: json.dumps({"explanation": "已并行读取完成", "follow_ups": [], "actions": []}, ensure_ascii=False),
    )

    active_calls = 0
    max_active = 0
    lock = threading.Lock()

    def _fake_get_page_text(self, filepath, page_number, max_length=4000):
        nonlocal active_calls, max_active
        _ = filepath
        _ = max_length
        with lock:
            active_calls += 1
            max_active = max(max_active, active_calls)
        time.sleep(0.05)
        with lock:
            active_calls -= 1
        return f"第 {page_number + 1} 页内容"

    monkeypatch.setattr(PdfService, "get_page_text", _fake_get_page_text)

    explanation, followups, actions = service.request_explanation_with_actions(
        [{"role": "user", "content": "帮我确认前两页的定义差异"}],
        filepath="demo.pdf",
    )

    assert explanation == "已并行读取完成"
    assert followups == []
    assert actions == []
    assert max_active >= 2


def test_request_explanation_replans_only_failed_subtasks(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="copilot-token", orchestration_mode="deep")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    monkeypatch.setattr(PdfService, "scan_structure_status", lambda self, filepath: "structured")
    monkeypatch.setattr(PdfService, "get_page_count", lambda self, filepath: 20)

    initial_plan = LlmTaskPlan(
        task="读取两个候选页",
        needs_tools=True,
        steps=[
            LlmPlanStep(
                id="step_read",
                title="读取候选页",
                execution="sequential",
                subtasks=[
                    LlmPlanSubtask(id="page_1", tool="read_page_text", arguments={"page_number": 1}, goal="读取第1页"),
                    LlmPlanSubtask(id="page_2", tool="read_page_text", arguments={"page_number": 2}, goal="读取第2页"),
                ],
            )
        ],
        final_response_hint="总结读取结果",
    )
    monkeypatch.setattr(service, "_request_execution_plan", lambda *args, **kwargs: initial_plan)
    monkeypatch.setattr(
        service,
        "_request_planned_summary",
        lambda *args, **kwargs: json.dumps({"explanation": "已局部重规划完成", "follow_ups": [], "actions": []}, ensure_ascii=False),
    )

    page_calls = {0: 0, 1: 0}

    def _fake_get_page_text(self, filepath, page_number, max_length=4000):
        _ = filepath
        _ = max_length
        page_calls[page_number] = page_calls.get(page_number, 0) + 1
        if page_number == 1 and page_calls[page_number] == 1:
            raise RuntimeError("temporary read failure")
        return f"第 {page_number + 1} 页内容"

    monkeypatch.setattr(PdfService, "get_page_text", _fake_get_page_text)

    replan_calls = []

    def _fake_local_replan(_messages, _plan, failed_step, failed_records, _execution_records, _tools, _execution_context):
        replan_calls.append((failed_step.id, [item.subtask_id for item in failed_records]))
        return LlmPlanStep(
            id="repair_read",
            title="只重试失败页",
            execution="sequential",
            subtasks=[
                LlmPlanSubtask(id="repair_page_2", tool="read_page_text", arguments={"page_number": 2}, goal="重试第2页"),
            ],
        )

    monkeypatch.setattr(service, "_request_local_replan", _fake_local_replan)

    explanation, followups, actions = service.request_explanation_with_actions(
        [{"role": "user", "content": "先分别读取两个候选页，再告诉我差别"}],
        filepath="demo.pdf",
    )

    assert explanation == "已局部重规划完成"
    assert followups == []
    assert actions == []
    assert replan_calls == [("step_read", ["page_2"])]
    assert page_calls[0] == 1
    assert page_calls[1] == 2


def test_planner_local_replan_exception_is_reported_without_bubbling(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    plan = LlmTaskPlan(
        task="repair failed read",
        needs_tools=True,
        steps=[
            LlmPlanStep(
                id="step_read",
                title="read",
                subtasks=[LlmPlanSubtask(id="read_page", tool="read_page_text", arguments={"page_number": 1})],
            )
        ],
    )
    failed_record = LlmExecutionRecord(
        step_id="step_read",
        subtask_id="read_page",
        tool="read_page_text",
        ok=False,
        error="temporary failure",
    )

    monkeypatch.setattr(service, "_request_execution_plan", lambda *args, **kwargs: plan)
    monkeypatch.setattr(service, "_execute_plan_step", lambda *args, **kwargs: [failed_record])
    monkeypatch.setattr(service, "_request_local_replan", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("replan prompt failed")))
    monkeypatch.setattr(
        service,
        "_request_planned_summary",
        lambda *args, **kwargs: json.dumps({"explanation": "partial failure summarized", "follow_ups": [], "actions": []}),
    )

    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
        "orchestration_policy": service._get_orchestration_policy(),
        "request_trace": {"request_id": "req-replan-failure", "tool_calls": 0},
    }

    explanation, followups, actions = service.plan_engine.request_with_planner(
        [{"role": "user", "content": "read and repair"}],
        [{"type": "function", "function": {"name": "read_page_text"}}],
        execution_context,
    )

    assert explanation == "partial failure summarized"
    assert followups == []
    assert actions == []
    assert execution_context["request_trace"]["planner_terminal_reason"] == "planner_replan_failed"
    assert "replan prompt failed" in execution_context["request_trace"]["planner_error"]


def test_planner_summary_exception_is_reported_without_bubbling(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    plan = LlmTaskPlan(
        task="summarize read",
        needs_tools=True,
        steps=[
            LlmPlanStep(
                id="step_read",
                title="read",
                subtasks=[LlmPlanSubtask(id="read_page", tool="read_page_text", arguments={"page_number": 1})],
            )
        ],
    )
    ok_record = LlmExecutionRecord(
        step_id="step_read",
        subtask_id="read_page",
        tool="read_page_text",
        ok=True,
        content='{"ok": true}',
    )

    monkeypatch.setattr(service, "_request_execution_plan", lambda *args, **kwargs: plan)
    monkeypatch.setattr(service, "_execute_plan_step", lambda *args, **kwargs: [ok_record])
    monkeypatch.setattr(service, "_request_planned_summary", lambda *args, **kwargs: (_ for _ in ()).throw(TimeoutError("The read operation timed out")))

    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
        "orchestration_policy": service._get_orchestration_policy(),
        "request_trace": {"request_id": "req-summary-timeout", "tool_calls": 0},
    }

    explanation, followups, actions = service.plan_engine.request_with_planner(
        [{"role": "user", "content": "read then summarize"}],
        [{"type": "function", "function": {"name": "read_page_text"}}],
        execution_context,
    )

    assert "summary generation failed" in explanation
    assert "The read operation timed out" in explanation
    assert followups == []
    assert actions == []
    assert execution_context["request_trace"]["state"] == "PlannerSummaryFailed"
    assert execution_context["request_trace"]["planner_terminal_reason"] == "planner_summary_failed"


def test_request_explanation_fast_mode_routes_to_tool_loop(tmp_path, monkeypatch):
    settings = LlmSettings(
        provider="copilot",
        copilot_token="copilot-token",
        orchestration_mode="fast",
    )
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    monkeypatch.setattr(PdfService, "scan_structure_status", lambda self, filepath: "structured")
    monkeypatch.setattr(PdfService, "get_page_count", lambda self, filepath: 20)
    monkeypatch.setattr(service, "_maybe_update_global_skills", lambda *args, **kwargs: None)
    monkeypatch.setattr(service, "_maybe_update_book_skills", lambda *args, **kwargs: None)

    planner_called = False

    def _fake_planner(*args, **kwargs):
        nonlocal planner_called
        planner_called = True
        return "planner-answer", [], []

    monkeypatch.setattr(service, "_request_explanation_with_planner", _fake_planner)
    monkeypatch.setattr(service.tool_runtime, "request_with_tool_loop_via_events", lambda *args, **kwargs: ("tool-loop-answer", [], []))

    explanation, followups, actions = service.request_explanation_with_actions(
        [{"role": "user", "content": "帮我看一下这段话是什么意思"}],
        filepath="demo.pdf",
    )
    trace = service.get_last_request_trace()

    assert explanation == "tool-loop-answer"
    assert followups == []
    assert actions == []
    assert planner_called is False
    assert trace.get("route") == "tool_loop"
    assert trace.get("planner_enabled") is False


def test_request_explanation_deep_mode_routes_to_planner(tmp_path, monkeypatch):
    settings = LlmSettings(
        provider="copilot",
        copilot_token="copilot-token",
        orchestration_mode="deep",
    )
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    monkeypatch.setattr(PdfService, "scan_structure_status", lambda self, filepath: "structured")
    monkeypatch.setattr(PdfService, "get_page_count", lambda self, filepath: 20)
    monkeypatch.setattr(service, "_maybe_update_global_skills", lambda *args, **kwargs: None)
    monkeypatch.setattr(service, "_maybe_update_book_skills", lambda *args, **kwargs: None)

    monkeypatch.setattr(service, "_request_explanation_with_planner", lambda *args, **kwargs: ("planner-answer", [], []))

    tool_loop_called = False

    def _fake_tool_loop(*args, **kwargs):
        nonlocal tool_loop_called
        tool_loop_called = True
        return "tool-loop-answer", [], []

    monkeypatch.setattr(service.tool_runtime, "request_with_tool_loop_via_events", _fake_tool_loop)

    explanation, followups, actions = service.request_explanation_with_actions(
        [{"role": "user", "content": "先拆解任务再执行并总结"}],
        filepath="demo.pdf",
    )
    trace = service.get_last_request_trace()

    assert explanation == "planner-answer"
    assert followups == []
    assert actions == []
    assert tool_loop_called is False
    assert trace.get("route") == "planner"
    assert trace.get("planner_enabled") is True
    assert trace.get("planner_used") is True


def test_planner_manual_mode_prompts_after_round_budget(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="copilot-token", tool_capability_mode="manual")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)
    plan = LlmTaskPlan(
        task="read two steps",
        needs_tools=True,
        steps=[
            LlmPlanStep(id="step_1", title="step 1", execution="sequential", subtasks=[]),
            LlmPlanStep(id="step_2", title="step 2", execution="sequential", subtasks=[]),
        ],
    )
    monkeypatch.setattr(service, "_request_execution_plan", lambda *args, **kwargs: plan)
    monkeypatch.setattr(
        service,
        "_execute_plan_step",
        lambda step, *_args, **_kwargs: [
            LlmExecutionRecord(step_id=step.id, subtask_id=f"{step.id}_task", tool="get_current_page", ok=True, content="{\"ok\": true}")
        ],
    )
    monkeypatch.setattr(
        service,
        "_request_planned_summary",
        lambda *args, **kwargs: json.dumps({"explanation": "planner done", "follow_ups": [], "actions": []}, ensure_ascii=False),
    )
    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
        "orchestration_policy": {
            "max_tool_loop_rounds": 1,
            "max_tool_calls_per_request": 50,
            "max_request_duration_ms": 120000,
            "tool_capability_mode": "manual",
        },
        "request_trace": {"request_id": "req-planner-manual", "tool_calls": 0},
    }
    continuation_calls = []

    explanation, followups, actions = service.plan_engine.request_with_planner(
        [{"role": "user", "content": "分两步读取"}],
        [{"type": "function", "function": {"name": "get_current_page"}}],
        execution_context,
        continuation_callback=lambda loop_count, reason: continuation_calls.append((loop_count, reason)) or True,
    )

    assert explanation == "planner done"
    assert followups == []
    assert actions == []
    assert continuation_calls == [(1, "max_rounds_exceeded")]
    assert execution_context["request_trace"].get("round_budget_extensions") == 1


def test_planner_full_mode_skips_round_budget_prompt(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="copilot-token", tool_capability_mode="full")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)
    plan = LlmTaskPlan(
        task="read two steps",
        needs_tools=True,
        steps=[
            LlmPlanStep(id="step_1", title="step 1", execution="sequential", subtasks=[]),
            LlmPlanStep(id="step_2", title="step 2", execution="sequential", subtasks=[]),
        ],
    )
    monkeypatch.setattr(service, "_request_execution_plan", lambda *args, **kwargs: plan)
    monkeypatch.setattr(
        service,
        "_execute_plan_step",
        lambda step, *_args, **_kwargs: [
            LlmExecutionRecord(step_id=step.id, subtask_id=f"{step.id}_task", tool="get_current_page", ok=True, content="{\"ok\": true}")
        ],
    )
    monkeypatch.setattr(
        service,
        "_request_planned_summary",
        lambda *args, **kwargs: json.dumps({"explanation": "planner done", "follow_ups": [], "actions": []}, ensure_ascii=False),
    )
    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
        "orchestration_policy": {
            "max_tool_loop_rounds": 1,
            "max_tool_calls_per_request": 50,
            "max_request_duration_ms": 120000,
            "tool_capability_mode": "full",
        },
        "request_trace": {"request_id": "req-planner-full", "tool_calls": 0},
    }
    continuation_calls = []

    explanation, followups, actions = service.plan_engine.request_with_planner(
        [{"role": "user", "content": "分两步读取"}],
        [{"type": "function", "function": {"name": "get_current_page"}}],
        execution_context,
        continuation_callback=lambda loop_count, reason: continuation_calls.append((loop_count, reason)) or False,
    )

    assert explanation == "planner done"
    assert followups == []
    assert actions == []
    assert continuation_calls == []
    assert execution_context["request_trace"].get("round_budget_extensions") is None


def test_request_explanation_planner_network_error_stops_without_tool_loop(tmp_path, monkeypatch):
    settings = LlmSettings(
        provider="copilot",
        copilot_token="copilot-token",
        orchestration_mode="deep",
    )
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    monkeypatch.setattr(PdfService, "scan_structure_status", lambda self, filepath: "structured")
    monkeypatch.setattr(PdfService, "get_page_count", lambda self, filepath: 20)
    monkeypatch.setattr(service, "_maybe_update_global_skills", lambda *args, **kwargs: None)
    monkeypatch.setattr(service, "_maybe_update_book_skills", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        service,
        "_request_execution_plan",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("Network error: empty response body")),
    )
    tool_loop_called = False

    def _fake_tool_loop(*args, **kwargs):
        nonlocal tool_loop_called
        tool_loop_called = True
        return "tool-loop-answer", [], []

    monkeypatch.setattr(service.tool_runtime, "request_with_tool_loop_via_events", _fake_tool_loop)

    explanation, followups, actions = service.request_explanation_with_actions(
        [{"role": "user", "content": "先拆解任务再执行并总结"}],
        filepath="demo.pdf",
    )
    trace = service.get_last_request_trace()

    assert "Planner request failed" in explanation
    assert "empty response body" in explanation
    assert followups == []
    assert actions == []
    assert tool_loop_called is False
    assert trace.get("route") == "planner"
    assert trace.get("planner_enabled") is True
    assert trace.get("planner_used") is True
    assert trace.get("planner_terminal_reason") == "planner_request_failed"
    assert "empty response body" in str(trace.get("planner_error", ""))


def test_orchestrator_catches_planner_runtime_error(tmp_path, monkeypatch):
    settings = LlmSettings(
        provider="copilot",
        copilot_token="copilot-token",
        orchestration_mode="deep",
    )
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    monkeypatch.setattr(PdfService, "scan_structure_status", lambda self, filepath: "structured")
    monkeypatch.setattr(PdfService, "get_page_count", lambda self, filepath: 20)
    monkeypatch.setattr(service, "_maybe_update_global_skills", lambda *args, **kwargs: None)
    monkeypatch.setattr(service, "_maybe_update_book_skills", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        service,
        "_request_explanation_with_planner",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("Network error: empty response body")),
    )
    monkeypatch.setattr(
        service.tool_runtime,
        "request_with_tool_loop_via_events",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("tool loop should not be called")),
    )

    explanation, followups, actions = service.request_explanation_with_actions(
        [{"role": "user", "content": "先拆解任务再执行并总结"}],
        filepath="demo.pdf",
    )
    trace = service.get_last_request_trace()

    assert "Planner request failed" in explanation
    assert "empty response body" in explanation
    assert followups == []
    assert actions == []
    assert trace.get("route") == "planner"
    assert trace.get("planner_used") is True
    assert trace.get("planner_terminal_reason") == "planner_request_failed"
    assert "empty response body" in str(trace.get("planner_error", ""))


def test_planner_missing_required_anki_import_stops_without_tool_loop(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="copilot-token", orchestration_mode="deep")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    monkeypatch.setattr(PdfService, "scan_structure_status", lambda self, filepath: "structured")
    monkeypatch.setattr(PdfService, "get_page_count", lambda self, filepath: 20)
    monkeypatch.setattr(service, "_maybe_update_global_skills", lambda *args, **kwargs: None)
    monkeypatch.setattr(service, "_maybe_update_book_skills", lambda *args, **kwargs: None)

    plan = LlmTaskPlan(
        task="prepare vocabulary import",
        needs_tools=True,
        steps=[
            LlmPlanStep(
                id="read_only_context",
                title="read context",
                subtasks=[
                    LlmPlanSubtask(id="read_page", tool="read_page_text", arguments={"page_number": 1}),
                ],
            )
        ],
    )
    monkeypatch.setattr(service, "_request_execution_plan", lambda *args, **kwargs: plan)
    monkeypatch.setattr(
        service,
        "_request_planned_summary",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("summary should not run")),
    )

    tool_loop_called = False

    def _fake_tool_loop(*args, **kwargs):
        nonlocal tool_loop_called
        tool_loop_called = True
        return "tool-loop-answer", [], []

    monkeypatch.setattr(service.tool_runtime, "request_with_tool_loop_via_events", _fake_tool_loop)

    explanation, followups, actions = service.request_explanation_with_actions(
        [
            {
                "role": "user",
                "content": "\u5c06\u8be5\u9875\u5355\u8bcd\u91cd\u65b0\u5bfc\u5165\u5230\u603b\u8bcd\u5e93\u724c\u7ec4,\u5e26\u91ca\u4e49",
            }
        ],
        filepath="demo.pdf",
    )
    trace = service.get_last_request_trace()

    assert "import_vocabulary_words_to_anki" in explanation
    assert followups == []
    assert actions == []
    assert tool_loop_called is False
    assert trace.get("route") == "planner"
    assert trace.get("planner_terminal_reason") == "planner_missing_required_tool"
    assert trace.get("planner_incomplete_required_tool") == "import_vocabulary_words_to_anki"


def test_planner_requires_vocabulary_extract_before_importing_raw_text(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    tool_system = service._build_explain_tool_system(has_file=True)
    tools = service._tool_schemas_from_system(tool_system)
    execution_context = {"tool_system": tool_system}
    plan = LlmTaskPlan(
        task="prepare vocabulary import",
        needs_tools=True,
        steps=[
            LlmPlanStep(
                id="read_then_import",
                title="read then import",
                subtasks=[
                    LlmPlanSubtask(id="read_pages", tool="read_page_text", arguments={"page_number": "1-3"}),
                    LlmPlanSubtask(
                        id="import_cards",
                        tool="import_vocabulary_words_to_anki",
                        arguments={
                            "deck_name": "Vocabulary",
                            "source_ref": "$read_pages.result_id",
                        },
                    ),
                ],
            )
        ],
    )

    missing = service._find_missing_required_plan_tool(
        [{"role": "user", "content": "把这些单词导入到 Anki 牌组"}],
        tools,
        execution_context,
        plan,
    )

    assert missing == "extract_vocabulary_cards_from_text"


def test_planner_requires_vocabulary_import_to_use_extractor_source(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    tool_system = service._build_explain_tool_system(has_file=True)
    tools = service._tool_schemas_from_system(tool_system)
    execution_context = {"tool_system": tool_system}
    plan = LlmTaskPlan(
        task="prepare vocabulary import",
        needs_tools=True,
        steps=[
            LlmPlanStep(
                id="read_extract_import",
                title="read extract import",
                subtasks=[
                    LlmPlanSubtask(id="read_pages", tool="read_page_text", arguments={"page_number": "1-3"}),
                    LlmPlanSubtask(
                        id="extract_cards",
                        tool="extract_vocabulary_cards_from_text",
                        arguments={"source_ref": "$read_pages.result_id"},
                    ),
                    LlmPlanSubtask(
                        id="import_cards",
                        tool="import_vocabulary_words_to_anki",
                        arguments={
                            "deck_name": "Vocabulary",
                            "source_ref": "$read_pages.result_id",
                        },
                    ),
                ],
            )
        ],
    )

    missing = service._find_missing_required_plan_tool(
        [{"role": "user", "content": "import to Anki vocabulary deck with meanings"}],
        tools,
        execution_context,
        plan,
    )

    assert missing == "extract_vocabulary_cards_from_text"


def test_planner_accepts_vocabulary_extract_import_source_chain(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    tool_system = service._build_explain_tool_system(has_file=True)
    tools = service._tool_schemas_from_system(tool_system)
    execution_context = {"tool_system": tool_system}
    plan = LlmTaskPlan(
        task="prepare vocabulary import",
        needs_tools=True,
        steps=[
            LlmPlanStep(
                id="read_extract_import",
                title="read extract import",
                subtasks=[
                    LlmPlanSubtask(id="read_pages", tool="read_page_text", arguments={"page_number": "1-3"}),
                    LlmPlanSubtask(
                        id="extract_cards",
                        tool="extract_vocabulary_cards_from_text",
                        arguments={"source_ref": "$read_pages.result_id"},
                    ),
                    LlmPlanSubtask(
                        id="import_cards",
                        tool="import_vocabulary_words_to_anki",
                        arguments={
                            "deck_name": "Vocabulary",
                            "source_ref": "$extract_cards.result_id",
                        },
                    ),
                ],
            )
        ],
    )

    missing = service._find_missing_required_plan_tool(
        [{"role": "user", "content": "import to Anki vocabulary deck with meanings"}],
        tools,
        execution_context,
        plan,
    )

    assert missing == ""


def test_planner_summary_incomplete_stops_without_tool_loop(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="copilot-token", orchestration_mode="deep")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    monkeypatch.setattr(PdfService, "scan_structure_status", lambda self, filepath: "structured")
    monkeypatch.setattr(PdfService, "get_page_count", lambda self, filepath: 46)
    monkeypatch.setattr(service, "_maybe_update_global_skills", lambda *args, **kwargs: None)
    monkeypatch.setattr(service, "_maybe_update_book_skills", lambda *args, **kwargs: None)

    plan = LlmTaskPlan(
        task="read partial source pages",
        needs_tools=True,
        steps=[
            LlmPlanStep(
                id="read_partial",
                title="read partial pages",
                subtasks=[
                    LlmPlanSubtask(id="read_1", tool="read_page_text", arguments={"page_number": 1}),
                    LlmPlanSubtask(id="read_2", tool="read_page_text", arguments={"page_number": 2}),
                ],
            )
        ],
    )
    monkeypatch.setattr(service, "_request_execution_plan", lambda *args, **kwargs: plan)
    monkeypatch.setattr(service, "_execute_tool_request", lambda *args, **kwargs: "page text")
    monkeypatch.setattr(
        service,
        "_request_planned_summary",
        lambda *args, **kwargs: json.dumps(
            {
                "explanation": "The task is not complete yet.",
                "follow_ups": [],
                "actions": [],
                "task_complete": False,
                "completion_status": "incomplete",
                "completion_blockers": ["missing final write/import step"],
            },
            ensure_ascii=False,
        ),
    )

    tool_loop_called = False

    def _fake_tool_loop(messages, *args, **kwargs):
        nonlocal tool_loop_called
        _ = messages
        tool_loop_called = True
        return "continued in tool loop", [], []

    monkeypatch.setattr(service.tool_runtime, "request_with_tool_loop_via_events", _fake_tool_loop)

    explanation, followups, actions = service.request_explanation_with_actions(
        [{"role": "user", "content": "complete the full workflow"}],
        filepath="demo.pdf",
    )
    trace = service.get_last_request_trace()

    assert explanation == "The task is not complete yet."
    assert followups == []
    assert actions == []
    assert tool_loop_called is False
    assert trace.get("route") == "planner"
    assert trace.get("planner_terminal_reason") == "planner_summary_incomplete"
    assert trace.get("planner_completion_status") == "incomplete"


def test_request_trace_counts_tool_calls_and_fallbacks(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="copilot-token")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    trace: dict[str, object] = {}
    service._set_active_request_trace(trace)
    try:
        monkeypatch.setattr(service, "_is_differential_enabled_for_feature", lambda feature_key: True)
        monkeypatch.setattr(service, "_resolve_primary_channel", lambda: ResolvedLlmChannel(mode="primary", model="m1", api_key="k1", base_url="u1"))
        monkeypatch.setattr(service, "_resolve_differential_channel", lambda feature_key: ResolvedLlmChannel(mode="differential", model="m2", api_key="k2", base_url="u2"))

        def _fake_call(channel: ResolvedLlmChannel):
            if channel.mode == "differential":
                raise RuntimeError("differential failed")
            return "ok"

        assert service._execute_with_feature_fallback("toc_recognition", _fake_call) == "ok"

        monkeypatch.setattr(service, "_handle_tool_get_toc", lambda *args, **kwargs: "tool-ok")
        execution_context = {
            "filepath": "demo.pdf",
            "tool_system": service._build_explain_tool_system(has_file=True),
            "request_trace": trace,
        }
        service._execute_tool_request("get_toc", {}, execution_context)
        service._execute_tool_request("get_toc", {}, execution_context)
    finally:
        service._clear_active_request_trace()

    fallback_count = trace.get("fallback_count", 0)
    tool_calls = trace.get("tool_calls", 0)
    assert isinstance(fallback_count, int) and fallback_count == 1
    assert isinstance(tool_calls, int) and tool_calls == 2


def test_execute_tool_request_emits_redacted_trace_events(monkeypatch):
    data_path = os.path.join("cache", f"unit-trace-app-{time.time_ns()}")
    os.makedirs(data_path, exist_ok=True)
    repository = cast(LibraryRepository, FakeRepository(data_path))
    service = LlmService(repository)
    events: list[dict[str, Any]] = []

    monkeypatch.setattr(service, "_handle_tool_get_toc", lambda *args, **kwargs: json.dumps({"ok": True, "token": "secret-token"}))

    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
        "request_trace": {"request_id": "req-trace", "tool_calls": 0},
        "trace_callback": events.append,
    }

    result = service._execute_tool_request(
        "get_toc",
        {"api_key": "secret-key", "page": 1},
        execution_context,
    )

    assert json.loads(result)["ok"] is True
    event_types = [item.get("type") for item in events]
    assert event_types == ["tool_started", "tool_finished"]
    assert events[0]["request_id"] == "req-trace"
    assert "secret-key" not in events[0]["arguments_preview"]
    assert "[redacted]" in events[0]["arguments_preview"]
    assert "secret-token" not in events[1]["result_preview"]
    plain_preview = service._format_trace_preview("token=plain-token, Authorization: Bearer plain-auth, password: plain-pass")
    assert "plain-token" not in plain_preview
    assert "plain-auth" not in plain_preview
    assert "plain-pass" not in plain_preview


def test_request_explanation_with_actions_emits_request_trace_events(monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="copilot-token")
    data_path = os.path.join("cache", f"unit-trace-request-{time.time_ns()}")
    os.makedirs(data_path, exist_ok=True)
    repository = cast(LibraryRepository, FakeRepository(data_path, llm_settings=settings))
    service = LlmService(repository)
    events: list[dict[str, Any]] = []

    monkeypatch.setattr(PdfService, "scan_structure_status", lambda self, filepath: "structured")
    monkeypatch.setattr(PdfService, "get_page_count", lambda self, filepath: 3)
    monkeypatch.setattr(service.prompt_builder, "build_tooling", lambda *_args, **_kwargs: ({}, [], set()))
    monkeypatch.setattr(service.tool_runtime, "request_with_tool_loop_via_events", lambda *args, **kwargs: ("ok", [], []))

    explanation, followups, actions = service.request_explanation_with_actions(
        [{"role": "user", "content": "explain page one"}],
        filepath="demo.pdf",
        trace_callback=events.append,
    )

    assert explanation == "ok"
    assert followups == []
    assert actions == []
    event_types = [item.get("type") for item in events]
    assert "request_started" in event_types
    assert "state_changed" in event_types
    assert "request_finished" in event_types


def test_selected_chat_model_failure_does_not_fallback_to_primary(tmp_path, monkeypatch):
    settings = LlmSettings(
        provider="copilot",
        copilot_token="primary-token",
        differential_enabled=True,
        differential_models=[
            {
                "function": "chat_candidate",
                "model": "m2",
                "api_key": "k2",
                "base_url": "u2",
            }
        ],
    )
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)
    monkeypatch.setattr(
        service,
        "_resolve_primary_channel",
        lambda: ResolvedLlmChannel(mode="primary", model="m1", api_key="k1", base_url="u1"),
    )

    trace: dict[str, object] = {}
    service._set_active_request_trace(trace)
    calls: list[str] = []
    try:
        def _fake_call(channel: ResolvedLlmChannel):
            calls.append(channel.model)
            raise RuntimeError(f"{channel.model} failed")

        with pytest.raises(RuntimeError, match="m2 failed"):
            service._execute_with_feature_fallback(
                "reading_parse",
                _fake_call,
                execution_context={"context_payload": {"selected_chat_model": "differential_m2"}},
            )
    finally:
        service._clear_active_request_trace()

    assert calls == ["m2"]
    assert trace.get("fallback_count", 0) == 0
    assert trace.get("chat_model_fallback") == "disabled"


def test_request_trace_contains_request_id(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="copilot-token")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    monkeypatch.setattr(PdfService, "scan_structure_status", lambda self, filepath: "structured")
    monkeypatch.setattr(PdfService, "get_page_count", lambda self, filepath: 3)
    monkeypatch.setattr(service.tool_runtime, "request_with_tool_loop_via_events", lambda *args, **kwargs: ("ok", [], []))

    explanation, followups, actions = service.request_explanation_with_actions(
        [{"role": "user", "content": "简要说明第一页"}],
        filepath="demo.pdf",
    )
    trace = service.get_last_request_trace()

    assert explanation == "ok"
    assert followups == []
    assert actions == []
    assert isinstance(trace.get("request_id"), str)
    assert len(str(trace.get("request_id"))) >= 8


def test_tool_loop_aborts_when_round_budget_exceeded(tmp_path, monkeypatch):
    settings = LlmSettings(
        provider="copilot",
        copilot_token="copilot-token",
        max_tool_loop_rounds=1,
        max_tool_calls_per_request=50,
        max_request_duration_ms=120000,
    )
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    fake_tool_calls = [
        {
            "id": "call_1",
            "type": "function",
            "function": {"name": "get_current_page", "arguments": "{}"},
        }
    ]

    monkeypatch.setattr(
        service,
        "_execute_with_feature_fallback",
        lambda *args, **kwargs: ("", fake_tool_calls, {"role": "assistant", "content": "", "tool_calls": fake_tool_calls}),
    )
    monkeypatch.setattr(service, "_execute_tool_request", lambda *args, **kwargs: "{\"ok\": true}")

    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
        "orchestration_policy": service._get_orchestration_policy(),
        "request_trace": {"request_id": "req-test", "tool_calls": 0},
    }
    messages = [{"role": "user", "content": "读取第一页并总结"}]

    explanation, followups, actions = service.tool_runtime.request_with_tool_loop_via_events(
        messages,
        tools=[{"type": "function", "function": {"name": "get_current_page"}}],
        execution_context=execution_context,
    )

    assert "超过最大轮数预算" in explanation
    assert "req-test" in explanation
    assert followups == []
    assert actions == []
    assert execution_context["request_trace"].get("state") == "Aborted"


def test_tool_loop_can_continue_after_time_budget_exceeded(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="copilot-token")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    perf_values = iter([0.0, 0.002, 0.002, 0.002, 0.002])
    monkeypatch.setattr("slicead.application.agent.tool_runtime.time.perf_counter", lambda: next(perf_values, 0.002))
    monkeypatch.setattr(
        service,
        "_execute_with_feature_fallback",
        lambda *args, **kwargs: ("done", [], {"role": "assistant", "content": "done"}),
    )

    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
        "orchestration_policy": {
            "tool_loop_continue_interval": 10,
            "tool_loop_intermediate_retry_limit": 2,
            "max_tool_loop_rounds": 40,
            "max_tool_calls_per_request": 120,
            "max_request_duration_ms": 1,
            "tool_loop_read_page_budget": 18,
        },
        "request_trace": {"request_id": "req-time", "tool_calls": 0},
    }
    continuation_calls = []

    explanation, followups, actions = service.tool_runtime.request_with_tool_loop_via_events(
        [{"role": "user", "content": "继续"}],
        tools=[],
        execution_context=execution_context,
        continuation_callback=lambda loop_count, reason: continuation_calls.append((loop_count, reason)) or True,
    )

    assert explanation == "done"
    assert followups == []
    assert actions == []
    assert continuation_calls == [(0, "max_total_ms_exceeded")]
    assert execution_context["request_trace"].get("time_budget_extensions") == 1
    assert execution_context["request_trace"].get("state") == "Done"


def test_tool_loop_pauses_elapsed_budget_while_waiting_for_continuation(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="copilot-token")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    clock = {"value": 0.002, "calls": 0}

    def fake_perf_counter():
        if clock["calls"] == 0:
            clock["calls"] += 1
            return 0.0
        clock["calls"] += 1
        return float(clock["value"])

    monkeypatch.setattr("slicead.application.agent.tool_runtime.time.perf_counter", fake_perf_counter)
    monkeypatch.setattr(
        service,
        "_execute_with_feature_fallback",
        lambda *args, **kwargs: ("done", [], {"role": "assistant", "content": "done"}),
    )

    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
        "orchestration_policy": {
            "tool_loop_continue_interval": 10,
            "tool_loop_intermediate_retry_limit": 2,
            "max_tool_loop_rounds": 40,
            "max_tool_calls_per_request": 120,
            "max_request_duration_ms": 1,
            "tool_loop_read_page_budget": 18,
        },
        "request_trace": {"request_id": "req-time-wait", "tool_calls": 0},
    }

    def continue_after_wait(_loop_count, _reason):
        clock["value"] += 30.0
        return True

    explanation, followups, actions = service.tool_runtime.request_with_tool_loop_via_events(
        [{"role": "user", "content": "继续"}],
        tools=[],
        execution_context=execution_context,
        continuation_callback=continue_after_wait,
    )

    assert explanation == "done"
    assert followups == []
    assert actions == []
    assert execution_context["request_trace"].get("tool_loop_ms", 0) < 1000
    assert execution_context["request_trace"].get("time_budget_extensions") == 1


def test_tool_loop_continues_same_round_after_round_budget_prompt(tmp_path, monkeypatch):
    settings = LlmSettings(
        provider="copilot",
        copilot_token="copilot-token",
        max_tool_loop_rounds=1,
        max_tool_calls_per_request=50,
        max_request_duration_ms=120000,
    )
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    fake_tool_calls = [
        {
            "id": "call_1",
            "type": "function",
            "function": {"name": "get_current_page", "arguments": "{}"},
        }
    ]
    responses = iter(
        [
            ("", fake_tool_calls, {"role": "assistant", "content": "", "tool_calls": fake_tool_calls}),
            ("done", [], {"role": "assistant", "content": "done"}),
        ]
    )

    monkeypatch.setattr(service, "_execute_with_feature_fallback", lambda *args, **kwargs: next(responses))
    monkeypatch.setattr(service, "_execute_tool_request", lambda *args, **kwargs: "{\"ok\": true}")

    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
        "orchestration_policy": {
            "tool_loop_continue_interval": 10,
            "tool_loop_intermediate_retry_limit": 2,
            "max_tool_loop_rounds": 1,
            "max_tool_calls_per_request": 50,
            "max_request_duration_ms": 120000,
            "tool_loop_read_page_budget": 18,
        },
        "request_trace": {"request_id": "req-round-continue", "tool_calls": 0},
    }
    continuation_calls = []

    explanation, followups, actions = service.tool_runtime.request_with_tool_loop_via_events(
        [{"role": "user", "content": "读取第一页并总结"}],
        tools=[{"type": "function", "function": {"name": "get_current_page"}}],
        execution_context=execution_context,
        continuation_callback=lambda loop_count, reason: continuation_calls.append((loop_count, reason)) or True,
    )

    assert explanation == "done"
    assert followups == []
    assert actions == []
    assert continuation_calls == [(1, "max_rounds_exceeded")]
    assert execution_context["request_trace"].get("round_budget_extensions") == 1
    assert execution_context["request_trace"].get("state") == "Done"


def test_tool_loop_limits_repeated_cached_result_reads(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="copilot-token")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    cached_call = {
        "id": "call_cached",
        "type": "function",
        "function": {
            "name": "read_cached_tool_result",
            "arguments": json.dumps(
                {"result_id": "tool_result:1:get_toc", "mode": "query", "query": "chapter"},
                ensure_ascii=False,
            ),
        },
    }
    responses = iter(
        [
            ("", [cached_call], {"role": "assistant", "content": "", "tool_calls": [cached_call]}),
            ("", [cached_call], {"role": "assistant", "content": "", "tool_calls": [cached_call]}),
            ("", [cached_call], {"role": "assistant", "content": "", "tool_calls": [cached_call]}),
            ("done", [], {"role": "assistant", "content": "done"}),
        ]
    )
    executed_tools = []

    monkeypatch.setattr(service, "_execute_with_feature_fallback", lambda *args, **kwargs: next(responses))

    def _fake_execute_tool_request(tool_name, args, *_args, **_kwargs):
        executed_tools.append((tool_name, dict(args)))
        return json.dumps({"ok": True, "text": "cached chunk"}, ensure_ascii=False)

    monkeypatch.setattr(service, "_execute_tool_request", _fake_execute_tool_request)

    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
        "orchestration_policy": {
            "tool_loop_continue_interval": 10,
            "tool_loop_intermediate_retry_limit": 2,
            "max_tool_loop_rounds": 10,
            "max_tool_calls_per_request": 50,
            "max_request_duration_ms": 120000,
            "tool_loop_read_cached_budget": 10,
            "tool_loop_read_cached_per_result_budget": 2,
            "tool_capability_mode": "manual",
        },
        "request_trace": {"request_id": "req-cached-budget", "tool_calls": 0},
    }

    explanation, followups, actions = service.tool_runtime.request_with_tool_loop_via_events(
        [{"role": "user", "content": "read cached toc repeatedly"}],
        tools=[{"type": "function", "function": {"name": "read_cached_tool_result"}}],
        execution_context=execution_context,
    )

    assert explanation == "done"
    assert followups == []
    assert actions == []
    assert len(executed_tools) == 2
    assert execution_context["request_trace"]["read_cached_tool_result_source_calls"] == 3
    assert execution_context["request_trace"]["read_cached_tool_result_source_budget"] == 2
    assert execution_context["request_trace"]["read_cached_tool_result_source"] == "tool_result:1:get_toc"


def test_full_capability_mode_skips_tool_loop_round_budget_prompt(tmp_path, monkeypatch):
    settings = LlmSettings(
        provider="copilot",
        copilot_token="copilot-token",
        max_tool_loop_rounds=1,
        max_tool_calls_per_request=50,
        max_request_duration_ms=120000,
        tool_capability_mode="full",
    )
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    fake_tool_calls = [
        {
            "id": "call_1",
            "type": "function",
            "function": {"name": "get_current_page", "arguments": "{}"},
        }
    ]
    responses = iter(
        [
            ("", fake_tool_calls, {"role": "assistant", "content": "", "tool_calls": fake_tool_calls}),
            ("done", [], {"role": "assistant", "content": "done"}),
        ]
    )

    monkeypatch.setattr(service, "_execute_with_feature_fallback", lambda *args, **kwargs: next(responses))
    monkeypatch.setattr(service, "_execute_tool_request", lambda *args, **kwargs: "{\"ok\": true}")

    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
        "orchestration_policy": service._get_orchestration_policy(),
        "request_trace": {"request_id": "req-full-round", "tool_calls": 0},
    }
    continuation_calls = []

    explanation, followups, actions = service.tool_runtime.request_with_tool_loop_via_events(
        [{"role": "user", "content": "读取第一页并总结"}],
        tools=[{"type": "function", "function": {"name": "get_current_page"}}],
        execution_context=execution_context,
        continuation_callback=lambda loop_count, reason: continuation_calls.append((loop_count, reason)) or False,
    )

    assert explanation == "done"
    assert followups == []
    assert actions == []
    assert continuation_calls == []
    assert execution_context["request_trace"].get("round_budget_extensions") is None


def test_tool_loop_recovers_textual_tool_call(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="copilot-token")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    raw_tool_call = "<tool_call> <function=read_page_text> <parameter=page_number>526"
    responses = iter(
        [
            (raw_tool_call, [], {"role": "assistant", "content": raw_tool_call}),
            ("done", [], {"role": "assistant", "content": "done"}),
        ]
    )
    executed_tools = []

    monkeypatch.setattr(service, "_execute_with_feature_fallback", lambda *args, **kwargs: next(responses))

    def _fake_execute_tool_request(name, args, execution_context, **_kwargs):
        executed_tools.append((name, dict(args)))
        return json.dumps({"ok": True, "text": "page text"}, ensure_ascii=False)

    monkeypatch.setattr(service, "_execute_tool_request", _fake_execute_tool_request)

    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
        "orchestration_policy": service._get_orchestration_policy(),
        "request_trace": {"request_id": "req-textual-tool-call", "tool_calls": 0},
    }

    explanation, followups, actions = service.tool_runtime.request_with_tool_loop_via_events(
        [{"role": "user", "content": "What is on page 526?"}],
        tools=[{"type": "function", "function": {"name": "read_page_text"}}],
        execution_context=execution_context,
    )

    assert explanation == "done"
    assert followups == []
    assert any(item.get("type") == "jump_page" and item.get("page") == 526 for item in actions)
    assert executed_tools == [("read_page_text", {"page_number": 526})]
    assert execution_context["request_trace"].get("textual_tool_calls_recovered") == 1


def test_tool_loop_retries_unparseable_textual_tool_call(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="copilot-token")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    raw_tool_call = "<tool_call> <function=missing_tool> <parameter=page_number>526"
    responses = iter(
        [
            (raw_tool_call, [], {"role": "assistant", "content": raw_tool_call}),
            ("final answer", [], {"role": "assistant", "content": "final answer"}),
        ]
    )
    model_calls = {"n": 0}
    executed_tools = []

    def _fake_execute_with_fallback(*_args, **_kwargs):
        model_calls["n"] += 1
        return next(responses)

    monkeypatch.setattr(service, "_execute_with_feature_fallback", _fake_execute_with_fallback)
    monkeypatch.setattr(
        service,
        "_execute_tool_request",
        lambda name, args, execution_context, **_kwargs: executed_tools.append((name, args)) or "{}",
    )

    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
        "orchestration_policy": service._get_orchestration_policy(),
        "request_trace": {"request_id": "req-bad-textual-tool-call", "tool_calls": 0},
    }
    messages = [{"role": "user", "content": "Read that page."}]

    explanation, followups, actions = service.tool_runtime.request_with_tool_loop_via_events(
        messages,
        tools=[{"type": "function", "function": {"name": "read_page_text"}}],
        execution_context=execution_context,
    )

    assert explanation == "final answer"
    assert followups == []
    assert actions == []
    assert model_calls["n"] == 2
    assert executed_tools == []
    assert execution_context["request_trace"].get("textual_tool_call_retries") == 1
    assert any("structured tool_calls" in str(item.get("content", "")) for item in messages if item.get("role") == "system")


def test_tool_loop_retries_empty_final_for_mutating_request(monkeypatch):
    data_path = os.path.join("cache", f"unit-empty-final-{time.time_ns()}")
    os.makedirs(data_path, exist_ok=True)
    repository = cast(LibraryRepository, FakeRepository(data_path))
    service = LlmService(repository)

    read_call = {
        "id": "call_read",
        "type": "function",
        "function": {
            "name": "read_page_word_boxes",
            "arguments": json.dumps({"page_number": 29}, ensure_ascii=False),
        },
    }
    insert_call = {
        "id": "call_insert",
        "type": "function",
        "function": {
            "name": "insert_textbox",
            "arguments": json.dumps(
                {
                    "page": 30,
                    "text": "资源，财力",
                    "x": 380,
                    "y": 100,
                    "width": 120,
                    "height": 24,
                    "label": "标记 resources 释义",
                },
                ensure_ascii=False,
            ),
        },
    }
    responses = iter(
        [
            ("", [read_call], {"role": "assistant", "content": "", "tool_calls": [read_call]}),
            ("", [], {"role": "assistant", "content": ""}),
            ("", [insert_call], {"role": "assistant", "content": "", "tool_calls": [insert_call]}),
            (
                json.dumps({"explanation": "", "follow_ups": [], "actions": []}, ensure_ascii=False),
                [],
                {"role": "assistant", "content": ""},
            ),
        ]
    )
    call_count = {"n": 0}

    def _fake_execute_with_fallback(*_args, **_kwargs):
        call_count["n"] += 1
        return next(responses)

    def _fake_execute_tool_request(name, args, execution_context, **_kwargs):
        if name == "insert_textbox":
            return service._handle_tool_insert_textbox(args, execution_context)
        return json.dumps({"ok": True, "items": []}, ensure_ascii=False)

    monkeypatch.setattr(service, "_execute_with_feature_fallback", _fake_execute_with_fallback)
    monkeypatch.setattr(service, "_execute_tool_request", _fake_execute_tool_request)

    execution_context = {
        "filepath": "demo.pdf",
        "pending_actions": [],
        "pdf_page_count": 40,
        "tool_system": service._build_explain_tool_system(has_file=True),
        "orchestration_policy": service._get_orchestration_policy(),
        "request_trace": {"request_id": "req-empty-final", "tool_calls": 0},
    }
    messages = [{"role": "user", "content": "给第二列插入释义"}]

    explanation, followups, actions = service.tool_runtime.request_with_tool_loop_via_events(
        messages,
        tools=[],
        execution_context=execution_context,
    )

    assert call_count["n"] == 4
    assert explanation == "已准备 1 个操作。"
    assert followups == []
    assert len(actions) == 1
    assert actions[0]["type"] == "insert_textbox"
    assert execution_context["request_trace"].get("empty_final_retries") == 1
    assert execution_context["request_trace"].get("state") == "Done"
    assert any(
        item.get("role") == "system" and "上一轮没有返回可显示内容" in str(item.get("content", ""))
        for item in messages
    )


def test_tool_loop_empty_final_falls_back_to_latest_tool_error(monkeypatch):
    data_path = os.path.join("cache", f"unit-empty-final-tool-error-{time.time_ns()}")
    os.makedirs(data_path, exist_ok=True)
    repository = cast(LibraryRepository, FakeRepository(data_path))
    service = LlmService(repository)

    search_call = {
        "id": "call_search",
        "type": "function",
        "function": {
            "name": "search_book_text",
            "arguments": json.dumps({"query": ""}, ensure_ascii=False),
        },
    }
    responses = iter(
        [
            ("", [search_call], {"role": "assistant", "content": "", "tool_calls": [search_call]}),
            ("", [], {"role": "assistant", "content": ""}),
            ("", [], {"role": "assistant", "content": ""}),
        ]
    )

    monkeypatch.setattr(service, "_execute_with_feature_fallback", lambda *_args, **_kwargs: next(responses))
    monkeypatch.setattr(
        service,
        "_execute_tool_request",
        lambda *_args, **_kwargs: json.dumps({"ok": False, "message": "query 不能为空。", "items": []}, ensure_ascii=False),
    )

    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
        "orchestration_policy": {
            **service._get_orchestration_policy(),
            "tool_loop_intermediate_retry_limit": 1,
        },
        "request_trace": {"request_id": "req-empty-final-tool-error", "tool_calls": 0},
    }
    messages = [{"role": "user", "content": "推测图13-1所在位置"}]

    explanation, followups, actions = service.tool_runtime.request_with_tool_loop_via_events(
        messages,
        tools=[],
        execution_context=execution_context,
    )

    assert "模型没有返回可显示内容" in explanation
    assert "search_book_text" in explanation
    assert "query 不能为空" in explanation
    assert followups == []
    assert actions == []
    assert execution_context["request_trace"].get("empty_final_retries") == 1
    assert execution_context["request_trace"].get("empty_final_fallback") == "latest_tool_error"


def test_tool_loop_returns_message_when_model_network_request_fails(tmp_path, monkeypatch):
    settings = LlmSettings(provider="copilot", copilot_token="copilot-token", model="model-a")
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    def _raise_network_error(*_args, **_kwargs):
        raise RuntimeError("Network DNS error: model service hostname cannot be resolved.")

    monkeypatch.setattr(service.client, "chat_openai_compatible", _raise_network_error)

    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
        "orchestration_policy": service._get_orchestration_policy(),
        "request_trace": {"request_id": "req-network-fail", "tool_calls": 0},
    }

    explanation, followups, actions = service.tool_runtime.request_with_tool_loop_via_events(
        [{"role": "user", "content": "读取当前页"}],
        tools=[],
        execution_context=execution_context,
    )

    assert "模型服务连接失败" in explanation
    assert "Network DNS error" in explanation
    assert followups == []
    assert actions == []
    assert execution_context["request_trace"]["state"] == "Aborted"
    assert execution_context["request_trace"]["model_request_error"].startswith("Network DNS error")


def test_readonly_capability_mode_prunes_mutating_tools(tmp_path):
    """capability_mode 不再限制工具，所有模式下工具列表一致。"""
    settings = LlmSettings(
        provider="copilot",
        copilot_token="copilot-token",
        tool_capability_mode="readonly",
    )
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)

    tool_system, tools, _parallel_safe = service.prompt_builder.build_tooling(
        [{"role": "user", "content": "帮我总结本页内容"}],
        has_file=True,
    )
    _ = tools

    assert "read_page_text" in tool_system
    assert "save_knowledge_note" in tool_system


def test_readonly_capability_mode_no_longer_blocks_tools(tmp_path):
    """capability_mode 不再拦截工具，写入工具在所有模式下可执行。"""
    settings = LlmSettings(
        provider="copilot",
        copilot_token="copilot-token",
        tool_capability_mode="readonly",
    )
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)
    messages = [{"role": "user", "content": "给选中文本加下划线"}]
    context_payload = service.prepare_conversation_context(messages, {"filepath": "demo.pdf"})

    tool_system, _tools, _parallel_safe = service.prompt_builder.build_tooling(
        messages,
        has_file=True,
        context_payload=context_payload,
    )
    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": tool_system,
        "context_payload": context_payload,
    }
    raw = service._execute_tool_request(
        "add_underline_mark",
        {"page": 1, "text": "important"},
        execution_context,
    )
    payload = json.loads(raw)

    assert "add_underline_mark" in tool_system
    assert "add_underline_mark" not in context_payload.get("_restricted_tool_names", [])
    assert payload["ok"] is True


def test_readonly_capability_mode_blocks_fallback_mutating_tool(tmp_path, monkeypatch):
    """capability_mode 不再拦截 fallback 工具，工具正常执行。"""
    settings = LlmSettings(
        provider="copilot",
        copilot_token="copilot-token",
        tool_capability_mode="readonly",
    )
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), llm_settings=settings))
    service = LlmService(repository)
    context_payload = service.prepare_conversation_context(
        [{"role": "user", "content": "导入单词到 Anki"}],
        {"filepath": "demo.pdf"},
    )
    tool_system, _tools, _parallel_safe = service.prompt_builder.build_tooling(
        [{"role": "user", "content": "导入单词到 Anki"}],
        has_file=True,
        context_payload=context_payload,
    )
    # Mock 工具 handler 返回成功（不再因模式被拦截）
    monkeypatch.setattr(
        service,
        "_handle_tool_import_vocabulary_words_to_anki",
        lambda args, ctx, **kwargs: json.dumps({"ok": True, "exported_count": 1}, ensure_ascii=False),
    )
    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": tool_system,
        "context_payload": context_payload,
    }

    raw = service._execute_tool_request(
        "import_vocabulary_words_to_anki",
        {"cards": [{"word": "test", "definition": "测试"}], "deck_name": "Deck"},
        execution_context,
    )
    payload = json.loads(raw)

    assert "import_vocabulary_words_to_anki" in tool_system
    assert payload["ok"] is True


def test_manual_and_full_capability_modes_expose_write_and_toc_toolchain(tmp_path):
    for mode in ("manual", "full"):
        settings = LlmSettings(
            provider="copilot",
            copilot_token="copilot-token",
            tool_capability_mode=mode,
        )
        repository = cast(LibraryRepository, FakeRepository(str(tmp_path / mode), llm_settings=settings))
        service = LlmService(repository)
        context_payload = service.prepare_conversation_context(
            [{"role": "user", "content": "导入单词并构造目录草稿"}],
            {"filepath": "demo.pdf", "_tool_capability_mode": mode},
        )

        tool_system, _tools, _parallel_safe = service.prompt_builder.build_tooling(
            [{"role": "user", "content": "导入单词并构造目录草稿"}],
            has_file=True,
            context_payload=context_payload,
        )

        assert context_payload["_tool_capability_mode"] == mode
        assert "import_vocabulary_words_to_anki" in tool_system
        assert "add_highlight_mark" in tool_system
        assert "toc_toolchain_extract_lines" in tool_system
        assert "toc_toolchain_build_draft" in tool_system


def test_auto_capability_mode_uses_answer_policy_for_readonly_qa(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    context_payload = service.prepare_conversation_context(
        [{"role": "user", "content": "explain the current page"}],
        {"filepath": "demo.pdf", "current_page_physical": 4},
    )
    tool_system, _tools, _parallel_safe = service.prompt_builder.build_tooling(
        [{"role": "user", "content": "explain the current page"}],
        has_file=True,
        context_payload=context_payload,
    )

    assert context_payload["answer_policy"]["evidence_source"] == "read_page_text"
    assert context_payload["answer_policy"]["allowed_tool_group"] == "full"
    assert "read_page_text" in tool_system
    assert "vector_search" in tool_system
    assert "save_knowledge_note" in tool_system
    assert "add_highlight_mark" in tool_system


def test_auto_capability_mode_keeps_ambiguous_annotation_question_in_full_tooling(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    messages = [{"role": "user", "content": "第一组右侧有文字标注的单词有哪些"}]

    context_payload = service.prepare_conversation_context(
        messages,
        {"filepath": "demo.pdf", "current_page_physical": 1},
    )
    tool_system, _tools, _parallel_safe = service.prompt_builder.build_tooling(
        messages,
        has_file=True,
        context_payload=context_payload,
    )

    assert context_payload["answer_policy"]["allowed_tool_group"] == "full"
    assert "read_page_text" in tool_system
    assert "add_highlight_mark" in tool_system
    assert "add_underline_mark" in tool_system


def test_socratic_mode_allows_guided_focus_tool_in_auto_capability_mode(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    context_payload = service.prepare_conversation_context(
        [{"role": "user", "content": "continue guided learning"}],
        {"filepath": "demo.pdf", "conversation_mode": "socratic", "current_page_physical": 4},
    )
    tool_system, tools, _parallel_safe = service.prompt_builder.build_tooling(
        [{"role": "user", "content": "continue guided learning"}],
        has_file=True,
        context_payload=context_payload,
    )
    tool_names = {str(item.get("function", {}).get("name", "") or "") for item in tools}

    assert context_payload["answer_policy"]["allowed_tool_group"] == "full"
    # 第五阶段：级联过滤始终生效，mark_edit 级联工具需要通过 get_book_marks gateway 激活
    # gateway get_book_marks 始终可用，set_guided_focus_mark 需调用 gateway 后解锁
    assert "get_book_marks" in tool_system  # gateway always visible
    assert "set_guided_focus_mark" not in tool_system  # cascaded, not yet activated


def test_auto_capability_mode_records_hidden_tools_for_notice(tmp_path):
    """capability_mode 不再限制工具，restricted 列表始终为空，notice 为空。"""
    from slicead.application.agent.tool_use_context import ToolUseContext

    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    messages = [{"role": "user", "content": "explain the current page"}]
    context_payload = service.prepare_conversation_context(
        messages,
        {"filepath": "demo.pdf", "current_page_physical": 4},
    )

    tool_system, tools, _parallel_safe = service.prompt_builder.build_tooling(
        messages,
        has_file=True,
        context_payload=context_payload,
    )
    execution_context = ToolUseContext(
        filepath="demo.pdf",
        tool_system=tool_system,
        context_payload=context_payload,
    )
    notice = service.tool_runtime._build_restricted_tool_notice(execution_context)
    available_names = service.tool_runtime._available_tool_names(tools, execution_context)

    assert "add_underline_mark" in tool_system
    assert "add_underline_mark" not in context_payload.get("_restricted_tool_names", [])
    assert notice == ""
    assert "add_underline_mark" in available_names


def test_auto_capability_mode_keeps_full_catalog_for_tool_list_query(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    messages = [{"role": "user", "content": "你有哪些可用工具？请列出工具列表"}]

    context_payload = service.prepare_conversation_context(
        messages,
        {"filepath": "demo.pdf", "current_page_physical": 4},
    )
    # 第五阶段：级联过滤始终生效，gateway 工具始终可见，cascaded 工具按需解锁
    tool_system, tools, _parallel_safe = service.prompt_builder.build_tooling(
        messages,
        has_file=True,
        context_payload=context_payload,
    )
    tool_names = {str(item.get("function", {}).get("name", "") or "") for item in tools}

    assert context_payload["answer_policy"]["allowed_tool_group"] == "full"
    # CORE tools always visible
    assert "add_highlight_mark" in tool_system
    assert "add_underline_mark" in tool_system
    assert "add_bookmark" in tool_system
    # Gateway tools always visible
    assert "get_toc" in tool_system
    assert "get_book_marks" in tool_system
    # Cascaded tools NOT visible until gateway called
    assert "insert_textbox" not in tool_system  # mark_edit cascaded
    assert "edit_toc" not in tool_system  # toc cascaded


def test_prepare_conversation_context_ignores_missing_current_page_values(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    service.vector_index_service = None

    context_payload = service.prepare_conversation_context(
        [{"role": "user", "content": "start"}],
        {
            "filepath": "demo.pdf",
            "current_page_physical": None,
            "current_page": "",
        },
    )

    assert context_payload["answer_policy"]["evidence_required"] is False
    assert context_payload["answer_policy"]["evidence_source"] == "none"
    assert context_payload["answer_policy"]["evidence_page"] is None


def test_fetch_anki_review_snapshot_prefers_ankiconnect_result(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    monkeypatch.setattr(
        service.anki_gateway,
        "fetch_review_snapshot",
        lambda max_items=20: {
            "ok": True,
            "source": "anki_connect",
            "fetched_at": 1700000000.0,
            "summary": {"deck_count": 3, "reviewed_today": 8, "total_cards": 160},
            "deck_meta": [{"name": "Default"}, {"name": "Math"}, {"name": "History"}],
            "message": "已读取 AnkiConnect 快照",
        },
    )

    ok, message, payload = service.fetch_anki_review_snapshot({})

    assert ok is True
    assert "AnkiConnect" in message
    assert payload["source"] == "anki_connect"
    assert payload["summary"]["deck_count"] == 3


def test_fetch_anki_review_snapshot_returns_gateway_failure(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    monkeypatch.setattr(
        service.anki_gateway,
        "fetch_review_snapshot",
        lambda max_items=20: {
            "ok": False,
            "source": "anki_connect",
            "summary": {},
            "deck_meta": [],
            "message": "unsupported action",
        },
    )

    ok, message, payload = service.fetch_anki_review_snapshot({})

    assert ok is False
    assert message == "unsupported action"
    assert payload["source"] == "anki_connect"


def test_create_anki_deck_calls_gateway_and_returns_success(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    calls = []

    def _create(deck_name: str):
        calls.append(deck_name)
        return {"ok": True, "message": f"created {deck_name}", "deck_name": deck_name}

    monkeypatch.setattr(service.anki_gateway, "create_deck", _create)

    ok, message, payload = service.create_anki_deck("Deck-A")

    assert ok is True
    assert message == "created Deck-A"
    assert payload["deck_name"] == "Deck-A"
    assert calls == ["Deck-A"]


def test_rename_anki_deck_returns_error_on_gateway_exception(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    monkeypatch.setattr(
        service.anki_gateway,
        "rename_deck",
        lambda _old_name, _new_name: (_ for _ in ()).throw(RuntimeError("rename failed")),
    )

    ok, message, payload = service.rename_anki_deck("Deck-A", "Deck-B")

    assert ok is False
    assert "rename failed" in message
    assert payload == {}


def test_move_anki_cards_to_deck_filters_invalid_ids_before_gateway_call(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    calls = []

    def _move(card_ids: list[int], target_deck: str):
        calls.append((list(card_ids), target_deck))
        return {"ok": True, "message": "moved"}

    monkeypatch.setattr(service.anki_gateway, "move_cards", _move)

    ok, message, _payload = service.move_anki_cards_to_deck([101, -1, 0, 202], "Deck-C")

    assert ok is True
    assert message == "moved"
    assert calls == [([101, 202], "Deck-C")]


def test_add_anki_deck_field_infers_model_from_deck(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    gateway = FakeVocabularyAnkiGateway()
    service.anki_gateway = gateway

    ok, message, payload = service.add_anki_deck_field("Source", deck_name="Default", index=2)

    assert ok is True
    assert payload["model"] == "Basic"
    assert payload["field"] == "Source"
    assert gateway.added_fields == [("Basic", "Source", 2)]
    assert gateway.find_card_queries == ['deck:"Default"']
    assert "Source" in message or payload["message"]


def test_add_anki_deck_field_existing_field_is_noop(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    gateway = FakeVocabularyAnkiGateway()
    service.anki_gateway = gateway

    ok, _message, payload = service.add_anki_deck_field("Front", model_name="Basic")

    assert ok is True
    assert payload["already_exists"] is True
    assert gateway.added_fields == []


def test_build_explain_tool_system_exposes_policies(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    tool_system = service._build_explain_tool_system(has_file=True)
    tool_catalog = service._build_tool_catalog(tool_system=tool_system)
    policy_by_name = {item["name"]: item.get("policy", {}) for item in tool_catalog}

    assert "get_current_page" in tool_system
    assert "get_book_marks" in tool_system
    assert "read_page_text" in tool_system
    assert "extract_vocabulary_cards_from_text" in tool_system
    assert "add_anki_deck_field" in tool_system
    assert "search_book_text" in tool_system
    assert "vector_search" in tool_system
    assert policy_by_name["get_current_page"]["parallel_safe"] is True
    assert policy_by_name["get_book_marks"]["parallel_safe"] is True
    assert policy_by_name["read_page_text"]["parallel_safe"] is True
    assert policy_by_name["extract_vocabulary_cards_from_text"]["readonly"] is True
    assert policy_by_name["extract_vocabulary_cards_from_text"]["parallel_safe"] is True
    assert policy_by_name["add_anki_deck_field"]["readonly"] is False
    assert policy_by_name["add_anki_deck_field"]["parallel_safe"] is False
    assert policy_by_name["search_book_text"]["readonly"] is True
    assert policy_by_name["search_book_text"]["parallel_safe"] is True
    assert policy_by_name["vector_search"]["readonly"] is True
    assert policy_by_name["vector_search"]["parallel_safe"] is True
    assert policy_by_name["save_knowledge_note"]["readonly"] is False
    assert policy_by_name["rewrite_knowledge_graph"]["parallel_safe"] is False


def test_execute_tool_request_dispatches_by_tool_registry(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    monkeypatch.setattr(service, "_handle_tool_get_toc", lambda *args, **kwargs: "registry-dispatched")

    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
    }
    result = service._execute_tool_request("get_toc", {}, execution_context)

    assert result == "registry-dispatched"


def test_execute_tool_request_normalizes_tool_argument_aliases(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    captured_args: list[dict[str, Any]] = []
    monitor_events: list[tuple[str, dict[str, Any]]] = []

    def _fake_search(args, *_args, **_kwargs):
        captured_args.append(dict(args))
        return json.dumps({"ok": True, "items": []}, ensure_ascii=False)

    monkeypatch.setattr(service, "_handle_tool_search_book_text", _fake_search)
    monkeypatch.setattr(service, "_log_monitor_event", lambda event_type, payload=None: monitor_events.append((event_type, dict(payload or {}))))

    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
    }

    result = service._execute_tool_request("search_book_text", {"keyword": "图13-1"}, execution_context)

    assert json.loads(result)["ok"] is True
    assert captured_args == [{"keyword": "图13-1", "query": "图13-1"}]
    started_payload = next(payload for event_type, payload in monitor_events if event_type == "tool_call_started")
    assert started_payload["normalized_argument_aliases"] == {"keyword": "query"}
    assert "\"query\": \"图13-1\"" in started_payload["arguments"]


def test_execute_tool_request_records_business_result_status(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    monitor_events: list[tuple[str, dict[str, Any]]] = []

    monkeypatch.setattr(
        service,
        "_handle_tool_search_book_text",
        lambda *args, **kwargs: json.dumps({"ok": False, "message": "query 不能为空。", "items": []}, ensure_ascii=False),
    )
    monkeypatch.setattr(service, "_log_monitor_event", lambda event_type, payload=None: monitor_events.append((event_type, dict(payload or {}))))

    execution_context = {
        "filepath": "demo.pdf",
        "tool_system": service._build_explain_tool_system(has_file=True),
    }

    result = service._execute_tool_request("search_book_text", {"query": ""}, execution_context)

    assert json.loads(result)["ok"] is False
    finished_payload = next(payload for event_type, payload in monitor_events if event_type == "tool_call_finished")
    assert finished_payload["ok"] is True
    assert finished_payload["business_ok"] is False
    assert finished_payload["business_error"] == "query 不能为空。"


def test_handle_tool_vector_search_dispatches_to_vector_service(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    vector_service = FakeVectorIndexService()
    service = LlmService(repository, vector_index_service=cast(Any, vector_service))

    result = json.loads(
        service._handle_tool_vector_search(
            {"query": "semantic compression", "top_k": 50},
            {
                "filepath": "demo.pdf",
                "context_payload": {"book_agent_id": "agent-1"},
            },
        )
    )

    assert result["ok"] is True
    assert result["status"] == "ok"
    assert result["count"] == 1
    assert result["candidates"][0]["text"] == "vector passage"
    assert result["candidates"][0]["page"] == 7
    assert vector_service.calls == [
        {
            "query": "semantic compression",
            "current_filepath": "demo.pdf",
            "top_k": 20,
            "agent_id": "agent-1",
            "scope": "related_books",
            "min_similarity": None,
            "rerank": False,
            "return_status": True,
        }
    ]


def test_handle_tool_vector_search_updates_retrieval_context(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    vector_service = FakeVectorIndexService()
    service = LlmService(repository, vector_index_service=cast(Any, vector_service))
    context_payload = {"book_agent_id": "agent-1"}

    result = json.loads(
        service._handle_tool_vector_search(
            {"query": "semantic compression", "scope": "current_book", "min_similarity": 0.2, "rerank": True},
            {
                "filepath": "demo.pdf",
                "context_payload": context_payload,
            },
        )
    )

    assert result["ok"] is True
    retrieval_context = cast(dict[str, Any], context_payload["retrieval_context"])
    assert retrieval_context["status"] == "ok"
    assert retrieval_context["source"] == "tool"
    assert retrieval_context["scope"] == "current_book"
    rag_references = cast(list[dict[str, Any]], context_payload["rag_references"])
    assert rag_references[0]["candidate_id"] == "rag-book-1-3"


def test_handle_tool_search_book_text_reuses_pdf_search_without_highlights(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    calls = []
    context_payload = {}

    class _PdfSearchStub:
        @staticmethod
        def search_text(filepath, query, context_limit=120):
            calls.append((filepath, query, context_limit))
            return {
                "items": [
                    {"page_index": 0, "snippet": "alpha appears here", "more_count": 2},
                    {"page_index": 5, "snippet": "another alpha", "more_count": 0},
                ],
                "highlights": {0: ["not-json-safe"]},
                "total_matches": 3,
            }

    payload = json.loads(
        service._handle_tool_search_book_text(
            {"query": "alpha", "max_results": 1, "context_limit": 220},
            {
                "filepath": "demo.pdf",
                "pdf_service": _PdfSearchStub(),
                "context_payload": context_payload,
            },
        )
    )

    assert calls == [("demo.pdf", "alpha", 220)]
    assert payload["ok"] is True
    assert payload["scope"] == "related_books"
    assert payload["count"] == 1
    assert payload["total_matches"] == 3
    item = payload["items"][0]
    assert item["result_index"] == 1
    assert item["page_index"] == 0
    assert item["page"] == 1
    assert item["snippet"] == "alpha appears here"
    assert item["more_count"] == 2
    assert item["book_title"] == "demo.pdf"
    assert item["is_current_book"] is True
    assert item["document_format"] == "pdf"
    assert "highlights" not in payload
    assert context_payload["book_text_search_context"]["items"][0]["page"] == 1


def test_handle_tool_search_book_text_reuses_epub_search(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    calls = []

    class _EpubSearchStub:
        @staticmethod
        def search_text(filepath, query, context_limit=120):
            calls.append((filepath, query, context_limit))
            return {
                "items": [
                    {
                        "chapter_index": 2,
                        "chapter_href": "chapter-2.xhtml",
                        "chapter_title": "第二章",
                        "anchor": "p4",
                        "location": "chapter-2.xhtml#p4",
                        "snippet": "beta appears in epub",
                        "more_count": 0,
                    }
                ],
                "total_matches": 1,
            }

    payload = json.loads(
        service._handle_tool_search_book_text(
            {"query": "beta"},
            {
                "filepath": "demo.epub",
                "document_format": "epub",
                "epub_service": _EpubSearchStub(),
            },
        )
    )

    assert calls == [("demo.epub", "beta", 120)]
    assert payload["ok"] is True
    assert payload["scope"] == "related_books"
    item = payload["items"][0]
    assert item["chapter_href"] == "chapter-2.xhtml"
    assert item["location"] == "chapter-2.xhtml#p4"
    assert item["document_format"] == "epub"
    assert item["is_current_book"] is True


def test_epub_tooling_exposes_book_text_search(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    context_payload = {"document_format": "epub"}

    tool_system, _tools, _parallel_safe = service.prompt_builder.build_tooling(
        [{"role": "user", "content": "全书搜索 keyword"}],
        has_file=True,
        context_payload=context_payload,
    )

    assert "search_book_text" in tool_system


def test_tool_loop_prefetches_current_page_context_from_answer_policy(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    tool_system = service._build_explain_tool_system(has_file=True)
    messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "explain the current page"},
    ]
    trace = {"request_id": "req-prefetch-page", "tool_calls": 0}
    execution_context = {
        "filepath": "demo.pdf",
        "context_payload": {
            "current_page_physical": 3,
            "answer_policy": {
                "evidence_required": True,
                "evidence_source": "read_page_text",
                "allowed_tool_group": "readonly",
            },
        },
        "tool_system": tool_system,
        "parallel_safe_tools": set(),
        "request_trace": trace,
        "orchestration_policy": {
            "tool_loop_continue_interval": 10,
            "tool_loop_intermediate_retry_limit": 0,
            "max_tool_loop_rounds": 5,
            "max_tool_calls_per_request": 20,
            "max_request_duration_ms": 120000,
            "tool_loop_read_page_budget": 18,
        },
    }
    tool_calls = []

    def _fake_execute_tool(name, args, *_args, **_kwargs):
        tool_calls.append((name, dict(args)))
        return "current page evidence"

    monkeypatch.setattr(service, "_execute_tool_request", _fake_execute_tool)
    monkeypatch.setattr(
        service,
        "_execute_with_feature_fallback",
        lambda *_args, **_kwargs: ("final answer", [], {"role": "assistant", "content": "final answer"}),
    )

    explanation, _followups, _actions = service.tool_runtime.request_with_tool_loop_via_events(
        messages,
        service._tool_schemas_from_system(tool_system),
        execution_context,
    )

    assert explanation == "final answer"
    assert tool_calls == [("read_page_text", {"page_number": "currentpage"})]
    assert trace["prefetch_evidence_source"] == "read_page_text"
    assert any(
        row.get("role") == "system" and "[document_prefetch:read_page_text]" in row.get("content", "")
        for row in messages
    )


def test_tool_loop_prefetches_vector_context_when_no_current_page(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    vector_service = FakeVectorIndexService()
    service = LlmService(repository, vector_index_service=cast(Any, vector_service))
    tool_system = service._build_explain_tool_system(has_file=True)
    messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "explain this book topic"},
    ]
    execution_context = {
        "filepath": "demo.pdf",
        "context_payload": {
            "answer_policy": {
                "evidence_required": True,
                "evidence_source": "vector_search",
                "allowed_tool_group": "readonly",
            },
        },
        "tool_system": tool_system,
        "parallel_safe_tools": set(),
        "request_trace": {"request_id": "req-prefetch-vector", "tool_calls": 0},
        "orchestration_policy": {
            "tool_loop_continue_interval": 10,
            "tool_loop_intermediate_retry_limit": 0,
            "max_tool_loop_rounds": 5,
            "max_tool_calls_per_request": 20,
            "max_request_duration_ms": 120000,
            "tool_loop_read_page_budget": 18,
        },
    }
    monkeypatch.setattr(
        service,
        "_execute_with_feature_fallback",
        lambda *_args, **_kwargs: ("final answer", [], {"role": "assistant", "content": "final answer"}),
    )

    service.tool_runtime.request_with_tool_loop_via_events(
        messages,
        service._tool_schemas_from_system(tool_system),
        execution_context,
    )

    assert vector_service.calls
    assert vector_service.calls[0]["query"] == "explain this book topic"
    assert vector_service.calls[0]["scope"] == "current_book"
    assert vector_service.calls[0]["top_k"] == 5
    assert vector_service.calls[0]["rerank"] is True
    assert any(
        row.get("role") == "system" and "[document_prefetch:vector_search]" in row.get("content", "")
        for row in messages
    )


def test_tool_loop_does_not_prefetch_when_context_already_provided(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    vector_service = FakeVectorIndexService()
    service = LlmService(repository, vector_index_service=cast(Any, vector_service))
    tool_system = service._build_explain_tool_system(has_file=True)
    messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "explain the selection"},
    ]
    execution_context = {
        "filepath": "demo.pdf",
        "context_payload": {
            "selected_text": "selected evidence",
            "answer_policy": {
                "evidence_required": True,
                "evidence_source": "provided_context",
                "allowed_tool_group": "readonly",
            },
        },
        "tool_system": tool_system,
        "parallel_safe_tools": set(),
        "request_trace": {"request_id": "req-prefetch-existing", "tool_calls": 0},
        "orchestration_policy": {
            "tool_loop_continue_interval": 10,
            "tool_loop_intermediate_retry_limit": 0,
            "max_tool_loop_rounds": 5,
            "max_tool_calls_per_request": 20,
            "max_request_duration_ms": 120000,
            "tool_loop_read_page_budget": 18,
        },
    }
    monkeypatch.setattr(
        service,
        "_execute_with_feature_fallback",
        lambda *_args, **_kwargs: ("final answer", [], {"role": "assistant", "content": "final answer"}),
    )

    service.tool_runtime.request_with_tool_loop_via_events(
        messages,
        service._tool_schemas_from_system(tool_system),
        execution_context,
    )

    assert vector_service.calls == []
    assert not any("[document_prefetch:" in str(row.get("content", "")) for row in messages)


def test_build_system_prompt_uses_question_selection_and_page_summary_for_rag_query(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    vector_service = FakeVectorIndexService()
    service = LlmService(repository, vector_index_service=cast(Any, vector_service))

    service.build_system_prompt(
        "selected concept",
        {
            "filepath": "demo.pdf",
            "conversation_mode_state": {"latest_user": "how does it relate"},
            "candidates": [{"id": "p7", "text": "current page summary"}],
        },
    )

    assert vector_service.calls
    query = vector_service.calls[0]["query"]
    assert "how does it relate" in query
    assert "selected concept" in query
    assert "current page summary" in query


def test_build_system_prompt_degrades_and_logs_when_rag_embedding_fails(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    vector_service = FakeFailingVectorIndexService()
    service = LlmService(repository, vector_index_service=cast(Any, vector_service))
    monitor = FakeMonitorLogger()
    service.monitor_logger = cast(Any, monitor)

    prompt = service.build_system_prompt(
        "selected concept",
        {
            "filepath": "demo.pdf",
            "conversation_mode_state": {"latest_user": "explain it"},
            "candidates": [{"id": "p7", "text": "current page summary"}],
        },
    )

    assert prompt
    assert vector_service.calls
    assert any(event_type == "rag_embedding_failed" for event_type, _payload in monitor.events)


def test_is_tool_result_success_handles_mixed_text_json(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    ok, err = service._is_tool_result_success(
        "save_knowledge_note",
        "tool log\n{\"ok\": false, \"message\": \"写入失败\"}\ntrace",
    )

    assert ok is False
    assert "写入失败" in err


def test_is_tool_result_success_ignores_invalid_extra_data(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    ok, err = service._is_tool_result_success(
        "save_knowledge_note",
        "[] {} trailing",
    )

    assert ok is True
    assert err == ""


def test_extract_json_object_candidates_skips_prefix_and_trailing_noise(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    candidates = service._extract_json_object_candidates(
        '[] {"ok": false, "message": "写入失败"} trailing text'
    )

    assert candidates == [{"ok": False, "message": "写入失败"}]


def test_extract_json_object_candidates_skips_malformed_before_valid_json(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    candidates = service._extract_json_object_candidates(
        'bad {"ok": false "message": "missing comma"} then {"ok": true, "message": "ready"}'
    )

    assert candidates == [{"ok": True, "message": "ready"}]


def test_extract_json_array_candidates_skips_malformed_before_valid_json(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    candidates = service._extract_json_array_candidates(
        'bad [{"title": "broken" "page": 1}] then [{"title": "ok", "page": 2}]'
    )

    assert candidates == [[{"title": "ok", "page": 2}]]


def test_analyze_exam_materials_for_initialization_parses_llm_json(tmp_path, monkeypatch):
    settings = LlmSettings(
        model="exam-model",
        copilot_token="token",
        api_base_url="https://example.test/v1",
    )
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path), settings))
    service = LlmService(repository)
    profile = ExamProfile(
        exam_id="exam-1",
        main_book_id="book-main",
        name="期末考试",
        exam_summary="覆盖前两章",
    )
    raw_response = (
        "prefix "
        + json.dumps(
            {
                "ok": True,
                "summary": "模型生成章节计划",
                "confidence": 0.82,
                "question_types": [
                    {
                        "type": "choice",
                        "label": "选择题",
                        "score_percent": 40,
                        "grading_mode": "objective_auto",
                        "objective": True,
                    }
                ],
                "chapter_plans": [
                    {
                        "title": "第一章 绪论",
                        "page_start": 1,
                        "page_end": 5,
                        "weight_percent": 60,
                        "question_types": ["choice"],
                        "confidence": 0.9,
                        "evidence": [{"source_type": "toc", "text": "第一章 绪论", "page": 1}],
                    }
                ],
            },
            ensure_ascii=False,
        )
        + " trailing"
    )

    def _fake_execute(adapter, req, model, base_url, api_key, **kwargs):
        from slicead.infrastructure.event_emitter import EventEmitter
        from slicead.infrastructure.provider_events import TextDeltaEvent, DoneEvent
        assert model == "exam-model"
        assert req.temperature == 0
        assert "book_toc" in req.messages[-1]["content"]
        emitter = EventEmitter()
        emitter.emit(TextDeltaEvent(provider="openai", text=raw_response))
        emitter.emit(DoneEvent(provider="openai", finish_reason="stop"))
        emitter.close()
        return emitter

    monkeypatch.setattr(service.provider_router, "execute", _fake_execute)

    result = service.analyze_exam_materials_for_initialization(
        profile,
        [{"title": "第一章 绪论", "page": 1, "level": 1}],
        "教材片段",
    )

    assert result.summary == "模型生成章节计划"
    assert result.confidence == 0.82
    assert result.question_types[0].type == "choice"
    assert result.chapter_plans[0].title == "第一章 绪论"
    assert result.chapter_plans[0].planning_mode == "llm_initialization"
    assert result.chapter_plans[0].source_toc_nodes[0]["page"] == 1


def test_parse_toc_json_skips_prefix_and_trailing_noise(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    rows = service._parse_toc_json(
        '目录建议如下\n[{"title": "第1章 信息化发展", "page": 15}]\n请确认'
    )

    assert rows == [{"title": "第1章 信息化发展", "page": 15}]


def test_build_explain_tool_system_includes_action_tools(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    tool_system = service._build_explain_tool_system(has_file=True)

    assert "jump_to_page" in tool_system
    assert "jump_to_chapter" in tool_system
    assert "add_bookmark" in tool_system
    assert "add_highlight_mark" in tool_system
    assert "add_underline_mark" in tool_system
    assert tool_system["add_highlight_mark"].policy.parallel_safe is False


def test_handle_tool_get_current_page_reads_context_payload(tmp_path):
    from slicead.application.agent.tool_handlers import handle_get_current_page

    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    result = json.loads(
        handle_get_current_page(
            service,
            {},
            {
                "filepath": "demo.pdf",
                "context_payload": {
                    "current_page": 12,
                    "current_page_physical": 18,
                    "page_number_standard": "logical",
                    "page_count": 240,
                },
            },
        )
    )

    assert result == {
        "ok": True,
        "document_format": "pdf",
        "current_page": 18,
        "current_page_physical": 18,
        "page_number_standard": "physical",
        "page_count": 240,
        "message": "当前所在书籍实际页为第 18 页。",
    }


def test_handle_tool_get_book_marks_dispatches_to_pdf_service(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    captured: dict[str, object] = {}

    def _fake_list_book_marks(self, filepath, page_start=None, page_end=None, mark_types=None, limit=200, max_results=None):
        _ = self
        _ = max_results
        captured.update(
            {
                "filepath": filepath,
                "page_start": page_start,
                "page_end": page_end,
                "mark_types": list(mark_types or []),
                "limit": limit,
            }
        )
        return {"items": [{"type": "highlight", "page": 2}], "total": 1, "truncated": False}

    monkeypatch.setattr(PdfService, "list_book_marks", _fake_list_book_marks)

    result = json.loads(
        service._handle_tool_get_book_marks(
            {
                "page_start": 2,
                "page_end": 4,
                "mark_types": ["highlight", "textbox"],
                "max_results": 80,
            },
            {"filepath": "demo.pdf"},
        )
    )

    assert result["ok"] is True
    assert result["total"] == 1
    assert captured == {
        "filepath": "demo.pdf",
        "page_start": 2,
        "page_end": 4,
        "mark_types": ["highlight", "textbox"],
        "limit": 80,
    }


def test_resolve_mark_color_supports_hex_and_rgb255(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    hex_color = service._resolve_mark_color("#3366FF", "yellow")
    rgb_color = service._resolve_mark_color("rgb(255,128,0)", "yellow")
    comma_color = service._resolve_mark_color("255, 64, 32", "yellow")

    assert [round(item, 3) for item in hex_color] == [0.2, 0.4, 1.0]
    assert [round(item, 3) for item in rgb_color] == [1.0, 0.502, 0.0]
    assert [round(item, 3) for item in comma_color] == [1.0, 0.251, 0.125]


def test_update_mark_style_tool_records_color_action(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    execution_context = {"filepath": "demo.pdf", "pending_actions": []}

    result = json.loads(
        service._handle_tool_update_mark_style(
            {"mark_id": 12, "mark_type": "highlight", "color": "#3366ff"},
            execution_context,
        )
    )

    assert result["ok"] is True
    action = execution_context["pending_actions"][0]
    assert action["type"] == "update_mark_style"
    assert action["mark_id"] == 12
    assert [round(item, 3) for item in action["color"]] == [0.2, 0.4, 1.0]


def test_update_textbox_style_tool_records_sparse_style_action(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    execution_context = {"filepath": "demo.pdf", "pending_actions": []}

    result = json.loads(
        service._handle_tool_update_textbox_style(
            {
                "page": 3,
                "annot_xref": 42,
                "style": {"font_size": 18, "fill_color": "rgb(255, 128, 0)", "opacity": 60},
            },
            execution_context,
        )
    )

    assert result["ok"] is True
    action = execution_context["pending_actions"][0]
    assert action["type"] == "update_textbox_style"
    assert action["page"] == 3
    assert action["annot_xref"] == 42
    assert action["font_size"] == 18
    assert [round(item, 3) for item in action["fill_color"]] == [1.0, 0.502, 0.0]
    assert action["opacity"] == 0.6
    assert "text_color" not in action
    assert "border_color" not in action


def test_toggle_textbox_hidden_tool_records_visibility_action(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    execution_context = {"filepath": "demo.pdf", "pending_actions": []}

    result = json.loads(
        service._handle_tool_toggle_textbox_hidden(
            {"page": 3, "annot_xref": 42, "hidden": True},
            execution_context,
        )
    )

    assert result["ok"] is True
    action = execution_context["pending_actions"][0]
    assert action["type"] == "toggle_textbox_hidden"
    assert action["page"] == 3
    assert action["annot_xref"] == 42
    assert action["hidden"] is True

    execution_context = {"filepath": "demo.pdf", "pending_actions": []}
    result = json.loads(
        service._handle_tool_toggle_textbox_hidden(
            {"page": 3, "annot_xref": 42, "hidden": "false"},
            execution_context,
        )
    )
    assert result["ok"] is True
    assert execution_context["pending_actions"][0]["hidden"] is False


def test_text_note_tools_record_pending_actions(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    execution_context = {"filepath": "demo.pdf", "pending_actions": []}

    add_result = json.loads(
        service._handle_tool_add_text_note(
            {"page": 4, "text": "target phrase", "note": "remember this"},
            execution_context,
        )
    )
    update_result = json.loads(
        service._handle_tool_update_text_note(
            {"mark_id": 7, "note": "updated note"},
            execution_context,
        )
    )

    assert add_result["ok"] is True
    assert update_result["ok"] is True
    assert execution_context["pending_actions"][0]["type"] == "add_text_note"
    assert execution_context["pending_actions"][0]["note"] == "remember this"
    assert execution_context["pending_actions"][1]["type"] == "update_text_note"
    assert execution_context["pending_actions"][1]["mark_id"] == 7


def test_normalize_actions_supports_toggle_textbox_hidden(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    actions = service._normalize_actions(
        [
            {"type": "hide_textbox", "page": 2, "annot_xref": 9},
            {"type": "show_textbox", "page": 2, "annot_xref": 10},
        ]
    )

    assert actions == [
        {"type": "toggle_textbox_hidden", "page": 2, "annot_xref": 9, "text": "", "hidden": True, "label": "隐藏文本框"},
        {"type": "toggle_textbox_hidden", "page": 2, "annot_xref": 10, "text": "", "hidden": False, "label": "显示文本框"},
    ]


def test_normalize_actions_supports_text_notes(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    actions = service._normalize_actions(
        [
            {"type": "add_text_note", "page": 2, "text": "target", "note": "note body"},
            {"type": "edit_text_note", "mark_id": 5, "note": "new body"},
        ]
    )

    assert actions == [
        {"type": "add_text_note", "page": 2, "text": "target", "note": "note body", "label": "添加第 2 页文本注释"},
        {"type": "update_text_note", "mark_id": 5, "note": "new body", "label": "更新文本注释 #5"},
    ]


def test_request_explanation_with_actions_passes_context_payload_into_execution_context(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    captured_contexts: list[dict] = []

    def _fake_tool_loop(_messages, _tools, execution_context, progress_callback=None, continuation_callback=None, streaming_callback=None, streaming_done_callback=None):
        _ = progress_callback, continuation_callback, streaming_callback, streaming_done_callback
        captured_contexts.append(dict(execution_context))
        return "ok", [], []

    monkeypatch.setattr(service, "_should_use_planner", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(service.tool_runtime, "request_with_tool_loop_via_events", _fake_tool_loop)

    service.request_explanation_with_actions(
        [{"role": "user", "content": "我现在在哪一页"}],
        filepath="demo.pdf",
        context_payload={
            "current_page": 7,
            "current_page_physical": 9,
            "page_number_standard": "logical",
        },
    )

    assert captured_contexts
    context_payload = captured_contexts[0]["context_payload"]
    assert context_payload["current_page"] == 9
    assert context_payload["current_page_physical"] == 9
    assert context_payload["page_number_standard"] == "physical"


def test_request_explanation_with_actions_persists_question_candidates(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    monkeypatch.setattr(PdfService, "scan_structure_status", lambda self, filepath: "structured")
    monkeypatch.setattr(PdfService, "get_page_count", lambda self, filepath: 12)
    monkeypatch.setattr(service, "_should_use_planner", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(service.tool_runtime, "request_with_tool_loop_via_events", lambda *args, **kwargs: ("先看输入和输出的对应关系。", [], []))
    monkeypatch.setattr(service, "_maybe_update_global_skills", lambda *args, **kwargs: None)
    monkeypatch.setattr(service, "_maybe_update_book_skills", lambda *args, **kwargs: None)

    explanation, followups, actions = service.request_explanation_with_actions(
        [{"role": "user", "content": "我不会，这一步怎么想"}],
        filepath="demo.pdf",
        context_payload={
            "conversation_mode": "socratic",
            "selected_text": "压缩映射",
            "current_page": 5,
        },
    )

    payload = service.reference_cache_repository.load_book_cache("demo.pdf")

    assert "[理解检查]" in explanation
    assert len(followups) == 1
    assert actions == []
    assert payload["question_candidates"][0]["mode"] == "socratic"
    assert payload["question_candidates"][0]["type"] == "validation"


def test_handle_tool_read_page_text_supports_relative_page_expression(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    seen_pages: list[int] = []

    def _fake_get_page_text(_self, filepath, page_number, max_length=4000):
        _ = filepath
        _ = max_length
        seen_pages.append(page_number)
        return f"page={page_number}"

    monkeypatch.setattr(PdfService, "get_page_text", _fake_get_page_text)

    result = service._handle_tool_read_page_text(
        {"page_number": "起始页+2"},
        {
            "filepath": "demo.pdf",
            "context_payload": {
                "page_number_standard": "physical",
                "logical_start_physical": 1,
                "current_page": 3,
                "current_page_physical": 7,
            },
        },
    )

    assert result == "page=2"
    assert seen_pages == [2]


def test_handle_tool_read_page_text_supports_natural_previous_page_expression(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    seen_pages: list[int] = []

    def _fake_get_page_text(_self, filepath, page_number, max_length=4000):
        _ = filepath
        _ = max_length
        seen_pages.append(page_number)
        return f"page={page_number}"

    monkeypatch.setattr(PdfService, "get_page_text", _fake_get_page_text)

    result = service._handle_tool_read_page_text(
        {"page_number": "前1页"},
        {
            "filepath": "demo.pdf",
            "context_payload": {
                "page_number_standard": "physical",
                "current_page": 7,
                "current_page_physical": 7,
            },
        },
    )

    assert result == "page=5"
    assert seen_pages == [5]


def test_handle_tool_read_page_text_supports_page_range_expression(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    seen_pages: list[int] = []

    def _fake_get_page_text(_self, filepath, page_number, max_length=4000):
        _ = filepath
        _ = max_length
        seen_pages.append(page_number)
        return f"page={page_number}"

    monkeypatch.setattr(PdfService, "get_page_text", _fake_get_page_text)

    result = service._handle_tool_read_page_text(
        {"page_number": "38-46"},
        {
            "filepath": "demo.pdf",
            "context_payload": {
                "page_number_standard": "physical",
                "page_count": 100,
            },
        },
    )

    assert seen_pages == list(range(37, 46))
    assert "page=37" in result
    assert "page=45" in result


def test_handle_tool_read_page_text_resolves_search_result_ref_range(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    execution_context = {
        "filepath": "demo.pdf",
        "_tool_result_store": {},
        "context_payload": {
            "page_number_standard": "physical",
            "page_count": 100,
        },
    }
    service.tool_runtime._store_raw_tool_result(
        execution_context,
        "get_current_page",
        {},
        json.dumps({"ok": True, "page": 1}, ensure_ascii=False),
        source="test",
    )
    ref_a = service.tool_runtime._store_raw_tool_result(
        execution_context,
        "search_book_text",
        {"query": "alpha"},
        json.dumps(
            {
                "ok": True,
                "items": [
                    {"result_index": 1, "page_index": 11, "page": 12, "snippet": "alpha"},
                ],
            },
            ensure_ascii=False,
        ),
        source="test",
    )
    ref_b = service.tool_runtime._store_raw_tool_result(
        execution_context,
        "search_book_text",
        {"query": "beta"},
        json.dumps(
            {
                "ok": True,
                "items": [
                    {"result_index": 1, "page_index": 15, "page": 16, "snippet": "beta"},
                    {"result_index": 2, "page_index": 11, "page": 12, "snippet": "duplicate"},
                ],
            },
            ensure_ascii=False,
        ),
        source="test",
    )
    seen_pages: list[int] = []

    def _fake_get_page_text(_self, filepath, page_number, max_length=4000):
        _ = filepath
        _ = max_length
        seen_pages.append(page_number)
        return f"page={page_number}"

    monkeypatch.setattr(PdfService, "get_page_text", _fake_get_page_text)

    result = service._handle_tool_read_page_text(
        {"page_number": f"{ref_a}..{ref_b}"},
        execution_context,
    )

    assert seen_pages == [11, 15]
    assert "page=11" in result
    assert "page=15" in result


def test_handle_tool_read_page_text_rejects_too_large_page_range(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    def _fake_get_page_text(*args, **kwargs):
        raise AssertionError("should not read pages when range exceeds the cap")

    monkeypatch.setattr(PdfService, "get_page_text", _fake_get_page_text)

    result = json.loads(
        service._handle_tool_read_page_text(
            {"page_number": "1-20"},
            {
                "filepath": "demo.pdf",
                "context_payload": {
                    "page_number_standard": "physical",
                    "page_count": 30,
                },
            },
        )
    )

    assert result["ok"] is False
    assert "一次最多读取" in result["message"]


def test_handle_tool_read_page_text_returns_json_error_on_invalid_page_expression(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    result = json.loads(
        service._handle_tool_read_page_text(
            {"page_number": "起始页+abc"},
            {
                "filepath": "demo.pdf",
                "context_payload": {
                    "page_number_standard": "physical",
                    "logical_start_physical": 1,
                },
            },
        )
    )

    assert result["ok"] is False
    assert "无法解析页码参数" in result["message"]


def test_handle_tool_read_page_text_supports_chapter_start_page_expression(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    seen_pages: list[int] = []

    class _PdfServiceStub:
        @staticmethod
        def get_toc(_filepath):
            return [[1, "第10章 旧内容", 120], [1, "第11章 新内容", 150]]

        @staticmethod
        def get_page_text(filepath, page_number, max_length=4000):
            _ = filepath
            _ = max_length
            seen_pages.append(page_number)
            return f"chapter page={page_number}"

    result = service._handle_tool_read_page_text(
        {"page_number": "第11章起始页-1"},
        {
            "filepath": "demo.pdf",
            "pdf_service": _PdfServiceStub(),
            "context_payload": {"page_number_standard": "physical"},
        },
    )

    assert result == "chapter page=148"
    assert seen_pages == [148]


def test_handle_tool_read_page_text_falls_back_for_unmatched_chapter_start_expression(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    seen_pages: list[int] = []

    class _PdfServiceStub:
        @staticmethod
        def get_toc(_filepath):
            return []

        @staticmethod
        def get_page_text(filepath, page_number, max_length=4000):
            _ = filepath
            _ = max_length
            seen_pages.append(page_number)
            return f"fallback page={page_number}"

    result = service._handle_tool_read_page_text(
        {"page_number": "第11章起始页-1"},
        {
            "filepath": "demo.pdf",
            "pdf_service": _PdfServiceStub(),
            "context_payload": {
                "page_number_standard": "physical",
                "logical_start_physical": 1,
            },
        },
    )

    assert result == "fallback page=0"
    assert seen_pages == [0]


def test_handle_tool_read_page_text_supports_directory_anchor_expression(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)
    seen_pages: list[int] = []

    def _fake_get_page_text(_self, filepath, page_number, max_length=4000):
        _ = filepath
        _ = max_length
        seen_pages.append(page_number)
        return f"page={page_number}"

    monkeypatch.setattr(PdfService, "get_page_text", _fake_get_page_text)

    result = service._handle_tool_read_page_text(
        {"page_number": "目录-1"},
        {
            "filepath": "demo.pdf",
            "context_payload": {
                "page_number_standard": "physical",
                "logical_start_physical": 1,
                "toc_page_range": "9-15",
            },
        },
    )

    assert result == "page=7"
    assert seen_pages == [7]


def test_tool_loop_replays_assistant_reasoning_content_for_followup_calls(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    tool_call = {
        "id": "tc_reasoning",
        "type": "function",
        "function": {
            "name": "get_current_page",
            "arguments": "{}",
        },
    }

    call_count = {"n": 0}

    def _fake_execute_with_fallback(_feature_key, _call_fn):
        call_count["n"] += 1
        if call_count["n"] == 1:
            return "", [tool_call]
        return json.dumps({"explanation": "done", "follow_ups": [], "actions": []}, ensure_ascii=False), []

    monkeypatch.setattr(service, "_execute_with_feature_fallback", _fake_execute_with_fallback)
    monkeypatch.setattr(
        service.client,
        "get_last_openai_assistant_message",
        lambda: {
            "role": "assistant",
            "content": "",
            "tool_calls": [tool_call],
            "reasoning_content": "先执行工具，再输出最终答案",
        },
    )
    monkeypatch.setattr(service, "_execute_tool_request", lambda *args, **kwargs: "{\"ok\": true}")

    messages = [{"role": "user", "content": "继续"}]
    execution_context = {
        "filepath": "demo.pdf",
        "pending_actions": [],
        "pdf_page_count": 10,
        "tool_system": service._build_explain_tool_system(has_file=True),
    }

    explanation, followups, actions = service.tool_runtime.request_with_tool_loop_via_events(
        messages,
        tools=service._tool_schemas_from_system(service._build_explain_tool_system(has_file=True)),
        execution_context=execution_context,
    )

    assert explanation == "done"
    assert followups == []
    assert actions == []
    assistant_messages = [item for item in messages if isinstance(item, dict) and item.get("role") == "assistant"]
    assert assistant_messages
    assert any(str(item.get("reasoning_content", "") or "") == "先执行工具，再输出最终答案" for item in assistant_messages)


def test_action_tools_append_pending_actions(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    execution_context = {
        "filepath": "demo.pdf",
        "pdf_page_count": 20,
        "pending_actions": [],
    }

    jump_ret = json.loads(service._handle_tool_jump_to_page({"page": 3}, execution_context))
    bm_ret = json.loads(service._handle_tool_add_bookmark({"page": 4, "title": "重点"}, execution_context))
    hl_ret = json.loads(service._handle_tool_add_highlight_mark({"page": 5, "text": "RAG"}, execution_context))

    assert jump_ret.get("ok") is True
    assert bm_ret.get("ok") is True
    assert hl_ret.get("ok") is True
    assert len(execution_context["pending_actions"]) == 3


def test_guided_focus_tool_replaces_pending_focus_action(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    execution_context = {
        "filepath": "demo.pdf",
        "pdf_page_count": 20,
        "pending_actions": [],
    }

    first = json.loads(service._handle_tool_set_guided_focus_mark({"page": 5, "text": "first"}, execution_context))
    second = json.loads(service._handle_tool_set_guided_focus_mark({"page": 6, "text": "second"}, execution_context))

    assert first["ok"] is True
    assert second["ok"] is True
    assert execution_context["pending_actions"] == [
        {
            "type": "set_guided_focus_mark",
            "page": 6,
            "text": "second",
            "color": [0.0, 1.0, 1.0],
            "label": "聚焦第 6 页引导学习语段",
        }
    ]


def test_normalize_actions_supports_guided_focus_mark(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    actions = service._normalize_actions(
        [
            {"type": "guided_focus_mark", "page": 3, "text": "target", "color": "blue"},
            {"type": "set_guided_focus_mark", "page": 3, "text": "target", "color": "cyan"},
        ],
        max_page=10,
    )

    assert actions == [
        {
            "type": "set_guided_focus_mark",
            "page": 3,
            "text": "target",
            "color": [0.0, 0.0, 1.0],
            "label": "聚焦第 3 页引导学习语段",
        }
    ]


def test_fastpath_tool_payload_ignores_plain_text_without_json_decode(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    def _fail_json_loads(_text):
        raise AssertionError("json.loads should not be called for plain tool text")

    monkeypatch.setattr("slicead.application.llm.llm_service.json.loads", _fail_json_loads)

    assert service._parse_fastpath_tool_payload("plain page text without json") == {}


def test_fastpath_tool_payload_extracts_json_object(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    payload = service._parse_fastpath_tool_payload('tool result: {"ok": true, "text": "重点"}')

    assert payload == {"ok": True, "text": "重点"}


def test_jump_to_chapter_tool_resolves_page_from_toc_and_appends_action(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    class _PdfServiceStub:
        @staticmethod
        def get_toc(_filepath):
            return [
                [1, "第一章 测度空间", 15],
                [1, "第七章 随机积分", 128],
                [1, "附录A", 301],
            ]

    execution_context = {
        "filepath": "demo.pdf",
        "pdf_service": _PdfServiceStub(),
        "pdf_page_count": 400,
        "pending_actions": [],
    }

    result = json.loads(service._handle_tool_jump_to_chapter({"chapter_name": "第七章"}, execution_context))

    assert result["ok"] is True
    assert result["page"] == 128
    assert result["matched_title"] == "第七章 随机积分"
    assert execution_context["pending_actions"] == [
        {"type": "jump_page", "page": 128, "label": "跳转到章节：第七章 随机积分"}
    ]


def test_jump_to_chapter_tool_returns_error_when_toc_has_no_match(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    class _PdfServiceStub:
        @staticmethod
        def get_toc(_filepath):
            return [[1, "第一章 测度空间", 15], [1, "第二章 概率空间", 40]]

    execution_context = {
        "filepath": "demo.pdf",
        "pdf_service": _PdfServiceStub(),
        "pdf_page_count": 200,
        "pending_actions": [],
    }

    result = json.loads(service._handle_tool_jump_to_chapter({"chapter_name": "第七章"}, execution_context))

    assert result["ok"] is False
    assert "未找到" in result["message"]
    assert execution_context["pending_actions"] == []


def test_finalize_explanation_result_merges_pending_actions(tmp_path):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    raw = '{"explanation":"ok","follow_ups":[],"actions":[]}'
    messages = [{"role": "user", "content": "请跳转并加书签"}]
    execution_context = {
        "filepath": "demo.pdf",
        "pdf_page_count": 30,
        "toc_draft_rows": None,
        "pending_actions": [
            {"type": "jump_page", "page": 7, "label": "跳到 7 页"},
            {"type": "add_bookmark", "page": 7, "title": "第7页重点"},
        ],
    }

    explanation, followups, actions = service._finalize_explanation_result(raw, messages, execution_context)


def test_optional_postprocess_failures_do_not_break_orchestrate_result(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    monkeypatch.setattr(service.prompt_builder, "build_tooling", lambda *_args, **_kwargs: ({}, [], set()))
    monkeypatch.setattr(service, "_should_use_planner", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(service.tool_runtime, "request_with_tool_loop_via_events", lambda *_args, **_kwargs: ("主回答", [], []))
    monkeypatch.setattr(service, "finalize_conversation_result", lambda *_args, **_kwargs: ("主回答", [], []))
    monkeypatch.setattr(service, "_maybe_update_global_skills", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("global ssl eof")))
    monkeypatch.setattr(service, "_maybe_update_book_skills", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("book ssl eof")))
    monkeypatch.setattr(service, "_maybe_update_question_candidates", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("question ssl eof")))

    result = service.conversation_orchestrator.orchestrate(
        [{"role": "user", "content": "解释这一页"}],
        filepath=None,
        context_payload={},
    )

    assert result == ("主回答", [], [])
    trace = service._last_request_trace
    assert isinstance(trace, dict)
    assert [item.get("step") for item in trace.get("postprocess_errors", [])] == [
        "global_skills",
        "book_skills",
        "question_candidates",
    ]


def test_orchestrate_direct_jump_page_intent_uses_tool_loop(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    monkeypatch.setattr(PdfService, "scan_structure_status", lambda _self, _filepath: "structured")
    monkeypatch.setattr(PdfService, "get_page_count", lambda _self, _filepath: 200)
    monkeypatch.setattr(
        service,
        "_request_explanation_with_planner",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("planner should not be called")),
    )
    monkeypatch.setattr(service.tool_runtime, "request_with_tool_loop_via_events", lambda *_args, **_kwargs: ("进入普通工具链路", [], []))

    explanation, followups, actions = service.conversation_orchestrator.orchestrate(
        [{"role": "user", "content": "跳转到第120页"}],
        filepath="demo.pdf",
        context_payload={},
    )

    assert explanation == "进入普通工具链路"
    assert followups == []
    assert actions == []
    trace = service.get_last_request_trace()
    assert trace.get("route") == "tool_loop"


def test_orchestrate_out_of_range_page_intent_uses_tool_loop(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    monkeypatch.setattr(PdfService, "scan_structure_status", lambda _self, _filepath: "structured")
    monkeypatch.setattr(PdfService, "get_page_count", lambda _self, _filepath: 50)
    monkeypatch.setattr(
        service,
        "_request_explanation_with_planner",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("planner should not be called")),
    )
    monkeypatch.setattr(service.tool_runtime, "request_with_tool_loop_via_events", lambda *_args, **_kwargs: ("进入普通工具链路", [], []))

    explanation, followups, actions = service.conversation_orchestrator.orchestrate(
        [{"role": "user", "content": "跳转到第120页"}],
        filepath="demo.pdf",
        context_payload={},
    )

    assert explanation == "进入普通工具链路"
    assert followups == []
    assert actions == []
    trace = service.get_last_request_trace()
    assert trace.get("route") == "tool_loop"


def test_orchestrate_highlight_intent_with_selected_text_uses_tool_loop(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    monkeypatch.setattr(PdfService, "scan_structure_status", lambda _self, _filepath: "structured")
    monkeypatch.setattr(PdfService, "get_page_count", lambda _self, _filepath: 200)
    monkeypatch.setattr(
        service,
        "_request_explanation_with_planner",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("planner should not be called")),
    )
    monkeypatch.setattr(service.tool_runtime, "request_with_tool_loop_via_events", lambda *_args, **_kwargs: ("进入普通工具链路", [], []))

    explanation, followups, actions = service.conversation_orchestrator.orchestrate(
        [{"role": "user", "content": "标记此页重点内容，使用黄色高亮"}],
        filepath="demo.pdf",
        context_payload={
            "current_page": 78,
            "current_page_physical": 78,
            "page_number_standard": "physical",
            "selected_text": "确定每个测试用例的预期输出是因果图方法的固有部分",
        },
    )

    assert explanation == "进入普通工具链路"
    assert followups == []
    assert actions == []
    trace = service.get_last_request_trace()
    assert trace.get("route") == "tool_loop"


def test_orchestrate_highlight_intent_without_selected_text_uses_tool_loop(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    monkeypatch.setattr(PdfService, "scan_structure_status", lambda _self, _filepath: "structured")
    monkeypatch.setattr(PdfService, "get_page_count", lambda _self, _filepath: 200)
    monkeypatch.setattr(
        PdfService,
        "get_page_text",
        lambda _self, _filepath, _page, max_length=4000: (
            "注意，这并不意味着需要编写出60个测试用例。"
            "因此，我们得到了一组虽然不多但很有效的测试用例。"
            "确定每个测试用例的预期输出是因果图方法的固有部分。"
        ),
    )
    monkeypatch.setattr(
        service,
        "_request_explanation_with_planner",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("planner should not be called")),
    )
    monkeypatch.setattr(service.tool_runtime, "request_with_tool_loop_via_events", lambda *_args, **_kwargs: ("进入普通工具链路", [], []))

    explanation, followups, actions = service.conversation_orchestrator.orchestrate(
        [{"role": "user", "content": "请把此页重点高亮"}],
        filepath="demo.pdf",
        context_payload={
            "current_page": 78,
            "current_page_physical": 78,
            "page_number_standard": "physical",
        },
    )

    assert explanation == "进入普通工具链路"
    assert followups == []
    assert actions == []
    trace = service.get_last_request_trace()
    assert trace.get("route") == "tool_loop"


def test_orchestrate_highlight_plus_qa_intent_does_not_use_fast_path(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    monkeypatch.setattr(PdfService, "scan_structure_status", lambda _self, _filepath: "structured")
    monkeypatch.setattr(PdfService, "get_page_count", lambda _self, _filepath: 200)
    monkeypatch.setattr(
        service,
        "_request_explanation_with_planner",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("planner should not be called")),
    )
    monkeypatch.setattr(service.tool_runtime, "request_with_tool_loop_via_events", lambda *_args, **_kwargs: ("这是正常问答链路回答", [], []))

    explanation, followups, actions = service.conversation_orchestrator.orchestrate(
        [{"role": "user", "content": "标记此页重点并解释原因"}],
        filepath="demo.pdf",
        context_payload={
            "current_page": 12,
            "current_page_physical": 12,
            "page_number_standard": "physical",
        },
    )

    assert explanation == "这是正常问答链路回答"
    assert followups == []
    assert actions == []
    trace = service.get_last_request_trace()
    assert trace.get("route") == "tool_loop"


def test_orchestrate_annotation_question_does_not_use_highlight_fast_path(tmp_path, monkeypatch):
    repository = cast(LibraryRepository, FakeRepository(str(tmp_path)))
    service = LlmService(repository)

    monkeypatch.setattr(PdfService, "scan_structure_status", lambda _self, _filepath: "structured")
    monkeypatch.setattr(PdfService, "get_page_count", lambda _self, _filepath: 200)
    monkeypatch.setattr(
        service,
        "_request_explanation_with_planner",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("planner should not be called")),
    )
    monkeypatch.setattr(service.tool_runtime, "request_with_tool_loop_via_events", lambda *_args, **_kwargs: ("这是只读问答链路回答", [], []))

    explanation, followups, actions = service.conversation_orchestrator.orchestrate(
        [{"role": "user", "content": "第一组右侧有文字标注的单词有哪些"}],
        filepath="demo.pdf",
        context_payload={
            "current_page": 1,
            "current_page_physical": 1,
            "page_number_standard": "physical",
        },
    )

    assert explanation == "这是只读问答链路回答"
    assert followups == []
    assert actions == []
    trace = service.get_last_request_trace()
    assert trace.get("route") == "tool_loop"
