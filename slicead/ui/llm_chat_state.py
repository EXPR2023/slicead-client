from dataclasses import dataclass, field
from typing import Any

# 04.2: 消息历史上限
MAX_HISTORY_MESSAGES = 100


@dataclass
class LlmChatState:
    conversation_mode: str = "default"
    selected_text: str = ""
    context_payload: dict[str, Any] = field(default_factory=dict)
    session_memory: dict[str, Any] = field(default_factory=dict)
    messages: list[dict[str, Any]] = field(default_factory=list)
    display_messages: list[dict[str, Any]] = field(default_factory=list)
    draft_input: str = ""
    scroll_anchor: int = 0
    latest_explanation: str = ""
    source_references: list[dict[str, Any]] = field(default_factory=list)
    session_filepath: str = ""
    session_key: str = ""
    # 04.5: session_id 精确恢复
    session_id: str = ""
    review_results_csv_path: str = ""
    reference_material_paths: list[str] = field(default_factory=list)
    review_queue: list[dict[str, Any]] = field(default_factory=list)
    review_queue_index: int = 0
    review_queue_book: str = ""
    review_item_results: dict[str, str] = field(default_factory=dict)
    review_anki_snapshot: dict[str, Any] = field(default_factory=dict)
    pending_actions: list[dict[str, Any]] = field(default_factory=list)
    selected_chat_model: str = ""

    def enforce_history_bound(self) -> int:
        """04.2: 消息历史有界管理。超过上限时截断旧消息。返回截断数。

        截断时确保不产生孤儿 tool_result：
        - 如果截断后首条消息是 role="tool"，则继续向前删除，
          直到找到对应的 assistant+tool_calls 或遇到 user 消息。
        - 防止发送给 API 时触发 400 错误：
          "Messages with role 'tool' must be a response to a preceding message with 'tool_calls'"
        """
        if len(self.messages) <= MAX_HISTORY_MESSAGES:
            return 0
        overflow = len(self.messages) - MAX_HISTORY_MESSAGES
        # 保留最近 MAX_HISTORY_MESSAGES 条
        self.messages = self.messages[-MAX_HISTORY_MESSAGES:]
        # display_messages 同步截断
        if len(self.display_messages) > MAX_HISTORY_MESSAGES:
            self.display_messages = self.display_messages[-MAX_HISTORY_MESSAGES:]

        # 清理截断产生的孤儿 tool_result
        removed = self._strip_orphan_tool_results()
        return overflow + removed

    def _strip_orphan_tool_results(self) -> int:
        """移除消息列表开头的孤儿 tool_result。

        当消息历史截断导致 assistant+tool_calls 消息被丢弃，
        而对应的 tool 消息保留时，这些 tool 消息会成为"孤儿"。
        API 要求每个 role="tool" 消息必须有前置的 assistant+tool_calls。

        从列表头部开始，凡是 role="tool" 且无法在前面找到
        对应 tool_call_id 的 assistant 消息，就删除。
        遇到第一条合法消息后停止。

        Returns:
            移除的消息数。
        """
        removed = 0
        while self.messages:
            first = self.messages[0]
            if not isinstance(first, dict):
                self.messages.pop(0)
                removed += 1
                continue
            if first.get("role") != "tool":
                break

            tc_id = str(first.get("tool_call_id", "") or "")
            if not tc_id:
                # 无 tool_call_id 的 tool 消息 → 本身非法，删除
                self.messages.pop(0)
                removed += 1
                continue

            # 检查前面是否有对应的 assistant+tool_calls
            # 由于这是第一条消息，前面没有任何消息，必定是孤儿
            self.messages.pop(0)
            removed += 1
        return removed
