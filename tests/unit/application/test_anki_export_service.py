from slicead.application.exam.anki_export_service import AnkiExportService
from slicead.application.exam.anki_gateway import AnkiGatewayError
from slicead.domain.models import AnkiCardDraft


class FakeAnkiGateway:
    def __init__(self):
        self.created_decks = []
        self.created_models = []
        self.added_notes = []
        self.added_note_batches = []
        self.fail_create = False
        self.models = {"Basic": ["Front", "Back"]}
        self.next_note_id = 1000

    def fetch_review_snapshot(self, max_items: int = 20):
        return {"ok": True, "summary": {}}

    def create_deck(self, deck_name: str):
        if self.fail_create:
            raise AnkiGatewayError("not running")
        self.created_decks.append(deck_name)
        return {"ok": True, "deck": deck_name}

    def rename_deck(self, old_name: str, new_name: str):
        return {"ok": True}

    def move_cards(self, card_ids: list[int], target_deck: str):
        return {"ok": True}

    def deck_names(self):
        return ["Default"]

    def model_names(self):
        return list(self.models.keys())

    def model_field_names(self, model_name: str):
        return list(self.models.get(model_name, []))

    def create_model(self, model_name: str, fields: list[str], card_templates: list[dict[str, str]], *, css: str = ""):
        self.created_models.append(
            {
                "model_name": model_name,
                "fields": list(fields),
                "card_templates": list(card_templates),
                "css": css,
            }
        )
        self.models[model_name] = list(fields)
        return {"ok": True, "model": model_name}

    def add_notes(self, notes):
        self.added_note_batches.append(list(notes))
        for note in notes:
            model_name = note.get("modelName")
            if model_name not in self.models:
                return {"ok": False, "note_ids": [], "message": f"model was not found: {model_name}"}
            missing_fields = set((note.get("fields") or {}).keys()) - set(self.models[model_name])
            if missing_fields:
                return {
                    "ok": False,
                    "note_ids": [],
                    "message": f"fields were not found: {sorted(missing_fields)}",
                }
        note_ids = []
        for _note in notes:
            note_ids.append(self.next_note_id)
            self.next_note_id += 1
        self.added_notes.extend(notes)
        return {"ok": True, "note_ids": note_ids, "raw_result": note_ids}

    def notes_info(self, note_ids: list[int]):
        return [{"noteId": note_id, "cards": [note_id + 10000]} for note_id in note_ids]

    def cards_info(self, card_ids: list[int]):
        return [{"cardId": card_id} for card_id in card_ids]

    def open_browser(self, query: str):
        return {"ok": True, "query": query}


def _card(front="Q1", back="A1"):
    return AnkiCardDraft(
        exam_id="exam-1",
        chapter_id="chapter-1",
        front=front,
        back=back,
        deck_name="Slicead::Exam::Chapter",
        source_book_id="book-1",
        source_page=3,
    )


def test_export_cards_uses_ankiconnect_main_path():
    gateway = FakeAnkiGateway()
    service = AnkiExportService(gateway=gateway, profile_id="profile-1")

    result = service.export_cards([_card()], deck_name="Slicead::Exam::Chapter")

    assert result.ok is True
    assert result.batch.status == "exported"
    assert result.batch.export_mode == "anki_connect"
    assert result.batch.note_ids == [1000]
    assert result.batch.card_ids == [11000]
    assert gateway.created_decks == ["Slicead::Exam::Chapter"]
    assert gateway.added_notes[0]["modelName"] == "Basic"
    assert gateway.added_notes[0]["fields"] == {"Front": "Q1", "Back": "A1"}
    assert "slicead" in gateway.added_notes[0]["tags"]
    assert gateway.added_notes[0]["options"] == {"allowDuplicate": True}


def test_export_cards_creates_each_card_deck_before_add_notes():
    gateway = FakeAnkiGateway()
    service = AnkiExportService(gateway=gateway, profile_id="profile-1")
    card = _card()
    card.deck_name = "Slicead::Exam::Chapter::group 1"

    result = service.export_cards([card], deck_name="Slicead::Exam::Chapter")

    assert result.ok is True
    assert gateway.created_decks == ["Slicead::Exam::Chapter", "Slicead::Exam::Chapter::group 1"]
    assert gateway.added_notes[0]["deckName"] == "Slicead::Exam::Chapter::group 1"


def test_export_cards_keeps_repeated_cards_in_same_batch():
    gateway = FakeAnkiGateway()
    service = AnkiExportService(gateway=gateway, profile_id="profile-1")

    result = service.export_cards(
        [_card(front="Q1", back="A1"), _card(front="Q1", back="A1")],
        deck_name="Slicead::Exam::Chapter",
    )

    assert result.ok is True
    assert result.batch.card_count_exported == 2
    assert len(gateway.added_notes) == 2
    assert [note["fields"] for note in gateway.added_notes] == [
        {"Front": "Q1", "Back": "A1"},
        {"Front": "Q1", "Back": "A1"},
    ]
    assert all(note["options"] == {"allowDuplicate": True} for note in gateway.added_notes)


def test_export_cards_splits_large_add_notes_batches():
    gateway = FakeAnkiGateway()
    service = AnkiExportService(gateway=gateway, profile_id="profile-1")
    service.ADD_NOTES_CHUNK_SIZE = 2

    cards = [_card(front=f"Q{i}", back=f"A{i}") for i in range(5)]
    result = service.export_cards(cards, deck_name="Slicead::Exam::Chapter")

    assert result.ok is True
    assert result.batch.note_ids == [1000, 1001, 1002, 1003, 1004]
    assert [len(batch) for batch in gateway.added_note_batches] == [2, 2, 1]
    assert [note["fields"]["Front"] for note in gateway.added_notes] == ["Q0", "Q1", "Q2", "Q3", "Q4"]


def test_export_cards_creates_slicead_basic_model_when_basic_is_missing():
    gateway = FakeAnkiGateway()
    gateway.models = {}
    service = AnkiExportService(gateway=gateway, profile_id="profile-1")

    result = service.export_cards([_card()], deck_name="Slicead::Exam::Chapter")

    assert result.ok is True
    assert result.batch.note_model == "Slicead Basic"
    assert gateway.created_models[0]["model_name"] == "Slicead Basic"
    assert gateway.added_notes[0]["modelName"] == "Slicead Basic"
    assert gateway.added_notes[0]["fields"] == {"Front": "Q1", "Back": "A1"}
