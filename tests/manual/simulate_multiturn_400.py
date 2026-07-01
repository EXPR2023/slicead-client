#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Simulate a multi-turn conversation with tool execution to reproduce HTTP 400.

This script replicates the EXACT message flow of the real app:
1. Build tools via PromptBuilder (identical to real app)
2. Simulate multiple rounds of LLM responses with tool calls
3. Build messages the same way tool_runtime does (including reasoning_content)
4. Run through normalize_messages_for_api
5. Run through adapter.build_request
6. Send through LlmClient.stream_sse (which now dumps payload to file)
"""

import json, os, sys, urllib.request, urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

def load_config():
    active_file = os.path.expanduser("~/.slicead_reader/active_profile.json")
    profile_id = "321"
    try:
        with open(active_file, "r") as f:
            profile_id = json.load(f).get("active_profile_id", "321")
    except Exception:
        pass
    lib_path = os.path.expanduser(f"~/.slicead_reader/profiles/{profile_id}/library.json")
    with open(lib_path, "r", encoding="utf-8") as f:
        llm = json.load(f)["settings"]["llm"]
    byok = llm.get("byok_enabled", False)
    return {
        "api_key": llm.get("byok_api_key", "") if byok else (llm.get("copilot_token", "") or llm.get("api_key", "")),
        "base_url": llm.get("byok_base_url", "") if byok else llm.get("api_base_url", ""),
        "model": llm.get("byok_model", "") if byok else llm.get("model", ""),
    }


def simulate_multi_turn_messages():
    """Build messages exactly as they would look after multiple tool execution rounds.

    This replicates what tool_runtime.request_with_tool_loop_via_events produces
    after several rounds of:
      user -> assistant(tool_calls) -> tool_result -> assistant -> user -> ...
    """
    from slicead.application.llm.llm_tools import build_explain_tool_system, ToolRegistry
    from slicead.application.llm.prompt_builder import PromptBuilder

    class _MockRepo:
        def get_resource_directory(self, fp):
            return None, False
        def get_llm_settings(self):
            return type("S", (), {"tool_capability_mode": "manual"})()

    class _MockService:
        repository = _MockRepo()
        PARALLEL_SAFE_TOOLS_FALLBACK = set()
        def _build_explain_tool_system(self, has_file=True):
            return build_explain_tool_system(has_file=has_file)
        def _build_exam_tool_system(self):
            from slicead.application.llm.llm_tools import build_exam_tool_system
            return build_exam_tool_system()
        def _tool_schemas_from_system(self, ts):
            return ToolRegistry().to_api_schemas(ts)

    svc = _MockService()
    pb = PromptBuilder(svc)
    _, schemas, _ = pb.build_tooling(
        [{"role": "user", "content": "Hello"}],
        has_file=True,
        context_payload={"_tool_capability_mode": "manual"},
    )

    # Build realistic multi-turn conversation messages
    # Simulating 5 rounds of tool execution
    messages = []

    # System prompt (from prepare_conversation_context)
    messages.append({
        "role": "system",
        "content": "You are a reading assistant. You can use tools to help the user read and analyze documents. Respond in the user's language."
    })

    # Round 1: User asks about current page
    messages.append({"role": "user", "content": "我现在在哪一页？"})
    messages.append({
        "role": "assistant", "content": "",
        "reasoning_content": "用户想知道当前阅读位置，我需要调用 get_current_page 工具。",
        "tool_calls": [{
            "id": "call_r1",
            "type": "function",
            "function": {"name": "get_current_page", "arguments": "{}"}
        }]
    })
    messages.append({
        "role": "tool", "tool_call_id": "call_r1",
        "content": '{"page": 42, "total_pages": 300}'
    })
    messages.append({
        "role": "assistant",
        "content": "您当前在第 42 页，全书共 300 页。",
    })

    # Round 2: User asks to search
    messages.append({"role": "user", "content": "搜索一下'量子力学'"})
    messages.append({
        "role": "assistant", "content": "",
        "reasoning_content": "用户想搜索量子力学相关内容。",
        "tool_calls": [{
            "id": "call_r2",
            "type": "function",
            "function": {"name": "search_book_text", "arguments": '{"query": "量子力学", "max_results": 5}'}
        }]
    })
    messages.append({
        "role": "tool", "tool_call_id": "call_r2",
        "content": '{"total_hits": 12, "results": [{"page": 15, "snippet": "量子力学是研究微观粒子..."}, {"page": 42, "snippet": "在量子力学中，波函数..."}, {"page": 88, "snippet": "量子力学的基本假设包括..."}]}'
    })
    messages.append({
        "role": "assistant",
        "content": "找到 12 处相关结果，主要分布在第 15、42、88 页。需要我阅读其中某一页吗？",
    })

    # Round 3: User asks to read a page
    messages.append({"role": "user", "content": "阅读第 15 页"})
    messages.append({
        "role": "assistant", "content": "",
        "reasoning_content": "用户想阅读第15页的内容。",
        "tool_calls": [{
            "id": "call_r3",
            "type": "function",
            "function": {"name": "read_page_text", "arguments": '{"page": 15}'}
        }]
    })
    messages.append({
        "role": "tool", "tool_call_id": "call_r3",
        "content": "第15页内容：\n\n量子力学是研究微观粒子运动规律的物理学分支。它与经典力学的主要区别在于..."
    })
    messages.append({
        "role": "assistant",
        "content": "第15页介绍了量子力学的基本概念，包括它与经典力学的区别。",
    })

    # Round 4: Multiple tool calls in one response (simulating parallel tool execution)
    messages.append({"role": "user", "content": "同时检查第42页和搜索'波函数'"})
    messages.append({
        "role": "assistant", "content": "",
        "reasoning_content": "用户要求同时执行两个操作。",
        "tool_calls": [
            {
                "id": "call_r4a",
                "type": "function",
                "function": {"name": "read_page_text", "arguments": '{"page": 42}'}
            },
            {
                "id": "call_r4b",
                "type": "function",
                "function": {"name": "search_book_text", "arguments": '{"query": "波函数"}'}
            }
        ]
    })
    messages.append({
        "role": "tool", "tool_call_id": "call_r4a",
        "content": "第42页内容：\n\n波函数是量子力学中描述粒子状态的基本数学工具..."
    })
    messages.append({
        "role": "tool", "tool_call_id": "call_r4b",
        "content": '{"total_hits": 8, "results": [{"page": 42, "snippet": "波函数用希腊字母ψ表示..."}, {"page": 55, "snippet": "波函数的坍缩是..."}]}'
    })
    messages.append({
        "role": "assistant",
        "content": "第42页详细介绍了波函数的概念。另外搜索到8处波函数相关结果，主要在第42和55页。",
    })

    # Round 5: User asks about marks/bookmarks
    messages.append({"role": "user", "content": "查看我的标记"})
    messages.append({
        "role": "assistant", "content": "",
        "reasoning_content": "用户想看书籍标记。",
        "tool_calls": [{
            "id": "call_r5",
            "type": "function",
            "function": {"name": "get_book_marks", "arguments": '{"max_results": 10}'}
        }]
    })
    messages.append({
        "role": "tool", "tool_call_id": "call_r5",
        "content": '{"marks": [{"id": 1, "type": "highlight", "page": 15, "color": "yellow"}, {"id": 2, "type": "underline", "page": 42, "color": "red"}]}'
    })
    messages.append({
        "role": "assistant",
        "content": "您有2个标记：第15页的黄色高亮和第42页的红色下划线。",
    })

    # Current user message (the one about to be sent)
    messages.append({"role": "user", "content": "总结一下我们讨论过的所有内容"})

    return messages, schemas


def send_via_real_code_path(messages, schemas, config):
    """Send using the exact same code path as the real app."""
    from slicead.infrastructure.llm_client import LlmClient
    from slicead.infrastructure.provider_adapter import ChatRequest
    from slicead.infrastructure.provider_router import ProviderRouter
    from slicead.infrastructure.adapter_registry import get_adapter_registry, init_adapters
    from slicead.application.llm.message_normalizer import normalize_messages_for_api

    # Init adapters (same as app startup)
    registry = init_adapters()

    # Resolve adapter (same as chat_via_router)
    base_url = config["base_url"]
    model = config["model"]
    api_key = config["api_key"]

    router = ProviderRouter(registry)
    adapter = router.resolve_adapter(None, base_url, model)

    # Inject base_url and api_key (same as provider_router.execute lines 64-65)
    adapter._base_url = base_url
    adapter._api_key = api_key

    # Normalize messages (same as chat_via_router line 4092)
    provider_name = adapter.name
    normalized_messages = normalize_messages_for_api(messages, provider=provider_name)

    # Build request (same as adapter.build_request)
    req = ChatRequest(
        messages=normalized_messages,
        tools=schemas,
        stream=True,
        max_tokens=200,
    )
    url, payload, headers = adapter.build_request(req, model)

    print(f"Provider: {adapter.name}")
    print(f"Model: {model}")
    print(f"URL: {url}")
    print(f"Messages: {len(normalized_messages)}")
    print(f"Tools: {len(schemas)}")
    print(f"Payload keys: {list(payload.keys())}")

    # Print message role sequence for diagnosis
    print("\nMessage roles:")
    for i, m in enumerate(payload.get("messages", [])):
        role = m.get("role", "?")
        content = m.get("content", "")
        tc = m.get("tool_calls")
        rc = m.get("reasoning_content")
        extras = []
        if tc:
            extras.append(f"tc={len(tc)}")
        if rc:
            extras.append(f"reasoning={len(str(rc))}ch")
        if isinstance(content, list):
            extras.append(f"content_blocks={[b.get('type','?') for b in content]}")
        elif isinstance(content, str):
            extras.append(f"content={len(content)}ch")
        elif content is None:
            extras.append("content=None")
        print(f"  [{i}] {role}: {', '.join(extras)}")

    # Send via LlmClient.stream_sse (which will dump payload to file)
    client = LlmClient()

    # Headers are already set by adapter.build_request
    headers["Connection"] = "close"

    print(f"\nSending streaming request...")
    try:
        events = list(client.stream_sse(url, payload, headers, timeout_seconds=30))
        print(f"  SUCCESS: Received {len(events)} SSE events")

        # Parse first few events to show response
        for event_data in events[:3]:
            try:
                evt = json.loads(event_data)
                choices = evt.get("choices", [])
                if choices:
                    delta = choices[0].get("delta", {})
                    content = delta.get("content", "")
                    if content:
                        print(f"  Response: {content[:100]}")
                        break
            except Exception:
                pass
        return True
    except RuntimeError as exc:
        msg = str(exc)
        print(f"  FAILED: {msg[:500]}")
        return False
    except Exception as exc:
        print(f"  ERROR: {exc}")
        return False


def main():
    config = load_config()
    print(f"Config: model={config['model']}, base_url={config['base_url']}")
    print(f"API key: {'present' if config['api_key'] else 'MISSING'}")

    if not config["api_key"]:
        print("Cannot test without API key")
        return 1

    messages, schemas = simulate_multi_turn_messages()
    print(f"\nSimulated {len(messages)} messages across 5 tool execution rounds")
    print(f"Tools: {len(schemas)}")

    success = send_via_real_code_path(messages, schemas, config)

    if success:
        print("\nNo 400 error reproduced with this conversation.")
        print("The error may require a specific conversation state that differs from this simulation.")
        print("Check slicead/last_request_payload.json for the actual failing payload when the error occurs.")
    else:
        print("\n400 error reproduced! Check slicead/last_request_payload.json for the failing payload.")
        print("Run: python tests/manual/analyze_400_payload.py")

    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
