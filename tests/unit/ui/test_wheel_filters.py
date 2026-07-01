from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QComboBox, QSpinBox

from slicead.ui.widgets.wheel_filters import ComboBoxWheelBlockFilter, ParameterWheelBlockFilter


def test_combobox_wheel_filter_blocks_combobox_wheel(qapp):
    combo = QComboBox()
    combo.addItems(["A", "B"])
    combo.setCurrentIndex(0)

    guard = ComboBoxWheelBlockFilter()
    app = QApplication.instance()
    assert app is not None
    app.installEventFilter(guard)
    try:
        handled = guard.eventFilter(combo, QEvent(QEvent.Type.Wheel))
        assert handled is True
        assert combo.currentIndex() == 0
    finally:
        app.removeEventFilter(guard)


def test_parameter_wheel_filter_respects_toggle(qapp):
    spin = QSpinBox()
    guard = ParameterWheelBlockFilter(allow_wheel=False)

    blocked = guard.eventFilter(spin, QEvent(QEvent.Type.Wheel))
    assert blocked is True

    guard.set_allow_wheel(True)
    allowed = guard.eventFilter(spin, QEvent(QEvent.Type.Wheel))
    assert allowed is False
