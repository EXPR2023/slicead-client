import json
import socket
import time
from typing import Any
from urllib import error, parse, request

from slicead.application.exam.anki_gateway import AnkiGateway, AnkiGatewayError


class AnkiConnectGatewayError(AnkiGatewayError):
    pass


class AnkiConnectGateway(AnkiGateway):
    ADD_NOTES_MIN_TIMEOUT_SECONDS = 15.0
    ADD_NOTES_PER_NOTE_TIMEOUT_SECONDS = 0.15
    ADD_NOTES_MAX_TIMEOUT_SECONDS = 60.0

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8765",
        *,
        timeout_seconds: float = 2.5,
        version: int = 6,
    ):
        self.base_url = str(base_url or "http://127.0.0.1:8765").strip()
        self.timeout_seconds = float(timeout_seconds if timeout_seconds and timeout_seconds > 0 else 2.5)
        self.version = int(version if version and version > 0 else 6)

    def _post_no_raise(self, action: str, params: dict[str, Any] | None = None) -> tuple[bool, Any, str]:
        clean_action = str(action or "").strip()
        if not clean_action:
            return False, None, "AnkiConnect action 不能为空"

        payload = {
            "action": clean_action,
            "version": self.version,
            "params": dict(params) if isinstance(params, dict) else {},
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = request.Request(
            self.base_url,
            data=body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        timeout_seconds = self._timeout_for_action(clean_action, payload["params"])
        preflight_error = self._preflight_local_connection_error(timeout_seconds)
        if preflight_error:
            return False, None, preflight_error

        try:
            with request.urlopen(req, timeout=timeout_seconds) as response:
                raw = response.read().decode("utf-8", errors="replace")
        except (TimeoutError, socket.timeout) as exc:
            return False, None, self._format_timeout_message(clean_action, exc, timeout_seconds=timeout_seconds)
        except error.URLError as exc:
            reason = getattr(exc, "reason", None)
            if isinstance(reason, ConnectionRefusedError):
                return (
                    False,
                    None,
                    self._format_connection_refused_message(parse.urlparse(self.base_url).port or 8765),
                )
            if isinstance(reason, (TimeoutError, socket.timeout)):
                return False, None, self._format_timeout_message(clean_action, reason, timeout_seconds=timeout_seconds)
            if self._looks_like_timeout(exc):
                return False, None, self._format_timeout_message(clean_action, exc, timeout_seconds=timeout_seconds)
            return False, None, f"连接 AnkiConnect 失败: {exc}"
        except Exception as exc:
            if self._looks_like_timeout(exc):
                return False, None, self._format_timeout_message(clean_action, exc, timeout_seconds=timeout_seconds)
            return False, None, f"请求 AnkiConnect 失败: {exc}"

        try:
            decoded = json.loads(raw)
        except Exception as exc:
            return False, None, f"AnkiConnect 返回了无效 JSON: {exc}"

        if not isinstance(decoded, dict):
            return False, None, "AnkiConnect 返回格式无效"

        if "error" not in decoded or "result" not in decoded:
            return False, None, "AnkiConnect 返回缺少 result/error 字段"

        remote_error = decoded.get("error")
        if remote_error:
            return False, None, str(remote_error)

        return True, decoded.get("result"), ""

    def _preflight_local_connection_error(self, timeout_seconds: float) -> str:
        if not self._should_preflight_connection():
            return ""

        parsed = parse.urlparse(self.base_url)
        host = str(parsed.hostname or "").strip().lower()
        if host not in {"127.0.0.1", "localhost", "::1"}:
            return ""

        scheme = str(parsed.scheme or "http").strip().lower()
        if scheme not in {"http", "https"}:
            return ""

        port = int(parsed.port or (443 if scheme == "https" else 80))
        timeout = max(0.05, min(float(timeout_seconds or self.timeout_seconds or 2.5), 1.0))
        refused_codes: list[int] = []
        for family, address in self._local_socket_targets(host, port):
            code = self._tcp_connect_ex(family, address, timeout)
            if code == 0:
                return ""
            if self._is_connection_refused_code(code):
                refused_codes.append(code)

        if refused_codes:
            return self._format_connection_refused_message(port)
        return ""

    @staticmethod
    def _should_preflight_connection() -> bool:
        return getattr(request.urlopen, "__module__", "") == "urllib.request"

    @staticmethod
    def _local_socket_targets(host: str, port: int) -> list[tuple[int, tuple[Any, ...]]]:
        if host == "::1":
            return [(socket.AF_INET6, ("::1", port, 0, 0))]
        if host == "localhost":
            return [
                (socket.AF_INET, ("127.0.0.1", port)),
                (socket.AF_INET6, ("::1", port, 0, 0)),
            ]
        return [(socket.AF_INET, (host, port))]

    @staticmethod
    def _tcp_connect_ex(family: int, address: tuple[Any, ...], timeout_seconds: float) -> int:
        try:
            with socket.socket(family, socket.SOCK_STREAM) as sock:
                sock.settimeout(timeout_seconds)
                return int(sock.connect_ex(address))
        except Exception:
            return -1

    @staticmethod
    def _is_connection_refused_code(code: int) -> bool:
        return int(code) in {61, 10061, 111}

    @staticmethod
    def _format_connection_refused_message(port: int = 8765) -> str:
        return (
            f"连接 AnkiConnect 失败（连接被拒绝，端口 {int(port or 8765)} 未响应）。"
            "请确认 Anki 已启动，且已安装并启用 AnkiConnect 插件。"
        )

    def _timeout_for_action(self, action: str, params: dict[str, Any] | None = None) -> float:
        base_timeout = max(0.1, float(self.timeout_seconds or 2.5))
        if str(action or "").strip() != "addNotes":
            return base_timeout

        raw_notes = params.get("notes") if isinstance(params, dict) else []
        note_count = len(raw_notes) if isinstance(raw_notes, list) else 0
        dynamic_timeout = (
            self.ADD_NOTES_MIN_TIMEOUT_SECONDS
            + max(0, note_count - 1) * self.ADD_NOTES_PER_NOTE_TIMEOUT_SECONDS
        )
        return max(base_timeout, min(self.ADD_NOTES_MAX_TIMEOUT_SECONDS, dynamic_timeout))

    def _format_timeout_message(
        self,
        action: str,
        exc: Exception | str | None = None,
        *,
        timeout_seconds: float | None = None,
    ) -> str:
        detail = str(exc or "").strip()
        suffix = f" detail={detail}" if detail else ""
        clean_action = str(action or "").strip() or "unknown"
        clean_timeout = float(timeout_seconds if timeout_seconds and timeout_seconds > 0 else self.timeout_seconds)
        return (
            f"AnkiConnect action {clean_action} 请求超时（超过 {clean_timeout:g} 秒）。"
            "请确认 Anki 未卡住、AnkiConnect 插件已启用，或稍后重试/减少本次写入卡片数量。"
            f"{suffix}"
        )

    @staticmethod
    def _looks_like_timeout(exc: Exception | str | None) -> bool:
        text = str(exc or "").lower()
        return "timed out" in text or "timeout" in text

    def _post(self, action: str, params: dict[str, Any] | None = None) -> Any:
        ok, result, message = self._post_no_raise(action, params)
        if not ok:
            raise AnkiConnectGatewayError(str(message or "AnkiConnect 请求失败"))

        return result

    @staticmethod
    def _clean_deck_names(raw_decks: Any, max_items: int) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        names = raw_decks if isinstance(raw_decks, list) else []
        for name in names:
            clean_name = str(name or "").strip()
            if not clean_name:
                continue
            rows.append({"name": clean_name})
            if len(rows) >= max(1, int(max_items or 20)):
                break
        return rows

    @staticmethod
    def _coerce_int(value: Any, default: int = 0) -> int:
        try:
            return int(value)
        except Exception:
            return int(default)

    @staticmethod
    def _is_unsupported_action_error(exc: Exception) -> bool:
        text = str(exc or "").strip().lower()
        return (
            "unsupported action" in text
            or "unknown action" in text
            or "not supported" in text
        )

    def _post_optional(self, action: str, *, default: Any, params: dict[str, Any] | None = None) -> tuple[Any, str]:
        ok, result, message = self._post_no_raise(action, params)
        if ok:
            return result, ""
        if self._is_unsupported_action_error(Exception(message)):
            return default, ""
        return default, str(message or "")

    def fetch_review_snapshot(self, max_items: int = 20) -> dict[str, Any]:
        clean_max_items = max(1, min(int(max_items or 20), 100))
        ok, deck_names_raw, error_message = self._post_no_raise("deckNames", {})
        if not ok:
            return {
                "ok": False,
                "source": "anki_connect",
                "fetched_at": float(time.time()),
                "summary": {},
                "deck_meta": [],
                "error": str(error_message or "读取牌组列表失败"),
                "message": str(error_message or "读取牌组列表失败"),
            }
        deck_meta = self._clean_deck_names(deck_names_raw, clean_max_items)

        reviewed_raw, reviewed_error = self._post_optional("getNumCardsReviewedToday", default=0, params={})
        total_raw, total_error = self._post_optional("getNumCardsTotal", default=-1, params={})
        reviewed_today = self._coerce_int(reviewed_raw, default=0)
        total_cards = self._coerce_int(total_raw, default=-1)

        warnings: list[str] = []
        if reviewed_error:
            warnings.append(f"今日复习统计不可用: {reviewed_error}")
        if total_error:
            warnings.append(f"总卡片统计不可用: {total_error}")

        summary = {
            "deck_count": len(deck_meta),
            "reviewed_today": reviewed_today,
            "total_cards": total_cards,
        }
        message = f"已从 AnkiConnect 读取快照（牌组 {len(deck_meta)} 个，今日复习 {reviewed_today} 张）"
        if warnings:
            message = f"{message}；部分统计已降级"
        return {
            "ok": True,
            "source": "anki_connect",
            "fetched_at": float(time.time()),
            "summary": summary,
            "deck_meta": deck_meta,
            "error": "；".join(warnings),
            "message": message,
        }

    def create_deck(self, deck_name: str) -> dict[str, Any]:
        clean_name = str(deck_name or "").strip()
        if not clean_name:
            return {
                "ok": False,
                "deck": "",
                "error": "牌组名称不能为空",
                "message": "牌组名称不能为空",
            }
        ok, _result, error_message = self._post_no_raise("createDeck", {"deck": clean_name})
        if not ok:
            return {
                "ok": False,
                "deck": clean_name,
                "error": str(error_message or "创建牌组失败"),
                "message": str(error_message or "创建牌组失败"),
            }
        return {
            "ok": True,
            "deck": clean_name,
            "error": "",
            "message": f"已创建牌组：{clean_name}",
        }

    def rename_deck(self, old_name: str, new_name: str) -> dict[str, Any]:
        clean_old_name = str(old_name or "").strip()
        clean_new_name = str(new_name or "").strip()
        if not clean_old_name or not clean_new_name:
            return {
                "ok": False,
                "old_deck": clean_old_name,
                "new_deck": clean_new_name,
                "error": "重命名牌组时 old_name/new_name 均不能为空",
                "message": "重命名牌组时 old_name/new_name 均不能为空",
            }
        ok, _result, error_message = self._post_no_raise("renameDeck", {"deck": clean_old_name, "newDeck": clean_new_name})
        if not ok:
            return {
                "ok": False,
                "old_deck": clean_old_name,
                "new_deck": clean_new_name,
                "error": str(error_message or "重命名牌组失败"),
                "message": str(error_message or "重命名牌组失败"),
            }
        return {
            "ok": True,
            "old_deck": clean_old_name,
            "new_deck": clean_new_name,
            "error": "",
            "message": f"已重命名牌组：{clean_old_name} -> {clean_new_name}",
        }

    def move_cards(self, card_ids: list[int], target_deck: str) -> dict[str, Any]:
        clean_target_deck = str(target_deck or "").strip()
        if not clean_target_deck:
            return {
                "ok": False,
                "moved_count": 0,
                "target_deck": "",
                "error": "目标牌组不能为空",
                "message": "目标牌组不能为空",
            }

        normalized_card_ids: list[int] = []
        for raw_id in card_ids if isinstance(card_ids, list) else []:
            try:
                card_id = int(raw_id)
            except Exception:
                continue
            if card_id > 0:
                normalized_card_ids.append(card_id)

        if not normalized_card_ids:
            return {
                "ok": False,
                "moved_count": 0,
                "target_deck": clean_target_deck,
                "error": "缺少可移动的 card_ids",
                "message": "缺少可移动的 card_ids",
            }

        ok, _result, error_message = self._post_no_raise("changeDeck", {"cards": normalized_card_ids, "deck": clean_target_deck})
        if not ok:
            return {
                "ok": False,
                "moved_count": 0,
                "target_deck": clean_target_deck,
                "error": str(error_message or "移动卡片失败"),
                "message": str(error_message or "移动卡片失败"),
            }
        return {
            "ok": True,
            "moved_count": len(normalized_card_ids),
            "target_deck": clean_target_deck,
            "error": "",
            "message": f"已移动 {len(normalized_card_ids)} 张卡片到牌组 {clean_target_deck}",
        }

    def delete_decks(self, deck_names: list[str], *, cards_too: bool = True) -> dict[str, Any]:
        normalized_names: list[str] = []
        seen: set[str] = set()
        for raw_name in deck_names if isinstance(deck_names, list) else []:
            name = str(raw_name or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            normalized_names.append(name)
        if not normalized_names:
            return {
                "ok": False,
                "deleted_count": 0,
                "deck_names": [],
                "cards_too": bool(cards_too),
                "error": "缺少要删除的 Anki 牌组名称",
                "message": "缺少要删除的 Anki 牌组名称",
            }

        ok, _result, error_message = self._post_no_raise(
            "deleteDecks",
            {"decks": normalized_names, "cardsToo": bool(cards_too)},
        )
        if not ok:
            return {
                "ok": False,
                "deleted_count": 0,
                "deck_names": normalized_names,
                "cards_too": bool(cards_too),
                "error": str(error_message or "删除 Anki 牌组失败"),
                "message": str(error_message or "删除 Anki 牌组失败"),
            }
        return {
            "ok": True,
            "deleted_count": len(normalized_names),
            "deck_names": normalized_names,
            "cards_too": bool(cards_too),
            "error": "",
            "message": f"已删除 {len(normalized_names)} 个 Anki 牌组",
        }

    def delete_notes(self, note_ids: list[int]) -> dict[str, Any]:
        normalized_note_ids = self._normalize_positive_ids(note_ids)
        if not normalized_note_ids:
            return {
                "ok": False,
                "deleted_count": 0,
                "note_ids": [],
                "error": "缺少要删除的 Anki note_ids",
                "message": "缺少要删除的 Anki note_ids",
            }

        ok, _result, error_message = self._post_no_raise("deleteNotes", {"notes": normalized_note_ids})
        if not ok:
            return {
                "ok": False,
                "deleted_count": 0,
                "note_ids": normalized_note_ids,
                "error": str(error_message or "删除 Anki notes 失败"),
                "message": str(error_message or "删除 Anki notes 失败"),
            }
        return {
            "ok": True,
            "deleted_count": len(normalized_note_ids),
            "note_ids": normalized_note_ids,
            "error": "",
            "message": f"已删除 {len(normalized_note_ids)} 条 Anki note",
        }

    def cards_to_notes(self, card_ids: list[int]) -> list[int]:
        normalized_card_ids = self._normalize_positive_ids(card_ids)
        if not normalized_card_ids:
            return []
        result = self._post("cardsToNotes", {"cards": normalized_card_ids})
        return self._normalize_positive_ids(result)

    def deck_names(self) -> list[str]:
        result = self._post("deckNames", {})
        if not isinstance(result, list):
            return []
        return [str(item).strip() for item in result if str(item).strip()]

    def model_names(self) -> list[str]:
        result = self._post("modelNames", {})
        if not isinstance(result, list):
            return []
        return [str(item).strip() for item in result if str(item).strip()]

    def model_field_names(self, model_name: str) -> list[str]:
        clean_name = str(model_name or "").strip()
        if not clean_name:
            return []
        result = self._post("modelFieldNames", {"modelName": clean_name})
        if not isinstance(result, list):
            return []
        return [str(item).strip() for item in result if str(item).strip()]

    def add_model_field(self, model_name: str, field_name: str, index: int | None = None) -> dict[str, Any]:
        clean_model = str(model_name or "").strip()
        clean_field = str(field_name or "").strip()
        if not clean_model or not clean_field:
            return {
                "ok": False,
                "model": clean_model,
                "field": clean_field,
                "error": "Anki note model name and field name are required.",
                "message": "Anki note model name and field name are required.",
            }

        params: dict[str, Any] = {"modelName": clean_model, "fieldName": clean_field}
        if index is not None:
            try:
                clean_index = int(index)
            except Exception:
                clean_index = -1
            if clean_index >= 0:
                params["index"] = clean_index

        ok, result, error_message = self._post_no_raise("modelFieldAdd", params)
        if not ok:
            return {
                "ok": False,
                "model": clean_model,
                "field": clean_field,
                "error": str(error_message or "Failed to add Anki note model field."),
                "message": str(error_message or "Failed to add Anki note model field."),
            }
        return {
            "ok": True,
            "model": clean_model,
            "field": clean_field,
            "index": params.get("index"),
            "result": result,
            "error": "",
            "message": f"Added field {clean_field} to Anki note model: {clean_model}",
        }

    def create_model(
        self,
        model_name: str,
        fields: list[str],
        card_templates: list[dict[str, str]],
        *,
        css: str = "",
    ) -> dict[str, Any]:
        clean_name = str(model_name or "").strip()
        clean_fields: list[str] = []
        seen_fields: set[str] = set()
        for raw_field in fields if isinstance(fields, list) else []:
            field = str(raw_field or "").strip()
            if not field or field in seen_fields:
                continue
            seen_fields.add(field)
            clean_fields.append(field)

        clean_templates: list[dict[str, str]] = []
        for index, raw_template in enumerate(card_templates if isinstance(card_templates, list) else []):
            if not isinstance(raw_template, dict):
                continue
            template = {
                "Name": str(raw_template.get("Name") or raw_template.get("name") or f"Card {index + 1}").strip(),
                "Front": str(raw_template.get("Front") or raw_template.get("front") or "").strip(),
                "Back": str(raw_template.get("Back") or raw_template.get("back") or "").strip(),
            }
            if not template["Front"] or not template["Back"]:
                continue
            clean_templates.append(template)

        if not clean_name or not clean_fields or not clean_templates:
            return {
                "ok": False,
                "model": clean_name,
                "error": "Anki note model name, fields and templates are required.",
                "message": "Anki note model name, fields and templates are required.",
            }

        params = {
            "modelName": clean_name,
            "inOrderFields": clean_fields,
            "css": str(css or ""),
            "cardTemplates": clean_templates,
        }
        ok, result, error_message = self._post_no_raise("createModel", params)
        if not ok:
            return {
                "ok": False,
                "model": clean_name,
                "error": str(error_message or "Failed to create Anki note model."),
                "message": str(error_message or "Failed to create Anki note model."),
            }
        return {
            "ok": True,
            "model": clean_name,
            "result": result,
            "error": "",
            "message": f"Created Anki note model: {clean_name}",
        }

    def add_notes(self, notes: list[dict[str, Any]]) -> dict[str, Any]:
        normalized_notes = [dict(item) for item in list(notes or []) if isinstance(item, dict)]
        if not normalized_notes:
            return {
                "ok": False,
                "note_ids": [],
                "error": "缺少可写入的 Anki note",
                "message": "缺少可写入的 Anki note",
            }
        ok, result, error_message = self._post_no_raise("addNotes", {"notes": normalized_notes})
        if not ok:
            return {
                "ok": False,
                "note_ids": [],
                "error": str(error_message or "写入 Anki note 失败"),
                "message": str(error_message or "写入 Anki note 失败"),
            }
        raw_ids = result if isinstance(result, list) else []
        note_ids: list[int] = []
        failed_count = 0
        for raw_id in raw_ids:
            try:
                note_id = int(raw_id)
            except Exception:
                note_id = 0
            if note_id > 0:
                note_ids.append(note_id)
            else:
                failed_count += 1
        ok_value = bool(note_ids) and failed_count == 0
        return {
            "ok": ok_value,
            "note_ids": note_ids,
            "failed_count": failed_count,
            "raw_result": raw_ids,
            "error": "" if ok_value else f"{failed_count} 条 note 写入失败",
            "message": f"已写入 {len(note_ids)} 条 Anki note" if note_ids else "未写入任何 Anki note",
        }

    def update_note_fields(self, note_id: int, fields: dict[str, Any]) -> dict[str, Any]:
        """
        Updates the fields of a specific Anki note.
        """
        try:
            nid = int(note_id)
        except Exception:
            return {"ok": False, "error": "Invalid note ID", "message": "Invalid note ID"}
        if nid <= 0:
            return {"ok": False, "error": "Invalid note ID", "message": "Invalid note ID"}
        
        normalized_fields = {str(k): str(v) for k, v in fields.items()}
        if not normalized_fields:
            return {"ok": False, "error": "No fields provided", "message": "No fields provided"}

        params = {
            "note": {
                "id": nid,
                "fields": normalized_fields
            }
        }
        ok, result, error_message = self._post_no_raise("updateNoteFields", params)
        if not ok:
            err_str = str(error_message or "Failed to update Anki note fields")
            return {
                "ok": False,
                "error": err_str,
                "message": err_str
            }
        return {
            "ok": True,
            "result": result,
            "error": "",
            "message": f"Updated note {nid} successfully"
        }

    def find_notes(self, query: str) -> list[int]:
        clean_query = str(query or "").strip()
        if not clean_query:
            return []
        result = self._post("findNotes", {"query": clean_query})
        if not isinstance(result, list):
            return []
        note_ids: list[int] = []
        for raw_id in result:
            try:
                note_id = int(raw_id)
            except Exception:
                continue
            if note_id > 0:
                note_ids.append(note_id)
        return note_ids

    def find_cards(self, query: str) -> list[int]:
        clean_query = str(query or "").strip()
        if not clean_query:
            return []
        result = self._post("findCards", {"query": clean_query})
        if not isinstance(result, list):
            return []
        card_ids: list[int] = []
        for raw_id in result:
            try:
                card_id = int(raw_id)
            except Exception:
                continue
            if card_id > 0:
                card_ids.append(card_id)
        return card_ids

    def notes_info(self, note_ids: list[int]) -> list[dict[str, Any]]:
        normalized_ids = self._normalize_positive_ids(note_ids)
        if not normalized_ids:
            return []
        result = self._post("notesInfo", {"notes": normalized_ids})
        if not isinstance(result, list):
            return []
        return [dict(item) for item in result if isinstance(item, dict)]

    def cards_info(self, card_ids: list[int]) -> list[dict[str, Any]]:
        normalized_ids = self._normalize_positive_ids(card_ids)
        if not normalized_ids:
            return []
        result = self._post("cardsInfo", {"cards": normalized_ids})
        if not isinstance(result, list):
            return []
        return [dict(item) for item in result if isinstance(item, dict)]

    def deck_stats(self, deck_names: list[str]) -> dict[str, Any]:
        clean_names: list[str] = []
        seen: set[str] = set()
        for raw_name in deck_names if isinstance(deck_names, list) else []:
            name = str(raw_name or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            clean_names.append(name)
        if not clean_names:
            return {}
        result = self._post("getDeckStats", {"decks": clean_names})
        return dict(result) if isinstance(result, dict) else {}

    def open_browser(self, query: str) -> dict[str, Any]:
        clean_query = str(query or "").strip()
        if not clean_query:
            return {
                "ok": False,
                "query": "",
                "error": "Anki 浏览器查询不能为空",
                "message": "Anki 浏览器查询不能为空",
            }
        ok, result, error_message = self._post_no_raise("guiBrowse", {"query": clean_query})
        if not ok:
            return {
                "ok": False,
                "query": clean_query,
                "error": str(error_message or "打开 Anki 浏览器失败"),
                "message": str(error_message or "打开 Anki 浏览器失败"),
            }
        return {
            "ok": True,
            "query": clean_query,
            "result": result,
            "error": "",
            "message": "已打开 Anki 浏览器",
        }

    @staticmethod
    def _normalize_positive_ids(values: Any) -> list[int]:
        normalized: list[int] = []
        seen: set[int] = set()
        for raw_id in values if isinstance(values, list) else []:
            try:
                item_id = int(raw_id)
            except Exception:
                continue
            if item_id <= 0 or item_id in seen:
                continue
            seen.add(item_id)
            normalized.append(item_id)
        return normalized
