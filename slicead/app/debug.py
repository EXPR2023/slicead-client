"""Debug flags & diagnostics helpers.

目标：把“是否开启调试/如何输出日志”的逻辑集中在一个文件里，
避免在业务代码里散落环境变量判断与 print。

约定：
- 通过环境变量开启（默认关闭）
- 保持兼容：SLICEAD_DEBUG_OCR=1 仍然生效
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Iterable, Optional


def _env_truthy(name: str, default: str = "0") -> bool:
    v = os.environ.get(name, default)
    return str(v).strip().lower() in {"1", "true", "yes", "y", "on"}


# ---- Public flags ----

def ocr_enabled() -> bool:
    return _env_truthy("SLICEAD_DEBUG_OCR", "0")


def text_selection_enabled() -> bool:
    # 文字选择覆盖层的额外调试绘制（性能影响很大）
    return _env_truthy("SLICEAD_DEBUG_TEXT_SELECTION", "0")


def library_recovery_enabled() -> bool:
    # 库修复/路径迁移相关的诊断输出与 recovery.log 写入
    return _env_truthy("SLICEAD_DEBUG_LIBRARY", "0") or _env_truthy("SLICEAD_DEBUG_LIBRARY_RECOVERY", "0")


def app_root_dir() -> Path:
    """Resolve writable app root for both source and PyInstaller modes."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def logs_dir() -> Path:
    root = app_root_dir() / "logs"
    try:
        root.mkdir(parents=True, exist_ok=True)
        return root
    except Exception:
        # Fall back to current directory when app root is not writable.
        fallback = Path.cwd() / "logs"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def _classify_log_filename(filename: str) -> str:
    name = Path(filename).name.lower()
    if name in {"error.log", "error_log.txt"}:
        return "error.log"
    if name in {"toc_diag.log", "recovery.log", "debug.log"}:
        return "debug.log"
    if name == "app.log" or name.endswith(".log"):
        return "app.log"
    return "app.log"


def resolve_log_path(filename: str) -> Path:
    return logs_dir() / _classify_log_filename(filename)


# ---- Logging helpers ----

def _print(prefix: str, message: str):
    print(f"[{prefix}] {message}")


def ocr(message: str):
    if ocr_enabled():
        _print("OCR-DIAG", message)


def library(message: str):
    if library_recovery_enabled():
        _print("LIB-DIAG", message)


def append_logfile(filename: str, lines: Iterable[str], *, enabled: Optional[bool] = None):
    """Append lines to unified logs directory.

    Only writes when enabled (defaults to library_recovery_enabled()).
    """
    if enabled is None:
        enabled = library_recovery_enabled()
    if not enabled:
        return

    try:
        p = resolve_log_path(filename)
        with p.open("a", encoding="utf-8") as f:
            for line in lines:
                f.write(str(line).rstrip("\n") + "\n")
    except Exception:
        # 调试写文件失败不应影响主流程
        pass


def timestamp() -> str:
    return time.strftime("%H:%M:%S")
