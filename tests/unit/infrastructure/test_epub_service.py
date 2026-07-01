import zipfile
import base64

import pytest

from slicead.infrastructure.epub_service import EpubService


def _write_minimal_epub(path):
    cover_png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII="
    )
    mimetype = "application/epub+zip"
    container_xml = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>"""
    opf = """<?xml version="1.0" encoding="utf-8"?>
<package version="3.0" unique-identifier="bookid" xmlns="http://www.idpf.org/2007/opf">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="bookid">slicead-test</dc:identifier>
    <dc:title>Slicead EPUB</dc:title>
    <dc:language>zh-CN</dc:language>
    <meta name="cover" content="cover-image"/>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="cover-image" href="images/cover.png" media-type="image/png" properties="cover-image"/>
    <item id="ch1" href="chapters/ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="ch2" href="chapters/ch2.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine>
    <itemref idref="ch1"/>
    <itemref idref="ch2"/>
  </spine>
</package>"""
    nav = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><body>
<nav epub:type="toc" xmlns:epub="http://www.idpf.org/2007/ops">
  <ol><li><a href="chapters/ch1.xhtml#intro">Intro</a></li></ol>
</nav>
</body></html>"""
    ch1 = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Intro</title><script>alert("bad")</script></head>
<body onload="alert('bad')"><h1 id="intro">Intro</h1><p>Alpha beta gamma. <a href="javascript:alert('bad')">bad</a></p></body></html>"""
    ch2 = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Second</title></head>
<body><h1>Second</h1><p>Delta keyword epsilon.</p></body></html>"""

    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", mimetype, compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container_xml)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/nav.xhtml", nav)
        zf.writestr("OEBPS/images/cover.png", cover_png)
        zf.writestr("OEBPS/chapters/ch1.xhtml", ch1)
        zf.writestr("OEBPS/chapters/ch2.xhtml", ch2)


def test_epub_service_parses_metadata_toc_anchors_and_search(tmp_path):
    pytest.importorskip("ebooklib")
    epub_path = tmp_path / "book.epub"
    _write_minimal_epub(epub_path)

    service = EpubService()

    metadata = service.get_metadata(str(epub_path))
    assert metadata["title"] == "Slicead EPUB"
    assert service.get_cover_image_bytes(str(epub_path), width=80)

    chapters = service.get_chapters(str(epub_path))
    assert len(chapters) == 2
    assert "script" not in chapters[0].html.lower()
    assert "onload" not in chapters[0].html.lower()
    assert "javascript:" not in chapters[0].html.lower()
    assert chapters[0].anchors[0]["anchor"] == "intro"
    assert chapters[1].anchors[0]["anchor"].startswith("sa-")

    toc = service.get_toc(str(epub_path))
    assert toc[0]["location"].endswith("#intro")

    results = service.search_text(str(epub_path), "keyword")
    assert results["total_matches"] == 1
    assert results["items"][0]["chapter_title"] == "Second"
    assert results["items"][0]["location"]

    chunks = service.iter_text_chunks(str(epub_path), chunk_size=200, chunk_overlap=0)
    assert chunks
    assert chunks[0]["document_format"] == "epub"
    assert chunks[0]["chapter_href"]
    assert chunks[0]["anchor"]
    assert chunks[0]["chapter_title"]

    context = service.get_location_context(str(epub_path), results["items"][0]["location"] + "@0.5000")
    assert context["document_format"] == "epub"
    assert context["chapter_title"] == "Second"
    assert context["display_page"]

    chapter_text = service.read_chapter_text(str(epub_path), location=results["items"][0]["location"])
    assert chapter_text["ok"] is True
    assert "keyword" in chapter_text["text"]

    reader_html, _cache_dir, _toc_rows = service.build_reader_html(
        str(epub_path),
        reader_mode="discrete",
        initial_location=results["items"][0]["location"],
        page_spacing=24,
    )
    assert '"readerMode": "discrete"' in reader_html
    assert '"pageSpacing": 24' in reader_html
    assert "window.__SLICEAD_EPUB_CHAPTERS__" in reader_html
    assert "window.sliceadSetReaderMode" in reader_html
    assert "window.sliceadStepPage" in reader_html
    assert reader_html.count('<section class="slicead-chapter"') == 0
