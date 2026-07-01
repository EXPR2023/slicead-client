from slicead.domain.models import Book, StructureStatus, StyleSettings


def test_book_defaults_are_initialized():
    book = Book(filepath="demo.pdf")
    assert book.structure_status == StructureStatus.NONE
    assert isinstance(book.interaction_stats, dict)
    assert book.interaction_stats == {}


def test_book_default_dict_is_not_shared_between_instances():
    a = Book(filepath="a.pdf")
    b = Book(filepath="b.pdf")
    a.interaction_stats["open_count"] = 1
    assert b.interaction_stats == {}


def test_style_shortcuts_contains_expected_keys():
    style = StyleSettings()
    assert "global.import_books" in style.shortcuts
    assert "viewer.next_page" in style.shortcuts
    assert "viewer.mark_quick_switch_anchor" in style.shortcuts
    assert "viewer.ai_explain" in style.shortcuts


def test_style_focus_line_color_defaults():
    style = StyleSettings()
    assert style.allow_wheel_adjust_parameters is False
    assert style.focus_line_custom_colors_enabled is False
    assert style.focus_line_current_line_color == "#4f86f7"
    assert style.focus_line_other_line_color == "#9fbcfb"
    assert style.focus_line_non_current_max_lines == 3
    assert style.focus_line_scroll_ahead_lines == 3
