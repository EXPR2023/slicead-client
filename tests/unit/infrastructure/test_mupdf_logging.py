import fitz

from slicead.infrastructure.mupdf_logging import configure_mupdf_logging


def test_configure_mupdf_logging_suppresses_parser_diagnostics(monkeypatch):
    monkeypatch.delenv("SLICEAD_MUPDF_DISPLAY_ERRORS", raising=False)

    configure_mupdf_logging()

    assert fitz.TOOLS.mupdf_display_errors() is False
    assert fitz.TOOLS.mupdf_display_warnings() is False


def test_configure_mupdf_logging_can_reenable_errors_for_debug(monkeypatch):
    monkeypatch.setenv("SLICEAD_MUPDF_DISPLAY_ERRORS", "1")

    configure_mupdf_logging()

    assert fitz.TOOLS.mupdf_display_errors() is True

    monkeypatch.delenv("SLICEAD_MUPDF_DISPLAY_ERRORS", raising=False)
    configure_mupdf_logging()
