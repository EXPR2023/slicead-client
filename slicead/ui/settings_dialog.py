import os
import time

from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QGroupBox,
                               QRadioButton, QLabel, QComboBox, QPushButton,
                               QTabWidget, QWidget, QColorDialog, QFormLayout, 
                               QMessageBox, QLineEdit, QScrollArea, QSpinBox, QFileDialog,
                               QCheckBox, QDoubleSpinBox, QCompleter, QTextEdit,
                               QSizePolicy, QAbstractScrollArea, QAbstractSpinBox)
from PySide6.QtCore import Qt, Signal, QSize, QTimer, QObject, QThread, Slot, QEvent
from PySide6.QtGui import QColor, QKeySequence, QKeyEvent
from slicead.ui.widgets.custom_title_bar import CustomTitleBar

from slicead.domain.models import OcrSettings, StyleSettings, LlmSettings, normalize_tool_capability_mode
try:
    from slicead.application.llm.llm_service import LlmService
except ImportError:
    LlmService = None  # type: ignore[assignment]
from slicead.application.utils.capability_service import CapabilityService
from slicead.app.thread_lifecycle import log_thread_event, stop_qthread
from slicead.ui.styles.theme_manager import ThemeEngine, ThemePresets, ThemePalette
from slicead.ui.widgets.forced_arrow_combo_box import ForcedArrowComboBox
from slicead.ui.i18n import apply_i18n_to_widget, normalize_language, set_app_language

class ColorButton(QPushButton):
    colorChanged = Signal(str)

    def __init__(self, color_hex, parent=None):
        super().__init__(parent)
        self.color_hex = color_hex
        self.setFixedWidth(80)
        self.clicked.connect(self.choose_color)
        self.update_style()

    def update_style(self):
        # 增加 padding 避免颜色与边框视觉重叠
        # 使用 border-radius 与 border 分离内容
        self.setStyleSheet(f"""
            QPushButton {{
                background-color: {self.color_hex};
                border: 2px solid #5c6370; 
                border-radius: 6px;
                margin: 2px;
            }}
            QPushButton:hover {{
                border: 2px solid #d1d5db;
            }}
        """)

    def set_color(self, color_hex):
        self.color_hex = color_hex
        self.update_style()

    def choose_color(self):
        color = QColorDialog.getColor(QColor(self.color_hex), self, "选择颜色")
        if color.isValid():
            new_color = color.name()
            if new_color.lower() == str(self.color_hex).lower():
                return
            self.color_hex = new_color
            self.update_style()
            self.colorChanged.emit(self.color_hex)

class ShortcutRecorderButton(QPushButton):
    """
    一个用于录制快捷键的按钮组件。
    点击进入录制转台，按下键盘获取键值。
    """
    keyRecorded = Signal(str)

    def __init__(self, key_sequence_str="", parent=None):
        super().__init__(key_sequence_str or "无", parent)
        self.key_sequence_str = key_sequence_str
        self.is_recording = False
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus) # [Fix] 必须允许获得焦点
        self.clicked.connect(self.toggle_recording)
        
        # 样式调整
        self.setFixedHeight(30)
        self.update_style()

    def update_style(self):
        # 根据状态改变样式
        border_color = "#4f86f7" if self.is_recording else "#5c6370"
        bg_color = "#3c414f" if self.is_recording else "transparent"
        text_color = "#ffffff" if self.is_recording else "#d1d5db"
        # 增加指示文本
        text = "请输入按键..." if self.is_recording else (self.key_sequence_str or "无")
        self.setText(text)
        
        self.setStyleSheet(f"""
            QPushButton {{
                background-color: {bg_color};
                border: 1px solid {border_color};
                border-radius: 4px;
                color: {text_color};
                text-align: left;
                padding-left: 10px;
            }}
            QPushButton:hover {{
                border: 1px solid #d1d5db;
            }}
        """)

    def toggle_recording(self, checked):
        if checked:
            self.start_recording()
        else:
            self.stop_recording()

    def start_recording(self):
        self.is_recording = True
        self.setChecked(True)
        self.update_style()
        self.setFocus()      # [Fix] 显式设置焦点
        self.grabKeyboard()  # 捕获键盘输入

    def stop_recording(self):
        self.is_recording = False
        self.setChecked(False)
        self.update_style()
        self.releaseKeyboard()

    def keyPressEvent(self, event: QKeyEvent):
        if not self.is_recording:
            # 正常按钮行为 (Space/Enter 可能触发 click)
            super().keyPressEvent(event)
            return

        key = event.key()
        modifiers = event.modifiers()

        # 忽略单纯的修饰键
        if key in (Qt.Key.Key_Control, Qt.Key.Key_Shift, Qt.Key.Key_Alt, Qt.Key.Key_Meta):
            return

        # 处理 Esc 取消
        if key == Qt.Key.Key_Escape:
            self.stop_recording()
            return

        # 处理 Backspace/Delete 清除
        if key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
            self.key_sequence_str = ""
            self.keyRecorded.emit("")
            self.stop_recording()
            return
            
        # [Fix] 解决修饰键组合问题，例如 Ctrl+C
        # Qt 的 Key 并不包含 modifier，需组合
        
        # 提取修饰键（使用 int 位掩码，避免类型检查认为 KeyboardModifier 不可转换为 int）
        mod_mask: int = 0
        if modifiers & Qt.KeyboardModifier.ShiftModifier:
            mod_mask |= Qt.KeyboardModifier.ShiftModifier.value
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            mod_mask |= Qt.KeyboardModifier.ControlModifier.value
        if modifiers & Qt.KeyboardModifier.AltModifier:
            mod_mask |= Qt.KeyboardModifier.AltModifier.value
        if modifiers & Qt.KeyboardModifier.MetaModifier:
            mod_mask |= Qt.KeyboardModifier.MetaModifier.value

        # 组合键值 (key 为 int)
        val: int = int(key) | mod_mask
        
        # 创建序列
        sequence = QKeySequence(val)
        new_key_str = sequence.toString(QKeySequence.SequenceFormat.PortableText)

        # 过滤无效输入
        if not new_key_str:
             return

        self.key_sequence_str = new_key_str
        self.keyRecorded.emit(new_key_str)
        self.stop_recording()

    def focusOutEvent(self, event):
        if self.is_recording:
            self.stop_recording()
        super().focusOutEvent(event)


class LlmModelsFetchWorker(QObject):
    fetched = Signal(int, str, list, dict, bool)
    fetchError = Signal(int, str, str, bool)
    finished = Signal(int)

    def __init__(
        self,
        llm_service: "LlmService",  # type: ignore[valid-type]
        mode_key: str,
        request_id: int,
        force_refresh: bool = False,
        endpoint_override: dict | None = None,
    ):
        super().__init__()
        self.llm_service = llm_service
        self.mode_key = str(mode_key or "copilot")
        self.request_id = int(request_id)
        self.force_refresh = bool(force_refresh)
        self.endpoint_override = dict(endpoint_override or {})

    @Slot()
    def run(self):
        try:
            has_override = bool(self.endpoint_override)
            override_base_url = str(self.endpoint_override.get("base_url", "") or "").strip()
            override_api_key = str(self.endpoint_override.get("api_key", "") or "").strip()
            override_mode = str(self.endpoint_override.get("mode", "differential") or "differential").strip()
            if has_override:
                models = self.llm_service.fetch_available_models_for_endpoint(
                    override_base_url,
                    override_api_key,
                    mode=override_mode,
                    force_refresh=self.force_refresh,
                )
            else:
                models = self.llm_service.fetch_available_models(
                    self.mode_key,
                    force_refresh=self.force_refresh,
                )
            self.fetched.emit(
                self.request_id,
                self.mode_key,
                list(models or []),
                self.llm_service.get_last_models_metadata(),
                self.force_refresh,
            )
        except Exception as exc:
            self.fetchError.emit(
                self.request_id,
                self.mode_key,
                str(exc),
                self.force_refresh,
            )
        finally:
            self.finished.emit(self.request_id)


class SettingsWheelBlockFilter(QObject):
    """Prevent form controls from taking wheel focus while preserving page scroll."""

    _WHEEL_FOCUS_BIT = 4

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Wheel and self.should_filter(watched):
            self._forward_wheel_to_scroll_area(watched, event)
            event.accept()
            return True
        return super().eventFilter(watched, event)

    def prepare_widget(self, widget):
        if not self.should_filter(widget):
            return
        policy = widget.focusPolicy()
        without_wheel_focus = int(policy) & ~self._WHEEL_FOCUS_BIT
        if without_wheel_focus != int(policy):
            widget.setFocusPolicy(Qt.FocusPolicy(without_wheel_focus))

    def should_filter(self, widget) -> bool:
        return isinstance(widget, (QLineEdit, QAbstractSpinBox, QComboBox))

    def _forward_wheel_to_scroll_area(self, widget, event):
        scroll_area = self._find_parent_scroll_area(widget)
        if scroll_area is None:
            return

        angle_delta = getattr(event, "angleDelta", lambda: None)()
        pixel_delta = getattr(event, "pixelDelta", lambda: None)()
        pixel_y = pixel_delta.y() if pixel_delta is not None and not pixel_delta.isNull() else 0
        pixel_x = pixel_delta.x() if pixel_delta is not None and not pixel_delta.isNull() else 0
        angle_y = angle_delta.y() if angle_delta is not None and not angle_delta.isNull() else 0
        angle_x = angle_delta.x() if angle_delta is not None and not angle_delta.isNull() else 0

        if pixel_y or angle_y:
            bar = scroll_area.verticalScrollBar()
            amount = -pixel_y if pixel_y else int(-angle_y / 120 * max(bar.singleStep(), 20) * 3)
            bar.setValue(bar.value() + amount)
            return

        if pixel_x or angle_x:
            bar = scroll_area.horizontalScrollBar()
            amount = -pixel_x if pixel_x else int(-angle_x / 120 * max(bar.singleStep(), 20) * 3)
            bar.setValue(bar.value() + amount)

    def _find_parent_scroll_area(self, widget):
        current = widget.parentWidget() if isinstance(widget, QWidget) else None
        while current is not None:
            if isinstance(current, QAbstractScrollArea):
                return current
            current = current.parentWidget()
        return None


class SettingsDialog(QDialog):
    styleSettingsPersisted = Signal()

    def __init__(self, parent, repository):
        super().__init__(parent)
        self.repository = repository
        self.setWindowTitle("全局设置 (Settings)")
        self.setMinimumWidth(600)
        self.setMinimumHeight(450)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.FramelessWindowHint)

        self._is_initializing = True
        self._saved_with_accept = False
        self.theme_changed_on_save = False
        self.language_changed_on_save = False
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(500)
        self._autosave_timer.timeout.connect(lambda: self._persist_settings(accept=False))
        self._vector_hint_timer = QTimer(self)
        self._vector_hint_timer.setSingleShot(True)
        self._vector_hint_timer.setInterval(250)
        self._vector_hint_timer.timeout.connect(self._update_vector_dir_hint)

        self.ocr_settings = self.repository.get_ocr_settings()
        self.llm_settings = self.repository.get_llm_settings()
        self.style_settings = self.repository.get_style_settings()
        self.ocr_settings_initial = self.ocr_settings
        self.llm_settings_initial = self.llm_settings
        self.style_settings_initial = self.style_settings
        self._initial_theme_signature = self._build_theme_signature(self.style_settings)

        app_ref = getattr(parent, "app", None)
        self.capability_service = getattr(app_ref, "capability_service", CapabilityService())

        self.llm_service = LlmService(self.repository) if LlmService is not None else None
        self._llm_fetch_thread: QThread | None = None
        self._llm_fetch_worker: LlmModelsFetchWorker | None = None
        self._llm_fetching = False
        self._llm_fetch_request_id = 0
        self._llm_active_request_id = 0
        self._llm_fetch_prefer_model = ""
        self._llm_fetch_purposes: dict[int, str] = {}

        # 全局样式（仅统一主题色彩）
        # [Fix] 所有设置 font-weight 的地方必须同时设置 font-size，防止 Qt 把 point size 重置为 -1
        bg = self.style_settings.background_color or "#2a2e37"
        text = self.style_settings.text_color or "#d1d5db"
        accent = self.style_settings.primary_color or "#4f86f7"
        border = "#3c414f"
        tab_bg = "#202225"
        tab_selected = self.style_settings.secondary_color or "#3c414f"
        self.setStyleSheet(f"""
            QDialog {{ background-color: {bg}; color: {text}; font-family: 'Segoe UI', sans-serif; font-size: 10pt; }}
            #CustomTitleBar {{ background-color: {tab_selected}; }}
            #TitleLabel {{ color: {text}; font-weight: 600; font-size: 10pt; }}
            #WindowControlButton {{ color: {text}; }}
            QTabWidget::pane {{ border: 1px solid {border}; border-radius: 4px; }}
            QTabBar::tab {{ background: {tab_bg}; color: #8a919f; padding: 8px 20px; border-top-left-radius: 4px; border-top-right-radius: 4px; font-size: 10pt; }}
            QTabBar::tab:selected {{ background: {tab_selected}; color: {text}; font-size: 10pt; font-weight: bold; }}
            QGroupBox {{ color: {text}; font-size: 10pt; font-weight: bold; border: 1px solid {border}; margin-top: 20px; padding: 15px; border-radius: 4px; }}
            QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 5px; }}
            QRadioButton::indicator {{ width: 16px; height: 16px; border-radius: 9px; border: 2px solid #8f99ab; }}
            QRadioButton::indicator:checked {{ 
                border: 2px solid {text};
                background-color: {accent}; 
                image: none; 
            }}
            QRadioButton::indicator:checked:hover {{ border: 2px solid #ffffff; }}
            QCheckBox {{
                spacing: 8px;
                padding-left: 2px;
            }}
            QCheckBox::indicator {{
                width: 16px;
                height: 16px;
                border-radius: 9px;
                border: 2px solid #8f99ab;
                background: transparent;
            }}
            QCheckBox::indicator:checked {{ background-color: {accent}; border: 2px solid {text}; }}
            QCheckBox::indicator:checked:hover {{ border: 2px solid #ffffff; }}
            QPushButton {{ background-color: {accent}; color: white; padding: 8px 16px; border-radius: 4px; font-size: 10pt; font-weight: bold; border: none; }}
            QPushButton:hover {{ background-color: {accent}; }}
            QLabel {{ color: {text}; }}
        """)

        self.setup_ui()
        self._connect_autosave_signals()
        self._is_initializing = False

    def setup_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)

        self.title_bar = CustomTitleBar(self, show_minimize=False, show_maximize=False, show_close=True)
        main_layout.addWidget(self.title_bar)

        content_layout = QVBoxLayout()
        content_layout.setContentsMargins(12, 10, 12, 12)

        self.tabs = QTabWidget()
        self.tabs.tabBar().setExpanding(True)
        content_layout.addWidget(self.tabs)

        # Tab 1: 视图设置
        self.tab_view = QWidget()
        self.setup_view_tab()
        self.tabs.addTab(self.tab_view, "视图设置")

        # Tab 2: 通用设置
        self.tab_general = QWidget()
        self.setup_general_tab()
        self.tabs.addTab(self.tab_general, "通用设置")

        # Tab 3: OCR 设置
        self.tab_ocr = QWidget()
        self.setup_ocr_tab()
        self.tabs.addTab(self.tab_ocr, "OCR 引擎")

        # Tab 4: 语言模型
        self.tab_llm = QWidget()
        self.setup_llm_tab()
        self.tabs.addTab(self.tab_llm, "语言模型")

        # Tab 5: 外观样式
        self.tab_style = QWidget()
        self.setup_style_tab()
        self.tabs.addTab(self.tab_style, "界面风格")

        # Tab 6: 快捷键
        self.tab_shortcuts = QWidget()
        self.setup_shortcuts_tab()
        self.tabs.addTab(self.tab_shortcuts, "快捷键")

        # 底部按钮
        self.save_controls_container = QWidget(self)
        btn_layout = QHBoxLayout(self.save_controls_container)
        btn_layout.setContentsMargins(0, 0, 0, 0)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setStyleSheet("background-color: #3c414f; color: #d1d5db;")
        self.btn_cancel.clicked.connect(self.reject)

        self.btn_save = QPushButton("保存")
        self.btn_save.clicked.connect(self.save_settings)

        btn_layout.addStretch()
        btn_layout.addWidget(self.btn_cancel)
        btn_layout.addWidget(self.btn_save)
        content_layout.addWidget(self.save_controls_container)
        self._update_save_controls_visibility()
        main_layout.addLayout(content_layout)

        self._settings_wheel_block_filter = SettingsWheelBlockFilter(self)
        self._install_settings_wheel_blockers()
        apply_i18n_to_widget(self, self.repository)

    def _install_settings_wheel_blockers(self, root: QWidget | None = None):
        blocker = getattr(self, "_settings_wheel_block_filter", None)
        if blocker is None:
            return
        search_root: QWidget = root if isinstance(root, QWidget) else self
        targets: list[QWidget] = [search_root]
        targets.extend(search_root.findChildren(QWidget))
        for widget in targets:
            if not isinstance(widget, QWidget):
                continue
            if not blocker.should_filter(widget):
                continue
            blocker.prepare_widget(widget)
            try:
                widget.installEventFilter(blocker)
            except RuntimeError:
                continue

    def _create_scrollable_tab_layout(self, tab: QWidget) -> QVBoxLayout:
        tab_layout = QVBoxLayout(tab)
        tab_layout.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea(tab)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        tab_layout.addWidget(scroll)

        content = QWidget()
        scroll.setWidget(content)

        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(8, 8, 8, 8)
        content_layout.setSpacing(10)
        return content_layout

    def setup_ocr_tab(self):
        layout = self._create_scrollable_tab_layout(self.tab_ocr)

        # --- Mode ---
        group_mode = QGroupBox("OCR处理模式")
        mode_layout = QVBoxLayout()
        self.rb_cpu = QRadioButton("CPU 本地处理 (兼容性最佳)")
        self.rb_gpu = QRadioButton("GPU 加速处理 (需 NVIDIA 显卡 + CUDA)")
        
        mode_layout.addWidget(self.rb_cpu)
        mode_layout.addWidget(self.rb_gpu)
        group_mode.setLayout(mode_layout)

        # --- Quality ---
        group_quality = QGroupBox("识别模式")
        quality_layout = QVBoxLayout()
        self.rb_speed = QRadioButton("极速模式 (低分辨率)")
        self.rb_balanced = QRadioButton("平衡模式 (推荐)")
        self.rb_accuracy = QRadioButton("高精度模式 (高分辨率)")
        
        quality_layout.addWidget(self.rb_speed)
        quality_layout.addWidget(self.rb_balanced)
        quality_layout.addWidget(self.rb_accuracy)
        group_quality.setLayout(quality_layout)

        layout.addWidget(group_mode)
        layout.addWidget(group_quality)
        layout.addStretch()

        # Restore state
        if self.ocr_settings.mode == "gpu": self.rb_gpu.setChecked(True)
        else: self.rb_cpu.setChecked(True)

        q = self.ocr_settings.quality
        if q == "speed": self.rb_speed.setChecked(True)
        elif q == "accuracy": self.rb_accuracy.setChecked(True)
        else: self.rb_balanced.setChecked(True)

        self.rb_cpu.toggled.connect(self._schedule_autosave)
        self.rb_gpu.toggled.connect(self._schedule_autosave)
        self.rb_speed.toggled.connect(self._schedule_autosave)
        self.rb_balanced.toggled.connect(self._schedule_autosave)
        self.rb_accuracy.toggled.connect(self._schedule_autosave)

        self._apply_ocr_mode_constraints()

    def _apply_ocr_mode_constraints(self):
        state = self.capability_service.get_ocr_state()

        # 只要当前环境无法提供 GPU OCR，就锁定 CPU 并禁用 GPU 切换。
        if not state.ocr_gpu_available:
            self.rb_cpu.setChecked(True)
            self.rb_gpu.setChecked(False)
            self.rb_gpu.setEnabled(False)
            self.rb_gpu.setToolTip("当前发行版/环境不支持 GPU OCR，已锁定为 CPU 模式")
            return

        self.rb_gpu.setEnabled(True)
        self.rb_gpu.setToolTip("")

    def setup_llm_tab(self):
        layout = self._create_scrollable_tab_layout(self.tab_llm)
        self._llm_connection_test_pending = {"primary": False}

        group_personal = QGroupBox("个人 API")
        self.group_personal_api = group_personal
        personal_form = QFormLayout(group_personal)
        personal_form.setHorizontalSpacing(10)
        personal_form.setVerticalSpacing(10)

        self.edit_byok_base_url = QLineEdit()
        self.edit_byok_base_url.setPlaceholderText("例如: https://your-openai-compatible-endpoint")
        self.edit_byok_api_key = QLineEdit()
        self.edit_byok_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.edit_byok_api_key.setPlaceholderText("输入 API Key / GitHub Token")
        self.combo_byok_model = ForcedArrowComboBox()
        self.combo_byok_model.setEditable(True)
        self.combo_byok_model.setMinimumWidth(180)
        self.combo_byok_model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        combo_view = self.combo_byok_model.view()
        if hasattr(combo_view, "setTextElideMode"):
            combo_view.setTextElideMode(Qt.TextElideMode.ElideNone)

        self.lbl_primary_api_key_hint = QLabel("")
        self.lbl_primary_api_key_hint.setStyleSheet("color: #f59e0b; font-size: 8pt;")
        self.lbl_primary_api_key_hint.setWordWrap(True)
        self.lbl_primary_api_key_hint.setVisible(False)

        personal_status_row_widget = QWidget()
        personal_status_row_layout = QHBoxLayout(personal_status_row_widget)
        personal_status_row_layout.setContentsMargins(0, 0, 0, 0)
        personal_status_row_layout.setSpacing(8)

        self.btn_refresh_byok_models = QPushButton("刷新模型")
        self.btn_refresh_byok_models.setToolTip("强制刷新基础模型列表")
        self.btn_test_byok_connection = QPushButton("测试连接")
        self.btn_test_byok_connection.setToolTip("测试基础通道连通性")

        personal_status_row_layout.addWidget(self.btn_refresh_byok_models)
        personal_status_row_layout.addWidget(self.btn_test_byok_connection)
        personal_status_row_layout.addStretch(1)

        self.lbl_byok_fetch_status = QLabel("")
        self.lbl_byok_fetch_status.setStyleSheet("color: #8a919f; font-size: 8pt;")
        self.lbl_byok_fetch_status.setWordWrap(True)
        self.lbl_byok_fetch_status.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        self.group_primary_model = QGroupBox("主模型")
        primary_form = QFormLayout(self.group_primary_model)
        primary_form.setHorizontalSpacing(10)
        primary_form.setVerticalSpacing(10)
        primary_form.addRow("Base URL:", self.edit_byok_base_url)
        primary_form.addRow("API Key:", self.edit_byok_api_key)
        primary_form.addRow("", self.lbl_primary_api_key_hint)
        primary_form.addRow("模型:", self.combo_byok_model)
        primary_form.addRow("操作:", personal_status_row_widget)
        primary_form.addRow("状态:", self.lbl_byok_fetch_status)
        personal_form.addRow(self.group_primary_model)

        group_vector = QGroupBox("向量检索")
        self.group_vector_retrieval = group_vector
        vector_form = QFormLayout(group_vector)
        vector_form.setHorizontalSpacing(10)
        vector_form.setVerticalSpacing(10)

        self.cb_rag_enabled = QCheckBox("启用向量检索")
        self.cb_cross_book_rag_enabled = QCheckBox("允许跨书检索")

        self.edit_embedding_base_url = QLineEdit()
        self.edit_embedding_base_url.setPlaceholderText("例如: https://your-openai-compatible-endpoint")
        self.edit_embedding_api_key = QLineEdit()
        self.edit_embedding_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.edit_embedding_api_key.setPlaceholderText("输入 embedding API Key")
        self.edit_embedding_model = QLineEdit()
        self.edit_embedding_model.setPlaceholderText("例如: text-embedding-3-large")

        vector_dir_widget = QWidget(group_vector)
        vector_dir_layout = QHBoxLayout(vector_dir_widget)
        vector_dir_layout.setContentsMargins(0, 0, 0, 0)
        vector_dir_layout.setSpacing(8)
        self.edit_vector_store_dir = QLineEdit()
        self.edit_vector_store_dir.setPlaceholderText("选择向量存储目录")
        self.btn_browse_vector_store_dir = QPushButton("浏览...")
        self.btn_browse_vector_store_dir.setStyleSheet("background-color: #3c414f; color: #d1d5db;")
        vector_dir_layout.addWidget(self.edit_vector_store_dir, 1)
        vector_dir_layout.addWidget(self.btn_browse_vector_store_dir)

        self.spin_embedding_top_k = QSpinBox(group_vector)
        self.spin_embedding_top_k.setRange(1, 20)
        self.spin_embedding_top_k.setValue(int(getattr(self.llm_settings, "embedding_top_k", 5) or 5))

        self.spin_embedding_chunk_size = QSpinBox(group_vector)
        self.spin_embedding_chunk_size.setRange(200, 4000)
        self.spin_embedding_chunk_size.setSingleStep(50)
        self.spin_embedding_chunk_size.setValue(int(getattr(self.llm_settings, "embedding_chunk_size", 800) or 800))

        self.spin_embedding_chunk_overlap = QSpinBox(group_vector)
        self.spin_embedding_chunk_overlap.setRange(0, 1000)
        self.spin_embedding_chunk_overlap.setSingleStep(20)
        self.spin_embedding_chunk_overlap.setValue(int(getattr(self.llm_settings, "embedding_chunk_overlap", 120) or 120))

        self.lbl_vector_dir_hint = QLabel("")
        self.lbl_vector_dir_hint.setStyleSheet("color: #f59e0b; font-size: 8pt;")
        self.lbl_vector_dir_hint.setWordWrap(True)
        self.lbl_vector_dir_hint.setVisible(False)

        vector_form.addRow(self.cb_rag_enabled)
        vector_form.addRow(self.cb_cross_book_rag_enabled)
        vector_form.addRow("Embedding Base URL:", self.edit_embedding_base_url)
        vector_form.addRow("Embedding API Key:", self.edit_embedding_api_key)
        vector_form.addRow("Embedding 模型:", self.edit_embedding_model)
        vector_form.addRow("向量目录:", vector_dir_widget)
        vector_form.addRow("检索 Top-K:", self.spin_embedding_top_k)
        vector_form.addRow("分片长度:", self.spin_embedding_chunk_size)
        vector_form.addRow("分片重叠:", self.spin_embedding_chunk_overlap)
        vector_form.addRow("提示:", self.lbl_vector_dir_hint)

        self.cb_rag_enabled.setChecked(bool(getattr(self.llm_settings, "rag_enabled", False)))
        self.cb_cross_book_rag_enabled.setChecked(bool(getattr(self.llm_settings, "cross_book_rag_enabled", True)))
        self.edit_embedding_base_url.setText(str(getattr(self.llm_settings, "embedding_base_url", "") or ""))
        self.edit_embedding_api_key.setText(str(getattr(self.llm_settings, "embedding_api_key", "") or ""))
        self.edit_embedding_model.setText(str(getattr(self.llm_settings, "embedding_model", "") or ""))
        default_vector_dir = self.repository.ensure_vector_store_dir(str(getattr(self.llm_settings, "vector_store_dir", "") or ""))
        self.edit_vector_store_dir.setText(str(default_vector_dir or ""))

        self._differential_function_items = [
            ("chat_candidate", "对话候选"),
            ("toc_recognition", "目录识别"),
        ]

        self.group_candidate_model = QGroupBox("候选模型")
        candidate_form = QFormLayout(self.group_candidate_model)
        candidate_form.setHorizontalSpacing(10)
        candidate_form.setVerticalSpacing(10)

        self.differential_models_container = QWidget(self.group_candidate_model)
        self.differential_models_layout = QVBoxLayout(self.differential_models_container)
        self.differential_models_layout.setContentsMargins(0, 0, 0, 0)
        self.differential_models_layout.setSpacing(8)
        self._differential_model_cards = []

        self.btn_add_differential_model = QPushButton("+ 添加候选模型")
        self.btn_add_differential_model.setStyleSheet("background-color: #3c414f; color: #d1d5db;")

        self.lbl_differential_priority_hint = QLabel("")
        self.lbl_differential_priority_hint.setStyleSheet("color: #f59e0b; font-size: 8pt;")
        self.lbl_differential_priority_hint.setWordWrap(True)
        self.lbl_differential_priority_hint.setVisible(False)

        candidate_form.addRow(self.differential_models_container)
        candidate_form.addRow(self.btn_add_differential_model)
        candidate_form.addRow(self.lbl_differential_priority_hint)
        personal_form.addRow(self.group_candidate_model)

        self.btn_toggle_llm_advanced = QPushButton("展开高级设置")
        self.btn_toggle_llm_advanced.setCheckable(True)
        self.btn_toggle_llm_advanced.setStyleSheet("background-color: #3c414f; color: #d1d5db;")
        personal_form.addRow(self.btn_toggle_llm_advanced)

        self.group_llm_advanced = QGroupBox("高级设置", group_personal)
        advanced_layout = QFormLayout(self.group_llm_advanced)
        advanced_layout.setHorizontalSpacing(10)
        advanced_layout.setVerticalSpacing(10)

        self.cb_differential_enabled = QCheckBox("启用候选模型")
        self.cb_differential_enabled.setChecked(bool(getattr(self.llm_settings, "differential_enabled", False)))
        advanced_layout.addRow(self.cb_differential_enabled)

        self.spin_llm_history_turns = QSpinBox(self.group_llm_advanced)
        self.spin_llm_history_turns.setRange(1, 50)
        self.spin_llm_history_turns.setValue(int(getattr(self.llm_settings, "history_turns", 8) or 8))
        self.spin_llm_history_turns.setToolTip("控制注入提示词的历史问题条数")

        self.spin_llm_context_max_chars = QSpinBox(self.group_llm_advanced)
        self.spin_llm_context_max_chars.setRange(100, 6000)
        self.spin_llm_context_max_chars.setSingleStep(100)
        self.spin_llm_context_max_chars.setSuffix(" tokens")
        # 内部存储为字符，UI 显示为 tokens（÷2）
        _chars = int(getattr(self.llm_settings, "context_max_chars", 1200) or 1200)
        self.spin_llm_context_max_chars.setValue(max(100, min(_chars // 2, 6000)))
        self.spin_llm_context_max_chars.setToolTip("RAG 检索结果注入 system prompt 的最大长度")

        self.spin_llm_model_context_window_k = QSpinBox(self.group_llm_advanced)
        self.spin_llm_model_context_window_k.setRange(0, 4000)
        self.spin_llm_model_context_window_k.setSingleStep(8)
        self.spin_llm_model_context_window_k.setSuffix(" K tokens")
        self.spin_llm_model_context_window_k.setSpecialValueText("自动 (默认128K)")
        model_context_window_k = int(int(getattr(self.llm_settings, "model_context_window_tokens", 0) or 0) / 1000)
        self.spin_llm_model_context_window_k.setValue(max(0, min(model_context_window_k, 4000)))
        self.spin_llm_model_context_window_k.setToolTip(
            "始终先自动检测（API → 已知模型表），失败时使用此值兜底。\n"
            "设为 0 表示兜底值为默认 128K。"
        )

        self.spin_llm_max_tool_loop_rounds = QSpinBox(self.group_llm_advanced)
        self.spin_llm_max_tool_loop_rounds.setRange(5, 200)
        self.spin_llm_max_tool_loop_rounds.setSingleStep(5)
        self.spin_llm_max_tool_loop_rounds.setValue(int(getattr(self.llm_settings, "max_tool_loop_rounds", 40) or 40))
        self.spin_llm_max_tool_loop_rounds.setToolTip("人工审批/只读权限达到工具调用轮数上限后，会通过对话气泡请求继续确认")

        self.spin_llm_max_request_duration_sec = QSpinBox(self.group_llm_advanced)
        self.spin_llm_max_request_duration_sec.setRange(10, 600)
        self.spin_llm_max_request_duration_sec.setSingleStep(10)
        self.spin_llm_max_request_duration_sec.setSuffix(" 秒")
        self.spin_llm_max_request_duration_sec.setValue(
            max(10, int(int(getattr(self.llm_settings, "max_request_duration_ms", 120000) or 120000) / 1000))
        )
        self.spin_llm_max_request_duration_sec.setToolTip("人工审批/只读权限达到耗时预算后，会通过对话气泡请求继续确认")

        advanced_layout.addRow("历史问题窗口:", self.spin_llm_history_turns)
        advanced_layout.addRow("RAG注入上限:", self.spin_llm_context_max_chars)
        advanced_layout.addRow("工具调用轮数上限:", self.spin_llm_max_tool_loop_rounds)
        advanced_layout.addRow("耗时预算:", self.spin_llm_max_request_duration_sec)

        advanced_layout.addRow("兜底上下文窗口:", self.spin_llm_model_context_window_k)

        self.edit_system_prompt_explain = QTextEdit(self.group_llm_advanced)
        self.edit_system_prompt_explain.setPlaceholderText("阅读解释系统提示词。可使用占位符: {{selected_text}} {{candidates}}")
        self.edit_system_prompt_explain.setMaximumHeight(110)
        self.edit_system_prompt_explain.setPlainText(
            str(getattr(self.llm_settings, "system_prompt_explain", "") or "").strip()
            or str(getattr(LlmService, "DEFAULT_SYSTEM_PROMPT_EXPLAIN_TEMPLATE", ""))
        )

        self.edit_user_prompt_explain = QTextEdit(self.group_llm_advanced)
        self.edit_user_prompt_explain.setPlaceholderText("阅读解释用户提示词。可使用占位符: {{question}}")
        self.edit_user_prompt_explain.setMaximumHeight(90)
        self.edit_user_prompt_explain.setPlainText(
            str(getattr(self.llm_settings, "user_prompt_explain", "") or "").strip()
            or str(getattr(LlmService, "DEFAULT_USER_PROMPT_EXPLAIN_TEMPLATE", ""))
        )

        advanced_layout.addRow("解释系统提示词:", self.edit_system_prompt_explain)
        advanced_layout.addRow("解释用户提示词:", self.edit_user_prompt_explain)

        personal_form.addRow(self.group_llm_advanced)

        layout.addWidget(group_personal)
        layout.addWidget(group_vector)
        layout.addStretch()

        primary_api_key = str(getattr(self.llm_settings, "byok_api_key", "") or "").strip() or str(getattr(self.llm_settings, "copilot_token", "") or "").strip()
        primary_base_url = str(getattr(self.llm_settings, "byok_base_url", "") or "").strip() or str(getattr(self.llm_settings, "api_base_url", "") or "").strip()
        primary_model = str(getattr(self.llm_settings, "byok_model", "") or "").strip() or str(getattr(self.llm_settings, "model", "") or "").strip()

        self.edit_byok_base_url.setText(primary_base_url)
        self.edit_byok_api_key.setText(primary_api_key)
        self.combo_byok_model.setCurrentText(primary_model)

        existing_diff_models = list(getattr(self.llm_settings, "differential_models", []) or [])
        if not existing_diff_models and bool(getattr(self.llm_settings, "differential_enabled", False)):
            legacy = {
                "function": str(getattr(self.llm_settings, "differential_function", "chat_candidate") or "chat_candidate"),
                "base_url": str(getattr(self.llm_settings, "differential_base_url", "") or ""),
                "api_key": str(getattr(self.llm_settings, "differential_api_key", "") or ""),
                "model": str(getattr(self.llm_settings, "differential_model", "") or ""),
            }
            existing_diff_models = [legacy]

        for item in existing_diff_models:
            if isinstance(item, dict):
                self._add_differential_model_card(item)

        self._toggle_llm_advanced(False)
        self._refresh_llm_models("primary", self.combo_byok_model.currentText())
        self._update_llm_mode_ui()
        self._update_primary_api_key_hint()
        self._refresh_llm_models_async("primary", prefer_model=self.combo_byok_model.currentText(), force_refresh=True)

        self.btn_toggle_llm_advanced.clicked.connect(self._toggle_llm_advanced)
        self.btn_refresh_byok_models.clicked.connect(
            lambda checked=False: self._refresh_llm_models_async("primary", prefer_model=self.combo_byok_model.currentText(), force_refresh=True)
        )
        self.btn_test_byok_connection.clicked.connect(
            lambda: self._on_test_llm_connection_clicked("primary")
        )
        self.btn_add_differential_model.clicked.connect(self._on_add_differential_model_clicked)

        self.combo_byok_model.currentIndexChanged.connect(self._schedule_autosave)
        byok_model_line_edit = self.combo_byok_model.lineEdit()
        if byok_model_line_edit is not None:
            byok_model_line_edit.editingFinished.connect(self._schedule_autosave)

        self.cb_differential_enabled.toggled.connect(self._on_differential_models_config_changed)
        self.spin_llm_history_turns.valueChanged.connect(self._schedule_autosave)
        self.spin_llm_context_max_chars.valueChanged.connect(self._schedule_autosave)
        self.spin_llm_model_context_window_k.valueChanged.connect(self._schedule_autosave)
        self.spin_llm_max_tool_loop_rounds.valueChanged.connect(self._schedule_autosave)
        self.spin_llm_max_request_duration_sec.valueChanged.connect(self._schedule_autosave)
        self.edit_system_prompt_explain.textChanged.connect(self._schedule_autosave)
        self.edit_user_prompt_explain.textChanged.connect(self._schedule_autosave)

        self.edit_byok_api_key.textChanged.connect(self._update_primary_api_key_hint)
        self.edit_byok_api_key.editingFinished.connect(self._on_llm_mode_changed)
        self.edit_byok_base_url.editingFinished.connect(self._on_llm_mode_changed)
        if byok_model_line_edit is not None:
            byok_model_line_edit.editingFinished.connect(self._on_llm_mode_changed)

        self.cb_rag_enabled.toggled.connect(self._on_rag_config_changed)
        self.cb_cross_book_rag_enabled.toggled.connect(self._schedule_autosave)
        self.edit_embedding_base_url.editingFinished.connect(self._schedule_autosave)
        self.edit_embedding_api_key.editingFinished.connect(self._schedule_autosave)
        self.edit_embedding_model.editingFinished.connect(self._schedule_autosave)
        self.edit_vector_store_dir.editingFinished.connect(self._on_vector_dir_edited)
        self.btn_browse_vector_store_dir.clicked.connect(self._on_browse_vector_store_dir_clicked)
        self.spin_embedding_top_k.valueChanged.connect(self._schedule_autosave)
        self.spin_embedding_chunk_size.valueChanged.connect(self._on_embedding_chunk_size_changed)
        self.spin_embedding_chunk_overlap.valueChanged.connect(self._schedule_autosave)

        self._on_embedding_chunk_size_changed(self.spin_embedding_chunk_size.value())
        self._update_rag_controls_state()
        self._update_vector_dir_hint()

        self._update_differential_priority_hint()

    def _is_github_base_url_like(self, text: str) -> bool:
        raw = str(text or "").strip().lower()
        if not raw:
            return False
        return (
            raw.startswith("http://")
            or raw.startswith("https://")
            or "models.inference.ai.azure.com" in raw
            or "github" in raw
        )

    def _update_primary_api_key_hint(self):
        text = str(self.edit_byok_api_key.text() or "").strip()
        if self._is_github_base_url_like(text):
            self.lbl_primary_api_key_hint.setText("检测到你在 API Key 中输入了 GitHub Base URL，请在 API Key 中输入 GitHub Token。")
            self.lbl_primary_api_key_hint.setVisible(True)
        else:
            self.lbl_primary_api_key_hint.setVisible(False)
            self.lbl_primary_api_key_hint.setText("")

    def _set_differential_panel_visible(self, visible: bool):
        if hasattr(self, "group_candidate_model") and self.group_candidate_model is not None:
            self.group_candidate_model.setVisible(bool(visible))

    def _create_differential_model_card(self, initial: dict | None = None):
        data = initial or {}
        card = QGroupBox()
        form = QFormLayout(card)
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)

        combo_func = ForcedArrowComboBox(card)
        combo_func.addItems([name for _key, name in self._differential_function_items])

        edit_base = QLineEdit(card)
        edit_base.setPlaceholderText("例如: https://your-openai-compatible-endpoint")
        edit_api = QLineEdit(card)
        edit_api.setEchoMode(QLineEdit.EchoMode.Password)
        edit_api.setPlaceholderText("输入 API Key / GitHub Token")
        combo_model = ForcedArrowComboBox(card)
        combo_model.setEditable(True)
        combo_model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        combo_model_view = combo_model.view()
        if hasattr(combo_model_view, "setTextElideMode"):
            combo_model_view.setTextElideMode(Qt.TextElideMode.ElideNone)

        status_row = QWidget(card)
        status_layout = QHBoxLayout(status_row)
        status_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.setSpacing(8)
        btn_refresh = QPushButton("刷新模型", status_row)
        btn_refresh.setToolTip("强制刷新该候选模型配置可用模型列表")
        btn_test = QPushButton("测试连接", status_row)
        btn_test.setToolTip("测试该候选模型配置的 API 连通性")
        status_layout.addWidget(btn_refresh)
        status_layout.addWidget(btn_test)
        status_layout.addStretch(1)

        lbl_fetch_status = QLabel("", card)
        lbl_fetch_status.setStyleSheet("color: #8a919f; font-size: 8pt;")
        lbl_fetch_status.setWordWrap(True)

        btn_row = QWidget(card)
        btn_layout = QHBoxLayout(btn_row)
        btn_layout.setContentsMargins(0, 0, 0, 0)
        btn_layout.addStretch(1)
        btn_remove = QPushButton("删除该模型", btn_row)
        btn_remove.setStyleSheet("background-color: #3c414f; color: #d1d5db;")
        btn_layout.addWidget(btn_remove)

        form.addRow("功能指定:", combo_func)
        form.addRow("Base URL:", edit_base)
        form.addRow("API Key:", edit_api)
        form.addRow("模型:", combo_model)
        form.addRow("操作:", status_row)
        form.addRow("状态:", lbl_fetch_status)
        form.addRow("", btn_row)

        raw_func = str(data.get("function", "chat_candidate") or "chat_candidate")
        func_index = 0
        for i, (key, _name) in enumerate(self._differential_function_items):
            if key == raw_func:
                func_index = i
                break
        combo_func.setCurrentIndex(func_index)
        edit_base.setText(str(data.get("base_url", "") or ""))
        edit_api.setText(str(data.get("api_key", "") or ""))
        combo_model.setCurrentText(str(data.get("model", "") or ""))

        card.setProperty("slicead_diff_func", combo_func)
        card.setProperty("slicead_diff_base", edit_base)
        card.setProperty("slicead_diff_api", edit_api)
        card.setProperty("slicead_diff_model", combo_model)
        card.setProperty("slicead_diff_refresh_btn", btn_refresh)
        card.setProperty("slicead_diff_test_btn", btn_test)
        card.setProperty("slicead_diff_status", lbl_fetch_status)
        mode_key = f"differential_card_{id(card)}"
        card.setProperty("slicead_diff_mode_key", mode_key)

        combo_func.currentIndexChanged.connect(self._on_differential_models_config_changed)
        edit_base.editingFinished.connect(self._on_differential_models_config_changed)
        edit_api.editingFinished.connect(self._on_differential_models_config_changed)
        combo_model.currentIndexChanged.connect(self._on_differential_models_config_changed)
        model_line = combo_model.lineEdit()
        if model_line is not None:
            model_line.editingFinished.connect(self._on_differential_models_config_changed)

        btn_remove.clicked.connect(lambda: self._remove_differential_model_card(card))
        btn_refresh.clicked.connect(
            lambda checked=False, mk=mode_key: self._on_refresh_differential_model_clicked(mk)
        )
        btn_test.clicked.connect(
            lambda checked=False, mk=mode_key: self._on_test_llm_connection_clicked(mk)
        )
        return card

    def _add_differential_model_card(self, initial: dict | None = None):
        card = self._create_differential_model_card(initial)
        self._differential_model_cards.append(card)
        self.differential_models_layout.addWidget(card)
        self._install_settings_wheel_blockers(card)
        self._update_differential_priority_hint()

    def _remove_differential_model_card(self, card, schedule_autosave: bool = True):
        if card in self._differential_model_cards:
            self._differential_model_cards.remove(card)
        self.differential_models_layout.removeWidget(card)
        card.deleteLater()
        self._update_differential_priority_hint()
        if schedule_autosave:
            self._schedule_autosave()

    def _collect_differential_models(self, cleanup_invalid: bool = False, schedule_autosave: bool = True):
        result = []
        invalid_cards = []
        for card in list(self._differential_model_cards):
            combo_func = card.property("slicead_diff_func")
            edit_base = card.property("slicead_diff_base")
            edit_api = card.property("slicead_diff_api")
            combo_model = card.property("slicead_diff_model")
            if not combo_func or not edit_base or not edit_api or not combo_model:
                continue

            idx = combo_func.currentIndex()
            func_key = self._differential_function_items[idx][0] if 0 <= idx < len(self._differential_function_items) else "chat_candidate"
            base_url = str(edit_base.text() or "").strip()
            api_key = str(edit_api.text() or "").strip()
            model = str(combo_model.currentText() or "").strip()

            if base_url and api_key and model:
                result.append({
                    "function": func_key,
                    "base_url": base_url,
                    "api_key": api_key,
                    "model": model,
                })
            else:
                invalid_cards.append(card)

        if cleanup_invalid:
            for card in invalid_cards:
                self._remove_differential_model_card(card, schedule_autosave=schedule_autosave)

        return result

    def _cleanup_invalid_differential_placeholders(self) -> bool:
        before_count = len(getattr(self, "_differential_model_cards", []))
        self._collect_differential_models(cleanup_invalid=True, schedule_autosave=False)
        after_count = len(getattr(self, "_differential_model_cards", []))
        return after_count != before_count

    def _update_differential_priority_hint(self):
        freq = {}
        for item in self._collect_differential_models(cleanup_invalid=False):
            key = str(item.get("function", "")).strip()
            if key:
                freq[key] = freq.get(key, 0) + 1
        has_duplicates = any(v > 1 for v in freq.values())
        if has_duplicates:
            self.lbl_differential_priority_hint.setText("检测到同一功能配置了多个候选模型，调用时将优先使用靠前的模型。")
            self.lbl_differential_priority_hint.setVisible(bool(self.cb_differential_enabled.isChecked()))
        else:
            self.lbl_differential_priority_hint.setText("")
            self.lbl_differential_priority_hint.setVisible(False)

    def _on_add_differential_model_clicked(self):
        self._add_differential_model_card(None)
        self._schedule_autosave()

    def _on_differential_models_config_changed(self):
        if getattr(self, "_is_initializing", False):
            self._refresh_differential_models_ui()
        else:
            QTimer.singleShot(0, self._refresh_differential_models_ui)
        self._schedule_autosave()

    def _refresh_differential_models_ui(self):
        self._update_llm_mode_ui()
        self._update_differential_priority_hint()

    def _toggle_llm_advanced(self, expanded: bool):
        expanded = bool(expanded)
        self.group_llm_advanced.setVisible(expanded)
        self.btn_toggle_llm_advanced.setChecked(expanded)
        self.btn_toggle_llm_advanced.setText("收起高级设置" if expanded else "展开高级设置")

    def _is_byok_config_valid(self) -> bool:
        return (
            bool(self.edit_byok_api_key.text().strip())
            and bool(self.edit_byok_base_url.text().strip())
            and bool(self.combo_byok_model.currentText().strip())
        )

    def _current_llm_mode_key(self) -> str:
        return "primary"

    def _update_llm_mode_ui(self):
        self.edit_byok_api_key.setEnabled(True)
        self.edit_byok_base_url.setEnabled(True)
        self.combo_byok_model.setEnabled(True)
        self._apply_llm_base_url_hint("primary")
        self._set_differential_panel_visible(self.cb_differential_enabled.isChecked())

    def _get_differential_card_by_mode_key(self, mode_key: str):
        target = str(mode_key or "").strip()
        if not target:
            return None
        for card in list(getattr(self, "_differential_model_cards", []) or []):
            if str(card.property("slicead_diff_mode_key") or "").strip() == target:
                return card
        return None

    def _llm_controls(self, mode_key: str):
        mode = str(mode_key or "").strip().lower()
        if mode == "primary":
            return self.combo_byok_model, self.btn_refresh_byok_models, self.btn_test_byok_connection, self.lbl_byok_fetch_status
        card = self._get_differential_card_by_mode_key(mode_key)
        if card is None:
            return None
        combo = card.property("slicead_diff_model")
        refresh_btn = card.property("slicead_diff_refresh_btn")
        test_btn = card.property("slicead_diff_test_btn")
        status_label = card.property("slicead_diff_status")
        if combo and refresh_btn and test_btn and status_label:
            return combo, refresh_btn, test_btn, status_label
        return None

    def _refresh_llm_models(
        self,
        mode_key: str,
        prefer_model: str | None,
        models: list[str] | None = None,
    ):
        if models is None:
            models = []

        controls = self._llm_controls(mode_key)
        if controls is None:
            return
        combo, _refresh_btn, _test_btn, _status_label = controls

        combo.blockSignals(True)
        combo.clear()

        model_ids = []
        if isinstance(models, list):
            for model_id in models:
                model_id = str(model_id).strip()
                if not model_id:
                    continue
                model_ids.append(model_id)
                combo.addItem(model_id, model_id)

        llm_model_line_edit = combo.lineEdit()
        if llm_model_line_edit is not None:
            llm_model_line_edit.setPlaceholderText("输入模型名，可自定义")
            completer = QCompleter(model_ids)
            completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            combo.setCompleter(completer)
            self._install_settings_wheel_blockers(combo)

        if prefer_model:
            combo.setCurrentText(prefer_model)
        elif model_ids:
            combo.setCurrentIndex(0)

        metrics = combo.fontMetrics()
        longest_text_width = max((metrics.horizontalAdvance(model_id) for model_id in model_ids), default=0)
        popup_min_width = min(max(combo.width(), longest_text_width + 48), 720)
        combo.view().setMinimumWidth(popup_min_width)

        combo.blockSignals(False)

    def _refresh_llm_models_async(
        self,
        mode_key: str,
        prefer_model: str | None = None,
        force_refresh: bool = False,
        endpoint_override: dict | None = None,
        purpose: str = "refresh",
    ):
        if self.llm_service is None:
            return

        self._stop_llm_fetch_thread()

        self._llm_fetch_request_id += 1
        self._llm_active_request_id = self._llm_fetch_request_id
        self._llm_fetch_prefer_model = str(prefer_model or "")
        clean_purpose = "connection_test" if str(purpose or "").strip() == "connection_test" else "refresh"
        self._llm_fetch_purposes[self._llm_active_request_id] = clean_purpose
        self._llm_connection_test_pending[mode_key] = clean_purpose == "connection_test"

        loading_text = "正在测试当前连接..." if clean_purpose == "connection_test" else "正在刷新模型列表..."
        self._set_llm_fetching(mode_key, True, loading_text)

        fetch_thread = QThread(self)
        fetch_thread.setObjectName(f"settings-llm-fetch-{self._llm_active_request_id}")
        self._llm_fetch_thread = fetch_thread
        fetch_thread_ident = hex(id(fetch_thread))
        fetch_thread.destroyed.connect(
            lambda ident=fetch_thread_ident: print(f"[Thread] settings-llm-fetch-thread destroyed @{ident}")
        )
        request_id = self._llm_active_request_id
        fetch_worker = LlmModelsFetchWorker(
            self.llm_service,
            mode_key,
            request_id,
            force_refresh,
            endpoint_override=endpoint_override,
        )
        self._llm_fetch_worker = fetch_worker
        fetch_worker_ident = hex(id(fetch_worker))
        fetch_worker.destroyed.connect(
            lambda ident=fetch_worker_ident: print(f"[Thread] settings-llm-fetch-worker destroyed @{ident}")
        )
        log_thread_event(self, "create", fetch_thread, name="settings-llm-fetch-thread")
        fetch_worker.moveToThread(fetch_thread)

        fetch_thread.started.connect(fetch_worker.run)
        fetch_worker.fetched.connect(
            self._on_llm_models_fetched,
            Qt.ConnectionType.QueuedConnection,
        )
        fetch_worker.fetchError.connect(
            self._on_llm_models_fetch_error,
            Qt.ConnectionType.QueuedConnection,
        )
        fetch_worker.finished.connect(
            self._on_llm_fetch_worker_finished,
            Qt.ConnectionType.QueuedConnection,
        )
        fetch_thread.finished.connect(
            lambda thread=fetch_thread, worker=fetch_worker: self._on_llm_fetch_thread_finished(thread, worker)
        )

        fetch_thread.start()
        log_thread_event(self, "start", fetch_thread, name="settings-llm-fetch-thread")

    def _stop_llm_fetch_thread(self):
        thread = self._llm_fetch_thread
        worker = self._llm_fetch_worker

        if thread is None and self._llm_fetch_worker is None:
            return

        stopped = stop_qthread(
            self,
            thread,
            name="settings-llm-fetch-thread",
            wait_ms=65000,
            terminate_wait_ms=2000,
            allow_terminate=True,
        )
        if stopped:
            self._on_llm_fetch_thread_finished(thread, worker)
        elif thread is not None:
            log_thread_event(self, "stop-pending", thread, name="settings-llm-fetch-thread")

    def _on_llm_fetch_thread_finished(
        self,
        thread: QThread | None = None,
        worker: LlmModelsFetchWorker | None = None,
    ):
        if thread is None:
            thread = self._llm_fetch_thread
        if worker is None:
            worker = self._llm_fetch_worker

        if thread is not None:
            try:
                if bool(thread.property("_slicead_llm_finalized")):
                    return
                thread.setProperty("_slicead_llm_finalized", True)
            except RuntimeError:
                return

        if thread is self._llm_fetch_thread:
            self._llm_fetch_thread = None
            self._llm_fetch_worker = None

        if worker is not None:
            try:
                worker.deleteLater()
            except RuntimeError:
                pass

        if thread is not None:
            log_thread_event(self, "finished", thread, name="settings-llm-fetch-thread")
            try:
                thread.deleteLater()
            except RuntimeError:
                pass

    def _on_llm_fetch_worker_finished(self, request_id: int):
        if request_id != self._llm_active_request_id:
            return

        thread = self._llm_fetch_thread
        if thread is not None:
            try:
                thread.quit()
            except RuntimeError:
                pass

    def _llm_fetch_purpose_for_result(self, request_id: int, mode_key: str) -> str:
        purpose = str(self._llm_fetch_purposes.pop(int(request_id), "") or "").strip()
        if purpose:
            return purpose
        if bool(self._llm_connection_test_pending.get(mode_key, False)):
            return "connection_test"
        return "refresh"

    def _llm_model_prefer_for_result(self, combo: QComboBox) -> str:
        request_prefer = str(self._llm_fetch_prefer_model or "").strip()
        current_text = str(combo.currentText() or "").strip()
        if current_text and current_text != request_prefer:
            return current_text
        return request_prefer or current_text

    def _llm_context_window_status_text(self, model_metadata: dict, model_name: str) -> str:
        if not isinstance(model_metadata, dict):
            return ""
        clean_model = str(model_name or "").strip()
        payload = model_metadata.get(clean_model)
        if not isinstance(payload, dict) and model_metadata:
            payload = next((item for item in model_metadata.values() if isinstance(item, dict)), {})
        if not isinstance(payload, dict):
            return ""
        try:
            tokens = int(payload.get("context_window", 0) or 0)
        except Exception:
            tokens = 0
        if tokens <= 0:
            return ""
        return f"最大上下文 {self._format_context_window_tokens(tokens)}，已覆盖默认值。"

    @staticmethod
    def _format_context_window_tokens(tokens: int) -> str:
        try:
            value = int(tokens)
        except Exception:
            value = 0
        if value <= 0:
            return "未知"
        if value >= 1_000_000 and value % 1_000_000 == 0:
            return f"{value // 1_000_000}M"
        if value >= 1_000_000:
            return f"{value / 1_000_000:.1f}M"
        if value >= 1000 and value % 1000 == 0:
            return f"{value // 1000}K"
        if value >= 1000:
            return f"{value / 1000:.1f}K"
        return str(value)

    def _on_llm_models_fetched(
        self,
        request_id: int,
        mode_key: str,
        models: list[str],
        model_metadata: dict,
        force_refresh: bool,
    ):
        if request_id != self._llm_active_request_id:
            return

        controls = self._llm_controls(mode_key)
        if controls is None:
            self._llm_fetch_purposes.pop(int(request_id), None)
            self._llm_connection_test_pending[mode_key] = False
            return
        combo, _refresh_btn, _test_btn, status_label = controls
        purpose = self._llm_fetch_purpose_for_result(request_id, mode_key)
        is_connection_test = purpose == "connection_test"
        prefer_model = self._llm_model_prefer_for_result(combo)
        self._refresh_llm_models(mode_key, prefer_model, models=models)

        remote_error = self.llm_service.get_last_models_fetch_error() if self.llm_service is not None else "LLM 服务不可用"
        error_summary = self._summarize_error_message(remote_error)

        if remote_error:
            if is_connection_test:
                self._set_llm_fetching(mode_key, False, f"连接测试失败：当前 Base URL/API Key 无法拉取模型；已保留当前选择。{error_summary}")
            else:
                self._set_llm_fetching(mode_key, False, f"刷新模型列表失败：已保留当前选择。{error_summary}")
            status_label.setToolTip(remote_error)
        elif models:
            context_status = self._llm_context_window_status_text(
                model_metadata,
                prefer_model or (models[0] if models else ""),
            )
            src_text = "远端" if force_refresh else "缓存/远端"
            if is_connection_test:
                self._set_llm_fetching(mode_key, False, f"连接测试通过：当前配置可用；顺带获取到 {len(models)} 个模型（{src_text}）。")
            else:
                self._set_llm_fetching(mode_key, False, f"模型列表已刷新：获取到 {len(models)} 个可用模型（{src_text}）。")
            status_label.setToolTip("")
            if context_status:
                status_label.setText(f"{status_label.text()} {context_status}")
        else:
            if is_connection_test:
                self._set_llm_fetching(mode_key, False, "连接测试通过，但远端未返回模型列表；可手动输入模型名。")
            else:
                self._set_llm_fetching(mode_key, False, "模型列表刷新完成，但远端未返回可用模型；可手动输入模型名。")
            status_label.setToolTip("")
        self._llm_connection_test_pending[mode_key] = False

    def _on_llm_models_fetch_error(
        self,
        request_id: int,
        mode_key: str,
        error_message: str,
        _force_refresh: bool,
    ):
        if request_id != self._llm_active_request_id:
            return

        controls = self._llm_controls(mode_key)
        if controls is None:
            self._llm_fetch_purposes.pop(int(request_id), None)
            self._llm_connection_test_pending[mode_key] = False
            return
        combo, _refresh_btn, _test_btn, status_label = controls
        purpose = self._llm_fetch_purpose_for_result(request_id, mode_key)
        is_connection_test = purpose == "connection_test"
        prefer_model = self._llm_model_prefer_for_result(combo)
        self._refresh_llm_models(mode_key, prefer_model, models=None)
        error_summary = self._summarize_error_message(error_message)
        if is_connection_test:
            self._set_llm_fetching(mode_key, False, f"连接测试失败：当前 Base URL/API Key 不可用；已保留当前选择。{error_summary}")
        else:
            self._set_llm_fetching(mode_key, False, f"刷新模型列表失败：已保留当前选择。{error_summary}")
        self._llm_connection_test_pending[mode_key] = False
        if error_message:
            status_label.setToolTip(error_message)

    def _summarize_error_message(self, error_message: str, max_len: int = 80) -> str:
        summary = " ".join(str(error_message or "").split())
        if not summary:
            return "未知错误"
        if len(summary) <= max_len:
            return summary
        return summary[: max_len - 1] + "..."

    def _set_llm_fetching(self, mode_key: str, is_fetching: bool, status_text: str = ""):
        self._llm_fetching = bool(is_fetching)
        controls = self._llm_controls(mode_key)
        if controls is None:
            return
        _combo, refresh_btn, test_btn, status_label = controls
        refresh_btn.setEnabled(not self._llm_fetching)
        test_btn.setEnabled(not self._llm_fetching)
        status_label.setText(status_text)

    def _apply_llm_base_url_hint(self, mode_key: str):
        default_url = self._get_default_llm_base_url(mode_key)
        edit = self.edit_byok_base_url
        if edit.text().strip() == "" and default_url:
            edit.setPlaceholderText(default_url)
        else:
            edit.setPlaceholderText(default_url or "可选，留空使用默认地址")

    def _get_default_llm_base_url(self, provider_key: str) -> str:
        return "https://models.inference.ai.azure.com"

    def _on_llm_mode_changed(self):
        self._update_llm_mode_ui()
        self._refresh_llm_models_async("primary", prefer_model=self.combo_byok_model.currentText(), force_refresh=True)
        self._schedule_autosave()

    def _build_differential_endpoint_override(self, mode_key: str) -> dict | None:
        card = self._get_differential_card_by_mode_key(mode_key)
        if card is None:
            return None
        edit_base = card.property("slicead_diff_base")
        edit_api = card.property("slicead_diff_api")
        if not edit_base or not edit_api:
            return None
        return {
            "mode": "differential",
            "base_url": str(edit_base.text() or "").strip(),
            "api_key": str(edit_api.text() or "").strip(),
        }

    def _on_refresh_differential_model_clicked(self, mode_key: str):
        controls = self._llm_controls(mode_key)
        if controls is None:
            return
        combo, _refresh_btn, _test_btn, _status = controls
        endpoint_override = self._build_differential_endpoint_override(mode_key)
        self._refresh_llm_models_async(
            mode_key,
            prefer_model=combo.currentText(),
            force_refresh=True,
            endpoint_override=endpoint_override,
            purpose="connection_test",
        )

    def _on_rag_config_changed(self, _checked: bool):
        self._update_rag_controls_state()
        self._schedule_vector_dir_hint_update()
        self._schedule_autosave()

    def _update_rag_controls_state(self):
        enabled = bool(getattr(self, "cb_rag_enabled", None) and self.cb_rag_enabled.isChecked())
        self.cb_cross_book_rag_enabled.setEnabled(enabled)
        self.edit_embedding_base_url.setEnabled(enabled)
        self.edit_embedding_api_key.setEnabled(enabled)
        self.edit_embedding_model.setEnabled(enabled)
        self.edit_vector_store_dir.setEnabled(enabled)
        self.btn_browse_vector_store_dir.setEnabled(enabled)
        self.spin_embedding_top_k.setEnabled(enabled)
        self.spin_embedding_chunk_size.setEnabled(enabled)
        self.spin_embedding_chunk_overlap.setEnabled(enabled)

    def _on_embedding_chunk_size_changed(self, value: int):
        max_overlap = max(0, int(value) - 50)
        self.spin_embedding_chunk_overlap.setMaximum(max_overlap)
        if self.spin_embedding_chunk_overlap.value() > max_overlap:
            self.spin_embedding_chunk_overlap.setValue(max_overlap)
        self._schedule_autosave()

    def _on_browse_vector_store_dir_clicked(self):
        current = str(self.edit_vector_store_dir.text() or "").strip()
        if not current:
            current = self.repository.ensure_vector_store_dir("")
        selected = QFileDialog.getExistingDirectory(self, "选择向量存储目录", current)
        if selected:
            self.edit_vector_store_dir.setText(selected)
            self._update_vector_dir_hint()
            self._schedule_autosave()

    def _on_vector_dir_edited(self):
        self._schedule_vector_dir_hint_update()
        self._schedule_autosave()

    def _validate_vector_store_dir(self) -> tuple[bool, str]:
        raw = str(self.edit_vector_store_dir.text() or "").strip()
        if not raw:
            return False, "向量目录不能为空"

        expanded = os.path.expanduser(raw)
        if not os.path.isabs(expanded):
            expanded = os.path.join(self.repository.data_path, expanded)

        try:
            os.makedirs(expanded, exist_ok=True)
            probe_path = os.path.join(expanded, ".slicead_write_probe")
            with open(probe_path, "w", encoding="utf-8") as probe:
                probe.write("ok")
            os.remove(probe_path)
            self.edit_vector_store_dir.setText(expanded)
            return True, "ok"
        except Exception as exc:
            return False, f"向量目录不可写: {exc}"

    def _update_vector_dir_hint(self):
        if not bool(self.cb_rag_enabled.isChecked()):
            self.lbl_vector_dir_hint.setVisible(False)
            self.lbl_vector_dir_hint.setText("")
            return

        ok, msg = self._validate_vector_store_dir()
        if ok:
            self.lbl_vector_dir_hint.setVisible(False)
            self.lbl_vector_dir_hint.setText("")
            return

        self.lbl_vector_dir_hint.setText(msg)
        self.lbl_vector_dir_hint.setVisible(True)

    def _schedule_vector_dir_hint_update(self):
        if getattr(self, "_is_initializing", False):
            return
        if not bool(getattr(self, "cb_rag_enabled", None) and self.cb_rag_enabled.isChecked()):
            if hasattr(self, "lbl_vector_dir_hint"):
                self.lbl_vector_dir_hint.setVisible(False)
                self.lbl_vector_dir_hint.setText("")
            if hasattr(self, "_vector_hint_timer"):
                self._vector_hint_timer.stop()
            return
        try:
            self._vector_hint_timer.start()
        except Exception:
            self._update_vector_dir_hint()

    def _on_test_llm_connection_clicked(self, mode_key: str):
        mode = str(mode_key or "").strip().lower()
        if not mode:
            return
        self._llm_connection_test_pending[mode_key] = True
        controls = self._llm_controls(mode_key)
        if controls is None:
            self._llm_connection_test_pending[mode_key] = False
            return
        combo, _refresh_btn, _test_btn, _status_label = controls
        endpoint_override = None
        if mode != "primary":
            endpoint_override = self._build_differential_endpoint_override(mode_key)
        self._refresh_llm_models_async(
            mode_key,
            prefer_model=combo.currentText(),
            force_refresh=True,
            endpoint_override=endpoint_override,
        )

    def setup_style_tab(self):
        layout = self._create_scrollable_tab_layout(self.tab_style)

        # --- 预设主题 + 阅读区夜间模式 ---
        group_preset = QGroupBox("主题预设 (Presets)")
        preset_form = QFormLayout()
        preset_form.setHorizontalSpacing(10)
        preset_form.setVerticalSpacing(8)
        layout.addWidget(group_preset)

        self.combo_preset = ForcedArrowComboBox()

        # 使用新的主题预设
        self.theme_presets = [
            ("default", "默认 (Default - Deep Space)"),
            ("zen", "禅苑绿 (Zen Garden)"),
            ("ember", "余烬暖 (Ember Dusk)"),
            ("cyber", "赛博紫 (Cyber Void)"),
            ("custom", "自定义 (Custom)")
        ]

        self.combo_preset.addItems([name for _, name in self.theme_presets])
        self.combo_preset.currentIndexChanged.connect(self.on_preset_changed)
        self.combo_preset.currentIndexChanged.connect(self._schedule_autosave)
        preset_form.addRow("选择预设:", self.combo_preset)

        # 统一阅读区夜间模式开关
        self.cb_reader_night_mode = QCheckBox("阅读区夜间模式（PDF 蒙版 / EPUB 反色）")
        self.cb_reader_night_mode.setChecked(
            bool(getattr(self.style_settings, "reader_night_mode_enabled", False))
        )
        self.cb_reader_night_mode.toggled.connect(self._on_reader_night_mode_toggled)
        self.cb_reader_night_mode.toggled.connect(self._schedule_autosave)
        preset_form.addRow("", self.cb_reader_night_mode)
        group_preset.setLayout(preset_form)

        # --- 自定义颜色 ---
        self.group_custom = QGroupBox("色彩配置")
        custom_layout = QFormLayout()
        
        self.btn_primary = ColorButton(self.style_settings.primary_color)
        self.btn_secondary = ColorButton(self.style_settings.secondary_color)
        
        # 当颜色改变时，若当前非自定义主题则自动切到 "Custom"
        self.btn_primary.colorChanged.connect(self._on_theme_color_changed)
        self.btn_secondary.colorChanged.connect(self._on_theme_color_changed)
        self.btn_primary.colorChanged.connect(self._schedule_autosave)
        self.btn_secondary.colorChanged.connect(self._schedule_autosave)

        self._sync_preset_combo_from_settings()

        custom_layout.addRow("主色调 (Primary):", self.btn_primary)
        custom_layout.addRow("副色调 (Secondary/Contrast):", self.btn_secondary)
        
        note = QLabel("注：主色调用于高亮，副色调用于背景区分。")
        note.setWordWrap(True)
        note.setStyleSheet("color: #8a919f; font-size: 8pt; margin-top: 10px;") # 11px -> 8pt
        custom_layout.addRow(note)
        
        self.group_custom.setLayout(custom_layout)
        layout.addWidget(self.group_custom)

        group_focus_color = QGroupBox("聚焦线配置")
        focus_color_form = QFormLayout()

        self.cb_focus_custom_colors = QCheckBox("启用聚焦线颜色自定义")
        self.cb_focus_custom_colors.setChecked(
            bool(getattr(self.style_settings, "focus_line_custom_colors_enabled", False))
        )
        self.cb_focus_custom_colors.toggled.connect(self._update_focus_line_color_custom_ui)
        self.cb_focus_custom_colors.toggled.connect(self._schedule_autosave)

        self.btn_focus_current_color = ColorButton(
            str(getattr(self.style_settings, "focus_line_current_line_color", "#4f86f7"))
        )
        self.btn_focus_other_color = ColorButton(
            str(getattr(self.style_settings, "focus_line_other_line_color", "#9fbcfb"))
        )
        self.btn_focus_current_color.colorChanged.connect(self._schedule_autosave)
        self.btn_focus_other_color.colorChanged.connect(self._schedule_autosave)

        focus_color_form.addRow("颜色自定义:", self.cb_focus_custom_colors)
        focus_color_form.addRow("当前行颜色:", self.btn_focus_current_color)
        focus_color_form.addRow("非所在行颜色:", self.btn_focus_other_color)
        group_focus_color.setLayout(focus_color_form)
        layout.addWidget(group_focus_color)
        self._update_focus_line_color_custom_ui(self.cb_focus_custom_colors.isChecked())

        # --- PDF 阅读区设置 ---
        group_pdf = QGroupBox("PDF 阅读区（夜间模式参数）")
        pdf_form = QFormLayout()
        pdf_form.setHorizontalSpacing(10)
        pdf_form.setVerticalSpacing(8)

        self.dspin_pdf_opacity = QDoubleSpinBox()
        self.dspin_pdf_opacity.setRange(0.05, 0.95)
        self.dspin_pdf_opacity.setSingleStep(0.05)
        self.dspin_pdf_opacity.setDecimals(2)
        self.dspin_pdf_opacity.setValue(
            float(getattr(self.style_settings, "pdf_night_mode_opacity", 0.45))
        )
        self.dspin_pdf_opacity.setToolTip("蒙版透明度：值越大遮挡越多，屏幕越暗")
        self.dspin_pdf_opacity.valueChanged.connect(self._schedule_autosave)

        self.btn_pdf_night_color = ColorButton(
            str(getattr(self.style_settings, "pdf_night_mode_color", "#808080"))
        )
        self.btn_pdf_night_color.colorChanged.connect(self._schedule_autosave)

        pdf_form.addRow("蒙版透明度:", self.dspin_pdf_opacity)
        pdf_form.addRow("蒙版颜色:", self.btn_pdf_night_color)
        group_pdf.setLayout(pdf_form)
        layout.addWidget(group_pdf)
        self._on_reader_night_mode_toggled(self.cb_reader_night_mode.isChecked())

        # --- EPUB 阅读区设置 ---
        group_epub = QGroupBox("EPUB 阅读区")
        epub_form = QFormLayout()
        epub_form.setHorizontalSpacing(10)
        epub_form.setVerticalSpacing(8)

        self.dspin_epub_line_height = QDoubleSpinBox()
        self.dspin_epub_line_height.setRange(1.0, 3.0)
        self.dspin_epub_line_height.setSingleStep(0.1)
        self.dspin_epub_line_height.setDecimals(1)
        self.dspin_epub_line_height.setValue(
            float(getattr(self.style_settings, "epub_line_height", 1.6))
        )
        self.dspin_epub_line_height.valueChanged.connect(self._schedule_autosave)

        self.dspin_epub_letter_spacing = QDoubleSpinBox()
        self.dspin_epub_letter_spacing.setRange(0.0, 10.0)
        self.dspin_epub_letter_spacing.setSingleStep(0.5)
        self.dspin_epub_letter_spacing.setDecimals(1)
        self.dspin_epub_letter_spacing.setSuffix(" px")
        self.dspin_epub_letter_spacing.setValue(
            float(getattr(self.style_settings, "epub_letter_spacing", 0.0))
        )
        self.dspin_epub_letter_spacing.valueChanged.connect(self._schedule_autosave)

        self.spin_epub_font_size = QSpinBox()
        self.spin_epub_font_size.setRange(10, 48)
        self.spin_epub_font_size.setSuffix(" px")
        self.spin_epub_font_size.setValue(
            int(getattr(self.style_settings, "epub_font_size", 18))
        )
        self.spin_epub_font_size.valueChanged.connect(self._schedule_autosave)

        epub_form.addRow("行间距:", self.dspin_epub_line_height)
        epub_form.addRow("字间距:", self.dspin_epub_letter_spacing)
        epub_form.addRow("字体大小:", self.spin_epub_font_size)
        group_epub.setLayout(epub_form)
        layout.addWidget(group_epub)

        layout.addStretch()

    def setup_shortcuts_tab(self):
        content_layout = self._create_scrollable_tab_layout(self.tab_shortcuts)
        content_layout.setSpacing(12)

        default_shortcuts = StyleSettings().shortcuts
        current_shortcuts = getattr(self.style_settings, "shortcuts", {}) or default_shortcuts

        self.recorder_buttons = {} # key -> widget
        self.shortcut_labels = {} # key -> label text

        def add_group(title: str, defs: list[tuple[str, str, str]]):
            group = QGroupBox(title)
            form = QFormLayout()
            for key, label_text, _ in defs:
                # 只取列表里的第一个作为主要快捷键显示用于录制
                current_vals = current_shortcuts.get(key, default_shortcuts.get(key, []))
                init_val = current_vals[0] if current_vals else ""
                
                btn = ShortcutRecorderButton(init_val)
                # 绑定信号
                btn.keyRecorded.connect(lambda k, k_key=key, k_btn=btn: self.on_shortcut_recorded(k, k_key, k_btn))
                
                self.recorder_buttons[key] = btn
                self.shortcut_labels[key] = label_text
                
                form.addRow(label_text, btn)
            group.setLayout(form)
            content_layout.addWidget(group)
            return group

        # 全局
        add_group(
            "全局快捷键",
            [
                ("global.open_settings", "打开设置:", ""),
                ("global.import_books", "导入书籍:", ""),
                ("global.focus_search", "聚焦搜索:", ""),
                ("global.go_bookshelf", "返回书架:", ""),
            ],
        )

        # 书架页
        add_group(
            "书架页快捷键",
            [
                ("bookshelf.open_selected", "打开选中书籍:", ""),
                ("bookshelf.delete_selected", "移除选中书籍:", ""),
                ("bookshelf.refresh", "刷新书库:", ""),
                ("bookshelf.new_collection", "新建收纳集:", ""),
                ("bookshelf.rename_collection", "重命名收纳集:", ""),
            ],
        )

        # 阅读页
        add_group(
            "阅读页快捷键",
            [
                ("viewer.back_to_shelf", "返回书架:", ""),
                ("viewer.open_settings", "打开设置:", ""),
                ("viewer.prev_page", "上一页:", ""),
                ("viewer.next_page", "下一页:", ""),
                ("viewer.quick_switch", "快速跳转(往返):", ""),
                ("viewer.mark_quick_switch_anchor", "主动快切标记:", ""),
                ("viewer.toggle_immersive", "切换沉浸:", ""),
                ("viewer.toggle_sidebar", "收展侧边栏:", ""),
                ("viewer.ai_explain", "AI 解释窗口:", ""),
                ("viewer.toggle_focus_line", "聚焦辅助开关:", ""),
                ("viewer.focus_line_hold", "聚焦线延展(按住):", ""),
                ("viewer.focus_line_step_up", "逐行聚焦上移一行:", ""),
                ("viewer.zoom_in", "放大:", ""),
                ("viewer.zoom_out", "缩小:", ""),
            ],
        )

        # 阅读页 - 滚动控制
        add_group(
            "阅读页滚动控制",
            [
                ("viewer.scroll_up", "向上滚动:", ""),
                ("viewer.scroll_down", "向下滚动:", ""),
                ("viewer.scroll_left", "向左滚动:", ""),
                ("viewer.scroll_right", "向右滚动:", ""),
            ],
        )

        note = QLabel("注：点击按钮进入录制模式，按下键盘即可设置。若按键冲突会自动提示。")
        note.setWordWrap(True)
        note.setStyleSheet("color: #8a919f; font-size: 11px; margin-top: 6px;")
        content_layout.addWidget(note)

        btn_reset = QPushButton("恢复默认快捷键")
        btn_reset.setStyleSheet("background-color: #3c414f; color: #d1d5db;")
        
        def reset_shortcuts():
            for k, btn in self.recorder_buttons.items():
                def_vals = default_shortcuts.get(k, [])
                val = def_vals[0] if def_vals else ""
                btn.key_sequence_str = val
                btn.setText(val or "无")
                # 显式重置录制状态
                btn.is_recording = False
                btn.setChecked(False)
                btn.update_style()
            self._schedule_autosave()

        btn_reset.clicked.connect(reset_shortcuts)
        content_layout.addWidget(btn_reset)
        content_layout.addStretch()

    def on_shortcut_recorded(self, new_key_str, key_key, widget):
        if not new_key_str: return

        # 检查冲突
        for k, other_btn in self.recorder_buttons.items():
            if other_btn == widget:
                continue
            
            # 简单字符串判等
            if other_btn.key_sequence_str == new_key_str:
                label = self.shortcut_labels.get(k, k)
                QMessageBox.warning(self, "快捷键冲突", 
                                    f"按键 '{new_key_str}' 已被 '{label.strip(':')}' 占用！\n\n将跳转到冲突项。")
                
                # 滚到冲突项并高亮
                # 使用 ensureWidgetVisible 确保可见 (ScrollArea)
                scroll_area = self.tab_shortcuts.findChild(QScrollArea)
                if scroll_area:
                     scroll_area.ensureWidgetVisible(other_btn)
                
                other_btn.setFocus()
                
                # 重置当前项
                widget.key_sequence_str = ""
                widget.setText("无")
                widget.update_style()
                return

        self._schedule_autosave()

    def on_preset_changed(self, index):
        key = self.theme_presets[index][0]

        # Map key to theme palette
        if key == "default" or key == "default_dark":
             palette = ThemePresets.DEEP_SPACE
        elif key == "zen":
             palette = ThemePresets.ZEN_GARDEN
        elif key == "ember":
             palette = ThemePresets.EMBER_DUSK
        elif key == "cyber":
             palette = ThemePresets.CYBER_VOID
        else:
             return # Custom - do not change colors automatically
             
        if palette:
            self.btn_primary.set_color(palette.accent)
            self.btn_secondary.set_color(palette.bg_secondary)

    def _on_theme_color_changed(self, _new_color: str):
        if not hasattr(self, "combo_preset") or not hasattr(self, "theme_presets"):
            return
        custom_index = len(self.theme_presets) - 1
        if self.combo_preset.currentIndex() != custom_index:
            self.combo_preset.setCurrentIndex(custom_index)

    def _canonical_theme_preset(self, preset_key: str) -> str:
        aliases = {
            "default_dark": "default",
            "deep_space": "default",
            "default": "default",
            "zen": "zen",
            "ember": "ember",
            "cyber": "cyber",
            "custom": "custom",
        }
        return aliases.get(str(preset_key or "default").strip().lower(), "default")

    def _sync_preset_combo_from_settings(self):
        if not hasattr(self, "combo_preset") or not hasattr(self, "theme_presets"):
            return
        current_preset = self._canonical_theme_preset(getattr(self.style_settings, "theme_preset", "default"))
        index = 0
        for i, (key, _name) in enumerate(self.theme_presets):
            if key == current_preset:
                index = i
                break
        self.combo_preset.setCurrentIndex(index)

    def _build_theme_signature(self, style_settings: StyleSettings):
        """主题签名用于检测是否需要重启（含夜间模式）。"""
        preset = self._canonical_theme_preset(getattr(style_settings, "theme_preset", "default"))
        night = bool(getattr(style_settings, "reader_night_mode_enabled", False))
        if preset != "custom":
            return (preset, night)
        return (
            preset,
            ThemeEngine.sanitize_user_color(getattr(style_settings, "primary_color", ""), "#4f86f7"),
            ThemeEngine.sanitize_user_color(getattr(style_settings, "secondary_color", ""), "#2b2d31"),
            ThemeEngine.sanitize_user_color(getattr(style_settings, "background_color", ""), "#181a1d"),
            ThemeEngine.sanitize_user_color(getattr(style_settings, "text_color", ""), "#e5e7eb"),
            night,
        )
            
    def setup_view_tab(self):
        layout = self._create_scrollable_tab_layout(self.tab_view)
        
        # 模式选择
        mode_box = QGroupBox("视图模式")
        mode_layout = QVBoxLayout()
        self.check_continuous = QCheckBox("连续滚动模式 (Continuous Mode)")
        self.check_discrete = QCheckBox("离散滚动模式 (Discrete Mode)")
        mode_layout.addWidget(self.check_continuous)

        self.btn_continuous_settings_toggle = QPushButton("展开连续模式设置")
        self.btn_continuous_settings_toggle.setCheckable(True)
        self.btn_continuous_settings_toggle.setChecked(False)
        self.btn_continuous_settings_toggle.setFixedHeight(24)
        self.btn_continuous_settings_toggle.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.btn_continuous_settings_toggle.setStyleSheet(
            "background-color: #3c414f; color: #d1d5db; padding: 2px 8px; font-weight: normal;"
        )
        self.btn_continuous_settings_toggle.clicked.connect(
            lambda checked: self._set_view_subsettings_open("continuous", bool(checked))
        )
        mode_layout.addWidget(self.btn_continuous_settings_toggle, 0, Qt.AlignmentFlag.AlignLeft)

        self.panel_continuous_settings = QWidget()
        cont_form = QFormLayout(self.panel_continuous_settings)
        cont_form.setContentsMargins(20, 0, 0, 0)
        cont_form.setHorizontalSpacing(10)
        cont_form.setVerticalSpacing(8)
        
        self.spin_page_spacing = QSpinBox()
        self.spin_page_spacing.setRange(0, 100)
        self.spin_page_spacing.setValue(getattr(self.style_settings, "view_page_spacing", 10))
        self.spin_page_spacing.setSuffix(" px")
        
        cont_form.addRow("垂直页间距:", self.spin_page_spacing)
        self.panel_continuous_settings.setVisible(False)
        mode_layout.addWidget(self.panel_continuous_settings)
        
        mode_layout.addWidget(self.check_discrete)

        self.btn_discrete_settings_toggle = QPushButton("展开离散模式设置")
        self.btn_discrete_settings_toggle.setCheckable(True)
        self.btn_discrete_settings_toggle.setChecked(False)
        self.btn_discrete_settings_toggle.setFixedHeight(24)
        self.btn_discrete_settings_toggle.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.btn_discrete_settings_toggle.setStyleSheet(
            "background-color: #3c414f; color: #d1d5db; padding: 2px 8px; font-weight: normal;"
        )
        self.btn_discrete_settings_toggle.clicked.connect(
            lambda checked: self._set_view_subsettings_open("discrete", bool(checked))
        )
        mode_layout.addWidget(self.btn_discrete_settings_toggle, 0, Qt.AlignmentFlag.AlignLeft)

        self.panel_discrete_settings = QWidget()
        discrete_form = QFormLayout(self.panel_discrete_settings)
        discrete_form.setContentsMargins(20, 0, 0, 0)
        discrete_form.setHorizontalSpacing(10)
        discrete_form.setVerticalSpacing(8)

        self.cb_discrete_h_flip = QCheckBox("横向滚动到底时自动翻页")
        self.cb_discrete_h_flip.setChecked(getattr(self.style_settings, "view_discrete_auto_flip_h", True))
        
        self.cb_discrete_v_flip = QCheckBox("竖向滚动到底时自动翻页")
        self.cb_discrete_v_flip.setChecked(getattr(self.style_settings, "view_discrete_auto_flip_v", True))

        self.cb_discrete_page_extend = QCheckBox("页底补偿下边距")
        self.cb_discrete_page_extend.setChecked(
            bool(getattr(self.style_settings, "view_discrete_page_extend", False))
        )
        
        self.spin_discrete_page_extend_px = QSpinBox()
        self.spin_discrete_page_extend_px.setRange(0, 500)
        self.spin_discrete_page_extend_px.setSuffix(" px")
        self.spin_discrete_page_extend_px.setValue(
            int(getattr(self.style_settings, "view_discrete_page_extend_px", 74))
        )
        self.spin_discrete_page_extend_px.setEnabled(self.cb_discrete_page_extend.isChecked())
        self.cb_discrete_page_extend.toggled.connect(self.spin_discrete_page_extend_px.setEnabled)

        extend_layout = QHBoxLayout()
        extend_layout.setContentsMargins(0, 0, 0, 0)
        extend_layout.addWidget(self.cb_discrete_page_extend)
        extend_layout.addWidget(self.spin_discrete_page_extend_px)
        extend_layout.addStretch(1)

        discrete_form.addRow("", self.cb_discrete_h_flip)
        discrete_form.addRow("", self.cb_discrete_v_flip)
        discrete_form.addRow("", extend_layout)
        self.panel_discrete_settings.setVisible(False)
        mode_layout.addWidget(self.panel_discrete_settings)
        mode_box.setLayout(mode_layout)
        layout.addWidget(mode_box)

        page_standard_box = QGroupBox("页码标准")
        page_standard_form = QFormLayout()
        self.combo_page_number_standard = ForcedArrowComboBox()
        self.combo_page_number_standard.addItem("书籍实际页（物理页，首页=1）", "physical")
        self.combo_page_number_standard.setCurrentIndex(0)
        self.combo_page_number_standard.currentIndexChanged.connect(self._schedule_autosave)
        page_standard_form.addRow("显示与 AI 页码解释:", self.combo_page_number_standard)

        page_standard_hint = QLabel("页面显示、AI 工具和跳转动作统一使用书籍实际页码（首页=1）。")
        page_standard_hint.setWordWrap(True)
        page_standard_hint.setStyleSheet("color: #9ca3af;")
        page_standard_form.addRow("", page_standard_hint)
        page_standard_box.setLayout(page_standard_form)
        layout.addWidget(page_standard_box)

        # 逻辑控制：互斥勾选与面板启用/禁用
        self.check_continuous.clicked.connect(lambda: self.set_view_mode("continuous"))
        self.check_discrete.clicked.connect(lambda: self.set_view_mode("discrete"))
        self.check_continuous.clicked.connect(self._schedule_autosave)
        self.check_discrete.clicked.connect(self._schedule_autosave)
        self.spin_page_spacing.valueChanged.connect(self._schedule_autosave)
        self.cb_discrete_h_flip.toggled.connect(self._schedule_autosave)
        self.cb_discrete_v_flip.toggled.connect(self._schedule_autosave)
        self.cb_discrete_page_extend.toggled.connect(self._schedule_autosave)
        self.spin_discrete_page_extend_px.valueChanged.connect(self._schedule_autosave)

        # 初始化状态
        current_mode = getattr(self.style_settings, "view_mode", "continuous")
        self.set_view_mode(current_mode)

        immersive_box = QGroupBox("沉浸模式")
        immersive_layout = QVBoxLayout()
        self.cb_sidebar_callable_in_immersive = QCheckBox("可调用侧边栏")
        self.cb_sidebar_callable_in_immersive.setChecked(
            not bool(getattr(self.style_settings, "hide_expand_button_in_immersive", False))
        )
        self.cb_sidebar_callable_in_immersive.toggled.connect(self._schedule_autosave)
        immersive_layout.addWidget(self.cb_sidebar_callable_in_immersive)

        self.cb_immersive_auto_hide_cursor = QCheckBox("自动隐藏阅读区光标")
        self.cb_immersive_auto_hide_cursor.setChecked(
            bool(getattr(self.style_settings, "immersive_auto_hide_cursor", True))
        )
        self.cb_immersive_auto_hide_cursor.toggled.connect(self._schedule_autosave)
        immersive_layout.addWidget(self.cb_immersive_auto_hide_cursor)

        immersive_box.setLayout(immersive_layout)
        layout.addWidget(immersive_box)

        layout.addStretch()

    def setup_general_tab(self):
        layout = self._create_scrollable_tab_layout(self.tab_general)

        language_row = QHBoxLayout()
        language_row.setContentsMargins(0, 0, 0, 0)
        language_row.addWidget(QLabel("应用语言:"))
        self.combo_application_language = ForcedArrowComboBox()
        self.combo_application_language.addItem("中文", "zh")
        self.combo_application_language.addItem("English", "en")
        current_language = normalize_language(getattr(self.style_settings, "application_language", "zh"))
        language_index = self.combo_application_language.findData(current_language)
        self.combo_application_language.setCurrentIndex(language_index if language_index >= 0 else 0)
        self.combo_application_language.currentIndexChanged.connect(self._schedule_autosave)
        language_row.addWidget(self.combo_application_language)
        language_row.addStretch(1)
        layout.addLayout(language_row)

        current_save_mode = str(getattr(self.style_settings, "settings_save_mode", "manual") or "manual").strip().lower()
        self.cb_settings_autosave = QCheckBox("设置后自动保存")
        self.cb_settings_autosave.setChecked(current_save_mode == "autosave")
        self.cb_settings_autosave.toggled.connect(self._on_settings_autosave_toggled)
        layout.addWidget(self.cb_settings_autosave)

        self.cb_auto_select_sentence_punct = QCheckBox("文本选择时自动纳入句尾符号")
        self.cb_auto_select_sentence_punct.setChecked(
            getattr(self.style_settings, "auto_select_sentence_punct", True)
        )
        self.cb_auto_select_sentence_punct.toggled.connect(self._schedule_autosave)
        layout.addWidget(self.cb_auto_select_sentence_punct)

        self.cb_allow_wheel_adjust_parameters = QCheckBox("允许滚轮调整参数")
        self.cb_allow_wheel_adjust_parameters.setChecked(False)
        self.cb_allow_wheel_adjust_parameters.setEnabled(False)
        self.cb_allow_wheel_adjust_parameters.setToolTip("设置窗口内已禁用滚轮调整输入框和参数，防止误触。")
        self.cb_allow_wheel_adjust_parameters.toggled.connect(self._on_allow_wheel_adjust_parameters_toggled)
        self.cb_allow_wheel_adjust_parameters.toggled.connect(self._schedule_autosave)
        layout.addWidget(self.cb_allow_wheel_adjust_parameters)

        algorithm_row = QHBoxLayout()
        algorithm_row.setContentsMargins(0, 0, 0, 0)
        algorithm_label = QLabel("聚焦线算法")
        self.combo_focus_line_algorithm = ForcedArrowComboBox()
        self.combo_focus_line_algorithm.addItem("按住延展", "extend_hold")
        self.combo_focus_line_algorithm.addItem("逐行聚焦", "line_by_line")
        current_algorithm = str(getattr(self.style_settings, "focus_line_algorithm", "extend_hold") or "extend_hold").strip()
        current_index = self.combo_focus_line_algorithm.findData(current_algorithm)
        self.combo_focus_line_algorithm.setCurrentIndex(current_index if current_index >= 0 else 0)
        self.combo_focus_line_algorithm.currentIndexChanged.connect(self._schedule_autosave)
        algorithm_row.addWidget(algorithm_label)
        algorithm_row.addSpacing(12)
        algorithm_row.addWidget(self.combo_focus_line_algorithm)
        algorithm_row.addStretch(1)
        layout.addLayout(algorithm_row)

        self.btn_toggle_focus_params = QPushButton("展开聚焦辅助线设置")
        self.btn_toggle_focus_params.setStyleSheet("background-color: #3c414f; color: #d1d5db;")
        self.btn_toggle_focus_params.clicked.connect(self._toggle_focus_panel)
        layout.addWidget(self.btn_toggle_focus_params)

        self.focus_params_container = QWidget()
        form = QFormLayout(self.focus_params_container)
        form.setContentsMargins(0, 0, 0, 0)

        self.spin_focus_k = QSpinBox()
        self.spin_focus_k.setRange(100, 2000)
        self.spin_focus_k.setSuffix(" ms")
        self.spin_focus_k.setSingleStep(20)
        self.spin_focus_k.setValue(getattr(self.style_settings, "focus_line_k_ms", 320))
        self.spin_focus_k.valueChanged.connect(self._schedule_autosave)

        self.spin_focus_cwnd_init = QDoubleSpinBox()
        self.spin_focus_cwnd_init.setRange(0.5, 80.0)
        self.spin_focus_cwnd_init.setSingleStep(0.5)
        self.spin_focus_cwnd_init.setValue(getattr(self.style_settings, "focus_line_cwnd_initial", 2.0))
        self.spin_focus_cwnd_init.valueChanged.connect(self._schedule_autosave)

        self.spin_focus_cwnd_min = QDoubleSpinBox()
        self.spin_focus_cwnd_min.setRange(0.5, 20.0)
        self.spin_focus_cwnd_min.setSingleStep(0.5)
        self.spin_focus_cwnd_min.setValue(getattr(self.style_settings, "focus_line_cwnd_min", 1.0))
        self.spin_focus_cwnd_min.valueChanged.connect(self._schedule_autosave)

        self.spin_focus_cwnd_max = QDoubleSpinBox()
        self.spin_focus_cwnd_max.setRange(2.0, 200.0)
        self.spin_focus_cwnd_max.setSingleStep(1.0)
        self.spin_focus_cwnd_max.setValue(getattr(self.style_settings, "focus_line_cwnd_max", 90.0))
        self.spin_focus_cwnd_max.valueChanged.connect(self._schedule_autosave)

        self.spin_focus_speed_boost = QDoubleSpinBox()
        self.spin_focus_speed_boost.setRange(1.0, 3.0)
        self.spin_focus_speed_boost.setSingleStep(0.1)
        self.spin_focus_speed_boost.setValue(getattr(self.style_settings, "focus_line_speed_boost", 1.6))
        self.spin_focus_speed_boost.valueChanged.connect(self._schedule_autosave)

        self.spin_focus_shrink_ramp = QSpinBox()
        self.spin_focus_shrink_ramp.setRange(200, 3000)
        self.spin_focus_shrink_ramp.setSingleStep(50)
        self.spin_focus_shrink_ramp.setValue(getattr(self.style_settings, "focus_line_shrink_ramp_ms", 500))
        self.spin_focus_shrink_ramp.valueChanged.connect(self._schedule_autosave)

        self.spin_focus_logistic_a = QDoubleSpinBox()
        self.spin_focus_logistic_a.setRange(5.0, 10.0)
        self.spin_focus_logistic_a.setSingleStep(0.5)
        self.spin_focus_logistic_a.setValue(getattr(self.style_settings, "focus_line_logistic_a", 8.0))
        self.spin_focus_logistic_a.valueChanged.connect(self._schedule_autosave)

        self.spin_focus_shrink_min_speed = QDoubleSpinBox()
        self.spin_focus_shrink_min_speed.setRange(0.5, 40.0)
        self.spin_focus_shrink_min_speed.setSingleStep(0.5)
        self.spin_focus_shrink_min_speed.setValue(
            getattr(self.style_settings, "focus_line_shrink_min_speed", 1.0)
        )
        self.spin_focus_shrink_min_speed.valueChanged.connect(self._schedule_autosave)

        self.spin_focus_shrink_max_speed = QDoubleSpinBox()
        self.spin_focus_shrink_max_speed.setRange(1.0, 80.0)
        self.spin_focus_shrink_max_speed.setSingleStep(1.0)
        self.spin_focus_shrink_max_speed.setValue(
            getattr(self.style_settings, "focus_line_shrink_max_speed", 80.0)
        )
        self.spin_focus_shrink_max_speed.valueChanged.connect(self._schedule_autosave)

        self.spin_focus_threshold_p = QSpinBox()
        self.spin_focus_threshold_p.setRange(5, 200)
        self.spin_focus_threshold_p.setSingleStep(1)
        self.spin_focus_threshold_p.setValue(getattr(self.style_settings, "focus_line_threshold_p", 10))
        self.spin_focus_threshold_p.valueChanged.connect(self._schedule_autosave)

        self.spin_focus_cs_decay = QSpinBox()
        self.spin_focus_cs_decay.setRange(500, 5000)
        self.spin_focus_cs_decay.setSingleStep(100)
        self.spin_focus_cs_decay.setValue(getattr(self.style_settings, "focus_line_cs_decay_ms", 2000))
        self.spin_focus_cs_decay.valueChanged.connect(self._schedule_autosave)

        self.spin_focus_shrink_delay = QSpinBox()
        self.spin_focus_shrink_delay.setRange(1000, 15000)
        self.spin_focus_shrink_delay.setSingleStep(500)
        self.spin_focus_shrink_delay.setValue(getattr(self.style_settings, "focus_line_shrink_delay_ms", 5000))
        self.spin_focus_shrink_delay.valueChanged.connect(self._schedule_autosave)

        form.addRow("阈值 k:", self.spin_focus_k)
        form.addRow("初始延展量:", self.spin_focus_cwnd_init)
        form.addRow("最小延展量:", self.spin_focus_cwnd_min)
        form.addRow("最大延展量:", self.spin_focus_cwnd_max)
        form.addRow("无字上方加速倍率:", self.spin_focus_speed_boost)
        form.addRow("回缩缓变时长:", self.spin_focus_shrink_ramp)
        form.addRow("CapLogistic 参数 a:", self.spin_focus_logistic_a)
        form.addRow("回缩最小速度:", self.spin_focus_shrink_min_speed)
        form.addRow("回缩最大速度:", self.spin_focus_shrink_max_speed)
        form.addRow("阈值 p:", self.spin_focus_threshold_p)
        form.addRow("二阶段衰减(ms):", self.spin_focus_cs_decay)
        form.addRow("回缩延迟:", self.spin_focus_shrink_delay)
        layout.addWidget(self.focus_params_container)
        self._set_focus_panel_open(False)

        layout.addStretch()
        self._update_save_controls_visibility()

    def _toggle_focus_panel(self):
        is_open = bool(self.focus_params_container.isVisible())
        self._set_focus_panel_open(not is_open)

    def _set_focus_panel_open(self, open_state: bool):
        is_open = bool(open_state)
        self.focus_params_container.setVisible(is_open)
        self.btn_toggle_focus_params.setText("收起聚焦辅助线设置" if is_open else "展开聚焦辅助线设置")

    def _iter_general_parameter_wheel_targets(self):
        return [
            self.spin_focus_k,
            self.spin_focus_cwnd_init,
            self.spin_focus_cwnd_min,
            self.spin_focus_cwnd_max,
            self.spin_focus_speed_boost,
            self.spin_focus_shrink_ramp,
            self.spin_focus_logistic_a,
            self.spin_focus_shrink_min_speed,
            self.spin_focus_shrink_max_speed,
            self.spin_focus_threshold_p,
            self.spin_focus_cs_decay,
            self.spin_focus_shrink_delay,
        ]

    def _on_allow_wheel_adjust_parameters_toggled(self, enabled: bool):
        if enabled and hasattr(self, "cb_allow_wheel_adjust_parameters"):
            self.cb_allow_wheel_adjust_parameters.blockSignals(True)
            self.cb_allow_wheel_adjust_parameters.setChecked(False)
            self.cb_allow_wheel_adjust_parameters.blockSignals(False)
        if hasattr(self, "_general_param_wheel_filter"):
            self._general_param_wheel_filter.set_allow_wheel(False)  # type: ignore[reportAttributeAccessIssue]

    def _update_focus_line_color_custom_ui(self, enabled: bool):
        is_enabled = bool(enabled)
        if hasattr(self, "btn_focus_current_color"):
            self.btn_focus_current_color.setEnabled(is_enabled)
        if hasattr(self, "btn_focus_other_color"):
            self.btn_focus_other_color.setEnabled(is_enabled)

    def _on_pdf_night_mode_toggled(self, checked: bool):
        """根据 PDF 夜间模式开关启用/禁用蒙版参数控件。"""
        enabled = bool(checked)
        if hasattr(self, "dspin_pdf_opacity"):
            self.dspin_pdf_opacity.setEnabled(enabled)
        if hasattr(self, "btn_pdf_night_color"):
            self.btn_pdf_night_color.setEnabled(enabled)

    def _on_reader_night_mode_toggled(self, checked: bool):
        """统一夜间模式开关：启用/禁用 PDF 蒙版参数 和 EPUB 排版参数。"""
        enabled = bool(checked)
        if hasattr(self, "dspin_pdf_opacity"):
            self.dspin_pdf_opacity.setEnabled(enabled)
        if hasattr(self, "btn_pdf_night_color"):
            self.btn_pdf_night_color.setEnabled(enabled)
        # EPUB 排版参数始终可调（不依赖夜间模式），无需联动

    def _is_autosave_enabled(self) -> bool:
        if hasattr(self, "cb_settings_autosave"):
            return bool(self.cb_settings_autosave.isChecked())
        return str(getattr(self.style_settings, "settings_save_mode", "manual") or "manual").strip().lower() == "autosave"

    def _update_save_controls_visibility(self):
        if hasattr(self, "save_controls_container"):
            self.save_controls_container.setVisible(not self._is_autosave_enabled())

    def _on_settings_autosave_toggled(self, _checked: bool):
        if getattr(self, "_is_initializing", False):
            self._update_save_controls_visibility()
            return
        QTimer.singleShot(0, self._update_save_controls_visibility)
        if self._is_autosave_enabled():
            self._schedule_autosave()

    def set_view_mode(self, mode):
        is_cont = (mode == "continuous")
        self.check_continuous.setChecked(is_cont)
        self.check_discrete.setChecked(not is_cont)

    def _set_view_subsettings_open(self, mode: str, open_state: bool):
        is_open = bool(open_state)
        if mode == "continuous":
            if hasattr(self, "panel_continuous_settings"):
                self.panel_continuous_settings.setVisible(is_open)
            if hasattr(self, "btn_continuous_settings_toggle"):
                self.btn_continuous_settings_toggle.blockSignals(True)
                self.btn_continuous_settings_toggle.setChecked(is_open)
                self.btn_continuous_settings_toggle.setText("收起连续模式设置" if is_open else "展开连续模式设置")
                self.btn_continuous_settings_toggle.blockSignals(False)
            return

        if mode == "discrete":
            if hasattr(self, "panel_discrete_settings"):
                self.panel_discrete_settings.setVisible(is_open)
            if hasattr(self, "btn_discrete_settings_toggle"):
                self.btn_discrete_settings_toggle.blockSignals(True)
                self.btn_discrete_settings_toggle.setChecked(is_open)
                self.btn_discrete_settings_toggle.setText("收起离散模式设置" if is_open else "展开离散模式设置")
                self.btn_discrete_settings_toggle.blockSignals(False)

    def _persist_settings(self, accept: bool = False):
        # 1. Save OCR
        ocr_mode = "gpu" if (self.rb_gpu.isEnabled() and self.rb_gpu.isChecked()) else "cpu"
        ocr_quality = "balanced"
        if self.rb_speed.isChecked(): ocr_quality = "speed"
        elif self.rb_accuracy.isChecked(): ocr_quality = "accuracy"
        
        rag_enabled = bool(self.cb_rag_enabled.isChecked())
        vector_store_dir = str(self.edit_vector_store_dir.text() or "").strip()
        if rag_enabled:
            ok, message = self._validate_vector_store_dir()
            if not ok:
                if accept:
                    QMessageBox.warning(self, "向量目录不可用", f"{message}\n\n请修正后再保存。")
                return
            else:
                vector_store_dir = str(self.edit_vector_store_dir.text() or "").strip()

        new_ocr = OcrSettings(
            mode=ocr_mode,
            quality=ocr_quality,
        )
        self.repository.save_ocr_settings(new_ocr, save_immediately=False)
        self.ocr_settings = new_ocr

        # 1.5 Save LLM
        selected_model = (self.combo_byok_model.currentText() or "").strip()
        differential_models = self._collect_differential_models(cleanup_invalid=False)
        differential_enabled = bool(self.cb_differential_enabled.isChecked()) and bool(differential_models)
        first_differential = differential_models[0] if differential_models else {}
        latest_llm_settings = self.repository.get_llm_settings()
        tool_capability_mode = normalize_tool_capability_mode(getattr(latest_llm_settings, "tool_capability_mode", "manual"))

        new_llm = LlmSettings(
            provider="copilot",
            model=str(selected_model),
            api_key=str(self.llm_settings.api_key).strip(),
            api_base_url=str(self.edit_byok_base_url.text()).strip(),
            ollama_model=str(self.llm_settings.ollama_model).strip(),
            copilot_token=str(self.edit_byok_api_key.text()).strip(),
            byok_enabled=True,
            byok_api_key=str(self.edit_byok_api_key.text()).strip(),
            byok_base_url=str(self.edit_byok_base_url.text()).strip(),
            byok_model=str(self.combo_byok_model.currentText()).strip(),
            differential_enabled=differential_enabled,
            differential_function=str(first_differential.get("function", "chat_candidate") or "chat_candidate"),
            differential_api_key=str(first_differential.get("api_key", "") or ""),
            differential_base_url=str(first_differential.get("base_url", "") or ""),
            differential_model=str(first_differential.get("model", "") or ""),
            differential_models=differential_models,
            history_turns=int(self.spin_llm_history_turns.value()),
            context_max_chars=int(self.spin_llm_context_max_chars.value()) * 2,  # tokens → chars
            model_context_window_tokens=int(self.spin_llm_model_context_window_k.value()) * 1000,
            max_tool_loop_rounds=int(self.spin_llm_max_tool_loop_rounds.value()),
            max_request_duration_ms=int(self.spin_llm_max_request_duration_sec.value()) * 1000,
            tool_capability_mode=tool_capability_mode,
            system_prompt_explain=str(self.edit_system_prompt_explain.toPlainText() or "").strip(),
            user_prompt_explain=str(self.edit_user_prompt_explain.toPlainText() or "").strip(),
            system_prompt_toc_image=str(getattr(self.llm_settings, "system_prompt_toc_image", "") or "").strip(),
            user_prompt_toc_image=str(getattr(self.llm_settings, "user_prompt_toc_image", "") or "").strip(),
            system_prompt_toc_text=str(getattr(self.llm_settings, "system_prompt_toc_text", "") or "").strip(),
            user_prompt_toc_text=str(getattr(self.llm_settings, "user_prompt_toc_text", "") or "").strip(),
            rag_enabled=rag_enabled,
            cross_book_rag_enabled=bool(self.cb_cross_book_rag_enabled.isChecked()),
            embedding_base_url=str(self.edit_embedding_base_url.text() or "").strip(),
            embedding_api_key=str(self.edit_embedding_api_key.text() or "").strip(),
            embedding_model=str(self.edit_embedding_model.text() or "").strip(),
            vector_store_dir=vector_store_dir,
            embedding_top_k=int(self.spin_embedding_top_k.value()),
            embedding_chunk_size=int(self.spin_embedding_chunk_size.value()),
            embedding_chunk_overlap=int(self.spin_embedding_chunk_overlap.value()),
        )
        self.repository.save_llm_settings(new_llm, save_immediately=False)
        self.llm_settings = new_llm

        # 2. Save Style
        idx = self.combo_preset.currentIndex()
        preset_key = self.theme_presets[idx][0]
        
        p_color = self.btn_primary.color_hex
        s_color = self.btn_secondary.color_hex
        p_color = ThemeEngine.sanitize_user_color(p_color, "#4f86f7")
        s_color = ThemeEngine.sanitize_user_color(s_color, "#2b2d31")

        # Determine background and text based on preset to ensure consistency
        text_color = "#e5e7eb"
        bg_color = "#181a1d" # Default fallback
        
        if preset_key != "custom":
            if preset_key == "default" or preset_key == "deep_space":
                p = ThemePresets.DEEP_SPACE
            elif preset_key == "zen":
                p = ThemePresets.ZEN_GARDEN
            elif preset_key == "ember":
                p = ThemePresets.EMBER_DUSK
            elif preset_key == "cyber":
                p = ThemePresets.CYBER_VOID
            else:
                p = ThemePresets.DEEP_SPACE

            bg_color = p.bg_secondary
            text_color = p.text_primary
        else:
            bg_color = ThemeEngine.derive_custom_background_color(p_color, s_color)
            text_color = ThemeEngine.pick_contrast_text(bg_color, self.style_settings.text_color)

        old_language = normalize_language(getattr(self.style_settings, "application_language", "zh"))
        new_language = normalize_language(
            self.combo_application_language.currentData()
            if hasattr(self, "combo_application_language")
            else old_language
        )
        
        new_style = StyleSettings(
            theme_preset=preset_key,
            primary_color=p_color,
            secondary_color=s_color,
            background_color=bg_color,
            text_color=text_color,
            settings_save_mode=("autosave" if self._is_autosave_enabled() else "manual"),
            application_language=new_language,
            shortcuts=self._collect_shortcuts(),
            view_page_spacing=self.spin_page_spacing.value(),
            view_mode="continuous" if self.check_continuous.isChecked() else "discrete",
            page_number_standard="physical",
            # New fields validation in save
            view_discrete_auto_flip_h=self.cb_discrete_h_flip.isChecked(),
            view_discrete_auto_flip_v=self.cb_discrete_v_flip.isChecked(),
            view_discrete_page_extend=self.cb_discrete_page_extend.isChecked(),
            view_discrete_page_extend_px=self.spin_discrete_page_extend_px.value(),
            hide_expand_button_in_immersive=not self.cb_sidebar_callable_in_immersive.isChecked(),
            immersive_auto_hide_cursor=bool(self.cb_immersive_auto_hide_cursor.isChecked()),
            auto_select_sentence_punct=self.cb_auto_select_sentence_punct.isChecked(),
            allow_wheel_adjust_parameters=bool(self.cb_allow_wheel_adjust_parameters.isChecked()),
            focus_line_k_ms=int(self.spin_focus_k.value()),
            focus_line_cwnd_initial=float(self.spin_focus_cwnd_init.value()),
            focus_line_cwnd_min=float(self.spin_focus_cwnd_min.value()),
            focus_line_cwnd_max=float(self.spin_focus_cwnd_max.value()),
            focus_line_speed_boost=float(self.spin_focus_speed_boost.value()),
            focus_line_shrink_ramp_ms=int(self.spin_focus_shrink_ramp.value()),
            focus_line_logistic_a=float(self.spin_focus_logistic_a.value()),
            focus_line_shrink_min_speed=float(self.spin_focus_shrink_min_speed.value()),
            focus_line_shrink_max_speed=float(self.spin_focus_shrink_max_speed.value()),
            focus_line_threshold_p=int(self.spin_focus_threshold_p.value()),
            focus_line_cs_decay_ms=int(self.spin_focus_cs_decay.value()),
            focus_line_shrink_delay_ms=int(self.spin_focus_shrink_delay.value()),
            focus_line_custom_colors_enabled=bool(self.cb_focus_custom_colors.isChecked()),
            focus_line_current_line_color=str(self.btn_focus_current_color.color_hex),
            focus_line_other_line_color=str(self.btn_focus_other_color.color_hex),
            focus_line_non_current_max_lines=int(getattr(self.style_settings, "focus_line_non_current_max_lines", 3)),
            focus_line_scroll_ahead_lines=int(getattr(self.style_settings, "focus_line_scroll_ahead_lines", 3)),
            focus_line_algorithm=str(
                self.combo_focus_line_algorithm.currentData()
                or self.combo_focus_line_algorithm.currentText()
                or "extend_hold"
            ).strip(),

            # 阅读区夜间模式（统一开关）
            reader_night_mode_enabled=bool(self.cb_reader_night_mode.isChecked()),

            # PDF 阅读区设置
            pdf_night_mode_opacity=float(self.dspin_pdf_opacity.value()),
            pdf_night_mode_color=str(self.btn_pdf_night_color.color_hex),

            # EPUB 阅读区设置
            epub_line_height=float(self.dspin_epub_line_height.value()),
            epub_letter_spacing=float(self.dspin_epub_letter_spacing.value()),
            epub_font_size=int(self.spin_epub_font_size.value()),

            # Preserve existing fields
            auto_sync_enabled=bool(getattr(self.style_settings, "auto_sync_enabled", False)),
            sort_by=getattr(self.style_settings, "sort_by", "filename"),
            sort_asc=getattr(self.style_settings, "sort_asc", True),
            active_book_limit=getattr(self.style_settings, "active_book_limit", 3),
            dashboard_total_slots=getattr(self.style_settings, "dashboard_total_slots", 6),
            quick_access_slots=getattr(self.style_settings, "quick_access_slots", ["", "", ""])
        )
        self.repository.save_style_settings(new_style, save_immediately=False)
        self.style_settings = new_style
        self.theme_changed_on_save = self._build_theme_signature(new_style) != self._initial_theme_signature
        self.language_changed_on_save = new_language != old_language

        # 仅在确实有变更时才标记同步脏数据（各 save_* 方法内部已做比较，此处仅做汇总批量保存）
        any_changed = (
            new_ocr != self.ocr_settings_initial
            or new_llm != self.llm_settings_initial
            or new_style != self.style_settings_initial
        )
        if any_changed:
            self.repository.register_settings_pending_change(
                ["settings.ocr", "settings.llm", "settings.style"],
                save_immediately=False,
            )
        self.repository.save()

        if self.language_changed_on_save and not accept:
            set_app_language(new_language, self.repository)

        # 通知外部监听者：样式设置已持久化（用于实时刷新阅读区样式）
        self.styleSettingsPersisted.emit()

        if accept:
            self.accept()

    def save_settings(self):
        self._saved_with_accept = True
        self._autosave_timer.stop()
        app_instance = getattr(self, "app", None)
        if app_instance is None:
            app_instance = getattr(self.parent(), "app", None)
        if app_instance is not None:
            app_instance.setProperty("slicead.theme.apply.start_ns", int(time.perf_counter_ns()))
        self._persist_settings(accept=True)
        if getattr(self, "language_changed_on_save", False):
            new_language = normalize_language(getattr(self.style_settings, "application_language", "zh"))
            if app_instance is not None and hasattr(app_instance, "apply_language"):
                app_instance.apply_language(new_language)
            else:
                set_app_language(new_language, self.repository)

    def _schedule_autosave(self, *args, **kwargs):
        if getattr(self, "_is_initializing", False):
            return
        if not self._is_autosave_enabled():
            return
        try:
            self._autosave_timer.start()
        except Exception:
            pass

    def _connect_autosave_signals(self):
        # 确保快捷键录制也可触发持久化
        if hasattr(self, "recorder_buttons"):
            for btn in self.recorder_buttons.values():
                try:
                    btn.keyRecorded.connect(self._schedule_autosave)
                except Exception:
                    pass

    def closeEvent(self, event):
        self._stop_llm_fetch_thread()
        if hasattr(self, "_vector_hint_timer"):
            self._vector_hint_timer.stop()
        placeholders_removed = self._cleanup_invalid_differential_placeholders()
        if self._is_autosave_enabled() and not self._saved_with_accept:
            self._autosave_timer.stop()
            self._persist_settings(accept=False)
        elif self._saved_with_accept and placeholders_removed:
            self._persist_settings(accept=False)
        event.accept()

    def _collect_shortcuts(self):
        """从 UI 收集快捷键配置。"""
        default_shortcuts = StyleSettings().shortcuts
        result = {}

        if not hasattr(self, "recorder_buttons"):
            return getattr(self.style_settings, "shortcuts", default_shortcuts) or default_shortcuts

        for key, btn in self.recorder_buttons.items():
            val = btn.key_sequence_str
            if val:
                result[key] = [val]
            else:
                result[key] = []
        
        # 补齐
        for k, v in default_shortcuts.items():
            if k not in result:
                result[k] = v
                
        return result
