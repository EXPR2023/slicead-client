# -*- mode: python ; coding: utf-8 -*-

from __future__ import annotations

from pathlib import Path
import os
import sys
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules, copy_metadata


def _pick_existing(paths: list[Path]) -> str | None:
    for p in paths:
        if p.exists():
            return str(p)
    return None


def _is_test_artifact_path(path_str: str) -> bool:
    """Return True when a data file path points to tests/fixtures-like content."""
    normalized = path_str.replace('\\', '/').lower()
    blocked_parts = (
        '/tests/',
        '/test/',
        '/testing/',
        '/fixtures/',
        '/__pycache__/',
    )
    return normalized.endswith('/pytest.ini') or any(part in normalized for part in blocked_parts)


def _is_log_artifact_path(path_str: str) -> bool:
    """Return True when a data file path points to runtime logs."""
    normalized = path_str.replace('\\', '/').lower()
    return '/logs/' in normalized or normalized.endswith('.log') or normalized.endswith('error_log.txt')


def _filter_non_test_datas(datas: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Drop test/log related data files to avoid packaging runtime artifacts."""
    return [item for item in datas if not _is_test_artifact_path(item[0]) and not _is_log_artifact_path(item[0])]


def _filter_non_test_hiddenimports(imports: list[str]) -> list[str]:
    """Drop test modules collected from third-party packages."""
    result: list[str] = []
    for name in imports:
        normalized = str(name or "").lower()
        parts = normalized.split(".")
        if any(part in {"test", "tests", "testing"} for part in parts):
            continue
        result.append(name)
    return result


def _is_ort_gpu_provider_dll(path_str: str) -> bool:
    """Return True for ONNX Runtime GPU provider binaries that B variant must exclude."""
    lower_name = Path(path_str).name.lower()
    return lower_name in {"onnxruntime_providers_cuda.dll", "onnxruntime_providers_tensorrt.dll"}


def _normalize_variant(value: str | None) -> str:
    variant = (value or "A").strip().upper()
    if variant not in {"A", "B", "C"}:
        raise SystemExit(f"Invalid SLICEAD_VARIANT={value!r}. Expected one of: A, B, C.")
    return variant


_ROOT = Path(globals().get('SPECPATH', Path.cwd())).resolve()
_PY_PREFIX = Path(sys.prefix).resolve()
_BUILD_VARIANT = _normalize_variant(os.environ.get("SLICEAD_VARIANT"))
_VARIANT_RUNTIME_HOOK = _ROOT / "build" / "variant_runtime_hooks" / f"pyi_rth_slicead_variant_{_BUILD_VARIANT}.py"
_VARIANT_RUNTIME_HOOK.parent.mkdir(parents=True, exist_ok=True)
_VARIANT_RUNTIME_HOOK.write_text(
    f"import os\nos.environ['SLICEAD_BUILD_VARIANT'] = {_BUILD_VARIANT!r}\n",
    encoding="utf-8",
)


def _add_runtime_dll(target: list[tuple[str, str]], dll_name: str) -> None:
    dll_path = _pick_existing(
        [
            _ROOT / ".conda" / dll_name,
            _ROOT / ".conda" / "Library" / "bin" / dll_name,
            _PY_PREFIX / dll_name,
            _PY_PREFIX / "Library" / "bin" / dll_name,
        ]
    )
    if dll_path:
        target.append((dll_path, "."))

# 目标：即使目标机未安装 VC++ Redistributable，也能加载 python311.dll。
# 经验上，缺失 vcruntime140*.dll 会导致启动时报："Failed to start embedded python interpreter!"
_VC_RUNTIME_DLLS: list[tuple[str, str]] = []
for _dll_name in (
    "vcruntime140.dll",
    "vcruntime140_1.dll",
    "vcruntime140_threads.dll",
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "concrt140.dll",
):
    _add_runtime_dll(_VC_RUNTIME_DLLS, _dll_name)

# A/B 版启用 OCR，会触发 numpy/rapidocr；补齐 oneMKL 运行时避免启动期缺库。
if _BUILD_VARIANT in {"A", "B"}:
    for _dll_name in (
        "mkl_intel_thread.2.dll",
        "mkl_core.2.dll",
        "mkl_avx2.2.dll",
        "mkl_def.2.dll",
        "libiomp5md.dll",
    ):
        _add_runtime_dll(_VC_RUNTIME_DLLS, _dll_name)


variant_datas: list[tuple[str, str]] = [
    ('slicead/assets', 'assets'),
    ('../../LICENSE', '.'),
    ('../../NOTICE', '.'),
    ('../../docs/THIRD_PARTY_NOTICES.md', '.'),
    ('../../licenses', 'licenses'),
]
variant_binaries: list[tuple[str, str]] = []
hiddenimports = ['PySide6.QtPdf', 'PySide6.QtPdfWidgets', 'PySide6.QtWebEngineWidgets', 'PySide6.QtWebChannel']
excludes = ['tests', 'pytest', '_pytest']

if _BUILD_VARIANT in {"A", "B"}:
    # Chroma imports several implementation modules dynamically and needs migration
    # SQL/YAML files at runtime when creating a persistent local vector store.
    chroma_datas = collect_data_files(
        'chromadb',
        includes=['**/*.sql', '**/*.yaml', '**/*.yml', '**/*.json'],
    )
    try:
        chroma_datas.extend(copy_metadata('chromadb'))
    except Exception:
        pass
    variant_datas.extend(_filter_non_test_datas(chroma_datas))
    for _name in _filter_non_test_hiddenimports(collect_submodules('chromadb')):
        if _name not in hiddenimports:
            hiddenimports.append(_name)

    rapidocr_datas, rapidocr_bins, rapidocr_hidden = collect_all('rapidocr_onnxruntime')
    rapidocr_datas = _filter_non_test_datas(rapidocr_datas)
    ort_datas = _filter_non_test_datas(collect_data_files('onnxruntime'))
    if _BUILD_VARIANT == "B":
        # B variant is CPU-only OCR: keep onnxruntime core but drop GPU providers.
        ort_datas = [item for item in ort_datas if not _is_ort_gpu_provider_dll(item[0])]
    variant_datas.extend(rapidocr_datas)
    variant_binaries.extend(rapidocr_bins)
    variant_datas.extend(ort_datas)
    for _name in rapidocr_hidden:
        if _name not in hiddenimports:
            hiddenimports.append(_name)
    if 'rapidocr_onnxruntime' not in hiddenimports:
        hiddenimports.append('rapidocr_onnxruntime')
    if 'onnxruntime' not in hiddenimports:
        hiddenimports.append('onnxruntime')
else:
    excludes.extend(['chromadb', 'rapidocr_onnxruntime', 'onnxruntime'])


a = Analysis(
    ['../../main.py'],
    pathex=[],
    binaries=_VC_RUNTIME_DLLS + variant_binaries,
    datas=variant_datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(_VARIANT_RUNTIME_HOOK)],
    # 明确排除测试与 pytest 相关模块，避免误随包进入安装产物。
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

collect_binaries = a.binaries
if _BUILD_VARIANT == "B":
    # B variant excludes ORT GPU provider DLLs collected via hook binaries.
    collect_binaries = [
        item
        for item in a.binaries
        if not any(isinstance(part, str) and _is_ort_gpu_provider_dll(part) for part in item)
    ]

pyz = PYZ(a.pure)

updater_a = Analysis(
    ['updater_main.py'],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
updater_pyz = PYZ(updater_a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Slicead',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='slicead\\assets\\sliceadsc.ico',
)
updater_exe = EXE(
    updater_pyz,
    updater_a.scripts,
    [],
    exclude_binaries=True,
    name='SliceadUpdater',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='slicead\\assets\\sliceadsc.ico',
)
coll = COLLECT(
    exe,
    updater_exe,
    collect_binaries,
    updater_a.binaries,
    a.datas,
    updater_a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name=f'Slicead-{_BUILD_VARIANT}',
)

