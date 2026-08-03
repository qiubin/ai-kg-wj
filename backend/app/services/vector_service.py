import json
from pathlib import Path
from typing import Any

from app.core.config import Settings


class VectorService:
    """Vector index service.

    Preferred: Chroma for persistent vector storage.
    Fallback: local JSON vector index with cosine similarity.
    """

    def __init__(self, settings: Settings):
        self.settings = settings
        self._client = None
        self._collection = None
        self._fallback: dict[str, dict[str, Any]] = {}
        self._fallback_path = self.settings.data_dir / "vector" / "local_vectors.json"
        self._use_chroma = True
        self.backend_name = "chroma"
        self._init_chroma()

    # ── init ──

    def _init_chroma(self) -> None:
        try:
            import chromadb

            self.settings.chroma_path.mkdir(parents=True, exist_ok=True)
            self._client = chromadb.PersistentClient(path=str(self.settings.chroma_path))
            self._collection = self._client.get_or_create_collection(name=self.settings.chroma_collection)
            self.backend_name = "chroma"
        except Exception:
            self._use_chroma = False
            self.backend_name = "local-json-vector-index"
            self._load_fallback()

    # ── index ──

    def upsert_chunks(self, records: list[dict[str, Any]]) -> int:
        if not records:
            return 0
        if self._use_chroma and self._collection is not None:
            self._collection.upsert(
                ids=[r["id"] for r in records],
                documents=[r["content"] for r in records],
                embeddings=[r["embedding"] for r in records],
                metadatas=[self._normalize_metadata(r["metadata"]) for r in records],
            )
        else:
            for record in records:
                self._fallback[record["id"]] = {
                    "id": record["id"],
                    "content": record["content"],
                    "embedding": record["embedding"],
                    "metadata": self._normalize_metadata(record.get("metadata") or {}),
                }
            self._save_fallback()

        return len(records)

    def delete_by_doc_id(self, doc_id: str) -> None:
        chunk_ids = self._chunk_ids_for_doc(doc_id)

        if self._use_chroma and self._collection is not None:
            try:
                self._collection.delete(where={"doc_id": doc_id})
            except Exception:
                pass
        else:
            removed = False
            for cid in chunk_ids:
                if cid in self._fallback:
                    self._fallback.pop(cid, None)
                    removed = True
            if removed:
                self._save_fallback()

    def delete_by_ids(self, chunk_ids: list[str]) -> int:
        """Hard-delete specific vector chunks by id. Returns count removed."""
        if not chunk_ids:
            return 0
        if self._use_chroma and self._collection is not None:
            try:
                self._collection.delete(ids=chunk_ids)
            except Exception:
                pass
        else:
            removed = False
            for cid in chunk_ids:
                if cid in self._fallback:
                    self._fallback.pop(cid, None)
                    removed = True
            if removed:
                self._save_fallback()
        return len(chunk_ids)

    def _chunk_ids_for_doc(self, doc_id: str) -> list[str]:
        if self._use_chroma and self._collection is not None:
            try:
                results = self._collection.get(where={"doc_id": doc_id})
                return results.get("ids", []) or []
            except Exception:
                return []
        return [k for k, v in self._fallback.items() if (v.get("metadata") or {}).get("doc_id") == doc_id]

    # ── search ──

    def search(
        self,
        query_embedding: list[float],
        top_k: int = 5,
        filters: dict | None = None,
    ) -> list[dict[str, Any]]:
        filters = filters or {}
        top_k = max(1, top_k)
        return self._vector_search(query_embedding, top_k, filters)

    def _vector_search(self, embedding: list[float], top_k: int, filters: dict) -> list[dict[str, Any]]:
        if self._use_chroma and self._collection is not None:
            where = self._build_where(filters)
            kwargs: dict[str, Any] = {
                "query_embeddings": [embedding],
                "n_results": top_k,
                "include": ["documents", "metadatas", "distances"],
            }
            if where:
                kwargs["where"] = where
            results = self._collection.query(**kwargs)
            items = []
            ids = results.get("ids", [[]])[0]
            documents = results.get("documents", [[]])[0]
            metadatas = results.get("metadatas", [[]])[0]
            distances = results.get("distances", [[]])[0]
            for cid, doc, meta, dist in zip(ids, documents, metadatas, distances):
                score = 1.0 / (1.0 + float(dist))
                items.append({"chunk_id": cid, "content": doc, "metadata": meta or {}, "score": score})
            return items

        return self._search_fallback(embedding, top_k, filters)

    # ── helpers ──

    @staticmethod
    def _build_where(filters: dict) -> dict | None:
        where = {k: v for k, v in filters.items() if v not in (None, "")}
        return where or None

    def _search_fallback(self, embedding: list[float], top_k: int, filters: dict) -> list[dict[str, Any]]:
        scored = []
        for record in self._fallback.values():
            metadata = record.get("metadata") or {}
            if any(metadata.get(k) != v for k, v in filters.items() if v not in (None, "")):
                continue
            s = self._cosine(embedding, record["embedding"])
            scored.append({"chunk_id": record["id"], "content": record["content"], "metadata": metadata, "score": s})
        return sorted(scored, key=lambda x: x["score"], reverse=True)[:top_k]

    def _load_fallback(self) -> None:
        self._fallback_path.parent.mkdir(parents=True, exist_ok=True)
        if not self._fallback_path.exists():
            self._fallback = {}
            return
        try:
            payload = json.loads(self._fallback_path.read_text(encoding="utf-8"))
            self._fallback = payload if isinstance(payload, dict) else {}
        except Exception:
            self._fallback = {}

    def _save_fallback(self) -> None:
        self._fallback_path.parent.mkdir(parents=True, exist_ok=True)
        self._fallback_path.write_text(json.dumps(self._fallback, ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def _normalize_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
        normalized: dict[str, Any] = {}
        for key, value in metadata.items():
            if value is None:
                normalized[key] = ""
            elif isinstance(value, (str, int, float, bool)):
                normalized[key] = value
            else:
                normalized[key] = json.dumps(value, ensure_ascii=False)
        return normalized

    @staticmethod
    def _cosine(a: list[float], b: list[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b))
        na = sum(x * x for x in a) ** 0.5 or 1.0
        nb = sum(y * y for y in b) ** 0.5 or 1.0
        return dot / (na * nb)
