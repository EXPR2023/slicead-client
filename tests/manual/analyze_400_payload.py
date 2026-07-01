#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Analyze the last_request_payload.json dump for HTTP 400 root cause.

Usage:
    python tests/manual/analyze_400_payload.py [path/to/last_request_payload.json]

If no path is given, defaults to slicead/last_request_payload.json.
"""

import json, os, sys, re

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def analyze_message(msg, index):
    """Analyze a single message for issues. Returns list of findings."""
    findings = []
    if not isinstance(msg, dict):
        findings.append(f"msg[{index}]: not a dict, got {type(msg).__name__}")
        return findings

    role = msg.get("role", "")
    content = msg.get("content")
    tool_calls = msg.get("tool_calls")
    tool_call_id = msg.get("tool_call_id")
    reasoning_content = msg.get("reasoning_content")

    # 1. Role check
    valid_roles = {"system", "user", "assistant", "tool"}
    if role not in valid_roles:
        findings.append(f"msg[{index}]: invalid role '{role}'")

    # 2. Content type check
    if isinstance(content, list):
        block_types = [b.get("type", "?") for b in content if isinstance(b, dict)]
        findings.append(f"msg[{index}] role={role}: content is LIST with blocks {block_types} -- may cause 400 on OpenAI endpoints")

    elif isinstance(content, str):
        if role == "assistant" and content == "" and not tool_calls:
            findings.append(f"msg[{index}] role={role}: empty content without tool_calls -- may cause issues")

    elif content is None:
        if role == "assistant" and not tool_calls:
            findings.append(f"msg[{index}] role={role}: content is None without tool_calls")
    else:
        findings.append(f"msg[{index}] role={role}: unexpected content type {type(content).__name__}")

    # 3. Tool result orphan check
    if role == "tool":
        if not tool_call_id:
            findings.append(f"msg[{index}] role=tool: missing tool_call_id")
        # Check if this is first message (would be orphan)
        if index == 0:
            findings.append(f"msg[{index}] role=tool: is FIRST message -- DEFINITE ORPHAN, will cause 400!")

    # 4. reasoning_content check (for models that require it)
    if role == "assistant" and reasoning_content is not None:
        if isinstance(reasoning_content, str) and reasoning_content:
            pass  # OK
        else:
            findings.append(f"msg[{index}] role=assistant: reasoning_content present but empty/non-string")

    return findings


def analyze_payload(filepath):
    """Analyze a payload dump file and report all issues."""
    with open(filepath, "r", encoding="utf-8") as f:
        data = json.load(f)

    summary = data.get("summary", {})
    payload = data.get("payload", data)

    print("=" * 70)
    print("Payload Analysis")
    print("=" * 70)

    # Summary
    print(f"\nURL: {summary.get('url', '?')}")
    print(f"Model: {summary.get('model', '?')}")
    print(f"Messages: {summary.get('msg_count', 0)}")
    print(f"Tools: {summary.get('tool_count', 0)}")
    print(f"Size: {summary.get('payload_size_kb', 0)} KB")

    role_seq = summary.get("role_sequence", [])
    if role_seq:
        print(f"\nRole sequence (last 20):")
        for r in role_seq[-20:]:
            print(f"  {r}")

    # Analyze messages
    messages = payload.get("messages", [])
    all_findings = []

    # Track tool_call_ids from assistant messages for orphan detection
    assistant_tool_call_ids = set()
    for i, msg in enumerate(messages):
        if isinstance(msg, dict) and msg.get("role") == "assistant":
            for tc in (msg.get("tool_calls") or []):
                if isinstance(tc, dict):
                    tc_id = tc.get("id", "")
                    if tc_id:
                        assistant_tool_call_ids.add(tc_id)

    for i, msg in enumerate(messages):
        findings = analyze_message(msg, i)
        # Additional orphan check with full context
        if isinstance(msg, dict) and msg.get("role") == "tool":
            tc_id = msg.get("tool_call_id", "")
            if tc_id and tc_id not in assistant_tool_call_ids:
                findings.append(f"msg[{i}] role=tool tool_call_id={tc_id}: NO matching assistant tool_calls -- ORPHAN!")
        all_findings.extend(findings)

    # Check tools
    tools = payload.get("tools", [])
    for i, tool in enumerate(tools):
        if not isinstance(tool, dict):
            all_findings.append(f"tool[{i}]: not a dict")
            continue
        if tool.get("type") != "function":
            all_findings.append(f"tool[{i}]: type is not 'function'")
        fn = tool.get("function", {})
        if not isinstance(fn, dict):
            all_findings.append(f"tool[{i}]: function is not a dict")
            continue
        name = fn.get("name", "")
        if not name:
            all_findings.append(f"tool[{i}]: missing name")
        params = fn.get("parameters")
        if params is None:
            all_findings.append(f"tool[{i}] '{name}': parameters is None")
        elif not isinstance(params, dict):
            all_findings.append(f"tool[{i}] '{name}': parameters is not a dict")
        elif len(params) == 0:
            all_findings.append(f"tool[{i}] '{name}': parameters is empty dict")
        elif params.get("type") != "object":
            all_findings.append(f"tool[{i}] '{name}': parameters.type is not 'object'")

    # Report
    print(f"\n{'=' * 70}")
    if all_findings:
        print(f"ISSUES FOUND: {len(all_findings)}")
        print(f"{'=' * 70}")
        for f in all_findings:
            # Highlight critical issues
            prefix = "  [CRITICAL]" if ("ORPHAN" in f or "DEFINITE" in f or "will cause 400" in f) else "  [WARN]"
            print(f"{prefix} {f}")
    else:
        print("No structural issues found in messages or tools.")
        print("The 400 may be caused by:")
        print("  - Message content exceeding token limits")
        print("  - Provider-specific field requirements")
        print("  - Model name mismatch with endpoint")
        print(f"  - Check the error_body in the dump file for the server's error message")

    # Print the actual error body if present
    error_body = summary.get("error_body") or payload.get("error_body", "")
    if error_body:
        print(f"\nServer error body:")
        print(f"  {error_body[:1000]}")

    return len(all_findings)


def main():
    default_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "slicead", "last_request_payload.json"
    )
    filepath = sys.argv[1] if len(sys.argv) > 1 else default_path

    if not os.path.exists(filepath):
        print(f"File not found: {filepath}")
        print("\nRun the app and trigger the 400 error first.")
        print("The payload dump is saved automatically before every streaming request.")
        print(f"Expected location: {default_path}")
        return 1

    return analyze_payload(filepath)


if __name__ == "__main__":
    sys.exit(main())
