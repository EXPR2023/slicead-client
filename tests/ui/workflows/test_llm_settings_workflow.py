from slicead.data.library_repository import LibraryRepository
from PySide6.QtCore import Qt
from slicead.ui.settings_dialog import SettingsDialog


def _build_dialog(monkeypatch, qapp):
    # Keep model loading deterministic and avoid worker-thread/network flakiness in UI workflow tests.
    def _sync_refresh(self, mode_key, prefer_model=None, force_refresh=False, endpoint_override=None, purpose="refresh"):
        self._refresh_llm_models(
            mode_key,
            prefer_model,
            models=["fixed-model-a", "fixed-model-b"],
        )
        self._set_llm_fetching(mode_key, False, "")

    monkeypatch.setattr(SettingsDialog, "_refresh_llm_models_async", _sync_refresh)

    repository = LibraryRepository()
    dialog = SettingsDialog(None, repository)
    dialog.show()
    qapp.processEvents()
    return dialog


def test_provider_dropdown_removed_and_personal_api_primary_visible(isolated_library_home, monkeypatch, qapp):
    dialog = _build_dialog(monkeypatch, qapp)
    dialog.tabs.setCurrentWidget(dialog.tab_llm)
    qapp.processEvents()

    assert hasattr(dialog, "combo_llm_provider") is False
    assert dialog.group_personal_api.isVisible() is True

    dialog.close()


def test_personal_api_main_controls_visible(isolated_library_home, monkeypatch, qapp):
    dialog = _build_dialog(monkeypatch, qapp)
    dialog.tabs.setCurrentWidget(dialog.tab_llm)
    qapp.processEvents()

    assert dialog.edit_byok_api_key.isVisible() is True
    assert dialog.combo_byok_model.isVisible() is True
    assert dialog.combo_byok_model.isEditable() is True
    assert dialog.combo_byok_model.view().textElideMode() == Qt.TextElideMode.ElideNone
    assert dialog.edit_byok_base_url.isVisible() is True
    assert dialog.btn_refresh_byok_models.isVisible() is True
    assert dialog.btn_test_byok_connection.isVisible() is True

    dialog.close()


def test_byok_advanced_toggle_and_enable_logic(
    isolated_library_home,
    monkeypatch,
    qapp,
):
    dialog = _build_dialog(monkeypatch, qapp)
    dialog.tabs.setCurrentWidget(dialog.tab_llm)
    qapp.processEvents()

    assert dialog.group_llm_advanced.isVisible() is False

    dialog.btn_toggle_llm_advanced.click()
    qapp.processEvents()

    assert dialog.group_llm_advanced.isVisible() is True
    assert dialog.edit_byok_api_key.isEnabled() is True
    assert dialog.edit_byok_base_url.isEnabled() is True
    assert dialog.combo_byok_model.isEnabled() is True

    dialog.edit_byok_api_key.setText("byok-key")
    dialog.edit_byok_base_url.setText("https://byok.example.com")
    dialog.combo_byok_model.setCurrentText("custom-model")
    dialog._on_llm_mode_changed()

    assert dialog.combo_byok_model.currentText() == "custom-model"

    dialog.close()


def test_llm_advanced_runtime_budgets_are_saved(
    isolated_library_home,
    monkeypatch,
    qapp,
):
    dialog = _build_dialog(monkeypatch, qapp)
    dialog.tabs.setCurrentWidget(dialog.tab_llm)
    dialog.btn_toggle_llm_advanced.click()
    qapp.processEvents()

    assert dialog.spin_llm_max_tool_loop_rounds.minimum() == 5
    assert dialog.spin_llm_max_tool_loop_rounds.maximum() == 200
    assert dialog.spin_llm_max_request_duration_sec.minimum() == 10
    assert dialog.spin_llm_max_request_duration_sec.maximum() == 600

    dialog.spin_llm_max_tool_loop_rounds.setValue(75)
    dialog.spin_llm_max_request_duration_sec.setValue(180)
    dialog.save_settings()

    saved = dialog.repository.get_llm_settings()
    assert saved.max_tool_loop_rounds == 75
    assert saved.max_request_duration_ms == 180000

    dialog.close()


def test_llm_fetch_status_when_remote_returns_empty(
    isolated_library_home,
    monkeypatch,
    qapp,
):
    # Run async branch synchronously to avoid thread/network flakiness.
    def _sync_refresh_empty(self, mode_key, prefer_model=None, force_refresh=False, endpoint_override=None, purpose="refresh"):
        self._llm_fetch_request_id += 1
        self._llm_active_request_id = self._llm_fetch_request_id
        self._llm_fetch_prefer_model = str(prefer_model or "")
        self._on_llm_models_fetched(
            self._llm_active_request_id,
            self._current_llm_mode_key(),
            [],
            {},
            True,
        )

    monkeypatch.setattr(SettingsDialog, "_refresh_llm_models_async", _sync_refresh_empty)

    repository = LibraryRepository()
    dialog = SettingsDialog(None, repository)
    dialog.show()
    dialog.tabs.setCurrentWidget(dialog.tab_llm)
    qapp.processEvents()

    assert "模型列表刷新完成" in dialog.lbl_byok_fetch_status.text()

    dialog.close()


def test_llm_refresh_and_connection_test_status_are_distinct(
    isolated_library_home,
    monkeypatch,
    qapp,
):
    dialog = _build_dialog(monkeypatch, qapp)
    dialog.tabs.setCurrentWidget(dialog.tab_llm)
    qapp.processEvents()

    dialog._llm_fetch_request_id += 1
    refresh_request_id = dialog._llm_fetch_request_id
    dialog._llm_active_request_id = refresh_request_id
    dialog._llm_fetch_purposes[refresh_request_id] = "refresh"
    dialog._on_llm_models_fetched(refresh_request_id, "primary", ["model-a"], {}, True)

    refresh_status = dialog.lbl_byok_fetch_status.text()
    assert "模型列表已刷新" in refresh_status
    assert "连接测试" not in refresh_status

    dialog._llm_fetch_request_id += 1
    test_request_id = dialog._llm_fetch_request_id
    dialog._llm_active_request_id = test_request_id
    dialog._llm_fetch_purposes[test_request_id] = "connection_test"
    dialog._on_llm_models_fetched(test_request_id, "primary", ["model-a"], {"model-a": {"context_window": 128000}}, True)

    test_status = dialog.lbl_byok_fetch_status.text()
    assert "最大上下文 128K，已覆盖默认值" in test_status
    assert "连接测试通过" in test_status
    assert "顺带获取到 1 个模型" in test_status

    dialog.close()


def test_llm_model_selection_survives_pending_model_refresh(
    isolated_library_home,
    monkeypatch,
    qapp,
):
    dialog = _build_dialog(monkeypatch, qapp)
    dialog.tabs.setCurrentWidget(dialog.tab_llm)
    qapp.processEvents()

    dialog.combo_byok_model.setCurrentText("fixed-model-a")
    dialog._llm_fetch_request_id += 1
    request_id = dialog._llm_fetch_request_id
    dialog._llm_active_request_id = request_id
    dialog._llm_fetch_prefer_model = "fixed-model-a"
    dialog._llm_fetch_purposes[request_id] = "refresh"

    dialog.combo_byok_model.setCurrentText("fixed-model-b")
    dialog._on_llm_models_fetched(
        request_id,
        "primary",
        ["fixed-model-a", "fixed-model-b", "remote-model-c"],
        {},
        True,
    )

    assert dialog.combo_byok_model.currentText() == "fixed-model-b"

    dialog.close()
