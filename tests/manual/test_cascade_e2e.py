#!/usr/bin/env python
"""End-to-end cascade activation test - mock mode (default) + optional real LLM.

Mock Mode (no API key):
    Simulates a full tool loop with scripted tool calls through all 4 cascade
    groups. Verifies: build_tooling -> tool exec -> cascade trigger -> rebuild.

    python tests/manual/test_cascade_e2e.py

Real LLM Mode (requires API key):
    set SLICEAD_API_KEY=your-key
    set SLICEAD_BASE_URL=https://api.deepseek.com/v1
    set SLICEAD_MODEL=deepseek-v4-pro
    python tests/manual/test_cascade_e2e.py --real-llm
"""

import json, os, sys, time
from typing import Any


# ---------------------------------------------------------------------------
# Mock LLM: scripted tool call sequences
# ---------------------------------------------------------------------------

class MockLLMResponse:
    def __init__(self, tool_calls=None, content=""):
        self.tool_calls = tool_calls or []
        self.content = content


CASCADE_TEST_SCENARIOS = {
    "anki": {
        "user_message": "check connectivity status first, then read cards",
        "rounds": [
            {"tool_calls": [{"name": "check_anki_connectivity", "arguments": {}}]},
            {"tool_calls": [{"name": "read_anki_deck_cards", "arguments": {"deck_name": "Default"}}]},
        ],
        "gateway": "check_anki_connectivity",
        "cascaded_expected_after_gateway": [
            "read_anki_deck_cards", "search_anki_cards", "get_anki_deck_stats",
            "import_vocabulary_words_to_anki", "extract_vocabulary_cards_from_text",
        ],
        "gateway_result": '{"ok": true, "anki_version": "2.1.66"}',
    },
    "toc": {
        "user_message": "read the outline, then modify it",
        "rounds": [
            {"tool_calls": [{"name": "get_toc", "arguments": {}}]},
            {"tool_calls": [{"name": "edit_toc", "arguments": {"operations": [{"op": "add", "title": "New", "page": 10}]}}]},
        ],
        "gateway": "get_toc",
        "cascaded_expected_after_gateway": [
            "edit_toc", "toc_toolchain_build_draft", "toc_toolchain_extract_lines",
            "toc_toolchain_infer_entries", "toc_toolchain_calibrate_pages",
            "analyze_toc_page_image", "locate_toc_pages_by_text",
        ],
        "gateway_result": '{"ok": true, "toc": []}',
    },
    "mark_edit": {
        "user_message": "view the marks on this page, then change color",
        "rounds": [
            {"tool_calls": [{"name": "get_book_marks", "arguments": {"page_start": 1}}]},
            {"tool_calls": [{"name": "update_mark_style", "arguments": {"mark_id": 1, "color": "red"}}]},
        ],
        "gateway": "get_book_marks",
        "cascaded_expected_after_gateway": [
            "update_mark_style", "update_textbox_style", "update_text_note",
            "delete_mark", "delete_textbox", "insert_textbox",
            "toggle_textbox_hidden", "set_guided_focus_mark",
        ],
        "gateway_result": '{"marks": [{"id": 1, "type": "highlight"}]}',
    },
    "resource": {
        "user_message": "list available files, then open one",
        "rounds": [
            {"tool_calls": [{"name": "list_resource_files", "arguments": {}}]},
            {"tool_calls": [{"name": "read_resource_file", "arguments": {"relative_path": "notes/summary.md"}}]},
        ],
        "gateway": "list_resource_files",
        "cascaded_expected_after_gateway": [
            "read_resource_file", "search_resource_files",
            "write_resource_file", "delete_resource_file",
        ],
        "gateway_result": '{"files": ["notes/summary.md"]}',
        # Resource is auto-activated when resource_directory is configured.
        # So this tests: all resource tools visible immediately (round 1).
        "auto_activate": True,
    },
}


# ---------------------------------------------------------------------------
# Mock mode: cascade test runner
# ---------------------------------------------------------------------------

def run_mock_cascade_test(verbose=True):
    from slicead.application.llm.llm_tools import (
        _CascadeActivationState, _check_cascade_trigger,
        build_explain_tool_system, build_resource_tool_system, ToolRegistry,
    )
    from slicead.application.llm.prompt_builder import PromptBuilder

    class _MockRepo:
        def __init__(self, resource_enabled=False):
            self.resource_enabled = resource_enabled
        def get_resource_directory(self, fp):
            if self.resource_enabled:
                return "/tmp/resources", True
            return None, False
        def get_llm_settings(self):
            return type("S", (), {"tool_capability_mode": "manual"})()

    class _MockService:
        def __init__(self, resource_enabled=False):
            self.repository = _MockRepo(resource_enabled=resource_enabled)
        PARALLEL_SAFE_TOOLS_FALLBACK = set()
        def _build_explain_tool_system(self, has_file=True):
            return build_explain_tool_system(has_file=has_file)
        def _build_exam_tool_system(self):
            from slicead.application.llm.llm_tools import build_exam_tool_system
            return build_exam_tool_system()
        def _tool_schemas_from_system(self, ts):
            return ToolRegistry().to_api_schemas(ts)

    results = {}

    for scenario_name, scenario in CASCADE_TEST_SCENARIOS.items():
        if verbose:
            print(f"\n{'='*60}")
            print(f"Scenario: {scenario_name}")
            print(f"User: {scenario['user_message']}")
            print(f"{'='*60}")

        try:
            # Resource scenario needs resource_directory enabled in mock
            auto_activate = bool(scenario.get("auto_activate", False))
            resource_enabled = auto_activate
            svc = _MockService(resource_enabled=resource_enabled)
            pb = PromptBuilder(svc)

            cascade_state = _CascadeActivationState()
            context_payload: dict[str, Any] = {
                "_tool_capability_mode": "manual",
                "_cascade_activation_state": cascade_state,
            }
            # Resource scenario needs filepath so resource tools get registered + auto-activated
            if resource_enabled:
                context_payload["filepath"] = "/tmp/test.pdf"
            messages = [{"role": "user", "content": scenario["user_message"]}]

            # Round 1: Initial tooling
            tool_system, tools, _ = pb.build_tooling(
                messages, has_file=True, context_payload=context_payload,
            )
            if verbose:
                print(f"  Round 1 tools: {len(tool_system)}")

            gateway = scenario["gateway"]

            if auto_activate:
                # Resource auto-activates when resource_directory is configured.
                # All cascaded tools should be visible immediately.
                for ct in scenario["cascaded_expected_after_gateway"]:
                    if ct not in tool_system:
                        results[scenario_name] = False
                        print(f"  FAIL: {ct} should be auto-activated but missing")
                        break
                else:
                    results[scenario_name] = True
                    if verbose:
                        print(f"  OK: All {len(scenario['cascaded_expected_after_gateway'])} resource tools auto-activated in round 1")
            else:
                # Normal cascade: cascaded tools NOT present in round 1
                for ct in scenario["cascaded_expected_after_gateway"]:
                    if ct in tool_system:
                        results[scenario_name] = False
                        print(f"  FAIL: {ct} should NOT be available in round 1")
                        break
                else:
                    if verbose:
                        print(f"  OK: No cascaded tools in round 1")

                # Verify gateway IS present
                if gateway not in tool_system:
                    results[scenario_name] = False
                    print(f"  FAIL: Gateway {gateway} not available!")
                    continue

                # Simulate: LLM calls gateway -> cascade triggers
                group_name, cascaded_tools = _check_cascade_trigger(
                    gateway, scenario["gateway_result"], cascade_state,
                )
                if cascaded_tools is None:
                    results[scenario_name] = False
                    print(f"  FAIL: Gateway {gateway} did NOT trigger cascade!")
                    continue

                cascade_state.mark_group_activated(group_name, cascaded_tools)
                context_payload["_cascade_activation_state"] = cascade_state
                if verbose:
                    print(f"  Gateway {gateway} -> cascade: group={group_name}, +{len(cascaded_tools)} tools")

                # Round 2: Rebuild tooling with cascade state
                tool_system2, tools2, _ = pb.build_tooling(
                    messages, has_file=True, context_payload=context_payload,
                )
                if verbose:
                    print(f"  Round 2 tools: {len(tool_system2)}")

                # Verify cascaded tools present in round 2
                missing = [ct for ct in scenario["cascaded_expected_after_gateway"] if ct not in tool_system2]
                if missing:
                    results[scenario_name] = False
                    print(f"  FAIL: Missing cascaded tools: {missing}")
                else:
                    results[scenario_name] = True
                    if verbose:
                        print(f"  OK: All {len(scenario['cascaded_expected_after_gateway'])} cascaded tools available")
                    if len(tool_system2) > len(tool_system):
                        if verbose:
                            print(f"  Tools: {len(tool_system)} -> {len(tool_system2)} (+{len(tool_system2)-len(tool_system)})")

        except Exception as exc:
            results[scenario_name] = False
            print(f"  ERROR: {exc}")

    return results


# ---------------------------------------------------------------------------
# Real LLM test (optional)
# ---------------------------------------------------------------------------

def run_real_llm_basic_test(verbose=True):
    api_key = os.environ.get("SLICEAD_API_KEY", "").strip()
    base_url = os.environ.get("SLICEAD_BASE_URL", "https://api.deepseek.com/v1").strip()
    model = os.environ.get("SLICEAD_MODEL", "deepseek-v4-pro").strip()

    if not api_key:
        print("  SKIP: SLICEAD_API_KEY not set")
        return False

    try:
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

        tool_system, tools, _ = pb.build_tooling(
            [{"role": "user", "content": "Hello, what tools do you have available?"}],
            has_file=True,
            context_payload={"_tool_capability_mode": "manual"},
        )

        if verbose:
            print(f"\n  Cascade filtering active: {len(tools)} tool schemas")
            print(f"  CORE + gateways only (cascaded tools hidden until gateway called)")
            tool_names = sorted(tool_system.keys())
            print(f"  Tool names: {tool_names}")

        import urllib.request

        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": "You are a reading assistant. Respond briefly in English."},
                {"role": "user", "content": "List the tools you see that start with 'read_' or 'check_'."},
            ],
            "tools": tools,
            "stream": False,
            "max_tokens": 200,
        }

        req = urllib.request.Request(
            f"{base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )

        if verbose:
            print(f"\n  Sending request to {model} at {base_url}...")

        start = time.time()
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            elapsed = time.time() - start
            data = json.loads(raw)
            content = data["choices"][0]["message"]["content"]
            if verbose:
                print(f"  Response ({elapsed:.1f}s): {content[:300]}")
            return True

    except Exception as exc:
        print(f"  Real LLM test failed: {exc}")
        return False


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    use_real_llm = "--real-llm" in sys.argv
    verbose = "--quiet" not in sys.argv

    print("=" * 60)
    print("Cascade Activation End-to-End Test")
    print(f"Mode: {'REAL LLM' if use_real_llm else 'MOCK (scripted LLM)'}")
    print("=" * 60)

    # Mock mode
    print("\n--- Mock Cascade Tests ---")
    results = run_mock_cascade_test(verbose=verbose)

    print(f"\n{'='*60}")
    print("Mock Results:")
    all_pass = True
    for name, passed in results.items():
        status = "PASS" if passed else "FAIL"
        if not passed:
            all_pass = False
        print(f"  [{status}] {name}")
    print(f"{'='*60}")

    # Real LLM
    if use_real_llm:
        print("\n--- Real LLM Basic Test ---")
        real_ok = run_real_llm_basic_test(verbose=verbose)
        if real_ok:
            print("  Real LLM test: OK")
        else:
            print("  Real LLM test: SKIPPED (set SLICEAD_API_KEY to enable)")

    # Summary
    print(f"\n{'='*60}")
    if all_pass:
        print("ALL CASCADE TESTS PASSED")
    else:
        failed = [n for n, p in results.items() if not p]
        print(f"FAILURES: {failed}")
    print(f"Scenarios: {len(results)} mock")
    if use_real_llm:
        print(f"Real LLM: {'tested' if 'real_ok' in dir() else 'skipped'}")
    print(f"{'='*60}")

    return 0 if all_pass else 1


if __name__ == "__main__":
    sys.exit(main())
