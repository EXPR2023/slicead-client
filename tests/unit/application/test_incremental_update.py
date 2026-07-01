from __future__ import annotations

import shutil

import pytest

from slicead.application.utils.incremental_update import (
    apply_patch_to_app_dir,
    build_patch_zip,
    generate_files_manifest,
    normalize_relpath,
    select_incremental_patch,
    sha256_file,
)
from tools.generate_update_artifacts import generate_update_artifacts


def _write(root, rel, text):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _hash_tree(root):
    return {
        path.relative_to(root).as_posix(): sha256_file(path)
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.name != "update_state.json"
    }


def test_manifest_patch_generation_and_apply_recreates_target(tmp_path):
    base = tmp_path / "base"
    target = tmp_path / "target"
    app = tmp_path / "app"
    _write(base, "Slicead.exe", "old exe")
    _write(base, "_internal/a.txt", "old a")
    _write(base, "_internal/delete.txt", "gone")
    shutil.copytree(base, app)
    _write(target, "Slicead.exe", "new exe")
    _write(target, "_internal/a.txt", "old a")
    _write(target, "_internal/new.txt", "new")

    base_manifest = generate_files_manifest(base, "0.3.0-alpha", "C")
    target_manifest = generate_files_manifest(target, "0.3.1-alpha", "C")
    patch_zip = tmp_path / "patch.zip"
    build_patch_zip(base_manifest, target_manifest, target, patch_zip)

    apply_patch_to_app_dir(app, patch_zip, state_dir=tmp_path / "state")

    assert _hash_tree(app) == _hash_tree(target)
    assert (app / "update_state.json").exists()


def test_apply_patch_rejects_modified_base_file_and_rolls_back(tmp_path):
    base = tmp_path / "base"
    target = tmp_path / "target"
    app = tmp_path / "app"
    _write(base, "Slicead.exe", "old exe")
    _write(target, "Slicead.exe", "new exe")
    shutil.copytree(base, app)
    base_manifest = generate_files_manifest(base, "0.3.0-alpha", "C")
    target_manifest = generate_files_manifest(target, "0.3.1-alpha", "C")
    patch_zip = tmp_path / "patch.zip"
    build_patch_zip(base_manifest, target_manifest, target, patch_zip)
    _write(app, "Slicead.exe", "user changed")

    with pytest.raises(RuntimeError):
        apply_patch_to_app_dir(app, patch_zip, state_dir=tmp_path / "state")

    assert (app / "Slicead.exe").read_text(encoding="utf-8") == "user changed"


def test_generate_update_artifacts_selects_patch_for_current_version(tmp_path):
    dist = tmp_path / "dist" / "Slicead-C"
    updates = tmp_path / "updates"
    _write(dist, "Slicead.exe", "v1")
    generate_update_artifacts(dist, "0.3.0-alpha", updates)
    _write(dist, "Slicead.exe", "v2")
    latest = generate_update_artifacts(dist, "0.3.1-alpha", updates)
    payload = {"incremental_available": True, "patches": latest["patches"]}

    patch = select_incremental_patch(payload, "0.3.0-alpha", "C")

    assert patch is not None
    assert patch["to_version"] == "0.3.1-alpha"
    assert (updates / "C" / "0.3.0-alpha_to_0.3.1-alpha" / "patch.zip").exists()


def test_normalize_relpath_rejects_path_traversal():
    with pytest.raises(ValueError):
        normalize_relpath("../Slicead.exe")
