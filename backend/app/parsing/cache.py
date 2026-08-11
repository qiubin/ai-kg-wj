"""Parse artifact cache keyed by file content hash.

Re-parsing an unchanged file is wasted work; the cache maps a SHA-256 digest
of the uploaded file to the normalized parse JSON. Cache entries are shared
across documents (same file uploaded twice parses once) and live under
`parsed_dir/cache/` so document deletion never invalidates other docs.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any


class ParseCache:
    def __init__(self, cache_dir: Path):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def content_hash(file_path: Path, chunk_size: int = 1 << 20) -> str:
        """SHA-256 hex digest of the file bytes."""
        digest = hashlib.sha256()
        with file_path.open("rb") as f:
            while True:
                chunk = f.read(chunk_size)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()

    @classmethod
    def cache_key(cls, file_path: Path, profile: str = "v1") -> str:
        """Include parser/profile settings so upgrades cannot reuse stale output."""
        file_digest = cls.content_hash(file_path)
        profile_digest = hashlib.sha256(profile.encode("utf-8")).hexdigest()[:16]
        return f"{file_digest[:32]}_{profile_digest}"

    def get(self, file_hash: str) -> dict[str, Any] | None:
        path = self._path_for(file_hash)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
        if not isinstance(data, dict):
            return None
        return data

    def put(self, file_hash: str, parsed: dict[str, Any]) -> Path:
        path = self._path_for(file_hash)
        payload = json.dumps(parsed, ensure_ascii=False, indent=2)
        # Atomic replacement prevents readers from observing a half-written JSON file.
        fd, temp_name = tempfile.mkstemp(prefix=f"{path.name}.", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, path)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
        return path

    def _path_for(self, file_hash: str) -> Path:
        return self.cache_dir / f"cache_{file_hash}.json"
