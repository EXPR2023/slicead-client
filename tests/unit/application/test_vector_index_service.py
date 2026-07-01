from pathlib import Path
from typing import Any, cast

from slicead.application.knowledge.vector_index_service import VectorIndexService
from slicead.data.library_repository import LibraryRepository
from slicead.domain.models import LlmSettings, StructureStatus
from slicead.infrastructure.chroma_vector_store import ChromaVectorStoreAdapter


class _FakeAdapter:
    def diagnose_book_index(self, book_id, expected_index_version=None, expected_model=None):
        _ = book_id
        _ = expected_index_version
        _ = expected_model
        return True, "ok"

    def query_book(self, book_id, query_vec, top_k=1):
        _ = query_vec
        return [
            {
                "text": f"chunk-{book_id}-{index}",
                "distance": 0.1 + (index * 0.01),
                "metadata": {
                    "page": index + 1,
                    "chunk_index": index,
                    "embedding_model": "embed-demo",
                },
            }
            for index in range(max(1, int(top_k or 1)))
        ]


class _LexicalFakeAdapter(_FakeAdapter):
    def query_book(self, book_id, query_vec, top_k=1):
        _ = query_vec
        rows = [
            {
                "text": "unrelated passage",
                "distance": 0.05,
                "metadata": {"page": 1, "chunk_index": 0, "embedding_model": "embed-demo"},
            },
            {
                "text": "semantic compression target phrase",
                "distance": 0.08,
                "metadata": {"page": 2, "chunk_index": 1, "embedding_model": "embed-demo"},
            },
        ]
        return rows[: max(1, int(top_k or 1))]


class _FakeCopyAdapter:
    def __init__(self):
        self.copied = []

    def copy_book_dir_to(self, source_book_dir, book_id):
        target = f"/target/{book_id}"
        self.copied.append((source_book_dir, book_id, target))
        return target


class _FakeWriteAdapter:
    def __init__(self):
        self.replaced = []

    def replace_book_chunks(self, book_id, *, ids, documents, embeddings, metadatas):
        self.replaced.append(
            {
                "book_id": book_id,
                "ids": list(ids),
                "documents": list(documents),
                "embeddings": list(embeddings),
                "metadatas": list(metadatas),
            }
        )

    def get_book_dir(self, book_id):
        return f"/vectors/{book_id}"


class _FakeLlmClient:
    def embedding_openai_compatible(self, base_url, api_key, model, texts):
        _ = base_url
        _ = api_key
        _ = model
        return [[0.1, 0.2, 0.3] for _ in texts]


class _FailingEmbeddingClient:
    def embedding_openai_compatible(self, base_url, api_key, model, texts):
        _ = base_url
        _ = api_key
        _ = model
        _ = texts
        raise RuntimeError("Network request failed after 4 attempt(s); retried=yes; endpoint=embed.example.com")


def _create_dummy_pdf(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.4\n%vector-test\n")


def test_retrieve_candidates_limits_cross_book_scope_to_related_books(isolated_library_home, tmp_path, monkeypatch):
    repository = LibraryRepository()
    current_pdf = tmp_path / "current.pdf"
    related_pdf = tmp_path / "related.pdf"
    other_pdf = tmp_path / "other.pdf"
    for pdf_path in (current_pdf, related_pdf, other_pdf):
        _create_dummy_pdf(pdf_path)
        repository.upsert_book(str(pdf_path), structure_status=StructureStatus.TEXT_ONLY)
        repository.update_book_rag_state(str(pdf_path), rag_index_status="indexed", save_immediately=True)

    current_book = repository.get_book(str(current_pdf))
    related_book = repository.get_book(str(related_pdf))
    assert current_book is not None
    assert related_book is not None

    repository.update_book_related_books(str(current_pdf), [related_book.book_id])
    repository.save_llm_settings(
        LlmSettings(
            provider="copilot",
            model="gpt-4o-mini",
            rag_enabled=True,
            cross_book_rag_enabled=True,
            embedding_base_url="https://embed.example.com/v1",
            embedding_api_key="secret",
            embedding_model="embed-demo",
            vector_store_dir=str(tmp_path / "vector_store"),
            embedding_top_k=4,
        )
    )

    service = VectorIndexService(repository, llm_client=cast(Any, _FakeLlmClient()))
    monkeypatch.setattr(service, "validate_embedding_config", lambda: (True, "ok"))
    monkeypatch.setattr(service, "_adapter", lambda preferred_dir="": _FakeAdapter())

    rows = service.retrieve_candidates("压缩映射", str(current_pdf), top_k=4)

    filepaths = {str(item.get("filepath", "")) for item in rows}
    assert str(current_pdf) in filepaths
    assert str(related_pdf) in filepaths
    assert str(other_pdf) not in filepaths

    all_rows = service.retrieve_candidates("鍘嬬缉鏄犲皠", str(current_pdf), top_k=6, scope="all_indexed_books")
    all_filepaths = {str(item.get("filepath", "")) for item in all_rows}
    assert str(other_pdf) in all_filepaths


def test_retrieve_candidates_status_threshold_and_rerank(isolated_library_home, tmp_path, monkeypatch):
    repository = LibraryRepository()
    current_pdf = tmp_path / "current.pdf"
    _create_dummy_pdf(current_pdf)
    repository.upsert_book(str(current_pdf), structure_status=StructureStatus.TEXT_ONLY)
    repository.update_book_rag_state(str(current_pdf), rag_index_status="indexed", save_immediately=True)
    repository.save_llm_settings(
        LlmSettings(
            rag_enabled=True,
            embedding_base_url="https://embed.example.com/v1",
            embedding_api_key="secret",
            embedding_model="embed-demo",
            vector_store_dir=str(tmp_path / "vector_store"),
            embedding_top_k=2,
        )
    )

    service = VectorIndexService(repository, llm_client=cast(Any, _FakeLlmClient()))
    monkeypatch.setattr(service, "validate_embedding_config", lambda: (True, "ok"))
    monkeypatch.setattr(service, "_adapter", lambda preferred_dir="": _LexicalFakeAdapter())

    filtered = service.retrieve_candidates("semantic compression", str(current_pdf), min_similarity=0.99, return_status=True)
    assert filtered["status"] == "no_results"
    assert filtered["candidates"] == []

    reranked = service.retrieve_candidates("semantic compression", str(current_pdf), top_k=2, rerank=True, return_status=True)
    assert reranked["status"] == "ok"
    assert reranked["candidates"][0]["text"] == "semantic compression target phrase"


def test_retrieve_candidates_degrades_when_query_embedding_fails(isolated_library_home, tmp_path, monkeypatch):
    repository = LibraryRepository()
    current_pdf = tmp_path / "current.pdf"
    _create_dummy_pdf(current_pdf)
    repository.upsert_book(str(current_pdf), structure_status=StructureStatus.TEXT_ONLY)
    repository.update_book_rag_state(str(current_pdf), rag_index_status="indexed", save_immediately=True)
    repository.save_llm_settings(
        LlmSettings(
            rag_enabled=True,
            embedding_base_url="https://embed.example.com/v1",
            embedding_api_key="secret",
            embedding_model="embed-demo",
            vector_store_dir=str(tmp_path / "vector_store"),
        )
    )

    service = VectorIndexService(repository, llm_client=cast(Any, _FailingEmbeddingClient()))
    monkeypatch.setattr(service, "validate_embedding_config", lambda: (True, "ok"))

    status = service.retrieve_candidates("semantic compression", str(current_pdf), return_status=True)
    rows = service.retrieve_candidates("semantic compression", str(current_pdf), return_status=False)

    assert status["ok"] is False
    assert status["status"] == "embedding_error"
    assert status["candidates"] == []
    assert "Network request failed" in status["message"]
    assert rows == []


def test_import_existing_vector_libraries_matches_by_filename(isolated_library_home, tmp_path, monkeypatch):
    repository = LibraryRepository()
    pdf_path = tmp_path / "vectorized.pdf"
    source_vector_dir = tmp_path / "exported_vectors" / "__guest__" / "source-book-id"
    _create_dummy_pdf(pdf_path)
    source_vector_dir.mkdir(parents=True, exist_ok=True)
    (source_vector_dir / "chroma.sqlite3").write_bytes(b"")

    repository.upsert_book(str(pdf_path), structure_status=StructureStatus.TEXT_ONLY)
    repository.save_llm_settings(
        LlmSettings(
            rag_enabled=True,
            embedding_model="embed-demo",
            vector_store_dir=str(tmp_path / "target_vectors"),
        )
    )

    def fake_inspect(_cls, book_dir):
        return {
            "source_dir": str(book_dir),
            "book_id": "source-book-id",
            "filepath": str(tmp_path / "old" / "vectorized.pdf"),
            "filename": "vectorized.pdf",
            "embedding_model": "embed-demo",
            "index_version": VectorIndexService.INDEX_VERSION,
            "indexed_at": 123.0,
            "chunks_count": 7,
        }

    copy_adapter = _FakeCopyAdapter()
    service = VectorIndexService(repository, llm_client=cast(Any, _FakeLlmClient()))
    monkeypatch.setattr(ChromaVectorStoreAdapter, "inspect_book_dir", classmethod(fake_inspect))
    monkeypatch.setattr(service, "_adapter", lambda preferred_dir="": copy_adapter)

    result = service.import_existing_vector_libraries([str(source_vector_dir)])

    book = repository.get_book(str(pdf_path))
    assert book is not None
    assert result["skipped"] == []
    assert len(result["imported"]) == 1
    assert copy_adapter.copied == [(str(source_vector_dir), book.book_id, f"/target/{book.book_id}")]
    assert book.rag_index_status == "indexed"
    assert book.rag_embedding_model == "embed-demo"
    assert book.rag_chunks_count == 7


def test_index_book_progress_does_not_report_complete_before_finish(isolated_library_home, tmp_path, monkeypatch):
    repository = LibraryRepository()
    pdf_path = tmp_path / "progress.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path), structure_status=StructureStatus.TEXT_ONLY)
    repository.save_llm_settings(
        LlmSettings(
            rag_enabled=True,
            embedding_base_url="https://embed.example.com/v1",
            embedding_api_key="secret",
            embedding_model="embed-demo",
            vector_store_dir=str(tmp_path / "vector_store"),
            embedding_chunk_size=200,
            embedding_chunk_overlap=0,
        )
    )

    service = VectorIndexService(repository, llm_client=cast(Any, _FakeLlmClient()))
    fake_adapter = _FakeWriteAdapter()
    monkeypatch.setattr(service, "validate_embedding_config", lambda: (True, "ok"))
    monkeypatch.setattr(service, "_adapter", lambda preferred_dir="": fake_adapter)

    def fake_build_chunks(_filepath, *, progress_callback=None, **_kwargs):
        if callable(progress_callback):
            progress_callback(1, 2)
            progress_callback(2, 2)
        return [
            {"text": "alpha", "page": 1, "chunk_index": 0},
            {"text": "beta", "page": 2, "chunk_index": 1},
        ]

    monkeypatch.setattr(service, "_build_book_chunks", fake_build_chunks)

    progress = []
    payload = service.index_book(
        str(pdf_path),
        progress_callback=lambda current, total: progress.append((current, total)),
    )

    assert payload["indexed_chunks"] == 2
    assert fake_adapter.replaced
    assert progress
    assert all(current < total for current, total in progress)
    assert max(current for current, _total in progress) == 98
