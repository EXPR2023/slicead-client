from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from slicead.application.utils.incremental_update import apply_patch_to_app_dir, has_write_access, write_json_file


def updater_log_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Slicead" / "logs" / "updater.log"


def log_updater(message: str) -> None:
    path = updater_log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")


def load_update_config(config_path: str | Path) -> dict[str, Any]:
    with Path(config_path).open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("updater config must be a JSON object")
    required = ["app_dir", "main_exe", "patch_zip", "target_version"]
    for key in required:
        if not str(data.get(key, "") or "").strip():
            raise ValueError(f"updater config missing {key}")
    return data


def wait_for_process_exit(pid: int, timeout_seconds: float = 60.0) -> None:
    if pid <= 0:
        return
    if os.name == "nt":
        SYNCHRONIZE = 0x00100000
        WAIT_OBJECT_0 = 0
        WAIT_TIMEOUT = 0x00000102
        handle = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
        if not handle:
            return
        try:
            deadline = time.time() + timeout_seconds
            while time.time() < deadline:
                result = ctypes.windll.kernel32.WaitForSingleObject(handle, 500)
                if result == WAIT_OBJECT_0:
                    return
                if result != WAIT_TIMEOUT:
                    return
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
        return
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(0.5)


def relaunch_elevated(config_path: str | Path) -> bool:
    if os.name != "nt":
        return False
    executable = Path(sys.executable).resolve()
    params = f'--config "{Path(config_path).resolve()}" --elevated'
    try:
        result = ctypes.windll.shell32.ShellExecuteW(None, "runas", str(executable), params, None, 1)
    except Exception as exc:
        log_updater(f"elevation failed: {exc}")
        return False
    return int(result) > 32


def restart_main_exe(main_exe: str | Path) -> bool:
    path = Path(main_exe)
    if not path.exists():
        return False
    try:
        subprocess.Popen([str(path)], cwd=str(path.parent), close_fds=True)
        return True
    except Exception as exc:
        log_updater(f"restart failed: {exc}")
        return False


def run_updater(config_path: str | Path, elevated: bool = False) -> int:
    try:
        cfg = load_update_config(config_path)
        app_dir = Path(str(cfg["app_dir"])).resolve()
        current_pid = int(cfg.get("current_pid", 0) or 0)
        wait_for_process_exit(current_pid)
        if not has_write_access(app_dir):
            if not elevated and relaunch_elevated(config_path):
                return 0
            raise PermissionError(f"cannot write to app directory: {app_dir}")
        state_dir = Path(str(cfg.get("state_dir", "") or Path(config_path).parent))
        result = apply_patch_to_app_dir(app_dir, str(cfg["patch_zip"]), state_dir=state_dir)
        write_json_file(Path(config_path).with_name("updater_result.json"), result)
        log_updater(f"update ok target={cfg.get('target_version')}")
        if bool(cfg.get("restart_after_update", True)):
            restart_main_exe(str(cfg["main_exe"]))
        return 0
    except Exception as exc:
        log_updater(f"update failed: {exc}")
        try:
            write_json_file(Path(config_path).with_name("updater_result.json"), {"ok": False, "message": str(exc), "updated_at": time.time()})
        except Exception:
            pass
        return 1
