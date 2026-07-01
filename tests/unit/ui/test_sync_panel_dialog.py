from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QSize, Qt

from slicead.ui.sync_panel_dialog import SyncPanelDialog, _clamp_dialog_rect_to_available


def _touch(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.4\n")


def test_sync_panel_dialog_geometry_clamps_above_screen():
    rect = _clamp_dialog_rect_to_available(
        QSize(760, 560),
        QRect(0, 0, 1024, 768),
        QPoint(512, -120),
        margin=24,
    )

    assert rect.top() >= 24
    assert rect.left() >= 24
    assert rect.right() <= 1024 - 24
    assert rect.bottom() <= 768 - 24


def test_sync_panel_dialog_geometry_shrinks_to_available_area():
    rect = _clamp_dialog_rect_to_available(
        QSize(760, 560),
        QRect(0, 0, 500, 400),
        QPoint(250, 200),
        margin=24,
    )

    assert rect.width() <= 500 - 48
    assert rect.height() <= 400 - 48
    assert rect.top() >= 24
    assert rect.left() >= 24


def test_sync_panel_dialog_scan_classifies_missing_and_new(qapp, tmp_path):
    existing_pdf = tmp_path / "existing.pdf"
    missing_pdf = tmp_path / "missing_from_sync.pdf"
    new_pdf = tmp_path / "nested" / "fresh.pdf"
    non_pdf = tmp_path / "note.txt"

    _touch(existing_pdf)
    _touch(missing_pdf)
    _touch(new_pdf)
    non_pdf.write_text("ignore", encoding="utf-8")

    dialog = SyncPanelDialog(
        existing_book_paths=[str(existing_pdf)],
        missing_book_entries={
            "book-1": {"book.filename": "missing_from_sync.pdf"},
        },
    )

    dialog.edit_local_folder.setText(str(tmp_path))
    dialog._scan_local_folder()

    assert dialog.local_scan_total_files == 3
    assert dialog.local_scan_missing_files == [str(missing_pdf)]
    assert dialog.local_scan_new_files == [str(new_pdf)]


def test_sync_panel_dialog_build_local_import_payload(qapp, tmp_path):
    target_pdf = tmp_path / "resolve.pdf"
    vector_dir = tmp_path / "vectors" / "__guest__" / "book-2"
    _touch(target_pdf)
    vector_dir.mkdir(parents=True, exist_ok=True)
    (vector_dir / "chroma.sqlite3").write_bytes(b"")

    dialog = SyncPanelDialog(
        existing_book_paths=[],
        missing_book_entries={"book-2": {"book.filename": "resolve.pdf"}},
    )

    dialog.edit_local_folder.setText(str(tmp_path))
    dialog._scan_local_folder()
    payload = dialog.build_local_import_payload()

    assert payload["folder"] == str(tmp_path)
    assert payload["total"] == 1
    assert payload["missing_files"] == [str(target_pdf)]
    assert payload["new_files"] == []
    assert payload["vector_dirs"] == [str(vector_dir)]


def test_sync_panel_dialog_scan_treats_broken_local_same_name_as_missing(qapp, tmp_path):
    old_missing_path = tmp_path / "folder_a" / "moved.pdf"
    new_existing_path = tmp_path / "folder_b" / "moved.pdf"
    _touch(new_existing_path)

    dialog = SyncPanelDialog(
        existing_book_paths=[str(old_missing_path)],
        missing_book_entries={},
    )

    dialog.edit_local_folder.setText(str(tmp_path / "folder_b"))
    dialog._scan_local_folder()

    assert dialog.local_scan_total_files == 1
    assert dialog.local_scan_missing_files == [str(new_existing_path)]
    assert dialog.local_scan_new_files == []


def test_sync_panel_dialog_auto_sync_toggle_state(qapp):
    dialog = SyncPanelDialog(initial_auto_sync_enabled=True)
    emitted = []
    dialog.autoSyncToggled.connect(lambda enabled: emitted.append(enabled))

    assert dialog.auto_sync_enabled is True
    assert dialog.auto_sync_changed is False
    assert dialog.btn_auto_sync_toggle.text() == "已开启"

    dialog.btn_auto_sync_toggle.click()
    assert dialog.auto_sync_enabled is False
    assert dialog.auto_sync_changed is True
    assert dialog.btn_auto_sync_toggle.text() == "已关闭"
    assert emitted == [False]


def test_sync_panel_dialog_incremental_sync_action(qapp):
    dialog = SyncPanelDialog()

    dialog.btn_incremental_sync.click()

    assert dialog.selected_action == "sync"


def test_sync_panel_dialog_build_scope_includes_llm_data(qapp):
    dialog = SyncPanelDialog()

    scope = dialog.build_scope()

    assert scope["llm_data"] == {
        "conversations": True,
        "knowledge": True,
        "skills": True,
        "local_skill_packages": True,
    }

    dialog._select_llm_data_only()
    scope = dialog.build_scope()

    assert scope["reading"] is False
    assert not any(scope["settings"].values())
    assert all(scope["llm_data"].values())


def test_sync_panel_dialog_cloud_library_builds_upload_payload(qapp, tmp_path):
    local_book = tmp_path / "local.pdf"
    _touch(local_book)

    dialog = SyncPanelDialog(
        cloud_local_books=[
            {
                "filepath": str(local_book),
                "book_id": "book-1",
                "filename": "local.pdf",
                "title": "Local",
                "byte_size": local_book.stat().st_size,
            }
        ],
        cloud_remote_books=[],
        cloud_used_bytes=0,
        cloud_quota_bytes=100 * 1024 * 1024,
    )

    item = dialog.cloud_local_tree.topLevelItem(0)
    item.setCheckState(0, Qt.CheckState.Checked)
    dialog._on_cloud_upload_clicked()

    assert dialog.selected_action == "cloud_upload"
    assert dialog.build_cloud_library_payload()["upload_paths"] == [str(local_book)]


def test_sync_panel_dialog_cloud_library_blocks_quota_overflow(qapp, monkeypatch, tmp_path):
    warnings = []
    monkeypatch.setattr(
        "slicead.ui.sync_panel_dialog.QMessageBox.warning",
        lambda *_args, **_kwargs: warnings.append(True),
    )
    local_book = tmp_path / "too_big.pdf"
    _touch(local_book)

    dialog = SyncPanelDialog(
        cloud_local_books=[
            {
                "filepath": str(local_book),
                "book_id": "book-1",
                "filename": "too_big.pdf",
                "byte_size": 80 * 1024 * 1024,
            }
        ],
        cloud_remote_books=[],
        cloud_used_bytes=30 * 1024 * 1024,
        cloud_quota_bytes=100 * 1024 * 1024,
    )

    dialog.cloud_local_tree.topLevelItem(0).setCheckState(0, Qt.CheckState.Checked)
    dialog._on_cloud_upload_clicked()

    assert warnings == [True]
    assert dialog.selected_action == ""


def test_sync_panel_dialog_updates_cloud_library_state(qapp):
    dialog = SyncPanelDialog(cloud_status_text="正在加载云书库...")

    assert "正在加载" in dialog.lbl_cloud_quota.text()

    dialog.update_cloud_library_state(
        remote_books=[
            {
                "book_id": "book-remote",
                "filename": "remote.pdf",
                "byte_size": 12,
                "uploaded_at": 0,
            }
        ],
        used_bytes=12,
        quota_bytes=100,
        status_text="已刷新",
    )

    assert dialog.cloud_remote_tree.topLevelItemCount() == 1
    assert dialog.cloud_remote_tree.topLevelItem(0).text(0) == "remote.pdf"
    assert "已刷新" in dialog.lbl_cloud_quota.text()


def test_sync_panel_dialog_marks_member_cloud_library(qapp):
    dialog = SyncPanelDialog(cloud_quota_bytes=200 * 1024 * 1024, cloud_is_member=True)

    assert "会员账号" in dialog.lbl_cloud_quota.text()
    assert "200.0 MB" in dialog.lbl_cloud_quota.text()
