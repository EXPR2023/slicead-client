from types import SimpleNamespace

from PySide6.QtGui import QColor

from slicead.ui.viewer_window import ViewerWindow


def test_focus_line_color_mode_uses_theme_primary_when_custom_disabled():
    viewer = ViewerWindow.__new__(ViewerWindow)
    settings = SimpleNamespace(
        primary_color="#2255aa",
        focus_line_custom_colors_enabled=False,
        focus_line_non_current_max_lines=3,
        focus_line_scroll_ahead_lines=3,
    )

    current, other, max_non_current, ahead = viewer._resolve_focus_line_colors(settings)

    assert current == QColor("#2255aa")
    assert other != current
    assert other.red() >= current.red()
    assert other.green() >= current.green()
    assert other.blue() >= current.blue()
    assert max_non_current == 3
    assert ahead == 3


def test_focus_line_color_mode_uses_custom_values_when_enabled():
    viewer = ViewerWindow.__new__(ViewerWindow)
    settings = SimpleNamespace(
        primary_color="#2255aa",
        focus_line_custom_colors_enabled=True,
        focus_line_current_line_color="#112233",
        focus_line_other_line_color="#445566",
        focus_line_non_current_max_lines=5,
        focus_line_scroll_ahead_lines=4,
    )

    current, other, max_non_current, ahead = viewer._resolve_focus_line_colors(settings)

    assert current == QColor("#112233")
    assert other == QColor("#445566")
    assert max_non_current == 5
    assert ahead == 4
