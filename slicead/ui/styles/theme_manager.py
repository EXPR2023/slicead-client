from dataclasses import dataclass
from typing import Dict

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPolygonF
from PySide6.QtWidgets import QApplication, QComboBox, QProxyStyle, QStyle, QStyleOptionComboBox


class ComboBoxArrowProxyStyle(QProxyStyle):
    """Draw text arrows for combobox without external image assets."""

    _NO_ARROW_PROPERTY = "slicead.no_arrow"

    def drawComplexControl(self, control, option, painter, widget=None):
        super().drawComplexControl(control, option, painter, widget)

        if control != QStyle.ComplexControl.CC_ComboBox:
            return
        if not isinstance(widget, QComboBox):
            return
        if not isinstance(option, QStyleOptionComboBox):
            return
        if bool(widget.property(self._NO_ARROW_PROPERTY)):
            return

        arrow_rect = self.subControlRect(
            QStyle.ComplexControl.CC_ComboBox,
            option,
            QStyle.SubControl.SC_ComboBoxArrow,
            widget,
        )
        if not arrow_rect.isValid() or arrow_rect.width() <= 0:
            return

        state = getattr(option, "state", QStyle.StateFlag.State_None)
        is_expanded = bool(state & QStyle.StateFlag.State_On)
        is_hovered = bool(state & QStyle.StateFlag.State_MouseOver)

        if is_expanded:
            drop_bg = QColor(ThemeEngine.get_runtime_combobox_drop_pressed_color(widget))
        elif is_hovered:
            drop_bg = QColor(ThemeEngine.get_runtime_combobox_drop_hover_color(widget))
        else:
            drop_bg = QColor(ThemeEngine.get_runtime_combobox_drop_bg_color(widget))

        painter.save()
        painter.fillRect(arrow_rect, drop_bg)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#ffffff"))
        self._draw_arrow_icon(painter, arrow_rect, is_expanded=is_expanded)
        painter.restore()

    def _draw_arrow_icon(self, painter, arrow_rect, *, is_expanded: bool):
        left = float(arrow_rect.left()) + float(arrow_rect.width()) * 0.22
        right = float(arrow_rect.right()) - float(arrow_rect.width()) * 0.22
        top = float(arrow_rect.top()) + float(arrow_rect.height()) * 0.34
        bottom = float(arrow_rect.bottom()) - float(arrow_rect.height()) * 0.28
        center_x = float(arrow_rect.center().x())

        if is_expanded:
            points = [
                QPointF(center_x, top),
                QPointF(left, bottom),
                QPointF(right, bottom),
            ]
        else:
            points = [
                QPointF(left, top),
                QPointF(right, top),
                QPointF(center_x, bottom),
            ]

        painter.drawPolygon(
            QPolygonF(points)
        )

@dataclass
class ThemePalette:
    name: str
    bg_primary: str      # 主背景 (窗口)
    bg_secondary: str    # 次背景 (侧边栏/面板)
    bg_tertiary: str     # 第三级背景 (输入框/组件)
    text_primary: str    # 主文字
    text_secondary: str  # 次文字 (灰色文字)
    accent: str          # 强调色 (按钮/高亮)
    accent_hover: str    # 强调色悬停
    border: str          # 边框色
    selection: str       # 选中态背景

class ThemePresets:
    DEEP_SPACE = ThemePalette(
        name="深空蓝 (默认)",
        bg_primary="#0f1115",
        bg_secondary="#181a1d",
        bg_tertiary="#2b2d31",
        text_primary="#e5e7eb",
        text_secondary="#9ca3af",
        accent="#4f86f7",
        accent_hover="#6d9bf7",
        border="#3c414f",
        selection="rgba(79, 134, 247, 0.2)"
    )

    ZEN_GARDEN = ThemePalette(
        name="禅苑绿",
        bg_primary="#1e201e",
        bg_secondary="#252825",
        bg_tertiary="#303530",
        text_primary="#e0e2e0",
        text_secondary="#8f968f",
        accent="#7fa67a",  # 抹茶绿
        accent_hover="#96bf91",
        border="#3f453f",
        selection="rgba(127, 166, 122, 0.2)"
    )

    EMBER_DUSK = ThemePalette(
        name="余烬暖",
        bg_primary="#1a1614",
        bg_secondary="#241e1c",
        bg_tertiary="#332b28",
        text_primary="#e6dcd3",
        text_secondary="#9c8e87",
        accent="#d67c5e",  # 陶土红/琥珀色
        accent_hover="#e89274",
        border="#4a3e39",
        selection="rgba(214, 124, 94, 0.2)"
    )
    
    CYBER_VOID = ThemePalette(
        name="赛博紫",
        bg_primary="#050505",
        bg_secondary="#121212",
        bg_tertiary="#222222",
        text_primary="#ffffff",
        text_secondary="#888888",
        accent="#bf5af2", # 霓虹紫
        accent_hover="#d47aff",
        border="#333333",
        selection="rgba(191, 90, 242, 0.3)"
    )

    @classmethod
    def get_all(cls) -> Dict[str, ThemePalette]:
        return {
            "default": cls.DEEP_SPACE,
            "zen": cls.ZEN_GARDEN,
            "ember": cls.EMBER_DUSK,
            "cyber": cls.CYBER_VOID
        }

class ThemeEngine:
    _ACCENT_PROPERTY_KEY = "slicead.runtime.accent"
    _COMBO_DROP_BG_PROPERTY_KEY = "slicead.runtime.combo_drop_bg"
    _COMBO_DROP_HOVER_PROPERTY_KEY = "slicead.runtime.combo_drop_hover"
    _COMBO_DROP_PRESSED_PROPERTY_KEY = "slicead.runtime.combo_drop_pressed"
    _STYLESHEET_CACHE: dict[str, str] = {}
    _PRESET_ALIASES = {
        "default": "default",
        "default_dark": "default",
        "deep_space": "default",
        "zen": "zen",
        "ember": "ember",
        "cyber": "cyber",
    }

    @staticmethod
    def apply_global_defaults(app):
        """
        [防范] 应用全局默认设置。
        强制设置 application 级别字体，即使 CSS 解析失败或未覆盖，
        也能保证 pointSize() 返回合法值而不是 -1。
        """
        from PySide6.QtGui import QFont
        font = QFont("Microsoft YaHei", 10)
        font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        # 显式使用点大小，避免 setPixelSize(-1) 触发告警
        font.setPointSize(10)
        app.setFont(font)
        ThemeEngine.install_combobox_arrow_style(app)

    @staticmethod
    def install_combobox_arrow_style(app):
        current_style = app.style()
        if isinstance(current_style, ComboBoxArrowProxyStyle):
            return
        app.setStyle(ComboBoxArrowProxyStyle(current_style))

    @staticmethod
    def set_runtime_accent_color(app, color_hex: str):
        app.setProperty(ThemeEngine._ACCENT_PROPERTY_KEY, str(color_hex or "#4f86f7"))

    @staticmethod
    def set_runtime_combobox_drop_colors(app, base_hex: str, hover_hex: str, pressed_hex: str):
        app.setProperty(ThemeEngine._COMBO_DROP_BG_PROPERTY_KEY, str(base_hex or "#2b2d31"))
        app.setProperty(ThemeEngine._COMBO_DROP_HOVER_PROPERTY_KEY, str(hover_hex or base_hex or "#343842"))
        app.setProperty(ThemeEngine._COMBO_DROP_PRESSED_PROPERTY_KEY, str(pressed_hex or base_hex or "#23272f"))

    @staticmethod
    def get_runtime_accent_color(widget=None) -> str:
        app = QApplication.instance()
        if app is None:
            return "#4f86f7"
        color = app.property(ThemeEngine._ACCENT_PROPERTY_KEY)
        if isinstance(color, str) and color.strip():
            return color
        return "#4f86f7"

    @staticmethod
    def get_runtime_combobox_drop_bg_color(widget=None) -> str:
        app = QApplication.instance()
        if app is None:
            return "#2b2d31"
        color = app.property(ThemeEngine._COMBO_DROP_BG_PROPERTY_KEY)
        if isinstance(color, str) and color.strip():
            return color
        return "#2b2d31"

    @staticmethod
    def get_runtime_combobox_drop_hover_color(widget=None) -> str:
        app = QApplication.instance()
        if app is None:
            return "#343842"
        color = app.property(ThemeEngine._COMBO_DROP_HOVER_PROPERTY_KEY)
        if isinstance(color, str) and color.strip():
            return color
        return "#343842"

    @staticmethod
    def get_runtime_combobox_drop_pressed_color(widget=None) -> str:
        app = QApplication.instance()
        if app is None:
            return "#23272f"
        color = app.property(ThemeEngine._COMBO_DROP_PRESSED_PROPERTY_KEY)
        if isinstance(color, str) and color.strip():
            return color
        return "#23272f"

    @staticmethod
    def sanitize_user_color(color: str, fallback: str) -> str:
        qcolor = QColor(str(color or "").strip())
        if not qcolor.isValid():
            qcolor = QColor(str(fallback or "#4f86f7"))
        if not qcolor.isValid():
            qcolor = QColor("#4f86f7")
        return qcolor.name(QColor.NameFormat.HexRgb)

    @staticmethod
    def _mix(color_a: QColor, color_b: QColor, ratio: float) -> QColor:
        ratio = max(0.0, min(1.0, float(ratio)))
        inv = 1.0 - ratio
        return QColor(
            int(color_a.red() * inv + color_b.red() * ratio),
            int(color_a.green() * inv + color_b.green() * ratio),
            int(color_a.blue() * inv + color_b.blue() * ratio),
            int(color_a.alpha() * inv + color_b.alpha() * ratio),
        )

    @staticmethod
    def _relative_luminance(color: QColor) -> float:
        def _channel(c: int) -> float:
            v = float(c) / 255.0
            if v <= 0.03928:
                return v / 12.92
            return ((v + 0.055) / 1.055) ** 2.4

        r = _channel(color.red())
        g = _channel(color.green())
        b = _channel(color.blue())
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    @staticmethod
    def contrast_ratio(foreground: str, background: str) -> float:
        fg = QColor(str(foreground or ""))
        bg = QColor(str(background or ""))
        if not fg.isValid() or not bg.isValid():
            return 1.0
        l1 = ThemeEngine._relative_luminance(fg)
        l2 = ThemeEngine._relative_luminance(bg)
        lighter = max(l1, l2)
        darker = min(l1, l2)
        return (lighter + 0.05) / (darker + 0.05)

    @staticmethod
    def dim_color_by_night_opacity(original_hex: str, opacity: float) -> str:
        """将颜色按蒙版透明度向灰色插值。

        opacity=0 → 原色不变；opacity=1 → 纯灰色（最暗）。
        """
        c = QColor(str(original_hex or "#e5e7eb"))
        if not c.isValid():
            c = QColor("#e5e7eb")
        opacity = max(0.0, min(float(opacity or 0.0), 1.0))
        gray = QColor(128, 128, 128)
        r = int(c.red() + (gray.red() - c.red()) * opacity)
        g = int(c.green() + (gray.green() - c.green()) * opacity)
        b = int(c.blue() + (gray.blue() - c.blue()) * opacity)
        return f"#{r:02x}{g:02x}{b:02x}"

    _NIGHT_OPACITY_PROPERTY = "slicead.runtime.night_opacity"

    @staticmethod
    def set_night_mode_opacity(opacity: float):
        """由 ViewerWindow 在设置变更时调用，缓存到 QApplication property。"""
        app = QApplication.instance()
        if app is not None:
            app.setProperty(ThemeEngine._NIGHT_OPACITY_PROPERTY, float(opacity))

    @staticmethod
    def get_night_mode_opacity() -> float:
        """读取当前夜间模式透明度，若未启用返回 0。"""
        app = QApplication.instance()
        if app is None:
            return 0.0
        val = app.property(ThemeEngine._NIGHT_OPACITY_PROPERTY)
        if val is None:
            return 0.0
        try:
            return float(val)
        except Exception:
            return 0.0

    @staticmethod
    def night_dim(original_hex: str) -> str:
        """若夜间模式开启，将颜色按透明度变暗；否则原样返回。"""
        opacity = ThemeEngine.get_night_mode_opacity()
        if opacity <= 0.0:
            return str(original_hex or "")
        return ThemeEngine.dim_color_by_night_opacity(original_hex, opacity)

    @staticmethod
    def build_night_text_overlay() -> str:
        """生成夜间模式文字色覆盖规则（用 !important 覆盖基础 QSS）。

        仅包含文字颜色规则，极轻量，可直接追加到现有 QSS 末尾。
        """
        opacity = ThemeEngine.get_night_mode_opacity()
        if opacity <= 0.0:
            return ""  # 夜间模式关闭，不需要覆盖
        tp = ThemeEngine.night_dim("#e5e7eb")
        ts = ThemeEngine.night_dim("#9ca3af")
        tw = ThemeEngine.night_dim("#ffffff")
        return f"""
        /* 夜间模式文字色覆盖 (opacity={opacity:.2f}) */
        QWidget, QFrame, QDialog, QMainWindow, QSplitter {{ color: {tp} !important; }}
        QToolTip, QMenu {{ color: {tp} !important; }}
        QMenu::item:selected {{ color: {tw} !important; }}
        QLineEdit, QTextEdit, QPlainTextEdit {{ color: {tp} !important; selection-color: {tw} !important; }}
        """

    @staticmethod
    def pick_contrast_text(background: str, preferred: str = "#e5e7eb") -> str:
        bg = QColor(str(background or "#181a1d"))
        if not bg.isValid():
            bg = QColor("#181a1d")

        preferred_hex = ThemeEngine.sanitize_user_color(preferred, "#e5e7eb")
        if ThemeEngine.contrast_ratio(preferred_hex, bg.name(QColor.NameFormat.HexRgb)) >= 4.5:
            return preferred_hex

        dark = QColor("#0f1115")
        light = QColor("#f3f4f6")
        if ThemeEngine._relative_luminance(bg) > 0.42:
            return dark.name(QColor.NameFormat.HexRgb)
        return light.name(QColor.NameFormat.HexRgb)

    @staticmethod
    def ensure_contrast(foreground: str, background: str, min_ratio: float = 4.5) -> str:
        fg = QColor(ThemeEngine.sanitize_user_color(foreground, "#e5e7eb"))
        bg = QColor(ThemeEngine.sanitize_user_color(background, "#181a1d"))

        if ThemeEngine.contrast_ratio(fg.name(QColor.NameFormat.HexRgb), bg.name(QColor.NameFormat.HexRgb)) >= min_ratio:
            return fg.name(QColor.NameFormat.HexRgb)

        toward_light = QColor("#f3f4f6")
        toward_dark = QColor("#0f1115")
        best = fg
        best_ratio = ThemeEngine.contrast_ratio(best.name(QColor.NameFormat.HexRgb), bg.name(QColor.NameFormat.HexRgb))

        for i in range(1, 13):
            step = i / 12.0
            candidate_light = ThemeEngine._mix(fg, toward_light, step)
            ratio_light = ThemeEngine.contrast_ratio(
                candidate_light.name(QColor.NameFormat.HexRgb),
                bg.name(QColor.NameFormat.HexRgb),
            )
            if ratio_light > best_ratio:
                best = candidate_light
                best_ratio = ratio_light
            if ratio_light >= min_ratio:
                return candidate_light.name(QColor.NameFormat.HexRgb)

            candidate_dark = ThemeEngine._mix(fg, toward_dark, step)
            ratio_dark = ThemeEngine.contrast_ratio(
                candidate_dark.name(QColor.NameFormat.HexRgb),
                bg.name(QColor.NameFormat.HexRgb),
            )
            if ratio_dark > best_ratio:
                best = candidate_dark
                best_ratio = ratio_dark
            if ratio_dark >= min_ratio:
                return candidate_dark.name(QColor.NameFormat.HexRgb)

        return best.name(QColor.NameFormat.HexRgb)

    @staticmethod
    def _rgba(color_hex: str, alpha: float) -> str:
        color = QColor(ThemeEngine.sanitize_user_color(color_hex, "#4f86f7"))
        alpha_255 = int(max(0.0, min(1.0, alpha)) * 255)
        return f"rgba({color.red()}, {color.green()}, {color.blue()}, {alpha_255})"

    @staticmethod
    def _adjust_toward(color_hex: str, toward_hex: str, ratio: float) -> str:
        base = QColor(ThemeEngine.sanitize_user_color(color_hex, "#4f86f7"))
        toward = QColor(ThemeEngine.sanitize_user_color(toward_hex, "#ffffff"))
        return ThemeEngine._mix(base, toward, ratio).name(QColor.NameFormat.HexRgb)

    @staticmethod
    def derive_custom_background_color(primary_color: str, secondary_color: str) -> str:
        """Derive the hidden base background from the two user-visible theme colors."""
        primary = QColor(ThemeEngine.sanitize_user_color(primary_color, "#4f86f7"))
        secondary = QColor(ThemeEngine.sanitize_user_color(secondary_color, "#2b2d31"))
        secondary_luma = ThemeEngine._relative_luminance(secondary)

        # Keep the secondary color dominant, but fold in a little accent hue so
        # generated surfaces no longer look detached from the user's main tone.
        bridge_ratio = 0.14 if secondary_luma < 0.45 else 0.08
        neutral_anchor = QColor("#0f1115" if secondary_luma < 0.45 else "#f8fafc")
        neutral_ratio = 0.16 if secondary_luma < 0.45 else 0.12

        bridge = ThemeEngine._mix(secondary, primary, bridge_ratio)
        return ThemeEngine._mix(bridge, neutral_anchor, neutral_ratio).name(QColor.NameFormat.HexRgb)

    @staticmethod
    def _derive_surface_tokens(palette: ThemePalette) -> Dict[str, str]:
        """Build stable secondary-tone layers for titlebar/card/surface areas."""
        bg_primary = ThemeEngine.sanitize_user_color(palette.bg_primary, "#0f1115")
        surface_1 = ThemeEngine.sanitize_user_color(palette.bg_secondary, "#181a1d")

        primary_luma = ThemeEngine._relative_luminance(QColor(bg_primary))
        elevate_toward = "#ffffff" if primary_luma < 0.45 else "#0f1115"

        surface_2 = ThemeEngine._adjust_toward(surface_1, elevate_toward, 0.05)
        card = ThemeEngine._adjust_toward(surface_1, elevate_toward, 0.10)
        titlebar = ThemeEngine._adjust_toward(surface_1, bg_primary, 0.18)
        card_hover = ThemeEngine._adjust_toward(card, elevate_toward, 0.06)

        return {
            "surface_1": surface_1,
            "surface_2": surface_2,
            "card": card,
            "card_hover": card_hover,
            "titlebar": titlebar,
            "titlebar_text": ThemeEngine.ensure_contrast(palette.text_primary, titlebar, 4.5),
        }

    @staticmethod
    def resolve_palette(style_settings) -> ThemePalette:
        preset_key = str(getattr(style_settings, "theme_preset", "default") or "default").strip().lower()
        preset_key = ThemeEngine._PRESET_ALIASES.get(preset_key, preset_key)

        if preset_key != "custom":
            presets = ThemePresets.get_all()
            return presets.get(preset_key, ThemePresets.DEEP_SPACE)

        primary = ThemeEngine.sanitize_user_color(getattr(style_settings, "primary_color", ""), "#4f86f7")
        secondary = ThemeEngine.sanitize_user_color(getattr(style_settings, "secondary_color", ""), "#2b2d31")
        bg_primary = ThemeEngine.derive_custom_background_color(primary, secondary)
        bg_secondary = secondary
        primary_luma = ThemeEngine._relative_luminance(QColor(bg_primary))
        elevate_toward = "#ffffff" if primary_luma < 0.45 else "#0f1115"
        bg_tertiary = ThemeEngine._adjust_toward(bg_secondary, elevate_toward, 0.08)
        border = ThemeEngine._adjust_toward(bg_tertiary, "#ffffff", 0.18)
        text_primary = ThemeEngine.ensure_contrast(
            getattr(style_settings, "text_color", "") or "#e5e7eb",
            bg_primary,
            min_ratio=4.5,
        )
        text_secondary = ThemeEngine.ensure_contrast(
            ThemeEngine._adjust_toward(text_primary, bg_primary, 0.32),
            bg_primary,
            min_ratio=3.2,
        )

        accent = ThemeEngine.ensure_contrast(primary, bg_primary, min_ratio=3.0)
        accent_hover = ThemeEngine._adjust_toward(accent, "#ffffff", 0.14)
        selection = ThemeEngine._rgba(accent, 0.24)

        return ThemePalette(
            name="Custom",
            bg_primary=bg_primary,
            bg_secondary=bg_secondary,
            bg_tertiary=bg_tertiary,
            text_primary=text_primary,
            text_secondary=text_secondary,
            accent=accent,
            accent_hover=accent_hover,
            border=border,
            selection=selection,
        )

    @staticmethod
    def _palette_signature(palette: ThemePalette) -> str:
        night_opacity = ThemeEngine.get_night_mode_opacity()
        return "|".join(
            [
                palette.name,
                palette.bg_primary,
                palette.bg_secondary,
                palette.bg_tertiary,
                palette.text_primary,
                palette.text_secondary,
                palette.accent,
                palette.accent_hover,
                palette.border,
                palette.selection,
                f"night:{night_opacity:.2f}",
            ]
        )

    @staticmethod
    def generate_stylesheet(palette: ThemePalette) -> str:
        """
        生成全覆盖的 QSS 样式表，控制所有基础控件
        """
        signature = ThemeEngine._palette_signature(palette)
        cached = ThemeEngine._STYLESHEET_CACHE.get(signature)
        if cached is not None:
            return cached

        surface_tokens = ThemeEngine._derive_surface_tokens(palette)
        surface_1 = surface_tokens["surface_1"]
        surface_2 = surface_tokens["surface_2"]
        card_surface = surface_tokens["card"]
        card_hover_surface = surface_tokens["card_hover"]
        titlebar_surface = surface_tokens["titlebar"]
        titlebar_text = surface_tokens["titlebar_text"]

        # 夜间模式文字变暗
        night_opacity = ThemeEngine.get_night_mode_opacity()
        text_primary = ThemeEngine.night_dim(palette.text_primary) if night_opacity > 0 else palette.text_primary
        text_secondary = ThemeEngine.night_dim(palette.text_secondary) if night_opacity > 0 else palette.text_secondary
        selection_text = ThemeEngine.night_dim("#ffffff") if night_opacity > 0 else "#ffffff"

        accent_pressed = ThemeEngine._adjust_toward(palette.accent, "#0f1115", 0.22)
        button_bg = ThemeEngine._adjust_toward(palette.bg_tertiary, "#ffffff", 0.03)
        button_hover = ThemeEngine._adjust_toward(button_bg, "#ffffff", 0.08)
        button_pressed = ThemeEngine._adjust_toward(button_bg, "#0f1115", 0.18)
        combo_drop_bg = surface_2
        combo_drop_hover = card_surface
        combo_drop_pressed = ThemeEngine._adjust_toward(surface_2, palette.bg_primary, 0.24)
        control_focus_ring = ThemeEngine._rgba(palette.accent, 0.45)
        list_hover = ThemeEngine._adjust_toward(palette.bg_tertiary, "#ffffff", 0.06)
        sidebar_hover = ThemeEngine._rgba(palette.accent, 0.16)
        highlight_text = ThemeEngine.pick_contrast_text(palette.accent, text_primary)

        stylesheet = f"""
        /* --- 全局基础 --- */
        /* [Fix] 强制所有 widget 拥有明确的 font-size (10pt) 防止 -1 报错 */
        QWidget, QFrame, QDialog, QMainWindow, QSplitter {{
            background-color: {palette.bg_primary};
            color: {text_primary};
            font-family: 'Segoe UI', 'Microsoft YaHei', sans-serif;
            font-size: 10pt;
            outline: none;
        }}

        /* 弹窗圆角与边框增强 */
        QDialog, QMessageBox, QInputDialog {{
            border: 1px solid {palette.border};
            border-radius: 10px;
        }}

        /* 针对特定容易出错的组件强制设置字号 */
        QComboBox, QAbstractItemView, QHeaderView, QToolTip, QProgressBar, QTabWidget, QCheckBox, QRadioButton, QGroupBox {{
            font-size: 10pt;
        }}

        /* Tab 栏边框线（仅弹窗更清晰） */
        QDialog QTabWidget::pane {{
            border: 1px solid {palette.border};
            border-radius: 6px;
        }}
        QDialog QTabBar::tab {{
            border: 1px solid {palette.border};
            border-bottom: none;
            margin-right: 2px;
        }}
        QDialog QTabBar::tab:selected {{
            border: 1px solid {palette.border};
            border-bottom: none;
        }}

        /* 修复: 指定特定容器的背景 */
        #ViewerSidebar, QScrollArea, QTreeWidget, QListWidget, QTableWidget {{
            background-color: {surface_1};
            background-image: none;
            border: none;
        }}

        #CustomTitleBar {{
            background-color: {titlebar_surface};
            background-image: none;
            border: none;
        }}

        /* 标题栏按钮 */
        #WindowControlButton, #CloseButton {{
            background-color: transparent;
            border: none;
            color: {text_secondary};
            font-size: 14px;
            border-radius: 0;
        }}
        #TitleLabel {{
            background: transparent;
            color: {titlebar_text};
        }}
        #WindowControlButton:hover {{
            background-color: {surface_2};
            color: {text_primary};
        }}
        #CloseButton:hover {{
            background-color: #e81123;
            color: white;
        }}

        /* --- 分割条美化 (Splitter) --- */
        QSplitter::handle {{
            background-color: transparent;
            image: url(none); /* 移除系统默认把手图标 */
        }}
        /* 横向分割器(左右布局)，把手是竖条 */
        /* 将线条放在把手的右缘，使视觉更靠近右侧容器 */
        QSplitter::handle:horizontal {{
            border-right: 1px solid {palette.border};
            margin-left: 0px;  margin-right: 0px; /* 贴近内容 */
            margin-top: 16px;  margin-bottom: 16px;
            width: 0px;
        }}
        /* 纵向分割器(上下布局)，把手是横条 */
        QSplitter::handle:vertical {{
            border-top: 1px solid {palette.border};
            margin-top: 2px;   margin-bottom: 2px;
            margin-left: 16px; margin-right: 16px;
        }}
        QSplitter::handle:hover {{
            border-color: {palette.accent}; /* 悬停高亮 */
        }}

        /* --- 下拉框 (QComboBox) --- */
        QComboBox {{
            background-color: transparent;
            border: 1px solid {palette.border};
            border-radius: 4px;
            padding: 4px 8px;
            color: {text_primary};
            min-height: 20px;
            font-size: 10pt;
        }}
        QComboBox:hover {{
            border: 1px solid {text_secondary};
        }}
        QComboBox:on {{
            /* 下拉打开时 */
            border-bottom-left-radius: 0;
            border-bottom-right-radius: 0;
            background-color: transparent;
        }}
        QComboBox::drop-down {{
            subcontrol-origin: padding;
            subcontrol-position: top right;
            width: 28px;
            border: none;
            border-top-right-radius: 4px;
            border-bottom-right-radius: 4px;
            background-color: {combo_drop_bg};
        }}
        QComboBox::drop-down:hover {{
            background-color: {combo_drop_hover};
        }}
        QComboBox::drop-down:on {{
            background-color: {combo_drop_pressed};
        }}
        /* 默认闭合状态：无图标 */
        QComboBox::down-arrow {{
            image: none;
            border: none;
        }}
        
        QComboBox::down-arrow:hover {{
             image: none;
        }}

        QComboBox::down-arrow:on {{
            image: none;
            border: none;
        }}
        
        QComboBox QAbstractItemView {{
            font-size: 10pt;
            background-color: {surface_1};
            border: 1px solid {palette.border};
            selection-background-color: {palette.selection};
            selection-color: {highlight_text};
            outline: none;
        }}

        QFrame#BookCard, QFrame#QuickAccessSlotFilled {{
            background-color: {card_surface};
            border-radius: 8px;
            border: 1px solid {palette.border};
        }}
        QFrame#BookCard:hover, QFrame#QuickAccessSlotFilled:hover {{
            background-color: {card_hover_surface};
            border: 1px solid {palette.accent};
        }}

        /* --- 滚动区域修复 --- */
        QScrollArea, QScrollArea > QWidget > QWidget {{
            background-color: transparent; /* 让内容透明显示底色 */
        }}
        
        /* --- 输入框与列表 --- */
        QLineEdit, QTextEdit, QPlainTextEdit {{
            background-color: {palette.bg_tertiary};
            border: 1px solid {palette.border};
            border-radius: 4px;
            padding: 4px 8px;
            color: {text_primary};
            font-size: 10pt;
            selection-background-color: {palette.accent};
            selection-color: {selection_text};
        }}
        QLineEdit:focus, QTextEdit:focus {{
            border: 1px solid {palette.accent};
        }}

        /* --- 列表与树 (QListWidget, QTreeWidget) --- */
        QListWidget, QTreeWidget, QTableWidget {{
            background-color: {surface_1};
            border: none;
            outline: none;
            font-size: 10pt;
        }}
        QListWidget::item, QTreeWidget::item {{
            padding: 4px;
            border-radius: 4px;
            color: {text_primary};
        }}
        QListWidget::item:selected, QTreeWidget::item:selected {{
            background-color: {palette.selection};
            border-left: 3px solid {palette.accent};
            color: {highlight_text};
        }}
        QListWidget::item:hover, QTreeWidget::item:hover {{
            background-color: {list_hover};
        }}

        /* --- 滚动条 (现代化 - 沉浸式) --- */
        QScrollBar:vertical {{
            border: none;
            background-color: transparent; /* 背景透明，融入容器 */
            width: 8px; /* 更细 */
            margin: 0px; 
        }}
        QScrollBar::handle:vertical {{
            background-color: {palette.bg_tertiary}; /* 滑块颜色 */
            border-radius: 4px;
            min-height: 20px;
            margin: 0px;
        }}
        QScrollBar::handle:vertical:hover {{
            background-color: {text_secondary};
        }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
            height: 0px;
        }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
            background: none;
        }}
        
        QScrollBar:horizontal {{
            border: none;
            background-color: transparent;
            height: 8px;
        }}
        QScrollBar::handle:horizontal {{
            background-color: {palette.bg_tertiary};
            border-radius: 4px;
            min-width: 20px;
        }}
        QScrollBar::handle:horizontal:hover {{
            background-color: {text_secondary};
        }}
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
            width: 0px;
        }}
        QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
            background: none;
        }}

        /* --- 菜单与工具提示 --- */
        QMenu {{
            background-color: {palette.bg_tertiary};
            border: 1px solid {palette.border};
            padding: 5px;
            font-size: 10pt;
        }}
        QMenu::item {{
            padding: 5px 20px 5px 20px;
            border-radius: 3px;
        }}
        QMenu::item:selected {{
            background-color: {palette.accent};
            color: {selection_text};
        }}
        QToolTip {{
            background-color: {palette.bg_tertiary};
            color: {text_primary};
            border: 1px solid {palette.border};
            padding: 4px;
            font-size: 10pt;
        }}

        /* --- 按钮 (通用) --- */
        QPushButton {{
            background-color: {button_bg};
            border: 1px solid {palette.border};
            border-radius: 4px;
            padding: 5px 15px;
            color: {text_primary};
            font-size: 10pt;
        }}
        QPushButton:hover {{
            background-color: {button_hover};
        }}
        QPushButton:pressed {{
            background-color: {button_pressed};
        }}
        QPushButton:checked {{
            background-color: {ThemeEngine._rgba(palette.accent, 0.22)};
            border: 1px solid {palette.accent};
        }}
        
        /* 强调色按钮 */
        QPushButton[class="accent"] {{
            background-color: {palette.accent};
            color: {highlight_text};
            border: none;
        }}
        QPushButton[class="accent"]:hover {{
            background-color: {palette.accent_hover};
        }}
        QPushButton[class="accent"]:pressed {{
            background-color: {accent_pressed};
        }}
        QPushButton[class="accent"]:checked {{
            background-color: {accent_pressed};
        }}

        QToolButton {{
            background-color: transparent;
            border: 1px solid transparent;
            border-radius: 4px;
            color: {text_secondary};
            padding: 4px 8px;
        }}
        QToolButton:hover {{
            color: {text_primary};
            background-color: {ThemeEngine._rgba(palette.accent, 0.12)};
            border: 1px solid {ThemeEngine._rgba(palette.accent, 0.28)};
        }}
        QToolButton:pressed {{
            background-color: {ThemeEngine._rgba(palette.accent, 0.2)};
            border: 1px solid {ThemeEngine._rgba(palette.accent, 0.5)};
        }}
        QToolButton:checked {{
            color: {text_primary};
            background-color: {ThemeEngine._rgba(palette.accent, 0.24)};
            border: 1px solid {ThemeEngine._rgba(palette.accent, 0.65)};
        }}

        QCheckBox::indicator, QRadioButton::indicator {{
            width: 16px;
            height: 16px;
            background-color: transparent;
            border: 2px solid {palette.border};
        }}
        QCheckBox::indicator {{
            border-radius: 3px;
        }}
        QRadioButton::indicator {{
            border-radius: 8px;
        }}
        QCheckBox::indicator:checked, QRadioButton::indicator:checked {{
            background-color: {palette.accent};
            border: 2px solid {ThemeEngine.ensure_contrast(palette.accent, palette.bg_primary, 2.0)};
        }}
        QCheckBox::indicator:checked:hover, QRadioButton::indicator:checked:hover {{
            background-color: {palette.accent_hover};
            border: 2px solid {highlight_text};
        }}

        QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QComboBox:focus {{
            border: 1px solid {palette.accent};
            selection-background-color: {palette.accent};
            selection-color: {highlight_text};
        }}
        QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus {{
            outline: 1px solid {control_focus_ring};
        }}

        QLabel[class="highlight"], .label-highlight {{
            color: {highlight_text};
            background-color: {ThemeEngine._rgba(palette.accent, 0.2)};
            border-radius: 4px;
            padding: 1px 4px;
        }}

        #SidebarContainer, #SidebarTabs, #SidebarTabBar {{
            background-color: {surface_1};
        }}
        #SidebarTabBar::tab {{
            color: {text_secondary};
        }}
        #SidebarTabBar::tab:hover {{
            color: {text_primary};
            background-color: {sidebar_hover};
        }}
        #SidebarTabBar::tab:selected {{
            color: {text_primary};
            border-bottom: 2px solid {palette.accent};
            background-color: {ThemeEngine._rgba(palette.accent, 0.12)};
        }}

        /* --- 标题栏/头部 (Header) --- */
        QHeaderView::section {{
            background-color: {palette.bg_primary};
            color: {text_secondary};
            padding: 5px;
            border: none;
            border-bottom: 1px solid {palette.border};
            font-size: 10pt;
        }}
        
        /* --- 通用工具类 (Utility Classes) --- */
        .text-secondary {{
            color: {text_secondary};
        }}
        .text-primary {{
            color: {text_primary};
        }}
        .bg-transparent {{
            background-color: transparent;
        }}
        """
        ThemeEngine._STYLESHEET_CACHE[signature] = stylesheet
        return stylesheet
