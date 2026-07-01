from slicead.infrastructure.pdf_service import PdfService


def test_pdf_service_round_trip_toc_scan_and_preview(pdf_factory):
    pdf_path = pdf_factory(
        "integration_pdf.pdf",
        ["integration text page 1", "integration text page 2"],
    )

    service = PdfService()
    toc = [[1, "Intro", 1], [1, "Second", 2]]

    assert service.write_toc(str(pdf_path), toc) is True
    assert service.get_toc(str(pdf_path)) == toc
    assert service.scan_structure_status(str(pdf_path)) == "structured"

    preview = service.get_first_page_image_bytes(str(pdf_path), width=160)
    assert isinstance(preview, (bytes, bytearray))
    assert preview[:8] == b"\x89PNG\r\n\x1a\n"
