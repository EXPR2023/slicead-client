#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Deep diagnostic: reproduce HTTP 400 with actual app config and edge cases."""

import json, os, sys, urllib.request, urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

def load_api_config():
    """Load API config from active profile."""
    active_file = os.path.expanduser("~/.slicead_reader/active_profile.json")
    profile_id = "__guest__"
    try:
        with open(active_file, "r") as f:
            profile_id = json.load(f).get("active_profile_id", "__guest__")
    except Exception:
        pass

    lib_path = os.path.expanduser(f"~/.slicead_reader/profiles/{profile_id}/library.json")
    if not os.path.exists(lib_path):
        lib_path = os.path.expanduser("~/.slicead_reader/library.json")

    with open(lib_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    llm = data["settings"]["llm"]

    byok_enabled = llm.get("byok_enabled", False)
    if byok_enabled:
        api_key = llm.get("byok_api_key", "")
        base_url = llm.get("byok_base_url", "")
        model = llm.get("byok_model", "")
    else:
        api_key = llm.get("copilot_token", "") or llm.get("api_key", "")
        base_url = llm.get("api_base_url", "")
        model = llm.get("model", "")

    return {
        "api_key": api_key,
        "base_url": base_url,
        "model": model,
        "profile_id": profile_id,
        "byok_enabled": byok_enabled,
    }


def build_url(base_url):
    """Build chat completions URL like the OpenAI adapter does."""
    base = base_url.rstrip("/")
    import urllib.parse
    hostname = (urllib.parse.urlparse(base).hostname or "").lower()
    if hostname == "models.inference.ai.azure.com":
        return base + "/chat/completions"
    if base.endswith("/v1"):
        return base + "/chat/completions"
    return base + "/v1/chat/completions"


def build_tools():
    """Build tool schemas identically to the real app."""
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
    return schemas


def send_request(url, api_key, payload, label=""):
    """Send a request and report result."""
    data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=data_bytes,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "Connection": "close",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read(500).decode("utf-8", errors="replace")
            print(f"  [OK] Status 200, size={round(len(data_bytes)/1024,1)}KB")
            print(f"  First line: {body.split(chr(10))[0][:120]}")
            return True
    except urllib.error.HTTPError as exc:
        err = exc.read().decode("utf-8", errors="replace")[:2000]
        print(f"  [FAIL] HTTP {exc.code}, size={round(len(data_bytes)/1024,1)}KB")
        print(f"  Error: {err[:500]}")
        return False
    except Exception as exc:
        print(f"  [ERROR] {exc}")
        return False


def main():
    config = load_api_config()
    print(f"Profile: {config['profile_id']}")
    print(f"BYOK enabled: {config['byok_enabled']}")
    print(f"Model: {config['model']}")
    print(f"Base URL: {config['base_url']}")
    print(f"API key present: {bool(config['api_key'])}")

    if not config["api_key"]:
        print("No API key found - cannot test")
        return 1

    api_key = config["api_key"]
    base_url = config["base_url"]
    model = config["model"]
    url = build_url(base_url)
    schemas = build_tools()

    print(f"\nURL: {url}")
    print(f"Tools: {len(schemas)}")

    # Test 1: Simple
    print("\n=== Test 1: Simple request ===")
    send_request(url, api_key, {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are a reading assistant."},
            {"role": "user", "content": "Hi"},
        ],
        "tools": schemas,
        "stream": True,
        "max_tokens": 50,
    }, "simple")

    # Test 2: With tool calls in history
    print("\n=== Test 2: With tool call history ===")
    send_request(url, api_key, {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are a reading assistant."},
            {"role": "user", "content": "What page?"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_1", "type": "function",
                 "function": {"name": "get_current_page", "arguments": "{}"}}
            ]},
            {"role": "tool", "tool_call_id": "call_1",
             "content": '{"page": 42, "total_pages": 300}'},
            {"role": "assistant", "content": "Page 42 of 300."},
            {"role": "user", "content": "Search for physics"},
        ],
        "tools": schemas,
        "stream": True,
        "max_tokens": 100,
    }, "tool_history")

    # Test 3: Anthropic-style messages (tool_use in content blocks)
    # This simulates what could happen if messages come from Anthropic provider
    print("\n=== Test 3: Anthropic-style messages (tool_use content blocks) ===")
    anthropic_style_messages = [
        {"role": "system", "content": "You are a reading assistant."},
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": [
            {"type": "text", "text": "Let me check your page."},
            {"type": "tool_use", "id": "toolu_01", "name": "get_current_page", "input": {}}
        ]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_01", "content": '{"page": 42}'}
        ]},
        {"role": "assistant", "content": "You are on page 42."},
        {"role": "user", "content": "What tools do you see?"},
    ]
    send_request(url, api_key, {
        "model": model,
        "messages": anthropic_style_messages,
        "tools": schemas,
        "stream": True,
        "max_tokens": 100,
    }, "anthropic_style")

    # Test 4: Empty string content for assistant with tool_calls
    print("\n=== Test 4: Empty string content assistant with tool_calls ===")
    send_request(url, api_key, {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are a reading assistant."},
            {"role": "user", "content": "Read page 5"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "call_e1", "type": "function",
                 "function": {"name": "read_page_text", "arguments": '{"page": 5}'}}
            ]},
            {"role": "tool", "tool_call_id": "call_e1", "content": "Page 5 text..."},
            {"role": "assistant", "content": "Done."},
            {"role": "user", "content": "Thanks"},
        ],
        "tools": schemas,
        "stream": True,
        "max_tokens": 50,
    }, "empty_content")

    # Test 5: Orphan tool result (no matching assistant tool_call)
    print("\n=== Test 5: Orphan tool result ===")
    send_request(url, api_key, {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are a reading assistant."},
            {"role": "user", "content": "Hello"},
            {"role": "tool", "tool_call_id": "orphan_1", "content": "orphan result"},
            {"role": "user", "content": "Continue"},
        ],
        "tools": schemas,
        "stream": True,
        "max_tokens": 50,
    }, "orphan_tool")

    # Test 6: Very long system prompt
    print("\n=== Test 6: Long system prompt ===")
    long_system = "You are a reading assistant. " * 500  # ~15KB
    send_request(url, api_key, {
        "model": model,
        "messages": [
            {"role": "system", "content": long_system},
            {"role": "user", "content": "Hi"},
        ],
        "tools": schemas,
        "stream": True,
        "max_tokens": 50,
    }, "long_system")

    # Test 7: Model name mismatch — use a model the endpoint might not support
    print("\n=== Test 7: Edge case model name ===")
    send_request(url, api_key, {
        "model": "nonexistent-model-xyz",
        "messages": [
            {"role": "user", "content": "Hi"},
        ],
        "stream": True,
        "max_tokens": 50,
    }, "bad_model")

    # Test 8: Without tools (baseline)
    print("\n=== Test 8: No tools (baseline) ===")
    send_request(url, api_key, {
        "model": model,
        "messages": [
            {"role": "user", "content": "Hi"},
        ],
        "stream": True,
        "max_tokens": 50,
    }, "no_tools")

    print("\n=== Done ===")


if __name__ == "__main__":
    sys.exit(main())
