from __future__ import annotations
from datetime import datetime, timezone
from app.integrations.base import Integration, ToolSpec, fmt_ts
from app.integrations.http import ReadOnlyHTTP
from app.models import Evidence, TimeRange, ToolResult


def _dt(s):
    try: return datetime.fromisoformat(s.replace("Z", "+00:00")) if s and not s.startswith("0001") else None
    except ValueError: return None


class Grafana(Integration):
    name = "grafana"
    def configured(self): return bool(self.s.grafana_url and self.s.grafana_token)
    def _http(self):
        if not hasattr(self, "_h"):
            self._h = ReadOnlyHTTP(self.s.grafana_url, headers={"Authorization": f"Bearer {self.s.grafana_token.get_secret_value()}"},
                                   timeout=self.s.http_timeout, retries=self.s.http_retries, transport=self.transport)
        return self._h
    async def aclose(self):
        if hasattr(self, "_h"): await self._h.aclose()
    async def _ping(self):
        await self._http().get("/api/search", {"limit": 1}); return "search API reachable"
    def specs(self):
        return [ToolSpec("alerts", "Active Grafana-managed alerts", {"state": "active|suppressed|unprocessed", "query": "alert name filter", "limit": "max rows"}, self.alerts),
                ToolSpec("dashboards", "Search dashboards", {"query": "text", "limit": "max rows"}, self.dashboards),
                ToolSpec("annotations", "Annotations (deploys, incidents) in a window", {"window": "time range", "limit": "max rows"}, self.annotations)]

    async def alerts(self, state: str | None = None, query: str | None = None, limit: int = 200) -> ToolResult:
        d = await self._http().get("/api/alertmanager/grafana/api/v2/alerts", {"active": "true", "silenced": "true"})
        rows, ev = [], []
        for a in d:
            l, an = a.get("labels", {}), a.get("annotations", {})
            name = l.get("alertname", "?")
            st = (a.get("status") or {}).get("state", "")
            if state and state != st: continue
            if query and query.lower() not in name.lower(): continue
            t = _dt(a.get("startsAt")); link = a.get("generatorURL") or ""
            rows.append({"Alert": name, "State": st, "Severity": l.get("severity", "-"), "Service": l.get("service") or l.get("job") or "-",
                         "Started": fmt_ts(t, self.s.tz), "Summary": (an.get("summary") or an.get("description") or "")[:200], "Link": link})
            ev.append(Evidence("grafana", "alert", f"{name}: {an.get('summary', '')}", t, l.get("service") or l.get("job"), "critical" if l.get("severity") == "critical" else "error", url=link))
        return ToolResult("grafana.alerts", ["Alert", "State", "Severity", "Service", "Started", "Summary", "Link"], rows[:limit], f"{len(rows)} alert(s)", ev[:limit])

    async def dashboards(self, query: str = "", limit: int = 20) -> ToolResult:
        d = await self._http().get("/api/search", {"query": query, "type": "dash-db", "limit": limit})
        base = self.s.grafana_url.rstrip("/")
        rows = [{"Dashboard": x.get("title", ""), "Folder": x.get("folderTitle", "-"), "Tags": ", ".join(x.get("tags", [])), "Link": base + x.get("url", "")} for x in d]
        return ToolResult("grafana.dashboards", ["Dashboard", "Folder", "Tags", "Link"], rows, f"{len(rows)} dashboard(s)")

    async def annotations(self, window: TimeRange, limit: int = 100) -> ToolResult:
        d = await self._http().get("/api/annotations", {"from": int(window.start.timestamp() * 1000), "to": int(window.end.timestamp() * 1000), "limit": limit})
        rows, ev = [], []
        for a in d:
            t = datetime.fromtimestamp(a["time"] / 1000, timezone.utc)
            rows.append({"Time": fmt_ts(t, self.s.tz), "Text": (a.get("text") or "")[:200], "Tags": ", ".join(a.get("tags", []))})
            ev.append(Evidence("grafana", "event", a.get("text", "")[:300], t))
        return ToolResult("grafana.annotations", ["Time", "Text", "Tags"], rows, f"{len(rows)} annotation(s)", ev)
