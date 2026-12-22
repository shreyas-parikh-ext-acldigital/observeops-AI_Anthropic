from __future__ import annotations
import asyncio, re, statistics, time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional
from zoneinfo import ZoneInfo

from app.models import Evidence, IntegrationError, TimeRange, ToolResult
from app.nlp.timeparse import parse_time, default_window
from app.security import mask

UUID_RX = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
TRACE_RX = re.compile(r"\b(?:trace[_\s-]?id|dd\.trace_id|x-amzn-trace-id)\W{0,3}([0-9a-fA-F-]{16,40})", re.I)
REQID_RX = re.compile(r"\b(?:request[_\s-]?id|req[_\s-]?id|x-request-id)\W{0,3}([\w-]{8,64})", re.I)


@dataclass
class ToolSpec:
    name: str
    description: str
    params: dict[str, str]
    fn: Callable[..., Awaitable[ToolResult]]


def coerce_window(v: Any, tz: str = "UTC") -> Optional[TimeRange]:
    if v is None or isinstance(v, TimeRange):
        return v
    if isinstance(v, dict):
        if "start" in v and "end" in v:
            return TimeRange(datetime.fromisoformat(str(v["start"]).replace("Z", "+00:00")),
                             datetime.fromisoformat(str(v["end"]).replace("Z", "+00:00")), "custom")
        if "hours" in v or "minutes" in v or "days" in v:
            h = float(v.get("hours", 0)) + float(v.get("minutes", 0)) / 60 + float(v.get("days", 0)) * 24
            return default_window(max(h, 0.1))
    if isinstance(v, str):
        return parse_time(v, tz_name=tz) or None
    raise IntegrationError(f"Cannot interpret window: {v!r}")


def fmt_ts(dt: datetime | None, tz: str = "UTC") -> str:
    if not dt:
        return "-"
    return dt.astimezone(ZoneInfo(tz)).strftime("%Y-%m-%d %H:%M:%S %Z")


def fmt_dur(seconds: float | None) -> str:
    if seconds is None: return "-"
    s = int(seconds); h, r = divmod(s, 3600); m, s = divmod(r, 60)
    return f"{h}h {m}m" if h else (f"{m}m {s}s" if m else f"{s}s")


def extract_ids(text: str) -> dict[str, str]:
    ids = {}
    if (m := TRACE_RX.search(text or "")): ids["trace_id"] = m.group(1).lower()
    if (m := REQID_RX.search(text or "")): ids["request_id"] = m.group(1)
    elif (m := UUID_RX.search(text or "")): ids["request_id"] = m.group(0)
    return ids


def detect_anomalies(points: list[tuple[datetime, float]], error_metric: bool = False) -> list[tuple[datetime, float, str]]:
    """Points worth flagging. Error-count metrics: any non-zero value. Others: z-score >= 3 (needs >= 8 points)."""
    out = []
    if error_metric:
        return [(t, v, "non-zero error metric") for t, v in points if v and v > 0]
    vals = [v for _, v in points]
    if len(vals) >= 8:
        mu, sd = statistics.fmean(vals), statistics.pstdev(vals)
        if sd > 0:
            out = [(t, v, f"z={((v - mu) / sd):.1f} (mean {mu:.2f})") for t, v in points if (v - mu) / sd >= 3]
    return out


class Integration:
    name = ""
    def __init__(self, settings, transport=None):
        self.s, self.transport = settings, transport

    def configured(self) -> bool: raise NotImplementedError
    def specs(self) -> list[ToolSpec]: raise NotImplementedError
    async def _ping(self) -> str: raise NotImplementedError
    async def aclose(self): ...

    def tools(self) -> dict[str, ToolSpec]:
        return {t.name: t for t in self.specs()}

    async def validate(self) -> dict:
        if not self.configured():
            return {"integration": self.name, "configured": False, "ok": False, "detail": "not configured"}
        t0 = time.perf_counter()
        try:
            detail = await asyncio.wait_for(self._ping(), self.s.tool_timeout)
            return {"integration": self.name, "configured": True, "ok": True, "detail": detail, "latency_ms": round((time.perf_counter() - t0) * 1000)}
        except Exception as e:
            return {"integration": self.name, "configured": True, "ok": False, "detail": mask(e), "latency_ms": round((time.perf_counter() - t0) * 1000)}

    async def call(self, tool: str, args: dict) -> ToolResult:
        spec = self.tools().get(tool)
        if not spec:
            raise IntegrationError(f"Unknown tool {self.name}.{tool}")
        args = dict(args)
        if "window" in spec.params and "window" in args:
            args["window"] = coerce_window(args["window"], self.s.tz)
        unknown = set(args) - set(spec.params)
        if unknown:
            raise IntegrationError(f"Unknown argument(s) for {self.name}.{tool}: {sorted(unknown)}")
        return await spec.fn(**args)
