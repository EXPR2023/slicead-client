from types import SimpleNamespace

import fitz
from PySide6.QtCore import QRect

from slicead.ui.viewer_window import ViewerWindow


def test_textbox_draw_rect_converts_to_pdf_box():
    viewer = ViewerWindow.__new__(ViewerWindow)

    def resolve(pos):
        return 2, float(pos.x()) * 0.5, float(pos.y()) * 0.25

    viewer._resolve_textbox_insert_location = resolve

    result = viewer._textbox_draw_rect_to_pdf_box(QRect(10, 20, 200, 80))

    assert result == (2, 5.0, 5.0, 99.5, 19.75)


def test_textbox_draw_rect_rejects_cross_page_drag():
    viewer = ViewerWindow.__new__(ViewerWindow)

    def resolve(pos):
        page_index = 1 if pos.y() < 100 else 2
        return page_index, float(pos.x()), float(pos.y())

    viewer._resolve_textbox_insert_location = resolve

    assert viewer._textbox_draw_rect_to_pdf_box(QRect(10, 20, 60, 120)) is None


def test_update_existing_pdf_textbox_can_skip_reload():
    viewer = ViewerWindow.__new__(ViewerWindow)
    viewer.pdf_filepath = "demo.pdf"
    calls = {"reload": 0}

    class _FakePdfService:
        def update_freetext_annot(self, *args, **kwargs):
            assert args[0] == "demo.pdf"
            assert kwargs["annot_xref"] == 7
            assert kwargs["x"] == 20.0
            return True, 7, "ok"

    viewer.app = SimpleNamespace(pdf_service=_FakePdfService())
    viewer._reload_pdf_after_external_write = lambda **_kwargs: calls.__setitem__("reload", calls["reload"] + 1)
    textbox = {
        "page_index": 0,
        "annot_xref": 7,
        "text": "hidden text",
        "rect": fitz.Rect(10, 10, 110, 60),
    }

    ok, _message, payload = viewer._update_existing_pdf_textbox(
        textbox,
        new_rect=fitz.Rect(20, 30, 120, 80),
        reload_pdf=False,
    )

    assert ok is True
    assert payload["annot_xref"] == 7
    assert calls["reload"] == 0


def test_toggle_existing_pdf_textbox_hidden_can_skip_reload():
    viewer = ViewerWindow.__new__(ViewerWindow)
    viewer.pdf_filepath = "demo.pdf"
    calls = {"reload": 0}

    class _FakePdfService:
        def set_freetext_hidden(self, *args, **kwargs):
            assert args[0] == "demo.pdf"
            assert kwargs["annot_xref"] == 7
            assert kwargs["hidden"] is False
            return True, "ok"

    viewer.app = SimpleNamespace(pdf_service=_FakePdfService())
    viewer._reload_pdf_after_external_write = lambda **_kwargs: calls.__setitem__("reload", calls["reload"] + 1)
    textbox = {
        "page_index": 0,
        "annot_xref": 7,
        "text": "hidden text",
        "rect": fitz.Rect(10, 10, 110, 60),
    }

    ok, _message, payload = viewer._toggle_existing_pdf_textbox_hidden(
        textbox,
        hidden=False,
        reload_pdf=False,
    )

    assert ok is True
    assert payload["hidden"] is False
    assert calls["reload"] == 0
