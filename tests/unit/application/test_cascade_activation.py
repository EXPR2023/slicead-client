"""Unit tests for Phase 5: Cascade-Activated Tool On-Demand Loading."""

import pytest

from slicead.application.llm.llm_tools import (
    CASCADE_GROUPS,
    LARGE_OUTPUT_TOOLS,
    MEDIUM_OUTPUT_TOOLS,
    SMALL_OUTPUT_TOOLS,
    LlmToolSpec,
    LlmToolPolicy,
    ToolRegistry,
    _CascadeActivationState,
    _check_cascade_trigger,
    _classify_tool_output,
    build_explain_tool_system,
    build_resource_tool_system,
)


# ── 5.1: Tool Grouping ──

def test_cascade_groups_all_have_required_keys():
    """Every cascade group must have gateway, cascaded, and intent_keywords."""
    for gname, gdef in CASCADE_GROUPS.items():
        assert "gateway" in gdef, f"{gname} missing 'gateway'"
        assert isinstance(gdef["gateway"], str) and gdef["gateway"]
        assert "cascaded" in gdef, f"{gname} missing 'cascaded'"
        assert isinstance(gdef["cascaded"], list) and len(gdef["cascaded"]) > 0
        assert "intent_keywords" in gdef, f"{gname} missing 'intent_keywords'"


def test_cascade_groups_gateways_are_unique():
    """No tool should be a gateway for more than one group."""
    gateways = [gdef["gateway"] for gdef in CASCADE_GROUPS.values()]
    assert len(gateways) == len(set(gateways)), f"Duplicate gateways: {gateways}"


def test_cascade_groups_cascaded_are_disjoint():
    """No tool should be cascaded in more than one group."""
    all_cascaded: list[str] = []
    for gdef in CASCADE_GROUPS.values():
        all_cascaded.extend(gdef["cascaded"])
    assert len(all_cascaded) == len(set(all_cascaded)), (
        f"Overlapping cascaded tools: {set(t for t in all_cascaded if all_cascaded.count(t) > 1)}"
    )


def test_cascade_gateway_not_in_cascaded():
    """No gateway should appear in its own cascaded list."""
    for gname, gdef in CASCADE_GROUPS.items():
        assert gdef["gateway"] not in gdef["cascaded"], (
            f"{gname}: gateway {gdef['gateway']} is also in cascaded list"
        )


# ── 5.2: LlmToolSpec Cascade Fields ──

def test_llm_tool_spec_has_cascade_fields():
    """LlmToolSpec must have loading, cascade_group, cascade_gateway_of, cascade_activated_by."""
    spec = LlmToolSpec(
        name="test", description="test", parameters={},
        loading="cascaded", cascade_group="anki", cascade_activated_by="check_anki_connectivity",
    )
    assert spec.loading == "cascaded"
    assert spec.cascade_group == "anki"
    assert spec.cascade_activated_by == "check_anki_connectivity"
    assert spec.cascade_gateway_of is None  # cascaded tools don't have gateway_of

    spec2 = LlmToolSpec(
        name="test_gw", description="test", parameters={},
        loading="gateway", cascade_group="anki",
        cascade_gateway_of=["tool_a", "tool_b"],
    )
    assert spec2.loading == "gateway"
    assert spec2.cascade_gateway_of == ["tool_a", "tool_b"]


def test_all_explain_tools_have_loading():
    """Every tool in build_explain_tool_system must have a valid loading attribute."""
    tools = build_explain_tool_system(has_file=True)
    for name, spec in tools.items():
        loading = getattr(spec, "loading", "always")
        assert loading in ("always", "gateway", "cascaded"), (
            f"{name}: invalid loading={loading}"
        )


def test_all_resource_tools_have_loading():
    """Every tool in build_resource_tool_system must have a valid loading attribute."""
    tools = build_resource_tool_system()
    for name, spec in tools.items():
        loading = getattr(spec, "loading", "always")
        assert loading in ("always", "gateway", "cascaded"), (
            f"{name}: invalid loading={loading}"
        )


def test_gateway_tools_have_cascade_gateway_of():
    """Gateway tools must have cascade_gateway_of set."""
    tools = build_explain_tool_system(has_file=True)
    for name, spec in tools.items():
        if getattr(spec, "loading", "always") == "gateway":
            gw_of = getattr(spec, "cascade_gateway_of", None)
            assert gw_of is not None, f"Gateway {name} missing cascade_gateway_of"
            assert len(gw_of) > 0, f"Gateway {name} has empty cascade_gateway_of"


def test_cascaded_tools_have_cascade_activated_by():
    """Cascaded tools must have cascade_activated_by set."""
    tools = build_explain_tool_system(has_file=True)
    for name, spec in tools.items():
        if getattr(spec, "loading", "always") == "cascaded":
            activated_by = getattr(spec, "cascade_activated_by", "")
            assert activated_by, f"Cascaded {name} missing cascade_activated_by"


# ── 5.3: _CascadeActivationState ──

def test_cascade_activation_state_empty():
    """New state has no activated groups or tools."""
    state = _CascadeActivationState()
    assert len(state.activated_groups) == 0
    assert len(state.activated_tools) == 0
    assert not state.is_tool_active("any_tool")


def test_cascade_activation_state_mark_group():
    """mark_group_activated adds group and all tools."""
    state = _CascadeActivationState()
    tools = ["t1", "t2", "t3"]
    state.mark_group_activated("test_group", tools)
    assert "test_group" in state.activated_groups
    for t in tools:
        assert state.is_tool_active(t)
    assert not state.is_tool_active("other_tool")


def test_cascade_activation_state_multiple_groups():
    """Can activate multiple groups independently."""
    state = _CascadeActivationState()
    state.mark_group_activated("anki", CASCADE_GROUPS["anki"]["cascaded"])
    state.mark_group_activated("toc", CASCADE_GROUPS["toc"]["cascaded"])
    assert "anki" in state.activated_groups
    assert "toc" in state.activated_groups
    assert state.is_tool_active("read_anki_deck_cards")
    assert state.is_tool_active("edit_toc")
    assert not state.is_tool_active("update_mark_style")  # mark_edit not activated


# ── 5.4: _check_cascade_trigger ──

def test_check_cascade_trigger_anki_ok():
    """check_anki_connectivity with ok:true triggers anki group."""
    state = _CascadeActivationState()
    group, tools = _check_cascade_trigger(
        "check_anki_connectivity", '{"ok": true}', state,
    )
    assert group == "anki"
    assert len(tools) == 9
    assert "read_anki_deck_cards" in tools


def test_check_cascade_trigger_anki_fail():
    """check_anki_connectivity with ok:false does NOT trigger (gateway condition)."""
    state = _CascadeActivationState()
    group, tools = _check_cascade_trigger(
        "check_anki_connectivity", '{"ok": false}', state,
    )
    assert group is None
    assert tools is None


def test_check_cascade_trigger_anki_already_activated():
    """Gateway does not trigger again if group already activated."""
    state = _CascadeActivationState()
    state.mark_group_activated("anki", CASCADE_GROUPS["anki"]["cascaded"])
    group, tools = _check_cascade_trigger(
        "check_anki_connectivity", '{"ok": true}', state,
    )
    assert group is None  # already active, no trigger


def test_check_cascade_trigger_toc_no_condition():
    """get_toc triggers without any result condition."""
    state = _CascadeActivationState()
    group, tools = _check_cascade_trigger(
        "get_toc", '{"ok": true, "toc": []}', state,
    )
    assert group == "toc"
    assert len(tools) == 7


def test_check_cascade_trigger_toc_even_with_error():
    """get_toc triggers even with error result (no condition check)."""
    state = _CascadeActivationState()
    group, tools = _check_cascade_trigger(
        "get_toc", '{"ok": false, "error": "no toc found"}', state,
    )
    assert group == "toc"


def test_check_cascade_trigger_mark_edit():
    """get_book_marks triggers mark_edit group."""
    state = _CascadeActivationState()
    group, tools = _check_cascade_trigger(
        "get_book_marks", '{"marks": []}', state,
    )
    assert group == "mark_edit"
    assert len(tools) == 8
    assert "update_mark_style" in tools
    assert "set_guided_focus_mark" in tools


def test_check_cascade_trigger_non_gateway():
    """Non-gateway tools do not trigger anything."""
    state = _CascadeActivationState()
    group, tools = _check_cascade_trigger(
        "read_page_text", "some content", state,
    )
    assert group is None
    assert tools is None


def test_check_cascade_trigger_resource():
    """list_resource_files triggers resource group."""
    state = _CascadeActivationState()
    group, tools = _check_cascade_trigger(
        "list_resource_files", '{"files": []}', state,
    )
    assert group == "resource"
    assert len(tools) == 4


# ── 5.3: ToolRegistry.filter_by_cascade ──

def test_registry_filter_by_cascade_keep_always():
    """Always-loaded tools survive cascade filtering."""
    registry = ToolRegistry()
    registry.register(LlmToolSpec(name="always_tool", description="", parameters={}, loading="always"))
    registry.register(LlmToolSpec(name="cascaded_tool", description="", parameters={}, loading="cascaded", cascade_group="anki", cascade_activated_by="check_anki_connectivity"))

    state = _CascadeActivationState()
    filtered = registry.filter_by_cascade(registry._tools, state)
    assert "always_tool" in filtered
    assert "cascaded_tool" not in filtered  # not activated


def test_registry_filter_by_cascade_keep_gateway():
    """Gateway tools survive cascade filtering."""
    registry = ToolRegistry()
    registry.register(LlmToolSpec(name="gw_tool", description="", parameters={}, loading="gateway", cascade_group="anki", cascade_gateway_of=["a"]))

    state = _CascadeActivationState()
    filtered = registry.filter_by_cascade(registry._tools, state)
    assert "gw_tool" in filtered


def test_registry_filter_by_cascade_keep_activated():
    """Activated cascaded tools survive filtering."""
    registry = ToolRegistry()
    registry.register(LlmToolSpec(name="cascaded_tool", description="", parameters={}, loading="cascaded", cascade_group="anki", cascade_activated_by="check_anki_connectivity"))

    state = _CascadeActivationState()
    state.mark_group_activated("anki", ["cascaded_tool"])
    filtered = registry.filter_by_cascade(registry._tools, state)
    assert "cascaded_tool" in filtered


def test_registry_filter_by_cascade_handles_none_state():
    """None cascade state keeps always + gateway, drops cascaded."""
    registry = ToolRegistry()
    registry.register(LlmToolSpec(name="always_tool", description="", parameters={}, loading="always"))
    registry.register(LlmToolSpec(name="gw_tool", description="", parameters={}, loading="gateway", cascade_group="anki", cascade_gateway_of=["a"]))
    registry.register(LlmToolSpec(name="cascaded_tool", description="", parameters={}, loading="cascaded", cascade_group="anki", cascade_activated_by="gw"))

    filtered = registry.filter_by_cascade(registry._tools, None)
    assert "always_tool" in filtered
    assert "gw_tool" in filtered
    assert "cascaded_tool" not in filtered


# ── Phase 1+2 integration: output_category + cascade ──

def test_output_category_and_cascade_coexist():
    """Tools can have both output_category and cascade fields."""
    spec = LlmToolSpec(
        name="read_anki_deck_cards", description="test", parameters={},
        output_category="large",
        loading="cascaded", cascade_group="anki", cascade_activated_by="check_anki_connectivity",
    )
    assert spec.output_category == "large"
    assert spec.loading == "cascaded"


def test_all_large_output_tools_are_valid():
    """All LARGE_OUTPUT_TOOLS exist in explain or resource tool systems."""
    explain = build_explain_tool_system(has_file=True)
    resource = build_resource_tool_system()
    all_tools = {**explain, **resource}
    for tool_name in LARGE_OUTPUT_TOOLS:
        assert tool_name in all_tools, f"{tool_name} in LARGE_OUTPUT_TOOLS but not defined"


def test_output_classification_consistency():
    """_classify_tool_output returns correct category for all tools."""
    explain = build_explain_tool_system(has_file=True)
    resource = build_resource_tool_system()
    for name, spec in {**explain, **resource}.items():
        expected = getattr(spec, "output_category", "small")
        actual = _classify_tool_output(name)
        assert expected == actual, f"{name}: expected {expected}, got {actual}"


# ── Classification sets are disjoint ──

def test_output_sets_are_disjoint():
    """LARGE, MEDIUM, SMALL sets must not overlap."""
    assert not (LARGE_OUTPUT_TOOLS & MEDIUM_OUTPUT_TOOLS)
    assert not (LARGE_OUTPUT_TOOLS & SMALL_OUTPUT_TOOLS)
    assert not (MEDIUM_OUTPUT_TOOLS & SMALL_OUTPUT_TOOLS)
