from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPalette, QPen, QPolygonF
from PySide6.QtWidgets import QApplication, QComboBox, QStyle, QStyleOptionComboBox


class ForcedArrowComboBox(QComboBox):
    """ComboBox that force-renders a visible arrow area after the default paint."""

    _FALLBACK_DROP_BG = "#2b2d31"
    _FALLBACK_DROP_HOVER = "#343842"
    _FALLBACK_DROP_PRESSED = "#23272f"
    _FALLBACK_BORDER = "#3c414f"
    _ARROW_RADIUS = 4.0
    _NO_ARROW_BORDER_PROPERTY = "slicead.no_arrow_border"

    def paintEvent(self, event):
        super().paintEvent(event)

        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        arrow_rect = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox,
            option,
            QStyle.SubControl.SC_ComboBoxArrow,
            self,
        )

        if not arrow_rect.isValid():
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        left = float(arrow_rect.left())
        top = float(arrow_rect.top())
        width = float(arrow_rect.width())
        height = float(arrow_rect.height())
        radius = min(self._ARROW_RADIUS, width / 2.0, height / 2.0)

        bg_path = QPainterPath()
        bg_path.moveTo(left, top)
        bg_path.lineTo(left + width - radius, top)
        bg_path.quadTo(left + width, top, left + width, top + radius)
        bg_path.lineTo(left + width, top + height - radius)
        bg_path.quadTo(
            left + width,
            top + height,
            left + width - radius,
            top + height,
        )
        bg_path.lineTo(left, top + height)
        bg_path.closeSubpath()

        painter.fillPath(bg_path, self._resolve_drop_bg_color(option))
        if not bool(self.property(self._NO_ARROW_BORDER_PROPERTY)):
            painter.setPen(QPen(self._resolve_border_color(), 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(bg_path)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(Qt.GlobalColor.white)
        self._draw_arrow_icon(painter, arrow_rect, option)

    def _resolve_drop_bg_color(self, option) -> QColor:
        state = getattr(option, "state", QStyle.StateFlag.State_None)
        is_expanded = bool(state & QStyle.StateFlag.State_On)
        is_hovered = bool(state & QStyle.StateFlag.State_MouseOver)

        try:
            from slicead.ui.styles.theme_manager import ThemeEngine

            if is_expanded:
                return QColor(ThemeEngine.get_runtime_combobox_drop_pressed_color(self))
            if is_hovered:
                return QColor(ThemeEngine.get_runtime_combobox_drop_hover_color(self))
            return QColor(ThemeEngine.get_runtime_combobox_drop_bg_color(self))
        except Exception:
            pass

        if is_expanded:
            return QColor(self._FALLBACK_DROP_PRESSED)
        if is_hovered:
            return QColor(self._FALLBACK_DROP_HOVER)
        return QColor(self._FALLBACK_DROP_BG)

    def _draw_arrow_icon(self, painter, arrow_rect, option):
        state = getattr(option, "state", QStyle.StateFlag.State_None)
        is_expanded = bool(state & QStyle.StateFlag.State_On)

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

        painter.drawPolygon(QPolygonF(points))

    def _resolve_border_color(self) -> QColor:
        mid = self.palette().color(QPalette.ColorRole.Mid)
        if mid.isValid() and mid.alpha() > 0:
            return mid

        return QColor(self._FALLBACK_BORDER)
