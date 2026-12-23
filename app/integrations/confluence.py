from __future__ import annotations
import html, re
from app.integrations.base import Integration, ToolSpec
from app.integrations.http import ReadOnlyHTTP
from app.models import Evidence, IntegrationError, ToolResult


class Confluence(Integration):
    name = "confluence"
    def _base(self):
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
        b = (self.s.confluence_base_url or "").rstrip("/")
        return b if b.endswith("/wiki") else b + "/wiki"
    def configured(self):
        return bool(self.s.confluence_base_url and self.s.confluence_email and self.s.confluence_api_token)
    def _http(self):
        if not hasattr(self, "_h"):
            self._h = ReadOnlyHTTP(self._base(), auth=(self.s.confluence_email, self.s.confluence_api_token.get_secret_value()), headers={"Accept": "application/json"},
=======
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
        b = (self.s.confluence_base_url or self.s.jira_base_url or "").rstrip("/")
        return b if b.endswith("/wiki") else b + "/wiki"
    def configured(self):
        return bool((self.s.confluence_base_url or self.s.jira_base_url) and (self.s.confluence_email or self.s.jira_email) and (self.s.confluence_api_token or self.s.jira_api_token))
    def _http(self):
        if not hasattr(self, "_h"):
            tok = (self.s.confluence_api_token or self.s.jira_api_token).get_secret_value()
            self._h = ReadOnlyHTTP(self._base(), auth=(self.s.confluence_email or self.s.jira_email, tok), headers={"Accept": "application/json"},
<<<<<<< HEAD
<<<<<<< HEAD
=======
        b = (self.s.confluence_base_url or "").rstrip("/")
        return b if b.endswith("/wiki") else b + "/wiki"
    def configured(self):
        return bool(self.s.confluence_base_url and self.s.confluence_email and self.s.confluence_api_token)
    def _http(self):
        if not hasattr(self, "_h"):
            self._h = ReadOnlyHTTP(self._base(), auth=(self.s.confluence_email, self.s.confluence_api_token.get_secret_value()), headers={"Accept": "application/json"},
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
                                   timeout=self.s.http_timeout, retries=self.s.http_retries, transport=self.transport)
        return self._h
    async def aclose(self):
        if hasattr(self, "_h"): await self._h.aclose()
    async def _ping(self):
        await self._http().get("/rest/api/space", {"limit": 1}); return "spaces API reachable"
    def specs(self):
        return [ToolSpec("search", "Search Confluence pages (runbooks, RCAs, docs)", {"query": "search text", "cql": "raw CQL (optional)", "limit": "max rows"}, self.search),
                ToolSpec("get_page", "Read one Confluence page as plain text", {"page_id": "numeric page id"}, self.get_page)]

    async def get_page(self, page_id: str) -> ToolResult:
        if not str(page_id).isdigit(): raise IntegrationError("page_id must be numeric")
        d = await self._http().get(f"/rest/api/content/{page_id}", {"expand": "body.storage,version,space"})
        text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", d.get("body", {}).get("storage", {}).get("value", "")))).strip()
        base = self._base().removesuffix("/wiki"); link = base + "/wiki" + d.get("_links", {}).get("webui", "")
        space = (d.get("space") or {}).get("key", "")
        ev = Evidence("confluence", "doc", f"{d.get('title', '')}: {text[:300]}", url=link, data={"body": text, "space": space, "title": d.get("title", ""), "version": (d.get("version") or {}).get("number")})
        return ToolResult("confluence.get_page", ["Title", "Space", "Version", "Characters", "Link"], [{"Title": d.get("title", ""), "Space": space, "Version": (d.get("version") or {}).get("number"), "Characters": len(text), "Link": link}], d.get("title", ""), [ev])

    async def search(self, query: str = "", cql: str | None = None, limit: int = 10) -> ToolResult:
        q = query.replace('"', " ")
        d = await self._http().get("/rest/api/search", {"cql": f"type = page AND ({cql})" if cql else f'type = page AND text ~ "{q}"', "limit": min(limit, 50)})
        base = self._base().removesuffix("/wiki")
        rows, ev = [], []
        for r in d.get("results", []):
            link = f"{base}/wiki{r.get('url', '')}" if r.get("url", "").startswith("/") else base
            exc = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>|@@@(end)?hl@@@", "", r.get("excerpt", ""))))[:240]
            rows.append({"Id": (r.get("content") or {}).get("id", ""), "Title": r.get("title", ""), "Last modified": r.get("lastModified", "")[:10], "Excerpt": exc, "Link": link})
            ev.append(Evidence("confluence", "doc", f"{r.get('title', '')}: {exc}", url=link))
        return ToolResult("confluence.search", ["Title", "Last modified", "Excerpt", "Link"], rows, f"{len(rows)} page(s) for “{query}”", ev)
