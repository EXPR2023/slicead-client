"""测试 check_permissions 的 prompt 层过滤。

验证 PromptBuilder 在构建工具列表时调用 permission_engine.check_permission。
"""

from unittest.mock import MagicMock, patch
import pytest
from dataclasses import dataclass


@dataclass(frozen=True)
class MockPolicy:
    readonly: bool = True
    parallel_safe: bool = False
    destructive: bool = False

    def is_readonly_for_input(self, args):
        return self.readonly

    def is_destructive_for_input(self, args):
        return self.destructive


@dataclass
class MockToolSpec:
    name: str
    description: str = ""
    policy: MockPolicy = None

    def __post_init__(self):
        if self.policy is None:
            self.policy = MockPolicy()


def test_prompt_builder_with_permission_engine():
    """测试 PromptBuilder 接收 permission_engine 参数"""
    from slicead.application.llm.prompt_builder import PromptBuilder

    mock_service = MagicMock()
    mock_permission_engine = MagicMock()

    builder = PromptBuilder(mock_service, permission_engine=mock_permission_engine)
    assert builder.permission_engine is mock_permission_engine


def test_prompt_builder_without_permission_engine():
    """测试没有 permission_engine 时 PromptBuilder 正常工作"""
    from slicead.application.llm.prompt_builder import PromptBuilder

    mock_service = MagicMock()

    builder = PromptBuilder(mock_service)
    assert builder.permission_engine is None


def test_permission_engine_filters_denied_tools():
    """测试权限引擎过滤被 deny 的工具"""
    from slicead.application.llm.permission_engine import PermissionEngine, PermissionBehavior, PermissionDecision, PermissionRule, PermissionRuleSource

    engine = PermissionEngine()
    engine.add_rule(PermissionRule(
        tool_name="dangerous_tool",
        behavior=PermissionBehavior.DENY,
        source=PermissionRuleSource.USER,
        reason="安全限制",
    ))

    # 检查被拒绝的工具
    decision = engine.check_permission("dangerous_tool")
    assert decision.behavior == PermissionBehavior.DENY

    # 检查被允许的工具
    decision = engine.check_permission("safe_tool")
    assert decision.behavior == PermissionBehavior.ALLOW


def test_permission_engine_wildcard_deny():
    """测试权限引擎通配符拒绝"""
    from slicead.application.llm.permission_engine import PermissionEngine, PermissionBehavior, PermissionRule, PermissionRuleSource

    engine = PermissionEngine()
    engine.add_rule(PermissionRule(
        tool_name="delete_*",
        behavior=PermissionBehavior.DENY,
        source=PermissionRuleSource.USER,
    ))

    # 检查通配符匹配
    decision = engine.check_permission("delete_anki_decks")
    assert decision.behavior == PermissionBehavior.DENY

    decision = engine.check_permission("delete_anki_notes")
    assert decision.behavior == PermissionBehavior.DENY

    # 检查不匹配的工具
    decision = engine.check_permission("get_current_page")
    assert decision.behavior == PermissionBehavior.ALLOW


def test_prompt_builder_build_tooling_with_permission_filter():
    """测试 build_tooling 方法中的权限过滤"""
    from slicead.application.llm.prompt_builder import PromptBuilder
    from slicead.application.llm.permission_engine import PermissionEngine, PermissionBehavior, PermissionRule, PermissionRuleSource

    # 创建 mock service
    mock_service = MagicMock()
    mock_service.PARALLEL_SAFE_TOOLS_FALLBACK = {"get_current_page"}

    # 创建工具系统
    safe_tool = MockToolSpec(name="get_current_page", policy=MockPolicy(readonly=True, parallel_safe=True))
    dangerous_tool = MockToolSpec(name="delete_anki_decks", policy=MockPolicy(readonly=False, destructive=True))

    mock_service._build_explain_tool_system.return_value = {
        "get_current_page": safe_tool,
        "delete_anki_decks": dangerous_tool,
    }
    mock_service._tool_schemas_from_system.return_value = [
        {"type": "function", "function": {"name": "get_current_page"}},
    ]

    # 创建权限引擎
    permission_engine = PermissionEngine()
    permission_engine.add_rule(PermissionRule(
        tool_name="delete_anki_decks",
        behavior=PermissionBehavior.DENY,
        source=PermissionRuleSource.USER,
        reason="安全限制",
    ))

    # 创建 PromptBuilder
    builder = PromptBuilder(mock_service, permission_engine=permission_engine)

    # 调用 build_tooling
    context_payload = {"_tool_capability_mode": "full"}
    tool_system, tools, parallel_safe = builder.build_tooling(
        messages=[],
        has_file=True,
        context_payload=context_payload,
    )

    # 验证 delete_anki_decks 被过滤
    assert "get_current_page" in tool_system
    assert "delete_anki_decks" not in tool_system


def test_prompt_builder_build_tooling_without_permission_engine():
    """测试没有权限引擎时 build_tooling 正常工作"""
    from slicead.application.llm.prompt_builder import PromptBuilder

    # 创建 mock service
    mock_service = MagicMock()
    mock_service.PARALLEL_SAFE_TOOLS_FALLBACK = {"get_current_page"}

    # 创建工具系统
    safe_tool = MockToolSpec(name="get_current_page", policy=MockPolicy(readonly=True, parallel_safe=True))
    mutating_tool = MockToolSpec(name="add_bookmark", policy=MockPolicy(readonly=False, parallel_safe=False))

    mock_service._build_explain_tool_system.return_value = {
        "get_current_page": safe_tool,
        "add_bookmark": mutating_tool,
    }
    mock_service._tool_schemas_from_system.return_value = [
        {"type": "function", "function": {"name": "get_current_page"}},
        {"type": "function", "function": {"name": "add_bookmark"}},
    ]

    # 创建 PromptBuilder（不传 permission_engine）
    builder = PromptBuilder(mock_service)

    # 调用 build_tooling
    context_payload = {"_tool_capability_mode": "full"}
    tool_system, tools, parallel_safe = builder.build_tooling(
        messages=[],
        has_file=True,
        context_payload=context_payload,
    )

    # 验证所有工具都在（full 模式）
    assert "get_current_page" in tool_system
    assert "add_bookmark" in tool_system


def test_prompt_builder_records_restricted_reasons():
    """测试 PromptBuilder 记录拒绝原因"""
    from slicead.application.llm.prompt_builder import PromptBuilder
    from slicead.application.llm.permission_engine import PermissionEngine, PermissionBehavior, PermissionRule, PermissionRuleSource

    # 创建 mock service
    mock_service = MagicMock()
    mock_service.PARALLEL_SAFE_TOOLS_FALLBACK = {"get_current_page"}

    # 创建工具系统
    safe_tool = MockToolSpec(name="get_current_page", policy=MockPolicy(readonly=True, parallel_safe=True))
    dangerous_tool = MockToolSpec(name="delete_anki_decks", policy=MockPolicy(readonly=False, destructive=True))

    mock_service._build_explain_tool_system.return_value = {
        "get_current_page": safe_tool,
        "delete_anki_decks": dangerous_tool,
    }
    mock_service._tool_schemas_from_system.return_value = [
        {"type": "function", "function": {"name": "get_current_page"}},
    ]

    # 创建权限引擎
    permission_engine = PermissionEngine()
    permission_engine.add_rule(PermissionRule(
        tool_name="delete_anki_decks",
        behavior=PermissionBehavior.DENY,
        source=PermissionRuleSource.USER,
        reason="安全限制",
    ))

    # 创建 PromptBuilder
    builder = PromptBuilder(mock_service, permission_engine=permission_engine)

    # 调用 build_tooling
    context_payload = {"_tool_capability_mode": "full"}
    tool_system, tools, parallel_safe = builder.build_tooling(
        messages=[],
        has_file=True,
        context_payload=context_payload,
    )

    # 验证 restricted_reasons 记录在 context_payload 中
    assert "_restricted_tools" in context_payload
    restricted_tools = context_payload["_restricted_tools"]
    assert any(item["name"] == "delete_anki_decks" for item in restricted_tools)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
