"""One-time schema bootstrap guard.

The service constructors used to run ``CREATE TABLE IF NOT EXISTS`` / ALTER
checks on every request because FastAPI builds each service per request.  The
DDL is idempotent, but not free: it takes several milliseconds and takes a
write transaction while extraction may be writing.

This module keeps a process-local set of (database, namespace) pairs whose
schema has already been ensured.  It is intentionally a stop-gap: the long
term fix is a versioned migration runner executed once at application startup.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable

_ready: set[str] = set()
_lock = threading.Lock()


def ensure_once(db_path: Path | str, namespace: str, initializer: Callable[[], None]) -> None:
    """Run ``initializer`` once per database path and namespace.

    If the initializer raises, the key is not marked ready, so the next caller
    retries.  The lock is only held for the first initialization.
    """
    key = f"{Path(db_path)}::{namespace}"
    if key in _ready:
        return
    with _lock:
        if key in _ready:
            return
        initializer()
        _ready.add(key)
