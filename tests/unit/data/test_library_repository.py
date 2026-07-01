import pytest
import json
import shutil

from slicead.data import library_repository as repository_module
from slicead.domain.models import Bookmark, LlmSettings, OcrSettings, StructureStatus, StyleSettings, SyncAccountSettings


@pytest.fixture
def repo(isolated_library_home):
    return repository_module.LibraryRepository(app_name="slicead_reader_test")


def test_resolve_book_key_handles_normalized_path(repo, pdf_factory):
    file_path = pdf_factory("Books/CaseDemo.pdf", ["demo text"])

    repo.upsert_book(str(file_path), structure_status=StructureStatus.TEXT_ONLY)

    # Use mixed separators to verify normalized matching.
    query = str(file_path).replace("\\", "/")
    resolved = repo._resolve_book_key(query)
    assert resolved == str(file_path)


def test_save_toc_page_range_creates_book_when_missing(repo, pdf_factory):
    file_path = pdf_factory("missing-meta.pdf", [""])

    repo.save_toc_page_range(str(file_path), "3-15")

    book = repo.get_book(str(file_path))
    assert book is not None
    assert repo.get_toc_page_range(str(file_path)) == "3-15"


def test_update_book_path_moves_bookmarks_and_collection_refs(repo, pdf_factory):
    old_path = pdf_factory("old.pdf", ["old"])
    new_path = pdf_factory("renamed.pdf", ["new"])

    repo.upsert_book(str(old_path), last_page=8, structure_status=StructureStatus.TEXT_ONLY)
    repo.add_bookmark(str(old_path), 3, "P3")
    assert repo.create_collection("My Collection")
    target_collection = next(c for c in repo.get_collections() if c.name == "My Collection")
    repo.move_book_to_collection(str(old_path), target_collection.id)

    repo.update_book_path(str(old_path), str(new_path))

    assert repo.get_book(str(old_path)) is None
    moved = repo.get_book(str(new_path))
    assert moved is not None
    assert moved.last_page == 8

    bookmarks = repo.get_bookmarks(str(new_path))
    assert len(bookmarks) == 1
    assert bookmarks[0].page == 3

    refreshed_collection = repo.get_collection_by_id(target_collection.id)
    assert refreshed_collection is not None
    assert str(new_path) in refreshed_collection.book_paths
    assert str(old_path) not in refreshed_collection.book_paths


def test_migrate_book_path_for_import_moves_broken_record(repo, pdf_factory):
    old_path = pdf_factory("folder_a/the_book.pdf", ["same-content"])
    new_path = pdf_factory("folder_b/the_book.pdf", ["same-content"])

    repo.upsert_book(str(old_path), last_page=12, structure_status=StructureStatus.TEXT_ONLY)
    repo.add_bookmark(str(old_path), 5, "P5")

    # Simulate local move: old file gone, new file exists.
    old_path.unlink()

    migrated = repo.migrate_book_path_for_import(str(new_path), save_immediately=False)
    assert migrated is True

    assert repo.get_book(str(old_path)) is None
    moved = repo.get_book(str(new_path))
    assert moved is not None
    assert moved.last_page == 12
    assert len(repo.get_bookmarks(str(new_path))) == 1


def test_epub_book_metadata_round_trips_document_format_and_location(repo, tmp_path):
    epub_path = tmp_path / "demo.epub"
    epub_path.write_bytes(b"epub-placeholder")

    repo.upsert_book(str(epub_path), document_format="epub", last_location="chapters/ch1.xhtml#intro@0.2500")

    reloaded = repository_module.LibraryRepository(app_name="slicead_reader_test")
    book = reloaded.get_book(str(epub_path))

    assert book is not None
    assert book.document_format == "epub"
    assert book.last_location == "chapters/ch1.xhtml#intro@0.2500"

    payload = reloaded.get_book_sync_payload(str(epub_path))
    assert payload["book.document_format"] == "epub"
    assert payload["book.last_location"] == "chapters/ch1.xhtml#intro@0.2500"


def test_legacy_book_metadata_defaults_to_pdf(repo, tmp_path):
    pdf_path = tmp_path / "legacy.pdf"
    pdf_path.write_bytes(b"%PDF-placeholder")
    repo._deserialize(
        {
            "book_metadata": {
                str(pdf_path): {
                    "book_id": "legacy-book",
                    "last_page": 3,
                    "zoom_factor": 1.0,
                    "structure_status": "none",
                }
            }
        }
    )

    book = repo.get_book(str(pdf_path))

    assert book is not None
    assert book.document_format == "pdf"
    assert book.last_location == ""


def test_migrate_book_path_for_import_uses_sample_fingerprint_for_cross_disk_like_move(repo, pdf_factory):
    old_path = pdf_factory("disk_a/original_name.pdf", ["same-content"])
    new_path = old_path.parent.parent / "disk_b" / "renamed_on_new_disk.pdf"
    new_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(old_path, new_path)

    repo.upsert_book(str(old_path), last_page=9, structure_status=StructureStatus.TEXT_ONLY)
    repo.add_bookmark(str(old_path), 2, "P2")

    old_book = repo.get_book(str(old_path))
    assert old_book is not None
    assert old_book.file_sample_fingerprint

    # Simulate cross-disk migration: inode-based matching is unavailable and the filename changed.
    old_book.file_inode = 0
    old_path.unlink()

    migrated = repo.migrate_book_path_for_import(str(new_path), save_immediately=False)
    assert migrated is True

    assert repo.get_book(str(old_path)) is None
    moved = repo.get_book(str(new_path))
    assert moved is not None
    assert moved.last_page == 9
    assert moved.file_sample_fingerprint == old_book.file_sample_fingerprint
    assert len(repo.get_bookmarks(str(new_path))) == 1


def test_book_related_book_ids_migrate_with_default_empty(isolated_library_home, pdf_factory):
    library_dir = isolated_library_home / ".slicead_reader_test"
    library_dir.mkdir(parents=True, exist_ok=True)
    data_file = library_dir / "library.json"
    pdf_path = pdf_factory("related_default.pdf", ["same-content"])
    data = {
        "version": "2.5",
        "settings": {
            "ocr": {"mode": "cpu", "quality": "balanced"},
            "llm": {"provider": "copilot", "model": "gpt-4o-mini"},
            "style": {},
        },
        "collections": [],
        "book_metadata": {
            str(pdf_path): {
                "book_id": "book-1",
                "last_page": 3,
                "zoom_factor": 1.0,
                "structure_status": "text_only",
            }
        },
        "bookmarks": {},
    }
    data_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    reloaded = repository_module.LibraryRepository(app_name="slicead_reader_test")
    book = reloaded.get_book(str(pdf_path))

    assert book is not None
    assert book.related_book_ids == []


def test_book_related_book_ids_persist(repo, pdf_factory):
    first_path = pdf_factory("related_main.pdf", ["main"])
    second_path = pdf_factory("related_other_a.pdf", ["other-a"])
    third_path = pdf_factory("related_other_b.pdf", ["other-b"])

    repo.upsert_book(str(first_path), structure_status=StructureStatus.TEXT_ONLY)
    repo.upsert_book(str(second_path), structure_status=StructureStatus.TEXT_ONLY)
    repo.upsert_book(str(third_path), structure_status=StructureStatus.TEXT_ONLY)

    main_book = repo.get_book(str(first_path))
    second_book = repo.get_book(str(second_path))
    third_book = repo.get_book(str(third_path))
    assert main_book is not None
    assert second_book is not None
    assert third_book is not None

    ok = repo.update_book_related_books(
        str(first_path),
        [second_book.book_id, third_book.book_id, second_book.book_id, main_book.book_id, ""],
    )

    assert ok is True

    reloaded = repository_module.LibraryRepository(app_name="slicead_reader_test")
    persisted = reloaded.get_book(str(first_path))

    assert persisted is not None
    assert persisted.related_book_ids == [second_book.book_id, third_book.book_id]


def test_ocr_settings_no_longer_persist_auto_deskew(repo):
    repo.save_ocr_settings(OcrSettings(mode="cpu", quality="accuracy"))

    reloaded = repository_module.LibraryRepository(app_name="slicead_reader_test")
    settings = reloaded.get_ocr_settings()
    payload = reloaded.get_settings_sync_payload()

    assert settings.mode == "cpu"
    assert settings.quality == "accuracy"
    assert not hasattr(settings, "auto_deskew")
    assert "auto_deskew" not in payload["settings.ocr"]


def test_apply_remote_ocr_settings_ignores_legacy_auto_deskew(repo):
    repo.save_ocr_settings(OcrSettings(mode="gpu", quality="balanced"))

    repo.apply_remote_settings_fields(
        {
            "settings.ocr": {
                "mode": "cpu",
                "quality": "ultra",
                "auto_deskew": True,
            }
        }
    )

    updated = repo.get_ocr_settings()
    assert updated.mode == "cpu"
    assert updated.quality == "ultra"
    assert not hasattr(updated, "auto_deskew")


def test_apply_remote_book_fields_updates_related_book_ids(repo, pdf_factory):
    first_path = pdf_factory("related_remote_main.pdf", ["main"])
    second_path = pdf_factory("related_remote_other_a.pdf", ["other-a"])
    third_path = pdf_factory("related_remote_other_b.pdf", ["other-b"])

    repo.upsert_book(str(first_path), structure_status=StructureStatus.TEXT_ONLY)
    repo.upsert_book(str(second_path), structure_status=StructureStatus.TEXT_ONLY)
    repo.upsert_book(str(third_path), structure_status=StructureStatus.TEXT_ONLY)

    main_book = repo.get_book(str(first_path))
    second_book = repo.get_book(str(second_path))
    third_book = repo.get_book(str(third_path))
    assert main_book is not None
    assert second_book is not None
    assert third_book is not None

    repo.apply_remote_book_fields(
        str(first_path),
        {
            "book.related_book_ids": [third_book.book_id, second_book.book_id, third_book.book_id, main_book.book_id],
        },
    )

    updated = repo.get_book(str(first_path))
    assert updated is not None
    assert updated.related_book_ids == [third_book.book_id, second_book.book_id]


def test_remove_book_cleans_related_book_ids(repo, pdf_factory):
    first_path = pdf_factory("related_remove_main.pdf", ["main"])
    second_path = pdf_factory("related_remove_other_a.pdf", ["other-a"])
    third_path = pdf_factory("related_remove_other_b.pdf", ["other-b"])

    repo.upsert_book(str(first_path), structure_status=StructureStatus.TEXT_ONLY)
    repo.upsert_book(str(second_path), structure_status=StructureStatus.TEXT_ONLY)
    repo.upsert_book(str(third_path), structure_status=StructureStatus.TEXT_ONLY)

    second_book = repo.get_book(str(second_path))
    third_book = repo.get_book(str(third_path))
    assert second_book is not None
    assert third_book is not None

    repo.update_book_related_books(str(first_path), [second_book.book_id, third_book.book_id])
    repo.remove_book(str(second_path))

    updated = repo.get_book(str(first_path))
    assert updated is not None
    assert updated.related_book_ids == [third_book.book_id]


def test_style_focus_line_color_fields_migrate_with_defaults(isolated_library_home):
    library_dir = isolated_library_home / ".slicead_reader_test"
    library_dir.mkdir(parents=True, exist_ok=True)
    data_file = library_dir / "library.json"
    data = {
        "version": "2.5",
        "settings": {
            "ocr": {"mode": "cpu", "quality": "balanced"},
            "llm": {"provider": "copilot", "model": "gpt-4o-mini"},
            "style": {
                "theme_preset": "default",
                "primary_color": "#4f86f7",
                "secondary_color": "#202225",
                "background_color": "#181a1d",
                "text_color": "#d1d5db"
            },
        },
        "collections": [],
        "book_metadata": {},
        "bookmarks": {},
    }
    data_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    repo = repository_module.LibraryRepository(app_name="slicead_reader_test")
    style = repo.get_style_settings()
    assert style.allow_wheel_adjust_parameters is False
    assert style.focus_line_custom_colors_enabled is False
    assert style.focus_line_current_line_color == "#4f86f7"
    assert style.focus_line_other_line_color == "#9fbcfb"
    assert style.focus_line_non_current_max_lines == 3
    assert style.focus_line_scroll_ahead_lines == 3
    assert style.ai_chat_presentation == "sidebar"
    assert style.ai_chat_dialog_geometry == {}
    assert style.ai_chat_sidebar_width == 420
    assert style.ai_chat_settings_panel_open is False


def test_style_allow_wheel_adjust_parameters_persists(repo):
    style = repo.get_style_settings()
    style.allow_wheel_adjust_parameters = True
    repo.save_style_settings(style)

    reloaded = repository_module.LibraryRepository(app_name="slicead_reader_test")
    persisted = reloaded.get_style_settings()
    assert isinstance(persisted, StyleSettings)
    assert persisted.allow_wheel_adjust_parameters is True


def test_ai_chat_style_fields_persist(repo):
    style = repo.get_style_settings()
    style.ai_chat_presentation = "sidebar"
    style.ai_chat_dialog_geometry = {"x": 10, "y": 20, "width": 900, "height": 600}
    style.ai_chat_sidebar_width = 512
    style.ai_chat_settings_panel_open = True
    repo.save_style_settings(style)

    reloaded = repository_module.LibraryRepository(app_name="slicead_reader_test")
    persisted = reloaded.get_style_settings()
    assert persisted.ai_chat_presentation == "sidebar"
    assert persisted.ai_chat_dialog_geometry == {"x": 10, "y": 20, "width": 900, "height": 600}
    assert persisted.ai_chat_sidebar_width == 512
    assert persisted.ai_chat_settings_panel_open is True


def test_llm_conversation_mode_fields_migrate_with_defaults(isolated_library_home):
    library_dir = isolated_library_home / ".slicead_reader_test"
    library_dir.mkdir(parents=True, exist_ok=True)
    data_file = library_dir / "library.json"
    data = {
        "version": "2.5",
        "settings": {
            "ocr": {"mode": "cpu", "quality": "balanced"},
            "llm": {"provider": "copilot", "model": "gpt-4o-mini"},
            "style": {},
        },
        "collections": [],
        "book_metadata": {},
        "bookmarks": {},
    }
    data_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    repo = repository_module.LibraryRepository(app_name="slicead_reader_test")
    settings = repo.get_llm_settings()
    assert settings.conversation_default_mode == "default"
    assert settings.socratic_max_hint_rounds == 2
    assert settings.socratic_allow_direct_explain_on_request is True
    assert settings.review_results_csv_path == ""


def test_llm_tool_capability_mode_migrates_legacy_values(isolated_library_home):
    for legacy, expected in (("auto", "manual"), ("safe", "readonly"), ("full", "full")):
        app_name = f"slicead_reader_tool_mode_{legacy}"
        library_dir = isolated_library_home / f".{app_name}"
        library_dir.mkdir(parents=True, exist_ok=True)
        data_file = library_dir / "library.json"
        data = {
            "version": "2.5",
            "settings": {
                "ocr": {"mode": "cpu", "quality": "balanced"},
                "llm": {"provider": "copilot", "model": "gpt-4o-mini", "tool_capability_mode": legacy},
                "style": {},
            },
            "collections": [],
            "book_metadata": {},
            "bookmarks": {},
        }
        data_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        repo = repository_module.LibraryRepository(app_name=app_name)

        assert repo.get_llm_settings().tool_capability_mode == expected


def test_save_llm_settings_normalizes_tool_capability_mode(repo):
    llm = repo.get_llm_settings()
    llm.tool_capability_mode = "safe"

    repo.save_llm_settings(llm)

    assert repo.get_llm_settings().tool_capability_mode == "readonly"


def test_llm_conversation_mode_fields_persist(repo):
    llm = repo.get_llm_settings()
    llm.conversation_default_mode = "socratic"
    llm.socratic_max_hint_rounds = 3
    llm.socratic_allow_direct_explain_on_request = False
    llm.review_results_csv_path = "D:/reviews/results.csv"
    repo.save_llm_settings(llm)

    reloaded = repository_module.LibraryRepository(app_name="slicead_reader_test")
    persisted = reloaded.get_llm_settings()
    assert persisted.conversation_default_mode == "socratic"
    assert persisted.socratic_max_hint_rounds == 3
    assert persisted.socratic_allow_direct_explain_on_request is False
    assert persisted.review_results_csv_path == "D:/reviews/results.csv"


def test_sync_state_persists_for_book_and_settings(repo, pdf_factory):
    file_path = pdf_factory("sync_state.pdf", ["sync"])

    repo.upsert_book(str(file_path), last_page=3)
    repo.register_settings_pending_change(["settings.style"])

    reloaded = repository_module.LibraryRepository(app_name="slicead_reader_test")
    book_state = reloaded.get_sync_state(str(file_path))
    settings_state = reloaded.get_settings_sync_state()

    assert book_state is not None
    assert "book.last_page" in book_state.pending_fields
    assert "settings.style" in settings_state.pending_fields


def test_sync_account_settings_persist(repo):
    repo.save_sync_account_settings(
        SyncAccountSettings(
            username="alice",
            session_token="token-123",
            server_url="http://127.0.0.1:5000",
            last_login_at=123.0,
        )
    )

    reloaded = repository_module.LibraryRepository(app_name="slicead_reader_test")
    settings = reloaded.get_sync_account_settings()

    assert settings.username == "alice"
    assert settings.session_token == "token-123"
    assert settings.server_url == "http://127.0.0.1:5000"
    assert settings.last_login_at == 123.0


def test_sync_account_settings_default_when_missing(isolated_library_home):
    library_dir = isolated_library_home / ".slicead_reader_test"
    library_dir.mkdir(parents=True, exist_ok=True)
    data_file = library_dir / "library.json"
    data = {
        "version": "2.5",
        "settings": {
            "ocr": {"mode": "cpu", "quality": "balanced"},
            "llm": {"provider": "copilot", "model": "gpt-4o-mini"},
            "style": {},
        },
        "collections": [],
        "book_metadata": {},
        "bookmarks": {},
    }
    data_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    reloaded = repository_module.LibraryRepository(app_name="slicead_reader_test")
    settings = reloaded.get_sync_account_settings()

    assert settings.username == ""
    assert settings.session_token == ""
    assert settings.server_url == ""
    assert settings.last_login_at == 0.0


def test_profile_isolation_switches_local_dataset(isolated_library_home, pdf_factory):
    guest_pdf = pdf_factory("guest_profile_book.pdf", ["guest"])
    alice_pdf = pdf_factory("alice_profile_book.pdf", ["alice"])

    repo = repository_module.LibraryRepository(
        app_name="slicead_reader",
        profile_id="__guest__",
        enable_profile_isolation=True,
    )
    repo.upsert_book(str(guest_pdf), last_page=7)

    switched = repo.switch_profile("alice")
    assert switched is True
    assert repo.get_profile_id() == "alice"
    assert repo.get_book(str(guest_pdf)) is None

    repo.upsert_book(str(alice_pdf), last_page=9)
    repo.switch_profile("__guest__")

    assert repo.get_profile_id() == "__guest__"
    assert repo.get_book(str(guest_pdf)) is not None
    assert repo.get_book(str(alice_pdf)) is None


def test_profile_isolation_persists_last_active_profile(isolated_library_home):
    repo = repository_module.LibraryRepository(
        app_name="slicead_reader",
        profile_id="__guest__",
        enable_profile_isolation=True,
    )
    repo.switch_profile("alice")

    reloaded = repository_module.LibraryRepository(
        app_name="slicead_reader",
        enable_profile_isolation=True,
    )
    assert reloaded.get_profile_id() == "alice"


def test_get_local_data_summary_counts_books_collections_and_bookmarks(repo, pdf_factory):
    file_path = pdf_factory("summary_book.pdf", ["summary"])
    path = str(file_path)
    repo.upsert_book(path, last_page=1)
    repo.add_bookmark(path, 3, "P3")
    assert repo.create_collection("Summary Collection") is True
    collection = next((c for c in repo.get_collections() if c.name == "Summary Collection"), None)
    assert collection is not None
    repo.move_book_to_collection(path, collection.id)

    summary = repo.get_local_data_summary()
    assert summary["has_data"] is True
    assert int(summary["books_count"]) >= 1
    assert int(summary["bookmarks_count"]) >= 1
    assert int(summary["user_collections_count"]) >= 1


def test_book_sync_payload_includes_unified_reading_position(repo, pdf_factory):
    file_path = pdf_factory("position_sync.pdf", ["summary"])
    path = str(file_path)
    repo.upsert_book(path, last_page=7, document_format="pdf")

    payload = repo.get_book_sync_payload(path)
    state = repo.get_sync_state(path)

    assert payload["book.reading_position"] == {
        "document_format": "pdf",
        "display_page": 7,
        "page_index": 6,
        "page_label": "第 7 页",
        "location": "",
    }
    assert "book.reading_position" in state.pending_fields


def test_apply_remote_reading_position_updates_legacy_fields(repo, pdf_factory):
    file_path = pdf_factory("remote_position.pdf", ["summary"])
    path = str(file_path)
    repo.upsert_book(path, last_page=1, document_format="pdf")

    repo.apply_remote_book_fields(
        path,
        {
            "book.reading_position": {
                "document_format": "epub",
                "display_page": 9,
                "location": "chapter-9.xhtml#p1",
            }
        },
        mark_merged=False,
    )
    book = repo.get_book(path)

    assert book.document_format == "epub"
    assert book.last_page == 9
    assert book.last_location == "chapter-9.xhtml#p1"


def test_global_skill_candidates_promote_and_persist(repo):
    promoted_once = repo.upsert_global_skill_candidates(
        [
            {
                "summary": "回答先给结论，再补充细节。",
                "kind": "style",
                "confidence": 0.72,
                "evidence": "用户要求先说结论",
            }
        ]
    )

    assert promoted_once == []
    assert repo.get_active_global_skills() == []

    promoted_twice = repo.upsert_global_skill_candidates(
        [
            {
                "summary": "回答先给结论，再补充细节。",
                "kind": "style",
                "confidence": 0.81,
                "evidence": "用户再次强调直接给结论",
            }
        ]
    )

    active_skills = repo.get_active_global_skills()
    assert len(active_skills) == 1
    assert active_skills[0]["summary"] == "回答先给结论，再补充细节。"
    assert active_skills[0]["status"] == "active"
    assert active_skills[0]["hit_count"] >= 2
    assert active_skills[0]["call_count"] == 0
    assert promoted_twice[0]["summary"] == "回答先给结论，再补充细节。"

    reloaded = repository_module.LibraryRepository(app_name="slicead_reader_test")
    reloaded_active = reloaded.get_active_global_skills()
    assert len(reloaded_active) == 1
    assert reloaded_active[0]["summary"] == "回答先给结论，再补充细节。"

def test_record_global_skill_use_increments_call_count(repo):
    saved = repo.save_global_skill(
        {
            "summary": "Prefer concise answers in tests.",
            "kind": "style",
        }
    )

    assert saved["call_count"] == 0

    repo.record_global_skill_use([saved["id"]])
    repo.record_global_skill_use([saved["id"]])

    active = repo.get_active_global_skills()
    assert active[0]["id"] == saved["id"]
    assert active[0]["call_count"] == 2

    reloaded = repository_module.LibraryRepository(app_name="slicead_reader_test")
    reloaded_active = reloaded.get_active_global_skills()
    assert reloaded_active[0]["id"] == saved["id"]
    assert reloaded_active[0]["call_count"] == 2


def test_manual_global_skill_crud(repo):
    saved = repo.save_global_skill(
        {
            "summary": "跨书回答时先给结论，再给关键依据。",
            "kind": "style",
        }
    )

    assert saved["scope"] == "global"
    assert saved["status"] == "active"
    assert saved["confidence"] == 1.0
    assert saved["evidence"] == "手动写入"
    assert saved["source"] == "manual"
    assert saved["priority"] == 50
    assert saved["tags"] == []
    assert saved["applies_to"] == {}
    assert repo.get_active_global_skills()[0]["summary"] == "跨书回答时先给结论，再给关键依据。"

    updated = repo.save_global_skill(
        {
            "id": saved["id"],
            "summary": "跨书回答时先给结论，再给一个最小例子。",
            "kind": "workflow",
            "status": "disabled",
            "evidence": "手动调整",
        }
    )

    assert updated["id"] == saved["id"]
    assert updated["status"] == "disabled"
    assert updated["source"] == "manual"
    assert repo.get_active_global_skills() == []

    assert repo.set_global_skill_status(saved["id"], "active") is True
    assert repo.get_active_global_skills()[0]["summary"] == "跨书回答时先给结论，再给一个最小例子。"

    assert repo.delete_global_skill(saved["id"]) is True
    assert repo.get_global_skill_memory()["skills"] == []


def test_replace_bookmarks_normalizes_duplicates_and_marks_pending(repo, pdf_factory):
    file_path = pdf_factory("replace_bookmarks.pdf", ["bm"])
    path = str(file_path)
    repo.upsert_book(path, last_page=1)

    repo.replace_bookmarks(
        path,
        [
            Bookmark(page=2, title="A", pinned=False),
            Bookmark(page=2, title="B", pinned=True),
            Bookmark(page=5, title="", pinned=True),
        ],
    )

    bookmarks = repo.get_bookmarks(path)
    assert len(bookmarks) == 2
    assert bookmarks[0].page == 5
    assert bookmarks[0].pinned is True
    assert bookmarks[0].title == "第 5 页"

    state = repo.get_sync_state(path)
    assert state is not None
    assert "book.bookmarks" in state.pending_fields


def test_llm_sync_payload_excludes_sensitive_credentials(repo):
    repo.save_llm_settings(
        LlmSettings(
            provider="copilot",
            model="gpt-4o",
            api_key="secret-api-key",
            api_base_url="https://example.com/v1",
            ollama_model="qwen3",
            copilot_token="secret-copilot-token",
            byok_enabled=True,
            byok_api_key="secret-byok-key",
            byok_base_url="https://byok.example.com/v1",
            byok_model="gpt-4.1-mini",
        )
    )

    payload = repo.get_settings_sync_payload()
    llm_payload = payload.get("settings.llm", {})

    assert isinstance(llm_payload, dict)
    assert llm_payload.get("provider") == "copilot"
    assert llm_payload.get("model") == "gpt-4o"
    assert llm_payload.get("api_base_url") == "https://example.com/v1"
    assert llm_payload.get("byok_enabled") is True
    assert "api_key" not in llm_payload
    assert "copilot_token" not in llm_payload
    assert "byok_api_key" not in llm_payload


def test_apply_remote_llm_sync_payload_does_not_override_local_credentials(repo):
    repo.save_llm_settings(
        LlmSettings(
            provider="copilot",
            model="gpt-4o-mini",
            api_key="local-api-key",
            copilot_token="local-copilot-token",
            byok_enabled=False,
            byok_api_key="local-byok-key",
            byok_model="local-model",
            byok_base_url="https://local-byok.example.com/v1",
        )
    )

    repo.apply_remote_settings_fields(
        {
            "settings.llm": {
                "provider": "copilot",
                "model": "gpt-4.1",
                "api_base_url": "https://remote.example.com/v1",
                "api_key": "remote-should-not-apply",
                "copilot_token": "remote-token-should-not-apply",
                "byok_enabled": True,
                "byok_api_key": "remote-byok-key-should-not-apply",
                "byok_model": "remote-byok-model",
                "byok_base_url": "https://remote-byok.example.com/v1",
            }
        }
    )

    updated = repo.get_llm_settings()
    assert updated.model == "gpt-4.1"
    assert updated.api_base_url == "https://remote.example.com/v1"
    assert updated.byok_enabled is True
    assert updated.byok_model == "remote-byok-model"
    assert updated.byok_base_url == "https://remote-byok.example.com/v1"

    # 敏感字段必须保留本地值，禁止远端覆盖。
    assert updated.api_key == "local-api-key"
    assert updated.copilot_token == "local-copilot-token"
    assert updated.byok_api_key == "local-byok-key"


def test_sync_states_are_persisted_with_book_id_key(repo, pdf_factory):
    file_path = pdf_factory("sync_book_id_key.pdf", ["sync"]) 
    path = str(file_path)

    repo.upsert_book(path, last_page=4)
    book = repo.get_book(path)
    assert book is not None

    repo.save()
    with open(repo.data_file, "r", encoding="utf-8") as f:
        payload = json.load(f)
    sync_states = payload.get("sync_states", {})

    assert book.book_id in sync_states
    assert path not in sync_states


def test_get_sync_state_handles_normalized_path_key(repo, pdf_factory):
    file_path = pdf_factory("sync_norm.pdf", ["sync"])
    repo.upsert_book(str(file_path), zoom_factor=1.25)

    query = str(file_path).replace("\\", "/")
    state = repo.get_sync_state(query)
    assert state is not None
    assert "book.zoom_factor" in state.pending_fields


def test_mark_sync_merged_clears_pending_fields(repo, pdf_factory):
    file_path = pdf_factory("sync_merge.pdf", ["sync"])
    repo.upsert_book(str(file_path), last_page=9, zoom_factor=1.4)

    key = repo._resolve_book_key(str(file_path))
    assert key is not None

    repo.mark_sync_conflict(key, ["book.zoom_factor"], remote_updated_at=1.0, remote_version=3)
    repo.mark_sync_merged(key, remote_version=4, merged_fields=["book.last_page"])
    repo.save()

    state = repo.get_sync_state(str(file_path))
    assert state is not None
    assert "book.last_page" not in state.pending_fields
    assert "book.zoom_factor" in state.conflict_fields


def test_mark_all_sync_pending_marks_books_and_settings(repo, pdf_factory):
    file_path = pdf_factory("sync_full_upload.pdf", ["sync"])
    path = str(file_path)

    repo.upsert_book(path, last_page=2)
    repo.mark_sync_merged(path, remote_version=1)

    marked = repo.mark_all_sync_pending(include_settings=True)
    state = repo.get_sync_state(path)
    settings_state = repo.get_settings_sync_state()

    assert marked >= 1
    assert state is not None
    assert "book.last_page" in state.pending_fields
    assert "book.zoom_factor" in state.pending_fields
    assert "settings.view" in settings_state.pending_fields
    assert "settings.general" in settings_state.pending_fields
    assert "settings.ocr" in settings_state.pending_fields
    assert "settings.llm" in settings_state.pending_fields
    assert "settings.style" in settings_state.pending_fields
    assert "settings.shortcuts" in settings_state.pending_fields


def test_get_settings_sync_payload_contains_all_settings_tabs(repo):
    style = repo.get_style_settings()
    style.auto_sync_enabled = True
    repo.save_style_settings(style)

    payload = repo.get_settings_sync_payload()

    assert "settings.view" in payload
    assert "settings.general" in payload
    assert "settings.ocr" in payload
    assert "settings.llm" in payload
    assert "settings.style" in payload
    assert "settings.shortcuts" in payload
    assert "auto_sync_enabled" not in payload["settings.general"]


def test_apply_remote_settings_does_not_override_local_auto_sync(repo):
    style = repo.get_style_settings()
    style.auto_sync_enabled = True
    repo.save_style_settings(style)

    repo.apply_remote_settings_fields({"settings.general": {"auto_sync_enabled": False, "sort_by": "open_count"}})

    updated = repo.get_style_settings()
    assert updated.auto_sync_enabled is True
    assert updated.sort_by == "open_count"


def test_requeue_conflict_fields_moves_to_pending(repo, pdf_factory):
    file_path = pdf_factory("sync_conflict_requeue.pdf", ["sync"])
    path = str(file_path)

    repo.upsert_book(path, last_page=9)
    repo.mark_sync_merged(path, remote_version=1)
    repo.mark_sync_conflict(
        path,
        ["book.last_page"],
        remote_updated_at=2.0,
        remote_version=2,
        conflict_reasons={"book.last_page": "字段值不一致"},
    )

    moved = repo.requeue_conflict_fields(path, ["book.last_page"])
    state = repo.get_sync_state(path)

    assert moved == 1
    assert state is not None
    assert "book.last_page" in state.pending_fields
    assert "book.last_page" not in state.conflict_fields
    assert "book.last_page" not in state.conflict_reasons


def test_import_book_auto_binds_missing_remote_placeholder(repo, pdf_factory):
    remote_book_id = "remote-book-001"
    repo.upsert_missing_book_sync_entry(
        remote_book_id,
        {
            "book.book_id": remote_book_id,
            "book.filename": "bind_target.pdf",
            "book.filepath": "",
            "book.last_page": 22,
            "book.zoom_factor": 1.3,
            "book.bookmarks": [
                {"page": 3, "title": "重点", "pinned": True},
            ],
        },
    )

    file_path = pdf_factory("bind_target.pdf", ["sync"])
    path = str(file_path)
    repo.upsert_book(path, last_page=0)

    bound = repo.get_book(path)
    assert bound is not None
    assert bound.book_id == remote_book_id
    assert bound.last_page == 22
    bookmarks = repo.get_bookmarks(path)
    assert len(bookmarks) == 1
    assert bookmarks[0].page == 3
    assert repo.get_missing_book_sync_entry(remote_book_id) is None


def test_apply_remote_collections_keeps_missing_book_marker(repo):
    remote_book_id = "remote-missing-collection-001"
    repo.upsert_missing_book_sync_entry(
        remote_book_id,
        {
            "book.book_id": remote_book_id,
            "book.filename": "missing-in-collection.pdf",
            "book.filepath": "",
        },
    )

    repo.apply_remote_collections_fields(
        {
            "collections.items": [
                {
                    "id": "default",
                    "name": "所有书籍",
                    "type": "system_folder",
                    "book_ids": [remote_book_id],
                },
                {
                    "id": "c-1",
                    "name": "专题一",
                    "type": "user_folder",
                    "book_ids": [remote_book_id],
                },
            ]
        }
    )

    restored = repo.get_collection_by_id("c-1")
    assert restored is not None
    assert "__missing_sync__:remote-missing-collection-001" in restored.book_paths


def test_import_book_replaces_collection_missing_marker(repo, pdf_factory):
    remote_book_id = "remote-missing-collection-002"
    repo.upsert_missing_book_sync_entry(
        remote_book_id,
        {
            "book.book_id": remote_book_id,
            "book.filename": "bind-from-collection.pdf",
            "book.filepath": "",
            "book.last_page": 18,
        },
    )

    repo.apply_remote_collections_fields(
        {
            "collections.items": [
                {
                    "id": "default",
                    "name": "所有书籍",
                    "type": "system_folder",
                    "book_ids": [remote_book_id],
                },
                {
                    "id": "c-2",
                    "name": "专题二",
                    "type": "user_folder",
                    "book_ids": [remote_book_id],
                },
            ]
        }
    )

    file_path = pdf_factory("bind-from-collection.pdf", ["sync"])
    path = str(file_path)
    repo.upsert_book(path, last_page=0)

    restored = repo.get_collection_by_id("c-2")
    assert restored is not None
    assert path in restored.book_paths
    assert "__missing_sync__:remote-missing-collection-002" not in restored.book_paths

    payload = repo.get_collections_sync_payload()
    items = payload.get("collections.items", [])
    c2_payload = next((item for item in items if item.get("id") == "c-2"), None)
    assert c2_payload is not None
    assert remote_book_id in c2_payload.get("book_ids", [])


def test_bind_missing_entry_to_existing_local_book_by_filename(repo, pdf_factory):
    file_path = pdf_factory("already_local_before_sync.pdf", ["sync"])
    path = str(file_path)
    repo.upsert_book(path, last_page=0)

    remote_book_id = "remote-existing-local-001"
    repo.upsert_missing_book_sync_entry(
        remote_book_id,
        {
            "book.book_id": remote_book_id,
            "book.filename": "already_local_before_sync.pdf",
            "book.filepath": "",
            "book.last_page": 33,
            "book.bookmarks": [{"page": 7, "title": "同步书签", "pinned": False}],
        },
    )

    bound_count = repo.bind_missing_book_sync_entries()
    assert bound_count == 1

    book = repo.get_book(path)
    assert book is not None
    assert book.book_id == remote_book_id
    assert book.last_page == 33
    assert repo.get_missing_book_sync_entry(remote_book_id) is None


def test_missing_sync_entry_uses_title_as_filename_fallback(repo):
    remote_book_id = "remote-book-title-only"
    repo.upsert_missing_book_sync_entry(
        remote_book_id,
        {
            "book.book_id": remote_book_id,
            "book.title": "云端书名示例",
            "book.filepath": "",
            "book.last_page": 5,
        },
    )

    payload = repo.get_missing_book_sync_entry(remote_book_id)
    assert payload is not None
    assert payload.get("book.filename") == "云端书名示例"


def test_apply_remote_settings_style_color_patch_sets_custom_preset(repo):
    style = repo.get_style_settings()
    style.theme_preset = "default"
    style.primary_color = "#4f86f7"
    repo.save_style_settings(style)

    repo.apply_remote_settings_fields(
        {
            "settings.style": {
                "primary_color": "#00aa55",
            }
        }
    )

    updated = repo.get_style_settings()
    assert updated.primary_color == "#00aa55"
    assert updated.theme_preset == "custom"


def test_book_id_is_generated_and_resolvable(repo, pdf_factory):
    file_path = pdf_factory("book_id_generated.pdf", ["demo"])

    repo.upsert_book(str(file_path), last_page=2)
    book = repo.get_book(str(file_path))

    assert book is not None
    assert isinstance(book.book_id, str)
    assert len(book.book_id) > 0
    assert repo.filepath_to_book_id(str(file_path)) == book.book_id
    assert repo.get_book_by_id(book.book_id) is not None


def test_deserialize_legacy_book_metadata_backfills_book_id(isolated_library_home):
    library_dir = isolated_library_home / ".slicead_reader_test"
    library_dir.mkdir(parents=True, exist_ok=True)
    data_file = library_dir / "library.json"
    legacy_path = "C:/legacy/no-book-id.pdf"

    data = {
        "version": "2.5",
        "settings": {
            "ocr": {"mode": "cpu", "quality": "balanced"},
            "llm": {"provider": "copilot", "model": "gpt-4o-mini"},
            "style": {},
        },
        "collections": [
            {"id": "default", "name": "所有书籍", "type": "system_folder", "children": [legacy_path]}
        ],
        "book_metadata": {
            legacy_path: {
                "last_page": 7,
                "zoom_factor": 1.0,
                "structure_status": "text_only",
                "created_at": 0.0,
                "last_accessed": 0.0,
                "interactions": {},
                "is_favorite": False,
                "file_inode": 0,
                "file_size": 0,
            }
        },
        "bookmarks": {},
        "sync_states": {},
    }
    data_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    reloaded = repository_module.LibraryRepository(app_name="slicead_reader_test")
    migrated = reloaded.get_book(legacy_path)

    assert migrated is not None
    assert isinstance(migrated.book_id, str)
    assert len(migrated.book_id) > 0
    assert reloaded.filepath_to_book_id(legacy_path) == migrated.book_id

    reloaded.save()
    persisted = json.loads(data_file.read_text(encoding="utf-8"))
    assert persisted.get("version") == "2.7"
    assert "book_id_to_filepath" in persisted
    assert persisted["book_id_to_filepath"].get(migrated.book_id) == legacy_path


def test_legacy_sync_state_key_is_migrated_once_and_marked(isolated_library_home):
    library_dir = isolated_library_home / ".slicead_reader_test"
    library_dir.mkdir(parents=True, exist_ok=True)
    data_file = library_dir / "library.json"
    legacy_path = "C:/legacy/sync-key.pdf"

    data = {
        "version": "2.5",
        "settings": {
            "ocr": {"mode": "cpu", "quality": "balanced"},
            "llm": {"provider": "copilot", "model": "gpt-4o-mini"},
            "style": {},
        },
        "collections": [
            {"id": "default", "name": "所有书籍", "type": "system_folder", "children": [legacy_path]}
        ],
        "book_metadata": {
            legacy_path: {
                "last_page": 5,
                "zoom_factor": 1.0,
                "structure_status": "text_only",
                "created_at": 0.0,
                "last_accessed": 0.0,
                "interactions": {},
                "is_favorite": False,
                "file_inode": 0,
                "file_size": 0,
            }
        },
        "bookmarks": {},
        "sync_states": {
            legacy_path: {
                "local_version": 3,
                "synced_version": 1,
                "merge_status": "pending",
                "pending_fields": ["book.last_page"],
                "conflict_fields": [],
                "last_local_updated_at": 2.0,
                "last_remote_updated_at": 1.0,
                "last_synced_at": 1.0,
            }
        },
    }
    data_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    repo = repository_module.LibraryRepository(app_name="slicead_reader_test")
    book = repo.get_book(legacy_path)
    assert book is not None

    state = repo.get_sync_state(legacy_path)
    assert state is not None
    assert "book.last_page" in state.pending_fields

    repo.save()
    persisted = json.loads(data_file.read_text(encoding="utf-8"))
    assert persisted.get("migrations", {}).get("sync_key_book_id_cleanup_done") is True
    assert book.book_id in persisted.get("sync_states", {})
    assert legacy_path not in persisted.get("sync_states", {})
