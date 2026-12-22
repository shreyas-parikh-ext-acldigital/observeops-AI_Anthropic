from __future__ import annotations
import statistics
from collections import defaultdict, deque


class Metrics:
    """Real, measured per-mode latency (rolling window). Nothing here is estimated or pre-filled."""
    def __init__(self, n: int = 500): self._d = defaultdict(lambda: deque(maxlen=n)); self._cache = defaultdict(lambda: [0, 0])
    def record(self, mode: str, total_ms: float, tools_ms: float = 0, llm_ms: float = 0, plan_ms: float = 0, cached: int = 0, calls: int = 0):
        self._d[mode].append((total_ms, tools_ms, llm_ms, plan_ms)); c = self._cache[mode]; c[0] += cached; c[1] += calls

    def summary(self) -> dict:
        def pct(v, p): v = sorted(v); return round(v[min(len(v) - 1, int(len(v) * p))], 1)
        out = {}
        for mode, rows in self._d.items():
            cols = list(zip(*rows)); c = self._cache[mode]
            out[mode] = {"count": len(rows), "total_ms": {"p50": round(statistics.median(cols[0]), 1), "p95": pct(cols[0], .95), "max": round(max(cols[0]), 1)},
                         "tools_ms_p50": round(statistics.median(cols[1]), 1), "llm_ms_p50": round(statistics.median(cols[2]), 1), "plan_ms_p95": pct(cols[3], .95),
                         "tool_cache_hit_rate": round(c[0] / c[1], 2) if c[1] else 0.0}
        return out
