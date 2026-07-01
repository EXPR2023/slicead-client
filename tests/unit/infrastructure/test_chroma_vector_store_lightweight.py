import json
import sqlite3
import struct
from types import SimpleNamespace

from slicead.infrastructure.chroma_vector_store import ChromaVectorStoreAdapter


def _create_minimal_chroma_sqlite(book_dir, *, rows):
    book_dir.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(book_dir / "chroma.sqlite3")
    try:
        con.execute("CREATE TABLE collections (id TEXT PRIMARY KEY, name TEXT NOT NULL)")
        con.execute(
            """
            CREATE TABLE embeddings_queue (
                seq_id INTEGER PRIMARY KEY,
                operation INTEGER NOT NULL,
                topic TEXT NOT NULL,
                id TEXT NOT NULL,
                vector BLOB,
                encoding TEXT,
                metadata TEXT
            )
            """
        )
        collection_id = "collection-1"
        con.execute("INSERT INTO collections (id, name) VALUES (?, ?)", (collection_id, ChromaVectorStoreAdapter.COLLECTION_NAME))
        for seq_id, embedding_id, vector, metadata in rows:
            payload = dict(metadata)
            con.execute(
                """
                INSERT INTO embeddings_queue (seq_id, operation, topic, id, vector, encoding, metadata)
                VALUES (?, 0, ?, ?, ?, 'FLOAT32', ?)
                """,
                (
                    seq_id,
                    f"persistent://default/default/{collection_id}",
                    embedding_id,
                    struct.pack(f"<{len(vector)}f", *vector),
                    json.dumps(payload),
                ),
            )
        con.commit()
    finally:
        con.close()


def test_inspect_book_dir_falls_back_to_sqlite_when_chroma_unavailable(tmp_path, monkeypatch):
    adapter = ChromaVectorStoreAdapter(str(tmp_path / "vectors"), "__guest__")
    book_dir = tmp_path / "exported-book"
    _create_minimal_chroma_sqlite(
        book_dir,
        rows=[
            (
                1,
                "chunk-1",
                [0.1, 0.2],
                {
                    "book_id": "book-1",
                    "filepath": "D:/books/demo.pdf",
                    "embedding_model": "embed-demo",
                    "index_version": 1,
                    "indexed_at": 123.0,
                    "chroma:document": "semantic compression",
                },
            )
        ],
    )
    monkeypatch.setattr("slicead.infrastructure.chroma_vector_store.importlib.import_module", lambda _name: (_ for _ in ()).throw(ModuleNotFoundError("chromadb")))

    info = adapter.inspect_book_dir(str(book_dir))

    assert info["book_id"] == "book-1"
    assert info["filename"] == "demo.pdf"
    assert info["embedding_model"] == "embed-demo"
    assert info["chunks_count"] == 1


def test_persistent_client_disables_chroma_telemetry(monkeypatch, tmp_path):
    adapter = ChromaVectorStoreAdapter(str(tmp_path / "vectors"), "__guest__")
    captured = {}

    class FakeSettings:
        def __init__(self, **kwargs):
            captured["settings_kwargs"] = dict(kwargs)

    fake_config = SimpleNamespace(Settings=FakeSettings)

    class FakeChroma:
        @staticmethod
        def PersistentClient(path, settings=None):
            captured["path"] = path
            captured["settings"] = settings
            return SimpleNamespace()

    def fake_import_module(name):
        if name == "chromadb.config":
            return fake_config
        raise AssertionError(name)

    monkeypatch.delenv("ANONYMIZED_TELEMETRY", raising=False)
    monkeypatch.delenv("CHROMA_ANONYMIZED_TELEMETRY", raising=False)
    monkeypatch.setattr("slicead.infrastructure.chroma_vector_store.importlib.import_module", fake_import_module)

    adapter._persistent_client(FakeChroma, str(tmp_path / "vectors" / "__guest__" / "book-1"))

    assert captured["settings_kwargs"] == {"anonymized_telemetry": False}
    assert captured["settings"] is not None
    assert captured["path"].endswith("book-1")
    assert captured["path"]


def test_query_book_falls_back_to_sqlite_vector_distance(tmp_path, monkeypatch):
    adapter = ChromaVectorStoreAdapter(str(tmp_path / "vectors"), "__guest__")
    book_dir = tmp_path / "vectors" / "__guest__" / "book-1"
    _create_minimal_chroma_sqlite(
        book_dir,
        rows=[
            (
                1,
                "near",
                [0.1, 0.2],
                {
                    "book_id": "book-1",
                    "filepath": "D:/books/demo.pdf",
                    "page": 3,
                    "chunk_index": 0,
                    "embedding_model": "embed-demo",
                    "index_version": 1,
                    "chroma:document": "nearest semantic passage",
                },
            ),
            (
                2,
                "far",
                [0.9, 0.9],
                {
                    "book_id": "book-1",
                    "filepath": "D:/books/demo.pdf",
                    "page": 8,
                    "chunk_index": 1,
                    "embedding_model": "embed-demo",
                    "index_version": 1,
                    "chroma:document": "far passage",
                },
            ),
        ],
    )
    monkeypatch.setattr("slicead.infrastructure.chroma_vector_store.importlib.import_module", lambda _name: (_ for _ in ()).throw(ModuleNotFoundError("chromadb")))

    healthy, reason = adapter.diagnose_book_index("book-1", expected_index_version=1, expected_model="embed-demo")
    rows = adapter.query_book("book-1", [0.11, 0.19], top_k=2, query_text="semantic")

    assert healthy is True
    assert reason == "ok"
    assert rows[0]["id"] == "near"
    assert rows[0]["text"] == "nearest semantic passage"
    assert rows[0]["metadata"]["page"] == 3
