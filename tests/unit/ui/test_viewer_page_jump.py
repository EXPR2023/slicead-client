from slicead.ui import viewer_window
from slicead.ui.viewer_window import ViewerWindow


class _DummyPdfDocument:
    def __init__(self, page_count: int):
        self._page_count = page_count

    def pageCount(self):
        return self._page_count


class _DummyNavigator:
    def __init__(self, current_page: int):
        self._current_page = current_page

    def currentPage(self):
        return self._current_page


class _DummyPdfView:
    def __init__(self, current_page: int):
        self._navigator = _DummyNavigator(current_page)

    def pageNavigator(self):
        return self._navigator


def _make_viewer(page_count=10, current_page=1):
    instance = ViewerWindow.__new__(ViewerWindow)
    instance.document_format = "pdf"
    instance.is_document_loaded = True
    instance.pdf_filepath = "dummy.pdf"
    instance.pdf_document = _DummyPdfDocument(page_count)
    instance.pdf_view = _DummyPdfView(current_page)
    return instance


def test_prompt_jump_to_page_converts_display_page_to_pdf_index(monkeypatch):
    instance = _make_viewer(page_count=10, current_page=1)
    jumped = {}

    monkeypatch.setattr(viewer_window.QInputDialog, "getInt", lambda *_args, **_kwargs: (7, True))

    def go_to_page(page_index, **kwargs):
        jumped["page_index"] = page_index
        jumped["kwargs"] = kwargs

    instance.go_to_page = go_to_page

    instance._prompt_jump_to_page()

    assert jumped == {"page_index": 6, "kwargs": {"restore_scroll": True}}


def test_prompt_jump_to_page_cancel_does_not_jump(monkeypatch):
    instance = _make_viewer(page_count=10, current_page=1)
    jumped = []

    monkeypatch.setattr(viewer_window.QInputDialog, "getInt", lambda *_args, **_kwargs: (5, False))
    instance.go_to_page = lambda *_args, **_kwargs: jumped.append(True)

    instance._prompt_jump_to_page()

    assert jumped == []
