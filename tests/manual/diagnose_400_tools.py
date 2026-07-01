#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Diagnose HTTP 400 root cause - validate actual tool schemas.

Usage:
    python tests/manual/diagnose_400_tools.py

This script builds tool schemas identically to the real app,
then performs deep validation to find structural issues that
might cause LLM providers to reject requests with HTTP 400.
"""

import json, os, sys, re

# Ensure slicead is importable
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def validate_json_schema(schema, path="root"):
    """Recursively validate JSON Schema structure, returns (errors, warnings)."""
    errors = []
    warnings = []

    if schema is None:
        errors.append(f"{path}: schema is None (should be a dict)")
        return errors, warnings

    if not isinstance(schema, dict):
        errors.append(f"{path}: expected dict, got {type(schema).__name__}")
        return errors, warnings

    if "type" not in schema:
        errors.append(f"{path}: missing 'type' field")

    schema_type = schema.get("type")

    valid_types = {"object", "string", "number", "integer", "boolean", "array", "null"}
    if isinstance(schema_type, str) and schema_type not in valid_types:
        errors.append(f"{path}: invalid type '{schema_type}'")
    if isinstance(schema_type, list):
        for t in schema_type:
            if t not in valid_types:
                errors.append(f"{path}: invalid type '{t}' in type array")

    if "properties" in schema:
        props = schema["properties"]
        if not isinstance(props, dict):
            errors.append(f"{path}.properties: expected dict, got {type(props).__name__}")
        else:
            for prop_name, prop_schema in props.items():
                sub_errs, sub_warns = validate_json_schema(prop_schema, f"{path}.properties.{prop_name}")
                errors.extend(sub_errs)
                warnings.extend(sub_warns)

    if "items" in schema:
        items = schema["items"]
        if isinstance(items, dict):
            sub_errs, sub_warns = validate_json_schema(items, f"{path}.items")
            errors.extend(sub_errs)
            warnings.extend(sub_warns)
        elif isinstance(items, list):
            for i, item_schema in enumerate(items):
                sub_errs, sub_warns = validate_json_schema(item_schema, f"{path}.items[{i}]")
                errors.extend(sub_errs)
                warnings.extend(sub_warns)

    if "enum" in schema:
        if not isinstance(schema["enum"], list):
            errors.append(f"{path}.enum: expected list, got {type(schema['enum']).__name__}")

    if "required" in schema:
        req = schema["required"]
        if not isinstance(req, list):
            errors.append(f"{path}.required: expected list, got {type(req).__name__}")
        else:
            props = schema.get("properties", {})
            for r in req:
                if isinstance(r, str) and r not in props:
                    warnings.append(f"{path}.required: '{r}' not in properties")

    if schema_type == "object" and "additionalProperties" not in schema:
        warnings.append(f"{path}: object without explicit additionalProperties (default=true)")

    return errors, warnings


def validate_tool_schema(tool: dict, index: int):
    """Validate a single tool schema (OpenAI function calling format)."""
    errors = []
    warnings = []

    if not isinstance(tool, dict):
        errors.append(f"tool[{index}]: not a dict")
        return errors, warnings

    if tool.get("type") != "function":
        errors.append(f"tool[{index}]: type is not 'function', got {tool.get('type')!r}")

    func = tool.get("function")
    if not isinstance(func, dict):
        errors.append(f"tool[{index}].function: missing or not a dict")
        return errors, warnings

    name = func.get("name", "")
    if not name:
        errors.append(f"tool[{index}]: missing function.name")
    elif not isinstance(name, str):
        errors.append(f"tool[{index}]: function.name is not a string")
    else:
        if len(name) > 64:
            errors.append(f"tool[{index}] '{name}': name too long ({len(name)} > 64)")
        if not re.match(r'^[a-zA-Z0-9_-]+$', name):
            errors.append(f"tool[{index}] '{name}': name contains invalid characters")

    desc = func.get("description", "")
    if not desc:
        warnings.append(f"tool[{index}] '{name}': empty description")
    elif not isinstance(desc, str):
        errors.append(f"tool[{index}] '{name}': description is not a string")

    params = func.get("parameters")
    if params is None:
        errors.append(f"tool[{index}] '{name}': parameters is None (must be a JSON Schema object)")
    elif not isinstance(params, dict):
        errors.append(f"tool[{index}] '{name}': parameters is not a dict, got {type(params).__name__}")
    elif len(params) == 0:
        warnings.append(f"tool[{index}] '{name}': parameters is empty dict {{}} - some providers reject this")
    else:
        schema_errs, schema_warns = validate_json_schema(params, f"tool[{index}] '{name}'.parameters")
        errors.extend(schema_errs)
        warnings.extend(schema_warns)

    return errors, warnings


def main():
    # Force UTF-8 output on Windows
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    print("=" * 70)
    print("Tool Schema Diagnostic: build all tools and validate legality")
    print("=" * 70)

    # -- 1. Build tool system (identical to real app) --
    from slicead.application.llm.llm_tools import (
        build_explain_tool_system,
        build_exam_tool_system,
        build_resource_tool_system,
        ToolRegistry,
    )

    registry = ToolRegistry()
    explain_tools = build_explain_tool_system(has_file=True)
    exam_tools = build_exam_tool_system()
    resource_tools = build_resource_tool_system()

    registry.register_batch(explain_tools, domain="explain")
    registry.register_batch(exam_tools, domain="exam")
    registry.register_batch(resource_tools, domain="resource")

    # -- 2. Simulate PromptBuilder.build_tooling --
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
            return build_exam_tool_system()
        def _tool_schemas_from_system(self, ts):
            return ToolRegistry().to_api_schemas(ts)

    svc = _MockService()
    pb = PromptBuilder(svc)

    context_payload: dict = {"_tool_capability_mode": "manual"}
    tool_system, schemas, _ = pb.build_tooling(
        [{"role": "user", "content": "Hello"}],
        has_file=True,
        context_payload=context_payload,
    )

    print(f"\nTotal tool schemas: {len(schemas)}")
    print(f"Tool system keys: {len(tool_system)}")

    # -- 3. Validate each tool --
    all_errors = []
    all_warnings = []

    for i, tool in enumerate(schemas):
        errs, warns = validate_tool_schema(tool, i)
        all_errors.extend(errs)
        all_warnings.extend(warns)

        func = tool.get("function", {})
        name = func.get("name", "?")
        if errs:
            print(f"\n  [ERROR] tool[{i}] '{name}':")
            for e in errs:
                print(f"    !! {e}")

    # -- 4. Special checks --
    print("\n" + "=" * 70)
    print("Special Checks")

    # 4a. Duplicate names
    names = [tool.get("function", {}).get("name", "") for tool in schemas]
    dupes = [n for n in names if names.count(n) > 1]
    if dupes:
        print(f"  [ERR] Duplicate tool names: {sorted(set(dupes))}")
    else:
        print(f"  [OK] All tool names unique")

    # 4b. Empty parameters
    empty_params_tools = []
    for tool in schemas:
        func = tool.get("function", {})
        params = func.get("parameters")
        name = func.get("name", "?")
        if isinstance(params, dict) and len(params) == 0:
            empty_params_tools.append(name)
        elif params is None:
            empty_params_tools.append(f"{name} (None)")
    if empty_params_tools:
        print(f"  [WARN] Tools with empty parameters ({len(empty_params_tools)}): {empty_params_tools[:10]}")
    else:
        print(f"  [OK] No tools with empty parameters")

    # 4c. Invalid name characters
    bad_names = [tool.get("function", {}).get("name", "")
                 for tool in schemas
                 if not re.match(r'^[a-zA-Z0-9_-]+$', tool.get("function", {}).get("name", ""))]
    if bad_names:
        print(f"  [ERR] Invalid name characters: {bad_names}")
    else:
        print(f"  [OK] All tool names use valid characters")

    # 4d. Overly long descriptions
    long_desc_tools = []
    for tool in schemas:
        func = tool.get("function", {})
        desc = func.get("description", "")
        name = func.get("name", "?")
        if isinstance(desc, str) and len(desc) > 1000:
            long_desc_tools.append(f"{name} ({len(desc)} chars)")
    if long_desc_tools:
        print(f"  [WARN] Long descriptions ({len(long_desc_tools)}): {long_desc_tools[:5]}")
    else:
        print(f"  [OK] All descriptions within length limits")

    # 4e. parameters.type must be "object"
    for tool in schemas:
        func = tool.get("function", {})
        params = func.get("parameters")
        name = func.get("name", "?")
        if isinstance(params, dict) and len(params) > 0:
            if params.get("type") != "object":
                all_errors.append(f"tool '{name}': parameters.type is not 'object', got {params.get('type')!r}")

    # -- 5. Summary --
    print("\n" + "=" * 70)
    print("Validation Summary")
    print(f"  Total tools: {len(schemas)}")
    print(f"  Errors: {len(all_errors)}")
    print(f"  Warnings: {len(all_warnings)}")

    if all_errors:
        print(f"\n  [CRITICAL] {len(all_errors)} errors that may cause HTTP 400:")
        for e in all_errors:
            print(f"    - {e}")
    else:
        print(f"\n  [OK] No critical structural errors in tool schemas")

    # Warning categories
    warning_categories = {}
    for w in all_warnings:
        if "empty description" in w:
            cat = "empty_description"
        elif "additionalProperties" in w:
            cat = "missing_additionalProperties"
        elif "not in properties" in w:
            cat = "required_not_in_properties"
        else:
            cat = "other"
        warning_categories[cat] = warning_categories.get(cat, 0) + 1
    if warning_categories:
        print(f"\n  Warning categories:")
        for cat, count in sorted(warning_categories.items()):
            print(f"    {cat}: {count}")

    # -- 6. Full tool list --
    print("\n" + "=" * 70)
    print("Full Tool Inventory (name + parameters summary)")
    for tool in schemas:
        func = tool.get("function", {})
        name = func.get("name", "?")
        params = func.get("parameters", {})
        if isinstance(params, dict):
            if len(params) == 0:
                param_info = "EMPTY [WARN]"
            else:
                ptype = params.get("type", "?")
                n_props = len(params.get("properties", {}))
                n_required = len(params.get("required", []))
                param_info = f"type={ptype}, {n_props} props, {n_required} required"
        else:
            param_info = f"INVALID: {type(params).__name__}"
        desc = (func.get("description", "") or "")[:80]
        print(f"  {name:40s} | {param_info:40s} | {desc}")

    # -- 7. Try real request (if env vars set) --
    api_key = os.environ.get("SLICEAD_API_KEY", "").strip()
    base_url = os.environ.get("SLICEAD_BASE_URL", "https://api.deepseek.com/v1").strip()
    model = os.environ.get("SLICEAD_MODEL", "deepseek-v4-pro").strip()

    if api_key:
        print("\n" + "=" * 70)
        print(f"Sending real request to {model} @ {base_url} ...")
        import urllib.request
        import urllib.error

        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": "You are a reading assistant."},
                {"role": "user", "content": "What tools start with 'read_'?"},
            ],
            "tools": schemas,
            "stream": True,
            "max_tokens": 100,
        }

        url = f"{base_url}/chat/completions"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url, data=data,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
                "Connection": "close",
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                status = resp.getcode()
                body_preview = resp.read(2000).decode("utf-8", errors="replace")
                print(f"  Status: {status}")
                if status == 200:
                    print(f"  [OK] Request succeeded! Response: {body_preview[:200]}")
                else:
                    print(f"  [FAIL] Response: {body_preview[:500]}")
        except urllib.error.HTTPError as exc:
            error_body = exc.read().decode("utf-8", errors="replace")[:2000]
            print(f"  [FAIL] HTTP {exc.code}: {error_body}")
            # Dump full payload for inspection
            dump_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "diagnose_400_dump.json")
            with open(dump_path, "w", encoding="utf-8") as f:
                json.dump({
                    "url": url,
                    "status": exc.code,
                    "error_body": error_body,
                    "model": model,
                    "tool_count": len(schemas),
                    "payload_size_kb": round(len(data) / 1024, 1),
                    "payload": payload,
                }, f, ensure_ascii=False, indent=2, default=str)
            print(f"  Payload saved to: {dump_path}")
        except Exception as exc:
            print(f"  [FAIL] Network error: {exc}")
    else:
        print("\n" + "=" * 70)
        print("Tip: Set env vars to send a real request:")
        print("  SLICEAD_API_KEY=<your-key>")
        print("  SLICEAD_BASE_URL=<base-url>  (default https://api.deepseek.com/v1)")
        print("  SLICEAD_MODEL=<model-name>   (default deepseek-v4-pro)")

    # -- 8. Parameter validation summary --
    invalid_count = sum(1 for e in all_errors if "parameters is not a dict" in e or "parameters is None" in e)
    if invalid_count > 0:
        print(f"\n  [CRITICAL] {invalid_count} tools have invalid 'parameters' - almost certainly causes HTTP 400!")
    else:
        print(f"\n  [OK] All tool parameters are valid dicts")

    return 0 if not all_errors else 1


if __name__ == "__main__":
    sys.exit(main())
