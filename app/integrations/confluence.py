from __future__ import annotations

import html
import re
from urllib.parse import urljoin

from app.integrations.base import Integration, ToolSpec
from app.integrations.http import ReadOnlyHTTP
from app.models import Evidence, IntegrationError, ToolResult


class Confluence(Integration):
    name = "confluence"

    def _base(self):
        b = (
            self.s.confluence_base_url
            or self.s.jira_base_url
            or ""
        ).rstrip("/")

        return b if b.endswith("/wiki") else b + "/wiki"

    def configured(self):
        return bool(
            (self.s.confluence_base_url or self.s.jira_base_url)
            and (self.s.confluence_email or self.s.jira_email)
            and (
                self.s.confluence_api_token
                or self.s.jira_api_token
            )
        )

    def _http(self):
        if not hasattr(self, "_h"):
            secret = (
                self.s.confluence_api_token
                or self.s.jira_api_token
            )

            token = secret.get_secret_value()

            email = (
                self.s.confluence_email
                or self.s.jira_email
            )

            self._h = ReadOnlyHTTP(
                self._base(),
                auth=(email, token),
                headers={"Accept": "application/json"},
                timeout=self.s.http_timeout,
                retries=self.s.http_retries,
                transport=self.transport,
            )

        return self._h

    async def aclose(self):
        if hasattr(self, "_h"):
            await self._h.aclose()
            del self._h

    async def _ping(self):
        """
        Check Confluence connectivity using REST API v2.
        Replaces deprecated /rest/api/space.
        """
        await self._http().get(
            "/api/v2/spaces",
            {"limit": 1},
        )

        return "Confluence REST API v2 reachable"

    def specs(self):
        return [
            ToolSpec(
                "search",
                "Search Confluence pages (runbooks, RCAs, docs)",
                {
                    "query": "search text",
                    "cql": "raw CQL (optional)",
                    "limit": "max rows",
                },
                self.search,
            ),
            ToolSpec(
                "get_page",
                "Read one Confluence page as plain text",
                {"page_id": "numeric page id"},
                self.get_page,
            ),
        ]

    @staticmethod
    def _plain_text(value):
        """
        Convert Confluence storage HTML into plain text.
        """
        value = value or ""

        value = re.sub(
            r"<(script|style)\b[^>]*>.*?</\1>",
            " ",
            value,
            flags=re.IGNORECASE | re.DOTALL,
        )

        value = re.sub(r"<[^>]+>", " ", value)

        value = html.unescape(value)

        return re.sub(r"\s+", " ", value).strip()

    def _page_link(self, path):
        """
        Build an absolute Confluence page URL.
        """
        base = self._base().rstrip("/") + "/"

        if not path:
            return base.rstrip("/")

        if path.startswith(("https://", "http://")):
            return path

        if path.startswith("/wiki/"):
            return urljoin(base, path[len("/wiki/"):])

        return urljoin(base, path.lstrip("/"))

    async def get_page(self, page_id: str) -> ToolResult:
        """
        Retrieve a Confluence page using REST API v2.
        """

        page_id = str(page_id).strip()

        if not page_id.isdigit():
            raise IntegrationError(
                "page_id must be numeric"
            )

        # Confluence REST API v2
        d = await self._http().get(
            f"/api/v2/pages/{page_id}",
            {"body-format": "storage"},
        )

        title = d.get("title", "")

        body = (
            (d.get("body") or {})
            .get("storage") or {}
        ).get("value", "")

        text = self._plain_text(body)

        version = (
            (d.get("version") or {})
            .get("number")
        )

        space_id = str(d.get("spaceId") or "")

        # Resolve space key when available.
        # The v2 page response primarily provides spaceId.
        space = space_id

        if space_id:
            try:
                space_data = await self._http().get(
                    f"/api/v2/spaces/{space_id}",
                    {},
                )

                space = (
                    space_data.get("key")
                    or space_id
                )

            except Exception:
                # Space metadata is optional.
                # Preserve page retrieval if lookup fails.
                space = space_id

        webui = (
            (d.get("_links") or {})
            .get("webui", "")
        )

        link = self._page_link(webui)

        evidence = Evidence(
            "confluence",
            "doc",
            f"{title}: {text[:300]}",
            url=link,
            data={
                "body": text,
                "space": space,
                "space_id": space_id,
                "title": title,
                "version": version,
                "page_id": page_id,
            },
        )

        rows = [
            {
                "Title": title,
                "Space": space,
                "Version": version,
                "Characters": len(text),
                "Link": link,
            }
        ]

        return ToolResult(
            "confluence.get_page",
            [
                "Title",
                "Space",
                "Version",
                "Characters",
                "Link",
            ],
            rows,
            title,
            [evidence],
        )

    async def search(
        self,
        query: str = "",
        cql: str | None = None,
        limit: int = 10,
    ) -> ToolResult:
        """
        Search Confluence using CQL.

        Confluence Cloud still supports
        /rest/api/search for CQL searches.
        """

        try:
            limit = max(1, min(int(limit), 50))
        except (TypeError, ValueError, OverflowError):
            limit = 10

        if cql and cql.strip():
            search_cql = f"type = page AND ({cql.strip()})"

        else:
            q = (query or "").strip()

            if not q:
                raise IntegrationError(
                    "Provide a search query or CQL expression"
                )

            # Escape characters used in quoted CQL values.
            q = q.replace("\\", "\\\\")
            q = q.replace('"', '\\"')

            search_cql = f'type = page AND text ~ "{q}"'

        d = await self._http().get(
            "/rest/api/search",
            {
                "cql": search_cql,
                "limit": limit,
            },
        )

        rows = []
        evidence = []

        for r in d.get("results", []):
            content = r.get("content") or {}

            page_id = str(content.get("id") or "")

            title = (
                r.get("title")
                or content.get("title")
                or ""
            )

            last_modified = (
                r.get("lastModified") or ""
            )[:10]

            excerpt = r.get("excerpt") or ""

            excerpt = re.sub(
                r"@@@(end)?hl@@@",
                "",
                excerpt,
                flags=re.IGNORECASE,
            )

            excerpt = self._plain_text(excerpt)[:240]

            webui = (
                r.get("url")
                or (content.get("_links") or {}).get("webui")
                or ""
            )

            link = self._page_link(webui)

            rows.append(
                {
                    "Id": page_id,
                    "Title": title,
                    "Last modified": last_modified,
                    "Excerpt": excerpt,
                    "Link": link,
                }
            )

            evidence.append(
                Evidence(
                    "confluence",
                    "doc",
                    f"{title}: {excerpt}",
                    url=link,
                )
            )

        return ToolResult(
            "confluence.search",
            [
                "Id",
                "Title",
                "Last modified",
                "Excerpt",
                "Link",
            ],
            rows,
            f"{len(rows)} page(s) for "
            f"“{query or cql or ''}”",
            evidence,
        )