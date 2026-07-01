from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QScrollArea

from slicead.ui.bookshelf_view import ExamBookImportPickerDialog, ExamProfileDialog


class _FakeRepository:
    def __init__(self):
        self._books = {
            "main.pdf": SimpleNamespace(book_id="book-main", custom_title="Main Book"),
            "syllabus.pdf": SimpleNamespace(book_id="book-syllabus", custom_title="Syllabus Book"),
            "paper.pdf": SimpleNamespace(book_id="book-paper", custom_title="Past Paper Book"),
        }

    def get_books_map(self):
        return dict(self._books)


def test_exam_profile_dialog_payload_is_simplified_and_keeps_imported_book_ids(qapp):
    repo = _FakeRepository()
    dialog = ExamProfileDialog("Main Book", repository=repo, current_book_id="book-main")

    assert not hasattr(dialog, "score_input")
    assert not hasattr(dialog, "question_input")

    dialog.name_input.setText("Final Exam")
    dialog.summary_input.setPlainText("May exam")
    dialog.syllabus_input.setPlainText("choice / short_answer / chapter 1 / 60 points")
    dialog.paper_input.setPlainText("")
    dialog.syllabus_book_ids = ["book-syllabus"]
    dialog.past_paper_book_ids = ["book-paper"]

    payload = dialog.payload()

    assert payload["name"] == "Final Exam"
    assert payload["syllabus_text"] == "choice / short_answer / chapter 1 / 60 points"
    assert payload["score_distribution_text"] == ""
    assert payload["question_type_text"] == ""
    assert payload["past_paper_text"] == ""
    assert payload["syllabus_book_ids"] == ["book-syllabus"]
    assert payload["past_paper_book_ids"] == ["book-paper"]

    dialog.close()


def test_exam_profile_dialog_prefills_existing_profile_and_merges_legacy_fields(qapp):
    repo = _FakeRepository()
    profile = SimpleNamespace(
        name="Existing Exam",
        exam_summary="summary",
        syllabus_text="chapter one",
        score_distribution_text="choice 40%, essay 60%",
        question_type_text="choice and essay",
        past_paper_text="paper info",
        syllabus_book_ids=["book-syllabus", "book-main"],
        past_paper_book_ids=["book-paper"],
    )

    dialog = ExamProfileDialog("Main Book", repository=repo, current_book_id="book-main", profile=profile)

    assert dialog.name_input.text() == "Existing Exam"
    assert dialog.summary_input.toPlainText() == "summary"
    assert "chapter one" in dialog.syllabus_input.toPlainText()
    assert "choice and essay" in dialog.syllabus_input.toPlainText()
    assert "choice 40%, essay 60%" in dialog.syllabus_input.toPlainText()
    assert dialog.paper_input.toPlainText() == "paper info"
    assert dialog.syllabus_book_ids == ["book-syllabus"]
    assert dialog.past_paper_book_ids == ["book-paper"]

    dialog.close()


def test_exam_profile_dialog_uses_compact_scrollable_layout(qapp):
    repo = _FakeRepository()
    dialog = ExamProfileDialog("Main Book", repository=repo, current_book_id="book-main")

    assert dialog.findChild(QScrollArea) is dialog.form_scroll
    assert dialog.height() <= 560
    assert dialog.summary_input.height() <= 72
    assert dialog.paper_input.height() <= 72
    assert dialog.syllabus_input.height() <= 100

    dialog.close()


def test_exam_book_import_picker_excludes_current_book_and_restores_selection(qapp):
    repo = _FakeRepository()
    dialog = ExamBookImportPickerDialog(
        repo,
        current_book_id="book-main",
        selected_book_ids=["book-paper"],
    )

    assert dialog.book_list.count() == 2
    ids = {
        str(dialog.book_list.item(index).data(Qt.ItemDataRole.UserRole) or "")
        for index in range(dialog.book_list.count())
    }
    assert ids == {"book-syllabus", "book-paper"}
    assert dialog.selected_book_ids() == ["book-paper"]

    dialog.close()
