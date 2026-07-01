import os
import shutil
import importlib
import json
import math
import re
import sqlite3
import struct
from typing import Any


class ChromaVectorStoreError(RuntimeError):
    pass


class ChromaVectorStoreAdapter:
    COLLECTION_NAME = "book_chunks"

    def __init__(self, base_dir: str, profile_id: str):
        self.base_dir = str(base_dir or "").strip()
        self.profile_id = self._sanitize_component(profile_id or "__guest__")
        if not self.base_dir:
            raise ChromaVectorStoreError("向量目录未配置")

    def _sanitize_component(self, value: str) -> str:
        cleaned = []
        for ch in str(value or ""):
            if ch in {'<', '>', ':', '"', '/', '\\', '|', '?', '*'}:
                cleaned.append("_")
            else:
                cleaned.append(ch)
        result = "".join(cleaned).strip().strip(".")
        return result or "_"

    def get_profile_root_dir(self) -> str:
        return os.path.join(self.base_dir, self.profile_id)

    def get_book_dir(self, book_id: str) -> str:
        safe_book = self._sanitize_component(book_id)
        return os.path.join(self.get_profile_root_dir(), safe_book)

    @staticmethod
    def _disable_chroma_telemetry_env():
        os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
        os.environ.setdefault("CHROMA_ANONYMIZED_TELEMETRY", "False")

    @classmethod
    def _chroma_settings(cls):
        cls._disable_chroma_telemetry_env()
        try:
            config_module = importlib.import_module("chromadb.config")
            settings_cls = getattr(config_module, "Settings")
            return settings_cls(anonymized_telemetry=False)
        except Exception:
            return None

    @classmethod
    def _persistent_client(cls, chromadb, path: str):
        cls._disable_chroma_telemetry_env()
        settings = cls._chroma_settings()
        if settings is not None:
            try:
                return chromadb.PersistentClient(path=path, settings=settings)
            except TypeError:
                pass
        return chromadb.PersistentClient(path=path)

    @classmethod
    def inspect_book_dir(cls, book_dir: str) -> dict[str, Any]:
        clean_dir = os.path.normpath(str(book_dir or "").strip())
        if not clean_dir or (not os.path.isdir(clean_dir)):
            raise ChromaVectorStoreError("vector directory does not exist")

        try:
            chromadb = importlib.import_module("chromadb")
        except Exception as exc:
            return cls._inspect_book_dir_sqlite(clean_dir, unavailable_reason=str(exc))

        try:
            client = cls._persistent_client(chromadb, clean_dir)
            collection = client.get_collection(cls.COLLECTION_NAME, embedding_function=None)
            count = int(collection.count())
            sample = collection.get(limit=1, include=["metadatas"])
        except Exception as exc:
            try:
                return cls._inspect_book_dir_sqlite(clean_dir, unavailable_reason=str(exc))
            except ChromaVectorStoreError:
                raise ChromaVectorStoreError(f"invalid vector directory: {exc}")

        if count <= 0:
            raise ChromaVectorStoreError("empty vector directory")

        metadatas = sample.get("metadatas") if isinstance(sample, dict) else []
        metadata = metadatas[0] if isinstance(metadatas, list) and metadatas else {}
        if not isinstance(metadata, dict):
            metadata = {}

        source_filepath = str(metadata.get("filepath", "") or "").strip()
        filename = os.path.basename(source_filepath).strip() if source_filepath else ""
        book_id = str(metadata.get("book_id", "") or "").strip() or os.path.basename(clean_dir)
        return {
            "source_dir": clean_dir,
            "book_id": book_id,
            "filepath": source_filepath,
            "filename": filename,
            "embedding_model": str(metadata.get("embedding_model", "") or "").strip(),
            "index_version": int(metadata.get("index_version", 0) or 0),
            "indexed_at": float(metadata.get("indexed_at", 0.0) or 0.0),
            "chunks_count": count,
        }

    @classmethod
    def _sqlite_path(cls, book_dir: str) -> str:
        return os.path.join(os.path.normpath(str(book_dir or "").strip()), "chroma.sqlite3")

    @classmethod
    def _connect_sqlite(cls, book_dir: str):
        sqlite_path = cls._sqlite_path(book_dir)
        if not os.path.isfile(sqlite_path):
            raise ChromaVectorStoreError("missing chroma.sqlite3")
        try:
            con = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            return con
        except Exception as exc:
            raise ChromaVectorStoreError(f"cannot open chroma sqlite store: {exc}")

    @classmethod
    def _collection_id_sqlite(cls, con) -> str:
        try:
            row = con.execute("SELECT id FROM collections WHERE name = ? LIMIT 1", (cls.COLLECTION_NAME,)).fetchone()
        except Exception as exc:
            raise ChromaVectorStoreError(f"cannot read Chroma collections: {exc}")
        collection_id = str(row["id"] if row is not None else "").strip()
        if not collection_id:
            raise ChromaVectorStoreError("missing book_chunks collection")
        return collection_id

    @staticmethod
    def _decode_metadata(raw: Any) -> dict[str, Any]:
        if isinstance(raw, dict):
            return dict(raw)
        text = str(raw or "").strip()
        if not text:
            return {}
        try:
            value = json.loads(text)
        except Exception:
            return {}
        return dict(value) if isinstance(value, dict) else {}

    @staticmethod
    def _decode_vector(blob: Any, encoding: str = "") -> list[float]:
        if not blob:
            return []
        raw = bytes(blob)
        if not raw:
            return []
        clean_encoding = str(encoding or "").strip().upper()
        if clean_encoding and clean_encoding not in {"FLOAT32", "FLOAT"}:
            return []
        if len(raw) % 4 != 0:
            return []
        try:
            return [float(v) for v in struct.unpack(f"<{len(raw) // 4}f", raw)]
        except Exception:
            return []

    @staticmethod
    def _metadata_value(row) -> Any:
        for key in ("string_value", "int_value", "float_value", "bool_value"):
            try:
                value = row[key]
            except Exception:
                value = None
            if value is not None:
                return value
        return ""

    @classmethod
    def _metadata_rows_sqlite(cls, con, collection_id: str) -> list[dict[str, Any]]:
        fts_documents: dict[int, str] = {}
        try:
            for row in con.execute("SELECT id, c0 FROM embedding_fulltext_search_content"):
                fts_documents[int(row["id"])] = str(row["c0"] or "")
        except Exception:
            fts_documents = {}

        try:
            rows = con.execute(
                """
                SELECT e.id AS row_id, e.embedding_id, em.key, em.string_value, em.int_value, em.float_value, em.bool_value
                FROM embeddings e
                JOIN segments s ON e.segment_id = s.id
                LEFT JOIN embedding_metadata em ON em.id = e.id
                WHERE s.collection = ?
                ORDER BY e.id ASC
                """,
                (collection_id,),
            ).fetchall()
        except Exception:
            return []

        by_row: dict[int, dict[str, Any]] = {}
        for row in rows:
            row_id = int(row["row_id"])
            item = by_row.setdefault(
                row_id,
                {
                    "id": str(row["embedding_id"] or ""),
                    "metadata": {},
                    "text": fts_documents.get(row_id, ""),
                    "vector": [],
                    "encoding": "",
                    "seq_id": row_id,
                },
            )
            key = str(row["key"] or "")
            if not key:
                continue
            value = cls._metadata_value(row)
            if key == "chroma:document":
                item["text"] = str(value or "")
            else:
                item["metadata"][key] = value
        return list(by_row.values())

    @classmethod
    def _queue_rows_sqlite(cls, con, collection_id: str) -> list[dict[str, Any]]:
        topic_like = f"%/{collection_id}"
        try:
            rows = con.execute(
                """
                SELECT seq_id, operation, id, vector, encoding, metadata
                FROM embeddings_queue
                WHERE topic LIKE ?
                ORDER BY seq_id ASC
                """,
                (topic_like,),
            ).fetchall()
        except Exception:
            return []

        latest: dict[str, dict[str, Any]] = {}
        deleted: set[str] = set()
        for row in rows:
            embedding_id = str(row["id"] or "")
            if not embedding_id:
                continue
            operation = int(row["operation"] or 0)
            if operation not in {0, 1}:
                latest.pop(embedding_id, None)
                deleted.add(embedding_id)
                continue
            metadata = cls._decode_metadata(row["metadata"])
            document = str(metadata.pop("chroma:document", "") or "")
            latest[embedding_id] = {
                "id": embedding_id,
                "metadata": metadata,
                "text": document,
                "vector": cls._decode_vector(row["vector"], str(row["encoding"] or "")),
                "encoding": str(row["encoding"] or ""),
                "seq_id": int(row["seq_id"] or 0),
            }
            deleted.discard(embedding_id)
        return [item for key, item in latest.items() if key not in deleted]

    @classmethod
    def _load_rows_sqlite(cls, book_dir: str) -> list[dict[str, Any]]:
        with cls._connect_sqlite(book_dir) as con:
            collection_id = cls._collection_id_sqlite(con)
            rows = cls._queue_rows_sqlite(con, collection_id)
            if not rows:
                rows = cls._metadata_rows_sqlite(con, collection_id)
        return rows

    @classmethod
    def _inspect_book_dir_sqlite(cls, book_dir: str, unavailable_reason: str = "") -> dict[str, Any]:
        rows = cls._load_rows_sqlite(book_dir)
        if not rows:
            detail = f": {unavailable_reason}" if unavailable_reason else ""
            raise ChromaVectorStoreError(f"empty vector directory{detail}")

        metadata = rows[0].get("metadata") if isinstance(rows[0], dict) else {}
        metadata = metadata if isinstance(metadata, dict) else {}
        source_filepath = str(metadata.get("filepath", "") or "").strip()
        filename = os.path.basename(source_filepath).strip() if source_filepath else ""
        book_id = str(metadata.get("book_id", "") or "").strip() or os.path.basename(os.path.normpath(book_dir))
        return {
            "source_dir": os.path.normpath(book_dir),
            "book_id": book_id,
            "filepath": source_filepath,
            "filename": filename,
            "embedding_model": str(metadata.get("embedding_model", "") or "").strip(),
            "index_version": int(metadata.get("index_version", 0) or 0),
            "indexed_at": float(metadata.get("indexed_at", 0.0) or 0.0),
            "chunks_count": len(rows),
        }

    def copy_book_dir_to(self, source_book_dir: str, book_id: str) -> str:
        source = os.path.normpath(str(source_book_dir or "").strip())
        if not source or (not os.path.isdir(source)):
            raise ChromaVectorStoreError("source vector directory does not exist")

        target = self.get_book_dir(book_id)
        source_abs = os.path.abspath(source)
        target_abs = os.path.abspath(target)
        if os.path.normcase(source_abs) == os.path.normcase(target_abs):
            return target

        os.makedirs(os.path.dirname(target), exist_ok=True)
        if os.path.exists(target):
            shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(source, target)
        return target

    def _create_client(self, book_id: str, ensure_dir: bool = False):
        try:
            chromadb = importlib.import_module("chromadb")
        except Exception as exc:
            raise ChromaVectorStoreError(f"Chroma 不可用: {exc}")

        book_dir = self.get_book_dir(book_id)
        if ensure_dir:
            os.makedirs(book_dir, exist_ok=True)
        return self._persistent_client(chromadb, book_dir)

    def replace_book_chunks(
        self,
        book_id: str,
        *,
        ids: list[str],
        documents: list[str],
        embeddings: list[list[float]],
        metadatas: list[dict[str, Any]],
    ):
        if not (len(ids) == len(documents) == len(embeddings) == len(metadatas)):
            raise ChromaVectorStoreError("向量数据长度不一致")

        client = self._create_client(book_id, ensure_dir=True)
        try:
            client.delete_collection(self.COLLECTION_NAME)
        except Exception:
            pass

        collection = client.create_collection(name=self.COLLECTION_NAME, embedding_function=None)
        collection.add(
            ids=ids,
            documents=documents,
            embeddings=embeddings,
            metadatas=metadatas,
        )
        # 索引构建后优化 SQLite，防止后续查询慢（VACUUM 压缩碎片，ANALYZE 更新统计）
        self._optimize_book_index(book_id)

    def _optimize_book_index(self, book_id: str) -> None:
        """索引构建后立即优化 — 直接执行 VACUUM + ANALYZE，不检查碎片率。"""
        book_dir = self.get_book_dir(book_id)
        if not os.path.isdir(book_dir):
            return
        for root, _dirs, files in os.walk(book_dir):
            for f in files:
                if f.endswith(".sqlite3") or f.endswith(".db"):
                    self._optimize_db_file(os.path.join(root, f))

    def query_book(self, book_id: str, query_embedding: list[float], top_k: int, *, query_text: str = "") -> list[dict[str, Any]]:
        try:
            client = self._create_client(book_id, ensure_dir=False)
        except ChromaVectorStoreError:
            return self.query_book_lightweight(book_id, query_embedding, top_k, query_text=query_text)
        try:
            collection = client.get_collection(self.COLLECTION_NAME, embedding_function=None)
        except Exception:
            return self.query_book_lightweight(book_id, query_embedding, top_k, query_text=query_text)

        try:
            payload = collection.query(
                query_embeddings=[query_embedding],
                n_results=max(1, int(top_k)),
                include=["documents", "metadatas", "distances"],
            )
        except Exception:
            return self.query_book_lightweight(book_id, query_embedding, top_k, query_text=query_text)

        docs = (payload.get("documents") or [[]])[0]
        metas = (payload.get("metadatas") or [[]])[0]
        distances = (payload.get("distances") or [[]])[0]
        ids = (payload.get("ids") or [[]])[0]

        rows: list[dict[str, Any]] = []
        for idx, doc in enumerate(docs):
            meta = metas[idx] if idx < len(metas) and isinstance(metas[idx], dict) else {}
            distance = distances[idx] if idx < len(distances) else None
            chunk_id = ids[idx] if idx < len(ids) else ""
            rows.append(
                {
                    "id": str(chunk_id or ""),
                    "text": str(doc or ""),
                    "metadata": dict(meta),
                    "distance": float(distance) if distance is not None else 0.0,
                }
            )
        return rows

    def query_book_lightweight(
        self,
        book_id: str,
        query_embedding: list[float],
        top_k: int,
        *,
        query_text: str = "",
    ) -> list[dict[str, Any]]:
        rows = self._load_rows_sqlite(self.get_book_dir(book_id))
        limit = max(1, int(top_k or 1))
        query_vec = [float(v) for v in (query_embedding or [])]

        ranked: list[dict[str, Any]] = []
        for item in rows:
            text = str(item.get("text", "") or "").strip()
            metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
            vector = item.get("vector") if isinstance(item.get("vector"), list) else []
            if query_vec and vector and len(query_vec) == len(vector):
                distance = math.sqrt(sum((float(a) - float(b)) ** 2 for a, b in zip(query_vec, vector)))
            else:
                distance = self._lexical_distance(query_text, text)
            ranked.append(
                {
                    "id": str(item.get("id", "") or ""),
                    "text": text,
                    "metadata": dict(metadata) if isinstance(metadata, dict) else {},
                    "distance": float(distance),
                }
            )

        ranked.sort(key=lambda item: float(item.get("distance", 0.0) or 0.0))
        return ranked[:limit]

    @staticmethod
    def _lexical_distance(query: str, text: str) -> float:
        query_text = str(query or "").lower()
        body = str(text or "").lower()
        terms = {term for term in re.findall(r"[\w\u4e00-\u9fff]+", query_text) if len(term) >= 2}
        cjk_chars = {ch for ch in query_text if "\u4e00" <= ch <= "\u9fff"}
        score = 0.0
        if terms:
            score += sum(1.0 for term in terms if term in body) / max(1, len(terms))
        if cjk_chars:
            text_chars = {ch for ch in body if "\u4e00" <= ch <= "\u9fff"}
            score += len(cjk_chars.intersection(text_chars)) / max(1, len(cjk_chars))
        return 1.0 / (1.0 + max(0.0, score))

    def diagnose_book_index(self, book_id: str, expected_index_version: int, expected_model: str = "") -> tuple[bool, str]:
        book_dir = self.get_book_dir(book_id)
        if not os.path.isdir(book_dir):
            return False, "missing_dir"

        try:
            client = self._create_client(book_id, ensure_dir=False)
        except ChromaVectorStoreError:
            return self._diagnose_book_index_sqlite(book_dir, expected_index_version, expected_model)
        try:
            collection = client.get_collection(self.COLLECTION_NAME, embedding_function=None)
        except Exception:
            return self._diagnose_book_index_sqlite(book_dir, expected_index_version, expected_model)

        try:
            count = int(collection.count())
        except Exception:
            return False, "count_failed"
        if count <= 0:
            return False, "empty_collection"

        try:
            sample = collection.get(limit=1, include=["metadatas"])
        except Exception:
            return False, "metadata_read_failed"

        metadatas = sample.get("metadatas") if isinstance(sample, dict) else []
        metadata = metadatas[0] if isinstance(metadatas, list) and metadatas else {}
        if not isinstance(metadata, dict):
            return False, "invalid_metadata"

        version = int(metadata.get("index_version", -1) or -1)
        if version != int(expected_index_version):
            return False, "version_mismatch"

        expected_model_clean = str(expected_model or "").strip()
        if expected_model_clean:
            current_model = str(metadata.get("embedding_model", "") or "").strip()
            if current_model and current_model != expected_model_clean:
                return False, "model_mismatch"

        # 索引健康但可能存在碎片化 → 按需自动优化
        self._maybe_optimize_book_index(book_dir)
        return True, "ok"

    def _maybe_optimize_book_index(self, book_dir: str) -> None:
        """检测 SQLite 碎片化程度，超过阈值时执行 VACUUM + ANALYZE。"""
        sqlite_files: list[str] = []
        for root, _dirs, files in os.walk(book_dir):
            for f in files:
                if f.endswith(".sqlite3") or f.endswith(".db"):
                    sqlite_files.append(os.path.join(root, f))
        for db_path in sqlite_files:
            try:
                conn = sqlite3.connect(db_path)
                # 检查碎片率：freelist_count / page_count
                cur = conn.execute("PRAGMA freelist_count")
                freelist = int(cur.fetchone()[0] or 0)
                cur = conn.execute("PRAGMA page_count")
                page_count = int(cur.fetchone()[0] or 1)
                frag_pct = freelist / max(page_count, 1) * 100
                conn.close()
                if frag_pct > 10:  # 碎片率超过 10% 才执行优化
                    self._optimize_db_file(db_path)
            except Exception:
                pass

    @staticmethod
    def _optimize_db_file(db_path: str) -> None:
        """对单个 SQLite 文件执行 VACUUM + ANALYZE。"""
        try:
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("VACUUM")
            conn.execute("ANALYZE")
            conn.close()
        except Exception:
            pass

    def _diagnose_book_index_sqlite(self, book_dir: str, expected_index_version: int, expected_model: str = "") -> tuple[bool, str]:
        try:
            info = self._inspect_book_dir_sqlite(book_dir)
        except Exception:
            return False, "missing_collection"
        if int(info.get("chunks_count", 0) or 0) <= 0:
            return False, "empty_collection"

        version = int(info.get("index_version", -1) or -1)
        if version != int(expected_index_version):
            return False, "version_mismatch"

        expected_model_clean = str(expected_model or "").strip()
        if expected_model_clean:
            current_model = str(info.get("embedding_model", "") or "").strip()
            if current_model and current_model != expected_model_clean:
                return False, "model_mismatch"
        return True, "ok"

    def delete_book_index(self, book_id: str) -> bool:
        book_dir = self.get_book_dir(book_id)
        if not os.path.isdir(book_dir):
            return False
        shutil.rmtree(book_dir, ignore_errors=True)
        return True
