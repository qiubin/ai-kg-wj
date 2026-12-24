import uuid
from typing import Any

import httpx
from bs4 import BeautifulSoup

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.db.schema import ensure_once


class CrawlerService:
    """General-purpose web crawler service.

    Fetches pages from configured URLs, extracts main content,
    and stores results as documents for downstream knowledge extraction.
    """

    def __init__(self, db: Database, settings: Settings):
        self.db = db
        self.settings = settings
        self.ensure_tables()

    def ensure_tables(self) -> None:
        ensure_once(self.db.path, "crawler", self._ensure_tables)

    def _ensure_tables(self) -> None:
        with self.db.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS crawler_tasks (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    urls_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    total_urls INTEGER NOT NULL DEFAULT 0,
                    crawled_count INTEGER NOT NULL DEFAULT 0,
                    failed_count INTEGER NOT NULL DEFAULT 0,
                    message TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS crawler_results (
                    id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    url TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    doc_id TEXT,
                    status TEXT NOT NULL DEFAULT 'success',
                    error TEXT,
                    created_at TEXT NOT NULL
                );
                """
            )

    # ── task CRUD ──

    def create_task(self, name: str, urls: list[str]) -> dict[str, Any]:
        task_id = f"crawl_{uuid.uuid4().hex[:12]}"
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO crawler_tasks(id, name, urls_json, status, total_urls, crawled_count, failed_count, message, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (task_id, name, self.db.json_dumps(urls), "pending", len(urls), 0, 0, "", now, now),
            )
        return self.get_task(task_id)

    def list_tasks(self) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute("SELECT * FROM crawler_tasks ORDER BY created_at DESC").fetchall()
        return [self._map_task(dict(row)) for row in rows]

    def get_task(self, task_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM crawler_tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            raise KeyError(f"Crawler task not found: {task_id}")
        return self._map_task(dict(row))

    def get_task_results(self, task_id: str) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM crawler_results WHERE task_id = ? ORDER BY created_at DESC", (task_id,)
            ).fetchall()
        return [self._map_result(dict(row)) for row in rows]

    # ── execution ──

    async def run_task(self, task_id: str) -> dict[str, Any]:
        task = self.get_task(task_id)
        urls = task["urls"]

        with self.db.connect() as conn:
            conn.execute(
                "UPDATE crawler_tasks SET status = ?, updated_at = ? WHERE id = ?",
                ("running", utc_now(), task_id),
            )

        crawled = 0
        failed = 0

        async with httpx.AsyncClient(
            timeout=self.settings.crawler_timeout_seconds,
            follow_redirects=True,
            headers={"User-Agent": self.settings.crawler_user_agent},
        ) as client:
            for url in urls:
                try:
                    result = await self._fetch_page(client, url)
                    self._save_result(task_id, url, result["title"], result["content"], "success")
                    crawled += 1
                except Exception as exc:
                    self._save_result(task_id, url, "", "", "failed", error=str(exc))
                    failed += 1

        with self.db.connect() as conn:
            conn.execute(
                "UPDATE crawler_tasks SET status = ?, crawled_count = ?, failed_count = ?, message = ?, updated_at = ? WHERE id = ?",
                ("done", crawled, failed, f"成功 {crawled} 篇，失败 {failed} 篇", utc_now(), task_id),
            )

        return self.get_task(task_id)

    async def _fetch_page(self, client: httpx.AsyncClient, url: str) -> dict[str, str]:
        response = await client.get(url)
        response.raise_for_status()

        content_type = response.headers.get("content-type", "")
        if "text/html" not in content_type and "application/xhtml" not in content_type:
            # Non-HTML: store raw text
            return {"title": url.split("/")[-1] or url, "content": response.text[:50000]}

        soup = BeautifulSoup(response.text, "lxml")

        # Remove noise elements
        for tag in soup(["script", "style", "nav", "footer", "header", "aside", "iframe", "noscript"]):
            tag.decompose()

        title = ""
        if soup.title and soup.title.string:
            title = soup.title.string.strip()

        # Try <article> or <main> first, fall back to body
        main_content = soup.find("article") or soup.find("main") or soup.find("body")
        if main_content:
            text = main_content.get_text(separator="\n", strip=True)
        else:
            text = soup.get_text(separator="\n", strip=True)

        # Clean up excessive whitespace
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        text = "\n".join(lines)

        if not title:
            title = lines[0][:100] if lines else url

        return {"title": title, "content": text[:50000]}

    def _save_result(
        self, task_id: str, url: str, title: str, content: str, status: str, error: str = ""
    ) -> None:
        result_id = f"cr_{uuid.uuid4().hex[:12]}"
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO crawler_results(id, task_id, url, title, content, doc_id, status, error, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (result_id, task_id, url, title, content, None, status, error, utc_now()),
            )

    # ── helpers ──

    def _map_task(self, row: dict[str, Any]) -> dict[str, Any]:
        row["urls"] = self.db.json_loads(row.pop("urls_json"), [])
        return row

    @staticmethod
    def _map_result(row: dict[str, Any]) -> dict[str, Any]:
        # Truncate content for listing
        if row.get("content") and len(row["content"]) > 500:
            row["content_preview"] = row["content"][:500] + "..."
        else:
            row["content_preview"] = row.get("content", "")
        return row
