from typing import Any, Protocol


class AnkiGatewayError(RuntimeError):
    pass


class AnkiGateway(Protocol):
    def fetch_review_snapshot(self, max_items: int = 20) -> dict[str, Any]:
        raise NotImplementedError

    def create_deck(self, deck_name: str) -> dict[str, Any]:
        raise NotImplementedError

    def rename_deck(self, old_name: str, new_name: str) -> dict[str, Any]:
        raise NotImplementedError

    def move_cards(self, card_ids: list[int], target_deck: str) -> dict[str, Any]:
        raise NotImplementedError

    def delete_decks(self, deck_names: list[str], *, cards_too: bool = True) -> dict[str, Any]:
        raise NotImplementedError

    def delete_notes(self, note_ids: list[int]) -> dict[str, Any]:
        raise NotImplementedError

    def cards_to_notes(self, card_ids: list[int]) -> list[int]:
        raise NotImplementedError

    def deck_names(self) -> list[str]:
        raise NotImplementedError

    def model_names(self) -> list[str]:
        raise NotImplementedError

    def model_field_names(self, model_name: str) -> list[str]:
        raise NotImplementedError

    def create_model(
        self,
        model_name: str,
        fields: list[str],
        card_templates: list[dict[str, str]],
        *,
        css: str = "",
    ) -> dict[str, Any]:
        raise NotImplementedError

    def add_model_field(self, model_name: str, field_name: str, index: int | None = None) -> dict[str, Any]:
        raise NotImplementedError

    def add_notes(self, notes: list[dict[str, Any]]) -> dict[str, Any]:
        raise NotImplementedError

    def update_note_fields(self, note_id: int, fields: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def find_notes(self, query: str) -> list[int]:
        raise NotImplementedError

    def find_cards(self, query: str) -> list[int]:
        raise NotImplementedError

    def notes_info(self, note_ids: list[int]) -> list[dict[str, Any]]:
        raise NotImplementedError

    def cards_info(self, card_ids: list[int]) -> list[dict[str, Any]]:
        raise NotImplementedError

    def deck_stats(self, deck_names: list[str]) -> dict[str, Any]:
        raise NotImplementedError

    def open_browser(self, query: str) -> dict[str, Any]:
        raise NotImplementedError
