from slicead.ui.llm_explain_dialog import (
    _build_katex_markdown_html,
    _build_mermaid_html,
    _contains_latex_math,
    _render_markdown_html_for_katex,
    _split_markdown_mermaid_blocks,
    _strip_mermaid_code_blocks,
)


def test_split_markdown_mermaid_blocks_preserves_text_and_graph_segments():
    text = "先给结论\n\n```mermaid\ngraph TD\nA-->B\n```\n\n补充说明"

    parts = _split_markdown_mermaid_blocks(text)

    assert parts == [
        {"kind": "markdown", "content": "先给结论"},
        {"kind": "mermaid", "content": "graph TD\nA-->B"},
        {"kind": "markdown", "content": "补充说明"},
    ]


def test_strip_mermaid_code_blocks_keeps_plain_explanation():
    text = "结论如下\n\n```mermaid\ngraph LR\nA-->B\n```\n\n后续建议"

    cleaned = _strip_mermaid_code_blocks(text)

    assert cleaned == "结论如下\n\n后续建议"


def test_build_mermaid_html_uses_local_script_url():
    html = _build_mermaid_html("graph TD\nA-->B", "file:///demo/mermaid.min.js")

    assert 'script src="file:///demo/mermaid.min.js"' in html
    assert 'id="wrap"' in html
    assert 'const source = "graph TD\\nA-->B"' in html


def test_contains_latex_math_recognizes_common_delimiters():
    assert _contains_latex_math("Inline $E=mc^2$ formula")
    assert _contains_latex_math("Block $$E=mc^2$$ formula")
    assert _contains_latex_math("Block $$\nE=mc^2\n$$ formula")
    assert _contains_latex_math(r"Inline \(a+b\) formula")
    assert _contains_latex_math(r"Block \[x^2\] formula")
    assert _contains_latex_math(r"\begin{align}a&=b\end{align}")


def test_contains_latex_math_ignores_fenced_code_blocks():
    text = "Before\n\n```python\nvalue = '$E=mc^2$'\n```\n\nAfter"

    assert _contains_latex_math(text) is False


def test_split_markdown_mermaid_blocks_preserves_latex_markdown_segment():
    text = "Formula $$E=mc^2$$\n\n```mermaid\ngraph TD\nA-->B\n```\n\nTail \\(x\\)"

    parts = _split_markdown_mermaid_blocks(text)

    assert parts == [
        {"kind": "markdown", "content": "Formula $$E=mc^2$$"},
        {"kind": "mermaid", "content": "graph TD\nA-->B"},
        {"kind": "markdown", "content": "Tail \\(x\\)"},
    ]


def test_build_katex_markdown_html_uses_local_assets_and_autorender_options():
    html = _build_katex_markdown_html(
        "<p>Formula $$E=mc^2$$</p>",
        {
            "css": "file:///demo/katex.min.css",
            "katex_js": "file:///demo/katex.min.js",
            "auto_render_js": "file:///demo/contrib/auto-render.min.js",
        },
    )

    assert 'href="file:///demo/katex.min.css"' in html
    assert 'script src="file:///demo/katex.min.js"' in html
    assert 'script src="file:///demo/contrib/auto-render.min.js"' in html
    assert '{left: "$$", right: "$$", display: true}' in html
    assert '{left: "$", right: "$", display: false}' in html
    assert '{left: "\\\\begin{align}", right: "\\\\end{align}", display: true}' in html
    assert 'throwOnError: false' in html
    assert "https://" not in html


def test_render_markdown_html_for_katex_preserves_backslash_delimiters(qapp):
    html = _render_markdown_html_for_katex(r"Inline \(a_b\) and block \[x^2\].")

    assert r"\(a_b\)" in html
    assert r"\[x^2\]" in html


def test_render_markdown_html_for_katex_preserves_latex_inside_markdown(qapp):
    html = _render_markdown_html_for_katex(r"**Formula:** $$\frac{a_b}{c}$$")

    assert 'font-weight:700;' in html
    assert r"$$\frac{a_b}{c}$$" in html
