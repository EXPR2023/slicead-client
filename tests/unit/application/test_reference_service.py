from pathlib import Path

from slicead.application.knowledge.reference_service import ReferenceService
from slicead.data.library_repository import LibraryRepository


def _create_dummy_pdf(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.4\n%stage3-service\n")


def test_rebuild_retrieval_tree_persists_root_and_meta(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "graph_book.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    service = ReferenceService(repository)
    service.append_note(str(pdf_path), "该定义可在第 5 页找到", page=5, mode="manual")
    service.merge_terms(
        str(pdf_path),
        [{"term": "边际收益", "definition": "单位投入带来的新增收益", "page": 5}],
        mode="manual",
    )

    tree_payload = service.rebuild_retrieval_tree(str(pdf_path), overwrite=True)
    root_payload = tree_payload.get("root", {})
    meta_payload = tree_payload.get("meta", {})
    assert isinstance(root_payload, dict)
    assert isinstance(meta_payload, dict)
    assert str(root_payload.get("label", "")).startswith("检索根:")
    assert int(meta_payload.get("node_count", 0) or 0) >= 1
    assert int(meta_payload.get("edge_count", 0) or 0) >= 0

    payload = service.cache_repository.load_book_cache(str(pdf_path))
    stored_root = payload.get("knowledge_root", {})
    assert isinstance(stored_root, dict)
    assert stored_root.get("label") == root_payload.get("label")


def test_rebuild_retrieval_tree_for_focus_overwrites_root(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "focus_graph_book.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    service = ReferenceService(repository)
    service.merge_terms(
        str(pdf_path),
        [
            {"term": "RAPTOR", "definition": "递归聚合形成检索树", "page": 7},
            {"term": "向量召回", "definition": "先检索再重排", "page": 8},
        ],
        mode="manual",
    )

    tree_payload = service.rebuild_retrieval_tree(
        str(pdf_path),
        focus_texts=["RAPTOR", "检索树"],
        overwrite=True,
    )
    root_payload = tree_payload.get("root", {})
    assert isinstance(root_payload, dict)
    assert "RAPTOR" in str(root_payload.get("label", ""))

    payload = service.cache_repository.load_book_cache(str(pdf_path))
    stored_root = payload.get("knowledge_root", {})
    assert isinstance(stored_root, dict)
    assert "RAPTOR" in str(stored_root.get("label", ""))
    assert stored_root.get("focus_keywords")


def test_import_review_results_updates_mastery_and_queue_priority(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "review_import_book.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    book = repository.get_book(str(pdf_path))
    assert book is not None

    service = ReferenceService(repository)
    service.upsert_question_candidates(
        str(pdf_path),
        [
            {
                "id": "candidate-review-1",
                "question": "不看原文，你现在能解释压缩映射的作用吗？",
                "type": "review_prompt",
                "mode": "review",
                "confidence": 0.82,
                "selected_text": "压缩映射",
                "page": 6,
                "answer_hint": "它用于保证迭代收敛。",
            }
        ],
        mode="manual",
    )

    review_state = service.get_review_state(str(pdf_path), max_queue_items=4)
    current_item = review_state["queue"][0]
    base_priority = int(current_item.get("priority", 0) or 0)

    result = service.import_review_results(
        [
            {
                "source": f"book:{book.book_id}:concept:{current_item['concept_id']}",
                "book_id": book.book_id,
                "target_kind": "concept",
                "target_id": current_item["concept_id"],
                "event": "wrong",
                "reviewed_at": 100.0,
            },
            {
                "source": f"book:{book.book_id}:concept:{current_item['concept_id']}",
                "book_id": book.book_id,
                "target_kind": "concept",
                "target_id": current_item["concept_id"],
                "event": "stuck",
                "reviewed_at": 200.0,
            },
            {
                "source": f"book:{book.book_id}:concept:{current_item['concept_id']}",
                "book_id": book.book_id,
                "target_kind": "concept",
                "target_id": current_item["concept_id"],
                "event": "correct",
                "reviewed_at": 300.0,
            },
        ],
        mode="manual",
    )

    assert result["ok"] is True
    assert result["applied_count"] == 3
    assert result["books_touched"] == 1
    assert result["unresolved_sources"] == []

    updated_state = service.get_review_state(str(pdf_path), max_queue_items=4, rebuild_if_empty=False)
    updated_item = next(item for item in updated_state["queue"] if item["concept_id"] == current_item["concept_id"])
    payload = service.cache_repository.load_book_cache(str(pdf_path))
    concept_mastery = payload["concept_mastery"][current_item["concept_id"]]

    assert concept_mastery["review_count"] == 3
    assert concept_mastery["correct_count"] == 1
    assert concept_mastery["wrong_count"] == 1
    assert concept_mastery["stuck_count"] == 1
    assert concept_mastery["last_result"] == "correct"
    assert abs(float(concept_mastery["mastery"]) - 0.4) < 1e-6

    assert updated_item["review_count"] == 3
    assert updated_item["wrong_count"] == 1
    assert updated_item["stuck_count"] == 1
    assert updated_item["correct_count"] == 1
    assert updated_item["last_result"] == "correct"
    assert float(updated_item["last_reviewed_at"]) == 300.0
    assert int(updated_item["priority"]) > base_priority
