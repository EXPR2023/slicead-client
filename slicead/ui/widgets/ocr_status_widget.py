import os
from typing import Any

from PySide6.QtWidgets import QWidget, QHBoxLayout, QLabel, QProgressBar, QPushButton, QMessageBox
from PySide6.QtCore import Qt, Slot, QSize, QRectF
from PySide6.QtGui import QIcon, QPixmap, QPainter, QColor, QPainterPath


class OcrStatusWidget(QWidget):
    """
    统一任务状态组件。
    可复用显示倾斜校正、OCR 与向量化任务进度，并提供暂停/继续、取消操作。
    """
    def __init__(self, ocr_service, rag_service=None, parent=None):
        super().__init__(parent)
        self.service = ocr_service
        self.ocr_service = ocr_service
        self.rag_service = rag_service
        self._active_task_type = ""
        self._active_filepath = ""
        self._last_ocr_estimate = ""
        self._pause_icon = QIcon()
        self._play_icon = QIcon()
        self._cancel_icon = QIcon()
        self.setup_ui()
        self.setup_connections()

    def setup_ui(self):
        # 紧凑的水平布局
        # [Fix] 这里的变量名改为 main_layout 避免与 QWidget.layout() 方法名冲突
        self.main_layout = QHBoxLayout(self)
        self.main_layout.setContentsMargins(10, 0, 10, 0)
        self.main_layout.setSpacing(12) 

        # 1. 进度条 (Pill Shape with text)
        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedSize(160, 18) # 增加高度
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.progress_bar.setFormat("%p%") # 显示百分比
        
        # 美化进度条样式
        self.normal_bar_style = """
            QProgressBar {
                border: 1px solid rgba(255, 255, 255, 0.1);
                background-color: rgba(30, 31, 34, 0.6);
                border-radius: 9px;
                color: #ffffff;
                font-weight: bold;
                font-size: 8pt;
                font-family: 'Segoe UI', sans-serif;
            }
            QProgressBar::chunk {
                background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #4f86f7, stop:1 #60a5fa);
                border-radius: 9px;
            }
        """
        self.paused_bar_style = """
            QProgressBar {
                border: 1px solid rgba(255, 255, 255, 0.1);
                background-color: rgba(30, 31, 34, 0.6);
                border-radius: 9px;
                color: #e5e7eb;
                font-weight: bold;
                font-size: 8pt;
            }
            QProgressBar::chunk {
                background-color: #d4ac0d; /* Warning color for pause */
                border-radius: 9px;
            }
        """
        self.progress_bar.setStyleSheet(self.normal_bar_style)
        self.main_layout.addWidget(self.progress_bar)

        # 2. 状态标签 (显示 "剩余 00:00")
        self.lbl_status = QLabel("Ready")
        self.lbl_status.setCursor(Qt.CursorShape.WhatsThisCursor) # 修正: 使用 WhatsThisCursor 代替 HelpCursor
        self.lbl_status.setAttribute(Qt.WidgetAttribute.WA_Hover) # 启用 Hover
        # 增加交互反馈：悬停时背景变亮，提示更多信息
        self.lbl_status.setStyleSheet("""
            QLabel {
                color: #9cb3c5; 
                font-size: 8pt; 
                font-weight: 600;
                padding: 4px 8px;
                border-radius: 4px;
                background-color: rgba(255, 255, 255, 0.05);
            }
            QLabel:hover {
                color: #ffffff;
                background-color: rgba(255, 255, 255, 0.15);
            }
        """)
        self.main_layout.addWidget(self.lbl_status)

        # 3. 暂停/继续按钮
        self._pause_icon = self._create_icon("pause")
        self._play_icon = self._create_icon("play")
        self._cancel_icon = self._create_icon("cancel")

        self.btn_pause = QPushButton() 
        self.btn_pause.setFixedSize(26, 26) 
        self.btn_pause.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_pause.setToolTip("暂停 OCR")
        self.btn_pause.setAccessibleName("暂停 OCR")
        self.btn_pause.setIcon(self._pause_icon)
        self.btn_pause.setIconSize(QSize(16, 16))
        self.main_layout.addWidget(self.btn_pause)

        # 4. 取消按钮
        self.btn_cancel = QPushButton() 
        self.btn_cancel.setFixedSize(26, 26)
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.setToolTip("取消任务")
        self.btn_cancel.setAccessibleName("取消任务")
        self.btn_cancel.setIcon(self._cancel_icon)
        self.btn_cancel.setIconSize(QSize(16, 16))
        self.main_layout.addWidget(self.btn_cancel)

        # 默认隐藏，有任务时显示
        self.setVisible(False)
        
        # 初始按钮样式 
        self.update_button_styles()

    def _create_icon(self, shape, color="#FFFFFF", logical_size: int = 16):
        """Draw a compact high-DPI icon so the toolbar button stays crisp."""
        dpr = 2.0
        size = int(logical_size * dpr)
        pix = QPixmap(size, size)
        pix.fill(Qt.GlobalColor.transparent)
        
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.scale(dpr, dpr)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        s = float(logical_size)
        
        if shape == "pause":
            bar_w = 4.0
            bar_h = 13.0
            gap = 4.0
            x = (s - (bar_w * 2 + gap)) / 2
            y = (s - bar_h) / 2
            painter.drawRoundedRect(QRectF(x, y, bar_w, bar_h), 1.4, 1.4)
            painter.drawRoundedRect(QRectF(x + bar_w + gap, y, bar_w, bar_h), 1.4, 1.4)
            
        elif shape == "play":
            path = QPainterPath()
            w = 11.5
            h = 13.5
            x = (s - w) / 2 + 1.0
            y = (s - h) / 2
            path.moveTo(x, y)
            path.lineTo(x + w, y + h/2)
            path.lineTo(x, y + h)
            path.closeSubpath()
            painter.drawPath(path)
            
        elif shape == "cancel":
            thickness = 3.0
            edge = 12.0
            center = s / 2
            half = edge / 2
            painter.translate(center, center)
            painter.rotate(45)
            painter.drawRoundedRect(QRectF(-half, -thickness / 2, edge, thickness), 1.2, 1.2)
            painter.drawRoundedRect(QRectF(-thickness / 2, -half, thickness, edge), 1.2, 1.2)

        painter.end()
        pix.setDevicePixelRatio(dpr)
        return QIcon(pix)

    def update_button_styles(self):
        # 更加圆润通透的按钮风格，适应新图标
        base_style = """
            QPushButton {
                background-color: rgba(255, 255, 255, 0.08); 
                border: 1px solid rgba(255, 255, 255, 0.15);
                border-radius: 13px; 
                margin: 0px;
                padding: 0px;
            }
        """
        
        self.btn_pause.setStyleSheet(base_style + """
            QPushButton:hover {
                background-color: rgba(79, 134, 247, 0.9); /* Primary Blue */
                border-color: #4f86f7;
            }
        """)
        
        self.btn_cancel.setStyleSheet(base_style + """
            QPushButton:hover {
                background-color: rgba(232, 17, 35, 0.9); /* Danger Red */
                border-color: #e81123;
            }
        """)

    def setup_connections(self):
        # 按钮事件
        self.btn_pause.clicked.connect(self.toggle_pause)
        self.btn_cancel.clicked.connect(self.request_cancel)

        # OCR 信号
        if self.ocr_service is not None:
            self.ocr_service.progress.connect(self.on_ocr_progress)
            self.ocr_service.estimate.connect(self.on_ocr_estimate)
            self.ocr_service.finished.connect(self.on_ocr_finished)
            self.ocr_service.status.connect(self.on_ocr_status)
            stage_signal = getattr(self.ocr_service, "stageChanged", None)
            if stage_signal is not None:
                stage_signal.connect(self.on_ocr_stage_changed)

        # 向量化信号
        if self.rag_service is not None:
            self.rag_service.progress.connect(self.on_rag_progress)
            self.rag_service.status.connect(self.on_rag_status)
            self.rag_service.finished.connect(self.on_rag_finished)

    def _active_service(self):
        if self._active_task_type == "rag" and self.rag_service is not None:
            return self.rag_service
        if self._active_task_type in {"ocr", "deskew"} and self.ocr_service is not None:
            return self.ocr_service
        if self.ocr_service is not None:
            return self.ocr_service
        return None

    def _is_service_running(self, service: Any) -> bool:
        return bool(service is not None and hasattr(service, "is_running") and service.is_running())

    def _has_running_task(self) -> bool:
        return self._is_service_running(self.ocr_service) or self._is_service_running(self.rag_service)

    def _running_service(self):
        current = self._active_service()
        if self._is_service_running(current):
            return current
        if self._is_service_running(self.rag_service):
            self._active_task_type = "rag"
            return self.rag_service
        if self._is_service_running(self.ocr_service):
            stage = str(getattr(self.ocr_service, "current_stage", "") or "")
            self._active_task_type = "deskew" if stage == "deskew" else "ocr"
            return self.ocr_service
        return current

    def _task_label(self) -> str:
        if self._active_task_type == "rag":
            return "向量化任务"
        if self._active_task_type == "deskew":
            return "倾斜校正"
        return "OCR"

    def _set_task_active(self, task_type: str, filepath: str):
        self._active_task_type = str(task_type or "")
        self._active_filepath = str(filepath or "")
        if not self.isVisible():
            self.setVisible(True)
        if self._active_task_type == "rag":
            self.btn_pause.setToolTip("暂停向量化任务")
            self.btn_cancel.setToolTip("取消向量化任务")
        elif self._active_task_type == "deskew":
            self.btn_pause.setToolTip("暂停倾斜校正")
            self.btn_cancel.setToolTip("取消倾斜校正")
        else:
            self.btn_pause.setToolTip("暂停 OCR (Pause)")
            self.btn_cancel.setToolTip("取消任务 (Cancel)")

    def _set_task_tooltip(self, prefix: str, filepath: str):
        book_name = os.path.basename(str(filepath or ""))
        info_text = f"{prefix}: {book_name}" if book_name else str(prefix or "")
        self.lbl_status.setToolTip(info_text)
        self.progress_bar.setToolTip(info_text)

    def _set_pause_ui(self, paused: bool):
        paused = bool(paused)
        task_label = self._task_label()
        if paused:
            self.btn_pause.setIcon(self._play_icon)
            self.btn_pause.setToolTip(f"继续{task_label}")
            self.btn_pause.setAccessibleName(f"继续{task_label}")
            self.progress_bar.setStyleSheet(self.paused_bar_style)
        else:
            self.btn_pause.setIcon(self._pause_icon)
            self.btn_pause.setToolTip(f"暂停{task_label}")
            self.btn_pause.setAccessibleName(f"暂停{task_label}")
            self.progress_bar.setStyleSheet(self.normal_bar_style)
        self.btn_pause.setProperty("taskPaused", paused)

    def _set_bounded_rag_progress(self, current: int, total: int) -> int:
        total_value = max(0, int(total or 0))
        current_value = max(0, int(current or 0))
        if total_value <= 0:
            self.progress_bar.setRange(0, 0)
            return 0

        running = self._is_service_running(self.rag_service)
        if running and current_value >= total_value:
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(99)
            return 99

        self.progress_bar.setRange(0, total_value)
        self.progress_bar.setValue(min(current_value, total_value))
        return int(round((min(current_value, total_value) / total_value) * 100))

    def _reset_ui(self):
        self._active_task_type = ""
        self._active_filepath = ""
        self._last_ocr_estimate = ""
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setStyleSheet(self.normal_bar_style)
        self.lbl_status.setText("Ready")
        self.setVisible(False)

    @Slot()
    def toggle_pause(self):
        service = self._running_service()
        if service is None or (not hasattr(service, "is_paused")):
            return

        if service.is_paused():
            service.resume_task()
            self._set_pause_ui(False)
            self.lbl_status.setText("继续执行中...")
        else:
            service.pause_task()
            self._set_pause_ui(True)
            if self._active_task_type == "rag":
                self.lbl_status.setText("向量化已暂停")
            elif self._active_task_type == "deskew":
                self.lbl_status.setText("倾斜校正已暂停")
            else:
                self.lbl_status.setText("OCR 已暂停")

    @Slot()
    def request_cancel(self):
        service = self._running_service()
        if service is None or (not hasattr(service, "stop_task")):
            return

        task_name = self._task_label()
        reply = QMessageBox.question(
            self, 
            "取消任务", 
            f"确定要停止当前的{task_name}吗？\n进度将丢失。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            service.stop_task()
            self._reset_ui()

    @Slot(str, str)
    def on_ocr_stage_changed(self, filepath, stage):
        task_type = "deskew" if str(stage or "") == "deskew" else "ocr"
        self._set_task_active(task_type, filepath)
        prefix = "正在倾斜校正" if task_type == "deskew" else "正在 OCR"
        self._set_task_tooltip(prefix, filepath)
        self._set_pause_ui(False if self.ocr_service is None else self.ocr_service.is_paused())
        if task_type == "deskew" and not self._last_ocr_estimate:
            self.lbl_status.setText("倾斜校正中...")

    @Slot(str, int, int)
    def on_ocr_progress(self, filepath, current, total):
        task_type = "deskew" if self._active_task_type == "deskew" else "ocr"
        self._set_task_active(task_type, filepath)
        self._set_task_tooltip("正在倾斜校正" if task_type == "deskew" else "正在 OCR", filepath)
        self._set_pause_ui(False if self.ocr_service is None else self.ocr_service.is_paused())

        total_value = max(0, int(total or 0))
        current_value = max(0, int(current or 0))
        if total_value > 0:
            self.progress_bar.setRange(0, total_value)
            self.progress_bar.setValue(min(current_value, total_value))
        else:
            self.progress_bar.setRange(0, 0)

        if (self.ocr_service is None) or (not self.ocr_service.is_paused()):
            if self._last_ocr_estimate:
                self.lbl_status.setText(self._last_ocr_estimate)
            else:
                self.lbl_status.setText("倾斜校正中..." if task_type == "deskew" else "OCR 处理中...")

    @Slot(str, str)
    def on_ocr_estimate(self, filepath, time_str):
        self._set_task_active("ocr", filepath)
        self._last_ocr_estimate = str(time_str or "").strip()
        if (self.ocr_service is not None) and (not self.ocr_service.is_paused()) and self._last_ocr_estimate:
            self.lbl_status.setText(self._last_ocr_estimate)

    @Slot(str, str)
    def on_ocr_status(self, filepath, msg):
        task_type = "deskew" if self._active_task_type == "deskew" else "ocr"
        self._set_task_active(task_type, filepath)
        if (self.ocr_service is not None) and self.ocr_service.is_paused():
            return
        if not self._last_ocr_estimate:
            self.lbl_status.setText(str(msg or ""))

    @Slot(bool, str, str, str)
    def on_ocr_finished(self, success, msg, old_path, new_path):
        self._last_ocr_estimate = ""
        if self._active_task_type in {"ocr", "deskew"}:
            if self._has_running_task():
                self._set_pause_ui(False)
                return
            self._reset_ui()

    @Slot(str, int, int)
    def on_rag_progress(self, filepath, current, total):
        self._set_task_active("rag", filepath)
        self._set_task_tooltip("正在向量化", filepath)
        self._set_pause_ui(False if self.rag_service is None else self.rag_service.is_paused())

        total_value = max(0, int(total or 0))
        current_value = max(0, int(current or 0))
        if total_value > 0:
            percent = self._set_bounded_rag_progress(current_value, total_value)
            self.lbl_status.setText(f"向量化进度 {percent}%")
        else:
            self.progress_bar.setRange(0, 0)
            self.lbl_status.setText("向量化处理中...")

    @Slot(str, str)
    def on_rag_status(self, filepath, msg):
        self._set_task_active("rag", filepath)
        self._set_task_tooltip("正在向量化", filepath)
        if (self.rag_service is not None) and self.rag_service.is_paused():
            return
        self.lbl_status.setText(str(msg or ""))

    @Slot(bool, str, str, dict)
    def on_rag_finished(self, success, msg, filepath, payload):
        if self._active_task_type == "rag":
            if self._has_running_task():
                self._set_pause_ui(False)
                return
            self._reset_ui()
