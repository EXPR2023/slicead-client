from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QAbstractSpinBox, QComboBox, QSlider


class ComboBoxWheelBlockFilter(QObject):
    """Globally block mouse wheel value switching on QComboBox."""

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Wheel and isinstance(watched, QComboBox):
            return True
        return super().eventFilter(watched, event)


class ParameterWheelBlockFilter(QObject):
    """Block wheel-based value changes for parameter widgets when disabled."""

    def __init__(self, allow_wheel: bool = False, parent=None):
        super().__init__(parent)
        self._allow_wheel = bool(allow_wheel)

    def set_allow_wheel(self, allow_wheel: bool):
        self._allow_wheel = bool(allow_wheel)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Wheel and not self._allow_wheel:
            if isinstance(watched, (QAbstractSpinBox, QSlider)):
                return True
        return super().eventFilter(watched, event)
