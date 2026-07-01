from PySide6.QtGui import QAction
from PySide6.QtWidgets import QLabel, QMenu, QPushButton, QTableWidget, QVBoxLayout, QWidget
from shiboken6 import delete as delete_qt_object

from slicead.domain.models import StyleSettings
from slicead.ui.i18n import AppI18n, install_app_i18n, normalize_language, translate_text


def test_translate_text_supports_zh_and_en():
    assert normalize_language("en-US") == "en"
    assert normalize_language("zh-CN") == "zh"
    assert translate_text("登录", "en") == "Log in"
    assert translate_text("登录", "zh") == "登录"
    assert translate_text("账号: alice", "en") == "Account: alice"
    assert translate_text("版本：1.2.3    构建：desktop", "en") == "Version: 1.2.3    Build: desktop"
    assert translate_text("找到 4 条匹配，涉及 2 页", "en") == "Found 4 matches across 2 pages"
    assert translate_text("第 3 页 （2条） · example", "en") == "Page 3 (2 matches) - example"


def test_app_i18n_translates_widget_tree_and_restores_source(qapp):
    root = QWidget()
    layout = QVBoxLayout(root)
    label = QLabel("同步")
    button = QPushButton("设置")
    button.setToolTip("打开手动同步面板")
    layout.addWidget(label)
    layout.addWidget(button)

    manager = AppI18n(qapp)
    manager.set_language("en")
    manager.apply_widget(root)

    assert label.text() == "Sync"
    assert button.text() == "Settings"
    assert button.toolTip() == "Open manual sync panel"

    manager.set_language("zh")
    manager.apply_widget(root)

    assert label.text() == "同步"
    assert button.text() == "设置"
    assert button.toolTip() == "打开手动同步面板"


def test_app_i18n_translates_window_title_actions_and_table_headers(qapp):
    root = QWidget()
    root.setWindowTitle("应试工作台")
    action = QAction("返回书架", root)
    action.setToolTip("书架 (Back)")
    root.addAction(action)

    layout = QVBoxLayout(root)
    table = QTableWidget(0, 2)
    table.setHorizontalHeaderLabels(["章节", "状态"])
    layout.addWidget(table)

    manager = AppI18n(qapp)
    manager.set_language("en")
    manager.apply_widget(root)

    assert root.windowTitle() == "Exam Workbench"
    assert action.text() == "Back to Bookshelf"
    assert action.toolTip() == "Bookshelf (Back)"
    assert table.horizontalHeaderItem(0).text() == "Chapter"
    assert table.horizontalHeaderItem(1).text() == "Status"

    manager.set_language("zh")
    manager.apply_widget(root)

    assert root.windowTitle() == "应试工作台"
    assert action.text() == "返回书架"
    assert table.horizontalHeaderItem(0).text() == "章节"


def test_install_app_i18n_translates_widgets_shown_after_install(qapp):
    class Repository:
        def get_style_settings(self):
            return StyleSettings(application_language="en")

    manager = install_app_i18n(qapp, Repository())
    assert manager is not None

    root = QWidget()
    layout = QVBoxLayout(root)
    label = QLabel("目录")
    layout.addWidget(label)

    root.show()
    qapp.processEvents()
    qapp.processEvents()

    assert label.text() == "Contents"
    root.close()


def test_app_i18n_ignores_deleted_qt_objects(qapp):
    manager = AppI18n(qapp)
    manager.set_language("en")
    menu = QMenu("设置")
    delete_qt_object(menu)

    manager.apply_widget(menu)


def test_style_settings_has_language_field():
    settings = StyleSettings(application_language="en")
    assert settings.application_language == "en"
