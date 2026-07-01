from PySide6.QtCore import Qt
from PySide6.QtWidgets import QToolButton, QTreeWidgetItem

from slicead.ui.widgets.viewer_sidebar import ViewerSidebar


def test_sidebar_search_flow_updates_status_and_result_items(qapp):
    sidebar = ViewerSidebar(repository=None)

    sidebar.set_search_results(
        query="keyword",
        results=[{"page_index": 0, "snippet": "keyword hit", "more_count": 1}],
        total_matches=2,
    )

    assert "找到" in sidebar.search_status.text()
    assert sidebar.search_results.topLevelItemCount() == 1
    item = sidebar.search_results.topLevelItem(0)
    assert item is not None
    assert item.data(0, Qt.ItemDataRole.UserRole) == 0


def test_sidebar_toggle_signal_emits_when_toc_header_toggle_button_clicked(qapp):
    sidebar = ViewerSidebar(repository=None)
    emitted = []
    sidebar.toggle_requested.connect(lambda: emitted.append(True))

    sidebar.btn_toggle_sidebar_edge.click()

    assert emitted == [True]


def test_sidebar_toggle_tab_exists_and_controls_toc_without_switching_page(qapp):
    sidebar = ViewerSidebar(repository=None)

    root = QTreeWidgetItem(sidebar.toc_tree, ["Root"])
    for i in range(4):
        child = QTreeWidgetItem(root, [f"L1-{i}"])
        QTreeWidgetItem(child, ["L2"])
        child.setExpanded(True)

    assert sidebar._toggle_tab_index >= 0
    assert sidebar.count_expanded_children_under_root() == 4
    sidebar._on_tab_bar_clicked(sidebar._toggle_tab_index)

    assert sidebar.count_expanded_children_under_root() == 0

    sidebar._on_tab_bar_clicked(sidebar._toggle_tab_index)

    assert sidebar.count_expanded_children_under_root() == 4


def test_sidebar_bookmark_blank_context_menu_contains_create_collection_action(qapp):
    sidebar = ViewerSidebar(repository=None)

    menu, _ = sidebar._build_bookmark_context_menu(None)
    action_texts = [action.text() for action in menu.actions()]

    assert "创建收纳集" in action_texts


def test_sidebar_toggle_mode_on_bookmark_and_search_tabs_defaults_to_expand(qapp):
    sidebar = ViewerSidebar(repository=None)

    bookmark_index = sidebar.tabs.indexOf(sidebar.bookmark_tab)
    search_index = sidebar.tabs.indexOf(sidebar.search_tab)

    sidebar.tabs.setCurrentIndex(bookmark_index)
    qapp.processEvents()
    assert sidebar._toc_action_mode == "expand"

    sidebar.tabs.setCurrentIndex(search_index)
    qapp.processEvents()
    assert sidebar._toc_action_mode == "expand"


def test_sidebar_search_reset_button_clears_input_and_emits_empty_query(qapp):
    sidebar = ViewerSidebar(repository=None)
    emitted_queries: list[str] = []
    sidebar.search_requested.connect(lambda query: emitted_queries.append(query))

    sidebar.search_input.setText("keyword")
    sidebar.search_results.addTopLevelItem(QTreeWidgetItem(["dummy result"]))
    reset_button = sidebar.findChild(QToolButton, "SidebarSearchResetButton")

    assert reset_button is not None
    reset_button.click()

    assert sidebar.search_input.text() == ""
    assert sidebar.search_results.topLevelItemCount() == 0
    assert emitted_queries == [""]
