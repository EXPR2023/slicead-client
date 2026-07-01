import os
import re
import time
import base64
import hashlib
import io
import shutil
import tempfile
import zipfile
from typing import Callable, Optional

from slicead.application.monitoring.latency_tracker import track_event

from slicead.data.library_repository import LibraryRepository
from slicead.application.utils.build_variant import is_vector_index_enabled
from slicead.infrastructure.chroma_vector_store import ChromaVectorStoreAdapter, ChromaVectorStoreError
from slicead.infrastructure.epub_service import EpubService
from slicead.infrastructure.llm_client import LlmClient
from slicead.infrastructure.pdf_service import PdfService


class VectorIndexService:
    INDEX_VERSION = 1
    EMBEDDING_BATCH_SIZE = 48
    VECTOR_ARCHIVE_FORMAT = "zip+base64"

    def __init__(
        self,
        repository: LibraryRepository,
        pdf_service: Optional[PdfService] = None,
        llm_client: Optional[LlmClient] = None,
    ):
        self.repository = repository
        self.pdf_service = pdf_service or PdfService()
        self.epub_service = EpubService()
        self.llm_client = llm_client or LlmClient()

    def _resolve_store_root(self, preferred_dir: str = "") -> str:
        raw = self.repository.ensure_vector_store_dir(preferred_dir)
        expanded = os.path.expanduser(str(raw or "").strip())
        if not os.path.isabs(expanded):
            expanded = os.path.join(self.repository.data_path, expanded)
        return os.path.normpath(expanded)

    def _adapter(self, preferred_dir: str = "") -> ChromaVectorStoreAdapter:
        root = self._resolve_store_root(preferred_dir)
        profile_id = self.repository.get_profile_id()
        return ChromaVectorStoreAdapter(root, profile_id)

    def validate_embedding_config(self) -> tuple[bool, str]:
        settings = self.repository.get_llm_settings()
        if not bool(getattr(settings, "rag_enabled", False)):
            return False, "RAG 未启用"

        base_url = str(getattr(settings, "embedding_base_url", "") or "").strip()
        api_key = str(getattr(settings, "embedding_api_key", "") or "").strip()
        model = str(getattr(settings, "embedding_model", "") or "").strip()
        if not base_url or not api_key or not model:
            return False, "Embedding 配置不完整"

        root = self._resolve_store_root(str(getattr(settings, "vector_store_dir", "") or ""))
        ok, message = self._ensure_dir_writable(root)
        if not ok:
            return False, message
        return True, "ok"

    def _ensure_dir_writable(self, directory: str) -> tuple[bool, str]:
        target = os.path.normpath(str(directory or "").strip())
        if not target:
            return False, "向量目录为空"

        try:
            os.makedirs(target, exist_ok=True)
            probe_path = os.path.join(target, ".slicead_write_probe")
            with open(probe_path, "w", encoding="utf-8") as probe:
                probe.write("ok")
            os.remove(probe_path)
            return True, "ok"
        except Exception as exc:
            return False, f"向量目录不可写: {exc}"

    def _split_text(self, text: str, chunk_size: int, chunk_overlap: int) -> list[str]:
        normalized = " ".join(str(text or "").split())
        if not normalized:
            return []

        size = max(200, int(chunk_size or 800))
        overlap = max(0, int(chunk_overlap or 120))
        overlap = min(overlap, max(0, size - 50))

        chunks: list[str] = []
        cursor = 0
        length = len(normalized)
        while cursor < length:
            end = min(length, cursor + size)
            part = normalized[cursor:end].strip()
            if part:
                chunks.append(part)
            if end >= length:
                break
            cursor = max(cursor + 1, end - overlap)
        return chunks

    def _build_book_chunks(
        self,
        filepath: str,
        *,
        chunk_size: int,
        chunk_overlap: int,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        cancel_callback: Optional[Callable[[], bool]] = None,
        wait_callback: Optional[Callable[[], None]] = None,
    ) -> list[dict]:
        book = self.repository.get_book(filepath)
        document_format = str(getattr(book, "document_format", "") or "").strip().lower()
        if not document_format:
            document_format = "epub" if str(filepath).lower().endswith(".epub") else "pdf"
        if document_format == "epub":
            return self.epub_service.iter_text_chunks(
                filepath,
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
                progress_callback=progress_callback,
                cancel_callback=cancel_callback,
                wait_callback=wait_callback,
            )

        page_count = int(self.pdf_service.get_page_count(filepath) or 0)
        chunks: list[dict] = []
        chunk_index = 0

        if page_count <= 0:
            return chunks

        for page_index in range(page_count):
            if callable(wait_callback):
                wait_callback()
            if callable(cancel_callback) and cancel_callback():
                raise RuntimeError("向量化任务已取消")

            text = self.pdf_service.get_page_text(filepath, page_index, max_length=120000)
            if text:
                for part in self._split_text(text, chunk_size=chunk_size, chunk_overlap=chunk_overlap):
                    chunks.append(
                        {
                            "text": part,
                            "page": page_index + 1,
                            "chunk_index": chunk_index,
                        }
                    )
                    chunk_index += 1

            if callable(progress_callback):
                progress_callback(page_index + 1, page_count)

        return chunks

    def _request_embeddings_with_retry(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        texts: list[str],
        max_attempts: int = 3,
    ) -> list[list[float]]:
        last_error: Exception | None = None
        for attempt in range(max_attempts):
            try:
                return self.llm_client.embedding_openai_compatible(base_url, api_key, model, texts)
            except Exception as exc:
                last_error = exc
                message = str(exc).lower()
                transient = (
                    "incompleteread" in message
                    or "timed out" in message
                    or "timeout" in message
                    or "remote closed connection" in message
                    or "connection reset" in message
                )
                if (attempt + 1) >= max_attempts or not transient:
                    raise
        if last_error is not None:
            raise last_error
        return []

    def _embed_in_batches(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        texts: list[str],
        status_callback: Optional[Callable[[str], None]] = None,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        wait_callback: Optional[Callable[[], None]] = None,
    ) -> list[list[float]]:
        batch_size = max(8, int(self.EMBEDDING_BATCH_SIZE))
        total = len(texts)
        vectors: list[list[float]] = []
        if total <= 0:
            return vectors

        batch_count = (total + batch_size - 1) // batch_size
        for batch_index, offset in enumerate(range(0, total, batch_size), start=1):
            if callable(wait_callback):
                wait_callback()
            chunk = texts[offset : offset + batch_size]
            if callable(status_callback):
                status_callback(f"正在生成 embedding 向量... ({batch_index}/{batch_count})")
            chunk_vectors = self._request_embeddings_with_retry(
                base_url=base_url,
                api_key=api_key,
                model=model,
                texts=chunk,
            )
            vectors.extend(chunk_vectors)
            if callable(progress_callback):
                progress_callback(batch_index, batch_count)
        return vectors

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """对文本列表生成 embedding 向量。供 memory_store 等外部模块调用。"""
        clean_texts = [str(t or "").strip() for t in (texts or []) if str(t or "").strip()]
        if not clean_texts:
            return []
        settings = self.repository.get_llm_settings()
        base_url = str(getattr(settings, "embedding_base_url", "") or "").strip()
        api_key = str(getattr(settings, "embedding_api_key", "") or "").strip()
        model = str(getattr(settings, "embedding_model", "") or "").strip()
        if not base_url or not api_key or not model:
            return []
        try:
            return self._embed_in_batches(
                base_url=base_url,
                api_key=api_key,
                model=model,
                texts=clean_texts,
            )
        except Exception:
            return []

    def index_book(
        self,
        filepath: str,
        *,
        mode: str = "index",
        progress_callback: Optional[Callable[[int, int], None]] = None,
        status_callback: Optional[Callable[[str], None]] = None,
        cancel_callback: Optional[Callable[[], bool]] = None,
        wait_callback: Optional[Callable[[], None]] = None,
    ) -> dict:
        if not is_vector_index_enabled():
            raise RuntimeError("当前版本支持导入并检索已有向量库，但不内置本机创建/重构向量索引组件。")

        clean_path = str(filepath or "").strip()
        if not clean_path or (not os.path.isfile(clean_path)):
            raise RuntimeError("书籍文件不存在，无法向量化")

        ok, msg = self.validate_embedding_config()
        if not ok:
            raise RuntimeError(msg)

        settings = self.repository.get_llm_settings()
        chunk_size = int(getattr(settings, "embedding_chunk_size", 800) or 800)
        chunk_overlap = int(getattr(settings, "embedding_chunk_overlap", 120) or 120)
        embedding_model = str(getattr(settings, "embedding_model", "") or "").strip()
        embedding_base_url = str(getattr(settings, "embedding_base_url", "") or "").strip()
        embedding_api_key = str(getattr(settings, "embedding_api_key", "") or "").strip()
        vector_store_dir = str(getattr(settings, "vector_store_dir", "") or "").strip()

        overall_total = 100

        def emit_overall_progress(value: int):
            if callable(progress_callback):
                progress_callback(max(0, min(99, int(value or 0))), overall_total)

        def emit_extract_progress(current: int, total: int):
            total_value = max(1, int(total or 1))
            current_value = max(0, min(int(current or 0), total_value))
            emit_overall_progress(round((current_value / total_value) * 55))

        def emit_embedding_progress(current: int, total: int):
            total_value = max(1, int(total or 1))
            current_value = max(0, min(int(current or 0), total_value))
            emit_overall_progress(60 + round((current_value / total_value) * 30))

        self.repository.upsert_book(clean_path)
        book_id = self.repository.filepath_to_book_id(clean_path)
        if not book_id:
            raise RuntimeError("无法分配书籍 ID，向量化中止")

        self.repository.update_book_rag_state(
            clean_path,
            rag_index_status="indexing",
            rag_embedding_model=embedding_model,
            rag_index_version=self.INDEX_VERSION,
            save_immediately=True,
        )

        if callable(status_callback):
            if mode == "rebuild":
                status_callback("正在重构向量索引...")
            else:
                status_callback("正在向量化书籍...")
        emit_overall_progress(1)

        chunks = self._build_book_chunks(
            clean_path,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            progress_callback=emit_extract_progress,
            cancel_callback=cancel_callback,
            wait_callback=wait_callback,
        )
        if not chunks:
            self.repository.update_book_rag_state(
                clean_path,
                rag_index_status="broken",
                rag_chunks_count=0,
                save_immediately=True,
            )
            raise RuntimeError("未提取到可向量化文本，请先执行 OCR")

        if callable(status_callback):
            status_callback("正在生成 embedding 向量...")
        emit_overall_progress(60)

        texts = [str(item.get("text", "") or "") for item in chunks]
        vectors = self._embed_in_batches(
            base_url=embedding_base_url,
            api_key=embedding_api_key,
            model=embedding_model,
            texts=texts,
            status_callback=status_callback,
            progress_callback=emit_embedding_progress,
            wait_callback=wait_callback,
        )
        if len(vectors) != len(chunks):
            self.repository.update_book_rag_state(
                clean_path,
                rag_index_status="broken",
                rag_chunks_count=0,
                save_immediately=True,
            )
            raise RuntimeError("embedding 返回数量异常")

        adapter = self._adapter(vector_store_dir)
        profile_id = self.repository.get_profile_id()
        indexed_at = float(time.time())

        ids: list[str] = []
        docs: list[str] = []
        metas: list[dict] = []
        for idx, item in enumerate(chunks):
            ids.append(f"{book_id}:{idx}")
            docs.append(str(item.get("text", "") or ""))
            metas.append(
                {
                    "profile_id": profile_id,
                    "book_id": str(book_id),
                    "filepath": clean_path,
                    "document_format": str(item.get("document_format", "") or ("epub" if str(clean_path).lower().endswith(".epub") else "pdf")),
                    "page": int(item.get("page", 0) or 0),
                    "chapter_href": str(item.get("chapter_href", "") or ""),
                    "anchor": str(item.get("anchor", "") or ""),
                    "chapter_title": str(item.get("chapter_title", "") or ""),
                    "chunk_index": int(item.get("chunk_index", idx) or idx),
                    "indexed_at": indexed_at,
                    "embedding_model": embedding_model,
                    "index_version": self.INDEX_VERSION,
                }
            )

        try:
            if callable(status_callback):
                status_callback("正在写入向量索引...")
            emit_overall_progress(94)
            adapter.replace_book_chunks(
                book_id,
                ids=ids,
                documents=docs,
                embeddings=vectors,
                metadatas=metas,
            )
            emit_overall_progress(97)
        except ChromaVectorStoreError:
            self.repository.update_book_rag_state(
                clean_path,
                rag_index_status="broken",
                rag_chunks_count=0,
                save_immediately=True,
            )
            raise

        if callable(status_callback):
            status_callback("正在更新书籍向量状态...")
        emit_overall_progress(98)
        self.repository.update_book_rag_state(
            clean_path,
            rag_index_status="indexed",
            rag_indexed_at=indexed_at,
            rag_embedding_model=embedding_model,
            rag_index_version=self.INDEX_VERSION,
            rag_chunks_count=len(chunks),
            save_immediately=True,
        )

        return {
            "book_id": str(book_id),
            "indexed_chunks": len(chunks),
            "vector_dir": adapter.get_book_dir(book_id),
        }

    def delete_book_index(self, filepath: str) -> bool:
        clean_path = str(filepath or "").strip()
        book = self.repository.get_book(clean_path)
        if not book:
            return False
        book_id = self.repository.filepath_to_book_id(clean_path)
        if not book_id:
            return False

        vector_store_dir = str(getattr(self.repository.get_llm_settings(), "vector_store_dir", "") or "").strip()
        adapter = self._adapter(vector_store_dir)
        deleted = adapter.delete_book_index(book_id)

        self.repository.update_book_rag_state(
            clean_path,
            rag_index_status="none",
            rag_indexed_at=0.0,
            rag_embedding_model="",
            rag_index_version=0,
            rag_chunks_count=0,
            save_immediately=True,
        )
        return bool(deleted)

    def get_book_vector_dir(self, filepath: str) -> str:
        clean_path = str(filepath or "").strip()
        book = self.repository.get_book(clean_path)
        if book is not None:
            clean_path = str(getattr(book, "filepath", "") or clean_path)
            book_id = self.repository.filepath_to_book_id(clean_path) or str(getattr(book, "book_id", "") or "").strip()
        else:
            book_id = self.repository.filepath_to_book_id(clean_path)
        if not book_id:
            return ""
        vector_store_dir = str(getattr(self.repository.get_llm_settings(), "vector_store_dir", "") or "").strip()
        return self._adapter(vector_store_dir).get_book_dir(book_id)

    @staticmethod
    def _looks_like_chroma_book_dir(directory: str) -> bool:
        clean_dir = str(directory or "").strip()
        if not clean_dir or (not os.path.isdir(clean_dir)):
            return False
        return os.path.isfile(os.path.join(clean_dir, "chroma.sqlite3"))

    def scan_existing_vector_libraries(self, source_root: str) -> list[dict]:
        root = os.path.normpath(str(source_root or "").strip())
        if not root or (not os.path.isdir(root)):
            return []

        rows: list[dict] = []
        seen: set[str] = set()
        for current_root, dirs, _files in os.walk(root):
            if not self._looks_like_chroma_book_dir(current_root):
                continue
            norm = os.path.normcase(os.path.abspath(current_root))
            if norm in seen:
                dirs[:] = []
                continue
            seen.add(norm)
            try:
                info = ChromaVectorStoreAdapter.inspect_book_dir(current_root)
            except ChromaVectorStoreError:
                dirs[:] = []
                continue
            rows.append(info)
            dirs[:] = []
        return rows

    def _match_vector_info_to_book_path(self, info: dict) -> str:
        if not isinstance(info, dict):
            return ""

        for candidate_id in (
            str(info.get("book_id", "") or "").strip(),
            os.path.basename(str(info.get("source_dir", "") or "").strip()),
        ):
            if not candidate_id:
                continue
            path = self.repository.book_id_to_filepath(candidate_id)
            if path:
                return path

        filename = str(info.get("filename", "") or "").strip().lower()
        if not filename:
            source_path = str(info.get("filepath", "") or "").strip()
            filename = os.path.basename(source_path).strip().lower() if source_path else ""
        if not filename:
            return ""

        matches: list[str] = []
        for path in self.repository.get_books_map().keys():
            if os.path.basename(str(path or "")).strip().lower() == filename:
                matches.append(path)
        if len(matches) == 1:
            return matches[0]
        return ""

    def import_existing_vector_libraries(self, vector_dirs: list[str]) -> dict:
        imported: list[dict] = []
        skipped: list[dict] = []
        if not vector_dirs:
            return {"imported": imported, "skipped": skipped}

        settings = self.repository.get_llm_settings()
        active_model = str(getattr(settings, "embedding_model", "") or "").strip()
        vector_store_dir = str(getattr(settings, "vector_store_dir", "") or "").strip()
        adapter = self._adapter(vector_store_dir)

        seen: set[str] = set()
        for raw_dir in vector_dirs:
            source_dir = os.path.normpath(str(raw_dir or "").strip())
            if not source_dir:
                continue
            source_key = os.path.normcase(os.path.abspath(source_dir))
            if source_key in seen:
                continue
            seen.add(source_key)

            try:
                info = ChromaVectorStoreAdapter.inspect_book_dir(source_dir)
            except ChromaVectorStoreError as exc:
                skipped.append({"source_dir": source_dir, "reason": str(exc)})
                continue

            book_path = self._match_vector_info_to_book_path(info)
            if not book_path:
                skipped.append({"source_dir": source_dir, "reason": "no_matching_book"})
                continue

            target_book_id = self.repository.filepath_to_book_id(book_path)
            if not target_book_id:
                skipped.append({"source_dir": source_dir, "reason": "missing_book_id"})
                continue

            try:
                target_dir = adapter.copy_book_dir_to(source_dir, target_book_id)
            except ChromaVectorStoreError as exc:
                skipped.append({"source_dir": source_dir, "reason": str(exc)})
                continue

            model = str(info.get("embedding_model", "") or "").strip()
            version = int(info.get("index_version", 0) or 0)
            status = "indexed"
            if version != self.INDEX_VERSION or (active_model and model and model != active_model):
                status = "stale"

            self.repository.update_book_rag_state(
                book_path,
                rag_index_status=status,
                rag_indexed_at=float(info.get("indexed_at", 0.0) or 0.0),
                rag_embedding_model=model,
                rag_index_version=version,
                rag_chunks_count=int(info.get("chunks_count", 0) or 0),
                save_immediately=False,
            )
            imported.append(
                {
                    "source_dir": source_dir,
                    "target_dir": target_dir,
                    "book_id": target_book_id,
                    "filepath": book_path,
                    "status": status,
                }
            )

        if imported:
            self.repository.save()
        return {"imported": imported, "skipped": skipped}

    def bind_vector_library_to_book(
        self,
        filepath: str,
        source_dir: str,
        *,
        overwrite: bool = False,
    ) -> dict:
        clean_path = str(filepath or "").strip()
        source = os.path.normpath(str(source_dir or "").strip())
        if not clean_path:
            raise ChromaVectorStoreError("missing target book")
        if not source or (not os.path.isdir(source)):
            raise ChromaVectorStoreError("source vector directory does not exist")

        book = self.repository.get_book(clean_path)
        if book is None:
            raise ChromaVectorStoreError("target book does not exist")

        book_path = str(getattr(book, "filepath", "") or clean_path)
        book_id = self.repository.filepath_to_book_id(book_path) or str(getattr(book, "book_id", "") or "").strip()
        if not book_id:
            raise ChromaVectorStoreError("missing target book id")

        info = ChromaVectorStoreAdapter.inspect_book_dir(source)
        settings = self.repository.get_llm_settings()
        vector_store_dir = str(getattr(settings, "vector_store_dir", "") or "").strip()
        adapter = self._adapter(vector_store_dir)
        target_dir = adapter.get_book_dir(book_id)

        source_abs = os.path.abspath(source)
        target_abs = os.path.abspath(target_dir)
        same_dir = os.path.normcase(source_abs) == os.path.normcase(target_abs)
        target_exists = os.path.isdir(target_dir)
        if target_exists and (not overwrite) and (not same_dir):
            raise ChromaVectorStoreError("target vector directory already exists")

        if same_dir:
            copied_dir = target_dir
        else:
            copied_dir = adapter.copy_book_dir_to(source, book_id)

        model = str(info.get("embedding_model", "") or "").strip()
        version = int(info.get("index_version", 0) or 0)
        indexed_at = float(info.get("indexed_at", 0.0) or 0.0) or float(time.time())
        chunks_count = int(info.get("chunks_count", 0) or 0)

        self.repository.update_book_rag_state(
            book_path,
            rag_index_status="indexed",
            rag_indexed_at=indexed_at,
            rag_embedding_model=model,
            rag_index_version=version,
            rag_chunks_count=chunks_count,
            save_immediately=True,
        )
        return {
            "source_dir": source,
            "target_dir": copied_dir,
            "book_id": book_id,
            "filepath": book_path,
            "status": "indexed",
            "embedding_model": model,
            "index_version": version,
            "chunks_count": chunks_count,
            "overwritten": bool(target_exists and overwrite and not same_dir),
        }

    def export_book_index_archive(self, filepath: str, max_bytes: int = 64 * 1024 * 1024) -> dict | None:
        clean_path = str(filepath or "").strip()
        book = self.repository.get_book(clean_path)
        if not book:
            return None
        book_path = str(getattr(book, "filepath", "") or clean_path)
        book_id = self.repository.filepath_to_book_id(book_path) or str(getattr(book, "book_id", "") or "").strip()
        if not book_id:
            return None
        if str(getattr(book, "rag_index_status", "none") or "none") not in {"indexed", "stale"}:
            return None

        source_dir = self.get_book_vector_dir(book_path)
        if not source_dir or (not os.path.isdir(source_dir)):
            return None

        buffer = io.BytesIO()
        file_count = 0
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for current_root, _dirs, files in os.walk(source_dir):
                for name in files:
                    full_path = os.path.join(current_root, name)
                    rel_path = os.path.relpath(full_path, source_dir)
                    if not rel_path or rel_path.startswith(".."):
                        continue
                    zf.write(full_path, rel_path)
                    file_count += 1

        if file_count <= 0:
            return None

        raw = buffer.getvalue()
        if max_bytes > 0 and len(raw) > int(max_bytes):
            raise ChromaVectorStoreError(f"vector archive too large: {len(raw)} bytes")

        digest = hashlib.sha256(raw).hexdigest()
        return {
            "format": self.VECTOR_ARCHIVE_FORMAT,
            "book_id": str(book_id),
            "embedding_model": str(getattr(book, "rag_embedding_model", "") or ""),
            "index_version": int(getattr(book, "rag_index_version", 0) or 0),
            "indexed_at": float(getattr(book, "rag_indexed_at", 0.0) or 0.0),
            "chunks_count": int(getattr(book, "rag_chunks_count", 0) or 0),
            "sha256": digest,
            "byte_size": len(raw),
            "data": base64.b64encode(raw).decode("ascii"),
        }

    def import_book_index_archive(self, filepath: str, archive: dict) -> bool:
        clean_path = str(filepath or "").strip()
        book = self.repository.get_book(clean_path)
        if not clean_path or (not book):
            return False
        if not isinstance(archive, dict):
            return False
        if str(archive.get("format", "") or "") != self.VECTOR_ARCHIVE_FORMAT:
            return False

        encoded = str(archive.get("data", "") or "").strip()
        if not encoded:
            return False
        try:
            raw = base64.b64decode(encoded.encode("ascii"), validate=True)
        except Exception as exc:
            raise ChromaVectorStoreError(f"invalid vector archive encoding: {exc}")

        expected_digest = str(archive.get("sha256", "") or "").strip().lower()
        if expected_digest and hashlib.sha256(raw).hexdigest().lower() != expected_digest:
            raise ChromaVectorStoreError("vector archive checksum mismatch")

        book_path = str(getattr(book, "filepath", "") or clean_path)
        book_id = self.repository.filepath_to_book_id(book_path) or str(getattr(book, "book_id", "") or "").strip()
        if not book_id:
            return False

        settings = self.repository.get_llm_settings()
        vector_store_dir = str(getattr(settings, "vector_store_dir", "") or "").strip()
        adapter = self._adapter(vector_store_dir)
        temp_root = tempfile.mkdtemp(prefix="slicead_vector_import_")
        try:
            with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
                for info in zf.infolist():
                    member = str(info.filename or "")
                    if not member or os.path.isabs(member):
                        raise ChromaVectorStoreError("unsafe vector archive path")
                    normalized = os.path.normpath(member)
                    if normalized.startswith("..") or os.path.isabs(normalized):
                        raise ChromaVectorStoreError("unsafe vector archive path")
                zf.extractall(temp_root)

            adapter.copy_book_dir_to(temp_root, book_id)
        finally:
            shutil.rmtree(temp_root, ignore_errors=True)

        active_model = str(getattr(settings, "embedding_model", "") or "").strip()
        model = str(archive.get("embedding_model", "") or "").strip()
        version = int(archive.get("index_version", 0) or 0)
        status = "indexed"
        if version != self.INDEX_VERSION or (active_model and model and model != active_model):
            status = "stale"

        self.repository.update_book_rag_state(
            book_path,
            rag_index_status=status,
            rag_indexed_at=float(archive.get("indexed_at", 0.0) or 0.0),
            rag_embedding_model=model,
            rag_index_version=version,
            rag_chunks_count=int(archive.get("chunks_count", 0) or 0),
            save_immediately=True,
        )
        return True

    def refresh_stale_flags(self):
        settings = self.repository.get_llm_settings()
        active_model = str(getattr(settings, "embedding_model", "") or "").strip()
        for path, book in self.repository.get_books_map().items():
            status = str(getattr(book, "rag_index_status", "none") or "none")
            if status not in {"indexed", "stale"}:
                continue
            book_model = str(getattr(book, "rag_embedding_model", "") or "").strip()
            if active_model and book_model and book_model != active_model:
                self.repository.update_book_rag_state(path, rag_index_status="stale", save_immediately=False)
            elif status == "stale" and (not active_model or active_model == book_model):
                self.repository.update_book_rag_state(path, rag_index_status="indexed", save_immediately=False)
        self.repository.save()

    def retrieve_candidates(
        self,
        query: str,
        current_filepath: str,
        top_k: Optional[int] = None,
        agent_id: Optional[str] = None,
        *,
        scope: str = "related_books",
        min_similarity: Optional[float] = None,
        rerank: bool = False,
        return_status: bool = False,
    ) -> list[dict] | dict:
        clean_query = str(query or "").strip()
        current_path = str(current_filepath or "").strip()
        clean_scope = str(scope or "related_books").strip().lower()
        if clean_scope not in {"current_book", "related_books", "agent_books", "all_indexed_books"}:
            clean_scope = "related_books"

        def _response(status: str, rows: list[dict] | None = None, message: str = "", errors: list[dict] | None = None):
            candidates = list(rows or [])
            if return_status:
                return {
                    "ok": status == "ok",
                    "status": status,
                    "message": str(message or ""),
                    "query": clean_query,
                    "scope": clean_scope,
                    "count": len(candidates),
                    "candidates": candidates,
                    "errors": list(errors or []),
                }
            return candidates

        if not clean_query or not current_path:
            return _response("invalid_query", message="query and current_filepath are required")

        settings = self.repository.get_llm_settings()
        if not bool(getattr(settings, "rag_enabled", False)):
            return _response("disabled", message="RAG is disabled")

        ok, msg = self.validate_embedding_config()
        if not ok:
            if return_status:
                return _response("config_error", message=msg)
            raise RuntimeError(msg)

        embedding_model = str(getattr(settings, "embedding_model", "") or "").strip()
        embedding_base_url = str(getattr(settings, "embedding_base_url", "") or "").strip()
        embedding_api_key = str(getattr(settings, "embedding_api_key", "") or "").strip()
        vector_store_dir = str(getattr(settings, "vector_store_dir", "") or "").strip()

        configured_top_k = int(getattr(settings, "embedding_top_k", 5) or 5)
        total_k = max(1, int(top_k or configured_top_k))
        try:
            threshold = float(min_similarity if min_similarity is not None else getattr(settings, "retrieval_min_similarity", 0.0) or 0.0)
        except Exception:
            threshold = 0.0
        threshold = max(0.0, min(threshold, 1.0))
        rerank_enabled = bool(rerank or getattr(settings, "retrieval_rerank_enabled", False))

        _t_embed = time.perf_counter()
        try:
            query_vectors = self.llm_client.embedding_openai_compatible(
                embedding_base_url,
                embedding_api_key,
                embedding_model,
                [clean_query],
            )
            track_event("rag.embedding_call", ms=round((time.perf_counter() - _t_embed) * 1000, 2))
        except Exception as exc:
            track_event("rag.embedding_call", ms=round((time.perf_counter() - _t_embed) * 1000, 2), error=str(exc)[:80])
            return _response(
                "embedding_error",
                message=f"embedding request failed: {exc}",
                errors=[{"reason": str(exc)}],
            )
        if not query_vectors:
            return _response("config_error", message="embedding request returned no vectors")
        query_vec = query_vectors[0]

        adapter = self._adapter(vector_store_dir)
        books_map = self.repository.get_books_map()
        errors: list[dict] = []

        def _book_candidates(path: str, max_items: int) -> list[dict]:
            if max_items <= 0:
                return []
            book = books_map.get(path)
            if not book:
                return []
            if str(getattr(book, "rag_index_status", "none") or "none") != "indexed":
                return []

            book_id = self.repository.filepath_to_book_id(path)
            if not book_id:
                return []

            _t_diag = time.perf_counter()
            try:
                healthy, reason = adapter.diagnose_book_index(
                    book_id,
                    expected_index_version=self.INDEX_VERSION,
                    expected_model=embedding_model,
                )
                track_event("rag.diagnose_index", book=os.path.basename(path),
                            ms=round((time.perf_counter() - _t_diag) * 1000, 2), healthy=healthy)
            except Exception as exc:
                track_event("rag.diagnose_index", book=os.path.basename(path),
                            ms=round((time.perf_counter() - _t_diag) * 1000, 2), error=str(exc)[:80])
                errors.append({"filepath": path, "book_id": str(book_id), "reason": str(exc)})
                return []
            if not healthy:
                self.repository.update_book_rag_state(path, rag_index_status="broken", save_immediately=False)
                errors.append({"filepath": path, "book_id": str(book_id), "reason": str(reason or "unhealthy_index")})
                return []

            try:
                _t_query = time.perf_counter()
                rows = adapter.query_book(book_id, query_vec, top_k=max_items, query_text=clean_query)
                track_event("rag.query_book", book=os.path.basename(path),
                            ms=round((time.perf_counter() - _t_query) * 1000, 2), rows=len(rows))
            except TypeError:
                _t_query = time.perf_counter()
                rows = adapter.query_book(book_id, query_vec, top_k=max_items)
                track_event("rag.query_book", book=os.path.basename(path),
                            ms=round((time.perf_counter() - _t_query) * 1000, 2), rows=len(rows))
            except Exception as exc:
                track_event("rag.query_book", book=os.path.basename(path),
                            ms=round((time.perf_counter() - _t_query) * 1000, 2), error=str(exc)[:80])
            normalized: list[dict] = []
            for row in rows:
                text = str(row.get("text", "") or "").strip()
                if not text:
                    continue
                raw_meta = row.get("metadata")
                meta: dict = raw_meta if isinstance(raw_meta, dict) else {}
                page = int(meta.get("page", 0) or 0)
                book_title = os.path.basename(path)
                distance = float(row.get("distance", 0.0) or 0.0)
                similarity = 1.0 / (1.0 + max(0.0, distance))
                if threshold > 0 and similarity < threshold:
                    continue
                normalized.append(
                    {
                        "candidate_id": f"rag_{book_id}_{meta.get('chunk_index', 0)}",
                        "text": text,
                        "book_id": str(book_id),
                        "filepath": path,
                        "book_title": book_title,
                        "page": page,
                        "chapter_href": str(meta.get("chapter_href", "") or ""),
                        "anchor": str(meta.get("anchor", "") or ""),
                        "chapter_title": str(meta.get("chapter_title", "") or ""),
                        "document_format": str(meta.get("document_format", "") or ""),
                        "chunk_index": int(meta.get("chunk_index", 0) or 0),
                        "embedding_model": str(meta.get("embedding_model", embedding_model) or embedding_model),
                        "distance": distance,
                        "similarity": similarity,
                        "source_type": "rag",
                    }
                )
            return normalized

        allow_cross = clean_scope != "related_books" or bool(getattr(settings, "cross_book_rag_enabled", True))

        def _agent_book_ids() -> set[str]:
            if not agent_id:
                return set()
            get_agents = getattr(self.repository, "get_book_agents", None)
            if not callable(get_agents):
                return set()
            raw_agents = get_agents()
            if not isinstance(raw_agents, list):
                return set()
            agent = next((a for a in raw_agents if str(getattr(a, "id", "") or "") == str(agent_id)), None)
            if not agent:
                return set()
            raw_book_ids = getattr(agent, "book_ids", [])
            if not isinstance(raw_book_ids, list):
                return set()
            return {str(book_id or "").strip() for book_id in raw_book_ids if str(book_id).strip()}

        def _related_book_ids() -> set[str]:
            current_book = books_map.get(current_path)
            if not current_book:
                return set()
            return {
                str(book_id or "").strip()
                for book_id in getattr(current_book, "related_book_ids", [])
                if str(book_id or "").strip()
            }

        target_paths: list[str] = []
        if current_path in books_map:
            target_paths.append(current_path)

        if allow_cross and clean_scope != "current_book":
            if clean_scope == "agent_books":
                target_ids = _agent_book_ids()
            elif clean_scope == "all_indexed_books":
                target_ids = {
                    str(getattr(book, "book_id", "") or "").strip()
                    for book in books_map.values()
                    if str(getattr(book, "book_id", "") or "").strip()
                }
            else:
                target_ids = _related_book_ids()

            for path, book in books_map.items():
                if path == current_path:
                    continue
                if str(getattr(book, "rag_index_status", "none") or "none") != "indexed":
                    continue
                book_id = str(getattr(book, "book_id", "") or "").strip()
                if book_id and book_id in target_ids:
                    target_paths.append(path)

        results: list[dict] = []
        if len(target_paths) > 1 and clean_scope in {"related_books", "agent_books"}:
            current_k = max(1, int(round(total_k * 0.6)))
            cross_k = max(0, total_k - current_k)
            results.extend(_book_candidates(current_path, current_k))
            cross_rows: list[dict] = []
            for path in target_paths:
                if path == current_path:
                    continue
                cross_rows.extend(_book_candidates(path, 2))
            cross_rows.sort(key=lambda item: float(item.get("distance", 0.0)))
            results.extend(cross_rows[:cross_k])
        else:
            per_book_k = total_k if len(target_paths) <= 1 else max(2, min(total_k, 4))
            for path in target_paths:
                results.extend(_book_candidates(path, per_book_k))

        dedup: dict[str, dict] = {}
        for item in results:
            key = f"{item.get('book_id')}::{item.get('chunk_index')}"
            if key not in dedup:
                dedup[key] = item

        final_rows = list(dedup.values())
        if rerank_enabled:
            final_rows = self._rerank_candidates(clean_query, final_rows, current_path)
        else:
            final_rows.sort(
                key=lambda item: (
                    0 if str(item.get("filepath", "")) == current_path else 1,
                    float(item.get("distance", 0.0)),
                )
            )
        final_rows = final_rows[:total_k]
        if final_rows:
            return _response("ok", final_rows)
        return _response("store_error" if errors else "no_results", [], errors=errors)

    def _rerank_candidates(self, query: str, rows: list[dict], current_path: str) -> list[dict]:
        query_text = str(query or "").lower()
        word_terms = {term for term in re.findall(r"[\w\u4e00-\u9fff]+", query_text) if len(term) >= 2}
        cjk_chars = {ch for ch in query_text if "\u4e00" <= ch <= "\u9fff"}

        ranked: list[dict] = []
        for row in rows:
            item = dict(row)
            text = str(item.get("text", "") or "").lower()
            lexical = 0.0
            if word_terms:
                lexical += sum(1.0 for term in word_terms if term in text) / max(1, len(word_terms))
            if cjk_chars:
                text_chars = {ch for ch in text if "\u4e00" <= ch <= "\u9fff"}
                lexical += len(cjk_chars.intersection(text_chars)) / max(1, len(cjk_chars))
            similarity = float(item.get("similarity", 0.0) or 0.0)
            current_bonus = 0.05 if str(item.get("filepath", "")) == current_path else 0.0
            item["lexical_score"] = lexical
            item["rerank_score"] = similarity + (0.15 * lexical) + current_bonus
            ranked.append(item)

        ranked.sort(key=lambda item: float(item.get("rerank_score", 0.0) or 0.0), reverse=True)
        return ranked

    def retrieve_candidates_old(
        self,
        query: str,
        current_filepath: str,
        top_k: Optional[int] = None,
        agent_id: Optional[str] = None,
    ) -> list[dict]:
        clean_query = str(query or "").strip()
        current_path = str(current_filepath or "").strip()
        if not clean_query or not current_path:
            return []

        settings = self.repository.get_llm_settings()
        if not bool(getattr(settings, "rag_enabled", False)):
            return []

        ok, msg = self.validate_embedding_config()
        if not ok:
            raise RuntimeError(msg)

        embedding_model = str(getattr(settings, "embedding_model", "") or "").strip()
        embedding_base_url = str(getattr(settings, "embedding_base_url", "") or "").strip()
        embedding_api_key = str(getattr(settings, "embedding_api_key", "") or "").strip()
        vector_store_dir = str(getattr(settings, "vector_store_dir", "") or "").strip()

        configured_top_k = int(getattr(settings, "embedding_top_k", 5) or 5)
        total_k = max(1, int(top_k or configured_top_k))
        current_k = max(1, int(round(total_k * 0.6)))
        cross_k = max(0, total_k - current_k)

        query_vectors = self.llm_client.embedding_openai_compatible(
            embedding_base_url,
            embedding_api_key,
            embedding_model,
            [clean_query],
        )
        if not query_vectors:
            return []
        query_vec = query_vectors[0]

        adapter = self._adapter(vector_store_dir)
        books_map = self.repository.get_books_map()

        def _book_candidates(path: str, max_items: int) -> list[dict]:
            if max_items <= 0:
                return []
            book = books_map.get(path)
            if not book:
                return []
            if str(getattr(book, "rag_index_status", "none") or "none") != "indexed":
                return []

            book_id = self.repository.filepath_to_book_id(path)
            if not book_id:
                return []

            healthy, _reason = adapter.diagnose_book_index(
                book_id,
                expected_index_version=self.INDEX_VERSION,
                expected_model=embedding_model,
            )
            if not healthy:
                # 目录缺失、collection 缺失、模型/版本不一致都视为损坏。
                self.repository.update_book_rag_state(path, rag_index_status="broken", save_immediately=False)
                return []

            rows = adapter.query_book(book_id, query_vec, top_k=max_items)
            normalized: list[dict] = []
            for row in rows:
                text = str(row.get("text", "") or "").strip()
                if not text:
                    continue
                raw_meta = row.get("metadata")
                meta: dict = raw_meta if isinstance(raw_meta, dict) else {}
                page = int(meta.get("page", 0) or 0)
                book_title = os.path.basename(path)
                normalized.append(
                    {
                        "candidate_id": f"rag_{book_id}_{meta.get('chunk_index', 0)}",
                        "text": text,
                        "book_id": str(book_id),
                        "filepath": path,
                        "book_title": book_title,
                        "page": page,
                        "chapter_href": str(meta.get("chapter_href", "") or ""),
                        "anchor": str(meta.get("anchor", "") or ""),
                        "chapter_title": str(meta.get("chapter_title", "") or ""),
                        "document_format": str(meta.get("document_format", "") or ""),
                        "chunk_index": int(meta.get("chunk_index", 0) or 0),
                        "embedding_model": str(meta.get("embedding_model", embedding_model) or embedding_model),
                        "distance": float(row.get("distance", 0.0) or 0.0),
                        "source_type": "rag",
                    }
                )
            return normalized

        results: list[dict] = []
        results.extend(_book_candidates(current_path, current_k))

        allow_cross = bool(getattr(settings, "cross_book_rag_enabled", True))
        
        target_book_ids_override = None
        if agent_id:
            agent = next((a for a in self.repository.get_book_agents() if a.id == agent_id), None)
            if agent and agent.book_ids:
                target_book_ids_override = set(agent.book_ids)
                
        if allow_cross and cross_k > 0:
            current_book = books_map.get(current_path)
            
            if target_book_ids_override is not None:
                related_book_ids = target_book_ids_override
            else:
                related_book_ids = {
                    str(book_id or "").strip()
                    for book_id in getattr(current_book, "related_book_ids", [])
                    if str(book_id or "").strip()
                } if current_book else set()
            if related_book_ids:
                cross_rows: list[dict] = []
                for path, book in books_map.items():
                    if path == current_path:
                        continue
                    if str(getattr(book, "book_id", "") or "").strip() not in related_book_ids:
                        continue
                    if str(getattr(book, "rag_index_status", "none") or "none") != "indexed":
                        continue
                    cross_rows.extend(_book_candidates(path, 2))
                cross_rows.sort(key=lambda item: float(item.get("distance", 0.0)))
                results.extend(cross_rows[:cross_k])

        # 去重并按当前书优先、距离升序输出。
        dedup: dict[str, dict] = {}
        for item in results:
            key = f"{item.get('book_id')}::{item.get('chunk_index')}"
            if key not in dedup:
                dedup[key] = item

        final_rows = list(dedup.values())
        final_rows.sort(
            key=lambda item: (
                0 if str(item.get("filepath", "")) == current_path else 1,
                float(item.get("distance", 0.0)),
            )
        )
        return final_rows[:total_k]
