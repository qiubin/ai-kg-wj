import json
import shutil
import uuid
from pathlib import Path
from typing import Any

from app.clients.embedding_client import EmbeddingClient
from app.clients.parser_client import ParserClient, save_parsed_json
from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.chunk_service import ChunkService
from app.services.vector_service import VectorService


class DocumentService:
    def __init__(self, db: Database, settings: Settings, vector_service: VectorService):
        self.db = db
        self.settings = settings
        self.parser = ParserClient(settings)
        self.chunker = ChunkService(settings)
        self.embedder = EmbeddingClient(settings)
        self.vector_service = vector_service

    def create_document(self, filename: str, mime_type: str | None, file_obj) -> dict[str, Any]:
        doc_id = f"doc_{uuid.uuid4().hex[:12]}"
        safe_name = Path(filename).name
        suffix = Path(safe_name).suffix
        stored_name = f"{doc_id}{suffix}"
        file_path = self.settings.upload_dir / stored_name
        with file_path.open("wb") as out:
            shutil.copyfileobj(file_obj, out)
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (doc_id, safe_name, Path(safe_name).stem, mime_type, "uploaded", str(file_path), now, now),
            )
        return self.get_document(doc_id)

    def list_documents(self) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT d.*, COUNT(c.id) AS chunk_count
                FROM documents d
                LEFT JOIN chunks c ON c.doc_id = d.id
                GROUP BY d.id
                ORDER BY d.created_at DESC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def get_document(self, doc_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT d.*, COUNT(c.id) AS chunk_count
                FROM documents d
                LEFT JOIN chunks c ON c.doc_id = d.id
                WHERE d.id = ?
                GROUP BY d.id
                """,
                (doc_id,),
            ).fetchone()
        if not row:
            raise KeyError(f"Document not found: {doc_id}")
        return dict(row)

    def get_chunks(self, doc_id: str) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute("SELECT * FROM chunks WHERE doc_id = ? ORDER BY chunk_index", (doc_id,)).fetchall()
        chunks = []
        for row in rows:
            item = dict(row)
            item["metadata"] = self.db.json_loads(item.pop("metadata_json"), {})
            chunks.append(item)
        return chunks

    def list_all_chunks(self, skip: int = 0, limit: int = 50, keyword: str | None = None) -> tuple[list[dict[str, Any]], int]:
        with self.db.connect() as conn:
            if keyword:
                like_term = f"%{keyword}%"
                total = conn.execute("SELECT COUNT(*) FROM chunks WHERE content LIKE ?", (like_term,)).fetchone()[0]
                rows = conn.execute(
                    "SELECT * FROM chunks WHERE content LIKE ? ORDER BY created_at DESC LIMIT ? OFFSET ?",
                    (like_term, limit, skip)
                ).fetchall()
            else:
                total = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
                rows = conn.execute(
                    "SELECT * FROM chunks ORDER BY created_at DESC LIMIT ? OFFSET ?",
                    (limit, skip)
                ).fetchall()
        chunks = []
        for row in rows:
            item = dict(row)
            item["metadata"] = self.db.json_loads(item.pop("metadata_json"), {})
            chunks.append(item)
        return chunks, total

    async def parse_document(self, doc_id: str) -> dict[str, Any]:
        doc = self.get_document(doc_id)
        self._update_doc_status(doc_id, "parsing")
        try:
            file_path = Path(doc["file_path"])
            parsed = await self.parser.parse(file_path, doc.get("mime_type"))
            parsed_path = self.settings.parsed_dir / f"{doc_id}.json"
            save_parsed_json(parsed_path, parsed)
            drafts = self.chunker.build_chunks(parsed, doc_title=doc["title"])

            with self.db.connect() as conn:
                conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
                for index, draft in enumerate(drafts):
                    chunk_id = f"chunk_{uuid.uuid4().hex[:16]}"
                    metadata = {
                        **draft.metadata,
                        "doc_id": doc_id,
                        "doc_title": doc["title"],
                        "chunk_id": chunk_id,
                        "page_no": draft.page_no or 0,
                        "section_title": draft.section_title or "",
                    }
                    conn.execute(
                        """
                        INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            chunk_id,
                            doc_id,
                            doc["title"],
                            draft.content,
                            draft.page_no,
                            draft.section_title,
                            index,
                            self.db.json_dumps(metadata),
                            utc_now(),
                        ),
                    )
                conn.execute(
                    "UPDATE documents SET status = ?, parsed_path = ?, error = NULL, updated_at = ? WHERE id = ?",
                    ("parsed", str(parsed_path), utc_now(), doc_id),
                )
            self.vector_service.delete_by_doc_id(doc_id)
            return {"doc_id": doc_id, "status": "parsed", "chunk_count": len(drafts)}
        except Exception as exc:
            self._update_doc_status(doc_id, "failed", str(exc))
            raise

    async def index_document(self, doc_id: str) -> dict[str, Any]:
        doc = self.get_document(doc_id)
        chunks = self.get_chunks(doc_id)
        if not chunks:
            raise ValueError("Document has no chunks. Parse it before indexing.")
        self._update_doc_status(doc_id, "indexing")
        try:
            embeddings = await self.embedder.embed_batch([chunk["content"] for chunk in chunks])
            records = []
            for chunk, embedding in zip(chunks, embeddings):
                metadata = {
                    **chunk.get("metadata", {}),
                    "doc_id": doc_id,
                    "doc_title": doc["title"],
                    "chunk_id": chunk["id"],
                    "page_no": chunk.get("page_no") or 0,
                    "section_title": chunk.get("section_title") or "",
                }
                records.append({"id": chunk["id"], "content": chunk["content"], "embedding": embedding, "metadata": metadata})
            self.vector_service.delete_by_doc_id(doc_id)
            count = self.vector_service.upsert_chunks(records)
            self._update_doc_status(doc_id, "indexed")
            return {"doc_id": doc_id, "status": "indexed", "indexed_count": count}
        except Exception as exc:
            self._update_doc_status(doc_id, "failed", str(exc))
            raise

    def delete_document(self, doc_id: str) -> None:
        doc = self.get_document(doc_id)
        self.vector_service.delete_by_doc_id(doc_id)
        with self.db.connect() as conn:
            conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
            conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        for path_key in ["file_path", "parsed_path"]:
            if doc.get(path_key):
                path = Path(doc[path_key])
                if path.exists():
                    path.unlink()

    def _update_doc_status(self, doc_id: str, status: str, error: str | None = None) -> None:
        with self.db.connect() as conn:
            conn.execute("UPDATE documents SET status = ?, error = ?, updated_at = ? WHERE id = ?", (status, error, utc_now(), doc_id))
