import json
import os
import re
import shutil
import threading
import uuid
import time
import hashlib
from typing import List, Optional, Dict, Any
from dataclasses import asdict

from slicead.domain.models import (
    Book,
    Collection,
    BookAgent,
    Bookmark,
    OcrSettings,
    StructureStatus,
    StyleSettings,
    LlmSettings,
    SyncAccountSettings,
    SyncState,
    SyncMergeStatus,
    normalize_tool_capability_mode,
)
from slicead.app import debug


SETTINGS_SYNC_KEY = "__settings__"
COLLECTIONS_SYNC_KEY = "__collections__"
LLM_DATA_SYNC_KEY = "__llm_data__"
EXAM_DATA_SYNC_KEY = "__exam_data__"
DEFAULT_PROFILE_ID = "__guest__"
MISSING_SYNC_PATH_PREFIX = "__missing_sync__:"
SAMPLE_FINGERPRINT_CHUNK_SIZE = 4096


def _coerce_int(value: object, default: int = 0) -> int:
    try:
        return int(str(value).strip()) if value is not None and str(value).strip() else default
    except Exception:
        return default


def _coerce_float(value: object, default: float = 0.0) -> float:
    try:
        return float(str(value).strip()) if value is not None and str(value).strip() else default
    except Exception:
        return default


def _coerce_str_list(value: object) -> list[str]:
    if not isinstance(value, (list, tuple, set)):
        return []
    return [str(item) for item in value if str(item).strip()]


class LibraryRepository:
    """
    负责数据的持久化存储与加载 (替换原 BookshelfManager)。
    直接返回 Domain Models，而非 Dict。
    """
    def __init__(
        self,
        app_name="slicead_reader",
        profile_id: Optional[str] = None,
        enable_profile_isolation: Optional[bool] = None,
        persist_active_profile: bool = True,
    ):
        self.app_name = str(app_name or "slicead_reader")
        if enable_profile_isolation is None:
            self._profile_isolation_enabled = self.app_name == "slicead_reader"
        else:
            self._profile_isolation_enabled = bool(enable_profile_isolation)
        self._persist_active_profile = bool(persist_active_profile)

        user_home = os.path.expanduser("~")
        self._repository_root = os.path.join(user_home, f".{self.app_name}")
        self._profiles_root = os.path.join(self._repository_root, "profiles")
        self._active_profile_file = os.path.join(self._repository_root, "active_profile.json")
        self.profile_id = DEFAULT_PROFILE_ID

        if self._profile_isolation_enabled:
            os.makedirs(self._profiles_root, exist_ok=True)
            self.profile_id = self._sanitize_profile_id(profile_id or self._load_active_profile_id())
            self.data_path = os.path.join(self._profiles_root, self.profile_id)
        else:
            self.data_path = self._repository_root

        if not os.path.exists(self.data_path):
            os.makedirs(self.data_path)

        self.data_file = os.path.join(self.data_path, "library.json")
        self._global_skill_lock = threading.RLock()
        
        # In-memory definitions
        self._settings: OcrSettings = OcrSettings()
        self._llm_settings: LlmSettings = LlmSettings()
        self._sync_account_settings: SyncAccountSettings = SyncAccountSettings()
        self._llm_question_history: List[str] = []
        self._global_skill_memory: Dict[str, Any] = self._default_global_skill_memory()
        self._style_settings: StyleSettings = StyleSettings()
        self._collections: List[Collection] = []
        self._books: Dict[str, Book] = {} # Keyed by filepath
        self._book_id_map: Dict[str, str] = {} # filepath -> book_id
        self._bookmarks: Dict[str, List[Bookmark]] = {} # Keyed by filepath
        self._sync_states: Dict[str, SyncState] = {}
        self._sync_server_revisions: Dict[str, int] = {}
        self._sync_outbox: Dict[str, Dict[str, object]] = {}
        self._missing_book_sync_data: Dict[str, Dict[str, object]] = {}
        self._migration_flags: Dict[str, bool] = {}
        self._suspend_sync_tracking = False
        self._sync_dirty_callback = None
        
        self.load()

    @staticmethod
    def infer_document_format(filepath: str) -> str:
        ext = os.path.splitext(str(filepath or "").strip())[1].lower()
        return "epub" if ext == ".epub" else "pdf"

    @staticmethod
    def _sanitize_profile_id(raw_profile_id: object) -> str:
        raw = str(raw_profile_id or "").strip()
        if not raw:
            return DEFAULT_PROFILE_ID
        cleaned = []
        for ch in raw:
            if ch in {'<', '>', ':', '"', '/', '\\', '|', '?', '*'}:
                cleaned.append("_")
            else:
                cleaned.append(ch)
        normalized = "".join(cleaned).strip().strip(".")
        return normalized or DEFAULT_PROFILE_ID

    def _load_active_profile_id(self) -> str:
        if not self._profile_isolation_enabled:
            return DEFAULT_PROFILE_ID
        if not os.path.exists(self._active_profile_file):
            return DEFAULT_PROFILE_ID
        try:
            with open(self._active_profile_file, "r", encoding="utf-8") as f:
                payload = json.load(f)
        except Exception:
            return DEFAULT_PROFILE_ID
        if not isinstance(payload, dict):
            return DEFAULT_PROFILE_ID
        return self._sanitize_profile_id(payload.get("active_profile_id", DEFAULT_PROFILE_ID))

    def _save_active_profile_id(self):
        if (not self._profile_isolation_enabled) or (not self._persist_active_profile):
            return
        os.makedirs(self._repository_root, exist_ok=True)
        payload = {"active_profile_id": self._sanitize_profile_id(self.profile_id)}
        try:
            with open(self._active_profile_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _migrate_legacy_global_file_if_needed(self):
        if not self._profile_isolation_enabled:
            return
        if self.profile_id != DEFAULT_PROFILE_ID:
            return
        if os.path.exists(self.data_file):
            return

        legacy_data_file = os.path.join(self._repository_root, "library.json")
        if not os.path.exists(legacy_data_file):
            return

        try:
            shutil.copy2(legacy_data_file, self.data_file)
        except Exception:
            pass

    def get_profile_id(self) -> str:
        return str(self.profile_id)

    def list_local_profiles(self) -> List[str]:
        if not self._profile_isolation_enabled:
            return [str(self.profile_id)]
        result: List[str] = []
        try:
            for name in os.listdir(self._profiles_root):
                profile_path = os.path.join(self._profiles_root, name)
                if os.path.isdir(profile_path):
                    result.append(str(name))
        except Exception:
            return [str(self.profile_id)]

        if str(self.profile_id) not in result:
            result.append(str(self.profile_id))
        return sorted(set(result))

    def get_local_data_summary(self) -> Dict[str, object]:
        books_count = len(self._books)
        missing_count = len(self._missing_book_sync_data)
        user_collections_count = len([c for c in self._collections if getattr(c, "type", "") != "system_folder"])
        bookmarks_count = sum(len(v) for v in self._bookmarks.values())
        has_data = bool(books_count or missing_count or user_collections_count or bookmarks_count)
        return {
            "books_count": int(books_count),
            "missing_count": int(missing_count),
            "user_collections_count": int(user_collections_count),
            "bookmarks_count": int(bookmarks_count),
            "has_data": bool(has_data),
        }

    def switch_profile(self, profile_id: str, save_current: bool = True) -> bool:
        target_profile = self._sanitize_profile_id(profile_id)
        if target_profile == self.profile_id:
            return False

        if not self._profile_isolation_enabled:
            self.profile_id = target_profile
            return False

        if save_current:
            self.save()

        self.profile_id = target_profile
        self.data_path = os.path.join(self._profiles_root, self.profile_id)
        os.makedirs(self.data_path, exist_ok=True)
        self.data_file = os.path.join(self.data_path, "library.json")

        self.load()
        self._save_active_profile_id()
        return True

    def load(self):
        self._migrate_legacy_global_file_if_needed()
        if not os.path.exists(self.data_file):
            self._initialize_defaults()
            self.save()
            self._load_global_skill_memory()
            return

        try:
            with open(self.data_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
                self._deserialize(data)
            self._save_active_profile_id()
            self._load_global_skill_memory()
        except Exception as e:
            print(f"Error loading library data: {e}")
            self._initialize_defaults()
            # 备份损坏的文件?
            if os.path.exists(self.data_file):
                try:
                    shutil.copy(self.data_file, self.data_file + ".bak")
                except:
                    pass
            self.save()
            self._load_global_skill_memory()

    def save(self):
        data = self._serialize()
        try:
            with open(self.data_file, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=4)
            self._save_active_profile_id()
        except Exception as e:
            print(f"Error saving library data: {e}")

    # --- Serialization / Deserialization ---

    def _initialize_defaults(self):
        self._settings = OcrSettings()
        self._llm_settings = LlmSettings()
        self._sync_account_settings = SyncAccountSettings(
            active_profile_id=str(self.profile_id),
            last_profile_id=str(self.profile_id),
        )
        self._llm_question_history = []
        self._global_skill_memory = self._default_global_skill_memory()
        self._style_settings = StyleSettings()
        self._collections = [
            Collection(id="default", name="所有书籍", type="system_folder", book_paths=[])
        ]
        self._book_agents = []
        self._books = {}
        self._book_id_map = {}
        self._bookmarks = {}
        self._sync_states = {
            SETTINGS_SYNC_KEY: SyncState(),
            COLLECTIONS_SYNC_KEY: SyncState(),
            LLM_DATA_SYNC_KEY: SyncState(),
            EXAM_DATA_SYNC_KEY: SyncState(),
        }
        self._sync_server_revisions = {}
        self._sync_outbox = {}
        self._missing_book_sync_data = {}
        self._migration_flags = {"sync_key_book_id_cleanup_done": True}

    def _serialize(self) -> dict:
        book_id_to_filepath = {
            book.book_id: path
            for path, book in self._books.items()
            if getattr(book, "book_id", "")
        }
        return {
            "version": "2.7",
            "settings": {
                "ocr": {
                    "mode": self._settings.mode,
                    "quality": self._settings.quality,
                },
                "llm": {
                    "provider": self._llm_settings.provider,
                    "model": self._llm_settings.model,
                    "api_key": self._llm_settings.api_key,
                    "api_base_url": self._llm_settings.api_base_url,
                    "ollama_model": self._llm_settings.ollama_model,
                    "copilot_token": self._llm_settings.copilot_token,
                    "byok_enabled": bool(self._llm_settings.byok_enabled),
                    "byok_api_key": self._llm_settings.byok_api_key,
                    "byok_base_url": self._llm_settings.byok_base_url,
                    "byok_model": self._llm_settings.byok_model,
                    "differential_enabled": bool(self._llm_settings.differential_enabled),
                    "differential_function": self._llm_settings.differential_function,
                    "differential_api_key": self._llm_settings.differential_api_key,
                    "differential_base_url": self._llm_settings.differential_base_url,
                    "differential_model": self._llm_settings.differential_model,
                    "differential_models": list(self._llm_settings.differential_models or []),
                    "history_turns": int(getattr(self._llm_settings, "history_turns", 8) or 8),
                    "context_max_chars": int(getattr(self._llm_settings, "context_max_chars", 1200) or 1200),
                    "model_context_window_tokens": int(getattr(self._llm_settings, "model_context_window_tokens", 0) or 0),
                    "system_prompt_explain": str(getattr(self._llm_settings, "system_prompt_explain", "") or ""),
                    "user_prompt_explain": str(getattr(self._llm_settings, "user_prompt_explain", "") or ""),
                    "system_prompt_toc_image": str(getattr(self._llm_settings, "system_prompt_toc_image", "") or ""),
                    "user_prompt_toc_image": str(getattr(self._llm_settings, "user_prompt_toc_image", "") or ""),
                    "system_prompt_toc_text": str(getattr(self._llm_settings, "system_prompt_toc_text", "") or ""),
                    "user_prompt_toc_text": str(getattr(self._llm_settings, "user_prompt_toc_text", "") or ""),
                    "review_results_csv_path": str(getattr(self._llm_settings, "review_results_csv_path", "") or ""),
                    "rag_enabled": bool(getattr(self._llm_settings, "rag_enabled", False)),
                    "cross_book_rag_enabled": bool(getattr(self._llm_settings, "cross_book_rag_enabled", True)),
                    "embedding_base_url": str(getattr(self._llm_settings, "embedding_base_url", "") or ""),
                    "embedding_api_key": str(getattr(self._llm_settings, "embedding_api_key", "") or ""),
                    "embedding_model": str(getattr(self._llm_settings, "embedding_model", "") or ""),
                    "vector_store_dir": str(getattr(self._llm_settings, "vector_store_dir", "") or ""),
                    "embedding_top_k": int(getattr(self._llm_settings, "embedding_top_k", 5) or 5),
                    "embedding_chunk_size": int(getattr(self._llm_settings, "embedding_chunk_size", 800) or 800),
                    "embedding_chunk_overlap": int(getattr(self._llm_settings, "embedding_chunk_overlap", 120) or 120),
                    "tool_result_store_persist_enabled": bool(getattr(self._llm_settings, "tool_result_store_persist_enabled", False)),
                    "tool_result_store_persist_path": str(getattr(self._llm_settings, "tool_result_store_persist_path", "") or ""),
                    "orchestration_mode": str(getattr(self._llm_settings, "orchestration_mode", "auto") or "auto"),
                    "planner_user_chars_threshold": int(getattr(self._llm_settings, "planner_user_chars_threshold", 220) or 220),
                    "planner_force_for_toc": bool(getattr(self._llm_settings, "planner_force_for_toc", True)),
                    "max_local_replan_rounds": int(getattr(self._llm_settings, "max_local_replan_rounds", 2) or 2),
                    "max_parallel_workers": int(getattr(self._llm_settings, "max_parallel_workers", 3) or 3),
                    "tool_loop_continue_interval": int(getattr(self._llm_settings, "tool_loop_continue_interval", 10) or 10),
                    "tool_loop_intermediate_retry_limit": int(getattr(self._llm_settings, "tool_loop_intermediate_retry_limit", 2) or 2),
                    "max_tool_loop_rounds": int(getattr(self._llm_settings, "max_tool_loop_rounds", 40) or 40),
                    "max_tool_calls_per_request": int(getattr(self._llm_settings, "max_tool_calls_per_request", 120) or 120),
                    "max_request_duration_ms": int(getattr(self._llm_settings, "max_request_duration_ms", 120000) or 120000),
                    "tool_capability_mode": str(getattr(self._llm_settings, "tool_capability_mode", "manual") or "manual"),
                    "llm_trace_enabled": bool(getattr(self._llm_settings, "llm_trace_enabled", True)),
                    "conversation_default_mode": str(getattr(self._llm_settings, "conversation_default_mode", "default") or "default"),
                    "socratic_max_hint_rounds": int(getattr(self._llm_settings, "socratic_max_hint_rounds", 2) or 2),
                    "socratic_allow_direct_explain_on_request": bool(getattr(self._llm_settings, "socratic_allow_direct_explain_on_request", True)),
                    "question_history": self._llm_question_history,
                },
                "sync_account": {
                    **asdict(self._sync_account_settings),
                },
                "style": {
                    **asdict(self._style_settings),
                    "shortcuts": getattr(self._style_settings, "shortcuts", StyleSettings().shortcuts),
                }
            },
            "collections": [
                {
                    "id": c.id, 
                    "name": c.name, 
                    "type": c.type, 
                    "children": c.book_paths
                } 
                for c in self._collections
            ],
            "book_agents": [
                {
                    "id": a.id,
                    "name": a.name,
                    "book_ids": a.book_ids
                }
                for a in self._book_agents
            ],
            "book_metadata": {
                k: {
                    "book_id": v.book_id,
                    "document_format": str(getattr(v, "document_format", "") or self.infer_document_format(k)),
                    "last_page": v.last_page, 
                    "last_location": str(getattr(v, "last_location", "") or ""),
                    "zoom_factor": v.zoom_factor,
                    "structure_status": v.structure_status.value,
                    "created_at": v.created_at,
                    "last_accessed": v.last_accessed,
                    "interactions": v.interaction_stats,
                    "is_favorite": v.is_favorite,
                    "file_inode": v.file_inode,
                    "file_size": v.file_size,
                    "file_sample_fingerprint": str(getattr(v, "file_sample_fingerprint", "") or ""),
                    "rag_index_status": str(getattr(v, "rag_index_status", "none") or "none"),
                    "rag_indexed_at": float(getattr(v, "rag_indexed_at", 0.0) or 0.0),
                    "rag_embedding_model": str(getattr(v, "rag_embedding_model", "") or ""),
                    "rag_index_version": int(getattr(v, "rag_index_version", 0) or 0),
                    "rag_cross_book_enabled": bool(getattr(v, "rag_cross_book_enabled", True)),
                    "rag_chunks_count": int(getattr(v, "rag_chunks_count", 0) or 0),
                    "related_book_ids": self._normalize_related_book_ids(
                        getattr(v, "related_book_ids", []),
                        current_book_id=str(getattr(v, "book_id", "") or ""),
                    ),
                    "selected_chat_model": str(getattr(v, "selected_chat_model", "") or ""),
                    "custom_title": str(getattr(v, "custom_title", "") or "") if getattr(v, "custom_title", None) is not None else None,
                    "resource_directory": str(getattr(v, "resource_directory", "") or ""),
                    "resource_dir_enabled": bool(getattr(v, "resource_dir_enabled", False)),
                }
                for k, v in self._books.items()
            },
            "book_id_to_filepath": book_id_to_filepath,
            "bookmarks": {
                k: [
                    {"page": bm.page, "title": bm.title, "pinned": bool(bm.pinned)}
                    for bm in v
                ]
                for k, v in self._bookmarks.items()
            },
            "sync_states": {
                k: {
                    "local_version": int(v.local_version),
                    "synced_version": int(v.synced_version),
                    "merge_status": v.merge_status.value,
                    "pending_fields": list(v.pending_fields or []),
                    "field_updated_at": {
                        str(field): float(updated_at)
                        for field, updated_at in (v.field_updated_at or {}).items()
                        if str(field).strip()
                    },
                    "conflict_fields": list(v.conflict_fields or []),
                    "conflict_reasons": dict(v.conflict_reasons or {}),
                    "last_local_updated_at": float(v.last_local_updated_at),
                    "last_remote_updated_at": float(v.last_remote_updated_at),
                    "last_synced_at": float(v.last_synced_at),
                }
                for k, v in self._sync_states.items()
            },
            "sync_server_revisions": {
                str(k): int(v)
                for k, v in (self._sync_server_revisions or {}).items()
                if str(k).strip()
            },
            "sync_outbox": [
                {
                    "id": str(task.get("id", task_id) or task_id),
                    "key": str(task.get("key", "") or ""),
                    "profile_id": str(task.get("profile_id", self.profile_id) or self.profile_id),
                    "fields": _coerce_str_list(task.get("fields")),
                    "status": str(task.get("status", "pending") or "pending"),
                    "created_at": _coerce_float(task.get("created_at")),
                    "updated_at": _coerce_float(task.get("updated_at")),
                    "attempts": _coerce_int(task.get("attempts")),
                    "next_retry_at": _coerce_float(task.get("next_retry_at")),
                    "last_error": str(task.get("last_error", "") or ""),
                }
                for task_id, task in sorted((self._sync_outbox or {}).items())
                if isinstance(task, dict) and str(task.get("key", "") or "").strip()
            ],
            "missing_book_sync_data": {
                str(book_id): dict(payload)
                for book_id, payload in self._missing_book_sync_data.items()
                if str(book_id).strip() and isinstance(payload, dict)
            },
            "migrations": dict(self._migration_flags),
        }

    def _deserialize(self, data: dict):
        # 1. Settings
        raw_migrations = data.get("migrations", {})
        if isinstance(raw_migrations, dict):
            self._migration_flags = {
                str(k): bool(v)
                for k, v in raw_migrations.items()
                if str(k).strip()
            }
        else:
            self._migration_flags = {}

        settings_data = data.get("settings", {})
        ocr_data = settings_data.get("ocr", {})
        self._settings = OcrSettings(
            mode=ocr_data.get("mode", "cpu"),
            quality=ocr_data.get("quality", "balanced"),
        )

        llm_data = settings_data.get("llm", {})
        legacy_provider = str(llm_data.get("provider", "copilot")).strip().lower() or "copilot"
        legacy_model = str(llm_data.get("model", "gpt-4o-mini"))
        legacy_api_key = str(llm_data.get("api_key", ""))
        legacy_base_url = str(llm_data.get("api_base_url", ""))

        byok_enabled = bool(llm_data.get("byok_enabled", False))
        byok_api_key = str(llm_data.get("byok_api_key", ""))
        byok_base_url = str(llm_data.get("byok_base_url", ""))
        byok_model = str(llm_data.get("byok_model", ""))
        differential_enabled = bool(llm_data.get("differential_enabled", False))
        differential_function = str(llm_data.get("differential_function", "toc_recognition") or "toc_recognition")
        differential_api_key = str(llm_data.get("differential_api_key", ""))
        differential_base_url = str(llm_data.get("differential_base_url", ""))
        differential_model = str(llm_data.get("differential_model", ""))
        try:
            history_turns = int(llm_data.get("history_turns", 8) or 8)
        except Exception:
            history_turns = 8
        history_turns = max(1, min(history_turns, 50))
        try:
            context_max_chars = int(llm_data.get("context_max_chars", 1200) or 1200)
        except Exception:
            context_max_chars = 1200
        context_max_chars = max(200, min(context_max_chars, 12000))
        try:
            model_context_window_tokens = int(llm_data.get("model_context_window_tokens", 0) or 0)
        except Exception:
            model_context_window_tokens = 0
        model_context_window_tokens = max(0, min(model_context_window_tokens, 4_000_000))
        system_prompt_explain = str(llm_data.get("system_prompt_explain", "") or "")
        user_prompt_explain = str(llm_data.get("user_prompt_explain", "") or "")
        system_prompt_toc_image = str(llm_data.get("system_prompt_toc_image", "") or "")
        user_prompt_toc_image = str(llm_data.get("user_prompt_toc_image", "") or "")
        system_prompt_toc_text = str(llm_data.get("system_prompt_toc_text", "") or "")
        user_prompt_toc_text = str(llm_data.get("user_prompt_toc_text", "") or "")
        review_results_csv_path = str(llm_data.get("review_results_csv_path", "") or "")
        rag_enabled = bool(llm_data.get("rag_enabled", False))
        cross_book_rag_enabled = bool(llm_data.get("cross_book_rag_enabled", True))
        embedding_base_url = str(llm_data.get("embedding_base_url", "") or "")
        embedding_api_key = str(llm_data.get("embedding_api_key", "") or "")
        embedding_model = str(llm_data.get("embedding_model", "") or "")
        vector_store_dir = str(llm_data.get("vector_store_dir", "") or "")
        try:
            embedding_top_k = int(llm_data.get("embedding_top_k", 5) or 5)
        except Exception:
            embedding_top_k = 5
        embedding_top_k = max(1, min(embedding_top_k, 20))
        try:
            embedding_chunk_size = int(llm_data.get("embedding_chunk_size", 800) or 800)
        except Exception:
            embedding_chunk_size = 800
        embedding_chunk_size = max(200, min(embedding_chunk_size, 4000))
        try:
            embedding_chunk_overlap = int(llm_data.get("embedding_chunk_overlap", 120) or 120)
        except Exception:
            embedding_chunk_overlap = 120
        embedding_chunk_overlap = max(0, min(embedding_chunk_overlap, max(0, embedding_chunk_size - 50)))
        tool_result_store_persist_enabled = bool(llm_data.get("tool_result_store_persist_enabled", True))
        tool_result_store_persist_path = str(llm_data.get("tool_result_store_persist_path", "") or "")
        orchestration_mode = str(llm_data.get("orchestration_mode", "auto") or "auto").strip().lower()
        if orchestration_mode not in {"auto", "fast", "deep"}:
            orchestration_mode = "auto"
        try:
            planner_user_chars_threshold = int(llm_data.get("planner_user_chars_threshold", 220) or 220)
        except Exception:
            planner_user_chars_threshold = 220
        planner_user_chars_threshold = max(40, min(planner_user_chars_threshold, 1200))
        planner_force_for_toc = bool(llm_data.get("planner_force_for_toc", True))
        try:
            max_local_replan_rounds = int(llm_data.get("max_local_replan_rounds", 2) or 2)
        except Exception:
            max_local_replan_rounds = 2
        max_local_replan_rounds = max(0, min(max_local_replan_rounds, 4))
        try:
            max_parallel_workers = int(llm_data.get("max_parallel_workers", 3) or 3)
        except Exception:
            max_parallel_workers = 3
        max_parallel_workers = max(1, min(max_parallel_workers, 8))
        try:
            tool_loop_continue_interval = int(llm_data.get("tool_loop_continue_interval", 10) or 10)
        except Exception:
            tool_loop_continue_interval = 10
        tool_loop_continue_interval = max(1, min(tool_loop_continue_interval, 50))
        try:
            tool_loop_intermediate_retry_limit = int(llm_data.get("tool_loop_intermediate_retry_limit", 2) or 2)
        except Exception:
            tool_loop_intermediate_retry_limit = 2
        tool_loop_intermediate_retry_limit = max(0, min(tool_loop_intermediate_retry_limit, 5))
        try:
            max_tool_loop_rounds = int(llm_data.get("max_tool_loop_rounds", 40) or 40)
        except Exception:
            max_tool_loop_rounds = 40
        max_tool_loop_rounds = max(5, min(max_tool_loop_rounds, 200))
        try:
            max_tool_calls_per_request = int(llm_data.get("max_tool_calls_per_request", 120) or 120)
        except Exception:
            max_tool_calls_per_request = 120
        max_tool_calls_per_request = max(5, min(max_tool_calls_per_request, 500))
        try:
            max_request_duration_ms = int(llm_data.get("max_request_duration_ms", 120000) or 120000)
        except Exception:
            max_request_duration_ms = 120000
        max_request_duration_ms = max(10000, min(max_request_duration_ms, 600000))
        tool_capability_mode = normalize_tool_capability_mode(llm_data.get("tool_capability_mode", "manual"))
        llm_trace_enabled = bool(llm_data.get("llm_trace_enabled", True))
        conversation_default_mode = str(llm_data.get("conversation_default_mode", "default") or "default").strip().lower()
        if conversation_default_mode not in {"default", "socratic", "review"}:
            conversation_default_mode = "default"
        try:
            socratic_max_hint_rounds = int(llm_data.get("socratic_max_hint_rounds", 2) or 2)
        except Exception:
            socratic_max_hint_rounds = 2
        socratic_max_hint_rounds = max(1, min(socratic_max_hint_rounds, 5))
        socratic_allow_direct_explain_on_request = bool(
            llm_data.get("socratic_allow_direct_explain_on_request", True)
        )
        raw_differential_models = llm_data.get("differential_models", [])
        differential_models = []
        if isinstance(raw_differential_models, list):
            for item in raw_differential_models:
                if not isinstance(item, dict):
                    continue
                differential_models.append(
                    {
                        "function": str(item.get("function", "toc_recognition") or "toc_recognition"),
                        "base_url": str(item.get("base_url", "") or ""),
                        "api_key": str(item.get("api_key", "") or ""),
                        "model": str(item.get("model", "") or ""),
                    }
                )

        if (not differential_models) and differential_enabled:
            differential_models = [
                {
                    "function": differential_function,
                    "base_url": differential_base_url,
                    "api_key": differential_api_key,
                    "model": differential_model,
                }
            ]

        # 兼容旧版多 provider：不丢失旧 key/base/model，但主模式统一切到 copilot。
        if legacy_provider != "copilot":
            if not byok_api_key:
                byok_api_key = legacy_api_key
            if not byok_base_url:
                byok_base_url = legacy_base_url
            if not byok_model:
                byok_model = legacy_model

        self._llm_settings = LlmSettings(
            provider="copilot",
            model=legacy_model,
            api_key=legacy_api_key,
            api_base_url=legacy_base_url,
            ollama_model=str(llm_data.get("ollama_model", "")),
            copilot_token=str(llm_data.get("copilot_token", "")),
            byok_enabled=byok_enabled,
            byok_api_key=byok_api_key,
            byok_base_url=byok_base_url,
            byok_model=byok_model,
            differential_enabled=differential_enabled,
            differential_function=differential_function,
            differential_api_key=differential_api_key,
            differential_base_url=differential_base_url,
            differential_model=differential_model,
            differential_models=differential_models,
            history_turns=history_turns,
            context_max_chars=context_max_chars,
            model_context_window_tokens=model_context_window_tokens,
            system_prompt_explain=system_prompt_explain,
            user_prompt_explain=user_prompt_explain,
            system_prompt_toc_image=system_prompt_toc_image,
            user_prompt_toc_image=user_prompt_toc_image,
            system_prompt_toc_text=system_prompt_toc_text,
            user_prompt_toc_text=user_prompt_toc_text,
            review_results_csv_path=review_results_csv_path,
            rag_enabled=rag_enabled,
            cross_book_rag_enabled=cross_book_rag_enabled,
            embedding_base_url=embedding_base_url,
            embedding_api_key=embedding_api_key,
            embedding_model=embedding_model,
            vector_store_dir=vector_store_dir,
            embedding_top_k=embedding_top_k,
            embedding_chunk_size=embedding_chunk_size,
            embedding_chunk_overlap=embedding_chunk_overlap,
            tool_result_store_persist_enabled=tool_result_store_persist_enabled,
            tool_result_store_persist_path=tool_result_store_persist_path,
            orchestration_mode=orchestration_mode,
            planner_user_chars_threshold=planner_user_chars_threshold,
            planner_force_for_toc=planner_force_for_toc,
            max_local_replan_rounds=max_local_replan_rounds,
            max_parallel_workers=max_parallel_workers,
            tool_loop_continue_interval=tool_loop_continue_interval,
            tool_loop_intermediate_retry_limit=tool_loop_intermediate_retry_limit,
            max_tool_loop_rounds=max_tool_loop_rounds,
            max_tool_calls_per_request=max_tool_calls_per_request,
            max_request_duration_ms=max_request_duration_ms,
            tool_capability_mode=tool_capability_mode,
            llm_trace_enabled=llm_trace_enabled,
            conversation_default_mode=conversation_default_mode,
            socratic_max_hint_rounds=socratic_max_hint_rounds,
            socratic_allow_direct_explain_on_request=socratic_allow_direct_explain_on_request,
        )

        sync_data = settings_data.get("sync_account", {})
        if not isinstance(sync_data, dict):
            sync_data = {}
        self._sync_account_settings = SyncAccountSettings(
            username=str(sync_data.get("username", "")).strip(),
            session_token=str(sync_data.get("session_token", "")).strip(),
            server_url=str(sync_data.get("server_url", "")).strip(),
            last_login_at=float(sync_data.get("last_login_at", 0.0) or 0.0),
            active_profile_id=self._sanitize_profile_id(sync_data.get("active_profile_id", self.profile_id)),
            last_profile_id=self._sanitize_profile_id(sync_data.get("last_profile_id", self.profile_id)),
            membership_status=str(sync_data.get("membership_status", "free") or "free").strip().lower(),
            membership_expires_at=float(sync_data.get("membership_expires_at", 0.0) or 0.0),
            cloud_quota_bytes=int(sync_data.get("cloud_quota_bytes", 100 * 1024 * 1024) or (100 * 1024 * 1024)),
        )

        # profile 隔离模式下，以当前加载 profile 作为权威 active_profile_id。
        if self._profile_isolation_enabled:
            self._sync_account_settings.active_profile_id = str(self.profile_id)
            if not str(self._sync_account_settings.last_profile_id).strip():
                self._sync_account_settings.last_profile_id = str(self.profile_id)

        raw_history = llm_data.get("question_history", [])
        if isinstance(raw_history, list):
            self._llm_question_history = [str(x) for x in raw_history if str(x).strip()]
        else:
            self._llm_question_history = []
        
        style_data = settings_data.get("style", {})

        # --- Shortcuts migration / normalization ---
        default_shortcuts = StyleSettings().shortcuts
        raw_shortcuts = style_data.get("shortcuts")
        normalized_shortcuts = default_shortcuts
        if isinstance(raw_shortcuts, dict) and raw_shortcuts:
            normalized_shortcuts = {}
            for k, v in raw_shortcuts.items():
                if k not in default_shortcuts:
                    continue
                if isinstance(v, list):
                    normalized_shortcuts[k] = [str(x).strip() for x in v if str(x).strip()]
                elif isinstance(v, str):
                    s = v.strip()
                    normalized_shortcuts[k] = [s] if s else []
                else:
                    normalized_shortcuts[k] = []

            # 补齐缺失 key（以免旧数据缺项导致 UI 不显示默认值）
            for k, v in default_shortcuts.items():
                normalized_shortcuts.setdefault(k, v)

        style_defaults = asdict(StyleSettings())
        for key, value in style_data.items():
            if key in style_defaults:
                style_defaults[key] = value
        style_defaults["shortcuts"] = normalized_shortcuts

        self._style_settings = StyleSettings(**style_defaults)

        # 2. Books
        self._books = {}
        self._book_id_map = {}
        meta_dict = data.get("book_metadata", {})
        raw_id_map = data.get("book_id_to_filepath", {})
        reverse_norm_map: Dict[str, str] = {}
        if isinstance(raw_id_map, dict):
            for book_id, path in raw_id_map.items():
                book_id_str = str(book_id).strip()
                path_str = str(path).strip()
                if not book_id_str or not path_str:
                    continue
                reverse_norm_map[self._norm_path_key(path_str)] = book_id_str

        used_book_ids = set()
        # 兼容旧版本 key 可能是 "bookshelf"
        if not meta_dict and "bookshelf" in data:
            meta_dict = data["bookshelf"]
            
        for path, meta in meta_dict.items():
            status_str = meta.get("structure_status", meta.get("ocr_status", "none"))
            try:
                status = StructureStatus(status_str)
            except ValueError:
                status = StructureStatus.NONE

            book_id = str(meta.get("book_id", "")).strip()
            if not book_id:
                book_id = reverse_norm_map.get(self._norm_path_key(path), "")
            if not book_id:
                book_id = str(uuid.uuid4())

            if book_id in used_book_ids:
                book_id = str(uuid.uuid4())
            used_book_ids.add(book_id)
                
            self._books[path] = Book(
                path,
                book_id,
                meta.get("last_page", 0),
                meta.get("zoom_factor", 1.0),
                status,
                meta.get("created_at", 0.0),
                meta.get("last_accessed", 0.0),
                meta.get("file_inode", 0),
                meta.get("file_size", 0),
                str(meta.get("file_sample_fingerprint", "") or ""),
                meta.get("interactions", {}),
                meta.get("is_favorite", False),
                meta.get("custom_title", None),
                str(meta.get("rag_index_status", "none") or "none"),
                float(meta.get("rag_indexed_at", 0.0) or 0.0),
                str(meta.get("rag_embedding_model", "") or ""),
                int(meta.get("rag_index_version", 0) or 0),
                bool(meta.get("rag_cross_book_enabled", True)),
                int(meta.get("rag_chunks_count", 0) or 0),
                self._normalize_related_book_ids(meta.get("related_book_ids", []), current_book_id=book_id),
                str(meta.get("selected_chat_model", "") or ""),
                str(meta.get("document_format", "") or self.infer_document_format(path)),
                str(meta.get("last_location", "") or ""),
                str(meta.get("resource_directory", "") or ""),
                bool(meta.get("resource_dir_enabled", False)),
            )
            self._book_id_map[path] = book_id

        # 尝试修复丢失的文件路径 (例如用户在 Explorer 重命名了文件)
        # self._heal_broken_paths() (Moved to after collections load)

        # 3. Collections
        self._collections = []
        colls_data = data.get("collections", [])
        if not colls_data:
            # Migration from explicit keys or empty
            self._collections.append(
                Collection(id="default", name="所有书籍", type="system_folder", book_paths=list(self._books.keys()))
            )
        else:
            for c in colls_data:
                self._collections.append(Collection(
                    id=c.get("id"),
                    name=c.get("name"),
                    type=c.get("type", "user_folder"),
                    book_paths=c.get("children", [])
                ))

        # 3.5 Custom Agents
        self._book_agents = []
        agents_data = data.get("book_agents", [])
        for a in agents_data:
            self._book_agents.append(BookAgent(
                id=a.get("id", str(uuid.uuid4())),
                name=a.get("name", "未命名"),
                book_ids=a.get("book_ids", [])
            ))

        # 4. Bookmarks
        self._bookmarks = {}
        bms_data = data.get("bookmarks", {})
        for path, bm_list in bms_data.items():
            parsed_list = []
            for item in bm_list:
                parsed_list.append(
                    Bookmark(
                        page=item["page"],
                        title=item["title"],
                        pinned=bool(item.get("pinned", False)),
                    )
                )
            self._bookmarks[path] = parsed_list
            self._sort_bookmarks(path)

        # 5. Sync states
        self._sync_states = {
            SETTINGS_SYNC_KEY: SyncState(),
            COLLECTIONS_SYNC_KEY: SyncState(),
            LLM_DATA_SYNC_KEY: SyncState(),
            EXAM_DATA_SYNC_KEY: SyncState(),
        }
        self._sync_server_revisions = {}
        self._sync_outbox = {}
        raw_sync_states = data.get("sync_states", {})
        if isinstance(raw_sync_states, dict):
            for raw_key, payload in raw_sync_states.items():
                key = str(raw_key)
                if not isinstance(payload, dict):
                    continue
                state = self._parse_sync_state(payload)
                if key in {SETTINGS_SYNC_KEY, COLLECTIONS_SYNC_KEY, LLM_DATA_SYNC_KEY, EXAM_DATA_SYNC_KEY}:
                    self._sync_states[key] = state
                    continue

                resolved_key = self._resolve_sync_state_key(key)
                if resolved_key:
                    self._sync_states[resolved_key] = state

        for book in self._books.values():
            self._sync_states.setdefault(self._ensure_book_id(book), SyncState())
        self._sync_states.setdefault(COLLECTIONS_SYNC_KEY, SyncState())
        self._sync_states.setdefault(LLM_DATA_SYNC_KEY, SyncState())

        raw_revisions = data.get("sync_server_revisions", {})
        if isinstance(raw_revisions, dict):
            for raw_key, raw_value in raw_revisions.items():
                key = str(raw_key or "").strip()
                if not key:
                    continue
                try:
                    self._sync_server_revisions[key] = max(0, int(raw_value or 0))
                except Exception:
                    continue
        else:
            try:
                legacy_revision = int(data.get("last_seen_server_revision", 0) or 0)
            except Exception:
                legacy_revision = 0
            if legacy_revision > 0:
                self._sync_server_revisions["__default__"] = legacy_revision

        self._missing_book_sync_data = {}
        raw_missing = data.get("missing_book_sync_data", {})
        if isinstance(raw_missing, dict):
            for raw_book_id, raw_payload in raw_missing.items():
                book_id = str(raw_book_id).strip()
                if (not book_id) or (not isinstance(raw_payload, dict)):
                    continue
                normalized = self._normalize_missing_book_sync_payload(book_id, raw_payload)
                self._missing_book_sync_data[book_id] = normalized
            
        # [关键修正] 必须在加载完 Collection/Bookmarks 后再修复路径
        # 否则修复过程中的 update_book_path 无法正确更新 Collection 中的引用
        self._heal_broken_paths()

        self._rebuild_book_id_map()
        self._migrate_sync_states_to_book_id_once()
        self._load_sync_outbox(data.get("sync_outbox", []))

        # 6. Data Integrity Check (Prevent Ghost Entries)
        self._validate_integrity()

    def _ensure_book_id(self, book: Book) -> str:
        """Ensure every book has a stable id for migration compatibility."""
        book_id = str(getattr(book, "book_id", "")).strip()
        if not book_id:
            book_id = str(uuid.uuid4())
            book.book_id = book_id
        return book_id

    def _rebuild_book_id_map(self):
        self._book_id_map = {}
        for path, book in self._books.items():
            self._book_id_map[path] = self._ensure_book_id(book)

    def _merge_sync_state(self, target: SyncState, incoming: SyncState):
        pending = set(target.pending_fields)
        pending.update(incoming.pending_fields)
        conflict = set(target.conflict_fields)
        conflict.update(incoming.conflict_fields)
        target.pending_fields = sorted(pending)
        target.conflict_fields = sorted(conflict)
        for field, updated_at in (incoming.field_updated_at or {}).items():
            clean_field = str(field).strip()
            if not clean_field:
                continue
            target.field_updated_at[clean_field] = max(
                float(target.field_updated_at.get(clean_field, 0.0) or 0.0),
                float(updated_at or 0.0),
            )
        target.local_version = max(int(target.local_version), int(incoming.local_version))
        target.synced_version = max(int(target.synced_version), int(incoming.synced_version))
        target.last_local_updated_at = max(float(target.last_local_updated_at), float(incoming.last_local_updated_at))
        target.last_remote_updated_at = max(float(target.last_remote_updated_at), float(incoming.last_remote_updated_at))
        target.last_synced_at = max(float(target.last_synced_at), float(incoming.last_synced_at))
        if target.conflict_fields:
            target.merge_status = SyncMergeStatus.CONFLICT
        elif target.pending_fields:
            target.merge_status = SyncMergeStatus.PENDING
        else:
            target.merge_status = SyncMergeStatus.CLEAN

    def _migrate_sync_states_to_book_id_once(self):
        if self._migration_flags.get("sync_key_book_id_cleanup_done"):
            return

        migrated: Dict[str, SyncState] = {
            SETTINGS_SYNC_KEY: self._sync_states.get(SETTINGS_SYNC_KEY, SyncState()),
            COLLECTIONS_SYNC_KEY: self._sync_states.get(COLLECTIONS_SYNC_KEY, SyncState()),
            LLM_DATA_SYNC_KEY: self._sync_states.get(LLM_DATA_SYNC_KEY, SyncState()),
            EXAM_DATA_SYNC_KEY: self._sync_states.get(EXAM_DATA_SYNC_KEY, SyncState()),
        }
        for raw_key, state in self._sync_states.items():
            if raw_key in {SETTINGS_SYNC_KEY, COLLECTIONS_SYNC_KEY, LLM_DATA_SYNC_KEY, EXAM_DATA_SYNC_KEY}:
                continue
            resolved_path = self._resolve_book_ref(raw_key)
            if not resolved_path:
                continue
            book_id = self.filepath_to_book_id(resolved_path)
            if not book_id:
                continue
            current = migrated.get(book_id)
            if current is None:
                migrated[book_id] = state
            else:
                self._merge_sync_state(current, state)

        for book in self._books.values():
            migrated.setdefault(self._ensure_book_id(book), SyncState())

        self._sync_states = migrated
        self._migration_flags["sync_key_book_id_cleanup_done"] = True

    def _validate_integrity(self):
        """
        ENSURE CONSISTENCY: Remove paths from collections if they don't exist in book metadata.
        This prevents 'Ghost Books' where sidebar count > list count.
        """
        valid_books = set(self._books.keys())
        dirty = False
        
        for collection in self._collections:
            original_len = len(collection.book_paths)
            # Efficiently filter keeping order
            collection.book_paths = [
                p
                for p in collection.book_paths
                if (p in valid_books) or (self._marker_to_book_id(p) in self._missing_book_sync_data)
            ]
            if len(collection.book_paths) != original_len:
                dirty = True
                print(f"[Warn] Removed {original_len - len(collection.book_paths)} ghost entries from collection '{collection.name}'")
        
        if dirty:
            self.save()

        valid_book_ids = {self._ensure_book_id(book) for book in self._books.values()}
        stale_sync_keys = [
            k for k in self._sync_states.keys()
            if k not in {SETTINGS_SYNC_KEY, COLLECTIONS_SYNC_KEY, LLM_DATA_SYNC_KEY, EXAM_DATA_SYNC_KEY} and k not in valid_book_ids
        ]
        for key in stale_sync_keys:
            self._sync_states.pop(key, None)
        if stale_sync_keys and not dirty:
            self.save()

    def _heal_broken_paths(self):
        """
        检查所有书籍路径是否存在。如果不存，尝试通过 inode 和 size 在同一目录下找回。
        """
        # Snapshot keys to allow mutation during iteration
        all_paths = list(self._books.keys())
        healed_count = 0
        populated_count = 0
        
        log_entries = []
        def debug_log(msg):
            log_entries.append(f"{time.strftime('%H:%M:%S')} {msg}")

        for filepath in all_paths:
            # Re-fetch book because loop might have modified DB (merges)
            if filepath not in self._books:
                continue
            book = self._books[filepath]

            # 1. 如果文件存在，确保指纹是最新的
            if os.path.exists(book.filepath):
                if book.file_inode == 0:
                    try:
                        st = os.stat(book.filepath)
                        if st.st_ino != 0 and st.st_size > 0:
                            book.file_inode = st.st_ino
                            book.file_size = st.st_size
                            populated_count += 1
                    except: pass
                continue
            
            # 2. 文件不存在，且此时有指纹信息，尝试找回
            if book.file_inode == 0 or book.file_size == 0:
                continue
            
            parent_dir = os.path.dirname(book.filepath)
            if not os.path.exists(parent_dir):
                continue
                
            new_path_candidate = None
            size_matches = []
            
            try:
                # 优化: scandir 很快，但我们不需要每次都 scan。但这逻辑还可以。
                with os.scandir(parent_dir) as entries:
                    for entry in entries:
                        if not entry.is_file(): continue
                        # Use normpath for comparison consistency
                        entry_path = os.path.normpath(entry.path)
                        
                        try:
                            st = entry.stat()
                            # 1. 强匹配: Inode + Size
                            if st.st_ino == book.file_inode and st.st_size == book.file_size:
                                new_path_candidate = entry_path
                                debug_log(f"Identity Match (Inode): {entry_path}")
                                break
                            
                            # 2. 收集仅大小匹配的候选项
                            if st.st_size == book.file_size:
                                size_matches.append(entry_path)
                        except: pass
            except: pass

            if not new_path_candidate and len(size_matches) == 1:
                 debug_log(f"Identity Match (Size fallback): {size_matches[0]}")
                 new_path_candidate = size_matches[0]

            if new_path_candidate:
                # Normalize both to check if they are truly different string-wise
                norm_old = os.path.normpath(book.filepath)
                norm_new = os.path.normpath(new_path_candidate)
                
                if norm_old != norm_new:
                    try:
                        log_info = f"Healing: {book.filepath} -> {new_path_candidate}"
                        # 使用 keep_best 策略，避免覆盖有效数据
                        self.update_book_path(book.filepath, new_path_candidate, merge_strategy="keep_best")
                        healed_count += 1
                        debug_log(f"{log_info} [Success]")
                    except Exception as e:
                        debug_log(f"Healing failed: {e}")

        if healed_count > 0 or populated_count > 0:
            debug.library(f"Library Integrity: Healed {healed_count}, Populated {populated_count}")
            self.save()
            
        if len(log_entries) > 0:
            debug.append_logfile("recovery.log", log_entries)

    def _compute_sample_fingerprint(self, filepath: str) -> str:
        """Build a cheap content fingerprint from head/middle/tail samples."""
        path = str(filepath or "").strip()
        if not path or (not os.path.isfile(path)):
            return ""

        try:
            size = int(os.path.getsize(path))
        except Exception:
            return ""

        if size <= 0:
            return ""

        chunk_size = SAMPLE_FINGERPRINT_CHUNK_SIZE
        offsets = [0]
        if size > chunk_size:
            offsets.append(max(0, (size // 2) - (chunk_size // 2)))
            offsets.append(max(0, size - chunk_size))

        ordered_offsets = []
        seen_offsets = set()
        for offset in offsets:
            if offset in seen_offsets:
                continue
            seen_offsets.add(offset)
            ordered_offsets.append(offset)

        try:
            hasher = hashlib.sha1()
            hasher.update(str(size).encode("ascii", errors="ignore"))
            with open(path, "rb") as handle:
                for offset in ordered_offsets:
                    handle.seek(offset)
                    sample = handle.read(chunk_size)
                    hasher.update(int(offset).to_bytes(8, byteorder="little", signed=False))
                    hasher.update(sample)
            return hasher.hexdigest()
        except Exception:
            return ""

    # --- Public API ---

    def get_ocr_settings(self) -> OcrSettings:
        # Returning a copy or the object? Dataclasses are mutable.
        # Let's return the object so UI can read it.
        # But for saving, we expect save_ocr_settings to be called.
        return self._settings

    def save_ocr_settings(self, settings: OcrSettings, save_immediately: bool = True):
        old = getattr(self, "_settings", None)
        # 仅当新对象与旧对象值不同时才标记变更
        # 注意：若为同一对象则始终标记（无法可靠检测原地修改）
        changed = old is None or old is settings or old != settings
        self._settings = settings
        if changed:
            self.register_settings_pending_change(["settings.ocr"], save_immediately=False)
        if save_immediately:
            self.save()

    def get_llm_settings(self) -> LlmSettings:
        return self._llm_settings

    def save_llm_settings(self, settings: LlmSettings, save_immediately: bool = True):
        old = getattr(self, "_llm_settings", None)
        try:
            settings.tool_capability_mode = normalize_tool_capability_mode(getattr(settings, "tool_capability_mode", "manual"))
        except Exception:
            pass
        # 仅当新对象与旧对象值不同时才标记变更
        # 注意：若为同一对象则始终标记（无法可靠检测原地修改）
        changed = old is None or old is settings or old != settings
        self._llm_settings = settings
        if changed:
            self.register_settings_pending_change(["settings.llm"], save_immediately=False)
        if save_immediately:
            self.save()

    def _global_skill_memory_path(self) -> str:
        return os.path.join(self.data_path, "global_skill_memory.json")

    def _default_global_skill_memory(self) -> Dict[str, Any]:
        return {
            "version": 1,
            "updated_at": 0.0,
            "skills": [],
        }

    def _normalize_global_skill_key(self, summary: str, kind: str = "") -> str:
        clean_summary = re.sub(r"\s+", " ", str(summary or "").strip().lower())
        clean_summary = clean_summary.strip("。.!?；;，,")
        clean_kind = str(kind or "preference").strip().lower()
        return f"{clean_kind}:{clean_summary}"

    def _normalize_skill_priority(self, value: Any, default: int = 50) -> int:
        try:
            priority = int(value if value is not None else default)
        except Exception:
            priority = default
        return max(0, min(100, priority))

    def _normalize_skill_tags(self, value: Any) -> List[str]:
        if not isinstance(value, list):
            return []
        tags: List[str] = []
        seen: set[str] = set()
        for item in value:
            text = str(item or "").strip()
            if not text or text in seen:
                continue
            seen.add(text)
            tags.append(text)
        return tags

    def _normalize_skill_applies_to(self, value: Any) -> Dict[str, List[str]]:
        payload = value if isinstance(value, dict) else {}
        result: Dict[str, List[str]] = {}
        for key in ("modes", "book_ids", "filepaths"):
            items = self._normalize_skill_tags(payload.get(key, []))
            if items:
                result[key] = items
        return result

    def _normalize_global_skill_memory(self, payload: Any) -> Dict[str, Any]:
        result = self._default_global_skill_memory()
        if not isinstance(payload, dict):
            return result

        try:
            result["updated_at"] = float(payload.get("updated_at", 0.0) or 0.0)
        except Exception:
            result["updated_at"] = 0.0

        raw_skills = payload.get("skills", [])
        normalized_skills: list[Dict[str, Any]] = []
        if isinstance(raw_skills, list):
            for item in raw_skills:
                if not isinstance(item, dict):
                    continue
                summary = str(item.get("summary", "") or "").strip()
                if not summary:
                    continue
                kind = str(item.get("kind", "preference") or "preference").strip().lower()
                if kind not in {"preference", "style", "workflow", "constraint"}:
                    kind = "preference"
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

                normalized_skills.append(
                    {
                        "id": str(item.get("id", "") or str(uuid.uuid4())).strip(),
                        "scope": "global",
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

        normalized_skills.sort(
            key=lambda item: (
                0 if str(item.get("status", "candidate") or "candidate") == "active" else 1,
                -int(item.get("priority", 50) or 50),
                -int(item.get("call_count", 0) or 0),
                -int(item.get("hit_count", 1) or 1),
                -float(item.get("confidence", 0.0) or 0.0),
                -float(item.get("last_seen_at", 0.0) or 0.0),
            )
        )
        result["skills"] = normalized_skills[:120]
        return result

    def _load_global_skill_memory(self):
        path = self._global_skill_memory_path()
        with self._global_skill_lock:
            if not os.path.exists(path):
                self._global_skill_memory = self._default_global_skill_memory()
                return
            try:
                with open(path, "r", encoding="utf-8") as f:
                    payload = json.load(f)
            except Exception:
                self._global_skill_memory = self._default_global_skill_memory()
                return
            self._global_skill_memory = self._normalize_global_skill_memory(payload)

    def _save_global_skill_memory(self):
        path = self._global_skill_memory_path()
        tmp_path = f"{path}.{uuid.uuid4().hex}.tmp"
        with self._global_skill_lock:
            payload = self._normalize_global_skill_memory(self._global_skill_memory)
            payload["updated_at"] = time.time()
            self._global_skill_memory = payload
            try:
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, path)
            finally:
                try:
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)
                except Exception:
                    pass
        self.register_llm_data_pending_change(["llm_data.skills"], save_immediately=True)

    def get_global_skill_memory(self) -> Dict[str, Any]:
        with self._global_skill_lock:
            payload = self._normalize_global_skill_memory(self._global_skill_memory)
        return {
            "version": int(payload.get("version", 1) or 1),
            "updated_at": float(payload.get("updated_at", 0.0) or 0.0),
            "skills": [dict(item) for item in payload.get("skills", []) if isinstance(item, dict)],
        }

    def apply_remote_global_skill_memory(self, payload: Dict[str, Any], save_immediately: bool = True):
        old_suspend = bool(self._suspend_sync_tracking)
        self._suspend_sync_tracking = True
        try:
            with self._global_skill_lock:
                self._global_skill_memory = self._normalize_global_skill_memory(payload)
            if save_immediately:
                self._save_global_skill_memory()
        finally:
            self._suspend_sync_tracking = old_suspend

    def get_active_global_skills(self, max_items: int = 5) -> List[Dict[str, Any]]:
        payload = self.get_global_skill_memory()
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

    def record_global_skill_use(self, skill_ids: List[str]):
        ids = {str(item).strip() for item in list(skill_ids or []) if str(item).strip()}
        if not ids:
            return
        changed = False
        now_ts = time.time()
        with self._global_skill_lock:
            for item in self._global_skill_memory.get("skills", []):
                if not isinstance(item, dict):
                    continue
                if str(item.get("id", "") or "").strip() in ids:
                    item["last_used_at"] = now_ts
                    try:
                        item["call_count"] = max(0, int(item.get("call_count", 0) or 0)) + 1
                    except Exception:
                        item["call_count"] = 1
                    changed = True
        if changed:
            self._save_global_skill_memory()

    def save_global_skill(self, skill: Dict[str, Any]) -> Dict[str, Any]:
        payload_in = skill if isinstance(skill, dict) else {}
        summary = str(payload_in.get("summary", "") or "").strip()
        if not summary:
            return {}

        kind = str(payload_in.get("kind", "preference") or "preference").strip().lower()
        if kind not in {"preference", "style", "workflow", "constraint"}:
            kind = "preference"
        status = str(payload_in.get("status", "active") or "active").strip().lower()
        if status not in {"candidate", "active", "disabled"}:
            status = "active"
        try:
            confidence = float(payload_in.get("confidence", 1.0) or 1.0)
        except Exception:
            confidence = 1.0
        confidence = max(0.0, min(1.0, confidence))

        clean_id = str(payload_in.get("id", "") or "").strip()
        now_ts = time.time()
        saved: Dict[str, Any] = {}
        with self._global_skill_lock:
            payload = self._normalize_global_skill_memory(self._global_skill_memory)
            skills = list(payload.get("skills", []))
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
                key = self._normalize_global_skill_key(summary, kind)
                existing = next(
                    (
                        item
                        for item in skills
                        if isinstance(item, dict)
                        and self._normalize_global_skill_key(item.get("summary", ""), item.get("kind", "preference")) == key
                    ),
                    None,
                )
            if existing is None:
                existing = {
                    "id": clean_id or str(uuid.uuid4()),
                    "scope": "global",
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
                    "scope": "global",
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
            payload["skills"] = skills
            self._global_skill_memory = payload
            saved = dict(existing)

        self._save_global_skill_memory()
        return saved

    def set_global_skill_status(self, skill_id: str, status: str) -> bool:
        clean_id = str(skill_id or "").strip()
        clean_status = str(status or "").strip().lower()
        if not clean_id or clean_status not in {"candidate", "active", "disabled"}:
            return False

        changed = False
        now_ts = time.time()
        with self._global_skill_lock:
            for item in self._global_skill_memory.get("skills", []):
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

        if changed:
            self._save_global_skill_memory()
        return changed

    def delete_global_skill(self, skill_id: str) -> bool:
        clean_id = str(skill_id or "").strip()
        if not clean_id:
            return False

        changed = False
        with self._global_skill_lock:
            skills = self._global_skill_memory.get("skills", [])
            if not isinstance(skills, list):
                return False
            filtered = [
                item
                for item in skills
                if not isinstance(item, dict) or str(item.get("id", "") or "").strip() != clean_id
            ]
            changed = len(filtered) != len(skills)
            if changed:
                self._global_skill_memory["skills"] = filtered

        if changed:
            self._save_global_skill_memory()
        return changed

    def upsert_global_skill_candidates(self, candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        normalized_candidates: list[Dict[str, Any]] = []
        for item in list(candidates or []):
            if not isinstance(item, dict):
                continue
            summary = str(item.get("summary", "") or "").strip()
            if not summary:
                continue
            kind = str(item.get("kind", "preference") or "preference").strip().lower()
            if kind not in {"preference", "style", "workflow", "constraint"}:
                kind = "preference"
            try:
                confidence = float(item.get("confidence", 0.0) or 0.0)
            except Exception:
                confidence = 0.0
            normalized_candidates.append(
                {
                    "summary": summary,
                    "kind": kind,
                    "confidence": max(0.0, min(1.0, confidence)),
                    "evidence": str(item.get("evidence", "") or "").strip(),
                }
            )

        if not normalized_candidates:
            return []

        now_ts = time.time()
        promoted: list[Dict[str, Any]] = []
        with self._global_skill_lock:
            payload = self._normalize_global_skill_memory(self._global_skill_memory)
            skills = list(payload.get("skills", []))
            index = {
                self._normalize_global_skill_key(item.get("summary", ""), item.get("kind", "preference")): item
                for item in skills
                if isinstance(item, dict)
            }

            for candidate in normalized_candidates:
                key = self._normalize_global_skill_key(candidate.get("summary", ""), candidate.get("kind", "preference"))
                existing = index.get(key)
                if existing is None:
                    existing = {
                        "id": str(uuid.uuid4()),
                        "scope": "global",
                        "summary": str(candidate.get("summary", "") or "").strip(),
                        "kind": str(candidate.get("kind", "preference") or "preference").strip().lower(),
                        "status": "active" if float(candidate.get("confidence", 0.0) or 0.0) >= 0.93 else "candidate",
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
                        if int(existing.get("hit_count", 1) or 1) >= 2 or float(existing.get("confidence", 0.0) or 0.0) >= 0.93:
                            existing["status"] = "active"

                if str(existing.get("status", "candidate") or "candidate") == "active":
                    promoted.append(dict(existing))

            payload["skills"] = skills
            self._global_skill_memory = payload
        self._save_global_skill_memory()
        return promoted

    def ensure_vector_store_dir(self, preferred_path: str | None = None) -> str:
        preferred = str(preferred_path or "").strip()
        if preferred:
            return preferred
        configured = str(getattr(self._llm_settings, "vector_store_dir", "") or "").strip()
        if configured:
            return configured
        return os.path.join(self.data_path, "vector_store")

    def get_llm_question_history(self) -> List[str]:
        return list(self._llm_question_history)

    def append_llm_question_history(self, question: str, max_items: int = 50):
        question = str(question).strip()
        if not question:
            return
        self._llm_question_history.append(question)
        if len(self._llm_question_history) > max_items:
            self._llm_question_history = self._llm_question_history[-max_items:]
        self.register_llm_data_pending_change(["llm_data.conversations"], save_immediately=False)
        self.save()

    def clear_llm_question_history(self):
        self._llm_question_history = []
        self.register_llm_data_pending_change(["llm_data.conversations"], save_immediately=False)
        self.save()

    def set_llm_question_history(self, questions: List[str], save_immediately: bool = True):
        raw_items = questions if isinstance(questions, list) else []
        old_suspend = bool(self._suspend_sync_tracking)
        self._suspend_sync_tracking = True
        try:
            self._llm_question_history = [str(x).strip() for x in raw_items if str(x).strip()][-50:]
            if save_immediately:
                self.save()
        finally:
            self._suspend_sync_tracking = old_suspend

    def get_sync_account_settings(self) -> SyncAccountSettings:
        return self._sync_account_settings

    def save_sync_account_settings(self, settings: SyncAccountSettings):
        active_profile_id = self._sanitize_profile_id(
            self.profile_id if self._profile_isolation_enabled else getattr(settings, "active_profile_id", DEFAULT_PROFILE_ID)
        )
        last_profile_id = self._sanitize_profile_id(getattr(settings, "last_profile_id", active_profile_id))
        self._sync_account_settings = SyncAccountSettings(
            username=str(getattr(settings, "username", "") or "").strip(),
            session_token=str(getattr(settings, "session_token", "") or "").strip(),
            server_url=str(getattr(settings, "server_url", "") or "").strip(),
            last_login_at=float(getattr(settings, "last_login_at", 0.0) or 0.0),
            active_profile_id=active_profile_id,
            last_profile_id=last_profile_id,
            membership_status=str(getattr(settings, "membership_status", "free") or "free").strip().lower(),
            membership_expires_at=float(getattr(settings, "membership_expires_at", 0.0) or 0.0),
            cloud_quota_bytes=int(getattr(settings, "cloud_quota_bytes", 100 * 1024 * 1024) or (100 * 1024 * 1024)),
        )
        self.register_settings_pending_change(["settings.sync_account"], save_immediately=False)
        self.save()

    def get_style_settings(self) -> StyleSettings:
        self._style_settings.page_number_standard = "physical"
        return self._style_settings

    def save_style_settings(self, settings: StyleSettings, save_immediately: bool = True):
        old = getattr(self, "_style_settings", None)
        settings.page_number_standard = "physical"
        # 仅当新对象与旧对象值不同时才标记变更
        # 注意：若为同一对象则始终标记（无法可靠检测原地修改）
        changed = old is None or old is settings or old != settings
        self._style_settings = settings
        if changed:
            self.register_settings_pending_change(["settings.style", "settings.shortcuts", "settings.view", "settings.general"], save_immediately=False)
        if save_immediately:
            self.save()

    def get_book(self, filepath: str) -> Optional[Book]:
        key = self._resolve_book_ref(filepath)
        return self._books.get(key) if key else None

    def get_book_by_id(self, book_id: str) -> Optional[Book]:
        target_id = str(book_id).strip()
        if not target_id:
            return None
        for book in self._books.values():
            if self._ensure_book_id(book) == target_id:
                return book
        return None

    def filepath_to_book_id(self, filepath: str) -> Optional[str]:
        key = self._resolve_book_key(filepath)
        if not key:
            return None
        book = self._books.get(key)
        if not book:
            return None
        book_id = self._ensure_book_id(book)
        self._book_id_map[key] = book_id
        return book_id

    def book_id_to_filepath(self, book_id: str) -> Optional[str]:
        target_id = str(book_id).strip()
        if not target_id:
            return None
        for path, book in self._books.items():
            if self._ensure_book_id(book) == target_id:
                return path
        return None

    def set_book_id_for_filepath(self, filepath: str, book_id: str, save_immediately: bool = True) -> bool:
        key = self._resolve_book_key(filepath)
        clean_book_id = str(book_id or "").strip()
        if not key or not clean_book_id:
            return False

        book = self._books.get(key)
        if not book:
            return False

        old_book_id = str(self._ensure_book_id(book)).strip()
        if old_book_id == clean_book_id:
            self._book_id_map[key] = clean_book_id
            return True

        book.book_id = clean_book_id
        self._book_id_map[key] = clean_book_id

        if old_book_id:
            old_state = self._sync_states.pop(old_book_id, None)
            if old_state is not None and clean_book_id not in self._sync_states:
                self._sync_states[clean_book_id] = old_state

        if save_immediately:
            self.save()
        return True

    def get_toc_page_range(self, filepath: str, default: str = "1-10") -> str:
        key = self._resolve_book_key(filepath)
        if not key:
            return default
        book = self._books.get(key)
        if not book:
            return default
        stats = book.interaction_stats if isinstance(book.interaction_stats, dict) else {}
        value = str(stats.get("toc_page_range", "")).strip()
        return value or default

    def save_toc_page_range(self, filepath: str, page_range: str):
        page_range = str(page_range).strip()
        if not page_range:
            return

        key = self._resolve_book_key(filepath)
        if not key:
            self.upsert_book(filepath)
            key = self._resolve_book_key(filepath) or filepath

        book = self._books.get(key)
        if not book:
            return

        stats = book.interaction_stats if isinstance(book.interaction_stats, dict) else {}
        stats["toc_page_range"] = page_range
        book.interaction_stats = stats
        self.register_book_pending_change(key, ["book.toc_page_range"], save_immediately=False)
        self.save()

    # ── 每本书的 LLM 资源目录 ──

    def get_resource_directory(self, filepath: str) -> tuple[str, bool]:
        """获取书籍的资源目录配置。返回 (directory_path, is_enabled)。"""
        key = self._resolve_book_key(filepath)
        if not key:
            return "", False
        book = self._books.get(key)
        if not book:
            return "", False
        return str(getattr(book, "resource_directory", "") or "").strip(), bool(getattr(book, "resource_dir_enabled", False))

    def set_resource_directory(self, filepath: str, directory: str, enabled: bool = True) -> bool:
        """设置书籍的资源目录。directory 为空且 enabled=False 时清除配置。"""
        key = self._resolve_book_key(filepath)
        if not key:
            self.upsert_book(filepath)
            key = self._resolve_book_key(filepath) or filepath
        book = self._books.get(key)
        if not book:
            return False
        clean_dir = str(directory or "").strip()
        book.resource_directory = clean_dir
        book.resource_dir_enabled = bool(enabled and clean_dir)
        self.register_book_pending_change(key, ["book.resource_directory", "book.resource_dir_enabled"], save_immediately=False)
        self.save()
        return True

    def get_toc_expanded_state(self, filepath: str) -> list[tuple[str, int]]:
        key = self._resolve_book_key(filepath)
        if not key:
            return []

        book = self._books.get(key)
        if not book:
            return []

        stats = book.interaction_stats if isinstance(book.interaction_stats, dict) else {}
        raw_state = stats.get("toc_expanded_state", [])
        if not isinstance(raw_state, list):
            return []

        parsed: list[tuple[str, int]] = []
        for entry in raw_state:
            if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                continue
            title = str(entry[0]).strip()
            if not title:
                continue
            try:
                page = int(entry[1])
            except Exception:
                continue
            parsed.append((title, page))
        return parsed

    def save_toc_expanded_state(self, filepath: str, expanded_items: list[tuple[str, int]]):
        key = self._resolve_book_key(filepath)
        if not key:
            self.upsert_book(filepath)
            key = self._resolve_book_key(filepath) or filepath

        book = self._books.get(key)
        if not book:
            return

        deduped: list[tuple[str, int]] = []
        seen: set[tuple[str, int]] = set()
        for entry in expanded_items:
            if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                continue
            title = str(entry[0]).strip()
            if not title:
                continue
            try:
                page = int(entry[1])
            except Exception:
                continue
            key_item = (title, page)
            if key_item in seen:
                continue
            seen.add(key_item)
            deduped.append(key_item)

        stats = book.interaction_stats if isinstance(book.interaction_stats, dict) else {}
        stats["toc_expanded_state"] = [[title, page] for title, page in deduped]
        book.interaction_stats = stats
        self.register_book_pending_change(key, ["book.toc_expanded_state"], save_immediately=False)
        self.save()

    def get_bookmark_collections(self, filepath: str) -> dict[str, list[dict]]:
        key = self._resolve_book_key(filepath)
        if not key:
            return {"未分类": []}

        book = self._books.get(key)
        if not book:
            return {"未分类": []}

        stats = book.interaction_stats if isinstance(book.interaction_stats, dict) else {}
        raw = stats.get("bookmark_collections", {})
        if not isinstance(raw, dict):
            return {"未分类": []}

        parsed: dict[str, list[dict]] = {}
        for collection_name, items in raw.items():
            name = str(collection_name).strip()
            if not name:
                continue

            normalized_items: list[dict] = []
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    title = str(item.get("title", "")).strip()
                    page = item.get("page")
                    if not title:
                        continue
                    try:
                        page = int(str(page))
                    except Exception:
                        continue
                    normalized_items.append(
                        {
                            "page": page,
                            "title": title,
                            "pinned": bool(item.get("pinned", False)),
                        }
                    )
            parsed[name] = normalized_items

        parsed.setdefault("未分类", [])
        return parsed

    def save_bookmark_collections(self, filepath: str, collections: dict[str, list[dict]]):
        key = self._resolve_book_key(filepath)
        if not key:
            self.upsert_book(filepath)
            key = self._resolve_book_key(filepath) or filepath

        book = self._books.get(key)
        if not book:
            return

        normalized: dict[str, list[dict]] = {}
        if isinstance(collections, dict):
            for collection_name, items in collections.items():
                name = str(collection_name).strip()
                if not name:
                    continue

                normalized_items: list[dict] = []
                seen_pages: set[int] = set()
                if isinstance(items, list):
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        title = str(item.get("title", "")).strip()
                        page = item.get("page")
                        if not title:
                            continue
                        try:
                            page = int(str(page))
                        except Exception:
                            continue
                        if page in seen_pages:
                            continue
                        seen_pages.add(page)
                        normalized_items.append(
                            {
                                "page": page,
                                "title": title,
                                "pinned": bool(item.get("pinned", False)),
                            }
                        )

                normalized[name] = normalized_items

        normalized.setdefault("未分类", [])
        stats = book.interaction_stats if isinstance(book.interaction_stats, dict) else {}
        stats["bookmark_collections"] = normalized
        book.interaction_stats = stats
        self.register_book_pending_change(key, ["book.bookmark_collections"], save_immediately=False)
        self.save()

    # --- 聊天草稿/滚动位置持久化 ---

    def get_chat_draft(self, filepath: str) -> dict[str, Any]:
        """获取某本书的聊天草稿（draft_input + scroll_anchor + conversation_mode）。"""
        key = self._resolve_book_key(filepath)
        if not key:
            return {}
        book = self._books.get(key)
        if not book:
            return {}
        stats = book.interaction_stats if isinstance(book.interaction_stats, dict) else {}
        raw = stats.get("chat_draft", {})
        return dict(raw) if isinstance(raw, dict) else {}

    def save_chat_draft(
        self,
        filepath: str,
        draft_input: str = "",
        scroll_anchor: int = 0,
        conversation_mode: str = "",
        save_immediately: bool = True,
    ) -> None:
        """保存某本书的聊天草稿。"""
        key = self._resolve_book_key(filepath)
        if not key:
            self.upsert_book(filepath)
            key = self._resolve_book_key(filepath) or filepath
        book = self._books.get(key)
        if not book:
            return
        stats = book.interaction_stats if isinstance(book.interaction_stats, dict) else {}
        draft: dict[str, Any] = {}
        if str(draft_input or "").strip():
            draft["draft_input"] = str(draft_input)
        if int(scroll_anchor or 0) > 0:
            draft["scroll_anchor"] = int(scroll_anchor)
        if str(conversation_mode or "").strip():
            draft["conversation_mode"] = str(conversation_mode)
        stats["chat_draft"] = draft
        book.interaction_stats = stats
        if save_immediately:
            self.save()

    def clear_chat_draft(self, filepath: str, save_immediately: bool = True) -> None:
        """清除某本书的聊天草稿。"""
        key = self._resolve_book_key(filepath)
        if not key:
            return
        book = self._books.get(key)
        if not book:
            return
        stats = book.interaction_stats if isinstance(book.interaction_stats, dict) else {}
        if "chat_draft" in stats:
            del stats["chat_draft"]
            book.interaction_stats = stats
            if save_immediately:
                self.save()

    def _norm_path_key(self, path: str) -> str:
        """Normalize a path for equality checks (NOT necessarily for storage keys)."""
        try:
            norm = os.path.normpath(path)
        except Exception:
            norm = path
        if os.name == "nt":
            norm = norm.lower()
        return norm

    def _resolve_book_key(self, filepath: str) -> Optional[str]:
        """Resolve a possibly-different string representation to the stored dict key."""
        if filepath in self._books:
            return filepath

        norm = self._norm_path_key(filepath)
        for k in self._books.keys():
            if self._norm_path_key(k) == norm:
                return k
        return None

    def _resolve_book_ref(self, key_or_path: str) -> Optional[str]:
        """Resolve either filepath or book_id into stored filepath key."""
        key = self._resolve_book_key(key_or_path)
        if key:
            return key
        return self.book_id_to_filepath(str(key_or_path))

    @staticmethod
    def _missing_sync_marker(book_id: str) -> str:
        return f"{MISSING_SYNC_PATH_PREFIX}{str(book_id).strip()}"

    @staticmethod
    def _marker_to_book_id(path: str) -> str:
        raw = str(path or "")
        if not raw.startswith(MISSING_SYNC_PATH_PREFIX):
            return ""
        return raw.split(":", 1)[1].strip()

    def _resolve_sync_state_key(self, key: str) -> Optional[str]:
        raw = str(key).strip()
        if not raw:
            return None
        if raw == SETTINGS_SYNC_KEY:
            return SETTINGS_SYNC_KEY
        if raw == COLLECTIONS_SYNC_KEY:
            return COLLECTIONS_SYNC_KEY
        if raw == LLM_DATA_SYNC_KEY:
            return LLM_DATA_SYNC_KEY
        if raw == EXAM_DATA_SYNC_KEY:
            return EXAM_DATA_SYNC_KEY

        if raw in self._sync_states and raw not in {SETTINGS_SYNC_KEY, COLLECTIONS_SYNC_KEY, LLM_DATA_SYNC_KEY, EXAM_DATA_SYNC_KEY}:
            return raw

        path_key = self._resolve_book_key(raw)
        if path_key:
            mapped = self.filepath_to_book_id(path_key)
            return mapped or path_key

        if self.book_id_to_filepath(raw):
            return raw
        return None

    def _parse_sync_state(self, payload: dict) -> SyncState:
        try:
            merge_status = SyncMergeStatus(str(payload.get("merge_status", SyncMergeStatus.CLEAN.value)))
        except ValueError:
            merge_status = SyncMergeStatus.CLEAN

        pending_fields = payload.get("pending_fields", [])
        field_updated_at = payload.get("field_updated_at", {})
        conflict_fields = payload.get("conflict_fields", [])
        conflict_reasons = payload.get("conflict_reasons", {})
        if not isinstance(pending_fields, list):
            pending_fields = []
        if not isinstance(field_updated_at, dict):
            field_updated_at = {}
        if not isinstance(conflict_fields, list):
            conflict_fields = []
        if not isinstance(conflict_reasons, dict):
            conflict_reasons = {}

        normalized_conflict_reasons = {
            str(k): str(v)
            for k, v in conflict_reasons.items()
            if str(k).strip()
        }

        return SyncState(
            local_version=int(payload.get("local_version", 0) or 0),
            synced_version=int(payload.get("synced_version", 0) or 0),
            merge_status=merge_status,
            pending_fields=[str(x) for x in pending_fields if str(x).strip()],
            field_updated_at={
                str(k): float(v or 0.0)
                for k, v in field_updated_at.items()
                if str(k).strip()
            },
            conflict_fields=[str(x) for x in conflict_fields if str(x).strip()],
            conflict_reasons=normalized_conflict_reasons,
            last_local_updated_at=float(payload.get("last_local_updated_at", 0.0) or 0.0),
            last_remote_updated_at=float(payload.get("last_remote_updated_at", 0.0) or 0.0),
            last_synced_at=float(payload.get("last_synced_at", 0.0) or 0.0),
        )

    def get_sync_state(self, filepath: str) -> Optional[SyncState]:
        key = self._resolve_sync_state_key(filepath)
        if not key:
            return None
        return self._sync_states.get(key)

    def get_settings_sync_state(self) -> SyncState:
        return self._sync_states.setdefault(SETTINGS_SYNC_KEY, SyncState())

    def get_collections_sync_state(self) -> SyncState:
        return self._sync_states.setdefault(COLLECTIONS_SYNC_KEY, SyncState())

    def get_llm_data_sync_state(self) -> SyncState:
        return self._sync_states.setdefault(LLM_DATA_SYNC_KEY, SyncState())

    def get_pending_sync_states(self) -> Dict[str, SyncState]:
        result: Dict[str, SyncState] = {}
        for key, state in self._sync_states.items():
            if state.pending_fields:
                result[key] = state
        return result

    def set_sync_dirty_callback(self, callback):
        self._sync_dirty_callback = callback if callable(callback) else None

    def get_sync_server_revision(self, account_key: str = "") -> int:
        key = str(account_key or "__default__").strip() or "__default__"
        try:
            return max(0, int((self._sync_server_revisions or {}).get(key, 0) or 0))
        except Exception:
            return 0

    def set_sync_server_revision(self, account_key: str, revision: int, save_immediately: bool = True):
        key = str(account_key or "__default__").strip() or "__default__"
        try:
            value = max(0, int(revision or 0))
        except Exception:
            value = 0
        current = self.get_sync_server_revision(key)
        if value <= current:
            return
        self._sync_server_revisions[key] = value
        if save_immediately:
            self.save()

    def reset_sync_server_revision(self, account_key: str = "", save_immediately: bool = True):
        key = str(account_key or "__default__").strip() or "__default__"
        if key in self._sync_server_revisions:
            self._sync_server_revisions.pop(key, None)
            if save_immediately:
                self.save()

    def set_sync_state(self, key: str, state: SyncState, save_immediately: bool = True):
        resolved = self._resolve_sync_state_key(key) or str(key)
        self._sync_states[resolved] = state
        if save_immediately:
            self.save()

    def _sync_outbox_task_id(self, key: str) -> str:
        resolved = self._resolve_sync_state_key(key) or str(key or "").strip()
        if not resolved:
            resolved = "__unknown__"
        return hashlib.sha1(f"{self.profile_id}:{resolved}".encode("utf-8")).hexdigest()

    def _normalize_sync_outbox_key(self, key: str) -> str:
        raw = str(key or "").strip()
        if not raw:
            return ""
        return self._resolve_sync_state_key(raw) or raw

    def _load_sync_outbox(self, raw_items: object):
        self._sync_outbox = {}
        if not isinstance(raw_items, list):
            return
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            key = self._normalize_sync_outbox_key(str(raw.get("key", "") or ""))
            if not key:
                continue
            fields = sorted({str(field) for field in (raw.get("fields", []) or []) if str(field).strip()})
            if not fields:
                continue
            task_id = str(raw.get("id", "") or "").strip() or self._sync_outbox_task_id(key)
            now = time.time()
            existing = self._sync_outbox.get(task_id)
            if isinstance(existing, dict):
                merged_fields = sorted(set(_coerce_str_list(existing.get("fields"))) | set(fields))
                existing["fields"] = merged_fields
                existing["updated_at"] = max(_coerce_float(existing.get("updated_at")), _coerce_float(raw.get("updated_at")))
                continue
            status = str(raw.get("status", "pending") or "pending").strip().lower()
            if status not in {"pending", "failed"}:
                status = "pending"
            try:
                created_at = float(raw.get("created_at", 0.0) or 0.0)
            except Exception:
                created_at = 0.0
            try:
                updated_at = float(raw.get("updated_at", 0.0) or 0.0)
            except Exception:
                updated_at = 0.0
            try:
                attempts = max(0, int(raw.get("attempts", 0) or 0))
            except Exception:
                attempts = 0
            try:
                next_retry_at = max(0.0, float(raw.get("next_retry_at", 0.0) or 0.0))
            except Exception:
                next_retry_at = 0.0
            self._sync_outbox[task_id] = {
                "id": task_id,
                "key": key,
                "profile_id": str(raw.get("profile_id", self.profile_id) or self.profile_id),
                "fields": fields,
                "status": status,
                "created_at": created_at or now,
                "updated_at": updated_at or created_at or now,
                "attempts": attempts,
                "next_retry_at": next_retry_at,
                "last_error": str(raw.get("last_error", "") or ""),
            }

    def _enqueue_sync_outbox(self, key: str, fields: List[str]):
        if self._suspend_sync_tracking:
            return
        resolved = self._normalize_sync_outbox_key(key)
        field_set = {str(field) for field in (fields or []) if str(field).strip()}
        if not resolved or not field_set:
            return
        task_id = self._sync_outbox_task_id(resolved)
        now = time.time()
        task = self._sync_outbox.get(task_id)
        if not isinstance(task, dict):
            task = {
                "id": task_id,
                "key": resolved,
                "profile_id": str(self.profile_id),
                "fields": [],
                "status": "pending",
                "created_at": now,
                "updated_at": now,
                "attempts": 0,
                "next_retry_at": 0.0,
                "last_error": "",
            }
            self._sync_outbox[task_id] = task
        task["key"] = resolved
        task["profile_id"] = str(self.profile_id)
        task["fields"] = sorted(set(_coerce_str_list(task.get("fields"))) | field_set)
        task["status"] = "pending"
        task["updated_at"] = now
        task["next_retry_at"] = 0.0
        task["last_error"] = ""

    def get_sync_outbox_pending_field_map(self, include_deferred: bool = False) -> Dict[str, List[str]]:
        now = time.time()
        result: Dict[str, List[str]] = {}
        for task in (self._sync_outbox or {}).values():
            if not isinstance(task, dict):
                continue
            status = str(task.get("status", "pending") or "pending")
            if status not in {"pending", "failed"}:
                continue
            try:
                next_retry_at = _coerce_float(task.get("next_retry_at"))
            except Exception:
                next_retry_at = 0.0
            if (not include_deferred) and next_retry_at > now:
                continue
            key = self._normalize_sync_outbox_key(str(task.get("key", "") or ""))
            fields = sorted(set(_coerce_str_list(task.get("fields"))))
            if not key or not fields:
                continue
            result[key] = sorted(set(result.get(key, []) or []) | set(fields))
        return result

    def has_sync_outbox_pending(self, include_deferred: bool = True) -> bool:
        return bool(self.get_sync_outbox_pending_field_map(include_deferred=include_deferred))

    def mark_sync_outbox_fields_done(self, key: str, fields: List[str], save_immediately: bool = False):
        resolved = self._normalize_sync_outbox_key(key)
        field_set = {str(field) for field in (fields or []) if str(field).strip()}
        if not resolved or not field_set:
            return
        task_id = self._sync_outbox_task_id(resolved)
        task = self._sync_outbox.get(task_id)
        if not isinstance(task, dict):
            return
        remaining = sorted(set(_coerce_str_list(task.get("fields"))) - field_set)
        if remaining:
            task["fields"] = remaining
            task["updated_at"] = time.time()
        else:
            self._sync_outbox.pop(task_id, None)
        if save_immediately:
            self.save()

    def mark_sync_outbox_due_failed(
        self,
        error_text: str,
        retry_delay_seconds: float = 60.0,
        save_immediately: bool = False,
    ):
        now = time.time()
        delay = max(10.0, float(retry_delay_seconds or 60.0))
        for task in (self._sync_outbox or {}).values():
            if not isinstance(task, dict):
                continue
            try:
                next_retry_at = _coerce_float(task.get("next_retry_at"))
            except Exception:
                next_retry_at = 0.0
            if next_retry_at > now:
                continue
            attempts = max(0, _coerce_int(task.get("attempts"))) + 1
            backoff = min(15 * 60.0, delay * (2 ** min(attempts - 1, 4)))
            task["status"] = "failed"
            task["attempts"] = attempts
            task["updated_at"] = now
            task["next_retry_at"] = now + backoff
            task["last_error"] = str(error_text or "sync failed")[:500]
        if save_immediately:
            self.save()

    def mark_sync_merged(self, key: str, remote_version: int = 0, merged_fields: Optional[List[str]] = None):
        resolved = self._resolve_sync_state_key(key) or str(key)
        state = self._sync_states.setdefault(resolved, SyncState())
        merged_set = set(merged_fields or state.pending_fields)
        state.pending_fields = [f for f in state.pending_fields if f not in merged_set]
        for field in merged_set:
            state.field_updated_at.pop(str(field), None)
        state.conflict_fields = [f for f in state.conflict_fields if f not in merged_set]
        if state.conflict_reasons:
            for field in merged_set:
                state.conflict_reasons.pop(str(field), None)
        state.synced_version = max(int(state.local_version), int(remote_version))
        if state.conflict_fields:
            state.merge_status = SyncMergeStatus.CONFLICT
        elif state.pending_fields:
            state.merge_status = SyncMergeStatus.PENDING
        else:
            state.merge_status = SyncMergeStatus.CLEAN
        state.last_synced_at = time.time()
        self.mark_sync_outbox_fields_done(resolved, list(merged_set), save_immediately=False)

    def mark_sync_conflict(
        self,
        key: str,
        conflict_fields: List[str],
        remote_updated_at: float = 0.0,
        remote_version: int = 0,
        conflict_reasons: Optional[Dict[str, str]] = None,
    ):
        resolved = self._resolve_sync_state_key(key) or str(key)
        state = self._sync_states.setdefault(resolved, SyncState())
        current_conflicts = set(state.conflict_fields)
        for field in conflict_fields:
            if field:
                current_conflicts.add(str(field))
        state.conflict_fields = sorted(current_conflicts)
        if conflict_reasons:
            for field, reason in conflict_reasons.items():
                clean_field = str(field).strip()
                if clean_field:
                    state.conflict_reasons[clean_field] = str(reason)
        state.merge_status = SyncMergeStatus.CONFLICT
        state.synced_version = max(int(state.synced_version), int(remote_version or 0))
        state.last_remote_updated_at = float(remote_updated_at or 0.0)
        state.last_synced_at = time.time()

    def _book_full_sync_fields(self) -> List[str]:
        return [
            "book.filename",
            "book.document_format",
            "book.last_page",
            "book.last_location",
            "book.zoom_factor",
            "book.structure_status",
            "book.toc_page_range",
            "book.toc_expanded_state",
            "book.bookmark_collections",
            "book.bookmarks",
            "book.last_accessed",
        ]

    def _settings_full_sync_fields(self) -> List[str]:
        return [
            "settings.view",
            "settings.general",
            "settings.ocr",
            "settings.llm",
            "settings.style",
            "settings.shortcuts",
        ]

    def _llm_data_full_sync_fields(self) -> List[str]:
        return [
            "llm_data.conversations",
            "llm_data.knowledge",
            "llm_data.skills",
            "llm_data.local_skill_packages",
        ]

    def mark_all_sync_pending(self, include_settings: bool = True, save_immediately: bool = True) -> int:
        marked = 0
        full_book_fields = self._book_full_sync_fields()
        for path in self._books.keys():
            key = self.filepath_to_book_id(path) or path
            state = self._sync_states.setdefault(key, SyncState())
            before = len(state.pending_fields)
            self._register_pending_change(state, full_book_fields, key=key)
            if len(state.pending_fields) != before:
                marked += 1

        if include_settings:
            settings_state = self._sync_states.setdefault(SETTINGS_SYNC_KEY, SyncState())
            self._register_pending_change(settings_state, self._settings_full_sync_fields(), key=SETTINGS_SYNC_KEY)
            llm_state = self._sync_states.setdefault(LLM_DATA_SYNC_KEY, SyncState())
            self._register_pending_change(llm_state, self._llm_data_full_sync_fields(), key=LLM_DATA_SYNC_KEY)

        if save_immediately:
            self.save()
        return marked

    def requeue_conflict_fields(self, key: str, fields: Optional[List[str]] = None, save_immediately: bool = True) -> int:
        resolved = self._resolve_sync_state_key(key) or str(key)
        state = self._sync_states.setdefault(resolved, SyncState())
        selected = [str(x) for x in (fields or state.conflict_fields) if str(x).strip()]
        if not selected:
            return 0

        self._register_pending_change(state, selected, key=resolved)
        selected_set = set(selected)
        state.conflict_fields = [f for f in state.conflict_fields if f not in selected_set]
        for field in selected_set:
            state.conflict_reasons.pop(field, None)

        if state.conflict_fields:
            state.merge_status = SyncMergeStatus.CONFLICT
        elif state.pending_fields:
            state.merge_status = SyncMergeStatus.PENDING
        else:
            state.merge_status = SyncMergeStatus.CLEAN

        if save_immediately:
            self.save()
        return len(selected)

    def register_settings_pending_change(self, fields: List[str], save_immediately: bool = True):
        if self._suspend_sync_tracking:
            return
        state = self._sync_states.setdefault(SETTINGS_SYNC_KEY, SyncState())
        self._register_pending_change(state, fields, key=SETTINGS_SYNC_KEY)
        if save_immediately:
            self.save()

    def register_collection_pending_change(self, fields: Optional[List[str]] = None, save_immediately: bool = True):
        if self._suspend_sync_tracking:
            return
        state = self._sync_states.setdefault(COLLECTIONS_SYNC_KEY, SyncState())
        self._register_pending_change(state, fields or ["collections.items"], key=COLLECTIONS_SYNC_KEY)
        if save_immediately:
            self.save()

    def register_llm_data_pending_change(self, fields: Optional[List[str]] = None, save_immediately: bool = True):
        if self._suspend_sync_tracking:
            return
        state = self._sync_states.setdefault(LLM_DATA_SYNC_KEY, SyncState())
        self._register_pending_change(state, fields or self._llm_data_full_sync_fields(), key=LLM_DATA_SYNC_KEY)
        if save_immediately:
            self.save()

    def register_exam_data_pending_change(self, fields: Optional[List[str]] = None, save_immediately: bool = True):
        if self._suspend_sync_tracking:
            return
        state = self._sync_states.setdefault(EXAM_DATA_SYNC_KEY, SyncState())
        self._register_pending_change(state, fields or ["exam_data.all"], key=EXAM_DATA_SYNC_KEY)
        if save_immediately:
            self.save()

    def get_exam_data_sync_state(self) -> SyncState:
        return self._sync_states.get(EXAM_DATA_SYNC_KEY, SyncState())

    def mark_exam_data_sync_merged(self, remote_version: int, merged_fields: Optional[List[str]] = None):
        state = self._sync_states.setdefault(EXAM_DATA_SYNC_KEY, SyncState())
        state.synced_version = max(int(state.synced_version), int(remote_version))
        state.last_synced_at = time.time()
        merged = set(merged_fields or [])
        if merged:
            pending = set(state.pending_fields) - merged
            state.pending_fields = sorted(pending)
            for f in merged:
                state.conflict_fields = [cf for cf in state.conflict_fields if cf != f]
                state.conflict_reasons.pop(f, None)
        if state.conflict_fields:
            state.merge_status = SyncMergeStatus.CONFLICT
        elif state.pending_fields:
            state.merge_status = SyncMergeStatus.PENDING
        else:
            state.merge_status = SyncMergeStatus.CLEAN

    def register_book_pending_change(self, filepath: str, fields: List[str], save_immediately: bool = True):
        if self._suspend_sync_tracking:
            return
        path_key = self._resolve_book_ref(filepath)
        if not path_key:
            return
        key = self.filepath_to_book_id(path_key) or path_key
        state = self._sync_states.setdefault(key, SyncState())
        self._register_pending_change(state, fields, key=key)
        if save_immediately:
            self.save()

    def _register_pending_change(self, state: SyncState, fields: List[str], key: str = ""):
        field_set = {str(x) for x in (fields or []) if str(x).strip()}
        if not field_set:
            return

        pending = set(state.pending_fields)
        pending.update(field_set)
        state.pending_fields = sorted(pending)
        state.local_version = int(state.local_version) + 1
        state.merge_status = SyncMergeStatus.PENDING
        updated_at = time.time()
        for field in field_set:
            state.field_updated_at[field] = float(updated_at)
        state.last_local_updated_at = updated_at
        if key:
            self._enqueue_sync_outbox(key, sorted(field_set))
        callback = getattr(self, "_sync_dirty_callback", None)
        if callable(callback):
            try:
                callback(sorted(field_set))
            except Exception:
                pass

    def _build_book_reading_position_payload(self, book: Book) -> Dict[str, object]:
        document_format = str(getattr(book, "document_format", "") or self.infer_document_format(book.filepath)).strip().lower()
        if document_format not in {"pdf", "epub"}:
            document_format = self.infer_document_format(book.filepath)
        try:
            display_page = int(getattr(book, "last_page", 0) or 0)
        except Exception:
            display_page = 0
        if display_page < 0:
            display_page = 0
        location = str(getattr(book, "last_location", "") or "")
        return {
            "document_format": document_format,
            "display_page": display_page,
            "page_index": (display_page - 1) if display_page > 0 else None,
            "page_label": f"第 {display_page} 页" if display_page > 0 else "",
            "location": location,
        }

    def get_book_sync_payload(self, filepath: str) -> Optional[dict]:
        book = self.get_book(filepath)
        if not book:
            return None
        stats = book.interaction_stats if isinstance(book.interaction_stats, dict) else {}
        bookmarks = self.get_bookmarks(book.filepath)
        return {
            "book.book_id": str(self._ensure_book_id(book)),
            "book.filename": str(os.path.basename(book.filepath or "")),
            "book.filepath": str(book.filepath),
            "book.document_format": str(getattr(book, "document_format", "") or self.infer_document_format(book.filepath)),
            "book.last_page": int(book.last_page),
            "book.last_location": str(getattr(book, "last_location", "") or ""),
            "book.reading_position": self._build_book_reading_position_payload(book),
            "book.zoom_factor": float(book.zoom_factor),
            "book.structure_status": str(book.structure_status.value),
            "book.toc_page_range": str(stats.get("toc_page_range", "")),
            "book.toc_expanded_state": list(stats.get("toc_expanded_state", [])),
            "book.bookmark_collections": dict(stats.get("bookmark_collections", {})),
            "book.bookmarks": [
                {
                    "page": int(bm.page),
                    "title": str(bm.title),
                    "pinned": bool(getattr(bm, "pinned", False)),
                }
                for bm in bookmarks
            ],
            "book.last_accessed": float(book.last_accessed),
            "book.rag_index_status": str(getattr(book, "rag_index_status", "none") or "none"),
            "book.rag_indexed_at": float(getattr(book, "rag_indexed_at", 0.0) or 0.0),
            "book.rag_embedding_model": str(getattr(book, "rag_embedding_model", "") or ""),
            "book.rag_index_version": int(getattr(book, "rag_index_version", 0) or 0),
            "book.rag_cross_book_enabled": bool(getattr(book, "rag_cross_book_enabled", True)),
            "book.rag_chunks_count": int(getattr(book, "rag_chunks_count", 0) or 0),
            "book.selected_chat_model": str(getattr(book, "selected_chat_model", "") or ""),
        }

    def get_missing_book_sync_entries(self) -> Dict[str, Dict[str, object]]:
        return {
            str(book_id): self._normalize_missing_book_sync_payload(str(book_id), payload)
            for book_id, payload in self._missing_book_sync_data.items()
            if str(book_id).strip() and isinstance(payload, dict)
        }

    def get_missing_book_sync_entry(self, book_id: str) -> Optional[Dict[str, object]]:
        clean_book_id = str(book_id).strip()
        if not clean_book_id:
            return None
        payload = self._missing_book_sync_data.get(clean_book_id)
        if not isinstance(payload, dict):
            return None
        return self._normalize_missing_book_sync_payload(clean_book_id, payload)

    def upsert_missing_book_sync_entry(self, book_id: str, payload: Dict[str, object], save_immediately: bool = True):
        clean_book_id = str(book_id).strip()
        if not clean_book_id:
            return
        if not isinstance(payload, dict):
            payload = {}
        normalized = self._normalize_missing_book_sync_payload(clean_book_id, payload)
        self._missing_book_sync_data[clean_book_id] = normalized
        if save_immediately:
            self.save()

    def _normalize_missing_book_sync_payload(self, book_id: str, payload: Dict[str, object]) -> Dict[str, object]:
        normalized = {
            str(k): v
            for k, v in payload.items()
            if str(k).strip()
        }
        clean_book_id = str(book_id).strip()
        normalized.setdefault("book.book_id", clean_book_id)

        filename = str(normalized.get("book.filename", "")).strip()
        if not filename:
            title = str(normalized.get("book.title", "")).strip()
            remote_path = str(normalized.get("book.filepath", "")).strip()
            path_name = os.path.basename(remote_path) if remote_path else ""
            filename = title or path_name or (f"缺失书籍-{clean_book_id[:8]}" if clean_book_id else "缺失书籍")
            normalized["book.filename"] = filename

        return normalized

    def remove_missing_book_sync_entry(self, book_id: str, save_immediately: bool = True):
        clean_book_id = str(book_id).strip()
        if not clean_book_id:
            return
        self._missing_book_sync_data.pop(clean_book_id, None)
        if save_immediately:
            self.save()

    def _normalize_sync_bookmarks(self, raw_bookmarks: object) -> List[Bookmark]:
        result: List[Bookmark] = []
        if not isinstance(raw_bookmarks, list):
            return result
        seen_pages: set[int] = set()
        for item in raw_bookmarks:
            if not isinstance(item, dict):
                continue
            try:
                page = int(item.get("page", 0))
            except Exception:
                continue
            if page <= 0 or page in seen_pages:
                continue
            title = str(item.get("title", "")).strip()
            if not title:
                title = f"第 {page} 页"
            seen_pages.add(page)
            result.append(Bookmark(page=page, title=title, pinned=bool(item.get("pinned", False))))
        result.sort(key=lambda b: (0 if bool(getattr(b, "pinned", False)) else 1, int(getattr(b, "page", 0))))
        return result

    def _try_bind_missing_book_sync_entry(
        self,
        filepath: str,
        save_immediately: bool = False,
        expected_book_id: str | None = None,
    ) -> bool:
        key = self._resolve_book_key(filepath)
        if not key:
            return False
        book = self._books.get(key)
        if not book:
            return False

        filename = os.path.basename(str(filepath or "")).strip().lower()
        if not filename:
            return False
        local_format = str(getattr(book, "document_format", "") or self.infer_document_format(filepath)).strip().lower()

        matched_book_id = ""
        matched_payload: Dict[str, object] = {}
        expected = str(expected_book_id or "").strip()
        for book_id, payload in self._missing_book_sync_data.items():
            if expected and str(book_id).strip() != expected:
                continue
            remote_name = str(payload.get("book.filename", "")).strip().lower()
            remote_format = str(payload.get("book.document_format", "") or self.infer_document_format(remote_name)).strip().lower()
            if remote_name and remote_name == filename and (not remote_format or remote_format == local_format):
                matched_book_id = str(book_id).strip()
                matched_payload = dict(payload)
                break

        if not matched_book_id:
            return False

        old_book_id = str(self._ensure_book_id(book)).strip()
        book.book_id = matched_book_id
        self._book_id_map[key] = matched_book_id

        if old_book_id and old_book_id != matched_book_id:
            old_state = self._sync_states.pop(old_book_id, None)
            target_state = self._sync_states.get(matched_book_id)
            if old_state is not None and target_state is None:
                self._sync_states[matched_book_id] = old_state

        self.apply_remote_book_fields(key, matched_payload)
        marker = self._missing_sync_marker(matched_book_id)
        for collection in self._collections:
            replaced = False
            new_paths: List[str] = []
            for path in list(collection.book_paths or []):
                if path == marker:
                    replaced = True
                    if key not in new_paths:
                        new_paths.append(key)
                    continue
                if path not in new_paths:
                    new_paths.append(path)
            if replaced:
                collection.book_paths = new_paths
        self._missing_book_sync_data.pop(matched_book_id, None)

        if save_immediately:
            self.save()
        return True

    def _resolve_existing_book_path_for_missing_payload(self, payload: Dict[str, object]) -> Optional[str]:
        if not isinstance(payload, dict):
            return None

        remote_path = str(payload.get("book.filepath", "") or "").strip()
        if remote_path:
            resolved = self._resolve_book_key(remote_path)
            if resolved:
                return resolved

        filename = str(payload.get("book.filename", "") or "").strip().lower()
        if not filename:
            return None
        remote_format = str(payload.get("book.document_format", "") or self.infer_document_format(filename)).strip().lower()

        candidates: List[str] = []
        for path in self._books.keys():
            local_name = os.path.basename(str(path or "")).strip().lower()
            if local_name == filename:
                book = self._books.get(path)
                local_format = str(getattr(book, "document_format", "") or self.infer_document_format(path)).strip().lower()
                if remote_format and local_format != remote_format:
                    continue
                candidates.append(path)

        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]

        candidates.sort(
            key=lambda p: float(getattr(self._books.get(p), "last_accessed", 0.0) or 0.0),
            reverse=True,
        )
        return candidates[0]

    def bind_missing_book_sync_entries(self, save_immediately: bool = True) -> int:
        bound_count = 0
        for book_id, payload in list(self._missing_book_sync_data.items()):
            resolved_path = self._resolve_existing_book_path_for_missing_payload(payload)
            if not resolved_path:
                continue
            if self._try_bind_missing_book_sync_entry(
                resolved_path,
                save_immediately=False,
                expected_book_id=str(book_id),
            ):
                bound_count += 1

        if bound_count > 0 and save_immediately:
            self.save()
        return bound_count

    def bind_missing_book_sync_entry_for_filepath(self, filepath: str, save_immediately: bool = True) -> bool:
        matched = self._try_bind_missing_book_sync_entry(filepath, save_immediately=False)
        if matched and save_immediately:
            self.save()
        return matched

    def migrate_book_path_for_import(self, new_path: str, save_immediately: bool = True) -> bool:
        """Try to migrate a moved book record (broken old path -> new_path) before importing as a new book."""
        clean_new_path = str(new_path or "").strip()
        if not clean_new_path or (not os.path.isfile(clean_new_path)):
            return False

        existing_key = self._resolve_book_key(clean_new_path)
        if existing_key:
            return False

        try:
            new_stat = os.stat(clean_new_path)
        except Exception:
            return False
        new_sample_fingerprint = self._compute_sample_fingerprint(clean_new_path)

        target_filename = os.path.basename(clean_new_path).strip().lower()
        source_key = ""

        # 1) Strong match: inode + size on a broken local record.
        for path, book in self._books.items():
            if os.path.exists(path):
                continue
            try:
                inode = int(getattr(book, "file_inode", 0) or 0)
                size = int(getattr(book, "file_size", 0) or 0)
            except Exception:
                inode = 0
                size = 0
            if inode > 0 and size > 0 and inode == int(new_stat.st_ino) and size == int(new_stat.st_size):
                source_key = path
                break

        # 2) Cross-disk fallback: unique broken record with the same sampled content fingerprint.
        if (not source_key) and new_sample_fingerprint:
            fingerprint_candidates: List[str] = []
            for path, book in self._books.items():
                if os.path.exists(path):
                    continue
                if str(getattr(book, "file_sample_fingerprint", "") or "") != new_sample_fingerprint:
                    continue
                fingerprint_candidates.append(path)

            if len(fingerprint_candidates) == 1:
                source_key = fingerprint_candidates[0]

        # 3) Fallback: unique broken record with same filename (and same size if available).
        if not source_key and target_filename:
            filename_candidates: List[str] = []
            for path, book in self._books.items():
                if os.path.exists(path):
                    continue
                local_name = os.path.basename(str(path or "")).strip().lower()
                if local_name != target_filename:
                    continue

                try:
                    size = int(getattr(book, "file_size", 0) or 0)
                except Exception:
                    size = 0

                if size > 0 and size != int(new_stat.st_size):
                    continue
                filename_candidates.append(path)

            if len(filename_candidates) == 1:
                source_key = filename_candidates[0]

        if not source_key:
            return False

        self.update_book_path(source_key, clean_new_path, merge_strategy="keep_best")
        if save_immediately:
            self.save()
        return True

    @staticmethod
    def _llm_sync_field_whitelist() -> set[str]:
        # 仅同步非敏感配置，严禁同步任何密钥/token。
        return {
            "provider",
            "model",
            "api_base_url",
            "ollama_model",
            "byok_enabled",
            "byok_base_url",
            "byok_model",
            "differential_enabled",
            "differential_function",
            "differential_base_url",
            "differential_model",
            "history_turns",
            "context_max_chars",
            "model_context_window_tokens",
            "rag_enabled",
            "cross_book_rag_enabled",
            "embedding_base_url",
            "embedding_model",
            "vector_store_dir",
            "embedding_top_k",
            "embedding_chunk_size",
            "embedding_chunk_overlap",
            "tool_result_store_persist_enabled",
            "tool_result_store_persist_path",
            "orchestration_mode",
            "planner_user_chars_threshold",
            "planner_force_for_toc",
            "max_local_replan_rounds",
            "max_parallel_workers",
            "tool_loop_continue_interval",
            "tool_loop_intermediate_retry_limit",
            "max_tool_loop_rounds",
            "max_tool_calls_per_request",
            "max_request_duration_ms",
            "tool_capability_mode",
            "llm_trace_enabled",
        }

    def _build_llm_sync_payload(self) -> dict:
        raw = asdict(self._llm_settings)
        whitelist = self._llm_sync_field_whitelist()
        return {
            str(k): v
            for k, v in raw.items()
            if str(k) in whitelist
        }

    def _apply_remote_llm_sync_payload(self, payload: dict):
        if not isinstance(payload, dict):
            return

        whitelist = self._llm_sync_field_whitelist()
        safe_patch = {
            str(k): v
            for k, v in payload.items()
            if str(k) in whitelist
        }

        llm_defaults = asdict(self._llm_settings)
        llm_defaults.update(safe_patch)
        llm_defaults["tool_capability_mode"] = normalize_tool_capability_mode(llm_defaults.get("tool_capability_mode", "manual"))
        self._llm_settings = LlmSettings(**llm_defaults)

    def get_settings_sync_payload(self) -> dict:
        style_dict = asdict(self._style_settings)
        style_dict["page_number_standard"] = "physical"
        style_keys_view = {
            "view_mode",
            "view_page_spacing",
            "page_number_standard",
            "view_discrete_auto_flip_h",
            "view_discrete_auto_flip_v",
            "view_discrete_page_extend",
            "view_discrete_page_extend_px",
            "hide_expand_button_in_immersive",
        }
        style_keys_general = {
            "settings_save_mode",
            "auto_select_sentence_punct",
            "allow_wheel_adjust_parameters",
            "focus_line_k_ms",
            "focus_line_cwnd_initial",
            "focus_line_cwnd_min",
            "focus_line_cwnd_max",
            "focus_line_speed_boost",
            "focus_line_shrink_ramp_ms",
            "focus_line_logistic_a",
            "focus_line_shrink_min_speed",
            "focus_line_shrink_max_speed",
            "focus_line_threshold_p",
            "focus_line_cs_decay_ms",
            "focus_line_shrink_delay_ms",
            "focus_line_custom_colors_enabled",
            "focus_line_current_line_color",
            "focus_line_other_line_color",
            "focus_line_non_current_max_lines",
            "focus_line_scroll_ahead_lines",
            "focus_line_algorithm",
            "sort_by",
            "sort_asc",
            "active_book_limit",
            "dashboard_total_slots",
            "quick_access_slots",
        }
        style_keys_style = {
            "theme_preset",
            "primary_color",
            "secondary_color",
            "background_color",
            "text_color",
        }
        return {
            "settings.ocr": asdict(self._settings),
            "settings.llm": self._build_llm_sync_payload(),
            "settings.view": {
                k: style_dict[k]
                for k in style_keys_view
                if k in style_dict
            },
            "settings.general": {
                k: style_dict[k]
                for k in style_keys_general
                if k in style_dict
            },
            "settings.style": {
                k: style_dict[k]
                for k in style_keys_style
                if k in style_dict
            },
            "settings.shortcuts": dict(getattr(self._style_settings, "shortcuts", {}) or {}),
        }

    def get_collections_sync_payload(self) -> dict:
        items: List[dict] = []
        for collection in self._collections:
            book_ids: List[str] = []
            seen: set[str] = set()
            for path in collection.book_paths:
                marker_book_id = self._marker_to_book_id(path)
                book_id = marker_book_id or self.filepath_to_book_id(path)
                if book_id and book_id not in seen:
                    seen.add(book_id)
                    book_ids.append(book_id)

            items.append(
                {
                    "id": str(collection.id),
                    "name": str(collection.name),
                    "type": str(collection.type),
                    "book_ids": book_ids,
                }
            )
        return {"collections.items": items}

    def get_books_map(self) -> Dict[str, Book]:
        return dict(self._books)

    def _normalize_related_book_ids(self, raw_values, *, current_book_id: str = "") -> List[str]:
        current_id = str(current_book_id or "").strip()
        if not isinstance(raw_values, (list, tuple, set)):
            return []
        normalized: List[str] = []
        seen: set[str] = set()
        for value in raw_values:
            book_id = str(value or "").strip()
            if not book_id or book_id == current_id or book_id in seen:
                continue
            seen.add(book_id)
            normalized.append(book_id)
        return normalized

    def apply_remote_book_fields(self, filepath: str, fields: Dict[str, object], mark_merged: bool = True):
        if not fields:
            return

        key = self._resolve_book_ref(filepath)
        if not key:
            inferred_path = str(fields.get("book.filepath", "")).strip()
            if inferred_path and os.path.exists(inferred_path):
                self.upsert_book(inferred_path)
                key = self._resolve_book_ref(inferred_path)
        if not key:
            return

        self._suspend_sync_tracking = True
        try:
            if "book.document_format" in fields:
                raw_format = str(fields.get("book.document_format", "") or "").strip().lower()
                document_format = "epub" if raw_format == "epub" else "pdf"
                self.upsert_book(key, document_format=document_format)
            if "book.last_page" in fields:
                try:
                    self.upsert_book(key, last_page=int(str(fields["book.last_page"])))
                except Exception:
                    pass
            if "book.last_location" in fields:
                self.upsert_book(key, last_location=str(fields.get("book.last_location", "") or ""))
            if "book.reading_position" in fields and isinstance(fields["book.reading_position"], dict):
                position_payload = fields["book.reading_position"]
                position_kwargs = {}
                raw_format = str(position_payload.get("document_format", "") or "").strip().lower()
                if raw_format in {"pdf", "epub"}:
                    position_kwargs["document_format"] = raw_format
                if "display_page" in position_payload:
                    try:
                        position_kwargs["last_page"] = int(position_payload.get("display_page") or 0)
                    except Exception:
                        pass
                if "location" in position_payload:
                    position_kwargs["last_location"] = str(position_payload.get("location", "") or "")
                if position_kwargs:
                    self.upsert_book(key, **position_kwargs)
            if "book.zoom_factor" in fields:
                try:
                    self.upsert_book(key, zoom_factor=float(str(fields["book.zoom_factor"])))
                except Exception:
                    pass
            if "book.structure_status" in fields:
                try:
                    status = StructureStatus(str(fields["book.structure_status"]))
                except ValueError:
                    status = StructureStatus.NONE
                self.upsert_book(key, structure_status=status)
            if "book.toc_page_range" in fields:
                self.save_toc_page_range(key, str(fields["book.toc_page_range"]))
            if "book.toc_expanded_state" in fields and isinstance(fields["book.toc_expanded_state"], list):
                items = []
                for entry in fields["book.toc_expanded_state"]:
                    if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                        continue
                    try:
                        items.append((str(entry[0]), int(entry[1])))
                    except Exception:
                        continue
                self.save_toc_expanded_state(key, items)
            if "book.bookmark_collections" in fields and isinstance(fields["book.bookmark_collections"], dict):
                self.save_bookmark_collections(key, fields["book.bookmark_collections"])
            if "book.bookmarks" in fields:
                self._bookmarks[key] = self._normalize_sync_bookmarks(fields["book.bookmarks"])
            if "book.related_book_ids" in fields:
                raw_related = fields["book.related_book_ids"]
                related_ids = raw_related if isinstance(raw_related, list) else []
                self.update_book_related_books(key, related_ids, save_immediately=False)
            if "book.selected_chat_model" in fields:
                self.save_book_selected_chat_model(
                    key,
                    str(fields.get("book.selected_chat_model", "") or ""),
                    save_immediately=False,
                )
            if "book.last_accessed" in fields:
                try:
                    book = self._books.get(key)
                    if book:
                        book.last_accessed = _coerce_float(fields["book.last_accessed"])
                except Exception:
                    pass
            if "book.open_count" in fields:
                try:
                    book = self._books.get(key)
                    if book:
                        stats = book.interaction_stats if isinstance(book.interaction_stats, dict) else {}
                        stats["open_count"] = _coerce_int(fields["book.open_count"])
                        book.interaction_stats = stats
                except Exception:
                    pass
            rag_kwargs = {}
            if "book.rag_index_status" in fields:
                rag_kwargs["rag_index_status"] = fields.get("book.rag_index_status")
            if "book.rag_indexed_at" in fields:
                rag_kwargs["rag_indexed_at"] = fields.get("book.rag_indexed_at")
            if "book.rag_embedding_model" in fields:
                rag_kwargs["rag_embedding_model"] = fields.get("book.rag_embedding_model")
            if "book.rag_index_version" in fields:
                rag_kwargs["rag_index_version"] = fields.get("book.rag_index_version")
            if "book.rag_cross_book_enabled" in fields:
                rag_kwargs["rag_cross_book_enabled"] = fields.get("book.rag_cross_book_enabled")
            if "book.rag_chunks_count" in fields:
                rag_kwargs["rag_chunks_count"] = fields.get("book.rag_chunks_count")
            if rag_kwargs:
                self.update_book_rag_state(key, save_immediately=False, **rag_kwargs)
        finally:
            self._suspend_sync_tracking = False

        if mark_merged:
            self.mark_sync_merged(key)
        self.save()

    def apply_remote_settings_fields(self, fields: Dict[str, object]):
        if not fields:
            return

        self._suspend_sync_tracking = True
        try:
            if "settings.ocr" in fields and isinstance(fields["settings.ocr"], dict):
                ocr_payload = fields["settings.ocr"]
                self._settings = OcrSettings(
                    mode=str(ocr_payload.get("mode", self._settings.mode)),
                    quality=str(ocr_payload.get("quality", self._settings.quality)),
                )

            if "settings.llm" in fields and isinstance(fields["settings.llm"], dict):
                self._apply_remote_llm_sync_payload(fields["settings.llm"])

            if "settings.style" in fields and isinstance(fields["settings.style"], dict):
                # 远端仅下发颜色字段时，自动切换为 custom，避免预设主题覆盖颜色更新。
                style_patch = dict(fields["settings.style"])
                has_color_patch = any(
                    key in style_patch
                    for key in ("primary_color", "secondary_color", "background_color", "text_color")
                )
                preset_raw = str(style_patch.get("theme_preset", "")).strip().lower()
                if has_color_patch and ("theme_preset" not in style_patch or not preset_raw):
                    style_patch["theme_preset"] = "custom"

                style_defaults = asdict(self._style_settings)
                style_defaults.update(style_patch)
                self._style_settings = StyleSettings(**style_defaults)

            if "settings.view" in fields and isinstance(fields["settings.view"], dict):
                style_defaults = asdict(self._style_settings)
                style_defaults.update(fields["settings.view"])
                self._style_settings = StyleSettings(**style_defaults)

            if "settings.general" in fields and isinstance(fields["settings.general"], dict):
                general_patch = dict(fields["settings.general"])
                general_patch.pop("auto_sync_enabled", None)
                style_defaults = asdict(self._style_settings)
                style_defaults.update(general_patch)
                self._style_settings = StyleSettings(**style_defaults)

            if "settings.shortcuts" in fields and isinstance(fields["settings.shortcuts"], dict):
                style_defaults = asdict(self._style_settings)
                style_defaults["shortcuts"] = dict(fields["settings.shortcuts"])
                self._style_settings = StyleSettings(**style_defaults)

            self.save()
        finally:
            self._suspend_sync_tracking = False

    def apply_remote_collections_fields(self, fields: Dict[str, object]):
        if not isinstance(fields, dict):
            return
        raw_items = fields.get("collections.items", [])
        if not isinstance(raw_items, list):
            return

        id_to_path: Dict[str, str] = {}
        for path, book in self._books.items():
            id_to_path[self._ensure_book_id(book)] = path

        parsed_collections: List[Collection] = []
        seen_ids: set[str] = set()
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            coll_id = str(item.get("id", "")).strip()
            if not coll_id or coll_id in seen_ids:
                continue
            seen_ids.add(coll_id)

            name = str(item.get("name", coll_id)).strip() or coll_id
            coll_type = str(item.get("type", "user_folder")).strip() or "user_folder"
            raw_book_ids = item.get("book_ids", [])
            book_paths: List[str] = []
            if isinstance(raw_book_ids, list):
                for raw_book_id in raw_book_ids:
                    book_id = str(raw_book_id).strip()
                    path = id_to_path.get(book_id)
                    if path:
                        if path not in book_paths:
                            book_paths.append(path)
                        continue

                    if book_id:
                        marker = self._missing_sync_marker(book_id)
                        if marker not in book_paths:
                            book_paths.append(marker)

            parsed_collections.append(
                Collection(
                    id=coll_id,
                    name=name,
                    type=coll_type,
                    book_paths=book_paths,
                )
            )

        if not parsed_collections:
            parsed_collections = [
                Collection(id="default", name="所有书籍", type="system_folder", book_paths=list(self._books.keys()))
            ]

        if not any(c.id == "default" for c in parsed_collections):
            parsed_collections.insert(
                0,
                Collection(id="default", name="所有书籍", type="system_folder", book_paths=list(self._books.keys())),
            )

        default_coll = next((c for c in parsed_collections if c.id == "default"), None)
        if default_coll is not None:
            for path in self._books.keys():
                if path not in default_coll.book_paths:
                    default_coll.book_paths.append(path)

        self._collections = parsed_collections
        self.save()

    def _ocr_diag(self, message: str):
        """兼容旧入口：统一转到 slicead.app.debug。"""
        debug.ocr(message)

    def upsert_book(
        self,
        filepath: str,
        last_page: Optional[int] = None,
        structure_status: Optional[StructureStatus] = None,
        zoom_factor: Optional[float] = None,
        document_format: Optional[str] = None,
        last_location: Optional[str] = None,
    ):
        """Update or insert book metadata."""
        clean_format = str(document_format or self.infer_document_format(filepath)).strip().lower()
        if clean_format not in {"pdf", "epub"}:
            clean_format = self.infer_document_format(filepath)
        resolved_key = self._resolve_book_key(filepath)
        book = self._books.get(resolved_key) if resolved_key else None
        created_new = False
        if not book:
            book = Book(filepath)
            book.document_format = clean_format
            self._ensure_book_id(book)
            # Set initials
            book.created_at = time.time()
            book.last_accessed = time.time()
            created_new = True
            
            # Keep the key as given for new books.
            self._books[filepath] = book
            self._book_id_map[filepath] = book.book_id
            # Add to default collection if new
            default_coll = self.get_collection_by_id("default")
            if default_coll and filepath not in default_coll.book_paths:
                default_coll.book_paths.append(filepath)
                self.register_collection_pending_change(save_immediately=False)
        elif resolved_key and resolved_key != filepath:
            self._book_id_map[resolved_key] = self._ensure_book_id(book)
        else:
            self._book_id_map[book.filepath] = self._ensure_book_id(book)

        if not str(getattr(book, "document_format", "") or "").strip():
            book.document_format = clean_format
        
        # [新增] 总是尝试更新文件指纹 (inode/size)，确保是最新的
        if os.path.exists(filepath):
            try:
                st = os.stat(filepath)
                book.file_inode = st.st_ino
                book.file_size = st.st_size
            except:
                pass
            sample_fingerprint = self._compute_sample_fingerprint(filepath)
            if sample_fingerprint:
                book.file_sample_fingerprint = sample_fingerprint

        if last_page is not None:
            book.last_page = last_page
        if structure_status is not None:
            book.structure_status = structure_status
        if zoom_factor is not None:
            try:
                book.zoom_factor = float(zoom_factor)
            except Exception:
                pass
        if document_format is not None:
            book.document_format = clean_format
        if last_location is not None:
            book.last_location = str(last_location or "")

        pending_fields: List[str] = []
        if last_page is not None:
            pending_fields.append("book.last_page")
        if structure_status is not None:
            pending_fields.append("book.structure_status")
        if zoom_factor is not None:
            pending_fields.append("book.zoom_factor")
        if document_format is not None:
            pending_fields.append("book.document_format")
        if last_location is not None:
            pending_fields.append("book.last_location")
        if any(field in pending_fields for field in ("book.last_page", "book.document_format", "book.last_location")):
            pending_fields.append("book.reading_position")
        if not resolved_key:
            pending_fields.append("book.created")
        if created_new:
            pending_fields.append("book.last_accessed")
        if pending_fields:
            self.register_book_pending_change(book.filepath, pending_fields, save_immediately=False)

        if created_new:
            self._try_bind_missing_book_sync_entry(book.filepath, save_immediately=False)
            
        self.save()

    def update_book_rag_state(
        self,
        filepath: str,
        *,
        rag_index_status: Optional[str] = None,
        rag_indexed_at: Optional[float] = None,
        rag_embedding_model: Optional[str] = None,
        rag_index_version: Optional[int] = None,
        rag_cross_book_enabled: Optional[bool] = None,
        rag_chunks_count: Optional[int] = None,
        save_immediately: bool = True,
    ) -> bool:
        key = self._resolve_book_key(filepath)
        if not key:
            return False

        book = self._books.get(key)
        if not book:
            return False

        pending_fields: List[str] = []
        if rag_index_status is not None:
            book.rag_index_status = str(rag_index_status or "none").strip() or "none"
            pending_fields.append("book.rag_index_status")
        if rag_indexed_at is not None:
            try:
                book.rag_indexed_at = float(rag_indexed_at)
            except Exception:
                book.rag_indexed_at = 0.0
            pending_fields.append("book.rag_indexed_at")
        if rag_embedding_model is not None:
            book.rag_embedding_model = str(rag_embedding_model or "").strip()
            pending_fields.append("book.rag_embedding_model")
        if rag_index_version is not None:
            try:
                book.rag_index_version = int(rag_index_version)
            except Exception:
                book.rag_index_version = 0
            pending_fields.append("book.rag_index_version")
        if rag_cross_book_enabled is not None:
            book.rag_cross_book_enabled = bool(rag_cross_book_enabled)
            pending_fields.append("book.rag_cross_book_enabled")
        if rag_chunks_count is not None:
            try:
                book.rag_chunks_count = max(0, int(rag_chunks_count))
            except Exception:
                book.rag_chunks_count = 0
            pending_fields.append("book.rag_chunks_count")

        if pending_fields:
            self.register_book_pending_change(key, pending_fields, save_immediately=False)
        if save_immediately:
            self.save()
        return True

    def save_book_selected_chat_model(
        self,
        book_ref: str,
        selected_chat_model: str,
        *,
        save_immediately: bool = True,
    ) -> bool:
        key = self._resolve_book_ref(book_ref)
        if not key:
            return False

        book = self._books.get(key)
        if not book:
            return False

        clean_model = str(selected_chat_model or "").strip()
        if str(getattr(book, "selected_chat_model", "") or "") == clean_model:
            return True

        book.selected_chat_model = clean_model
        self.register_book_pending_change(key, ["book.selected_chat_model"], save_immediately=False)
        if save_immediately:
            self.save()
        return True

    def update_book_related_books(
        self,
        filepath: str,
        related_book_ids: List[str],
        *,
        save_immediately: bool = True,
    ) -> bool:
        key = self._resolve_book_key(filepath)
        if not key:
            return False

        book = self._books.get(key)
        if not book:
            return False

        normalized_ids = self._normalize_related_book_ids(related_book_ids, current_book_id=book.book_id)
        if list(getattr(book, "related_book_ids", [])) == normalized_ids:
            if save_immediately:
                self.save()
            return True

        book.related_book_ids = normalized_ids
        self.register_book_pending_change(key, ["book.related_book_ids"], save_immediately=False)
        if save_immediately:
            self.save()
        return True

    def mark_book_accessed(self, filepath: str):
        """更新最后访问时间并增加打开次数统计"""
        key = self._resolve_book_key(filepath)
        if not key:
            return
        book = self._books.get(key) if key else None
        if book:
            book.last_accessed = time.time()
            # 统计数据迭代
            stats = book.interaction_stats
            stats["open_count"] = stats.get("open_count", 0) + 1
            self.register_book_pending_change(key, ["book.last_accessed", "book.open_count"], save_immediately=False)
            self.save()

    def remove_book(self, filepath: str):
        key = self._resolve_book_key(filepath) or filepath
        book = self._books.get(key)
        book_id = self._ensure_book_id(book) if book else None
        if key in self._books:
            del self._books[key]
        self._book_id_map.pop(key, None)
        if key in self._bookmarks:
            del self._bookmarks[key]
        if book_id and book_id in self._sync_states:
            del self._sync_states[book_id]
        if key in self._sync_states:
            del self._sync_states[key]
        
        for c in self._collections:
            # Remove by normalized match to be robust on Windows
            target_norm = self._norm_path_key(filepath)
            indices_to_remove = []
            for i, p in enumerate(c.book_paths):
                if self._norm_path_key(p) == target_norm:
                    indices_to_remove.append(i)
            for i in sorted(indices_to_remove, reverse=True):
                del c.book_paths[i]
        if book_id:
            for related_path, related_book in self._books.items():
                related_ids = self._normalize_related_book_ids(
                    getattr(related_book, "related_book_ids", []),
                    current_book_id=str(getattr(related_book, "book_id", "") or ""),
                )
                if book_id not in related_ids:
                    continue
                related_book.related_book_ids = [candidate for candidate in related_ids if candidate != book_id]
                self.register_book_pending_change(related_path, ["book.related_book_ids"], save_immediately=False)
        self.register_collection_pending_change(save_immediately=False)
        self.save()

    def update_book_path(self, old_path: str, new_path: str, merge_strategy: str = "keep_best"):
        """
        Move book data from old_path to new_path.
        merge_strategy: "overwrite" (force source), "keep_target" (discard source if target exists), "keep_best" (merge stats)
        """
        self._ocr_diag(
            f"update_book_path called old='{old_path}' new='{new_path}' merge='{merge_strategy}'"
        )

        source_key = self._resolve_book_key(old_path)
        if not source_key:
            self._ocr_diag("update_book_path: source_key NOT FOUND (no-op)")
            return

        # Treat different-string-but-same-path target as an existing target.
        target_key = self._resolve_book_key(new_path)
        self._ocr_diag(
            f"resolved source_key='{source_key}' target_key='{target_key}' books={len(self._books)}"
        )

        source_book = self._books[source_key]
        
        # 1. Handle Target Existence (Merge/Collision)
        if target_key and target_key != source_key:
            target_book = self._books[target_key]
            
            if merge_strategy == "keep_target":
                # 直接丢弃旧数据的 ghost entry
                self.remove_book(source_key)
                return
                
            elif merge_strategy == "keep_best":
                # 智能合并：保留进度更远的
                if source_book.last_page > target_book.last_page:
                    # Source is better, overwrite target data with source
                    target_book.last_page = source_book.last_page
                    target_book.zoom_factor = source_book.zoom_factor
                    # Merge other important fields if needed
                    if source_book.structure_status != "none":
                         target_book.structure_status = source_book.structure_status
                    # Keep target's filepath obviously
                else:
                    # Target is better, just ignore source
                    pass
                
                # 合并统计数据（保留未出现的键）
                target_stats = target_book.interaction_stats if isinstance(target_book.interaction_stats, dict) else {}
                source_stats = source_book.interaction_stats if isinstance(source_book.interaction_stats, dict) else {}
                for k, v in source_stats.items():
                    if k not in target_stats:
                        target_stats[k] = v
                target_stats["open_count"] = target_stats.get("open_count", 0) + source_stats.get("open_count", 0)
                target_book.interaction_stats = target_stats
                
                # 最后移除旧引用
                self.remove_book(source_key)
                # 确保保存更新后的 target
                self.save()
                return

        # 2. Standard Move (No Collision or Force Overwrite)
        # Move metadata
        book = self._books.pop(source_key)
        book.filepath = new_path
        book.document_format = self.infer_document_format(new_path)
        
        # Update physical stats
        if os.path.exists(new_path):
            try:
                st = os.stat(new_path)
                book.file_inode = st.st_ino
                book.file_size = st.st_size
            except: pass

        # Keep the new path as dict key.
        self._books[new_path] = book
        self._book_id_map.pop(source_key, None)
        self._book_id_map[new_path] = self._ensure_book_id(book)

        # Sync state key is book_id, path migration should not move state keys.
        self.register_book_pending_change(new_path, ["book.path"], save_immediately=False)
        
        # Move bookmarks (Merge if exists?)
        if source_key in self._bookmarks:
            old_bms = self._bookmarks.pop(source_key)
            if new_path in self._bookmarks:
                # Merge bookmarks avoid duplicates
                existing_pages = {b.page for b in self._bookmarks[new_path]}
                for bm in old_bms:
                    if bm.page not in existing_pages:
                        self._bookmarks[new_path].append(bm)
                self._bookmarks[new_path].sort(key=lambda x: x.page)
            else:
                self._bookmarks[new_path] = old_bms

        # Update collections
        # Remove any old-path variants (case / slashes) to avoid stale entries.
        old_variants = {old_path, source_key, getattr(source_book, "filepath", old_path)}
        norm_old_variants = {self._norm_path_key(p) for p in old_variants if p}
            
        for c in self._collections:
            # Robust removal: check for exact match OR normalized match
            indices_to_remove = []
            for i, path in enumerate(c.book_paths):
                norm_p = self._norm_path_key(path)
                if norm_p in norm_old_variants:
                    indices_to_remove.append(i)
            
            # Remove from end to start to maintain indices stability
            for i in sorted(indices_to_remove, reverse=True):
                del c.book_paths[i]
            
            # If we removed anything, add the new path
            if len(indices_to_remove) > 0:
                # Add new if not already present
                if new_path not in c.book_paths:
                    c.book_paths.append(new_path)
        self.register_collection_pending_change(save_immediately=False)
        self.save()

    # --- Custom Agents ---
    def get_book_agents(self) -> List[BookAgent]:
        return self._book_agents

    def get_book_agent_by_id(self, agent_id: str) -> Optional[BookAgent]:
        for a in self._book_agents:
            if a.id == agent_id:
                return a
        return None

    def upsert_book_agent(self, agent_id: str, name: str, book_ids: List[str]):
        agent = self.get_book_agent_by_id(agent_id)
        if agent:
            agent.name = name
            agent.book_ids = book_ids
        else:
            self._book_agents.append(BookAgent(id=agent_id, name=name, book_ids=book_ids))
        self.save()

    def delete_book_agent(self, agent_id: str) -> bool:
        initial_len = len(self._book_agents)
        self._book_agents = [a for a in self._book_agents if a.id != agent_id]
        if len(self._book_agents) < initial_len:
            self.save()
            return True
        return False

    def get_collections(self) -> List[Collection]:
        return self._collections

    def get_collection_by_id(self, cid: str) -> Optional[Collection]:
        for c in self._collections:
            if c.id == cid:
                return c
        return None

    def rename_collection(self, cid: str, new_name: str) -> bool:
        """重命名收纳集"""
        target = self.get_collection_by_id(cid)
        if not target or target.type == "system_folder":
            return False
        
        # 检查重名 (除自己之外)
        for c in self._collections:
            if c.name == new_name and c.id != cid:
                return False
                
        target.name = new_name
        self.register_collection_pending_change(save_immediately=False)
        self.save()
        return True

    def create_collection(self, name: str) -> bool:
        # Check duplicate names (User friendly)
        for c in self._collections:
            if c.name == name: return False
            
        import uuid
        new_id = str(uuid.uuid4())
        
        coll = Collection(id=new_id, name=name, type="user_folder", book_paths=[])
        self._collections.append(coll)
        self.register_collection_pending_change(save_immediately=False)
        self.save()
        return True

    def delete_collection(self, cid: str) -> bool:
        target = None
        for i, c in enumerate(self._collections):
            if c.id == cid:
                # System check
                if c.type == "system_folder": return False
                target = i
                break
        
        if target is not None:
             del self._collections[target]
             self.register_collection_pending_change(save_immediately=False)
             self.save()
             return True
        return False
    
    def move_book_to_collection(self, filepath: str, cid: str):
        coll = self.get_collection_by_id(cid)
        if coll and filepath not in coll.book_paths:
            coll.book_paths.append(filepath)
            self.register_collection_pending_change(save_immediately=False)
            self.save()

    def remove_book_from_collection(self, filepath: str, cid: str) -> bool:
        coll = self.get_collection_by_id(cid)
        if not coll:
            return False
        original_len = len(coll.book_paths)
        coll.book_paths = [p for p in coll.book_paths if p != filepath]
        if len(coll.book_paths) == original_len:
            return False
        self.register_collection_pending_change(save_immediately=False)
        self.save()
        return True

    def _sort_bookmarks(self, filepath: str) -> List[Bookmark]:
        if filepath not in self._bookmarks:
            return []
        self._bookmarks[filepath].sort(key=lambda b: (0 if getattr(b, "pinned", False) else 1, b.page))
        return self._bookmarks[filepath]

    def get_bookmarks(self, filepath: str) -> List[Bookmark]:
        return self._sort_bookmarks(filepath)

    def add_bookmark(self, filepath: str, page: int, title: str):
        if filepath not in self._bookmarks:
            self._bookmarks[filepath] = []
        
        bms = self._bookmarks[filepath]
        if not any(b.page == page for b in bms):
            bms.append(Bookmark(page=page, title=title))
            self._sort_bookmarks(filepath)
            self.register_book_pending_change(filepath, ["book.bookmarks"], save_immediately=False)
            self.save()

    def remove_bookmark(self, filepath: str, page: int):
        if filepath in self._bookmarks:
            self._bookmarks[filepath] = [b for b in self._bookmarks[filepath] if b.page != page]
            self.register_book_pending_change(filepath, ["book.bookmarks"], save_immediately=False)
            self.save()

    def rename_bookmark(self, filepath: str, page: int, new_title: str):
        if filepath not in self._bookmarks:
            return
        for bm in self._bookmarks[filepath]:
            if bm.page == page:
                bm.title = new_title
                break
        self.register_book_pending_change(filepath, ["book.bookmarks"], save_immediately=False)
        self.save()

    def pin_bookmark(self, filepath: str, page: int):
        if filepath not in self._bookmarks:
            return
        for bm in self._bookmarks[filepath]:
            if bm.page == page:
                bm.pinned = True
                break
        self._sort_bookmarks(filepath)
        self.register_book_pending_change(filepath, ["book.bookmarks"], save_immediately=False)
        self.save()

    def unpin_bookmark(self, filepath: str, page: int):
        if filepath not in self._bookmarks:
            return
        for bm in self._bookmarks[filepath]:
            if bm.page == page:
                bm.pinned = False
                break
        self._sort_bookmarks(filepath)
        self.register_book_pending_change(filepath, ["book.bookmarks"], save_immediately=False)
        self.save()

    def replace_bookmarks(self, filepath: str, bookmarks: List[Bookmark], save_immediately: bool = True):
        key = self._resolve_book_key(filepath)
        if not key:
            self.upsert_book(filepath)
            key = self._resolve_book_key(filepath) or filepath

        normalized: List[Bookmark] = []
        seen_pages: set[int] = set()
        for entry in bookmarks or []:
            if not isinstance(entry, Bookmark):
                continue
            try:
                page = int(entry.page)
            except Exception:
                continue
            if page <= 0 or page in seen_pages:
                continue
            seen_pages.add(page)
            title = str(entry.title).strip() or f"第 {page} 页"
            normalized.append(Bookmark(page=page, title=title, pinned=bool(entry.pinned)))

        self._bookmarks[key] = normalized
        self._sort_bookmarks(key)
        self.register_book_pending_change(key, ["book.bookmarks"], save_immediately=False)
        if save_immediately:
            self.save()
