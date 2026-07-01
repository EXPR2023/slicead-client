import sys
import traceback
from pathlib import Path

from . import debug


def setup_exception_hook(log_filename: str | Path | None = None):
    """配置全局异常捕获"""
    target_path = debug.resolve_log_path("error.log") if log_filename is None else Path(log_filename)
    
    def exception_hook(exctype, value, tb):
        if exctype in {KeyboardInterrupt, SystemExit}:
            sys.__excepthook__(exctype, value, tb)
            return

        error_msg = ''.join(traceback.format_exception(exctype, value, tb))
        print(f"未处理的异常: {error_msg}")
        
        # 写入日志
        try:
            target_path.parent.mkdir(parents=True, exist_ok=True)
            with target_path.open("a", encoding="utf-8") as f:
                f.write(f"{error_msg}\n")
        except Exception as e:
            print(f"无法写入错误日志: {e}")

        # 尽量用 UI 给用户可见反馈，避免直接崩溃退出。
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox

            app = QApplication.instance()
            if app is not None:
                QMessageBox.critical(
                    None,
                    "程序异常",
                    f"发生未处理异常，已记录日志。\n{str(value)}",
                )
            else:
                print(f"发生未处理异常，已记录日志: {value}")
        except Exception as ui_exc:
            print(f"无法显示异常弹窗: {ui_exc}")

    sys.excepthook = exception_hook
