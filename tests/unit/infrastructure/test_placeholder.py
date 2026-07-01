import sqlite3

import fitz

from slicead.infrastructure.pdf_service import PdfService


def test_scan_structure_status_detects_structured_pdf(pdf_factory):
    pdf_path = pdf_factory("structured.pdf", ["alpha keyword", "beta keyword"])

    service = PdfService()
    service.write_toc(str(pdf_path), [[1, "Intro", 1]])

    assert service.scan_structure_status(str(pdf_path)) == "structured"


def test_write_toc_and_get_toc_round_trip(pdf_factory):
    pdf_path = pdf_factory("toc_roundtrip.pdf", ["chapter one", "chapter two"])

    service = PdfService()
    toc_data = [[1, "Chapter 1", 1], [1, "Chapter 2", 2]]
    assert service.write_toc(str(pdf_path), toc_data) is True

    loaded = service.get_toc(str(pdf_path))
    assert loaded == toc_data


def test_export_page_and_search_text_work_on_generated_pdf(pdf_factory, tmp_path):
    source_path = pdf_factory("source.pdf", ["target phrase appears here", "second page text"])
    exported_path = tmp_path / "single_page.pdf"

    service = PdfService()
    assert service.export_page(str(source_path), 0, str(exported_path)) is True
    assert service.get_page_count(str(exported_path)) == 1

    result = service.search_text(str(exported_path), "target phrase")
    assert result["total_matches"] >= 1
    assert result["items"][0]["page_index"] == 0


def test_freetext_style_application_does_not_use_set_colors():
    class FakeFreeTextAnnot:
        type = (2, "FreeText")

        def __init__(self):
            self.set_colors_calls = 0
            self.set_opacity_calls = 0
            self.border_kwargs = None
            self.update_calls = []

        def set_colors(self, **_kwargs):
            self.set_colors_calls += 1

        def set_border(self, **kwargs):
            self.border_kwargs = kwargs

        def set_opacity(self, _value):
            self.set_opacity_calls += 1

        def update(self, **kwargs):
            self.update_calls.append(kwargs)

    annot = FakeFreeTextAnnot()
    PdfService()._safe_apply_annot_style(
        annot,
        stroke_color=(0.2, 0.2, 0.2),
        fill_color=(1.0, 0.9, 0.7),
        opacity=0.65,
        border_width=1.5,
    )

    assert annot.set_colors_calls == 0
    assert annot.set_opacity_calls == 0
    assert annot.border_kwargs == {"width": 1.5}
    assert annot.update_calls == [{"fill_color": (1.0, 0.9, 0.7), "opacity": 0.65}]


def test_insert_textbox_with_fill_color_handles_freetext_style(pdf_factory):
    pdf_path = pdf_factory("textbox.pdf", ["base page"])

    ok, annot_xref, message = PdfService().insert_textbox(
        str(pdf_path),
        0,
        "hello textbox",
        fill_color=[1.0, 0.9, 0.7],
        border_color=[0.2, 0.2, 0.2],
        opacity=0.65,
        border_width=1.5,
    )

    assert ok is True, message
    assert annot_xref > 0
    doc = fitz.open(str(pdf_path))
    try:
        page = doc[0]
        annot = page.first_annot
        assert annot is not None
        assert annot.type[1] == "FreeText"
        assert round(float(annot.opacity), 2) == 0.65
    finally:
        doc.close()


def test_insert_textbox_defaults_to_0_percent_transparency(pdf_factory):
    pdf_path = pdf_factory("textbox_default_opacity.pdf", ["base page"])

    ok, annot_xref, message = PdfService().insert_textbox(str(pdf_path), 0, "default opacity")

    assert ok is True, message
    assert annot_xref > 0
    doc = fitz.open(str(pdf_path))
    try:
        page = doc[0]
        annot = page.first_annot
        assert annot is not None
        assert annot.type[1] == "FreeText"
        # PyMuPDF reports PDF default opacity as -1; visually that is fully opaque.
        assert round(float(annot.opacity), 2) in {-1.00, 1.00}
    finally:
        doc.close()


def test_set_freetext_hidden_persists_flag_and_mark_metadata(pdf_factory):
    pdf_path = pdf_factory("textbox_hidden.pdf", ["base page"])
    service = PdfService()

    ok, annot_xref, message = service.insert_textbox(str(pdf_path), 0, "hide me")
    assert ok is True, message

    ok, message = service.set_freetext_hidden(str(pdf_path), 0, annot_xref=annot_xref, hidden=True)
    assert ok is True, message

    doc = fitz.open(str(pdf_path))
    try:
        page = doc[0]
        annot = page.first_annot
        assert annot is not None
        flags = int(annot.flags)
        assert flags & fitz.PDF_ANNOT_IS_HIDDEN
        assert flags & fitz.PDF_ANNOT_IS_NO_VIEW
    finally:
        doc.close()

    marks, error = service._read_pdf_textbox_marks(str(pdf_path), 0, 0)
    assert error == ""
    assert marks[0]["hidden"] is True

    ok, message = service.set_freetext_hidden(str(pdf_path), 0, annot_xref=annot_xref, hidden=False)
    assert ok is True, message
    marks, error = service._read_pdf_textbox_marks(str(pdf_path), 0, 0)
    assert error == ""
    assert marks[0]["hidden"] is False


def test_update_overlay_mark_style_updates_user_annotation_db(tmp_path, monkeypatch):
    db_path = tmp_path / "annotations.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode=OFF")
        conn.execute(
            """
            CREATE TABLE annotations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_path TEXT NOT NULL,
                page_num INTEGER NOT NULL,
                ann_type TEXT NOT NULL,
                color_r REAL,
                color_g REAL,
                color_b REAL,
                rects TEXT NOT NULL,
                text TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            INSERT INTO annotations (file_path, page_num, ann_type, color_r, color_g, color_b, rects, text)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("demo.pdf", 0, "highlight", 1.0, 1.0, 0.0, "[[1,2,3,4]]", "hello"),
        )
        conn.commit()
    finally:
        conn.close()

    service = PdfService()
    monkeypatch.setattr(service, "_annotation_db_candidates", lambda: [str(db_path)])
    real_connect = sqlite3.connect

    def _connect_without_journal(*args, **kwargs):
        patched_conn = real_connect(*args, **kwargs)
        patched_conn.execute("PRAGMA journal_mode=OFF")
        return patched_conn

    monkeypatch.setattr("slicead.infrastructure.pdf_service.sqlite3.connect", _connect_without_journal)

    ok, payload, message = service.update_overlay_mark_style("demo.pdf", 1, color=[0.2, 0.4, 1.0])

    assert ok is True
    assert message == "标记颜色已更新"
    assert payload["before"]["color"] == [1.0, 1.0, 0.0]
    assert payload["after"]["color"] == [0.2, 0.4, 1.0]


def test_list_book_marks_reads_overlay_text_notes(tmp_path, monkeypatch):
    db_path = tmp_path / "annotations.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE annotations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_path TEXT NOT NULL,
                page_num INTEGER NOT NULL,
                ann_type TEXT NOT NULL,
                color_r REAL,
                color_g REAL,
                color_b REAL,
                rects TEXT NOT NULL,
                text TEXT,
                note TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            INSERT INTO annotations (file_path, page_num, ann_type, color_r, color_g, color_b, rects, text, note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("demo.pdf", 0, "note", 0.35, 0.7, 1.0, "[[1,2,3,4]]", "source text", "reader note"),
        )
        conn.commit()
    finally:
        conn.close()

    service = PdfService()
    monkeypatch.setattr(service, "_annotation_db_candidates", lambda: [str(db_path)])

    payload = service.list_book_marks("demo.pdf", mark_types=["note"])

    assert payload["counts"]["note"] == 1
    assert payload["items"][0]["type"] == "note"
    assert payload["items"][0]["text"] == "source text"
    assert payload["items"][0]["note"] == "reader note"
