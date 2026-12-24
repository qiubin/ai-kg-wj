"""LLM 调用自适应并发门：连续瞬态失败降并发，稳定后恢复。"""

import asyncio
import logging
from typing import Any

logger = logging.getLogger("zoe-cdss")

class AdaptiveGate:
    """Dynamic concurrency gate.

    Shrinks after consecutive transient LLM failures (circuit-breaker-lite to
    avoid retry storms) and recovers after a stable run of successes.
    Usable with `async with gate:` like asyncio.Semaphore.
    """

    def __init__(self, max_concurrency: int, min_concurrency: int = 1):
        self._max = max(1, max_concurrency)
        self._min = max(1, min_concurrency)
        self._current = self._max
        self._active = 0
        self._condition = asyncio.Condition()
        self._fail_streak = 0
        self._success_streak = 0

    async def __aenter__(self) -> "AdaptiveGate":
        await self.acquire()
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self.release()

    async def acquire(self) -> None:
        async with self._condition:
            while self._active >= self._current:
                await self._condition.wait()
            self._active += 1

    async def release(self) -> None:
        async with self._condition:
            self._active -= 1
            self._condition.notify_all()

    def set_max(self, max_concurrency: int) -> None:
        """Apply a new page-configured ceiling to a long-lived gate.

        后台任务持有的是进程级单例 service,门是在构造时按当时的并发值建的;
        在设置页改并发后必须重新同步,否则要重启进程才生效。
        """
        new_max = max(1, max_concurrency)
        if new_max == self._max:
            return
        self._max = new_max
        self._current = min(max(self._current, self._min), new_max)
        logger.info("adaptive gate max concurrency set to %s (current %s)", new_max, self._current)

    def on_failure(self) -> None:
        """Record a transient failure; shrink concurrency after 3 in a row."""
        self._fail_streak += 1
        self._success_streak = 0
        if self._fail_streak >= 3 and self._current > self._min:
            self._current -= 1
            self._fail_streak = 0
            logger.warning("adaptive gate shrank concurrency to %s", self._current)

    def on_success(self) -> None:
        """Record a success; grow back after a stable run."""
        self._success_streak += 1
        self._fail_streak = 0
        if self._success_streak >= 10 and self._current < self._max:
            self._current += 1
            self._success_streak = 0
            logger.info("adaptive gate grew concurrency to %s", self._current)
