from slicead.application.knowledge.reader_adapter import AnnotationRequest
from slicead.application.knowledge.reading_models import ReadingPosition
from slicead.ui.reader_adapters import EpubViewerAdapter, PdfViewerAdapter, create_reader_adapter


class _PdfNavigator:
    def __init__(self):
        self.current = 2

    def currentPage(self):
        return self.current


class _PdfView:
    def __init__(self):
        self.navigator = _PdfNavigator()

    def pageNavigator(self):
        return self.navigator


class _PdfViewer:
    def __init__(self):
        self.pdf_view = _PdfView()
        self.pdf_filepath = "demo.pdf"
        self.opened = []
        self.jumps = []
        self.zoom = []
        self.annotations = []
        self.is_document_loaded = False
        self.needs_ocr = False
        self.app = type(
            "App",
            (),
            {
                "pdf_service": type(
                    "PdfService",
                    (),
                    {
                        "search_text": staticmethod(
                            lambda filepath, query: {
                                "items": [{"page_index": 4, "snippet": f"{query} result", "more_count": 0}],
                                "highlights": {4: [[1, 2, 3, 4]]},
                                "total_matches": 1,
                            }
                        )
                    },
                )()
            },
        )()

    def open_pdf(self, filepath, page_number):
        self.opened.append((filepath, page_number))
        self.is_document_loaded = True

    def go_to_page(self, page_number, **kwargs):
        self.jumps.append((page_number, bool(kwargs.get("restore_scroll", False))))

    def change_zoom(self, factor):
        self.zoom.append(factor)

    def _apply_pdf_annotation_request(self, request):
        self.annotations.append(request)
        return {"ann_type": request.type, "text": request.text, "page_index": request.position.page_index}


class _EpubReader:
    def __init__(self):
        self.jumps = []
        self.annotations = []

    def jump_to_location(self, location, flash=True):
        self.jumps.append((location, flash))

    def apply_selection_annotation(self, kind, color):
        self.annotations.append((kind, color))


class _EpubViewer:
    def __init__(self):
        self.epub_reader = _EpubReader()
        self.pdf_filepath = "demo.epub"
        self.epub_service = type(
            "EpubService",
            (),
            {
                "search_text": staticmethod(
                    lambda filepath, query: {
                        "items": [
                            {
                                "chapter_index": 1,
                                "chapter_title": "Chapter Two",
                                "location": "chapter-2.xhtml#p1",
                                "snippet": f"{query} result",
                                "more_count": 0,
                            }
                        ],
                        "total_matches": 1,
                    }
                )
            },
        )()
        self._epub_current_location = "chapter-2.xhtml#p1"
        self._epub_location_context = {
            "location": "chapter-2.xhtml#p1",
            "chapter_index": 2,
            "display_page": "2/10",
        }
        self._epub_selected_text = "selected"
        self.opened = []
        self.zoom = []
        self.is_document_loaded = False

    def open_epub(self, filepath, location=None):
        self.opened.append((filepath, location))
        self.is_document_loaded = True

    def change_zoom(self, factor):
        self.zoom.append(factor)

    def _epub_selection_context_payload(self):
        return {"document_format": "epub", "selected_text": self._epub_selected_text}


def test_pdf_viewer_adapter_open_current_jump_and_zoom():
    viewer = _PdfViewer()
    adapter = PdfViewerAdapter(viewer)

    assert adapter.open("demo.pdf", ReadingPosition(document_format="pdf", page_index=4)) is True
    assert viewer.opened == [("demo.pdf", 4)]

    position = adapter.current_position()
    assert position.document_format == "pdf"
    assert position.page_index == 2
    assert position.display_page == 3

    assert adapter.jump_to(ReadingPosition(document_format="pdf", display_page=8)) is True
    assert viewer.jumps == [(7, True)]
    adapter.zoom_in()
    adapter.zoom_out()
    assert viewer.zoom == [1.2, 0.8]

    request = AnnotationRequest(
        type="underline",
        position=ReadingPosition(document_format="pdf", page_index=2),
        text="target",
    )
    assert adapter.add_annotation(request) is True
    assert adapter.add_annotation_result(request) == {"ann_type": "underline", "text": "target", "page_index": 2}


def test_epub_viewer_adapter_open_current_jump_selection_and_annotation():
    viewer = _EpubViewer()
    adapter = EpubViewerAdapter(viewer)

    assert adapter.open("demo.epub", ReadingPosition(document_format="epub", location="chapter-4.xhtml#p2")) is True
    assert viewer.opened == [("demo.epub", "chapter-4.xhtml#p2")]

    position = adapter.current_position()
    assert position.document_format == "epub"
    assert position.display_page == 2
    assert position.location == "chapter-2.xhtml#p1"

    assert adapter.jump_to(ReadingPosition(document_format="epub", location="chapter-7.xhtml#p1")) is True
    assert viewer.epub_reader.jumps == [("chapter-7.xhtml#p1", True)]
    assert adapter.get_selection()["selected_text"] == "selected"

    request = AnnotationRequest(
        type="highlight",
        position=ReadingPosition(document_format="epub", location="chapter-2.xhtml#p1"),
        color=(1.0, 0.5, 0.0),
    )
    assert adapter.add_annotation(request) is True
    assert viewer.epub_reader.annotations == [("highlight", "#ff7f00")]


def test_reader_adapters_return_unified_search_results():
    pdf_result = PdfViewerAdapter(_PdfViewer()).search_result("alpha")
    assert pdf_result.total_matches == 1
    assert pdf_result.raw_items[0]["page_index"] == 4
    assert pdf_result.hits[0].position.document_format == "pdf"
    assert pdf_result.hits[0].position.display_page == 5
    assert pdf_result.hits[0].highlight_rects == [[1, 2, 3, 4]]

    epub_result = EpubViewerAdapter(_EpubViewer()).search_result("beta")
    assert epub_result.total_matches == 1
    assert epub_result.raw_items[0]["location"] == "chapter-2.xhtml#p1"
    assert epub_result.hits[0].position.document_format == "epub"
    assert epub_result.hits[0].position.location == "chapter-2.xhtml#p1"


def test_pdf_search_result_reports_ocr_message():
    viewer = _PdfViewer()
    viewer.needs_ocr = True

    result = PdfViewerAdapter(viewer).search_result("alpha")

    assert result.hits == []
    assert "OCR" in result.message


def test_reader_adapter_factory_selects_by_document_format():
    assert isinstance(create_reader_adapter(_PdfViewer(), "pdf"), PdfViewerAdapter)
    assert isinstance(create_reader_adapter(_EpubViewer(), "epub"), EpubViewerAdapter)
