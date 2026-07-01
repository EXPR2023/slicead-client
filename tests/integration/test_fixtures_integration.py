from slicead.application.knowledge.book_service import BookService
from slicead.data.library_repository import LibraryRepository
from slicead.domain.models import StructureStatus
from slicead.infrastructure.pdf_service import PdfService


def test_pdf_factory_fixture_creates_structured_document(pdf_factory):
    pdf_path = pdf_factory(
        "fixture_structured.pdf",
        ["fixture page one", "fixture page two"],
        toc=[[1, "Intro", 1], [1, "Next", 2]],
    )

    service = PdfService()
    assert service.get_page_count(str(pdf_path)) == 2
    assert service.get_toc(str(pdf_path)) == [[1, "Intro", 1], [1, "Next", 2]]
    assert service.scan_structure_status(str(pdf_path)) == "structured"


def test_isolated_library_home_fixture_works_with_book_service(isolated_library_home, pdf_factory):
    pdf_path = pdf_factory("fixture_book.pdf", ["text page"])

    repo = LibraryRepository(app_name="slicead_reader_fixture_test")
    service = BookService(repo, PdfService())

    service.handle_scan_result(str(pdf_path), "text_only")
    book = repo.get_book(str(pdf_path))

    assert book is not None
    assert book.structure_status == StructureStatus.TEXT_ONLY
    assert str(repo.data_path).startswith(str(isolated_library_home))
