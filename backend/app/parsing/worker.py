"""Isolated subprocess runner for heavy PDF parsing.

Running native C++/ONNX/PyMuPDF/Docling parsing in a thread cannot be
hard-cancelled when `asyncio.wait_for` times out: the orphan thread continues
burning CPU/RAM and holding concurrency gates.

This module runs PDF parsing inside a persistent, recyclable `spawn` worker
subprocess:
- Normal parses reuse the warm worker (no repeated Docling model-load cost).
- On timeout, the worker is terminated/killed immediately, genuinely freeing
  CPU, RAM, and the concurrency slot.
- After `max_tasks` parses, the worker recycles itself to reclaim native heap
  fragmentation from MuPDF/ONNX.
"""

from __future__ import annotations

import atexit
import logging
import multiprocessing
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("zoe-cdss")

_WORKER_SETTINGS_FIELDS = (
    "data_dir",
    "upload_dir",
    "parsed_dir",
    "sqlite_path",
    "parser_local_timeout_seconds",
    "parser_docling_timeout_seconds",
    "parser_max_concurrency",
    "parser_light_max_concurrency",
    "parser_pdf_batch_pages",
    "parser_engine",
    "parser_ocr_enabled",
    "parser_quality_threshold",
    "parser_pdf_text_first",
    "parser_text_layer_min_chars_per_page",
    "parser_text_layer_max_low_pages_ratio",
    "parser_table_page_detection",
    "parser_table_page_min_drawings",
    "parser_table_page_max_ratio",
    "parser_table_vector_text_enabled",
    "parser_cross_page_merge_enabled",
    "parser_cache_max_entries",
    "parser_cache_max_bytes",
)


def _export_worker_settings(settings: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for field in _WORKER_SETTINGS_FIELDS:
        val = getattr(settings, field, None)
        if isinstance(val, Path):
            out[field] = str(val)
        else:
            out[field] = val
    return out


def _worker_main(conn: Any) -> None:
    """Entrypoint inside the spawned worker process."""
    from app.core.config import Settings
    from app.parsing.router import ParseRouter

    router: ParseRouter | None = None
    last_cfg_key: str | None = None

    while True:
        try:
            msg = conn.recv()
        except EOFError:
            break
        if msg is None:
            break
        cmd = msg.get("cmd")
        if cmd == "warmup":
            try:
                from app.parsing.docling_engine import warmup_converters

                ok = warmup_converters(ocr=bool(msg.get("ocr", False)))
                conn.send({"ok": True, "warmed": ok})
            except Exception as exc:  # noqa: BLE001
                conn.send({"ok": False, "error": str(exc)})
            continue

        if cmd == "parse":
            try:
                cfg_dict = dict(msg["settings"])
                for path_key in ("data_dir", "upload_dir", "parsed_dir", "sqlite_path"):
                    if path_key in cfg_dict and cfg_dict[path_key] is not None:
                        cfg_dict[path_key] = Path(cfg_dict[path_key])
                cfg_key = repr(sorted((k, str(v)) for k, v in cfg_dict.items()))
                if router is None or cfg_key != last_cfg_key:
                    settings_obj = Settings(**cfg_dict)
                    settings_obj.ensure_dirs()
                    router = ParseRouter(settings_obj)
                    last_cfg_key = cfg_key
                data = router.parse(
                    Path(msg["file_path"]),
                    msg.get("mime_type"),
                    force_reparse=bool(msg.get("force_reparse", False)),
                    parse_mode=str(msg.get("parse_mode") or "auto"),
                )
                conn.send({"ok": True, "data": data})
            except Exception as exc:  # noqa: BLE001
                conn.send({"ok": False, "error": str(exc)})
            continue


class SubprocessParseRunner:
    """Process-wide persistent worker with hard-kill timeout and auto-recycling."""

    def __init__(self, max_tasks: int = 20):
        self.max_tasks = max(1, int(max_tasks))
        self._lock = threading.Lock()
        self._proc: Any = None
        self._conn: Any = None
        self._tasks_done = 0

    def _ensure_worker(self) -> None:
        if self._proc is not None and self._proc.is_alive() and self._tasks_done < self.max_tasks:
            return
        self.shutdown()
        ctx = multiprocessing.get_context("spawn")
        parent_conn, child_conn = ctx.Pipe(duplex=True)
        proc = ctx.Process(
            target=_worker_main,
            args=(child_conn,),
            name="zoe-parse-worker",
            daemon=True,
        )
        proc.start()
        child_conn.close()
        self._proc = proc
        self._conn = parent_conn
        self._tasks_done = 0
        logger.info("parse worker subprocess started pid=%s", proc.pid)

    def shutdown(self) -> None:
        proc = self._proc
        conn = self._conn
        self._proc = None
        self._conn = None
        self._tasks_done = 0
        if conn is not None:
            try:
                conn.send(None)
            except Exception:
                pass
            try:
                conn.close()
            except Exception:
                pass
        if proc is not None:
            try:
                if proc.is_alive():
                    proc.terminate()
                    proc.join(timeout=1.5)
                if proc.is_alive():
                    proc.kill()
                    proc.join(timeout=1.5)
            except Exception:
                pass

    def _kill_worker(self) -> None:
        proc = self._proc
        conn = self._conn
        self._proc = None
        self._conn = None
        self._tasks_done = 0
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        if proc is not None:
            pid = getattr(proc, "pid", None)
            try:
                if proc.is_alive():
                    proc.terminate()
                    proc.join(timeout=1.0)
                if proc.is_alive():
                    proc.kill()
                    proc.join(timeout=1.0)
            except Exception:
                pass
            logger.warning("parse worker subprocess hard-killed pid=%s", pid)

    def warmup(self, ocr: bool = False, timeout_seconds: int = 60) -> bool:
        with self._lock:
            self._ensure_worker()
            assert self._conn is not None
            self._conn.send({"cmd": "warmup", "ocr": ocr})
            if not self._conn.poll(timeout_seconds):
                self._kill_worker()
                return False
            try:
                reply = self._conn.recv()
            except EOFError:
                self._kill_worker()
                return False
            return bool(reply.get("ok") and reply.get("warmed"))

    def parse(
        self,
        settings: Any,
        file_path: Path,
        mime_type: str | None = None,
        timeout_seconds: float | None = None,
        *,
        deadline: float | None = None,
        cancelled: threading.Event | None = None,
        force_reparse: bool = False,
        parse_mode: str = "auto",
    ) -> dict[str, Any]:
        budget = float(timeout_seconds or getattr(settings, "parser_local_timeout_seconds", 300))
        deadline = min(deadline or float("inf"), time.monotonic() + budget)

        def expired() -> bool:
            return time.monotonic() >= deadline or (cancelled is not None and cancelled.is_set())
        payload = {
            "cmd": "parse",
            "settings": _export_worker_settings(settings),
            "file_path": str(file_path),
            "mime_type": mime_type,
            "force_reparse": bool(force_reparse),
            "parse_mode": str(parse_mode or "auto"),
        }
        acquired = False
        try:
            while not expired():
                acquired = self._lock.acquire(timeout=min(0.1, max(0.0, deadline - time.monotonic())))
                if acquired:
                    break
            if not acquired or expired():
                raise TimeoutError("解析排队超时，任务未提交到子进程")
            self._ensure_worker()
            if expired():
                raise TimeoutError("解析启动超时，任务未提交到子进程")
            assert self._conn is not None
            try:
                self._conn.send(payload)
            except Exception:
                self._kill_worker()
                self._ensure_worker()
                assert self._conn is not None
                if expired():
                    raise TimeoutError("解析启动超时，任务未提交到子进程")
                self._conn.send(payload)

            ready = False
            while not expired():
                if self._conn.poll(min(0.1, max(0.0, deadline - time.monotonic()))):
                    ready = True
                    break
            if not ready or expired():
                self._kill_worker()
                raise TimeoutError(
                    f"文档解析超时（超过 {int(budget)} 秒），已强行终止解析子进程以释放资源"
                )
            try:
                reply = self._conn.recv()
            except EOFError as exc:
                self._kill_worker()
                raise RuntimeError(
                    "解析子进程异常退出（可能内存不足或 PDF 文件损坏），请检查后重试"
                ) from exc

            self._tasks_done += 1
            if not reply.get("ok"):
                raise RuntimeError(reply.get("error") or "文档解析失败")
            return reply["data"]
        finally:
            if acquired:
                self._lock.release()


class SubprocessParsePool:
    """Pool of recyclable SubprocessParseRunner workers matching parser_max_concurrency."""

    def __init__(self, size: int, max_tasks: int = 20):
        self.size = max(1, int(size))
        self.max_tasks = max(1, int(max_tasks))
        self._workers = [SubprocessParseRunner(max_tasks=self.max_tasks) for _ in range(self.size)]
        self._avail = threading.BoundedSemaphore(self.size)
        self._pool_lock = threading.Lock()
        self._idle = list(self._workers)

    def shutdown(self) -> None:
        for worker in self._workers:
            worker.shutdown()

    def warmup(self, ocr: bool = False, timeout_seconds: int = 60) -> bool:
        # Warm one worker so startup cost stays bounded; remaining workers spawn on demand.
        return self._workers[0].warmup(ocr=ocr, timeout_seconds=timeout_seconds)

    def parse(
        self,
        settings: Any,
        file_path: Path,
        mime_type: str | None = None,
        timeout_seconds: float | None = None,
        *,
        deadline: float | None = None,
        cancelled: threading.Event | None = None,
        force_reparse: bool = False,
        parse_mode: str = "auto",
    ) -> dict[str, Any]:
        budget = float(timeout_seconds or getattr(settings, "parser_local_timeout_seconds", 300))
        effective_deadline = min(deadline or float("inf"), time.monotonic() + budget)

        def expired() -> bool:
            return time.monotonic() >= effective_deadline or (cancelled is not None and cancelled.is_set())

        acquired = False
        worker: SubprocessParseRunner | None = None
        try:
            while not expired():
                acquired = self._avail.acquire(timeout=min(0.1, max(0.0, effective_deadline - time.monotonic())))
                if acquired:
                    break
            if not acquired or expired():
                raise TimeoutError("解析排队超时，任务未提交到子进程")
            with self._pool_lock:
                worker = self._idle.pop(0)
            return worker.parse(
                settings,
                file_path,
                mime_type=mime_type,
                timeout_seconds=max(0.001, effective_deadline - time.monotonic()),
                deadline=effective_deadline,
                cancelled=cancelled,
                force_reparse=force_reparse,
                parse_mode=parse_mode,
            )
        finally:
            if worker is not None:
                with self._pool_lock:
                    self._idle.append(worker)
            if acquired:
                self._avail.release()


_RUNNER_SINGLETON: SubprocessParseRunner | SubprocessParsePool | None = None
_RUNNER_CONCURRENCY: int = 1
_RUNNER_LOCK = threading.Lock()


def get_subprocess_parse_runner(
    max_tasks: int = 20, concurrency: int = 1
) -> SubprocessParseRunner | SubprocessParsePool:
    global _RUNNER_SINGLETON, _RUNNER_CONCURRENCY
    desired = max(1, int(concurrency))
    with _RUNNER_LOCK:
        if _RUNNER_SINGLETON is None:
            _RUNNER_CONCURRENCY = desired
            _RUNNER_SINGLETON = (
                SubprocessParseRunner(max_tasks=max_tasks)
                if desired == 1
                else SubprocessParsePool(size=desired, max_tasks=max_tasks)
            )
            atexit.register(_RUNNER_SINGLETON.shutdown)
        return _RUNNER_SINGLETON
