import pytest
from PySide6.QtCore import Qt

from slicead.ui import bookshelf_view as bookshelf_module
from slicead.ui.main_window import MainWindow


@pytest.fixture
def main_window(isolated_library_home, monkeypatch, qapp):
    monkeypatch.setattr(bookshelf_module.BookListItemWidget, "_trigger_cover_load", lambda self: None)

    window = MainWindow()
    window.show()
    qapp.processEvents()
    yield window
    window.close()


def test_bookshelf_open_document_loads_toc_and_bookmark(main_window, qapp, pdf_factory):
    pdf_path = pdf_factory("workflow_sample.pdf", ["chapter 1", "chapter 2"])

    main_window.pdf_service.write_toc(str(pdf_path), [[1, "Intro", 1], [1, "Next", 2]])
    main_window.repository.upsert_book(str(pdf_path), last_page=1)
    main_window.repository.add_bookmark(str(pdf_path), 1, "P2 mark")

    main_window.bookshelf_view.refresh()
    qapp.processEvents()

    item = None
    for i in range(main_window.bookshelf_view.book_list.count()):
        candidate = main_window.bookshelf_view.book_list.item(i)
        if candidate and candidate.data(Qt.ItemDataRole.UserRole) == str(pdf_path):
            item = candidate
            break

    assert item is not None

    main_window.bookshelf_view.on_book_double_clicked(item)
    qapp.processEvents()

    viewer = main_window.viewer_window
    assert main_window.stacked_widget.currentWidget() is viewer
    assert viewer.is_document_loaded is True
    assert viewer.pdf_filepath == str(pdf_path)

    assert viewer.sidebar_widget.toc_tree.topLevelItemCount() >= 1
    current_toc_item = viewer.sidebar_widget.toc_tree.currentItem()
    assert current_toc_item is not None
    assert current_toc_item.text(0) == "Next"
    assert viewer.sidebar_widget.bookmark_list.topLevelItemCount() == 1


def test_sidebar_toc_bookmark_click_linkage_updates_navigation(main_window, qapp, pdf_factory):
    pdf_path = pdf_factory("workflow_navigation.pdf", ["first", "second"])

    main_window.pdf_service.write_toc(str(pdf_path), [[1, "Start", 1], [1, "Section", 2]])
    main_window.repository.upsert_book(str(pdf_path), last_page=1)
    main_window.repository.add_bookmark(str(pdf_path), 1, "Second page")

    main_window.show_viewer(str(pdf_path), 1)
    qapp.processEvents()

    viewer = main_window.viewer_window
    toc_item = viewer.sidebar_widget.toc_tree.topLevelItem(0)
    assert toc_item is not None

    expected_toc_target = int(toc_item.data(0, Qt.ItemDataRole.UserRole)) - 1
    viewer.sidebar_widget.on_toc_item_clicked(toc_item, 0)
    qapp.processEvents()

    assert viewer.is_quick_switch_active is True
    assert viewer.quick_switch_destination == expected_toc_target
    assert viewer.pdf_view.pageNavigator().currentPage() == expected_toc_target

    bookmark_root = viewer.sidebar_widget.bookmark_list.topLevelItem(0)
    assert bookmark_root is not None
    assert bookmark_root.childCount() >= 1
    bookmark_item = bookmark_root.child(0)
    assert bookmark_item is not None

    expected_bookmark_target = int(bookmark_item.data(0, Qt.ItemDataRole.UserRole))
    viewer.sidebar_widget.on_bookmark_clicked(bookmark_item, 0)
    qapp.processEvents()

    assert viewer.quick_switch_destination == expected_bookmark_target
    assert viewer.pdf_view.pageNavigator().currentPage() == expected_bookmark_target


def test_active_anchor_cycle_and_interlock_with_normal_quick_switch(main_window, qapp, pdf_factory):
    pdf_path = pdf_factory("workflow_active_anchor.pdf", ["p1", "p2", "p3"])

    main_window.show_viewer(str(pdf_path), 0)
    qapp.processEvents()

    viewer = main_window.viewer_window
    viewer.go_to_page(0)
    qapp.processEvents()

    viewer.mark_active_quick_switch_anchor()
    qapp.processEvents()

    assert viewer.active_anchor_cycle_state == 1
    assert viewer.active_anchor_start is not None
    assert viewer.active_anchor_start.page_index == 0
    assert viewer.is_quick_switch_active is False
    assert viewer._active_anchor_status_label.text() == "主动快切起始点设置"

    # 仅设置起点时，普通快切完全禁用。
    viewer.quick_switch_page()
    qapp.processEvents()
    assert viewer.pdf_view.pageNavigator().currentPage() == 0
    assert viewer._active_anchor_status_label.text() == "仅设置起点，普通快切已禁用"

    # 仅起点设置时，普通快切激活逻辑应被互锁阻止。
    viewer.on_sidebar_jump_requested(1)
    qapp.processEvents()
    assert viewer.pdf_view.pageNavigator().currentPage() == 1
    assert viewer.is_quick_switch_active is False
    assert viewer.active_anchor_cycle_state == 1

    viewer.mark_active_quick_switch_anchor()
    qapp.processEvents()

    assert viewer.active_anchor_cycle_state == 2
    assert viewer.active_anchor_end is not None
    assert viewer.active_anchor_end.page_index == 1
    assert viewer._active_anchor_status_label.text() == "主动快切终点设置"

    viewer.go_to_page(2)
    qapp.processEvents()

    # 两点设置后，普通快切优先在起点/终点间切换。
    viewer.quick_switch_page()
    qapp.processEvents()
    assert viewer.pdf_view.pageNavigator().currentPage() == 0

    viewer.quick_switch_page()
    qapp.processEvents()
    assert viewer.pdf_view.pageNavigator().currentPage() == 1

    # 标记键第3次按下：清空并重开。
    viewer.mark_active_quick_switch_anchor()
    qapp.processEvents()
    assert viewer.active_anchor_cycle_state == 0
    assert viewer.active_anchor_start is None
    assert viewer.active_anchor_end is None
    assert viewer._active_anchor_status_label.text() == "主动快切锚点已清空"

    # 两点已设置后，普通快切可激活，且会立即清空主动快切。
    viewer.mark_active_quick_switch_anchor()
    qapp.processEvents()
    viewer.on_sidebar_jump_requested(1)
    qapp.processEvents()
    viewer.mark_active_quick_switch_anchor()
    qapp.processEvents()
    viewer.on_sidebar_jump_requested(2)
    qapp.processEvents()

    assert viewer.is_quick_switch_active is True
    assert viewer.active_anchor_cycle_state == 0
    assert viewer.active_anchor_start is None
    assert viewer.active_anchor_end is None
    assert viewer._active_anchor_status_label.text() == "主动快切已失效"


def test_active_anchor_invalid_hint_only_once_after_configured(main_window, qapp, pdf_factory, monkeypatch):
    pdf_path = pdf_factory("workflow_active_anchor_once.pdf", ["p1", "p2", "p3", "p4"])

    main_window.show_viewer(str(pdf_path), 0)
    qapp.processEvents()

    viewer = main_window.viewer_window
    shown_texts: list[str] = []

    original_show = viewer._show_active_anchor_status

    def _capture_status(text: str):
        shown_texts.append(str(text))
        original_show(text)

    monkeypatch.setattr(viewer, "_show_active_anchor_status", _capture_status)

    # 未配置主动快切时，目录跳转不应提示“主动快切已失效”。
    viewer.on_sidebar_jump_requested(1)
    qapp.processEvents()
    assert shown_texts.count("主动快切已失效") == 0

    # 设置主动快切两点后，首次目录跳转会使其失效并提示一次。
    viewer.go_to_page(0)
    qapp.processEvents()
    viewer.mark_active_quick_switch_anchor()
    qapp.processEvents()
    viewer.go_to_page(2)
    qapp.processEvents()
    viewer.mark_active_quick_switch_anchor()
    qapp.processEvents()
    assert viewer.active_anchor_cycle_state == 2

    viewer.on_sidebar_jump_requested(3)
    qapp.processEvents()
    viewer.on_sidebar_jump_requested(1)
    qapp.processEvents()

    assert viewer.active_anchor_cycle_state == 0
    assert shown_texts.count("主动快切已失效") == 1


def test_import_book_opens_at_restored_progress_from_missing_sync(main_window, monkeypatch, pdf_factory):
    pdf_path = pdf_factory("import_bind_progress.pdf", ["page1", "page2", "page3"])
    remote_book_id = "remote-progress-bind-001"
    main_window.repository.upsert_missing_book_sync_entry(
        remote_book_id,
        {
            "book.book_id": remote_book_id,
            "book.filename": "import_bind_progress.pdf",
            "book.filepath": "",
            "book.last_page": 27,
        },
    )

    monkeypatch.setattr(
        bookshelf_module.QFileDialog,
        "getOpenFileNames",
        lambda *args, **kwargs: ([str(pdf_path)], "PDF Files (*.pdf)"),
    )

    captured: dict[str, object] = {}

    def _capture_show_viewer(filepath, page_number):
        captured["filepath"] = filepath
        captured["page_number"] = page_number

    monkeypatch.setattr(main_window, "show_viewer", _capture_show_viewer)

    main_window.bookshelf_view.open_new_pdf()

    assert captured.get("filepath") == str(pdf_path)
    page_number = captured.get("page_number")
    assert isinstance(page_number, int)
    assert page_number == 27
