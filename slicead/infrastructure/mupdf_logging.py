from __future__ import annotations

import os


def configure_mupdf_logging() -> None:
    """Silence MuPDF parser diagnostics that PyMuPDF writes directly to stderr."""
    try:
        import fitz
    except Exception:
        return

    tools = getattr(fitz, "TOOLS", None)
    if tools is None:
        return

    display_errors = str(os.environ.get("SLICEAD_MUPDF_DISPLAY_ERRORS", "") or "").strip().lower()
    show_errors = display_errors in {"1", "true", "yes", "on", "debug"}

    for method_name, value in (
        ("mupdf_display_errors", show_errors),
        ("mupdf_display_warnings", False),
    ):
        method = getattr(tools, method_name, None)
        if not callable(method):
            continue
        try:
            method(value)
        except Exception:
            pass
