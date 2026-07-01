import re
import time
from dataclasses import dataclass
from typing import Any

from slicead.application.exam.anki_gateway import AnkiGateway, AnkiGatewayError
from slicead.domain.models import AnkiCardDraft, AnkiExportBatch, AnkiExportResult
from slicead.infrastructure.anki_connect_gateway import AnkiConnectGateway


@dataclass(frozen=True)
class _NoteModelSchema:
    name: str
    kind: str
    front_field: str = "Front"
    back_field: str = "Back"
    text_field: str = "Text"
    extra_field: str = "Back Extra"


class AnkiExportService:
    """Exports confirmed cards to AnkiConnect."""

    ADD_NOTES_CHUNK_SIZE = 20
    SLICEAD_BASIC_MODEL = "Slicead Basic"
    BASIC_MODEL_CANDIDATES = ("Basic", SLICEAD_BASIC_MODEL, "基本", "基础", "基本型")
    CLOZE_MODEL_CANDIDATES = ("Cloze", "填空题", "克漏字", "完形填空")
    BASIC_FRONT_FIELD_ALIASES = ("Front", "正面", "问题", "题目", "Question")
    BASIC_BACK_FIELD_ALIASES = ("Back", "背面", "答案", "回答", "Answer")
    CLOZE_TEXT_FIELD_ALIASES = ("Text", "正文", "内容", "填空", "Cloze")
    CLOZE_EXTRA_FIELD_ALIASES = ("Back Extra", "Extra", "补充", "背面额外", "解析")

    def __init__(
        self,
        gateway: AnkiGateway | None = None,
        *,
        profile_id: str = "__guest__",
    ):
        self.gateway = gateway or AnkiConnectGateway()
        self.profile_id = str(profile_id or "__guest__").strip() or "__guest__"

    def normalize_cards(self, cards: list[AnkiCardDraft], *, deck_name: str) -> list[AnkiCardDraft]:
        clean_deck = str(deck_name or "").strip()
        normalized: list[AnkiCardDraft] = []
        for item in list(cards or []):
            draft = self._coerce_card(item)
            if not draft:
                continue
            draft.front = self._clean_text(draft.front)
            draft.back = self._clean_text(draft.back)
            if not draft.front or not draft.back:
                continue
            draft.deck_name = str(draft.deck_name or clean_deck or "Slicead").strip()
            draft.card_type = self._normalize_card_type(draft.card_type)
            draft.tags = self._normalize_tags([*list(draft.tags or []), "slicead", draft.exam_id, draft.chapter_id])
            normalized.append(draft)
        return normalized

    def check_connectivity(self) -> dict[str, Any]:
        try:
            deck_names = self.gateway.deck_names()
            return {
                "ok": True,
                "deck_count": len(deck_names),
                "deck_names": deck_names,
                "message": "AnkiConnect is available.",
            }
        except Exception as exc:
            return {
                "ok": False,
                "deck_count": 0,
                "deck_names": [],
                "error": str(exc),
                "message": self._format_connect_error(exc),
            }

    def export_cards(
        self,
        cards: list[AnkiCardDraft],
        *,
        deck_name: str,
    ) -> AnkiExportResult:
        clean_deck = str(deck_name or "").strip() or "Slicead"
        normalized_cards = self.normalize_cards(cards, deck_name=clean_deck)
        batch = self._new_batch(normalized_cards, clean_deck)
        batch.status = "exporting"
        if not normalized_cards:
            batch.status = "failed"
            batch.error = "No valid Anki cards to export."
            return AnkiExportResult(ok=False, batch=batch, message=batch.error)

        try:
            return self._export_to_ankiconnect(normalized_cards, batch)
        except Exception as exc:
            batch.status = "failed"
            batch.error = self._format_connect_error(exc)
            batch.card_count_failed = len(normalized_cards)
            return AnkiExportResult(
                ok=False,
                batch=batch,
                failed_cards=[{"draft_id": card.draft_id, "error": batch.error} for card in normalized_cards],
                message=batch.error,
            )

    def open_export_in_anki(self, batch: AnkiExportBatch) -> dict[str, Any]:
        query = self._batch_query(batch)
        try:
            return self.gateway.open_browser(query)
        except Exception as exc:
            return {
                "ok": False,
                "query": query,
                "error": str(exc),
                "message": self._format_connect_error(exc),
            }

    def _export_to_ankiconnect(self, cards: list[AnkiCardDraft], batch: AnkiExportBatch) -> AnkiExportResult:
        self._ensure_decks_exist(cards, batch.deck_name)
        model_names = []
        try:
            model_names = self.gateway.model_names()
        except Exception:
            model_names = []
        note_models = self._resolve_note_models(cards, model_names)
        notes: list[dict[str, Any]] = []
        used_model_names: list[str] = []
        for card in cards:
            note_model = self._note_model_for_card(card, note_models)
            if note_model.name not in used_model_names:
                used_model_names.append(note_model.name)
            notes.append(self._card_to_note(card, note_model=note_model))
        batch.note_model = " + ".join(used_model_names) if used_model_names else self.SLICEAD_BASIC_MODEL

        add_result = self._add_notes_in_chunks(notes)
        if isinstance(add_result, dict) and not bool(add_result.get("ok", True)) and not add_result.get("note_ids"):
            message = str(add_result.get("message", "Failed to add Anki notes."))
            raise AnkiGatewayError(message)

        note_ids = self._extract_note_ids(add_result)
        card_ids = self._cards_for_notes(note_ids)
        exported_count = len(note_ids)
        failed_count = max(0, len(cards) - exported_count)
        batch.note_ids = note_ids
        batch.card_ids = card_ids
        batch.card_count_exported = exported_count
        batch.card_count_failed = failed_count
        batch.exported_at = time.time()
        batch.status = "exported" if failed_count == 0 else "partial_failed"
        batch.error = "" if failed_count == 0 else f"{failed_count} cards failed to export."

        failed_cards = []
        if failed_count:
            exported_keys = set(note_ids)
            raw_result = add_result.get("raw_result", []) if isinstance(add_result, dict) else []
            for index, card in enumerate(cards):
                raw_id = raw_result[index] if index < len(raw_result) else None
                try:
                    raw_int = int(raw_id) if raw_id is not None else 0
                except Exception:
                    raw_int = 0
                if raw_int <= 0 or raw_int not in exported_keys:
                    failed_cards.append({"draft_id": card.draft_id, "error": "AnkiConnect did not return a note id."})

        return AnkiExportResult(
            ok=failed_count == 0,
            batch=batch,
            exported_cards=cards[:exported_count] if exported_count else [],
            failed_cards=failed_cards,
            message=self._format_export_message(exported_count),
            open_actions=[self._open_browser_action(batch)] if exported_count else [],
        )

    def _add_notes_in_chunks(self, notes: list[dict[str, Any]]) -> dict[str, Any]:
        normalized_notes = [dict(item) for item in list(notes or []) if isinstance(item, dict)]
        if not normalized_notes:
            return {"ok": False, "note_ids": [], "raw_result": [], "message": "No Anki notes to add."}

        chunk_size = max(1, int(self.ADD_NOTES_CHUNK_SIZE or 20))
        if len(normalized_notes) <= chunk_size:
            result = self.gateway.add_notes(normalized_notes)
            if isinstance(result, dict):
                return dict(result)
            return {
                "ok": False,
                "note_ids": [],
                "raw_result": [],
                "message": "Invalid Anki addNotes result.",
            }

        note_ids: list[int] = []
        raw_result: list[Any] = []
        errors: list[str] = []
        for start in range(0, len(normalized_notes), chunk_size):
            chunk = normalized_notes[start : start + chunk_size]
            result = self.gateway.add_notes(chunk)
            if not isinstance(result, dict):
                errors.append("Invalid Anki addNotes result.")
                raw_result.extend([None] * (len(normalized_notes) - len(raw_result)))
                break

            chunk_note_ids = self._extract_note_ids(result)
            chunk_raw = result.get("raw_result")
            if isinstance(chunk_raw, list):
                chunk_raw_values: list[Any] = list(chunk_raw[: len(chunk)])
            else:
                chunk_raw_values: list[Any] = list(chunk_note_ids[: len(chunk)])
            if len(chunk_raw_values) < len(chunk):
                chunk_raw_values.extend([None] * (len(chunk) - len(chunk_raw_values)))

            note_ids.extend(chunk_note_ids)
            raw_result.extend(chunk_raw_values)

            if not bool(result.get("ok", True)):
                message = str(result.get("message") or result.get("error") or "Failed to add Anki notes.")
                errors.append(message)
                if not chunk_note_ids:
                    raw_result.extend([None] * (len(normalized_notes) - len(raw_result)))
                    break

        failed_count = max(0, len(normalized_notes) - len(note_ids))
        ok = failed_count == 0 and not errors
        message = (
            f"已写入 {len(note_ids)} 条 Anki note"
            if note_ids
            else (errors[0] if errors else "未写入任何 Anki note")
        )
        return {
            "ok": ok,
            "note_ids": note_ids,
            "failed_count": failed_count,
            "raw_result": raw_result,
            "error": "；".join(error for error in errors if error),
            "message": message,
        }

    def _format_export_message(self, exported_count: int) -> str:
        return (
            f"Exported {int(exported_count or 0)} Anki cards."
            if int(exported_count or 0) > 0
            else "No Anki cards were exported."
        )

    def _ensure_decks_exist(self, cards: list[AnkiCardDraft], batch_deck_name: str) -> None:
        deck_names: list[str] = []
        seen: set[str] = set()
        for raw_name in [batch_deck_name, *(card.deck_name for card in list(cards or []))]:
            deck_name = str(raw_name or "").strip()
            if not deck_name or deck_name in seen:
                continue
            seen.add(deck_name)
            deck_names.append(deck_name)

        if not deck_names:
            deck_names = ["Slicead"]

        for deck_name in deck_names:
            create_result = self.gateway.create_deck(deck_name)
            if isinstance(create_result, dict) and not bool(create_result.get("ok", True)):
                raise AnkiGatewayError(str(create_result.get("message", "Failed to create Anki deck.")))

    def _resolve_note_models(
        self,
        cards: list[AnkiCardDraft],
        model_names: list[str],
    ) -> dict[str, _NoteModelSchema | None]:
        has_cloze_cards = any(card.card_type == "cloze" for card in cards)
        has_basic_cards = any(card.card_type != "cloze" for card in cards)

        cloze_model = None
        if has_cloze_cards:
            cloze_model = self._find_named_model_schema(model_names, self.CLOZE_MODEL_CANDIDATES, kind="cloze")

        basic_model = None
        needs_basic_model = has_basic_cards or (has_cloze_cards and cloze_model is None)
        if needs_basic_model:
            basic_model = self._find_named_model_schema(model_names, self.BASIC_MODEL_CANDIDATES, kind="basic")
            if basic_model is None:
                basic_model = self._ensure_slicead_basic_model(model_names)
            if basic_model is None:
                basic_model = self._find_compatible_model_schema(model_names, kind="basic")

        if needs_basic_model and basic_model is None:
            raise AnkiGatewayError(
                "No compatible Anki Basic note model was found, and Slicead could not create one."
            )
        if has_cloze_cards and cloze_model is None and basic_model is None:
            raise AnkiGatewayError("No compatible Anki note model was found for cloze cards.")
        return {"basic": basic_model, "cloze": cloze_model}

    def _note_model_for_card(
        self,
        card: AnkiCardDraft,
        note_models: dict[str, _NoteModelSchema | None],
    ) -> _NoteModelSchema:
        if card.card_type == "cloze":
            cloze_model = note_models.get("cloze")
            if cloze_model is not None:
                return cloze_model
        basic_model = note_models.get("basic")
        if basic_model is not None:
            return basic_model
        cloze_model = note_models.get("cloze")
        if cloze_model is not None:
            return cloze_model
        raise AnkiGatewayError("No compatible Anki note model is available.")

    def _find_named_model_schema(
        self,
        model_names: list[str],
        candidates: tuple[str, ...],
        *,
        kind: str,
    ) -> _NoteModelSchema | None:
        available = {str(name or "").strip(): str(name or "").strip() for name in model_names if str(name or "").strip()}
        for candidate in candidates:
            name = available.get(candidate)
            if not name:
                continue
            schema = self._schema_from_model_fields(name, kind)
            if schema is not None:
                return schema
            if kind == "basic" and candidate in {"Basic", self.SLICEAD_BASIC_MODEL}:
                return _NoteModelSchema(name=name, kind="basic")
            if kind == "cloze" and candidate == "Cloze":
                return _NoteModelSchema(name=name, kind="cloze")
        return None

    def _find_compatible_model_schema(self, model_names: list[str], *, kind: str) -> _NoteModelSchema | None:
        available = []
        seen: set[str] = set()
        for raw_name in model_names:
            name = str(raw_name or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            available.append(name)
        available.sort(key=lambda name: (self._looks_like_reversed_model(name), name.lower()))
        for name in available:
            schema = self._schema_from_model_fields(name, kind)
            if schema is not None:
                return schema
        return None

    def _schema_from_model_fields(self, model_name: str, kind: str) -> _NoteModelSchema | None:
        fields = self._model_field_names(model_name)
        if not fields:
            return None
        if kind == "cloze":
            text_field = self._pick_field(fields, self.CLOZE_TEXT_FIELD_ALIASES)
            if not text_field:
                return None
            extra_field = self._pick_field(fields, self.CLOZE_EXTRA_FIELD_ALIASES)
            return _NoteModelSchema(
                name=model_name,
                kind="cloze",
                text_field=text_field,
                extra_field=extra_field or "",
            )

        front_field = self._pick_field(fields, self.BASIC_FRONT_FIELD_ALIASES)
        back_field = self._pick_field(fields, self.BASIC_BACK_FIELD_ALIASES)
        if not front_field or not back_field:
            return None
        return _NoteModelSchema(
            name=model_name,
            kind="basic",
            front_field=front_field,
            back_field=back_field,
        )

    def _ensure_slicead_basic_model(self, model_names: list[str]) -> _NoteModelSchema | None:
        if self.SLICEAD_BASIC_MODEL in {str(name or "").strip() for name in model_names}:
            return _NoteModelSchema(name=self.SLICEAD_BASIC_MODEL, kind="basic")
        create_model = getattr(self.gateway, "create_model", None)
        if not callable(create_model):
            return None
        result = create_model(
            self.SLICEAD_BASIC_MODEL,
            ["Front", "Back"],
            [
                {
                    "Name": "Card 1",
                    "Front": "{{Front}}",
                    "Back": "{{FrontSide}}<hr id=answer>{{Back}}",
                }
            ],
            css=(
                ".card { font-family: arial; font-size: 20px; "
                "text-align: left; color: black; background-color: white; }"
            ),
        )
        if isinstance(result, dict) and not bool(result.get("ok", True)):
            message = str(result.get("message") or result.get("error") or "").lower()
            if "exist" not in message and "already" not in message:
                return None
        return _NoteModelSchema(name=self.SLICEAD_BASIC_MODEL, kind="basic")

    def _model_field_names(self, model_name: str) -> list[str]:
        field_names = getattr(self.gateway, "model_field_names", None)
        if not callable(field_names):
            return []
        try:
            fields = field_names(model_name)
        except Exception:
            return []
        if not isinstance(fields, list):
            return []
        return [str(field or "").strip() for field in fields if str(field or "").strip()]

    def _pick_field(self, fields: list[str], aliases: tuple[str, ...]) -> str:
        exact = {field: field for field in fields}
        folded = {field.strip().lower(): field for field in fields}
        for alias in aliases:
            if alias in exact:
                return exact[alias]
        for alias in aliases:
            field = folded.get(alias.strip().lower())
            if field:
                return field
        return ""

    def _looks_like_reversed_model(self, model_name: str) -> bool:
        clean = str(model_name or "").strip().lower()
        return "reverse" in clean or "reversed" in clean or "反向" in clean

    def _card_to_note(
        self,
        card: AnkiCardDraft,
        *,
        note_model: _NoteModelSchema,
    ) -> dict[str, Any]:
        tags = self._normalize_tags(card.tags)
        if note_model.kind == "cloze" and card.card_type == "cloze":
            fields = {
                note_model.text_field: card.front,
            }
            if note_model.extra_field:
                fields[note_model.extra_field] = card.back
        else:
            fields = {
                note_model.front_field: card.front,
                note_model.back_field: card.back,
            }
        return {
            "deckName": card.deck_name,
            "modelName": note_model.name,
            "fields": fields,
            "tags": tags,
            "options": {
                "allowDuplicate": True,
            },
        }

    def _cards_for_notes(self, note_ids: list[int]) -> list[int]:
        card_ids: list[int] = []
        try:
            infos = self.gateway.notes_info(note_ids)
        except Exception:
            infos = []
        for info in infos:
            raw_cards = info.get("cards") if isinstance(info, dict) else []
            for raw_id in raw_cards if isinstance(raw_cards, list) else []:
                try:
                    card_id = int(raw_id)
                except Exception:
                    continue
                if card_id > 0:
                    card_ids.append(card_id)
        return card_ids

    def _extract_note_ids(self, result: Any) -> list[int]:
        raw_ids = result.get("note_ids", []) if isinstance(result, dict) else []
        note_ids: list[int] = []
        for raw_id in raw_ids if isinstance(raw_ids, list) else []:
            try:
                note_id = int(raw_id)
            except Exception:
                continue
            if note_id > 0:
                note_ids.append(note_id)
        return note_ids

    def _new_batch(self, cards: list[AnkiCardDraft], deck_name: str) -> AnkiExportBatch:
        first = cards[0] if cards else AnkiCardDraft()
        now = time.time()
        return AnkiExportBatch(
            profile_id=self.profile_id,
            exam_id=str(first.exam_id or ""),
            chapter_id=str(first.chapter_id or ""),
            deck_name=str(deck_name or first.deck_name or "Slicead"),
            card_count_requested=len(cards),
            card_count_drafted=len(cards),
            created_at=now,
        )

    def _batch_query(self, batch: AnkiExportBatch) -> str:
        tags = self._normalize_tags(["slicead", batch.exam_id, batch.chapter_id])
        return " ".join(f"tag:{tag}" for tag in tags if tag)

    def _open_browser_action(self, batch: AnkiExportBatch) -> dict[str, Any]:
        return {"type": "open_anki_browser", "query": self._batch_query(batch)}

    def _coerce_card(self, item: Any) -> AnkiCardDraft | None:
        if isinstance(item, AnkiCardDraft):
            return AnkiCardDraft(**item.__dict__)
        if isinstance(item, dict):
            try:
                return AnkiCardDraft(**{key: value for key, value in item.items() if key in AnkiCardDraft.__dataclass_fields__})
            except Exception:
                return None
        return None

    def _normalize_tags(self, tags: list[Any]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for tag in list(tags or []):
            clean = re.sub(r"[^0-9a-zA-Z_\-\u4e00-\u9fff]", "_", str(tag or "").strip())
            clean = clean.strip("_")
            if not clean or clean in seen:
                continue
            seen.add(clean)
            normalized.append(clean)
        return normalized

    def _normalize_card_type(self, value: str) -> str:
        clean = str(value or "basic").strip().lower()
        if clean not in {"basic", "cloze", "qa", "concept", "mistake_review"}:
            clean = "basic"
        return clean

    def _clean_text(self, text: str) -> str:
        return str(text or "").strip()

    def _format_connect_error(self, exc: Exception) -> str:
        raw = str(exc or "").strip()
        if not raw:
            raw = "unknown error"
        return f"AnkiConnect unavailable: {raw}"
