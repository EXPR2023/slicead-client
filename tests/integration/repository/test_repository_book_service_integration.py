import pytest

from slicead.application.knowledge.book_service import BookService
from slicead.data import library_repository as repository_module
from slicead.domain.models import StructureStatus
from slicead.infrastructure.pdf_service import PdfService


@pytest.fixture
def repo(isolated_library_home):
    return repository_module.LibraryRepository(app_name="slicead_reader_integration")

def test_book_service_scan_and_toc_update_persisted(repo, pdf_factory):
    pdf_path = pdf_factory("book_service_flow.pdf", ["hello integration", "chapter content"])

    pdf_service = PdfService()
    service = BookService(repo, pdf_service)

    status = pdf_service.scan_structure_status(str(pdf_path))
    assert status == "text_only"

    service.handle_scan_result(str(pdf_path), status)
    book_after_scan = repo.get_book(str(pdf_path))
    assert book_after_scan is not None
    assert book_after_scan.structure_status == StructureStatus.TEXT_ONLY

    new_status = service.apply_toc_to_book(str(pdf_path), [[1, "Intro", 1]])
    assert new_status == StructureStatus.STRUCTURED.value

    reloaded_repo = repository_module.LibraryRepository(app_name="slicead_reader_integration")
    reloaded_book = reloaded_repo.get_book(str(pdf_path))
    assert reloaded_book is not None
    assert reloaded_book.structure_status == StructureStatus.STRUCTURED

    persisted_toc = pdf_service.get_toc(str(pdf_path))
    assert persisted_toc == [[1, "Intro", 1]]
