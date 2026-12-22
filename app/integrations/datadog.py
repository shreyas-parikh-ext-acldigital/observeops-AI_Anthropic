from __future__ import annotations
import asyncio, re
from datetime import datetime, timedelta, timezone
from typing import Optional
from app.integrations.base import Integration, ToolSpec, extract_ids, fmt_dur, fmt_ts, detect_anomalies
from app.integrations.http import ReadOnlyHTTP
from app.models import Evidence, IntegrationError, TimeRange, ToolResult

_PRIO_RX = re.compile(r"\bP([1-5])\b|priority[:=\s]*p?([1-5])\b", re.I)
_STRIP_RX = re.compile(r"^\s*(\[(?:triggered|recovered|warn|warning|alert|no data|re-triggered)[^\]]*\]\s*)+", re.I)


class Datadog(Integration):
    name = "datadog"

    def configured(self): return bool(self.s.dd_api_key and self.s.dd_app_key)

    def _http(self) -> ReadOnlyHTTP:
        if not hasattr(self, "_h"):
            self._h = ReadOnlyHTTP(f"https://api.{self.s.dd_site}", timeout=self.s.http_timeout, retries=self.s.http_retries,
                                   headers={"DD-API-KEY": self.s.dd_api_key.get_secret_value(), "DD-APPLICATION-KEY": self.s.dd_app_key.get_secret_value()},
                                   post_allow={"/api/v2/logs/events/search", "/api/v2/spans/events/search"}, transport=self.transport)
        return self._h

    async def aclose(self):
        if hasattr(self, "_h"): await self._h.aclose()

    def _app(self, path: str) -> str: return f"https://app.{self.s.dd_site}{path}"

    async def _ping(self):
        await self._http().get("/api/v1/monitor", {"page_size": 1}); return "monitors API reachable, keys accepted"

    def specs(self):
        return [
            ToolSpec("alerts", "Monitor alert events (triggered/recovered) with priority, recovery status and links",
                     {"window": "time range", "priority": "P1..P5 optional", "status": "triggered|recovered optional", "query": "text filter on alert name", "limit": "max rows"}, self.alerts),
            ToolSpec("monitors", "Current monitor states (OK/Alert/Warn/No Data)",
                     {"name": "name filter", "state": "alert|warn|ok|no data", "priority": "P1..P5", "tags": "comma tags", "limit": "max rows"}, self.monitors),
            ToolSpec("metric_query", "Run a Datadog metric query over a window and summarise each series",
                     {"window": "time range", "query": "e.g. sum:trace.http.request.errors{service:api}.as_count()"}, self.metric_query),
            ToolSpec("logs_search", "Search Datadog logs (read-only)",
                     {"window": "time range", "query": "log search query e.g. status:error service:api", "limit": "max rows"}, self.logs_search),
            ToolSpec("traces_search", "Search APM spans/traces (read-only); error spans become evidence with trace IDs",
                     {"window": "time range", "query": "span query e.g. service:orders status:error", "limit": "max rows"}, self.traces_search),
        ]

    # ---- helpers
    async def _monitor_priority(self, mid, cache: dict) -> Optional[str]:
        if mid is None: return None
        if mid not in cache:
            try:
                m = await self._http().get(f"/api/v1/monitor/{mid}")
                cache[mid] = f"P{m['priority']}" if m.get("priority") else None
            except IntegrationError:
                cache[mid] = None
        return cache[mid]

    @staticmethod
    def _event_key(ev: dict) -> str:
        return str(ev.get("monitor_id") or _STRIP_RX.sub("", ev.get("title", "")).strip().lower())

    @staticmethod
    def _is_recovery(ev: dict) -> bool:
        return ev.get("alert_type") == "success" or bool(re.match(r"\s*\[recovered", ev.get("title", ""), re.I))

    # ---- tools
    async def alerts(self, window: TimeRange, priority: str | None = None, status: str | None = None,
                     query: str | None = None, limit: int = 200) -> ToolResult:
        now = datetime.now(timezone.utc)
        ext_end = min(now, window.end + timedelta(hours=12))        # look beyond the window so recoveries can be paired
        data = await self._http().get("/api/v1/events", {"start": int(window.start.timestamp()), "end": int(ext_end.timestamp()), "unaggregated": "true"})
        events = [e for e in data.get("events", []) if e.get("alert_type") in ("error", "warning", "success") and
                  (e.get("monitor_id") or re.search(r"\[(triggered|recovered|warn|alert)", e.get("title", ""), re.I))]
        events.sort(key=lambda e: e.get("date_happened", 0))
        recoveries: dict[str, list[int]] = {}
        for e in events:
            if self._is_recovery(e): recoveries.setdefault(self._event_key(e), []).append(e["date_happened"])
        pcache: dict = {}
        rows, evid = [], []
        for e in events:
            if self._is_recovery(e): continue
            t = e["date_happened"]
            if not (window.start.timestamp() <= t < window.end.timestamp()): continue
            title = e.get("title", "").strip()
            if query and query.lower() not in title.lower(): continue
            m = _PRIO_RX.search(title) or _PRIO_RX.search(" ".join(e.get("tags") or []))
            prio = f"P{m.group(1) or m.group(2)}" if m else await self._monitor_priority(e.get("monitor_id"), pcache)
            if priority and (prio or "").upper() != priority.upper(): continue
            rec = next((r for r in recoveries.get(self._event_key(e), []) if r >= t), None)
            st = "Recovered" if rec else "Triggered (no recovery seen)"
            if status and not st.lower().startswith(status.lower()): continue
            url = e.get("url") or ""
            link = (self._app(url) if url.startswith("/") else url) or (self._app(f"/monitors/{e['monitor_id']}") if e.get("monitor_id") else "")
            trig = datetime.fromtimestamp(t, timezone.utc)
            rows.append({"Alert": title, "Priority": prio or "unknown", "Triggered": fmt_ts(trig, self.s.tz),
                         "Recovered": fmt_ts(datetime.fromtimestamp(rec, timezone.utc), self.s.tz) if rec else "-",
                         "Duration": fmt_dur(rec - t) if rec else "-", "Status": st, "Link": link})
            evid.append(Evidence("datadog", "alert", title, trig, service=next(iter(re.findall(r"service:([\w.-]+)", " ".join(e.get("tags") or []))), None),
                                 severity="critical" if prio == "P1" else "error", url=link, environment=next(iter(re.findall(r"env:([\w.-]+)", " ".join(e.get("tags") or []))), None),
                                 data={"priority": prio, "recovered": bool(rec), "recovered_at": datetime.fromtimestamp(rec, timezone.utc).isoformat() if rec else None, "tags": e.get("tags", [])[:10]}))
        rows.sort(key=lambda r: r["Triggered"], reverse=True)
        trunc = len(rows) > limit
        notes = [] if ext_end >= window.end else []
        return ToolResult("datadog.alerts", ["Alert", "Priority", "Triggered", "Recovered", "Duration", "Status", "Link"], rows[:limit],
                          f"{len(rows)} alert(s) in {window.label}" + (f" · priority {priority}" if priority else ""), evid[:limit], notes, truncated=trunc)

    async def monitors(self, name: str | None = None, state: str | None = None, priority: str | None = None,
                       tags: str | None = None, limit: int = 200) -> ToolResult:
        params = {"page_size": min(limit, 1000), "page": 0}
        if name: params["name"] = name
        if tags: params["monitor_tags"] = tags
        mons = await self._http().get("/api/v1/monitor", params)
        rows, ev = [], []
        for m in mons:
            st, pr = m.get("overall_state", "Unknown"), (f"P{m['priority']}" if m.get("priority") else "-")
            if state and state.lower() != st.lower(): continue
            if priority and priority.upper() != pr: continue
            link = self._app(f"/monitors/{m['id']}")
            rows.append({"Monitor": m.get("name", ""), "State": st, "Priority": pr, "Last state change": m.get("overall_state_modified", "-"), "Link": link})
            if st in ("Alert", "Warn"):
                ev.append(Evidence("datadog", "alert", f"{m.get('name')} is {st}", severity="critical" if pr == "P1" else "error", url=link))
        return ToolResult("datadog.monitors", ["Monitor", "State", "Priority", "Last state change", "Link"], rows[:limit], f"{len(rows)} monitor(s)", ev)

    async def metric_query(self, window: TimeRange, query: str) -> ToolResult:
        d = await self._http().get("/api/v1/query", {"from": int(window.start.timestamp()), "to": int(window.end.timestamp()), "query": query})
        rows, ev = [], []
        for s in d.get("series", []):
            pts = [(datetime.fromtimestamp(p[0] / 1000, timezone.utc), p[1]) for p in s.get("pointlist", []) if p[1] is not None]
            if not pts: continue
            vals = [v for _, v in pts]
            rows.append({"Series": s.get("expression") or s.get("scope", ""), "Scope": s.get("scope", ""), "Min": round(min(vals), 3), "Max": round(max(vals), 3),
                         "Avg": round(sum(vals) / len(vals), 3), "Last": round(vals[-1], 3), "Points": len(vals)})
            err = bool(re.search(r"error|5xx|fail|exception", query, re.I))
            for t, v, why in detect_anomalies(pts, err)[:20]:
                ev.append(Evidence("datadog", "metric_anomaly", f"{query}: {v:g} ({why})", t, service=(re.findall(r"service:([\w.-]+)", s.get("scope", "")) or [None])[0], severity="error" if err else "warning"))
        return ToolResult("datadog.metric_query", ["Series", "Scope", "Min", "Max", "Avg", "Last", "Points"], rows, f"{len(rows)} series", ev)

    async def logs_search(self, window: TimeRange, query: str = "status:error", limit: int = 50) -> ToolResult:
        body = {"filter": {"query": query, "from": window.start.isoformat(), "to": window.end.isoformat()}, "sort": "timestamp", "page": {"limit": min(limit, 1000)}}
        d = await self._http().post_read("/api/v2/logs/events/search", body)
        rows, ev = [], []
        for item in d.get("data", []):
            a = item.get("attributes", {}); inner = a.get("attributes", {}) or {}
            ts = datetime.fromisoformat(a["timestamp"].replace("Z", "+00:00")) if a.get("timestamp") else None
            msg = (a.get("message") or "").strip()
            ids = {k: str(v) for k, v in {"trace_id": (inner.get("dd") or {}).get("trace_id") or inner.get("trace_id"),
                                          "request_id": inner.get("request_id") or inner.get("requestId") or inner.get("aws_request_id")}.items() if v}
            ids = ids or extract_ids(msg)
            sev = {"error": "error", "critical": "critical", "emergency": "critical", "alert": "critical", "warn": "warning", "warning": "warning"}.get((a.get("status") or "").lower(), "info")
            rows.append({"Time": fmt_ts(ts, self.s.tz), "Status": a.get("status", ""), "Service": a.get("service", ""), "Message": msg[:300], "Trace/Request": ids.get("trace_id") or ids.get("request_id") or ""})
            ev.append(Evidence("datadog", "log", msg[:500], ts, a.get("service"), sev, ids))
        return ToolResult("datadog.logs_search", ["Time", "Status", "Service", "Message", "Trace/Request"], rows, f"{len(rows)} log line(s) for `{query}`", ev)

    async def traces_search(self, window: TimeRange, query: str = "status:error", limit: int = 50) -> ToolResult:
        body = {"data": {"type": "search_request", "attributes": {"filter": {"query": query, "from": window.start.isoformat(), "to": window.end.isoformat()},
                                                                  "sort": "timestamp", "page": {"limit": min(limit, 200)}}}}
        d = await self._http().post_read("/api/v2/spans/events/search", body)
        rows, ev = [], []
        for item in d.get("data", []):
            a = item.get("attributes", {}); ts = _dt_iso(a.get("start_timestamp") or a.get("timestamp"))
            tid, err = str(a.get("trace_id") or ""), str(a.get("status", "")).lower() == "error"
            rows.append({"Time": fmt_ts(ts, self.s.tz), "Service": a.get("service", ""), "Resource": a.get("resource_name", ""), "Status": a.get("status", ""), "Trace": tid})
            ev.append(Evidence("datadog", "trace", f"span {a.get('resource_name', '?')} status={a.get('status', '?')}", ts, a.get("service"), "error" if err else "info", {"trace_id": tid} if tid else {},
                               url=self._app(f"/apm/trace/{tid}") if tid else None))
        return ToolResult("datadog.traces_search", ["Time", "Service", "Resource", "Status", "Trace"], rows, f"{len(rows)} span(s) for `{query}`", ev)


def _dt_iso(s):
    try: return datetime.fromisoformat(str(s).replace("Z", "+00:00")) if s else None
    except ValueError: return None
