from __future__ import annotations

import hashlib
import json
import os
import posixpath
import shutil
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from slicead.application.utils.app_info import is_newer_version, version_sort_key


APP_NAME = "Slicead"
UPDATE_SCHEMA_VERSION = 1
SUPPORTED_INCREMENTAL_VARIANT = "C"


def normalize_relpath(value: str) -> str:
    raw = str(value or "").replace("\\", "/").strip()
    if not raw or raw.startswith("/") or raw.startswith("../") or "/../" in raw or raw == "..":
        raise ValueError(f"unsafe update path: {value!r}")
    normalized = posixpath.normpath(raw).replace("\\", "/")
    if normalized in {"", "."} or normalized.startswith("../") or normalized == "..":
        raise ValueError(f"unsafe update path: {value!r}")
    return normalized


def sha256_file(path: str | Path) -> str:
    hasher = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def manifest_sha256(payload: dict[str, Any]) -> str:
    return sha256_bytes(canonical_json_bytes(payload))


def generate_files_manifest(root_dir: str | Path, version: str, variant: str = "C", delete_paths: list[str] | None = None) -> dict[str, Any]:
    root = Path(root_dir)
    if not root.exists():
        raise FileNotFoundError(str(root))
    files: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        files.append({"path": rel, "size": path.stat().st_size, "sha256": sha256_file(path)})
    return {
        "schema_version": UPDATE_SCHEMA_VERSION,
        "app": APP_NAME,
        "variant": str(variant or "").upper(),
        "version": str(version or "").strip(),
        "files": files,
        "delete_paths": [normalize_relpath(item) for item in (delete_paths or [])],
    }


def _manifest_file_map(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for item in manifest.get("files", []) or []:
        if not isinstance(item, dict):
            continue
        rel = normalize_relpath(str(item.get("path", "")))
        result[rel] = {
            "path": rel,
            "size": int(item.get("size", 0) or 0),
            "sha256": str(item.get("sha256", "") or "").strip().lower(),
        }
    return result


@dataclass(frozen=True)
class PatchBuildResult:
    patch_manifest: dict[str, Any]
    changed_files: list[str]


def build_patch_zip(
    base_manifest: dict[str, Any],
    target_manifest: dict[str, Any],
    target_root: str | Path,
    patch_zip: str | Path,
) -> PatchBuildResult:
    base_files = _manifest_file_map(base_manifest)
    target_files = _manifest_file_map(target_manifest)
    changed_files: list[dict[str, Any]] = []
    deleted_files: list[dict[str, Any]] = []

    for rel, target in sorted(target_files.items()):
        base = base_files.get(rel)
        if not base or base.get("sha256") != target.get("sha256") or int(base.get("size", 0)) != int(target.get("size", 0)):
            changed_files.append(
                {
                    "path": rel,
                    "size": int(target.get("size", 0)),
                    "sha256": target["sha256"],
                    "base_sha256": str(base.get("sha256", "") if base else ""),
                }
            )
    for rel, base in sorted(base_files.items()):
        if rel not in target_files:
            deleted_files.append({"path": rel, "base_sha256": str(base.get("sha256", ""))})

    patch_manifest = {
        "schema_version": UPDATE_SCHEMA_VERSION,
        "app": APP_NAME,
        "variant": str(target_manifest.get("variant", "") or "").upper(),
        "from_version": str(base_manifest.get("version", "") or "").strip(),
        "to_version": str(target_manifest.get("version", "") or "").strip(),
        "base_files_manifest_sha256": manifest_sha256(base_manifest),
        "target_files_manifest_sha256": manifest_sha256(target_manifest),
        "changed_files": changed_files,
        "delete_paths": [item["path"] for item in deleted_files],
        "deleted_files": deleted_files,
    }

    target_root_path = Path(target_root)
    patch_path = Path(patch_zip)
    patch_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(patch_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("patch_manifest.json", json.dumps(patch_manifest, ensure_ascii=False, indent=2))
        for item in changed_files:
            rel = item["path"]
            archive.write(target_root_path / rel, f"files/{rel}")
    return PatchBuildResult(patch_manifest=patch_manifest, changed_files=[item["path"] for item in changed_files])


def load_json_file(path: str | Path) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"JSON object required: {path}")
    return data


def select_incremental_patch(update_payload: dict[str, Any], current_version: str, variant: str = "C") -> dict[str, Any] | None:
    if str(variant or "").upper() != SUPPORTED_INCREMENTAL_VARIANT:
        return None
    if not bool(update_payload.get("incremental_available", False)):
        return None
    patches = update_payload.get("patches", [])
    if not isinstance(patches, list):
        return None
    current = str(current_version or "").strip()
    candidates = [
        item
        for item in patches
        if isinstance(item, dict) and str(item.get("from_version", "") or "").strip() == current
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda item: version_sort_key(str(item.get("to_version", "") or "")))


def write_json_file(path: str | Path, payload: dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def safe_extract_patch(patch_zip: str | Path, target_dir: str | Path) -> dict[str, Any]:
    destination = Path(target_dir)
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(patch_zip, "r") as archive:
        names = archive.namelist()
        if "patch_manifest.json" not in names:
            raise ValueError("patch_manifest.json missing")
        for name in names:
            clean = normalize_relpath(name)
            if clean != name.replace("\\", "/").strip():
                raise ValueError(f"unsafe archive path: {name}")
        archive.extractall(destination)
    return load_json_file(destination / "patch_manifest.json")


def _copy_existing_for_backup(app_dir: Path, backup_dir: Path, rel: str) -> None:
    source = app_dir / rel
    if source.exists():
        target = backup_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def _restore_backup(app_dir: Path, backup_dir: Path, affected_paths: list[str]) -> None:
    for rel in affected_paths:
        target = app_dir / rel
        backup = backup_dir / rel
        if backup.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup, target)
        elif target.exists():
            target.unlink()


def _assert_existing_base(app_dir: Path, patch_manifest: dict[str, Any]) -> None:
    for item in patch_manifest.get("changed_files", []) or []:
        rel = normalize_relpath(str(item.get("path", "")))
        base_sha = str(item.get("base_sha256", "") or "").strip().lower()
        target = app_dir / rel
        if base_sha and (not target.exists() or sha256_file(target) != base_sha):
            raise RuntimeError(f"local file changed before update: {rel}")
    for item in patch_manifest.get("deleted_files", []) or []:
        rel = normalize_relpath(str(item.get("path", "")))
        base_sha = str(item.get("base_sha256", "") or "").strip().lower()
        target = app_dir / rel
        if base_sha and (not target.exists() or sha256_file(target) != base_sha):
            raise RuntimeError(f"local file changed before delete: {rel}")


def _assert_staged_files(staging_dir: Path, patch_manifest: dict[str, Any]) -> None:
    for item in patch_manifest.get("changed_files", []) or []:
        rel = normalize_relpath(str(item.get("path", "")))
        target = staging_dir / "files" / rel
        if not target.exists():
            raise RuntimeError(f"patch file missing: {rel}")
        expected = str(item.get("sha256", "") or "").strip().lower()
        if expected and sha256_file(target) != expected:
            raise RuntimeError(f"patch file hash mismatch: {rel}")


def _assert_installed_files(app_dir: Path, patch_manifest: dict[str, Any]) -> None:
    for item in patch_manifest.get("changed_files", []) or []:
        rel = normalize_relpath(str(item.get("path", "")))
        target = app_dir / rel
        if not target.exists():
            raise RuntimeError(f"installed file missing: {rel}")
        expected = str(item.get("sha256", "") or "").strip().lower()
        if expected and sha256_file(target) != expected:
            raise RuntimeError(f"installed file hash mismatch: {rel}")


def apply_patch_to_app_dir(app_dir: str | Path, patch_zip: str | Path, state_dir: str | Path | None = None) -> dict[str, Any]:
    app_path = Path(app_dir).resolve()
    if not app_path.exists():
        raise FileNotFoundError(str(app_path))
    state_path = Path(state_dir) if state_dir else Path(tempfile.gettempdir()) / "SliceadUpdates"
    staging = state_path / "staging" / str(int(time.time() * 1000))
    backup = state_path / "backup" / str(int(time.time() * 1000))
    affected: list[str] = []
    try:
        patch_manifest = safe_extract_patch(patch_zip, staging)
        _assert_existing_base(app_path, patch_manifest)
        _assert_staged_files(staging, patch_manifest)
        changed = [normalize_relpath(str(item.get("path", ""))) for item in patch_manifest.get("changed_files", []) or []]
        deleted = [normalize_relpath(str(item)) for item in patch_manifest.get("delete_paths", []) or []]
        affected = sorted(set(changed + deleted))
        for rel in affected:
            _copy_existing_for_backup(app_path, backup, rel)
        for rel in changed:
            source = staging / "files" / rel
            target = app_path / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        for rel in deleted:
            target = app_path / rel
            if target.exists():
                target.unlink()
        _assert_installed_files(app_path, patch_manifest)
        state = {
            "ok": True,
            "updated_at": time.time(),
            "target_version": str(patch_manifest.get("to_version", "") or ""),
            "patch_zip": str(Path(patch_zip)),
        }
        write_json_file(app_path / "update_state.json", state)
        return state
    except Exception:
        if affected:
            _restore_backup(app_path, backup, affected)
        raise


def has_write_access(directory: str | Path) -> bool:
    target_dir = Path(directory)
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        probe = target_dir / f".slicead-write-test-{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False
