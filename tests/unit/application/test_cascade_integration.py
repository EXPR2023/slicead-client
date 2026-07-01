"""Integration tests for Phase 5: Cascade-Activated Tool Loading — end-to-end scenarios.

Simulates real user flows: normal reading, Anki card creation, TOC editing, and mark editing.
Tests the full chain: build_tooling -> intent pre-activation -> cascade trigger -> tooling rebuild.
"""

import pytest

from slicead.application.llm.llm_tools import (
    CASCADE_GROUPS,
    _CascadeActivationState,
    _check_cascade_trigger,
    build_explain_tool_system,
    build_resource_tool_system,
    build_exam_tool_system,
    ToolRegistry,
)
from slicead.application.llm.prompt_builder import PromptBuilder


class _MockRepo:
    def get_resource_directory(self, fp):
        return None, False

    def get_llm_settings(self):
        return type("Settings", (), {"tool_capability_mode": "manual"})()


class _MockService:
    repository = _MockRepo()
    PARALLEL_SAFE_TOOLS_FALLBACK = set()

    def _build_explain_tool_system(self, has_file=True):
        return build_explain_tool_system(has_file=has_file)

    def _build_exam_tool_system(self):
        return build_exam_tool_system()

    def _tool_schemas_from_system(self, tool_system):
        return ToolRegistry().to_api_schemas(tool_system)


@pytest.fixture
def prompt_builder():
    svc = _MockService()
    return PromptBuilder(svc)


# ── Scenario 1: Normal Reading ──

def test_scenario_normal_reading_only_core_and_gateways(prompt_builder):
    """Normal reading session: only CORE + gateway tools visible.

    ANKI, TOC, MARK_EDIT cascaded tools are hidden until gateway invoked.
    """
    tool_system, tools, _ = prompt_builder.build_tooling(
        [{"role": "user", "content": "请帮我阅读第42页的内容"}],
        has_file=True,
        context_payload={"_tool_capability_mode": "manual"},
    )

    # CORE tools always present
    assert "read_page_text" in tool_system
    assert "search_book_text" in tool_system
    assert "jump_to_page" in tool_system
    assert "add_highlight_mark" in tool_system

    # Gateways always present
    assert "check_anki_connectivity" in tool_system
    assert "get_toc" in tool_system
    assert "get_book_marks" in tool_system

    # Cascaded tools NOT visible
    assert "read_anki_deck_cards" not in tool_system
    assert "edit_toc" not in tool_system
    assert "update_mark_style" not in tool_system
    assert "delete_mark" not in tool_system

    # Verify tool schemas match tool_system
    tool_names_in_schemas = {
        str(item.get("function", {}).get("name", "") or "")
        for item in tools
    }
    assert tool_names_in_schemas == set(tool_system.keys())


# ── Scenario 2: Anki Intent Pre-activation ──

def test_scenario_anki_intent_pre_activates_all_anki_tools(prompt_builder):
    """User mentions Anki → all Anki cascaded tools become available immediately."""
    tool_system, _, _ = prompt_builder.build_tooling(
        [{"role": "user", "content": "帮我把这些单词导出到Anki牌组里"}],
        has_file=True,
        context_payload={"_tool_capability_mode": "manual"},
    )

    assert "read_anki_deck_cards" in tool_system
    assert "search_anki_cards" in tool_system
    assert "get_anki_deck_stats" in tool_system
    assert "import_vocabulary_words_to_anki" in tool_system
    assert "extract_vocabulary_cards_from_text" in tool_system
    assert "delete_anki_decks" in tool_system
    assert "delete_anki_notes" in tool_system
    assert "add_anki_deck_field" in tool_system
    assert "read_or_update_anki_note" in tool_system

    # Other cascaded groups still hidden
    assert "edit_toc" not in tool_system
    assert "update_mark_style" not in tool_system


def test_scenario_anki_chinese_keyword_pre_activates(prompt_builder):
    """Chinese keyword '卡片' pre-activates Anki group."""
    tool_system, _, _ = prompt_builder.build_tooling(
        [{"role": "user", "content": "帮我管理这些卡片"}],
        has_file=True,
        context_payload={"_tool_capability_mode": "manual"},
    )
    assert "read_anki_deck_cards" in tool_system


# ── Scenario 3: TOC Intent Pre-activation ──

def test_scenario_toc_intent_pre_activates_all_toc_tools(prompt_builder):
    """User mentions TOC editing → all TOC cascaded tools become available."""
    tool_system, _, _ = prompt_builder.build_tooling(
        [{"role": "user", "content": "请帮我编辑这本书的目录结构，添加新章节"}],
        has_file=True,
        context_payload={"_tool_capability_mode": "manual"},
    )

    assert "locate_toc_pages_by_text" in tool_system
    assert "toc_toolchain_extract_lines" in tool_system
    assert "toc_toolchain_infer_entries" in tool_system
    assert "toc_toolchain_calibrate_pages" in tool_system
    assert "toc_toolchain_build_draft" in tool_system
    assert "analyze_toc_page_image" in tool_system
    assert "edit_toc" in tool_system


# ── Scenario 4: Mark Edit Intent Pre-activation ──

def test_scenario_mark_edit_intent_pre_activates_all_mark_tools(prompt_builder):
    """User mentions editing marks → all MARK_EDIT cascaded tools become available."""
    tool_system, _, _ = prompt_builder.build_tooling(
        [{"role": "user", "content": "我想修改这个高亮的颜色，然后删除那个文本框"}],
        has_file=True,
        context_payload={"_tool_capability_mode": "manual"},
    )

    assert "update_mark_style" in tool_system
    assert "update_textbox_style" in tool_system
    assert "update_text_note" in tool_system
    assert "delete_mark" in tool_system
    assert "delete_textbox" in tool_system
    assert "insert_textbox" in tool_system
    assert "toggle_textbox_hidden" in tool_system
    assert "set_guided_focus_mark" in tool_system


# ── Scenario 5: Cascade from Gateway (Tool Loop Simulation) ──

def test_scenario_cascade_from_gateway_check_anki():
    """Simulate: check_anki_connectivity triggers → next round has ANKI tools."""
    state = _CascadeActivationState()
    group, cascaded_tools = _check_cascade_trigger(
        "check_anki_connectivity", '{"ok": true, "anki_version": "2.1"}', state,
    )
    assert group == "anki"
    assert cascaded_tools is not None

    state.mark_group_activated(group, cascaded_tools)

    # Verify state reflects activation
    assert state.is_tool_active("read_anki_deck_cards")
    assert state.is_tool_active("import_vocabulary_words_to_anki")
    assert state.is_tool_active("delete_anki_decks")
    assert "anki" in state.activated_groups


def test_scenario_cascade_from_gateway_get_toc():
    """Simulate: get_toc triggers → next round has TOC tools."""
    state = _CascadeActivationState()
    group, cascaded_tools = _check_cascade_trigger(
        "get_toc", '{"ok": false, "error": "no embedded toc"}', state,
    )
    assert group == "toc"  # get_toc triggers regardless of result
    state.mark_group_activated(group, cascaded_tools)
    assert state.is_tool_active("edit_toc")
    assert state.is_tool_active("toc_toolchain_build_draft")


def test_scenario_cascade_from_gateway_get_book_marks():
    """Simulate: get_book_marks triggers → next round has MARK_EDIT tools."""
    state = _CascadeActivationState()
    group, cascaded_tools = _check_cascade_trigger(
        "get_book_marks", '{"marks": [{"id": 1, "type": "highlight"}]}', state,
    )
    assert group == "mark_edit"
    state.mark_group_activated(group, cascaded_tools)
    assert state.is_tool_active("update_mark_style")
    assert state.is_tool_active("delete_mark")


def test_scenario_cascade_from_gateway_list_resource_files():
    """Simulate: list_resource_files triggers → next round has resource tools."""
    state = _CascadeActivationState()
    group, cascaded_tools = _check_cascade_trigger(
        "list_resource_files", '{"files": ["notes/summary.md"]}', state,
    )
    assert group == "resource"
    state.mark_group_activated(group, cascaded_tools)
    assert state.is_tool_active("read_resource_file")
    assert state.is_tool_active("write_resource_file")


# ── Scenario 6: Cascade State Persistence Across Calls ──

def test_scenario_cascade_state_persists_in_build_tooling(prompt_builder):
    """Cascade state in context_payload persists across build_tooling calls."""
    state = _CascadeActivationState()
    state.mark_group_activated("anki", CASCADE_GROUPS["anki"]["cascaded"])
    state.mark_group_activated("toc", CASCADE_GROUPS["toc"]["cascaded"])

    context_payload = {
        "_tool_capability_mode": "manual",
        "_cascade_activation_state": state,
    }

    tool_system, _, _ = prompt_builder.build_tooling(
        [{"role": "user", "content": "help"}],
        has_file=True,
        context_payload=context_payload,
    )

    # Both ANKI and TOC cascaded tools should be visible
    assert "read_anki_deck_cards" in tool_system
    assert "edit_toc" in tool_system
    # MARK_EDIT still hidden
    assert "update_mark_style" not in tool_system

    # Cascade state should still be in context_payload
    assert "_cascade_activation_state" in context_payload


# ── Scenario 7: Cascade Filtering Always Active ──

def test_scenario_full_mode_all_tools_available(prompt_builder):
    """Cascade filtering is always active; cascaded tools hidden until gateway called.
    Even _tool_capability_mode='full' uses cascade — old full-load path is try/except fallback."""
    tool_system, _, _ = prompt_builder.build_tooling(
        [{"role": "user", "content": "help"}],
        has_file=True,
        context_payload={"_tool_capability_mode": "full"},
    )

    # Gateway tools always visible
    assert "check_anki_connectivity" in tool_system
    assert "get_toc" in tool_system
    assert "get_book_marks" in tool_system
    # Cascaded tools hidden until gateway called
    assert "delete_anki_decks" not in tool_system
    assert "edit_toc" not in tool_system
    assert "update_mark_style" not in tool_system


# ── Scenario 8: Multiple Intent Keywords ──

def test_scenario_multiple_intents_activate_multiple_groups(prompt_builder):
    """User mentions both Anki and TOC → both groups activate.

    Note: "帮助" (help) is not a mark_edit keyword, so MARK_EDIT stays hidden.
    """
    tool_system, _, _ = prompt_builder.build_tooling(
        [{"role": "user", "content": "帮我从anki牌组导出单词，然后整理目录大纲"}],
        has_file=True,
        context_payload={"_tool_capability_mode": "manual"},
    )

    assert "read_anki_deck_cards" in tool_system  # ANKI: "anki" + "牌组"
    assert "edit_toc" in tool_system  # TOC: "目录" + "大纲"
    assert "update_mark_style" not in tool_system  # MARK_EDIT not activated


# ── Scenario 9: Empty State → No Cascaded Tools ──

def test_scenario_no_cascade_state_no_cascaded_tools(prompt_builder):
    """Without cascade state or intent keywords, no cascaded tools are visible."""
    tool_system, _, _ = prompt_builder.build_tooling(
        [{"role": "user", "content": "hello"}],
        has_file=True,
        context_payload={"_tool_capability_mode": "manual"},
    )

    cascaded_present = [
        name for name, spec in tool_system.items()
        if getattr(spec, "loading", "always") == "cascaded"
    ]
    assert len(cascaded_present) == 0, (
        f"Cascaded tools should not be present without activation: {cascaded_present}"
    )


# ── Scenario 10: Resource Directory Auto-Activation ──

def test_scenario_resource_directory_auto_activates(prompt_builder):
    """If resource_directory is configured, resource group auto-activates."""
    # Override mock repo to return enabled resource directory
    svc = prompt_builder.service
    original_get = svc.repository.get_resource_directory

    def mock_get_resource_directory(fp):
        return "/tmp/resources", True

    svc.repository.get_resource_directory = mock_get_resource_directory

    try:
        tool_system, _, _ = prompt_builder.build_tooling(
            [{"role": "user", "content": "hello"}],
            has_file=True,
            context_payload={
                "_tool_capability_mode": "manual",
                "filepath": "/tmp/test.pdf",
            },
        )
        assert "read_resource_file" in tool_system
        assert "write_resource_file" in tool_system
        assert "search_resource_files" in tool_system
        assert "delete_resource_file" in tool_system
    finally:
        svc.repository.get_resource_directory = original_get
