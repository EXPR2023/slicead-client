"""04.1: 会话生命周期管理。

定义 SessionLifecycleState 枚举、SessionInfo 数据类、SessionManager 管理器。
会话与 UI 解耦，支持挂起/恢复/归档。
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class SessionLifecycleState(str, Enum):
    """会话生命周期状态。"""
    CREATED = "created"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    ARCHIVED = "archived"


@dataclass
class SessionInfo:
    """会话元信息。"""
    session_id: str
    book_key: str                   # book:{id} 或 path:{normalized}
    filepath: str | None = None
    state: SessionLifecycleState = SessionLifecycleState.CREATED
    title: str = ""
    created_at: float = field(default_factory=time.time)
    last_active_at: float = 0.0
    message_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    def touch(self) -> None:
        self.last_active_at = time.time()

    @property
    def is_active(self) -> bool:
        return self.state == SessionLifecycleState.ACTIVE

    @property
    def is_suspended(self) -> bool:
        return self.state == SessionLifecycleState.SUSPENDED


class SessionManager:
    """会话生命周期管理器。

    管理所有会话的创建、激活、挂起、归档。
    与 UI 解耦，可独立于 LlmExplainDialog 使用。
    支持 JSON 文件持久化，重启后可恢复会话状态。
    """

    def __init__(self, persist_path: str | None = None) -> None:
        self._sessions: dict[str, SessionInfo] = {}
        self._book_to_session: dict[str, str] = {}   # book_key → session_id
        self._active_session_id: str | None = None
        self._lock = threading.Lock()
        self._persist_path: str | None = persist_path
        if self._persist_path:
            self._load_from_file()

    def create_session(self, filepath: str | None, book_key: str) -> SessionInfo:
        """创建新会话。"""
        session_id = str(uuid.uuid4())
        now = time.time()
        info = SessionInfo(
            session_id=session_id,
            book_key=book_key,
            filepath=filepath,
            state=SessionLifecycleState.CREATED,
            created_at=now,
            last_active_at=now,
        )
        with self._lock:
            self._sessions[session_id] = info
            self._book_to_session[book_key] = session_id
        self._save_to_file()
        return info

    def activate_session(self, session_id: str) -> SessionInfo | None:
        """激活会话（挂起当前活跃会话）。"""
        with self._lock:
            # 挂起当前活跃会话
            if self._active_session_id and self._active_session_id != session_id:
                current = self._sessions.get(self._active_session_id)
                if current and current.state == SessionLifecycleState.ACTIVE:
                    current.state = SessionLifecycleState.SUSPENDED

            info = self._sessions.get(session_id)
            if info:
                info.state = SessionLifecycleState.ACTIVE
                info.touch()
                self._active_session_id = session_id
        self._save_to_file()
        return info

    def suspend_session(self, session_id: str) -> bool:
        """挂起会话。"""
        changed = False
        with self._lock:
            info = self._sessions.get(session_id)
            if info and info.state == SessionLifecycleState.ACTIVE:
                info.state = SessionLifecycleState.SUSPENDED
                if self._active_session_id == session_id:
                    self._active_session_id = None
                changed = True
        if changed:
            self._save_to_file()
        return changed

    def archive_session(self, session_id: str) -> bool:
        """归档会话。"""
        changed = False
        with self._lock:
            info = self._sessions.get(session_id)
            if info:
                info.state = SessionLifecycleState.ARCHIVED
                if self._active_session_id == session_id:
                    self._active_session_id = None
                changed = True
        if changed:
            self._save_to_file()
        return changed

    def get_active_session(self) -> SessionInfo | None:
        """获取当前活跃会话。"""
        with self._lock:
            if self._active_session_id:
                return self._sessions.get(self._active_session_id)
            return None

    def find_session_by_book(self, book_key: str) -> SessionInfo | None:
        """按书籍查找会话。"""
        with self._lock:
            session_id = self._book_to_session.get(book_key)
            if session_id:
                return self._sessions.get(session_id)
            return None

    def get_session(self, session_id: str) -> SessionInfo | None:
        """按 ID 获取会话。"""
        with self._lock:
            return self._sessions.get(session_id)

    def update_message_count(self, session_id: str, count: int) -> None:
        """更新会话消息计数。"""
        with self._lock:
            info = self._sessions.get(session_id)
            if info:
                info.message_count = count
                info.touch()
        self._save_to_file()

    def update_title(self, session_id: str, title: str) -> None:
        """更新会话标题。"""
        with self._lock:
            info = self._sessions.get(session_id)
            if info:
                info.title = title
        self._save_to_file()

    def list_sessions(self, *, state: SessionLifecycleState | None = None) -> list[SessionInfo]:
        """列出所有会话（可按状态过滤）。"""
        with self._lock:
            sessions = list(self._sessions.values())
        if state:
            sessions = [s for s in sessions if s.state == state]
        sessions.sort(key=lambda s: s.last_active_at, reverse=True)
        return sessions

    def list_active_sessions(self) -> list[SessionInfo]:
        """列出所有活跃会话。"""
        return self.list_sessions(state=SessionLifecycleState.ACTIVE)

    def list_suspended_sessions(self) -> list[SessionInfo]:
        """列出所有挂起会话。"""
        return self.list_sessions(state=SessionLifecycleState.SUSPENDED)

    def graceful_shutdown(self) -> list[str]:
        """优雅关闭：挂起所有活跃会话。返回被挂起的 session_id 列表。"""
        suspended: list[str] = []
        with self._lock:
            for sid, info in self._sessions.items():
                if info.state == SessionLifecycleState.ACTIVE:
                    info.state = SessionLifecycleState.SUSPENDED
                    suspended.append(sid)
            self._active_session_id = None
        if suspended:
            self._save_to_file()
        return suspended

    def remove_session(self, session_id: str) -> bool:
        """移除会话。"""
        removed = False
        with self._lock:
            info = self._sessions.pop(session_id, None)
            if info:
                self._book_to_session.pop(info.book_key, None)
                if self._active_session_id == session_id:
                    self._active_session_id = None
                removed = True
        if removed:
            self._save_to_file()
        return removed

    @property
    def active_session_id(self) -> str | None:
        return self._active_session_id

    @property
    def session_count(self) -> int:
        return len(self._sessions)

    # --- 持久化 ---

    def _save_to_file(self) -> None:
        """将当前会话状态序列化到 JSON 文件。"""
        if not self._persist_path:
            return
        try:
            os.makedirs(os.path.dirname(self._persist_path) or ".", exist_ok=True)
            payload = {
                "active_session_id": self._active_session_id,
                "sessions": {},
            }
            for sid, info in self._sessions.items():
                payload["sessions"][sid] = {
                    "session_id": info.session_id,
                    "book_key": info.book_key,
                    "filepath": info.filepath,
                    "state": info.state.value,
                    "title": info.title,
                    "created_at": info.created_at,
                    "last_active_at": info.last_active_at,
                    "message_count": info.message_count,
                    "metadata": info.metadata,
                }
            tmp_path = f"{self._persist_path}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self._persist_path)
        except Exception:
            pass

    def _load_from_file(self) -> None:
        """从 JSON 文件恢复会话状态。"""
        if not self._persist_path or not os.path.exists(self._persist_path):
            return
        try:
            with open(self._persist_path, "r", encoding="utf-8") as f:
                payload = json.load(f)
        except Exception:
            return
        if not isinstance(payload, dict):
            return

        raw_sessions = payload.get("sessions", {})
        if isinstance(raw_sessions, dict):
            for sid, data in raw_sessions.items():
                if not isinstance(data, dict):
                    continue
                try:
                    state = SessionLifecycleState(str(data.get("state", "created") or "created"))
                except ValueError:
                    state = SessionLifecycleState.CREATED
                info = SessionInfo(
                    session_id=str(data.get("session_id", sid) or sid),
                    book_key=str(data.get("book_key", "") or ""),
                    filepath=data.get("filepath"),
                    state=state,
                    title=str(data.get("title", "") or ""),
                    created_at=float(data.get("created_at", 0.0) or 0.0),
                    last_active_at=float(data.get("last_active_at", 0.0) or 0.0),
                    message_count=int(data.get("message_count", 0) or 0),
                    metadata=dict(data.get("metadata", {})) if isinstance(data.get("metadata"), dict) else {},
                )
                self._sessions[info.session_id] = info
                if info.book_key:
                    self._book_to_session[info.book_key] = info.session_id

        raw_active = payload.get("active_session_id")
        if raw_active and str(raw_active) in self._sessions:
            self._active_session_id = str(raw_active)
