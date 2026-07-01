"""04.3: JSONL 追加写入会话持久化。

崩溃安全：追加写入，崩溃最多丢最后一行。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


class JsonlSessionWriter:
    """JSONL 追加写入器。"""

    def __init__(self, session_dir: str | Path) -> None:
        self.session_dir = Path(session_dir)
        self.session_dir.mkdir(parents=True, exist_ok=True)

    def append_line(self, session_id: str, data: dict[str, Any]) -> None:
        """追加一行 JSON 数据。"""
        filepath = self.session_dir / f"{session_id}.jsonl"
        line = json.dumps(data, ensure_ascii=False, default=str) + "\n"
        with open(filepath, "a", encoding="utf-8") as f:
            f.write(line)

    def load_transcript(self, session_id: str) -> list[dict[str, Any]]:
        """加载完整会话记录，跳过不完整行。"""
        filepath = self.session_dir / f"{session_id}.jsonl"
        if not filepath.exists():
            return []
        results: list[dict[str, Any]] = []
        try:
            content = filepath.read_text(encoding="utf-8")
            for line in content.split("\n"):
                line = line.strip()
                if not line:
                    continue
                try:
                    results.append(json.loads(line))
                except json.JSONDecodeError:
                    continue  # 跳过不完整行（崩溃导致的截断）
        except Exception:
            return []
        return results

    def session_exists(self, session_id: str) -> bool:
        """检查会话文件是否存在。"""
        filepath = self.session_dir / f"{session_id}.jsonl"
        return filepath.exists() and filepath.stat().st_size > 0

    def list_sessions(self) -> list[str]:
        """列出所有 session_id。"""
        result: list[str] = []
        for f in self.session_dir.glob("*.jsonl"):
            if f.stat().st_size > 0:
                result.append(f.stem)
        return result

    def delete_session(self, session_id: str) -> bool:
        """删除会话文件。"""
        filepath = self.session_dir / f"{session_id}.jsonl"
        if filepath.exists():
            filepath.unlink()
            return True
        return False

    def get_session_title(self, session_id: str) -> str:
        """从 transcript 中提取会话标题（第一条用户消息的前 60 字符）。"""
        transcript = self.load_transcript(session_id)
        for entry in transcript:
            if isinstance(entry, dict) and entry.get("role") == "user":
                content = str(entry.get("content", "") or "").strip()
                if content:
                    import re
                    clean = re.sub(r'[#*`\[\]()!]', '', content).strip()
                    if len(clean) > 60:
                        return clean[:60] + "..."
                    return clean
        return "未命名会话"
