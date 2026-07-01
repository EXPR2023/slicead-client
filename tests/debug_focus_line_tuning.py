from __future__ import annotations

import json
import sys
from collections import deque
from dataclasses import dataclass

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPainter, QColor, QPen
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)


@dataclass
class FocusLineState:
    tick_ms: int = 30
    k_ms: int = 320
    cwnd_initial: float = 2.0
    cwnd_min: float = 1.0
    cwnd_max: float = 90.0
    speed_boost: float = 1.6
    boost_active: bool = False

    threshold_p: int = 20
    phase: int = 1
    v: float = 2.0
    phase2_linear: bool = False
    phase2_catchup: bool = False
    cs: int = 0
    cs_decay_ms: int = 2000
    cs_decay_elapsed_ms: int = 0

    shrink_ramp_ms: int = 500
    shrink_logistic_a: float = 8.0
    shrink_min_speed: float = 1.0
    shrink_max_speed: float = 80.0
    shrink_delay_ms: int = 5000
    shrink_delay_elapsed_ms: int = 0
    shrink_pending: bool = False

    hold_active: bool = False
    hold_ms: int = 0
    cwnd: float = 2.0
    length: float = 0.0
    shrink_active: bool = False
    shrink_speed: float = 1.0
    shrink_elapsed_ms: int = 0


class PlotWidget(QWidget):
    def __init__(self, history_len: int = 240, parent: QWidget | None = None):
        super().__init__(parent)
        self.history_len = history_len
        self.series_cwnd = deque(maxlen=history_len)
        self.series_v = deque(maxlen=history_len)
        self.series_shrink = deque(maxlen=history_len)
        self.series_len = deque(maxlen=history_len)
        self.series_hold = deque(maxlen=history_len)
        self.setMinimumHeight(260)

    def append(
        self,
        cwnd: float,
        v_speed: float,
        shrink_speed: float,
        length: float,
        holding: bool,
    ) -> None:
        self.series_cwnd.append(cwnd)
        self.series_v.append(v_speed)
        self.series_shrink.append(shrink_speed)
        self.series_len.append(length)
        self.series_hold.append(1.0 if holding else 0.0)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        w = max(1, self.width())
        h = max(1, self.height())

        painter.fillRect(0, 0, w, h, QColor(24, 26, 29))
        painter.setPen(QPen(QColor(60, 67, 80), 1))
        painter.drawRect(0, 0, w - 1, h - 1)

        axis_color = QColor(190, 200, 214)
        painter.setPen(QPen(axis_color, 1))
        painter.drawText(8, 16, "Y: cwnd/shrink")
        painter.drawText(w // 2 + 8, 16, "Y: length")

        if len(self.series_cwnd) < 2:
            painter.end()
            return

        left_w = max(1, w // 2 - 12)
        right_w = max(1, w - left_w - 18)
        top_y0 = 22
        plot_h = max(1, h - top_y0 - 10)
        left_x0 = 6
        right_x0 = left_x0 + left_w + 12

        min_cwnd = min(min(self.series_cwnd), min(self.series_shrink), min(self.series_v), -5.0)
        max_cwnd = max(max(self.series_cwnd), max(self.series_shrink), max(self.series_v), 5.0)
        min_len = min(min(self.series_len), -10.0)
        max_len = max(max(self.series_len), 10.0)

        def _scale(val: float, lo: float, hi: float, h_px: int, y0: int) -> int:
            span = max(1e-6, hi - lo)
            return int(y0 + h_px - ((val - lo) / span) * h_px)

        def y_left(val: float) -> int:
            return _scale(val, min_cwnd, max_cwnd, plot_h, top_y0)

        def y_right(val: float) -> int:
            return _scale(val, min_len, max_len, plot_h, top_y0)

        # zero lines
        painter.setPen(QPen(QColor(120, 130, 145), 1))
        z_left = y_left(0.0)
        z_right = y_right(0.0)
        painter.drawLine(left_x0, z_left, left_x0 + left_w, z_left)
        painter.drawLine(right_x0, z_right, right_x0 + right_w, z_right)
        painter.drawText(left_x0 + 2, z_left - 2, "0")
        painter.drawText(right_x0 + 2, z_right - 2, "0")

        step = max(1, int(left_w / (self.history_len - 1)))
        x = left_x0

        painter.setPen(QPen(QColor(99, 179, 237), 2))
        prev_y = y_left(self.series_cwnd[0])
        for v in list(self.series_cwnd)[1:]:
            x2 = x + step
            painter.drawLine(x, prev_y, x2, y_left(v))
            x = x2
            prev_y = y_left(v)

        x = left_x0
        painter.setPen(QPen(QColor(34, 211, 238), 2))
        prev_y = y_left(self.series_v[0])
        for v in list(self.series_v)[1:]:
            x2 = x + step
            painter.drawLine(x, prev_y, x2, y_left(v))
            x = x2
            prev_y = y_left(v)

        x = left_x0
        painter.setPen(QPen(QColor(244, 114, 182), 2))
        prev_y = y_left(self.series_shrink[0])
        for v in list(self.series_shrink)[1:]:
            x2 = x + step
            painter.drawLine(x, prev_y, x2, y_left(v))
            x = x2
            prev_y = y_left(v)

        x = right_x0
        painter.setPen(QPen(QColor(245, 158, 11), 2))
        prev_y = y_right(self.series_len[0])
        for v in list(self.series_len)[1:]:
            x2 = x + step
            painter.drawLine(x, prev_y, x2, y_right(v))
            x = x2
            prev_y = y_right(v)

        painter.end()


class FocusLineSimulator(QWidget):
    def __init__(self):
        super().__init__()
        self.state = FocusLineState()
        self.state.cwnd = self.state.cwnd_initial
        self.state.v = float(self.state.cwnd)
        self.tick_ms = self.state.tick_ms
        self.setFocusPolicy(Qt.StrongFocus)

        self.plot = PlotWidget()
        self.label = QLabel()
        self.label.setStyleSheet("color: #ffffff; background: #111318; padding: 6px; border: 1px solid #2b313a;")
        self.label.setWordWrap(True)

        self.cwnd_label = QLabel()
        self.cwnd_label.setStyleSheet("color: #93c5fd; font-weight: 700;")

        self.phase_label = QLabel()
        self.phase_label.setStyleSheet("color: #fbbf24; font-weight: 700;")

        self.btn_hold = QPushButton("Hold")
        self.btn_hold.setToolTip("按住状态：模拟聚焦线持续延展")
        self.btn_hold.setCheckable(True)
        self.btn_hold.pressed.connect(lambda: self._set_hold(True))
        self.btn_hold.released.connect(lambda: self._set_hold(False))

        self.btn_reset = QPushButton("Reset")
        self.btn_reset.setToolTip("重置所有状态变量到初始值")
        self.btn_reset.clicked.connect(self._reset_state)

        self.btn_export = QPushButton("Export")
        self.btn_export.setToolTip("导出调试信息 (JSON)")
        self.btn_export.clicked.connect(self._export_debug_info)

        self.chk_boost = QCheckBox("Boost")
        self.chk_boost.setToolTip("模拟上方无字符时的加速倍率")
        self.chk_boost.toggled.connect(self._toggle_boost)

        self.k_spin = QSpinBox()
        self.k_spin.setToolTip("阈值 k：按住/松开计时达到该值触发 ACK 或衰减")
        self.k_spin.setRange(80, 2000)
        self.k_spin.setValue(self.state.k_ms)
        self.k_spin.valueChanged.connect(self._update_k)

        self.tick_spin = QSpinBox()
        self.tick_spin.setToolTip("模拟步长：每次 tick 的时间间隔")
        self.tick_spin.setRange(10, 100)
        self.tick_spin.setValue(self.state.tick_ms)
        self.tick_spin.valueChanged.connect(self._update_tick)

        self.cwnd_init_spin = QDoubleSpinBox()
        self.cwnd_init_spin.setToolTip("初始延展量：进入按住状态时的起始 cwnd")
        self.cwnd_init_spin.setRange(0.5, 80.0)
        self.cwnd_init_spin.setSingleStep(0.5)
        self.cwnd_init_spin.setValue(self.state.cwnd_initial)
        self.cwnd_init_spin.valueChanged.connect(self._update_cwnd_init)

        self.cwnd_min_spin = QDoubleSpinBox()
        self.cwnd_min_spin.setToolTip("最小延展量：cwnd 下限")
        self.cwnd_min_spin.setRange(-10.0, 20.0)
        self.cwnd_min_spin.setSingleStep(0.5)
        self.cwnd_min_spin.setValue(self.state.cwnd_min)
        self.cwnd_min_spin.valueChanged.connect(self._update_cwnd_min)

        self.cwnd_max_spin = QDoubleSpinBox()
        self.cwnd_max_spin.setToolTip("最大延展量：cwnd 上限")
        self.cwnd_max_spin.setRange(2.0, 200.0)
        self.cwnd_max_spin.setSingleStep(1.0)
        self.cwnd_max_spin.setValue(self.state.cwnd_max)
        self.cwnd_max_spin.valueChanged.connect(self._update_cwnd_max)

        self.boost_spin = QDoubleSpinBox()
        self.boost_spin.setToolTip("加速倍率：上方无字符时对延展量的放大")
        self.boost_spin.setRange(1.0, 3.5)
        self.boost_spin.setSingleStep(0.1)
        self.boost_spin.setValue(self.state.speed_boost)
        self.boost_spin.valueChanged.connect(self._update_boost)

        self.shrink_ramp_spin = QSpinBox()
        self.shrink_ramp_spin.setToolTip("回缩缓变时长 (CapLogistic)")
        self.shrink_ramp_spin.setRange(200, 3000)
        self.shrink_ramp_spin.setValue(self.state.shrink_ramp_ms)
        self.shrink_ramp_spin.valueChanged.connect(self._update_shrink_ramp)

        self.shrink_logistic_spin = QDoubleSpinBox()
        self.shrink_logistic_spin.setToolTip("CapLogistic 斜率参数 a")
        self.shrink_logistic_spin.setRange(2.0, 16.0)
        self.shrink_logistic_spin.setSingleStep(0.5)
        self.shrink_logistic_spin.setValue(self.state.shrink_logistic_a)
        self.shrink_logistic_spin.valueChanged.connect(self._update_shrink_logistic)

        self.shrink_min_speed_spin = QDoubleSpinBox()
        self.shrink_min_speed_spin.setToolTip("回缩最小速度 (绝对值)")
        self.shrink_min_speed_spin.setRange(0.5, 40.0)
        self.shrink_min_speed_spin.setSingleStep(0.5)
        self.shrink_min_speed_spin.setValue(self.state.shrink_min_speed)
        self.shrink_min_speed_spin.valueChanged.connect(self._update_shrink_min_speed)

        self.shrink_max_speed_spin = QDoubleSpinBox()
        self.shrink_max_speed_spin.setToolTip("回缩最大速度 (绝对值)")
        self.shrink_max_speed_spin.setRange(1.0, 80.0)
        self.shrink_max_speed_spin.setSingleStep(1.0)
        self.shrink_max_speed_spin.setValue(self.state.shrink_max_speed)
        self.shrink_max_speed_spin.valueChanged.connect(self._update_shrink_max_speed)

        self.threshold_p_spin = QSpinBox()
        self.threshold_p_spin.setToolTip("P 阈值：进入阶段二的门槛")
        self.threshold_p_spin.setRange(5, 200)
        self.threshold_p_spin.setValue(self.state.threshold_p)
        self.threshold_p_spin.valueChanged.connect(self._update_threshold_p)

        self.cs_decay_spin = QSpinBox()
        self.cs_decay_spin.setToolTip("阶段二衰减计时 (ms)")
        self.cs_decay_spin.setRange(500, 5000)
        self.cs_decay_spin.setValue(self.state.cs_decay_ms)
        self.cs_decay_spin.valueChanged.connect(self._update_cs_decay)

        self.shrink_delay_spin = QSpinBox()
        self.shrink_delay_spin.setToolTip("松开后回缩延迟 (ms)")
        self.shrink_delay_spin.setRange(500, 15000)
        self.shrink_delay_spin.setValue(self.state.shrink_delay_ms)
        self.shrink_delay_spin.valueChanged.connect(self._update_shrink_delay)

        controls = QHBoxLayout()
        controls.addWidget(self.cwnd_label)
        controls.addSpacing(8)
        controls.addWidget(self.phase_label)
        controls.addSpacing(12)
        controls.addWidget(self.btn_hold)
        controls.addWidget(self.btn_reset)
        controls.addWidget(self.btn_export)
        controls.addWidget(self.chk_boost)

        form = QFormLayout()
        form.addRow("tick_ms", self.tick_spin)
        form.addRow("k_ms", self.k_spin)
        form.addRow("cwnd_init", self.cwnd_init_spin)
        form.addRow("cwnd_min", self.cwnd_min_spin)
        form.addRow("cwnd_max", self.cwnd_max_spin)
        form.addRow("speed_boost", self.boost_spin)
        form.addRow("threshold_p", self.threshold_p_spin)
        form.addRow("phase2_decay_ms", self.cs_decay_spin)
        form.addRow("shrink_ramp_ms", self.shrink_ramp_spin)
        form.addRow("shrink_logistic_a", self.shrink_logistic_spin)
        form.addRow("shrink_min_speed", self.shrink_min_speed_spin)
        form.addRow("shrink_max_speed", self.shrink_max_speed_spin)
        form.addRow("shrink_delay_ms", self.shrink_delay_spin)

        layout = QVBoxLayout(self)
        layout.addLayout(controls)
        layout.addLayout(form)
        layout.addWidget(self.plot, 1)
        layout.addWidget(self.label)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(self.tick_ms)

        self._refresh_label()

    def _update_k(self, v: int) -> None:
        self.state.k_ms = int(v)

    def _update_tick(self, v: int) -> None:
        self.state.tick_ms = int(v)
        self.tick_ms = self.state.tick_ms
        self.timer.setInterval(self.tick_ms)

    def _update_cwnd_init(self, v: float) -> None:
        self.state.cwnd_initial = float(v)
        if not self.state.hold_active:
            self.state.cwnd = self.state.cwnd_initial
            self.state.v = float(self.state.cwnd)

    def _update_cwnd_min(self, v: float) -> None:
        self.state.cwnd_min = float(v)
        if self.state.cwnd_min > self.state.cwnd_max:
            self.state.cwnd_max = self.state.cwnd_min
            self.cwnd_max_spin.setValue(self.state.cwnd_max)

    def _update_cwnd_max(self, v: float) -> None:
        self.state.cwnd_max = float(v)
        if self.state.cwnd_max < self.state.cwnd_min:
            self.state.cwnd_min = self.state.cwnd_max
            self.cwnd_min_spin.setValue(self.state.cwnd_min)

    def _update_boost(self, v: float) -> None:
        self.state.speed_boost = float(v)

    def _update_shrink_ramp(self, v: int) -> None:
        self.state.shrink_ramp_ms = int(v)

    def _update_shrink_logistic(self, v: float) -> None:
        self.state.shrink_logistic_a = float(v)

    def _update_shrink_min_speed(self, v: float) -> None:
        self.state.shrink_min_speed = float(v)

    def _update_shrink_max_speed(self, v: float) -> None:
        self.state.shrink_max_speed = float(v)

    def _update_threshold_p(self, v: int) -> None:
        self.state.threshold_p = int(v)

    def _update_cs_decay(self, v: int) -> None:
        self.state.cs_decay_ms = int(v)

    def _update_shrink_delay(self, v: int) -> None:
        self.state.shrink_delay_ms = int(v)

    def _toggle_boost(self, checked: bool) -> None:
        self.state.boost_active = bool(checked)

    def _set_hold(self, pressed: bool) -> None:
        if pressed:
            if self.state.hold_active:
                return
            self.state.hold_active = True
            self.state.hold_ms = 0
            self.state.shrink_active = False
            self.state.shrink_speed = 0.0
            self.state.shrink_elapsed_ms = 0
            self.state.shrink_pending = False
            self.state.shrink_delay_elapsed_ms = 0
            if not self.btn_hold.isChecked():
                self.btn_hold.setChecked(True)
        else:
            if not self.state.hold_active:
                return
            self.state.hold_active = False
            self.state.shrink_elapsed_ms = 0
            self.state.shrink_delay_elapsed_ms = 0
            self.state.shrink_pending = True
            if self.state.phase == 1:
                if self.state.cwnd > self.state.threshold_p * 2:
                    self.state.phase = 2
                    self.state.v = self.state.cwnd / 2.0
                    self.state.cwnd = 1.0
                    self.state.phase2_catchup = True
                    self.state.phase2_linear = False
            elif self.state.phase == 2:
                can_count = (not self.state.phase2_catchup) or (self.state.cwnd >= self.state.v)
                if can_count:
                    self.state.cs += 1
                    self.state.cs_decay_elapsed_ms = 0
                    if self.state.cs >= 3:
                        self.state.cwnd = max(self.state.cwnd_min, self.state.cwnd / 2)
                        self.state.v = self.state.cwnd
                        self.state.cs = 0
                    if self.state.cwnd < self.state.threshold_p:
                        self.state.phase = 1
                        self.state.phase2_linear = False
                        self.state.phase2_catchup = False
            if self.btn_hold.isChecked():
                self.btn_hold.setChecked(False)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Space and not event.isAutoRepeat():
            self._set_hold(True)
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key_Space and not event.isAutoRepeat():
            self._set_hold(False)
            event.accept()
            return
        super().keyReleaseEvent(event)

    def _reset_state(self) -> None:
        st = self.state
        st.hold_active = False
        st.hold_ms = 0
        st.cwnd = max(st.cwnd_min, min(st.cwnd_initial, st.cwnd_max))
        st.v = float(st.cwnd)
        st.phase = 1
        st.phase2_linear = False
        st.phase2_catchup = False
        st.cs = 0
        st.cs_decay_elapsed_ms = 0
        st.length = 0.0
        st.shrink_active = False
        st.shrink_speed = 0.0
        st.shrink_elapsed_ms = 0
        st.shrink_pending = False
        st.shrink_delay_elapsed_ms = 0
        self.btn_hold.setChecked(False)

    def _tick(self) -> None:
        st = self.state
        delta = 0.0

        if st.cs > 0:
            st.cs_decay_elapsed_ms += self.tick_ms
            if st.cs_decay_elapsed_ms >= st.cs_decay_ms:
                st.cs = max(0, st.cs - 1)
                st.cs_decay_elapsed_ms = 0

        if st.hold_active:
            st.hold_ms += self.tick_ms
            if st.phase == 1:
                if st.hold_ms >= st.k_ms:
                    st.hold_ms = 0
                    st.cwnd = min(st.cwnd * 2, st.cwnd_max)
                st.v = st.cwnd
            else:
                if st.phase2_catchup:
                    if st.hold_ms >= st.k_ms:
                        st.hold_ms = 0
                        st.cwnd = min(st.cwnd * 2, st.cwnd_max)
                    if st.cwnd >= st.v:
                        st.phase2_catchup = False
                        st.phase2_linear = True
                        st.hold_ms = 0
                if st.phase2_linear:
                    if st.hold_ms >= st.k_ms:
                        st.hold_ms = 0
                        st.cwnd = min(st.cwnd + 1.0, st.cwnd_max)
                        st.v = st.cwnd
                    if st.cwnd < st.threshold_p:
                        st.phase = 1
                        st.phase2_linear = False
                        st.phase2_catchup = False

            delta = st.v * (st.speed_boost if st.boost_active else 1.0)
            st.length += delta
        else:
            if st.shrink_pending:
                st.shrink_delay_elapsed_ms += self.tick_ms
                if st.shrink_delay_elapsed_ms >= st.shrink_delay_ms:
                    st.shrink_pending = False
                    st.shrink_active = True
                    st.shrink_speed = 0.0
                    st.shrink_elapsed_ms = 0

            if st.shrink_active:
                st.shrink_elapsed_ms += self.tick_ms
                ramp = max(200, st.shrink_ramp_ms)
                progress = min(1.0, st.shrink_elapsed_ms / ramp)
                a = max(0.5, st.shrink_logistic_a)
                logistic = 1.0 / (1.0 + pow(2.718281828, -a * (progress - 0.75)))
                min_s = max(0.0, st.shrink_min_speed)
                max_s = max(min_s, st.shrink_max_speed)
                st.shrink_speed = min_s + (max_s - min_s) * logistic
                shrink_speed = st.shrink_speed

                st.length = max(0.0, st.length - shrink_speed)
                if st.length <= 0.0:
                    st.shrink_active = False

        self.plot.append(st.cwnd, st.v, st.shrink_speed, st.length, st.hold_active)
        self._refresh_label()

    def _refresh_label(self) -> None:
        st = self.state
        extend_speed = st.v * (st.speed_boost if st.boost_active else 1.0)
        self.cwnd_label.setText(
            f"cwnd: {st.cwnd:.2f} | v: {st.v:.2f} | extend: {extend_speed:.2f} | shrink: {st.shrink_speed:.2f}"
        )
        phase_name = "P1"
        if st.phase == 2:
            if st.phase2_catchup:
                phase_name = "P2-catchup"
            elif st.phase2_linear:
                phase_name = "P2-linear"
            else:
                phase_name = "P2"
        self.phase_label.setText(f"phase: {phase_name}")
        self.label.setText(
            "\n".join(
                [
                    " | ".join(
                        [
                            f"tick={st.tick_ms}ms",
                            f"k={st.k_ms}ms",
                            f"cwnd={st.cwnd:.2f}",
                            f"cwnd_init={st.cwnd_initial:.2f}",
                            f"cwnd_min={st.cwnd_min:.2f}",
                            f"cwnd_max={st.cwnd_max:.2f}",
                            f"boost={st.speed_boost:.2f}",
                        ]
                    ),
                    " | ".join(
                        [
                            f"phase={st.phase}",
                            f"v={st.v:.2f}",
                            f"cs={st.cs}",
                            f"cs_decay={st.cs_decay_ms}ms",
                            f"hold_ms={st.hold_ms}",
                            f"len={st.length:.2f}",
                            f"shrink_active={int(st.shrink_active)}",
                            f"shrink_pending={int(st.shrink_pending)}",
                        ]
                    ),
                    " | ".join(
                        [
                            f"shrink_ramp={st.shrink_ramp_ms}ms",
                            f"shrink_delay={st.shrink_delay_ms}ms",
                            f"logistic_a={st.shrink_logistic_a:.2f}",
                            f"min_speed={st.shrink_min_speed:.2f}",
                            f"max_speed={st.shrink_max_speed:.2f}",
                        ]
                    ),
                ]
            )
        )

    def _export_debug_info(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出调试信息",
            "focus_line_debug.json",
            "JSON Files (*.json)",
        )
        if not path:
            return

        st = self.state
        payload = {
            "state": {
                "tick_ms": st.tick_ms,
                "k_ms": st.k_ms,
                "cwnd_initial": st.cwnd_initial,
                "cwnd_min": st.cwnd_min,
                "cwnd_max": st.cwnd_max,
                "speed_boost": st.speed_boost,
                "threshold_p": st.threshold_p,
                "phase": st.phase,
                "v": st.v,
                "phase2_linear": st.phase2_linear,
                "phase2_catchup": st.phase2_catchup,
                "cs": st.cs,
                "cs_decay_ms": st.cs_decay_ms,
                "shrink_ramp_ms": st.shrink_ramp_ms,
                "shrink_logistic_a": st.shrink_logistic_a,
                "shrink_min_speed": st.shrink_min_speed,
                "shrink_max_speed": st.shrink_max_speed,
                "shrink_delay_ms": st.shrink_delay_ms,
                "hold_active": st.hold_active,
                "hold_ms": st.hold_ms,
                "cwnd": st.cwnd,
                "length": st.length,
                "shrink_active": st.shrink_active,
                "shrink_speed": st.shrink_speed,
                "shrink_elapsed_ms": st.shrink_elapsed_ms,
            },
            "series": {
                "cwnd": list(self.plot.series_cwnd),
                "v": list(self.plot.series_v),
                "shrink": list(self.plot.series_shrink),
                "length": list(self.plot.series_len),
                "hold": list(self.plot.series_hold),
            },
        }

        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)


def main() -> int:
    app = QApplication(sys.argv)
    w = FocusLineSimulator()
    w.setWindowTitle("Focus Line Debug (Standalone)")
    w.resize(760, 360)
    w.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
