import fitz
from PySide6.QtCore import QPointF, QRectF

from slicead.ui.text_selection_overlay import TextSelectionOverlay


class _FakeScrollBar:
    def __init__(self, value: int, minimum: int, maximum: int):
        self._value = int(value)
        self._minimum = int(minimum)
        self._maximum = int(maximum)

    def value(self) -> int:
        return self._value

    def minimum(self) -> int:
        return self._minimum

    def maximum(self) -> int:
        return self._maximum

    def setValue(self, value: int):
        self._value = int(value)


class _FakeNavigator:
    def __init__(self):
        self.jumps = []

    def jump(self, page: int, point, zoom: float):
        self.jumps.append((int(page), float(zoom), float(point.x()), float(point.y())))


class _FakePdfView:
    def __init__(self, bar: _FakeScrollBar, nav: _FakeNavigator):
        self._bar = bar
        self._nav = nav

    def verticalScrollBar(self):
        return self._bar

    def pageNavigator(self):
        return self._nav

    def zoomFactor(self) -> float:
        return 1.0


class _FakeTimer:
    def __init__(self, interval_ms: int = 30):
        self._interval = int(interval_ms)

    def interval(self) -> int:
        return self._interval

    def stop(self):
        return None


def _make_overlay_for_scroll(lines, bar_value=10, bar_min=0, bar_max=200):
    overlay = TextSelectionOverlay.__new__(TextSelectionOverlay)
    overlay._focus_line_enabled = True
    overlay._focus_line_anchor = (0, 0.0, 0.0)
    overlay._focus_line_line_index = 0
    overlay._focus_line_scroll_ahead_lines = 3
    overlay._focus_line_non_current_max_lines = 3
    overlay._focus_line_auto_flip_guard_page = None
    overlay._focus_line_length = 0.0
    overlay._is_multipage_mode = lambda: False
    overlay._get_focus_line_lines = lambda _page_i: lines
    overlay._pdf_point_to_screen = lambda _page_i, _x, y: QPointF(0.0, float(y))
    overlay.height = lambda: 100
    bar = _FakeScrollBar(value=bar_value, minimum=bar_min, maximum=bar_max)
    nav = _FakeNavigator()
    overlay.pdf_view = _FakePdfView(bar, nav)
    overlay.fitz_doc = [object(), object()]
    return overlay, bar, nav


def test_non_current_line_visibility_capped_to_three():
    overlay = TextSelectionOverlay.__new__(TextSelectionOverlay)
    overlay._focus_line_non_current_max_lines = 3
    visible = overlay._get_visible_non_current_line_indices(
        lines_count=8,
        current_idx=5,
        completed_indices=[0, 1, 2, 3, 4, 5],
    )
    assert visible == [2, 3, 4]


def test_temporary_focus_mark_scrolls_to_marked_line():
    overlay = TextSelectionOverlay.__new__(TextSelectionOverlay)
    bar = _FakeScrollBar(value=100, minimum=0, maximum=500)
    nav = _FakeNavigator()
    overlay.pdf_view = _FakePdfView(bar, nav)
    overlay._temporary_focus_mark = None
    overlay.update = lambda: None
    overlay.height = lambda: 200
    overlay._pdf_to_screen_for_page = lambda _page, _rect: QRectF(10, 150, 80, 12)

    assert overlay.set_temporary_focus_mark(2, [fitz.Rect(10, 20, 80, 32)], text="target") is True
    assert overlay.focus_temporary_focus_mark_line() is True
    assert bar.value() == 186


def test_temporary_focus_mark_clears_when_page_changes():
    overlay = TextSelectionOverlay.__new__(TextSelectionOverlay)
    overlay._temporary_focus_mark = {"page_index": 2, "rects": [fitz.Rect(0, 0, 10, 10)]}
    overlay._focus_line_enabled = False
    overlay._focus_line_auto_flip_guard_page = None
    overlay._focus_line_auto_flip_ready_marker = None
    overlay._clear_selection = lambda: None
    overlay._load_page_annotations = lambda: None
    overlay.update = lambda: None

    overlay._on_page_changed(3)

    assert overlay._temporary_focus_mark is None


def test_hidden_pdf_textbox_button_is_move_handle():
    overlay = TextSelectionOverlay.__new__(TextSelectionOverlay)
    textbox = {
        "page_index": 0,
        "annot_xref": 7,
        "rect": fitz.Rect(10, 10, 110, 60),
        "hidden": True,
    }
    overlay._current_page = 0
    overlay._pdf_textbox_annotations = [textbox]
    overlay._expanded_pdf_textbox_key = None
    overlay._pdf_to_screen_for_page = lambda _page, rect: QRectF(float(rect.x0), float(rect.y0), float(rect.width), float(rect.height))

    controls = overlay._pdf_textbox_control_rects(textbox)
    center = controls["toggle_hidden"].center()

    assert overlay._get_pdf_textbox_drag_mode(textbox, center) == "move"


def test_pdf_textbox_toggle_button_release_toggles_without_reload():
    overlay = TextSelectionOverlay.__new__(TextSelectionOverlay)
    textbox = {
        "page_index": 0,
        "annot_xref": 7,
        "rect": fitz.Rect(10, 10, 110, 60),
        "hidden": True,
    }
    captured = {}

    def toggle_handler(_textbox, *, hidden=False, reload_pdf=True):
        captured["hidden"] = bool(hidden)
        captured["reload_pdf"] = bool(reload_pdf)
        return True, "ok", {"annot_xref": 7, "page_index": 0, "hidden": bool(hidden)}

    overlay._current_page = 0
    overlay._pdf_textbox_annotations = [textbox]
    overlay._active_pdf_textbox_xref = 7
    overlay._active_pdf_textbox_page = 0
    overlay._expanded_pdf_textbox_key = None
    overlay._pdf_textbox_toggle_hidden_handler = toggle_handler
    overlay._pdf_textbox_toggle_button_press = {
        "textbox": textbox,
        "key": overlay._pdf_textbox_key(textbox),
        "loc": (0, fitz.Point(40, 30)),
    }
    overlay._get_pdf_textbox_control_at_position = lambda _pos: (textbox, "toggle_hidden")
    overlay.update = lambda: None

    handled = overlay._finish_pdf_textbox_toggle_button_press(QPointF(40, 30))

    assert handled is True
    assert textbox["hidden"] is False
    assert captured == {"hidden": False, "reload_pdf": False}


def test_hidden_pdf_textbox_drag_updates_without_reload_request():
    overlay = TextSelectionOverlay.__new__(TextSelectionOverlay)
    textbox = {
        "page_index": 0,
        "annot_xref": 7,
        "rect": fitz.Rect(10, 10, 110, 60),
        "hidden": True,
    }
    captured = {}

    def update_handler(_textbox, *, new_rect=None, reload_pdf=True):
        captured["new_rect"] = fitz.Rect(new_rect)
        captured["reload_pdf"] = bool(reload_pdf)
        return True, "ok", {"annot_xref": 7, "page_index": 0}

    overlay._current_page = 0
    overlay._pdf_textbox_annotations = [textbox]
    overlay._active_pdf_textbox_xref = 7
    overlay._active_pdf_textbox_page = 0
    overlay._expanded_pdf_textbox_key = None
    overlay._pdf_textbox_update_handler = update_handler
    overlay.update = lambda: None

    overlay._start_pdf_textbox_drag(textbox, "move", (0, fitz.Point(40, 30)), hidden_button=True)
    textbox["rect"] = fitz.Rect(20, 30, 120, 80)
    overlay._pdf_textbox_drag_changed = True
    overlay._finish_pdf_textbox_drag()

    assert captured["new_rect"] == fitz.Rect(20, 30, 120, 80)
    assert captured["reload_pdf"] is False


def test_current_line_not_rendered_as_non_current_when_shrinking_back():
    overlay = TextSelectionOverlay.__new__(TextSelectionOverlay)
    overlay._focus_line_non_current_max_lines = 3
    visible = overlay._get_visible_non_current_line_indices(
        lines_count=6,
        current_idx=2,
        completed_indices=[0, 1, 2, 3],
    )
    assert 2 not in visible


def test_scroll_ahead_uses_three_logical_lines_threshold():
    lines = [
        {"x0": 0.0, "x1": 20.0, "y1": 10.0},
        {"x0": 0.0, "x1": 20.0, "y1": 20.0},
        {"x0": 0.0, "x1": 20.0, "y1": 30.0},
        {"x0": 0.0, "x1": 20.0, "y1": 90.0},
    ]
    overlay, bar, _nav = _make_overlay_for_scroll(lines, bar_value=10)
    overlay._focus_line_line_index = 0

    overlay._apply_focus_line_scroll_ahead(direction=1)

    # 默认阈值提高为 100：threshold = 100 - 100 = 0, delta = 90
    assert bar.value() == 100


def test_scroll_ahead_uses_weighted_discrete_bottom_compensation_threshold():
    lines = [
        {"x0": 0.0, "x1": 20.0, "y1": 10.0},
        {"x0": 0.0, "x1": 20.0, "y1": 20.0},
        {"x0": 0.0, "x1": 20.0, "y1": 30.0},
        {"x0": 0.0, "x1": 20.0, "y1": 70.0},
    ]
    overlay, bar, _nav = _make_overlay_for_scroll(lines, bar_value=10)
    overlay._focus_line_line_index = 0
    overlay._get_discrete_page_extend_px = lambda: 70

    overlay._apply_focus_line_scroll_ahead(direction=1)

    # viewport height=100, weighted bottom margin=70*2=140 => threshold=-40, delta=110
    assert bar.value() == 120


def test_top_boundary_does_not_force_previous_page_or_extra_scroll():
    lines = [
        {"x0": 0.0, "x1": 20.0, "y1": 1.0},
        {"x0": 0.0, "x1": 20.0, "y1": 5.0},
    ]
    overlay, bar, nav = _make_overlay_for_scroll(lines, bar_value=0, bar_min=0, bar_max=100)
    overlay._focus_line_line_index = 1

    overlay._apply_focus_line_scroll_ahead(direction=-1)

    assert bar.value() == 0
    assert nav.jumps == []


def test_bottom_boundary_waits_for_line_completion_before_auto_flip():
    lines = [
        {"x0": 0.0, "x1": 20.0, "y1": 20.0},
        {"x0": 0.0, "x1": 20.0, "y1": 200.0},
    ]
    overlay, bar, nav = _make_overlay_for_scroll(lines, bar_value=100, bar_min=0, bar_max=100)
    overlay._focus_line_line_index = 1

    # 未完成末行：不翻页
    overlay._focus_line_length = 5.0
    overlay._apply_focus_line_scroll_ahead(direction=1)
    assert nav.jumps == []
    assert bar.value() == 100

    # 完成末行首次判定：进入预备态，不立即翻页
    overlay._focus_line_length = 20.0
    overlay._apply_focus_line_scroll_ahead(direction=1)
    assert nav.jumps == []

    # 完成末行再次判定：允许自动翻到下一页
    overlay._apply_focus_line_scroll_ahead(direction=1)
    assert nav.jumps and nav.jumps[0][0] == 1


def test_bottom_boundary_does_not_flip_immediately_when_just_entering_last_line():
    lines = [
        {"x0": 0.0, "x1": 20.0, "y1": 20.0},
        {"x0": 0.0, "x1": 20.0, "y1": 40.0},
        {"x0": 0.0, "x1": 20.0, "y1": 200.0},
    ]
    overlay, _bar, nav = _make_overlay_for_scroll(lines, bar_value=100, bar_min=0, bar_max=100)

    # 模拟从倒数第二行刚进入最后一行且最后一行已满。
    overlay._focus_line_line_index = 2
    overlay._focus_line_length = 20.0

    overlay._apply_focus_line_scroll_ahead(direction=1)
    assert nav.jumps == []

    overlay._apply_focus_line_scroll_ahead(direction=1)
    assert nav.jumps and nav.jumps[0][0] == 1


def test_extend_focus_line_auto_flips_without_scroll_pressure_when_last_line_completed():
    lines = [{"x0": 0.0, "x1": 20.0, "y1": 40.0}]
    overlay, _bar, nav = _make_overlay_for_scroll(lines, bar_value=100, bar_min=0, bar_max=100)
    overlay._focus_line_hold_active = True
    overlay._focus_line_hold_ms = 0
    overlay._focus_line_phase = 1
    overlay._focus_line_k_ms = 9999
    overlay._focus_line_cwnd = 2.0
    overlay._focus_line_cwnd_max = 90.0
    overlay._focus_line_v = 20.0
    overlay._focus_line_speed_boost = 1.0
    overlay._focus_line_extend_timer = _FakeTimer(30)
    overlay._focus_line_last_cwnd_for_shrink = 1.0
    overlay._focus_line_length = 0.0
    overlay._focus_line_line_index = 0
    overlay._focus_line_anchor = (0, 0.0, 0.0)
    overlay._is_focus_line_above_empty = lambda: False
    overlay._apply_focus_line_scroll_ahead = lambda direction: None
    overlay.update = lambda: None

    def _advance(_delta: float):
        overlay._focus_line_line_index = 0
        overlay._focus_line_length = 20.0
        overlay._focus_line_anchor = (0, 0.0, 40.0)

    overlay._advance_focus_line_by = _advance

    overlay._extend_focus_line()
    assert nav.jumps == []

    overlay._extend_focus_line()
    assert nav.jumps and nav.jumps[0][0] == 1


def test_position_focus_line_to_first_visible_line_uses_viewport_top_reference():
    lines = [
        {"x0": 0.0, "x1": 20.0, "y1": 10.0},
        {"x0": 1.0, "x1": 21.0, "y1": 20.0},
        {"x0": 2.0, "x1": 22.0, "y1": 40.0},
    ]
    overlay = TextSelectionOverlay.__new__(TextSelectionOverlay)
    overlay.fitz_doc = [object()]
    overlay._focus_line_min_length = 1.0
    overlay._focus_line_length = 0.0
    overlay._focus_line_completed_lines = [0]
    overlay._screen_to_pdf_with_page = lambda _pos: (0, type("_P", (), {"y": 12.0})())
    overlay._get_focus_line_lines = lambda _page_i: lines
    overlay.width = lambda: 100
    overlay.update = lambda: None

    ok = overlay._position_focus_line_to_first_visible_line(reset_length=True)

    assert ok is True
    assert overlay._focus_line_line_index == 1
    assert overlay._focus_line_anchor == (0, 1.0, 20.0)
    assert overlay._focus_line_completed_lines == []
    assert overlay._focus_line_length == 1.0


def test_toggle_focus_line_mode_falls_back_to_page_first_line_when_no_visible_loc():
    overlay = TextSelectionOverlay.__new__(TextSelectionOverlay)
    overlay._focus_line_enabled = False
    overlay._focus_line_anchor = None
    overlay._focus_line_line_index = 0
    overlay._focus_line_completed_lines = []
    overlay._focus_line_length = 0.0
    overlay._focus_line_hold_active = False
    overlay._focus_line_auto_flip_guard_page = None
    overlay._focus_line_extend_timer = _FakeTimer(30)
    overlay._focus_line_shrink_timer = _FakeTimer(30)
    overlay._position_focus_line_to_first_visible_line = lambda reset_length=False: False

    called = {"first": False, "reset": False}

    def _first_char(reset_length=False):
        called["first"] = bool(reset_length)

    def _reset_growth():
        called["reset"] = True

    overlay._position_focus_line_to_first_char = _first_char
    overlay._reset_focus_line_growth = _reset_growth
    overlay.update = lambda: None

    overlay._toggle_focus_line_mode(True)

    assert overlay._focus_line_enabled is True
    assert called["first"] is True
    assert called["reset"] is True


def test_scroll_check_respects_upward_direction_when_focus_line_holding():
    overlay = TextSelectionOverlay.__new__(TextSelectionOverlay)
    overlay._focus_line_enabled = True
    overlay._focus_line_hold_active = True
    overlay._focus_line_last_scroll_direction = -1

    captured = {"direction": 0}

    def _ensure(direction=None):
        captured["direction"] = int(direction)

    overlay.ensure_focus_line_visible_on_scroll = _ensure
    overlay._handle_focus_line_scroll_check()

    assert captured["direction"] == -1


def test_line_by_line_step_down_moves_exactly_one_line():
    lines = [
        {"x0": 0.0, "x1": 20.0, "y1": 10.0},
        {"x0": 1.0, "x1": 21.0, "y1": 20.0},
        {"x0": 2.0, "x1": 22.0, "y1": 30.0},
    ]
    overlay = TextSelectionOverlay.__new__(TextSelectionOverlay)
    overlay._focus_line_enabled = True
    overlay._focus_line_algorithm = "line_by_line"
    overlay._focus_line_anchor = (0, 0.0, 10.0)
    overlay._focus_line_line_index = 0
    overlay._focus_line_completed_lines = []
    overlay._focus_line_length = 0.0
    overlay._focus_line_min_length = 0.0
    overlay._focus_line_auto_flip_guard_page = None
    overlay._get_focus_line_lines = lambda _page_i: lines
    overlay._apply_focus_line_scroll_ahead = lambda direction: None
    overlay._try_focus_line_auto_flip_next_page = lambda _page_i, _lines, _idx: False
    overlay._position_focus_line_to_first_visible_line = lambda reset_length=False: True
    overlay._position_focus_line_to_first_char = lambda reset_length=False: None
    overlay.update = lambda: None

    moved = overlay.step_focus_line_by_direction(1)

    assert moved is True
    assert overlay._focus_line_line_index == 1
    assert overlay._focus_line_anchor == (0, 1.0, 20.0)
    assert overlay._focus_line_completed_lines == [0]
    assert overlay._focus_line_length == 20.0


def test_line_by_line_step_down_to_last_line_is_fully_highlighted():
    lines = [
        {"x0": 0.0, "x1": 20.0, "y1": 10.0},
        {"x0": 1.0, "x1": 21.0, "y1": 20.0},
        {"x0": 2.0, "x1": 22.0, "y1": 30.0},
    ]
    overlay = TextSelectionOverlay.__new__(TextSelectionOverlay)
    overlay._focus_line_enabled = True
    overlay._focus_line_algorithm = "line_by_line"
    overlay._focus_line_anchor = (0, 1.0, 20.0)
    overlay._focus_line_line_index = 1
    overlay._focus_line_completed_lines = [0]
    overlay._focus_line_length = 0.0
    overlay._focus_line_min_length = 0.0
    overlay._focus_line_auto_flip_guard_page = None
    overlay._get_focus_line_lines = lambda _page_i: lines
    overlay._apply_focus_line_scroll_ahead = lambda direction: None
    overlay._try_focus_line_auto_flip_next_page = lambda _page_i, _lines, _idx: False
    overlay._position_focus_line_to_first_visible_line = lambda reset_length=False: True
    overlay._position_focus_line_to_first_char = lambda reset_length=False: None
    overlay.update = lambda: None

    moved = overlay.step_focus_line_by_direction(1)

    assert moved is True
    assert overlay._focus_line_line_index == 2
    assert overlay._focus_line_anchor == (0, 2.0, 30.0)
    assert overlay._focus_line_completed_lines == [0, 1]
    assert overlay._focus_line_length == 20.0


def test_line_by_line_step_up_moves_exactly_one_line():
    lines = [
        {"x0": 0.0, "x1": 20.0, "y1": 10.0},
        {"x0": 1.0, "x1": 21.0, "y1": 20.0},
        {"x0": 2.0, "x1": 22.0, "y1": 30.0},
    ]
    overlay = TextSelectionOverlay.__new__(TextSelectionOverlay)
    overlay._focus_line_enabled = True
    overlay._focus_line_algorithm = "line_by_line"
    overlay._focus_line_anchor = (0, 2.0, 30.0)
    overlay._focus_line_line_index = 2
    overlay._focus_line_completed_lines = [0, 1]
    overlay._focus_line_length = 0.0
    overlay._focus_line_min_length = 0.0
    overlay._focus_line_auto_flip_guard_page = None
    overlay._get_focus_line_lines = lambda _page_i: lines
    overlay._apply_focus_line_scroll_ahead = lambda direction: None
    overlay._try_focus_line_auto_flip_next_page = lambda _page_i, _lines, _idx: False
    overlay._position_focus_line_to_first_visible_line = lambda reset_length=False: True
    overlay._position_focus_line_to_first_char = lambda reset_length=False: None
    overlay.update = lambda: None

    moved = overlay.step_focus_line_by_direction(-1)

    assert moved is True
    assert overlay._focus_line_line_index == 1
    assert overlay._focus_line_anchor == (0, 1.0, 20.0)
    assert overlay._focus_line_completed_lines == [0]
    assert overlay._focus_line_length == 20.0


def test_line_by_line_step_up_at_first_line_stays_on_first_line():
    lines = [
        {"x0": 0.0, "x1": 20.0, "y1": 10.0},
        {"x0": 1.0, "x1": 21.0, "y1": 20.0},
    ]
    overlay = TextSelectionOverlay.__new__(TextSelectionOverlay)
    overlay._focus_line_enabled = True
    overlay._focus_line_algorithm = "line_by_line"
    overlay._focus_line_anchor = (0, 0.0, 10.0)
    overlay._focus_line_line_index = 0
    overlay._focus_line_completed_lines = []
    overlay._focus_line_length = 0.0
    overlay._focus_line_min_length = 0.0
    overlay._focus_line_auto_flip_guard_page = None
    overlay._get_focus_line_lines = lambda _page_i: lines
    overlay._apply_focus_line_scroll_ahead = lambda direction: None
    overlay._try_focus_line_auto_flip_next_page = lambda _page_i, _lines, _idx: False
    overlay._position_focus_line_to_first_visible_line = lambda reset_length=False: True
    overlay._position_focus_line_to_first_char = lambda reset_length=False: None
    overlay.update = lambda: None

    moved = overlay.step_focus_line_by_direction(-1)

    assert moved is False
    assert overlay._focus_line_line_index == 0
    assert overlay._focus_line_anchor == (0, 0.0, 10.0)
    assert overlay._focus_line_length == 20.0
