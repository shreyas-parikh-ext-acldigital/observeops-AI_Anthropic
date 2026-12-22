from __future__ import annotations
import re
from datetime import datetime
from app.integrations.base import Integration, ToolSpec, fmt_ts, extract_ids
from app.integrations.http import ReadOnlyHTTP
from app.models import Evidence, IntegrationError, TimeRange, ToolResult


def adf_text(node) -> str:
    """Flatten Atlassian Document Format (or plain str) into text."""
    if node is None: return ""
    if isinstance(node, str): return node
    if isinstance(node, list): return "".join(adf_text(n) for n in node)
    t = node.get("type")
    if t == "text": return node.get("text", "")
    inner = "".join(adf_text(k) for k in node.get("content") or [])
    return inner.strip() + "\n" if t in ("paragraph", "heading", "listItem", "codeBlock") else inner


def _dt(s): return datetime.fromisoformat(re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", s.replace("Z", "+00:00"))) if s else None


class Jira(Integration):
    name = "jira"
    def configured(self): return bool(self.s.jira_base_url and self.s.jira_email and self.s.jira_api_token)
    def _http(self):
        if not hasattr(self, "_h"):
            self._h = ReadOnlyHTTP(self.s.jira_base_url, auth=(self.s.jira_email, self.s.jira_api_token.get_secret_value()),
                                   headers={"Accept": "application/json"}, timeout=self.s.http_timeout, retries=self.s.http_retries, transport=self.transport)
        return self._h
    async def aclose(self):
        if hasattr(self, "_h"): await self._h.aclose()
    async def _ping(self):
        me = await self._http().get("/rest/api/3/myself"); return f"authenticated as {me.get('displayName', 'user')}"
    def _link(self, key): return f"{self.s.jira_base_url.rstrip('/')}/browse/{key}"

    def specs(self):
        return [ToolSpec("get_issue", "Full details + recent comments of one Jira issue", {"key": "issue key e.g. NOCOPS-123"}, self.get_issue),
                ToolSpec("search", "Search issues by JQL or by filters", {"jql": "raw JQL (optional)", "text": "free text", "window": "created within", "status": "status name",
                                                                         "priority": "priority name", "project": "project key", "open_only": "bool: unresolved only", "limit": "max rows"}, self.search)]

    async def get_issue(self, key: str) -> ToolResult:
        key = key.upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9]+-\d+", key): raise IntegrationError(f"Invalid issue key {key!r}")
        i = await self._http().get(f"/rest/api/3/issue/{key}", {"fields": "summary,status,priority,assignee,reporter,created,updated,resolutiondate,description,labels,components,issuetype"})
        cm = await self._http().get(f"/rest/api/3/issue/{key}/comment", {"maxResults": 20, "orderBy": "created"})
        f = i["fields"]; desc = adf_text(f.get("description")); created = _dt(f.get("created"))
        link = self._link(key)
        rows = [{"Field": k, "Value": v} for k, v in [
            ("Key", f"[{key}]({link})"), ("Summary", f.get("summary", "")), ("Type", (f.get("issuetype") or {}).get("name", "")),
            ("Status", (f.get("status") or {}).get("name", "")), ("Priority", (f.get("priority") or {}).get("name", "")),
            ("Assignee", (f.get("assignee") or {}).get("displayName", "Unassigned")), ("Reporter", (f.get("reporter") or {}).get("displayName", "")),
            ("Created", fmt_ts(created, self.s.tz)), ("Updated", fmt_ts(_dt(f.get("updated")), self.s.tz)), ("Resolved", fmt_ts(_dt(f.get("resolutiondate")), self.s.tz)),
            ("Labels", ", ".join(f.get("labels") or []) or "-"), ("Components", ", ".join(c["name"] for c in f.get("components") or []) or "-")]]
        pr = ((f.get("priority") or {}).get("name") or "").lower()
        ev = [Evidence("jira", "ticket", f"{key}: {f.get('summary', '')}\n{desc[:1500]}", created, severity="error" if pr in ("highest", "critical", "blocker", "high") else "info",
                       ids=extract_ids(desc), url=link, data={"description": desc, "status": (f.get("status") or {}).get("name"), "key": key})]
        for c in cm.get("comments", []):
            body = adf_text(c.get("body"))
            ev.append(Evidence("jira", "message", f"{(c.get('author') or {}).get('displayName', '?')} on {key}: {body[:600]}", _dt(c.get("created")), ids=extract_ids(body), url=link))
        res = ToolResult("jira.get_issue", ["Field", "Value"], rows, f"{key} — {f.get('summary', '')}", ev)
        res.rows.append({"Field": "Description", "Value": (desc[:800] + ("…" if len(desc) > 800 else "")) or "-"})
        return res

    @staticmethod
    def _q(s: str) -> str: return s.replace("\\", "\\\\").replace('"', '\\"')

    async def search(self, jql: str | None = None, text: str | None = None, window: TimeRange | None = None, status: str | None = None,
                     priority: str | None = None, project: str | None = None, open_only: bool = False, limit: int = 50) -> ToolResult:
        warn = []
        if not jql:
            c = []
            if project: c.append(f'project = "{self._q(project)}"')
            if status: c.append(f'status = "{self._q(status)}"')
            if priority: c.append(f'priority = "{self._q(priority)}"')
            if open_only: c.append("statusCategory != Done")
            if text: c.append(f'text ~ "{self._q(text)}"')
            if window:
                c += [f'created >= "{window.start:%Y-%m-%d %H:%M}"', f'created <= "{window.end:%Y-%m-%d %H:%M}"']
                warn.append("JQL date bounds are sent in UTC; Jira interprets them in the API user's profile timezone.")
            jql = (" AND ".join(c) or "created >= -7d") + " ORDER BY created DESC"
        out, token = [], None
        while len(out) < limit:
            p = {"jql": jql, "fields": "summary,status,priority,created,assignee", "maxResults": min(100, limit - len(out))}
            if token: p["nextPageToken"] = token
            d = await self._http().get("/rest/api/3/search/jql", p)
            out += d.get("issues", []); token = d.get("nextPageToken")
            if not token or not d.get("issues"): break
        rows, ev = [], []
        for i in out:
            f = i["fields"]; k = i["key"]
            rows.append({"Key": k, "Summary": f.get("summary", ""), "Status": (f.get("status") or {}).get("name", ""), "Priority": (f.get("priority") or {}).get("name", ""),
                         "Created": fmt_ts(_dt(f.get("created")), self.s.tz), "Link": self._link(k)})
            ev.append(Evidence("jira", "ticket", f"{k}: {f.get('summary', '')}", _dt(f.get("created")), url=self._link(k), data={"key": k}))
        return ToolResult("jira.search", ["Key", "Summary", "Status", "Priority", "Created", "Link"], rows, f"{len(rows)} issue(s)", ev, warn)
