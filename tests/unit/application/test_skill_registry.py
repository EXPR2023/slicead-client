import json
import os
import time

from slicead.application.agent.skill_registry import SkillRegistry, render_skill_prompt_blocks


class DummyRepository:
    def __init__(self, data_path: str):
        self.data_path = data_path
        self.global_skills: list[dict] = []
        self.book_ids: dict[str, str] = {}

    def get_active_global_skills(self, max_items: int = 5):
        return [dict(item) for item in self.global_skills[: max(1, int(max_items or 5))]]

    def filepath_to_book_id(self, filepath: str):
        return self.book_ids.get(str(filepath or "").strip(), "")


class DummyReferenceCacheRepository:
    def __init__(self):
        self.book_skills: dict[str, list[dict]] = {}

    def get_active_book_skills(self, book_ref: str, max_items: int = 5):
        return [dict(item) for item in self.book_skills.get(book_ref, [])[: max(1, int(max_items or 5))]]


def _write_package(root, package_id: str, payload: dict):
    package_dir = root / "skills" / package_id
    package_dir.mkdir(parents=True, exist_ok=True)
    path = package_dir / "skill.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_skill_registry_selects_sources_in_injection_order(tmp_path):
    filepath = str(tmp_path / "demo.pdf")
    repo = DummyRepository(str(tmp_path))
    repo.book_ids[filepath] = "book-1"
    ref_repo = DummyReferenceCacheRepository()
    ref_repo.book_skills[filepath] = [
        {
            "id": "book-rule",
            "summary": "Book rule wins its source group.",
            "kind": "term",
            "status": "active",
            "priority": 20,
            "confidence": 0.8,
        }
    ]
    repo.global_skills = [
        {
            "id": "global-rule",
            "summary": "Global rule is injected after matched local rules.",
            "kind": "style",
            "status": "active",
            "priority": 70,
            "confidence": 0.9,
        }
    ]
    _write_package(
        tmp_path,
        "pkg",
        {
            "id": "pkg",
            "name": "Local package",
            "version": "1",
            "description": "fixture",
            "enabled": True,
            "rules": [
                {
                    "id": "matched",
                    "summary": "Matched local rule follows current book skills.",
                    "kind": "workflow",
                    "scope": "book",
                    "priority": 95,
                    "tags": ["local"],
                    "applies_to": {"book_ids": ["book-1"]},
                },
                {
                    "id": "general",
                    "summary": "General local rule is injected last.",
                    "kind": "constraint",
                    "scope": "local",
                    "priority": 99,
                    "tags": [],
                    "applies_to": {},
                },
            ],
        },
    )

    registry = SkillRegistry(repo, ref_repo)
    selection = registry.select_rules({"filepath": filepath, "book_id": "book-1"}, filepath=filepath)

    assert [rule.id for rule in selection.all_rules()] == [
        "book-rule",
        "pkg:matched",
        "global-rule",
        "pkg:general",
    ]
    book_block, global_block = render_skill_prompt_blocks(selection, book_display_name="demo.pdf")
    prompt = f"{book_block}\n{global_block}"
    assert "Current book active skill rules" in prompt
    assert "Local skill package rules matched" in prompt
    assert "Global active skill rules" in prompt
    assert "General local skill package rules" in prompt


def test_skill_registry_skips_invalid_disabled_and_non_matching_rules(tmp_path):
    filepath = str(tmp_path / "demo.pdf")
    repo = DummyRepository(str(tmp_path))
    repo.book_ids[filepath] = "book-1"
    ref_repo = DummyReferenceCacheRepository()
    _write_package(
        tmp_path,
        "valid",
        {
            "id": "valid",
            "name": "Valid",
            "version": "1",
            "description": "",
            "enabled": True,
            "rules": [
                {"id": "missing", "kind": "workflow", "scope": "local"},
                {
                    "id": "disabled-rule",
                    "summary": "Disabled rule should be skipped.",
                    "kind": "workflow",
                    "scope": "local",
                    "enabled": False,
                },
                {
                    "id": "review-only",
                    "summary": "Review only rule should not match default mode.",
                    "kind": "workflow",
                    "scope": "local",
                    "applies_to": {"modes": ["review"]},
                },
                {
                    "id": "scripted",
                    "summary": "Executable rules are not allowed.",
                    "kind": "workflow",
                    "scope": "local",
                    "code": "print('nope')",
                },
            ],
        },
    )
    _write_package(
        tmp_path,
        "disabled",
        {
            "id": "disabled",
            "name": "Disabled",
            "version": "1",
            "description": "",
            "enabled": False,
            "rules": [{"id": "hidden", "summary": "Hidden", "kind": "workflow", "scope": "local"}],
        },
    )
    invalid_dir = tmp_path / "skills" / "invalid"
    invalid_dir.mkdir(parents=True, exist_ok=True)
    (invalid_dir / "skill.json").write_text("{not json", encoding="utf-8")

    registry = SkillRegistry(repo, ref_repo)
    selection = registry.select_rules({"filepath": filepath, "book_id": "book-1"}, filepath=filepath)

    assert selection.all_rules() == []
    errors = [str(item.get("error", "")) for item in selection.diagnostics]
    assert any("missing summary" in error for error in errors)
    assert any("Expecting property name" in error for error in errors)
    assert any("executable fields are not allowed" in error for error in errors)


def test_skill_registry_reloads_local_package_when_mtime_changes(tmp_path):
    filepath = str(tmp_path / "demo.pdf")
    repo = DummyRepository(str(tmp_path))
    ref_repo = DummyReferenceCacheRepository()
    path = _write_package(
        tmp_path,
        "pkg",
        {
            "id": "pkg",
            "name": "Local package",
            "version": "1",
            "description": "",
            "enabled": True,
            "rules": [{"id": "old", "summary": "Old rule.", "kind": "workflow", "scope": "local"}],
        },
    )

    registry = SkillRegistry(repo, ref_repo)
    first = registry.select_rules({"filepath": filepath}, filepath=filepath)
    assert [rule.id for rule in first.all_rules()] == ["pkg:old"]

    path.write_text(
        json.dumps(
            {
                "id": "pkg",
                "name": "Local package",
                "version": "2",
                "description": "",
                "enabled": True,
                "rules": [{"id": "new", "summary": "New rule.", "kind": "workflow", "scope": "local"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    future = time.time() + 5
    os.utime(path, (future, future))

    second = registry.select_rules({"filepath": filepath}, filepath=filepath)
    assert [rule.id for rule in second.all_rules()] == ["pkg:new"]


def test_skill_registry_records_local_skill_call_count(tmp_path):
    filepath = str(tmp_path / "demo.pdf")
    repo = DummyRepository(str(tmp_path))
    ref_repo = DummyReferenceCacheRepository()
    path = _write_package(
        tmp_path,
        "pkg",
        {
            "id": "pkg",
            "name": "Local package",
            "version": "1",
            "description": "",
            "enabled": True,
            "rules": [
                {
                    "id": "rule",
                    "summary": "Count this local rule.",
                    "kind": "workflow",
                    "scope": "local",
                }
            ],
        },
    )
    registry = SkillRegistry(repo, ref_repo)

    assert registry.record_local_skill_use(["pkg:rule"]) is True
    assert registry.record_local_skill_use(["pkg:rule"]) is True

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["rules"][0]["call_count"] == 2
    assert payload["rules"][0]["last_used_at"] > 0
    rules, diagnostics = registry.load_local_rules()
    assert diagnostics == []
    assert rules[0].call_count == 2


def test_import_local_package_copies_valid_skill_json_and_loads_rules(tmp_path):
    data_dir = tmp_path / "data"
    source_dir = tmp_path / "incoming"
    source_dir.mkdir()
    (source_dir / "skill.json").write_text(
        json.dumps(
            {
                "id": "imported",
                "name": "Imported",
                "enabled": True,
                "rules": [
                    {
                        "id": "rule",
                        "summary": "Imported local rule.",
                        "kind": "workflow",
                        "scope": "local",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    registry = SkillRegistry(DummyRepository(str(data_dir)), DummyReferenceCacheRepository())
    result = registry.import_local_package(str(source_dir))

    assert result["ok"] is True
    assert result["package_id"] == "imported"
    assert result["rule_count"] == 1
    assert result["scopes"] == ["local"]
    assert (data_dir / "skills" / "imported" / "skill.json").exists()
    rules, diagnostics = registry.load_local_rules()
    assert diagnostics == []
    assert [rule.id for rule in rules] == ["imported:rule"]
    assert rules[0].summary == "Imported local rule."


def test_import_local_package_detects_conflict_and_can_overwrite(tmp_path):
    data_dir = tmp_path / "data"
    target_dir = data_dir / "skills" / "pkg"
    target_dir.mkdir(parents=True)
    (target_dir / "skill.json").write_text(
        json.dumps({"id": "pkg", "rules": [{"id": "old", "summary": "Old.", "kind": "workflow"}]}),
        encoding="utf-8",
    )
    source_dir = tmp_path / "incoming"
    source_dir.mkdir()
    (source_dir / "skill.json").write_text(
        json.dumps({"id": "pkg", "rules": [{"id": "new", "summary": "New.", "kind": "workflow"}]}),
        encoding="utf-8",
    )

    registry = SkillRegistry(DummyRepository(str(data_dir)), DummyReferenceCacheRepository())

    conflict = registry.import_local_package(str(source_dir), overwrite=False)
    assert conflict["ok"] is False
    assert conflict["exists"] is True
    rules, _diagnostics = registry.load_local_rules()
    assert [rule.id for rule in rules] == ["pkg:old"]

    replaced = registry.import_local_package(str(source_dir), overwrite=True)
    assert replaced["ok"] is True
    rules, _diagnostics = registry.load_local_rules()
    assert [rule.id for rule in rules] == ["pkg:new"]
    assert rules[0].summary == "New."


def test_import_local_package_rejects_missing_invalid_and_empty_packages(tmp_path):
    data_dir = tmp_path / "data"
    registry = SkillRegistry(DummyRepository(str(data_dir)), DummyReferenceCacheRepository())

    missing_dir = tmp_path / "missing"
    missing_dir.mkdir()
    missing = registry.import_local_package(str(missing_dir))
    assert missing["ok"] is False
    assert "skill.json" in missing["error"]

    invalid_dir = tmp_path / "invalid"
    invalid_dir.mkdir()
    (invalid_dir / "skill.json").write_text("{not json", encoding="utf-8")
    invalid = registry.import_local_package(str(invalid_dir))
    assert invalid["ok"] is False

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    (empty_dir / "skill.json").write_text(
        json.dumps({"id": "empty", "rules": [{"id": "bad", "kind": "workflow"}]}),
        encoding="utf-8",
    )
    empty = registry.import_local_package(str(empty_dir))
    assert empty["ok"] is False
    assert empty["rule_count"] == 0
    assert not (data_dir / "skills" / "empty" / "skill.json").exists()


def test_import_local_package_allows_partial_diagnostics(tmp_path):
    data_dir = tmp_path / "data"
    source_dir = tmp_path / "partial"
    source_dir.mkdir()
    (source_dir / "skill.json").write_text(
        json.dumps(
            {
                "id": "partial",
                "rules": [
                    {"id": "bad", "kind": "workflow"},
                    {"id": "good", "summary": "Good rule.", "kind": "workflow", "scope": "global"},
                ],
            }
        ),
        encoding="utf-8",
    )

    registry = SkillRegistry(DummyRepository(str(data_dir)), DummyReferenceCacheRepository())
    result = registry.import_local_package(str(source_dir))

    assert result["ok"] is True
    assert result["rule_count"] == 1
    assert result["scopes"] == ["global"]
    assert any(item.get("error") == "missing summary" for item in result["diagnostics"])
    rules, diagnostics = registry.load_local_rules()
    assert any(item.get("error") == "missing summary" for item in diagnostics)
    assert [rule.id for rule in rules] == ["partial:good"]
