from slicead.application.agent.skill_eval import evaluate_skill_case


def test_evaluate_skill_case_checks_selection_order_and_prompt():
    result = evaluate_skill_case(
        {
            "case_id": "skill-order",
            "filepath": "book.pdf",
            "book_id": "book-1",
            "conversation_mode": "default",
            "book_skills": [
                {
                    "id": "book-a",
                    "summary": "Use book-local terminology.",
                    "kind": "term",
                    "status": "active",
                    "priority": 10,
                    "confidence": 0.7,
                }
            ],
            "global_skills": [
                {
                    "id": "global-a",
                    "summary": "Prefer concise answers.",
                    "kind": "style",
                    "status": "active",
                    "priority": 90,
                    "confidence": 0.9,
                }
            ],
            "local_skill_packages": [
                {
                    "id": "pkg",
                    "name": "Fixture",
                    "version": "1",
                    "description": "",
                    "enabled": True,
                    "rules": [
                        {
                            "id": "agent",
                            "summary": "Use the agent-specific workflow.",
                            "kind": "workflow",
                            "scope": "local",
                            "priority": 80,
                        },
                        {
                            "id": "review",
                            "summary": "Only review mode should see this.",
                            "kind": "workflow",
                            "scope": "local",
                            "priority": 100,
                            "applies_to": {"modes": ["review"]},
                        },
                    ],
                }
            ],
            "expected": {
                "selected_skill_ids": ["book-a", "global-a", "pkg:agent"],
                "injection_order": ["book-a", "global-a", "pkg:agent"],
                "excluded_skill_ids": ["pkg:review"],
                "prompt_contains": ["Use book-local terminology.", "Use the agent-specific workflow."],
                "prompt_not_contains": ["Only review mode should see this."],
            },
        }
    )

    assert result["ok"] is True
    assert result["selected_skill_ids"] == ["book-a", "global-a", "pkg:agent"]
    assert result["missing_expected"] == []
    assert result["unexpected_selected"] == []
    assert result["order_ok"] is True
    assert any(item.get("skill_id") == "pkg:review" and item.get("reason") == "applies_to_mismatch" for item in result["diagnostics"])


def test_evaluate_skill_case_reports_prompt_and_selection_mismatch():
    result = evaluate_skill_case(
        {
            "case_id": "skill-mismatch",
            "filepath": "book.pdf",
            "book_id": "book-1",
            "book_skills": [
                {
                    "id": "book-a",
                    "summary": "Actual injected rule.",
                    "kind": "term",
                    "status": "active",
                }
            ],
            "expected": {
                "selected_skill_ids": ["missing-id"],
                "prompt_contains": ["Text not in prompt"],
            },
        }
    )

    assert result["ok"] is False
    assert result["missing_expected"] == ["missing-id"]
    assert result["unexpected_selected"] == ["book-a"]
    assert any(item.get("reason") == "prompt_missing" for item in result["diagnostics"])
