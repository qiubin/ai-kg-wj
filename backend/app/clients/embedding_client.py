import hashlib
import math
import re
from typing import Any

import httpx
from app.core.config import Settings


class EmbeddingClient:
    """Embedding adapter supporting doubao-embedding-vision and other OpenAI-compatible APIs.

    Priority: EMBEDDING_API_URL → local hash fallback.
    """

    def __init__(self, settings: Settings):
        self.settings = settings
        self._dim: int | None = None

    @property
    def dim(self) -> int:
        if self._dim is not None:
            return self._dim
        return self.settings.embedding_dim

    async def embed(self, text: str) -> list[float]:
        if self.settings.embedding_api_url:
            return await self._embed_cloud(text)
        return self._embed_hash(text, self.settings.embedding_dim)

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if self.settings.embedding_api_url:
            return await self._embed_batch_cloud(texts)
        return [self._embed_hash(text, self.settings.embedding_dim) for text in texts]

    async def _embed_cloud(self, text: str) -> list[float]:
        results = await self._embed_batch_cloud([text])
        return results[0]

    async def _embed_batch_cloud(self, texts: list[str]) -> list[list[float]]:
        batch_size = 10  # ARK coding plan limit: max 10 inputs per request
        all_embeddings = []
        headers = self._headers()
        
        async with httpx.AsyncClient(timeout=self.settings.embedding_timeout_seconds) as client:
            for i in range(0, len(texts), batch_size):
                batch_texts = texts[i : i + batch_size]
                payload: dict[str, Any] = {
                    "model": self.settings.embedding_model,
                    "input": batch_texts,
                }
                response = await client.post(
                    self.settings.embedding_api_url,
                    json=payload,
                    headers=headers,
                )
                try:
                    response.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    raise RuntimeError(
                        f"Embedding API {exc.response.status_code} {exc.request.url}\n"
                        f"model={self.settings.embedding_model}\n"
                        f"body={exc.response.text[:500]}"
                    ) from exc
                data = response.json()
                
                batch_embeddings = self._extract_embeddings(data, len(batch_texts))
                all_embeddings.extend(batch_embeddings)
                
        if all_embeddings and self._dim is None:
            self._dim = len(all_embeddings[0])
        return all_embeddings

    def _extract_embeddings(self, data: dict[str, Any], expected: int) -> list[list[float]]:
        # doubao / OpenAI-compatible: {"data": [{"embedding": [...], "index": 0}, ...]}
        if "data" in data and isinstance(data["data"], list):
            items = sorted(data["data"], key=lambda x: x.get("index", 0))
            return [item["embedding"] for item in items if "embedding" in item]
        # Generic: {"embeddings": [[...], ...]}
        if "embeddings" in data:
            return data["embeddings"]
        # Single: {"embedding": [...]}
        if "embedding" in data:
            return [data["embedding"]]
        raise ValueError(
            "Embedding API response must include `data[].embedding` (OpenAI/doubao format), "
            "`embeddings`, or `embedding`."
        )

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.settings.embedding_api_key:
            headers["Authorization"] = f"Bearer {self.settings.embedding_api_key}"
        return headers

    @staticmethod
    def _embed_hash(text: str, dim: int) -> list[float]:
        vector = [0.0] * dim
        tokens = EmbeddingClient._tokenize(text)
        if not tokens:
            tokens = [text]
        for token in tokens:
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            for i in range(0, len(digest), 2):
                idx = int.from_bytes(digest[i : i + 2], "big") % dim
                vector[idx] += 1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]

    @staticmethod
    def _tokenize(text: str) -> list[str]:
        lowered = text.lower()
        ascii_tokens = re.findall(r"[a-z0-9_]+", lowered)
        cjk_chars = re.findall(r"[一-鿿]", lowered)
        cjk_bigrams = ["".join(cjk_chars[i : i + 2]) for i in range(len(cjk_chars) - 1)]
        return ascii_tokens + cjk_chars + cjk_bigrams
