import json
import ctypes
import os
import re
import threading
import time
import uuid
from typing import Any, Optional

from slicead.application.monitoring.latency_tracker import track_event
from slicead.data.library_repository import LibraryRepository


class ReferenceCacheRepository:
	"""单书知识缓存仓储（book_id 主键，JSON 文件持久化）。"""

	BOOK_SKILL_PROMOTE_CONFIDENCE = 0.90
	BOOK_SKILL_MIN_CONFIDENCE = 0.60
	BOOK_SKILL_STALE_CANDIDATE_SECONDS = 21 * 24 * 3600
	BOOK_SKILL_STALE_DISABLED_SECONDS = 60 * 24 * 3600
	MAX_BOOK_SKILL_CANDIDATES = 10
	MAX_DISABLED_BOOK_SKILLS = 8
	MAX_CHAT_SESSION_ITEMS = 200
	QUESTION_CANDIDATE_MIN_CONFIDENCE = 0.55
	MAX_QUESTION_CANDIDATES = 24
	MAX_REVIEW_QUEUE_ITEMS = 24
	MAX_REVIEW_HISTORY_ITEMS = 60
	MAX_CHAT_SESSION_HISTORY_ITEMS = 30
	CHAT_SESSION_TITLE_MAX_CHARS = 10
	CHAT_SESSION_MODES = {"default", "socratic", "review", "exam"}
	CACHE_WRITE_RETRY_DELAYS = (0.02, 0.05, 0.10, 0.20, 0.35)
	_CACHE_WRITE_LOCKS: dict[str, threading.RLock] = {}
	_CACHE_WRITE_LOCKS_GUARD = threading.Lock()
	REVIEW_RESULT_MASTERY_DELTAS = {
		"correct": 0.20,
		"wrong": -0.20,
		"stuck": -0.10,
	}
	REVIEW_RESULT_QUEUE_PRIORITY_DELTAS = {
		"correct": -14,
		"wrong": 18,
		"stuck": 10,
	}

	def __init__(self, repository: LibraryRepository):
		self.repository = repository
		self.base_dir = os.path.join(self.repository.data_path, "reference_knowledge")
		os.makedirs(self.base_dir, exist_ok=True)

	def resolve_book_identity(self, book_ref: str) -> tuple[Optional[str], Optional[str]]:
		raw = str(book_ref or "").strip()
		if not raw:
			return None, None

		book_to_path = getattr(self.repository, "book_id_to_filepath", None)
		path_to_book = getattr(self.repository, "filepath_to_book_id", None)

		filepath = None
		if callable(book_to_path):
			try:
				filepath = book_to_path(raw)
			except Exception:
				filepath = None
		if not filepath:
			filepath = raw

		book_id = None
		if callable(path_to_book):
			try:
				book_id = path_to_book(filepath)
			except Exception:
				book_id = None
		if not book_id:
			return None, None

		resolved_path = filepath
		if callable(book_to_path):
			try:
				resolved_path = book_to_path(book_id) or filepath
			except Exception:
				resolved_path = filepath
		return str(book_id), str(resolved_path)

	def get_book_cache_path(self, book_ref: str) -> Optional[str]:
		book_id, _ = self.resolve_book_identity(book_ref)
		if not book_id:
			return None
		return self._cache_path_for_book_id(book_id)

	def load_book_cache(self, book_ref: str) -> dict[str, Any]:
		book_id, filepath = self.resolve_book_identity(book_ref)
		if not book_id:
			return self._default_payload("", "")

		path = self._cache_path_for_book_id(book_id)
		if not os.path.exists(path):
			return self._default_payload(book_id, filepath or "")

		try:
			with open(path, "r", encoding="utf-8") as f:
				raw_text = str(f.read() or "")
		except Exception:
			return self._default_payload(book_id, filepath or "")

		if not raw_text.strip():
			return self._recover_from_corrupted_cache(book_ref, book_id, filepath or "")

		try:
			data = json.loads(raw_text)
		except Exception:
			return self._recover_from_corrupted_cache(book_ref, book_id, filepath or "")

		if not isinstance(data, dict):
			data = {}
		# 迁移必须在 normalize 之前：data 含 chat_session，normalize 后会被剥离
		self._migrate_chat_session_if_needed(data, book_id)
		result = self._normalize_payload(data, book_id=book_id, filepath=filepath or "")
		return result

	def save_book_cache(self, book_ref: str, payload: dict[str, Any]) -> bool:
		book_id, filepath = self.resolve_book_identity(book_ref)
		if not book_id:
			return False
		return self.save_book_cache_by_id(book_id, payload, filepath=filepath or "")

	def save_book_cache_by_id(self, book_id: str, payload: dict[str, Any], filepath: str = "") -> bool:
		clean_book_id = str(book_id or "").strip()
		if not clean_book_id:
			return False
		return self._write_book_cache(clean_book_id, str(filepath or ""), payload)

	def load_book_cache_by_id(self, book_id: str, filepath: str = "") -> dict[str, Any]:
		clean_book_id = str(book_id or "").strip()
		if not clean_book_id:
			return self._default_payload("", str(filepath or ""))
		path = self._cache_path_for_book_id(clean_book_id)
		if not os.path.exists(path):
			return self._default_payload(clean_book_id, str(filepath or ""))
		try:
			with open(path, "r", encoding="utf-8") as f:
				data = json.load(f)
		except Exception:
			return self._default_payload(clean_book_id, str(filepath or ""))
		if not isinstance(data, dict):
			data = {}
		return self._normalize_payload(data, book_id=clean_book_id, filepath=str(filepath or ""))

	def _write_book_cache(self, book_id: str, filepath: str, payload: dict[str, Any]) -> bool:
		normalized = self._normalize_payload(payload, book_id=book_id, filepath=filepath or "")
		safe_payload = self._sanitize_for_json(normalized)
		path = self._cache_path_for_book_id(book_id)
		tmp_path = f"{path}.{uuid.uuid4().hex}.tmp"
		replace_ok = False
		try:
			with open(tmp_path, "w", encoding="utf-8") as f:
				json.dump(safe_payload, f, ensure_ascii=False, indent=2)
				f.flush()
				os.fsync(f.fileno())
			with self._write_lock_for_cache_path(path):
				replace_ok = self._replace_cache_file_with_retry(tmp_path, path)
			if not replace_ok:
				return False
			self._register_llm_data_change()
			return True
		except Exception:
			return False
		finally:
			if not replace_ok:
				self._remove_tmp_cache_file(tmp_path)

	def _write_lock_for_cache_path(self, path: str) -> threading.RLock:
		clean_path = os.path.normcase(os.path.abspath(str(path or "")))
		with self._CACHE_WRITE_LOCKS_GUARD:
			lock = self._CACHE_WRITE_LOCKS.get(clean_path)
			if lock is None:
				lock = threading.RLock()
				self._CACHE_WRITE_LOCKS[clean_path] = lock
			return lock

	def _replace_cache_file_with_retry(self, tmp_path: str, path: str) -> bool:
		delays = (0.0, *self.CACHE_WRITE_RETRY_DELAYS)
		for delay in delays:
			if delay > 0:
				time.sleep(delay)
			replace_ok, error_code = self._replace_cache_file_once(tmp_path, path)
			if replace_ok:
				return True
			if self._is_retryable_replace_error(error_code):
				continue
			return False
		return False

	def _replace_cache_file_once(self, tmp_path: str, path: str) -> tuple[bool, int | None]:
		if os.name == "nt" and ctypes is not None:
			return self._replace_cache_file_once_windows(tmp_path, path)
		try:
			os.replace(tmp_path, path)
			return True, None
		except PermissionError as exc:
			return False, self._replace_error_code(exc)
		except OSError as exc:
			return False, self._replace_error_code(exc)

	def _replace_cache_file_once_windows(self, tmp_path: str, path: str) -> tuple[bool, int | None]:
		try:
			kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
			move_file_ex = kernel32.MoveFileExW
			move_file_ex.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
			move_file_ex.restype = ctypes.c_bool
			movefile_replace_existing = 0x1
			movefile_write_through = 0x8
			ok = bool(
				move_file_ex(
					str(tmp_path),
					str(path),
					movefile_replace_existing | movefile_write_through,
				)
			)
			if ok:
				return True, None
			return False, int(ctypes.get_last_error() or 0)
		except Exception as exc:
			return False, self._replace_error_code(exc)

	def _replace_error_code(self, exc: BaseException) -> int | None:
		for attr in ("winerror", "errno"):
			value = getattr(exc, attr, None)
			try:
				if value is not None:
					return int(value)
			except Exception:
				continue
		return None

	def _is_retryable_replace_error(self, error_code: int | None) -> bool:
		return error_code in {5, 13, 32, 33}

	def _remove_tmp_cache_file(self, tmp_path: str):
		try:
			if tmp_path and os.path.exists(tmp_path):
				os.remove(tmp_path)
		except Exception:
			pass

	def _register_llm_data_change(self):
		register = getattr(self.repository, "register_llm_data_pending_change", None)
		if callable(register):
			register(
				[
					"llm_data.conversations",
					"llm_data.knowledge",
					"llm_data.skills",
				],
				save_immediately=True,
			)

	def append_note(
		self,
		book_ref: str,
		note_text: str,
		page: Optional[int] = None,
		trigger_question: str = "",
		source_text: str = "",
		max_notes: int = 300,
	) -> tuple[bool, str]:
		note = str(note_text or "").strip()
		if not note:
			return False, "空笔记已忽略"

		payload = self.load_book_cache(book_ref)
		notes = payload.get("notes", [])
		if not isinstance(notes, list):
			notes = []

		norm_new = self._normalize_text_for_dedupe(note)
		for item in notes:
			if not isinstance(item, dict):
				continue
			old_text = str(item.get("text", "") or "")
			if self._normalize_text_for_dedupe(old_text) == norm_new:
				item["last_seen_at"] = time.time()
				payload["notes"] = notes
				self.save_book_cache(book_ref, payload)
				return True, "已去重：相同笔记已存在"

		note_payload = {
			"id": str(uuid.uuid4()),
			"text": note,
			"created_at": time.time(),
			"page": int(page) if isinstance(page, int) and page > 0 else None,
			"trigger_question": str(trigger_question or "").strip(),
			"source_text": str(source_text or "").strip(),
		}
		notes.append(note_payload)
		if len(notes) > max(20, int(max_notes or 300)):
			notes = notes[-max(20, int(max_notes or 300)) :]

		payload["notes"] = notes
		ok = self.save_book_cache(book_ref, payload)
		if not ok:
			return False, "写入单书知识失败"
		return True, "已保存到单书知识"

	def merge_terms(
		self,
		book_ref: str,
		term_items: Any,
		max_terms: int = 500,
	) -> tuple[bool, str]:
		parsed = self._parse_terms(term_items)
		if not parsed:
			return False, "无可合并术语"

		payload = self.load_book_cache(book_ref)
		terms = payload.get("terms", [])
		if not isinstance(terms, list):
			terms = []

		index: dict[str, dict[str, Any]] = {}
		for item in terms:
			if not isinstance(item, dict):
				continue
			key = self._normalize_text_for_dedupe(str(item.get("term", "")))
			if key:
				index[key] = item

		merged_count = 0
		for candidate in parsed:
			term = candidate["term"]
			definition = candidate["definition"]
			key = self._normalize_text_for_dedupe(term)
			if not key:
				continue

			existing = index.get(key)
			if existing is None:
				item = {
					"term": term,
					"definition": definition,
					"aliases": [],
					"sources": candidate.get("sources", []),
					"updated_at": time.time(),
				}
				terms.append(item)
				index[key] = item
				merged_count += 1
				continue

			old_def = str(existing.get("definition", "") or "")
			if len(definition) > len(old_def):
				existing["definition"] = definition
			old_sources = existing.get("sources", [])
			if not isinstance(old_sources, list):
				old_sources = []
			new_sources = candidate.get("sources", [])
			if not isinstance(new_sources, list):
				new_sources = []
			merged_sources = list(dict.fromkeys([str(x) for x in old_sources + new_sources if str(x).strip()]))
			existing["sources"] = merged_sources[:30]
			existing["updated_at"] = time.time()
			merged_count += 1

		terms = sorted(
			[x for x in terms if isinstance(x, dict) and str(x.get("term", "")).strip()],
			key=lambda x: float(x.get("updated_at", 0.0) or 0.0),
			reverse=True,
		)
		terms = terms[: max(20, int(max_terms or 500))]

		payload["terms"] = terms
		ok = self.save_book_cache(book_ref, payload)
		if not ok:
			return False, "术语合并失败"
		return True, f"已合并术语 {merged_count} 条"

	def get_book_chat_session(self, book_ref: str) -> dict[str, Any]:
		book_id, _ = self.resolve_book_identity(book_ref)
		if not book_id:
			return {"history": [], "messages": [], "display_messages": [], "conversation_mode": "default", "session_memory": {}}
		session = self._load_chat_session_file(book_id)
		return {
			"history": self._normalize_chat_session_history_items(session.get("history", [])),
			"messages": self._normalize_chat_items(session.get("messages", [])),
			"display_messages": self._normalize_chat_items(session.get("display_messages", [])),
			"conversation_mode": self._normalize_chat_session_mode(session.get("conversation_mode", "default")),
			"session_memory": self._normalize_chat_session_memory(session.get("session_memory", {})),
		}

	def save_book_chat_session(self, book_ref: str, messages: Any, display_messages: Any, conversation_mode: Any = None, session_memory: Any = None) -> bool:
		book_id, _ = self.resolve_book_identity(book_ref)
		if not book_id:
			return False
		existing = self._load_chat_session_file(book_id)
		existing_mode = existing.get("conversation_mode", "default")
		session = {
			"history": existing.get("history", []),
			"messages": messages,
			"display_messages": display_messages,
			"conversation_mode": existing_mode if conversation_mode is None else conversation_mode,
			"session_memory": session_memory if session_memory is not None else existing.get("session_memory", {}),
		}
		return self._save_chat_session_file(book_id, session)

	def clear_book_chat_session(self, book_ref: str) -> bool:
		book_id, _ = self.resolve_book_identity(book_ref)
		if not book_id:
			return False
		existing = self._load_chat_session_file(book_id)
		session = {
			"history": existing.get("history", []),
			"conversation_mode": "default",
		}
		return self._save_chat_session_file(book_id, session)

	def list_book_chat_session_history(self, book_ref: str) -> list[dict[str, Any]]:
		book_id, _ = self.resolve_book_identity(book_ref)
		if not book_id:
			return []
		session = self._load_chat_session_file(book_id)
		return self._normalize_chat_session_history_items(session.get("history", []))

	def archive_book_chat_session(self, book_ref: str, messages: Any = None, display_messages: Any = None, title: str = "", session_id: str = "", conversation_mode: str = "default", session_memory: Any = None) -> dict[str, Any]:
		book_id, _ = self.resolve_book_identity(book_ref)
		if not book_id:
			return {}
		session_payload = self._load_chat_session_file(book_id)
		if not isinstance(session_payload, dict):
			session_payload = {}
		current_messages = self._normalize_chat_items(messages if messages is not None else session_payload.get("messages", []))
		current_display_messages = self._normalize_chat_items(display_messages if display_messages is not None else session_payload.get("display_messages", []))
		if not current_messages and not current_display_messages:
			return {}

		clean_session_id = str(session_id or "").strip()
		if not clean_session_id:
			clean_session_id = str(uuid.uuid4())

		archived_entry = self._normalize_chat_session_history_entry(
			{
				"session_id": clean_session_id,
				"title": str(title or "").strip(),
				"conversation_mode": self._normalize_chat_session_mode(conversation_mode),
				"updated_at": time.time(),
				"messages": current_messages,
				"display_messages": current_display_messages,
				"session_memory": session_memory if session_memory is not None else session_payload.get("session_memory", {}),
			}
		)
		if not archived_entry:
			return {}

		history_items = [
			item
			for item in self._normalize_chat_session_history_items(session_payload.get("history", []))
			if str(item.get("session_id", "") or "").strip() != clean_session_id
		]
		history_items.insert(0, archived_entry)
		new_session = {
			"history": history_items,
			"conversation_mode": "default",
		}
		if not self._save_chat_session_file(book_id, new_session):
			return {}
		return dict(archived_entry)

	def get_book_chat_session_history_item(self, book_ref: str, session_id: str) -> dict[str, Any]:
		clean_id = str(session_id or "").strip()
		if not clean_id:
			return {}
		for item in self.list_book_chat_session_history(book_ref):
			if str(item.get("session_id", "") or "").strip() == clean_id:
				return dict(item)
		return {}

	def delete_book_chat_session_history_item(self, book_ref: str, session_id: str) -> bool:
		clean_id = str(session_id or "").strip()
		if not clean_id:
			return False
		book_id, _ = self.resolve_book_identity(book_ref)
		if not book_id:
			return False
		session_payload = self._load_chat_session_file(book_id)
		if not isinstance(session_payload, dict):
			return False
		history_items = self._normalize_chat_session_history_items(session_payload.get("history", []))
		filtered_items = [
			item
			for item in history_items
			if str(item.get("session_id", "") or "").strip() != clean_id
		]
		if len(filtered_items) == len(history_items):
			return False
		new_session = {
			"history": filtered_items,
			"messages": session_payload.get("messages", []),
			"display_messages": session_payload.get("display_messages", []),
			"conversation_mode": session_payload.get("conversation_mode", "default"),
		}
		return self._save_chat_session_file(book_id, new_session)

	def get_book_skill_memory(self, book_ref: str) -> dict[str, Any]:
		payload = self.load_book_cache(book_ref)
		skills = payload.get("book_skills", [])
		if not isinstance(skills, list):
			skills = []
		pruned_skills, changed = self._prune_book_skill_items(skills)
		if changed:
			payload["book_skills"] = pruned_skills
			self.save_book_cache(book_ref, payload)
		return {
			"skills": [dict(item) for item in pruned_skills if isinstance(item, dict)],
		}

	def get_active_book_skills(self, book_ref: str, max_items: int = 5) -> list[dict[str, Any]]:
		payload = self.get_book_skill_memory(book_ref)
		skills = [
			dict(item)
			for item in payload.get("skills", [])
			if isinstance(item, dict) and str(item.get("status", "candidate") or "candidate") == "active"
		]
		skills.sort(
			key=lambda item: (
				-int(item.get("priority", 50) or 50),
				-int(item.get("call_count", 0) or 0),
				-int(item.get("hit_count", 1) or 1),
				-float(item.get("confidence", 0.0) or 0.0),
				-float(item.get("last_seen_at", 0.0) or 0.0),
			)
		)
		return skills[: max(1, int(max_items or 5))]

	def record_book_skill_use(self, book_ref: str, skill_ids: list[str]) -> bool:
		ids = {str(item).strip() for item in list(skill_ids or []) if str(item).strip()}
		if not ids:
			return False

		_t_load = time.time()
		payload = self.load_book_cache(book_ref)
		track_event("skill.load_cache", ms=round((time.time() - _t_load) * 1000, 2))
		skills = payload.get("book_skills", [])
		if not isinstance(skills, list):
			return False

		now_ts = time.time()
		changed = False
		for item in skills:
			if not isinstance(item, dict):
				continue
			if str(item.get("id", "") or "").strip() in ids:
				item["last_used_at"] = now_ts
				try:
					item["call_count"] = max(0, int(item.get("call_count", 0) or 0)) + 1
				except Exception:
					item["call_count"] = 1
				changed = True

		if not changed:
			return False
		_t_prune = time.time()
		pruned_skills, _ = self._prune_book_skill_items(skills, now_ts=now_ts)
		track_event("skill.prune_skills", ms=round((time.time() - _t_prune) * 1000, 2))
		payload["book_skills"] = pruned_skills
		_t_save = time.time()
		result = bool(self.save_book_cache(book_ref, payload))
		track_event("skill.save_cache", ms=round((time.time() - _t_save) * 1000, 2))
		return result

	def set_book_skill_status(self, book_ref: str, skill_id: str, status: str) -> bool:
		clean_id = str(skill_id or "").strip()
		clean_status = str(status or "").strip().lower()
		if not clean_id or clean_status not in {"candidate", "active", "disabled"}:
			return False

		payload = self.load_book_cache(book_ref)
		skills = payload.get("book_skills", [])
		if not isinstance(skills, list):
			return False

		now_ts = time.time()
		changed = False
		for item in skills:
			if not isinstance(item, dict):
				continue
			if str(item.get("id", "") or "").strip() != clean_id:
				continue
			if str(item.get("status", "candidate") or "candidate") == clean_status:
				return True
			item["status"] = clean_status
			item["last_seen_at"] = now_ts
			changed = True
			break

		if not changed:
			return False

		pruned_skills, _ = self._prune_book_skill_items(skills, now_ts=now_ts)
		payload["book_skills"] = pruned_skills
		return bool(self.save_book_cache(book_ref, payload))

	def save_book_skill(self, book_ref: str, skill: dict[str, Any]) -> dict[str, Any]:
		payload_in = skill if isinstance(skill, dict) else {}
		summary = str(payload_in.get("summary", "") or "").strip()
		if not summary:
			return {}

		kind = str(payload_in.get("kind", "convention") or "convention").strip().lower()
		if kind not in {"term", "convention", "structure", "workflow", "constraint"}:
			kind = "convention"
		status = str(payload_in.get("status", "active") or "active").strip().lower()
		if status not in {"candidate", "active", "disabled"}:
			status = "active"
		try:
			confidence = float(payload_in.get("confidence", 1.0) or 1.0)
		except Exception:
			confidence = 1.0
		confidence = max(0.0, min(1.0, confidence))

		clean_id = str(payload_in.get("id", "") or "").strip()
		payload = self.load_book_cache(book_ref)
		skills = payload.get("book_skills", [])
		if not isinstance(skills, list):
			skills = []

		existing = None
		if clean_id:
			existing = next(
				(
					item
					for item in skills
					if isinstance(item, dict) and str(item.get("id", "") or "").strip() == clean_id
				),
				None,
			)
		if existing is None:
			key = self._normalize_book_skill_key(summary, kind)
			existing = next(
				(
					item
					for item in skills
					if isinstance(item, dict)
					and self._normalize_book_skill_key(item.get("summary", ""), item.get("kind", "convention")) == key
				),
				None,
			)

		now_ts = time.time()
		if existing is None:
			existing = {
				"id": clean_id or str(uuid.uuid4()),
				"scope": "book",
				"created_at": now_ts,
				"last_used_at": 0.0,
				"hit_count": 1,
				"call_count": 0,
			}
			skills.append(existing)

		# 09.1: 解析新字段（prompt_body / when_to_use / allowed_tools / execution_mode）
		prompt_body = str(payload_in.get("prompt_body", existing.get("prompt_body", "")) or "").strip()
		allowed_tools_raw = payload_in.get("allowed_tools", existing.get("allowed_tools", []))
		allowed_tools = [str(t).strip() for t in allowed_tools_raw if str(t).strip()] if isinstance(allowed_tools_raw, list) else []
		when_to_use = str(payload_in.get("when_to_use", existing.get("when_to_use", "")) or "").strip()
		execution_mode = str(payload_in.get("execution_mode", existing.get("execution_mode", "inline")) or "inline").strip().lower()
		if execution_mode not in {"inline", "fork"}:
			execution_mode = "inline"

		existing.update(
			{
				"scope": "book",
				"summary": summary,
				"kind": kind,
				"status": status,
				"confidence": confidence,
				"hit_count": max(1, int(existing.get("hit_count", 1) or 1)),
				"call_count": max(0, int(existing.get("call_count", 0) or 0)),
				"evidence": str(payload_in.get("evidence", "") or "").strip() or "手动写入",
				"source": "manual",
				"source_ref": str(payload_in.get("source_ref", existing.get("source_ref", "")) or "").strip(),
				"priority": self._normalize_skill_priority(payload_in.get("priority", existing.get("priority", 50)), 50),
				"tags": self._normalize_skill_tags(payload_in.get("tags", existing.get("tags", []))),
				"applies_to": self._normalize_skill_applies_to(payload_in.get("applies_to", existing.get("applies_to", {}))),
				"created_at": float(existing.get("created_at", now_ts) or now_ts),
				"last_seen_at": now_ts,
				"last_used_at": float(existing.get("last_used_at", 0.0) or 0.0),
				"prompt_body": prompt_body,
				"allowed_tools": allowed_tools,
				"when_to_use": when_to_use,
				"execution_mode": execution_mode,
			}
		)
		saved_id = str(existing.get("id", "") or "").strip()
		pruned_skills, _ = self._prune_book_skill_items(skills, now_ts=now_ts)
		payload["book_skills"] = pruned_skills
		if not self.save_book_cache(book_ref, payload):
			return {}
		for item in pruned_skills:
			if isinstance(item, dict) and str(item.get("id", "") or "").strip() == saved_id:
				return dict(item)
		return dict(existing)

	def delete_book_skill(self, book_ref: str, skill_id: str) -> bool:
		clean_id = str(skill_id or "").strip()
		if not clean_id:
			return False

		payload = self.load_book_cache(book_ref)
		skills = payload.get("book_skills", [])
		if not isinstance(skills, list):
			return False

		filtered = [
			item
			for item in skills
			if not isinstance(item, dict) or str(item.get("id", "") or "").strip() != clean_id
		]
		if len(filtered) == len(skills):
			return False

		pruned_skills, _ = self._prune_book_skill_items(filtered)
		payload["book_skills"] = pruned_skills
		return bool(self.save_book_cache(book_ref, payload))

	def upsert_book_skill_candidates(self, book_ref: str, candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
		normalized_candidates: list[dict[str, Any]] = []
		for item in list(candidates or []):
			if not isinstance(item, dict):
				continue
			summary = str(item.get("summary", "") or "").strip()
			if not summary:
				continue
			kind = str(item.get("kind", "convention") or "convention").strip().lower()
			if kind not in {"term", "convention", "structure", "workflow", "constraint"}:
				kind = "convention"
			try:
				confidence = float(item.get("confidence", 0.0) or 0.0)
			except Exception:
				confidence = 0.0
			confidence = max(0.0, min(1.0, confidence))
			if self._should_drop_book_skill_candidate(summary, confidence):
				continue
			normalized_candidates.append(
				{
					"summary": summary,
					"kind": kind,
					"confidence": confidence,
					"evidence": str(item.get("evidence", "") or "").strip(),
				}
			)

		if not normalized_candidates:
			return []

		payload = self.load_book_cache(book_ref)
		skills = payload.get("book_skills", [])
		if not isinstance(skills, list):
			skills = []

		index = {
			self._normalize_book_skill_key(item.get("summary", ""), item.get("kind", "convention")): item
			for item in skills
			if isinstance(item, dict)
		}
		now_ts = time.time()
		promoted: list[dict[str, Any]] = []

		for candidate in normalized_candidates:
			key = self._normalize_book_skill_key(candidate.get("summary", ""), candidate.get("kind", "convention"))
			existing = index.get(key)
			if existing is None:
				existing = {
					"id": str(uuid.uuid4()),
					"scope": "book",
					"summary": str(candidate.get("summary", "") or "").strip(),
					"kind": str(candidate.get("kind", "convention") or "convention").strip().lower(),
					"status": "active" if float(candidate.get("confidence", 0.0) or 0.0) >= self.BOOK_SKILL_PROMOTE_CONFIDENCE else "candidate",
					"confidence": float(candidate.get("confidence", 0.0) or 0.0),
					"hit_count": 1,
					"call_count": 0,
					"evidence": str(candidate.get("evidence", "") or "").strip(),
					"source": "auto",
					"source_ref": "",
					"priority": 50,
					"tags": [],
					"applies_to": {},
					"created_at": now_ts,
					"last_seen_at": now_ts,
					"last_used_at": 0.0,
				}
				skills.append(existing)
				index[key] = existing
			else:
				existing["hit_count"] = max(1, int(existing.get("hit_count", 1) or 1) + 1)
				existing["confidence"] = max(
					float(existing.get("confidence", 0.0) or 0.0),
					float(candidate.get("confidence", 0.0) or 0.0),
				)
				existing["last_seen_at"] = now_ts
				if candidate.get("evidence"):
					existing["evidence"] = str(candidate.get("evidence", "") or "").strip()
				if str(existing.get("status", "candidate") or "candidate") != "disabled":
					if int(existing.get("hit_count", 1) or 1) >= 2 or float(existing.get("confidence", 0.0) or 0.0) >= self.BOOK_SKILL_PROMOTE_CONFIDENCE:
						existing["status"] = "active"

			if str(existing.get("status", "candidate") or "candidate") == "active":
				promoted.append(dict(existing))

		pruned_skills, _ = self._prune_book_skill_items(skills, now_ts=now_ts)
		payload["book_skills"] = pruned_skills
		if not self.save_book_cache(book_ref, payload):
			return []
		active_ids = {
			str(item.get("id", "") or "").strip()
			for item in pruned_skills
			if isinstance(item, dict) and str(item.get("status", "candidate") or "candidate") == "active"
		}
		return [item for item in promoted if str(item.get("id", "") or "").strip() in active_ids]

	def get_question_candidates(self, book_ref: str, max_items: int = 20) -> list[dict[str, Any]]:
		payload = self.load_book_cache(book_ref)
		candidates = self._normalize_question_candidate_items(payload.get("question_candidates", []))
		return candidates[: max(1, int(max_items or 20))]

	def upsert_question_candidates(self, book_ref: str, candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
		normalized_candidates: list[dict[str, Any]] = []
		for item in list(candidates or []):
			if not isinstance(item, dict):
				continue
			question = str(item.get("question", "") or "").strip()
			if len(self._normalize_text_for_dedupe(question)) < 4:
				continue
			candidate_type = str(item.get("type", "follow_up") or "follow_up").strip().lower()
			if candidate_type not in {"follow_up", "validation", "review_prompt", "review_recall", "guided_question", "user_question"}:
				candidate_type = "follow_up"
			mode = str(item.get("mode", "default") or "default").strip().lower()
			if mode not in {"default", "socratic", "review"}:
				mode = "default"
			try:
				confidence = float(item.get("confidence", 0.0) or 0.0)
			except Exception:
				confidence = 0.0
			confidence = max(0.0, min(1.0, confidence))
			if confidence < self.QUESTION_CANDIDATE_MIN_CONFIDENCE:
				continue
			page = item.get("page")
			page_value = int(page) if isinstance(page, int) and page > 0 else None
			normalized_candidates.append(
				{
					"question": question,
					"type": candidate_type,
					"mode": mode,
					"confidence": confidence,
					"answer_hint": str(item.get("answer_hint", "") or "").strip(),
					"source_excerpt": str(item.get("source_excerpt", "") or "").strip(),
					"selected_text": str(item.get("selected_text", "") or "").strip(),
					"page": page_value,
				}
			)

		if not normalized_candidates:
			return []

		payload = self.load_book_cache(book_ref)
		question_candidates = self._normalize_question_candidate_items(payload.get("question_candidates", []))
		index = {
			self._normalize_question_candidate_key(item.get("question", ""), item.get("mode", "default"), item.get("type", "follow_up")): item
			for item in question_candidates
			if isinstance(item, dict)
		}
		now_ts = time.time()
		upserted: list[dict[str, Any]] = []

		for candidate in normalized_candidates:
			key = self._normalize_question_candidate_key(candidate.get("question", ""), candidate.get("mode", "default"), candidate.get("type", "follow_up"))
			existing = index.get(key)
			if existing is None:
				existing = {
					"id": str(uuid.uuid4()),
					"question": str(candidate.get("question", "") or "").strip(),
					"type": str(candidate.get("type", "follow_up") or "follow_up").strip().lower(),
					"mode": str(candidate.get("mode", "default") or "default").strip().lower(),
					"confidence": float(candidate.get("confidence", 0.0) or 0.0),
					"answer_hint": str(candidate.get("answer_hint", "") or "").strip(),
					"source_excerpt": str(candidate.get("source_excerpt", "") or "").strip(),
					"selected_text": str(candidate.get("selected_text", "") or "").strip(),
					"page": candidate.get("page"),
					"created_at": now_ts,
					"last_seen_at": now_ts,
					"hit_count": 1,
				}
				question_candidates.append(existing)
				index[key] = existing
			else:
				existing["confidence"] = max(
					float(existing.get("confidence", 0.0) or 0.0),
					float(candidate.get("confidence", 0.0) or 0.0),
				)
				existing["hit_count"] = max(1, int(existing.get("hit_count", 1) or 1) + 1)
				existing["last_seen_at"] = now_ts
				candidate_answer_hint = str(candidate.get("answer_hint", "") or "").strip()
				existing_answer_hint = str(existing.get("answer_hint", "") or "").strip()
				if len(candidate_answer_hint) > len(existing_answer_hint):
					existing["answer_hint"] = candidate_answer_hint
				candidate_source_excerpt = str(candidate.get("source_excerpt", "") or "").strip()
				existing_source_excerpt = str(existing.get("source_excerpt", "") or "").strip()
				if len(candidate_source_excerpt) > len(existing_source_excerpt):
					existing["source_excerpt"] = candidate_source_excerpt
				if not str(existing.get("selected_text", "") or "").strip() and str(candidate.get("selected_text", "") or "").strip():
					existing["selected_text"] = str(candidate.get("selected_text", "") or "").strip()
				if not existing.get("page") and candidate.get("page"):
					existing["page"] = candidate.get("page")

			upserted.append(dict(existing))

		normalized_items = self._normalize_question_candidate_items(question_candidates)
		payload["question_candidates"] = normalized_items
		if not self.save_book_cache(book_ref, payload):
			return []
		active_ids = {str(item.get("id", "") or "").strip() for item in normalized_items if isinstance(item, dict)}
		return [item for item in upserted if str(item.get("id", "") or "").strip() in active_ids]

	def get_review_state(
		self,
		book_ref: str,
		max_queue_items: int = 12,
		rebuild_if_empty: bool = True,
	) -> dict[str, Any]:
		payload = self.load_book_cache(book_ref)
		review_state = self._normalize_review_state_payload(payload.get("review_state", {}))
		queue_limit = max(1, min(int(max_queue_items or 12), self.MAX_REVIEW_QUEUE_ITEMS))
		queue = self._normalize_review_queue_items(review_state.get("queue", []))[:queue_limit]
		if rebuild_if_empty and not queue:
			return self.rebuild_review_queue(book_ref, max_queue_items=queue_limit)
		review_state["queue"] = queue
		review_state["current_index"] = self._clamp_review_index(review_state.get("current_index", 0), queue)
		active_item_id = str(review_state.get("active_item_id", "") or "").strip()
		if active_item_id and not any(str(item.get("id", "") or "").strip() == active_item_id for item in queue):
			active_item_id = str(queue[review_state["current_index"]].get("id", "") or "").strip() if queue else ""
		review_state["active_item_id"] = active_item_id
		return review_state

	def rebuild_review_queue(self, book_ref: str, max_queue_items: int = 12) -> dict[str, Any]:
		payload = self.load_book_cache(book_ref)
		existing_state = self._normalize_review_state_payload(payload.get("review_state", {}))
		queue = self._build_review_queue_items(payload, max_queue_items=max_queue_items)
		current_index = 0
		active_item_id = str(existing_state.get("active_item_id", "") or "").strip()
		if active_item_id:
			for idx, item in enumerate(queue):
				if str(item.get("id", "") or "").strip() == active_item_id:
					current_index = idx
					break
			normalized_active_item_id = active_item_id if queue else ""
		else:
			normalized_active_item_id = ""
		now_ts = time.time()
		review_state = {
			"queue": queue,
			"current_index": current_index if queue else 0,
			"active_item_id": normalized_active_item_id,
			"queue_built_at": now_ts,
			"updated_at": now_ts,
			"last_started_at": float(existing_state.get("last_started_at", 0.0) or 0.0),
			"completed_item_ids": list(existing_state.get("completed_item_ids", [])),
		}
		payload["review_state"] = review_state
		payload["concept_mastery"] = self._normalize_concept_mastery_payload(payload.get("concept_mastery", {}))
		payload["review_history"] = self._normalize_review_history_items(payload.get("review_history", []))
		if not self.save_book_cache(book_ref, payload):
			return self._normalize_review_state_payload(review_state)
		return self.get_review_state(book_ref, max_queue_items=max_queue_items, rebuild_if_empty=False)

	def save_review_state(
		self,
		book_ref: str,
		review_state: dict[str, Any],
		history_item: Optional[dict[str, Any]] = None,
	) -> dict[str, Any]:
		payload = self.load_book_cache(book_ref)
		normalized_state = self._normalize_review_state_payload(review_state)
		active_item_id = str(normalized_state.get("active_item_id", "") or "").strip()
		normalized_state["updated_at"] = time.time()
		payload["review_state"] = normalized_state
		concept_mastery = self._normalize_concept_mastery_payload(payload.get("concept_mastery", {}))
		history_items = self._normalize_review_history_items(payload.get("review_history", []))
		if isinstance(history_item, dict):
			normalized_history = self._normalize_review_history_items([dict(history_item)])
			if normalized_history:
				history_entry = normalized_history[0]
				history_item_id = str(history_entry.get("item_id", "") or "").strip()
				normalized_state["queue"] = self._apply_review_result_to_queue_items(
					normalized_state.get("queue", []),
					history_entry,
				)
				normalized_state["current_index"] = self._clamp_review_index(
					normalized_state.get("current_index", 0),
					normalized_state.get("queue", []),
				)
				if active_item_id:
					for idx, item in enumerate(normalized_state.get("queue", [])):
						if str(item.get("id", "") or "").strip() == active_item_id:
							normalized_state["current_index"] = idx
							break
				normalized_state["active_item_id"] = active_item_id
				if history_entry.get("event") in self.REVIEW_RESULT_MASTERY_DELTAS:
					session_stats = self._normalize_review_session_stats(normalized_state.get("session_stats", {}))
					event = str(history_entry.get("event", "") or "").strip().lower()
					session_stats[event] = session_stats.get(event, 0) + 1
					normalized_state["session_stats"] = session_stats
					completed_ids = list(normalized_state.get("completed_item_ids", []))
					if history_item_id and history_item_id not in completed_ids:
						completed_ids.append(history_item_id)
					normalized_state["completed_item_ids"] = list(dict.fromkeys(completed_ids))[: self.MAX_REVIEW_HISTORY_ITEMS]
				history_items.append(history_entry)
				queue_item = None
				if history_item_id:
					for item in normalized_state.get("queue", []):
						if not isinstance(item, dict):
							continue
						if str(item.get("id", "") or "").strip() == history_item_id:
							queue_item = dict(item)
							break
				concept_mastery = self._apply_review_result_to_concept_mastery(
					concept_mastery,
					history_entry,
					queue_item=queue_item,
				)
		payload["concept_mastery"] = concept_mastery
		payload["review_history"] = self._normalize_review_history_items(history_items)
		if not self.save_book_cache(book_ref, payload):
			return {}
		return self.get_review_state(book_ref, max_queue_items=len(normalized_state.get("queue", [])) or 12, rebuild_if_empty=False)

	def _apply_review_result_to_queue_items(
		self,
		queue_items: Any,
		history_item: dict[str, Any],
	) -> list[dict[str, Any]]:
		event = str(history_item.get("event", "") or "").strip().lower()
		if event not in self.REVIEW_RESULT_QUEUE_PRIORITY_DELTAS:
			return self._normalize_review_queue_items(queue_items)

		target_item_id = str(history_item.get("item_id", "") or "").strip()
		target_concept_id = str(history_item.get("concept_id", "") or "").strip()
		try:
			reviewed_at = float(history_item.get("ts", 0.0) or 0.0)
		except Exception:
			reviewed_at = 0.0

		updated_items: list[dict[str, Any]] = []
		for item in self._normalize_review_queue_items(queue_items):
			candidate = dict(item)
			item_id = str(candidate.get("id", "") or "").strip()
			concept_id = str(candidate.get("concept_id", "") or "").strip()
			matches_item = bool(target_item_id) and item_id == target_item_id
			matches_concept = (not matches_item) and bool(target_concept_id) and concept_id == target_concept_id
			if not matches_item and not matches_concept:
				updated_items.append(candidate)
				continue

			correct_count = max(0, int(candidate.get("correct_count", 0) or 0))
			wrong_count = max(0, int(candidate.get("wrong_count", 0) or 0))
			stuck_count = max(0, int(candidate.get("stuck_count", 0) or 0))
			if event == "correct":
				correct_count += 1
			elif event == "wrong":
				wrong_count += 1
			elif event == "stuck":
				stuck_count += 1

			priority = max(0, int(candidate.get("priority", 0) or 0) + int(self.REVIEW_RESULT_QUEUE_PRIORITY_DELTAS[event]))
			candidate.update(
				{
					"priority": priority,
					"review_count": correct_count + wrong_count + stuck_count,
					"correct_count": correct_count,
					"wrong_count": wrong_count,
					"stuck_count": stuck_count,
					"last_reviewed_at": reviewed_at,
					"last_result": event,
				}
			)
			updated_items.append(candidate)

		return self._normalize_review_queue_items(updated_items)

	def summarize_book_context(
		self,
		book_ref: str,
		max_notes: int = 8,
		max_terms: int = 16,
		max_chars: int = 1800,
	) -> str:
		payload = self.load_book_cache(book_ref)
		terms = payload.get("terms", [])
		notes = payload.get("notes", [])
		if not isinstance(terms, list):
			terms = []
		if not isinstance(notes, list):
			notes = []

		term_lines = []
		for item in terms[: max(1, int(max_terms or 16))]:
			if not isinstance(item, dict):
				continue
			term = str(item.get("term", "") or "").strip()
			definition = str(item.get("definition", "") or "").strip()
			if not term:
				continue
			if definition:
				term_lines.append(f"- {term}: {definition}")
			else:
				term_lines.append(f"- {term}")

		note_lines = []
		for item in notes[-max(1, int(max_notes or 8)) :]:
			if not isinstance(item, dict):
				continue
			text = str(item.get("text", "") or "").strip()
			if not text:
				continue
			page = item.get("page")
			prefix = f"[p{page}] " if isinstance(page, int) and page > 0 else ""
			note_lines.append(f"- {prefix}{text}")

		parts = [
			"术语摘要:",
			"\n".join(term_lines) if term_lines else "- 无",
			"",
			"最近笔记:",
			"\n".join(note_lines) if note_lines else "- 无",
		]
		summary = "\n".join(parts).strip()
		if len(summary) > max(200, int(max_chars or 1800)):
			summary = summary[: max(200, int(max_chars or 1800)) - 3].rstrip() + "..."
		return summary

	def overwrite_knowledge_tree(self, book_ref: str, tree_payload: dict[str, Any]) -> bool:
		payload = self.load_book_cache(book_ref)
		payload["knowledge_tree"] = tree_payload if isinstance(tree_payload, dict) else {}
		if isinstance(tree_payload, dict):
			root_payload = tree_payload.get("root", {})
			if isinstance(root_payload, dict):
				payload["knowledge_root"] = dict(root_payload)
			meta_payload = tree_payload.get("meta", {})
			if isinstance(meta_payload, dict):
				payload["knowledge_meta"] = dict(meta_payload)
		return self.save_book_cache(book_ref, payload)

	def append_knowledge_extension_node(
		self,
		book_ref: str,
		node_payload: dict[str, Any],
	) -> tuple[bool, str]:
		if not isinstance(node_payload, dict):
			return False, "扩展节点参数无效"

		parent_id = str(node_payload.get("parent_id", "") or "").strip()
		if not parent_id:
			return False, "缺少父节点ID"

		payload = self.load_book_cache(book_ref)
		tree_payload = payload.get("knowledge_tree", {})
		if not isinstance(tree_payload, dict):
			tree_payload = {}
		tree_payload = self._normalize_knowledge_tree(tree_payload)

		nodes = tree_payload.get("nodes", [])
		edges = tree_payload.get("edges", [])
		if not isinstance(nodes, list):
			nodes = []
		if not isinstance(edges, list):
			edges = []

		node_index: dict[str, dict[str, Any]] = {}
		for item in nodes:
			if not isinstance(item, dict):
				continue
			node_id = str(item.get("id", "") or "").strip()
			if node_id:
				node_index[node_id] = item

		parent_node = node_index.get(parent_id)
		if not isinstance(parent_node, dict):
			return False, "父节点不存在"

		label = str(node_payload.get("label", "") or "").strip()
		summary = str(node_payload.get("summary", "") or "").strip()
		if not label and summary:
			label = summary[:24]
		if not label:
			return False, "扩展节点标签为空"

		raw_confidence = node_payload.get("confidence", 0.0)
		try:
			confidence = float(raw_confidence or 0.0)
		except Exception:
			confidence = 0.0
		confidence = max(0.0, min(1.0, confidence))

		dedup_key = str(node_payload.get("dedup_key", "") or "").strip()
		if not dedup_key:
			dedup_seed = f"{label}|{summary}"
			dedup_key = self._normalize_text_for_dedupe(dedup_seed)

		evidence_refs = self._normalize_evidence_refs(node_payload.get("evidence_refs", []))
		now_ts = time.time()

		for item in nodes:
			if not isinstance(item, dict):
				continue
			if str(item.get("parent_id", "") or "").strip() != parent_id:
				continue
			if str(item.get("dedup_key", "") or "").strip() != dedup_key:
				continue

			old_conf = item.get("confidence", 0.0)
			try:
				old_confidence = float(old_conf or 0.0)
			except Exception:
				old_confidence = 0.0
			item["confidence"] = max(old_confidence, confidence)
			if not str(item.get("summary", "") or "").strip() and summary:
				item["summary"] = summary
			if len(str(item.get("summary", "") or "")) < len(summary):
				item["summary"] = summary
			if not str(item.get("trigger_question", "") or "").strip():
				item["trigger_question"] = str(node_payload.get("trigger_question", "") or "").strip()
			if not str(item.get("source", "") or "").strip():
				item["source"] = str(node_payload.get("source", "") or "auto_expand").strip() or "auto_expand"
			item["generated_at"] = now_ts
			item["evidence_refs"] = self._merge_evidence_refs(item.get("evidence_refs", []), evidence_refs)

			tree_payload["nodes"] = nodes
			tree_payload["edges"] = edges
			meta_payload = tree_payload.get("meta", {})
			if not isinstance(meta_payload, dict):
				meta_payload = {}
			meta_payload["updated_at"] = now_ts
			tree_payload["meta"] = meta_payload

			payload["knowledge_tree"] = tree_payload
			if not self.save_book_cache(book_ref, payload):
				return False, "扩展节点更新失败"
			return True, "已去重：扩展节点已更新"

		new_node_id = str(node_payload.get("id", "") or "").strip()
		if not new_node_id:
			new_node_id = f"X{uuid.uuid4().hex[:10]}"

		parent_level = parent_node.get("level", 0)
		try:
			parent_level_int = int(parent_level or 0)
		except Exception:
			parent_level_int = 0

		new_node = {
			"id": new_node_id,
			"label": label,
			"type": str(node_payload.get("type", "extension") or "extension").strip() or "extension",
			"summary": summary,
			"level": parent_level_int + 1,
			"score": float(node_payload.get("score", confidence) or confidence),
			"parent_id": parent_id,
			"source": str(node_payload.get("source", "auto_expand") or "auto_expand").strip() or "auto_expand",
			"confidence": confidence,
			"trigger_question": str(node_payload.get("trigger_question", "") or "").strip(),
			"dedup_key": dedup_key,
			"generated_at": now_ts,
			"evidence_refs": evidence_refs,
		}
		nodes.append(new_node)
		edges.append({
			"source": parent_id,
			"target": new_node_id,
			"relation": str(node_payload.get("relation", "") or "").strip(),
		})

		tree_payload["nodes"] = nodes
		tree_payload["edges"] = edges
		meta_payload = tree_payload.get("meta", {})
		if not isinstance(meta_payload, dict):
			meta_payload = {}
		meta_payload["updated_at"] = now_ts
		tree_payload["meta"] = meta_payload

		payload["knowledge_tree"] = tree_payload
		if not self.save_book_cache(book_ref, payload):
			return False, "扩展节点写入失败"
		return True, "已写入扩展节点"

	def _cache_path_for_book_id(self, book_id: str) -> str:
		clean = "".join(ch for ch in str(book_id) if ch.isalnum() or ch in {"-", "_"}).strip("-_")
		clean = clean or "unknown"
		return os.path.join(self.base_dir, f"{clean}.json")

	def _chat_path_for_book_id(self, book_id: str) -> str:
		clean = "".join(ch for ch in str(book_id) if ch.isalnum() or ch in {"-", "_"}).strip("-_")
		clean = clean or "unknown"
		return os.path.join(self.base_dir, f"{clean}_chat.json")

	def _load_chat_session_file(self, book_id: str) -> dict[str, Any]:
		path = self._chat_path_for_book_id(book_id)
		if not os.path.exists(path):
			return {}
		try:
			with open(path, "r", encoding="utf-8") as f:
				data = json.load(f)
		except Exception:
			return {}
		if not isinstance(data, dict):
			return {}
		return self._normalize_chat_session_payload(data)

	def _save_chat_session_file(self, book_id: str, session: dict[str, Any]) -> bool:
		path = self._chat_path_for_book_id(book_id)
		normalized = self._normalize_chat_session_payload(session)
		tmp_path = f"{path}.{uuid.uuid4().hex}.tmp"
		replace_ok = False
		try:
			with open(tmp_path, "w", encoding="utf-8") as f:
				json.dump(normalized, f, ensure_ascii=False, indent=2)
				f.flush()
				os.fsync(f.fileno())
			replace_ok = self._replace_cache_file_with_retry(tmp_path, path)
			self._register_llm_data_change()
			return replace_ok
		except Exception:
			return False
		finally:
			if not replace_ok:
				self._remove_tmp_cache_file(tmp_path)

	def _migrate_chat_session_if_needed(self, book_payload: dict[str, Any], book_id: str) -> dict[str, Any]:
		if not isinstance(book_payload, dict):
			return book_payload
		embedded = book_payload.get("chat_session")
		if not isinstance(embedded, dict) or not embedded:
			return book_payload
		chat_path = self._chat_path_for_book_id(book_id)
		if not os.path.exists(chat_path):
			self._save_chat_session_file(book_id, embedded)
		book_payload.pop("chat_session", None)
		return book_payload

	def _default_payload(self, book_id: str, filepath: str) -> dict[str, Any]:
		return {
			"book_id": str(book_id or ""),
			"filepath": str(filepath or ""),
			"updated_at": 0.0,
			"notes": [],
			"terms": [],
			"book_skills": [],
			"question_candidates": [],
			"review_state": self._normalize_review_state_payload({}),
			"concept_mastery": {},
			"review_history": [],
			"knowledge_tree": {},
			"knowledge_root": {},
			"knowledge_meta": {},
		}

	def _normalize_payload(self, payload: dict[str, Any], book_id: str, filepath: str) -> dict[str, Any]:
		result = self._default_payload(book_id, filepath)
		result["updated_at"] = float(payload.get("updated_at", time.time()) or time.time())

		raw_notes = payload.get("notes", [])
		notes = []
		if isinstance(raw_notes, list):
			for item in raw_notes:
				if not isinstance(item, dict):
					continue
				text = str(item.get("text", "") or "").strip()
				if not text:
					continue
				page_raw = item.get("page")
				page = int(page_raw) if isinstance(page_raw, int) and page_raw > 0 else None
				notes.append(
					{
						"id": str(item.get("id", "") or str(uuid.uuid4())),
						"text": text,
						"created_at": float(item.get("created_at", time.time()) or time.time()),
						"page": page,
						"trigger_question": str(item.get("trigger_question", "") or "").strip(),
						"source_text": str(item.get("source_text", "") or "").strip(),
						"last_seen_at": float(item.get("last_seen_at", 0.0) or 0.0),
					}
				)

		raw_terms = payload.get("terms", [])
		terms = []
		if isinstance(raw_terms, list):
			for item in raw_terms:
				if not isinstance(item, dict):
					continue
				term = str(item.get("term", "") or "").strip()
				if not term:
					continue
				definition = str(item.get("definition", "") or "").strip()
				aliases = item.get("aliases", [])
				sources = item.get("sources", [])
				if not isinstance(aliases, list):
					aliases = []
				if not isinstance(sources, list):
					sources = []
				terms.append(
					{
						"term": term,
						"definition": definition,
						"aliases": [str(x).strip() for x in aliases if str(x).strip()][:20],
						"sources": [str(x).strip() for x in sources if str(x).strip()][:30],
						"updated_at": float(item.get("updated_at", time.time()) or time.time()),
					}
				)

		# chat_session 已拆分到独立 _chat.json 文件
		result["notes"] = notes[-300:]
		result["terms"] = terms[-500:]
		result["book_skills"] = self._normalize_book_skill_items(payload.get("book_skills", []))
		result["question_candidates"] = self._normalize_question_candidate_items(payload.get("question_candidates", []))
		result["review_state"] = self._normalize_review_state_payload(payload.get("review_state", {}))
		result["concept_mastery"] = self._normalize_concept_mastery_payload(payload.get("concept_mastery", {}))
		result["review_history"] = self._normalize_review_history_items(payload.get("review_history", []))
		raw_tree = payload.get("knowledge_tree", {})
		result["knowledge_tree"] = self._normalize_knowledge_tree(raw_tree)
		root_payload = result["knowledge_tree"].get("root", {})
		result["knowledge_root"] = dict(root_payload) if isinstance(root_payload, dict) else {}
		meta_payload = result["knowledge_tree"].get("meta", {})
		result["knowledge_meta"] = dict(meta_payload) if isinstance(meta_payload, dict) else {}
		result["updated_at"] = time.time()
		return result

	def _normalize_knowledge_tree(self, tree_payload: Any) -> dict[str, Any]:
		if not isinstance(tree_payload, dict):
			return {}
		nodes = tree_payload.get("nodes", [])
		edges = tree_payload.get("edges", [])
		root = tree_payload.get("root", {})
		meta = tree_payload.get("meta", {})

		normalized_nodes: list[dict[str, Any]] = []
		node_parent_map: dict[str, str] = {}
		if isinstance(edges, list):
			for item in edges:
				if not isinstance(item, dict):
					continue
				source = str(item.get("source", "") or "").strip()
				target = str(item.get("target", "") or "").strip()
				if source and target and target not in node_parent_map:
					node_parent_map[target] = source
		if isinstance(nodes, list):
			for item in nodes:
				if not isinstance(item, dict):
					continue
				node_id = str(item.get("id", "") or "").strip()
				if not node_id:
					continue
				try:
					score = float(item.get("score", 0.0) or 0.0)
				except Exception:
					score = 0.0
				try:
					confidence = float(item.get("confidence", 0.0) or 0.0)
				except Exception:
					confidence = 0.0
				try:
					generated_at = float(item.get("generated_at", 0.0) or 0.0)
				except Exception:
					generated_at = 0.0
				parent_id = str(item.get("parent_id", "") or "").strip()
				if not parent_id:
					parent_id = node_parent_map.get(node_id, "")
				normalized_nodes.append(
					{
						"id": node_id,
						"label": str(item.get("label", "") or "").strip(),
						"type": str(item.get("type", "") or "").strip(),
						"summary": str(item.get("summary", "") or "").strip(),
						"level": int(item.get("level", 0) or 0),
						"score": score,
						"parent_id": parent_id,
						"source": str(item.get("source", "") or "").strip(),
						"confidence": max(0.0, min(1.0, confidence)),
						"trigger_question": str(item.get("trigger_question", "") or "").strip(),
						"dedup_key": str(item.get("dedup_key", "") or "").strip(),
						"generated_at": generated_at,
						"evidence_refs": self._normalize_evidence_refs(item.get("evidence_refs", [])),
					}
				)

		normalized_edges: list[dict[str, Any]] = []
		if isinstance(edges, list):
			for item in edges:
				if not isinstance(item, dict):
					continue
				source = str(item.get("source", "") or "").strip()
				target = str(item.get("target", "") or "").strip()
				if not source or not target:
					continue
				normalized_edges.append(
					{
						"source": source,
						"target": target,
						"relation": str(item.get("relation", "") or "").strip(),
					}
				)

		normalized_root = dict(root) if isinstance(root, dict) else {}
		normalized_meta = dict(meta) if isinstance(meta, dict) else {}
		return {
			"nodes": normalized_nodes,
			"edges": normalized_edges,
			"root": normalized_root,
			"meta": normalized_meta,
		}

	def _normalize_evidence_refs(self, value: Any) -> list[dict[str, Any]]:
		items = value if isinstance(value, list) else []
		result: list[dict[str, Any]] = []
		seen: set[str] = set()
		for item in items:
			if not isinstance(item, dict):
				continue
			candidate_id = str(item.get("candidate_id", "") or "").strip()
			summary = str(item.get("summary", "") or "").strip()
			snippet = str(item.get("snippet", "") or "").strip()
			filepath = str(item.get("filepath", "") or "").strip()
			book_title = str(item.get("book_title", "") or "").strip()
			try:
				page = int(item.get("page", 0) or 0)
			except Exception:
				page = 0
			if page <= 0:
				page = None

			key = "|".join(
				[
					candidate_id,
					filepath,
					str(page or ""),
					summary,
					snippet,
				]
			)
			if key in seen:
				continue
			seen.add(key)
			result.append(
				{
					"candidate_id": candidate_id,
					"filepath": filepath,
					"book_title": book_title,
					"page": page,
					"summary": summary,
					"snippet": snippet,
				}
			)
		return result[:8]

	def _merge_evidence_refs(self, old_items: Any, new_items: Any) -> list[dict[str, Any]]:
		old_norm = self._normalize_evidence_refs(old_items)
		new_norm = self._normalize_evidence_refs(new_items)
		merged = old_norm + [item for item in new_norm if item not in old_norm]
		return merged[:8]

	def _sanitize_for_json(self, value: Any) -> Any:
		if isinstance(value, str):
			return self._strip_invalid_surrogates(value)
		if isinstance(value, dict):
			result: dict[Any, Any] = {}
			for key, item in value.items():
				safe_key = self._strip_invalid_surrogates(str(key))
				result[safe_key] = self._sanitize_for_json(item)
			return result
		if isinstance(value, list):
			return [self._sanitize_for_json(item) for item in value]
		if isinstance(value, tuple):
			return [self._sanitize_for_json(item) for item in value]
		return value

	def _strip_invalid_surrogates(self, text: str) -> str:
		raw = str(text or "")
		return "".join(ch for ch in raw if not (0xD800 <= ord(ch) <= 0xDFFF))

	def _recover_from_corrupted_cache(self, book_ref: str, book_id: str, filepath: str) -> dict[str, Any]:
		default_payload = self._default_payload(book_id, filepath)
		try:
			self.save_book_cache(book_ref, default_payload)
		except Exception:
			pass
		return default_payload

	def _parse_terms(self, term_items: Any) -> list[dict[str, Any]]:
		candidates: list[dict[str, Any]] = []

		if isinstance(term_items, dict):
			for k, v in term_items.items():
				term = str(k or "").strip()
				definition = str(v or "").strip()
				if term:
					candidates.append({"term": term, "definition": definition, "sources": []})
			return candidates

		if not isinstance(term_items, list):
			return candidates

		for item in term_items:
			if isinstance(item, str):
				term = str(item).strip()
				if term:
					candidates.append({"term": term, "definition": "", "sources": []})
				continue

			if not isinstance(item, dict):
				continue

			term = str(item.get("term", "") or "").strip()
			definition = str(item.get("definition", "") or "").strip()
			if not term:
				continue

			sources = item.get("sources", [])
			if not isinstance(sources, list):
				sources = []
			page = item.get("page")
			if isinstance(page, int) and page > 0:
				sources = list(sources) + [f"p{page}"]

			candidates.append(
				{
					"term": term,
					"definition": definition,
					"sources": [str(x).strip() for x in sources if str(x).strip()],
				}
			)

		return candidates

	def _normalize_text_for_dedupe(self, text: str) -> str:
		return " ".join(str(text or "").strip().lower().split())

	def _normalize_trace_events_for_chat(self, rows: Any, max_items: int = 240) -> list[dict[str, Any]]:
		items = rows if isinstance(rows, list) else []
		allowed = {
			"request_id",
			"type",
			"title",
			"status",
			"detail",
			"tool",
			"arguments_preview",
			"result_preview",
			"duration_ms",
			"ts",
		}
		normalized: list[dict[str, Any]] = []
		for item in items:
			if not isinstance(item, dict):
				continue
			event: dict[str, Any] = {}
			for key in allowed:
				if key not in item:
					continue
				value = item.get(key)
				if key == "duration_ms":
					try:
						event[key] = int(value or 0)
					except Exception:
						event[key] = 0
				elif key == "ts":
					try:
						event[key] = float(value or 0.0)
					except Exception:
						event[key] = 0.0
				else:
					event[key] = str(value or "")[:1000]
			if event:
				normalized.append(event)
		return normalized[-max(1, int(max_items or 240)) :]

	def _normalize_chat_items(self, rows: Any) -> list[dict[str, Any]]:
		items = rows if isinstance(rows, list) else []
		normalized: list[dict[str, Any]] = []
		for item in items:
			if not isinstance(item, dict):
				continue
			role = str(item.get("role", "") or "").strip()
			content = str(item.get("content", "") or "")
			if not role:
				continue
			row: dict[str, Any] = {"role": role, "content": content}
			if role == "process":
				row["trace_events"] = self._normalize_trace_events_for_chat(item.get("trace_events", []))
				row["collapsed"] = bool(item.get("collapsed", True))
			normalized.append(row)
		return normalized[-self.MAX_CHAT_SESSION_ITEMS :]

	def _normalize_chat_session_mode(self, value: Any) -> str:
		clean_mode = str(value or "default").strip().lower()
		if clean_mode not in self.CHAT_SESSION_MODES:
			clean_mode = "default"
		return clean_mode

	def _clean_chat_session_title_source(self, value: Any) -> str:
		text = str(value or "").strip()
		if not text:
			return ""
		text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
		text = re.sub(r"https?://\S+", " ", text, flags=re.IGNORECASE)
		text = re.sub(r"[\r\n\t]+", " ", text)
		text = re.sub(r"[#*_`~>\[\]{}<>《》【】“”\"']+", " ", text)
		text = re.sub(r"\s+", " ", text)
		return text.strip(" -_：:，,。.!！?？、;；")

	def _trim_chat_session_title(self, value: Any) -> str:
		text = self._clean_chat_session_title_source(value)
		if not text:
			return ""
		if re.search(r"[\u4e00-\u9fff]", text):
			text = re.sub(r"\s+", "", text)
		if len(text) <= self.CHAT_SESSION_TITLE_MAX_CHARS:
			return text
		return text[: self.CHAT_SESSION_TITLE_MAX_CHARS].strip()

	def _build_chat_session_title(self, value: Any) -> str:
		text = self._clean_chat_session_title_source(value)
		if text:
			text = re.split(r"[。！？!?；;]", text, maxsplit=1)[0].strip()
			prefix_patterns = (
				r"^(?:请|麻烦|帮我|帮忙|能不能|能否|可以)?(?:简单|详细)?"
				r"(?:解释|说明|讲解|分析|介绍|总结|概括|梳理|回答|说说|聊聊)(?:一下|下)?"
				r"(?:这个|这段|这句话|以下|下列|当前页|这页|关于)?",
				r"^(?:什么是|何为|啥是|如何理解|怎么理解|为什么|为何|请问)",
			)
			for pattern in prefix_patterns:
				text = re.sub(pattern, "", text, count=1).strip()
			suffix_patterns = (
				r"(?:是什么|是啥|什么意思|有何含义|的含义|的定义|的概念|的关系|的区别)$",
				r"(?:吗|呢|吧)$",
			)
			for pattern in suffix_patterns:
				text = re.sub(pattern, "", text, count=1).strip()
			generic_text = re.sub(r"[\s\W_]+", "", text, flags=re.UNICODE)
			if generic_text in {"这个", "这里", "这段", "这段话", "这句话", "当前页", "本页"}:
				text = ""
		return self._trim_chat_session_title(text) or "未命名会话"

	def _normalize_chat_session_history_entry(self, value: Any) -> dict[str, Any]:
		payload = value if isinstance(value, dict) else {}
		messages = self._normalize_chat_items(payload.get("messages", []))
		display_messages = self._normalize_chat_items(payload.get("display_messages", []))
		if not messages and not display_messages:
			return {}
		session_id = str(payload.get("session_id", "") or "").strip() or str(uuid.uuid4())
		title = str(payload.get("title", "") or "").strip()
		if not title:
			for item in display_messages:
				if str(item.get("role", "") or "").strip() == "user":
					title = str(item.get("content", "") or "").strip()
					break
			if not title:
				for item in messages:
					if str(item.get("role", "") or "").strip() == "user":
						title = str(item.get("content", "") or "").strip()
						break
		return {
			"session_id": session_id,
			"title": self._build_chat_session_title(title),
			"conversation_mode": self._normalize_chat_session_mode(payload.get("conversation_mode", "default")),
			"updated_at": float(payload.get("updated_at", time.time()) or time.time()),
			"messages": messages,
			"display_messages": display_messages,
			"session_memory": self._normalize_chat_session_memory(payload.get("session_memory", {})),
		}

	def _normalize_chat_session_history_items(self, rows: Any) -> list[dict[str, Any]]:
		items = rows if isinstance(rows, list) else []
		normalized: list[dict[str, Any]] = []
		seen_ids: set[str] = set()
		for item in items:
			normalized_item = self._normalize_chat_session_history_entry(item)
			if not normalized_item:
				continue
			session_id = str(normalized_item.get("session_id", "") or "").strip()
			if not session_id or session_id in seen_ids:
				continue
			seen_ids.add(session_id)
			normalized.append(normalized_item)
		normalized.sort(key=lambda item: float(item.get("updated_at", 0.0) or 0.0), reverse=True)
		return normalized[: self.MAX_CHAT_SESSION_HISTORY_ITEMS]

	def _normalize_chat_session_payload(self, value: Any) -> dict[str, Any]:
		payload = value if isinstance(value, dict) else {}
		history_items = self._normalize_chat_session_history_items(payload.get("history", []))
		return {
			"history": history_items,
			"messages": self._normalize_chat_items(payload.get("messages", [])),
			"display_messages": self._normalize_chat_items(payload.get("display_messages", [])),
			"conversation_mode": self._normalize_chat_session_mode(payload.get("conversation_mode", "default")),
			"session_memory": self._normalize_chat_session_memory(payload.get("session_memory", {})),
		}

	def _normalize_chat_session_memory(self, value: Any) -> dict[str, Any]:
		payload = value if isinstance(value, dict) else {}
		summary = payload.get("summary_json", {})
		if not isinstance(summary, dict):
			summary = {}
		try:
			covered = max(0, int(payload.get("covered_message_count", 0) or 0))
		except Exception:
			covered = 0
		try:
			updated_at = float(payload.get("updated_at", 0.0) or 0.0)
		except Exception:
			updated_at = 0.0
		try:
			summary_chars = int(payload.get("summary_chars", 0) or 0)
		except Exception:
			summary_chars = 0
		result: dict[str, Any] = {
			"summary_json": summary,
			"covered_message_count": covered,
			"updated_at": updated_at,
			"source_model": str(payload.get("source_model", "") or ""),
			"summary_chars": max(0, summary_chars),
		}
		if isinstance(payload.get("failed_at"), (int, float)):
			result["failed_at"] = float(payload.get("failed_at", 0.0) or 0.0)
		error = str(payload.get("error", "") or "").strip()
		if error:
			result["error"] = error[:500]
		return result

	def _normalize_book_skill_key(self, summary: str, kind: str = "") -> str:
		clean_summary = self._normalize_text_for_dedupe(summary)
		clean_kind = self._normalize_text_for_dedupe(kind) or "convention"
		return f"{clean_kind}:{clean_summary}"

	def _normalize_skill_priority(self, value: Any, default: int = 50) -> int:
		try:
			priority = int(value if value is not None else default)
		except Exception:
			priority = default
		return max(0, min(100, priority))

	def _normalize_skill_tags(self, value: Any) -> list[str]:
		if not isinstance(value, list):
			return []
		tags: list[str] = []
		seen: set[str] = set()
		for item in value:
			text = str(item or "").strip()
			if not text or text in seen:
				continue
			seen.add(text)
			tags.append(text)
		return tags

	def _normalize_skill_applies_to(self, value: Any) -> dict[str, list[str]]:
		payload = value if isinstance(value, dict) else {}
		result: dict[str, list[str]] = {}
		for key in ("modes", "book_ids", "filepaths"):
			items = self._normalize_skill_tags(payload.get(key, []))
			if items:
				result[key] = items
		return result

	def _should_drop_book_skill_candidate(self, summary: str, confidence: float) -> bool:
		clean_summary = self._normalize_text_for_dedupe(summary)
		if not clean_summary:
			return True
		if len(clean_summary) < 6:
			return True
		if float(confidence or 0.0) < self.BOOK_SKILL_MIN_CONFIDENCE:
			return True
		return False

	def _merge_book_skill_items(self, left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
		left_status = str(left.get("status", "candidate") or "candidate")
		right_status = str(right.get("status", "candidate") or "candidate")
		status_order = {"disabled": 0, "active": 1, "candidate": 2}
		best = dict(left)
		if status_order.get(right_status, 99) < status_order.get(left_status, 99):
			best["status"] = right_status
		best["confidence"] = max(float(left.get("confidence", 0.0) or 0.0), float(right.get("confidence", 0.0) or 0.0))
		best["hit_count"] = max(int(left.get("hit_count", 1) or 1), int(right.get("hit_count", 1) or 1))
		best["call_count"] = max(int(left.get("call_count", 0) or 0), int(right.get("call_count", 0) or 0))
		best["priority"] = max(
			self._normalize_skill_priority(left.get("priority", 50), 50),
			self._normalize_skill_priority(right.get("priority", 50), 50),
		)
		best["created_at"] = min(
			float(left.get("created_at", 0.0) or 0.0),
			float(right.get("created_at", 0.0) or 0.0),
		)
		best["last_seen_at"] = max(
			float(left.get("last_seen_at", 0.0) or 0.0),
			float(right.get("last_seen_at", 0.0) or 0.0),
		)
		best["last_used_at"] = max(
			float(left.get("last_used_at", 0.0) or 0.0),
			float(right.get("last_used_at", 0.0) or 0.0),
		)
		left_evidence = str(left.get("evidence", "") or "").strip()
		right_evidence = str(right.get("evidence", "") or "").strip()
		best["evidence"] = right_evidence if len(right_evidence) >= len(left_evidence) else left_evidence
		return best

	def _prune_book_skill_items(self, raw_skills: Any, now_ts: float | None = None) -> tuple[list[dict[str, Any]], bool]:
		now_ts = float(now_ts or time.time())
		normalized = self._normalize_book_skill_items(raw_skills)
		index: dict[str, dict[str, Any]] = {}
		for item in normalized:
			key = self._normalize_book_skill_key(item.get("summary", ""), item.get("kind", "convention"))
			existing = index.get(key)
			if existing is None:
				index[key] = dict(item)
			else:
				index[key] = self._merge_book_skill_items(existing, item)

		active: list[dict[str, Any]] = []
		candidates: list[dict[str, Any]] = []
		disabled: list[dict[str, Any]] = []
		for item in index.values():
			status = str(item.get("status", "candidate") or "candidate")
			last_seen_at = float(item.get("last_seen_at", 0.0) or 0.0)
			last_used_at = float(item.get("last_used_at", 0.0) or 0.0)
			hit_count = int(item.get("hit_count", 1) or 1)
			call_count = int(item.get("call_count", 0) or 0)
			confidence = float(item.get("confidence", 0.0) or 0.0)
			age_seconds = max(0.0, now_ts - last_seen_at) if last_seen_at > 0.0 else 0.0

			if status == "candidate":
				if hit_count <= 1 and confidence < 0.70 and age_seconds >= self.BOOK_SKILL_STALE_CANDIDATE_SECONDS:
					continue
				candidates.append(dict(item))
			elif status == "disabled":
				if last_used_at <= 0.0 and age_seconds >= self.BOOK_SKILL_STALE_DISABLED_SECONDS:
					continue
				disabled.append(dict(item))
			else:
				active.append(dict(item))

		active.sort(
			key=lambda item: (
				-int(item.get("priority", 50) or 50),
				-int(item.get("call_count", 0) or 0),
				-int(item.get("hit_count", 1) or 1),
				-float(item.get("confidence", 0.0) or 0.0),
				-float(item.get("last_used_at", 0.0) or 0.0),
				-float(item.get("last_seen_at", 0.0) or 0.0),
			)
		)
		candidates.sort(
			key=lambda item: (
				-int(item.get("priority", 50) or 50),
				-int(item.get("call_count", 0) or 0),
				-int(item.get("hit_count", 1) or 1),
				-float(item.get("confidence", 0.0) or 0.0),
				-float(item.get("last_seen_at", 0.0) or 0.0),
			)
		)
		disabled.sort(
			key=lambda item: (
				-float(item.get("last_seen_at", 0.0) or 0.0),
				-float(item.get("last_used_at", 0.0) or 0.0),
			)
		)

		pruned = active + candidates[: self.MAX_BOOK_SKILL_CANDIDATES] + disabled[: self.MAX_DISABLED_BOOK_SKILLS]
		changed = pruned != normalized
		return pruned, changed

	def _normalize_book_skill_items(self, raw_skills: Any) -> list[dict[str, Any]]:
		normalized: list[dict[str, Any]] = []
		if not isinstance(raw_skills, list):
			return normalized

		for item in raw_skills:
			if not isinstance(item, dict):
				continue
			summary = str(item.get("summary", "") or "").strip()
			if not summary:
				continue
			kind = str(item.get("kind", "convention") or "convention").strip().lower()
			if kind not in {"term", "convention", "structure", "workflow", "constraint"}:
				kind = "convention"
			status = str(item.get("status", "candidate") or "candidate").strip().lower()
			if status not in {"candidate", "active", "disabled"}:
				status = "candidate"
			try:
				confidence = float(item.get("confidence", 0.0) or 0.0)
			except Exception:
				confidence = 0.0
			confidence = max(0.0, min(1.0, confidence))
			try:
				hit_count = int(item.get("hit_count", 1) or 1)
			except Exception:
				hit_count = 1
			hit_count = max(1, hit_count)
			try:
				call_count = int(item.get("call_count", 0) or 0)
			except Exception:
				call_count = 0
			call_count = max(0, call_count)
			try:
				created_at = float(item.get("created_at", 0.0) or 0.0)
			except Exception:
				created_at = 0.0
			try:
				last_seen_at = float(item.get("last_seen_at", created_at) or created_at)
			except Exception:
				last_seen_at = created_at
			try:
				last_used_at = float(item.get("last_used_at", 0.0) or 0.0)
			except Exception:
				last_used_at = 0.0
			# 09.1: 透传新字段（prompt_body / when_to_use / allowed_tools / execution_mode）
			_prompt_body = str(item.get("prompt_body", "") or "").strip()
			_allowed_tools_raw = item.get("allowed_tools", [])
			_allowed_tools = [str(t).strip() for t in _allowed_tools_raw if str(t).strip()] if isinstance(_allowed_tools_raw, list) else []
			_when_to_use = str(item.get("when_to_use", "") or "").strip()
			_execution_mode = str(item.get("execution_mode", "inline") or "inline").strip().lower()
			if _execution_mode not in {"inline", "fork"}:
				_execution_mode = "inline"

			normalized.append(
				{
					"id": str(item.get("id", "") or str(uuid.uuid4())).strip(),
					"scope": "book",
					"summary": summary,
					"kind": kind,
					"status": status,
					"confidence": confidence,
					"hit_count": hit_count,
					"call_count": call_count,
					"evidence": str(item.get("evidence", "") or "").strip(),
					"source": str(item.get("source", "auto") or "auto").strip() or "auto",
					"source_ref": str(item.get("source_ref", "") or "").strip(),
					"priority": self._normalize_skill_priority(item.get("priority", 50), 50),
					"tags": self._normalize_skill_tags(item.get("tags", [])),
					"applies_to": self._normalize_skill_applies_to(item.get("applies_to", {})),
					"created_at": created_at,
					"last_seen_at": last_seen_at,
					"last_used_at": last_used_at,
					"prompt_body": _prompt_body,
					"allowed_tools": _allowed_tools,
					"when_to_use": _when_to_use,
					"execution_mode": _execution_mode,
				}
			)

		normalized.sort(
			key=lambda item: (
				0 if str(item.get("status", "candidate") or "candidate") == "active" else 1,
				-int(item.get("priority", 50) or 50),
				-int(item.get("call_count", 0) or 0),
				-int(item.get("hit_count", 1) or 1),
				-float(item.get("confidence", 0.0) or 0.0),
				-float(item.get("last_seen_at", 0.0) or 0.0),
			)
		)
		return normalized[:80]

	def _normalize_question_candidate_key(self, question: str, mode: str = "default", candidate_type: str = "follow_up") -> str:
		clean_question = self._normalize_text_for_dedupe(question)
		clean_mode = self._normalize_text_for_dedupe(mode) or "default"
		clean_type = self._normalize_text_for_dedupe(candidate_type) or "follow_up"
		return f"{clean_mode}:{clean_type}:{clean_question}"

	def _normalize_question_candidate_items(self, raw_items: Any) -> list[dict[str, Any]]:
		normalized: list[dict[str, Any]] = []
		if not isinstance(raw_items, list):
			return normalized

		for item in raw_items:
			if not isinstance(item, dict):
				continue
			question = str(item.get("question", "") or "").strip()
			if len(self._normalize_text_for_dedupe(question)) < 4:
				continue
			candidate_type = str(item.get("type", "follow_up") or "follow_up").strip().lower()
			if candidate_type not in {"follow_up", "validation", "review_prompt", "review_recall", "guided_question", "user_question"}:
				candidate_type = "follow_up"
			mode = str(item.get("mode", "default") or "default").strip().lower()
			if mode not in {"default", "socratic", "review"}:
				mode = "default"
			try:
				confidence = float(item.get("confidence", 0.0) or 0.0)
			except Exception:
				confidence = 0.0
			confidence = max(0.0, min(1.0, confidence))
			try:
				hit_count = int(item.get("hit_count", 1) or 1)
			except Exception:
				hit_count = 1
			hit_count = max(1, hit_count)
			try:
				created_at = float(item.get("created_at", 0.0) or 0.0)
			except Exception:
				created_at = 0.0
			try:
				last_seen_at = float(item.get("last_seen_at", created_at) or created_at)
			except Exception:
				last_seen_at = created_at
			page = item.get("page")
			page_value = int(page) if isinstance(page, int) and page > 0 else None
			normalized.append(
				{
					"id": str(item.get("id", "") or str(uuid.uuid4())).strip(),
					"question": question,
					"type": candidate_type,
					"mode": mode,
					"confidence": confidence,
					"answer_hint": str(item.get("answer_hint", "") or "").strip(),
					"source_excerpt": str(item.get("source_excerpt", "") or "").strip(),
					"selected_text": str(item.get("selected_text", "") or "").strip(),
					"page": page_value,
					"created_at": created_at,
					"last_seen_at": last_seen_at,
					"hit_count": hit_count,
				}
			)

		normalized.sort(
			key=lambda item: (
				-float(item.get("confidence", 0.0) or 0.0),
				-int(item.get("hit_count", 1) or 1),
				-float(item.get("last_seen_at", 0.0) or 0.0),
			)
		)
		return normalized[: self.MAX_QUESTION_CANDIDATES]

	def _clamp_review_index(self, value: Any, queue_items: list[dict[str, Any]]) -> int:
		try:
			index = int(value or 0)
		except Exception:
			index = 0
		if not queue_items:
			return 0
		return max(0, min(index, len(queue_items) - 1))

	def _build_review_queue_entry_id(self, source: str, key: str) -> str:
		clean_source = self._normalize_text_for_dedupe(source) or "review"
		clean_key = self._normalize_text_for_dedupe(key) or str(uuid.uuid4())
		return uuid.uuid5(uuid.NAMESPACE_URL, f"slicead-review:{clean_source}:{clean_key}").hex

	def _build_review_concept_identity(self, concept_text: str, fallback_key: str) -> tuple[str, str]:
		clean_text = str(concept_text or "").strip()
		clean_fallback = str(fallback_key or "").strip()
		identity_seed = clean_text or clean_fallback
		concept_id = self._build_review_queue_entry_id("concept", identity_seed)
		return concept_id, clean_text or clean_fallback

	def _build_review_queue_items(self, payload: dict[str, Any], max_queue_items: int = 12) -> list[dict[str, Any]]:
		queue_limit = max(1, min(int(max_queue_items or 12), self.MAX_REVIEW_QUEUE_ITEMS))
		queue_items: list[dict[str, Any]] = []
		seen_ids: set[str] = set()

		question_candidates = self._normalize_question_candidate_items(payload.get("question_candidates", []))
		for candidate in question_candidates:
			candidate_id = str(candidate.get("id", "") or "").strip()
			concept_id, concept_text = self._build_review_concept_identity(
				str(candidate.get("selected_text", "") or "").strip(),
				candidate_id or str(candidate.get("question", "") or ""),
			)
			queue_id = self._build_review_queue_entry_id("question_candidate", candidate_id or candidate.get("question", ""))
			if queue_id in seen_ids:
				continue
			seen_ids.add(queue_id)
			queue_items.append(
				{
					"id": queue_id,
					"source": "question_candidate",
					"candidate_id": candidate_id,
					"concept_id": concept_id,
					"concept_text": concept_text,
					"question": str(candidate.get("question", "") or "").strip(),
					"type": str(candidate.get("type", "review_prompt") or "review_prompt").strip().lower(),
					"mode": "review",
					"page": candidate.get("page"),
					"selected_text": str(candidate.get("selected_text", "") or "").strip(),
					"source_excerpt": str(candidate.get("source_excerpt", "") or "").strip(),
					"answer_hint": str(candidate.get("answer_hint", "") or "").strip(),
					"confidence": float(candidate.get("confidence", 0.0) or 0.0),
					"priority": int(round(float(candidate.get("confidence", 0.0) or 0.0) * 100.0)) + int(candidate.get("hit_count", 1) or 1),
					"last_seen_at": float(candidate.get("last_seen_at", 0.0) or 0.0),
					"review_count": 0,
					"correct_count": 0,
					"wrong_count": 0,
					"stuck_count": 0,
					"last_reviewed_at": 0.0,
					"last_result": "",
				}
			)
			if len(queue_items) >= queue_limit:
				return self._normalize_review_queue_items(queue_items)[:queue_limit]

		terms = payload.get("terms", [])
		if isinstance(terms, list):
			for term_item in terms:
				if not isinstance(term_item, dict):
					continue
				term = str(term_item.get("term", "") or "").strip()
				definition = str(term_item.get("definition", "") or "").strip()
				if len(self._normalize_text_for_dedupe(term)) < 2:
					continue
				queue_id = self._build_review_queue_entry_id("term", term)
				if queue_id in seen_ids:
					continue
				seen_ids.add(queue_id)
				queue_items.append(
					{
						"id": queue_id,
						"source": "term",
						"candidate_id": "",
						"concept_id": self._build_review_queue_entry_id("concept", term),
						"concept_text": term,
						"question": f"不看原文，你现在能解释“{term}”吗？",
						"type": "term_recall",
						"mode": "review",
						"page": None,
						"selected_text": term,
						"source_excerpt": definition,
						"answer_hint": definition,
						"confidence": 0.62,
						"priority": 48,
						"last_seen_at": float(term_item.get("updated_at", 0.0) or 0.0),
						"review_count": 0,
						"correct_count": 0,
						"wrong_count": 0,
						"stuck_count": 0,
						"last_reviewed_at": 0.0,
						"last_result": "",
					}
				)
				if len(queue_items) >= queue_limit:
					break

		return self._normalize_review_queue_items(queue_items)[:queue_limit]

	def _normalize_review_queue_items(self, raw_items: Any) -> list[dict[str, Any]]:
		normalized: list[dict[str, Any]] = []
		if not isinstance(raw_items, list):
			return normalized

		allowed_types = {
			"follow_up",
			"validation",
			"review_prompt",
			"review_recall",
			"guided_question",
			"user_question",
			"term_recall",
		}
		allowed_results = set(self.REVIEW_RESULT_MASTERY_DELTAS.keys())
		for item in raw_items:
			if not isinstance(item, dict):
				continue
			question = str(item.get("question", "") or "").strip()
			if len(self._normalize_text_for_dedupe(question)) < 4:
				continue
			item_type = str(item.get("type", "review_prompt") or "review_prompt").strip().lower()
			if item_type not in allowed_types:
				item_type = "review_prompt"
			source = str(item.get("source", "question_candidate") or "question_candidate").strip().lower()
			try:
				confidence = float(item.get("confidence", 0.0) or 0.0)
			except Exception:
				confidence = 0.0
			confidence = max(0.0, min(1.0, confidence))
			try:
				priority = int(item.get("priority", 0) or 0)
			except Exception:
				priority = 0
			page = item.get("page")
			page_value = int(page) if isinstance(page, int) and page > 0 else None
			try:
				last_seen_at = float(item.get("last_seen_at", 0.0) or 0.0)
			except Exception:
				last_seen_at = 0.0
			try:
				review_count = int(item.get("review_count", 0) or 0)
			except Exception:
				review_count = 0
			try:
				correct_count = int(item.get("correct_count", 0) or 0)
			except Exception:
				correct_count = 0
			try:
				wrong_count = int(item.get("wrong_count", 0) or 0)
			except Exception:
				wrong_count = 0
			try:
				stuck_count = int(item.get("stuck_count", 0) or 0)
			except Exception:
				stuck_count = 0
			try:
				last_reviewed_at = float(item.get("last_reviewed_at", 0.0) or 0.0)
			except Exception:
				last_reviewed_at = 0.0
			last_result = str(item.get("last_result", "") or "").strip().lower()
			if last_result not in allowed_results:
				last_result = ""
			urgency = max(0, priority)
			urgency += max(0, wrong_count) * 20
			urgency += max(0, stuck_count) * 12
			urgency -= max(0, correct_count) * 8
			if last_reviewed_at <= 0:
				urgency += 15
			else:
				age_days = max(0.0, (time.time() - last_reviewed_at) / 86400.0)
				urgency += int(min(20.0, age_days))
			entry_id = str(item.get("id", "") or "").strip()
			if not entry_id:
				entry_id = self._build_review_queue_entry_id(source, str(item.get("candidate_id", "") or item.get("concept_id", "") or question))
			normalized.append(
				{
					"id": entry_id,
					"source": source,
					"candidate_id": str(item.get("candidate_id", "") or "").strip(),
					"concept_id": str(item.get("concept_id", "") or "").strip(),
						"concept_text": str(item.get("concept_text", "") or item.get("selected_text", "") or "").strip(),
					"question": question,
					"type": item_type,
					"mode": "review",
					"page": page_value,
					"selected_text": str(item.get("selected_text", "") or "").strip(),
					"source_excerpt": str(item.get("source_excerpt", "") or "").strip(),
					"answer_hint": str(item.get("answer_hint", "") or "").strip(),
					"confidence": confidence,
					"priority": max(0, priority),
					"last_seen_at": last_seen_at,
					"review_count": max(0, review_count),
					"correct_count": max(0, correct_count),
					"wrong_count": max(0, wrong_count),
					"stuck_count": max(0, stuck_count),
					"last_reviewed_at": last_reviewed_at,
					"last_result": last_result,
					"urgency": max(0, int(urgency)),
				}
			)

		normalized.sort(
			key=lambda item: (
				-int(item.get("urgency", item.get("priority", 0)) or 0),
				-int(item.get("priority", 0) or 0),
				-float(item.get("confidence", 0.0) or 0.0),
				0 if isinstance(item.get("page"), int) else 1,
				int(item.get("page", 0) or 0),
				-float(item.get("last_seen_at", 0.0) or 0.0),
				str(item.get("question", "") or ""),
			)
		)
		return normalized[: self.MAX_REVIEW_QUEUE_ITEMS]

	def _normalize_review_state_payload(self, raw_payload: Any) -> dict[str, Any]:
		payload = raw_payload if isinstance(raw_payload, dict) else {}
		queue = self._normalize_review_queue_items(payload.get("queue", []))
		current_index = self._clamp_review_index(payload.get("current_index", 0), queue)
		active_item_id = str(payload.get("active_item_id", "") or "").strip()
		if active_item_id and not any(str(item.get("id", "") or "").strip() == active_item_id for item in queue):
			active_item_id = str(queue[current_index].get("id", "") or "").strip() if queue else ""
		try:
			queue_built_at = float(payload.get("queue_built_at", 0.0) or 0.0)
		except Exception:
			queue_built_at = 0.0
		try:
			updated_at = float(payload.get("updated_at", queue_built_at) or queue_built_at)
		except Exception:
			updated_at = queue_built_at
		try:
			last_started_at = float(payload.get("last_started_at", 0.0) or 0.0)
		except Exception:
			last_started_at = 0.0
		try:
			session_started_at = float(payload.get("session_started_at", last_started_at) or last_started_at)
		except Exception:
			session_started_at = last_started_at
		session_stats = self._normalize_review_session_stats(payload.get("session_stats", {}))
		completed_ids: list[str] = []
		raw_completed = payload.get("completed_item_ids", [])
		if isinstance(raw_completed, list):
			for item in raw_completed:
				clean = str(item or "").strip()
				if clean:
					completed_ids.append(clean)
		completed_ids = list(dict.fromkeys(completed_ids))[: self.MAX_REVIEW_HISTORY_ITEMS]
		return {
			"queue": queue,
			"current_index": current_index,
			"active_item_id": active_item_id,
			"queue_built_at": queue_built_at,
			"updated_at": updated_at,
			"last_started_at": last_started_at,
			"session_started_at": session_started_at,
			"session_stats": session_stats,
			"completed_item_ids": completed_ids,
		}

	def _normalize_review_session_stats(self, raw_payload: Any) -> dict[str, int]:
		payload = raw_payload if isinstance(raw_payload, dict) else {}
		stats: dict[str, int] = {}
		for key in ("correct", "wrong", "stuck"):
			try:
				value = int(payload.get(key, 0) or 0)
			except Exception:
				value = 0
			stats[key] = max(0, value)
		return stats

	def _normalize_concept_mastery_payload(self, raw_payload: Any) -> dict[str, dict[str, Any]]:
		if not isinstance(raw_payload, dict):
			return {}
		allowed_results = set(self.REVIEW_RESULT_MASTERY_DELTAS.keys())
		result: dict[str, dict[str, Any]] = {}
		for key, value in raw_payload.items():
			concept_id = str(key or "").strip()
			if not concept_id or not isinstance(value, dict):
				continue
			try:
				mastery = float(value.get("mastery", 0.0) or 0.0)
			except Exception:
				mastery = 0.0
			try:
				review_count = int(value.get("review_count", 0) or 0)
			except Exception:
				review_count = 0
			try:
				last_reviewed_at = float(value.get("last_reviewed_at", 0.0) or 0.0)
			except Exception:
				last_reviewed_at = 0.0
			try:
				correct_count = int(value.get("correct_count", 0) or 0)
			except Exception:
				correct_count = 0
			try:
				wrong_count = int(value.get("wrong_count", 0) or 0)
			except Exception:
				wrong_count = 0
			try:
				stuck_count = int(value.get("stuck_count", 0) or 0)
			except Exception:
				stuck_count = 0
			last_result = str(value.get("last_result", "") or "").strip().lower()
			if last_result not in allowed_results:
				last_result = ""
			concept_text = str(value.get("concept_text", "") or "").strip()
			result[concept_id] = {
				"mastery": max(0.0, min(1.0, mastery)),
				"review_count": max(0, review_count),
				"correct_count": max(0, correct_count),
				"wrong_count": max(0, wrong_count),
				"stuck_count": max(0, stuck_count),
				"last_reviewed_at": last_reviewed_at,
				"last_result": last_result,
				"concept_text": concept_text,
			}
		return result

	def _normalize_review_history_items(self, raw_items: Any) -> list[dict[str, Any]]:
		normalized: list[dict[str, Any]] = []
		if not isinstance(raw_items, list):
			return normalized
		allowed_results = {"asked", *self.REVIEW_RESULT_MASTERY_DELTAS.keys()}
		for item in raw_items:
			if not isinstance(item, dict):
				continue
			item_id = str(item.get("item_id", "") or "").strip()
			event = str(item.get("event", "asked") or "asked").strip().lower() or "asked"
			if event not in allowed_results:
				event = "asked"
			question = str(item.get("question", "") or "").strip()
			candidate_type = str(item.get("type", "review_prompt") or "review_prompt").strip().lower()
			concept_id = str(item.get("concept_id", "") or "").strip()
			concept_text = str(item.get("concept_text", "") or "").strip()
			page = item.get("page")
			page_value = int(page) if isinstance(page, int) and page > 0 else None
			try:
				ts = float(item.get("ts", 0.0) or 0.0)
			except Exception:
				ts = 0.0
			if not item_id and not question:
				continue
			normalized.append(
				{
					"item_id": item_id,
					"event": event,
					"concept_id": concept_id,
					"concept_text": concept_text,
					"question": question,
					"type": candidate_type,
					"page": page_value,
					"ts": ts,
				}
			)
		normalized.sort(key=lambda item: -float(item.get("ts", 0.0) or 0.0))
		return normalized[: self.MAX_REVIEW_HISTORY_ITEMS]

	def _apply_review_result_to_concept_mastery(
		self,
		concept_mastery: dict[str, dict[str, Any]],
		history_item: dict[str, Any],
		queue_item: Optional[dict[str, Any]] = None,
	) -> dict[str, dict[str, Any]]:
		event = str(history_item.get("event", "") or "").strip().lower()
		if event not in self.REVIEW_RESULT_MASTERY_DELTAS:
			return concept_mastery

		concept_id = str(history_item.get("concept_id", "") or "").strip()
		concept_text = str(history_item.get("concept_text", "") or "").strip()
		if isinstance(queue_item, dict):
			if not concept_id:
				concept_id = str(queue_item.get("concept_id", "") or "").strip()
			if not concept_text:
				concept_text = str(queue_item.get("concept_text", "") or queue_item.get("selected_text", "") or "").strip()
		if not concept_id:
			concept_id, concept_text = self._build_review_concept_identity(
				concept_text,
				str(history_item.get("question", "") or ""),
			)
		if not concept_id:
			return concept_mastery

		existing = dict(concept_mastery.get(concept_id, {})) if isinstance(concept_mastery.get(concept_id), dict) else {}
		correct_count = max(0, int(existing.get("correct_count", 0) or 0))
		wrong_count = max(0, int(existing.get("wrong_count", 0) or 0))
		stuck_count = max(0, int(existing.get("stuck_count", 0) or 0))
		if event == "correct":
			correct_count += 1
		elif event == "wrong":
			wrong_count += 1
		elif event == "stuck":
			stuck_count += 1

		review_count = correct_count + wrong_count + stuck_count
		mastery = 0.5
		mastery += self.REVIEW_RESULT_MASTERY_DELTAS["correct"] * correct_count
		mastery += self.REVIEW_RESULT_MASTERY_DELTAS["wrong"] * wrong_count
		mastery += self.REVIEW_RESULT_MASTERY_DELTAS["stuck"] * stuck_count
		mastery = max(0.0, min(1.0, mastery))
		try:
			last_reviewed_at = float(history_item.get("ts", 0.0) or 0.0)
		except Exception:
			last_reviewed_at = 0.0
		concept_mastery[concept_id] = {
			"mastery": mastery,
			"review_count": review_count,
			"correct_count": correct_count,
			"wrong_count": wrong_count,
			"stuck_count": stuck_count,
			"last_reviewed_at": last_reviewed_at,
			"last_result": event,
			"concept_text": concept_text,
		}
		return concept_mastery
