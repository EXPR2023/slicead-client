"""Tests for skill system: budget algorithm, new fields, fork/inline."""
from slicead.application.agent.skill_registry import (
    SkillRule,
    SkillRegistry,
    SkillSelection,
    render_skill_prompt_blocks,
)


# ── from_memory parses new fields ──

def test_from_memory_parses_new_fields():
    item = {
        "summary": "Test rule",
        "kind": "workflow",
        "priority": 90,
        "prompt_body": "## Steps\n1. Do this\n2. Do that",
        "when_to_use": "When user asks for help",
        "allowed_tools": ["read_page_text", "search_book_text"],
        "execution_mode": "fork",
    }
    rule = SkillRule.from_memory(item, scope="global", source_ref="test")
    assert rule is not None
    assert rule.prompt_body == "## Steps\n1. Do this\n2. Do that"
    assert rule.when_to_use == "When user asks for help"
    assert rule.allowed_tools == ["read_page_text", "search_book_text"]
    assert rule.execution_mode == "fork"


def test_from_memory_defaults():
    item = {"summary": "Simple rule"}
    rule = SkillRule.from_memory(item, scope="global", source_ref="test")
    assert rule is not None
    assert rule.prompt_body == ""
    assert rule.when_to_use == ""
    assert rule.allowed_tools == []
    assert rule.execution_mode == "inline"


def test_from_memory_invalid_execution_mode():
    item = {"summary": "test", "execution_mode": "parallel"}
    rule = SkillRule.from_memory(item, scope="global", source_ref="test")
    assert rule.execution_mode == "inline"


# ── from_local_package parses new fields ──

def test_from_local_package_parses_new_fields():
    item = {
        "summary": "Local rule",
        "kind": "convention",
        "priority": 80,
        "prompt_body": "Detailed instructions",
        "when_to_use": "On socratic mode",
        "allowed_tools": ["vector_search"],
        "execution_mode": "fork",
    }
    rule = SkillRule.from_local_package(item, package_id="test-pkg")
    assert rule is not None
    assert rule.prompt_body == "Detailed instructions"
    assert rule.when_to_use == "On socratic mode"
    assert rule.allowed_tools == ["vector_search"]
    assert rule.execution_mode == "fork"


# ── Token estimation ──

def test_estimate_rule_tokens():
    rule = SkillRule(
        id="t", scope="book", summary="A" * 100, kind="workflow", status="active",
        prompt_body="B" * 50, when_to_use="C" * 30, evidence="D" * 20,
    )
    tokens = SkillRegistry._estimate_rule_tokens(rule)
    # (100 + 50 + 30 + 20) / 2.5 + 6 = 86
    assert tokens >= 60, f"Too low: {tokens}"
    assert tokens <= 120, f"Too high: {tokens}"


def test_estimate_rule_tokens_minimal():
    rule = SkillRule(id="t", scope="book", summary="Hi", kind="workflow", status="active")
    tokens = SkillRegistry._estimate_rule_tokens(rule)
    assert tokens >= 1


# ── Budget algorithm ──

def test_budget_selects_more_than_hard_limit():
    rules = [
        SkillRule(
            id=f"rule-{i}", scope="book",
            summary=f"Rule {i} with some content " * 5,
            kind="workflow", status="active", priority=90 - i * 5,
        )
        for i in range(10)
    ]
    selection = SkillRegistry.select_rule_groups(
        book_rules=rules, global_rules=[], local_rules=[],
        context_window_tokens=128_000,
        max_book_rules=None,
    )
    # With ~62 tokens per rule and 512 token budget for book (40% of 1280),
    # should fit more than 4
    assert len(selection.book_rules) > 4, f"Expected >4, got {len(selection.book_rules)}"


def test_budget_small_context():
    rules = [
        SkillRule(
            id=f"rule-{i}", scope="book",
            summary=f"Rule {i} content " * 5,
            kind="workflow", status="active", priority=90 - i * 5,
        )
        for i in range(10)
    ]
    big = SkillRegistry.select_rule_groups(
        book_rules=rules, global_rules=[], local_rules=[],
        context_window_tokens=128_000, max_book_rules=None,
    )
    small = SkillRegistry.select_rule_groups(
        book_rules=rules, global_rules=[], local_rules=[],
        context_window_tokens=10_000, max_book_rules=None,
    )
    assert len(small.book_rules) < len(big.book_rules)


def test_budget_respects_priority():
    high = SkillRule(id="high", scope="book", summary="High priority " * 5,
                     kind="workflow", status="active", priority=99)
    low = SkillRule(id="low", scope="book", summary="Low priority " * 5,
                    kind="workflow", status="active", priority=10)
    selection = SkillRegistry.select_rule_groups(
        book_rules=[low, high], global_rules=[], local_rules=[],
        context_window_tokens=128_000, max_book_rules=None,
    )
    ids = [r.id for r in selection.book_rules]
    assert ids.index("high") < ids.index("low"), "High priority should come first"


def test_max_rules_safety_cap():
    """max_*_rules 作为可选安全兜底，在预算算法之后截断。"""
    rules = [
        SkillRule(id=f"r-{i}", scope="book", summary=f"Rule {i}",
                  kind="workflow", status="active", priority=90 - i)
        for i in range(10)
    ]
    selection = SkillRegistry.select_rule_groups(
        book_rules=rules, global_rules=[], local_rules=[],
        context_window_tokens=128_000,
        max_book_rules=3,
    )
    assert len(selection.book_rules) == 3


# ── Fork/inline separation ──

def test_fork_inline_separation():
    fork_rule = SkillRule(
        id="fork-1", scope="book", summary="Fork rule", kind="workflow",
        status="active", priority=90, execution_mode="fork",
    )
    inline_rule = SkillRule(
        id="inline-1", scope="book", summary="Inline rule", kind="workflow",
        status="active", priority=85, execution_mode="inline",
    )
    selection = SkillRegistry.select_rule_groups(
        book_rules=[fork_rule, inline_rule],
        global_rules=[], local_rules=[],
        context_window_tokens=128_000,
    )
    assert len(selection.fork_rules()) == 1
    assert len(selection.inline_rules()) == 1
    assert selection.fork_rules()[0].id == "fork-1"
    assert selection.inline_rules()[0].id == "inline-1"


def test_render_excludes_fork_rules():
    fork_rule = SkillRule(
        id="fork-1", scope="book", summary="Fork rule", kind="workflow",
        status="active", priority=90, execution_mode="fork",
    )
    inline_rule = SkillRule(
        id="inline-1", scope="book", summary="Inline rule", kind="workflow",
        status="active", priority=85, execution_mode="inline",
    )
    selection = SkillRegistry.select_rule_groups(
        book_rules=[fork_rule, inline_rule],
        global_rules=[], local_rules=[],
        context_window_tokens=128_000,
    )
    book_block, _ = render_skill_prompt_blocks(selection)
    assert "Fork rule" not in book_block
    assert "Inline rule" in book_block


# ── Allowed tools rendering ──

def test_allowed_tools_rendered():
    rule = SkillRule(
        id="t", scope="book", summary="Tool rule", kind="workflow",
        status="active", priority=90,
        allowed_tools=["read_page_text", "vector_search"],
    )
    selection = SkillRegistry.select_rule_groups(
        book_rules=[rule], global_rules=[], local_rules=[],
        context_window_tokens=128_000,
    )
    book_block, _ = render_skill_prompt_blocks(selection)
    assert "[可用工具]" in book_block
    assert "read_page_text" in book_block
    assert "vector_search" in book_block


# ── Prompt body rendering ──

def test_prompt_body_rendered():
    rule = SkillRule(
        id="t", scope="book", summary="Prompt rule", kind="workflow",
        status="active", priority=90,
        prompt_body="## Detailed Steps\n1. First\n2. Second",
    )
    selection = SkillRegistry.select_rule_groups(
        book_rules=[rule], global_rules=[], local_rules=[],
        context_window_tokens=128_000,
    )
    book_block, _ = render_skill_prompt_blocks(selection)
    assert "## Detailed Steps" in book_block


def test_when_to_use_rendered():
    rule = SkillRule(
        id="t", scope="book", summary="When rule", kind="workflow",
        status="active", priority=90,
        when_to_use="When user asks for help",
    )
    selection = SkillRegistry.select_rule_groups(
        book_rules=[rule], global_rules=[], local_rules=[],
        context_window_tokens=128_000,
    )
    book_block, _ = render_skill_prompt_blocks(selection)
    assert "[激活条件]" in book_block
    assert "When user asks for help" in book_block


# ── Budget redistribution (Stage 3) ──

def test_budget_redistribution():
    book_rules = [
        SkillRule(id=f"bk-{i}", scope="book", summary=f"Book rule {i} " * 3,
                  kind="workflow", status="active", priority=95 - i)
        for i in range(8)
    ]
    global_rules = [
        SkillRule(id="gl-1", scope="global", summary="Global rule",
                  kind="preference", status="active", priority=90),
    ]
    selection = SkillRegistry.select_rule_groups(
        book_rules=book_rules, global_rules=global_rules, local_rules=[],
        context_window_tokens=50_000,  # budget = 500 tokens
        max_book_rules=None, max_global_rules=None,
    )
    assert len(selection.global_rules) >= 1, "Global should get at least 1 rule"


# ── Local package with budget ──

def test_local_package_budget():
    from slicead.application.agent.skill_registry import SkillRegistry as SR
    pkg = {
        "id": "test-pkg",
        "name": "Test Package",
        "enabled": True,
        "rules": [
            {
                "summary": f"Local rule {i}",
                "kind": "workflow",
                "priority": 90 - i,
                "prompt_body": f"Detailed instructions for rule {i}",
                "allowed_tools": ["read_page_text"],
                "execution_mode": "fork" if i == 0 else "inline",
            }
            for i in range(6)
        ],
    }
    rules, diags = SR.normalize_local_package_payload(pkg, source_path="test.json")
    assert len(rules) == 6
    assert rules[0].execution_mode == "fork"
    assert rules[0].prompt_body == "Detailed instructions for rule 0"
    assert rules[0].allowed_tools == ["read_page_text"]
    assert rules[1].execution_mode == "inline"

    # Now test budget selection with these local rules
    selection = SR.select_rule_groups(
        book_rules=[], global_rules=[], local_rules=rules,
        context_window_tokens=20_000,
    )
    total = len(selection.all_rules())
    assert total > 0
    assert total <= 6
