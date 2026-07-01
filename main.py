import sys
import os
import faulthandler

# 抑制 OpenTelemetry 遥测错误（版本不兼容导致的 capture() 签名冲突）
os.environ.setdefault("OTEL_SDK_DISABLED", "true")
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
os.environ.setdefault("CHROMA_ANONYMIZED_TELEMETRY", "False")

# 捕获原生层崩溃（PyMuPDF/fitz 等 C 扩展的段错误）
# 崩溃堆栈写入 logs/crash.log，便于定位无声退出的根因
_crash_log_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
os.makedirs(_crash_log_dir, exist_ok=True)
_crash_log_path = os.path.join(_crash_log_dir, "crash.log")
faulthandler.enable(file=open(_crash_log_path, "w"))

# --- 注册 CUDA 库目录 (Windows) ---
# 允许开发环境下从 libs_cuda 目录加载 DLL，无需复制到系统目录或根目录
if os.name == 'nt' and hasattr(os, 'add_dll_directory'):
    libs_cuda_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'libs_cuda')
    if os.path.exists(libs_cuda_path):
        try:
            os.add_dll_directory(libs_cuda_path)
            # 同时更新 PATH，以防某些依赖（如 onnxruntime 的某些底层调用）仍依赖 PATH 查找
            os.environ['PATH'] = libs_cuda_path + os.pathsep + os.environ['PATH']
            # print(f"已添加 CUDA 库目录: {libs_cuda_path}")
        except Exception as e:
            print(f"无法添加 CUDA 库目录: {e}")

from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QFont
from PySide6.QtCore import qInstallMessageHandler, QtMsgType

from slicead.app.exceptions import setup_exception_hook
from slicead.infrastructure.mupdf_logging import configure_mupdf_logging
from slicead.ui.styles.theme_manager import ThemePresets, ThemeEngine

configure_mupdf_logging()

from slicead.ui.main_window import MainWindow

def custom_qt_message_handler(mode, context, message):
    """自定义 Qt 消息处理器，用于过滤特定的无害警告"""
    # 忽略字体字号警告 (在高 DPI 下可能出现的误报)
    if "QFont::setPointSize" in message and "Point size <= 0" in message:
        return

    # 简单的控制台输出格式
    mode_str = {
        QtMsgType.QtDebugMsg: "[Qt Debug]",
        QtMsgType.QtInfoMsg: "[Qt Info]",
        QtMsgType.QtWarningMsg: "[Qt Warning]",
        QtMsgType.QtCriticalMsg: "[Qt Critical]",
        QtMsgType.QtFatalMsg: "[Qt Fatal]"
    }.get(mode, "[Qt Message]")
    
    print(f"{mode_str} {message}")

if __name__ == "__main__":
    # 1. 设置日志与异常捕获
    qInstallMessageHandler(custom_qt_message_handler)

    setup_exception_hook()

    # 2. 启动应用
    app = QApplication(sys.argv)
    
    # [防范] 应用全局默认设置 (强制字体等)
    ThemeEngine.apply_global_defaults(app)

    # 3. 设置样式
    default_style = ThemeEngine.generate_stylesheet(ThemePresets.DEEP_SPACE)
    ThemeEngine.set_runtime_accent_color(app, ThemePresets.DEEP_SPACE.accent)
    app.setStyleSheet(default_style)
    ThemeEngine.install_combobox_arrow_style(app)
    
    # 4. 创建并显示主窗口
    window = MainWindow()
    app.aboutToQuit.connect(lambda: window._shutdown_background_tasks(reason="aboutToQuit"))
    window.show()
    
    sys.exit(app.exec())
