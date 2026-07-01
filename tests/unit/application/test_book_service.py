from slicead.application.knowledge.book_service import BookService
from slicead.domain.models import Book, StructureStatus


class FakeRepository:
    def __init__(self, book=None):
        self.book = book
        self.upsert_calls = []

    def upsert_book(self, filepath, **kwargs):
        self.upsert_calls.append((filepath, kwargs))

    def get_book(self, filepath):
        return self.book


class FakePdfService:
    def __init__(self):
        self.last_write = None

    def write_toc(self, filepath, toc_data):
        self.last_write = (filepath, toc_data)

    def get_toc(self, filepath):
        return [[1, "Intro", 1]]


def test_update_book_status_falls_back_to_none_for_invalid_value():
    repo = FakeRepository()
    pdf = FakePdfService()
    service = BookService(repo, pdf)

    service.update_book_status("a.pdf", "not-a-valid-status")

    assert len(repo.upsert_calls) == 1
    _, payload = repo.upsert_calls[0]
    assert payload["structure_status"] == StructureStatus.NONE


def test_apply_toc_to_book_filters_invalid_entries_and_updates_state():
    repo = FakeRepository(book=Book(filepath="a.pdf", structure_status=StructureStatus.TEXT_ONLY))
    pdf = FakePdfService()
    service = BookService(repo, pdf)

    toc = [
        [1, "Valid A", 1],
        ["2", "Valid B", "7"],
        [1, "", 2],
        [1, "Bad Page", 0],
        [-1, "Bad Level", 2],
        [1],
        "not-a-list",
    ]

    result = service.apply_toc_to_book("a.pdf", toc)

    assert result == StructureStatus.STRUCTURED.value
    assert pdf.last_write == ("a.pdf", [[1, "Valid A", 1], [2, "Valid B", 7]])
    _, payload = repo.upsert_calls[-1]
    assert payload["structure_status"] == StructureStatus.STRUCTURED


def test_get_book_toc_returns_empty_list_when_pdf_service_raises():
    repo = FakeRepository()

    class ErrorPdfService(FakePdfService):
        def get_toc(self, filepath):
            raise RuntimeError("boom")

    service = BookService(repo, ErrorPdfService())
    assert service.get_book_toc("a.pdf") == []
