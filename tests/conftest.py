import os
import sys
from pathlib import Path

import fitz
import pytest
from PySide6.QtWidgets import QApplication


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


@pytest.fixture
def isolated_library_home(tmp_path, monkeypatch):
    """Redirect LibraryRepository user-home storage into a per-test temp dir."""
    from slicead.data import library_repository as repository_module

    monkeypatch.setattr(repository_module.os.path, "expanduser", lambda _: str(tmp_path))
    return tmp_path


@pytest.fixture
def pdf_factory(tmp_path):
    """Create small PDF fixtures with optional text pages and TOC."""

    def _create(filename: str, page_texts: list[str], toc: list[list] | None = None) -> Path:
        pdf_path = tmp_path / filename
        pdf_path.parent.mkdir(parents=True, exist_ok=True)
        doc = fitz.open()
        for text in page_texts:
            page = doc.new_page()
            if text:
                page.insert_text((72, 72), text)
        if toc:
            doc.set_toc(toc)
        doc.save(str(pdf_path))
        doc.close()
        return pdf_path

    return _create
