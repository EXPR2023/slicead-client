from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent

from slicead.data.library_repository import LibraryRepository
from slicead.domain.models import LlmSettings, StyleSettings
from slicead.ui.settings_dialog import SettingsDialog
from slicead.ui.styles.theme_manager import ThemeEngine


def _build_dialog(monkeypatch, qapp, repository: LibraryRepository) -> SettingsDialog:
    # Keep tests deterministic and avoid async model fetch side effects.
    monkeypatch.setattr(
        SettingsDialog,
        "_refresh_llm_models_async",
        lambda self, mode_key, prefer_model=None, force_refresh=False: None,
    )
    dialog = SettingsDialog(None, repository)
    dialog.show()
    qapp.processEvents()
    return dialog


def test_style_tab_restores_saved_preset_selection(isolated_library_home, monkeypatch, qapp):
    repository = LibraryRepository()
    repository.save_style_settings(
        StyleSettings(
            theme_preset="zen",
            primary_color="#6aa84f",
            secondary_color="#252825",
            background_color="#1e201e",
            text_color="#e8f3e8",
        )
    )

    dialog = _build_dialog(monkeypatch, qapp, repository)
    qapp.processEvents()

    assert dialog.theme_presets[dialog.combo_preset.currentIndex()][0] == "zen"

    dialog.close()


def test_theme_changed_flag_sets_true_after_theme_change(isolated_library_home, monkeypatch, qapp):
    repository = LibraryRepository()
    dialog = _build_dialog(monkeypatch, qapp, repository)

    dialog.combo_preset.setCurrentIndex(1)  # zen
    qapp.processEvents()
    dialog._persist_settings(accept=False)

    assert dialog.theme_changed_on_save is True

    dialog.close()


def test_custom_theme_save_harmonizes_hidden_background(isolated_library_home, monkeypatch, qapp):
    repository = LibraryRepository()
    repository.save_style_settings(
        StyleSettings(
            theme_preset="default",
            primary_color="#4f86f7",
            secondary_color="#2b2d31",
            background_color="#ffffff",
            text_color="#ffffff",
        )
    )
    dialog = _build_dialog(monkeypatch, qapp, repository)

    custom_index = next(i for i, (key, _name) in enumerate(dialog.theme_presets) if key == "custom")
    dialog.combo_preset.setCurrentIndex(custom_index)
    dialog.btn_primary.set_color("#ff8800")
    dialog.btn_secondary.set_color("#202225")
    qapp.processEvents()
    dialog._persist_settings(accept=False)

    saved = repository.get_style_settings()
    assert saved.theme_preset == "custom"
    assert saved.background_color == ThemeEngine.derive_custom_background_color("#ff8800", "#202225")
    assert saved.background_color != "#ffffff"
    assert ThemeEngine.contrast_ratio(saved.text_color, saved.background_color) >= 4.5

    dialog.close()


def test_manual_mode_close_does_not_persist_changes(isolated_library_home, monkeypatch, qapp):
    repository = LibraryRepository()
    repository.save_style_settings(StyleSettings(settings_save_mode="manual", view_page_spacing=10))

    dialog = _build_dialog(monkeypatch, qapp, repository)
    dialog.spin_page_spacing.setValue(42)
    qapp.processEvents()
    dialog.close()

    reloaded = repository.get_style_settings()
    assert reloaded.view_page_spacing == 10
    assert reloaded.settings_save_mode == "manual"


def test_autosave_mode_hides_save_controls_and_persists_on_close(isolated_library_home, monkeypatch, qapp):
    repository = LibraryRepository()
    repository.save_style_settings(StyleSettings(settings_save_mode="autosave", view_page_spacing=10))

    dialog = _build_dialog(monkeypatch, qapp, repository)
    qapp.processEvents()

    assert dialog.save_controls_container.isVisible() is False

    dialog.spin_page_spacing.setValue(36)
    qapp.processEvents()
    dialog.close()

    reloaded = repository.get_style_settings()
    assert reloaded.view_page_spacing == 36
    assert reloaded.settings_save_mode == "autosave"


def test_view_mode_only_shows_current_mode_group(isolated_library_home, monkeypatch, qapp):
    repository = LibraryRepository()
    dialog = _build_dialog(monkeypatch, qapp, repository)

    dialog.set_view_mode("continuous")
    dialog._set_view_subsettings_open("continuous", True)
    dialog._set_view_subsettings_open("discrete", False)
    qapp.processEvents()
    assert dialog.panel_continuous_settings.isVisible() is True
    assert dialog.panel_discrete_settings.isVisible() is False

    dialog.set_view_mode("discrete")
    dialog._set_view_subsettings_open("discrete", True)
    dialog._set_view_subsettings_open("continuous", False)
    qapp.processEvents()
    assert dialog.panel_continuous_settings.isVisible() is False
    assert dialog.panel_discrete_settings.isVisible() is True

    dialog.close()


def test_settings_dialog_save_preserves_chat_tool_capability_mode(isolated_library_home, monkeypatch, qapp):
    repository = LibraryRepository()
    repository.save_llm_settings(LlmSettings(tool_capability_mode="full"))
    dialog = _build_dialog(monkeypatch, qapp, repository)

    dialog._persist_settings(accept=False)

    assert repository.get_llm_settings().tool_capability_mode == "full"

    dialog.close()


def test_llm_advanced_settings_live_inside_personal_api_group(isolated_library_home, monkeypatch, qapp):
    repository = LibraryRepository()
    dialog = _build_dialog(monkeypatch, qapp, repository)

    personal_group = dialog.group_personal_api
    personal_layout = personal_group.layout()

    assert dialog.btn_toggle_llm_advanced.parent() is personal_group
    assert dialog.group_llm_advanced.parent() is personal_group
    assert personal_layout.indexOf(dialog.btn_toggle_llm_advanced) >= 0
    assert personal_layout.indexOf(dialog.group_llm_advanced) >= 0
    content_layout = dialog.group_vector_retrieval.parent().layout()
    assert content_layout.indexOf(personal_group) < content_layout.indexOf(dialog.group_vector_retrieval)

    dialog.close()


def test_settings_dialog_no_longer_shows_auto_deskew_switch(isolated_library_home, monkeypatch, qapp):
    repository = LibraryRepository()
    dialog = _build_dialog(monkeypatch, qapp, repository)

    assert not hasattr(dialog, "cb_auto_deskew")

    dialog.close()


def test_settings_dialog_persists_application_language(isolated_library_home, monkeypatch, qapp):
    repository = LibraryRepository()
    dialog = _build_dialog(monkeypatch, qapp, repository)

    index = dialog.combo_application_language.findData("en")
    dialog.combo_application_language.setCurrentIndex(index)
    dialog._persist_settings(accept=False)

    assert repository.get_style_settings().application_language == "en"
    assert dialog.language_changed_on_save is True

    dialog.close()


def test_settings_dialog_preserves_scroll_while_guarding_input_wheel_focus(isolated_library_home, monkeypatch, qapp):
    repository = LibraryRepository()
    repository.save_style_settings(StyleSettings(allow_wheel_adjust_parameters=True))
    dialog = _build_dialog(monkeypatch, qapp, repository)
    dialog.btn_toggle_llm_advanced.click()
    qapp.processEvents()

    blocker = dialog._settings_wheel_block_filter
    wheel_event = lambda: QEvent(QEvent.Type.Wheel)

    assert dialog.cb_allow_wheel_adjust_parameters.isChecked() is False
    assert dialog.cb_allow_wheel_adjust_parameters.isEnabled() is False
    assert blocker.eventFilter(dialog.tabs, wheel_event()) is False
    assert blocker.eventFilter(dialog.combo_preset, wheel_event()) is True
    assert blocker.eventFilter(dialog.combo_byok_model, wheel_event()) is True
    assert blocker.eventFilter(dialog.combo_byok_model.lineEdit(), wheel_event()) is True
    assert blocker.eventFilter(dialog.spin_page_spacing, wheel_event()) is True
    assert blocker.eventFilter(dialog.spin_llm_history_turns, wheel_event()) is True
    assert blocker.eventFilter(dialog.edit_system_prompt_explain, wheel_event()) is False
    assert blocker.eventFilter(dialog.edit_system_prompt_explain.viewport(), wheel_event()) is False
    assert int(dialog.combo_preset.focusPolicy()) & 4 == 0
    assert int(dialog.spin_page_spacing.focusPolicy()) & 4 == 0
    scroll_area = blocker._find_parent_scroll_area(dialog.spin_page_spacing)
    scroll_bar = scroll_area.verticalScrollBar()
    scroll_bar.setRange(0, 1000)
    scroll_bar.setValue(0)
    real_wheel_event = QWheelEvent(
        QPointF(0, 0),
        QPointF(0, 0),
        QPoint(0, 0),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.ScrollUpdate,
        False,
    )
    assert blocker.eventFilter(dialog.spin_page_spacing, real_wheel_event) is True
    assert scroll_bar.value() > 0

    dialog._add_differential_model_card(None)
    card = dialog._differential_model_cards[-1]
    assert blocker.eventFilter(card.property("slicead_diff_func"), wheel_event()) is True
    assert blocker.eventFilter(card.property("slicead_diff_base"), wheel_event()) is True

    dialog._persist_settings(accept=False)
    assert repository.get_style_settings().allow_wheel_adjust_parameters is False

    dialog.close()
