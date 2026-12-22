from __future__ import annotations
import asyncio, re, time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote, unquote
import httpx
from app.integrations.base import Integration, ToolSpec, detect_anomalies, extract_ids, fmt_ts
from app.integrations.http import ReadOnlyHTTP
from app.models import Evidence, IntegrationError, TimeRange, ToolResult
from app.security import mask

ARM, LA, LOGIN = "https://management.azure.com", "https://api.loganalytics.io", "https://login.microsoftonline.com"
_SEV = {"Sev0": "critical", "Sev1": "error", "Sev2": "warning", "Sev3": "info", "Sev4": "info"}
_RES = re.compile(r"^/subscriptions/[0-9a-f-]{36}/resourceGroups/[\w.()-]+/providers/[\w./-]+$", re.I)
_ISO = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")


def _dt(s):
    try: return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None
    except ValueError: return None


class Azure(Integration):
    """Read-only Azure via REST + service principal (client credentials). Needs roles: Reader, Monitoring Reader,
    Cost Management Reader and (for logs_query) Log Analytics Reader. API versions below are unverified against a live tenant."""
    name = "azure"
    ALERTS_V, METRICS_V, ACTIVITY_V, COST_V = "2019-05-05-preview", "2018-01-01", "2015-04-01", "2023-03-01"

    def configured(self):
        x = self.s
        return bool(x.azure_tenant_id and x.azure_client_id and x.azure_client_secret and x.azure_subscription_id)

    def _sub(self): return self.s.azure_subscription_id
    def _cost_path(self): return f"/subscriptions/{self._sub()}/providers/Microsoft.CostManagement/query?api-version={self.COST_V}"
    def _la_url(self): return f"{LA}/v1/workspaces/{self.s.azure_log_workspace_id}/query"

    def _http(self) -> ReadOnlyHTTP:
        if not hasattr(self, "_h"):
            allow = {self._cost_path()} | ({self._la_url()} if self.s.azure_log_workspace_id else set())
            self._h = ReadOnlyHTTP(ARM, timeout=self.s.http_timeout, retries=self.s.http_retries, post_allow=allow, transport=self.transport)
            self._auth = httpx.AsyncClient(base_url=LOGIN, timeout=self.s.http_timeout, transport=self.transport)
            self._tok: dict[str, tuple[str, float]] = {}; self._lock = asyncio.Lock()
        return self._h

    async def aclose(self):
        if hasattr(self, "_h"): await asyncio.gather(self._h.aclose(), self._auth.aclose())

    async def _headers(self, scope: str = f"{ARM}/.default") -> dict:
        self._http()
        async with self._lock:
            t = self._tok.get(scope)
            if not t or t[1] < time.time() + 120:
                if not re.fullmatch(r"[0-9A-Za-z.-]+", self.s.azure_tenant_id): raise IntegrationError("Invalid AZURE_TENANT_ID")
                r = await self._auth.post(f"/{self.s.azure_tenant_id}/oauth2/v2.0/token", data={          # OAuth token request: authentication only, no resource access
                    "grant_type": "client_credentials", "client_id": self.s.azure_client_id, "client_secret": self.s.azure_client_secret.get_secret_value(), "scope": scope})
                if r.status_code >= 400:
                    d = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
                    raise IntegrationError(f"Azure token request failed (HTTP {r.status_code}): {mask(d.get('error_description', r.text))[:200]}", r.status_code)
                j = r.json(); t = (j["access_token"], time.time() + int(j.get("expires_in", 3600))); self._tok[scope] = t
        return {"Authorization": f"Bearer {t[0]}"}

    async def _get(self, path, params=None, scope=f"{ARM}/.default"):
        return await self._http().get(path, params, await self._headers(scope))

    async def _ping(self):
        d = await self._get(f"/subscriptions/{self._sub()}", {"api-version": "2022-12-01"})
        return f"subscription {d.get('displayName', self._sub())} ({d.get('state', '?')})"

    def specs(self):
        return [ToolSpec("alerts", "Azure Monitor alerts (fired/resolved) with severity Sev0-Sev4 and recovery status", {"window": "time range", "severity": "Sev0..Sev4", "state": "New|Acknowledged|Closed", "query": "alert rule name filter", "limit": "max rows"}, self.alerts),
                ToolSpec("metric", "Azure Monitor metric for one resource + anomalies", {"window": "time range", "resource_id": "full ARM resource id", "metric": "metric name e.g. Http5xx", "aggregation": "Total|Average|Maximum", "interval": "ISO8601 e.g. PT5M"}, self.metric),
                ToolSpec("cost_by_service", "Azure spend per service over a window", {"window": "time range", "top": "top N"}, self.cost_by_service),
                ToolSpec("cost_spike", "Compare a day's Azure spend per service vs the previous 7-day average", {"window": "the day"}, self.cost_spike),
                ToolSpec("activity_log", "Subscription activity log: failures and changes (deployments, writes, deletes)", {"window": "time range", "resource_group": "optional", "limit": "max rows"}, self.activity_log),
                ToolSpec("logs_query", "Run a read-only KQL query on the configured Log Analytics workspace", {"window": "time range", "query": "KQL query", "limit": "max rows"}, self.logs_query)]

    # ---------- alerts
    async def alerts(self, window: TimeRange, severity: str | None = None, state: str | None = None, query: str | None = None, limit: int = 200) -> ToolResult:
        params = {"api-version": self.ALERTS_V, "customTimeRange": f"{_ISO(window.start)}/{_ISO(window.end)}", "sortBy": "startDateTime", "sortOrder": "desc", "pageCount": 100}
        if severity: params["severity"] = severity
        if state: params["alertState"] = state
        items, path, pr = [], f"/subscriptions/{self._sub()}/providers/Microsoft.AlertsManagement/alerts", params
        for _ in range(5):
            d = await self._get(path, pr); items += d.get("value", []); nxt = d.get("nextLink")
            if not nxt: break
            if not nxt.startswith(ARM + "/"): raise IntegrationError("Unexpected nextLink host")
            path, pr = nxt, None
        rows, ev = [], []
        for a in items:
            e = a.get("properties", {}).get("essentials", {})
            rule = unquote((e.get("alertRule") or a.get("name", "")).rstrip("/").rsplit("/", 1)[-1])
            if query and query.lower() not in rule.lower(): continue
            sev, cond = e.get("severity", "?"), e.get("monitorCondition", "?")
            fired, res = _dt(e.get("startDateTime")), _dt(e.get("monitorConditionResolvedDateTime"))
            link = f"https://portal.azure.com/#view/Microsoft_Azure_Monitoring/AlertDetailsTemplateBlade/alertId/{quote(a.get('id', ''), safe='')}"
            rows.append({"Alert": rule, "Severity": sev, "Condition": cond, "State": e.get("alertState", ""), "Fired": fmt_ts(fired, self.s.tz),
                         "Resolved": fmt_ts(res, self.s.tz) if cond == "Resolved" else "-", "Resource": e.get("targetResourceName", ""), "Link": link})
            ev.append(Evidence("azure", "alert", f"{rule} on {e.get('targetResourceName', '?')} ({cond})", fired, e.get("targetResourceName"), _SEV.get(sev, "warning"), url=link, resource_id=e.get("targetResource"), data={"severity": sev, "condition": cond}))
        return ToolResult("azure.alerts", ["Alert", "Severity", "Condition", "State", "Fired", "Resolved", "Resource", "Link"], rows[:limit], f"{len(rows)} Azure alert(s) in {window.label}", ev[:limit], truncated=len(rows) > limit)

    # ---------- metrics
    async def metric(self, window: TimeRange, resource_id: str, metric: str, aggregation: str = "Total", interval: str = "PT5M") -> ToolResult:
        if not _RES.match(resource_id) or not resource_id.lower().startswith(f"/subscriptions/{self._sub().lower()}/"): raise IntegrationError("resource_id must be a full ARM id inside the configured subscription")
        if aggregation not in ("Total", "Average", "Maximum", "Minimum", "Count") or not re.fullmatch(r"PT\d+[MH]|P1D", interval): raise IntegrationError("Invalid aggregation/interval")
        d = await self._get(f"{resource_id}/providers/Microsoft.Insights/metrics", {"api-version": self.METRICS_V, "metricnames": metric, "aggregation": aggregation, "interval": interval, "timespan": f"{_ISO(window.start)}/{_ISO(window.end)}"})
        key, rows, ev = aggregation.lower(), [], []
        err = bool(re.search(r"5xx|error|fail|exception|throttl", metric, re.I))
        for m in d.get("value", []):
            for ts_ in m.get("timeseries", []):
                pts = [(_dt(p["timeStamp"]), p[key]) for p in ts_.get("data", []) if p.get(key) is not None]
                if not pts: continue
                vals = [v for _, v in pts]; nz = [(t, v) for t, v in pts if v]
                rows.append({"Metric": m.get("name", {}).get("value", metric), "Peak": round(max(vals), 3), "Sum": round(sum(vals), 3), "Non-zero periods": len(nz),
                             "First non-zero": fmt_ts(nz[0][0], self.s.tz) if nz else "-", "Last non-zero": fmt_ts(nz[-1][0], self.s.tz) if nz else "-"})
                svc = resource_id.rsplit("/", 1)[-1]
                ev += [Evidence("azure", "metric_anomaly", f"{metric} {aggregation}={v:g} ({why})", t, svc, "error" if err else "warning") for t, v, why in detect_anomalies(pts, err)[:25]]
        return ToolResult("azure.metric", ["Metric", "Peak", "Sum", "Non-zero periods", "First non-zero", "Last non-zero"], rows, f"{metric} on {resource_id.rsplit('/', 1)[-1]}", ev)

    # ---------- cost
    async def _cost(self, start: date, end: date) -> dict[str, dict[str, float]]:
        body = {"type": "ActualCost", "timeframe": "Custom", "timePeriod": {"from": f"{start.isoformat()}T00:00:00Z", "to": f"{end.isoformat()}T23:59:59Z"},
                "dataset": {"granularity": "Daily", "aggregation": {"totalCost": {"name": "PreTaxCost", "function": "Sum"}}, "grouping": [{"type": "Dimension", "name": "ServiceName"}]}}
        d = (await self._http().post_read(self._cost_path(), body, await self._headers())).get("properties", {})
        cols = [c["name"] for c in d.get("columns", [])]
        try: ic, iu, isv = cols.index("PreTaxCost"), cols.index("UsageDate"), cols.index("ServiceName")
        except ValueError: raise IntegrationError(f"Unexpected Cost Management columns: {cols}")
        out: dict[str, dict[str, float]] = defaultdict(dict)
        for r in d.get("rows", []):
            u = str(r[iu]); day = f"{u[:4]}-{u[4:6]}-{u[6:8]}"
            out[r[isv]][day] = out[r[isv]].get(day, 0.0) + float(r[ic])
        return out

    def _warn(self): return ["Azure cost data can lag by many hours; the most recent day may be incomplete. Costs are in the billing currency, grouped by UTC usage date."]

    async def cost_by_service(self, window: TimeRange, top: int = 10) -> ToolResult:
        d = await self._cost(window.start.date(), max(window.end.date(), window.start.date()))
        tot = sorted(((k, sum(v.values())) for k, v in d.items()), key=lambda x: -x[1]); grand = sum(v for _, v in tot) or 1
        return ToolResult("azure.cost_by_service", ["Service", "Cost", "Share"], [{"Service": k, "Cost": round(v, 2), "Share": f"{100 * v / grand:.1f}%"} for k, v in tot[:top]], f"Total {grand:,.2f} over {window.label}", [], self._warn())

    async def cost_spike(self, window: TimeRange) -> ToolResult:
        from zoneinfo import ZoneInfo
        day = window.start.astimezone(ZoneInfo(self.s.tz)).date(); key = day.isoformat()
        d = await self._cost(day - timedelta(days=7), day)
        rows = []
        for svc, days in d.items():
            base = [v for k, v in days.items() if k != key]; avg = sum(base) / len(base) if base else 0.0; cur = days.get(key, 0.0)
            rows.append({"Service": svc, "Day cost": round(cur, 2), "7-day avg": round(avg, 2), "Delta": round(cur - avg, 2), "Change": f"{100 * (cur - avg) / avg:+.0f}%" if avg > 0.01 else "new"})
        rows.sort(key=lambda r: -r["Delta"]); out = [r for r in rows if abs(r["Delta"]) >= 0.01][:15]
        ev = [Evidence("azure", "cost", f"{r['Service']} cost {r['Day cost']} on {key} vs 7-day avg {r['7-day avg']} ({r['Change']})", datetime(day.year, day.month, day.day, tzinfo=timezone.utc), severity="warning", data=r) for r in out[:5] if r["Delta"] > 0]
        tot, base = sum(r["Day cost"] for r in rows), sum(r["7-day avg"] for r in rows)
        return ToolResult("azure.cost_spike", ["Service", "Day cost", "7-day avg", "Delta", "Change"], out, f"{key}: total {tot:,.2f} vs 7-day average {base:,.2f} ({tot - base:+,.2f})", ev, self._warn())

    # ---------- activity log / Log Analytics
    async def activity_log(self, window: TimeRange, resource_group: str | None = None, limit: int = 100) -> ToolResult:
        flt = f"eventTimestamp ge '{_ISO(window.start)}' and eventTimestamp le '{_ISO(window.end)}'"
        if resource_group:
            if not re.fullmatch(r"[\w.()-]{1,90}", resource_group): raise IntegrationError("Invalid resource group name")
            flt += f" and resourceGroupName eq '{resource_group}'"
        d = await self._get(f"/subscriptions/{self._sub()}/providers/Microsoft.Insights/eventtypes/management/values", {"api-version": self.ACTIVITY_V, "$filter": flt, "$select": "eventTimestamp,operationName,status,caller,resourceId,level,resourceGroupName"})
        rows, ev = [], []
        for e in d.get("value", []):
            on = e.get("operationName") or {}
            op, opv, st, lvl = on.get("localizedValue") or on.get("value", ""), on.get("value", ""), (e.get("status") or {}).get("value", ""), e.get("level", "")
            failed = st.lower() == "failed" or lvl in ("Error", "Critical")
            change = bool(re.search(r"/(write|delete)$|/deployments/", opv, re.I)) and st.lower() in ("succeeded", "accepted")     # machine-readable id, not localized text
            if not (failed or change): continue
            t, res = _dt(e.get("eventTimestamp")), e.get("resourceId", "")
            rows.append({"Time": fmt_ts(t, self.s.tz), "Operation": op, "Status": st, "Resource": res.rsplit("/", 1)[-1], "Caller": e.get("caller", ""), "Level": lvl})
            ev.append(Evidence("azure", "event", f"{op} {st} on {res.rsplit('/', 1)[-1]} by {e.get('caller', '?')}", t, res.rsplit("/", 1)[-1], "error" if failed else "info"))
        rows.sort(key=lambda r: r["Time"], reverse=True)
        return ToolResult("azure.activity_log", ["Time", "Operation", "Status", "Resource", "Caller", "Level"], rows[:limit], f"{len(rows)} failure/change event(s) in {window.label}", ev[:limit])

    async def logs_query(self, window: TimeRange, query: str, limit: int = 100) -> ToolResult:
        if not self.s.azure_log_workspace_id: raise IntegrationError("AZURE_LOG_ANALYTICS_WORKSPACE_ID is not set")
        if query.strip().startswith("."): raise IntegrationError("Control commands are not allowed (read-only)")
        body = {"query": f"{query.rstrip()}\n| take {min(int(limit), 1000)}", "timespan": f"{_ISO(window.start)}/{_ISO(window.end)}"}
        d = await self._http().post_read(self._la_url(), body, await self._headers(f"{LA}/.default"))
        t = (d.get("tables") or [{}])[0]; cols = [c["name"] for c in t.get("columns", [])]
        rows, ev = [], []
        for r in t.get("rows", []):
            x = dict(zip(cols, r)); ts = _dt(x.get("TimeGenerated")) if isinstance(x.get("TimeGenerated"), str) else None
            msg = mask(str(next((x[c] for c in ("Message", "ExceptionType", "ResultDescription", "Log_s") if x.get(c)), " ".join(f"{k}={v}" for k, v in x.items()))))
            rows.append({"Time": fmt_ts(ts, self.s.tz), "Message": msg[:300]})
            ev.append(Evidence("azure", "log", msg[:500], ts, x.get("AppRoleName") or x.get("Computer"), "error", extract_ids(msg)))
        return ToolResult("azure.logs_query", ["Time", "Message"], rows, f"{len(rows)} row(s) from Log Analytics", ev)
