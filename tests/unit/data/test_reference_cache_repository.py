import json
import time
from pathlib import Path

from slicead.data.library_repository import LibraryRepository
from slicead.data.reference_cache_repository import ReferenceCacheRepository


def _create_dummy_pdf(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.4\n%stage3\n")


def test_append_note_and_merge_terms_by_book_id(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_a.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)

    ok, msg = cache_repo.append_note(
        str(pdf_path),
        "这是一次解释结果",
        page=3,
        trigger_question="这段话什么意思",
        source_text="原文片段",
    )

    assert ok is True
    assert "保存" in msg or "去重" in msg

    merge_ok, merge_msg = cache_repo.merge_terms(
        str(pdf_path),
        [{"term": "压缩映射", "definition": "一种映射方法", "page": 3}],
    )
    assert merge_ok is True
    assert "术语" in merge_msg

    payload = cache_repo.load_book_cache(str(pdf_path))
    assert payload.get("book_id")
    assert payload.get("filepath") == str(pdf_path)
    assert len(payload.get("notes", [])) == 1
    assert payload["notes"][0]["page"] == 3
    assert payload["notes"][0]["trigger_question"] == "这段话什么意思"
    assert payload["terms"][0]["term"] == "压缩映射"


def test_book_skill_candidates_promote_and_record_use(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_skill.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)

    first = cache_repo.upsert_book_skill_candidates(
        str(pdf_path),
        [
            {
                "summary": "本书中的 agent 默认指代智能体执行单元。",
                "kind": "term",
                "confidence": 0.74,
                "evidence": "第一章术语表",
            }
        ],
    )
    second = cache_repo.upsert_book_skill_candidates(
        str(pdf_path),
        [
            {
                "summary": "本书中的 agent 默认指代智能体执行单元。",
                "kind": "term",
                "confidence": 0.74,
                "evidence": "第一章术语表",
            }
        ],
    )

    assert first == []
    assert len(second) == 1
    assert second[0]["status"] == "active"

    active = cache_repo.get_active_book_skills(str(pdf_path))
    assert len(active) == 1
    assert active[0]["summary"] == "本书中的 agent 默认指代智能体执行单元。"

    assert cache_repo.record_book_skill_use(str(pdf_path), [active[0]["id"]]) is True
    payload = cache_repo.load_book_cache(str(pdf_path))
    assert payload["book_skills"][0]["last_used_at"] > 0
    assert payload["book_skills"][0]["call_count"] == 1

    assert cache_repo.record_book_skill_use(str(pdf_path), [active[0]["id"]]) is True
    payload = cache_repo.load_book_cache(str(pdf_path))
    assert payload["book_skills"][0]["call_count"] == 2


def test_book_skill_can_be_disabled_and_deleted(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_skill_manage.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)
    cache_repo.upsert_book_skill_candidates(
        str(pdf_path),
        [
            {
                "summary": "本书中的 token 默认指代词元，而不是凭证。",
                "kind": "term",
                "confidence": 0.78,
                "evidence": "第二章术语说明",
            }
        ],
    )
    promoted = cache_repo.upsert_book_skill_candidates(
        str(pdf_path),
        [
            {
                "summary": "本书中的 token 默认指代词元，而不是凭证。",
                "kind": "term",
                "confidence": 0.78,
                "evidence": "第二章术语说明",
            }
        ],
    )
    assert len(promoted) == 1
    skill_id = promoted[0]["id"]

    assert cache_repo.set_book_skill_status(str(pdf_path), skill_id, "disabled") is True
    assert cache_repo.get_active_book_skills(str(pdf_path)) == []

    disabled_payload = cache_repo.get_book_skill_memory(str(pdf_path))
    assert disabled_payload["skills"][0]["status"] == "disabled"

    assert cache_repo.delete_book_skill(str(pdf_path), skill_id) is True
    assert cache_repo.get_book_skill_memory(str(pdf_path))["skills"] == []


def test_manual_book_skill_crud(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_skill_manual.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)
    saved = cache_repo.save_book_skill(
        str(pdf_path),
        {
            "summary": "本书中的 prompt 默认指提示词，不翻译成提示。",
            "kind": "term",
        },
    )

    assert saved["scope"] == "book"
    assert saved["status"] == "active"
    assert saved["confidence"] == 1.0
    assert saved["evidence"] == "手动写入"
    assert saved["source"] == "manual"
    assert saved["priority"] == 50
    assert saved["tags"] == []
    assert saved["applies_to"] == {}
    assert cache_repo.get_active_book_skills(str(pdf_path))[0]["summary"] == "本书中的 prompt 默认指提示词，不翻译成提示。"

    updated = cache_repo.save_book_skill(
        str(pdf_path),
        {
            "id": saved["id"],
            "summary": "本书中的 prompt 默认保留英文 prompt。",
            "kind": "convention",
            "status": "disabled",
            "evidence": "手动调整",
        },
    )

    assert updated["id"] == saved["id"]
    assert updated["status"] == "disabled"
    assert updated["source"] == "manual"
    assert cache_repo.get_active_book_skills(str(pdf_path)) == []

    assert cache_repo.set_book_skill_status(str(pdf_path), saved["id"], "active") is True
    assert cache_repo.get_active_book_skills(str(pdf_path))[0]["summary"] == "本书中的 prompt 默认保留英文 prompt。"

    assert cache_repo.delete_book_skill(str(pdf_path), saved["id"]) is True
    assert cache_repo.get_book_skill_memory(str(pdf_path))["skills"] == []


def test_book_skill_memory_prunes_stale_and_excess_candidates(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_skill_prune.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)
    now_ts = time.time()
    stale_ts = now_ts - cache_repo.BOOK_SKILL_STALE_CANDIDATE_SECONDS - 60
    candidate_items = []
    for idx in range(cache_repo.MAX_BOOK_SKILL_CANDIDATES + 4):
        candidate_items.append(
            {
                "id": f"candidate-{idx}",
                "scope": "book",
                "summary": f"本书候选规则 {idx} 需要保留。",
                "kind": "convention",
                "status": "candidate",
                "confidence": 0.74,
                "hit_count": 1,
                "evidence": f"证据 {idx}",
                "created_at": now_ts - idx,
                "last_seen_at": now_ts - idx,
                "last_used_at": 0.0,
            }
        )

    cache_repo.save_book_cache(
        str(pdf_path),
        {
            "book_skills": [
                {
                    "id": "active-1",
                    "scope": "book",
                    "summary": "本书中的页码默认按正文逻辑页理解。",
                    "kind": "convention",
                    "status": "active",
                    "confidence": 0.88,
                    "hit_count": 3,
                    "evidence": "多次追问页码语义",
                    "created_at": now_ts,
                    "last_seen_at": now_ts,
                    "last_used_at": now_ts,
                },
                {
                    "id": "stale-noise",
                    "scope": "book",
                    "summary": "本书中的这里默认看当前页。",
                    "kind": "convention",
                    "status": "candidate",
                    "confidence": 0.65,
                    "hit_count": 1,
                    "evidence": "一次性表述",
                    "created_at": stale_ts,
                    "last_seen_at": stale_ts,
                    "last_used_at": 0.0,
                },
                *candidate_items,
            ]
        },
    )

    payload = cache_repo.get_book_skill_memory(str(pdf_path))
    skills = payload["skills"]
    candidates = [item for item in skills if item.get("status") == "candidate"]

    assert any(item.get("id") == "active-1" for item in skills)
    assert all(item.get("id") != "stale-noise" for item in skills)
    assert len(candidates) == cache_repo.MAX_BOOK_SKILL_CANDIDATES


def test_book_chat_session_persists_and_clears(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_chat_session.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)
    assert cache_repo.save_book_chat_session(
        str(pdf_path),
        [
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "用户问题"},
        ],
        [
            {"role": "user", "content": "用户问题"},
            {"role": "assistant", "content": "回答内容"},
        ],
        conversation_mode="exam",
    ) is True

    session = cache_repo.get_book_chat_session(str(pdf_path))
    assert session["messages"][0]["role"] == "system"
    assert session["messages"][1]["content"] == "用户问题"
    assert session["display_messages"][1]["content"] == "回答内容"
    assert session["conversation_mode"] == "exam"

    payload = cache_repo.load_book_cache(str(pdf_path))
    assert payload["chat_session"]["display_messages"][1]["content"] == "回答内容"
    assert payload["chat_session"]["conversation_mode"] == "exam"

    assert cache_repo.clear_book_chat_session(str(pdf_path)) is True
    cleared = cache_repo.get_book_chat_session(str(pdf_path))
    assert cleared == {"history": [], "messages": [], "display_messages": [], "conversation_mode": "default"}


def test_book_chat_session_normalizer_preserves_process_trace_events():
    class _Repo:
        data_path = str(Path("cache") / "unit-reference-normalize")

    Path(_Repo.data_path).mkdir(parents=True, exist_ok=True)
    repository = _Repo()
    cache_repo = ReferenceCacheRepository(repository)

    session = cache_repo._normalize_chat_session_payload(
        {
            "messages": [
                {"role": "system", "content": "system prompt"},
                {"role": "user", "content": "question"},
            ],
            "display_messages": [
                {"role": "user", "content": "question"},
                {
                    "role": "process",
                    "content": "trace",
                    "collapsed": True,
                    "trace_events": [
                        {
                            "request_id": "req-cache",
                            "type": "tool_finished",
                            "title": "tool done",
                            "status": "done",
                            "tool": "get_toc",
                            "result_preview": "{\"ok\": true}",
                            "duration_ms": 7,
                            "ts": 1700000000.0,
                        }
                    ],
                },
                {"role": "assistant", "content": "answer"},
            ],
        }
    )

    assert session["display_messages"][1]["role"] == "process"
    assert session["display_messages"][1]["collapsed"] is True
    assert session["display_messages"][1]["trace_events"][0]["tool"] == "get_toc"
    assert session["display_messages"][1]["trace_events"][0]["duration_ms"] == 7


def test_book_chat_session_history_archives_and_deletes(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_chat_history.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)
    assert cache_repo.save_book_chat_session(
        str(pdf_path),
        [
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "什么是压缩映射"},
            {"role": "assistant", "content": "这是第一轮回答"},
        ],
        [
            {"role": "user", "content": "什么是压缩映射"},
            {"role": "assistant", "content": "这是第一轮回答"},
        ],
    ) is True

    archived = cache_repo.archive_book_chat_session(str(pdf_path), title="压缩映射", conversation_mode="socratic")

    assert archived["title"] == "压缩映射"
    assert archived["conversation_mode"] == "socratic"
    session = cache_repo.get_book_chat_session(str(pdf_path))
    assert session["messages"] == []
    assert session["display_messages"] == []
    assert len(session["history"]) == 1
    assert session["history"][0]["conversation_mode"] == "socratic"

    history_item = cache_repo.get_book_chat_session_history_item(str(pdf_path), archived["session_id"])
    assert history_item["display_messages"][1]["content"] == "这是第一轮回答"
    assert cache_repo.delete_book_chat_session_history_item(str(pdf_path), archived["session_id"]) is True
    assert cache_repo.list_book_chat_session_history(str(pdf_path)) == []


def test_cache_file_uses_book_id_key(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_b.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)
    ok, _ = cache_repo.append_note(str(pdf_path), "记录一条")
    assert ok is True

    cache_path = cache_repo.get_book_cache_path(str(pdf_path))
    assert cache_path is not None
    assert Path(cache_path).exists()
    assert Path(cache_path).name.endswith(".json")


def test_review_state_builds_min_queue_and_persists_progress(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_review_queue.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)
    cache_repo.merge_terms(
        str(pdf_path),
        [{"term": "压缩映射", "definition": "一种将空间收缩到更小范围的映射"}],
    )
    upserted = cache_repo.upsert_question_candidates(
        str(pdf_path),
        [
            {
                "question": "不看原文，你现在能解释压缩映射的作用吗？",
                "type": "review_prompt",
                "mode": "review",
                "confidence": 0.82,
                "selected_text": "压缩映射",
                "page": 6,
                "answer_hint": "它用于保证迭代收敛。",
            }
        ],
    )

    assert len(upserted) == 1

    review_state = cache_repo.get_review_state(str(pdf_path), max_queue_items=4)

    assert len(review_state["queue"]) >= 2
    assert review_state["queue"][0]["source"] == "question_candidate"
    assert any(item.get("source") == "term" for item in review_state["queue"])

    second_item = review_state["queue"][1]
    saved_state = cache_repo.save_review_state(
        str(pdf_path),
        {
            **review_state,
            "queue": review_state["queue"],
            "current_index": 1,
            "active_item_id": second_item["id"],
            "completed_item_ids": [review_state["queue"][0]["id"]],
        },
        history_item={
            "item_id": second_item["id"],
            "event": "asked",
            "question": second_item["question"],
            "type": second_item["type"],
            "page": second_item.get("page"),
            "ts": time.time(),
        },
    )

    assert saved_state["current_index"] == 1
    assert saved_state["active_item_id"] == second_item["id"]

    payload = cache_repo.load_book_cache(str(pdf_path))
    assert payload["review_state"]["current_index"] == 1
    assert payload["review_state"]["active_item_id"] == second_item["id"]
    assert payload["review_history"][0]["item_id"] == second_item["id"]
    assert payload["concept_mastery"] == {}


def test_review_result_events_fold_into_concept_mastery(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_review_mastery.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)
    cache_repo.upsert_question_candidates(
        str(pdf_path),
        [
            {
                "question": "不看原文，你现在能解释压缩映射的作用吗？",
                "type": "review_prompt",
                "mode": "review",
                "confidence": 0.82,
                "selected_text": "压缩映射",
                "page": 6,
                "answer_hint": "它用于保证迭代收敛。",
            }
        ],
    )

    review_state = cache_repo.get_review_state(str(pdf_path), max_queue_items=4)
    current_item = review_state["queue"][0]
    base_ts = time.time()

    for offset, event in enumerate(["correct", "wrong", "stuck"]):
        review_state = cache_repo.save_review_state(
            str(pdf_path),
            review_state,
            history_item={
                "item_id": current_item["id"],
                "event": event,
                "concept_id": current_item["concept_id"],
                "concept_text": current_item["concept_text"],
                "question": current_item["question"],
                "type": current_item["type"],
                "page": current_item.get("page"),
                "ts": base_ts + offset,
            },
        )

    payload = cache_repo.load_book_cache(str(pdf_path))
    concept_mastery = payload["concept_mastery"][current_item["concept_id"]]

    assert concept_mastery["concept_text"] == "压缩映射"
    assert concept_mastery["review_count"] == 3
    assert concept_mastery["correct_count"] == 1
    assert concept_mastery["wrong_count"] == 1
    assert concept_mastery["stuck_count"] == 1
    assert concept_mastery["last_result"] == "stuck"
    assert abs(float(concept_mastery["mastery"]) - 0.4) < 1e-6

    events = [item["event"] for item in payload["review_history"][:3]]
    assert events == ["stuck", "wrong", "correct"]


def test_normalize_knowledge_tree_adds_extension_defaults(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_tree_defaults.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)
    cache_repo.save_book_cache(
        str(pdf_path),
        {
            "knowledge_tree": {
                "nodes": [
                    {"id": "ROOT", "label": "检索根", "type": "root", "level": 0},
                    {"id": "N1", "label": "第一章", "type": "chapter", "level": 1},
                ],
                "edges": [{"source": "ROOT", "target": "N1", "relation": ""}],
                "root": {"id": "ROOT", "label": "检索根"},
                "meta": {"builder": "test"},
            }
        },
    )

    payload = cache_repo.load_book_cache(str(pdf_path))
    tree = payload.get("knowledge_tree", {})
    assert isinstance(tree, dict)

    nodes = tree.get("nodes", [])
    assert isinstance(nodes, list)
    chapter = next(item for item in nodes if item.get("id") == "N1")
    assert chapter.get("parent_id") == "ROOT"
    assert chapter.get("source") == ""
    assert chapter.get("confidence") == 0.0
    assert chapter.get("trigger_question") == ""
    assert chapter.get("dedup_key") == ""
    assert isinstance(chapter.get("generated_at"), float)
    assert chapter.get("evidence_refs") == []


def test_append_knowledge_extension_node_dedups_and_updates_evidence(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_tree_dedup.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)
    cache_repo.save_book_cache(
        str(pdf_path),
        {
            "knowledge_tree": {
                "nodes": [
                    {"id": "ROOT", "label": "检索根", "type": "root", "level": 0},
                    {"id": "SEC_1", "label": "1.1 评估", "type": "section", "level": 2, "parent_id": "ROOT"},
                ],
                "edges": [{"source": "ROOT", "target": "SEC_1", "relation": ""}],
                "root": {"id": "ROOT", "label": "检索根"},
                "meta": {"builder": "test"},
            }
        },
    )

    ok1, msg1 = cache_repo.append_knowledge_extension_node(
        str(pdf_path),
        {
            "parent_id": "SEC_1",
            "label": "交叉验证",
            "summary": "可补充 K 折验证作为评估方法",
            "confidence": 0.82,
            "trigger_question": "该节还有哪些评估方法",
            "dedup_key": "dedup:cv",
            "evidence_refs": [{"summary": "来源A", "page": 12}],
        },
    )
    assert ok1 is True
    assert "写入" in msg1

    ok2, msg2 = cache_repo.append_knowledge_extension_node(
        str(pdf_path),
        {
            "parent_id": "SEC_1",
            "label": "交叉验证",
            "summary": "新增说明",
            "confidence": 0.76,
            "dedup_key": "dedup:cv",
            "evidence_refs": [{"summary": "来源B", "page": 15}],
        },
    )
    assert ok2 is True
    assert "去重" in msg2

    payload = cache_repo.load_book_cache(str(pdf_path))
    nodes = payload.get("knowledge_tree", {}).get("nodes", [])
    ext_nodes = [item for item in nodes if item.get("type") == "extension" and item.get("parent_id") == "SEC_1"]
    assert len(ext_nodes) == 1
    assert len(ext_nodes[0].get("evidence_refs", [])) == 2


def test_save_book_cache_strips_invalid_surrogates(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_surrogate_save.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)
    bad_label = "章\ud800节"
    ok = cache_repo.save_book_cache(
        str(pdf_path),
        {
            "knowledge_tree": {
                "nodes": [
                    {"id": "ROOT", "label": "检索根", "type": "root", "level": 0},
                    {"id": "N1", "label": bad_label, "type": "chapter", "level": 1},
                ],
                "edges": [{"source": "ROOT", "target": "N1", "relation": ""}],
                "root": {"id": "ROOT", "label": "检索根"},
                "meta": {"builder": "test"},
            }
        },
    )

    assert ok is True
    payload = cache_repo.load_book_cache(str(pdf_path))
    nodes = payload.get("knowledge_tree", {}).get("nodes", [])
    chapter = next(item for item in nodes if item.get("id") == "N1")
    assert "\ud800" not in chapter.get("label", "")


def test_save_book_cache_retries_win_permission_error_on_replace(isolated_library_home, tmp_path, monkeypatch):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_retry_replace.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)
    replace_calls: list[tuple[str, str]] = []

    def flaky_replace(src, dst):
        replace_calls.append((str(src), str(dst)))
        if len(replace_calls) < 3:
            return False, 5
        Path(dst).write_bytes(Path(src).read_bytes())
        Path(src).unlink()
        return True, None

    monkeypatch.setattr(cache_repo, "_replace_cache_file_once", flaky_replace)
    monkeypatch.setattr("slicead.data.reference_cache_repository.time.sleep", lambda _delay: None)

    ok = cache_repo.save_book_cache(str(pdf_path), {"terms": [{"term": "retry", "definition": "ok"}]})

    assert ok is True
    assert len(replace_calls) == 3
    payload = cache_repo.load_book_cache(str(pdf_path))
    assert payload["terms"][0]["term"] == "retry"


def test_save_book_cache_cleans_tmp_after_replace_permission_error(isolated_library_home, tmp_path, monkeypatch):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_replace_denied.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)
    cache_path = cache_repo.get_book_cache_path(str(pdf_path))
    assert cache_path is not None

    def denied_replace(src, dst):
        _ = src
        _ = dst
        return False, 5

    monkeypatch.setattr(cache_repo, "_replace_cache_file_once", denied_replace)
    monkeypatch.setattr("slicead.data.reference_cache_repository.time.sleep", lambda _delay: None)

    ok = cache_repo.save_book_cache(str(pdf_path), {"terms": [{"term": "denied", "definition": "no"}]})

    assert ok is False
    tmp_files = list(Path(cache_path).parent.glob(f"{Path(cache_path).name}.*.tmp"))
    assert tmp_files == []


def test_overwrite_knowledge_tree_strips_invalid_surrogates(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_surrogate_overwrite.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)
    ok = cache_repo.overwrite_knowledge_tree(
        str(pdf_path),
        {
            "root": {"id": "ROOT", "label": "检索根"},
            "nodes": [
                {"id": "ROOT", "label": "检索根", "type": "root", "level": 0},
                {"id": "SEC_1", "label": "评估\udfff方法", "type": "section", "level": 2, "parent_id": "ROOT"},
            ],
            "edges": [{"source": "ROOT", "target": "SEC_1", "relation": ""}],
            "meta": {"builder": "test"},
        },
    )

    assert ok is True
    payload = cache_repo.load_book_cache(str(pdf_path))
    labels = [str(item.get("label", "")) for item in payload.get("knowledge_tree", {}).get("nodes", [])]
    assert all("\udfff" not in text for text in labels)


def test_load_book_cache_recovers_from_empty_file(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_empty_cache.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)
    cache_path = cache_repo.get_book_cache_path(str(pdf_path))
    assert cache_path is not None

    Path(cache_path).write_text("", encoding="utf-8")

    payload = cache_repo.load_book_cache(str(pdf_path))
    assert payload.get("book_id")
    assert payload.get("knowledge_tree") == {}

    # 文件应已被恢复为可解析 JSON
    recovered = Path(cache_path).read_text(encoding="utf-8")
    assert recovered.strip().startswith("{")


def test_load_book_cache_recovers_from_invalid_json(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_bad_cache.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)
    cache_path = cache_repo.get_book_cache_path(str(pdf_path))
    assert cache_path is not None

    Path(cache_path).write_text("{invalid-json", encoding="utf-8")

    payload = cache_repo.load_book_cache(str(pdf_path))
    assert payload.get("book_id")
    assert payload.get("notes") == []
    assert payload.get("terms") == []


def test_question_candidates_upsert_and_merge(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "book_questions.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)
    first = cache_repo.upsert_question_candidates(
        str(pdf_path),
        [
            {
                "question": "为什么这里要先做压缩映射？",
                "type": "review_prompt",
                "mode": "review",
                "confidence": 0.74,
                "answer_hint": "为了把高维输入先投影到稳定空间。",
                "selected_text": "压缩映射",
                "page": 5,
            }
        ],
    )
    second = cache_repo.upsert_question_candidates(
        str(pdf_path),
        [
            {
                "question": "为什么这里要先做压缩映射？",
                "type": "review_prompt",
                "mode": "review",
                "confidence": 0.81,
                "answer_hint": "为了先稳定表示，再进入后续推理步骤。",
                "source_excerpt": "压缩映射负责先做表示归一。",
                "selected_text": "压缩映射",
                "page": 5,
            }
        ],
    )

    assert len(first) == 1
    assert len(second) == 1
    payload = cache_repo.load_book_cache(str(pdf_path))
    assert len(payload["question_candidates"]) == 1
    assert payload["question_candidates"][0]["hit_count"] == 2
    assert payload["question_candidates"][0]["confidence"] == 0.81
    assert payload["question_candidates"][0]["answer_hint"] == "为了先稳定表示，再进入后续推理步骤。"


def test_load_book_cache_backfills_missing_question_candidates(isolated_library_home, tmp_path):
    repository = LibraryRepository()
    pdf_path = tmp_path / "legacy_questions.pdf"
    _create_dummy_pdf(pdf_path)
    repository.upsert_book(str(pdf_path))

    cache_repo = ReferenceCacheRepository(repository)
    cache_path = cache_repo.get_book_cache_path(str(pdf_path))
    assert cache_path is not None

    Path(cache_path).write_text(
        json.dumps(
            {
                "book_id": repository.filepath_to_book_id(str(pdf_path)),
                "filepath": str(pdf_path),
                "updated_at": 0.0,
                "chat_session": {"messages": [], "display_messages": []},
                "notes": [],
                "terms": [],
                "book_skills": [],
                "knowledge_tree": {},
                "knowledge_root": {},
                "knowledge_meta": {},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    payload = cache_repo.load_book_cache(str(pdf_path))
    assert payload.get("question_candidates") == []
