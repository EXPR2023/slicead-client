"""08: 记忆系统 — 类型体系 + 长期记忆存储 + 记忆注入。

四类型封闭分类法：user / feedback / project / reference。
文件系统即数据库，每条记忆一个文件，frontmatter 规范。
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class MemoryType(str, Enum):
    """记忆类型 — 四类型封闭分类法。"""
    USER = "user"           # 用户角色、目标、知识水平
    FEEDBACK = "feedback"   # 对 Agent 行为的纠正和肯定
    PROJECT = "project"     # 项目进展、决策、截止日期
    REFERENCE = "reference" # 外部系统资源指针


@dataclass
class MemoryEntry:
    """单条记忆。"""
    name: str                       # 短横线分隔的 slug
    memory_type: MemoryType
    description: str                # 一行摘要
    content: str                    # 记忆正文
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    # 截断限制
    MAX_LINES = 200
    MAX_CHARS = 25_000

    def to_frontmatter_md(self) -> str:
        """序列化为 frontmatter + markdown 格式。"""
        lines = [
            "---",
            f"name: {self.name}",
            f"description: {self.description}",
            "metadata:",
            f"  type: {self.memory_type.value}",
        ]
        for k, v in self.metadata.items():
            if isinstance(v, str):
                lines.append(f"  {k}: {v}")
        lines.append("---")
        lines.append("")
        lines.append(self._truncate_content())
        return "\n".join(lines)

    @classmethod
    def from_frontmatter_md(cls, text: str) -> MemoryEntry | None:
        """从 frontmatter + markdown 解析。"""
        if not text or not text.strip():
            return None
        match = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)", text, re.DOTALL)
        if not match:
            return None
        fm_block = match.group(1)
        body = match.group(2).strip()

        name = ""
        description = ""
        mem_type = MemoryType.PROJECT
        metadata: dict[str, Any] = {}

        for line in fm_block.split("\n"):
            line = line.strip()
            if line.startswith("name:"):
                name = line[5:].strip()
            elif line.startswith("description:"):
                description = line[12:].strip()
            elif line.startswith("type:"):
                try:
                    mem_type = MemoryType(line[5:].strip())
                except ValueError:
                    pass
            elif line.startswith("  ") and ":" in line:
                k, _, v = line.strip().partition(":")
                if k and v:
                    metadata[k.strip()] = v.strip()

        if not name:
            return None
        return cls(
            name=name,
            memory_type=mem_type,
            description=description,
            content=body,
            metadata=metadata,
        )

    def _truncate_content(self) -> str:
        lines = self.content.split("\n")
        if len(lines) > self.MAX_LINES:
            lines = lines[:self.MAX_LINES]
            lines.append("... (truncated)")
        result = "\n".join(lines)
        if len(result) > self.MAX_CHARS:
            result = result[:self.MAX_CHARS] + "\n... (truncated)"
        return result


class MemoryStore:
    """长期记忆存储。文件系统即数据库。"""

    def __init__(self, base_dir: str | Path) -> None:
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._index: dict[str, MemoryEntry] = {}
        self._load_all()

    def _load_all(self) -> None:
        """加载所有记忆文件。"""
        for f in self.base_dir.glob("*.md"):
            try:
                text = f.read_text(encoding="utf-8")
                entry = MemoryEntry.from_frontmatter_md(text)
                if entry:
                    self._index[entry.name] = entry
            except Exception:
                continue

    def save(self, entry: MemoryEntry) -> None:
        """保存一条记忆。"""
        entry.updated_at = time.time()
        filepath = self.base_dir / f"{entry.name}.md"
        filepath.write_text(entry.to_frontmatter_md(), encoding="utf-8")
        self._index[entry.name] = entry

    def get(self, name: str) -> MemoryEntry | None:
        return self._index.get(name)

    def delete(self, name: str) -> bool:
        filepath = self.base_dir / f"{name}.md"
        if filepath.exists():
            filepath.unlink()
            self._index.pop(name, None)
            return True
        return False

    def list_all(self) -> list[MemoryEntry]:
        entries = list(self._index.values())
        entries.sort(key=lambda e: e.updated_at, reverse=True)
        return entries

    def list_by_type(self, memory_type: MemoryType) -> list[MemoryEntry]:
        return [e for e in self.list_all() if e.memory_type == memory_type]

    def search(self, query: str, limit: int = 5) -> list[MemoryEntry]:
        """简单的关键词搜索（frontmatter description + content）。"""
        query_lower = query.lower()
        scored: list[tuple[float, MemoryEntry]] = []
        for entry in self._index.values():
            score = 0.0
            if query_lower in entry.description.lower():
                score += 2.0
            if query_lower in entry.content.lower():
                score += 1.0
            if score > 0:
                scored.append((score, entry))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [e for _, e in scored[:limit]]

    def build_index_content(self) -> str:
        """构建 MEMORY.md 索引内容。"""
        lines = ["# Memory Index", ""]
        for entry in self.list_all():
            lines.append(f"- [{entry.name}]({entry.name}.md) — {entry.description}")
        return "\n".join(lines)

    def save_index(self) -> None:
        """保存 MEMORY.md 索引文件。"""
        index_path = self.base_dir / "MEMORY.md"
        index_path.write_text(self.build_index_content(), encoding="utf-8")

    def search_semantic(self, query: str, limit: int = 5, vector_service=None) -> list[MemoryEntry]:
        """08.2: 语义向量检索。如果 vector_service 可用则用 embedding 相似度，否则降级为关键词搜索。"""
        if vector_service is None:
            return self.search(query, limit=limit)
        try:
            # 用 vector_service 对 query 做 embedding
            query_vec = vector_service.embed_texts([query])
            if not query_vec or not query_vec[0]:
                return self.search(query, limit=limit)
            # 对所有记忆的 description+content 做 embedding 并计算相似度
            entries = self.list_all()
            if not entries:
                return []
            texts = [f"{e.description} {e.content[:500]}" for e in entries]
            entry_vecs = vector_service.embed_texts(texts)
            if not entry_vecs:
                return self.search(query, limit=limit)
            # 余弦相似度
            scored = []
            q = query_vec[0]
            for i, entry in enumerate(entries):
                if i < len(entry_vecs) and entry_vecs[i]:
                    sim = self._cosine_similarity(q, entry_vecs[i])
                    scored.append((sim, entry))
            scored.sort(key=lambda x: x[0], reverse=True)
            return [e for _, e in scored[:limit]]
        except Exception:
            return self.search(query, limit=limit)

    @staticmethod
    def _cosine_similarity(a: list[float], b: list[float]) -> float:
        """计算余弦相似度。"""
        if len(a) != len(b) or not a:
            return 0.0
        dot = sum(x * y for x, y in zip(a, b))
        norm_a = sum(x * x for x in a) ** 0.5
        norm_b = sum(x * x for x in b) ** 0.5
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return dot / (norm_a * norm_b)

    def inject_into_prompt(self, query: str = "", limit: int = 5, vector_service=None) -> str:
        """08.4: 将记忆注入 system prompt。支持语义向量检索。"""
        if query:
            entries = self.search_semantic(query, limit=limit, vector_service=vector_service)
        else:
            entries = self.list_all()[:limit]
        if not entries:
            return ""
        parts = ["[记忆系统]"]
        for entry in entries:
            parts.append(f"- [{entry.memory_type.value}] {entry.description}")
            if entry.content:
                preview = entry.content[:200]
                if len(entry.content) > 200:
                    preview += "..."
                parts.append(f"  {preview}")
        return "\n".join(parts)

    @property
    def count(self) -> int:
        return len(self._index)
