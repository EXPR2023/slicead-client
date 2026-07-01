import hashlib
import json
import os
import re
import time
from typing import Any, Optional

from slicead.data.library_repository import LibraryRepository
from slicead.data.reference_cache_repository import ReferenceCacheRepository
from slicead.infrastructure.pdf_service import PdfService


class ReferenceService:
	"""单书知识与知识图谱缓存服务。"""

	WRITE_MODE_READ_ONLY = "read_only"
	WRITE_MODE_MANUAL = "manual"
	WRITE_MODE_AUTO = "auto"

	AUTO_EXPAND_MIN_CONFIDENCE = 0.65
	AUTO_EXPAND_MAX_CHILDREN = 3
	AUTO_EXPAND_MAX_DEPTH = 1
	PRESERVE_EXTENSION_MIN_CONFIDENCE = 0.65

	def __init__(self, repository: LibraryRepository):
		self.repository = repository
		self.cache_repository = ReferenceCacheRepository(repository)
		self._write_mode = self.WRITE_MODE_MANUAL
		self._auto_write_cooldown_seconds = 8.0
		self._last_auto_write_ts: dict[str, float] = {}

	def set_write_mode(self, mode: str):
		clean = str(mode or "").strip().lower()
		if clean not in {self.WRITE_MODE_READ_ONLY, self.WRITE_MODE_MANUAL, self.WRITE_MODE_AUTO}:
			clean = self.WRITE_MODE_MANUAL
		self._write_mode = clean

	def get_write_mode(self) -> str:
		return self._write_mode

	def append_note(
		self,
		book_ref: str,
		note_text: str,
		page: Optional[int] = None,
		trigger_question: str = "",
		source_text: str = "",
		mode: Optional[str] = None,
	) -> tuple[bool, str]:
		effective_mode = self._resolve_write_mode(mode)
		if effective_mode == self.WRITE_MODE_READ_ONLY:
			return False, "当前知识库为只读模式，未写入"

		book_id, _ = self.cache_repository.resolve_book_identity(book_ref)
		if not book_id:
			return False, "无法定位当前书籍，未写入"

		if effective_mode == self.WRITE_MODE_AUTO:
			now = time.time()
			last_ts = self._last_auto_write_ts.get(book_id, 0.0)
			if (now - last_ts) < self._auto_write_cooldown_seconds:
				wait_s = int(max(1, self._auto_write_cooldown_seconds - (now - last_ts)))
				return False, f"自动写入限流中，请 {wait_s}s 后重试"
			self._last_auto_write_ts[book_id] = now

		return self.cache_repository.append_note(
			book_ref,
			note_text,
			page=page,
			trigger_question=trigger_question,
			source_text=source_text,
		)

	def merge_terms(
		self,
		book_ref: str,
		term_items: Any,
		mode: Optional[str] = None,
	) -> tuple[bool, str]:
		effective_mode = self._resolve_write_mode(mode)
		if effective_mode == self.WRITE_MODE_READ_ONLY:
			return False, "当前知识库为只读模式，术语未写入"
		return self.cache_repository.merge_terms(book_ref, term_items)

	def summarize_book_context(
		self,
		book_ref: str,
		max_notes: int = 8,
		max_terms: int = 16,
		max_chars: int = 1800,
	) -> str:
		return self.cache_repository.summarize_book_context(
			book_ref,
			max_notes=max_notes,
			max_terms=max_terms,
			max_chars=max_chars,
		)

	def get_question_candidates(self, book_ref: str, max_items: int = 20) -> list[dict[str, Any]]:
		return self.cache_repository.get_question_candidates(book_ref, max_items=max_items)

	def upsert_question_candidates(
		self,
		book_ref: str,
		candidates: list[dict[str, Any]],
		mode: Optional[str] = None,
	) -> list[dict[str, Any]]:
		effective_mode = self._resolve_write_mode(mode)
		if effective_mode == self.WRITE_MODE_READ_ONLY:
			return []
		return self.cache_repository.upsert_question_candidates(book_ref, candidates)

	def get_review_state(
		self,
		book_ref: str,
		max_queue_items: int = 12,
		rebuild_if_empty: bool = True,
	) -> dict[str, Any]:
		return self.cache_repository.get_review_state(
			book_ref,
			max_queue_items=max_queue_items,
			rebuild_if_empty=rebuild_if_empty,
		)

	def rebuild_review_queue(
		self,
		book_ref: str,
		max_queue_items: int = 12,
		mode: Optional[str] = None,
	) -> dict[str, Any]:
		effective_mode = self._resolve_write_mode(mode)
		if effective_mode == self.WRITE_MODE_READ_ONLY:
			return self.cache_repository.get_review_state(
				book_ref,
				max_queue_items=max_queue_items,
				rebuild_if_empty=False,
			)
		return self.cache_repository.rebuild_review_queue(book_ref, max_queue_items=max_queue_items)

	def save_review_state(
		self,
		book_ref: str,
		review_state: dict[str, Any],
		history_item: Optional[dict[str, Any]] = None,
		mode: Optional[str] = None,
	) -> dict[str, Any]:
		effective_mode = self._resolve_write_mode(mode)
		if effective_mode == self.WRITE_MODE_READ_ONLY:
			return self.cache_repository.get_review_state(book_ref, rebuild_if_empty=False)
		return self.cache_repository.save_review_state(book_ref, review_state, history_item=history_item)

	def import_review_results(
		self,
		review_records: list[dict[str, Any]],
		mode: Optional[str] = None,
	) -> dict[str, Any]:
		effective_mode = self._resolve_write_mode(mode)
		if effective_mode == self.WRITE_MODE_READ_ONLY:
			return {
				"ok": False,
				"applied_count": 0,
				"books_touched": 0,
				"unresolved_sources": [],
				"message": "当前知识库为只读模式，未导入复习结果",
			}

		records = [dict(item) for item in review_records if isinstance(item, dict)]
		if not records:
			return {
				"ok": False,
				"applied_count": 0,
				"books_touched": 0,
				"unresolved_sources": [],
				"message": "没有可导入的复习结果",
			}

		book_id_to_path: dict[str, str] = {}
		for filepath, book in self.repository.get_books_map().items():
			book_id = str(getattr(book, "book_id", "") or "").strip()
			if book_id:
				book_id_to_path[book_id] = str(filepath)

		states_by_path: dict[str, dict[str, Any]] = {}
		unresolved_sources: list[str] = []
		touched_books: set[str] = set()
		applied_count = 0

		records.sort(key=lambda item: float(item.get("reviewed_at", 0.0) or 0.0))
		for record in records:
			book_id = str(record.get("book_id", "") or "").strip()
			target_kind = str(record.get("target_kind", "") or "").strip().lower()
			target_id = str(record.get("target_id", "") or "").strip()
			event = str(record.get("event", "") or "").strip().lower()
			source = str(record.get("source", "") or "").strip()
			filepath = book_id_to_path.get(book_id, "")
			if not filepath:
				unresolved_sources.append(source or f"book:{book_id}:{target_kind}:{target_id}")
				continue

			state = states_by_path.get(filepath)
			if not isinstance(state, dict) or not state:
				state = self.cache_repository.get_review_state(filepath, rebuild_if_empty=True)

			queue_items = state.get("queue", []) if isinstance(state, dict) else []
			matched_item = None
			if isinstance(queue_items, list):
				for item in queue_items:
					if not isinstance(item, dict):
						continue
					if target_kind == "question":
						item_id = str(item.get("id", "") or "").strip()
						candidate_id = str(item.get("candidate_id", "") or "").strip()
						if target_id and target_id in {item_id, candidate_id}:
							matched_item = dict(item)
							break
					elif target_kind == "concept":
						concept_id = str(item.get("concept_id", "") or "").strip()
						if target_id and concept_id == target_id:
							matched_item = dict(item)
							break

			if target_kind == "question" and not isinstance(matched_item, dict):
				unresolved_sources.append(source or f"book:{book_id}:question:{target_id}")
				continue

			concept_id = str(record.get("target_id", "") or "").strip() if target_kind == "concept" else ""
			concept_text = ""
			question = ""
			candidate_type = "review_import"
			page = None
			item_id = ""
			if isinstance(matched_item, dict):
				item_id = str(matched_item.get("id", "") or "").strip() if target_kind == "question" else ""
				concept_id = concept_id or str(matched_item.get("concept_id", "") or "").strip()
				concept_text = str(matched_item.get("concept_text", "") or matched_item.get("selected_text", "") or "").strip()
				question = str(matched_item.get("question", "") or "").strip()
				candidate_type = str(matched_item.get("type", "review_import") or "review_import").strip().lower()
				page = matched_item.get("page")

			payload = self.cache_repository.load_book_cache(filepath)
			mastery_payload = payload.get("concept_mastery", {}) if isinstance(payload, dict) else {}
			if not concept_text and isinstance(mastery_payload, dict) and concept_id in mastery_payload:
				mastery_item = mastery_payload.get(concept_id, {})
				if isinstance(mastery_item, dict):
					concept_text = str(mastery_item.get("concept_text", "") or "").strip()

			history_item = {
				"item_id": item_id,
				"event": event,
				"concept_id": concept_id,
				"concept_text": concept_text,
				"question": question,
				"type": candidate_type,
				"page": page,
				"ts": float(record.get("reviewed_at", 0.0) or 0.0),
			}
			updated_state = self.cache_repository.save_review_state(filepath, state, history_item=history_item)
			states_by_path[filepath] = updated_state if isinstance(updated_state, dict) else state
			touched_books.add(book_id)
			applied_count += 1

		message = f"已导入 {applied_count} 条复习结果"
		if unresolved_sources:
			message = f"{message}，另有 {len(unresolved_sources)} 条未能匹配本地复习项"
		return {
			"ok": applied_count > 0,
			"applied_count": applied_count,
			"books_touched": len(touched_books),
			"unresolved_sources": unresolved_sources,
			"message": message,
		}

	def rebuild_retrieval_tree(
		self,
		book_ref: str,
		focus_texts: list[str] | None = None,
		max_topics: int = 6,
		max_concepts: int = 16,
		max_evidence: int = 36,
		overwrite: bool = True,
	) -> dict[str, Any]:
		_ = max_topics
		_ = max_evidence
		payload = self.cache_repository.load_book_cache(book_ref)
		terms = payload.get("terms", [])
		notes = payload.get("notes", [])
		if not isinstance(terms, list):
			terms = []
		if not isinstance(notes, list):
			notes = []

		existing_tree = payload.get("knowledge_tree", {})
		if not isinstance(existing_tree, dict):
			existing_tree = {}

		keywords = self._extract_focus_keywords(focus_texts or [])
		_, filepath = self.cache_repository.resolve_book_identity(book_ref)
		book_title = os.path.basename(str(filepath or "")) or "当前书籍"
		root_label = f"检索根: {' / '.join(keywords[:3])}" if keywords else f"检索根: {book_title}"

		toc_rows = self._load_normalized_toc_rows(filepath)
		if toc_rows:
			tree_payload = self._build_toc_trunk_tree(
				book_ref,
				root_label,
				keywords,
				toc_rows,
				focus_texts=focus_texts or [],
			)
		else:
			tree_payload = self._build_terms_fallback_tree(
				book_ref,
				root_label,
				keywords,
				terms,
				notes,
				max_concepts=max(1, int(max_concepts or 16)),
			)

		tree_payload = self._preserve_extensions_on_rebuild(
			existing_tree,
			tree_payload,
			min_confidence=self.PRESERVE_EXTENSION_MIN_CONFIDENCE,
			max_children_per_parent=self.AUTO_EXPAND_MAX_CHILDREN,
		)

		meta_payload = tree_payload.get("meta", {})
		if not isinstance(meta_payload, dict):
			meta_payload = {}
		meta_payload["node_count"] = len(tree_payload.get("nodes", []))
		meta_payload["edge_count"] = len(tree_payload.get("edges", []))
		meta_payload["updated_at"] = time.time()
		tree_payload["meta"] = meta_payload

		if overwrite:
			self.cache_repository.overwrite_knowledge_tree(book_ref, tree_payload)
		return tree_payload

	def pick_expand_parent_node_id(
		self,
		book_ref: str,
		selected_text: str = "",
		question: str = "",
	) -> str:
		payload = self.cache_repository.load_book_cache(book_ref)
		tree_payload = payload.get("knowledge_tree", {})
		if not isinstance(tree_payload, dict) or not isinstance(tree_payload.get("nodes", []), list):
			tree_payload = self.rebuild_retrieval_tree(book_ref, focus_texts=[selected_text, question], overwrite=True)

		nodes = tree_payload.get("nodes", []) if isinstance(tree_payload, dict) else []
		if not isinstance(nodes, list) or not nodes:
			return "ROOT"

		keywords = self._extract_focus_keywords([selected_text, question], max_keywords=8)
		if not keywords:
			keywords = self._extract_focus_keywords([selected_text], max_keywords=4)

		best_node_id = "ROOT"
		best_score = -1.0
		for item in nodes:
			if not isinstance(item, dict):
				continue
			node_id = str(item.get("id", "") or "").strip()
			node_type = str(item.get("type", "") or "").strip().lower()
			if node_type not in {"chapter", "section", "subsection"}:
				continue
			if not node_id:
				continue
			label = str(item.get("label", "") or "")
			summary = str(item.get("summary", "") or "")
			haystack = f"{label} {summary}".lower()
			match_score = 0.0
			for key in keywords:
				candidate = str(key or "").strip().lower()
				if candidate and candidate in haystack:
					match_score += 1.0

			level = int(item.get("level", 0) or 0)
			priority = min(0.4, level * 0.1)
			total_score = match_score + priority
			if total_score > best_score:
				best_score = total_score
				best_node_id = node_id

		return best_node_id or "ROOT"

	def expand_node_by_question(
		self,
		book_ref: str,
		parent_node_id: str,
		question: str,
		explanation: str,
		rag_references: list[dict[str, Any]] | None = None,
		min_confidence: float = AUTO_EXPAND_MIN_CONFIDENCE,
		max_children_per_parent: int = AUTO_EXPAND_MAX_CHILDREN,
	) -> dict[str, Any]:
		parent_id = str(parent_node_id or "").strip()
		if not parent_id:
			return {
				"ok": False,
				"persisted": 0,
				"reason": "missing_parent_id",
				"message": "缺少父节点ID",
			}

		book_payload = self.cache_repository.load_book_cache(book_ref)
		tree_payload = book_payload.get("knowledge_tree", {})
		if not isinstance(tree_payload, dict):
			tree_payload = {}
		nodes = tree_payload.get("nodes", [])
		if not isinstance(nodes, list):
			nodes = []

		parent_node = None
		for item in nodes:
			if not isinstance(item, dict):
				continue
			if str(item.get("id", "") or "").strip() == parent_id:
				parent_node = item
				break
		if not isinstance(parent_node, dict):
			return {
				"ok": False,
				"persisted": 0,
				"reason": "parent_not_found",
				"message": "父节点不存在",
			}

		parent_type = str(parent_node.get("type", "") or "").strip().lower()
		if parent_type == "extension":
			return {
				"ok": False,
				"persisted": 0,
				"reason": "depth_limit",
				"message": "扩展节点不支持继续向下自动扩展",
			}

		evidence_refs = self._collect_expand_evidence_refs(
			book_ref,
			question=question,
			explanation=explanation,
			rag_references=rag_references or [],
		)
		if not evidence_refs:
			return {
				"ok": False,
				"persisted": 0,
				"reason": "insufficient_evidence",
				"message": "缺少可回溯证据，未写入扩展节点",
			}

		candidates = self._extract_extension_candidates(
			question=question,
			explanation=explanation,
			rag_references=rag_references or [],
			evidence_refs=evidence_refs,
			max_candidates=max(3, int(max_children_per_parent or 3) * 2),
		)
		if not candidates:
			return {
				"ok": False,
				"persisted": 0,
				"reason": "no_candidates",
				"message": "未提炼出可写入的扩展点",
			}

		persisted = 0
		updated = 0
		threshold = max(0.0, min(1.0, float(min_confidence or self.AUTO_EXPAND_MIN_CONFIDENCE)))
		for item in candidates:
			confidence = float(item.get("confidence", 0.0) or 0.0)
			if confidence < threshold:
				continue
			ok, msg = self.cache_repository.append_knowledge_extension_node(
				book_ref,
				{
					"parent_id": parent_id,
					"label": str(item.get("label", "") or "").strip(),
					"summary": str(item.get("summary", "") or "").strip(),
					"type": "extension",
					"source": "auto_expand",
					"confidence": confidence,
					"trigger_question": str(question or "").strip(),
					"dedup_key": str(item.get("dedup_key", "") or "").strip(),
					"evidence_refs": evidence_refs,
				},
			)
			if not ok:
				continue
			persisted += 1
			if "去重" in str(msg):
				updated += 1

		if persisted <= 0:
			return {
				"ok": False,
				"persisted": 0,
				"updated": 0,
				"reason": "below_threshold",
				"message": "候选置信度未达到阈值，未写入",
			}

		self._enforce_extension_density(
			book_ref,
			max_children_per_parent=max(1, int(max_children_per_parent or self.AUTO_EXPAND_MAX_CHILDREN)),
		)

		return {
			"ok": True,
			"persisted": persisted,
			"updated": updated,
			"reason": "written",
			"message": f"已写入扩展节点 {persisted} 条",
		}

	def _rank_terms_for_tree(self, terms: list[dict[str, Any]], keywords: list[str], limit: int) -> list[dict[str, Any]]:
		if not isinstance(terms, list):
			return []
		lowered_keywords = [str(k).lower() for k in keywords if str(k).strip()]
		scored: list[tuple[float, dict[str, Any]]] = []
		for item in terms:
			if not isinstance(item, dict):
				continue
			term = str(item.get("term", "") or "").strip()
			if not term:
				continue
			definition = str(item.get("definition", "") or "").strip()
			aliases = item.get("aliases", [])
			if not isinstance(aliases, list):
				aliases = []
			haystack = " ".join([term, definition] + [str(x) for x in aliases]).lower()
			match_score = sum(1 for k in lowered_keywords if k and k in haystack)
			recency = float(item.get("updated_at", 0.0) or 0.0)
			score = (match_score * 10.0) + min(5.0, recency % 5.0)
			if lowered_keywords and match_score <= 0:
				score -= 2.0
			clone = dict(item)
			clone["_score"] = score
			scored.append((score, clone))

		scored.sort(key=lambda x: (-x[0], -float(x[1].get("updated_at", 0.0) or 0.0)))
		result = [item for _score, item in scored[: max(1, int(limit or 16))]]
		if lowered_keywords and not result:
			return [dict(item) for item in terms[: max(1, int(limit or 16))] if isinstance(item, dict)]
		return result

	def _collect_term_evidence_refs(self, term_item: dict[str, Any], notes: list[dict[str, Any]], limit: int = 3) -> list[dict[str, Any]]:
		term = str(term_item.get("term", "") or "").strip()
		evidences: list[dict[str, Any]] = []
		seen: set[str] = set()

		sources = term_item.get("sources", [])
		if isinstance(sources, list):
			for src in sources:
				raw = str(src or "").strip()
				if not raw:
					continue
				page_match = re.search(r"p\s*(\d{1,5})", raw, flags=re.IGNORECASE)
				page = int(page_match.group(1)) if page_match else None
				item = {
					"candidate_id": f"src:{raw}",
					"filepath": "",
					"book_title": "",
					"page": page,
					"summary": f"{term} 来源: {raw}",
					"snippet": "",
				}
				key = json.dumps(item, ensure_ascii=False, sort_keys=True)
				if key in seen:
					continue
				seen.add(key)
				evidences.append(item)
				if len(evidences) >= max(1, int(limit or 3)):
					return evidences

		for note in notes:
			if not isinstance(note, dict):
				continue
			text = str(note.get("text", "") or "")
			if not term or term.lower() not in text.lower():
				continue
			page_raw = note.get("page")
			try:
				page = int(page_raw) if isinstance(page_raw, int) and page_raw > 0 else None
			except Exception:
				page = None
			item = {
				"candidate_id": "note_link",
				"filepath": "",
				"book_title": "",
				"page": page,
				"summary": f"{term} 关联笔记证据",
				"snippet": self._normalize_note_snippet(text, max_chars=120),
			}
			key = json.dumps(item, ensure_ascii=False, sort_keys=True)
			if key in seen:
				continue
			seen.add(key)
			evidences.append(item)
			if len(evidences) >= max(1, int(limit or 3)):
				break

		return evidences

	def _resolve_write_mode(self, mode: Optional[str]) -> str:
		clean = str(mode or self._write_mode).strip().lower()
		if clean not in {self.WRITE_MODE_READ_ONLY, self.WRITE_MODE_MANUAL, self.WRITE_MODE_AUTO}:
			return self.WRITE_MODE_MANUAL
		return clean

	def _strip_invalid_surrogates(self, text: str) -> str:
		raw = str(text or "")
		return "".join(ch for ch in raw if not (0xD800 <= ord(ch) <= 0xDFFF))

	def _extract_focus_keywords(self, texts: list[str], max_keywords: int = 8) -> list[str]:
		result: list[str] = []
		seen: set[str] = set()
		noise_terms = {
			"调用", "工具", "文本", "回复", "生成", "构建", "图谱", "知识图谱",
			"不是", "而不是", "请", "帮我", "现在", "需要", "可以", "应该",
			"assistant", "ai", "tool", "graph", "knowledge",
		}

		for raw in texts:
			text = str(raw or "").strip()
			if not text:
				continue

			if 2 <= len(text) <= 40:
				norm_full = self._normalize_keyword(text)
				if norm_full and norm_full not in seen and norm_full not in noise_terms:
					seen.add(norm_full)
					result.append(text)
					if len(result) >= max_keywords:
						return result

			parts = re.split(r"[\s,，。；;、/\\|:\-\(\)\[\]{}\n\t]+", text)
			for part in parts:
				candidate = str(part or "").strip()
				if len(candidate) < 2 or len(candidate) > 24:
					continue
				if candidate.isdigit():
					continue
				norm = self._normalize_keyword(candidate)
				if not norm or norm in seen or norm in noise_terms:
					continue
				seen.add(norm)
				result.append(candidate)
				if len(result) >= max_keywords:
					return result

		return result

	def _normalize_keyword(self, value: str) -> str:
		text = str(value or "").lower().strip()
		text = re.sub(r"[\s\-_/|,，。；;、:：()\[\]{}'\"`]+", "", text)
		return text

	def _load_normalized_toc_rows(self, filepath: str | None) -> list[dict[str, Any]]:
		if not filepath:
			return []
		pdf_service = PdfService()
		raw_toc = pdf_service.get_toc(str(filepath))
		page_count = int(pdf_service.get_page_count(str(filepath)) or 0)
		return self._normalize_toc_rows(raw_toc, page_count=page_count)

	def _normalize_toc_rows(self, toc_rows: Any, page_count: int = 0) -> list[dict[str, Any]]:
		if not isinstance(toc_rows, list):
			return []
		result: list[dict[str, Any]] = []
		prev_level = 0
		for row in toc_rows:
			if not isinstance(row, (list, tuple)) or len(row) < 3:
				continue
			title = str(row[1] or "").strip()
			if not title:
				continue

			try:
				raw_level = int(row[0] or 1)
			except Exception:
				raw_level = 1
			if raw_level < 1:
				raw_level = 1
			if prev_level <= 0:
				level = 1
			elif raw_level > (prev_level + 1):
				level = prev_level + 1
			else:
				level = raw_level
			if level > 3:
				level = 3

			page = None
			try:
				page_raw = int(row[2] or 0)
				if page_raw > 0:
					if page_count > 0 and page_raw > page_count:
						page = None
					else:
						page = page_raw
			except Exception:
				page = None

			result.append(
				{
					"level": level,
					"title": title,
					"page": page,
				}
			)
			prev_level = level
		return result

	def _build_toc_node_id(self, node_type: str, path_key: str, used_ids: set[str]) -> str:
		prefix = {
			"chapter": "CH",
			"section": "SE",
			"subsection": "SU",
		}.get(str(node_type or "").strip().lower(), "ND")
		digest = hashlib.sha1(path_key.encode("utf-8", errors="ignore")).hexdigest()[:10]
		candidate = f"{prefix}_{digest}"
		if candidate not in used_ids:
			used_ids.add(candidate)
			return candidate
		idx = 2
		while True:
			next_candidate = f"{candidate}_{idx}"
			if next_candidate not in used_ids:
				used_ids.add(next_candidate)
				return next_candidate
			idx += 1

	def _build_toc_trunk_tree(
		self,
		book_ref: str,
		root_label: str,
		keywords: list[str],
		toc_rows: list[dict[str, Any]],
		focus_texts: list[str] | None = None,
	) -> dict[str, Any]:
		now_ts = time.time()
		nodes: list[dict[str, Any]] = [
			{
				"id": "ROOT",
				"label": root_label,
				"type": "root",
				"summary": "目录主干根节点",
				"level": 0,
				"score": 1.0,
				"parent_id": "",
				"source": "toc",
				"confidence": 1.0,
				"trigger_question": "",
				"dedup_key": "",
				"generated_at": now_ts,
				"evidence_refs": [],
			}
		]
		edges: list[dict[str, Any]] = []
		used_ids: set[str] = {"ROOT"}

		stack: list[dict[str, Any]] = []
		type_map = {1: "chapter", 2: "section", 3: "subsection"}
		for row in toc_rows:
			level = max(1, min(3, int(row.get("level", 1) or 1)))
			title = str(row.get("title", "") or "").strip()
			page = row.get("page")
			if not title:
				continue

			while len(stack) >= level:
				stack.pop()
			parent_id = "ROOT"
			if level > 1 and len(stack) >= (level - 1):
				parent_id = str(stack[level - 2].get("id", "ROOT") or "ROOT")

			path_titles = [str(item.get("title", "") or "").strip() for item in stack]
			path_key = "/".join(path_titles + [title]) + f"@{page or 0}"
			node_type = type_map.get(level, "subsection")
			node_id = self._build_toc_node_id(node_type, path_key, used_ids)

			evidence_refs = []
			if isinstance(page, int) and page > 0:
				evidence_refs.append(
					{
						"candidate_id": "toc",
						"filepath": "",
						"book_title": "",
						"page": page,
						"summary": f"目录条目: {title}",
						"snippet": "",
					}
				)

			nodes.append(
				{
					"id": node_id,
					"label": title,
					"type": node_type,
					"summary": "",
					"level": level,
					"score": 0.9,
					"parent_id": parent_id,
					"source": "toc",
					"confidence": 0.95,
					"trigger_question": "",
					"dedup_key": "",
					"generated_at": now_ts,
					"evidence_refs": evidence_refs,
				}
			)
			edges.append({"source": parent_id, "target": node_id, "relation": ""})
			stack.append({"id": node_id, "title": title, "level": level})

		forced_hint = self._extract_forced_root_hint(focus_texts or [])
		selected_root_id, forced_applied = self._select_toc_root_node_id(
			nodes,
			keywords=keywords,
			forced_hint=forced_hint,
		)
		selected_root_label = ""
		for item in nodes:
			if not isinstance(item, dict):
				continue
			if str(item.get("id", "") or "").strip() == selected_root_id:
				selected_root_label = str(item.get("label", "") or "").strip()
				break

		display_root_label = root_label
		if selected_root_label:
			display_root_label = f"根节点: {selected_root_label}"
		if forced_applied and selected_root_label:
			display_root_label = f"根节点(强制): {selected_root_label}"

		pruned_nodes, pruned_edges = self._prune_and_rebase_tree(
			nodes,
			edges,
			root_node_id=selected_root_id,
			max_depth=2,
			root_label=display_root_label,
		)

		return {
			"root": {
				"id": "ROOT",
				"label": display_root_label,
				"focus_keywords": keywords,
				"forced_root_hint": forced_hint,
				"selected_root_node_id": selected_root_id,
				"root_strategy": "forced_hint" if forced_applied else "closest_parent",
				"updated_at": now_ts,
			},
			"nodes": pruned_nodes,
			"edges": pruned_edges,
			"meta": {
				"builder": "toc-trunk-v2",
				"book_ref": str(book_ref),
				"focus_keywords": keywords,
				"fallback_mode": "none",
				"forced_root_hint": forced_hint,
				"selected_root_node_id": selected_root_id,
				"root_strategy": "forced_hint" if forced_applied else "closest_parent",
				"updated_at": now_ts,
			},
		}

	def _extract_forced_root_hint(self, focus_texts: list[str]) -> str:
		if not isinstance(focus_texts, list):
			return ""
		merged = "\n".join(str(item or "") for item in focus_texts if str(item or "").strip())
		if not merged:
			return ""

		patterns = [
			r"(?:强制根节点|指定根节点|根节点指定|根节点)\s*[:：]\s*([^\n，。；;:：]{2,40})",
			r"(?:以|将|把)\s*[《\"“]?([^\n，。；;:：]{2,40}?)[》\"”]?\s*为根",
			r"(?:根节点|根)\s*(?:设为|指定为|锁定为|固定为)\s*[《\"“]?([^\n，。；;:：]{2,40})[》\"”]?",
			r"(?:只看|仅看|聚焦|focus\s*on)\s*[《\"“]?([^\n，。；;:：]{2,40})[》\"”]?",
			r"(?:root|根)\s*[:：=]\s*([^\n，。；;]{2,40})",
		]
		for pattern in patterns:
			match = re.search(pattern, merged, flags=re.IGNORECASE)
			if not match:
				continue
			hint = str(match.group(1) or "").strip()
			hint = hint.strip('"“”《》')
			if hint:
				return hint
		return ""

	def _select_toc_root_node_id(
		self,
		nodes: list[dict[str, Any]],
		keywords: list[str],
		forced_hint: str,
	) -> tuple[str, bool]:
		node_map: dict[str, dict[str, Any]] = {}
		candidates: list[dict[str, Any]] = []
		for item in nodes:
			if not isinstance(item, dict):
				continue
			node_id = str(item.get("id", "") or "").strip()
			node_type = str(item.get("type", "") or "").strip().lower()
			if not node_id:
				continue
			node_map[node_id] = item
			if node_type in {"chapter", "section", "subsection"}:
				candidates.append(item)

		if not candidates:
			return "ROOT", False

		if forced_hint:
			forced_norm = self._normalize_keyword(forced_hint)
			best_forced = ""
			best_forced_score = -1
			for item in candidates:
				label = str(item.get("label", "") or "").strip()
				label_norm = self._normalize_keyword(label)
				score = 0
				if forced_norm and forced_norm == label_norm:
					score += 10
				if forced_norm and forced_norm in label_norm:
					score += 6
				if label_norm and label_norm in forced_norm:
					score += 4
				if str(forced_hint).strip() and str(forced_hint).strip() in label:
					score += 2
				if score > best_forced_score:
					best_forced_score = score
					best_forced = str(item.get("id", "") or "").strip()
			if best_forced and best_forced_score > 0:
				return best_forced, True

		lowered_keywords = [str(k).lower() for k in keywords if str(k).strip()]
		if not lowered_keywords:
			for item in candidates:
				if str(item.get("type", "") or "").strip().lower() == "chapter":
					return str(item.get("id", "") or "").strip() or "ROOT", False
			return str(candidates[0].get("id", "") or "").strip() or "ROOT", False
		best_id = ""
		best_score = -1.0
		for item in candidates:
			node_id = str(item.get("id", "") or "").strip()
			label = str(item.get("label", "") or "")
			haystack = label.lower()
			match_score = sum(1.0 for key in lowered_keywords if key and key in haystack)
			level = int(item.get("level", 0) or 0)
			depth_bonus = 0.15 * min(3, max(1, level))
			total = match_score + depth_bonus
			if total > best_score:
				best_score = total
				best_id = node_id

		if not best_id:
			for item in candidates:
				if str(item.get("type", "") or "").strip().lower() == "chapter":
					best_id = str(item.get("id", "") or "").strip()
					break
		if not best_id:
			best_id = str(candidates[0].get("id", "") or "").strip()

		best_node = node_map.get(best_id, {})
		parent_id = str(best_node.get("parent_id", "") or "").strip()
		parent_node = node_map.get(parent_id)
		if isinstance(parent_node, dict):
			parent_type = str(parent_node.get("type", "") or "").strip().lower()
			if parent_type in {"chapter", "section", "subsection"}:
				return parent_id, False
		return best_id or "ROOT", False

	def _prune_and_rebase_tree(
		self,
		nodes: list[dict[str, Any]],
		edges: list[dict[str, Any]],
		root_node_id: str,
		max_depth: int,
		root_label: str,
	) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
		node_map: dict[str, dict[str, Any]] = {}
		for item in nodes:
			if not isinstance(item, dict):
				continue
			node_id = str(item.get("id", "") or "").strip()
			if node_id:
				node_map[node_id] = dict(item)

		if root_node_id not in node_map:
			return nodes, edges

		children_map: dict[str, list[str]] = {}
		for item in edges:
			if not isinstance(item, dict):
				continue
			source = str(item.get("source", "") or "").strip()
			target = str(item.get("target", "") or "").strip()
			if not source or not target:
				continue
			children_map.setdefault(source, []).append(target)

		max_depth = max(1, int(max_depth or 2))
		queue: list[tuple[str, int]] = [(root_node_id, 0)]
		keep_ids: set[str] = set()
		while queue:
			current_id, depth = queue.pop(0)
			if current_id in keep_ids:
				continue
			keep_ids.add(current_id)
			if depth >= max_depth:
				continue
			for child_id in children_map.get(current_id, []):
				if child_id in node_map:
					queue.append((child_id, depth + 1))

		root_node = node_map.get(root_node_id, {})
		root_level = int(root_node.get("level", 0) or 0)
		trimmed_nodes: list[dict[str, Any]] = []
		for node_id in keep_ids:
			item = node_map.get(node_id)
			if not isinstance(item, dict):
				continue
			new_item = dict(item)
			if node_id == root_node_id:
				new_item["id"] = "ROOT"
				new_item["type"] = "root"
				new_item["label"] = root_label
				new_item["parent_id"] = ""
				new_item["level"] = 0
				new_item["source"] = "toc_focus"
			else:
				parent_id = str(new_item.get("parent_id", "") or "").strip()
				if parent_id == root_node_id:
					new_item["parent_id"] = "ROOT"
				try:
					old_level = int(new_item.get("level", 0) or 0)
				except Exception:
					old_level = 0
				new_item["level"] = max(1, old_level - root_level)
			trimmed_nodes.append(new_item)

		id_map = {root_node_id: "ROOT"}
		for item in trimmed_nodes:
			if not isinstance(item, dict):
				continue
			nid = str(item.get("id", "") or "").strip()
			if nid and nid != "ROOT":
				id_map[nid] = nid

		trimmed_edges: list[dict[str, Any]] = []
		for item in edges:
			if not isinstance(item, dict):
				continue
			source = str(item.get("source", "") or "").strip()
			target = str(item.get("target", "") or "").strip()
			if source not in keep_ids or target not in keep_ids:
				continue
			new_source = "ROOT" if source == root_node_id else source
			new_target = "ROOT" if target == root_node_id else target
			if new_target == "ROOT":
				continue
			trimmed_edges.append({"source": new_source, "target": new_target, "relation": ""})

		trimmed_nodes.sort(
			key=lambda x: (
				0 if str(x.get("id", "") or "") == "ROOT" else 1,
				int(x.get("level", 0) or 0),
				str(x.get("label", "") or ""),
			)
		)
		return trimmed_nodes, trimmed_edges

	def _build_terms_fallback_tree(
		self,
		book_ref: str,
		root_label: str,
		keywords: list[str],
		terms: list[dict[str, Any]],
		notes: list[dict[str, Any]],
		max_concepts: int,
	) -> dict[str, Any]:
		now_ts = time.time()
		nodes: list[dict[str, Any]] = [
			{
				"id": "ROOT",
				"label": root_label,
				"type": "root",
				"summary": "无目录，已回退到术语主干",
				"level": 0,
				"score": 1.0,
				"parent_id": "",
				"source": "terms_fallback",
				"confidence": 1.0,
				"trigger_question": "",
				"dedup_key": "",
				"generated_at": now_ts,
				"evidence_refs": [],
			}
		]
		edges: list[dict[str, Any]] = []

		selected_terms = self._rank_terms_for_tree(terms, keywords, limit=max(1, int(max_concepts or 16)))
		for idx, term_item in enumerate(selected_terms, start=1):
			term = str(term_item.get("term", "") or "").strip()
			if not term:
				continue
			definition = str(term_item.get("definition", "") or "").strip()
			evidence_refs = self._collect_term_evidence_refs(term_item, notes, limit=3)
			score = float(term_item.get("_score", 0.0) or 0.0)
			confidence = max(0.2, min(0.9, 0.4 + (score / 20.0)))
			node_id = f"FB_{idx}"
			nodes.append(
				{
					"id": node_id,
					"label": term,
					"type": "section",
					"summary": definition,
					"level": 1,
					"score": score,
					"parent_id": "ROOT",
					"source": "terms_fallback",
					"confidence": confidence,
					"trigger_question": "",
					"dedup_key": self._hash_dedup_key(term),
					"generated_at": now_ts,
					"evidence_refs": evidence_refs,
				}
			)
			edges.append({"source": "ROOT", "target": node_id, "relation": ""})

		return {
			"root": {
				"id": "ROOT",
				"label": root_label,
				"focus_keywords": keywords,
				"updated_at": now_ts,
			},
			"nodes": nodes,
			"edges": edges,
			"meta": {
				"builder": "toc-trunk-v2",
				"book_ref": str(book_ref),
				"focus_keywords": keywords,
				"fallback_mode": "terms",
				"updated_at": now_ts,
			},
		}

	def _preserve_extensions_on_rebuild(
		self,
		existing_tree: dict[str, Any],
		new_tree: dict[str, Any],
		min_confidence: float,
		max_children_per_parent: int,
	) -> dict[str, Any]:
		old_nodes = existing_tree.get("nodes", []) if isinstance(existing_tree, dict) else []
		if not isinstance(old_nodes, list):
			old_nodes = []

		nodes = list(new_tree.get("nodes", [])) if isinstance(new_tree.get("nodes", []), list) else []
		edges = list(new_tree.get("edges", [])) if isinstance(new_tree.get("edges", []), list) else []

		node_map = {}
		for item in nodes:
			if not isinstance(item, dict):
				continue
			node_id = str(item.get("id", "") or "").strip()
			if node_id:
				node_map[node_id] = item

		best_by_key: dict[str, dict[str, Any]] = {}
		for item in old_nodes:
			if not isinstance(item, dict):
				continue
			if str(item.get("type", "") or "").strip().lower() != "extension":
				continue
			parent_id = str(item.get("parent_id", "") or "").strip()
			if parent_id not in node_map:
				continue
			try:
				confidence = float(item.get("confidence", 0.0) or 0.0)
			except Exception:
				confidence = 0.0
			if confidence < float(min_confidence or 0.0):
				continue

			dedup_key = str(item.get("dedup_key", "") or "").strip()
			if not dedup_key:
				dedup_key = self._hash_dedup_key(str(item.get("label", "") or ""))
			bucket_key = f"{parent_id}|{dedup_key}"

			old_best = best_by_key.get(bucket_key)
			if not isinstance(old_best, dict):
				best_by_key[bucket_key] = dict(item)
				continue

			try:
				old_conf = float(old_best.get("confidence", 0.0) or 0.0)
			except Exception:
				old_conf = 0.0
			try:
				old_ts = float(old_best.get("generated_at", 0.0) or 0.0)
			except Exception:
				old_ts = 0.0
			try:
				new_ts = float(item.get("generated_at", 0.0) or 0.0)
			except Exception:
				new_ts = 0.0
			if confidence > old_conf or (confidence == old_conf and new_ts > old_ts):
				best_by_key[bucket_key] = dict(item)

		used_ids = {str(item.get("id", "") or "").strip() for item in nodes if isinstance(item, dict)}
		for item in best_by_key.values():
			parent_id = str(item.get("parent_id", "") or "").strip()
			parent_node = node_map.get(parent_id)
			if not isinstance(parent_node, dict):
				continue

			node_id = str(item.get("id", "") or "").strip()
			if not node_id or node_id in used_ids:
				node_id = f"X{hashlib.sha1((parent_id + str(item.get('dedup_key', ''))).encode('utf-8', errors='ignore')).hexdigest()[:10]}"
				if node_id in used_ids:
					node_id = f"{node_id}_{int(time.time())}"
			used_ids.add(node_id)

			parent_level = int(parent_node.get("level", 0) or 0)
			item["id"] = node_id
			item["type"] = "extension"
			item["parent_id"] = parent_id
			item["level"] = parent_level + 1
			item["source"] = str(item.get("source", "auto_expand") or "auto_expand").strip() or "auto_expand"
			if not isinstance(item.get("evidence_refs", []), list):
				item["evidence_refs"] = []
			nodes.append(item)
			edges.append({"source": parent_id, "target": node_id, "relation": ""})

		trimmed_nodes, trimmed_edges = self._enforce_extension_density_payload(
			nodes,
			edges,
			max_children_per_parent=max(1, int(max_children_per_parent or self.AUTO_EXPAND_MAX_CHILDREN)),
		)
		new_tree["nodes"] = trimmed_nodes
		new_tree["edges"] = trimmed_edges
		return new_tree

	def _enforce_extension_density_payload(
		self,
		nodes: list[dict[str, Any]],
		edges: list[dict[str, Any]],
		max_children_per_parent: int,
	) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
		ext_by_parent: dict[str, list[dict[str, Any]]] = {}
		keep_ids: set[str] = set()
		for item in nodes:
			if not isinstance(item, dict):
				continue
			node_id = str(item.get("id", "") or "").strip()
			if not node_id:
				continue
			node_type = str(item.get("type", "") or "").strip().lower()
			if node_type != "extension":
				keep_ids.add(node_id)
				continue
			parent_id = str(item.get("parent_id", "") or "").strip()
			ext_by_parent.setdefault(parent_id, []).append(item)

		for parent_id, items in ext_by_parent.items():
			sorted_items = sorted(
				items,
				key=lambda x: (
					-float(x.get("confidence", 0.0) or 0.0),
					-float(x.get("generated_at", 0.0) or 0.0),
				),
			)
			for item in sorted_items[: max(1, int(max_children_per_parent or 3))]:
				node_id = str(item.get("id", "") or "").strip()
				if node_id:
					keep_ids.add(node_id)

		trimmed_nodes: list[dict[str, Any]] = []
		for item in nodes:
			if not isinstance(item, dict):
				continue
			node_id = str(item.get("id", "") or "").strip()
			if node_id and node_id in keep_ids:
				trimmed_nodes.append(item)

		trimmed_edges: list[dict[str, Any]] = []
		for item in edges:
			if not isinstance(item, dict):
				continue
			source = str(item.get("source", "") or "").strip()
			target = str(item.get("target", "") or "").strip()
			if source in keep_ids and target in keep_ids:
				trimmed_edges.append(item)

		return trimmed_nodes, trimmed_edges

	def _enforce_extension_density(self, book_ref: str, max_children_per_parent: int):
		payload = self.cache_repository.load_book_cache(book_ref)
		tree_payload = payload.get("knowledge_tree", {})
		if not isinstance(tree_payload, dict):
			return
		nodes = tree_payload.get("nodes", [])
		edges = tree_payload.get("edges", [])
		if not isinstance(nodes, list) or not isinstance(edges, list):
			return

		trimmed_nodes, trimmed_edges = self._enforce_extension_density_payload(
			nodes,
			edges,
			max_children_per_parent=max_children_per_parent,
		)
		if len(trimmed_nodes) == len(nodes) and len(trimmed_edges) == len(edges):
			return
		tree_payload["nodes"] = trimmed_nodes
		tree_payload["edges"] = trimmed_edges
		self.cache_repository.overwrite_knowledge_tree(book_ref, tree_payload)

	def _collect_expand_evidence_refs(
		self,
		book_ref: str,
		question: str,
		explanation: str,
		rag_references: list[dict[str, Any]],
	) -> list[dict[str, Any]]:
		refs: list[dict[str, Any]] = []
		seen: set[str] = set()
		for item in rag_references:
			if not isinstance(item, dict):
				continue
			candidate_id = str(item.get("candidate_id", "") or "").strip()
			filepath = str(item.get("filepath", "") or "").strip()
			book_title = str(item.get("book_title", "") or "").strip()
			summary = str(item.get("summary", "") or "").strip()
			snippet = str(item.get("snippet", "") or "").strip()
			try:
				page = int(item.get("page", 0) or 0)
			except Exception:
				page = 0
			if page <= 0:
				page = None
			ref = {
				"candidate_id": candidate_id,
				"filepath": filepath,
				"book_title": book_title,
				"page": page,
				"summary": summary,
				"snippet": snippet,
			}
			key = json.dumps(ref, ensure_ascii=False, sort_keys=True)
			if key in seen:
				continue
			seen.add(key)
			refs.append(ref)

		if refs:
			return refs[:8]

		# 无检索引用时，尝试从回答文本提取页码证据。
		page_numbers = self._extract_page_numbers(f"{question}\n{explanation}")
		if not page_numbers:
			return []
		_, filepath = self.cache_repository.resolve_book_identity(book_ref)
		for page in page_numbers[:5]:
			refs.append(
				{
					"candidate_id": "answer_page_hint",
					"filepath": str(filepath or ""),
					"book_title": "",
					"page": page,
					"summary": f"回答中提及第{page}页",
					"snippet": "",
				}
			)
		return refs[:8]

	def _extract_page_numbers(self, text: str) -> list[int]:
		source = str(text or "")
		if not source:
			return []
		pages: list[int] = []
		for pattern in (r"第\s*(\d{1,5})\s*页", r"页\s*(\d{1,5})", r"(?:page|p)\s*(\d{1,5})"):
			for token in re.findall(pattern, source, flags=re.IGNORECASE):
				try:
					value = int(token)
				except Exception:
					continue
				if value > 0 and value not in pages:
					pages.append(value)
		return pages

	def _extract_extension_candidates(
		self,
		question: str,
		explanation: str,
		rag_references: list[dict[str, Any]],
		evidence_refs: list[dict[str, Any]],
		max_candidates: int,
	) -> list[dict[str, Any]]:
		ref_phrases = self._extract_candidate_phrases_from_references(rag_references, max_items=max_candidates)
		text_phrases = self._extract_candidate_phrases_from_text(
			f"{question}\n{explanation}",
			max_items=max_candidates,
		)

		results: list[dict[str, Any]] = []
		seen_keys: set[str] = set()
		has_page_evidence = any(isinstance(item.get("page"), int) and int(item.get("page") or 0) > 0 for item in evidence_refs)

		for phrase in ref_phrases:
			dedup_key = self._hash_dedup_key(phrase)
			if dedup_key in seen_keys:
				continue
			seen_keys.add(dedup_key)
			confidence = 0.68 + (0.08 if has_page_evidence else 0.0)
			if phrase in explanation:
				confidence += 0.06
			results.append(
				{
					"label": phrase,
					"summary": self._pick_sentence_for_phrase(explanation, phrase),
					"confidence": min(0.95, confidence),
					"dedup_key": dedup_key,
				}
			)
			if len(results) >= max_candidates:
				return results

		for phrase in text_phrases:
			dedup_key = self._hash_dedup_key(phrase)
			if dedup_key in seen_keys:
				continue
			seen_keys.add(dedup_key)
			confidence = 0.56 + (0.08 if has_page_evidence else 0.0)
			if phrase in question:
				confidence += 0.03
			if phrase in explanation:
				confidence += 0.03
			results.append(
				{
					"label": phrase,
					"summary": self._pick_sentence_for_phrase(explanation, phrase),
					"confidence": min(0.9, confidence),
					"dedup_key": dedup_key,
				}
			)
			if len(results) >= max_candidates:
				break

		return results

	def _extract_candidate_phrases_from_references(self, rag_references: list[dict[str, Any]], max_items: int) -> list[str]:
		texts: list[str] = []
		for item in rag_references:
			if not isinstance(item, dict):
				continue
			summary = str(item.get("summary", "") or "").strip()
			snippet = str(item.get("snippet", "") or "").strip()
			if summary:
				texts.append(summary)
			if snippet:
				texts.append(snippet)
		return self._extract_candidate_phrases_from_text("\n".join(texts), max_items=max_items)

	def _extract_candidate_phrases_from_text(self, text: str, max_items: int) -> list[str]:
		parts = re.split(r"[。！？!?,，；;:\n\r\t]+", str(text or ""))
		result: list[str] = []
		seen: set[str] = set()
		for item in parts:
			phrase = str(item or "").strip()
			phrase = re.sub(r"^[\-•\d\.\)\(\s]+", "", phrase)
			phrase = re.sub(r"\s+", " ", phrase)
			if len(phrase) < 4:
				continue
			if len(phrase) > 28:
				phrase = phrase[:28].rstrip()
			norm = self._normalize_keyword(phrase)
			if not norm or norm in seen:
				continue
			seen.add(norm)
			result.append(phrase)
			if len(result) >= max(1, int(max_items or 3)):
				break
		return result

	def _pick_sentence_for_phrase(self, explanation: str, phrase: str) -> str:
		text = str(explanation or "").strip()
		if not text:
			return phrase
		for part in re.split(r"[。！？!?\n]", text):
			sentence = str(part or "").strip()
			if not sentence:
				continue
			if phrase and phrase in sentence:
				return sentence[:120]
		return text[:120]

	def _hash_dedup_key(self, text: str) -> str:
		norm = self._normalize_keyword(text)
		if not norm:
			return ""
		return hashlib.sha1(norm.encode("utf-8", errors="ignore")).hexdigest()[:16]

	def _normalize_note_snippet(self, text: str, max_chars: int = 72) -> str:
		raw = str(text or "").strip()
		if not raw:
			return ""
		raw = raw.replace("\r", "\n")
		raw = re.sub(r"[`*_>#]+", " ", raw)
		raw = re.sub(r"\s+", " ", raw).strip()

		for prefix in ("选中:", "解释:", "用户问题:"):
			if raw.startswith(prefix):
				raw = raw[len(prefix):].strip()

		if len(raw) > max(24, int(max_chars or 72)):
			raw = raw[: max(24, int(max_chars or 72)) - 1].rstrip() + "..."
		return raw
