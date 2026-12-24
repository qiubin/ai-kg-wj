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
    def __init__(
        self,
        cache_dir: Path,
        max_entries: int | None = 500,
        max_bytes: int | None = 512 * 1024 * 1024,
    ):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.max_entries = max_entries if (max_entries is not None and max_entries > 0) else None
        self.max_bytes = max_bytes if (max_bytes is not None and max_bytes > 0) else None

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
        # LRU touch: bump mtime on cache hit so hot files survive eviction.
        try:
            os.utime(path, None)
        except OSError:
            pass
        return data

    def put(self, file_hash: str, parsed: dict[str, Any]) -> Path | None:
        path = self._path_for(file_hash)
        payload = json.dumps(parsed, ensure_ascii=False, indent=2)
        payload_size = len(payload.encode("utf-8"))
        # 单条载荷本身已超过总字节上限时跳过缓存写入，严格遵守 max_bytes 红线
        if self.max_bytes is not None and payload_size > self.max_bytes:
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass
            return None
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
        self._evict(keep=path)
        return path

    def _evict(self, keep: Path | None = None) -> int:
        """按 LRU（mtime 从旧到新）淘汰超限缓存文件，始终保留刚写入的 keep。"""
        if self.max_entries is None and self.max_bytes is None:
            return 0
        entries: list[tuple[float, int, Path]] = []
        total_bytes = 0
        for candidate in self.cache_dir.glob("cache_*.json"):
            try:
                st = candidate.stat()
            except OSError:
                continue
            entries.append((st.st_mtime, st.st_size, candidate))
            total_bytes += st.st_size
        if (self.max_entries is None or len(entries) <= self.max_entries) and (
            self.max_bytes is None or total_bytes <= self.max_bytes
        ):
            return 0
        # 最旧的优先淘汰
        entries.sort(key=lambda item: (item[0], item[2].name))
        count = len(entries)
        removed = 0
        for _mtime, size, candidate in entries:
            if keep is not None and candidate == keep:
                continue
            over_count = self.max_entries is not None and count > self.max_entries
            over_bytes = self.max_bytes is not None and total_bytes > self.max_bytes
            if not over_count and not over_bytes:
                break
            try:
                candidate.unlink()
                count -= 1
                total_bytes -= size
                removed += 1
            except OSError:
                continue
        return removed

    def _path_for(self, file_hash: str) -> Path:
        return self.cache_dir / f"cache_{file_hash}.json"
