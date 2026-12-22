from __future__ import annotations
import asyncio, json, time
from typing import Any, Awaitable, Callable


class TTLCache:
    """Small async-safe TTL cache with in-flight de-duplication (concurrent identical calls share one request)."""
    def __init__(self, ttl: float = 60, max_items: int = 512):
        self.ttl, self.max = ttl, max_items
        self._d: dict[str, tuple[float, Any]] = {}
        self._inflight: dict[str, asyncio.Future] = {}

    @staticmethod
    def key(*parts: Any) -> str:
        return json.dumps(parts, sort_keys=True, default=str)

    async def get_or_set(self, key: str, fn: Callable[[], Awaitable[Any]], ttl: float | None = None) -> tuple[Any, bool]:
        now = time.monotonic()
        hit = self._d.get(key)
        if hit and hit[0] > now:
            return hit[1], True
        if key in self._inflight:
            return await asyncio.shield(self._inflight[key]), True
        fut = asyncio.get_running_loop().create_future()
        self._inflight[key] = fut
        try:
            val = await fn()
            if len(self._d) >= self.max:
                self._d.pop(next(iter(self._d)))
            self._d[key] = (now + (self.ttl if ttl is None else ttl), val)
            fut.set_result(val)
            return val, False
        except BaseException as e:
            fut.set_exception(e); fut.exception()  # mark retrieved
            raise
        finally:
            self._inflight.pop(key, None)

    def clear(self): self._d.clear()
